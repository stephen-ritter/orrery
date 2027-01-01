"""Repeating a flight record: what the repeat flies, and how it compares with the original."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from control.repeat import RepeatError, compare, plan_repeat, simulator
from sim.scenario_events import parse
from sim.track import LEADING, row_width

ENABLE = "18c840000001016f"
ARM = "18c8400000010866"
SCENARIO = 'title = "one"\n[world]\nduration = 9.0\n'


def _command(count: int, sent_s: float, frame: str = ENABLE, **more: Any) -> dict[str, Any]:  # noqa: ANN401 - row fields
    row = {"count": count, "sent_s": sent_s, "landed_s": sent_s + 1, "outcome": "landed"}
    under = {"mode": "enforce", "delay_scale": 1.0, "delay_fixed_s": -1.0}
    return {**row, "resync": False, **under, "frame": frame, **more}


def _event(
    kind: str,
    t: float,
    source: str = "instructor",
    result: dict[str, Any] | None = None,
    **args: Any,  # noqa: ANN401 - command fields
) -> dict[str, Any]:
    return {"kind": kind, "source": source, "args": args, "result": result or {}, "sim_time_s": t}


def _record(
    root: Path,
    name: str = "one-20260101T000000Z",
    *,
    scenario: str = SCENARIO,
    events: list[dict[str, Any]] | None = None,
    commands: list[dict[str, Any]] | None = None,
    origin_s: float = 0.0,
    steps: int = 100,
) -> Path:
    """A flight record of one spacecraft, ``chief``, at 0.1 s a step."""
    record = root / name
    (record / "track").mkdir(parents=True)
    (record / "link").mkdir()
    (record / f"{name.rsplit('-', 1)[0]}.toml").write_text(scenario, "utf-8")
    width = row_width(1)
    head = {"spacecraft": ["chief"], "row": {"width": width}}
    (record / "track" / "track.json").write_text(json.dumps(head) + "\n", "utf-8")
    rows = np.zeros((steps + 1, width))
    rows[:, 0] = origin_s + np.arange(steps + 1) * 0.1
    rows[:, 13:16] = np.nan
    rows.tofile(record / "track" / "track.f64")
    for path, lines in (
        (record / "events.jsonl", events or []),
        (record / "link" / "chief.commands.jsonl", commands or []),
    ):
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")
    return record


def _events(text: str) -> list[dict[str, Any]]:
    doc = tomllib.loads(text)
    parse(doc.get("events", []))
    return doc.get("events", [])


def test_operator_commands_become_events_at_their_recorded_times(tmp_path: Path) -> None:
    """Faults and ground commands fire in order; time changes and scripted uplinks do not."""
    bias: dict[str, Any] = {
        "vehicle": "chief",
        "component": "imu",
        "fault": "bias",
        "value": [0.1, 0.0, 0.0],
    }
    record = _record(
        tmp_path,
        events=[
            _event("pause", 2.0),
            _event("fault", 3.0, **bias),
            _event("uplink", 4.0, vehicle="chief", packet="FCS_CMD", fc=8),
            _event("schedule", 4.0, plan="p1"),
            _event("burn", 5.0, source="plan", vehicle="chief"),
        ],
        commands=[
            _command(2, 4.0, ARM),
            _command(1, 3.0),
            _command(3, 6.0, "18c8400000010000", resync=True),
        ],
    )
    plan = plan_repeat(record)
    assert plan.stem == "one"
    assert plan.duration_s == pytest.approx(10.0)
    assert _events(plan.text) == [
        {"at": 3.0, "action": {"kind": "frame", "vehicle": "chief", "data": ENABLE}},
        {"at": 3.0, "action": {"kind": "fault", **bias}},
        {"at": 4.0, "action": {"kind": "frame", "vehicle": "chief", "data": ARM}},
        {"at": 6.0, "action": {"kind": "resync", "vehicle": "chief"}},
    ]
    assert tomllib.loads(plan.text)["external_sections"] == ["events"]


def test_a_command_set_for_later_repeats_when_it_fired(tmp_path: Path) -> None:
    """It is sent once, at the time it fired; one refused as it fired is left out."""
    fail: dict[str, Any] = {"vehicle": "chief", "component": "rw1", "fault": "fail"}
    fired = {**_event("fault", 6.0), "args": fail, "queued": "c1"}
    refused = {**_event("fault", 7.0), "args": {**fail, "component": "rw2"}, "queued": "c2"}
    del refused["result"]
    later = _event("later", 2.0, at=6.0, action={"kind": "fault", **fail})
    record = _record(tmp_path, events=[later, fired, {**refused, "refused": "no rw2"}])
    assert _events(plan_repeat(record).text) == [
        {"at": 6.0, "action": {"kind": "fault", **fail}},
    ]


def test_a_scenarios_own_commands_are_sent_once(tmp_path: Path) -> None:
    """Its events keep their places and ids; the operator's same command is kept."""
    scenario = (
        'external_sections = ["events", "objectives"]\n'
        + SCENARIO
        + '\n[[events]]\nid = "hold"\nat = 1.0\naction = { kind = "pause" }\n'
        + '\n[[events]]\nid = "on"\nat = 3.0\n[events.action]\nkind = "uplink"\n'
        + 'vehicle = "chief"\npacket = "FCS_CMD"\nfc = 1\n'
        + '\n[[events]]\nat = 5.0\naction = { kind = "resync" }\n'
        + '\n[[objectives]]\nid = "safe"\nafter_event = "on"\n'
    )
    record = _record(
        tmp_path,
        scenario=scenario,
        events=[
            _event("uplink", 3.0, "scenario", {"sent": 1, "frame": ENABLE}, vehicle="chief"),
            _event("resync", 5.0, "scenario", {"vehicles": ["chief"]}, vehicle="all"),
        ],
        commands=[
            _command(1, 3.0),
            _command(2, 5.0, "18c8400000010000", resync=True),
            _command(3, 7.0),
        ],
    )
    text = plan_repeat(record).text
    events = _events(text)
    assert [e.get("id") for e in events] == ["hold", "on", None, None]
    assert events[0]["action"] == {"kind": "note", "text": "pause left out"}
    assert events[1]["action"]["kind"] == "uplink"
    assert events[2]["action"]["kind"] == "resync"
    assert events[3] == {
        "at": 7.0,
        "action": {"kind": "frame", "vehicle": "chief", "data": ENABLE},
    }
    doc = tomllib.loads(text)
    assert doc["external_sections"] == ["events", "objectives"]
    assert doc["objectives"][0]["after_event"] == "on"


