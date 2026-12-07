"""Composer refusals: the sps upload verdict, relocated to the ground.

sps refused unknown (MsgId, Fc) and lying lengths at the uplink with EVS;
SC refuses only form. The mission gatekeeper law ("the spacecraft should
reject commands it doesn't understand") survives at fire time in the target
apps - and before anything ships, the composer refuses here. These tests
are that refusal bench: each is a sequence that must never reach a craft.
"""

from __future__ import annotations

import struct
from typing import cast

import pytest

from sim.ats_compose import (
    ATS_BUFF_BYTES,
    AtsComposeError,
    AtsSequence,
    build_command,
    cfe_fold,
    load_dictionary,
)
from sim.ground_probe import cfs_checksum


@pytest.fixture(scope="module")
def dictionary() -> tuple[dict, dict]:
    """The live EDS command dictionary (rows by MsgId/Fc, packets by name)."""
    return load_dictionary()


def test_dictionary_covers_the_ladder(dictionary: tuple[dict, dict]) -> None:
    """The Phase 5 ladder commands, each at its true subtype payload length."""
    rows, _by_name = dictionary
    assert rows[(0x18C8, 1)] == ("FCS_CMD.EnableCmd", 0)
    assert rows[(0x18CA, 0)] == ("FCS_SET_GAIN", 32)  # Kp trio + frame stamp
    assert rows[(0x18D8, 0)] == ("FCS_SET_AUTHORITY", 16)  # mode + pad + frame stamp
    # SC control subcommands are judged at their SUBTYPE length: flight
    # sc_dispatch validates exact struct sizes, and the EDS subtype carries
    # AtsNum + padding - a flat 0 here would send the ground lying.
    assert rows[(0x18A9, 2)] == ("SC_CMD.StartAtsCmd", 4)
    assert rows[(0x18A9, 3)] == ("SC_CMD.StopAtsCmd", 0)


def test_start_ats_packs_its_number(dictionary: tuple[dict, dict]) -> None:
    """SC_CMD.StartAtsCmd packs AtsNum target-native, at the 12 B sc wants."""
    rows, by_name = dictionary
    image = build_command("SC_CMD.StartAtsCmd", {"AtsNum": 1}, rows=rows, by_name=by_name)
    assert len(image) == 12  # the exact size sc_dispatch demands of SC_StartAtsCmd_t
    assert image[:2] == (0x18A9).to_bytes(2, "big")
    assert image[6] == 2  # SC_START_ATS_CC
    assert image[8:10] == (1).to_bytes(2, "little")  # AtsNum, target-native
    assert image[10:12] == b"\x00\x00"  # the struct's own padding
    with pytest.raises(AtsComposeError, match="needs arguments"):
        build_command("SC_CMD.StartAtsCmd", rows=rows, by_name=by_name)
    with pytest.raises(AtsComposeError, match="missing argument"):
        build_command("SC_CMD.StartAtsCmd", {}, rows=rows, by_name=by_name)


def test_the_checksum_is_the_crafts_law(dictionary: tuple[dict, dict]) -> None:
    """The stored-image checksum, pinned against the craft's own bytes.

    A ground that computes its own checksum law is a ground that computes nothing: the
    law belongs to the flight code, and a stored ATS command is the one packet the craft
    judges by it on its own, later. The witness is upstream's own staged sample - the
    SC NOOP by SC in sc_ats1.tbl is `18 a9 c0 00 00 01 00 8f`, folded by
    CFE_MSG_ComputeCheckSum (0xFF XOR over the packet; valid when the fold lands on 0).
    The second ATS flight measured the alternative: the ground stamped the classic
    longitudinal sum (0x7e for these bytes), sc folded it at the fire, and answered
    "ATS Command Failed Checksum: Command #4 Skipped" then "ATS A Aborted".
    """
    upstream = bytes.fromhex("18a9c0000001008f")
    assert cfs_checksum(upstream[:7] + b"\x00" + upstream[8:]) == upstream[7] == 0x8F
    assert cfe_fold(upstream) == 0  # what CFE_MSG_ValidateChecksum asks for
    assert cfe_fold(upstream[:7] + bytes([0x7E])) != 0  # the classic sum: refused

    # and the composer will not build a sequence the craft would abort
    rows, by_name = dictionary
    enable = build_command("FCS_CMD.EnableCmd", rows=rows, by_name=by_name)
    assert cfe_fold(enable) == 0
    tampered = enable[:7] + bytes([enable[7] ^ 0xFF]) + enable[8:]
    seq = AtsSequence()
    with pytest.raises(AtsComposeError, match="checksum fold"):
        seq.add(40, tampered)
    with pytest.raises(AtsComposeError, match="shorter than a command header"):
        seq.add(40, b"\x18\xc8")
    seq.add(40, enable)  # the honest image is accepted, unchanged


