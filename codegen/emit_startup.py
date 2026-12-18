"""emit_startup: generate each vehicle's cFE ES startup table from its scenario.

Inputs:

    registry/apps.toml         every app, its boot fields, and whether it is
                               baseline or enabled by a part
    registry/parts.toml        the apps each part needs (fsw_apps)
    the scenario file          what the vehicle mounts

ES records are eight comma-separated fields ending in ';', and '!' ends the file;
the format has no comments. An app's ``requires`` must also be selected or the
table is refused. ``generate_startup.cmake``'s default table must equal this
generator's all-apps list (tests/test_startup_table.py).

    uv run python -m codegen.emit_startup                       # the all-apps table
    uv run python -m codegen.emit_startup --scenario s.toml --vehicle chief
    uv run python -m codegen.emit_startup --scenario s.toml --vehicle chief \
        --write cfs_mission/mission/build-chief/exe/cpu1/cf
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sim.crosslinks import CrosslinkError, vehicle_links
from sim.fault_protection import declared as fault_protection_declared
from sim.fleet import scenario_vehicles
from sim.memory import MemorySectionError, vehicle_memory
from sim.parts import REPO, Part, load_registry, vehicle_mounted_types
from sim.payload import PayloadError, vehicle_payload
from sim.pdu import PduError, vehicle_pdu
from sim.recorder import RecorderError, vehicle_recorder

APPS_REGISTRY = REPO / "registry" / "apps.toml"

# ES startup format delimiters: field, record and file end; refused inside fields.
_ES_RESERVED = (",", ";", "!")
_ES_CLASSES = ("CFE_APP", "CFE_TASK", "CFE_LIB", "CFE_DRIVER")
#: Built for the vehicle but loaded by SBN from its configuration table, never by ES.
SBN_MODULE = "SBN_MODULE"


#: The registry's ``when`` values.
WHEN = (
    "baseline",
    "declared",
    "fault_protection",
    "pdu",
    "heaters",
    "recorder",
    "payload",
    "memory",
    "crosslink",
)
#: The registry's ``health`` values: what HS does when the app stops running.
HEALTH = ("none", "event", "restart", "processor_reset")


class StartupTableError(ValueError):
    """Raised when a startup table cannot be built."""


@dataclass(frozen=True)
class AppRow:
    """One app registry row with its ES boot fields."""

    name: str
    class_name: str
    entry: str
    short: str
    priority: int
    stack: int
    flags: str
    load: int
    baseline: bool
    requires: tuple[str, ...] = ()
    # "fault_protection": selected when the scenario declares [fault_protection.<vehicle>].
    when: str = "baseline"
    # EDS packages included in ground defs when this app is selected (eds2cosmos --scope-scenario).
    eds_packages: tuple[str, ...] = ()
    # Built by the core or per-CPU lists, never by the build fragment (codegen/emit_applist).
    core_shipped: bool = False
    # HS's action when the app stops running (HEALTH).
    health: str = "none"


def _checked_field(name: str, field_name: str, value: str) -> str:
    value = value.strip()
    if not value:
        raise StartupTableError(f"app {name!r}: empty {field_name}")
    for bad in _ES_RESERVED:
        if bad in value:
            raise StartupTableError(
                f"app {name!r}: {field_name} {value!r} carries reserved {bad!r}"
            )
    return value


def load_apps(path: Path = APPS_REGISTRY, parts: list[Part] | None = None) -> list[AppRow]:
    """Return every app registry row in file order, which is boot order.

    ``parts`` is the parts registry for cross-checks; None loads the real one.
    """
    with path.open("rb") as fh:
        doc = tomllib.load(fh)
    rows = [
        AppRow(
            name=_checked_field(str(row.get("name")), "name", str(row["name"])),
            class_name=str(row["class"]),
            entry=_checked_field(str(row.get("name")), "entry", str(row["entry"])),
            short=_checked_field(str(row.get("name")), "short", str(row["short"])),
            priority=int(row["priority"]),
            stack=int(row["stack"]),
            flags=str(row.get("flags", "0x0")),
            load=int(row.get("load", 0)),
            baseline=str(row["when"]) == "baseline",
            requires=tuple(row.get("requires", ())),
            when=str(row["when"]),
            eds_packages=tuple(row.get("eds_packages", ())),
            core_shipped=str(row.get("shipped_with", "mission")) == "core",
            health=str(row.get("health", "none")),
        )
        for row in doc.get("app", [])
    ]
    if not rows:
        raise StartupTableError(f"{path}: no [[app]] rows - an empty inventory wakes nothing")
    for row in rows:
        if row.when not in WHEN:
            raise StartupTableError(f"app {row.name!r}: when {row.when!r} is not one of {WHEN}")
        if row.health not in HEALTH:
            raise StartupTableError(
                f"app {row.name!r}: health {row.health!r} is not one of {HEALTH}"
            )
    for row in rows:
        if row.class_name not in (*_ES_CLASSES, SBN_MODULE):
            raise StartupTableError(
                f"app {row.name!r}: class {row.class_name!r} is not one of {_ES_CLASSES}"
            )
    names = [row.name for row in rows]
    if len(names) != len(set(names)):
        raise StartupTableError(f"{path}: duplicate app rows: {names}")
    owned: dict[str, str] = {}
    for row in rows:
        for pkg in row.eds_packages:
            if pkg in owned:
                raise StartupTableError(
                    f"{path}: EDS package {pkg!r} owned by both {owned[pkg]!r} and {row.name!r}"
                )
            owned[pkg] = row.name
    by_name = {row.name: row for row in rows}
    for row in rows:
        for want in row.requires:
            if want not in by_name:
                raise StartupTableError(f"app {row.name!r} requires {want!r}: not in the inventory")
    declared = [row.name for row in rows if row.when == "declared"]
    brought = {
        app for part in (parts if parts is not None else load_registry()) for app in part.fsw_apps
    }
    unclaimed = sorted(set(declared) - brought)
    if unclaimed:
        raise StartupTableError(
            f"{path}: declared apps no part brings onto a vehicle: {unclaimed} "
            "- no scenario could ever wake them (registry/parts.toml fsw_apps)"
        )
    unknown = sorted(brought - set(names))
    if unknown:
        raise StartupTableError(f"{path}: parts bring apps the inventory lacks: {unknown}")
    return rows


def _vehicle_mounted_types(doc: dict[str, Any], vehicle: str) -> set[str]:
    """Return every bskforge type this vehicle's scenario sections mount (see sim.parts)."""
    return vehicle_mounted_types(doc, vehicle)


