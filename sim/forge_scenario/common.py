"""Shared constants, the scenario error and effector task ordering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from bskforge.build.bodies import part_classes

DEFAULT_SCENARIO = Path(__file__).parent.parent / "scenarios" / "detumble_forge.toml"

#: Standard gravity for mdot = F / (Isp * g0), matching Basilisk's conversion.
G0 = 9.80665

# bskforge puts domain models on dynamicsTask at priority -1 and recorders at 100;
# 0 runs the effector ahead of the spacecraft.
EFFECTOR_TASK_PRIORITY = 0
DYNAMICS_TASK = "dynamicsTask"


class ForgeError(RuntimeError):
    """The scenario TOML asks for something the orrery lockstep simulation cannot build."""


def restore_effector_order(sim: Any, ext_ft: Any) -> None:  # noqa: ANN401 - SWIG types
    """Move an effector ahead of the spacecraft so the spacecraft reads this tick's output.

    Call after ``ScenarioRunner.build()`` and before ``InitializeSimulation``:
    Basilisk sorts models by priority only on insertion, so the effector is removed
    and re-inserted at ``EFFECTOR_TASK_PRIORITY``, leaving one registration.
    """
    for task in sim.TaskList:
        if task.Name == DYNAMICS_TASK:
            models = task.TaskData.TaskModels
            tag = ext_ft.ModelTag
            slots = [i for i, pair in enumerate(models) if pair.ModelPtr.ModelTag == tag]
            if not slots:
                raise ForgeError(f"{tag} is not on {DYNAMICS_TASK}")
            for i in reversed(slots):
                del models[i]
            task.TaskData.AddNewObject(ext_ft, EFFECTOR_TASK_PRIORITY)
            return
    raise ForgeError(f"no {DYNAMICS_TASK} in the built sim")


class VehicleBase:
    """State every part of ``ForgeBody`` shares; ``ForgeBody.__init__`` sets it."""

    name: str
    bundle: Any
    control_period_s: float
    _sim: Any
    _state_sub: Any

    @property
    def sim_time_s(self) -> float:
        """Current simulation time in seconds."""
        return self._sim.TotalSim.CurrentNanos * 1e-9

    def sensed(self, component: str | None, raw: np.ndarray) -> np.ndarray | None:
        """Return a sensor's reading after its faults, or None while it drops out."""
        raise NotImplementedError

    def thruster_overrides(self, on_times: np.ndarray) -> np.ndarray:
        """Return per-thruster on-times with stuck thrusters forced on or off."""
        raise NotImplementedError

    def powered(self, kind: str) -> bool:
        """Whether the PDU switch of ``kind`` is closed; True without one."""
        raise NotImplementedError

    def powered_shutter(self, camera: Any) -> int:  # noqa: ANN401 - camera tuple
        """The shutter a powered camera takes: open for pending snapshots, else as commanded."""
        raise NotImplementedError

    def _set(self, slot: int, on: bool, why: str) -> None:
        """Move one PDU switch and log it."""
        raise NotImplementedError

    def _push_switches(self) -> None:
        """Write every PDU switch's position into the modules it governs."""
        raise NotImplementedError

    def _apply_wheel_power(self) -> None:
        """Re-apply every wheel's state when the wheels switch has moved."""
        raise NotImplementedError


def module_tag(
    config: Any,  # noqa: ANN401 - bskforge ScenarioConfig
    sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
    module: str,
) -> str:
    """The ModelTag of the module a telemetry or command set of ``sc_cfg``'s vehicle names."""
    ranging = {s.name for s in sc_cfg.sensors if s.type == "relativeNav"}
    if module in {m.name for m in sc_cfg.modules} | set(part_classes(sc_cfg)) | ranging:
        return f"{sc_cfg.name}_{module}"
    if any(j.name == module and sc_cfg.name in (j.parent, j.child) for j in config.constraints):
        return f"{module}_switch"
    return module
