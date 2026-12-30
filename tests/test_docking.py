"""Docking: a joint's switch as module telemetry and commands, and the docking scenario flown."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from Basilisk.architecture import messaging
from bskforge.loader import validate_scenario

import sim.forge_scenario as fz
from codegen import emit_module_cmd
from codegen.emit_plugin import reference_defs, rename
from sim import module_commands as mc
from sim import module_telemetry as mt
from sim.eds_link import ModuleCommand

REPO = Path(__file__).resolve().parents[1]
DOCKING = REPO / "sim" / "scenarios" / "docking.toml"


def _doc() -> dict[str, Any]:
    return tomllib.loads(DOCKING.read_text(encoding="utf-8"))


def _unrendered(tmp_path: Path) -> Path:
    """A copy without ``no_display``, which makes initialization wait for a renderer."""
    text = DOCKING.read_text(encoding="utf-8")
    assert "no_display = true\n" in text, "docking.toml no longer sets no_display"
    path = tmp_path / "docking.toml"
    path.write_text(text.replace("no_display = true\n", ""), encoding="utf-8")
    return path


def test_a_joint_is_named_by_its_joint_name_on_either_vehicle() -> None:
    """Both vehicles of a joint reach its switch; a vehicle outside it does not."""
    doc = _doc()
    for vehicle in ("station", "chaser"):
        assert mt.module_entry(doc, vehicle, "dock") == ("dock_switch", mt.JOINT_SWITCH)
    doc["constraints"][0]["parent"] = "elsewhere"
    with pytest.raises(mt.TelemetryError, match="sensor of station"):
        mt.module_entry(doc, "station", "dock")


def test_the_stand_in_switch_has_the_built_switch_messages() -> None:
    """The layout class reads and writes the message types bskforge's switch does."""
    config = validate_scenario(_doc(), str(DOCKING))
    built = fz.ScenarioRunner(config).build().context.modules_by_tag["dock_switch"]
    stand_in = mt.JointSwitchMessages()
    for name in ("statusInMsg", "statusOutMsg", "loadOutMsg", "peakLoadOutMsg"):
        assert type(getattr(stand_in, name)) is type(getattr(built, name)), (
            f"{name}: stand-in {type(getattr(stand_in, name)).__name__}, "
            f"built {type(getattr(built, name)).__name__}"
        )


def test_the_joint_sets_lay_out_its_status_and_loads() -> None:
    """dock_status carries deviceStatus, the load sets nine values; dock_command takes one."""
    doc = _doc()
    tlm = {t.name: [i.name for i in items] for t, items in mt.vehicle_layouts(doc, "chaser")}
    cmd = {c.name: [i.name for i in items] for c, items in mc.vehicle_layouts(doc, "chaser")}
    loads = [f"{field}[{i}]" for field in ("Fc_N", "L1_B1", "L2_B2") for i in range(3)]
    assert tlm == {
        "dock_status": ["deviceStatus"],
        "dock_load": loads,
        "dock_peak_load": loads,
        "rel_nav": [f"{field}[{i}]" for field in ("r_DC_H", "v_DC_H") for i in range(3)],
        "rel_nav_status": ["deviceStatus"],
    }, f"telemetry layouts {tlm}"
    assert cmd == {"dock_command": ["deviceStatus"]}, f"command layouts {cmd}"


def test_cosmos_gets_the_dock_command() -> None:
    """The chaser's plugin carries MODULE_DOCK_COMMAND with one DEVICESTATUS value."""
    defs = rename(reference_defs(REPO / "cosmos_plugin")["sat_cmd"], "SAT_CHIEF", "SAT_CHASER")
    defs = emit_module_cmd.apply(defs, "SAT_CHASER", mc.vehicle_layouts(_doc(), "chaser"))
    block = defs.split("COMMAND SAT_CHASER MODULE_DOCK_COMMAND ")[1].split("\nCOMMAND ")[0]
    assert "APPEND_PARAMETER DEVICESTATUS 64 FLOAT" in block, block


def test_an_integer_field_takes_only_whole_numbers() -> None:
    """A whole number is written as an integer; 0.5 is refused with the field named."""
    cset = mc.vehicle_sets(_doc(), "chaser")[0]
    payload = messaging.DeviceStatusMsgPayload()
    mc.fill(cset, payload, [1.0])
    assert payload.deviceStatus == 1, f"deviceStatus {payload.deviceStatus}"
    with pytest.raises(mc.CommandError, match=r"'deviceStatus' takes a whole number, not 0\.5"):
        mc.fill(cset, messaging.DeviceStatusMsgPayload(), [0.5])


