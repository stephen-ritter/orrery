"""The relative navigation sensor in orrery: what the ground knows by it, faults and grades."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

import sim.forge_scenario as fz
from sim import module_telemetry as mt
from sim.corrections import relative_errors
from sim.faults import catalogue, check_fault
from sim.gates import board
from sim.grading import Evidence, grade
from sim.ground_model import GroundModel, sensing
from sim.objectives import check, parse
from sim.predict import Snapshot, capture
from sim.scenario_events import EventCondition, load_document
from sim.spread import possible

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
DRILL = SCENARIOS / "drill_approach_sensor.toml"


@pytest.fixture(scope="module")
def world() -> Iterator[fz.ForgeFleet]:
    """The approach on GNSS and a lidar, 60 s in."""
    fleet = fz.ForgeFleet(DRILL, lockstep=False)
    fleet.run_to(60.0)
    yield fleet
    fleet.close()


def _apart(snapshot: Snapshot) -> np.ndarray:
    places = {v.name: np.asarray(v.r_N) for v in snapshot.vehicles}
    return places["chaser"] - places["station"]


def test_the_ground_places_the_chaser_beside_the_station_by_its_lidar(world: fz.ForgeFleet) -> None:
    """The pair is known to about a metre while each receiver's own fix is off by tens."""
    snapshot = capture(world)
    model = GroundModel()
    known, sources = snapshot.estimated(model)
    assert sources["chaser"]["orbit"] == "relative nav from station", sources
    assert sources["station"]["orbit"] == "gnss", sources
    off = float(np.linalg.norm(_apart(known) - _apart(snapshot)))
    assert off < 3.0, f"the lidar places the pair {off:.1f} m off"
    chaser = next(v for v in snapshot.vehicles if v.name == "chaser")
    station = next(v for v in snapshot.vehicles if v.name == "station")
    assert chaser.fix_r_N is not None and station.fix_r_N is not None
    fixes = np.subtract(chaser.fix_r_N, station.fix_r_N) - _apart(snapshot)
    assert np.linalg.norm(fixes) > 3.0 * off, "the receivers alone do as well"
    assert Snapshot.from_dict(json.loads(json.dumps(snapshot.to_dict()))) == snapshot


def test_an_error_beside_the_station_is_the_lidars_alone(world: fz.ForgeFleet) -> None:
    """The station's own error moves both, so only the lidar's counts between them."""
    snapshot = capture(world)
    base = sensing(world.config.spacecraft)
    sensors = snapshot.sensors(base)
    model = GroundModel()
    position, velocity = relative_errors(model, sensors, "chaser", "station")
    fix = next(v.fix_relative for v in snapshot.vehicles if v.name == "chaser")
    assert fix is not None
    assert (position, velocity) == (fix["position_m"], fix["velocity_mps"])
    assert relative_errors(model, base, "chaser", "station")[0] > 5.0 * position
    known, sources = snapshot.estimated(model)
    copies = [possible(known, sources, model, sensors, 0, k).snapshot for k in range(40)]
    spread = np.std([_apart(c) for c in copies], axis=0)
    assert spread.max() < 2.0 * position, f"copies scatter {spread} m, {position} m stated"
    moved = np.std([c.vehicles[1].r_N for c in copies], axis=0)
    assert moved.max() > 5.0 * position, "the station's own error is not drawn"


def test_a_lidar_and_a_joint_take_their_faults(tmp_path: Path) -> None:
    """The faults reach the sensor and the switch, and clearing them takes them off."""
    text = (SCENARIOS / "docking.toml").read_text(encoding="utf-8")
    path = tmp_path / "docking.toml"
    path.write_text(text.replace("no_display = true\n", ""), encoding="utf-8")
    fleet = fz.ForgeFleet(path, lockstep=False)
    try:
        chaser = fleet.bodies[1]
        lidar = fleet.ctx.modules_by_tag["chaser_lidar"]
        switch = fleet.ctx.modules_by_tag["dock_switch"]
        chaser.inject_fault("lidar", "dropout")
        chaser.inject_fault("lidar", "bias", [0.0, 0.5, 0.0])
        chaser.inject_fault("dock", "jam")
        chaser.inject_fault("thr3", "stuck_off")
        assert lidar.lost and lidar.bias_B.tolist() == [0.0, 0.5, 0.0] and switch.jammed
        assert chaser.bundle.fsw["thruster_firing"].stuck_off == {2}
        chaser.clear_fault("lidar", "dropout")
        assert not lidar.lost and lidar.bias_B.any()
        for part in ("lidar", "dock", "thr3"):
            chaser.clear_fault(part)
        assert not (lidar.bias_B.any() or switch.jammed)
        assert chaser.bundle.fsw["thruster_firing"].stuck_off == set()
    finally:
        fleet.close()


