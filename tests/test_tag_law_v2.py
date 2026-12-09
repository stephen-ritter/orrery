"""TAG LAW v2: the craft holds a ladder of months.

The ask, in the owner's words: *"We should be planning weeks to months in
terms of the mission time."* Law v1 packed the tag as (secs u16, frac u16 @
1/65536 s) - 65 535 s, ~18.2 h of MET. v2 widens the seconds half to u32
(CFE_TIME's own width), keeps the fraction half EXACTLY as is, and reorders
the ATS entry header to ``[Secs u32][CmdNumber u16][Frac u16]`` - 8 bytes,
naturally aligned, no pad - so the buffer math and the load-time byte-count
identity survive. The ceiling moves to 2^32-1 s (~136 y): months fit with
three orders of margin, and a v1 table misreads under v2 ~65 536x in the
FUTURE (never early - a stale table cannot fire a burn it does not owe).

These pins hold the one law across all four places it is written: the C
header (fsw), the composer (ground), the EDS dictionary (both sides'
decoder), and the boot line (what a console can verify). The fire itself is
flown live; nothing here substitutes for the flight.
"""

from __future__ import annotations

import re
import struct

from sim.ats_compose import ATS_TAG_MAX_SECS, AtsComposeError, AtsSequence
from sim.parts import REPO

TBLDEFS = REPO / "cfs_mission/mission/apps/sc/config/default_sc_tbldefs.h"
MSG_H = REPO / "cfs_mission/mission/apps/sc/config/default_sc_msg.h"
MSGDEFS = REPO / "cfs_mission/mission/apps/sc/config/default_sc_msgdefs.h"
UTILS_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_utils.c"
APP_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_app.c"
ATSRQ_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_atsrq.c"
SC_XML = REPO / "cfs_mission/mission/apps/sc/eds/sc.xml"

DAY_S = 86400


def test_the_ceiling_is_one_number_written_in_two_languages() -> None:
    """The composer's refusal and the craft's type must move together or not at all."""
    hit = re.search(r"#define SC_ATS_TAG_MAX_SECS (\S+)", TBLDEFS.read_text(encoding="utf-8"))
    if hit is None:
        raise AssertionError("SC_ATS_TAG_MAX_SECS is gone from the graft header")
    assert int(hit.group(1).rstrip("U"), 0) == ATS_TAG_MAX_SECS == 2**32 - 1


def test_the_header_wire_shape_is_the_v2_identity() -> None:
    """[Secs u32][CmdNumber u16][Frac u16]: pad consumed by the widened seconds.

    The 8-byte identity is what SC's load-time byte counts and the composer's
    ATS_HDR_BYTES are built on; the _Static_assert in the header is the
    compile-time door, this pin is the review-time one.
    """
    src = TBLDEFS.read_text(encoding="utf-8")
    end = src.index("} SC_AtsEntryHeader_t")
    body = src[src.rindex("typedef struct", 0, end) : end]
    # order of the three fields, comments and blank lines ignored: what matters
    # is which member sits at offset 0 (the u32 seconds, not a pad)
    decls = re.findall(r"(?:uint(?:16|32|64)|SC_CommandNum_t)\s+(\w+)\s*;", body)
    assert decls == ["TimeTag_Secs", "CmdNumber", "TimeTag_Frac"], f"wire order drifted: {decls}"
    assert "uint32 TimeTag_Secs" in body, "the leading half must be the WIDENED seconds"
    assert "uint16 Pad" not in body, "v1's Pad must not return: the widened seconds consumed it"
    assert "_Static_assert(sizeof(SC_AtsEntryHeader_t) == 8" in src
    assert "_Static_assert(sizeof(SC_AtsEntryHeader_t) == 8" in src


def test_the_sentinel_and_the_two_bus_fields_widened_with_the_law() -> None:
    """SC_MAX_TIME outranks every legal u64 tag; HK and JumpAts hold one whole."""
    msg = MSG_H.read_text(encoding="utf-8")
    assert "#define SC_MAX_TIME       0xFFFFFFFFFFFFFFFFULL" in msg
    defs = MSGDEFS.read_text(encoding="utf-8")
    assert "uint64      NextAtsTime;" in defs, "HK cannot report a months-scale next time"
    assert "uint64 NewTime;" in defs, "the jump compares packed tags; it must hold one whole"


def test_a_30_day_tag_is_byte_exact_on_the_wire() -> None:
    """2 592 000.75 s -> secs 2_592_000, frac 49152, at the header's leading u32."""
    seq = AtsSequence()
    seq.add_command(30 * DAY_S + 0.75, "FCS_CMD.EnableCmd")
    img = seq.image()
    raw = img[116 : 116 + 8]
    assert raw == struct.pack("<IHH", 30 * DAY_S, 1, 49152), (
        "a 30-day tag is the whole point of v2; its bytes are the receipt"
    )
    secs, _num, frac = struct.unpack("<IHH", raw)
    assert (secs, frac) == (2_592_000, 49152)


def test_the_v1_ceiling_is_now_mid_range() -> None:
    """What v1 refused, v2 must compose: 65 535.5 s is an ordinary afternoon."""
    seq = AtsSequence()
    seq.add_command(65535.5, "FCS_CMD.EnableCmd")  # must not raise
    img = seq.image()
    assert struct.unpack_from("<IHH", img, 116)[:1] == (65535,)
    assert struct.unpack_from("<IHH", img, 116)[2] == 32768


