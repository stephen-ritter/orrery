#!/usr/bin/env python3
"""Check a freshly built EdsLib database: link frames must be plain C struct bytes.

Frames defined in ``cfs_mission/mission/orrery_defs/eds/bsk_link.xml`` are read by
FSW C structs with no conversion in ``bsk_link``. Run after ``edslink/build.sh``:

    uv run python edslink/verify.py

The dist directory must be on ``LD_LIBRARY_PATH`` for ``dlopen("<name>_eds_db.so")``;
build.sh sets it.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path
from typing import Any

DIST = Path(__file__).resolve().parent / "dist"

# container name -> (struct format, values to write)
CASES: dict[str, tuple[str, dict[str, tuple[float, ...] | float | int]]] = {
    "SensorFrame": ("<4dQ", {"SimTimeS": 1.5, "OmegaBnB": (-0.01, 0.02, -0.03), "Frame": 42}),
    "TorqueCommand": (
        "<4dQ",
        {"SimTimeS": 2.25, "TorqueSumB": (0.001, -0.002, 0.003), "Frame": 7},
    ),
    # Lockstep ack: the 3 pad bytes after Mode are the EDS PaddingEntry.
    "StepAck": (
        "<dQb3xI",
        {"SimTimeS": 4.5, "Frame": 9, "Mode": 1, "TorquesIssued": 7},
    ),
    # Wheel and instrument readings; 160 B, matching orrery_bus_msg.h.
    "OnboardState": (
        "<dQQ17d",
        {
            "SimTimeS": 5.5,
            "Frame": 11,
            "WheelCount": 4,
            "WheelSpeeds": (123.5, -60.25, 0.5, 7.0, 0.0, 0.0),
            "StQuatBn": (0.99, 0.01, -0.02, 0.03),
            "CssCos": (0.8, 0.1, 0.0, 0.5),
            "MagB": (-2.6e-5, 5e-6, 1.1e-5),
        },
    ),
    # GNSS position and velocity; 64 B, matching orrery_bus_msg.h.
    "NavState": (
        "<dQ6d",
        {
            "SimTimeS": 6.5,
            "Frame": 13,
            "RBnN": (7.0e6, -2.0e5, 1.0e3),
            "VBnN": (-0.3, 7.1, 0.2),
        },
    ),
    # Fuel state; 48 B, matching orrery_bus_msg.h. Tick counts are float64 so NaN is representable.
    "FuelState": (
        "<dQ4d",
        {
            "SimTimeS": 6.75,
            "Frame": 14,
            "FuelRemainingKg": 0.049_999_997,
            "FuelSpentKg": 3e-9,
            "TicksStarved": 3.0,
            "TicksThrottled": 2.0,
        },
    ),
    # Ground contact state on the truth stream; 96 B. Every field is 8 bytes.
    "ContactState": (
        "<dQQdd" + "ddddQdd",
        {
            "SimTimeS": 612.5,
            "Frame": 612,
            "Visible": 1,
            "BestElevationDeg": 34.5,
            "SlantRangeKm": 700.25,
            "CnrDb": 31.5,
            "MarginDb": 11.5,
            "RxPowerDbw": -92.75,
            "FsplDb": 188.25,
            "DarkCode": 0,
            "DownlinkRateBps": 64000.0,
            "LightTimeS": 1.28125,
        },
    ),
    # Transponder state; 48 B, matching orrery_bus_msg.h. Every field is 8 bytes.
    "TransponderState": (
        "<dQQQdQ",
        {
            "SimTimeS": 612.5,
            "Frame": 612,
            "CarrierLock": 1,
            "ReceiverState": 2,
            "CnrEstDb": 31.25,
            "LockCount": 3,
        },
    ),
    # Link emulator state on the truth stream; 152 B. Every field is 8 bytes.
    "LinkState": (
        "<QQQQdQQQQQdQQddQQdQ",
        {
            "Mode": 3,
            "Access": 1,
            "UplinkOpen": 0,
            "DownlinkOpen": 1,
            "ResultSimTimeS": 612.5,
            "RowsSeen": 612,
            "UplinkPassed": 4,
            "UplinkDropped": 2,
            "DownlinkPassed": 900,
            "DownlinkDropped": 15,
            "DownlinkRateBps": 4000.0,
            "TxQueuedBytes": 2048,
            "RateDropped": 7,
            "DownlinkUtilisation": 0.75,
            "DelayS": 1.25,
            "UplinkInFlight": 2,
            "DownlinkInFlight": 40,
            "UplinkDueS": 614.0,
            "UplinkUnconfirmed": 1,
        },
    ),
    # Power state; 56 B, matching orrery_bus_msg.h. Loads are negative per Basilisk's convention.
    "PowerState": (
        "<dQ" + "dddddd",
        {
            "SimTimeS": 913.25,
            "Frame": 913,
            "BatteryLevelFrac": 0.62,
            "NetPowerW": 143.5,
            "ArrayW": 160.75,
            "HousekeepingW": -12.0,
            "WheelsW": -5.25,
            "DevicesW": -18.5,
        },
    ),
    # Star tracker quaternion, scalar first; 48 B per the registry row.
    "AttitudeState": (
        "<dQ4d",
        {
            "SimTimeS": 7.5,
            "Frame": 15,
            "StqBn": (0.9998, 0.01, -0.02, 0.03),
        },
    ),
    # Equipment manifest: installed-type mask, registry digest, and four uint32
    # instance slots (bit n is id n+1). The digest value here is a placeholder.
    "EquipmentManifest": (
        "<dQII4IQ",
        {
            "SimTimeS": 8.5,
            "Frame": 17,
            "DeclaredBits": 0x5,
            "RegistryHash": 0xDEADBEEF,
            "DeclaredIds0": 0x1,
            "DeclaredIds1": 0x0,
            "DeclaredIds2": 0x0,
            "DeclaredIds3": 0x0,
            "DeclaredTypes": 0x2A,
        },
    ),
    # Equipment report from bsk_link's BskEquipmentState_Payload_t (52 B); u8 status + 3 pad bytes.
    "EquipmentState": (
        "<dQB3x6IQ",
        {
            "SimTimeS": 9.5,
            "Frame": 19,
            "Result": 1,
            "DeclaredBits": 0x27,
            "StreamedBits": 0x27,
            "SilentBits": 0x0,
            "DeniedBits": 0x0,
            "BuiltHash": 0x12345678,
            "WorldHash": 0x12345678,
            "DeclaredTypes": 0x2A,
        },
    ),
    # Camera state written by the simulation and read by the cam app's C struct; 64 B.
    "CamState": (
        "<dQQQdQQQ",
        {
            "SimTimeS": 9.5,
            "Frame": 19,
            "CameraId": 1,
            "Shutter": 1,
            "RenderRateS": 2.0,
            "Captured": 3,
            "FramesRecorded": 1,
            "Snapshots": 2,
        },
    ),
    # Camera storage written by bsk_link's C struct; 96 B, matching orrery_bus_msg.h.
    "CamStorage": (
        "<dQQQQIIQQQQQBBBBBBBB",
        {
            "SimTimeS": 10.5,
            "Frame": 21,
            "FilesStored": 4,
            "BytesStored": 8192,
            "CapacityBytes": 67108864,
            "CapacityFiles": 512,
            "FilesNow": 4,
            "UsedBytes": 8192,
            "Generation": 5,
            "FilesEvicted": 0,
            "CapturesLost": 1,
            "TransfersAcked": 2,
            "State": 1,
            "Pad": (0, 0, 0, 0, 0, 0, 0),
        },
    ),
    "TruthState": (
        "<22d",
        {
            "SimTimeS": 3.5,
            "r_BN_N": (7e6, -2e5, 1e3),
            "v_BN_N": (-0.3, 7.1, 0.2),
            "sigma_BN": (0.01, -0.02, 0.03, 0.999),
            "omega_BN_B": (0.004, -0.005, 0.006),
            "BurnImpulseAppliedNs": 120.5,
            "BurnTicksApplied": 40,
            "BurnTicksSaturated": 1,
            "BurnId": 7,
            "FuelRemainingKg": 0.041,
            "FuelSpentKg": 0.009,
            "FuelTicksStarved": 2,
            "FuelTicksThrottled": 5,
        },
    ),
    # Thermometer reading for one gauge.
    "ThermalState": (
        "<dQQd",
        {
            "SimTimeS": 61.75,
            "Frame": 61,
            "GaugeId": 1,
            "Temp_C": 18.4,
        },
    ),
    # Hinge angle and rate for one joint.
    "HingeState": (
        "<dQQdd",
        {
            "SimTimeS": 61.75,
            "Frame": 61,
            "HingeId": 1,
            "Angle_deg": 10.0,
            "AngleRate_dps": -2.24,
        },
    ),
    # Downlink buffer state; RemovalPolicy says how the cumulative counters are interpreted.
    "DownlinkState": (
        "<dQQQQddddd",
        {
            "SimTimeS": 61.75,
            "Frame": 61,
            "DownlinkId": 1,
            "LinkActive": 1,
            "RemovalPolicy": 1,
            "BitRateRequestBps": 1.0e6,
            "DeliveredDataRateBps": 1.0e6,
            "QueuedBits": 1.998e6,
            "CumulativeDeliveredBits": 2.0e3,
            "CumulativeRemovedBits": 2.0e3,
        },
    ),
    # Effector ownership and command counts; owner 0 means not installed.
    "AuthorityState": (
        "<d14Q",
        {
            "SimTimeS": 61.75,
            "Frame": 61,
            "WheelsOwner": 1,
            "NozzlesOwner": 0,
            "WheelsAsks": 2,
            "WheelsHonoured": 1,
            "WheelsRefused": 1,
            "NozzlesAsks": 0,
            "NozzlesHonoured": 0,
            "NozzlesRefused": 0,
            "TorquersOwner": 2,
            "TorquersAsks": 1,
            "TorquersHonoured": 1,
            "TorquersRefused": 0,
            "RefusedNoEffector": 3,
        },
    ),
    # One tick of magnetorquer dipoles: three rods of six slots.
    "DipoleCommand": (
        "<dQQ6d",
        {
            "SimTimeS": 40.5,
            "Frame": 81,
            "RodCount": 3,
            "Dipoles": (0.5, -1.0, 0.25, 0.0, 0.0, 0.0),
        },
    ),
    # Applied dipoles; rod 1 clamped, rod 2 faulted.
    "TorquerState": (
        "<dQQQ6dQQ",
        {
            "SimTimeS": 40.5,
            "Frame": 81,
            "RodCount": 3,
            "Owner": 2,
            "Applied": (0.5, -1.0, 0.0, 0.0, 0.0, 0.0),
            "SaturatedMask": 2,
            "FaultedMask": 4,
        },
    ),
    # PDU: switches 0 and 2 on, switch 1 opened by the cutoff, switch 3 stuck.
    "PduState": (
        "<dQQQQQQQddd8dQQ",
        {
            "SimTimeS": 1200.0,
            "Frame": 1200,
            "SwitchCount": 4,
            "OnMask": 5,
            "TrippedMask": 2,
            "FaultedMask": 8,
            "Undervoltage": 1,
            "CutoffTrips": 1,
            "BusVoltageV": 6.0,
            "SocFrac": 0.0,
            "NetPowerW": -3.5,
            "SwitchCurrentA": (1.0, 0.0, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0),
            "CommandsApplied": 7,
            "CommandsRefused": 2,
        },
    ),
    # eps sheds switch 3, decided on frame 640.
    "PduCommand": (
        "<dQQQQ",
        {"SimTimeS": 640.0, "Frame": 640, "Switch": 3, "State": 0, "Source": 2},
    ),
    # Payload collecting over target 2 with partition 3 failed.
    "PayloadState": (
        "<dQQQQQddd8dQ",
        {
            "SimTimeS": 900.0,
            "Frame": 900,
            "Collecting": 1,
            "Target": 2,
            "Powered": 1,
            "FailedMask": 4,
            "DataRateBps": 8000.0,
            "StoredBits": 120000.0,
            "CapacityBits": 2.0e6,
            "PartitionBits": (40000.0, 80000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            "CommandsApplied": 5,
        },
    ),
    # Set 2 carrying a rate vector and a scalar; the remaining slots are zero.
    "ModuleTelemetry": (
        "<dQQQ32d",
        {
            "SimTimeS": 30.0,
            "Frame": 30,
            "SetId": 2,
            "ValueCount": 4,
            "Values": (0.01, -0.02, 0.03, 7.5) + (0.0,) * 28,
        },
    ),
    # A ground command for set 1: a hinge motor's reference angle, forwarded by bsk_link.
    "ModuleCommand": (
        "<dQQQ32d",
        {
            "SimTimeS": 120.0,
            "Frame": 120,
            "SetId": 1,
            "ValueCount": 1,
            "Values": (0.7854,) + (0.0,) * 31,
        },
    ),
    # The payload app frees a downlinked product's data from partition 1.
    "PayloadCommand": (
        "<dQQQd",
        {"SimTimeS": 960.0, "Frame": 960, "Action": 2, "Target": 1, "Bits": 40000.0},
    ),
    # Control mode change applied by the simulation.
    "ControlModeCommand": (
        "<dQQQ",
        {"SimTimeS": 12.5, "Frame": 41, "ControlMode": 2, "Owner": 1},
    ),
    # Pointing-mode request: mode 2 with a three-slot MRP.
    "PointingCommand": (
        "<dQQQQ6d",
        {
            "SimTimeS": 200.0,
            "Frame": 200,
            "Seq": 3,
            "ModeId": 2,
            "ParamCount": 3,
            "Params": (0.1, -0.05, 0.2, 0.0, 0.0, 0.0),
        },
    ),
    # Active mode and tracking error; LastResult 2 is a refusal.
    "GuidanceState": (
        "<dQQdddQQQQQ",
        {
            "SimTimeS": 230.0,
            "Frame": 230,
            "ActiveMode": 3,
            "TimeInModeS": 30.0,
            "AttErrorDeg": 12.5,
            "RateErrorDps": 0.25,
            "ReferenceValid": 1,
            "Saturated": 0,
            "Engaged": 1,
            "LastSeq": 4,
            "LastResult": 2,
        },
    ),
}


def _fill(obj: Any, values: dict[str, Any]) -> None:  # noqa: ANN401 - C-extension objects
    for name, value in values.items():
        if isinstance(value, tuple):
            for index, item in enumerate(value):
                obj[name][index] = item
        else:
            obj[name] = value


def main(dist: Path = DIST) -> int:
    """Encode and decode each link frame; compare with struct.pack. Returns 0 on success."""
    sys.path.insert(0, str(dist))
    # EdsLib is the C extension built by edslink/build.sh.
    import EdsLib  # ty: ignore[import-not-found]

    db = EdsLib.Database("orrery")
    failures = 0

    for container, (fmt, values) in sorted(CASES.items()):
        frame_type = db.Entry(f"BSK_LINK/{container}")
        obj = frame_type()
        _fill(obj, values)
        encoded = bytes(EdsLib.PackedObject(obj))

        scalars: list[float | int] = []
        for value in values.values():
            scalars += list(value) if isinstance(value, tuple) else [value]
        want = struct.pack(fmt, *scalars)
        if encoded != want:
            print(f"FAIL {container}: encoded {encoded.hex(' ')} != struct.pack {want.hex(' ')}")
            failures += 1
            continue

        back = frame_type(EdsLib.PackedObject(want))
        for name, value in values.items():
            if isinstance(value, tuple):
                got: Any = [back[name][i]() for i in range(len(value))]
                ok = got == list(value)
            else:
                got = back[name]()
                ok = got == value
            if not ok:
                print(f"FAIL {container}.{name}: decoded {got!r}, wrote {value!r}")
                failures += 1
        print(f"ok   {container} ({len(encoded)} B) == struct.pack({fmt!r})")

    print("EDSLINK VERIFY OK" if failures == 0 else f"EDSLINK VERIFY FAILED ({failures})")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else DIST))
