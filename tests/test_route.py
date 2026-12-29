"""Routes: goals parsed, worked out into burns, and met by the copies that fly them."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sim import forge_scenario as fz
from sim.maneuvers import PlanError, ric_basis
from sim.orbits import Gravity, coast, inclination
from sim.predict import SOLVE_DIR, TRACK_DIR, Snapshot, capture, predict
from sim.route import SHORTEST_S, parse_route, shoot
from sim.track import LEADING, PER_SPACECRAFT, ROWS_FILE

APPROACH = Path(__file__).resolve().parent.parent / "sim" / "scenarios" / "approach.toml"
NAMES = ["chaser", "station"]


def _to(in_track_m: float, **more: Any) -> dict[str, Any]:  # noqa: ANN401
    place = {"kind": "waypoint", "around": "station", "position_m": [0.0, in_track_m, 0.0]}
    return {**place, **more}


def _route(*goals: dict[str, Any], **more: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"spacecraft": "chaser", "goals": list(goals), **more}


@pytest.mark.parametrize(
    ("route", "why"),
    [
        (_route(), "at least 1 item"),
        (_route(_to(-100.0), spacecraft="ghost"), "is not one of"),
        (_route(_to(-100.0, around="chaser")), "not another spacecraft"),
        (_route(_to(-100.0, t=5000.0)), "is not between"),
        (_route(_to(-100.0, t=900.0), _to(-50.0, t=800.0)), "is not between"),
        (_route(_to(-100.0, gate=True), _to(-50.0)), "needs a hold"),
        (_route(_to(-100.0, gate=True, hold_s=60.0)), "no burns after it"),
        (_route(_to(-100.0), depart_t=10.0), "outside the window"),
        (_route({"kind": "warp"}), "warp"),
        (_route(_to(-100.0, speed=3)), "Extra inputs"),
    ],
)
def test_a_route_the_window_cannot_fly_is_refused(route: dict, why: str) -> None:
    """Who, where, when and each hold are checked before anything is worked out."""
    with pytest.raises(PlanError, match=why):
        parse_route(route, NAMES, 60.0, 3600.0)


def test_a_shot_lands_where_it_is_aimed() -> None:
    """The Δv found from a coast takes each state to its aim in its own time."""
    gravity = Gravity(3.98600436e14, 6378136.6)
    state = np.array([7.0e6, 0.0, 0.0, 0.0, math.sqrt(gravity.mu / 7.0e6), 0.0])
    seconds = np.array([600.0, 2000.0, 5000.0])
    ends = coast(gravity, np.repeat(state[None], 3, axis=0), seconds)[:, :3]
    aims = ends + np.array([[100.0, 50.0, -20.0], [-3000.0, 0.0, 10.0], [0.0, 20000.0, 0.0]])
    dv, miss, _ = shoot(gravity, np.repeat(state[None], 3, axis=0), aims, seconds)
    assert miss.max() < 0.01, miss
    left = np.repeat(state[None], 3, axis=0)
    left[:, 3:] += dv
    assert np.allclose(coast(gravity, left, seconds)[:, :3], aims, atol=0.01)


@pytest.fixture(scope="module")
def snapshot() -> Snapshot:
    """The approach fleet at t = 30 s."""
    live = fz.ForgeFleet(APPROACH, kp_rads=np.zeros(3))
    live.run_to(30.0)
    return capture(live)


def _rows(directory: Path) -> np.ndarray:
    rows = np.fromfile(directory / TRACK_DIR / ROWS_FILE, dtype="<f8")
    return rows.reshape(-1, LEADING + 2 * PER_SPACECRAFT)


def _place(rows: np.ndarray, t: float) -> np.ndarray:
    """The chaser in the station's RIC frame at ``t``, from the copy's own track."""
    row = rows[int(np.argmin(np.abs(rows[:, 0] - t)))]
    chaser, station = row[LEADING : LEADING + 6], row[LEADING + 9 : LEADING + 15]
    return ric_basis(station[:3], station[3:]) @ (chaser[:3] - station[:3])


def test_a_route_reaches_its_waypoints_in_the_copy(tmp_path: Path, snapshot: Snapshot) -> None:
    """Thruster burns bring the chaser to each hold, and the way through the zone keeps the rules.

    The arrival is read from the copy's track, not from the solver's record. The burns after
    the gate are a stage of their own.
    """
    route = _route(
        _to(-1000.0, hold_s=120.0, gate=True), _to(-250.0, hold_s=120.0), _to(-100.0, t=5400.0)
    )
    summary = predict(APPROACH, snapshot, 6000.0, tmp_path, start="estimate", route=route)
    found = summary["route"]
    assert found["met"], found
    rows = _rows(tmp_path)
    for goal in found["goals"]:
        off = np.linalg.norm(_place(rows, goal["arrive_t"]) - goal["position_m"])
        assert off <= goal["tolerance"], f"{off:.2f} m from {goal['position_m']}"
    held = np.linalg.norm(_place(rows, 5900.0) - [0.0, -100.0, 0.0])
    assert held < 10.0, f"the chaser is {held:.1f} m from its last waypoint 500 s after arriving"
    assert found["stages"][:2] == [0, 0] and set(found["stages"][2:]) == {1}, found["stages"]
    assert len(found["stages"]) == len(summary["maneuvers"]), found
    assert summary["safety"]["violations"] == [], summary["safety"]["violations"]
    assert not (tmp_path / SOLVE_DIR).exists(), "a correcting copy is left behind"


def test_one_hop_may_leave_the_corridor_where_several_keep_it(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    """The cost of each arrival says whether it keeps the rules, and one that does is taken."""
    goals = [_to(-250.0, t=2400.0, hold_s=60.0), _to(-50.0, t=4500.0)]
    wide = predict(
        APPROACH,
        snapshot,
        5000.0,
        tmp_path / "one",
        route=_route(goals[0], {**goals[1], "hops": 1}, method="impulse"),
    )
    kept = predict(
        APPROACH, snapshot, 5000.0, tmp_path / "any", route=_route(*goals, method="impulse")
    )
    assert {v["rule"] for v in wide["safety"]["violations"]} >= {"corridor"}, wide["safety"]
    assert kept["route"]["goals"][1]["hops"] > 1, kept["route"]["goals"]
    late = [v for v in kept["safety"]["violations"] if v["from"] > 2460.0]
    assert late == [], late


def test_a_change_of_altitude_and_plane_ends_on_the_orbit_asked_for(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    """A Hohmann transfer then a plane change leave a circular orbit at the height and tilt."""
    route = _route(
        {"kind": "altitude", "altitude_m": 650e3},
        {"kind": "inclination", "inclination_deg": 0.2},
        method="impulse",
    )
    summary = predict(APPROACH, snapshot, 9000.0, tmp_path, route=route)
    assert summary["route"]["met"], summary["route"]
    gravity = Gravity(3.98600436e14, 6378136.6)
    end = _rows(tmp_path)[-1, LEADING : LEADING + 6]
    assert gravity.axis(end) - gravity.radius_m == pytest.approx(650e3, abs=1000.0)
    assert gravity.eccentricity(end) < 1e-3
    assert math.degrees(inclination(end)) == pytest.approx(0.2, abs=0.01)


def test_a_phase_goal_moves_along_the_targets_orbit(tmp_path: Path, snapshot: Snapshot) -> None:
    """One revolution takes the chaser from 3 km behind to 10 km ahead, on the same orbit."""
    route = _route({"kind": "phase", "around": "station", "in_track_m": 10e3}, method="impulse")
    summary = predict(APPROACH, snapshot, 6600.0, tmp_path, route=route)
    goal = summary["route"]["goals"][0]
    place = _place(_rows(tmp_path), goal["arrive_t"])
    assert summary["route"]["met"], goal
    assert place[1] == pytest.approx(10e3, abs=30.0) and abs(place[0] + 7.1) < 30.0, place


def test_a_goal_with_no_time_to_reach_it_says_so(tmp_path: Path, snapshot: Snapshot) -> None:
    """A transfer under the shortest one, and an orbit reached past the window, are refused."""
    soon = _route(_to(-500.0, t=snapshot.t + 310.0))
    with pytest.raises(PlanError, match=f"under {SHORTEST_S:.0f} s"):
        predict(APPROACH, snapshot, 2000.0, tmp_path, route=soon)
    far = _route({"kind": "altitude", "altitude_m": 650e3})
    with pytest.raises(PlanError, match="look further ahead"):
        predict(APPROACH, snapshot, 1200.0, tmp_path, route=far)
