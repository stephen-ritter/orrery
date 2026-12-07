"""JUMP_ATS: re-plan a RUNNING ladder from the ground, and what a mis-aimed jump costs.

The last sibling of the append family, and the one a months-long plan actually needs
when a pass moves: ``JUMP_ATS`` (CC 9) carries ONE number - a packed u64 tag - and
the ATP walks its own time-index list, marking every LOADED row before that tag
SKIPPED and resuming at the first row at or after it. This bench flies all three of
its outcomes on one ladder, in the order a real re-plan would meet them:

  1. **Jump forward, resume mid-ladder.** Ladder = ENABLE@22, NOOP@45, NOOP@60,
     NOOP@90, NOOP@120. At ~47 s, with 22 and 45 executed and 60 still pending,
     ``JUMP {tag 90}``: EID 123 names the list entry it stopped on, EID 40 says
     "Next ATS command time in the ATP was set to 1980-001-00:01:30.000" - the
     operator-readable form of the new next-fire, which the bench checks reads
     90 s and not some other number - and the graft's voice (EID 140) names the
     row it passed by: ``Jump ATS 1: 1 row(s) passed by - tags 60.000 through
     60.000 SKIPPED``. NOOP@60 never fires. NOOP@90 and NOOP@120 still do.
  2. **Jump past the end, and the ladder dies.** At ~95 s, with 120 pending,
     ``JUMP {tag 200}``: the walk exhausts the list, so EID 39 says "Jump Cmd: All
     ATS commands were skipped, ATS stopped", the voice repeats with the
     ``", ATS stopped"`` tail, ``AtpState`` returns to IDLE (2) and NOOP@120 never
     fires. A mistyped jump is not a no-op; it is a kill, and the ledger for it is
     CmdErrCtr, not CmdCtr.
  3. **Jump with nothing running: refused by name.** EID 41 "ATS Jump Failed: No
     active ATS", charged to CmdErrCtr. (The guard is ``AtpState == EXECUTING``, so
     a ladder that has just been stopped cannot be re-jumped back to life - the
     ground has to START again, and START re-runs the skip law.)

The second voice is the subtle one, and the reason the two jumps are flown on the
SAME ladder: the walk marks a row SKIPPED only ``if the ATS command is loaded and
ready to run`` - a row that is already SKIPPED or EXECUTED is left alone. So jump
two counts ONE row passed by (120), not two: 60 was already skipped by jump one and
is not recounted. A voice that said 2 here would be a voice nobody could trust when
they reconstruct what the mission lost.

The ground has to speak the craft's units here or nothing else matters: the jump's
``NewTime`` is the PACKED tag ``(secs << 16) | frac`` at 1/65536 s - ``SC_PackAbsTime``
in C, ``ats_compose.pack_tag`` on the ground, built from the SAME encoder that stamps
the rows, so a jump aimed at a row lands on that row's tag by construction. Sent in
plain seconds it would land 65536x away; the craft would accept it and stop the
ladder, and the event line would read like the plan had run out.

Final ledger, graded: FCS takes exactly THREE commands (22, 45, 90 - 60 and 120
abandoned), 0 refused; SC CmdCtr=2 (START + the one jump that resumed), CmdErrCtr =
boot 1 + stopped 1 + refused 1; AtsCmdCtr=3; no "ATS A Execution Completed" - the
ATP was stopped, not drained, and the difference is exactly the two rows.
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
from sim.ats_compose import AtsSequence, pack_tag
from sim.fcs_probe import FrameLog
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

JUMP_FILE = "sc_jump_a.tbl"
ENABLE_AT, SKIP_1_AT, LAND_AT, SKIP_2_AT = 22, 60, 90, 120  # the ladder's rows
JUMP_ONE_AT, JUMP_TWO_AT, JUMP_THREE_AT = 47, 95, 128  # when the ground asks
BEYOND_END = 200  # jump two: past the last row, so the ladder dies

# the event ids, read from the header that builds and checked offline against the
# SendEvent call that carries each one (tests/test_ats_append.py pins every pair)
EID_STOPPED, EID_RESUMED, EID_NOT_ACT = 39, 40, 41
EID_LIST_ENTRY, EID_SKIP_VOICE = 123, 140
STATE_IDLE, STATE_EXECUTING = 2, 5  # sc.xml's Status enumeration
NOTHING_PENDING = 2**64 - 1  # all-ones: the beacon's "no next row" sentinel


def sc_jump_ats(sc_cmd: Packet, tag: int) -> bytes:
    """SC JUMP_ATS (CC 9): one packed u64 tag, padded to the 16 B struct sc measures."""
    return build_cmd(sc_cmd.msgid, 9, struct.pack("<Q", tag))


@dataclass
class Jumped:
    """What the bench witnessed, so the report is written from facts."""

    stage: str = "idle"
    due_at: float = math.inf
    deadline: float = math.inf
    mark: int = 0
    starts: int = 0
    reloads: int = 0
    asks: int = 0  # JUMP_ATS commands put on the wire
    words: dict[str, str] = field(default_factory=dict)
    voices: list[str] = field(default_factory=list)  # every EID 140 line, in order
    resumed_word: str | None = None
    stopped_word: str | None = None
    refused_word: str | None = None
    state_after_stop: int | None = None  # AtpState as read after the ladder died
    ledger: list[tuple[int, int]] = field(default_factory=list)  # (frame, NextAtsTime)
    jumped_at: list[int] = field(default_factory=list)  # frame of each ask


def _voice_rows(line: str) -> tuple[int, int, int] | None:
    """(count, first tag secs, last tag secs) out of a skip voice, or None.

    "Jump ATS 1: 1 row(s) passed by - tags 60.000 through 60.000 SKIPPED" is the
    operator's only account of what a jump cost, so the numbers are PARSED, not
    eyeballed: a voice that names the wrong range is worse than silence.
    """
    if "row(s) passed by" not in line or "tags" not in line:
        return None
    count = next((int(t) for t in line.replace(":", " ").split() if t.isdigit()), None)
    tags = [p for p in line.replace("tags ", "").split() if "." in p]
    if count is None or len(tags) < 2:
        return None
    return count, int(tags[0].split(".")[0]), int(tags[1].split(".")[0])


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
            "the ladder never reached a working buffer",
            "already in progress",
        ),
        Rung(
            "verified-a",
            "validate-a",
            ("Verify ATS Table: command count",),
            "updated-a",
            "sc refused the ladder's form",
        ),
        Rung(
            "updated-a",
            "activate-a",
            ("Successfully Updated",),
            "start-a",
            "the ladder never became sc's active ATS",
        ),
    )
}


def main(argv: list[str] | None = None) -> int:
    """Fly the jump rungs; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=170.0, help="wall seconds to observe")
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
    jp = Jumped()
    fcs_ctr: FcsCounters | None = None
    hk: dict[str, int] = {}

    ladder = AtsSequence()
    ladder.add_command(ENABLE_AT, "FCS_CMD.EnableCmd")
    ladder.add_command(SKIP_1_AT - 15, "FCS_CMD.NoopCmd")  # the row that fires (45)
    ladder.add_command(SKIP_1_AT, "FCS_CMD.NoopCmd")  # abandoned by jump one (60)
    ladder.add_command(LAND_AT, "FCS_CMD.NoopCmd")  # the jump's landing row (90)
    ladder.add_command(SKIP_2_AT, "FCS_CMD.NoopCmd")  # abandoned by jump two (120)

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    def pull() -> None:
        """Ask for one housekeeping packet, now."""
        send(build_cmd(sc_hk_pull.msgid, 0))

    def ask(tag: float) -> None:
        """Aim a jump at a tag and pull housekeeping behind it.

        The pull is not decoration: EID 40 has already re-set the ATP's next fire,
        and the only beacon proof that the plan moved - a NextAtsTime reading 90
        while the world still reads 47 - lives in the packet asked for right now.
        """
        send(sc_jump_ats(sc_cmd, pack_tag(tag)))
        jp.asks += 1
        jp.jumped_at.append(log.max_frame)
        pull()

    rungs = {
        "load-a": tbl_load(tbl_cmd, f"/cf/{JUMP_FILE}"),
        "validate-a": tbl_validate(tbl_cmd, ATS_NAME),
        "activate-a": tbl_activate(tbl_cmd, ATS_NAME),
        "start-a": sc_start_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        """Step onto a rung: send its command (if any), then listen for its word."""
        if stage == "start-a":
            jp.starts += 1
            send(rungs["start-a"])
            jp.stage = "running-a"
        else:
            rung = LADDER.get(stage)
            if rung is not None and rung.command:
                send(rungs[rung.command])
            jp.stage = stage
        jp.due_at = time.monotonic() + GAP
        jp.deadline = time.monotonic() + GAP + (START_WAIT if stage == "start-a" else RUNG_WAIT)
        jp.mark = len(log.evs_events)

    def put(name: str, data: bytes) -> str:
        """Carry one image into /cf over CFDP and return the craft's verdict line."""
        token = cf_put.login()
        with tempfile.TemporaryDirectory(prefix="jump_") as ground:
            src = Path(ground) / name
            src.write_bytes(data)
            verdict = cf_put.put(src, f"/cf/{name}", token=token)
        return f"{name}: CFDP landed {len(data)} B ({verdict.get('delivery_code')})"

    print(
        f"connected; ladder {ATS_NAME}: ENABLE@{ENABLE_AT}, NOOP@{SKIP_1_AT - 15}, "
        f"NOOP@{SKIP_1_AT}, NOOP@{LAND_AT}, NOOP@{SKIP_2_AT}; jumps aimed at "
        f"tag {LAND_AT} (~{JUMP_ONE_AT}s), tag {BEYOND_END} (~{JUMP_TWO_AT}s), "
        f"then a refusal (~{JUMP_THREE_AT}s)"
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
                }
                hk["next"] = int.from_bytes(pkt[sc_hk.byte_offset(".NextAtsTime") :][:8], "little")
                jp.ledger.append((log.max_frame, hk["next"]))
                if jp.stage == "stopped" and hk["state"] == STATE_IDLE:
                    jp.state_after_stop = STATE_IDLE

            now = time.monotonic()

            if jp.stage == "idle" and log.sensor_count >= 3:
                try:
                    print(put(JUMP_FILE, ladder.image(description="orrery jump rung: ladder")))
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                climb("load-a")

            elif jp.stage in LADDER and now >= jp.due_at:
                rung = LADDER[jp.stage]
                line = next(
                    (
                        said(log, w, jp.mark)
                        for w in rung.words
                        if said(log, w, jp.mark) is not None
                    ),
                    None,
                )
                stuck = said(log, rung.stuck_word, jp.mark) if rung.stuck_word else None
                if line:
                    print(f"{jp.stage}: {line!r}")
                    climb(rung.after)
                elif stuck and jp.reloads < 3:
                    jp.reloads += 1
                    send(tbl_abort(tbl_cmd, ATS_NAME))
                    print(f"{jp.stage}: {stuck!r} - withdrew {ATS_NAME}, offering again")
                    climb("load-a")
                elif stuck:
                    print(f"{jp.stage}: refused three times over ({stuck!r})")
                    jp.stage = "stuck"
                elif now >= jp.deadline:
                    print(
                        f"{jp.stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    jp.stage = "stuck"

            elif jp.stage == "running-a" and now >= jp.due_at:
                if said(log, "Execution Started", jp.mark):
                    print(f"'ATS A Execution Started' at sim t~{log.max_frame}")
                    climb("jump-one")
                elif said(log, "Not Loaded", jp.mark) and jp.starts < 5:
                    climb("start-a")
                elif now >= jp.deadline:
                    print("the ladder never started")
                    jp.stage = "stuck"

            elif jp.stage == "jump-one" and log.max_frame >= JUMP_ONE_AT:
                # after the rows at 22 and 45 have fired, before 60 is due. Pull once
                # BEFORE the command: the ledger is sampled sparsely, and flight one
                # proved what that costs - the plan moved 45 -> 90 between samples and
                # the row at 60 never appeared, so the beacon could not distinguish
                # "the ATP leapt over its own next row" from "the ATP never had one".
                # Two samples bracketing the command turn that gap into a receipt.
                pull()
                ask(LAND_AT)
                print(f"jump one aimed at tag {LAND_AT} at sim t~{log.max_frame}")
                climb("resume-wait")

            elif jp.stage == "resume-wait" and now >= jp.due_at:
                resumed = said(log, "Next ATS command time in the ATP", jp.mark)
                if resumed and not jp.resumed_word:
                    jp.resumed_word = resumed
                    print(f"{resumed!r}")
                voice = [
                    t
                    for a, e, t in log.evs_events[jp.mark :]
                    if a == "SC" and e == EID_SKIP_VOICE and t not in jp.voices
                ]
                if voice:
                    jp.voices.append(voice[0])
                    print(f"  voice: {voice[0]!r}")
                if resumed and jp.voices:
                    climb("jump-two")
                elif now >= jp.deadline:
                    print("the jump neither resumed a ladder nor named a skipped row")
                    jp.stage = "stuck"

            elif jp.stage == "jump-two" and log.max_frame >= JUMP_TWO_AT:
                ask(BEYOND_END)
                print(f"jump two aimed at tag {BEYOND_END} (past the end) at sim t~{log.max_frame}")
                climb("stopped")

            elif jp.stage == "stopped" and now >= jp.due_at:
                stopped = said(log, "All ATS commands were skipped", jp.mark)
                if stopped and not jp.stopped_word:
                    jp.stopped_word = stopped
                    print(f"{stopped!r}")
                voice = [
                    t
                    for a, e, t in log.evs_events[jp.mark :]
                    if a == "SC" and e == EID_SKIP_VOICE and t not in jp.voices
                ]
                if voice:
                    jp.voices.append(voice[0])
                    print(f"  voice: {voice[0]!r}")
                if stopped and len(jp.voices) >= 2:
                    climb("jump-three")
                elif now >= jp.deadline:
                    print("jumping past the end neither stopped the ladder nor named a row")
                    jp.stage = "stuck"

            elif jp.stage == "jump-three" and log.max_frame >= JUMP_THREE_AT:
                ask(LAND_AT)
                print(f"jump three, with nothing running, at sim t~{log.max_frame}")
                climb("refuse-wait")

            elif jp.stage == "refuse-wait" and now >= jp.due_at:
                refused = said(log, "ATS Jump Failed", jp.mark)
                if refused:
                    jp.refused_word = refused
                    print(f"{refused!r}")
                    # one fresh packet so the error ledger this grade reads already
                    # carries the refusal it is about to count
                    pull()
                    jp.stage = "settle"
                    jp.due_at = time.monotonic() + GAP
                elif now >= jp.deadline:
                    print("a jump with nothing running was not refused by name")
                    jp.stage = "stuck"

            elif jp.stage == "settle" and now >= jp.due_at:
                reason = _verify(log, jp, fcs_ctr, hk)
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(f"flight: stage={jp.stage} asks={jp.asks} at frames={jp.jumped_at}")
        print(f"voices: {jp.voices}")
        print(f"NextAtsTime ledger: {_distinct([tag for _f, tag in jp.ledger])}")
        print(f"events: {event_digest(log)}")
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        print(f"sc hk: {hk}")
        print(f"JUMP FAILED: {reason}")
        return 1
    print("JUMP OK")
    return 0


def _verify(
    log: FrameLog, jp: Jumped, fcs_ctr: FcsCounters | None, hk: dict[str, int]
) -> str | None:
    """The three jump outcomes, their voices, and the ledger they leave behind."""
    if fcs_ctr is None or not hk:
        return "no housekeeping: nothing to grade"
    if jp.asks != 3:
        return f"the bench asked for {jp.asks} jumps, expected 3 (resume, stop, refuse)"

    counts: dict[int, int] = {}
    for app, eid, _t in log.evs_events:
        if app == "SC":
            counts[eid] = counts.get(eid, 0) + 1

    # 1. the resumed jump: the ATP's next fire moved to the landing row's tag
    if jp.resumed_word is None:
        return "no 'Next ATS command time in the ATP was set to' (EID 40): no jump resumed"
    if "00:01:30" not in jp.resumed_word:
        return (
            f"the resume line does not read 90 s (00:01:30): {jp.resumed_word!r} - the operator "
            "is being told about a different landing than the ground aimed for"
        )
    if counts.get(EID_LIST_ENTRY, 0) != 1:
        return (
            f"EID {EID_LIST_ENTRY} (jump time <= list entry) spoke "
            f"{counts.get(EID_LIST_ENTRY, 0)} time(s), expected 1"
        )
    values = [tag for _frame, tag in jp.ledger]
    if not _order_seen(values, [(SKIP_1_AT - 15) << 16, SKIP_1_AT << 16, LAND_AT << 16]):
        return (
            "the beacon never showed the plan moving: NextAtsTime should read the row at "
            f"{SKIP_1_AT - 15}, then the row at {SKIP_1_AT} (pulled just before the ask), then "
            f"the landing row {LAND_AT}; it read {_distinct(values)}"
        )
    # the leap, which is the whole meaning of "passed by" on a monitor: the ATP's next
    # fire read the landing tag while the world had not even reached the skipped row.
    # A fire counter cannot show this - it counts commands, not the plan.
    leap = next((frame for frame, tag in jp.ledger if tag == LAND_AT << 16), None)
    if leap is None or leap >= SKIP_1_AT:
        return (
            f"NextAtsTime never read {LAND_AT} while the clock was still before "
            f"{SKIP_1_AT} (first such reading: frame {leap}) - so nothing on the beacon shows "
            "the row at that tag was overtaken rather than simply not scheduled"
        )

    # 2. the two voices: each names exactly the rows ITS jump passed by
    if len(jp.voices) != 2:
        return f"the skip voice spoke {len(jp.voices)} time(s), expected one per jump: {jp.voices}"
    parsed = [_voice_rows(v) for v in jp.voices]
    if parsed[0] != (1, SKIP_1_AT, SKIP_1_AT):
        return (
            f"jump one's voice should count 1 row at tag {SKIP_1_AT}, it said {jp.voices[0]!r} "
            f"(parsed {parsed[0]})"
        )
    if parsed[1] != (1, SKIP_2_AT, SKIP_2_AT):
        return (
            f"jump two's voice should count 1 row at tag {SKIP_2_AT} - NOT 2, because a row "
            f"already SKIPPED is left alone and never recounted - it said {jp.voices[1]!r} "
            f"(parsed {parsed[1]})"
        )
    if jp.voices[0].rstrip().endswith("ATS stopped"):
        return f"jump one resumed a ladder but its voice claims it stopped one: {jp.voices[0]!r}"
    if not jp.voices[1].rstrip().endswith("ATS stopped"):
        return f"jump two killed the ladder but its voice does not say so: {jp.voices[1]!r}"

    # 3. the stopped jump: EID 39, IDLE state, and the end-of-plan sentinel on the ledger
    if jp.stopped_word is None or counts.get(EID_STOPPED, 0) != 1:
        return (
            f"jumping past the end did not report a stopped ladder (EID {EID_STOPPED} "
            f"x{counts.get(EID_STOPPED, 0)}, expected 1)"
        )
    if jp.state_after_stop != STATE_IDLE:
        return f"AtpState after the stop reads {jp.state_after_stop}, expected {STATE_IDLE} (IDLE)"
    if counts.get(EID_NOT_ACT, 0) != 1:
        return (
            f"EID {EID_NOT_ACT} (jump with nothing running) spoke "
            f"{counts.get(EID_NOT_ACT, 0)} time(s), expected 1: the idle guard either has "
            "no teeth or spoke twice"
        )
    if values[-1] != NOTHING_PENDING:
        return f"after the stop the ledger reads {values[-1]}, expected the all-ones sentinel"
    held = [frame for frame, tag in jp.ledger if tag == SKIP_2_AT << 16 and frame > jp.jumped_at[1]]
    if held:
        return (
            f"the stopped ATP still advertised a future row at {SKIP_2_AT} (frames {held}): "
            "a killed ladder must hold nothing"
        )

    # 4. the whole ledger: four rows stored, three fired, two abandoned, nothing refused
    if fcs_ctr.command != 3:
        return (
            f"FCS took {fcs_ctr.command} commands, expected 3 (ENABLE@{ENABLE_AT}, "
            f"NOOP@{SKIP_1_AT - 15}, NOOP@{LAND_AT}): rows at {SKIP_1_AT} and {SKIP_2_AT} "
            "were supposed to be skipped, and a fourth command means one of them fired"
        )
    if fcs_ctr.error:
        return f"FCS refused {fcs_ctr.error} commands: every FC here exists"
    if said(log, "ATS A Execution Completed", 0) is not None:
        return (
            "ATS A reported COMPLETION: the ladder drained instead of being stopped, so the "
            "past-the-end jump never met the branch under test"
        )
    boot = sum(1 for a, _e, s in log.evs_events if a == "SC" and "Rejected: RTS Disabled" in s)
    if hk.get("err", 0) != boot + 2:
        return (
            f"CmdErrCtr={hk.get('err')}: expected {boot} boot refusal(s) + the stopped jump + "
            f"the refused jump = {boot + 2}"
        )
    if hk.get("cmd") != 2:
        return (
            f"SC CmdCtr={hk['cmd']}: expected 2 (START + the one jump that resumed). A stopped "
            "or refused jump charges the error ledger, never the command counter"
        )
    if hk.get("ats") != 3:
        return f"sc put {hk['ats']} entries on the bus, expected 3 (the two skips are not entries)"

    print(
        f"  jump one at frame {jp.jumped_at[0]} (world t~{jp.jumped_at[0]}, tag {LAND_AT}): "
        f"{jp.resumed_word!r}\n"
        f"  its voice names what it cost: {jp.voices[0]!r}\n"
        f"  the beacon saw the plan LEAP: NextAtsTime read {LAND_AT} at frame {leap}, while "
        f"the world had not reached the skipped row at {SKIP_1_AT}\n"
        f"  jump two at frame {jp.jumped_at[1]} went PAST the end: {jp.stopped_word!r}\n"
        f"  its voice counts ONE row ({SKIP_2_AT}), not two - {SKIP_1_AT} was already SKIPPED "
        "and is never recounted\n"
        f"  jump three with nothing running: {jp.refused_word!r}\n"
        f"  AtpState back to {jp.state_after_stop} (IDLE), ledger at the all-ones sentinel\n"
        f"  FCS took exactly 3 commands, 0 refused; rows at {SKIP_1_AT} and {SKIP_2_AT} never "
        f"fired; no 'Execution Completed' (killed, not drained)\n"
        f"  CmdCtr=2 (START + the jump that resumed), CmdErrCtr={hk['err']} = {boot} boot + "
        "stopped + refused"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
