"""Instructor faults and the scenario ``[[events]]`` timeline: checks, logging and determinism."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import available
from sim.faults import catalogue, check_command
from sim.instructor import SIM_UPSET, TOPIC_SIM_UPSET, Instructor
from sim.run_control import RunControl, send_command
from sim.scenario_events import Timeline, check, parse, split

CHIEF = fz.DEFAULT_SCENARIO.parent / "chief.toml"
LESSON = fz.DEFAULT_SCENARIO.parent / "lesson_wheel_failure.toml"
PYRAMID = fz.DEFAULT_SCENARIO.parent / "lesson_wheel_failure_pyramid.toml"
REPO = Path(__file__).resolve().parents[1]

needs_world = pytest.mark.skipif(
    not CFS.is_dir() or not available(), reason="needs fetched cFS and the built EDS database"
)

_CHIEF_DOC: dict[str, Any] = {
    "spacecraft": [
        {
            "name": "chief",
            "effectors": [
                {"type": "reactionWheels", "wheels": [{}, {}, {}]},
                {"type": "thrusters", "thrusters": [{}, {}]},
            ],
            "sensors": [
                {"type": "imuSensor", "name": "imu"},
                {"type": "starTracker"},
                {"type": "coarseSunSensor", "name": "css1"},
            ],
            "power": {"battery": {}},
        }
    ]
}


def test_the_instructor_imports_first_in_a_fresh_interpreter() -> None:
    """A ground script can import sim.instructor before sim.forge_scenario."""
    done = subprocess.run(
        [sys.executable, "-c", "import sim.instructor"],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert done.returncode == 0, f"importing sim.instructor failed: {done.stderr[-400:]}"


_RW_FAIL = {"kind": "fault", "vehicle": "chief", "component": "rw1", "fault": "fail"}


def test_components_take_scenario_names_and_bskforge_default_names() -> None:
    """Wheels and thrusters are numbered from 1; an unnamed sensor takes bskforge's name."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    assert list(found["chief"]) == [
        "rw1",
        "rw2",
        "rw3",
        "thr1",
        "thr2",
        "imu",
        "st",
        "css1",
        "battery",
        "array",
        "fsw",
    ]


@pytest.mark.parametrize(
    ("command", "names"),
    [
        ({"kind": "fault", "vehicle": "deputy", "component": "rw1", "fault": "fail"}, "chief"),
        ({"kind": "fault", "vehicle": "chief", "component": "rw9", "fault": "fail"}, "rw1, rw2"),
        ({"kind": "fault", "vehicle": "chief", "component": "imu", "fault": "stuck"}, "bias"),
        ({"kind": "fault", "vehicle": "chief", "component": "imu", "fault": "bias"}, "rad/s"),
        ({"kind": "link", "vehicle": "chief", "mode": "open"}, "outage"),
        ({"kind": "warp"}, "fault"),
    ],
)
def test_an_unknown_target_is_refused_naming_the_valid_ones(
    command: dict[str, Any], names: str
) -> None:
    """Every refusal names what the run does have."""
    with pytest.raises(ValueError, match=names):
        check_command(command, catalogue(_CHIEF_DOC["spacecraft"]))


def test_a_fault_command_comes_back_in_canonical_form() -> None:
    """Values become floats; a three-axis bias keeps three; a clear without a fault clears all."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    bias = {"kind": "fault", "vehicle": "chief", "component": "imu", "fault": "bias"}
    assert check_command({**bias, "value": [1, 0, 0]}, found)["value"] == [1.0, 0.0, 0.0]
    clear = check_command({"kind": "clear", "vehicle": "chief", "component": "imu"}, found)
    assert "fault" not in clear


def test_a_resync_names_a_spacecraft_or_all_and_schedules_as_an_event() -> None:
    """A resync takes a known spacecraft or ``all``; a scenario event may carry one."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    assert check_command({"kind": "resync", "vehicle": "chief"}, found) == {
        "kind": "resync",
        "vehicle": "chief",
    }
    assert check_command({"kind": "resync", "vehicle": "all"}, found)["vehicle"] == "all"
    with pytest.raises(ValueError, match="chief"):
        check_command({"kind": "resync", "vehicle": "nobody"}, found)
    (event,) = parse([{"at": 5.0, "action": {"kind": "resync", "vehicle": "chief"}}])
    assert event.command() == {"kind": "resync", "vehicle": "chief"}


