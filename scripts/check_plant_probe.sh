#!/usr/bin/env bash
# ONE PLANT, ONE PROBE: the shared bones of the single-probe acceptance runs.
#
# Four seats (clock, modes, burn, fuel) were the same script with different
# nouns. Diffed on 2026-12-09, `check_modes.sh` against `check_burn.sh` differed
# by a scenario, a duration, a log name, a probe module, one extra preflight,
# `stop` versus `rm -f` on strays, and three human sentences. Nothing in any of
# them was a law: the law sits in the probe (sim/clock_probe.py and friends),
# where an offline test can read it. A seat whose whole file is a boot is a seat
# that should be a LINE in the ladder naming its plant and its probe:
#
#   bash scripts/check_plant_probe.sh --name BURN --scenario burn \
#        --duration inf --probe sim.burn_probe
#
# So this file is the plant, and the registry line is the claim. It keeps every
# part of the twins that was load-bearing, each one learned the hard way:
#
#   * firmware.sh check BEFORE the container starts - the yard must fly what
#     this tree built, or the verdict grades a mission nobody wrote;
#   * a quiet sky first, and STOOD DOWN rather than stopped. Measured today with
#     the twins side by side: `check_modes.sh` against a standing yard goes red at
#     268 s with "stuck in stage 'sense'" and eight GS_TCP/16 events, exactly the
#     way this runner did before the default changed - so the requirement is the
#     seat's, not the runner's. The reason is the shared-table trap the camera
#     downlink seat documents: stopping craft containers leaves the per-vehicle
#     tables the yard LANDED, and this bench names its vehicle chief too, so the
#     yard's chief keeps writing the story its own scenario told. `fleet.sh down`
#     removes the yard AND re-lands the union, which is the cure; "none" is kept
#     only for measuring this behavior, never for a gate.
#   * the boot markers are the gate (gs_tcp up, FCS initialised), with an
#     explicit failure pattern so an app that died says so in one line instead
#     of starving a probe that would wait for a packet that never comes;
#   * the scenario is stopped by THIS script when the probe returns - only a
#     sim that died on its own counts as a failure, which is what separates a
#     perpetual plant (`--duration inf`, the bench is the verdict) from a crash;
#   * a plain counter, never a localized SECONDS, in any wait loop;
#   * the mission console tail on the way out, because the craft's own words are
#     the evidence and a bare rc=1 at 2 a.m. is not.
#
# FLEET TRADE: like every bench on the legacy port block, this stops the craft
# containers it finds. Restore the standing yard afterwards with:
#   bash scripts/fleet.sh up sim/scenarios/twin_ops.toml
set -euo pipefail

# --- the claim's shape (what the registry line says, and nothing more) --------
NAME=""                    # names the verdict lines: "BURN RUN FAILED (...)"
SCENARIO=""                # sim/scenarios/<this>.toml
DURATION="90"              # sim-s of world time; "inf" = the bench is the verdict
PROBE=""                   # python module holding the law, e.g. sim.burn_probe
INSTANCE="${INSTANCE:-0}"
QUIET_YARD="all"           # measured 2026-12-09: a live yard steals the story, see below
RELEASE="stop"             # how strays are released: stop (leave them) or rm
TAIL=("FCS ")              # the craft's own words, printed at the end
TAIL_SET_BY_CALLER=0
FAIL_APPS=(GS_TCP FCS BSK_LINK)   # app names whose death at init means the plant never came up
FAIL_APPS_SET_BY_CALLER=0
MARKERS=()                 # boot lines that must appear; default gs_tcp + FCS
ENV_ARGS=()                # -e K=V for the craft container
PROBE_ARGS=()              # passed after --instance to the probe
PACES=("")                 # extra forge_scenario flags, one per leg
LEG_NAMES=()               # one label per --pace, same order (default: leg 1, leg 2, ...)
PACES_SET_BY_CALLER=0
LOCKSTEP_NOTE="LOCKSTEP GATE DEAD (see mission console)"
DRY_RUN=0
SIM_MODULE="${SIM_MODULE:-sim.forge_scenario}"

