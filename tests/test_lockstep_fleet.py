"""Multi-vehicle lockstep without containers: fake ZMQ ackers speak real EDS frames.

Covers: a step completes only after every channel acks the same frame, a silent vehicle
stalls the simulation with its name in the error, and the single-channel constructor works.
"""

from __future__ import annotations

import math
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
import zmq

from sim.eds_link import (
    _lib,
    available,
    decode_step_ack,
    encode_step_ack,
    encode_torque_command,
    entry,
)
from sim.link_emulator import (
    TOPIC_LINK_ORDER,
    TOPIC_TRUTH_LINK,
    pack_link_state,
    read_link_order,
)
from sim.lockstep import (
    TOPIC_ACK,
    TOPIC_CMD,
    TOPIC_SENSOR,
    LockStalled,
    LockstepChannel,
    LockstepDriver,
    bind_link,
    connect_link_state,
    trajectory_sha256,
)
from sim.watchdog import TOPIC_WATCHDOG, WATCHDOG_FMT, WatchdogReport

# The fake ackers encode real EDS frames, so the compiled database is required.
pytestmark = pytest.mark.skipif(
    not available(), reason="run edslink/build.sh to build the EDS database"
)


class _FakeTotalSim:
    """A clock that advances one second per `SingleStepProcesses`."""

    def __init__(self) -> None:
        self.CurrentNanos = 0

    @property
    def NextTaskTime(self) -> int:
        return self.CurrentNanos + 1_000_000_000

    def SingleStepProcesses(self) -> None:
        self.CurrentNanos += 1_000_000_000


class _FakeSim:
    """Minimal sim for the loop without Basilisk; no TaskList."""

    def __init__(self) -> None:
        self.TotalSim = _FakeTotalSim()

    def activeEvents(self) -> tuple[()]:
        """Return no events."""
        return ()


def _sensor_frame_parts(payload: bytes) -> int:
    """Return the Frame number inside a packed BSK_LINK/SensorFrame."""
    lib = _lib()
    obj = entry("BSK_LINK/SensorFrame")(lib.PackedObject(payload))
    return int(obj["Frame"]())


class _Acker:
    """A fake flight container: reads SENSOR frames and answers StepAck over PUSH.

    With ``torque`` set it acts like fcs in ENABLE mode: TorqueCommand first, then StepAck.
    """

    def __init__(
        self,
        sensor_endpoint: str,
        cmd_endpoint: str,
        *,
        ack: bool = True,
        torque: tuple[float, float, float] | None = None,
        services: Callable[[int], int] | None = None,
    ) -> None:
        context = zmq.Context.instance()
        self._sub = context.socket(zmq.SUB)
        self._sub.connect(sensor_endpoint)
        self._sub.subscribe(TOPIC_SENSOR)
        self._push = context.socket(zmq.PUSH)
        self._push.connect(cmd_endpoint)
        self.frames_acked: list[int] = []
        self.frames_seen: list[int] = []
        self._ack = ack
        self._torque = torque
        # Watchdog services reported ahead of each ack, by frame, as bsk_link reports them.
        self._services = services
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._sub.poll(50, zmq.POLLIN) != zmq.POLLIN:
                continue
            try:
                topic, body = self._sub.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                continue
            if topic != TOPIC_SENSOR:
                continue
            frame = _sensor_frame_parts(body)
            self.frames_seen.append(frame)
            if not self._ack or frame in self.frames_acked:
                continue  # one answer per frame, like fcs
            if self._torque is not None:
                self._push.send_multipart(
                    [TOPIC_CMD, bytes(encode_torque_command(0.0, self._torque, frame))]
                )
            if self._services is not None:
                report = struct.pack(WATCHDOG_FMT, 1, 3000, self._services(frame))
                self._push.send_multipart([TOPIC_WATCHDOG, report])
            # Recorded before the ack, so a step that returns sees its frame here.
            self.frames_acked.append(frame)
            self._push.send_multipart([TOPIC_ACK, bytes(encode_step_ack(0.0, frame, 1, 0))])

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._sub.close(linger=0)
        self._push.close(linger=0)


def _channel(name: str, sink: list[np.ndarray]) -> LockstepChannel:
    return LockstepChannel(
        name=name,
        gyro=lambda: np.array([0.05, -0.04, 0.03]),
        apply_torque=lambda torque: sink.append(np.asarray(torque, dtype=float).copy()),
        truth_provider=lambda: b"truth",
        kp=np.zeros(3),
    )


