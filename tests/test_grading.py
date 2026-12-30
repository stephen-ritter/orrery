"""Scenario objectives and the grade a flight record gets against them."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from sim.grading import format_grade, grade_flight
from sim.link_emulator import cfdp_finished
from sim.objectives import check, parse
from sim.samples import SampleRecorder, read_samples
from sim.scenario_events import load_config, split

REPO = Path(__file__).resolve().parents[1]
LESSON = REPO / "sim" / "scenarios" / "lesson_wheel_failure.toml"

SCENARIO = """
[[spacecraft]]
name = "chief"

[[events]]
id = "kick"
at = 10.0
action = { kind = "note", text = "kick" }

[[events]]
id = "never"
at = 500.0
action = { kind = "note", text = "never fires" }
"""


def _objective(**fields: Any) -> str:  # noqa: ANN401 - TOML values
    def value(v: object) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return json.dumps(v)
        return repr(v)

    body = "\n".join(f"{k} = {value(v)}" for k, v in fields.items())
    return f"\n[[objectives]]\n{body}\n"


def _record(
    tmp_path: Path,
    objectives: str,
    rates_dps: list[float],
    *,
    modes: list[int | None] | None = None,
    battery: list[float | None] | None = None,
    fuel: list[float | None] | None = None,
    onboard: list[str] | None = None,
    link: list[str] | None = None,
    pointing: list[tuple[str, float]] | None = None,
    payload: list[dict[str, Any] | None] | None = None,
) -> Path:
    """Write a flight record with one sample per second, the kick event firing at t=10 s."""
    out = tmp_path / "flight"
    out.mkdir()
    (out / "drill.toml").write_text(SCENARIO + objectives, encoding="utf-8")
    header = {"format": "orrery-samples", "version": 1, "time_origin_s": 0.0}
    lines = [json.dumps({**header, "spacecraft": ["chief"]})]
    for i, rate in enumerate(rates_dps):
        omega = [math.radians(rate), 0.0, 0.0]
        sample = {
            "omega": omega,
            "sigma": [math.tan(math.radians(rate) / 4), 0.0, 0.0],
            "battery": None if battery is None else battery[i],
            "fuel_kg": None if fuel is None else fuel[i],
            "wheel_rads": 10.0,
            "fcs_mode": None if modes is None else modes[i],
            "pointing_mode": None if pointing is None else pointing[i][0],
            "pointing_error_deg": None if pointing is None else pointing[i][1],
            "payload": None if payload is None else payload[i],
        }
        lines.append(json.dumps({"t": float(i), "chief": sample}))
    (out / "samples.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    kick = {"kind": "note", "source": "scenario", "args": {}, "result": {}, "tick": 11}
    (out / "events.jsonl").write_text(
        json.dumps({**kick, "sim_time_s": 10.0, "event": 0}) + "\n", encoding="utf-8"
    )
    for folder, text in (("onboard", onboard), ("link", link)):
        if text is not None:
            (out / folder).mkdir()
            (out / folder / "chief.log").write_text("\n".join(text) + "\n", encoding="utf-8")
    return out


def _only(grade: dict[str, Any]) -> dict[str, Any]:
    assert grade.get("error") is None, grade
    assert len(grade["objectives"]) == 1, grade
    return grade["objectives"][0]


# ---- schema ----------------------------------------------------------------------------------


def test_the_bskforge_document_never_sees_objectives() -> None:
    """The document bskforge validates has neither orrery section."""
    rest, events = split({"simulation": {}, "events": [{"at": 1}], "objectives": [{"id": "x"}]})
    assert rest == {"simulation": {}} and events == [{"at": 1}]


def test_the_lesson_scenario_loads_with_its_objectives() -> None:
    """lesson_wheel_failure validates through bskforge and its objectives check clean."""
    from sim.objectives import load

    config, events = load_config(LESSON)
    objectives, _events, vehicles = load(LESSON)
    assert [sc.name for sc in config.spacecraft] == vehicles == ["chief"]
    assert {"fcs-enable", "wheel-fail", "wheel-back"} <= {e.id for e in events}
    assert len(objectives) >= 5


def test_a_limit_names_exactly_one_bound() -> None:
    """A limit with both bounds, or neither, is refused."""
    base = {"id": "x", "description": "d", "kind": "limit", "quantity": "rate_dps"}
    with pytest.raises(ValidationError):
        parse([{**base, "at_most": 1.0, "at_least": 0.5}])
    with pytest.raises(ValidationError):
        parse([base])
    assert parse([{**base, "at_most": 1.0}])[0].kind == "limit"


def test_an_unknown_kind_or_quantity_is_refused() -> None:
    """The objective vocabulary is closed."""
    with pytest.raises(ValidationError):
        parse([{"id": "x", "description": "d", "kind": "vibes"}])
    with pytest.raises(ValidationError):
        parse([{"id": "x", "description": "d", "kind": "limit", "quantity": "mood", "at_most": 1}])


def test_check_names_a_missing_vehicle_event_or_duplicate_id() -> None:
    """Objectives naming what the scenario lacks are reported by index."""
    objectives = parse(
        [
            {"id": "a", "description": "d", "kind": "safe_mode", "at_most": 0, "vehicle": "ghost"},
            {"id": "a", "description": "d", "kind": "safe_mode", "at_most": 0},
            {
                "id": "b",
                "description": "d",
                "kind": "recover",
                "quantity": "rate_dps",
                "below": 1.0,
                "within_s": 5.0,
                "after_event": "nope",
            },
        ]
    )
    problems = check(objectives, ["chief", "deputy"], {"kick"})
    text = " ".join(m for _, m in problems)
    assert "ghost" in text and "used twice" in text and "nope" in text
    assert "name a `vehicle`" in text
    assert check(objectives[2:], ["chief"], {"nope"}) == []


# ---- grading ---------------------------------------------------------------------------------


def test_a_limit_is_missed_at_its_first_violation(tmp_path: Path) -> None:
    """A rate over the bound inside the window misses at that sample, measuring the peak."""
    rates = [0.1] * 12 + [0.6, 0.2] + [0.1] * 6
    out = _record(
        tmp_path,
        _objective(id="cap", description="d", kind="limit", quantity="rate_dps", at_most=0.5),
        rates,
    )
    result = _only(grade_flight(out))
    assert result["status"] == "missed" and result["decided_s"] == 12.0
    assert result["measured"] == pytest.approx(0.6)


def test_a_limit_window_opens_at_its_event(tmp_path: Path) -> None:
    """A violation before the window's event does not count."""
    rates = [0.9] * 10 + [0.1] * 10
    out = _record(
        tmp_path,
        _objective(
            id="cap",
            description="d",
            kind="limit",
            quantity="rate_dps",
            at_most=0.5,
            after_event="kick",
        ),
        rates,
    )
    result = _only(grade_flight(out))
    assert result["status"] == "met" and result["decided_s"] == 19.0


