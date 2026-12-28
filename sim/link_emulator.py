"""Ground link emulator: one spacecraft's space link between COSMOS and its flight computer.

Listens on the vehicle's ground ports (downlink 5050+2N, uplink 5051+2N, CFDP 5060 or
5300+N), dials gs_tcp's and cf_tcp's radio ports on the flight computer, and passes whole
CCSDS frames and CFDP PDUs only while their direction is open. A closed direction drops
them. When the world's access row names a downlink rate (the link's rate steps at this
margin), the downlink carries at most that many bits per simulated second: frames wait in
a transmitter buffer of ``TX_BUFFER_BYTES``, a telemetry frame that finds it full is
dropped, and a CFDP PDU always waits, since CF paces its own output. Frames still waiting
when the downlink closes are dropped.

The emulator is the ground station: it numbers every uplink frame with the vehicle's ground
command count (``sim/gcc_link.py``), whichever client sent it, and sends ``GS_TCP_RESYNC``
under the next count when the world orders a resync. Each Finished PDU that passes is
logged with its transaction and file, and the station keeps every file it receives
(``sim/cfdp_archive.py``). The world's access result arrives once per tick on the truth
channel, after the world's link order: the instructor's link mode, whether the run is
paused and the instructor's delay override. Frames between two ticks take the state of the
earlier one. While the run is paused, ground bytes wait unread in their sockets and pass in
order on resume, so a held spacecraft executes nothing.

Every frame and PDU that passes is in flight for the one-way delay: the access row's light
time, or the instructor's fixed delay or scale. It is stamped to arrive at the sender's sim
time plus the delay, never before the frame ahead of it in its direction, and is released
on the first tick whose sim time reaches that; frames already in flight arrive whatever the
link does meanwhile. The downlink order is open check, transmitter buffer, then flight.

A command lands only on the world's landing order, which the world sends at the start of a
tick and waits on before the tick's sensor frame, so a command acts on the tick recorded for
it whatever the pace. Without a delay it lands on the tick after it is sent. ``--commands``
names the file that keeps every command and the tick it landed on (``CommandLog``).

gs_tcp answers every read on the radio uplink with a receipt, the frames it has read on that
connection; the link state counts the command frames handed to the radio and not yet
receipted, so the world can wait for a released command to reach the spacecraft's bus.

The link state goes out every tick on a PUB socket as ``TRUTH_LINK``, which the truth
gateway relays to the ground as packet id 3.

    python -m sim.link_emulator --instance 0 --name chief --world-host world --radio-host fsw-0
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import struct
import sys
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import zmq

from sim import gcc_link
from sim.cfdp_archive import Archive
from sim.fleet import Ports, ports

#: Instructor modes, in ``BSK_LINK/LinkState`` ``Mode`` order.
MODES = ("enforce", "force-link", "outage", "uplink-loss", "downlink-loss")
TOPIC_TRUTH_CONTACT = b"TRUTH_CONTACT"
TOPIC_TRUTH_LINK = b"TRUTH_LINK"
#: The world's order to a link emulator, every tick and on pause and resume.
TOPIC_LINK_ORDER = b"LINK_ORDER"
#: ``LINK_ORDER``: mode index in ``MODES``, 1 while the run is paused, resyncs ordered so far,
#: the world's sim time, the delay scale, the fixed delay [s] (negative: none), and 1 when the
#: world holds its next tick until every command due by this sim time has landed.
LINK_ORDER_FMT = "<QQQdddQ"
#: ``BSK_LINK/ContactState``, as the world packs it.
CONTACT_FMT = "<dQQddddddQdd"
#: ``BSK_LINK/LinkState`` field order.
LINK_STATE_FMT = "<QQQQdQQQQQdQQddQQdQ"
#: A frame arrives on a tick whose sim time is within this of its arrival time [s].
ARRIVAL_SLACK_S = 1e-9
#: The least time a command flies [s], so it never lands on the tick it was sent after.
COMMAND_FLIGHT_MIN_S = 1e-6
#: The logged one-way delay is refreshed when it moves this far [s].
DELAY_LOG_STEP_S = 0.01
#: The spacecraft transmitter's buffer for frames waiting on the downlink rate [B].
TX_BUFFER_BYTES = 32 << 10
#: Unspent downlink rate carries over for at most this long [s].
TX_BURST_S = 1.0
DARK_WORDS = {0: "IN CONTACT", 1: "BELOW HORIZON", 2: "BELOW MARGIN", 3: "NO TRANSPONDER"}
PRIMARY_HDR = 6
GCC_TAG_MASK = 0xF0
GCC_TAG = 0xA0
GCC_PREFIX_BYTES = 4
#: gs_tcp's uplink receipt: frames read on the connection, 4 bytes big-endian.
RECEIPT_BYTES = 4
#: cf_tcp framing: 4-byte big-endian length (stream id plus PDU), 4-byte stream id, PDU.
CFDP_LEN_BYTES = 4
#: cf_tcp's largest segment body: the 4-byte stream id and a 1024-byte PDU.
CFDP_SEGMENT_MAX = 4 + 1024
#: Ground CFDP bytes are not read while this many are in flight or wait for cf_tcp, so TCP paces
#: an upload.
CFDP_RADIO_BACKLOG = 64 << 10
#: A ground client that falls this far behind is dropped; a partial frame would desync it.
CLIENT_BACKLOG_MAX = 16 << 20
#: CFDP file directive code of a Finished PDU.
CFDP_FIN = 0x05
RADIO_RETRY_S = 1.0
STATS_S = 30.0


def cfdp_finished(segment: bytes) -> tuple[int, int, int, int] | None:
    """Return (source entity, sequence number, condition, delivery) of a Finished PDU.

    ``segment`` is a whole cf_tcp segment; anything else, or a short PDU, returns None.
    Condition 0 is no error; delivery 0 is data complete.
    """
    pdu = segment[CFDP_LEN_BYTES + 4 :]
    if len(pdu) < 4 or pdu[0] & 0x10:
        return None
    eid_len = ((pdu[3] >> 4) & 0x07) + 1
    seq_len = (pdu[3] & 0x07) + 1
    at = 4 + eid_len + seq_len + eid_len
    if len(pdu) < at + 2 or pdu[at] != CFDP_FIN:
        return None
    source = int.from_bytes(pdu[4 : 4 + eid_len], "big")
    seq = int.from_bytes(pdu[4 + eid_len : 4 + eid_len + seq_len], "big")
    flags = pdu[at + 1]
    return source, seq, flags >> 4, (flags >> 2) & 0x01


def downlink_rate(steps: Sequence[tuple[float, float]], margin_db: float) -> float:
    """Return the bit rate of the highest step at or below ``margin_db``, 0 when none applies.

    ``steps`` are (lowest margin [dB], bit rate [bit/s]) in any order.
    """
    applies = [(low, rate) for low, rate in steps if margin_db >= low]
    return float(max(applies)[1]) if applies else 0.0


def link_open(mode: str, access_seen: bool, in_contact: bool) -> tuple[bool, bool]:
    """Return (uplink open, downlink open) for an instructor mode and the access result.

    With no access row yet the channel is open, so a spacecraft without a ground station
    keeps its link.
    """
    if mode == "force-link":
        return True, True
    if mode == "outage":
        return False, False
    channel = (not access_seen) or in_contact
    return channel and mode != "uplink-loss", channel and mode != "downlink-loss"


@dataclass(frozen=True)
class LinkOrder:
    """The world's order to one link emulator."""

    mode: str = "enforce"
    held: bool = False
    resyncs: int = 0
    sim_time_s: float = 0.0
    delay_scale: float = 1.0
    #: Negative: the delay follows the light time times ``delay_scale``.
    delay_fixed_s: float = -1.0
    #: The world waits for every command due by ``sim_time_s`` before its tick.
    landing: bool = False