def test_navigation_takes_faults_once_it_has_errors(tmp_path: Path) -> None:
    """The faults reach the navigation flight software reads, and clearing them takes them off."""
    text = (SCENARIOS / "docking.toml").read_text(encoding="utf-8")
    plain = catalogue(load_document(SCENARIOS / "docking.toml")["spacecraft"])
    assert "navigation" not in plain["chaser"]
    estimator = '[spacecraft.fsw.estimator]\ntype = "simpleNav"\n'
    chaser_from = text.index(estimator, text.index('name = "chaser"'))
    head, tail = text[:chaser_from], text[chaser_from + len(estimator) :]
    errors = "\n[spacecraft.fsw.estimator.errors]\n"
    path = tmp_path / "docking.toml"
    path.write_text(
        (head + estimator + errors + tail).replace("no_display = true\n", ""), encoding="utf-8"
    )
    drift = {"kind": "fault", "vehicle": "chaser", "component": "navigation", "fault": "drift"}
    found = catalogue(load_document(path)["spacecraft"])
    assert check_fault({**drift, "value": 0.01}, found) == {**drift, "value": 0.01}
    with pytest.raises(ValueError, match="negative"):
        check_fault({**drift, "value": -0.01}, found)
    fleet = fz.ForgeFleet(path, lockstep=False)
    try:
        chaser = fleet.bodies[1]
        nav = fleet.ctx.modules_by_tag["chaser_nav"]
        chaser.inject_fault("navigation", "bias", [0.0, 0.02, 0.0])
        fleet.run_to(5.0)
        known = np.asarray(nav.attOutMsg.read().sigma_BN)
        true = np.asarray(chaser.bundle.sc.scStateOutMsg.read().sigma_BN)
        off = 4.0 * float(np.linalg.norm(known - true))
        assert 0.01 < off < 0.04, f"the attitude read is {off:.4f} rad off"
        chaser.inject_fault("navigation", "noise", 0.005)
        chaser.inject_fault("navigation", "drift", 0.01)
        assert (nav.extra_jitter, nav.extra_drift) == (0.005, 0.01)
        chaser.clear_fault("navigation")
        assert not (nav.extra_offset_B.any() or nav.extra_jitter or nav.extra_drift)
    finally:
        fleet.close()


def test_a_joint_is_a_component_of_the_craft_that_docks() -> None:
    """The child carries the latches; its parent, and a joint without capture, do not."""
    doc = load_document(SCENARIOS / "docking.toml")
    found = catalogue(doc["spacecraft"], constraints=doc["constraints"])
    assert "dock" in found["chaser"] and "dock" not in found["station"]
    jam = {"kind": "fault", "vehicle": "chaser", "component": "dock", "fault": "jam"}
    assert check_fault(jam, found) == jam


def test_the_stand_in_sensor_has_the_built_sensors_messages(world: fz.ForgeFleet) -> None:
    """The layout class writes the message types bskforge's sensor does."""
    built = world.ctx.modules_by_tag["chaser_lidar"]
    stand_in = mt.RelativeNavMessages()
    for name in ("relOutMsg", "statusOutMsg"):
        assert type(getattr(stand_in, name)) is type(getattr(built, name)), name
    doc = load_document(DRILL)
    assert mt.module_entry(doc, "chaser", "lidar") == ("chaser_lidar", mt.RELATIVE_NAV)


def test_a_range_condition_names_the_other_craft() -> None:
    """``of`` goes with range_m only, and names another spacecraft."""
    near: dict[str, Any] = {"vehicle": "chaser", "field": "range_m", "op": "<", "value": 700}
    named = EventCondition.model_validate({**near, "of": "station"})
    assert named.quantity == "range_m:station"
    for bad in (near, {**near, "of": "chaser"}, {**near, "field": "fuel_kg", "of": "station"}):
        with pytest.raises(ValidationError):
            EventCondition.model_validate(bad)


