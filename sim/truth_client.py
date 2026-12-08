"""Operator reader for the TRUTH wire: framing total, silence named.

Why this exists (the truth-wire-host audit of 2026-12-01): the owner asked how
close the twins were and the instrument failed him - the gateway's log said
frames flowing while an ad-hoc host reader got a "10-byte handshake" and
nothing else. Two causes, both fixed here and in ``sim/truth_gateway.py``:
the gateway could hand a slow peer a MID-FRAME truncation (stream framing
is now total: a peer whose buffer fills is dropped, not desynchronized),
and no framing-correct reader existed IN THE TREE - a one-off script that
read one segment and parsed it as a frame was never going to end well.

The laws this module keeps:

* Framing is total. ``[id][reserved][u16 BE length][payload]`` arrives
  whole or the reader keeps waiting; a partial frame is never returned,
  because a truncated header is exactly the bug this rung retired.
* The two wires stay separate. This socket is the host's debug view of
  truth - operators fly COSMOS telemetry; this tool exists because "how
  close are they" deserves one honest command, and this file is where the
  host's privilege is written down rather than smuggled in a heredoc.
* Silence is information. Zero frames comes back NAMING a suspect - the
  gate's own frame (id 3) says whether the contact door is shut, connect
  refused says the world is down, and a timeout with nothing says which
  port went quiet. Never a bare traceback.
"""

from __future__ import annotations

import argparse
import math
import socket
import struct
import sys
import time
from dataclasses import dataclass

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_GATE_PACKET_ID,
    TRUTH_PACKET_ID,
)
from sim.eds_link import _lib, entry
from sim.fleet import ports, scenario_vehicles
from sim.truth_gateway import GATE_FMT

_HEADER = struct.Struct(">BBH")


class TruthClientError(RuntimeError):
    """Refusal that names its suspect: connect, silence, or bad framing."""


@dataclass(frozen=True)
class Frame:
    """One whole truth-stream frame: the id byte and its complete payload."""

    packet_id: int
    payload: bytes


@dataclass(frozen=True)
class TruthRow:
    """A decoded ``BSK_LINK/TruthState`` - the world's own books."""

    sim_time_s: float
    r_bn_n: tuple[float, float, float]
    v_bn_n: tuple[float, float, float]
    sigma_bn: tuple[float, float, float, float]
    omega_bn_b: tuple[float, float, float]


def read_frames(sock: socket.socket, want: int, timeout_s: float) -> list[Frame]:
    """Frame-align ``want`` frames off a streaming socket, or raise.

    TCP is a stream: one recv() can return half a frame or a frame and a
    half. This loop is the cure the ad-hoc readers lacked - it buffers,
    parses the u16 length, and releases a Frame ONLY once the whole
    payload is in hand. Raises TruthClientError on timeout, naming the
    count collected and whether a gate frame was seen (the door-shut
    reading), so the operator learns something even from silence.
    """
    frames: list[Frame] = []
    gate_seen: dict[str, object] | None = None
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while len(_truth(frames)) < want and time.monotonic() < deadline:
        try:
            chunk = sock.recv(65536)
        except TimeoutError as exc:
            raise _silence_error(frames, gate_seen, want, timeout_s) from exc
        except OSError as exc:
            raise TruthClientError(f"read failed mid-stream: {exc}") from exc
        if not chunk:
            raise _silence_error(frames, gate_seen, want, timeout_s)
        buf += chunk
        while len(buf) >= _HEADER.size:
            packet_id, _reserved, length = _HEADER.unpack(buf[: _HEADER.size])
            if len(buf) < _HEADER.size + length:
                break  # framing is total: the payload comes whole or not yet
            payload = bytes(buf[_HEADER.size : _HEADER.size + length])
            del buf[: _HEADER.size + length]
            if packet_id == TRUTH_GATE_PACKET_ID:
                gate_seen = decode_gate(payload)
                continue  # the gate speaks about the wire, not over it
            frames.append(Frame(packet_id=packet_id, payload=payload))
            if packet_id == TRUTH_PACKET_ID and len(_truth(frames)) >= want:
                break
    if len(_truth(frames)) < want:
        raise _silence_error(frames, gate_seen, want, timeout_s)
    return frames


