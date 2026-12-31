"""Forward prediction: a copy started from a snapshot flies the world it was taken from."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from services.agent import HttpError
from services.world import Run, Settings, World
from sim import forge_scenario as fz
from sim.predict import (
    STATE_FILE,
    PredictError,
    Snapshot,
    VehicleState,
    capture,
    derive,
    epoch_after,
    predict,
    register,
    summarize,
)
from sim.run_control import RunControl
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE, header, row_width

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"


def _rows(directory: Path) -> np.ndarray:
    head = json.loads((directory / HEADER_FILE).read_text(encoding="utf-8"))
    return np.fromfile(directory / ROWS_FILE, dtype="<f8").reshape(-1, head["row"]["width"])


def test_a_copy_from_a_snapshot_flies_the_live_world_bit_for_bit(tmp_path: Path) -> None:
    """With nothing acting on either, the copy's every row equals the live world's at that time."""
    scenario = SCENARIOS / "rendezvous.toml"
    live = fz.ForgeFleet(scenario, kp_rads=np.zeros(3))
    live.attach_track(tmp_path / "live")
    live.run_to(120.0)
    snapshot = capture(live)
    live.run_to(420.0)
    assert live.track is not None
    live.track.close()
    summary = predict(scenario, snapshot, 300.0, tmp_path / "copy")
    ours, theirs = _rows(tmp_path / "copy" / "track"), _rows(tmp_path / "live")
    by_time = {round(row[0], 6): row for row in theirs}
    matched = [(row, by_time[round(row[0], 6)]) for row in ours if round(row[0], 6) in by_time]
    assert len(matched) == len(ours) == 301, f"{len(matched)} of {len(ours)} rows share a time"
    worst = max(float(np.max(np.abs(a[1:] - b[1:]))) for a, b in matched)
    assert worst == 0.0, f"the copy left the live world by {worst:g} in some column"
    assert summary["from"] == {"tick": snapshot.tick, "t": snapshot.t}
    assert summary["until"] == pytest.approx(snapshot.t + 300.0)


def _document() -> dict:
    return {
        "simulation": {"duration": 60.0},
        "world": {"central_body": "earth", "epoch": "2026-03-20 12:00:00.0 TDB"},
        "visualization": {"enabled": True},
        "camera": [{"parent": "sc"}],
        "spacecraft": [
            {
                "name": "sc",
                "orbit": {"type": "elements", "elements": {"a": 7.0e6}},
                "viz": {"model_key": "chief"},
                "effectors": [
                    {
                        "type": "reactionWheels",
                        "wheels": [{"direction_B": [1, 0, 0]} for _ in range(2)],
                    },
                    {"type": "thrusters", "fuel_tank": {"fuel_mass": 10.0}},
                ],
            }
        ],
    }


def _snapshot(vehicles: list[VehicleState] | None = None) -> Snapshot:
    vehicle = VehicleState(
        "sc",
        [7.0e6, 1.0, 2.0],
        [0.0, 7546.0, 1.0],
        [0.1, 0.0, 0.0],
        [0.0, 0.01, 0.0],
        wheel_speeds_rads=[2.0 * math.pi, -math.pi],
        fuel_kg=7.5,
    )
    return Snapshot(
        tick=100,
        elapsed_s=100.0,
        t=100.0,
        epoch="2026-03-20 12:00:00.0 TDB",
        vehicles=[vehicle] if vehicles is None else vehicles,
    )


def test_the_copy_flies_without_the_navigation_errors() -> None:
    """The ground does not know them, so the copy's flight software reads the truth."""
    doc = _document()
    errors = {"attitude_offset_deg": [1.0, 0.0, 0.0]}
    doc["spacecraft"][0]["fsw"] = {"estimator": {"type": "simpleNav", "errors": errors}}
    assert derive(doc, _snapshot(), 900.0)["spacecraft"][0]["fsw"] == {
        "estimator": {"type": "simpleNav"}
    }


