#!/usr/bin/env bash
# THE MISSION: raise the one plant, fly it, report. No rule lives in this file.
#
# One satellite, one plant (sim/scenarios/camera_downlink.toml - the widest
# plane the bench has), flown by sim/mission.py, which owns every assertion.
# This script does only what a human would type: make sure the ground station
# is up, raise orrery, check the world really came up, run the mission, and
# put orrery back.
#
#    bash scripts/mission.sh                     fly it, then stand orrery down
#    bash scripts/mission.sh --only "command door"   a subset (debugging)
#    bash scripts/mission.sh --keep-going        leave the plant up afterwards
#
# The orrery is raised through scripts/fleet.sh, not by hand: the scenario's world
# needs its renderer peer, the store stage, and the per-vehicle link gate
# files. A hand-rolled `docker run` + `python -m sim.forge_scenario` produces
# a craft that connects to nothing and reports zero frames - a bench failure
# dressed up as a flight failure.
#
# The world runs UNPACED here (ORRERY_PACE_ARG=""): the mission grades counts,
# digests and files - claims in sim seconds - so it takes no wall-clock
# budget. `--pace` stays a BRAKE for rules that measure the wall clock, and
# compose.yml's default is unchanged, so every other seat flies as it did.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
RUNTIME="${RUNTIME:-docker}"
SCENARIO="sim/scenarios/camera_downlink.toml"
CRAFT="${CRAFT:-orrery-chief}"
BUCKET="${BUCKET:-cosmos-openc3-buckets-1}"
BUCKET_DIR="/data/config/DEFAULT/targets_modified/CFDP/tmp"
SENSOR_PORT=5580
BOOT_TIMEOUT="${BOOT_TIMEOUT:-150}"
OUT="${OUT:-/tmp/opencode/mission}"
ONLY=""
KEEP=0

while [ $# -gt 0 ]; do
    case "$1" in
        --only) ONLY="${2:?--only wants a feature-name fragment list}"; shift 2 ;;
        --keep-going) KEEP=1; shift ;;
        -h|--help) awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "mission.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

mkdir -p "$OUT"

# The physics socket must be free. `pgrep -f forge_scenario` cannot answer this: the
# orrery's own world is a host-visible process too. So the test is the port plus the
# world container's own state - held, while orrery's world is NOT the thing alive.
world_state="$("$RUNTIME" inspect -f '{{.State.Status}}' orrery-world 2>/dev/null || echo none)"
if ss -ltn 2>/dev/null | grep -q ":$SENSOR_PORT " && [ "$world_state" != "running" ]; then
    holder="$(ss -ltnp 2>/dev/null | awk -v p=":$SENSOR_PORT" '$4 ~ p"$" {print $NF}' | head -1)"
    echo "something already holds tcp://*:$SENSOR_PORT (${holder:-unknown}), and the yard's world is not running"
    echo "stop that process first: the yard's world cannot bind the physics socket while it lives"
    exit 1
fi

# A requested file lands in the ground station's folder, so the station is a
# precondition, not a hope: raised here rather than missed at the fourth feature
# with a confusing "no verdict".
if ! "$RUNTIME" exec "$BUCKET" ls "$BUCKET_DIR" >/dev/null 2>&1; then
    echo "=== ground station down: raising it (its folder is where files land) ==="
    bash "$REPO/scripts/cosmos_stack.sh" up >/dev/null 2>&1 || {
        echo "the station would not come up: bash scripts/cosmos_stack.sh"
        exit 1
    }
fi

# The station's CFDP engine numbers transfers in a field whose width is a MIB value; the
# vendor default fits 256 transfers, and past that the craft echoes an id that fits while
# the engine looks up the real one - so every file transfer starts looking like a lost
# file. Read-only check, before any feature asks for a file. (The seat that used to guard
# this is gone; the rule now travels with the thing that flies files.)
bash "$REPO/scripts/cfdp_seq_width.sh" --check || {
    echo "the station's transaction-id field is too narrow for a run: bash scripts/cfdp_seq_width.sh"
    exit 1
}

echo "=== a clean sky: the mission always flies a FRESH plant ==="
# Not politeness: a craft left running by an earlier run carries that run's state
# (an enabled controller, a filled store), and this mission's first chapters read
# exactly that state as their evidence.
bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true

echo "=== raising the yard: $SCENARIO ==="
DURATION=inf ORRERY_PACE_ARG= bash "$REPO/scripts/fleet.sh" up "$SCENARIO" 2>&1 | tail -3

WORLD=orrery-world
cleanup() {
    [ "$KEEP" -eq 1 ] && return 0
    bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "--- the world must be ALIVE, not merely started ---"
waited=0
while [ "$waited" -lt 60 ]; do
    state="$("$RUNTIME" inspect -f '{{.State.Status}}' "$WORLD" 2>/dev/null || echo missing)"
    [ "$state" = "running" ] && { echo "    world running after ${waited}s"; break; }
    sleep 1
    waited=$((waited + 1))
done
if [ "${state:-missing}" != "running" ]; then
    echo "the world is not running (state=${state}); its own words:"
    "$RUNTIME" logs --tail 12 "$WORLD" 2>&1 | cut -c1-120
    exit 1
fi

echo "--- waiting for $CRAFT to boot (max ${BOOT_TIMEOUT}s) ---"
waited=0
while [ "$waited" -lt "$BOOT_TIMEOUT" ]; do
    logs="$("$RUNTIME" logs "$CRAFT" 2>&1 || true)"
    if grep -q "gs_tcp downlink" <<<"$logs" \
        && grep -q "FCS App Initialized" <<<"$logs" && grep -q "CAM App Initialized" <<<"$logs"; then
        echo "    craft up after ${waited}s"
        break
    fi
    if grep -qE "(GS_TCP|FCS|BSK_LINK|CAM).*(fail|DEAD)|Could not load file|ES Load Module Error" <<<"$logs"; then
        echo "the craft failed to boot:"
        grep -E "GS_TCP|FCS|CAM |Could not load" <<<"$logs" | tail -12 | cut -c1-120
        exit 1
    fi
    sleep 1
    waited=$((waited + 1))
done

ARGS=(--container "$CRAFT" --runtime "$RUNTIME" --out "$OUT")
[ -n "$ONLY" ] && ARGS+=(--only "$ONLY")
rc=0
uv run python -m sim.mission "${ARGS[@]}" || rc=$?

# The landing folder is shared with every other seat's transfers: this run's files
# are named with its prefix, so this teardown cannot delete anyone else's evidence.
"$RUNTIME" exec "$BUCKET" sh -c "rm -f $BUCKET_DIR/mission_*" >/dev/null 2>&1 || true
exit "$rc"
