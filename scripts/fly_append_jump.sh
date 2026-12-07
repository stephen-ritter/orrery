#!/usr/bin/env bash
# The JUMP rung of the append family: same rig, same world, different client.
#
# verify.sh holds every live gate to a driver script a child shell can resolve -
# no inline env blobs, because a gate whose command is prose is a gate nobody can
# run by hand at 2 a.m. So the RUNG switch lives here, one line, and the shared
# rig keeps the boot markers, the law-line refusal and the digest handling.
#
# What this rung proves (sim/append_jump.py): JUMP_ATS carries ONE packed u64 tag and
# the ATP re-plans itself around it - forward past a pending row and the ladder
# resumes at the landing row (EID 40 names the new next-fire, the skip voice EID 140
# names the row it passed by); past the end of the ladder and the ATP DIES (EID 39,
# voice with the "ATS stopped" tail, AtpState back to IDLE) and its pending row never
# fires; with nothing running it is refused by name (EID 41). A mis-aimed jump is not
# a no-op, it is a kill, and the ledger for it is CmdErrCtr, never CmdCtr.
set -euo pipefail

exec env RUNG=jump "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fly_append.sh" "$@"
