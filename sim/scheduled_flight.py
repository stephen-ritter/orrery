"""Scheduled-execution acceptance: a command scheduled aboard fires on the world's frame.

Full-loop, mission-in-the-loop, LOCKSTEP (same rig as the closed loop): the sim owns the
clock at 1 Hz, so "sim time T" is an observable the ground can check against the beacon
itself. The sequencer is the pristine cFS SC - the mission's sps app retired when the ATS
path landed - and the future rides up as ONE table image: composed on the ground against
the EDS command dictionary (sim/ats_compose), PUT into the craft's /cf over
CFDP (sim/cf_put, verdict and byte count included), loaded over the bus with
CFE_TBL LOAD/VALIDATE/ACTIVATE, and started with SC START_ATS.
Proven, in order:

1. the ground refuses FIRST: unknown names and argument lies never become bytes -
   tests/test_ats_compose.py is that refusal bench - so the wire below only ever carries
   commands the EDS describes;
2. the craft judges FORM at the table, and the ground walks the steps in the order the
   craft's own words say they go. A malformed image (one entry whose command number is
   7000, outside upstream's 1..1000) LOADs cleanly - "Successful load into working
   buffer" is a statement about bytes, not about validity - and is refused when VALIDATE
   runs SC's own validation callback: "Verify ATS Table error: invalid command number".
   Nothing is activated, and the pending buffer has to be withdrawn (ABORT: "Table Load
   Aborted for") before the honest image can land - flight one measured that an
   un-aborted load stays pending and answers every later LOAD "load in progress". The
   honest image then LOADs, VALIDATEs ("Verify ATS Table: command count = 4"), activates
   ("SC Successfully Updated 'SC.ATS_TBL1'") and starts;
3. a stored image is a complete wire image, checksum included. SC folds every ATS entry
   before it transmits it (`CFE_MSG_ValidateChecksum`, with header update left at upstream's
   default) and a failed fold is a skipped command AND an aborted sequence: flight two
   measured "ATS Command Failed Checksum: Command #4 Skipped" followed by "ATS A Aborted",
   because the ground had been stamping the classic longitudinal sum while this core folds
   0xFF XOR. A command the ground sends is judged by the app that receives it; a command
   the craft stores is judged by the craft, later, with nobody watching - so the composer
   has to compute the identical law (sim/ground_probe.cfs_checksum, pinned offline against
   upstream's own staged image);
4. the ATS never time-travels. The entry tagged T=1 already lay in the past when START
   ran, so SC skips it. This is where upstream improves on the queue it replaced: the
   retired sps fired late work and counted it; the ATS counts skips and never executes
   the past. The FCS command counter is the wire proof - exactly two commands arrive
   (ENABLE, SET_GAIN) and the skipped NOOP never does;
5. frame-exact firing off the beacon. No torque may exist at or before frame T1=60: a
   fire cannot actuate before its own frame. From there the effect is CAUSAL, not
   frame-exact - the stored command joins fcs's pipe behind that frame's sensor copy, so
   actuation starts on the first frame delivered after the fire posts: T+1 on a host with
   a prompt OS wake, T+2 on one whose OSAL poll cycle delays the evaluator. What stays
   exact on every host is the spacing: two schedules 35 s apart move the vehicle exactly
   35 frames apart, because the quantization cancels;
6. the gatekeeper at fire time. The T3=120 entry carries FCS_CMD FC=200 - well-formed
   bytes, so SC fires it exactly as upstream wrote it must, and FCS refuses it BY MEANING
   (CommandErrorCounter +1, no torque). The retired sps judged meaning at the uplink;
   under SC the law stands where upstream physics put it: form at upload, meaning at the
   fire, in the app that owns it;
7. the SET_GAIN schedule re-tunes the loop live one wake cycle after T2, thirty-five frames
   behind the ENABLE effect, with no further contact from the ground - the satellite
   executing the future, by itself.

Times are absolute sim seconds, anchored so the trajectory is a function of the SIM
timeline alone: the Phase 0 clock law slaves SCT to the frame feed (STCF pinned 0, MET to
the frame timecode), so an ATS tag of N belongs to the frame whose timecode reads N.
The same frame edge strobes the sequencer: bsk_link sends sc its own wakeup once
per frame (BSK_Link_WakeSequencer), which is what makes a whole-second tag decidable on a
physics second. The first flight seated the wake on the sensor frame itself and measured
the result - sc measures its wakeup struct, refused every 56-byte frame as a bad length,
and the ATS sat frozen once per second. A wake the app refuses is not a wake. Since the
frame-exact cure the wake also carries the waking frame's physics time (header + timecode,
16 bytes), and sc's ATS decides on THAT rather than the free-running CFE clock - the
sub-second bench (subsecond_flight.py) is what proved the difference.

Offsets and MsgIds read from the EDS model, so this client and the flight dictionary
cannot quietly disagree.

And the upload runs on the craft's WORDS, not on the ground's stopwatch. Two flights
measured why: 0.4 s sleeps are tighter than the table services they command (flight one),
and the words the ground expects are not the words the craft speaks (flight two: LOAD
answers "Successful load into working buffer" and says nothing about validity; the app's
validator speaks when VALIDATE is issued; and the honest image is not sc's ATS until the
table service says "Successfully Updated"). So every rung of the ladder below waits for a
line the craft was measured saying - and a rung whose evidence never arrives names what
that silence means instead of quietly climbing on.
"""