def declared_apps(parts: list[Part], mounted: set[str]) -> set[str]:
    """Return the apps (fsw_apps) brought by the vehicle's mounted parts."""
    return {app for part in parts for app in part.fsw_apps if set(part.bskforge_types) & mounted}


def select_apps(
    apps: list[AppRow], parts: list[Part], scenario: Path | None, vehicle: str | None
) -> list[AppRow]:
    """Return the selected apps in boot order; ``scenario=None`` selects all."""
    if scenario is None:
        selected = list(apps)
    else:
        if vehicle is None:
            raise StartupTableError("a per-vehicle table needs --vehicle (or write all)")
        with scenario.open("rb") as fh:
            doc = tomllib.load(fh)
        mounted = _vehicle_mounted_types(doc, vehicle)
        if not any(spacecraft.get("name") == vehicle for spacecraft in doc.get("spacecraft", [])):
            raise StartupTableError(f"{scenario.name}: no [[spacecraft]] named {vehicle!r}")
        woken = declared_apps(parts, mounted)
        protected = fault_protection_declared(doc, vehicle)
        try:
            pdu = vehicle_pdu(doc, vehicle)
            recorder = vehicle_recorder(doc, vehicle)
            payload = vehicle_payload(doc, vehicle)
            memory = vehicle_memory(doc, vehicle)
            crosslinked = bool(vehicle_links(doc, vehicle))
        except (PduError, RecorderError, PayloadError, MemorySectionError, CrosslinkError) as exc:
            raise StartupTableError(str(exc)) from exc
        conditions = {
            "fault_protection": protected,
            "pdu": pdu is not None,
            "heaters": pdu is not None and bool(pdu.heaters),
            "recorder": recorder is not None,
            "payload": payload is not None,
            "memory": memory is not None,
            "crosslink": crosslinked,
        }
        selected = [
            row
            for row in apps
            if row.baseline or row.name in woken or conditions.get(row.when, False)
        ]
    names = {row.name for row in selected}
    for row in selected:
        missing = [want for want in row.requires if want not in names]
        if missing:
            raise StartupTableError(
                f"{vehicle or 'union'}: app {row.name!r} requires {missing} - "
                "the scenario asks for a service its wake list cannot serve"
            )
    return selected


