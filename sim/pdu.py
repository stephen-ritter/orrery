"""Power distribution: the scenario's ``[pdu.<vehicle>]`` switches and the rules they follow.

A vehicle with this section flies a simulated power distribution unit (PDU): each load it
names sits on a switch that the flight software's EPS app opens and closes, and an empty
battery trips the undervoltage cutoff. A vehicle without it keeps power observational.

    [pdu.chief]
    [[pdu.chief.switch]]
    name = "payload"
    kind = "load"
    device = "payload"          # a [[spacecraft.power.loads.devices]] entry
    shed_priority = 1
    shed_below = 0.4

Switch kinds tie a switch to a function: ``housekeeping`` (the flight computer, always
on), ``wheels``, ``torquers``, ``camera``, ``transponder``, ``heater``, ``payload`` (the
``[payload.<vehicle>]`` instrument) and ``load``.
The ``shed_*``, ``restore_above`` and heater setpoint fields are the default EPS.Shed and
THERMAL.Setpoints table values; the flight software owns them once it boots.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

#: The scenario section that declares a PDU, one table per vehicle.
SECTION = "pdu"
#: Switches the wire carries (``BSK_LINK_MAX_SWITCHES``).
MAX_SWITCHES = 8
#: Heaters the THERMAL.Setpoints table carries.
MAX_HEATERS = 4
#: Kinds that name a ``[[spacecraft.power.loads.devices]]`` entry for their draw.
DEVICE_KINDS = frozenset({"torquers", "camera", "transponder", "heater", "load", "payload"})
#: Kinds a vehicle has at most one switch of.
SINGLE_KINDS = frozenset({"housekeeping", "wheels", "torquers", "camera", "transponder", "payload"})
#: Who asked for a switch change (``BSK_LINK/PduCommand`` ``Source``).
SOURCES = {1: "ground", 2: "shed", 3: "restore", 4: "thermostat"}

Kind = Literal[
    "housekeeping", "wheels", "torquers", "camera", "transponder", "heater", "load", "payload"
]


class PduError(ValueError):
    """A ``[pdu.<vehicle>]`` section that does not parse or names what the vehicle lacks."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Switch(_Strict):
    """One switch of the PDU: ``[[pdu.<vehicle>.switch]]``.

    Attributes:
        name: Switch name, as commands and telemetry show it.
        kind: The function the switch powers.
        device: Device load whose draw the switch carries (device kinds only).
        module: In place of ``device`` on a ``load`` switch: a ``[[spacecraft.modules]]`` that
            ``[spacecraft.power.loads] modules`` lists. The switch writes its
            ``nodeStatusInMsg`` and the module turns itself off.
        essential: Stays on through the undervoltage cutoff; EPS arms before opening it.
        initially_on: Closed at the start of the run.
        shed_priority: EPS sheds lower numbers first; 0 never sheds.
        shed_below: EPS opens the switch below this state of charge [0-1].
        restore_above: EPS closes a shed switch above this state of charge; 0 leaves it
            to the ground.
        zone: Thermal node a heater warms (``[[spacecraft.thermal.sensors]]``).
        gauge: Temperature gauge the thermostat reads (``[[spacecraft.thermal.gauges]]``).
        low_c: Thermostat closes the heater below this temperature.
        high_c: Thermostat opens the heater above this temperature.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,11}$")
    kind: Kind
    device: str | None = None
    module: str | None = None
    essential: bool = False
    initially_on: bool = True
    shed_priority: int = Field(default=0, ge=0, le=MAX_SWITCHES)
    shed_below: float = Field(default=0.0, ge=0.0, le=1.0)
    restore_above: float = Field(default=0.0, ge=0.0, le=1.0)
    zone: str | None = None
    gauge: str | None = None
    low_c: float | None = None
    high_c: float | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Switch:
        if self.module is not None and (self.kind != "load" or self.device is not None):
            raise ValueError(
                f"switch {self.name!r}: `module` is for a load switch, in place of `device`"
            )
        if self.kind in DEVICE_KINDS and self.device is None and self.module is None:
            raise ValueError(f"switch {self.name!r}: a {self.kind} switch names its `device`")
        if self.kind not in DEVICE_KINDS and self.device is not None:
            raise ValueError(
                f"switch {self.name!r}: a {self.kind} switch carries bskforge's own loads, "
                "not a `device`"
            )
        if self.kind == "housekeeping" and not (self.essential and self.initially_on):
            raise ValueError(f"switch {self.name!r}: housekeeping is essential and starts on")
        heater = (self.zone, self.gauge, self.low_c, self.high_c)
        if self.kind == "heater":
            if any(v is None for v in heater):
                raise ValueError(
                    f"switch {self.name!r}: a heater names `zone`, `gauge`, `low_c` and `high_c`"
                )
            assert self.low_c is not None and self.high_c is not None
            if self.low_c >= self.high_c:
                raise ValueError(f"switch {self.name!r}: `low_c` must be below `high_c`")
        elif any(v is not None for v in heater):
            raise ValueError(f"switch {self.name!r}: only a heater takes zone and setpoints")
        if self.essential and self.shed_priority:
            raise ValueError(f"switch {self.name!r}: an essential switch is never shed")
        if self.shed_priority and self.shed_below <= 0.0:
            raise ValueError(f"switch {self.name!r}: a shed priority needs `shed_below`")
        if self.restore_above and self.restore_above <= self.shed_below:
            raise ValueError(f"switch {self.name!r}: `restore_above` must exceed `shed_below`")
        return self


class Pdu(_Strict):
    """One vehicle's PDU: ``[pdu.<vehicle>]``.

    Attributes:
        bus_voltage_full_v: Bus voltage at full charge [V].
        bus_voltage_empty_v: Bus voltage at zero charge [V].
        cutoff_release: State of charge at which the undervoltage cutoff releases [0-1].
        shed_enable: EPS load shedding on at boot.
        cutoff_restore: With shedding off, EPS closes a switch the undervoltage cutoff opened
            once the charge passes its ``restore_above``; otherwise such a switch waits for a
            ground command. With shedding on, the cutoff's switches are restored either way.
        arm_timeout_s: Seconds an EPS arm stays valid for opening an essential switch.
        switch: The switches, in telemetry order.
    """

    bus_voltage_full_v: float = Field(default=8.4, gt=0.0)
    bus_voltage_empty_v: float = Field(default=6.0, gt=0.0)
    cutoff_release: float = Field(default=0.1, gt=0.0, le=1.0)
    shed_enable: bool = True
    cutoff_restore: bool = False
    arm_timeout_s: float = Field(default=10.0, gt=0.0, le=600.0)
    switch: list[Switch] = Field(min_length=1, max_length=MAX_SWITCHES)

    @model_validator(mode="after")
    def _consistent(self) -> Pdu:
        if self.bus_voltage_empty_v >= self.bus_voltage_full_v:
            raise ValueError("`bus_voltage_empty_v` must be below `bus_voltage_full_v`")
        names = [s.name for s in self.switch]
        if len(set(names)) != len(names):
            raise ValueError(f"switch names repeat: {names}")
        for kind in SINGLE_KINDS:
            if sum(s.kind == kind for s in self.switch) > 1:
                raise ValueError(f"one {kind} switch per vehicle")
        if len(self.heaters) > MAX_HEATERS:
            raise ValueError(f"at most {MAX_HEATERS} heaters")
        devices = [s.device for s in self.switch if s.device is not None]
        if len(set(devices)) != len(devices):
            raise ValueError(f"a device sits on one switch: {devices}")
        modules = [s.module for s in self.switch if s.module is not None]
        if len(set(modules)) != len(modules):
            raise ValueError(f"a module sits on one switch: {modules}")
        return self

    @property
    def heaters(self) -> list[Switch]:
        """The heater switches, in THERMAL.Setpoints order."""
        return [s for s in self.switch if s.kind == "heater"]

    def index(self, name: str) -> int:
        """The 0-based telemetry slot of a switch; raises KeyError naming the switches."""
        for slot, switch in enumerate(self.switch):
            if switch.name == name:
                return slot
        raise KeyError(f"no switch {name!r}; switches are {', '.join(self.names)}")

    @property
    def names(self) -> list[str]:
        """Switch names in slot order."""
        return [s.name for s in self.switch]

    def bus_voltage(self, soc: float) -> float:
        """Bus voltage at a state of charge: linear between the empty and full voltages."""
        soc = min(max(soc, 0.0), 1.0)
        span = self.bus_voltage_full_v - self.bus_voltage_empty_v
        return self.bus_voltage_empty_v + span * soc


def _attr(obj: object, key: str, default: object = None) -> Any:  # noqa: ANN401 - TOML or model
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def sections(doc: Mapping[str, Any]) -> dict[str, Pdu]:
    """Every vehicle's PDU from a scenario document; raises PduError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise PduError("[pdu] holds one table per spacecraft: [pdu.<vehicle>]")
    vehicles = {str(_attr(s, "name")) for s in doc.get("spacecraft", [])}
    out: dict[str, Pdu] = {}
    for vehicle, table in raw.items():
        if vehicle not in vehicles:
            raise PduError(
                f"[pdu.{vehicle}] names no spacecraft; this scenario has "
                f"{', '.join(sorted(vehicles))}"
            )
        try:
            out[str(vehicle)] = Pdu.model_validate(table)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            raise PduError(f"[pdu.{vehicle}] {where}: {first['msg']}") from None
    return out


