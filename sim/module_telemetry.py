"""Telemetry from ``[[modules]]`` outputs: the scenario's ``[[telemetry.<vehicle>]]`` sets.

A set names one output message of a Basilisk module the scenario adds by class
(``[[spacecraft.modules]]`` of that vehicle, or ``[[modules]]``), or of one of the vehicle's
hinges and articulated bodies, and the payload fields to carry. Every tick the world packs
each set into one ``BSK_LINK/ModuleTelemetry`` frame: the set's 1-based id and its values
flattened in field order. bsk_link puts the frame on the bus like any other part, so it
reaches the ground, the recorder and the samples. The firmware holds no knowledge of a set:
the per-scenario COSMOS plugin names the values.

    [[telemetry.chief]]
    name = "nav_att"                  # COSMOS packet MODULE_NAV_ATT
    module = "nav"                    # chief's [[spacecraft.modules]] name = "nav"
    message = "attOutMsg"
    fields = ["omega_BN_B", "sigma_BN"]   # empty: every numeric field
    units = { omega_BN_B = "rad/s" }
    # [red_low, yellow_low, yellow_high, red_high]
    limits = { omega_BN_B = [-0.05, -0.02, 0.02, 0.05] }

A hinge or body part is named as bskforge tags it, without the vehicle: ``array``,
``array_motor``, ``gimbal``, ``drive_rotation``. Stage n of a chain is the n-th entry of a
list output, counting from 0: ``message = "spinningBodyOutMsgs[1]"``. A ``[[constraints]]``
joint the vehicle is parent or child of is named by its joint name; its switch reads
``statusInMsg`` and writes ``statusOutMsg`` (``deviceStatus`` 1 while the joint holds),
``loadOutMsg`` (the joint's force and torques) and ``peakLoadOutMsg`` (the greatest of
each since the joint last closed). A ``relativeNav`` sensor of the vehicle is named by its
``name``: it writes ``relOutMsg``, the estimated ``r_DC_H`` and ``v_DC_H`` in its target's
Hill frame, and ``statusOutMsg`` (``deviceStatus`` 1 while the estimate is fit to steer on).

A pack's module carries the messages and fields its pack declares (sim/pack_modules.py).

An array field of n values becomes items ``field[0]`` .. ``field[n-1]`` (COSMOS
``FIELD_0`` ..); a limit or unit on an array field applies to each element.
"""

from __future__ import annotations

import importlib
import math
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from sim.pack_modules import DeclaredPayload, PackModules

#: The scenario section that declares module telemetry, one list per vehicle.
SECTION = "telemetry"
#: Values one ``BSK_LINK/ModuleTelemetry`` frame carries (``BSK_LINK_MAX_MODULE_VALUES``).
MAX_VALUES = 32
#: Sets per vehicle; a set's id is its 1-based position.
MAX_SETS = 8
#: The equipment row that carries the sets (registry/parts.toml).
PART = "module_telemetry"
#: The container one set travels in.
CONTAINER = "BSK_LINK/ModuleTelemetry"

_MESSAGE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?$")
#: Class standing in for a joint's switch, which bskforge builds only with its joint.
JOINT_SWITCH = "sim.module_telemetry.JointSwitchMessages"
#: Class standing in for a relative navigation sensor, which needs its two vehicles.
RELATIVE_NAV = "sim.module_telemetry.RelativeNavMessages"
#: Payload class of each entry of a list output, for a module built without its stages.
LIST_PAYLOADS = {
    "spinningBodyOutMsgs": "HingedRigidBodyMsgPayload",
    "dualHingedRigidBodyOutMsgs": "HingedRigidBodyMsgPayload",
    "nHingedRigidBodyOutMsgs": "HingedRigidBodyMsgPayload",
    "translatingBodyOutMsgs": "LinearTranslationRigidBodyMsgPayload",
    "spinningBodyConfigLogOutMsgs": "SCStatesMsgPayload",
    "dualHingedRigidBodyConfigLogOutMsgs": "SCStatesMsgPayload",
    "nHingedRigidBodyConfigLogOutMsgs": "SCStatesMsgPayload",
    "translatingBodyConfigLogOutMsgs": "SCStatesMsgPayload",
}
_ITEM = re.compile(r"^([a-z][a-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?$")


