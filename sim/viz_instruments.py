"""VIZ INSTRUMENTS: teach the recorder what the craft actually carries.

bskforge's visualization phase hands the previous renderer the vehicles and the wheels,
and nothing else (build/viz.py:68-84 passes scList, rwEffectorList and
the model keys - no thrusters). Every other instrument must be
registered by whoever owns it: the camera phase is the precedent
(build/camera.py:68 registers every ``[[camera]]`` on the same handle
with ``addCamMsgToModule``), and this module is that same move for the
nozzles.

Flight 4's tape (2026-12-03) indicted the gap by absence: across all
34,800 recorded frames, NO value moved during either burn window.
Subscribing the effector's own ``thrusterOutMsgs`` (the move
``_handleSubComponents`` would make, vizSupport.py:1513-1531) was tried
first and PROVED INSUFFICIENT by the same method: the registration
landed - 6 subscribers, 6 cluster maps - and the spike tape STILL
showed nothing moving under the burn, because ``ThrusterDynamicEffector``
simply never writes those per-nozzle messages on this yard's
on-time-commanded path. A module reading an unwritten message writes
nothing. The cure is therefore not a subscription but a LEDGER: the
yard owns per-nozzle ``THROutputMsg``s and writes the force it actually
achieved, one write per tick, from ``apply_burn``'s own allocation -
the same "achieved, not asked" law the fuel and impulse ledgers keep.

The TICK LAW is dictated by the reader, not chosen by us, and both
halves were MEASURED against the C++ (vizInterface.cpp:345-353) and the
bytes of two instrumented tapes:

* the reader thread SKIPS any message whose ``timeWritten`` equals the
  stamp it already consumed ("dataFresh" is set only on a NEW tag). A
  first version of this ledger zeroed at the measure beat and rewrote
  the duty at the gate with the SAME tick stamp - and the flight tape
  froze at zero: the second write was, to the reader, the same write.
  One tick, ONE write, ONE fresh stamp.
* the reader consumes messages on a WALL-CLOCK round (~10 Hz real),
  not on sim steps: a value that exists only between two beats of that
  clock may never be seen. So the ledger writes ONCE per control tick,
  at the measure beat, the value the GATE of the PREVIOUS tick ordered
  - the identical one-tick hold the torque path runs by
  (``run_to``'s fire-then-command docstring, sim/lockstep.py). What
  the player sees is exactly the tick that was flown, one frame late;
  a burn that stops being commanded dies on the next pump, apply-once
  physics preserved.

What the previous renderer plots: ``currentThrust`` is the payload's ``thrustForce``
in newtons (vizInterface.cpp:1011) - so plume brightness scales with
force over maxThrust, honest hardware units end to end.

What stays honest: whether the previous renderer's FILE PLAYBACK paints plumes on the
states is the player's question - bench bytes and the owner's eyes are
the court of record, not documentation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, Sequence

import numpy as np

if TYPE_CHECKING:
    from Basilisk.architecture.messaging import THROutputMsg


class PlumeEffector(Protocol):
    """The slice of ``ThrusterDynamicEffector`` registration touches."""

    ModelTag: str
    r_PcP_P: Any  # cluster offset, carried to the player for placement


class PlumeLedger:
    """Per-nozzle plume states on the viz stream: ONE write per tick.

    ``order`` records what a burn frame just bought (forces in N, not a
    stamp); ``pump`` - run on every measure beat, the tick's single
    write - puts the pending force (or honest zero) on the wire under a
    FRESH tick stamp. Pending is consumed by the pump, so a burn that
    stops being commanded stops being drawn one tick later, the same
    apply-once life-support the effector and the torque hold obey.
    """

    def __init__(
        self,
        msgs: list[THROutputMsg],
        umax_n: Sequence[float],
        dirs_B: Sequence[Sequence[float]],
    ) -> None:
        """Own the per-nozzle messages; umax/dirs describe the hardware."""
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
            p = self._messaging.THROutputMsgPayload()  # ty: ignore[not-callable]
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
        """A burn frame bought this tick: hold its duty until the pump.

        Duty achieved = each nozzle's on-time over the tick, priced in
        newtons; nothing reaches the wire here - a tick carries exactly
        one write, and the measure beat owns its stamp.
        """
        self._pending = [
            float(np.clip(float(on) / dt_s if dt_s > 0 else 0.0, 0.0, 1.0)) * u
            for on, u in zip(on_times_s, self._umax, strict=True)
        ]

    def pump(self, t_s: float) -> None:
        """The tick's single write: pending force, or honest silence."""
        forces = self._pending if self._pending is not None else [0.0] * len(self._msgs)
        self._pending = None
        self._write(t_s, forces)

    def read_factors(self) -> list[float]:
        """Witness access: each nozzle's latest written duty (0..1)."""
        return [float(msg.read().thrustFactor) for msg in self._msgs]

    def read_forces(self) -> list[float]:
        """Witness access: each nozzle's latest written force [N]."""
        return [float(msg.read().thrustForce) for msg in self._msgs]


def register_plumes(
    ctx: object,
    sc_name: str,
    effector: PlumeEffector | None,
    dirs_B: Sequence[Sequence[float]],
    umax_n: Sequence[float],
) -> PlumeLedger | None:
    """Give this craft's nozzles a voice on the recorder's stream.

    A ledger when the world can record and the vehicle has nozzles; the
    honest ``None`` of two lawful absences otherwise - a world with no
    visualization at all (nothing to register with), or a vehicle with
    no thrusters (the station deputy: no tank, no nozzle, no plume).

    The subscriber list points at the yard's OWN message objects, not
    the effector's unwritten ones; the ledger that writes them is the
    only honest source of "this nozzle was open this tick". Runs after
    the bskforge builder and before sim init: ``scData`` is plain data
    until ``InitializeSimulation`` reads it, which is the whole reason
    this is registration and not a patch.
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
    return PlumeLedger(msgs, umax_n, dirs_B)
