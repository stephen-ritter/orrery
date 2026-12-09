#!/usr/bin/env bash
# SCREEN PHASE (fold seed, v0) - the operator's half of the count law, graded
# against a yard and station that are already up.
#
# Same fold shape as scripts/phase_door.sh: orchestrate the EXISTING, proven
# probe (sim/gcc_screen_seat.py - the loaded gem decodes every row the screen
# reads, the rows match the standing fleet's packets, the cure that ANSWERS is
# the cure the operator gets), and boot nothing. The offline half of this
# claim (the screen text against the defs) stays where it always was:
# tests/test_cosmos_screens.py, in the offline tier, for free.
#
# One precondition beyond the yard: the station stack must be serving the gem
# this seat grades. The probe fails loudly without it - a phase never grades
# an absent instrument as a pass.
#
# Usage: scripts/phase_screen.sh [instance]   (default 0)
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
INSTANCE="${1:-0}"

if ! docker ps --format '{{.Names}}' | grep -q "orrery-world"; then
    echo "screen phase refuses to run: no standing world on instance $INSTANCE"
    echo "(a phase never boots; the folded gate raises the yard first)"
    exit 1
fi

# Station version gate, MIGRATED VERBATIM from the folded count-screen seat: the
# screens live INSIDE the gem, so a station quietly serving an old load would grade
# a screen that is not installed - green forever. A phase may refuse; it may not
# grade fiction. (Cosmos stack keeps serving what it loaded; this checks what loaded.)
COSMOS_HOME="${COSMOS_HOME:-$HOME/Projects/cosmos}"
run_cli() {  # same fake-TTY dance cosmos_stack.sh uses
    ( cd "$REPO" && script -qc "$COSMOS_HOME/openc3.sh cli $*" /dev/null )
}
WANT="$(sed -n 's/^GEM_VERSION=\(.*\)$/\1/p' "$REPO/scripts/cosmos_stack.sh" | head -1)"
LOADED="$(run_cli list DEFAULT 2>&1 | tr -d '\r' | sed -n 's/^openc3-cosmos-orrery-\(.*\)\.gem.*$/\1/p' | head -1)"
[ -n "$WANT" ] || { echo "no GEM_VERSION in scripts/cosmos_stack.sh - nothing to compare against" >&2; exit 1; }
if [ "$LOADED" != "$WANT" ]; then
    echo "STATION SEAT REFUSES TO FLY: the station runs orrery ${LOADED:-nothing} and this tree builds $WANT." >&2
    echo "    the screens this seat grades are INSIDE that gem, so grading a stale load" >&2
    echo "    would grade a station that is not the one on disk." >&2
    exit 1
fi
echo "[station] orrery $LOADED loaded: the gem this tree built, not a cached one"

echo "=== screen phase: the gem, the rows, the cure ==="
uv run python -m sim.gcc_screen_seat --instance "$INSTANCE"

echo "SCREEN PHASE OK: the operator's screen tells the truth about the door"
