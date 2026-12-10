"""The VIZ FLIGHT RECORDER rules, offline: parse, grade, apply, and certify.

The parser reads the layout measured from real orrery recordings (module
docstring of ``sim.viz_record``), so these tests build frames in that exact
shape and demand the verdicts the bytes deserve. The full record run - a
real world, a real renderer - was a live seat's and is retired; nothing here needs
Basilisk's simulation, a socket, or a scene generator installed.
"""

from __future__ import annotations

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
    if wt == 2:  # length-delimited fields carry their size; the others don't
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
    """The parser's contract: sequence, nanosecond time, craft name, position."""
    path = tmp_path / "flight.bin"
    path.write_bytes(_recording(_good_frames()))
    frames = read_frames(path)
    assert [f.seq for f in frames] == list(range(1, 13))
    assert frames[0].time_ns == pytest.approx(0.5e9)
    assert frames[0].states["chief"][0] == pytest.approx(7_000_000.0)


def test_grading_passes_a_flying_world(tmp_path: Path) -> None:
    """Rising times, a real span, a moved craft: the verdict says OK."""
    path = tmp_path / "flight.bin"
    path.write_bytes(_recording(_good_frames()))
    verdict = grade_recording(path, duration_s=6.0)
    assert "12 frames" in verdict and "moved" in verdict


def test_grading_refuses_a_frozen_world(tmp_path: Path) -> None:
    """A world that never moved is a broken recorder, not a still frame."""
    path = tmp_path / "frozen.bin"
    path.write_bytes(_recording(_good_frames(drift=0.0)))
    with pytest.raises(AssertionError, match="frozen"):
        grade_recording(path)


def test_grading_refuses_time_that_runs_backwards(tmp_path: Path) -> None:
    """Order is rule: a rewound stream is not a recording."""
    frames = _good_frames()
    frames[3], frames[7] = frames[7], frames[3]  # a swap is a rewind either way
    path = tmp_path / "rewind.bin"
    path.write_bytes(_recording(frames))
    with pytest.raises(AssertionError, match="not strictly rising"):
        grade_recording(path)


def test_grading_refuses_a_window_that_was_never_run(tmp_path: Path) -> None:
    """The span must cover the ordered window, or the grade says so."""
    path = tmp_path / "short.bin"
    path.write_bytes(_recording(_good_frames()))
    with pytest.raises(AssertionError, match="spans"):
        grade_recording(path, duration_s=60.0)


def test_a_truncated_recording_says_so(tmp_path: Path) -> None:
    """A half-written trailer raises; it never grades as a short flight."""
    path = tmp_path / "half.bin"
    whole = _recording(_good_frames())
    path.write_bytes(whole[:-30])
    with pytest.raises(ValueError, match="truncated"):
        read_frames(path)


def test_apply_recording_orders_the_world_to_write(tmp_path: Path) -> None:
    """The knob lands on the loaded config before the builder reads it."""
    from bskforge.loader import load_scenario

    config = load_scenario(SCENARIO)
    # the committed face records nothing: recording is ordered at the door
    assert config.visualization.save_file is None
    out = apply_recording(config, tmp_path / "deep" / "run.bin")
    assert out.is_relative_to(tmp_path)
    viz = config.visualization
    assert viz.enabled and viz.no_display and viz.save_file == str(out)
    assert out.parent.is_dir()


def test_apply_recording_refuses_a_name_the_player_would_not_open() -> None:
    """Only .bin joins the pairing rule between file and decoder."""
    from bskforge.loader import load_scenario

    config = load_scenario(SCENARIO)
    with pytest.raises(ValueError, match=r"\.bin"):
        apply_recording(config, "logs/viz/run.dat")


def test_manifest_certifies_the_decoder_generations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sidecar names scenario, world, orrery, and the generator it ages with.

    The world cannot see the renderer - it connects a socket - so orrery leaves a
    record where the world can read it, and the manifest copies what the record
    says. With no record the sidecar says `unknown` rather than naming a renderer
    nobody staged: a birth record with a guessed name on it is worse than
    one with a blank.
    """
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))

    # no record in the environment: admitted blank, never a guess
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

    # orrery's record, read back verbatim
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

    # a record that cannot be read is the same admitted blank: the recorder
    # does not fall back to a version it happens to remember
    monkeypatch.setenv("ORRERY_RENDERER_RECORD", str(tmp_path / "gone.json"))
    write_manifest(bin_path, SCENARIO, 20.0, completed=True)
    assert read_manifest(bin_path)["renderer"]["name"] == "unknown"


def test_grade_voice_demands_the_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI refuses an unverified file until its birth record arrives."""
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))
    assert main(["grade", str(bin_path)]) == 1  # no sidecar: an artifact is not complete
    assert "manifest" in capsys.readouterr().err
    write_manifest(bin_path, SCENARIO, None, completed=True)
    assert main(["grade", str(bin_path)]) == 0
    assert "VIZ RECORD OK" in capsys.readouterr().out


