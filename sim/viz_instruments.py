"""Register thruster plumes with vizInterface so recordings show nozzle firing.

The effector's own ``thrusterOutMsgs`` hold the thrust at one instant, which misses a
pulse that ends between samples, so orrery owns one ``THROutputMsg`` per nozzle and
writes the achieved force from ``apply_burn``'s allocation.

vizInterface skips a message whose ``timeWritten`` it has already read and polls
on wall time, so each message is written exactly once per control tick with a
fresh stamp, carrying the previous tick's force (the same one-tick hold as torque).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, Sequence

import numpy as np

if TYPE_CHECKING:
    from Basilisk.architecture.messaging import THROutputMsg


class PlumeEffector(Protocol):
    """The part of a thruster effector that registration uses."""

    ModelTag: str
    r_PcP_P: Any  # cluster offset, used for plume placement


class PlumeTracker:
    """Per-nozzle plume messages for the viz stream, written once per tick.

    ``order`` stores the pending force; ``pump`` writes it (or zero) and clears it,
    so a burn stops being drawn one tick after it stops being commanded.
    """

    def __init__(
        self,
        msgs: list[THROutputMsg],
        umax_n: Sequence[float],
        dirs_B: Sequence[Sequence[float]],
    ) -> None:
        """Create the per-nozzle messages; umax/dirs describe the thrusters."""
        from Basilisk.architecture import messaging
        from Basilisk.utilities import macros

        self._messaging = messaging
        self._macros = macros
        self._msgs = msgs
        self._umax = [float(u) for u in umax_n]
        self._dirs = [np.asarray(d, dtype=float) for d in dirs_B]
        self._pending: list[float] | None = None

    def _write(self, t_s: float, forces_n: Sequence[float]) -> None:
        for msg, umax, d, force in zip(self._msgs, self._umax, self._dirs, forces_n, strict=True):
            p = self._messaging.THROutputMsgPayload()
            f = float(np.clip(force, 0.0, umax))
            p.thrustFactor = f / umax if umax > 0 else 0.0
            p.maxThrust = umax
            p.thrustForce = f
            fb = d * f
            p.thrustForce_B = [float(fb[0]), float(fb[1]), float(fb[2])]
            p.thrusterDirection = [float(x) for x in d]
            p.thrusterLocation = [0.0, 0.0, 0.0]
            p.thrustTorquePntB_B = [0.0, 0.0, 0.0]
            p.thrustBlowDownFactor = 1.0
            p.ispBlowDownFactor = 1.0
            msg.write(p, self._macros.sec2nano(t_s))

    def order(self, on_times_s: Sequence[float], dt_s: float) -> None:
        """Store each nozzle's force (on-time / tick * max thrust) until the next pump."""
        self._pending = [
            float(np.clip(float(on) / dt_s if dt_s > 0 else 0.0, 0.0, 1.0)) * u
            for on, u in zip(on_times_s, self._umax, strict=True)
        ]

    def pump(self, t_s: float) -> None:
        """Write the pending force, or zero, for this tick."""
        forces = self._pending if self._pending is not None else [0.0] * len(self._msgs)
        self._pending = None
        self._write(t_s, forces)

    def read_factors(self) -> list[float]:
        """Return each nozzle's last written duty (0..1)."""
        return [float(msg.read().thrustFactor) for msg in self._msgs]

    def read_forces(self) -> list[float]:
        """Return each nozzle's last written force [N]."""
        return [float(msg.read().thrustForce) for msg in self._msgs]


def register_plumes(
    ctx: object,
    sc_name: str,
    effector: PlumeEffector | None,
    dirs_B: Sequence[Sequence[float]],
    umax_n: Sequence[float],
) -> PlumeTracker | None:
    """Register this spacecraft's thruster plumes with vizInterface.

    Returns None when visualization is off or the vehicle has no thrusters.
    Must run after the bskforge builder and before ``InitializeSimulation``.
    """
    from Basilisk.architecture import messaging
    from Basilisk.simulation import vizInterface
    from Basilisk.utilities import vizSupport

    viz: Any = getattr(ctx, "viz", None)
    if viz is None or effector is None:
        return None
    sc_data = None
    for i in range(len(viz.scData)):
        if viz.scData[i].spacecraftName == sc_name:
            sc_data = viz.scData[i]
            break
    if sc_data is None:
        return None

    msgs = [messaging.THROutputMsg() for _ in dirs_B]
    subs = [msg.addSubscriber() for msg in msgs]
    clusters = []
    for _ in dirs_B:
        cluster = vizInterface.ThrClusterMap()
        cluster.thrTag = effector.ModelTag
        if sc_data.parentSpacecraftName != "":
            cluster.thrOffset = effector.r_PcP_P
        clusters.append(cluster)
    sc_data.thrInMsgs = messaging.THROutputMsgInMsgsVector(subs)
    sc_data.thrInfo = vizInterface.ThrClusterVector(clusters)
    vizSupport.setActuatorGuiSetting(viz, spacecraftName=sc_name, viewThrusterHUD=1)
    return PlumeTracker(msgs, umax_n, dirs_B)
