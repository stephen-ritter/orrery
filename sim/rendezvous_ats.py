"""Rendezvous scenario: a stored-ATS Hohmann transfer to a 10 km stand-off, then pointing.

The chief starts 80 km below the deputy, transfers up with two prograde burns, then
points its camera boresight (-Z_B) at the deputy (``sim.pointing``). The burn plan, the
deputy's initial phase and the pointing start time all come from ``plan()``; the
scenario TOML and ``forge_scenario --pointing`` must match it (an offline test checks).
Checks use the two truth streams: final eccentricity, fuel totals, separation band
and pointing error within 80% of the camera half-FOV.
"""

from __future__ import annotations

import argparse
import math
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from codegen.eds2cosmos import build_eds
from sim import cf_put
from sim.ats_compose import ATS_HDR_BYTES, AtsSequence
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
    TruthWatcher,
    burn_packet,
    hk_field,
    prop_arm_packet,
)
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.hohmann_ats import GAP, STEP_WAIT, said
from sim.pointing import MU, pointing_angle_rad
from sim.scheduled_flight import sc_start_ats, tbl_abort, tbl_activate, tbl_load, tbl_validate

G0 = 9.80665  # m/s^2 - standard gravity
ISP_S = 100.0  # s - thruster Isp
BUS_KG = 150.0  # kg - chaser dry mass
TANK_KG = 8.0  # kg - covers the planned transfer (~7.27 kg) plus margin
FORCE_N = 50.0  # N - along-track thruster force

R_HIGH = 7.0e6  # m - deputy's circular orbit
R_LOW = 6.92e6  # m - chaser's initial orbit, 80 km below
STANDOFF_M = 10_000.0  # m - along-track gap at arrival
T1 = 60  # s - first ATS time tag, after the table load completes

ATS_NAME = "SC.ATS_TBL1"
ATS_FILE = "sc_ats_rendz.tbl"  # flight software limits the name to 19 chars


@dataclass
class TableStep:
    """One step of the table-load sequence: expected event text, command, failure text.

    Separate from ``hohmann_ats.Step`` because that class loads Hohmann's table file.
    """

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
            client.send_packet(tbl_load(tbl, f"/cf/{ATS_FILE}"))
        elif self.enter == "validate":
            client.send_packet(tbl_validate(tbl, ATS_NAME))
        elif self.enter == "activate":
            client.send_packet(tbl_activate(tbl, ATS_NAME))
        elif self.enter == "abort":
            client.send_packet(tbl_abort(tbl, ATS_NAME))


def build_sequence(n_cmds: int, n_bytes: int) -> tuple[dict[str, TableStep], dict[str, str]]:
    """Table-load steps for this mission's ATS image and the step order.

    Validation requires this image's command and byte counts, so a stale table left
    in /cf by another scenario cannot pass.
    """
    steps: dict[str, TableStep] = {
        "load": TableStep(
            ("Successful load into working buffer",),
            "the table service never took an image CFDP proved arrived",
            enter="load",
            stuck="already in progress",
        ),
        "validate": TableStep(
            (f"Verify ATS Table: command count = {n_cmds}, byte count = {n_bytes}",),
            f"SC's validator never spoke this mission's counts ({n_cmds} commands, "
            f"{n_bytes} bytes): a different /cf file answered - the shared shelf "
            "keeps every mission's last upload, so the counts ARE the identity",
            enter="validate",
        ),
        "activate": TableStep(
            ("Successfully Updated",),
            "the validated image never became the running table",
            enter="activate",
        ),
        "abort": TableStep(
            ("Table Load Aborted for",),
            "the refused load was never withdrawn",
            enter="abort",
        ),
    }
    sequence_next = {
        "load": "validate",
        "validate": "activate",
        "activate": "start-wait",
        "abort": "load",
    }
    return steps, sequence_next


# 80% of the camera's 0.025 rad half-FOV.
POINTING_MAX_RAD = 0.020
SEP_MAX_M = 13_000.0  # m - whole-second burn tags shift arrival by kilometres
COLLISION_FLOOR_M = 500.0  # m - closer than this counts as a collision
SETTLE_S = 2.0  # s for HK and truth to catch up after the burn-done event
STARE_SETTLE_S = 180.0  # s for the 90-degree slew to settle before sampling
STARE_WINDOW_S = 240.0  # s of pointing sampled after settling
SAME_SECOND_S = 0.15  # s - max time skew between paired truth frames
#     (the deputy moves ~7.5 km/s, so unpaired frames give a false line of sight)
E_CIRCULAR_MAX = 5.0e-4  # eccentricity below which the orbit counts as circular