def _evidence() -> Evidence:
    """Ten samples closing from 1000 m; the failure at 3 s, a breach at 6 to 7 s."""
    rows = [{"ranges_m": {"station": 1000.0 - 100.0 * t}} for t in range(10)]
    breach = {"rule": "corridor", "spacecraft": "chaser", "around": "station"}
    return Evidence(
        time_origin_s=100.0,
        times=[float(t) for t in range(10)],
        samples={"chaser": rows},
        events=[
            {"kind": "fault", "source": "scenario", "event": 0, "sim_time_s": 103.0},
            {"kind": "decision", "source": "instructor", "args": {"call": "go"}, "sim_time_s": 104},
            {"kind": "abort", "source": "instructor", "args": {}, "sim_time_s": 108.0},
        ],
        event_index={"lost": 0},
        broken=[{**breach, "from": 106.0, "until": 107.0, "value": 9.0, "limit": 5.0}],
    )


def _status(**objective: object) -> str:
    entry = {"id": "o", "description": "d", "vehicle": "chaser", **objective}
    return grade(parse([entry]), ["chaser", "station"], _evidence())["objectives"][0]["status"]


def test_a_stop_is_graded_by_who_called_it_and_when() -> None:
    """An abort 5 s after the failure counts within 5 s, not within 4, and a go never does."""
    called = {"kind": "called", "after_event": "lost"}
    assert _status(**called, within_s=5.0) == "met"
    assert _status(**called, within_s=4.0) == "missed"
    assert _status(**called, within_s=9.0, calls=["no-go"]) == "missed"
    assert _status(kind="called", after_event="never", within_s=1.0) == "no data"


def test_the_flown_track_is_graded_by_the_approach_rules() -> None:
    """A breach counts in its window, for its rule, and past what is excused."""
    rules = {"kind": "approach_rules"}
    assert _status(**rules) == "missed"
    assert _status(**rules, until_s=5.0) == "met"
    assert _status(**rules, rules=["speed"]) == "met"
    assert _status(**rules, excuse_s=2.0) == "met"


def test_a_range_is_bounded_and_names_a_craft_the_scenario_has() -> None:
    """The distance is read from the samples; ``of`` is checked."""
    ranged = {"kind": "limit", "quantity": "range_m", "of": "station"}
    assert _status(**ranged, at_least=100.0) == "met"
    assert _status(**ranged, at_least=300.0) == "missed"
    wrong = {"id": "o", "description": "d", "vehicle": "chaser", **ranged, "at_least": 1.0}
    problems = check(parse([{**wrong, "of": "moon"}]), ["chaser", "station"], set())
    assert "another spacecraft" in problems[0][1], problems
    with pytest.raises(ValidationError, match="`of` goes with"):
        parse([{**wrong, "of": None}])


def test_the_board_shows_a_lost_lidar(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The line is green with the range while the estimate stands, red once it is lost."""
    from sim import gates
    from sim.track import LEADING, PER_SPACECRAFT

    row = np.zeros(LEADING + 2 * PER_SPACECRAFT)
    row[10:13] = [1.5e11, 0.0, 0.0]
    row[LEADING : LEADING + 6] = [7.0e6, -250.0, 0.0, 0.0, 7546.0, 0.0]
    row[LEADING + PER_SPACECRAFT : LEADING + PER_SPACECRAFT + 6] = [7.0e6, 0, 0, 0, 7546.0, 0]
    monkeypatch.setattr(gates, "newest", lambda _live: (["chaser", "station"], row))
    monkeypatch.setattr(gates, "_contact", lambda _live, _name: {"id": "contact"})
    (tmp_path / "track.json").write_text('{"radius_m": 6.4e6}', encoding="utf-8")
    goal = {"kind": "waypoint", "around": "station", "position_m": [0, -250, 0], "gate": True}
    route = {"spacecraft": "chaser", "goals": [goal], "stages": []}
    for usable, text in ((True, "250 m to station"), (False, "lost")):
        seen = {"target": "station", "range_m": 250.0, "usable": usable}
        sample = {"chaser": {"relative_nav": seen}}
        lines = board(load_document(DRILL), route, 1, [], [], tmp_path, sample, None)
        line = next(x for x in lines if x["id"] == "relative_nav")
        assert (line["ok"], line["value"]) == (usable, text), line
