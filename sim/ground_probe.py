"""Ground-client test driver: a COSMOS-role client against the gs_tcp gateway.

Proves the generic gateway end to end with zero per-message ground code:
streams raw CCSDS telemetry out of cFS on the BEACON port (:5050), injects an
OBC NOOP built from the EDS model on the COMMAND port (:5051), and verifies
both the EVS event packet and the OBC command counter increment in live
telemetry. Then the negative half: the same NOOP written to the beacon port
must change nothing — no counter move, and an EVS complaint — because the
gateway accepts commands on the uplink port only. Offsets and MsgIds come
from codegen/eds_model, the same source the COSMOS defs and gs_tcp table use.

(The witness was the bundle's HK app until the 2026-11-27 prebaked purge
retired it; the mission's own OBC housekeeping took over - same shape, and
closer to what an operator actually commands.)

Wire format note: CCSDS primary header + cFS time header are big-endian
(the message module encodes them); application payload fields are C struct
memory, i.e. target-native = little-endian on the x86 native build.
"""

from __future__ import annotations

import socket
import time
from pathlib import Path

from codegen.eds2cosmos import build_eds
from sim import gcc_link

REPO = Path(__file__).resolve().parents[1]
CFS = REPO / "cfs_mission/cFS"
MISSION_DEFS = REPO / "cfs_mission/mission/orrery_defs/eds"

OBC_NOOP_EID = 2  # obc_hk_events.h OBC_HK_NOOP_INF_EID
OBC_NOOP_FC = 0
GS_TCP_STRAY_RX_EID = 8  # gs_tcp_events.h GS_TCP_STRAY_RX_ERR_EID


def cfs_checksum(header_and_body_wo_checksum: bytes) -> int:
    """The cFE command checksum: 0xFF XOR-folded over the packet, the byte that makes it 0.

    Not the classic longitudinal sum. The pinned core computes
    `chksum = 0xFF; for byte in packet: chksum ^= byte` (cfe_msg_sechdr_checksum.c) and a
    stored image is valid when that fold lands on 0 - which is the same byte the law above
    writes. The distinction was measured, not read: the first ATS flight carried
    every composed entry with a sum-law checksum, and sc folded each one at the fire,
    refused it - "ATS Command Failed Checksum: Command #4 Skipped" - and aborted the
    sequence. Upstream's own staged image is the witness: SC_NOOP by SC (0x18A9) is
    `18 a9 c0 00 00 01 00 8f`, and 0xFF^0x18^0xa9^0xc0^0x00^0x00^0x01^0x00 = 0x8f.

    A stored image is the one command the craft judges on its own, later, without a
    ground station in the loop - so this byte is not decoration, and the ground has to
    compute the identical law or the sequencer silently refuses the mission's future.
    """
    chksum = 0xFF
    for byte in header_and_body_wo_checksum:
        chksum ^= byte
    return chksum


def build_cmd(msgid: int, funccode: int, payload: bytes = b"", seq: int = 0) -> bytes:
    """Assemble a cFS command: CCSDS primary + FC + checksum + payload."""
    body = bytearray([funccode, 0])
    body += payload
    length = len(body) - 1  # octets after primary header, minus 1
    head = msgid.to_bytes(2, "big") + (0x4000 | seq).to_bytes(2, "big") + length.to_bytes(2, "big")
    packet = bytearray(head) + body
    packet[7] = cfs_checksum(bytes(packet[:7]) + bytes(packet[8:]))
    return bytes(packet)


