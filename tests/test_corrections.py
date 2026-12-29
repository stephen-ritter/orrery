"""Correction burns: sized from the ground's knowledge, kept to the rules, and worth flying."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pytest

from sim import forge_scenario as fz
from sim.corrections import RECEIVER_SIGMAS, CorrectionError, Corrector, doubt_mps, foresee
from sim.forge_scenario.cli import _corrections
from sim.ground_model import GroundModel, Sensing, StateError
from sim.instructor import Instructor
from sim.maneuvers import PlanError, ric_basis
from sim.orbits import coast
from sim.predict import STATE_FILE, PredictError, Snapshot, capture, predict
from sim.run_control import Refused
from sim.scenario_events import load_document
from sim.spread import fly_one, gather, reference

APPROACH = Path(__file__).resolve().parent.parent / "sim" / "scenarios" / "approach.toml"
MU = 3.98600436e14


def _pair(behind_m: float, off_mps: float = 0.0) -> dict[str, np.ndarray]:
    """A station on a circular orbit and a chaser at rest behind it, plus a radial speed."""
    speed = math.sqrt(MU / 7.0e6)
    station = np.array([7.0e6, 0.0, 0.0, 0.0, speed, 0.0, 0.0, 0.0, 0.0])
    angle = -behind_m / 7.0e6
    turn = np.array(
        [[math.cos(angle), -math.sin(angle), 0], [math.sin(angle), math.cos(angle), 0], [0, 0, 1]]
    )
    chaser = np.concatenate([turn @ station[:3], turn @ station[3:6], np.zeros(3)])
    chaser[3] += off_mps
    return {"chaser": chaser, "station": station}


def _order(**more: Any) -> dict[str, Any]:  # noqa: ANN401
    return {
        "vehicle": "chaser",
        "around": "station",
        "until": 1600.0,
        "aim_m": [0.0, -1000.0, 0.0],
        "drift_m": [0.0, 0.0, 0.0],
        "limit_mps": 0.1,
        "role": "correction",
        "clear": True,
        **more,
    }


@pytest.fixture(scope="module")
def corrector() -> Corrector:
    """The approach scenario's, whose ground states both orbits."""
    return Corrector(load_document(APPROACH), {})


def test_a_correction_takes_out_the_miss(corrector: Corrector) -> None:
    """From a drifting vehicle the Δv found ends at the aim, where coasting misses it."""
    states = _pair(1000.0, off_mps=0.02)
    found = corrector.size(_order(), states, 1000.0)
    assert found["miss_m"] > 5.0 and found["skipped"] is None, found
    left = states["chaser"][:6].copy()
    left[3:] += found["dv_N"]
    ends = coast(corrector.gravity, np.stack([states["station"][:6], left]), 600.0)
    place = ric_basis(ends[0, :3], ends[0, 3:]) @ (ends[1, :3] - ends[0, :3])
    assert np.linalg.norm(place - [0.0, -1000.0, 0.0]) < 0.05, place


def test_a_miss_the_ground_cannot_tell_from_its_errors_is_left(corrector: Corrector) -> None:
    """A correction under the size the ground's own errors ask for is not flown."""
    found = corrector.size(_order(), _pair(1000.0, off_mps=0.0005), 1000.0)
    assert found["dv_N"] is None and "ground's errors" in found["skipped"], found


def test_a_leg_gone_wrong_is_refused_not_corrected(corrector: Corrector) -> None:
    """A burn over the leg's limit, or an arrival already past, asks for a new plan."""
    with pytest.raises(CorrectionError, match="plan again"):
        corrector.size(_order(), _pair(1000.0, off_mps=0.5), 1000.0)
    with pytest.raises(CorrectionError, match="passed"):
        corrector.size(_order(), _pair(1000.0), 1600.0)


def test_a_correction_that_breaks_a_rule_is_not_flown(corrector: Corrector) -> None:
    """An aim on the station's far side, through it, is refused by the rules."""
    order = _order(until=1400.0, aim_m=[0.0, 300.0, 0.0], limit_mps=5.0)
    found = corrector.size(order, _pair(205.0), 1000.0)
    assert found["dv_N"] is None and "approach rule" in found["skipped"], found


