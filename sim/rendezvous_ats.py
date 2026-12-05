"""RENDEZVOUS: a ground-computed transfer to a 10 km stand-off, then a stare.

The Hohmann rung proved a ground-computed plan flies as ONE stored ATS; the
formation-eye rung proved a camera knows its sister by pixels. This client
marries them with the yard's one new law (``sim.gaze``): the CHIEF is born
80 km below its deputy, transfers up on two precisely aimed legs, and from
the second the plan says so, steers its camera boresight (-Z_B) onto the
deputy and holds it.

Everything the ground decides, it decides BEFORE the first command, from
two-body arithmetic alone:

* the leg axes are the exact prograde directions at their fire instants,
  not the plant's folklore ``+Y/-Y`` - a leg along the true velocity keeps
  the apsis line unrotated, which retires the Hohmann era's measured ~29 s
  apsidal bias outright (that bias was the price of firing at a fixed body
  axis 60 s into the flight);
* the deputy's BORN PHASE is chosen so that at the transfer's arrival
  second the deputy rides exactly ``STANDOFF_M`` ahead along-track: one
  Hohmann fixes arrival time and place together, so the phasing is the
  only knob, and the scenario's TOML carries its answer (the offline test
  checks the TOML against this arithmetic);
* the gaze engage second is a pure function of the same plan, and the
  bench hands it to the WORLD (``forge_scenario --gaze chief:deputy:T``) -
  one arithmetic, two doors, and an offline test refusing drift between
  the scenario, the flag, and this client.

The verdicts, all measured from the two truth streams: the orbit lands
circular, the fuel books close, the separation arrives inside the stand-off
band and never collapses to a collision, and the pointing angle -
boresight against the TRUE line of sight - holds inside 80% of the camera's
half-FOV for the whole stare. At 10 km the deputy is one pixel; the yard
does not grade one pixel. It grades the exact geometry those pixels would
live in, and the previous renderer - played by hand - shows the rest.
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
)
from sim.fleet import ports
from sim.gaze import MU, pointing_angle_rad
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.hohmann_ats import GAP, RUNG_WAIT, said
from sim.scheduled_flight import sc_start_ats, tbl_abort, tbl_activate, tbl_load, tbl_validate

G0 = 9.80665  # m/s^2 - standard gravity, the rocket-equation conversion
ISP_S = 100.0  # s - the factory Isp the burn era measured
BUS_KG = 150.0  # kg - the chaser's declared bus
TANK_KG = 8.0  # kg - covers the nozzle-priced transfer (~7.27) + pulse slack + 10%
FORCE_N = 50.0  # N - the along-track pair's honest authority (hohmann era)

R_HIGH = 7.0e6  # m - the deputy's station-keeping circular orbit
R_LOW = 6.92e6  # m - the chaser's birth orbit, 80 km below
STANDOFF_M = 10_000.0  # m - the along-track gap the arrival is phased for
T1 = 60  # s - the first tag (the ladder demonstrably completes by sim t~16)

ATS_NAME = "SC.ATS_TBL1"
ATS_FILE = "sc_ats_rendz.tbl"  # 16 chars: the craft keeps 19


@dataclass
class TableRung:
    """One rung of THIS mission's table ladder: word, command, silence.

    The dataclass mirrors Hohmann's ``Rung`` on purpose - the ceremony is
    identical - but it is a SEPARATE class, because ``Rung.command`` loads
    Hohmann's filename from its own module, and a borrowed ladder is exactly
    the mistake of the 2026-12-02 bench (see ``build_ladder``).
    """

    words: tuple[str, ...]
    refusal: str
    enter: str = ""  # which command this rung sends when the client arrives
    stuck: str = ""  # a refusal that means "withdraw and offer again"
    deadline: float = 0.0

    def command(self, pkts: dict, client: GroundClient) -> None:
        """Send what entering this rung sends. The craft's words decide the rest."""
        tbl = pkts["CFE_TBL_CMD"]
        if self.enter == "load":
            client.send_packet(tbl_load(tbl, f"/cf/{ATS_FILE}"))
        elif self.enter == "validate":
            client.send_packet(tbl_validate(tbl, ATS_NAME))
        elif self.enter == "activate":
            client.send_packet(tbl_activate(tbl, ATS_NAME))
        elif self.enter == "abort":
            client.send_packet(tbl_abort(tbl, ATS_NAME))


