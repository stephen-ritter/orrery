"""The spread of a prediction: many copies, each flown as the truth might be.

The ground knows each vehicle's state, mass and thrust to within some error: the
``[ground_model]`` sigmas and the sensors' own. Each copy draws those errors about what the
ground knows, never about the simulation's truth, and flies the prediction's burns as the
ground would order them. How far the copies scatter is how far the live run may miss.

Copy ``k``'s draws depend on the seed, ``k`` and the spacecraft alone, so a spread repeats
whatever the number of workers. Everything is written under the prediction's ``spread/``:
``progress.json`` while it runs and ``spread.json`` once done.

    uv run python -m sim.spread --scenario S.toml --dir PREDICTION --copies 100 [--seed 0]
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import os
import shutil
import sys
import tempfile
import time
import zlib
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from sim.approach import Pair, relative
from sim.approach import pairs as ruled_pairs
from sim.corrections import CorrectionError, Corrector
from sim.ground_model import MAX_SIGMAS, Belief, GroundModel, Sensing, belief, sensing
from sim.ground_model import section as ground_section
from sim.keep_out import KeepOut
from sim.keep_out import section as keep_out_section
from sim.maneuvers import PlanError, ric_basis
from sim.predict import (
    STATE_FILE,
    SUMMARY_FILE,
    TRACK_DIR,
    PredictError,
    Snapshot,
    fly_copy,
)
from sim.track import HEADER_FILE, LEADING, PER_SPACECRAFT, ROWS_FILE

SPREAD_DIR = "spread"
SPREAD_FILE = "spread.json"
PROGRESS_FILE = "progress.json"
MIN_COPIES = 10
MAX_COPIES = 500
#: Times across the window the scatter is kept at.
EPOCHS = 121
#: The most track rows one copy keeps.
MAX_ROWS = 20_000
#: Steps that bring the GNSS receiver's error walk to its steady distribution.
WALK_STEPS = 64
#: A three-axis offset within this many sigmas holds 99% of the copies.
INSIDE_SIGMAS = 3.368
#: Offset [m] below which a difference between tracks is numerical.
FLOOR_M = 0.1
#: Sets these draws apart from the ones ``sim/ground_model.py`` makes with the same seed.
_KEY = zlib.crc32(b"orrery.spread")


@dataclass(frozen=True)
class Possible:
    """One way things may truly be, given what the ground knows."""

    snapshot: Snapshot
    beliefs: dict[str, Belief]
    #: Per spacecraft, the inertial rotation from the attitude the ground knows to this one.
    turns: dict[str, np.ndarray]


def _walk(steps: np.ndarray) -> np.ndarray:
    """The receiver's error in sigmas: a random walk of unit steps held within 3 sigma."""
    error = np.zeros(steps.shape[1:])
    for step in steps:
        error = np.clip(error + step, -MAX_SIGMAS, MAX_SIGMAS)
    return error


def _draw(seed: int, k: int, name: str, *when: int) -> tuple[np.ndarray, np.ndarray]:
    """Return copy ``k``'s 12 draws for ``name`` and its receiver's error, in sigmas."""
    rng = np.random.default_rng((_KEY, seed, k, zlib.crc32(name.encode()), *when))
    normal = np.clip(rng.standard_normal(12), -MAX_SIGMAS, MAX_SIGMAS)
    return normal, _walk(rng.standard_normal((WALK_STEPS, 6)))