def test_channel_publishes_only_registered_topics() -> None:
    """A channel rejects an observer topic that is not an implemented registry part."""
    with pytest.raises(ValueError, match="not implemented registry parts"):
        LockstepChannel(
            name="bogus",
            gyro=lambda: np.zeros(3),
            apply_torque=lambda torque: None,
            truth_provider=lambda: b"",
            kp=np.zeros(3),
            observers={"NOTAPART": lambda: b""},
        )


def _driver(
    tmp_path: Path,
    channels: list[LockstepChannel],
    *,
    lockstep: bool = True,
    ack_timeout_s: float = 2.0,
    ack_retry_s: float = 0.1,
) -> tuple[LockstepDriver, list[dict]]:
    driver = LockstepDriver(
        _FakeSim(),
        control_period_s=1.0,
        channels=channels,
        lockstep=lockstep,
        ack_timeout_s=ack_timeout_s,
        ack_retry_s=ack_retry_s,
    )
    socket_sets = [
        bind_link(
            f"ipc://{tmp_path}/sensor{i}",
            f"ipc://{tmp_path}/cmd{i}",
            f"ipc://{tmp_path}/truth{i}",
            f"ipc://{tmp_path}/echo{i}",
        )
        for i in range(len(channels))
    ]
    for index, sockets in enumerate(socket_sets):
        driver.attach_channel(index, sockets)
    driver.flush_link()
    return driver, socket_sets


def test_every_channel_blocks_one_world_tick(tmp_path: Path) -> None:
    """A step returns only after both fake containers ack the same frame."""
    sink_a: list[np.ndarray] = []
    sink_b: list[np.ndarray] = []
    driver, _ = _driver(tmp_path, [_channel("alpha", sink_a), _channel("beta", sink_b)])
    ackers = [_Acker(f"ipc://{tmp_path}/sensor{i}", f"ipc://{tmp_path}/cmd{i}") for i in range(2)]
    try:
        for _ in range(3):
            torque = driver.control_tick()
            assert torque == pytest.approx(np.zeros(3))
        assert driver.frame == 3
        for acker in ackers:
            assert sorted(set(acker.frames_acked)) == [1, 2, 3], (
                "an acker missed a frame or gated a different counter"
            )
        for name in ("alpha", "beta"):
            channel = next(ch for ch in driver.channels if ch.name == name)
            assert len(channel.rate_history) == 3
            assert len(channel.external_torque_history) == 3
            assert all(entry_t is None for _, entry_t in channel.external_torque_history)
        assert sink_a and sink_b
        assert (driver.stale_torques, driver.foreign_frames, driver.bad_frames) == (0, 0, 0)
    finally:
        for acker in ackers:
            acker.close()
        driver.close()


def test_the_watchdog_report_ahead_of_each_ack_times_the_watchdog(tmp_path: Path) -> None:
    """A report decodes into the channel's watchdog, which expires once services stop."""
    driver, _ = _driver(tmp_path, [_channel("alpha", [])])
    acker = _Acker(
        f"ipc://{tmp_path}/sensor0", f"ipc://{tmp_path}/cmd0", services=lambda f: min(f, 2)
    )
    expired: list[float] = []
    watchdog = driver.channels[0].watchdog

    def check(t: float) -> None:
        if watchdog.expires(t):
            expired.append(t)

    driver.tick_listeners.append(check)
    try:
        for _ in range(8):
            driver.control_tick()
            driver.sim.TotalSim.SingleStepProcesses()
        assert watchdog.report == WatchdogReport(True, 3.0, 2), watchdog
        assert expired == [5.0], f"expected one expiry 3 s past the last service, got {expired}"
        assert driver.bad_frames == 0, "the watchdog report was counted as a bad frame"
    finally:
        acker.close()
        driver.close()


