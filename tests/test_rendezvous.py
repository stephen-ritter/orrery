"""The RENDEZVOUS rung, offline: the plan's arithmetic, the stare's law, the drift doors.

Three kinds of witness, none of which needs a craft, a socket, or the player:

* the GROUND PLAN is two-body arithmetic - the test re-derives the transfer
  and refuses a scenario TOML that drifted from it by even a metre;
* the GAZE LAW is integrated closed-loop in pure numpy - a chaser born with
  its boresight 90 degrees off the target must settle inside the pointing
  band and HOLD it against a line of sight that rotates at orbital rate.
  This test is also the quaternion-convention anchor for the whole rung:
  if ``q_BN``'s direction were inverted anywhere, the law would diverge
  from the truth it reads, and this is where the shout lands;
* the WORLD DOOR: ``--gaze`` parses, refuses single-vehicle worlds, and a
  built fleet world (no renderer needed: nothing visualizes) actually turns
  the stare on - attitude moves toward the truth line of sight.
"""

from __future__ import annotations

import math
import tomllib
from pathlib import Path

import numpy as np
import pytest

from sim.forge_scenario import _parse_gaze
from sim.gaze import (
    TORQUE_MAX,
    bmat_mrp,
    boresight_in_n,
    desired_q,
    gaze_torque,
    matrix_to_q,
    mrp_to_q,
    pointing_angle_rad,
    q_to_matrix,
)
from sim.rendezvous_ats import (
    MU,
    R_HIGH,
    R_LOW,
    STANDOFF_M,
    V_CHASER0,
    arrival_arc_m,
    gaze_engage_s,
    plan,
    target_birth,
)

REPO = Path(__file__).resolve().parents[1]
SCENARIO = REPO / "sim" / "scenarios" / "rendezvous.toml"


def _mrp_shadow(sigma: np.ndarray) -> np.ndarray:
    """Keep an integrated MRP on the short rotation set (|sigma| <= 1)."""
    s2 = float(sigma @ sigma)
    return -sigma / s2 if s2 > 1.0 else sigma


# ----------------------------------------------------------------- quaternion law


def test_quaternion_round_trip_and_identity_map() -> None:
    """Quaternion round-trip survives, and the identity points -Z_B at inertial -Z."""
    assert np.allclose(q_to_matrix([0.0, 0.0, 0.0, 1.0]), np.eye(3))
    assert np.allclose(boresight_in_n([0.0, 0.0, 0.0, 1.0]), [0.0, 0.0, -1.0])
    q = [0.0, 0.0, math.sin(math.pi / 8), math.cos(math.pi / 8)]  # 45 deg about Z
    r = q_to_matrix(q)
    assert np.allclose(np.linalg.det(r), 1.0)
    back = matrix_to_q(r)
    assert np.allclose(np.abs(np.dot(back, q)), 1.0)


def test_q_maps_inertial_into_body() -> None:
    """The convention the truth frame rides: ``v_B = R(q_BN) v_N``.

    A 90-degree rotation about +Y turns inertial +X into body -Z is wrong;
    R(q_BN) takes an inertial vector's components into the body frame, so
    the body axis -Z_B expressed inertially must be +X after -90 about Y.
    """
    a = math.pi / 2
    q = [0.0, -math.sin(a / 2), 0.0, math.cos(a / 2)]  # -90 about +Y, q_BN
    # body -Z_B in the inertial frame = column of R^T = R(q) maps N->B
    assert np.allclose(boresight_in_n(q), [1.0, 0.0, 0.0], atol=1e-12)
    v_n = np.array([1.0, 0.0, 0.0])
    assert np.allclose(q_to_matrix(q) @ v_n, [0.0, 0.0, -1.0])


