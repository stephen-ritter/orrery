"""Months-scale tag fire: a stored ladder spans months and fires on its own frame.

The fire receipt for TAG-LAW v2 (owner-directed: "weeks to months in terms of
mission time"). Law v1 capped tags at 65 535 s (~18.2 h); v2's seconds half is
a u32, so a 30-day tag is an ordinary citizen of the tag space. Proving that
live must not take a month: the world carries a CLOCK-ORIGIN knob
(``LockstepRig.time_origin_s``), a LABEL written onto every timecode the link
feeds the craft - MET included - while Basilisk still integrates from zero.
The craft's MET therefore READS ~30 days from the first frame, an ATS tag of
exactly 30 days (+2 592 000 s) is ~100 ticks away, and the bench measures a
months-scale fire in minutes.

The honesty of the knob is pinned offline (tests/test_tag_law_v2.py): the
offset enters the clock origin only, never physics - pace math runs on
elapsed, not the label.

The ladder tells a three-entry story:

  * NOOP   @ origin+1        - past at START: SKIPPED, and the skip voice
                               (EID 140) must SPEAK the wide number (2 591 901
                               seconds - a figure law v1 could not even write);
  * ENABLE @ 2 592 000       - the receipt: a true 30-day tag, firing on the
                               frame whose timecode reads it. No torque may
                               act before that label; the effect lands within
                               a few ticks, not months late;
  * SET_GAIN @ 2 678 400     - one month AFTER the near entry: must NOT fire
                               while the bench runs. It is the far rung of the
                               same stored ladder - proof the ladder spans the
                               month without the SC tripping over it.

And the months-scale DECODE witness rides the beacon for free: SC's housekeep-
ing NextAtsTime is now a u64 packed tag. Before the near fire it reads the
near tag packed whole (169 869 332 480 - far past any v1 field); after the
fire it advances to the far tag (175 531 603 200). Two reads, both wider than
law v1's whole universe, and the bench unpacks both into seconds on the log.

Offsets, MsgIds and the ladder's measured words are imported, so this client
cannot quietly disagree with the flight dictionary or re-guess what the craft
says at each rung. The upload/activate ladder is the sub-second bench's
LADDER_SUB - the honest-table path, reused because the rung words are one
source of truth.
"""

from __future__ import annotations

import argparse
import struct
import tempfile
import time
from pathlib import Path

from codegen.eds2cosmos import build_eds
from sim import cf_put
from sim.ats_compose import AtsSequence
from sim.fcs_probe import FrameLog, wire_float
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient
from sim.scheduled_flight import (
    ATS_NAME,
    DEFAULT_KP,
    EID_SC_ATS_SKIPPED,
    GAP,
    NEW_KP,
    RUNG_WAIT,
    START_WAIT,
    FcsCounters,
    Ladder,
    ScHk,
    event_digest,
    go,
    said,
    sc_start_ats,
    tbl_abort,
    tbl_activate,
    tbl_load,
    tbl_validate,
)
from sim.subsecond_flight import LADDER_SUB

# The world's clock origin: labels start here, physics still integrates from 0.
# 2 591 900 = 30 days minus 100 s, the owner's chosen seed: the 30-day tag is
# then due ~100 ticks after the world starts (1 Hz on chief.toml).
CLOCK_OFFSET_DEFAULT = 2_591_900.0

DAY_S = 86_400
T_NEAR = 2_592_000.0  # exactly 30 days of MET: the months-scale fire receipt
T_FAR = T_NEAR + DAY_S  # 31 days: the far rung that must still be waiting

# The packed tags the beacon's NextAtsTime must show, u64, whole. Law v1's
# entire field topped out at 0xFFFFFFFF (~4.29e9); both of these are >1e11 -
# if the wire or the dictionary still spoke 32 bits the readback could not
# even hold them, let alone match.
PACK_NEAR = int(T_NEAR) << 16
PACK_FAR = int(T_FAR) << 16