def test_a_delay_override_is_fixed_scaled_or_back_to_the_light_time() -> None:
    """A delay command takes one of fixed_s or scale, within bounds; neither restores scale 1."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    base = {"kind": "delay", "vehicle": "chief"}
    assert check_command({**base, "fixed_s": 2}, found) == {**base, "fixed_s": 2.0}
    assert check_command({**base, "scale": 0}, found) == {**base, "scale": 0.0}
    assert check_command(base, found) == {**base, "scale": 1.0}
    for bad in ({"fixed_s": 1.0, "scale": 2.0}, {"scale": -1}, {"fixed_s": True}):
        with pytest.raises(ValueError, match="delay"):
            check_command({**base, **bad}, found)
    (event,) = parse([{"at": 5.0, "action": {"kind": "delay", "vehicle": "chief", "scale": 0.0}}])
    assert event.command() == {"kind": "delay", "vehicle": "chief", "scale": 0.0}


@pytest.mark.parametrize(
    "fault", [None, "processor_reset", "power_on_reset", "app_kill", "memory_upset"]
)
def test_a_flight_software_clear_is_refused_naming_the_reset_command(fault: str | None) -> None:
    """Clearing an fsw fault is refused before the world, naming the processor reset inject."""
    command = {"kind": "clear", "vehicle": "chief", "component": "fsw"}
    if fault is not None:
        command["fault"] = fault
    with pytest.raises(ValueError, match=r"`inject chief fsw processor_reset`") as refused:
        check_command(command, catalogue(_CHIEF_DOC["spacecraft"]))
    assert "ES START_APP" in str(refused.value)


def test_a_memory_upset_names_a_table_byte_and_bit() -> None:
    """A memory upset defaults to bit 0 of byte 0 of FCS.Limits; refuses a bad table, byte, bit."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    base = {"kind": "fault", "vehicle": "chief", "component": "fsw", "fault": "memory_upset"}
    assert check_command(base, found) == {**base, "table": "FCS.Limits", "offset": 0, "bit": 0}
    upset = {**base, "table": "TICK_SCH.Schedule", "offset": 12, "bit": 7}
    assert check_command(upset, found) == upset
    for bad in ({"table": "limits"}, {"offset": -1}, {"bit": 8}, {"bit": True}, {"value": 1.0}):
        with pytest.raises(ValueError, match=r"memory_upset|takes no value"):
            check_command({**base, **bad}, found)
    (event,) = parse([{"at": 5.0, "action": {**base, "table": "FCS.Gains", "bit": 3}}])
    assert check_command(event.command(), found)["bit"] == 3


def test_the_memory_upset_frame_matches_bsk_link() -> None:
    """SIM_UPSET packs a 40-byte table name, a little-endian byte offset and the bit."""
    frame = SIM_UPSET.pack(b"FCS.Limits", 5, 1)
    assert len(frame) == 48
    assert frame[:10] == b"FCS.Limits" and frame[40:45] == bytes([5, 0, 0, 0, 1])
    header = (REPO / "cfs_mission/mission/apps/bsk_link/fsw/src/bsk_link_app.h").read_text()
    assert f'BSK_LINK_SIM_UPSET_TOPIC      "{TOPIC_SIM_UPSET.decode()}"' in header


