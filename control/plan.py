"""Plan a run: everything each service needs, derived from the scenario file alone.

Spacecraft *n* (block order) flies in flight slot ``port_base + n`` with that port
block (``sim/fleet.py``). Its build inputs are its app-list fragment, the scenario's
store header and its table defaults; its startup table boots exactly the apps its
parts need. A spacecraft the ``[pack]`` section names flies its mission pack's flight
image and has no build inputs.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from codegen.emit_applist import render as render_applist
from codegen.emit_applist import vehicle_apps
from codegen.emit_startup import AppRow, StartupTableError, load_apps, startup_table
from codegen.emit_store import StoreConfigError, store_rows
from codegen.emit_store import render as render_store
from codegen.emit_tables import vehicle_header
from sim.addons import AddonError, placed_modules
from sim.addons import sections as addon_sections
from sim.approach import ApproachError
from sim.approach import section as approach
from sim.crosslinks import CrosslinkError, Link, links, processor_id
from sim.faults import catalogue
from sim.fleet import Ports, scenario_vehicles
from sim.fsw_tables import TableError
from sim.ground_model import GroundModelError
from sim.ground_model import section as ground_model
from sim.keep_out import KeepOutError
from sim.keep_out import section as keep_out
from sim.module_commands import CommandError
from sim.module_commands import vehicle_layouts as command_layouts
from sim.module_telemetry import TelemetryError, check_item, vehicle_layouts
from sim.mujoco_library import scene_models
from sim.pack_modules import PackModules
from sim.pack_section import PackSectionError
from sim.pack_section import sections as pack_sections
from sim.parts import Part, load_registry
from sim.payload import PayloadError
from sim.payload import sections as payload_sections
from sim.pdu import check_scenario as check_pdus
from sim.pdu import sections as pdu_sections
from sim.scenario_events import check as check_events
from sim.scenario_events import load_document
from sim.scenario_events import parse as parse_events
from sim.scenario_events import split as split_events
from sim.world_policy import world_problems

#: A spacecraft name the build and the flight computers accept.
VEHICLE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: World options a scenario file does not declare, by scenario stem.
WORLD_OPTIONS: dict[str, dict[str, str]] = {
    # Target-tracking pointing (sim/pointing.py): the deputy tracks the chief from t=0.
    "lunar_pair": {"pointing": "deputy:chief:0"},
}


class PlanError(ValueError):
    """The scenario cannot fly: a bad spacecraft name, a missing app, store sizes or tables."""


@dataclass(frozen=True)
class VehiclePlan:
    """One spacecraft: its slot, ports, firmware inputs and startup table."""

    name: str
    slot: int
    ports: Ports
    apps: list[str]
    applist: str
    tables_header: str
    startup_table: str
    #: The mission pack ``name@version`` whose flight image this spacecraft boots.
    pack: str | None = None
    #: The core's cFE processor id; ``None`` takes the flight computer's slot + 1.
    processor: int | None = None

    def core_env(self, world_host: str) -> dict[str, str]:
        """Return the environment the spacecraft's cFS core boots with."""
        env = {
            "ORRERY_TLM_PORT": str(self.ports.radio_downlink),
            "ORRERY_CMD_PORT": str(self.ports.radio_uplink),
            "ORRERY_CF_PORT": str(self.ports.radio_cfdp),
            "ORRERY_XLINK_PORT": str(self.ports.radio_xlink),
            "ORRERY_ZMQ_SENSOR_ENDPOINT": f"tcp://{world_host}:{self.ports.sensor}",
            "ORRERY_ZMQ_CMD_ENDPOINT": f"tcp://{world_host}:{self.ports.link_cmd}",
        }
        if self.processor is not None:
            env["ORRERY_PROCESSOR_ID"] = str(self.processor)
        return env


@dataclass(frozen=True)
class RunPlan:
    """A scenario's run: its spacecraft, shared store header and world options."""

    stem: str
    vehicles: list[VehiclePlan]
    store_header: str
    cameras: int
    world_options: dict[str, str]
    crosslinks: list[Link] = field(default_factory=list)
    #: Each spacecraft's ``[spacecraft.viz] model_key``, for the renderer to pin.
    models: list[str] = field(default_factory=list)
    #: The MuJoCo model library names the ``[[mujoco]]`` scenes fly, for the world to pin.
    mujoco_models: list[str] = field(default_factory=list)
    #: The add-on packs whose Basilisk modules the run loads, by reference.
    addons: list[str] = field(default_factory=list)
    #: The module classes each spacecraft places.
    modules: dict[str, list[str]] = field(default_factory=dict)


