#!/usr/bin/env bash
# The yard, REUSED when it can be proven to be the same yard.
#
# WHY (measured 2026-12-09, not assumed): `fleet.sh up` on a yard that is
# already flying the right scenario RECREATES the containers - 66 s of boot for
# a plant that was already correct. The ladder sweeps the yard ONCE before the
# first live gate (scripts/verify.sh: SWEPT is a one-time flag), so a family of
# graded laws could share a single boot if a gate could ASK instead of REBUILD.
# Across 44 live seats that habit is roughly 48 minutes of a full sweep, spent
# re-making a yard nobody had broken.
#
# The law of this script: reuse is a PROOF, never a guess. Three facts must all
# hold, and each comes from the RUNNING yard or the tree, never from a
# remembered file:
#
#   1. the yard flies THIS scenario - read off the world container's own
#      ORRERY_SCENARIO, the same source scripts/fleet.sh:running_stem() trusts;
#   2. every vehicle the scenario declares is actually Up, and so is the world
#      (a half-dead plant is a wrong verdict, not a cheap one);
#   3. the firmware the yard booted with is the firmware on disk NOW, compared
#      against a receipt written at boot. No receipt, no reuse: over-flying
#      costs a boot, under-flying is a lie.
#
# A gate whose claim NEEDS a fresh plant - the door probe numbers its own gcc
# sequence and reads a spent ground session as a fault; digest anchors that must
# anchor against nothing; a cold-boot story like `sc-boot` - keeps calling
# `fleet.sh up`. Which freshness a gate declared is visible in its own registry
# command, so the choice is auditable on docs/law_ledger.md.
#
# Usage: bash scripts/yard_ensure.sh [scenario]   (default sim/scenarios/twin_ops.toml)
# One verdict line: "yard reused ..." or "yard booted ...". Exit non-zero only
# when a boot was needed and failed.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
RECEIPT_ONLY=""
if [ "${1:-}" = "--receipt" ]; then RECEIPT_ONLY=1; shift; fi
SCENARIO="${1:-sim/scenarios/twin_ops.toml}"
WANT="$(basename "$SCENARIO" .toml)"
RUNTIME="${RUNTIME:-docker}"
RECEIPT_DIR="${YARD_RECEIPT_DIR:-state}"
RECEIPT="$RECEIPT_DIR/yard_receipt.$WANT"

disk_digest() { bash scripts/firmware.sh check 2>&1 | grep -oE '\b[0-9a-f]{12}\b' | head -1; }

# $1 = why reuse was refused. Sweeps whatever stands (bare `down`, as the ladder
# does - a yard named for another scenario will not answer to this one's name),
# boots, and only THEN writes the receipt: a boot that failed has no proof.
# YARD_ENSURE_DRY_RUN=1 reports the decision without touching the yard, so the
# refusals are testable offline (tests/test_yard_ensure.py) and so an operator
# can ask "would this gate re-boot?" before paying for a sweep.
boot() {
    if [ -n "${YARD_ENSURE_DRY_RUN:-}" ]; then
        echo "would boot: $1"
        return 0
    fi
    echo "yard boot needed: $1"
    if $RUNTIME ps --format '{{.Names}}' | grep -q "orrery-"; then
        bash scripts/fleet.sh down >/dev/null 2>&1 || true
    fi
    if ! bash scripts/fleet.sh up "$SCENARIO"; then
        echo "YARD BOOT FAILED ($1) - a gate that cannot see its plant has no verdict" >&2
        rm -f "$RECEIPT"
        return 1
    fi
    local digest
    digest="$(disk_digest)"
    printf '%s\n%s\n%s\n' "$SCENARIO" "${digest:-none}" "$(date +%s)" >"$RECEIPT"
    echo "yard booted: $SCENARIO, firmware ${digest:-unknown}; receipt $RECEIPT"
}

# REFRESH THE RECEIPT and answer nothing: a gate that raised a fresh plant
# itself (`fleet.sh up`, because its law needs an unspent interface) owes the
# proof record the same boot, or a later reuse line reports an age from some
# other plant's raising. Measured tonight: a fresh-booting door gate was followed
# by a screen gate that said "booted 502 s ago" - the plant was the right one,
# the sentence was not.
if [ -n "$RECEIPT_ONLY" ]; then
    mkdir -p "$RECEIPT_DIR"
    printf '%s\n%s\n%s\n' "$SCENARIO" "$(disk_digest)" "$(date +%s)" >"$RECEIPT"
    echo "receipt refreshed for $SCENARIO (firmware $(disk_digest))"
    exit 0
fi

