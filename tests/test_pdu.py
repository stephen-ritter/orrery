"""The simulated PDU: switched loads stop drawing and working, the cutoff, heaters, faults."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from codegen.emit_startup import load_apps, select_apps
from codegen.emit_tables import vehicle_header
from sim import forge_scenario as fz
from sim.eds_link import (
    DipoleCommand,
    PduCommand,
    _lib,
    available,
    decode_pdu_command,
    encode_pdu_command,
    entry,
)
from sim.faults import catalogue, catalogue_json
from sim.fsw_tables import SETPOINTS, SHED, scenario_defaults
from sim.parts import load_registry
from sim.pdu import Pdu, PduError, check_scenario, load, sections

SCENARIOS = Path(__file__).resolve().parents[1] / "sim" / "scenarios"
LESSON = SCENARIOS / "lesson_power.toml"
DETUMBLE = SCENARIOS / "lesson_detumble.toml"
NEEDS_EDS = pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS DB")
#: The lesson's orbit is in Earth's shadow from about t = 110 s.
IN_ECLIPSE_S = 200.0


def _doc() -> dict[str, Any]:
    return tomllib.loads(LESSON.read_text(encoding="utf-8"))


def _pdu_state(body: Any) -> dict[str, Any]:  # noqa: ANN401 - ForgeBody
    obj = entry("BSK_LINK/PduState")(_lib().PackedObject(body.pdu_state_bytes(0.0, 0)))
    return {
        name: obj[name]()
        for name in ("OnMask", "TrippedMask", "Undervoltage", "CutoffTrips", "NetPowerW", "SocFrac")
    }


def _command(world: fz.ForgeScenario, switch: str, on: bool, frame: int | None = None) -> None:
    slot = load(LESSON)["chief"].index(switch) + 1
    stamp = world.frame if frame is None else frame
    world.body.apply_pdu_command(PduCommand(world.sim_time_s, stamp, slot, int(on), 1))


@pytest.fixture
def world() -> fz.ForgeScenario:
    """The power lesson's vehicle, stepped without flight software."""
    return fz.ForgeScenario(LESSON, lockstep=False)


# ---- the scenario section -------------------------------------------------------------


def test_the_lesson_pdu_names_only_what_the_vehicle_has() -> None:
    """lesson_power's [pdu.chief] parses and every device, node and gauge it names exists."""
    pdus = load(LESSON)
    assert pdus["chief"].names == ["obc", "radio", "wheels", "torquers", "payload", "bat_heater"]
    assert check_scenario(_doc()) == []


@pytest.mark.parametrize(
    ("switch", "why"),
    [
        ({"name": "obc", "kind": "housekeeping"}, "housekeeping is essential"),
        ({"name": "x", "kind": "load"}, "names its `device`"),
        (
            {
                "name": "x",
                "kind": "load",
                "device": "d",
                "essential": True,
                "shed_priority": 1,
                "shed_below": 0.2,
            },
            "never shed",
        ),
        ({"name": "x", "kind": "heater", "device": "d"}, "a heater names"),
        (
            {
                "name": "x",
                "kind": "load",
                "device": "d",
                "shed_priority": 1,
                "shed_below": 0.4,
                "restore_above": 0.3,
            },
            "must exceed",
        ),
    ],
)
def test_a_switch_that_cannot_work_is_refused(switch: dict[str, Any], why: str) -> None:
    """Each inconsistent switch is refused with the rule it breaks."""
    doc = {"spacecraft": [{"name": "chief"}], "pdu": {"chief": {"switch": [switch]}}}
    with pytest.raises(PduError, match=why):
        sections(doc)


def test_a_switch_naming_a_missing_device_is_a_problem() -> None:
    """A device the power section does not declare is reported, not flown."""
    doc = _doc()
    doc["pdu"]["chief"]["switch"][4]["device"] = "laser"
    assert check_scenario(doc) == [
        "chief switch 'payload': no device 'laser' in [[spacecraft.power.loads.devices]]"
    ]


def test_the_bus_voltage_follows_the_charge_between_its_limits() -> None:
    """Empty is bus_voltage_empty_v, full bus_voltage_full_v, linear between."""
    pdu = Pdu.model_validate(
        {"switch": [{"name": "obc", "kind": "housekeeping", "essential": True}]}
    )
    assert pdu.bus_voltage(0.0) == 6.0
    assert pdu.bus_voltage(1.0) == 8.4
    assert pdu.bus_voltage(0.5) == pytest.approx(7.2)


# ---- tables, apps and the generated header --------------------------------------------