def test_a_command_keeps_its_side_of_a_link_change_on_its_tick(tmp_path: Path) -> None:
    """Commands sent under each link order stay under it, though all share one time."""
    late = 5.000000000000001
    record = _record(
        tmp_path,
        events=[
            _event("link", late, vehicle="chief", mode="outage", note=""),
            _event("delay", late, vehicle="all", fixed_s=7.5),
            _event("link", 8.0, vehicle="chief", mode="enforce", note=""),
        ],
        commands=[
            _command(1, 5.0),
            _command(2, 5.0, ARM, mode="outage", outcome="dropped", landed_s=None),
            _command(3, 5.0, mode="outage", delay_fixed_s=7.5, outcome="dropped"),
            _command(4, 8.0, ARM, delay_fixed_s=7.5),
        ],
    )
    actions = [e["action"] for e in _events(plan_repeat(record).text)]
    order = [a.get("data") or a.get("mode") or a["kind"] for a in actions]
    assert order == [ENABLE, "outage", ARM, "delay", ENABLE, "enforce", ARM]


def test_events_are_timed_from_the_start_of_the_flight(tmp_path: Path) -> None:
    """A run whose clock starts later still has its events at seconds since the start."""
    record = _record(tmp_path, origin_s=500.0, commands=[_command(1, 503.0)])
    plan = plan_repeat(record)
    assert _events(plan.text)[0]["at"] == 3.0
    assert plan.duration_s == pytest.approx(10.0)