from __future__ import annotations

import argparse
import math
import struct
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim import cf_put
from sim.ats_compose import ATS_BUFF_BYTES, AtsSequence
from sim.fcs_probe import FrameLog
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

T_NOOP = 1  # long past when the ATS starts: the SKIPPED entry
T_ENABLE = 60  # sim second the scheduled FCS ENABLE is due at
T_GAIN = 95  # sim second the scheduled FCS SET_GAIN is due at
T_BOGUS = 120  # well-formed, meaningless: refused by FCS at the fire
BOGUS_FC = 200  # no such FCS function code exists
NEW_KP = (25.0, 25.0, 25.0)
DEFAULT_KP = (60.0, 50.0, 45.0)  # FCS_DEFAULT_KP in fcs_app.c

ATS_NAME = "SC.ATS_TBL1"
ATS_ENTRIES = 4  # composed entries: the past NOOP, ENABLE, SET_GAIN, the meaningless FC
ATS_FIRES = ATS_ENTRIES - 1  # sc transmits three: the past entry is skipped, never sent
# The ORRERY graft's voice for an overtaken row (sc_events.h: SC_ATS_SKIPPED_ROWS_INF_EID).
# Pinned offline in tests/test_sc_skip_voice.py against the header; used live in _verify so
# the bench's skipped NOOP is graded from BOTH sides: the counters and the craft's words.
EID_SC_ATS_SKIPPED = 140
GAP = 1.0  # s between rungs: one frame's worth of pipe drain, never a burst
RUNG_WAIT = 25.0  # s for a rung's word: the table service breathes every 4.8 s (sch table)
START_WAIT = 15.0  # s for sc's answer to START_ATS, which needs no service cycle at all
# The images cross an airgap, not a bind mount. CFDP-PUT (sim/cf_put) carries each
# image INTO the craft's /cf and returns the craft's own verdict - engine condition,
# file and delivery codes, and the byte count the engine says it moved - before the
# table service is offered anything. The retired channel was a host-side write onto
# PSP's ./cf mapping: instant, silent, and unable to say the file had arrived.
GOOD_FILE = "sc_ats_fly.tbl"
BAD_FILE = "sc_ats_broken.tbl"


def bad_ats_image() -> bytes:
    """An ATS file whose single entry carries command number 7000.

    SC_VerifyAtsEntry accepts command numbers 1..SC_MAX_ATS_CMDS (1000) and nothing else,
    so this image arrives looking like a CFE table file (magic, name, size all true) and
    dies in SC's validation callback - the refusal the bench demands from the craft's own
    validator, not from the ground. The tag is an honest 10 s (secs=10, frac=0) under the
    ORRERY tag law; the one lie in the image is the command number, and only the command
    number - nothing else about the bytes is ambiguous about what the craft should do.
    """
    entry = struct.pack("<IHH", 10, 7000, 0) + build_cmd(0x18C8, 0)  # ORRERY law v2 shape
    body = entry + b"\x00" * (ATS_BUFF_BYTES - len(entry))
    head = struct.pack(">8I", 0x63464531, 8, 64, 66, 1, 0, 0, 0)
    head += b"bench malformed ATS".ljust(32, b"\x00")
    tbl = struct.pack(">3I", 0, 0, ATS_BUFF_BYTES) + ATS_NAME.encode().ljust(40, b"\x00")
    return head + tbl + body


