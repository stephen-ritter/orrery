"""Approach rules: the section, the corridor, drifts after thrust stops, and the retreat."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pytest
from Basilisk.utilities import RigidBodyKinematics as rbk

from sim.approach import (
    RETREAT_NEARER,
    ApproachError,
    _dcm,
    drifts,
    pairs,
    relative,
    retreat,
    section,
    violations,
)
from sim.orbits import Gravity, coast, inclination

R = 7.0e6
RCS = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]


def _doc(thrusters: list[list[int]] | None = None, **changes: Any) -> dict[str, Any]:  # noqa: ANN401
    approach = {
        "spacecraft": "chaser",
        "around": "station",
        "axis": [0.0, -1.0, 0.0],
        "half_angle_deg": 10.0,
        "radius_m": 2.0,
        "length_m": 500.0,
        "contact_m": 10.0,
        "speed_limit": [
            {"within_m": 500.0, "closing_mps": 1.0},
            {"within_m": 100.0, "closing_mps": 0.1},
        ],
        **changes,
    }
    nozzles = [{"direction_B": d} for d in (RCS if thrusters is None else thrusters)]
    return {
        "world": {"central_body": "earth"},
        "spacecraft": [
            {"name": "chaser", "effectors": [{"type": "thrusters", "thrusters": nozzles}]},
            {"name": "station"},
        ],
        "keep_out": [{"around": "station", "radius_m": 200.0}],
        "approach": [approach],
    }


def _station() -> np.ndarray:
    """The station on a circular orbit: radial +x, in-track +y, cross-track +z."""
    return np.array([R, 0, 0, 0, math.sqrt(Gravity.of(_doc()).mu / R), 0, 0, 0, 0], dtype=float)


def _near(offset_m: Sequence[float], leaving_mps: Sequence[float]) -> np.ndarray:
    """A craft at a place in the station's rotating frame, moving in it at ``leaving_mps``."""
    out = _station()
    turn = np.array([0.0, 0.0, out[4] / R])
    out[:3] += offset_m
    out[3:6] += np.cross(turn, offset_m) + leaving_mps
    return out


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"spacecraft": "ghost"}, "names no spacecraft"),
        ({"spacecraft": "station"}, "cannot approach itself"),
        ({"axis": [0.0, 0.0, 0.0]}, "not zero"),
        ({"half_angle_deg": 90.0}, "less than 90"),
        ({"contact_m": 0.0}, "greater than 0"),
        ({"cone": 3}, "Extra inputs"),
    ],
)
def test_an_approach_that_cannot_be_used_is_refused(changes: dict, why: str) -> None:
    """Names, the direction and each size are checked before a launch."""
    with pytest.raises(ApproachError, match=why):
        section(_doc(**changes))


def test_attitudes_read_as_basilisk_reads_them() -> None:
    """The MRP rotation matches Basilisk's."""
    sigma = np.array([[0.1, -0.2, 0.3], [0.0, 0.0, 0.414214]])
    for row, got in zip(sigma, _dcm(sigma), strict=True):
        assert np.allclose(got, rbk.MRP2C(row)), row


def test_the_corridor_is_the_way_through_the_zone() -> None:
    """In the cone behind the station the zone is open; ahead of it or beside it, not."""
    pair = pairs(_doc())[0]
    places = [[0, -150, 0], [0, -150, 20], [0, -150, 60], [0, 150, 0], [0, -900, 300]]
    craft = np.stack([_near(p, [0, 0, 0]) for p in places])
    target = np.repeat(_station()[None], len(places), axis=0)
    geometry = relative(pair, craft, target)
    assert geometry.in_corridor.tolist() == [True, True, False, False, False]
    found = violations(pair, np.arange(len(places)), geometry)
    rules = {(v["rule"], v["from"], v["until"]) for v in found}
    assert rules == {("keep_out", 2.0, 3.0), ("corridor", 2.0, 3.0)}, found


def test_a_body_frame_corridor_turns_with_the_target() -> None:
    """Turned 90 degrees about cross-track, the station's body -y points along +radial."""
    pair = pairs(_doc(frame="body"))[0]
    target = _station()
    target[6:9] = np.asarray(rbk.C2MRP(np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1.0]]))).ravel()
    axis_N = np.asarray(rbk.MRP2C(target[6:9])).T @ [0.0, -1.0, 0.0]
    craft = np.stack([_near(list(100 * axis_N), [0, 0, 0]), _near([0, -100, 0], [0, 0, 0])])
    got = relative(pair, craft, np.repeat(target[None], 2, axis=0)).in_corridor
    assert got.tolist() == [True, False], axis_N