def test_each_check_books_its_own_torque(tmp_path: Path) -> None:
    """Each channel applies only its own commanded torque."""
    sink_a: list[np.ndarray] = []
    sink_b: list[np.ndarray] = []
    driver, _ = _driver(tmp_path, [_channel("alpha", sink_a), _channel("beta", sink_b)])
    ackers = [
        _Acker(
            f"ipc://{tmp_path}/sensor0",
            f"ipc://{tmp_path}/cmd0",
            torque=(0.5, -0.25, 0.0),
        ),
        _Acker(
            f"ipc://{tmp_path}/sensor1",
            f"ipc://{tmp_path}/cmd1",
            torque=(-1.0, 0.0, 2.0),
        ),
    ]
    try:
        for _ in range(3):
            driver.control_tick()
        for name, want in (("alpha", (0.5, -0.25, 0.0)), ("beta", (-1.0, 0.0, 2.0))):
            channel = next(ch for ch in driver.channels if ch.name == name)
            assert len(channel.torque_history) == 3
            for _, applied in channel.torque_history:
                assert applied == pytest.approx(np.array(want))
            for _, answered in channel.external_torque_history:
                assert answered is not None and answered == pytest.approx(np.array(want))
        assert sink_a and all(t == pytest.approx(np.array(sink_a[0])) for t in sink_a)
        assert sink_b and all(t == pytest.approx(np.array(sink_b[0])) for t in sink_b)
        assert not np.allclose(sink_a[0], sink_b[0])
        assert (driver.stale_torques, driver.foreign_frames, driver.bad_frames) == (0, 0, 0)
    finally:
        for acker in ackers:
            acker.close()
        driver.close()


def test_silent_mission_stalls_the_world_and_is_named(tmp_path: Path) -> None:
    """One silent container raises `LockStalled` naming it and nothing is applied."""
    sink_live: list[np.ndarray] = []
    sink_dead: list[np.ndarray] = []
    driver, _ = _driver(
        tmp_path,
        [_channel("alive", sink_live), _channel("dead-mission", sink_dead)],
        ack_timeout_s=0.6,
    )
    acker = _Acker(f"ipc://{tmp_path}/sensor0", f"ipc://{tmp_path}/cmd0")
    try:
        with pytest.raises(LockStalled, match="dead-mission"):
            driver.control_tick()
        assert driver.frame == 1
        assert sink_live == [] and sink_dead == []
    finally:
        acker.close()
        driver.close()


# --- first-step wait for peers ------------------------------------


def test_first_tick_holds_for_a_late_dialer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first step waits for a vehicle that connects after the simulation starts.

    The barrier deadline is shorter than a real flight software boot, so frame 1 waits for the peer.
    """
    monkeypatch.setenv("ORRERY_FIRST_TICK_WAIT_S", "10")
    sink: list[np.ndarray] = []
    driver, _ = _driver(
        tmp_path, [_channel("late-dialer", sink)], ack_timeout_s=3.0, ack_retry_s=0.1
    )
    late: list[_Acker] = []
    appended = threading.Event()

    def _dial_late() -> None:
        time.sleep(0.5)
        acker = _Acker(f"ipc://{tmp_path}/sensor0", f"ipc://{tmp_path}/cmd0")
        late.append(acker)
        appended.set()

    threading.Thread(target=_dial_late, daemon=True).start()
    try:
        driver.control_tick()
        assert driver.frame == 1
    finally:
        appended.wait(3.0)
        for acker in late:
            acker.close()
        driver.close()


def test_world_waits_then_stalls_when_nobody_dials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no peer, the first step waits for the timeout and then raises `LockStalled`."""
    monkeypatch.setenv("ORRERY_FIRST_TICK_WAIT_S", "0.2")
    driver, _ = _driver(tmp_path, [_channel("lonely", [])], ack_timeout_s=0.5, ack_retry_s=0.1)
    started = time.monotonic()
    try:
        with pytest.raises(LockStalled, match="no StepAck"):
            driver.control_tick()
        assert time.monotonic() - started >= 0.2
        assert driver.frame == 1
    finally:
        driver.close()


def test_legacy_single_channel_entry_is_unchanged(tmp_path: Path) -> None:
    """The single-channel constructor with loose callbacks runs as channel 0."""
    applied: list[np.ndarray] = []
    driver = LockstepDriver(
        _FakeSim(),
        control_period_s=1.0,
        gyro=lambda: np.array([0.1, 0.0, 0.0]),
        apply_torque=lambda torque: applied.append(torque.copy()),
        truth_provider=lambda: b"truth",
        kp=np.zeros(3),
        lockstep=True,
        ack_timeout_s=2.0,
        ack_retry_s=0.1,
    )
    sockets = bind_link(
        f"ipc://{tmp_path}/sensor",
        f"ipc://{tmp_path}/cmd",
        f"ipc://{tmp_path}/truth",
        f"ipc://{tmp_path}/echo",
    )
    driver.attach_link(sockets)
    driver.flush_link()
    acker = _Acker(f"ipc://{tmp_path}/sensor", f"ipc://{tmp_path}/cmd")
    try:
        for _ in range(2):
            driver.control_tick()
        assert driver.frame == 2
        assert len(driver.rate_history) == 2
        assert driver.rate_history is driver.channels[0].rate_history
        assert len(applied) == 2
    finally:
        acker.close()
        driver.close()


