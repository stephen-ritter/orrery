#!/usr/bin/env bash
# COMMAND-COUNT, ENFORCEMENT (C1): every branch of the count law, flown.
#
# The law at the door: accept iff gcc == vcc + 1; no count, no obey; one resync
# heals. This gate is the inversion of C0's observe witness - and a green here
# after a green there is the receipt that the law arrived without the yard ever
# going dark. Six legs, all graded by sim/command_count.py:
#   LAND        a stamped NOOP obeys, and EID 17 quotes the count the craft read.
#   REPLAY      the same bytes under their old count REFUSED (EID 19 quoting
#               gcc, vcc, msgid), FCS counter unmoved - the rung's whole payoff:
#               a retransmission dies at the door instead of firing twice.
#   GAP         a frame two counts ahead REFUSED: the gap is the vehicle
#               noticing a command nobody received.
#   RESYNC      ONE resync heals: EID 20 loud with old and new, then the frame
#               the gap killed lands (FCS +1). The everyday cure, bench-proven.
#   BARE        the unnumbered frame REFUSED (owner ruling 2026-12-07), named by
#               msgid. The station still writes bare: its refusals are the
#               ruling, and the bare tally is C2's scoreboard.
#   THE ROW     a fresh GS_TCP_VCC_TLM answers SEND_VCC and the bridge's books
#               close against the ground's: vcc == the session counter,
#               rejected=2, bare=1, resyncs=1, offender = the gapped count,
#               boot marker present, law byte = strict - AND the row says what
#               enforcement COST: the station's bare refusal is graded against
#               a modelled station counter, so "held back for want of a number"
#               (cost 1, loss 0 - C2's job) is never confused with "a stamper
#               would not have saved it" (loss +1 - a fault). The bench checks
#               the vehicle's shadow against its own python mirror.
#
# Why this seat exists when nothing is enforced yet: the rung's whole risk is the
# byte law, and a byte law that only two source files agree about offline has never
# met the wire. This flight makes the craft QUOTE the count back ("first stamped
# uplink frame accepted (gcc=N, stamped so far=1)"), so endianness and the tag nibble
# are settled by the vehicle rather than by an argument - and it proves the tag test
# never mistakes a real frame for a bare one, which is the single way a tagged prefix
# could do damage (four bytes stripped from a live header corrupts it).
#
# Three legs, all graded by sim/command_count.py:
#   STAMPED NOOP    EID 17 quotes the exact count the ground stamped, and no unstamped
#                   event exists yet, so the tag is doing its job on real frames.
#   BARE NOOP       GroundClient.send_unstamped - the door's only other outlet, whose
#                   entire purpose is to prove the craft notices a ground with no law -
#                   and EID 18 names the msgid it came on.
#   OBSERVE MEANS OBSERVE  both NOOPs are OBEYED: FCS takes exactly two commands. When
#                   enforcement lands, this leg inverts, and that inversion is the
#                   receipt that the law arrived - not a regression to smooth over.
#
# Deliberately NOT here: the station. COSMOS is a second ground and still writes
# bare; its WRITE protocol is the next slice, and the craft's bare counter is the
# instrument that will show those frames becoming stamped. Nor is a digest baseline:
# the count feeds no physics, and the frozen-digest claim is measured by the named
# re-fly set in this rung's record, not asserted here.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
bash "$REPO/scripts/firmware.sh" check

LOG="${LOG:-/tmp/opencode/command_count.log}"
echo "--- the counted wire (stamped NOOP, bare NOOP, both obeyed) ---"
rc=0
CLIENT=sim.command_count SIM_DURATION="${SIM_DURATION:-90}" \
    bash "$REPO/scripts/fly_world.sh" 2>&1 | tee "$LOG" || rc=$?

if [ "$rc" -ne 0 ]; then
    echo "COMMAND COUNT GATE FAILED (rc=$rc); full log: $LOG"
    exit "$rc"
fi
grep -q "COMMAND COUNT OK" "$LOG" || { echo "no OK line in $LOG: the client never finished"; exit 1; }
echo "COMMAND COUNT GATE OK (law enforced: land, replay-dies, gap-dies, one heal, bare-dies, books close)"