def test_the_nearest_speed_limit_holds() -> None:
    """At 50 m the 100 m limit applies, at 300 m the 500 m one, and leaving breaks neither."""
    pair = pairs(_doc())[0]
    states = [
        _near([0, -50, 0], [0, 0.2, 0]),
        _near([0, -300, 0], [0, 0.2, 0]),
        _near([0, -300, 0], [0, 1.5, 0]),
        _near([0, -50, 0], [0, -3.0, 0]),
    ]
    geometry = relative(pair, np.stack(states), np.repeat(_station()[None], 4, axis=0))
    broken = [(v["from"], v["limit"]) for v in violations(pair, np.arange(4), geometry)]
    assert broken == [(0.0, 0.1), (2.0, 1.0)], broken


def test_a_drift_is_judged_by_where_it_starts() -> None:
    """Outside the zone a drift must stay out; inside it, beyond contact range."""
    doc = _doc()
    states = [
        _near([0, -1000, 0], [0, 0, 0]),
        _near([0, -1000, 0], [0, 1.0, 0]),
        _near([0, -100, 0], [0, 0, 0]),
        _near([0, -100, 0], [0.0, 0.5, 0]),
    ]
    target = np.repeat(_station()[None], 4, axis=0)
    found = drifts(Gravity.of(doc), pairs(doc)[0], np.stack(states), target)
    assert [d["limit_m"] for d in found] == [200.0, 200.0, 10.0, 10.0], found
    assert found[0]["clear"] and found[2]["clear"], f"a craft at rest behind drifts in: {found}"
    assert found[0]["enters_s"] is None, found[0]


def test_an_aimed_drift_is_not_clear_and_a_retreat_makes_it_so() -> None:
    """A craft closing on the station inside the zone gets a burn that opens the range.

    The burn is checked by coasting the pair on: it never comes nearer than allowed, and is
    out of the zone at the end.
    """
    doc = _doc()
    states = {"station": _station(), "chaser": _near([0, -60, 0], [0.05, 0.15, 0])}
    before = drifts(
        Gravity.of(doc), pairs(doc)[0], states["chaser"][None], states["station"][None]
    )[0]
    found = retreat(doc, states, "chaser")
    assert found["dv_N"] is not None, f"no burn although the drift gives {before}"
    after = states["chaser"][None, :6].copy()
    after[0, 3:] += found["dv_N"]
    ranges = []
    for t in np.linspace(0.0, 5400.0, 541):
        pair = coast(Gravity.of(doc), np.stack([after[0], states["station"][:6]]), t)
        ranges.append(float(np.linalg.norm(pair[0, :3] - pair[1, :3])))
    assert min(ranges) >= RETREAT_NEARER * 60.0 - 0.1, min(ranges)
    assert ranges[-1] > 200.0, ranges[-1]


def test_a_retreat_uses_only_what_the_thrusters_can_push() -> None:
    """A lone forward engine cannot back away; without thrusters there is no retreat at all."""
    states = {"station": _station(), "chaser": _near([0, -60, 0], [0, 0.1, 0])}
    with pytest.raises(ApproachError, match="no burn up to"):
        retreat(_doc([[0, 1, 0]]), states, "chaser")
    with pytest.raises(ApproachError, match="no thrusters"):
        retreat(_doc([]), states, "chaser")
    with pytest.raises(ApproachError, match="no rule covers"):
        retreat(_doc(), states, "station")


def test_a_clear_drift_outside_the_zone_needs_no_burn() -> None:
    """At rest 1 km behind, stopping is enough."""
    states = {"station": _station(), "chaser": _near([0, -1000, 0], [0, 0, 0])}
    assert retreat(_doc(), states, "chaser")["dv_N"] is None


def test_the_light_model_keeps_an_orbit() -> None:
    """A circular orbit comes back to its start after its period, in its plane."""
    gravity = Gravity.of(_doc())
    state = _station()[:6]
    back = coast(gravity, state[None], gravity.period(state))[0]
    assert np.linalg.norm(back[:3] - state[:3]) < 0.05, back - state
    assert inclination(state) == 0.0
    oblate = Gravity.of({"world": {"gravities": [{"name": "earth", "grav_order": 2}]}})
    assert oblate.j2 > 0.0, "an oblate Earth is flown as a point mass"
