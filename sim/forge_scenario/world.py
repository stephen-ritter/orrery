"""Simulation worlds: ``ForgeScenario`` flies one vehicle, ``ForgeFleet`` flies N on one clock."""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np
from bskforge import ScenarioRunner
from bskforge.schema.data import DataSection
from bskforge.schema.fsw import HillFrameRelativeTranslation
from bskforge.schema.sensors import CameraConfig

from sim.crosslinks import CrosslinkError, Link, geometry, pack_geometry
from sim.crosslinks import load as load_crosslinks
from sim.detumble_scenario import GYRO_BIAS_RADS, GYRO_NOISE_SIGMA_RADS, KP_RADS
from sim.eds_link import ControlModeCommand
from sim.fleet import scenario_vehicles
from sim.forge_scenario.body import ForgeBody
from sim.forge_scenario.common import DEFAULT_SCENARIO, ForgeError
from sim.forge_scenario.effectors import MODE_GROUPS
from sim.forge_scenario.equipment import equipment_provider
from sim.forge_scenario.streams import sim_observers
from sim.lockstep import (
    ACK_TIMEOUT_S,
    LockstepChannel,
    LockstepDriver,
    Truth,
    truth_bytes,
)
from sim.memory import MemorySectionError
from sim.memory import load as load_memory
from sim.module_commands import CommandError
from sim.module_commands import load as load_commands
from sim.module_telemetry import TelemetryError
from sim.module_telemetry import load as load_telemetry
from sim.pack_devices import DeviceTrace, PackDeviceError
from sim.pack_devices import declared as declared_devices
from sim.pack_effectors import PackEffectorError
from sim.pack_effectors import attach as attach_effectors
from sim.pack_effectors import declared as declared_effectors
from sim.pack_section import PackSectionError
from sim.pack_section import load as load_packs
from sim.payload import PayloadError
from sim.payload import load as load_payloads
from sim.pdu import Pdu, PduError
from sim.pdu import load as load_pdus
from sim.pointing import pointing_wrap
from sim.scenario_events import ScenarioEvent, load_config
from sim.scene_modules import SceneModuleError
from sim.scene_modules import connect as connect_scene
from sim.scene_modules import declared as scene_modules
from sim.track import (
    Camera,
    Recorders,
    Station,
    TrackRecorder,
    camera_boresight,
    header,
)
from sim.viz_record import apply_recording

#: The bskforge FSW sections a scenario may run in Basilisk; any other belongs to cFS.
#: Except ``estimator``, ``modes``, ``default_mode`` and ``reference_offset_B``, each one
#: commands an effector,
#: which ``ForgeBody`` then leaves to that algorithm instead of the cFS command.
SIM_FSW_SECTIONS = frozenset(
    {
        "estimator",
        "guidance",
        "reference_offset_B",
        "modes",
        "default_mode",
        "control",
        "deadband",
        "allocation",
        "translation",
        "momentum_management",
        "desaturation",
    }
)
#: Momentum management laws the simulation flies; the rest need an effector path orrery
#: does not hand over.
SIM_MOMENTUM_LAWS = frozenset({"mtbMomentumManagementSimple"})


def _hill_error_m(station: Truth, other: Truth, hold_H: Iterable[float]) -> float:
    """Distance of ``other`` from ``hold_H`` in ``station``'s Hill frame (radial, along, normal)."""
    radial = np.asarray(station.r_bn_n, dtype=float)
    velocity = np.asarray(station.v_bn_n, dtype=float)
    radial = radial / np.linalg.norm(radial)
    normal = np.cross(radial, velocity)
    normal = normal / np.linalg.norm(normal)
    along = np.cross(normal, radial)
    delta = np.asarray(other.r_bn_n, dtype=float) - np.asarray(station.r_bn_n, dtype=float)
    offset_H = np.array([delta @ radial, delta @ along, delta @ normal])
    return float(np.linalg.norm(offset_H - np.asarray(hold_H, dtype=float)))


