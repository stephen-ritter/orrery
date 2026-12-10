"""The ground command count's byte rule, pinned on both sides of the airgap.

The ground command count puts four bytes ahead of every uplink frame. Two independent writers
produce them - orrery's probes through `sim/gcc_link.py`, and the station through a
protocol inside the COSMOS plugin - and one reader, `gs_tcp.c` in flight software.
Three implementations of one wire is the classic way to lose a flight to endianness,
and there is no Ruby on this host to execute the station's half, so what this file can
do is pin the rule completely on the ground side, pin it *literally* against the C
that reads it, and leave the station's half a target it must be measured against
when that half ships.

What is proved here, rather than asserted:

  * the golden vectors, both directions;
  * that a real command frame cannot wear the tag - not "has not in practice", but by
    the 14-bit message-id bound, exercised through the frame builder orrery actually
    uses, across the whole message-id range and sequence range;
  * that the counter wraps by rule and does not overflow;
  * that the C's constants and the C's byte order agree with this module's, read out of
    the source that builds the firmware.
"""

from __future__ import annotations

import re
from pathlib import Path

from sim import gcc_link
from sim.ground_probe import build_cmd

REPO = Path(__file__).resolve().parent.parent
APP_H = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp_app.h"
GATE_C = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp.c"


def _define(header: str, name: str) -> int:
    """One `#define NAME 0xNN[u]` from the craft header, as a number."""
    found = re.search(rf"^#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)u?", header, re.MULTILINE)
    assert found, f"{name} is not defined in gs_tcp_app.h: did the prefix law move?"
    return int(found.group(1), 0)


def test_the_golden_vectors_hold_both_ways() -> None:
    """The vectors are rule, and they are the same rule read and written."""
    for counter, wire in gcc_link.GOLDEN:
        assert gcc_link.stamp(counter) == wire, f"{counter} stamps wrong"
        assert gcc_link.read(wire) == counter, f"{wire!r} reads back wrong"
    assert gcc_link.tagged(gcc_link.stamp(7)) is True


def test_a_command_frame_can_never_wear_the_tag() -> None:
    """The presence test cannot produce a false positive, by construction.

    A command frame's first byte is the high 8 bits of a 14-bit message id, so it
    never exceeds 0x3F and the tag nibble 0xA is unreachable. The bound is argued in
    `gcc_link`'s docstring; here it is exercised through `build_cmd`, the frame
    builder every bench uses, over the whole id range and across the sequence range
    that would matter if the tag sat anywhere else in the header.
    """
    assert 0xA0 > 0x3F, "the tag byte must be unreachable for a 14-bit message id"
    for msgid in (0x0000, 0x0001, 0x08AA, 0x18AA, 0x19AA, 0x2AA0, 0x3FFE, 0x3FFF):
        for seq in (0, 1, 159, 160, 175, 176, 255, 256, 0x3FFF):
            frame = build_cmd(msgid, 0, b"", seq=seq)
            assert gcc_link.read(frame[: gcc_link.PREFIX_BYTES]) is None, (
                f"a real frame wears the tag: msgid={msgid:#06x} seq={seq} -> "
                f"{frame[:4].hex()}. The peel loop would strip four bytes of header"
            )


def test_the_counter_wraps_by_law_and_never_silently_aliases() -> None:
    """Wrap is defined behaviour: the count returns to zero and says so downstream."""
    assert gcc_link.MAX_COUNTER == (1 << 28) - 1
    assert gcc_link.stamp(gcc_link.MAX_COUNTER + 1) == gcc_link.stamp(0)
    assert gcc_link.stamp(gcc_link.MAX_COUNTER)[-1] == 0xFF
    assert gcc_link.read(gcc_link.stamp(0)) == 0


def test_the_craft_reads_the_same_wire_the_ground_writes() -> None:
    """The C's constants and byte order are the ground's, or the build is a lie.

    Endianness is the failure this pin exists for: if someone flips the ground to
    little-endian, or reorders the C's shifts, every count the vehicle quotes is
    garbage and nothing on the bench says so until a gap is refused at 4 a.m.
    """
    header = APP_H.read_text(encoding="utf-8")
    assert _define(header, "GS_TCP_GCC_PREFIX_BYTES") == gcc_link.PREFIX_BYTES
    assert _define(header, "GS_TCP_GCC_TAG_MASK") == 0xF0
    assert _define(header, "GS_TCP_GCC_TAG") == gcc_link.TAG_NIBBLE << 4, (
        "the craft's tag nibble is not the ground's: one of the two moved"
    )

    source = GATE_C.read_text(encoding="utf-8")
    match = re.search(r"GccLast\s*=\s*(.*?);", source, re.DOTALL)
    assert match, "gs_tcp.c no longer assembles GccLast: the read moved, and this pin moves with it"
    read = " ".join(match.group(1).split())
    order = [int(index) for index in re.findall(r"Partial\[(\d)\]", read)]
    assert order == [0, 1, 2, 3], f"the craft reads bytes {order}, expected 0,1,2,3 big-endian"
    assert "<< 24" in read and "<< 16" in read and "<< 8" in read, (
        f"the craft's assembly is not a big-endian 32-bit read: {read}"
    )
    assert "0x0Fu" in read, "the craft must mask the tag nibble out of the counter"


