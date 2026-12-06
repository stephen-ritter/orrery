"""TRIO_RV: a GEO station pair holds 300 m; a pursuer climbs 80 km onto its no-drift ellipse.

Three vehicles, one world. The chief and deputy ride the same 42,164 km
circle 300 m apart along-track - a Clohessy-Wiltshire equilibrium (zero
radial offset, zero relative rate): the hold is PASSIVE, nobody
stations-keeps. The pursuer is born 80 km below on the same plane and
climbs on two ground-computed ATS legs: burn 1 (tag T1 = 60.0 s, +Y pair,
F1 seconds on a secant so the coast apoapsis is EXACTLY RG + A) raises the
ellipse to the station circle plus 100 m; burn 2 (tag t2, -Y pair) closes
the no-drift condition kappa = 0 and the arrival residuals C1/C2 at the
burn-2 window's end. From there the pursuer coasts FREE in the classic
in-plane 2:1 relative ellipse - ~100.6 m radial x ~201 m along-track,
period the deputy's - and the world-side gaze law (``sim.gaze``, engaged
at t_arr by the bench) steers the camera boresight onto the deputy.

Everything the ground decides, it decides BEFORE the first command, from
two-body arithmetic and the solver's own Verlet chain (``plan`` re-runs
the stage-1 secant and the stage-2 kappa-nulling secant at the lattice
winner - the lattice itself is declared, not re-searched: 3,168 solvable
(t2, LEG2_S) candidates were scored on 2026-12-04 and the winner is the
tightest; re-searching it would price a second's flight with an hour of
arithmetic and add nothing a witness can see).

The burn axes are body +/-Y and inertial +/-Y for ALL time on purpose:
the pursuer is born with the one non-identity attitude in the fleet,
sigma_BN = MRP of R_y(-90 deg), which holds Y_B = inertial Y forever
(both nozzles ride exact body axes, l = 1, no tilt penalty) and puts
-Z_B at +X-hat = nadir at the arrival angle pi - the zero-slew gaze
engage. The gaze law keys ROLL to the orbit normal; the birth attitude
keys it to the burn axis; the two disagree by 90 deg at engage, and the
verdicts never see it, because pointing measures the boresight-against-
LOS angle and a roll about the boresight moves neither. The wheels eat
the slew in ~90 s (the gains were tuned for exactly this offset).

The witness is NARROWED by owner ruling (2026-12-04): the flight watches
the arrival geometry plus a 300 s arc - bands, pointing, ledgers, the
kappa residual. Closure and multi-period boundedness are carried by the
ground model (3-period separation [100.6, 205.6] m, true-vs-CW agreement
2.2 mm, osculating a - RG = -0.24 mm) and journalled as model-verified,
not flight-witnessed; a 12 h flight cannot watch its own periodicity.

The tag law rides the composer's (``sim.ats_compose``): absolute seconds,
a fraction at 1/65536 s encoded by FLOOR - t2 = 43,081.3 lands as
(43081, 19660) = 43,081.29998779..., 12 microseconds EARLY, never late.
On the 0.1 s tick grid the burn windows are the same tick sets the exact
tags give, and the witness measures the wire either way. The ceiling is
65535 s: t2 fits with an order of magnitude to spare.

The pairing law is TIGHTER than the rendezvous one, and the geometry
says why: at 100 m standoff the deputy travels 3,074 m per second, so a
0.15 s frame skew is a 461 m LIE - four standoffs. Truth frames for all
instances ride the world's one clock and publish on the same tick, so
the witness pairs at 1 microsecond or scores nothing.
"""

from __future__ import annotations

import argparse
import functools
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
    LegLedger,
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
BUS_KG = 150.0  # kg - the pursuer's declared bus
TANK_KG = 8.0  # kg - the plan prices 0.470 kg; the tank is margin, not need
M0_KG = BUS_KG + TANK_KG  # kg - the mass every price sees at birth

RG = 42164.0e3  # m - the station circle (chief AND deputy)
RL = RG - 80.0e3  # m - the pursuer's birth circle, 80 km below
A_M = 100.0  # m - the arrival ellipse's radial scale; RT is the coast apoapsis
RT = RG + A_M  # m - the station circle plus A: where burn 1 aims the apoapsis
SEP_CD = 300.0  # m - the chief's along-track lead of the deputy: the passive hold

T1 = 60.0  # s - the first tag (the ladder demonstrably completes by sim t~16)
LEG1_S = 4.6  # s - leg 1: 46 ticks at the 0.1 s dynamics step, whole by construction
OFF_S = 0.1  # s - the tick law's offset: a tag fires on [tag+OFF, tag+OFF+D)
TICK_S = 0.1  # s - the fsw/dynamics step the burn allocator spends on

# THE LATTICE WINNER, declared and not re-searched (2026-12-04): the
# (t2, LEG2_S) lattice over [t_apo - 14, t_apo + 74] x {3.8 .. 5.6} on the
# 0.1 s grid found 3,168 solvable candidates; this one carries the
# tightest C1/C2/kappa score. plan() re-solves F2 at it - the arithmetic
# the verdicts witness - which is all a flight can check.
T2 = 43081.3  # s - the second tag (FLOOR-encoded: (43081, 19660))
LEG2_S = 5.5  # s - leg 2: 55 ticks, whole by construction

