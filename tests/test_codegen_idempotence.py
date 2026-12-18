"""Committed generated files match what the generators emit, byte for byte."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from codegen import emit_commands, emit_limits
from codegen.eds2cosmos import (
    TRUTH_CONTACT_CONTAINER,
    TRUTH_CONTAINER,
    TRUTH_LINK_CONTAINER,
    TRUTH_PKG,
    TRUTH_XLINK_CONTAINER,
    _cfs_sha,
    build_eds,
    emit_c_table,
    emit_cosmos,
    emit_cosmos_truth,
    mission_packets,
)
from codegen.eds_model import Eds, Packet

REPO = Path(__file__).resolve().parent.parent
CFS = REPO / "cfs_mission" / "cFS"
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds"
PLUGIN = REPO / "cosmos_plugin"
TARGETS = PLUGIN / "targets"
#: The scenario scripts/regen_defs.sh generates the shipped plugin from.
REGEN_SCENARIO = REPO / "sim" / "scenarios" / "pair_ops.toml"
C_TABLE = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h"
INC = REPO / "cfs_mission/mission/orrery_defs/inc"

FLIGHT_TARGETS = ("SAT_CHIEF", "SAT_DEPUTY")
TRUTH_TARGETS = ("TRUTH_CHIEF", "TRUTH_DEPUTY")

# Generated files must not contain timestamps.
CLOCK = re.compile(r"\b20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


@pytest.fixture(scope="module")
def eds() -> Eds:
    """The loaded EDS model of the pinned checkout (core must be fetched)."""
    if not CFS.is_dir():
        pytest.skip("pinned cFS core not fetched here: scripts/fetch_cfs.sh")
    return build_eds(CFS, MISSION_DEFS)


@pytest.fixture(scope="module")
def packets(eds: Eds) -> list[Packet]:
    """Mission packets: registry and downlink traffic."""
    return mission_packets(eds.packets())


def _defs(target: str) -> list[Path]:
    return sorted((TARGETS / target / "cmd_tlm").glob("*.txt"))


def test_flight_defs_are_their_own_golden(eds: Eds, packets: list[Packet]) -> None:
    """Each committed COSMOS flight def file equals the generators' output for its vehicle."""
    doc = tomllib.loads(REGEN_SCENARIO.read_text(encoding="utf-8"))
    rules = emit_commands.load_registry()
    for target in FLIGHT_TARGETS:
        cmd_text, tlm_text = emit_cosmos(packets, target=target)
        vehicle = target.removeprefix("SAT_").lower()
        essential = emit_commands.essential_slots(doc, vehicle)
        cmd_text = emit_commands.apply_prerequisites(cmd_text, rules, essential)
        on_disk = {path.name: path.read_text(encoding="utf-8") for path in _defs(target)}
        assert sorted(on_disk) == [
            f"{target.lower()}_cmd_def.txt",
            f"{target.lower()}_tlm_def.txt",
            f"{target.lower()}_tlm_limits.txt",
        ], f"{target}: unexpected files in cmd_tlm"
        assert on_disk[f"{target.lower()}_cmd_def.txt"] == cmd_text
        assert on_disk[f"{target.lower()}_tlm_def.txt"] == tlm_text


def test_limits_are_their_own_golden() -> None:
    """Each committed limits file equals the generator output for the regen scenario."""
    expected = emit_limits.render_scenario(REGEN_SCENARIO)
    for target in FLIGHT_TARGETS:
        assert emit_limits.limits_file(PLUGIN, target) in expected, f"{target}: no limits emitted"
    for path, text in expected.items():
        assert path.read_text(encoding="utf-8") == text, f"{path.relative_to(REPO)} is stale"


def test_truth_defs_are_their_own_golden(eds: Eds) -> None:
    """Each truth target has a tlm def and no cmd def; the tlm def is the generator's output."""
    for target in TRUTH_TARGETS:
        text = emit_cosmos_truth(
            eds.leaf(TRUTH_CONTAINER, TRUTH_PKG),
            target=target,
            contact_items=eds.leaf(TRUTH_CONTACT_CONTAINER, TRUTH_PKG),
            link_items=eds.leaf(TRUTH_LINK_CONTAINER, TRUTH_PKG),
            xlink_items=eds.leaf(TRUTH_XLINK_CONTAINER, TRUTH_PKG),
        )
        on_disk = {path.name: path.read_text(encoding="utf-8") for path in _defs(target)}
        assert f"{target.lower()}_cmd_def.txt" not in on_disk, "the truth side has no cmd def"
        assert on_disk.get(f"{target.lower()}_tlm_def.txt") == text, f"{target} tlm def is stale"


def test_the_c_tables_are_theirs_too(eds: Eds) -> None:
    """The committed gs_tcp downlink table equals the generator's output."""
    emitted = mission_packets(eds.packets())
    sha = _cfs_sha(CFS)
    assert C_TABLE.read_text(encoding="utf-8") == emit_c_table(emitted, sha)


def test_emitting_twice_gives_the_same_bytes(packets: list[Packet]) -> None:
    """Two emissions in one process return the same bytes."""
    assert emit_cosmos(packets) == emit_cosmos(packets)
    assert emit_c_table(packets, "088b2fa") == emit_c_table(packets, "088b2fa")


def test_no_generated_artifact_records_a_clock() -> None:
    """No generated file contains a timestamp."""
    generated = [path for target in (*FLIGHT_TARGETS, *TRUTH_TARGETS) for path in _defs(target)]
    generated += [C_TABLE, *sorted(INC.glob("*.h"))]
    stamped = [
        str(path.relative_to(REPO)) for path in generated if CLOCK.search(path.read_text("utf-8"))
    ]
    assert not stamped, f"generated files that record when they were made: {stamped}"
