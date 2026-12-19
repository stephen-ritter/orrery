"""Ground commands to module inputs: ``[[commands.<vehicle>]]`` sets end to end, short of cFS."""

from __future__ import annotations

import math
import struct
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from bskforge.loader import validate_scenario

import sim.forge_scenario as fz
from codegen import emit_module_cmd
from codegen.emit_plugin import reference_defs, rename
from control.plan import PlanError, plan_scenario
from sim import module_commands as mc
from sim.eds_link import ModuleCommand, decode_module_command, encode_module_command

REPO = Path(__file__).resolve().parents[1]
BODIES = REPO / "sim" / "scenarios" / "articulated_bodies.toml"


def _doc() -> dict[str, Any]:
    return tomllib.loads(BODIES.read_text(encoding="utf-8"))


def _with_sets(sets: str) -> dict[str, Any]:
    doc = _doc()
    doc["commands"] = tomllib.loads(sets).get("commands", {})
    return doc


def test_sets_name_motors_stages_and_slides_by_their_inputs() -> None:
    """Each set resolves its part's input message and lays out the values it takes."""
    layouts = {
        cset.name: [i.name for i in items] for cset, items in mc.vehicle_layouts(_doc(), "chief")
    }
    assert layouts == {
        "array_target": ["theta"],
        "gimbal_az_target": ["theta"],
        "gimbal_el_target": ["theta"],
        "boom_target": ["rho"],
    }, f"layouts {layouts}"


@pytest.mark.parametrize(
    ("sets", "message"),
    [
        (
            '[[commands.chief]]\nname = "x"\nmodule = "mast"\nmessage = "inMsg"\nfields = ["a"]',
            "array_motor",
        ),
        (
            '[[commands.chief]]\nname = "x"\nmodule = "array_motor"\nmessage = "nopeInMsg"\n'
            'fields = ["theta"]',
            "no input message",
        ),
        (
            '[[commands.chief]]\nname = "x"\nmodule = "array_motor"\n'
            'message = "hingedBodyStateReferenceInMsg"\nfields = ["omega"]',
            "no field 'omega'",
        ),
        (
            '[[commands.chief]]\nname = "x"\nmodule = "array_motor"\n'
            'message = "hingedBodyStateReferenceInMsg"\nfields = []',
            "fields",
        ),
        (
            '[[commands.deputy]]\nname = "x"\nmodule = "array_motor"\n'
            'message = "hingedBodyStateReferenceInMsg"\nfields = ["theta"]',
            "names no spacecraft",
        ),
    ],
)
def test_a_set_the_scenario_cannot_command_is_refused(sets: str, message: str) -> None:
    """A set naming no part, no input, no field or no vehicle is refused with the reason."""
    with pytest.raises(mc.CommandError, match=message):
        mc.vehicle_layouts(_with_sets(sets), "chief")


def test_more_sets_than_a_vehicle_holds_are_refused() -> None:
    """A vehicle takes at most MAX_SETS command sets."""
    one = (
        '[[commands.chief]]\nname = "s{n}"\nmodule = "array_motor"\n'
        'message = "hingedBodyStateReferenceInMsg"\nfields = ["theta"]\n'
    )
    sets = "".join(one.format(n=n) for n in range(mc.MAX_SETS + 1))
    with pytest.raises(mc.CommandError, match=f"{mc.MAX_SETS} fit"):
        mc.sections(_with_sets(sets))


def test_a_command_writes_its_fields_and_zeroes_the_rest() -> None:
    """A fresh payload takes the command's values in field order; other fields stay zero."""
    cset = mc.CommandSet(
        name="aim", module="m", message="spinningBodyRefInMsg", fields=["theta", "thetaDot"]
    )
    payload = mc.input_payload(
        "Basilisk.simulation.spinningBodyOneDOFStateEffector.SpinningBodyOneDOFStateEffector",
        "spinningBodyRefInMsg",
    )
    mc.fill(cset, payload, [0.25, -0.5])
    assert (payload.theta, payload.thetaDot) == (0.25, -0.5)
    with pytest.raises(mc.CommandError, match="takes 2 values, not 1"):
        mc.fill(cset, payload, [0.25])


def test_the_link_frame_round_trips_a_set_and_its_values() -> None:
    """``BSK_LINK/ModuleCommand`` carries the frame, the set id and the filled values only."""
    packed = bytes(encode_module_command(12.5, 125, 3, [0.1, -0.2]))
    assert len(packed) == 288, f"frame is {len(packed)} B"
    assert struct.unpack_from("<dQQQ", packed) == (12.5, 125, 3, 2)
    assert decode_module_command(packed) == ModuleCommand(12.5, 125, 3, (0.1, -0.2))


