"""The go/no-go board at a route's hold: what an operator checks before the next burns.

Each line of the board is one question answered from the live run at its newest tick, with
``ok`` true, false, or None where the scenario gives no answer. The board advises: control
sends the burns after a hold on a go, whatever the board says, and logs both.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from sim.approach import newest
from sim.maneuvers import ric_basis
from sim.track import ACCESS_FILE, HEADER_FILE, LEADING, PER_SPACECRAFT

#: How far from its hold point a vehicle may be: this, or this share of its distance out [m].
PLACE_M = 5.0
PLACE_SHARE = 0.05
#: How fast it may drift there [m/s].
DRIFT_MPS = 0.1
#: Fuel the burns ahead may need, as a multiple of what the plan spends on them.
FUEL_MARGIN = 1.2
#: The share of a wheel's rated speed it may be at.
WHEEL_SHARE = 0.8
#: The body rate at which a burn's direction still holds [deg/s].
STEADY_DPS = 0.1
#: The step-ack FCS modes in which the flight software turns the vehicle for its own ends.
FCS_BUSY = {2: "safe mode", 3: "detumble"}


def _line(ident: str, label: str, ok: bool | None, value: str) -> dict[str, Any]:
    return {"id": ident, "label": label, "ok": ok, "value": value}


def allowed_m(distance_m: float) -> float:
    """Return how far a vehicle may be from a place ``distance_m`` from its target."""
    return max(PLACE_M, PLACE_SHARE * distance_m)


def _place(goal: Mapping[str, Any], craft: np.ndarray, target: np.ndarray) -> list[dict[str, Any]]:
    """Where the vehicle is against its hold point, and how fast it leaves it."""
    frame = ric_basis(target[:3], target[3:6])
    rho = craft[:3] - target[:3]
    turn = np.cross(target[:3], target[3:6]) / float(target[:3] @ target[:3])
    drift = float(np.linalg.norm(craft[3:6] - target[3:6] - np.cross(turn, rho)))
    wanted = np.asarray(goal["position_m"], dtype=float)
    off = float(np.linalg.norm(frame @ rho - wanted))
    allowed = allowed_m(float(np.linalg.norm(wanted)))
    return [
        _line("place", "At the hold point", off <= allowed, f"{off:.1f} m off, {allowed:.0f} m ok"),
        _line("still", "Holding still", drift <= DRIFT_MPS, f"{drift:.3f} m/s"),
    ]


def _contact(directory: Path, name: str) -> dict[str, Any]:
    head = json.loads((directory / HEADER_FILE).read_text(encoding="utf-8"))
    if not head["stations"]:
        return _line("contact", "Ground contact", None, "no ground stations here")
    log = directory / ACCESS_FILE
    lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    seen = json.loads(lines[-1])["pairs"] if lines else []
    index = head["spacecraft"].index(name)
    stations = [head["stations"][s]["name"] for s, craft in seen if craft == index]
    return _line("contact", "Ground contact", bool(stations), ", ".join(stations) or "none")


def _wheel_limit(doc: Mapping[str, Any], name: str) -> float | None:
    craft = next(c for c in doc.get("spacecraft", []) if c.get("name") == name)
    speeds = [
        float(wheel["max_speed"])
        for effector in craft.get("effectors") or []
        if effector.get("type") == "reactionWheels"
        for wheel in effector.get("wheels") or []
        if wheel.get("max_speed")
    ]
    return min(speeds, default=None)


def board(
    doc: Mapping[str, Any],
    route: Mapping[str, Any],
    goal: int,
    burns: Sequence[Mapping[str, Any]],
    fired: Sequence[Mapping[str, Any]],
    live: Path,
    sample: Mapping[str, Any] | None,
    status: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return the board at goal ``goal`` (from 1) of a flying route.

    ``burns`` are the plan's as its copy flew them, ``fired`` those the run has sent, ``live``
    the run's track, ``sample`` its newest sample and ``status`` its approach rules' standing.
    """
    from sim.predict import shadowed

    found = newest(live)
    if found is None:
        return []
    names, row = found
    name = str(route["spacecraft"])
    out: list[dict[str, Any]] = []
    states = {
        n: row[LEADING + PER_SPACECRAFT * k : LEADING + PER_SPACECRAFT * (k + 1)]
        for k, n in enumerate(names)
    }
    held = route["goals"][goal - 1]
    if held["kind"] == "waypoint":
        out += _place(held, states[name], states[held["around"]])
    refused = [f for f in fired if f.get("refused")]
    sent = [f for f in fired if not f.get("skipped")]
    text = f"{len(refused)} refused" if refused else f"{len(sent)} sent"
    out.append(_line("burns", "Burns so far", not refused, text))
    for pair in (status or {}).get("pairs", []):
        if pair["spacecraft"] != name:
            continue
        broken = ", ".join(r.replace("_", "-") for r in pair["broken"])
        out.append(
            _line("rules", f"Approach rules, {pair['around']}", not broken, broken or "all kept")
        )
        drift = pair["drift"]
        out.append(
            _line(
                "drift",
                f"Clear of {pair['around']} if thrust stops",
                drift["clear"],
                f"nearest {drift['nearest_m']:.0f} m",
            )
        )
    craft = (sample or {}).get(name) or {}
    stage = sum(bool(g["gate"]) for g in route["goals"][:goal])
    ahead = [b for b, s in zip(burns, route["stages"], strict=True) if s >= stage]
    need = FUEL_MARGIN * sum(float(b.get("fuel_kg") or 0.0) for b in ahead)
    fuel = craft.get("fuel_kg")
    if fuel is not None:
        out.append(
            _line("fuel", "Fuel for the burns ahead", fuel >= need, f"{fuel:.2f} of {need:.2f} kg")
        )
    seen = craft.get("relative_nav")
    if seen is not None:
        text = f"{seen['range_m']:.0f} m to {seen['target']}" if seen["usable"] else "lost"
        out.append(_line("relative_nav", "Relative navigation", bool(seen["usable"]), text))
    limit, speed = _wheel_limit(doc, name), craft.get("wheel_rads")
    if limit and speed is not None:
        share = float(speed) / limit
        out.append(_line("wheels", "Wheel speed", share <= WHEEL_SHARE, f"{100 * share:.0f}%"))
    if craft.get("omega") is not None:
        rate = float(np.degrees(np.linalg.norm(craft["omega"])))
        out.append(_line("steady", "Attitude steady", rate <= STEADY_DPS, f"{rate:.3f} deg/s"))
    mode = craft.get("fcs_mode")
    if mode is not None:
        text = FCS_BUSY.get(mode, "attitude control on" if mode else "attitude control off")
        out.append(_line("fsw", "Flight software", mode not in FCS_BUSY, text))
    radius = float(json.loads((live / HEADER_FILE).read_text(encoding="utf-8"))["radius_m"])
    _, umbra = shadowed(states[name][None, :3], row[None, 10:13], radius)
    # An eclipse stops only what needs light, which the scenario does not say.
    out.append(
        _line("light", "In sunlight", None if umbra[0] else True, "eclipse" if umbra[0] else "lit")
    )
    out.append(_contact(live, name))
    return out