# 1. Which scenario is this plant flying? The containers answer, not a file.
#    Same two sources scripts/fleet.sh:running_stem() trusts, in the same order:
#    the world's own ORRERY_SCENARIO when it declares one (compose yards), and
#    otherwise any plant container's ORRERY_SCENARIO / gate-file path - measured
#    tonight: this deployment puts ORRERY_SCENARIO on the VEHICLES and nothing on
#    the world, and a predicate that reads only the world says "none" and boots
#    forever. A guess here is worse than a boot, so both sources are read and a
#    disagreement is treated as "not this scenario".
read_flying() { # $1 = container name
    $RUNTIME inspect "$1" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null |
        grep -E '^(ORRERY_SCENARIO|ORRERY_LINK_GATE_FILE)=' | head -1 || true
}
FLYING=""
LINE="$(read_flying orrery-world)"
if [ -n "$LINE" ]; then
    FLYING="$(basename "${LINE#*=}" .toml)"
    case "$FLYING" in link_gate) FLYING="$(basename "$(dirname "$(dirname "${LINE#*=}")")")" ;; esac
fi
if [ -z "$FLYING" ]; then
    for name in $($RUNTIME ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null); do
        LINE="$(read_flying "$name")"
        [ -n "$LINE" ] || continue
        FLYING="$(basename "${LINE#*=}" .toml)"
        case "$FLYING" in
            link_gate) FLYING="$(basename "$(dirname "$(dirname "${LINE#*=}")")")" ;;
            /*) FLYING="$(basename "$FLYING" .toml)" ;;
        esac
        [ -n "$FLYING" ] && break
    done
fi
FLYING="${FLYING:-none}"
if [ "$FLYING" != "$WANT" ]; then
    boot "the yard flies ${FLYING}, this gate needs $WANT"
    exit $?
fi

# 2. Every vehicle the scenario DECLARES is running, world with them. The
#    declared list comes from sim.fleet.scenario_vehicles - the same authority
#    scripts/fleet.sh builds its fleet from, so a half-dead plant cannot pass
#    and a renamed bird cannot be quietly dropped from the count.
DECLARED="$(uv run python -c "
from sim.fleet import scenario_vehicles
print(' '.join(v.name for v in scenario_vehicles('$SCENARIO')))
" 2>&1)" || { boot "the scenario could not be read ($DECLARED)"; exit $?; }
if [ -z "$DECLARED" ]; then
    boot "the scenario declares no spacecraft: there is nothing to grade"
    exit $?
fi
if [ -z "$($RUNTIME ps --filter 'name=orrery-world$' --format '{{.Names}}' 2>/dev/null)" ]; then
    boot "the world is not running; there is no plant to grade"
    exit $?
fi
for vehicle in $DECLARED; do
    if [ -z "$($RUNTIME ps --filter "name=orrery-$vehicle\$" --format '{{.Names}}' 2>/dev/null)" ]; then
        boot "the plant is incomplete: orrery-$vehicle is not running"
        exit $?
    fi
done

# 3. Same firmware as at boot. No receipt means somebody booted without asking,
#    so the honest answer is to boot again and start keeping the proof.
if [ ! -f "$RECEIPT" ]; then
    boot "no boot receipt: reuse must be proven, not assumed"
    exit $?
fi
R_SCENARIO="$(sed -n '1p' "$RECEIPT")"
R_DIGEST="$(sed -n '2p' "$RECEIPT")"
R_SINCE="$(sed -n '3p' "$RECEIPT")"
NOW="$(disk_digest)"
if [ "$R_SCENARIO" != "$SCENARIO" ] || [ -z "$NOW" ] || [ "$R_DIGEST" != "$NOW" ]; then
    boot "the firmware moved (${R_DIGEST:-none} -> ${NOW:-unknown}): a craft is not its yard's old image"
    exit $?
fi

# The plant's age comes from the container that IS the plant, not from the
# receipt: whoever raised it - fleet.sh directly, the ladder's restore, a session
# law with a declared fresh boot - the sentence still tells the truth.
STARTED="$($RUNTIME inspect orrery-world --format '{{.State.StartedAt}}' 2>/dev/null || true)"
AGE="receipt says $(( $(date +%s) - R_SINCE )) s since it was raised"
if [ -n "$STARTED" ]; then
    STAMP="$(sed -E 's/\.[0-9]+//' <<<"$STARTED")"
    SINCE_BOOT="$(date -d "$STAMP" +%s 2>/dev/null || true)"
    [ -n "$SINCE_BOOT" ] && AGE="$(( $(date +%s) - SINCE_BOOT )) s old, by the plant's own clock"
fi
echo "yard reused: $SCENARIO, $(wc -w <<<"$DECLARED") vehicles Up, firmware $NOW, $AGE"
echo "  (a gate needing a fresh plant calls fleet.sh up itself: the door's count law,"
echo "   digest anchors and any cold-boot story are freshness claims, not this one)"
