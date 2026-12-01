#!/usr/bin/env bash
# Twin fleet round trip: ONE Basilisk world, N mission containers.
#
# The scenario file IS the fleet: every [[spacecraft]] block gets a container
# (named for the vehicle) on its derived port block, and the world steps only
# when EVERY container acks - so one dead mission must surface as a named
# LOCKSTEP STALL (sim rc=2), never as silent coasting.
#
#   scripts/fly_fleet.sh [scenario.toml]     default: sim/scenarios/twin_ops.toml
#
# Per vehicle the closed loop is the same acceptance the single vehicle flies (sense -> ENABLE ->
# exact-law frame-matched torque -> echo proof -> retune), driven SEQUENTIALLY:
# while vehicle A is tested the others sit in sense mode answering zero torque,
# which is exactly what the shared check tolerates. The sim runs to its finish
# so the per-vehicle trajectory digests (the determinism artifact) are printed.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The yard must fly what this tree built: refuse a stale mission binary
# before the container starts (scripts/firmware.sh).
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
# A quiet yard is a precondition (the doctrine the digest gates learned the
# expensive way): this bench's world binds the classic host port block, and a
# standing fleet's world holds it; the error message below used to SUGGEST a
# sweep, which is folklore. fleet down IS the sweep - containers out, union
# wake list re-landed; idempotent, seconds on a quiet tree.
bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true
stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" rm -f $stale >/dev/null || true
BOOT_TIMEOUT="${BOOT_TIMEOUT:-120}"
LOG_DIR="${LOG_DIR:-/tmp/opencode}"

cd "$REPO"
SCENARIO="${1:-sim/scenarios/twin_ops.toml}"

# The stage sequence advances on TELEMETRY COUNTS, so its ENABLE/SET_GAIN
# frames repeat only if the client's whole run is frame-anchored: every
# vehicle passes --start-frame, and BOTH law-changing commands ride that
# ABSOLUTE frame on the wire - ENABLE goes up as a stamped FCS_SET_AUTHORITY
# one frame early (authority enters on the stamped wake; a late or refused
# entry FAILS the flight), SET_GAIN carries its own ApplyFrame stamp - so
# the entire count-driven sequence is pinned to the same frames every flight
# regardless of when the bytes land. An anchor the client cannot reach in
# time is a hard failure inside the client.
#
# Amendment (2026-11-22) - vehicle 0 is anchored too, and the old
# "chief's digest is the classic-cadence artifact and stays so" stance is
# retired BY MEASUREMENT: with the plant receiver aboard and the host busy
# right after a restart, chief's ENABLE landed on a different sim frame and
# the digest silently moved (01c03187... -> 46a773d...); three quiet flights
# brought the old number back exactly. A wall-clock ENABLE is stable by
# luck, not construction - the same disease the deputy caught, so the
# same cure. Anchors now step by START_EVERY per vehicle so each client
# joins BEFORE its own frame (they run sequentially).
#
# Amendment (2026-11-29) - the beacon-watch itself was still arrival-timed
# physics: "hold until the beacon SHOWS frame N" let the FCS enter authority
# on whichever pipe wake ran first, the coin the SET_GAIN hunt had just
# named. ENABLE now rides the wire as a stamped FCS_SET_AUTHORITY, so this
# script's --start-frame is no longer a watching instruction but a stamp.
FIRST_START=60
START_EVERY=70
# Factory face (FIRMWARE-FACTORY step 1b): ORRERY_FACTORY=1 flies every
# craft on ITS OWN build plane - each container mounts mission/build-<vehicle>
# over the build path and boots ITS OWN vehicle table (the per-plane copy
# law makes even parallel boots race-free, each plane holds only its bird's
# table). The digest verdicts grade the ledger exactly as the union face
# does: a heterogeneous fleet flying heterogeneous binaries must print the
# same physics, or the factory just moved the world and must answer for it.
FACTORY="${ORRERY_FACTORY:-0}"

