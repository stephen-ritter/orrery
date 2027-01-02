"""Instructor faults: what each spacecraft component can suffer, and the check on a command.

A component is named as the scenario names it: sensors by their ``name``, wheels,
thrusters and magnetorquer rods by their ``name`` or ``rw1``/``thr1``/``mtb1``… in
declaration order, ``battery`` and ``array`` for ``[spacecraft.power]``, each
``[pdu.<vehicle>]`` switch by its ``name``, ``instrument`` and ``storage`` for
``[payload.<vehicle>]``, a ``[[constraints]]`` joint by its ``name`` on its child,
``navigation`` for a craft whose own navigation has errors, ``fsw`` for the flight computer,
``device:<name>`` for each device a mission pack's mapping places, and a
``[[spacecraft.modules]]`` entry by its ``name`` when its pack declares faults for it. Every
run-control command an instructor or a scenario sends is checked here before the world
applies it, so an unknown target is refused with the names that exist.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sim.contract import MAX_DEVICE_LATENCY
from sim.memory import TABLE_NAME
from sim.pack_modules import ModuleFault, PackModules

if TYPE_CHECKING:
    from sim.payload import Payload
    from sim.pdu import Pdu

#: Link modes the link emulator applies (``sim.link_emulator.MODES``).
LINK_MODES = ("enforce", "force-link", "outage", "uplink-loss", "downlink-loss")
#: Instructor modes of a crosslink (sim/crosslinks.MODES).
CROSSLINK_MODES = ("enforce", "force-link", "outage")

#: bskforge sensor type to component kind.
SENSOR_KINDS = {
    "imuSensor": "imu",
    "starTracker": "star_tracker",
    "coarseSunSensor": "css",
    "magnetometer": "magnetometer",
    "gpsReceiver": "gnss",
    "relativeNav": "relative_nav",
}

#: bskforge's sensor name when a scenario table gives none.
SENSOR_DEFAULT_NAMES = {
    "imuSensor": "imu",
    "starTracker": "st",
    "coarseSunSensor": "css",
    "magnetometer": "magnetometer",
    "gpsReceiver": "gnss",
    "relativeNav": "relnav",
}

#: Faults per component kind, each with the unit of its ``value`` (None: takes no value).
FAULTS: dict[str, dict[str, str | None]] = {
    "wheel": {"fail": None, "friction": "N m", "torque_limit": "N m"},
    "thruster": {"stuck_on": None, "stuck_off": None},
    "torquer": {"fail": None, "stuck": None},
    "imu": {"bias": "rad/s", "noise": "rad/s", "dropout": None},
    "star_tracker": {"bias": "rad", "noise": "rad", "dropout": None, "stuck": None},
    "css": {"bias": "cosine", "noise": "cosine", "dropout": None, "stuck": None},
    "magnetometer": {"bias": "T", "noise": "T", "dropout": None, "stuck": None},
    "gnss": {"bias": "m", "noise": "m", "dropout": None, "stuck": None},
    "relative_nav": {"bias": "m", "noise": "m", "dropout": None, "stuck": None},
    "navigation": {"bias": "rad", "noise": "rad", "drift": "rad"},
    "joint": {"jam": None},
    "battery": {"degrade": "fraction of capacity"},
    "solar_array": {"degrade": "fraction of output"},
    "switch": {"stuck": None, "stuck_on": None},
    "instrument": {"stuck_off": None},
    "storage": {"partition_fail": "partition"},
    "device": {
        "silent": None,
        "stuck": None,
        "dropout": "probability per transaction",
        "latency": "steps",
        "corrupt": "probability per byte",
    },
    "fsw": {
        "app_kill": None,
        "processor_reset": None,
        "power_on_reset": None,
        "memory_upset": None,
    },
}

#: The flight computer resets control carries out, by fault: the reset type it asks for.
RESETS = {"processor_reset": "processor", "power_on_reset": "power_on"}

#: What each fault does, for the instructor's menus.
FAULT_HELP = {
    "fail": "no torque; the wheel spins down under friction",
    "friction": "adds Coulomb friction to the wheel",
    "torque_limit": "caps the wheel's motor torque",
    "stuck_on": "fires every tick and burns fuel until cleared or dry",
    "stuck_off": "never fires",
    "bias": "adds a constant offset to every reading",
    "noise": "adds Gaussian noise of this standard deviation",
    "drift": "adds an error that wanders over minutes with this standard deviation",
    "dropout": "no data (the IMU repeats its last reading: its frame clocks the barrier)",
    "stuck": "repeats the reading it had when the fault started",
    "jam": "the latches do not close when the ports meet",
    "degrade": "scales the battery capacity; charge above it is lost",
    "app_kill": "deletes one cFS app; HS or the ground restarts it with ES START_APP",
    "processor_reset": "the core restarts and keeps its critical data store and files",
    "power_on_reset": "the core restarts with its critical data store cleared; files stay",
    "memory_upset": "flips one bit of a table in memory; CS reports the miscompare",
    "partition_fail": "the storage partition (1-based) loses its data and keeps none",
    "silent": "answers nothing on its bus, and what it drives gets no command",
    "corrupt": "flips one bit of each byte it sends with this probability",
    "latency": "answers this many steps late; an I2C device answers from the world that long ago",
}

#: Help text where a fault means something else on this kind of component.
KIND_FAULT_HELP = {
    ("device", "dropout"): "loses each bus transaction with this probability",
    ("navigation", "bias"): "turns the attitude flight software reads by a constant angle",
    ("navigation", "noise"): "adds jitter of this size to the attitude flight software reads",
    ("relative_nav", "bias"): "adds an offset to the measured target, in the body frame",
    ("relative_nav", "dropout"): "sees nothing; the filter carries its estimate a while",
    ("torquer", "fail"): "the rod produces no dipole",
    ("torquer", "stuck"): "the rod holds the dipole it applied when the fault started",
    ("solar_array", "degrade"): "scales the array's conversion efficiency",
    ("switch", "stuck"): "the switch holds its position against commands and the cutoff",
    ("instrument", "stuck_off"): "the instrument produces no data when commanded to collect",
    ("switch", "stuck_on"): "the switch closes and stays closed (a heater stuck on)",
    ("device", "stuck"): "its model reads the world values it had when the fault started",
}

#: The component of a vehicle whose own navigation has ``[spacecraft.fsw.estimator.errors]``.
NAVIGATION = "navigation"
#: The kind of a pack's Basilisk module; its pack declares its faults.
MODULE = "module"
#: A mission pack device's component name is this prefix and its mapping name.
DEVICE_PREFIX = "device:"
#: Stands for every device of a pack vehicle whose devices are not known yet.
ANY_DEVICE = f"{DEVICE_PREFIX}*"

#: The table a ``memory_upset`` flips a bit of when the command names none.
UPSET_TABLE = "FCS.Limits"

#: Apps whose loss stalls the lockstep barrier, which ends the run instead of the lesson.
BARRIER_APPS = frozenset({"fcs", "bsk_link"})

#: Wheel Coulomb friction after a ``fail`` that names none, as a fraction of its torque limit.
FAIL_FRICTION_RATIO = 0.01
#: That friction on a wheel without a torque limit [N m].
FAIL_FRICTION_NM = 0.02

_APP = re.compile(r"^[a-z][a-z0-9_]{0,19}$")
#: Largest one-way delay or delay scale an instructor may set.
MAX_DELAY_S = 3600.0
#: Command kinds a scenario ``[[events]]`` action or an instructor may send.
KINDS = (
    "fault",
    "clear",
    "link",
    "crosslink",
    "delay",
    "resync",
    "note",
    "uplink",
    "frame",
    "pointing",
    "pause",
    "resume",
    "pace",
)
#: Command kinds an instructor may set for a later time.
QUEUEABLE = (
    "fault",
    "clear",
    "link",
    "crosslink",
    "delay",
    "resync",
    "note",
    "uplink",
    "frame",
    "pointing",
)


@dataclass(frozen=True)
class Component:
    """One faultable part of a spacecraft: its scenario name, kind and index within its kind."""

    name: str
    kind: str
    index: int = 0
    #: A pack module's faults; None for one whose pack is not known yet.
    declared: tuple[ModuleFault, ...] | None = ()

    @property
    def faults(self) -> dict[str, str | None]:
        """Each fault it takes and the unit of its value."""
        if self.kind == MODULE:
            return {f.fault: f.unit for f in self.declared or ()}
        return FAULTS[self.kind]

    def fault_help(self, fault: str) -> str:
        """What the fault does, for the instructor's menus."""
        for f in self.declared or ():
            if f.fault == fault:
                return f.help
        return KIND_FAULT_HELP.get((self.kind, fault)) or FAULT_HELP[fault]

    def to_json(self) -> dict[str, Any]:
        """Return the component and the faults it takes, for the instructor's menus."""
        return {
            "name": self.name,
            "kind": self.kind,
            "faults": [
                {
                    "fault": fault,
                    "unit": unit,
                    "help": self.fault_help(fault),
                }
                for fault, unit in self.faults.items()
            ],
        }


