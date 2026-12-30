"""``ForgeBody``: one bskforge-built vehicle, commands in, sensor frames and truth out."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import numpy as np
from Basilisk.architecture import messaging

from sim.contract import Actuators
from sim.detumble_scenario import GYRO_BIAS_RADS, GYRO_NOISE_SIGMA_RADS
from sim.eds_link import DipoleCommand, encode_equipment_manifest
from sim.forge_scenario.camera import CameraMixin
from sim.forge_scenario.commands import CommandMixin
from sim.forge_scenario.common import ForgeError, restore_effector_order
from sim.forge_scenario.effectors import AUTHORITY_ONBOARD, EffectorMixin
from sim.forge_scenario.equipment import EQUIPMENT_HASH, EQUIPMENT_ROWS
from sim.forge_scenario.faults import FaultMixin
from sim.forge_scenario.frames import FrameMixin
from sim.forge_scenario.guidance import GuidanceMixin
from sim.forge_scenario.payload import PayloadMixin
from sim.forge_scenario.pdu import PduMixin
from sim.forge_scenario.telemetry import TelemetryMixin
from sim.forge_scenario.torquers import TorquerMixin
from sim.lockstep import Truth
from sim.module_commands import CommandSet
from sim.module_telemetry import PART as TELEMETRY_PART
from sim.module_telemetry import TelemetrySet
from sim.parts import declared_id_masks, declared_mask, declared_types_mask, mount_rule_violations
from sim.payload import Payload
from sim.pdu import Pdu


class ForgeBody(
    CameraMixin,
    FaultMixin,
    EffectorMixin,
    TorquerMixin,
    GuidanceMixin,
    FrameMixin,
    PduMixin,
    PayloadMixin,
    TelemetryMixin,
    CommandMixin,
):
    """One bskforge-built vehicle: commands in, sensor frames and truth out.

    A fleet builds one per ``[[spacecraft]]`` block in a shared Basilisk simulation.
    """

    def __init__(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
        *,
        seed: int = 20261120,
        gyro_noise_sigma_rads: float = GYRO_NOISE_SIGMA_RADS,
        gyro_bias_rads: np.ndarray = GYRO_BIAS_RADS,
        control_period_s: float | None = None,
        pdu: Pdu | None = None,
        payload: Payload | None = None,
        telemetry: list[TelemetrySet] | None = None,
        commands: list[CommandSet] | None = None,
        devices: list[str] | None = None,
    ) -> None:
        """Fix effector order and subscribe to the vehicle's messages.

        The simulation must be built but not yet initialized. ``pdu``, ``payload``,
        ``telemetry`` and ``commands`` are the vehicle's ``[pdu.<vehicle>]``,
        ``[payload.<vehicle>]``, ``[[telemetry.<vehicle>]]`` and ``[[commands.<vehicle>]]``
        sections, if declared; ``devices`` its mission pack's devices, in mapping order.
        """
        bundle = ctx.bundles[sc_cfg.name]
        self.name = sc_cfg.name
        self.bundle = bundle
        # Installed hardware is read from the TOML, not from the stream providers,
        # so the equipment handshake can catch the two disagreeing.
        cams = [c for c in ctx.config.camera if c.parent == sc_cfg.name]
        tanks = any(getattr(e, "fuel_tank", None) is not None for e in sc_cfg.effectors)
        self.installed_types = (
            frozenset(str(sensor.type) for sensor in sc_cfg.sensors)
            | ({"camera"} if cams else frozenset())
            | ({"fuel_tank"} if tanks else frozenset())
            | ({"power"} if sc_cfg.power is not None else frozenset())
            # Thermal counts as installed only when it declares at least one gauge.
            | ({"thermal"} if sc_cfg.thermal is not None and sc_cfg.thermal.gauges else frozenset())
            | ({"hinge"} if sc_cfg.hinge else frozenset())
            | ({"reactionWheels"} if sc_cfg.reaction_wheels() is not None else frozenset())
        )
        # Instance ids per hardware type, so the handshake can name a stalled instance.
        self._instance_ids: dict[str, set[int]] = (
            {"camera": {int(c.camera_id) for c in cams}} if cams else {}
        )
        self._sim = ctx.sim

        restore_effector_order(ctx.sim, bundle.ext_ft)
        self._torque_msg = messaging.CmdTorqueBodyMsg()
        # This body is the only writer of cmdTorqueInMsg (standalone: internal rule; lockstep: fcs).
        bundle.ext_ft.cmdTorqueInMsg.subscribeTo(self._torque_msg)
        self._state_sub = bundle.sc.scStateOutMsg.addSubscriber()

        # Lockstep control period; defaults to the TOML's fsw rate.
        self.control_period_s = (
            control_period_s
            if control_period_s is not None
            else float(ctx.config.simulation.dt.fsw)
        )
        self._wire_effectors(ctx, sc_cfg)
        self._wire_torquers(ctx, sc_cfg)
        self._wire_guidance(ctx, sc_cfg)
        self._wire_telemetry(ctx, sc_cfg)

        # A declared IMU is the rate source (Basilisk's noise model and seed); without one,
        # the Python gyro error model applies.
        self._imu_sub = None
        self._imu_name: str | None = None
        imu = next((s for s in sc_cfg.sensors if s.type == "imuSensor"), None)
        if imu is not None:
            out_msg, _ = bundle.sensor_msgs[imu.name]
            self._imu_sub = out_msg.addSubscriber()
            self._imu_name = imu.name

        # Enforce the registry's per-vehicle mount limits; gauges and hinges are counted
        # here because they are not sensor or effector blocks.
        gauge_count = len(sc_cfg.thermal.gauges) if sc_cfg.thermal is not None else 0
        violations = mount_rule_violations(
            [s.type for s in sc_cfg.sensors]
            + [e.type for e in sc_cfg.effectors]
            + ["thermal"] * gauge_count
            + ["hinge"] * len(sc_cfg.hinge)
        )
        if violations:
            raise ForgeError(f"{self.name}: {violations[0]}")

        self._wire_sensor_reads(sc_cfg)
        self._wire_faults(ctx, sc_cfg, pdu, payload, devices or [])
        self._bias = np.asarray(gyro_bias_rads, dtype=float)
        self._noise_sigma = gyro_noise_sigma_rads
        self._rng = np.random.default_rng(seed)
        self._wire_cameras(ctx, cams)
        self._wire_pdu(ctx, sc_cfg, pdu)
        self._wire_payload(ctx, payload, pdu)
        self._wire_module_telemetry(ctx, sc_cfg, telemetry or [])
        self._wire_module_commands(ctx, sc_cfg, commands or [])
        if self._telemetry:
            self._instance_ids[TELEMETRY_PART] = self.telemetry_set_ids

    def write_torque(self, torque: np.ndarray) -> None:
        """Write this tick's switches, torque and rod commands; zero is written too.

        With wheels the body torque is spread over the spin axes (``wheel_allocation``): a
        positive motor torque applies ``-gsHat*u`` to the body.
        """
        self.pdu_boundary()
        self.payload_boundary()
        self.module_command_boundary()
        values = torque.astype(float).tolist()
        if self._authority.get("wheels") == AUTHORITY_ONBOARD:
            # An onboard algorithm owns the wheels; count the ignored command.
            self._torque_stats["refused_sim_controller"] += 1
        else:
            if self._motor_msg is not None and self._wheel_pending is not None:
                motor = self._wheel_pending.tolist()
                self._motor_msg.write(messaging.ArrayMotorTorqueMsgPayload(motorTorque=motor))
            elif self._motor_msg is not None:
                motor = (self._wheel_alloc @ torque.astype(float)).tolist()
                self._motor_msg.write(messaging.ArrayMotorTorqueMsgPayload(motorTorque=motor))
            else:
                self._torque_msg.write(messaging.CmdTorqueBodyMsgPayload(torqueRequestBody=values))
            self._torque_stats["honoured"] += 1
        self._wheel_pending = None
        self.write_dipoles()
        if self._cameras:
            self._feed_camera_attitude()

    def actuator_counts(self) -> dict[str, int]:
        """How many wheels, thrusters and rods an ACTUATORS frame must carry for this body."""
        return {
            "wheels": self._num_wheels if self._motor_msg is not None else 0,
            "thrusters": 0 if self._thruster_umax is None else len(self._thruster_umax),
            "rods": len(self._rod_max) if self.has_torquers else 0,
        }

    def apply_actuators(self, cmd: Actuators) -> None:
        """Take one ACTUATORS frame: wheels and rods for the coming tick, thrusters now."""
        self._actuator_stats["frames"] += 1
        groups = {
            "wheels": cmd.wheel_torques_nm,
            "thrusters": cmd.thruster_on_times_s,
            "rods": cmd.rod_dipoles_am2,
        }
        have = self.actuator_counts()
        for group, values in groups.items():
            if values is not None and len(values) != have[group] and group not in self._miscounted:
                self._miscounted.add(group)
                print(
                    f"{self.name}: ACTUATORS carries {len(values)} {group}; this spacecraft has"
                    f" {have[group]} - the flight image's mapping does not match the scenario"
                )
        if cmd.wheel_torques_nm is not None:
            self.take_wheel_torques(cmd.wheel_torques_nm)
        if cmd.thruster_on_times_s is not None:
            self.fire_on_times(cmd.thruster_on_times_s)
        if cmd.rod_dipoles_am2 is not None:
            if len(cmd.rod_dipoles_am2) != have["rods"]:
                self._actuator_stats["refused_rods"] += 1
            else:
                self.apply_dipoles(DipoleCommand(cmd.sim_time_s, cmd.frame, cmd.rod_dipoles_am2))

    @property
    def actuator_stats(self) -> dict[str, int]:
        """ACTUATORS frames taken and the commands refused, by group."""
        return dict(self._actuator_stats)

    def truth(self) -> Truth:
        """Return the simulation's truth state, which never reaches the sensor feed."""
        if self._plumes is not None:
            self._draw_onboard_pulses()
            # One plume write per tick: the recorder keeps one write per timestamp.
            self._plumes.pump(self.sim_time_s)
        payload = self._state_sub()
        stats = self._burn_stats
        fuel = self._fuel_stats
        if self._fuel_out is not None:
            remaining = self._fuel_remaining()
            fuel_remaining: float = remaining
            fuel_spent: float = max(self._fuel_load0_kg - remaining, 0.0)
        else:
            # No tank: masses are NaN; the starved/throttled counts are zero.
            fuel_remaining = float("nan")
            fuel_spent = float("nan")
        return Truth(
            sim_time_s=self.sim_time_s,
            r_bn_n=tuple(np.asarray(payload.r_BN_N, dtype=float).reshape(-1).tolist()),
            v_bn_n=tuple(np.asarray(payload.v_BN_N, dtype=float).reshape(-1).tolist()),
            sigma_bn=tuple(np.asarray(payload.sigma_BN, dtype=float).reshape(-1).tolist()),
            omega_bn_b=tuple(np.asarray(payload.omega_BN_B, dtype=float).reshape(-1).tolist()),
            burn_impulse_applied_ns=stats["impulse_applied_ns"],
            burn_ticks_applied=float(stats["applied"]),
            burn_ticks_saturated=float(stats["saturated"]),
            burn_id=float(stats["last_burn_id"]),
            fuel_remaining_kg=fuel_remaining,
            fuel_spent_kg=fuel_spent,
            fuel_ticks_starved=float(fuel["starved"]),
            fuel_ticks_throttled=float(fuel["throttled"]),
        )

    def rate_reading(self) -> np.ndarray | None:
        """Return the gyro's body rate [rad/s] before faults, or None without an IMU."""
        if self._imu_sub is None:
            return None
        return np.asarray(self._imu_sub().AngVelPlatform, dtype=float).reshape(3)

    def state(self) -> tuple[list[float], list[float], list[float]]:
        """Return the inertial position, velocity and MRP attitude, with no side effects."""
        payload = self._state_sub()
        return (
            np.asarray(payload.r_BN_N, dtype=float).reshape(-1).tolist(),
            np.asarray(payload.v_BN_N, dtype=float).reshape(-1).tolist(),
            np.asarray(payload.sigma_BN, dtype=float).reshape(-1).tolist(),
        )

    def gyro(self) -> np.ndarray:
        """Return the measured body rate.

        From the declared IMU if any; otherwise truth + fixed bias + white noise, with the
        same seed and draw order as ``DetumbleScenario``.
        """
        if self._imu_sub is not None:
            raw = np.asarray(self._imu_sub().AngVelPlatform, dtype=float).reshape(-1)
            rate = self.sensed(self._imu_name, raw)
            return raw if rate is None else rate
        truth = np.asarray(self.truth().omega_bn_b, dtype=float)
        return truth + self._bias + self._rng.normal(0.0, self._noise_sigma, 3)

    @property
    def place_N(self) -> np.ndarray:
        """The true inertial position [m]."""
        return np.asarray(self._state_sub().r_BN_N, dtype=float).reshape(3)

    def rate_norm(self) -> float:
        """Current *true* rate norm [rad/s] from the dynamics, not the gyro."""
        return float(np.linalg.norm(np.asarray(self.truth().omega_bn_b, dtype=float)))

    def declared_equipment(self, override: dict[str, bool] | None = None) -> int:
        """Return this vehicle's installed-equipment bitmask.

        A row is set when the scenario declares any bskforge type it covers; transponder,
        authority, guidance, torquers, pdu, payload and module telemetry, which have no
        bskforge type, are set when the vehicle has them.
        ``override`` forces rows on or off for acceptance tests.
        """
        claims = [
            name
            for name, present in (
                ("transponder", self.has_sim_transponder),
                ("authority", self.has_authority_table),
                ("guidance", self.has_sim_guidance),
                ("torquers", self.has_torquers),
                ("pdu", self.has_pdu),
                ("payload", self.has_payload),
                (TELEMETRY_PART, self.has_module_telemetry),
            )
            if present
        ]
        return declared_mask(self.installed_types, override, EQUIPMENT_ROWS, claims=claims)

    def equipment_manifest_bytes(
        self,
        sim_time_s: float,
        frame: int,
        override: dict[str, bool] | None = None,
        digest: str | None = None,
        declare_ids: Mapping[str, Iterable[int]] | None = None,
    ) -> bytes:
        """Pack ``BSK_LINK/EquipmentManifest``: equipment bits, instance ids, and registry digest.

        ``override`` and ``declare_ids`` change only the bits and ids; the digest changes
        only when ``digest`` is given.
        """
        return bytes(
            encode_equipment_manifest(
                sim_time_s,
                frame,
                self.declared_equipment(override),
                digest or EQUIPMENT_HASH,
                declared_id_masks(self._instance_ids, declare_ids, EQUIPMENT_ROWS),
                declared_types=declared_types_mask(self.installed_types, EQUIPMENT_ROWS),
            )
        )