ATS_NAME = "SC.ATS_TBL1"
ATS_FILE = "sc_ats_trio.tbl"  # 16 chars: the craft keeps 19

# the burn axes: body AND inertial +/-Y for all time (the R_y(-90 deg)
# birth holds Y_B = inertial Y; burn 1 rides prograde at angle ~0 = +Y,
# burn 2 rides prograde at the apsis line angle ~pi = -Y)
AXIS1: tuple[float, float, float] = (0.0, 1.0, 0.0)
AXIS2: tuple[float, float, float] = (0.0, -1.0, 0.0)

# verdict bands - every one priced from the model, none from a hope:
POINTING_MAX_RAD = 0.020  # rad - 80% of the camera's half-FOV (the gaze law's band)
SEP_MIN_M = 50.0  # m - closer than this and the climb flew a crash
SEP_MAX_M = 150.0  # m - the arc lives at ~100.6 m through its first 300 s
KAPPA_MAX = 1.0e-4  # m/s - the no-drift residual: over the window this is
#     3 cm against a 100 m band, and the model itself says 2e-12
E_CIRCULAR_MAX = 1.0e-4  # - the post-burn orbit is circular to 2.4e-6; the
#     transfer ellipse it left sits at ~9.5e-4, so the band separates the two
E_BORN_MAX = 1.0e-7  # - both stations and the birth circle are circular by construction
HOLD_MAX_DEV_M = 5.0  # m - the passive hold's worst chief-deputy deviation
SETTLE_S = 2.0  # s wall - HK and truth catch a door-close word
CIRCLE_WINDOW_S = 300.0  # s of arc the witness owns (owner's narrowed ruling)
ROLL_SETTLE_S = 120.0  # s - the 90 deg roll slew gets this (gains settle ~90 s)
#     before the POINTING verdict samples; the ARC verdicts own the whole window
PAIR_TOL_S = 1.0e-6  # s - the pairing law: same tick or no verdict (see module doc)
COAST_PRINT_S = 1800.0  # s between coast lines: a 12 h coast is not a shout-fest


@dataclass
class TableRung:
    """One rung of THIS mission's table ladder: word, command, silence.

    The dataclass mirrors Hohmann's and rendezvous's on purpose - the
    ceremony is identical - but it is a SEPARATE class, because a borrowed
    ladder loads another mission's filename (the 2026-12-02 bench story,
    carried verbatim in ``rendezvous_ats.build_ladder``).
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

    Two laws, both earned: the ladder loads THE FILE ITS OWN CLIENT LANDED
    (names, not habits), and validate accepts only the counts THIS image
    implies - a wrong table can still load and still validate; it can no
    longer pass for the right one. The craft counts each command with its
    ATS entry header: byte count = n_cmds x (ATS_HDR_BYTES + packet).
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


# ------------------------------------------------------------------ the plan's arithmetic


def _n(r: float) -> float:
    """Circular mean motion at radius ``r`` [rad/s]."""
    return math.sqrt(MU / r**3)


def _propagate(
    t0: float,
    s0: tuple[float, float, float, float],
    h: float,
    burns: list[tuple[float, float, float, float, float]],
    m0: float,
    t_end: float,
) -> tuple[float, float, float, float]:
    """The solver's Verlet chain, step for step: plan and receipt are one arithmetic.

    Mirrors the winning solve's propagator exactly - same step order, same
    linear mass loss inside each burn window ``(ws, we, fx, fy, mdot)`` -
    because the F1/F2 the plan carries must be the F1/F2 the solve measured,
    to the printed digit, or the ground would be flying a different mission
    than it proved.
    """
    x, y, vx, vy = s0
    nsteps = round((t_end - t0) / h)
    h2 = 0.5 * h * h
    t = t0
    for i in range(nsteps):
        m = m0
        for ws, we, _fx, _fy, md in burns:
            if t > ws:
                m -= md * min(t - ws, we - ws)
        rn2 = x * x + y * y
        rn = math.sqrt(rn2)
        g = -MU / (rn2 * rn)
        ax = g * x
        ay = g * y
        for ws, we, fx, fy, _md in burns:
            if ws <= t < we:
                ax += fx / m
                ay += fy / m
        nx = x + vx * h + ax * h2
        ny = y + vy * h + ay * h2
        t1 = t + h
        m1 = m0
        for ws, we, _fx, _fy, md in burns:
            if t1 > ws:
                m1 -= md * min(t1 - ws, we - ws)
        rn2 = nx * nx + ny * ny
        rn = math.sqrt(rn2)
        g = -MU / (rn2 * rn)
        axb = g * nx
        ayb = g * ny
        for ws, we, fx, fy, _md in burns:
            if ws <= t1 < we:
                axb += fx / m1
                ayb += fy / m1
        vx += 0.5 * (ax + axb) * h
        vy += 0.5 * (ay + ayb) * h
        x, y = nx, ny
        t = t0 + (i + 1) * h
    return (x, y, vx, vy)


def _burn1_window(f1: float) -> tuple[float, float, float, float, float]:
    """Leg 1's window and mass rate: +Y force, linear loss at F/(Isp g0)."""
    return (T1 + OFF_S, T1 + OFF_S + LEG1_S, 0.0, f1, f1 / (ISP_S * G0))


def _mass_after_leg1(f1: float) -> float:
    """The mass the coast starts with: M0 less the leg-1 price."""
    return M0_KG - (f1 / (ISP_S * G0)) * LEG1_S


