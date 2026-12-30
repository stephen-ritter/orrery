"""Correction burns: small burns partway along a route's leg, sized when they are due.

A route (``sim/route.py``) fixes when each correction is flown and the place it aims for. Its
Δv is worked out at that time from what the ground knows of the vehicles then, never from the
simulation's truth: the state is coasted to the arrival on the light model, and the burn takes
out the miss. On a leg with corrections the planned burns are sized the same way: the
``departure`` of each arc from where the vehicle is, and the ``stop`` at the end.

A change to the plan is not made when it is smaller than the error of the ground's own
knowledge. One that would break an approach rule is cut to the part that does not. One far
larger than its arc's burn is refused, since the leg has gone wrong in a way that needs a new plan.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from sim.approach import Rules
from sim.gates import allowed_m
from sim.ground_model import GroundModel, Sensing, section
from sim.maneuvers import ric_basis
from sim.orbits import Gravity, coast
from sim.route import SAMPLE_S, shoot

#: The parts of a correction tried in turn where the whole of it breaks an approach rule.
SHARES = (1.0, 0.75, 0.5, 0.25)
#: The standard deviation of a GNSS receiver's error walk, in its stated sigmas.
RECEIVER_SIGMAS = 2.0


class CorrectionError(ValueError):
    """A correction that should not be flown; the message says why."""


def _errors(
    model: GroundModel, sensors: Mapping[str, Sensing], name: str
) -> dict[str, tuple[float, float]]:
    """Return the 1-sigma position and velocity errors in ``name``'s state, by whose they are."""
    stated = model.state.get(name)
    if stated is None:
        read = sensors.get(name, Sensing())
        if read.relative_to is not None:
            own = {f"{name} beside": (read.position_m, read.velocity_mps)}
            return {**_errors(model, sensors, read.relative_to), **own}
        return {name: (RECEIVER_SIGMAS * read.position_m, RECEIVER_SIGMAS * read.velocity_mps)}
    own = {name: (stated.position_m, stated.velocity_mps)}
    if stated.relative_to is None:
        return own
    return {**_errors(model, sensors, stated.relative_to), **own}


def relative_errors(
    model: GroundModel, sensors: Mapping[str, Sensing], craft: str, target: str
) -> tuple[float, float]:
    """Return the 1-sigma position and velocity errors per axis of one state from another.

    An error the two states share moves both alike, so it is left out.
    """
    a, b = _errors(model, sensors, craft), _errors(model, sensors, target)
    alone = [{**a, **b}[name] for name in a.keys() ^ b.keys()]
    return math.hypot(*(p for p, _ in alone)), math.hypot(*(v for _, v in alone))


def doubt_mps(
    model: GroundModel, sensors: Mapping[str, Sensing], craft: str, target: str, seconds: float
) -> float:
    """Return the size of the correction that errors in the ground's knowledge alone ask for."""
    position, velocity = relative_errors(model, sensors, craft, target)
    return math.sqrt(3.0) * math.hypot(velocity, position / seconds)


def foresee(
    corrector: Corrector,
    record: Mapping[str, Any],
    states: Mapping[str, np.ndarray],
    start_t: float,
) -> list[dict[str, Any] | None]:
    """Return, for each place on a worked-out route, the miss the ground's errors alone make.

    The errors are carried to the arrival from the last burn before it sized by a new estimate,
    or from the snapshot at ``start_t``, whose ``states`` these are. A correction that the
    ground's errors would need over its limit does not count, since none is flown. ``cause``
    tells a miss over ``allowed_m`` that corrections can take out (``growth``) from one the
    ground's knowledge of the place already makes (``navigation``); None where it is allowed.
    """
    name = record["spacecraft"]
    out: list[dict[str, Any] | None] = []
    for goal in record["goals"]:
        if "around" not in goal:
            out.append(None)
            continue
        errors = relative_errors(corrector.model, corrector.sensors, name, goal["around"])
        arrive = float(goal["arrive_t"])
        since = start_t
        for order in record["corrections"]:
            seconds = float(order["until"]) - float(order["t"])
            if order["role"] == "stop" or order["t"] >= arrive or seconds <= 0.0:
                continue
            doubt = doubt_mps(corrector.model, corrector.sensors, name, order["around"], seconds)
            if doubt <= order["limit_mps"]:
                since = max(since, float(order["t"]))
        craft = coast(corrector.gravity, states[name][None, :6], since - start_t)[0]
        tried = np.repeat(craft[None], 7, axis=0)
        tried[1:] += np.diag([errors[0]] * 3 + [errors[1]] * 3)
        ends = coast(corrector.gravity, tried, arrive - since)[:, :3]
        miss = float(np.linalg.norm(ends[1:] - ends[0]))
        distance = float(np.linalg.norm(goal.get("position_m", goal.get("in_track_m"))))
        allowed = allowed_m(distance)
        known = math.sqrt(3.0) * errors[0]
        cause = None if miss <= allowed else "navigation" if known > allowed else "growth"
        out.append({"miss_m": miss, "known_m": known, "allowed_m": allowed, "cause": cause})
    return out


