"""Light time on the space link: the per-tick delay and the bound a scenario plans CFDP with.

The world puts the one-way light time to the best station in each access row; the link
emulator holds every frame that long (``sim/link_emulator.py``). Before a run, the farthest
a spacecraft can get from its stations bounds the round trip, and both CFDP engines (CF on
board, the COSMOS engine on the ground) lengthen their ACK, NAK and inactivity timers by
twice that round trip, rounded to whole seconds.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from bskforge.schema.root import ScenarioConfig

LIGHT_SPEED_M_S = 299_792_458.0
#: CF's class 2 ACK and NAK timers with no light time [s].
CF_TIMER_S = 5
#: CF's class 2 ACK and NAK retry limits.
CF_TIMER_LIMIT = 12
#: CF's inactivity timer with no light time [s].
CF_INACTIVITY_S = 120
#: Equatorial radius [m] of the central bodies orrery scenarios fly around.
BODY_RADIUS_M = {
    "earth": 6378136.6,
    "moon": 1738100.0,
    "mars": 3396190.0,
    "mars_barycenter": 3396190.0,
}
#: Gravitational parameter [m^3/s^2] of those bodies.
BODY_MU = {
    "earth": 3.986004415e14,
    "moon": 4.902799e12,
    "mars": 4.28283100e13,
    "mars_barycenter": 4.28283100e13,
}


@dataclass(frozen=True)
class CfdpTimers:
    """CFDP class 2 timers for one spacecraft's link, in whole seconds."""

    ack_s: int
    nak_s: int
    inactivity_s: int
    limit: int = CF_TIMER_LIMIT


def farthest_range_m(config: ScenarioConfig, vehicle: str) -> float:
    """Return an upper bound on ``vehicle``'s range to any station on the central body [m].

    The bound is apoapsis plus the body's radius for a bound orbit, and the initial radius
    plus the initial speed over the whole run for an unbound one. A spacecraft with no
    ground station returns 0.
    """
    craft = next((sc for sc in config.spacecraft if sc.name == vehicle), None)
    if craft is None or not craft.ground_stations:
        return 0.0
    body = config.world.central_body.lower()
    radius = BODY_RADIUS_M.get(body, BODY_RADIUS_M["earth"])
    mu = BODY_MU.get(body, BODY_MU["earth"])
    orbit = craft.orbit
    if orbit is None:
        return radius
    if orbit.type == "elements":
        a, e = float(orbit.elements.a), float(orbit.elements.e)
        if 0.0 < a and e < 1.0:
            return a * (1.0 + e) + radius
        # Unbound: start where the true anomaly puts it, at no more than periapsis speed.
        periapsis = abs(a) * abs(1.0 - e) or abs(a)
        p = abs(a) * abs(1.0 - e * e) or 2.0 * periapsis
        nu = math.radians(float(orbit.elements.trueAnomaly))
        r0 = p / max(1e-9, 1.0 + e * math.cos(nu))
        v0 = math.sqrt(mu * (2.0 / periapsis + 1.0 / abs(a)))
    elif orbit.type == "rv":
        r0 = math.dist(orbit.rv.position, (0.0, 0.0, 0.0))
        v0 = math.dist(orbit.rv.velocity, (0.0, 0.0, 0.0))
        energy = v0 * v0 / 2.0 - mu / r0 if r0 > 0 else 0.0
        if r0 > 0 and energy < 0.0:
            a = -mu / (2.0 * energy)
            h = _angular_momentum(orbit.rv.position, orbit.rv.velocity)
            e = math.sqrt(max(0.0, 1.0 - h * h / (mu * a)))
            return a * (1.0 + e) + radius
    else:
        raise ValueError(f"{vehicle}: an orbit of type {orbit.type!r} has no state to bound")
    return r0 + v0 * float(config.simulation.duration) + radius


def _angular_momentum(r: list[float], v: list[float]) -> float:
    hx = r[1] * v[2] - r[2] * v[1]
    hy = r[2] * v[0] - r[0] * v[2]
    hz = r[0] * v[1] - r[1] * v[0]
    return math.sqrt(hx * hx + hy * hy + hz * hz)


def max_round_trip_s(config: ScenarioConfig, vehicle: str) -> float:
    """Return the longest round trip ``vehicle``'s link can see over the run [s]."""
    return 2.0 * farthest_range_m(config, vehicle) / LIGHT_SPEED_M_S


def cfdp_timers(round_trip_s: float) -> CfdpTimers:
    """Return the CFDP timers for a link whose round trip reaches ``round_trip_s``."""
    extra = round(2.0 * max(0.0, round_trip_s))
    return CfdpTimers(CF_TIMER_S + extra, CF_TIMER_S + extra, CF_INACTIVITY_S + extra)
