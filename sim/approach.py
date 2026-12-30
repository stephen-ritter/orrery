"""Approach rules: the ``[[approach]]`` scenario section, and whether a path keeps them.

An approach is one spacecraft closing on another. Inside ``length_m`` it stays in a corridor,
a cone about ``axis`` from the target, and closes no faster than its speed limits. The
corridor is also the way through a ``[[keep_out]]`` zone (``sim/keep_out.py``).

    [[approach]]
    spacecraft = "chaser"
    around = "station"
    axis = [0.0, -1.0, 0.0]
    half_angle_deg = 10.0
    length_m = 300.0
    contact_m = 5.0

    [[approach.speed_limit]]
    within_m = 300.0
    closing_mps = 0.5

``assess`` checks a predicted track and ``now`` the live one's newest row. Both also ask what
happens if thrust stops: the pair coasts on for ``drift_s`` and must stay clear, out of the
zone when it is outside, or beyond ``contact_m`` when it is already in. ``retreat`` finds the
smallest burn that keeps a pair clear and takes it out of the zone.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from sim.keep_out import KeepOut
from sim.keep_out import section as keep_out_section
from sim.maneuvers import MAX_OFF_AXIS_RAD, ric_basis
from sim.orbits import Gravity, path
from sim.track import HEADER_FILE, LEADING, PER_SPACECRAFT, ROWS_FILE

#: The scenario section this module owns.
SECTION = "approach"
#: Points of a prediction a drift is flown from.
DRIFTS = 121
#: The most track rows the rules are checked at.
MAX_ROWS = 50_000
#: Sizes a retreat burn is tried at [m/s].
RETREAT_MPS = (0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0)
#: How much nearer than it is now a retreat inside the zone may drift.
RETREAT_NEARER = 0.8


class ApproachError(ValueError):
    """An ``[[approach]]`` section that cannot be used; the message says why."""


class SpeedLimit(BaseModel):
    """Within ``within_m`` of the target the range closes at most at ``closing_mps``."""

    model_config = ConfigDict(extra="forbid")

    within_m: float = Field(gt=0, allow_inf_nan=False)
    closing_mps: float = Field(gt=0, allow_inf_nan=False)


class Approach(BaseModel):
    """One spacecraft's rules for closing on another.

    ``axis`` points from the target up the corridor, in the target's RIC or body frame. The
    corridor is ``radius_m`` wide at the target and opens by ``half_angle_deg``.
    """

    model_config = ConfigDict(extra="forbid")

    spacecraft: str
    around: str
    axis: list[float] = Field(min_length=3, max_length=3)
    frame: Literal["ric", "body"] = "ric"
    half_angle_deg: float = Field(gt=0, lt=90)
    radius_m: float = Field(1.0, ge=0, allow_inf_nan=False)
    length_m: float = Field(gt=0, allow_inf_nan=False)
    contact_m: float = Field(gt=0, allow_inf_nan=False)
    drift_s: float = Field(5400.0, gt=0, le=86400)
    speed_limit: list[SpeedLimit] = Field(default_factory=list)


APPROACHES = TypeAdapter(list[Approach])


def section(doc: Mapping[str, Any]) -> list[Approach]:
    """Return the document's approaches, none when it has no section."""
    try:
        found = APPROACHES.validate_python(doc.get(SECTION, []))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise ApproachError(f"[[{SECTION}]] {where}: {first['msg']}") from None
    names = [str(craft.get("name")) for craft in doc.get("spacecraft", [])]
    seen: set[tuple[str, str]] = set()
    for item in found:
        for name in (item.spacecraft, item.around):
            if name not in names:
                raise ApproachError(
                    f"[[{SECTION}]] {name!r} names no spacecraft; this scenario has "
                    f"{', '.join(names)}"
                )
        if item.spacecraft == item.around:
            raise ApproachError(f"[[{SECTION}]] {item.around} cannot approach itself")
        if not math.isfinite(sum(item.axis)) or not any(item.axis):
            raise ApproachError(f"[[{SECTION}]] axis is a direction, not zero")
        if (item.spacecraft, item.around) in seen:
            raise ApproachError(
                f"[[{SECTION}]] states two approaches of {item.spacecraft} to {item.around}"
            )
        seen.add((item.spacecraft, item.around))
    return found


