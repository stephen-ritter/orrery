#!/usr/bin/env bash
# Months-scale tag fire: a stored ladder spans MONTHS and fires on its own frame.
#
# The live receipt for TAG-LAW v2 (owner-directed: "weeks to months in terms of
# mission time"). Law v1 capped the ATS tag at 65 535 s (~18.2 h); v2's seconds
# half is a u32 (CFE_TIME's own width), so a 30-day tag is an ordinary citizen
# of the tag space - but a month is a long time to wait for a witness.
#
# The world therefore flies with a CLOCK-ORIGIN knob (--clock-offset): a LABEL
# written onto every timecode the link feeds the craft. Basilisk still
# integrates from zero - every dt unchanged - but the craft's MET, slaved to
# the frame timecode every frame by bsk_link, READS ~30 days from the first
# tick. The knob's honesty is pinned offline (tests/test_tag_law_v2.py): the
# offset enters the clock origin only, never physics; pace runs on elapsed.
#
# The ground client is sim/months_flight.py. It composes ONE table with three
# entries - NOOP at origin+1 (already past: SKIPPED, and the skip voice must
# SPEAK the wide seconds figure), FCS ENABLE at exactly 2 592 000 s (30.0
# days: the fire receipt, due ~100 ticks after world start), and FCS SET_GAIN
# at 2 678 400 s (a month later: must stay stored and silent) - PUTs it into
# /cf over CFDP, walks LOAD/VALIDATE/ACTIVATE on the craft's own words, and
# START_ATS. The receipts, all on the beacon:
#
#   * the near entry FIRES: torque acts on the frame whose label reads 30 days,
#     never before, within a few ticks after (not "months late");
#   * the far entry WAITS: FCS took one command, SC fired one entry, no gain
#     switch ever appears;
#   * SC's NextAtsTime - now a u64 packed tag - reads the near tag whole
#     (1.69e11, far past v1's 32-bit universe) and advances to the far tag
#     (1.75e11) after the fire: the months-scale DECODE witness;
#   * the console's boot law line (EID 139) must say "secs u32": the bench is
#     refusing to grade a binary that flies some other law.
#
# FLEET TRADE (same as every bench on the legacy port block): this script
# stops ALL running orrery-cfs:dev containers. Restore afterwards with:
#   bash scripts/fleet.sh up
set -euo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The yard must fly what this tree built: refuse a stale mission binary
# before the container starts (scripts/firmware.sh). The tag law lives in the
# built sc.so - a stale binary would fly law v1 and MUST fail this bench.
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
# The near tag is origin+100; the bench grades at worst origin+140. Duration is
# ELAPSED world time (the harness adds the origin to the labeled stop line).
SIM_DURATION="${SIM_DURATION:-150}"
CLOCK_OFFSET="${CLOCK_OFFSET:-2591900}"
LOG="${LOG:-/tmp/opencode/months_scenario_forge.log}"

# One vehicle on the legacy port block (same convention as fly_scheduled.sh).
INSTANCE=0
BEACON=$((5050 + 2 * INSTANCE))
UPLINK=$((BEACON + 1))
SENSOR=$((5580 + 20 * INSTANCE))
LINK_CMD=$((SENSOR + 1))
SCENARIO="${SCENARIO:-sim/scenarios/chief.toml}"

cd "$REPO"

stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" stop $stale >/dev/null || true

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
        echo "MONTHS RUN FAILED (app init error)"
        grep -E "GS_TCP|FCS|BSK_LINK|SC|LoadModule|Could not load|EVS Port1.*66/1/ES" <<<"$LOGS" | tail -12
        exit 1
    fi
    sleep 1
done

LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
if ! grep -q "gs_tcp downlink :$BEACON uplink :$UPLINK" <<<"$LOGS" \
    || ! grep -q "SC Initialized" <<<"$LOGS"; then
    echo "MONTHS RUN FAILED (boot markers not seen within ${BOOT_TIMEOUT}s)"
    grep -E "GS_TCP|FCS|BSK_LINK|SC|Could not load" <<<"$LOGS" | tail -12
    exit 1
fi

# The law this binary was built with, spoken once at boot (EID 139). HERE it is
# a pass condition: a container flying v1 (secs u16) could not grade the 30-day
# tag honestly - its composer would refuse the image long before the craft
# misread it, but the bench must never even fly that pairing.
if ! grep -q "ATS tag law: secs u32" <<<"$LOGS"; then
    echo "MONTHS RUN FAILED (boot law line does not name secs u32 - a stale v1 binary?)"
    grep -E "ATS tag law" <<<"$LOGS" | tail -2
    exit 1
fi
echo "law spoken at boot: $(grep 'ATS tag law' <<<"$LOGS" | tail -1 | sed 's/.*SC //' | cut -c1-90)"

echo "--- basilisk scenario (lockstep, paced, ${SIM_DURATION} elapsed sim-s at origin ${CLOCK_OFFSET} s) ---"
uv run python -m sim.forge_scenario --duration "$SIM_DURATION" --zmq --pace --scenario "$SCENARIO" \
    --clock-offset "$CLOCK_OFFSET" >"$LOG" 2>&1 &
SIM_PID=$!
sleep 3  # let the sim bind and pace a couple of ticks before ground connects

if ! grep -q "clock origin: timecodes read from" "$LOG" 2>/dev/null; then
    echo "note: the origin announcement was not in the log yet; the bench grades on the beacon anyway"
fi

echo "--- months-scale ground client ---"
rc=0
uv run python -m sim.months_flight --instance "$INSTANCE" --clock-offset "$CLOCK_OFFSET" || rc=$?

# On a PASS let the scenario FINISH: the trajectory sha256 is this bench's own
# determinism artifact (a new digest, anchored by this first honest flight).
sim_rc=0
if kill -0 "$SIM_PID" 2>/dev/null; then
    if [ "$rc" -eq 0 ]; then
        echo "--- months fire proven; pacing the scenario to its finish (digest) ---"
        deadline=$((SECONDS + SIM_DURATION + 30))
        while kill -0 "$SIM_PID" 2>/dev/null && [ "$SECONDS" -lt "$deadline" ]; do sleep 1; done
    else
        kill "$SIM_PID" 2>/dev/null || true
    fi
fi
wait "$SIM_PID" && sim_rc=0 || sim_rc=$?
SIM_PID=""
echo "--- scenario (rc=$sim_rc) ---"
grep -E "clock origin|link:|trajectory" "$LOG" | tail -3
if [ "$sim_rc" -eq 2 ]; then
    echo "LOCKSTEP GATE DEAD: fcs stopped answering frames (see mission console)"
fi
if [ "$rc" -eq 0 ] && [ "$sim_rc" -ne 0 ]; then rc="$sim_rc"; fi

echo "--- mission console tail (SC/TBL lifecycle) ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 \
    | grep -E "SC |TBL |ATS|scheduled" | tail -16

if [ "$rc" -eq 0 ]; then
    grep -E "trajectory" "$LOG" | tail -1
    echo "MONTHS TAG RUN OK"
else
    echo "MONTHS TAG RUN FAILED"
fi
exit "$rc"
