"""Contact-DOOR acceptance: the wire obeys the horizon, the bypass obeys the shell.

The bench client for scripts/check_contact.sh, watching what COSMOS sees -
the beacon TCP, the truth gateway's TCP, the uplink - plus the truth ZMQ
socket, which carries the source truth the doors sit in front of. The
contrast between those two views IS the bench: rows keep flowing on the
source while the wires go silent, and under force-link the wires flow while
the rows keep honestly reading out-of-contact.

Legs are scripted against SIM TIME (each row's own SimTimeS stamp, paced to
wall-clock 1:1), and the bypass toggles are issued the way an operator
issues them: ``bash scripts/fleet.sh link-gate chief <state>`` as a
subprocess - the shell is the control, the probe is only its stagehand.

The uplink legs grade RESPONSE, not refusal: a refused command produces no
answer BY CONSTRUCTION (that is the radio), so "refused" is proven on the
mission console (gs_tcp's loud EVS), which the bench script greps; what the
probe honestly grades is that answers ARRIVE at AOS and under force-link,
and never arrive in the dark.
"""

from __future__ import annotations

import argparse
import socket
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import zmq

from codegen.eds2cosmos import build_eds
from sim.contact_probe import (
    _SKY_AMBIENT_CAP_K,
    derive_system_temp_k,
    recompute_fspl_db,
    recompute_rx_power_dbw,
    tie_floor_s,
    tie_hardware,
)
from sim.fleet import Ports, ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.lockstep import TOPIC_TRUTH_CONTACT
from sim.truth_gateway import CONTACT_BYTES, CONTACT_FMT, GATE_FMT, TRUTH_HEADER_BYTES

TRUTH_CONTACT_ID, TRUTH_GATE_ID = 2, 3


@dataclass
class Watch:
    """Everything the probe saw, bucketed by the taps."""

    # (sim_t, visible, cnr, margin, dark, slant_range_km, rx_dbw, fspl_db)
    beacon_rows: list[tuple[float, int, float, float, int, float, float, float]] = field(
        default_factory=list
    )  # (sim_t, visible, cnr_db, margin_db, dark_code)
    beacon_count: int = 0
    hk_replies: int = 0
    truth_tcp_rows: int = 0
    gate_packets: list[tuple[int, int, int]] = field(default_factory=list)  # force,src,vis
    source_rows_dark: int = 0  # contact rows seen on ZMQ while the wires were closed
    last_packet: tuple[int, float | None] | None = None  # (msgid, sim_t) of the last read