def test_a_correction_need_not_be_clearer_than_the_plan(corrector: Corrector) -> None:
    """Where the plan drifts too near if thrust stops, a correction back to it may as well."""
    order = _order(until=2549.0, aim_m=[0.0, -150.0, 0.0], limit_mps=5.0)
    held = corrector.size(order, _pair(250.0), 1000.0)
    free = corrector.size({**order, "clear": False}, _pair(250.0), 1000.0)
    assert free["share"] == 1.0 and (held.get("share") or 0.0) < 1.0, (held, free)


def test_a_correction_over_a_speed_limit_is_cut_to_what_keeps_it(corrector: Corrector) -> None:
    """A vehicle late for its arrival speeds up as far as the limit there lets it."""
    states = _pair(900.0)
    states["chaser"][4] += 0.95
    late = _order(until=1500.0, aim_m=[0.0, -350.0, 0.0], limit_mps=5.0)
    found = corrector.size(late, states, 1000.0)
    assert 0.0 < found["share"] < 1.0, found


def test_a_departure_leaves_from_where_the_vehicle_is(corrector: Corrector) -> None:
    """From 20 m short of its hold the sized burn arrives, where the planned one is 20 m off."""
    order = _order(role="departure", aim_m=[0.0, -800.0, 0.0])
    planned = corrector.size({**order, "limit_mps": 9.0}, _pair(1000.0), 1000.0)["dv_N"]
    found = corrector.size({**order, "dv_N": planned}, _pair(1020.0), 1000.0)
    assert found["miss_m"] == pytest.approx(20.0, abs=1.0) and found["share"] == 1.0, found
    kept = corrector.size({**order, "dv_N": planned}, _pair(1000.0), 1000.0)
    assert np.allclose(kept["dv_N"], planned) and kept["share"] == 0.0, kept


def test_a_stop_ends_the_drift_and_is_held_near_the_plan(corrector: Corrector) -> None:
    """The stop takes out the drift there is, and refuses one far from the planned burn."""
    order = _order(role="stop", dv_N=[-0.02, 0.0, 0.0])
    found = corrector.size(order, _pair(1000.0, off_mps=0.03), 1600.0)
    assert np.allclose(found["dv_N"], [-0.03, 0.0, 0.0], atol=2e-3), found
    with pytest.raises(CorrectionError):
        corrector.size(order, _pair(1000.0, off_mps=0.5), 1600.0)


def test_a_stop_off_its_place_does_not_slide_away(corrector: Corrector) -> None:
    """Stopped 20 m too high, the vehicle stays within a few times that over an orbit."""
    states = _pair(1000.0)
    states["chaser"][:3] *= 1.0 + 20.0 / 7.0e6
    order = _order(role="stop", dv_N=[0.0, 0.0, 0.0])
    states["chaser"][3:6] += corrector.size(order, states, 1600.0)["dv_N"]
    pair = np.stack([states["station"][:6], states["chaser"][:6]])
    apart = []
    for _ in range(20):
        pair = coast(corrector.gravity, pair, 291.0)
        apart.append(float(np.linalg.norm(pair[1, :3] - pair[0, :3])))
    assert max(abs(a - 1000.0) for a in apart) < 60.0, apart


def test_an_error_two_states_share_is_not_doubt_about_their_place() -> None:
    """A state known relative to the target adds its own error only; receivers add both."""
    near, far = (
        StateError(position_m=0.0, velocity_mps=0.001),
        StateError(position_m=10.0, velocity_mps=0.01),
    )
    stated = GroundModel(state={"b": far, "a": near.model_copy(update={"relative_to": "b"})})
    assert doubt_mps(stated, {}, "a", "b", 600.0) == pytest.approx(math.sqrt(3) * 0.001)
    read = {name: Sensing(position_m=0.0, velocity_mps=0.03) for name in "ab"}
    both = RECEIVER_SIGMAS * math.sqrt(6) * 0.03
    assert doubt_mps(GroundModel(), read, "a", "b", 600.0) == pytest.approx(both)


