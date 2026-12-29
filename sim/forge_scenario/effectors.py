"""Effector commands: torque and burn sinks, fuel, and the onboard/ground authority handover."""

from __future__ import annotations

from typing import Any

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.utilities import macros
from bskforge.schema.fsw import DockTranslation, HillFrameRelativeTranslation

from sim.eds_link import BurnCommand, ControlModeCommand, encode_container
from sim.forge_scenario.common import G0, ForgeError, VehicleBase, restore_effector_order
from sim.thruster_alloc import allocate_on_times
from sim.viz_instruments import PlumeTracker, register_plumes

#: Who commands an effector: the Basilisk FSW section (onboard) or the cFS command (ground).
AUTHORITY_ONBOARD = "onboard"
AUTHORITY_GROUND = "ground"

#: Handover-capable effectors: (arming FSW section, commanding module, output message).
#: Any other wiring reports ``unsupported``.
AUTHORITY_EFFECTORS = {
    "wheels": ("control", "allocation", "rwMotorTorqueOutMsg"),
    "nozzles": ("translation", "thruster_firing", "onTimeOutMsg"),
    "torquers": ("momentum_management", "dipole_mapping", "dipoleRequestMtbOutMsg"),
}

#: Handover frame control-mode number (fcs.xml enumeration) to the effector it owns.
MODE_GROUPS = {1: "wheels", 2: "nozzles", 3: "torquers"}

#: Handover frame FCS_CMD number: ENABLE returns the effector onboard, DISABLE to ground.
MODE_OWNERS = {1: AUTHORITY_ONBOARD, 2: AUTHORITY_GROUND}

#: Authority frame owner numbers; 0 means the vehicle has no such effector.
AUTHORITY_OWNER_NUMBERS = {AUTHORITY_ONBOARD: 1, AUTHORITY_GROUND: 2}


def wheel_allocation(spin_axes: list[Any]) -> np.ndarray:
    """Map a body torque to wheel motor torques: ``u = -Gs^T (Gs Gs^T)^-1 T``.

    ``Gs`` holds the unit spin axes as columns; a set spanning fewer than three axes
    uses the pseudo-inverse.
    """
    gs = np.array([np.asarray(a, dtype=float) / np.linalg.norm(a) for a in spin_axes]).T
    gram = gs @ gs.T
    if np.linalg.matrix_rank(gram) < 3:
        return -np.linalg.pinv(gs)
    return -(gs.T @ np.linalg.inv(gram))


