"""Flight-software table images: layouts, bounds, scenario defaults and the cFE file format.

Each :class:`TableSpec` mirrors one table an orrery app registers: its EDS data type
(``orrery_defs/eds``), its C struct and validator bounds (``fcs_tbl.h``) and the default
image the firmware ships. ``codegen/emit_tables.py`` writes the defaults into the
vehicle's build; this module also builds and reads table files for ground loads and dumps.

    python -m sim.fsw_tables defaults [--scenario S --vehicle V]   print the defaults as TOML
    python -m sim.fsw_tables build VALUES.toml [--out DIR]         one image per table named
    python -m sim.fsw_tables show FILE.tbl                         decode an image or a dump
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from sim.payload import MAX_TARGETS, PayloadError, mode_ids, vehicle_payload
from sim.pdu import PduError, gauge_ids, vehicle_pdu

Value = float | int
Values = dict[str, Value | list[Value]]

# cFE file header (CFE_FS_Header_t) and table header (CFE_TBL_File_Hdr_t), big-endian.
CFE_MAGIC = 0x63464531  # 'cFE1'
CFE_SUBTYPE_TBL = 8
CFE_FS_HDR_BYTES = 64
CFE_TBL_HDR_BYTES = 52
SPACECRAFT_ID = 0x42  # targets.cmake SPACECRAFT_ID, as elf2cfetbl writes it
PROCESSOR_ID = 1
DESCRIPTION_BYTES = 32
TABLE_NAME_BYTES = 40
#: The description cFE TBL writes into every DUMP file.
DUMP_DESCRIPTION = "Table Dump Image"

#: Wheel trip point as a fraction of the slowest wheel's rated speed.
WHEEL_LIMIT_FRACTION = 0.95
#: B-dot sizing: the weakest rod saturates at this field rate [T/s] (30 uT at 1 deg/s).
BDOT_SATURATION_FIELD_RATE = 3.0e-5 * 0.0175
#: Unloading stops within this fraction of one wheel's momentum capacity of the target.
UNLOAD_STOP_FRACTION = 0.1


class TableError(ValueError):
    """A table name, field or value the flight software would not accept."""


@dataclass(frozen=True)
class Field:
    """One table entry: its C type, element count and the validator's accepted range.

    ``low_included`` selects ``[low, high]``; otherwise the range is ``(low, high]``.
    """

    name: str
    ctype: str  # "f64" or "u32"
    default: Value | tuple[Value, ...]
    low: float
    high: float
    unit: str
    count: int = 1
    low_included: bool = False

    @property
    def fmt(self) -> str:
        """The struct format of one element."""
        return {"f64": "d", "u32": "I"}[self.ctype]

    def rule(self) -> str:
        """The range in the words the flight validator uses."""
        return f"{'[' if self.low_included else '('}{self.low:g}, {self.high:g}]"

    def problem(self, value: Value) -> str | None:
        """Why ``value`` would be refused, or None when it is accepted."""
        if self.ctype == "u32":
            if isinstance(value, bool) or not isinstance(value, int):
                return f"needs an integer, got {value!r}"
            if not 0 <= value < 2**32:
                return f"{value} does not fit in 32 bits"
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"needs a number, got {value!r}"
        number = float(value)
        above = number >= self.low if self.low_included else number > self.low
        if not math.isfinite(number) or not above or number > self.high:
            return f"{value:g} outside {self.rule()}"
        return None


@dataclass(frozen=True)
class TableSpec:
    """One registered table: its cFE name, EDS type, default file and fields in order."""

    name: str  # "FCS.Gains"
    eds_type: str  # "FCS/GainsTable"
    file: str  # the default image's onboard path
    description: str
    fields: tuple[Field, ...]
    #: Rules across fields the flight validator also holds; returns the refusals.
    check: Callable[[Mapping[str, Any]], list[str]] | None = None
    #: Telemetry packet carrying the table's ``<NAME>_CRC`` and ``<NAME>_UPDATES``;
    #: empty means the owner's ``<APP>_HK_TLM``.
    packet: str = ""

    @property
    def size(self) -> int:
        """The table's size in bytes, as registered."""
        return struct.calcsize(self.layout())

    def layout(self) -> str:
        """The little-endian struct format of the whole table."""
        return "<" + "".join(f"{f.count}{f.fmt}" if f.count > 1 else f.fmt for f in self.fields)

    def defaults(self) -> Values:
        """The spec's own default values."""
        return {
            f.name: list(f.default) if isinstance(f.default, tuple) else f.default
            for f in self.fields
        }

    def problems(self, values: Mapping[str, Any]) -> list[str]:
        """Every field the flight validator would refuse, as ``Field[i]: reason``."""
        found = []
        for field in self.fields:
            got = values.get(field.name)
            items = got if field.count > 1 else [got]
            if not isinstance(items, list) or len(items) != field.count:
                found.append(f"{field.name}: needs {field.count} values, got {got!r}")
                continue
            for i, item in enumerate(items):
                why = field.problem(cast("Value", item))
                if why:
                    label = f"{field.name}[{i}]" if field.count > 1 else field.name
                    found.append(f"{label}: {why}")
        unknown = sorted(set(values) - {f.name for f in self.fields})
        found.extend(f"{key}: not a field of {self.name}" for key in unknown)
        if not found and self.check is not None:
            found.extend(self.check(values))
        return found

    def pack(self, values: Mapping[str, Any]) -> bytes:
        """The table's bytes; values are type-checked, not range-checked."""
        flat: list[Value] = []
        for field in self.fields:
            got = values[field.name]
            items = got if field.count > 1 else [got]
            if not isinstance(items, list) or len(items) != field.count:
                raise TableError(f"{self.name} {field.name}: needs {field.count} values")
            for item in items:
                flat.append(int(item) if field.ctype == "u32" else float(item))
        try:
            return struct.pack(self.layout(), *flat)
        except struct.error as exc:
            raise TableError(f"{self.name}: {exc}") from exc

    def unpack(self, data: bytes) -> Values:
        """Field values from the table's bytes."""
        if len(data) != self.size:
            raise TableError(f"{self.name} holds {self.size} B, got {len(data)} B")
        flat = list(struct.unpack(self.layout(), data))
        out: Values = {}
        for field in self.fields:
            items, flat = flat[: field.count], flat[field.count :]
            out[field.name] = items if field.count > 1 else items[0]
        return out


