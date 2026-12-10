"""The clock-origin knob shifts wire timecodes only; physics stays raw.

Seeding the world ~30 days in makes a 30-day ATS tag ~100 ticks away; the knob
must never touch the simulation, which integrates from zero.
"""

from __future__ import annotations

from types import SimpleNamespace

from sim.lockstep import LockstepRig
from sim.parts import REPO

FORGE_SRC = (REPO / "sim/forge_scenario.py").read_text(encoding="utf-8")
LOCKSTEP_SRC = (REPO / "sim/lockstep.py").read_text(encoding="utf-8")


def test_the_clock_origin_labels_the_wire_never_the_plant() -> None:
    """The origin belongs in LockstepRig.sim_time_s, never in ForgeBody.

    LockstepRig.sim_time_s is what the link feeds the craft (MET included);
    ForgeBody reads raw CurrentNanos to stamp burn messages and cam deadlines,
    so a label leaking there would change the physics the timecodes describe.
    """
    rig = object.__new__(LockstepRig)  # the property's math, no Basilisk needed
    rig.sim = SimpleNamespace(TotalSim=SimpleNamespace(CurrentNanos=5_000_000_000))
    rig.time_origin_s = 0.0
    assert rig.sim_time_s == 5.0, "the default origin must move NOTHING (digest safety)"
    rig.time_origin_s = 2_591_900.0
    assert rig.sim_time_s == 2_591_905.0, "the offset must land whole on the label"

    body = FORGE_SRC[FORGE_SRC.index("class ForgeBody") : FORGE_SRC.index("class ForgeScenario")]
    assert "self._sim.TotalSim.CurrentNanos * 1e-9" in body, (
        "the plant's raw clock read moved: "
        "burn stamps and cam deadlines are PLANT-internal - keep them off the label"
    )
    assert "time_origin" not in body and "clock_offset" not in body, (
        "the clock origin leaked into ForgeBody: physics would read its own label"
    )

    pace = LOCKSTEP_SRC
    assert "(self.sim_time_s - self.time_origin_s) / wall" in pace, (
        "pace divides LABEL by wall-clock: an offset world would report millions "
        "of sim-seconds achieved on the first tick"
    )
    # inside run_to: every comparison below mixes a label with raw nanos if
    # the offset is dropped: the run never stops, and pace sleeps for months.
    assert "macros.sec2nano(sim_time_s - self.time_origin_s)" in LOCKSTEP_SRC, (
        "the run_to horizon compares a LABEL against raw CurrentNanos: an "
        "offset world never reaches its stop line"
    )
    assert "(self.sim_time_s - self.time_origin_s) / self.pace_rate" in LOCKSTEP_SRC, (
        "the pacer sleeps on the LABEL: origin+1 s is a 30-day time.sleep "
        "(the measured failure of months flight one)"
    )
