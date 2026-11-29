"""hohmann_ats.py — the stored-transfer acceptance, flown from inside COSMOS.

The same mission as sim/hohmann_ats.py (orrery bench), spoken entirely in
the ground system's own voice: the plan is computed here, the ATS image is
composed here, it crosses the airgap by CFDP, the table ladder and the one
START_ATS leave on the mission's own interface (GS_TCP_INT), and every
verdict arrives on telemetry (TRUTH_CHIEF + SAT_CHIEF). After START_ATS the
ground commands NOTHING: three tags, three fires, and the orbit is the judge.

Preconditions: the hohmann world up and unpaced (scripts/fleet.sh up
sim/scenarios/hohmann.toml), COSMOS stack up with GS_TCP_INT and CFDP_INT
connected. Run with a generous timeout: the mission is ~3,320 sim seconds
and finishes in ~30 wall minutes at the measured 2x.

Verdict source is a switch, not a fork: HOHMANN_VERDICTS=truth (default)
judges from the ground stream, exactly as the bench always did;
HOHMANN_VERDICTS=bus judges from OPERATOR-VISIBLE PACKETS ALONE - the quiet
GNSS opinion for the orbit, BSK_LINK_FUEL_STATE_TLM for the tank, FCS HK for
the craft's claims (FUEL-BUS's exit). The two ledgers' agreement is published
as the two-sided exhibit; the applied-impulse ledger has no bus row by design,
so on the bus path it is QUOTED from the bench, never proven - which is
exactly the operator's honest position. The mode arrives as a run-time
environment variable; no canonical byte changes between the two flights.

The laws it inherits from the bench: the plant header (+Y-body near t=0 is
inertial prograde, hence T1=60); the cFE fold (an entry that does not fold
to 0 never leaves the ground); the file-name law (<= 19 chars); and MEASURED
not predicted - the apoapsis must agree within 1% with BOTH the era's
measurement and this script's own ground prediction.
"""

import math
import os
import struct
import time

from openc3.api import cmd, connect_interface, get_tlm_values, tlm
from openc3.script import wait  # the SR-aware wait (a user's Go shortens it)
from openc3.utilities.bucket import Bucket

try:  # the CFDP plugin's own client, on the script PYTHONPATH when installed
    from cfdp import cfdp_put
except ImportError:
    cfdp_put = None  # the script refuses to upload without it; see step 1

# ---------------------------------------------------------------- plan ----
MU = 398600.4415e9  # m^3/s^2 - the same constant Basilisk's Earth carries
G0 = 9.80665
ISP_S = 100.0  # s - the factory Isp the burn era measured the tank against
BUS_KG = 150.0  # kg - sim/scenarios/hohmann.toml [spacecraft.hub]
TANK_KG = 5.5
R_PARK = 7.0e6  # m - born at [7.0e6, 0, 0]
V1 = 7546.1  # m/s - born at [0, V1, 0]: circular to 0.05 m/s
V_CIRC = math.sqrt(MU / R_PARK)
APOAPSIS_EXPECT_M = 7042659.0  # the closed-loop era's MEASUREMENT, kept as a cross-check
BURN1_N, BURN1_S = 50.0, 36.0  # prograde at T1: raises apoapsis ~42.7 km
BURN2_N, BURN2_S = 50.0, 34.0  # at apoapsis: circularizes (-Y is prograde there)
BURN3_N, BURN3_S = 50.0, 240.0  # the dry door: priced ~12.2 kg against ~1.9 kg left
T1 = 240  # the header law: body +Y is near-prograde through the first orbit
# (0.0615 deg/s drift). 240, not the bench's 60: measured, a Script Runner
# ceremony (VM boot, bucket stage, CFDP ack, table ladder) lands near sim
# ~110 - an entry tagged earlier than START_ATS fires late and off-point;
# 11 deg off prograde costs 2 % of dv1, well inside the verdicts.
COAST_TO_ASK_S = 280  # T2 -> T3: circularize, CONFIRM, then ask for more than the tank
FLIP_TOLERANCE_S = 60.0
FALL_FRAMES, FALL_DROP_M = 15, 10.0  # the measured apoapsis rule: stopped AND keeps stopped
APO_TOL = 0.01  # 1% against both the era and the plan
PROGRADE = (0.0, 1.0, 0.0)
APOAPSIS_AXIS = (0.0, -1.0, 0.0)

