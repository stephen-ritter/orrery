"""Faults on one vehicle's hardware, applied between ticks and reversed by ``clear``.

Basilisk's own fault states carry what they can: a stuck sun sensor or magnetometer, a
degraded battery or solar array, a wheel's deadband, friction and torque limit. Bias, noise
and dropout are applied where orrery reads a sensor, once per tick, so every frame of one
tick agrees.
A failed or stuck magnetorquer rod is applied where orrery writes the rod commands, and a
stuck PDU switch where orrery applies switch commands. A mission pack device's fault goes to
the flight image every step, whose device host applies it. An unpowered or failed wheel takes
no torque and spins down under drag scaled to its torque limit.
Noise draws from a generator seeded by vehicle, component and fault, so a fault injected
at the same tick gives the same run.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Callable
from typing import Any

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.simulation import coarseSunSensor, magnetometer
from Basilisk.utilities import macros

from sim.contract import DEVICE_FAULTS, DEVICE_PRECEDENCE, pack_device_faults
from sim.faults import (
    DEVICE_PREFIX,
    FAIL_FRICTION_NM,
    FAIL_FRICTION_RATIO,
    MODULE,
    NAVIGATION,
    Component,
    joints_of,
    vehicle_components,
)
from sim.forge_scenario.common import ForgeError, VehicleBase
from sim.pack_modules import declared
from sim.payload import Payload
from sim.pdu import Pdu

#: A deadband no motor command reaches, so a failed wheel takes no torque [N m].
FAILED_DEADBAND_NM = 1.0e9
#: Bearing drag on an unpowered wheel, as a fraction of its torque limit.
UNPOWERED_FRICTION_RATIO = 0.1
#: Basilisk's nominal magnetometer axis state.
MAG_NOMINAL = 0


def wheel_drag(u_max: float, ratio: float) -> float:
    """Return a stopped motor's bearing drag: ``ratio`` of the torque limit [N m]."""
    return ratio * u_max if u_max > 0 else FAIL_FRICTION_NM