def pack_link_order(order: LinkOrder) -> bytes:
    """Encode the world's ``LINK_ORDER`` for one spacecraft."""
    return struct.pack(
        LINK_ORDER_FMT,
        MODES.index(order.mode),
        int(order.held),
        order.resyncs,
        order.sim_time_s,
        order.delay_scale,
        order.delay_fixed_s,
        int(order.landing),
    )


def read_link_order(payload: bytes) -> LinkOrder | None:
    """Decode a ``LINK_ORDER``; None when malformed. An unknown mode reads as enforce."""
    if len(payload) != struct.calcsize(LINK_ORDER_FMT):
        return None
    index, held, resyncs, sim_time_s, scale, fixed, landing = struct.unpack(LINK_ORDER_FMT, payload)
    mode = MODES[index] if index < len(MODES) else "enforce"
    return LinkOrder(
        mode,
        bool(held),
        int(resyncs),
        float(sim_time_s),
        float(scale),
        float(fixed),
        bool(landing),
    )


def one_way_delay(light_time_s: float, scale: float = 1.0, fixed_s: float = -1.0) -> float:
    """Return the delay in force: ``fixed_s`` when it is set, else the scaled light time."""
    if fixed_s >= 0.0:
        return fixed_s
    return max(0.0, light_time_s * scale)


def delay_text(scale: float, fixed_s: float) -> str:
    """Describe an instructor delay override for log lines."""
    if fixed_s >= 0.0:
        return f"fixed {fixed_s:.3f} s"
    return "light time" if scale == 1.0 else f"light time x {scale:g}"


@dataclass
class Flight:
    """One frame or PDU between sender and receiver."""

    arrival_s: float
    sent_s: float
    payload: bytes
    kind: str
    #: The ground command count of an uplink command, else 0.
    count: int = 0


@dataclass
class InFlight:
    """One direction's frames in flight, released in order by sim time."""

    queue: deque[Flight] = field(default_factory=deque)
    last_arrival_s: float = float("-inf")

    def push(
        self, now_s: float, delay_s: float, payload: bytes, kind: str, count: int = 0
    ) -> Flight:
        """Stamp a frame leaving at ``now_s``; it never arrives before the one ahead of it."""
        arrival = max(now_s + delay_s, self.last_arrival_s)
        self.last_arrival_s = arrival
        flight = Flight(arrival, now_s, payload, kind, count)
        self.queue.append(flight)
        return flight

    def due(self, now_s: float, commands: bool = True) -> list[Flight]:
        """Remove and return every frame that has arrived by ``now_s``, oldest first.

        Without ``commands`` a command stays, and so does every frame behind it.
        """
        out: list[Flight] = []
        while self.queue and self.queue[0].arrival_s <= now_s + ARRIVAL_SLACK_S:
            if self.queue[0].kind == "command" and not commands:
                break
            out.append(self.queue.popleft())
        return out

    def slip(self, now_s: float, step_s: float) -> None:
        """Move every command due by ``now_s`` one tick of ``step_s`` later, sending included.

        A tick that ran without landing a command counts it as sent a tick later, so sending
        it at the recorded time lands it on the recorded tick.
        """
        latest = float("-inf")
        for flight in self.queue:
            if flight.kind == "command" and flight.arrival_s <= now_s + ARRIVAL_SLACK_S:
                flight.sent_s += step_s
                flight.arrival_s += step_s
            latest = flight.arrival_s = max(flight.arrival_s, latest)
        self.last_arrival_s = max(self.last_arrival_s, latest)

    @property
    def next_due_s(self) -> float:
        """The sim time the next frame arrives, 0 when none is in flight."""
        return self.queue[0].arrival_s if self.queue else 0.0

    def __len__(self) -> int:
        """Frames in flight."""
        return len(self.queue)


def resync_msgid() -> int:
    """Return the ``GS_TCP_RESYNC`` message id from the mission EDS."""
    from codegen.eds2cosmos import build_eds
    from sim.ground_probe import CFS, MISSION_DEFS

    packets = build_eds(CFS, MISSION_DEFS).packets()
    return next(p.msgid for p in packets if p.name == "GS_TCP_RESYNC")


def pack_link_state(
    mode: str,
    access: bool,
    uplink: bool,
    downlink: bool,
    result_sim_time_s: float,
    rows_seen: int,
    counts: tuple[int, int, int, int],
    meter: tuple[float, int, int, float] = (0.0, 0, 0, 0.0),
    flight: tuple[float, int, int, float] = (0.0, 0, 0, 0.0),
    unconfirmed: int = 0,
) -> bytes:
    """Encode ``BSK_LINK/LinkState``; ``counts``, ``meter`` and ``flight`` as on the emulator."""
    return struct.pack(
        LINK_STATE_FMT,
        MODES.index(mode),
        int(access),
        int(uplink),
        int(downlink),
        result_sim_time_s,
        rows_seen,
        *counts,
        *meter,
        *flight,
        unconfirmed,
    )