def _n(r: float) -> float:
    """Circular mean motion at radius ``r`` [rad/s]."""
    return math.sqrt(MU / r**3)


@dataclass(frozen=True)
class Plan:
    """The precomputed mission: two burns, the deputy phase and the pointing start."""

    dv1: float
    dv2: float
    dv1_bought: float
    dv2_bought: float
    t_coast: float
    dt1: float
    dt2: float
    kg: float
    t2: int
    phi1: float
    axis1: tuple[float, float, float]
    axis2: tuple[float, float, float]
    theta_dep: float
    t_pointing: int


def plan() -> Plan:
    """Compute the mission from the constants alone, without truth data.

    ``dv*_bought`` is the delta-v actually delivered by the whole-second burn durations.
    """
    v_low, v_high = math.sqrt(MU / R_LOW), math.sqrt(MU / R_HIGH)
    dv1 = v_low * (math.sqrt(2.0 * R_HIGH / (R_LOW + R_HIGH)) - 1.0)
    a_t = (R_LOW + R_HIGH) / 2.0
    dv2 = v_high - math.sqrt(MU * (2.0 / R_HIGH - 1.0 / a_t))
    t_coast = math.pi * math.sqrt(a_t**3 / MU)

    phi1 = _n(R_LOW) * T1  # chaser's orbit angle when burn 1 fires
    axis1 = (-math.sin(phi1), math.cos(phi1), 0.0)  # body frame equals inertial at start
    axis2 = (math.sin(phi1), -math.cos(phi1), 0.0)  # prograde at the apsis line phi1+pi

    def leg(mass: float, dv: float, l1: float) -> tuple[float, float, float]:
        """Return whole-second duration, fuel used and delta-v delivered for ``dv``.

        Fuel is charged per thruster axis, so a burn along a unit axis costs
        ``|ax|+|ay|+|az|`` times the single-axis fuel; ``l1`` is that factor.
        """
        kg = mass * (1.0 - math.exp(-dv / (ISP_S * G0)))
        dur = max(1.0, round(kg * ISP_S * G0 / FORCE_N))
        kg_r = l1 * FORCE_N * dur / (ISP_S * G0)
        return dur, kg_r, (ISP_S * G0 / l1) * math.log(mass / (mass - kg_r))

    l1 = abs(axis1[0]) + abs(axis1[1]) + abs(axis1[2])  # axis2 mirrors axis1
    dt1, kg1, dv1_bought = leg(BUS_KG + TANK_KG, dv1, l1)
    dt2, kg2, dv2_bought = leg(BUS_KG + TANK_KG - kg1, dv2, l1)
    t2 = round(T1 + t_coast)

    # deputy's initial angle so it is STANDOFF_M ahead when the chaser arrives at phi1 + pi
    theta_dep = phi1 + math.pi + STANDOFF_M / R_HIGH - _n(R_HIGH) * (T1 + t_coast)

    return Plan(
        dv1=dv1,
        dv2=dv2,
        dv1_bought=dv1_bought,
        dv2_bought=dv2_bought,
        t_coast=t_coast,
        dt1=dt1,
        dt2=dt2,
        kg=kg1 + kg2,
        t2=t2,
        phi1=phi1,
        axis1=axis1,
        axis2=axis2,
        theta_dep=theta_dep,
        t_pointing=t2 + round(dt2) + 20,
    )


def pointing_engage_s() -> float:
    """Sim time at which the simulation starts pointing at the deputy."""
    return float(plan().t_pointing)


# Initial states declared in sim/scenarios/rendezvous.toml; an offline test checks them.
V_LOW = math.sqrt(MU / R_LOW)
V_HIGH = math.sqrt(MU / R_HIGH)
R_CHASER0 = (R_LOW, 0.0, 0.0)
V_CHASER0 = (0.0, V_LOW, 0.0)


def target_birth() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The deputy's initial position and velocity, as the scenario TOML declares them."""
    th = plan().theta_dep
    return (
        (R_HIGH * math.cos(th), R_HIGH * math.sin(th), 0.0),
        (-V_HIGH * math.sin(th), V_HIGH * math.cos(th), 0.0),
    )


def arrival_arc_m(pl: Plan) -> float:
    """Predicted along-track arc between the two vehicles at the burn-2 time [m]."""
    dep_ang = pl.theta_dep + _n(R_HIGH) * pl.t2
    ch_ang = pl.phi1 + math.pi
    arc = ((dep_ang - ch_ang) % (2.0 * math.pi)) * R_HIGH
    return min(arc, 2.0 * math.pi * R_HIGH - arc)