GAINS = TableSpec(
    name="FCS.Gains",
    eds_type="FCS/GainsTable",
    file="/cf/fcs_gains.tbl",
    description="FCS rate-damping gains",
    fields=(Field("Kp", "f64", (60.0, 50.0, 45.0), 0.0, 2000.0, "N m per rad/s", count=3),),
)

LIMITS = TableSpec(
    name="FCS.Limits",
    eds_type="FCS/LimitsTable",
    file="/cf/fcs_limits.tbl",
    description="FCS supervisor limits",
    fields=(
        Field("WheelLimit", "f64", 596.6, 0.0, 10000.0, "rad/s"),
        Field("SensorStallBeats", "u32", 2, 1, 60, "beats", low_included=True),
        Field("OnboardMaxAge", "u32", 5, 0, 60, "frames", low_included=True),
        Field("BurnMaxForceN", "f64", 100.0, 0.0, 10000.0, "N"),
        Field("BurnMaxDurationS", "f64", 900.0, 0.0, 86400.0, "s"),
        Field("SlewDoneDeg", "f64", 0.5, 0.0, 180.0, "deg"),
        Field("SlewDoneRateDps", "f64", 0.05, 0.0, 10.0, "deg/s"),
        Field("SlewTimeoutS", "f64", 300.0, 0.0, 86400.0, "s"),
        Field("SlewRearmDeg", "f64", 0.5, 0.0, 180.0, "deg"),
        Field("PropArmTimeoutS", "f64", 60.0, 0.0, 600.0, "s"),
    ),
)

MOMENTUM = TableSpec(
    name="FCS.Momentum",
    eds_type="FCS/MomentumTable",
    file="/cf/fcs_momentum.tbl",
    description="FCS detumble and unloading",
    fields=(
        Field("BdotGain", "f64", 1.0e4, 0.0, 1.0e12, "A m^2 s/T"),
        Field("DetumbleExitRateDps", "f64", 0.5, 0.0, 10.0, "deg/s"),
        Field("DetumbleExitFrames", "u32", 30, 1, 3600, "frames", low_included=True),
        Field("UnloadEnable", "u32", 1, 0, 1, "0 or 1", low_included=True),
        Field("UnloadGain", "f64", 0.01, 0.0, 10.0, "1/s"),
        Field("UnloadStopNms", "f64", 0.01, 0.0, 1000.0, "N m s"),
        Field(
            "UnloadTargetNms",
            "f64",
            (0.0, 0.0, 0.0),
            -1000.0,
            1000.0,
            "N m s",
            count=3,
            low_included=True,
        ),
    ),
)