def test_mrp_and_quaternion_describe_the_same_attitude() -> None:
    """The wire border: Basilisk's 3-elt MRP == the 4-elt q it encodes."""
    from Basilisk.utilities import RigidBodyKinematics as rbk

    sigma = np.array([0.08936925152772848, -0.10359505095011458, 0.13468499624535185])
    q = mrp_to_q(sigma)
    assert abs(float(np.linalg.norm(q)) - 1.0) < 1e-12
    # Basilisk's own MRP2EP must agree - noting it returns SCALAR-FIRST
    # [eta, e1, e2, e3], the one convention trap of that module
    b = np.asarray(rbk.MRP2EP(sigma.tolist()), dtype=float)
    q_ref = np.array([b[1], b[2], b[3], b[0]])  # to the wire's scalar-last
    assert np.allclose(q_ref, q, atol=1e-12)
    assert np.allclose(boresight_in_n(sigma), boresight_in_n(q), atol=1e-12)


def test_desired_q_points_the_boresight_at_the_target() -> None:
    """Wherever the target is, ``desired_q`` makes -Z_B ride the LOS."""
    rng = np.random.default_rng(20261202)
    for _ in range(20):
        r = rng.normal(size=3) * 7e6
        v = np.cross(rng.normal(size=3), r)  # a plane; LOS stays in-plane-ish
        los = rng.normal(size=3)
        los /= np.linalg.norm(los)
        q = desired_q(r, v, los)
        axis = boresight_in_n(q)
        assert np.dot(axis, los) > 1.0 - 1e-12


def test_gaze_law_converges_and_holds_a_rotating_line_of_sight() -> None:
    """Closed loop, pure numpy: 90 degrees off -> inside the band -> STAYS.

    The deputy rides 10 km along-track ahead on the same circular orbit, so
    the line of sight rotates at orbital rate; holding it is tracking, not
    aiming. The plant integrates the MRP with the kinematics MEASURED off
    Basilisk's truth (``sdot = 1/4 B(sigma) omega``, ``B`` as ``sim.gaze``
    defines it) - the same law the world's truth obeys, so this test and
    the bench turn the same way. The band is the bench's own (0.020 rad):
    a law that only passes in a looser yard is a law the bench will fail
    for real.
    """
    n = math.sqrt(MU / R_HIGH**3)
    dt, t_settle = 0.25, 400.0
    r = np.array([R_HIGH, 0.0, 0.0])
    v = np.array([0.0, n * R_HIGH, 0.0])
    sigma = np.zeros(3)  # born-quiet: -Z_B aims nadir while the LOS rides ahead
    omega = np.zeros(3)
    i_body = np.diag([375.0, 310.0, 270.0])
    worst_after_settle = 0.0
    t = 0.0
    while t < t_settle:
        t += dt
        ahead = n * t + STANDOFF_M / R_HIGH
        r_dep = R_HIGH * np.array([math.cos(ahead), math.sin(ahead), 0.0])
        v_dep = np.array([-n * R_HIGH * math.sin(ahead), n * R_HIGH * math.cos(ahead), 0.0])
        u = gaze_torque(sigma, omega, r, v, r_dep, v_dep)
        assert np.linalg.norm(u) <= TORQUE_MAX + 1e-9
        sigma = sigma + 0.25 * bmat_mrp(sigma) @ omega * dt  # Basilisk's own law
        sigma = _mrp_shadow(sigma)
        omega = omega + np.linalg.solve(i_body, u - np.cross(omega, i_body @ omega)) * dt
        # the chaser coasts the circular orbit (the stare phase is circular)
        r = r + v * dt
        v = v - (MU / np.linalg.norm(r) ** 3) * r * dt
        ang = pointing_angle_rad(sigma, r, r_dep)
        if t >= 250.0:
            worst_after_settle = max(worst_after_settle, ang)
    assert worst_after_settle < 0.020, (
        f"the stare drifted to {worst_after_settle:.4f} rad - the law does not hold "
        "a LOS rotating at orbital rate"
    )


def test_pointing_angle_reads_the_wrong_way_up() -> None:
    """A boresight aimed AT the target reads 0; aimed away, it reads pi."""
    r_a, r_b = [R_LOW, 0.0, 0.0], [R_HIGH, 0.0, 0.0]
    q_toward = desired_q(r_a, [0.0, 7500.0, 0.0], np.array(r_b) - np.array(r_a))
    assert pointing_angle_rad(q_toward, r_a, r_b) < 1e-9
    q_away = desired_q(r_b, [0.0, 7500.0, 0.0], np.array(r_a) - np.array(r_b))
    assert pointing_angle_rad(q_away, r_a, r_b) > math.pi - 1e-6