def test_an_event_needs_exactly_one_trigger_and_a_known_action() -> None:
    """``at`` and ``when`` are exclusive; an unknown action kind is a schema error."""
    note = {"kind": "note", "text": "hi"}
    parse([{"at": 1.0, "action": note}])
    with pytest.raises(ValidationError):
        parse([{"action": note}])
    when = {"vehicle": "chief", "field": "rate_dps", "op": "<", "value": 1.0}
    with pytest.raises(ValidationError):
        parse([{"at": 1.0, "when": when, "action": note}])
    with pytest.raises(ValidationError):
        parse([{"at": 1.0, "action": {"kind": "warp"}}])


def test_events_are_split_from_the_scenario_and_checked_against_its_components() -> None:
    """Bskforge sees the document without ``events``; a misnamed target is reported by index."""
    doc = {**_CHIEF_DOC, "events": [{"at": 5.0, "action": {"kind": "note", "text": "x"}}]}
    rest, raw = split(doc)
    assert "events" not in rest and len(raw) == 1
    events = parse(
        [
            {
                "at": 1.0,
                "action": {
                    "kind": "fault",
                    "vehicle": "chief",
                    "component": "rw1",
                    "fault": "fail",
                },
            },
            {
                "at": 2.0,
                "action": {
                    "kind": "fault",
                    "vehicle": "chief",
                    "component": "rw7",
                    "fault": "fail",
                },
            },
        ]
    )
    problems = check(events, catalogue(_CHIEF_DOC["spacecraft"]))
    assert [i for i, _ in problems] == [1], problems


def test_the_timeline_fires_each_event_once_in_file_order() -> None:
    """Timed events fire at the first boundary at or past their time; conditions when they hold."""
    events = parse(
        [
            {"at": 10.0, "action": {"kind": "note", "text": "b"}},
            {"at": 5.0, "action": {"kind": "note", "text": "a"}},
            {
                "when": {"vehicle": "chief", "field": "rate_dps", "op": "<", "value": 1.0},
                "action": {"kind": "note", "text": "slow"},
            },
        ]
    )
    timeline = Timeline(events)
    rate = {"value": 3.0}

    def measure(vehicle: str, field: str) -> float:
        return rate["value"]

    assert timeline.due(4.0, measure) == []
    assert [i for i, _ in timeline.due(5.0, measure)] == [1]
    rate["value"] = 0.5
    assert [i for i, _ in timeline.due(12.0, measure)] == [0, 2]
    assert timeline.due(20.0, measure) == []
    assert timeline.pending() == []


@pytest.mark.parametrize("lesson", [LESSON, PYRAMID])
def test_the_lesson_scenario_checks_clean(lesson: Path) -> None:
    """The lesson's events name only what its spacecraft has, and bskforge accepts the rest."""
    from sim.parts import max_wheels
    from sim.scenario_events import load_config

    config, events = load_config(lesson)
    wheels = [
        w for e in config.spacecraft[0].effectors if e.type == "reactionWheels" for w in e.wheels
    ]
    assert 3 <= len(wheels) <= max_wheels(), f"{lesson.name} has {len(wheels)} wheels"
    assert check(events, catalogue(list(config.spacecraft))) == []
    kinds = {e.action.kind for e in events}
    assert {"uplink", "fault", "clear", "link", "note"} <= kinds


def _scenario_with(tmp_path: Path, events: str) -> Path:
    path = tmp_path / "chief_events.toml"
    path.write_text(CHIEF.read_text(encoding="utf-8") + events, encoding="utf-8")
    return path


def _fly(path: Path, until: float, endpoint: str | None = None) -> tuple[str, Path, Any]:
    """Fly a standalone world with its timeline; return its digest, events file and world."""
    world = fz.ForgeScenario(path)
    events = path.parent / f"{path.stem}-{until}-{endpoint is not None}.jsonl"
    control = RunControl(endpoint, events)
    instructor = Instructor(world.track_bodies(), world.driver, world.events)
    world.driver.attach_control(control)
    instructor.attach(control)
    try:
        world.run_to(until)
    finally:
        control.close()
        instructor.close()
    return fz.trajectory_sha256(world.rate_history), events, world


