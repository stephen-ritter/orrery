"""Routes: goals one spacecraft is to reach, and the burns that reach them.

A route lists where to be rather than what to burn. Its goals, in the order they are flown:

- ``waypoint``: a place in another spacecraft's RIC frame, at a run time or, without one, at
  the cheapest time there is room for that keeps the approach rules (``sim/approach.py``),
  in several hops where one arc cannot; the vehicle stops there and may hold. A hold with a
  ``gate`` waits for a go before the burns after it are sent.
- ``phase``: a place on another spacecraft's own orbit, ``in_track_m`` along it, after
  ``revs`` revolutions;
- ``altitude``: a circular orbit at a height, by a Hohmann transfer;
- ``inclination``: an orbit plane tilted to the inertial equator by an angle, by a burn where
  the orbit crosses it.

A waypoint or phase may ask for ``corrections``: burns partway along each arc to it, sized
when they are due (``sim/corrections.py``). A route fixes their times and aims.

``solve`` works the burns out on the light orbit model (``sim/orbits.py``), flies them in a
prediction's copy, and corrects them by what the copy did until every goal is met or
``MAX_PASSES`` is spent. The copy is started from what the ground knows, so the route is too.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Annotated, Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from sim.approach import Rules
from sim.maneuvers import MAX_DV_MPS, MAX_MANEUVERS, PlanError, ric_basis
from sim.orbits import Gravity, OrbitError, coast, inclination, path

#: Copies flown to correct a route before its last pass is kept as it is.
MAX_PASSES = 6
#: Seconds from the snapshot to the first burn, unless the route says when to depart.
LEAD_S = 300.0
#: Room after a burn for it to finish before the next goal starts [s].
SETTLE_S = 60.0
#: The shortest transfer offered [s].
SHORTEST_S = 60.0
#: Arrival times compared for one waypoint.
OPTIONS = 60
#: Hops tried in turn until a way to a waypoint keeps the approach rules.
HOPS = (1, 2, 3, 4, 6, 8)
#: Seconds between the points of a candidate path the rules are checked at.
SAMPLE_S = 30.0
#: An arrival dearer than the cheapest by this share, or this much [m/s], is taken when it is
#: earlier: errors in what the ground knows grow with every second of the way.
DEARER = 1.02
SPARE_MPS = 0.1
#: A burn smaller than this is not flown [m/s].
SMALLEST_MPS = 1e-4
#: The most a correction may add [m/s], or this share of its arc's burn where that is more.
CORRECTION_MPS = 0.1
CORRECTION_SHARE = 0.5
#: The eccentricity a Hohmann transfer may start from.
MOST_ECCENTRIC = 0.02


class _Goal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Seconds to stay before the next goal.
    hold_s: float = Field(0.0, ge=0, allow_inf_nan=False)
    #: Whether the burns after the hold wait for a go.
    gate: bool = False


class _Place(_Goal):
    #: Correction burns along each arc of the way, each halving the time that is left.
    corrections: int = Field(0, ge=0, le=3)


class Waypoint(_Place):
    """Be at ``position_m`` (radial, in-track, cross-track of ``around``) at run time ``t``."""

    kind: Literal["waypoint"] = "waypoint"
    around: str
    position_m: list[float] = Field(min_length=3, max_length=3)
    t: float | None = Field(None, allow_inf_nan=False)
    #: Burns the way there is split into, along a line; None for as few as keep the rules.
    hops: int | None = Field(None, ge=1, le=8)
    tolerance_m: float | None = Field(None, gt=0, allow_inf_nan=False)


class Phase(_Place):
    """Be ``in_track_m`` along ``around``'s orbit from it, ahead when positive."""

    kind: Literal["phase"] = "phase"
    around: str
    in_track_m: float = Field(allow_inf_nan=False)
    revs: int = Field(1, ge=1, le=100)


class Altitude(_Goal):
    """Be on a circular orbit ``altitude_m`` above the central body's equatorial radius."""

    kind: Literal["altitude"] = "altitude"
    altitude_m: float = Field(gt=0, allow_inf_nan=False)