def _reject_fsw(sc_cfg: Any, scenario_path: str | Path) -> None:  # noqa: ANN401 - bskforge model
    """Refuse an FSW section outside ``SIM_FSW_SECTIONS``, or an empty ``[spacecraft.fsw]``."""
    if sc_cfg.fsw is None:
        return
    refused = sorted(set(sc_cfg.fsw.model_fields_set) - SIM_FSW_SECTIONS)
    if refused or not sc_cfg.fsw.model_fields_set:
        named = f"[spacecraft.fsw.{refused[0]}]" if refused else "[spacecraft.fsw]"
        raise ForgeError(
            f"{named} in {sc_cfg.name!r} ({scenario_path}): the "
            "control law lives in cFS fcs_app, not in the simulator; a simulation that "
            "flies its own controller must name one of "
            f"{', '.join(sorted(SIM_FSW_SECTIONS))} - otherwise delete it"
        )
    law = sc_cfg.fsw.momentum_management
    if law is not None and law.type not in SIM_MOMENTUM_LAWS:
        raise ForgeError(
            f"[spacecraft.fsw.momentum_management] {law.type} in {sc_cfg.name!r} "
            f"({scenario_path}): it drives the thrusters, which fcs burns and station-keeping "
            "hand over; use mtbMomentumManagementSimple on magnetorquers, or fcs wheel "
            "unloading (FCS.Momentum)"
        )


def _resolve_control_period(
    config: Any,  # noqa: ANN401 - bskforge model
    override: float | None,
    scenario_path: str | Path,
) -> float:
    """Return the lockstep tick from ``[simulation.dt] fsw``; refuse a disagreeing override."""
    fsw_s = config.simulation.dt.fsw
    if override is not None and override != fsw_s:
        raise ForgeError(
            f"--control-period {override:g} s disagrees with [simulation.dt] "
            f"fsw = {fsw_s:g} s in {scenario_path}: the scenario owns the "
            "FSW tick - change the TOML, or pass a matching value"
        )
    return fsw_s


def _aim_renderer(ctx: Any) -> None:  # noqa: ANN401 - a bskforge build context
    """Point the viz interface at ``ORRERY_RENDER_HOST`` and ``ORRERY_RENDER_PORT``."""
    host = os.environ.get("ORRERY_RENDER_HOST", "")
    port = os.environ.get("ORRERY_RENDER_PORT", "")
    viz = getattr(ctx, "viz", None)
    if host and viz is not None:
        viz.reqComAddress = host
    if port and viz is not None:
        viz.reqPortNumber = port