def build_ladder(n_cmds: int, n_bytes: int) -> tuple[dict[str, TableRung], dict[str, str]]:
    """This mission's ladder, sized by the image the client just composed.

    The 2026-12-02 bench is the whole argument. The client composed a TWO-leg
    rendezvous table, landed it as ``sc_ats_rendz.tbl``, and a ladder borrowed
    from the Hohmann client then commanded the craft to load
    ``/cf/sc_ats_hohmann.tbl`` - a stale file the shared /cf shelf had kept
    since November 30. It LOADED (the file existed), it VALIDATED (the rung
    grepped a shape, "Verify ATS Table: command count", never the numbers),
    and the craft flew Hohmann's three-leg mission for 40 wall-minutes before
    the separation and fuel witnesses confessed: 103.9 km apart, 3.569 kg
    spent, a third Hohmann burn lighting up mid-stare. Two laws, both here:

    * THE LADDER LOADS THE FILE ITS OWN CLIENT LANDED - names, not habits;
    * validate accepts only the counts THIS image implies. A wrong table can
      still load and still validate; it can no longer pass for the right one.
    """
    rungs: dict[str, TableRung] = {
        "load": TableRung(
            ("Successful load into working buffer",),
            "the table service never took an image CFDP proved arrived",
            enter="load",
            stuck="already in progress",
        ),
        "validate": TableRung(
            (f"Verify ATS Table: command count = {n_cmds}, byte count = {n_bytes}",),
            f"SC's validator never spoke this mission's counts ({n_cmds} commands, "
            f"{n_bytes} bytes): a different /cf file answered - the shared shelf "
            "keeps every mission's last upload, so the counts ARE the identity",
            enter="validate",
        ),
        "activate": TableRung(
            ("Successfully Updated",),
            "the validated image never became the running table",
            enter="activate",
        ),
        "abort": TableRung(
            ("Table Load Aborted for",),
            "the refused load was never withdrawn",
            enter="abort",
        ),
    }
    ladder_next = {
        "load": "validate",
        "validate": "activate",
        "activate": "start-wait",
        "abort": "load",
    }
    return rungs, ladder_next


# the stare's geometry: the yard's camera FOV is 0.05 rad (half: 0.025);
# the verdict demands the boresight inside 80% of the half-FOV - tighter
# than "somewhere in frame", looser than a claim about one-pixel jitter.
POINTING_MAX_RAD = 0.020
SEP_MAX_M = 13_000.0  # m - 3 km of band over the phased 10 km: the plan
#     fires its legs at whole seconds while the phase was solved on exact
#     time, and a sub-second tag slip is km-scale at orbital speed
COLLISION_FLOOR_M = 500.0  # m - closer than this and the world flew a crash
SETTLE_S = 2.0  # s the era gave HK and truth to catch a door-close word
STARE_SETTLE_S = 180.0  # s the 90-degree slew gets (90 % settling ~90 s +
#     margin) before the verdict watches; the law holds its aim to ~1e-5
#     rad/s of slow kinematic circulation, so the window rides the young,
#     well-married minutes of the stare
STARE_WINDOW_S = 240.0  # s of held stare the verdict samples; engage at
#     t_gaze = T2 + dt2 + 20 so settle + window close inside the flight
SAME_SECOND_S = 0.15  # s: the two truth frames a pointing sample may be apart
#     AT CLOSE RANGE THE WITNESS MUST PAIR ITS NUMBERS OR IT MEASLES ITS OWN
#     LATENCY: the deputy travels ~7.5 km per second, so a 2 s old frame is a
#     15 km LIE about where it is - at the 4.6 km of the 2026-12-02 flight that
#     swung the apparent line of sight past 100 deg and the stare verdict
#     graded 137.18 deg of a witness artifact while the wheels (integrated
#     from the world log: 192.6 deg, complete) said the boresight had ARRIVED.
#     Flight 1's 104 km geometry hid the same defect at ~8 deg. Pairs or none:
#     an unpaired second is a gap, never a verdict.
E_CIRCULAR_MAX = 5.0e-4  # the Hohmann era's measured circular band


