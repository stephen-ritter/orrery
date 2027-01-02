"""The debrief timeline: one ordered list built from a flight record alone."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sim.debrief import (
    SERIES_MAX,
    applied_entries,
    flight_timeline,
    grade_entries,
    limit_entries,
    link_entries,
    onboard_entries,
    playback_entries,
    vehicle_limits,
    vehicle_series,
)


def _evs(stamp: str, app: str, eid: int, text: str) -> str:
    return f"EVS Port1 {stamp} 66/1/{app} {eid}: {text}"


#: An overspeed caught by LC, its RTS commanding FCS SAFE, and the ground recovery.
OVERSPEED = [
    _evs("1980-012-14:03:20.05128", "CFE_ES", 1, "cFE ES Initialized"),
    _evs("1980-012-14:03:20.55458", "FCS", 36, "FCS.Gains in force from frame 0: Kp=+60"),
    _evs("1980-012-14:03:21.11735", "BSK_LINK", 13, "mission clock slaved to link timecode"),
    _evs("1980-001-00:00:00.00085", "SC", 73, "RTS Number 001 Started"),
    _evs("1980-001-00:00:02.05438", "FCS", 3, "control loop ENABLED: torque = -Kp * omega"),
    _evs("1980-001-00:00:05.04095", "BSK_LINK", 17, "EQUIPMENT MATCHED: declared=1"),
    _evs("1980-001-00:00:25.00010", "LC", 58, "AP state change from PASS to FAIL: AP = 0"),
    _evs("1980-001-00:00:25.00020", "LC", 100, "wheel_overspeed: SAFE : AP = 0, RTS = 3"),
    _evs("1980-001-00:00:25.00030", "SC", 73, "RTS Number 003 Started"),
    _evs("1980-001-00:00:26.00040", "FCS", 44, "SAFE commanded (t=26.0s frame=27): ENABLED->SAFE"),
    _evs("1980-001-00:00:26.00050", "BSK_LINK", 5, "basilisk sensor frame t=26.0s"),
    _evs("1980-001-00:00:53.10000", "FCS", 46, "SAFE->DISABLED by ground pointing command"),
    _evs("1980-001-00:01:40.00000", "FCS", 43, "off the reference past SlewTimeoutS"),
    _evs("1980-001-00:02:35.00000", "FCS", 42, "slew complete: mode 1 (sun_safe)"),
    _evs("1980-001-00:02:40.00000", "GS_TCP", 19, "CMD REJECTED gcc=12 vcc=10"),
]


def test_onboard_events_become_typed_entries_at_mission_time() -> None:
    """The LC actionpoint, its RTS and the SAFE it commands read in order at their times."""
    got = [(e["t"], e["category"], e["severity"]) for e in onboard_entries("chief", OVERSPEED, 0)]
    assert got == [
        (0.0, "table", "info"),
        (0.00085, "protection", "info"),
        (2.05438, "mode", "info"),
        (5.04095, "equipment", "info"),
        (25.0001, "protection", "warning"),
        (25.0002, "protection", "critical"),
        (25.0003, "protection", "info"),
        (26.0004, "safe", "critical"),
        (53.1, "mode", "info"),
        (100.0, "slew", "warning"),
        (155.0, "slew", "info"),
        (160.0, "reject", "warning"),
    ], got


def test_boot_events_take_the_last_sim_time_not_their_host_stamp() -> None:
    """A processor reset's boot lines, stamped in host time, sit at the reset's sim time."""
    lines = [
        _evs("1980-012-14:00:00.00000", "BSK_LINK", 13, "mission clock slaved to link timecode"),
        _evs("1980-001-00:00:40.00000", "FCS", 3, "control loop ENABLED"),
        _evs("1980-012-14:03:20.00000", "CFE_ES", 1, "cFE ES Initialized"),
        _evs("1980-012-14:03:20.50000", "FCS", 36, "FCS.Gains in force from frame 0"),
        _evs("1980-012-14:03:21.00000", "BSK_LINK", 13, "mission clock slaved to link timecode"),
        _evs("1980-001-00:00:42.00000", "BSK_LINK", 26, "instructor fault: app obc_hk deleted"),
    ]
    got = [(e["t"], e["category"]) for e in onboard_entries("chief", lines, 0)]
    assert got == [(40.0, "mode"), (40.0, "table"), (42.0, "fault")], got


def test_link_entries_mark_each_direction_lost_and_acquired() -> None:
    """CLOSED and OPEN lines become lost and acquired at their sim time; delivered files too."""
    lines = [
        "[link chief] mode enforce -> outage after sim 120.0 s",
        "[link chief] uplink CLOSED at sim 120.0 s (no access row, mode outage)",
        "[link chief] downlink OPEN at sim 150.0 s (IN CONTACT, mode enforce); 3 frames dropped",
        "[link chief] CFDP file delivered to the ground: transaction 25:7 (sim 160.5 s)",
    ]
    got = [(e["t"], e["title"], e["severity"]) for e in link_entries("chief", lines, 0)]
    assert got == [
        (120.0, "uplink lost", "warning"),
        (150.0, "downlink acquired", "info"),
        (160.5, "file delivered", "info"),
    ], got


def test_rate_changes_and_buffer_drops_reach_the_timeline() -> None:
    """A downlink rate step is information; telemetry dropped at the rate cap is a warning."""
    lines = [
        "[link chief] downlink rate 32000 -> 512000 bit/s at sim 400.0 s (margin 21.3 dB)",
        "[link chief] transmitter buffer full (32000 B at 32000 bit/s): telemetry frames are "
        "dropped (sim 410.0 s)",
    ]
    got = [(e["t"], e["title"], e["severity"]) for e in link_entries("chief", lines, 0)]
    assert got == [
        (400.0, "downlink rate 32000 -> 512000 bit/s", "info"),
        (410.0, "rate cap: telemetry dropped", "warning"),
    ], got


def test_each_command_shows_when_it_was_sent_and_when_it_arrived() -> None:
    """The link log's send and arrival lines and delay overrides become timeline entries."""
    lines = [
        "[link chief] uplink command 4 sent at sim 20.000 s, due 21.282 s (one-way 1.282 s)",
        "[link chief] uplink command 4 arrived at sim 22.000 s "
        "(sent at sim 20.000 s, due 21.282 s)",
        "[link chief] delay fixed 5.000 s at sim 150.0 s: one-way 5.000 s",
        "[link chief] one-way delay 1.282 s at sim 1.0 s (light time 1.282 s, light time)",
    ]
    got = [(e["t"], e["title"]) for e in link_entries("chief", lines, 0)]
    assert got == [
        (20.0, "command 4 sent"),
        (22.0, "command 4 arrived"),
        (150.0, "delay fixed 5.000 s"),
    ], got


