"""Burn allocation: convert a body-frame force request into per-thruster on-times.

FCS forwards a force request once per control tick; Basilisk's
thruster effector pulses within the tick from
``THRArrayOnTimeCmdMsgPayload.OnTimeRequest``. This module computes::

    on_time_i = tick_s * m_i / u_max_i        sum_i m_i * d_i  ~=  force_B

Thrusters sharing a direction form a group; each group takes the positive
projection of the remaining force on its axis, capped at its combined rating and
split by remaining capacity. A request outside the feasible set saturates and the
shortfall is reported, not hidden.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class BurnAllocation:
    """The allocation for one tick's force request.

    ``achieved_force_B`` is the force actually delivered; truth records this, not the request.
    """

    on_times_s: np.ndarray
    achieved_force_B: np.ndarray
    saturated: bool

    def scaled(self, ratio: float) -> BurnAllocation:
        """Return this plan with force and on-times scaled by `ratio`; saturation is kept."""
        return BurnAllocation(
            on_times_s=self.on_times_s * ratio,
            achieved_force_B=self.achieved_force_B * ratio,
            saturated=self.saturated,
        )


def allocate_on_times(
    directions_B: np.ndarray,
    max_thrusts_N: np.ndarray,
    force_B: np.ndarray,
    tick_s: float,
    *,
    tol_N: float = 1e-9,
) -> BurnAllocation:
    """Translate one tick's force request into per-thruster on-times.

    Args:
        directions_B: (n, 3) unit thrust directions in the body frame.
        max_thrusts_N: (n,) per-thruster peak force, all strictly positive.
        force_B: (3,) requested body-frame force vector.
        tick_s: the control tick length; on-times are capped at it.
        tol_N: how far the achieved force may sit from the request before the
            tick counts as saturated.

    Raises:
        ValueError: shapes disagree, a rating is not positive, a direction is
            not a unit vector, or the tick is not a positive span of time.
    """
    dirs = np.asarray(directions_B, dtype=float)
    umax = np.asarray(max_thrusts_N, dtype=float)
    force = np.asarray(force_B, dtype=float)
    if dirs.ndim != 2 or dirs.shape[1] != 3:
        raise ValueError(f"directions must be (n, 3), got shape {dirs.shape}")
    if umax.shape != (dirs.shape[0],):
        raise ValueError(f"max_thrusts must be ({dirs.shape[0]},), got shape {umax.shape}")
    if force.shape != (3,):
        raise ValueError(f"force must be a 3-vector, got shape {force.shape}")
    if np.any(umax <= 0.0):
        raise ValueError("every thruster rating must be strictly positive")
    unit_slack = np.abs(np.linalg.norm(dirs, axis=1) - 1.0)
    if np.any(unit_slack > 1e-6):
        raise ValueError(
            f"thrust directions must be unit vectors (max |d|-1 = {unit_slack.max():.2e})"
        )
    if not tick_s > 0.0:
        raise ValueError(f"tick must be positive, got {tick_s}")

    # Group thrusters by direction, in declaration order so results are deterministic.
    groups: list[list[int]] = []
    seen: dict[tuple[float, float, float], int] = {}
    for index, direction in enumerate(dirs):
        key = (
            round(float(direction[0]), 9),
            round(float(direction[1]), 9),
            round(float(direction[2]), 9),
        )
        if key in seen:
            groups[seen[key]].append(index)
        else:
            seen[key] = len(groups)
            groups.append([index])

    magnitudes = np.zeros(dirs.shape[0])
    remaining = force.copy()
    for _ in range(len(groups) + 1):
        spent = False
        for group in groups:
            room = umax[group] - magnitudes[group]
            if not np.any(room > tol_N):
                continue
            demand = float(dirs[group[0]] @ remaining)
            if demand <= tol_N:
                continue  # this axis cannot reduce the remaining force
            delivered = min(demand, float(room.sum()))
            magnitudes[group] += delivered * room / room.sum()
            remaining = force - magnitudes @ dirs
            spent = True
        if np.linalg.norm(remaining) <= tol_N or not spent:
            break

    achieved = magnitudes @ dirs
    on_times = tick_s * magnitudes / umax
    saturated = bool(np.linalg.norm(force - achieved) > tol_N)
    return BurnAllocation(on_times_s=on_times, achieved_force_B=achieved, saturated=saturated)