def _truth(frames: list[Frame]) -> list[Frame]:
    return [f for f in frames if f.packet_id == TRUTH_PACKET_ID]


def _silence_error(
    frames: list[Frame], gate: dict[str, object] | None, want: int, timeout_s: float
) -> TruthClientError:
    have = len(_truth(frames))
    named = f"got {have}/{want} truth frames in {timeout_s:.0f} s;"
    if gate is not None:
        named += (
            f" the gate reports force_linked={gate['force_linked']} "
            f"last_visible={gate['last_visible']} (rows_seen={gate['rows_seen']}, "
            f"dropped_at_closed_gate={gate['frames_dropped']}) - if the door is "
            "shut, truth opens only with contact (yard benches boot with "
            "ORRERY_LINK_GATE=force-link)"
        )
    elif have == 0:
        named += (
            " no gate frame either: the world is up but quiet, or this port is "
            "not the vehicle you meant (check 'bash scripts/fleet.sh status')"
        )
    else:
        named += " the stream stalled mid-count (a gateway that drops says so; check its log)"
    return TruthClientError(named)


def connect(host: str, port: int, timeout_s: float) -> socket.socket:
    """Open the truth TCP socket, or refuse naming what to check first."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        sock.connect((host, port))
    except (ConnectionRefusedError, OSError) as exc:
        sock.close()
        raise TruthClientError(
            f"cannot reach the truth wire at {host}:{port} ({exc}): is the fleet up "
            "('bash scripts/fleet.sh status'), and is that port published to this host?"
        ) from exc
    return sock


def decode_truth(payload: bytes) -> TruthRow:
    """Decode a ``BSK_LINK/TruthState`` payload through the EDS, not by hand."""
    lib = _lib()
    obj = entry("BSK_LINK/TruthState")(lib.PackedObject(payload))
    return TruthRow(
        sim_time_s=obj["SimTimeS"](),
        r_bn_n=tuple(obj["r_BN_N"][i]() for i in range(3)),
        v_bn_n=tuple(obj["v_BN_N"][i]() for i in range(3)),
        sigma_bn=tuple(obj["sigma_BN"][i]() for i in range(4)),
        omega_bn_b=tuple(obj["omega_BN_B"][i]() for i in range(3)),
    )


def decode_gate(payload: bytes) -> dict[str, object]:
    """Decode the gateway's own GateState frame (GATE_FMT, pinned by test)."""
    force, source, visible, verdict_t, rows, dropped = struct.unpack(GATE_FMT, payload)
    return {
        "force_linked": bool(force),
        "source": source,
        "last_visible": bool(visible),
        "verdict_sim_time_s": verdict_t,
        "rows_seen": rows,
        "frames_dropped": dropped,
    }


def separation(a: TruthRow, b: TruthRow) -> dict[str, float]:
    """Range and range-rate between two rows at the SAME sim instant.

    Frame-matching is the whole law: two truth rows from different ticks
    are not a separation, they are a story about two moments (one frame
    of skew at GEO rates is tens of kilometers of fiction).
    """
    dr = tuple(b.r_bn_n[i] - a.r_bn_n[i] for i in range(3))
    dv = tuple(b.v_bn_n[i] - a.v_bn_n[i] for i in range(3))
    rng = math.sqrt(sum(d * d for d in dr))
    if rng == 0.0:
        rel = math.sqrt(sum(v * v for v in dv))
        return {"rng_m": 0.0, "radial_mps": 0.0, "rel_speed_mps": rel}
    radial = sum(dv[i] * dr[i] for i in range(3)) / rng
    return {
        "rng_m": rng,
        "radial_mps": radial,
        "rel_speed_mps": math.sqrt(sum(v * v for v in dv)),
    }


def _vehicle_instance(scenario: str, name: str) -> int:
    fleet = scenario_vehicles(scenario)
    for vehicle in fleet:
        if vehicle.name == name:
            return vehicle.instance
    names = ", ".join(v.name for v in fleet) or "(none)"
    raise TruthClientError(f"{scenario!r} has no vehicle {name!r}; it has: {names}")


