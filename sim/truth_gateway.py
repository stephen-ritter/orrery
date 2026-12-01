"""Truth gateway: one per vehicle, the ground-side door for Basilisk truth.

Subscribes the sim's ZMQ TRUTH channel (``:5590+20N``, instance-aware) and
serves it as a length-framed TCP stream on the vehicle's truth port
(``5150+2N``) for COSMOS's truth interface to dial. The payload is
**opaque**: the gateway stamps the ground-owned 4-byte header - packet id
from the ZMQ topic the frame arrived on (state=1, contact=2) - and forwards
the EDS-encoded container without decoding it; the generated defs stay the
single source of layout truth, exactly like the beacon path. The one field
it reads anywhere is ``Visible`` in the contact row - the verdict this door
enforces - and the one payload it writes itself is ``GATE_STATE_TLM`` (id 3),
its own state for the operator's glance; both layouts are pinned against the
generated defs by test.

The boundary is the link idiom, mirrored: truth is TELEMETRY-ONLY by
construction. Inbound bytes on the truth port are counted, refused, and
loudly logged - the same way ``gs_tcp`` treats commands on the beacon.
There is no truth uplink because truth has no actuators.

GROUND-LINK(b) makes the metaphor literal: this gateway ENFORCES the
verdict it carries. Out of contact it forwards nothing - a ground station
that cannot see the bird receives no truth about it either, the way a real
one would. The bypass law is the beacon gate's, identical by design (flag
file > boot env > enforce; a present-but-unparsable file says enforce);
force-link keeps frames flowing while the rows keep honestly saying LOS,
and the gate's own packet (id 3) says force-linked=1 while it lasts. The
indicator flows only while the wire is open: the silence of a closed door
IS the honest reading of enforce-out-of-contact. A vehicle that references
no station never emits contact rows, so this gate never arms and the truth
stream stays exactly what it has always been.

The gateway is a pure ZMQ observer: it never acks and never blocks the sim
(a PUB drops frames with no subscriber), so it is physics-neutral by
construction - the sim runs identically with the gateway up or down.
"""

from __future__ import annotations

import argparse
import os
import select
import signal
import socket
import struct
import sys
import time

import zmq

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_GATE_PACKET_ID,
    TRUTH_HEADER_BYTES,
    TRUTH_PACKET_ID,
)
from sim.fleet import ports
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT

assert TRUTH_HEADER_BYTES == 4  # frame contract below; defs say "field + 4"

HEARTBEAT_S = 30.0
CONTACT_FMT = "<dQQdd" + "ddddQ"  # verdict five + RF tail (GROUND-LINK(c)), 80 B
CONTACT_BYTES = struct.calcsize(CONTACT_FMT)
GATE_FMT = "<QQQdQQ"  # BSK_LINK/GateState, field order of the EDS container

# The truth socket carries bare containers under distinct topics; the only
# thing the gateway may read off a frame is WHICH topic delivered it. A topic
# that is not on this map is unknown: dropped loudly, never stamped.
PACKET_IDS = {TOPIC_TRUTH: TRUTH_PACKET_ID, TOPIC_TRUTH_CONTACT: TRUTH_CONTACT_PACKET_ID}

# The why-dark dictionary, same codes the defs' <States> name; a row beyond
# it obeys as dark and speaks as itself - the gateway must not launder an
# unknown code into yesterday's taxonomy.
DARK_WORDS = {0: "LINK", 1: "BELOW HORIZON", 2: "BELOW MARGIN"}


def gate_open(contact_seen: bool, dark_code: int, bypass: bool) -> bool:
    """The door law: unarmed (no station referenced) or LINK or bypassed.

    (GROUND-LINK c) The verdict the door obeys is the world's why-dark:
    both darknesses shut, LINK opens, and only LINK opens - an unknown
    code obeys as dark, because the defs' dictionary is the contract and
    a code beyond it is a drift the door must not launder into "open".
    A tie-less reference keeps the tail's zero sentinel (dark 0 while
    visible), so this is EXACTLY rung (b)'s law for every station-less-
    by-configuration flight. Fail-open before the first row is the
    ABSENCE law kept deliberately - see the C door's law comment; the
    two sentences are one law in two languages.

    Kept free of sockets and self so the same law the beacon gate runs in
    C is unit-testable here; the two must not drift.
    """
    return (not contact_seen) or dark_code == 0 or bypass


def read_gate_flag(path: str) -> tuple[bool, bool]:
    """Read the bypass flag: (force, present).

    A missing path or a missing file is ABSENCE - the boot env keeps its
    standing. A present-but-unparsable file is not absence: it speaks, and
    what it says is enforce. Forgetting can only make the bench more honest.
    """
    if not path:
        return False, False
    try:
        first = open(path, encoding="utf-8").readline().split()
    except OSError:
        return False, False
    return (first[0] == "force-link") if first else False, True


