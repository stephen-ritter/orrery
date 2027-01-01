"""Sensor frame packers: each reads one Basilisk output message and encodes its EDS frame."""

from __future__ import annotations

import math
import struct
import zlib
from typing import Any

import numpy as np
from bskforge.schema.comm import site_antenna_tag

from sim.eds_link import encode_container
from sim.forge_scenario.common import ForgeError, VehicleBase
from sim.light_time import LIGHT_SPEED_M_S
from sim.link_emulator import LINK_STATE_FMT, MODES, downlink_rate
from sim.parts import max_wheels

#: Standard deviation of the transponder's CNR estimate [dB].
TRANSPONDER_CNR_SIGMA_DB = 0.5


class FrameMixin(VehicleBase):
    """The ``ForgeBody`` part that reads sensor, power, thermal, hinge, link and access state."""

    _wheel_sub: Any
    _num_wheels: int
    _wheel_h_axes: np.ndarray | None
    _contact_pairs: list[tuple[str, Any]]
    _contact_rf: dict[str, tuple[Any, float | None, Any, list[tuple[float, float]]]]
    _transponder_rng: np.random.Generator
    _transponder_locked: bool
    _transponder_locks: int
    _link_mode: str
    _power: dict[str, Any] | None
    _thermal: list[Any]
    _hinge: list[Any]
    _downlinks: list[Any]
    _st_sub: Any
    _css_subs: list[Any]
    _mag_sub: Any
    _gps_sub: Any
    _st_name: str | None
    _css_names: list[str]
    _mag_name: str | None
    _gps_name: str | None
    _fault_modules: dict[str, Any]

    def _wire_telemetry(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
    ) -> None:
        """Subscribe to the station, power, thermal, hinge and downlink reports."""
        # Ground-station access messages for this vehicle; empty means no contact frame.
        # Stations affect no physics, so trajectory digests do not depend on them.
        self._contact_pairs = [
            (station, msg)
            for (station, vehicle), msg in ctx.ground_access_msgs.items()
            if vehicle == self.name
        ]
        # Downlink budget per linked station: (LinkBudget, CNR floor, site antenna, rate steps
        # as (margin dB, bit/s)). Only the derived margin and rate go on the wire.
        self._contact_rf: dict[str, tuple[Any, float | None, Any, list[tuple[float, float]]]] = {}
        # Transponder receiver noise, seeded per vehicle so runs repeat.
        self._transponder_rng = np.random.default_rng(
            zlib.crc32(f"transponder:{self.name}".encode())
        )
        self._transponder_locked = False
        self._transponder_locks = 0
        self._link_mode = "enforce"
        self._downlink_load: dict[str, float] | None = None
        self._link_flight: dict[str, float | bool | None] | None = None
        for station, _ in self._contact_pairs:
            budget = ctx.link_budgets.get((station, self.name))
            if budget is None:
                continue
            tie = next(tie for tie in sc_cfg.link if tie.station == station)
            site_antenna = ctx.modules_by_tag.get(site_antenna_tag(station))
            steps = [(float(st.min_margin_db), float(st.bit_rate)) for st in tie.rate_steps]
            self._contact_rf[station] = (budget, tie.min_cnr_db, site_antenna, steps)

        # Power modules by tag; bskforge builds one battery per [spacecraft.power], and no
        # battery means no power frame.
        self._power: dict[str, Any] | None = None
        battery = ctx.modules_by_tag.get(f"{self.name}_battery")
        if battery is not None:
            # Wheel loads are tagged _rwp0, _rwp1, ... with no gaps; there may be none.
            wheels = []
            index = 0
            while True:
                load = ctx.modules_by_tag.get(f"{self.name}_rwp{index}")
                if load is None:
                    break
                wheels.append(load)
                index += 1
            # Read through subscribers: an unconnected message cannot be read.
            self._power = {
                "battery_declared": battery,
                "battery": battery.batPowerOutMsg.addSubscriber(),
                "array": ctx.modules_by_tag[f"{self.name}_array"].nodePowerOutMsg.addSubscriber(),
                "hk": (
                    ctx.modules_by_tag[f"{self.name}_hk"].nodePowerOutMsg.addSubscriber()
                    if ctx.modules_by_tag.get(f"{self.name}_hk") is not None
                    else None
                ),
                "wheels": [load.nodePowerOutMsg.addSubscriber() for load in wheels],
                "devices": [
                    ctx.modules_by_tag[
                        f"{self.name}_dev_{device.name}"
                    ].nodePowerOutMsg.addSubscriber()
                    for device in sc_cfg.power.loads.devices
                ]
                + [
                    ctx.modules_by_tag[f"{self.name}_{module}"].nodePowerOutMsg.addSubscriber()
                    for module in sc_cfg.power.loads.modules
                ],
            }

        # Declared thermal gauges by tag, in declaration order; node temperatures stay truth-only.
        section = self.bundle.config.thermal
        self._thermal = [
            ctx.modules_by_tag[f"{self.name}_{gauge.name}"].tempOutMsg.addSubscriber()
            for gauge in (section.gauges if section is not None else [])
        ]

        # Declared hinges by tag, in declaration order.
        self._hinge = [
            ctx.modules_by_tag[f"{self.name}_{joint.name}"].hingedRigidBodyOutMsg.addSubscriber()
            for joint in sc_cfg.hinge
        ]

        # Declared [[downlinks]] by tag, in declaration order; each report carries queue depth
        # and cumulative counters.
        self._downlinks = [
            ctx.modules_by_tag[f"{self.name}_{link.name}"].downlinkOutMsg.addSubscriber()
            for link in ctx.config.downlinks
            if link.parent == self.name
        ]

    def _wire_sensor_reads(self, sc_cfg: Any) -> None:  # noqa: ANN401 - bskforge SpacecraftSection
        """Subscribe to the sensors the OnboardState and NAVSTATE frames read."""
        bundle = self.bundle
        # OnboardState sources; missing sensors leave their fields zero.
        self._st_sub = None
        self._css_subs: list[Any] = []
        self._mag_sub = None
        self._st_name = self._mag_name = self._gps_name = None
        self._css_names = []
        for sensor in sc_cfg.sensors:
            out_msg, _ = bundle.sensor_msgs[sensor.name]
            if sensor.type == "starTracker" and self._st_sub is None:
                self._st_sub = out_msg.addSubscriber()
                self._st_name = sensor.name
            elif sensor.type == "coarseSunSensor":
                self._css_subs.append(out_msg.addSubscriber())
                self._css_names.append(sensor.name)
            elif sensor.type == "magnetometer" and self._mag_sub is None:
                self._mag_sub = out_msg.addSubscriber()
                self._mag_name = sensor.name
        if self._num_wheels > max_wheels():
            raise ForgeError(
                f"{self.name}: the OnboardState wire has {max_wheels()} wheel slots, "
                f"this sim has {self._num_wheels}"
            )

        # No GPS receiver means no NAVSTATE frame.
        self._gps_sub = None
        gps = next((s for s in sc_cfg.sensors if s.type == "gpsReceiver"), None)
        if gps is not None:
            out_msg, _ = bundle.sensor_msgs[gps.name]
            self._gps_sub = out_msg.addSubscriber()
            self._gps_name = gps.name

    @property
    def has_sim_state(self) -> bool:
        """Whether this vehicle has any sensor or wheel the OnboardState frame reports."""
        return any(
            (
                self.bundle.rw is not None,
                self._st_sub is not None,
                self._css_subs,
                self._mag_sub is not None,
            )
        )

    @property
    def has_sim_nav(self) -> bool:
        """Whether this vehicle has the GPS receiver that feeds NAVSTATE."""
        return self._gps_sub is not None

    @property
    def has_sim_css(self) -> bool:
        """Whether this vehicle has coarse sun sensors that feed SUNASPECT."""
        return bool(self._css_subs)

    @property
    def has_sim_power(self) -> bool:
        """Whether the TOML declared ``[spacecraft.power]``, which feeds POWERSTATE."""
        return self._power is not None

    @property
    def has_sim_thermal(self) -> bool:
        """Whether the TOML declared thermal gauges, which feed THERMALSTATE."""
        return bool(self._thermal)

    @property
    def has_sim_hinge(self) -> bool:
        """Whether the TOML declared ``[[spacecraft.hinge]]`` entries, which feed HINGESTATE."""
        return bool(self._hinge)

    @property
    def has_sim_contact(self) -> bool:
        """Whether this vehicle references at least one ground station."""
        return bool(self._contact_pairs)

    @property
    def has_sim_transponder(self) -> bool:
        """Whether this vehicle has a transponder, which it carries for any ground station."""
        return self.has_sim_contact

    @property
    def has_sim_downlink(self) -> bool:
        """Whether the TOML declared ``[[downlinks]]`` for this vehicle."""
        return bool(self._downlinks)

    @property
    def has_sim_attitude(self) -> bool:
        """Whether this vehicle has the star tracker that feeds ATTSTATE."""
        return self._st_sub is not None

    def css_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``SunAspect`` from up to four sun-sensor cosines; a missing cell is NaN.

        NaN, not zero, because zero is a valid reading (sun perpendicular).
        """
        assert self._css_subs, "css_state_bytes without installed sun cells"
        cosines = [float("nan")] * 4
        for index in range(min(len(self._css_subs), 4)):
            cosines[index] = self._css_cosine(index, float("nan"))
        return encode_container(
            "BSK_LINK/SunAspect",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "Cell1Cosine": cosines[0],
                "Cell2Cosine": cosines[1],
                "Cell3Cosine": cosines[2],
                "Cell4Cosine": cosines[3],
            },
        )

    def battery_charge(self) -> tuple[float, float] | None:
        """Return the battery's stored charge and its present capacity in joules, or None."""
        if self._power is None:
            return None
        status = self._power["battery"]()
        capacity = float(status.storageCapacity)
        if capacity <= 0.0:
            declared = self._power["battery_declared"]
            return float(declared.storedCharge_Init), float(declared.storageCapacity)
        return float(status.storageLevel), capacity

    def battery_fraction(self) -> float | None:
        """Return the battery's stored charge as a fraction of its capacity, or None."""
        if self._power is None:
            return None
        status = self._power["battery"]()
        capacity = float(status.storageCapacity)
        if capacity <= 0.0:
            declared = self._power["battery_declared"]
            return float(declared.storedCharge_Init) / float(declared.storageCapacity)
        return float(status.storageLevel) / capacity

    def power_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``PowerState`` from the power modules' own reports; loads are negative.

        Before the battery's first write its message reads all zero, so the level comes
        from the declared capacity and initial charge.
        """
        assert self._power is not None, "power_state_bytes without a installed sim"
        status = self._power["battery"]()
        capacity = float(status.storageCapacity)
        if capacity <= 0.0:
            declared = self._power["battery_declared"]
            level = float(declared.storedCharge_Init) / float(declared.storageCapacity)
            net = 0.0
        else:
            level = float(status.storageLevel) / capacity
            net = float(status.currentNetPower)
        array_w = float(self._power["array"]().netPower)
        hk = self._power["hk"]
        hk_w = 0.0 if hk is None else float(hk().netPower)
        wheels_w = sum(float(sub().netPower) for sub in self._power["wheels"])
        devices_w = sum(float(sub().netPower) for sub in self._power["devices"])
        return encode_container(
            "BSK_LINK/PowerState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "BatteryLevelFrac": level,
                "NetPowerW": net,
                "ArrayW": array_w,
                "HousekeepingW": hk_w,
                "WheelsW": wheels_w,
                "DevicesW": devices_w,
            },
        )

    def thermal_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``ThermalState`` per gauge; ``GaugeId`` is the 1-based declaration index."""
        assert self._thermal, "thermal_state_bytes without a declared thermometer"
        return [
            encode_container(
                "BSK_LINK/ThermalState",
                {
                    "SimTimeS": float(sim_time_s),
                    "Frame": int(frame),
                    "GaugeId": index,
                    "Temp_C": float(sub().temperature),
                },
            )
            for index, sub in enumerate(self._thermal, start=1)
        ]

    def hinge_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``HingeState`` per hinge, in degrees; ``HingeId`` is the 1-based index."""
        assert self._hinge, "hinge_state_bytes without a declared joint"
        return [
            encode_container(
                "BSK_LINK/HingeState",
                {
                    "SimTimeS": float(sim_time_s),
                    "Frame": int(frame),
                    "HingeId": index,
                    "Angle_deg": math.degrees(float(sub().theta)),
                    "AngleRate_dps": math.degrees(float(sub().thetaDot)),
                },
            )
            for index, sub in enumerate(self._hinge, start=1)
        ]

    def downlink_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``DownlinkState`` per declared downlink from the module's own report.

        ``droppedDataRate`` is omitted because its unit depends on the removal policy.
        ``DownlinkId`` is the 1-based declaration index.
        """
        assert self._downlinks, "downlink_state_bytes without a declared downlink"
        frames: list[bytes] = []
        for index, sub in enumerate(self._downlinks, start=1):
            report = sub()
            frames.append(
                encode_container(
                    "BSK_LINK/DownlinkState",
                    {
                        "SimTimeS": float(sim_time_s),
                        "Frame": int(frame),
                        "DownlinkId": index,
                        "LinkActive": int(bool(report.linkActive)),
                        "RemovalPolicy": int(report.removalPolicy),
                        "BitRateRequestBps": float(report.bitRateRequest),
                        "DeliveredDataRateBps": float(report.deliveredDataRate),
                        "QueuedBits": float(report.availableDataBits),
                        "CumulativeDeliveredBits": float(report.cumulativeDeliveredBits),
                        "CumulativeRemovedBits": float(report.cumulativeRemovedBits),
                    },
                )
            )
        return frames

    def _access(self) -> dict[str, float | int]:
        """Return this tick's access result over the referenced stations.

        Visible is true if any station has access; geometry and RF fields come from the
        highest-elevation station, with 0 for unmeasured RF (never NaN, so fields compare
        equal). DarkCode: 0 in contact, 1 below horizon, 2 below the declared CNR floor or every
        rate step, 3 with the transponder switch open. DownlinkRateBps is the rate step in
        force, 0 when the link declares none. LightTimeS is the slant range over the speed
        of light.
        """
        results = [(station, msg.read()) for station, msg in self._contact_pairs]
        best_station, best = max(results, key=lambda pair: float(pair[1].elevation))
        visible = any(bool(v.hasAccess) for _, v in results)
        cnr_db = margin_db = rx_dbw = fspl_db = rate_bps = 0.0
        dark_code = 0 if visible else 1
        rf = self._contact_rf.get(best_station)
        if rf is not None:
            budget, floor, site_antenna, steps = rf
            cnr = float(budget.getCNR2())
            if cnr > 0.0:  # Basilisk's sentinel: 0 (or NaN) = unmeasured
                cnr_db = 10.0 * math.log10(cnr)
                fspl = float(budget.getL_FSPL())
                fspl_db = fspl if math.isfinite(fspl) else 0.0
                if site_antenna is not None:
                    p_n = float(site_antenna.antennaOutMsg.read().P_N)
                    if p_n > 0.0:
                        rx_dbw = 10.0 * math.log10(p_n * cnr)
                if floor is not None:
                    margin_db = cnr_db - floor
                    if visible and margin_db < 0.0:
                        dark_code = 2
                    rate_bps = downlink_rate(steps, margin_db)
                    if visible and steps and rate_bps == 0.0:
                        dark_code = 2
        if not self.powered("transponder"):
            dark_code = 3
        return {
            "Visible": 1 if visible else 0,
            "BestElevationDeg": math.degrees(float(best.elevation)),
            "SlantRangeKm": float(best.slantRange) / 1000.0,
            "CnrDb": cnr_db,
            "MarginDb": margin_db,
            "RxPowerDbw": rx_dbw,
            "FsplDb": fspl_db,
            "DarkCode": dark_code,
            "DownlinkRateBps": rate_bps,
            "LightTimeS": float(best.slantRange) / LIGHT_SPEED_M_S,
        }

    def contact_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one truth ``ContactState`` from the groundLocation and link-budget modules."""
        assert self._contact_pairs, "contact_state_bytes without a referenced station"
        return encode_container(
            "BSK_LINK/ContactState",
            {"SimTimeS": float(sim_time_s), "Frame": int(frame), **self._access()},
        )

    @property
    def downlink_load(self) -> dict[str, float] | None:
        """The link emulator's downlink rate, utilisation and rate drops; None before any."""
        return self._downlink_load

    @property
    def link_flight(self) -> dict[str, float | bool | None] | None:
        """The link emulator's delay, frames in flight and contact; None before any report."""
        return self._link_flight

    def apply_link_state(self, payload: bytes, sim_time_s: float, frame: int) -> None:
        """Take the instructor mode from a link emulator ``LinkState`` for this tick on."""
        if len(payload) != struct.calcsize(LINK_STATE_FMT):
            return
        fields = struct.unpack(LINK_STATE_FMT, payload)
        self._downlink_load = {
            "rate_bps": float(fields[10]),
            "queued_bytes": float(fields[11]),
            "rate_dropped": float(fields[12]),
            "utilisation": round(float(fields[13]), 4),
        }
        self._link_flight = {
            "delay_s": round(float(fields[14]), 6),
            "uplink_in_flight": int(fields[15]),
            "downlink_in_flight": int(fields[16]),
            "access": bool(fields[1]) if self._contact_pairs else None,
            "uplink": bool(fields[2]),
            "downlink": bool(fields[3]),
        }
        index = fields[0]
        mode = MODES[index] if index < len(MODES) else "enforce"
        if mode == self._link_mode:
            return
        print(
            f"transponder {self.name}: uplink mode {self._link_mode} -> {mode} "
            f"from frame {frame} (sim {sim_time_s:.1f} s)",
            flush=True,
        )
        self._link_mode = mode

    def transponder_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``TransponderState``: what the onboard receiver observes of the uplink.

        The receiver locks when the access result is LINK, acquires while a station is
        above the horizon below its CNR floor, and hears nothing otherwise. Under the
        ``outage`` and ``uplink-loss`` modes it hears nothing; under ``force-link`` it
        locks. An unpowered transponder hears nothing in any mode. The CNR estimate is the
        link budget's CNR (0 with no signal) plus noise.
        """
        assert self._contact_pairs, "transponder_state_bytes without a referenced station"
        access = self._access()
        if self._link_mode in ("outage", "uplink-loss") or access["DarkCode"] == 3:
            state = 0
        elif self._link_mode == "force-link":
            state = 2
        else:
            state = 2 if access["DarkCode"] == 0 else 1 if access["Visible"] else 0
        if state == 2 and not self._transponder_locked:
            self._transponder_locks += 1
        self._transponder_locked = state == 2
        signal = float(access["CnrDb"]) if state else 0.0
        noise = float(self._transponder_rng.normal(0.0, TRANSPONDER_CNR_SIGMA_DB))
        return encode_container(
            "BSK_LINK/TransponderState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "CarrierLock": 1 if state == 2 else 0,
                "ReceiverState": state,
                "CnrEstDb": signal + noise,
                "LockCount": self._transponder_locks,
            },
        )

    @property
    def wheel_speeds(self) -> np.ndarray | None:
        """Wheel speeds [rad/s], trimmed to the installed wheels, or None without wheels."""
        if self._wheel_sub is None:
            return None
        speeds = np.asarray(self._wheel_sub().wheelSpeeds, dtype=float).reshape(-1)
        return speeds[: self._num_wheels]

    def wheel_momentum_b(self) -> np.ndarray | None:
        """Total wheel angular momentum in the body frame [N m s], or None without wheels."""
        speeds = self.wheel_speeds
        if speeds is None or self._wheel_h_axes is None:
            return None
        return self._wheel_h_axes @ speeds

    def onboard_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``OnboardState``: wheel speeds, star-tracker quaternion, CSS cosines, field.

        Missing sensors leave their fields zero.
        """
        wheels = [0.0] * max_wheels()
        speeds = self.wheel_speeds
        if speeds is not None:
            wheels[: len(speeds)] = [float(v) for v in speeds]
        quat = [0.0] * 4
        q = self._st_quat()
        if q is not None:
            quat[: len(q)] = [float(v) for v in q]
        css = [0.0] * 4
        for index in range(min(len(self._css_subs), 4)):
            css[index] = self._css_cosine(index, 0.0)
        mag = [0.0] * 3
        if self._mag_sub is not None:
            raw = np.asarray(self._mag_sub().tam_S, dtype=float).reshape(-1)
            field = self.sensed(self._mag_name, raw)
            if field is not None:
                mag[: len(field)] = [float(v) for v in field]
        return encode_container(
            "BSK_LINK/OnboardState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "WheelCount": 0 if speeds is None else len(speeds),
                "WheelSpeeds": tuple(wheels),
                "StQuatBn": (quat[0], quat[1], quat[2], quat[3]),
                "CssCos": (css[0], css[1], css[2], css[3]),
                "MagB": (mag[0], mag[1], mag[2]),
            },
        )

    def gnss_fix(self) -> tuple[np.ndarray, np.ndarray] | None:
        """Return the receiver's position and velocity fix before faults, or None without one."""
        if self._gps_sub is None:
            return None
        msg = self._gps_sub()
        return (
            np.asarray(msg.r_BN_N, dtype=float).reshape(3),
            np.asarray(msg.v_BN_N, dtype=float).reshape(3),
        )

    def relative_fix(self) -> dict[str, Any] | None:
        """Return the relative navigation sensor's estimate, or None without one.

        ``r_H`` and ``v_H`` are in the Hill frame of ``target``; ``usable`` tells an estimate
        fit to steer on from one carried too long, whose errors have grown.
        """
        for sensor in self.bundle.config.sensors:
            if sensor.type != "relativeNav":
                continue
            found = self._fault_modules[sensor.name]
            if found.state is None:
                continue
            spread = np.sqrt(found.covariance.diagonal())
            return {
                "target": sensor.target,
                "r_H": found.state[:3].tolist(),
                "v_H": found.state[3:].tolist(),
                "position_m": float(spread[:3].max()),
                "velocity_mps": float(spread[3:].max()),
                "usable": bool(found.usable),
            }
        return None

    def attitude_reading(self) -> np.ndarray | None:
        """Return the star tracker's attitude before faults as an MRP, or None without one."""
        if self._st_sub is None:
            return None
        quat = np.asarray(self._st_sub().qInrtl2Case, dtype=float).reshape(4)
        if not np.any(quat):
            return None
        from Basilisk.utilities import RigidBodyKinematics as rbk

        return np.asarray(rbk.EP2MRP(quat)).reshape(3)

    def nav_state_bytes(self, sim_time_s: float, frame: int) -> bytes | list[bytes]:
        """Pack one ``NavState`` from the GPS receiver's output message; none in a dropout."""
        assert self._gps_sub is not None, "nav_state_bytes without a installed receiver"
        msg = self._gps_sub()
        raw = np.concatenate(
            [
                np.asarray(msg.r_BN_N, dtype=float).ravel(),
                np.asarray(msg.v_BN_N, dtype=float).ravel(),
            ]
        )
        fix = self.sensed(self._gps_name, raw)
        if fix is None:
            return []
        r_fix = (float(fix[0]), float(fix[1]), float(fix[2]))
        v_fix = (float(fix[3]), float(fix[4]), float(fix[5]))
        return encode_container(
            "BSK_LINK/NavState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "RBnN": r_fix,
                "VBnN": v_fix,
            },
        )

    def _st_quat(self) -> np.ndarray | None:
        """Return the star tracker's quaternion after its faults, or None without a reading."""
        if self._st_sub is None:
            return None
        raw = np.asarray(self._st_sub().qInrtl2Case, dtype=float).ravel()
        return self.sensed(self._st_name, raw)

    def _css_cosine(self, index: int, missing: float) -> float:
        """Return one sun cell's cosine after its faults, or ``missing`` in a dropout."""
        raw = np.array([float(self._css_subs[index]().OutputData)])
        value = self.sensed(self._css_names[index], raw)
        return missing if value is None else float(value[0])

    def attitude_state_bytes(self, sim_time_s: float, frame: int) -> bytes | list[bytes]:
        """Pack one ``AttitudeState`` from the star tracker's quaternion (scalar first).

        A star tracker in a dropout sends no frame.
        """
        assert self._st_sub is not None, "attitude_state_bytes without a installed star tracker"
        q_raw = self._st_quat()
        if q_raw is None:
            return []
        quat = (float(q_raw[0]), float(q_raw[1]), float(q_raw[2]), float(q_raw[3]))
        return encode_container(
            "BSK_LINK/AttitudeState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "StqBn": quat,
            },
        )
