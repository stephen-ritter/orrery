"""Sub-second fire capability: a non-integer ATS tag fires on its own frame.

The companion bench to sim/scheduled_flight.py, and narrower on purpose. That
bench proves the whole scheduled-execution contract at the 1 Hz tick - form at
upload, meaning at the fire, no time travel, frame-exact firing, the gatekeeper.
This one proves exactly one new thing the 1 Hz tick cannot show: that a tag
carrying a FRACTION of a second fires on the frame whose timecode reads that
fraction, not on the second boundary below it.

The witness is a spacing, because a spacing is what survives the host.

  * an integer control tag  T_ENABLE = 20.0  -> FCS ENABLE   (the time base)
  * a non-integer tag       T_GAIN   = 20.3  -> FCS SET_GAIN (the witness)

0.3 s is exactly three frames on the 0.1 s grid this scenario flies, so the two
effects - torque onset (ENABLE) and the gain switch (SET_GAIN) - must land three
frames apart. Whatever wake latency the host adds to one effect it adds to the
other, so the spacing is the law and the latency cancels; this is the same
cancellation the 35-second spacing in scheduled_flight rests on, here at three
frames. Under the retired law the fraction did not exist (the composer refused
20.3 outright, and the header could not hold it), so a table that fires with a
three-frame spacing is a table the new law composed and the new law fired.

The spacing is graded twice, in the two clocks that must agree:

  * in FRAMES  - switch frame minus onset frame == 3, the frame counter's own
    word, exact because the counter is an integer;
  * in TRUTH   - the sensor frames carry SimTimeS, the world's own float seconds;
    the gain switch's sim time minus the torque onset's sim time is 0.3 s within
    a frame's jitter. This is the "frame-exact IN TRUTH" the rung asked for: the
    fire is anchored to the world clock, not merely to a counter that could in
    principle lie.

And the causality floor and the ledgers still stand, as in the companion bench:
no torque before the ENABLE could have acted, SC fired both entries (AtsCmdCtr
2, nothing skipped), FCS took both commands (CommandCounter 2), and every torque
frame fits exactly one gain set - the default before the switch, the new set
after it, so the switch frame is unambiguous rather than guessed.

What this bench does NOT re-prove, because scheduled_flight already owns it: the
malformed-table refusal, the bogus-function-code gatekeeper, the skip of a past
entry. It flies one honest table and watches the clock.

Offsets, MsgIds and the ladder's words are read from the EDS model and imported
from sim.scheduled_flight, so this client cannot quietly disagree with the flight
dictionary or re-guess a line the craft was measured saying.
"""

from __future__ import annotations

import argparse
import os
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

