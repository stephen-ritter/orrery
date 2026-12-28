"""The ground link emulator: its open rule, its framing, and frames crossing it over loopback."""

from __future__ import annotations

import dataclasses
import json
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import zmq

from control.cli import LINK_MODES
from sim import gcc_link
from sim.fleet import Ports, ports
from sim.ground_probe import build_cmd
from sim.link_emulator import (
    CONTACT_FMT,
    LINK_STATE_FMT,
    MODES,
    TOPIC_LINK_ORDER,
    TOPIC_TRUTH_CONTACT,
    TOPIC_TRUTH_LINK,
    TX_BUFFER_BYTES,
    CfdpReader,
    FrameReader,
    InFlight,
    LinkEmulator,
    LinkOrder,
    downlink_rate,
    link_open,
    one_way_delay,
    pack_link_order,
    pack_link_state,
    read_link_order,
)

FreePorts = Callable[[int], list[int]]
#: GS_TCP_RESYNC's message id in the mission EDS.
RESYNC = 0x18DC


def _tlm(msgid: int, body: bytes) -> bytes:
    """A CCSDS telemetry packet with ``body`` after the primary header."""
    return msgid.to_bytes(2, "big") + b"\xc0\x00" + (len(body) - 1).to_bytes(2, "big") + body


def _access(t: float, dark_code: int, rate_bps: float = 0.0, light_time_s: float = 0.0) -> bytes:
    return struct.pack(
        CONTACT_FMT,
        t,
        int(t),
        int(dark_code != 1),
        30.0,
        900.0,
        0,
        0,
        0,
        0,
        dark_code,
        rate_bps,
        light_time_s,
    )


def test_the_cli_offers_the_modes_the_emulator_knows() -> None:
    """The control CLI's mode list is the emulator's."""
    assert LINK_MODES == MODES


def test_each_mode_opens_the_directions_it_names() -> None:
    """ENFORCE follows access; force-link opens, outage closes, one-way losses close one side."""
    assert link_open("enforce", True, True) == (True, True)
    assert link_open("enforce", True, False) == (False, False)
    assert link_open("enforce", False, False) == (True, True), "no access row yet: open"
    for access in (True, False):
        assert link_open("force-link", True, access) == (True, True)
        assert link_open("outage", True, access) == (False, False)
    assert link_open("uplink-loss", True, True) == (False, True)
    assert link_open("downlink-loss", True, True) == (True, False)
    assert link_open("uplink-loss", True, False) == (False, False)


def test_a_link_order_round_trips_and_refuses_a_bad_length() -> None:
    """The order carries mode, pause, resyncs, time, delay and landing; unknown modes enforce."""
    order = LinkOrder("outage", True, 3, 42.5, 0.0, 2.5, True)
    assert read_link_order(pack_link_order(order)) == order
    assert read_link_order(pack_link_order(LinkOrder())) == LinkOrder()
    unknown = struct.pack("<QQQdddQ", 99, 0, 0, 0.0, 1.0, -1.0, 0)
    assert read_link_order(unknown) == LinkOrder()
    assert read_link_order(b"\x00" * 3) is None


def test_the_delay_is_the_fixed_override_else_the_scaled_light_time() -> None:
    """A fixed delay wins at any range; a scale multiplies the light time, 0 turns it off."""
    assert one_way_delay(1.28) == 1.28
    assert one_way_delay(1.28, 2.0) == 2.56
    assert one_way_delay(1.28, 0.0) == 0.0
    assert one_way_delay(1.28, 2.0, 5.0) == 5.0
    assert one_way_delay(0.003, 1.0, 0.0) == 0.0


def test_frames_in_flight_arrive_in_order_on_the_tick_that_reaches_them() -> None:
    """Each frame waits its delay; a shorter delay never overtakes the frame ahead of it."""
    flight = InFlight()
    first = flight.push(10.0, 2.5, b"a", "command", 1)
    second = flight.push(11.0, 0.5, b"b", "command", 2)
    third = flight.push(11.0, 3.0, b"c", "command", 3)
    assert (first.arrival_s, second.arrival_s, third.arrival_s) == (12.5, 12.5, 14.0)
    assert flight.next_due_s == 12.5
    assert flight.due(12.0) == []
    assert [f.count for f in flight.due(13.0)] == [1, 2]
    assert flight.next_due_s == 14.0 and len(flight) == 1
    assert [f.count for f in flight.due(14.0)] == [3]
    assert flight.next_due_s == 0.0 and len(flight) == 0


