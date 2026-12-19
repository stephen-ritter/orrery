"""``[[telemetry.<vehicle>]]`` sets: parsing, layouts, frames, COSMOS packets, grading, debrief."""

from __future__ import annotations

import struct
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from bskforge import load_scenario

import sim.forge_scenario as fz
from codegen import emit_module_tlm
from codegen.emit_plugin import reference_defs, rename
from control.plan import PlanError, plan_scenario
from sim import module_telemetry as mt
from sim.debrief import limit_entries, module_series, vehicle_limits
from sim.objectives import LimitObjective, parse
from sim.parts import declared_id_masks, frame_rows, load_registry

REPO = Path(__file__).resolve().parents[1]
SCENARIO = REPO / "sim" / "scenarios" / "module_telemetry.toml"
SIMPLE_NAV = "Basilisk.simulation.simpleNav.SimpleNav"


def _doc(sets: str, modules: str = "") -> dict[str, Any]:
    text = (
        '[[spacecraft]]\nname = "chief"\n'
        + (modules or f'[[spacecraft.modules]]\nmodule = "{SIMPLE_NAV}"\nname = "nav"\n')
        + sets
    )
    return tomllib.loads(text)


def test_a_set_resolves_its_module_and_lists_its_items() -> None:
    """A set on a vehicle's own module flattens each array field into indexed items."""
    doc = _doc(
        '[[telemetry.chief]]\nname = "att"\nmodule = "nav"\nmessage = "attOutMsg"\n'
        'fields = ["omega_BN_B", "timeTag"]\n'
    )
    ((_, items),) = mt.vehicle_layouts(doc, "chief")
    assert mt.module_entry(doc, "chief", "nav") == ("chief_nav", SIMPLE_NAV)
    assert [i.name for i in items] == ["omega_BN_B[0]", "omega_BN_B[1]", "omega_BN_B[2]", "timeTag"]
    assert [i.cosmos for i in items][-1] == "TIMETAG", f"items {items}"


def test_a_set_without_fields_carries_every_numeric_field() -> None:
    """An empty field list takes the payload's numeric fields in name order."""
    doc = _doc('[[telemetry.chief]]\nname = "orbit"\nmodule = "nav"\nmessage = "transOutMsg"\n')
    ((_, items),) = mt.vehicle_layouts(doc, "chief")
    fields = list(dict.fromkeys(i.field for i in items))
    assert fields == ["r_BN_N", "timeTag", "v_BN_N", "vehAccumDV"], f"fields {fields}"


@pytest.mark.parametrize(
    ("sets", "message"),
    [
        (
            '[[telemetry.deputy]]\nname = "a"\nmodule = "nav"\nmessage = "attOutMsg"\n',
            "no spacecraft",
        ),
        ('[[telemetry.chief]]\nname = "a"\nmodule = "gnc"\nmessage = "attOutMsg"\n', "'gnc'"),
        (
            '[[telemetry.chief]]\nname = "a"\nmodule = "nav"\nmessage = "attOutMsg"\n'
            '[[telemetry.chief]]\nname = "a"\nmodule = "nav"\nmessage = "transOutMsg"\n',
            "repeat",
        ),
        (
            '[[telemetry.chief]]\nname = "a"\nmodule = "nav"\nmessage = "attOutMsg"\n'
            'fields = ["sigma_BN"]\nlimits = { sigma_BN = [1.0, 0.5, 0.6, 2.0] }\n',
            "must not decrease",
        ),
        (
            '[[telemetry.chief]]\nname = "a"\nmodule = "nav"\nmessage = "attOutMsg"\n'
            'fields = ["sigma_BN"]\nunits = { omega_BN_B = "rad/s" }\n',
            "does not carry",
        ),
    ],
)
def test_a_set_the_scenario_cannot_carry_is_refused(sets: str, message: str) -> None:
    """Unknown vehicles and modules, repeated names and stray limits or units are refused."""
    with pytest.raises(mt.TelemetryError, match=message):
        mt.sections(_doc(sets))


def test_a_field_the_payload_lacks_is_refused() -> None:
    """A field name the message payload does not have names the payload's numeric fields."""
    doc = _doc(
        '[[telemetry.chief]]\nname = "a"\nmodule = "nav"\nmessage = "attOutMsg"\n'
        'fields = ["omega"]\n'
    )
    with pytest.raises(mt.TelemetryError, match=r"no field 'omega'.*omega_BN_B"):
        mt.vehicle_layouts(doc, "chief")


