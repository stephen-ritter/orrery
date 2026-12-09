"""ENFORCEMENT: the ground command count is law now, and every branch of it is flown.

COMMAND-COUNT's C0 slice only watched and counted; this bench grades the C1 law in
force at `gs_tcp`: **accept iff gcc == vcc + 1; no count, no obey; resync heals**.
Five legs and a ledger row, each one a sentence the design owes the operator:

  LAND        a stamped NOOP is obeyed and the craft quotes the exact count it
              read (EID 17 quotes gcc: endianness settled by the vehicle).
  REPLAY      the same bytes re-sent under their old count (send_replay - the
              door's third outlet, which exists only for this leg) are REFUSED:
              EID 19 names gcc, vcc and msgid, and the FCS counter does not move.
              This is the rung's payoff: a retransmission dies at the door.
  GAP         a frame two counts ahead is REFUSED too - the gap is not a
              nuisance, it is the vehicle noticing a command nobody sent it.
  RESYNC      ONE resync heals the window: EID 20 quotes old and new, and the
              frame the gap killed then lands (FCS +1). The everyday cure is
              bench-proven, not folklore.
  BARE        an unnumbered frame is REFUSED (owner ruling: no count no obey).
              This leg INVERTS the C0 witness, and the inversion is the receipt
              that the law arrived.
  THE ROW     a fresh GS_TCP_VCC_TLM answers SEND_VCC and its ledger agrees with
              the ground's own books, frame for frame: vcc equals the session's
              counter, rejected reads exactly 2, bare exactly 1, resyncs exactly
              1, the last offender is the gapped count, and the boot marker is
              on the row - a stale ground reads as a boot, not a mystery. The row
              carries what enforcement COSTS, column by column: frames refused
              for WANT of a number (the station's own bill until it stamps -
              here, the one
              bare frame) never share a column with frames refused OUT OF
              WINDOW (a fault no stamper would save - here, the replay and the
              gap). The vehicle's modelled station shadow is graded against
              its own anchor recurrence in sim/gcc_link.py.

What this bench does NOT prove, stated plainly: the operator's station is a second
ground and still writes bare, so until it stamps its frames the station's traffic
is refused - that is the ruling, and GccBare is the tally of that gap. Nor does
anything here touch
physics: the counter law rides a link-layer prefix, and the digest set proves the
digests hold.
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
EID_STAMP = 17  # first stamped frame read: quotes the gcc the craft actually parsed
EID_BARE = 18  # no count: REFUSED, once per msgid
EID_REJECT = 19  # stamped frame refused: gcc was not vcc + 1
EID_RESYNC = 20  # window re-baselined: old and new quoted
EID_NOOP = 21  # the bridge's identity line (unused as evidence; it exists)

FCS_NOOP_FC = 0  # fcs_app.h: FC 0 NOOP
FCS_ENABLE_FC = 1  # fcs_app.h: FC 1 ENABLE - the plant gets flown, not assumed
SETTLE = 4.0  # wall seconds for the craft to speak after a command


def _count(line: str, label: str) -> int | None:
    """The decimal a craft event quotes after ``label=``, or None if it is not there."""
    found = re.search(rf"{label}=(\d+)", line)
    return int(found.group(1)) if found else None


def _hex(line: str, label: str) -> int | None:
    """The hex a craft event quotes after ``label=`` (``msgid=%04X``, no prefix).

    Read as decimal this is a silent lie: "msgid=18A9" parses to 18, and 18 is a
    number that means something else entirely here.
    """
    found = re.search(rf"{label}=(0x)?([0-9A-Fa-f]{{2,8}})", line)
    return int(found.group(2), 16) if found else None


def main(argv: list[str] | None = None) -> int:
    """Fly the enforcement witness; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=150.0, help="wall seconds to observe")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    fcs_cmd: Packet = pkts["FCS_CMD"]
    fcs_hk: Packet = pkts["FCS_HK_TLM"]
    fcs_hk_pull: Packet = pkts["FCS_SEND_HK"]
    gs_cmd: Packet = pkts["GS_TCP_CMD"]
    gs_resync: Packet = pkts["GS_TCP_RESYNC"]
    vcc_tlm: Packet = pkts["GS_TCP_VCC_TLM"]
    SEND_VCC_FC = 1  # gs_tcp.xml: FC 1 asks for one fresh row now

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    ctr: FcsCounters | None = None
    row: dict[str, int | None] = {}

    sent: list[str] = []  # what this session put on the wire, in order
    base = -1  # FCS command counter before my NOOPs
    after_land = -1  # after the landed NOOP
    after_heal = -1  # after the post-resync NOOP
    dup_at = -1  # the counter the replayed frame carried
    gap_at = -1  # the counter the gapped frame carried
    resync_to = -1  # the count the resync announced
    hk_rows = 0  # FCS housekeeping rows landed
    hk_want = -1  # rows required before a counter may be trusted again
    row_rows = 0  # GS_TCP_VCC_TLM rows landed
    row_want = -1  # rows required before a ledger may be trusted again

    def send(data: bytes) -> None:
        client.send_packet(data)
        sent.append(f"@{client.gcc}")

    def ask_hk() -> None:
        """Ask for FCS housekeeping; no grade runs on a row older than the ask.

        `FCS_HK_TLM` is a RESPONSE, so the counters in the packet currently in
        flight predate the command just sent - a mistake this yard has now made
        three times, most expensively on the append refusals. An ask records the
        row count it must beat.
        """
        nonlocal hk_want
        send(build_cmd(fcs_hk_pull.msgid, 0))
        hk_want = hk_rows + 1

    def ask_vcc() -> None:
        """Ask the bridge for one fresh ledger row (the same response law)."""
        nonlocal row_want
        send(build_cmd(gs_cmd.msgid, SEND_VCC_FC))
        row_want = row_rows + 1

    def fresh() -> bool:
        return hk_rows >= hk_want and row_rows >= row_want

    print(
        f"connected; ground vector {gcc_link.GOLDEN[1][1].hex()} is count 1; "
        f"FCS_CMD={fcs_cmd.msgid:#06x}; the door now enforces gcc == vcc+1"
    )

    ok = False
    reason = "deadline expired"
    deadline = time.monotonic() + args.duration
    stage = "wait-world"
    moved_at = 0.0
    verdict: dict[str, int | None] = {}

    try:
        while time.monotonic() < deadline:
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            now = time.monotonic()

            if msgid == fcs_hk.msgid:
                hk_rows += 1
                ctr = FcsCounters(pkt, fcs_hk)
            elif msgid == vcc_tlm.msgid:
                row_rows += 1
                row = {
                    "vcc": vcc_tlm.wire_get(pkt, ".Vcc"),
                    "accepted": vcc_tlm.wire_get(pkt, ".Accepted"),
                    "rej_tagged": vcc_tlm.wire_get(pkt, ".RejectedTagged"),
                    "rej_bare": vcc_tlm.wire_get(pkt, ".RejectedBare"),
                    "bad_gcc": vcc_tlm.wire_get(pkt, ".LastBadGcc"),
                    "bad_mid": vcc_tlm.wire_get(pkt, ".LastBadMsgId"),
                    "resyncs": vcc_tlm.wire_get(pkt, ".Resyncs"),
                    "station_next": vcc_tlm.wire_get(pkt, ".StationNext"),
                    "gcc_station": vcc_tlm.wire_get(pkt, ".GccStation"),
                    "gcc_lost": vcc_tlm.wire_get(pkt, ".GccLost"),
                    "boot_met": vcc_tlm.wire_get(pkt, ".MetSecsAtBoot"),
                    "law": vcc_tlm.wire_get(pkt, ".Enforcement"),
                }

            if stage == "wait-world" and log.sensor_count >= 3:
                send(build_cmd(fcs_cmd.msgid, FCS_ENABLE_FC))
                print(f"world up ({log.sensor_count} frames); ENABLE sent (gcc={client.gcc})")
                stage, moved_at = "baseline", now
            elif stage == "baseline" and now >= moved_at + SETTLE:
                ask_hk()
                ask_vcc()
                stage, moved_at = "land", now
            elif stage == "land" and now >= moved_at + 1.0 and fresh():
                base = ctr.command if ctr else -1
                send(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
                print(f"FCS took {base} commands before me; sent a STAMPED NOOP (gcc={client.gcc})")
                stage, moved_at = "check-land", now
            elif stage == "check-land" and now >= moved_at + SETTLE:
                line = said(log, "ground command count", 0)
                if line is None:
                    reason = (
                        f"the craft never spoke EID {EID_STAMP} (events: {event_digest(log)[-3:]})"
                    )
                    break
                if _count(line, "gcc") != 1:
                    reason = (
                        f"EID {EID_STAMP} quoted gcc={_count(line, 'gcc')!r}, expected 1: byte law"
                    )
                    break
                print(f"byte law quoted back: {line!r}")
                ask_hk()
                stage, moved_at = "check-obey", now
            elif stage == "check-obey" and now >= moved_at + 1.0 and fresh():
                if ctr is None or ctr.command != base + 1:
                    got = ctr.command if ctr else None
                    reason = f"the landed NOOP did not reach FCS (counter {base} -> {got})"
                    break
                after_land = ctr.command
                # THE REPLAY: same bytes, same counter. The counter is NOT advanced
                # on purpose - this is what a retransmission IS.
                dup_at = client.gcc
                frame = build_cmd(fcs_cmd.msgid, FCS_NOOP_FC)
                client.send_replay(frame, dup_at)
                sent.append(f"replay@{dup_at}")
                print(f"NOOP obeyed ({base} -> {after_land}); replaying gcc={dup_at}")
                stage, moved_at = "check-replay", now
            elif stage == "check-replay" and now >= moved_at + SETTLE:
                line = said(log, "CMD REJECTED", 0)
                if line is None:
                    reason = f"the replay produced no EID {EID_REJECT}: the door obeyed a duplicate"
                    break
                if _count(line, "gcc") != dup_at:
                    q = _count(line, "gcc")
                    reason = f"the reject quoted gcc={q}, expected the replayed {dup_at}"
                    break
                named = _hex(line, "msgid")
                if named != fcs_cmd.msgid:
                    reason = f"the reject named msgid={named:#06x}, expected {fcs_cmd.msgid:#06x}"
                    break
                print(f"duplicate refused, loudly, by name: {line!r}")
                # THE GAP: skip a count. The frame is honest, the window is not.
                gap_at = client.gcc + 2
                client.send_replay(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC), gap_at)
                sent.append(f"gap@{gap_at}")
                print(f"now a GAPPED frame (gcc={gap_at}, expected {client.gcc + 1})")
                stage, moved_at = "check-gap", now
            elif stage == "check-gap" and now >= moved_at + SETTLE:
                if ctr is None:
                    continue
                rejects = [t for _n, _e, t in log.evs_events if "CMD REJECTED" in t]
                if len(rejects) < 2:
                    reason = f"the gap produced no second reject (rejects seen: {len(rejects)})"
                    break
                gap_line = rejects[-1]
                if _count(gap_line, "gcc") != gap_at:
                    reason = (
                        f"the gap reject quoted gcc={_count(gap_line, 'gcc')}, expected {gap_at}"
                    )
                    break
                print(f"gap refused too: {gap_line!r}")
                # THE HEAL: one resync re-baselines; nothing else may be sent first.
                resync_to = client.resync(gs_resync.msgid)
                sent.append(f"resync@{resync_to}")
                print(f"resync announced: gcc={resync_to} becomes the new vcc")
                stage, moved_at = "check-resync", now
            elif stage == "check-resync" and now >= moved_at + SETTLE:
                line = said(log, "re-baselined", 0)
                if line is None:
                    reason = f"the resync spoke no EID {EID_RESYNC}: the window cannot be healed"
                    break
                if _count(line, "vcc") is None:
                    reason = f"EID {EID_RESYNC} does not quote the old vcc: {line!r}"
                    break
                print(f"heal is loud, as promised: {line!r}")
                # the frame the gap killed, now legal: send it for real
                send(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
                stage, moved_at = "check-heal", now
            elif stage == "check-heal" and now >= moved_at + SETTLE:
                ask_hk()
                stage, moved_at = "check-heal-2", now
            elif stage == "check-heal-2" and now >= moved_at + 1.0 and fresh():
                if ctr is None or ctr.command != after_land + 1:
                    reason = (
                        f"the post-resync NOOP did not land (counter {after_land} -> "
                        f"{ctr.command if ctr else None}): one resync must heal exactly fully"
                    )
                    break
                after_heal = ctr.command
                # THE BARE FRAME: unnumbered, and the law is no count no obey.
                bare_mark = len(log.evs_events)
                client.send_unstamped(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
                sent.append("bare")
                print(f"healed and landed ({after_land} -> {after_heal}); now a BARE frame")
                stage, moved_at = "check-bare", now
            elif stage == "check-bare" and now >= moved_at + SETTLE:
                line = said(log, "no ground command count", bare_mark)
                if line is None:
                    reason = (
                        f"the bare frame produced no EID {EID_BARE}: the unnumbered go unwatched"
                    )
                    break
                if "refused" not in line:
                    reason = f"the bare event does not say refused: {line!r}"
                    break
                named = _hex(line, "msgid")
                if named != fcs_cmd.msgid:
                    reason = (
                        f"the bare event named msgid {named:#06x}, expected {fcs_cmd.msgid:#06x}"
                    )
                    break
                print(f"the unnumbered are turned away by name: {line!r}")
                ask_hk()
                ask_vcc()
                verdict = {"base": base, "land": after_land, "heal": after_heal}
                # the shadow's receipt: five frames have reached the door since
                # the resync anchored it (@7, @8, bare, @9, @10) - counted here,
                # where the stage list is in scope, not remembered later
                reads_since_resync = 5
                stage, moved_at = "grade", now
            elif stage == "grade" and now >= moved_at + 1.0 and fresh():
                reason = _grade(
                    verdict,
                    ctr,
                    row,
                    client.gcc,
                    dup_at,
                    gap_at,
                    resync_to,
                    fcs_cmd.msgid,
                    reads_since_resync,
                )
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(f"stage={stage} sent={sent} base={base}")
        print(f"events: {event_digest(log)}")
        if ctr:
            print(f"fcs counters: command={ctr.command} error={ctr.error}")
        if row:
            print(f"vcc row: {row}")
        print(f"COMMAND COUNT FAILED: {reason}")
        return 1
    print("COMMAND COUNT OK")
    return 0


def _grade(
    verdict: dict[str, int | None],
    ctr: FcsCounters | None,
    row: dict[str, int | None],
    gcc_end: int,
    dup_at: int,
    gap_at: int,
    resync_to: int,
    msgid: int,
    reads_since_resync: int,
) -> str | None:
    """The ledger closes, or the story has a hole in it."""
    if ctr is None or not row:
        return "no fresh housekeeping or no row answered SEND_VCC: nothing to close the books with"
    if ctr.command != int(verdict["heal"] or -99):
        return (
            f"FCS took {ctr.command} commands after the bare frame, expected "
            f"{verdict['heal']}: the bare frame was OBEYED - no count no obey is law"
        )
    want = {
        "vcc": gcc_end,
        "rej_tagged": 2,  # the replay and the gap, nothing else
        "rej_bare": 1,  # the one bare frame, nothing else
        "resyncs": 1,  # exactly one heal
        "bad_gcc": gap_at,  # the newest offender is the gap
        "bad_mid": msgid,  # ... and it knows which command lied
        "law": 1,  # strict, and the row says so
        # the COST of the law, column by column. The frame refused for WANT of
        # a number is the yard's one bare frame (a sender that does not stamp); the
        # frames refused OUT OF WINDOW are the replay and the gap - a fault no
        # stamper would ever have saved. The gate deliberately stages both: the
        # columns must not just exist, they must separate.
        "gcc_station": 1,
        "gcc_lost": 2,
    }
    for key, value in want.items():
        if row.get(key) != value:
            return f"row.{key}={row.get(key)!r}, expected {value}: the bridge's books do not close"
    shadow = row.get("station_next")
    model = gcc_link.station_model(resync_to, reads_since_resync)
    if shadow != model:
        return (
            f"row.station_next={shadow!r}, but the anchor recurrence says "
            f"{model} (announced {resync_to}, {reads_since_resync} frames read since): "
            "the vehicle and the yard disagree about the station's shadow"
        )
    boot = row.get("boot_met")
    if boot is None or int(boot) < 0:
        return f"row.boot_met={boot!r}: the boot marker must be on every row"
    accepted = row.get("accepted")
    if accepted is None or accepted < 3:
        return f"row.accepted={accepted!r}: ENABLE, the landed NOOP and the healed NOOP all count"
    print(
        f"  the law held on every branch: land (+1), replay refused, gap refused,\n"
        f"  ONE resync healed (announced gcc={resync_to}) and the killed frame landed,\n"
        f"  bare refused - FCS took exactly 2 across my NOOPs "
        f"({verdict['base']} -> {ctr.command}).\n"
        f"  the row closes the books: vcc={gcc_end} accepted={accepted} rejected=2 bare=1\n"
        f"  resyncs=1 last offender={gap_at}@{msgid:#06x} boot marker={boot}s law=strict.\n"
        f"  the cost columns: want-of-a-number=1 (a sender that does not stamp),\n"
        f"  out-of-window=2 (a fault no stamper saves), shadow={shadow} at the anchor.\n"
        f"  the station still writes bare: those refusals are the ruling, and the tally."
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
