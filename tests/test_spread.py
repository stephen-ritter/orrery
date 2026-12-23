"""A spread flies copies that differ by what the ground may have wrong, about its own estimate."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from services.agent import HttpError, Process
from services.world import Run, Settings, World
from sim import forge_scenario as fz
from sim.ground_model import Belief, GroundModel, StateError, belief
from sim.keep_out import KeepOutError
from sim.keep_out import section as keep_out
from sim.predict import (
    PLAN_FILE,
    STATE_FILE,
    SUMMARY_FILE,
    TRACK_DIR,
    PredictError,
    Snapshot,
    VehicleState,
    capture,
    fly_copy,
    predict,
)
from sim.spread import (
    INSIDE_SIGMAS,
    PROGRESS_FILE,
    SPREAD_DIR,
    SPREAD_FILE,
    Sensing,
    closest,
    epochs,
    fly_one,
    gather,
    place,
    possible,
    reference,
    ric_basis,
    run,
)

RENDEZVOUS = Path(__file__).resolve().parent.parent / "sim" / "scenarios" / "rendezvous.toml"
MODEL = """
[ground_model]
seed = 3
mass = 0.02
thrust = 0.03
"""
NAMES = ["chief", "deputy"]


@pytest.fixture(scope="module")
def planned(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Snapshot]:
    """A scenario with a ground model, a finished 5 m/s plan of it, and the true snapshot."""
    root = tmp_path_factory.mktemp("spread")
    scenario = root / "rendezvous.toml"
    scenario.write_text(RENDEZVOUS.read_text(encoding="utf-8") + MODEL, encoding="utf-8")
    live = fz.ForgeFleet(scenario, kp_rads=np.zeros(3))
    live.run_to(30.0)
    snapshot = capture(live)
    directory = root / "p1"
    directory.mkdir()
    (directory / STATE_FILE).write_text(json.dumps(snapshot.to_dict()), encoding="utf-8")
    burn = {"spacecraft": "chief", "t": 60.0, "dv_mps": [0.0, 5.0, 0.0], "method": "point"}
    predict(scenario, snapshot, 300.0, directory, plan=[burn], start="estimate")
    return scenario, directory, snapshot


def _known() -> tuple[Snapshot, dict[str, dict[str, str]]]:
    crafts = [
        VehicleState(n, [7.0e6 + k, 0.0, 0.0], [0.0, 7500.0, 0.0], [0.1, 0.0, 0.0], [0.0] * 3)
        for k, n in enumerate(NAMES)
    ]
    source = {"orbit": "gnss", "attitude": "star tracker", "rate": "gyro"}
    return Snapshot(30, 30.0, 30.0, None, crafts), dict.fromkeys(NAMES, source)


def test_a_draw_depends_on_the_seed_and_copy_alone() -> None:
    """The same seed and copy give the same state; another of either gives a different one."""
    known, sources = _known()
    model = GroundModel(seed=3, mass=0.02)
    sensors = dict.fromkeys(NAMES, Sensing(15.0, 0.01, 1e-4))

    def drawn(seed: int, k: int) -> list[float]:
        return possible(known, sources, model, sensors, seed, k).snapshot.vehicles[0].r_N

    assert drawn(1, 4) == drawn(1, 4)
    assert drawn(1, 4) != drawn(1, 5) and drawn(1, 4) != drawn(2, 4), "two draws agree"


def test_the_draws_match_the_errors_the_sensors_and_the_model_state() -> None:
    """GNSS errors wander to 3 sigma and scatter by 2; masses scatter about the ground's number."""
    known, sources = _known()
    model = GroundModel(seed=3, mass=0.02, thrust=0.03)
    sensors = dict.fromkeys(NAMES, Sensing(15.0, 0.01, 0.0))
    draws = [possible(known, sources, model, sensors, 0, k) for k in range(400)]
    off = np.array([np.subtract(d.snapshot.vehicles[0].r_N, known.vehicles[0].r_N) for d in draws])
    assert abs(off).max() <= 45.0 + 1e-6, f"an error passes the receiver's limit: {abs(off).max()}"
    assert off.std() == pytest.approx(30.0, rel=0.1), f"errors scatter by {off.std():.1f} m"
    ground = belief(model, "chief")
    ratios = np.array([ground.mass / d.beliefs["chief"].mass for d in draws])
    assert ratios.mean() == pytest.approx(1.0, abs=0.004), ratios.mean()
    assert ratios.std() == pytest.approx(0.02, rel=0.15), ratios.std()


