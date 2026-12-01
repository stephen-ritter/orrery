"""Truth gateway framing tests: the ground header is a contract.

No sockets here - the gateway's wire shape is what COSMOS's length protocol
and the generated defs were both written against, so it is pinned directly:
[packet id][reserved][u16 BE length = octets after header] + opaque payload.
"""

from __future__ import annotations

import struct
from pathlib import Path

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_GATE_PACKET_ID,
    TRUTH_HEADER_BYTES,
    TRUTH_PACKET_ID,
)
from sim.fleet import truth_target
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT
from sim.truth_gateway import PACKET_IDS, build_frame, gate_open, read_gate_flag

TRUTH_PAYLOAD_BYTES = 176  # BSK_LINK/TruthState: 22 LE f64 (14 orbit + burn + fuel ledgers)
CONTACT_PAYLOAD_BYTES = 80  # BSK_LINK/ContactState: verdict five + RF tail five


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
    assert len(frame) == TRUTH_HEADER_BYTES + CONTACT_PAYLOAD_BYTES == 84
    packet_id, reserved, length = struct.unpack_from(">BBH", frame)
    assert packet_id == TRUTH_CONTACT_PACKET_ID == 2  # def: PACKET_ID 8 UINT 2
    assert reserved == 0
    assert length == CONTACT_PAYLOAD_BYTES
    assert frame[TRUTH_HEADER_BYTES:] == payload


def test_truth_topics_map_exactly_to_the_def_packet_ids() -> None:
    """The gateway stamps from the topic; the defs stamp from the same numbers.

    Only TWO topics exist: id 3 (GATE_STATE_TLM) is the gateway's own packet,
    generated here, never topic-routed - so it must NOT appear in this map.
    """
    assert PACKET_IDS == {
        TOPIC_TRUTH: TRUTH_PACKET_ID,
        TOPIC_TRUTH_CONTACT: TRUTH_CONTACT_PACKET_ID,
    }
    assert TRUTH_GATE_PACKET_ID == 3
    assert TRUTH_GATE_PACKET_ID not in PACKET_IDS.values()


class TestGateLaw:
    """The door law the beacon gate runs in C, pinned here in Python."""

    def test_unarmed_link_or_bypassed_opens_and_nothing_else(self) -> None:
        """Three doors open it - and only the verdict-plus-default closes it.

        (GROUND-LINK c) The verdict is now the world's why-dark: LINK
        opens, BOTH darknesses shut, and an unknown code obeys as dark -
        only zero opens a door. The fail-open before the first row is the
        ABSENCE law, kept deliberately (the step-(c) design decision, not
        an accident): a vehicle without
        a referenced station ships no rows by design, and a door that shut
        without a verdict would cut every station-less truth stream the
        fleet twins and the digest anchors fly. A dead world is a bench
        question - plant liveness - not a door that guesses.
        """
        assert gate_open(False, 2, False)  # unarmed: always-on wire, even at a code
        assert gate_open(True, 0, False)  # LINK: the world says the sky is enough
        assert not gate_open(True, 1, False)  # BELOW HORIZON: rung (b)'s shut
        assert not gate_open(True, 2, False)  # BELOW MARGIN: rung (c)'s new shut
        assert not gate_open(True, 3, False)  # beyond the dictionary: obey the number
        assert gate_open(True, 2, True)  # force-linked against the verdict

    def test_flag_precedence_absence_is_silence_and_garbage_is_enforce(
        self, tmp_path: Path
    ) -> None:
        """A missing file falls through; a present file SPEAKS.

        And garbage speaks 'enforce' - forgetting can only make the bench
        more honest.
        """
        assert read_gate_flag("") == (False, False)  # no path configured
        assert read_gate_flag(str(tmp_path / "absent")) == (False, False)  # absent
        lit = tmp_path / "link_gate"
        lit.write_text("force-link\nritters@bench 2026-11-30T12:00:00\n")
        assert read_gate_flag(str(lit)) == (True, True)
        lit.write_text("enforce\n")
        assert read_gate_flag(str(lit)) == (False, True)
        lit.write_text("banana\n")  # unparsable: present, and says enforce
        assert read_gate_flag(str(lit)) == (False, True)
        lit.write_text("")  # empty file: present, says nothing -> enforce
        assert read_gate_flag(str(lit)) == (False, True)
        lit.chmod(0)
        assert read_gate_flag(str(lit)) == (False, False)  # unreadable: absence


def test_truth_target_rule_is_stable_across_rename_input() -> None:
    """The derive-rule survives whatever a vehicle's flight target is named."""
    assert truth_target("SAT_CHIEF") == "TRUTH_CHIEF"
    assert truth_target("SAT_DEPUTY") == "TRUTH_DEPUTY"
    # a vehicle whose target never carried the SAT_ prefix keeps its name:
    assert truth_target("OBC3") == "TRUTH_OBC3"