def plan_scenario(path: Path, port_base: int = 0, modules: PackModules | None = None) -> RunPlan:
    """Return the plan for the scenario at ``path``; raise :class:`PlanError` if it cannot fly.

    ``modules`` is what the installed packs say of their Basilisk modules.
    """
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    parts = load_registry()
    registry = load_apps()
    try:
        header = render_store(store_rows(path, parts), path.name)
    except StoreConfigError as exc:
        raise PlanError(f"store sizes: {exc}") from exc
    try:
        packs = pack_sections(doc)
        addons = addon_sections(doc)
    except (PackSectionError, AddonError) as exc:
        raise PlanError(f"{path.name}: {exc}") from exc
    listed = scenario_vehicles(path, port_base)
    if not listed:
        raise PlanError(f"{path.name} has no [[spacecraft]] blocks")
    for v in listed:
        _check_name(v.name)
    world = world_problems(load_document(path))
    if world:
        raise PlanError(f"{path.name}: " + "; ".join(message for _, message in world))
    vehicles = [
        _pack_vehicle(v.name, v.instance, v.ports, packs[v.name])
        if v.name in packs
        else replace(
            _vehicle(path, v.name, v.instance, v.ports, registry, parts),
            processor=processor_id(index),
        )
        for index, v in enumerate(listed)
    ]
    pdu_problems = check_pdus(doc)
    if pdu_problems:
        raise PlanError(f"{path.name} [pdu]: " + "; ".join(pdu_problems))
    try:
        payload_sections(doc)
    except PayloadError as exc:
        raise PlanError(f"{path.name}: {exc}") from exc
    try:
        ground_model(load_document(path))
        keep_out(load_document(path))
        approach(load_document(path))
    except (GroundModelError, KeepOutError, ApproachError) as exc:
        raise PlanError(f"{path.name}: {exc}") from exc
    _check_events(doc, path, modules)
    mujoco = mujoco_models(doc, path)
    _check_telemetry(doc, path, [v.name for v in vehicles], modules)
    _check_commands(doc, path, [v.name for v in vehicles])
    try:
        crosslinks = [
            replace(x, tx_instance=port_base + x.tx_instance, rx_instance=port_base + x.rx_instance)
            for x in links(doc)
        ]
    except CrosslinkError as exc:
        raise PlanError(f"{path.name}: {exc}") from exc
    for link in links(doc):
        flown = [end for end in (link.transmitter, link.receiver) if end in packs]
        if flown:
            raise PlanError(
                f"{path.name}: crosslink {link.name!r} names {flown[0]}, which flies a mission"
                " pack; crosslinks ride orrery's SBN apps"
            )
    options = dict(WORLD_OPTIONS.get(path.stem, {}))
    if port_base:
        # The world places a lone spacecraft with --instance and a fleet with --port-base.
        options["port_base" if len(vehicles) > 1 else "instance"] = str(port_base)
    return RunPlan(
        stem=path.stem,
        vehicles=vehicles,
        store_header=header,
        cameras=len(doc.get("camera", [])),
        world_options=options,
        crosslinks=crosslinks,
        models=model_keys(doc),
        mujoco_models=mujoco,
        addons=addons,
        modules=placed_modules(doc),
    )


def model_keys(doc: dict[str, Any]) -> list[str]:
    """Return the models the scenario's spacecraft and their parts name, once each, in order."""
    keys: list[str] = []
    for craft in doc.get("spacecraft", []):
        if not isinstance(craft, dict):
            continue
        viz = craft.get("viz")
        names = [viz.get("model_key") if isinstance(viz, dict) else None]
        names += _part_models([craft.get("hinge"), craft.get("bodies")])
        keys += [n for n in dict.fromkeys(names) if isinstance(n, str) and n and n not in keys]
    return keys


def mujoco_models(doc: dict[str, Any], path: Path) -> list[str]:
    """Return the library names the ``[[mujoco]]`` scenes fly, refusing a model path."""
    names: list[str] = []
    for scene in scene_models(doc):
        problem = scene.problem()
        if problem is not None:
            raise PlanError(f"{path.name}: {problem}")
        if scene.name not in names:
            names.append(str(scene.name))
    return names


def _part_models(node: object) -> list[object]:
    """Return every ``viz.model`` under a spacecraft's hinges and bodies, depth first."""
    if isinstance(node, list):
        return [model for item in node for model in _part_models(item)]
    if not isinstance(node, dict):
        return []
    viz = node.get("viz")
    found = [viz.get("model")] if isinstance(viz, dict) else []
    return found + [m for key, value in node.items() if key != "viz" for m in _part_models(value)]


