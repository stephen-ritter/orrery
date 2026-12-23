"""EdsLib codecs for the Basilisk side of the Basilisk <-> cFS link.

Message layouts come only from the mission EDS XML, compiled by ``edslink/build.sh``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from sim.parts import max_torquers

REPO = Path(__file__).resolve().parents[1]
# Same variable edslink/build.sh writes to, so the binding matches this interpreter.
DIST = Path(os.environ.get("EDSLINK_DIST") or REPO / "edslink" / "dist")
DB_NAME = "orrery"
#: ``Params`` slots of ``BSK_LINK/PointingCommand``.
POINTING_SLOTS = 6
#: ``Values`` slots of ``BSK_LINK/ModuleCommand`` (``BSK_LINK_MAX_MODULE_VALUES``).
MODULE_COMMAND_SLOTS = 32

__all__ = [
    "BurnCommand",
    "ContactState",
    "ControlModeCommand",
    "DipoleCommand",
    "DownlinkState",
    "EquipmentManifest",
    "HingeState",
    "ModuleCommand",
    "NavState",
    "OnboardState",
    "OpNavState",
    "PayloadCommand",
    "PduCommand",
    "PointingCommand",
    "PowerState",
    "StepAck",
    "ThermalState",
    "TorqueCommand",
    "TransponderState",
    "available",
    "decode_burn_command",
    "decode_contact_state",
    "decode_dipole_command",
    "decode_downlink_state",
    "decode_equipment_manifest",
    "decode_hinge_state",
    "decode_mode_command",
    "decode_module_command",
    "decode_nav_state",
    "decode_onboard_state",
    "decode_opnav_state",
    "decode_payload_command",
    "decode_pdu_command",
    "decode_pointing_command",
    "decode_power_state",
    "decode_step_ack",
    "decode_thermal_state",
    "decode_torque_command",
    "decode_transponder_state",
    "encode_burn_command",
    "encode_container",
    "encode_dipole_command",
    "encode_equipment_manifest",
    "encode_mode_command",
    "encode_module_command",
    "encode_pdu_command",
    "encode_pointing_command",
    "encode_sensor_frame",
    "encode_truth_state",
    "entry",
]


class LinkUnavailable(RuntimeError):
    """Raised when the EdsLib database has not been built yet."""


def available() -> bool:
    """True when ``edslink/build.sh`` has produced the database and binding."""
    return (DIST / "EdsLib.so").is_file() and (DIST / f"{DB_NAME}_eds_db.so").is_file()


def _require() -> None:
    if not available():
        raise LinkUnavailable("run edslink/build.sh to build the EDS runtime database")
    if str(DIST) not in sys.path:
        sys.path.insert(0, str(DIST))


@lru_cache(maxsize=1)
def _lib() -> Any:  # noqa: ANN401 - ty: ignore[missing-return]  # stub-less C extension
    _require()
    import EdsLib  # ty: ignore[import-not-found]

    return EdsLib


@lru_cache(maxsize=64)
def entry(name: str) -> Any:  # noqa: ANN401 - ty: ignore[missing-return]  # stub-less C extension
    """Cached EdsLib type object for ``PKG/Container`` (the binding is slow to look up)."""
    lib = _lib()
    return lib.Database(DB_NAME).Entry(name)


@dataclass(frozen=True)
class TorqueCommand:
    """A decoded ``BSK_LINK/TorqueCommand`` frame."""

    sim_time_s: float
    torque_sum_b: tuple[float, float, float]
    frame: int


@dataclass(frozen=True)
class StepAck:
    """A decoded ``BSK_LINK/StepAck`` frame (the lockstep barrier).

    ``mode`` is the fcs mode (0 disabled, 1 enabled, 2 safe, 3 detumble), or 255 from a
    flight image without fcs.
    """

    sim_time_s: float
    frame: int
    mode: int
    torques_issued: int


@dataclass(frozen=True)
class OnboardState:
    """A decoded ``BSK_LINK/OnboardState`` frame: onboard sensor readings, never truth.

    ``wheel_speeds`` holds the installed wheels only; ``st_quat_bn`` is scalar-first;
    ``css_cos`` is in TOML order.
    """

    sim_time_s: float
    frame: int
    wheel_speeds: tuple[float, ...]
    st_quat_bn: tuple[float, float, float, float]
    css_cos: tuple[float, float, float, float]
    mag_b: tuple[float, float, float]


def encode_sensor_frame(
    sim_time_s: float, omega_bn_b: tuple[float, float, float], frame: int
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/SensorFrame`` (returns an object for ``bytes()``)."""
    lib = _lib()
    obj = entry("BSK_LINK/SensorFrame")()
    obj["SimTimeS"] = sim_time_s
    for index, value in enumerate(omega_bn_b):
        obj["OmegaBnB"][index] = value
    obj["Frame"] = frame
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class EquipmentManifest:
    """A decoded ``BSK_LINK/EquipmentManifest``: the equipment the simulation declares installed.

    ``declared_bits`` follows ``sim.parts.frame_rows`` order; ``registry_hash`` is the
    registry's semantics digest.
    """

    sim_time_s: float
    frame: int
    declared_bits: int
    registry_hash: str
    # one mask per slot in sim.parts.id_rows order; bit n is instance id n+1
    declared_ids: tuple[int, ...] = (0, 0, 0, 0)
    # bit i is sim.parts.equipment_type_list()[i]; covers instruments inside bundle rows
    declared_types: int = 0


