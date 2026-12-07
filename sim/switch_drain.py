"""THE SILENT SWITCH: a rollover asked for against a DRAINING ladder is cancelled with no word.

The trap the capacity answer walks into. ``SWITCH_ATS`` is only a request; the ATP
services it at a wake where ``NextCmdTime > CurrentTime`` - and ``SC_CompareAbsTime``
is STRICTLY greater. So a pending switch is serviced at EVERY wake whose next row is
still ahead of the clock, and the one wake that can cancel it is the wake where the
LAST row itself fires: there ``NextCmdTime == CurrentTime`` fails the compare, the
row executes, the ATP finds no next row, calls ``SC_KillAts()``, reports "ATS A
Execution Completed" (EID 87) and clears ``SwitchPendFlag`` - with NO event of its
own. Upstream's comment is blunt about the intent: "stop any switch that is pending
... for the safe switch pend, that is a no-no". What that means for whoever is flying
the mission:

  * the ground's last word was "Switch ATS is Pending" (EID 31), and ``CmdCtr``
    counted the switch as ACCEPTED;
  * the craft's reply is a completion event that says nothing about the handover it
    just threw away, and ``CmdErrCtr`` is not charged for the drop;
  * and the beacon keeps agreeing with itself: ``CurrAtsId`` still reads ATSA
    (``SC_KillAts`` does not clear it) while ``AtpState`` reads IDLE. That looks
    exactly like a ladder that finished normally, because it IS exactly that.

So the drop is detectable ONLY by an absence: the event that must appear, EID 34 "ATS
Switched from A to B", does not. That is what this bench grades, and it is why the
bench exists - a monitor watching counters sees a healthy mission.

THE WINDOW IS ONE SECOND WIDE, and the first two flights found it by missing it. A
pend is serviced at any wake where the next row is still ahead, so asking while A has
a row pending in the future just produces a handover (flight two: asked at frame 74,
EID 31 at the craft's t=73.00056, EID 34 followed - serviced). The ask has to be
queued for the DRAIN wake, which means sending it after that wake's predecessor has
run and before the drain row is due. The trigger is therefore the CRAFT's own physics
time, read off the beacon's sensor rows (``SimTimeS``) - the frame id is no good, it
runs a step ahead of the clock the sequencer decides on.

Flown on a 1 Hz world: A = ENABLE@22, NOOP@45, NOOP@75 (drains at 75); B = NOOP@90,
NOOP@110, staged while A runs. Three sibling laws ride along:

  1. ``SWITCH`` with the destination empty (before B is staged) - EID 32 "Switch ATS
     Failure: Destination ATS Not Loaded", charged to ``CmdErrCtr``;
  2. the cancellation itself - EID 31 queued, ``SwitchPendFlag`` observed set on a
     pulled packet, EID 87 draining the ladder, flag back to 0, EID 34 never;
  3. ``SWITCH`` again once the ATP is idle - EID 33 "Switch ATS Rejected: ATP is
     idle", charged: a dropped handover cannot be retried as a switch, because the
     request is valid only while a ladder is EXECUTING.

And the recovery, which is the useful half: START B directly. B's loaded rows were
untouched by the cancelled switch, ``ATS B Execution Started`` follows, both rows
fire on their tags with the skip voice silent (they lie ahead of the clock), and
``CurrAtsId`` finally moves 1 -> 2. Final ledger: five rows fired (A's three, B's
two), ``CmdCtr`` = 3 (START A, the switch that was ACCEPTED, START B), ``CmdErrCtr``
= the boot RTS refusal + the two refusals above - and nothing at all for the switch
the craft silently dropped.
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
from sim.append_rollover import ATS_B, sc_switch_ats
from sim.ats_compose import AtsSequence
from sim.fcs_probe import FrameLog, wire_float
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import (
    ATS_NAME,
    GAP,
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

A_FILE, B_FILE = "sc_drain_a.tbl", "sc_drain_b.tbl"
A_ROWS = (22, 45, 75)  # the last one is what makes the ladder DRAIN at 75
B_ROWS = (90, 110)  # staged while A runs, fired only after the recovery START
ASK_EMPTY_AT = 24.0  # SWITCH while B holds nothing: EID 32
ASK_IDLE_AT = 78.0  # SWITCH after the drain: EID 33
START_B_AT = 85.0  # the recovery: before B's first row is due
GRADE_AT = 118.0  # B's last row plus margin
# The trap's window, in the CRAFT's seconds. A pend is serviced at every wake whose
# next row is still ahead (SC_CompareAbsTime is strictly greater), so the only wake
# that can cancel one is the wake where the last row itself fires. Receiving
# SimTimeS = 74 proves wake 74 has run and the drain wake is a second away: ask then
# and the command is queued for the wake that will throw it away.
ASK_PEND_AT = float(A_ROWS[-1]) - 1.0

# read from sc_events.h and pinned offline against the SendEvent call that carries
# each one (tests/test_ats_append.py)
EID_NOT_LDED, EID_PEND, EID_IDLE, EID_SWITCHED = 32, 31, 33, 34
EID_COMPLETED, EID_SKIP_VOICE = 87, 140
STATE_IDLE, STATE_EXECUTING = 2, 5
ATS_ID_A, ATS_ID_B = 1, 2


@dataclass
class Drained:
    """What the bench witnessed, so the report is written from facts."""

    stage: str = "idle"
    due_at: float = math.inf
    deadline: float = math.inf
    mark: int = 0
    starts: int = 0
    reloads: int = 0
    asks: dict[str, float] = field(default_factory=dict)  # which ask, at what sim time
    words: dict[str, str] = field(default_factory=dict)
    pend_seen: bool = False  # housekeeping caught SwitchPendFlag set
    pend_reads: list[int] = field(default_factory=list)
    completed_at: float = -1.0  # sim time of the drain (EID 87)
    state_after_drain: int | None = None
    curr_after_drain: int | None = None  # CurrAtsId while the dead ladder is "current"
    curr_after_recovery: int | None = None
    ledger: list[tuple[float, int]] = field(default_factory=list)  # (sim s, NextAtsTime)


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
            "sc refused B's form",
        ),
        Rung(
            "updated-b",
            "activate-b",
            ("Successfully Updated",),
            "armed",
            "B never became sc's loaded ATS: the pend ask would meet EID 32 again",
        ),
    )
}


def _distinct(values: list[int]) -> list[int]:
    """Repeats collapsed, order kept."""
    out: list[int] = []
    for value in values:
        if not out or out[-1] != value:
            out.append(value)
    return out


def main(argv: list[str] | None = None) -> int:
    """Fly the silent-switch rungs; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=165.0, help="wall seconds to observe")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd: Packet = pkts["CFE_TBL_CMD"]
    sc_cmd: Packet = pkts["SC_CMD"]
    sc_hk = pkts["SC_HK_TLM"]
    sc_hk_pull = pkts["SC_SEND_HK"]
    fcs_hk = pkts["FCS_HK_TLM"]
    sensor = pkts["BSK_LINK_SENSOR_FRAME_TLM"]

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    dr = Drained()
    fcs_ctr: FcsCounters | None = None
    hk: dict[str, int] = {}
    pend_mark = 0  # event-log floor for the drain: set when the switch is asked for
    sim_now = 0.0  # the newest physics time seen on the beacon
    pulled_at = -1  # one SC_SEND_HK per physics frame, no more
    hk_rows = 0  # housekeeping packets seen, so the grade can wait for a fresh one
    fresh_at = -1  # hk_rows count when the final ask went out

    a = AtsSequence()
    a.add_command(A_ROWS[0], "FCS_CMD.EnableCmd")
    for tag in A_ROWS[1:]:
        a.add_command(tag, "FCS_CMD.NoopCmd")
    b = AtsSequence(table_name=ATS_B)
    for tag in B_ROWS:
        b.add_command(tag, "FCS_CMD.NoopCmd")

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    def pull(force: bool = False) -> None:
        """Ask for one housekeeping packet - at most one per physics frame.

        ``SwitchPendFlag`` lives under a second and ``SC_HK_TLM`` is a RESPONSE to
        ``SC_SEND_HK``, so the flag is observable only if the ground asks. But asking
        at LOOP cadence floods the sequencer's pipe: flight two pulled on every poll
        for a second and the craft answered with 16 x "Msg Limit Err, MsgId 0x18aa,
        pipe SC_CMD_PIPE". One ask per frame is all a 1 Hz law can use anyway.
        """
        nonlocal pulled_at
        if not force and pulled_at == int(sim_now):
            return
        pulled_at = int(sim_now)
        send(build_cmd(sc_hk_pull.msgid, 0))

    rungs = {
        "load-a": tbl_load(tbl_cmd, f"/cf/{A_FILE}"),
        "validate-a": tbl_validate(tbl_cmd, ATS_NAME),
        "activate-a": tbl_activate(tbl_cmd, ATS_NAME),
        "load-b": tbl_load(tbl_cmd, f"/cf/{B_FILE}"),
        "validate-b": tbl_validate(tbl_cmd, ATS_B),
        "activate-b": tbl_activate(tbl_cmd, ATS_B),
        "start-a": sc_start_ats(sc_cmd),
        "start-b": sc_start_ats(sc_cmd, ats_num=2),
        "switch": sc_switch_ats(sc_cmd),
    }

    def go(stage: str, wait: float = RUNG_WAIT) -> None:
        """Move to a stage, with a fresh event mark and no command sent."""
        dr.stage = stage
        dr.due_at = time.monotonic() + GAP
        dr.deadline = time.monotonic() + GAP + wait
        dr.mark = len(log.evs_events)

    def climb(stage: str) -> None:
        """Step onto a rung: send its command (if any), then listen for its word."""
        if stage == "start-a":
            dr.starts += 1
            send(rungs["start-a"])
            go("running-a", START_WAIT)
            return
        rung = LADDER.get(stage)
        if rung is not None and rung.command:
            send(rungs[rung.command])
        go(stage)

    def put(name: str, data: bytes) -> str:
        """Carry one image into /cf over CFDP and return the craft's verdict line."""
        token = cf_put.login()
        with tempfile.TemporaryDirectory(prefix="drain_") as ground:
            src = Path(ground) / name
            src.write_bytes(data)
            verdict = cf_put.put(src, f"/cf/{name}", token=token)
        return f"{name}: CFDP landed {len(data)} B ({verdict.get('delivery_code')})"

    print(
        f"connected; A={ATS_NAME} rows {A_ROWS} (drains at {A_ROWS[-1]}), "
        f"B={ATS_B} rows {B_ROWS}; SWITCH queued at craft t={ASK_PEND_AT:.0f} for the "
        f"drain wake, recovery START of B at t={START_B_AT:.0f}"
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
            if msgid == sensor.msgid:
                # the physics time the wake that produced this row carried. wire_get
                # hands back the raw bits: a float64 field needs wire_float, and the
                # first flight proved the difference (it read 4.6e18 "seconds" and
                # every time-gated ask fired at once).
                sim_now = wire_float(pkt, sensor.byte_offset(".SimTimeS"))
            if msgid == fcs_hk.msgid:
                fcs_ctr = FcsCounters(pkt, fcs_hk)
            elif msgid == sc_hk.msgid:
                hk = {
                    "cmd": sc_hk.wire_get(pkt, ".CmdCtr"),
                    "err": sc_hk.wire_get(pkt, ".CmdErrCtr"),
                    "ats": sc_hk.wire_get(pkt, ".AtsCmdCtr"),
                    "state": sc_hk.wire_get(pkt, ".AtpState"),
                    "pend": sc_hk.wire_get(pkt, ".SwitchPendFlag"),
                    "curr": sc_hk.wire_get(pkt, ".CurrAtsId"),
                }
                hk["next"] = int.from_bytes(pkt[sc_hk.byte_offset(".NextAtsTime") :][:8], "little")
                hk_rows += 1
                dr.ledger.append((sim_now, hk["next"]))
                dr.pend_reads.append(hk["pend"])
                if hk["pend"]:
                    dr.pend_seen = True
                if dr.completed_at > 0 and dr.state_after_drain is None:
                    if hk["state"] == STATE_IDLE:
                        dr.state_after_drain = hk["state"]
                        dr.curr_after_drain = hk["curr"]
                # "watch-b" closes when the Started event surfaces, which can beat
                # the answer to the recovery ask by a packet. The row is still the
                # transient if it postdates the START and shows B executing - and
                # only the window 85..110 can show state 5, so nothing else can
                # stamp this field. The GRADE itself is unmoved: EXECUTING with
                # CurrAtsId=2, exactly as before.
                if dr.stage in ("watch-b", "grade") and sim_now >= START_B_AT:
                    if hk["state"] == STATE_EXECUTING:
                        dr.curr_after_recovery = hk["curr"]

            now = time.monotonic()

            if dr.stage == "idle" and log.sensor_count >= 3:
                try:
                    print(put(A_FILE, a.image(description="orrery drain rung: ATS A")))
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                climb("load-a")

            elif dr.stage in LADDER and now >= dr.due_at:
                rung = LADDER[dr.stage]
                line = next(
                    (
                        said(log, w, dr.mark)
                        for w in rung.words
                        if said(log, w, dr.mark) is not None
                    ),
                    None,
                )
                stuck = said(log, rung.stuck_word, dr.mark) if rung.stuck_word else None
                if line:
                    print(f"{dr.stage}: {line!r}")
                    climb(rung.after)
                elif stuck and dr.reloads < 3:
                    dr.reloads += 1
                    table = ATS_B if dr.stage.endswith("-b") else ATS_NAME
                    send(tbl_abort(tbl_cmd, table))
                    print(f"{dr.stage}: {stuck!r} - withdrew {table}, offering again")
                    climb("load-b" if dr.stage.endswith("-b") else "load-a")
                elif stuck:
                    reason = f"{dr.stage}: refused three times over ({stuck!r})"
                    print(reason)
                    dr.stage = "stuck"
                elif now >= dr.deadline:
                    reason = (
                        f"{dr.stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    print(reason)
                    dr.stage = "stuck"

            elif dr.stage == "running-a" and now >= dr.due_at:
                if said(log, "Execution Started", dr.mark):
                    print(f"'ATS A Execution Started' at craft t~{sim_now:.0f}")
                    go("refuse-empty")
                elif said(log, "Not Loaded", dr.mark) and dr.starts < 5:
                    climb("start-a")
                elif now >= dr.deadline:
                    reason = "ATS A never started"
                    print(reason)
                    dr.stage = "stuck"

            elif dr.stage == "refuse-empty" and sim_now >= ASK_EMPTY_AT:
                # B holds nothing yet: SWITCH must answer EID 32 rather than pend
                send(rungs["switch"])
                dr.asks["empty"] = sim_now
                go("empty-wait")

            elif dr.stage == "empty-wait" and now >= dr.due_at:
                word = said(log, "Destination ATS Not Loaded", dr.mark)
                if word:
                    dr.words["empty"] = word
                    print(f"{word!r} at craft t~{sim_now:.0f}")
                    try:
                        print(put(B_FILE, b.image(description="orrery drain rung: ATS B")))
                    except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                        reason = f"the airgap held B: {held}"
                        break
                    climb("load-b")
                elif said(log, "Switch ATS Rejected", dr.mark) is not None:
                    idle = said(log, "Switch ATS Rejected", dr.mark) or ""
                    reason = (
                        f"SWITCH at t={dr.asks.get('empty')} met an IDLE ATP instead of an "
                        f"empty destination: {idle!r} - A was not executing, so EID 32 could "
                        "not be reached"
                    )
                    print(reason)
                    dr.stage = "stuck"
                elif now >= dr.deadline:
                    reason = "SWITCH into an empty destination was not refused by name"
                    print(reason)
                    dr.stage = "stuck"

            elif dr.stage == "armed" and sim_now >= ASK_PEND_AT:
                # the window: wake 74 has run (its row reached the beacon) and the
                # drain wake is a second away. Pull first so the queue is on the
                # record before it disappears.
                pull(force=True)  # what the ATP's future was, immediately before
                send(rungs["switch"])
                # and one behind it: the request is queued after the switch, so its
                # answer carries SwitchPendFlag SET. The first flight pulled only
                # before, and read the flag at 0 on its way to proving the queue.
                pull(force=True)
                dr.asks["pend"] = sim_now
                # the drain's search floor. "Execution Completed" can land while this
                # stage is still waiting for EID 31; re-marking on entry to the drain
                # would search PAST the event it is waiting for (flight three stalled
                # exactly there).
                pend_mark = dr.mark
                print(
                    f"SWITCH asked at craft t={sim_now:.2f}, one second before the drain at "
                    f"{A_ROWS[-1]}"
                )
                go("pend-wait")

            elif dr.stage == "pend-wait" and now >= dr.due_at:
                word = said(log, "Switch ATS is Pending", dr.mark)
                if word:
                    dr.words["pend"] = word
                    print(f"{word!r} at craft t~{sim_now:.0f}")
                    go("drain")
                elif said(log, "Switch ATS Rejected", dr.mark) is not None:
                    idle = said(log, "Switch ATS Rejected", dr.mark) or ""
                    reason = (
                        f"the switch was REJECTED instead of queued at t={sim_now:.1f}: "
                        f"{idle!r} - the ladder had already drained before the ask landed, so "
                        "the silent-cancel branch was never reached"
                    )
                    print(reason)
                    dr.stage = "stuck"
                elif now >= dr.deadline:
                    reason = "sc never answered the SWITCH at all (no EID 31, no refusal)"
                    print(reason)
                    dr.stage = "stuck"

            elif dr.stage == "drain" and now >= dr.due_at:
                completed = said(log, "ATS A Execution Completed", pend_mark)
                if completed:
                    dr.words["completed"] = completed
                    dr.completed_at = sim_now
                    print(f"{completed!r} at craft t~{sim_now:.0f} - the pend died here")
                    go("idle-wait")
                else:
                    pull()  # keep the flag observable while the ladder still runs
                    if now >= dr.deadline:
                        reason = (
                            f"the ladder never drained within {RUNG_WAIT:.0f} s of the queued "
                            f"switch (no 'ATS A Execution Completed'), so the cancelled switch "
                            f"was never tested; craft t={sim_now:.1f}"
                        )
                        print(reason)
                        dr.stage = "stuck"

            elif dr.stage == "idle-wait" and sim_now >= ASK_IDLE_AT:
                send(rungs["switch"])
                dr.asks["idle"] = sim_now
                go("idle-refuse-wait")

            elif dr.stage == "idle-refuse-wait" and now >= dr.due_at:
                word = said(log, "Switch ATS Rejected", dr.mark)
                if word:
                    dr.words["idle"] = word
                    print(f"{word!r} at craft t~{sim_now:.0f}")
                    go("recover")
                elif now >= dr.deadline:
                    reason = "a SWITCH against an idle ATP was not refused by name (EID 33)"
                    print(reason)
                    dr.stage = "stuck"

            elif dr.stage == "recover" and sim_now >= START_B_AT:
                dr.starts += 1
                send(rungs["start-b"])
                # The recovery transient is only observable if ASKED FOR inside its
                # window. Nothing pulled SC_HK between the drain tail (t=75) and the
                # grade pull (t=118), so the state-5 row that stamps
                # curr_after_recovery arrived only by the luck of other pollers on
                # this slot (the digest re-fly 2026-12-07 caught the miss: the craft
                # ran B honestly - final HK read curr=2 - and the witness blinked).
                # START-B is already injected, and injection is ordered, so the
                # answer to this ask cannot predate the START it describes.
                pull(force=True)
                print(f"recovery: START {ATS_B} at craft t={sim_now:.1f}")
                go("watch-b")

            elif dr.stage == "watch-b" and now >= dr.due_at:
                if said(log, "ATS B Execution Started", dr.mark):
                    print(f"'ATS B Execution Started' at craft t~{sim_now:.0f}")
                    go("grade")
                elif said(log, "Not Loaded", dr.mark) and dr.starts < 8:
                    print("  B not startable yet, asking again")
                    dr.starts += 1
                    send(rungs["start-b"])
                elif now >= dr.deadline:
                    reason = "the recovery START never took: B never ran"
                    print(reason)
                    dr.stage = "stuck"

            elif dr.stage == "grade" and sim_now >= GRADE_AT:
                # the ledger this grade reads has to postdate the last command it
                # counts: housekeeping is only sent when asked, so ask once and wait
                # for the answer rather than grading a packet from before the recovery
                if fresh_at < 0:
                    pull(force=True)
                    fresh_at = hk_rows
                elif hk_rows > fresh_at:
                    reason = _verify(log, dr, fcs_ctr, hk)
                    ok = reason is None
                    break
    finally:
        client.close()

    if not ok:
        print(f"flight: stage={dr.stage} asks={dr.asks} craft t={sim_now:.1f}")
        print(f"words: {dr.words}")
        print(f"SwitchPendFlag readings: {_distinct(dr.pend_reads)}")
        print(f"NextAtsTime ledger: {_distinct([tag for _t, tag in dr.ledger])}")
        print(f"events: {event_digest(log)}")
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        print(f"sc hk: {hk}")
        print(f"SILENT SWITCH FAILED: {reason}")
        return 1
    print("SILENT SWITCH OK")
    return 0


def _verify(
    log: FrameLog, dr: Drained, fcs_ctr: FcsCounters | None, hk: dict[str, int]
) -> str | None:
    """The queue, the silent drop, the two refusals, and the recovery."""
    if fcs_ctr is None or not hk:
        return "no housekeeping: nothing to grade"
    if dr.words.get("pend") is None:
        return f"the switch was never queued (EID {EID_PEND}): nothing was cancelled silently"
    if not dr.pend_seen:
        return (
            f"SwitchPendFlag was never seen set (readings {dr.pend_reads}): the queue is "
            "claimed by EID 31 but the beacon never showed it"
        )
    if dr.completed_at < 0:
        return f"no 'ATS A Execution Completed' (EID {EID_COMPLETED}): the drain never happened"

    counts: dict[int, int] = {}
    for app, eid, _t in log.evs_events:
        if app == "SC":
            counts[eid] = counts.get(eid, 0) + 1

    # THE FINDING: the handover the ground asked for and the craft silently dropped.
    if counts.get(EID_SWITCHED, 0) != 0:
        return (
            f"EID {EID_SWITCHED} spoke {counts[EID_SWITCHED]} time(s): the switch was SERVICED, "
            "so this flight never met the drain-cancel branch (the ask landed while a row was "
            "still ahead of the clock)"
        )
    # EID 87 carries the ATS letter ("ATS %c Execution Completed"), so A's drain and B
    # finishing normally are the same id: count them apart or a healthy B looks wrong
    # match the whole phrase: "ATS" itself contains an A, so a bare letter test is
    # always true and the witness would pass on any pair of events
    drained = sum(
        1 for a, e, s in log.evs_events if a == "SC" and e == EID_COMPLETED and "ATS A " in s
    )
    finished_b = sum(
        1 for a, e, s in log.evs_events if a == "SC" and e == EID_COMPLETED and "ATS B " in s
    )
    if drained != 1:
        return f"EID {EID_COMPLETED} for ATS A spoke {drained} time(s), expected 1 (the drain)"
    if finished_b != 1:
        return (
            f"EID {EID_COMPLETED} for ATS B spoke {finished_b} time(s), expected 1 (the recovery)"
        )
    if dr.state_after_drain != STATE_IDLE:
        return f"AtpState after the drain reads {dr.state_after_drain}, expected {STATE_IDLE}"
    if hk.get("pend"):
        return "SwitchPendFlag still set at the end: the drain did not clear the queue"
    if dr.curr_after_drain != ATS_ID_A:
        return (
            f"CurrAtsId after the drain reads {dr.curr_after_drain}, expected {ATS_ID_A} - the "
            "claim that the beacon keeps naming the dead ladder is wrong"
        )

    # the two sibling refusals
    if counts.get(EID_NOT_LDED, 0) != 1 or counts.get(EID_IDLE, 0) != 1:
        return (
            f"switch refusal ledger wrong: not-loaded={counts.get(EID_NOT_LDED, 0)} idle="
            f"{counts.get(EID_IDLE, 0)}, expected 1 and 1"
        )

    # the recovery: B ran, untouched by the cancelled switch, on its own tags
    if counts.get(EID_SKIP_VOICE, 0):
        return (
            f"the skip voice spoke {counts[EID_SKIP_VOICE]} time(s): B's rows were expected to "
            "lie ahead of the clock at the recovery START"
        )
    if said(log, "ATS B Execution Completed", 0) is None:
        return "ATS B never completed: the recovery did not run B's whole ladder"
    if dr.curr_after_recovery != ATS_ID_B:
        return f"CurrAtsId after the recovery reads {dr.curr_after_recovery}, expected {ATS_ID_B}"

    # the whole ledger: five stored rows fired, nothing refused, nothing double-run
    if fcs_ctr.command != 5:
        return (
            f"FCS took {fcs_ctr.command} commands, expected 5 (A: {len(A_ROWS)}, B: "
            f"{len(B_ROWS)}) - a sixth means the cancelled handover still moved the ATP, a "
            "fourth means a row was lost"
        )
    if fcs_ctr.error:
        return f"FCS refused {fcs_ctr.error} stored commands: every FC here exists"
    boot = sum(1 for a, _e, s in log.evs_events if a == "SC" and "Rejected: RTS Disabled" in s)
    if hk.get("err", 0) != boot + 2:
        return (
            f"CmdErrCtr={hk.get('err')}: expected {boot} boot refusal(s) + EID {EID_NOT_LDED} "
            f"+ EID {EID_IDLE} = {boot + 2}. Anything more means a refusal went uncounted; "
            "anything less means the cancelled switch was charged after all"
        )
    if hk.get("cmd") != 3:
        return (
            f"SC CmdCtr={hk['cmd']}: expected 3 (START A, the SWITCH that was ACCEPTED, START "
            "B). The accepted switch is the trap: the command counter says it worked"
        )
    if hk.get("ats") != 5:
        return f"sc put {hk['ats']} entries on the bus, expected 5 (A's 3 then B's 2)"

    print(
        f"  SWITCH queued at craft t={dr.asks['pend']:.2f}, one second before the drain: "
        f"{dr.words['pend']!r}\n"
        f"  the queue was real on the beacon: SwitchPendFlag read set {_distinct(dr.pend_reads)}\n"
        f"  the drain answered instead: {dr.words['completed']!r} at t={dr.completed_at:.0f}, "
        f"and EID {EID_SWITCHED} ('ATS Switched') NEVER SPOKE\n"
        f"  the beacon keeps agreeing with itself: CurrAtsId={dr.curr_after_drain} (still "
        f"ATSA), AtpState={dr.state_after_drain} (IDLE), SwitchPendFlag back to 0\n"
        f"  a retried SWITCH cannot recover it: {dr.words['idle']!r}\n"
        f"  the recovery is START B: {ATS_B} ran its own ladder, CurrAtsId -> "
        f"{dr.curr_after_recovery}, both rows fired, skip voice silent\n"
        f"  EID {EID_NOT_LDED} and EID {EID_IDLE} were charged; NOTHING was charged for the "
        f"dropped handover: CmdErrCtr={hk['err']} = {boot} boot + 2\n"
        f"  CmdCtr=3 - the accepted switch counts as a success; FCS took exactly 5 commands"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