class Corrector:
    """Sizes a scenario's corrections from the states the ground knows."""

    def __init__(self, document: Mapping[str, Any], sensors: Mapping[str, Sensing]) -> None:
        """Take the scenario's gravity, rules and what its ground knows."""
        self.document = document
        self.sensors = sensors
        self.model = section(document)
        self.gravity = Gravity.of(document)

    def size(
        self, order: Mapping[str, Any], states: Mapping[str, np.ndarray], t: float
    ) -> dict[str, Any]:
        """Return the Δv ``order`` takes now, or why none is flown or the planned one is kept.

        ``states`` hold each spacecraft's ``r, v, sigma`` as the ground knows them; ``t`` is on
        the clock of the order's ``until``. ``miss_m`` is how far off the arrival is by the plan.
        CorrectionError when the change to the plan is over the order's limit.
        """
        craft, target = states[order["vehicle"]][:6], states[order["around"]][:6]
        if order["role"] == "stop":
            return self._stop(order, craft, target)
        seconds = float(order["until"]) - t
        if seconds <= 0.0:
            raise CorrectionError("its arrival has passed")
        planned = np.asarray(order.get("dv_N", (0.0, 0.0, 0.0)), dtype=float)
        left = craft + np.concatenate([np.zeros(3), planned])
        there, ends = coast(self.gravity, np.stack([target, left]), seconds)
        aim = there[:3] + ric_basis(there[:3], there[3:]).T @ np.asarray(order["aim_m"])
        aim = aim - np.asarray(order["drift_m"])
        miss = float(np.linalg.norm(aim - ends[:3]))
        change, near, _ = shoot(self.gravity, left[None], aim[None], np.array([seconds]))
        size = float(np.linalg.norm(change[0]))
        doubt = doubt_mps(self.model, self.sensors, order["vehicle"], order["around"], seconds)
        why = None
        if size <= doubt:
            why = f"{size:.4f} m/s is within the {doubt:.4f} m/s the ground's errors make"
        elif near[0] >= miss:
            why = "no burn here brings the arrival nearer"
        else:
            self._limit(order, size)
            share = self._allowed(order, states, planned, change[0], seconds)
            if share:
                dv = planned + share * change[0]
                size = float(np.linalg.norm(dv))
                return {
                    "dv_N": dv.tolist(),
                    "size_mps": size,
                    "miss_m": miss,
                    "share": share,
                    "skipped": None,
                }
            why = "it would break an approach rule that the plan's way keeps"
        found = {"dv_N": None, "size_mps": size, "miss_m": miss, "skipped": why}
        if order["role"] == "departure":
            size = float(np.linalg.norm(planned))
            found.update(dv_N=planned.tolist(), size_mps=size, skipped=None, share=0.0)
        return found

    def _stop(
        self, order: Mapping[str, Any], craft: np.ndarray, target: np.ndarray
    ) -> dict[str, Any]:
        """Return the Δv that stops the vehicle at the end of its way.

        A vehicle at rest above or below its place is on an orbit of another period, and slides
        away along the track; the stop leaves it the speed that keeps the period of the place.
        """
        rho = craft[:3] - target[:3]
        turn = np.cross(target[:3], target[3:]) / float(target[:3] @ target[:3])
        frame = ric_basis(target[:3], target[3:])
        off = frame @ rho - np.asarray(order["aim_m"])
        keep = -2.0 * float(np.linalg.norm(turn)) * float(off[0]) * frame[1]
        dv = target[3:] + np.cross(turn, rho) + keep - craft[3:]
        self._limit(order, float(np.linalg.norm(dv - np.asarray(order["dv_N"]))))
        miss = float(np.linalg.norm(off))
        size = float(np.linalg.norm(dv))
        return {"dv_N": dv.tolist(), "size_mps": size, "miss_m": miss, "skipped": None}

    @staticmethod
    def _limit(order: Mapping[str, Any], size: float) -> None:
        limit = float(order["limit_mps"])
        if size > limit:
            raise CorrectionError(
                f"it needs {size:.3f} m/s, over the {limit:.3f} m/s a correction here may take; "
                "plan again from here"
            )

    def _allowed(
        self,
        order: Mapping[str, Any],
        states: Mapping[str, np.ndarray],
        planned: np.ndarray,
        change: np.ndarray,
        seconds: float,
    ) -> float:
        """Return the largest of ``SHARES`` of ``change`` that breaks no rule, 0 when none is.

        A rule the plan's own way breaks from here does not hold a change back, and neither does
        a drift that is not clear if thrust stops where the plan's is not (the order's ``clear``).
        """
        rules = Rules(self.document, order["vehicle"], {k: v[6:9] for k, v in states.items()})
        if not rules.pairs:
            return SHARES[0]
        shares = np.array([0.0, *SHARES])
        ways = np.repeat(states[order["vehicle"]][None, :6], len(shares), axis=0)
        ways[:, 3:] += planned + shares[:, None] * change
        others = {k: np.repeat(v[None, :6], len(shares), axis=0) for k, v in states.items()}
        clear = rules.clear(ways, others) | (not order["clear"])
        count = max(2, math.ceil(seconds / SAMPLE_S))
        flown, around = [ways], {k: [v] for k, v in others.items()}
        for _ in range(count):
            flown.append(coast(self.gravity, flown[-1], seconds / count))
            for rows in around.values():
                rows.append(coast(self.gravity, rows[-1], seconds / count))
        kept = rules.kept(np.stack(flown), {k: np.stack(v) for k, v in around.items()})
        good = (kept | ~kept[0]) & (clear | ~clear[0])
        return next((float(s) for s, ok in zip(shares[1:], good[1:], strict=True) if ok), 0.0)
