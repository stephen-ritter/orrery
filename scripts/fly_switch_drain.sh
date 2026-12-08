#!/usr/bin/env bash
# The SILENT-SWITCH rung of the append family: same rig, same world, different client.
#
# verify.sh holds every live gate to a driver script a child shell can resolve - no
# inline env blobs, because a gate whose command is prose is a gate nobody can run by
# hand at 2 a.m. So the RUNG switch lives here, one line, and the shared rig keeps the
# boot markers, the law-line refusal and the digest handling.
#
# What this rung proves (sim/switch_drain.py): SWITCH_ATS asked for in the last second
# before its ladder drains is QUEUED (EID 31, SwitchPendFlag set on a pulled
# housekeeping packet) and then CANCELLED IN SILENCE - the drain fires the last row,
# reports "ATS A Execution Completed" (EID 87) and clears SwitchPendFlag with no event
# of its own, and "ATS Switched from A to B" (EID 34) NEVER appears. The command
# counter still says the switch worked. The bench grades the ABSENCE, plus the two
# sibling refusals (EID 32 empty destination, EID 33 idle ATP) and the recovery, which
# is START B rather than a retry of the switch.
set -euo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

exec env RUNG=drain "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fly_append.sh" "$@"
