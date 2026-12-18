"""hohmann_ats.py — stored Hohmann transfer acceptance, run from COSMOS Script Runner.

Same mission as sim/hohmann_ats.py, driven entirely through COSMOS: the plan and
ATS image are computed here, uploaded by CFDP, loaded and started over SAT_HOHMANN_INT,
and checked from telemetry (TRUTH_HOHMANN + SAT_HOHMANN). After START_ATS no further
commands are sent.

Preconditions: the hohmann scenario running unpaced (python -m control up hohmann
--unpaced --until-stopped) and COSMOS with SAT_HOHMANN_INT and CFDP_HOHMANN_INT connected.
The mission is ~3,320 sim seconds, about 30 wall minutes.

HOHMANN_SOURCE=truth (default) checks against the truth stream; =bus checks
against spacecraft telemetry only (GNSS for orbit, BSK_LINK_FUEL_STATE_TLM, FCS
HK). Applied impulse has no telemetry point, so in bus mode it is only reported.
"""

import math
import os
import struct
import time

from openc3.api import cmd, connect_interface, get_tlm_values, tlm
from openc3.script import wait  # Script Runner wait (Go skips it)
from openc3.utilities.bucket import Bucket

try:  # the CFDP plugin client, available when the plugin is installed
    from cfdp import cfdp_put
except ImportError:
    cfdp_put = None  # checked before upload in step 1

# ---------------------------------------------------------------- plan ----
MU = 398600.4415e9  # m^3/s^2, Basilisk's Earth value
G0 = 9.80665
ISP_S = 100.0  # s, thruster Isp in the hohmann scenario
BUS_KG = 150.0  # kg - sim/scenarios/hohmann.toml [spacecraft.hub]
TANK_KG = 5.5
R_PARK = 7.0e6  # m, initial position [7.0e6, 0, 0]
V1 = 7546.1  # m/s, initial velocity [0, V1, 0], circular to 0.05 m/s
V_CIRC = math.sqrt(MU / R_PARK)
APOAPSIS_EXPECT_M = 7042659.0  # reference apoapsis from the closed-loop run
BURN1_N, BURN1_S = 50.0, 36.0  # prograde at T1: raises apoapsis ~42.7 km
BURN2_N, BURN2_S = 50.0, 34.0  # at apoapsis: circularizes (-Y is prograde there)
BURN3_N, BURN3_S = 50.0, 240.0  # needs ~12.2 kg with ~1.9 kg left: runs the tank dry
T1 = 240  # body +Y stays near prograde through the first orbit (0.0615 deg/s drift)
COAST_TO_ASK_S = 280  # T2 -> T3: confirm the circular orbit before burn 3
FLIP_TOLERANCE_S = 60.0
FALL_FRAMES, FALL_DROP_M = 15, 10.0  # apoapsis confirmed after radius stays 10 m below max
APO_TOL = 0.01  # 1% against both the reference and the plan
PROGRADE = (0.0, 1.0, 0.0)
APOAPSIS_AXIS = (0.0, -1.0, 0.0)

# Table commands use the per-FC packets codegen generates: CFE_TBL_LOAD,
# CFE_TBL_VALIDATE, CFE_TBL_ACTIVATE, SC_START_ATS.
ATS_FILE = "sc_ats_hohmann.tbl"  # 18 chars; the onboard limit is 19
ATS_NAME = "SC.ATS_TBL1"
CF_ENTITY = 25  # every CF is entity 25; the engine picks the vehicle


def say(msg: str) -> None:
    """Print one flushed line to the Script Runner log."""
    print(msg, flush=True)


def cfs_checksum(packet_without_byte_7: bytes) -> int:
    """Return the cFE command checksum: 0xFF XOR every byte (cfe_msg_sechdr_checksum.c)."""
    fold = 0xFF
    for b in packet_without_byte_7:
        fold ^= b
    return fold


def build_raw(msgid: int, fc: int, payload: bytes = b"", seq: int = 0) -> bytes:
    """Build one cFS command image: header, function code, checksum, payload."""
    body = bytearray([fc, 0]) + payload
    head = (
        msgid.to_bytes(2, "big")
        + (0x4000 | seq).to_bytes(2, "big")
        + (len(body) - 1).to_bytes(2, "big")
    )
    pkt = bytearray(head) + body
    pkt[7] = cfs_checksum(bytes(pkt[:7]) + bytes(pkt[8:]))
    return bytes(pkt)