#: Components per spacecraft, in scenario order.
Catalogue = dict[str, dict[str, Component]]


def _attr(obj: object, key: str, default: object = None) -> Any:  # noqa: ANN401 - TOML or model
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def vehicle_components(
    spacecraft: object,
    pdu: Pdu | None = None,
    payload: Payload | None = None,
    devices: Sequence[str] | None = (),
    joints: Sequence[str] = (),
    modules: PackModules | None = None,
) -> dict[str, Component]:
    """Return one spacecraft's components from its bskforge section (model or TOML table).

    ``joints`` are the ``[[constraints]]`` it is the child of, ``pdu`` adds the vehicle's PDU
    switches, ``payload`` its instrument and storage, and ``devices`` its pack's devices in
    mapping order; None stands for devices not known yet. ``modules`` is what the packs say of
    their Basilisk modules; without it a pack's module stands for one that takes any fault.
    """
    out: dict[str, Component] = {}

    def add(component: Component) -> None:
        if component.name in out:
            raise ValueError(
                f"{_attr(spacecraft, 'name')}: two components named {component.name!r}"
            )
        out[component.name] = component

    wheels = thrusters = rods = 0
    for effector in _attr(spacecraft, "effectors", []) or []:
        kind = _attr(effector, "type")
        if kind == "reactionWheels":
            for device in _attr(effector, "wheels", []) or []:
                wheels += 1
                add(Component(_attr(device, "name") or f"rw{wheels}", "wheel", wheels - 1))
        elif kind == "thrusters":
            for device in _attr(effector, "thrusters", []) or []:
                thrusters += 1
                name = _attr(device, "name") or f"thr{thrusters}"
                add(Component(name, "thruster", thrusters - 1))
        elif kind == "mtb":
            for device in _attr(effector, "bars", []) or []:
                rods += 1
                add(Component(_attr(device, "name") or f"mtb{rods}", "torquer", rods - 1))
    counts: dict[str, int] = {}
    for sensor in _attr(spacecraft, "sensors", []) or []:
        kind = SENSOR_KINDS.get(str(_attr(sensor, "type")))
        if kind is None:
            continue
        index = counts.get(kind, 0)
        counts[kind] = index + 1
        name = _attr(sensor, "name") or SENSOR_DEFAULT_NAMES[str(_attr(sensor, "type"))]
        add(Component(str(name), kind, index))
    estimator = _attr(_attr(spacecraft, "fsw"), "estimator")
    if _attr(estimator, "errors") is not None:
        add(Component(NAVIGATION, "navigation"))
    if _attr(spacecraft, "power") is not None:
        add(Component("battery", "battery"))
        add(Component("array", "solar_array"))
    for index, joint in enumerate(joints):
        add(Component(joint, "joint", index))
    for index, switch in enumerate(pdu.switch if pdu is not None else []):
        add(Component(switch.name, "switch", index))
    if payload is not None:
        add(Component("instrument", "instrument"))
        add(Component("storage", "storage"))
    add(Component("fsw", "fsw"))
    for index, module in enumerate(_attr(spacecraft, "modules", []) or []):
        source, name = str(_attr(module, "module")), str(_attr(module, "name"))
        if modules is None:
            if not source.startswith(("Basilisk.", "bskforge.")) and name not in out:
                add(Component(name, MODULE, index, None))
        elif source in modules and modules[source].faults:
            add(Component(name, MODULE, index, tuple(modules[source].faults)))
    if devices is None:
        add(Component(ANY_DEVICE, "device", -1))
    for index, device in enumerate(devices or ()):
        add(Component(f"{DEVICE_PREFIX}{device}", "device", index))
    return out