def test_a_continuous_hold_needs_one_unbroken_stretch(tmp_path: Path) -> None:
    """Two 4 s stretches meet a cumulative 8 s hold but not a continuous one."""
    rates = [0.0] * 4 + [1.0] + [0.0] * 4 + [1.0] * 3
    hold = {"id": "h", "description": "d", "kind": "hold", "quantity": "rate_dps"}
    out = _record(tmp_path, _objective(**hold, below=0.5, for_s=8.0), rates)
    continuous = _only(grade_flight(out))
    assert continuous["status"] == "missed" and continuous["measured"] == 4.0
    cumulative = _objective(**hold, below=0.5, for_s=8.0, accumulate="cumulative")
    (out / "drill.toml").write_text(SCENARIO + cumulative, encoding="utf-8")
    result = _only(grade_flight(out))
    assert result["status"] == "met" and result["decided_s"] == 9.0


def test_recovery_is_timed_from_the_named_event(tmp_path: Path) -> None:
    """The rate falls under the threshold 6 s after the kick: met for 10 s, missed for 5 s."""
    rates = [2.0] * 16 + [0.1] * 4
    fields = {
        "id": "r",
        "description": "d",
        "kind": "recover",
        "quantity": "rate_dps",
        "below": 0.5,
        "after_event": "kick",
    }
    out = _record(tmp_path, _objective(**fields, within_s=10.0), rates)
    result = _only(grade_flight(out))
    assert result["status"] == "met" and result["measured"] == 6.0 and result["decided_s"] == 16.0
    (out / "drill.toml").write_text(SCENARIO + _objective(**fields, within_s=5.0), "utf-8")
    result = _only(grade_flight(out))
    assert result["status"] == "missed" and result["decided_s"] == 15.0


