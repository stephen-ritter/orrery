#!/usr/bin/env bash
# Digest-pair check. Flights:
#
#   witness      detumble_forge.toml, wall-clock ENABLE      printed, not gated
#   anchored A   chief.toml, ENABLE + SET_GAIN frame-pinned  known-good pair
#   anchored B   same pins, again                            known-good pair
#
# THE GATE (owner policy, 2026-12-01): both anchored flights prove the loop
# (fcs_probe's assertions) and the PAIR must agree - A and B, same pins,
# same session, bit-identical digests or the bench fails. This is a live
# stamp-regression detector with no history: if a command that changes a
# law rides its arrival again, host placement splits A and B in-session.
# The cross-session ledger that used to gate here is retired; version pins
# are the determinism contract across sessions.
#
# Why the set was once TWO values, and is now dead history.
# When written, both ENABLE and SET_GAIN were live ground commands applied
# on arrival, and host scheduling decided whether the FCS entered one at
# the pin or one frame later; measured across sessions, every anchored
# flight printed 6380def8... (one side) or f6a85635... (the other), never
# a third. The frame-stamp law (2026-11-29) killed that coin in two moves
# - SET_GAIN first, then ENABLE - and the first fully stamped session flew
# A and B bit-identical. What remains is the same detector, made live:
# a split across the pair names the command riding its arrival again -
# name it and stamp it.
#
# The witness is printed-not-gated: the classic wall-clock artifact,
# declared not-anchored; a difference is informational by design.
set -uo pipefail
cd "$(dirname "$0")/.."

flight() { # $1 = label, then env assignments the caller exported
    local label="$1"
    local out digest
    out="$(bash scripts/fly_world.sh 2>&1)"
    local rc=$?
    digest="$(grep -oE 'sha256 [0-9a-f]{64}' <<<"$out" | tail -1 | cut -d' ' -f2)"
    if [ "$rc" -ne 0 ] || [ -z "$digest" ]; then
        echo "[$label] FLIGHT FAILED (rc=$rc, digest='${digest:-none}')"
        tail -6 <<<"$out"
        return 1
    fi
    echo "[$label] digest $digest"
    printf '%s\n' "$digest" >"/tmp/opencode/pair_dig_$label.txt"
}

echo "--- [1/3] witness: classic wall-clock ENABLE (printed, not gated) ---"
SIM_MODULE=sim.forge_scenario SIM_DURATION=100 \
    flight witness || exit 1

echo "--- [2/3] anchored A: chief.toml, ENABLE@9 SET_GAIN@16 ---"
SIM_MODULE=sim.forge_scenario SIM_ARGS="--scenario sim/scenarios/chief.toml" \
    START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
    flight anchored || exit 1

echo "--- [3/3] anchored B: same pins, the pair's other half ---"
SIM_MODULE=sim.forge_scenario SIM_ARGS="--scenario sim/scenarios/chief.toml" \
    START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
    flight reanchored || exit 1

A="$(cat /tmp/opencode/pair_dig_anchored.txt)"
B="$(cat /tmp/opencode/pair_dig_reanchored.txt)"
if [ "$A" != "$B" ]; then
    echo "PAIR SPLIT - same pins, same session, two physics: $A vs $B"
    echo "  some command that changes a law is riding its arrival again - name it and stamp it."
    exit 1
fi
echo "[pair] the two anchored flights are bit-identical at ${A:0:16}... - stamped cadence holds"

echo "TRUTH PAIR CHECK PASSED"