# The ladder's measured words and its small helpers live in the companion bench;
# importing them keeps ONE source of truth for what the craft says at each rung.
from sim.scheduled_flight import (
    ATS_NAME,
    DEFAULT_KP,
    GAP,
    NEW_KP,
    RUNG_WAIT,
    START_WAIT,
    FcsCounters,
    Ladder,
    Rung,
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

# T_ENABLE sits at 20 s, not the 60 s the first draft carried, because the host
# paces the 0.1 s lockstep at ~0.5 wall-s per frame (run 2 measured ~400 frames in
# ~200 wall-s, ~0.2x real time) and a tag at 60 s was never reached inside the
# client's wall budget. The witness is the SPACING between the two effects - three
# frames, whatever absolute second they sit in - so the anchor is bench-local and
# free to move. 20 s is far enough past the moment the ladder arms the schedule
# (START_ATS lands at sim t~2 s on a craft that answers fast) that neither entry can
# be skipped as past, and near enough that fire + settle fit the budget with room.
T_ENABLE = 20.0  # s - the integer control tag: the time base the spacing is measured from
FRACTION_S = 0.3  # s - the non-integer offset: the whole point of the bench
T_GAIN = T_ENABLE + FRACTION_S  # 20.3 s - the witness tag (floor-encoded to 20 + 19660/65536)
FSW_HZ = 10.0  # the scenario's tick: 1 / 0.1 s
EXPECTED_SPACING_FRAMES = round(FRACTION_S * FSW_HZ)  # 3 frames - the law the spacing must show
SPACING_TOL_FRAMES = 0  # exact: the latency cancels, so the spacing is the law, not a window
SIMTIME_TOL_S = 0.05  # the sim-time spacing agrees with the frame spacing to half a frame
# The HK ledger (FCS CommandCounter, SC AtsCmdCtr) rides a command-triggered SEND_HK
# cadence, so grading waits for the settled counters to actually arrive rather than
# guessing a poll period. The normal path grades the instant the counters settle; this
# frame is the SAFETY NET - if they never do (a fire that never happened), the bench
# still grades once the sim has run well past the last fire (frame ~203), ~18 sim-s,
# and names which counter never landed, instead of dying on a bare "deadline expired".
GRADE_DEADLINE_FRAME = 380
# A distinct file from the companion bench's sc_ats_fly.tbl: two benches sharing
# one name in /cf would make "the table that fired" ambiguous about which it was.
# The basename MUST stay <= 19 chars: the craft's OS_MAX_FILE_NAME is 20 with the
# NUL, and cf_put refuses a longer name upstream of the wire (the first sub-second
# flight measured exactly that - "sc_ats_subsecond.tbl" at 20 chars -> error=-104,
# a complete file the craft then threw away). 17 chars, with room to spare.
SUBSECOND_FILE = "sc_ats_subsec.tbl"


# The reduced ladder: the honest table only. scheduled_flight offers the malformed
# image first to prove the validator's teeth; this bench has nothing to refuse, so
# it climbs straight to the good image and the same three measured words close it.
LADDER_SUB: dict[str, Rung] = {
    r.name: r
    for r in (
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


def main(argv: list[str] | None = None) -> int:
    """Run the sub-second fire capability bench; returns process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--duration",
        type=float,
        default=450.0,
        help="wall seconds to observe; an upper bound, not a wait - a passing run "
        "grades and exits as soon as the ledger settles. Generous because at fsw "
        "0.1 the host paces slower than real time (~0.2x measured), and a lagging "
        "sim is a finding this bench should report, not time out on",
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
    # The world's own clock per frame, decoded off the sensor frames: the anchor
    # the spacing is graded against "in truth". FrameLog keys torque and omega by
    # the Frame counter; this keys the same counter to SimTimeS, so a frame's
    # sim time is one lookup away.
    simtime_by_frame: dict[int, float] = {}
    sensor_sim_off = log.sensor.byte_offset(".SimTimeS")
    fcs_ctr: FcsCounters | None = None
    sc_base: ScHk | None = None
    sc_last: ScHk | None = None

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    rungs = {
        "load-good": tbl_load(tbl_cmd, f"/cf/{SUBSECOND_FILE}"),
        "validate": tbl_validate(tbl_cmd, ATS_NAME),
        "activate": tbl_activate(tbl_cmd, ATS_NAME),
        "start": sc_start_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        """Step onto a rung: put its command on the bus, then wait for its words."""
        if stage == "start":
            lad.starts += 1
            send(rungs["start"])
            go(log, lad, "running", time.monotonic(), GAP, START_WAIT)
            return
        rung = LADDER_SUB[stage]
        send(rungs[rung.command])
        go(log, lad, stage, time.monotonic(), GAP, RUNG_WAIT)

    print(
        f"connected; CFE_TBL_CMD=0x{tbl_cmd.msgid:04X} FCS_CMD=0x{fcs_cmd.msgid:04X} "
        f"SC_CMD=0x{sc_cmd.msgid:04X}; sub-second witness: ENABLE@{T_ENABLE} SET_GAIN@{T_GAIN} "
        f"-> {EXPECTED_SPACING_FRAMES}-frame spacing at fsw {1.0 / FSW_HZ:g} s"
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
                if sc_base is None:
                    sc_base = sc_last

            now = time.monotonic()
            if lad.stage == "idle" and log.sensor_count >= 3:
                # Compose the future: one integer control tag, one tag a fraction
                # past it. The composer floor-encodes 20.3 to (20 s, 19660/65536 s)
                # and refuses nothing here - the fraction is legal now.
                seq = AtsSequence()
                seq.add_command(T_ENABLE, "FCS_CMD.EnableCmd")
                gains = {"Kp_0": NEW_KP[0], "Kp_1": NEW_KP[1], "Kp_2": NEW_KP[2]}
                seq.add_command(T_GAIN, "FCS_SET_GAIN", gains)
                image = seq.image(description="orrery sub-second capability ATS")
                try:
                    token = cf_put.login()
                    with tempfile.TemporaryDirectory(prefix="subsec_uplink_") as ground:
                        src = Path(ground) / SUBSECOND_FILE
                        src.write_bytes(image)
                        verdict = cf_put.put(src, f"/cf/{SUBSECOND_FILE}", token=token)
                        print(
                            f"{SUBSECOND_FILE}: CFDP txn {verdict.get('transaction_id')} landed "
                            f"{len(image)} bytes ({verdict.get('condition_code')}/"
                            f"{verdict.get('file_status')}/{verdict.get('delivery_code')})"
                        )
                except (cf_put.CfPutError, cf_put.CraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                print(
                    f"ATS uplinked into /cf at sim t~{log.max_frame}: ENABLE@{T_ENABLE} (control), "
                    f"SET_GAIN@{T_GAIN} (fraction {FRACTION_S} s = {EXPECTED_SPACING_FRAMES} "
                    "frames)"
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
                    # a stale pending load is withdrawn with an ABORT before re-loading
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
                # Grade once the two effects have settled AND the HK ledger has
                # delivered the settled counters (FCS took 2, SC fired 2) - the
                # counters ride a command-triggered SEND_HK cadence, so we wait for
                # them rather than guess a poll period. The frame fallback grades a
                # never-settling case informatively instead of timing out bare.
                have_ledger = fcs_ctr is not None and sc_last is not None
                settled = _settled(log)
                counters_ready = _counters_ready(fcs_ctr, sc_last)
                if (
                    lad.started_at >= 0
                    and have_ledger
                    and ((settled and counters_ready) or log.max_frame >= GRADE_DEADLINE_FRAME)
                ):
                    reason = _verify_sub(log, simtime_by_frame, fcs_ctr, sc_base, sc_last, lad)
                    ok = reason is None
                    break
    finally:
        client.close()

    # Diagnostic dump (opt-in via env): the observed streams, serialized for
    # post-mortem. This is EVIDENCE ABOUT A RUN, never the witness - the verdict
    # is the spacing arithmetic in _verify_sub, not anything read back here.
    dump_path = os.environ.get("SUBSEC_DUMP")
    if dump_path:
        _dump_streams(log, simtime_by_frame, dump_path)

    if not ok:
        print(
            f"ladder: stage={lad.stage} starts={lad.starts} refusals={lad.refusals} "
            f"started_at={lad.started_at} frames_seen={log.max_frame}"
        )
        print(f"events (distinct, with counts): {event_digest(log)}")
        onset, switch = _effects(log)
        print(f"torque onset frame={onset} gain-switch frame={switch}")
        if onset is not None and switch is not None:
            print(
                f"frame spacing={switch - onset} (law: {EXPECTED_SPACING_FRAMES}); "
                f"sim-time spacing={_sim_spacing(switch, onset, simtime_by_frame)}"
            )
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
        print(f"SUBSECOND RUN FAILED: {reason}")
        return 1
    print("SUBSECOND RUN OK")
    return 0


def _settled(log: FrameLog) -> bool:
    """True once both witness effects are observed and a tail has settled the switch.

    The switch is the first torque frame that fits the NEW gain set; grading wants
    a few of those in hand so a single ambiguous frame cannot masquerade as the
    switch, and so the sim-time spacing has a second anchor past it. This says
    nothing about the HK counters - that is _counters_ready's job - so the two
    settle conditions are independent and the grader requires both.
    """
    onset, switch = _effects(log)
    if onset is None or switch is None:
        return False
    tail = sum(1 for f in log.torque_by_frame if f >= switch)
    return tail >= 5


def _counters_ready(fcs_ctr: FcsCounters | None, sc_last: ScHk | None) -> bool:
    """True once the HK ledger shows both fires: FCS took 2 commands, SC fired 2 entries.

    The settled counts are FCS CommandCounter == 2 (ENABLE + SET_GAIN) and SC
    AtsCmdCtr == 2 (both stored entries transmitted). They are the wire proof that
    the schedule actually executed; grading waits for
    them to arrive (they ride a command-triggered SEND_HK cadence) instead of
    assuming a poll period. _verify_sub re-checks them alongside the spacing and
    causality law, so this gate answers "has the ledger settled yet", not the
    acceptance itself.
    """
    return fcs_ctr is not None and fcs_ctr.command == 2 and sc_last is not None and sc_last.ats == 2


def _effects(log: FrameLog) -> tuple[int | None, int | None]:
    """(torque onset frame, gain-switch frame), each None until observed.

    Onset is the first frame the loop commanded a nonzero torque - ENABLE acting.
    The switch is the first of those frames whose torque fits the NEW gain set
    exactly and no longer the default - SET_GAIN having taken. A frame that fits
    neither set, or both, is a model the bench cannot read and is left for the
    verifier to fail on, not silently skipped here.
    """
    frames = sorted(f for f, t in log.torque_by_frame.items() if any(t))
    if not frames:
        return (None, None)
    onset = frames[0]
    switch: int | None = None
    for frame in frames:
        omega = log.sensor_omega.get(frame)
        if omega is None:
            continue
        torque = log.torque_by_frame[frame]
        fits_default = all(
            abs(tau - (-k * w)) <= 1e-9 for tau, k, w in zip(torque, DEFAULT_KP, omega, strict=True)
        )
        fits_new = all(
            abs(tau - (-k * w)) <= 1e-9 for tau, k, w in zip(torque, NEW_KP, omega, strict=True)
        )
        if fits_new and not fits_default:
            switch = frame
            break
    return (onset, switch)


def _sim_spacing(switch: int, onset: int, simtime_by_frame: dict[int, float]) -> float | None:
    """The gain switch's sim time minus the torque onset's sim time, in world seconds."""
    t_switch = simtime_by_frame.get(switch)
    t_onset = simtime_by_frame.get(onset)
    if t_switch is None or t_onset is None:
        return None
    return t_switch - t_onset


def _dump_streams(log: FrameLog, simtime_by_frame: dict[int, float], path: str) -> None:
    """Serialize the observed streams for post-mortem analysis (diagnostic only).

    Writes every frame the beacon carried - its world-clock SimTimeS, the torque
    FCS commanded for it, the omega it was computed from, and which gain law that
    torque fits - plus the EVS events in arrival order. This is how a run that
    graded wrong is read without re-flying; it is never itself the witness.
    """
    lines: list[str] = []
    lines.append(
        f"frames_seen={log.max_frame} sensor_count={log.sensor_count} "
        f"torque_frames={len(log.torque_by_frame)} evs_events={len(log.evs_events)}"
    )
    lines.append("=== frame | simtime | torque | omega | fits_default | fits_new ===")
    for frame in sorted(set(log.torque_by_frame) | set(log.sensor_omega)):
        torque = log.torque_by_frame.get(frame)
        omega = log.sensor_omega.get(frame)
        st = simtime_by_frame.get(frame)
        fd: object = "-"
        fn: object = "-"
        if torque is not None and omega is not None and any(torque):
            fd = all(
                abs(tau - (-k * w)) <= 1e-9
                for tau, k, w in zip(torque, DEFAULT_KP, omega, strict=True)
            )
            fn = all(
                abs(tau - (-k * w)) <= 1e-9 for tau, k, w in zip(torque, NEW_KP, omega, strict=True)
            )
        mark = "  <TORQUE" if torque and any(torque) else ""
        lines.append(
            f"frame={frame} simtime={st} torque={torque} omega={omega} "
            f"fits_default={fd} fits_new={fn}{mark}"
        )
    lines.append("=== EVS events (arrival order) ===")
    for app, eid, text in log.evs_events:
        lines.append(f"{app}/{eid}: {text}")
    Path(path).write_text("\n".join(lines) + "\n")


def _verify_sub(
    log: FrameLog,
    simtime_by_frame: dict[int, float],
    fcs_ctr: FcsCounters,
    sc_base: ScHk | None,
    sc_last: ScHk,
    lad: Ladder,
) -> str | None:
    """Full acceptance arithmetic for the sub-second witness.

    Returns None on success, else the first failed statement in prose. The table
    is two honest entries; the law is that the fraction survives the fire, graded
    as a three-frame spacing in frames AND 0.3 s in the world's own clock, with
    the causality floor and the ledgers standing behind it.
    """
    # The sequencer ran: START_ATS is the one command SC counted since boot.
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
            f"({boot_refusals} boot RTS-autostart refusals + {lad.refusals} refused STARTs); "
            "an error with no witness on EVS means the sequencer was unhappy on its own"
        )

    # Both honest entries fired - nothing skipped, nothing refused. A count below 2
    # with START well before T_ENABLE would mean an entry lay in the past (the bench
    # started too late); the message names that reading instead of just the number.
    if sc_last.ats != 2:
        return (
            f"SC AtsCmdCtr {sc_last.ats}: expected 2 (ENABLE + SET_GAIN both fired). "
            "Below 2 with START before T_ENABLE means an entry was skipped as past - the "
            "ladder ran too long and the schedule aged out before it was armed"
        )
    if sc_last.ats_err:
        return f"SC AtsCmdErrCtr {sc_last.ats_err}: a stored entry failed to distribute"

    # FCS took both commands: ENABLE and SET_GAIN, no error (no bogus FC here).
    if fcs_ctr.command != 2:
        return f"FCS CommandCounter {fcs_ctr.command}: expected 2 (ENABLE + SET_GAIN)"
    if fcs_ctr.error != 0:
        return (
            f"FCS CommandErrorCounter {fcs_ctr.error}: expected 0 "
            "(both entries are honest commands)"
        )

    onset, switch = _effects(log)
    if onset is None:
        return "no nonzero torque ever: the scheduled ENABLE never actuated"
    if switch is None:
        return (
            "the scheduled SET_GAIN never took effect on the torque stream "
            "(no frame fits the new gain)"
        )

    # Every torque frame fits exactly one gain set - the default before the switch,
    # the new set after - so the switch frame is unambiguous, not a guess.
    for frame in sorted(log.torque_by_frame):
        torque = log.torque_by_frame[frame]
        omega = log.sensor_omega.get(frame)
        if omega is None:
            continue
        fits_default = all(
            abs(tau - (-k * w)) <= 1e-9 for tau, k, w in zip(torque, DEFAULT_KP, omega, strict=True)
        )
        fits_new = all(
            abs(tau - (-k * w)) <= 1e-9 for tau, k, w in zip(torque, NEW_KP, omega, strict=True)
        )
        if not fits_default and not fits_new:
            return f"frame {frame}: torque matches neither gain law (omega={omega})"
        if fits_default and fits_new:
            return f"frame {frame}: torque ambiguous between gains (model drift?)"
        if frame < switch and fits_new:
            return f"frame {frame} (< switch {switch}) already fits the new gain: switch mislocated"
        if frame >= switch and fits_default:
            return (
                f"frame {frame} (>= switch {switch}) still fits the default gain: switch mislocated"
            )

    # THE WITNESS, in frames: the spacing is the law, the latency cancels. The
    # tolerance is exactly zero - a spacing is a difference of two causal onsets, so
    # whatever wake latency the host adds is present in both and cancels; any other
    # number means the fraction did not survive the fire.
    spacing = switch - onset
    if abs(spacing - EXPECTED_SPACING_FRAMES) > SPACING_TOL_FRAMES:
        truncation = (
            " - this is what the retired law would produce if the fraction had been dropped"
            if spacing <= 1
            else ""
        )
        return (
            f"effect spacing {spacing} frames != {EXPECTED_SPACING_FRAMES} "
            f"(the {FRACTION_S} s fraction at fsw {1.0 / FSW_HZ:g} s){truncation}"
        )

    # THE WITNESS, in truth: the world's own clock agrees. The sensor frames carry
    # SimTimeS; the switch's sim time minus the onset's is 0.3 s within half a frame.
    sim_spacing = _sim_spacing(switch, onset, simtime_by_frame)
    if sim_spacing is None:
        return (
            f"frames {onset}/{switch} carry no SimTimeS on the beacon: "
            "cannot grade the spacing in truth"
        )
    if abs(sim_spacing - FRACTION_S) > SIMTIME_TOL_S:
        return (
            f"sim-time spacing {sim_spacing:.4f} s != {FRACTION_S} s (tolerance {SIMTIME_TOL_S}): "
            "the frame counter and the world clock disagree about the fire"
        )

    # Causality floor: the loop was disabled before ENABLE, so no torque acted
    # before the control tag's own sim time. The onset's SimTimeS anchors that.
    t_onset = simtime_by_frame.get(onset)
    if t_onset is not None and t_onset < T_ENABLE - SIMTIME_TOL_S:
        return (
            f"torque acted at sim t={t_onset:.3f}, before the ENABLE tag {T_ENABLE} "
            "could have fired"
        )

    print(
        f"sub-second fire proven: ENABLE@{T_ENABLE} SET_GAIN@{T_GAIN}; torque onset frame {onset} "
        f"(sim t={t_onset:.3f}), gain switch frame {switch} "
        f"(sim t={simtime_by_frame.get(switch):.3f}); "
        f"spacing {spacing} frames == {EXPECTED_SPACING_FRAMES}, "
        f"sim-time {sim_spacing:.4f} s == {FRACTION_S} s; "
        f"fcs counters command={fcs_ctr.command} error={fcs_ctr.error}; {sc_last}"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