def test_grade_voice_refuses_a_manifest_saying_incomplete(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A manifest admitting an unfinished run fails the grade at duration."""
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))
    write_manifest(bin_path, SCENARIO, 6.0, completed=False)
    assert main(["grade", str(bin_path), "--duration", "6"]) == 1
    assert "did not complete" in capsys.readouterr().err


# ----------------------------------------------------------- repair (dropped bodies)


def _writer_holes(frames: list[bytes], every: int) -> tuple[bytes, list[bytes]]:
    """Punch the writer's hole into a recording: announce a message, never write it.

    This is the fault measured on the rendezvous recording, where
    Basilisk's headless-camera path returns between the length prefix
    (``vizInterface.cpp:1295``) and the body write (``:1398``): the file
    keeps a prefix for every skipped frame and loses the payload - holes at
    the render rate plus the run's opening messages, and the player calls
    the result "parsing failed on message".
    """
    out = bytearray()
    survivors: list[bytes] = []
    for idx, frame in enumerate(frames, start=1):
        if idx % every == 0:
            out += _varint(len(frame))  # the prefix survives; the body does not
            continue
        out += frame
        survivors.append(frame)
    return bytes(out), survivors


def test_the_writer_hole_breaks_the_classic_walk(tmp_path: Path) -> None:
    """A body dropped behind its own length prefix desynchronises the stream.

    The record for the repair: the holed recording must NOT teardown clean, or the
    repair below would be curing a symptom nobody has.
    """
    path = tmp_path / "holed.bin"
    holed, _ = _writer_holes(_good_frames(12), every=4)
    path.write_bytes(holed)
    frames, error = _read_classic_frames(holed)
    assert error is not None, "a hole in the tape must break a length-following reader"
    assert len(frames) < 12


def test_repair_restores_a_tape_whose_bodies_the_writer_dropped(tmp_path: Path) -> None:
    """The payloads are intact; only the index lies. Repair is the index fix."""
    frames = _good_frames(12)
    holed, survivors = _writer_holes(frames, every=4)
    src = tmp_path / "holed.bin"
    src.write_bytes(holed)

    report = repair_recording(src, tmp_path / "fixed.bin")
    assert report["orphan_prefixes_dropped"] == 3
    assert report["frames"] == 9
    assert report["changed"] is True
    assert (tmp_path / "fixed.bin").read_bytes() == b"".join(survivors)  # byte for byte

    fixed = read_frames(tmp_path / "fixed.bin")
    assert [f.seq for f in fixed] == [s for i, s in enumerate(range(1, 13), start=1) if i % 4]
    assert all(b > a for a, b in pairwise(f.time_ns for f in fixed))
    assert fixed[-1].seq == 11  # frame 12 was the last hole
    assert fixed[-1].states["chief"][1] == pytest.approx(20_000.0)  # the flight survived


def test_repair_of_a_conforming_tape_changes_nothing(tmp_path: Path) -> None:
    """Healthy in, identical out: the repair is safe to run on anything."""
    src = tmp_path / "healthy.bin"
    src.write_bytes(_recording(_good_frames()))
    report = repair_recording(src, tmp_path / "same.bin")
    assert report["changed"] is False
    assert report["orphan_prefixes_dropped"] == 0
    assert (tmp_path / "same.bin").read_bytes() == src.read_bytes()


def test_repair_voice_reports_the_holes_it_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI names the count: a silent rewrite is not a record."""
    holed, _ = _writer_holes(_good_frames(10), every=5)
    src = tmp_path / "holed.bin"
    src.write_bytes(holed)
    assert main(["repair", str(src), "--out", str(tmp_path / "fixed.bin")]) == 0
    out = capsys.readouterr().out
    assert "VIZ REPAIR OK" in out and "2 orphan length prefixes dropped" in out
