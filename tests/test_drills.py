"""The failure drills: what the failure does alone, and that the crew's response passes."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

import sim.forge_scenario as fz
from sim.eds_link import ModuleCommand
from sim.grading import grade_flight
from sim.instructor import Instructor
from sim.objectives import load
from sim.run_control import EVENTS_FILE, RunControl
from sim.samples import SAMPLES_FILE, SampleRecorder
from sim.scenario_events import load_config

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
DRILLS = sorted(p.stem for p in SCENARIOS.glob("drill_*.toml"))
DISARM, ARM = 0.0, 1.0


def _fly(tmp_path: Path, stem: str, crew: Mapping[float, float]) -> dict[str, dict[str, Any]]:
    """Fly a docking drill, sending dock_command values at the times in ``crew``; its grade."""
    text = (SCENARIOS / f"{stem}.toml").read_text(encoding="utf-8")
    path = tmp_path / f"{stem}.toml"
    path.write_text(text.replace("no_display = true\n", ""), encoding="utf-8")
    world = fz.ForgeFleet(path, lockstep=False)
    chaser = world.bodies[1]
    control = RunControl(None, tmp_path / EVENTS_FILE)
    world.driver.attach_control(control)
    Instructor(world.track_bodies(), world.driver, world.events).attach(control)
    samples = SampleRecorder(
        tmp_path / SAMPLES_FILE, world.track_bodies(), lambda: [None, None], world.clock_offset_s
    )
    world.driver.tick_listeners.append(lambda t, *_: samples.tick(t))
    try:
        for at, value in sorted(crew.items()):
            world.run_to(at)
            chaser.apply_module_command(ModuleCommand(at, world.frame, 1, (value,)))
        world.run_to(float(world.config.simulation.duration))
    finally:
        world.close()
    grade = grade_flight(tmp_path)
    assert not grade.get("error"), grade
    return {o["id"]: o for o in grade["objectives"]}


@pytest.mark.parametrize("stem", DRILLS)
def test_every_drill_loads_with_events_the_run_can_apply(stem: str) -> None:
    """Each drill's events and objectives name what it has, and it has some of both."""
    path = SCENARIOS / f"{stem}.toml"
    _config, events = load_config(path)
    objectives, _events, _names = load(path)
    assert events and any(o.required for o in objectives), stem


@pytest.mark.parametrize(
    ("stem", "crew"),
    [
        ("drill_docking_sensor", {560.0: DISARM, 1040.0: ARM}),
        ("drill_docking_latches", {680.0: DISARM, 1120.0: ARM}),
    ],
)
def test_a_docking_drill_is_failed_alone_and_passed_by_its_crew(
    tmp_path: Path, stem: str, crew: dict[float, float]
) -> None:
    """Left to itself the chaser comes in on what failed; disarming and arming passes."""
    (tmp_path / "alone").mkdir()
    (tmp_path / "crewed").mkdir()
    alone = _fly(tmp_path / "alone", stem, {})
    assert alone["waits"]["status"] == "missed", json.dumps(alone["waits"])
    crewed = _fly(tmp_path / "crewed", stem, crew)
    missed = {k: o["evidence"] for k, o in crewed.items() if o["status"] != "met"}
    assert not missed, missed
