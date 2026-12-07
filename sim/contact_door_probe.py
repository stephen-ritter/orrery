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

COMMAND-COUNT C3: the door and the count law, in the same flight
----------------------------------------------------------------
This probe speaks through `GroundClient`, so since C0 every frame it writes has
carried a ground command count - and this bench has been firing frames into a
blackout since before the count existed. The two laws were each witnessed
separately (`command-count` flies the arithmetic entirely in contact; the legs
below flew the horizon) and never together. The pairing has three consequences
that only a door can show, and they are graded off the craft's own ledger
(`GS_TCP_VCC_TLM`):

  * A SWALLOW IS NOT A REFUSAL. Frames fired into the dark reach the ground
    station's socket and die at the door, ahead of the count law: no accept, no
    reject, no resync. The dark's numbers must be ZERO in the ledger, whatever
    the ground's own counter got up to - the ground pays a count for a frame
    nobody read, and the craft's window does not move.
  * YOU CANNOT RE-BASELINE A LINK YOU CANNOT REACH. A RESYNC aimed at a blackout
    is swallowed like any other frame. It must not re-baseline: the proof is the
    row that answers the NEXT, in-contact heal, which counts one resync, not two.
  * THE FIRST FRAME OUT OF THE DARK IS AN ORDINARY FRAME. The silence does not
    quietly advance either window, so the frame that follows it is subject to the
    plain law - and after a dark the ground's counter has run ahead, so that
    frame is OUT OF WINDOW and dies. And the craft lets the ground see it happen:
    `gs_tcp` publishes the ledger on a cadence (`GS_TCP_VCC_ROW_SECS`, five
    seconds, plus a boot row and an answer to SEND_VCC/RESYNC), so an operator
    who has run ahead READS the refusal and then heals, instead of guessing. That
    cadence is the reason the cure is usable at all.

WHAT A RECEIPT IS, AND WHAT IT IS NOT. A housekeeping row is not one. The
mission scheduler (`orrery_defs/tables/sch_lab_table.c`) polls `FCS_SEND_HK`
ONBOARD every 7.8 seconds, so `FCS_HK_TLM` reaches the beacon whether or not the
ground's frame was ever obeyed - and it does so without touching the ledger,
because it never came through `gs_tcp`. This bench graded "HK answered" as
evidence of an obeyed uplink for its entire life; C3 caught the lie with the two
craft witnesses disagreeing (an HK row arrived while `Accepted` sat still), and
the legs below take their receipts from `Accepted`, using the HK stream only for
what it honestly shows - that the craft is alive. `tests/test_gcc_door.py` holds
the rule so the old evidence cannot be reinstated by someone improving a message.

