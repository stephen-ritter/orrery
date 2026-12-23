"""Planned maneuvers a prediction's copy flies (``sim/predict.py``).

A maneuver is a Δv for one vehicle at a run time inside the prediction's window, in the
vehicle's RIC frame at that time (radial, in-track, cross-track) or inertial. Its method
says how the copy delivers it:

- ``impulse``: added to the velocity at once;
- ``thrusters``: the vehicle's thrusters fire at its attitude until the Δv is delivered;
- ``point``: the vehicle turns so its strongest thruster group points along the Δv, then fires.

During a burn an ideal controller holds the attitude, and the direction is fixed inertially
at the burn's start. Burns fly one at a time; the copy refuses a maneuver due mid-burn.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from sim.thruster_alloc import allocate_on_times

METHODS = ("impulse", "thrusters", "point")
FRAMES = ("ric", "inertial")
#: The most maneuvers one plan may hold.
MAX_MANEUVERS = 20
#: The largest Δv one maneuver may ask for [m/s].
MAX_DV_MPS = 1000.0
#: The longest one burn may fire [s].
MAX_BURN_S = 3600.0
#: A burn ends when the Δv it has ordered is within this fraction of the plan's.
BURN_TOLERANCE = 1e-6
#: How far a burn may push off its Δv, where the thrusters cannot push exactly along it [rad].
MAX_OFF_AXIS_RAD = math.radians(1.0)


class PlanError(ValueError):
    """A plan that cannot be flown; the message says why."""


@dataclass(frozen=True)
class Maneuver:
    """One planned Δv: who, when (run time), how much, in which frame and by which method."""

    spacecraft: str
    t: float
    dv_mps: list[float]
    frame: str = "ric"
    method: str = "impulse"

    def to_dict(self) -> dict[str, Any]:
        """Return the maneuver as JSON-ready data."""
        return asdict(self)


def parse(data: Any, names: Sequence[str], start_t: float, horizon_s: float) -> list[Maneuver]:  # noqa: ANN401 - JSON
    """Return the plan in ``data`` in time order, refusing one the window cannot fly."""
    if not isinstance(data, list):
        raise PlanError("a plan is a list of maneuvers")
    if len(data) > MAX_MANEUVERS:
        raise PlanError(f"a plan holds at most {MAX_MANEUVERS} maneuvers")
    out = []
    for n, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise PlanError(f"maneuver {n} is not an object")
        extra = set(item) - {"spacecraft", "t", "dv_mps", "frame", "method"}
        if extra:
            raise PlanError(f"maneuver {n} has unknown fields {sorted(extra)}")
        name = item.get("spacecraft")
        if name not in names:
            raise PlanError(f"maneuver {n}: {name!r} is not one of {list(names)}")
        t = item.get("t")
        if not isinstance(t, (int, float)) or not math.isfinite(t):
            raise PlanError(f"maneuver {n}: t is a run time in seconds")
        if not start_t < t < start_t + horizon_s:
            raise PlanError(
                f"maneuver {n}: t={t:g} s is outside the window "
                f"({start_t:g} s, {start_t + horizon_s:g} s)"
            )
        dv = item.get("dv_mps")
        if (
            not isinstance(dv, list)
            or len(dv) != 3
            or not all(isinstance(c, (int, float)) and math.isfinite(c) for c in dv)
        ):
            raise PlanError(f"maneuver {n}: dv_mps is three numbers [m/s]")
        size = float(np.linalg.norm(dv))
        if not 0.0 < size <= MAX_DV_MPS:
            raise PlanError(f"maneuver {n}: |dv| is more than 0 and at most {MAX_DV_MPS:g} m/s")
        frame = item.get("frame", "ric")
        if frame not in FRAMES:
            raise PlanError(f"maneuver {n}: frame is one of {list(FRAMES)}")
        method = item.get("method", "impulse")
        if method not in METHODS:
            raise PlanError(f"maneuver {n}: method is one of {list(METHODS)}")
        out.append(Maneuver(name, float(t), [float(c) for c in dv], frame, method))
    return sorted(out, key=lambda m: m.t)


def ric_basis(r: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Return the rows R, I, C of the RIC frame of an orbit at ``r``, ``v``."""
    radial = r / np.linalg.norm(r)
    h = np.cross(r, v)
    cross = h / np.linalg.norm(h)
    return np.vstack([radial, np.cross(cross, radial), cross])