def test_arrivals_never_run_backwards_when_the_delay_shrinks() -> None:
    """Arrival times are monotonic per direction, whatever the delay does between sends."""
    flight = InFlight()
    delays = [5.0, 1.0, 0.0, 3.0, 0.2, 0.0]
    arrivals = [flight.push(float(t), d, b"x", "tlm").arrival_s for t, d in enumerate(delays)]
    assert arrivals == sorted(arrivals), arrivals
    assert arrivals[1] == arrivals[2] == 5.0


def test_frames_split_whole_with_and_without_a_command_count() -> None:
    """Counted and bare commands split on the CCSDS length, across arbitrary chunking."""
    one = gcc_link.stamp(7) + build_cmd(0x1882, 0)
    two = build_cmd(0x1882, 1, b"\x01\x02\x03")
    stream = one + two
    reader = FrameReader(prefixed=True)
    got: list[bytes] = []
    for i in range(len(stream)):
        got += reader.feed(stream[i : i + 1])
    assert got == [one, two]
    assert not reader.buffer
    down = FrameReader(prefixed=False)
    packet = _tlm(0x08DA, b"x" * 48)
    assert down.feed(packet[:5]) == []
    assert down.feed(packet[5:] + packet) == [packet, packet]


def _segment(pdu: bytes) -> bytes:
    """One cf_tcp segment: length, stream id 1, then the PDU."""
    return (len(pdu) + 4).to_bytes(4, "big") + (1).to_bytes(4, "big") + pdu


def test_cfdp_segments_split_whole_and_refuse_a_bad_length() -> None:
    """A CFDP segment is returned only when complete; a length cf_tcp refuses raises."""
    one, two = _segment(b"\x01" * 20), _segment(b"\x02" * 300)
    reader = CfdpReader()
    assert reader.feed(one[:6]) == []
    assert reader.feed(one[6:] + two[:10]) == [one]
    assert reader.feed(two[10:]) == [two]
    with pytest.raises(ValueError, match="length"):
        CfdpReader().feed((5000).to_bytes(4, "big") + b"\0" * 8)


def test_link_state_packs_the_eds_layout() -> None:
    """LinkState is nineteen 8-byte fields, mode first, in MODES order, receipts last."""
    payload = pack_link_state(
        "downlink-loss",
        True,
        True,
        False,
        12.5,
        9,
        (1, 2, 3, 4),
        (9600.0, 512, 7, 0.5),
        (1.25, 2, 40, 14.0),
        3,
    )
    assert len(payload) == struct.calcsize(LINK_STATE_FMT) == 152
    assert struct.unpack(LINK_STATE_FMT, payload) == (
        4,
        1,
        1,
        0,
        12.5,
        9,
        1,
        2,
        3,
        4,
        9600.0,
        512,
        7,
        0.5,
        1.25,
        2,
        40,
        14.0,
        3,
    )


def test_the_downlink_rate_is_the_highest_step_the_margin_reaches() -> None:
    """A margin picks the step with the highest floor at or below it; below every step, 0."""
    steps = [(3.0, 9600.0), (10.0, 64000.0), (0.0, 1200.0)]
    assert downlink_rate(steps, 12.0) == 64000.0
    assert downlink_rate(steps, 10.0) == 64000.0
    assert downlink_rate(steps, 5.0) == 9600.0
    assert downlink_rate(steps, 0.5) == 1200.0
    assert downlink_rate(steps, -1.0) == 0.0
    assert downlink_rate([], 20.0) == 0.0


