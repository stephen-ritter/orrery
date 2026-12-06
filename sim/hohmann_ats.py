"""Rung B: a ground-computed Hohmann transfer flies as ONE stored ATS.

The closed-loop era caught apoapsis live (radial-velocity flip on the truth
stream) and fired the second leg by decision. The owner's ruling retires that
posture: "the burns for the hohmann transfer would be calculated on the ground
and all of the burns would be uploaded at once to the vehicle through an ATS."
So this client computes the whole mission BEFORE the first command: the three
legs the closed-loop era measured (50 N x 36 s prograde, 50 N x 34 s at
apoapsis, the over-priced 240 s ask), the apoapsis the first leg buys, the
coast half an orbit long, and the whole-second tags each fire belongs to. The
plan ships as one table image - composed by ``sim.ats_compose`` against the
mission's own dictionary, PUT into the craft's /cf over CFDP (``sim.cf_put``,
verdict and byte count included), loaded over the bus, and started once. The
ground then WATCHES: the truth stream remains the verdict machine, and every
acceptance the closed-loop bench held still holds here - with one added, that
the MEASURED apoapsis must agree with the PREDICTED one, because a plan that
cannot be checked against physics is just a guess with a schedule.

Why the stored form is the honest one (the doctrine, restated): the ATS fires
on the world's frame at absolute sim seconds, so a table that is on board
before its first tag is immune to delivery phase - the slip that makes the
fleet digest context-shaped cannot touch a command that left the ground
thousands of frames early. Determinism moves from the clock into the table.

The prediction is arithmetic, not folklore: rocket-equation delta-v from the
plant's declared mass and the factory Isp, the transfer ellipse from vis-viva,
and the coast from half the transfer period, all over the same constants the
scenario declares (r = 7.0e6 m at exactly circular speed, 150 kg bus, 5.5 kg
tank). The numbers the closed-loop era MEASURED stay as the acceptance bands
(the plan does not tune its own grades); the module prints prediction and
measurement side by side either way.
"""

from __future__ import annotations

import argparse
import math
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from codegen.eds2cosmos import build_eds
from sim import cf_put
from sim.ats_compose import AtsSequence
from sim.burn_probe import (
    EVS_FCS_BURN_DONE_EID,
    FCS_APP,
    FUEL_REMAINING,
    FUEL_SPENT,
    FUEL_STARVED,
    FUEL_THROTTLED,
    IMPULSE,
    TRUTH_BURN_ID,
    BurnLog,
    LegLedger,
    TruthWatcher,
    burn_packet,
    hk_field,
)
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import sc_start_ats, tbl_abort, tbl_activate, tbl_load, tbl_validate

MU = 398600.4415e9  # m^3/s^2 - Earth, the same constant Basilisk's Earth carries
G0 = 9.80665  # m/s^2 - standard gravity, the Isp conversion the rocket equation uses
ISP_S = 100.0  # s - the factory Isp the burn era measured the tank against
BUS_KG = 150.0  # kg - sim/scenarios/hohmann.toml [spacecraft.hub]
TANK_KG = 5.5  # kg - the same file's declared tank
R_PARK = 7.0e6  # m - born at [7.0e6, 0, 0] ...
V1 = 7546.1  # m/s ... with [0, 7546.1, 0]: circular to 0.05 m/s, asserted below
V_CIRC = math.sqrt(MU / R_PARK)  # m/s

# the three legs, unchanged from the closed-loop era's MEASURED prices:
BURN1_N, BURN1_S = 50.0, 36.0  # N, s - prograde: raises apoapsis ~42.7 km
BURN2_N, BURN2_S = 50.0, 34.0  # N, s at apoapsis: circularizes (born-quiet => body -Y is prograde)
BURN3_N, BURN3_S = 50.0, 240.0  # N, s: priced ~12.2 kg against ~1.9 kg of survivors - the dry door
PROGRADE = (0.0, 1.0, 0.0)
APOAPSIS_AXIS = (0.0, -1.0, 0.0)