def catalogue(
    spacecraft: list[Any],
    pdus: Mapping[str, Pdu] | None = None,
    payloads: Mapping[str, Payload] | None = None,
    devices: Mapping[str, Sequence[str] | None] | None = None,
    constraints: Sequence[Any] = (),
    modules: PackModules | None = None,
) -> Catalogue:
    """Return every spacecraft's components, keyed by spacecraft name.

    ``pdus`` holds each vehicle's ``[pdu.<vehicle>]`` section, for its switches,
    ``payloads`` its ``[payload.<vehicle>]`` section, ``constraints`` the scenario's joints,
    ``devices`` each pack vehicle's devices, None for a pack whose devices are not known yet,
    and ``modules`` what the packs say of their Basilisk modules, None when not known yet.
    """
    found = pdus or {}
    carried = payloads or {}
    placed = devices or {}
    return {
        str(_attr(sc, "name")): vehicle_components(
            sc,
            found.get(str(_attr(sc, "name"))),
            carried.get(str(_attr(sc, "name"))),
            placed.get(str(_attr(sc, "name")), ()),
            joints_of(constraints, str(_attr(sc, "name"))),
            modules,
        )
        for sc in spacecraft
    }


def joints_of(constraints: Sequence[Any], vehicle: str) -> list[str]:
    """Return the names of the joints that close on capture and ``vehicle`` is the child of."""
    return [
        str(_attr(joint, "name"))
        for joint in constraints or ()
        if _attr(joint, "child") == vehicle and _attr(joint, "capture") is not None
    ]


