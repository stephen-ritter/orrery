"""Check scenario text as a launch would: TOML syntax, the bskforge schema, then orrery's rules.

Each finding is a diagnostic with a document path where one is known, so the block
editor can mark the field and the text editor can jump to its line.
"""

from __future__ import annotations

import datetime as dt
import difflib
import shutil
import tempfile
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from bskforge.schema import ScenarioConfig
from pydantic import ValidationError

from codegen.emit_applist import checked_vehicle
from codegen.emit_startup import StartupTableError, load_apps, select_apps
from codegen.emit_store import StoreConfigError, store_rows
from console.schema import SchemaIndex
from console.tomledit import PathPart, path_lines
from control.plan import VEHICLE_NAME
from sim.addons import AddonError
from sim.addons import sections as addon_sections
from sim.faults import catalogue
from sim.fleet import scenario_vehicles
from sim.memory import MemorySectionError
from sim.memory import sections as memory_sections
from sim.module_commands import SECTION as COMMANDS_SECTION
from sim.module_commands import CommandError
from sim.module_commands import sections as command_sections
from sim.module_telemetry import SECTION as TELEMETRY_SECTION
from sim.module_telemetry import TelemetryError
from sim.module_telemetry import sections as telemetry_sections
from sim.mujoco_library import scene_models
from sim.objectives import SECTION as OBJECTIVES_SECTION
from sim.objectives import Objective, raw_objectives
from sim.objectives import check as check_objectives
from sim.objectives import parse as parse_objectives
from sim.pack_section import PackSectionError
from sim.pack_section import sections as pack_sections
from sim.parts import load_registry, mount_rule_violations
from sim.payload import PayloadError
from sim.payload import sections as payload_sections
from sim.pdu import SECTION as PDU_SECTION
from sim.pdu import check_scenario as check_pdus
from sim.pdu import sections as pdu_sections
from sim.scenario_events import SECTION as EVENTS_SECTION
from sim.scenario_events import ScenarioEvent
from sim.scenario_events import check as check_events
from sim.scenario_events import parse as parse_events
from sim.scenario_events import split as split_events
from sim.world_policy import world_problems

Severity = Literal["error", "warning"]
Source = Literal["toml", "schema", "orrery"]


@dataclass
class Diagnostic:
    """One finding about a scenario."""

    severity: Severity
    source: Source
    message: str
    path: list[PathPart] | None = None
    line: int | None = None
    column: int | None = None


@dataclass
class Report:
    """Everything known about one scenario text."""

    ok: bool
    diagnostics: list[Diagnostic] = field(default_factory=list)
    doc: dict[str, Any] | None = None
    lines: list[tuple[list[PathPart], int]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """Return the report as JSON-ready data."""
        return {
            "ok": self.ok,
            "diagnostics": [asdict(d) for d in self.diagnostics],
            "doc": _jsonable(self.doc),
            "lines": [{"path": p, "line": n} for p, n in self.lines],
        }


def _jsonable(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dt.date | dt.time):
        return value.isoformat()
    return value


def doc_path(loc: Sequence[Any], doc: object) -> list[PathPart]:
    """Map a pydantic error location onto document keys, dropping union tags."""
    path: list[PathPart] = []
    node = doc
    for part in loc:
        if isinstance(node, Mapping) and isinstance(part, str) and part in node:
            path.append(part)
            node = node[part]
        elif isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node):
            path.append(part)
            node = node[part]
        elif isinstance(node, Mapping) and isinstance(part, str) and part not in node:
            # A missing required field or an extra key: name it unless it is a union tag.
            if not _is_union_tag(part):
                path.append(part)
                break
    return path


def _is_union_tag(part: str) -> bool:
    return "[" in part or part[:1].isupper() or part in _TAGS


_TAGS = {
    "elements",
    "rv",
    "camera",
    "coarseSunSensor",
    "gpsReceiver",
    "imuSensor",
    "magnetometer",
    "starTracker",
    "mtb",
    "reactionWheels",
    "thrusters",
}


