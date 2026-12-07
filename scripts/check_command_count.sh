#!/usr/bin/env bash
# COMMAND-COUNT, observe only: the four-byte ground command count crosses the airgap
# and the vehicle reports what it read.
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
echo "COMMAND COUNT GATE OK (observe only: both frames obeyed, the count quoted back)"
