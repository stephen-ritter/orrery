"""Crosslink router: carry SBN frames between the two ends of every crosslink of a run.

The router dials each end's sbn_link port (``fleet.RADIO_XLINK_BASE`` + instance) and
greets it with a hello naming the far end, so SBN there connects that peer. Frames are
SBN packed messages: a 13-byte header (body length, type, processor id, spacecraft id)
and the body.

Each tick the world sends, on the transmitter's truth channel, the link order (sim time,
pause) and an ``XLINK_GEOMETRY`` row per crosslink: range, light time, whether the ends
are in range and in line of sight, and the instructor's mode (``sim/crosslinks.py``). A
frame read between two ticks takes the earlier tick's state. While the link is up a frame
is in flight for the light time and is released on the first tick whose sim time reaches
its arrival; while it is down a relayed packet is dropped, and SBN's protocol and
subscription messages wait for the link, since SBN sends them only once per connection.
While the run is paused nothing is read.

Each tick the state of every crosslink goes out as ``TRUTH_XLINK`` on a PUB socket bound
at the transmitter's crosslink state port, which its truth gateway relays to the ground.

    python -m sim.crosslink_router --world-host world --link 0:isl:1:2:fsw-0:0:1:fsw-0
"""

from __future__ import annotations

import argparse
import signal
import socket
import struct
import sys
import time
from collections import deque
from dataclasses import dataclass, field

import zmq

from sim.crosslinks import MODES, unpack_geometry
from sim.fleet import ports
from sim.link_emulator import TOPIC_LINK_ORDER, read_link_order
from sim.lockstep import TOPIC_XLINK_GEOMETRY

TOPIC_TRUTH_XLINK = b"TRUTH_XLINK"
#: ``BSK_LINK/CrosslinkState`` field order.
XLINK_STATE_FMT = "<dQQQQQQQddQQQQQ"
#: SBN packed header: body length, message type, processor id, spacecraft id (big-endian).
SBN_HEADER = struct.Struct(">IBII")
SBN_APP_MSG = 0x03
#: sbn_link's hello: a module message type, so SBN's core never sees it.
SBN_LINK_HELLO = 0xA1
#: Message types the router never forwards: SBN module messages other than its own.
MODULE_MASK = 0x80
SPACECRAFT_ID = 0x42
ARRIVAL_SLACK_S = 1e-9
RETRY_S = 1.0
STATS_S = 30.0


@dataclass
class End:
    """One end of a crosslink: its flight computer and the connection to its sbn_link."""

    instance: int
    processor: int
    host: str
    sock: socket.socket | None = None
    buf: bytearray = field(default_factory=bytearray)
    tried: float = 0.0


@dataclass
class Flight:
    """One message crossing a link."""

    arrive_s: float
    to_tx: bool
    frame: bytes
    relay: bool


@dataclass
class Crosslink:
    """One crosslink's ends, latest geometry, messages in flight and counts."""

    index: int
    name: str
    tx: End
    rx: End
    sim_time_s: float = 0.0
    frame: int = 0
    range_m: float = 0.0
    delay_s: float = 0.0
    in_range: bool = False
    blocked: bool = False
    mode: str = "enforce"
    seen: bool = False
    flights: deque[Flight] = field(default_factory=deque)
    held: deque[tuple[bool, bytes]] = field(default_factory=deque)
    relay_passed: int = 0
    relay_dropped: int = 0
    control_passed: int = 0
    was_up: bool | None = None

    @property
    def up(self) -> bool:
        """Whether frames cross: the instructor's mode over range and line of sight."""
        if self.mode == "force-link":
            return True
        if self.mode == "outage" or not self.seen:
            return False
        return self.in_range and not self.blocked


def parse_link(spec: str) -> Crosslink:
    """Parse ``index:name`` and each end's ``instance:processor:host``, transmitter first."""
    index, name, tx, tx_cpu, tx_host, rx, rx_cpu, rx_host = spec.split(":")
    return Crosslink(
        index=int(index),
        name=name,
        tx=End(int(tx), int(tx_cpu), tx_host),
        rx=End(int(rx), int(rx_cpu), rx_host),
    )


def hello(peer_processor: int) -> bytes:
    """Return the hello that names the peer's processor id to an end's sbn_link."""
    return SBN_HEADER.pack(0, SBN_LINK_HELLO, peer_processor, SPACECRAFT_ID)