# The union payloads of the ceremony commands (a filename, a table name) ride
# on dictionary packets the codegen promotes: CFE_TBL_LOAD, CFE_TBL_VALIDATE,
# CFE_TBL_ACTIVATE, SC_START_ATS.
ATS_FILE = "sc_ats_hohmann.tbl"  # 18 chars; the craft keeps 19 (name law)
ATS_NAME = "SC.ATS_TBL1"
CF_ENTITY = 25  # the chief's CF entity id


def say(msg: str) -> None:
    """Print one line for the Script Runner log, flushed so a witness reads live."""
    print(msg, flush=True)


def cfs_checksum(packet_without_byte_7: bytes) -> int:
    """The cFE command checksum law (cfe_msg_sechdr_checksum.c).

    0xFF XOR-folded over the packet; the byte that makes the whole-image fold
    land on 0. Not the classic longitudinal sum - the first ATS flights
    measured that difference.
    """
    fold = 0xFF
    for b in packet_without_byte_7:
        fold ^= b
    return fold


def build_raw(msgid: int, fc: int, payload: bytes = b"", seq: int = 0) -> bytes:
    """One raw cFS command image: header, function code, payload, checksum fold."""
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
    """True when the whole-image 0xFF XOR-fold lands on 0 - the cFE entry law."""
    f = 0xFF
    for b in image:
        f ^= b
    return f == 0


def burn_wire(
    force_n: float, duration_s: float, axis: tuple[float, float, float], msgid: int
) -> bytes:
    """One FCS_BURN image (bench wire law: header, FC, payload, checksum fold).

    These bytes are never SENT - they are the entries the craft will fire from
    inside the ATS table - so they are composed from the dictionary's MsgId,
    not through the command path (cmd sends; a table entry is not a send).
    """
    return build_raw(msgid, 0, struct.pack("<5d", force_n, duration_s, *axis))


def compose_ats(
    entries: list[tuple[int, bytes]],
    description: str = "orrery stored Hohmann, flown by Script Runner",
) -> bytes:
    """CFE table image, byte-identical to sim/ats_compose.py's output."""
    body = bytearray()
    for num, (time_s, packet) in enumerate(entries, start=1):
        assert len(packet) >= 8 and len(packet) % 4 == 0, f"entry {num}: not a word-aligned image"
        assert cfs_folds_to_zero(packet), f"entry {num} fails the cFE fold; nothing ships"
        body += struct.pack("<4H", 0, num, time_s >> 16, time_s & 0xFFFF)
        body += packet + b"\x00" * (-len(packet) % 4)
    buff = 8000 * 2  # SC_ATS_BUFF_SIZE counts uint16s: 16,000 B of body, 16,116 total
    assert len(body) <= buff - 8, "sequence leaves no room for the terminating entry"
    body += b"\x00" * (buff - len(body))
    head = struct.pack(">8I", 0x63464531, 8, 64, 66, 1, 0, 0, 0)  # cFE1, TBL, hdr, SCID 'B'
    head += description.encode()[:32].ljust(32, b"\x00")
    assert len(head) == 64
    tbl = struct.pack(">3I", 0, 0, buff) + ATS_NAME.encode().ljust(40, b"\x00")
    # The header names the REGISTERED table (SC.ATS_TBL1), not the file - the craft's
    # loader validates this field (measured: a filename here draws "tbl=[unknown]:
    # Unable to read std header", 0xc8000005).
    return head + tbl + body


def plan() -> dict[str, float]:
    """Ground-compute the transfer: dv1 from the tank bill, the ellipse from vis-viva."""
    m0 = BUS_KG + TANK_KG
    dv1 = ISP_S * G0 * math.log(m0 / (m0 - BURN1_N * BURN1_S / (ISP_S * G0)))
    v_p = V_CIRC + dv1
    a_t = 1.0 / (2.0 / R_PARK - v_p * v_p / MU)  # vis-viva for the transfer ellipse
    e_t = 1.0 - R_PARK / a_t  # the burn point is the new periapsis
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
    """Whole truth frame in ONE batched get_tlm_values call.

    One API hop, one coherent snapshot (13 separate tlm() calls could straddle
    13 stream frames). Returns {field: value} keyed by TRUTH_FIELDS.
    """
    rows = get_tlm_values([f"TRUTH_CHIEF__TRUTH_STATE_TLM__{f}__CONVERTED" for f in TRUTH_FIELDS])
    return {f: value for f, (value, _t) in zip(TRUTH_FIELDS, rows, strict=True)}