@dataclass
class Watch:
    """Mutable run state: current stage and pointing statistics."""

    stage: str = "sense"
    mark: int = 0
    due_at: float = 0.0
    last_pull: float = 0.0
    starts: int = 0
    reloads: int = 0
    leg1_done: bool = False
    coast_mark: float = 0.0
    settle_at: float = 0.0
    stare_stop: float = float("inf")
    worst_pointing: float = 0.0
    worst_at: float = 0.0  # sim time of the worst pointing error
    min_sep: float = float("inf")
    samples: int = 0
    trace: list[tuple[float, float]] = field(default_factory=list)  # (sim-s, rad)/30 s


def main(argv: list[str] | None = None) -> int:
    """Run the rendezvous scenario and check it; returns the process exit code."""
    ap = argparse.ArgumentParser(description="ground plan and results for the RENDEZVOUS step")
    ap.add_argument("--instance", type=int, default=0, help="the chaser's fleet port block")
    ap.add_argument("--target-instance", type=int, default=1, help="the deputy's truth block")
    ap.add_argument(
        "--print-tag",
        action="store_true",
        help="print the pointing engage second the world flag needs, and leave",
    )
    args = ap.parse_args(argv)
    if args.print_tag:
        print(int(pointing_engage_s()))
        return 0

    pl = plan()
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    send_hk = pkts["FCS_SEND_HK"]

    seq = AtsSequence()
    # Equal tags fire in insertion order: each burn is armed at its own tag.
    for tag, burn in (
        (T1, burn_packet(pkts, FORCE_N, pl.dt1, pl.axis1)),
        (pl.t2, burn_packet(pkts, FORCE_N, pl.dt2, pl.axis2)),
    ):
        seq.add(tag, prop_arm_packet(pkts))
        seq.add(tag, burn)
    image = seq.image(description="orrery rendezvous: two exact legs, one stored ATS")

    steps, sequence_next = build_sequence(
        len(seq.entries),
        sum(ATS_HDR_BYTES + len(packet) for _, packet in seq.entries),
    )

    block = ports(args.instance)
    tgt = ports(args.target_instance)
    client = GroundClient(tlm_port=block.downlink, cmd_port=block.uplink)
    log = BurnLog(pkts)
    truth = TruthWatcher(f"tcp://127.0.0.1:{block.truth}")
    deputy = TruthWatcher(f"tcp://127.0.0.1:{tgt.truth}")
    print(
        f"ground plan: dv1 {pl.dv1:.3f} m/s ({pl.dt1:.0f} s at {FORCE_N:.0f} N buys "
        f"{pl.dv1_bought:.3f}), coast {pl.t_coast:.1f} s, dv2 {pl.dv2:.3f} "
        f"({pl.dt2:.0f} s buys {pl.dv2_bought:.3f}); tags T1={T1} T2={pl.t2}; "
        f"the stare at t={pl.t_pointing}; phased arrival arc {arrival_arc_m(pl) / 1e3:.2f} km"
    )

    fails: list[str] = []
    w = Watch()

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
        if next_stage in steps:
            steps[next_stage].wait = wait
            steps[next_stage].deadline = time.monotonic() + wait
            steps[next_stage].command(pkts, client)
        elif next_stage == "start-wait":
            w.starts += 1
            client.send_packet(sc_start_ats(pkts["SC_CMD"]))

    deadline = time.monotonic() + 3600.0  # the transfer coast alone is half an orbit
    try:
        while time.monotonic() < deadline and w.stage not in ("done", "stuck"):
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.2))
            truth.poll()
            deputy.poll()
            now = time.monotonic()
            if now - w.last_pull >= 1.0:
                client.send_packet(build_cmd(send_hk.msgid, 0))
                w.last_pull = now
            if pkt is not None:
                log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            latest = truth.latest
            if latest is None:
                continue
            stage = w.stage
            sim_t = latest[0]
            rn = math.sqrt(sum(c * c for c in latest[1:4]))
            e_now = _eccentricity(latest)

            if stage == "sense":
                if (
                    log.last_hk is not None
                    and abs(latest[FUEL_REMAINING] - TANK_KG) < 1e-9
                    and deputy.latest is not None
                ):
                    sep0 = _separation(latest, deputy.latest)
                    require(
                        int(hk_field(log, "mode")) == 0
                        and int(hk_field(log, "burn_state")) == 0
                        and e_now < 1.0e-4
                        and 180e3 < sep0 < 260e3,
                        f"sense: burn idle, chaser born circular 80 km low (e={e_now:.1e}), "
                        f"tank OPEN at {latest[FUEL_REMAINING]:.3f} kg, birth separation "
                        f"{sep0 / 1e3:.1f} km - the whole rendezvous budget",
                    )
                    try:
                        token = cf_put.login()
                        with tempfile.TemporaryDirectory(prefix="ats_rendz_") as ground:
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

            if stage in steps:
                step = steps[stage]
                if now < w.due_at:
                    continue
                hit = next((t for t in (said(log, p, w.mark) for p in step.words) if t), None)
                if hit:
                    print(f"{stage}: {hit!r}")
                    go(sequence_next[stage])
                    continue
                stuck = said(log, step.stuck, w.mark) if step.stuck else None
                if stuck:
                    if w.reloads < 3:
                        w.reloads += 1
                        print(f"{stage}: {stuck!r} - withdrawing, offering again ({w.reloads}/3)")
                        go("abort")
                    else:
                        print(f"{stage}: refused three times over ({stuck!r})")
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
                    w.starts += 1
                    w.mark = len(log.events)
                    client.send_packet(sc_start_ats(pkts["SC_CMD"]))
                elif refusal:
                    print("ATS never started after 5 asks: it never became sc's ATS")
                    w.stage = "stuck"
                continue

            if stage == "watch":
                # No ground commands from here; the ATS fires both burns.
                if sim_t < T1:
                    if latest[IMPULSE] != 0.0 or latest[TRUTH_BURN_ID] != 0.0:
                        require(
                            False,
                            f"impulse moved before T1={T1} (t={sim_t:.0f}): a stored tag "
                            "fired early - the schedule is not the schedule",
                        )
                        w.stage = "stuck"
                    continue
                done = log.count(FCS_APP, EVS_FCS_BURN_DONE_EID)
                if done >= 1 and hk_field(log, "last_id") == 1 and not w.leg1_done:
                    w.leg1_done = True
                    require(
                        abs(latest[IMPULSE] - FORCE_N * pl.dt1) < 1.0
                        and latest[FUEL_STARVED] == 0.0
                        and latest[FUEL_THROTTLED] == 0.0,
                        f"leg 1 fired on its tag with full authority: {latest[IMPULSE]:.1f} N s "
                        f"of {FORCE_N * pl.dt1:.0f}; the exact axis keeps the apsis unrotated",
                    )
                if sim_t - w.coast_mark >= 300.0:
                    w.coast_mark = sim_t
                    rdot = _radial_rate(latest)
                    print(
                        f"coast: t={sim_t:.0f} s r={rn:.0f} m rdot={rdot:+.3f} m/s "
                        f"truth_frames={truth.frames}"
                    )
                if done >= 2 and hk_field(log, "last_id") == 2:
                    w.settle_at = now + SETTLE_S
                    w.stage = "burn-2-read"
                continue

            if stage == "burn-2-read":
                if now < w.settle_at:
                    continue
                require(
                    abs(latest[IMPULSE] - FORCE_N * (pl.dt1 + pl.dt2)) < 1.5,
                    f"leg 2 fired on the plan's second and bought full service: "
                    f"{latest[IMPULSE]:.0f} N s total",
                )
                require(
                    e_now < E_CIRCULAR_MAX,
                    f"THE TRANSFER LANDED: eccentricity {e_now:.2e} at the chaser's new "
                    f"station (band {E_CIRCULAR_MAX:.0e}) with nobody deciding mid-flight",
                )
                require(
                    abs(latest[FUEL_REMAINING] - (TANK_KG - latest[FUEL_SPENT])) < 1e-9
                    and abs(latest[FUEL_SPENT] - pl.kg) < 0.2,
                    f"fuel BUDGETED the rendezvous: {latest[FUEL_SPENT]:.3f} kg bought both "
                    f"legs (plan {pl.kg:.3f}), {latest[FUEL_REMAINING]:.3f} kg left - books close",
                )
                require(
                    latest[FUEL_STARVED] == 0.0 and latest[FUEL_THROTTLED] == 0.0,
                    "the tank never argued with the plan: zero starved, zero throttled ticks",
                )
                w.stage = "stare-wait"
                continue

            if stage == "stare-wait":
                if sim_t < pl.t_pointing + STARE_SETTLE_S:
                    continue
                require(
                    deputy.latest is not None and abs(deputy.latest[0] - latest[0]) < SAME_SECOND_S,
                    "both truth streams speak the same second: the stare has two monitors",
                )
                w.stare_stop = sim_t + STARE_WINDOW_S
                w.stage = "stare"
                continue

            if stage == "stare":
                dep = deputy.latest
                ang = stare_sample(latest, dep)
                if ang is None or dep is None:
                    continue  # unpaired frames are skipped, see SAME_SECOND_S
                sep = _separation(latest, dep)
                w.min_sep = min(w.min_sep, sep)
                if ang > w.worst_pointing:
                    w.worst_pointing, w.worst_at = ang, sim_t
                # sampled trace so a failure shows when the error occurred
                if not w.trace or sim_t - w.trace[-1][0] >= 30.0:
                    w.trace.append((sim_t, ang))
                w.samples += 1
                if sim_t >= w.stare_stop:
                    require(
                        w.samples > 100,
                        f"the stare was observed {w.samples} times over "
                        f"{STARE_WINDOW_S:.0f} s of held geometry",
                    )
                    require(
                        COLLISION_FLOOR_M < w.min_sep <= SEP_MAX_M,
                        f"the rendezvous arrived: closest separation {w.min_sep / 1e3:.2f} km - "
                        "inside the stand-off band, nowhere near the collision floor",
                    )
                    require(
                        w.worst_pointing < POINTING_MAX_RAD,
                        f"THE STARE HOLDS: worst aim error {math.degrees(w.worst_pointing):.2f}"
                        f" deg over the window, band {math.degrees(POINTING_MAX_RAD):.2f} deg "
                        "(80% of the camera's half-FOV) - the boresight rides the true LOS",
                    )
                    print(
                        "  aim trace, one sample per 30 sim-s (deg): "
                        + "  ".join(f"{t:.0f}s:{math.degrees(a):.2f}" for t, a in w.trace)
                    )
                    print(
                        f"  worst {math.degrees(w.worst_pointing):.2f} deg at t={w.worst_at:.0f} s"
                    )
                    print(
                        f"RENDEZVOUS CLOSED OPEN-LOOP: e {e_now:.1e}, min separation "
                        f"{w.min_sep / 1e3:.2f} km, worst aim "
                        f"{math.degrees(w.worst_pointing):.3f} deg, {w.samples} observed frames"
                    )
                    w.stage = "done"
                continue

            raise AssertionError(f"unknown stage {stage!r}")
    finally:
        client.close()

    # Pass requires reaching 'done': a dead simulation produces no failures.
    if fails or w.stage != "done":
        print(f"the flight ended at stage {w.stage!r} - never 'done'; results failed: {len(fails)}")
        for line in fails:
            print(f"  - {line}")
        print("RENDEZVOUS CHECK FAILED")
        return 1
    print("RENDEZVOUS CHECK PASSED: a phased transfer flew and the stare held")
    return 0