def tbl_load(tbl_cmd: Packet, filename: str) -> bytes:
    """CFE_TBL LOAD: LoadFilename[64], the path as the craft's OSAL sees it."""
    return build_cmd(tbl_cmd.msgid, 2, filename.encode().ljust(64, b"\x00"))


def tbl_validate(tbl_cmd: Packet, name: str) -> bytes:
    """CFE_TBL VALIDATE: BufferSelect u16 (0 = the inactive buffer just loaded) + name[40]."""
    return build_cmd(tbl_cmd.msgid, 4, struct.pack("<H", 0) + name.encode().ljust(40, b"\x00"))


def tbl_activate(tbl_cmd: Packet, name: str) -> bytes:
    """CFE_TBL ACTIVATE: TableName[40], the fully qualified SC.ATS_TBL1."""
    return build_cmd(tbl_cmd.msgid, 5, name.encode().ljust(40, b"\x00"))


def tbl_abort(tbl_cmd: Packet, name: str) -> bytes:
    """CFE_TBL ABORT: withdraw a load that is still in progress (TableName[40]).

    Measured law, first flight: a LOAD whose validation FAILS leaves the table
    waiting on that refused buffer, and the next LOAD is answered
    "load in progress" - which is how a refused table turned into "Start ATS
    Rejected: ATS A Not Loaded". The ground's own recovery is the operator's:
    abort what the craft refused, then load what it should have.
    """
    return build_cmd(tbl_cmd.msgid, 9, name.encode().ljust(40, b"\x00"))


def sc_start_ats(sc_cmd: Packet, ats_num: int = 1) -> bytes:
    """SC START_ATS for one ATS (1 = A, 2 = B).

    AtsNum u16 LE + u16 pad, padded to the 12 B struct that sc_dispatch measures by (the
    honest subtype length the defs carry).
    """
    return build_cmd(sc_cmd.msgid, 2, struct.pack("<HH", ats_num, 0))


class FcsCounters:
    """FCS_HK_TLM's command counters, read raw through the model (the wire ledger)."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Read the two counters off one housekeeping packet."""
        self.command = model.wire_get(pkt, ".CommandCounter")
        self.error = model.wire_get(pkt, ".CommandErrorCounter")


class ScHk:
    """SC_HK_TLM counters: the sequencer's own receipt ledger and its ATS ledger."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Read the counters off one housekeeping packet.

        CmdCtr/CmdErrCtr judge what the GROUND asked for; AtsCmdCtr/AtsCmdErrCtr judge what
        the SEQUENCER put on the bus on its own (sc_cmds.c increments AtsCmdCtr on every
        successful CFE_SB_TransmitMsg of a stored entry, and never on a skipped one). The
        second pair is the only beacon-side witness that the clock was actually strobing sc
        - the link's own wake announcement fires once, before a ground client connects.
        """
        self.cmd = model.wire_get(pkt, ".CmdCtr")
        self.err = model.wire_get(pkt, ".CmdErrCtr")
        self.ats = model.wire_get(pkt, ".AtsCmdCtr")
        self.ats_err = model.wire_get(pkt, ".AtsCmdErrCtr")

    def __str__(self) -> str:
        """One-line form for the bench's own report."""
        return (
            f"sc hk: CmdCtr={self.cmd} CmdErrCtr={self.err} "
            f"AtsCmdCtr={self.ats} AtsCmdErrCtr={self.ats_err}"
        )