class _ForgeWorld:
    """Scenario loading, the Basilisk build and the lockstep counters both worlds share."""

    _driver: LockstepDriver

    def _build(
        self,
        scenario_path: str | Path,
        control_period_s: float | None,
        clock_offset_s: float,
        viz_record: str | Path | None,
        check_count: Callable[[Any], None],
    ) -> tuple[Any, Any, float]:
        """Load and validate the TOML, then build it; return (config, context, control period).

        Every refusal happens before anything is built.
        """
        config, events = load_config(scenario_path)
        self.events: list[ScenarioEvent] = events
        try:
            self.pdus: dict[str, Pdu] = load_pdus(scenario_path)
            self.payloads = load_payloads(scenario_path)
            self.telemetry = load_telemetry(scenario_path)
            self.commands = load_commands(scenario_path)
            load_memory(scenario_path)
            self.crosslinks = load_crosslinks(scenario_path)
            self.packs: dict[str, str] = load_packs(scenario_path)
            self.devices: dict[str, list[str]] = declared_devices()
        except (
            CrosslinkError,
            PackSectionError,
            PackDeviceError,
            PduError,
            PayloadError,
            TelemetryError,
            CommandError,
            MemorySectionError,
        ) as exc:
            raise ForgeError(f"{scenario_path}: {exc}") from exc
        check_count(config)
        for sc_cfg in config.spacecraft:
            _reject_fsw(sc_cfg, scenario_path)
            payload = self.payloads.get(sc_cfg.name)
            if payload is not None:
                if sc_cfg.data is not None:
                    raise ForgeError(
                        f"{scenario_path}: [payload.{sc_cfg.name}] builds the vehicle's "
                        "data storage; drop its [spacecraft.data]"
                    )
                sc_cfg.data = DataSection.model_validate(payload.data_section())
        control_period_s = _resolve_control_period(config, control_period_s, scenario_path)
        # Recording must be configured before the build reads the config.
        self.viz_recording: Path | None = (
            apply_recording(config, viz_record) if viz_record is not None else None
        )

        built = ScenarioRunner(config).build()
        try:
            for line in attach_effectors(built.context, config, declared_effectors()):
                print(line)
        except PackEffectorError as exc:
            raise ForgeError(f"{scenario_path}: {exc}") from exc
        _aim_renderer(built.context)
        try:
            for line in connect_scene(built.context, config, scene_modules()):
                print(line)
        except SceneModuleError as exc:
            raise ForgeError(f"{scenario_path}: {exc}") from exc
        self.ctx = built.context
        self.config = config
        self.scenario_path = str(scenario_path)
        self.track: TrackRecorder | None = None
        # Messages a track reads; both exist before InitializeSimulation resets modules.
        self._planet_msg = built.context.rotating_planet_msg()
        self._sun_msg = built.context.ensure_sun_msg()
        self.clock_offset_s = float(clock_offset_s)
        if self.clock_offset_s:
            print(
                f"clock origin: timecodes read from +{self.clock_offset_s:.0f} s - "
                "labels only; the world integrates from 0 and every dt is unchanged"
            )
        return config, built.context, control_period_s

    def _track_bodies(self) -> list[ForgeBody]:
        raise NotImplementedError

    def track_bodies(self) -> list[ForgeBody]:
        """Every spacecraft, in driver channel order."""
        return self._track_bodies()

    def attach_track(self, directory: str | Path) -> TrackRecorder:
        """Record every spacecraft's truth at every dynamics step into ``directory``."""
        bodies = self._track_bodies()
        index = {body.name: i for i, body in enumerate(bodies)}
        stations = list(self.config.ground_station)
        moon_msg = self.ctx.planet_state_msgs.get("moon")
        recorders = Recorders(
            spacecraft=[body.bundle.sc.scStateOutMsg.recorder() for body in bodies],
            planet=self._planet_msg.recorder(),
            sun=self._sun_msg.recorder(),
            moon=moon_msg.recorder() if moon_msg is not None else None,
            access=[
                (s, index[vehicle], msg.recorder())
                for s, station in enumerate(stations)
                for (name, vehicle), msg in self.ctx.ground_access_msgs.items()
                if name == station.name and vehicle in index
            ],
        )
        for recorder in recorders.all():
            self.ctx.add_dyn(recorder)
        track = TrackRecorder(
            Path(directory),
            header(
                scenario=Path(self.scenario_path).stem,
                central_body=self.config.world.central_body.lower(),
                radius_m=float(self.ctx.central_body.radEquator),
                epoch=self.config.world.epoch,
                dt_s=float(self.config.simulation.dt.dynamics),
                spacecraft=[body.name for body in bodies],
                stations=[
                    Station(s.name, s.lat, s.long, s.elevation, s.min_elevation) for s in stations
                ],
                cameras=self._track_cameras(index),
            ),
            recorders,
            self._driver.time_origin_s,
        )
        self._driver.tick_listeners.append(track.tick)
        self.track = track
        return track

    def _track_cameras(self, index: dict[str, int]) -> list[Camera]:
        """Every rendered ``[[camera]]`` and landmark camera on a tracked spacecraft."""
        cameras = [
            Camera(
                name=f"camera {cam.camera_id}",
                spacecraft=index[cam.parent],
                boresight_B=camera_boresight(cam.sigma_CB),
                fov_rad=float(cam.field_of_view),
            )
            for cam in self.config.camera
            if cam.parent in index
        ]
        for sc_cfg in self.config.spacecraft:
            if sc_cfg.name not in index:
                continue
            for sensor in sc_cfg.sensors:
                if not isinstance(sensor, CameraConfig):
                    continue
                height_m = sensor.resolution[1] * sensor.pixel_size
                cameras.append(
                    Camera(
                        name=sensor.name,
                        spacecraft=index[sc_cfg.name],
                        boresight_B=camera_boresight(sensor.sigma_CB),
                        fov_rad=2.0 * math.atan(height_m / (2.0 * sensor.focal_length)),
                    )
                )
        return cameras

    def _clock(self) -> tuple[float, int]:
        """Return (labelled sim time, frame) of the most recent tick."""
        return self._driver.sim_time_s, self._driver.frame

    def record_device_trace(self, path: Path) -> DeviceTrace:
        """Write every pack device's bus traffic to ``path`` (``sim/pack_devices.py``)."""
        self.device_trace = DeviceTrace(path, self.devices)
        return self.device_trace

    def _device_traced(self, vehicle: str, frame: bytes) -> None:
        trace = getattr(self, "device_trace", None)
        if trace is not None:
            trace.write(vehicle, self._clock()[0], frame)

    def _channel_callbacks(
        self,
        body: ForgeBody,
        kp_rads: np.ndarray,
        equipment_override: dict[str, bool] | None,
        equipment_digest: str | None,
        equipment_declare_ids: dict[str, set[int]] | None,
    ) -> dict[str, Any]:
        """Return the lockstep callbacks for one vehicle, except its torque and mode sinks."""
        return {
            "gyro": body.gyro,
            "truth_provider": lambda: truth_bytes(body.truth()),
            "kp": np.asarray(kp_rads, dtype=float),
            "observers": sim_observers(body, self._clock),
            "truth_contact_provider": (
                (lambda: body.contact_state_bytes(*self._clock())) if body.has_sim_contact else None
            ),
            "link_state_sink": (
                (lambda payload: body.apply_link_state(payload, *self._clock()))
                if body.has_sim_transponder
                else None
            ),
            "cam_sink": body.apply_cam_config if body.has_sim_cam else None,
            "burn_sink": body.apply_burn if body.has_thrusters else None,
            "pointing_sink": body.apply_pointing if body.has_sim_guidance else None,
            "dipole_sink": body.apply_dipoles if body.has_torquers else None,
            "actuator_sink": body.apply_actuators,
            "step_marker": body.name in self.packs,
            "device_fault_provider": body.device_faults_frame if body.devices else None,
            "device_trace_sink": (
                (lambda frame: self._device_traced(body.name, frame)) if body.devices else None
            ),
            "pdu_sink": body.apply_pdu_command if body.has_pdu else None,
            "payload_sink": body.apply_payload_command if body.has_payload else None,
            "module_command_sink": (
                body.apply_module_command if body.has_module_commands else None
            ),
            "equipment_provider": equipment_provider(
                body,
                self._clock,
                equipment_override,
                equipment_digest,
                equipment_declare_ids,
            ),
        }

    @property
    def driver(self) -> LockstepDriver:
        """The underlying lockstep driver."""
        return self._driver

    def flush_link(self) -> None:
        """Discard stale queue contents from a previous run before the first tick."""
        self._driver.flush_link()

    def close(self) -> None:
        """Write the track's last steps, then release the link sockets."""
        if self.track is not None:
            self.track.close()
        self._driver.close()

    def run_to(self, sim_time_s: float) -> None:
        """Advance the dynamics to ``sim_time_s``, one control tick per period."""
        self._driver.run_to(sim_time_s)

    @property
    def frame(self) -> int:
        """Frame number of the most recent tick, shared by every vehicle."""
        return self._driver.frame

    @property
    def sim_time_s(self) -> float:
        """Current simulation time in seconds."""
        return self._driver.sim_time_s

    @property
    def stale_torques(self) -> int:
        """Torque replies for frames already passed, summed over vehicles."""
        return self._driver.stale_torques

    @property
    def sensor_retransmits(self) -> int:
        """Sensor frames re-sent while waiting for an ack, summed over vehicles."""
        return self._driver.sensor_retransmits

    @property
    def foreign_frames(self) -> int:
        """Replies for frames not yet sent, summed over vehicles."""
        return self._driver.foreign_frames

    @property
    def bad_frames(self) -> int:
        """Undecodable or malformed multipart frames, summed over vehicles."""
        return self._driver.bad_frames


