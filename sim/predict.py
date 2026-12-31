"""Forward prediction: a copy of a flying world, started from its state at a tick and run ahead.

A snapshot (``state.json``) is every vehicle's truth at a tick boundary, taken by the world's
``snapshot`` run-control command, with what its GNSS receiver, star tracker and gyro read.
A copy starts from the truth or, with ``start = "estimate"``, from what the ground knows:
those readings and the scenario's ``[ground_model]`` (``sim/ground_model.py``). The copy is
the run's scenario with its epoch moved to the snapshot and each vehicle starting from it.
Only a plan (``plan.json``) commands the copy: maneuvers (``sim/maneuvers.py``), or a route of
goals its maneuvers are worked out from (``sim/route.py``); without one it coasts:
wheels keep their speed, thrusters stay off and the
scenario's ``[[events]]`` do not fire. Cameras, the renderer interface and the
flight-software link are not built.

The copy writes a track (``sim/track.py``) whose time column continues the run's, and
``prediction.json``: the maneuvers as flown, station passes, eclipses, each pair's closest
approach and where the scenario's approach rules are broken (``sim/approach.py``).

    uv run python -m sim.predict --scenario S.toml --state DIR/state.json --horizon 5400 --out DIR \
        [--plan DIR/plan.json] [--start estimate]
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import shutil
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from sim.approach import ApproachError, Rules, assess
from sim.ground_model import (
    Belief,
    GroundModel,
    GroundModelError,
    Sensing,
    belief,
    section,
    sensing,
    state_error,
)
from sim.keep_out import KeepOutError
from sim.maneuvers import (
    BURN_TOLERANCE,
    MAX_BURN_S,
    Maneuver,
    PlanError,
    along,
    inertial_dv,
    parse,
    pushable,
    ric_basis,
    strongest_axis,
    turned_toward,
)
from sim.orbits import Gravity, OrbitError
from sim.route import parse_route, solve
from sim.scene_modules import declared as scene_modules
from sim.scene_modules import without
from sim.track import (
    ACCESS_FILE,
    HEADER_FILE,
    LEADING,
    PER_SPACECRAFT,
    ROWS_FILE,
    Recorders,
    Station,
    TrackRecorder,
    header,
)

if TYPE_CHECKING:
    from sim.run_control import RunControl

#: The snapshot, the summary and the track, inside one prediction's directory.
STATE_FILE = "state.json"
PLAN_FILE = "plan.json"
SUMMARY_FILE = "prediction.json"
TRACK_DIR = "track"
#: Where the copies that correct a route are flown, inside the prediction's directory.
SOLVE_DIR = "solve"
#: A prediction id: it names a directory, so it is a plain slug.
PREDICTION_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: Where a copy starts: the simulation's truth, or what the ground knows.
STARTS = ("truth", "estimate")
#: The longest look ahead one prediction may take [s].
MAX_HORIZON_S = 7 * 86400.0
#: Simulated seconds run between draining the recorders into the track.
CHUNK_S = 600.0
#: Seconds between a prediction's track rows, unless the caller asks for others.
SAMPLE_S = 1.0
#: Mean solar radius [m], for the shadow cone.
SUN_RADIUS_M = 6.957e8
#: TDB seconds past J2000 are counted from this TDB calendar instant.
J2000_TDB = datetime(2000, 1, 1, 12)


#: ``correct(order, states, t)``: the inertial Δv of a correction due now, or None for none.
Correct = Callable[[Mapping[str, Any], dict[str, np.ndarray], float], "np.ndarray | None"]


class PredictError(ValueError):
    """A prediction that cannot be made; the message says why."""


@dataclass(frozen=True)
class VehicleState:
    """One vehicle at the snapshot, positions and velocities relative to the central body."""

    name: str
    r_N: list[float]
    v_N: list[float]
    sigma_BN: list[float]
    omega_BN_B: list[float]
    wheel_speeds_rads: list[float] | None = None
    fuel_kg: float | None = None
    #: The GNSS receiver's position and velocity fix, in the frame of ``r_N`` and ``v_N``.
    fix_r_N: list[float] | None = None
    fix_v_N: list[float] | None = None
    #: The star tracker's attitude and the gyro's rate.
    fix_sigma_BN: list[float] | None = None
    fix_omega_BN_B: list[float] | None = None
    #: The relative navigation estimate (``ForgeBody.relative_fix``).
    fix_relative: dict[str, Any] | None = None


@dataclass(frozen=True)
class Snapshot:
    """A world's state at one tick boundary.

    ``elapsed_s`` is integrated time since the run's start; ``t`` is the run's labelled time,
    the track's time column, which adds the clock origin.
    """

    tick: int
    elapsed_s: float
    t: float
    epoch: str | None
    vehicles: list[VehicleState]
    #: The ``[[constraints]]`` joints that hold.
    closed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return the snapshot as JSON-ready data."""
        return asdict(self)

    def estimable(self, model: GroundModel) -> bool:
        """Whether the ground knows any vehicle's orbit: from a receiver, or as ``model`` states."""
        return bool(model.state) or any(
            v.fix_r_N is not None or v.fix_relative is not None for v in self.vehicles
        )

    def sensors(self, base: Mapping[str, Sensing]) -> dict[str, Sensing]:
        """Return ``base`` with the errors each relative navigation estimate has now."""
        out = dict(base)
        for v in self.vehicles:
            if v.fix_relative is not None:
                out[v.name] = replace(
                    base.get(v.name, Sensing()),
                    position_m=v.fix_relative["position_m"],
                    velocity_mps=v.fix_relative["velocity_mps"],
                    relative_to=v.fix_relative["target"],
                )
        return out

    def estimated(self, model: GroundModel) -> tuple[Snapshot, dict[str, dict[str, str]]]:
        """Return the snapshot as the ground knows it, and each vehicle's sources.

        An orbit ``model`` states is the truth plus its error, else what a relative navigation
        sensor adds to its target's estimate, else the receiver's fix; the
        attitude and rate are the sensors' readings. What nothing reads stays the truth.
        """
        if not self.estimable(model):
            raise PredictError(
                "no spacecraft of this scenario carries a GNSS receiver, and it states no "
                "[ground_model.state]"
            )
        truth = {v.name: v for v in self.vehicles}
        known: dict[str, VehicleState] = {}
        sources: dict[str, dict[str, str]] = {}
        # A relative state adds to the estimate of the vehicle it is relative to.
        for v in sorted(
            self.vehicles,
            key=lambda v: (
                model.state[v.name].relative_to is not None
                if v.name in model.state
                else v.fix_relative is not None
            ),
        ):
            r, vel, orbit = v.r_N, v.v_N, "truth"
            if v.name in model.state:
                dr, dv = state_error(model, v.name, self.tick)
                origin = model.state[v.name].relative_to
                if origin is not None:
                    dr = dr + np.subtract(known[origin].r_N, truth[origin].r_N)
                    dv = dv + np.subtract(known[origin].v_N, truth[origin].v_N)
                r, vel = (np.asarray(r) + dr).tolist(), (np.asarray(vel) + dv).tolist()
                orbit = "stated" if origin is None else f"stated from {origin}"
            elif v.fix_relative is not None and v.fix_relative["target"] in known:
                target = known[v.fix_relative["target"]]
                r, vel = _beside(target, v.fix_relative)
                orbit = f"relative nav from {target.name}"
            elif v.fix_r_N is not None and v.fix_v_N is not None:
                r, vel, orbit = list(v.fix_r_N), list(v.fix_v_N), "gnss"
            sigma, omega = v.fix_sigma_BN, v.fix_omega_BN_B
            known[v.name] = replace(
                v,
                r_N=r,
                v_N=vel,
                sigma_BN=v.sigma_BN if sigma is None else sigma,
                omega_BN_B=v.omega_BN_B if omega is None else omega,
            )
            sources[v.name] = {
                "orbit": orbit,
                "attitude": "truth" if sigma is None else "star tracker",
                "rate": "truth" if omega is None else "gyro",
            }
        return replace(self, vehicles=[known[v.name] for v in self.vehicles]), sources

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        """Read a snapshot written by ``to_dict``."""
        return cls(
            tick=int(data["tick"]),
            elapsed_s=float(data["elapsed_s"]),
            t=float(data["t"]),
            epoch=data.get("epoch"),
            vehicles=[VehicleState(**v) for v in data["vehicles"]],
            closed=list(data.get("closed") or []),
        )