def _record(*orders: dict[str, Any]) -> dict[str, Any]:
    place = {"around": "station", "position_m": [0.0, -50.0, 0.0], "arrive_t": 4000.0}
    return {"spacecraft": "chaser", "goals": [place], "corrections": list(orders)}


def test_a_miss_the_navigation_makes_is_foreseen(corrector: Corrector) -> None:
    """Good relative knowledge drifts past what is allowed; a late correction holds it within."""
    states = _pair(1000.0)
    (alone,) = foresee(corrector, _record(), states, 0.0)
    assert alone is not None and alone["cause"] == "growth", alone
    late = {**_order(until=4000.0), "t": 3700.0}
    (held,) = foresee(corrector, _record(late), states, 0.0)
    assert held is not None and held["cause"] is None, held
    assert held["miss_m"] < 0.2 * alone["miss_m"], (held, alone)
    weak = {**late, "limit_mps": 1e-6}
    assert foresee(corrector, _record(weak), states, 0.0) == [alone], "an unflyable one counts"


def test_receivers_alone_are_too_coarse_for_a_near_place() -> None:
    """Without a stated orbit the receivers' errors exceed what 50 m out allows."""
    document = load_document(APPROACH)
    del document["ground_model"]["state"]
    read = {name: Sensing(position_m=15.0, velocity_mps=0.01) for name in ("chaser", "station")}
    order = {**_order(until=4000.0, limit_mps=5.0), "t": 3700.0}
    (found,) = foresee(Corrector(document, read), _record(order), _pair(1000.0), 0.0)
    assert found is not None and found["cause"] == "navigation", found
    assert found["miss_m"] >= found["known_m"] > found["allowed_m"] == 5.0, found


@pytest.fixture(scope="module")
def live() -> fz.ForgeFleet:
    """The approach fleet at t = 30 s."""
    fleet = fz.ForgeFleet(APPROACH, kp_rads=np.zeros(3))
    fleet.run_to(30.0)
    return fleet


@pytest.fixture(scope="module")
def snapshot(live: fz.ForgeFleet) -> Snapshot:
    """The fleet's state."""
    return capture(live)


def _route(corrections: int) -> dict[str, Any]:
    place = {"kind": "waypoint", "around": "station", "corrections": corrections}
    return {
        "spacecraft": "chaser",
        "goals": [{**place, "position_m": [0.0, -1000.0, 0.0], "t": 2400.0}],
    }


