"""`sim.viz_record` recording tools, offline: parse, grade, apply, manifest and repair.

Tests build frames in the layout documented in ``sim.viz_record``; no Basilisk simulation,
socket or renderer is needed.
"""

from __future__ import annotations

import json
import struct
from itertools import pairwise
from pathlib import Path

import pytest

from sim.viz_record import (
    _read_classic_frames,
    apply_recording,
    grade_recording,
    main,
    manifest_path,
    read_frames,
    read_manifest,
    repair_recording,
    write_manifest,
)

REPO = Path(__file__).resolve().parents[1]
SCENARIO = REPO / "sim" / "scenarios" / "chief.toml"


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(field: int, wt: int, payload: bytes) -> bytes:
    if wt == 2:  # length-delimited
        return _varint(field << 3 | wt) + _varint(len(payload)) + payload
    return _varint(field << 3 | wt) + payload


def _frame(seq: int, t_s: float, name: str, pos: tuple[float, float, float]) -> bytes:
    envelope = _field(1, 0, _varint(seq)) + _field(2, 1, struct.pack("<d", t_s * 1e9))
    state = _field(1, 2, name.encode()) + _field(2, 2, struct.pack("<3d", *pos))
    body = _field(1, 2, envelope) + _field(3, 2, state)
    return _varint(len(body)) + body


def _recording(frames: list[bytes]) -> bytes:
    return b"".join(frames)


def _good_frames(n: int = 12, drift: float = 2000.0) -> list[bytes]:
    return [_frame(i + 1, 0.5 * (i + 1), "chief", (7_000_000.0, drift * i, 0.0)) for i in range(n)]


def test_read_frames_walks_the_measured_layout(tmp_path: Path) -> None:
    """`read_frames` returns sequence, nanosecond time, spacecraft name and position."""
    path = tmp_path / "flight.bin"
    path.write_bytes(_recording(_good_frames()))
    frames = read_frames(path)
    assert [f.seq for f in frames] == list(range(1, 13))
    assert frames[0].time_ns == pytest.approx(0.5e9)
    assert frames[0].states["chief"][0] == pytest.approx(7_000_000.0)


def test_grading_passes_a_flying_world(tmp_path: Path) -> None:
    """A recording with rising times, enough span and a moving spacecraft grades OK."""
    path = tmp_path / "flight.bin"
    path.write_bytes(_recording(_good_frames()))
    result = grade_recording(path, duration_s=6.0)
    assert "12 frames" in result and "moved" in result


def test_grading_refuses_a_frozen_world(tmp_path: Path) -> None:
    """A recording where nothing moves fails as frozen."""
    path = tmp_path / "frozen.bin"
    path.write_bytes(_recording(_good_frames(drift=0.0)))
    with pytest.raises(AssertionError, match="frozen"):
        grade_recording(path)


def test_grading_refuses_time_that_runs_backwards(tmp_path: Path) -> None:
    """A recording whose times are not strictly rising fails."""
    frames = _good_frames()
    frames[3], frames[7] = frames[7], frames[3]
    path = tmp_path / "rewind.bin"
    path.write_bytes(_recording(frames))
    with pytest.raises(AssertionError, match="not strictly rising"):
        grade_recording(path)


def test_grading_refuses_a_window_that_was_never_run(tmp_path: Path) -> None:
    """A recording shorter than the requested duration fails."""
    path = tmp_path / "short.bin"
    path.write_bytes(_recording(_good_frames()))
    with pytest.raises(AssertionError, match="spans"):
        grade_recording(path, duration_s=60.0)


def test_a_truncated_recording_says_so(tmp_path: Path) -> None:
    """A truncated final frame raises ValueError rather than grading as short."""
    path = tmp_path / "half.bin"
    whole = _recording(_good_frames())
    path.write_bytes(whole[:-30])
    with pytest.raises(ValueError, match="truncated"):
        read_frames(path)


def test_apply_recording_orders_the_world_to_write(tmp_path: Path) -> None:
    """`apply_recording` enables headless visualization with the save file set."""
    from bskforge.loader import load_scenario

    config = load_scenario(SCENARIO)
    # The committed scenario does not record.
    assert config.visualization.save_file is None
    out = apply_recording(config, tmp_path / "deep" / "run.bin")
    assert out.is_relative_to(tmp_path)
    viz = config.visualization
    assert viz.enabled and viz.no_display and viz.save_file == str(out)
    assert out.parent.is_dir()


def test_apply_recording_refuses_a_name_the_player_would_not_open() -> None:
    """`apply_recording` rejects file names that are not .bin."""
    from bskforge.loader import load_scenario

    config = load_scenario(SCENARIO)
    with pytest.raises(ValueError, match=r"\.bin"):
        apply_recording(config, "logs/viz/run.dat")


