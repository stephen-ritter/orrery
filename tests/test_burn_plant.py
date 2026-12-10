"""Declared thrusters plus a quota raise the orbit; silence ends the burn.

Runs the simulation without flight software or the lockstep loop; the quiet
variant's body frame is inertial, so a +Y-body quota is a pure along-track burn.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import zmq
from bskforge import load_scenario

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import (
    BurnCommand,
    _lib,
    available,
    decode_burn_command,
    encode_burn_command,
    encode_step_ack,
    entry,
)
from sim.lockstep import Truth, truth_bytes

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"
CHIEF_TOML = fz.DEFAULT_SCENARIO.parent / "chief.toml"

MU_EARTH = 3.986004418e14  # [m^3/s^2] Basilisk's centered-gravity constant


def apoapsis(truth: Truth) -> float:
    """Two-body apoapsis radius [m] from a truth frame."""
    r = np.asarray(truth.r_bn_n, dtype=float)
    v = np.asarray(truth.v_bn_n, dtype=float)
    r_norm = float(np.linalg.norm(r))
    v_norm = float(np.linalg.norm(v))
    e_vector = ((v_norm**2 - MU_EARTH / r_norm) * r - float(np.dot(r, v)) * v) / MU_EARTH
    eccentricity = float(np.linalg.norm(e_vector))
    semi_major = 1.0 / (2.0 / r_norm - v_norm**2 / MU_EARTH)
    return semi_major * (1.0 + eccentricity)


# ---- flying: a craft built without the lockstep loop, stepped one scan at a time ---


def _quiet_scenario(tmp_path: Path) -> Path:
    """The spacecraft born still: zero attitude, zero rate, body frame equal to inertial.
    
    A tumbling body rotates its thrust axis, and the analytic comparison needs one
    that is an inertial frame; otherwise the TOML is unchanged.
    """
    text = BURN_TOML.read_text().replace(
        "sigma_BN = [0.05, -0.08, 0.11]\nomega_BN_B = [0.05, -0.04, 0.03]",
        "sigma_BN = [0.0, 0.0, 0.0]\nomega_BN_B = [0.0, 0.0, 0.0]",
    )
    assert text != BURN_TOML.read_text(), "the quiet variant must actually edit the attitude block"
    path = tmp_path / "burn_quiet.toml"
    path.write_text(text)
    return path


def _fly_body(path: Path) -> tuple[fz.ForgeBody, Any]:
    """Build the spacecraft without the lockstep loop, initialize it, return body and sim.
    
    The barrier, checks, and sockets the loop adds stay out of the physics path; the
    scenario's fsw rate is the tick a quota covers, passed like any scenario would.
    """
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    return body, ctx.sim


def _advance(sim: Any, to_s: float) -> None:  # noqa: ANN401 - Basilisk SimBaseClass
    """Step one scan at a time until the simulation reaches the boundary."""
    from Basilisk.utilities import macros

    horizon = macros.sec2nano(to_s)
    while sim.TotalSim.CurrentNanos < horizon:
        sim.TotalSim.SingleStepProcesses()


def _burn_for_ticks(
    body: fz.ForgeBody,
    sim: Any,  # noqa: ANN401 - Basilisk SimBaseClass
    first_tick: int,
    ticks: int,
    force_n: float,
) -> None:
    """Apply `ticks` one-second quotas, then stop sending: silence ends the burn."""
    for tick in range(ticks):
        body.apply_burn(
            BurnCommand(
                sim_time_s=float(first_tick + tick),
                force_n=force_n,
                axis_b=(0.0, 1.0, 0.0),
                frame=first_tick + tick + 1,
                burn_id=1,
            )
        )
        _advance(sim, first_tick + tick + 1.0)


# ---- physics: the quota moves the orbit, and silence ends it -------------------


def test_quota_raises_apoapsis_and_silence_freezes_the_orbit(tmp_path: Path) -> None:
    """Ten ticks of 3 N along-track raise apoapsis by the two-body estimate, then hold.
    
    Thirty newton-seconds on a 300 kg craft is 0.1 m/s; a tangential burn leaves the
    burn point the periapsis, so the far side rises by d(ra) ~ 4 a^2 v dv / mu ~ 370 m.
    The window is wide because a finite burn bends the path; apoapsis holding after
    silence is the tight check - a latched effector would drift it.
    """
    body, sim = _fly_body(_quiet_scenario(tmp_path))
    assert body.has_thrusters
    start = body.truth()
    assert start.burn_ticks_applied == 0.0

    _advance(sim, 10.0)
    baseline = apoapsis(body.truth())
    assert body.truth().burn_ticks_applied == 0.0

    _burn_for_ticks(body, sim, first_tick=10, ticks=10, force_n=3.0)

    burned = body.truth()
    assert burned.burn_ticks_applied == 10.0
    assert burned.burn_impulse_applied_ns == pytest.approx(30.0, rel=1e-12)
    assert burned.burn_ticks_saturated == 0.0
    assert burned.burn_id == 1.0

    raised = apoapsis(burned)
    assert 240.0 < raised - baseline < 500.0, (
        f"a 30 N s along-track quota moved the apoapsis {raised - baseline:.1f} m, "
        "not the ~370 m the two-body estimate gives (allocation lost? effector order?)"
    )

    _advance(sim, 40.0)
    coasted = body.truth()
    assert coasted.burn_ticks_applied == 10.0, "a tick without a frame must not thrust"
    assert coasted.burn_impulse_applied_ns == pytest.approx(30.0, rel=1e-12)
    assert apoapsis(coasted) == pytest.approx(raised, abs=2.0), (
        "the orbit kept rising on a silent link: the effector latched a burn"
    )


def test_saturated_ticks_count_what_the_hardware_could_deliver() -> None:
    """A 9 N ask on a 5 N axis applies 5 N; a Z demand applies nothing; both are counted."""
    body, _sim = _fly_body(BURN_TOML)
    body.apply_burn(
        BurnCommand(sim_time_s=0.0, force_n=9.0, axis_b=(1.0, 0.0, 0.0), frame=1, burn_id=7)
    )
    body.apply_burn(
        BurnCommand(sim_time_s=0.0, force_n=3.0, axis_b=(0.0, 0.0, 1.0), frame=2, burn_id=7)
    )
    body.apply_burn(
        BurnCommand(sim_time_s=0.0, force_n=-1.0, axis_b=(1.0, 0.0, 0.0), frame=3, burn_id=8)
    )
    body.apply_burn(
        BurnCommand(sim_time_s=0.0, force_n=3.0, axis_b=(0.0, 0.0, 0.0), frame=4, burn_id=8)
    )

    stats = body._burn_stats
    assert stats["applied"] == 2, "the two honest asks applied; the two bad ones were refused"
    assert stats["saturated"] == 2, "clipped X and wholly-unreachable Z both count"
    assert stats["refused_bad"] == 2
    assert stats["impulse_applied_ns"] == pytest.approx(5.0, rel=1e-12)
    assert stats["last_burn_id"] == 7
    truth = body.truth()
    assert truth.burn_ticks_applied == 2.0
    assert truth.burn_ticks_saturated == 2.0
    assert truth.burn_impulse_applied_ns == pytest.approx(5.0, rel=1e-12)


def test_a_vehicle_without_thrusters_refuses_out_loud() -> None:
    """A vehicle that declares no thrusters counts burn frames as refused."""
    body, _sim = _fly_body(CHIEF_TOML)
    assert not body.has_thrusters
    body.apply_burn(
        BurnCommand(sim_time_s=0.0, force_n=3.0, axis_b=(0.0, 1.0, 0.0), frame=1, burn_id=1)
    )
    assert body._burn_stats["refused_undeclared"] == 1
    assert body._burn_stats["applied"] == 0
    assert body.truth().burn_ticks_applied == 0.0


# ---- the wire: the frame a container will send, and truth's reply --------------


def test_burn_frame_round_trips_at_its_pinned_length() -> None:
    """56 B, matching the orrery_bus_msg.h assertion on the other side."""
    payload = bytes(encode_burn_command(12.0, 3.0, (0.0, 1.0, 0.0), 41, 2))
    assert len(payload) == 56
    cmd = decode_burn_command(payload)
    assert cmd.sim_time_s == pytest.approx(12.0)
    assert cmd.force_n == pytest.approx(3.0)
    assert cmd.axis_b == pytest.approx((0.0, 1.0, 0.0))
    assert cmd.frame == 41
    assert cmd.burn_id == 2


def test_truth_frame_carries_the_applied_ledger() -> None:
    """176 B: 14 orbit doubles plus four-row burn and fuel ledgers, ground-only."""
    frame = truth_bytes(
        Truth(
            sim_time_s=1.0,
            r_bn_n=(7.0e6, 0.0, 0.0),
            v_bn_n=(0.0, 7546.1, 0.0),
            sigma_bn=(0.0, 0.0, 0.0, 1.0),
            omega_bn_b=(0.0, 0.0, 0.0),
            burn_impulse_applied_ns=30.5,
            burn_ticks_applied=10.0,
            burn_ticks_saturated=1.0,
            burn_id=3.0,
        )
    )
    assert len(frame) == 176
    obj = entry("BSK_LINK/TruthState")(_lib().PackedObject(frame))
    assert float(obj["BurnImpulseAppliedNs"]()) == pytest.approx(30.5)
    assert float(obj["BurnTicksApplied"]()) == 10.0
    assert float(obj["BurnTicksSaturated"]()) == 1.0
    assert float(obj["BurnId"]()) == 3.0


def test_burn_frame_rides_the_cmd_socket_and_never_gates() -> None:
    """Over the ZMQ cmd socket, BURN applies once and never blocks the step.
    
    Frame 1 rides a burn quota plus its ack; frame 2 answers bare. One frame buys
    one tick, and the coast frame after it thrusts nobody.
    """
    ports = {
        "sensor": "tcp://127.0.0.1:17640",
        "cmd": "tcp://127.0.0.1:17641",
        "truth": "tcp://127.0.0.1:17650",
        "echo": "tcp://127.0.0.1:17651",
    }
    context = zmq.Context.instance()
    scenario = fz.ForgeScenario(BURN_TOML, lockstep=True, ack_timeout_s=2.0)
    scenario.attach_link(fz.bind_link(ports["sensor"], ports["cmd"], ports["truth"], ports["echo"]))
    push = context.socket(zmq.PUSH)
    push.connect(ports["cmd"])
    time.sleep(0.5)  # settle the PUSH handshake

    scenario.flush_link()
    push.send_multipart([b"BURN", bytes(encode_burn_command(1.0, 3.0, (0.0, 1.0, 0.0), 1, 1))])
    push.send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
    push.send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 0, 1))])

    scenario.control_tick()
    scenario.control_tick()

    stats = scenario.body._burn_stats
    assert stats["applied"] == 1, "one frame, one tick: apply-once across the wire too"
    assert stats["impulse_applied_ns"] == pytest.approx(3.0, rel=1e-12)
    assert scenario.rig.burn_frames == 1
    assert (scenario.stale_torques, scenario.foreign_frames, scenario.bad_frames) == (0, 0, 0)
    assert scenario.frame == 2

    push.close(linger=0)
    scenario.close()