class Doors:
    """The read side (three taps) and the one command wire, all pre-dialed."""

    def __init__(self, instance: int) -> None:
        """SUB before bind queues everything; TCP retries until the yard is up."""
        block = ports(instance)
        self._ctx = zmq.Context.instance()
        self.zmq = self._ctx.socket(zmq.SUB)
        self.zmq.connect(f"tcp://127.0.0.1:{block.truth}")
        self.zmq.setsockopt(zmq.SUBSCRIBE, b"")

        self.eds = build_eds(CFS, MISSION_DEFS)
        pkts = {p.name: p for p in self.eds.packets()}
        contact = pkts["BSK_LINK_CONTACT_STATE_TLM"]
        self._off_sim = contact.byte_offset(".SimTimeS")
        self._off_vis = contact.byte_offset(".Visible")
        self._off_cnr = contact.byte_offset(".CnrDb")
        self._off_margin = contact.byte_offset(".MarginDb")
        self._off_rng = contact.byte_offset(".SlantRangeKm")
        self._off_rx = contact.byte_offset(".RxPowerDbw")
        self._off_fspl = contact.byte_offset(".FsplDb")
        self._off_dark = contact.byte_offset(".DarkCode")
        self._contact_msgid = contact.msgid
        self._hk_msgid = pkts["FCS_HK_TLM"].msgid
        self._send_hk_msgid = pkts["FCS_SEND_HK"].msgid

        self._dial_deadline = time.monotonic() + 180.0
        self._truth_addr = ("127.0.0.1", block.truth_tcp)
        self._truth_sock = self._dial_truth()
        self._truth_buf = b""
        self.client = self._dial_ground(block)

        self.wire_open = False  # the probe's own model: has anything crossed?
        # Optional source-row recorder (the fade probe grades the full row
        # on the SOURCE - the wire it is grading never opens to show it).
        self.source_rows: list[tuple[float, int, float, float, int]] | None = None
        self.source_latest = 0.0  # sim time of the newest row on the SOURCE

    def _dial_truth(self) -> socket.socket:
        while True:
            try:
                sock = socket.create_connection(self._truth_addr, timeout=2)
                sock.setblocking(False)
                return sock
            except OSError:
                if time.monotonic() > self._dial_deadline:
                    raise
                time.sleep(0.5)

    def _dial_ground(self, block: Ports) -> GroundClient:
        """Open the beacon session (the mission's TCP listeners); retry till up."""
        while True:
            try:
                return GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
            except OSError:
                if time.monotonic() > self._dial_deadline:
                    raise
                time.sleep(0.5)

    def poll(self, w: Watch) -> None:
        """Drain all three read sides once; never block the choreography."""
        # 1. SOURCE truth (ZMQ): rows keep flowing no matter what the doors
        #    do - the honesty the bypass legs are graded against.
        while True:
            try:
                topic, payload = self.zmq.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                break
            if topic == TOPIC_TRUTH_CONTACT and len(payload) == CONTACT_BYTES:
                sim_t, _f, visible, _el, _rng, cnr, margin, _rx, _fspl, dark = struct.unpack(
                    CONTACT_FMT, payload
                )
                self.source_latest = sim_t
                if self.source_rows is not None:
                    self.source_rows.append((sim_t, int(visible), cnr, margin, int(dark)))
                if not self.wire_open and not visible:
                    w.source_rows_dark += 1
        # 2. the beacon: CCSDS frames through the ground client. Offsets come
        #    from the generated model, which counts the packet headers.
        while True:
            pkt = self.client.recv_packet(time.monotonic() + 0.02)
            if pkt is None:
                break
            w.beacon_count += 1
            msgid = int.from_bytes(pkt[:2], "big")
            if msgid == self._contact_msgid:
                row = (
                    struct.unpack_from("<d", pkt, self._off_sim)[0],
                    int(struct.unpack_from("<Q", pkt, self._off_vis)[0]),
                    struct.unpack_from("<d", pkt, self._off_cnr)[0],
                    struct.unpack_from("<d", pkt, self._off_margin)[0],
                    int(struct.unpack_from("<Q", pkt, self._off_dark)[0]),
                    struct.unpack_from("<d", pkt, self._off_rng)[0],
                    struct.unpack_from("<d", pkt, self._off_rx)[0],
                    struct.unpack_from("<d", pkt, self._off_fspl)[0],
                )
                w.beacon_rows.append(row)
                w.last_packet = (msgid, row[0])
            elif msgid == self._hk_msgid:
                w.hk_replies += 1
                w.last_packet = (msgid, None)
            else:
                w.last_packet = (msgid, None)
        # 3. the truth TCP (what COSMOS dials): [id][rsv][u16 len] + payload
        try:
            self._truth_buf += self._truth_sock.recv(65536)
        except OSError:  # non-blocking: no data is the normal answer
            pass
        while len(self._truth_buf) >= TRUTH_HEADER_BYTES:
            pid, _rsv, ln = struct.unpack_from(">BBH", self._truth_buf)
            total = TRUTH_HEADER_BYTES + ln
            if len(self._truth_buf) < total:
                break
            payload = self._truth_buf[TRUTH_HEADER_BYTES:total]
            self._truth_buf = self._truth_buf[total:]
            if pid == TRUTH_CONTACT_ID and ln == CONTACT_BYTES:
                w.truth_tcp_rows += 1
            elif pid == TRUTH_GATE_ID and ln == 48:
                force, src, vis, _t, _rows, _drops = struct.unpack(GATE_FMT, payload)
                w.gate_packets.append((int(force), int(src), int(vis)))

    def send_hk_pull(self, note: str) -> None:
        """Demand evidence: the burn bench's law - HK is PULLED."""
        self.client.send_packet(build_cmd(self._send_hk_msgid, 0))
        print(f"  [{note}] FCS_SEND_HK uplinked", flush=True)


