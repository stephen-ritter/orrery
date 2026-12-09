#!/usr/bin/env bash
# ATS APPEND: a stored ladder is EXTENDED while it runs, and the appended rows fire.
#
# The live receipt for the second door into the future. sim/scheduled_flight
# proved the craft holds a ladder and fires it; this bench proves the ground can
# hand the sequencer MORE work after its first rung has already fired, and that
# the new rows join the queue BY TIME rather than by arrival:
#
#   base ladder (SC.ATS_TBL1)         FCS ENABLE @22, FCS NOOP @180
#   appended segment (SC.APPEND_TBL)  FCS SET_GAIN @150, FCS NOOP @200  (numbered 3, 4)
#
# so the merged queue must read 22, 150(APPENDED), 180, 200(APPENDED). The
# first row sits at 22 s because the upload ladder itself spends ~19 s of sim
# time getting a segment from CFDP to a merge: an append that means to
# overtake a fired row has to arrive after it, or the restart has nothing to skip.
#
# What the yard holds this flight to (all of it on the beacon, in the client
# sim/append_flight.py):
#
#   * the refusal rung FIRST: APPEND_ATS with APPEND_TBL never loaded is refused
#     by name - "Append ATS A error: Append table is empty" (EID 101);
#   * sc COUNTS the activated segment (EID 97: "command count = 2") and then
#     merges it (EID 98: "2 ATS entries appended");
#   * AtpFreeBytes[A] falls by exactly the segment's own byte cost, which the
#     ground computes from the composed rows (AtsSequence.segment_bytes);
#   * SC_HK's NextAtsTime walks the merged queue in TIME order - 150 before 180 -
#     which is the interleave witness that an append merely appended would fail;
#   * merging into an EXECUTING ATP restarts it from NOW, so the already-fired
#     ENABLE is re-marked SKIPPED and the graft's skip voice (EID 140) speaks -
#     while FCS takes exactly four commands, ENABLE among them once: no
#     double-fire through the restart. The voice names the RANGE only, so the bench
#     no longer hopes the row fired first: the append is offered only after a torque
#     frame fits the DEFAULT gains (the loop is shut, so ENABLE was obeyed). Two
#     flights, restart at MET 23.002 vs 22.517, differ by one FCS command with the
#     identical sentence printed - which is how this precondition was found;
#   * the appended SET_GAIN moves the gains no earlier than its own frame 150
#     (the causality floor every fire obeys);
#   * COMMAND-COUNT C4, the rung the count law exists for: the APPEND_ATS the craft
#     just obeyed is replayed on the wire under the count that frame ALREADY CARRIED
#     (what a retransmission is), and the harm that does NOT happen is the grade - the
#     bridge's ledger moves by one lost frame with Accepted and Vcc untouched, sc
#     charges no error and never says "entries appended" twice, AtpFreeBytes stays
#     exactly where the first merge left it, and the four-command / four-fire
#     arithmetic above is what a duplicate that OBEYED would have broken. The next
#     lawful frame (SEND_VCC) must land, so a refusal is a veto and not an outage.
#
# FLEET TRADE (same as every bench on the legacy port block): this script stops
# ALL running orrery-cfs:dev containers. Restore afterwards with:
#   bash scripts/fleet.sh up sim/scenarios/twin_ops.toml
set -euo pipefail

# RUNG is chosen here, not by a wrapper: `bash scripts/fly_append.sh --rung jump`.
# The five ATP laws always shared this rig, and each one's only own file was three
# executable lines - a preflight this rig runs again, then `exec env RUNG=<name>`.
# A gate whose script adds nothing to its command is a gate whose command should
# carry the switch, so the ladder can say which rung it flies. Unknown rungs die
# before the yard is touched. The RUNG environment variable still works for a
# human at 2 a.m. with a shell and a receipt to re-run.
RUNG="${RUNG:-good}"
while [ $# -gt 0 ]; do
    case "$1" in
        --rung)
            RUNG="${2:?--rung wants good, refusals, rollover, jump or drain}"
            case "$RUNG" in
                good | refusals | rollover | jump | drain) ;;
                *)
                    echo "fly_append.sh: no such rung '$RUNG' (good, refusals, rollover," >&2
                    echo "                 jump, drain)" >&2
                    exit 2
                    ;;
            esac
            shift 2
            ;;
        -h|--help) sed -n '2,40p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "fly_append.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The yard must fly what this tree built. The append law is inherited SC, so the