def _check_events(doc: dict[str, Any], path: Path, modules: PackModules | None) -> None:
    """Refuse ``[[events]]`` that do not parse or that name a target the scenario lacks."""
    _rest, raw = split_events(doc)
    if not raw:
        return
    try:
        events = parse_events(raw)
    except ValueError as exc:
        raise PlanError(f"{path.name} [[events]]: {exc}") from exc
    # The pack's devices are known once control resolves it; the world checks their names.
    unresolved: dict[str, list[str] | None] = dict.fromkeys(pack_sections(doc))
    found = catalogue(
        doc.get("spacecraft", []),
        pdu_sections(doc),
        payload_sections(doc),
        unresolved,
        doc.get("constraints", []),
        modules,
    )
    problems = check_events(events, found)
    names = set(doc.get("crosslink", {}))
    for i, event in enumerate(events):
        link = getattr(event.action, "link", None)
        if link is not None and link not in names:
            problems.append((i, f"no crosslink {link!r} in this scenario"))
    if problems:
        raise PlanError(
            f"{path.name} [[events]]: "
            + "; ".join(f"event {i + 1}: {message}" for i, message in problems)
        )


def _check_telemetry(
    doc: dict[str, Any], path: Path, vehicles: list[str], modules: PackModules | None
) -> None:
    """Refuse telemetry sets that do not resolve, and objectives naming items no set carries."""
    try:
        layouts = {name: vehicle_layouts(doc, name, modules) for name in vehicles}
    except TelemetryError as exc:
        raise PlanError(f"{path.name}: {exc}") from exc
    for objective in doc.get("objectives", []):
        if not isinstance(objective, dict) or objective.get("quantity") != "module_value":
            continue
        vehicle = objective.get("vehicle") or (vehicles[0] if len(vehicles) == 1 else None)
        why = check_item(layouts.get(str(vehicle), []), str(objective.get("item")))
        if why is not None:
            raise PlanError(f"{path.name} objective {objective.get('id')!r}: {why}")


def _check_commands(doc: dict[str, Any], path: Path, vehicles: list[str]) -> None:
    """Refuse command sets that do not resolve, and uplinks of a set the vehicle lacks."""
    try:
        layouts = {name: command_layouts(doc, name) for name in vehicles}
    except CommandError as exc:
        raise PlanError(f"{path.name}: {exc}") from exc
    for event in doc.get("events", []):
        action = event.get("action") if isinstance(event, dict) else None
        if not isinstance(action, dict) or action.get("packet") != "BSK_LINK_MODULE_COMMAND":
            continue
        sets = layouts.get(str(action.get("vehicle")), [])
        args = action.get("args") or {}
        set_id = args.get("SetId")
        where = f"{path.name} event {event.get('id')!r}"
        if not isinstance(set_id, int) or not 1 <= set_id <= len(sets):
            raise PlanError(
                f"{where}: SetId {set_id!r} is not one of the {len(sets)} "
                f"[[commands.{action.get('vehicle')}]] sets"
            )
        cset, items = sets[set_id - 1]
        values = args.get("Values") or []
        if args.get("ValueCount") != len(items) or len(values) != len(items):
            raise PlanError(
                f"{where}: set {cset.name!r} takes ValueCount = {len(items)} and that many "
                f"Values ({', '.join(i.name for i in items)})"
            )


def _check_name(name: str) -> None:
    if not VEHICLE_NAME.match(name):
        raise PlanError(
            f"spacecraft name '{name}' must be lowercase letters, digits, '_' or '-',"
            " starting with a letter or digit"
        )


def _vehicle(
    path: Path, name: str, slot: int, ports: Ports, registry: list[AppRow], parts: list[Part]
) -> VehiclePlan:
    try:
        apps = vehicle_apps(registry, parts, path, name)
        table = startup_table(registry, parts, path, name)
    except StartupTableError as exc:
        raise PlanError(str(exc)) from exc
    try:
        tables_header = vehicle_header(path, name)
    except TableError as exc:
        raise PlanError(f"table defaults: {exc}") from exc
    return VehiclePlan(
        name=name,
        slot=slot,
        ports=ports,
        apps=apps,
        applist=render_applist(apps, name),
        tables_header=tables_header,
        startup_table=table,
    )


def _pack_vehicle(name: str, slot: int, ports: Ports, pack: str) -> VehiclePlan:
    return VehiclePlan(name, slot, ports, [], "", "", "", pack=pack)


def summarize(text: str) -> dict[str, Any]:
    """Return the facts a scenario list shows, tolerating text that does not parse."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return {"parse_error": str(exc)}
    sim = doc.get("simulation", {}) if isinstance(doc.get("simulation"), dict) else {}
    spacecraft = [s for s in doc.get("spacecraft", []) if isinstance(s, dict)]
    cameras = [c for c in doc.get("camera", []) if isinstance(c, dict)]
    return {
        "title": sim.get("name"),
        "duration": sim.get("duration"),
        "spacecraft": [str(s.get("name", "?")) for s in spacecraft],
        "cameras": [
            {"camera_id": c.get("camera_id", 1), "parent": c.get("parent")} for c in cameras
        ],
        "ground_stations": len(doc.get("ground_station", []) or []),
    }
