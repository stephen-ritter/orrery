"""ATS APPEND acceptance: a stored ladder is EXTENDED while it runs, and the new rows fire.

The second door into the future. sim/scheduled_flight proved the craft can hold a
ladder and fire it; this bench proves the ladder is not a cage - after the first
rung has already fired, the ground can hand the sequencer MORE work and it joins
the queue by TIME, not by arrival order.

Append in this SC revision is a TABLE, not an inline payload: the ground composes
an image for SC.APPEND_TBL (registered at 8 000 B, half the ATS - sim/ats_compose
reads both numbers from the craft's headers), carries it into /cf over CFDP, and
walks the same LOAD/VALIDATE/ACTIVATE ladder the ATS door taught. Upon activation
the table services notify sc, SC_UpdateAppend counts the rows (EID 97), and
SC_APPEND_ATS {AtsNum=A} (CC 11) merges them into ATS A (EID 98).

The flight, on a 1 Hz lockstep world (times are labeled sim seconds):

  base ladder (SC.ATS_TBL1)         FCS ENABLE @22, FCS NOOP @180
  appended segment (SC.APPEND_TBL)  FCS SET_GAIN @150, FCS NOOP @200   (numbered 3, 4)

so the merged queue reads 22 (base), 150 (APPENDED), 180 (base), 200 (APPENDED):
an appended row sits BETWEEN two original rows, which is what the witnesses below
are built to see rather than assume. The first row is deliberately EARLY: the
upload ladder spends about 19 s of sim time carrying a segment from CFDP to a
merge, and an append that means to overtake a fired row has to arrive after it.

  1. the refusal rung FIRST: APPEND_ATS is offered while APPEND_TBL has never been
     loaded. sc refuses it by name - "Append ATS A error: Append table is empty"
     (EID 101) - and charges CmdErrCtr. A door that answers an empty append with
     silence would answer a truncated one the same way;
  2. the append table is judged FORM at the craft ("Verify ATS Table: command
     count"), then counted by sc itself (EID 97 names the load count, command
     count and byte count);
  3. the merge (EID 98: "2 ATS entries appended") grows the live ATS: AtpFreeBytes
     falls by EXACTLY the segment's own cost (AtsSequence.segment_bytes - headers,
     images, word padding, nothing else), which is the arithmetic the ground and
     the craft must never disagree about;
  4. SC_HK's NextAtsTime walks the merged, TIME-SORTED queue: it reads the
     appended tag 150 before the original tag 180, and 180 before the appended
     200. That ordering on the beacon is the interleave witness - an append that
     merely got tacked on the end would read 180 then 200 then 150;
  5. the restart law, which is the part no upstream comment lets you skip: merging
     into an EXECUTING ATP calls SC_BeginAts(now), so every row now in the past -
     INCLUDING the ENABLE that already fired - is re-marked SKIPPED, and the
     graft's skip voice (EID 140) names the range. The double-fire check is the
     point of that: FCS took four commands in total, one of them ENABLE. The
     voice names the RANGE and nothing else, so it cannot say whether the rows in
     it fired first: two flights of this bench, restart at MET 23.002 versus
     22.517, show four commands and three with the identical sentence printed. So
     the append now goes up only after a torque frame fits the DEFAULT gains - the
     loop shut, therefore the ENABLE row was obeyed - which is the ordering the
     schedule was always pretending to have;
  6. the appended rows FIRE on their own frames: the gain switch (Kp 60/50/45 ->
     25/25/25) appears no earlier than frame 150 - the causality floor every fire
     obeys - and the sequencer's own AtsCmdCtr counts four transmissions, skips
     included never.
  7. COMMAND-COUNT C4, the rung the count law exists for: the APPEND_ATS the craft just
     obeyed is replayed on the wire UNDER THE COUNT THAT FRAME ALREADY CARRIED, which is
     what a transport retransmission is byte for byte. The bridge refuses it and the
     grade is the harm that did not happen: the bridge's account moves by exactly one
     lost frame with `Accepted` and `Vcc` untouched; sc's CmdErrCtr never moves and never
     says "entries appended" again (the frame died BEFORE the software bus, which is how
     this refusal is told apart from one of sc's own append guards - both leave one copy,
     only one of them was ever a duplicate); AtpFreeBytes stays exactly what the first
     merge left it; and the ladder still fires its four rows. Then the next lawful frame
     - the bridge's own SEND_VCC, carrying the count this session owes - must land,
     because a door that refuses a duplicate and then refuses the operator is an outage.

The limit, written where someone will read it: the law refuses a REPLAYED STREAM. An
operator who deliberately re-issues the append carries a fresh count and IS obeyed - on
this craft that would re-key the live rows' offsets (numbering is the ground's duty, as
above), which is exactly why whether a maneuver runs twice remains the ladder's and the
sequencer's decision, not the bridge's.

Numbering is the ground's duty (cmd_start=3): the merge keys rows by COMMAND
NUMBER, so a reused number silently replaces the live entry's offset record
instead of adding a row.

Every rung waits for a line this craft was measured saying, and a rung whose word
never arrives says what that silence means.
"""

from __future__ import annotations

