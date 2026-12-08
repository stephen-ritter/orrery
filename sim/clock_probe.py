"""Clock-slaving acceptance: the wake-time skew, and the ground's hand on it.

Requires the running mission (gs_tcp :5050/:5051) and the chief plant flying
in lockstep (``forge_scenario --zmq``, paced or unpaced). The link law lives
in bsk_link: every sensor frame slaves the mission clock (SET_MET) BEFORE the
frame publishes, so the TIME task is queued ahead of every consumer the frame
wakes. The OBC's housekeeping carries both sides of that claim from a single
wake - the frame's own ``SimTimeS`` and the mission clock as ``CFE_TIME``
reads it in that frame's wake - so the ground subtracts and holds every
sampled wake to account.

The verdict law is pace-aware: |clock - frame time| must stay well under a
tick. Ordering honoured measures hundredths of a second, plus the world's
own jitter (a barrier hiccup stretches one frame gap and the wake inside it
reads that drift); an ordering regressed to sync-after-publish measures a
whole tick (~1.0 s) on EVERY wake, and catching that regression is precisely
what this bench exists for - the stored-command evaluator of the SC arc
decides on this same wake class, and it inherits exactly this skew.

The second phase flies the TIME AUTHORITY law against the live craft, at the
leg's own pace: a ground TIME SET while FOLLOW is REFUSED by name (one
authority at a time, so a set never quietly races the next frame); TIME SYNC
FREEZE hands the clock to the ground and a forward TIME SET HOLDS across
later wakes (no frame overwrites it - the absence of the overwrite is the
verdict); a backwards set is REFUSED (the clock never rewinds); TIME SYNC
FOLLOW returns the clock to physics within the next wake's skew bound. Each
leg's verdict rides the OBC's own bytes AND the EVS event that says the
craft judged the command - a swallowed uplink must fail loudly, never pass
on silence.

Nothing here predicts a value: the probe only samples what the craft reports
and compares two quantities the craft itself reported, one bus packet at a
time.
"""

from __future__ import annotations

import argparse
import struct
import time

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

SKEW_BOUND_S = 0.75  # the law's real divide: honoured ordering measures
# hundredths of a second - but a PACED world is not a metronome: barrier
# hiccups stretch one frame gap to ~1.3 wall-s, and a wake inside one reads
# that drift (measured floors today: 0.12 paced, 0.26 saturated unpaced,
# 0.50 inside a hiccup whose 31->32 gap the console timed at 1.26 s).
# sync-after-publish still measures a WHOLE tick (1.0 s) on EVERY wake.
# Earlier bounds died on calibration, not law: 0.25 (half tick) met the
# unpaced dispatch floor; 0.4 met the hiccup. 0.75 sits above every honest
# mode observed on this machine and a quarter-tick below the dishonest one.
MIN_SAMPLES = 8  # wakes enough to make "every wake" mean something
WARMUP_S = 5.0  # let boot-phase wakes settle before any sample counts


def wire_float(pkt: bytes, offset: int) -> float:
    """Payload float64 at a model offset: payload bytes are target-native LE."""
    return float(struct.unpack_from("<d", pkt, offset)[0])


# A reconnect restarts the ground command count at 1 while the vehicle remembers the last count
# it heard, so the second leg of this seat had every TIME SET/FREEZE frame refused at the gs_tcp
# door. Announce instead (the count law's own cure); the default stays silent-on-connect.
from codegen.eds2cosmos import build_eds as _build_eds  # noqa: E402
from sim.ground_probe import CFS as _CFS
from sim.ground_probe import MISSION_DEFS as _MISSION_DEFS

RESYNC_MID = {q.name: q for q in _build_eds(_CFS, _MISSION_DEFS).packets()}["GS_TCP_RESYNC"].msgid