def test_more_values_than_a_frame_holds_are_refused() -> None:
    """A set whose fields flatten past MAX_VALUES does not fit one frame."""

    class Wide:
        big = [0.0] * (mt.MAX_VALUES + 1)

    tset = mt.TelemetrySet(name="w", module="m", message="o", fields=["big"])
    with pytest.raises(mt.TelemetryError, match=f"one frame holds {mt.MAX_VALUES}"):
        mt.read_values(tset, Wide())


def test_the_registry_row_matches_the_wire_capacity() -> None:
    """module_telemetry is a frame row with a set-id instance field and 32 value slots."""
    row = next(p for p in frame_rows(load_registry()) if p.name == mt.PART)
    assert row.instance_field == "SetId"
    assert row.wire_sizes == {"BSK_LINK_MAX_MODULE_VALUES": mt.MAX_VALUES}
    assert row.container_bytes == struct.calcsize(f"<dQQQ{mt.MAX_VALUES}d")


def test_set_ids_count_into_the_rows_manifest_slot() -> None:
    """A row without hardware types takes its declared ids by row name."""
    rows = frame_rows(load_registry())
    masks = declared_id_masks({mt.PART: {1, 2}}, rows=rows)
    slot = [r.name for r in rows if r.instance_field].index(mt.PART)
    assert masks[slot] == 0b11, f"masks {masks}"


def test_the_world_streams_one_frame_per_set_from_the_live_module() -> None:
    """The built vehicle packs each set's values in field order, zero-padded, with its id."""
    config = load_scenario(SCENARIO)
    ctx = fz.ScenarioRunner(config).build().context
    (sc_cfg,) = config.spacecraft
    body = fz.ForgeBody(
        ctx,
        sc_cfg,
        seed=7,
        gyro_noise_sigma_rads=0.0,
        gyro_bias_rads=np.zeros(3),
        telemetry=mt.load(SCENARIO)["chief"],
    )
    assert body.has_module_telemetry
    assert body.telemetry_set_ids == {1, 2}
    frames = body.module_telemetry_bytes(3.0, 3)
    assert [len(f) for f in frames] == [288, 288], f"frame sizes {[len(f) for f in frames]}"
    sim_time, frame, set_id, count, *values = struct.unpack("<dQQQ32d", frames[1])
    assert (sim_time, frame, set_id, count) == (3.0, 3, 2, 6)
    assert values[count:] == [0.0] * (32 - count), "unfilled slots carry values"
    sample = body.module_sample()
    assert sample is not None
    assert set(sample) == {"nav_att", "nav_orbit"}
    assert list(sample["nav_att"]) == ["omega_BN_B", "sigma_BN", "vehSunPntBdy"]


def _sat_defs() -> str:
    return rename(reference_defs()["sat_tlm"], "SAT_CHIEF", "SAT_CHIEF")


def test_cosmos_gets_one_packet_per_set_in_place_of_the_generic_one() -> None:
    """Each set's packet is identified by MsgId and set id and names its values."""
    doc = tomllib.loads(SCENARIO.read_text(encoding="utf-8"))
    defs = emit_module_tlm.apply(_sat_defs(), "SAT_CHIEF", mt.vehicle_layouts(doc, "chief"))
    assert emit_module_tlm.GENERIC not in defs
    packet = defs.split("TELEMETRY SAT_CHIEF MODULE_NAV_ATT ")[1].split("\nTELEMETRY ")[0]
    assert "APPEND_ID_ITEM SET_ID 64 UINT 1 " in packet
    assert "APPEND_ITEM OMEGA_BN_B_2 64 FLOAT" in packet
    assert "LIMITS DEFAULT 1 ENABLED -0.05 -0.02 0.02 0.05" in packet
    assert f"APPEND_ITEM UNFILLED {(32 - 9) * 64} BLOCK" in packet
    assert "MODULE_NAV_ORBIT" in defs


def test_a_vehicle_without_sets_keeps_the_generic_packet() -> None:
    """With no sets the defs are left as generated."""
    defs = _sat_defs()
    assert emit_module_tlm.apply(defs, "SAT_CHIEF", []) == defs


def _rows(rates: list[list[float]]) -> list[dict[str, Any]]:
    return [{"modules": {"nav_att": {"omega_BN_B": w, "sigma_BN": [0.0, 0.0, 0.0]}}} for w in rates]