@dataclass
class Ladder:
    """The ground's place in the upload ladder, and what it is waiting to hear.

    Not a stopwatch: a ``stage`` names the rung, ``due_at`` is the earliest the next
    command may leave (the services need a frame's worth of drain between rungs - the
    14-packet lesson, where SB eats injections silently), ``deadline`` is when the
    evidence for the last one expires, and ``mark`` is where in the event stream the
    craft started speaking after that command, so a stale line from an earlier rung
    can never satisfy a later one.
    """

    stage: str = "idle"  # see LADDER below; ends at "live" or "stuck"
    due_at: float = math.inf
    deadline: float = math.inf
    mark: int = 0
    starts: int = 0  # START_ATS sent, refusals included: the ground's own retry ledger
    refusals: int = 0  # STARTs the craft refused because the table had not reached it
    reloads: int = 0  # honest LOADs refused by a buffer that never cleared
    started_at: int = -1  # sim frame the craft said "Execution Started"


@dataclass(frozen=True)
class Rung:
    """One command, the words that prove it landed, and the rung that follows.

    Every ``words`` entry below is a line this mission's craft was MEASURED saying on
    the bench console, not a guess from the source: LOAD answers "Successful load into
    working buffer" and says nothing about validity - the app's validation callback runs
    when VALIDATE is issued, which is where the malformed table's "Verify ATS Table
    error" appears and where the honest one's command count is read back. A pending load
    has to be withdrawn before the next image can land ("Table Load Aborted for"), and
    ACTIVATE's "Successfully Updated" is the word that means the image is in sc's memory
    - which is exactly why flight one, whose stopwatch ladder sent ACTIVATE and START in
    the same breath, was answered "Start ATS Rejected: ATS A Not Loaded".
    """

    name: str
    command: str  # which command entering this rung puts on the bus
    words: tuple[str, ...]  # any one of these closes the rung, from any app
    after: str  # the next rung
    refusal: str  # what the silence means, in the failure report
    stuck_word: str = ""  # a refusal that means "withdraw and offer again" (load in progress)


LADDER: dict[str, Rung] = {
    r.name: r
    for r in (
        Rung(
            "load-bad",
            "load-bad",
            ("Successful load into working buffer",),
            "verdict",
            "the table service said nothing about an image whose arrival CFDP already proved",
            "already in progress",
        ),
        Rung(
            "verdict",
            "validate",
            ("Verify ATS Table error",),
            "abort",
            "the craft's validator accepted a malformed ATS: the refusal law has no teeth",
        ),
        Rung(
            "abort",
            "abort",
            ("Table Load Aborted for", "No load started"),
            "load-good",
            "the refused load could not be withdrawn, so no honest image can land",
        ),
        Rung(
            "load-good",
            "load-good",
            ("Successful load into working buffer",),
            "verified",
            "the honest image never landed in a working buffer",
            "in progress",
        ),
        Rung(
            "verified",
            "validate",
            ("Verify ATS Table: command count",),
            "updated",
            "sc refused the honest image: the composer wrote bytes sc will not run",
        ),
        Rung(
            "updated",
            "activate",
            ("Successfully Updated",),
            "start",
            "the validated image never became sc's active ATS",
        ),
    )
}


def said(log: FrameLog, needle: str, mark: int, app: str | None = None) -> str | None:
    """Newest EVS line the craft sent since ``mark`` carrying ``needle``.

    The default matches WORDS ONLY, whatever app spoke them, and flight three measured
    why: the rung matcher inherited an app filter naming SC, the load evidence belongs to
    CFE_TBL, and so a craft that said "Successful load into working buffer" out loud was
    reported as silent. An app filter is only ever narrower than the words, and every
    needle here is distinctive enough to name its owner on its own.
    """
    for name, _eid, text in reversed(log.evs_events[mark:]):
        if needle in text and (app is None or name == app):
            return text
    return None


def go(log: FrameLog, lad: Ladder, stage: str, now: float, gap: float, wait: float) -> None:
    """Step to the next rung: send nothing before now+gap, expect evidence by +wait."""
    lad.stage = stage
    lad.due_at = now + gap
    lad.deadline = now + gap + wait
    lad.mark = len(log.evs_events)


