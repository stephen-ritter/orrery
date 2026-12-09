#!/usr/bin/env bash
# The session: one plant, several laws, each law's cost named.
#
# WHY (measured 2026-12-09): two read-only laws graded on a yard that was
# already standing took 25 s total, boot included at 0 s - the same two laws as
# seats cost 144 s and 159 s, because `fleet.sh up` recreates a healthy plant
# every time (66-70 s) and the ladder sweeps only ONCE before the first live
# gate. The boot is the bill, not the physics. This script is the shape that
# stops paying it twice: a session decides ONE plant state, then grades law after
# law against it and reports what each cost.
#
# Freshness is declared per law, not inherited by accident:
#
#   door    FRESH - the count law numbers its own ground session, so it must see
#           an interface nobody has spent. It gets `fleet.sh up`, and it runs
#           FIRST so every later law rides the same boot it created.
#   truth   REUSE - the operator's reader only reads; `yard_ensure` proves the
#           plant (this scenario, every declared vehicle, receipted firmware).
#   screen  REUSE - same, with the station gem-version guard it folded with.
#
# A law added here must declare its freshness in LAWS below, or the session
# refuses to run it: an undeclared law is a claim about the plant nobody has
# thought about, which is the mistake this whole rework exists to stop.
#
# Usage:
#   bash scripts/tour_session.sh                 # every law, in declaration order
#   bash scripts/tour_session.sh --only truth    # one law (a folded gate calls this)
# Exit non-zero if any law failed; every law runs and every verdict prints.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
SCENARIO="sim/scenarios/twin_ops.toml"
INSTANCE="${1:-0}"
[ "${1:-}" = "--only" ] && { LAW_WANT="${2:?--only wants a law name}"; INSTANCE="${3:-0}"; }

# name|freshness|script|what it grades
LAWS=(
    "door|fresh|scripts/phase_door.sh|the count law at the wire: accept iff gcc==vcc+1, refusals named, one resync heals"
    "truth|reuse|scripts/phase_truth.sh|the operator reads the twins' separation on one command, near the plant"
    "screen|reuse|scripts/phase_screen.sh|the station's gem decodes the count book on both birds, and the cure answers"
)

run_law() { # $1 = the LAWS entry
    local name freshness script proves start end rc
    IFS='|' read -r name freshness script proves <<<"$1"
    if [ ! -f "$script" ]; then
        printf '  %-7s %-10s %s\n' "$name" "NO-HOME" "$script is missing: this law has nowhere to be graded"
        return 1
    fi
    case "$freshness" in
        fresh)
            if ! bash scripts/fleet.sh up "$SCENARIO" >"/tmp/opencode/session_boot.log" 2>&1; then
                printf '  %-7s %-10s %s\n' "$name" "NO-PLANT" "a fresh plant could not be raised"
                return 1
            fi
            # This law's fresh boot is the plant every later law in this session
            # rides, so it must carry the receipt: otherwise the next reuse line
            # reports the age of some other raising. (Measured wrong tonight.)
            bash scripts/yard_ensure.sh --receipt "$SCENARIO" | sed 's/^/    /'
            ;;
        reuse)
            if ! bash scripts/yard_ensure.sh "$SCENARIO" | sed 's/^/    /'; then
                printf '  %-7s %-10s %s\n' "$name" "NO-PLANT" "the plant could not be raised or reused"
                return 1
            fi
            ;;
        *)
            printf '  %-7s %-10s %s\n' "$name" "UNDECLARED" "say fresh or reuse: freshness is a claim about the plant"
            return 1
            ;;
    esac
    start="$(date +%s)"
    if bash "$script" "$INSTANCE" >"/tmp/opencode/session_${name}.log" 2>&1; then
        rc=0
    else
        rc=1
    fi
    end="$(date +%s)"
    if [ "$rc" -eq 0 ]; then
        printf '  %-7s %-10s %4s s  %s\n' "$name" "PASS" "$((end - start))" "$proves"
    else
        printf '  %-7s %-10s %4s s  %s (last words below)\n' "$name" "FAIL" "$((end - start))" "$proves"
        grep -vE '^EVS' "/tmp/opencode/session_${name}.log" | tail -3 | sed 's/^/      /' | cut -c1-140
    fi
    return "$rc"
}

FAILED=0
RAN=0
echo "=== session on $SCENARIO (instance $INSTANCE): one plant, laws as declared ==="
for law in "${LAWS[@]}"; do
    IFS='|' read -r name _ rest <<<"$law"
    if [ -n "${LAW_WANT:-}" ] && [ "$name" != "$LAW_WANT" ]; then
        continue
    fi
    RAN=$((RAN + 1))
    run_law "$law" || FAILED=$((FAILED + 1))
done

if [ "$RAN" -eq 0 ]; then
    echo "SESSION REFUSES: '${LAW_WANT:-?}' is not a law of this session - $(
        printf '%s ' "${LAWS[@]%%|*}") are"
    exit 1
fi
if [ "$FAILED" -gt 0 ]; then
    echo "SESSION: $FAILED of $RAN law(s) failed"
    exit 1
fi
echo "SESSION OK: $RAN law(s) graded on one plant"