def test_an_event_that_never_fired_gives_no_data(tmp_path: Path) -> None:
    """Without the event there is nothing to time, and no data counts as not met."""
    fields = {
        "id": "r",
        "description": "d",
        "kind": "recover",
        "quantity": "rate_dps",
        "below": 0.5,
        "within_s": 5.0,
        "after_event": "never",
    }
    grade = grade_flight(_record(tmp_path, _objective(**fields), [0.1] * 5))
    assert _only(grade)["status"] == "no data" and grade["passed"] is False


def test_attitude_error_is_measured_from_the_target(tmp_path: Path) -> None:
    """The sample's MRP rotation angle reads back as the attitude error in degrees."""
    fields = {"id": "a", "description": "d", "kind": "limit", "quantity": "attitude_error_deg"}
    out = _record(tmp_path, _objective(**fields, at_most=5.0), [1.0, 3.0, 2.0])
    result = _only(grade_flight(out))
    assert result["status"] == "met" and result["measured"] == pytest.approx(3.0)


def test_a_pointing_recovery_counts_only_samples_in_its_mode(tmp_path: Path) -> None:
    """The old mode's small error before the switch at t=12 s does not count as recovered."""
    pointing = [("inertial_hold", 0.2)] * 12 + [("nadir", 30.0)] * 4 + [("nadir", 0.5)] * 4
    fields = {
        "id": "n",
        "description": "d",
        "kind": "recover",
        "quantity": "pointing_error_deg",
        "below": 1.0,
        "within_s": 20.0,
        "after_event": "kick",
    }
    out = _record(tmp_path, _objective(**fields, in_mode="nadir"), [0.1] * 20, pointing=pointing)
    result = _only(grade_flight(out))
    assert result["status"] == "met" and result["measured"] == 6.0, result
    (out / "drill.toml").write_text(SCENARIO + _objective(**fields), "utf-8")
    assert _only(grade_flight(out))["measured"] == 0.0


def test_battery_floor_and_fuel_used(tmp_path: Path) -> None:
    """Battery is a percentage floor; fuel used counts from the first sample."""
    objectives = _objective(
        id="bat", description="d", kind="limit", quantity="battery_percent", at_least=50.0
    ) + _objective(id="fuel", description="d", kind="limit", quantity="fuel_used_kg", at_most=0.1)
    out = _record(
        tmp_path, objectives, [0.0] * 4, battery=[0.6, 0.55, 0.49, 0.5], fuel=[1.0, 0.95, 0.9, 0.85]
    )
    battery, fuel = grade_flight(out)["objectives"]
    assert battery["status"] == "missed" and battery["measured"] == pytest.approx(49.0)
    assert fuel["status"] == "missed" and fuel["measured"] == pytest.approx(0.15)
    assert fuel["decided_s"] == 3.0


def test_a_quantity_the_spacecraft_lacks_gives_no_data(tmp_path: Path) -> None:
    """A spacecraft without a battery cannot meet a battery objective."""
    fields = {"id": "bat", "description": "d", "kind": "limit", "quantity": "battery_percent"}
    out = _record(tmp_path, _objective(**fields, at_least=50.0), [0.0] * 3)
    assert _only(grade_flight(out))["status"] == "no data"


def test_safe_mode_entries_are_counted_from_step_acks(tmp_path: Path) -> None:
    """Two entries into SAFE miss an at-most-one bound at the second entry."""
    modes: list[int | None] = [0, 1, 2, 2, 1, 1, 2, 1]
    out = _record(
        tmp_path,
        _objective(id="s", description="d", kind="safe_mode", at_most=1),
        [0.0] * len(modes),
        modes=modes,
        onboard=["EVS Port1 1980-001-00:00:02.0 66/1/FCS 30: wheel at limit: ENABLED->SAFE"],
    )
    result = _only(grade_flight(out))
    assert result["status"] == "missed" and result["measured"] == 2.0 and result["decided_s"] == 6.0
    assert any("onboard:" in line for line in result["evidence"])


