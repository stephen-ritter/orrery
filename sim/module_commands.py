"""Commands to module inputs: the scenario's ``[[commands.<vehicle>]]`` sets.

A set names one input message of a Basilisk module the scenario adds by class, or of one of
the vehicle's hinges and articulated bodies, and the payload fields the ground sets. The
ground sends ``BSK_LINK/MODULE_COMMAND`` with the set's 1-based id and its values in field
order; bsk_link checks the shape and forwards it, and the world writes a fresh payload (the
set's fields from the command, every other field zero) to a message it subscribes the input
to. Until the first command the input keeps what the scenario connected. The firmware holds
no knowledge of a set: the per-scenario COSMOS plugin names the values.

    [[commands.chief]]
    name = "array_target"             # COSMOS command MODULE_ARRAY_TARGET
    module = "array_motor"            # the hinge motor bskforge tags <vehicle>_array_motor
    message = "hingedBodyStateReferenceInMsg"
    fields = ["theta"]
    units = { theta = "rad" }

Parts are named as for telemetry sets; stage n of a chain is entry n of a list input,
counting from 0: ``message = "spinningBodyRefInMsgs[1]"``. A field is a number or a
one-dimensional array; an array of n values takes n command values.
"""

from __future__ import annotations

import importlib
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from sim.module_telemetry import (
    MAX_SETS,
    MAX_VALUES,
    Item,
    TelemetryError,
    TelemetrySet,
    module_entry,
    read_values,
    split_message,
)

#: The scenario section that declares module commands, one list per vehicle.
SECTION = "commands"
#: The container bsk_link forwards a command in.
CONTAINER = "BSK_LINK/ModuleCommand"
#: Payload class of each entry of a list input, for a module built without its stages.
LIST_PAYLOADS = {
    "spinningBodyRefInMsgs": "HingedRigidBodyMsgPayload",
    "translatingBodyRefInMsgs": "LinearTranslationRigidBodyMsgPayload",
}
#: Reader class suffixes Basilisk's bindings add to a message type name.
_READER_SUFFIXES = ("InMsgsVector", "Reader", "_C")


class CommandError(ValueError):
    """A ``[[commands.<vehicle>]]`` set that does not parse or names what the scenario lacks."""


class CommandSet(BaseModel):
    """One set: ``[[commands.<vehicle>]]``.

    Attributes:
        name: Set name; the COSMOS command is ``MODULE_<NAME>``.
        module: A ``[[spacecraft.modules]]`` name on the vehicle, a ``[[modules]]`` name, or
            one of the vehicle's hinge and body parts.
        message: The module's input message.
        fields: Payload fields the command sets, in order.
        units: Unit text per field, shown in COSMOS.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")
    module: str = Field(min_length=1)
    message: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(?:\[\d+\])?$")
    fields: list[str] = Field(min_length=1)
    units: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> CommandSet:
        if len(set(self.fields)) != len(self.fields):
            raise ValueError(f"fields repeat: {self.fields}")
        stray = sorted(set(self.units) - set(self.fields))
        if stray:
            raise ValueError(f"units name fields the set does not command: {stray}")
        return self

    def as_telemetry(self) -> TelemetrySet:
        """The same fields as a telemetry set, to lay its values out the same way."""
        return TelemetrySet(
            name=self.name, module=self.module, message=self.message, fields=self.fields
        )


def _vehicles(doc: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [s for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]


def sections(doc: Mapping[str, Any]) -> dict[str, list[CommandSet]]:
    """Every vehicle's sets from a scenario document; raises CommandError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise CommandError("[commands] holds one list per spacecraft: [[commands.<vehicle>]]")
    names = {str(s.get("name")) for s in _vehicles(doc)}
    out: dict[str, list[CommandSet]] = {}
    for vehicle, tables in raw.items():
        if vehicle not in names:
            raise CommandError(
                f"[[commands.{vehicle}]] names no spacecraft; this scenario has "
                f"{', '.join(sorted(names))}"
            )
        if not isinstance(tables, list):
            raise CommandError(f"commands.{vehicle} is a list: write [[commands.{vehicle}]]")
        if len(tables) > MAX_SETS:
            raise CommandError(f"[[commands.{vehicle}]] has {len(tables)} sets; {MAX_SETS} fit")
        sets: list[CommandSet] = []
        for n, table in enumerate(tables):
            try:
                found = CommandSet.model_validate(table)
            except ValidationError as exc:
                first = exc.errors()[0]
                where = ".".join(str(p) for p in first.get("loc", ()))
                raise CommandError(
                    f"[[commands.{vehicle}]] set {n + 1} {where}: {first['msg']}"
                ) from None
            try:
                module_entry(doc, str(vehicle), found.module, SECTION)
            except TelemetryError as exc:
                raise CommandError(str(exc)) from None
            sets.append(found)
        repeated = sorted({s.name for s in sets if [t.name for t in sets].count(s.name) > 1})
        if repeated:
            raise CommandError(f"[[commands.{vehicle}]] set names repeat: {repeated}")
        out[str(vehicle)] = sets
    return out