T1 = 60  # s - the first tag. The era's header is law here: "+Y-body near t=0 is
# inertial prograde" - a born-quiet body keeps inertial axes while the CRAFT
# moves, so the impulse is off-prograde by the orbit angle n*T1. Flight 3
# measured the price: T1=480 (29.5 deg off) spent only 10.1 of 11.6 m/s along
# v, bought 37.4 km instead of 42.7, and the 5.7 m/s radial turn rotated the
# apsis 223 s early (~39 s per m/s radial). T1=60 holds the angle to 3.7 deg
# (~29 s of apsidal bias, inside FLIP_TOLERANCE_S) and the ladder demonstrably
# completes by sim t~16 (three flights, one send): 44 s of margin.
CONFIRM_COAST_S = 240.0  # s of circular orbit a confirmation r must hold inside
COAST_TO_ASK_S = 280  # s between the circularization tag and the over-priced ask

# acceptance bands, all MEASURED in the closed-loop era (they grade the plan;
# the plan does not tune them to whatever it flew):
APOAPSIS_EXPECT_M = 7_042_659.0  # m - the measured price of leg 1, now a cross-check
E_CIRCULAR_MAX = 5.0e-4  # measured 1.43e-4; the transfer ellipse sat at 3.0e-3
DR_CONFIRM_MAX_M = 500.0  # measured 58.5 m over 240 s; half-buys wander ~km
FLIP_TOLERANCE_S = 60.0  # s: how near the plan's apoapsis second the flip may land
FALL_MARGIN_M = 10.0  # m: r must sink this far below r_max before a frame counts as falling
FALL_FRAMES = 15  # frames: CONSECUTIVE falling frames that declare apoapsis (one lie-proof vote)
SETTLE_S = 2.0  # s the era gave HK and truth to catch up with a door-close word
FLIGHT_GRACE_S = 600.0  # s past the plan's LAST event before a missing leg is named

ATS_NAME = "SC.ATS_TBL1"
ATS_FILE = "sc_ats_hohmann.tbl"  # 18 chars: the craft keeps 19; the name law says the rest
GAP = 1.0  # s between rungs: one frame's worth of pipe drain, never a burst
RUNG_WAIT = 25.0  # s for a rung's word (the table service breathes every 4.8 s)


def rv(frame: tuple[float, ...]) -> tuple[list[float], list[float]]:
    """Position and velocity vectors out of the 22-double truth frame.

    The layout (BSK_LINK/TruthState): time, pos(3), vel(3), then attitude and
    the burn/fuel rows at 14+ (sim.burn_probe's constants). A flight proved
    the wrong slice LOUDLY: [2:5] reads [y, z, quat0], whose maximum sits a
    quarter-orbit from birth - apoapsis at t=1460 instead of 3408.
    """
    return list(frame[1:4]), list(frame[4:7])


def eccentricity(r: list[float], v: list[float]) -> float:
    """Two-body eccentricity from state vectors - the orbit's own verdict."""
    rn = math.sqrt(sum(c * c for c in r))
    e_vec = [
        (sum(c * c for c in v) / MU - 1.0 / rn) * r[i]
        - (sum(a * b for a, b in zip(r, v, strict=True)) / MU) * v[i]
        for i in range(3)
    ]
    return math.sqrt(sum(c * c for c in e_vec))


def radius(r: list[float]) -> float:
    """|r| in metres."""
    return math.sqrt(sum(c * c for c in r))


def radial_rate(r: list[float], v: list[float]) -> float:
    """dr/dt in m/s: the sign that says which side of apoapsis the craft is on."""
    return sum(a * b for a, b in zip(r, v, strict=True)) / radius(r)


def plan() -> dict[str, float]:
    """Compute the whole transfer from the plant's declared constants.

    Rocket equation for each leg's delta-v (mass before the leg, Isp fixed),
    vis-viva for the transfer ellipse the first leg buys, and half the
    transfer period for the coast. No truth data enters here: this IS the
    ground plan the owner asked for, and the orbit later either agrees or the
    bench says so.
    """
    m0 = BUS_KG + TANK_KG
    burn1_kg = BURN1_N * BURN1_S / (ISP_S * G0)
    burn2_kg = BURN2_N * BURN2_S / (ISP_S * G0)
    dv1 = ISP_S * G0 * math.log(m0 / (m0 - burn1_kg))  # m/s
    m1 = m0 - burn1_kg
    v_p = V_CIRC + dv1  # m/s at the periapsis the prograde leg leaves the craft at
    a_t = 1.0 / (2.0 / R_PARK - v_p * v_p / MU)  # m - transfer semi-major axis, vis-viva
    e_t = 1.0 - R_PARK / a_t  # the burn point is the new periapsis: r_p = a(1 - e)
    r_a = a_t * (1.0 + e_t)  # m - the apoapsis the plan predicts
    t_coast = math.pi * math.sqrt(a_t**3 / MU)  # s - periapsis to apoapsis, half a period
    dv2 = ISP_S * G0 * math.log(m1 / (m1 - burn2_kg))  # m/s - printed for the arithmetic ledger
    t2 = round(T1 + t_coast)
    return {"dv1": dv1, "dv2": dv2, "a_t": a_t, "r_a": r_a, "t_coast": t_coast, "t2": t2}


