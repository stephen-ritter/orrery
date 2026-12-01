"""TRUTH-WIRE-HOST integration: the broadcast law and the operator reader.

The audit (2026-12-01) found the gateway could hand a slow peer a mid-frame
truncation (the "10-byte handshake" the owner saw), and the tree held no
framing-correct reader at all. These tests are in-process loopback: real
gateway, real TCP, fake world publishing real EDS truth frames. High
instance slots (9, 10) keep the operational fleet's blocks (0, 1) untouched.
"""

from __future__ import annotations

import socket
import threading
import time

import pytest
import zmq

from codegen.eds2cosmos import TRUTH_GATE_PACKET_ID, TRUTH_PACKET_ID
from sim.eds_link import encode_truth_state
from sim.fleet import ports
from sim.lockstep import TOPIC_TRUTH
from sim.truth_client import (
    TruthClientError,
    TruthRow,
    connect,
    decode_truth,
    read_frames,
    separation,
)
from sim.truth_gateway import (
    TruthGateway,
    build_frame,
    pack_gate_state,
)

TRUTH_BYTES = 176  # BSK_LINK/TruthState, the edslink-audited length


def _truth_payload(t: float, x: float = 7.0e6) -> bytes:
    return bytes(
        encode_truth_state(
            sim_time_s=t,
            r_bn_n=(x, 0.0, 0.0),
            v_bn_n=(0.0, 7.4e3, 0.0),
            sigma_bn=(0.0, 0.0, 0.0, 1.0),
            omega_bn_b=(0.0, 0.0, 0.0),
        )
    )


def test_live_stream_is_frame_aligned_and_decodable() -> None:
    """A healthy reader gets whole frames in order - the fix, witnessed."""
    gw, pub = _start(9)
    try:
        sock = connect("127.0.0.1", ports(9).truth_tcp, timeout_s=5.0)
        stop = threading.Event()

        def feed() -> None:
            n = 0
            while not stop.is_set():
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(1.0 + n)])
                n += 1
                time.sleep(0.02)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            frames = read_frames(sock, want=3, timeout_s=15.0)
        finally:
            stop.set()
            feeder.join(timeout=2)
        truths = [f for f in frames if f.packet_id == TRUTH_PACKET_ID]
        assert len(truths) == 3
        assert all(len(f.payload) == TRUTH_BYTES for f in truths)
        rows = [decode_truth(f.payload) for f in truths]
        assert rows == sorted(rows, key=lambda r: r.sim_time_s)
    finally:
        _stop(gw)


def test_slow_peer_is_dropped_not_desynchronized() -> None:
    """The broadcast law: a full peer buffer costs THAT peer, never framing.

    The slow client asks for a tiny receive buffer and never reads; once
    its window fills, the gateway must drop it (counter moves, log names
    it) while the healthy peer's stream stays perfectly aligned - which
    is exactly what the old ``continue`` on BlockingIOError could not
    promise, and the root cause of the operator's "10-byte handshake".
    """
    gw, pub = _start(10)
    try:
        slow = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        slow.connect(("127.0.0.1", ports(10).truth_tcp))
        good = connect("127.0.0.1", ports(10).truth_tcp, timeout_s=5.0)

        n = 0
        deadline = time.monotonic() + 25.0
        while gw.slow_drops == 0 and time.monotonic() < deadline:
            for _ in range(20):
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(100.0 + n)])
                n += 1
            time.sleep(0.03)
        assert gw.slow_drops >= 1, "the slow peer was never dropped - the old bug lives"

        stop = threading.Event()

        def feed() -> None:
            k = n
            while not stop.is_set():
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(200.0 + k)])
                k += 1
                time.sleep(0.02)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            frames = read_frames(good, want=5, timeout_s=15.0)
        finally:
            stop.set()
            feeder.join(timeout=2)
        truths = [f for f in frames if f.packet_id == TRUTH_PACKET_ID]
        assert all(len(f.payload) == TRUTH_BYTES for f in truths)
        # aligned ORIGIN, not just aligned lengths: times descend strictly
        rows = [decode_truth(f.payload) for f in truths]
        assert rows == sorted(rows, key=lambda r: r.sim_time_s)
    finally:
        slow.close()
        _stop(gw)


def test_silence_names_the_gate() -> None:
    """Zero frames must teach: a shut door is REPORTED as a shut door."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def speak_then_silence() -> None:
        client, _ = server.accept()
        gate = pack_gate_state(
            force_linked=False,
            source=0,
            last_visible=False,
            verdict_sim_time_s=42.0,
            rows_seen=7,
            frames_dropped=3,
        )
        client.sendall(build_frame(gate, packet_id=TRUTH_GATE_PACKET_ID))
        time.sleep(3.0)
        client.close()
        server.close()

    threading.Thread(target=speak_then_silence, daemon=True).start()
    sock = connect("127.0.0.1", port, timeout_s=5.0)
    with pytest.raises(TruthClientError) as refused:
        read_frames(sock, want=1, timeout_s=1.5)
    message = str(refused.value)
    assert "force_linked=False" in message
    assert "last_visible=False" in message
    assert "dropped_at_closed_gate=3" in message


def test_separation_math_is_frame_matched() -> None:
    """100 m along +X with a pure cross-range drift: sep 100, radial 0."""
    chief = TruthRow(
        sim_time_s=5.0,
        r_bn_n=(7.0e6, 0.0, 0.0),
        v_bn_n=(0.0, 7.4e3, 0.0),
        sigma_bn=(0.0, 0.0, 0.0, 1.0),
        omega_bn_b=(0.0, 0.0, 0.0),
    )
    deputy = TruthRow(
        sim_time_s=5.0,
        r_bn_n=(7.0e6 + 100.0, 0.0, 0.0),
        v_bn_n=(0.0, 7.4e3 + 0.0073, 0.0),
        sigma_bn=(0.0, 0.0, 0.0, 1.0),
        omega_bn_b=(0.0, 0.0, 0.0),
    )
    s = separation(chief, deputy)
    assert s["rng_m"] == pytest.approx(100.0)
    assert s["radial_mps"] == pytest.approx(0.0, abs=1e-9)
    assert s["rel_speed_mps"] == pytest.approx(0.0073)


# --- helpers (kept module-local; fixtures with args do not buy clarity here)


def _start(instance: int) -> tuple[TruthGateway, zmq.Socket]:
    context = zmq.Context.instance()
    pub = context.socket(zmq.PUB)
    pub.bind(f"tcp://127.0.0.1:{ports(instance).truth}")
    gw = TruthGateway(instance=instance, name=f"test{instance}")
    thread = threading.Thread(target=gw.run, daemon=True)
    thread.start()
    time.sleep(0.4)  # SUB connect + slow-joiner grace
    return gw, pub


def _stop(gw: TruthGateway) -> None:
    gw.request_stop()
    time.sleep(0.2)  # the pump closes its own sockets on exit
