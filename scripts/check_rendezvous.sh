#!/usr/bin/env bash
# RENDEZVOUS-rung acceptance: climb, phase, and hold the stare.
#
# One Basilisk world flies BOTH vehicles; both mission containers answer
# the lockstep gate; the ground computes the WHOLE mission before its first
# command and then only watches. The client is sim/rendezvous_ats.py: two
# legs on absolute tags fly the chaser from 80 km below to the deputy's
# station, and from the plan's own engage second the world-side gaze law
# (sim/gaze.py) steers the camera boresight onto the deputy's truth state
# and holds it. The verdicts are the client's witnesses - legs, impulse,
# fuel books, eccentricity, the separation band, and the pointing angle
# measured from truth attitude against the truth line of sight.
#
# The bones are check_hohmann's (unpaced: half an orbit of coast will not
# hurry; the bench is the verdict) plus check_viz_record's renderer door:
# the world ALSO records its own flight to a .bin so the owner can replay
# the whole rendezvous in the previous renderer by hand. Playback stays MANUAL by owner
# ruling - this bench grades the bytes, never the player.
#
# Expect the longest row in the sweep: ~3500 sim-seconds of lockstep flight
# is roughly 45 wall-minutes at the yard's pace, plus boot and grading. A
# sweep running this gate should export GATE_TIMEOUT=5400 or the runner
# will time out on physics, not on fault.
#
# The recorder's laws apply verbatim (sim/viz_record.py): a recording world
# NEEDS the renderer on the socket BEFORE it initializes, and only a world
# that CLOSED its file cleanly writes the manifest the grade leg demands -
# so this world runs to a FINITE duration and is waited for, never killed,
# on the path that produces an artifact. A failed flight kills it instead:
# no verdict, no artifact, no pretending.
set -euo pipefail

# Fail fast, not slow: the station's transfer ids ride a field whose width is a MIB value, and a
# counter that outruns it makes every transfer look like the craft lost the file - fourteen seats
# blamed their own airgap that way once. Read-only; it names the cliff before this seat spends
# two minutes walking toward it. (scripts/cfdp_seq_width.sh holds the law.)
bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cfdp_seq_width.sh" --check || exit 1

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-180}"
SCENARIO_REL="sim/scenarios/rendezvous.toml"
SCENARIO="$REPO/$SCENARIO_REL"
PACE="${PACE:-3}"                      # sim-s per wall-s: the ATS arming budget.
                                       # The upload ladder costs ~8 s of WALL
                                       # time and the first tag is at sim t=60,
                                       # so an unpaced world (measured ~10x since
                                       # the link dwell was bounded) arms the plan
                                       # after its own first tag and the leg is
                                       # correctly refused. 3x leaves ~30 s margin
                                       # and still fits WORLD_TIMEOUT with room.
SIM_DURATION="${SIM_DURATION:-3480}"   # t_gaze 3035 + settle 180 + window 240 + margin
WORLD_TIMEOUT="${WORLD_TIMEOUT:-3300}" # wall-clock watchdog; 124 names the renderer
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BIN="logs/viz/check-rendezvous-${STAMP}.bin"
WORK="${WORK:-/tmp/opencode/rendezvous}"
LOG="$WORK/sim.log"
mkdir -p logs/viz "$WORK"
cd "$REPO"