# ------------------------------------------------------------------ ground plan


def test_plan_prices_the_mission_and_phases_the_arrival() -> None:
    """Legs buy their delta-v honestly, the tank covers them, the arc lands near 10 km."""
    pl = plan()
    assert abs(pl.dv1_bought - pl.dv1) < 0.5  # whole-second legs, sub-half-m/s lies
    assert abs(pl.dv2_bought - pl.dv2) < 0.5
    assert pl.kg < 8.0, "the plan must fit the declared tank with margin"
    assert 5.0e3 < arrival_arc_m(pl) < 13.0e3  # whole-second slip eats the exact 10 km
    assert pl.t_gaze > pl.t2 + pl.dt2  # the stare waits for the burn to finish
    assert gaze_engage_s() == float(pl.t_gaze)


def test_plan_axes_are_the_exact_prograde_directions() -> None:
    """axis1 is the velocity direction 60 s into a quiet circular birth orbit."""
    pl = plan()
    n_low = math.sqrt(MU / R_LOW**3)
    pos = np.array([R_LOW * math.cos(n_low * 60.0), R_LOW * math.sin(n_low * 60.0), 0.0])
    vel = np.array([-math.sin(n_low * 60.0), math.cos(n_low * 60.0), 0.0])
    axis = np.array(pl.axis1)
    assert axis @ vel > 1.0 - 1e-12  # fires ALONG the velocity: no apsidal rotation
    assert abs(np.linalg.norm(axis) - 1.0) < 1e-12
    assert pos[0] > 0.0 and axis[0] < 0.0  # sanity on the quadrant, not a folk sign


def test_scenario_toml_carries_the_plans_digits() -> None:
    """The TOML is the plan's copy, to the metre - drift is a test failure.

    The deputy's born phase is the rendezvous: a scenario that quietly
    re-rolls its numbers by half a kilometre arrives 25 km short of the
    story and the bench would grade fiction.
    """
    data = tomllib.loads(SCENARIO.read_text())
    chaser, target = data["spacecraft"]
    assert (chaser["name"], target["name"]) == ("chief", "deputy")
    assert list(chaser["orbit"]["rv"]["position"]) == [6.92e6, 0.0, 0.0]
    assert np.allclose(chaser["orbit"]["rv"]["velocity"], V_CHASER0, atol=0.05)
    r_dep, v_dep = target_birth()
    assert np.allclose(target["orbit"]["rv"]["position"], r_dep, atol=1.0)
    assert np.allclose(target["orbit"]["rv"]["velocity"], v_dep, atol=0.05)
    tanks = [e["fuel_tank"] for e in chaser["effectors"] if "fuel_tank" in e]
    assert len(tanks) == 1
    assert tanks[0]["fuel_mass"] >= plan().kg * 1.1  # the plan fits with 10%+ margin


# ------------------------------------------------------------------- world door


def test_gaze_flag_parses_and_refuses_nonsense() -> None:
    """CHASER:TARGET[:ENGAGE_S] - and only that."""
    assert _parse_gaze("chief:deputy:3035") == ("chief", "deputy", 3035.0)
    assert _parse_gaze("chief:deputy") == ("chief", "deputy", 0.0)
    for bad in ("chief", "chief:dep:late", "", "a:b:c:d"):
        with pytest.raises(ValueError):
            _parse_gaze(bad)