def said(log: BurnLog, phrase: str, mark: int) -> str | None:
    """The newest EVS text containing ``phrase``, among events since ``mark``."""
    for app, eid in reversed(log.events[mark:]):
        text = log.texts.get((app, eid), "")
        if phrase in text:
            return text
    return None


@dataclass
class Watch:
    """The flight's single mutable story: one stage, the measurements, the ledger."""

    stage: str = "sense"
    mark: int = 0
    due_at: float = 0.0
    last_pull: float = 0.0
    r_max: float = 0.0
    flip_t: float | None = None
    fall_frames: int = 0
    coast_mark: float = 0.0
    last_frames: int = 0
    stalled_since: float | None = None
    stall_said: bool = False
    settle_at: float = 0.0
    r_after2: float = 0.0
    t_after2: float = 0.0
    dr_confirm: float = 0.0
    reloads: int = 0
    starts: int = 0
    leg1_done: bool = False
    imp_before3: float = 0.0
    # SIM seconds, not wall: the world's own clock is the only honest ruler for
    # "this leg is never coming". Set once the plan exists (see main).
    flight_deadline_s: float = float("inf")


@dataclass
class Rung:
    """One rung of the table ladder: its word, its entry command, its silence."""

    words: tuple[str, ...]
    refusal: str
    enter: str = ""  # which command this rung sends when the bench arrives on it
    stuck: str = ""  # a refusal that means "withdraw and offer again"
    deadline: float = 0.0

    def command(self, pkts: dict, client: GroundClient) -> None:
        """Send what entering this rung sends. The craft's words decide the rest."""
        tbl = pkts["CFE_TBL_CMD"]
        if self.enter == "load":
            _send(client, tbl_load(tbl, f"/cf/{ATS_FILE}"))
        elif self.enter == "validate":
            _send(client, tbl_validate(tbl, ATS_NAME))
        elif self.enter == "activate":
            _send(client, tbl_activate(tbl, ATS_NAME))
        elif self.enter == "abort":
            _send(client, tbl_abort(tbl, ATS_NAME))
        elif self.enter == "start":
            _send(client, sc_start_ats(pkts["SC_CMD"]))


def _send(client: GroundClient, packet: bytes) -> None:
    """Uplink one packet (HK is pulled by the main loop's own law)."""
    client.send_packet(packet)


RUNGS: dict[str, Rung] = {
    "load": Rung(
        ("Successful load into working buffer",),
        "the table service never took an image CFDP proved arrived",
        enter="load",
        stuck="already in progress",
    ),
    "validate": Rung(
        ("Verify ATS Table: command count",),
        "SC's validator never spoke about a three-leg transfer",
        enter="validate",
    ),
    "activate": Rung(
        ("Successfully Updated",),
        "the validated image never became the running table",
        enter="activate",
    ),
    "abort": Rung(
        ("Table Load Aborted for",),
        "the refused load was never withdrawn",
        enter="abort",
    ),
}
LADDER_NEXT = {
    "load": "validate",
    "validate": "activate",
    "activate": "start-wait",
    "abort": "load",
}