def catalogue_json(found: Catalogue) -> dict[str, list[dict[str, Any]]]:
    """Return the catalogue as JSON-ready data."""
    return {
        v: [c.to_json() for c in comps.values() if c.name != ANY_DEVICE and c.declared is not None]
        for v, comps in found.items()
    }


def _vehicle(command: Mapping[str, Any], found: Catalogue, allow_all: bool = False) -> str:
    vehicle = command.get("vehicle")
    if allow_all and vehicle == "all":
        return "all"
    if not isinstance(vehicle, str) or vehicle not in found:
        valid = ", ".join(sorted(found)) + (", all" if allow_all else "")
        raise ValueError(f"no spacecraft {vehicle!r}; this run has {valid}")
    return vehicle


def _component(command: Mapping[str, Any], vehicle: str, found: Catalogue) -> Component:
    name = command.get("component")
    comps = found[vehicle]
    if isinstance(name, str) and name not in comps and ANY_DEVICE in comps:
        if name.startswith(DEVICE_PREFIX) and len(name) > len(DEVICE_PREFIX):
            return Component(name, "device", -1)
    if not isinstance(name, str) or name not in comps:
        named = ", ".join(c for c in comps if c != ANY_DEVICE)
        raise ValueError(f"{vehicle} has no component {name!r}; it has {named}")
    return comps[name]


