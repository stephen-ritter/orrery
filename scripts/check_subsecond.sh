#!/usr/bin/env bash
# Sub-second fire capability bench: a NON-INTEGER ATS tag fires on its own frame.
#
# The narrow companion to fly_scheduled.sh. That bench proves the whole scheduled
# execution contract at the 1 Hz tick. This one proves exactly one thing the 1 Hz
# tick cannot show: that a tag carrying a FRACTION of a second fires on the frame
# whose timecode reads that fraction, not on the second boundary below it. The
# scenario drops the FSW tick from 1.0 s to 0.1 s (sim/scenarios/subsecond.toml),
# so a 0.3 s offset is exactly three frames and the fire is decidable.
#
# The rig is identical to fly_scheduled.sh (paced lockstep, chief operations
# plant, the upload ladder walked on the craft's own words). The ground client is
# sim/subsecond_flight.py: it COMPOSES one ATS table with an integer control tag
# (FCS ENABLE @ T=20.0) and a non-integer tag (FCS SET_GAIN @ T=20.3), PUTs it
# into the craft's /cf over CFDP, walks CFE_TBL LOAD/VALIDATE/ACTIVATE up the bus
# before SC START_ATS, then watches the beacon. The witness is a SPACING - the
# torque onset (ENABLE) and the gain switch (SET_GAIN) must land exactly three
# frames apart, graded in frames AND in the sensor frames' own SimTimeS (the
# world clock). Whatever wake latency the host adds to one effect it adds to the
# other, so the spacing is the law and the latency cancels - the same cancellation
# the 35-second spacing in fly_scheduled.sh rests on, here at three frames.
#
# WHY THIS IS A SEPARATE SCENARIO AND NOT A KNOB ON chief.toml: the scenario owns
# [simulation.dt] fsw, and every anchored digest (the W3 parity witness included)
# rides that rate. Retuning chief.toml's fsw would re-anchor baselines that have
# nothing to do with the tag law. subsecond.toml changes exactly the one number
# that matters here (fsw 1.0 -> 0.1) and leaves the physics step and the whole
# plant identical, so the only difference from chief.toml is the tick the
# sequencer fires on.
#
# FLEET TRADE (same as every check_*.sh): this script stops ALL running
# orrery-cfs:dev containers to take the legacy port block, because a bench boots
# one vehicle and the operational fleet holds those ports. Restore afterwards
# with:  bash scripts/fleet.sh up
#
# The digest is a function of the sim timeline alone - run this script twice and
# the trajectory sha256 must be identical, which is the schedule's determinism
# exit carried down to the sub-second tick.
#
# Run it TWICE and compare digests:
#   bash scripts/check_subsecond.sh 2>&1 | tee /tmp/opencode/subsecond_run1.log
#   bash scripts/check_subsecond.sh 2>&1 | tee /tmp/opencode/subsecond_run2.log
set -euo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The yard must fly what this tree built: refuse a stale mission binary before the
# container starts (scripts/firmware.sh). The tag law lives in the built sc.so, so
# a stale binary would fly the retired law and the bench would (correctly) fail.
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
# 90 sim-s, sized by the plant's OWN exit law, not just the witness: the witness
# fires at 20.3 s and the grading fallback sits at frame 380 (38 sim-s), but
# forge_scenario also grades convergence (final |omega| < 10% of initial,
# CONVERGENCE_RATIO) and exits 1 on failure - so a window that ends before the
# plant converges fails the bench no matter how clean the fire was. Run 5 proved
# the fire (spacing exactly 3) and measured the rig: 30 damped seconds left
# 32.6% of the initial rate; ENABLE@20 + 70 damped seconds extrapolates to ~7%,
# inside the law with the wheels far from saturation (113 of 628 rad/s at t=50).
# The scheduled bench's proven budget is more generous still (ENABLE@9 + 141 s at
# fsw 1.0). If a fly's measured ratio ever grades above the threshold, the window
# grows to the measurement, named - the window is a function of the plant's
# physics, the same doctrine as the scheduled anchors.
SIM_DURATION="${SIM_DURATION:-90}"
# The client's observation ceiling. A passing run grades and exits the instant the
# ledger settles (~140 s wall at the measured ~0.2x pace); this is generous headroom
# for a host that paces slower than real time at the 0.1 s tick - the cap is an upper
# bound, never a wait, so a healthy run does not pay for it.
CLIENT_DURATION="${CLIENT_DURATION:-450}"
LOG="${LOG:-/tmp/opencode/subsecond_scenario_forge.log}"

# One vehicle on the legacy port block (same convention as fly_scheduled.sh).
INSTANCE=0
BEACON=$((5050 + 2 * INSTANCE))
UPLINK=$((BEACON + 1))
SENSOR=$((5580 + 20 * INSTANCE))
LINK_CMD=$((SENSOR + 1))
SCENARIO="${SCENARIO:-sim/scenarios/subsecond.toml}"

