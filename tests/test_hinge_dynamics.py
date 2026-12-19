"""Basilisk hinged-appendage dynamics match the arithmetic of the declared numbers.

``[[spacecraft.hinge]]`` adds angle and rate about the hinge frame's ``s2`` axis and exchanges
momentum with the bus. Runs use the bench held at its reference with no rate. Hub inertia is
diag(750, 620, 540) kg*m^2; with default ``sigma_HB`` the hinge axis is body y.
"""

from __future__ import annotations

import math
from pathlib import Path

from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

DT = 0.1
STEPS = 3000

# The joint every test declares.
MASS_KG = 2.0
INERTIA = [1.0, 1.0, 1.0]
STIFFNESS = 0.05
DAMPING = 0.02

# The hinge swings about the hinge frame's s2 axis: the body's y axis by default.
IYY = 620.0

# Period of a lossless joint, and the time constant of the damped one.
EXPECTED_PERIOD_S = 2.0 * math.pi * math.sqrt(INERTIA[1] / STIFFNESS)
EXPECTED_TAU_S = 2.0 * INERTIA[1] / DAMPING


def _hinge_block(**fields: object) -> str:
    """Return TOML for one hinge with the given fields."""
    lines = ["", "[[spacecraft.hinge]]", 'name = "array"']
    lines += [f"{key} = {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n"


def _fly_held(
    tmp_path: Path, label: str, block: str, steps: int = STEPS
) -> tuple[list[float], list[float], list[list[float]]]:
    """Run the held bench with the declared hinge.

    Args:
        tmp_path: Directory to write the variant scenario into.
        label: Name for the variant file.
        block: TOML declaring the hinge; empty for a vehicle with no hinge.
        steps: Number of integration steps.

    Returns:
        ``(theta_deg, theta_dot_dps, hub_rate)``: the appendage's angle and rate, and
        the bus's body-frame angular rate, one record per step.
    """
    text = BURN_TOML.read_text()
    for declared, held in (
        ("sigma_BN = [0.05, -0.08, 0.11]", "sigma_BN = [0.0, 0.0, 0.0]"),
        ("omega_BN_B = [0.05, -0.04, 0.03]", "omega_BN_B = [0.0, 0.0, 0.0]"),
    ):
        assert declared in text, f"the bench must declare {declared.split()[0]}"
        text = text.replace(declared, held, 1)
    path = tmp_path / f"burn_hinge_{label}.toml"
    path.write_text(text + block)
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    report = ctx.bundles[sc_cfg.name].hinge_msgs["hinge_array"][0].addSubscriber()
    state = ctx.bundles[sc_cfg.name].sc.scStateOutMsg.addSubscriber()
    fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    theta: list[float] = []
    theta_dot: list[float] = []
    hub: list[list[float]] = []
    for _ in range(steps):
        ctx.sim.TotalSim.SingleStepProcesses()
        seen = report()
        theta.append(math.degrees(float(seen.theta)))
        theta_dot.append(math.degrees(float(seen.thetaDot)))
        hub.append([float(value) for value in state().omega_BN_B])
    return theta, theta_dot, hub


def _crossings(series: list[float]) -> list[float]:
    """Return the times of upward zero crossings [s]."""
    return [i * DT for i in range(1, len(series)) if series[i - 1] < 0.0 <= series[i]]


def _envelope(series: list[float], floor_deg: float = 0.05) -> list[tuple[float, float]]:
    """Return local maxima of |angle| above a floor as ``(time, magnitude)`` pairs."""
    return [
        (i * DT, abs(series[i]))
        for i in range(1, len(series) - 1)
        if abs(series[i]) >= floor_deg
        and abs(series[i]) >= abs(series[i - 1])
        and abs(series[i]) > abs(series[i + 1])
    ]


def test_a_declared_hinge_adds_exactly_one_module(tmp_path: Path) -> None:
    """A declared hinge adds exactly one module to the simulation."""
    plain = fz.ScenarioRunner(load_scenario(BURN_TOML)).build().context.modules_by_tag
    path = tmp_path / "burn_hinge_one.toml"
    path.write_text(BURN_TOML.read_text() + _hinge_block(mass_kg=MASS_KG, angle_init_deg=10.0))
    built = fz.ScenarioRunner(load_scenario(path)).build()
    added = set(built.context.modules_by_tag) - set(plain)
    assert added == {"burn_array"}, sorted(added)


def test_a_joint_with_no_stiffness_keeps_the_rate_it_was_given(tmp_path: Path) -> None:
    """A joint with zero stiffness keeps its initial rate."""
    block = _hinge_block(
        mass_kg=MASS_KG, inertia_kg_m2=INERTIA, angle_rate_init_dps=1.0, stiffness_Nm_per_rad=0.0
    )
    theta, theta_dot, _hub = _fly_held(tmp_path, "free", block)
    expected = 1.0 * STEPS * DT
    assert abs(theta[-1] - expected) <= 0.005 * expected, (
        f"a free joint given 1 deg/s ends at {theta[-1]:.3f} deg, not {expected:.3f}"
    )
    spread = max(abs(rate - 1.0) for rate in theta_dot)
    assert spread <= 1.0e-3, (
        f"a free joint's rate strayed {spread:.3e} deg/s from the 1 deg/s it was given"
    )


def test_a_stiff_joint_swings_at_the_period_its_numbers_promise(tmp_path: Path) -> None:
    """A stiff undamped joint swings at 2*pi*sqrt(I/k) without losing amplitude."""
    block = _hinge_block(
        mass_kg=MASS_KG,
        inertia_kg_m2=INERTIA,
        angle_init_deg=10.0,
        stiffness_Nm_per_rad=STIFFNESS,
    )
    theta, _rate, _hub = _fly_held(tmp_path, "spring", block)
    beats = _crossings(theta)
    assert len(beats) >= 5, f"the swing did not complete enough cycles to time: {len(beats)}"
    measured = (beats[-1] - beats[0]) / (len(beats) - 1)
    assert abs(measured - EXPECTED_PERIOD_S) <= 0.01 * EXPECTED_PERIOD_S, (
        f"the joint beats every {measured:.3f} s against the promised {EXPECTED_PERIOD_S:.3f} s"
    )
    peaks = _envelope(theta)
    assert peaks, "the swing never reached a peak"
    assert peaks[-1][1] >= 0.95 * peaks[0][1], (
        f"a lossless joint lost amplitude: {peaks[0][1]:.3f} deg to {peaks[-1][1]:.3f} deg"
    )


def test_declared_damping_decays_the_swing_at_the_expected_time_constant(
    tmp_path: Path,
) -> None:
    """Damping decays the swing envelope with time constant 2I/c."""
    block = _hinge_block(
        mass_kg=MASS_KG,
        inertia_kg_m2=INERTIA,
        angle_init_deg=10.0,
        stiffness_Nm_per_rad=STIFFNESS,
        damping_Nm_s_per_rad=DAMPING,
    )
    theta, _rate, _hub = _fly_held(tmp_path, "damped", block)
    peaks = _envelope(theta)
    assert len(peaks) >= 6, f"the damped swing peaked too few times to fit: {len(peaks)}"
    first, last = peaks[1], peaks[-1]
    measured_tau = (last[0] - first[0]) / math.log(first[1] / last[1])
    assert abs(measured_tau - EXPECTED_TAU_S) <= 0.05 * EXPECTED_TAU_S, (
        f"the envelope falls with time constant {measured_tau:.1f} s against the "
        f"promised {EXPECTED_TAU_S:.1f} s"
    )
    assert abs(theta[-1]) <= 0.05 * abs(peaks[0][1]), (
        f"the swing is still {theta[-1]:.3f} deg after {STEPS * DT:.0f} s of damping"
    )


def test_the_bus_shows_the_swing_at_the_size_the_inertia_ratio_promises(
    tmp_path: Path,
) -> None:
    """The bus counter-rotates at ``I_panel * thetaDot / I_yy`` about the hinge axis only."""
    block = _hinge_block(
        mass_kg=MASS_KG,
        inertia_kg_m2=INERTIA,
        angle_init_deg=10.0,
        stiffness_Nm_per_rad=STIFFNESS,
    )
    _theta, theta_dot, hub = _fly_held(tmp_path, "momentum", block)
    at = max(range(len(theta_dot)), key=lambda i: abs(theta_dot[i]))
    promised = math.radians(abs(theta_dot[at])) * INERTIA[1] / IYY
    measured = hub[at][1]
    assert abs(measured) >= 0.98 * promised, (
        f"the bus moves at {measured:.3e} rad/s against the momentum-conserving "
        f"{promised:.3e}: the joint does not push on the vehicle"
    )
    assert abs(measured) <= 1.02 * promised, (
        f"the bus moves at {measured:.3e} rad/s, over the momentum-conserving "
        f"{promised:.3e}: the joint gives back more than it is handed"
    )
    assert measured * theta_dot[at] < 0.0, (
        f"bus rate {measured:+.3e} rides with panel rate {theta_dot[at]:+.3e}, not against it"
    )
    for axis in (0, 2):
        assert max(abs(row[axis]) for row in hub) == 0.0, (
            f"axis {axis} moves with a joint on axis 1 and no other torque declared"
        )


def test_the_offset_mass_adds_its_parallel_axis_term_to_the_beat(tmp_path: Path) -> None:
    """An offset mass lengthens the period to ``2*pi*sqrt((I + m*d^2)/k)``.

    ``inertia_kg_m2`` is the panel's own inertia, not inertia about the hinge.
    """

    def block(distance: float) -> str:
        return _hinge_block(
            mass_kg=MASS_KG,
            inertia_kg_m2=INERTIA,
            angle_init_deg=10.0,
            stiffness_Nm_per_rad=STIFFNESS,
            com_distance_m=distance,
        )

    root, _root_rate, _root_hub = _fly_held(tmp_path, "root", block(0.0))
    tip, _tip_rate, _tip_hub = _fly_held(tmp_path, "tip", block(1.0))
    root_beats, tip_beats = _crossings(root), _crossings(tip)
    assert len(root_beats) >= 4 and len(tip_beats) >= 3, "neither swing completed enough beats"
    root_period = (root_beats[-1] - root_beats[0]) / (len(root_beats) - 1)
    tip_period = (tip_beats[-1] - tip_beats[0]) / (len(tip_beats) - 1)
    promised = math.sqrt((INERTIA[1] + MASS_KG * 1.0**2) / INERTIA[1])
    measured = tip_period / root_period
    assert abs(measured - promised) <= 0.03 * promised, (
        f"moving the array to 1 m changed the beat by {measured:.4f}x, not the "
        f"{promised:.4f}x that m*d^2 adds to {INERTIA[1]} kg*m^2"
    )


def test_a_sprung_hinge_settles_at_its_reference_angle(tmp_path: Path) -> None:
    """With a spring, ``angle_ref_deg`` is where the damped joint comes to rest."""
    block = _hinge_block(
        mass_kg=MASS_KG,
        angle_init_deg=10.0,
        angle_ref_deg=30.0,
        stiffness_Nm_per_rad=0.5,
        damping_Nm_s_per_rad=0.5,
    )
    theta, _rate, _hub = _fly_held(tmp_path, "ref_sprung", block)
    assert abs(theta[-1] - 30.0) < 0.1, f"the sprung hinge rested at {theta[-1]:.3f} deg"


def test_a_hinge_motor_drives_the_joint_to_its_target(tmp_path: Path) -> None:
    """A ``[spacecraft.hinge.motor]`` holds the joint at its target and turns the bus back."""
    block = _hinge_block(mass_kg=MASS_KG, angle_init_deg=0.0) + (
        "\n[spacecraft.hinge.motor]\nkp_Nm_per_rad = 0.5\nkd_Nm_s_per_rad = 1.0\n"
        "angle_deg = -20.0\n"
    )
    theta, _rate, hub = _fly_held(tmp_path, "motor", block)
    assert abs(theta[-1] + 20.0) < 0.1, f"the motor left the hinge at {theta[-1]:.3f} deg"
    assert max(rate[1] for rate in hub) > 0.0, "the bus never turned against the motor"