def _without_external(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Drop the sections ``external_sections`` declares, as bskforge's loader does at launch."""
    declared = doc.get("external_sections", [])
    if not isinstance(declared, list):
        return dict(doc)
    skip = {n for n in declared if isinstance(n, str) and n not in ScenarioConfig.model_fields}
    return {k: v for k, v in doc.items() if k not in skip}


def _schema_message(
    error: Mapping[str, Any], path: list[PathPart], index: SchemaIndex, doc: object
) -> str:
    kind = error.get("type", "")
    msg = str(error.get("msg", "invalid"))
    if kind == "extra_forbidden" and path:
        parent = index.node_at(path[:-1], doc)
        names = list(parent.get("properties", {})) if parent else []
        close = difflib.get_close_matches(str(path[-1]), names, n=1)
        hint = f"; did you mean {close[0]!r}?" if close else ""
        return f"unknown field {path[-1]!r}{hint}"
    if kind == "missing":
        return "required field is missing"
    return msg.removeprefix("Value error, ")


def validate_text(text: str, *, stem: str, scratch: Path) -> Report:
    """Validate scenario text as the file ``<stem>.toml`` would be at launch.

    ``scratch`` holds a temporary copy for the orrery generators, which read files.
    """
    report = Report(ok=False)
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        report.diagnostics.append(
            Diagnostic(
                "error",
                "toml",
                str(getattr(exc, "msg", exc)),
                line=getattr(exc, "lineno", None),
                column=getattr(exc, "colno", None),
            )
        )
        return report
    report.doc = doc
    report.lines = path_lines(text)
    line_of = {tuple(p): n for p, n in report.lines}

    def locate(path: list[PathPart]) -> int | None:
        for depth in range(len(path), -1, -1):
            if (line := line_of.get(tuple(path[:depth]))) is not None:
                return line
        return None

    if "extends" in doc:
        report.diagnostics.append(
            Diagnostic(
                "warning",
                "schema",
                "`extends` is checked against its base only at launch; the console"
                " validates this file on its own",
                path=["extends"],
                line=locate(["extends"]),
            )
        )
        doc = {k: v for k, v in doc.items() if k != "extends"}

    index = SchemaIndex()
    schema_ok = True
    forge_doc, raw_events = split_events(doc)
    forge_doc = _without_external(forge_doc)
    config: ScenarioConfig | None = None
    try:
        config = ScenarioConfig.model_validate(forge_doc)
    except ValidationError as exc:
        schema_ok = False
        for error in exc.errors():
            path = doc_path(error.get("loc", ()), doc)
            report.diagnostics.append(
                Diagnostic(
                    "error", "schema", _schema_message(error, path, index, doc), path, locate(path)
                )
            )
    except ValueError as exc:
        schema_ok = False
        report.diagnostics.append(Diagnostic("error", "schema", str(exc)))
    events: list[ScenarioEvent] = []
    try:
        events = parse_events(raw_events)
    except ValidationError as exc:
        schema_ok = False
        for error in exc.errors():
            path = doc_path((EVENTS_SECTION, *error.get("loc", ())), doc)
            report.diagnostics.append(
                Diagnostic(
                    "error", "schema", _schema_message(error, path, index, doc), path, locate(path)
                )
            )

    objectives: list[Objective] = []
    try:
        objectives = parse_objectives(raw_objectives(doc))
    except ValidationError as exc:
        schema_ok = False
        for error in exc.errors():
            path = doc_path((OBJECTIVES_SECTION, *error.get("loc", ())), doc)
            report.diagnostics.append(
                Diagnostic(
                    "error", "schema", _schema_message(error, path, index, doc), path, locate(path)
                )
            )

    # A file that extends a base takes its [world] from it, checked at launch.
    if "extends" not in report.doc:
        for at_world, message in world_problems(doc):
            world_path: list[PathPart] = list(at_world)
            report.diagnostics.append(
                Diagnostic("error", "orrery", message, world_path, locate(world_path))
            )
    pdu_problems = check_pdus(doc)
    for message in pdu_problems:
        where: list[PathPart] = [PDU_SECTION]
        report.diagnostics.append(Diagnostic("error", "orrery", message, where, locate(where)))
    # Device names are the installed pack's; the world checks them when the run starts.
    unresolved: dict[str, list[str] | None] = {}
    try:
        unresolved = dict.fromkeys(pack_sections(doc))
    except PackSectionError as exc:
        at_pack: list[PathPart] = ["pack"]
        report.diagnostics.append(Diagnostic("error", "orrery", str(exc), at_pack, locate(at_pack)))
    try:
        addon_sections(doc)
    except AddonError as exc:
        at_addons: list[PathPart] = ["addons"]
        report.diagnostics.append(
            Diagnostic("error", "orrery", str(exc), at_addons, locate(at_addons))
        )
    if schema_ok and config is not None and not pdu_problems:
        report.diagnostics.extend(_orrery_checks(text, doc, stem, scratch, locate))
        try:
            payloads = payload_sections(doc)
        except PayloadError as exc:
            at: list[PathPart] = ["payload"]
            report.diagnostics.append(Diagnostic("error", "orrery", str(exc), at, locate(at)))
            payloads = {}
        try:
            memory_sections(doc)
        except MemorySectionError as exc:
            at = ["memory"]
            report.diagnostics.append(Diagnostic("error", "orrery", str(exc), at, locate(at)))
        for section, check, error in (
            (TELEMETRY_SECTION, telemetry_sections, TelemetryError),
            (COMMANDS_SECTION, command_sections, CommandError),
        ):
            try:
                check(doc)
            except error as exc:
                at = [section]
                report.diagnostics.append(Diagnostic("error", "orrery", str(exc), at, locate(at)))
        found = catalogue(
            list(config.spacecraft), pdu_sections(doc), payloads, unresolved, config.constraints
        )
        for event_index, message in check_events(events, found):
            where: list[PathPart] = [EVENTS_SECTION, event_index]
            report.diagnostics.append(Diagnostic("error", "orrery", message, where, locate(where)))
        names = [sc.name for sc in config.spacecraft]
        ids = {e.id for e in events if e.id is not None}
        for objective_index, message in check_objectives(objectives, names, ids):
            where = [OBJECTIVES_SECTION, objective_index]
            report.diagnostics.append(Diagnostic("error", "orrery", message, where, locate(where)))
    report.ok = not any(d.severity == "error" for d in report.diagnostics)
    return report


def _orrery_checks(
    text: str,
    doc: Mapping[str, Any],
    stem: str,
    scratch: Path,
    locate: Callable[[list[PathPart]], int | None],
) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    spacecraft = [s for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]
    if not spacecraft:
        out.append(
            Diagnostic(
                "error", "orrery", "a fleet needs at least one [[spacecraft]]", ["spacecraft"]
            )
        )
        return out
    scratch.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="validate-", dir=scratch))
    try:
        path = workdir / f"{stem}.toml"
        path.write_text(text, encoding="utf-8")
        for index, vehicle in enumerate(scenario_vehicles(path)):
            if not VEHICLE_NAME.match(vehicle.name):
                where = ["spacecraft", index, "name"]
                message = (
                    f"spacecraft name '{vehicle.name}' must be lowercase letters, digits,"
                    " '_' or '-', starting with a letter or digit"
                )
                out.append(Diagnostic("error", "orrery", message, where, locate(where)))
        apps = load_apps()
        parts = load_registry()
        for index, vehicle in enumerate(spacecraft):
            name = str(vehicle.get("name", ""))
            where: list[PathPart] = ["spacecraft", index, "name"]
            try:
                checked_vehicle(name)
                select_apps(apps, parts, path, name)
            except StartupTableError as exc:
                out.append(Diagnostic("error", "orrery", str(exc), where, locate(where)))
            mounts = [
                str(device.get("type"))
                for section in ("sensors", "effectors")
                for device in vehicle.get(section, [])
                if isinstance(device, Mapping) and "type" in device
            ]
            for message in mount_rule_violations(mounts, parts):
                out.append(
                    Diagnostic("error", "orrery", f"{name}: {message}", where, locate(where))
                )
        try:
            store_rows(path, parts)
        except StoreConfigError as exc:
            out.append(Diagnostic("error", "orrery", str(exc), ["store"], locate(["store"])))
        names = {str(s.get("name")) for s in spacecraft}
        for index, camera in enumerate(doc.get("camera", [])):
            if isinstance(camera, Mapping) and str(camera.get("parent")) not in names:
                where = ["camera", index, "parent"]
                out.append(
                    Diagnostic(
                        "error",
                        "orrery",
                        f"camera {camera.get('camera_id', 1)} names no spacecraft"
                        f" {camera.get('parent')!r}",
                        where,
                        locate(where),
                    )
                )
        for scene in scene_models(doc):
            problem = scene.problem()
            if problem is not None:
                where = ["mujoco", scene.index, "model"]
                out.append(Diagnostic("error", "orrery", problem, where, locate(where)))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return out