def test_command_rejects_come_from_the_onboard_log(tmp_path: Path) -> None:
    """Each GS_TCP refusal counts, timed by its onboard mission time."""
    onboard = [
        "EVS Port1 1980-001-00:00:03.50000 66/1/GS_TCP 20: ground command count re-baselined",
        "EVS Port1 1980-001-00:00:07.25000 66/1/GS_TCP 21: CMD REJECTED gcc=5 vcc=3 (msgid=1880)",
        "EVS Port1 1980-001-00:00:08.00000 66/1/GS_TCP 19: uplink frame carried no ground "
        "command count (msgid=1880): refused, no count no obey",
    ]
    out = _record(
        tmp_path,
        _objective(id="c", description="d", kind="commands", rejected_at_most=1),
        [0.0] * 10,
        onboard=onboard,
    )
    result = _only(grade_flight(out))
    assert result["status"] == "missed" and result["measured"] == 2.0
    assert result["decided_s"] == pytest.approx(8.0)


#: CS's housekeeping line and two of its table checksum failures, at 12 s and 14 s.
CS_LINES = [
    "EVS Port1 1980-001-00:00:01.00000 66/1/CS 1: CS Initialized. Version 2.5.0.0",
    "EVS Port1 1980-001-00:00:12.00000 66/1/CS 65: Checksum Failure: Table FCS.Limits, "
    "Expected: 0x00001234, Calculated: 0x00005678",
    "EVS Port1 1980-001-00:00:14.00000 66/1/CS 65: Checksum Failure: Table FCS.Limits, "
    "Expected: 0x00001234, Calculated: 0x00005678",
]


@pytest.mark.parametrize(("within_s", "status"), [(5.0, "met"), (3.0, "missed")])
def test_a_checksum_failure_past_the_deadline_misses(
    tmp_path: Path, within_s: float, status: str
) -> None:
    """The last CS checksum failure must come within the window after the event."""
    out = _record(
        tmp_path,
        _objective(
            id="cs", description="d", kind="checksum", after_event="kick", within_s=within_s
        ),
        [0.0] * 20,
        onboard=CS_LINES,
    )
    result = _only(grade_flight(out))
    assert result["status"] == status, result
    assert result["measured"] == pytest.approx(4.0)
    assert "FCS.Limits" in result["evidence"][-1]


def test_a_vehicle_without_cs_has_no_checksum_data(tmp_path: Path) -> None:
    """An onboard log with no CS events grades ``no data``, not met."""
    out = _record(
        tmp_path,
        _objective(id="cs", description="d", kind="checksum", after_event="kick", within_s=5.0),
        [0.0] * 20,
        onboard=["EVS Port1 1980-001-00:00:01.00000 66/1/FCS 1: FCS initialized"],
    )
    assert _only(grade_flight(out))["status"] == "no data"


def test_downlinked_files_are_counted_once_each(tmp_path: Path) -> None:
    """A repeated Finished PDU for one transaction counts one file."""
    link = [
        "[link chief] CFDP file delivered to the ground: transaction 25:7 (sim 4.0 s)",
        "[link chief] CFDP file delivered to the ground: transaction 25:7 (sim 5.0 s)",
        "[link chief] CFDP file delivered to the spacecraft: transaction 23:1 (sim 5.0 s)",
        "[link chief] CFDP file delivered to the ground: transaction 25:8 (sim 6.0 s)",
    ]
    out = _record(
        tmp_path,
        _objective(id="d", description="d", kind="downlink", at_least=2),
        [0.0] * 10,
        link=link,
    )
    result = _only(grade_flight(out))
    assert result["status"] == "met" and result["measured"] == 2.0 and result["decided_s"] == 6.0


def test_a_downlink_source_prefix_counts_only_files_from_that_directory(tmp_path: Path) -> None:
    """Only transfers whose onboard name starts with the prefix count toward the objective."""
    link = [
        "[link chief] CFDP file delivered to the ground: transaction 25:1 (sim 4.0 s) "
        "/cf/down/hk00000001.rec (1200 B) kept as hk00000001.rec",
        "[link chief] CFDP file delivered to the ground: transaction 25:2 (sim 5.0 s) "
        "/cf/products/alpha_0001.img (40000 B) kept as alpha_0001.img",
        "[link chief] CFDP file delivered to the ground: transaction 25:3 (sim 6.0 s)",
    ]
    out = _record(
        tmp_path,
        _objective(
            id="p", description="d", kind="downlink", at_least=1, source_prefix="/cf/products/"
        ),
        [0.0] * 10,
        link=link,
    )
    result = _only(grade_flight(out))
    assert result["status"] == "met", result
    assert result["measured"] == 1.0, f"one product delivered, measured {result['measured']}"
    assert result["decided_s"] == 5.0


