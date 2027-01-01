"""Who flies a run, and what a crew member sees of it.

A run's crew maps a user name (the token's ``preferred_username``) to the spacecraft
they fly; an empty list means every spacecraft. Crew views carry what a ground operator
knows: the run's status and clock, the objectives for their spacecraft and, once the run
ends, their result. Process logs, scheduled events, faults and truth stay out.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from sim.fleet import ports, sat_target
from sim.grading import tally
from sim.objectives import load as load_objectives
from sim.objectives import vehicle_of

#: A crew entry on the command line: ``NAME`` or ``NAME:vehicle,vehicle``.
_ENTRY = re.compile(r"^(?P<user>[^:\s]+)(?::(?P<vehicles>[A-Za-z0-9_,-]*))?$")
#: Record fields a crew member may read; the rest describe processes, faults or truth.
_VIEW_FIELDS = ("id", "stem", "title", "created", "finished", "status", "phases", "clock")


class CrewError(ValueError):
    """A crew that names an unknown spacecraft or is malformed."""


def parse_entry(text: str) -> tuple[str, list[str]]:
    """Parse ``NAME[:vehicle,vehicle]`` into a user and their spacecraft."""
    match = _ENTRY.match(text.strip())
    if match is None:
        raise CrewError(f"{text!r} is not NAME or NAME:vehicle,vehicle")
    vehicles = [v for v in (match["vehicles"] or "").split(",") if v]
    return match["user"], vehicles


def check(crew: dict[str, list[str]], vehicles: list[str]) -> dict[str, list[str]]:
    """Return ``crew`` with each list de-duplicated; raise CrewError on an unknown spacecraft."""
    out: dict[str, list[str]] = {}
    for user, chosen in crew.items():
        if not user.strip():
            raise CrewError("a crew member needs a name")
        unknown = sorted(set(chosen) - set(vehicles))
        if unknown:
            raise CrewError(
                f"{user}: no spacecraft {', '.join(unknown)} in this run"
                f" (it flies {', '.join(vehicles) or 'none'})"
            )
        out[user.strip()] = list(dict.fromkeys(chosen))
    return out


def assigned(record: dict[str, Any], user: str | None) -> list[str] | None:
    """Return the spacecraft ``user`` flies on a run, or None when they are not its crew.

    With sign-in off there is no user, and every run is everyone's.
    """
    vehicles = list(record.get("vehicles") or [])
    if user is None:
        return vehicles
    crew = record.get("crew") or {}
    if user not in crew:
        return None
    return list(crew[user]) or vehicles


def view(record: dict[str, Any], vehicles: list[str]) -> dict[str, Any]:
    """Return what a crew member flying ``vehicles`` may read of a run record.

    Of a link it gives the station access alone: an instructor's outage is theirs to find.
    """
    out = {key: record.get(key) for key in _VIEW_FIELDS}
    out["duration"] = (record.get("options") or {}).get("duration")
    out["vehicles"] = vehicles
    out["targets"] = {name: sat_target(name) for name in vehicles}
    base = int(record.get("slot_base") or 0)
    order = list(record.get("vehicles") or [])
    out["ports"] = {
        name: _flight_ports(base + order.index(name)) for name in vehicles if name in order
    }
    out["access"] = {
        name: seen.get("access")
        for name, seen in (record.get("contact") or {}).items()
        if name in vehicles
    }
    out["graded"] = bool((record.get("flight") or {}).get("grade"))
    return out


def briefing(scenario: Path, vehicles: list[str]) -> dict[str, Any]:
    """Return the objectives for ``vehicles``, without the events that test them."""
    objectives, _events, all_vehicles = load_objectives(scenario)
    out = []
    for objective in objectives:
        owner = vehicle_of(objective, all_vehicles)
        if owner not in vehicles:
            continue
        out.append(
            {
                "id": objective.id,
                "description": objective.description,
                "vehicle": owner,
                "required": objective.required,
                "weight": objective.weight,
            }
        )
    return {"objectives": out}


def result(grade: dict[str, Any], vehicles: list[str]) -> dict[str, Any]:
    """Return the part of a grade that scores ``vehicles``, with its own score and verdict."""
    mine = [r for r in grade.get("objectives", []) if r.get("vehicle") in vehicles]
    out = tally(mine)
    if grade.get("error"):
        out["error"] = grade["error"]
    return out


def _flight_ports(slot: int) -> dict[str, int]:
    """Return the ground ports of ``slot`` a crew member dials: flight and CFDP, not truth."""
    p = ports(slot)
    return {"downlink": p.downlink, "uplink": p.uplink, "cfdp": p.cfdp}
