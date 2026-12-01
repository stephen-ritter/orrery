#!/usr/bin/env bash
# Digest-pair check. Flights:
#
#   witness      detumble_forge.toml, wall-clock ENABLE      printed, not gated
#   anchored A   chief.toml, ENABLE + SET_GAIN frame-pinned  known-good pair
#   anchored B   same pins, again                            known-good pair
#
# THE GATE: both anchored flights prove the loop (fcs_probe's assertions)
# and land on the one accepted value held in the per-config digest ledger
# (anchor `pair_anchored_digest`, registry/digest_ledger.toml). A different
# value fails: that is physics, and physics re-founds loudly or not at all.
#
# Why the set was once TWO values, and is now ONE: history, fully dead.
# When written, both ENABLE and SET_GAIN were live ground commands applied
# on arrival, and host scheduling decided whether the FCS entered one at
# the pin or one frame later; measured across sessions, every anchored
# flight printed 6380def8... (one side) or f6a85635... (the other), never
# a third. The frame-stamp law (2026-11-29) killed that coin in two moves
# - SET_GAIN first, then ENABLE - and the first fully stamped session flew
# A and B bit-identical at de3a905e..., which is now the set's only
# member. What remains is not tolerance but a stamp-regression detector:
# if this value ever splits across sessions again, some command that
# changes a law is riding its arrival again - name it and stamp it; do
# not widen the set.
#
# The witness is printed-not-gated: the classic wall-clock artifact,
# declared not-anchored; its file is the warm-session expectation.
set -uo pipefail
cd "$(dirname "$0")/.."

# The witness expectation and the anchored gate both read the per-config
# digest ledger (registry/digest_ledger.toml; sim/digest_ledger.py).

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
WANT_W="$(uv run python -m sim.digest_ledger expected pair_witness_digest 2>/dev/null || true)"
HAVE_W="$(cat /tmp/opencode/pair_dig_witness.txt)"
if [ -n "$WANT_W" ] && [ "$WANT_W" != "$HAVE_W" ]; then
    echo "[witness] differs from warm-session expectation $WANT_W (informational; not-anchored by design)"
fi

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
    echo "[pair] flights disagree ($A vs $B): host placement moved mid-session;"
    echo "[pair] both must still be known-good below, or this is physics."
fi

# The anchor lives in the per-config digest ledger (registry/digest_ledger.toml,
# verbs in sim/digest_ledger.py): a bare digest that remembers which scenario,
# vehicle and wake-list earned it. First flight of a new config LEARNS through
# the ledger and its journal; moving an anchor is `re-anchor --reason`, never
# an edit here.
if ! WANT="$(uv run python -m sim.digest_ledger expected pair_anchored_digest 2>/dev/null)"; then
    echo "[anchor] no anchor in the ledger - FOUND it on first flight"
    uv run python -m sim.digest_ledger learn pair_anchored_digest \
        --scenario sim/scenarios/chief.toml --vehicle chief --digest "$A" \
        --note "check_pair_digest first flight (A/B frame-pinned)" || exit 1
    WANT="$A"
fi
bad=0
for d in "$A" "$B"; do
    if [ "$d" != "$WANT" ]; then bad=1; fi
done
if [ "$bad" -eq 1 ]; then
    echo "ANCHOR OUTSIDE THE KNOWN-GOOD SET:"
    echo "  flights:  $A  $B"
    echo "  allowed:  $WANT"
    echo '    investigate the cadence; moving the anchor is `re-anchor --reason` - a journaled act.'
    exit 1
fi
echo "[anchor] both digests match the ledger anchor $WANT"

echo "TRUTH PAIR CHECK PASSED"