def test_a_flight_nobody_commanded_repeats_its_own_text(tmp_path: Path) -> None:
    """Without operator commands the scenario flies as recorded."""
    assert plan_repeat(_record(tmp_path)).text == SCENARIO


def test_the_equipment_options_carry_over(tmp_path: Path) -> None:
    """A repeat flies with the options in the record's report."""
    record = _record(tmp_path)
    options = {"options": {"equipment": {"equipment_hide": ["rw1"]}}}
    (record / "report.json").write_text(json.dumps(options), "utf-8")
    assert plan_repeat(record).equipment == {"equipment_hide": ["rw1"]}


def test_a_plan_names_what_it_cannot_repeat(tmp_path: Path) -> None:
    """Uploads and flight computer resets are named."""
    reset: dict[str, Any] = {"vehicle": "chief", "component": "fsw", "fault": "processor_reset"}
    record = _record(tmp_path, events=[_event("fault", 3.0, **reset)])
    (record / "link" / "chief.log").write_text(
        "CFDP file delivered to the spacecraft: transaction 1:2 (sim 3.0 s)\n", "utf-8"
    )
    notes = " ".join(plan_repeat(record).notes)
    assert "1 flight computer reset" in notes, f"expected the reset named, got {notes!r}"
    assert "uploaded to chief" in notes, f"expected the upload named, got {notes!r}"


def test_a_record_that_cannot_repeat_is_refused(tmp_path: Path) -> None:
    """A record without a track, or from before commands were kept, does not fly."""
    unflown = _record(tmp_path, "a-20260101T000000Z", steps=0)
    with pytest.raises(RepeatError, match="never flew"):
        plan_repeat(unflown)
    old = _record(tmp_path, "b-20260101T000000Z")
    (old / "link" / "chief.commands.jsonl").unlink()
    with pytest.raises(RepeatError, match="before ground commands"):
        plan_repeat(old)
    unnamed = _record(
        tmp_path,
        "c-20260101T000000Z",
        events=[_event("uplink", 3.0, "scenario", {"sent": 1}, vehicle="chief")],
    )
    with pytest.raises(RepeatError, match="which commands its scenario sent"):
        plan_repeat(unnamed)


def test_an_identical_repeat_matches(tmp_path: Path) -> None:
    """The same truth and landings match, whatever counts the station gave the commands."""
    first = _record(tmp_path, "a-20260101T000000Z", commands=[_command(1, 3.0)])
    second = _record(tmp_path, "a-20260101T000100Z", commands=[_command(5, 3.0)])
    result = compare(first, second)
    assert result["matches"] is True, f"expected a match, got {result}"
    assert result["steps"] == 101
    assert "101 steps bit for bit, 1 ground commands" in result["summary"]


def test_a_different_repeat_says_where_and_by_how_much(tmp_path: Path) -> None:
    """One changed position, one late landing and a short flight are each named."""
    first = _record(tmp_path, "a-20260101T000000Z", commands=[_command(1, 3.0)])
    second = _record(tmp_path, "a-20260101T000100Z", commands=[_command(1, 4.0)], steps=90)
    rows = np.fromfile(second / "track" / "track.f64").reshape(-1, row_width(1))
    rows[50:, LEADING] += 2.5
    rows.tofile(second / "track" / "track.f64")
    flown = {"simulator": {"bsk": "0.0.1", "bskforge": simulator()["bskforge"]}}
    (first / "report.json").write_text(json.dumps(flown), "utf-8")
    result = compare(first, second)
    assert result["matches"] is False
    assert f"the simulator changed: bsk 0.0.1 -> {simulator()['bsk']}" in result["summary"]
    assert result["first_difference_s"] == pytest.approx(5.0)
    assert result["largest_distance_m"] == {"chief": 2.5}
    assert result["commands"]["differs"] == ["chief"]
    assert "91 of 101 steps" in result["summary"]


def test_a_missing_original_is_reported_not_raised(tmp_path: Path) -> None:
    """The repeat keeps its record when its original is gone."""
    result = compare(tmp_path / "gone-20260101T000000Z", _record(tmp_path))
    assert result["matches"] is None
    assert "not compared" in result["summary"]