def _image_sender(sensor: Any) -> Callable[[bytes], None]:  # noqa: ANN401 - zmq socket
    """Return a sender of one IMG payload on the sensor PUB, which drops rather than blocks."""
    return lambda payload: sensor.send_multipart([ForgeBody.IMG_TOPIC, payload])


class ForgeScenario(_ForgeWorld):
    """A single bskforge-built spacecraft driven by the lockstep loop.

    Same interface as ``DetumbleScenario``, so ``SIM_MODULE`` can select either.
    """

    def __init__(
        self,
        scenario_path: str | Path = DEFAULT_SCENARIO,
        control_period_s: float | None = None,
        clock_offset_s: float = 0.0,
        seed: int = 20261120,
        gyro_noise_sigma_rads: float = GYRO_NOISE_SIGMA_RADS,
        gyro_bias_rads: np.ndarray = GYRO_BIAS_RADS,
        kp_rads: np.ndarray = KP_RADS,
        lockstep: bool = False,
        ack_timeout_s: float = ACK_TIMEOUT_S,
        ack_retry_s: float = 0.5,
        pace: float = 0.0,
        equipment_override: dict[str, bool] | None = None,
        equipment_digest: str | None = None,
        equipment_declare_ids: dict[str, set[int]] | None = None,
        viz_record: str | Path | None = None,
    ) -> None:
        """Load the TOML, build and initialize the simulation.

        Raises:
            ForgeError: more than one spacecraft (use ``ForgeFleet``), a disallowed FSW
                section, or a ``--control-period`` that disagrees with ``[simulation.dt] fsw``.
        """

        def one_vehicle(config: Any) -> None:  # noqa: ANN401 - bskforge model
            if len(config.spacecraft) != 1:
                raise ForgeError(
                    f"orrery sims carry exactly one spacecraft, "
                    f"got {len(config.spacecraft)}; command a fleet with ForgeFleet"
                )

        config, ctx, control_period_s = self._build(
            scenario_path, control_period_s, clock_offset_s, viz_record, one_vehicle
        )
        sc_cfg = config.spacecraft[0]
        self.name = sc_cfg.name
        self.sim = ctx.sim
        self.body = ForgeBody(
            ctx,
            sc_cfg,
            seed=seed,
            gyro_noise_sigma_rads=gyro_noise_sigma_rads,
            gyro_bias_rads=gyro_bias_rads,
            control_period_s=control_period_s,
            pdu=self.pdus.get(sc_cfg.name),
            payload=self.payloads.get(sc_cfg.name),
            telemetry=self.telemetry.get(sc_cfg.name),
            commands=self.commands.get(sc_cfg.name),
            devices=self.devices.get(sc_cfg.name),
        )
        self.bundle = self.body.bundle

        # Build the loop before InitializeSimulation: no simulation step may run before
        # its first tick, or digests change and vizInterface divides by an unset renderRate.
        self._driver = LockstepDriver(
            ctx.sim,
            time_origin_s=self.clock_offset_s,
            control_period_s=control_period_s,
            apply_torque=self.body.write_torque,
            mode_sink=self.body.apply_mode_command if self.body.has_control_modes else None,
            lockstep=lockstep,
            ack_timeout_s=ack_timeout_s,
            ack_retry_s=ack_retry_s,
            pace=pace,
            **self._channel_callbacks(
                self.body,
                kp_rads,
                equipment_override,
                equipment_digest,
                equipment_declare_ids,
            ),
        )

        ctx.sim.InitializeSimulation()

    def _track_bodies(self) -> list[ForgeBody]:
        return [self.body]

    def attach_link(self, sockets: dict) -> None:
        """Publish every link frame (SENSOR/CMD/TRUTH) on the given bound sockets."""
        self._driver.attach_link(sockets)
        if self.body.store_active:
            self.body.attach_store_emitter(_image_sender(sockets["sensor"]))

    def control_tick(self) -> np.ndarray:
        """Run one measure -> publish -> barrier -> torque step."""
        return self._driver.control_tick()

    @property
    def rate_history(self) -> list[tuple[float, float]]:
        """(sim_time_s, |omega_measured|) per tick, used for determinism digests."""
        return self._driver.rate_history

    @property
    def torque_history(self) -> list[tuple[float, np.ndarray]]:
        """(sim_time_s, applied torque) per tick."""
        return self._driver.torque_history

    @property
    def external_torque_history(self) -> list[tuple[float, np.ndarray | None]]:
        """(sim_time_s, fcs torque or None) per lockstep tick."""
        return self._driver.external_torque_history

    def truth(self) -> Truth:
        """Return the truth state."""
        return self.body.truth()

    def gyro(self) -> np.ndarray:
        """Return the measured body rate."""
        return self.body.gyro()

    @property
    def wheel_speeds(self) -> np.ndarray | None:
        """Wheel speeds [rad/s], or None without wheels."""
        return self.body.wheel_speeds

    def _onboard_state_bytes(self) -> bytes:
        """Pack one OnboardState frame for the current tick."""
        return self.body.onboard_state_bytes(self._driver.sim_time_s, self._driver.frame)

    def rate_norm(self) -> float:
        """Current *true* rate norm [rad/s] from the dynamics, not the gyro."""
        return self.body.rate_norm()


