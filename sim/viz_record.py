"""Visualization recordings: Basilisk ``vizInterface`` FILE mode, checked and repaired.

The recording is the protobuf stream scryer replays with ``--replay``. Recording needs
a renderer running, because ``vizInterface`` blocks ``InitializeSimulation`` until one
connects. Each frame is a varint-length-prefixed message holding an envelope {sequence,
sim time ns} and per-vehicle states {name, position}; recordings with cameras also use
an envelope-led layout. Basilisk can drop message bodies but keep their length prefixes
on camera ticks, which ``repair_recording`` removes. Every recording gets a manifest
sidecar with the scenario hash and versions, since a ``.bin`` only decodes with a
matching renderer.

usage:
    uv run python -m sim.viz_record grade logs/viz/<run>.bin [--duration S]
    uv run python -m sim.viz_record repair logs/viz/<run>.bin [--out other.bin]
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import struct
import subprocess
import sys
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # checking a recording does not need bskforge
    from bskforge.schema.root import ScenarioConfig

REPO = Path(__file__).resolve().parents[1]

# Minimum fraction of the requested window the recording must span; edge frames may be missing.
SPAN_FRACTION = 0.8

# Minimum displacement for a vehicle to count as moving.
MOVED_MIN_M = 1.0


# --------------------------------------------------------------------------- apply


def apply_recording(config: ScenarioConfig, path: str | Path) -> Path:
    """Enable headless visualization recording to ``path`` on a loaded scenario config.

    Call before the builder runs. ``path`` must end in ``.bin``.
    """
    out = Path(path)
    if out.suffix != ".bin":
        raise ValueError(
            f"the recorder writes Basilisk's vizInterface stream: {out} must end in .bin"
        )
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
    """One recorded frame: sequence, sim time and vehicle positions."""

    seq: int
    time_ns: float
    states: dict[str, tuple[float, float, float]]  # vehicle name -> position


def _parse_state(buf: bytes, start: int, end: int) -> tuple[str, tuple[float, float, float]] | None:
    """A state submessage: field 1 the vehicle name, field 2 the position."""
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
    """Every frame of a recording; raises ValueError if neither layout parses.

    Envelope-led parsing is used only when classic framing finds far fewer frames,
    so a truncated classic file is reported broken rather than re-parsed.
    """
    buf = Path(path).read_bytes()
    anchors = _envelope_anchors(buf)
    classic, error = _read_classic_frames(buf)
    if error is None and classic and len(classic) * 2 >= max(1, len(anchors)):
        return classic
    if len(anchors) > 2 * len(classic):  # envelope-led layout
        anchored = _read_anchored_frames(buf, anchors)
        if anchored:
            return anchored
    if error is None and classic:
        return classic
    raise ValueError(error or f"{path}: no frames under either measured framing")


def _read_classic_frames(buf: bytes) -> tuple[list[Frame], str | None]:
    """Parse classic framing; returns (frames read, error message or None)."""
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


#: Envelope header leads ``0a <ln> 08`` for 1-, 2- and 3-byte sequence varints.
_ENVELOPE_LEADS = (b"\x0a\x0b\x08", b"\x0a\x0c\x08", b"\x0a\x0d\x08")


def _envelope_anchors(buf: bytes) -> list[int]:
    """Offsets of decodable envelope headers ``0a <ln> 08 <seq varint> 11 <ns double>``."""
    out: list[int] = []
    for pat in _ENVELOPE_LEADS:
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
            except ValueError:
                continue
            if k != tag2:  # the sequence varint must end exactly at the 0x11 tag
                continue
            out.append(p)
    out.sort()
    return [p for j, p in enumerate(out) if j == 0 or p != out[j - 1]]


def _read_anchored_frames(buf: bytes, anchors: list[int]) -> list[Frame]:
    """Parse envelope-led blocks, reading only the envelope and vehicle states."""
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
                    break  # unparseable remainder of the block
        except (ValueError, struct.error, IndexError):
            pass  # trailing bytes end the block; the envelope is already parsed
        if seq >= 0 and time_ns >= 0.0:
            frames.append(Frame(seq=seq, time_ns=time_ns, states=states))
    return frames


# -------------------------------------------------------------------------- repair


def _envelope_lead(buf: bytes, start: int) -> tuple[int, float] | None:
    """(sequence, time_ns) if a complete envelope header starts at ``start``, else None."""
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
    """``(body_start, body_length, sequence, time_ns)`` for a valid record at ``i``, else None.

    An orphan prefix from a dropped body fails the envelope test.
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
    """Rewrite a recording as conforming ``[length][message]`` records, dropping orphan prefixes.

    Kept records are copied byte for byte; a healthy file is unchanged. Raises ValueError
    if the result does not re-parse cleanly. ``destination`` defaults to the source,
    replaced atomically.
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
    """Check frames, rising times, span and motion; returns a summary or raises AssertionError."""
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
                moved = f", spacecraft '{name}' moved {d / 1e3:.1f} km"
    assert moved, "no spacecraft moved: a frozen world is not a recording"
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


def _renderer_stamp() -> dict[str, Any]:
    """Renderer identity from the JSON at ``ORRERY_RENDERER_RECORD``, else ``unknown``.

    The world service writes that file from the render service's identity.
    """
    where = os.environ.get("ORRERY_RENDERER_RECORD", "")
    if where:
        try:
            facts = json.loads(Path(where).read_text())
        except (OSError, ValueError):
            facts = {}
        if isinstance(facts, dict) and facts.get("name"):
            stamp: dict[str, Any] = {
                "name": str(facts["name"]),
                "version": str(facts.get("version", "unknown")),
                "commit": str(facts.get("commit", "unknown"))[:12],
                "sha256": str(facts.get("sha256", "unknown"))[:16],
                "note": "the .bin ages with this generator",
            }
            # Each spacecraft model the run pinned, by name: its library and content hash.
            if isinstance(facts.get("models"), dict) and facts["models"]:
                stamp["models"] = facts["models"]
            return stamp
    return {
        "name": "unknown",
        "version": "unknown",
        "note": "no renderer record: the stack staged no generator for this world",
    }


def manifest_path(recording: Path) -> Path:
    """Manifest path for a recording: ``foo.bin`` -> ``foo.manifest.json``."""
    return recording.with_suffix(".manifest.json")


def write_manifest(
    recording: Path, scenario_path: str | Path, duration_s: float | None, completed: bool
) -> Path:
    """Write the recording's manifest sidecar and return its path."""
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
            "orrery": _git_stamp(),
        },
        "renderer": _renderer_stamp(),
    }
    out = manifest_path(recording)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    return out


def read_manifest(recording: Path) -> dict:
    """The manifest sidecar as a dict; raises OSError when it is missing."""
    return json.loads(manifest_path(recording).read_text())


# ---------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: returns 0 on success, 1 with the fault on stderr."""
    ap = argparse.ArgumentParser(description="grade a scene flight recording by its bytes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("grade", help="verify frames, times, span, and motion")
    g.add_argument("recording", type=Path)
    g.add_argument("--duration", type=float, default=None, help="the run's sim window [s]")
    g.add_argument("--no-manifest", action="store_true", help="skip the sidecar's rules")
    r = sub.add_parser("repair", help="rewrite a recording as conforming records (dropped bodies)")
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
            result = grade_recording(args.recording, args.duration)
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
                f"{m['renderer']['name']} {m['renderer']['version']}, orrery {m['world']['orrery']}"
            )
            if args.duration is not None and not m["recording"]["completed"]:
                print("VIZ RECORD FAIL: the world says its run did not complete", file=sys.stderr)
                return 1
        print(f"VIZ RECORD OK: {result}{side}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