class _Bench:
    """A link emulator between a fake world, a fake gs_tcp and one ground client."""

    def __init__(self, tmp_path: Path, free_ports: FreePorts) -> None:
        down, up, truth, state, radio_down, radio_up, cfdp, radio_cfdp = free_ports(8)
        block: Ports = dataclasses.replace(
            ports(0),
            downlink=down,
            uplink=up,
            truth=truth,
            link_state=state,
            radio_downlink=radio_down,
            radio_uplink=radio_up,
            cfdp=cfdp,
            radio_cfdp=radio_cfdp,
        )
        self.context = zmq.Context.instance()
        self.world = self.context.socket(zmq.PUB)
        self.world.bind(f"tcp://127.0.0.1:{truth}")
        self.radio_down = socket.create_server(("127.0.0.1", radio_down))
        self.radio_up = socket.create_server(("127.0.0.1", radio_up))
        self.radio_cfdp = socket.create_server(("127.0.0.1", radio_cfdp))
        self.mode = "enforce"
        self.held = False
        self.light_time_s = 0.0
        self.delay_scale = 1.0
        self.delay_fixed_s = -1.0
        self.emulator = LinkEmulator(
            "chief",
            block,
            "127.0.0.1",
            "127.0.0.1",
            bind_host="127.0.0.1",
            resync_msgid=RESYNC,
            commands=tmp_path / "commands.jsonl",
        )
        self.commands = tmp_path / "commands.jsonl"
        self.resyncs = 0
        self.up = up
        self.state = self.context.socket(zmq.SUB)
        self.state.connect(f"tcp://127.0.0.1:{state}")
        self.state.setsockopt(zmq.SUBSCRIBE, TOPIC_TRUTH_LINK)
        self.thread = threading.Thread(target=self.emulator.run, daemon=True)
        self.thread.start()
        self.radio_down.settimeout(5)
        self.radio_up.settimeout(5)
        self.radio_cfdp.settimeout(5)
        self.gs_down, _ = self.radio_down.accept()
        self.gs_up, _ = self.radio_up.accept()
        self.cf_tcp, _ = self.radio_cfdp.accept()
        self.gs_up.settimeout(0.5)
        self.cf_tcp.settimeout(0.5)
        self.ground_cfdp = socket.create_connection(("127.0.0.1", cfdp), timeout=5)
        self.ground_cfdp.settimeout(0.5)
        self.ground_down = socket.create_connection(("127.0.0.1", down), timeout=5)
        self.ground_up = socket.create_connection(("127.0.0.1", up), timeout=5)
        self.ground_down.settimeout(0.5)
        time.sleep(0.5)  # ZMQ subscription and client accepts settle
        self.t = 0.0
        self.ahead_s = 0.0  # how far landings since the last tick have moved the time

    def tick(self, dark_code: int, landing: bool = True) -> None:
        """Publish one tick's link orders and access row, as the world does, and wait for them.

        Without ``landing`` the world has not heard of the commands due by this tick.
        """
        self.t += 1.0
        self.ahead_s = 0.0
        before = self.emulator.rows_seen
        if landing:
            self.world.send_multipart([TOPIC_LINK_ORDER, self._order(landing=True)])
        self.world.send_multipart([TOPIC_LINK_ORDER, self._order()])
        self.world.send_multipart(
            [TOPIC_TRUTH_CONTACT, _access(self.t, dark_code, light_time_s=self.light_time_s)]
        )
        deadline = time.monotonic() + 5
        while self.emulator.rows_seen == before and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.emulator.rows_seen > before, "the emulator never read the access row"

    def tick_at_rate(self, rate_bps: float, step_s: float = 1.0) -> None:
        """Publish one in-contact tick ``step_s`` later whose access row caps the downlink."""
        self.t += step_s
        self.ahead_s = 0.0
        before = self.emulator.rows_seen
        self.world.send_multipart([TOPIC_LINK_ORDER, self._order()])
        self.world.send_multipart(
            [TOPIC_TRUTH_CONTACT, _access(self.t, 0, rate_bps, self.light_time_s)]
        )
        deadline = time.monotonic() + 5
        while self.emulator.rows_seen == before and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.emulator.rows_seen > before, "the emulator never read the access row"

    def _order(self, landing: bool = False) -> bytes:
        return pack_link_order(
            LinkOrder(
                self.mode,
                self.held,
                self.resyncs,
                self.t + self.ahead_s,
                self.delay_scale,
                self.delay_fixed_s,
                landing,
            )
        )

    def land(self) -> bytes:
        """Order every command due just after this tick to land; return what reached gs_tcp."""
        self.ahead_s += 0.001
        self.world.send_multipart([TOPIC_LINK_ORDER, self._order(landing=True)])
        return _read(self.gs_up)

    def rows(self) -> list[dict]:
        """The command log's lines."""
        return [json.loads(line) for line in self.commands.read_text().splitlines()]

    def set_mode(self, mode: str) -> None:
        """Choose the mode the next tick's order carries."""
        self.mode = mode

    def hold(self, held: bool) -> None:
        """Send the order a pause or resume sends between ticks, and wait for it to apply."""
        self.held = held
        self.world.send_multipart([TOPIC_LINK_ORDER, self._order()])
        deadline = time.monotonic() + 5
        while self.emulator.held != held and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.emulator.held == held, "the emulator never applied the pause order"

    def uplink(self, frame: bytes) -> bytes:
        """Send one command from the ground and land it; return what reached gs_tcp."""
        self.ground_up.sendall(frame)
        time.sleep(0.2)
        return self.land()

    def downlink(self, frame: bytes) -> bytes:
        """Send one packet from gs_tcp; return what reached the ground."""
        self.gs_down.sendall(frame)
        return _read(self.ground_down)

    def cfdp_up(self, segment: bytes) -> bytes:
        """Send one CFDP segment from the ground; return what reached cf_tcp."""
        self.ground_cfdp.sendall(segment)
        return _read(self.cf_tcp)

    def cfdp_down(self, segment: bytes) -> bytes:
        """Send one CFDP segment from cf_tcp; return what reached the ground."""
        self.cf_tcp.sendall(segment)
        return _read(self.ground_cfdp)

    def close(self) -> None:
        self.emulator.request_stop()
        self.thread.join(timeout=5)
        for sock in (
            self.gs_down,
            self.gs_up,
            self.ground_down,
            self.ground_up,
            self.cf_tcp,
            self.ground_cfdp,
        ):
            sock.close()
        self.radio_down.close()
        self.radio_up.close()
        self.radio_cfdp.close()
        self.world.close(linger=0)
        self.state.close(linger=0)