def link_gate(veh: str, state: str, note: str) -> None:
    """THE control, invoked exactly as an operator invokes it."""
    out = subprocess.run(
        ["bash", "scripts/fleet.sh", "link-gate", veh, state, note],
        capture_output=True,
        text=True,
        check=True,
    )
    print("  " + out.stdout.strip().replace("\n", "\n  "), flush=True)


def main(argv: list[str] | None = None) -> int:
    """Fly the five legs and print the door's verdict."""
    ap = argparse.ArgumentParser(description="contact-door acceptance client")
    ap.add_argument("--instance", type=int, default=0)
    ap.add_argument("--vehicle", default="chief")
    ap.add_argument(
        "--scenario",
        default="sim/scenarios/contact_door.toml",
        help="the TOML the plant flies: the declared floor is read from it",
    )
    ap.add_argument("--station", default="bench_gate", help="the tied site")
    ap.add_argument("--aos-s", type=float, default=19.8, help="predicted AOS")
    ap.add_argument("--los-s", type=float, default=67.0, help="predicted LOS")
    ap.add_argument("--engage-s", type=float, default=76.0, help="bypass engage (sim)")
    ap.add_argument("--release-s", type=float, default=95.0, help="bypass release (sim)")
    args = ap.parse_args(argv)

    doors = Doors(args.instance)
    w = Watch()
    fails: list[str] = []

    def require(cond: bool, verdict: str) -> None:
        print(verdict if cond else f"FAIL: {verdict}", flush=True)
        if not cond:
            fails.append(verdict)

    def pump(until_sim: float, slack: float = 30.0) -> None:
        """Poll until SOURCE truth reaches a sim time; wall-guarded."""
        horizon = time.monotonic() + max(5.0, until_sim - doors.source_latest + slack)
        while time.monotonic() < horizon and doors.source_latest < until_sim:
            doors.poll(w)
            time.sleep(0.01)

    def silent(seconds: float) -> bool:
        """True iff the beacon carries nothing new for a full wall window.

        A failed leg prints its receipt (msgid, and the sim time if the
        packet was a row): a wire that refuses to go silent should say
        which wire lied, at what sim time, instead of leaving the bench
        to reconstruct it from two days of logs.
        """
        doors.poll(w)
        mark, horizon = w.beacon_count, time.monotonic() + seconds
        while time.monotonic() < horizon:
            doors.poll(w)
            if w.beacon_count > mark:
                msgid, sim_t = w.last_packet or (0, None)
                spoke = f"sim t={sim_t:.1f} s" if sim_t is not None else "not a row"
                print(f"  wire still spoke: msgid 0x{msgid:04X} ({spoke})")
                return False
            time.sleep(0.02)
        return True

    print(
        f"doors pre-dialed; geometry: AOS {args.aos_s}s LOS {args.los_s}s "
        f"(bypass engages {args.engage_s}s, releases {args.release_s}s)",
        flush=True,
    )

    # LEG 1 - the dark before AOS: no beacon rows, and a pulled HK that
    # never comes back (during a blackout the uplink IS the refused thing).
    doors.send_hk_pull("dark, pre-AOS")
    pump(args.aos_s - 6)
    require(not w.beacon_rows, f"dark before AOS: no beacon rows ({len(w.beacon_rows)} seen)")
    require(w.hk_replies == 0, "uplink in the dark: SEND_HK went unanswered")

    # LEG 2 - real AOS: the wire opens BY ITSELF, the first row announces
    # contact at the predicted instant, and an HK pull is now answered.
    # GROUND-LINK(c): and because THIS bench carries a live tie, the same
    # wire that says IN CONTACT must also MEASURE. The floor is read from
    # the same TOML the world read (contact_probe.tie_floor_s, the station-
    # geometry rule again), so probe and plant cannot disagree about what
    # was declared. A zero tail on a lit row here means the budget never
    # reached the graph; a margin that is not CNR minus the floor means
    # the world decided for itself.
    pump(args.aos_s + 8)
    lit = [r for r in w.beacon_rows if r[0] >= args.aos_s - 4]
    require(bool(lit) and lit[0][1] == 1, f"AOS opens the wire: first lit row {lit[:1]}")
    require(
        bool(lit) and abs(lit[0][0] - args.aos_s) <= 6.0,
        f"AOS at sim t={lit[0][0]:.1f} s, geometry predicted {args.aos_s} s"
        if lit
        else "AOS rows never arrived",
    )
    before = w.hk_replies
    floor = tie_floor_s(Path(args.scenario), args.station)
    floor_db = floor if floor is not None else 0.0
    require(
        floor is not None,
        f"{args.scenario} declares no [[spacecraft.link]] tie for "
        f"{args.station!r} - this bench radios its site",
    )
    lit_rows = [r for r in lit if r[1] == 1]
    require(bool(lit_rows), "wired rows include a lit row")
    require(
        all(r[2] > 0.0 for r in lit_rows),
        "lit rows MEASURE: CNR off the budget, never the zero sentinel",
    )
    require(
        all(abs(r[3] - (r[2] - floor_db)) < 1e-9 for r in lit_rows),
        f"margin IS CNR minus the declared floor ({floor_db} dB)",
    )
    require(
        all(r[4] == 0 for r in lit_rows),
        "a lit, margin-positive row says LINK (why-dark 0)",
    )
    # INDEPENDENT POWER RECOMPUTE (the step-(c) promise, rung (c) step 5):
    # the probe now re-adds the link budget itself from what the TOML
    # DECLARED and grades the wire against its own arithmetic - the module
    # is never consulted. FSPL is pure geometry on the row's own range;
    # RxPower is the declared hardware re-summed; the noise the module owns
    # (sky, ambient - its opinion, not a lie) is only graded PHYSICAL, and
    # the implied system temperature is printed as testimony: a real sky
    # riding on the declared receiver is what a link budget is FOR.
    hw = tie_hardware(Path(args.scenario), args.station)
    require(
        hw is not None,
        f"the tie's radio is DECLARED for {args.station} (probe and world share the TOML)",
    )
    if hw is not None:  # the require above has already failed the bench if not
        fspl_drift = [
            (r[0], r[7], recompute_fspl_db(r[5], hw["freq_hz"]))
            for r in lit_rows
            if abs(r[7] - recompute_fspl_db(r[5], hw["freq_hz"])) > 0.05
        ]
        require(
            not fspl_drift,
            f"FSPL re-derived from declared frequency + the row's own range agrees "
            f"(drift rows: {fspl_drift[:2]})",
        )
        rx_drift = [
            (r[0], r[6], recompute_rx_power_dbw(hw, r[7]))
            for r in lit_rows
            if abs(r[6] - recompute_rx_power_dbw(hw, r[7])) > 0.05
        ]
        require(
            not rx_drift,
            f"RxPower = declared EIRP + G_rx - FSPL, re-added by the probe "
            f"(drift rows: {rx_drift[:2]})",
        )
        t_sys = [derive_system_temp_k(r[6], r[2], hw["rx_bandwidth_hz"]) for r in lit_rows]
        require(
            all(
                hw["rx_noise_temp_k"] <= x <= hw["rx_noise_temp_k"] + _SKY_AMBIENT_CAP_K
                for x in t_sys
            ),
            f"noise is PHYSICAL: implied T_S {min(t_sys):.0f}..{max(t_sys):.0f} K over the "
            f"declared receiver {hw['rx_noise_temp_k']:.0f} K (a real sky rides the budget)",
        )
    doors.send_hk_pull("lit, in contact")
    pump(args.aos_s + 14)
    require(w.hk_replies > before, "uplink at AOS LANDS: HK answered")
    doors.wire_open = True  # from here, source rows arriving while the wire
    # is closed again would mean the door leaked - or lied.

    # LEG 3 - real LOS: the last delivered row is lit near the predicted
    # crossing, then the beacon goes dark on its own and stays dark.
    pump(args.los_s + 5)
    doors.wire_open = False  # the wire is closed; dark-source rows now count
    last_lit = max((r[0] for r in w.beacon_rows), default=-1.0)
    require(
        abs(last_lit - args.los_s) <= 6.0,
        f"LOS silences the wire: last beacon row at sim t={last_lit:.1f} s "
        f"(predicted {args.los_s} s)",
    )
    require(silent(6.0), "the beacon stays dark after LOS (6 s of true silence)")
    at = w.hk_replies
    doors.send_hk_pull("dark, pre-bypass")
    pump(args.engage_s - 1)
    require(w.hk_replies == at, "uplink in the dark stays unanswered (console EVS says REFUSED)")

    # LEG 4 - force-link engages MID-DARK: the wire resumes within a
    # second-ish, every row it carries reads visible=0, and the gateway's
    # own packet signs force=1 / source=file / visible=0.
    rows_before, src_before, tcp_before = len(w.beacon_rows), w.source_rows_dark, w.truth_tcp_rows
    link_gate(args.vehicle, "force-link", "check_contact engage leg")
    resume_by = time.monotonic() + 8.0
    while time.monotonic() < resume_by and len(w.beacon_rows) == rows_before:
        doors.poll(w)
        time.sleep(0.02)
    fresh = w.beacon_rows[rows_before:]
    require(bool(fresh), "force-link ENGAGED: the beacon resumed while still out of contact")
    require(bool(fresh) and all(r[1] == 0 for r in fresh), "and the rows still read VISIBLE=0")
    require(
        all(r[2] > 0.0 for r in fresh),
        "dark rows still MEASURE: the budget is blind to the horizon, the row is not",
    )
    require(
        all(r[4] == 1 for r in fresh),
        "dark rows name the horizon (why-dark 1), margin be damned",
    )
    pump(args.engage_s + 6)
    require(
        w.source_rows_dark > src_before,
        "the world kept speaking to the SOURCE all through the dark",
    )
    require(
        any(f == 1 and s == 2 and v == 0 for f, s, v in w.gate_packets),
        f"gateway packet signs FORCE=1 source=file visible=0 ({w.gate_packets[-2:]})",
    )
    require(
        w.truth_tcp_rows > tcp_before,
        f"the truth TCP (COSMOS's view) resumed too ({w.truth_tcp_rows} rows total)",
    )
    at = w.hk_replies
    doors.send_hk_pull("force-linked")
    pump(args.engage_s + 12)
    require(w.hk_replies > at, "uplink LANDS under force-link")

    # LEG 5 - release: the cut re-forms, and the indicator goes silent with
    # the wire (its absence is the honest reading of enforce-out-of-contact).
    link_gate(args.vehicle, "enforce", "check_contact release leg")
    # The door re-reads the flag at housekeeping cadence (about 1 Hz, its
    # documented law), so a row or two may legally finish the second the
    # flag was written: the law this leg grades is the RE-CUT - enforced
    # dark has begun and then holds - not a flag-instant vacuum the door
    # is not allowed to promise. Advance past a few sim seconds of
    # enforced dark, drain the pipe, then demand true silence.
    pump(args.release_s + 3)
    require(silent(8.0), "force-link RELEASED: the wire re-cut (8 s of silence)")
    doors.poll(w)
    gate_after = len(w.gate_packets)
    time.sleep(3.0)
    doors.poll(w)
    require(len(w.gate_packets) == gate_after, "the indicator went silent with the wire")

    print(
        f"  rows in the dark on the source: {w.source_rows_dark}; "
        f"beacon rows delivered: {len(w.beacon_rows)}; gate packets: {len(w.gate_packets)}"
    )
    if fails:
        print(f"CONTACT DOOR VERDICT: FAIL ({len(fails)})")
        return 1
    print("CONTACT DOOR VERDICT: PASS - the wire obeys the horizon, the bypass obeys the shell")
    return 0


if __name__ == "__main__":
    sys.exit(main())
