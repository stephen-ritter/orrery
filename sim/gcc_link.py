"""The ground command count: four bytes, one tag, one law.

COMMAND-COUNT gives the uplink the law the downlink already has. A capture's life
ends at delivery - CF class 2 closes it with an end-of-transmission - while a command
that reaches `gs_tcp` has always been obeyed, and obeyed again if it arrived twice,
because TCP makes a *connection* reliable and the yard has never written a law about
the *frame*. This module is the byte half of that law: what the ground writes ahead of
a command frame, and what the vehicle's bridge (`gs_tcp.c`) reads back.

The count is stamped AT SEND, which is the only moment the ground knows it sent
something. That is what makes the rung's distinction real rather than rhetorical: a
retransmission is the same four bytes and dies at the door, while an operator who acts
twice sends a new number and lands. `build_cmd` stays byte-identical - the count rides
OUTSIDE the CCSDS frame, ahead of it, so no length field in the system changes and a
stored ATS row never carries a counter.

Why the tag, and why at the front
--------------------------------
The owner's byte law said a plain u32. A plain count cannot be *recognised*: the peel
loop would have to guess whether the next four bytes are a counter or a message
header, and guessing wrong does not skip the law - it loses the frame boundary for
every frame behind it. So the leading nibble of the leading byte is `0xA`, and the
presence test is one comparison that cannot be satisfied by a real frame: a message id
in this mission is 14 bits, so byte 0 of a CCSDS command never exceeds `0x3F`, and
`0xA_` is unreachable. That is a proof, not a heuristic, and it is the reason the craft
could land before the ground.

Two consequences are stated rather than hidden. The prefix serialises **big-endian**,
because the tag has to be the first byte a reader sees - so byte order is a declared
part of the law, and `GOLDEN` below is what pins it on both sides. And the counter is
**28 bits**, not 32: 268,435,455 frames, which is a forever-run at one command a
second for eight years. It wraps back to zero by definition, and the vehicle's rule
when it does is resync, which is the design's own resync-on-wrap clause.

One window, many grounds
------------------------
The counter belongs to a *ground*, and this yard has two: the probes (this module, via
`GroundClient.send_packet`) and the station (the plugin's WRITE protocol, whose stamp
must agree with `GOLDEN` byte for byte). A vehicle restart resets the vehicle's memory
of the count, so a fresh boot always resyncs; a *ground* restart mid-boot resets this
counter to 1 while the vehicle remembers something else, which is the failure resync
exists for and the reason the yard's own probes must say so loudly on reconnect.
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

#: Highest count representable. Reaching it and wrapping is legal and expected; what
#: is not legal is a vehicle that silently aliases one count onto another.
MAX_COUNTER = _COUNTER_MASK

#: The stamp of a given counter, as the wire sees it. Pinned once here, checked on
#: both ends: the probes call `stamp`, the plugin's protocol must produce the same
#: four bytes, and `gs_tcp` reads them back big-endian.
_WIRE = ">I"

#: Golden vectors: the counter, and the four bytes the vehicle has to see. If the
#: station's Ruby protocol and this function ever disagree about one of these, the
#: flight that follows is a mystery about endianness, so the vectors are law and not
#: illustration.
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

    Wraps rather than raising: the law defines wrap as a resync event, and a ground
    that crashes at frame 268,435,456 is a worse operator than one that wraps and
    announces it.
    """
    if counter < 0:
        raise ValueError(f"a command count cannot be negative: {counter}")
    return struct.pack(_WIRE, (TAG_NIBBLE << _TAG_SHIFT) | (counter & _COUNTER_MASK))


def tagged(prefix: bytes) -> bool:
    """Do these four bytes carry the tag (so a count follows in the same four)?"""
    return len(prefix) >= PREFIX_BYTES and (prefix[0] & 0xF0) == (TAG_NIBBLE << 4)


def read(prefix: bytes) -> int | None:
    """The counter a prefix carries, or ``None`` when it carries none at all.

    This is the ground's mirror of the vehicle's test, and it exists so a bench can
    assert what the craft will decide about a frame *before* sending it.
    """
    if not tagged(prefix):
        return None
    return struct.unpack(_WIRE, bytes(prefix[:PREFIX_BYTES]))[0] & _COUNTER_MASK


def station_model(refused: int, vcc: int) -> int:
    """The count an ORDERLY station would be writing, given the vehicle's books.

    A bare frame carries no number, so the vehicle cannot test one - it can only
    model the writer: one command, one count, no retransmission. Under that
    model the station's next count is the number it ANNOUNCED at its last resync
    plus however many frames it has written since. A station restarts its
    counter when its session restarts and says so with RESYNC, so the
    announcement is what anchors the book: the vehicle resets the shadow to
    ``gcc + 1`` there and advances it once per frame the door READS after it -
    a refused command still costs its writer a number (one recurrence, two
    places - the pin keeps them one law). Agree -> the refusal
    cost nothing but the missing number (C2's scoreboard). Disagree -> the
    station restarted WITHOUT announcing, or skipped, and the frame would have
    been lost whatever it carried. The model is stated in the row's own field
    notes because a report is only as honest as its assumptions.
    """
    return (vcc + refused + 1) & GCC_MAX


def vector_text() -> str:
    """The golden vectors as one line, for a console or a test failure message."""
    return "  ".join(f"{c}={''.join(f'{b:02x}' for b in wire)}" for c, wire in GOLDEN)
