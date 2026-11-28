#!/usr/bin/env bash
# Scheduled round trip: a time-tagged command executed by the flight, frame-exact.
#
# Same rig as fly_world.sh (paced lockstep, chief operations plant), with
# the closed-loop acceptance replaced by sim/scheduled_flight.py: the ground
# COMPOSES one ATS table (sim/ats_compose) with entries anchored to ABSOLUTE
# sim seconds - a NOOP already in the past (SKIPPED), FCS ENABLE at T=60,
# SET_GAIN at T=95, a well-formed FCS command whose function code means
# nothing (refused by FCS at the fire) - PUTs both images into the craft's
# /cf over CFDP (sim/cf_put, the upload gate's law), then walks CFE_TBL
# LOAD/VALIDATE/ACTIVATE up the bus before SC START_ATS.
# A deliberately malformed table is offered FIRST and must be refused by SC's
# own validator, never activated. Then the beacon proves nothing moved before
# its fire and the two effects kept their 35-second distance.
# The digest is therefore a function of the sim timeline alone - run this
# script twice and the trajectory sha256 must be identical, which is the schedule's
# determinism exit ("schedules make the future reproducible, not racy").
#
# Run it TWICE and compare digests:
#   bash scripts/fly_scheduled.sh 2>&1 | tee /tmp/opencode/scheduled_run1.log
#   bash scripts/fly_scheduled.sh 2>&1 | tee /tmp/opencode/scheduled_run2.log
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The yard must fly what this tree built: refuse a stale mission binary
# before the container starts (scripts/firmware.sh).
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
SIM_DURATION="${SIM_DURATION:-150}"
LOG="${LOG:-/tmp/opencode/scheduled_scenario_forge.log}"

# One vehicle on the legacy port block (same convention as fly_world.sh).
INSTANCE=0
BEACON=$((5050 + 2 * INSTANCE))
UPLINK=$((BEACON + 1))
SENSOR=$((5580 + 20 * INSTANCE))
LINK_CMD=$((SENSOR + 1))
SCENARIO="${SCENARIO:-sim/scenarios/chief.toml}"

cd "$REPO"

stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" stop $stale >/dev/null || true

# A stopping container keeps its bound ports for docker's stop grace - the
# mission's listeners retry, the host sim's bind does not. This sweep also
# takes down an operational fleet (same image, same legacy port block: that
# is an accepted shared-port trade; restore with scripts/fleet.sh up).
# Wait for the ports to actually free before anything binds.
wait_port_free() {
    local port="$1" _
    for _ in $(seq 1 30); do
        timeout 1 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port" 2>/dev/null || return 0
        sleep 1
    done
    echo "port $port still occupied after 30s (another mission holds the block?)" >&2
    return 1
}
wait_port_free "$BEACON"
wait_port_free "$SENSOR"

CONTAINER=""
SIM_PID=""
cleanup() {
    [ -n "$SIM_PID" ] && kill "$SIM_PID" >/dev/null 2>&1 || true
    [ -n "$CONTAINER" ] && "$RUNTIME" stop "$CONTAINER" >/dev/null 2>&1 || true
}
trap cleanup EXIT

CONTAINER="$("$RUNTIME" run -d --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -e ORRERY_TLM_PORT="$BEACON" -e ORRERY_CMD_PORT="$UPLINK" \
    -e ORRERY_ZMQ_SENSOR_ENDPOINT="tcp://127.0.0.1:$SENSOR" \
    -e ORRERY_ZMQ_CMD_ENDPOINT="tcp://127.0.0.1:$LINK_CMD" \
    -v "$REPO:/work" orrery-cfs:dev \
    bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start")"

echo "--- waiting for gs_tcp + fcs + sc (max ${BOOT_TIMEOUT}s) ---"
SECONDS=0
while [ "$SECONDS" -lt "$BOOT_TIMEOUT" ]; do
    LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
    if grep -q "gs_tcp downlink :$BEACON uplink :$UPLINK" <<<"$LOGS" \
        && grep -q "FCS App Initialized" <<<"$LOGS" \
        && grep -q "SC Initialized" <<<"$LOGS"; then
        break
    fi
    if grep -qE "(GS_TCP|FCS|BSK_LINK|SC).*(fail|DEAD)|Could not load file|ES Load Module Error" <<<"$LOGS"; then
        echo "SCHEDULED ROUND TRIP FAILED (app init error)"
        grep -E "GS_TCP|FCS|BSK_LINK|SC|LoadModule|Could not load|EVS Port1.*66/1/ES" <<<"$LOGS" | tail -12
        exit 1
    fi
    sleep 1
