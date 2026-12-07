"""A/B ROLLOVER: the ATP hands over mid-mission, and the ladder it leaves behind is ABANDONED.

The capacity answer for a dense plan is two tables: work continues on ATS B when
ATS A runs out of room (see the capacity doctrine behind TAG-LAW v2 - a table
holds ~1 000 entries, so a busy month outgrows one). That answer is worth nothing
until the handover is flown, and the handover is the one part of the append family
whose source raised more questions than it answered. Measured here:

  1. **Appending to an IDLE ATS does not disturb the running one.** The merge's
     restart branch is guarded on ``AtpState == EXECUTING && CurrAtsNum == target``,
     so ``APPEND_ATS {AtsNum=B}`` while A owns the ATP counts B's rows (EID 97) and
     merges them (EID 98: "Append ATS B command: ...") with the ATP never flinching:
     no skip voice, no new fire, ``NextAtsTime`` still reading A's pending row.
  2. **``SWITCH_ATS`` is a PENDING request** (EID 31 "Switch ATS is Pending"), and it
     stays pending for less than a second: measured EID 31 at t=58.359, EID 34 ("ATS
     Switched from A to B", ``SC_ATS_SERVICE_SWTCH_INF_EID``) at t=59.000 - the ATP
     services its own queue on the next frame. That is shorter than one poll, and
     ``SC_HK_TLM`` is not a free-running feed in this mission but a RESPONSE to
     ``SC_SEND_HK``. So ``SwitchPendFlag`` is observable only if the housekeeping is
     PULLED inside the window (the bench pulls it behind the switch, the way the
     contact bench pulls FCS_SEND_HK). Flight one proved the alternative: a monitor
     that waits for the next packet reads this flag only ever 0 and concludes that
     nothing was ever queued, while the console says otherwise.
  3. **The switch is serviced at the next ATP wake, not when the ladder ends.** The
     service condition is ``NextCmdTime > CurrentTime``: as long as A's next row is
     still in the future, the very next wakeup kills A and starts B with a **+1 s
     offset** (upstream's own comment: so a row executed in the same second is not
     repeated). The consequence is the law this bench exists to state plainly: **A's
     remaining rows never run.** They are not deferred, not merged into B, not
     marked skipped by the skip voice - the ATP is killed and walks away. An
     operator who believes SWITCH means "finish A, then continue" loses every row
     left on A.
  4. **The handover is visible as time running BACKWARD on the beacon.** ``A`` still
     had a row at 120 when the ATP moved to ``B``, whose earliest row is 70: the
     ``NextAtsTime`` ledger reads ... 45, 120 (A) ... then 70, 230 (B). A monitor
     watching only the counter would see the sequencer fire on schedule and never
     notice a mission-critical row was dropped; the ledger shows both.

The flight: A = ENABLE@22, NOOP@45, NOOP@120. B loaded with NOOP@230, then APPENDED
with SET_GAIN@70 - so B's own queue is time-sorted across the merge too (70 before
230, the appended row first). The switch is asked for at ~50 s, after A has fired
twice and while A's 120 s row is still pending. B's appended row then fires at 70,
under the new authority, and B's original row at 230. FCS takes exactly FOUR
commands - if A's 120 s row had survived the handover it would be five, and that
one extra command is the entire difference between "handover" and "abandonment".

Also graded: the drain path is NOT what happened (no "ATS A Execution Completed" -
that event belongs to a ladder that ran out, and a ladder that ran out also cancels
a pending switch in silence, which is the trap this bench's shape avoids by keeping
A's queue alive at the moment of the switch), the command ledger (START + APPEND +
SWITCH = 3, with the boot RTS refusal the craft's own error), and that the appended
row obeys the same causality floor as any fire.
"""

from __future__ import annotations

import argparse
import math
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim import cf_put
from sim.append_flight import sc_append_ats
from sim.ats_compose import APPEND_BUFF_BYTES, APPEND_TABLE_NAME, AtsSequence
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

ATS_B = "SC.ATS_TBL2"  # the second table, registered with its index suffix like ATS_TBL1
A_ENABLE, A_NOOP_1, A_ABANDONED = 22, 45, 120  # A's queue; the last one is left behind
B_APPENDED, B_ORIGINAL = 70, 230  # B's queue after the append: 70 first, then 230
SWITCH_FROM = 50  # s: after A has fired twice, while A's 120 s row is still pending

