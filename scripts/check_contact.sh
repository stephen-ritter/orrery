#!/usr/bin/env bash
# Contact-door acceptance: the wire obeys the horizon, the bypass obeys the shell.
#
# One flight of sim/scenarios/contact_door.toml - the chief plant whose site
# sits almost under the track, so a complete REAL pass (AOS ~20 s, LOS ~67 s)
# fits inside a 110 s paced flight - plus the scripted dark that follows:
#
#   the dark before AOS    the beacon carries nothing, and a pulled HK is
#                          never answered (during a blackout the uplink IS
#                          the refused thing)
#   real AOS               the wire opens BY ITSELF at the predicted instant,
#                          and an HK pull is answered - uplink at AOS lands
#   real LOS               the wire goes dark at the predicted instant and
#                          stays dark; a second HK pull goes unanswered, and
#                          gs_tcp says REFUSED on the console
#   force-link engages     the shell writes the flag (fleet.sh link-gate,
#                          exactly as an operator), the wire resumes within
#                          a second while every row reads visible=0, the
#                          gateway's own packet signs force=1/source=file,
#                          and an HK pull is answered AGAIN
#   force-link releases    the cut re-forms, and the indicator goes silent
#                          with the wire - absence IS enforce
#
# COMMAND-COUNT C3 rides the SAME flight: every frame this bench writes already
# carries its ground count (GroundClient stamps since C0), so the scripted dark
# is the only place in the yard where the door and the count law meet. The probe
# grades three pairings off the craft's own ledger (GS_TCP_VCC_TLM, which gs_tcp
# publishes every 5 s as well as on request - so the ground reads its account
# BEFORE healing, even out of window): a swallow is not a refusal (the dark's
# frames leave no accepts, no rejects, no resyncs); a RESYNC aimed at a blackout
# re-baselines nothing; and the first frame out of the dark is an ordinary frame,
# which after a dark means out of window - refused, read, and healed with the
# operator's two-step. Receipts come from the ledger's Accepted, never from a
# housekeeping row arriving: orrery_defs/tables/sch_lab_table.c polls FCS_SEND_HK
# onboard every 7.8 s, so that stream flows with the ground silent - the lie this
# bench was built on, caught by the two craft witnesses disagreeing. The flight is
# longer (130 sim-s) because it carries more legs, not because a threshold moved.
#
# SEAT SINCERITY: entry asserts enforce (a flag file left by any earlier run
# FAILS this bench - an inherited bypass must never quietly pass), every
# toggle is fleet.sh's own doing, and the trap removes the flag files this
# bench made. Console evidence (gs_tcp's LINK GATE events) is grepped from
# the mission logs after the flight; "refused" lives there, because a refused
# command makes no sound anywhere else - exactly like the real radio.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
SCENARIO="sim/scenarios/contact_door.toml"
STEM="contact_door"
VEHICLE="chief"
CONTAINER="orrery-bench-contact"
SIM_LOG="${SIM_LOG:-/tmp/opencode/contact_door_sim.log}"
GATEWAY_LOG="${GATEWAY_LOG:-/tmp/opencode/contact_door_truth.log}"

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

echo "--- basilisk door plant (lockstep, paced, 130 sim-s: the count legs need the room) ---"
PYTHONUNBUFFERED=1 uv run python -m sim.forge_scenario --duration 130 --zmq --pace \
    --scenario "$SCENARIO" >"$SIM_LOG" 2>&1 &
SIM_PID=$!
sleep 3

echo "--- contact-door acceptance client (legs scripted on sim time) ---"
rc=0
uv run python -m sim.contact_door_probe --instance 0 --vehicle "$VEHICLE" || rc=$?

echo "--- mission console: the door's own testimony ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 | grep -E "LINK GATE" | tail -12 || true
echo "--- truth gateway log ---"
grep -E "LINK GATE|truth gateway up" "$GATEWAY_LOG" | tail -8 || true

# console evidence: every edge spoke. Counted, not eyeballed.
for PHRASE in "armed: the bus" "OUT OF CONTACT" "IN CONTACT" "refused an uplink" "bypass ENGAGED" "bypass released"; do
    N="$("$RUNTIME" logs "$CONTAINER" 2>&1 | grep -c "LINK GATE.*$PHRASE" || true)"
    if [ "${N:-0}" -ge 1 ]; then
        echo "[console] \"$PHRASE\": $N"
    else
        echo "[console] MISSING \"$PHRASE\" - the door did not speak"
        rc=1
    fi
done

# COMMAND-COUNT C3: the count law's own testimony. The events above say the
# horizon moved; these say the arithmetic spoke - the first stamped frame the
# craft read, the refusal that came out of the dark, and the two heals the
# probe performed (AOS and force-link). The minima are what the probe's legs
# DESIGN, so a missing line names a law that stopped firing, not a bench that
# stopped looking. The words are the craft's format strings, and
# tests/test_gcc_door.py pins each one against gs_tcp.c.
echo "--- mission console: the count law's own words ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 | grep -E "ground command count|CMD REJECTED" | tail -8 || true
for CLAIM in "ground command count: first stamped uplink frame read=1" \
    "CMD REJECTED gcc==1" \
    "ground command count re-baselined: vcc==2"; do
    PHRASE="${CLAIM%=*}"
    WANT="${CLAIM##*=}"
    N="$("$RUNTIME" logs "$CONTAINER" 2>&1 | grep -cF "$PHRASE" || true)"
    if [ "${N:-0}" -ge "$WANT" ]; then
        echo "[console] \"$PHRASE\": $N (wanted >= $WANT)"
    else
        echo "[console] MISSING \"$PHRASE\" (wanted >= $WANT, got ${N:-0}) - the count law did not speak"
        rc=1
    fi
done

grep -E "trajectory" "$SIM_LOG" | tail -1 || true

if [ "$rc" -eq 0 ]; then
    echo "CONTACT RUN OK - the horizon gates the wire, the shell gates the horizon's gate"
else
    echo "CONTACT RUN FAILED"
fi
exit "$rc"