def test_a_relative_state_moves_with_the_vehicle_it_is_relative_to() -> None:
    """The pair's separation scatters by the relative error, not by the absolute one."""
    known, sources = _known()
    model = GroundModel(
        state={
            "chief": StateError(position_m=100.0, velocity_mps=0.1),
            "deputy": StateError(position_m=0.05, velocity_mps=0.001, relative_to="chief"),
        }
    )
    sensors = dict.fromkeys(NAMES, Sensing())
    apart, moved = [], []
    for k in range(100):
        a, b = possible(known, sources, model, sensors, 0, k).snapshot.vehicles
        apart.append(np.subtract(b.r_N, a.r_N) - [1.0, 0.0, 0.0])
        moved.append(np.subtract(a.r_N, known.vehicles[0].r_N))
    assert np.std(apart) == pytest.approx(0.05, rel=0.2), np.std(apart)
    assert np.std(moved) == pytest.approx(100.0, rel=0.2), np.std(moved)


def test_a_copy_flies_the_burn_the_ground_orders(
    planned: tuple[Path, Path, Snapshot], tmp_path: Path
) -> None:
    """A vehicle lighter and stronger than the ground believes gets more Δv than was ordered."""
    scenario, directory, _ = planned
    ref = reference(scenario, directory, 0)
    ordered = float(np.linalg.norm(ref.maneuvers[0]["dv_mps"]))
    ground = {n: belief(ref.model, n) for n in NAMES}
    for method in ("point", "impulse"):
        plan = [{**ref.maneuvers[0], "method": method}]
        truth = {n: Belief(mass=g.mass / 1.05, thrust=g.thrust * 1.03) for n, g in ground.items()}
        _, flown = fly_copy(
            scenario, ref.rest, ref.known, 200.0, tmp_path / method, 1.0, plan, truth, ground
        )
        got = flown[0]["delivered_mps"] / ordered
        # Fuel carries no error, so the mass is off by less than the hub's 5%.
        assert 1.03 * 1.04 < got < 1.03 * 1.051, f"{method}: {got:.4f} of the order arrives"


def test_the_true_flight_lands_inside_the_spread(
    planned: tuple[Path, Path, Snapshot], tmp_path: Path
) -> None:
    """The world's own state and numbers, flying the ground's orders, stay where copies are."""
    scenario, directory, snapshot = planned
    ref = reference(scenario, directory, 0)
    work = tmp_path / SPREAD_DIR
    work.mkdir()
    ref = replace(ref, work=work)
    spread = gather(ref, [fly_one(ref, k) for k in range(24)])
    assert not list(work.iterdir()), "a copy leaves its track behind"
    design = dict.fromkeys(NAMES, Belief())
    ground = {n: belief(ref.model, n) for n in NAMES}
    fly_copy(
        scenario,
        ref.rest,
        snapshot,
        ref.horizon_s,
        tmp_path / "truth",
        1.0,
        ref.maneuvers,
        design,
        sized_by=ground,
    )
    t, true = ref.states(tmp_path / "truth")
    _, plan = ref.states(directory / TRACK_DIR)
    for n, name in enumerate(NAMES):
        for e in epochs(len(t))[::20]:
            frame = ric_basis(plan[e, n, :3], plan[e, n, 3:])
            off = frame @ (true[e, n, :3] - plan[e, n, :3])
            sigmas = place(spread, name, t[e], off)
            assert sigmas is not None and sigmas < INSIDE_SIGMAS, f"{name} at {t[e]}: {sigmas}"
    far = place(spread, "chief", t[-1], [0.0, 1.0e6, 0.0])
    assert far is not None and far > INSIDE_SIGMAS, f"1000 km away is {far} sigmas"
    assert place(spread, "chief", t[-1] + 1.0, [0.0] * 3) is None, "a time past the window"
    pair = spread["pairs"][0]
    assert len(pair["miss_ric_m"]) == 24 and pair["closest_m"]["min"] <= pair["closest_m"]["p05"]
    assert spread["keep_out"] == [
        {"around": "deputy", "radius_m": 1000.0, "spacecraft": "chief", "entered": 0}
    ]


def test_a_spread_repeats_whatever_the_number_of_workers(
    planned: tuple[Path, Path, Snapshot], tmp_path: Path
) -> None:
    """One worker and three write the same spread, and the progress ends at every copy."""
    scenario, directory, _ = planned
    found = []
    for at_once in (1, 3):
        own = tmp_path / f"w{at_once}"
        shutil.copytree(directory, own)
        run(scenario, own, 10, 5, at_once)
        spread = json.loads((own / SPREAD_DIR / SPREAD_FILE).read_text(encoding="utf-8"))
        spread.pop("wall_s")
        found.append(spread)
        progress = json.loads((own / SPREAD_DIR / PROGRESS_FILE).read_text(encoding="utf-8"))
        assert progress == {"done": 10, "copies": 10}, progress
    assert found[0] == found[1], "the workers change the spread"


def test_a_prediction_with_nothing_to_vary_is_refused(
    planned: tuple[Path, Path, Snapshot], tmp_path: Path
) -> None:
    """A copy of the truth has no spread, and neither has a ground that errs in nothing."""
    scenario, directory, _ = planned
    own = tmp_path / "p"
    shutil.copytree(directory, own)
    summary = json.loads((own / SUMMARY_FILE).read_text(encoding="utf-8"))
    (own / SUMMARY_FILE).write_text(json.dumps({**summary, "start": "truth"}), encoding="utf-8")
    with pytest.raises(PredictError, match="started from the truth"):
        reference(scenario, own, 0)


