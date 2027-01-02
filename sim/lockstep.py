"""The orrery lockstep driver: the barrier, the clock, the link sockets.

Each simulation step waits for an ack from every vehicle's FSW, one channel per
vehicle: gyro() measures, apply_torque() writes, truth_bytes() reports.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import signal
import struct
import threading
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import zmq
from Basilisk.utilities import macros
from bskforge import step_processes

from sim.contract import (
    CONTRACT_VERSION,
    TOPIC_ACTUATORS,
    TOPIC_DEVFAULTS,
    TOPIC_DEVTRACE,
    TOPIC_HELLO,
    TOPIC_STEP,
    Actuators,
    pack_step,
    unpack_actuators,
    unpack_hello,
)
from sim.eds_link import (
    BurnCommand,
    CamConfig,
    ControlModeCommand,
    DipoleCommand,
    ModuleCommand,
    PayloadCommand,
    PduCommand,
    PointingCommand,
    StepAck,
    decode_burn_command,
    decode_cam_config,
    decode_dipole_command,
    decode_mode_command,
    decode_module_command,
    decode_payload_command,
    decode_pdu_command,
    decode_pointing_command,
    decode_step_ack,
    decode_torque_command,
    encode_sensor_frame,
    encode_torque_command,
    encode_truth_state,
)
from sim.link_emulator import (
    LINK_STATE_FMT,
    MODES,
    TOPIC_LINK_ORDER,
    TOPIC_TRUTH_LINK,
    LinkOrder,
    pack_link_order,
)
from sim.parts import load_registry
from sim.run_control import Refused, RunControl
from sim.watchdog import TOPIC_WATCHDOG, Watchdog, decode_watchdog

# The simulation binds every socket; the FSW connects.
TOPIC_SENSOR = b"SENSOR"
TOPIC_ACK = b"ACK"
TOPIC_CMD = b"CMD"
# CAM, BURN, MODE, POINT and DIPOLE arrive on the cmd socket and are applied on report
# without releasing the barrier. BURN and DIPOLE apply for one tick only, so a lost frame
# shortens a burn or a torquer pulse instead of extending it; MODE and POINT are never re-sent.
TOPIC_CAM = b"CAM"
TOPIC_BURN = b"BURN"
TOPIC_CONTROL_MODE = b"MODE"
TOPIC_POINTING = b"POINT"
TOPIC_DIPOLE = b"DIPOLE"
TOPIC_PDU = b"PDU"
TOPIC_PAYLOAD = b"PAYLOAD"
TOPIC_MODULE_COMMAND = b"MODULE_CMD"
TOPIC_TRUTH = b"TRUTH"
# Ground-station access truth, on the truth socket; the gateway maps TRUTH=1, TRUTH_CONTACT=2.
TOPIC_TRUTH_CONTACT = b"TRUTH_CONTACT"
# Crosslink geometry, on the transmitter's truth socket for the link service.
TOPIC_XLINK_GEOMETRY = b"XLINK_GEOMETRY"
# Equipment manifest, sent every tick on the sensor socket; link control, not telemetry,
# so its EDS container has no TopicId.
TOPIC_EQUIPMENT = b"EQUIPMENT"
# Telemetry topics a channel may publish: the implemented bsk_link rows of
# registry/parts.toml, the same table the FSW reads.
OBSERVER_TOPICS = frozenset(
    p.zmq_topic for p in load_registry() if p.implemented and p.consumer == "bsk_link"
)
SENSOR_ENDPOINT = "tcp://*:5580"
CMD_ENDPOINT = "tcp://*:5581"
TRUTH_ENDPOINT = "tcp://*:5590"
ECHO_ENDPOINT = "tcp://*:5591"

# Wall-clock seconds the barrier waits for StepAck{N} before raising LockStalled.
ACK_TIMEOUT_S = 10.0

# Interval at which the barrier re-sends sensor{N}; fcs answers a repeat idempotently,
# and a restarted FSW rejoins within the ack timeout.
ACK_RETRY_S = 0.5

# StepAck mode from a flight image without fcs: the tick records no fcs mode.
ACK_MODE_NONE = 255

# Maximum wait for the first subscriber (see _await_subscribers).
SUBSCRIBER_WAIT_S = 90.0

# Longest wait between two looks at the run-control socket while pacing or paused.
CONTROL_POLL_S = 0.1

# Largest pace a run accepts, in sim seconds per wall second.
PACE_MAX = 1000.0

# Longest wait for a link emulator to report an uplink released and receipted by gs_tcp.
UPLINK_RECEIPT_WAIT_S = 2.0
# ``LinkState`` fields: the instructor's mode, uplink frames passed and dropped, the one-way
# delay in force, the next uplink arrival (0: none in flight), and command frames handed to
# gs_tcp that it has not receipted.
LINK_STATE_MODE = 0
LINK_STATE_UPLINK_PASSED = 6
LINK_STATE_UPLINK_DROPPED = 7
LINK_STATE_DELAY = 14
LINK_STATE_UPLINK_DUE = 17
LINK_STATE_UNCONFIRMED = 18


class LockStalled(RuntimeError):
    """The FSW stopped acknowledging frames, so the barrier cannot release."""


def _flat(vec: object) -> np.ndarray:
    """Flatten a Basilisk message vector (nested ``[[x],[y]]`` or flat) to numpy."""
    arr = np.asarray(vec, dtype=float)
    return arr.reshape(-1)


def _vec3(vec: np.ndarray) -> tuple[float, float, float]:
    """A payload-ready 3-tuple of plain floats (EdsLib rejects numpy scalars)."""
    flat = _flat(vec)
    if flat.shape != (3,):
        raise ValueError(f"expected a 3-vector, got shape {flat.shape}")
    return (float(flat[0]), float(flat[1]), float(flat[2]))


@dataclass(frozen=True)
class Truth:
    """One instant of the simulation's truth state, before any sensor error.

    Burn counts are what the simulation applied, not what the FSW commanded; the FSW
    never reads these bytes.
    """

    sim_time_s: float
    r_bn_n: tuple[float, float, float]
    v_bn_n: tuple[float, float, float]
    sigma_bn: tuple[float, float, float, float]
    omega_bn_b: tuple[float, float, float]
    burn_impulse_applied_ns: float = 0.0
    burn_ticks_applied: float = 0.0
    burn_ticks_saturated: float = 0.0
    burn_id: float = 0.0
    fuel_remaining_kg: float = float("nan")
    fuel_spent_kg: float = float("nan")
    fuel_ticks_starved: float = 0.0
    fuel_ticks_throttled: float = 0.0


def truth_bytes(truth: Truth) -> bytes:
    """Encode a :class:`Truth` as the ``BSK_LINK/TruthState`` wire frame."""
    return bytes(
        encode_truth_state(
            truth.sim_time_s,
            truth.r_bn_n,
            truth.v_bn_n,
            truth.sigma_bn,
            truth.omega_bn_b,
            burn_impulse_applied_ns=truth.burn_impulse_applied_ns,
            burn_ticks_applied=truth.burn_ticks_applied,
            burn_ticks_saturated=truth.burn_ticks_saturated,
            burn_id=truth.burn_id,
            fuel_remaining_kg=truth.fuel_remaining_kg,
            fuel_spent_kg=truth.fuel_spent_kg,
            fuel_ticks_starved=truth.fuel_ticks_starved,
            fuel_ticks_throttled=truth.fuel_ticks_throttled,
        )
    )


def trajectory_sha256(rate_history: list[tuple[float, float]]) -> str:
    """Hash ``(sim_time_s, |omega_measured|)`` per tick into a determinism digest.

    Despite the name, position, velocity and attitude do not enter the hash, so it
    cannot detect a change in orbital dynamics. Two seeded runs on one binary must match.
    """
    digest = hashlib.sha256()
    for tick_time, rate in rate_history:
        digest.update(struct.pack("<dd", tick_time, rate))
    return digest.hexdigest()


def connect_link_state(endpoint: str) -> zmq.Socket:
    """Return a SUB on a link emulator's state PUB, for a channel's ``link`` socket."""
    sock = zmq.Context.instance().socket(zmq.SUB)
    sock.setsockopt(zmq.SUBSCRIBE, TOPIC_TRUTH_LINK)
    sock.connect(endpoint)
    return sock


def bind_link(
    sensor_endpoint: str = SENSOR_ENDPOINT,
    cmd_endpoint: str = CMD_ENDPOINT,
    truth_endpoint: str = TRUTH_ENDPOINT,
    echo_endpoint: str = ECHO_ENDPOINT,
) -> dict[str, zmq.Socket]:
    """Bind the simulation sockets: PUB sensor/truth/echo, PULL commands.

    The PULL carries FSW torque commands and barrier acks; ``echo`` publishes the
    torque actually applied; ``peers`` reports peers the sensor socket accepts.
    """
    context = zmq.Context.instance()
    bound = {
        "sensor": context.socket(zmq.PUB),
        "cmd": context.socket(zmq.PULL),
        "truth": context.socket(zmq.PUB),
        "echo": context.socket(zmq.PUB),
    }
    endpoints = (sensor_endpoint, cmd_endpoint, truth_endpoint, echo_endpoint)
    # Watch before binding: an FSW already retrying its connect is accepted at once.
    peers = watch_peers(bound["sensor"])
    for sock, endpoint in zip(bound.values(), endpoints, strict=True):
        sock.bind(endpoint)
    return {**bound, "peers": peers}


def watch_peers(sock: zmq.Socket) -> zmq.Socket:
    """Return a monitor socket that receives an event for each peer ``sock`` accepts."""
    return sock.get_monitor_socket(
        events=zmq.EVENT_ACCEPTED, addr=f"inproc://orrery-peers-{id(sock)}"
    )


@dataclass
class LockstepChannel:
    """One vehicle's callbacks, link sockets, counters and histories.

    The frame counter and clock belong to the driver, not the channel.
    """

    name: str
    gyro: Callable[[], np.ndarray]
    apply_torque: Callable[[np.ndarray], None]
    truth_provider: Callable[[], bytes]
    kp: np.ndarray
    # Published every tick under TOPIC_TRUTH_CONTACT when set.
    truth_contact_provider: Callable[[], bytes] | None = None
    # Crosslink geometry rows this vehicle transmits on, ahead of the link order each tick.
    crosslink_provider: Callable[[], list[bytes]] | None = None
    # Topic -> provider, published in insertion order; a provider may return a list,
    # one payload per instance. Keys must be registry topics (see __post_init__).
    observers: dict[str, Callable[[], bytes | list[bytes]]] = field(default_factory=dict)
    # Equipment manifest, sent every tick; None means the FSW reports no equipment check.
    equipment_provider: Callable[[], bytes] | None = None
    # Command handlers, called on report between ticks. When None, the frame is
    # decoded, counted and dropped.
    cam_sink: Callable[[CamConfig], None] | None = None
    burn_sink: Callable[[BurnCommand], None] | None = None
    mode_sink: Callable[[ControlModeCommand], str] | None = None
    pointing_sink: Callable[[PointingCommand], str] | None = None
    dipole_sink: Callable[[DipoleCommand], None] | None = None
    pdu_sink: Callable[[PduCommand], None] | None = None
    payload_sink: Callable[[PayloadCommand], None] | None = None
    module_command_sink: Callable[[ModuleCommand], None] | None = None
    actuator_sink: Callable[[Actuators], None] | None = None
    # Send STEP after a step's last frame: a flight image built on the link contract waits for it.
    step_marker: bool = False
    # A pack's DEVFAULTS body for a step's (time, frame), sent ahead of STEP.
    device_fault_provider: Callable[[float, int], bytes] | None = None
    # Takes each DEVTRACE body the flight image sends.
    device_trace_sink: Callable[[bytes], None] | None = None
    # Takes the newest link emulator state received before a tick, at the start of that tick.
    link_state_sink: Callable[[bytes], None] | None = None
    sockets: dict[str, zmq.Socket] = field(default_factory=dict)
    # Earliest uplink arrival the link emulator has reported and the driver has not landed.
    uplink_due_s: float | None = None
    # The newest link emulator state, unpacked with ``LINK_STATE_FMT``.
    link_state: tuple[Any, ...] | None = None
    # The flight computer's watchdog, from bsk_link's report ahead of each step ack.
    watchdog: Watchdog = field(default_factory=Watchdog)

    stale_torques: int = 0  # torque or ack frames for an earlier frame number
    sensor_retransmits: int = 0  # sensor frames re-sent while waiting
    foreign_frames: int = 0  # frames for a later frame number: a protocol error
    bad_frames: int = 0  # undecodable or malformed multipart frames
    actuator_frames: int = 0  # ACTUATORS frames received
    device_trace_frames: int = 0  # DEVTRACE frames received
    contract_version: int | None = None  # the version the flight image's HELLO declared
    flight_name: str | None = None  # the name the flight image's HELLO gave
    cam_configs: int = 0  # camera configs received
    burn_frames: int = 0  # burn frames received
    mode_frames: int = 0  # control-mode frames received
    pointing_frames: int = 0  # pointing-mode frames received
    dipole_frames: int = 0  # magnetorquer dipole frames received
    pdu_frames: int = 0  # PDU switch commands received
    payload_frames: int = 0  # payload commands received
    module_command_frames: int = 0  # ground module commands received
    fcs_mode: int | None = None  # FCS mode in the last step ack; None without fcs
    rate_history: list[tuple[float, float]] = field(default_factory=list)
    torque_history: list[tuple[float, np.ndarray]] = field(default_factory=list)
    external_torque_history: list[tuple[float, np.ndarray | None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Refuse observer topics that are not implemented registry rows."""
        unknown = [topic for topic in self.observers if topic not in OBSERVER_TOPICS]
        if unknown:
            raise ValueError(
                f"{self.name}: observer topics {unknown} are not implemented registry parts - "
                "the driver publishes only what registry/parts.toml lands"
            )