#: Switch slots in EPS.Shed (``BSK_LINK_MAX_SWITCHES``) and heater slots in THERMAL.Setpoints.
SWITCH_SLOTS = 8
HEATER_SLOTS = 4


def _shed_rules(values: Mapping[str, Any]) -> list[str]:
    found = []
    for slot in range(SWITCH_SLOTS):
        below = float(values["ShedBelowSoc"][slot])
        above = float(values["RestoreAboveSoc"][slot])
        if values["ShedPriority"][slot] and below <= 0.0:
            found.append(f"ShedBelowSoc[{slot}]: a shed priority needs a threshold above 0")
        if above and above <= below:
            found.append(f"RestoreAboveSoc[{slot}]: {above:g} must exceed ShedBelowSoc {below:g}")
    return found


def _setpoint_rules(values: Mapping[str, Any]) -> list[str]:
    found = []
    for slot in range(HEATER_SLOTS):
        if not values["Switch"][slot]:
            continue
        low, high = float(values["LowC"][slot]), float(values["HighC"][slot])
        if low >= high:
            found.append(f"LowC[{slot}]: {low:g} must be below HighC {high:g}")
        if not values["GaugeId"][slot]:
            found.append(f"GaugeId[{slot}]: a heater needs the gauge its thermostat reads")
    return found


SHED = TableSpec(
    name="EPS.Shed",
    eds_type="EPS/ShedTable",
    file="/cf/eps_shed.tbl",
    description="EPS load shedding",
    fields=(
        Field("ArmTimeoutS", "f64", 10.0, 0.0, 600.0, "s"),
        Field("ShedBelowSoc", "f64", (0.0,) * SWITCH_SLOTS, 0.0, 1.0, "-", SWITCH_SLOTS, True),
        Field("RestoreAboveSoc", "f64", (0.0,) * SWITCH_SLOTS, 0.0, 1.0, "-", SWITCH_SLOTS, True),
        Field("ShedEnable", "u32", 1, 0, 1, "0 or 1", low_included=True),
        Field("ShedPersistFrames", "u32", 3, 1, 3600, "frames", low_included=True),
        Field(
            "ShedPriority", "u32", (0,) * SWITCH_SLOTS, 0, SWITCH_SLOTS, "order", SWITCH_SLOTS, True
        ),
        Field("CutoffRestore", "u32", 0, 0, 1, "0 or 1", low_included=True),
    ),
    check=_shed_rules,
)

SETPOINTS = TableSpec(
    name="THERMAL.Setpoints",
    eds_type="THERMAL/SetpointsTable",
    file="/cf/thermal_sp.tbl",
    description="THERMAL heater thermostats",
    fields=(
        Field("LowC", "f64", (0.0,) * HEATER_SLOTS, -100.0, 150.0, "deg C", HEATER_SLOTS, True),
        Field("HighC", "f64", (0.0,) * HEATER_SLOTS, -100.0, 150.0, "deg C", HEATER_SLOTS, True),
        Field("Switch", "u32", (0,) * HEATER_SLOTS, 0, SWITCH_SLOTS, "slot", HEATER_SLOTS, True),
        Field("GaugeId", "u32", (0,) * HEATER_SLOTS, 0, 255, "gauge", HEATER_SLOTS, True),
        Field("Control", "u32", (0,) * HEATER_SLOTS, 0, 1, "0 or 1", HEATER_SLOTS, True),
    ),
    check=_setpoint_rules,
)


def _target_rules(values: Mapping[str, Any]) -> list[str]:
    """Every target in use names a pointing mode."""
    count = int(values["TargetCount"])
    return [
        f"ModeId[{slot}]: target {slot + 1} needs its pointing mode"
        for slot in range(count)
        if not values["ModeId"][slot]
    ]