class EffectorMixin(VehicleBase):
    """The ``ForgeBody`` part that owns its wheels, thrusters, tank and effector authority."""

    _attitude_controller: str | None
    _hold_controller: str | None
    _torque_stats: dict[str, int]
    _authority: dict[str, str]
    _hold_band_m: float | None
    _authority_table: dict[str, dict[str, int]]
    _mode_stats: dict[str, int]
    _offset_at_grant: float | None
    _motor_msg: Any
    _wheel_sub: Any
    _num_wheels: int
    _wheel_alloc: "np.ndarray | None"
    _wheel_h_axes: "np.ndarray | None"
    _burn_msg: Any
    _thruster_dirs: np.ndarray | None
    _thruster_umax: np.ndarray | None
    _plumes: PlumeTracker | None
    _fuel_out: Any
    _fuel_per_ns_per_n: np.ndarray | None
    _fuel_load0_kg: float
    _dry_at_ns: int | None
    _thruster_min_on_s: np.ndarray
    _fuel_stats: dict[str, int]
    _burn_stats: dict[str, Any]
    _controller_source: dict[str, Any]
    _onboard_pulses: Any
    _burn_written_ns: int
    _wheel_pending: "np.ndarray | None"
    _actuator_stats: dict[str, int]
    _miscounted: set[str]
    _dipole_msg: Any
    _dipole_pending: Any
    _torquer_law: str | None

    def _wire_effectors(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
    ) -> None:
        """Wire the wheels, thrusters and tank, and record which effectors are flown onboard."""
        bundle = self.bundle
        # The Basilisk FSW algorithms the scenario declared, if any.
        fsw = sc_cfg.fsw
        self._attitude_controller = fsw.control.type if fsw is not None and fsw.control else None
        # A dock approach under ideal authority leaves the nozzles to the ground.
        translation = fsw.translation if fsw is not None else None
        hold = translation if isinstance(translation, HillFrameRelativeTranslation) else None
        flown = hold
        if isinstance(translation, DockTranslation) and translation.authority == "pulses":
            flown = translation
        self._hold_controller = flown.type if flown is not None else None
        self._torque_stats = {"refused_sim_controller": 0, "honoured": 0}
        # Per-wheel motor torques from an ACTUATORS frame, written at the next torque boundary.
        self._wheel_pending = None
        self._miscounted = set()
        self._actuator_stats = {
            "frames": 0,
            "refused_wheels": 0,
            "refused_thrusters": 0,
            "refused_rods": 0,
        }
        # Owner of each installed effector; a declared FSW algorithm starts in charge, and a
        # mode command moves ownership at a tick boundary.
        self._authority = {
            group: AUTHORITY_ONBOARD if controller is not None else AUTHORITY_GROUND
            for group, controller, mounted in (
                ("wheels", self._attitude_controller, bundle.rw is not None),
                ("nozzles", self._hold_controller, bundle.thruster is not None),
            )
            if mounted
        }
        # None: the algorithm takes the nozzles back from any distance.
        self._hold_band_m = float(hold.outer_m) if hold is not None else None
        # Per-effector command counts for the authority frame; asks = honoured + refused.
        self._authority_table: dict[str, dict[str, int]] = {
            group: {"asks": 0, "honoured": 0, "refused": 0} for group in self._authority
        }
        self._mode_stats: dict[str, int] = {
            "handovers": 0,
            "refused_no_hardware": 0,
            "refused_no_controller": 0,
            "refused_unsupported": 0,
            "refused_out_of_band": 0,
            "refused_same": 0,
            "refused_unknown_mode": 0,
        }
        # Hill-frame error accepted by the last station-keeping handover.
        self._offset_at_grant: float | None = None
        if self._attitude_controller is not None:
            print(
                f"{self.name}: wheels flown by [spacecraft.fsw.control] "
                f"{self._attitude_controller}; the bus torque answers the barrier and "
                "moves nothing"
            )
        if self._hold_controller is not None:
            print(
                f"{self.name}: nozzles flown by [spacecraft.fsw.translation] "
                f"{self._hold_controller}; ground burns are refused"
            )

        # With reaction wheels, torque goes through the wheel motors; otherwise as external
        # body torque. The motor torques enter at bskforge's torque_in, ahead of any voltage
        # drive. A declared attitude algorithm keeps that input, so the cFS message is built
        # but not subscribed.
        self._motor_msg = None
        self._wheel_sub = None
        self._num_wheels = 0
        self._wheel_alloc: np.ndarray | None = None
        # Columns Js * gsHat per wheel: wheel momentum in the body frame is this times speed.
        self._wheel_h_axes = None
        if bundle.rw is not None:
            restore_effector_order(ctx.sim, bundle.rw.effector)
            self._motor_msg = messaging.ArrayMotorTorqueMsg()
            # A voltage drive reads its input before the first tick writes it.
            self._motor_msg.write(messaging.ArrayMotorTorqueMsgPayload())
            if self._attitude_controller is None:
                bundle.rw.torque_in.subscribeTo(self._motor_msg)
            self._wheel_sub = bundle.rw.effector.rwSpeedOutMsg.addSubscriber()
            rw_cfg = sc_cfg.reaction_wheels()
            self._num_wheels = len(rw_cfg.wheels) if rw_cfg is not None else 0
            if rw_cfg is not None:
                self._wheel_alloc = wheel_allocation([w.direction_B for w in rw_cfg.wheels])
                axes = [np.asarray(w.direction_B, dtype=float) for w in rw_cfg.wheels]
                self._wheel_h_axes = (
                    rw_cfg.inertia * np.array([a / np.linalg.norm(a) for a in axes]).T
                )

        # Thrusters take THRArrayOnTimeCmdMsgPayload (on-time per thruster per period); this
        # body writes it from burn commands, using the factory's device geometry.
        self._burn_msg = None
        self._thruster_dirs: np.ndarray | None = None
        self._thruster_umax: np.ndarray | None = None
        # Plume recorder state (sim/viz_instruments.py); None until registration succeeds.
        self._plumes: PlumeTracker | None = None
        # Tank state, read each tick to refuse a burn when dry and scale it down when low.
        self._fuel_out = None
        self._fuel_per_ns_per_n: np.ndarray | None = None  # kg per N of thrust-sec, per device
        self._fuel_load0_kg = 0.0
        self._dry_at_ns = None
        self._thruster_min_on_s = np.zeros(0)
        self._fuel_stats = {"starved": 0, "throttled": 0}
        # Burns actually applied to the simulation; the FSW's commanded totals are in fcs HK.
        self._burn_stats = {
            "applied": 0,
            "saturated": 0,
            "refused_undeclared": 0,
            "refused_hold_controller": 0,
            "refused_bad": 0,
            "impulse_applied_ns": 0.0,
            "last_burn_id": 0,
        }
        thruster = bundle.thruster
        if thruster is not None:
            restore_effector_order(ctx.sim, thruster.effector)
            self._burn_msg = messaging.THRArrayOnTimeCmdMsg()
            # A declared station-keeping algorithm keeps cmdsInMsg.
            if self._hold_controller is None:
                thruster.effector.cmdsInMsg.subscribeTo(self._burn_msg)
            devices = list(thruster.factory.thrusterList.values())
            self._thruster_dirs = np.array(
                [np.asarray(device.thrDir_B, dtype=float).ravel() for device in devices]
            )
            self._thruster_umax = np.array([float(device.MaxThrust) for device in devices])
            self._thruster_min_on_s = np.array([float(device.MinOnTime) for device in devices])
            self._fuel_per_ns_per_n = np.array(
                [1.0 / (float(device.steadyIsp) * G0) for device in devices]
            )
            if thruster.tank is not None:
                self._fuel_out = thruster.tank.fuelTankOutMsg
                self._fuel_load0_kg = float(thruster.tank_model.maxFuelMass)
            # The effector's per-nozzle messages hold one instant's thrust, so orrery
            # records plume duty itself from the allocation.
            self._plumes = register_plumes(
                ctx,
                self.name,
                thruster.effector,
                self._thruster_dirs.tolist(),
                self._thruster_umax.tolist(),
            )
            if self._plumes is not None:
                print(f"viz: {self.name} nozzle cluster registered with the recorder")

        # The onboard algorithm's output message per effector, read back from bskforge's
        # wiring; a missing entry makes a handover report "unsupported".
        self._controller_source: dict[str, Any] = {}
        # rwNullSpace desaturation sits between the allocation and the wheels.
        null_space = ctx.modules_by_tag.get(f"{self.name}_rwNullSpace")
        for group, (_, role, output) in AUTHORITY_EFFECTORS.items():
            if self._authority.get(group) != AUTHORITY_ONBOARD:
                continue
            module = bundle.fsw.get(role)
            source = getattr(module, output, None) if module is not None else None
            if group == "wheels" and null_space is not None:
                source = null_space.rwMotorTorqueOutMsg
            inlet = self._effector_inlet(group)
            if source is not None and inlet is not None and inlet.isSubscribedTo(source):
                self._controller_source[group] = source
        self._onboard_pulses = None
        if "nozzles" in self._controller_source:
            self._onboard_pulses = messaging.THRArrayOnTimeCmdMsgReader()
            self._onboard_pulses.subscribeTo(self._controller_source["nozzles"])

    def _draw_onboard_pulses(self) -> None:
        """Draw what the onboard algorithm's last pulses fire over the coming tick."""
        pulses = self._onboard_pulses
        if (
            self._plumes is None
            or self._thruster_umax is None
            or pulses is None
            or self._authority.get("nozzles") != AUTHORITY_ONBOARD
            or not pulses.isWritten()
        ):
            return
        since_s = self.sim_time_s - pulses.timeWritten() * macros.NANO2SEC
        ordered = pulses().OnTimeRequest[: len(self._thruster_umax)]
        left = np.clip(np.asarray(ordered, dtype=float) - since_s, 0.0, self.control_period_s)
        self._plumes.order(left.tolist(), self.control_period_s)

    def _fuel_remaining(self) -> float:
        """Return fuel mass remaining, or the declared load before the tank's first write.

        An unwritten message reads all zero; a written one always has maxFuelMass > 0. Basilisk
        stops the flow as the tank reaches zero within a step and keeps part of that step's fuel,
        so a tank whose last fuel a pulse bought reads empty once the pulse ends.
        """
        if self._dry_at_ns is not None and self._sim.TotalSim.CurrentNanos >= self._dry_at_ns:
            return 0.0
        msg = self._fuel_out.read()
        if float(msg.maxFuelMass) <= 0.0:
            return self._fuel_load0_kg
        return float(msg.fuelMass)

    def _spend(self, fired_s: np.ndarray) -> None:
        """Note when the tank runs dry if these on-times burn all it holds."""
        if self._fuel_out is None or self._fuel_per_ns_per_n is None:
            return
        burning = np.where(fired_s >= self._thruster_min_on_s, fired_s, 0.0)
        cost = float(np.dot(self._thruster_umax * burning, self._fuel_per_ns_per_n))
        if cost >= self._fuel_remaining() * (1.0 - 1e-9):
            self._dry_at_ns = int(self._sim.TotalSim.CurrentNanos) + macros.sec2nano(
                self.control_period_s
            )

    def fuel_remaining_kg(self) -> float | None:
        """Return the fuel left in the tank, or None without one."""
        return self._fuel_remaining() if self._fuel_out is not None else None

    @property
    def has_sim_fuel(self) -> bool:
        """Whether the TOML declared a fuel tank, which feeds FUELSTATE."""
        return self._fuel_out is not None

    def fuel_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``FuelState``; every field matches what ``truth()`` reports."""
        assert self._fuel_out is not None, "fuel_state_bytes without a installed tank"
        remaining = self._fuel_remaining()
        return encode_container(
            "BSK_LINK/FuelState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "FuelRemainingKg": remaining,
                "FuelSpentKg": max(self._fuel_load0_kg - remaining, 0.0),
                "TicksStarved": float(self._fuel_stats["starved"]),
                "TicksThrottled": float(self._fuel_stats["throttled"]),
            },
        )

    def burn_order(
        self,
        dv_N: np.ndarray,
        max_force_n: float,
        mass_kg: float | None = None,
        thrust_scale: float = 1.0,
    ) -> tuple[float, float, list[float]]:
        """Return the force, duration and body axis of a burn for ``dv_N`` at the attitude now.

        The force is the most the thrusters give exactly along the axis, capped at
        ``max_force_n``; the duration delivers ``|dv_N|`` to the mass the ground believes
        (the true one without ``mass_kg``) if the force is ``thrust_scale`` of what it is.
        """
        from Basilisk.utilities import RigidBodyKinematics as rbk

        from sim.maneuvers import along, pushable

        if self._thruster_dirs is None or self._thruster_umax is None:
            raise ForgeError(f"{self.name} has no thrusters to burn with")
        size = float(np.linalg.norm(dv_N))
        if not np.isfinite(size) or size <= 0.0:
            raise ForgeError("a burn needs a non-zero Δv")
        state = self._state_sub()
        C_BN = np.asarray(rbk.MRP2C(np.asarray(state.sigma_BN, dtype=float).reshape(3)))
        push_B = pushable(self._thruster_dirs, C_BN @ np.asarray(dv_N, dtype=float))
        size = float(np.linalg.norm(push_B))
        axis_B = push_B / size
        reach, _ = along(self._thruster_dirs, self._thruster_umax, axis_B, self.control_period_s)
        force = min(reach, float(max_force_n))
        if force <= 0.0:
            axis = ", ".join(f"{c:.2f}" for c in axis_B)
            raise ForgeError(
                f"{self.name}'s thrusters cannot push along body [{axis}] at its attitude now"
            )
        mass = float(self.bundle.sc.scMassOutMsg.read().massSC) if mass_kg is None else mass_kg
        return force, size * mass / (force * thrust_scale), axis_B.tolist()

    @property
    def burning(self) -> bool:
        """Whether a commanded burn thrust in the tick just flown."""
        since = int(self._sim.TotalSim.CurrentNanos) - self._burn_written_ns
        return self._burn_written_ns >= 0 and since <= macros.sec2nano(self.control_period_s)

    def apply_burn(self, cmd: BurnCommand) -> None:
        """Apply one tick of a burn command; with no fresh command the next tick does not thrust.

        Thrust lasts ``cmd.thrust_s`` from the tick's start, at most the whole tick.
        Unreachable forces saturate rather than refuse; ``_burn_stats`` counts the force
        actually applied, not the force commanded.
        """
        if self._authority.get("nozzles") == AUTHORITY_ONBOARD:
            # An onboard station-keeping algorithm owns the thrusters.
            self._burn_stats["refused_hold_controller"] += 1
            return
        if self._burn_msg is None or self._thruster_dirs is None or self._thruster_umax is None:
            self._burn_stats["refused_undeclared"] += 1
            return
        force = float(cmd.force_n)
        thrust_s = min(float(cmd.thrust_s), self.control_period_s)
        axis = np.asarray(cmd.axis_b, dtype=float)
        norm = float(np.linalg.norm(axis))
        finite = np.all(np.isfinite([force, norm, cmd.thrust_s]))
        if not finite or force <= 0.0 or norm < 1e-9 or thrust_s <= 0.0:
            self._burn_stats["refused_bad"] += 1
            return
        alloc = allocate_on_times(
            self._thruster_dirs,
            self._thruster_umax,
            force / norm * axis,
            thrust_s,
        )
        if self._fuel_out is not None and self._fuel_per_ns_per_n is not None:
            # Fuel needed: each thruster fires at MaxThrust for its on-time, umax*on/(Isp*g0).
            remaining = self._fuel_remaining()
            demand = float(np.dot(self._thruster_umax * alloc.on_times_s, self._fuel_per_ns_per_n))
            if remaining <= 0.0 or demand > remaining:
                if remaining <= 0.0:
                    self._fuel_stats["starved"] += 1
                    return
                # Scale the force to the fuel remaining; cost is linear in on-time.
                ratio = remaining / demand
                alloc = allocate_on_times(
                    self._thruster_dirs,
                    self._thruster_umax,
                    force / norm * axis * ratio,
                    thrust_s,
                )
                demand = float(
                    np.dot(self._thruster_umax * alloc.on_times_s, self._fuel_per_ns_per_n)
                )
                if demand > remaining:  # allocation clipping can still overshoot
                    alloc = alloc.scaled(remaining / demand)
                self._fuel_stats["throttled"] += 1
        payload = messaging.THRArrayOnTimeCmdMsgPayload()
        fired = self.thruster_overrides(alloc.on_times_s)
        self._spend(fired)
        payload.OnTimeRequest = fired.tolist()
        # The write time starts the firing window [t, t + on-time].
        self._burn_msg.write(payload, macros.sec2nano(self.sim_time_s))
        self._burn_written_ns = int(self._sim.TotalSim.CurrentNanos)
        stats = self._burn_stats
        stats["applied"] += 1
        stats["impulse_applied_ns"] += float(np.linalg.norm(alloc.achieved_force_B)) * thrust_s
        if alloc.saturated:
            stats["saturated"] += 1
        stats["last_burn_id"] = int(cmd.burn_id)
        if self._plumes is not None:
            # Record this tick's thruster duty for the visualization (one write per tick).
            self._plumes.order(alloc.on_times_s.tolist(), self.control_period_s)

    def take_wheel_torques(self, torques: tuple[float, ...]) -> bool:
        """Hold one motor torque per wheel [N m] for the coming tick; False when refused."""
        if self._authority.get("wheels") == AUTHORITY_ONBOARD:
            self._torque_stats["refused_sim_controller"] += 1
            return False
        values = np.asarray(torques, dtype=float)
        if self._motor_msg is None or len(values) != self._num_wheels:
            self._actuator_stats["refused_wheels"] += 1
            return False
        if not np.all(np.isfinite(values)):
            self._actuator_stats["refused_wheels"] += 1
            return False
        self._wheel_pending = values
        return True

    def fire_on_times(self, on_times: tuple[float, ...]) -> bool:
        """Fire each thruster for its on-time [s], clipped to the tick; False when refused.

        A tank that cannot supply the whole demand scales every on-time down alike.
        """
        if self._authority.get("nozzles") == AUTHORITY_ONBOARD:
            self._burn_stats["refused_hold_controller"] += 1
            return False
        if self._burn_msg is None or self._thruster_dirs is None or self._thruster_umax is None:
            self._actuator_stats["refused_thrusters"] += 1
            return False
        on = np.asarray(on_times, dtype=float)
        if len(on) != len(self._thruster_umax) or not np.all(np.isfinite(on)):
            self._actuator_stats["refused_thrusters"] += 1
            return False
        on = np.clip(on, 0.0, self.control_period_s)
        if not np.any(on > 0.0):
            return True
        if self._fuel_out is not None and self._fuel_per_ns_per_n is not None:
            remaining = self._fuel_remaining()
            demand = float(np.dot(self._thruster_umax * on, self._fuel_per_ns_per_n))
            if remaining <= 0.0:
                self._fuel_stats["starved"] += 1
                return True
            if demand > remaining:
                on = on * (remaining / demand)
                self._fuel_stats["throttled"] += 1
        on = self.thruster_overrides(on)
        payload = messaging.THRArrayOnTimeCmdMsgPayload()
        self._spend(on)
        payload.OnTimeRequest = on.tolist()
        self._burn_msg.write(payload, macros.sec2nano(self.sim_time_s))
        self._burn_written_ns = int(self._sim.TotalSim.CurrentNanos)
        impulse_b = (self._thruster_dirs * (self._thruster_umax * on)[:, None]).sum(axis=0)
        stats = self._burn_stats
        stats["applied"] += 1
        stats["impulse_applied_ns"] += float(np.linalg.norm(impulse_b))
        if self._plumes is not None:
            self._plumes.order(on.tolist(), self.control_period_s)
        return True

    @property
    def has_thrusters(self) -> bool:
        """True when this vehicle's TOML declares a thruster effector."""
        return self._burn_msg is not None

    @property
    def sim_controllers(self) -> dict[str, str]:
        """Map each effector to the declared Basilisk FSW algorithm that commands it."""
        controllers: dict[str, str] = {}
        if self._attitude_controller is not None:
            controllers["wheels"] = self._attitude_controller
        if self._hold_controller is not None:
            controllers["nozzles"] = self._hold_controller
        if self._torquer_law is not None:
            controllers["torquers"] = self._torquer_law
        return controllers

    def _effector_inlet(self, group: str) -> Any:  # noqa: ANN401 - Basilisk message reader
        """Return the effector's command input message, which a handover re-points."""
        if group == "wheels":
            return self.bundle.rw.torque_in if self.bundle.rw is not None else None
        if group == "torquers":
            return self.bundle.mtb.effector.mtbCmdInMsg if self.bundle.mtb is not None else None
        thruster = self.bundle.thruster
        return thruster.effector.cmdsInMsg if thruster is not None else None

    def _repoint(self, group: str, to_controller: bool) -> None:
        """Subscribe one effector's command input to the onboard algorithm or the cFS command.

        The onboard algorithm keeps running either way, so a hand-back starts warm. The
        torquers stay on orrery's message, which picks its source each tick.
        """
        if group == "torquers":
            return
        inlet = self._effector_inlet(group)
        assert inlet is not None  # the caller refused an unmounted effector
        inlet.subscribeTo(
            self._controller_source[group] if to_controller else self._driver_command(group)
        )

    def _driver_command(self, group: str) -> Any:  # noqa: ANN401 - Basilisk message
        """Return the message the cFS command writes for this effector."""
        if group == "torquers":
            return self._dipole_msg
        return self._motor_msg if group == "wheels" else self._burn_msg

    def _zero_driver_command(self, group: str) -> None:
        """Zero the cFS command message so a handover to ground does not replay a stale command."""
        msg = self._driver_command(group)
        assert msg is not None  # the caller refused an effector the vehicle does not mount
        if group == "wheels":
            msg.write(messaging.ArrayMotorTorqueMsgPayload(motorTorque=[0.0, 0.0, 0.0]))
            return
        if group == "torquers":
            self._dipole_pending = None
            msg.write(messaging.MTBCmdMsgPayload())
            return
        devices = self._thruster_umax
        assert devices is not None
        payload = messaging.THRArrayOnTimeCmdMsgPayload()
        payload.OnTimeRequest = [0.0] * len(devices)
        msg.write(payload, macros.sec2nano(self.sim_time_s))

    def request_authority(self, group: str, wanted: str, *, offset_m: float | None = None) -> str:
        """Hand one effector to the onboard algorithm or the ground; return the result string.

        A station-keeping handover to onboard requires ``offset_m`` within the declared
        ``outer_m`` band. Requesting the current owner returns ``same``. Every request is
        counted for the authority frame.
        """
        if group not in AUTHORITY_EFFECTORS:
            raise ForgeError(f"{self.name}: no effector group {group!r} to hand over")
        if wanted not in (AUTHORITY_ONBOARD, AUTHORITY_GROUND):
            raise ForgeError(
                f"{self.name}: authority {wanted!r} is neither "
                f"{AUTHORITY_ONBOARD!r} nor {AUTHORITY_GROUND!r}"
            )
        result = self._hand_over(group, wanted, offset_m)
        entry = self._authority_table.get(group)
        if entry is not None:
            entry["asks"] += 1
            entry["honoured" if result == "granted" else "refused"] += 1
        return result

    def _hand_over(self, group: str, wanted: str, offset_m: float | None) -> str:
        """Move one effector's command input and return the result; the caller counts it."""
        if self._driver_command(group) is None:
            self._mode_stats["refused_no_hardware"] += 1
            return "no_hardware"
        controller = {
            "wheels": self._attitude_controller,
            "nozzles": self._hold_controller,
            "torquers": self._torquer_law,
        }[group]
        if wanted == self._authority[group]:
            self._mode_stats["refused_same"] += 1
            return "same"
        if controller is None:
            self._mode_stats["refused_no_controller"] += 1
            return "no_controller"
        # Without a known onboard output message the handover cannot be wired either way.
        if group not in self._controller_source:
            self._mode_stats["refused_unsupported"] += 1
            return "unsupported"
        if (
            wanted == AUTHORITY_ONBOARD
            and group == "nozzles"
            and self._hold_band_m is not None
            and (offset_m is None or offset_m > self._hold_band_m)
        ):
            self._mode_stats["refused_out_of_band"] += 1
            return "out_of_band"
        if wanted == AUTHORITY_GROUND:
            self._zero_driver_command(group)
        self._repoint(group, to_controller=wanted == AUTHORITY_ONBOARD)
        self._authority[group] = wanted
        self._mode_stats["handovers"] += 1
        if group == "nozzles":
            self._offset_at_grant = offset_m
        return "granted"

    def apply_mode_command(self, cmd: ControlModeCommand, offset_m: float | None = None) -> str:
        """Apply a ground control-mode command; return the result string.

        Mode 1 is pointing (wheels), mode 2 station keeping (thrusters), mode 3 momentum
        (magnetorquers); owner 1 is onboard, owner 2 ground. Unknown numbers are counted, not
        raised. ``offset_m`` is the fleet-measured station-keeping error; without it a
        station-keeping handover is refused.
        """
        group = MODE_GROUPS.get(int(cmd.mode))
        wanted = MODE_OWNERS.get(int(cmd.owner))
        if group is None or wanted is None:
            self._mode_stats["refused_unknown_mode"] += 1
            return "unknown_mode"
        return self.request_authority(group, wanted, offset_m=offset_m)

    @property
    def has_control_modes(self) -> bool:
        """True when the ground can move at least one of this vehicle's effectors."""
        return bool(self._controller_source)

    @property
    def has_authority_table(self) -> bool:
        """True when this vehicle has an effector that handovers apply to, even if refused."""
        return bool(self._authority_table)

    @property
    def authority_table(self) -> dict[str, dict[str, int]]:
        """Per-effector command counts reported in the authority frame."""
        return {group: dict(entry) for group, entry in self._authority_table.items()}

    def authority_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``AuthorityState``: owner and command counts per effector.

        An effector the vehicle lacks reports owner 0 and zero counts.
        """
        assert self._authority_table, "authority_state_bytes without a mounted effector"

        def books(group: str) -> dict[str, int]:
            return self._authority_table.get(
                group, dict.fromkeys(("asks", "honoured", "refused"), 0)
            )

        wheels, nozzles, torquers = books("wheels"), books("nozzles"), books("torquers")
        stats = self._mode_stats
        return encode_container(
            "BSK_LINK/AuthorityState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "WheelsOwner": AUTHORITY_OWNER_NUMBERS.get(self._authority.get("wheels", ""), 0),
                "NozzlesOwner": AUTHORITY_OWNER_NUMBERS.get(self._authority.get("nozzles", ""), 0),
                "WheelsAsks": wheels["asks"],
                "WheelsHonoured": wheels["honoured"],
                "WheelsRefused": wheels["refused"],
                "NozzlesAsks": nozzles["asks"],
                "NozzlesHonoured": nozzles["honoured"],
                "NozzlesRefused": nozzles["refused"],
                "TorquersOwner": AUTHORITY_OWNER_NUMBERS.get(
                    self._authority.get("torquers", ""), 0
                ),
                "TorquersAsks": torquers["asks"],
                "TorquersHonoured": torquers["honoured"],
                "TorquersRefused": torquers["refused"],
                "RefusedNoEffector": stats["refused_no_hardware"] + stats["refused_unknown_mode"],
            },
        )

    @property
    def authority(self) -> dict[str, str]:
        """Current owner of each effector."""
        return dict(self._authority)

    @property
    def mode_stats(self) -> dict[str, int | float | None]:
        """Handovers and refusals by cause, plus the error at the last station-keeping handover."""
        return {**self._mode_stats, "offset_m_at_grant": self._offset_at_grant}

    @property
    def torque_stats(self) -> dict[str, int]:
        """Torque commands applied, and those ignored while an onboard algorithm owns the wheels."""
        return dict(self._torque_stats)

    @property
    def burn_stats(self) -> dict[str, float]:
        """Burn counts, refusals included."""
        return dict(self._burn_stats)