def test_fleet_world_with_gaze_engaged_actually_turns_toward_the_station() -> None:
    """The convention anchor on the REAL world: attitude moves onto the LOS.

    Not a physics verdict - the bench owns that. This proves the door: the
    rig's torque seam accepts the law, the truth frame carries a usable
    quaternion, and the sign of the whole chain is right on Basilisk's own
    state, not only on the numpy sim. Gaze is engaged from t=0 here (the
    bench engages it after the burns); the fleet runs STANDALONE, so no
    craft and no renderer are in the room - a viz-free world initializes
    without a greeter (sim/viz_record.py law 1's other face).
    """
    from sim.forge_scenario import ForgeFleet

    world = ForgeFleet(SCENARIO, gaze=("chief", "deputy", 0.0), lockstep=False)
    try:
        chaser, station = world.bodies
        start = pointing_angle_rad(
            chaser.truth().sigma_bn, chaser.truth().r_bn_n, station.truth().r_bn_n
        )
        assert 1.0 < start < 2.5  # born ~90 deg off the LOS, as designed
        world.run_to(300.0)
        end = pointing_angle_rad(
            chaser.truth().sigma_bn, chaser.truth().r_bn_n, station.truth().r_bn_n
        )
        assert end < start - 0.5, f"the stare moved {start:.2f} -> {end:.2f} rad: not toward it"
        assert end < 0.15, f"300 s of authority left {end:.3f} rad of aim error"
    finally:
        world.close()


# ---------------------------------------------------------------------- the ladder


def test_the_ladder_loads_the_file_this_client_landed() -> None:
    """Bench law from the 2026-12-02 flight: a borrowed ladder is a wrong name.

    That bench composed a TWO-leg rendezvous table, landed it over CFDP as
    ``sc_ats_rendz.tbl``, and a ladder imported from the Hohmann client then
    commanded the craft to load ``/cf/sc_ats_hohmann.tbl`` - stale on the
    shared /cf shelf since November 30, and VALIDATE-able, because the rung
    grepped a shape ("Verify ATS Table: command count") instead of reading
    the numbers. The craft flew three Hohmann legs for 40 wall-minutes; the
    separation and fuel witnesses finally confessed (103.9 km, 3.569 kg, a
    Hohmann burn lit mid-stare). This test pins both halves of the cure:
    the load packet's BYTES name this mission's file, and the validate word
    accepts only the counts this image implies - a wrong table can still
    load and validate, but it can no longer pass for the right one.
    """
    from types import SimpleNamespace
    from typing import cast

    import sim.hohmann_ats as hohmann
    from codegen.eds2cosmos import build_eds
    from sim.ats_compose import ATS_HDR_BYTES, AtsSequence
    from sim.burn_probe import BurnLog, burn_packet
    from sim.ground_probe import CFS, MISSION_DEFS, GroundClient
    from sim.hohmann_ats import said
    from sim.rendezvous_ats import ATS_FILE, build_ladder

    assert ATS_FILE != hohmann.ATS_FILE  # the names are the bug class itself

    pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}

    # THE CRAFT'S ARITHMETIC, pinned offline: VerifyATS counts each command
    # WITH its 8-byte ATS entry header. Measured twice over the one image()
    # writer: the Hohmann table's 3 commands spoke "byte count = 168"
    # (3 x (8 + 48)), and the first rendezvous client refused its OWN table
    # for demanding a raw packet sum (96). If the writer or the burn packet
    # ever drifts, this fails here - not ten seconds into a live flight.
    seq = AtsSequence()
    seq.add(60, burn_packet(pkts, 50.0, 68.0, (0.0, 1.0, 0.0)))
    seq.add(2949, burn_packet(pkts, 50.0, 66.0, (0.0, -1.0, 0.0)))
    assert sum(ATS_HDR_BYTES + len(packet) for _, packet in seq.entries) == 112
    sent: list[bytes] = []
    fake_client = cast(GroundClient, SimpleNamespace(send_packet=sent.append))
    rungs, ladder_next = build_ladder(2, 112)

    rungs["load"].command(pkts, fake_client)
    assert b"sc_ats_rendz" in sent[-1], "the load packet does not name this client's file"
    assert b"hohmann" not in sent[-1], "the load packet reaches for another mission's table"

    (word,) = rungs["validate"].words
    assert word == "Verify ATS Table: command count = 2, byte count = 112"

    def log_saying(text: str) -> BurnLog:
        log = BurnLog(pkts)
        log.events.append(("TBL", 33))
        log.texts[("TBL", 33)] = text
        return log

    wrong = said(log_saying("Verify ATS Table: command count = 3, byte count = 168"), word, 0)
    assert wrong is None
    right = said(log_saying("Verify ATS Table: command count = 2, byte count = 112"), word, 0)
    assert right
    assert ladder_next["validate"] == "activate"