class LockstepDriver:
    """Steps a Basilisk simulation in lockstep with one FSW instance per channel.

    On each control boundary: measure and publish every channel's sensor frame, wait
    for each FSW to ack that frame, apply the commanded torques (zero if none), then
    step. A missing ack raises ``LockStalled``. Standalone mode skips the barrier and
    applies ``-kp * omega``.
    """

    def __init__(
        self,
        sim: Any,  # noqa: ANN401 - Basilisk SimBaseClass (stub-less SWIG)
        *,
        control_period_s: float,
        gyro: Callable[[], np.ndarray] | None = None,
        apply_torque: Callable[[np.ndarray], None] | None = None,
        truth_provider: Callable[[], bytes] | None = None,
        kp: np.ndarray | None = None,
        channels: list[LockstepChannel] | None = None,
        lockstep: bool = False,
        ack_timeout_s: float = ACK_TIMEOUT_S,
        ack_retry_s: float = ACK_RETRY_S,
        pace: float = 0.0,
        observers: dict[str, Callable[[], bytes | list[bytes]]] | None = None,
        equipment_provider: Callable[[], bytes] | None = None,
        cam_sink: Callable[[CamConfig], None] | None = None,
        burn_sink: Callable[[BurnCommand], None] | None = None,
        mode_sink: Callable[[ControlModeCommand], str] | None = None,
        pointing_sink: Callable[[PointingCommand], str] | None = None,
        dipole_sink: Callable[[DipoleCommand], None] | None = None,
        pdu_sink: Callable[[PduCommand], None] | None = None,
        payload_sink: Callable[[PayloadCommand], None] | None = None,
        module_command_sink: Callable[[ModuleCommand], None] | None = None,
        actuator_sink: Callable[[Actuators], None] | None = None,
        step_marker: bool = False,
        device_fault_provider: Callable[[float, int], bytes] | None = None,
        device_trace_sink: Callable[[bytes], None] | None = None,
        link_state_sink: Callable[[bytes], None] | None = None,
        truth_contact_provider: Callable[[], bytes] | None = None,
        time_origin_s: float = 0.0,
    ) -> None:
        """Set up the channels for an already-built simulation.

        Pass either the single-vehicle callbacks (``gyro``, ``apply_torque``,
        ``truth_provider``, ``kp``, ...) or a list of ``channels``.
        ``control_period_s`` must be an integer multiple of the gcd of the task rates.
        """
        if channels is None:
            missing = [
                label
                for label, value in (
                    ("gyro", gyro),
                    ("apply_torque", apply_torque),
                    ("truth_provider", truth_provider),
                    ("kp", kp),
                )
                if value is None
            ]
            if missing:
                raise ValueError(f"single-channel driver needs {', '.join(missing)} (or channels)")
            assert gyro is not None and apply_torque is not None
            assert truth_provider is not None and kp is not None
            channels = [
                LockstepChannel(
                    name="solo",
                    gyro=gyro,
                    apply_torque=apply_torque,
                    truth_provider=truth_provider,
                    kp=np.asarray(kp, dtype=float),
                    observers=observers or {},
                    equipment_provider=equipment_provider,
                    cam_sink=cam_sink,
                    burn_sink=burn_sink,
                    mode_sink=mode_sink,
                    pointing_sink=pointing_sink,
                    dipole_sink=dipole_sink,
                    pdu_sink=pdu_sink,
                    payload_sink=payload_sink,
                    module_command_sink=module_command_sink,
                    actuator_sink=actuator_sink,
                    step_marker=step_marker,
                    device_fault_provider=device_fault_provider,
                    device_trace_sink=device_trace_sink,
                    link_state_sink=link_state_sink,
                    truth_contact_provider=truth_contact_provider,
                )
            ]
        if not channels:
            raise ValueError("a driver without channels commands nothing")

        self.sim = sim
        self.channels = channels
        self.control_period_s = control_period_s
        # Offset added to reported time only (see sim_time_s).
        self.time_origin_s = float(time_origin_s)
        # Monotonic clock minus time this process was paused (e.g. ``docker pause``), so
        # the ack timeout and pacing do not count a freeze.
        self._last_alive = time.monotonic()
        self._frozen_s = 0.0
        # A gap longer than this between calls is treated as a freeze.
        self._freeze_jump_s = control_period_s + 0.5
        self.lockstep = lockstep
        self.ack_timeout_s = ack_timeout_s
        self.ack_retry_s = ack_retry_s
        # Sim seconds per wall second; 0 runs unpaced. Pacing only sleeps, so a rate the
        # host cannot sustain runs flat out, as pace_report() shows.
        self.pace_rate = float(pace) if pace else 0.0
        # Pacing counts from this (awake wall time, elapsed sim ns); reset on every pace
        # change and resume, so neither a pause nor an earlier pace shifts later ticks.
        self._pace_anchor = (self._awake_now(), 0)
        # While set, the driver holds between ticks and serves only run control.
        self.paused = False
        self.control: RunControl | None = None
        # Each channel's instructor link mode, sent to its link emulator with the pause.
        self.link_modes = ["enforce"] * len(channels)
        # Each channel's ground command count resyncs ordered so far, sent with the link mode.
        self.link_resyncs = [0] * len(channels)
        # Each channel's instructor delay override: (scale, fixed seconds or -1).
        self.link_delays = [(1.0, -1.0)] * len(channels)
        # Each crosslink's instructor mode, by name (sim/crosslinks.MODES).
        self.crosslink_modes: dict[str, str] = {}

        self.frame = 0  # shared by every channel
        self._link_ready = False  # first-subscriber wait done
        # Called with the tick's sim time after its torques are applied; read-only observers.
        self.tick_listeners: list[Callable[[float], None]] = []
        # Stop request, honored at the next control boundary.
        self._stop = threading.Event()

        grid_ns = self._scan_grid_ns()
        period_ns = macros.sec2nano(control_period_s)
        if grid_ns and period_ns % grid_ns:
            raise ValueError(
                f"control period {control_period_s:g}s is not an integer multiple of the "
                f"sim scan grid {grid_ns * 1e-9:g}s; ticks would fall between scans"
            )

    # ---- counters summed over channels; histories from the first channel ----

    @property
    def stale_torques(self) -> int:
        """Replies for already-passed frames, summed over channels."""
        return sum(ch.stale_torques for ch in self.channels)

    @property
    def sensor_retransmits(self) -> int:
        """Sensor re-sends, summed over channels."""
        return sum(ch.sensor_retransmits for ch in self.channels)

    @property
    def foreign_frames(self) -> int:
        """Replies for unsent frames, summed over channels."""
        return sum(ch.foreign_frames for ch in self.channels)

    @property
    def bad_frames(self) -> int:
        """Undecodable or malformed frames, summed over channels."""
        return sum(ch.bad_frames for ch in self.channels)

    @property
    def burn_frames(self) -> int:
        """Burn frames received, summed over channels."""
        return sum(ch.burn_frames for ch in self.channels)

    @property
    def mode_frames(self) -> int:
        """Control-mode frames received, summed over channels."""
        return sum(ch.mode_frames for ch in self.channels)

    @property
    def rate_history(self) -> list[tuple[float, float]]:
        """The first channel's (sim_time_s, |omega|) history."""
        return self.channels[0].rate_history

    @property
    def torque_history(self) -> list[tuple[float, np.ndarray]]:
        """The first channel's applied torques."""
        return self.channels[0].torque_history

    @property
    def external_torque_history(self) -> list[tuple[float, np.ndarray | None]]:
        """The first channel's fcs torques (None when fcs sent none that frame)."""
        return self.channels[0].external_torque_history

    def _scan_grid_ns(self) -> int:
        """GCD of every task period in ns, or 0 when the simulation exposes no tasks."""
        rates = [
            int(task.TaskData.TaskPeriod) for task in (getattr(self.sim, "TaskList", None) or [])
        ]
        return math.gcd(*rates) if rates else 0

    @property
    def sim_time_s(self) -> float:
        """Current simulation time plus ``time_origin_s``, as reported to the FSW.

        The origin shifts only the reported time; Basilisk integrates from zero. Elapsed
        time is ``sim_time_s - time_origin_s``.
        """
        return self.sim.TotalSim.CurrentNanos * 1e-9 + self.time_origin_s

    def attach_link(self, sockets: dict[str, zmq.Socket]) -> None:
        """Attach sockets to channel 0 (single-vehicle runs)."""
        self.attach_channel(0, sockets)

    def attach_channel(self, index: int, sockets: dict[str, zmq.Socket]) -> None:
        """Give one channel its socket set (sensor/cmd/truth/echo)."""
        self.channels[index].sockets = sockets

    def close(self) -> None:
        """Drop every channel's link sockets (no shutdown frames)."""
        for ch in self.channels:
            for sock in ch.sockets.values():
                sock.close(linger=250)  # let the last publishes drain
            ch.sockets = {}

    def flush_link(self) -> None:
        """Discard command frames a PUSH peer queued during a previous run."""
        for ch in self.channels:
            sock = ch.sockets.get("cmd")
            if sock is None:
                continue
            while sock.poll(0, zmq.POLLIN) == zmq.POLLIN:
                try:
                    sock.recv_multipart(flags=zmq.NOBLOCK)
                except zmq.Again:  # pragma: no cover - poll said readable
                    break

    def _await_subscribers(self, timeout_s: float = SUBSCRIBER_WAIT_S) -> list[str]:
        """Wait up to ``timeout_s``, or until a stop request, for each sensor socket to get a peer.

        A sensor socket from :func:`bind_link` counts peers accepted since its bind.
        Returns the names of the channels no peer dialed; the barrier then raises if
        their ack never arrives.
        """
        monitors: dict[zmq.Socket, tuple[str, zmq.Socket]] = {}
        poller = zmq.Poller()
        try:
            for ch in self.channels:
                sensor = ch.sockets.get("sensor")
                if sensor is None:
                    continue
                monitor = ch.sockets.pop("peers", None) or watch_peers(sensor)
                monitors[monitor] = (ch.name, sensor)
                poller.register(monitor, zmq.POLLIN)
            waiting = set(monitors)
            deadline = time.monotonic() + timeout_s
            while waiting and not self._stop.is_set():
                left_ms = int((deadline - time.monotonic()) * 1000)
                if left_ms <= 0:
                    break
                for monitor, _ in poller.poll(min(250, left_ms)):
                    monitor.recv_multipart()
                    if monitor in waiting:
                        waiting.discard(monitor)
                        poller.unregister(monitor)
            return [name for monitor, (name, _) in monitors.items() if monitor in waiting]
        finally:
            for monitor, (_, sensor) in monitors.items():
                sensor.disable_monitor()
                monitor.close()

    def attach_control(self, control: RunControl, hold: bool = False) -> None:
        """Serve ``control`` between ticks and register the time commands on it.

        With ``hold`` the run pauses after its first tick until it is resumed.
        """
        self.control = control
        self.paused = hold
        control.register("pause", self._cmd_pause)
        control.register("resume", self._cmd_resume)
        control.register("pace", self._cmd_pace)

    def clock(self) -> dict[str, Any]:
        """Return whether the run is paused and its pace (None when unpaced)."""
        return {"paused": self.paused, "pace": self.pace_rate or None}

    def _cmd_pause(self, _command: dict[str, Any]) -> dict[str, Any]:
        self.paused = True
        self.publish_link_orders()
        return self.clock()

    def _cmd_resume(self, _command: dict[str, Any]) -> dict[str, Any]:
        self.paused = False
        self.publish_link_orders()
        return self.clock()

    def set_link_mode(self, index: int, mode: str) -> None:
        """Set one channel's link mode and send its link emulator the order now."""
        if mode not in MODES:
            raise Refused(f"link mode is one of {', '.join(MODES)}, not {mode!r}")
        self.link_modes[index] = mode
        self.publish_link_orders()
        wanted = MODES.index(mode)
        self._await_order(index, lambda fields: int(fields[LINK_STATE_MODE]) == wanted)

    def request_resync(self, index: int) -> int:
        """Order one channel's link emulator to resync the command count; return the order."""
        self.link_resyncs[index] += 1
        self.publish_link_orders()
        return self.link_resyncs[index]

    def set_link_delay(self, index: int, scale: float = 1.0, fixed_s: float = -1.0) -> None:
        """Set one channel's delay override and send its link emulator the order now."""
        if scale < 0 or not math.isfinite(scale):
            raise Refused(f"delay scale is a number of at least 0, not {scale!r}")
        if not math.isfinite(fixed_s):
            raise Refused(f"fixed delay is a number of seconds, not {fixed_s!r}")
        self.link_delays[index] = (float(scale), float(fixed_s))
        self.publish_link_orders()
        if fixed_s >= 0 or scale == 0:
            wanted = max(0.0, fixed_s)
            self._await_order(index, lambda fields: float(fields[LINK_STATE_DELAY]) == wanted)

    def _await_order(self, index: int, done: Callable[[tuple[Any, ...]], bool]) -> None:
        """Wait until the link emulator's state is ``done``, so a command sent next follows it.

        Orders and commands travel on separate sockets, which keep no order between them.
        """
        ch = self.channels[index]
        if ch.link_state is None or ch.sockets.get("link") is None or done(ch.link_state):
            return
        if not self._read_link(ch, time.monotonic() + UPLINK_RECEIPT_WAIT_S, done):
            print(
                f"{ch.name}: link emulator did not confirm the link order within "
                f"{UPLINK_RECEIPT_WAIT_S:g} s",
                flush=True,
            )

    def _link_order(self, index: int, landing: bool = False) -> bytes:
        scale, fixed = self.link_delays[index]
        return pack_link_order(
            LinkOrder(
                self.link_modes[index],
                self.paused,
                self.link_resyncs[index],
                self.sim_time_s,
                scale,
                fixed,
                landing,
            )
        )

    def publish_link_orders(self) -> None:
        """Send every channel's link emulator its link mode and whether the run is paused."""
        for index, ch in enumerate(self.channels):
            if ch.sockets:
                ch.sockets["truth"].send_multipart([TOPIC_LINK_ORDER, self._link_order(index)])

    def _cmd_pace(self, command: dict[str, Any]) -> dict[str, Any]:
        raw = command.get("pace")
        if raw is not None and (
            isinstance(raw, bool) or not isinstance(raw, int | float) or not 0 < raw <= PACE_MAX
        ):
            raise Refused(f"pace is a number in (0, {PACE_MAX:g}] or null (unpaced), not {raw!r}")
        achieved = self._pace_achieved()
        self.pace_rate = float(raw) if raw is not None else 0.0
        self._reanchor_pace()
        return {**self.clock(), "achieved": None if achieved is None else round(achieved, 4)}

    def _elapsed_ns(self) -> int:
        return int(self.sim.TotalSim.CurrentNanos)

    def _reanchor_pace(self) -> None:
        self._pace_anchor = (self._awake_now(), self._elapsed_ns())

    def _pace_achieved(self) -> float | None:
        """Sim seconds per awake wall second since the pace was last set, or None."""
        wall0, sim0 = self._pace_anchor
        wall = self._awake_now() - wall0
        return (self._elapsed_ns() - sim0) * 1e-9 / wall if wall > 0 else None

    def _between_ticks(self) -> None:
        """Apply due scenario events, pace the next tick, serve run control, hold while paused."""
        if self.control is not None:
            self.control.run_scheduled(self.frame, self.sim_time_s, self._elapsed_ns() * 1e-9)
        while self.pace_rate and not self._stop.is_set() and not self.paused:
            wall0, sim0 = self._pace_anchor
            lag = wall0 + (self._elapsed_ns() - sim0) * 1e-9 / self.pace_rate - self._awake_now()
            if lag <= 0:
                break
            if self.control is None:
                time.sleep(lag)
                self._last_alive = time.monotonic()  # a pacing sleep is not a freeze
                break
            self.control.serve(self.frame, self.sim_time_s, min(lag, CONTROL_POLL_S))
        if self.control is None:
            return
        self.control.serve(self.frame, self.sim_time_s)
        if not self.paused:
            return
        held_from = time.monotonic()
        while self.paused and not self._stop.is_set():
            self.control.serve(self.frame, self.sim_time_s, CONTROL_POLL_S)
        # A hold is not world time: the ack timeout and the pace both skip it.
        self._frozen_s += time.monotonic() - held_from
        self._last_alive = time.monotonic()
        self._reanchor_pace()

    def _awake_now(self) -> float:
        """Return monotonic time minus any gap longer than ``_freeze_jump_s`` (a pause)."""
        now = time.monotonic()
        gap = now - self._last_alive
        if gap > self._freeze_jump_s:
            self._frozen_s += gap
        self._last_alive = now
        return now - self._frozen_s

    def _await_barrier(
        self, ch: LockstepChannel, frame: int, sensor_bytes: bytes
    ) -> np.ndarray | None:
        """Wait until ``fcs`` acks this frame and return its torque, or None if it sent none.

        Earlier frames are counted and dropped; a later frame or a timeout raises
        ``LockStalled``. The sensor frame is re-sent every ``ack_retry_s``. fcs sends
        torque{N} before StepAck{N} on one socket, so the torque arrives first.
        """
        sock = ch.sockets["cmd"]
        sensor_sock = ch.sockets["sensor"]
        # Name the channel in errors only when there is more than one.
        who = f" from {ch.name}" if len(self.channels) > 1 else ""
        now = self._awake_now()
        deadline = now + self.ack_timeout_s
        next_shout = now + self.ack_retry_s
        torque_for_frame: np.ndarray | None = None
        while True:
            if ch.contract_version not in (None, CONTRACT_VERSION):
                raise LockStalled(
                    f"flight image '{ch.flight_name}'{who} speaks link contract "
                    f"{ch.contract_version}; this world runs {CONTRACT_VERSION}"
                )
            try:
                parts = sock.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                now = self._awake_now()
                if now >= deadline:
                    raise LockStalled(
                        f"no StepAck{who} for frame {frame} within "
                        f"{self.ack_timeout_s:g}s (mission container down? "
                        "see FCS_STEP_ACK counters)"
                    ) from None
                if now >= next_shout:
                    sensor_sock.send_multipart([TOPIC_SENSOR, sensor_bytes])
                    ch.sensor_retransmits += 1
                    next_shout = now + self.ack_retry_s
                time.sleep(0.0005)
                continue
            if len(parts) != 2:
                ch.bad_frames += 1
                continue
            topic, body = parts
            try:
                if topic == TOPIC_CAM:
                    cfg = decode_cam_config(body)
                    ch.cam_configs += 1
                    if ch.cam_sink is not None:
                        ch.cam_sink(cfg)
                    continue
                if topic == TOPIC_BURN:
                    burn = decode_burn_command(body)
                    ch.burn_frames += 1
                    if ch.burn_sink is not None:
                        ch.burn_sink(burn)
                    continue
                if topic == TOPIC_CONTROL_MODE:
                    handover = decode_mode_command(body)
                    ch.mode_frames += 1
                    if ch.mode_sink is not None:
                        ch.mode_sink(handover)
                    continue
                if topic == TOPIC_POINTING:
                    request = decode_pointing_command(body)
                    ch.pointing_frames += 1
                    if ch.pointing_sink is not None:
                        ch.pointing_sink(request)
                    continue
                if topic == TOPIC_DIPOLE:
                    dipoles = decode_dipole_command(body)
                    ch.dipole_frames += 1
                    if ch.dipole_sink is not None:
                        ch.dipole_sink(dipoles)
                    continue
                if topic == TOPIC_PDU:
                    switch = decode_pdu_command(body)
                    ch.pdu_frames += 1
                    if ch.pdu_sink is not None:
                        ch.pdu_sink(switch)
                    continue
                if topic == TOPIC_PAYLOAD:
                    order = decode_payload_command(body)
                    ch.payload_frames += 1
                    if ch.payload_sink is not None:
                        ch.payload_sink(order)
                    continue
                if topic == TOPIC_MODULE_COMMAND:
                    command = decode_module_command(body)
                    ch.module_command_frames += 1
                    if ch.module_command_sink is not None:
                        ch.module_command_sink(command)
                    continue
                if topic == TOPIC_WATCHDOG:
                    ch.watchdog.note(decode_watchdog(body), self.sim_time_s)
                    continue
                if topic == TOPIC_ACTUATORS:
                    actuators = unpack_actuators(body)
                    if actuators.frame < frame:
                        ch.stale_torques += 1
                        continue
                    ch.actuator_frames += 1
                    if ch.actuator_sink is not None:
                        ch.actuator_sink(actuators)
                    continue
                if topic == TOPIC_DEVTRACE:
                    ch.device_trace_frames += 1
                    if ch.device_trace_sink is not None:
                        ch.device_trace_sink(body)
                    continue
                if topic == TOPIC_HELLO:
                    hello = unpack_hello(body)
                    ch.contract_version, ch.flight_name = hello.version, hello.name
                    continue
                if topic == TOPIC_CMD:
                    cmd = decode_torque_command(body)
                elif topic == TOPIC_ACK:
                    cmd = decode_step_ack(body)
                else:
                    ch.bad_frames += 1
                    continue
            except Exception:
                ch.bad_frames += 1
                continue
            if isinstance(cmd, StepAck):
                if cmd.frame == frame:
                    ch.fcs_mode = None if cmd.mode == ACK_MODE_NONE else cmd.mode
                    return torque_for_frame
                if cmd.frame < frame:
                    ch.stale_torques += 1
                    continue
                ch.foreign_frames += 1
                raise LockStalled(
                    f"StepAck{who} for future frame {cmd.frame} while gating "
                    f"{frame}: frame counters disagree between sim and flight "
                    "software"
                )
            if cmd.frame == frame:
                torque_for_frame = np.asarray(cmd.torque_sum_b, dtype=float)
            elif cmd.frame < frame:
                ch.stale_torques += 1
            else:
                ch.foreign_frames += 1

    @staticmethod
    def _note_uplink_due(ch: LockstepChannel, payload: bytes) -> tuple[Any, ...] | None:
        """Keep a link state and the earliest uplink arrival it reports; return its fields."""
        if len(payload) != struct.calcsize(LINK_STATE_FMT):
            return None
        fields = struct.unpack(LINK_STATE_FMT, payload)
        ch.link_state = fields
        due = float(fields[LINK_STATE_UPLINK_DUE])
        if due > 0.0 and (ch.uplink_due_s is None or due < ch.uplink_due_s):
            ch.uplink_due_s = due
        return fields

    def _take_link_state(self, ch: LockstepChannel) -> None:
        """Hand the newest queued link emulator state to the channel's sink."""
        sock = ch.sockets.get("link")
        if sock is None:
            return
        newest = None
        while True:
            try:
                parts = sock.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                break
            if len(parts) == 2 and parts[0] == TOPIC_TRUTH_LINK:
                newest = parts[1]
                self._note_uplink_due(ch, newest)
        if newest is not None and ch.link_state_sink is not None:
            ch.link_state_sink(newest)

    def _read_link(
        self, ch: LockstepChannel, deadline: float, done: Callable[[tuple[Any, ...]], bool]
    ) -> bool:
        """Read link states until one satisfies ``done`` or ``deadline`` (monotonic) passes."""
        sock = ch.sockets["link"]
        while True:
            left_ms = int((deadline - time.monotonic()) * 1000)
            if not sock.poll(max(0, left_ms)):
                return False
            parts = sock.recv_multipart()
            if len(parts) != 2 or parts[0] != TOPIC_TRUTH_LINK:
                continue
            fields = self._note_uplink_due(ch, parts[1])
            if ch.link_state_sink is not None:
                ch.link_state_sink(parts[1])
            if fields is not None and done(fields):
                return True

    @staticmethod
    def _uplink_frames(fields: tuple[Any, ...] | None) -> int:
        """Uplink frames a link state reports passed or dropped."""
        if fields is None:
            return 0
        return int(fields[LINK_STATE_UPLINK_PASSED]) + int(fields[LINK_STATE_UPLINK_DROPPED])

    def uplink_mark(self, index: int) -> int | None:
        """Read every queued link state and return its uplink frame count; None without a link."""
        ch = self.channels[index]
        if ch.sockets.get("link") is None:
            return None
        self._read_link(ch, time.monotonic(), lambda _fields: False)
        return self._uplink_frames(ch.link_state)

    def await_uplink(self, index: int, mark: int | None) -> bool:
        """Wait until a frame past ``mark`` is in flight, dropped, or receipted by gs_tcp.

        ``mark`` comes from :meth:`uplink_mark` before the send; None returns at once. The
        wait ends within ``UPLINK_RECEIPT_WAIT_S``; returns whether the link confirmed it.
        """
        ch = self.channels[index]
        if mark is None:
            return True

        def landed(fields: tuple[Any, ...]) -> bool:
            return self._uplink_frames(fields) > mark and int(fields[LINK_STATE_UNCONFIRMED]) == 0

        if ch.link_state is not None and landed(ch.link_state):
            return True
        if self._read_link(ch, time.monotonic() + UPLINK_RECEIPT_WAIT_S, landed):
            return True
        print(
            f"{ch.name}: link emulator did not confirm the uplink within "
            f"{UPLINK_RECEIPT_WAIT_S:g} s",
            flush=True,
        )
        return False

    def _land_uplinks(self, sim_time_s: float) -> None:
        """Release the uplink due by this tick and wait until gs_tcp has read it.

        A link emulator releases a command only on a landing order; the driver sends one
        ahead of the sensor frame of the first tick that reaches the arrival time and waits
        for a link state with nothing due by this tick and nothing unreceipted, so the
        command is on the bus before the sensor frame.
        """
        landing = [
            (index, ch)
            for index, ch in enumerate(self.channels)
            if ch.uplink_due_s is not None
            and ch.uplink_due_s <= sim_time_s + 1e-9
            and ch.sockets.get("link") is not None
        ]
        if not landing:
            return
        for index, ch in landing:
            ch.uplink_due_s = None
            order = self._link_order(index, landing=True)
            ch.sockets["truth"].send_multipart([TOPIC_LINK_ORDER, order])

        def landed(fields: tuple[Any, ...]) -> bool:
            due = float(fields[LINK_STATE_UPLINK_DUE])
            released = due == 0.0 or due > sim_time_s + 1e-9
            return released and int(fields[LINK_STATE_UNCONFIRMED]) == 0

        deadline = time.monotonic() + UPLINK_RECEIPT_WAIT_S
        for _index, ch in landing:
            if not self._read_link(ch, deadline, landed):
                print(
                    f"{ch.name}: link emulator did not confirm the uplink due by sim "
                    f"{sim_time_s:.3f} s reached gs_tcp within {UPLINK_RECEIPT_WAIT_S:g} s",
                    flush=True,
                )
            if ch.uplink_due_s is not None and ch.uplink_due_s <= sim_time_s + 1e-9:
                ch.uplink_due_s = None

    def control_tick(self) -> np.ndarray:
        """Run one tick: measure all, publish all, wait for all acks, apply all torques.

        Channels are handled in fixed order, so fleet runs are deterministic. FSW
        compute takes zero simulation time. Returns the first channel's applied torque.
        """
        if self.lockstep and not self._link_ready and any(ch.sockets for ch in self.channels):
            # Wait for subscribers before the first tick, which can outlast the ack timeout
            # while the FSW boots. Tests set ORRERY_FIRST_TICK_WAIT_S=0.
            wait_s = float(os.environ.get("ORRERY_FIRST_TICK_WAIT_S", SUBSCRIBER_WAIT_S))
            if wait_s > 0:
                silent = self._await_subscribers(wait_s)
                if silent:
                    print(
                        f"WAIT TIMEOUT: no live peer dialed channel(s) {', '.join(silent)} "
                        f"within {wait_s:g}s - the barrier may stall on frame 1 "
                        "(spacecraft down? port squatted?)",
                        flush=True,
                    )
            self._link_ready = True
        samples = [(ch, np.asarray(ch.gyro(), dtype=float)) for ch in self.channels]
        self.frame += 1
        sim_time_s = self.sim_time_s
        for ch in self.channels:
            self._take_link_state(ch)
        self._land_uplinks(sim_time_s)

        published: list[tuple[LockstepChannel, np.ndarray, bytes]] = []
        for index, (ch, omega_meas) in enumerate(samples):
            sensor_bytes = b""
            if ch.sockets:
                if ch.equipment_provider is not None:
                    # Manifest first: ZeroMQ preserves order on one socket.
                    ch.sockets["sensor"].send_multipart([TOPIC_EQUIPMENT, ch.equipment_provider()])
                sensor_bytes = bytes(encode_sensor_frame(sim_time_s, _vec3(omega_meas), self.frame))
                ch.sockets["sensor"].send_multipart([TOPIC_SENSOR, sensor_bytes])
                ch.sockets["truth"].send_multipart([TOPIC_TRUTH, ch.truth_provider()])
                if ch.crosslink_provider is not None:
                    for row in ch.crosslink_provider():
                        ch.sockets["truth"].send_multipart([TOPIC_XLINK_GEOMETRY, row])
                # The link order goes ahead of the access row it applies to.
                ch.sockets["truth"].send_multipart([TOPIC_LINK_ORDER, self._link_order(index)])
                if ch.truth_contact_provider is not None:
                    ch.sockets["truth"].send_multipart(
                        [TOPIC_TRUTH_CONTACT, ch.truth_contact_provider()]
                    )
                for topic, provider in ch.observers.items():
                    # Telemetry, outside the barrier; a list sends one frame per instance.
                    sampled = provider()
                    for payload in sampled if isinstance(sampled, list) else [sampled]:
                        ch.sockets["sensor"].send_multipart([topic.encode("ascii"), payload])
                if ch.device_fault_provider is not None:
                    ch.sockets["sensor"].send_multipart(
                        [TOPIC_DEVFAULTS, ch.device_fault_provider(sim_time_s, self.frame)]
                    )
                if ch.step_marker:
                    ch.sockets["sensor"].send_multipart(
                        [TOPIC_STEP, pack_step(sim_time_s, self.frame)]
                    )
            published.append((ch, omega_meas, sensor_bytes))

        gated: list[tuple[LockstepChannel, np.ndarray, np.ndarray]] = []
        for ch, omega_meas, sensor_bytes in published:
            if self.lockstep:
                external = self._await_barrier(ch, self.frame, sensor_bytes)
                ch.external_torque_history.append(
                    (sim_time_s, None if external is None else external.copy())
                )
                torque = np.zeros(3) if external is None else external
            else:
                torque = -ch.kp * omega_meas
            gated.append((ch, omega_meas, torque))

        # Torques are written only after every ack, so a stalled tick changes nothing.
        applied_first: np.ndarray | None = None
        for ch, omega_meas, torque in gated:
            ch.apply_torque(torque)
            ch.rate_history.append((sim_time_s, float(np.linalg.norm(omega_meas))))
            ch.torque_history.append((sim_time_s, torque.copy()))
            if ch.sockets:
                # Echo the applied torque for ground and tests.
                ch.sockets["echo"].send_multipart(
                    [TOPIC_CMD, bytes(encode_torque_command(sim_time_s, _vec3(torque), self.frame))]
                )
            if applied_first is None:
                applied_first = torque
        assert applied_first is not None  # channels is never empty
        for listener in self.tick_listeners:
            listener(sim_time_s)
        return applied_first

    def pace_report(self) -> str | None:
        """Report the requested and achieved pace, or None for an unpaced run."""
        if not self.pace_rate:
            return None
        wall = self._awake_now() - self._pace_anchor[0]
        achieved = self._pace_achieved() or 0.0
        return (
            f"pace: declared {self.pace_rate:g}x, achieved {achieved:g} sim-s per wall-s "
            f"over {wall:.0f} s of world time"
        )

    def request_stop(self) -> None:
        """Ask ``run_to`` to return after the current tick completes (signal-safe)."""
        self._stop.set()

    @property
    def stop_requested(self) -> bool:
        """Whether a stop request is pending (or ended the run)."""
        return self._stop.is_set()

    def run_to(self, sim_time_s: float) -> None:
        """Advance the simulation to ``sim_time_s`` (reported time), one tick per control period.

        Each ``bskforge.step_processes`` call runs one scan (including Basilisk events); a
        tick runs only when a scan lands on a control boundary. Torque commanded at tick k
        is held over ``[k, k+1)``. ``sim_time_s = inf`` runs until ``request_stop()``.
        """
        if self._stop.is_set():
            return
        # CurrentNanos excludes the origin offset, so convert the target to elapsed time.
        horizon = (
            None if math.isinf(sim_time_s) else macros.sec2nano(sim_time_s - self.time_origin_s)
        )
        period_ns = macros.sec2nano(self.control_period_s)
        self._reanchor_pace()
        resumed_ns = self.sim.TotalSim.CurrentNanos
        # On resume, start from the current boundary and run the tick the previous call
        # stopped short of, so splitting a run does not change it.
        prev_boundary_index = int(resumed_ns // period_ns) if resumed_ns else -1
        if resumed_ns and resumed_ns % period_ns == 0 and (horizon is None or resumed_ns < horizon):
            self.control_tick()
        while horizon is None or self.sim.TotalSim.NextTaskTime <= horizon:
            with stop_signals_held():
                step_processes(self.sim)
            current_ns = self.sim.TotalSim.CurrentNanos
            if horizon is not None and current_ns >= horizon:
                break  # no tick at the horizon itself
            boundary_index = current_ns // period_ns
            if current_ns % period_ns:
                # Off-boundary scan; skipping a whole boundary means the grid does not
                # divide the control period.
                if boundary_index - prev_boundary_index > 1:
                    raise RuntimeError(
                        f"scans skipped control boundary {boundary_index}: "
                        "scan grid does not divide the control period"
                    )
                continue
            if boundary_index == prev_boundary_index:
                continue  # boundary already ticked
            prev_boundary_index = boundary_index
            self.control_tick()
            self._between_ticks()
            if self._stop.is_set():
                return


#: Signals that stop a run.
STOP_SIGNALS = frozenset({signal.SIGINT, signal.SIGTERM})


@contextlib.contextmanager
def stop_signals_held() -> Generator[None]:
    """Hold SIGINT and SIGTERM; one that arrives meanwhile is handled on leaving.

    A signal must not interrupt a Basilisk step: vizInterface reads an interrupted
    wait on the renderer as a lost reply and raises.
    """
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def install_stop_handlers(driver: LockstepDriver) -> None:
    """Stop the run at the next control boundary on SIGINT or SIGTERM."""

    def _request_stop(_signum: int, _frame: object) -> None:
        driver.request_stop()

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