def main(argv: list[str] | None = None) -> int:
    """Sample OBC housekeeping and verdict the wake-time skew; exit code = verdict."""
    ap = argparse.ArgumentParser(description="clock-slaving acceptance client")
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--samples", type=int, default=MIN_SAMPLES, help="wakes to verdict")
    ap.add_argument("--deadline", type=float, default=120.0, help="wall seconds to collect")
    ap.add_argument(
        "--authority-mode",
        choices=("off", "full"),
        default="off",
        help="off = wake-skew phase only; full = also fly the TIME AUTHORITY legs",
    )
    args = ap.parse_args(argv)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    obc = pkts["OBC_HK_TLM"]
    evs = pkts["CFE_EVS_LONG_EVENT_MSG"]
    evs_app_off = evs.byte_offset(".AppName")
    evs_msg_off = evs.byte_offset(".Message")

    block = ports(args.instance)
    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink, resync_msgid=RESYNC_MID)

    print(f"connected; OBC_HK_TLM=0x{obc.msgid:04X}, bound |skew| < {SKEW_BOUND_S:.3f} s")

    skews: list[float] = []
    stamp_seen = False
    t_start = time.monotonic()
    deadline = t_start + args.deadline

    while time.monotonic() < deadline and len(skews) < args.samples:
        pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
        if pkt is None:
            continue
        msgid = int.from_bytes(pkt[:2], "big")
        if msgid == evs.msgid:
            app = pkt[evs_app_off : evs_app_off + 20].split(b"\x00")[0].decode(errors="replace")
            text = pkt[evs_msg_off:].split(b"\x00")[0].decode(errors="replace")
            if app == "CFE_TIME" and "Set MET" in text and not stamp_seen:
                stamp_seen = True
                print(f"slaving law spoke: {text}")
        elif msgid == obc.msgid:
            frame_t = wire_float(pkt, obc.byte_offset(".LastSensorSimTimeS"))
            if frame_t < WARMUP_S:
                continue  # boot-phase wakes: TIME warm-up is not the law's business
            clock_t = wire_float(pkt, obc.byte_offset(".MissionClockS"))
            skew = clock_t - frame_t
            skews.append(skew)
            print(f"wake at frame t={frame_t:9.3f} s: clock={clock_t:9.3f} s skew={skew:+.6f} s")

    if len(skews) < args.samples:
        print(f"CLOCK FAILED: only {len(skews)} sampled wakes in {args.deadline:.0f} s")
        return 1
    if not stamp_seen:
        print(
            "CLOCK FAILED: the slaving law never spoke (no CFE_TIME 'Set MET' event on the beacon)"
        )
        return 1

    worst = max(skews, key=abs)
    wall = time.monotonic() - t_start
    print(
        f"{len(skews)} wakes sampled in {wall:.1f} s wall: "
        f"skew min {min(skews):+.6f} max {max(skews):+.6f} worst {worst:+.6f} s"
    )
    if abs(worst) >= SKEW_BOUND_S:
        print(
            f"CLOCK FAILED: a wake disagreed with its frame by {abs(worst):.3f} s "
            f"(>= bound): the clock is not being slaved before the frame wakes consumers"
        )
        return 1
    print("CLOCK OK: the mission clock is the sensor feed's, every sampled wake")

    if args.authority_mode != "off":
        cmd_pkts = {n: pkts[n] for n in ("BSK_LINK_TIME_SET", "BSK_LINK_TIME_SYNC")}
        rc = phase2(client, obc, evs, cmd_pkts, args.deadline)
        if rc != 0:
            print("TIME AUTHORITY FAILED (see the leg that spoke)")
            return rc
        print("TIME AUTHORITY OK: FOLLOW refuses, FREEZE obeys, the clock never rewinds")
    return 0


# mirrors the TIME_SYNC EDS enumeration
MODES = {"FOLLOW": 0, "FREEZE": 1}