A_FILE, B_FILE, SEG_FILE = "sc_roll_a.tbl", "sc_roll_b.tbl", "sc_roll_seg.tbl"
EID_SWITCH_PEND, EID_SWITCHED, EID_APPEND_MERGED, EID_COUNTED = 31, 34, 98, 97
EID_SKIP_VOICE = 140


def sc_switch_ats(sc_cmd: Packet) -> bytes:
    """SC SWITCH_ATS (CC 8): no payload - the destination is whatever the ATP is NOT on."""
    return build_cmd(sc_cmd.msgid, 8)


@dataclass
class Rollover:
    """What the bench has witnessed, so the report is written from facts."""

    stage: str = "idle"
    due_at: float = math.inf
    deadline: float = math.inf
    mark: int = 0
    seg_mark: int = 0
    reloads: int = 0
    starts: int = 0
    pend_word: str | None = None  # EID 31
    switched_word: str | None = None  # "ATS Switched from A to B"
    switched_at: int = -1  # sim frame of the handover
    merge_word: str | None = None  # EID 98, naming ATS B
    pend_seen: bool = False  # housekeeping showed SwitchPendFlag set
    next_tags: list[int] = field(default_factory=list)
    fcs_at_switch: int | None = None  # commands FCS had taken when the handover happened
    hk_rows: int = 0  # every SC_HK_TLM that arrived, pulled or not
    hk_pulls: int = 0  # SC_SEND_HK uplinked to catch the pending window
    pend_reads: list[int] = field(default_factory=list)  # SwitchPendFlag as read, in order


def _fits(torque: tuple, kp: tuple, omega: tuple) -> bool:
    return all(abs(t - (-k * w)) <= 1e-9 for t, k, w in zip(torque, kp, omega, strict=True))


def _gain_frame(log: FrameLog) -> int | None:
    """First torque frame fitting the NEW gains and not the defaults (SET_GAIN's effect)."""
    for frame in sorted(f for f, t in log.torque_by_frame.items() if any(t)):
        omega = log.sensor_omega.get(frame)
        if omega is None:
            continue
        if _fits(log.torque_by_frame[frame], NEW_KP, omega) and not _fits(
            log.torque_by_frame[frame], DEFAULT_KP, omega
        ):
            return frame
    return None


def _distinct(values: list[int]) -> list[int]:
    """Repeats collapsed, order kept."""
    out: list[int] = []
    for value in values:
        if not out or out[-1] != value:
            out.append(value)
    return out


def _order_seen(tags: list[int], wanted: list[int]) -> bool:
    index = 0
    for tag in tags:
        if index < len(wanted) and tag == wanted[index]:
            index += 1
    return index == len(wanted)


LADDER: dict[str, Rung] = {
    r.name: r
    for r in (
        Rung(
            "load-a",
            "load-a",
            ("Successful load into working buffer",),
            "verified-a",
            "ATS A never reached a working buffer",
            "already in progress",
        ),
        Rung(
            "verified-a",
            "validate-a",
            ("Verify ATS Table: command count",),
            "updated-a",
            "sc refused A's form",
        ),
        Rung(
            "updated-a",
            "activate-a",
            ("Successfully Updated",),
            "start-a",
            "A never became sc's active ATS",
        ),
        Rung(
            "load-b",
            "load-b",
            ("Successful load into working buffer",),
            "verified-b",
            "ATS B never reached a working buffer while A ran",
            "already in progress",
        ),
        Rung(
            "verified-b",
            "validate-b",
            ("Verify ATS Table: command count",),
            "updated-b",
            "sc refused B's form: there would be nothing to switch to",
        ),
        Rung(
            "updated-b",
            "activate-b",
            ("Successfully Updated",),
            "load-seg",
            "B never became sc's loaded ATS",
        ),
        Rung(
            "load-seg",
            "load-seg",
            ("Successful load into working buffer",),
            "verified-seg",
            "the segment for B never reached a working buffer",
            "already in progress",
        ),
        Rung(
            "verified-seg",
            "validate-seg",
            ("Verify ATS Table: command count",),
            "updated-seg",
            "sc refused the segment's form",
        ),
        Rung(
            "updated-seg",
            "activate-seg",
            ("Successfully Updated",),
            "counted",
            "the segment never reached sc's memory",
        ),
        Rung(
            "counted",
            "",
            ("Update Append ATS Table",),
            "append-b",
            "sc never counted the segment",
        ),
    )
}


