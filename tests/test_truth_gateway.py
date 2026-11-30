"""Truth gateway framing tests: the ground header is a contract.

No sockets here - the gateway's wire shape is what COSMOS's length protocol
and the generated defs were both written against, so it is pinned directly:
[packet id][reserved][u16 BE length = octets after header] + opaque payload.
"""

from __future__ import annotations

import struct

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_HEADER_BYTES,
    TRUTH_PACKET_ID,
)
from sim.fleet import truth_target
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT
from sim.truth_gateway import PACKET_IDS, build_frame

TRUTH_PAYLOAD_BYTES = 176  # BSK_LINK/TruthState: 22 LE f64 (14 orbit + burn + fuel ledgers)
CONTACT_PAYLOAD_BYTES = 40  # BSK_LINK/ContactState: 5 scalars (contact rung)


def test_frame_header_matches_the_generated_def_and_protocol() -> None:
    """The one header every reader agrees on: def, length protocol, wire."""
    payload = bytes(range(TRUTH_PAYLOAD_BYTES))
    frame = build_frame(payload)
    assert len(frame) == TRUTH_HEADER_BYTES + TRUTH_PAYLOAD_BYTES == 180
    packet_id, reserved, length = struct.unpack_from(">BBH", frame)
    assert packet_id == TRUTH_PACKET_ID == 1  # def: APPEND_ID_ITEM PACKET_ID 8 UINT 1
    assert reserved == 0  # def: HEADER_RESERVED "zero on the wire"
    # length_protocol read: total = field + 4  <=>  field = octets after header
    assert length == TRUTH_PAYLOAD_BYTES
    assert frame[TRUTH_HEADER_BYTES:] == payload  # payload forwarded OPAQUE


def test_contact_frame_shares_the_framing_and_brings_its_own_id() -> None:
    """The verdict frame: same 4-byte contract, packet id 2, payload opaque."""
    payload = bytes(range(CONTACT_PAYLOAD_BYTES))
    frame = build_frame(payload, TRUTH_CONTACT_PACKET_ID)
    assert len(frame) == TRUTH_HEADER_BYTES + CONTACT_PAYLOAD_BYTES == 44
    packet_id, reserved, length = struct.unpack_from(">BBH", frame)
    assert packet_id == TRUTH_CONTACT_PACKET_ID == 2  # def: PACKET_ID 8 UINT 2
    assert reserved == 0
    assert length == CONTACT_PAYLOAD_BYTES
    assert frame[TRUTH_HEADER_BYTES:] == payload


def test_truth_topics_map_exactly_to_the_def_packet_ids() -> None:
    """The gateway stamps from the topic; the defs stamp from the same numbers."""
    assert PACKET_IDS == {
        TOPIC_TRUTH: TRUTH_PACKET_ID,
        TOPIC_TRUTH_CONTACT: TRUTH_CONTACT_PACKET_ID,
    }


def test_truth_target_rule_is_stable_across_rename_input() -> None:
    """The derive-rule survives whatever a vehicle's flight target is named."""
    assert truth_target("SAT_CHIEF") == "TRUTH_CHIEF"
    assert truth_target("SAT_DEPUTY") == "TRUTH_DEPUTY"
    # a vehicle whose target never carried the SAT_ prefix keeps its name:
    assert truth_target("OBC3") == "TRUTH_OBC3"
