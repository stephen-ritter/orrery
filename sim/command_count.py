"""OBSERVE ONLY: the ground command count crossed the airgap, and the craft reports what it saw.

COMMAND-COUNT's wire is four bytes ahead of every uplink frame (``sim/gcc_link.py``
states the law, ``gs_tcp.c`` reads it). This bench is the flight witness for the
slice that landed both halves, and it grades three things that nothing else in the
yard can:

  1. **The byte law, in flight.** The vehicle quotes back the count it read from my
     prefix. If the ground stamped 1 and the craft says ``gcc=1``, the big-endian
     word survived the trip; if the endianness or the tag nibble is wrong on either
     side, the number it quotes is garbage. An offline pin proves the two sources
     agree; only a flight proves the bytes do.
  2. **No false positive on a real frame.** Before any bare frame is sent, the
     unstamped event must not exist. A stamped frame that were mistaken for a bare
     one would show up here - and that misdetection is the one way a tagged prefix
     could do harm, because stripping four bytes off a real frame corrupts it.
  3. **Nothing is refused yet.** The law observes. A bare frame is obeyed, so the
     effector's command counter rises by exactly two across one stamped NOOP and one
     bare NOOP. When enforcement lands, this leg INVERTS - and the inversion is the
     receipt that the law arrived, not a regression to be smoothed over.

Why the bare frame is sent at all: ``GroundClient.send_unstamped`` exists solely so a
bench can prove the craft notices a ground with no law, the same way
``send_on_beacon`` exists to prove the beacon refuses injection. It is named in the
test that guards the uplink door, and nothing in a mission plan should call it.

What this bench does NOT prove, stated plainly so the next reader does not over-read
it: the station is a second ground, it still writes bare, and this flight does not
include it - the COSMOS protocol that stamps the station's frames is the next slice,
and the craft's bare counter is the instrument that will show those frames becoming
stamped. Nor does it grade enforcement: there is nothing to enforce until the rejects
exist.
"""

from __future__ import annotations

import argparse
import re
import time

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim import gcc_link
from sim.fcs_probe import FrameLog
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import FcsCounters, event_digest, said

# Read from gs_tcp_events.h and pinned offline against the CFE_EVS_SendEvent call
# that carries each one (tests/test_gcc_link.py). Never typed from memory.
EID_STAMP = 17  # GS_TCP_GCC_STAMP_EID: first stamped uplink frame accepted
EID_BARE = 18  # GS_TCP_GCC_BARE_INF_EID: uplink frame with no ground count

FCS_NOOP_FC = 0  # fcs_app.h: FC 0 NOOP
FCS_ENABLE_FC = 1  # fcs_app.h: FC 1 ENABLE - the plant gets flown, not assumed
SETTLE = 4.0  # wall seconds for the craft to speak after a command


def _count(line: str, label: str) -> int | None:
    """The decimal a craft event quotes after ``label=``, or None if it is not there."""
    found = re.search(rf"{label}=(\d+)", line)
    return int(found.group(1)) if found else None


def _hex(line: str, label: str) -> int | None:
    """The hex a craft event quotes after ``label=`` (``msgid=%04X``, no prefix).

    Read as decimal this is a silent lie: "msgid=18A9" parses to 18 under a digit-only
    regex, and 18 is a number that means something else entirely here.
    """
    found = re.search(rf"{label}=(0x)?([0-9A-Fa-f]{{2,8}})", line)
    return int(found.group(2), 16) if found else None


