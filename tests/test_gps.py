"""GNSS receiver declared in the scenario manifest and built as a Basilisk `SimpleNav`.

Pins that the fleet manifests declare receivers, that NAVSTATE bytes are the
simulated receiver output within its 3-sigma clamp, that the noise seed does not
depend on names, and that a vehicle without a receiver streams no NavState.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from bskforge import load_scenario

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import available, decode_nav_state
from sim.scenario_events import load_config
from sim.truth_checks import declared_sigmas

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

SCENARIOS = fz.DEFAULT_SCENARIO.parent
CHIEF_TOML = SCENARIOS / "chief.toml"
PAIR_TOML = SCENARIOS / "pair_ops.toml"

_MINIMAL_TOML = """\
[simulation]
duration = 10.0
[simulation.dt]
dynamics = 1.0
fsw = 1.0
[world]
central_body = "earth"
epoch = "2026-03-20 12:00:00.0 TDB"
[world.spice]
enabled = true
[[world.gravities]]
name = "earth"
central = true
[[world.gravities]]
name = "sun"
[[spacecraft]]
name = "{name}"
[spacecraft.orbit]
type = "elements"
[spacecraft.orbit.elements]
a = 7.0e6
{extra}"""

_RECEIVER_TAIL = """[[spacecraft.sensors]]
type = "gpsReceiver"
name = "{sensor}"
"""


def _receiver_toml(name: str, sensor: str = "gnss") -> str:
    return _MINIMAL_TOML.format(name=name, extra=_RECEIVER_TAIL.format(sensor=sensor))


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def _fix(payload: bytes | list[bytes]) -> bytes:
    """Return a receiver's one NavState frame; a healthy receiver always sends one."""
    assert isinstance(payload, bytes), "a healthy receiver sent no NavState"
    return payload


def test_fleet_manifests_equipment_receivers() -> None:
    """Both fleet scenarios declare receivers with the schema's default sigmas."""
    chief = declared_sigmas(CHIEF_TOML)
    assert chief == {"chief": {"gnss": (15.0, 0.01), "attitude": (1.0e-4,), "opnav": None}}
    pair = declared_sigmas(PAIR_TOML)
    # The GEO pair carries cameras, so opnav appears with the schema default sigma.
    assert pair == {
        "chief": {"gnss": (15.0, 0.01), "attitude": (1.0e-4,), "opnav": (0.05,)},
        "deputy": {"gnss": (15.0, 0.01), "attitude": (1.0e-4,), "opnav": (0.05,)},
    }
    # A loaded config agrees with the raw-file read.
    config = load_scenario(PAIR_TOML)
    gps = next(s for s in config.spacecraft[0].sensors if s.type == "gpsReceiver")
    assert (gps.pos_sigma_m, gps.vel_sigma_m_s) == pair["chief"]["gnss"]


def test_sim_receiver_is_the_nav_source_when_installed(tmp_path: Path) -> None:
    """With a declared receiver, NAVSTATE is the SimpleNav output, noisy but within its clamp."""
    scenario = fz.ForgeScenario(_write(tmp_path, "rx.toml", _receiver_toml("sc1")))
    assert scenario.body.has_sim_nav
    scenario.run_to(3.0)
    truth = scenario.body.truth()
    state = decode_nav_state(_fix(scenario.body.nav_state_bytes(scenario.body.sim_time_s, 0)))
    dr = np.asarray(state.r_bn_n, dtype=float) - np.asarray(truth.r_bn_n, dtype=float)
    dv = np.asarray(state.v_bn_n, dtype=float) - np.asarray(truth.v_bn_n, dtype=float)
    dr_norm, dv_norm = float(np.linalg.norm(dr)), float(np.linalg.norm(dv))
    pos_sigma, vel_sigma = 15.0, 0.01
    # Basilisk clamps each error component at 3 sigma; a live receiver must also differ from truth.
    assert dr_norm <= 1.01 * 3.0 * 3.0**0.5 * pos_sigma, f"over the clamp: {dr_norm:.1f} m"
    assert dr_norm >= 0.2 * pos_sigma, f"reads truth, not an instrument: {dr_norm:.2f} m"
    assert dv_norm <= 1.01 * 3.0 * 3.0**0.5 * vel_sigma
    assert dv_norm >= 0.2 * vel_sigma


def test_vehicle_without_receiver_streams_no_nav(tmp_path: Path) -> None:
    """A vehicle without a `gpsReceiver` has no NAVSTATE observer."""
    scenario = fz.ForgeScenario(
        _write(tmp_path, "bare.toml", _MINIMAL_TOML.format(name="sc1", extra=""))
    )
    assert not scenario.body.has_sim_nav
    assert "NAVSTATE" not in scenario._driver.channels[0].observers


def test_rename_cannot_redraw_the_receivers_luck(tmp_path: Path) -> None:
    """Identical receivers on differently named vehicles draw identical noise."""
    one = fz.ForgeScenario(_write(tmp_path, "one.toml", _receiver_toml("alpha")))
    two = fz.ForgeScenario(_write(tmp_path, "two.toml", _receiver_toml("bravo", "radio")))
    one.run_to(2.0)
    two.run_to(2.0)
    fix_one = decode_nav_state(_fix(one.body.nav_state_bytes(one.body.sim_time_s, 0)))
    fix_two = decode_nav_state(_fix(two.body.nav_state_bytes(two.body.sim_time_s, 0)))
    assert np.array_equal(fix_one.r_bn_n, fix_two.r_bn_n), (
        "receiver luck depends on the vehicle/sensor NAME - reseeded by a rename"
    )
    assert np.array_equal(fix_one.v_bn_n, fix_two.v_bn_n)


def test_every_checked_in_receiver_draws_its_own_noise() -> None:
    """No two receivers in one scenario share a seed, so a pair's relative fix carries an error."""
    pairs = 0
    for path in sorted(SCENARIOS.glob("*.toml")):
        craft = load_config(path)[0].spacecraft
        seeds = [s.rng_seed for sc in craft for s in sc.sensors if s.type == "gpsReceiver"]
        pairs += len(seeds) > 1
        assert len(set(seeds)) == len(seeds), f"{path.name}: receivers share a seed in {seeds}"
    assert pairs, "no scenario carries two receivers - this test would pass vacuously"


def test_two_receivers_give_a_relative_fix_with_an_error(tmp_path: Path) -> None:
    """Receivers with different seeds disagree about where the pair is relative to each other."""
    seeded = _receiver_toml("alpha"), _receiver_toml("bravo") + "rng_seed = 2\n"
    errors = []
    for body in seeded:
        world = fz.ForgeScenario(_write(tmp_path, "rx.toml", body))
        world.run_to(3.0)
        fix = decode_nav_state(_fix(world.body.nav_state_bytes(world.body.sim_time_s, 0)))
        errors.append(np.asarray(fix.r_bn_n) - np.asarray(world.body.truth().r_bn_n))
        world.close()
    relative = float(np.linalg.norm(errors[1] - errors[0]))
    assert relative >= 1.0, f"expected a relative error of metres, saw {relative:.3f} m"