def encode_equipment_manifest(
    sim_time_s: float,
    frame: int,
    declared_bits: int,
    registry_hash: str,
    declared_ids: Iterable[int] = (),
    declared_types: int = 0,
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/EquipmentManifest`` (the boot handshake).

    Raises ValueError for more than four ``declared_ids`` masks.
    """
    lib = _lib()
    ids = list(declared_ids)
    if len(ids) > 4:
        raise ValueError(f"{len(ids)} declared-id masks exceed the manifest's 4 slots")
    obj = entry("BSK_LINK/EquipmentManifest")()
    obj["SimTimeS"] = float(sim_time_s)
    obj["Frame"] = int(frame)
    obj["DeclaredBits"] = int(declared_bits)
    obj["RegistryHash"] = int(registry_hash, 16)
    for slot, mask in enumerate(ids):
        obj[f"DeclaredIds{slot}"] = int(mask)
    obj["DeclaredTypes"] = int(declared_types)
    return lib.PackedObject(obj)


def decode_equipment_manifest(payload: bytes) -> EquipmentManifest:
    """Decode the body of a ``BSK_LINK/EquipmentManifest`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/EquipmentManifest")(lib.PackedObject(payload))
    return EquipmentManifest(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        declared_bits=int(obj["DeclaredBits"]()),
        registry_hash=f"{int(obj['RegistryHash']()):08x}",
        declared_ids=tuple(int(obj[f"DeclaredIds{slot}"]()) for slot in range(4)),
        declared_types=int(obj["DeclaredTypes"]()),
    )


def encode_truth_state(
    sim_time_s: float,
    r_bn_n: tuple[float, float, float],
    v_bn_n: tuple[float, float, float],
    sigma_bn: tuple[float, float, float, float],
    omega_bn_b: tuple[float, float, float],
    *,
    burn_impulse_applied_ns: float = 0.0,
    burn_ticks_applied: float = 0.0,
    burn_ticks_saturated: float = 0.0,
    burn_id: float = 0.0,
    fuel_remaining_kg: float = float("nan"),
    fuel_spent_kg: float = float("nan"),
    fuel_ticks_starved: float = 0.0,
    fuel_ticks_throttled: float = 0.0,
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/TruthState`` (ground truth, never sent to cFS).

    Fuel mass fields default to NaN, meaning "no tank".
    """
    lib = _lib()
    obj = entry("BSK_LINK/TruthState")()
    obj["SimTimeS"] = sim_time_s
    for name, values in (
        ("r_BN_N", r_bn_n),
        ("v_BN_N", v_bn_n),
        ("sigma_BN", sigma_bn),
        ("omega_BN_B", omega_bn_b),
    ):
        for index, value in enumerate(values):
            obj[name][index] = value
    obj["BurnImpulseAppliedNs"] = burn_impulse_applied_ns
    obj["BurnTicksApplied"] = burn_ticks_applied
    obj["BurnTicksSaturated"] = burn_ticks_saturated
    obj["BurnId"] = burn_id
    obj["FuelRemainingKg"] = fuel_remaining_kg
    obj["FuelSpentKg"] = fuel_spent_kg
    obj["FuelTicksStarved"] = fuel_ticks_starved
    obj["FuelTicksThrottled"] = fuel_ticks_throttled
    return lib.PackedObject(obj)


@lru_cache(maxsize=1)
def _registry_sizes() -> dict[str, int]:
    """EDS container -> declared payload bytes, from the parts registry."""
    from sim.parts import load_registry  # deferred: parts never imports this module

    return {p.eds_container: p.container_bytes for p in load_registry() if p.implemented}


#: Truth-stream containers with no registry row, by payload bytes.
TRUTH_CONTAINER_BYTES = {"BSK_LINK/ContactState": 96}


def encode_container(type_name: str, values: dict[str, float | int | tuple[float, ...]]) -> bytes:
    """Pack one registry part's or truth container from a dict of schema field names.

    Raises LinkUnavailable if the packed length differs from the declared bytes.
    """
    sizes = {**_registry_sizes(), **TRUTH_CONTAINER_BYTES}
    if type_name not in sizes:
        raise LinkUnavailable(
            f"{type_name} is not an implemented registry container or a truth container - "
            "observability codecs come from registry/parts.toml"
        )
    lib = _lib()
    obj = entry(type_name)()
    for name, value in values.items():
        if isinstance(value, (tuple, list)):
            for index, element in enumerate(value):
                obj[name][index] = float(element)  # EdsLib rejects numpy scalars
        elif isinstance(value, int) and not isinstance(value, bool):
            obj[name] = int(value)
        else:
            obj[name] = float(value)
    payload = bytes(lib.PackedObject(obj))
    if len(payload) != sizes[type_name]:
        raise LinkUnavailable(
            f"{type_name} packed to {len(payload)} B but the registry declares "
            f"{sizes[type_name]} B - row and schema disagree (re-run the checks)"
        )
    return payload


def decode_onboard_state(payload: bytes) -> OnboardState:
    """Decode the body of a ``BSK_LINK/OnboardState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/OnboardState")(lib.PackedObject(payload))
    return OnboardState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        wheel_speeds=tuple(obj["WheelSpeeds"][i]() for i in range(int(obj["WheelCount"]()))),
        st_quat_bn=tuple(obj["StQuatBn"][i]() for i in range(4)),
        css_cos=tuple(obj["CssCos"][i]() for i in range(4)),
        mag_b=tuple(obj["MagB"][i]() for i in range(3)),
    )


@dataclass(frozen=True)
class NavState:
    """A decoded ``BSK_LINK/NavState`` frame (a GNSS measurement, never truth)."""

    sim_time_s: float
    frame: int
    r_bn_n: tuple[float, float, float]
    v_bn_n: tuple[float, float, float]


def decode_nav_state(payload: bytes) -> NavState:
    """Decode the body of a ``BSK_LINK/NavState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/NavState")(lib.PackedObject(payload))
    return NavState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        r_bn_n=tuple(obj["RBnN"][i]() for i in range(3)),
        v_bn_n=tuple(obj["VBnN"][i]() for i in range(3)),
    )


@dataclass(frozen=True)
class FuelState:
    """A decoded ``BSK_LINK/FuelState`` frame (tank state)."""

    sim_time_s: float
    frame: int
    fuel_remaining_kg: float
    fuel_spent_kg: float
    ticks_starved: float
    ticks_throttled: float


def decode_fuel_state(payload: bytes) -> FuelState:
    """Decode the body of a ``BSK_LINK/FuelState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/FuelState")(lib.PackedObject(payload))
    return FuelState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        fuel_remaining_kg=obj["FuelRemainingKg"](),
        fuel_spent_kg=obj["FuelSpentKg"](),
        ticks_starved=obj["TicksStarved"](),
        ticks_throttled=obj["TicksThrottled"](),
    )


@dataclass(frozen=True)
class ContactState:
    """A decoded ``BSK_LINK/ContactState`` frame (ground-station access)."""

    sim_time_s: float
    frame: int
    visible: int
    best_elevation_deg: float
    slant_range_km: float
    cnr_db: float
    margin_db: float
    rx_power_dbw: float
    fspl_db: float
    dark_code: int
    downlink_rate_bps: float
    light_time_s: float


def decode_contact_state(payload: bytes) -> ContactState:
    """Decode the body of a ``BSK_LINK/ContactState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/ContactState")(lib.PackedObject(payload))
    return ContactState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        visible=obj["Visible"](),
        best_elevation_deg=obj["BestElevationDeg"](),
        slant_range_km=obj["SlantRangeKm"](),
        cnr_db=obj["CnrDb"](),
        margin_db=obj["MarginDb"](),
        rx_power_dbw=obj["RxPowerDbw"](),
        fspl_db=obj["FsplDb"](),
        dark_code=obj["DarkCode"](),
        downlink_rate_bps=obj["DownlinkRateBps"](),
        light_time_s=obj["LightTimeS"](),
    )


@dataclass(frozen=True)
class TransponderState:
    """A decoded ``BSK_LINK/TransponderState`` frame (uplink receiver)."""

    sim_time_s: float
    frame: int
    carrier_lock: int
    receiver_state: int
    cnr_est_db: float
    lock_count: int


def decode_transponder_state(payload: bytes) -> TransponderState:
    """Decode the body of a ``BSK_LINK/TransponderState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/TransponderState")(lib.PackedObject(payload))
    return TransponderState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        carrier_lock=obj["CarrierLock"](),
        receiver_state=obj["ReceiverState"](),
        cnr_est_db=obj["CnrEstDb"](),
        lock_count=obj["LockCount"](),
    )


@dataclass(frozen=True)
class PowerState:
    """A decoded ``BSK_LINK/PowerState`` frame (electrical power state)."""

    sim_time_s: float
    frame: int
    battery_level_frac: float
    net_power_w: float
    array_w: float
    housekeeping_w: float
    wheels_w: float
    devices_w: float


def decode_power_state(payload: bytes) -> PowerState:
    """Decode the body of a ``BSK_LINK/PowerState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/PowerState")(lib.PackedObject(payload))
    return PowerState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        battery_level_frac=obj["BatteryLevelFrac"](),
        net_power_w=obj["NetPowerW"](),
        array_w=obj["ArrayW"](),
        housekeeping_w=obj["HousekeepingW"](),
        wheels_w=obj["WheelsW"](),
        devices_w=obj["DevicesW"](),
    )


@dataclass(frozen=True)
class ThermalState:
    """A decoded ``BSK_LINK/ThermalState`` frame (one temperature sensor)."""

    sim_time_s: float
    frame: int
    gauge_id: int
    temp_c: float


def decode_thermal_state(payload: bytes) -> ThermalState:
    """Decode the body of a ``BSK_LINK/ThermalState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/ThermalState")(lib.PackedObject(payload))
    return ThermalState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        gauge_id=obj["GaugeId"](),
        temp_c=obj["Temp_C"](),
    )


@dataclass(frozen=True)
class HingeState:
    """A decoded ``BSK_LINK/HingeState`` frame: one joint's true angle and rate."""

    sim_time_s: float
    frame: int
    hinge_id: int
    angle_deg: float
    angle_rate_dps: float


@dataclass(frozen=True)
class DownlinkState:
    """A decoded ``BSK_LINK/DownlinkState`` frame: one downlink's queue and rates.

    ``removal_policy`` 1 (delivered only) keeps ``removed == delivered``; 0 (attempted)
    allows ``removed >= delivered``.
    """

    sim_time_s: float
    frame: int
    downlink_id: int
    link_active: int
    removal_policy: int
    bit_rate_request_bps: float
    delivered_data_rate_bps: float
    queued_bits: float
    cumulative_delivered_bits: float
    cumulative_removed_bits: float


def decode_hinge_state(payload: bytes) -> HingeState:
    """Decode the body of a ``BSK_LINK/HingeState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/HingeState")(lib.PackedObject(payload))
    return HingeState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        hinge_id=obj["HingeId"](),
        angle_deg=obj["Angle_deg"](),
        angle_rate_dps=obj["AngleRate_dps"](),
    )


def decode_downlink_state(payload: bytes) -> DownlinkState:
    """Decode the body of a ``BSK_LINK/DownlinkState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/DownlinkState")(lib.PackedObject(payload))
    return DownlinkState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        downlink_id=obj["DownlinkId"](),
        link_active=obj["LinkActive"](),
        removal_policy=obj["RemovalPolicy"](),
        bit_rate_request_bps=obj["BitRateRequestBps"](),
        delivered_data_rate_bps=obj["DeliveredDataRateBps"](),
        queued_bits=obj["QueuedBits"](),
        cumulative_delivered_bits=obj["CumulativeDeliveredBits"](),
        cumulative_removed_bits=obj["CumulativeRemovedBits"](),
    )


@dataclass(frozen=True)
class OpNavState:
    """A decoded ``BSK_LINK/OpNavState`` frame (planet position from camera images)."""

    sim_time_s: float
    frame: int
    r_bn_b: tuple[float, float, float]
    planet_id: int
    camera_id: int
    valid: bool
    fault_detected: bool


def decode_opnav_state(payload: bytes) -> OpNavState:
    """Decode the body of a ``BSK_LINK/OpNavState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/OpNavState")(lib.PackedObject(payload))
    return OpNavState(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        r_bn_b=tuple(obj["RBnB"][i]() for i in range(3)),
        planet_id=int(obj["PlanetId"]()),
        camera_id=int(obj["CameraId"]()),
        valid=bool(obj["Valid"]()),
        fault_detected=bool(obj["FaultDetected"]()),
    )


@dataclass(frozen=True)
class CamState:
    """A decoded ``BSK_LINK/CamState`` frame (camera state).

    ``captured`` counts image writes since boot; ``frames_recorded`` counts frames sent
    to the store (zero means nav-only); ``snapshots`` counts triggered captures.
    """

    sim_time_s: float
    frame: int
    camera_id: int
    shutter: int
    render_rate_s: float
    captured: int
    frames_recorded: int
    snapshots: int = 0


def decode_cam_state(payload: bytes) -> CamState:
    """Decode the body of a ``BSK_LINK/CamState`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/CamState")(lib.PackedObject(payload))
    return CamState(
        sim_time_s=obj["SimTimeS"](),
        frame=int(obj["Frame"]()),
        camera_id=int(obj["CameraId"]()),
        shutter=int(obj["Shutter"]()),
        render_rate_s=float(obj["RenderRateS"]()),
        captured=int(obj["Captured"]()),
        frames_recorded=int(obj["FramesRecorded"]()),
        snapshots=int(obj["Snapshots"]()),
    )


@dataclass(frozen=True)
class CamConfig:
    """A decoded ``BSK_LINK/CamConfig`` frame (cFS -> sim, no ack).

    ``pulse`` is set for one frame by FC 2 SNAP and sends the next capture to the store.
    """

    sim_time_s: float
    frame: int
    camera_id: int
    shutter: int
    render_rate_s: float
    pulse: int = 0


def decode_cam_config(payload: bytes) -> CamConfig:
    """Decode the body of a ``BSK_LINK/CamConfig`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/CamConfig")(lib.PackedObject(payload))
    return CamConfig(
        sim_time_s=obj["SimTimeS"](),
        frame=int(obj["Frame"]()),
        camera_id=int(obj["CameraId"]()),
        shutter=int(obj["Shutter"]()),
        render_rate_s=float(obj["RenderRateS"]()),
        pulse=int(obj["Pulse"]()),
    )


def encode_cam_config(
    sim_time_s: float,
    frame: int,
    camera_id: int,
    shutter: int,
    render_rate_s: float,
    pulse: int = 0,
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/CamConfig`` (for tests; ``bsk_link`` sends the real ones)."""
    lib = _lib()
    obj = entry("BSK_LINK/CamConfig")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["CameraId"] = camera_id
    obj["Shutter"] = shutter
    obj["RenderRateS"] = render_rate_s
    obj["Pulse"] = pulse
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class BurnCommand:
    """A decoded ``BSK_LINK/BurnCommand`` frame: one tick of a commanded burn.

    ``burn_id`` is the flight software's burn ordinal, used to join both sides' records.
    ``thrust_s`` is the thrust time within the tick, short only on a burn's last frame.
    """

    sim_time_s: float
    force_n: float
    axis_b: tuple[float, float, float]
    frame: int
    burn_id: int
    thrust_s: float = 1.0


def decode_burn_command(payload: bytes) -> BurnCommand:
    """Decode the body of a ``BSK_LINK/BurnCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/BurnCommand")(lib.PackedObject(payload))
    return BurnCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        force_n=float(obj["ForceN"]()),
        axis_b=tuple(obj["AxisB"][i]() for i in range(3)),
        frame=int(obj["Frame"]()),
        burn_id=int(obj["BurnId"]()),
        thrust_s=float(obj["ThrustS"]()),
    )


def encode_burn_command(
    sim_time_s: float,
    force_n: float,
    axis_b: tuple[float, float, float],
    frame: int,
    burn_id: int,
    thrust_s: float = 1.0,
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/BurnCommand`` (for tests; ``bsk_link`` sends the real ones)."""
    lib = _lib()
    obj = entry("BSK_LINK/BurnCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["ForceN"] = force_n
    for index, value in enumerate(axis_b):
        obj["AxisB"][index] = value
    obj["Frame"] = frame
    obj["BurnId"] = burn_id
    obj["ThrustS"] = thrust_s
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class ControlModeCommand:
    """A decoded ``BSK_LINK/ControlModeCommand`` frame: a control-mode ownership change.

    ``mode`` is 1 pointing (wheels) or 2 station-keeping (thrusters); ``owner`` is
    1 onboard controller or 2 ground. The simulation reports refusals on its mode row.
    """

    sim_time_s: float
    frame: int
    mode: int
    owner: int


def decode_mode_command(payload: bytes) -> ControlModeCommand:
    """Decode the body of a ``BSK_LINK/ControlModeCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/ControlModeCommand")(lib.PackedObject(payload))
    return ControlModeCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        mode=int(obj["ControlMode"]()),
        owner=int(obj["Owner"]()),
    )


def encode_mode_command(sim_time_s: float, frame: int, mode: int, owner: int) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/ControlModeCommand`` for tests; bsk_link sends the real ones."""
    lib = _lib()
    obj = entry("BSK_LINK/ControlModeCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["ControlMode"] = mode
    obj["Owner"] = owner
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class DipoleCommand:
    """A decoded ``BSK_LINK/DipoleCommand`` frame: one tick of magnetorquer dipoles [A m^2]."""

    sim_time_s: float
    frame: int
    dipoles: tuple[float, ...]


def decode_dipole_command(payload: bytes) -> DipoleCommand:
    """Decode the body of a ``BSK_LINK/DipoleCommand`` frame; ``dipoles`` holds RodCount values."""
    lib = _lib()
    obj = entry("BSK_LINK/DipoleCommand")(lib.PackedObject(payload))
    count = int(obj["RodCount"]())
    slots = max_torquers()
    if count > slots:
        raise ValueError(f"DipoleCommand RodCount {count} exceeds {slots} slots")
    return DipoleCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        dipoles=tuple(float(obj["Dipoles"][i]()) for i in range(count)),
    )


def encode_dipole_command(sim_time_s: float, frame: int, dipoles: Sequence[float]) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/DipoleCommand`` for tests; bsk_link sends the real ones."""
    lib = _lib()
    obj = entry("BSK_LINK/DipoleCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["RodCount"] = len(dipoles)
    for index, value in enumerate(dipoles):
        obj["Dipoles"][index] = float(value)
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class PduCommand:
    """A decoded ``BSK_LINK/PduCommand`` frame: one switch to open or close.

    ``frame`` is the newest sensor frame EPS had seen; ``switch`` is 1-based.
    """

    sim_time_s: float
    frame: int
    switch: int
    state: int
    source: int


def decode_pdu_command(payload: bytes) -> PduCommand:
    """Decode the body of a ``BSK_LINK/PduCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/PduCommand")(lib.PackedObject(payload))
    return PduCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        switch=int(obj["Switch"]()),
        state=int(obj["State"]()),
        source=int(obj["Source"]()),
    )


def encode_pdu_command(
    sim_time_s: float, frame: int, switch: int, state: int, source: int = 1
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/PduCommand`` for tests; bsk_link sends the real ones."""
    lib = _lib()
    obj = entry("BSK_LINK/PduCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["Switch"] = switch
    obj["State"] = state
    obj["Source"] = source
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class PayloadCommand:
    """A decoded ``BSK_LINK/PayloadCommand`` frame: collect, stop or free stored data.

    ``frame`` is the newest sensor frame the payload app had seen; ``target`` is 1-based.
    """

    sim_time_s: float
    frame: int
    action: int
    target: int
    bits: float


def decode_payload_command(payload: bytes) -> PayloadCommand:
    """Decode the body of a ``BSK_LINK/PayloadCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/PayloadCommand")(lib.PackedObject(payload))
    return PayloadCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        action=int(obj["Action"]()),
        target=int(obj["Target"]()),
        bits=float(obj["Bits"]()),
    )


def encode_payload_command(
    sim_time_s: float, frame: int, action: int, target: int, bits: float = 0.0
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/PayloadCommand`` for tests; the payload app sends the real ones."""
    lib = _lib()
    obj = entry("BSK_LINK/PayloadCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["Action"] = action
    obj["Target"] = target
    obj["Bits"] = bits
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class ModuleCommand:
    """A decoded ``BSK_LINK/ModuleCommand`` frame: values for one ``[[commands.<vehicle>]]`` set.

    ``frame`` is the newest sensor frame bsk_link had seen; ``set_id`` is 1-based.
    """

    sim_time_s: float
    frame: int
    set_id: int
    values: tuple[float, ...]


def decode_module_command(payload: bytes) -> ModuleCommand:
    """Decode the body of a ``BSK_LINK/ModuleCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/ModuleCommand")(lib.PackedObject(payload))
    count = int(obj["ValueCount"]())
    if count > MODULE_COMMAND_SLOTS:
        raise ValueError(f"ModuleCommand ValueCount {count} exceeds {MODULE_COMMAND_SLOTS} slots")
    return ModuleCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        set_id=int(obj["SetId"]()),
        values=tuple(float(obj["Values"][i]()) for i in range(count)),
    )


def encode_module_command(
    sim_time_s: float, frame: int, set_id: int, values: Sequence[float]
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/ModuleCommand`` for tests; bsk_link sends the real ones."""
    lib = _lib()
    obj = entry("BSK_LINK/ModuleCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["SetId"] = set_id
    obj["ValueCount"] = len(values)
    for index, value in enumerate(values):
        obj["Values"][index] = float(value)
    return lib.PackedObject(obj)


@dataclass(frozen=True)
class PointingCommand:
    """A decoded ``BSK_LINK/PointingCommand`` frame: one pointing-mode request.

    ``mode_id`` is 1-based in the scenario's mode order; ``params`` holds the first
    ``param_count`` slot values (none keeps the mode's current parameters).
    """

    sim_time_s: float
    frame: int
    seq: int
    mode_id: int
    params: tuple[float, ...]


def decode_pointing_command(payload: bytes) -> PointingCommand:
    """Decode the body of a ``BSK_LINK/PointingCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/PointingCommand")(lib.PackedObject(payload))
    count = int(obj["ParamCount"]())
    if count > POINTING_SLOTS:
        raise ValueError(f"PointingCommand ParamCount {count} exceeds {POINTING_SLOTS} slots")
    return PointingCommand(
        sim_time_s=float(obj["SimTimeS"]()),
        frame=int(obj["Frame"]()),
        seq=int(obj["Seq"]()),
        mode_id=int(obj["ModeId"]()),
        params=tuple(float(obj["Params"][i]()) for i in range(count)),
    )


def encode_pointing_command(
    sim_time_s: float, frame: int, seq: int, mode_id: int, params: Sequence[float] = ()
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/PointingCommand`` for tests; bsk_link sends the real ones."""
    lib = _lib()
    obj = entry("BSK_LINK/PointingCommand")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["Seq"] = seq
    obj["ModeId"] = mode_id
    obj["ParamCount"] = len(params)
    for index, value in enumerate(params):
        obj["Params"][index] = float(value)
    return lib.PackedObject(obj)


def encode_torque_command(
    sim_time_s: float, torque_sum_b: tuple[float, float, float], frame: int
) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/TorqueCommand`` (what the FSW sends)."""
    lib = _lib()
    obj = entry("BSK_LINK/TorqueCommand")()
    obj["SimTimeS"] = sim_time_s
    for index, value in enumerate(torque_sum_b):
        obj["TorqueSumB"][index] = value
    obj["Frame"] = frame
    return lib.PackedObject(obj)


def decode_torque_command(payload: bytes) -> TorqueCommand:
    """Decode the body of a ``BSK_LINK/TorqueCommand`` frame."""
    lib = _lib()
    obj = entry("BSK_LINK/TorqueCommand")(lib.PackedObject(payload))
    return TorqueCommand(
        sim_time_s=obj["SimTimeS"](),
        torque_sum_b=tuple(obj["TorqueSumB"][i]() for i in range(3)),
        frame=obj["Frame"](),
    )


def decode_step_ack(payload: bytes) -> StepAck:
    """Decode the body of a ``BSK_LINK/StepAck`` frame (fcs -> sim barrier)."""
    lib = _lib()
    obj = entry("BSK_LINK/StepAck")(lib.PackedObject(payload))
    return StepAck(
        sim_time_s=obj["SimTimeS"](),
        frame=obj["Frame"](),
        mode=obj["Mode"](),
        torques_issued=obj["TorquesIssued"](),
    )


def encode_step_ack(sim_time_s: float, frame: int, mode: int, torques_issued: int) -> Any:  # noqa: ANN401 - stub-less C extension
    """Build a packed ``BSK_LINK/StepAck`` (``<dQb3xI``; for tests, ``fcs`` sends the real ones)."""
    lib = _lib()
    obj = entry("BSK_LINK/StepAck")()
    obj["SimTimeS"] = sim_time_s
    obj["Frame"] = frame
    obj["Mode"] = mode
    obj["TorquesIssued"] = torques_issued
    return lib.PackedObject(obj)