@dataclass(frozen=True)
class Pair:
    """One spacecraft near another, with the rules that hold between them."""

    spacecraft: str
    around: str
    zone_m: float | None
    approach: Approach | None

    def describe(self) -> dict[str, Any]:
        """Return the pair and its rules as JSON-ready data."""
        return {
            "spacecraft": self.spacecraft,
            "around": self.around,
            "zone_m": self.zone_m,
            "approach": self.approach.model_dump() if self.approach else None,
        }

    @property
    def drift_s(self) -> float:
        """How long a drift must stay clear [s]."""
        return self.approach.drift_s if self.approach else 5400.0

    def keep_clear_m(self, range_m: np.ndarray) -> np.ndarray:
        """The range a drift from ``range_m`` must stay beyond."""
        contact = self.approach.contact_m if self.approach else 0.0
        if self.zone_m is None:
            return np.full_like(range_m, contact)
        inside = contact if self.approach else self.zone_m
        return np.where(range_m >= self.zone_m, self.zone_m, inside)


def pairs(doc: Mapping[str, Any]) -> list[Pair]:
    """Return every pair of the scenario's spacecraft that a rule covers."""
    zones: dict[str, KeepOut] = {z.around: z for z in keep_out_section(doc)}
    approaches = {(a.spacecraft, a.around): a for a in section(doc)}
    names = [str(craft.get("name")) for craft in doc.get("spacecraft", [])]
    covered = [(n, z) for z in zones for n in names if n != z]
    covered += [key for key in approaches if key not in covered]
    return [
        Pair(name, around, zones[around].radius_m if around in zones else None, approaches.get(key))
        for key in covered
        for name, around in [key]
    ]


def _dcm(sigma: np.ndarray) -> np.ndarray:
    """Return [BN] per row of MRPs."""
    s2 = np.einsum("ij,ij->i", sigma, sigma)
    skew = np.zeros((len(sigma), 3, 3))
    skew[:, 0, 1], skew[:, 0, 2], skew[:, 1, 2] = -sigma[:, 2], sigma[:, 1], -sigma[:, 0]
    skew[:, 1, 0], skew[:, 2, 0], skew[:, 2, 1] = sigma[:, 2], -sigma[:, 1], sigma[:, 0]
    a = (8.0 / (1.0 + s2) ** 2)[:, None, None]
    b = (4.0 * (1.0 - s2) / (1.0 + s2) ** 2)[:, None, None]
    return np.eye(3) + a * (skew @ skew) - b * skew


def _ric(states: np.ndarray) -> np.ndarray:
    """Return the rows R, I, C of each state's RIC frame."""
    r, v = states[:, :3], states[:, 3:6]
    radial = r / np.linalg.norm(r, axis=1, keepdims=True)
    h = np.cross(r, v)
    cross = h / np.linalg.norm(h, axis=1, keepdims=True)
    return np.stack([radial, np.cross(cross, radial), cross], axis=1)


@dataclass(frozen=True)
class Relative:
    """A pair's geometry per row: range, closing speed and whether it is in the corridor."""

    range_m: np.ndarray
    closing_mps: np.ndarray
    off_axis_m: np.ndarray
    allowed_m: np.ndarray

    @property
    def in_corridor(self) -> np.ndarray:
        """Whether each row lies in the corridor's cone, however far out."""
        return self.off_axis_m <= self.allowed_m


