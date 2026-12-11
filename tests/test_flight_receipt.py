"""The FLIGHT RECEIPT rules, offline: parse the closing lines, keep the loss honest.

The canned logs here are the world's own words, line for line, as
``sim.forge_scenario`` prints them (``sim/flight_receipt.py`` documents why the
host, not the world, writes the receipt). Nothing needs a container: the copy
step is tested through a runtime command that refuses, which is the path a
receipt must survive.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sim.flight_receipt import (
    collect,
    copy_store,
    facts_from_inspect,
    healthy_for,
    main,
    parse_closing,
    summary_line,
    verdict_for,
    write_receipt,
)

FLEET_LOG = """\
chief: camera0 store outlet ON (every 20th capture -> /tmp/cam_store_0_Zk9AbCdE)
deputy: camera1 store outlet ON (every capture -> /tmp/cam_store_1_ffff0000)
MSG_ERROR cannot resolve a plate
[deputy] store: capture 12 [12.000000.png] -> 2012 B
pace: declared 3x, achieved 2.91 sim-s per wall-s over 2700 s of world time
link: stale=0 foreign=0 bad=0 retransmits=4 (stale/foreign/bad must be 0 in a healthy run)
chief trajectory sha256 1111111111111111111111111111111111111111111111111111111111111111
deputy trajectory sha256 2222222222222222222222222222222222222222222222222222222222222222
FLEET RUN OK
"""


def test_the_closing_lines_become_facts() -> None:
    """Every number the world prints on its way out reaches the receipt."""
    facts = parse_closing(FLEET_LOG)
    assert facts["link"] == {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 4}
    assert facts["digests"] == {"chief": "1" * 64, "deputy": "2" * 64}
    assert facts["markers"] == ["FLEET RUN OK"]
    assert facts["pace"] == {"declared": "3x", "achieved": "2.91"}
    assert facts["msg_error_lines"] == 1


def test_an_unpaced_run_reports_no_pace() -> None:
    """An unpaced flight has no promise to keep, so the receipt says nothing, not zero."""
    facts = parse_closing("link: stale=0 foreign=0 bad=0 retransmits=0\nFLEET RUN OK\n")
    assert facts["pace"] is None
    assert facts["sim_time_s"] is None
    assert facts["stores"] == []


def test_the_store_path_keeps_the_letters_mkdtemp_chose() -> None:
    """A frame store named with uppercase letters is still one directory, not a truncation."""
    stores = parse_closing(FLEET_LOG)["stores"]
    assert [s["source"] for s in stores] == [
        "/tmp/cam_store_0_Zk9AbCdE",
        "/tmp/cam_store_1_ffff0000",
    ]
    assert [s["camera"] for s in stores] == ["0", "1"]


def test_a_perpetual_stop_carries_the_sim_time_it_reached() -> None:
    """The one closing line that states a sim time is the stop request's own."""
    facts = parse_closing("perpetual: stopped on request at sim time 604 s\n")
    assert facts["sim_time_s"] == 604


def test_the_declared_duration_is_the_one_the_world_was_told() -> None:
    """`--duration` reaches the world as an argument, not as an env var of its own."""
    raw = {
        "Id": "ae3a335108fb" + "0" * 52,
        "Args": [
            "-m",
            "sim.forge_scenario",
            "--scenario",
            "/work/sim/scenarios/x.toml",
            "--duration",
            "150",
            "--zmq",
        ],
        "Config": {"Env": ["ORRERY_SCENARIO=/work/sim/scenarios/x.toml"]},
        "State": {"ExitCode": 0, "FinishedAt": "2026-12-11T23:03:09.022991769Z"},
    }
    facts = facts_from_inspect("orrery-world", raw)
    assert facts["declared_duration"] == "150"
    assert facts["declared_scenario"] == "/work/sim/scenarios/x.toml"
    assert facts["id"] == "ae3a335108fb"


def test_a_stale_frame_leaves_the_ledger_unhealthy_though_the_world_exited_clean() -> None:
    """The world prints its ledger rule and exits 0 whatever the counters say."""
    clean = {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 4}
    assert healthy_for("ok", clean) is True
    assert healthy_for("ok", {**clean, "stale": 1}) is False
    assert healthy_for("ok", {**clean, "foreign": 2}) is False
    assert healthy_for("failed", clean) is False
    assert healthy_for("ok", None) is None