def _n(r: float) -> float:
    """Circular mean motion at radius ``r`` [rad/s]."""
    return math.sqrt(MU / r**3)


@dataclass(frozen=True)
class Plan:
    """The whole mission as arithmetic: two legs, one phase, one engage second."""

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
    t_gaze: int


def plan() -> Plan:
    """The mission from the declared constants; no truth enters here.

    The rocket equation prices each leg at the mass it will actually find;
    vis-viva opens the transfer ellipse; half a period is the coast; and
    the deputy's birth angle is solved so the arrival finds it
    ``STANDOFF_M`` ahead. Whole-second legs re-price themselves honestly
    (``dv*_bought``), because a plan that tunes its own prices is a guess.
    """
    v_low, v_high = math.sqrt(MU / R_LOW), math.sqrt(MU / R_HIGH)
    dv1 = v_low * (math.sqrt(2.0 * R_HIGH / (R_LOW + R_HIGH)) - 1.0)
    a_t = (R_LOW + R_HIGH) / 2.0
    dv2 = v_high - math.sqrt(MU * (2.0 / R_HIGH - 1.0 / a_t))
    t_coast = math.pi * math.sqrt(a_t**3 / MU)

    phi1 = _n(R_LOW) * T1  # the chaser has moved this far when leg 1 fires
    axis1 = (-math.sin(phi1), math.cos(phi1), 0.0)  # inertial = body: born-quiet
    axis2 = (math.sin(phi1), -math.cos(phi1), 0.0)  # prograde at the apsis line phi1+pi

    def leg(mass: float, dv: float, l1: float) -> tuple[float, float, float]:
        """Whole-second duration for ``dv``, and what it then actually buys.

        THE FUEL METER CHARGES PER NOZZLE, NOT PER NEWTON: the cross-X
        allocation spends every requested component separately, so a burn
        along a unit axis costs ``|ax|+|ay|+|az|`` kg-equivalent, never 1.0.
        The 2026-12-02 flight measured the law: a 3.8-degree axis paid +6.4%
        the straight-line price refused to carry (7.379 kg spent against a
        promised 6.832; priced per nozzle the plan itself says 7.268 and the
        books close inside the witness band). Only the requested direction
        pushes, so the bought dv divides by the same factor.
        """
        kg = mass * (1.0 - math.exp(-dv / (ISP_S * G0)))
        dur = max(1.0, round(kg * ISP_S * G0 / FORCE_N))
        kg_r = l1 * FORCE_N * dur / (ISP_S * G0)
        return dur, kg_r, (ISP_S * G0 / l1) * math.log(mass / (mass - kg_r))

    l1 = abs(axis1[0]) + abs(axis1[1]) + abs(axis1[2])  # axis2 mirrors axis1
    dt1, kg1, dv1_bought = leg(BUS_KG + TANK_KG, dv1, l1)
    dt2, kg2, dv2_bought = leg(BUS_KG + TANK_KG - kg1, dv2, l1)
    t2 = round(T1 + t_coast)

    # the deputy's born phase, so its angle at the arrival second rides
    # STANDOFF_M along-track ahead of the chaser's arrival (angle phi1 + pi)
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
        t_gaze=t2 + round(dt2) + 20,
    )


def gaze_engage_s() -> float:
    """The absolute second the world must start its stare - one arithmetic, two doors."""
    return float(plan().t_gaze)


# the birth states the scenario declares (sim/scenarios/rendezvous.toml);
# the offline test re-derives every digit from plan() and refuses drift.
V_LOW = math.sqrt(MU / R_LOW)
V_HIGH = math.sqrt(MU / R_HIGH)
R_CHASER0 = (R_LOW, 0.0, 0.0)
V_CHASER0 = (0.0, V_LOW, 0.0)


def target_birth() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The deputy's declared birth state, derived - the TOML copies these digits."""
    th = plan().theta_dep
    return (
        (R_HIGH * math.cos(th), R_HIGH * math.sin(th), 0.0),
        (-V_HIGH * math.sin(th), V_HIGH * math.cos(th), 0.0),
    )