# stamp here guards the pairing this bench grades: a binary whose tag law or skip
# voice differs from this tree's dictionary would grade a different mission.
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
# RUNG=drain asks for a rollover against a DRAINING ladder - the one window where
# the craft cancels the switch in silence - so its world ends past B's last row.
# RUNG=jump re-plans a RUNNING ladder from the ground (JUMP_ATS: resume, stop,
# refuse) and its world ends at the last row's tag plus damping room.
# RUNG=good flies the merge (the last appended row is due at 200, graded at 208);
# RUNG=refusals flies the three doors that say no - sim/append_refusals needs no
# firing at all, so its world is short; RUNG=rollover hands the ATP from ATS A to
# ATS B mid-mission and grades what A leaves behind (its last row is due at 230).
# Duration is ELAPSED world time on the 1 Hz paced grid, no clock origin for any.
case "$RUNG" in
    good) CLIENT="sim.append_flight"; DEFAULT_DURATION=230 ;;
    refusals) CLIENT="sim.append_refusals"; DEFAULT_DURATION=145 ;;
    rollover) CLIENT="sim.append_rollover"; DEFAULT_DURATION=270 ;;
    jump) CLIENT="sim.append_jump"; DEFAULT_DURATION=205 ;;
    drain) CLIENT="sim.switch_drain"; DEFAULT_DURATION=185 ;;
    *) echo "RUNG must be good, refusals, rollover, jump or drain (got '$RUNG')" >&2
        exit 2 ;;
esac
SIM_DURATION="${SIM_DURATION:-$DEFAULT_DURATION}"
LOG="${LOG:-/tmp/opencode/append_scenario_forge.log}"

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
    if grep -qE "(GS_TCP|FCS|BSK_LINK|SC).*(fail|DEAD)|Could not load file|ES Load Mod" <<<"$LOGS"; then
        echo "APPEND RUN FAILED (app init error)"
        grep -E "GS_TCP|FCS|BSK_LINK|SC|LoadModule|Could not load|EVS Port1.*66/1/ES" <<<"$LOGS" | tail -12
        exit 1
    fi
    sleep 1
done

LOGS="$("$RUNTIME" logs "$CONTAINER" 2>&1 || true)"
if ! grep -q "gs_tcp downlink :$BEACON uplink :$UPLINK" <<<"$LOGS" \
    || ! grep -q "SC Initialized" <<<"$LOGS"; then
    echo "APPEND RUN FAILED (boot markers not seen within ${BOOT_TIMEOUT}s)"
    grep -E "GS_TCP|FCS|BSK_LINK|SC|Could not load" <<<"$LOGS" | tail -12
    exit 1
fi

# The tag law this binary speaks: the appended rows ride the SAME 8-byte v2 entry
# header as the base rows, so a v1 binary could not grade this bench at all.
if ! grep -q "ATS tag law: secs u32" <<<"$LOGS"; then
    echo "APPEND RUN FAILED (boot law line does not name secs u32 - a stale v1 binary?)"
    grep -E "ATS tag law" <<<"$LOGS" | tail -2
    exit 1
fi
echo "law spoken at boot: $(grep 'ATS tag law' <<<"$LOGS" | tail -1 | sed 's/.*SC //' | cut -c1-90)"

echo "--- basilisk scenario (lockstep, paced, ${SIM_DURATION} sim-s) ---"
uv run python -m sim.forge_scenario --duration "$SIM_DURATION" --zmq --pace --scenario "$SCENARIO" \
    >"$LOG" 2>&1 &
SIM_PID=$!
sleep 3  # let the sim bind and pace a couple of ticks before ground connects

echo "--- append ground client ($RUNG: $CLIENT) ---"
rc=0
uv run python -m "$CLIENT" --instance "$INSTANCE" || rc=$?

# On a PASS let the scenario FINISH. For RUNG=good the trajectory sha256 is a
# determinism artifact (the fires hang on their tags) and is anchored by two
# identical flights. For RUNG=refusals it is NOT a digest: the control loop is
# enabled from the ground at a connect-dependent moment, so the trajectory moves
# between runs and only the event identities and numbers are the receipts.
sim_rc=0
if kill -0 "$SIM_PID" 2>/dev/null; then
    if [ "$rc" -eq 0 ]; then
        echo "--- append proven; pacing the scenario to its finish (digest) ---"
        deadline=$((SECONDS + SIM_DURATION + 30))
        while kill -0 "$SIM_PID" 2>/dev/null && [ "$SECONDS" -lt "$deadline" ]; do sleep 1; done
    else
        kill "$SIM_PID" 2>/dev/null || true
    fi
fi
wait "$SIM_PID" && sim_rc=0 || sim_rc=$?
SIM_PID=""
echo "--- scenario (rc=$sim_rc) ---"
grep -E "link:|trajectory" "$LOG" | tail -2
if [ "$sim_rc" -eq 2 ]; then
    echo "LOCKSTEP GATE DEAD: fcs stopped answering frames (see mission console)"
fi
if [ "$rc" -eq 0 ] && [ "$sim_rc" -ne 0 ]; then rc="$sim_rc"; fi

echo "--- mission console tail (SC/TBL append lifecycle, and the bridge's count refusal) ---"
"$RUNTIME" logs "$CONTAINER" 2>&1 \
    | grep -E "Append|APPEND|ATS|Update Append|ground command count|CMD REJECTED" | tail -18

if [ "$rc" -eq 0 ]; then
    grep -E "trajectory" "$LOG" | tail -1
    echo "APPEND RUN OK ($RUNG)"
else
    echo "APPEND RUN FAILED"
fi
exit "$rc"