class FrameReader:
    """Split a byte stream into whole frames: an optional command-count prefix, then CCSDS."""

    def __init__(self, prefixed: bool) -> None:
        """``prefixed`` accepts gs_tcp's 4-byte ground command count before a frame."""
        self.prefixed = prefixed
        self.buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        """Append ``data`` and return every frame it completes."""
        self.buffer += data
        frames: list[bytes] = []
        while True:
            start = 0
            if self.prefixed and self.buffer and (self.buffer[0] & GCC_TAG_MASK) == GCC_TAG:
                start = GCC_PREFIX_BYTES
            if len(self.buffer) < start + PRIMARY_HDR:
                return frames
            header = self.buffer[start : start + PRIMARY_HDR]
            total = start + ((header[4] << 8) | header[5]) + PRIMARY_HDR + 1
            if len(self.buffer) < total:
                return frames
            frames.append(bytes(self.buffer[:total]))
            del self.buffer[:total]


class CfdpReader:
    """Split a cf_tcp byte stream into whole length-framed CFDP segments."""

    def __init__(self) -> None:
        """Start with an empty buffer."""
        self.buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        """Append ``data`` and return every segment it completes, framing included.

        Raises ValueError on a length cf_tcp would refuse; the stream cannot resync after one.
        """
        self.buffer += data
        segments: list[bytes] = []
        while len(self.buffer) >= CFDP_LEN_BYTES:
            length = int.from_bytes(self.buffer[:CFDP_LEN_BYTES], "big")
            if not CFDP_LEN_BYTES < length <= CFDP_SEGMENT_MAX:
                raise ValueError(f"CFDP segment length {length}")
            total = CFDP_LEN_BYTES + length
            if len(self.buffer) < total:
                break
            segments.append(bytes(self.buffer[:total]))
            del self.buffer[:total]
        return segments


