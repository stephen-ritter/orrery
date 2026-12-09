#!/usr/bin/env bash
# TRUTH PHASE (fold seed, v0) - the operator's reader reads on the FIRST try,
# on a yard that is already up.
#
# Same fold shape as scripts/phase_door.sh and scripts/phase_screen.sh: one
# proven probe (sim/truth_client.py), graded over the yard's REAL network, and
# a boot performed by nobody. The rung that retired the "10-byte handshake"
# (audit of 2026-12-01) is the claim: the gateway's broadcast law is total -
# a slow peer is dropped, never desynchronized - and the in-tree reader must
# answer the owner's own question (what is the twins' separation?) in one
# command, near the plant.
#
# Why this one folds while the clock seat did not: truth-wire grades the SAME
# plant the standing yard is (twin_ops, 100 m along the V-bar, drifting at
# 0.0073 m/s by orbital design), so the envelope below is the seat's own -
# half a metre around the plant, an envelope on frame matching, not a tolerance
# on physics. Frames are matched by identical sim instants, and truth on
# matched frames is truth exactly.
#
# The seat brought its yard up with ORRERY_LINK_GATE=force-link, so a wire's
# silence could never be a horizon story. Measured 2026-12-09 on the standing
# twin_ops yard, no force-link: five framed rows in one call, median 100.000 m.
# The idiom is therefore not carried; the failure text says which story a
# silence is telling instead of assuming either.
#
# Usage: scripts/phase_truth.sh [instance]   (default 0)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
INSTANCE="${1:-0}"

# The phase grades a yard, it does not raise one.
if ! docker ps --format '{{.Names}}' | grep -q "orrery-world"; then
    echo "truth phase refuses to run: no standing world on instance $INSTANCE"
    echo "(a phase never boots; the folded gate raises the yard first)"
    exit 1
fi

echo "=== truth phase: one operator command, first try, over the real network ==="
if ! OUT="$(uv run python -m sim.truth_client \
    --vehicle chief --peer deputy --n 5 --timeout 60 2>&1)"; then
    echo "TRUTH READ FAILED (the refusal should name its suspect):"
    tail -12 <<<"$OUT"
    echo "  if the wire is DARK rather than wrong, this yard may be in a horizon"
    echo "  story - the bench idiom for a wire-only read is a force-linked boot:"
    echo "  ORRERY_LINK_GATE=force-link bash scripts/fleet.sh up sim/scenarios/twin_ops.toml"
    exit 1
fi
tail -4 <<<"$OUT"

# The plant grade, MIGRATED VERBATIM from the folded truth-wire seat: a median
# further than half a metre from the plant means frames are not matching, and
# frame-matched truth has no excuse bigger than the drift.
MEDIAN="$(grep -oE 'MEDIAN SEPARATION chief<->deputy: [0-9.]+' <<<"$OUT" | awk '{print $4}')"
if [ -z "$MEDIAN" ]; then
    echo "no median line in a run that claimed success:"
    tail -12 <<<"$OUT"
    exit 1
fi
if ! awk -v m="$MEDIAN" 'BEGIN { d = m - 100.0; if (d < 0) d = -d; exit (d < 0.5 ? 0 : 1) }'; then
    echo "SEPARATION OFF-PLANT: median ${MEDIAN} m against a 100 m V-bar plant"
    echo "  frame-matched truth has no excuse bigger than the drift; investigate."
    exit 1
fi

echo "TRUTH PHASE OK: one command, first try, ${MEDIAN} m median against the 100 m plant"