def _beside(target: VehicleState, fix: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    """Return the inertial position and velocity a relative estimate puts beside ``target``."""
    r, v = np.asarray(target.r_N), np.asarray(target.v_N)
    frame = ric_basis(r, v)
    place = frame.T @ np.asarray(fix["r_H"])
    turn = np.cross(r, v) / float(r @ r)
    speed = frame.T @ np.asarray(fix["v_H"]) + np.cross(turn, place)
    return (r + place).tolist(), (v + speed).tolist()


def capture(world: Any) -> Snapshot:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Return ``world``'s state now; call it only between ticks."""
    planet = world._planet_msg.read()
    center_r = np.asarray(planet.PositionVector, dtype=float).reshape(3)
    center_v = np.asarray(planet.VelocityVector, dtype=float).reshape(3)
    vehicles = []
    for body in world.track_bodies():
        truth = body.truth()
        speeds = body.wheel_speeds
        fix = body.gnss_fix()
        sigma, omega = body.attitude_reading(), body.rate_reading()
        vehicles.append(
            VehicleState(
                name=body.name,
                r_N=(np.asarray(truth.r_bn_n) - center_r).tolist(),
                v_N=(np.asarray(truth.v_bn_n) - center_v).tolist(),
                sigma_BN=list(truth.sigma_bn),
                omega_BN_B=list(truth.omega_bn_b),
                wheel_speeds_rads=None if speeds is None else [float(s) for s in speeds],
                fuel_kg=body.fuel_remaining_kg(),
                fix_r_N=None if fix is None else (fix[0] - center_r).tolist(),
                fix_v_N=None if fix is None else (fix[1] - center_v).tolist(),
                fix_sigma_BN=None if sigma is None else sigma.tolist(),
                fix_omega_BN_B=None if omega is None else omega.tolist(),
                fix_relative=body.relative_fix(),
            )
        )
    elapsed = world.ctx.sim.TotalSim.CurrentNanos * 1e-9
    return Snapshot(
        tick=int(world.driver.frame),
        elapsed_s=elapsed,
        t=world.clock_offset_s + elapsed,
        epoch=world.config.world.epoch,
        vehicles=vehicles,
        closed=[
            joint.name
            for joint in world.config.constraints or []
            if world.ctx.modules_by_tag[f"{joint.name}_switch"].docked
        ],
    )


def register(control: RunControl, world: Any, directory: Path) -> None:  # noqa: ANN401
    """Serve ``snapshot`` on ``control``: write ``directory/<id>/state.json`` at the boundary."""

    def snapshot(command: dict[str, Any]) -> dict[str, Any]:
        ident = command.get("id")
        if not isinstance(ident, str) or not PREDICTION_ID.match(ident):
            raise ValueError("a snapshot id is lowercase letters, digits, '_' or '-'")
        target = directory / ident
        if target.exists():
            raise ValueError(f"prediction {ident!r} exists")
        state = capture(world)
        target.mkdir(parents=True)
        (target / STATE_FILE).write_text(json.dumps(state.to_dict()) + "\n", encoding="utf-8")
        return {"id": ident, "t": state.t}

    control.register("snapshot", snapshot)


def _ephemeris_seconds(epoch: str) -> float:
    """TDB seconds past J2000 at ``epoch``, in any form SPICE reads."""
    from Basilisk.topLevelModules import pyswice
    from Basilisk.utilities.supportDataTools import dataFetcher
    from Basilisk.utilities.supportDataTools.spiceKernels import DEFAULT_KERNELS

    leapseconds = next(k for k in DEFAULT_KERNELS if str(k.value).endswith(".tls"))
    pyswice.furnsh_c(str(dataFetcher.get_path(leapseconds)))
    out = pyswice.new_doubleArray(1)
    try:
        pyswice.str2et_c(epoch, out)
        return float(pyswice.doubleArray_getitem(out, 0))
    finally:
        pyswice.delete_doubleArray(out)


def epoch_after(epoch: str, seconds: float) -> str:
    """Return ``epoch`` moved on by ``seconds``, as a TDB calendar string."""
    # TDB has no leap seconds, so calendar arithmetic on it is exact.
    moved = J2000_TDB + timedelta(seconds=_ephemeris_seconds(epoch) + seconds)
    return moved.strftime("%Y-%m-%d %H:%M:%S.%f") + " TDB"


def _wheel_entries(craft: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        wheel
        for effector in craft.get("effectors") or []
        if effector.get("type") == "reactionWheels"
        for wheel in effector.get("wheels") or []
    ]


def _tank(craft: dict[str, Any]) -> dict[str, Any] | None:
    tanks = [
        e["fuel_tank"]
        for e in craft.get("effectors") or []
        if e.get("type") == "thrusters" and isinstance(e.get("fuel_tank"), dict)
    ]
    return tanks[0] if len(tanks) == 1 else None


def derive(document: dict[str, Any], snapshot: Snapshot, horizon_s: float) -> dict[str, Any]:
    """Return the scenario document a copy flies: ``document`` started from ``snapshot``.

    ``document`` is the bskforge part of the run's scenario, without orrery's sections.
    """
    doc = copy.deepcopy(document)
    world = doc.setdefault("world", {})
    spice = world.get("spice") or {}
    central = str(world.get("central_body", "earth")).lower()
    if spice.get("zero_base") and str(spice["zero_base"]).lower() != central:
        raise PredictError("a prediction needs the central body at the inertial origin")
    if snapshot.epoch:
        world["epoch"] = epoch_after(snapshot.epoch, snapshot.elapsed_s)
    # The copy draws nothing; a renderer interface would wait for a renderer at reset, and a
    # module that looks at the scene would ask the run's own.
    doc.pop("camera", None)
    doc.pop("visualization", None)
    without(doc, scene_modules())
    simulation = doc.setdefault("simulation", {})
    simulation["duration"] = float(horizon_s)
    states = {v.name: v for v in snapshot.vehicles}
    crafts = doc.get("spacecraft") or []
    if sorted(states) != sorted(c.get("name") for c in crafts):
        raise PredictError(
            f"the snapshot has {sorted(states)} but the scenario flies "
            f"{sorted(c.get('name') for c in crafts)}"
        )
    for craft in crafts:
        state = states[craft["name"]]
        craft["orbit"] = {"type": "rv", "rv": {"position": state.r_N, "velocity": state.v_N}}
        attitude = craft.setdefault("attitude", {})
        attitude["initial"] = {"sigma_BN": state.sigma_BN, "omega_BN_B": state.omega_BN_B}
        craft.pop("viz", None)
        flown = craft.get("fsw") or {}
        # The ground does not know the errors the craft's navigation makes.
        (flown.get("estimator") or {}).pop("errors", None)
        translation = flown.get("translation") or {}
        if "approach_at_s" in translation:
            # The copy's clock starts at the snapshot.
            due = float(translation["approach_at_s"]) - snapshot.elapsed_s
            translation["approach_at_s"] = max(due, 0.0)
        wheels = _wheel_entries(craft)
        if state.wheel_speeds_rads is not None and wheels:
            if len(wheels) != len(state.wheel_speeds_rads):
                raise PredictError(
                    f"{craft['name']}: {len(state.wheel_speeds_rads)} wheel speeds for "
                    f"{len(wheels)} declared wheels"
                )
            for wheel, speed in zip(wheels, state.wheel_speeds_rads, strict=True):
                wheel["initial_speed"] = speed * 60.0 / (2.0 * math.pi)
        tank = _tank(craft)
        if tank is not None and state.fuel_kg is not None:
            tank["fuel_mass"] = max(state.fuel_kg, 1e-9)
    return doc


def _close_joints(doc: dict[str, Any], closed: Sequence[str]) -> None:
    """Start the joints ``closed`` names closed: each places its child, whose own state goes."""
    for joint in doc.get("constraints") or []:
        joint["docked"] = joint["name"] in closed
        if joint["docked"]:
            child = next(c for c in doc["spacecraft"] if c["name"] == joint["child"])
            child.pop("orbit", None)
            child.get("attitude", {}).pop("initial", None)


def shadowed(r: np.ndarray, sun: np.ndarray, radius_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Return (in penumbra or umbra, in umbra) per row; ``r`` and ``sun`` from the body center."""
    to_sun = sun - r
    d_sun = np.linalg.norm(to_sun, axis=1)
    d_body = np.linalg.norm(r, axis=1)
    sun_half = np.arcsin(np.clip(SUN_RADIUS_M / d_sun, -1.0, 1.0))
    body_half = np.arcsin(np.clip(radius_m / d_body, -1.0, 1.0))
    cos_sep = np.einsum("ij,ij->i", to_sun, -r) / (d_sun * d_body)
    separation = np.arccos(np.clip(cos_sep, -1.0, 1.0))
    return separation < sun_half + body_half, separation < body_half - sun_half


def _intervals(t: np.ndarray, flag: np.ndarray) -> list[list[float | None]]:
    """``[start, end]`` of each run of True; an edge of the window gives None."""
    out: list[list[float | None]] = []
    start: float | None = None
    inside = False
    for i, on in enumerate(flag):
        if on and not inside:
            start = None if i == 0 else float(t[i])
            inside = True
        elif not on and inside:
            out.append([start, float(t[i])])
            inside = False
    if inside:
        out.append([start, None])
    return out


def _passes(directory: Path, head: dict[str, Any]) -> list[dict[str, Any]]:
    """Every station pass in the track's access log, with None at an open edge."""
    stations = [s["name"] for s in head["stations"]]
    vehicles = head["spacecraft"]
    opened: dict[tuple[int, int], float | None] = {}
    out: list[dict[str, Any]] = []
    first = True
    for line in (directory / ACCESS_FILE).read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        now = {tuple(p) for p in entry["pairs"]}
        for pair in now - set(opened):
            opened[pair] = None if first else float(entry["t"])
        for pair in set(opened) - now:
            out.append(_pass(stations, vehicles, pair, opened.pop(pair), float(entry["t"])))
        first = False
    out += [_pass(stations, vehicles, p, aos, None) for p, aos in opened.items()]
    return sorted(out, key=lambda p: (p["aos"] is not None, p["aos"] or 0.0))


def _pass(
    stations: list[str],
    vehicles: list[str],
    pair: tuple[int, int],
    aos: float | None,
    los: float | None,
) -> dict[str, Any]:
    return {"station": stations[pair[0]], "spacecraft": vehicles[pair[1]], "aos": aos, "los": los}


def deviation(planned: Path, live: Path) -> dict[str, Any] | None:
    """Return how far the live track's newest row is from the planned track at its time.

    Per spacecraft: the live state less the planned one, as a range, a speed and RIC
    components in the planned vehicle's frame. None until the live run reaches the plan.
    """
    head = json.loads((planned / HEADER_FILE).read_text(encoding="utf-8"))
    flying = json.loads((live / HEADER_FILE).read_text(encoding="utf-8"))
    if flying["spacecraft"] != head["spacecraft"]:
        return None
    width = int(head["row"]["width"])
    rows = np.fromfile(planned / ROWS_FILE, dtype="<f8").reshape(-1, width)
    size = (live / ROWS_FILE).stat().st_size // (8 * width)
    if size == 0 or len(rows) < 2:
        return None
    with (live / ROWS_FILE).open("rb") as handle:
        handle.seek((size - 1) * 8 * width)
        now = np.frombuffer(handle.read(8 * width), dtype="<f8")
    t = float(now[0])
    if not rows[0, 0] <= t <= rows[-1, 0]:
        return None
    k = min(int(np.searchsorted(rows[:, 0], t, side="right")) - 1, len(rows) - 2)
    w = (t - rows[k, 0]) / (rows[k + 1, 0] - rows[k, 0])
    at = (1.0 - w) * rows[k] + w * rows[k + 1]
    craft = []
    for n, name in enumerate(head["spacecraft"]):
        first = LEADING + PER_SPACECRAFT * n
        r, v = at[first : first + 3], at[first + 3 : first + 6]
        dr = now[first : first + 3] - r
        dv = now[first + 3 : first + 6] - v
        craft.append(
            {
                "spacecraft": name,
                "range_m": float(np.linalg.norm(dr)),
                "speed_mps": float(np.linalg.norm(dv)),
                "ric_m": (ric_basis(r, v) @ dr).tolist(),
            }
        )
    return {"t": t, "spacecraft": craft}


def summarize(directory: Path) -> dict[str, Any]:
    """Return the events a predicted track holds: passes, eclipses and closest approaches."""
    head = json.loads((directory / "track.json").read_text(encoding="utf-8"))
    rows = np.fromfile(directory / ROWS_FILE, dtype="<f8").reshape(-1, head["row"]["width"])
    t = rows[:, 0]
    sun = rows[:, 10:13]
    names = head["spacecraft"]
    position = {
        name: rows[:, LEADING + PER_SPACECRAFT * k : LEADING + PER_SPACECRAFT * k + 3]
        for k, name in enumerate(names)
    }
    eclipses = []
    for name, r in position.items():
        shadow, umbra = shadowed(r, sun, float(head["radius_m"]))
        eclipses += [
            {"spacecraft": name, "kind": kind, "entry": a, "exit": b}
            for kind, flag in (("penumbra", shadow & ~umbra), ("umbra", umbra))
            for a, b in _intervals(t, flag)
        ]
    closest = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            distance = np.linalg.norm(position[a] - position[b], axis=1)
            k = int(np.argmin(distance))
            closest.append({"a": a, "b": b, "t": float(t[k]), "range_m": float(distance[k])})
    return {
        "passes": _passes(directory, head),
        "eclipses": sorted(eclipses, key=lambda e: (e["entry"] is not None, e["entry"] or 0.0)),
        "closest": closest,
    }


def _state(sc: Any, center: Any) -> np.ndarray:  # noqa: ANN401 - Basilisk
    """Return a spacecraft's r and v from the central body, and its MRPs."""
    msg, body = sc.scStateOutMsg.read(), center.read()
    r = np.asarray(msg.r_BN_N, dtype=float) - np.asarray(body.PositionVector, dtype=float)
    v = np.asarray(msg.v_BN_N, dtype=float) - np.asarray(body.VelocityVector, dtype=float)
    return np.concatenate([r, v, np.asarray(msg.sigma_BN, dtype=float)])


class _Burner:
    """One vehicle's thrusters and state in the copy, for flying its maneuvers.

    Burns are sized by the ground's numbers: a mass ``mass_off_kg`` over the copy's and a
    thrust ``rating`` times it. A copy that flies the ground's numbers has neither.
    """

    def __init__(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge context
        name: str,
        craft: Any,  # noqa: ANN401 - bskforge spacecraft
        mass_off_kg: float = 0.0,
        rating: float = 1.0,
    ) -> None:
        from Basilisk.architecture import messaging

        self.name = name
        self.mass_off_kg = mass_off_kg
        self.rating = rating
        self.sc = ctx.bundles[name].sc
        self.thruster = ctx.bundles[name].thruster
        self.mounted = any(
            getattr(d, "mount", None)
            for e in craft.effectors or []
            if getattr(e, "type", None) == "thrusters"
            for d in e.thrusters
        )
        self.command = None
        if self.thruster is not None:
            from sim.forge_scenario.common import restore_effector_order

            devices = list(self.thruster.factory.thrusterList.values())
            self.directions = np.array(
                [np.asarray(d.thrDir_B, dtype=float).ravel() for d in devices]
            )
            self.max_thrusts = np.array([float(d.MaxThrust) for d in devices]) * rating
            self.command = messaging.THRArrayOnTimeCmdMsg()
            self.thruster.effector.cmdsInMsg.subscribeTo(self.command)
            restore_effector_order(ctx.sim, self.thruster.effector)

    def state(self, center: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:  # noqa: ANN401
        """Return r and v from the central body, sigma_BN and the accumulated Δv (inertial)."""
        state = _state(self.sc, center)
        accumulated = np.asarray(self.sc.scStateOutMsg.read().TotalAccumDV_CN_N)
        return state[:3], state[3:6], state[6:], accumulated

    def kick(self, dv_N: np.ndarray) -> None:
        """Add ``dv_N`` to the hub's velocity."""
        velocity = self.sc.dynManager.getStateObject(self.sc.hub.nameOfHubVelocity)
        v = np.asarray(velocity.getState(), dtype=float).ravel() + dv_N
        velocity.setState([[float(c)] for c in v])

    def hold(self, sigma_BN: np.ndarray) -> None:
        """Put the hub at ``sigma_BN`` with no body rate."""
        hub = self.sc.hub
        self.sc.dynManager.getStateObject(hub.nameOfHubSigma).setState(
            [[float(c)] for c in sigma_BN]
        )
        self.sc.dynManager.getStateObject(hub.nameOfHubOmega).setState([[0.0]] * 3)

    def mass_kg(self) -> float:
        """Return the vehicle's mass now, as the ground knows it."""
        return float(self.sc.scMassOutMsg.read().massSC) + self.mass_off_kg

    def yields(self) -> float:
        """Return the fraction of an ordered Δv that arrives."""
        known = self.mass_kg()
        return known / (known - self.mass_off_kg) / self.rating

    def fuel_kg(self) -> float | None:
        """Return the fuel left in the tank, or None without one."""
        tank = self.thruster.tank if self.thruster is not None else None
        if tank is None:
            return None
        msg = tank.fuelTankOutMsg.read()
        # An unwritten message reads all zero; a written one has maxFuelMass > 0.
        if float(msg.maxFuelMass) <= 0.0:
            return float(self.thruster.tank_model.propMassInit)
        return float(msg.fuelMass)

    def fire(self, on_times_s: np.ndarray, now_ns: int) -> None:
        """Fire each thruster for its on-time from ``now_ns``."""
        from Basilisk.architecture import messaging

        payload = messaging.THRArrayOnTimeCmdMsgPayload()
        payload.OnTimeRequest = [float(c) for c in on_times_s]
        assert self.command is not None
        self.command.write(payload, now_ns)


def _believe(bundle: Any, numbers: Belief) -> None:  # noqa: ANN401 - bskforge bundle
    """Give a vehicle the ground's mass, thrust and Isp; call it before initialization."""
    bundle.sc.hub.mHub *= numbers.mass
    if bundle.thruster is not None:
        for device in bundle.thruster.factory.thrusterList.values():
            device.MaxThrust *= numbers.thrust
            device.steadyIsp *= numbers.isp


def _clock(t: float) -> str:
    return f"t={t:.1f} s"


def predict(
    scenario: Path,
    snapshot: Snapshot,
    horizon_s: float,
    out: Path,
    sample_s: float = SAMPLE_S,
    plan: Sequence[dict[str, Any]] | None = None,
    base: str | None = None,
    start: str = "truth",
    route: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Fly the copy of ``scenario`` from ``snapshot`` for ``horizon_s`` into ``out``.

    ``plan`` is maneuvers as ``sim/maneuvers.py`` reads them; ``base`` names the coast
    prediction they are compared with; ``start`` is one of ``STARTS``. ``route`` is goals as
    ``sim/route.py`` reads them, which the plan is worked out from. The track keeps one row
    per ``sample_s``, at least one per dynamics step.
    """
    from sim.corrections import Corrector, foresee
    from sim.scenario_events import load_document, split

    if not 0.0 < horizon_s <= MAX_HORIZON_S:
        raise PredictError(f"a horizon is more than 0 and at most {MAX_HORIZON_S:.0f} s")
    if start not in STARTS:
        raise PredictError(f"a prediction starts from {' or '.join(STARTS)}, not {start!r}")
    document = load_document(scenario)
    rest, _orrery = split(document)
    beliefs: dict[str, Belief] = {}
    ground: dict[str, dict[str, Any]] = {}
    if start == "estimate":
        try:
            model = section(document)
        except GroundModelError as exc:
            raise PredictError(str(exc)) from exc
        snapshot, sources = snapshot.estimated(model)
        beliefs = {v.name: belief(model, v.name) for v in snapshot.vehicles}
        ground = {name: {**sources[name], **asdict(b)} for name, b in beliefs.items()}
    if route is not None:
        _check_known(route, sources if start == "estimate" else {})
    started = time.monotonic()
    flight: dict[str, Any] | None = None
    if route is not None:
        plan, flight = _solve_route(
            route, scenario, document, rest, snapshot, horizon_s, out, beliefs, start == "estimate"
        )
    maneuvers, flown = fly_copy(
        scenario,
        rest,
        snapshot,
        horizon_s,
        out / TRACK_DIR,
        sample_s,
        list(plan or []),
        beliefs,
        close_joints=start == "estimate",
    )
    if flight is not None:
        if start == "estimate":
            sensors = snapshot.sensors(sensing(_configured(rest, scenario)))
            corrector = Corrector(document, sensors)
            states = {v.name: np.array([*v.r_N, *v.v_N]) for v in snapshot.vehicles}
            found = foresee(corrector, flight, states, snapshot.t)
            for goal, foreseen in zip(flight["goals"], found, strict=True):
                goal["foreseen"] = foreseen
        flight["corrections"] = _weighed(flight["corrections"], flown)
        flight["met"] = flight["met"] and all(burn["ended"] == "complete" for burn in flown)
    summary = {
        "from": {"tick": snapshot.tick, "t": snapshot.t},
        "until": snapshot.t + horizon_s,
        "horizon_s": horizon_s,
        "coast": not maneuvers,
        "base": base,
        "start": start,
        "ground": ground,
        "plan": [m.to_dict() for m in maneuvers],
        "maneuvers": flown,
        "route": flight,
        "safety": assess(document, out / TRACK_DIR),
        "wall_s": round(time.monotonic() - started, 3),
        **summarize(out / TRACK_DIR),
    }
    (out / SUMMARY_FILE).write_text(json.dumps(summary) + "\n", encoding="utf-8")
    return summary


def _configured(rest: dict[str, Any], scenario: Path) -> Sequence[Any]:
    """Return the scenario's spacecraft as bskforge configures them."""
    from bskforge.loader import validate_scenario

    return validate_scenario(rest, source=str(scenario)).spacecraft


def _check_known(route: Mapping[str, Any], sources: Mapping[str, Mapping[str, str]]) -> None:
    """Refuse corrections where the ground has no estimate to size them from."""
    for goal in route.get("goals") or []:
        if not isinstance(goal, Mapping) or not goal.get("corrections"):
            continue
        for name in (route.get("spacecraft"), goal.get("around")):
            if sources.get(str(name), {}).get("orbit", "truth") == "truth":
                raise PlanError(
                    f"corrections are sized from what the ground knows, and here that has no "
                    f"estimate of {name}'s orbit"
                )


def _weighed(
    corrections: Sequence[dict[str, Any]], flown: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Return the corrections with the ground's mass and thrust, less any due during a burn."""
    out = []
    for order in corrections:
        if order["role"] != "correction":
            burn = flown[order["maneuver"] - 1]
            out.append({**order, **{k: burn[k] for k in ("dv_N", "mass_kg", "thrust_scale")}})
            continue
        before = [m for m in flown if m["t"] < order["t"] - 1e-6]
        if any(m["t"] + m["duration_s"] + 1.0 > order["t"] for m in before):
            continue
        last = before[-1] if before else flown[0]
        spent = float(last["fuel_kg"] or 0.0) if before else 0.0
        numbers = {"mass_kg": last["mass_kg"] - spent, "thrust_scale": last["thrust_scale"]}
        out.append({**order, **numbers})
    return out


def _solve_route(
    route: Mapping[str, Any],
    scenario: Path,
    document: dict[str, Any],
    rest: dict[str, Any],
    snapshot: Snapshot,
    horizon_s: float,
    out: Path,
    beliefs: Mapping[str, Belief],
    close_joints: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return the maneuvers that fly ``route``, corrected on copies, and the route's record."""
    names = [v.name for v in snapshot.vehicles]
    wanted = parse_route(dict(route), names, snapshot.t, horizon_s)
    dynamics = float((rest.get("simulation") or {}).get("dt", {}).get("dynamics", 1.0))
    grid = max(1.0, dynamics)
    scratch = out / SOLVE_DIR

    def fly(
        maneuvers: list[dict[str, Any]], until: float
    ) -> tuple[np.ndarray, dict[str, np.ndarray]]:
        shutil.rmtree(scratch, ignore_errors=True)
        reach = min(horizon_s, until - snapshot.t + grid)
        fly_copy(
            scenario,
            rest,
            snapshot,
            reach,
            scratch,
            grid,
            maneuvers,
            beliefs,
            close_joints=close_joints,
        )
        rows = np.fromfile(scratch / ROWS_FILE, dtype="<f8")
        rows = rows.reshape(-1, LEADING + PER_SPACECRAFT * len(names))
        flown_names = json.loads((scratch / HEADER_FILE).read_text(encoding="utf-8"))["spacecraft"]
        firsts = {name: LEADING + PER_SPACECRAFT * k for k, name in enumerate(flown_names)}
        return rows[:, 0], {name: rows[:, k : k + 6] for name, k in firsts.items()}

    states = {v.name: np.array([*v.r_N, *v.v_N], dtype=float) for v in snapshot.vehicles}
    try:
        rules = Rules(
            document, wanted.spacecraft, {v.name: np.array(v.sigma_BN) for v in snapshot.vehicles}
        )
        gravity = Gravity.of(document)
        return solve(wanted, gravity, states, snapshot.t, horizon_s, grid, fly, rules)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def fly_copy(
    scenario: Path,
    rest: dict[str, Any],
    snapshot: Snapshot,
    horizon_s: float,
    track_dir: Path,
    sample_s: float,
    plan: list[dict[str, Any]],
    beliefs: Mapping[str, Belief],
    sized_by: Mapping[str, Belief] | None = None,
    close_joints: bool = False,
    corrections: Sequence[Mapping[str, Any]] = (),
    correct: Correct | None = None,
) -> tuple[list[Maneuver], list[dict[str, Any]]]:
    """Fly one copy into a track at ``track_dir``; return its maneuvers and what each delivered.

    ``correct`` sizes a route's ``corrections`` as each comes due; without it none is flown.

    ``rest`` is the scenario without orrery's sections. The vehicles have ``beliefs``' mass,
    thrust and Isp; their burns are sized by ``sized_by``'s, the same ones when it is None.
    """
    from Basilisk.utilities import macros
    from bskforge import ScenarioRunner
    from bskforge.loader import validate_scenario

    derived = derive(rest, snapshot, horizon_s)
    if close_joints:
        _close_joints(derived, snapshot.closed)
    config = validate_scenario(derived, source=f"{scenario} (copy)")
    built = ScenarioRunner(config).build()
    ctx = built.context
    known = sized_by if sized_by is not None else beliefs
    sizing: dict[str, dict[str, float]] = {}
    for name, numbers in beliefs.items():
        sizing[name] = {
            "mass_off_kg": float(ctx.bundles[name].sc.hub.mHub) * (known[name].mass - numbers.mass),
            "rating": known[name].thrust / numbers.thrust,
        }
        _believe(ctx.bundles[name], numbers)
    names = [c.name for c in config.spacecraft]
    index = {name: i for i, name in enumerate(names)}
    stations = list(config.ground_station)
    moon = ctx.planet_state_msgs.get("moon")
    step_s = max(float(sample_s), float(config.simulation.dt.dynamics))
    every = macros.sec2nano(step_s)
    recorders = Recorders(
        spacecraft=[ctx.bundles[name].sc.scStateOutMsg.recorder(every) for name in names],
        planet=ctx.rotating_planet_msg().recorder(every),
        sun=ctx.ensure_sun_msg().recorder(every),
        moon=moon.recorder(every) if moon is not None else None,
        access=[
            (s, index[vehicle], msg.recorder(every))
            for s, station in enumerate(stations)
            for (name, vehicle), msg in ctx.ground_access_msgs.items()
            if name == station.name and vehicle in index
        ],
    )
    for recorder in recorders.all():
        ctx.add_dyn(recorder)
    track = TrackRecorder(
        track_dir,
        header(
            scenario=scenario.stem,
            central_body=config.world.central_body.lower(),
            radius_m=float(ctx.central_body.radEquator),
            epoch=snapshot.epoch,
            dt_s=step_s,
            spacecraft=names,
            stations=[
                Station(s.name, s.lat, s.long, s.elevation, s.min_elevation) for s in stations
            ],
        ),
        recorders,
        snapshot.t,
    )
    maneuvers = parse(plan, names, snapshot.t, horizon_s)
    sized = {c["maneuver"]: c for c in corrections if c["role"] != "correction"}
    due = [(n, m, sized.get(n)) for n, m in enumerate(maneuvers, start=1)]
    if correct is not None:
        due += [
            (0, Maneuver(c["vehicle"], c["t"], [0.0] * 3, "inertial", maneuvers[0].method), c)
            for c in corrections
            if c["role"] == "correction"
        ]
        due.sort(key=lambda d: d[1].t)
    crafts = {c.name: c for c in config.spacecraft}
    burners = {
        name: _Burner(ctx, name, crafts[name], **sizing.get(name, {}))
        for name in dict.fromkeys(m.spacecraft for m in maneuvers)
    }
    dt = float(config.simulation.dt.dynamics)
    center = ctx.central_state_msg()
    ctx.sim.InitializeSimulation()
    elapsed = 0.0

    def advance(until: float) -> None:
        nonlocal elapsed
        while elapsed < until - 1e-9:
            elapsed = min(elapsed + CHUNK_S, until)
            ctx.sim.ConfigureStopTime(macros.sec2nano(elapsed))
            ctx.sim.ExecuteSimulation()
            track.tick()

    flown = []
    for n, maneuver, order in due:
        at = round((maneuver.t - snapshot.t) / dt) * dt
        if at < elapsed - 1e-9:
            raise PredictError(
                f"maneuver {n} at {_clock(maneuver.t)} is due before the burn before it ends "
                f"at {_clock(snapshot.t + elapsed)}"
            )
        advance(at)
        if correct is not None and order is not None:
            states = {name: _state(ctx.bundles[name].sc, center) for name in names}
            wanted = correct(order, states, maneuver.t)
            if wanted is None and not n:
                continue
            if wanted is not None:
                maneuver = replace(maneuver, dv_mps=wanted.tolist(), frame="inertial")
        burner = burners[maneuver.spacecraft]
        mass = burner.mass_kg()
        entry = _fly(maneuver, burner, center, ctx, dt, horizon_s, track)
        rating = known.get(maneuver.spacecraft, Belief()).thrust
        if n:
            flown.append({**entry, "mass_kg": mass, "thrust_scale": rating})
        elapsed = ctx.sim.TotalSim.CurrentNanos * 1e-9
    advance(horizon_s)
    track.close()
    for entry in flown:
        entry["t"] += snapshot.t
    return maneuvers, flown


def _fly(
    maneuver: Maneuver,
    burner: _Burner,
    center: Any,  # noqa: ANN401 - Basilisk message
    ctx: Any,  # noqa: ANN401 - bskforge context
    dt: float,
    horizon_s: float,
    track: TrackRecorder,
) -> dict[str, Any]:
    """Deliver one maneuver now; return what was flown, ``t`` in copy seconds."""
    from Basilisk.utilities import RigidBodyKinematics as rbk
    from Basilisk.utilities import macros

    start = ctx.sim.TotalSim.CurrentNanos * 1e-9
    r, v, sigma, accum0 = burner.state(center)
    dv_N = inertial_dv(maneuver, r, v)
    size = float(np.linalg.norm(dv_N))
    entry: dict[str, Any] = {
        "spacecraft": maneuver.spacecraft,
        "t": start,
        "method": maneuver.method,
        "planned_mps": size,
    }
    if maneuver.method == "impulse":
        arrives = burner.yields()
        burner.kick(dv_N * arrives)
        return {
            **entry,
            "dv_N": (dv_N * arrives).tolist(),
            "delivered_mps": size * arrives,
            "duration_s": 0.0,
            "fuel_kg": 0.0,
            "ended": "complete",
        }
    if burner.thruster is None:
        raise PredictError(f"{maneuver.spacecraft} has no thrusters for a {maneuver.method} burn")
    if burner.mounted:
        raise PredictError(f"{maneuver.spacecraft}'s thrusters sit on a mount; plan an impulse")
    C_BN = np.asarray(rbk.MRP2C(sigma))
    if maneuver.method == "point":
        axis_B = strongest_axis(burner.directions, burner.max_thrusts)
        C_held = turned_toward(C_BN, axis_B, dv_N)
    else:
        axis_B = None
        C_held = C_BN
        dv_N = C_held.T @ pushable(burner.directions, C_held @ dv_N)
        size = float(np.linalg.norm(dv_N))
    held = np.asarray(rbk.C2MRP(C_held)).ravel()
    fuel0 = burner.fuel_kg()
    peak = 0.0
    ended = "complete"
    now = start
    ordered_N = np.zeros(3)
    while True:
        # Steer on the impulse ordered so far, as a burn executive does; pulses under a
        # thruster's minimum on-time do not fire, and that is reported, not chased.
        left_N = dv_N - ordered_N
        if float(np.dot(left_N, dv_N)) <= size * size * BURN_TOLERANCE:
            break
        want_B = C_held @ left_N
        if axis_B is not None:
            push = float(np.dot(want_B, axis_B) / np.linalg.norm(axis_B))
            if push <= size * BURN_TOLERANCE:
                break
            want_B = axis_B * push / np.linalg.norm(axis_B)
        force, on_times = along(burner.directions, burner.max_thrusts, want_B, dt)
        if force <= 1e-9:
            if now == start:
                raise PredictError(
                    f"{maneuver.spacecraft}'s thrusters cannot push along maneuver at "
                    f"{_clock(start)} at its attitude; plan it as 'point'"
                )
            break
        if now - start >= MAX_BURN_S - 1e-9:
            ended = "limit"
            break
        if now + dt > horizon_s + 1e-9:
            ended = "window"
            break
        fuel = burner.fuel_kg()
        if fuel is not None and fuel <= 0.0:
            ended = "fuel"
            break
        peak = max(peak, force)
        step_mps = force * dt / burner.mass_kg()
        scale = min(1.0, float(np.linalg.norm(want_B)) / step_mps)
        burner.hold(held)
        burner.fire(on_times * scale, macros.sec2nano(now))
        thrust_B = (burner.directions * (burner.max_thrusts * on_times * scale / dt)[:, None]).sum(
            0
        )
        ordered_N += C_held.T @ thrust_B * dt / burner.mass_kg()
        now += dt
        ctx.sim.ConfigureStopTime(macros.sec2nano(now))
        ctx.sim.ExecuteSimulation()
    burner.hold(held)
    track.tick()
    accum = burner.state(center)[3] - accum0
    fuel1 = burner.fuel_kg()
    return {
        **entry,
        "dv_N": accum.tolist(),
        "delivered_mps": float(np.linalg.norm(accum)),
        "duration_s": round(now - start, 9),
        "thrust_n": peak,
        "fuel_kg": None if fuel0 is None or fuel1 is None else fuel0 - fuel1,
        "ended": ended,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Fly one prediction from a snapshot; print its summary path."""
    parser = argparse.ArgumentParser(
        prog="python -m sim.predict", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--scenario", type=Path, required=True, help="the run's scenario TOML")
    parser.add_argument("--state", type=Path, required=True, help="a snapshot's state.json")
    parser.add_argument("--horizon", type=float, required=True, help="seconds to look ahead")
    parser.add_argument("--out", type=Path, required=True, help="the prediction's directory")
    parser.add_argument("--sample", type=float, default=SAMPLE_S, help="seconds between track rows")
    parser.add_argument("--plan", type=Path, default=None, help="a plan.json of maneuvers")
    parser.add_argument(
        "--start",
        choices=STARTS,
        default="truth",
        help="the truth, or what the ground knows",
    )
    args = parser.parse_args(argv)
    snapshot = Snapshot.from_dict(json.loads(args.state.read_text(encoding="utf-8")))
    plan = json.loads(args.plan.read_text(encoding="utf-8")) if args.plan else {}
    try:
        summary = predict(
            args.scenario,
            snapshot,
            args.horizon,
            args.out,
            args.sample,
            plan=plan.get("maneuvers") or [],
            base=plan.get("base"),
            start=args.start,
            route=plan.get("route"),
        )
    except (PredictError, PlanError, OrbitError, ApproachError, KeepOutError) as exc:
        print(f"prediction refused: {exc}", file=sys.stderr)
        return 2
    print(
        f"predicted {summary['horizon_s']:.0f} s from t={snapshot.t:.1f} s in "
        f"{summary['wall_s']:.1f} s: {args.out / SUMMARY_FILE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