def main(argv: list[str] | None = None) -> int:
    """Run the stored-transfer acceptance; returns the process exit code."""
    ap = argparse.ArgumentParser(description="Stored-ATS Hohmann acceptance client")
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    args = ap.parse_args(argv)

    if abs(V1 - V_CIRC) > 0.1:
        raise AssertionError(
            f"the scenario's birth state is not circular ({V1} vs {V_CIRC:.2f} m/s): "
            "the plan's coast arithmetic assumes an impulse at periapsis"
        )
    pl = plan()

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    send_hk = pkts["FCS_SEND_HK"]

    seq = AtsSequence()
    seq.add(T1, burn_packet(pkts, BURN1_N, BURN1_S, PROGRADE))
    seq.add(int(pl["t2"]), burn_packet(pkts, BURN2_N, BURN2_S, APOAPSIS_AXIS))
    seq.add(int(pl["t2"]) + COAST_TO_ASK_S, burn_packet(pkts, BURN3_N, BURN3_S, PROGRADE))
    image = seq.image(description="orrery stored Hohmann: three legs, one ATS")

    block = ports(args.instance)
    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = BurnLog(pkts)
    truth = TruthWatcher(f"tcp://127.0.0.1:{block.truth}")
    # the world's applied books, cut per leg (see burn_probe.LegLedger); on
    # this plant the THIRD ask is priced above the survivors, so its fuel
    # column is the dry-tank story itself
    ledger = LegLedger(with_fuel=True)
    print(
        f"ground plan: dv1 {pl['dv1']:.3f} m/s buys apoapsis {pl['r_a']:.0f} m "
        f"(closed-loop era measured {APOAPSIS_EXPECT_M:.0f}); coast {pl['t_coast']:.1f} s; "
        f"dv2 {pl['dv2']:.3f} m/s; tags T1={T1}, T2={int(pl['t2'])}, "
        f"T3={int(pl['t2']) + COAST_TO_ASK_S} (all absolute sim seconds)"
    )

    fails: list[str] = []
    w = Watch()
    # The third leg opens at T3 and runs BURN3_S; anything the stage machine can
    # still be waiting for lives inside that plus a grace of orbit. Past it, a
    # wait is not patience: the 2026-12-05 flight sat in ask-done for an hour on
    # a burn that had been refused at its tag, and the ladder recorded a TIMEOUT
    # instead of the verdict the bench already had the evidence to write.
    w.flight_deadline_s = float(int(pl["t2"]) + COAST_TO_ASK_S + BURN3_S + FLIGHT_GRACE_S)

    def require(cond: bool, verdict: str) -> None:
        """Fail LOUD but keep flying: a half-run hides a ledger."""
        if cond:
            print(verdict)
        else:
            fails.append(verdict)
            print(f"FAIL: {verdict}")

    def go(next_stage: str, wait: float = RUNG_WAIT) -> None:
        """Arrive on a rung: new mark, its entry command, its deadline."""
        w.stage = next_stage
        w.mark = len(log.events)
        w.due_at = time.monotonic() + GAP
        if next_stage in RUNGS:
            RUNGS[next_stage].deadline = time.monotonic() + wait
            RUNGS[next_stage].command(pkts, client)
        elif next_stage == "start-wait":
            w.starts += 1
            _send(client, sc_start_ats(pkts["SC_CMD"]))

    # Half an orbit will not hurry, but the HARNESS will: verify.sh kills a gate
    # at GATE_TIMEOUT (3600 s) and a killed python loses whatever its stdout
    # buffer had not carried, so a stall that runs past the gate is reported as
    # a TIMEOUT with no testimony at all - which is exactly how the 2026-12-05
    # failure arrived. Reporting one's own failure is the bench's job: this is
    # deliberately shorter than the gate, and the sim-time deadline above fires
    # long before this one on any flight that has stopped making sense.
    deadline = time.monotonic() + 2700.0
    try:
        while time.monotonic() < deadline and w.stage not in ("done", "stuck"):
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.2))
            truth.poll()
            now = time.monotonic()
            if now - w.last_pull >= 1.0:
                client.send_packet(build_cmd(send_hk.msgid, 0))
                w.last_pull = now
            if pkt is not None:
                log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            latest = truth.latest
            if latest is None:
                continue
            ledger.observe(latest)
            stage = w.stage
            r, v = rv(latest)
            rn = radius(r)
            e_now = eccentricity(r, v)
            sim_t = latest[0]

            if sim_t > w.flight_deadline_s:
                burns = log.count(FCS_APP, EVS_FCS_BURN_DONE_EID)
                require(
                    False,
                    f"the flight stopped making sense at stage {stage!r}: sim t={sim_t:.0f} is "
                    f"past the plan's last event + {FLIGHT_GRACE_S:.0f} s, with {burns} burn"
                    f"(s) closed and HK last_id={hk_field(log, 'last_id')!r} - a leg the "
                    "schedule promised never arrived (a tag already past when the ATS started "
                    "is refused, not fired late), so waiting further only spends the harness's "
                    "timeout instead of saying this out loud",
                )
                w.stage = "stuck"
                continue

            if stage == "sense":
                if log.last_hk is not None and abs(latest[FUEL_REMAINING] - TANK_KG) < 1e-9:
                    require(
                        int(hk_field(log, "mode")) == 0
                        and int(hk_field(log, "burn_state")) == 0
                        and e_now < 1.0e-4,
                        f"sense: door idle, born circular (e={e_now:.1e}), tank OPEN at "
                        f"{latest[FUEL_REMAINING]:.3f} kg - the whole mission budget",
                    )
                    try:
                        token = cf_put.login()
                        with tempfile.TemporaryDirectory(prefix="ats_hohmann_") as ground:
                            src = Path(ground) / ATS_FILE
                            src.write_bytes(image)
                            verdict = cf_put.put(src, f"/cf/{ATS_FILE}", token=token)
                    except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                        print(f"the airgap held: {held}")
                        return 1
                    print(
                        f"{ATS_FILE}: CFDP txn {verdict.get('transaction_id')} landed "
                        f"{len(image)} bytes ({verdict.get('condition_code')}/"
                        f"{verdict.get('file_status')}/{verdict.get('delivery_code')})"
                    )
                    go("load")
                continue

            if stage in RUNGS:
                rung = RUNGS[stage]
                if now < w.due_at:
                    continue
                hit = next((t for t in (said(log, p, w.mark) for p in rung.words) if t), None)
                if hit:
                    print(f"{stage}: {hit!r}")
                    go(LADDER_NEXT[stage])
                    continue
                stuck = said(log, rung.stuck, w.mark) if rung.stuck else None
                if stuck:
                    if w.reloads < 3:
                        w.reloads += 1
                        print(f"{stage}: {stuck!r} - withdrawing, offering again ({w.reloads}/3)")
                        go("abort")
                    else:
                        print(
                            f"{stage}: refused three times over ({stuck!r}) - the table "
                            "will not be a table, and climbing on would only hide that"
                        )
                        w.stage = "stuck"
                    continue
                if now >= rung.deadline:
                    print(
                        f"{stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    w.stage = "stuck"
                continue

            if stage == "start-wait":
                word = said(log, "Execution Started", w.mark)
                refusal = said(log, "Not Loaded", w.mark)
                if word:
                    require(
                        sim_t < T1 - 5.0,
                        f"{word!r} at sim t~{sim_t:.0f}, {w.starts} send(s): the plan "
                        f"was armed {T1 - sim_t:.0f} s before its first tag",
                    )
                    w.stage = "watch"
                elif refusal and w.starts < 5:
                    print(
                        f"start refused ({refusal!r}) - the table has not reached sc yet, "
                        "asking again"
                    )
                    w.starts += 1
                    w.mark = len(log.events)
                    _send(client, sc_start_ats(pkts["SC_CMD"]))
                elif refusal:
                    print(
                        "ATS never started after 5 asks: the activated table never became sc's ATS"
                    )
                    w.stage = "stuck"
                continue

            if stage == "watch":
                # The ground commands NOTHING from here: three tags, three fires.
                w.r_max = max(w.r_max, rn)
                if sim_t < T1:
                    if latest[IMPULSE] != 0.0 or latest[TRUTH_BURN_ID] != 0.0:
                        require(
                            False,
                            f"impulse moved before T1={T1} (t={sim_t:.0f}): a stored tag fired "
                            "early - the schedule is not the schedule",
                        )
                        w.stage = "stuck"
                    continue
                done = log.count(FCS_APP, EVS_FCS_BURN_DONE_EID)
                if done >= 1 and hk_field(log, "last_id") == 1 and not w.leg1_done:
                    w.leg1_done = True
                    ledger.declare(1, BURN1_N * BURN1_S, BURN1_N * BURN1_S / (ISP_S * G0))
                    ledger.close(1, latest)  # records a gap mid-era; burn 2 makes it final
                    require(
                        abs(latest[IMPULSE] - BURN1_N * BURN1_S) < 1.0
                        and latest[FUEL_STARVED] == 0.0
                        and latest[FUEL_THROTTLED] == 0.0,
                        f"leg 1 fired on its tag and bought full authority: "
                        f"{latest[IMPULSE]:.1f} N s of {BURN1_N * BURN1_S:.0f}; plentiful fuel "
                        "bound nothing",
                    )
                rdot = radial_rate(r, v)
                if w.flip_t is None and sim_t - w.coast_mark >= 300.0:
                    w.coast_mark = sim_t
                    print(
                        f"coast: t={sim_t:.0f} s r={rn:.0f} m rdot={rdot:+.3f} m/s "
                        f"truth_frames={truth.frames}"
                    )
                if truth.frames != w.last_frames:
                    if w.stall_said:
                        print(
                            f"truth stream: resumed at t={sim_t:.0f} after "
                            f"{now - (w.stalled_since or now):.0f} s silent"
                        )
                    w.stall_said = False
                    w.stalled_since = None
                    w.last_frames = truth.frames
                elif w.stalled_since is None:
                    w.stalled_since = now
                elif now - w.stalled_since >= 15.0 and not w.stall_said:
                    w.stall_said = True
                    print(
                        f"truth stream: SILENT {now - w.stalled_since:.0f} s wall - t "
                        "frozen; the coast verdicts wait for the stream to move again"
                    )
                # Apoapsis by measurement, stall-proof (flight 2's lesson): the orbit
                # stopped rising AND KEEPS stopped. The sign-flip rule fired once on a
                # resumed stream handing over a single rdot~0 frame; fifteen consecutive
                # frames of >= FALL_MARGIN_M fall is a fall the world has to mean. The
                # detector lands margin-sag + FALL_FRAMES after true apoapsis (~30 s),
                # which FLIP_TOLERANCE_S absorbs; the physics stays the law.
                if w.flip_t is None:
                    if w.r_max - rn >= FALL_MARGIN_M:
                        w.fall_frames += 1
                    else:
                        w.fall_frames = 0
                    if w.fall_frames >= FALL_FRAMES:
                        w.flip_t = sim_t
                        print(
                            f"apoapsis by measurement at t={sim_t:.0f} s: r_max "
                            f"{w.r_max:.0f} m ({FALL_FRAMES} frames of "
                            f">= {FALL_MARGIN_M:.0f} m fall); the plan predicted "
                            f"{pl['r_a']:.0f} m at t~{int(pl['t2'])}"
                        )
                        require(
                            abs(w.r_max - pl["r_a"]) <= 0.01 * pl["r_a"]
                            and abs(w.r_max - APOAPSIS_EXPECT_M) <= 0.01 * APOAPSIS_EXPECT_M,
                            "leg 1 kept its arithmetic: the measured apoapsis is within 1% of "
                            "BOTH the ground plan and the closed-loop era's measurement",
                        )
                        require(
                            abs(sim_t - pl["t2"]) <= FLIP_TOLERANCE_S,
                            f"the coast arrived at the plan's second: fall confirmed at "
                            f"t={sim_t:.0f} vs tag T2={int(pl['t2'])} (a stored command has "
                            "no delivery phase to slip)",
                        )
                if done >= 2 and hk_field(log, "last_id") == 2:
                    w.settle_at = now + SETTLE_S
                    ledger.close(1, latest)  # BurnId stepped: leg 1's era is history now
                    w.stage = "burn-2-read"
                continue

            if stage == "burn-2-read":  # the era's settle: HK and truth catch the door
                if now < w.settle_at:
                    continue
                ledger.declare(2, BURN2_N * BURN2_S, BURN2_N * BURN2_S / (ISP_S * G0))
                ledger.close(2, latest)
                print(ledger.report("1", 1))
                require(
                    abs(latest[IMPULSE] - BURN1_N * BURN1_S - BURN2_N * BURN2_S) < 1.0,
                    f"leg 2 fired on the plan's second and bought full service: "
                    f"{latest[IMPULSE]:.0f} N s total",
                )
                require(
                    e_now < E_CIRCULAR_MAX,
                    f"THE TRANSFER LANDED OPEN-LOOP: eccentricity collapsed to {e_now:.2e} "
                    f"(ellipse 3.0e-3, circle band {E_CIRCULAR_MAX:.0e}) with nobody deciding",
                )
                require(
                    abs(latest[FUEL_REMAINING] - (TANK_KG - latest[FUEL_SPENT])) < 1e-9
                    and 3.4 < latest[FUEL_SPENT] < 3.75,
                    f"fuel BUDGETED the transfer: {latest[FUEL_SPENT]:.3f} kg bought both "
                    f"legs, {latest[FUEL_REMAINING]:.3f} kg survive - books close",
                )
                w.r_after2, w.t_after2 = rn, sim_t
                w.imp_before3 = latest[IMPULSE]  # taken now: the ask is minutes away
                w.stage = "confirm"
                continue

            if stage == "confirm":
                if sim_t < w.t_after2 + CONFIRM_COAST_S:
                    w.dr_confirm = max(w.dr_confirm, abs(rn - w.r_after2))
                    continue
                require(
                    w.dr_confirm < DR_CONFIRM_MAX_M,
                    f"confirmation coast: r held to {w.dr_confirm:.0f} m for 240 s of "
                    "orbit - the stored schedule put the craft on a CIRCULAR orbit by measurement",
                )
                w.stage = "ask-done"
                continue

            if stage == "ask-done":
                if not (
                    log.count(FCS_APP, EVS_FCS_BURN_DONE_EID) >= 3 and hk_field(log, "last_id") == 3
                ):
                    continue
                ledger.declare(3, BURN3_N * BURN3_S, BURN3_N * BURN3_S / (ISP_S * G0))
                w.settle_at = now + SETTLE_S  # flight 2's race: HK still said BURNING
                w.stage = "read-final"
                continue

            if stage == "read-final":
                if now < w.settle_at:
                    continue
                remaining, spent = latest[FUEL_REMAINING], latest[FUEL_SPENT]
                starved, throttled = latest[FUEL_STARVED], latest[FUEL_THROTTLED]
                applied = latest[IMPULSE]
                claimed = hk_field(log, "claimed")
                require(
                    remaining == 0.0 and abs(spent - TANK_KG) <= 1e-9,
                    f"the transfer spent the TANK: {spent:.3f} kg booked, remaining "
                    f"{remaining!r} kg to the model's own clamp",
                )
                require(
                    190.0 <= starved <= 215.0 and 1.0 <= throttled <= 3.0,
                    f"fuel priced the third ask down: {int(throttled)} throttled, "
                    f"{int(starved)} starved ticks (closed-loop era measured 201/2)",
                )
                require(
                    1750.0 <= applied - w.imp_before3 <= 2050.0,
                    f"the world delivered {applied - w.imp_before3:.0f} N s of the "
                    f"{BURN3_N * BURN3_S:.0f} the quota asked - the survivors bought ~38 ticks",
                )
                require(
                    claimed >= 15400.0 and claimed >= 2.5 * applied,
                    f"the exhibit stands: craft CLAIMS {claimed:.0f} N s, world APPLIED "
                    f"{applied:.0f}, tank exactly zero",
                )
                require(
                    latest[TRUTH_BURN_ID] == 3.0 and int(hk_field(log, "burn_state")) == 0,
                    "the craft closed a burn it could not fly, on its own clock, from a "
                    "schedule the ground wrote before the first frame (truth "
                    f"BurnId={latest[TRUTH_BURN_ID]!r}, HK burn_state="
                    f"{hk_field(log, 'burn_state')!r})",
                )
                # burn 3 is the flight's last era: nothing steps BurnId past it,
                # so the close rides the stage's own settle - read-final only
                # runs past settle_at, armed at ask-done on the craft's DONE word.
                ledger.close(3, latest, force=True)
                print(ledger.report("2", 2))
                print(ledger.report("3", 3))
                print(
                    f"TRANSFER CLOSED OPEN-LOOP: e {e_now:.1e}, claimed {claimed:.0f} N s, "
                    f"applied {applied:.0f}, tank {remaining!r} kg, {int(starved)} starved ticks"
                )
                w.stage = "done"
                continue

            raise AssertionError(f"unknown stage {stage!r}")
    finally:
        client.close()

    if fails or w.stage == "stuck":
        print(f"stage ended at {w.stage!r}; verdicts failed: {len(fails)}")
        for line in fails:
            print(f"  - {line}")
        print("HOHMANN ATS CHECK FAILED")
        return 1
    print("HOHMANN ATS CHECK PASSED: a ground-computed plan flew as one stored ATS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