def _pursuer_birth() -> tuple[float, float, float, float, float]:
    """The pursuer's declared birth state, derived - the TOML copies these digits.

    Born at angle -n_p * T1 on the RL circle at circular speed, so at the
    burn-1 second the body is back at angle ~0 and its +Y axis is exact
    prograde; the R_y(-90 deg) attitude holds it there for all time.
    """
    np_ = _n(RL)
    th = -np_ * T1
    v = math.sqrt(MU / RL)
    return (RL * math.cos(th), RL * math.sin(th), -v * math.sin(th), v * math.cos(th), th)


def _coast_apo(f1: float, h: float = 0.1) -> tuple[float, float]:
    """Birth -> leg 1 -> coast; the (t, r) of the apoapsis (rdot sign change)."""
    b1 = _burn1_window(f1)
    x, y, vx, vy = _propagate(0.0, _pursuer_birth()[:4], h, [b1], M0_KG, T1 + OFF_S + LEG1_S)
    t = T1 + OFF_S + LEG1_S
    h2 = 0.5 * h * h
    prev_rdot: float | None = None
    pt = pr = 0.0
    nsteps = round((46000.0 - t) / h)
    for _ in range(nsteps):
        rn2 = x * x + y * y
        rn = math.sqrt(rn2)
        g = -MU / (rn2 * rn)
        ax = g * x
        ay = g * y
        nx = x + vx * h + ax * h2
        ny = y + vy * h + ay * h2
        rn2 = nx * nx + ny * ny
        rn = math.sqrt(rn2)
        g = -MU / (rn2 * rn)
        axb = g * nx
        ayb = g * ny
        vx += 0.5 * (ax + axb) * h
        vy += 0.5 * (ay + ayb) * h
        x, y = nx, ny
        t += h
        rdot = x * vx + y * vy
        if prev_rdot is not None and prev_rdot > 0.0 >= rdot and t > 1000.0:
            fr = prev_rdot / (prev_rdot - rdot)
            r_apo = pr + (math.hypot(x, y) - pr) * fr
            t_apo = pt + (t - pt) * fr
            return (t_apo, r_apo)
        prev_rdot = rdot
        pt, pr = t, math.hypot(x, y)
    raise RuntimeError("the coast never reached its apoapsis")


def _rel_state(
    t: float,
    s: tuple[float, float, float, float],
    theta_dep: float,
    n: float,
    v_c: float,
) -> tuple[float, float, float, float]:
    """The relative state in the deputy's rotating frame [m, m, m/s, m/s]."""
    x, y, vx, vy = s
    th = theta_dep + n * t
    c, s_ = math.cos(th), math.sin(th)
    xr0 = x - RG * c
    yr0 = y - RG * s_
    xr = xr0 * c + yr0 * s_
    yr = -xr0 * s_ + yr0 * c
    vrx = vx + v_c * s_
    vry = vy - v_c * c
    xdot = vrx * c + vry * s_ + n * yr
    ydot = -vrx * s_ + vry * c - n * xr
    return xr, yr, xdot, ydot


def _resid(t2: float, d2: float, f2: float, coast: tuple, m1: float, n: float, v_c: float) -> dict:
    """One (t2, LEG2_S, F2) trial: the arrival state and the residuals it leaves."""
    b2 = (t2 + OFF_S, t2 + OFF_S + d2, 0.0, -f2, -f2 / (ISP_S * G0))
    s = _propagate(t2, coast, 0.05, [b2], m1, t2 + OFF_S + d2)
    t_arr = t2 + OFF_S + d2
    rn = math.hypot(s[0], s[1])
    th_a = math.atan2(s[1], s[0])
    theta_dep = th_a - n * t_arr
    xr, yr, xd, yd = _rel_state(t_arr, s, theta_dep, n, v_c)
    return dict(
        C1=rn - RT,
        C2=(s[2] * s[0] + s[3] * s[1]) / rn,
        kappa=yd + 2.0 * n * xr,
        x=xr,
        y=yr,
        xd=xd,
        yd=yd,
        t_arr=t_arr,
        theta_dep=theta_dep,
        th_arr=math.degrees(th_a) % 360.0,
        rn=rn,
    )


def _solve_kappa(
    t2: float, d2: float, coast: tuple, m1: float, n: float, v_c: float
) -> tuple[float, dict] | None:
    """The F2 secant that nulls kappa at (t2, LEG2_S) - the solver's own brackets."""
    ra_ = _resid(t2, d2, 30.0, coast, m1, n, v_c)
    rb_ = _resid(t2, d2, 60.0, coast, m1, n, v_c)
    if ra_["kappa"] * rb_["kappa"] > 0:
        return None
    fa, fb = 30.0, 60.0
    for _ in range(8):
        fm = fa - ra_["kappa"] * (fb - fa) / (rb_["kappa"] - ra_["kappa"])
        fm = min(max(fm, 5.0), 60.0)
        rm = _resid(t2, d2, fm, coast, m1, n, v_c)
        if ra_["kappa"] * rm["kappa"] > 0:
            fa, ra_ = fm, rm
        else:
            fb, rb_ = fm, rm
        if abs(rm["kappa"]) < 1e-12 or abs(fb - fa) < 1e-10:
            break
    return fb, rb_