def main(argv: list[str] | None = None) -> int:
    """Fly the A/B rollover; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=255.0, help="wall seconds to observe")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd: Packet = pkts["CFE_TBL_CMD"]
    sc_cmd: Packet = pkts["SC_CMD"]
    sc_hk = pkts["SC_HK_TLM"]
    sc_hk_pull = pkts["SC_SEND_HK"]
    fcs_hk = pkts["FCS_HK_TLM"]

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    rv = Rollover()
    fcs_ctr: FcsCounters | None = None
    hk: dict[str, int] = {}

    a = AtsSequence()
    a.add_command(A_ENABLE, "FCS_CMD.EnableCmd")
    a.add_command(A_NOOP_1, "FCS_CMD.NoopCmd")
    a.add_command(A_ABANDONED, "FCS_CMD.NoopCmd")
    b = AtsSequence(table_name=ATS_B)
    b.add_command(B_ORIGINAL, "FCS_CMD.NoopCmd")
    # B already holds command 1, so the appended row is numbered from 2: SC_ProcessAppend
    # keys merged rows by COMMAND NUMBER and a reused number silently REPLACES the live
    # entry's offset record. Number this wrong and B loses its own NOOP@230 to the merge -
    # FCS takes three commands instead of four and the "handover" quietly amputates B.
    seg = AtsSequence(table_name=APPEND_TABLE_NAME, buffer_bytes=APPEND_BUFF_BYTES, cmd_start=2)
    gains = {"Kp_0": NEW_KP[0], "Kp_1": NEW_KP[1], "Kp_2": NEW_KP[2]}
    seg.add_command(B_APPENDED, "FCS_SET_GAIN", gains)

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    rungs = {
        "load-a": tbl_load(tbl_cmd, f"/cf/{A_FILE}"),
        "validate-a": tbl_validate(tbl_cmd, ATS_NAME),
        "activate-a": tbl_activate(tbl_cmd, ATS_NAME),
        "start-a": sc_start_ats(sc_cmd),
        "load-b": tbl_load(tbl_cmd, f"/cf/{B_FILE}"),
        "validate-b": tbl_validate(tbl_cmd, ATS_B),
        "activate-b": tbl_activate(tbl_cmd, ATS_B),
        "load-seg": tbl_load(tbl_cmd, f"/cf/{SEG_FILE}"),
        "validate-seg": tbl_validate(tbl_cmd, APPEND_TABLE_NAME),
        "activate-seg": tbl_activate(tbl_cmd, APPEND_TABLE_NAME),
        "append-b": sc_append_ats(sc_cmd, ats_num=2),
        "switch": sc_switch_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        """Step onto a rung: send its command (if any), then listen for its word."""
        if stage == "start-a":
            rv.starts += 1
            send(rungs["start-a"])
            rv.stage = "running-a"
            rv.due_at = time.monotonic() + GAP
            rv.deadline = time.monotonic() + GAP + START_WAIT
            rv.mark = len(log.evs_events)
            return
        if stage not in LADDER:
            rv.stage = stage
            rv.due_at = time.monotonic() + GAP
            rv.deadline = time.monotonic() + GAP + RUNG_WAIT
            rv.mark = len(log.evs_events)
            return
        rung = LADDER[stage]
        if rung.command:
            send(rungs[rung.command])
        rv.stage = stage
        rv.due_at = time.monotonic() + GAP
        rv.deadline = time.monotonic() + GAP + RUNG_WAIT
        rv.mark = len(log.evs_events)

    def put(name: str, data: bytes) -> str:
        """Carry one image into /cf over CFDP and return the craft's verdict line."""
        token = cf_put.login()
        with tempfile.TemporaryDirectory(prefix="rollover_") as ground:
            src = Path(ground) / name
            src.write_bytes(data)
            verdict = cf_put.put(src, f"/cf/{name}", token=token)
        return f"{name}: CFDP landed {len(data)} B ({verdict.get('delivery_code')})"

    print(
        f"connected; A={ATS_NAME} (ENABLE@{A_ENABLE}, NOOP@{A_NOOP_1}, NOOP@{A_ABANDONED}); "
        f"B={ATS_B} (NOOP@{B_ORIGINAL}) + appended SET_GAIN@{B_APPENDED} numbered from 2; "
        f"switch asked at ~{SWITCH_FROM} s"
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
                hk = {
                    "cmd": sc_hk.wire_get(pkt, ".CmdCtr"),
                    "err": sc_hk.wire_get(pkt, ".CmdErrCtr"),
                    "ats": sc_hk.wire_get(pkt, ".AtsCmdCtr"),
                    "state": sc_hk.wire_get(pkt, ".AtpState"),
                    "pend": sc_hk.wire_get(pkt, ".SwitchPendFlag"),
                    "append_arg": sc_hk.wire_get(pkt, ".AppendCmdArg"),
                }
                hk["next"] = int.from_bytes(pkt[sc_hk.byte_offset(".NextAtsTime") :][:8], "little")
                rv.next_tags.append(hk["next"])
                rv.hk_rows += 1
                rv.pend_reads.append(hk["pend"])
                if hk["pend"]:
                    rv.pend_seen = True

            now = time.monotonic()

            if rv.stage == "idle" and log.sensor_count >= 3:
                try:
                    print(put(A_FILE, a.image(description="orrery rollover: ATS A")))
                    print(put(B_FILE, b.image(description="orrery rollover: ATS B")))
                    print(put(SEG_FILE, seg.image(description="orrery rollover: segment for B")))
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                climb("load-a")

            elif rv.stage in LADDER and now >= rv.due_at:
                rung = LADDER[rv.stage]
                mark = rv.seg_mark if rv.stage in ("counted", "append-b") else rv.mark
                line = next(
                    (said(log, w, mark) for w in rung.words if said(log, w, mark) is not None),
                    None,
                )
                stuck = said(log, rung.stuck_word, rv.mark) if rung.stuck_word else None
                if line:
                    print(f"{rv.stage}: {line!r}")
                    climb(rung.after)
                elif stuck and rv.reloads < 3:
                    rv.reloads += 1
                    if "seg" in rv.stage:
                        table, retry = APPEND_TABLE_NAME, "load-seg"
                    elif "-b" in rv.stage:
                        table, retry = ATS_B, "load-b"
                    else:
                        table, retry = ATS_NAME, "load-a"
                    send(tbl_abort(tbl_cmd, table))
                    print(f"{rv.stage}: {stuck!r} - withdrew {table}, offering again")
                    climb(retry)
                elif stuck:
                    print(f"{rv.stage}: refused three times over ({stuck!r})")
                    rv.stage = "stuck"
                elif now >= rv.deadline:
                    print(
                        f"{rv.stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    rv.stage = "stuck"

            elif rv.stage == "running-a" and now >= rv.due_at:
                if said(log, "Execution Started", rv.mark):
                    print(f"'ATS A Execution Started' at sim t~{log.max_frame}")
                    climb("await-two")  # A's first two rows, then B is staged
                elif said(log, "Not Loaded", rv.mark) and rv.starts < 5:
                    climb("start-a")
                elif now >= rv.deadline:
                    print("ATS A never started")
                    rv.stage = "stuck"

            elif rv.stage == "await-two" and fcs_ctr and fcs_ctr.command >= 2:
                print(
                    f"A has fired twice (fcs took {fcs_ctr.command}) at sim t~{log.max_frame}; "
                    f"staging B while the ATP owns A"
                )
                climb("load-b")

            elif rv.stage == "append-b" and now >= rv.due_at:
                if not rv.merge_word:
                    send(rungs["append-b"])
                    rv.stage = "merging-b"
                    rv.due_at = time.monotonic() + GAP
                    rv.deadline = time.monotonic() + GAP + RUNG_WAIT
                    continue
            elif rv.stage == "merging-b" and now >= rv.due_at:
                words = said(log, "ATS entries appended", rv.seg_mark)
                if words:
                    rv.merge_word = words
                    state = hk.get("state")
                    print(
                        f"{words!r} at sim t~{log.max_frame} (A keeps running: atp state {state})"
                    )
                    climb("switch")
                elif now >= rv.deadline:
                    print("sc never answered APPEND_ATS {B}: nothing to switch to")
                    rv.stage = "stuck"

            elif rv.stage == "switch" and now >= rv.due_at:
                if log.max_frame < SWITCH_FROM:
                    continue
                if not rv.pend_word:
                    send(rungs["switch"])
                    # CATCH the queue, don't hope for it. Measured on flight one: EID 31
                    # at t=58.211, "ATS Switched from A to B" at t=59.028 - the ATP
                    # services its own queue on the next frame, so SwitchPendFlag is set
                    # for under a second. And SC housekeeping is a RESPONSE to
                    # SC_SEND_HK, not a free-running feed, so a monitor that waits for
                    # the next packet sees this flag only ever 0 and concludes that
                    # nothing was ever queued. The pull goes out behind the switch, in
                    # the same breath, then once per beat of the window below - the
                    # mission's own pattern (the contact bench pulls FCS_SEND_HK the
                    # same way for exactly the same reason).
                    send(build_cmd(sc_hk_pull.msgid, 0))
                    rv.hk_pulls += 1
                    rv.stage = "switched"
                    rv.due_at = time.monotonic() + GAP
                    rv.deadline = time.monotonic() + GAP + RUNG_WAIT
                    rv.mark = len(log.evs_events)
            elif rv.stage == "switched" and now >= rv.due_at:
                pend = said(log, "Switch ATS is Pending", rv.mark)
                done = said(log, "ATS Switched from", rv.mark)
                if not done:
                    # still inside the pending window: keep the ledger fresh so the
                    # flag has a packet to appear in
                    send(build_cmd(sc_hk_pull.msgid, 0))
                    rv.hk_pulls += 1
                if pend and not rv.pend_word:
                    rv.pend_word = pend
                    print(f"{pend!r} at sim t~{log.max_frame}")
                if done:
                    rv.switched_word = done
                    rv.switched_at = log.max_frame
                    rv.fcs_at_switch = fcs_ctr.command if fcs_ctr else None
                    n = rv.fcs_at_switch
                    print(f"{done!r} at sim t~{log.max_frame}; fcs had taken {n} commands")
                    rv.stage = "live"
                elif now >= rv.deadline:
                    print(
                        f"no handover within {RUNG_WAIT:.0f} s "
                        f"(pend word: {rv.pend_word!r}) - stage {rv.stage}"
                    )
                    rv.stage = "stuck"

            if rv.stage == "live" and log.max_frame >= B_ORIGINAL + 10:
                reason = _verify(log, rv, fcs_ctr, hk)
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(f"flight: stage={rv.stage} switched_at={rv.switched_at} frames={log.max_frame}")
        print(f"NextAtsTime ledger: {_distinct(rv.next_tags)}")
        print(f"events: {event_digest(log)}")
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        print(f"sc hk: {hk}")
        print(f"ROLLOVER FAILED: {reason}")
        return 1
    print("ROLLOVER OK")
    return 0


def _verify(
    log: FrameLog, rv: Rollover, fcs_ctr: FcsCounters | None, hk: dict[str, int]
) -> str | None:
    """The handover, graded on the beacon alone."""
    if fcs_ctr is None or not hk:
        return "no housekeeping: nothing to grade"
    if rv.merge_word is None or "Append ATS B command" not in rv.merge_word:
        return f"the append never named ATS B as its target (EID 98 word: {rv.merge_word!r})"
    if rv.pend_word is None:
        return "SWITCH_ATS never said 'Switch ATS is Pending': the handover was never queued"
    if rv.switched_word is None or "from A to B" not in rv.switched_word:
        return (
            f"no handover witnessed (expected 'ATS Switched from A to B', got {rv.switched_word!r})"
        )
    if not rv.pend_seen:
        return (
            f"housekeeping never showed SwitchPendFlag set although {rv.hk_pulls} SC_SEND_HK "
            f"pull(s) landed ({rv.hk_rows} SC_HK_TLM rows read, flag values {rv.pend_reads}): "
            "the queue is real (EID 31 spoke) but the beacon cannot show it"
        )

    # 1. the abandonment law: A's row at 120 must NOT have fired.
    if fcs_ctr.command != 4:
        return (
            f"FCS took {fcs_ctr.command} commands, expected 4 (A: ENABLE, NOOP - B: SET_GAIN, "
            f"NOOP): A's abandoned row at {A_ABANDONED} s "
            + (
                "fired anyway, so the handover was not a kill"
                if fcs_ctr.command > 4
                else "went missing (check the append's cmd_start: a reused command number "
                "REPLACES the live row)"
            )
        )
    if fcs_ctr.error:
        return f"FCS refused {fcs_ctr.error} stored commands: every FC here exists"

    # 2. the queue really moved: A's pending 120 read on the beacon, then B's 70.
    wanted = [A_ABANDONED << 16, B_APPENDED << 16, B_ORIGINAL << 16]
    if not _order_seen(rv.next_tags, wanted):
        return (
            f"NextAtsTime never showed the handover as {wanted} (A's pending row, then B's "
            f"appended row, then B's own); it read {_distinct(rv.next_tags)}"
        )

    # 3. B's appended row fired under the new authority, on the causality floor.
    gain = _gain_frame(log)
    if gain is None:
        return "B's appended SET_GAIN never moved the gains"
    if gain < B_APPENDED:
        return f"the gain switch appeared at frame {gain}, before its own tag {B_APPENDED}"

    # 4. the drain path was NOT taken: a switch is a kill, not a completion.
    if said(log, "ATS A Execution Completed", 0) is not None:
        return (
            "ATS A reported COMPLETION: this flight drained A rather than switching, so the "
            "abandonment law went untested (move the switch earlier relative to A's queue)"
        )
    if said(log, "ATS B Execution Completed", 0) is None:
        return "ATS B never completed: its own rows did not all run"
    counts: dict[int, int] = {}
    for app, eid, _t in log.evs_events:
        if app == "SC":
            counts[eid] = counts.get(eid, 0) + 1
    if counts.get(EID_SKIP_VOICE, 0):
        return (
            f"the skip voice spoke {counts[EID_SKIP_VOICE]} time(s): the handover was expected "
            "to find no past rows in B (its earliest row is ahead of the switch)"
        )
    if counts.get(EID_SWITCH_PEND, 0) != 1 or counts.get(EID_SWITCHED, 0) != 1:
        return (
            f"switch ledger wrong: pend={counts.get(EID_SWITCH_PEND, 0)} "
            f"switched={counts.get(EID_SWITCHED, 0)}, expected 1 and 1"
        )
    if counts.get(EID_APPEND_MERGED, 0) != 1 or counts.get(EID_COUNTED, 0) != 1:
        return (
            f"append ledger wrong: counted={counts.get(EID_COUNTED, 0)} "
            f"merged={counts.get(EID_APPEND_MERGED, 0)}, expected 1 and 1"
        )

    boot = sum(1 for a, _e, s in log.evs_events if a == "SC" and "Rejected: RTS Disabled" in s)
    if hk.get("err", 0) != boot:
        return (
            f"CmdErrCtr={hk['err']}: a rollover that works charges nothing beyond the "
            f"{boot} boot refusal(s)"
        )
    if hk.get("cmd") != 3:
        return f"SC CmdCtr={hk['cmd']}: expected 3 (START, APPEND to B, SWITCH)"
    if hk.get("ats") != 4:
        return f"sc put {hk['ats']} entries on the bus, expected 4 (A: 2, B: 2)"
    if hk.get("pend"):
        return "SwitchPendFlag still set at the end: the ATP never serviced its own queue"
    if hk.get("append_arg") != 2:
        return f"AppendCmdArg={hk['append_arg']}: the craft does not remember appending to ATS B"

    print(
        f"  appended to the IDLE ATS while A ran: {rv.merge_word!r}\n"
        f"  queued: {rv.pend_word!r} -> honoured: {rv.switched_word!r} at frame {rv.switched_at} "
        f"(fcs had taken {rv.fcs_at_switch} commands)\n"
        f"  the beacon's view of the handover is time running BACKWARD: "
        f"{A_ABANDONED} s (A, pending) -> {B_APPENDED} s (B) -> {B_ORIGINAL} s (B)\n"
        f"  A's row at {A_ABANDONED} s never fired: FCS took exactly 4 commands, 0 refused\n"
        f"  B's appended row fired under the new authority at frame {gain} (tag {B_APPENDED})\n"
        f"  no 'ATS A Execution Completed' (a kill, not a drain); 'ATS B Execution Completed' "
        f"seen; skip voice silent; queue caught with {rv.hk_pulls} SC_SEND_HK pull(s)\n"
        f"  CmdCtr=3, CmdErrCtr={hk['err']} (boot only), AppendCmdArg={hk['append_arg']}"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
