#!/usr/bin/env bash
# Ops replay check - RECONSTRUCTED 2026-11-22 (the original died in the
# untracked-files wipe of that morning; nothing tracked was lost, which is
# exactly why this file and its baselines are now git-added).
#
# The scheduled flight (fly_scheduled.sh: the onboard queue answers the
# same uplink the closed-loop check used) must:
#   1. REPEAT itself - schedule the future deterministically (the schedule promise);
#   2. DISAGREE with the plain anchored flight - a satellite that executes
#      stored schedules is a different world from one that reacts, and its
#      trajectory digest must show it ("separate worlds").
set -uo pipefail
cd "$(dirname "$0")/.."

# Baselines are ledger anchors (registry/digest_ledger.toml): the scheduled
# flight anchors as `scheduled_digest`, and the plain anchored flight as
# `pair_anchored_digest`. Both learn on first flight and move only through
# `re-anchor --reason`, journaled. See sim/digest_ledger.py.

# The lockstep sim owns the per-instance link ports; a live fleet squats on
# the same numbers, so start from a quiet sky.
bash scripts/fleet.sh down sim/scenarios/twin_ops.toml >/dev/null 2>&1 || true

out="$(bash scripts/fly_scheduled.sh 2>&1)"
rc=$?
digest="$(grep -oE 'sha256 [0-9a-f]{64}' <<<"$out" | tail -1 | cut -d' ' -f2)"
if [ "$rc" -ne 0 ] || [ -z "$digest" ]; then
    echo "[scheduled] FLIGHT FAILED (rc=$rc, digest='${digest:-none}')"
    tail -8 <<<"$out"
    exit 1
fi
echo "[scheduled] digest $digest"

if ! WANT="$(uv run python -m sim.digest_ledger expected scheduled_digest 2>/dev/null)"; then
    echo "[scheduled] no anchor in the ledger - FOUND on first flight"
    uv run python -m sim.digest_ledger learn scheduled_digest \
        --scenario sim/scenarios/chief.toml --vehicle chief --digest "$digest" \
        --note "ops-replay stored-ATS flight, first flight" || exit 1
elif [ "$WANT" != "$digest" ]; then
    echo "[scheduled] digest MOVED: anchor $WANT -> flight $digest"
    echo "    if the physics legitimately changed, re-anchor with a reason - journaled."
    exit 1
else
    echo "[scheduled] ledger anchor scheduled_digest matched"
fi

ANCHORED="$(uv run python -m sim.digest_ledger expected pair_anchored_digest 2>/dev/null || true)"
if [ -n "$ANCHORED" ] && [ "$ANCHORED" = "$digest" ]; then
    echo "[scheduled] digest EQUALS the plain anchored flight - the queue" \
        "changed nothing? separate worlds expected"
    exit 1
fi
[ -n "$ANCHORED" ] &&
    echo "[scheduled] differs from anchored ${ANCHORED:0:8}... - separate worlds, as a queue must be"

echo "OPS CHECK PASSED"