def cfs_folds_to_zero(image: bytes) -> bool:
    """True when the image's 0xFF XOR checksum folds to 0."""
    f = 0xFF
    for b in image:
        f ^= b
    return f == 0


def burn_wire(
    force_n: float, duration_s: float, axis: tuple[float, float, float], msgid: int
) -> bytes:
    """Build one FCS_BURN command image for an ATS entry (not sent directly)."""
    return build_raw(msgid, 0, struct.pack("<5d", force_n, duration_s, *axis))


def prop_arm_wire(msgid: int) -> bytes:
    """Build FCS_CMD PropArmCmd (FC 8) for an ATS entry: arms the latch valve for one BURN."""
    return build_raw(msgid, 8)


def compose_ats(
    entries: list[tuple[int, bytes]],
    description: str = "orrery stored Hohmann, flown by Script Runner",
) -> bytes:
    """Build the CFE table image, byte-identical to sim/ats_compose.py's output."""
    body = bytearray()
    for num, (time_s, packet) in enumerate(entries, start=1):
        assert len(packet) >= 8 and len(packet) % 4 == 0, f"entry {num}: not a word-aligned image"
        assert cfs_folds_to_zero(packet), f"entry {num} fails the cFE fold; nothing ships"
        body += struct.pack("<4H", 0, num, time_s >> 16, time_s & 0xFFFF)
        body += packet + b"\x00" * (-len(packet) % 4)
    buff = 8000 * 2  # SC_ATS_BUFF_SIZE in uint16s: 16,000 B body, 16,116 B total
    assert len(body) <= buff - 8, "sequence leaves no room for the terminating entry"
    body += b"\x00" * (buff - len(body))
    head = struct.pack(">8I", 0x63464531, 8, 64, 66, 1, 0, 0, 0)  # cFE1, TBL, hdr, SCID 'B'
    head += description.encode()[:32].ljust(32, b"\x00")
    assert len(head) == 64
    tbl = struct.pack(">3I", 0, 0, buff) + ATS_NAME.encode().ljust(40, b"\x00")
    return head + tbl + body


def plan() -> dict[str, float]:
    """Compute the transfer: dv1 from the burn and fuel, the ellipse from vis-viva."""
    m0 = BUS_KG + TANK_KG
    dv1 = ISP_S * G0 * math.log(m0 / (m0 - BURN1_N * BURN1_S / (ISP_S * G0)))
    v_p = V_CIRC + dv1
    a_t = 1.0 / (2.0 / R_PARK - v_p * v_p / MU)  # vis-viva for the transfer ellipse
    e_t = 1.0 - R_PARK / a_t  # the burn point is periapsis
    t_coast = math.pi * math.sqrt(a_t**3 / MU)  # periapsis to apoapsis
    return {"dv1": dv1, "r_a": a_t * (1.0 + e_t), "t2": round(T1 + t_coast)}


TRUTH_FIELDS = (
    "SIM_TIME_S",
    "FUEL_SPENT_KG",
    "FUEL_REMAINING_KG",
    "FUEL_TICKS_STARVED",
    "FUEL_TICKS_THROTTLED",
    "BURN_ID",
    "BURN_IMPULSE_APPLIED_NS",
    "R_BN_N_0",
    "R_BN_N_1",
    "R_BN_N_2",
    "V_BN_N_0",
    "V_BN_N_1",
    "V_BN_N_2",
)


def tv() -> dict[str, float]:
    """Return one consistent truth snapshot {field: value} from a single get_tlm_values call."""
    rows = get_tlm_values([f"TRUTH_HOHMANN__TRUTH_STATE_TLM__{f}__CONVERTED" for f in TRUTH_FIELDS])
    return {f: value for f, (value, _t) in zip(TRUTH_FIELDS, rows, strict=True)}


# ----------------------------------------------------------------- check source ----
# Bus mode: TRUTH_FIELDS key -> (SAT packet, item). r/v come from GNSS (15 m /
# 0.01 m/s), BURN_ID from FCS LAST_BURN_ID. BURN_IMPULSE_APPLIED_NS has no
# telemetry point and is NaN in bus mode.
SOURCE = os.environ.get("HOHMANN_SOURCE", "truth").strip().lower()