done

LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
if ! grep -q "gs_tcp downlink :$BEACON uplink :$UPLINK" <<<"$LOGS" \
    || ! grep -q "SC Initialized" <<<"$LOGS"; then
    echo "SCHEDULED ROUND TRIP FAILED (boot markers not seen within ${BOOT_TIMEOUT}s)"
    grep -E "GS_TCP|FCS|BSK_LINK|SC|Could not load" <<<"$LOGS" | tail -12
    exit 1
fi

echo "--- app console ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 | grep -E "GS_TCP|FCS |BSK_LINK|SC " | head -10

echo "--- basilisk scenario (lockstep, paced, ${SIM_DURATION} sim-s, $SCENARIO) ---"
uv run python -m sim.forge_scenario --duration "$SIM_DURATION" --zmq --pace --scenario "$SCENARIO" \
    >"$LOG" 2>&1 &
SIM_PID=$!
sleep 3  # let the sim bind and pace a couple of ticks before ground connects

echo "--- scheduled-execution ground client ---"
rc=0
uv run python -m sim.scheduled_flight --instance "$INSTANCE" || rc=$?

# On a PASS let the scenario FINISH: the trajectory sha256 is the schedule's
# determinism artifact, and a killed run has none.
sim_rc=0
if kill -0 "$SIM_PID" 2>/dev/null; then
    if [ "$rc" -eq 0 ]; then
        echo "--- schedules proven; pacing the scenario to its finish (digest) ---"
        deadline=$((SECONDS + SIM_DURATION + 30))
        while kill -0 "$SIM_PID" 2>/dev/null && [ "$SECONDS" -lt "$deadline" ]; do sleep 1; done
    else
        kill "$SIM_PID" 2>/dev/null || true
    fi
fi
wait "$SIM_PID" && sim_rc=0 || sim_rc=$?
SIM_PID=""
echo "--- scenario (rc=$sim_rc) ---"
grep -E "link:|trajectory|DETUMBLE" "$LOG" | tail -3
if [ "$sim_rc" -eq 2 ]; then
    echo "LOCKSTEP GATE DEAD: fcs stopped answering frames (see mission console)"
fi
if [ "$rc" -eq 0 ] && [ "$sim_rc" -ne 0 ]; then rc="$sim_rc"; fi

echo "--- mission console tail (SC/TBL/FCS lifecycle) ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 \
    | grep -E "SC |TBL |ATS|scheduled|FCS .*ENABLED|FCS .*DISABLED|control loop" | tail -16

# The wake law, in the craft's own words. bsk_link announces the sequencer wake ONCE, on the
# first frame edge - before any ground client connects - so the beacon never shows it and the
# console is the only place it appears. Worth printing (flight one seated the wake on the
# sensor frame, sc refused it at 8 bytes once a second, and the ATS froze while the beacon
# looked healthy), but NOT worth a gate: runs seven and eight lost this once-per-boot INFO
# line from the console while the schedule itself fired on time, so an EVS word that may not
# survive a busy boot cannot be a pass condition. The durable witness is sc's own ledger on
# the beacon - AtsCmdCtr counts the stored entries it transmitted, which is only possible if
# something is strobing it - and sim/scheduled_flight.py fails the run on that number.
wake_line="$("$RUNTIME" logs "$CONTAINER" 2>&1 | grep "sequencer woken" | tail -1 || true)"
if [ -n "$wake_line" ]; then
    echo "wake law announced at boot: ${wake_line##*BSK_LINK }"
else
    echo "wake not announced on the console this boot (the ATS ledger in the bench is the proof)"
fi

if [ "$rc" -eq 0 ]; then
    grep -E "trajectory" "$LOG" | tail -1
    echo "SCHEDULED ROUND TRIP OK"
else
    echo "SCHEDULED ROUND TRIP FAILED"
fi
exit "$rc"