ONE ASSUMPTION, STATED WHERE IT IS GRADED: this session is the only ground on
the craft's uplink for the length of the flight. The yard's COSMOS station can
dial the same port block while a bench owns it; it writes nothing unsolicited,
and resync is never automatic (C1 ruling ii), so the ledger's `Accepted` and
`GccStation` columns are the witness that the assumption held - a foreign ground
would show up there and take its receipt from this bench, not a silent pass.
"""

from __future__ import annotations

import argparse
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import zmq

from codegen.eds2cosmos import build_eds
from sim import gcc_link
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
    hk_rows: int = 0  # the scheduler AND a pull drive this stream: liveness, not a receipt
    hk_answers: int = 0  # rows that MOVED the command watermark: a pull's receipts
    truth_tcp_rows: int = 0
    gate_packets: list[tuple[int, int, int]] = field(default_factory=list)  # force,src,vis
    source_rows_dark: int = 0  # contact rows seen on ZMQ while the wires were closed
    last_packet: tuple[int, float | None] | None = None  # (msgid, sim_t) of the last read
    # COMMAND-COUNT: every GS_TCP_VCC_TLM row, in arrival order, as the craft's
    # own ledger. The row is PULLED (SEND_VCC) or answered by a RESYNC's own
    # dispatch, so a row's presence is itself evidence that a frame was obeyed.
    # A pull's answer is graded the same way the burn bench grades its own: an
    # FCS_HK_TLM row ARRIVES only as the reply to FCS_SEND_HK (one publish site,
    # one command, pinned in tests/test_gcc_door.py), so a row is a receipt.
    ledger_rows: list[dict[str, int]] = field(default_factory=list)

    LEDGER_FIELDS = (
        "vcc",
        "accepted",
        "rej_tagged",
        "rej_bare",
        "station_next",
        "gcc_station",
        "gcc_lost",
        "resyncs",
        "law",
    )

    @property
    def ledger(self) -> dict[str, int] | None:
        """The newest ledger the wire has reported, or None while it never has."""
        return self.ledger_rows[-1] if self.ledger_rows else None

    def ledger_line(self, row: dict[str, int] | None) -> str:
        """One row as the operator reads it: the whole account on one line."""
        if row is None:
            return "no ledger row yet"
        return " ".join(f"{name}={row[name]}" for name in self.LEDGER_FIELDS)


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
        self._fcs_hk = pkts["FCS_HK_TLM"]
        # COMMAND-COUNT: the two commands this probe needs to speak the count law
        # (a heal, and a pull of the account) and the row that carries it. The
        # msgids come from the EDS, never from a number typed from memory.
        self._gs_cmd_msgid = pkts["GS_TCP_CMD"].msgid
        self._resync_msgid = pkts["GS_TCP_RESYNC"].msgid
        self._vcc_msgid = pkts["GS_TCP_VCC_TLM"].msgid
        self._vcc_tlm = pkts["GS_TCP_VCC_TLM"]
        self.SEND_VCC_FC = 1  # gs_tcp.xml: FC 1 asks for one fresh row now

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
                w.hk_rows += 1
                w.last_packet = (msgid, None)
            elif msgid == self._vcc_msgid:
                w.ledger_rows.append(self._ledger_row(pkt))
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

    def _ledger_row(self, pkt: bytes) -> dict[str, int]:
        """One GS_TCP_VCC_TLM row, read through the model: the craft's account."""
        g = self._vcc_tlm.wire_get
        return {
            "vcc": int(g(pkt, ".Vcc")),
            "accepted": int(g(pkt, ".Accepted")),
            "rej_tagged": int(g(pkt, ".RejectedTagged")),
            "rej_bare": int(g(pkt, ".RejectedBare")),
            "station_next": int(g(pkt, ".StationNext")),
            "gcc_station": int(g(pkt, ".GccStation")),
            "gcc_lost": int(g(pkt, ".GccLost")),
            "resyncs": int(g(pkt, ".Resyncs")),
            "law": int(g(pkt, ".Enforcement")),
        }

    def send_hk_pull(self, note: str) -> int:
        """Demand evidence: the burn bench's law - HK is PULLED.

        Returns the count the frame left with. The door's ledger speaks in
        numbers, so a bench that means to grade it has to say what it stamped.
        """
        self.client.send_packet(build_cmd(self._send_hk_msgid, 0))
        print(f"  [{note}] FCS_SEND_HK uplinked (gcc={self.client.gcc})", flush=True)
        return self.client.gcc

    def heal(self, note: str) -> int:
        """Re-baseline the window - the operator's cure, the exempt command.

        `GroundClient.resync` writes GS_TCP_RESYNC as an ordinary STAMPED frame
        (the door law stands over the heal too: a blackout swallows it, which is
        what the dark legs grade) and the craft lets its tag BECOME vcc. The
        resync's own dispatch then answers with a fresh ledger row, so the cure
        is also the reading: what the operator heals to is what the operator
        sees, in the same frame.
        """
        announced = self.client.resync(self._resync_msgid)
        print(f"  [{note}] GS_TCP_RESYNC uplinked: window announced at gcc={announced}", flush=True)
        return announced

    def pull_ledger(self, note: str) -> int:
        """Ask for the account: an ordinary counted frame, so it lands IN WINDOW only.

        This is the ground going blind on purpose: out of the window the ask is
        refused and no row comes back, which is the operator's experience and
        the reason the heal, not the ask, is the way to read a damaged window.
        """
        self.client.send_packet(build_cmd(self._gs_cmd_msgid, self.SEND_VCC_FC))
        print(f"  [{note}] GS_TCP_CMD/SEND_VCC uplinked (gcc={self.client.gcc})", flush=True)
        return self.client.gcc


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

    def wait_ledger(
        mark: int, want: Callable[[dict[str, int]], bool], timeout: float = 20.0
    ) -> list[dict[str, int]]:
        """Poll until a ledger NEWER than `mark` satisfies `want`, or the window closes.

        The row stream is on a five-second cadence the ground does not own, so a row
        can be published a moment before the craft acts on the last frame. The bench
        waits for the row that tells the truth about its own command, not merely for
        the next one - a receipt read too early is a red gate about arithmetic that
        was never wrong.
        """
        horizon = time.monotonic() + timeout
        while time.monotonic() < horizon:
            doors.poll(w)
            rows = w.ledger_rows[mark:]
            if rows and want(rows[-1]):
                return rows
            time.sleep(0.02)
        return w.ledger_rows[mark:]

    print(
        f"doors pre-dialed; geometry: AOS {args.aos_s}s LOS {args.los_s}s "
        f"(bypass engages {args.engage_s}s, releases {args.release_s}s)",
        flush=True,
    )

    # LEG 1 - the dark before AOS: no beacon rows, and a pulled HK that
    # never comes back (during a blackout the uplink IS the refused thing).
    # C3: that frame is a STAMPED frame, and it is what the count law gets
    # graded against first - the ground paid a number for a command nobody read,
    # and the craft's window must not have moved by one.
    dark_gcc = doors.send_hk_pull("dark, pre-AOS")
    pump(args.aos_s - 6)
    require(not w.beacon_rows, f"dark before AOS: no beacon rows ({len(w.beacon_rows)} seen)")
    require(
        w.hk_rows == 0,
        "uplink in the dark: SEND_HK went unanswered - and the door silences the whole "
        "downlink, the scheduler's housekeeping stream included",
    )
    require(not w.ledger_rows, "the ledger is telemetry too: the dark carries no count row")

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
    before = w.hk_rows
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
    # C3, LEG 2a - the window at AOS, opened the operator's way. This probe has
    # already spent `dark_gcc` count(s) into the blackout and the door swallowed
    # them AHEAD of the count law, so the account the first heal returns has to
    # read zero where the dark should have left nothing behind: a swallow is not
    # a refusal. RESYNC is the exempt command, so this reading works whatever the
    # dark did to the arithmetic - which is what makes it the witness rather than
    # another victim of the accident it is grading.
    mark = len(w.ledger_rows)
    announced = doors.heal("lit, at AOS")
    pump(args.aos_s + 12)
    rows = wait_ledger(mark, lambda r: r["vcc"] == announced and r["resyncs"] == 1)
    require(bool(rows), f"the heal at AOS answers a ledger row (announced gcc={announced})")
    if rows:
        first = rows[-1]
        print(f"  ledger at the AOS heal: {w.ledger_line(first)}", flush=True)
        require(first["law"] == 1, "the row declares the law strict (Enforcement=1)")
        require(
            first["vcc"] == announced,
            f"the heal moved the window to what was announced "
            f"(vcc={first['vcc']}, announced gcc={announced})",
        )
        require(first["resyncs"] == 1, f"one resync on the account so far ({first['resyncs']})")
        require(
            first["accepted"] == 0,
            f"a swallow is not a refusal: {dark_gcc} stamped send(s) into the dark left "
            f"accepted={first['accepted']} and vcc untouched",
        )
        require(
            first["rej_tagged"] == 0 and first["rej_bare"] == 0,
            f"the dark charged nothing to the reject ledger either "
            f"(tagged={first['rej_tagged']} bare={first['rej_bare']})",
        )
        require(
            first["gcc_lost"] == 0,
            f"nothing refused out of window yet (gcc_lost={first['gcc_lost']})",
        )
        require(
            first["gcc_station"] == 0,
            "this ground never writes bare, and nothing else wrote either "
            f"(gcc_station={first['gcc_station']})",
        )
        require(
            first["station_next"] == announced + 1,
            f"the heal re-anchors the station's shadow (station_next={first['station_next']}, "
            f"announced={announced})",
        )

    # C3, LEG 2b - and the first frame IN WINDOW after the heal lands. The receipt
    # is the ledger's `Accepted`, NOT the arrival of a housekeeping row: the
    # mission scheduler polls FCS_SEND_HK onboard every 7.8 s, so an HK row says
    # the craft is alive and says nothing about whose command it answered.
    mark = len(w.ledger_rows)
    pulled = doors.send_hk_pull("lit, in window")
    pump(args.aos_s + 18)
    rows = wait_ledger(mark, lambda r: r["vcc"] == pulled)
    require(bool(rows), f"the ledger streams on its own cadence: a row came after gcc={pulled}")
    if rows:
        landed = rows[-1]
        require(
            landed["accepted"] == 1 and landed["vcc"] == pulled,
            f"the receipt is the ledger: accepted={landed['accepted']} vcc={landed['vcc']} "
            f"for gcc={pulled}",
        )
    require(
        w.hk_rows > before,
        "and housekeeping came back as well: the craft is answering (liveness, not the receipt)",
    )

    # C3, LEG 2c - and the account reads back the ordinary way: a counted SEND_VCC
    # in window brings a row. This is the pair of LEG 3's silence (the dark answers
    # no ask), and it is the only place the yard's own session model can be checked
    # against the craft through an OPEN door: the shadow rests at the heal's
    # announcement and advances once per frame the door READS, so two frames after
    # the heal it must sit exactly where gcc_link says it does.
    mark = len(w.ledger_rows)
    asked = doors.pull_ledger("lit, reading the account")
    pump(args.aos_s + 24)
    rows = wait_ledger(mark, lambda r: r["vcc"] == asked)
    require(bool(rows), f"an in-window SEND_VCC answers a row (gcc={asked})")
    if rows:
        read = rows[-1]
        print(f"  ledger after the ask: {w.ledger_line(read)}", flush=True)
        require(
            read["vcc"] == asked,
            f"the ask was obeyed and became the window (vcc={read['vcc']}, gcc={asked})",
        )
        require(
            read["accepted"] == 2,
            f"two frames obeyed so far - the in-window pull and the ask ({read['accepted']})",
        )
        require(
            read["station_next"] == gcc_link.station_model(announced, 2),
            f"the shadow is the recurrence even through an open door: the yard's model says "
            f"{gcc_link.station_model(announced, 2)}, the craft says {read['station_next']}",
        )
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
    # C3, LEG 3 - the dark again, and this time the ground keeps paying counts
    # it cannot spend: a housekeeping pull AND a heal, both aimed at a blackout.
    # The window they describe must be the one frozen at LOS, which is graded on
    # the account after the wire comes back (LEG 4b), because the dark answers
    # nothing - including the account itself.
    at = w.hk_rows
    pre_dark = w.ledger
    require(pre_dark is not None, "the account was readable before the dark (LEG 2a got its row)")
    ledger_before = len(w.ledger_rows)
    dark_pull = doors.send_hk_pull("dark, pre-bypass")
    dark_heal = doors.heal("dark, pre-bypass")
    pump(args.engage_s - 1)
    require(
        w.hk_rows == at,
        "uplink in the dark stays unanswered and the blackout holds the downlink "
        "silent (console EVS says REFUSED)",
    )
    require(
        len(w.ledger_rows) == ledger_before,
        "the account is silent with the wire: a SEND_VCC or a RESYNC fired into the "
        "dark brings no row back",
    )
    require(
        dark_heal == dark_pull + 1,
        f"the ground paid a count for BOTH dark frames anyway ({dark_pull} -> {dark_heal}): "
        "a swallowed frame still costs its writer a number",
    )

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
    # C3, LEG 4a - the first frame out of the dark is an ORDINARY frame: the plain
    # law still owns it. The dark ran this ground's counter ahead of the window, so
    # the frame is out of window and dies - and because gs_tcp publishes the ledger
    # on a cadence, the ground READS its own refusal instead of having to heal first
    # to discover it. That is the operator's loop, not a bench convenience.
    mark = len(w.ledger_rows)
    at_row = w.ledger
    naive = doors.send_hk_pull("force-linked, straight out of the dark")
    pump(args.engage_s + 10)
    if at_row is None:
        rows = []
    else:
        refused_tagged = at_row["rej_tagged"] + 1
        rows = wait_ledger(mark, lambda r: r["rej_tagged"] == refused_tagged)
    require(
        bool(rows),
        "the account keeps streaming while the ground is out of window: the operator can "
        "read the damage before healing it",
    )
    if rows and at_row is not None:
        seen = rows[-1]
        print(f"  ledger at the refusal: {w.ledger_line(seen)}", flush=True)
        require(
            seen["accepted"] == at_row["accepted"],
            f"the frame out of the dark bought no accept "
            f"({at_row['accepted']} -> {seen['accepted']})",
        )
        require(
            seen["rej_tagged"] == at_row["rej_tagged"] + 1
            and seen["gcc_lost"] == at_row["gcc_lost"] + 1,
            f"refused BY THE COUNT LAW, and readable while refused: tagged "
            f"{at_row['rej_tagged']} -> {seen['rej_tagged']}, gcc_lost "
            f"{at_row['gcc_lost']} -> {seen['gcc_lost']} (gcc was {naive})",
        )
        require(
            seen["vcc"] == at_row["vcc"],
            f"a refusal moves no window ({at_row['vcc']} -> {seen['vcc']})",
        )

    # C3, LEG 4b - the cure, and the row that testifies to the refusal.
    mark = len(w.ledger_rows)
    announced = doors.heal("force-linked")
    pump(args.engage_s + 16)
    rows = wait_ledger(mark, lambda r: r["vcc"] == announced)
    require(
        bool(rows), f"the heal under force-link answers a ledger row (announced gcc={announced})"
    )
    if rows and pre_dark is not None:
        now = rows[-1]
        print(f"  ledger after the dark: {w.ledger_line(now)}", flush=True)
        require(
            now["vcc"] == announced,
            f"the heal moved the window (vcc={now['vcc']}, announced={announced})",
        )
        require(
            now["resyncs"] == pre_dark["resyncs"] + 1,
            f"you cannot re-baseline a link you cannot reach: the RESYNC aimed at the blackout "
            f"is not on the account ({pre_dark['resyncs']} -> {now['resyncs']}, one heal, not two)",
        )
        require(
            now["accepted"] == pre_dark["accepted"],
            f"the dark moved no accepts ({pre_dark['accepted']} -> {now['accepted']}), and a "
            "heal is not an accept either",
        )
        require(
            now["rej_tagged"] == pre_dark["rej_tagged"] + 1,
            f"exactly one new refusal across the whole dark, and it is the frame out of it "
            f"({pre_dark['rej_tagged']} -> {now['rej_tagged']})",
        )
        require(
            now["gcc_lost"] == pre_dark["gcc_lost"] + 1,
            f"and it is priced OUT OF WINDOW - the column no stamper saves "
            f"(gcc_lost {pre_dark['gcc_lost']} -> {now['gcc_lost']})",
        )
        require(
            now["rej_bare"] == pre_dark["rej_bare"] and now["gcc_station"] == 0,
            "the dark added no bare refusals: the door outranks the count law, and this "
            f"ground never writes bare (bare={now['rej_bare']} gcc_station={now['gcc_station']})",
        )
        require(
            now["station_next"] == announced + 1,
            f"the heal re-anchors the shadow again, whatever the dark read "
            f"(station_next={now['station_next']}, announced={announced})",
        )

    # C3, LEG 4c - healed, the very same command lands, and the ledger is what says
    # so: the cure is the operator's, not a bench trick.
    mark = len(w.ledger_rows)
    at_row = w.ledger
    hk_mark = w.hk_rows
    pulled = doors.send_hk_pull("force-linked, in window")
    pump(args.engage_s + 24)
    rows = wait_ledger(mark, lambda r: r["vcc"] == pulled)
    require(bool(rows), f"the account streamed after the healed pull (gcc={pulled})")
    if rows and at_row is not None:
        landed = rows[-1]
        require(
            landed["accepted"] == at_row["accepted"] + 1,
            f"healed, the same command lands: accepted "
            f"{at_row['accepted']} -> {landed['accepted']}",
        )
    require(
        w.hk_rows > hk_mark,
        "and the housekeeping stream answered it too (liveness, not the receipt)",
    )

    # LEG 5 - release: the cut re-forms, and the indicator goes silent with
    # the wire (its absence is the honest reading of enforce-out-of-contact).
    link_gate(args.vehicle, "enforce", "check_contact release leg")
    # The door re-reads the flag at housekeeping cadence (about 1 Hz, its documented
    # law), so the re-cut is not owed at the instant the file is written - and the
    # mission scheduler keeps rows being MADE throughout, so a wire that is still open
    # is legally carrying traffic. C3 found this the hard way: the count legs pushed
    # this toggle later in sim time, and the old "advance to release+3" offset - sized
    # when the legs finished ten seconds earlier - opened the silence window BEFORE
    # the cut, and the scheduler's stream walked through it. The law is unchanged and
    # so is the demand: wait the allowance the door promises, drain what the open wire
    # was still entitled to carry, then the wire stays dark for the same 8 s.
    time.sleep(4.0)
    doors.poll(w)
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
    print(
        f"  the count law through the door: this ground wrote {doors.client.gcc} frames and "
        f"read {len(w.ledger_rows)} ledger rows; final account: {w.ledger_line(w.ledger)}"
    )
    if fails:
        print(f"CONTACT DOOR VERDICT: FAIL ({len(fails)})")
        return 1
    print(
        "CONTACT DOOR VERDICT: PASS - the wire obeys the horizon, the bypass obeys the "
        "shell, and the count law keeps its books across both"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
