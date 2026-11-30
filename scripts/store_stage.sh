#!/usr/bin/env bash
# The recorder's stage belongs to the flight: a craft boots with nothing to sell.
#
# A frame in /cf/img is a claim that THIS craft's eye saw something, and the
# store's inventory (/cf/manifest.txt) is the census that says so. Both live in
# the HOST build tree, which survives every `down`, so a craft that boots into a
# stage someone else filled adopts their frames: the census publishes a ledger of
# files this flight can never have made, the queue spends receipts that were
# never earned here, and a leg that asserts "an empty store lists no files" reads
# someone else's afternoon. Two scars name the cost. 2026-11-27: a fresh snap
# craft booted full, refused its own captures as over-capacity, and published an
# inventory of 512 ghosts. 2026-11-30: the first FULL LADDER woke startup-table's
# "no eye declared" leg on 132 frames two camera benches had recorded - the fence
# existed, and it stood on one of the yard's two doors. `scripts/fleet.sh up` had
# always swept here; a bench that `docker run`s its own craft and flies the world
# on the host venv never passes through `up`.
#
# So the law lives in this file and is spoken by BOTH doors:
#
#   * `cfs_mission/mission/orrery_defs/cpu1/container-start`, immediately before
#     the core starts - the only moment that is early enough. The inventory is a
#     census published at ES boot, so sweeping AFTER the craft is up deletes the
#     proof the census is alive; that is the mistake this file exists to record,
#     made in good faith and caught at rc=1 by the bench it was meant to save.
#   * `scripts/fleet.sh up`, before any craft boots at all, which is also where
#     the operator's named override is translated into something a container can
#     see (below).
#
# THE OVERRIDE. Inheritance is a real thing to test - check_cam_store seeds
# receipts on purpose - so a fresh sweep must be escapable BY NAME, loudly, the
# ORRERY_ALLOW_STALE way: an override nobody sees is a fence nobody trusts.
# FRESH_STORE=0 is the operator's knob and cannot cross a `docker` boundary, so
# the door writes cf/KEEP_STORE holding the SCENARIO STEM it was seeded for, and
# a craft honors that marker only when it names the scenario it is booting for.
# A marker that names something else is stale, and is swept - with the store it
# was shielding - rather than silently protecting bytes a later flight has no
# claim to. `fleet.sh down` clears whatever a crashed bench left behind, beside
# the link-gate flags it already sweeps.
#
# Hand-run:
#   scripts/store_stage.sh sweep [--who NAME] [--scenario <path|stem>] [--stage <dir>]
#   scripts/store_stage.sh status [--stage <dir>]
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE_DEFAULT="$REPO/cfs_mission/mission/build/exe/cpu1/cf"
SWEPT=(img manifest.txt manifest.part)   # the frames and the census that lists them
MARKER=KEEP_STORE                        # the travelling form of FRESH_STORE=0
FRESH_ENV=FRESH_STORE

# Everything else in /cf belongs to the BUILD - startup tables, linked apps,
# tables - and is nobody to delete. A fence that sweeps those is worse than no
# fence, which is why the sweep is a list of names rather than a directory wipe.

die() {
    echo "store_stage: $*" >&2
    exit 1
}

stem_of() { # a scenario path (host or /work) or a bare stem, reduced to the stem
    local raw="${1##*/}"
    printf '%s' "${raw%.toml}"
}

sweep() {
    local who="store_stage" scenario="" stage="$STAGE_DEFAULT"
    while [ $# -gt 0 ]; do
        case "$1" in
            --who) who="$2"; shift 2 ;;
            --scenario) scenario="$2"; shift 2 ;;
            --stage) stage="$2"; shift 2 ;;
            *) die "unknown argument for 'sweep': $1" ;;
        esac
    done

    local want="${!FRESH_ENV:-}"
    case "$want" in
        "" | 0 | 1) ;;
        *) die "$FRESH_ENV must be 1 (wipe, the law) or 0 (named override); got '$want'" ;;
    esac
    [ -d "$stage" ] || return 0 # no build stage: no store anywhere near this boot

    if [ "$want" = "0" ]; then
        # The door's path: keep, and write the marker so the intent survives the
        # boundary between a host shell and a craft that boots in a container.
        # It holds the SCENARIO STEM and nothing else: the craft knows its own
        # scenario as a path (/work/... in a container), and the whole point of
        # the marker is that it can be matched across that boundary.
        local named
        named="$(stem_of "${scenario:-}")"
        [ -e "$stage/$MARKER" ] || printf '%s\n' "${named:-unscoped}" >"$stage/$MARKER"
        echo "[$who] $FRESH_ENV=0: keeping the seeded store stage (inheritance is the thing under test)"
        return 0
    fi

    if [ -e "$stage/$MARKER" ]; then
        local seeded_for seeded_for_show
        seeded_for="$(head -n1 "$stage/$MARKER" 2>/dev/null | tr -d '[:space:]')"
        seeded_for_show="${seeded_for:-unscoped}"
        if [ -n "${scenario:-}" ] && [ "$seeded_for" = "$(stem_of "$scenario")" ]; then
            # Both craft of a fleet must see this, so the marker is NOT consumed
            # here: `fleet.sh down` and the next mismatched boot are what end it.
            echo "[$who] $MARKER names this scenario ($seeded_for_show): keeping the seeded store stage"
            return 0
        fi
        rm -f "$stage/$MARKER"
        echo "[$who] stale $MARKER for '$seeded_for_show': this boot is '${scenario:-unnamed}' -> '$(stem_of "${scenario:-}")', so the store is swept anyway"
    fi

    local removed=() name
    for name in "${SWEPT[@]}"; do
        [ -e "$stage/$name" ] || continue
        removed+=("$name")
        if [ -d "$stage/$name" ]; then
            rm -rf "$stage/$name"
        else
            rm -f "$stage/$name"
        fi
    done
    if [ ${#removed[@]} -gt 0 ]; then
        # the fence says so when it fires: silence here would read as "nothing to do"
        echo "[$who] store stage swept: a fresh craft boots with nothing to sell (${removed[*]})"
    fi
}

status() {
    local stage="$STAGE_DEFAULT"
    while [ $# -gt 0 ]; do
        case "$1" in
            --stage) stage="$2"; shift 2 ;;
            *) die "unknown argument for 'status': $1" ;;
        esac
    done
    [ -d "$stage" ] || {
        echo "no stage at $stage"
        return 0
    }
    local files=0
    if [ -d "$stage/img" ]; then
        files="$(find "$stage/img" -type f | wc -l | tr -d ' ')"
    fi
    printf 'stage=%s files=%s manifest=%s marker=%s\n' \
        "$stage" "$files" \
        "$([ -e "$stage/manifest.txt" ] && echo yes || echo no)" \
        "$([ -e "$stage/$MARKER" ] && head -n1 "$stage/$MARKER" | tr -d '[:space:]' || echo none)"
}

case "${1:-}" in
    sweep) shift; sweep "$@" ;;
    status)
        shift
        status "$@"
        ;;
    *)
        echo "usage: store_stage.sh sweep [--who NAME] [--scenario <path|stem>] [--stage <dir>]" >&2
        echo "       store_stage.sh status [--stage <dir>]" >&2
        exit 2
        ;;
esac