def _value(fault: str, raw: object) -> float | list[float] | None:
    """Check a fault's value: a number, or three numbers for a vector reading."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"{fault} value is a number, not {raw!r}")
    if isinstance(raw, int | float):
        if not math.isfinite(raw):
            raise ValueError(f"{fault} value must be finite, not {raw!r}")
        return float(raw)
    if isinstance(raw, list | tuple) and len(raw) == 3:
        values = [_value(fault, v) for v in raw]
        return [float(v) for v in values if isinstance(v, float)]
    raise ValueError(f"{fault} value is a number or three numbers, not {raw!r}")


def check_fault(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``fault`` command in canonical form, or raise ValueError naming what is valid."""
    vehicle = _vehicle(command, found)
    component = _component(command, vehicle, found)
    fault = command.get("fault")
    if component.kind == MODULE:
        return _module_fault(command, vehicle, component)
    allowed = component.faults
    if fault not in allowed:
        raise ValueError(
            f"{vehicle} {component.name} ({component.kind}) takes faults "
            f"{', '.join(allowed)}, not {fault!r}"
        )
    unit = allowed[fault]
    value = _value(fault, command.get("value"))
    out: dict[str, Any] = {
        "kind": "fault",
        "vehicle": vehicle,
        "component": component.name,
        "fault": fault,
    }
    if unit is not None:
        if value is None:
            raise ValueError(f"{fault} on {vehicle} {component.name} needs a value in {unit}")
        if isinstance(value, list) and fault in (
            "friction",
            "torque_limit",
            "degrade",
            "noise",
            "drift",
            "corrupt",
            "dropout",
            "latency",
        ):
            raise ValueError(f"{fault} takes one number, not {value!r}")
        scalar = value if isinstance(value, float) else None
        if fault in ("friction", "noise", "drift") and scalar is not None and scalar < 0:
            raise ValueError(f"{fault} must not be negative, not {scalar:g}")
        if fault == "torque_limit" and scalar is not None and scalar <= 0:
            raise ValueError(f"torque_limit must be positive, not {scalar:g}")
        if fault == "degrade" and scalar is not None and not 0 < scalar <= 1:
            raise ValueError(f"degrade is a fraction in (0, 1], not {scalar:g}")
        if fault == "corrupt" and (scalar is None or not 0 < scalar <= 1):
            raise ValueError(f"corrupt is a probability in (0, 1], not {value!r}")
        if fault == "dropout" and (scalar is None or not 0 < scalar <= 1):
            raise ValueError(f"dropout is a probability in (0, 1], not {value!r}")
        if fault == "latency" and (
            scalar is None or scalar != int(scalar) or not 1 <= scalar <= MAX_DEVICE_LATENCY
        ):
            raise ValueError(f"latency is whole steps, 1 to {MAX_DEVICE_LATENCY}, not {value!r}")
        if fault == "partition_fail" and (scalar is None or scalar < 1 or scalar != int(scalar)):
            raise ValueError(f"partition_fail names a partition, 1 or more, not {value!r}")
        out["value"] = value
    elif fault == "fail" and value is not None:
        if not isinstance(value, float) or value < 0:
            raise ValueError(f"fail takes a friction in N m (>= 0), not {value!r}")
        out["value"] = value
    elif value is not None:
        raise ValueError(f"{fault} takes no value")
    if fault == "app_kill":
        app = command.get("app")
        if not isinstance(app, str) or not _APP.match(app):
            raise ValueError('app_kill needs the cFS app\'s name, e.g. app = "gs_tcp"')
        if app in BARRIER_APPS:
            raise ValueError(
                f"{app} acks the lockstep barrier; without it the world stalls and the run "
                "ends. Kill another app, or use processor_reset"
            )
        out["app"] = app
    if fault == "memory_upset":
        out.update(_upset(command))
    return out


def _module_fault(command: Mapping[str, Any], vehicle: str, component: Component) -> dict[str, Any]:
    """A ``fault`` command on a pack's module, checked against what its pack declares."""
    fault, raw = command.get("fault"), command.get("value")
    out: dict[str, Any] = {
        "kind": "fault",
        "vehicle": vehicle,
        "component": component.name,
        "fault": fault,
    }
    value = _value(str(fault), raw)
    if component.declared is None:
        return out if value is None else {**out, "value": value}
    if fault not in component.faults:
        raise ValueError(
            f"{vehicle} {component.name} takes faults {', '.join(component.faults)}, not {fault!r}"
        )
    unit = component.faults[str(fault)]
    if unit is None:
        if value is not None:
            raise ValueError(f"{fault} takes no value")
        return out
    if not isinstance(value, float):
        raise ValueError(f"{fault} on {vehicle} {component.name} needs one number in {unit}")
    return {**out, "value": value}


def _upset(command: Mapping[str, Any]) -> dict[str, Any]:
    """The table, byte and bit a ``memory_upset`` flips; a bit of FCS.Limits by default."""
    table = command.get("table", UPSET_TABLE)
    if not isinstance(table, str) or re.match(TABLE_NAME, table) is None:
        raise ValueError(f'memory_upset names a table as APP.Name, e.g. table = "{UPSET_TABLE}"')
    offset, bit = command.get("offset", 0), command.get("bit", 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"memory_upset offset is a byte offset, 0 or more, not {offset!r}")
    if isinstance(bit, bool) or not isinstance(bit, int) or not 0 <= bit <= 7:
        raise ValueError(f"memory_upset bit is 0 to 7, not {bit!r}")
    return {"table": table, "offset": offset, "bit": bit}