@dataclass(frozen=True)
class Plan:
    """The whole mission as arithmetic: two legs, one phase, one engage second."""

    f1: float
    d1: float
    t2: float
    d2: float
    f2: float
    t_apo: float
    t_arr: float
    theta_dep: float
    theta_chief: float
    c1: float
    c2: float
    kappa: float
    i1: float
    i2: float
    kg: float
    n: float
    t: float
    rel: tuple[float, float, float, float]  # (xr, yr, xdot, ydot) at arrival


@functools.cache
def plan() -> Plan:
    """The mission from the declared constants; no truth enters here.

    Stage 1 re-runs the F1 secant (coast apoapsis == RG + A, bracket
    [40, 60] N, 14 iterations, h = 0.1). Stage 2 propagates the coast to
    the lattice winner at h = 0.05 and re-solves F2 by secant until
    kappa = 0 at the burn-2 window's end, reading C1/C2 and the deputy's
    birth angle off the arrival state. Cached: the arithmetic runs once
    per process, and the tests re-derive it without paying twice.
    """
    n = _n(RG)
    v_c = n * RG

    # ---- stage 1: F1 so the coast apoapsis is exactly RG + A
    fa, fb = 40.0, 60.0
    ra = _coast_apo(fa)[1] - RT
    rb = _coast_apo(fb)[1] - RT
    for _ in range(14):
        fm = min(max(fa - ra * (fb - fa) / (rb - ra), 5.0), 60.0)
        _t_apo, r_apo = _coast_apo(fm)
        rm = r_apo - RT
        if abs(rm) < 1e-3:
            fa = fb = fm
            break
        if ra * rm > 0:
            fa, ra = fm, rm
        else:
            fb, rb = fm, rm
    f1 = 0.5 * (fa + fb)
    t_apo, _r_apo = _coast_apo(f1)

    # ---- stage 2: the coast to the lattice winner, then the F2 secant
    m1 = _mass_after_leg1(f1)
    s_end1 = _propagate(
        0.0, _pursuer_birth()[:4], 0.05, [_burn1_window(f1)], M0_KG, T1 + OFF_S + LEG1_S
    )
    coast = _propagate(T1 + OFF_S + LEG1_S, s_end1, 0.05, [], m1, T2)
    sol = _solve_kappa(T2, LEG2_S, coast, m1, n, v_c)
    if sol is None:
        raise RuntimeError("the lattice winner does not solve: kappa will not null at (t2, LEG2_S)")
    f2, r = sol

    return Plan(
        f1=f1,
        d1=LEG1_S,
        t2=T2,
        d2=LEG2_S,
        f2=f2,
        t_apo=t_apo,
        t_arr=r["t_arr"],
        theta_dep=r["theta_dep"],
        theta_chief=r["theta_dep"] + SEP_CD / RG,
        c1=r["C1"],
        c2=r["C2"],
        kappa=r["kappa"],
        i1=f1 * LEG1_S,
        i2=f2 * LEG2_S,
        kg=(f1 * LEG1_S + f2 * LEG2_S) / (ISP_S * G0),
        n=n,
        t=2.0 * math.pi / n,
        rel=(r["x"], r["y"], r["xd"], r["yd"]),
    )


def gaze_engage_s() -> float:
    """The absolute second the world must start the stare - one arithmetic, two doors.

    The engage is t_arr: the burn-2 window has just closed (FLOOR'd tag:
    the last thrust tick ends at 43,086.89998..., the frame at 43,086.9
    carries no thrust), the boresight is already on the deputy's LOS, and
    the wheels own everything from here.
    """
    return plan().t_arr


# the birth states the scenario declares (sim/scenarios/trio_rv.toml); the
# offline test re-derives every digit from plan() and refuses drift.
def pursuer_birth() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The pursuer's declared birth state, derived - the TOML copies these digits."""
    x, y, vx, vy, _th = _pursuer_birth()
    return ((x, y, 0.0), (vx, vy, 0.0))


def deputy_birth() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The deputy's declared birth state, derived - the TOML copies these digits."""
    th = plan().theta_dep
    v_c = plan().n * RG
    return (
        (RG * math.cos(th), RG * math.sin(th), 0.0),
        (-v_c * math.sin(th), v_c * math.cos(th), 0.0),
    )


def chief_birth() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The chief's declared birth state, derived - the TOML copies these digits."""
    th = plan().theta_chief
    v_c = plan().n * RG
    return (
        (RG * math.cos(th), RG * math.sin(th), 0.0),
        (-v_c * math.sin(th), v_c * math.cos(th), 0.0),
    )


@dataclass
class Watch:
    """The flight's mutable story, stage by stage, with the arc's tallies."""

    stage: str = "sense"
    mark: int = 0
    due_at: float = 0.0
    last_pull: float = 0.0
    starts: int = 0
    reloads: int = 0
    leg1_done: bool = False
    leg1_verdict: bool = False
    acts: int = 0  # activate re-offers (a silent rung deadline re-offers, then names the words)
    coast_mark: float = 0.0
    settle_at: float = 0.0
    circle_stop: float = float("inf")
    pointed_from: float = float("inf")
    worst_pointing: float = 0.0
    worst_at: float = 0.0  # sim-second of the worst aim, for the autopsy
    min_sep: float = float("inf")
    max_sep: float = 0.0
    samples: int = 0
    held_samples: int = 0
    hold_worst_dev: float = 0.0
    trace: list[tuple[float, float]] = field(default_factory=list)  # (sim-s, rad)/30 s
    last_rel: tuple[float, float] = (0.0, 0.0)