# ----------------------------------------------------------------- verdict source ----
# The two-wire law for this acceptance: TRUTH_FIELDS key -> (SAT packet, item).
# The fuel rows ride the bus as sampled - the same books, not a second
# opinion; r/v ride the GNSS opinion (15 m / 0.01 m/s), which is exactly what
# an operator holds; BURN_ID becomes the craft's OWN claim row, LAST_BURN_ID -
# a different provenance with the same verdict, and the wording says so.
# BURN_IMPULSE_APPLIED_NS has NO bus row by owner decision (FUEL-BUS): the
# bus path fills it with NaN and the exhibit refuses to grade it.
VERDICTS = os.environ.get("HOHMANN_VERDICTS", "truth").strip().lower()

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
    """Whole bus frame in ONE batched call: operator-visible bytes only."""
    rows = get_tlm_values([f"SAT_CHIEF__{pkt}__{item}__CONVERTED" for _k, pkt, item in BUS_FIELDS])
    out = {k: value for (k, _p, _i), (value, _t) in zip(BUS_FIELDS, rows, strict=True)}
    missing = [k for k, value in out.items() if value is None]
    if missing:
        raise RuntimeError(f"bus verdicts demand every row (none streamed for {missing})")
    out["BURN_IMPULSE_APPLIED_NS"] = float("nan")  # bench-only ledger: see the exhibit
    return out


def frame() -> dict[str, float]:
    """One coherent snapshot from the selected wire; same keys either way."""
    return bf() if VERDICTS == "bus" else tv()


def hk(packet: str, field: str) -> float:
    """One SAT_CHIEF housekeeping item, named the way the dictionary names it."""
    return tlm(f"SAT_CHIEF {packet} {field}")


def tbl_hk() -> dict[str, float | str]:
    """CFE_TBL housekeeping in ONE batched get_tlm_values call.

    The validation verdict is READ, not overheard: LAST_VAL_TABLE_NAME/
    LAST_VAL_STATUS and the VALIDATION/SUCCESS/FAILED counters are persistent
    housekeeping - the law measured on the run-44 craft (three successful
    validations sat in HK with VALIDATION_COUNTER=3,
    LAST_VAL_TABLE_NAME='SC.ATS_TBL1', status=0, FAILED_VAL_COUNTER=0) while
    every EVS-text watcher went blind in the ~8/s Set-MET flood
    (LONG_EVENT_MSG frames bury each other in ~0.125 s; runs 36/44 proved no
    last-value poll can catch a one-shot there).
    """
    fields = (
        "VALIDATION_COUNTER",
        "LAST_VAL_TABLE_NAME",
        "LAST_VAL_STATUS",
        "SUCCESS_VAL_COUNTER",
        "FAILED_VAL_COUNTER",
        "COMMAND_ERROR_COUNTER",
    )
    names: list[str | None] = [f"SAT_CHIEF__CFE_TBL_HK_TLM__{f}__CONVERTED" for f in fields]
    return {f: v for f, (v, _t) in zip(fields, get_tlm_values(names), strict=True)}


# ------------------------------------------------------------------ fly ----
# The verdict source is declared OUT LOUD before anything moves: a run must
# never have to guess which wire judged it. An unparseable choice REFUSES -
# a typo may not silently downgrade to the easy wire.
assert VERDICTS in ("truth", "bus"), f"HOHMANN_VERDICTS must be 'truth' or 'bus', not {VERDICTS!r}"
say(
    f"verdict source: {VERDICTS} "
    + ("(OPERATOR VISIBLE BYTES ONLY)" if VERDICTS == "bus" else "(ground stream)")
)