_WHEEL_FAIL = """
[[events]]
at = 10.0
action = { kind = "fault", vehicle = "chief", component = "rw1", fault = "fail" }
"""


@needs_world
def test_a_scheduled_wheel_failure_is_logged_at_its_tick_and_the_wheel_spins_down(
    tmp_path: Path,
) -> None:
    """The fault applies at t=10 s, is logged as a scenario event, and the wheel spins down."""
    digest, events, world = _fly(_scenario_with(tmp_path, _WHEEL_FAIL), 30.0)
    record = json.loads(events.read_text().splitlines()[0])
    assert (record["kind"], record["source"], record["event"]) == ("fault", "scenario", 0)
    assert record["sim_time_s"] == pytest.approx(10.0), record
    at_fault = record["result"]["wheel_speed_rads"]
    speeds = world.wheel_speeds
    assert speeds is not None
    now = float(speeds[0])
    assert abs(now) < abs(at_fault), f"rw1 went from {at_fault} to {now} rad/s while failed"
    plain, _, _ = _fly(_scenario_with(tmp_path, ""), 30.0)
    assert digest != plain, "a failed wheel did not change the trajectory"


@needs_world
def test_an_instructor_fault_at_a_tick_equals_the_same_fault_scheduled_there(
    tmp_path: Path,
) -> None:
    """A fault sent while paused at t=10 s matches one scheduled there; reflights match too."""
    scheduled = _scenario_with(tmp_path, _WHEEL_FAIL)
    first, _, _ = _fly(scheduled, 30.0)
    second, _, _ = _fly(scheduled, 30.0)
    assert first == second, "the same scenario and events gave two digests"

    paused = tmp_path / "paused.toml"
    paused.write_text(
        CHIEF.read_text(encoding="utf-8")
        + '\n[[events]]\nat = 10.0\naction = { kind = "pause" }\n',
        encoding="utf-8",
    )
    endpoint = f"ipc://{tmp_path}/control.ipc"
    result: dict[str, Any] = {}
    flight = threading.Thread(
        target=lambda: result.update(
            zip(("digest", "events", "world"), _fly(paused, 30.0, endpoint), strict=True)
        ),
        daemon=True,
    )
    flight.start()
    log = tmp_path / f"{paused.stem}-30.0-True.jsonl"
    deadline = time.monotonic() + 120
    while not (log.is_file() and '"pause"' in log.read_text()):
        assert time.monotonic() < deadline, "the scheduled pause never applied"
        time.sleep(0.05)
    reply = send_command(endpoint, _RW_FAIL, 30.0)
    assert reply.get("ok"), reply
    assert reply["sim_time_s"] == pytest.approx(10.0), f"the fault applied at {reply}"
    send_command(endpoint, {"kind": "resume"}, 30.0)
    flight.join(120)
    assert result["digest"] == first, "an instructor fault and a scheduled one diverged"
    sources = [json.loads(line)["source"] for line in result["events"].read_text().splitlines()]
    assert sources == ["scenario", "instructor", "instructor"], sources


_POWER = """
[spacecraft.power]
[spacecraft.power.battery]
capacity_ws = 1800000.0
initial_fraction = 0.6

[spacecraft.power.loads]
housekeeping_w = 60.0
"""

_BATTERY_DEGRADE = """
[[events]]
at = 5.0
[events.action]
kind = "fault"
vehicle = "chief"
component = "battery"
fault = "degrade"
value = 0.3

[[events]]
at = 10.0
action = { kind = "clear", vehicle = "chief", component = "battery" }
"""