def test_each_played_back_file_lands_at_its_first_recorded_packet() -> None:
    """Played-back rows give one entry per file, timed by the onboard clock."""
    rows = [
        {"file": "hk0001.rec", "packet": "EPS_HK_TLM", "t": 102.0},
        {"file": "hk0001.rec", "packet": "FCS_HK_TLM", "t": 104.0},
        {"file": "hk0002.rec", "packet": "EPS_HK_TLM", "t": 222.0},
    ]
    got = [(e["t"], e["title"], e["detail"]) for e in playback_entries("chief", rows, 100.0)]
    assert got == [
        (
            2.0,
            "recorded 2 packets over 2..4 s, played back",
            "hk0001.rec: EPS_HK_TLM x1, FCS_HK_TLM x1",
        ),
        (122.0, "recorded 1 packets over 122..122 s, played back", "hk0002.rec: EPS_HK_TLM x1"),
    ], got


def test_applied_events_name_their_scenario_event_and_source() -> None:
    """A scenario event carries its id; pause and pace apply to the whole run."""
    records = [
        {
            "kind": "uplink",
            "source": "scenario",
            "event": 0,
            "sim_time_s": 102.0,
            "args": {"vehicle": "chief", "packet": "FCS_CMD", "fc": 1},
        },
        {"kind": "pause", "source": "instructor", "sim_time_s": 103.0, "args": {}},
        {"kind": "pace", "source": "instructor", "sim_time_s": 104.0, "args": {"pace": 5.0}},
        {
            "kind": "link",
            "source": "instructor",
            "sim_time_s": 105.0,
            "args": {"vehicle": "chief", "mode": "outage"},
        },
    ]
    got = applied_entries(records, 100.0, ["fcs-enable"])
    assert [(e["t"], e["vehicle"], e["title"]) for e in got] == [
        (2.0, "chief", "uplink FCS_CMD"),
        (3.0, None, "run paused"),
        (4.0, None, "pace 5x"),
        (5.0, "chief", "link mode outage"),
    ], got
    assert got[0]["detail"].startswith("scenario event 'fcs-enable': uplink"), got[0]
    assert got[3]["severity"] == "warning"


def test_a_command_set_for_later_shows_when_it_was_set_and_when_it_fired() -> None:
    """Setting it, cancelling it and a refusal as it fires are entries of their own."""
    fault = {"kind": "fault", "vehicle": "chief", "component": "rw1", "fault": "fail"}
    base: dict[str, Any] = {"source": "instructor"}
    records = [
        {**base, "kind": "later", "sim_time_s": 102.0, "args": {"in_s": 8.0, "action": fault}}
        | {"result": {"id": "c1", "at": 10.0}},
        {**base, "kind": "cancel", "sim_time_s": 103.0, "args": {"id": "c2"}, "result": {}},
        {**base, "kind": "fault", "sim_time_s": 110.0, "args": fault, "queued": "c1"}
        | {"refused": "no rw1"},
    ]
    got = applied_entries(records, 100.0, [])
    assert [(e["t"], e["vehicle"], e["title"]) for e in got] == [
        (2.0, "chief", "fault set for 10 s"),
        (3.0, None, "cancelled c2"),
        (10.0, "chief", "fault: rw1 fail refused"),
    ], got