def main(argv: list[str] | None = None) -> int:
    """Fly the observe-only witness; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=90.0, help="wall seconds to observe")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    fcs_cmd: Packet = pkts["FCS_CMD"]
    fcs_hk: Packet = pkts["FCS_HK_TLM"]
    fcs_hk_pull: Packet = pkts["FCS_SEND_HK"]

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    ctr: FcsCounters | None = None

    sent: list[str] = []  # what this session put on the wire, in order
    first_gcc = -1  # the counter the ground used for its FIRST frame
    base = -1  # FCS command counter before any NOOP of mine
    after_stamped = -1
    bare_mark = 0  # event-log floor before the bare frame: no false positives
    hk_rows = 0  # housekeeping packets landed
    hk_want = -1  # rows required before a counter may be trusted again

    def send(data: bytes) -> None:
        """One command through the door, counted by the ground's own ledger."""
        nonlocal first_gcc
        client.send_packet(data)
        if first_gcc < 0:
            first_gcc = client.gcc
        sent.append(f"stamped@{client.gcc}")

    def ask_hk() -> None:
        """Ask for housekeeping, and record the row that must land before a grade.

        `FCS_HK_TLM` is a RESPONSE, so the counters in the packet currently in flight
        predate the command just sent. Grading those is a mistake this yard has now
        made three times - most expensively on the append refusals, where the error
        ledger was read from the packet BESIDE the refusal instead of after it - so an
        ask always records how many rows have landed, and no grade runs until a newer
        one does.
        """
        nonlocal hk_want
        send(build_cmd(fcs_hk_pull.msgid, 0))
        hk_want = hk_rows + 1

    print(
        f"connected; ground vector {gcc_link.GOLDEN[1][1].hex()} is count 1; "
        f"FCS_CMD={fcs_cmd.msgid:#06x}; the craft quotes back what it reads"
    )

    ok = False
    reason = "deadline expired"
    verdict: tuple[int, int, int | None, int | None] = (-1, -1, None, None)
    deadline = time.monotonic() + args.duration
    stage = "wait-world"
    moved_at = 0.0

    try:
        while time.monotonic() < deadline:
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            now = time.monotonic()

            if msgid == fcs_hk.msgid:
                ctr = FcsCounters(pkt, fcs_hk)

            if msgid == fcs_hk.msgid:
                hk_rows += 1
                ctr = FcsCounters(pkt, fcs_hk)
            fresh = hk_rows >= hk_want  # the counters in hand postdate my last ask

            if stage == "wait-world" and log.sensor_count >= 3:
                # Enable the loop from the ground. The rig flies the plant's own
                # verdict alongside my law, and a bench that leaves the effector
                # disabled turns red on a world it never asked to work - the append
                # refusals learned that, and the cure was to fly the plant rather than
                # waive its gate.
                send(build_cmd(fcs_cmd.msgid, FCS_ENABLE_FC))
                print(f"world up ({log.sensor_count} frames); ENABLE sent (gcc={client.gcc})")
                stage, moved_at = "baseline", now
            elif stage == "baseline" and now >= moved_at + SETTLE:
                ask_hk()
                stage, moved_at = "counted", now
            elif stage == "counted" and now >= moved_at + 1.0:
                if not fresh or ctr is None:
                    continue
                base = ctr.command
                send(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
                print(f"FCS took {base} commands before my NOOPs; STAMPED NOOP (gcc={client.gcc})")
                stage, moved_at = "stamp-witness", now
            elif stage == "stamp-witness" and now >= moved_at + SETTLE:
                line = said(log, "ground command count", 0)
                if line is None:
                    reason = (
                        f"the craft never spoke EID {EID_STAMP}: my stamped frame was not "
                        f"recognised, so the prefix law is wrong on one side "
                        f"(events: {event_digest(log)[-3:]})"
                    )
                    break
                quoted = _count(line, "gcc")
                stamps = _count(line, "stamped so far")
                if quoted != first_gcc:
                    reason = (
                        f"the ground stamped {first_gcc} and the craft read {quoted!r}: the "
                        "byte law disagrees between send_packet and gs_tcp.c"
                    )
                    break
                if stamps != 1:
                    reason = f"the craft counted {stamps} stamped frames at its first, expected 1"
                    break
                if said(log, "no ground command count", 0) is not None:
                    reason = (
                        "a STAMPED frame was read as bare: the tag test is not the "
                        "one-comparison it claims to be, and four bytes are being stripped "
                        "from real frames"
                    )
                    break
                print(f"the craft read my count exactly: {line!r}")
                ask_hk()
                stage, moved_at = "obeyed-1", now
            elif stage == "obeyed-1" and now >= moved_at + 1.0 and fresh:
                if ctr is None or ctr.command == base:
                    reason = f"the stamped NOOP never reached the effector (counter still {base})"
                    break
                after_stamped = ctr.command
                bare_mark = len(log.evs_events)
                client.send_unstamped(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
                sent.append("bare")
                print(f"stamped NOOP obeyed ({base} -> {after_stamped}); now a BARE NOOP")
                stage, moved_at = "bare-witness", now
            elif stage == "bare-witness" and now >= moved_at + SETTLE:
                line = said(log, "no ground command count", bare_mark)
                if line is None:
                    reason = (
                        f"the bare frame produced no EID {EID_BARE}: the craft cannot see an "
                        "unstamped ground, so the law has no witness at all"
                    )
                    break
                named = _hex(line, "msgid")
                if named != fcs_cmd.msgid:
                    reason = (
                        f"the bare event named msgid {named:#06x}, expected {fcs_cmd.msgid:#06x}"
                    )
                    break
                bare = _count(line, "bare")
                stamped = _count(line, "stamped")
                print(f"the craft noticed, by name: {line!r}")
                verdict = (base, after_stamped, stamped, bare)
                ask_hk()
                stage, moved_at = "obeyed-2", now
            elif stage == "obeyed-2" and now >= moved_at + 1.0 and fresh:
                reason = _grade(*verdict, ctr=ctr, msgid=fcs_cmd.msgid, first_gcc=first_gcc)
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(f"stage={stage} sent={sent} base={base} after_stamped={after_stamped}")
        print(f"events: {event_digest(log)}")
        if ctr:
            print(f"fcs counters: command={ctr.command} error={ctr.error}")
        print(f"COMMAND COUNT FAILED: {reason}")
        return 1
    print("COMMAND COUNT OK")
    return 0


def _grade(
    base: int,
    after_stamped: int,
    stamped: int | None,
    bare: int | None,
    ctr: FcsCounters | None,
    msgid: int,
    first_gcc: int,
) -> str | None:
    """The observe-only ledger: both obeyed, nothing refused, the counts honest."""
    if ctr is None:
        return "no housekeeping after the bare frame: nothing to grade"
    if ctr.command != after_stamped + 1:
        return (
            f"FCS took {ctr.command} commands after the bare NOOP, expected {after_stamped + 1}: "
            "observe mode obeys a bare frame, so a missing one means the peel loop ate it"
        )
    if bare is None or bare < 1:
        return f"the craft's bare counter reads {bare!r}: it saw the frame and did not count it"
    if stamped is None or stamped < 1:
        return f"the craft's stamped counter reads {stamped!r}: the stamped count is not kept"
    print(
        f"  the byte law crossed: ground stamped {first_gcc}, craft quoted {first_gcc}, "
        "and the tag was never mistaken on a real frame\n"
        "  observe mode is honest about its name: both NOOPs obeyed, FCS took exactly 2 "
        f"(base {base} -> {ctr.command})\n"
        f"  the craft's ledger reads stamped={stamped} bare={bare}, and EID {EID_BARE} named "
        f"msgid {msgid:#06x}\n"
        f"  nothing was refused: enforcement is the next slice, and when it lands the leg "
        "above inverts on purpose"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