# --- the renderer door, check_viz_record's words: the lock's binary first ----
viz_bin="$(sed -n 's/^binary = "\([^"]*\)".*/\1/p' "$REPO/the renderer pin")"
if [ ! -x "$REPO/$viz_bin" ]; then
    echo "RENDERER ABSENT: $viz_bin is not here - run scripts/the fetch script first" >&2
    exit 1
fi

# --- a quiet yard is the precondition (the shared-table + port law) ----------
FLEET_UP=0
if "$RUNTIME" ps --format '{{.Names}}' 2>/dev/null | grep -qE '^orrery-(world|chief|deputy)$'; then
    FLEET_UP=1
    echo "== quiet gap: fleet down for the rendezvous (twin_ops restored on exit) =="
fi
bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true
stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" rm -f $stale >/dev/null || true
# squat guard AFTER the gap (renderer.sh's law): the world DIALS 5556, and a
# listener already there accepts the dial with a deaf scene and stalls the
# flight in silence.
if ss -tln | grep -qE ':5556([[:space:]]|$)'; then
    echo "SQUATTER: tcp/5556 still listens after the gap (a stray renderer?)" >&2
    exit 1
fi

CONTAINERS=()
SIM_PID=""
SIM_ALIVE=0
cleanup() {
    [ -n "$SIM_PID" ] && [ "$SIM_ALIVE" -eq 1 ] && kill "$SIM_PID" >/dev/null 2>&1 || true
    for c in ${CONTAINERS[@]+"${CONTAINERS[@]}"}; do
        "$RUNTIME" rm -f "$c" >/dev/null 2>&1 || true
    done
    docker compose --profile camera stop camera >/dev/null 2>&1 || true
    if [ "$FLEET_UP" = 1 ]; then
        DURATION=inf bash scripts/fleet.sh up sim/scenarios/twin_ops.toml >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

# --- addressing: sim/fleet.py is the single authority (block INDEX = port) ---
FACTS=()
mapfile -t FACTS < <(uv run python -c "
from sim.fleet import scenario_vehicles
for v in scenario_vehicles('$SCENARIO'):
    p = v.ports
    print(v.name, v.instance, p.beacon, p.uplink, p.sensor, p.link_cmd)
")
[ "${#FACTS[@]}" -eq 2 ] || { echo "RENDEZVOUS: expected 2 vehicles, got ${#FACTS[@]}" >&2; exit 2; }
C_FACT="${FACTS[0]}"
D_FACT="${FACTS[1]}"
read -r C_NAME C_INST _cb _cu _cs _cc <<<"$C_FACT"
read -r D_NAME D_INST _db _du _ds _dc <<<"$D_FACT"

# --- the wake lists are THIS scenario's facts (the table became a deploy-time
#     artifact for exactly the reason benches that skip it keep rediscovering):
#     land both birds' tables from rendezvous.toml onto the union plane -------
uv run python -m codegen.emit_startup --scenario "$SCENARIO" \
    --write cfs_mission/mission/build/exe/cpu1/cf >/dev/null

# --- the gaze engage second comes from the SAME arithmetic the client flies --
ENGAGE="$(uv run python -m sim.rendezvous_ats --print-tag)"
echo "=== the stare engages at t=$ENGAGE - the second the ground plan computed, not this script ==="

# --- the recorder's peer first (law 1: a recording world needs its renderer) -
export ORRERY_REPO="$REPO" ORRERY_UID="$(id -u)" ORRERY_GID="$(id -g)"
docker compose --profile camera up -d camera >/dev/null
sleep 2

echo "=== world: lockstep fleet (${PACE}x, ${SIM_DURATION} sim-s, recorded, gaze chief:deputy:$ENGAGE) ==="
PYTHONUNBUFFERED=1 ORRERY_FIRST_TICK_WAIT_S="${ORRERY_FIRST_TICK_WAIT_S:-150}" \
    timeout "$WORLD_TIMEOUT" uv run python -m sim.forge_scenario \
    --scenario "$SCENARIO" --duration "$SIM_DURATION" --zmq --pace "$PACE" \
    --viz-record "$BIN" --gaze "$C_NAME:$D_NAME:$ENGAGE" >"$LOG" 2>&1 &
SIM_PID=$!
SIM_ALIVE=1

echo "=== waiting for the world's channels (the craft knock, never shout into a void) ==="
waited=0
while [ "$waited" -lt 120 ]; do
    bound=1
    for fact in "${FACTS[@]}"; do
        read -r name instance beacon uplink sensor link_cmd <<<"$fact"
        ss -tln 2>/dev/null | grep -q ":$sensor " || bound=0
    done
    [ "$bound" -eq 1 ] && break
    kill -0 "$SIM_PID" 2>/dev/null || {
        echo "world died before binding channels:"; tail -5 "$LOG" >&2
        grep -q "Traceback" "$LOG" && tail -20 "$LOG" >&2 || true
        exit 1
    }
    sleep 1
    waited=$((waited + 1))
done
[ "$bound" -eq 1 ] || { echo "world channels unbound after 120s"; tail -5 "$LOG" >&2; exit 1; }

# --- both craft, ONE AT A TIME (fleet.sh's exclusive-copy law: the wake-list
#     copy lands in the SHARED cf/ dir seconds into a boot, so the booting
#     order is decided by the boot sentences, never by a race) -----------------
for fact in "${FACTS[@]}"; do
    read -r name instance beacon uplink sensor link_cmd <<<"$fact"
    "$RUNTIME" run -d --name "orrery-$name" --network host \
        --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -e ORRERY_VEHICLE="$name" -e ORRERY_SCENARIO="$SCENARIO_REL" \
        -e ORRERY_TLM_PORT="$beacon" -e ORRERY_CMD_PORT="$uplink" \
        -e ORRERY_ZMQ_SENSOR_ENDPOINT="tcp://127.0.0.1:$sensor" \
        -e ORRERY_ZMQ_CMD_ENDPOINT="tcp://127.0.0.1:$link_cmd" \
        -v "$REPO:/work" orrery-cfs:dev \
        bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start" >/dev/null
    CONTAINERS+=("orrery-$name")
    waited=0
    booted=0
    while [ "$waited" -lt "$BOOT_TIMEOUT" ]; do
        logs="$("$RUNTIME" logs "orrery-$name" 2>&1 || true)"
        if grep -q "startup table: scenario door ($name)" <<<"$logs" &&
            grep -q "gs_tcp downlink :$beacon uplink :$uplink" <<<"$logs" &&
            grep -q "FCS App Initialized" <<<"$logs"; then
            booted=1
            break
        fi
        if grep -qE "(GS_TCP|FCS|BSK_LINK).*(fail|DEAD)|Could not load file|ES Load Module Error" <<<"$logs"; then
            echo "[$name] FAILED (app init error)"
            grep -E "GS_TCP|FCS|BSK_LINK|Could not load" <<<"$logs" | tail -12
            exit 1
        fi
        sleep 1
        waited=$((waited + 1))
    done
    [ "$booted" -eq 1 ] || {
        echo "[$name] boot markers unseen in ${BOOT_TIMEOUT}s (door sentence / gs_tcp / FCS)"
        "$RUNTIME" logs "orrery-$name" 2>&1 | tail -8
        exit 1
    }
    echo "  $name booted on ITS wake list (: beacon $beacon, sensor $sensor)"
done

echo "=== ground client: the whole plan was arithmetic before it was a table ==="
rc=0
uv run python -m sim.rendezvous_ats --instance "$C_INST" --target-instance "$D_INST" || rc=$?
if [ "$rc" -ne 0 ]; then
    # the airgap leg speaks through COSMOS Script Runner; name the cure
    echo "  (if the airgap held: is the station up? bash scripts/cosmos_stack.sh)"
fi

if [ "$rc" -ne 0 ]; then
    # no verdict, no artifact-hunting: kill the world and report the flight
    kill "$SIM_PID" 2>/dev/null || true
    SIM_ALIVE=0
    wait "$SIM_PID" 2>/dev/null || true
    SIM_PID=""
    echo "--- mission console tail (the craft's own words) ---"
    "$RUNTIME" logs "orrery-$C_NAME" 2>&1 | grep -E "FCS |burn" | tail -12
    echo "RENDEZVOUS RUN FAILED"
    exit "$rc"
fi

echo "=== waiting for the world to CLOSE its recording (a killed file has no manifest) ==="
SIM_ALIVE=0
wait "$SIM_PID" && sim_rc=0 || sim_rc=$?
SIM_PID=""
if [ "$sim_rc" -eq 124 ]; then
    echo "WORLD TIMED OUT: a recording world stalls on its render socket - renderer voice:"
    docker logs orrery-camera 2>&1 | tail -5
    echo "RENDEZVOUS RUN FAILED (world rc=124)"
    exit 1
fi
if [ "$sim_rc" -ne 0 ]; then
    echo "world rc=$sim_rc after a PASSED client - the scenario's own verdicts:"
    tail -8 "$LOG"
    echo "RENDEZVOUS RUN FAILED (world rc=$sim_rc)"
    exit "$sim_rc"
fi

echo "=== artifact leg: grade the replay's bytes, not the player ==="
uv run python -m sim.viz_record grade "$BIN" --duration "$SIM_DURATION"

echo "--- mission console tail (the craft's own words) ---"
"$RUNTIME" logs "orrery-$C_NAME" 2>&1 | grep -E "FCS |burn" | tail -8

echo "RENDEZVOUS RUN OK"
echo "  replay (manual, owner's eyes only): the previous renderer file $BIN (+ manifest sidecar)"