def _read(sock: socket.socket) -> bytes:
    got = b""
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                return got
            got += chunk
    except TimeoutError:
        return got


@pytest.fixture()
def bench(tmp_path: Path, free_ports: FreePorts) -> Iterator[_Bench]:
    """A running emulator with its fake world, fake gs_tcp and ground client."""
    made = _Bench(tmp_path, free_ports)
    yield made
    made.close()


def test_frames_pass_in_contact_and_drop_out_of_contact(bench: _Bench) -> None:
    """In contact both directions pass whole frames; out of contact both drop them, unqueued."""
    command = build_cmd(0x1882, 0)
    packet = _tlm(0x0801, b"h" * 32)
    bench.tick(0)
    assert bench.uplink(command) == gcc_link.stamp(1) + command
    assert bench.downlink(packet) == packet
    bench.tick(1)
    assert bench.uplink(command) == b""
    assert bench.downlink(packet) == b""
    bench.tick(0)
    assert bench.downlink(packet) == packet, "a dropped frame came back after reacquisition"
    assert bench.emulator.counts == (1, 1, 2, 1)


def test_instructor_modes_apply_at_the_next_tick(bench: _Bench) -> None:
    """Force-link opens a dark link, outage closes a lit one, one-way losses close one side."""
    command = build_cmd(0x1882, 0)
    packet = _tlm(0x0801, b"h" * 32)
    bench.tick(1)
    bench.set_mode("force-link")
    assert bench.downlink(packet) == b"", "the mode applied before a tick"
    bench.tick(1)
    assert bench.downlink(packet) == packet
    assert bench.uplink(command) == gcc_link.stamp(1) + command
    bench.set_mode("outage")
    bench.tick(0)
    assert bench.downlink(packet) == b""
    assert bench.uplink(command) == b""
    bench.set_mode("uplink-loss")
    bench.tick(0)
    assert bench.uplink(command) == b""
    assert bench.downlink(packet) == packet
    bench.set_mode("downlink-loss")
    bench.tick(0)
    assert bench.uplink(command) == gcc_link.stamp(4) + command, "dropped commands spend counts"
    assert bench.downlink(packet) == b""


def test_a_paused_run_holds_ground_commands_and_delivers_them_in_order(bench: _Bench) -> None:
    """While paused, uplink and CFDP from the ground wait; on resume they pass in order."""
    first = build_cmd(0x1882, 0)
    second = build_cmd(0x1882, 1)
    ack = _segment(b"\x05" * 12)
    packet = _tlm(0x0801, b"h" * 32)
    bench.tick(0)
    bench.hold(True)
    assert bench.uplink(first) == b"", "a command crossed while the run was paused"
    assert bench.uplink(second) == b""
    assert bench.cfdp_up(ack) == b"", "a PDU crossed while the run was paused"
    assert bench.downlink(packet) == packet, "telemetry the spacecraft sent was not passed"
    bench.hold(False)
    time.sleep(0.2)
    assert bench.land() == gcc_link.stamp(1) + first + gcc_link.stamp(2) + second
    assert _read(bench.cf_tcp) == ack
    assert bench.emulator.counts[:2] == (3, 0)