def _rv(frame: Sequence[float]) -> tuple[list[float], list[float]]:
    """Position and velocity out of the 22-double truth frame (hohmann's law)."""
    return list(frame[1:4]), list(frame[4:7])


def _eccentricity(frame: Sequence[float]) -> float:
    """The osculating eccentricity of one truth frame's orbit."""
    r, v = _rv(frame)
    rn = math.sqrt(sum(c * c for c in r))
    e_vec = [
        (sum(c * c for c in v) / MU - 1.0 / rn) * r[i]
        - (sum(a * b for a, b in zip(r, v, strict=True)) / MU) * v[i]
        for i in range(3)
    ]
    return math.sqrt(sum(c * c for c in e_vec))


def _radial_rate(frame: Sequence[float]) -> float:
    """The radial rate r dot v over |r| - the climb's voice on rising."""
    r, v = _rv(frame)
    return sum(a * b for a, b in zip(r, v, strict=True)) / math.sqrt(sum(c * c for c in r))


def _separation(a: Sequence[float], b: Sequence[float]) -> float:
    return math.dist(a[1:4], b[1:4])


def _paired(a: Sequence[float], b: Sequence[float]) -> bool:
    """The pairing law: same tick or no verdict (the module doc carries the why)."""
    return abs(a[0] - b[0]) <= PAIR_TOL_S


def _kappa_residual(
    pursuer: Sequence[float], deputy: Sequence[float], n: float
) -> tuple[float, float, float]:
    """(kappa, xr, yr) from the TWO truth frames, in the deputy's own frame.

    The no-drift condition, measured off the wire: project the pursuer
    relative to the deputy into the deputy's rotating frame and read
    kappa = ydot + 2 n x_r. The deputy's own angle and rate come from its
    truth state - the witness reads the wire, never a constant.
    """
    xd, yd_ = deputy[1], deputy[2]
    rn = math.hypot(xd, yd_)
    c, s = xd / rn, yd_ / rn
    xr0 = pursuer[1] - deputy[1]
    yr0 = pursuer[2] - deputy[2]
    xr = xr0 * c + yr0 * s
    yr = -xr0 * s + yr0 * c
    # the deputy's own rate rides its truth velocity - reading the wire means
    # NOT adding the n*RG constant the ground model's rel_state carries (the
    # cross-check test caught exactly that double-count: it read -v_c back)
    vrx = pursuer[4] - deputy[4]
    vry = pursuer[5] - deputy[5]
    ydot = -vrx * s + vry * c - n * xr
    return ydot + 2.0 * n * xr, xr, yr


def _pointing_sample(pursuer: Sequence[float], deputy: Sequence[float]) -> float | None:
    """The pointing angle for one PAIR of truth frames, or None if unpaired."""
    if not _paired(pursuer, deputy):
        return None
    # truth slots 7..9 are the MRP sigma_BN (the EDS field is 4-wide but the
    # encoder writes 3 - the burn ledger's offset is that padding's fault)
    return pointing_angle_rad(pursuer[7:10], pursuer[1:4], deputy[1:4])


