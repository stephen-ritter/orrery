"""The ground command count: four bytes, one tag, one rule.

Each uplink frame is preceded by a big-endian 4-byte stamp: leading nibble
0xA (unreachable in a CCSDS command header) plus a 28-bit count, one per
frame issued per ground, wrap handled as a resync. ``gs_tcp.c`` reads it back.
"""

from __future__ import annotations

import struct

#: The prefix's length on the wire, in octets, ahead of the CCSDS frame.
PREFIX_BYTES = 4

#: Leading nibble of the leading byte. A real frame cannot wear it: its first byte is
#: the high 8 bits of a 14-bit message id, so it never exceeds 0x3F.
TAG_NIBBLE = 0xA
GCC_MAX = 0x0FFFFFFF  # 28-bit window; mirrors GS_TCP_GCC_MAX in gs_tcp_app.h
_TAG_SHIFT = 28
_COUNTER_MASK = (1 << _TAG_SHIFT) - 1

#: Highest count representable. Wrapping is legal; a vehicle that silently
#: aliases one count onto another is not.
MAX_COUNTER = _COUNTER_MASK

#: The stamp of a given counter, as the wire sees it: big-endian, so the tag
#: is the first byte a reader sees. The probes, the station's protocol, and
#: ``gs_tcp`` must all produce and read these same four bytes.
_WIRE = ">I"

#: Golden vectors: the counter, and the four bytes the vehicle has to see.
GOLDEN: tuple[tuple[int, bytes], ...] = (
    (0, b"\xa0\x00\x00\x00"),
    (1, b"\xa0\x00\x00\x01"),
    (255, b"\xa0\x00\x00\xff"),
    (256, b"\xa0\x00\x01\x00"),
    (65536, b"\xa0\x01\x00\x00"),
    (MAX_COUNTER, b"\xaf\xff\xff\xff"),
)


def stamp(counter: int) -> bytes:
    """The four bytes that say "this ground's frame number ``counter``".

    Wraps rather than raising: the rule defines wrap as a resync event.
    """
    if counter < 0:
        raise ValueError(f"a command count cannot be negative: {counter}")
    return struct.pack(_WIRE, (TAG_NIBBLE << _TAG_SHIFT) | (counter & _COUNTER_MASK))


def tagged(prefix: bytes) -> bool:
    """Do these four bytes carry the tag (so a count follows in the same four)?"""
    return len(prefix) >= PREFIX_BYTES and (prefix[0] & 0xF0) == (TAG_NIBBLE << 4)


def read(prefix: bytes) -> int | None:
    """The counter a prefix carries, or ``None`` when it carries none at all.

    The ground's mirror of the vehicle's test: a bench can assert what the
    craft will decide about a frame before sending it.
    """
    if not tagged(prefix):
        return None
    return struct.unpack(_WIRE, bytes(prefix[:PREFIX_BYTES]))[0] & _COUNTER_MASK


def station_model(announced: int, reads_since_anchor: int) -> int:
    """The count an orderly station is writing, anchored at its last announcement.

    A bare frame carries no number, so the vehicle models the writer: the
    shadow rests at ``announced + 1`` (the announcement is itself one frame
    written) and advances once per further frame the door READS, obeyed or
    refused, because a refused command still costs its writer a count. A
    model, not a measurement, and not a drift detector.
    """
    return (announced + 1 + reads_since_anchor) & GCC_MAX


def vector_text() -> str:
    """The golden vectors as one line, for a console or a test failure message."""
    return "  ".join(f"{c}={''.join(f'{b:02x}' for b in wire)}" for c, wire in GOLDEN)