def relative(pair: Pair, craft: np.ndarray, target: np.ndarray) -> Relative:
    """Return the pair's geometry; both arrays are rows of ``r, v, sigma``."""
    rho = craft[:, :3] - target[:, :3]
    range_m = np.linalg.norm(rho, axis=1)
    closing = -np.einsum("ij,ij->i", rho, craft[:, 3:6] - target[:, 3:6]) / np.maximum(
        range_m, 1e-9
    )
    if pair.approach is None:
        never = np.full(len(rho), -1.0)
        return Relative(range_m, closing, range_m, never)
    frames = _ric(target) if pair.approach.frame == "ric" else _dcm(target[:, 6:9])
    axis = np.asarray(pair.approach.axis, dtype=float)
    local = np.einsum("nij,nj->ni", frames, rho)
    along = local @ (axis / np.linalg.norm(axis))
    off = np.sqrt(np.maximum(range_m**2 - along**2, 0.0))
    opening = math.tan(math.radians(pair.approach.half_angle_deg))
    allowed = np.where(along >= 0.0, pair.approach.radius_m + along * opening, -1.0)
    return Relative(range_m, closing, off, allowed)


def _broken(pair: Pair, geometry: Relative) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Return each rule's broken rows, the value measured and the limit it is held to."""
    out = {}
    if pair.zone_m is not None:
        inside = (geometry.range_m < pair.zone_m) & ~geometry.in_corridor
        out["keep_out"] = (inside, geometry.range_m, np.full_like(geometry.range_m, pair.zone_m))
    if pair.approach is not None:
        near = geometry.range_m <= pair.approach.length_m
        out["corridor"] = (
            near & ~geometry.in_corridor,
            geometry.off_axis_m,
            np.maximum(geometry.allowed_m, 0.0),
        )
        limit = np.full_like(geometry.range_m, np.inf)
        for rule in pair.approach.speed_limit:
            limit = np.where(
                geometry.range_m <= rule.within_m, np.minimum(limit, rule.closing_mps), limit
            )
        out["speed"] = (geometry.closing_mps > limit, geometry.closing_mps, limit)
    return out


def violations(pair: Pair, t: np.ndarray, geometry: Relative) -> list[dict[str, Any]]:
    """Return each stretch in which a rule is broken, at the row it is broken worst."""
    out = []
    for rule, (broken, value, limit) in _broken(pair, geometry).items():
        edges = np.flatnonzero(np.diff(np.concatenate([[0], broken.astype(int), [0]])))
        for first, end in zip(edges[::2], edges[1::2], strict=True):
            span = slice(int(first), int(end))
            over = value[span] - limit[span]
            worst = int(first) + int(np.argmin(over) if rule == "keep_out" else np.argmax(over))
            out.append(
                {
                    "rule": rule,
                    "spacecraft": pair.spacecraft,
                    "around": pair.around,
                    "from": float(t[first]),
                    "until": float(t[end - 1]),
                    "at": float(t[worst]),
                    "value": float(value[worst]),
                    "limit": float(limit[worst]),
                    "range_m": float(geometry.range_m[worst]),
                }
            )
    return sorted(out, key=lambda v: v["from"])


def _nearest(offsets: np.ndarray) -> np.ndarray:
    """Return the nearest approach to the origin over each sampled segment (time, n, 3)."""
    a, b = offsets[:-1], offsets[1:]
    step = b - a
    along = -np.einsum("tni,tni->tn", a, step) / np.maximum(
        np.einsum("tni,tni->tn", step, step), 1e-12
    )
    at = a + np.clip(along, 0.0, 1.0)[..., None] * step
    return np.linalg.norm(at, axis=2)