def test_driver_refuses_an_empty_fleet_and_a_bare_single() -> None:
    """The constructor rejects an empty channel list and a single channel without a gyro."""
    with pytest.raises(ValueError, match="channels"):
        LockstepDriver(_FakeSim(), control_period_s=1.0, channels=[])
    with pytest.raises(ValueError, match="gyro"):
        LockstepDriver(_FakeSim(), control_period_s=1.0, kp=np.zeros(3))


def test_ack_decodes_what_fcs_would_answer() -> None:
    """StepAck round-trips through the EDS codec."""
    encoded = bytes(encode_step_ack(3.5, 7, 1, 2))
    ack = decode_step_ack(encoded)
    assert (ack.sim_time_s, ack.frame, ack.mode, ack.torques_issued) == (3.5, 7, 1, 2)


def test_perpetual_run_stops_on_request_at_a_boundary(tmp_path: Path) -> None:
    """``run_to(inf)`` runs until ``request_stop()`` and stops on a step boundary."""
    sink: list[np.ndarray] = []
    driver, _ = _driver(tmp_path, [_channel("eternal", sink)])
    acker = _Acker(f"ipc://{tmp_path}/sensor0", f"ipc://{tmp_path}/cmd0")
    outcome: dict[str, object] = {}

    def _run() -> None:
        try:
            driver.run_to(math.inf)
            outcome["ok"] = True
        except BaseException as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and len(acker.frames_acked) < 3:
            time.sleep(0.02)
        assert len(acker.frames_acked) >= 3, "a perpetual world should just keep turning"
        driver.request_stop()
        thread.join(timeout=10.0)
        assert not thread.is_alive(), "the stop request must end run_to at a boundary"
        assert outcome.get("ok") is True, outcome
        assert driver.frame >= 3
        assert len(driver.rate_history) == driver.frame
        assert len(sink) == driver.frame
        assert (driver.stale_torques, driver.foreign_frames, driver.bad_frames) == (0, 0, 0)
    finally:
        acker.close()
        driver.close()


def test_stop_before_run_ends_immediately_without_scanning(tmp_path: Path) -> None:
    """A stop requested before ``run_to`` returns without stepping."""
    sink: list[np.ndarray] = []
    driver, _ = _driver(tmp_path, [_channel("never", sink)])
    driver.request_stop()
    driver.run_to(math.inf)
    assert driver.frame == 0
    assert sink == []


def test_fingerprint_grades_time_and_rate_and_nothing_else() -> None:
    """`trajectory_sha256` hashes only (time, |omega|) pairs.

    Position is not an input, so the digest cannot detect orbit changes.
    """
    base = [(0.0, 1e-5), (1.0, 9e-6), (2.0, 8e-6)]
    assert trajectory_sha256(base) == trajectory_sha256(list(base))
    # A one-ulp change in rate or a change in time changes the digest.
    assert trajectory_sha256([(0.0, 1e-5 + 1e-15), *base[1:]]) != trajectory_sha256(base)
    assert trajectory_sha256([(0.5, 1e-5), *base[1:]]) != trajectory_sha256(base)


def test_await_subscribers_names_every_channel_without_a_peer() -> None:
    """A silent first channel does not stop the wait from checking the rest."""
    import threading
    from types import SimpleNamespace
    from typing import cast

    import zmq

    from sim.lockstep import LockstepDriver

    ctx = zmq.Context.instance()
    socks = [ctx.socket(zmq.PUB) for _ in range(3)]
    peer = ctx.socket(zmq.SUB)
    try:
        ports = [s.bind_to_random_port("tcp://127.0.0.1") for s in socks]
        channels = [
            SimpleNamespace(name=name, sockets={"sensor": sock})
            for name, sock in zip(("a", "b", "c"), socks, strict=True)
        ]
        driver = cast("LockstepDriver", SimpleNamespace(channels=channels, _stop=threading.Event()))
        dial = threading.Timer(0.2, peer.connect, args=(f"tcp://127.0.0.1:{ports[1]}",))
        dial.start()
        silent = LockstepDriver._await_subscribers(driver, 1.5)
        dial.join()
        assert silent == ["a", "c"], f"expected channels a and c without a peer, got {silent}"
    finally:
        peer.close(linger=0)
        for sock in socks:
            sock.close(linger=0)