BUS_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("SIM_TIME_S", "BSK_LINK_NAV_STATE_TLM", "SIM_TIME_S"),
    ("FUEL_SPENT_KG", "BSK_LINK_FUEL_STATE_TLM", "FUEL_SPENT_KG"),
    ("FUEL_REMAINING_KG", "BSK_LINK_FUEL_STATE_TLM", "FUEL_REMAINING_KG"),
    ("FUEL_TICKS_STARVED", "BSK_LINK_FUEL_STATE_TLM", "TICKS_STARVED"),
    ("FUEL_TICKS_THROTTLED", "BSK_LINK_FUEL_STATE_TLM", "TICKS_THROTTLED"),
    ("BURN_ID", "FCS_HK_TLM", "LAST_BURN_ID"),
    ("R_BN_N_0", "BSK_LINK_NAV_STATE_TLM", "RBN_N_0"),
    ("R_BN_N_1", "BSK_LINK_NAV_STATE_TLM", "RBN_N_1"),
    ("R_BN_N_2", "BSK_LINK_NAV_STATE_TLM", "RBN_N_2"),
    ("V_BN_N_0", "BSK_LINK_NAV_STATE_TLM", "VBN_N_0"),
    ("V_BN_N_1", "BSK_LINK_NAV_STATE_TLM", "VBN_N_1"),
    ("V_BN_N_2", "BSK_LINK_NAV_STATE_TLM", "VBN_N_2"),
)


def bf() -> dict[str, float]:
    """Return one telemetry snapshot keyed like the truth frame, from a single call."""
    names: list[str | None] = [
        f"SAT_HOHMANN__{pkt}__{item}__CONVERTED" for _k, pkt, item in BUS_FIELDS
    ]
    rows = get_tlm_values(names)
    out = {k: value for (k, _p, _i), (value, _t) in zip(BUS_FIELDS, rows, strict=True)}
    missing = [k for k, value in out.items() if value is None]
    if missing:
        raise RuntimeError(f"bus results demand every row (none streamed for {missing})")
    out["BURN_IMPULSE_APPLIED_NS"] = float("nan")  # truth only
    return out


def frame() -> dict[str, float]:
    """Return one snapshot from the selected source; keys are the same either way."""
    return bf() if SOURCE == "bus" else tv()


def hk(packet: str, field: str) -> float:
    """Return one SAT_HOHMANN housekeeping item."""
    return tlm(f"SAT_HOHMANN {packet} {field}")


def tbl_hk() -> dict[str, float | str]:
    """Return CFE_TBL housekeeping from a single get_tlm_values call.

    Validation results are read from persistent HK fields, not EVS messages,
    which are too frequent to sample reliably.
    """
    fields = (
        "VALIDATION_COUNTER",
        "LAST_VAL_TABLE_NAME",
        "LAST_VAL_STATUS",
        "SUCCESS_VAL_COUNTER",
        "FAILED_VAL_COUNTER",
        "COMMAND_ERROR_COUNTER",
    )
    names: list[str | None] = [f"SAT_HOHMANN__CFE_TBL_HK_TLM__{f}__CONVERTED" for f in fields]
    return {f: v for f, (v, _t) in zip(fields, get_tlm_values(names), strict=True)}


# ------------------------------------------------------------------ fly ----
# Report the check source first; an invalid value fails rather than defaulting.
assert SOURCE in ("truth", "bus"), f"HOHMANN_SOURCE must be 'truth' or 'bus', not {SOURCE!r}"
say(
    f"result source: {SOURCE} "
    + ("(OPERATOR VISIBLE BYTES ONLY)" if SOURCE == "bus" else "(ground stream)")
)

# Refuse to run unless this is the hohmann scenario near its initial state.
guard = frame()
r_now = math.sqrt(sum(guard[k] ** 2 for k in ("R_BN_N_0", "R_BN_N_1", "R_BN_N_2")))
v_now = math.sqrt(sum(guard[k] ** 2 for k in ("V_BN_N_0", "V_BN_N_1", "V_BN_N_2")))
birth_ok = (
    abs(r_now - R_PARK) / R_PARK < 0.02 and abs(v_now - V1) < 50.0 and guard["SIM_TIME_S"] < 300.0
)
assert birth_ok, (
    f"this is not the hohmann sim at birth (r={r_now:.0f}, v={v_now:.1f}, "
    f"t={guard['SIM_TIME_S']:.0f}); refusing to burn anyone else's tank"
)
assert abs(V1 - V_CIRC) <= 0.1, "the plan's coast arithmetic assumes an impulse at periapsis"
assert cfdp_put is not None, "the CFDP plugin is not installed: no upload, no mission"

