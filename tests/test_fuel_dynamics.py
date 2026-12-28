"""A declared fuel tank limits ground burns in the Basilisk simulation, without flight software.

The tank drains as the thrusters fire; the fuel check throttles a burn the tank cannot
cover and refuses burns once it is empty. An empty tank reads exactly zero.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from bskforge import load_scenario

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import BurnCommand, _lib, available, entry
from sim.lockstep import Truth, truth_bytes

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

G0 = 9.80665
ISPS = 100.0  # Basilisk Blank_Thruster default Isp [s]


def _tank_scenario(tmp_path: Path, fuel_kg: float | None) -> Path:
    """Copy burn.toml at rest, with a fuel tank of ``fuel_kg`` on the thrusters if given."""
    text = BURN_TOML.read_text().replace(
        "sigma_BN = [0.05, -0.08, 0.11]\nomega_BN_B = [0.05, -0.04, 0.03]",
        "sigma_BN = [0.0, 0.0, 0.0]\nomega_BN_B = [0.0, 0.0, 0.0]",
    )
    assert text != BURN_TOML.read_text(), "the quiet variant must actually edit the attitude block"
    if fuel_kg is not None:
        # The tank attaches to the last [[spacecraft.effectors]] entry, the thruster group.
        sensors = "\n[[spacecraft.sensors]]\n"
        assert sensors in text, "burn.toml has no [[spacecraft.sensors]] table to insert before"
        tank = f"\n[spacecraft.effectors.fuel_tank]\nfuel_mass = {fuel_kg}\n"
        text = text.replace(sensors, tank + sensors, 1)
    path = tmp_path / ("burn_fuel.toml" if fuel_kg else "burn_quiet_notank.toml")
    path.write_text(text)
    return path


def _fly_body(path: Path) -> tuple[fz.ForgeBody, Any]:
    """Build and initialize the spacecraft without the lockstep loop; return body and sim."""
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    return body, ctx.sim


def _advance(sim: Any, to_s: float) -> None:  # noqa: ANN401 - Basilisk SimBaseClass
    from Basilisk.utilities import macros

    horizon = macros.sec2nano(to_s)
    while sim.TotalSim.CurrentNanos < horizon:
        sim.TotalSim.SingleStepProcesses()


def _ask(tick: int, force_n: float) -> BurnCommand:
    return BurnCommand(
        sim_time_s=float(tick),
        force_n=force_n,
        axis_b=(0.0, 1.0, 0.0),
        frame=tick + 1,
        burn_id=1,
    )


def _burn_for_ticks(
    body: fz.ForgeBody,
    sim: Any,  # noqa: ANN401 - Basilisk SimBaseClass
    first_tick: int,
    ticks: int,
    force_n: float,
) -> None:
    for tick in range(ticks):
        body.apply_burn(_ask(first_tick + tick, force_n))
        _advance(sim, first_tick + tick + 1.0)


# ---- physics ------------------------------------------------------------------


def test_generous_tank_drains_natively_while_the_check_buys(tmp_path: Path) -> None:
    """A 50 g tank serves ten 3 N ticks in full and drains 30/(Isp g0) kg."""
    body, sim = _fly_body(_tank_scenario(tmp_path, 0.05))
    assert body.has_thrusters and body._fuel_out is not None

    _advance(sim, 10.0)
    fresh = body.truth()
    assert fresh.fuel_remaining_kg == pytest.approx(0.05, rel=1e-9), (
        "the unwritten tank message must read as its declared load, not empty"
    )
    assert fresh.fuel_spent_kg == pytest.approx(0.0, abs=1e-12)

    _burn_for_ticks(body, sim, first_tick=10, ticks=10, force_n=3.0)

    burned = body.truth()
    assert burned.burn_ticks_applied == 10.0
    assert burned.burn_impulse_applied_ns == pytest.approx(30.0, rel=1e-9)
    assert burned.fuel_ticks_starved == 0.0 and burned.fuel_ticks_throttled == 0.0
    price = 30.0 / (ISPS * G0)
    assert burned.fuel_spent_kg == pytest.approx(price, rel=1e-4)
    assert burned.fuel_remaining_kg == pytest.approx(0.05 - burned.fuel_spent_kg, abs=1e-12)


def test_thin_tank_throttles_then_starves_and_the_world_goes_silent(
    tmp_path: Path,
) -> None:
    """A 0.5 g tank throttles the first burns, empties to exactly zero, then refuses the rest."""
    load = 0.0005
    body, sim = _fly_body(_tank_scenario(tmp_path, load))
    _advance(sim, 10.0)

    _burn_for_ticks(body, sim, first_tick=10, ticks=6, force_n=3.0)

    dry = body.truth()
    assert dry.fuel_remaining_kg == 0.0, "the empty tank reads exactly zero, not a residue"
    assert dry.fuel_spent_kg == pytest.approx(load, rel=1e-9)
    assert dry.fuel_ticks_throttled >= 1 and dry.fuel_ticks_starved >= 1
    assert dry.fuel_ticks_starved + dry.fuel_ticks_throttled >= 3
    assert dry.burn_ticks_applied == 6.0 - dry.fuel_ticks_starved
    assert dry.burn_impulse_applied_ns == pytest.approx(load * ISPS * G0, rel=1e-6), (
        "the burns got what the tank could pay for"
    )


def test_dry_stays_dry_the_world_never_thrusts_on_empty_credit(tmp_path: Path) -> None:
    """Once the tank is empty, later burns are refused even after a long coast."""
    load = 0.0005
    body, sim = _fly_body(_tank_scenario(tmp_path, load))
    _advance(sim, 10.0)
    _burn_for_ticks(body, sim, first_tick=10, ticks=2, force_n=3.0)
    first = body.truth()
    assert first.fuel_remaining_kg == 0.0

    _advance(sim, 40.0)
    body.apply_burn(
        BurnCommand(sim_time_s=40.0, force_n=5.0, axis_b=(1.0, 0.0, 0.0), frame=41, burn_id=2)
    )
    _advance(sim, 41.0)
    later = body.truth()
    assert later.burn_ticks_applied == first.burn_ticks_applied
    assert later.burn_impulse_applied_ns == first.burn_impulse_applied_ns
    assert later.fuel_ticks_starved == first.fuel_ticks_starved + 1


def test_a_stuck_thruster_leaves_its_fuel_in_the_tank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A throttled burn that never fires does not empty the tank."""
    body, sim = _fly_body(_tank_scenario(tmp_path, 0.0005))
    monkeypatch.setattr(body, "thruster_overrides", lambda on_times: np.zeros_like(on_times))
    _advance(sim, 10.0)
    _burn_for_ticks(body, sim, first_tick=10, ticks=2, force_n=3.0)
    truth = body.truth()
    assert truth.fuel_remaining_kg == pytest.approx(0.0005, rel=1e-9)
    assert truth.fuel_ticks_starved == 0.0