def _rotate(q: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """Return scalar-first quaternion ``q`` followed by a small rotation ``theta`` [rad]."""
    angle = float(np.linalg.norm(theta))
    if angle == 0.0:
        return q
    axis = theta / angle
    dq = np.array([math.cos(angle / 2), *(math.sin(angle / 2) * axis)])
    w0, x0, y0, z0 = q
    w1, x1, y1, z1 = dq
    return np.array(
        [
            w0 * w1 - x0 * x1 - y0 * y1 - z0 * z1,
            w0 * x1 + x0 * w1 + y0 * z1 - z0 * y1,
            w0 * y1 - x0 * z1 + y0 * w1 + z0 * x1,
            w0 * z1 + x0 * y1 - y0 * x1 + z0 * w1,
        ]
    )


class FaultMixin(VehicleBase):
    """The ``ForgeBody`` part that holds its injected faults and applies them."""

    _components: dict[str, Component]
    _faults: dict[str, dict[str, dict[str, Any]]]
    _fault_modules: dict[str, Any]
    #: Each attribute a pack module's fault holds, by component and attribute, without faults.
    _module_nominal: dict[tuple[str, str], Any]
    _wheel_nominal: dict[int, tuple[float, float, float]]
    _sense_cache: dict[str, tuple[int, np.ndarray | None]]
    _battery_fault: Any
    _burn_written_ns: int
    _burn_msg: Any
    _thruster_umax: np.ndarray | None
    _fuel_out: Any
    _fuel_remaining: Callable[[], float]
    _array_panel: Any
    _array_efficiency: float
    _wheels_powered: bool | None
    _devices: list[str]

    def _wire_faults(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
        pdu: Pdu | None = None,
        payload: Payload | None = None,
        devices: list[str] | None = None,
    ) -> None:
        """Name this vehicle's components and find the Basilisk modules their faults touch."""
        self._devices = list(devices or [])
        self._components = vehicle_components(
            sc_cfg,
            pdu,
            payload,
            self._devices,
            joints_of(ctx.config.constraints, self.name),
            declared(),
        )
        powered = getattr(sc_cfg, "power", None) is not None
        self._array_panel = ctx.modules_by_tag.get(f"{self.name}_array") if powered else None
        self._array_efficiency = (
            float(self._array_panel.panelEfficiency) if self._array_panel is not None else 0.0
        )
        self._wheels_powered = None
        self._faults = {}
        self._module_nominal = {}
        self._fault_modules = {
            sensor.name: ctx.modules_by_tag.get(f"{self.name}_{sensor.name}")
            for sensor in sc_cfg.sensors
        }
        for part in self._components.values():
            if part.kind == "joint":
                self._fault_modules[part.name] = ctx.modules_by_tag[f"{part.name}_switch"]
            elif part.name == NAVIGATION:
                self._fault_modules[part.name] = ctx.modules_by_tag[f"{self.name}_nav"]
            elif part.kind == MODULE:
                self._wire_pack_module(part, ctx.modules_by_tag[f"{self.name}_{part.name}"])
        self._wheel_nominal = {}
        self._sense_cache = {}
        self._battery_fault = None
        self._burn_written_ns = -1

    def _wire_pack_module(self, part: Component, module: Any) -> None:  # noqa: ANN401 - SWIG type
        """Keep the module and the attributes its faults hold, as the scenario set them."""
        self._fault_modules[part.name] = module
        for fault in part.declared or ():
            if not hasattr(module, fault.sets):
                raise ForgeError(
                    f"{self.name}: fault {fault.fault} of {part.name} sets {fault.sets}, "
                    "which the module does not have"
                )
            self._module_nominal[part.name, fault.sets] = getattr(module, fault.sets)

    @property
    def components(self) -> dict[str, Component]:
        """This vehicle's faultable components by scenario name."""
        return dict(self._components)

    @property
    def devices(self) -> list[str]:
        """The mission pack devices this vehicle's flight image places, in mapping order."""
        return list(self._devices)

    def device_faults_frame(self, sim_time_s: float, frame: int) -> bytes:
        """Return the ``DEVFAULTS`` body: each device's first fault in ``DEVICE_PRECEDENCE``."""
        faults: list[tuple[int, float]] = []
        for device in self._devices:
            active = self._active(f"{DEVICE_PREFIX}{device}")
            fault = next((f for f in DEVICE_PRECEDENCE if f in active), None)
            if fault is None:
                faults.append((0, 0.0))
            else:
                faults.append((DEVICE_FAULTS[fault], float(active[fault].get("value") or 0.0)))
        return pack_device_faults(sim_time_s, frame, faults)

    @property
    def active_faults(self) -> dict[str, dict[str, Any]]:
        """Each component's active faults and their values."""
        return {
            name: {fault: state.get("value") for fault, state in faults.items()}
            for name, faults in self._faults.items()
            if faults
        }

    # ---- inject and clear ------------------------------------------------------------

    def inject_fault(self, component: str, fault: str, value: Any = None) -> dict[str, Any]:  # noqa: ANN401 - a number or three
        """Start ``fault`` on ``component``; a repeated fault takes the new value."""
        part = self._components[component]
        state: dict[str, Any] = {"value": value}
        if fault in ("bias", "noise"):
            state["vector"] = np.asarray(value, dtype=float)
        if fault == "noise":
            seed = zlib.crc32(f"{self.name}:{component}:{fault}".encode())
            state["rng"] = np.random.default_rng(seed)
        self._faults.setdefault(component, {})[fault] = state
        self._sense_cache.pop(component, None)
        self._apply(part)
        return {"vehicle": self.name, "component": component, "fault": fault, **self._report(part)}

    def clear_fault(self, component: str, fault: str | None = None) -> dict[str, Any]:
        """End one fault on ``component``, or all of them; return what was cleared."""
        part = self._components[component]
        active = self._faults.get(component, {})
        cleared = sorted(active) if fault is None else [fault] if fault in active else []
        for name in cleared:
            del active[name]
        self._sense_cache.pop(component, None)
        self._apply(part)
        return {
            "vehicle": self.name,
            "component": component,
            "cleared": cleared,
            **self._report(part),
        }

    def _active(self, component: str) -> dict[str, dict[str, Any]]:
        return self._faults.get(component, {})

    def _apply(self, part: Component) -> None:
        """Set the Basilisk state this component's faults own from its active faults."""
        active = self._active(part.name)
        if part.kind == "wheel":
            self._apply_wheel(part.index, active)
        elif part.kind == "css":
            module = self._fault_modules[part.name]
            module.faultState = (
                coarseSunSensor.CSSFAULT_STUCK_CURRENT
                if "stuck" in active
                else coarseSunSensor.CSSFAULT_OFF
            )
        elif part.kind == "magnetometer":
            module = self._fault_modules[part.name]
            state = magnetometer.MAG_FAULT_STUCK_CURRENT if "stuck" in active else MAG_NOMINAL
            for axis in range(3):
                module.setFaultState(axis, state)
        elif part.kind == "relative_nav":
            sensor = self._fault_modules[part.name]
            sensor.lost = "dropout" in active
            sensor.stuck = "stuck" in active
            sensor.bias_B = np.zeros(3) + active.get("bias", {}).get("vector", 0.0)
            sensor.extra_noise_m = float(active.get("noise", {}).get("value", 0.0))
        elif part.name == NAVIGATION:
            nav = self._fault_modules[part.name]
            nav.extra_offset_B = np.zeros(3) + active.get("bias", {}).get("vector", 0.0)
            nav.extra_jitter = float(active.get("noise", {}).get("value", 0.0))
            nav.extra_drift = float(active.get("drift", {}).get("value", 0.0))
        elif part.kind == MODULE:
            module = self._fault_modules[part.name]
            for fault in part.declared or ():
                value = self._module_nominal[part.name, fault.sets]
                if fault.fault in active:
                    value = True if fault.unit is None else active[fault.fault]["value"]
                setattr(module, fault.sets, value)
        elif part.kind == "joint":
            self._fault_modules[part.name].jammed = "jam" in active
        elif part.kind == "battery":
            self._apply_battery(active)
        elif part.kind == "solar_array":
            ratio = float(active["degrade"]["value"]) if "degrade" in active else 1.0
            self._array_panel.panelEfficiency = self._array_efficiency * ratio
        elif part.kind == "switch" and "stuck_on" in active:
            self._set(part.index, True, "stuck on")
            self._push_switches()
        elif part.kind == "thruster":
            if self._burn_msg is None:
                raise ForgeError(f"{self.name}: no thruster effector for {part.name}")
            flown = self.bundle.fsw.get("thruster_firing")
            if hasattr(flown, "stuck_off"):
                stuck = self._stuck_thrusters()
                flown.stuck_on, flown.stuck_off = stuck["stuck_on"], stuck["stuck_off"]
        elif part.kind == "torquer" and getattr(self, "_dipole_msg", None) is None:
            raise ForgeError(f"{self.name}: no magnetorquers for {part.name}")

    def _apply_wheel(self, index: int, active: dict[str, dict[str, Any]]) -> None:
        """Set one wheel's deadband, friction and torque limit from its nominal and its faults."""
        rw = self.bundle.rw
        if rw is None:
            raise ForgeError(f"{self.name}: no reaction wheels")
        wheel = rw.effector.ReactionWheelData[index]
        if index not in self._wheel_nominal:
            self._wheel_nominal[index] = (
                float(wheel.u_min),
                float(wheel.u_max),
                float(wheel.fCoulomb),
            )
        u_min, u_max, friction = self._wheel_nominal[index]
        if not self.powered("wheels"):
            u_min = FAILED_DEADBAND_NM
            friction += wheel_drag(u_max, UNPOWERED_FRICTION_RATIO)
        elif "fail" in active:
            u_min = FAILED_DEADBAND_NM
            extra = active["fail"].get("value")
            friction += wheel_drag(u_max, FAIL_FRICTION_RATIO) if extra is None else float(extra)
        if "friction" in active:
            friction += float(active["friction"]["value"])
        if "torque_limit" in active:
            limit = float(active["torque_limit"]["value"])
            u_max = limit if u_max <= 0 else min(u_max, limit)
        wheel.u_min = u_min
        wheel.u_max = u_max
        wheel.fCoulomb = friction

    def _apply_wheel_power(self) -> None:
        """Re-apply every wheel's state when the wheels switch has moved."""
        powered = self.powered("wheels")
        if self.bundle.rw is None or powered == self._wheels_powered:
            return
        self._wheels_powered = powered
        wheels = sorted(
            (c for c in self._components.values() if c.kind == "wheel"), key=lambda c: c.index
        )
        for wheel in wheels:
            self._apply_wheel(wheel.index, self._active(wheel.name))

    def _apply_battery(self, active: dict[str, dict[str, Any]]) -> None:
        """Write the battery's capacity fraction to its fault input."""
        power = getattr(self, "_power", None)
        if power is None:
            raise ForgeError(f"{self.name}: no battery")
        if self._battery_fault is None:
            self._battery_fault = messaging.PowerStorageFaultMsg()
            power["battery_declared"].batteryFaultInMsg.subscribeTo(self._battery_fault)
        ratio = float(active["degrade"]["value"]) if "degrade" in active else 1.0
        self._battery_fault.write(messaging.PowerStorageFaultMsgPayload(faultCapacityRatio=ratio))

    def _report(self, part: Component) -> dict[str, Any]:
        """Return the reading that shows a fault's effect, for the log and the reply."""
        if part.kind == "wheel":
            speeds = getattr(self, "wheel_speeds", None)
            if speeds is not None and part.index < len(speeds):
                return {"wheel_speed_rads": round(float(speeds[part.index]), 3)}
        return {}

    # ---- per-tick effects ------------------------------------------------------------

    def sensed(self, component: str | None, raw: np.ndarray) -> np.ndarray | None:
        """Return a sensor's reading after its faults, or None while it drops out.

        One result per tick: every frame that reads the sensor at this tick sees it.
        """
        if component is None or not self._active(component):
            return raw
        now = int(self._sim.TotalSim.CurrentNanos)
        cached = self._sense_cache.get(component)
        if cached is not None and cached[0] == now:
            return cached[1]
        value = self._faulted(component, np.asarray(raw, dtype=float))
        self._sense_cache[component] = (now, value)
        return value

    def _faulted(self, component: str, raw: np.ndarray) -> np.ndarray | None:
        kind = self._components[component].kind
        active = self._active(component)
        held = active.get("stuck") or (active.get("dropout") if kind == "imu" else None)
        if held is not None and kind not in ("css", "magnetometer"):
            if "held" not in held:
                held["held"] = raw.copy()
            return held["held"].copy()
        if "dropout" in active:
            return None
        value = raw.copy()
        offset = np.zeros(3)
        if "bias" in active:
            offset = offset + active["bias"]["vector"]
        if "noise" in active:
            sigma = float(active["noise"]["value"])
            offset = offset + active["noise"]["rng"].normal(0.0, sigma, 3)
        if kind == "star_tracker":
            return _rotate(value, offset)
        if kind == "css":
            return value + offset[0]
        if kind == "gnss":
            value[:3] = value[:3] + offset
            return value
        return value + offset

    def fire_stuck_thrusters(self) -> None:
        """Fire every stuck-on thruster for this tick unless a burn already wrote the tick."""
        stuck = self._stuck_thrusters()
        if not stuck["stuck_on"] or self._burn_msg is None or self._thruster_umax is None:
            return
        now = int(self._sim.TotalSim.CurrentNanos)
        if self._burn_written_ns == now:
            return
        if self._fuel_out is not None and self._fuel_remaining() <= 0.0:
            return
        on_times = self.thruster_overrides(np.zeros(len(self._thruster_umax)))
        payload = messaging.THRArrayOnTimeCmdMsgPayload()
        payload.OnTimeRequest = on_times.tolist()
        self._burn_msg.write(payload, macros.sec2nano(self.sim_time_s))
        self._burn_written_ns = now

    def _stuck_thrusters(self) -> dict[str, set[int]]:
        out: dict[str, set[int]] = {"stuck_on": set(), "stuck_off": set()}
        for name, faults in self._faults.items():
            part = self._components[name]
            if part.kind != "thruster":
                continue
            for fault in faults:
                out[fault].add(part.index)
        return out

    def thruster_overrides(self, on_times: np.ndarray) -> np.ndarray:
        """Return per-thruster on-times with stuck thrusters forced on or off for this tick."""
        stuck = self._stuck_thrusters()
        out = np.asarray(on_times, dtype=float).copy()
        for index in stuck["stuck_off"]:
            if index < len(out):
                out[index] = 0.0
        for index in stuck["stuck_on"] - stuck["stuck_off"]:
            if index < len(out):
                out[index] = self.control_period_s
        return out