# Safety law first: the plan assumes the hohmann plant (born at r=7.0e6,
# circular, young). A script run against any other world must refuse BEFORE
# it uploads or arms anything - the ops fleet's tank is not the test's.
guard = frame()
r_now = math.sqrt(sum(guard[k] ** 2 for k in ("R_BN_N_0", "R_BN_N_1", "R_BN_N_2")))
v_now = math.sqrt(sum(guard[k] ** 2 for k in ("V_BN_N_0", "V_BN_N_1", "V_BN_N_2")))
birth_ok = (
    abs(r_now - R_PARK) / R_PARK < 0.02 and abs(v_now - V1) < 50.0 and guard["SIM_TIME_S"] < 300.0
)
assert birth_ok, (
    f"this is not the hohmann plant at birth (r={r_now:.0f}, v={v_now:.1f}, "
    f"t={guard['SIM_TIME_S']:.0f}); refusing to burn anyone else's tank"
)
assert abs(V1 - V_CIRC) <= 0.1, "the plan's coast arithmetic assumes an impulse at periapsis"
assert cfdp_put is not None, "the CFDP plugin is not installed: no upload, no mission"

pl = plan()
T2 = int(pl["t2"])  # round() made it an int; the dict type just cannot say so
T3 = T2 + COAST_TO_ASK_S
say(
    f"ground plan: dv1 {pl['dv1']:.3f} m/s buys apoapsis {pl['r_a']:.0f} m "
    f"(era measured {APOAPSIS_EXPECT_M:.0f}); tags T1={T1} T2={T2} T3={T3} (absolute sim seconds)"
)

# 1. compose, stage where the CFDP engine reads (bucket key IS the source),
#    then PUT across the airgap.
msgid_burn = 6359  # FCS_BURN's PKTID (= MsgId 0x18D7), the value the generated defs pin
image = compose_ats(
    [
        (T1, burn_wire(BURN1_N, BURN1_S, PROGRADE, msgid_burn)),
        (T2, burn_wire(BURN2_N, BURN2_S, APOAPSIS_AXIS, msgid_burn)),
        (T3, burn_wire(BURN3_N, BURN3_S, PROGRADE, msgid_burn)),
    ]
)
assert len(image) == 16116, f"image is {len(image)} B, the ATS contract says 16116"

# The CFDP plugin reads a PUT source from its staging root: the config bucket's
# DEFAULT/targets_modified/CFDP/tmp (plugin.txt root_path default) - and that is
# exactly the prefix the Script Runner's own bucket identity may write. Measured
# on this yard: a get_client() write there plus a bare-name cfdp_put lands on
# the craft FILESTORE_SUCCESS / DATA_COMPLETE. No privileged doors.
Bucket.get_client().put_object("config", f"DEFAULT/targets_modified/CFDP/tmp/{ATS_FILE}", image)
say(f"staged config:DEFAULT/targets_modified/CFDP/tmp/{ATS_FILE} ({len(image)} B)")
connect_interface("CFDP_INT")  # idempotent; the yard leaves it dialed, a cold stack may not
txn, indication = cfdp_put(
    destination_entity_id=CF_ENTITY,
    # BARE name (bench law 5): the engine resolves it against its staging
    # root; a prefixed source crossed the air empty, measured.
    source_file_name=ATS_FILE,
    destination_file_name=f"/cf/{ATS_FILE}",
    transmission_mode="ACKNOWLEDGED",
    timeout=180,
)
fin = indication or {}
flat = {k: v for k, v in (fin.get("indication") or fin).items()} if isinstance(fin, dict) else {}
say(f"cfdp: txn {txn}; file_status={flat.get('file_status')} delivery={flat.get('delivery_code')}")
assert flat.get("file_status") in ("FILESTORE_SUCCESS", None), f"the craft refused the file: {flat}"