def pack_gate_state(
    force_linked: bool,
    source: int,
    last_visible: bool,
    verdict_sim_time_s: float,
    rows_seen: int,
    frames_dropped: int,
) -> bytes:
    """Encode GATE_STATE_TLM's payload per the EDS container - pinned by test.

    Field order and types mirror ``BSK_LINK/GateState`` exactly; the golden
    test decodes this through the generated def's byte offsets, so the two
    cannot drift apart silently.
    """
    return struct.pack(
        GATE_FMT,
        1 if force_linked else 0,
        source,
        1 if last_visible else 0,
        verdict_sim_time_s,
        rows_seen,
        frames_dropped,
    )


def build_frame(payload: bytes, packet_id: int = TRUTH_PACKET_ID) -> bytes:
    """Ground header + opaque payload: [id][reserved][u16 BE length][payload].

    Length convention mirrors the flight beacon's CCSDS field semantics for
    COSMOS's length protocol: the field counts the octets AFTER the header,
    total = field + 4 (constant_field_length).
    """
    return struct.pack(">BBH", packet_id, 0, len(payload)) + payload


class TruthGateway:
    """One ZMQ subscriber in, N TCP clients out, per vehicle."""

    def __init__(self, instance: int, name: str = "") -> None:
        """Bind the truth TCP port and dial this instance's ZMQ truth PUB."""
        block = ports(instance)
        self.label = name or f"instance{instance}"
        self.frames = 0
        self.stray_bytes = 0
        self.stray_warned = False
        self.slow_drops = 0
        self._stopping = False
        self.unknown_topics: set[bytes] = set()

        # --- contact gate (GROUND-LINK b), same law as the beacon gate -----
        self.flag_path = os.environ.get("ORRERY_LINK_GATE_FILE", "")
        self.bypass = os.environ.get("ORRERY_LINK_GATE", "") == "force-link"
        self.bypass_source = 1 if self.bypass else 0  # 0 default, 1 env, 2 file
        self.contact_seen = False
        self.visible = False
        self.dark_code = 0
        self.verdict_sim_time_s = 0.0
        self.rows_seen = 0
        self.frames_dropped = 0
        self._last_flag_check = 0.0
        self._last_gate_emit = 0.0
        self._short_row_warned = False

        self._context = zmq.Context.instance()
        self._sub = self._context.socket(zmq.SUB)
        self._sub.connect(f"tcp://127.0.0.1:{block.truth}")
        # Subscribe-all, route-by-topic: "TRUTH" is a PREFIX of "TRUTH_CONTACT",
        # so topic-prefix filters here would double-book the contact frame.
        # The socket carries truth packets and nothing else; the per-frame
        # PACKET_IDS lookup below is what decides what gets stamped.
        self._sub.setsockopt(zmq.SUBSCRIBE, b"")

        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("0.0.0.0", block.truth_tcp))
        self._server.listen(4)
        self._server.setblocking(False)

        self._poller = select.poll()
        self._poller.register(self._server.fileno(), select.POLLIN)
        # NB: the SUB socket is NOT fd-polled (see run()); _drain_sub owns it.
        self._clients: dict[int, socket.socket] = {}
        self._log(
            f"truth gateway up: zmq tcp://127.0.0.1:{block.truth} -> "
            f"tcp 0.0.0.0:{block.truth_tcp} (telemetry-only); link gate "
            f"{'FORCE-LINK' if self.bypass else 'enforce'} boot, flag file "
            f"{self.flag_path or 'unset'} (arms only on a contact row)"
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
        """Inbound bytes on the truth port are refused, never acted on."""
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

        The sockets are nonblocking, so a ``sendall`` interrupted by a full
        buffer raises mid-frame and leaves the stream desynchronized - the
        root cause found by the TRUTH-WIRE-HOST audit (2026-12-01): a
        slow host reader was handed a truncated header (it looked like a
        "10-byte handshake") followed by misaligned bytes that parse as
        nothing. The comment here used to say "would block = dead peer"
        while the code said otherwise by continuing. Now the code agrees:
        a peer whose buffer filled is not reading; it is dropped loudly,
        so every SURVIVING client keeps a stream whose framing is total.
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

    def _open(self) -> bool:
        return gate_open(self.contact_seen, self.dark_code, self.bypass)

    def _emit_gate_state(self) -> None:
        """The indicator rides the wire only while the wire is open."""
        self._last_gate_emit = time.monotonic()
        self._broadcast(
            build_frame(
                pack_gate_state(
                    self.bypass,
                    self.bypass_source,
                    self.visible,
                    self.verdict_sim_time_s,
                    self.rows_seen,
                    self.frames_dropped,
                ),
                TRUTH_GATE_PACKET_ID,
            )
        )

    def _service_gate(self) -> None:
        """~1 Hz flag re-read plus the indicator heartbeat."""
        now = time.monotonic()
        if now - self._last_flag_check >= 1.0:
            self._last_flag_check = now
            force, present = read_gate_flag(self.flag_path)
            if present and force != self.bypass:
                self.bypass = force
                self.bypass_source = 2
                self._log(
                    f"LINK GATE bypass {'ENGAGED' if force else 'released'} (flag file): "
                    + (
                        "comms forced while the horizon may disagree"
                        if force
                        else "back to the verdict"
                    )
                )
                if self._open():
                    self._emit_gate_state()  # the indicator change must show at once
        if self.contact_seen and self._open() and now - self._last_gate_emit >= HEARTBEAT_S:
            self._emit_gate_state()

    def _note_contact_row(self, payload: bytes) -> None:
        """Read the verdict BEFORE deciding this row's own fate (ordering law).

        The row announcing the dark - horizon OR margin - is itself
        swallowed: a radio does not deliver the telegram saying 'we just
        fell below the noise floor' - while the row announcing the return
        crosses first, because reacquisition announcing itself is how
        reacquisition looks. Identical ordering to the beacon gate.
        """
        if len(payload) != CONTACT_BYTES:
            if not self._short_row_warned:
                self._short_row_warned = True
                self._log(f"REFUSING contact row of unexpected size {len(payload)} B")
            return
        (
            sim_time_s,
            _frame,
            visible,
            _el,
            _rng,
            cnr_db,
            margin_db,
            _rx,
            _fspl,
            dark_code,
        ) = struct.unpack(CONTACT_FMT, payload)
        was = self._open()
        self.rows_seen += 1
        self.verdict_sim_time_s = sim_time_s
        if (
            self.contact_seen
            and self.dark_code != 0
            and int(dark_code) != 0
            and int(dark_code) != self.dark_code
        ):
            # The note law, identical to the C door: dark-to-dark keeps the
            # door shut but changes the story; say the story, change nothing.
            old_word = DARK_WORDS.get(self.dark_code, "UNKNOWN DARK")
            new_word = DARK_WORDS.get(int(dark_code), "UNKNOWN DARK")
            self._log(
                f"LINK GATE dark REASON {old_word} -> {new_word} "
                f"(cnr={cnr_db:.1f} dB, margin={margin_db:.1f} dB)"
            )
        self.visible = bool(visible)
        self.dark_code = int(dark_code)
        armed_now = not self.contact_seen
        self.contact_seen = True
        if armed_now:
            self._log("LINK GATE armed: the world now speaks of the horizon")
        now = self._open()
        if was and not now:
            self._log(
                f"LINK GATE OUT OF CONTACT ({DARK_WORDS.get(dark_code, 'UNKNOWN DARK')}): "
                f"the truth stream goes dark (cnr={cnr_db:.1f} dB, "
                f"margin={margin_db:.1f} dB)"
            )
        elif not was and now:
            self._log(f"LINK GATE IN CONTACT: truth restored (cnr={cnr_db:.1f} dB)")
            self._emit_gate_state()

    def request_stop(self) -> None:
        """Ask the pump to finish: same exit path SIGTERM takes, in-process.

        The yard never calls this (containers die on signals); the tests
        that exercise the broadcast law do, and a gateway that cannot stop
        is a gateway whose ports die with the pytest process.
        """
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

        Frames flow gateway-ward only; nothing checks. The ZMQ side is
        DRAINED nonblocking every iteration, not polled by
        fd: ``select.poll`` on a pyzmq fd demonstrably misses readiness
        (measured in the field here - ``zmq.EVENTS`` said POLLIN while the
        fd poll reported nothing). The socket's own state is the truth;
        that is why pyzmq exposes EVENTS in the first place.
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
            self._service_gate()
            if time.monotonic() - last_beat >= HEARTBEAT_S:
                last_beat = time.monotonic()
                if self.frames or self._clients:
                    self._log(
                        f"frames={self.frames} dropped_closed_gate={self.frames_dropped} "
                        f"clients={len(self._clients)} stray_inbound_bytes={self.stray_bytes}"
                    )
        self.close()

    def _drain_sub(self) -> None:
        """Take every queued truth frame; never block the pump on ZMQ.

        The gate decides AFTER the verdict is read (see _note_contact_row):
        out of contact nothing crosses, and what was suppressed is counted -
        the drop ledger is the door's own testimony.
        """
        while True:
            try:
                topic, payload = self._sub.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return
            packet_id = PACKET_IDS.get(topic)
            if packet_id is None:
                # An unmapped topic is a contract break, not a packet: counted
                # nowhere, stamped as nothing, and said out loud when first met.
                if topic not in self.unknown_topics:
                    self.unknown_topics.add(topic)
                    self._log(f"REFUSING frames on unknown truth topic {topic!r}")
                continue
            if packet_id == TRUTH_CONTACT_PACKET_ID:
                self._note_contact_row(payload)
            if not self._open():
                self.frames_dropped += 1
                continue
            self.frames += 1
            self._broadcast(build_frame(payload, packet_id))


def main(argv: list[str] | None = None) -> int:
    """Entry point: fleet.sh starts one gateway per vehicle with --instance."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to serve")
    ap.add_argument("--name", default="", help="vehicle name for log lines")
    args = ap.parse_args(argv)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    TruthGateway(args.instance, args.name).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
