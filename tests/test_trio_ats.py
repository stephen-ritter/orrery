"""The TRIO_RV rung, offline: the plan's arithmetic, the tag's floor, the drift doors.

Kinds of witness, none of which needs a craft, a socket, or the player:

* the GROUND PLAN re-runs the solver's own secants - the test pins the
  winning digits (the 2026-12-04 solve, journalled) and refuses a scenario
  TOML that drifted from them by more than a MICROMETRE: at GEO the deputy's
  born phase is the whole arrival, and a truncated digit is 42 m of phase;
* the TAG LAW is the composer's, re-checked here at the winner's own tag:
  FLOOR encoding never fires late, and on the 0.1 s tick grid the floor'd
  window is the SAME TICK SET the exact tag gives;
* the LADDER is this mission's own: the counts the craft must read back are
  the counts this image implies, and the file named is the file this client
  lands;
* the WITNESS MATH agrees with the PLAN MATH: the client's wire-side kappa
  projection, fed the plan's own arrival state, returns the plan's kappa -
  two code paths, one number;
* the BIRTH ATTITUDE is the burn frame: the one non-identity sigma holds
  Y_B = inertial Y (both nozzles on exact body axes) and -Z_B at the arrival
  nadir (the zero-slew gaze engage).
"""

from __future__ import annotations

import math
import tomllib
from pathlib import Path

import numpy as np

from sim.ats_compose import ATS_BUFF_BYTES, ATS_TAG_FRAC_SCALE, AtsSequence
from sim.gaze import mrp_to_q, q_to_matrix
from sim.trio_ats import (
    A_M,
    AXIS1,
    AXIS2,
    G0,
    ISP_S,
    LEG1_S,
    LEG2_S,
    M0_KG,
    OFF_S,
    RG,
    SEP_CD,
    T1,
    T2,
    TANK_KG,
    TICK_S,
    _kappa_residual,
    _paired,
    build_ladder,
    chief_birth,
    deputy_birth,
    gaze_engage_s,
    plan,
    pursuer_birth,
)

REPO = Path(__file__).resolve().parents[1]
SCENARIO = REPO / "sim" / "scenarios" / "trio_rv.toml"

_encode_tag_check = AtsSequence._encode_tag  # the composer's own law, tested at the winner's tag

# the winning solve's printed digits (2026-12-04, geo_solve -> geo_best.json):
# the pin these tests refuse to let the ground drift from.
SOLVED = {
    "f1": 50.203275015694224,
    "f2": 41.8621787723079,
    "t2": 43081.3,
    "t_apo": 43081.745970576994,
    "t_arr": 43086.9,
    "theta_dep": -6.283096629885397,
    "c1": 0.6482588648796082,
    "c2": -0.00012764640085638273,
    "kappa": 1.9273714568779354e-12,
    "i1": 230.93506507219342,
    "i2": 230.24198324769344,
    "fuel": 0.4702697132250941,
}


def test_plan_rederives_the_solved_digits() -> None:
    """The plan IS the solve: every winner digit re-derived, to the printed precision."""
    pl = plan()
    for key, want in SOLVED.items():
        if key == "fuel":
            continue
        got = getattr(pl, key)
        assert abs(got - want) <= 1e-9 * max(abs(want), 1e-12), key
    assert abs(pl.kg - SOLVED["fuel"]) <= 1e-12
    assert pl.d1 == LEG1_S and pl.d2 == LEG2_S
    assert pl.t_arr == T2 + OFF_S + LEG2_S  # the arrival IS the burn-2 window's end


def test_plan_is_the_no_drift_condition() -> None:
    """Kappa = 0, the residuals are the model's, and the phase put the deputy on the ray."""
    pl = plan()
    assert abs(pl.kappa) < 1e-9, "the no-drift condition: kappa must null at the window's end"
    assert 0.0 < pl.c1 < 1.0, "C1: the arrival radius sits a hair above RG + A"
    assert abs(pl.c2) < 1e-3, "C2: the radial rate at arrival is centimetres per second"
    xr, yr, _xd, yd = pl.rel
    assert abs(yr) < 1e-6, "the phase solve: the deputy rides EXACTLY the arrival ray"
    assert abs(xr - (A_M + pl.c1)) < 1e-6, "the arrival is the ellipse's radial extreme"
    # the classic 2:1: the CW constraint at arrival reads yd = -2 n xr (up to C2's scale)
    assert abs(yd + 2.0 * pl.n * xr) < 1e-9