def relay_msgid(frame: bytes) -> int:
    """Return the CCSDS message id of the packet an SBN application frame carries."""
    body = frame[SBN_HEADER.size : SBN_HEADER.size + 2]
    return int.from_bytes(body, "big") & 0x1FFF if len(body) == 2 else 0


def split_frames(buf: bytearray) -> list[bytes]:
    """Remove and return every whole SBN frame at the front of ``buf``."""
    frames = []
    while len(buf) >= SBN_HEADER.size:
        body = SBN_HEADER.unpack_from(buf)[0]
        whole = SBN_HEADER.size + body
        if len(buf) < whole:
            break
        frames.append(bytes(buf[:whole]))
        del buf[:whole]
    return frames


class Router:
    """Every crosslink of a run."""

    def __init__(self, world_host: str, crosslinks: list[Crosslink]) -> None:
        """Connect to each transmitter's truth channel and bind its crosslink state PUB."""
        self.links = crosslinks
        self.paused = False
        self.stopping = False
        self._context = zmq.Context.instance()
        self._sub = self._context.socket(zmq.SUB)
        self._pubs: dict[int, zmq.Socket] = {}
        for tx in sorted({link.tx.instance for link in crosslinks}):
            self._sub.connect(f"tcp://{world_host}:{ports(tx).truth}")
            pub = self._context.socket(zmq.PUB)
            pub.bind(f"tcp://*:{ports(tx).xlink_state}")
            self._pubs[tx] = pub
        self._sub.setsockopt(zmq.SUBSCRIBE, TOPIC_XLINK_GEOMETRY)
        self._sub.setsockopt(zmq.SUBSCRIBE, TOPIC_LINK_ORDER)
        self._last_stats = time.monotonic()

    def _log(self, message: str) -> None:
        print(f"crosslink: {message}", flush=True)

    # ---- connections to the ends -----------------------------------------------------

    def _dial(self, link: Crosslink, end: End, peer: End) -> None:
        if end.sock is not None or time.monotonic() - end.tried < RETRY_S:
            return
        end.tried = time.monotonic()
        port = ports(end.instance).radio_xlink
        try:
            sock = socket.create_connection((end.host, port), timeout=0.5)
        except OSError:
            return
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.sendall(hello(peer.processor))
        sock.setblocking(False)
        end.sock, end.buf = sock, bytearray()
        self._log(f"{link.name}: connected to instance {end.instance} at {end.host}:{port}")

    def _drop(self, link: Crosslink, end: End, why: str) -> None:
        if end.sock is not None:
            end.sock.close()
        end.sock = None
        self._log(f"{link.name}: lost instance {end.instance} ({why}); reconnecting")

    def _read(self, link: Crosslink, end: End, to_tx: bool) -> None:
        if end.sock is None:
            return
        try:
            data = end.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError as exc:
            self._drop(link, end, str(exc))
            return
        if not data:
            self._drop(link, end, "closed")
            return
        end.buf.extend(data)
        for frame in split_frames(end.buf):
            self._carry(link, frame, to_tx)

    def _carry(self, link: Crosslink, frame: bytes, to_tx: bool) -> None:
        kind = frame[4]
        if kind & MODULE_MASK:
            return
        relay = kind == SBN_APP_MSG
        if link.up:
            link.flights.append(Flight(link.sim_time_s + link.delay_s, to_tx, frame, relay))
        elif relay:
            link.relay_dropped += 1
        else:
            link.held.append((to_tx, frame))

    def _deliver(self, link: Crosslink, flight: Flight) -> None:
        end = link.tx if flight.to_tx else link.rx
        if end.sock is None:
            if flight.relay:
                link.relay_dropped += 1
            return
        try:
            end.sock.setblocking(True)
            end.sock.sendall(flight.frame)
            end.sock.setblocking(False)
        except OSError as exc:
            self._drop(link, end, str(exc))
            return
        if flight.relay:
            link.relay_passed += 1
            self._log(
                f"{link.name}: relay 0x{relay_msgid(flight.frame):04X} delivered at sim "
                f"{link.sim_time_s:.3f} s"
            )
        else:
            link.control_passed += 1

    # ---- ticks ----------------------------------------------------------------------------

    def _tick(self, payload: bytes) -> None:
        order = read_link_order(payload)
        if order is None or order.landing:
            return  # a landing order comes ahead of its tick's geometry
        sim_time_s, self.paused = order.sim_time_s, order.held
        for link in self.links:
            link.sim_time_s = max(link.sim_time_s, sim_time_s)
            up = link.up
            if up != link.was_up:
                state = "up" if up else "down"
                self._log(
                    f"{link.name}: link {state} at sim {link.sim_time_s:.3f} s "
                    f"(range {link.range_m / 1000.0:.1f} km, mode {link.mode}, "
                    f"in range {link.in_range}, occluded {link.blocked})"
                )
                link.was_up = up
            if up:
                while link.held:
                    to_tx, frame = link.held.popleft()
                    link.flights.append(Flight(link.sim_time_s + link.delay_s, to_tx, frame, False))
            while link.flights and link.flights[0].arrive_s <= link.sim_time_s + ARRIVAL_SLACK_S:
                self._deliver(link, link.flights.popleft())
            self._publish(link)

    def _geometry(self, payload: bytes) -> None:
        t, frame, index, range_m, delay_s, in_range, blocked, mode = unpack_geometry(payload)
        for link in self.links:
            if link.index == index:
                link.sim_time_s, link.frame = max(link.sim_time_s, t), frame
                link.range_m, link.delay_s = range_m, delay_s
                link.in_range, link.blocked, link.mode = in_range, blocked, mode
                link.seen = True

    def _publish(self, link: Crosslink) -> None:
        ends = int(link.tx.sock is not None) + int(link.rx.sock is not None)
        row = struct.pack(
            XLINK_STATE_FMT,
            link.sim_time_s,
            link.frame,
            link.index,
            link.rx.instance,
            MODES.index(link.mode),
            int(link.up),
            int(link.in_range),
            int(link.blocked),
            link.range_m,
            link.delay_s,
            link.relay_passed,
            link.relay_dropped,
            link.control_passed,
            len(link.flights) + len(link.held),
            ends,
        )
        self._pubs[link.tx.instance].send_multipart([TOPIC_TRUTH_XLINK, row])

    def _drain_world(self) -> None:
        while True:
            try:
                topic, payload = self._sub.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                return
            if topic == TOPIC_XLINK_GEOMETRY:
                self._geometry(payload)
            elif topic == TOPIC_LINK_ORDER:
                self._tick(payload)

    def run(self) -> None:
        """Serve until stopped."""
        self._log(
            "up: "
            + ", ".join(
                f"{link.name} instance {link.tx.instance} -> {link.rx.instance}"
                for link in self.links
            )
        )
        while not self.stopping:
            poller = zmq.Poller()
            poller.register(self._sub, zmq.POLLIN)
            ends: dict[int, tuple[Crosslink, End, bool]] = {}
            for link in self.links:
                self._dial(link, link.tx, link.rx)
                self._dial(link, link.rx, link.tx)
                for end, to_tx in ((link.tx, False), (link.rx, True)):
                    if end.sock is not None and not self.paused:
                        poller.register(end.sock, zmq.POLLIN)
                        ends[end.sock.fileno()] = (link, end, to_tx)
            for item, _ in poller.poll(200):
                if item is self._sub:
                    self._drain_world()
                elif isinstance(item, int) and item in ends:
                    self._read(*ends[item])
            if time.monotonic() - self._last_stats >= STATS_S:
                self._last_stats = time.monotonic()
                for link in self.links:
                    self._log(
                        f"{link.name}: relayed {link.relay_passed}, dropped "
                        f"{link.relay_dropped}, control {link.control_passed}, in flight "
                        f"{len(link.flights) + len(link.held)}"
                    )

    def close(self) -> None:
        """Close every connection and socket."""
        for link in self.links:
            for end in (link.tx, link.rx):
                if end.sock is not None:
                    end.sock.close()
        self._sub.close(0)
        for pub in self._pubs.values():
            pub.close(0)


def main(argv: list[str] | None = None) -> int:
    """Run the router for the crosslinks named on the command line."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--world-host", required=True)
    ap.add_argument(
        "--link",
        action="append",
        required=True,
        help="index:name:tx_instance:tx_host:rx_instance:rx_host",
    )
    args = ap.parse_args(argv)
    router = Router(args.world_host, [parse_link(spec) for spec in args.link])

    def stop(*_: object) -> None:
        router.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        router.run()
    finally:
        router.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