def drifts(
    gravity: Gravity, pair: Pair, craft: np.ndarray, target: np.ndarray
) -> list[dict[str, Any]]:
    """Return what each row's pair does if thrust stops there: nearest range, and when."""
    times, flown = path(gravity, np.stack([craft[:, :6], target[:, :6]]), pair.drift_s)
    offsets = flown[:, 0, :, :3] - flown[:, 1, :, :3]
    nearest = _nearest(offsets)
    start = np.linalg.norm(offsets[0], axis=1)
    limit = pair.keep_clear_m(start)
    out = []
    for n in range(len(start)):
        under = np.flatnonzero(nearest[:, n] < limit[n])
        out.append(
            {
                "clear": not len(under),
                "nearest_m": float(nearest[:, n].min()),
                "limit_m": float(limit[n]),
                "enters_s": float(times[under[0]]) if len(under) else None,
                "leaves": bool(pair.zone_m is None or np.linalg.norm(offsets[-1, n]) > pair.zone_m),
            }
        )
    return out


def _track(directory: Path) -> tuple[list[str], np.ndarray]:
    head = json.loads((directory / HEADER_FILE).read_text(encoding="utf-8"))
    rows = np.fromfile(directory / ROWS_FILE, dtype="<f8")
    width = int(head["row"]["width"])
    return list(head["spacecraft"]), rows[: len(rows) - len(rows) % width].reshape(-1, width)


def _craft(rows: np.ndarray, n: int) -> np.ndarray:
    first = LEADING + PER_SPACECRAFT * n
    return rows[:, first : first + PER_SPACECRAFT]


def assess(doc: Mapping[str, Any], directory: Path) -> dict[str, Any] | None:
    """Return where a predicted track breaks a rule and where a drift from it is not clear.

    None for a scenario without rules. ``drift`` splits the window into stretches by whether
    a drift from them stays clear.
    """
    covered = pairs(doc)
    if not covered:
        return None
    gravity = Gravity.of(doc)
    names, rows = _track(directory)
    rows = rows[:: max(1, math.ceil(len(rows) / MAX_ROWS))]
    kept = np.unique(np.linspace(0, len(rows) - 1, min(len(rows), DRIFTS)).round().astype(int))
    broken: list[dict[str, Any]] = []
    stretches: list[dict[str, Any]] = []
    for pair in covered:
        craft = _craft(rows, names.index(pair.spacecraft))
        target = _craft(rows, names.index(pair.around))
        broken += violations(pair, rows[:, 0], relative(pair, craft, target))
        found = drifts(gravity, pair, craft[kept], target[kept])
        for t, drift in zip(rows[kept, 0], found, strict=True):
            last = stretches[-1] if stretches else None
            if (
                last is None
                or last["spacecraft"] != pair.spacecraft
                or last["around"] != pair.around
                or last["clear"] != drift["clear"]
            ):
                stretches.append(
                    {
                        "spacecraft": pair.spacecraft,
                        "around": pair.around,
                        "from": float(t),
                        "until": float(t),
                        "clear": drift["clear"],
                        "nearest_m": drift["nearest_m"],
                    }
                )
            else:
                last["until"] = float(t)
                last["nearest_m"] = min(last["nearest_m"], drift["nearest_m"])
    rules = [pair.describe() for pair in covered]
    return {"rules": rules, "violations": broken, "drift": stretches}


def broken(doc: Mapping[str, Any], directory: Path) -> list[dict[str, Any]]:
    """Return every stretch in which a track breaks a rule, as :func:`violations` gives them."""
    names, rows = _track(directory)
    rows = rows[:: max(1, math.ceil(len(rows) / MAX_ROWS))]
    out: list[dict[str, Any]] = []
    for pair in pairs(doc):
        craft = _craft(rows, names.index(pair.spacecraft))
        target = _craft(rows, names.index(pair.around))
        out += violations(pair, rows[:, 0], relative(pair, craft, target))
    return out


def newest(directory: Path) -> tuple[list[str], np.ndarray] | None:
    """Return a track's spacecraft and its newest row, or None before the first."""
    if not (directory / HEADER_FILE).is_file() or not (directory / ROWS_FILE).is_file():
        return None
    head = json.loads((directory / HEADER_FILE).read_text(encoding="utf-8"))
    width = 8 * int(head["row"]["width"])
    with (directory / ROWS_FILE).open("rb") as handle:
        count = handle.seek(0, 2) // width
        if not count:
            return None
        handle.seek((count - 1) * width)
        return list(head["spacecraft"]), np.frombuffer(handle.read(width), dtype="<f8")