def test_each_objective_lands_where_it_was_decided() -> None:
    """Met objectives are info, missed ones critical, undecided ones at the end."""
    result = {
        "objectives": [
            {
                "id": "detumble",
                "status": "met",
                "decided_s": 29.0,
                "vehicle": "chief",
                "required": True,
                "description": "damp",
                "target": "< 0.5 deg/s",
                "measured": 27.0,
                "unit": "s",
            },
            {
                "id": "hold",
                "status": "no data",
                "decided_s": None,
                "vehicle": "chief",
                "required": False,
                "description": "hold",
                "target": "x",
                "measured": None,
            },
        ]
    }
    got = [(e["t"], e["title"], e["severity"]) for e in grade_entries(result, 719.0)]
    assert got == [(29.0, "detumble met (required)", "info"), (719.0, "hold no data", "warning")]


def test_limit_crossings_follow_the_registry_bounds_of_the_scenario() -> None:
    """The wheel bounds scale with the slowest wheel; each zone change is one entry."""
    scenario = {
        "spacecraft": [
            {
                "name": "chief",
                "effectors": [{"type": "reactionWheels", "wheels": [{"max_speed": 100.0}]}],
            }
        ]
    }
    limits = vehicle_limits(scenario, "chief")
    assert limits["wheel_rads"]["bounds"] == [-95.0, -80.0, 80.0, 95.0], limits
    rows = [{"wheel_rads": w, "battery": 0.9} for w in (10.0, 85.0, 96.0, 50.0)]
    got = limit_entries("chief", [0.0, 1.0, 2.0, 3.0], rows, limits)
    assert [(e["t"], e["title"], e["severity"]) for e in got] == [
        (1.0, "fastest wheel yellow limit", "warning"),
        (2.0, "fastest wheel red limit", "critical"),
        (3.0, "fastest wheel back within limits", "info"),
    ], got


def test_plotted_series_are_thinned_and_keep_the_last_sample() -> None:
    """A long record is cut to SERIES_MAX points, its last sample kept."""
    n = SERIES_MAX * 3 + 7
    rows = [{"omega": [0.0, 0.0, 0.0], "sigma": [0.0, 0.0, 0.0], "battery": 0.5}] * n
    series = vehicle_series([float(i) for i in range(n)], rows)
    assert len(series["t"]) <= SERIES_MAX + 1 and series["t"][-1] == n - 1
    assert series["battery_percent"][0] == 50.0 and series["wheels_rads"] is None


def test_unload_spans_cover_every_unloading_run_even_a_thinned_one() -> None:
    """Each run of unloading samples is one span; a one-sample unload survives thinning."""
    n = SERIES_MAX * 4
    active = {*range(10, 20), 3 * SERIES_MAX + 1, *range(n - 5, n)}
    rows = [{"momentum": {"wheels_nms": 0.01 * i, "unloading": i in active}} for i in range(n)]
    series = vehicle_series([float(i) for i in range(n)], rows)
    assert series["unload_spans"] == [
        [10.0, 20.0],
        [3.0 * SERIES_MAX + 1, 3.0 * SERIES_MAX + 2],
        [n - 5.0, n - 1.0],
    ], series["unload_spans"]
    assert series["momentum_nms"][0] == 0.0 and len(series["momentum_nms"]) == len(series["t"])


def test_a_flight_record_reads_as_one_ordered_timeline(tmp_path: Path) -> None:
    """Events, onboard lines and limit crossings merge in sim time order."""
    (tmp_path / "drill.toml").write_text(
        '[[spacecraft]]\nname = "chief"\n\n[[events]]\nid = "kick"\nat = 25.0\n'
        'action = { kind = "fault", vehicle = "chief", component = "rw1", fault = "fail" }\n',
        encoding="utf-8",
    )
    applied = {
        "kind": "fault",
        "source": "scenario",
        "event": 0,
        "sim_time_s": 25.0,
        "args": {"vehicle": "chief", "component": "rw1", "fault": "fail"},
    }
    (tmp_path / "events.jsonl").write_text(json.dumps(applied) + "\n", encoding="utf-8")
    (tmp_path / "onboard").mkdir()
    (tmp_path / "onboard" / "chief.log").write_text("\n".join(OVERSPEED) + "\n", "utf-8")
    header = {"format": "orrery-samples", "version": 1, "time_origin_s": 0.0}
    samples = [json.dumps({**header, "spacecraft": ["chief"]})] + [
        json.dumps({"t": float(t), "chief": {"omega": [0, 0, 0], "battery": b}})
        for t, b in enumerate([0.5, 0.2, 0.5])
    ]
    (tmp_path / "samples.jsonl").write_text("\n".join(samples) + "\n", encoding="utf-8")

    timeline = flight_timeline(tmp_path)
    assert timeline.get("error") is None, timeline
    titles = [e["title"] for e in timeline["entries"]]
    assert titles.index("battery yellow limit") < titles.index("fault: rw1 fail")
    chain = [e["category"] for e in timeline["entries"] if 25.0 <= e["t"] <= 26.5]
    assert chain == ["fault", "protection", "protection", "protection", "safe"], chain
    assert [e["id"] for e in timeline["entries"]] == list(range(len(titles)))
    assert timeline["series"]["chief"]["battery_percent"] == [50.0, 20.0, 50.0]