def load(path: str | Path) -> dict[str, Pdu]:
    """Every vehicle's PDU from a scenario file; raises PduError."""
    return sections(tomllib.loads(Path(path).read_text(encoding="utf-8")))


def vehicle_pdu(doc: Mapping[str, Any], vehicle: str) -> Pdu | None:
    """One vehicle's PDU from a scenario document, or None without one."""
    return sections(doc).get(vehicle)


def gauge_ids(craft: object) -> dict[str, int]:
    """Each thermal gauge's ``GaugeId`` (1-based declaration order) by gauge name."""
    thermal = _attr(craft, "thermal")
    gauges = _attr(thermal, "gauges", []) if thermal is not None else []
    return {str(_attr(g, "name")): index for index, g in enumerate(gauges or [], start=1)}


def problems(pdu: Pdu, craft: object) -> list[str]:
    """What a PDU names that the vehicle's bskforge section lacks (model or TOML table)."""
    name = _attr(craft, "name")
    power = _attr(craft, "power")
    if power is None:
        return [f"{name}: a PDU needs [spacecraft.power]"]
    loads = _attr(power, "loads") or {}
    devices = {str(_attr(d, "name")) for d in _attr(loads, "devices", []) or []}
    modules = [str(m) for m in _attr(loads, "modules", []) or []]
    thermal = _attr(craft, "thermal")
    nodes = {str(_attr(n, "name")) for n in (_attr(thermal, "sensors", []) or [])}
    gauges = {
        str(_attr(g, "name")): str(_attr(g, "reads")) for g in (_attr(thermal, "gauges", []) or [])
    }
    effectors = [str(_attr(e, "type")) for e in _attr(craft, "effectors", []) or []]
    found: list[str] = []
    for switch in pdu.switch:
        where = f"{name} switch {switch.name!r}"
        if switch.device is not None and switch.device not in devices:
            found.append(
                f"{where}: no device {switch.device!r} in [[spacecraft.power.loads.devices]]"
            )
        if switch.module is not None and switch.module not in modules:
            found.append(
                f"{where}: [spacecraft.power.loads] modules does not list {switch.module!r}"
            )
        if switch.kind == "wheels":
            if "reactionWheels" not in effectors:
                found.append(f"{where}: the vehicle has no reaction wheels")
            elif _attr(loads, "wheels", True) is False:
                found.append(f"{where}: [spacecraft.power.loads] wheels = false builds no loads")
        if switch.kind == "housekeeping" and float(_attr(loads, "housekeeping_w", 12.0)) <= 0.0:
            found.append(f"{where}: housekeeping_w = 0 builds no housekeeping load")
        if switch.kind == "torquers" and "mtb" not in effectors:
            found.append(f"{where}: the vehicle has no magnetorquers")
        if switch.kind == "heater":
            if switch.zone not in nodes:
                found.append(f"{where}: no thermal node {switch.zone!r} to heat")
            if switch.gauge not in gauges:
                found.append(f"{where}: no temperature gauge {switch.gauge!r}")
    return found


def check_scenario(doc: Mapping[str, Any]) -> list[str]:
    """Every problem with a scenario document's PDUs, empty when they can fly."""
    try:
        found = sections(doc)
    except PduError as exc:
        return [str(exc)]
    crafts = {str(_attr(s, "name")): s for s in doc.get("spacecraft", [])}
    return [problem for v, pdu in found.items() for problem in problems(pdu, crafts[v])]