def now(doc: Mapping[str, Any], directory: Path) -> dict[str, Any] | None:
    """Return how each covered pair of a live track stands at its newest row.

    ``abort`` is the retreat an abort would fly from there, or why there is none.
    """
    covered = pairs(doc)
    found = newest(directory) if covered else None
    if found is None:
        return None
    names, row = found
    gravity = Gravity.of(doc)
    states = {name: _craft(row[None], n)[0] for n, name in enumerate(names)}
    aborts: dict[str, dict[str, Any]] = {}
    for name in dict.fromkeys(p.spacecraft for p in covered):
        try:
            aborts[name] = retreat(doc, states, name)
        except ApproachError as exc:
            aborts[name] = {"spacecraft": name, "error": str(exc)}
    out = []
    for pair in covered:
        craft = _craft(row[None], names.index(pair.spacecraft))
        target = _craft(row[None], names.index(pair.around))
        geometry = relative(pair, craft, target)
        rules = _broken(pair, geometry)
        limit = float(rules["speed"][2][0]) if "speed" in rules else math.inf
        out.append(
            {
                **pair.describe(),
                "ric_m": (_ric(target)[0] @ (craft[0, :3] - target[0, :3])).tolist(),
                "range_m": float(geometry.range_m[0]),
                "closing_mps": float(geometry.closing_mps[0]),
                "limit_mps": limit if math.isfinite(limit) else None,
                "in_corridor": bool(geometry.in_corridor[0]) if pair.approach else None,
                "broken": [rule for rule, (hit, _, _) in rules.items() if hit[0]],
                "drift": drifts(gravity, pair, craft, target)[0],
                "abort": aborts[pair.spacecraft],
            }
        )
    return {"t": float(row[0]), "pairs": out}


def thrusters(doc: Mapping[str, Any], name: str) -> np.ndarray:
    """Return the body directions ``name``'s fixed thrusters push along, none without any."""
    craft = next(c for c in doc.get("spacecraft", []) if c.get("name") == name)
    found = [
        thruster["direction_B"]
        for effector in craft.get("effectors") or []
        if effector.get("type") == "thrusters"
        for thruster in effector.get("thrusters") or []
    ]
    return np.asarray(found, dtype=float).reshape(-1, 3)


def _reachable(directions_B: np.ndarray, C_BN: np.ndarray, wanted_N: np.ndarray) -> bool:
    from scipy.optimize import nnls

    wanted_B = C_BN @ wanted_N
    weights, _ = nnls(directions_B.T, wanted_B)
    return float(np.linalg.norm(directions_B.T @ weights - wanted_B)) <= math.sin(MAX_OFF_AXIS_RAD)


