"""The ``[ground_model]`` section: what it accepts and the numbers it draws."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from control.plan import PlanError, plan_scenario
from services.agent import HttpError, Process
from services.world import Run, Settings, World
from sim import forge_scenario as fz
from sim.ground_model import MAX_SIGMAS, GroundModel, GroundModelError, belief, section
from sim.predict import (
    PLAN_FILE,
    STATE_FILE,
    SUMMARY_FILE,
    Snapshot,
    VehicleState,
    capture,
    predict,
)

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
CRAFT = [{"name": "station"}, {"name": "chaser"}]
KNOWN = {"position_m": 1.0, "velocity_mps": 0.01}


@pytest.mark.parametrize(
    ("table", "why"),
    [
        ({"drag": 0.1}, "drag"),
        ({"thrust": -0.1}, "thrust"),
        ({"state": {"tug": KNOWN}}, "names no spacecraft"),
        ({"state": {"chaser": {**KNOWN, "relative_to": "chaser"}}}, "another spacecraft"),
        ({"state": {"chaser": {**KNOWN, "relative_to": "tug"}}}, "another spacecraft"),
        (
            {
                "state": {
                    "chaser": {**KNOWN, "relative_to": "station"},
                    "station": {**KNOWN, "relative_to": "chaser"},
                }
            },
            "own state is relative",
        ),
    ],
)
def test_a_section_that_cannot_be_used_is_refused(table: dict, why: str) -> None:
    """An unknown field or spacecraft, a negative error or a chain of relative states."""
    with pytest.raises(GroundModelError, match=why):
        section({"spacecraft": CRAFT, "ground_model": table})


def test_a_scenario_without_the_section_has_no_errors() -> None:
    """The ground's mass, thrust and Isp are the design values."""
    drawn = belief(section({"spacecraft": CRAFT}), "chaser")
    assert (drawn.mass, drawn.thrust, drawn.isp) == (1.0, 1.0, 1.0), drawn


def test_the_grounds_numbers_repeat_with_the_seed_and_differ_by_spacecraft() -> None:
    """One seed gives a spacecraft one belief, within the cut of its stated error."""
    model = GroundModel(seed=3, thrust=0.03)
    chaser = belief(model, "chaser")
    assert belief(model, "chaser") == chaser
    assert belief(model, "station") != chaser
    assert belief(GroundModel(seed=4, thrust=0.03), "chaser") != chaser
    drawn = [belief(GroundModel(seed=s, thrust=0.1), "chaser").thrust for s in range(400)]
    assert max(abs(d - 1.0) for d in drawn) <= 0.1 * MAX_SIGMAS + 1e-12, "a draw passes the cut"


def test_control_refuses_a_scenario_with_a_bad_ground_model(tmp_path: Path) -> None:
    """The flight is refused before anything starts, naming the field."""
    path = tmp_path / "burn.toml"
    path.write_text((SCENARIOS / "burn.toml").read_text() + "\n[ground_model]\nthrust = 2.0\n")
    with pytest.raises(PlanError, match="thrust"):
        plan_scenario(path)


@pytest.mark.parametrize(("fix", "start"), [([7e6, 0.0, 0.0], "estimate"), (None, "truth")])
def test_a_prediction_starts_from_the_estimate_where_there_is_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fix: list[float] | None, start: str
) -> None:
    """With no start asked for, a scenario that gives the ground no orbit starts from the truth."""
    monkeypatch.setattr(Process, "start", lambda self: None)
    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    run = world.runs["r1"] = Run(tmp_path / "r1", "burn", [("burn", 0)])
    run.root.mkdir(parents=True, exist_ok=True)
    run.scenario.write_text((SCENARIOS / "burn.toml").read_text())
    craft = VehicleState("burn", [7e6, 0.0, 0.0], [0.0, 7546.0, 0.0], [0.0] * 3, [0.0] * 3)
    if fix is not None:
        craft = replace(craft, fix_r_N=fix, fix_v_N=craft.v_N)
    state = Snapshot(1, 1.0, 1.0, None, [craft]).to_dict()

    def control(_run_id: str, command: dict) -> dict:
        out = run.predictions / command["id"]
        out.mkdir(parents=True)
        (out / STATE_FILE).write_text(json.dumps(state))
        return {"ok": True}

    monkeypatch.setattr(world, "control", control)
    world.predict("r1", {"id": "p1", "horizon_s": 60})
    plan = json.loads((run.predictions / "p1" / PLAN_FILE).read_text())
    assert plan["start"] == start, plan
    if fix is None:
        with pytest.raises(HttpError, match="no GNSS receiver"):
            world.predict("r1", {"id": "p2", "horizon_s": 60, "start": "estimate"})


def test_a_docked_pair_is_predicted_docked(tmp_path: Path) -> None:
    """The ground knows the joint holds, so the chaser's relative error does not part the ports."""
    scenario = tmp_path / "docking.toml"
    text = (SCENARIOS / "docking.toml").read_text()
    scenario.write_text(text.replace("no_display = true\n", ""))
    live = fz.ForgeFleet(scenario, lockstep=False)
    live.run_to(20.0)
    assert capture(live).closed == [], "the ports hold before the chaser arrives"
    live.run_to(700.0)
    snapshot = capture(live)
    assert snapshot.closed == ["dock"], snapshot.closed
    summary = predict(scenario, snapshot, 30.0, tmp_path / "p1", start="estimate")
    assert json.loads((tmp_path / "p1" / SUMMARY_FILE).read_text())["ground"] == summary["ground"]
    apart = summary["closest"][0]["range_m"]
    assert apart == pytest.approx(2.0, abs=0.02), f"docked hulls are {apart} m apart"


def test_a_docking_under_way_is_predicted_from_where_it_is(tmp_path: Path) -> None:
    """A copy taken on the final approach goes on to the port, not back to the standoff."""
    scenario = tmp_path / "docking.toml"
    text = (SCENARIOS / "docking.toml").read_text()
    scenario.write_text(text.replace("no_display = true\n", ""))
    live = fz.ForgeFleet(scenario, lockstep=False)
    live.run_to(500.0)
    summary = predict(scenario, capture(live), 200.0, tmp_path / "p1", start="truth")
    apart = summary["closest"][0]["range_m"]
    assert apart == pytest.approx(2.0, abs=0.02), f"the copy comes within {apart} m"