TARGETS = TableSpec(
    name="PAYLOAD.Targets",
    eds_type="PAYLOAD/TargetsTable",
    file="/cf/payload_tg.tbl",
    description="PAYLOAD ground targets",
    fields=(
        Field("MaxErrorDeg", "f64", 2.0, 0.0, 180.0, "deg"),
        Field("MaxCollectS", "f64", 60.0, 0.0, 3600.0, "s"),
        Field("TargetCount", "u32", 0, 0, MAX_TARGETS, "targets", low_included=True),
        Field("ModeId", "u32", (0,) * MAX_TARGETS, 0, 255, "mode", MAX_TARGETS, True),
    ),
    check=_target_rules,
)

#: Packet rules in GS_TCP.Filter.
FILTER_SLOTS = 16


def _filter_rules(values: Mapping[str, Any]) -> list[str]:
    """A message id appears once."""
    ids = [int(m) for m in values["MsgId"] if int(m)]
    return [f"MsgId 0x{m:04X} has two rules" for m in sorted({m for m in ids if ids.count(m) > 1})]


FILTER = TableSpec(
    name="GS_TCP.Filter",
    eds_type="GS_TCP/FilterTable",
    file="/cf/gs_tcp_flt.tbl",
    description="GS_TCP downlink packet filter",
    fields=(
        Field("MsgId", "u32", (0,) * FILTER_SLOTS, 0, 0xFFFF, "MsgId", FILTER_SLOTS, True),
        Field("Every", "u32", (0,) * FILTER_SLOTS, 0, 65535, "1 in N", FILTER_SLOTS, True),
    ),
    check=_filter_rules,
    packet="GS_TCP_VCC_TLM",
)

TABLES: dict[str, TableSpec] = {
    spec.name: spec for spec in (GAINS, LIMITS, MOMENTUM, SHED, SETPOINTS, TARGETS, FILTER)
}


def spec_for(name: str) -> TableSpec:
    """The spec of a registered table, by its cFE name."""
    try:
        return TABLES[name]
    except KeyError:
        raise TableError(f"no table {name!r}; tables are {', '.join(TABLES)}") from None


def scenario_defaults(scenario: Path, vehicle: str) -> dict[str, Values]:
    """Default values per table for one spacecraft of a scenario.

    The wheel trip point is a fraction of the slowest wheel's rated speed; a spacecraft
    with no wheels keeps the spec default. The B-dot gain saturates the weakest rod at
    ``BDOT_SATURATION_FIELD_RATE``, and unloading stops within ``UNLOAD_STOP_FRACTION`` of
    one wheel's capacity. EPS.Shed and THERMAL.Setpoints come from ``[pdu.<vehicle>]`` and
    PAYLOAD.Targets from ``[payload.<vehicle>]``.
    Every other value is the spec default.
    """
    doc = tomllib.loads(scenario.read_text(encoding="utf-8"))
    craft = next(
        (s for s in doc.get("spacecraft", []) if isinstance(s, dict) and s.get("name") == vehicle),
        None,
    )
    if craft is None:
        raise TableError(f"{scenario.name} has no spacecraft {vehicle!r}")
    values = {name: spec.defaults() for name, spec in TABLES.items()}
    speeds = [
        float(wheel["max_speed"])
        for effector in craft.get("effectors", [])
        if isinstance(effector, dict) and effector.get("type") == "reactionWheels"
        for wheel in effector.get("wheels", [])
        if isinstance(wheel, dict) and "max_speed" in wheel
    ]
    if speeds:
        values[LIMITS.name]["WheelLimit"] = round(WHEEL_LIMIT_FRACTION * min(speeds), 1)
    ratings = [
        float(bar.get("max_dipole", 0.12))
        for effector in craft.get("effectors", [])
        if isinstance(effector, dict) and effector.get("type") == "mtb"
        for bar in effector.get("bars", [])
        if isinstance(bar, dict)
    ]
    if ratings:
        gain = min(ratings) / BDOT_SATURATION_FIELD_RATE
        values[MOMENTUM.name]["BdotGain"] = float(f"{gain:.3g}")
    wheel_sets = [
        effector
        for effector in craft.get("effectors", [])
        if isinstance(effector, dict) and effector.get("type") == "reactionWheels"
    ]
    if wheel_sets:
        inertia = min(float(effector.get("inertia", 0.01)) for effector in wheel_sets)
        rated = min(speeds) if speeds else 5500.0
        stop = UNLOAD_STOP_FRACTION * inertia * rated
        values[MOMENTUM.name]["UnloadStopNms"] = float(f"{stop:.3g}")
    _pdu_defaults(doc, craft, vehicle, values)
    _payload_defaults(doc, vehicle, values)
    for name, table in values.items():
        problems = TABLES[name].problems(table)
        if problems:
            raise TableError(f"{vehicle} {name}: " + "; ".join(problems))
    return values


