"""Hohmann transfer acceptance: a ground-computed plan flies as one stored ATS.

Computes all three burns and their absolute sim-second tags before the first command,
uploads them as one ATS image over CFDP (``sim.cf_put``), then watches the truth stream.
The measured apoapsis must match the plan's prediction; the acceptance bands are fixed
constants, not derived from the plan.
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
    LegTracker,
    TruthWatcher,
    burn_packet,
    hk_field,
    prop_arm_packet,
)
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import sc_start_ats, tbl_abort, tbl_activate, tbl_load, tbl_validate

MU = 398600.4415e9  # m^3/s^2 - Earth, matching Basilisk
G0 = 9.80665  # m/s^2 - standard gravity
ISP_S = 100.0  # s - thruster Isp
BUS_KG = 150.0  # kg - sim/scenarios/hohmann.toml [spacecraft.hub]
TANK_KG = 5.5  # kg - the same file's declared tank
R_PARK = 7.0e6  # m - initial position [7.0e6, 0, 0] ...
V1 = 7546.1  # m/s ... and velocity [0, 7546.1, 0]: circular, asserted in main
V_CIRC = math.sqrt(MU / R_PARK)  # m/s

BURN1_N, BURN1_S = 50.0, 36.0  # N, s - prograde: raises apoapsis ~42.7 km
BURN2_N, BURN2_S = 50.0, 34.0  # N, s at apoapsis: circularizes (body -Y is prograde there)
BURN3_N, BURN3_S = 50.0, 240.0  # N, s: needs ~12.2 kg with ~1.9 kg left, so the tank runs dry
PROGRADE = (0.0, 1.0, 0.0)
APOAPSIS_AXIS = (0.0, -1.0, 0.0)

# First ATS tag. Body +Y is inertial prograde only near t=0, so a later burn is
# off-prograde by n*T1 (3.7 deg at 60 s) and rotates the apsis line.
T1 = 60  # s
CONFIRM_COAST_S = 240.0  # s the circular radius must hold after burn 2
COAST_TO_ASK_S = 280  # s between burn 2 and burn 3

# Fixed acceptance bands, independent of the plan.
APOAPSIS_EXPECT_M = 7_042_659.0  # m - expected apoapsis after burn 1
E_CIRCULAR_MAX = 5.0e-4  # the transfer ellipse is ~3.0e-3
DR_CONFIRM_MAX_M = 500.0  # m - max radius drift over CONFIRM_COAST_S
FLIP_TOLERANCE_S = 60.0  # s: allowed offset of detected apoapsis from the plan's time
FALL_MARGIN_M = 10.0  # m: r must sink this far below r_max before a frame counts as falling
FALL_FRAMES = 15  # consecutive falling frames that confirm apoapsis
SETTLE_S = 2.0  # s for HK and truth to catch up after the burn-done event
FLIGHT_GRACE_S = 600.0  # s past the plan's last event before a missing burn fails the run

ATS_NAME = "SC.ATS_TBL1"
ATS_FILE = "sc_ats_hohmann.tbl"  # flight software limits the name to 19 chars
GAP = 1.0  # s between commands, so the bus is not flooded
STEP_WAIT = 25.0  # s for a table step's event; the table service runs every 4.8 s


def rv(frame: tuple[float, ...]) -> tuple[list[float], list[float]]:
    """Position and velocity from the 22-double truth frame (time, pos(3), vel(3), ...)."""
    return list(frame[1:4]), list(frame[4:7])


def eccentricity(r: list[float], v: list[float]) -> float:
    """Two-body eccentricity from state vectors."""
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
    """dr/dt in m/s."""
    return sum(a * b for a, b in zip(r, v, strict=True)) / radius(r)


def plan() -> dict[str, float]:
    """Compute the transfer from the declared constants alone, without truth data."""
    m0 = BUS_KG + TANK_KG
    burn1_kg = BURN1_N * BURN1_S / (ISP_S * G0)
    burn2_kg = BURN2_N * BURN2_S / (ISP_S * G0)
    dv1 = ISP_S * G0 * math.log(m0 / (m0 - burn1_kg))  # m/s
    m1 = m0 - burn1_kg
    v_p = V_CIRC + dv1  # m/s at the transfer periapsis
    a_t = 1.0 / (2.0 / R_PARK - v_p * v_p / MU)  # m - transfer semi-major axis, vis-viva
    e_t = 1.0 - R_PARK / a_t  # the burn point is the new periapsis: r_p = a(1 - e)
    r_a = a_t * (1.0 + e_t)  # m - the apoapsis the plan predicts
    t_coast = math.pi * math.sqrt(a_t**3 / MU)  # s - periapsis to apoapsis, half a period
    dv2 = ISP_S * G0 * math.log(m1 / (m1 - burn2_kg))  # m/s - printed only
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
    """Mutable run state: current stage and measurements."""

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
    # sim seconds, set in main from the plan
    flight_deadline_s: float = float("inf")


@dataclass
class Step:
    """One table-load step: expected event text, entry command, failure text."""

    words: tuple[str, ...]
    refusal: str
    enter: str = ""  # command sent on entering this step
    stuck: str = ""  # event text that means "abort and retry the load"
    deadline: float = 0.0
    wait: float = 0.0  # s allowed for the event, set on entry

    def command(self, pkts: dict, client: GroundClient) -> None:
        """Send this step's entry command."""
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
    """Uplink one packet."""
    client.send_packet(packet)


