"""The yard's own door (`scripts/fleet.sh`), read as the contract it advertises.

These are the rules a passing flight cannot show on its own: which process the
container's stop signal reaches, what a door refuses before it raises anything,
and what it lands before it tears anything down.
"""

from __future__ import annotations

from sim.parts import REPO


def test_the_stop_reaches_the_core_it_signals() -> None:
    """The craft's command execs, so the container's signal lands on the core itself."""
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert compose.count("&& exec ./container-start") == 2, "every craft service execs its core"
    core = REPO / "cfs_mission/mission/orrery_defs/cpu1/container-start"
    started = core.read_text(encoding="utf-8").rstrip()
    assert started.endswith("exec ./core-cpu1"), started[-40:]
    generated = (REPO / "codegen" / "compose_fleet.py").read_text(encoding="utf-8")
    assert "&& exec ./container-start" in generated, "a generated bird must stop the same way"