cd "$REPO"

stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" stop $stale >/dev/null || true

# A stopping container keeps its bound ports for docker's stop grace - the mission's
# listeners retry, the host sim's bind does not. This sweep also takes down an
# operational fleet (same image, same legacy port block: an accepted shared-port
# trade; restore with scripts/fleet.sh up). Wait for the ports to actually free
# before anything binds.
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
        echo "SUB-SECOND FIRE BENCH FAILED (app init error)"
        grep -E "GS_TCP|FCS|BSK_LINK|SC|LoadModule|Could not load|EVS Port1.*66/1/ES" <<<"$LOGS" | tail -12
        exit 1
    fi
    sleep 1
done

LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
if ! grep -q "gs_tcp downlink :$BEACON uplink :$UPLINK" <<<"$LOGS" \
    || ! grep -q "SC Initialized" <<<"$LOGS"; then
    echo "SUB-SECOND FIRE BENCH FAILED (boot markers not seen within ${BOOT_TIMEOUT}s)"
    grep -E "GS_TCP|FCS|BSK_LINK|SC|Could not load" <<<"$LOGS" | tail -12
    exit 1
fi

# The tag law this binary was built with, announced once per boot on SC's own EVS
# (EID 139, sent in Init() right after "SC Initialized" - which is already a hard
# gate above). Like the wake law in fly_scheduled.sh, a once-per-boot INFO line is
# worth PRINTING but not worth a pass condition: an EVS word that may not survive a
# busy boot cannot be a gate. The durable witness is the bench's own spacing verdict
# on the beacon - a table that fires with a three-frame spacing is a table the new
# law composed and the new law fired. So: show the law the boot announced, and if it
# is missing, say so without failing (the firmware.sh check above already refused a
# stale binary, and the verdict below is the proof that matters).
tag_law_line="$(grep -E "66/1/SC 139|subsecond fire armed" <<<"$LOGS" | tail -1 || true)"
if [ -n "$tag_law_line" ]; then
    echo "tag law armed at boot: ${tag_law_line##*SC }"
else
    echo "tag-law boot line not on the console this boot (the firmware check + the"
    echo "  spacing verdict below are the proof; this INFO line is not a gate)"
fi

echo "--- app console ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 | grep -E "GS_TCP|FCS |BSK_LINK|SC " | head -10

echo "--- basilisk scenario (lockstep, paced, ${SIM_DURATION} sim-s, fsw 0.1, $SCENARIO) ---"
uv run python -m sim.forge_scenario --duration "$SIM_DURATION" --zmq --pace --scenario "$SCENARIO" \
    >"$LOG" 2>&1 &
SIM_PID=$!
sleep 3  # let the sim bind and pace a couple of ticks before ground connects

echo "--- sub-second fire ground client ---"
rc=0
uv run python -m sim.subsecond_flight --instance "$INSTANCE" --duration "$CLIENT_DURATION" || rc=$?

# On a PASS let the scenario FINISH: the trajectory sha256 is the schedule's
# determinism artifact, and a killed run has none. The deadline is generous because
# at fsw 0.1 the host may pace slower than real time - a lagging sim still owes its
# digest, and cutting it early would hide the very pacing the bench is measuring.
sim_rc=0
if kill -0 "$SIM_PID" 2>/dev/null; then
    if [ "$rc" -eq 0 ]; then
        echo "--- sub-second fire proven; pacing the scenario to its finish (digest) ---"
        deadline=$((SECONDS + 2 * SIM_DURATION + 60))
        while kill -0 "$SIM_PID" 2>/dev/null && [ "$SECONDS" -lt "$deadline" ]; do sleep 1; done
    else
        kill "$SIM_PID" 2>/dev/null || true
    fi
fi
wait "$SIM_PID" && sim_rc=0 || sim_rc=$?
SIM_PID=""
echo "--- scenario (rc=$sim_rc) ---"
grep -E "link:|trajectory|DETUMBLE|ticks =" "$LOG" | tail -4
if [ "$sim_rc" -eq 2 ]; then
    echo "LOCKSTEP GATE DEAD: fcs stopped answering frames (see mission console)"
fi
if [ "$rc" -eq 0 ] && [ "$sim_rc" -ne 0 ]; then rc="$sim_rc"; fi

echo "--- mission console tail (SC/TBL/FCS lifecycle) ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 \
    | grep -E "SC |TBL |ATS|scheduled|FCS .*ENABLED|FCS .*DISABLED|control loop" | tail -16

if [ "$rc" -eq 0 ]; then
    grep -E "trajectory" "$LOG" | tail -1
    echo "SUB-SECOND FIRE BENCH OK"
else
    echo "SUB-SECOND FIRE BENCH FAILED"
fi
exit "$rc"