def _collecting(target: str, pointed: bool, fill: float = 10.0) -> dict[str, Any]:
    return {"collecting": True, "target": target, "pointed": pointed, "storage_fill_percent": fill}


IDLE = {"collecting": False, "target": None, "pointed": False, "storage_fill_percent": 10.0}


def test_collection_off_target_past_the_grace_misses(tmp_path: Path) -> None:
    """Four seconds collecting while not pointed misses a 3 s grace and names the target."""
    payload = [IDLE] * 2 + [_collecting("alpha", True)] * 4 + [_collecting("alpha", False)] * 4
    out = _record(
        tmp_path,
        _objective(id="p", description="d", kind="pointed_collection", grace_s=3.0),
        [0.0] * 10,
        payload=[*payload],
    )
    result = _only(grade_flight(out))
    assert result["status"] == "missed", result
    assert result["measured"] == 4.0, f"longest stretch 4 s, measured {result['measured']}"
    assert any("alpha while NOT POINTED" in line for line in result["evidence"])


def test_a_stop_landing_within_the_grace_is_excused(tmp_path: Path) -> None:
    """One tick off target before the stop lands meets the objective."""
    payload = [IDLE] + [_collecting("bravo", True)] * 6 + [_collecting("bravo", False)] + [IDLE] * 2
    out = _record(
        tmp_path,
        _objective(id="p", description="d", kind="pointed_collection", grace_s=3.0, at_least_s=5.0),
        [0.0] * 10,
        payload=[*payload],
    )
    result = _only(grade_flight(out))
    assert result["status"] == "met", result
    assert result["measured"] == 1.0


def test_too_little_time_on_target_misses(tmp_path: Path) -> None:
    """Collecting on target for less than at_least_s misses."""
    payload = [IDLE] * 8 + [_collecting("alpha", True)] * 2
    out = _record(
        tmp_path,
        _objective(id="p", description="d", kind="pointed_collection", grace_s=3.0, at_least_s=5.0),
        [0.0] * 10,
        payload=[*payload],
    )
    result = _only(grade_flight(out))
    assert result["status"] == "missed", result
    assert any("fewer than 5 s" in line for line in result["evidence"])


def test_storage_fill_is_a_limit_quantity(tmp_path: Path) -> None:
    """A storage fill past at_most misses its limit."""
    payload = [_collecting("alpha", True, fill=10.0 * i) for i in range(10)]
    out = _record(
        tmp_path,
        _objective(
            id="s", description="d", kind="limit", quantity="storage_fill_percent", at_most=75.0
        ),
        [0.0] * 10,
        payload=[*payload],
    )
    result = _only(grade_flight(out))
    assert result["status"] == "missed", result
    assert result["measured"] == 90.0


def test_required_objectives_decide_the_grade_and_weights_the_score(tmp_path: Path) -> None:
    """A missed weighted objective lowers the score; only a missed required one fails it."""
    objectives = _objective(
        id="must",
        description="d",
        kind="limit",
        quantity="rate_dps",
        at_most=1.0,
        required=True,
    ) + _objective(
        id="nice", description="d", kind="limit", quantity="rate_dps", at_most=0.1, weight=3.0
    )
    grade = grade_flight(_record(tmp_path, objectives, [0.5] * 5))
    assert grade["passed"] is True and grade["score"] == 25.0 and grade["met"] == 1
    assert "PASSED" in format_grade(grade)[0]


def test_a_flight_grades_the_same_twice(tmp_path: Path) -> None:
    """Grading is a pure function of the record."""
    objectives = _objective(
        id="h", description="d", kind="hold", quantity="rate_dps", below=0.5, for_s=3.0
    )
    out = _record(tmp_path, objectives, [0.4, 0.6, 0.3, 0.2, 0.1, 0.9])
    first = grade_flight(out)
    assert json.dumps(first, sort_keys=True) == json.dumps(grade_flight(out), sort_keys=True)


def test_a_scenario_with_no_objectives_is_not_graded(tmp_path: Path) -> None:
    """No objectives gives an empty grade whose pass is None."""
    grade = grade_flight(_record(tmp_path, "", [0.0]))
    assert grade["objectives"] == [] and grade["passed"] is None
    assert format_grade(grade) == ["no objectives"]


