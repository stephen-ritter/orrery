"""The world agent turns a run's options into the world's command line."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from services.agent import HttpError
from services.world import Run, World, track_chunk, track_file


def _argv(tmp_path: Path, **body: object) -> list[str]:
    return World._argv(Run(tmp_path, "pair_ops", [("chief", 0)]), body)


@pytest.mark.parametrize(
    ("body", "want", "absent"),
    [
        ({"duration": 30, "pace": 12.5}, [("--duration", "30"), ("--pace", "12.5")], []),
        ({"duration": None, "pace": None}, [("--duration", "inf")], ["--pace"]),
        ({"duration": 5}, [("--duration", "5"), ("--pace", "1")], []),
    ],
)
def test_duration_and_pace_reach_the_world(
    tmp_path: Path, body: dict, want: list[tuple[str, str]], absent: list[str]
) -> None:
    """None means until stopped or unpaced; an omitted pace is real time."""
    argv = _argv(tmp_path, **body)
    pairs = list(pairwise(argv))
    for pair in want:
        assert pair in pairs, f"{pair} missing from {argv}"
    for flag in absent:
        assert flag not in argv, f"{flag} reached an unpaced world: {argv}"


def test_world_options_and_equipment_tests_become_flags(tmp_path: Path) -> None:
    """Pointing and every equipment-handshake option reach the world as its own flags."""
    argv = _argv(
        tmp_path,
        duration=5,
        pointing="deputy:chief:0",
        equipment_declare=["gnss"],
        equipment_hide=["imu", "st"],
        equipment_declare_id=["gnss=7"],
        equipment_digest="deadbeef",
    )
    pairs = list(pairwise(argv))
    for pair in [
        ("--pointing", "deputy:chief:0"),
        ("--equipment-declare", "gnss"),
        ("--equipment-hide", "imu"),
        ("--equipment-hide", "st"),
        ("--equipment-declare-id", "gnss=7"),
        ("--equipment-digest", "deadbeef"),
    ]:
        assert pair in pairs, f"{pair} missing from {argv}"


def test_every_world_records_its_track_in_the_run(tmp_path: Path) -> None:
    """The world records its flight track into the run's track directory."""
    argv = _argv(tmp_path, duration=5)
    assert ("--track", str(tmp_path / "track")) in list(pairwise(argv)), argv


def test_a_track_chunk_holds_only_whole_lines(tmp_path: Path) -> None:
    """A reader tailing the track never sees a half-written line and resumes where it stopped."""
    path = tmp_path / "track.ndjson"
    path.write_bytes(b'{"a":1}\n{"b":2}\n{"c":')
    first = track_chunk(path, 0)
    assert first == b'{"a":1}\n{"b":2}\n', first
    assert track_chunk(path, len(first)) == b"", "the unfinished line waits"
    assert track_chunk(path, 0, limit=10) == b'{"a":1}\n', "a capped chunk ends at a line"
    assert track_chunk(tmp_path / "missing.ndjson", 0) == b""


def test_a_rows_chunk_holds_only_whole_rows(tmp_path: Path) -> None:
    """The rows file is served in whole rows, sized from the header, so no row is split."""
    (tmp_path / "track.json").write_text('{"row": {"width": 2}}\n')
    (tmp_path / "track.f64").write_bytes(bytes(range(40)))
    assert track_file(tmp_path, "track.f64", 0) == bytes(range(32)), "the half row waits"
    assert track_file(tmp_path, "track.f64", 16) == bytes(range(16, 32))
    assert track_file(tmp_path / "none", "track.f64", 0) == b"", "no header yet"


def test_only_the_track_files_are_served(tmp_path: Path) -> None:
    """A name outside the track's own files is refused."""
    with pytest.raises(HttpError):
        track_file(tmp_path, "../secrets", 0)


def test_the_world_gets_a_control_socket_and_events_file(tmp_path: Path) -> None:
    """Every world binds its run-control socket and logs applied commands in its workspace."""
    run = Run(tmp_path, "pair_ops", [("chief", 0)])
    pairs = list(pairwise(World._argv(run, {"duration": 5})))
    assert ("--control", f"ipc://{tmp_path / 'control.ipc'}") in pairs, pairs
    assert ("--events", str(tmp_path / "events.jsonl")) in pairs, pairs


def test_control_is_refused_without_a_flying_world(tmp_path: Path) -> None:
    """A command with no run, or to a finished world, is refused before any socket is used."""
    from services.world import Settings

    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    with pytest.raises(HttpError) as missing:
        world.control("r1", {"kind": "pause"})
    assert missing.value.status == 404
    world.runs["r1"] = Run(tmp_path, "pair_ops", [("chief", 0)])
    with pytest.raises(HttpError) as idle:
        world.control("r1", {"kind": "pause"})
    assert idle.value.status == 409


def test_a_run_is_held_at_its_start_only_when_asked(tmp_path: Path) -> None:
    """``hold`` starts the world paused after its first tick."""
    assert "--hold" in _argv(tmp_path, duration=5, hold=True)
    assert "--hold" not in _argv(tmp_path, duration=5, hold=False)