def test_await_subscribers_counts_a_peer_accepted_before_the_wait(tmp_path: Path) -> None:
    """An FSW that connects between the bind and the first tick is not reported silent."""
    import threading
    from types import SimpleNamespace
    from typing import cast

    import zmq

    from sim.lockstep import LockstepDriver

    sockets = bind_link(
        *(f"ipc://{tmp_path}/{name}" for name in ("sensor", "cmd", "truth", "echo"))
    )
    peer = zmq.Context.instance().socket(zmq.SUB)
    try:
        peer.connect(f"ipc://{tmp_path}/sensor")
        time.sleep(0.3)
        channel = SimpleNamespace(name="a", sockets=sockets)
        driver = cast(
            "LockstepDriver", SimpleNamespace(channels=[channel], _stop=threading.Event())
        )
        silent = LockstepDriver._await_subscribers(driver, 1.0)
        assert silent == [], f"expected the connected peer to count, got silent channels {silent}"
        assert "peers" not in sockets, "the wait closes the peer monitor it used"
    finally:
        peer.close(linger=0)
        for sock in sockets.values():
            sock.close(linger=0)


def test_a_stop_request_ends_the_subscriber_wait() -> None:
    """A stop request during the first-tick wait returns at once instead of after the timeout."""
    import threading
    from types import SimpleNamespace
    from typing import cast

    import zmq

    from sim.lockstep import LockstepDriver

    sock = zmq.Context.instance().socket(zmq.PUB)
    try:
        sock.bind_to_random_port("tcp://127.0.0.1")
        stop = threading.Event()
        driver = cast(
            "LockstepDriver",
            SimpleNamespace(
                channels=[SimpleNamespace(name="a", sockets={"sensor": sock})], _stop=stop
            ),
        )
        threading.Timer(0.2, stop.set).start()
        started = time.monotonic()
        silent = LockstepDriver._await_subscribers(driver, 30.0)
        waited = time.monotonic() - started
        assert waited < 2.0, f"expected the wait to end on the stop request, it took {waited:.1f} s"
        assert silent == ["a"], f"expected channel a reported without a peer, got {silent}"
    finally:
        sock.close(linger=0)


def test_a_tick_hands_over_only_the_newest_link_state(tmp_path: Path) -> None:
    """At a tick's start the channel's sink gets the last link state queued, once."""
    got: list[bytes] = []
    channel = LockstepChannel(
        name="sc",
        gyro=lambda: np.zeros(3),
        apply_torque=lambda torque: None,
        truth_provider=lambda: b"",
        kp=np.zeros(3),
        link_state_sink=got.append,
    )
    driver, sockets = _driver(tmp_path, [channel], lockstep=False)
    pub = zmq.Context.instance().socket(zmq.PUB)
    pub.bind(f"ipc://{tmp_path}/link")
    sockets[0]["link"] = connect_link_state(f"ipc://{tmp_path}/link")
    time.sleep(0.3)  # the subscription reaches the PUB
    for state in (b"first", b"second"):
        pub.send_multipart([TOPIC_TRUTH_LINK, state])
    time.sleep(0.2)
    driver.control_tick()
    driver.control_tick()
    assert got == [b"second"], f"link states handed over: {got}"
    pub.close(linger=0)
    driver.close()


def test_a_pause_longer_than_the_ack_timeout_does_not_stall(tmp_path: Path) -> None:
    """A world held paused for twice the ack timeout resumes without ``LockStalled``."""
    from sim.run_control import RunControl, send_command

    sink: list[np.ndarray] = []
    driver, _ = _driver(tmp_path, [_channel("held", sink)], ack_timeout_s=0.5)
    acker = _Acker(f"ipc://{tmp_path}/sensor0", f"ipc://{tmp_path}/cmd0")
    endpoint = f"ipc://{tmp_path}/control"
    control = RunControl(endpoint)
    driver.attach_control(control)
    outcome: dict[str, object] = {}

    def _run() -> None:
        try:
            driver.run_to(math.inf)
            outcome["ok"] = True
        except BaseException as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and driver.frame < 3:
            time.sleep(0.02)
        held = send_command(endpoint, {"kind": "pause"}, 5.0)["tick"]
        time.sleep(1.0)
        assert driver.frame == held, "a tick ran while paused"
        send_command(endpoint, {"kind": "resume"}, 5.0)
        while time.monotonic() < deadline and driver.frame < held + 3:
            time.sleep(0.02)
        driver.request_stop()
        thread.join(5.0)
        assert outcome.get("ok") is True, outcome
        assert driver.frame >= held + 3
    finally:
        acker.close()
        control.close()
        driver.close()