def test_the_copy_starts_from_the_snapshot_and_draws_nothing() -> None:
    """Orbit, attitude, wheels, fuel and epoch come from the snapshot; renderer parts go."""
    doc = derive(_document(), _snapshot(), 900.0)
    craft = doc["spacecraft"][0]
    assert craft["orbit"] == {
        "type": "rv",
        "rv": {"position": [7.0e6, 1.0, 2.0], "velocity": [0.0, 7546.0, 1.0]},
    }
    assert craft["attitude"]["initial"] == {
        "sigma_BN": [0.1, 0.0, 0.0],
        "omega_BN_B": [0.0, 0.01, 0.0],
    }
    speeds = [w["initial_speed"] for w in craft["effectors"][0]["wheels"]]
    assert speeds == pytest.approx([60.0, -30.0]), f"wheel speeds in rpm, got {speeds}"
    assert craft["effectors"][1]["fuel_tank"]["fuel_mass"] == 7.5
    assert doc["world"]["epoch"] == "2026-03-20 12:01:40.000000 TDB"
    assert doc["simulation"]["duration"] == 900.0
    assert "camera" not in doc and "visualization" not in doc and "viz" not in craft
    assert _document()["spacecraft"][0]["orbit"]["type"] == "elements", "the input is unchanged"


def test_an_epoch_moves_by_exact_seconds_from_any_scale() -> None:
    """A UTC epoch comes back in TDB, about 69.19 s ahead of the same UTC clock reading."""
    assert epoch_after("2026-03-20 12:00:00.0 TDB", 0.5) == "2026-03-20 12:00:00.500000 TDB"
    utc = epoch_after("2026-03-20 12:00:00.0 UTC", 0.0)
    assert utc.startswith("2026-03-20 12:01:09.18") and utc.endswith(" TDB"), utc


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ([], "the snapshot has"),
        (
            [VehicleState("sc", [7e6, 0, 0], [0, 7546, 0], [0, 0, 0], [0, 0, 0], [1.0])],
            "1 wheel speeds for 2 declared wheels",
        ),
    ],
)
def test_a_snapshot_that_does_not_fit_the_scenario_is_refused(
    change: list[VehicleState], why: str
) -> None:
    """A snapshot of other vehicles, or of other wheels, starts no copy."""
    with pytest.raises(PredictError, match=why):
        derive(_document(), _snapshot(change), 60.0)


def test_a_central_body_off_the_origin_is_refused() -> None:
    """The snapshot is relative to the central body, so it must be the inertial origin."""
    doc = _document()
    doc["world"]["spice"] = {"enabled": True, "zero_base": "sun"}
    with pytest.raises(PredictError, match="inertial origin"):
        derive(doc, _snapshot(), 60.0)


def test_the_snapshot_command_writes_the_state_once_per_id(tmp_path: Path) -> None:
    """``snapshot`` writes ``<id>/state.json``; a used or unsafe id is refused."""
    world = fz.ForgeScenario(SCENARIOS / "chief.toml", kp_rads=np.zeros(3))
    world.run_to(5.0)
    control = RunControl(None)
    register(control, world, tmp_path)
    reply = control.apply({"kind": "snapshot", "id": "p1"}, tick=5, sim_time_s=5.0, source="t")
    assert reply["ok"] and reply["t"] == pytest.approx(5.0), reply
    state = Snapshot.from_dict(json.loads((tmp_path / "p1" / STATE_FILE).read_text()))
    assert [v.name for v in state.vehicles] == ["chief"]
    assert np.linalg.norm(state.vehicles[0].r_N) == pytest.approx(7.0e6, rel=1e-3)
    again = control.apply({"kind": "snapshot", "id": "p1"}, tick=5, sim_time_s=5.0, source="t")
    assert not again["ok"] and "exists" in again["error"], again
    unsafe = control.apply({"kind": "snapshot", "id": "../x"}, tick=5, sim_time_s=5.0, source="t")
    assert not unsafe["ok"], unsafe