class Inclination(_Goal):
    """Be on an orbit ``inclination_deg`` from the inertial equator."""

    kind: Literal["inclination"] = "inclination"
    inclination_deg: float = Field(ge=0, le=180)


Goal = Annotated[Waypoint | Phase | Altitude | Inclination, Field(discriminator="kind")]


class Route(BaseModel):
    """What one spacecraft is to do, and how its burns are flown (``sim/maneuvers.py``)."""

    model_config = ConfigDict(extra="forbid")

    spacecraft: str
    goals: list[Goal] = Field(min_length=1, max_length=MAX_MANEUVERS // 2)
    method: Literal["impulse", "thrusters", "point"] = "thrusters"
    #: Run time of the first burn, or None for ``LEAD_S`` after the snapshot.
    depart_t: float | None = Field(None, allow_inf_nan=False)


_ROUTE = TypeAdapter(Route)


def parse_route(data: Any, names: Sequence[str], start_t: float, horizon_s: float) -> Route:  # noqa: ANN401 - JSON
    """Return the route in ``data``, refusing one that names no one or cannot fit the window."""
    try:
        route = _ROUTE.validate_python(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise PlanError(f"route {where}: {first['msg']}".replace("  ", " ")) from None
    if route.spacecraft not in names:
        raise PlanError(f"route: {route.spacecraft!r} is not one of {list(names)}")
    end = start_t + horizon_s
    if route.depart_t is not None and not start_t < route.depart_t < end:
        raise PlanError(f"route: departure is outside the window ({start_t:g} s, {end:g} s)")
    last = route.depart_t if route.depart_t is not None else start_t
    for n, goal in enumerate(route.goals, start=1):
        around = getattr(goal, "around", None)
        if around is not None and (around not in names or around == route.spacecraft):
            others = [name for name in names if name != route.spacecraft]
            raise PlanError(f"goal {n}: {around!r} is not another spacecraft ({others})")
        if goal.gate and goal.hold_s <= 0:
            raise PlanError(f"goal {n}: a go/no-go needs a hold to wait in")
        if goal.gate and n == len(route.goals):
            raise PlanError(f"goal {n}: the last goal has no burns after it to hold for a go")
        t = getattr(goal, "t", None)
        if t is not None:
            if not last < t < end:
                raise PlanError(
                    f"goal {n}: arrival at t={t:g} s is not between the goal before it and the "
                    f"window's end ({last:g} s, {end:g} s)"
                )
            last = t + goal.hold_s
    return route


@dataclass
class _Burn:
    """One burn of the route at a fixed time; ``kind`` says how its Δv is worked out."""

    goal: int
    kind: Literal["transfer", "stop", "raise", "circularise", "incline"]
    t: float
    #: Where a transfer that is one hop of several ends, in the target's RIC frame [m].
    offset: np.ndarray | None = None


@dataclass
class _Schedule:
    burns: list[_Burn] = field(default_factory=list)
    #: Per goal: when it is reached and when the vehicle leaves it.
    arrive: list[float] = field(default_factory=list)
    depart: list[float] = field(default_factory=list)
    hops: list[int] = field(default_factory=list)
    options: list[list[dict[str, Any]]] = field(default_factory=list)


#: ``fly(maneuvers, until)`` flies a copy; it returns its row times and each craft's states.
Fly = Callable[[list[dict[str, Any]], float], tuple[np.ndarray, dict[str, np.ndarray]]]


def shoot(
    gravity: Gravity, states: np.ndarray, aims: np.ndarray, seconds: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return the Δv that takes each state to its aim, how near it comes, and the arrival state.

    Newton's method on the light model, from a coast. Where the arrival cannot be steered in
    some direction (half or whole revolutions), the smallest Δv that comes nearest is taken.
    """
    n = len(states)
    dv = np.zeros((n, 3))
    nudge = 1e-2
    for _ in range(12):
        tried = np.repeat(states[:, None, :], 4, axis=1)
        tried[:, :, 3:] += dv[:, None, :]
        tried[:, 1:, 3:] += nudge * np.eye(3)
        ends = coast(gravity, tried, np.repeat(seconds[:, None], 4, axis=1))
        miss = aims - ends[:, 0, :3]
        slope = np.swapaxes(ends[:, 1:, :3] - ends[:, :1, :3], 1, 2) / nudge
        step = np.einsum("nij,nj->ni", np.linalg.pinv(slope, rcond=1e-3), miss)
        size = np.linalg.norm(step, axis=1, keepdims=True)
        dv += step * np.minimum(1.0, MAX_DV_MPS / np.maximum(size, 1e-12))
        if float(size.max()) < 1e-7:
            break
    left = states.copy()
    left[:, 3:] += dv
    ends = coast(gravity, left, seconds)
    return dv, np.linalg.norm(aims - ends[:, :3], axis=1), ends


class _Solver:
    """One route being worked out; states are inertial, times are run times."""

    def __init__(
        self,
        route: Route,
        gravity: Gravity,
        states: Mapping[str, np.ndarray],
        start_t: float,
        horizon_s: float,
        grid_s: float,
        rules: Rules | None,
    ) -> None:
        self.rules = rules
        self.route = route
        self.gravity = gravity
        self.start = {k: np.asarray(v, dtype=float) for k, v in states.items()}
        self.start_t = start_t
        self.end_t = start_t + horizon_s
        self.grid_s = grid_s

    def on_grid(self, t: float) -> float:
        """Return ``t`` moved to the nearest time a copy keeps a row at."""
        return self.start_t + round((t - self.start_t) / self.grid_s) * self.grid_s

    def craft(self, name: str, t: float) -> np.ndarray:
        """Return a coasting spacecraft's state at ``t`` on the light model."""
        return coast(self.gravity, self.start[name][None], t - self.start_t)[0]

    def place(self, goal: Waypoint | Phase, target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Return where a goal is and the velocity that stays there, its target at ``target``."""
        r, v = target[:3], target[3:]
        if isinstance(goal, Waypoint):
            offset = np.asarray(goal.position_m, dtype=float)
        else:
            radius = float(np.linalg.norm(r))
            angle = goal.in_track_m / radius
            offset = radius * np.array([math.cos(angle) - 1.0, math.sin(angle), 0.0])
        rho = ric_basis(r, v).T @ offset
        turn = np.cross(r, v) / float(r @ r)
        return r + rho, v + np.cross(turn, rho)

    # ---- the schedule ----------------------------------------------------------------

    def schedule(self) -> _Schedule:
        """Fix every burn's time, flying the route once on the light model."""
        out = _Schedule()
        route = self.route
        lead = route.depart_t if route.depart_t is not None else self.start_t + LEAD_S
        cursor = self.on_grid(lead)
        craft = self.craft(route.spacecraft, cursor)
        for n, goal in enumerate(route.goals):
            options: list[dict[str, Any]] = []
            hops = 1
            begun = len(out.burns)
            if isinstance(goal, Waypoint | Phase):
                arrive, hops, options = self.arrival(n, goal, craft, cursor)
                if isinstance(goal, Waypoint) and hops > 1:
                    for k, offset in enumerate(self.offsets(goal, craft, cursor, hops)):
                        leaves = self.on_grid(cursor + (arrive - cursor) * k / hops)
                        out.burns.append(_Burn(n, "transfer", leaves, offset))
                else:
                    out.burns.append(_Burn(n, "transfer", cursor))
                following = route.goals[n + 1] if n + 1 < len(route.goals) else None
                if goal.hold_s > 0 or not isinstance(following, Waypoint | Phase):
                    out.burns.append(_Burn(n, "stop", arrive))
            elif isinstance(goal, Altitude):
                arrive = self.on_grid(cursor + self.half_transfer(goal, craft))
                out.burns += [_Burn(n, "raise", cursor), _Burn(n, "circularise", arrive)]
            else:
                arrive = self.node(craft, cursor)
                out.burns.append(_Burn(n, "incline", arrive))
            if arrive >= self.end_t - self.grid_s:
                raise PlanError(
                    f"goal {n + 1} is reached at t={arrive:.0f} s, past the window's end at "
                    f"t={self.end_t:.0f} s; look further ahead"
                )
            settle = 0.0 if out.burns[-1].kind == "transfer" else SETTLE_S
            depart = self.on_grid(arrive + max(goal.hold_s, settle))
            fresh = out.burns[begun:]
            for burn, following in zip(fresh, [*fresh[1:], None], strict=True):
                if burn.t > cursor:
                    craft = coast(self.gravity, craft[None], burn.t - cursor)[0]
                    cursor = burn.t
                craft = craft.copy()
                until = following.t if following is not None else arrive
                craft[3:] += self.delta_v(burn, craft, until, np.zeros(6), None)
            craft = coast(self.gravity, craft[None], depart - cursor)[0]
            cursor = depart
            out.arrive.append(arrive)
            out.depart.append(depart)
            out.hops.append(hops)
            out.options.append(options)
        return out

    def arrival(
        self, n: int, goal: Waypoint | Phase, craft: np.ndarray, cursor: float
    ) -> tuple[float, int, list[dict[str, Any]]]:
        """Return when goal ``n`` is reached, in how many hops, and what other times would cost.

        The fewest hops that keep the approach rules are taken, then the cheapest arrival.
        """
        if isinstance(goal, Phase):
            return self.on_grid(cursor + goal.revs * self.gravity.period(craft)), 1, []
        latest = self.latest(n, cursor)
        first = cursor + SHORTEST_S
        if goal.t is not None and goal.t < first:
            raise PlanError(
                f"goal {n + 1}: arrival at t={goal.t:.0f} s leaves under {SHORTEST_S:.0f} s "
                f"after departure at t={cursor:.0f} s"
            )
        if goal.t is None and latest <= first:
            raise PlanError(f"goal {n + 1}: no room is left to reach it; look further ahead")
        times = np.unique(
            [
                *(self.on_grid(t) for t in np.linspace(first, max(latest, first + 1), OPTIONS)),
                *([self.on_grid(goal.t)] if goal.t is not None else []),
            ]
        )
        best: tuple[tuple[bool, bool, int], float, int, list[dict[str, Any]]] | None = None
        for hops in (goal.hops,) if goal.hops is not None else HOPS:
            offered = self.offers(goal, craft, cursor, times, hops)
            usable = [
                o for o in offered if goal.t is None or abs(o["t"] - self.on_grid(goal.t)) < 1e-6
            ]
            if not usable:
                continue
            kept = max((o["kept"], o["clear"]) for o in usable)
            choice = [o for o in usable if (o["kept"], o["clear"]) == kept]
            cheapest = min(o["dv_mps"] for o in choice)
            enough = max(DEARER * cheapest, cheapest + SPARE_MPS)
            t = next(o["t"] for o in choice if o["dv_mps"] <= enough)
            rank = (kept[0], kept[1] and kept[0], -hops)
            if best is None or rank[:2] > best[0][:2]:
                best = (rank, t, hops, offered)
            if kept[0]:
                break
        if best is not None:
            return best[1], best[2], best[3]
        if goal.t is None:
            raise PlanError(f"goal {n + 1}: no arrival in the window reaches it")
        return self.on_grid(goal.t), goal.hops or 1, []

    def offers(
        self, goal: Waypoint, craft: np.ndarray, cursor: float, times: np.ndarray, hops: int
    ) -> list[dict[str, Any]]:
        """Return each arrival time that reaches ``goal`` in ``hops``: its Δv and its safety."""
        seconds = (times - cursor) / hops
        crafts = np.repeat(craft[None], len(times), axis=0)
        others = {k: np.repeat(self.craft(k, cursor)[None], len(times), 0) for k in self.start}
        cost = np.zeros(len(times))
        near = np.zeros(len(times))
        kept = np.ones(len(times), dtype=bool)
        clear = kept.copy()
        for offset in self.offsets(goal, craft, cursor, hops):
            ends = coast(self.gravity, others[goal.around], seconds)
            aims = np.stack([end[:3] + ric_basis(end[:3], end[3:]).T @ offset for end in ends])
            dv, near, _ = shoot(self.gravity, crafts, aims, seconds)
            cost += np.linalg.norm(dv, axis=1)
            crafts[:, 3:] += dv
            if self.rules is not None and self.rules.pairs:
                clear &= self.rules.clear(crafts, others)
                samples = max(2, math.ceil(float(seconds.max()) / SAMPLE_S))
                craft_path, other_paths = [crafts], {k: [v] for k, v in others.items()}
                for _ in range(samples):
                    craft_path.append(coast(self.gravity, craft_path[-1], seconds / samples))
                    for states in other_paths.values():
                        states.append(coast(self.gravity, states[-1], seconds / samples))
                kept &= self.rules.kept(
                    np.stack(craft_path), {k: np.stack(v) for k, v in other_paths.items()}
                )
            crafts = coast(self.gravity, crafts, seconds)
            others = {k: coast(self.gravity, v, seconds) for k, v in others.items()}
        stops = np.stack([self.place(goal, end)[1] for end in others[goal.around]]) - crafts[:, 3:]
        cost += np.linalg.norm(stops, axis=1)
        return [
            {"t": float(t), "dv_mps": float(c), "kept": bool(k), "clear": bool(d)}
            for t, c, k, d, miss in zip(times, cost, kept, clear, near, strict=True)
            if miss <= self.tolerance(goal) and c <= MAX_DV_MPS
        ]

    def offsets(
        self, goal: Waypoint, craft: np.ndarray, cursor: float, hops: int
    ) -> list[np.ndarray]:
        """Return the end of each hop in the target's RIC frame, along a line to the goal."""
        target = self.craft(goal.around, cursor)
        begun = ric_basis(target[:3], target[3:]) @ (craft[:3] - target[:3])
        wanted = np.asarray(goal.position_m, dtype=float)
        return [begun + (wanted - begun) * k / hops for k in range(1, hops + 1)]

    def latest(self, n: int, cursor: float) -> float:
        """Return the latest goal ``n`` may be reached, sharing the room with those after it."""
        end = self.end_t - 2.0 * SETTLE_S
        sharing, held = 1, self.route.goals[n].hold_s
        for goal in self.route.goals[n + 1 :]:
            t = getattr(goal, "t", None)
            sharing += 1
            if t is not None:
                end = t
                break
            held += goal.hold_s
        return cursor + (end - cursor - held) / sharing

    def half_transfer(self, goal: Altitude, craft: np.ndarray) -> float:
        if self.gravity.eccentricity(craft) > MOST_ECCENTRIC:
            raise PlanError(
                "a change of altitude starts from a near-circular orbit; this one's "
                f"eccentricity is {self.gravity.eccentricity(craft):.3f}"
            )
        axis = 0.5 * (float(np.linalg.norm(craft[:3])) + self.gravity.radius_m + goal.altitude_m)
        return math.pi * math.sqrt(axis**3 / self.gravity.mu)

    def node(self, craft: np.ndarray, cursor: float) -> float:
        """Return when the orbit next crosses the equator, now if it lies in it."""
        t, flown = path(self.gravity, craft[None], self.gravity.period(craft))
        z = flown[:, 0, 2]
        if float(np.abs(z).max()) < 1.0:
            return cursor
        k = int(np.flatnonzero(np.diff(np.sign(z)))[0])
        return self.on_grid(cursor + float(t[k] + (t[k + 1] - t[k]) * z[k] / (z[k] - z[k + 1])))

    @staticmethod
    def tolerance(goal: Waypoint | Phase) -> float:
        """Return how near a goal must be reached [m]."""
        if isinstance(goal, Phase):
            return max(1.0, 0.002 * abs(goal.in_track_m))
        if goal.tolerance_m is not None:
            return goal.tolerance_m
        return max(0.5, 0.002 * float(np.linalg.norm(goal.position_m)))

    # ---- the burns -------------------------------------------------------------------

    def delta_v(
        self,
        burn: _Burn,
        craft: np.ndarray,
        until: float | None,
        drift: np.ndarray,
        targets: Mapping[tuple[str, float], np.ndarray] | None,
    ) -> np.ndarray:
        """Return a burn's Δv from ``craft``; ``drift`` is what the light model misses by after it.

        ``targets`` holds other spacecraft's states where a copy has flown them.
        """
        goal = self.route.goals[burn.goal]
        mu = self.gravity.mu

        def target(name: str, t: float) -> np.ndarray:
            return targets[name, t] if targets is not None else self.craft(name, t)

        if burn.kind == "transfer":
            assert isinstance(goal, Waypoint | Phase) and until is not None
            there = target(goal.around, until)
            aim, _ = self.place(goal, there)
            if burn.offset is not None:
                aim = there[:3] + ric_basis(there[:3], there[3:]).T @ burn.offset
            dv, _, _ = shoot(
                self.gravity, craft[None], (aim - drift[:3])[None], np.array([until - burn.t])
            )
            return dv[0]
        if burn.kind == "stop":
            assert isinstance(goal, Waypoint | Phase)
            return self.place(goal, target(goal.around, burn.t))[1] - craft[3:]
        r, v = craft[:3], craft[3:]
        if burn.kind == "raise":
            assert isinstance(goal, Altitude) and until is not None
            wanted = self.gravity.radius_m + goal.altitude_m
            along = v / np.linalg.norm(v)
            r1 = float(np.linalg.norm(r))
            size = math.sqrt(mu * (2.0 / r1 - 2.0 / (r1 + wanted))) - float(np.linalg.norm(v))
            for _ in range(8):
                tried = np.stack([craft, craft])
                tried[:, 3:] += np.outer([size, size + 1e-2], along)
                ends = coast(self.gravity, tried, until - burn.t)[:, :3] + drift[:3]
                radii = np.linalg.norm(ends, axis=1)
                size += (wanted - radii[0]) * 1e-2 / (radii[1] - radii[0])
            return size * along
        if burn.kind == "circularise":
            level = v - r * float(r @ v) / float(r @ r)
            speed = math.sqrt(mu / float(np.linalg.norm(r)))
            return speed * level / np.linalg.norm(level) - v
        assert isinstance(goal, Inclination)
        turn = math.radians(goal.inclination_deg) - inclination(craft)
        axis = r / np.linalg.norm(r)

        def turned(angle: float) -> np.ndarray:
            return (
                v * math.cos(angle)
                + np.cross(axis, v) * math.sin(angle)
                + axis * float(axis @ v) * (1.0 - math.cos(angle))
            )

        wanted_rad = math.radians(goal.inclination_deg)
        ways = [turned(turn), turned(-turn)]
        best = min(ways, key=lambda w: abs(inclination(np.concatenate([r, w])) - wanted_rad))
        return best - v

    def solve(self, fly: Fly) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return the maneuvers and the route's record, corrected against ``fly``'s copies."""
        plan = self.schedule()
        burns = plan.burns
        if len(burns) > MAX_MANEUVERS:
            raise PlanError(
                f"the route takes {len(burns)} burns and a plan holds {MAX_MANEUVERS}; "
                "split it, or allow a waypoint fewer hops"
            )
        times = [b.t for b in burns]
        spans = [b - a for a, b in pairwise(times)]
        around = {g.around for g in self.route.goals if isinstance(g, Waypoint | Phase)}
        first = self.craft(self.route.spacecraft, times[0])
        before: list[np.ndarray] = [first]
        drift = [np.zeros(6) for _ in burns]
        targets: dict[tuple[str, float], np.ndarray] | None = None
        passes = 0
        while True:
            dvs, state = [], before[0]
            for j, burn in enumerate(burns):
                until = times[j + 1] if j + 1 < len(burns) else None
                dv = self.delta_v(burn, state, until, drift[j], targets)
                dvs.append(dv)
                if j < len(spans):
                    left = state.copy()
                    left[3:] += dv
                    state = coast(self.gravity, left[None], spans[j])[0] + drift[j]
                    if passes == 0:
                        before.append(state)
            maneuvers = self.maneuvers(burns, dvs, before)
            ends = [min(depart, self.end_t) for depart in plan.depart]
            t, rows = fly(maneuvers, max(times[-1], ends[-1]))
            passes += 1

            def at(name: str, when: float, t: np.ndarray = t, rows: Any = rows) -> np.ndarray:  # noqa: ANN401
                k = int(np.argmin(np.abs(t - when)))
                if abs(t[k] - when) > 1e-3:
                    raise PlanError(f"the copy kept no row at t={when:.3f} s")
                return rows[name][k]

            before = [at(self.route.spacecraft, when) for when in times]
            targets = {(name, when): at(name, when) for name in around for when in times}
            for j, span in enumerate(spans):
                left = before[j].copy()
                left[3:] += dvs[j]
                drift[j] = before[j + 1] - coast(self.gravity, left[None], span)[0]
            after = [at(self.route.spacecraft, self.on_grid(end)) for end in ends]
            reached = [
                self.reached(n, plan, before, after[n], targets) for n in range(len(plan.arrive))
            ]
            if all(g["met"] for g in reached) or passes >= MAX_PASSES:
                break
        stages = [
            sum(goal.gate for goal in self.route.goals[: burn.goal])
            for burn, dv in zip(burns, dvs, strict=True)
            if float(np.linalg.norm(dv)) >= SMALLEST_MPS
        ]
        record = {
            "spacecraft": self.route.spacecraft,
            "goals": reached,
            "stages": stages,
            "options": plan.options,
            "corrections": self.corrections(plan, dvs, at, targets),
            "passes": passes,
            "met": all(g["met"] for g in reached),
        }
        return maneuvers, record

    def corrections(
        self,
        plan: _Schedule,
        dvs: list[np.ndarray],
        at: Callable[[str, float], np.ndarray],
        targets: Mapping[tuple[str, float], np.ndarray],
    ) -> list[dict[str, Any]]:
        """Return when each correction is due and what it aims for, from the last copy flown.

        ``drift_m`` is how much further the copy's pair drifts apart by the arrival than the
        light model's, and ``clear`` whether the plan's vehicle stays clear if thrust stops
        there. A ``departure`` or ``stop`` stands for the maneuver it names.
        """
        out: list[dict[str, Any]] = []
        maneuver = 0
        craft = self.route.spacecraft
        for j, (burn, dv) in enumerate(zip(plan.burns, dvs, strict=True)):
            size = float(np.linalg.norm(dv))
            maneuver += size >= SMALLEST_MPS
            goal = self.route.goals[burn.goal]
            if not isinstance(goal, Waypoint | Phase) or not goal.corrections:
                continue
            until = burn.t if burn.kind == "stop" else plan.burns[j + 1].t
            there = targets[goal.around, until]
            aim = burn.offset
            if aim is None:
                aim = ric_basis(there[:3], there[3:]) @ (self.place(goal, there)[0] - there[:3])
            order = {
                "vehicle": craft,
                "around": goal.around,
                "goal": burn.goal + 1,
                "until": until,
                "aim_m": aim.tolist(),
                "limit_mps": max(CORRECTION_MPS, CORRECTION_SHARE * size),
                "stage": sum(g.gate for g in self.route.goals[: burn.goal]),
            }
            if burn.kind == "stop":
                if size >= SMALLEST_MPS:
                    out.append({**order, "t": until, "role": "stop", "maneuver": maneuver})
                continue

            ends = np.stack([at(craft, until), there])
            due = [(burn.t, {"role": "departure", "maneuver": maneuver}, dv)]
            if size < SMALLEST_MPS:
                due = []
            for k in range(1, goal.corrections + 1):
                t = self.on_grid(until - (until - burn.t) * 0.5**k)
                if t - burn.t >= SETTLE_S and until - t >= SETTLE_S:
                    due.append((t, {"role": "correction"}, np.zeros(3)))
            for t, what, push in due:
                drift = self.drift(at, goal.around, t, push, until, ends)
                clear = self.clear(at, t, push)
                out.append({**order, **what, "t": t, "drift_m": drift, "clear": clear})
        return out

    def clear(self, at: Callable[[str, float], np.ndarray], t: float, push: np.ndarray) -> bool:
        """Whether a drift from the copy's state at ``t``, after ``push``, stays clear."""
        if self.rules is None or not self.rules.pairs:
            return True
        craft = at(self.route.spacecraft, t) + np.concatenate([np.zeros(3), push])
        return bool(self.rules.clear(craft[None], {k: at(k, t)[None] for k in self.start})[0])

    def drift(
        self,
        at: Callable[[str, float], np.ndarray],
        around: str,
        t: float,
        push: np.ndarray,
        until: float,
        ends: np.ndarray,
    ) -> list[float]:
        """Return how the pair at ``ends`` is apart, less where the light model has it from ``t``.

        ``push`` is the Δv the vehicle gets at ``t``.
        """
        now = np.stack([at(self.route.spacecraft, t), at(around, t)])
        now[0, 3:] += push
        off = ends - coast(self.gravity, now, until - t)
        return (off[0] - off[1])[:3].tolist()

    def maneuvers(
        self, burns: list[_Burn], dvs: list[np.ndarray], before: list[np.ndarray]
    ) -> list[dict[str, Any]]:
        """Return the burns worth flying as a plan's maneuvers, in the vehicle's RIC frame."""
        out = []
        for burn, dv, state in zip(burns, dvs, before, strict=True):
            if float(np.linalg.norm(dv)) < SMALLEST_MPS:
                continue
            out.append(
                {
                    "spacecraft": self.route.spacecraft,
                    "t": burn.t,
                    "dv_mps": (ric_basis(state[:3], state[3:]) @ dv).tolist(),
                    "frame": "ric",
                    "method": self.route.method,
                }
            )
        if not out:
            raise PlanError("the spacecraft is already there; no burn is needed")
        return out

    def reached(
        self,
        n: int,
        plan: _Schedule,
        before: list[np.ndarray],
        after: np.ndarray,
        targets: Mapping[tuple[str, float], np.ndarray],
    ) -> dict[str, Any]:
        """Return goal ``n`` as the last copy flew it, and whether that meets it.

        A place is judged on arrival, an orbit once its burns are flown (``after``).
        """
        goal = self.route.goals[n]
        entry: dict[str, Any] = {
            **goal.model_dump(exclude={"t", "tolerance_m", "hops"}),
            "arrive_t": plan.arrive[n],
            "depart_t": plan.depart[n],
            "hops": plan.hops[n],
        }
        times = [b.t for b in plan.burns]
        if isinstance(goal, Waypoint | Phase):
            k = times.index(plan.arrive[n])
            wanted, _ = self.place(goal, targets[goal.around, times[k]])
            miss, allowed, unit = (
                float(np.linalg.norm(before[k][:3] - wanted)),
                self.tolerance(goal),
                "m",
            )
        elif isinstance(goal, Altitude):
            height = self.gravity.axis(after) - self.gravity.radius_m
            miss, allowed, unit = abs(height - goal.altitude_m), 500.0, "m"
            entry["eccentricity"] = self.gravity.eccentricity(after)
        else:
            tilt = math.degrees(inclination(after))
            miss, allowed, unit = abs(tilt - goal.inclination_deg), 0.05, "deg"
        return {**entry, "miss": miss, "tolerance": allowed, "unit": unit, "met": miss <= allowed}


def solve(
    route: Route,
    gravity: Gravity,
    states: Mapping[str, np.ndarray],
    start_t: float,
    horizon_s: float,
    grid_s: float,
    fly: Fly,
    rules: Rules | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return the maneuvers that fly ``route``, and what each goal comes to.

    ``states`` are the spacecraft at the snapshot, and ``grid_s`` the spacing of the rows
    ``fly`` returns; ``rules`` are the approach rules the way should keep. The record's
    ``stages`` counts, per maneuver, the gates before it.
    """
    try:
        return _Solver(route, gravity, states, start_t, horizon_s, grid_s, rules).solve(fly)
    except OrbitError as exc:
        raise PlanError(str(exc)) from exc