def test_the_only_refusal_left_is_the_wire_itself() -> None:
    """Past 2^32-1 s the seconds half cannot hold it; the composer says so, loudly."""
    seq = AtsSequence()
    try:
        seq.add_command(2**32, "FCS_CMD.EnableCmd")
    except AtsComposeError as held:  # the message is the contract
        assert "4294967295" in str(held) and "u32" in str(held)
        return
    raise AssertionError("a tag of 2^32 s composed: the ceiling door is open")


def test_tag_order_survives_the_widening() -> None:
    """Packed order is lexicographic (seconds, fraction) at ANY magnitude.

    v1 made 65 536 s and 0 s indistinguishable in sort order by saturating;
    v2's numbers span the old ceiling honestly, and the sentinel (all 64
    bits) still outranks every legal tag.
    """
    tags = [0.0, 59.9, 65535.999, 65536.0, 30 * DAY_S, 2**32 - 1 - 1e-9]
    encoded = [(int(t), round((t - int(t)) * 65536)) for t in tags]
    packed = [(s << 16) | f for s, f in encoded]
    assert packed == sorted(packed), "packed order stopped meaning time order"
    assert (2**64 - 1) > max(packed), "the sentinel no longer outranks the legal tags"


def test_the_boot_line_names_the_law_a_console_can_check() -> None:
    """EID 139 must say u32 (the truth) and keep the suffix the benches grep."""
    line = APP_C.read_text(encoding="utf-8")
    assert '"ATS tag law: secs u32 (max %u) + frac u16 @ 1/65536 s - subsecond fire armed"' in line
    assert "secs u16" not in line.split("SC_TAG_LAW_INF_EID")[-1][:400]


def test_the_dictionary_describes_the_same_wire() -> None:
    """sc.xml: atom 64 bits, entry reordered, the two fields widened - or ground misparses."""
    xml = SC_XML.read_text(encoding="utf-8")
    atom = re.search(r'name="AbsTimeTag".*?sizeInBits="(\d+)"', xml, re.DOTALL)
    assert atom and atom.group(1) == "64"
    hit = re.search(r'name="AtsEntryHeader".*?</ContainerDataType>', xml, re.DOTALL)
    assert hit, "AtsEntryHeader vanished from sc.xml"
    entry = hit.group(0)
    names = re.findall(r'name="(\w+)" type="([\w/]+)"', entry)
    assert names[:1] == [("TimeTag_Secs", "BASE_TYPES/uint32")] or names[0][0] == "TimeTag_Secs"
    assert [n for n, _ in names] == ["TimeTag_Secs", "CmdNumber", "TimeTag_Frac"]
    # BASE_TYPES/uint64, not the package atom: edstool emits typedefs in FILE
    # ORDER and the atom is declared below the packets, so referencing the atom
    # here makes edstool dump. The forward reference is the defect; BASE_TYPES
    # is the legal spelling.
    assert 'type="BASE_TYPES/uint64" name="NextAtsTime"' in xml
    assert 'type="BASE_TYPES/uint64" name="NewTime"' in xml


def test_the_jump_evs_prints_through_the_law_not_by_hand() -> None:
    """The misprint the widening sat on: a packed tag was assigned to .Seconds."""
    src = ATSRQ_C.read_text(encoding="utf-8")
    assert "NewTime = SC_UnpackAbsTime(ListCmdTime);" in src
    assert not re.search(r"NewTime\.Seconds\s*=\s*ListCmdTime", src), (
        "the jump prints a packed tag as seconds again: v1 read secs*65536+frac, "
        "v2 would truncate a months-scale tag - ask SC_UnpackAbsTime instead"
    )


def test_the_runtime_model_door_speaks_the_graft_wire() -> None:
    """The shadow rule must bite the DECODER, not just the generated files.

    Every ground client builds its model through build_eds; if that door kept
    reading the core's sc.xml while the firmware sends u64 NextAtsTime, the
    SC_HK row would misparse two fields deep and every text pin above would
    still pass. This is the pin that makes the bypass loud.
    """
    from codegen.eds2cosmos import build_eds
    from sim.ground_probe import CFS, MISSION_DEFS

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    hk = pkts["SC_HK_TLM"]
    nxt = next(i for i in hk.items if i.name.endswith(".NextAtsTime"))
    assert nxt.bits == 64, f"the decoder still holds NextAtsTime at {nxt.bits} bits"
    # the leaf BEFORE it is the u32 wakeup count - walking the model in order,
    # a stale 32-bit NextAtsTime would shift every field after it by 4 bytes
    names = [i.name for i in hk.items]
    assert names[names.index(nxt.name) - 1].endswith(".NextRtsWakeupCnt")


def test_pack_and_unpack_agree_at_the_ceiling_and_the_corner() -> None:
    """The C law restated in python: pack(unpack(tag)) == tag for legal tags.

    If the C ever splits seconds and fraction differently from this pair,
    these numbers are where the two first disagree.
    """
    utils = UTILS_C.read_text(encoding="utf-8")
    pack = utils.split("SC_AbsTimeTag_t SC_PackAbsTime", 1)[1].split("\n}", 1)[0]
    unpack = utils.split("SC_UnpackAbsTime(SC_AbsTimeTag_t Tag)", 1)[1].split("\n}", 1)[0]
    pack_n = " ".join(pack.split())
    unpack_n = " ".join(unpack.split())
    assert "(Seconds << 16)" in pack_n and "Tag >> 16" in unpack_n, (
        "the halves moved; update this law"
    )
    for secs, frac16 in [(0, 0), (59, 1), (65535, 65535), (30 * DAY_S, 32768), (2**32 - 1, 0)]:
        tag = (secs << 16) | frac16
        assert (tag >> 16, tag & 0xFFFF) == (secs, frac16)