def test_the_summary_refuses_to_call_a_stale_run_clean() -> None:
    """A reader of one line should not have to add up the counters themselves."""
    payload = _payload()
    payload["flight"]["healthy"] = False
    assert "UNHEALTHY" in summary_line(payload)
    payload["flight"]["healthy"] = True
    assert "UNHEALTHY" not in summary_line(payload)


def test_a_stall_is_never_called_a_finish() -> None:
    """The exit code decides, and a named wedge outranks the bare number."""
    assert verdict_for(0, ["FLEET RUN OK"]) == "ok"
    assert verdict_for(2, ["LOCKSTEP STALL"]) == "stalled"
    assert verdict_for(2, []) == "failed"
    assert verdict_for(None, []) == "failed"


def test_a_lost_frame_store_is_recorded_rather_than_hidden(tmp_path: Path) -> None:
    """A runtime that refuses the copy leaves the loss in the receipt, in its own words."""
    entry = copy_store("false", "orrery-world", "/tmp/cam_store_0_ABC", tmp_path / "store")
    assert entry["source"] == "/tmp/cam_store_0_ABC"
    assert "error" in entry and "files" not in entry


def test_the_summary_says_frames_only_when_there_are_frames() -> None:
    """A nav-only flight's line carries no frame count to be misread as a lost one."""
    payload = {
        "flight": {"exit_code": 0, "verdict": "ok", "sim_time_s": None},
        "world": {
            "link": {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 0},
            "digests": {"chief": "1" * 64},
        },
        "store": [],
    }
    line = summary_line(payload)
    assert "frames" not in line
    assert "verdict=ok" in line and "stale=0" in line and "digests=1" in line


def test_show_reads_a_landed_receipt_back(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """`fleet.sh status` needs only the file: same verdict, on one line."""
    side = write_receipt(tmp_path, _payload())
    assert main(["--show", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "verdict=ok" in out and "stale=0" in out and str(side) in out


def test_show_names_the_directory_when_the_receipt_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """An empty flight directory is a refusal that says where it looked."""
    assert main(["--show", str(tmp_path)]) == 2
    assert "no receipt.json" in capsys.readouterr().err


def test_a_receipt_survives_a_frame_store_that_cannot_be_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Log first, copy second, receipt last - whatever the copy does with the frames."""
    from sim import flight_receipt

    monkeypatch.setattr(flight_receipt, "read_log", lambda *a, **k: FLEET_LOG)
    monkeypatch.setattr(flight_receipt, "container_facts", lambda runtime, container: _END)
    plant = tmp_path / "plant.toml"
    plant.write_text('[[spacecraft]]\nname = "chief"\n', encoding="utf-8")
    out = tmp_path / "flights" / "plant-20261211T170512Z"

    payload = collect("false", "orrery-world", plant, out)

    assert payload["flight"]["verdict"] == "ok"
    assert payload["flight"]["plant_sha256"] and len(payload["flight"]["plant_sha256"]) == 64
    assert [s["camera"] for s in payload["store"]] == ["0", "1"]
    assert all("error" in s for s in payload["store"])
    assert (out / "world.log").is_file()
    landed = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
    assert landed["world"]["digests"]["chief"] == "1" * 64
    assert landed["craft"] == []


_END = {
    "name": "orrery-world",
    "id": "cafe1234beef",
    "exit_code": 0,
    "finished_utc": "2026-12-11T17:05:12.123456789Z",
    "declared_scenario": "/work/sim/scenarios/twin_ops.toml",
    "declared_duration": "2700",
}


def _payload() -> dict[str, Any]:
    return {
        "flight": {
            "exit_code": 0,
            "verdict": "ok",
            "sim_time_s": 2700,
            "finished_utc": "2026-12-11T17:05:12Z",
        },
        "world": {
            "link": {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 0},
            "digests": {"chief": "1" * 64},
        },
        "store": [{"camera": "0", "files": 135, "bytes": 424_000}],
    }
