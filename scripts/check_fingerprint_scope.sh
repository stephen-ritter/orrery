#!/usr/bin/env bash
# Fingerprint-scope bench: the witness-sensitivity verdict, kept from rotting.
#
# The audit of 2026-12-01 read the "trajectory" digest's real contract: it
# hashes (tick, |omega|) - attitude cadence, not orbit (sim/lockstep.py
# carries the law). This bench grades BOTH edges of that scope with real
# flights, quiet gaps between legs (paired benches want rest, the folklore
# of the same audit):
#
#   baseline     chief.toml, the anchored ceremony pins      -> digest D
#   orbit-plant  chief + 1 m radial (chief_x1m.toml)   -> digest MUST equal D
#   rate-plant   chief + 1e-4 rad/s body x (chief_w1e4) -> digest MUST differ
#
# If the ORBIT plant moves D, position now rides the cadence - a disturbance
# model, a new noise coupling, anything - and every pair-digest bench in the
# yard is silently grading a fingerprint whose prose lies. If the RATE plant
# leaves D unchanged, the cheapest witness in the ladder grades nothing and
# is decoration. Either way this bench, not a comment, is the keeper.
set -uo pipefail
cd "$(dirname "$0")/.."

DIGEST=""
flight() { # $1 = scenario, $2 = label; sets DIGEST
    local log="/tmp/opencode/fingerprint_scope_$2.log"
    if ! SIM_MODULE=sim.forge_scenario \
        SIM_ARGS="--scenario $1" \
        START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
        bash scripts/fly_world.sh >"$log" 2>&1; then
        echo "[$2] FLIGHT FAILED:"
        tail -8 "$log"
        return 1
    fi
    DIGEST="$(grep -oE 'trajectory sha256 [0-9a-f]{64}' "$log" | tail -1 | cut -d' ' -f3)"
    if [ -z "$DIGEST" ]; then
        echo "[$2] printed no digest:"
        tail -8 "$log"
        return 1
    fi
    echo "[$2] digest $DIGEST"
}

bash scripts/fleet.sh down >/dev/null 2>&1 || true
sleep 15

flight sim/scenarios/chief.toml baseline || exit 1
D="$DIGEST"
sleep 10
flight sim/scenarios/chief_x1m.toml orbit-plant || exit 1
if [ "$DIGEST" = "$D" ]; then
    echo "[orbit-plant] UNMOVED at ${D:0:16}... - one metre of orbit does not ride the cadence"
else
    echo "SCOPE MOVED: the +1 m orbit plant changed the digest"
    echo "  baseline: $D"
    echo "  planted:  $DIGEST"
    echo "  position now feeds the cadence - sim/lockstep.py's contract and every"
    echo "  pair-digest bench's claim need re-reading before anything else ships."
    exit 1
fi
sleep 10
flight sim/scenarios/chief_w1e4.toml rate-plant || exit 1
if [ "$DIGEST" != "$D" ]; then
    echo "[rate-plant] moved, as a cadence witness must - the fingerprint grades something real"
else
    echo "FINGERPRINT DEAD: +1e-4 rad/s on body x left the digest unchanged"
    echo "  the digest watches nothing now; the ladder's cheapest witness is gone."
    exit 1
fi
echo "FINGERPRINT SCOPE OK - orbit slips through, rate cannot: (tick, |omega|) as documented"
