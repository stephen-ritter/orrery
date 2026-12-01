#!/usr/bin/env bash
# Truth-wire bench: the operator's reader reads on the FIRST try.
#
# The rung that retired the "10-byte handshake" (audit of 2026-12-01): the
# gateway's broadcast law (framing is total - a slow peer is dropped, never
# desynchronized) and the in-tree reader (sim/truth_client.py) graded over
# the yard's REAL network, not a loopback. The witness is the owner's own
# question: ask for the twins' separation over the truth wire and the
# answer must arrive in one command, near the plant.
#
# twin_ops plants 100 m along the V-bar; the pair drifts at 0.0073 m/s by
# orbital design, so the reading is graded within half a metre of the
# plant - an envelope, not a tolerance on physics: frames are matched by
# identical sim instants, and truth on matched frames is truth exactly.
# The gate is force-linked at boot (the yard's bench idiom): silence would
# otherwise be a horizon story, not a wire story.
set -uo pipefail
cd "$(dirname "$0")/.."

bash scripts/fleet.sh down >/dev/null 2>&1 || true
sleep 15

if ! ORRERY_LINK_GATE=force-link DURATION=900 \
    bash scripts/fleet.sh up sim/scenarios/twin_ops.toml \
    >/tmp/opencode/truth_wire_up.log 2>&1; then
    echo "FLEET UP FAILED:"
    tail -8 /tmp/opencode/truth_wire_up.log
    exit 1
fi
trap 'bash scripts/fleet.sh down sim/scenarios/twin_ops.toml >/dev/null 2>&1 || true' EXIT

# Let the world boot, the handshake close, and truth start streaming.
sleep 20

if ! OUT="$(uv run python -m sim.truth_client \
    --vehicle chief --peer deputy --n 5 --timeout 60 2>&1)"; then
    echo "TRUTH READ FAILED (the refusal should name its suspect):"
    tail -12 <<<"$OUT"
    exit 1
fi
tail -4 <<<"$OUT"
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
echo "TRUTH WIRE OK - one operator command, first try, ${MEDIAN} m median against the 100 m plant"
