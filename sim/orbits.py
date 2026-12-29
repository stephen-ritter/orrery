"""A light orbit model for planning: the central body's gravity, flown for many states at once.

A route's burns (``sim/route.py``) and a drift after thrust stops (``sim/approach.py``) are
first worked out here. It has no Sun, Moon, drag or attitude; a prediction's copy has them.
States are rows of ``r[3], v[3]``, inertial and relative to the central body.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

#: Gravitational parameter [m^3/s^2] of each central body, as Basilisk states it.
MU = {
    "mercury": 2.203208e13,
    "venus": 3.24858599e14,
    "earth": 3.98600436e14,
    "moon": 4.902799e12,
    "mars": 4.2828314e13,
}
#: Equatorial radius [m] of each, which an altitude is measured from.
RADIUS_M = {
    "mercury": 2.4397e6,
    "venus": 6.0518e6,
    "earth": 6378136.6,
    "moon": 1.7374e6,
    "mars": 3.39619e6,
}
EARTH_J2 = 1.08262668e-3
#: The longest integration step [s]; RK4 at it holds a low orbit to centimetres per revolution.
STEP_S = 10.0


class OrbitError(ValueError):
    """An orbit or a transfer the model cannot work out; the message says why."""


@dataclass(frozen=True)
class Gravity:
    """The central body's pull: a point mass, and its oblateness where the scenario has it.

    ``radius_m`` is its equatorial radius.
    """

    mu: float
    radius_m: float
    j2: float = 0.0

    @classmethod
    def of(cls, doc: Mapping[str, Any]) -> Gravity:
        """Return the gravity the scenario document's central body has."""
        world = doc.get("world") or {}
        name = str(world.get("central_body", "earth")).lower()
        entry: Mapping[str, Any] = next(
            (g for g in world.get("gravities") or [] if str(g.get("name", "")).lower() == name), {}
        )
        mu = entry.get("mu") or MU.get(name)
        radius = entry.get("radius") or RADIUS_M.get(name)
        if mu is None or radius is None:
            raise OrbitError(f"no gravitational parameter and radius are known for {name!r}")
        oblate = name == "earth" and (entry.get("grav_order") or 0) >= 2
        return cls(float(mu), float(radius), EARTH_J2 if oblate else 0.0)

    def acceleration(self, r: np.ndarray) -> np.ndarray:
        """Return the acceleration at each row of ``r``."""
        distance = np.linalg.norm(r, axis=-1, keepdims=True)
        pull = -self.mu * r / distance**3
        if self.j2:
            z2 = (r[..., 2:3] / distance) ** 2
            k = 1.5 * self.j2 * self.mu * self.radius_m**2 / distance**5
            pull = pull + k * r * (5.0 * z2 - np.array([1.0, 1.0, 3.0]))
        return pull

    def period(self, state: np.ndarray) -> float:
        """Return the orbital period of one state [s]."""
        return float(2.0 * np.pi * np.sqrt(self.axis(state) ** 3 / self.mu))

    def axis(self, state: np.ndarray) -> float:
        """Return the semi-major axis of one state [m]; refuse one that escapes."""
        r, v = np.linalg.norm(state[:3]), np.linalg.norm(state[3:])
        inverse = 2.0 / r - v * v / self.mu
        if inverse <= 0.0:
            raise OrbitError("the orbit is not closed")
        return float(1.0 / inverse)

    def eccentricity(self, state: np.ndarray) -> float:
        """Return the eccentricity of one state."""
        r, v = state[:3], state[3:]
        out = np.cross(v, np.cross(r, v)) / self.mu - r / np.linalg.norm(r)
        return float(np.linalg.norm(out))


def inclination(state: np.ndarray) -> float:
    """Return the inclination of one state to the inertial equator [rad]."""
    h = np.cross(state[:3], state[3:])
    return float(np.arccos(np.clip(h[2] / np.linalg.norm(h), -1.0, 1.0)))


def _step(gravity: Gravity, states: np.ndarray, h: np.ndarray) -> np.ndarray:
    """One RK4 step of ``h`` seconds per row."""

    def rate(s: np.ndarray) -> np.ndarray:
        return np.concatenate([s[..., 3:], gravity.acceleration(s[..., :3])], axis=-1)

    k1 = rate(states)
    k2 = rate(states + 0.5 * h * k1)
    k3 = rate(states + 0.5 * h * k2)
    k4 = rate(states + h * k3)
    return states + h / 6.0 * (k1 + 2.0 * k2 + 2.0 * k3 + k4)


def coast(gravity: Gravity, states: np.ndarray, seconds: float | np.ndarray) -> np.ndarray:
    """Return ``states`` after ``seconds``, one duration for all rows or one per row."""
    states = np.array(states, dtype=float)
    duration = np.broadcast_to(np.asarray(seconds, dtype=float), states.shape[:-1])
    steps = max(1, int(np.ceil(np.abs(duration).max() / STEP_S)))
    h = (duration / steps)[..., None]
    for _ in range(steps):
        states = _step(gravity, states, h)
    return states


def path(gravity: Gravity, states: np.ndarray, seconds: float) -> tuple[np.ndarray, np.ndarray]:
    """Return the times and every state along a coast: (time), (time, ...states' shape)."""
    states = np.array(states, dtype=float)
    steps = max(1, int(np.ceil(seconds / STEP_S)))
    h = np.full((*states.shape[:-1], 1), seconds / steps)
    out = [states]
    for _ in range(steps):
        out.append(_step(gravity, out[-1], h))
    return np.linspace(0.0, seconds, steps + 1), np.stack(out)