def check_clear(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``clear`` command in canonical form; without ``fault`` it clears them all."""
    vehicle = _vehicle(command, found)
    component = _component(command, vehicle, found)
    if component.kind == "fsw":
        raise ValueError(
            f"flight software faults on {vehicle} do not clear: HS or the ground restarts a killed "
            f"app with ES START_APP, the ground reloads an upset table, or send "
            f"`inject {vehicle} fsw processor_reset`"
        )
    fault = command.get("fault")
    out: dict[str, Any] = {"kind": "clear", "vehicle": vehicle, "component": component.name}
    if fault is not None:
        if component.declared is not None and fault not in component.faults:
            raise ValueError(
                f"{vehicle} {component.name} has no fault {fault!r} to clear; it takes "
                f"{', '.join(component.faults)}"
            )
        out["fault"] = fault
    return out


def check_link(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``link`` command in canonical form."""
    vehicle = _vehicle(command, found, allow_all=True)
    mode = command.get("mode")
    if mode not in LINK_MODES:
        raise ValueError(f"link mode is one of {', '.join(LINK_MODES)}, not {mode!r}")
    note = command.get("note", "")
    if not isinstance(note, str):
        raise ValueError("a link note is text")
    return {"kind": "link", "vehicle": vehicle, "mode": mode, "note": note}


def check_crosslink(command: Mapping[str, Any]) -> dict[str, Any]:
    """Return a ``crosslink`` command in canonical form; the world checks the link's name."""
    link = command.get("link")
    if not isinstance(link, str) or not link:
        raise ValueError("a crosslink command names its [crosslink.<name>] link")
    mode = command.get("mode")
    if mode not in CROSSLINK_MODES:
        raise ValueError(f"crosslink mode is one of {', '.join(CROSSLINK_MODES)}, not {mode!r}")
    note = command.get("note", "")
    if not isinstance(note, str):
        raise ValueError("a crosslink note is text")
    return {"kind": "crosslink", "link": link, "mode": mode, "note": note}


def check_delay(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``delay`` command in canonical form: a fixed delay, a scale, or neither.

    Neither returns the link to its light time; a scale of 0 turns the delay off.
    """
    vehicle = _vehicle(command, found, allow_all=True)
    scale, fixed = command.get("scale"), command.get("fixed_s")
    if scale is not None and fixed is not None:
        raise ValueError("a delay is a fixed_s or a scale, not both")
    for name, value in (("scale", scale), ("fixed_s", fixed)):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"delay {name} is a number, not {value!r}")
        if not 0 <= value <= MAX_DELAY_S:
            raise ValueError(f"delay {name} is between 0 and {MAX_DELAY_S:g}, not {value!r}")
    out: dict[str, Any] = {"kind": "delay", "vehicle": vehicle}
    if fixed is not None:
        out["fixed_s"] = float(fixed)
    else:
        out["scale"] = 1.0 if scale is None else float(scale)
    return out


def check_resync(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``resync`` command (the station resyncs the command count) in canonical form."""
    return {"kind": "resync", "vehicle": _vehicle(command, found, allow_all=True)}


def check_note(command: Mapping[str, Any]) -> dict[str, Any]:
    """Return a ``note`` command in canonical form."""
    text = command.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("a note needs text")
    return {"kind": "note", "text": text.strip()}


def _arguments(what: str, raw: object) -> dict[str, Any]:
    """Check named command arguments: a number, a state name, or a list of numbers each."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{what} is a table of named values, not {raw!r}")
    out: dict[str, Any] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", name):
            raise ValueError(f"{what}: {name!r} is not a field name")
        items = value if isinstance(value, list) else [value]
        for item in items:
            ok = isinstance(item, str) and not isinstance(value, list)
            ok = ok or (isinstance(item, int | float) and not isinstance(item, bool))
            if not ok or (isinstance(item, float) and not math.isfinite(item)):
                raise ValueError(f"{what}: {name} needs a number, a state name or numbers")
        out[name] = list(value) if isinstance(value, list) else value
    return out


def check_uplink(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return an ``uplink`` command (a ground command and its payload fields) in canonical form."""
    vehicle = _vehicle(command, found)
    packet = command.get("packet")
    if not isinstance(packet, str) or not re.match(r"^[A-Z][A-Z0-9_]*$", packet):
        raise ValueError(f"uplink needs a command packet name such as FCS_CMD, not {packet!r}")
    fc = command.get("fc", 0)
    if isinstance(fc, bool) or not isinstance(fc, int) or not 0 <= fc <= 127:
        raise ValueError(f"uplink function code is an integer in [0, 127], not {fc!r}")
    out = {"kind": "uplink", "vehicle": vehicle, "packet": packet, "fc": fc}
    args = _arguments("uplink args", command.get("args"))
    return {**out, "args": args} if args else out


def check_frame(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``frame`` command (one whole CCSDS command packet in hex) in canonical form."""
    vehicle = _vehicle(command, found)
    text = command.get("data")
    try:
        data = bytes.fromhex(text) if isinstance(text, str) else b""
    except ValueError:
        data = b""
    if len(data) < 7 or data[0] >> 4 != 1:
        raise ValueError(f"frame needs one CCSDS command packet in hex, not {text!r}")
    declared = int.from_bytes(data[4:6], "big") + 7
    if len(data) != declared:
        raise ValueError(f"frame holds {len(data)} bytes, but its header declares {declared}")
    return {"kind": "frame", "vehicle": vehicle, "data": data.hex()}


def check_pointing(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``pointing`` command (SET_POINTING by mode name) in canonical form."""
    vehicle = _vehicle(command, found)
    mode = command.get("mode")
    if not isinstance(mode, str) or not re.match(r"^[a-z][a-z0-9_]*$", mode):
        raise ValueError(f"pointing needs a mode name such as inertial_hold, not {mode!r}")
    out = {"kind": "pointing", "vehicle": vehicle, "mode": mode}
    params = _arguments("pointing params", command.get("params"))
    return {**out, "params": params} if params else out


def check_later(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return a ``later`` command in canonical form: an action and when it fires.

    ``at`` is simulated seconds from the start of the run, ``in_s`` from the tick it is taken.
    """
    action = command.get("action")
    if not isinstance(action, Mapping) or action.get("kind") not in QUEUEABLE:
        raise ValueError(f"later needs an action of kind {', '.join(QUEUEABLE)}")
    given = [key for key in ("at", "in_s") if command.get(key) is not None]
    if len(given) != 1:
        raise ValueError("later needs exactly one of `at` or `in_s`")
    when = command[given[0]]
    if isinstance(when, bool) or not isinstance(when, int | float) or not math.isfinite(when):
        raise ValueError(f"{given[0]} is a number of seconds, not {when!r}")
    if when <= 0:
        raise ValueError(f"{given[0]} is more than 0 s, not {when:g}")
    return {"kind": "later", given[0]: float(when), "action": check_command(action, found)}


def check_cancel(command: Mapping[str, Any]) -> dict[str, Any]:
    """Return a ``cancel`` command, which names a queued command by its id."""
    ident = command.get("id")
    if not isinstance(ident, str) or not ident:
        raise ValueError("cancel needs the id of a command set for later")
    return {"kind": "cancel", "id": ident}


def check_command(command: Mapping[str, Any], found: Catalogue) -> dict[str, Any]:
    """Return any instructor command in canonical form; time commands pass through."""
    kind = command.get("kind")
    if kind == "fault":
        return check_fault(command, found)
    if kind == "clear":
        return check_clear(command, found)
    if kind == "link":
        return check_link(command, found)
    if kind == "crosslink":
        return check_crosslink(command)
    if kind == "delay":
        return check_delay(command, found)
    if kind == "resync":
        return check_resync(command, found)
    if kind == "note":
        return check_note(command)
    if kind == "uplink":
        return check_uplink(command, found)
    if kind == "frame":
        return check_frame(command, found)
    if kind == "pointing":
        return check_pointing(command, found)
    if kind == "later":
        return check_later(command, found)
    if kind == "cancel":
        return check_cancel(command)
    if kind in ("pause", "resume", "pace"):
        return dict(command)
    raise ValueError(f"unknown command kind {kind!r}; known: {', '.join(KINDS)}")