def test_eps_and_thermal_tables_take_the_pdu_section() -> None:
    """EPS.Shed carries each switch's priority and thresholds; THERMAL.Setpoints the heater."""
    values = scenario_defaults(LESSON, "chief")
    shed = values[SHED.name]
    assert shed["ShedPriority"] == [0, 0, 0, 2, 1, 0, 0, 0]
    assert shed["ShedBelowSoc"] == [0.0, 0.0, 0.0, 0.08, 0.3, 0.0, 0.0, 0.0]
    assert shed["RestoreAboveSoc"] == [0.0, 0.0, 0.0, 0.3, 0.6, 0.0, 0.0, 0.0]
    assert shed["CutoffRestore"] == 0, "cutoff recovery stays with the ground by default"
    assert values[SETPOINTS.name] == {
        "LowC": [0.0, 0.0, 0.0, 0.0],
        "HighC": [8.0, 0.0, 0.0, 0.0],
        "Switch": [6, 0, 0, 0],
        "GaugeId": [1, 0, 0, 0],
        "Control": [1, 0, 0, 0],
    }


def test_cutoff_restore_sets_the_eps_table_option(tmp_path: Path) -> None:
    """``cutoff_restore = true`` sets EPS.Shed CutoffRestore; a value past 1 is refused."""
    path = tmp_path / "restore.toml"
    text = LESSON.read_text(encoding="utf-8")
    path.write_text(
        text.replace("shed_enable = true", "shed_enable = false\ncutoff_restore = true"),
        encoding="utf-8",
    )
    shed = scenario_defaults(path, "chief")[SHED.name]
    assert (shed["ShedEnable"], shed["CutoffRestore"]) == (0, 1), shed
    assert SHED.problems({**SHED.defaults(), "CutoffRestore": 2}), "CutoffRestore takes 0 or 1"


def test_a_restore_at_or_under_its_shed_threshold_is_refused() -> None:
    """The ground check holds the cross-field rule the EPS validator holds."""
    values = SHED.defaults()
    values["ShedPriority"] = [1, 0, 0, 0, 0, 0, 0, 0]
    values["ShedBelowSoc"] = [0.4, 0, 0, 0, 0, 0, 0, 0]
    values["RestoreAboveSoc"] = [0.3, 0, 0, 0, 0, 0, 0, 0]
    assert SHED.problems(values) == ["RestoreAboveSoc[0]: 0.3 must exceed ShedBelowSoc 0.4"]


def test_only_a_vehicle_with_a_pdu_runs_eps_and_thermal() -> None:
    """lesson_power boots eps and thermal; lesson_detumble boots neither."""
    apps, parts = load_apps(), load_registry()
    power = [row.name for row in select_apps(apps, parts, LESSON, "chief")]
    detumble = [row.name for row in select_apps(apps, parts, DETUMBLE, "chief")]
    assert {"eps", "thermal"} <= set(power)
    assert power.index("eps") < power.index("thermal")
    assert not {"eps", "thermal"} & set(detumble)


def test_the_header_names_the_switches_and_marks_the_essential_ones() -> None:
    """orrery_tables.h holds the switch names, the essential mask and the computer's switch."""
    header = vehicle_header(LESSON, "chief")
    assert '#define ORRERY_EPS_SWITCH_NAMES {"obc", "radio", "wheels", "torquers", ' in header
    assert "#define ORRERY_EPS_ESSENTIAL_MASK 0x03u" in header
    assert "#define ORRERY_EPS_HEATER_MASK 0x20u" in header
    assert "#define ORRERY_EPS_COMPUTER_SWITCH 1u" in header


def test_the_fault_catalogue_offers_the_array_and_every_switch() -> None:
    """An instructor can degrade the array and stick any switch."""
    from bskforge import load_scenario

    config = load_scenario(LESSON)
    found = catalogue_json(catalogue(list(config.spacecraft), load(LESSON)))["chief"]
    faults = {c["name"]: {f["fault"] for f in c["faults"]} for c in found}
    assert "degrade" in faults["array"]
    assert faults["payload"] == {"stuck", "stuck_on"}


# ---- the wire --------------------------------------------------------------------------


@NEEDS_EDS
def test_a_pdu_command_round_trips() -> None:
    """encode/decode keeps the frame stamp, slot, state and source."""
    body = bytes(encode_pdu_command(12.0, 12, 5, 0, 2))
    assert len(body) == 40
    assert decode_pdu_command(body) == PduCommand(12.0, 12, 5, 0, 2)


# ---- the physics -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("switch", "why"),
    [
        ({"name": "a", "kind": "load", "device": "x", "module": "y"}, "in place of"),
        ({"name": "a", "kind": "camera", "module": "y"}, "in place of"),
    ],
)
def test_a_module_sits_on_a_load_switch_alone(switch: dict[str, Any], why: str) -> None:
    """A switch carries a device or a module, and only a load switch a module."""
    doc = {"spacecraft": [{"name": "chief"}], "pdu": {"chief": {"switch": [switch]}}}
    with pytest.raises(PduError, match=why):
        sections(doc)