class GroundClient:
    """Length-framed CCSDS over TCP, speaking to the gs_tcp gateway.

    Two connections, mirroring the satellite: telemetry arrives on the beacon
    port, commands leave on the uplink port.

    Every command leaving this class carries the ground command count (COMMAND-COUNT,
    `sim/gcc_link.py`): four bytes ahead of the frame, stamped here and nowhere else,
    one counter per session. That is the single point the rung depends on - the count
    is stamped AT SEND, the only moment the ground knows it sent - and
    `tests/test_uplink_chokepoint.py` is what keeps it the single point.

    The counter starts at 1 for a new session and counts up. A *reconnect* therefore
    restarts it while the vehicle remembers the last count it heard: that is not a
    bug to hide, it is the failure resync exists for. The cure is explicit by
    ruling - pass ``resync_msgid`` (the EDS's GS_TCP_RESYNC msgid) or call
    ``resync()`` yourself; a session that says nothing is a session guessing, and
    the vehicle refuses guessers.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        tlm_port: int = 5050,
        cmd_port: int = 5051,
        resync_msgid: int | None = None,
    ) -> None:
        """Connect the downlink and uplink sessions to the gateway."""
        self.tlm = socket.create_connection((host, tlm_port), timeout=5)
        self.tlm.settimeout(1.0)
        self.cmd = socket.create_connection((host, cmd_port), timeout=5)
        self.tlm_port = tlm_port
        self._buf = b""
        self.gcc = 0  # the last count stamped on this session; 0 means "not yet"
        if resync_msgid is not None:
            # The opt-in the ruling named: a session that reconnects to a live
            # craft ANNOUNCES itself instead of silently restarting at 1. The
            # default stays silent-on-connect because a second hand guessing at
            # the counter must be REJECTED - the accident the rung exists to
            # prevent, not a bug to route around.
            self.resync(resync_msgid)

    def close(self) -> None:
        """Close both TCP sessions."""
        self.tlm.close()
        self.cmd.close()

    def recv_packet(self, deadline: float) -> bytes | None:
        """Return the next complete CCSDS packet, or None at the deadline."""
        while time.monotonic() < deadline:
            if len(self._buf) >= 6:
                total = int.from_bytes(self._buf[4:6], "big") + 7
                if len(self._buf) >= total:
                    pkt, self._buf = self._buf[:total], self._buf[total:]
                    return bytes(pkt)
            try:
                chunk = self.tlm.recv(65536)
            except TimeoutError:
                continue
            if not chunk:
                raise ConnectionError("gs_tcp closed the connection")
            self._buf += chunk
        return None

    def send_packet(self, data: bytes) -> None:
        """Inject one complete CCSDS command packet (uplink port), counted.

        The prefix is prepended here and not inside `build_cmd`, so every command
        definition, checksum and stored ATS row stays byte-identical: the count rides
        outside the frame it labels.
        """
        self.gcc = (self.gcc + 1) & gcc_link.MAX_COUNTER
        self.cmd.sendall(gcc_link.stamp(self.gcc) + data)

    def resync(self, msgid: int) -> int:
        """Announce this session's counter as the vehicle's new baseline.

        The frame is an ordinary stamped command - it leaves through
        ``send_packet``, so the door law holds and the announcement itself is
        numbered - but the vehicle treats GS_TCP_RESYNC as exempt: its tag
        BECOMES vcc, and this session's next frame (gcc + 1) lands. Returns the
        count announced, because the bench that heals should say what it healed
        to. The WARNING the craft fires names old and new; the pair is the
        receipt.
        """
        self.send_packet(build_cmd(msgid, 0))
        return self.gcc

    def send_replay(self, data: bytes, counter: int) -> None:
        """Write the same frame again under the count it already carried.

        The ONLY way a bench can prove the door refuses a duplicate: a real
        retransmission is the same four bytes plus the same frame, and nothing
        on the ground is allowed to invent that by re-calling send_packet
        (which would advance the counter - the whole point). Never touches
        self.gcc; named in the test that guards the door; nothing in a mission
        plan should ever call it.
        """
        self.cmd.sendall(gcc_link.stamp(counter) + data)

    def send_unstamped(self, data: bytes) -> None:
        """Write a command frame with NO ground count, on purpose.

        This exists for one reason: a bench has to be able to prove the vehicle
        *notices* an unstamped ground, the same way `send_on_beacon` exists to prove
        the beacon refuses. It is the door's second and only other outlet, it is
        named in the test that guards the door, and nothing in a mission plan should
        ever call it.
        """
        self.cmd.sendall(data)

    def send_on_beacon(self, data: bytes) -> None:
        """Write a command frame to the beacon port on purpose: it must not work."""
        self.tlm.sendall(data)


def main() -> int:
    """Run the ground round trip both ways; returns process exit code."""
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    obc_cmd = pkts["OBC_CMD"]
    obc_tlm = pkts["OBC_HK_TLM"]
    evs_evt = pkts["CFE_EVS_LONG_EVENT_MSG"]

    app_off = evs_evt.byte_offset(".AppName")
    eid_off = evs_evt.byte_offset(".EventID")
    msg_off = evs_evt.byte_offset(".Message")

    client = GroundClient()
    print(f"connected to gs_tcp, OBC_CMD msgid=0x{obc_cmd.msgid:04X}")

    seen_msgids: dict[int, int] = {}
    noop_event = False
    counter_before: int | None = None
    counter_after: int | None = None
    sent = False
    # OBC_HK_TLM emits every 1 s (sch_lab), and its CommandCounter moves
    # ONLY on a ground NOOP - the before/after pair is the whole proof.
    deadline = time.monotonic() + 60.0

    while time.monotonic() < deadline and not (noop_event and counter_after):
        pkt = client.recv_packet(min(deadline, time.monotonic() + 1.0))
        if pkt is None:
            continue
        msgid = int.from_bytes(pkt[:2], "big")
        seen_msgids[msgid] = seen_msgids.get(msgid, 0) + 1

        if msgid == obc_tlm.msgid:
            value = obc_tlm.wire_get(pkt, ".CommandCounter")
            if not sent:
                counter_before = value
            # Wait for the counter to actually move: the first packet after
            # sending can predate the injection landing on the bus.
            elif counter_after is None and counter_before is not None and value != counter_before:
                counter_after = value

        if not sent:
            # hold the NOOP until a counter baseline is on the books (firing
            # blind left counter_before None)
            if counter_before is not None and len(seen_msgids) >= 3:
                client.send_packet(build_cmd(obc_cmd.msgid, OBC_NOOP_FC))
                sent = True
                print("sent OBC NOOP via uplink :5051")
            continue

        if msgid == evs_evt.msgid:
            # payload bytes are target-native (little-endian on x86)
            app = pkt[app_off : app_off + 20].split(b"\x00")[0].decode(errors="replace")
            eid = int.from_bytes(pkt[eid_off : eid_off + 2], "little")
            text = pkt[msg_off:].split(b"\x00")[0].decode(errors="replace")
            if app == "OBC_HK" and eid == OBC_NOOP_EID:
                noop_event = True
                print(f"EVS event via TCP: [{app}/{eid}] {text}")

    # Negative half: the beacon port is a beacon. A command written there must
    # not reach the bus - the counter must freeze and EVS must complain once.
    stray_complaint = False
    stray_freeze_checked = False
    if counter_after is not None:
        client.send_on_beacon(build_cmd(obc_cmd.msgid, OBC_NOOP_FC, seq=1))
        print("sent OBC NOOP via beacon :5050 (must be refused)")
        stray_deadline = time.monotonic() + 30.0
        while time.monotonic() < stray_deadline and not (stray_complaint and stray_freeze_checked):
            pkt = client.recv_packet(min(stray_deadline, time.monotonic() + 1.0))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            if msgid == obc_tlm.msgid:
                value = obc_tlm.wire_get(pkt, ".CommandCounter")
                stray_freeze_checked = True
                if value > counter_after:
                    print(f"BEACON INJECTED A COMMAND: counter {counter_after} -> {value}")
                    counter_after = value  # fail below
            if msgid == evs_evt.msgid:
                app = pkt[app_off : app_off + 20].split(b"\x00")[0].decode(errors="replace")
                eid = int.from_bytes(pkt[eid_off : eid_off + 2], "little")
                if app == "GS_TCP" and eid == GS_TCP_STRAY_RX_EID:
                    stray_complaint = True
                    text = pkt[msg_off:].split(b"\x00")[0].decode(errors="replace")
                    print(f"EVS complaint via TCP: [{app}/{eid}] {text}")

    client.close()

    distinct = sorted(seen_msgids)
    print(
        f"distinct msgids streamed: {len(distinct)} -> "
        + ", ".join(f"0x{m:04X}(n={seen_msgids[m]})" for m in distinct[:12])
    )
    ok = (
        noop_event
        and counter_after is not None
        and counter_before is not None  # implied by both above being set; explicit for ty
        and len(distinct) >= 3
        and counter_after == counter_before + 1
        and stray_complaint
        and stray_freeze_checked
    )
    print(f"counter {counter_before} -> {counter_after}; noop event packet received: {noop_event}")
    print(f"beacon-port command refused with EVS complaint: {stray_complaint}")
    print("GROUND ROUND TRIP OK" if ok else "GROUND ROUND TRIP FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