# ------------------------------------------------------------------------ fuel


def test_the_plan_prices_fuel_per_nozzle_not_per_newton() -> None:
    """The meter charges per nozzle: a slanted axis pays for every component.

    The cross-X allocation (``sim.thruster_alloc``) spends each requested
    force component with its own thruster group, so a burn along a unit
    axis consumes ``|ax|+|ay|+|az|`` kg-equivalent, never 1.0. The 2026-12-02
    bench measured the price its plan refused to carry: a 3.8-degree axis
    spent 7.379 kg against a straight-line promise of 6.832. Priced per
    nozzle the plan reads 7.267 and the books close inside the witness
    band; pin the plan to BOTH numbers - the geometry law and the meter's
    receipt - so neither the allocation nor the arithmetic drifts quietly.
    """
    from sim.rendezvous_ats import FORCE_N, G0, ISP_S, plan

    pl = plan()
    straight = FORCE_N * (pl.dt1 + pl.dt2) / (ISP_S * G0)
    l1 = abs(pl.axis1[0]) + abs(pl.axis1[1]) + abs(pl.axis1[2])

    assert l1 > 1.0  # the exact-prograde axes are slanted BY DESIGN
    assert pl.kg > straight  # slanted burns pay the nozzle price
    assert abs(pl.kg - straight * l1) < 0.02  # per nozzle, whole-second rounding aside
    assert abs(7.379 - pl.kg) < 0.2  # the meter's own receipt, inside the bench band


# ---------------------------------------------------------------- the witness


def test_the_stare_witness_scores_same_second_pairs_or_says_nothing() -> None:
    """Bench law from flight 3 (2026-12-02): a late deputy is a 15 km LIE.

    The stare FAIL that night graded a worst aim of 137.18 deg while the
    integrated wheel rates (192.6 deg - a COMPLETE slew) proved the
    boresight had arrived and held. The witness was staring at its own
    stream latency: the old law accepted a deputy frame up to 2 s old, the
    deputy travels ~7.5 km each second, and at the flight's 4.6 km range
    one stale second swings the apparent line of sight past 100 deg. The
    pairing IS the law now: stare_sample scores same-second pairs and
    returns None for everything else - an unpaired second is a gap.
    """
    from sim.gaze import _dcm_to_mrp, desired_q, pointing_angle_rad, q_to_matrix
    from sim.rendezvous_ats import SAME_SECOND_S, stare_sample

    r, v = 6_998_500.0, 7546.0  # m, m/s: the chaser's new station, born circular
    along = np.array([r, 4600.0, 0.0])
    sigma = _dcm_to_mrp(  # the attitude that aims -Z_B at the PAIRED deputy
        q_to_matrix(desired_q([r, 0.0, 0.0], [0.0, v, 0.0], along - np.array([r, 0.0, 0.0])))
    )
    chief = [3215.0, r, 0.0, 0.0, 0.0, v, 0.0, *sigma.tolist(), *([0.0] * 12)]

    def deputy(t: float, along_m: float) -> list[float]:
        return [t, r, along_m, 0.0, 0.0, v, 0.0, 0.0, 0.0, 0.0, *([0.0] * 12)]

    paired = stare_sample(chief, deputy(3215.0, 4600.0))
    assert paired is not None
    assert paired < 0.01  # an aimed boresight against its PAIRED deputy reads zero

    assert stare_sample(chief, deputy(3215.0 - SAME_SECOND_S, 4600.0)) is None
    assert stare_sample(chief, deputy(3215.0 - 2.0, 4600.0 - 2.0 * v)) is None
    assert stare_sample(chief, None) is None

    # and the danger, pinned: the SAME witness numbers without pairing do not
    # blur - they lie by whole degrees of geometry (flight 3's 137 deg, here
    # an honest 180: the late deputy sits behind where the paired one is ahead)
    lying = pointing_angle_rad(sigma.tolist(), chief[1:4], deputy(3213.0, 4600.0 - 2.0 * v)[1:4])
    assert math.degrees(lying) > 90.0