def _pdu_defaults(
    doc: Mapping[str, Any], craft: Mapping[str, Any], vehicle: str, values: dict[str, Values]
) -> None:
    try:
        pdu = vehicle_pdu(doc, vehicle)
    except PduError as exc:
        raise TableError(str(exc)) from exc
    if pdu is None:
        return
    shed = values[SHED.name]
    shed["ArmTimeoutS"] = pdu.arm_timeout_s
    shed["ShedEnable"] = int(pdu.shed_enable)
    shed["CutoffRestore"] = int(pdu.cutoff_restore)
    pad = SWITCH_SLOTS - len(pdu.switch)
    shed["ShedPriority"] = [s.shed_priority for s in pdu.switch] + [0] * pad
    shed["ShedBelowSoc"] = [s.shed_below for s in pdu.switch] + [0.0] * pad
    shed["RestoreAboveSoc"] = [s.restore_above for s in pdu.switch] + [0.0] * pad
    gauges = gauge_ids(craft)
    heaters = pdu.heaters
    pad = HEATER_SLOTS - len(heaters)
    setpoints = values[SETPOINTS.name]
    setpoints["Switch"] = [pdu.index(h.name) + 1 for h in heaters] + [0] * pad
    setpoints["GaugeId"] = [gauges.get(str(h.gauge), 0) for h in heaters] + [0] * pad
    setpoints["LowC"] = [float(h.low_c or 0.0) for h in heaters] + [0.0] * pad
    setpoints["HighC"] = [float(h.high_c or 0.0) for h in heaters] + [0.0] * pad
    setpoints["Control"] = [1] * len(heaters) + [0] * pad


def _payload_defaults(doc: Mapping[str, Any], vehicle: str, values: dict[str, Values]) -> None:
    try:
        payload = vehicle_payload(doc, vehicle)
    except PayloadError as exc:
        raise TableError(str(exc)) from exc
    if payload is None:
        return
    ids = mode_ids(doc, vehicle, payload)
    targets = values[TARGETS.name]
    targets["MaxErrorDeg"] = payload.max_error_deg
    targets["MaxCollectS"] = payload.max_collect_s
    targets["TargetCount"] = len(ids)
    targets["ModeId"] = ids + [0] * (MAX_TARGETS - len(ids))


def table_file(name: str, data: bytes, description: str, *, seconds: int = 0) -> bytes:
    """A cFE table file: file header, table header and ``data`` loaded at offset 0."""
    desc = description.encode()[:DESCRIPTION_BYTES].ljust(DESCRIPTION_BYTES, b"\0")
    head = struct.pack(
        ">8I",
        CFE_MAGIC,
        CFE_SUBTYPE_TBL,
        CFE_FS_HDR_BYTES,
        SPACECRAFT_ID,
        PROCESSOR_ID,
        0,
        seconds,
        0,
    )
    tbl = struct.pack(">3I", 0, 0, len(data)) + name.encode()[:TABLE_NAME_BYTES].ljust(
        TABLE_NAME_BYTES, b"\0"
    )
    return head + desc + tbl + data


@dataclass(frozen=True)
class TableImage:
    """A decoded table file: header facts and the field values."""

    name: str
    description: str
    seconds: int
    offset: int
    values: Values


def read_file(data: bytes) -> TableImage:
    """Decode a table file, such as a default image or a CFE_TBL DUMP."""
    head = CFE_FS_HDR_BYTES + CFE_TBL_HDR_BYTES
    if len(data) < head:
        raise TableError(f"{len(data)} B is shorter than the {head} B of headers")
    magic, subtype, length, _sc, _pr, _app, seconds, _sub = struct.unpack(">8I", data[:32])
    if magic != CFE_MAGIC or subtype != CFE_SUBTYPE_TBL or length != CFE_FS_HDR_BYTES:
        raise TableError("not a cFE table file (bad magic, subtype or header length)")
    description = data[32:64].split(b"\0", 1)[0].decode(errors="replace")
    _reserved, offset, nbytes = struct.unpack(">3I", data[64:76])
    name = data[76:head].split(b"\0", 1)[0].decode(errors="replace")
    spec = spec_for(name)
    body = data[head : head + nbytes]
    # cFE leaves a dump's Offset field uninitialized; a dump always holds the whole table.
    if description == DUMP_DESCRIPTION:
        offset = 0
    if offset != 0 or nbytes != spec.size or len(body) != nbytes:
        raise TableError(
            f"{name}: a partial image ({nbytes} B at {offset}); need {spec.size} B at 0"
        )
    return TableImage(name, description, seconds, offset, spec.unpack(body))