def _due_state(due_s: float, unconfirmed: int = 0, passed: int = 0) -> bytes:
    return pack_link_state(
        "enforce",
        True,
        True,
        True,
        0.0,
        0,
        (passed, 0, 0, 0),
        flight=(1.5, 1, 0, due_s),
        unconfirmed=unconfirmed,
    )


def _link_bench(tmp_path: Path) -> tuple[LockstepDriver, LockstepChannel, zmq.Socket, zmq.Socket]:
    """A non-lockstep driver at sim 5 s whose channel reads link states from ``pub``."""
    channel = LockstepChannel(
        name="sc",
        gyro=lambda: np.zeros(3),
        apply_torque=lambda torque: None,
        truth_provider=lambda: b"",
        kp=np.zeros(3),
    )
    driver, sockets = _driver(tmp_path, [channel], lockstep=False)
    driver.time_origin_s = 5.0
    pub = zmq.Context.instance().socket(zmq.PUB)
    pub.bind(f"ipc://{tmp_path}/link")
    sockets[0]["link"] = connect_link_state(f"ipc://{tmp_path}/link")
    orders = zmq.Context.instance().socket(zmq.SUB)
    orders.setsockopt(zmq.SUBSCRIBE, TOPIC_LINK_ORDER)
    orders.connect(f"ipc://{tmp_path}/truth0")
    time.sleep(0.3)  # both subscriptions reach their PUBs
    return driver, channel, pub, orders


def test_an_uplink_due_by_a_tick_lands_once_gs_tcp_receipts_it(tmp_path: Path) -> None:
    """The driver orders the release ahead of the tick and holds it until the receipt."""
    driver, channel, pub, orders = _link_bench(tmp_path)
    pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(4.5)])
    time.sleep(0.2)
    released: list[float] = []
    receipted_at: list[float] = []

    def emulator() -> None:
        if orders.poll(3000):
            order = read_link_order(orders.recv_multipart()[1])
            assert order is not None
            assert order.landing, "the release order does not say the tick waits"
            released.append(order.sim_time_s)
            pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(0.0, unconfirmed=1)])
            time.sleep(0.3)
            receipted_at.append(time.monotonic())
            pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(0.0)])

    thread = threading.Thread(target=emulator)
    thread.start()
    driver.control_tick()
    returned = time.monotonic()
    thread.join()
    assert released == [5.0], f"release orders seen: {released}"
    assert receipted_at and returned >= receipted_at[0], "the tick ran before gs_tcp's receipt"
    assert returned - receipted_at[0] < 0.5, "the tick waited past the receipt"
    assert channel.uplink_due_s is None
    for sock in (pub, orders):
        sock.close(linger=0)
    driver.close()


def test_a_scripted_uplink_waits_for_its_frame_to_be_counted_and_receipted(
    tmp_path: Path,
) -> None:
    """await_uplink returns on the state whose frame count passed the mark with no receipt due."""
    driver, _channel, pub, orders = _link_bench(tmp_path)
    pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(0.0, passed=3)])
    time.sleep(0.2)
    mark = driver.uplink_mark(0)
    assert mark == 3

    def emulator() -> None:
        time.sleep(0.1)
        pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(0.0, unconfirmed=1, passed=4)])
        time.sleep(0.2)
        pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(0.0, passed=4)])

    thread = threading.Thread(target=emulator)
    thread.start()
    started = time.monotonic()
    assert driver.await_uplink(0, mark)
    took = time.monotonic() - started
    thread.join()
    assert 0.25 <= took < 1.5, f"await_uplink took {took:.2f} s"
    for sock in (pub, orders):
        sock.close(linger=0)
    driver.close()


def test_an_uplink_due_later_waits_for_its_tick(tmp_path: Path) -> None:
    """A frame due after this tick's time is not released and costs the tick no wait."""
    driver, channel, pub, orders = _link_bench(tmp_path)
    pub.send_multipart([TOPIC_TRUTH_LINK, _due_state(7.25)])
    time.sleep(0.2)
    started = time.monotonic()
    driver.control_tick()
    assert time.monotonic() - started < 0.5
    assert channel.uplink_due_s == 7.25
    for sock in (pub, orders):
        sock.close(linger=0)
    driver.close()