def event_digest(log: FrameLog, limit: int = 24) -> list[str]:
    """What the craft said, one line per event identity, repeats collapsed into a count.

    Flight one drowned its evidence: the wake-length complaint arrived once per second and
    pushed the interesting line off the end of the dump. Flight three lost it a second way -
    the clock's "Set MET" heartbeat is a distinct string every second, so a dump that keys
    on the text spends its whole budget on the clock and cuts the table service's verdict,
    and a text cap that stops short of the message's end hides the very tail a ladder keys
    on ("...tbl=SC.ATS_TBL1:" is a complete sentence only in the fragment the craft does
    not send). So the identity is (app, event id), the newest text is quoted in full, and
    the count is the pile.
    """
    counts: dict[tuple[str, int], int] = {}
    newest: dict[tuple[str, int], str] = {}
    order: list[tuple[str, int]] = []
    for app, eid, text in log.evs_events:
        key = (app, eid)
        if key not in counts:
            order.append(key)
        counts[key] = counts.get(key, 0) + 1
        newest[key] = text  # the newest instance carries the current numbers
    return [f"{app}/{eid}x{counts[(app, eid)]}: {newest[(app, eid)]}" for app, eid in order[:limit]]


def main(argv: list[str] | None = None) -> int:
    """Run the ATS scheduled-execution acceptance; returns process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--duration",
        type=float,
        default=185.0,
        help="wall seconds to observe (the paced sim runs ~SIM_DURATION sim-s)",
    )
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd = pkts["CFE_TBL_CMD"]
    fcs_cmd = pkts["FCS_CMD"]
    sc_cmd = pkts["SC_CMD"]
    sc_hk = pkts["SC_HK_TLM"]
    fcs_hk = pkts["FCS_HK_TLM"]

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    fcs_ctr: FcsCounters | None = None
    sc_base: ScHk | None = None
    sc_last: ScHk | None = None

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    # One packet per rung command. Built up front because LOAD only NAMES a file the craft
    # reads when it gets there: composing the bytes early is not scheduling the future early.
    rungs = {
        "load-bad": tbl_load(tbl_cmd, f"/cf/{BAD_FILE}"),
        "validate": tbl_validate(tbl_cmd, ATS_NAME),
        "abort": tbl_abort(tbl_cmd, ATS_NAME),
        "load-good": tbl_load(tbl_cmd, f"/cf/{GOOD_FILE}"),
        "activate": tbl_activate(tbl_cmd, ATS_NAME),
        "start": sc_start_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        """Step onto a rung: put its command on the bus, then wait for its words."""
        if stage == "start":
            # START is not in LADDER: it is not a table step, it is the last command this
            # bench gets to send, and its retry law lives in the "running" branch below.
            lad.starts += 1
            send(rungs["start"])
            go(log, lad, "running", time.monotonic(), GAP, START_WAIT)
            return
        rung = LADDER[stage]
        send(rungs[rung.command])
        go(log, lad, stage, time.monotonic(), GAP, RUNG_WAIT)

    print(
        f"connected; CFE_TBL_CMD=0x{tbl_cmd.msgid:04X} FCS_CMD=0x{fcs_cmd.msgid:04X} "
        f"SC_CMD=0x{sc_cmd.msgid:04X} SC_HK_TLM=0x{sc_hk.msgid:04X}"
    )

    ok = False
    reason = "deadline expired"
    lad = Ladder()
    bad_refused = False
    deadline = time.monotonic() + args.duration

    try:
        while time.monotonic() < deadline:
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            if msgid == fcs_hk.msgid:
                fcs_ctr = FcsCounters(pkt, fcs_hk)
            elif msgid == sc_hk.msgid:
                sc_last = ScHk(pkt, sc_hk)
                if sc_base is None:
                    sc_base = sc_last

            now = time.monotonic()
            if lad.stage == "idle" and log.sensor_count >= 3:
                # Compose the future, carry BOTH images into the craft over CFDP,
                # then offer the malformed one first: the craft's validator, not the
                # ground's, is the one this bench holds to account. Each PUT is a
                # verdict before it is a fact - a rung that waits on the craft's
                # words should not be built on a file write nobody confirmed.
                seq = AtsSequence()
                seq.add_command(T_NOOP, "FCS_CMD.NoopCmd")  # past at START: skipped
                seq.add_command(T_ENABLE, "FCS_CMD.EnableCmd")
                gains = {"Kp_0": NEW_KP[0], "Kp_1": NEW_KP[1], "Kp_2": NEW_KP[2]}
                seq.add_command(T_GAIN, "FCS_SET_GAIN", gains)
                seq.add(T_BOGUS, build_cmd(fcs_cmd.msgid, BOGUS_FC))  # raw: the deliberate lie

                images = (
                    (BAD_FILE, bad_ats_image()),
                    (GOOD_FILE, seq.image(description="orrery scheduled flight ATS")),
                )
                try:
                    token = cf_put.login()
                    with tempfile.TemporaryDirectory(prefix="ats_uplink_") as ground:
                        for name, data in images:
                            src = Path(ground) / name
                            src.write_bytes(data)
                            verdict = cf_put.put(src, f"/cf/{name}", token=token)
                            print(
                                f"{name}: CFDP txn {verdict.get('transaction_id')} landed "
                                f"{len(data)} bytes ({verdict.get('condition_code')}/"
                                f"{verdict.get('file_status')}/{verdict.get('delivery_code')})"
                            )
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                print(
                    f"ATS uplinked into /cf at sim t~{log.max_frame}: "
                    f"T={T_NOOP} (past -> skip), {T_ENABLE}, {T_GAIN}, {T_BOGUS} (bogus FC); "
                    "malformed table offered first"
                )
                climb("load-bad")

            elif lad.stage in LADDER and now >= lad.due_at:
                rung = LADDER[lad.stage]
                words = next((w for w in rung.words if said(log, w, lad.mark) is not None), None)
                stuck = said(log, rung.stuck_word, lad.mark, app=None) if rung.stuck_word else None
                if words:
                    print(f"{lad.stage}: {said(log, words, lad.mark)!r}")
                    if lad.stage == "verdict":
                        bad_refused = True  # the craft's own validator, on its own table
                    climb(rung.after)
                elif stuck and lad.reloads < 3:
                    lad.reloads += 1
                    print(
                        f"{lad.stage}: {stuck!r} - withdrawing and offering again ({lad.reloads}/3)"
                    )
                    climb("abort")
                elif stuck:
                    print(
                        f"{lad.stage}: refused three times over ({stuck!r}) - the table service "
                        "will not take this image, and climbing on would only hide that"
                    )
                    lad.stage = "stuck"
                elif now >= lad.deadline:
                    print(
                        f"{lad.stage}: the craft never said {' or '.join(rung.words)!r} "
                        f"within {RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    lad.stage = "stuck"

            elif lad.stage == "running" and now >= lad.due_at:
                words = said(log, "Execution Started", lad.mark)
                refusal = said(log, "Not Loaded", lad.mark)
                if words:
                    # Terminal: the sequencer owns the schedule from here, and the
                    # bench's remaining job is to watch the beacon, not to command.
                    lad.stage = "live"
                    lad.started_at = log.max_frame
                    print(f"{words!r} at sim t~{lad.started_at}, {lad.starts} START send(s)")
                elif refusal:
                    lad.refusals += 1
                    if lad.starts < 5:
                        print(
                            f"start refused at sim t~{log.max_frame}: {refusal!r} - the "
                            "activated image has not reached sc's memory yet, asking again"
                        )
                        climb("start")
                    else:
                        print(
                            "ATS never started after 5 asks: the activated table never "
                            "became sc's ATS"
                        )
                        lad.stage = "stuck"
                elif now >= lad.deadline:
                    print(
                        f"no answer to START_ATS within {START_WAIT:.0f} s at sim "
                        f"t~{log.max_frame}: sc said neither word, which is its own refusal"
                    )
                    lad.stage = "stuck"

            if lad.started_at >= 0 and log.max_frame >= T_BOGUS + 8 and fcs_ctr and sc_last:
                reason = _verify(log, fcs_ctr, sc_base, sc_last, bad_refused, lad)
                ok = reason is None
                break
    finally:
        client.close()
        # No host staging to sweep: the ground's copies lived in a tempdir and the
        # craft's copies are where CFDP put them - the airgap keeps both ends honest.

    if not ok:
        print(
            f"ladder: stage={lad.stage} starts={lad.starts} refusals={lad.refusals} "
            f"started_at={lad.started_at} frames_seen={log.max_frame}"
        )
        print(f"events (distinct, with counts): {event_digest(log)}")
        table_words = [
            f"{app}/{eid}:{text}"
            for app, eid, text in log.evs_events
            if "ATS_TBL1" in text or "Tbl" in text or "Table" in text
        ]
        print(f"table service's own words: {table_words[-8:]}")
        print(f"torque keys head: {sorted(log.torque_by_frame)[:5]}")
        if log.last_hk:
            hk = log.last_hk
            print(
                f"fcs hk: mode={hk.mode} frames={hk.sensor_frames} torques={hk.torque_issued} "
                f"kp={tuple(round(k, 1) for k in hk.kp)}"
            )
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        if sc_last:
            print(sc_last)
        print(f"SCHEDULED RUN FAILED: {reason}")
        return 1
    print("SCHEDULED RUN OK")
    return 0


def _verify(
    log: FrameLog,
    fcs_ctr: FcsCounters,
    sc_base: ScHk | None,
    sc_last: ScHk,
    bad_refused: bool,
    lad: Ladder,
) -> str | None:
    """Full acceptance arithmetic over everything the beacon showed.

    Returns None on success, else the first failed statement in prose.

    The table's contract is frame-EXACT at the fire and CAUSAL at the effect: no torque
    at or before T1, onset one or two frames later depending on the host's wake. What IS
    exact on every host is the causality floor and the spacing - two schedules D apart
    must move the vehicle exactly D frames apart, because whatever the host adds to one
    effect it adds to the other.
    """
    if not bad_refused:
        return "the malformed ATS table was never refused by SC (no verify error event)"

    # the sequencer ran: START_ATS is the one command SC counted since boot. Its error
    # ledger must be explainable line by line, and flight four measured what the lines are:
    # upstream SC charges a refused Start-RTS to CmdErrCtr (sc_rtsrq.c, the RTS-Disabled
    # branch), the factory ships no RTS tables, and the boot autostart therefore ends with
    # exactly one error - witnessed on EVS as "Start RTS 001 Rejected: RTS Disabled" at
    # sim t~6, AFTER the first housekeeping packet, so it lands in this delta and cannot be
    # assumed into the baseline. Every error is then either the craft's own boot refusal or
    # a START the bench was refused; an error with neither witness means sc was unhappy on
    # its own, which is the thing this check exists to catch.
    base = sc_base.cmd if sc_base else 0
    if sc_last.cmd - base != 1:
        return f"SC CmdCtr delta {sc_last.cmd - base}: expected 1 (START_ATS)"
    base_err = sc_base.err if sc_base else 0
    boot_refusals = sum(
        1 for app, _eid, text in log.evs_events if app == "SC" and "Rejected: RTS Disabled" in text
    )
    if sc_last.err - base_err != lad.refusals + boot_refusals:
        return (
            f"SC CmdErrCtr delta {sc_last.err - base_err}: expected {lad.refusals + boot_refusals} "
            f"({boot_refusals} boot RTS-autostart refusals + {lad.refusals} refused STARTs of the "
            f"{lad.starts} the bench sent); an error with no witness on EVS means the sequencer "
            "was unhappy on its own"
        )

    # The sequencer's own ledger, and the beacon's only witness that the wake reached sc:
    # sc_cmds.c increments AtsCmdCtr for every stored entry it puts on the bus and never for
    # a skipped one. Four went up, three fired - the FC-200 entry among them, because sc's
    # law is form and meaning is FCS's refusal below. The link announces its wake on the
    # first frame, before any ground client connects, so the console carries that word (the
    # rig greps for it) and these counters are what the wire can prove.
    if sc_last.ats != ATS_FIRES:
        return (
            f"SC AtsCmdCtr {sc_last.ats}: expected {ATS_FIRES} ({ATS_ENTRIES} entries, 1 skipped)"
        )
    if sc_last.ats_err:
        return f"SC AtsCmdErrCtr {sc_last.ats_err}: a stored entry failed to distribute"

    # The ledger says one row was skipped; the craft must SAY so on the bus. Stock SC
    # counts skips at DEBUG ("ATS started, skipped %d commands") - a level a console
    # may not show, with a count and no names - so "the plan ran", "the plan was
    # partly overtaken" and "nothing happened" all looked the same to the operator.
    # This yard's law: a decision the craft made rides the bus at a delivered level.
    # The ORRERY graft (SC_ATS_SKIPPED_ROWS_INF_EID, sc_events.h) speaks at
    # INFORMATION and names the ATS and the tags. The count below is cross-checked
    # against ATS_ENTRIES - ATS_FIRES: the voice and the ledger must agree, because a
    # silent ledger and a chatty console are each half the truth.
    voices = [t for a, eid, t in log.evs_events if a == "SC" and eid == EID_SC_ATS_SKIPPED]
    if len(voices) != lad.starts:
        return (
            f"{len(voices)} skip voice(s) on EVS for {lad.starts} START send(s): the ledger "
            f"skipped {ATS_ENTRIES - ATS_FIRES} row(s) and the bus must carry that decision"
        )
    if voices and not ("overtaken by the clock" in voices[0] and "SKIPPED" in voices[0]):
        return f"the skip voice does not name what it skipped: {voices[0]!r}"

    # Causality floor first: the fire cannot actuate before its own frame.
    if any(f <= T_ENABLE for f in log.torque_by_frame):
        return "torque before the scheduled ENABLE could have acted"
    frames = sorted(log.torque_by_frame)
    if not frames:
        return "no torque ever: the scheduled ENABLE never actuated"
    onset = frames[0] - T_ENABLE
    if onset not in (1, 2):
        return (
            f"torque onset is {onset} frames after the fire: expected 1 (prompt wake) "
            "or 2 (poll-cycle host)"
        )
    missing = [f for f in range(frames[0], frames[-1] + 1) if f not in log.torque_by_frame]
    if missing:
        return f"frames without a torque answer: {missing[:5]}"

    # Per-frame law: exactly one gain set fits each torque; the frame where the NEW set
    # starts fitting is the observed switch, which must sit exactly 35 frames behind the
    # onset (T=95 minus T=60) - the host's quantization cancels, so the schedule's
    # spacing cannot lie.
    def _fits(frame: int, kp: tuple[float, float, float]) -> bool:
        """True when that frame's torque is exactly -kp . omega for the given gains."""
        omega = log.sensor_omega.get(frame)
        if omega is None:
            return False
        return all(
            abs(tau - (-k * w)) <= 1e-9
            for tau, k, w in zip(log.torque_by_frame[frame], kp, omega, strict=True)
        )

    switch: int | None = None
    for frame in frames:
        fits_default = _fits(frame, DEFAULT_KP)
        fits_new = _fits(frame, NEW_KP)
        if not fits_default and not fits_new:
            omega = log.sensor_omega.get(frame)
            return f"frame {frame}: torque matches neither gain law (omega={omega})"
        if fits_default and fits_new:
            return f"frame {frame}: torque ambiguous between gains (model drift?)"
        if fits_new and switch is None:
            switch = frame
    if switch is None:
        return "the scheduled SET_GAIN never took effect on the torque stream"
    if switch - frames[0] != T_GAIN - T_ENABLE:
        return (
            f"effect spacing {switch - frames[0]} != schedule spacing {T_GAIN - T_ENABLE} "
            "(fires are frame-exact; effects must keep the distance)"
        )

    # The FCS ledger, count for count: the ATS delivered ENABLE and SET_GAIN (2), never
    # the skipped NOOP, and FCS itself refused the meaningless FC-200 entry once (1).
    counters = [
        (fcs_ctr.command, 2, "FCS CommandCounter (ENABLE + SET_GAIN; the NOOP was skipped)"),
        (fcs_ctr.error, 1, "FCS CommandErrorCounter (the FC-200 refusal at the fire)"),
    ]
    for got, want, label in counters:
        if got != want:
            return f"{label}: {got} != {want}"

    skips = [t for a, _e, t in log.evs_events if a == "SC" and "skipped" in t]
    print(f"ATS skip evidence on EVS: {skips or '(debug event filtered; the counters prove it)'}")
    print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}; {sc_last}")
    print(
        f"table refused before it could fly: malformed ATS -> SC verify error; torque onset "
        f"{frames[0]} (fire+{onset}), gain effect {switch} "
        f"(spacing {switch - frames[0]} == schedule spacing {T_GAIN - T_ENABLE})"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