def test_every_ground_client_shares_the_station_count(bench: _Bench) -> None:
    """Two clients' commands carry one count sequence, as COSMOS and scripted uplinks do."""
    other = socket.create_connection(("127.0.0.1", bench.up), timeout=5)
    try:
        bench.tick(0)
        command = build_cmd(0x1882, 0)
        assert bench.uplink(command) == gcc_link.stamp(1) + command
        other.sendall(command)
        time.sleep(0.2)
        assert bench.land() == gcc_link.stamp(2) + command
        assert bench.uplink(command) == gcc_link.stamp(3) + command
    finally:
        other.close()


def test_a_client_count_is_refused_and_spends_nothing(bench: _Bench) -> None:
    """A frame that arrives already numbered is dropped; the station's count does not move."""
    bench.tick(0)
    assert bench.uplink(gcc_link.stamp(9) + build_cmd(0x1882, 0)) == b""
    assert bench.uplink(build_cmd(0x1882, 0)) == gcc_link.stamp(1) + build_cmd(0x1882, 0)


def test_a_resync_order_sends_gs_tcp_resync_under_the_next_count(bench: _Bench) -> None:
    """Each resync the world orders sends one GS_TCP_RESYNC with the station's next count."""
    bench.tick(0)
    bench.uplink(build_cmd(0x1882, 0))
    bench.resyncs = 1
    bench.hold(False)  # the order goes out between ticks
    _state_where(bench, lambda f: f[6] == 2)
    bench.tick(0)
    assert _read(bench.gs_up) == gcc_link.stamp(2) + build_cmd(RESYNC, 0)
    assert [row["resync"] for row in bench.rows()] == [False, True], bench.rows()
    under = {(r["mode"], r["delay_scale"], r["delay_fixed_s"]) for r in bench.rows()}
    assert under == {("enforce", 1.0, -1.0)}, bench.rows()
    bench.tick(0)
    assert _read(bench.gs_up) == b"", "a resync was repeated without a new order"
    assert bench.emulator.gcc == 2


def test_each_tick_publishes_the_link_state(bench: _Bench) -> None:
    """Every access row produces a LinkState naming the mode and both directions."""
    bench.set_mode("uplink-loss")
    bench.tick(0)
    deadline = time.monotonic() + 5
    state: tuple[float, ...] = ()
    while time.monotonic() < deadline:
        try:
            _, payload = bench.state.recv_multipart(zmq.NOBLOCK)
        except zmq.Again:
            time.sleep(0.02)
            continue
        state = struct.unpack(LINK_STATE_FMT, payload)
        if state[5] >= 1:
            break
    assert state[:4] == (MODES.index("uplink-loss"), 1, 0, 1), f"link state {state}"


def test_cfdp_follows_each_direction_of_the_link(bench: _Bench) -> None:
    """CFDP PDUs pass while their direction is open and drop, unqueued, while it is closed."""
    file_data, ack = _segment(b"\x04" * 200), _segment(b"\x05" * 12)
    bench.tick(0)
    assert bench.cfdp_down(file_data) == file_data
    assert bench.cfdp_up(ack) == ack
    bench.set_mode("outage")
    bench.tick(0)
    assert bench.cfdp_down(file_data) == b""
    assert bench.cfdp_up(ack) == b""
    bench.set_mode("uplink-loss")
    bench.tick(0)
    assert bench.cfdp_up(ack) == b""
    assert bench.cfdp_down(file_data) == file_data
    bench.set_mode("enforce")
    bench.tick(1)
    assert bench.cfdp_down(file_data) == b"", "CFDP crossed a link below the horizon"
    bench.tick(0)
    assert bench.cfdp_up(ack) == ack, "a dropped PDU came back after reacquisition"
    assert bench.emulator.counts == (2, 2, 2, 2)