def test_manifest_certifies_the_decoder_generations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manifest records scenario, simulation, run state and renderer identity.

    Renderer identity comes from the file in ORRERY_RENDERER_RECORD; when it is unset or
    unreadable the manifest says ``unknown``.
    """
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))

    # No renderer record: identity is unknown.
    monkeypatch.delenv("ORRERY_RENDERER_RECORD", raising=False)
    side = write_manifest(bin_path, SCENARIO, 20.0, completed=True)
    assert side == manifest_path(bin_path) == tmp_path / "flight.manifest.json"
    m = read_manifest(bin_path)
    assert m["world"]["scenario"] == "chief.toml"
    assert len(m["world"]["scenario_sha256"]) == 64
    assert m["world"]["duration_s"] == 20.0
    assert m["renderer"]["name"] == "unknown"
    assert m["renderer"]["version"] == "unknown"
    assert m["recording"]["completed"] is True
    assert m["recording"]["bytes"] == bin_path.stat().st_size

    # A renderer record is copied into the manifest.
    record = tmp_path / "fleet_chief_renderer.json"
    record.write_text(
        '{"name":"scryer","version":"0.1.0","sha256":"f493094a3cb61e4c",'
        '"commit":"1a2b3c4d5e6f7890","port":5556,"pid":4242}'
    )
    monkeypatch.setenv("ORRERY_RENDERER_RECORD", str(record))
    write_manifest(bin_path, SCENARIO, 20.0, completed=True)
    m = read_manifest(bin_path)
    assert m["renderer"] == {
        "name": "scryer",
        "version": "0.1.0",
        "commit": "1a2b3c4d5e6f",
        "sha256": "f493094a3cb61e4c",
        "note": "the .bin ages with this generator",
    }

    # The models the run pinned are copied with it.
    pinned = {"my_sat": {"library": "mine", "sha256": "ab" * 32}}
    record.write_text(json.dumps({"name": "scryer", "models": pinned}))
    write_manifest(bin_path, SCENARIO, 20.0, completed=True)
    assert read_manifest(bin_path)["renderer"]["models"] == pinned

    # An unreadable record also gives unknown.
    monkeypatch.setenv("ORRERY_RENDERER_RECORD", str(tmp_path / "gone.json"))
    write_manifest(bin_path, SCENARIO, 20.0, completed=True)
    assert read_manifest(bin_path)["renderer"]["name"] == "unknown"


def test_grade_event_demands_the_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The `grade` CLI fails without a manifest and passes with one."""
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))
    assert main(["grade", str(bin_path)]) == 1
    assert "manifest" in capsys.readouterr().err
    write_manifest(bin_path, SCENARIO, None, completed=True)
    assert main(["grade", str(bin_path)]) == 0
    assert "VIZ RECORD OK" in capsys.readouterr().out


def test_grade_event_refuses_a_manifest_saying_incomplete(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The `grade` CLI fails when the manifest says the run did not complete."""
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))
    write_manifest(bin_path, SCENARIO, 6.0, completed=False)
    assert main(["grade", str(bin_path), "--duration", "6"]) == 1
    assert "did not complete" in capsys.readouterr().err


# ----------------------------------------------------------- repair (dropped bodies)


def _writer_holes(frames: list[bytes], every: int) -> tuple[bytes, list[bytes]]:
    """Drop every ``every``-th frame body but keep its length prefix.

    This reproduces Basilisk's headless-camera path, which returns between writing the length
    prefix (``vizInterface.cpp:1295``) and the body (``:1398``).
    """
    out = bytearray()
    survivors: list[bytes] = []
    for idx, frame in enumerate(frames, start=1):
        if idx % every == 0:
            out += _varint(len(frame))
            continue
        out += frame
        survivors.append(frame)
    return bytes(out), survivors


def test_the_writer_hole_breaks_the_classic_walk(tmp_path: Path) -> None:
    """A dropped body behind its length prefix breaks the varint-framed reader."""
    path = tmp_path / "holed.bin"
    holed, _ = _writer_holes(_good_frames(12), every=4)
    path.write_bytes(holed)
    frames, error = _read_classic_frames(holed)
    assert error is not None, "a hole in the recording must break a length-following reader"
    assert len(frames) < 12


def test_repair_restores_a_recording_whose_bodies_the_writer_dropped(tmp_path: Path) -> None:
    """`repair_recording` drops orphan prefixes and keeps every intact frame byte for byte."""
    frames = _good_frames(12)
    holed, survivors = _writer_holes(frames, every=4)
    src = tmp_path / "holed.bin"
    src.write_bytes(holed)

    report = repair_recording(src, tmp_path / "fixed.bin")
    assert report["orphan_prefixes_dropped"] == 3
    assert report["frames"] == 9
    assert report["changed"] is True
    assert (tmp_path / "fixed.bin").read_bytes() == b"".join(survivors)

    fixed = read_frames(tmp_path / "fixed.bin")
    assert [f.seq for f in fixed] == [s for i, s in enumerate(range(1, 13), start=1) if i % 4]
    assert all(b > a for a, b in pairwise(f.time_ns for f in fixed))
    assert fixed[-1].seq == 11  # frame 12 was dropped
    assert fixed[-1].states["chief"][1] == pytest.approx(20_000.0)


def test_repair_of_a_conforming_recording_changes_nothing(tmp_path: Path) -> None:
    """Repairing a valid recording returns identical bytes."""
    src = tmp_path / "healthy.bin"
    src.write_bytes(_recording(_good_frames()))
    report = repair_recording(src, tmp_path / "same.bin")
    assert report["changed"] is False
    assert report["orphan_prefixes_dropped"] == 0
    assert (tmp_path / "same.bin").read_bytes() == src.read_bytes()


def test_repair_event_reports_the_holes_it_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The `repair` CLI reports how many orphan prefixes it dropped."""
    holed, _ = _writer_holes(_good_frames(10), every=5)
    src = tmp_path / "holed.bin"
    src.write_bytes(holed)
    assert main(["repair", str(src), "--out", str(tmp_path / "fixed.bin")]) == 0
    out = capsys.readouterr().out
    assert "VIZ REPAIR OK" in out and "2 orphan length prefixes dropped" in out
