"""Generation is a function of its inputs: regeneration changes nothing.

Generated headers carry a digest of the content they describe, so a schema drift
shows as a diff and a diff means the wire moved.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from codegen.eds2cosmos import (
    TRUTH_CONTACT_CONTAINER,
    TRUTH_CONTAINER,
    TRUTH_GATE_CONTAINER,
    TRUTH_PKG,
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
TARGETS = REPO / "cosmos_plugin" / "targets"
C_TABLE = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h"
INC = REPO / "cfs_mission/mission/orrery_defs/inc"

FLIGHT_TARGETS = ("SAT_CHIEF", "SAT_DEPUTY")
TRUTH_TARGETS = ("TRUTH_CHIEF", "TRUTH_DEPUTY")

# A generated file must not record when it was made: one timestamp makes
# every later diff suspect.
CLOCK = re.compile(r"\b20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


@pytest.fixture(scope="module")
def eds() -> Eds:
    """The loaded EDS model of the pinned checkout (core must be fetched)."""
    if not CFS.is_dir():
        pytest.skip("pinned cFS core not fetched here: scripts/fetch_cfs.sh")
    return build_eds(CFS, MISSION_DEFS)


@pytest.fixture(scope="module")
def packets(eds: Eds) -> list[Packet]:
    """The packets the ground defines, filtered to registry and beacon traffic."""
    return mission_packets(eds.packets())


def _defs(target: str) -> list[Path]:
    return sorted((TARGETS / target / "cmd_tlm").glob("*.txt"))


def test_flight_defs_are_their_own_golden(eds: Eds, packets: list[Packet]) -> None:
    """Each committed def file equals what the generator emits now, byte for byte.
    
    The file is the golden: a hand-edited or stale definition fails here rather than
    decoding silently wrong in COSMOS.
    """
    for target in FLIGHT_TARGETS:
        cmd_text, tlm_text = emit_cosmos(packets, target=target)
        on_disk = {path.name: path.read_text(encoding="utf-8") for path in _defs(target)}
        assert sorted(on_disk) == [
            f"{target.lower()}_cmd_def.txt",
            f"{target.lower()}_tlm_def.txt",
        ], f"{target}: unexpected files in cmd_tlm"
        assert on_disk[f"{target.lower()}_cmd_def.txt"] == cmd_text
        assert on_disk[f"{target.lower()}_tlm_def.txt"] == tlm_text


def test_truth_defs_are_their_own_golden(eds: Eds) -> None:
    """The truth target's defs follow the same rule and stay exactly one file.
    
    The truth side has no actuators, so the absence of a cmd def is part of the
    assertion; two packets ride the one file: state and contact verdict.
    """
    for target in TRUTH_TARGETS:
        text = emit_cosmos_truth(
            eds.leaf(TRUTH_CONTAINER, TRUTH_PKG),
            target=target,
            contact_items=eds.leaf(TRUTH_CONTACT_CONTAINER, TRUTH_PKG),
            gate_items=eds.leaf(TRUTH_GATE_CONTAINER, TRUTH_PKG),
        )
        on_disk = {path.name: path.read_text(encoding="utf-8") for path in _defs(target)}
        assert list(on_disk) == [f"{target.lower()}_tlm_def.txt"], "the truth side has no cmd def"
        assert next(iter(on_disk.values())) == text


def test_the_c_tables_are_theirs_too(eds: Eds) -> None:
    """The beacon table is flight software under the same rule.
    
    A stale table hides a packet from the ground, which is costly to discover any
    other way.
    """
    emitted = mission_packets(eds.packets())
    sha = _cfs_sha(CFS)
    assert C_TABLE.read_text(encoding="utf-8") == emit_c_table(emitted, sha)


def test_emitting_twice_gives_the_same_bytes(packets: list[Packet]) -> None:
    """Two emissions in one process return the same bytes."""
    assert emit_cosmos(packets) == emit_cosmos(packets)
    assert emit_c_table(packets, "088b2fa") == emit_c_table(packets, "088b2fa")


def test_no_generated_artifact_records_a_clock() -> None:
    """Every generated surface is scanned for a timestamp pattern.
    
    A file that changes when nothing changed invalidates diffs and would make the
    "C tables changed - rebuild the mission" warning in scripts/regen_defs.sh a
    coin flip.
    """
    generated = [path for target in (*FLIGHT_TARGETS, *TRUTH_TARGETS) for path in _defs(target)]
    generated += [C_TABLE, *sorted(INC.glob("*.h"))]
    stamped = [
        str(path.relative_to(REPO)) for path in generated if CLOCK.search(path.read_text("utf-8"))
    ]
    assert not stamped, f"generated files that record when they were made: {stamped}"
