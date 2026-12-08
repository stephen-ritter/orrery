#!/usr/bin/env bash
# The ROLLOVER rung of the append family: same rig, same world, different client.
#
# verify.sh holds every live gate to a driver script a child shell can resolve -
# no inline env blobs, because a gate whose command is prose is a gate nobody can
# run by hand at 2 a.m. So the RUNG switch lives here, one line, and the shared
# rig keeps the boot markers, the law-line refusal and the digest handling.
#
# What this rung proves (sim/append_rollover.py): APPEND_ATS {AtsNum=2} while ATS A
# owns the ATP counts and merges into the IDLE ATS B without disturbing A; the
# SWITCH_ATS that follows is QUEUED (EID 31) for less than a second and honoured on
# the next frame (EID 34) - which the beacon shows only if SC housekeeping is
# PULLED inside that window; and the handover is a KILL, not a drain, so every row
# left on A is ABANDONED. The receipt for that is an absence you can only catch by
# counting: FCS takes exactly four commands, where A's pending row surviving would
# make it five.
#
# Digest: anchored on two complete flights, b803ac5c71ec672c.... A FAILED run does
# not let the scenario finish, so its digest covers a truncated world and will
# differ by design - compare only against a flight that printed ROLLOVER OK.
set -euo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

exec env RUNG=rollover "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fly_append.sh" "$@"