def test_unknown_command_refused(dictionary: tuple[dict, dict]) -> None:
    """A command the EDS does not describe cannot be built, near-names shown."""
    rows, by_name = dictionary
    with pytest.raises(AtsComposeError, match="unknown command"):
        build_command("FCS_CMD.SelfDestructCmd", rows=rows, by_name=by_name)
    with pytest.raises(AtsComposeError, match="unknown command"):
        build_command("NOPE_CMD", rows=rows, by_name=by_name)


def test_gain_pack_is_the_wire_law(dictionary: tuple[dict, dict]) -> None:
    """SET_GAIN packs three little-endian doubles and the right checksum.

    The frame stamp rides along at its default of 0 - a stored ceremony
    applies on arrival; only the anchored flight client stamps a frame.
    """
    rows, by_name = dictionary
    gain = {"Kp_0": 1.5, "Kp_1": 0.25, "Kp_2": 20.0}
    image = build_command("FCS_SET_GAIN", gain, rows=rows, by_name=by_name)
    assert len(image) == 8 + 32
    assert image[:2] == (0x18CA).to_bytes(2, "big")
    assert image[6] == 0  # function code
    assert image[7] == cfs_checksum(image[:7] + b"\x00" + image[8:])
    assert image[8:] == struct.pack("<3dQ", 1.5, 0.25, 20.0, 0)  # target-native, as FCS parses it


def test_authority_pack_is_the_wire_law(dictionary: tuple[dict, dict]) -> None:
    """SET_AUTHORITY packs mode + zeroed pad + stamp, the C layout exactly.

    A stored ceremony cannot know the frame the craft will fly when the row
    fires, so the stamp defaults to 0 = on arrival - the legacy semantics,
    kept honest: the row says what the bytes do.
    """
    rows, by_name = dictionary
    image = build_command("FCS_SET_AUTHORITY", {"Mode": 1}, rows=rows, by_name=by_name)
    assert len(image) == 8 + 16
    assert image[:2] == (0x18D8).to_bytes(2, "big")
    assert image[6] == 0  # a packet that is its own command
    assert image[7] == cfs_checksum(image[:7] + b"\x00" + image[8:])
    assert image[8:] == struct.pack("<B7xQ", 1, 0)  # mode, explicit pad, on-arrival stamp


def test_argument_lies_refused(dictionary: tuple[dict, dict]) -> None:
    """Missing, extra, and non-numeric arguments never reach a wire image."""
    rows, by_name = dictionary
    with pytest.raises(AtsComposeError, match="missing argument"):
        build_command("FCS_SET_GAIN", {"Kp_0": 1.0, "Kp_1": 2.0}, rows=rows, by_name=by_name)
    with pytest.raises(AtsComposeError, match="not in the EDS"):
        bad = {"Kp_0": 1.0, "Kp_1": 2.0, "Kp_2": 3.0, "Kp_9": 4.0}
        build_command("FCS_SET_GAIN", bad, rows=rows, by_name=by_name)
    with pytest.raises(AtsComposeError, match="takes no arguments"):
        build_command("FCS_CMD.EnableCmd", {"Kp_0": 1.0}, rows=rows, by_name=by_name)
    with pytest.raises(AtsComposeError, match="is not a float"):
        build_command(
            "FCS_SET_WHEEL_LIMIT", {"WheelLimit": cast("float", "fast")}, rows=rows, by_name=by_name
        )


def test_tag_law(dictionary: tuple[dict, dict]) -> None:
    """ATS tags are absolute seconds - fractions allowed - non-decreasing, within the ceiling.

    The old law (u32 whole seconds, "halves do not exist") died with the
    mission graft's tag format; law v2 (2026-12-06) widened the seconds
    half to u32 so a stored ladder spans months - the fraction @ 1/65536 s
    unchanged throughout. What the composer still refuses is the same
    species as always - a tag the craft could not honour: past the seconds
    half's u32 ceiling (~136 y; the v1 ceiling of 65 535 s is now an
    ordinary afternoon), before the epoch, or out of order. Ties remain
    legal (same-instant FIFO, as SC walks it).
    """
    rows, by_name = dictionary
    seq = AtsSequence()
    enable = build_command("FCS_CMD.EnableCmd", rows=rows, by_name=by_name)
    seq.add(100, enable)
    seq.add(100.5, enable)  # the fraction is legal now: (100 s, 32768/65536 s)
    with pytest.raises(AtsComposeError, match="ceiling"):
        seq.add(2**32, enable)  # past the u32 half: the only ceiling left
    with pytest.raises(AtsComposeError, match="before the epoch"):
        seq.add(-1, enable)
    with pytest.raises(AtsComposeError, match="not finite"):
        seq.add(float("nan"), enable)
    with pytest.raises(AtsComposeError, match="not finite"):
        seq.add(float("inf"), enable)
    with pytest.raises(AtsComposeError, match="not a number"):
        seq.add(cast("int", "soon"), enable)
    seq.add(100.5, enable)  # ties are legal: same-instant FIFO, as SC walks it
    seq.add(140, enable)
    seq.add(2**32 - 2, enable)  # one grid under the ceiling: expressible, so legal
    with pytest.raises(AtsComposeError, match="must not decrease"):
        seq.add(139, enable)