def test_ground_commands_wait_for_the_radio(tmp_path: Path, free_ports: FreePorts) -> None:
    """A command sent before gs_tcp is reachable is delivered once the radio connects."""
    down, up, truth, state, radio_down, radio_up, cfdp, radio_cfdp = free_ports(8)
    block = dataclasses.replace(
        ports(0),
        downlink=down,
        uplink=up,
        truth=truth,
        link_state=state,
        radio_downlink=radio_down,
        radio_uplink=radio_up,
        cfdp=cfdp,
        radio_cfdp=radio_cfdp,
    )
    world = zmq.Context.instance().socket(zmq.PUB)
    world.bind(f"tcp://127.0.0.1:{truth}")
    emulator = LinkEmulator("chief", block, "127.0.0.1", "127.0.0.1", "127.0.0.1")
    thread = threading.Thread(target=emulator.run, daemon=True)
    thread.start()
    command = build_cmd(0x1882, 0)
    ground = socket.create_connection(("127.0.0.1", up), timeout=5)
    ground.sendall(command)
    time.sleep(0.3)
    gs_down = socket.create_server(("127.0.0.1", radio_down))
    gs_up = socket.create_server(("127.0.0.1", radio_up))
    gs_up.settimeout(5)
    gs_down.settimeout(5)
    try:
        tlm, _ = gs_down.accept()
        radio, _ = gs_up.accept()
        radio.settimeout(2)
        world.send_multipart([TOPIC_LINK_ORDER, pack_link_order(LinkOrder(sim_time_s=1.0))])
        assert _read(radio) == b"", "a command landed without a landing order"
        landing = pack_link_order(LinkOrder(sim_time_s=2.0, landing=True))
        world.send_multipart([TOPIC_LINK_ORDER, landing])
        assert _read(radio) == gcc_link.stamp(1) + command, (
            "the command sent before the radio connected was lost"
        )
        assert emulator.counts[:2] == (1, 0)
        radio.close()
        tlm.close()
    finally:
        emulator.request_stop()
        thread.join(timeout=5)
        ground.close()
        world.close(linger=0)
        gs_down.close()
        gs_up.close()


