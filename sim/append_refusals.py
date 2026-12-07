"""Append REFUSALS: the three doors that say no, and the numbers the "no" quotes.

sim/append_flight proved the merge works. This bench holds the refusals to
account, because a door that only ever opened has never had to say anything true
while refusing. Nothing here starts a ladder: the guards live in
``SC_AppendAtsCmd`` and are reached with a loaded table, not a running ATP, so
the whole flight is short and nothing fires.

The guard order is part of the law, so the flight walks it in order:

  1. at boot, with NEITHER table loaded, APPEND_ATS must answer about the TARGET
     first - "Append ATS A error: ATS table is empty" (EID 100) - and not about
     the append table. An operator who is told "append table is empty" when the
     real problem is that there is no ladder to append to is being sent to the
     wrong screen;
  2. with a loaded ATS and an empty append table, the same command answers
     "Append table is empty" (EID 101) - which also proves EID 100 was not a
     catch-all;
  3. with both loaded and the segment too big for the target's remaining space,
     EID 102: "Append ATS %c error: ATS size = %d, Append size = %d, ATS buffer =
     %d". The bench PARSES those three numbers and checks them against what the
     ground computed for the same bytes - because the craft's own header
     documents ``AtsSize`` as "size in 32-bit WORDS", so an operator reading this
     line is being quoted words while ``AtpFreeBytes`` in housekeeping is bytes.
     That is not a bug, it is a units contract, and a units contract nobody
     wrote down is how a 4x misread happens at the worst possible moment.

The segment is deliberately sized to refuse by a HANDFUL, not by a mile: the ATS
is filled to 990 Noop rows (15 840 B, 3 960 words, leaving 160 B) and the segment
carries 9 SET_GAIN rows (432 B, 108 words). 3 960 + 108 = 4 068 against a 4 000
word buffer: a refusal by 68 words. If the guard had an off-by-one or a unit
slip, this is the boundary that shows it - and the ground composer still refuses
anything over ITS cap (8 000 B), so reaching this state requires the ground's own
arithmetic to be correct first.

**This rung has no digest.** The control loop is enabled from the ground, at a moment that
depends on when the client connects, so the damping start frame - and with it the trajectory
sha256 the scenario prints - differs between flights (measured: ``84e08464…`` then
``4548bb3d…``). The merge bench has a digest because its physics is scheduled by tags; this
bench schedules nothing. What reproduced exactly across the two flights is what it claims:
EID 100/101/102 once each in guard order, the fit refusal quoting 3960/108/4000, and the ATS
holding 160 B free on both sides of the refusal.

Refused WHOLE is graded, not assumed: after the fit refusal the ATS must still
read the same free space it had before the command, no "entries appended" may
appear anywhere, the sequencer's own fired-command counter must still be zero,
and the ladder must never have started. Every refusal charges CmdErrCtr; three
of them are this bench's, and the boot RTS refusal is the craft's own.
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
from sim.ats_compose import APPEND_BUFF_BYTES, APPEND_TABLE_NAME, ATS_BUFF_BYTES, AtsSequence
from sim.fcs_probe import FrameLog
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import (
    ATS_NAME,
    GAP,
    RUNG_WAIT,
    Rung,
    event_digest,
    said,
    tbl_abort,
    tbl_activate,
    tbl_load,
    tbl_validate,
)

FULL_FILE = "sc_append_full.tbl"
SEG_FILE = "sc_append_big.tbl"
FULL_ROWS = 990  # 990 * 16 B = 15 840 B: 160 B left, and 10 rows under the 1000 cap
SEG_ROWS = 9  # 9 * 48 B = 432 B: overflows the 160 B left, but by 68 words, not miles
# The craft quotes these refusals by EID (sc_events.h): the bench counts identity,
# not just words, so a different event wearing similar prose cannot pass for one.
EID_TGT_EMPTY, EID_SRC_EMPTY, EID_FIT, EID_COUNTED, EID_MERGED = 100, 101, 102, 97, 98


@dataclass
class Refusals:
    """What the bench has witnessed: the refusals in order and the words they spoke."""

    stage: str = "idle"
    due_at: float = math.inf
    deadline: float = math.inf
    mark: int = 0
    seg_mark: int = 0  # where the append segment's own story begins
    reloads: int = 0
    words: dict[str, str] = field(default_factory=dict)  # stage -> the craft's line
    free_loaded: int | None = None  # AtpFreeBytes[A] once the full ATS is inside
    free_after: int | None = None  # and after the fit refusal
    hk_after: int = 0  # housekeeping packets seen AFTER the last refusal was spoken


LADDER: dict[str, Rung] = {
    r.name: r
    for r in (
        Rung(
            "refuse-at-boot",
            "append-boot",
            ("ATS table is empty",),
            "stage-full",
            "sc answered an append to an empty ATS as if the ATS were not the problem",
        ),
        Rung(
            "load-full",
            "load-full",
            ("Successful load into working buffer",),
            "verified-full",
            "the near-full ATS never reached a working buffer",
            "already in progress",
        ),
        Rung(
            "verified-full",
            "validate-full",
            ("Verify ATS Table: command count",),
            "updated-full",
            "the craft refused to load 990 honest Noop rows: the validator is over-eager",
        ),
        Rung(
            "updated-full",
            "activate-full",
            ("Successfully Updated",),
            "refuse-source",
            "the near-full ATS never became sc's active ATS",
        ),
        Rung(
            "refuse-source",
            "append-source",
            ("Append table is empty",),
            "stage-seg",
            "sc accepted an append with nothing in the append table, after loading an ATS",
        ),
        Rung(
            "load-seg",
            "load-seg",
            ("Successful load into working buffer",),
            "verified-seg",
            "the oversized segment never reached a working buffer",
            "already in progress",
        ),
        Rung(
            "verified-seg",
            "validate-seg",
            ("Verify ATS Table: command count",),
            "updated-seg",
            "sc refused the segment's FORM: it must be refused for SIZE, which is a different law",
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
            "refuse-fit",
            "sc never counted the segment, so the fit guard was never really tested",
        ),
        Rung(
            "refuse-fit",
            "append-fit",
            ("ATS size =",),
            "graded",
            "sc merged a segment that does not fit: the ATS buffer law has no teeth",
        ),
    )
}


def compose_full() -> tuple[AtsSequence, AtsSequence]:
    """The near-full ATS and the segment that overflows it by 68 words."""
    full = AtsSequence()
    for k in range(FULL_ROWS):
        full.add_command(1.0 + k, "FCS_CMD.NoopCmd")
    seg = AtsSequence(
        table_name=APPEND_TABLE_NAME, buffer_bytes=APPEND_BUFF_BYTES, cmd_start=FULL_ROWS + 1
    )
    gains = {"Kp_0": 25.0, "Kp_1": 25.0, "Kp_2": 25.0}
    for k in range(SEG_ROWS):
        seg.add_command(5000.0 + k, "FCS_SET_GAIN", gains)
    return full, seg


def main(argv: list[str] | None = None) -> int:
    """Fly the refusal rungs; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=140.0, help="wall seconds to observe")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd: Packet = pkts["CFE_TBL_CMD"]
    sc_cmd: Packet = pkts["SC_CMD"]
    fcs_cmd: Packet = pkts["FCS_CMD"]
    sc_hk = pkts["SC_HK_TLM"]

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    rf = Refusals()
    hk: dict[str, int] = {}
    full, seg = compose_full()
    full_cost, seg_cost = full.segment_bytes(), seg.segment_bytes()

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    rungs = {
        "append-boot": sc_append_ats(sc_cmd),
        "append-source": sc_append_ats(sc_cmd),
        "append-fit": sc_append_ats(sc_cmd),
        "load-full": tbl_load(tbl_cmd, f"/cf/{FULL_FILE}"),
        "validate-full": tbl_validate(tbl_cmd, ATS_NAME),
        "activate-full": tbl_activate(tbl_cmd, ATS_NAME),
        "load-seg": tbl_load(tbl_cmd, f"/cf/{SEG_FILE}"),
        "validate-seg": tbl_validate(tbl_cmd, APPEND_TABLE_NAME),
        "activate-seg": tbl_activate(tbl_cmd, APPEND_TABLE_NAME),
    }

    def climb(stage: str) -> None:
        """Step onto a rung: send its command, then listen for its word."""
        if stage not in LADDER:  # "graded" is the bench's own terminal state, not a rung
            rf.stage = stage
            rf.due_at = rf.deadline = time.monotonic()
            return
        rung = LADDER[stage]
        if rung.command:
            send(rungs[rung.command])
        rf.stage = stage
        rf.due_at = time.monotonic() + GAP
        rf.deadline = time.monotonic() + GAP + RUNG_WAIT
        rf.mark = len(log.evs_events)

    def put(name: str, data: bytes) -> str:
        """Carry one image into /cf over CFDP and return the craft's verdict line."""
        token = cf_put.login()
        with tempfile.TemporaryDirectory(prefix="append_refuse_") as ground:
            src = Path(ground) / name
            src.write_bytes(data)
            verdict = cf_put.put(src, f"/cf/{name}", token=token)
        return f"{name}: CFDP landed {len(data)} B ({verdict.get('delivery_code')})"

    print(
        f"connected; refusal ladder on {ATS_NAME} / {APPEND_TABLE_NAME}: "
        f"{FULL_ROWS} rows = {full_cost} B inside, segment {SEG_ROWS} rows = {seg_cost} B"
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
            if msgid == sc_hk.msgid:
                hk = {
                    "err": sc_hk.wire_get(pkt, ".CmdErrCtr"),
                    "cmd": sc_hk.wire_get(pkt, ".CmdCtr"),
                    "ats": sc_hk.wire_get(pkt, ".AtsCmdCtr"),
                    "free": sc_hk.wire_get(pkt, ".AtpFreeBytes_0"),
                    "append_rows": sc_hk.wire_get(pkt, ".AppendEntryCount"),
                }
                if rf.stage == "graded":
                    rf.hk_after += 1

            now = time.monotonic()

            if rf.stage == "idle" and log.sensor_count >= 3:
                # The plant runs its OWN verdict (the world fails a run that never
                # damps the tumble), and this bench deliberately never starts a
                # ladder - so the control loop is enabled from the ground, the way
                # an operator with tables staged but no sequence running would do
                # it. The alternative is waiving the world's verdict, and a rig that
                # waves a gate cannot tell a healthy flight from a dead one. The
                # guards under test live in SC and care nothing for FCS's mode.
                send(build_cmd(fcs_cmd.msgid, 1))  # FCS ENABLE, the plain ground path
                # THE FIRST DOOR, before anything else exists on the craft.
                climb("refuse-at-boot")

            elif rf.stage in LADDER and now >= rf.due_at:
                rung = LADDER[rf.stage]
                mark = rf.seg_mark if rf.stage in ("counted", "refuse-fit") else rf.mark
                line = next(
                    (said(log, w, mark) for w in rung.words if said(log, w, mark) is not None),
                    None,
                )
                stuck = said(log, rung.stuck_word, rf.mark) if rung.stuck_word else None
                if line:
                    rf.words[rf.stage] = line
                    print(f"{rf.stage}: {line!r}")
                    if rf.stage == "counted":
                        rf.free_loaded = hk.get("free")
                    climb(rung.after)
                elif stuck and rf.reloads < 3:
                    rf.reloads += 1
                    table = ATS_NAME if rf.stage.endswith("full") else APPEND_TABLE_NAME
                    send(tbl_abort(tbl_cmd, table))
                    print(f"{rf.stage}: {stuck!r} - withdrew {table}, offering again")
                    climb("load-full" if rf.stage.endswith("full") else "load-seg")
                elif stuck:
                    print(f"{rf.stage}: refused three times over ({stuck!r})")
                    rf.stage = "stuck"
                elif now >= rf.deadline:
                    print(
                        f"{rf.stage}: the craft never said {' or '.join(rung.words)!r} within "
                        f"{RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    rf.stage = "stuck"

            elif rf.stage == "stage-full":
                try:
                    print(
                        put(FULL_FILE, full.image(description="orrery append refusals: full ATS"))
                    )
                    print(put(SEG_FILE, seg.image(description="orrery append refusals: segment")))
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                climb("load-full")

            elif rf.stage == "stage-seg":
                # with a loaded ATS and an empty append table refused (EID 101), the
                # segment goes up: from here the story is the fit guard's.
                rf.seg_mark = len(log.evs_events)
                climb("load-seg")

            elif rf.stage == "graded" and rf.hk_after >= 1:
                # the refusal's CmdErrCtr charge has to be IN the packet this grade
                # reads: flight one sampled the packet already in flight beside the
                # command and saw an error ledger one refusal behind.
                rf.free_after = hk.get("free")
                reason = _verify(log, rf, hk, full_cost, seg_cost)
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(f"flight: stage={rf.stage} words={sorted(rf.words)}")
        print(f"free bytes {rf.free_loaded} -> {rf.free_after}; hk={hk}")
        print(f"events (distinct, with counts): {event_digest(log)}")
        print(f"APPEND REFUSALS FAILED: {reason}")
        return 1
    print("APPEND REFUSALS OK")
    return 0


def _counts(log: FrameLog) -> dict[int, int]:
    """How many times the sequencer spoke each event id."""
    counts: dict[int, int] = {}
    for app, eid, _text in log.evs_events:
        if app == "SC":
            counts[eid] = counts.get(eid, 0) + 1
    return counts


def _verify(
    log: FrameLog, rf: Refusals, hk: dict[str, int], full_cost: int, seg_cost: int
) -> str | None:
    """The three refusals, their order, their units, and the refusal's completeness."""
    counts = _counts(log)
    want = {
        EID_TGT_EMPTY: 1,
        EID_SRC_EMPTY: 1,
        EID_FIT: 1,
        EID_COUNTED: 1,
        EID_MERGED: 0,
    }
    for eid, expected in want.items():
        if counts.get(eid, 0) != expected:
            return f"SC spoke EID {eid} {counts.get(eid, 0)} time(s), expected {expected}"

    order = [
        index
        for index, (app, eid, _t) in enumerate(log.evs_events)
        if app == "SC" and eid in (EID_TGT_EMPTY, EID_SRC_EMPTY, EID_FIT)
    ]
    if order != sorted(order) or len(order) != 3:
        return f"the refusals did not come in guard order (target, source, fit): {order}"

    fit = next(t for a, e, t in log.evs_events if a == "SC" and e == EID_FIT)
    numbers = [int(n) for n in fit.replace(",", " ").split() if n.isdigit()]
    if len(numbers) < 3:
        return f"the fit refusal quoted fewer than three numbers: {fit!r}"
    ats_words, append_words, buffer_words = numbers[0], numbers[1], numbers[2]
    # The craft's own header documents AtsSize as "size in 32-bit WORDS": the line
    # an operator reads is therefore in words, and this is where that is pinned.
    ground = (full_cost // 4, seg_cost // 4, ATS_BUFF_BYTES // 4)
    if (ats_words, append_words, buffer_words) != ground:
        return (
            f"the fit refusal quoted {ats_words}/{append_words}/{buffer_words}, the ground's "
            f"own arithmetic says {ground[0]}/{ground[1]}/{ground[2]} words "
            f"({full_cost}/{seg_cost}/{ATS_BUFF_BYTES} B): the numbers on the operator's "
            "screen do not match the bytes the ground moved"
        )
    if ats_words + append_words <= buffer_words:
        return f"the refusal's own numbers do not add up to an overflow: {fit!r}"

    # refused WHOLE: the ATS is exactly as it was, nothing fired, nothing started.
    if rf.free_loaded is None or rf.free_after != rf.free_loaded:
        return f"free bytes moved across a REFUSED append ({rf.free_loaded} -> {rf.free_after})"
    if rf.free_after != ATS_BUFF_BYTES - full_cost:
        return (
            f"the near-full ATS reads {rf.free_after} B free, expected "
            f"{ATS_BUFF_BYTES - full_cost}: the ground's cost and the craft's occupancy disagree"
        )
    if hk.get("ats") != 0:
        return f"the sequencer fired {hk['ats']} entries although nothing was started"
    if said(log, "Execution Started", 0) is not None:
        return "the ladder started somewhere: this bench grades stored state, not execution"
    boot = sum(1 for a, _e, s in log.evs_events if a == "SC" and "Rejected: RTS Disabled" in s)
    if hk.get("err", 0) != boot + 3:
        return (
            f"CmdErrCtr={hk.get('err')}: expected {boot} boot refusal(s) + 3 append refusals "
            f"= {boot + 3}"
        )

    print(
        f"  EID 100 (no ladder to append to): {rf.words['refuse-at-boot']!r}\n"
        f"  EID 101 (no segment yet): {rf.words['refuse-source']!r}\n"
        f"  EID 102 (does not fit): {fit!r}\n"
        f"  those three numbers are WORDS: {full_cost} B -> {ats_words}, {seg_cost} B -> "
        f"{append_words}, {ATS_BUFF_BYTES} B -> {buffer_words} (AtpFreeBytes speaks BYTES)\n"
        f"  refused whole: free stayed {rf.free_after} B, nothing fired, nothing started; "
        f"CmdErrCtr={hk['err']} = {boot} boot refusal(s) + ours 3"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
