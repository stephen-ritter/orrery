"""Truth relay: forwards one vehicle's Basilisk truth to ground clients.

Subscribes to the simulation's ZMQ truth channel (``:5590+20N``) and, with
``--link-host``, the link emulator's state (``:5592+20N``), and serves a
length-framed TCP stream on the vehicle's truth port (``5150+2N``). Telemetry
only and never gated by contact: inbound bytes are ignored.
"""

from __future__ import annotations

import argparse
import select
import signal
import socket
import struct
import sys
import time

import zmq

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_HEADER_BYTES,
    TRUTH_LINK_PACKET_ID,
    TRUTH_PACKET_ID,
    TRUTH_XLINK_PACKET_ID,
)
from sim.crosslink_router import TOPIC_TRUTH_XLINK
from sim.fleet import Ports, ports
from sim.link_emulator import TOPIC_LINK_ORDER, TOPIC_TRUTH_LINK
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT, TOPIC_XLINK_GEOMETRY

assert TRUTH_HEADER_BYTES == 4  # length field counts octets after the 4-byte header

HEARTBEAT_S = 30.0
# Packet id per ZMQ topic; frames on any other topic are dropped and logged.
PACKET_IDS = {
    TOPIC_TRUTH: TRUTH_PACKET_ID,
    TOPIC_TRUTH_CONTACT: TRUTH_CONTACT_PACKET_ID,
    TOPIC_TRUTH_LINK: TRUTH_LINK_PACKET_ID,
    TOPIC_TRUTH_XLINK: TRUTH_XLINK_PACKET_ID,
}
#: Topics on the truth channel addressed to the link service, not to the ground.
NOT_RELAYED = frozenset({TOPIC_LINK_ORDER, TOPIC_XLINK_GEOMETRY})


def build_frame(payload: bytes, packet_id: int = TRUTH_PACKET_ID) -> bytes:
    """Frame a payload as [id][reserved][u16 BE length][payload].

    The length counts octets after the 4-byte header, as COSMOS's length protocol expects.
    """
    return struct.pack(">BBH", packet_id, 0, len(payload)) + payload