def build_image(
    name: str, values: Mapping[str, Any], *, description: str = "", checked: bool = True
) -> bytes:
    """A complete table file for ``values``; ``checked`` refuses what the validator would."""
    spec = spec_for(name)
    if checked:
        problems = spec.problems(values)
        if problems:
            raise TableError(f"{name}: " + "; ".join(problems))
    return table_file(name, spec.pack(values), description or spec.description)


def merged(base: Mapping[str, Values], overrides: Mapping[str, Any]) -> dict[str, Values]:
    """``base`` per table with the fields ``overrides`` names replaced.

    ``overrides`` is ``{"FCS": {"Gains": {...}}}`` as TOML reads ``[FCS.Gains]``, or
    ``{"FCS.Gains": {...}}`` as JSON writes it.
    """
    flat: dict[str, Any] = {}
    for key, value in overrides.items():
        if key in TABLES:
            flat[key] = value
        elif isinstance(value, Mapping):
            for sub, fields in value.items():
                flat[f"{key}.{sub}"] = fields
        else:
            raise TableError(f"{key!r} is not a table")
    out: dict[str, Values] = {}
    for name, fields in flat.items():
        spec_for(name)
        if not isinstance(fields, Mapping):
            raise TableError(f"{name} needs a table of fields")
        out[name] = {**base[name], **fields}
    return out


def to_toml(values: Mapping[str, Values]) -> str:
    """Values per table as the TOML ``build`` reads."""
    lines = []
    for name, fields in values.items():
        lines.append(f"[{name}]")
        for field in TABLES[name].fields:
            value = fields[field.name]
            text = (
                "[" + ", ".join(repr(v) for v in value) + "]"
                if isinstance(value, list)
                else repr(value)
            )
            lines.append(f"{field.name} = {text}  # {field.unit}, {field.rule()}")
        lines.append("")
    return "\n".join(lines)


def _load_values(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if path.suffix == ".json" else tomllib.loads(text)


def main(argv: list[str] | None = None) -> int:
    """Print defaults, build images or decode one."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    d = sub.add_parser("defaults", help="print the default values as TOML")
    b = sub.add_parser("build", help="build one image per table the values file names")
    for p in (d, b):
        p.add_argument("--scenario", type=Path, help="take defaults from this scenario")
        p.add_argument("--vehicle", help="the scenario's spacecraft")
    b.add_argument("values", type=Path, help="TOML ([FCS.Gains] ...) or JSON values")
    b.add_argument("--out", type=Path, default=Path("."), help="directory for the images")
    b.add_argument("--description", default="", help="file header description (32 B)")
    b.add_argument(
        "--unchecked", action="store_true", help="build values the validator refuses, for drills"
    )
    s = sub.add_parser("show", help="decode a table image or dump")
    s.add_argument("file", type=Path)
    args = ap.parse_args(argv)

    try:
        if args.verb == "show":
            image = read_file(args.file.read_bytes())
            print(f"# {image.name}: '{image.description}', written at {image.seconds} s")
            print(to_toml({image.name: image.values}), end="")
            return 0
        if (args.scenario is None) != (args.vehicle is None):
            ap.error("--scenario and --vehicle go together")
        base = (
            scenario_defaults(args.scenario, args.vehicle)
            if args.scenario
            else {name: spec.defaults() for name, spec in TABLES.items()}
        )
        if args.verb == "defaults":
            print(to_toml(base), end="")
            return 0
        tables = merged(base, _load_values(args.values))
        if not tables:
            raise TableError(f"{args.values} names no table")
        args.out.mkdir(parents=True, exist_ok=True)
        for name, values in tables.items():
            image = build_image(
                name, values, description=args.description, checked=not args.unchecked
            )
            target = args.out / Path(TABLES[name].file).name
            target.write_bytes(image)
            print(f"{name}: {len(image)} B -> {target}")
    except (TableError, OSError, tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
        print(f"fsw_tables: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