def arrival_arc_m(pl: Plan) -> float:
    """Closed-form along-track arc between the two at the leg-2 second [m].

    Both legs fire at whole seconds while the phase was solved on exact
    time, so this prints kilometres, not promises - the verdict measures
    the truth either way.
    """
    dep_ang = pl.theta_dep + _n(R_HIGH) * pl.t2
    ch_ang = pl.phi1 + math.pi  # the unrotated ellipse keeps the apsis line
    arc = ((dep_ang - ch_ang) % (2.0 * math.pi)) * R_HIGH
    return min(arc, 2.0 * math.pi * R_HIGH - arc)


@dataclass
class Watch:
    """The flight's mutable story, stage by stage, with the stare's tallies."""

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
    worst_at: float = 0.0  # sim-second of the worst aim, for the autopsy
    min_sep: float = float("inf")
    samples: int = 0
    trace: list[tuple[float, float]] = field(default_factory=list)  # (sim-s, rad)/30 s


def main(argv: list[str] | None = None) -> int:
    """Fly the rendezvous and grade it; returns the process exit code."""
    ap = argparse.ArgumentParser(description="ground plan and verdicts for the RENDEZVOUS rung")
    ap.add_argument("--instance", type=int, default=0, help="the chaser's fleet port block")
    ap.add_argument("--target-instance", type=int, default=1, help="the deputy's truth block")
    ap.add_argument(
        "--print-tag",
        action="store_true",
        help="print the gaze engage second the world flag needs, and leave",
    )
    args = ap.parse_args(argv)
    if args.print_tag:
        print(int(gaze_engage_s()))
        return 0

    pl = plan()
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    send_hk = pkts["FCS_SEND_HK"]

    seq = AtsSequence()
    seq.add(T1, burn_packet(pkts, FORCE_N, pl.dt1, pl.axis1))
    seq.add(pl.t2, burn_packet(pkts, FORCE_N, pl.dt2, pl.axis2))
    image = seq.image(description="orrery rendezvous: two exact legs, one stored ATS")

    # THE LADDER IS THIS MISSION'S OWN, sized by the image above: it loads the
    # file this client lands, and the craft's counts must read this table back
    # (build_ladder carries the bench story of the borrowed ladder). THE CRAFT
    # COUNTS EACH COMMAND WITH ITS ATS ENTRY HEADER: VerifyATS's byte count is
    # the per-entry header plus the packet, measured twice over the one
    # image() writer - the Hohmann table's 3 commands reported "byte count =
    # 168" (3 x (8 + 48)), and the 2026-12-02 re-fly refused its OWN table
    # for asking 96: a raw packet sum is not what the craft says.
    rungs, ladder_next = build_ladder(
        len(seq.entries),
        sum(ATS_HDR_BYTES + len(packet) for _, packet in seq.entries),
    )

    block = ports(args.instance)
    tgt = ports(args.target_instance)
    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = BurnLog(pkts)
    truth = TruthWatcher(f"tcp://127.0.0.1:{block.truth}")
    deputy = TruthWatcher(f"tcp://127.0.0.1:{tgt.truth}")
    print(
        f"ground plan: dv1 {pl.dv1:.3f} m/s ({pl.dt1:.0f} s at {FORCE_N:.0f} N buys "
        f"{pl.dv1_bought:.3f}), coast {pl.t_coast:.1f} s, dv2 {pl.dv2:.3f} "
        f"({pl.dt2:.0f} s buys {pl.dv2_bought:.3f}); tags T1={T1} T2={pl.t2}; "
        f"the stare at t={pl.t_gaze}; phased arrival arc {arrival_arc_m(pl) / 1e3:.2f} km"
    )

    fails: list[str] = []
    w = Watch()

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
        if next_stage in rungs:
            rungs[next_stage].deadline = time.monotonic() + wait
            rungs[next_stage].command(pkts, client)
        elif next_stage == "start-wait":
            w.starts += 1
            client.send_packet(sc_start_ats(pkts["SC_CMD"]))

    deadline = time.monotonic() + 3600.0  # half an orbit WILL NOT hurry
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
                        f"sense: door idle, chaser born circular 80 km low (e={e_now:.1e}), "
                        f"tank OPEN at {latest[FUEL_REMAINING]:.3f} kg, birth separation "
                        f"{sep0 / 1e3:.1f} km - the whole rendezvous budget",
                    )
                    try:
                        token = cf_put.login()
                        with tempfile.TemporaryDirectory(prefix="ats_rendz_") as ground:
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

            if stage in rungs:
                rung = rungs[stage]
                if now < w.due_at:
                    continue
                hit = next((t for t in (said(log, p, w.mark) for p in rung.words) if t), None)
                if hit:
                    print(f"{stage}: {hit!r}")
                    go(ladder_next[stage])
                    continue
                stuck = said(log, rung.stuck, w.mark) if rung.stuck else None
                if stuck:
                    if w.reloads < 3:
                        w.reloads += 1
                        print(f"{stage}: {stuck!r} - withdrawing, offering again ({w.reloads}/3)")
                        go("abort")
                    else:
                        print(f"{stage}: refused three times over ({stuck!r})")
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
                    w.starts += 1
                    w.mark = len(log.events)
                    client.send_packet(sc_start_ats(pkts["SC_CMD"]))
                elif refusal:
                    print("ATS never started after 5 asks: it never became sc's ATS")
                    w.stage = "stuck"
                continue

            if stage == "watch":
                # The ground commands NOTHING from here: two tags, two fires.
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
                if sim_t < pl.t_gaze + STARE_SETTLE_S:
                    continue
                require(
                    deputy.latest is not None and abs(deputy.latest[0] - latest[0]) < SAME_SECOND_S,
                    "both truth streams speak the same second: the stare has two witnesses",
                )
                w.stare_stop = sim_t + STARE_WINDOW_S
                w.stage = "stare"
                continue

            if stage == "stare":
                dep = deputy.latest
                ang = stare_sample(latest, dep)
                if ang is None or dep is None:
                    continue  # a late twin is a gap, not a verdict: SAME_SECOND_S
                sep = _separation(latest, dep)
                w.min_sep = min(w.min_sep, sep)
                if ang > w.worst_pointing:
                    w.worst_pointing, w.worst_at = ang, sim_t
                # a worst-number-only verdict cannot be autopsied: flight 3's
                # 137 deg named no WHEN, and WHEN is the whole investigation
                # (mid-slew? settled then kicked? one bad frame?)
                if not w.trace or sim_t - w.trace[-1][0] >= 30.0:
                    w.trace.append((sim_t, ang))
                w.samples += 1
                if sim_t >= w.stare_stop:
                    require(
                        w.samples > 100,
                        f"the stare was witnessed {w.samples} times over "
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
                        f"{math.degrees(w.worst_pointing):.3f} deg, {w.samples} witnessed frames"
                    )
                    w.stage = "done"
                continue

            raise AssertionError(f"unknown stage {stage!r}")
    finally:
        client.close()

    # the exit gate is COMPLETION, not absence-of-failure (trio's rehearsal
    # proved the old shape on 2026-12-04: a dead world leaves zero failed
    # verdicts and this gate passed the corpse). Neutral to a successful
    # flight - that one reaches 'done' with zero fails either way.
    if fails or w.stage != "done":
        print(
            f"the flight ended at stage {w.stage!r} - never 'done'; verdicts failed: {len(fails)}"
        )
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
    """The pointing angle for one PAIR of truth frames, or None if unpaired.

    SAME_SECOND_S is the whole law (its comment carries the 137-deg story):
    the deputy moves ~7.5 km per second, so a late frame is not a blurry
    measurement, it is a measurement of a DIFFERENT geometry. An unpaired
    second is a gap - the witness scores pairs or it scores nothing.
    """
    if deputy_frame is None or abs(deputy_frame[0] - chief_frame[0]) > SAME_SECOND_S:
        return None
    # truth slots 7..9 are the MRP sigma_BN (the EDS field is 4-wide but the
    # encoder writes 3 - the burn ledger's offset is that padding's fault,
    # sim/burn_probe.py)
    return pointing_angle_rad(chief_frame[7:10], chief_frame[1:4], deputy_frame[1:4])


def _rv(frame: Sequence[float]) -> tuple[list[float], list[float]]:
    """Position and velocity out of the 22-double truth frame (hohmann's law)."""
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