class TruthGateway:
    """One ZMQ subscriber in, N TCP clients out, per vehicle."""

    def __init__(
        self, instance: int, name: str = "", block: Ports | None = None, link_host: str = ""
    ) -> None:
        """Bind the truth TCP port; connect the truth PUB and, given a host, the link state."""
        block = block or ports(instance)
        self.label = name or f"instance{instance}"
        self.frames = 0
        self.stray_bytes = 0
        self.stray_warned = False
        self.slow_drops = 0
        self._stopping = False
        self.unknown_topics: set[bytes] = set()

        self._context = zmq.Context.instance()
        self._sub = self._context.socket(zmq.SUB)
        self._sub.connect(f"tcp://127.0.0.1:{block.truth}")
        if link_host:
            self._sub.connect(f"tcp://{link_host}:{block.link_state}")
            self._sub.connect(f"tcp://{link_host}:{block.xlink_state}")
        # Subscribe to all topics: "TRUTH" is a prefix of the others, so a prefix
        # filter would deliver their frames twice. PACKET_IDS routes them.
        self._sub.setsockopt(zmq.SUBSCRIBE, b"")

        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("0.0.0.0", block.truth_tcp))
        self._server.listen(4)
        self._server.setblocking(False)

        self._poller = select.poll()
        self._poller.register(self._server.fileno(), select.POLLIN)
        # The SUB socket is drained in _drain_sub, not fd-polled.
        self._clients: dict[int, socket.socket] = {}
        self._log(
            f"truth gateway up: zmq tcp://127.0.0.1:{block.truth} -> "
            f"tcp 0.0.0.0:{block.truth_tcp} (telemetry-only); link state from "
            + (f"tcp://{link_host}:{block.link_state}" if link_host else "nowhere")
        )

    def _log(self, message: str) -> None:
        print(f"[truth {self.label}] {message}", flush=True)

    def _accept(self) -> None:
        try:
            client, addr = self._server.accept()
        except OSError:
            return
        client.setblocking(False)
        self._clients[client.fileno()] = client
        self._poller.register(client.fileno(), select.POLLIN)
        self._log(f"truth client connected from {addr} ({len(self._clients)} now)")

    def _drop(self, fd: int) -> None:
        client = self._clients.pop(fd, None)
        if client is None:
            return
        try:
            self._poller.unregister(fd)
        except (KeyError, OSError):
            pass
        try:
            client.close()
        except OSError:
            pass

    def _serve_client_read(self, fd: int) -> None:
        """Read and discard inbound bytes on the truth port."""
        client = self._clients[fd]
        try:
            data = client.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._log("truth client disconnected")
            self._drop(fd)
            return
        if data:
            self.stray_bytes += len(data)
            if not self.stray_warned:
                self.stray_warned = True
                self._log(
                    f"REFUSING {len(data)} inbound bytes on the truth port: "
                    "this interface is telemetry-only (no truth uplink exists)"
                )
        elif not data:
            self._log("truth client disconnected")
            self._drop(fd)

    def _broadcast(self, frame: bytes) -> None:
        """Send one frame to every client, whole or not at all.

        A client whose socket buffer is full is dropped, since a partial send
        would desynchronize its stream.
        """
        for fd in list(self._clients):
            try:
                self._clients[fd].sendall(frame)
            except (BlockingIOError, InterruptedError):
                self.slow_drops += 1
                self._log(
                    f"dropping slow truth client fd={fd}: its buffer filled "
                    "mid-frame; a partial stream is worse than no stream"
                )
                self._drop(fd)
            except OSError as exc:
                self._log(f"broadcast to fd={fd} failed: {exc}; dropping")
                self._drop(fd)

    def request_stop(self) -> None:
        """Stop the pump loop in-process, as SIGTERM does; used by tests."""
        self._stopping = True

    def close(self) -> None:
        """Release every socket: clients, server, SUB."""
        for fd in list(self._clients):
            self._drop(fd)
        try:
            self._server.close()
        except OSError:
            pass
        self._sub.close()

    def run(self) -> None:
        """Pump until SIGTERM or ``request_stop``.

        The ZMQ socket is drained nonblocking each iteration because
        ``select.poll`` on a pyzmq fd can miss readiness.
        """
        last_beat = time.monotonic()
        while not self._stopping:
            for fd, event in self._poller.poll(50):
                if not event & select.POLLIN:
                    continue
                if fd == self._server.fileno():
                    self._accept()
                elif fd in self._clients:
                    self._serve_client_read(fd)
            self._drain_sub()
            if time.monotonic() - last_beat >= HEARTBEAT_S:
                last_beat = time.monotonic()
                if self.frames or self._clients:
                    self._log(
                        f"frames={self.frames} clients={len(self._clients)} "
                        f"stray_inbound_bytes={self.stray_bytes}"
                    )
        self.close()

    def _drain_sub(self) -> None:
        """Forward queued truth frames without blocking."""
        while True:
            try:
                topic, payload = self._sub.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return
            if topic in NOT_RELAYED:
                continue
            packet_id = PACKET_IDS.get(topic)
            if packet_id is None:
                # Log an unknown topic once and drop its frames.
                if topic not in self.unknown_topics:
                    self.unknown_topics.add(topic)
                    self._log(f"REFUSING frames on unknown truth topic {topic!r}")
                continue
            self.frames += 1
            self._broadcast(build_frame(payload, packet_id))


def main(argv: list[str] | None = None) -> int:
    """Run one gateway; the world service starts one per spacecraft with --instance."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to serve")
    ap.add_argument("--name", default="", help="vehicle name for log lines")
    ap.add_argument("--link-host", default="", help="host of the link emulator's state PUB")
    args = ap.parse_args(argv)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    TruthGateway(args.instance, args.name, link_host=args.link_host).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