import argparse
import math
import struct
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim import cf_put
from sim.ats_compose import (
    APPEND_BUFF_BYTES,
    APPEND_TABLE_NAME,
    ATS_BUFF_BYTES,
    AtsSequence,
)
from sim.fcs_probe import FrameLog
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import (
    ATS_NAME,
    DEFAULT_KP,
    GAP,
    NEW_KP,
    RUNG_WAIT,
    START_WAIT,
    FcsCounters,
    Rung,
    event_digest,
    said,
    sc_start_ats,
    tbl_abort,
    tbl_activate,
    tbl_load,
    tbl_validate,
)

# The merged queue: base, APPENDED, base, APPENDED. The gaps are generous because
# the upload ladder runs at the table service's pace (it breathes every 4.8 s), and
# an appended row that turns out to lie in the past at the merge would be SKIPPED
# by the restart law rather than fired - which this bench grades, but does not want.
#
# Measured on the first flight: PUT to "2 ATS entries appended" took the sim 19 s
# (t 6 -> 25), most of it the table service's own cycle. That number is the whole
# reason T_ENABLE sits at 22 and not 60: an append meant to overtake a row has to
# land AFTER that row's tag, and a row scheduled a minute out simply has not fired
# yet when the merge arrives. Flight one scheduled ENABLE at 60, merged at 25, and
# the skip voice was silent - correctly, because nothing had been overtaken.
T_ENABLE = 22  # base row 1: fires while the append segment is still climbing the ladder
T_APPEND_GAIN = 150  # appended row 3: the interleave witness and the effect witness
T_BASE_NOOP = 180  # base row 2: must survive the merge and fire on its own frame
T_APPEND_NOOP = 200  # appended row 4: last rung, the queue is empty after it

BASE_FILE = "sc_append_base.tbl"
APPEND_FILE = "sc_append_seg.tbl"
APPEND_EIDS = (97, 98, 99, 100, 101, 102)  # the append door's whole vocabulary
EID_SKIP_VOICE = 140  # SC_ATS_SKIPPED_ROWS_INF_EID: the graft's voice for lost rows

# COMMAND-COUNT C4 rides THIS flight, because this is the only seat where the craft is
# holding mission data a duplicate would damage: the ladder is loaded, running, and has
# just taken a real merge. The leg replays the very APPEND_ATS frame the craft obeyed,
# under the count it already carried - what a transport retransmission IS - and grades
# the harm that did not happen. REPLAY_WAIT is sized to the bridge's own ledger cadence
# (GS_TCP_VCC_ROW_SECS = 5 s on the craft) with room for the beacon's hop.
SEND_VCC_FC = 1  # gs_tcp.c dispatch, `if (FcnCode == 1)`: one fresh ledger row, now
REPLAY_GAP = 1.0  # the bench's own pacing between the ask and the replay
REPLAY_WAIT = 25.0


def sc_append_ats(sc_cmd: Packet, ats_num: int = 1) -> bytes:
    """SC APPEND_ATS (CC 11): {AtsNum u16, Padding u16} - the rows ride in the TABLE.

    The same 12 B shape the START command taught: sc_dispatch measures the buffer
    against sizeof(SC_AppendAtsCmd_t), so the payload is the 4 B pair padded out to
    the struct the craft counts, not the 2 B the dictionary's payload alone suggests.
    """
    return build_cmd(sc_cmd.msgid, 11, struct.pack("<HH", ats_num, 0))


@dataclass
class AppendFlight:
    """What the bench has witnessed, so the report can be written from facts."""

    stage: str = "idle"
    due_at: float = math.inf
    deadline: float = math.inf
    mark: int = 0
    starts: int = 0
    start_refusals: int = 0
    reloads: int = 0
    append_mark: int = 0  # where in the event stream the APPEND story begins
    refusal_word: str | None = None  # EID 101, quoted
    count_word: str | None = None  # EID 97, quoted
    merge_word: str | None = None  # EID 98, quoted
    skip_words: list[str] = field(default_factory=list)  # EID 140 after the merge
    free_last: int | None = None  # the newest AtpFreeBytes[A] the beacon has shown
    free_before: int | None = None  # that reading AT THE MOMENT the merge was sent
    free_after: int | None = None  # and after the merge's word
    next_tags: list[int] = field(default_factory=list)  # NextAtsTime ledger, in order
    merged_at: int = -1  # sim frame the craft said "entries appended"
    enabled_at: int = -1  # and the frame the loop actually shut on (the ENABLE row's work)
    # COMMAND-COUNT C4: the replay, and the three things it must NOT touch.
    append_gcc: int = -1  # the count the obeyed APPEND_ATS left with
    ledger_rows: list[dict[str, int]] = field(default_factory=list)
    ledger_mark: int = 0  # where in the ledger the replay story begins
    replay_ev_mark: int = 0  # and where it began in the console stream
    recovery_mark: int = 0  # and where the recovery story begins
    replay_before: dict[str, int] | None = None  # the account just before the replay
    replay_sc_err: int | None = None  # sc's CmdErrCtr at that same moment
    replay_free: int | None = None  # and AtpFreeBytes
    replay_row: dict[str, int] | None = None  # the row that reports the refusal
    recovery_row: dict[str, int] | None = None  # the account after the NEXT lawful frame