def test_a_route_lists_its_corrections_and_flies_none_in_the_prediction(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    """Each halves the time left, and the arc's own burns are those of a route without any."""
    plain = predict(APPROACH, snapshot, 3000.0, tmp_path / "0", start="estimate", route=_route(0))
    found = predict(APPROACH, snapshot, 3000.0, tmp_path / "2", start="estimate", route=_route(2))
    assert plain["route"]["corrections"] == []
    misses = [p["route"]["goals"][0]["foreseen"]["miss_m"] for p in (plain, found)]
    assert misses[1] < misses[0], misses
    orders = found["route"]["corrections"]
    roles = ["departure", "correction", "correction", "stop"]
    assert [o["role"] for o in orders] == roles, orders
    leaves = found["maneuvers"][0]["t"]
    room = 2400.0 - leaves
    due = [o["t"] - leaves for o in orders]
    assert due == pytest.approx([0.0, room / 2, room * 3 / 4, room], abs=1.0), due
    for order, burn in zip((orders[0], orders[3]), found["maneuvers"], strict=True):
        assert order["dv_N"] == burn["dv_N"], (order, burn)
    assert found["maneuvers"] == plain["maneuvers"], "corrections change the planned burns"


def test_corrections_need_an_estimate(tmp_path: Path, snapshot: Snapshot) -> None:
    """A route from the simulation's truth is refused corrections."""
    with pytest.raises(PlanError, match="no estimate of chaser's orbit"):
        predict(APPROACH, snapshot, 3000.0, tmp_path, start="truth", route=_route(1))


def test_corrections_bring_the_copies_nearer_the_goal(tmp_path: Path, snapshot: Snapshot) -> None:
    """Over the same draws the typical miss at the goal falls, and the burns it took are told."""
    misses = {}
    for count in (0, 2):
        out = tmp_path / str(count)
        predict(APPROACH, snapshot, 3000.0, out, start="estimate", route=_route(count))
        (out / STATE_FILE).write_text(json.dumps(snapshot.to_dict()))
        (out / "spread").mkdir()
        ref = reference(APPROACH, out, 0)
        spread = gather(ref, [fly_one(ref, k) for k in range(10)])
        misses[count] = spread["goals"][0]["miss_m"]["p50"]
        assert [c["goal"] for c in spread["corrections"]] == [1] * count, spread["corrections"]
    assert spread["corrections"][0]["flown"] > 0, spread["corrections"]
    assert misses[2] < 0.6 * misses[0], misses


class _Body:
    """A spacecraft that turns an ordered Δv into a one-newton burn."""

    name = "chaser"
    has_thrusters = True
    sim_time_s = 10.0
    components: ClassVar[dict[str, Any]] = {}

    def burn_order(self, dv_N: np.ndarray, *_: Any) -> tuple[float, float, list[float]]:  # noqa: ANN401
        """One newton for as many seconds as the Δv has m/s."""
        size = float(np.linalg.norm(dv_N))
        return 1.0, size, (dv_N / size).tolist()


def _instructor(monkeypatch: pytest.MonkeyPatch) -> tuple[Instructor, list[dict[str, Any]]]:
    driver: Any = type("Driver", (), {"crosslink_modes": {}, "tick_listeners": []})()
    body: Any = _Body()
    instructor = Instructor([body], driver, [])
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(instructor, "_uplink", lambda c: sent.append(c) or {"sent": len(sent)})
    return instructor, sent


def test_the_world_sends_a_correction_as_a_burn_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """One worth flying is armed and commanded; one that is not sends nothing."""
    instructor, sent = _instructor(monkeypatch)
    answer: dict[str, Any] = {"dv_N": [0.0, 0.03, 0.0], "size_mps": 0.03, "miss_m": 9.0}
    instructor.corrections = lambda _order: dict(answer)
    done = instructor._correct(_order())
    assert [c["packet"] for c in sent] == ["FCS_CMD", "FCS_BURN"], sent
    assert done["duration_s"] == pytest.approx(0.03) and done["miss_m"] == 9.0, done
    answer.update(dv_N=None, skipped="small")
    assert instructor._correct(_order())["skipped"] == "small" and len(sent) == 2, sent


def test_a_stop_that_cannot_be_sized_is_flown_as_planned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The planned stop is safer than none; a correction that cannot be sized is refused."""
    instructor, sent = _instructor(monkeypatch)

    def fails(_order: dict[str, Any]) -> dict[str, Any]:
        raise PredictError("no estimate")

    instructor.corrections = fails
    done = instructor._correct(_order(role="stop", dv_N=[0.0, 0.0, 0.2]))
    assert done["problem"] == "no estimate" and done["duration_s"] == pytest.approx(0.2), done
    with pytest.raises(Refused, match="no estimate"):
        instructor._correct(_order())
    assert len(sent) == 2, sent


def test_the_live_world_sizes_from_the_estimate_not_the_truth(live: fz.ForgeFleet) -> None:
    """The miss it reports is the one its ground model's state has, not the simulation's."""
    now = capture(live)
    order = _order(until=now.elapsed_s + 1200.0, limit_mps=20.0, aim_m=[0.0, -3000.0, 0.0])
    found = _corrections(live, APPROACH)(order)
    corrector = Corrector(load_document(APPROACH), {})

    def miss(snapshot: Snapshot) -> float:
        states = {v.name: np.array([*v.r_N, *v.v_N, *v.sigma_BN]) for v in snapshot.vehicles}
        return corrector.size(order, states, now.elapsed_s)["miss_m"]

    known, _ = now.estimated(corrector.model)
    assert found["miss_m"] == pytest.approx(miss(known), abs=1e-6), found
    assert abs(found["miss_m"] - miss(now)) > 1e-3, "the estimate and the truth give the same miss"
