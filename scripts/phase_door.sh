#!/usr/bin/env bash
# DOOR PHASE (fold seed, v0) - the command-count law, checked in one pass on a
# yard that is already up. This is the shape the sweep rework folds take:
#
#   the door family's claims (beacon-wrap, clock, cf-put's door leg, and the
#   truth-seat legs that all died the same way tonight) are one law: the craft
#   obeys iff gcc == vcc+1, refuses bare frames and out-of-window writes BY
#   NAME, and GS_TCP_RESYNC re-baselines a fresh ground session. Five seats
#   discovered one defect species this week; the phase states the law once.
#
# v0 orchestrates the EXISTING, proven probes rather than rewriting door logic
# blind - a fold may only delete a seat after the phase catches what the seat
# caught, and borrowed teeth are the honest way to start. It runs against a
# standing yard (fleet up) on one port block; it boots nothing.
#
# When the full grand tour exists, this file becomes one function of it and the
# door seats retire here, their claims already mapped in docs/law_ledger.md.
#
# Usage: scripts/phase_door.sh [instance]   (default 0)
#
# KNOWN v0 CONSTRAINT (measured the first time it was exercised twice): the
# door probe it orchestrates numbers its own gcc sequence and assumes an
# interface no ground session has spent yet. Run twice against one standing
# door and the LAW is fine - it refuses out-of-window writes with exactly the
# right numbers - but the probe reads its own stale sequence as a fault. This
# is the reconnect trap, the same species that closed five seats this week:
# the sanctioned cure is a GS_TCP_RESYNC preamble before the graded writes,
# which the grand tour's session API will own (resync once per phase block).
# Until then: one phase pass per fresh interface (restart the station link, or
# bring the yard up), and a re-run's red is the PHASE talking about itself -
# read for "CMD REJECTED gcc=.. vcc=.. expected .." before blaming the craft.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
INSTANCE="${1:-0}"

# The phase grades a yard, it does not raise one.
if ! docker ps --format '{{.Names}}' | grep -q "orrery-world"; then
    echo "door phase refuses to run: no standing world on instance $INSTANCE"
    echo "(fleet up sim/scenarios/twin_ops.toml first - a phase never boots, that is the point)"
    exit 1
fi

echo "=== door phase: the window, at the wire ==="
# 1) THE LAW AND ITS REFUSALS: tagged accept, bare refusal, resync re-baseline.
uv run python -m sim.command_count --instance "$INSTANCE"

# WHAT v0 DOES NOT absorb, said plainly: beacon-wrap's counted-command leg
# runs on ITS OWN plant (its magnetometer expectations are scenario physics -
# forcing it on another yard grades the yard, not the law, and the phase said a
# wrong thing about its own failure when tried). That claim stays with
# beacon-wrap until the grand tour carries its own bench, where the COSMOS
# write-counter leg lands honestly. v0 absorbs the door LAW itself; the
# ledger at docs/law_ledger.md tracks the rest.
echo "DOOR PHASE OK: window obeyed, refusals named by value, resync re-baselines"