STEPS: dict[str, Step] = {
    "load": Step(
        ("Successful load into working buffer",),
        "the table service never took an image CFDP proved arrived",
        enter="load",
        stuck="already in progress",
    ),
    "validate": Step(
        ("Verify ATS Table: command count",),
        "SC's validator never spoke about a three-leg transfer",
        enter="validate",
    ),
    "activate": Step(
        ("Successfully Updated",),
        "the validated image never became the running table",
        enter="activate",
    ),
    "abort": Step(
        ("Table Load Aborted for",),
        "the refused load was never withdrawn",
        enter="abort",
    ),
}
SEQUENCE_NEXT = {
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
    # Equal tags fire in insertion order: each burn is armed at its own tag.
    for tag, burn in (
        (T1, burn_packet(pkts, BURN1_N, BURN1_S, PROGRADE)),
        (int(pl["t2"]), burn_packet(pkts, BURN2_N, BURN2_S, APOAPSIS_AXIS)),
        (int(pl["t2"]) + COAST_TO_ASK_S, burn_packet(pkts, BURN3_N, BURN3_S, PROGRADE)),
    ):
        seq.add(tag, prop_arm_packet(pkts))
        seq.add(tag, burn)
    image = seq.image(description="orrery stored Hohmann: three legs, one ATS")

    block = ports(args.instance)
    client = GroundClient(tlm_port=block.downlink, cmd_port=block.uplink)
    log = BurnLog(pkts)
    truth = TruthWatcher(f"tcp://127.0.0.1:{block.truth}")
    # per-burn applied impulse and fuel from truth (see burn_probe.LegTracker)
    tracker = LegTracker(with_fuel=True)
    print(
        f"ground plan: dv1 {pl['dv1']:.3f} m/s buys apoapsis {pl['r_a']:.0f} m "
        f"(closed-loop era measured {APOAPSIS_EXPECT_M:.0f}); coast {pl['t_coast']:.1f} s; "
        f"dv2 {pl['dv2']:.3f} m/s; tags T1={T1}, T2={int(pl['t2'])}, "
        f"T3={int(pl['t2']) + COAST_TO_ASK_S} (all absolute sim seconds)"
    )

    fails: list[str] = []
    w = Watch()
    # Fail rather than wait once sim time passes burn 3's end plus a grace period.
    w.flight_deadline_s = float(int(pl["t2"]) + COAST_TO_ASK_S + BURN3_S + FLIGHT_GRACE_S)

    def require(cond: bool, result: str) -> None:
        """Print the result and record a failure without stopping the run."""
        if cond:
            print(result)
        else:
            fails.append(result)
            print(f"FAIL: {result}")

    def go(next_stage: str, wait: float = STEP_WAIT) -> None:
        """Enter a stage: reset the event mark, send its command and set its deadline."""
        w.stage = next_stage
        w.mark = len(log.events)
        w.due_at = time.monotonic() + GAP
        if next_stage in STEPS:
            STEPS[next_stage].wait = wait
            STEPS[next_stage].deadline = time.monotonic() + wait
            STEPS[next_stage].command(pkts, client)
        elif next_stage == "start-wait":
            w.starts += 1
            _send(client, sc_start_ats(pkts["SC_CMD"]))

    # Stay under verify.sh's CHECK_TIMEOUT (3600 s) so a stall reports before the kill.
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
            tracker.observe(latest)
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
                    "scheduled command never arrived (a tag already past when the ATS started "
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
                        f"sense: burn idle, born circular (e={e_now:.1e}), tank OPEN at "
                        f"{latest[FUEL_REMAINING]:.3f} kg - the whole mission budget",
                    )
                    try:
                        token = cf_put.login()
                        with tempfile.TemporaryDirectory(prefix="ats_hohmann_") as ground:
                            src = Path(ground) / ATS_FILE
                            src.write_bytes(image)
                            result = cf_put.put(src, f"/cf/{ATS_FILE}", token=token)
                    except (cf_put.CfPutError, cf_put.SpacecraftRefused) as held:
                        print(f"the airgap held: {held}")
                        return 1
                    print(
                        f"{ATS_FILE}: CFDP txn {result.get('transaction_id')} landed "
                        f"{len(image)} bytes ({result.get('condition_code')}/"
                        f"{result.get('file_status')}/{result.get('delivery_code')})"
                    )
                    go("load")
                continue

            if stage in STEPS:
                step = STEPS[stage]
                if now < w.due_at:
                    continue
                hit = next((t for t in (said(log, p, w.mark) for p in step.words) if t), None)
                if hit:
                    print(f"{stage}: {hit!r}")
                    go(SEQUENCE_NEXT[stage])
                    continue
                stuck = said(log, step.stuck, w.mark) if step.stuck else None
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
                if now >= step.deadline:
                    print(
                        f"{stage}: the spacecraft never said {' or '.join(step.words)!r} within "
                        f"{step.wait:.0f} s - {step.refusal}"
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
                # No ground commands from here; the ATS fires all three burns.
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
                    tracker.declare(1, BURN1_N * BURN1_S, BURN1_N * BURN1_S / (ISP_S * G0))
                    tracker.close(1, latest)  # provisional; closed again when burn 2 completes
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
                        "frozen; the coast results wait for the stream to move again"
                    )
                # Apoapsis is confirmed by FALL_FRAMES consecutive falling frames, not one
                # rdot sign change; the ~30 s detection lag is inside FLIP_TOLERANCE_S.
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
                    tracker.close(1, latest)  # BurnId advanced, so burn 1 is final
                    w.stage = "burn-2-read"
                continue

            if stage == "burn-2-read":
                if now < w.settle_at:
                    continue
                tracker.declare(2, BURN2_N * BURN2_S, BURN2_N * BURN2_S / (ISP_S * G0))
                tracker.close(2, latest)
                print(tracker.report("1", 1))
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
                w.imp_before3 = latest[IMPULSE]
                w.stage = "confirm"
                continue

            if stage == "confirm":
                if sim_t < w.t_after2 + CONFIRM_COAST_S:
                    w.dr_confirm = max(w.dr_confirm, abs(rn - w.r_after2))
                    continue
                require(
                    w.dr_confirm < DR_CONFIRM_MAX_M,
                    f"confirmation coast: r held to {w.dr_confirm:.0f} m for 240 s of "
                    "orbit - the stored schedule put the vehicle on a measured CIRCULAR orbit",
                )
                w.stage = "ask-done"
                continue

            if stage == "ask-done":
                if not (
                    log.count(FCS_APP, EVS_FCS_BURN_DONE_EID) >= 3 and hk_field(log, "last_id") == 3
                ):
                    continue
                tracker.declare(3, BURN3_N * BURN3_S, BURN3_N * BURN3_S / (ISP_S * G0))
                w.settle_at = now + SETTLE_S  # HK can lag the burn-done event
                w.stage = "read-final"
                continue

            if stage == "read-final":
                if now < w.settle_at:
                    continue
                remaining, spent = latest[FUEL_REMAINING], latest[FUEL_SPENT]
                starved, throttled = latest[FUEL_STARVED], latest[FUEL_THROTTLED]
                applied = latest[IMPULSE]
                claimed = hk_field(log, "reported")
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
                    f"the check stands: spacecraft REPORTS {claimed:.0f} N s, world APPLIED "
                    f"{applied:.0f}, tank exactly zero",
                )
                require(
                    latest[TRUTH_BURN_ID] == 3.0 and int(hk_field(log, "burn_state")) == 0,
                    "the spacecraft closed a burn it could not fly, on its own clock, from a "
                    "schedule the ground wrote before the first frame (truth "
                    f"BurnId={latest[TRUTH_BURN_ID]!r}, HK burn_state="
                    f"{hk_field(log, 'burn_state')!r})",
                )
                # no later BurnId closes burn 3, so force it after the settle delay
                tracker.close(3, latest, force=True)
                print(tracker.report("2", 2))
                print(tracker.report("3", 3))
                print(
                    f"TRANSFER CLOSED OPEN-LOOP: e {e_now:.1e}, reported {claimed:.0f} N s, "
                    f"applied {applied:.0f}, tank {remaining!r} kg, {int(starved)} starved ticks"
                )
                w.stage = "done"
                continue

            raise AssertionError(f"unknown stage {stage!r}")
    finally:
        client.close()

    if fails or w.stage != "done":
        print(f"stage ended at {w.stage!r}, not 'done'; results failed: {len(fails)}")
        for line in fails:
            print(f"  - {line}")
        print("HOHMANN ATS CHECK FAILED")
        return 1
    print("HOHMANN ATS CHECK PASSED: a ground-computed plan flew as one stored ATS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