def _track(directory: Path, t: np.ndarray, sun: np.ndarray, r: list[np.ndarray]) -> None:
    head = header(
        scenario="s",
        central_body="earth",
        radius_m=6.378e6,
        epoch=None,
        dt_s=1.0,
        spacecraft=[f"v{i}" for i in range(len(r))],
        stations=[],
    )
    width = row_width(len(r))
    head["row"] = {"width": width}
    head["stations"] = [{"name": "gs"}]
    directory.mkdir()
    (directory / HEADER_FILE).write_text(json.dumps(head))
    rows = np.zeros((len(t), width))
    rows[:, 0] = t
    rows[:, 10:13] = sun
    for k, rk in enumerate(r):
        rows[:, 16 + 9 * k : 19 + 9 * k] = rk
    rows.astype("<f8").tofile(directory / ROWS_FILE)


def test_the_summary_finds_shadow_passes_and_the_closest_approach(tmp_path: Path) -> None:
    """Shadow behind the Earth, passes open at the window's edges and the pair's minimum."""
    t = np.arange(0.0, 6.0)
    sun = np.tile([1.496e11, 0.0, 0.0], (6, 1))
    x = np.array([7e6, 7e6, -7e6, -7e6, 7e6, 7e6])
    first = np.column_stack([x, np.zeros(6), np.zeros(6)])
    second = first + np.array([[0, d, 0] for d in (900.0, 500.0, 100.0, 400.0, 800.0, 900.0)])
    _track(tmp_path / "track", t, sun, [first, second])
    (tmp_path / "track" / ACCESS_FILE).write_text(
        '{"t":0.0,"pairs":[[0,0]]}\n{"t":2.0,"pairs":[]}\n{"t":4.0,"pairs":[[0,1]]}\n'
    )
    summary = summarize(tmp_path / "track")
    umbra = [e for e in summary["eclipses"] if e["kind"] == "umbra" and e["spacecraft"] == "v0"]
    assert umbra == [{"spacecraft": "v0", "kind": "umbra", "entry": 2.0, "exit": 4.0}]
    assert summary["passes"] == [
        {"station": "gs", "spacecraft": "v0", "aos": None, "los": 2.0},
        {"station": "gs", "spacecraft": "v1", "aos": 4.0, "los": None},
    ]
    assert summary["closest"] == [{"a": "v0", "b": "v1", "t": 2.0, "range_m": 100.0}]


def test_the_world_passes_its_predictions_directory(tmp_path: Path) -> None:
    """Every world serves the snapshot command into its run's predictions directory."""
    run = Run(tmp_path, "chief", [("chief", 0)])
    argv = World._argv(run, {"duration": 5})
    assert argv[argv.index("--predictions") + 1] == str(tmp_path / "predictions")


def test_a_prediction_of_an_unknown_run_is_refused(tmp_path: Path) -> None:
    """The world service answers 404 for a run it does not host."""
    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    with pytest.raises(HttpError) as caught:
        world.predict("r1", {"id": "p1", "horizon_s": 60})
    assert caught.value.status == 404, caught.value


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({"id": "P!", "horizon_s": 60}, "not a prediction id"),
        ({"id": "p1", "horizon_s": 0}, "horizon_s"),
        ({"id": "p1", "horizon_s": 1e9}, "horizon_s"),
        ({"id": "p1", "horizon_s": 60, "sample_s": -1}, "sample_s"),
    ],
)
def test_a_prediction_request_out_of_range_is_refused(tmp_path: Path, body: dict, why: str) -> None:
    """An unsafe id, a horizon outside (0, 7 days] or a non-positive sample is a 400."""
    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    world.runs["r1"] = Run(tmp_path / "r1", "chief", [("chief", 0)])
    with pytest.raises(HttpError, match=why) as caught:
        world.predict("r1", body)
    assert caught.value.status == 400, caught.value