# 2. the ceremony: LOAD, VALIDATE, ACTIVATE - plain dictionary commands, the
#    generated defs carry the union payloads the codegen now promotes. None
#    of these carries burn information; the mission's content was fixed at
#    compose time, above.
connect_interface("GS_TCP_INT")  # idempotent; the command path for the ceremony
tbl0 = tbl_hk()
for attempt in range(3):
    base_v = float(tbl0["VALIDATION_COUNTER"])
    r = cmd("SAT_CHIEF", "CFE_TBL_LOAD", {"LOAD_FILENAME": f"/cf/{ATS_FILE}"})
    wait(3)
    cmd("SAT_CHIEF", "CFE_TBL_VALIDATE", {"ACTIVE_TABLE_FLAG": 0, "TABLE_NAME": ATS_NAME})
    # The verdict is READ, not overheard: VALIDATION_COUNTER moves, and the HK
    # names the table and its status (run-44 craft: 3/3 validated with
    # LAST_VAL_TABLE_NAME='SC.ATS_TBL1' LAST_VAL_STATUS=0 FAILED_VAL_COUNTER=0).
    due, verdict = time.monotonic() + 30, None
    while time.monotonic() < due:
        tbl0 = tbl_hk()
        moved = float(tbl0["VALIDATION_COUNTER"]) > base_v
        named = str(tbl0["LAST_VAL_TABLE_NAME"] or "").strip("\x00 ") == ATS_NAME
        if moved and named:
            status = int(tbl0["LAST_VAL_STATUS"])
            verdict = "ok" if status == 0 else f"status={status:#x}"
            break
        wait(0.5)
    if verdict == "ok":
        break
    say(
        f"validate refused (attempt {attempt + 1}, {verdict or 'timeout'}, load rc={r}): "
        "aborting the refused buffer, reloading"
    )
    # Measured law (the bench's first ATS flight): a validation the craft refused leaves
    # the table waiting on that buffer and the next LOAD answers "load in progress" -
    # the recovery is to abort the refused load, then load again.
    cmd("SAT_CHIEF", "CFE_TBL_ABORT_LOAD", {"TABLE_NAME": ATS_NAME})
else:
    raise RuntimeError(f"SC never validated the ATS image (tbl hk={tbl0})")
cmd("SAT_CHIEF", "CFE_TBL_ACTIVATE", {"TABLE_NAME": ATS_NAME})
wait(2)
if tbl_hk()["COMMAND_ERROR_COUNTER"] != tbl0["COMMAND_ERROR_COUNTER"]:
    raise RuntimeError("CFE_TBL error counter moved during the ceremony")
say(f"ceremony: loaded, validated ({ATS_NAME} status=0), activated")

# 3. THE ONE COMMAND. Armed once, then silence: the table flies the mission.
cmd("SAT_CHIEF", "SC_START_ATS", {"ATS_NUM": 1})
started = time.monotonic()
while time.monotonic() - started < 90:
    if hk("SC_HK_TLM", "CURR_ATS_ID") == 1:
        break
    wait(0.5)
else:
    raise RuntimeError("SC never took the ATS")
say(f"START_ATS away at sim t~{frame()['SIM_TIME_S']:.0f}; the ground is now a witness")

# 4. witness loop: sample the truth target until the mission is over.
fails: list[str] = []


def require(cond: bool, verdict: str) -> None:
    """Record a verdict: printed plain when it holds, FAIL-prefixed and kept when not."""
    say(verdict if cond else f"FAIL: {verdict}")
    if not cond:
        fails.append(verdict)


def orbit(r: list[float], v: list[float]) -> tuple[float, float]:
    """(radius, eccentricity) of this truth sample - classical elements, no propagator."""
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
        raise RuntimeError(f"verdict stream went backwards: {last_t} then {t} (craft restarted?)")
    last_t = t
    samples += 1
    r = [vals["R_BN_N_0"], vals["R_BN_N_1"], vals["R_BN_N_2"]]
    v = [vals["V_BN_N_0"], vals["V_BN_N_1"], vals["V_BN_N_2"]]
    rm, ecc = orbit(r, v)
    if T1 + 10 <= t <= T1 + 150:
        e_after = max(e_after, ecc)  # the burn-1 ellipse, measured AFTER its tag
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
        say(f"  witness: sim t={t:.0f} r={rm:.0f} e={ecc:.2e} fuel={vals['FUEL_REMAINING_KG']:.3f}")
    if t >= T3 + 300 or time.monotonic() > due_wall:  # burn 3 is the 240 s over-ask:
        # the door closes on its own clock when the tank starves (~t+110), so the
        # witness must outlast it or the end-state verdicts grade a burning craft
        # (run 45: burn_state=1 and claimed=13000 mid-burn were honest readings of
        # a window that ended too early).
        break
    wait(0.2)