def _no_camera() -> dict[str, Any]:
    doc = _doc()
    for key in ("visualization", "camera", "store"):
        doc.pop(key, None)
    return doc


def test_the_world_takes_an_input_over_at_the_boundary_after_its_frame() -> None:
    """The scenario's reference drives the input until a command; then the commanded one does."""
    doc = _no_camera()
    config = validate_scenario(doc, str(BODIES))
    ctx = fz.ScenarioRunner(config).build().context
    (sc_cfg,) = config.spacecraft
    body = fz.ForgeBody(
        ctx,
        sc_cfg,
        seed=7,
        gyro_noise_sigma_rads=0.0,
        gyro_bias_rads=np.zeros(3),
        commands=mc.vehicle_sets(doc, "chief"),
    )
    assert body.has_module_commands
    ctx.sim.InitializeSimulation()
    gimbal = ctx.modules_by_tag["chief_gimbal"]

    clock = [0]

    def run_to(t: int) -> float:
        """Step one-second ticks to ``t``; return the gimbal azimuth [deg]."""
        for second in range(clock[0] + 1, t + 1):
            body.module_command_boundary()
            ctx.sim.ConfigureStopTime(int(second * 1e9))
            ctx.sim.ExecuteSimulation()
        clock[0] = t
        return math.degrees(gimbal.spinningBodyOutMsgs[0].read().theta)

    assert run_to(20) == pytest.approx(40.0, abs=0.5), "the scenario's reference no longer holds"
    body.apply_module_command(ModuleCommand(20.0, 20, 2, (math.radians(-20.0),)))
    body.apply_module_command(ModuleCommand(20.0, 20, 9, (1.0,)))
    assert run_to(40) == pytest.approx(-20.0, abs=0.5), "the commanded azimuth was not followed"
    log = body.module_command_log
    assert [e.get("set") for e in log] == ["gimbal_az_target", None], log
    assert "set 9 is not one of 4" in log[1]["refused"]


def _sat_cmd_defs() -> str:
    return rename(reference_defs(REPO / "cosmos_plugin")["sat_cmd"], "SAT_CHIEF", "SAT_CHIEF")


def test_cosmos_gets_one_command_per_set_in_place_of_the_generic_one() -> None:
    """Each set is ``MODULE_<SET>`` with its id and count fixed and its values named."""
    defs = emit_module_cmd.apply(_sat_cmd_defs(), "SAT_CHIEF", mc.vehicle_layouts(_doc(), "chief"))
    assert f"COMMAND SAT_CHIEF {emit_module_cmd.GENERIC} " not in defs
    block = defs.split("COMMAND SAT_CHIEF MODULE_BOOM_TARGET ")[1].split("\nCOMMAND ")[0]
    assert "APPEND_ID_PARAMETER SET_ID 8 UINT 4 4 4" in block, block
    assert "APPEND_PARAMETER VALUE_COUNT 8 UINT 1 1 1" in block, block
    assert "APPEND_PARAMETER RHO 64 FLOAT" in block and 'UNITS "m" "m"' in block, block
    assert "APPEND_PARAMETER UNFILLED 1984 BLOCK" in block, block


def test_a_vehicle_without_sets_keeps_the_generic_command() -> None:
    """No sets leaves the defs as they are."""
    defs = _sat_cmd_defs()
    assert emit_module_cmd.apply(defs, "SAT_CHIEF", []) == defs


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ("SetId = 5\nValueCount = 1\nValues = [0.1]", "SetId 5 is not one of the 4"),
        ("SetId = 1\nValueCount = 2\nValues = [0.1, 0.2]", "takes ValueCount = 1"),
    ],
)
def test_plan_refuses_an_uplink_of_a_set_the_vehicle_lacks(
    tmp_path: Path, args: str, message: str
) -> None:
    """An event sending a module command names a real set with its number of values."""
    text = BODIES.read_text(encoding="utf-8")
    first = "SetId = 1\nValueCount = 1\nValues = [0.7854]"
    assert first in text
    scenario = tmp_path / "articulated_bodies.toml"
    scenario.write_text(text.replace(first, args), encoding="utf-8")
    with pytest.raises(PlanError, match=message):
        plan_scenario(scenario)
