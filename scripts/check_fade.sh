#!/usr/bin/env bash
# Fade acceptance: the margin's teeth (GROUND-LINK c step 3).
#
# One flight of sim/scenarios/contact_fade.toml - contact_door's exact sky
# with the tie's floor raised to 200 dB, past anything the pass can measure.
# The horizon opens at ~20 s and shuts at ~67 s; every lit row is BELOW
# MARGIN; and both doors - the beacon gate in C and the truth gateway in
# Python - now decide on the world's why-dark. So:
#
#   the never-wired pass   zero rows cross, an HK pull INSIDE contact is
#                          refused by margin (the console says REFUSED with
#                          the word BELOW MARGIN: horizon->margin is dark
#                          to dark, no edge, no cut event - the ordering
#                          law, unchanged)
#   force-link mid-pass    the debug door outranks even this verdict: the
#                          wire resumes and its rows keep speaking
#                          visible=1 / BELOW MARGIN honestly
#   release mid-pass       the margin takes the wire back
#   never IN CONTACT       the strongest claim: the mission's own log must
#                          NOT contain a single IN CONTACT - the door that
#                          learned dB never once called this pass usable
#
# Plant liveness is a LAW here (the corpse-run debt, written where it
# bites): the fade probe aborts, loudly, if the source stops advancing.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
SCENARIO="sim/scenarios/contact_fade.toml"
STEM="contact_fade"
VEHICLE="chief"
CONTAINER="orrery-bench-fade"
SIM_LOG="${SIM_LOG:-/tmp/opencode/contact_fade_sim.log}"
GATEWAY_LOG="${GATEWAY_LOG:-/tmp/opencode/contact_fade_truth.log}"

# --- entry state: enforce means ENFORCE -------------------------------------
FLAG="$REPO/state/plants/$STEM/$VEHICLE/link_gate"
if [ -f "$FLAG" ]; then
    echo "GROUND ACCESS SEAT REFUSES TO FLY: an inherited bypass is in place:"
    sed 's/^/    /' "$FLAG"
    echo "    (fleet.sh down sweeps flag files; the seat asserts entry state)"
    exit 1
fi
if [ -n "${ORRERY_LINK_GATE:-}" ]; then
    echo "GROUND ACCESS SEAT REFUSES TO FLY: ORRERY_LINK_GATE=${ORRERY_LINK_GATE} in the entry env"
    exit 1
fi

SIM_PID="" GATEWAY_PID=""
cleanup() {
    [ -n "$SIM_PID" ] && kill "$SIM_PID" >/dev/null 2>&1 || true
    [ -n "$GATEWAY_PID" ] && kill "$GATEWAY_PID" >/dev/null 2>&1 || true
    [ -n "$CONTAINER" ] && "$RUNTIME" rm -f "$CONTAINER" >/dev/null 2>&1 || true
    rm -f "$FLAG" 2>/dev/null || true  # the bench never leaves a bypass behind
}
trap cleanup EXIT

# A quiet yard is a precondition (check_fuel's law): this bench's world binds
# the classic port block and its plant the classic beacon/uplink pair, so a
# standing fleet kills it at bind time. fleet down is idempotent.
bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true
stale="$("$RUNTIME" ps -q --filter name="$CONTAINER" || true)"
[ -n "$stale" ] && "$RUNTIME" rm -f "$stale" >/dev/null || true
stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" rm -f $stale >/dev/null || true

echo "--- mission (contact gate armed by verdict, flag file planted at $FLAG) ---"
"$RUNTIME" run -d --name "$CONTAINER" --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -e ORRERY_TLM_PORT=5050 -e ORRERY_CMD_PORT=5051 \
    -e ORRERY_ZMQ_SENSOR_ENDPOINT=tcp://127.0.0.1:5580 \
    -e ORRERY_ZMQ_CMD_ENDPOINT=tcp://127.0.0.1:5581 \
    -e ORRERY_LINK_GATE_FILE="/work/state/plants/$STEM/$VEHICLE/link_gate" \
    -v "$REPO:/work" orrery-cfs:dev \
    bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start" >/dev/null

SECONDS=0
while [ "$SECONDS" -lt "$BOOT_TIMEOUT" ]; do
    LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
    if grep -q "gs_tcp downlink :5050" <<<"$LOGS" && grep -q "FCS App Initialized" <<<"$LOGS"; then
        break
    fi
    if grep -qE "(GS_TCP|FCS|BSK_LINK).*(fail|DEAD)|Could not load file|ES Load Module Error" <<<"$LOGS"; then
        echo "CONTACT RUN FAILED (app init error)"; grep -E "EVS Port1" <<<"$LOGS" | tail -8; exit 1
    fi
    sleep 1
done
LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
if ! grep -q "LINK GATE boot: enforce; flag /work/state" <<<"$LOGS"; then
    echo "the door must boot enforce with the flag path planted - the gate event said:"
    grep -E "LINK GATE boot|gs_tcp downlink" <<<"$LOGS" | tail -2; exit 1
fi

echo "--- truth gateway (the same door on the truth stream) ---"
ORRERY_LINK_GATE_FILE="$FLAG" uv run python -m sim.truth_gateway --instance 0 --name chief \
    >"$GATEWAY_LOG" 2>&1 &
GATEWAY_PID=$!

echo "--- basilisk door plant (lockstep, paced, 110 sim-s) ---"
PYTHONUNBUFFERED=1 uv run python -m sim.forge_scenario --duration 110 --zmq --pace \
    --scenario "$SCENARIO" >"$SIM_LOG" 2>&1 &
SIM_PID=$!
sleep 3

echo "--- fade acceptance client (the margin's teeth) ---"
rc=0
uv run python -m sim.contact_fade_probe --instance 0 --vehicle "$VEHICLE" || rc=$?

echo "--- mission console: the door's own testimony ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 | grep -E "LINK GATE" | tail -12 || true
echo "--- truth gateway log ---"
grep -E "LINK GATE|truth gateway up" "$GATEWAY_LOG" | tail -8 || true

# console evidence: every edge spoke. Counted, not eyeballed.
for PHRASE in "armed: the bus" "OUT OF CONTACT" "refused an uplink" "BELOW MARGIN" "bypass ENGAGED" "bypass released"; do
    N="$("$RUNTIME" logs "$CONTAINER" 2>&1 | grep -c "LINK GATE.*$PHRASE" || true)"
    if [ "${N:-0}" -ge 1 ]; then
        echo "[console] \"$PHRASE\": $N"
    else
        echo "[console] MISSING \"$PHRASE\" - the door did not speak"
        rc=1
    fi
done

# The strongest claim is an ABSENCE: a door that decides on the why-dark
# must never once call an unreachable-floor pass usable. One IN CONTACT
# in this log is the predicate lying.
N="$("$RUNTIME" logs "$CONTAINER" 2>&1 | grep -c "LINK GATE IN CONTACT" || true)"
if [ "${N:-0}" -eq 0 ]; then
    echo "[console] never said IN CONTACT: the margin held the door the whole pass"
else
    echo "[console] the door said IN CONTACT $N time(s) - a margin-deciding door must not"
    rc=1
fi

grep -E "trajectory" "$SIM_LOG" | tail -1 || true

if [ "$rc" -eq 0 ]; then
    echo "FADE RUN OK - the horizon said yes, the margin said no, the wire obeyed the margin"
else
    echo "FADE RUN FAILED"
fi
exit "$rc"