def test_the_cost_model_is_the_same_law_in_both_languages() -> None:
    """The shadow of the station is one recurrence, in C and in python.

    Enforcement makes refusals routine, and the row answers the operator's real
    question about a refusal - was it refused for WANT of a number (a sender
    that does not stamp) or OUT OF WINDOW (a fault no stamper saves)? The
    vehicle keeps the station's modelled count at one recurrence: the number
    ANNOUNCED at the last resync, plus one per frame the door reads. The orrery
    mirrors it, and the pin keeps the mirror from aging out: the gate grades
    the row against this function, so a drifted mirror means the gate grades a
    fiction.
    """
    assert gcc_link.station_model(0, 0) == 1, "the boot anchor: the station's first frame is 1"
    assert gcc_link.station_model(6, 0) == 7, (
        "the announcement IS a frame written: the shadow rests at announced + 1"
    )
    assert gcc_link.station_model(6, 5) == 12, "announced 6, five frames read since: 12"
    assert gcc_link.station_model(gcc_link.MAX_COUNTER, 0) == 0, (
        "the shadow wraps with the counter, or one frame past the top it aliases"
    )

    header = APP_H.read_text(encoding="utf-8")
    assert _define(header, "GS_TCP_GCC_MAX") == gcc_link.GCC_MAX, (
        "the craft's window and the ground's are not the same width"
    )
    source = GATE_C.read_text(encoding="utf-8")
    assert source.count("GS_TCP_AppData.StationNext =") == 2, (
        "the shadow advances at exactly ONE place (a frame read) and re-anchors "
        "at exactly ONE place (a resync): per-branch arithmetic is how this "
        "model was wrong on each of its first two flights"
    )
    assert "= (Gcc + 1u) & GS_TCP_GCC_MAX;" in source, (
        "a resync must re-anchor the shadow: the station's counter is what it "
        "ANNOUNCED, not what the vehicle last accepted"
    )
    assert "StationExpected" not in source and "StationRestarts" not in source, (
        "the vehicle must not carry drift machinery it can never fire: while "
        "the station is bare the shadow and any twin of it move together by "
        "construction - dead code in a flight app is a lie about what is watched"
    )


def test_the_bench_grades_events_the_craft_owns() -> None:
    """17 and 18 exist, in this header, spoken by this C, in the words the bench listens for.

    The append rung learned this the expensive way: a bench graded EID 82, a number no
    one in the craft owns, and passed twice before the console was read. The same rule
    applies to a brand-new event, so the ids are resolved through the header that
    builds AND the ``CFE_EVS_SendEvent`` call that carries them, and the phrases the
    bench searches for are checked against the format string the craft prints.
    """
    header = (REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp_events.h").read_text(
        encoding="utf-8"
    )
    source = GATE_C.read_text(encoding="utf-8")
    bench = (REPO / "sim/command_count.py").read_text(encoding="utf-8")
    for symbol, want, needle, bench_name in (
        ("GS_TCP_GCC_STAMP_EID", 17, "ground command count", "EID_STAMP"),
        ("GS_TCP_GCC_BARE_INF_EID", 18, "no ground command count", "EID_BARE"),
        ("GS_TCP_GCC_REJ_ERR_EID", 19, "CMD REJECTED", "EID_REJECT"),
        ("GS_TCP_GCC_RESYNC_ERR_EID", 20, "re-baselined", "EID_RESYNC"),
    ):
        assert _define(header, symbol) == want, f"{symbol} is not {want} in gs_tcp_events.h"
        spoken = re.search(rf"CFE_EVS_SendEvent\(\s*{symbol}.*?\);", source, re.DOTALL)
        assert spoken, f"nothing sends {symbol}: the event exists only on paper"
        assert needle in " ".join(spoken.group(0).split()), (
            f"{symbol} does not say {needle!r}: the bench is listening for words the craft "
            "stopped saying"
        )
        hardcoded = re.search(rf"^{bench_name} = (\d+)", bench, re.MULTILINE)
        assert hardcoded and int(hardcoded.group(1)) == want, (
            f"sim/command_count.py does not pin {bench_name} = {want}"
        )


def test_the_law_is_a_leaf() -> None:
    """`gcc_link` imports nothing but struct, so any ground can carry it.

    The plugin's protocol and every bench derive from this one module. If it ever
    grows a dependency on the EDS or the fleet, the station's half can no longer be
    checked against it without building half orrery.
    """
    text = (REPO / "sim/gcc_link.py").read_text(encoding="utf-8")
    imports = re.findall(r"^(?:import|from)\s+([\w.]+)", text, re.MULTILINE)
    assert imports == ["__future__", "struct"], (
        f"the byte law should be a leaf, it imports {imports}"
    )