def test_a_link_order_alone_dates_the_link_log(
    bench: _Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without access rows, the order's sim time dates each mode change and closure."""
    bench.set_mode("outage")
    bench.t = 41.0
    bench.hold(False)
    deadline = time.monotonic() + 5
    while bench.emulator.mode != "outage" and time.monotonic() < deadline:
        time.sleep(0.01)
    out = capsys.readouterr().out
    assert "mode enforce -> outage after sim 41.0 s" in out, out
    assert "uplink CLOSED at sim 41.0 s" in out, out


def test_a_rate_cap_holds_the_downlink_to_its_bits_per_simulated_second(bench: _Bench) -> None:
    """At 8000 bit/s a second of sim time carries 1000 B; the rest waits in the transmitter."""
    bench.tick_at_rate(8000.0)
    frame = _tlm(0x0801, b"\0" * 194)  # 200 B
    sent = b""
    for _ in range(10):
        bench.gs_down.sendall(frame)
    sent += _read(bench.ground_down)
    assert sent == b"", "frames left before the next tick earned any bits"
    bench.tick_at_rate(8000.0)
    sent += _read(bench.ground_down)
    assert len(sent) == 1000, f"one second at 8000 bit/s carried {len(sent)} B, expected 1000"
    rate, queued, dropped, _ = bench.emulator.meter
    assert (rate, queued, dropped) == (8000.0, 1000, 0)
    bench.tick_at_rate(8000.0)
    sent += _read(bench.ground_down)
    assert len(sent) == 2000 and bench.emulator.meter[1] == 0


def test_telemetry_that_finds_the_transmitter_full_is_dropped(bench: _Bench) -> None:
    """Frames beyond the transmitter buffer are dropped and counted; CFDP is not."""
    bench.tick_at_rate(800.0)
    frame = _tlm(0x0801, b"\0" * 1018)  # 1024 B
    count = TX_BUFFER_BYTES // len(frame) + 4
    for _ in range(count):
        bench.gs_down.sendall(frame)
    deadline = time.monotonic() + 5
    while bench.emulator.meter[2] < 4 and time.monotonic() < deadline:
        time.sleep(0.02)
    _, queued, dropped, _ = bench.emulator.meter
    assert dropped == 4, f"{dropped} frames dropped for rate, expected 4"
    assert queued == TX_BUFFER_BYTES
    pdu = _segment(b"\x04" * 200)
    bench.cf_tcp.sendall(pdu)
    deadline = time.monotonic() + 5
    while bench.emulator.meter[1] == TX_BUFFER_BYTES and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bench.emulator.meter[1:3] == (TX_BUFFER_BYTES + len(pdu), 4)


def test_frames_waiting_when_the_downlink_closes_are_dropped(bench: _Bench) -> None:
    """A pass that ends with frames in the transmitter drops them as downlink drops."""
    bench.tick_at_rate(800.0)
    for _ in range(5):
        bench.gs_down.sendall(_tlm(0x0801, b"\0" * 194))
    deadline = time.monotonic() + 5
    while bench.emulator.meter[1] < 1000 and time.monotonic() < deadline:
        time.sleep(0.02)
    bench.tick(1)
    assert bench.emulator.meter[1] == 0
    assert bench.emulator.counts[3] == 5


def test_a_command_arrives_on_the_first_tick_that_reaches_its_light_time(bench: _Bench) -> None:
    """At 1.5 s one-way, a command sent after the tick at t=1 lands on the tick at t=3."""
    bench.light_time_s = 1.5
    bench.tick(0)
    command = build_cmd(0x1882, 0)
    assert bench.uplink(command) == b"", "the command crossed before its light time"
    assert bench.emulator.flight[1:] == (1, 0, 2.5)
    bench.tick(0)
    assert _read(bench.gs_up) == b"", "the command landed on the tick at t=2"
    bench.tick(0)
    assert _read(bench.gs_up) == gcc_link.stamp(1) + command
    assert bench.emulator.flight == (1.5, 0, 0, 0.0)


def test_telemetry_reaches_the_ground_one_light_time_after_it_leaves(bench: _Bench) -> None:
    """Downlink frames wait in flight; already in flight when the link closes, they arrive."""
    bench.light_time_s = 2.0
    bench.tick(0)
    packet = _tlm(0x0801, b"t" * 32)
    assert bench.downlink(packet) == b""
    bench.tick(1)
    assert _read(bench.ground_down) == b""
    bench.tick(1)
    assert _read(bench.ground_down) == packet, "a frame in flight was lost when the link closed"


def test_a_pause_freezes_frames_in_flight(bench: _Bench) -> None:
    """No sim time passes while paused, so nothing in flight arrives until ticks resume."""
    bench.light_time_s = 1.0
    bench.tick(0)
    command = build_cmd(0x1882, 0)
    assert bench.uplink(command) == b""
    bench.hold(True)
    time.sleep(0.3)
    assert _read(bench.gs_up) == b"", "a frame in flight arrived during the pause"
    bench.hold(False)
    assert _read(bench.gs_up) == b""
    bench.tick(0)
    assert _read(bench.gs_up) == gcc_link.stamp(1) + command


def test_several_commands_in_flight_keep_their_order_and_counts(bench: _Bench) -> None:
    """Commands sent while others fly arrive in sequence under consecutive counts."""
    bench.light_time_s = 3.0
    bench.tick(0)
    first, second = build_cmd(0x1882, 0), build_cmd(0x1882, 1)
    assert bench.uplink(first) == b""
    bench.light_time_s = 0.5
    bench.tick(0)
    assert bench.uplink(second) == b"", "the later command overtook the first"
    assert bench.emulator.flight[1] == 2
    bench.tick(0)
    assert _read(bench.gs_up) == b""
    bench.tick(0)
    assert _read(bench.gs_up) == gcc_link.stamp(1) + first + gcc_link.stamp(2) + second


def test_the_instructor_override_replaces_the_light_time(bench: _Bench) -> None:
    """A fixed delay holds a LEO command 2 s; a scale of 0 passes it at once."""
    bench.light_time_s = 0.003
    bench.delay_fixed_s = 2.0
    bench.tick(0)
    assert bench.emulator.delay_s == 2.0
    command = build_cmd(0x1882, 0)
    assert bench.uplink(command) == b""
    bench.tick(0)
    assert _read(bench.gs_up) == b""
    bench.tick(0)
    assert _read(bench.gs_up) == gcc_link.stamp(1) + command
    bench.delay_fixed_s = -1.0
    bench.delay_scale = 0.0
    bench.tick(0)
    assert bench.emulator.delay_s == 0.0
    assert bench.uplink(command) == gcc_link.stamp(2) + command


def test_a_link_state_names_the_delay_and_the_next_uplink_arrival(bench: _Bench) -> None:
    """The world reads the delay and the next uplink arrival from the published state."""
    bench.light_time_s = 1.25
    bench.tick(0)
    bench.ground_up.sendall(build_cmd(0x1882, 0))
    deadline = time.monotonic() + 5
    fields: tuple = ()
    while time.monotonic() < deadline:
        if bench.state.poll(200):
            fields = struct.unpack(LINK_STATE_FMT, bench.state.recv_multipart()[1])
            if fields[15] == 1:
                break
    assert fields[14:] == (1.25, 1, 0, 2.25, 0), fields


def _state_where(bench: _Bench, test: Callable[[tuple], bool]) -> tuple:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if bench.state.poll(200):
            fields = struct.unpack(LINK_STATE_FMT, bench.state.recv_multipart()[1])
            if test(fields):
                return fields
    raise AssertionError("no link state satisfied the test")


def test_a_command_handed_to_gs_tcp_is_unconfirmed_until_its_receipt(bench: _Bench) -> None:
    """A released command counts as unconfirmed until gs_tcp sends back its frame count."""
    bench.tick(0)
    command = build_cmd(0x1882, 0)
    assert bench.uplink(command) == gcc_link.stamp(1) + command
    assert _state_where(bench, lambda f: f[18] == 1)[6] == 1
    bench.gs_up.sendall((1).to_bytes(4, "big"))
    assert _state_where(bench, lambda f: f[18] == 0)[6] == 1
    assert bench.emulator.up_unconfirmed == 0


def test_a_receipt_split_across_reads_counts_once_whole(bench: _Bench) -> None:
    """Receipt bytes are read as whole 4-byte counts, however TCP splits them."""
    bench.tick(0)
    for _ in range(2):
        bench.uplink(build_cmd(0x1882, 0))
    _state_where(bench, lambda f: f[18] == 2)
    bench.gs_up.sendall(b"\0\0")
    time.sleep(0.2)
    assert bench.emulator.up_unconfirmed == 2
    bench.gs_up.sendall(b"\0\x02")
    _state_where(bench, lambda f: f[18] == 0)


def test_a_command_lands_only_when_the_world_waits_for_it(bench: _Bench) -> None:
    """A tick that did not hear of a command passes without it; the next landing takes it."""
    bench.tick(0)
    command = build_cmd(0x1882, 0)
    bench.ground_up.sendall(command)
    due = _state_where(bench, lambda f: f[15] == 1)[17]
    assert 1.0 < due < 1.1, f"due at {due}, want just after the tick at t=1"
    bench.tick(0, landing=False)
    assert _read(bench.gs_up) == b"", "a command landed on a tick the world did not hold"
    bench.tick(0)
    assert _read(bench.gs_up) == gcc_link.stamp(1) + command


def test_the_command_log_dates_each_command_so_a_repeat_lands_it_on_the_same_tick(
    bench: _Bench,
) -> None:
    """A command a tick passes by is logged as sent a tick later; a dropped one never lands."""
    first, second = build_cmd(0x1882, 0), build_cmd(0x1882, 1)
    bench.tick(0)
    bench.ground_up.sendall(first)
    _state_where(bench, lambda f: f[15] == 1)
    bench.tick(0)
    bench.ground_up.sendall(second)
    _state_where(bench, lambda f: f[15] == 1 and f[6] == 2)
    bench.tick(0, landing=False)
    bench.tick(0)
    bench.set_mode("outage")
    bench.tick(0)
    bench.ground_up.sendall(first)
    time.sleep(0.2)
    rows = [
        (r["count"], r["sent_s"], r["landed_s"], r["outcome"], r["frame"]) for r in bench.rows()
    ]
    assert rows == [
        (1, 1.0, 2.0, "landed", first.hex()),
        (2, 3.0, 4.0, "landed", second.hex()),
        (3, 5.0, None, "dropped", first.hex()),
    ], rows


def test_a_slipped_command_keeps_its_place_in_flight() -> None:
    """A command behind a slipped one arrives no earlier; one due later keeps its time."""
    flight = InFlight()
    flight.push(1.0, 0.5, b"a", "command", 1)
    flight.push(2.0, 0.2, b"b", "command", 2)
    flight.push(2.0, 4.0, b"c", "command", 3)
    flight.slip(2.0, 1.0)
    assert [(f.sent_s, f.arrival_s) for f in flight.queue] == [(2.0, 2.5), (2.0, 2.5), (2.0, 6.0)]
    assert flight.last_arrival_s == 6.0