# The doctrine - the anchor alone was half the story: the closed-loop client's
# SET_GAIN used to ride the arrival of the 7.8 s FCS_HK poll (a wall-clock
# cadence), which left ONE act to chance and made the deputy baseline
# bistable (85241e3a... / d5c2dbb6..., 50/50). Every vehicle therefore
# sends SET_GAIN at GAIN_AFTER sim frames past its own ENABLE anchor
# (--gain-frame, the single-vehicle cure). That frame now RIDES THE PACKET as
# its ApplyFrame stamp: the craft enters the gain on that sensor frame no
# matter when the bytes landed, so the anchor is the physics frame itself, not
# merely the frame the command happened to reach. The env override exists for
# ONE sanctioned use: shifting the anchor deliberately to identify a digest
# attractor (a shift that reproduces a "moved" digest names the act that
# moved). The default is the law; an overridden flight is an experiment,
# never a gate.
GAIN_AFTER="${GAIN_AFTER:-7}"

# Derived fleet: index = instance = port block, name = container suffix.
mapfile -t FACTS < <(uv run python -c "
from sim.fleet import scenario_vehicles
for v in scenario_vehicles('$SCENARIO'):
    p = v.ports
    print(v.name, v.instance, p.beacon, p.uplink, p.sensor, p.link_cmd)
")
if [ "${#FACTS[@]}" -lt 2 ]; then
    echo "fly_fleet: $SCENARIO needs >= 2 [[spacecraft]] blocks (single-vehicle flies via fly_world.sh)" >&2
    exit 2
fi

# Anchor plan: vehicle i anchors ENABLE at frame FIRST_START +
# START_EVERY*i (sequential clients join well before their own frame).
# That sequence needs ~60 sim-s past its anchor, so the world must
# outlive the last one.
LAST_INDEX=$((${#FACTS[@]} - 1))
LAST_START=$((FIRST_START + START_EVERY * LAST_INDEX))
NEED_DURATION=$((LAST_START + 90))
SIM_DURATION="${SIM_DURATION:-$((LAST_START + 120))}"
if [ "$SIM_DURATION" -lt "$NEED_DURATION" ]; then
    echo "fly_fleet: SIM_DURATION=$SIM_DURATION ends before the last anchored sequence finishes (${NEED_DURATION}s)" >&2
    exit 2
fi

CONTAINERS=()
SIM_PID=""
if [ "$FACTORY" = 1 ]; then
    # every plane is landed, present, and stamped BEFORE anything boots:
    # a factory fly that found a missing plane mid-ceremony would be the
    # worst kind of red - half a fleet on planes, half on the union.
    for fact in "${FACTS[@]}"; do
        name="${fact%% *}"
        uv run python -m codegen.emit_applist --scenario "$SCENARIO" --vehicle "$name" || exit 1
        uv run python -m codegen.emit_startup --scenario "$SCENARIO" --vehicle "$name" \
            --write "cfs_mission/mission/build-$name/exe/cpu1/cf" || exit 1
        bash scripts/store_stage.sh sweep --who "fly_fleet factory ($name)" \
            --scenario "$SCENARIO" \
            --stage "cfs_mission/mission/build-$name/exe/cpu1/cf" || exit 1
        if [ ! -x "cfs_mission/mission/build-$name/exe/cpu1/container-start" ]; then
            echo "fly_fleet: no plane for $name - build it first:" \
                 "ORRERY_VEHICLE=$name scripts/mission_build.sh all" >&2
            exit 1
        fi
        ORRERY_VEHICLE="$name" bash "$REPO/scripts/firmware.sh" check || exit 1
    done
    echo "--- factory face: ${#FACTS[@]} planes, per-bird fragments, tables and stamps ---"
fi
cleanup() {
    [ -n "$SIM_PID" ] && kill "$SIM_PID" >/dev/null 2>&1 || true
    for name in "${CONTAINERS[@]:-}"; do
        [ -n "$name" ] || continue
        # The console IS the flight evidence (FIT verdicts, EVS lines): archive
        # before the stop erases it, the same way the sim log is kept.
        "$RUNTIME" logs "$name" >"$LOG_DIR/${name#orrery-}_console.log" 2>&1 || true
        "$RUNTIME" stop "$name" >/dev/null 2>&1 || true
    done
}
trap cleanup EXIT

echo "--- fleet from $SCENARIO: ${#FACTS[@]} vehicles, one shared world ---"
for fact in "${FACTS[@]}"; do
    read -r name instance beacon uplink sensor link_cmd <<<"$fact"
    echo "--- [$name] instance $instance: beacon :$beacon uplink :$uplink link :$sensor/$link_cmd ---"
    "$RUNTIME" rm -f "orrery-$name" >/dev/null 2>&1 || true
    PLANE_ARGS=()
    if [ "$FACTORY" = 1 ]; then
        # its plane at its path, and its vehicle name so container-start
        # lands ITS table - each plane holds only this bird's facts, so
        # even these parallel boots share no file to race over
        PLANE_ARGS=(-e "ORRERY_VEHICLE=$name"
            -v "$REPO/cfs_mission/mission/build-$name:/work/cfs_mission/mission/build")
    fi
    "$RUNTIME" run -d --name "orrery-$name" --network host \
        --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -e ORRERY_TLM_PORT="$beacon" -e ORRERY_CMD_PORT="$uplink" \
        -e ORRERY_ZMQ_SENSOR_ENDPOINT="tcp://127.0.0.1:$sensor" \
        -e ORRERY_ZMQ_CMD_ENDPOINT="tcp://127.0.0.1:$link_cmd" \
        "${PLANE_ARGS[@]}" \
        -v "$REPO:/work" orrery-cfs:dev \
        bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start" >/dev/null
    CONTAINERS+=("orrery-$name")
done

# Every container must boot before the world starts: a missing one would look
# like a check stall three ticks in, and the operator deserves the named truth.
for fact in "${FACTS[@]}"; do
    read -r name instance beacon uplink sensor link_cmd <<<"$fact"
    SECONDS=0
    booted=0
    while [ "$SECONDS" -lt "$BOOT_TIMEOUT" ]; do
        LOGS="$("$RUNTIME" logs "orrery-$name" 2>&1 || true)"
        if grep -q "gs_tcp downlink :$beacon uplink :$uplink" <<<"$LOGS" &&
            grep -q "FCS App Initialized" <<<"$LOGS" &&
            { [ "$FACTORY" != 1 ] ||
                grep -q "startup table: scenario door" <<<"$LOGS"; }; then
            booted=1
            break
        fi
        if grep -qE "(GS_TCP|FCS|BSK_LINK).*(fail|DEAD)|Could not load file|ES Load Module Error" <<<"$LOGS"; then
            echo "TWIN ROUND TRIP FAILED ([$name] app init error)"
            grep -E "GS_TCP|FCS|BSK_LINK|LoadModule|Could not load" <<<"$LOGS" | tail -8
            exit 1
        fi
        sleep 1
    done
    if [ "$booted" -ne 1 ]; then
        echo "TWIN ROUND TRIP FAILED ([$name] boot markers not seen within ${BOOT_TIMEOUT}s)"
        exit 1
    fi
    echo "[$name] mission up"
done

LOG="$LOG_DIR/twin_sim.log"

# The rendered eye (CAM): a [[camera]] scenario stages its pinned the previous renderer as
# a named container, swept by the cleanup loop - the full choreography law
# (patient direct exec, squat guard, the renderer pin check) lives in
# scripts/renderer.sh.
if grep -qE '^[[:space:]]*\[\[camera\]\]' "$SCENARIO" 2>/dev/null; then
    RUNTIME="$RUNTIME" bash "$REPO/scripts/renderer.sh" stage "$SCENARIO" orrery-camera-viz
    CONTAINERS+=("orrery-camera-viz")
fi

echo "--- basilisk fleet sim (lockstep, paced, ${SIM_DURATION} sim-s) ---"
# unbuffered: a SWIG-side abort loses a block-buffered log, and an empty
# log turns every failure into an autopsy with no body
PYTHONUNBUFFERED=1 \
    uv run python -m sim.forge_scenario --scenario "$SCENARIO" --duration "$SIM_DURATION" \
    --zmq --pace >"$LOG" 2>&1 &
SIM_PID=$!
sleep 3
# a standing fleet holds the link block: the host sim dies silently while
# the missions (CONNECT clients) boot happy and measure their own starvation
if ! kill -0 "$SIM_PID" 2>/dev/null; then
    echo "world died at startup: a host link port is already taken?" >&2
    echo "  (sweep the yard: scripts/fleet.sh down) last lines:" >&2
    tail -3 "$LOG" >&2 || true
    # a scenario with the rendered eye has one more suspect: the renderer
    # container itself. Its tail names the cause (missing lib, bad args)
    # instead of leaving the operator to guess why the sim stopped waiting.
    if "$RUNTIME" inspect orrery-camera-viz >/dev/null 2>&1; then
        echo "  renderer (orrery-camera-viz) last lines:" >&2
        "$RUNTIME" logs --tail 3 orrery-camera-viz >&2 2>&1 || true
    fi
    exit 1
fi

index=0
for fact in "${FACTS[@]}"; do
    read -r name instance beacon uplink sensor link_cmd <<<"$fact"
    start_frame=$((FIRST_START + START_EVERY * index))
    gain_frame=$((start_frame + GAIN_AFTER))
    echo "--- closed-loop ground client: $name (instance $instance, start-frame $start_frame, gain-frame $gain_frame) ---"
    if ! uv run python -m sim.fcs_probe --instance "$instance" --start-frame "$start_frame" \
        --gain-frame "$gain_frame"; then
        echo "TWIN ROUND TRIP FAILED (closed loop: $name)"
        if ! kill -0 "$SIM_PID" 2>/dev/null; then
            # the world is gone, not merely slow: name what died with it.
            echo "  the world is gone - sim last lines:" >&2
            tail -5 "$LOG" >&2 || true
            if "$RUNTIME" inspect orrery-camera-viz >/dev/null 2>&1; then
                echo "  renderer: $("$RUNTIME" inspect -f '{{.State.Status}} exit={{.State.ExitCode}}' orrery-camera-viz 2>/dev/null)" >&2
                "$RUNTIME" logs --tail 3 orrery-camera-viz >&2 2>&1 || true
            fi
        fi
        [ -n "$SIM_PID" ] && kill "$SIM_PID" 2>/dev/null || true
        exit 1
    fi
    index=$((index + 1))
done

# All checks proven live; let the paced world run to its finish for digests.
echo "--- fleet checks proven; pacing to the finish (digests) ---"
deadline=$((SECONDS + SIM_DURATION + 60))
while kill -0 "$SIM_PID" 2>/dev/null && [ "$SECONDS" -lt "$deadline" ]; do sleep 1; done
sim_rc=0
wait "$SIM_PID" && sim_rc=0 || sim_rc=$?
SIM_PID=""
echo "--- fleet sim (rc=$sim_rc) ---"
grep -E "link:|sha256|FLEET RUN|STALL" "$LOG" | tail -6
if [ "$sim_rc" -eq 2 ]; then
    echo "TWIN ROUND TRIP FAILED (LOCKSTEP STALL: a container stopped acking - named in the log)"
    exit 1
fi
if [ "$sim_rc" -ne 0 ]; then
    echo "TWIN ROUND TRIP FAILED (sim rc=$sim_rc, see $LOG)"
    exit 1
fi

# Digest discipline (policy after the 2026-11-22 wipe AND the d5c2dbb6
# bistable era): a printed digest nobody compares is folklore. Every
# vehicle's digest is checked against the per-config digest ledger
# (registry/digest_ledger.toml) under anchor <world>_digest_<name> - the
# first flight of a new world LEARNS the anchor (visible in the log, its
# config hash stamped from the live scenario), any later move FAILS loudly
# and demands `re-anchor --reason`, which journals old digest, new digest,
# old config, new config. Baselines are per-WORLD: twin_ops keeps the
# legacy twin_digest_* names (the anchored pair the yard compares against),
# and any other scenario anchors under its own stem - a second world must
# neither compare against nor clobber the first one's anchors.
stem="$(basename "$SCENARIO" .toml)"
prefix=twin
[ "$stem" = "twin_ops" ] || prefix="$stem"
for fact in "${FACTS[@]}"; do
    read -r name instance _ <<<"$fact"
    dig="$(grep -oE "${name} trajectory sha256 [0-9a-f]{64}" "$LOG" | tail -1 | cut -d' ' -f4)"
    if [ -z "$dig" ]; then
        echo "TWIN ROUND TRIP FAILED (no digest printed for $name)"
        exit 1
    fi
    anchor="${prefix}_digest_${name}"
    if ! want="$(uv run python -m sim.digest_ledger expected "$anchor" 2>/dev/null)"; then
        echo "[$name] baseline FOUND in the ledger (first flight of this world)"
        uv run python -m sim.digest_ledger learn "$anchor" \
            --scenario "$SCENARIO" --vehicle "$name" --digest "$dig" \
            --note "fly_fleet first flight of $SCENARIO" || exit 1
    elif [ "$want" != "$dig" ]; then
        echo "[$name] digest MOVED: anchor $want -> flight $dig"
        echo "    anchored cadence must not move - if physics legitimately changed, re-anchor with a reason (journaled)."
        exit 1
    else
        echo "[$name] digest $dig matches the ledger anchor"
    fi
done

# FIT-awareness (CAM law): a vehicle's camstate row must be DECLARED exactly
# when the world gives it a camera - the fifth bit (0x10) on the eye's bird,
# absent on its blind twin, each FIT MATCHED. This is the absence-visible
# invariant at the manifest layer; a stale or eager manifest fails HERE,
# not as a mis-decoded telemetry row later.
if grep -qE '^[[:space:]]*\[\[camera\]\]' "$SCENARIO" 2>/dev/null; then
    mapfile -t EYED < <(uv run python -c "
import tomllib
with open('$SCENARIO', 'rb') as fh:
    world = tomllib.load(fh)
print('\n'.join(sorted({c['parent'] for c in world.get('camera', [])})))
")
    echo "--- FIT awareness: eyes on (${EYED[*]:-none}) ---"
    for fact in "${FACTS[@]}"; do
        read -r name _ <<<"$fact"
        fit="$("$RUNTIME" logs "orrery-$name" 2>&1 | grep 'FIT MATCHED' | tail -1)"
        [ -n "$fit" ] || { echo "[$name] FAILED: no FIT MATCHED on its console"; exit 1; }
        declared=$(sed -E 's/.*declared=([0-9a-f]{8}).*/\1/' <<<"$fit")
        eye=$(( 0x10 & 0x$declared ))
        want=0
        for e in "${EYED[@]:-}"; do [ "$e" = "$name" ] && want=$((0x10)); done
        if [ "$eye" -ne "$want" ]; then
            echo "[$name] FAILED: FIT declares camstate=$(printf 0x%02x "$eye"), want $(printf 0x%02x "$want")"
            echo "    $fit"
            exit 1
        fi
        echo "[$name] FIT declares camstate $( [ "$want" -eq 0 ] && echo 'absent (blind bird)' || echo 'present (rendered eye)' )"
    done
fi
echo "TWIN ROUND TRIP OK"