@needs_world
def test_a_degraded_battery_loses_the_charge_above_its_fraction_until_cleared(
    tmp_path: Path,
) -> None:
    """A degrade of 0.3 drops the charge to at most 30 % of 1.8 MJ; a clear lifts the cap."""
    path = _scenario_with(tmp_path, _POWER + _BATTERY_DEGRADE)
    _, _, healthy = _fly(path, 4.0)
    _, _, degraded = _fly(path, 8.0)
    _, _, cleared = _fly(path, 12.0)
    before = healthy.track_bodies()[0].battery_charge()
    during = degraded.track_bodies()[0].battery_charge()
    assert before is not None and during is not None
    assert before[0] > 0.55 * 1.8e6, f"charge {before[0]} J before the fault"
    assert during[0] <= 0.3 * during[1], f"charge {during[0]} J above 30 % of {during[1]} J"
    assert not cleared.track_bodies()[0].active_faults, "the battery fault outlived its clear"


_THRUSTER_FAULTS = """
[[events]]
at = 2.0
action = { kind = "fault", vehicle = "burn", component = "thr1", fault = "stuck_on" }

[[events]]
at = 4.0
action = { kind = "clear", vehicle = "burn", component = "thr1" }

[[events]]
at = 6.0
action = { kind = "fault", vehicle = "burn", component = "thr2", fault = "stuck_on" }

[[events]]
at = 6.0
action = { kind = "fault", vehicle = "burn", component = "thr2", fault = "stuck_off" }
"""


@needs_world
def test_a_stuck_on_thruster_burns_fuel_and_stuck_off_overrides_it(tmp_path: Path) -> None:
    """A thruster stuck on for 2 s drains the tank; thr2 stuck on and off together burns nothing."""
    fuel = fz.DEFAULT_SCENARIO.parent / "fuel.toml"
    path = tmp_path / "fuel_faults.toml"
    path.write_text(fuel.read_text(encoding="utf-8") + _THRUSTER_FAULTS, encoding="utf-8")
    _, _, before = _fly(path, 1.5)
    _, _, after_burn = _fly(path, 5.5)
    _, _, after_override = _fly(path, 12.0)
    full, burned, held = (
        w.track_bodies()[0].fuel_remaining_kg() for w in (before, after_burn, after_override)
    )
    assert full is not None and burned is not None and held is not None
    assert burned < full - 1e-3, f"thr1 stuck on for 2 s left {burned} kg of {full} kg"
    assert held == pytest.approx(burned, abs=1e-9), f"stuck_off let thr2 burn: {burned} -> {held}"


def test_a_failed_wheels_drag_scales_with_its_torque_limit() -> None:
    """A failed wheel's default drag is a fraction of its torque limit."""
    from sim.faults import FAIL_FRICTION_NM, FAIL_FRICTION_RATIO
    from sim.forge_scenario.faults import wheel_drag

    assert wheel_drag(2.0, FAIL_FRICTION_RATIO) == pytest.approx(0.02)
    assert wheel_drag(0.004, FAIL_FRICTION_RATIO) == pytest.approx(4.0e-5)
    assert wheel_drag(-1.0, FAIL_FRICTION_RATIO) == FAIL_FRICTION_NM


@pytest.mark.parametrize(
    ("data", "why"),
    [("zz", "in hex"), ("08c840000001016f", "command packet"), ("18c840000005016f", "declares 12")],
)
def test_a_malformed_frame_is_refused(data: str, why: str) -> None:
    """A frame is one whole CCSDS command packet."""
    command = {"kind": "frame", "vehicle": "chief", "data": data}
    with pytest.raises(ValueError, match=why):
        check_command(command, catalogue(_CHIEF_DOC["spacecraft"]))


def test_a_whole_frame_is_accepted() -> None:
    """A recorded command packet passes as it is."""
    command = {"kind": "frame", "vehicle": "chief", "data": "18c840000001016f"}
    assert check_command(command, catalogue(_CHIEF_DOC["spacecraft"])) == command