# ------------------------------------------------------------- truth geometry


def stare_sample(
    chief_frame: Sequence[float], deputy_frame: Sequence[float] | None
) -> float | None:
    """Pointing angle for a pair of truth frames within SAME_SECOND_S, else None."""
    if deputy_frame is None or abs(deputy_frame[0] - chief_frame[0]) > SAME_SECOND_S:
        return None
    # slots 7..9 are the MRP sigma_BN (the EDS field is 4 wide; the encoder writes 3)
    return pointing_angle_rad(chief_frame[7:10], chief_frame[1:4], deputy_frame[1:4])


def _rv(frame: Sequence[float]) -> tuple[list[float], list[float]]:
    """Position and velocity from the 22-double truth frame."""
    return list(frame[1:4]), list(frame[4:7])


def _eccentricity(frame: Sequence[float]) -> float:
    r, v = _rv(frame)
    rn = math.sqrt(sum(c * c for c in r))
    e_vec = [
        (sum(c * c for c in v) / MU - 1.0 / rn) * r[i]
        - (sum(a * b for a, b in zip(r, v, strict=True)) / MU) * v[i]
        for i in range(3)
    ]
    return math.sqrt(sum(c * c for c in e_vec))


def _radial_rate(frame: Sequence[float]) -> float:
    r, v = _rv(frame)
    return sum(a * b for a, b in zip(r, v, strict=True)) / math.sqrt(sum(c * c for c in r))


def _separation(a: Sequence[float], b: Sequence[float]) -> float:
    return math.dist(a[1:4], b[1:4])


if __name__ == "__main__":
    raise SystemExit(main())