def test_an_item_reads_an_element_or_the_norm_of_an_array() -> None:
    """``set.field[i]`` reads one element; ``set.field`` of an array reads its norm."""
    (row,) = _rows([[3.0, 4.0, 0.0]])
    assert mt.sampled_value(row, "nav_att.omega_BN_B[1]") == 4.0
    assert mt.sampled_value(row, "nav_att.omega_BN_B") == 5.0
    assert mt.sampled_value(row, "other.omega_BN_B") is None
    assert mt.sampled_value({"modules": None}, "nav_att.omega_BN_B") is None


def test_a_module_value_objective_names_an_item() -> None:
    """``item`` goes with quantity module_value, and only with it."""
    good = {
        "id": "rate",
        "description": "d",
        "kind": "limit",
        "quantity": "module_value",
        "item": "nav_att.omega_BN_B[0]",
        "at_most": 0.1,
    }
    (objective,) = parse([good])
    assert isinstance(objective, LimitObjective)
    assert objective.item == "nav_att.omega_BN_B[0]"
    with pytest.raises(ValueError, match="`item` goes with quantity module_value"):
        parse([{**good, "item": None}])
    with pytest.raises(ValueError, match="`item` goes with quantity module_value"):
        parse([{**good, "quantity": "rate_dps"}])


def test_plan_refuses_an_objective_on_an_item_no_set_carries(tmp_path: Path) -> None:
    """The plan names the objective whose item misses every set."""
    text = SCENARIO.read_text(encoding="utf-8").replace(
        'item = "nav_att.omega_BN_B[0]"', 'item = "nav_att.omega_BN_B[3]"'
    )
    path = tmp_path / "bad.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PlanError, match=r"'hold-x'.*no element 3"):
        plan_scenario(path)


def test_debrief_plots_each_set_and_marks_its_limit_crossings() -> None:
    """Module series carry every element; an element past a set limit makes a timeline entry."""
    doc = tomllib.loads(SCENARIO.read_text(encoding="utf-8"))
    rows = _rows([[0.0, 0.0, 0.0], [0.0, 0.03, 0.0], [0.0, 0.0, 0.0]])
    sets = mt.vehicle_sets(doc, "chief")
    series = module_series(rows, sets[:1])
    assert series["nav_att"]["items"]["omega_BN_B[1]"] == [0.0, 0.03, 0.0]
    assert series["nav_att"]["units"]["omega_BN_B[1]"] == "rad/s"
    limits = vehicle_limits(doc, "chief")
    assert "module:nav_att.omega_BN_B" in limits, f"limits {sorted(limits)}"
    entries = limit_entries("chief", [0.0, 1.0, 2.0], rows, limits)
    assert [(e["t"], e["severity"]) for e in entries] == [(1.0, "warning"), (2.0, "info")]


BODIES = REPO / "sim" / "scenarios" / "articulated_bodies.toml"


def test_sets_name_hinges_bodies_and_the_stages_of_a_chain() -> None:
    """A set may name a hinge or body part, and index a chain's list output by stage."""
    doc = tomllib.loads(BODIES.read_text(encoding="utf-8"))
    layouts = {
        tset.name: [i.name for i in items] for tset, items in mt.vehicle_layouts(doc, "chief")
    }
    assert layouts == {
        "array": ["theta", "thetaDot"],
        "gimbal_az": ["theta", "thetaDot"],
        "gimbal_el": ["theta", "thetaDot"],
        "boom": ["rho", "rhoDot"],
    }, f"layouts {layouts}"
    assert mt.module_entry(doc, "chief", "array_motor")[0] == "chief_array_motor"


def test_a_set_naming_no_part_lists_the_parts_it_could_name() -> None:
    """The refusal names the vehicle's hinge and body parts."""
    doc = tomllib.loads(BODIES.read_text(encoding="utf-8"))
    with pytest.raises(mt.TelemetryError, match="array_motor"):
        mt.module_entry(doc, "chief", "mast")


def test_the_world_streams_body_states_from_the_live_effectors() -> None:
    """Built bodies feed their sets: each stage of the gimbal is its own set."""
    config = load_scenario(BODIES)
    ctx = fz.ScenarioRunner(config).build().context
    (sc_cfg,) = config.spacecraft
    body = fz.ForgeBody(
        ctx,
        sc_cfg,
        seed=7,
        gyro_noise_sigma_rads=0.0,
        gyro_bias_rads=np.zeros(3),
        telemetry=mt.load(BODIES)["chief"],
    )
    assert body.telemetry_set_ids == {1, 2, 3, 4}
    sample = body.module_sample()
    assert sample is not None and set(sample) == {"array", "gimbal_az", "gimbal_el", "boom"}
