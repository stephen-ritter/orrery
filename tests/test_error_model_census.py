"""Inventory of instrument error terms declared in scenario TOML, and which ones a check bounds.

A new error term fails here until it is listed with what would bound it. Scenarios are
parsed as raw TOML so only explicitly written fields count.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from sim.parts import load_registry

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"

# Field-name fragments that describe a magnitude of instrument error.
ERROR_FRAGMENTS = ("bias", "walk", "scale", "noise", "sigma", "limit", "correlation")

# Mounting orientations, not errors.
MOUNT_FIELDS = frozenset({"sigma_SB", "sigma_PB", "sigma_BN"})

# Every instrument error term written in the scenarios, as ``type.field``.
DECLARED_TERMS = frozenset(
    {
        "coarseSunSensor.noise_sigma",
        "imuSensor.gyro_bias",
        "imuSensor.gyro_walk",
        "magnetometer.noise_sigma",
        "relativeNav.bearing_sigma_deg",
        "relativeNav.range_sigma_m",
        "starTracker.white_noise",
    }
)

# Why each term has no registry bound.
UNBOUNDED = {
    "coarseSunSensor.noise_sigma": (
        "no row carries a CSS reading's result: `sunaspect` reports the aspect and "
        "names no sigma, so the datasheet figure is sim detail"
    ),
    "imuSensor.gyro_bias": (
        "bounded in effect by `attitude`'s tracker-derived sigma, because the estimate "
        "is what is graded; the raw gyro report carries no promise of its own"
    ),
    "imuSensor.gyro_walk": (
        "as the bias: absorbed by the filter over the horizon, and a bound on the "
        "report would need the correlation time, which the row does not store"
    ),
    "magnetometer.noise_sigma": (
        "the magnetometer feeds attitude determination and no row of its own, so its "
        "sigma reaches the ground only inside the attitude estimate"
    ),
    "relativeNav.bearing_sigma_deg": (
        "the ground gets the filter's estimate and not a reading; the filter states its own "
        "error, which predictions draw from"
    ),
    "relativeNav.range_sigma_m": "as the bearing: it reaches the ground inside the estimate",
}


def _written_terms() -> frozenset[str]:
    """Every ``sensor-type.field`` in the scenarios that describes instrument error."""
    terms: set[str] = set()
    for path in sorted(SCENARIOS.glob("*.toml")):
        with path.open("rb") as handle:
            document = tomllib.load(handle)
        for vehicle in document.get("spacecraft", []):
            if not isinstance(vehicle, dict):
                continue
            for sensor in vehicle.get("sensors", []):
                if not isinstance(sensor, dict):
                    continue
                kind = str(sensor.get("type", "?"))
                for field in sensor:
                    if field in MOUNT_FIELDS:
                        continue
                    if any(fragment in field for fragment in ERROR_FRAGMENTS):
                        terms.add(f"{kind}.{field}")
    return frozenset(terms)


def _bounded_fields() -> frozenset[str]:
    """Schema field names the registry reads bounds from."""
    return frozenset(value for row in load_registry() for value in row.declared.values())


def _written_disturbances() -> frozenset[str]:
    """Every disturbance type declared in the scenarios."""
    kinds: set[str] = set()
    for path in sorted(SCENARIOS.glob("*.toml")):
        with path.open("rb") as handle:
            document = tomllib.load(handle)
        for vehicle in document.get("spacecraft", []):
            if not isinstance(vehicle, dict):
                continue
            for disturbance in vehicle.get("disturbances", []):
                if isinstance(disturbance, dict):
                    kinds.add(str(disturbance.get("type", "?")))
    return frozenset(kinds)


def test_the_sims_declare_only_the_censused_disturbances() -> None:
    """Gravity gradient and drag, which load the momentum scenarios' wheels, are the only ones.

    A disturbance leaves flight-minus-truth unchanged (`tests/test_disturbance_dynamics.py`),
    so no truth check covers it; the momentum objectives grade its effect instead.
    """
    assert _written_disturbances() == {"drag", "gravityGradient"}, sorted(_written_disturbances())


def test_the_sims_declare_exactly_the_censused_error_terms() -> None:
    """The scenarios declare exactly the listed error terms."""
    assert _written_terms() == DECLARED_TERMS, (
        f"sims declare {sorted(_written_terms() ^ DECLARED_TERMS)} beyond the census"
    )


def test_only_one_declared_term_is_named_by_a_bound() -> None:
    """The registry bounds only the star tracker's white noise among the declared terms."""
    bounded = _bounded_fields()
    named = {term for term in DECLARED_TERMS if term.split(".", 1)[1] in bounded}
    assert named == {"starTracker.white_noise"}, sorted(named)
    unbounded = DECLARED_TERMS - named
    assert unbounded == frozenset(UNBOUNDED), sorted(unbounded ^ frozenset(UNBOUNDED))


def test_no_sim_declares_a_factor() -> None:
    """No scenario declares a scale factor, which has no registry bound.

    Its effect depends on the maneuver (`tests/test_gyro_scale_check.py`); document it in
    `docs/data_provenance.md` or bound it before adding one.
    """
    factors = {term for term in _written_terms() if "scale" in term}
    assert not factors, sorted(factors)