def test_a_dock_approach_owns_the_nozzles_it_fires(tmp_path: Path) -> None:
    """On pulses the approach flies the nozzles, and the ground can take and return them."""
    world = fz.ForgeFleet(_unrendered(tmp_path), lockstep=False)
    try:
        station, chaser = world.bodies
        onboard = fz.AUTHORITY_ONBOARD
        assert chaser.authority == {"wheels": onboard, "nozzles": onboard}, chaser.authority
        assert station.authority == {"wheels": onboard}, station.authority
        world.run_to(100.0)
        for owner in (fz.AUTHORITY_GROUND, onboard):
            result = world.request_authority("chaser", "nozzles", owner)
            assert result == "granted", f"nozzles to {owner}: {result}"
    finally:
        world.close()


def test_an_ideal_dock_approach_leaves_the_nozzles_to_the_ground(tmp_path: Path) -> None:
    """Under ideal authority the approach applies its own force; the ground burns."""
    path = _unrendered(tmp_path)
    text = path.read_text().replace('sensor = "lidar"\n', "")
    path.write_text(text.replace('authority = "pulses"', 'authority = "ideal"'))
    world = fz.ForgeFleet(path, lockstep=False)
    try:
        chaser = world.bodies[1]
        assert chaser.authority["nozzles"] == fz.AUTHORITY_GROUND, chaser.authority
    finally:
        world.close()


def test_the_approach_coasts_on_a_curve_and_burns_its_tank(tmp_path: Path) -> None:
    """Between the first burn and the stop the path bows off the straight line, nozzles at rest."""
    world = fz.ForgeFleet(_unrendered(tmp_path), lockstep=False)
    station, chaser = world.bodies
    plumes = chaser._plumes
    assert plumes is not None, "the nozzles draw no plumes"

    def fuel_kg() -> float:
        left = chaser.fuel_remaining_kg()
        assert left is not None, "the chaser has no tank"
        return left

    def above_m() -> float:
        """The chaser's height over the station."""
        there = np.asarray(station.truth().r_bn_n)
        here = np.asarray(chaser.truth().r_bn_n)
        return float((here - there) @ there / np.linalg.norm(there))

    try:
        world.run_to(16.0)
        chaser.truth()
        assert max(plumes.read_forces()) > 1.0, "the first burn draws no plume"
        world.run_to(60.0)
        lit = fuel_kg()
        chaser.truth()
        assert max(plumes.read_forces()) == 0.0, "a coasting chaser draws a plume"
        world.run_to(170.0)
        assert above_m() < -3.0, f"the transfer runs straight: {above_m():.2f} m"
        world.run_to(300.0)
        assert lit - fuel_kg() < 0.002, "the coast burned too much"
        world.run_to(360.0)
        assert abs(above_m()) < 1.0, f"the standoff is {above_m():.2f} m off the axis"
        assert lit - fuel_kg() > 0.01, "the stop burned no fuel"
    finally:
        world.close()


def test_the_chaser_docks_undocks_on_command_and_docks_again(tmp_path: Path) -> None:
    """Captured by 700 s; free after the ground's 0; captured again after its 1."""
    world = fz.ForgeFleet(_unrendered(tmp_path), lockstep=False)
    station, chaser = world.bodies
    status, load, peak = (message for _, message in chaser._telemetry[:3])

    def docked_at(t: float) -> int:
        world.run_to(t)
        return int(status.read().deviceStatus)

    def force(message: Any) -> float:  # noqa: ANN401 - a SWIG message
        return float(np.linalg.norm(message.read().Fc_N))

    def separation() -> float:
        return float(np.linalg.norm(np.subtract(chaser.truth().r_bn_n, station.truth().r_bn_n)))

    try:
        assert docked_at(100.0) == 0, "docked before the approach"
        assert force(peak) == 0.0, "an open joint reports a peak load"
        assert docked_at(700.0) == 1, "not captured by 700 s"
        assert separation() == pytest.approx(2.0, abs=0.01), "the hulls do not meet"
        captured_n = force(peak)
        assert captured_n > 100.0 * force(load), "the peak does not outlast the capture"
        chaser.apply_module_command(ModuleCommand(700.0, world.frame, 1, (0.0,)))
        assert docked_at(720.0) == 0, "the ground's 0 did not undock"
        assert force(load) == 0.0, "the open joint pulls"
        assert force(peak) == captured_n, "the release changed the peak"
        world.run_to(840.0)
        assert separation() == pytest.approx(12.0, abs=0.5), "the chaser did not back out to 10 m"
        assert docked_at(845.0) == 0, "recaptured while disarmed"
        chaser.apply_module_command(ModuleCommand(845.0, world.frame, 1, (1.0,)))
        assert docked_at(1170.0) == 1, "not captured again after re-arming"
    finally:
        world.close()