usage() {
    awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "${BASH_SOURCE[0]}"
    cat <<'EOF'
  --name NAME            verdict prefix, e.g. --name BURN              (required)
  --scenario NAME        sim/scenarios/NAME.toml                       (required)
  --probe MODULE         python module that holds the law              (required)
  --duration N|inf       world seconds (default 90)
  --probe-arg ARG        repeatable; passed to the probe after --instance
  --env K=V              repeatable; extra environment for the craft container
  --marker TEXT          repeatable; boot line required (default gs_tcp + FCS)
  --tail TEXT            repeatable; console pattern to echo at the end
  --pace "FLAGS"         repeatable; one entry per leg, e.g. --pace " --pace"
  --leg-name NAME          repeatable; label for each leg, in --pace order
  --quiet-yard NAME      stood down first (default "all"; a scenario, or "none")
  --release stop|rm      how stray craft containers are released
  --fail-app NAME         repeatable; an app whose init death means the plant never came up
  --lockstep-note TEXT   what a dead barrier means for THIS claim
  --dry-run              print the plan and leave the yard alone
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --name) NAME="${2:?--name wants the verdict prefix}"; shift 2 ;;
        --scenario) SCENARIO="${2:?--scenario wants a scenario name}"; shift 2 ;;
        --probe) PROBE="${2:?--probe wants a python module}"; shift 2 ;;
        --duration) DURATION="${2:?--duration wants seconds or inf}"; shift 2 ;;
        --probe-arg) PROBE_ARGS+=("${2:?--probe-arg wants a value}"); shift 2 ;;
        --env) ENV_ARGS+=("${2:?--env wants K=V}"); shift 2 ;;
        --marker) MARKERS+=("${2:?--marker wants a boot line}"); shift 2 ;;
        --tail)
            [ "$TAIL_SET_BY_CALLER" -eq 0 ] && TAIL=() && TAIL_SET_BY_CALLER=1
            TAIL+=("${2:?--tail wants a console pattern}")
            shift 2
            ;;
        --pace)
            [ "$PACES_SET_BY_CALLER" -eq 0 ] && PACES=() && PACES_SET_BY_CALLER=1
            PACES+=("${2-}")
            shift 2
            ;;
        --leg-name) LEG_NAMES+=("${2:?--leg-name wants a label}"); shift 2 ;;
        --quiet-yard) QUIET_YARD="${2:?--quiet-yard wants a scenario name or all}"; shift 2 ;;
        --release) RELEASE="${2:?--release wants stop or rm}"; shift 2 ;;
        --fail-app)
            [ "$FAIL_APPS_SET_BY_CALLER" -eq 0 ] && FAIL_APPS=() && FAIL_APPS_SET_BY_CALLER=1
            FAIL_APPS+=("${2:?--fail-app wants an app}")
            shift 2
            ;;
        --lockstep-note) LOCKSTEP_NOTE="${2:?--lockstep-note wants a sentence}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "check_plant_probe.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

for want in NAME SCENARIO PROBE; do
    [ -n "${!want}" ] || { echo "check_plant_probe.sh: --$(tr 'A-Z' 'a-z' <<<"$want") is required" >&2; exit 2; }
done
case "$RELEASE" in stop | rm) ;; *) echo "--release wants stop or rm (got '$RELEASE')" >&2; exit 2 ;; esac
[ -f "sim/scenarios/${SCENARIO}.toml" ] || {
    echo "check_plant_probe.sh: no such scenario sim/scenarios/${SCENARIO}.toml" >&2
    exit 2
}
# A probe that is not importable is a red that should arrive now, not after a
# boot. The first leg's client used to be the only check, so a renamed module
# cost a whole plant before it said anything.
uv run python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('${PROBE}') else 1)" || {
    echo "check_plant_probe.sh: '${PROBE}' is not an importable module" >&2
    exit 2
}
FAIL_JOIN="$(IFS='|'; echo "${FAIL_APPS[*]}")"
FAIL_GREP="(${FAIL_JOIN}).*(fail|DEAD)|Could not load file|ES Load Module Error"
[ "${#MARKERS[@]}" -eq 0 ] && MARKERS=("gs_tcp downlink :PLACEHOLDER" "FCS App Initialized")

INSTANCE_OFFSET=$((5050 + 2 * INSTANCE))
MARKERS=("${MARKERS[@]/gs_tcp downlink :PLACEHOLDER/gs_tcp downlink :$INSTANCE_OFFSET uplink :$((INSTANCE_OFFSET + 1))}")
quiet_line="fleet.sh down sim/scenarios/${QUIET_YARD}.toml"
[ "$QUIET_YARD" = none ] && quiet_line="no yard stand-down (stray sweep only)"

if [ "$DRY_RUN" -eq 1 ]; then
    echo "plant probe plan: ${NAME}"
    echo "  scenario   sim/scenarios/${SCENARIO}.toml (${DURATION} sim-s, paced legs: ${#PACES[@]})"
    probe_line="${PROBE} --instance ${INSTANCE}"
    [ "${#PROBE_ARGS[@]}" -gt 0 ] && probe_line="${probe_line} ${PROBE_ARGS[*]}"
    echo "  probe      ${probe_line}"
    env_line="none beyond the ports"
    [ "${#ENV_ARGS[@]}" -gt 0 ] && env_line="${ENV_ARGS[*]}"
    echo "  craft env  ${env_line}"
    echo "  boot on    ${MARKERS[*]}"
    echo "  quiet      ${quiet_line}; strays: ${RELEASE}"
    echo "  console    $(IFS='|'; echo "${TAIL[*]}")"
    exit 0
fi

# --- the plant, exactly as the twins held it -----------------------------------
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
LOG="${LOG:-/tmp/opencode/${NAME,,}_probe_scenario.log}"

