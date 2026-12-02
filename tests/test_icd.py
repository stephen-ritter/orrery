"""The ICD workbook (docs/ICD.xlsx) is graded where it is checkable: data.

The workbook is a RENDERING, so the tests grade the pure data behind it
(`build_icd_data`) for the properties a reader silently trusts: every packet
on the wire appears, every packet's bit ranges are contiguous with no gaps
(a single miscounted field would send every later field to the wrong bits),
every Enum cell resolves to a row on the Enumerations sheet, and the
function-code tables match the dispatch names the COSMOS defs use. The
committed binary is then fingerprinted against the live schema by digest -
mtime proves nothing after a fresh clone, the digest proves everything.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest

from codegen.eds2cosmos import (
    _def_digest_view,
    _fc_packet_name,
    build_eds,
    content_digest,
    mission_packets,
)
from codegen.eds_model import Packet
from codegen.icd_excel import EnumRow, PacketBlock, build_icd_data

REPO = Path(__file__).resolve().parents[1]
CFS = REPO / "cfs_mission/cFS"
MISSION_DEFS = REPO / "cfs_mission/mission/orrery_defs/eds"
XLSX = REPO / "docs/ICD.xlsx"

Icd = tuple[list[PacketBlock], list[PacketBlock], list[EnumRow]]

pytestmark = pytest.mark.skipif(
    not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"
)


@pytest.fixture(scope="module")
def model() -> list[Packet]:
    """The same scoped packet set the COSMOS defs are emitted from."""
    return mission_packets(build_eds(CFS, MISSION_DEFS).packets())


@pytest.fixture(scope="module")
def icd(model: list[Packet]) -> Icd:
    """The workbook's data view, built once for the module."""
    return build_icd_data(model)


def test_every_wire_packet_has_a_block(model: list[Packet], icd: Icd) -> None:
    """No packet on the wire goes undocumented; dispatched variants are extra."""
    commands, telemetry, _ = icd
    names = {b.command for b in commands} | {b.command for b in telemetry}
    for pkt in model:
        assert pkt.name in names, f"{pkt.name} missing from the ICD"
    tlms = {b.command for b in telemetry}
    assert len(tlms) == sum(1 for p in model if p.direction == "tlm")
    assert not tlms & {b.command for b in commands}  # a direction cannot be both


def test_bit_ranges_are_gapless_and_complete(icd: Icd) -> None:
    """Contiguous from bit 0, whole bytes - the reader's trust in every offset."""
    commands, telemetry, _ = icd
    for blk in (*commands, *telemetry):
        assert blk.rows, f"{blk.command}: empty block"
        assert blk.rows[0].bit_start == 0
        for prev, row in zip(blk.rows[:-1], blk.rows[1:], strict=True):
            assert row.bit_start == prev.bit_end + 1, f"{blk.command}.{row.name}: bit gap"
        total = blk.rows[-1].bit_end + 1
        assert total % 8 == 0, f"{blk.command}: {total} bits, not whole bytes"
        assert all(r.bit_end == r.bit_start + r.bits - 1 for r in blk.rows)


def test_dispatched_blocks_extend_their_parent(model: list[Packet], icd: Icd) -> None:
    """A dispatched command = parent layout + the payload this FC carries."""
    commands, _, _ = icd
    base = {b.command: b for b in commands if b.fcn == ""}
    parent_of: dict[str, tuple[Packet, int]] = {}
    for pkt in model:
        if pkt.direction != "cmd":
            continue
        for fc_name, payload in pkt.subtype_payloads.items():
            if payload:
                parent_of[_fc_packet_name(pkt.name, fc_name)] = (pkt, pkt.function_codes[fc_name])
    assert parent_of, "no dispatched commands at all: this test would pass vacuously"
    for blk in commands:
        if blk.fcn == "":
            continue
        parent, code = parent_of[blk.command]
        assert int(blk.fcn) == code
        assert blk.msgid == parent.msgid
        base_block = base[parent.name]
        assert blk.rows[0].bit_start == base_block.rows[0].bit_start  # same header start
        assert len(blk.rows) > len(base_block.rows)  # payload appended


def test_enum_cells_resolve_to_the_enum_sheet(icd: Icd) -> None:
    """An Enum cell is a reference, and every reference finds its family."""
    commands, telemetry, enums = icd
    families = {e.family for e in enums}
    for blk in (*commands, *telemetry):
        for row in blk.rows:
            assert row.enum == "" or row.enum in families, (
                f"{blk.command}.{row.name}: dangling enum {row.enum}"
            )


def test_time_authority_survives_to_the_reader(icd: Icd) -> None:
    """The newest wire surface is the readable one: prose, bits, enums, all there."""
    commands, _, enums = icd
    by_cmd: dict[str, PacketBlock] = {b.command: b for b in commands}
    t_set = by_cmd["BSK_LINK_TIME_SET"]
    secs = next(r for r in t_set.rows if r.name == "Seconds")
    assert (secs.bit_start, secs.bits, secs.dtype) == (64, 32, "uint32")  # bits: byte 8
    assert secs.description == "MET to set [s]"
    t_sync = by_cmd["BSK_LINK_TIME_SYNC"]
    mode = next(r for r in t_sync.rows if r.name == "Mode")
    assert mode.enum == "BSK_LINK_TIME_SYNC.Mode"
    family = [e for e in enums if e.family == "BSK_LINK_TIME_SYNC.Mode"]
    assert {e.value: e.label for e in family} == {0: "FOLLOW", 1: "FREEZE"}
    assert all("BSK_LINK_TIME_SYNC" in e.used_by for e in family)


def test_function_code_tables_match_the_defs(model: list[Packet], icd: Icd) -> None:
    """The FC family of a dispatched interface maps code -> the dispatch names."""
    _, _, enums = icd
    for pkt in model:
        if pkt.direction != "cmd" or not pkt.function_codes:
            continue
        table = {e.value: e.label for e in enums if e.family == f"{pkt.name}.FunctionCode"}
        assert table == {code: name for name, code in pkt.function_codes.items()}, pkt.name


def test_committed_workbook_carries_the_live_schema_digest(model: list[Packet]) -> None:
    """Staleness by fingerprint, not mtime.

    A fresh clone rewrites every mtime, but the workbook's Read Me states the
    schema digest it was rendered from - and that string must equal the digest
    the defs carry today, or the document is describing yesterday's wire.
    """
    expected = content_digest(_def_digest_view(p) for p in model)
    assert XLSX.is_file(), "docs/ICD.xlsx missing: regenerate (see codegen/icd_excel.py)"
    with zipfile.ZipFile(XLSX) as zf:
        strings = zf.read("xl/sharedStrings.xml").decode("utf-8", errors="replace")
    found = re.search(r"Schema digest:\s*([0-9a-f]{8})", strings)
    assert found, "workbook carries no schema digest line"
    assert found.group(1) == expected, "ICD is STALE: regenerate with codegen.icd_excel"