# Causality windows on the 1 Hz grid: the fire posts inside the frame whose
# label reads the tag; actuation lands on the first delivered frames after
# (T+1/T+2 on a prompt host - fly_scheduled's measured law). Five seconds is
# generous for the wake plus pipe latency and stingy enough that "fired
# months late" can never pass for "fired on its frame".
CAUSAL_SLACK_S = 5.0
# Grade once the onset has had this many ticks to be followed (or not) by a
# gain switch - the far entry's non-fire needs evidence, not absence of luck.
OBSERVE_AFTER_ONSET = 5
# Safety net: grade informatively at label T_NEAR + this, if counters never
# settle the bench names what is missing instead of timing out bare.
GRADE_DEADLINE_S = 40.0

# Distinct file in /cf (<= 19 chars, the craft's OS_MAX_FILE_NAME law).
MONTHS_FILE = "sc_ats_months.tbl"


def _fits(torque: tuple, omega: tuple, kp: tuple) -> bool:
    return all(abs(t - (-k * w)) <= 1e-9 for t, k, w in zip(torque, kp, omega, strict=True))


def _onset_frame(log: FrameLog) -> int | None:
    """First frame carrying nonzero torque: ENABLE's effect (None until seen)."""
    frames = sorted(f for f, t in log.torque_by_frame.items() if any(t))
    return frames[0] if frames else None


def _gain_switch(log: FrameLog) -> int | None:
    """First torque frame that fits the NEW gain and not the default: SET_GAIN's effect."""
    for frame in sorted(f for f, t in log.torque_by_frame.items() if any(t)):
        omega = log.sensor_omega.get(frame)
        torque = log.torque_by_frame[frame]
        if omega is None:
            continue
        if _fits(torque, omega, NEW_KP) and not _fits(torque, omega, DEFAULT_KP):
            return frame
    return None


