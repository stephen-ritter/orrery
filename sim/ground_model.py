"""What the ground believes about each spacecraft: the ``[ground_model]`` scenario section.

The scenario's own values are the truth the live world flies. This section states the 1-sigma
errors of the ground's knowledge of them; a prediction started from the estimate
(``sim/predict.py``) draws those errors, and nothing here reaches the live world.

    [ground_model]
    seed = 7
    mass = 0.02          # 1-sigma fractions
    thrust = 0.03
    isp = 0.02

    [ground_model.state.station]
    position_m = 10.0    # 1-sigma per axis
    velocity_mps = 0.01

    [ground_model.state.chaser]
    relative_to = "station"
    position_m = 0.05
    velocity_mps = 0.001
"""

from __future__ import annotations

import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError

#: The scenario section this module owns.
SECTION = "ground_model"
#: Draws are cut at this many sigmas, so a scale stays positive.
MAX_SIGMAS = 3.0


class GroundModelError(ValueError):
    """A ``[ground_model]`` section that cannot be used; the message says why."""


class StateError(BaseModel):
    """The error of the ground's orbit knowledge of one spacecraft, 1-sigma per axis.

    Attributes:
        position_m: Position error [m].
        velocity_mps: Velocity error [m/s].
        relative_to: The spacecraft this one's state is known relative to; its error adds.
    """

    model_config = ConfigDict(extra="forbid")

    position_m: float = Field(ge=0, allow_inf_nan=False)
    velocity_mps: float = Field(ge=0, allow_inf_nan=False)
    relative_to: str | None = None


class GroundModel(BaseModel):
    """The ``[ground_model]`` section.

    Attributes:
        seed: Seed of every draw; a run's draws repeat with it.
        mass: 1-sigma fraction of the hub's mass.
        thrust: 1-sigma fraction of the thrusters' rating, common to a vehicle's thrusters.
        isp: 1-sigma fraction of the specific impulse, common to a vehicle's thrusters.
        state: Orbit knowledge by spacecraft, in place of its GNSS receiver's fix.
    """

    model_config = ConfigDict(extra="forbid")

    seed: int = Field(default=0, ge=0)
    mass: float = Field(default=0.0, ge=0, le=0.3)
    thrust: float = Field(default=0.0, ge=0, le=0.3)
    isp: float = Field(default=0.0, ge=0, le=0.3)
    state: dict[str, StateError] = Field(default_factory=dict)


@dataclass(frozen=True)
class Belief:
    """The ground's numbers for one spacecraft, each as a multiple of the true value."""

    mass: float = 1.0
    thrust: float = 1.0
    isp: float = 1.0


@dataclass(frozen=True)
class Sensing:
    """The 1-sigma errors of one spacecraft's readings, zero for one it does not carry."""

    position_m: float = 0.0
    velocity_mps: float = 0.0
    attitude_rad: float = 0.0
    #: The spacecraft a relative navigation sensor places this one from; its error adds.
    relative_to: str | None = None


def sensing(spacecraft: Sequence[Any]) -> dict[str, Sensing]:
    """Return each configured spacecraft's sensor errors, by name."""
    out = {}
    for craft in spacecraft:
        found = Sensing()
        for sensor in craft.sensors or []:
            if sensor.type == "gpsReceiver":
                found = replace(
                    found, position_m=sensor.pos_sigma_m, velocity_mps=sensor.vel_sigma_m_s
                )
            elif sensor.type == "starTracker":
                found = replace(found, attitude_rad=sensor.white_noise or sensor.noise_sigma or 0.0)
        out[craft.name] = found
    return out


def section(doc: Mapping[str, Any]) -> GroundModel:
    """Return the document's ground model, one with no errors when it has no section."""
    try:
        model = GroundModel.model_validate(doc.get(SECTION, {}))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise GroundModelError(f"[{SECTION}] {where}: {first['msg']}") from None
    names = [str(craft.get("name")) for craft in doc.get("spacecraft", [])]
    for name, error in model.state.items():
        if name not in names:
            raise GroundModelError(
                f"[{SECTION}.state.{name}] names no spacecraft; this scenario has "
                f"{', '.join(names)}"
            )
        origin = error.relative_to
        if origin is None:
            continue
        if origin not in names or origin == name:
            raise GroundModelError(
                f"[{SECTION}.state.{name}] relative_to names another spacecraft, not {origin!r}"
            )
        if origin in model.state and model.state[origin].relative_to is not None:
            raise GroundModelError(
                f"[{SECTION}.state.{name}] is relative to {origin}, whose own state is relative"
            )
    return model


def _draws(count: int, *key: int) -> np.ndarray:
    normal = np.random.default_rng(key).standard_normal(count)
    return np.clip(normal, -MAX_SIGMAS, MAX_SIGMAS)


def belief(model: GroundModel, name: str) -> Belief:
    """Return the ground's numbers for ``name``, the same for every prediction of a scenario."""
    mass, thrust, isp = _draws(3, model.seed, zlib.crc32(name.encode()))
    return Belief(
        mass=float(1.0 + model.mass * mass),
        thrust=float(1.0 + model.thrust * thrust),
        isp=float(1.0 + model.isp * isp),
    )


def state_error(model: GroundModel, name: str, tick: int) -> tuple[np.ndarray, np.ndarray]:
    """Return the position [m] and velocity [m/s] error of ``name``'s stated state at ``tick``."""
    stated = model.state[name]
    draws = _draws(6, model.seed, zlib.crc32(name.encode()), tick)
    return stated.position_m * draws[:3], stated.velocity_mps * draws[3:]