class CommandLog:
    """The file of every command the station sent, one JSON line each, in the order they ended.

    ``count`` is the ground command count, ``sent_s`` and ``landed_s`` sim times (``landed_s``
    is null unless it landed), ``outcome`` one of ``landed``, ``dropped`` (the uplink was
    closed) and ``lost`` (gs_tcp was not connected), ``resync`` whether the station made it
    for a resync order, ``mode``, ``delay_scale`` and ``delay_fixed_s`` the link order it was
    sent under, and ``frame`` the CCSDS packet in hex, without its count. A command sent at
    ``sent_s`` under the same link order in a repeat of the run lands on the same tick. One
    still in flight when the run ends has no line.
    """

    def __init__(self, path: Path | None) -> None:
        """Start an empty file at ``path``; None keeps nothing."""
        self.path = path
        self._sent: dict[int, dict[str, Any]] = {}
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")

    def sent(self, count: int, resync: bool, mode: str, scale: float, fixed_s: float) -> None:
        """Keep what a command was sent under until its line is written."""
        self._sent[count] = {
            "resync": resync,
            "mode": mode,
            "delay_scale": scale,
            "delay_fixed_s": fixed_s,
        }

    def add(
        self, count: int, stamped: bytes, sent_s: float, landed_s: float | None, outcome: str
    ) -> None:
        """Append one command's line."""
        under = self._sent.pop(count, {})
        if self.path is None:
            return
        row = {
            "count": count,
            "sent_s": round(sent_s, 9),
            "landed_s": None if landed_s is None else round(landed_s, 9),
            "outcome": outcome,
            **under,
            "frame": stamped[GCC_PREFIX_BYTES:].hex(),
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")


@dataclass
class Peer:
    """One TCP connection with its read framing and unsent bytes."""

    sock: socket.socket
    reader: FrameReader | CfdpReader
    out: bytearray = field(default_factory=bytearray)


@dataclass
class Direction:
    """Counts for one direction of the link."""

    name: str
    open: bool = True
    passed: int = 0
    dropped: int = 0
    dropped_this_close: int = 0


class LinkEmulator:
    """One spacecraft's link: ground listeners, radio connections and the tick state."""

    def __init__(
        self,
        name: str,
        block: Ports,
        world_host: str,
        radio_host: str,
        bind_host: str = "0.0.0.0",
        resync_msgid: int | None = None,
        archive: Path | None = None,
        commands: Path | None = None,
    ) -> None:
        """Bind the ground ports and the state PUB, and connect to the world's truth PUB.

        ``resync_msgid`` is ``GS_TCP_RESYNC``'s message id; None reads it from the EDS on
        the first resync. ``archive`` keeps a copy of every file the ground receives and
        ``commands`` a line for every command sent.
        """
        self.name = name
        self.block = block
        self.radio_host = radio_host
        self.mode = "enforce"
        self.held = False
        self.access_seen = False
        self.in_contact = False
        self.dark_code = 0
        self.result_sim_time_s = 0.0
        self.rows_seen = 0
        self.up = Direction("uplink")
        self.down = Direction("downlink")
        # Downlink meter: rate in force (0 = uncapped), unspent bits, and the transmitter
        # buffer of (frame, is CFDP) waiting for the rate.
        self.rate_bps = 0.0
        self.credit_bits = 0.0
        self.metered_at_s: float | None = None
        self.tx_queue: deque[tuple[bytes, bool]] = deque()
        self.tx_bytes = 0
        self.rate_dropped = 0
        self.bits_sent = 0
        self._window_start_s = 0.0
        self._window_bits = 0
        self.utilisation = 0.0
        self._full_warned = False
        self.archive = Archive(archive)
        self.commands = CommandLog(commands)
        # Propagation: the access row's light time, the instructor's override, and the
        # frames in flight each way.
        self.light_time_s = 0.0
        self.delay_scale = 1.0
        self.delay_fixed_s = -1.0
        self._delay_logged_s: float | None = None
        self.up_flight = InFlight()
        self.down_flight = InFlight()
        # Command frames handed to gs_tcp on this radio connection, and its latest receipt.
        self.up_handed = 0
        self.up_receipted = 0
        self._receipt_buffer = bytearray()
        # The ground command count of the last frame this station numbered.
        self.gcc = 0
        self.resyncs = 0
        self._resync_msgid = resync_msgid
        self._stopping = False
        self._context = zmq.Context.instance()
        self._sub = self._context.socket(zmq.SUB)
        self._sub.connect(f"tcp://{world_host}:{block.truth}")
        self._sub.setsockopt(zmq.SUBSCRIBE, TOPIC_TRUTH_CONTACT)
        self._sub.setsockopt(zmq.SUBSCRIBE, TOPIC_LINK_ORDER)
        self._pub = self._context.socket(zmq.PUB)
        self._pub.bind(f"tcp://{bind_host}:{block.link_state}")
        self._listen_down = self._listener(bind_host, block.downlink)
        self._listen_up = self._listener(bind_host, block.uplink)
        self.ground_down: dict[int, Peer] = {}
        self.ground_up: dict[int, Peer] = {}
        self.radio_down: Peer | None = None
        self.radio_up: Peer | None = None
        self._listen_cfdp = self._listener(bind_host, block.cfdp)
        self.ground_cfdp: Peer | None = None
        self.radio_cfdp: Peer | None = None
        self._cfdp_retry_at = 0.0
        self._cfdp_warned = False
        self._cfdp_lost_warned = False
        self._radio_retry_at = 0.0
        self._radio_warned = False
        self._stats_at = time.monotonic() + STATS_S
        self._stats_last: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._log(
            f"link emulator up: ground :{block.downlink}/:{block.uplink} <-> radio "
            f"{radio_host}:{block.radio_downlink}/:{block.radio_uplink}, CFDP "
            f":{block.cfdp} <-> {radio_host}:{block.radio_cfdp}, access from "
            f"tcp://{world_host}:{block.truth}, mode {self.mode}"
        )

    @staticmethod
    def _listener(host: str, port: int) -> socket.socket:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(8)
        server.setblocking(False)
        return server

    def _log(self, message: str) -> None:
        print(f"[link {self.name}] {message}", flush=True)

    @property
    def counts(self) -> tuple[int, int, int, int]:
        """Uplink passed and dropped, downlink passed and dropped."""
        return (self.up.passed, self.up.dropped, self.down.passed, self.down.dropped)

    @property
    def meter(self) -> tuple[float, int, int, float]:
        """Downlink rate in force, bytes queued, frames dropped for rate, and utilisation."""
        return (self.rate_bps, self.tx_bytes, self.rate_dropped, self.utilisation)

    @property
    def up_flight_cfdp_bytes(self) -> int:
        """CFDP bytes on their way to the spacecraft."""
        return sum(len(f.payload) for f in self.up_flight.queue if f.kind == "cfdp")

    @property
    def up_unconfirmed(self) -> int:
        """Command frames handed to gs_tcp that it has not yet receipted."""
        return max(0, self.up_handed - self.up_receipted)

    @property
    def delay_s(self) -> float:
        """The one-way delay in force [s]."""
        return one_way_delay(self.light_time_s, self.delay_scale, self.delay_fixed_s)

    @property
    def flight(self) -> tuple[float, int, int, float]:
        """Delay in force, frames in flight up and down, and the next uplink arrival (0: none)."""
        return (
            self.delay_s,
            len(self.up_flight),
            len(self.down_flight),
            self.up_flight.next_due_s,
        )

    # ---- tick state ------------------------------------------------------------------

    def note_order(self, payload: bytes) -> None:
        """Take the world's link order: the instructor mode and whether the run is paused."""
        order = read_link_order(payload)
        if order is None:
            self._log(f"refusing a link order of {len(payload)} B")
            return
        mode, held, resyncs = order.mode, order.held, order.resyncs
        step_s = order.sim_time_s - self.result_sim_time_s
        self.result_sim_time_s = order.sim_time_s
        if step_s > 0 and not order.landing:
            self.up_flight.slip(order.sim_time_s, step_s)
        if (order.delay_scale, order.delay_fixed_s) != (self.delay_scale, self.delay_fixed_s):
            self.delay_scale, self.delay_fixed_s = order.delay_scale, order.delay_fixed_s
            self._log(
                f"delay {delay_text(self.delay_scale, self.delay_fixed_s)} at sim "
                f"{self.result_sim_time_s:.1f} s: one-way {self.delay_s:.3f} s"
            )
            self._delay_logged_s = self.delay_s
        self._release(landing=order.landing)
        if mode != self.mode:
            self._log(f"mode {self.mode} -> {mode} after sim {self.result_sim_time_s:.1f} s")
            self.mode = mode
        if held != self.held:
            self.held = held
            self._log(
                "run paused: ground bytes held until it resumes"
                if held
                else "run resumed: held ground bytes pass in order"
            )
        self._update()
        while self.resyncs < resyncs:
            self.resyncs += 1
            self.resync()

    def note_access(self, payload: bytes) -> None:
        """Take one tick's access row and update both directions."""
        if len(payload) != struct.calcsize(CONTACT_FMT):
            self._log(f"refusing an access row of {len(payload)} B")
            return
        fields = struct.unpack(CONTACT_FMT, payload)
        self.result_sim_time_s = float(fields[0])
        self.light_time_s = float(fields[11])
        self._note_delay()
        self._release()
        self.dark_code = int(fields[9])
        self.in_contact = self.dark_code == 0
        self.access_seen = True
        self.rows_seen += 1
        self._meter(self.result_sim_time_s)
        self._update()
        rate = float(fields[10])
        if rate != self.rate_bps:
            self._log(
                f"downlink rate {self._rate_text(self.rate_bps)} -> {self._rate_text(rate)} "
                f"at sim {self.result_sim_time_s:.1f} s (margin {float(fields[6]):.1f} dB)"
            )
            self.rate_bps = rate
        self._drain_tx()

    def _note_delay(self) -> None:
        """Log the one-way delay when it first applies and whenever it moves noticeably."""
        delay = self.delay_s
        last = self._delay_logged_s
        if last is not None and abs(delay - last) < DELAY_LOG_STEP_S:
            return
        self._delay_logged_s = delay
        source = delay_text(self.delay_scale, self.delay_fixed_s)
        self._log(
            f"one-way delay {delay:.3f} s at sim {self.result_sim_time_s:.1f} s "
            f"(light time {self.light_time_s:.3f} s, {source})"
        )

    def _release(self, landing: bool = False) -> None:
        """Hand every frame whose arrival the latest tick reached to its receiver.

        Commands go only on a ``landing`` order.
        """
        now = self.result_sim_time_s
        for flight in self.up_flight.due(now, commands=landing):
            self._arrive_up(flight)
        for flight in self.down_flight.due(now):
            self._arrive_down(flight)

    def _arrive_up(self, flight: Flight) -> None:
        """Hand one uplink frame or PDU to the flight computer."""
        if flight.kind == "cfdp":
            if self.radio_cfdp is None:
                if not self._cfdp_lost_warned:
                    self._cfdp_lost_warned = True
                    self._log("CFDP PDU arrived but cf_tcp is not connected: lost")
                return
            self.radio_cfdp.out += flight.payload
            self._note_finished(flight.payload, "to the ground")
            return
        if self.radio_up is None:
            self._log(f"uplink command {flight.count} arrived but gs_tcp is not connected: lost")
            self.commands.add(flight.count, flight.payload, flight.sent_s, None, "lost")
            return
        self.radio_up.out += flight.payload
        self.up_handed += 1
        self._log(
            f"uplink command {flight.count} arrived at sim {self.result_sim_time_s:.3f} s "
            f"(sent at sim {flight.sent_s:.3f} s, due {flight.arrival_s:.3f} s)"
        )
        self.commands.add(
            flight.count, flight.payload, flight.sent_s, self.result_sim_time_s, "landed"
        )

    def _arrive_down(self, flight: Flight) -> None:
        """Hand one downlink frame or PDU to the ground."""
        if flight.kind == "cfdp":
            if self.ground_cfdp is not None:
                self.ground_cfdp.out += flight.payload
                self.archive.outbound(flight.payload)
                self._note_finished(flight.payload, "to the spacecraft")
            return
        for client in self.ground_down.values():
            client.out += flight.payload

    @staticmethod
    def _rate_text(rate: float) -> str:
        return f"{rate:.0f} bit/s" if rate > 0 else "uncapped"

    def _meter(self, sim_time_s: float) -> None:
        """Earn downlink bits at the rate in force for the sim time since the last row."""
        if self.metered_at_s is not None and sim_time_s > self.metered_at_s:
            elapsed = sim_time_s - self.metered_at_s
            if self.rate_bps > 0:
                # The burst cap admits the waiting frame, so no frame outgrows the rate.
                head = len(self.tx_queue[0][0]) * 8 if self.tx_queue else 0
                cap = max(self.rate_bps * TX_BURST_S, head)
                self.credit_bits = min(cap, self.credit_bits + self.rate_bps * elapsed)
            window = sim_time_s - self._window_start_s
            if window >= 1.0:
                self.utilisation = (
                    min(1.0, self._window_bits / (self.rate_bps * window))
                    if self.rate_bps > 0
                    else 0.0
                )
                self._window_start_s = sim_time_s
                self._window_bits = 0
        if self.metered_at_s is None:
            self._window_start_s = sim_time_s
        self.metered_at_s = sim_time_s

    def _transmit(self, frame: bytes, cfdp: bool) -> None:
        """Queue one downlink frame the open downlink passed, then send what the rate covers."""
        if self.rate_bps <= 0:
            self._deliver(frame, cfdp)
            return
        if not cfdp and self.tx_bytes + len(frame) > TX_BUFFER_BYTES:
            self.rate_dropped += 1
            if not self._full_warned:
                self._full_warned = True
                self._log(
                    f"transmitter buffer full ({self.tx_bytes} B at "
                    f"{self._rate_text(self.rate_bps)}): telemetry frames are dropped "
                    f"(sim {self.result_sim_time_s:.1f} s)"
                )
            return
        self.tx_queue.append((frame, cfdp))
        self.tx_bytes += len(frame)
        self._drain_tx()

    def _drain_tx(self) -> None:
        """Send queued frames while the downlink has bits for them."""
        while self.tx_queue:
            frame, cfdp = self.tx_queue[0]
            bits = len(frame) * 8
            if self.rate_bps > 0 and self.credit_bits < bits:
                return
            self.tx_queue.popleft()
            self.tx_bytes -= len(frame)
            if self.rate_bps > 0:
                self.credit_bits -= bits
            self._deliver(frame, cfdp)
        self._full_warned = False

    def _deliver(self, frame: bytes, cfdp: bool) -> None:
        """Send one downlink frame on its way to the ground."""
        self.bits_sent += len(frame) * 8
        self._window_bits += len(frame) * 8
        self.down_flight.push(
            self.result_sim_time_s, self.delay_s, frame, "cfdp" if cfdp else "tlm"
        )
        self._release()

    def _flush_tx(self) -> None:
        """Drop every frame still waiting when the downlink closes."""
        if self.tx_queue:
            self._log(
                f"downlink closed with {len(self.tx_queue)} frames ({self.tx_bytes} B) waiting "
                "in the transmitter: dropped"
            )
            self.down.dropped += len(self.tx_queue)
        self.tx_queue.clear()
        self.tx_bytes = 0
        self.credit_bits = 0.0

    def _update(self) -> None:
        """Set each direction from the mode and access result, logging every change."""
        uplink, downlink = link_open(self.mode, self.access_seen, self.in_contact)
        for direction, now in ((self.up, uplink), (self.down, downlink)):
            if direction.open == now:
                continue
            direction.open = now
            if now:
                self._log(
                    f"{direction.name} OPEN at sim {self.result_sim_time_s:.1f} s "
                    f"({self._why()}); {direction.dropped_this_close} frames dropped while closed"
                )
            else:
                direction.dropped_this_close = 0
                self._log(
                    f"{direction.name} CLOSED at sim {self.result_sim_time_s:.1f} s ({self._why()})"
                )
                if direction is self.down:
                    self._flush_tx()
        self._publish_state()

    def _why(self) -> str:
        access = (
            DARK_WORDS.get(self.dark_code, "OUT OF CONTACT")
            if self.access_seen
            else "no access row"
        )
        return f"{access}, mode {self.mode}"

    def _publish_state(self) -> None:
        self._pub.send_multipart(
            [
                TOPIC_TRUTH_LINK,
                pack_link_state(
                    self.mode,
                    self.in_contact,
                    self.up.open,
                    self.down.open,
                    self.result_sim_time_s,
                    self.rows_seen,
                    self.counts,
                    self.meter,
                    self.flight,
                    self.up_unconfirmed,
                ),
            ]
        )

    def _drain_world(self) -> None:
        """Apply every queued link order and access row, in the order the world sent them."""
        while True:
            try:
                topic, payload = self._sub.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return
            if topic == TOPIC_LINK_ORDER:
                self.note_order(payload)
            elif topic == TOPIC_TRUTH_CONTACT:
                self.note_access(payload)

    # ---- frames ----------------------------------------------------------------------

    def uplink(self, frame: bytes, resync: bool = False) -> int:
        """Number one ground command frame with the next count and send it; return the count.

        A frame the closed uplink drops still spends its count, as a transmission lost in
        space does, so the spacecraft refuses the next one until the ground resyncs.
        """
        self.gcc = (self.gcc + 1) & gcc_link.MAX_COUNTER
        stamped = gcc_link.stamp(self.gcc) + frame
        self.commands.sent(self.gcc, resync, self.mode, self.delay_scale, self.delay_fixed_s)
        if not self.pass_frame(self.up, stamped):
            self.commands.add(self.gcc, stamped, self.result_sim_time_s, None, "dropped")
            return self.gcc
        flight = self.up_flight.push(
            self.result_sim_time_s,
            max(self.delay_s, COMMAND_FLIGHT_MIN_S),
            stamped,
            "command",
            self.gcc,
        )
        self._log(
            f"uplink command {self.gcc} sent at sim {flight.sent_s:.3f} s, "
            f"due {flight.arrival_s:.3f} s (one-way {self.delay_s:.3f} s)"
        )
        self._publish_state()
        return self.gcc

    def resync(self) -> None:
        """Send ``GS_TCP_RESYNC`` under the next count, so it becomes the spacecraft's baseline."""
        from sim.ground_probe import build_cmd

        if self._resync_msgid is None:
            self._resync_msgid = resync_msgid()
        count = self.uplink(build_cmd(self._resync_msgid, 0), resync=True)
        self._log(
            f"resync {self.resyncs}: GS_TCP_RESYNC sent with count {count} "
            f"at sim {self.result_sim_time_s:.1f} s"
        )

    def pass_frame(self, direction: Direction, frame: bytes, cfdp: bool = False) -> bool:
        """Count one whole frame or CFDP segment and return whether it passes."""
        if direction.open:
            direction.passed += 1
            return True
        direction.dropped += 1
        direction.dropped_this_close += 1
        if direction.dropped_this_close == 1:
            if cfdp:
                what = f"CFDP PDU ({len(frame) - CFDP_LEN_BYTES - 4} B)"
            else:
                head = frame[GCC_PREFIX_BYTES:] if (frame[0] & GCC_TAG_MASK) == GCC_TAG else frame
                what = f"frame msgid=0x{head[0] << 8 | head[1]:04X}"
            self._log(
                f"{direction.name} closed: dropped {what} "
                f"and drops the rest until it opens ({self._why()})"
            )
        return False

    def _accept(self, server: socket.socket, pool: dict[int, Peer], role: str) -> None:
        try:
            sock, addr = server.accept()
        except OSError:
            return
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        pool[sock.fileno()] = Peer(sock, FrameReader(prefixed=role == "uplink"))
        self._log(f"ground {role} client connected from {addr[0]}:{addr[1]}")

    def _close(self, pool: dict[int, Peer], fd: int, role: str, why: str) -> None:
        peer = pool.pop(fd, None)
        if peer is None:
            return
        self._log(f"ground {role} client closed ({why})")
        peer.sock.close()

    def _dial(self, port: int) -> Peer | None:
        try:
            sock = socket.create_connection((self.radio_host, port), timeout=0.5)
        except OSError as exc:
            if not self._radio_warned:
                self._radio_warned = True
                self._log(f"radio {self.radio_host}:{port} not reachable yet ({exc}); retrying")
            return None
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return Peer(sock, FrameReader(prefixed=False))

    def _service_radio(self) -> None:
        """Connect to gs_tcp's radio ports, retrying while the core boots."""
        now = time.monotonic()
        if (self.radio_down and self.radio_up) or now < self._radio_retry_at:
            return
        self._radio_retry_at = now + RADIO_RETRY_S
        if self.radio_down is None:
            self.radio_down = self._dial(self.block.radio_downlink)
        if self.radio_up is None:
            self.radio_up = self._dial(self.block.radio_uplink)
            self._reset_receipts()
        if self.radio_down and self.radio_up:
            self._radio_warned = False
            self._log(
                f"radio connected: {self.radio_host}:{self.block.radio_downlink}/"
                f":{self.block.radio_uplink}"
            )

    def _drop_radio(self, why: str) -> None:
        for peer in (self.radio_down, self.radio_up):
            if peer is not None:
                peer.sock.close()
        self.radio_down = self.radio_up = None
        self._reset_receipts()
        self._log(f"radio connection lost ({why}); reconnecting")
        self._publish_state()

    def _reset_receipts(self) -> None:
        """Start a radio uplink connection with nothing handed and nothing receipted."""
        self.up_handed = self.up_receipted = 0
        self._receipt_buffer.clear()

    def _read_receipts(self) -> None:
        """Take gs_tcp's newest uplink receipt and publish the state when it moves."""
        peer = self.radio_up
        if peer is None:
            return
        try:
            data = peer.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._drop_radio(str(exc))
            return
        if not data:
            self._drop_radio("gs_tcp closed the uplink")
            return
        self._receipt_buffer += data
        whole = len(self._receipt_buffer) - len(self._receipt_buffer) % RECEIPT_BYTES
        if whole == 0:
            return
        newest = int.from_bytes(self._receipt_buffer[whole - RECEIPT_BYTES : whole], "big")
        del self._receipt_buffer[:whole]
        if newest != self.up_receipted:
            self.up_receipted = newest
            self._publish_state()

    def _read_radio(self) -> None:
        """Read telemetry from gs_tcp and pass each whole frame the downlink allows."""
        peer = self.radio_down
        if peer is None:
            return
        while True:
            try:
                data = peer.sock.recv(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError as exc:
                self._drop_radio(str(exc))
                return
            if not data:
                self._drop_radio("gs_tcp closed the downlink")
                return
            for frame in peer.reader.feed(data):
                if self.pass_frame(self.down, frame):
                    self._transmit(frame, cfdp=False)

    def _read_ground_up(self, fd: int) -> None:
        """Read commands from one ground client and pass each whole frame the uplink allows."""
        peer = self.ground_up[fd]
        try:
            data = peer.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._close(self.ground_up, fd, "uplink", str(exc))
            return
        if not data:
            self._close(self.ground_up, fd, "uplink", "peer closed")
            return
        for frame in peer.reader.feed(data):
            if gcc_link.tagged(frame):
                self._log(
                    f"ground client sent its own command count {gcc_link.read(frame)}: "
                    "the station numbers commands, frame dropped"
                )
                continue
            self.uplink(frame)

    def _read_ground_down(self, fd: int) -> None:
        """Discard bytes a ground client writes on the downlink port."""
        peer = self.ground_down[fd]
        try:
            data = peer.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._close(self.ground_down, fd, "downlink", str(exc))
            return
        if not data:
            self._close(self.ground_down, fd, "downlink", "peer closed")

    # ---- CFDP ------------------------------------------------------------------------

    def _accept_cfdp(self) -> None:
        """Take a ground CFDP client; a newer one replaces the current one."""
        try:
            sock, addr = self._listen_cfdp.accept()
        except OSError:
            return
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.ground_cfdp is not None:
            self._close_ground_cfdp("replaced by a new client")
        self.ground_cfdp = Peer(sock, CfdpReader())
        self._log(f"ground CFDP client connected from {addr[0]}:{addr[1]}")

    def _close_ground_cfdp(self, why: str) -> None:
        if self.ground_cfdp is None:
            return
        self._log(f"ground CFDP client closed ({why})")
        self.ground_cfdp.sock.close()
        self.ground_cfdp = None

    def _service_cfdp_radio(self) -> None:
        """Connect to cf_tcp's radio port, retrying while the core boots."""
        now = time.monotonic()
        if self.radio_cfdp is not None or now < self._cfdp_retry_at:
            return
        self._cfdp_retry_at = now + RADIO_RETRY_S
        try:
            sock = socket.create_connection((self.radio_host, self.block.radio_cfdp), timeout=0.5)
        except OSError as exc:
            if not self._cfdp_warned:
                self._cfdp_warned = True
                self._log(
                    f"CFDP radio {self.radio_host}:{self.block.radio_cfdp} not reachable yet "
                    f"({exc}); retrying"
                )
            return
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.radio_cfdp = Peer(sock, CfdpReader())
        self._cfdp_warned = self._cfdp_lost_warned = False
        self._log(f"CFDP radio connected: {self.radio_host}:{self.block.radio_cfdp}")

    def _drop_cfdp_radio(self, why: str) -> None:
        if self.radio_cfdp is not None:
            self.radio_cfdp.sock.close()
        self.radio_cfdp = None
        self._log(f"CFDP radio connection lost ({why}); reconnecting")

    def _read_cfdp_radio(self) -> None:
        """Read PDUs from cf_tcp and pass each one the downlink allows."""
        peer = self.radio_cfdp
        if peer is None:
            return
        try:
            data = peer.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._drop_cfdp_radio(str(exc))
            return
        if not data:
            self._drop_cfdp_radio("cf_tcp closed the connection")
            return
        try:
            segments = peer.reader.feed(data)
        except ValueError as exc:
            self._drop_cfdp_radio(str(exc))
            return
        for segment in segments:
            if self.pass_frame(self.down, segment, cfdp=True):
                self._transmit(segment, cfdp=True)

    def _read_cfdp_ground(self) -> None:
        """Read PDUs from the ground client and pass each one the uplink allows."""
        peer = self.ground_cfdp
        if peer is None:
            return
        try:
            data = peer.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._close_ground_cfdp(str(exc))
            return
        if not data:
            self._close_ground_cfdp("peer closed")
            return
        try:
            segments = peer.reader.feed(data)
        except ValueError as exc:
            self._close_ground_cfdp(str(exc))
            return
        sent = False
        for segment in segments:
            if self.pass_frame(self.up, segment, cfdp=True):
                self.up_flight.push(self.result_sim_time_s, self.delay_s, segment, "cfdp")
                sent = True
        if sent:
            self._release()
            self._publish_state()

    def _note_finished(self, segment: bytes, where: str) -> None:
        """Log a passed Finished PDU: the receiver's verdict on one file transfer."""
        finished = cfdp_finished(segment)
        if finished is None:
            return
        source, seq, condition, delivery = finished
        ok = condition == 0 and delivery == 0
        result = "delivered" if ok else f"failed (condition {condition})"
        named = ""
        if where == "to the ground":
            closed = self.archive.finished(segment, ok)
            if closed is not None and closed[0].source_name:
                transfer, kept = closed
                named = f" {transfer.source_name} ({len(transfer.content)} B)"
                if ok and not transfer.complete():
                    result = (
                        f"failed (reported complete, {transfer.received()} of "
                        f"{transfer.size} B crossed the link)"
                    )
                if kept is not None:
                    named += f" kept as {kept.name}"
        self._log(
            f"CFDP file {result} {where}: transaction {source}:{seq} "
            f"(sim {self.result_sim_time_s:.1f} s){named}"
        )

    def _flush(self) -> None:
        """Write pending bytes to every peer without blocking."""
        for pool, role in ((self.ground_down, "downlink"), (self.ground_up, "uplink")):
            for fd, peer in list(pool.items()):
                if not self._send(peer):
                    self._close(pool, fd, role, "write failed")
                elif len(peer.out) > CLIENT_BACKLOG_MAX:
                    self._close(pool, fd, role, f"{len(peer.out)} B behind")
        if self.radio_up is not None and not self._send(self.radio_up):
            self._drop_radio("uplink write failed")
        if self.ground_cfdp is not None:
            if not self._send(self.ground_cfdp):
                self._close_ground_cfdp("write failed")
            elif len(self.ground_cfdp.out) > CLIENT_BACKLOG_MAX:
                self._close_ground_cfdp(f"{len(self.ground_cfdp.out)} B behind")
        if self.radio_cfdp is not None and not self._send(self.radio_cfdp):
            self._drop_cfdp_radio("write failed")

    @staticmethod
    def _send(peer: Peer) -> bool:
        while peer.out:
            try:
                sent = peer.sock.send(peer.out)
            except (BlockingIOError, InterruptedError):
                return True
            except OSError:
                return False
            del peer.out[:sent]
        return True

    # ---- loop ------------------------------------------------------------------------

    def request_stop(self) -> None:
        """Stop the loop, as SIGTERM does; used by tests."""
        self._stopping = True

    def step(self, timeout_ms: int = 20) -> None:
        """One pass: access rows first, then every socket that is ready."""
        poller = zmq.Poller()
        poller.register(self._sub, zmq.POLLIN)
        sockets: dict[int, tuple[str, int]] = {
            self._listen_down.fileno(): ("accept-down", 0),
            self._listen_up.fileno(): ("accept-up", 0),
        }
        # Ground bytes wait in their sockets until the radio connects, so none is lost to boot,
        # and while the run is paused, so a held spacecraft executes nothing.
        if self.radio_up is not None and not self.held:
            for fd in self.ground_up:
                sockets[fd] = ("ground-up", fd)
        for fd in self.ground_down:
            sockets[fd] = ("ground-down", fd)
        if self.radio_down is not None:
            sockets[self.radio_down.sock.fileno()] = ("radio-down", 0)
        if self.radio_up is not None:
            sockets[self.radio_up.sock.fileno()] = ("radio-up", 0)
        sockets[self._listen_cfdp.fileno()] = ("accept-cfdp", 0)
        if self.radio_cfdp is not None:
            sockets[self.radio_cfdp.sock.fileno()] = ("radio-cfdp", 0)
            if (
                self.ground_cfdp is not None
                and not self.held
                and len(self.radio_cfdp.out) + self.up_flight_cfdp_bytes < CFDP_RADIO_BACKLOG
            ):
                sockets[self.ground_cfdp.sock.fileno()] = ("ground-cfdp", 0)
        for fd in sockets:
            poller.register(fd, zmq.POLLIN)
        ready = dict(poller.poll(timeout_ms))
        self._drain_world()
        self._service_radio()
        self._service_cfdp_radio()
        for fd, (kind, key) in sockets.items():
            if fd not in ready:
                continue
            if kind == "accept-down":
                self._accept(self._listen_down, self.ground_down, "downlink")
            elif kind == "accept-up":
                self._accept(self._listen_up, self.ground_up, "uplink")
            elif kind == "ground-up" and key in self.ground_up:
                self._read_ground_up(key)
            elif kind == "ground-down" and key in self.ground_down:
                self._read_ground_down(key)
            elif kind == "radio-down":
                self._read_radio()
            elif kind == "radio-up":
                self._read_receipts()
            elif kind == "accept-cfdp":
                self._accept_cfdp()
            elif kind == "ground-cfdp":
                self._read_cfdp_ground()
            elif kind == "radio-cfdp":
                self._read_cfdp_radio()
        self._flush()
        if time.monotonic() >= self._stats_at:
            self._stats_at = time.monotonic() + STATS_S
            if self.counts != self._stats_last:
                self._stats_last = self.counts
                up_pass, up_drop, down_pass, down_drop = self.counts
                self._log(
                    f"uplink passed={up_pass} dropped={up_drop}, downlink passed={down_pass} "
                    f"dropped={down_drop} rate-dropped={self.rate_dropped} "
                    f"queued={self.tx_bytes} B at {self._rate_text(self.rate_bps)} "
                    f"utilisation {self.utilisation:.0%}, command count {self.gcc}, "
                    f"one-way {self.delay_s:.3f} s with {len(self.up_flight)} up and "
                    f"{len(self.down_flight)} down in flight "
                    f"(sim {self.result_sim_time_s:.1f} s, mode {self.mode})"
                )

    def run(self) -> None:
        """Pump until SIGTERM or ``request_stop``."""
        while not self._stopping:
            self.step()
        self.close()

    def close(self) -> None:
        """Release every socket."""
        up_pass, up_drop, down_pass, down_drop = self.counts
        self._log(
            f"link emulator down: uplink passed={up_pass} dropped={up_drop}, "
            f"downlink passed={down_pass} dropped={down_drop} rate-dropped={self.rate_dropped} "
            f"bits={self.bits_sent}, command count {self.gcc}"
        )
        for pool in (self.ground_down, self.ground_up):
            for peer in pool.values():
                peer.sock.close()
            pool.clear()
        for peer in (self.radio_down, self.radio_up, self.radio_cfdp, self.ground_cfdp):
            if peer is not None:
                peer.sock.close()
        self._listen_down.close()
        self._listen_up.close()
        self._listen_cfdp.close()
        self._sub.close(linger=0)
        self._pub.close(linger=0)


def main(argv: list[str] | None = None) -> int:
    """Run one spacecraft's link; the link service starts one per spacecraft."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block")
    ap.add_argument("--name", default="", help="spacecraft name for log lines")
    ap.add_argument("--world-host", default="127.0.0.1", help="host of the world's truth PUB")
    ap.add_argument(
        "--radio-host", default="127.0.0.1", help="flight computer running gs_tcp and cf_tcp"
    )
    ap.add_argument("--archive", type=Path, help="directory for the files the ground receives")
    ap.add_argument("--commands", type=Path, help="file for a line per command sent")
    args = ap.parse_args(argv)

    emulator = LinkEmulator(
        args.name or f"instance{args.instance}",
        ports(args.instance),
        args.world_host,
        args.radio_host,
        archive=args.archive,
        commands=args.commands,
    )
    signal.signal(signal.SIGTERM, lambda *_: emulator.request_stop())
    signal.signal(signal.SIGINT, lambda *_: emulator.request_stop())
    emulator.run()
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