class ForgeFleet(_ForgeWorld):
    """N spacecraft in one bskforge simulation, each with its own FSW link, on one clock.

    Each ``[[spacecraft]]`` block becomes a :class:`ForgeBody` with its own channel and
    sockets (ports from ``sim.fleet.ports`` by block index). A vehicle whose FSW stops
    acking raises ``LockStalled`` naming it.
    """

    def __init__(
        self,
        scenario_path: str | Path,
        control_period_s: float | None = None,
        clock_offset_s: float = 0.0,
        seed: int = 20261120,
        gyro_noise_sigma_rads: float = GYRO_NOISE_SIGMA_RADS,
        gyro_bias_rads: np.ndarray = GYRO_BIAS_RADS,
        kp_rads: np.ndarray = KP_RADS,
        lockstep: bool = False,
        ack_timeout_s: float = ACK_TIMEOUT_S,
        ack_retry_s: float = 0.5,
        pace: float = 0.0,
        port_base: int = 0,
        equipment_override: dict[str, bool] | None = None,
        equipment_digest: str | None = None,
        equipment_declare_ids: dict[str, set[int]] | None = None,
        viz_record: str | Path | None = None,
        pointing: tuple[str, str, float] | None = None,
    ) -> None:
        """Load the multi-vehicle TOML, build every body, initialize once.

        Raises:
            ForgeError: an empty fleet, a disallowed FSW section, a ``--control-period``
                that disagrees with ``[simulation.dt] fsw``, or vehicle order differing
                between the raw TOML and the validated config.
        """

        def any_vehicles(config: Any) -> None:  # noqa: ANN401 - bskforge model
            if not config.spacecraft:
                raise ForgeError(f"{scenario_path}: a fleet needs at least one spacecraft")

        config, ctx, control_period_s = self._build(
            scenario_path, control_period_s, clock_offset_s, viz_record, any_vehicles
        )
        self.vehicles = scenario_vehicles(scenario_path, port_base=port_base)
        if [v.name for v in self.vehicles] != [sc.name for sc in config.spacecraft]:
            raise ForgeError(
                "derived vehicle order disagrees with the built config - "
                "the raw TOML and the validator must agree on block order"
            )
        self.bodies = [
            ForgeBody(
                ctx,
                sc_cfg,
                seed=seed + index,
                gyro_noise_sigma_rads=gyro_noise_sigma_rads,
                gyro_bias_rads=gyro_bias_rads,
                control_period_s=control_period_s,
                pdu=self.pdus.get(sc_cfg.name),
                payload=self.payloads.get(sc_cfg.name),
                telemetry=self.telemetry.get(sc_cfg.name),
                commands=self.commands.get(sc_cfg.name),
                devices=self.devices.get(sc_cfg.name),
            )
            for index, sc_cfg in enumerate(config.spacecraft)
        ]

        # Optional pointing controller for rendezvous: from ``engage_s`` (sim.rendezvous_ats) the
        # chaser's torque is replaced by target pointing.
        by_name = {body.name: body for body in self.bodies}
        if pointing is not None:
            chaser, target, engage_s = pointing
            if chaser not in by_name or target not in by_name:
                missing = sorted({chaser, target} - set(by_name))
                raise ForgeError(
                    f"--pointing names vehicles this fleet does not carry: {missing} "
                    f"(this world has {sorted(by_name)})"
                )
            if engage_s < 0.0:
                raise ForgeError(f"--pointing engage second is negative: {engage_s}")

        def _torque_sink_for(body: ForgeBody) -> Callable[[np.ndarray], None]:
            if pointing is None or body.name != pointing[0]:
                return body.write_torque
            return pointing_wrap(body.write_torque, body, by_name[pointing[1]], pointing[2])

        # Build the loop before InitializeSimulation (see ForgeScenario).
        self._driver = LockstepDriver(
            ctx.sim,
            time_origin_s=self.clock_offset_s,
            control_period_s=control_period_s,
            channels=[
                LockstepChannel(
                    name=body.name,
                    apply_torque=_torque_sink_for(body),
                    mode_sink=self._mode_sink_for(body) if body.has_control_modes else None,
                    **self._channel_callbacks(
                        body,
                        kp_rads,
                        equipment_override,
                        equipment_digest,
                        equipment_declare_ids,
                    ),
                )
                for body in self.bodies
            ],
            lockstep=lockstep,
            ack_timeout_s=ack_timeout_s,
            ack_retry_s=ack_retry_s,
            pace=pace,
        )

        self._driver.crosslink_modes = {link.name: "enforce" for link in self.crosslinks}
        radius_m = float(ctx.central_body.radEquator)
        for channel, body in zip(self._driver.channels, self.bodies, strict=True):
            sending = [link for link in self.crosslinks if link.transmitter == body.name]
            if sending:
                channel.crosslink_provider = self._crosslink_provider(sending, by_name, radius_m)

        ctx.sim.InitializeSimulation()

    def _crosslink_provider(
        self, sending: list[Link], by_name: dict[str, ForgeBody], radius_m: float
    ) -> Callable[[], list[bytes]]:
        def rows() -> list[bytes]:
            out = []
            for link in sending:
                r_tx = by_name[link.transmitter].state()[0]
                r_rx = by_name[link.receiver].state()[0]
                range_m, delay_s, in_range, blocked = geometry(
                    r_tx, r_rx, link.max_range_m, radius_m
                )
                out.append(
                    pack_geometry(
                        self._driver.sim_time_s,
                        self._driver.frame,
                        link.index,
                        range_m,
                        delay_s,
                        in_range,
                        blocked,
                        self._driver.crosslink_modes.get(link.name, "enforce"),
                    )
                )
            return out

        return rows

    def _track_bodies(self) -> list[ForgeBody]:
        return self.bodies

    def attach_links(self, socket_sets: list[dict]) -> None:
        """Attach one socket set per vehicle, in vehicle order."""
        if len(socket_sets) != len(self.bodies):
            raise ForgeError(
                f"fleet has {len(self.bodies)} vehicles, got {len(socket_sets)} socket sets"
            )
        for index, sockets in enumerate(socket_sets):
            self._driver.attach_channel(index, sockets)
            body = self.bodies[index]
            if body.store_active:
                body.attach_store_emitter(_image_sender(sockets["sensor"]))

    def _hold_error_m(self, body: ForgeBody) -> float | None:
        """Station-keeping error of ``body`` in its target's Hill frame, or None if unmeasurable.

        None (no station-keeping algorithm, or target not in the fleet) refuses a handover.
        """
        fsw_cfg = body.bundle.config.fsw
        if fsw_cfg is None or not isinstance(fsw_cfg.translation, HillFrameRelativeTranslation):
            return None
        named = fsw_cfg.translation.target
        other = next((b for b in self.bodies if b.name == named), None)
        if other is None:
            return None
        return _hill_error_m(other.truth(), body.truth(), fsw_cfg.translation.hold_H)

    def _mode_sink_for(self, body: ForgeBody) -> Callable[[ControlModeCommand], str]:
        """Return the control-mode command handler for one vehicle, measuring its error on call."""

        def outlet(cmd: ControlModeCommand) -> str:
            return body.apply_mode_command(
                cmd,
                offset_m=self._hold_error_m(body)
                if MODE_GROUPS.get(int(cmd.mode)) == "nozzles"
                else None,
            )

        return outlet

    def request_authority(self, vehicle: str, group: str, wanted: str) -> str:
        """Hand one of a vehicle's effectors to its onboard algorithm or the ground, by name."""
        body = next((b for b in self.bodies if b.name == vehicle), None)
        if body is None:
            raise ForgeError(f"fleet has no vehicle {vehicle!r}")
        offset_m = self._hold_error_m(body) if group == "nozzles" else None
        return body.request_authority(group, wanted, offset_m=offset_m)

    def rate_history(self, vehicle: str) -> list[tuple[float, float]]:
        """One vehicle's (sim_time_s, |omega|) per tick, used for its digest."""
        for ch in self._driver.channels:
            if ch.name == vehicle:
                return ch.rate_history
        raise KeyError(f"no vehicle {vehicle!r} in this fleet")

    def rate_norms(self) -> dict[str, float]:
        """True |omega| per vehicle right now."""
        return {body.name: body.rate_norm() for body in self.bodies}

    def wheel_speeds(self, vehicle: str) -> np.ndarray | None:
        """One vehicle's wheel speeds, or None if it has no wheels."""
        for body in self.bodies:
            if body.name == vehicle:
                return body.wheel_speeds
        raise KeyError(f"no vehicle {vehicle!r} in this fleet")
