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
# "What do I owe?" has two halves: which seats this diff must re-fly, and whether
# the CENSUS itself is overdue. The ladder asks this before it runs the live tier,
# so a tier that holds work back is a visible debt and never a silent lapse.
if [ "${1:-}" = "--debt" ]; then
    # An explicit ref is for a test or an argument; the bench's answer comes from
    # the recorded census receipt.
    DEBT_REF="${2:-$(head -1 state/last_full_sweep 2>/dev/null || true)}"
    if [ -z "$DEBT_REF" ]; then
        echo "OWED: no census on record (state/last_full_sweep is empty): bash scripts/verify.sh --tier census"
        exit 0
    fi
    MOVED="$(git diff --name-only "${DEBT_REF}..HEAD" 2>/dev/null | grep -cE '^(cfs_mission/|cosmos/)' || true)"
    # A firmware move and a weekly beat are not the only things that invalidate an
    # inherited green: so does the RUNNER (sweep, order, grading, restore, which
    # gates the selection admits). This script already knows how to tell a gate-line
    # move from a runner move, so ASK it instead of holding a second, lazier rule -
    # a bench that prints "current" while its own resolver says ALL is a bench that
    # has started grading itself on a story. ${IMPACT_RESOLVER} exists so a test can
    # hand back a verdict this function would otherwise need history to produce.
    # The override is a PATH, never a command line: `"$name args"` hands bash one
    # word to execute, and the first draft of this line asked for a file called
    # "bash scripts/impacted_seats.sh". Same family of mistake as the build check's
    # `$REPO as a name instead of a value`, and it fails the same way - quietly, by
    # leaving the verdict empty, which every caller here reads as "nothing owed".
    if [ -n "${IMPACT_RESOLVER:-}" ]; then
        RESOLVED="$("$IMPACT_RESOLVER" "$DEBT_REF" 2>/dev/null | head -1 || true)"
    else
        RESOLVED="$(bash scripts/impacted_seats.sh "$DEBT_REF" 2>/dev/null | head -1 || true)"
    fi
    RUNNER_MOVED=0
    case "$RESOLVED" in ALL*) RUNNER_MOVED=1 ;; esac
    THEN="$(git show -s --format=%ct "$DEBT_REF" 2>/dev/null || echo 0)"
    AGE=$(( ( $(date +%s) - THEN ) / 86400 ))
    WHY=""
    [ "${MOVED:-0}" -gt 0 ] && WHY="${MOVED} firmware/station file(s) moved since ${DEBT_REF:0:7}; "
    [ "$RUNNER_MOVED" -eq 1 ] && WHY="${WHY}the ladder's own runner moved since ${DEBT_REF:0:7}; "
    [ "$THEN" != "0" ] && [ "$AGE" -ge 7 ] && WHY="${WHY}the last census is ${AGE} d old (the weekly beat is due); "
    if [ -n "$WHY" ]; then
        echo "OWED: ${WHY%; }  ->  bash scripts/verify.sh --census"
    else
        echo "current: the census at ${DEBT_REF:0:7} is ${AGE} d old; nothing global has moved since"
    fi
    exit 0
fi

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

# Global inputs: firmware (the digest moves with these), the station, the yard
# contract and the python world. Any of these voids every green. The ladder is
# NOT in this list: it is split below, because gate-line edits and runner edits
# are not the same claim.
GLOBAL_RE='^(cfs_mission/|cosmos/|scripts/fleet\.sh$|compose.*\.yml$|pyproject\.toml$|uv\.lock$|requirements)'
if grep -qE "$GLOBAL_RE" <<<"$CHANGED"; then
    echo "ALL (a global input moved - firmware digest, station, yard, or the python world):"
    grep -E "$GLOBAL_RE" <<<"$CHANGED" | sed 's/^/    /' | head -6
    exit 0
fi