def inertial_dv(maneuver: Maneuver, r: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Return the maneuver's Δv in the inertial frame for a vehicle at ``r``, ``v``."""
    dv = np.asarray(maneuver.dv_mps, dtype=float)
    return dv if maneuver.frame == "inertial" else ric_basis(r, v).T @ dv


def strongest_axis(directions_B: np.ndarray, max_thrusts_N: np.ndarray) -> np.ndarray:
    """Return the body axis of the thruster group with the largest combined rating."""
    totals: dict[tuple[float, ...], float] = {}
    for d, u in zip(directions_B, max_thrusts_N, strict=True):
        key = tuple(round(float(c), 9) for c in d)
        totals[key] = totals.get(key, 0.0) + float(u)
    best = max(totals.items(), key=lambda item: item[1])[0]
    return np.asarray(best, dtype=float)


def pushable(directions_B: np.ndarray, vector_B: np.ndarray) -> np.ndarray:
    """Return the part of ``vector_B`` the thrusters can push along, if it is within tolerance.

    Attitude knowledge is never exact, so a Δv just outside the thrusters' plane is flown in
    it; one further off than ``MAX_OFF_AXIS_RAD`` is returned as given.
    """
    from scipy.optimize import nnls

    weights, _ = nnls(np.asarray(directions_B, dtype=float).T, vector_B)
    push = np.asarray(directions_B, dtype=float).T @ weights
    size = float(np.linalg.norm(vector_B))
    if float(np.linalg.norm(push - vector_B)) > math.sin(MAX_OFF_AXIS_RAD) * size:
        return vector_B
    return push


def along(
    directions_B: np.ndarray, max_thrusts_N: np.ndarray, axis_B: np.ndarray, dt_s: float
) -> tuple[float, np.ndarray]:
    """Return the largest force the thrusters give exactly along ``axis_B`` and its on-times."""
    unit = axis_B / np.linalg.norm(axis_B)
    low, high = 0.0, float(max_thrusts_N.sum())
    for _ in range(60):
        mid = 0.5 * (low + high)
        if allocate_on_times(
            directions_B, max_thrusts_N, unit * mid, dt_s, tol_N=1e-6 * high
        ).saturated:
            high = mid
        else:
            low = mid
    allocation = allocate_on_times(directions_B, max_thrusts_N, unit * low, dt_s, tol_N=1e-6 * high)
    return low, allocation.on_times_s


def turned_toward(C_BN: np.ndarray, axis_B: np.ndarray, direction_N: np.ndarray) -> np.ndarray:
    """Return ``C_BN`` turned the shortest way so body ``axis_B`` points along ``direction_N``."""
    a = C_BN.T @ (axis_B / np.linalg.norm(axis_B))
    b = direction_N / np.linalg.norm(direction_N)
    k = np.cross(a, b)
    s, c = float(np.linalg.norm(k)), float(np.dot(a, b))
    if s < 1e-12:
        if c > 0.0:
            return C_BN
        # Opposite: half a turn about any axis normal to a.
        k = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(k) < 1e-6:
            k = np.cross(a, [0.0, 1.0, 0.0])
        k, s, c = k / np.linalg.norm(k), 0.0, -1.0
    else:
        k = k / s
    K = np.array([[0.0, -k[2], k[1]], [k[2], 0.0, -k[0]], [-k[1], k[0], 0.0]])
    R = np.eye(3) + s * K + (1.0 - c) * (K @ K)  # takes a to b, in the inertial frame
    return C_BN @ R.T