def _ledger_row(pkt: bytes, spec: Packet) -> dict[str, int]:
    """One GS_TCP_VCC_TLM row, read through the model: the bridge's own account.

    Only the fields this flight needs, named as the craft names them
    (`orrery_bus_msg.h`), so a leg can say WHICH door refused: `GccLost` moved with
    `Accepted` unmoved means `gs_tcp` threw the frame away before the bus, which is a
    different refusal from sc's append guards refusing a table it did receive.
    """
    get = spec.wire_get
    return {
        "vcc": int(get(pkt, ".Vcc")),
        "accepted": int(get(pkt, ".Accepted")),
        "rej_tagged": int(get(pkt, ".RejectedTagged")),
        "rej_bare": int(get(pkt, ".RejectedBare")),
        "gcc_lost": int(get(pkt, ".GccLost")),
        "bad_gcc": int(get(pkt, ".LastBadGcc")),
        "bad_msgid": int(get(pkt, ".LastBadMsgId")),
        "resyncs": int(get(pkt, ".Resyncs")),
        "law": int(get(pkt, ".Enforcement")),
    }


def _fits(torque: tuple, omega: tuple, kp: tuple) -> bool:
    return all(abs(t - (-k * w)) <= 1e-9 for t, k, w in zip(torque, kp, omega, strict=True))


def _loop_closed(log: FrameLog) -> int | None:
    """First torque frame that fits the DEFAULT gains: the control loop is shut.

    That is the base ladder's ENABLE row having been OBEYED, and it is the precondition the
    append must not overtake: merging into an EXECUTING ATP calls `SC_BeginAts(now)`, which
    marks every row the clock has passed as SKIPPED whether or not it fired. Measured the
    hard way: a restart at MET 23.002 re-marked an ENABLE that had fired (four FCS
    commands, and the appended SET_GAIN found a shut loop at frame 152), and a restart at
    MET 22.517 - half a second earlier, before the ATP's poll - swallowed it instead (three
    commands, the loop never shut, the gain witness red). The skip voice says the same
    sentence either way; only a shut loop distinguishes a skipped row from a lost one.
    """
    for frame in sorted(f for f, t in log.torque_by_frame.items() if any(t)):
        omega = log.sensor_omega.get(frame)
        if omega is not None and _fits(log.torque_by_frame[frame], omega, DEFAULT_KP):
            return frame
    return None


def _gain_frame(log: FrameLog) -> int | None:
    """First torque frame that fits the NEW gains and not the defaults (SET_GAIN's effect)."""
    for frame in sorted(f for f, t in log.torque_by_frame.items() if any(t)):
        omega = log.sensor_omega.get(frame)
        if omega is None:
            continue
        if _fits(log.torque_by_frame[frame], omega, NEW_KP) and not _fits(
            log.torque_by_frame[frame], omega, DEFAULT_KP
        ):
            return frame
    return None


def _order_seen(tags: list[int], wanted: list[int]) -> bool:
    """Did the ledger show the wanted tags in order (others interleaved, repeats collapsed)?"""
    index = 0
    for tag in tags:
        if index < len(wanted) and tag == wanted[index]:
            index += 1
    return index == len(wanted)


LADDER: dict[str, Rung] = {
    r.name: r
    for r in (
        Rung(
            "load-base",
            "load-base",
            ("Successful load into working buffer",),
            "verified-base",
            "the table service said nothing about the base image CFDP already delivered",
            "already in progress",
        ),
        Rung(
            "verified-base",
            "validate-base",
            ("Verify ATS Table: command count",),
            "updated-base",
            "sc refused the base ladder: nothing to extend later",
        ),
        Rung(
            "updated-base",
            "activate-base",
            ("Successfully Updated",),
            "start",
            "the validated base ladder never became sc's active ATS",
        ),
        Rung(
            "refuse-append",
            "append-empty",
            ("Append table is empty",),
            "stage-append",
            "sc accepted an append with nothing in the append table: the door has no keeper",
        ),
        Rung(
            "load-append",
            "load-append",
            ("Successful load into working buffer",),
            "verified-append",
            "the append segment never reached a working buffer",
            "already in progress",
        ),
        Rung(
            "verified-append",
            "validate-append",
            ("Verify ATS Table: command count",),
            "updated-append",
            "sc refused the append segment's FORM - the composer wrote rows sc will not run",
        ),
        Rung(
            "updated-append",
            "activate-append",
            ("Successfully Updated",),
            "counted",
            "the validated append segment never reached sc's memory",
        ),
        Rung(
            "counted",
            "",  # no command: the table services notify sc, and sc counts the rows itself
            ("Update Append ATS Table",),
            "merge",
            "sc never counted the activated segment: APPEND_ATS would be refused as empty",
        ),
    )
}