def vehicle_sets(doc: Mapping[str, Any], vehicle: str) -> list[CommandSet]:
    """One vehicle's sets from a scenario document; empty without any."""
    return sections(doc).get(vehicle, [])


def load(path: str | Path) -> dict[str, list[CommandSet]]:
    """Every vehicle's sets from a scenario file; raises CommandError."""
    return sections(tomllib.loads(Path(path).read_text(encoding="utf-8")))


def input_message(module: Any, message: str) -> Any:  # noqa: ANN401 - SWIG objects
    """The input reader ``message`` names on a built module, or None when it has none."""
    attr, index = split_message(message)
    found = getattr(module, attr, None)
    if found is not None and index is not None:
        found = found[index] if index < len(found) else None
    return found if found is not None and hasattr(found, "subscribeTo") else None


def message_type(reader: Any) -> str:  # noqa: ANN401 - a SWIG reader
    """The Basilisk message type a reader takes: ``HingedRigidBodyMsg``."""
    name = type(reader).__name__
    for suffix in _READER_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    raise CommandError(f"{name} is not a Basilisk message reader")


def input_payload(class_path: str, message: str) -> Any:  # noqa: ANN401 - a SWIG payload
    """A zero payload of a module class's input message; raises CommandError."""
    from Basilisk.architecture import messaging

    module_path, _, class_name = class_path.rpartition(".")
    try:
        cls = getattr(importlib.import_module(module_path), class_name)
    except (ImportError, AttributeError) as exc:
        raise CommandError(f"cannot load module class {class_path!r}: {exc}") from None
    instance = cls()
    attr, index = split_message(message)
    reader = input_message(instance, message)
    if reader is not None:
        return getattr(messaging, message_type(reader) + "Payload")()
    if index is not None and attr in LIST_PAYLOADS and hasattr(instance, attr):
        return getattr(messaging, LIST_PAYLOADS[attr])()
    raise CommandError(f"{class_path} has no input message {message!r}")


def items(cset: CommandSet, payload: Any) -> list[Item]:  # noqa: ANN401 - a SWIG payload
    """The values a set takes, in field order; raises CommandError."""
    try:
        found = [item for item, _ in read_values(cset.as_telemetry(), payload)]
    except TelemetryError as exc:
        raise CommandError(str(exc)) from None
    for name in cset.fields:
        value = getattr(payload, name)
        if isinstance(value, list | tuple) and any(isinstance(v, list | tuple) for v in value):
            raise CommandError(f"set {cset.name!r}: field {name!r} is not a number or a 1-D array")
    return found


def layout(doc: Mapping[str, Any], vehicle: str, cset: CommandSet) -> list[Item]:
    """The values a set takes, from its module class; raises CommandError."""
    try:
        _tag, class_path = module_entry(doc, vehicle, cset.module, SECTION)
    except TelemetryError as exc:
        raise CommandError(str(exc)) from None
    return items(cset, input_payload(class_path, cset.message))


def vehicle_layouts(doc: Mapping[str, Any], vehicle: str) -> list[tuple[CommandSet, list[Item]]]:
    """Every set of a vehicle with its values, in set-id order; raises CommandError."""
    return [(cset, layout(doc, vehicle, cset)) for cset in vehicle_sets(doc, vehicle)]


def fill(
    cset: CommandSet,
    payload: Any,  # noqa: ANN401 - a SWIG payload
    values: Sequence[float],
) -> None:
    """Write a command's values into a zero payload, in field order; raises CommandError."""
    want = items(cset, payload)
    if len(values) != len(want):
        raise CommandError(f"set {cset.name!r} takes {len(want)} values, not {len(values)}")
    position = 0
    for name in cset.fields:
        current = getattr(payload, name)
        if isinstance(current, list | tuple):
            setattr(payload, name, [float(v) for v in values[position : position + len(current)]])
            position += len(current)
        elif isinstance(current, int):
            value = float(values[position])
            if not value.is_integer():
                raise CommandError(
                    f"set {cset.name!r}: field {name!r} takes a whole number, not {value:g}"
                )
            setattr(payload, name, int(value))
            position += 1
        else:
            setattr(payload, name, float(values[position]))
            position += 1


__all__ = [
    "CONTAINER",
    "MAX_SETS",
    "MAX_VALUES",
    "SECTION",
    "CommandError",
    "CommandSet",
    "fill",
    "input_message",
    "input_payload",
    "items",
    "layout",
    "load",
    "message_type",
    "sections",
    "vehicle_layouts",
    "vehicle_sets",
]