def test_no_tank_declares_absence_not_zero_stock(tmp_path: Path) -> None:
    """Without a tank, fuel masses read NaN (not zero) and the fuel counters stay zero."""
    body, sim = _fly_body(_tank_scenario(tmp_path, None))
    assert body._fuel_out is None

    _advance(sim, 10.0)
    fresh = body.truth()
    assert np.isnan(fresh.fuel_remaining_kg) and np.isnan(fresh.fuel_spent_kg)
    assert fresh.fuel_ticks_starved == 0.0 and fresh.fuel_ticks_throttled == 0.0

    _burn_for_ticks(body, sim, first_tick=10, ticks=3, force_n=3.0)
    burned = body.truth()
    assert burned.burn_ticks_applied == 3.0
    assert np.isnan(burned.fuel_remaining_kg)
    assert burned.fuel_ticks_starved == 0.0 and burned.fuel_ticks_throttled == 0.0


# ---- wire format ----------------------------------------------------------------


def test_truth_wire_carries_the_fuel_rows() -> None:
    """The 176 B truth frame carries the fuel fields by name, NaN included."""
    truth = Truth(
        sim_time_s=7.5,
        r_bn_n=(7e6, 0.0, 0.0),
        v_bn_n=(0.0, 7.5, 0.0),
        sigma_bn=(0.0, 0.0, 0.0, 1.0),
        omega_bn_b=(0.0, 0.0, 0.0),
        burn_impulse_applied_ns=42.5,
        burn_ticks_applied=20.0,
        burn_ticks_saturated=1.0,
        burn_id=3.0,
        fuel_remaining_kg=0.0125,
        fuel_spent_kg=float("nan"),
        fuel_ticks_starved=4.0,
        fuel_ticks_throttled=2.0,
    )
    frame = truth_bytes(truth)
    assert len(frame) == 176, "TruthState is 22 float64s"
    obj = entry("BSK_LINK/TruthState")(_lib().PackedObject(frame))
    assert float(obj["FuelRemainingKg"]()) == pytest.approx(0.0125, rel=1e-12)
    assert float(obj["FuelTicksStarved"]()) == 4.0
    assert float(obj["FuelTicksThrottled"]()) == 2.0
    assert np.isnan(float(obj["FuelSpentKg"]())), "NaN must survive the wire as a declaration"
    assert float(obj["BurnImpulseAppliedNs"]()) == pytest.approx(42.5, rel=1e-12)
