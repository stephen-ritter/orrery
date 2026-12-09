#!/usr/bin/env bash
# Which live seats does this diff actually owe a flight to?
#
# THE SWEEP REWORK, BRICK ONE (owner ruling, 2026-12-09): a full sweep is
# ~3.3 wall hours, and its reds this week were overwhelmingly the bench
# re-auditing itself. A change to ONE seat's driver cannot break another
# seat's world - so the default must be the computed impact set, and the
# full census only when a GLOBAL input moved or on a trigger beat.
#
# Law of this script, and it is not negotiable: when it cannot account for a
# changed path, it says ALL. Inheriting a green must be a proof, never a
# guess. Seeds are derived from the live registry itself (scripts/verify.sh)
# and one level of driver -> sim-module/scenario references; docs, tests and
# state are offline-tier only and inherit live greens freely.
#
# Usage:
#   scripts/impacted_seats.sh [ref]   # default: first line of state/last_full_sweep
# Exit 0 always; the ANSWER is stdout. "ALL" means: run the full census.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
REF="${1:-$(head -1 state/last_full_sweep 2>/dev/null || true)}"
if [ -z "$REF" ]; then
    echo "ALL (no recorded full-sweep receipt in state/last_full_sweep - trust nothing)"
    exit 0
fi
CHANGED="$(git diff --name-only "${REF}..HEAD" 2>/dev/null || true)"
if [ -z "$CHANGED" ]; then
    echo "NONE - nothing has moved since the recorded sweep ($REF); every green inherits"
    exit 0
fi

# Global inputs: firmware (digest moves with these), station, yard contract,
# the ladder itself, and the python world. Any of these voids every green.
GLOBAL_RE='^(cfs_mission/|cosmos/|scripts/verify\.sh$|scripts/fleet\.sh$|compose.*\.yml$|pyproject\.toml$|uv\.lock$|requirements)'
if grep -qE "$GLOBAL_RE" <<<"$CHANGED"; then
    echo "ALL (a global input moved - firmware digest, station, yard, or the ladder):"
    grep -E "$GLOBAL_RE" <<<"$CHANGED" | sed 's/^/    /' | head -6
    exit 0
fi

# Live registry: name and driver lines, straight from verify.sh.
BOARD="${TMPDIR:-/tmp}/gate_board.$$.tmp"
grep -oE '"live\|[^"]+"' scripts/verify.sh | sed 's/^"live|//; s/"$//' >"$BOARD" || {
    echo "ALL (cannot read the live registry from scripts/verify.sh)"; exit 0
}

SEATS=()
UNMAPPED=("$CHANGED")
while IFS='|' read -r name claim_driver; do
    [ -n "$name" ] || continue
    driver="$(grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" | head -1)"
    [ -n "$driver" ] || continue
    # what this seat touches: its driver, and one level down - sim modules
    # and scenario manifests the driver names.
    refs="$( { grep -oE 'sim/[a-z0-9_]+\.py|sim/scenarios/[a-z0-9_]+\.toml' "$driver" 2>/dev/null || true
            grep -oE '\bsim\.[a-z0-9_]+' "$driver" 2>/dev/null | sed -E 's|^sim\.|sim/|; s|$|.py|' || true
            grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" 2>/dev/null || true; } | sort -u )"
    while read -r path; do
        [ -n "$path" ] || continue
        case "$path" in
            "$driver") SEATS+=("$name"); break ;;
        esac
        for r in $refs; do
            [ "$path" = "$r" ] && { SEATS+=("$name"); break; }
        done
    done <<<"$CHANGED"
done <"$BOARD"

# Anything left unaccounted for (not a seat's file, not offline-only) forces ALL.
LEFT=()
while read -r path; do
    [ -n "$path" ] || continue
    case "$path" in
        docs/*|tests/*|state/*|*.md|scripts/law_ledger.sh|scripts/impacted_seats.sh|scripts/fold_into_phase.sh) continue ;;
    esac
    hit=0
    while IFS='|' read -r name claim_driver; do
        driver="$(grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" | head -1)"
        [ -n "$driver" ] || continue
        refs="$( { grep -oE 'sim/[a-z0-9_]+\.py|sim/scenarios/[a-z0-9_]+\.toml' "$driver" 2>/dev/null || true
            grep -oE '\bsim\.[a-z0-9_]+' "$driver" 2>/dev/null | sed -E 's|^sim\.|sim/|; s|$|.py|' || true
            grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" 2>/dev/null || true; } | sort -u )"
        [ "$path" = "$driver" ] && hit=1
        for r in $refs; do [ "$path" = "$r" ] && hit=1; done
    done <"$BOARD"
    [ "$hit" -eq 0 ] && LEFT+=("$path")
done <<<"$CHANGED"
if [ "${#LEFT[@]}" -gt 0 ]; then
    echo "ALL (paths no seat provably owns - inheriting here would be a guess):"
    printf '    %s\n' "${LEFT[@]}" | head -8
    exit 0
fi

if [ "${#SEATS[@]}" -eq 0 ]; then
    echo "NONE (every changed path is offline-tier: docs, tests, state, ledger tooling)"
else
    printf '%s\n' "${SEATS[@]}" | sort -u | tr '\n' ' '
    echo
fi
rm -f "$BOARD"
