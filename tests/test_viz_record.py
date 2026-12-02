"""The VIZ FLIGHT RECORDER laws, offline: parse, grade, apply, and certify.

The parser reads the layout measured from real yard recordings (module
docstring of ``sim.viz_record``), so these tests build frames in that exact
shape and demand the verdicts the bytes deserve. The full record leg - a
real world, a real renderer - is ``scripts/check_viz_record.sh``'s; nothing
here needs Basilisk's simulation, a socket, or the licensed player.
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from sim.viz_record import (
    apply_recording,
    grade_recording,
    main,
    manifest_path,
    read_frames,
    read_manifest,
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
    """Order is law: a rewound stream is not a recording."""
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
    """Only .bin joins the pairing law between file and decoder."""
    from bskforge.loader import load_scenario

    config = load_scenario(SCENARIO)
    with pytest.raises(ValueError, match=r"\.bin"):
        apply_recording(config, "logs/viz/run.dat")


def test_manifest_certifies_the_decoder_generations(tmp_path: Path) -> None:
    """The sidecar names scenario, world, yard, and the renderer it ages with."""
    bin_path = tmp_path / "flight.bin"
    bin_path.write_bytes(_recording(_good_frames()))
    side = write_manifest(bin_path, SCENARIO, 20.0, completed=True)
    assert side == manifest_path(bin_path) == tmp_path / "flight.manifest.json"
    m = read_manifest(bin_path)
    assert m["world"]["scenario"] == "chief.toml"
    assert len(m["world"]["scenario_sha256"]) == 64
    assert m["world"]["duration_s"] == 20.0
    assert m["renderer"]["the previous renderer"].startswith("2.4.0")  # the renderer pin's line
    assert m["recording"]["completed"] is True
    assert m["recording"]["bytes"] == bin_path.stat().st_size


def test_grade_voice_demands_the_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI refuses an unverified file until its birth certificate arrives."""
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