def test_plan_fits_the_plant_and_prices_honestly() -> None:
    """The asks live inside the plant's own ceilings, and the ticks are whole."""
    pl = plan()
    assert pl.f1 < 100.0 and pl.f2 < 100.0, "the FCS_BURN door's cap"
    assert pl.f1 <= 60.0 and pl.f2 <= 60.0, "the +/-Y pair's honest authority (2 x 30 N)"
    assert abs(pl.d1 / TICK_S - round(pl.d1 / TICK_S)) < 1e-9, "leg 1 is whole ticks"
    assert abs(pl.d2 / TICK_S - round(pl.d2 / TICK_S)) < 1e-9, "leg 2 is whole ticks"
    assert abs(pl.i1 - pl.f1 * pl.d1) < 1e-9 and abs(pl.i2 - pl.f2 * pl.d2) < 1e-9
    assert abs(pl.kg - (pl.i1 + pl.i2) / (ISP_S * G0)) < 1e-12
    assert pl.kg < TANK_KG / 10.0, "the tank is margin, not need: 17x over the price"
    assert M0_KG == 150.0 + TANK_KG


def test_scenario_toml_carries_the_plans_digits() -> None:
    """The TOML is the plan's copy, to the MICROMETRE - drift is a test failure.

    The deputy's born phase is the arrival: at GEO a truncated digit is
    42 m of phase, and the whole story is a 100 m ellipse. The pursuer's
    birth angle is the burn-1 instant; its sigma is the burn frame.
    """
    with SCENARIO.open("rb") as handle:
        data = tomllib.load(handle)
    ships = {ship["name"]: ship for ship in data["spacecraft"]}
    assert list(ships) == ["chief", "deputy", "pursuer"]
    for name, derive in (
        ("chief", chief_birth),
        ("deputy", deputy_birth),
        ("pursuer", pursuer_birth),
    ):
        pos, vel = derive()
        rv = ships[name]["orbit"]["rv"]
        assert np.allclose(rv["position"], pos, atol=1e-6), name
        assert np.allclose(rv["velocity"], vel, atol=1e-6), name
    # the burn frame: MRP of R_y(-90 deg), Markley convention (gaze.py is the authority)
    sigma = ships["pursuer"]["attitude"]["initial"]["sigma_BN"]
    assert sigma == [0.0, -math.tan(math.pi / 8.0), 0.0]
    tanks = [e["fuel_tank"] for e in ships["pursuer"]["effectors"] if "fuel_tank" in e]
    assert len(tanks) == 1
    assert tanks[0]["fuel_mass"] >= plan().kg * 10.0


def test_birth_attitude_is_the_burn_frame() -> None:
    """Y_B = inertial Y for all time, and -Z_B sits at the arrival nadir (+X-hat)."""
    sigma = [0.0, -math.tan(math.pi / 8.0), 0.0]
    c = q_to_matrix(mrp_to_q(sigma))  # v_B = C v_N; body axes inertial = C^T
    y_b = c.T @ np.array([0.0, 1.0, 0.0])
    z_b = c.T @ np.array([0.0, 0.0, -1.0])
    assert np.allclose(y_b, [0.0, 1.0, 0.0], atol=1e-12), "both nozzles ride exact inertial Y"
    assert np.allclose(z_b, [1.0, 0.0, 0.0], atol=1e-12), "-Z_B = +X-hat: nadir at angle pi"
    assert AXIS1 == (0.0, 1.0, 0.0) and AXIS2 == (0.0, -1.0, 0.0)
    assert np.dot(np.array(AXIS1), -np.array(AXIS2)) > 1.0 - 1e-12, "the legs fire antiparallel"


def test_fractional_tag_floors_never_and_the_grid_never() -> None:
    """The winner's tag: FLOOR-encoded early, but the SAME TICK SET on the 0.1 s grid."""
    secs, frac = _encode_tag_check(T2)
    assert (secs, frac) == (43081, 19660)
    encoded = secs + frac / ATS_TAG_FRAC_SCALE
    assert encoded <= T2, "a tag never encodes LATER than requested"
    assert T2 - encoded < 1e-4, "and never meaningfully earlier either (12 us here)"
    # the whole-second case is the legacy zero-fraction case, unchanged
    assert _encode_tag_check(T1) == (60, 0)

    # the burn windows on the tick grid: same ticks, exact or floor'd tag
    def window(tag: float) -> list[float]:
        start = tag + OFF_S
        end = tag + OFF_S + LEG2_S
        k0 = math.ceil(start / TICK_S - 1e-9)
        k1 = math.ceil(end / TICK_S - 1e-9)
        return [round(k * TICK_S, 6) for k in range(k0, k1)]

    assert window(encoded) == window(T2), "the floor'd window IS the exact window, tick for tick"