pl = plan()
T2 = int(pl["t2"])  # already an int; cast for the type checker
T3 = T2 + COAST_TO_ASK_S
say(
    f"ground plan: dv1 {pl['dv1']:.3f} m/s buys apoapsis {pl['r_a']:.0f} m "
    f"(era measured {APOAPSIS_EXPECT_M:.0f}); tags T1={T1} T2={T2} T3={T3} (absolute sim seconds)"
)

# 1. Compose the ATS image, stage it in the bucket, and upload it by CFDP.
msgid_burn = 6359  # FCS_BURN PKTID (MsgId 0x18D7), as in the generated defs
msgid_fcs = 6344  # FCS_CMD PKTID (MsgId 0x18C8); each burn is armed at its own tag
image = compose_ats(
    [
        (T1, prop_arm_wire(msgid_fcs)),
        (T1, burn_wire(BURN1_N, BURN1_S, PROGRADE, msgid_burn)),
        (T2, prop_arm_wire(msgid_fcs)),
        (T2, burn_wire(BURN2_N, BURN2_S, APOAPSIS_AXIS, msgid_burn)),
        (T3, prop_arm_wire(msgid_fcs)),
        (T3, burn_wire(BURN3_N, BURN3_S, PROGRADE, msgid_burn)),
    ]
)
assert len(image) == 16116, f"image is {len(image)} B, the ATS contract says 16116"

# The CFDP plugin reads PUT sources from DEFAULT/targets_modified/CFDP/tmp in the
# config bucket (plugin.txt root_path), which Script Runner may write.
Bucket.get_client().put_object("config", f"DEFAULT/targets_modified/CFDP/tmp/{ATS_FILE}", image)
say(f"staged config:DEFAULT/targets_modified/CFDP/tmp/{ATS_FILE} ({len(image)} B)")
connect_interface("CFDP_HOHMANN_INT")  # idempotent
txn, indication = cfdp_put(
    destination_entity_id=CF_ENTITY,
    # Bare file name: resolved against the staging root; a path uploads an empty file.
    source_file_name=ATS_FILE,
    destination_file_name=f"/cf/{ATS_FILE}",
    transmission_mode="ACKNOWLEDGED",
    timeout=180,
    microservice_name="CFDP_HOHMANN",
    prefix="/cfdp-hohmann",
    port=2910,
)
fin = indication or {}
flat = {k: v for k, v in (fin.get("indication") or fin).items()} if isinstance(fin, dict) else {}
say(f"cfdp: txn {txn}; file_status={flat.get('file_status')} delivery={flat.get('delivery_code')}")
assert flat.get("file_status") in ("FILESTORE_SUCCESS", None), (
    f"the spacecraft refused the file: {flat}"
)

# 2. Load, validate and activate the ATS table.
connect_interface("SAT_HOHMANN_INT")  # idempotent
tbl0 = tbl_hk()
for attempt in range(3):
    base_v = float(tbl0["VALIDATION_COUNTER"])
    r = cmd("SAT_HOHMANN", "CFE_TBL_LOAD", {"LOAD_FILENAME": f"/cf/{ATS_FILE}"})
    wait(3)
    cmd("SAT_HOHMANN", "CFE_TBL_VALIDATE", {"ACTIVE_TABLE_FLAG": 0, "TABLE_NAME": ATS_NAME})
    # Read the result from CFE_TBL HK: VALIDATION_COUNTER, LAST_VAL_TABLE_NAME, LAST_VAL_STATUS.
    due, result = time.monotonic() + 30, None
    while time.monotonic() < due:
        tbl0 = tbl_hk()
        moved = float(tbl0["VALIDATION_COUNTER"]) > base_v
        named = str(tbl0["LAST_VAL_TABLE_NAME"] or "").strip("\x00 ") == ATS_NAME
        if moved and named:
            status = int(tbl0["LAST_VAL_STATUS"])
            result = "ok" if status == 0 else f"status={status:#x}"
            break
        wait(0.5)
    if result == "ok":
        break
    say(
        f"validate refused (attempt {attempt + 1}, {result or 'timeout'}, load rc={r}): "
        "aborting the refused buffer, reloading"
    )
    # A refused validation leaves the load pending; abort it before reloading.
    cmd("SAT_HOHMANN", "CFE_TBL_ABORT_LOAD", {"TABLE_NAME": ATS_NAME})