def main(argv: list[str] | None = None) -> int:
    """Fly the append rung; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--duration",
        type=float,
        default=235.0,
        help="wall seconds to observe (the paced sim must outlast T_APPEND_NOOP)",
    )
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd = pkts["CFE_TBL_CMD"]
    sc_cmd = pkts["SC_CMD"]
    sc_hk = pkts["SC_HK_TLM"]
    fcs_hk = pkts["FCS_HK_TLM"]
    vcc_tlm = pkts["GS_TCP_VCC_TLM"]
    gs_cmd = pkts["GS_TCP_CMD"]

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    fl = AppendFlight()
    fcs_ctr: FcsCounters | None = None
    sc_now: dict[str, int] = {}  # the newest SC_HK ledger the beacon showed
    segment = 0  # bytes the appended rows cost: computed from the composed segment
    base_cost = 0  # and the same for the base ladder: the merge's baseline is read off it

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    rungs = {
        "load-base": tbl_load(tbl_cmd, f"/cf/{BASE_FILE}"),
        "validate-base": tbl_validate(tbl_cmd, ATS_NAME),
        "activate-base": tbl_activate(tbl_cmd, ATS_NAME),
        "start": sc_start_ats(sc_cmd),
        "append-empty": sc_append_ats(sc_cmd),
        "load-append": tbl_load(tbl_cmd, f"/cf/{APPEND_FILE}"),
        "validate-append": tbl_validate(tbl_cmd, APPEND_TABLE_NAME),
        "activate-append": tbl_activate(tbl_cmd, APPEND_TABLE_NAME),
        "append": sc_append_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        """Step onto a rung: put its command on the bus (if it has one), then listen."""
        if stage == "start":
            fl.starts += 1
            send(rungs["start"])
            fl.stage = "running"
            fl.due_at = time.monotonic() + GAP
            fl.deadline = time.monotonic() + GAP + START_WAIT
            fl.mark = len(log.evs_events)
            return
        if stage not in LADDER:
            # "merge" has no Rung: it is a command the bench sends on its own branch,
            # not a table-service step, and "stage-append" only moves files.
            fl.stage = stage
            fl.due_at = time.monotonic() + GAP
            fl.deadline = time.monotonic() + GAP + RUNG_WAIT
            fl.mark = len(log.evs_events)
            return
        rung = LADDER[stage]
        if rung.command:
            send(rungs[rung.command])
        fl.stage = stage
        fl.due_at = time.monotonic() + GAP
        fl.deadline = time.monotonic() + GAP + RUNG_WAIT
        fl.mark = len(log.evs_events)

    def put(name: str, data: bytes) -> str:
        """Carry one image into /cf over CFDP and return the craft's own verdict line."""
        token = cf_put.login()
        with tempfile.TemporaryDirectory(prefix="append_uplink_") as ground:
            src = Path(ground) / name
            src.write_bytes(data)
            verdict = cf_put.put(src, f"/cf/{name}", token=token)
        return (
            f"{name}: CFDP txn {verdict.get('transaction_id')} landed {len(data)} bytes "
            f"({verdict.get('condition_code')}/{verdict.get('file_status')}/"
            f"{verdict.get('delivery_code')})"
        )

    print(
        f"connected; CFE_TBL_CMD=0x{tbl_cmd.msgid:04X} SC_CMD=0x{sc_cmd.msgid:04X} "
        f"SC_HK_TLM=0x{sc_hk.msgid:04X} append table {APPEND_TABLE_NAME}"
    )

    ok = False
    reason = "deadline expired"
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
                sc_now = {
                    "cmd": sc_hk.wire_get(pkt, ".CmdCtr"),
                    "err": sc_hk.wire_get(pkt, ".CmdErrCtr"),
                    "ats": sc_hk.wire_get(pkt, ".AtsCmdCtr"),
                    "free": sc_hk.wire_get(pkt, ".AtpFreeBytes_0"),
                    "append_rows": sc_hk.wire_get(pkt, ".AppendEntryCount"),
                    "append_loads": sc_hk.wire_get(pkt, ".AppendLoadCount"),
                    "next": int.from_bytes(pkt[sc_hk.byte_offset(".NextAtsTime") :][:8], "little"),
                }
                fl.next_tags.append(sc_now["next"])
                fl.free_last = sc_now["free"]
            elif msgid == vcc_tlm.msgid:
                fl.ledger_rows.append(_ledger_row(pkt, vcc_tlm))

            now = time.monotonic()

            if fl.stage == "idle" and log.sensor_count >= 3:
                base = AtsSequence()
                base.add_command(T_ENABLE, "FCS_CMD.EnableCmd")
                base.add_command(T_BASE_NOOP, "FCS_CMD.NoopCmd")
                base_cost = base.segment_bytes()
                try:
                    print(put(BASE_FILE, base.image(description="orrery append rung: base ladder")))
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held the base ladder: {held}"
                    break
                print(
                    f"base ladder uplinked at sim t~{log.max_frame}: ENABLE@{T_ENABLE}, "
                    f"NOOP@{T_BASE_NOOP}; {base_cost} B inside, and the segment follows"
                )
                climb("load-base")

            elif fl.stage in LADDER and now >= fl.due_at:
                rung = LADDER[fl.stage]
                # the append story's needles search from where that story began: the
                # table services' notification can arrive before the ACTIVATE word does.
                mark = fl.append_mark if fl.stage in ("counted", "merge") else fl.mark
                words = next((w for w in rung.words if said(log, w, mark) is not None), None)
                stuck = said(log, rung.stuck_word, fl.mark) if rung.stuck_word else None
                if words:
                    line = said(log, words, mark)
                    print(f"{fl.stage}: {line!r}")
                    if fl.stage == "counted":
                        fl.count_word = line
                    climb(rung.after)
                elif stuck and fl.reloads < 3:
                    fl.reloads += 1
                    # a refused load stays pending and answers every later LOAD "load in
                    # progress" (scheduled_flight's measured law): withdraw, then offer.
                    table = ATS_NAME if fl.stage.endswith("base") else APPEND_TABLE_NAME
                    send(tbl_abort(tbl_cmd, table))
                    print(
                        f"{fl.stage}: {stuck!r} - withdrew {table}, offering again ({fl.reloads}/3)"
                    )
                    climb("load-base" if fl.stage.endswith("base") else "load-append")
                elif stuck:
                    print(
                        f"{fl.stage}: refused three times over ({stuck!r}) - climbing on "
                        "would only hide that"
                    )
                    fl.stage = "stuck"
                elif now >= fl.deadline:
                    print(
                        f"{fl.stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    fl.stage = "stuck"

            elif fl.stage == "running" and now >= fl.due_at:
                words = said(log, "Execution Started", fl.mark)
                refusal = said(log, "Not Loaded", fl.mark)
                if words:
                    print(f"{words!r} at sim t~{log.max_frame}; free bytes read {fl.free_last}")
                    climb("refuse-append")
                elif refusal:
                    fl.start_refusals += 1
                    if fl.starts < 5:
                        print(f"start refused ({fl.start_refusals}): {refusal!r} - asking again")
                        climb("start")
                    else:
                        print(
                            "ATS never started after 5 asks: the activated table never "
                            "became sc's ATS"
                        )
                        fl.stage = "stuck"
                elif now >= fl.deadline:
                    print(
                        f"no answer to START_ATS within {START_WAIT:.0f} s - sc said neither word"
                    )
                    fl.stage = "stuck"

            elif fl.stage == "stage-append":
                # between rungs: the refusal rung closed, so compose and uplink the segment
                seg = AtsSequence(
                    table_name=APPEND_TABLE_NAME, buffer_bytes=APPEND_BUFF_BYTES, cmd_start=3
                )
                gains = {"Kp_0": NEW_KP[0], "Kp_1": NEW_KP[1], "Kp_2": NEW_KP[2]}
                seg.add_command(T_APPEND_GAIN, "FCS_SET_GAIN", gains)
                seg.add_command(T_APPEND_NOOP, "FCS_CMD.NoopCmd")
                segment = seg.segment_bytes()
                try:
                    print(put(APPEND_FILE, seg.image(description="orrery append rung: segment")))
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held the append segment: {held}"
                    break
                fl.append_mark = len(log.evs_events)
                print(
                    f"append segment uplinked at sim t~{log.max_frame}: SET_GAIN@{T_APPEND_GAIN}, "
                    f"NOOP@{T_APPEND_NOOP}, numbered from 3, {segment} B to merge"
                )
                climb("load-append")

            elif fl.stage == "merge" and now >= fl.due_at:
                if not fl.merge_word:
                    # THE APPEND MAY NOT OVERTAKE A ROW THAT NEVER FIRED. Merging into an
                    # EXECUTING ATP restarts it from NOW and marks whatever the clock has
                    # passed as SKIPPED, so an append landing between the ENABLE row's tag
                    # and the ATP's next poll deletes a command the operator meant to obey.
                    # This seat trusted a measured ~19 s table climb for that ordering and
                    # lost the coin flip - restart at MET 22.517, three FCS commands, loop
                    # never shut - while the same skip voice spoke either way. So the
                    # ordering is now EVIDENCE: wait for the frame that says the row was
                    # obeyed, then offer the segment.
                    shut = _loop_closed(log)
                    if shut is None:
                        if now >= fl.deadline:
                            reason = (
                                f"the base ladder's ENABLE row (tag {T_ENABLE}) never shut the "
                                f"loop within the rung's {RUNG_WAIT:.0f} s: no torque frame fits "
                                "the default gains, so offering the append now would restart the "
                                "ATP past a row that was never obeyed, and the seat would report "
                                "the loss as a skip"
                            )
                            break
                        continue
                    fl.enabled_at = shut
                    print(
                        f"the ENABLE row was OBEYED: torque fits the default gains from frame "
                        f"{shut}; only now does the append go up"
                    )
                    fl.free_before = fl.free_last
                    # `send_packet` numbers the frame it writes, so what the client holds
                    # afterwards IS the tag a retransmission would have to repeat.
                    send(rungs["append"])
                    fl.append_gcc = client.gcc
                    fl.stage = "merging"
                    fl.due_at = time.monotonic() + GAP
                    fl.deadline = time.monotonic() + GAP + RUNG_WAIT
                    continue
            elif fl.stage == "merging" and now >= fl.due_at:
                words = said(log, "entries appended", fl.append_mark)
                empty = said(log, "Append table is empty", fl.mark)
                fit = said(log, "ATS size =", fl.mark)
                if words:
                    fl.merge_word = words
                    fl.merged_at = log.max_frame
                    print(f"{words!r} at sim t~{fl.merged_at}")
                    fl.stage = "replay"
                    fl.due_at = time.monotonic() + REPLAY_GAP
                    fl.deadline = time.monotonic() + REPLAY_GAP + REPLAY_WAIT
                elif empty or fit:
                    print(f"the merge was refused: {(empty or fit)!r}")
                    fl.stage = "stuck"
                elif now >= fl.deadline:
                    print(
                        f"sc never answered APPEND_ATS within {RUNG_WAIT:.0f} s - "
                        "no merge, no witness"
                    )
                    fl.stage = "stuck"

            elif fl.stage == "replay" and now >= fl.due_at:
                # COMMAND-COUNT C4, THE PAYOFF. Offer the craft the frame it just OBEYED,
                # again, under the count it already carried. That is precisely what a
                # transport retransmission is: the same bytes, the same tag, nobody on the
                # ground re-numbering them. `send_replay` is the only way a bench can write
                # it honestly - a second `send_packet` would be a NEW command, which is a
                # different question with a different answer.
                #
                # The account has to be READ before the duplicate is offered: a row older
                # than the merge makes the merge's own accept look like the replay's work.
                # Flight one measured exactly that (baseline vcc=8, the obeyed append was
                # gcc=9), and it is C3's rule in a new costume - wait for the row that
                # reports YOUR command, not the next row off a cadence the ground does not
                # own.
                before = None
                index = -1
                for position, row in enumerate(fl.ledger_rows):
                    if row["vcc"] == fl.append_gcc:
                        before, index = row, position
                if before is None:
                    if now >= fl.deadline:
                        reason = (
                            f"the bridge never reported the obeyed APPEND_ATS (gcc="
                            f"{fl.append_gcc}) on its account within {REPLAY_WAIT:.0f} s: with no "
                            "baseline, a refused duplicate cannot be told from an absent one"
                        )
                        break
                    continue
                fl.replay_before = before
                fl.replay_sc_err = sc_now.get("err")
                fl.replay_free = fl.free_last
                fl.ledger_mark = index + 1
                fl.replay_ev_mark = len(log.evs_events)
                client.send_replay(rungs["append"], fl.append_gcc)
                print(
                    f"replayed APPEND_ATS under its OLD count gcc={fl.append_gcc} against the "
                    f"window that reported it: vcc={before['vcc']} accepted={before['accepted']} "
                    f"free={fl.replay_free} B"
                )
                fl.stage = "replayed"
                fl.due_at = now + REPLAY_GAP
                fl.deadline = now + REPLAY_GAP + REPLAY_WAIT

            elif fl.stage == "replayed" and now >= fl.due_at:
                before = fl.replay_before
                if before is None:  # the leg only reaches here armed
                    reason = "the replay leg ran unarmed: no account to grade against"
                    break
                told = [
                    r
                    for r in fl.ledger_rows[fl.ledger_mark :]
                    if r["gcc_lost"] > before["gcc_lost"]
                ]
                if told:
                    fl.replay_row = told[-1]
                    row = fl.replay_row
                    print(
                        f"the door refused it, and says which frame: gcc_lost "
                        f"{before['gcc_lost']} -> {row['gcc_lost']}, newest refusal gcc="
                        f"{row['bad_gcc']} msgid=0x{row['bad_msgid']:04X} (this bench replayed "
                        f"gcc={fl.append_gcc} msgid=0x{sc_cmd.msgid:04X}); window "
                        f"{before['vcc']} -> {row['vcc']}, accepted {before['accepted']} -> "
                        f"{row['accepted']}, bare refusals {row['rej_bare']}"
                    )
                    fl.stage = "recover"
                    fl.due_at = now + REPLAY_GAP
                    fl.deadline = now + REPLAY_GAP + REPLAY_WAIT
                elif now >= fl.deadline:
                    reason = (
                        f"the replayed APPEND_ATS (gcc={fl.append_gcc}) was never refused on the "
                        f"account: GccLost stayed {before['gcc_lost']} for {REPLAY_WAIT:.0f} s, so "
                        "the uplink is still at-least-once and a duplicate ladder is live"
                    )
                    break

            elif fl.stage == "recover" and now >= fl.due_at:
                # A refusal is a veto, not a jammed door. The bridge's own SEND_VCC - an
                # ordinary frame carrying the count this session actually owes - must land
                # straight after, or the "protection" has cost the operator the link.
                fl.recovery_mark = len(fl.ledger_rows)
                client.send_packet(build_cmd(gs_cmd.msgid, SEND_VCC_FC))
                print(f"GS_TCP_CMD/SEND_VCC uplinked (gcc={client.gcc})")
                fl.stage = "recovering"
                fl.due_at = now + REPLAY_GAP
                fl.deadline = now + REPLAY_GAP + REPLAY_WAIT

            elif fl.stage == "recovering" and now >= fl.due_at:
                asked = fl.ledger_rows[fl.recovery_mark :]
                if (
                    asked
                    and fl.recovery_row is None
                    and asked[-1]["accepted"] > (fl.replay_before or {}).get("accepted", -1)
                ):
                    fl.recovery_row = asked[-1]
                    print(
                        f"and the next lawful frame landed: accepted "
                        f"{(fl.replay_before or {})['accepted']} -> {fl.recovery_row['accepted']}"
                    )
                    fl.stage = "live"
                elif now >= fl.deadline:
                    reason = (
                        "the frame AFTER the refused replay never landed: the door refuses a "
                        "duplicate and then refuses the operator, which is an outage, not a law"
                    )
                    break

            if fl.stage == "live" and log.max_frame >= T_APPEND_NOOP + 8:
                fl.free_after = fl.free_last
                fl.skip_words = [
                    text
                    for app, eid, text in log.evs_events
                    if app == "SC" and eid == EID_SKIP_VOICE and "overtaken by the clock" in text
                ]
                reason = _verify(log, fl, fcs_ctr, sc_now, base_cost, segment, sc_cmd.msgid)
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(
            f"flight: stage={fl.stage} starts={fl.starts} merged_at={fl.merged_at} "
            f"frames={log.max_frame} free={fl.free_before}->{fl.free_after}"
        )
        print(f"NextAtsTime ledger (distinct): {_distinct(fl.next_tags)}")
        print(f"events (distinct, with counts): {event_digest(log)}")
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        if sc_now:
            print(f"sc hk: {sc_now}")
        if fl.ledger_rows:
            print(f"count ledger: {len(fl.ledger_rows)} rows, last three {fl.ledger_rows[-3:]}")
        else:
            print("count ledger: no GS_TCP_VCC_TLM row ever reached this bench")
        print(f"APPEND RUN FAILED: {reason}")
        return 1
    print("APPEND RUN OK")
    return 0


def _distinct(values: list[int]) -> list[int]:
    """Repeats collapsed, order kept - the NextAtsTime ledger in readable form."""
    out: list[int] = []
    for value in values:
        if not out or out[-1] != value:
            out.append(value)
    return out


def _verify(
    log: FrameLog,
    fl: AppendFlight,
    fcs_ctr: FcsCounters | None,
    sc: dict[str, int],
    base_segment: int,
    segment: int,
    sc_msgid: int,
) -> str | None:
    """The acceptance arithmetic, over nothing but what the beacon showed."""
    if fcs_ctr is None or not sc:
        return "no housekeeping: nothing to grade"

    refused = said(log, "Append table is empty", 0)
    if refused is None:
        return "the empty append table was never refused (no EID 101): the door has no keeper"
    if fl.count_word is None or "command count = 2" not in fl.count_word:
        return f"sc never counted the two appended rows (EID 97 word: {fl.count_word!r})"
    if fl.merge_word is None or "2 ATS entries appended" not in fl.merge_word:
        return f"the merge never named two entries (EID 98 word: {fl.merge_word!r})"

    if fl.free_before is None or fl.free_after is None:
        return f"AtpFreeBytes unread around the merge ({fl.free_before} -> {fl.free_after})"
    if fl.free_before != ATS_BUFF_BYTES - base_segment:
        return (
            f"the baseline the merge is graded from reads {fl.free_before}, expected "
            f"{ATS_BUFF_BYTES - base_segment} with the base ladder's own {base_segment} B "
            "inside: a housekeeping packet older than the table activation is not a baseline"
        )
    spent = fl.free_before - fl.free_after
    if spent != segment:
        return (
            f"AtpFreeBytes fell {spent} B, the composed segment costs {segment} B: ground and "
            "craft disagree about what a row costs"
        )

    # COMMAND-COUNT C4: the duplicate that never became a second ladder. The bench
    # re-sent the APPEND_ATS the craft had just obeyed, under the count that frame
    # already carried. The payoff is not "one copy instead of two" - it is WHICH door
    # said no, because both answers leave exactly one copy. gs_tcp throws the frame away
    # before it reaches the software bus, so the sequencer must show NOTHING at all while
    # the bridge's own account moves by exactly one. An SC-level refusal here would mean
    # the duplicate travelled the whole way and was caught - or not caught - downstream.
    if fl.replay_before is None or fl.replay_row is None:
        return "the replay leg never ran: a duplicate APPEND is untested on this craft"
    was, now_row = fl.replay_before, fl.replay_row
    if now_row["gcc_lost"] != was["gcc_lost"] + 1:
        return (
            f"the replay cost the bridge {now_row['gcc_lost'] - was['gcc_lost']} lost frames, "
            "expected exactly 1 (the count law is not single-counting its refusals)"
        )
    if now_row["vcc"] != was["vcc"] or now_row["accepted"] != was["accepted"]:
        # Two stories move a window and they are not the same emergency: either this bench's
        # replay was obeyed - the harm this leg exists to catch - or ANOTHER ground spent a
        # count on the same vehicle while the leg ran (the yard has seen a station and a
        # bench share one window). The refusal names the frame it threw away, so the honest
        # verdict comes from `bad_gcc`/`bad_msgid` right below; this leg will not guess.
        return (
            f"the window moved across the replay: vcc {was['vcc']} -> {now_row['vcc']}, accepted "
            f"{was['accepted']} -> {now_row['accepted']}. A duplicate APPEND that OBEYED and a "
            "second ground sharing this vehicle need different answers, and a moved window "
            "cannot tell them apart: the refusal's own gcc/msgid is the tiebreaker"
        )
    if now_row["bad_gcc"] != fl.append_gcc or now_row["bad_msgid"] != sc_msgid:
        return (
            f"the refusal on the account names gcc={now_row['bad_gcc']} msgid="
            f"0x{now_row['bad_msgid']:04X}, not this bench's replayed APPEND_ATS (gcc="
            f"{fl.append_gcc} msgid=0x{sc_msgid:04X}): something else died at the door and the "
            "duplicate's fate is unaccounted for"
        )
    if fl.replay_sc_err is None or sc["err"] != fl.replay_sc_err:
        return (
            f"sc's CmdErrCtr moved {fl.replay_sc_err} -> {sc['err']} across the replay: the "
            "duplicate reached the sequencer, so whatever refused it was not the bridge"
        )
    if fl.replay_free is None or fl.free_after != fl.replay_free:
        return (
            f"AtpFreeBytes moved {fl.replay_free} -> {fl.free_after} across the replay: a "
            "refused append still took room in the ladder it was refused from"
        )
    extra = sum(
        1 for _app, _eid, text in log.evs_events[fl.replay_ev_mark :] if "entries appended" in text
    )
    if extra:
        return (
            f"sc said 'entries appended' {extra} more time(s) after the replay: two merges, "
            "one command, and the rows the operator meant to add once are keyed twice"
        )
    if said(log, "CMD REJECTED gcc=", fl.replay_ev_mark) is None:
        return (
            "the door ate the duplicate without saying so: no CMD REJECTED line on the console, "
            "so an operator watching the craft would have no idea their retransmission died"
        )
    if fl.recovery_row is None:
        return "the frame after the refused replay never landed: the refusal jammed the door"

    wanted = [T_APPEND_GAIN << 16, T_BASE_NOOP << 16, T_APPEND_NOOP << 16]
    if not _order_seen(fl.next_tags, wanted):
        return (
            f"NextAtsTime never walked the merged queue in time order {wanted}; it read "
            f"{_distinct(fl.next_tags)}: the appended rows did not interleave"
        )

    gain = _gain_frame(log)
    if gain is None:
        return "the appended SET_GAIN never moved the gains: no torque frame fits 25/25/25"
    if gain < T_APPEND_GAIN:
        return f"the gain switch appeared at frame {gain}, before its own tag {T_APPEND_GAIN}"

    if fcs_ctr.command != 4:
        return (
            f"FCS took {fcs_ctr.command} commands, expected 4 (ENABLE, appended SET_GAIN, "
            f"base NOOP, appended NOOP): a skipped row fired or a real one did not"
        )
    if fcs_ctr.error != 0:
        return f"FCS refused {fcs_ctr.error} of the stored commands: every FC here exists"
    if sc["ats"] != 4:
        return f"sc put {sc['ats']} entries on the bus, expected 4"

    # The restart's skip voice is conditional BY LAW, and flight one measured why:
    # SC_BeginAts(now) marks rows skipped that the clock has already passed, so the
    # voice speaks only when the merge landed after a row's tag. Schedule the first
    # rung inside the upload window and silence is the CORRECT answer, not a gap.
    if fl.enabled_at < 0:
        return (
            "the append went up without the bench ever seeing the ENABLE row obeyed: the "
            "restart's skip voice cannot tell a fired row from a swallowed one, so this seat "
            "would file a lost command as a skip"
        )
    if fl.merged_at < fl.enabled_at:
        return (
            f"the merge (frame {fl.merged_at}) landed before the loop shut (frame "
            f"{fl.enabled_at}): the restart had a row in its past that no clock had fired"
        )
    overtook = fl.merged_at > T_ENABLE
    if overtook and not fl.skip_words:
        return (
            f"the merge (frame {fl.merged_at}) restarted the ATP with the ENABLE row (tag "
            f"{T_ENABLE}) already in the past and no skip voice spoke (EID 140): either the "
            "restart did not happen or the voice is broken"
        )
    if not overtook and fl.skip_words:
        return (
            f"the skip voice spoke ({fl.skip_words[-1]!r}) although the merge landed at frame "
            f"{fl.merged_at}, before any row was due: rows were skipped that no clock overtook"
        )
    if sc["err"] < 1:
        return f"CmdErrCtr={sc['err']}: the empty-append refusal was never charged"
    if "Aborted" in str(event_digest(log)):
        return "the sequence aborted somewhere: a stored command failed at the fire"

    skip_said = fl.skip_words[-1] if fl.skip_words else "silent (no row had been overtaken)"
    print(
        f"  refused empty append: {refused!r}\n"
        f"  counted: {fl.count_word!r}\n"
        f"  merged: {fl.merge_word!r} at frame {fl.merged_at}\n"
        f"  free bytes {fl.free_before} -> {fl.free_after} (the segment's own {segment} B)\n"
        f"  queue walked: {wanted[0] >> 16}s(APPENDED) -> {wanted[1] >> 16}s(base) -> "
        f"{wanted[2] >> 16}s(APPENDED)\n"
        f"  gain switch at frame {gain} (tag {T_APPEND_GAIN}, causality floor kept)\n"
        f"  loop shut at frame {fl.enabled_at}, merge at frame {fl.merged_at}: the append "
        f"never overtook a row that had not fired\n"
        f"  skip voice after the restart: {skip_said!r}\n"
        f"  fcs took 4 commands, 0 refused; sc fired 4 entries; append loads read "
        f"{sc['append_loads']}, rows {sc['append_rows']}\n"
        f"  REPLAYED APPEND_ATS gcc={fl.append_gcc}: bridge refused it and named it "
        f"(gcc={now_row['bad_gcc']} msgid=0x{now_row['bad_msgid']:04X}), gcc_lost "
        f"{was['gcc_lost']} -> {now_row['gcc_lost']}, window {was['vcc']} and accepted "
        f"{was['accepted']} both unmoved, sc charged nothing, said 'entries appended' once, "
        f"ladder still {fl.free_after} B free; next lawful frame landed (accepted -> "
        f"{fl.recovery_row['accepted']})"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
