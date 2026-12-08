#!/usr/bin/env bash
# Ops replay check - RECONSTRUCTED 2026-11-22 (the original died in the
# untracked-files wipe of that morning; nothing tracked was lost, which is
# exactly why this file and its baselines are now git-added).
#
# The scheduled flight (fly_scheduled.sh: the onboard queue answers the
# same uplink the closed-loop check used) must:
#   1. REPEAT itself - THIS bench flies the scheduled world TWICE, in-session,
#      and the digests must be bit-identical (the schedule promise, live);
#   2. DISAGREE with the plain anchored flight - a satellite that executes
#      stored schedules is a different world from one that reacts, and its
#      trajectory digest must show it ("separate worlds"). The plain leg
#      (chief.toml, ENABLE@9 SET_GAIN@16, 100 s) flies HERE too.
# No baselines are read or written - the ledger is retired (owner policy,
# 2026-12-01); every comparison happens between legs of this session.
set -uo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1
cd "$(dirname "$0")/.."

# The lockstep sim owns the per-instance link ports; a live fleet squats on
# the same numbers, so start from a quiet sky.
bash scripts/fleet.sh down sim/scenarios/twin_ops.toml >/dev/null 2>&1 || true

fly_one() { # $1 = label; sets DIGEST; returns nonzero on failure
    local out rc=0
    out="$(bash scripts/fly_scheduled.sh 2>&1)" || rc=$?
    DIGEST="$(grep -oE 'sha256 [0-9a-f]{64}' <<<"$out" | tail -1 | cut -d' ' -f2)"
    if [ "$rc" -ne 0 ] || [ -z "$DIGEST" ]; then
        echo "[$1] FLIGHT FAILED (rc=$rc, digest='${DIGEST:-none}')"
        tail -8 <<<"$out"
        return 1
    fi
    echo "[$1] digest $DIGEST"
}

echo "--- scheduled leg 1 ---"
fly_one scheduled-1 || exit 1
S1="$DIGEST"
echo "--- scheduled leg 2 (the schedule promise: same world, same numbers) ---"
fly_one scheduled-2 || exit 1
S2="$DIGEST"
if [ "$S1" != "$S2" ]; then
    echo "SCHEDULE NOT A PROMISE: two scheduled flights disagree ($S1 vs $S2)"
    exit 1
fi
echo "[scheduled] the queue repeats itself bit-identically at ${S1:0:16}..."

echo "--- plain leg (chief.toml, ENABLE@9 SET_GAIN@16, 100 sim-s) ---"
PLAIN_LOG=/tmp/opencode/ops_replay_plain.log
if ! SIM_MODULE=sim.forge_scenario \
    SIM_ARGS="--scenario sim/scenarios/chief.toml" \
    START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
    bash scripts/fly_world.sh >"$PLAIN_LOG" 2>&1; then
    echo "PLAIN LEG FAILED:"
    tail -8 "$PLAIN_LOG"
    exit 1
fi
P="$(grep -oE 'sha256 [0-9a-f]{64}' "$PLAIN_LOG" | tail -1 | cut -d' ' -f2)"
[ -n "$P" ] || { echo "plain leg printed no digest"; tail -8 "$PLAIN_LOG"; exit 1; }
echo "[plain]     digest $P"

if [ "$S1" = "$P" ]; then
    echo "scheduled digest EQUALS the plain anchored flight - the queue" \
        "changed nothing? separate worlds expected"
    exit 1
fi
echo "[scheduled] differs from anchored ${P:0:8}... - separate worlds, as a queue must be"

echo "OPS CHECK PASSED"