else:
    raise RuntimeError(f"SC never validated the ATS image (tbl hk={tbl0})")
cmd("SAT_HOHMANN", "CFE_TBL_ACTIVATE", {"TABLE_NAME": ATS_NAME})
wait(2)
if tbl_hk()["COMMAND_ERROR_COUNTER"] != tbl0["COMMAND_ERROR_COUNTER"]:
    raise RuntimeError("CFE_TBL error counter moved during the ceremony")
say(f"ceremony: loaded, validated ({ATS_NAME} status=0), activated")

# 3. Start the ATS; no further commands are sent.
cmd("SAT_HOHMANN", "SC_START_ATS", {"ATS_NUM": 1})
started = time.monotonic()
while time.monotonic() - started < 90:
    if hk("SC_HK_TLM", "CURR_ATS_ID") == 1:
        break
    wait(0.5)
else:
    raise RuntimeError("SC never took the ATS")
say(f"START_ATS away at sim t~{frame()['SIM_TIME_S']:.0f}; the ground is now a monitor")

# 4. Sample telemetry until the mission ends.
fails: list[str] = []


def require(cond: bool, result: str) -> None:
    """Print a check result; record it as a failure when false."""
    say(result if cond else f"FAIL: {result}")
    if not cond:
        fails.append(result)


def orbit(r: list[float], v: list[float]) -> tuple[float, float]:
    """Return (radius, eccentricity) of a state vector."""
    rm = math.sqrt(sum(x * x for x in r))
    vm = math.sqrt(sum(x * x for x in v))
    h = [r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0]]
    hm = math.sqrt(sum(x * x for x in h))
    energy = vm * vm / 2 - MU / rm
    e = math.sqrt(max(0.0, 1 + 2 * energy * hm * hm / (MU * MU)))
    return rm, e


r_max = 0.0
below = 0
t_flip: float | None = None
e_after = 0.0
coast_rs: list[float] = []
coast_es: list[float] = []
fuel_t1: float | None = None
fuel_t2: float | None = None
prev_spent: float | None = None
last_t: float | None = None
samples = 0
due_wall = time.monotonic() + 2400
while True:
    vals = frame()
    t, spent = vals["SIM_TIME_S"], vals["FUEL_SPENT_KG"]
    if last_t is not None and t < last_t:
        raise RuntimeError(
            f"result stream went backwards: {last_t} then {t} (spacecraft restarted?)"
        )
    last_t = t
    samples += 1
    r = [vals["R_BN_N_0"], vals["R_BN_N_1"], vals["R_BN_N_2"]]
    v = [vals["V_BN_N_0"], vals["V_BN_N_1"], vals["V_BN_N_2"]]
    rm, ecc = orbit(r, v)
    if T1 + 10 <= t <= T1 + 150:
        e_after = max(e_after, ecc)  # transfer ellipse after burn 1
    if T2 + 40 <= t <= T3 - 40:
        coast_rs.append(rm)
        coast_es.append(ecc)
    if prev_spent is not None and spent > prev_spent + 1e-9:
        if fuel_t1 is None:
            fuel_t1 = t
        elif fuel_t2 is None and t > T1 + 600:
            fuel_t2 = t
    prev_spent = spent
    if t > T1 and t_flip is None:
        if rm > r_max:
            r_max, below = rm, 0
        elif r_max - rm >= FALL_DROP_M:
            below += 1
            if below >= FALL_FRAMES:
                t_flip = t
        else:
            below = 0
    if samples % 300 == 0:
        say(f"  monitor: sim t={t:.0f} r={rm:.0f} e={ecc:.2e} fuel={vals['FUEL_REMAINING_KG']:.3f}")
    if t >= T3 + 300 or time.monotonic() > due_wall:
        # Outlast burn 3 (240 s commanded) so the end-state checks see it finished.
        break
    wait(0.2)