class TelemetryError(ValueError):
    """A ``[[telemetry.<vehicle>]]`` set that does not parse or names what the scenario lacks."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TelemetrySet(_Strict):
    """One set: ``[[telemetry.<vehicle>]]``.

    Attributes:
        name: Set name; the COSMOS packet is ``MODULE_<NAME>``.
        module: A ``[[spacecraft.modules]]`` name on the vehicle, or a ``[[modules]]`` name.
        message: The module's output message.
        fields: Payload fields to carry, in order; empty carries every numeric field.
        units: Unit text per field, shown in COSMOS and the console.
        limits: ``[red_low, yellow_low, yellow_high, red_high]`` per field.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")
    module: str = Field(min_length=1)
    message: str = Field(pattern=_MESSAGE.pattern)
    fields: list[str] = Field(default_factory=list)
    units: dict[str, str] = Field(default_factory=dict)
    limits: dict[str, tuple[float, float, float, float]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> TelemetrySet:
        if len(set(self.fields)) != len(self.fields):
            raise ValueError(f"fields repeat: {self.fields}")
        for key, bounds in self.limits.items():
            if list(bounds) != sorted(bounds):
                raise ValueError(f"limits {key}: bounds must not decrease: {list(bounds)}")
        if self.fields:
            stray = sorted((set(self.units) | set(self.limits)) - set(self.fields))
            if stray:
                raise ValueError(f"units or limits name fields the set does not carry: {stray}")
        return self


@dataclass(frozen=True)
class Item:
    """One carried value: a scalar field, or one element of an array field."""

    field: str
    index: int | None

    @property
    def name(self) -> str:
        """The name samples, the console and objectives use: ``field`` or ``field[i]``."""
        return self.field if self.index is None else f"{self.field}[{self.index}]"

    @property
    def cosmos(self) -> str:
        """The COSMOS item name: ``FIELD`` or ``FIELD_I``."""
        base = self.field.upper()
        return base if self.index is None else f"{base}_{self.index}"


def split_message(message: str) -> tuple[str, int | None]:
    """Split ``outMsg`` or ``outMsgs[i]`` into the attribute and the list index."""
    match = _MESSAGE.match(message)
    if match is None:
        raise TelemetryError(f"message {message!r} is not 'name' or 'name[i]'")
    index = match.group(2)
    return match.group(1), None if index is None else int(index)


def output_message(module: Any, message: str) -> Any:  # noqa: ANN401 - SWIG objects
    """The message object ``message`` names on a built module, or None when it has none."""
    attr, index = split_message(message)
    found = getattr(module, attr, None)
    if found is not None and index is not None:
        found = found[index] if index < len(found) else None
    return found if found is not None and hasattr(found, "read") else None


def body_parts(craft: Mapping[str, Any]) -> dict[str, str]:
    """The vehicle's hinge and body parts by name, as class paths; empty when it has none."""
    if not craft.get("hinge") and not craft.get("bodies"):
        return {}
    from bskforge.build.bodies import part_classes
    from bskforge.schema.spacecraft import SpacecraftSection

    try:
        section = SpacecraftSection.model_validate(dict(craft))
    except ValidationError:
        return {}
    return part_classes(section)


def _vehicles(doc: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [s for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]


def module_entry(
    doc: Mapping[str, Any], vehicle: str, module: str, section: str = SECTION
) -> tuple[str, str]:
    """Return ``(ModelTag, class path)`` of the module a set names; raises TelemetryError.

    The vehicle's own ``[[spacecraft.modules]]`` come first, then the world's ``[[modules]]``.
    """
    craft = next((s for s in _vehicles(doc) if s.get("name") == vehicle), {})
    for entry in craft.get("modules", []):
        if isinstance(entry, Mapping) and entry.get("name") == module:
            return f"{vehicle}_{module}", str(entry.get("module"))
    for entry in doc.get("modules", []):
        if isinstance(entry, Mapping) and entry.get("name") == module:
            return module, str(entry.get("module"))
    parts = body_parts(craft)
    if module in parts:
        return f"{vehicle}_{module}", parts[module]
    joints = vehicle_joints(doc, vehicle)
    if module in joints:
        return f"{module}_switch", JOINT_SWITCH
    ranging = [
        str(s.get("name", "relnav"))
        for s in craft.get("sensors", [])
        if isinstance(s, Mapping) and s.get("type") == "relativeNav"
    ]
    if module in ranging:
        return f"{vehicle}_{module}", RELATIVE_NAV
    own = [str(e.get("name")) for e in craft.get("modules", []) if isinstance(e, Mapping)]
    own += sorted(parts) + joints + ranging
    world = [str(e.get("name")) for e in doc.get("modules", []) if isinstance(e, Mapping)]
    raise TelemetryError(
        f"[[{section}.{vehicle}]] module {module!r} is not a module, hinge, body part, "
        f"joint or relativeNav sensor of {vehicle} ({', '.join(own) or 'none'}) or a "
        f"[[modules]] entry ({', '.join(world) or 'none'})"
    )


def vehicle_joints(doc: Mapping[str, Any], vehicle: str) -> list[str]:
    """Names of the ``[[constraints]]`` joints ``vehicle`` is parent or child of."""
    return [
        str(joint.get("name"))
        for joint in doc.get("constraints", [])
        if isinstance(joint, Mapping) and vehicle in (joint.get("parent"), joint.get("child"))
    ]


class JointSwitchMessages:
    """The messages of bskforge's joint switch, for reading set layouts without a build."""

    def __init__(self) -> None:
        """Make the switch's command reader, status and load messages."""
        from Basilisk.architecture import messaging

        self.statusInMsg = messaging.DeviceStatusMsgReader()
        self.statusOutMsg = messaging.DeviceStatusMsg()
        self.loadOutMsg = messaging.ConstDynEffectorMsg()
        self.peakLoadOutMsg = messaging.ConstDynEffectorMsg()


class RelativeNavMessages:
    """The messages of bskforge's relative navigation sensor, for reading set layouts."""

    def __init__(self) -> None:
        """Make the sensor's estimate and status messages."""
        from Basilisk.architecture import messaging

        self.relOutMsg = messaging.HillRelStateMsg()
        self.statusOutMsg = messaging.DeviceStatusMsg()


def sections(doc: Mapping[str, Any]) -> dict[str, list[TelemetrySet]]:
    """Every vehicle's sets from a scenario document; raises TelemetryError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise TelemetryError("[telemetry] holds one list per spacecraft: [[telemetry.<vehicle>]]")
    names = {str(s.get("name")) for s in _vehicles(doc)}
    out: dict[str, list[TelemetrySet]] = {}
    for vehicle, tables in raw.items():
        if vehicle not in names:
            raise TelemetryError(
                f"[[telemetry.{vehicle}]] names no spacecraft; this scenario has "
                f"{', '.join(sorted(names))}"
            )
        if not isinstance(tables, list):
            raise TelemetryError(f"telemetry.{vehicle} is a list: write [[telemetry.{vehicle}]]")
        if len(tables) > MAX_SETS:
            raise TelemetryError(f"[[telemetry.{vehicle}]] has {len(tables)} sets; {MAX_SETS} fit")
        sets: list[TelemetrySet] = []
        for n, table in enumerate(tables):
            try:
                found = TelemetrySet.model_validate(table)
            except ValidationError as exc:
                first = exc.errors()[0]
                where = ".".join(str(p) for p in first.get("loc", ()))
                raise TelemetryError(
                    f"[[telemetry.{vehicle}]] set {n + 1} {where}: {first['msg']}"
                ) from None
            module_entry(doc, str(vehicle), found.module)
            sets.append(found)
        repeated = sorted({s.name for s in sets if [t.name for t in sets].count(s.name) > 1})
        if repeated:
            raise TelemetryError(f"[[telemetry.{vehicle}]] set names repeat: {repeated}")
        out[str(vehicle)] = sets
    return out


def vehicle_sets(doc: Mapping[str, Any], vehicle: str) -> list[TelemetrySet]:
    """One vehicle's sets from a scenario document; empty without any."""
    return sections(doc).get(vehicle, [])


def load(path: str | Path) -> dict[str, list[TelemetrySet]]:
    """Every vehicle's sets from a scenario file; raises TelemetryError."""
    return sections(tomllib.loads(Path(path).read_text(encoding="utf-8")))


def _flat(value: Any) -> list[float] | None:  # noqa: ANN401 - a SWIG payload attribute
    """A number or nested list of numbers as a flat list; None for anything else."""
    if isinstance(value, bool):
        return [float(value)]
    if isinstance(value, int | float):
        return [float(value)]
    if isinstance(value, list | tuple):
        out: list[float] = []
        for element in value:
            inner = _flat(element)
            if inner is None:
                return None
            out += inner
        return out
    return None


def numeric_fields(payload: Any) -> list[str]:  # noqa: ANN401 - a SWIG message payload
    """The payload's number and number-array fields, in name order."""
    names = [n for n in dir(payload) if not n.startswith("_") and n not in ("this", "thisown")]
    return [n for n in names if not callable(getattr(payload, n)) and _flat(getattr(payload, n))]


def read_values(
    tset: TelemetrySet,
    payload: Any,  # noqa: ANN401 - a SWIG message payload
) -> list[tuple[Item, float]]:
    """The set's items and values from one payload, in field order; raises TelemetryError."""
    fields = tset.fields or numeric_fields(payload)
    out: list[tuple[Item, float]] = []
    for name in fields:
        if not hasattr(payload, name):
            close = ", ".join(numeric_fields(payload)) or "none"
            raise TelemetryError(
                f"set {tset.name!r}: {type(payload).__name__} has no field {name!r} "
                f"(numeric fields: {close})"
            )
        values = _flat(getattr(payload, name))
        if values is None:
            raise TelemetryError(f"set {tset.name!r}: field {name!r} is not numeric")
        scalar = not isinstance(getattr(payload, name), list | tuple)
        out += [(Item(name, None if scalar else i), v) for i, v in enumerate(values)]
    if len(out) > MAX_VALUES:
        raise TelemetryError(
            f"set {tset.name!r} carries {len(out)} values; one frame holds {MAX_VALUES}"
        )
    if len({item.cosmos for item, _ in out}) != len(out):
        raise TelemetryError(f"set {tset.name!r}: two fields map to the same item name")
    return out


def sample(tset: TelemetrySet, payload: Any) -> dict[str, float | list[float]]:  # noqa: ANN401
    """The set's fields from one payload, scalar or flat list, as samples.jsonl keeps them."""
    out: dict[str, float | list[float]] = {}
    for item, value in read_values(tset, payload):
        if item.index is None:
            out[item.field] = value
        else:
            current = out.setdefault(item.field, [])
            assert isinstance(current, list)
            current.append(value)
    return out


def output_payload(class_path: str, message: str, packs: PackModules | None = None) -> Any:  # noqa: ANN401 - a SWIG payload
    """A zero payload of a module class's output message; raises TelemetryError.

    ``packs`` describes the pack classes, which only the world can load.
    """
    described = (packs or {}).get(class_path)
    if described is not None:
        fields = described.outputs.get(message)
        if fields is None:
            known = ", ".join(described.outputs) or "none"
            raise TelemetryError(
                f"{class_path}: its pack declares no output message {message!r} (it has {known})"
            )
        return DeclaredPayload(fields)
    module_path, _, class_name = class_path.rpartition(".")
    try:
        cls = getattr(importlib.import_module(module_path), class_name)
    except (ImportError, AttributeError) as exc:
        raise TelemetryError(
            f"cannot load module class {class_path!r}: {exc}; a pack's class needs its pack "
            "installed and its outputs in the pack's [[world.modules]]"
        ) from None
    instance = cls()
    attr, index = split_message(message)
    msg = output_message(instance, message)
    if msg is not None:
        return msg.read()
    if index is not None and attr in LIST_PAYLOADS and hasattr(instance, attr):
        from Basilisk.architecture import messaging

        return getattr(messaging, LIST_PAYLOADS[attr])()
    raise TelemetryError(f"{class_path} has no output message {message!r}")


def layout(
    doc: Mapping[str, Any], vehicle: str, tset: TelemetrySet, packs: PackModules | None = None
) -> list[Item]:
    """The items a set carries, from its module class; raises TelemetryError."""
    _tag, class_path = module_entry(doc, vehicle, tset.module)
    return [item for item, _ in read_values(tset, output_payload(class_path, tset.message, packs))]


def vehicle_layouts(
    doc: Mapping[str, Any], vehicle: str, packs: PackModules | None = None
) -> list[tuple[TelemetrySet, list[Item]]]:
    """Every set of a vehicle with its items, in set-id order; raises TelemetryError."""
    return [(tset, layout(doc, vehicle, tset, packs)) for tset in vehicle_sets(doc, vehicle)]


def parse_item(text: str) -> tuple[str, str, int | None]:
    """Split ``set.field`` or ``set.field[i]``; raises ValueError."""
    match = _ITEM.match(text)
    if match is None:
        raise ValueError(f"item {text!r} is not 'set.field' or 'set.field[i]'")
    index = match.group(3)
    return match.group(1), match.group(2), None if index is None else int(index)


def sampled_value(row: Mapping[str, Any], item: str) -> float | None:
    """One item from a sample row; an array field without an index reads as its norm."""
    tset, field, index = parse_item(item)
    value = ((row.get("modules") or {}).get(tset) or {}).get(field)
    if value is None:
        return None
    if isinstance(value, list):
        if index is None:
            return math.sqrt(sum(v * v for v in value))
        return value[index] if index < len(value) else None
    return float(value) if index is None else None


def check_item(layouts: Sequence[tuple[TelemetrySet, list[Item]]], item: str) -> str | None:
    """Why ``item`` names nothing these sets carry, or None when it does."""
    try:
        tset, field, index = parse_item(item)
    except ValueError as exc:
        return str(exc)
    found = next((items for s, items in layouts if s.name == tset), None)
    if found is None:
        return (
            f"no telemetry set {tset!r} (sets: {', '.join(s.name for s, _ in layouts) or 'none'})"
        )
    elements = [i for i in found if i.field == field]
    if not elements:
        return f"set {tset!r} carries no field {field!r}"
    if index is not None and not any(i.index == index for i in elements):
        return f"set {tset!r} field {field!r} has no element {index}"
    return None