def _print_row(name: str, row: TruthRow) -> None:
    speed = math.sqrt(sum(v * v for v in row.v_bn_n))
    omega = math.sqrt(sum(w * w for w in row.omega_bn_b))
    print(
        f"{name:>8} t={row.sim_time_s:9.2f}s  r=[{row.r_bn_n[0]:14.4f} "
        f"{row.r_bn_n[1]:11.4f} {row.r_bn_n[2]:11.4f}] m  |v|={speed:.6f} m/s  "
        f"|omega|={omega:.3e} rad/s"
    )


def main(argv: list[str] | None = None) -> int:
    """One command for the recurring question: what does the world say now."""
    parser = argparse.ArgumentParser(
        prog="python -m sim.truth_client",
        description="read the TRUTH wire (host debug): rows, or paired separation",
    )
    parser.add_argument("--scenario", default="sim/scenarios/twin_ops.toml")
    parser.add_argument("--vehicle", default="chief")
    parser.add_argument(
        "--peer",
        default=None,
        help="second vehicle: pair frames by sim instant and print separations",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--n", type=int, default=3, help="truth frames per vehicle")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    try:
        inst = _vehicle_instance(args.scenario, args.vehicle)
        sock = connect(args.host, ports(inst).truth_tcp, args.timeout)
        # BOTH sessions open before either is drained. The old order read the
        # chief to completion and only then dialled the peer, so the peer's
        # window started strictly after the chief's last consumed frame: at the
        # plant's 1 Hz truth tick the two windows shared no instant for ANY
        # --n (measured: chief t=19..23, peer t=24..28, twice, with the peer's
        # feed alive throughout - `docker logs orrery-truth-deputy` reported
        # frames=1004 dropped_closed_gate=0). Kernel buffering holds the peer's
        # stream while the chief drains, so both windows cover the same world.
        psock = None
        if args.peer is not None:
            peer_inst = _vehicle_instance(args.scenario, args.peer)
            psock = connect(args.host, ports(peer_inst).truth_tcp, args.timeout)
        try:
            # drained while both are still open, so both windows are the same window
            frames = read_frames(sock, args.n, args.timeout)
            if psock is not None:
                pframes = read_frames(psock, args.n, args.timeout)
            else:
                pframes = []
        finally:
            sock.close()
            if psock is not None:
                psock.close()
        rows = [decode_truth(f.payload) for f in frames if f.packet_id == TRUTH_PACKET_ID]
        for row in rows:
            _print_row(args.vehicle, row)
        for frame in frames:
            if frame.packet_id == TRUTH_CONTACT_PACKET_ID:
                print(f"{args.vehicle:>8} (contact frames ride too; id={frame.packet_id})")
                break
        if args.peer is None:
            return 0

        prows = [decode_truth(f.payload) for f in pframes if f.packet_id == TRUTH_PACKET_ID]
        for row in prows:
            _print_row(args.peer, row)
        by_time = {row.sim_time_s: row for row in prows}
        paired = [(row, by_time[row.sim_time_s]) for row in rows if row.sim_time_s in by_time]
        if not paired:
            # No widening advice here on purpose: with both windows open on the
            # same live plant a shared tick either exists or the feeds are
            # genuinely not the same world, and a bigger --n would only pair
            # rows from different ticks - the fiction separation() refuses.
            print(
                f"no identical sim instants between {args.vehicle} and {args.peer} "
                "while both feeds were open on the same window"
            )
            return 1
        seps = []
        for a, b in paired:
            s = separation(a, b)
            seps.append(s["rng_m"])
            print(
                f"{args.vehicle}<->{args.peer} t={a.sim_time_s:9.2f}s  "
                f"sep={s['rng_m']:10.3f} m  radial={s['radial_mps']:+.6f} m/s  "
                f"rel={s['rel_speed_mps']:.6f} m/s"
            )
        seps.sort()
        median = seps[len(seps) // 2]
        print(f"MEDIAN SEPARATION {args.vehicle}<->{args.peer}: {median:.3f} m")
        return 0
    except TruthClientError as refusal:
        print(f"TRUTH READ REFUSED: {refusal}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