def _verify_months(
    log: FrameLog,
    simtime_by_frame: dict[int, float],
    fcs_ctr: FcsCounters | None,
    sc_last: ScHk | None,
    lad: Ladder,
    next_reads: list[int],
    origin: float,
) -> str | None:
    """None means every months-scale receipt landed; a string names the one that did not."""
    t_past = origin + 1.0

    # 1. the skip voice speaks the WIDE number: seconds the old law could not write
    voices = [t for a, eid, t in log.evs_events if a == "SC" and eid == EID_SC_ATS_SKIPPED]
    if not voices:
        return "the overtaken row (NOOP @ 2591901) was never spoken: no EID 140 on the bus"
    if "2591901" not in voices[0]:
        return f"the skip voice arrived but did not name the wide tag: {voices[0]!r}"

    # 2. the sequencer's ledger: exactly ONE entry fired; the far one waits
    if sc_last is None:
        return "no SC housekeeping row ever arrived: the sequencer's ledger is unread"
    if sc_last.ats != 1:
        return (
            f"AtsCmdCtr={sc_last.ats}, expected exactly 1: the 30-day ENABLE must fire "
            "and the 31-day SET_GAIN must still be waiting"
        )
    if sc_last.ats_err != 0:
        return f"AtsCmdErrCtr={sc_last.ats_err}: the stored entries were not honest bytes"

    # 3. FCS took exactly one command, and meant it: torque acts, no gain switch
    if fcs_ctr is None or fcs_ctr.command != 1:
        got = None if fcs_ctr is None else fcs_ctr.command
        return f"FCS CommandCounter={got}, expected exactly 1 (the far entry must not have fired)"
    if fcs_ctr.error != 0:
        return f"FCS CommandErrorCounter={fcs_ctr.error}: the near ENABLE should have been accepted"

    onset = _onset_frame(log)
    if onset is None:
        return "no torque ever acted: the 30-day ENABLE fired in sc but never reached the loop"
    t_onset = simtime_by_frame.get(onset)
    if t_onset is None:
        return f"onset frame {onset} carries no SimTimeS: cannot grade the fire in truth"
    # causality floor: a fire cannot actuate before its own label
    if t_onset < T_NEAR - 0.5:
        return (
            f"torque acted at label {t_onset:.3f}, BEFORE the 30-day tag {T_NEAR}: "
            "the ladder time-travelled"
        )
    if t_onset > T_NEAR + CAUSAL_SLACK_S:
        return (
            f"torque first acted at label {t_onset:.3f}, more than {CAUSAL_SLACK_S} s past "
            f"the tag {T_NEAR}: that is a fire on the host's clock, not the world's"
        )
    switch = _gain_switch(log)
    if switch is not None:
        t_sw = simtime_by_frame.get(switch)
        return (
            f"gain switch acted at frame {switch} (label {t_sw}): the 31-day SET_GAIN "
            "fired a month early - the widened tag no longer means what it says"
        )
    # every acted-upon frame fits the DEFAULT gain: the loop ran on the near
    # entry's ENABLE alone; the far entry never reached it
    for frame in sorted(f for f, t in log.torque_by_frame.items() if any(t)):
        omega = log.sensor_omega.get(frame)
        if omega is not None and not _fits(log.torque_by_frame[frame], omega, DEFAULT_KP):
            return f"frame {frame} fits neither gain law: the bench cannot read this torque"

    # 4. the months-scale DECODE witness: NextAtsTime, u64, read whole.
    #    Somewhere before the fire the beacon showed the near tag packed; the
    #    last row must now carry the far tag packed. Both exceed 2^32 by far.
    if PACK_NEAR not in next_reads:
        return (
            f"NextAtsTime never read the near tag packed whole ({PACK_NEAR}); "
            f"seen: {sorted(set(next_reads))[:6]} - a 32-bit field cannot hold it, "
            "and a stale dictionary would misparse two fields deep"
        )
    if not next_reads or next_reads[-1] != PACK_FAR:
        return (
            f"NextAtsTime last read {next_reads[-1] if next_reads else None}, expected the "
            f"FAR tag packed whole ({PACK_FAR} = {T_FAR:.0f} s): the ladder did not advance "
            "to its month-later rung"
        )

    near_secs, near_frac = PACK_NEAR >> 16, PACK_NEAR & 0xFFFF
    far_secs, far_frac = PACK_FAR >> 16, PACK_FAR & 0xFFFF
    print(
        f"months-scale fire proven: NOOP@{t_past:.0f} skipped (voice names it), "
        f"ENABLE@{T_NEAR:.0f} (30.0 d) acted at label {t_onset:.3f} on frame {onset}, "
        f"SET_GAIN@{T_FAR:.0f} (31.0 d) still stored and silent"
    )
    print(
        f"NextAtsTime reads: near {PACK_NEAR} (= {near_secs} s + {near_frac}/65536) -> "
        f"far {PACK_FAR} (= {far_secs} s + {far_frac}/65536), both whole - "
        f"v1's entire field topped out at {2**32 - 1}"
    )
    return None