def test_the_closest_approach_is_found_between_rows() -> None:
    """Two vehicles crossing between samples are found at the crossing, not at a sample."""
    t = np.arange(0.0, 5.0)
    still = np.zeros((5, 6))
    passing = np.zeros((5, 6))
    passing[:, 0], passing[:, 1], passing[:, 3] = 100.0 * (t - 2.4), 3.0, 100.0
    at, range_m, row = closest(still, passing, t, 0.5)
    assert (at, range_m) == (pytest.approx(2.4), pytest.approx(3.0)), (at, range_m)
    assert row == 2


@pytest.mark.parametrize(
    ("zones", "why"),
    [
        ([{"around": "moon", "radius_m": 1.0}], "names no spacecraft"),
        ([{"around": "chief", "radius_m": 0.0}], "greater than 0"),
        ([{"around": "chief", "radius_m": 1.0}, {"around": "chief", "radius_m": 2.0}], "two zones"),
    ],
)
def test_a_keep_out_zone_that_cannot_be_used_is_refused(zones: list, why: str) -> None:
    """A zone names a spacecraft of the scenario once and has a size."""
    with pytest.raises(KeepOutError, match=why):
        keep_out({"spacecraft": [{"name": n} for n in NAMES], "keep_out": zones})


def _world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: str = "estimate"
) -> tuple[World, Run]:
    """A world holding one finished prediction, whose processes never start."""
    monkeypatch.setattr(Process, "start", lambda self: None)
    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    held = world.runs["r1"] = Run(tmp_path / "r1", "rendezvous", [("chief", 0), ("deputy", 1)])
    out = held.predictions / "p1"
    out.mkdir(parents=True)
    state = {"tick": 60, "elapsed_s": 60.0, "t": 60.0, "epoch": None, "vehicles": []}
    (out / STATE_FILE).write_text(json.dumps(state))
    (out / PLAN_FILE).write_text(json.dumps({"start": start}))
    (out / SUMMARY_FILE).write_text(json.dumps({"start": start, "maneuvers": []}))
    return world, held


def test_the_world_flies_one_spread_at_a_time_and_drops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A spread reports its progress, holds off another, and goes when it is dropped."""
    world, held = _world(tmp_path, monkeypatch)
    started = world.spread("r1", "p1", {"copies": 50, "seed": 2})["spread"]
    assert (started["done"], started["copies"]) == (0, 50), started
    argv = held.spreads["p1"].argv
    assert argv[argv.index("--copies") + 1] == "50" and argv[argv.index("--seed") + 1] == "2", argv
    stopped: list[float] = []
    monkeypatch.setattr(Process, "running", property(lambda self: not stopped))
    monkeypatch.setattr(Process, "stop", lambda self, grace: stopped.append(grace))
    assert world.predictions("r1")[0]["spread"]["state"] == "running"
    with pytest.raises(HttpError) as second:
        world.spread("r1", "p1", {})
    assert second.value.status == 409, second.value
    assert world.drop_spread("r1", "p1")["spread"] is None
    assert stopped, "the dropped spread flies on"
    with pytest.raises(HttpError) as gone:
        world.drop_spread("r1", "p1")
    assert gone.value.status == 404, gone.value


def test_the_world_keeps_the_scatter_and_lists_what_was_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing leaves out the scatter over time, which the world places the live run in."""
    world, held = _world(tmp_path, monkeypatch)
    world.spread("r1", "p1", {})
    held.spreads.clear()
    assert world.predictions("r1")[0]["spread"]["state"] == "failed"
    craft = {"spacecraft": "chief", "mean_ric_m": [], "cov_ric_m2": [], "end_miss_m": {}}
    path = held.predictions / "p1" / SPREAD_DIR / SPREAD_FILE
    path.write_text(json.dumps({"copies": 100, "t": [0.0], "spacecraft": [craft]}))
    found = world.predictions("r1")[0]["spread"]
    assert found["state"] == "done", found
    assert found["found"] == {
        "copies": 100,
        "spacecraft": [{"spacecraft": "chief", "end_miss_m": {}}],
    }


@pytest.mark.parametrize("body", [{"copies": 5}, {"copies": 501}, {"copies": 50.5}, {"seed": -1}])
def test_a_spread_out_of_range_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    """A copy count outside 10 to 500 or a negative seed is a bad request."""
    world, _ = _world(tmp_path, monkeypatch)
    with pytest.raises(HttpError) as refused:
        world.spread("r1", "p1", body)
    assert refused.value.status == 400, refused.value


def test_a_spread_of_the_truth_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A prediction that started from the truth has nothing for the ground to have wrong."""
    world, _ = _world(tmp_path, monkeypatch, start="truth")
    with pytest.raises(HttpError, match="started from the truth"):
        world.spread("r1", "p1", {})