def main(argv: list[str] | None = None) -> int:
    """Fly the trio and grade it; returns the process exit code."""
    ap = argparse.ArgumentParser(description="ground plan and verdicts for the TRIO_RV rung")
    ap.add_argument("--instance", type=int, default=2, help="the pursuer's fleet port block")
    ap.add_argument(
        "--max-wall",
        type=float,
        default=18000.0,
        help="wall-clock budget in seconds (the flight is ~12 h of sim at "
        "~0.21 s/sim-s; a rehearsal caps this to its own duration)",
    )
    ap.add_argument(
        "--silence-s",
        type=float,
        default=240.0,
        help="wall seconds the world's truth clock may freeze (or never start) "
        "before the flight is called dead - the world ticks at 10 Hz, so a "
        "freeze of minutes is a corpse, not a pause (default 240; a "
        "rehearsal lowers this to prove the door)",
    )
    ap.add_argument(
        "--print-tag",
        action="store_true",
        help="print the gaze engage second the world flag needs, and leave",
    )
    args = ap.parse_args(argv)
    if args.print_tag:
        print(f"{gaze_engage_s():.1f}")
        return 0

    pl = plan()
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    send_hk = pkts["FCS_SEND_HK"]

    seq = AtsSequence()
    seq.add(T1, burn_packet(pkts, pl.f1, pl.d1, AXIS1))
    seq.add(pl.t2, burn_packet(pkts, pl.f2, pl.d2, AXIS2))
    image = seq.image(description="orrery trio: GEO climb onto the no-drift ellipse")

    # THE LADDER IS THIS MISSION'S OWN, sized by the image above: it loads
    # the file this client lands, and the craft's counts must read this
    # table back (the per-entry header counts, twice over the one writer).
    rungs, ladder_next = build_ladder(
        len(seq.entries),
        sum(ATS_HDR_BYTES + len(packet) for _, packet in seq.entries),
    )

    block = ports(args.instance)
    chief_blk = ports(0)
    deputy_blk = ports(1)
    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = BurnLog(pkts)
    pursuer = TruthWatcher(f"tcp://127.0.0.1:{block.truth}")
    # The world's applied books, cut per leg (burn_probe.Ledger law: a total
    # books clean while one leg robs the other - 2026-12-05 priced 0.4703 kg
    # and flew 0.5150 kg with the TOTAL impulse inside band).
    ledger = LegLedger(with_fuel=True)
    chief = TruthWatcher(f"tcp://127.0.0.1:{chief_blk.truth}")
    deputy = TruthWatcher(f"tcp://127.0.0.1:{deputy_blk.truth}")
    print(
        f"ground plan: F1 {pl.f1:.6f} N x {pl.d1} s (I1 {pl.i1:.2f} N s), "
        f"F2 {pl.f2:.6f} N x {pl.d2} s (I2 {pl.i2:.2f} N s); tags T1={T1} T2={pl.t2}; "
        f"fuel {pl.kg:.4f} kg of {TANK_KG}; t_arr {pl.t_arr:.1f}; "
        f"theta_dep {pl.theta_dep:.12f}; C1 {pl.c1:+.4f} m, C2 {pl.c2:+.2e} m/s, "
        f"kappa {pl.kappa:+.1e} - the no-drift ellipse"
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

    deadline = time.monotonic() + args.max_wall  # 12 h of coast WILL NOT hurry
    # the silence door: a dead world (or a lockstep stall) freezes the truth
    # clock, and spinning to the wall cap would burn hours to say what one
    # frozen minute already proved. 240 s of no advance is a corpse at 10 Hz.
    last_sim_t = -math.inf
    last_frame_wall = time.monotonic()
    try:
        while time.monotonic() < deadline and w.stage not in ("done", "stuck"):
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.2))
            pursuer.poll()
            chief.poll()
            deputy.poll()
            now = time.monotonic()
            if now - w.last_pull >= 1.0:
                client.send_packet(build_cmd(send_hk.msgid, 0))
                w.last_pull = now
            if pkt is not None:
                log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            latest = pursuer.latest
            if latest is not None:
                ledger.observe(latest)
            if latest is None:
                if now - last_frame_wall > args.silence_s:
                    print(
                        f"the world never sent a truth frame within "
                        f"{args.silence_s:.0f} s - the flight is dead"
                    )
                    w.stage = "stuck"
                continue
            if latest[0] > last_sim_t + 1e-9:
                last_sim_t = latest[0]
                last_frame_wall = now
            elif now - last_frame_wall > args.silence_s:
                print(
                    f"the world's clock froze at t={last_sim_t:.1f} for "
                    f"{now - last_frame_wall:.0f} s - the flight is dead"
                )
                w.stage = "stuck"
                continue  # the dispatch below has no 'stuck' handler BY DESIGN
            stage = w.stage
            sim_t = latest[0]
            rn = math.sqrt(sum(c * c for c in latest[1:4]))
            e_now = _eccentricity(latest)

            # the passive hold: chief-deputy separation, sampled every frame
            if (
                chief.latest is not None
                and deputy.latest is not None
                and _paired(chief.latest, deputy.latest)
            ):
                cd_sep = _separation(chief.latest, deputy.latest)
                w.hold_worst_dev = max(w.hold_worst_dev, abs(cd_sep - SEP_CD))
                w.held_samples += 1

            if stage == "sense":
                if (
                    log.last_hk is not None
                    and abs(latest[FUEL_REMAINING] - TANK_KG) < 1e-9
                    and chief.latest is not None
                    and deputy.latest is not None
                ):
                    sep0 = _separation(chief.latest, deputy.latest)
                    e_dep = _eccentricity(deputy.latest)
                    require(
                        int(hk_field(log, "mode")) == 0
                        and int(hk_field(log, "burn_state")) == 0
                        and e_now < E_BORN_MAX
                        and abs(rn - RL) < 1.0e3
                        and e_dep < E_BORN_MAX
                        and abs(math.sqrt(sum(c * c for c in deputy.latest[1:4])) - RG) < 1.0e3
                        and 295.0 < sep0 < 305.0,
                        f"sense: door idle, chaser born circular 80 km low (e={e_now:.1e}, "
                        f"r={rn / 1e3:.3f} km), deputy circular on the station circle "
                        f"(e={e_dep:.1e}), the pair holds {sep0:.2f} m - the passive CW "
                        f"equilibrium - tank OPEN at {latest[FUEL_REMAINING]:.3f} kg",
                    )
                    try:
                        token = cf_put.login()
                        with tempfile.TemporaryDirectory(prefix="ats_trio_") as ground:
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
                    # a rung's silence is a mystery until the craft's own
                    # words are on the table: name the last ones it said.
                    # (rehearsal 2026-12-04: activate went silent for the
                    # full 25 s and the client failed WITHOUT knowing what
                    # the craft answered - a blind verdict is not a verdict.)
                    recent = [
                        t for t in (log.texts.get(key, "") for key in log.events[w.mark :]) if t
                    ][-6:]
                    if stage == "activate" and w.acts < 3:
                        # the established cure's shape: offer again. A lost
                        # uplink command is the one silence a re-send repairs;
                        # the mark stays put, so a LATE word from the first
                        # offer still matches.
                        w.acts += 1
                        print(
                            f"{stage}: no word within {RUNG_WAIT:.0f} s - re-offering "
                            f"activate ({w.acts}/3); craft's recent words: "
                            + (" | ".join(recent[-3:]) if recent else "(none)")
                        )
                        client.send_packet(tbl_activate(pkts["CFE_TBL"], ATS_NAME))
                        rung.deadline = now + RUNG_WAIT
                        continue
                    print(
                        f"{stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    for line in recent:
                        print(f"    craft said: {line}")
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
                if w.leg1_done and sim_t < pl.t2 and latest[IMPULSE] > pl.i1 + 2.0:
                    require(
                        False,
                        f"impulse rose past leg 1's price mid-coast (t={sim_t:.0f}, "
                        f"{latest[IMPULSE]:.1f} N s): a third burn lit unasked",
                    )
                    w.stage = "stuck"
                done = log.count(FCS_APP, EVS_FCS_BURN_DONE_EID)
                if done >= 1 and hk_field(log, "last_id") == 1 and not w.leg1_done:
                    # The WORD outruns the LEDGER: the craft says "complete"
                    # when its own clock closes the quota, but the world's last
                    # tick reaches a truth frame on another channel - and a read
                    # at word-arrival caught the frame one tick short (measured
                    # 2026-12-04: 225.9 vs 230.9 N s on IDENTICAL firmware, the
                    # difference being only which truth frame the read caught).
                    # So the word only arms the settle; the verdict waits for
                    # sim-time past the window's close, where the ledger cannot
                    # move - burn-2-read's discipline, made deterministic.
                    w.leg1_done = True
                    w.settle_at = now + SETTLE_S
                if (
                    w.leg1_done
                    and not w.leg1_verdict
                    and now >= w.settle_at
                    and sim_t >= T1 + OFF_S + pl.d1 + 2.0
                ):
                    w.leg1_verdict = True
                    ledger.declare(1, pl.i1, pl.i1 / (ISP_S * G0))
                    ledger.close(1, latest)
                    print(ledger.report("1", 1))
                    require(
                        abs(latest[IMPULSE] - pl.i1) < 1.0
                        and latest[FUEL_STARVED] == 0.0
                        and latest[FUEL_THROTTLED] == 0.0,
                        f"leg 1 fired on its tag with full authority: {latest[IMPULSE]:.1f} "
                        f"N s of {pl.i1:.1f} (F1 {pl.f1:.3f} N for {pl.d1} s); the +Y pair "
                        f"raises the coast apoapsis to exactly RG + A",
                    )
                if sim_t - w.coast_mark >= COAST_PRINT_S:
                    w.coast_mark = sim_t
                    rdot = _radial_rate(latest)
                    cd = (
                        f" cd {math.dist(chief.latest[1:4], deputy.latest[1:4]):.3f} m"
                        if chief.latest is not None and deputy.latest is not None
                        else " cd -"
                    )
                    print(
                        f"coast: t={sim_t:.0f} s r={rn:.0f} m rdot={rdot:+.3f} m/s{cd} "
                        f"truth_frames={pursuer.frames}"
                    )
                if done >= 2 and hk_field(log, "last_id") == 2:
                    w.settle_at = now + SETTLE_S
                    w.stage = "burn-2-read"
                continue

            if stage == "burn-2-read":
                if now < w.settle_at:
                    continue
                ledger.declare(2, pl.i2, pl.i2 / (ISP_S * G0))
                # last era of the flight: close on the stage's settle (armed on
                # the craft's second DONE word, waited SETTLE_S), not mid-burn.
                ledger.close(2, latest, force=True)
                require(
                    abs(latest[IMPULSE] - (pl.i1 + pl.i2)) < 2.0,
                    f"leg 2 fired on the plan's second and bought full service: "
                    f"{latest[IMPULSE]:.1f} N s total (plan {pl.i1 + pl.i2:.1f})",
                )
                require(
                    abs(latest[FUEL_REMAINING] - (TANK_KG - latest[FUEL_SPENT])) < 1e-9
                    and abs(latest[FUEL_SPENT] - pl.kg) < 0.05,
                    f"fuel BUDGETED the climb: {latest[FUEL_SPENT]:.4f} kg bought both "
                    f"legs (plan {pl.kg:.4f}), {latest[FUEL_REMAINING]:.3f} kg left - books close",
                )
                print(ledger.report("2", 2))
                # The two legs' N s/kg rates side by side: the 2026-12-05
                # overshoot looked impossible from the totals alone (impulse
                # in band, fuel 9.5 % over). Rates make a hidden split speak.
                r1, r2 = ledger.records.get(1), ledger.records.get(2)
                if r1 and r2 and r1.get("settled") and r2.get("settled") and r1["impulse"] > 0:
                    print(
                        f"leg books: L1 {r1['impulse'] / r1['fuel']:.1f} N s/kg, "
                        f"L2 {r2['impulse'] / r2['fuel']:.1f} N s/kg "
                        f"(plan {(pl.i1 + pl.i2) / pl.kg:.1f})"
                    )
                require(
                    latest[FUEL_STARVED] == 0.0 and latest[FUEL_THROTTLED] == 0.0,
                    "the tank never argued with the plan: zero starved, zero throttled ticks",
                )
                require(
                    e_now < E_CIRCULAR_MAX,
                    f"THE CLIMB LANDED CIRCULAR: eccentricity {e_now:.2e} at the station "
                    f"circle (band {E_CIRCULAR_MAX:.0e}; the transfer ellipse it left sat "
                    f"at ~9.5e-4) with nobody deciding mid-flight",
                )
                w.stage = "arrival-read"
                continue

            if stage == "arrival-read":
                if deputy.latest is None or not _paired(latest, deputy.latest):
                    continue  # an unpaired second is a gap, not a verdict
                sep = _separation(latest, deputy.latest)
                kap, xr, yr = _kappa_residual(latest, deputy.latest, pl.n)
                require(
                    SEP_MIN_M < sep < SEP_MAX_M,
                    f"THE CLIMB ARRIVED: separation {sep:.2f} m at t={sim_t:.1f} - inside "
                    f"the arrival band [{SEP_MIN_M:.0f}, {SEP_MAX_M:.0f}] m, the ellipse's "
                    f"radial extreme",
                )
                require(
                    abs(kap) < KAPPA_MAX,
                    f"THE NO-DRIFT CONDITION: kappa = {kap:+.2e} m/s (band {KAPPA_MAX:.0e}, "
                    f"the model says {pl.kappa:+.1e}) at relative (x, y) = ({xr:+.2f}, "
                    f"{yr:+.2f}) m - the pursuer rides free, unpowered, around the deputy",
                )
                w.pointed_from = sim_t + ROLL_SETTLE_S
                w.circle_stop = sim_t + CIRCLE_WINDOW_S
                w.stage = "circling"
                continue

            if stage == "circling":
                if deputy.latest is not None and _paired(latest, deputy.latest):
                    sep = _separation(latest, deputy.latest)
                    w.min_sep = min(w.min_sep, sep)
                    w.max_sep = max(w.max_sep, sep)
                    kap, xr, yr = _kappa_residual(latest, deputy.latest, pl.n)
                    w.last_rel = (xr, yr)
                    if sim_t >= w.pointed_from:
                        ang = _pointing_sample(latest, deputy.latest)
                        if ang is not None:
                            if ang > w.worst_pointing:
                                w.worst_pointing, w.worst_at = ang, sim_t
                            # a worst-number-only verdict cannot be autopsied:
                            # WHEN is the whole investigation
                            if not w.trace or sim_t - w.trace[-1][0] >= 30.0:
                                w.trace.append((sim_t, ang))
                            w.samples += 1
                if sim_t >= w.circle_stop:
                    require(
                        w.samples > 100,
                        f"the arc was witnessed {w.samples} times over "
                        f"{CIRCLE_WINDOW_S:.0f} s of held geometry (pointing from "
                        f"t+{ROLL_SETTLE_S:.0f} s: the roll slew settles first)",
                    )
                    require(
                        SEP_MIN_M < w.min_sep and w.max_sep < SEP_MAX_M,
                        f"the ellipse held through the window: separation "
                        f"[{w.min_sep:.2f}, {w.max_sep:.2f}] m inside [{SEP_MIN_M:.0f}, "
                        f"{SEP_MAX_M:.0f}] m, relative state at the close "
                        f"({w.last_rel[0]:+.2f}, {w.last_rel[1]:+.2f}) m",
                    )
                    require(
                        w.worst_pointing < POINTING_MAX_RAD,
                        f"THE STARE HOLDS: worst aim error {math.degrees(w.worst_pointing):.3f}"
                        f" deg over the window, band {math.degrees(POINTING_MAX_RAD):.2f} deg "
                        "(80% of the camera's half-FOV) - the boresight rides the true LOS",
                    )
                    print(
                        "  aim trace, one sample per 30 sim-s (deg): "
                        + "  ".join(f"{t:.0f}s:{math.degrees(a):.2f}" for t, a in w.trace)
                    )
                    require(
                        w.hold_worst_dev < HOLD_MAX_DEV_M and w.held_samples > 100,
                        f"THE PAIR HELD ALL FLIGHT: chief-deputy deviation worst "
                        f"{w.hold_worst_dev:.3f} m over {w.held_samples} paired samples "
                        f"(band {HOLD_MAX_DEV_M:.0f} m) - the CW equilibrium is passive, "
                        f"nobody stations-keeps",
                    )
                    print(
                        f"TRIO CLOSED OPEN-LOOP: arrival {w.min_sep:.2f} m, arc "
                        f"[{w.min_sep:.2f}, {w.max_sep:.2f}] m, worst aim "
                        f"{math.degrees(w.worst_pointing):.3f} deg, {w.samples} witnessed "
                        f"frames; closure and multi-period boundedness are MODEL-VERIFIED "
                        f"(owner's narrowed witness, 2026-12-04)"
                    )
                    w.stage = "done"
                continue

            raise AssertionError(f"unknown stage {stage!r}")
    finally:
        client.close()

    # the exit gate is COMPLETION, not absence-of-failure: a world that died
    # mid-flight leaves zero failed verdicts (the later ones never ran) and
    # an empty pass would be the loudest lie this client could tell. The
    # rehearsal caught exactly that shape (2026-12-04): 300 sim-s of world,
    # client in 'watch', rc=0 and "TRIO CHECK PASSED" over a corpse.
    if fails or w.stage != "done":
        print(
            f"the flight ended at stage {w.stage!r} - never 'done'; verdicts failed: {len(fails)}"
        )
        for line in fails:
            print(f"  - {line}")
        print("TRIO CHECK FAILED")
        return 1
    print("TRIO CHECK PASSED: the pair held, the climb landed, the ellipse rides free")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