case "$QUIET_YARD" in
    all)  bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true ;;
    none) ;;  # this seat trusts the stray sweep alone (the modes seat's habit)
    *) bash "$REPO/scripts/fleet.sh" down "sim/scenarios/${QUIET_YARD}.toml" >/dev/null 2>&1 || true ;;
esac

cd "$REPO"
BEACON=$((5050 + 2 * INSTANCE))
UPLINK=$((BEACON + 1))
SENSOR=$((5580 + 20 * INSTANCE))
LINK_CMD=$((SENSOR + 1))
stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
if [ -n "$stale" ]; then
    if [ "$RELEASE" = rm ]; then
        "$RUNTIME" rm -f $stale >/dev/null
    else
        "$RUNTIME" stop $stale >/dev/null || true
    fi
fi

CONTAINER=""
SIM_PID=""
cleanup() {
    [ -n "$SIM_PID" ] && kill "$SIM_PID" >/dev/null 2>&1 || true
    [ -n "$CONTAINER" ] && "$RUNTIME" stop "$CONTAINER" >/dev/null 2>&1 || true
}
trap cleanup EXIT

ENV_FLAGS=()
for kv in ${ENV_ARGS[@]+"${ENV_ARGS[@]}"}; do ENV_FLAGS+=(-e "$kv"); done
CONTAINER="$("$RUNTIME" run -d --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -e ORRERY_TLM_PORT="$BEACON" -e ORRERY_CMD_PORT="$UPLINK" \
    -e ORRERY_ZMQ_SENSOR_ENDPOINT="tcp://127.0.0.1:$SENSOR" \
    -e ORRERY_ZMQ_CMD_ENDPOINT="tcp://127.0.0.1:$LINK_CMD" \
    ${ENV_FLAGS[@]+"${ENV_FLAGS[@]}"} \
    -v "$REPO:/work" orrery-cfs:dev \
    bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start")"

tail_console() {
    "$RUNTIME" logs "$CONTAINER" 2>&1 | grep -E "$(IFS='|'; echo "${TAIL[*]}")" | tail -12
}

boot_logs() { "$RUNTIME" logs "$CONTAINER" 2>&1 || true; }
markers_seen() {
    local logs="$1" m
    for m in "${MARKERS[@]}"; do grep -q "$m" <<<"$logs" || return 1; done
    return 0
}

echo "--- waiting for boot markers (max ${BOOT_TIMEOUT}s): ${MARKERS[*]} ---"
waited=0
while [ "$waited" -lt "$BOOT_TIMEOUT" ]; do
    logs="$(boot_logs)"
    markers_seen "$logs" && break
    if grep -qE "$FAIL_GREP" <<<"$logs"; then
        echo "${NAME} FAILED (app init error)"
        tail_console
        exit 1
    fi
    sleep 1
    waited=$((waited + 1))
done
logs="$(boot_logs)"
if ! markers_seen "$logs"; then
    echo "${NAME} FAILED (boot markers not seen within ${BOOT_TIMEOUT}s)"
    tail_console
    exit 1
fi

# One leg per pace: a law does not get to choose the pace it holds at, and a
# seat that only ever flies the fleet default never learns the other one.
leg_index=0
for pace in ${PACES[@]+"${PACES[@]}"}; do
    leg="${LEG_NAMES[$leg_index]:-leg $((leg_index + 1))}"
    leg_index=$((leg_index + 1))
    echo "--- basilisk scenario ($leg, ${DURATION} sim-s) ---"
    # shellcheck disable=SC2086  # word splitting of the pace flags is the point
    uv run python -m "$SIM_MODULE" --duration "$DURATION" --zmq $pace \
        --scenario "sim/scenarios/${SCENARIO}.toml" >"$LOG" 2>&1 &
    SIM_PID=$!
    sleep 3

    echo "--- ${NAME} acceptance client ($leg) ---"
    rc=0
    uv run python -m "$PROBE" --instance "$INSTANCE" ${PROBE_ARGS[@]+"${PROBE_ARGS[@]}"} || rc=$?

    sim_rc=0
    sleep 2
    sim_alive=0
    if kill -0 "$SIM_PID" 2>/dev/null; then
        sim_alive=1
        kill "$SIM_PID" 2>/dev/null || true
    fi
    wait "$SIM_PID" 2>/dev/null && sim_rc=0 || sim_rc=$?
    [ "$sim_alive" -eq 1 ] && sim_rc=0
    SIM_PID=""
    echo "--- scenario ($leg, rc=$sim_rc) ---"
    [ "$sim_rc" -eq 2 ] && echo "$LOCKSTEP_NOTE"
    if [ "$rc" -ne 0 ]; then
        echo "--- mission console tail (the craft's own words) ---"
        tail_console
        exit "$rc"
    fi
    [ "$sim_rc" -ne 0 ] && exit "$sim_rc"
done

echo "--- mission console tail (the craft's own words) ---"
tail_console

echo "${NAME} RUN OK"