def _state_errors(
    draws: Mapping[str, tuple[np.ndarray, np.ndarray]],
    sources: Mapping[str, Mapping[str, str]],
    model: GroundModel,
    sensors: Mapping[str, Sensing],
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Return each spacecraft's position and velocity error, from its draws."""
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for name in sorted(
        draws,
        key=lambda n: (
            (model.state[n].relative_to if n in model.state else sensors[n].relative_to) is not None
        ),
    ):
        normal, walk = draws[name]
        dr, dv = np.zeros(3), np.zeros(3)
        if name in model.state:
            stated = model.state[name]
            dr, dv = stated.position_m * normal[3:6], stated.velocity_mps * normal[6:9]
            if stated.relative_to is not None:
                dr, dv = dr + out[stated.relative_to][0], dv + out[stated.relative_to][1]
        elif sensors[name].relative_to is not None:
            origin = out[str(sensors[name].relative_to)]
            dr = origin[0] + sensors[name].position_m * normal[3:6]
            dv = origin[1] + sensors[name].velocity_mps * normal[6:9]
        elif sources[name]["orbit"] == "gnss":
            dr = sensors[name].position_m * walk[:3]
            dv = sensors[name].velocity_mps * walk[3:]
        out[name] = dr, dv
    return out


def possible(
    known: Snapshot,
    sources: Mapping[str, Mapping[str, str]],
    model: GroundModel,
    sensors: Mapping[str, Sensing],
    seed: int,
    k: int,
) -> Possible:
    """Draw copy ``k``: the state and numbers the truth may have, given the estimate ``known``."""
    from Basilisk.utilities import RigidBodyKinematics as rbk

    crafts = {v.name: v for v in known.vehicles}
    beliefs, turns, moved = {}, {}, {}
    draws = {name: _draw(seed, k, name) for name in crafts}
    offsets = _state_errors(draws, sources, model, sensors)
    for name, (normal, _) in draws.items():
        ground = belief(model, name)
        beliefs[name] = Belief(
            mass=ground.mass / (1.0 + model.mass * normal[0]),
            thrust=ground.thrust / (1.0 + model.thrust * normal[1]),
            isp=ground.isp / (1.0 + model.isp * normal[2]),
        )
        dr, dv = offsets[name]
        tilt = np.zeros(3)
        if sources[name]["attitude"] == "star tracker":
            tilt = sensors[name].attitude_rad * normal[9:]
        turns[name] = np.asarray(rbk.PRV2C(tilt)) if np.any(tilt) else np.eye(3)
        craft = crafts[name]
        C_BN = np.asarray(rbk.MRP2C(np.asarray(craft.sigma_BN, dtype=float)))
        moved[name] = replace(
            craft,
            r_N=(np.asarray(craft.r_N) + dr).tolist(),
            v_N=(np.asarray(craft.v_N) + dv).tolist(),
            sigma_BN=np.asarray(rbk.C2MRP(C_BN @ turns[name].T)).reshape(3).tolist(),
        )
    return Possible(
        snapshot=replace(known, vehicles=[moved[v.name] for v in known.vehicles]),
        beliefs=beliefs,
        turns=turns,
    )


def varies(
    model: GroundModel,
    sources: Mapping[str, Mapping[str, str]],
    sensors: Mapping[str, Sensing],
) -> bool:
    """Whether the ground's knowledge has any error to draw."""
    stated = [e for s in model.state.values() for e in (s.position_m, s.velocity_mps)]
    read = [
        e
        for name, s in sensors.items()
        if sources[name]["orbit"] == "gnss" or s.relative_to is not None
        for e in (s.position_m, s.velocity_mps)
    ]
    return any((model.mass, model.thrust, *stated, *read))


def closest(
    a: np.ndarray, b: np.ndarray, t: np.ndarray, half_step_s: float
) -> tuple[float, float, int]:
    """Return the run time and range of the closest approach of two states, and its row.

    ``a`` and ``b`` are rows of position and velocity; between rows the motion is straight.
    """
    r, v = b[:, :3] - a[:, :3], b[:, 3:6] - a[:, 3:6]
    k = int(np.argmin(np.einsum("ij,ij->i", r, r)))
    speed2 = float(v[k] @ v[k])
    ahead = -float(r[k] @ v[k]) / speed2 if speed2 > 0.0 else 0.0
    ahead = float(np.clip(ahead, max(-half_step_s, t[0] - t[k]), min(half_step_s, t[-1] - t[k])))
    return float(t[k]) + ahead, float(np.linalg.norm(r[k] + v[k] * ahead)), k


@dataclass(frozen=True)
class Reference:
    """The prediction the copies scatter about, and what each copy needs to fly."""

    scenario: Path
    rest: dict[str, Any]
    known: Snapshot
    sources: dict[str, dict[str, str]]
    model: GroundModel
    sensors: dict[str, Sensing]
    zones: list[KeepOut]
    #: The approaches through a zone's corridor, by spacecraft and target.
    ways_in: dict[tuple[str, str], Pair]
    horizon_s: float
    maneuvers: list[dict[str, Any]]
    #: The scenario with orrery's sections, and the route's corrections and goals.
    document: dict[str, Any]
    corrections: list[dict[str, Any]]
    goals: list[dict[str, Any]]
    #: The spacecraft that flies the route, if the prediction has one.
    flies: str
    track: Path
    names: list[str]
    #: Rows of the prediction's track per row of a copy's.
    stride: int
    step_s: float
    seed: int
    work: Path

    def pairs(self) -> list[tuple[int, int]]:
        """Every pair of spacecraft, by index."""
        n = len(self.names)
        return [(i, j) for i in range(n) for j in range(i + 1, n)]

    def states(self, directory: Path, stride: int = 1) -> tuple[np.ndarray, np.ndarray]:
        """Return a track's times and its (row, spacecraft, position and velocity) states."""
        head = json.loads((directory / HEADER_FILE).read_text(encoding="utf-8"))
        rows = np.fromfile(directory / ROWS_FILE, dtype="<f8").reshape(-1, head["row"]["width"])
        rows = rows[::stride]
        parts = [
            rows[:, LEADING + PER_SPACECRAFT * n : LEADING + PER_SPACECRAFT * n + 6]
            for n in range(len(self.names))
        ]
        return rows[:, 0].copy(), np.stack(parts, axis=1)


def reference(scenario: Path, directory: Path, seed: int) -> Reference:
    """Read the finished prediction in ``directory``, refusing one that has no spread."""
    from bskforge.loader import validate_scenario

    from sim.scenario_events import load_document, split

    summary = json.loads((directory / SUMMARY_FILE).read_text(encoding="utf-8"))
    if summary.get("start") != "estimate":
        raise PredictError(
            "a spread is about what the ground knows; this prediction started from the truth"
        )
    document = load_document(scenario)
    rest, _orrery = split(document)
    model = ground_section(document)
    state = json.loads((directory / STATE_FILE).read_text(encoding="utf-8"))
    taken = Snapshot.from_dict(state)
    known, sources = taken.estimated(model)
    sensors = taken.sensors(sensing(validate_scenario(rest, source=str(scenario)).spacecraft))
    if not varies(model, sources, sensors):
        raise PredictError(
            "the ground's knowledge has no errors here; state some in [ground_model]"
        )
    head = json.loads((directory / TRACK_DIR / HEADER_FILE).read_text(encoding="utf-8"))
    horizon = float(summary["horizon_s"])
    stride = max(1, math.ceil(horizon / float(head["dt_s"]) / MAX_ROWS))
    maneuvers = [
        {
            "spacecraft": m["spacecraft"],
            "t": m["t"],
            "dv_mps": m["dv_N"],
            "frame": "inertial",
            "method": m["method"],
        }
        for m in summary["maneuvers"]
    ]
    return Reference(
        scenario=scenario,
        rest=rest,
        known=known,
        sources=sources,
        model=model,
        sensors=sensors,
        zones=keep_out_section(document),
        ways_in={(p.spacecraft, p.around): p for p in ruled_pairs(document) if p.approach},
        horizon_s=horizon,
        maneuvers=maneuvers,
        document=document,
        corrections=(summary.get("route") or {}).get("corrections") or [],
        goals=(summary.get("route") or {}).get("goals") or [],
        flies=(summary.get("route") or {}).get("spacecraft", ""),
        track=directory / TRACK_DIR,
        names=list(head["spacecraft"]),
        stride=stride,
        step_s=float(head["dt_s"]) * stride,
        seed=seed,
        work=directory / SPREAD_DIR,
    )


def epochs(rows: int) -> np.ndarray:
    """The rows the scatter is kept at: evenly spaced, the first and last among them."""
    return np.unique(np.linspace(0, rows - 1, min(rows, EPOCHS)).round().astype(int))


def _frames(states: np.ndarray, n: int) -> np.ndarray:
    return np.stack([ric_basis(s[:3], s[3:]) for s in states[:, n]])


def places(ref: Reference) -> list[tuple[int, dict[str, Any]]]:
    """Return the route's goals that are places beside another spacecraft, numbered from 1."""
    return [(n, g) for n, g in enumerate(ref.goals, start=1) if "around" in g]


def _off_goal(
    ref: Reference,
    numbered: tuple[int, dict[str, Any]],
    t: np.ndarray,
    copy: np.ndarray,
    plan: np.ndarray,
) -> float:
    """Return how far from where the prediction arrives at a goal the copy is then [m]."""
    goal = numbered[1]
    row = int(np.argmin(np.abs(t - goal["arrive_t"])))
    craft = ref.names.index(ref.flies)
    around = ref.names.index(goal["around"])
    places = []
    for states in (copy[row], plan[row]):
        frame = ric_basis(states[around, :3], states[around, 3:])
        places.append(frame @ (states[craft, :3] - states[around, :3]))
    return float(np.linalg.norm(places[0] - places[1]))


def fly_one(ref: Reference, k: int) -> dict[str, Any]:
    """Fly copy ``k`` and return how it differs from the prediction."""
    drawn = possible(ref.known, ref.sources, ref.model, ref.sensors, ref.seed, k)
    ground = {name: belief(ref.model, name) for name in ref.names}
    plan = [
        {**m, "dv_mps": (drawn.turns[m["spacecraft"]] @ np.asarray(m["dv_mps"])).tolist()}
        for m in ref.maneuvers
    ]
    corrector = Corrector(ref.document, ref.sensors)
    sized: dict[int, float | None] = {}

    def correct(
        order: Mapping[str, Any], states: dict[str, np.ndarray], t: float
    ) -> np.ndarray | None:
        """Size a correction from what the ground would know of this copy when it is due."""
        n = ref.corrections.index(dict(order))
        errors = _state_errors(
            {name: _draw(ref.seed, k, name, n + 1) for name in states},
            ref.sources,
            ref.model,
            ref.sensors,
        )
        seen = {
            name: np.concatenate([s[:3] + errors[name][0], s[3:6] + errors[name][1], s[6:]])
            for name, s in states.items()
        }
        sized[n] = None
        try:
            found = corrector.size(order, seen, t)
        except CorrectionError:
            return None
        if found["dv_N"] is None:
            return None
        sized[n] = found["size_mps"]
        return drawn.turns[order["vehicle"]] @ np.asarray(found["dv_N"])

    out = Path(tempfile.mkdtemp(prefix=f"copy{k}-", dir=ref.work))
    try:
        _, flown = fly_copy(
            ref.scenario,
            ref.rest,
            drawn.snapshot,
            ref.horizon_s,
            out,
            ref.step_s,
            plan,
            drawn.beliefs,
            sized_by=ground,
            close_joints=True,
            corrections=ref.corrections,
            correct=correct,
        )
        t, copy = ref.states(out)
    finally:
        shutil.rmtree(out, ignore_errors=True)
    _, plan_states = ref.states(ref.track, ref.stride)
    if len(plan_states) != len(copy):
        raise PredictError(f"copy {k} has {len(copy)} rows, the prediction {len(plan_states)}")
    kept = epochs(len(t))
    offset = copy[kept] - plan_states[kept]
    ric = [
        np.einsum("eij,ej->ei", _frames(plan_states[kept], n), offset[:, n, :3])
        for n in range(len(ref.names))
    ]
    half = ref.step_s / 2.0
    pairs = []
    for i, j in ref.pairs():
        at, range_m, _ = closest(copy[:, i], copy[:, j], t, half)
        _, _, row = closest(plan_states[:, i], plan_states[:, j], t, half)
        frame = ric_basis(plan_states[row, i, :3], plan_states[row, i, 3:])
        apart = (copy[row, j] - copy[row, i]) - (plan_states[row, j] - plan_states[row, i])
        pairs.append({"t": at, "range_m": range_m, "miss_ric_m": (frame @ apart[:3]).tolist()})
    entered = []
    for zone in ref.zones:
        center = ref.names.index(zone.around)
        for n, name in enumerate(ref.names):
            if n == center:
                continue
            pair = ref.ways_in.get((name, zone.around))
            if pair is not None:
                held = np.broadcast_to(ref.known.vehicles[center].sigma_BN, (len(copy), 3))
                target = np.concatenate([copy[:, center], held], axis=1)
                geometry = relative(pair, copy[:, n], target)
                inside = (geometry.range_m < zone.radius_m) & ~geometry.in_corridor
                within = bool(inside.any())
            else:
                _, range_m, _ = closest(copy[:, center], copy[:, n], t, half)
                within = range_m < zone.radius_m
            entered.append({"around": zone.around, "spacecraft": name, "in": within})
    return {
        "k": k,
        "offset_ric_m": np.stack(ric, axis=1).tolist(),
        "pairs": pairs,
        "entered": entered,
        "goals": [_off_goal(ref, goal, t, copy, plan_states) for goal in places(ref)],
        "corrections": [sized.get(n) for n in range(len(ref.corrections))],
        "delivered_mps": [m["delivered_mps"] for m in flown],
        "ended": [m["ended"] for m in flown],
    }


def _share(values: Sequence[float]) -> dict[str, float]:
    """The median and the range that holds 90% of ``values``."""
    low, mid, high = np.percentile(np.asarray(values, dtype=float), [5, 50, 95])
    return {"p05": float(low), "p50": float(mid), "p95": float(high)}


def gather(ref: Reference, copies: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the spread of ``copies``, whatever order they finished in."""
    copies = sorted(copies, key=lambda c: c["k"])
    t, plan = ref.states(ref.track, ref.stride)
    kept = epochs(len(t))
    offsets = np.array([c["offset_ric_m"] for c in copies])
    crafts = []
    for n, name in enumerate(ref.names):
        at = offsets[:, :, n]
        centered = at - at.mean(axis=0)
        cov = np.einsum("kei,kej->eij", centered, centered) / (len(copies) - 1)
        miss = np.linalg.norm(at[:, -1], axis=1)
        crafts.append(
            {
                "spacecraft": name,
                "mean_ric_m": at.mean(axis=0).tolist(),
                "cov_ric_m2": cov.tolist(),
                "end_miss_m": _share(miss),
            }
        )
    half = ref.step_s / 2.0
    pairs = []
    for p, (i, j) in enumerate(ref.pairs()):
        at, range_m, _ = closest(plan[:, i], plan[:, j], t, half)
        found = [c["pairs"][p] for c in copies]
        ranges = [f["range_m"] for f in found]
        misses = [f["miss_ric_m"] for f in found]
        pairs.append(
            {
                "a": ref.names[i],
                "b": ref.names[j],
                "t": at,
                "range_m": range_m,
                "closest_m": {**_share(ranges), "min": min(ranges)},
                "closest_t": _share([f["t"] for f in found]),
                "miss_m": _share([float(np.linalg.norm(m)) for m in misses]),
                "miss_ric_m": misses,
            }
        )
    zones = {z.around: z.radius_m for z in ref.zones}
    keep_out = [
        {
            "around": e["around"],
            "radius_m": zones[e["around"]],
            "spacecraft": e["spacecraft"],
            "entered": sum(c["entered"][n]["in"] for c in copies),
        }
        for n, e in enumerate(copies[0]["entered"])
    ]
    maneuvers = [
        {
            "spacecraft": m["spacecraft"],
            "t": m["t"],
            "delivered_mps": _share([c["delivered_mps"][n] for c in copies]),
            "cut": sum(c["ended"][n] != "complete" for c in copies),
        }
        for n, m in enumerate(ref.maneuvers)
    ]
    goals = [
        {"goal": n, "t": g["arrive_t"], "miss_m": _share([c["goals"][m] for c in copies])}
        for m, (n, g) in enumerate(places(ref))
    ]
    corrections = []
    for n, order in enumerate(ref.corrections):
        if order["role"] != "correction":
            continue
        sizes = [s for c in copies if (s := c["corrections"][n]) is not None]
        corrections.append(
            {
                "goal": order["goal"],
                "t": order["t"],
                "flown": len(sizes),
                "size_mps": _share(sizes) if sizes else None,
            }
        )
    return {
        "copies": len(copies),
        "seed": ref.seed,
        "t": t[kept].tolist(),
        "spacecraft": crafts,
        "pairs": pairs,
        "keep_out": keep_out,
        "maneuvers": maneuvers,
        "goals": goals,
        "corrections": corrections,
    }


def place(spread: Mapping[str, Any], name: str, t: float, ric_m: Sequence[float]) -> float | None:
    """Return how many sigmas ``ric_m`` from the prediction lies in ``name``'s scatter at ``t``.

    None outside the window. ``INSIDE_SIGMAS`` bounds 99% of the copies.
    """
    times = np.asarray(spread["t"])
    craft = next((c for c in spread["spacecraft"] if c["spacecraft"] == name), None)
    if craft is None or not times[0] <= t <= times[-1]:
        return None
    k = min(int(np.searchsorted(times, t, side="right")) - 1, len(times) - 2)
    w = (t - times[k]) / (times[k + 1] - times[k])
    mean, cov = np.asarray(craft["mean_ric_m"]), np.asarray(craft["cov_ric_m2"])
    off = np.asarray(ric_m) - ((1 - w) * mean[k] + w * mean[k + 1])
    around = (1 - w) * cov[k] + w * cov[k + 1] + np.eye(3) * FLOOR_M**2
    return float(np.sqrt(off @ np.linalg.solve(around, off)))


def _write(path: Path, data: Mapping[str, Any]) -> None:
    partial = path.with_name(f".{path.name}")
    partial.write_text(json.dumps(data) + "\n", encoding="utf-8")
    partial.replace(path)


_REFERENCE: Reference | None = None


def _start_worker(ref: Reference) -> None:
    """Keep the reference in the worker, which yields the processor to the live run."""
    global _REFERENCE
    _REFERENCE = ref
    os.nice(10)


def _work(k: int) -> dict[str, Any]:
    assert _REFERENCE is not None
    return fly_one(_REFERENCE, k)


def workers() -> int:
    """Copies flown at once: ``ORRERY_SPREAD_WORKERS``, else half the processors, at most 4."""
    stated = os.environ.get("ORRERY_SPREAD_WORKERS", "")
    if stated.isdigit() and int(stated) > 0:
        return int(stated)
    return max(1, min(4, (os.cpu_count() or 1) // 2))


def run(scenario: Path, directory: Path, copies: int, seed: int, at_once: int) -> dict[str, Any]:
    """Fly the spread of the prediction in ``directory`` and write it there."""
    if not MIN_COPIES <= copies <= MAX_COPIES:
        raise PredictError(f"a spread flies {MIN_COPIES} to {MAX_COPIES} copies")
    started = time.monotonic()
    out = directory / SPREAD_DIR
    out.mkdir(exist_ok=True)
    progress = out / PROGRESS_FILE
    _write(progress, {"done": 0, "copies": copies})
    ref = reference(scenario, directory, seed)
    done: list[dict[str, Any]] = []
    with ProcessPoolExecutor(
        max_workers=min(at_once, copies),
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_start_worker,
        initargs=(ref,),
    ) as pool:
        futures = [pool.submit(_work, k) for k in range(copies)]
        try:
            for future in as_completed(futures):
                done.append(future.result())
                _write(progress, {"done": len(done), "copies": copies})
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    spread = {**gather(ref, done), "wall_s": round(time.monotonic() - started, 3)}
    _write(out / SPREAD_FILE, spread)
    return spread


def main(argv: Sequence[str] | None = None) -> int:
    """Fly the spread of one finished prediction; print where it is written."""
    parser = argparse.ArgumentParser(
        prog="python -m sim.spread", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--scenario", type=Path, required=True, help="the run's scenario TOML")
    parser.add_argument("--dir", type=Path, required=True, help="the finished prediction")
    parser.add_argument("--copies", type=int, default=100, help="how many copies to fly")
    parser.add_argument("--seed", type=int, default=0, help="seed of the copies' draws")
    parser.add_argument("--workers", type=int, default=None, help="copies flown at once")
    args = parser.parse_args(argv)
    try:
        spread = run(args.scenario, args.dir, args.copies, args.seed, args.workers or workers())
    except (PredictError, PlanError) as exc:
        print(f"spread refused: {exc}", file=sys.stderr)
        return 2
    print(
        f"flew {spread['copies']} copies in {spread['wall_s']:.1f} s: "
        f"{args.dir / SPREAD_DIR / SPREAD_FILE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
