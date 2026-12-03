"""VIZ FLIGHT RECORDER: the world saves what it was, for a the previous renderer replay.

The recorder is the Basilisk ``vizInterface`` module in FILE mode - the
world writes the very protobuf stream the the previous renderer player replays. bskforge
already plumbs it (``[visualization].save_file`` reaches
``vizSupport.enableUnityVisualization``); this module adds the yard's law:
the manifest sidecar, and a parser that grades a recording by its BYTES.

Three laws, each probed on this yard's wheels (2026-12-02), not remembered
from documentation:

1. **A recording world needs a renderer.** ``vizInterface`` blocks
   ``InitializeSimulation`` until the the previous renderer handshake lands - even when
   nobody will watch. With ``saveFile`` set and the socket refused the
   world hangs forever; a silent TCP acceptor is refused too, and a bare
   ZMQ ``PULL`` as well - the wait is for the application's greeting, not
   for the transport. So the renderer is RECORDING EQUIPMENT: the bench
   boots it first, and the patience build in ``the renderer pin`` waits for the
   world in return. (An unrecorded ``[visualization]`` world, like the
   perpetual fleet's, needs no renderer: it never opens the socket.)

2. **The file is graded by bytes, never by hope.** A frame is a
   varint-length-prefixed protobuf message (measured layout, field by
   field): field 1 is an envelope submessage {varint sequence, double sim
   time in NANOSECONDS}, field 3 repeats per-vehicle states whose field 1
   is the craft name and field 2 three little-endian doubles (position).
   The verdict: frames > 0, times strictly rising, the span covers the
   window, and at least one craft's position MOVED. "The player opened
   it" is a demo, not a witness.

   A second framing was MEASURED the same night, on instrumented files
   (a craft recording with a registered camera and plumes): the classic
   varint walk dies at byte 1519 there, and the stream instead reveals
   itself as envelope-LED blocks - every state frame announces itself
   with the envelope header {field 1, len 11-13, tag 08 seq.. 11 <ns
   double>}, whatever settings ballast the instruments added around it.
   So ``read_frames`` tries the classic framing first and falls back to
   counting envelopes; whichever reading sees the tape, the verdict
   stays the same arithmetic - and a file that argues with BOTH readings
   is called broken, which is the whole point of the parser.

   A THIRD framing fault was measured on 2026-12-03, and it is not a
   framing at all but a HOLE: Basilisk's file writer drops message BODIES
   while leaving their length prefixes behind. ``vizInterface.cpp:1295``
   writes a message's varint length, the headless camera path then takes a
   shortcut at ``:1386-1394`` (it pings the renderer and returns), and the
   body write at ``:1398`` never happens. So every camera render tick - and
   the first 11 messages of the run, whatever the camera does - leaves an
   orphan prefix pointing at a payload that was never written. On the
   rendezvous tape the census said it exactly: 706 orphan prefixes, 695 of
   them spaced 5.00 s apart, the camera's render rate, and 695 matching
   0.2 s gaps in the recorded times. Such a file is unopenable by ANY
   length-following reader, the previous renderer included - which is why the player says
   "parsing failed on message" on a world whose only crime was carrying a
   camera. The payloads themselves are intact, so ``repair_recording``
   below stitches the stream back together.

3. **A ``.bin`` ages with its decoder.** (``the renderer pin``'s skew lesson,
   third telling.) A recording speaks only to the the previous renderer generation that
   matches the Basilisk stream that wrote it, so every file lands with a
   manifest sidecar - scenario hash, Basilisk and the previous renderer versions, yard
   stamp, sim window. A file without its birth certificate is a
   decryption candidate, not an artifact.

usage (the verdict voice):
    uv run python -m sim.viz_record grade logs/viz/<run>.bin [--duration S]
    uv run python -m sim.viz_record repair logs/viz/<run>.bin [--out other.bin]
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import struct
import subprocess
import sys
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # the recorder's stage is bskforge's; the grade voice needs neither
    from bskforge.schema.root import ScenarioConfig

REPO = Path(__file__).resolve().parents[1]
SCENE_LOCK = REPO / "the renderer pin"

# the span the recording must cover of the requested window: the first
# frame lands one tick AFTER init and the last may precede the stop, so a
# small edge is physics, not a fault - half a tick of slack per side is
# plenty for any scenario's dt, and 20% stays comfortably honest.
SPAN_FRACTION = 0.8

# a "moved" verdict needs more than float dust: one metre over the window
# is below every real orbit's motion by orders and above a stuck craft's
# by the same.
MOVED_MIN_M = 1.0


# --------------------------------------------------------------------------- apply


def apply_recording(config: ScenarioConfig, path: str | Path) -> Path:
    """Order any scenario config to record its the previous renderer stream to ``path``.

    Recording forces the module on and headless: the point is the file,
    not a window. Callers apply this to the loaded config BEFORE the
    builder runs (both the single-vehicle and fleet doors of
    ``sim.forge_scenario`` do), so no TOML needs a recording stanza and a
    scenario's committed face stays un-recorded.
    """
    out = Path(path)
    if out.suffix != ".bin":
        raise ValueError(f"the recorder speaks the previous renderer's file format: {out} must end in .bin")
    out.parent.mkdir(parents=True, exist_ok=True)
    viz = config.visualization
    viz.enabled = True
    viz.no_display = True
    viz.save_file = str(out)
    return out


# ------------------------------------------------------------------------- parser


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7


@dataclass
class Frame:
    """One recorded tick: what it is, when it was, and the states it carried."""

    seq: int
    time_ns: float
    states: dict[str, tuple[float, float, float]]  # craft name -> position


def _parse_state(buf: bytes, start: int, end: int) -> tuple[str, tuple[float, float, float]] | None:
    """A state submessage: field 1 the craft name, field 2 the position."""
    name = ""
    pos: tuple[float, float, float] | None = None
    i = start
    while i < end:
        key, i = _varint(buf, i)
        field, wt = key >> 3, key & 7
        if wt == 2:
            ln, i = _varint(buf, i)
            if i + ln > end:
                raise ValueError("state field runs past its frame")
            if field == 1:
                name = buf[i : i + ln].decode("utf-8", "replace")
            elif field == 2 and ln == 24:
                pos = struct.unpack_from("<3d", buf, i)
            i += ln
        elif wt == 0:
            _, i = _varint(buf, i)
        elif wt == 1:
            i += 8
        elif wt == 5:
            i += 4
        else:
            raise ValueError(f"state field {field} has wire type {wt}: unknown framing")
    if name and pos is not None:
        return name, pos
    return None


def _parse_envelope(buf: bytes, start: int, end: int) -> tuple[int, float]:
    """The envelope submessage: field 1 sequence, field 2 sim time [ns]."""
    seq, time_ns = -1, -1.0
    i = start
    while i < end:
        key, i = _varint(buf, i)
        field, wt = key >> 3, key & 7
        if wt == 0:
            seq, i = _varint(buf, i)
        elif wt == 1:
            (time_ns,) = struct.unpack_from("<d", buf, i)
            i += 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            i += ln
        elif wt == 5:
            i += 4
        else:
            raise ValueError(f"envelope field {field} has wire type {wt}: unknown framing")
    return seq, time_ns


def read_frames(path: str | Path) -> list[Frame]:
    """Every frame of a recording, by the measured layout (module docstring).

    Tries the classic varint framing, falls back to envelope-led blocks
    (law 2's second measured face) ONLY when the classic walk saw almost
    nothing - a truncated classic file is broken, not re-framed, and the
    fallback must not launder it. Raises ValueError when the stream is
    neither: a half-written trailer stays a broken recording, which is
    the parser's whole job.
    """
    buf = Path(path).read_bytes()
    anchors = _envelope_anchors(buf)
    classic, error = _read_classic_frames(buf)
    if error is None and classic and len(classic) * 2 >= max(1, len(anchors)):
        return classic
    if len(anchors) > 2 * len(classic):  # a DIFFERENT framing, not a broken file
        anchored = _read_anchored_frames(buf, anchors)
        if anchored:
            return anchored
    if error is None and classic:
        return classic
    raise ValueError(error or f"{path}: no frames under either measured framing")


def _read_classic_frames(buf: bytes) -> tuple[list[Frame], str | None]:
    """The classic walk, but the partial read survives a mid-file fault.

    Returns (frames, error): error is None on a clean sweep, else the
    fault message - the caller decides whether that fault means a broken
    classic file or merely a file in the OTHER measured framing.
    """
    frames: list[Frame] = []
    try:
        _classic_walk(buf, frames)
    except ValueError as err:
        return frames, str(err)
    return frames, None


def _classic_walk(buf: bytes, frames: list[Frame]) -> None:
    i = 0
    while i < len(buf):
        ln, i = _varint(buf, i)
        if i + ln > len(buf):
            raise ValueError(f"truncated frame at byte {i}: claims {ln}, have {len(buf) - i}")
        seq, time_ns = -1, -1.0
        states: dict[str, tuple[float, float, float]] = {}
        j = i
        end = i + ln
        while j < end:
            key, j = _varint(buf, j)
            field, wt = key >> 3, key & 7
            if wt == 2:
                flen, j = _varint(buf, j)
                if j + flen > end:
                    raise ValueError(f"frame field runs past its length at byte {j}")
                if field == 1:
                    seq, time_ns = _parse_envelope(buf, j, j + flen)
                elif field == 3:
                    state = _parse_state(buf, j, j + flen)
                    if state is not None:
                        states[state[0]] = state[1]
                j += flen
            elif wt == 0:
                _, j = _varint(buf, j)
            elif wt == 1:
                j += 8
            elif wt == 5:
                j += 4
            else:
                raise ValueError(f"frame field {field} has wire type {wt}: unknown framing")
        if seq < 0 or time_ns < 0.0:
            raise ValueError(f"frame at byte {i} carries no sequence or time")
        frames.append(Frame(seq=seq, time_ns=time_ns, states=states))
        i = end


def _envelope_anchors(buf: bytes) -> list[int]:
    """Offsets where a state envelope header begins (law 2's second face).

    The header: ``0a <ln> 08 <seq varint> 11 <8-byte ns double>`` with
    ln = 10 + the sequence's width. Candidates are found by byte pattern,
    but a candidate is only an anchor when the WHOLE header decodes -
    noise that merely resembles 0a 0b 08 does not get to call itself a
    frame.
    """
    out: list[int] = []
    for pat in (b"\x0a\x0b\x08", b"\x0a\x0c\x08", b"\x0a\x0d\x08"):
        start = 0
        while True:
            p = buf.find(pat, start)
            if p < 0:
                break
            start = p + 1
            nseq = pat[1] - 10  # the sequence varint is 1, 2, or 3 bytes
            tag2 = p + 3 + nseq
            if tag2 >= len(buf) or buf[tag2] != 0x11 or tag2 + 9 > len(buf):
                continue
            try:
                _, k = _varint(buf, p + 3)
            except Exception:
                continue
            if k != tag2:  # the sequence varint must END exactly at the 11
                continue
            out.append(p)
    out.sort()
    return [p for j, p in enumerate(out) if j == 0 or p != out[j - 1]]


def _read_anchored_frames(buf: bytes, anchors: list[int]) -> list[Frame]:
    """Envelope-led blocks: the envelope leads, instrument settings are ballast."""
    frames: list[Frame] = []
    for idx, p in enumerate(anchors):
        ln, k = _varint(buf, p + 1)
        seq, time_ns = _parse_envelope(buf, k, k + ln)
        end = anchors[idx + 1] if idx + 1 < len(anchors) else len(buf)
        states: dict[str, tuple[float, float, float]] = {}
        j = k + ln
        try:
            while j < end:
                key, j2 = _varint(buf, j)
                field, wt = key >> 3, key & 7
                if wt == 2:
                    flen, j2 = _varint(buf, j2)
                    if j2 + flen > end:
                        break
                    if field == 3:
                        state = _parse_state(buf, j2, j2 + flen)
                        if state is not None:
                            states[state[0]] = state[1]
                    j = j2 + flen
                elif wt == 0:
                    _, j = _varint(buf, j2)
                elif wt == 1:
                    j = j2 + 8
                elif wt == 5:
                    j = j2 + 4
                else:
                    break  # settings ballast or the next block's header: states are read
        except Exception:
            pass  # trailing junk ends the block; the envelope is already banked
        if seq >= 0 and time_ns >= 0.0:
            frames.append(Frame(seq=seq, time_ns=time_ns, states=states))
    return frames


# -------------------------------------------------------------------------- repair

_ENVELOPE_LEADS = (b"\x0a\x0b\x08", b"\x0a\x0c\x08", b"\x0a\x0d\x08")


def _envelope_lead(buf: bytes, start: int) -> tuple[int, float] | None:
    """A record payload's right to exist: a state envelope led by field 1.

    The signature is ``0a <ln> 08 <seq varint> 11 <ns double>`` and the
    declared submessage length must cover exactly that sequence and that
    double. Noise which merely resembles the header is refused - the whole
    thing has to decode and end precisely where the envelope ends.
    """
    if not any(buf.startswith(sig, start) for sig in _ENVELOPE_LEADS):
        return None
    try:
        ln, k = _varint(buf, start + 1)
        _, k = _varint(buf, k)  # the envelope's own field-1 key
        seq, k = _varint(buf, k)  # the sequence
        if buf[k] != 0x11:  # field 2 must be the fixed64 sim time
            return None
        (time_ns,) = struct.unpack_from("<d", buf, k + 1)
        if ln != k + 7 - start:  # key + length + sequence + the 8-byte double
            return None
    except (ValueError, struct.error, IndexError):
        return None
    return seq, time_ns


def _record_at(buf: bytes, i: int) -> tuple[int, int, int, float] | None:
    """The conforming record whose length prefix starts at ``i``, if any.

    ``(body_start, body_length, sequence, time_ns)`` when the declared
    payload is in bounds and leads with a state envelope. A dropped body
    leaves an orphan prefix: it declares a length, has no payload, and the
    bytes it points at belong to the NEXT record - which is exactly why
    the envelope test, not the length, is what tells a hole from a frame.
    """
    try:
        ln, body = _varint(buf, i)
    except ValueError:
        return None
    if ln <= 0 or body + ln > len(buf):
        return None
    env = _envelope_lead(buf, body)
    if env is None:
        return None
    return body, ln, env[0], env[1]


def repair_recording(source: str | Path, destination: str | Path | None = None) -> dict:
    """Rewrite a recording as strictly conforming ``[length][message]`` records.

    A tape whose bodies were dropped by the writer's headless-camera path
    (law 2's third fault) still holds every message it ever wrote - only
    the index to them lies. So the repair reads forward from each length
    prefix and keeps a record when its payload LEADS with a state envelope
    whose sequence and time both advance; a prefix whose payload is absent
    fails that test and is dropped along with the lie it told. Nothing is
    rewritten, re-encoded, or invented: kept records are copied byte for
    byte, so the repaired file carries the same states, the same plume
    bytes, the same camera config as the tape it came from.

    A healthy tape is a no-op - the walk keeps every record and drops no
    prefix, so the repair is safe to run on anything. The verdict is only
    paid out after the repaired bytes are re-read by the classic walk: a
    repair that still does not sweep clean is a failure, not a file.

    ``destination`` defaults to the source (repaired in place, atomically).
    """
    src = Path(source)
    dst = src if destination is None else Path(destination)
    buf = src.read_bytes()
    out = bytearray()
    i = orphans = kept = 0
    last_seq, last_t = -1, -1.0
    while i < len(buf):
        rec = _record_at(buf, i)
        if rec is not None and rec[2] > last_seq and rec[3] > last_t:
            body, ln, last_seq, last_t = rec
            out += buf[i : body + ln]
            kept += 1
            i = body + ln
            continue
        try:
            _, nxt = _varint(buf, i)
        except ValueError:
            break
        if nxt <= i:
            break
        i = nxt
        orphans += 1
    tail = len(buf) - i
    repaired = bytes(out)
    frames, error = _read_classic_frames(repaired)
    if error is not None or len(frames) != kept:
        raise ValueError(
            f"{src}: repair failed ({len(frames)} of {kept} records sweep clean): {error}"
        )
    if not frames:
        raise ValueError(f"{src}: repair found no conforming records at all")
    if dst == src:
        tmp = dst.with_suffix(dst.suffix + ".repairing")
        tmp.write_bytes(repaired)
        tmp.replace(dst)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(repaired)
    return {
        "bytes_in": len(buf),
        "bytes_out": len(repaired),
        "frames": kept,
        "orphan_prefixes_dropped": orphans,
        "tail_bytes_dropped": tail,
        "changed": len(buf) != len(repaired) or orphans > 0 or tail > 0,
    }


def grade_recording(path: str | Path, duration_s: float | None = None) -> str:
    """The verdict, in one honest sentence; raises AssertionError with the fault."""
    frames = read_frames(path)
    assert frames, f"{path}: no frames at all"
    times = [f.time_ns / 1e9 for f in frames]
    assert all(b > a for a, b in pairwise(times)), "sim time is not strictly rising"
    span = times[-1] - times[0]
    if duration_s is not None:
        assert span >= SPAN_FRACTION * duration_s, (
            f"recording spans {span:.1f} s of a {duration_s:.1f} s window"
        )
    moved = ""
    first = next((f for f in frames if f.states), None)
    last = next((f for f in reversed(frames) if f.states), None)
    if first and last and first is not last:
        for name, r0 in first.states.items():
            r1 = last.states.get(name)
            if r1 is None:
                continue
            d = sum((a - b) ** 2 for a, b in zip(r0, r1, strict=True)) ** 0.5
            if d > MOVED_MIN_M:
                moved = f", craft '{name}' moved {d / 1e3:.1f} km"
    assert moved, "no craft moved: a frozen world is not a recording"
    return (
        f"{len(frames)} frames, sim time {times[0]:.2f}..{times[-1]:.2f} s"
        f" (span {span:.1f} s){moved}"
    )


# ------------------------------------------------------------------------ manifest


def _git_stamp() -> str:
    try:
        stamp = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(REPO), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return stamp + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _the previous renderer_version() -> str:
    """The version line of the renderer pin - the decoder this file ages with."""
    try:
        for line in SCENE_LOCK.read_text().splitlines():
            if line.startswith("version"):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "unknown"


def manifest_path(recording: Path) -> Path:
    """The sidecar's name is a rule, not a choice: ``foo.bin`` -> ``foo.manifest.json``."""
    return recording.with_suffix(".manifest.json")


def write_manifest(
    recording: Path, scenario_path: str | Path, duration_s: float | None, completed: bool
) -> Path:
    """Stamp the recording's birth certificate; the file without one is a riddle."""
    from Basilisk import __version__ as bsk_version

    scenario = Path(scenario_path)
    payload = {
        "recording": {
            "file": recording.name,
            "bytes": recording.stat().st_size if recording.is_file() else 0,
            "created_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "completed": completed,
        },
        "world": {
            "scenario": scenario.name,
            "scenario_sha256": hashlib.sha256(scenario.read_bytes()).hexdigest(),
            "duration_s": duration_s,
            "basilisk": bsk_version,
            "yard": _git_stamp(),
        },
        "renderer": {"the previous renderer": _the previous renderer_version(), "note": "the .bin ages with this decoder"},
    }
    out = manifest_path(recording)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    return out


def read_manifest(recording: Path) -> dict:
    """The sidecar as data; raises OSError when the certificate is absent."""
    return json.loads(manifest_path(recording).read_text())


# ---------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    """The verdict voice: 0 with the honest sentence, 1 naming the fault on stderr."""
    ap = argparse.ArgumentParser(description="grade a the previous renderer flight recording by its bytes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("grade", help="verify frames, times, span, and motion")
    g.add_argument("recording", type=Path)
    g.add_argument("--duration", type=float, default=None, help="the run's sim window [s]")
    g.add_argument("--no-manifest", action="store_true", help="skip the sidecar's laws")
    r = sub.add_parser("repair", help="rewrite a tape as conforming records (dropped bodies)")
    r.add_argument("recording", type=Path)
    r.add_argument("--out", type=Path, default=None, help="where to write it (default: in place)")
    args = ap.parse_args(argv)

    if args.cmd == "repair":
        try:
            report = repair_recording(args.recording, args.out)
        except (ValueError, OSError) as exc:
            print(f"VIZ REPAIR FAIL: {exc}", file=sys.stderr)
            return 1
        dest = Path(args.recording) if args.out is None else args.out
        if not report["changed"]:
            print(
                f"VIZ REPAIR: {args.recording} was already conforming ({report['frames']} records)"
            )
            return 0
        print(
            f"VIZ REPAIR OK: {report['frames']} records kept, "
            f"{report['orphan_prefixes_dropped']} orphan length prefixes dropped, "
            f"{report['bytes_in']} -> {report['bytes_out']} bytes -> {dest}"
        )
        return 0

    if args.cmd == "grade":
        try:
            verdict = grade_recording(args.recording, args.duration)
        except (AssertionError, ValueError, OSError) as exc:
            print(f"VIZ RECORD FAIL: {exc}", file=sys.stderr)
            return 1
        side = ""
        if not args.no_manifest:
            try:
                m = read_manifest(args.recording)
            except (OSError, json.JSONDecodeError) as exc:
                print(f"VIZ RECORD FAIL: manifest: {exc}", file=sys.stderr)
                return 1
            side = (
                f"; manifest basilisk {m['world']['basilisk']}, "
                f"the previous renderer {m['renderer']['the previous renderer']}, yard {m['world']['yard']}"
            )
            if args.duration is not None and not m["recording"]["completed"]:
                print("VIZ RECORD FAIL: the world says its run did not complete", file=sys.stderr)
                return 1
        print(f"VIZ RECORD OK: {verdict}{side}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
