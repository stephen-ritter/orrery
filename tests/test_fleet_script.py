"""The yard's own door (`scripts/fleet.sh`), read as the contract it advertises.

These are the rules a passing flight cannot show on its own: what a door refuses
before it raises anything, what it lands before it tears anything down, and which
process the container's stop signal reaches. `tests/test_flight_receipt.py`
grades the evidence; this file grades the sequence that lands it.
"""

from __future__ import annotations

from sim.parts import REPO

DOOR = REPO / "scripts" / "fleet.sh"


def _body(text: str, start: str, stop: str) -> str:
    """One function's text, so a rule is read against the door it governs."""
    at = text.index(start)
    return text[at : text.index(stop, at)]


def test_the_door_lands_evidence_before_it_teardowns() -> None:
    """`run` cannot tear down first: the frame store lives inside the world container."""
    door = DOOR.read_text(encoding="utf-8")
    run = _body(door, "scenario_run() {", 'command="${1:-}"')
    assert "scenario_wait" in run and "fleet_down" in run
    assert run.index("scenario_wait") < run.index("fleet_down"), "teardown beats the copy"
    wait = _body(door, "scenario_wait() {", "scenario_run() {")
    assert "sim/flight_receipt" in wait, "wait no longer lands a receipt"


def test_a_perpetual_flight_is_not_asked_to_end_itself() -> None:
    """`run` waits for an end that DURATION=inf never sends, so it refuses that mode."""
    door = DOOR.read_text(encoding="utf-8")
    run = _body(door, "scenario_run() {", "\n}\n")
    assert '"$DURATION" = inf' in run and "exit 2" in run


def test_every_door_that_raises_craft_passes_the_provenance_gate() -> None:
    """`run` raises craft too: it may not fly a binary that `up` would refuse."""
    door = DOOR.read_text(encoding="utf-8")
    up_case = _body(door, "    up)\n", "    down)\n")
    assert "firmware.sh" not in up_case, "a gate inside one case label is a gate `run` walks past"
    up = _body(door, "scenario_up() {", "\n    scenario_facts\n")
    assert "firmware_gate" in up, "the raising door no longer asks what this tree built"


def test_a_teardown_restores_the_plane_the_swept_tree_describes() -> None:
    """The stamp counts the applist fragment as an input, so sweeping it moves the tree."""
    door = DOOR.read_text(encoding="utf-8")
    down = _body(door, "fleet_down() {", "scenario_status() {")
    assert 'scripts/mission_build.sh" install' in down, (
        "a swept tree left with a scenario-cut plane"
    )
    assert down.index("emit_applist --sweep-all") < down.index('scripts/mission_build.sh" install')
    assert 'inc/orrery_store.h" ]' not in down, "a build re-lands the header: it can be no trigger"


def test_the_stop_reaches_the_core_it_signals() -> None:
    """The craft's command execs, so the container's signal lands on the core itself."""
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert compose.count("&& exec ./container-start") == 2, "every craft service execs its core"
    core = REPO / "cfs_mission/mission/orrery_defs/cpu1/container-start"
    started = core.read_text(encoding="utf-8").rstrip()
    assert started.endswith("exec ./core-cpu1"), started[-40:]
    generated = (REPO / "codegen" / "compose_fleet.py").read_text(encoding="utf-8")
    assert "&& exec ./container-start" in generated, "a generated bird must stop the same way"