def test_tag_encoding_is_floor_on_the_sixty_fifth_thousandth(dictionary: tuple[dict, dict]) -> None:
    """The (secs, frac) pair the header holds: floor by law, whole seconds bit-quiet.

    Three laws in one test, each the other's witness:
    - a whole-second tag is the fraction-zero case (every legacy client's
      table keeps its meaning, bit for bit);
    - the fraction is quantized DOWN to the 1/65536 s grid, so a tag never
      encodes later than requested - it fires on the first frame at or
      past its own instant, never before;
    - a request a hair under a grid step still lands in the step below,
      not the step above (floor, not round).

    Added in increasing time order - the composer refuses a decrease, as
    the craft's own sort would.
    """
    rows, by_name = dictionary
    seq = AtsSequence()
    enable = build_command("FCS_CMD.EnableCmd", rows=rows, by_name=by_name)

    seq.add(60, enable)  # whole second -> (60, 0)
    seq.add(60 + 1 / 65536, enable)  # one grid step -> (60, 1)
    seq.add(60.25, enable)  # quarter past -> (60, 16384)
    seq.add(100.75, enable)  # three quarters -> (100, 49152)

    img = seq.image()
    got = []
    off = 116
    for _ in range(4):
        secs, _num, frac = struct.unpack_from("<IHH", img, off)
        got.append((secs, frac))
        off += 8 + 8  # entry header (8 B) + the EnableCmd wire image (8 B, word-aligned)
    assert got == [(60, 0), (60, 1), (60, 16384), (100, 49152)]


def test_image_is_a_cfe_table_file() -> None:
    """The composed image is a real CFE table file: header, entries, terminator."""
    seq = AtsSequence()
    seq.add_command(40, "FCS_CMD.EnableCmd")
    seq.add_command(70, "FCS_SET_GAIN", {"Kp_0": 2.0, "Kp_1": 0.5, "Kp_2": 30.0})
    img = seq.image()

    # The flight registers SC_ATS_BUFF_SIZE32 * 4 bytes, and a LOAD's NumBytes
    # must equal that exactly - so the number is pinned, not derived. Measured
    # against upstream's own staged image: exe/cpu1/cf/sc_ats1.tbl is 16116 B.
    assert ATS_BUFF_BYTES == 16000

    assert len(img) == 116 + ATS_BUFF_BYTES
    magic, subtype, hlen = struct.unpack_from(">3I", img, 0)
    assert (magic, subtype, hlen) == (0x63464531, 8, 64)  # 'cFE1', table image
    reserved, offset, numbytes = struct.unpack_from(">3I", img, 64)
    assert (reserved, offset, numbytes) == (0, 0, ATS_BUFF_BYTES)
    assert img[76:87] == b"SC.ATS_TBL1"

    # entry 1: cmd number 1, tag (40 s, 0 fraction), then the exact wire image
    secs1, num1, frac1 = struct.unpack_from("<IHH", img, 116)
    assert (num1, secs1, frac1) == (1, 40, 0)
    e1 = img[124 : 124 + 8]
    assert e1[:2] == (0x18C8).to_bytes(2, "big") and e1[6] == 1
    assert cfs_checksum(e1[:7] + b"\x00" + e1[8:]) == e1[7]

    # entry 2 sits after entry 1's word-aligned image (hdr 8 + image 8)
    off2 = 116 + 16
    secs2, num2, frac2 = struct.unpack_from("<IHH", img, off2)
    assert (num2, secs2, frac2) == (2, 70, 0)
    gain = img[off2 + 8 : off2 + 8 + 32]  # the full wire image, header first
    assert gain[:2] == (0x18CA).to_bytes(2, "big") and gain[6] == 0
    assert struct.unpack_from("<3d", gain, 8) == (2.0, 0.5, 30.0)  # payload past the header

    # the walk terminator: zeros after the last entry, to buffer end
    end = off2 + 8 + 32
    tail = b"\x00" * (116 + ATS_BUFF_BYTES - end)
    assert img[end : 116 + ATS_BUFF_BYTES] == tail