def test_gaze_engage_never_overlaps_thrust() -> None:
    """The engage second is at or past the last thrust tick, FLOOR'd tag included."""
    pl = plan()
    encoded_end = 43081 + 19660 / ATS_TAG_FRAC_SCALE + OFF_S + LEG2_S
    assert gaze_engage_s() == pl.t_arr
    assert gaze_engage_s() > encoded_end, "the wheels own everything AFTER the burn-2 window"
    assert gaze_engage_s() >= pl.t2 + OFF_S + pl.d2


def test_ladder_is_this_missions_own_and_sized_by_its_image() -> None:
    """The counts the craft reads back are THIS image's counts; the file is THIS file's."""
    pl = plan()
    from codegen.eds2cosmos import build_eds
    from sim.burn_probe import burn_packet
    from sim.ground_probe import CFS, MISSION_DEFS

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    seq = AtsSequence()
    seq.add(T1, burn_packet(pkts, pl.f1, pl.d1, AXIS1))
    seq.add(pl.t2, burn_packet(pkts, pl.f2, pl.d2, AXIS2))
    image = seq.image(description="test: the trio's own image")
    assert len(image) >= ATS_BUFF_BYTES, "the file is the header plus the full padded buffer"
    n_cmds = len(seq.entries)
    n_bytes = sum(8 + len(packet) for _, packet in seq.entries)
    assert n_cmds == 2
    assert n_bytes == 2 * (8 + 48), "the per-entry header counts, twice over the one writer"
    rungs, ladder_next = build_ladder(n_cmds, n_bytes)
    assert ladder_next == {
        "load": "validate",
        "validate": "activate",
        "activate": "start-wait",
        "abort": "load",
    }
    word = rungs["validate"].words[0]
    assert f"command count = {n_cmds}" in word and f"byte count = {n_bytes}" in word
    assert "sc_ats_trio.tbl" in _ladder_source_names(), (
        "the ladder loads the file this client lands"
    )


def _ladder_source_names() -> str:
    """The ladder's commands name the trio's file - inspected, not guessed."""
    import inspect

    from sim import trio_ats

    return inspect.getsource(trio_ats.TableRung) + trio_ats.ATS_FILE


def test_witness_math_agrees_with_plan_math() -> None:
    """The wire-side kappa projection, fed the plan's arrival state, returns the plan's kappa."""
    pl = plan()
    n = pl.n
    th = pl.theta_dep + n * pl.t_arr
    c, s = math.cos(th), math.sin(th)
    v_c = n * RG
    deputy = [pl.t_arr, RG * c, RG * s, 0.0, -v_c * s, v_c * c, 0.0]
    xr, yr, xd, yd = pl.rel
    # rotate the relative state back to inertial: CW derivative of (xr r_hat + yr t_hat)
    vx = -v_c * s + (xd - n * yr) * c - (yd + n * xr) * s
    vy = v_c * c + (xd - n * yr) * s + (yd + n * xr) * c
    pursuer = [pl.t_arr, RG * c + xr * c - yr * s, RG * s + xr * s + yr * c, 0.0, vx, vy, 0.0]
    kap, rx, ry = _kappa_residual(pursuer, deputy, n)
    assert abs(kap - pl.kappa) < 1e-9, "two code paths, one number"
    assert abs(rx - xr) < 1e-9 and abs(ry - yr) < 1e-9


def test_pairing_law_refuses_a_skewed_pair() -> None:
    """Same tick or no verdict - and the geometry says why, in metres."""
    a = [100.0, 0.0, 0.0, 0.0]
    assert _paired(a, [100.0 + 1e-9, 0.0, 0.0, 0.0])
    assert not _paired(a, [100.0 + 0.1, 0.0, 0.0, 0.0]), (
        "one tick of skew is a gap, never a verdict"
    )
    skew_m = 0.15 * plan().n * RG
    assert skew_m > SEP_CD, "a 0.15 s skew moves the deputy FIVE standoffs - the law is tight"