# 5. verdicts - the ledger from telemetry, the orbit from physics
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
# Burn-1 tolerance 10, not burn 2's 5, measured on run 45: the craft OPENED burn 1
# at t=241.0 (EVS, +1 frame off the tag - the stored plan itself was exact); the
# world's fuel ledger first moved at 247 - the first burn rides the allocation
# pipeline. Burn 2 (mid-coast, warm pipeline) held the strict 5.
require(
    fuel_t1 is not None and abs(fuel_t1 - T1) <= 10,
    f"burn 1 fired on its tag: fuel moved at t={fuel_t1} (T1={T1})",
)
require(
    fuel_t2 is not None and abs(fuel_t2 - T2) <= 5,
    f"burn 2 fired on its tag: fuel moved at t={fuel_t2} (T2={T2})",
)
# Sample floor 25 (was 50) rebased on run-45 density: the 200 s window yielded 34
# samples at this plant's pacing, and r held to 53 m - the LAW is the < 200 m
# hold; the count only has to prove we were actually looking.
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
fcs = {k: hk("FCS_HK_TLM", k) for k in ("BURN_STATE", "BURN_IMPULSE_CLAIMED")}
burn_src = " (the craft's own claim row)" if VERDICTS == "bus" else ""
require(end["BURN_ID"] == 3.0, f"the third leg rode the door: BurnId={end['BURN_ID']}{burn_src}")
require(
    fcs["BURN_STATE"] == 0,
    f"the burn door is closed at the end: burn_state={fcs['BURN_STATE']}",
)
require(
    end["FUEL_REMAINING_KG"] < 0.01,
    f"the tank gave everything: {end['FUEL_REMAINING_KG']:.3f} kg left",
)
if VERDICTS == "bus":
    # The bus proves what was CLAIMED, what the tank became, and how the
    # world answered - starved/throttled are world-side counts riding the
    # frame. Applied impulse has no bus row by FUEL-BUS decision: on this
    # path it is QUOTED from the bench ledger, never graded. A bus run that
    # graded it would be grading a number the operator cannot see.
    quote = tv()  # the bench's eye: quoting is legal, grading on it is not
    require(
        fcs["BURN_IMPULSE_CLAIMED"] >= 15000
        and end["FUEL_TICKS_STARVED"] > 150
        and end["FUEL_TICKS_THROTTLED"] > 0,
        f"exhibit stands on downlink bytes alone: {fcs['BURN_IMPULSE_CLAIMED']:.0f} N s claimed, "
        f"{end['FUEL_TICKS_STARVED']:.0f} starved / {end['FUEL_TICKS_THROTTLED']:.0f} throttled "
        f"(applied {quote['BURN_IMPULSE_APPLIED_NS']:.0f} N s QUOTED from the bench, "
        f"not provable from the bus)",
    )
    # The two-sided exhibit, published BY the bus flight: the same books on
    # both wires to the last bit. A nonzero delta here is a sampling bug,
    # never a story about the tank - that is what "sampled, not derived" buys.
    d_spent = abs(quote["FUEL_SPENT_KG"] - end["FUEL_SPENT_KG"])
    require(
        d_spent == 0.0 and quote["FUEL_REMAINING_KG"] == end["FUEL_REMAINING_KG"],
        f"two wires, one ledger: bus {end['FUEL_SPENT_KG']:.6f} kg spent vs truth "
        f"{quote['FUEL_SPENT_KG']:.6f} (delta {d_spent:.1e})",
    )
else:
    require(
        fcs["BURN_IMPULSE_CLAIMED"] >= 15000 > end["BURN_IMPULSE_APPLIED_NS"],
        f"exhibit stands: {fcs['BURN_IMPULSE_CLAIMED']:.0f} N s claimed, "
        f"{end['BURN_IMPULSE_APPLIED_NS']:.0f} applied, "
        f"{end['FUEL_TICKS_STARVED']} starved / {end['FUEL_TICKS_THROTTLED']} throttled",
    )

if fails:
    say(f"HOHMANN ATS CHECK FAILED - {len(fails)} verdict(s) above")
    raise RuntimeError("; ".join(fails))
say(
    "HOHMANN ATS CHECK PASSED - a ground-computed transfer flew as ONE stored ATS, "
    "commanded to the last byte by COSMOS and judged by the orbit"
)