def test_a_module_the_battery_does_not_feed_is_a_problem() -> None:
    """The switch needs the module among the loads."""
    doc = _doc()
    switch = doc["pdu"]["chief"]["switch"][4]
    switch["module"] = "scanner"
    del switch["device"]
    (problem,) = check_scenario(doc)
    assert "modules does not list 'scanner'" in problem


@NEEDS_EDS
def test_a_switch_tells_a_module_to_turn_itself_off(tmp_path: Path) -> None:
    """Basilisk's status message carries the switch; the module drops its own draw."""
    text = LESSON.read_text(encoding="utf-8")
    for old, new in (
        ('kind = "load"\ndevice = "payload"', 'kind = "load"\nmodule = "scanner"'),
        ("[spacecraft.power.loads]\n", '[spacecraft.power.loads]\nmodules = ["scanner"]\n'),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    path = tmp_path / "module_power.toml"
    sink = "Basilisk.simulation.simplePowerSink.SimplePowerSink"
    path.write_text(
        f'{text}\n[[spacecraft.modules]]\nmodule = "{sink}"\nname = "scanner"\n'
        "\n[spacecraft.modules.settings]\nnodePowerOut = -20.0\n",
        encoding="utf-8",
    )
    world = fz.ForgeScenario(path, lockstep=False)
    world.run_to(5.0)
    before = _pdu_state(world.body)["NetPowerW"]
    for on, change in ((False, 20.0), (True, 0.0)):
        _command(world, "payload", on=on)
        world.run_to(world.sim_time_s + 3.0)
        net = _pdu_state(world.body)["NetPowerW"]
        assert net - before == pytest.approx(change, abs=0.5), on


@NEEDS_EDS
def test_opening_a_load_stops_its_draw(world: fz.ForgeScenario) -> None:
    """Opening the 20 W payload raises the battery's net power by 20 W."""
    world.run_to(5.0)
    before = _pdu_state(world.body)["NetPowerW"]
    _command(world, "payload", on=False)
    world.run_to(world.sim_time_s + 2.0)
    after = _pdu_state(world.body)
    assert after["NetPowerW"] - before == pytest.approx(20.0, abs=0.5)
    assert not after["OnMask"] & (1 << 4)


def test_a_command_applies_at_the_boundary_after_its_frame(world: fz.ForgeScenario) -> None:
    """A command stamped one frame ahead waits one more tick than one stamped now."""
    world.run_to(3.0)
    _command(world, "payload", on=False, frame=world.frame + 1)
    world.run_to(world.sim_time_s + 1.0)
    assert world.body.switch_states()["payload"]
    world.run_to(world.sim_time_s + 1.0)
    assert not world.body.switch_states()["payload"]


def test_open_torquers_apply_no_dipole(world: fz.ForgeScenario) -> None:
    """With the torquers switch open a dipole frame applies nothing."""
    body = world.body
    _command(world, "torquers", on=False)
    world.run_to(world.sim_time_s + 1.0)
    body.apply_dipoles(DipoleCommand(world.sim_time_s, world.frame, (0.5, 0.5, 0.5)))
    world.run_to(world.sim_time_s + 1.0)
    assert body.torquer_dipoles == [0.0, 0.0, 0.0]


def test_unpowered_wheels_spin_down_without_a_kick(world: fz.ForgeScenario) -> None:
    """With the wheels switch open every wheel slows toward rest and none is kicked."""
    world.run_to(20.0)
    before = np.abs(np.asarray(world.body.wheel_speeds))
    _command(world, "wheels", on=False)
    world.run_to(world.sim_time_s + 5.0)
    after = np.abs(np.asarray(world.body.wheel_speeds))
    assert before.max() > 1.0, f"wheels barely turning before the switch: {before}"
    assert np.all(after <= before + 0.05), f"a wheel sped up: {before} -> {after}"
    assert after.max() < 0.1, f"wheels still turning after 5 s unpowered: {after}"


def test_the_flight_computer_switch_never_opens(world: fz.ForgeScenario) -> None:
    """OFF to the housekeeping switch is refused and counted."""
    _command(world, "obc", on=False)
    world.run_to(world.sim_time_s + 2.0)
    assert world.body.switch_states()["obc"]
    assert world.body.pdu_stats["refused"] == 1


def test_a_heater_warms_its_zone() -> None:
    """In eclipse the battery warms with the heater on and cools with it off."""
    temps: dict[bool, float] = {}
    for on in (False, True):
        world = fz.ForgeScenario(LESSON, lockstep=False)
        world.run_to(IN_ECLIPSE_S)
        _command(world, "bat_heater", on=on)
        start = world.body.zone_temperatures()["bat_zone"]
        world.run_to(IN_ECLIPSE_S + 120.0)
        temps[on] = world.body.zone_temperatures()["bat_zone"] - start
    assert temps[False] < 0.0, f"the battery should cool in shadow, changed {temps[False]:+.2f} C"
    assert temps[True] - temps[False] > 2.0, f"the heater added only {temps}"


def _nearly_empty(tmp_path: Path) -> Path:
    """The lesson started in the middle of the shadow with 216 J in the battery."""
    text = LESSON.read_text(encoding="utf-8")
    edited = (
        text.replace("initial_fraction = 0.65", "initial_fraction = 0.002")
        .replace("position = [1780157.4, -4125499.8, -5207150.5]", "position = [6.878e6, 0.0, 0.0]")
        .replace("velocity = [7359.97, 1224.61, 1545.69]", "velocity = [0.0, 4731.6, 5972.2]")
    )
    assert edited.count("0.002") == 1 and "6.878e6" in edited
    path = tmp_path / "lesson_power_empty.toml"
    path.write_text(edited, encoding="utf-8")
    return path


def _brownout(scenario: Path) -> tuple[int, float, dict[str, bool]]:
    """Fly until the cutoff trips; return the trip frame, time and switch positions."""
    world = fz.ForgeScenario(scenario, lockstep=False)
    while not world.body.undervoltage and world.sim_time_s < 60.0:
        world.run_to(world.sim_time_s + 1.0)
    return world.frame, world.sim_time_s, world.body.switch_states()


def test_an_empty_battery_trips_the_cutoff_the_same_way_every_time(tmp_path: Path) -> None:
    """The cutoff opens every non-essential switch on the same frame in two runs."""
    scenario = _nearly_empty(tmp_path)
    first, second = _brownout(scenario), _brownout(scenario)
    assert first == second
    frame, _t, switches = first
    assert 3 < frame < 60, f"216 J at 33 W should last about 7 s, tripped at frame {frame}"
    assert switches == {
        "obc": True,
        "radio": True,
        "wheels": False,
        "torquers": False,
        "payload": False,
        "bat_heater": False,
    }


def test_the_cutoff_refuses_to_close_a_non_essential_load(tmp_path: Path) -> None:
    """While the cutoff holds, ON to the payload is refused."""
    world = fz.ForgeScenario(_nearly_empty(tmp_path), lockstep=False)
    world.run_to(20.0)
    assert world.body.undervoltage
    _command(world, "payload", on=True)
    world.run_to(world.sim_time_s + 2.0)
    assert not world.body.switch_states()["payload"]
    assert world.body.pdu_stats["refused"] == 1


def test_a_stuck_on_switch_closes_and_ignores_off(world: fz.ForgeScenario) -> None:
    """stuck_on closes the heater at once and OFF leaves it closed."""
    world.body.inject_fault("bat_heater", "stuck_on")
    assert world.body.switch_states()["bat_heater"]
    _command(world, "bat_heater", on=False)
    world.run_to(world.sim_time_s + 2.0)
    assert world.body.switch_states()["bat_heater"]


@NEEDS_EDS
def test_a_degraded_array_gives_less_power(world: fz.ForgeScenario) -> None:
    """Degrading the array to half its output lowers the net power by about half the array."""
    world.run_to(5.0)
    before = _pdu_state(world.body)["NetPowerW"]
    world.body.inject_fault("array", "degrade", 0.5)
    world.run_to(world.sim_time_s + 2.0)
    after = _pdu_state(world.body)["NetPowerW"]
    assert before - after == pytest.approx(23.0, abs=2.0)


def test_closing_the_camera_switch_restores_the_commanded_shutter() -> None:
    """An open camera switch closes the shutter; closing the switch reopens it as commanded."""
    from types import SimpleNamespace

    from sim.forge_scenario.body import ForgeBody

    module = SimpleNamespace(cameraIsOn=1)
    body = object.__new__(ForgeBody)
    body._pdu = SimpleNamespace(switch=[SimpleNamespace(kind="camera")])  # ty: ignore[invalid-assignment]
    body._switch_nodes = [[]]
    body._switch_told = {}
    body._cameras = [(1, module, None, None, None, None, None)]
    body._heater_zone = {}
    body._cam_shutter = {1: 1}
    body._apply_wheel_power = lambda: None
    for on, commanded, shutter in ((False, 1, 0), (True, 1, 1), (True, 0, 0)):
        body._switch_on = [on]
        body._cam_shutter[1] = commanded
        body._push_switches()
        assert module.cameraIsOn == shutter, (on, commanded, module.cameraIsOn)