def phase2(
    client: GroundClient,
    obc: Packet,
    evs: Packet,
    cmd_pkts: dict[str, Packet],
    deadline_s: float,
) -> int:
    """TIME AUTHORITY legs: every verdict needs BOTH the bytes and the voice.

    The same single reader keeps sampling OBC_HK between commands, so each
    leg proves its clock claim against the craft's report (a held set shows
    up as clock ahead of frame time; FOLLOW's return as skew back inside the
    bound) AND waits for the EVS event that says the craft JUDGED this
    command. A leg whose command vanished - a closed link gate swallows
    uplinks silently by law, which is exactly how the first flight of these
    legs failed leg 2 while its bytes looked fine - must fail loudly, never
    pass on silence. The bench declares its gate bypass in check_clock.sh.
    """
    ok = True
    wall_end = time.monotonic() + deadline_s
    witnesses: list[str] = []
    last_t = 0.0  # frame time of the last wake counted (staleness law below)

    def collect(n: int) -> list[tuple[float, float]]:
        """Next n FRESH OBC_HK wakes; BSK_LINK time events are kept as witnesses.

        A wake already in the socket buffer predates whatever command was
        just sent - counting one would grade the craft on a world from
        before its own order. Only strictly-newer frame times count.
        """
        nonlocal last_t
        rows: list[tuple[float, float]] = []
        while len(rows) < n and time.monotonic() < wall_end:
            pkt = client.recv_packet(min(wall_end, time.monotonic() + 1.0))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            if msgid == evs.msgid:
                app_off, msg_off = evs.byte_offset(".AppName"), evs.byte_offset(".Message")
                app = pkt[app_off : app_off + 20].split(b"\x00")[0].decode(errors="replace")
                text = pkt[msg_off:].split(b"\x00")[0].decode(errors="replace")
                if app == "BSK_LINK" and "TIME" in text:
                    witnesses.append(text)
                    print(f"      witness: {text}")
            elif msgid == obc.msgid:
                row = (
                    wire_float(pkt, obc.byte_offset(".LastSensorSimTimeS")),
                    wire_float(pkt, obc.byte_offset(".MissionClockS")),
                )
                if row[0] <= last_t:
                    continue  # a wake from before the last order: not evidence yet
                last_t = row[0]
                rows.append(row)
        return rows

    def send(name: str, payload: bytes) -> None:
        client.send_packet(build_cmd(cmd_pkts[name].msgid, 0, payload))

    def judged(fragment: str) -> bool:
        return any(fragment in w for w in witnesses)

    print("\n=== TIME AUTHORITY: the ground's hand on the craft clock ===")

    # leg 1: a set while FOLLOW is refused - the frame is the authority.
    send("BSK_LINK_TIME_SET", struct.pack("<II", 1_000_000, 0))
    rows = collect(3)
    worst = max((abs(c - t) for t, c in rows), default=float("inf"))
    if not judged("TIME SET refused"):
        print("  [1] FOLLOW-reject FAIL: the craft never judged the set (lost to the link?)")
        ok = False
    elif len(rows) < 3 or worst >= SKEW_BOUND_S:
        print(f"  [1] FOLLOW-reject FAIL: clock left physics anyway (worst |skew| {worst:.3f} s)")
        ok = False
    else:
        print(f"  [1] FOLLOW-reject OK (refused by name; clock on the frame, worst {worst:.3f} s)")

    # leg 2: FREEZE (witnessed), then a forward set; it must hold across wakes.
    send("BSK_LINK_TIME_SYNC", bytes([MODES["FREEZE"]]))
    rows = collect(2)
    if not judged("FOLLOW -> FREEZE"):
        print("  [2] FREEZE+set FAIL: the authority never announced FREEZE")
        return 1
    # The lead is 20 s by measurement, not taste: in FREEZE the clock runs on
    # wall time while frame time runs at up to ~2x, so the gap closes ~1 s per
    # (spaced) wake UNPACED - a 5 s lead decayed through zero mid-leg on the
    # first unpaced flight. 20 s outlives six wakes with room, stays under
    # leg 3's -100 refusal, and the craft's shout ("GROUND believed", beyond
    # the 0.5 s tolerance) fires either way.
    target_s = int(rows[-1][1] + 20.0) if rows else 0
    send("BSK_LINK_TIME_SET", struct.pack("<II", target_s, 0))
    rows = collect(6)
    gaps = [c - t for t, c in rows]
    held = len(rows) >= 6 and all(g > 1.0 for g in gaps)  # lead is 5 s; real skew is tenths
    if not judged("GROUND believed"):
        print(f"  [2] FREEZE+set FAIL: no acceptance witness for the set to {target_s} s")
        ok = False
    elif not held:
        fails = ["%.3f" % g for g in gaps]
        print(f"  [2] FREEZE+set FAIL: set did not hold across wakes (clock-frame gaps {fails})")
        ok = False
    else:
        lo, hi = min(gaps), max(gaps)
        print(f"  [2] FREEZE+set OK: MET -> {target_s} s, held {lo:.2f}-{hi:.2f} s ahead")

    # leg 3: a backwards set is refused; the held clock stands.
    send("BSK_LINK_TIME_SET", struct.pack("<II", max(target_s - 100, 0), 0))
    rows = collect(3)
    gaps2 = [c - t for t, c in rows]
    if not judged("backwards"):
        print("  [3] rewind-refuse FAIL: no refusal witness")
        ok = False
    elif len(rows) < 3 or not all(g > 1.0 for g in gaps2):
        print(f"  [3] rewind-refuse FAIL: the held clock moved ({['%.3f' % g for g in gaps2]})")
        ok = False
    else:
        print("  [3] rewind-refuse OK (the clock never rewinds)")

    # leg 4: FOLLOW returns the clock to physics within one wake.
    send("BSK_LINK_TIME_SYNC", bytes([MODES["FOLLOW"]]))
    rows = collect(4)
    # The very first fresh wake may have been COMPUTED before the order was
    # processed - physically pre-order, indistinguishable from the craft's
    # side. Grade the three wakes that cannot carry that doubt.
    fresh = rows[1:] if len(rows) >= 4 else rows
    worst = max((abs(c - t) for t, c in fresh), default=float("inf"))
    if not judged("FREEZE -> FOLLOW"):
        print("  [4] FOLLOW-restore FAIL: the authority never announced FOLLOW")
        ok = False
    elif len(fresh) < 3 or worst >= SKEW_BOUND_S:
        trail = [(round(t, 3), round(c, 3)) for t, c in rows]
        print(f"  [4] FOLLOW-restore FAIL: clock not back on physics (worst |skew| {worst:.3f} s)")
        print(f"      wake trail (frame s, clock s): {trail}")
        ok = False
    else:
        print(f"  [4] FOLLOW-restore OK (clock back on the frame, worst {worst:.3f} s)")

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