def test_a_record_without_a_scenario_reports_why(tmp_path: Path) -> None:
    """A directory with no scenario snapshot gets an error, not an exception."""
    assert "scenario files" in grade_flight(tmp_path)["error"]


# ---- the evidence writers ---------------------------------------------------------------------


def test_the_sample_recorder_writes_rows_the_grader_reads(tmp_path: Path) -> None:
    """Each tick appends a row with truth, the FCS mode and the pointing mode and error."""
    truth = SimpleNamespace(omega_bn_b=(0.01, 0.0, 0.0), sigma_bn=(0.0, 0.1, 0.0))
    body = SimpleNamespace(
        name="chief",
        truth=lambda: truth,
        wheel_speeds=np.array([1.0, -3.0, 2.0]),
        fuel_remaining_kg=lambda: None,
        battery_fraction=lambda: 0.5,
        has_sim_guidance=True,
        tracking_error=lambda: (2.5, 0.1, True),
        pointing_mode="nadir",
        has_pdu=False,
        zone_temperatures=lambda: {"panel": 12.5},
        payload=None,
        downlink_load=None,
        link_flight=None,
        wheel_momentum_b=lambda: np.array([0.3, 0.0, -0.4]),
        module_sample=lambda: None,
        relative_fix=lambda: None,
        place_N=np.zeros(3),
        has_torquers=True,
        fcs_torquing=True,
    )
    path = tmp_path / "samples.jsonl"
    recorder = SampleRecorder(path, [body], lambda: [1], 100.0)  # ty: ignore[invalid-argument-type]
    recorder.tick(101.0)
    header, rows = read_samples(path)
    row = next(rows)
    assert header["time_origin_s"] == 100.0 and header["spacecraft"] == ["chief"]
    assert row["t"] == 101.0
    assert row["chief"]["wheel_rads"] == 3.0 and row["chief"]["fcs_mode"] == 1
    assert row["chief"]["wheels_rads"] == [1.0, -3.0, 2.0]
    assert row["chief"]["battery"] == 0.5 and row["chief"]["fuel_kg"] is None
    assert row["chief"]["pointing_mode"] == "nadir" and row["chief"]["pointing_error_deg"] == 2.5
    assert row["chief"]["pdu"] is None and row["chief"]["zones_c"] == {"panel": 12.5}
    assert row["chief"]["payload"] is None and row["chief"]["downlink"] is None
    assert row["chief"]["momentum"] == {"wheels_nms": 0.5, "unloading": True}, row["chief"]


def _fin(condition: int, delivery: int = 0) -> bytes:
    """A cf_tcp segment carrying a Finished PDU: 1-byte entity ids, 2-byte sequence number."""
    pdu = bytes([0x20, 0x00, 0x02, 0x01, 25, 0x00, 0x07, 23, 0x05])
    pdu += bytes([(condition << 4) | (delivery << 2)])
    body = b"\x00\x00\x00\x01" + pdu
    return len(body).to_bytes(4, "big") + body


def test_a_finished_pdu_is_read_from_a_cfdp_segment() -> None:
    """cfdp_finished returns the transaction and the receiver's condition."""
    assert cfdp_finished(_fin(0)) == (25, 7, 0, 0)
    assert cfdp_finished(_fin(4, 1)) == (25, 7, 4, 1)


def test_other_cfdp_pdus_are_not_finished_pdus() -> None:
    """File data and other directives return None."""
    data = bytearray(_fin(0))
    data[8] |= 0x10  # file data PDU
    assert cfdp_finished(bytes(data)) is None
    eof = bytearray(_fin(0))
    eof[8 + 8] = 0x04
    assert cfdp_finished(bytes(eof)) is None
    assert cfdp_finished(b"\x00\x00\x00\x05\x00\x00\x00\x01\x20") is None


def test_a_corrupt_samples_file_is_reported_not_raised(tmp_path: Path) -> None:
    """A samples file that does not parse gives a grade with an error."""
    objectives = _objective(id="c", description="d", kind="safe_mode", at_most=0)
    out = _record(tmp_path, objectives, [0.0])
    (out / "samples.jsonl").write_text('{"format": "orrery-samples", "version": 1}\n{oops\n')
    assert "does not read" in grade_flight(out)["error"]