def render_rows(selected: list[AppRow]) -> list[str]:
    """Render ES records: eight fields each, terminated by ';'."""
    return [
        f"{row.class_name}, {row.name}, {row.entry}, {row.short}, "
        f"{row.priority}, {row.stack}, {row.flags}, {row.load};"
        for row in selected
        if row.class_name != SBN_MODULE
    ]


def startup_table(
    apps: list[AppRow], parts: list[Part], scenario: Path | None, vehicle: str | None
) -> str:
    """Render the whole startup table in boot order."""
    return "\n".join(render_rows(select_apps(apps, parts, scenario, vehicle))) + "\n"


def table_path(out_dir: Path, vehicle: str) -> Path:
    """Return the path of one vehicle's startup table."""
    return out_dir / f"cfe_es_startup.{vehicle}.scr"


def write_tables(out_dir: Path, scenario: Path, vehicles: list[str] | None = None) -> list[Path]:
    """Write every vehicle's startup table after deleting stale ones from the directory.

    ``vehicles`` limits writing to those vehicles; a launcher writes each into its
    own build directory. Stale tables for any vehicle are still removed.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("cfe_es_startup.*.scr"):
        stale.unlink()
    apps, parts = load_apps(), load_registry()
    selected = scenario_vehicles(scenario)
    if vehicles is not None:
        names = {c.name for c in selected}
        for want in vehicles:
            if want not in names:
                raise StartupTableError(f"{scenario.name}: no [[spacecraft]] named {want!r}")
        selected = [c for c in selected if c.name in set(vehicles)]
    written = []
    for vehicle in selected:
        path = table_path(out_dir, vehicle.name)
        path.write_text(startup_table(apps, parts, scenario, vehicle.name), encoding="utf-8")
        written.append(path)
    return written


def check_tables(out_dir: Path, scenario: Path, vehicles: list[str] | None = None) -> list[str]:
    """Recompute every written table and return a message for each mismatch.

    With ``vehicles``, a table for any other vehicle in the directory is also reported.
    """
    apps, parts = load_apps(), load_registry()
    selected = scenario_vehicles(scenario)
    if vehicles is not None:
        selected = [c for c in selected if c.name in set(vehicles)]
    problems = []
    for vehicle in selected:
        path = table_path(out_dir, vehicle.name)
        want = startup_table(apps, parts, scenario, vehicle.name)
        if not path.exists():
            problems.append(f"{path.name}: not written (boot would fall back to the image default)")
        elif path.read_text(encoding="utf-8") != want:
            problems.append(f"{path.name}: stale - it does not match the scenario's declaration")
    extra = sorted(
        p
        for p in out_dir.glob("cfe_es_startup.*.scr")
        if p.stem.removeprefix("cfe_es_startup.") not in {c.name for c in selected}
    )
    problems.extend(
        f"{p.name}: table for a vehicle this checkout must not carry here" for p in extra
    )
    return problems


def main(argv: list[str] | None = None) -> int:
    """CLI entry: print one table, write a fleet's, or check them."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", type=Path, help="scenario file; omit for the all-parts union")
    parser.add_argument(
        "--vehicle",
        help="one vehicle: print its table, or narrow --write/--check to it (the factory face)",
    )
    parser.add_argument("--write", type=Path, metavar="DIR", help="write per-vehicle tables")
    parser.add_argument(
        "--check", type=Path, metavar="DIR", help="recompute and compare the written tables"
    )
    args = parser.parse_args(argv)

    try:
        if args.write:
            if not args.scenario:
                raise StartupTableError("--write needs --scenario: a union has no vehicles")
            only = [args.vehicle] if args.vehicle else None
            for path in write_tables(args.write, args.scenario, only):
                print(f"wrote {path}")
            return 0
        if args.check:
            if not args.scenario:
                raise StartupTableError("--check needs --scenario")
            problems = check_tables(
                args.check, args.scenario, [args.vehicle] if args.vehicle else None
            )
            for line in problems:
                print(f"emit_startup: {line}", file=sys.stderr)
            if not problems:
                print("startup tables match the scenario")
            return 1 if problems else 0
        sys.stdout.write(startup_table(load_apps(), load_registry(), args.scenario, args.vehicle))
        return 0
    except StartupTableError as exc:
        print(f"emit_startup: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
