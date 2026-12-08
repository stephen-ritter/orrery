#!/usr/bin/env bash
# The REFUSAL rung of the append family: same rig, same world, different client.
#
# verify.sh holds every live gate to a driver script a child shell can resolve -
# no inline env blobs, because a gate whose command is prose is a gate nobody can
# run by hand at 2 a.m. So the RUNG switch lives here, one line, and the shared
# rig keeps the boot markers, the law-line refusal and the digest handling for
# both rungs.
#
# What this rung proves (sim/append_refusals.py): APPEND_ATS refused with an empty
# ATS says so about the ATS (EID 100) before it says anything about the append
# table; with a loaded ATS and no segment it says EID 101; with both loaded and
# the segment too big it says EID 102 and quotes ATS size / append size / buffer -
# in WORDS, which the bench checks against the ground's own byte arithmetic
# instead of letting an operator divide by four under pressure. A refused append
# leaves the ATS byte-for-byte alone.
#
# No digest for this rung on purpose: the control loop is enabled from the ground
# at a connect-dependent moment, so the trajectory moves between flights while
# every event identity and number above reproduces exactly.
set -euo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

exec env RUNG=refusals "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fly_append.sh" "$@"