# The ladder carries two things and they cost differently. Its gate lines name
# exactly the gates that moved (a fold, a re-worded claim); its runner - sweep,
# order, grading, restore - is part of every verdict, so a runner edit voids all
# the greens (scripts/ladder_change.py makes the call, and says what it saw).
# Without this split, no fold could ever land without paying a full census,
# which is the cost this whole rework exists to remove.
LADDER_GATE_NAMES=""
if grep -qx "scripts/verify.sh" <<<"$CHANGED"; then
    LADDER="$(git diff -U0 "${REF}..HEAD" -- scripts/verify.sh | uv run python scripts/ladder_change.py)"
    case "$LADDER" in
        ALL*) echo "ALL ($LADDER)" ;;
        "") echo "ALL (the ladder changed and nothing could be read from its diff)" ;;
        *) LADDER_GATE_NAMES="$LADDER"
           echo "note: ladder gate lines moved - these gates fly because their claim or command moved: $LADDER_GATE_NAMES" >&2 ;;
    esac
fi

# Live registry: name and driver lines, straight from verify.sh.
BOARD="${TMPDIR:-/tmp}/gate_board.$$.tmp"
grep -oE '"live\|[^"]+"' scripts/verify.sh | sed 's/^"live|//; s/"$//' >"$BOARD" || {
    echo "ALL (cannot read the live registry from scripts/verify.sh)"; exit 0
}

SEATS=()
for moved in $LADDER_GATE_NAMES; do SEATS+=("$moved"); done
UNMAPPED=("$CHANGED")
while IFS='|' read -r name claim_driver; do
    [ -n "$name" ] || continue
    driver="$(grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" | head -1)"
    [ -n "$driver" ] || continue
    # what this seat touches: its driver, and one level down - sim modules
    # and scenario manifests the driver names.
    refs="$( { grep -oE 'sim/[a-z0-9_]+\.py|sim/scenarios/[a-z0-9_]+\.toml' "$driver" 2>/dev/null || true
            grep -oE '\bsim\.[a-z0-9_]+' "$driver" 2>/dev/null | sed -E 's|^sim\.|sim/|; s|$|.py|' || true
            grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" 2>/dev/null || true
            # One hop further: a session script composes phases and plant
            # helpers, and a change to what it calls is a change to what the
            # gate flies. One hop, on purpose - an unbounded walk would claim
            # the whole bench for every edit and answer ALL forever.
            for hop in $(grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" 2>/dev/null); do
                [ -f "$hop" ] && grep -oE 'scripts/[a-z0-9_]+\.sh' "$hop" 2>/dev/null || true
            done; } | sort -u )"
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
        scripts/verify.sh|scripts/ladder_change.py) continue ;;
        docs/*|tests/*|state/*|*.md|*.gitignore|scripts/law_ledger.sh|scripts/impacted_seats.sh|scripts/fold_into_phase.sh) continue ;;
    esac
    hit=0
    while IFS='|' read -r name claim_driver; do
        driver="$(grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" | head -1)"
        [ -n "$driver" ] || continue
        refs="$( { grep -oE 'sim/[a-z0-9_]+\.py|sim/scenarios/[a-z0-9_]+\.toml' "$driver" 2>/dev/null || true
            grep -oE '\bsim\.[a-z0-9_]+' "$driver" 2>/dev/null | sed -E 's|^sim\.|sim/|; s|$|.py|' || true
            grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" 2>/dev/null || true
            # One hop further: a session script composes phases and plant
            # helpers, and a change to what it calls is a change to what the
            # gate flies. One hop, on purpose - an unbounded walk would claim
            # the whole bench for every edit and answer ALL forever.
            for hop in $(grep -oE 'scripts/[a-z0-9_]+\.sh' <<<"$claim_driver" 2>/dev/null); do
                [ -f "$hop" ] && grep -oE 'scripts/[a-z0-9_]+\.sh' "$hop" 2>/dev/null || true
            done; } | sort -u )"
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