def main(argv: list[str] | None = None) -> int:
    """Run the months-scale fire receipt; returns process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--clock-offset",
        type=float,
        default=CLOCK_OFFSET_DEFAULT,
        help="the origin the WORLD was started at (must match fly_months_tag.sh's "
        "--clock-offset: the past NOOP is anchored to it)",
    )
    ap.add_argument(
        "--duration",
        type=float,
        default=300.0,
        help="wall seconds to observe; an upper bound - a passing run grades and "
        "exits when the ledger settles. Paced 1x, the fire lands ~2 min in",
    )
    args = ap.parse_args(argv)
    block = ports(args.instance)
    t_past = args.clock_offset + 1.0
    if not t_past < T_NEAR - 30:
        raise SystemExit(
            f"clock offset {args.clock_offset} leaves the past tag ({t_past:.0f}) less than "
            f"30 s behind the 30-day tag {T_NEAR}: the ladder needs the past row truly past "
            "and the near row truly future when START_ATS lands"
        )

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd = pkts["CFE_TBL_CMD"]
    fcs_cmd = pkts["FCS_CMD"]
    sc_cmd = pkts["SC_CMD"]
    sc_hk = pkts["SC_HK_TLM"]
    fcs_hk = pkts["FCS_HK_TLM"]
    next_off = sc_hk.byte_offset(".NextAtsTime")
    next_leaf = next(i for i in sc_hk.items if i.name.endswith(".NextAtsTime"))
    if next_leaf.bits != 64:
        raise SystemExit(
            "the ground dictionary decodes NextAtsTime at "
            f"{next_leaf.bits} bits: the model door missed the graft shadow "
            "(codegen.eds2cosmos.build_eds) - the readback would misparse two fields deep"
        )

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    simtime_by_frame: dict[int, float] = {}
    sensor_sim_off = log.sensor.byte_offset(".SimTimeS")
    fcs_ctr: FcsCounters | None = None
    sc_last: ScHk | None = None
    next_reads: list[int] = []  # every NextAtsTime seen, in order: the decode ledger

    def send(data: bytes) -> None:
        client.send_packet(data)

    rungs = {
        "load-good": tbl_load(tbl_cmd, f"/cf/{MONTHS_FILE}"),
        "validate": tbl_validate(tbl_cmd, ATS_NAME),
        "activate": tbl_activate(tbl_cmd, ATS_NAME),
        "start": sc_start_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        if stage == "start":
            lad.starts += 1
            send(rungs["start"])
            go(log, lad, "running", time.monotonic(), GAP, START_WAIT)
            return
        rung = LADDER_SUB[stage]
        send(rungs[rung.command])
        go(log, lad, stage, time.monotonic(), GAP, RUNG_WAIT)

    print(
        f"connected; FCS_CMD=0x{fcs_cmd.msgid:04X} SC_CMD=0x{sc_cmd.msgid:04X}; "
        f"clock origin {args.clock_offset:.0f} s; months ladder: "
        f"NOOP@{t_past:.0f} (past) ENABLE@{T_NEAR:.0f} (30 d) SET_GAIN@{T_FAR:.0f} (31 d); "
        f"packed far tag {PACK_FAR} (u64)"
    )

    ok = False
    reason = "deadline expired"
    lad = Ladder()
    deadline = time.monotonic() + args.duration

    try:
        while time.monotonic() < deadline:
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            if msgid == log.sensor.msgid:
                frame = int(struct.unpack_from("<Q", pkt, log.sensor.byte_offset(".Frame"))[0])
                simtime_by_frame[frame] = wire_float(pkt, sensor_sim_off)
            elif msgid == fcs_hk.msgid:
                fcs_ctr = FcsCounters(pkt, fcs_hk)
            elif msgid == sc_hk.msgid:
                sc_last = ScHk(pkt, sc_hk)
                next_reads.append(int.from_bytes(pkt[next_off : next_off + 8], "little"))

            now = time.monotonic()
            if lad.stage == "idle" and log.sensor_count >= 3:
                # Compose the month: the past row speaks a seconds figure the old
                # law could not write; the near row IS 30 days; the far row is a
                # month beyond it, stored in the same image.
                seq = AtsSequence()
                seq.add_command(t_past, "FCS_CMD.NoopCmd")  # past at START: skipped
                seq.add_command(T_NEAR, "FCS_CMD.EnableCmd")  # the receipt
                gains = {"Kp_0": NEW_KP[0], "Kp_1": NEW_KP[1], "Kp_2": NEW_KP[2]}
                seq.add_command(T_FAR, "FCS_SET_GAIN", gains)  # the far rung: must wait
                image = seq.image(description="orrery months-scale fire ATS")
                try:
                    token = cf_put.login()
                    with tempfile.TemporaryDirectory(prefix="months_uplink_") as ground:
                        src = Path(ground) / MONTHS_FILE
                        src.write_bytes(image)
                        verdict = cf_put.put(src, f"/cf/{MONTHS_FILE}", token=token)
                        print(
                            f"{MONTHS_FILE}: CFDP txn {verdict.get('transaction_id')} landed "
                            f"{len(image)} bytes ({verdict.get('condition_code')}/"
                            f"{verdict.get('file_status')}/{verdict.get('delivery_code')})"
                        )
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                print(
                    f"ATS uplinked into /cf at sim t~{log.max_frame}: three entries, "
                    f"the widest tag {T_FAR:.0f} s = {T_FAR / DAY_S:.2f} days"
                )
                climb("load-good")

            elif lad.stage in LADDER_SUB and now >= lad.due_at:
                rung = LADDER_SUB[lad.stage]
                words = next((w for w in rung.words if said(log, w, lad.mark) is not None), None)
                stuck = said(log, rung.stuck_word, lad.mark) if rung.stuck_word else None
                if words:
                    print(f"{lad.stage}: {said(log, words, lad.mark)!r}")
                    climb(rung.after)
                elif stuck and lad.reloads < 3:
                    lad.reloads += 1
                    print(
                        f"{lad.stage}: {stuck!r} - withdrawing and offering again ({lad.reloads}/3)"
                    )
                    send(tbl_abort(tbl_cmd, ATS_NAME))
                    go(log, lad, "load-good", time.monotonic(), GAP, RUNG_WAIT)
                elif stuck:
                    print(
                        f"{lad.stage}: refused three times over ({stuck!r}) - the table service "
                        "will not take this image"
                    )
                    lad.stage = "stuck"
                elif now >= lad.deadline:
                    print(
                        f"{lad.stage}: the craft never said {' or '.join(rung.words)!r} "
                        f"within {RUNG_WAIT:.0f} s - {rung.refusal}"
                    )
                    lad.stage = "stuck"

            elif lad.stage == "running" and now >= lad.due_at:
                started = said(log, "Execution Started", lad.mark)
                refusal = said(log, "Not Loaded", lad.mark)
                if started:
                    lad.stage = "live"
                    lad.started_at = log.max_frame
                    print(f"{started!r} at sim t~{lad.started_at}, {lad.starts} START send(s)")
                elif refusal:
                    lad.refusals += 1
                    if lad.starts < 5:
                        print(f"start refused at sim t~{log.max_frame}: {refusal!r} - asking again")
                        climb("start")
                    else:
                        print(
                            "ATS never started after 5 asks: the activated table "
                            "never became sc's ATS"
                        )
                        lad.stage = "stuck"
                elif now >= lad.deadline:
                    print(
                        f"no answer to START_ATS within {START_WAIT:.0f} s at sim t~{log.max_frame}"
                    )
                    lad.stage = "stuck"

            elif lad.stage == "live":
                # Grade when (a) the near fire has acted, (b) enough labels past
                # the onset have streamed to prove the far entry quiet, and (c)
                # the HK ledger has carried the settled counters AND advanced
                # NextAtsTime to the far tag. The label deadline grades a stuck
                # case informatively rather than timing out bare.
                onset = _onset_frame(log)
                label_now = max(simtime_by_frame.values(), default=0.0)
                have_ledger = fcs_ctr is not None and sc_last is not None
                fire_evidence = onset is not None and log.max_frame >= onset + OBSERVE_AFTER_ONSET
                ledger_ready = (
                    have_ledger
                    and fcs_ctr.command == 1
                    and sc_last.ats == 1
                    and next_reads
                    and next_reads[-1] == PACK_FAR
                )
                if lad.started_at >= 0 and (
                    (fire_evidence and ledger_ready) or label_now >= T_NEAR + GRADE_DEADLINE_S
                ):
                    reason = _verify_months(
                        log,
                        simtime_by_frame,
                        fcs_ctr,
                        sc_last,
                        lad,
                        next_reads,
                        args.clock_offset,
                    )
                    ok = reason is None
                    break
    finally:
        client.close()

    if not ok:
        print(
            f"ladder: stage={lad.stage} starts={lad.starts} refusals={lad.refusals} "
            f"started_at={lad.started_at} frames_seen={log.max_frame} "
            f"labels_seen={len(simtime_by_frame)}"
        )
        print(f"events (distinct, with counts): {event_digest(log)}")
        print(f"torque onset frame={_onset_frame(log)} gain-switch frame={_gain_switch(log)}")
        if next_reads:
            print(
                f"NextAtsTime reads: first={next_reads[0]} last={next_reads[-1]} "
                f"(expected: {PACK_NEAR} then {PACK_FAR})"
            )
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        if sc_last:
            print(sc_last)
        print(f"MONTHS RUN FAILED: {reason}")
        return 1
    print("MONTHS RUN OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