# 5. Checks: burns and fuel from telemetry, apoapsis from the orbit.
say(f"measured apoapsis {r_max:.0f} m | plan {pl['r_a']:.0f} | era {APOAPSIS_EXPECT_M:.0f}")
off_plan = abs(r_max - pl["r_a"])
off_era = abs(r_max - APOAPSIS_EXPECT_M)
require(
    off_plan / pl["r_a"] < APO_TOL,
    f"apoapsis within 1% of the GROUND PLAN ({off_plan:.0f} m off)",
)
require(
    off_era / APOAPSIS_EXPECT_M < APO_TOL,
    f"apoapsis within 1% of the ERA MEASUREMENT ({off_era:.0f} m off)",
)
require(
    t_flip is not None and abs(t_flip - T2) <= FLIP_TOLERANCE_S,
    f"fall confirmed near the tag: t={t_flip} vs T2={T2}",
)
# Burn 1 allows 10 s of latency; burn 2 allows 5 s.
require(
    fuel_t1 is not None and abs(fuel_t1 - T1) <= 10,
    f"burn 1 fired on its tag: fuel moved at t={fuel_t1} (T1={T1})",
)
require(
    fuel_t2 is not None and abs(fuel_t2 - T2) <= 5,
    f"burn 2 fired on its tag: fuel moved at t={fuel_t2} (T2={T2})",
)
# The check is the < 200 m hold; the 25-sample floor only ensures enough coverage.
hold = max(coast_rs) - min(coast_rs) if coast_rs else float("inf")
require(
    len(coast_rs) > 25 and hold < 200,
    f"confirmation coast held r to {hold:.0f} m for {len(coast_rs)} samples",
)
require(
    max(coast_es) < 3e-4 and e_after > 5e-4,
    f"eccentricity collapsed with nobody deciding: {e_after:.2e} -> {max(coast_es):.2e}",
)
end = frame()
fcs = {k: hk("FCS_HK_TLM", k) for k in ("BURN_STATE", "BURN_IMPULSE_REPORTED")}
burn_src = " (the spacecraft's own claim row)" if SOURCE == "bus" else ""
require(end["BURN_ID"] == 3.0, f"the third leg flew: BurnId={end['BURN_ID']}{burn_src}")
require(
    fcs["BURN_STATE"] == 0,
    f"the burn window is closed at the end: burn_state={fcs['BURN_STATE']}",
)
require(
    end["FUEL_REMAINING_KG"] < 0.01,
    f"the tank gave everything: {end['FUEL_REMAINING_KG']:.3f} kg left",
)
if SOURCE == "bus":
    # Bus mode checks claimed impulse and fuel; applied impulse is reported from truth, not checked.
    quote = tv()
    require(
        fcs["BURN_IMPULSE_REPORTED"] >= 15000
        and end["FUEL_TICKS_STARVED"] > 150
        and end["FUEL_TICKS_THROTTLED"] > 0,
        f"check stands on downlink bytes alone: {fcs['BURN_IMPULSE_REPORTED']:.0f} N s reported, "
        f"{end['FUEL_TICKS_STARVED']:.0f} starved / {end['FUEL_TICKS_THROTTLED']:.0f} throttled "
        f"(applied {quote['BURN_IMPULSE_APPLIED_NS']:.0f} N s QUOTED from the bench, "
        f"not provable from the bus)",
    )
    # Fuel in telemetry must equal truth exactly; any difference is a sampling bug.
    d_spent = abs(quote["FUEL_SPENT_KG"] - end["FUEL_SPENT_KG"])
    require(
        d_spent == 0.0 and quote["FUEL_REMAINING_KG"] == end["FUEL_REMAINING_KG"],
        f"two wires, one log: bus {end['FUEL_SPENT_KG']:.6f} kg spent vs truth "
        f"{quote['FUEL_SPENT_KG']:.6f} (delta {d_spent:.1e})",
    )
else:
    require(
        fcs["BURN_IMPULSE_REPORTED"] >= 15000 > end["BURN_IMPULSE_APPLIED_NS"],
        f"check stands: {fcs['BURN_IMPULSE_REPORTED']:.0f} N s reported, "
        f"{end['BURN_IMPULSE_APPLIED_NS']:.0f} applied, "
        f"{end['FUEL_TICKS_STARVED']} starved / {end['FUEL_TICKS_THROTTLED']} throttled",
    )

if fails:
    say(f"HOHMANN ATS CHECK FAILED - {len(fails)} result(s) above")
    raise RuntimeError("; ".join(fails))
say(
    "HOHMANN ATS CHECK PASSED - a ground-computed transfer flew as ONE stored ATS, "
    "commanded to the last byte by COSMOS and judged by the orbit"
)