def retreat(doc: Mapping[str, Any], states: Mapping[str, np.ndarray], name: str) -> dict[str, Any]:
    """Return the smallest burn that keeps ``name`` clear of what it approaches.

    ``states`` holds each spacecraft's ``r, v, sigma``. From outside a zone the drift after the
    burn stays outside; from inside it ends outside and comes no nearer than ``RETREAT_NEARER``
    of the range now. ``dv_N`` is None when a drift does that by itself, so stopping is enough.
    ApproachError when no burn does it.
    """
    covered = [p for p in pairs(doc) if p.spacecraft == name]
    if not covered:
        raise ApproachError(f"no rule covers {name}, so there is nothing to keep clear of")
    gravity = Gravity.of(doc)
    here = np.asarray(states[name], dtype=float)
    ranges = {p.around: float(np.linalg.norm(here[:3] - states[p.around][:3])) for p in covered}
    pair = min(covered, key=lambda p: ranges[p.around])
    target = np.asarray(states[pair.around], dtype=float)
    frame = ric_basis(target[:3], target[3:6])
    away = frame @ (here[:3] - target[:3])
    directions = thrusters(doc, name)
    C_BN = _dcm(here[None, 6:9])[0]
    ways = [np.array(w, dtype=float) - 1.0 for w in np.ndindex(3, 3, 3) if w != (1, 1, 1)]
    units = [w / np.linalg.norm(w) for w in [away, *ways]]
    units = [u for u in units if len(directions) and _reachable(directions, C_BN, frame.T @ u)]
    burns = [np.zeros(3), *(size * u for size in RETREAT_MPS for u in units)]
    tried = np.repeat(here[None], len(burns), axis=0)
    tried[:, 3:6] += np.stack(burns) @ frame
    good = np.ones(len(burns), dtype=bool)
    nearest = np.zeros(len(burns))
    for p in covered:
        held = np.repeat(np.asarray(states[p.around], dtype=float)[None], len(burns), axis=0)
        outside = p.zone_m is None or ranges[p.around] >= p.zone_m
        found = drifts(gravity, p, tried, held)
        near = np.array([d["nearest_m"] for d in found])
        good &= np.array([d["clear"] and d["leaves"] for d in found])
        if not outside:
            good &= near >= RETREAT_NEARER * ranges[p.around]
        if p is pair:
            nearest = near
    base = {"spacecraft": name, "around": pair.around, "range_m": ranges[pair.around]}
    if good[0]:
        return {**base, "dv_N": None, "size_mps": 0.0, "nearest_m": float(nearest[0])}
    if not len(directions):
        raise ApproachError(f"{name} has no thrusters to retreat with")
    if not units:
        raise ApproachError(f"{name}'s thrusters cannot push it away at its attitude now")
    if not good.any():
        raise ApproachError(f"no burn up to {RETREAT_MPS[-1]:g} m/s keeps {name} clear")
    sizes = np.linalg.norm(np.stack(burns), axis=1)
    smallest = np.flatnonzero(good & np.isclose(sizes, sizes[good].min()))
    best = int(smallest[np.argmax(nearest[smallest])])
    return {
        **base,
        "dv_N": (burns[best] @ frame).tolist(),
        "dv_ric_mps": burns[best].tolist(),
        "size_mps": float(sizes[best]),
        "nearest_m": float(nearest[best]),
    }


class Rules:
    """The approach rules of one spacecraft, asked of many candidate paths at once.

    ``attitudes`` are the spacecraft's MRPs, taken as held, for a corridor in a body frame.
    """

    def __init__(
        self, doc: Mapping[str, Any], name: str, attitudes: Mapping[str, np.ndarray]
    ) -> None:
        """Take the rules that cover ``name``."""
        self.pairs = [p for p in pairs(doc) if p.spacecraft == name]
        self.gravity = Gravity.of(doc)
        self.attitudes = attitudes

    def kept(self, craft: np.ndarray, targets: Mapping[str, np.ndarray]) -> np.ndarray:
        """Whether each path keeps every rule; paths are (time, path, state)."""
        good = np.ones(craft.shape[1], dtype=bool)
        for pair in self.pairs:
            target = targets[pair.around]
            sigma = np.broadcast_to(self.attitudes[pair.around], (*target.shape[:2], 3))
            around = np.concatenate([target, sigma], axis=2).reshape(-1, 9)
            geometry = relative(pair, craft.reshape(-1, 6), around)
            for broken, _, _ in _broken(pair, geometry).values():
                good &= ~broken.reshape(craft.shape[:2]).any(axis=0)
        return good

    def clear(self, craft: np.ndarray, targets: Mapping[str, np.ndarray]) -> np.ndarray:
        """Whether a drift from each state stays clear of everything approached."""
        good = np.ones(len(craft), dtype=bool)
        for pair in self.pairs:
            found = drifts(self.gravity, pair, craft, targets[pair.around])
            good &= np.array([d["clear"] for d in found])
        return good
