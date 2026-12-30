"""Every scenario flies on SPICE ephemerides, and orrery refuses one that does not.

Kernels are not in the repository, so these tests read declarations only and never build a
simulation.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from sim.scenario_events import load_document
from sim.world_policy import world_problems

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"

#: Every flown scenario, the repository's and the pack examples'.
FLOWN = sorted([*SCENARIOS.glob("*.toml"), *(REPO / "examples").glob("**/scenario*.toml")])

# Gravity bodies of each scenario.
KERNELS_BODIES = {
    "approach.toml": ["earth", "moon", "sun"],
    "articulated_bodies.toml": ["earth", "sun"],
    "burn.toml": ["earth", "moon", "sun"],
    "camera_downlink.toml": ["earth", "moon", "sun"],
    "camera_ops.toml": ["earth", "moon", "sun"],
    "camera_record.toml": ["earth", "moon", "sun"],
    "camera_snap.toml": ["earth", "moon", "sun"],
    "chief.toml": ["earth", "moon", "sun"],
    "chief_contact.toml": ["earth", "moon", "sun"],
    "contact_window.toml": ["earth", "moon", "sun"],
    "detumble_forge.toml": ["earth", "moon", "sun"],
    "docking.toml": ["earth", "moon", "sun"],
    "drill_approach_sensor.toml": ["earth", "moon", "sun"],
    "drill_approach_thruster.toml": ["earth", "moon", "sun"],
    "drill_docking_latches.toml": ["earth", "moon", "sun"],
    "drill_docking_sensor.toml": ["earth", "moon", "sun"],
    "downlink_probe.toml": ["earth", "moon", "sun"],
    "fault_protection_overspeed.toml": ["earth", "moon", "sun"],
    "formation_camera.toml": ["earth", "moon", "sun"],
    "fuel.toml": ["earth", "moon", "sun"],
    "hinge_probe.toml": ["earth", "moon", "sun"],
    "hohmann.toml": ["earth", "moon", "sun"],
    "lesson_crosslink_relay.toml": ["earth", "moon", "sun"],
    "lesson_detumble.toml": ["earth", "sun"],
    "lesson_health_safety.toml": ["earth", "sun"],
    "lesson_lunar_delay.toml": ["earth", "sun"],
    "lesson_memory_upset.toml": ["earth", "sun"],
    "lesson_payload_ops.toml": ["earth", "sun"],
    "lesson_power.toml": ["earth", "sun"],
    "lesson_propulsion.toml": ["earth", "sun"],
    "lesson_wheel_failure.toml": ["earth", "moon", "sun"],
    "lesson_wheel_failure_pyramid.toml": ["earth", "moon", "sun"],
    "lunar_pair.toml": ["earth", "moon", "sun"],
    "lunar_speed.toml": ["earth", "moon", "sun"],
    "module_telemetry.toml": ["earth", "sun"],
    "momentum_unload.toml": ["earth", "sun"],
    "momentum_unload_drag.toml": ["earth", "sun"],
    "pair_cam.toml": ["earth", "moon", "sun"],
    "pair_ops.toml": ["earth", "moon", "sun"],
    "power_link_drill.toml": ["earth", "sun"],
    "rendezvous.toml": ["earth", "moon", "sun"],
    "sat_train.toml": ["earth", "moon", "sun"],
    "subsecond.toml": ["earth", "moon", "sun"],
    "thermal_probe.toml": ["earth", "moon", "sun"],
    "two_cameras.toml": ["earth", "moon", "sun"],
}

#: The smallest ``[world]`` orrery flies.
WORLD = {
    "central_body": "earth",
    "epoch": "2026-03-20 12:00:00.0 TDB",
    "spice": {"enabled": True},
    "gravities": [{"name": "earth", "central": True}, {"name": "sun"}],
}


@pytest.mark.parametrize("path", FLOWN, ids=lambda p: str(p.relative_to(REPO)))
def test_every_scenario_takes_the_sun_from_the_kernels(path: Path) -> None:
    """Each scenario enables SPICE, sets an epoch, lists the Sun and fixes no Sun of its own."""
    assert world_problems(load_document(path)) == []


def test_each_scenario_names_its_gravity_bodies() -> None:
    """The scenarios and their gravity bodies match `KERNELS_BODIES`."""
    declared = {
        p.name: [str(g.get("name")) for g in tomllib.loads(p.read_text())["world"]["gravities"]]
        for p in sorted(SCENARIOS.glob("*.toml"))
    }
    assert declared == KERNELS_BODIES


def test_the_smallest_kernels_world_passes() -> None:
    """SPICE, an epoch, the central body and the Sun are enough."""
    assert world_problems({"world": WORLD}) == []
    assert world_problems({"world": {**WORLD, "central_body": "sun", "gravities": [
        {"name": "sun", "central": True}]}}) == []  # fmt: skip


@pytest.mark.parametrize(
    ("change", "path", "says"),
    [
        ({"sun": {"position": [1.496e11, 0.0, 0.0]}}, ["world", "sun"], "fixes the Sun"),
        ({"spice": {"enabled": False}}, ["world"], "lacks [world.spice] enabled = true"),
        ({"epoch": None}, ["world"], "lacks an epoch"),
        ({"gravities": [{"name": "sun"}]}, ["world", "gravities"], "the central body 'earth'"),
        ({"gravities": [{"name": "earth", "central": True}]}, ["world", "gravities"], '"sun"'),
    ],
)
def test_a_world_off_the_kernels_is_refused_where_it_goes_wrong(
    change: dict, path: list[str], says: str
) -> None:
    """Each missing piece is named at its section."""
    world = {k: v for k, v in {**WORLD, **change}.items() if v is not None}
    problems = world_problems({"world": world})
    assert [p for p, m in problems if says in m] == [path], problems


def test_a_scenario_with_no_world_is_refused() -> None:
    """A scenario that says nothing of its world flies on no date, so it is refused."""
    problems = world_problems({})
    assert {tuple(p) for p, _ in problems} == {("world",), ("world", "gravities")}, problems


def test_plan_and_console_refuse_a_fixed_sun(tmp_path: Path) -> None:
    """The plan refuses a fixed-Sun scenario; the console marks the line."""
    from console.validation import validate_text
    from control.plan import PlanError, plan_scenario

    text = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    fixed = text.replace(
        "[world.spice]\nenabled = true\n", "[world.sun]\nposition = [1.0, 0.0, 0.0]\n"
    )
    assert fixed != text
    path = tmp_path / "fixed_sun.toml"
    path.write_text(fixed, encoding="utf-8")
    with pytest.raises(PlanError, match=r"\[world.sun\] fixes the Sun in place"):
        plan_scenario(path)
    report = validate_text(fixed, stem="fixed_sun", scratch=tmp_path)
    errors = [d for d in report.diagnostics if d.severity == "error" and d.source == "orrery"]
    assert {tuple(d.path or ()) for d in errors} == {("world", "sun"), ("world",)}, errors
    assert all(d.line is not None for d in errors), errors


def test_plan_and_console_refuse_an_orbit_from_a_file(tmp_path: Path) -> None:
    """An omm orbit names a file the run would not carry; the console marks its line."""
    from console.validation import validate_text
    from control.plan import PlanError, plan_scenario

    doc = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    start = doc.index("[spacecraft.orbit]")
    end = doc.index("\n[", doc.index("\n[spacecraft.orbit.", start) + 1)
    text = doc[:start] + '[spacecraft.orbit]\ntype = "omm"\nfile = "iss.json"\n' + doc[end:]
    path = tmp_path / "from_file.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PlanError, match="a run carries only the scenario"):
        plan_scenario(path)
    report = validate_text(text, stem="from_file", scratch=tmp_path)
    errors = [d for d in report.diagnostics if d.severity == "error" and d.source == "orrery"]
    assert [tuple(d.path or ()) for d in errors] == [("spacecraft", 0, "orbit")], errors
    assert all(d.line is not None for d in errors), errors


def test_the_consoles_blank_scenario_flies_on_the_kernels() -> None:
    """A scenario made from the console's blank template passes the rule as made."""
    from console.scenarios import BLANK_TEMPLATE

    assert world_problems(tomllib.loads(BLANK_TEMPLATE.format(title="t"))) == []
