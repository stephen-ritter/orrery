#!/usr/bin/env bash
# The factory face flown: ONE world document, TWO different binaries, every
# layer testifying separately.
#
#   check_factory_planes.sh flies sim/scenarios/twin_cam.toml on per-vehicle
#   planes (the ORRERY_FACTORY face): the eye's craft answers the housekeeping
#   order with CAM_HK, and its blind twin cannot - not only because it never
#   streams the frame and not only because its build list was cut, but because
#   the file for the organ DOES NOT EXIST inside that container, while the very
#   same file sits on the host's all-parts union plane three directories away.
#   A factory badge once flew the union wearing a factory name; every layer of
#   this bench exists so that lie is each proven separately, not fused into
#   one confident sentence.
#
# The witness stack, strongest first:
#   * MOUNT witness (read INSIDE the running containers): the deputy's own
#     container must NOT find cam.so on its build path while the chief's
#     does - and the host union plane MUST contain it, which makes the
#     deputy's refusal a fact about the mount and not an absence everywhere.
#   * STAMP witness: each plane answers `firmware.sh check` on its OWN face,
#     built from its own fragment, before anything boots.
#   * BOOT witness: each container records booting ITS vehicle's scenario-door
#     table; ES initializes the imager app on the eye's craft only.
#   * WIRE witness (the operator's own ports): CAM_HK answered on one beacon,
#     selectively silent on the twin's - every other frame still streaming.
#
# The yard is paced quiet and torn down after: factory fragments swept, each
# plane's wake table swept, the union plane never touched and still stamped.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-180}"
SIM_DURATION="${SIM_DURATION:-60}"
WORK="${WORK:-/tmp/opencode/factory_planes}"
SCENARIO="$REPO/sim/scenarios/twin_cam.toml"
RENDERER="orrery-cam-viz"
mkdir -p "$WORK"
cd "$REPO"

CONTAINERS=()
SIM_PID=""
cleanup() {
    [ -n "$SIM_PID" ] && kill "$SIM_PID" >/dev/null 2>&1 || true
    local c
    for c in "${CONTAINERS[@]:-}"; do
        [ -n "$c" ] && "$RUNTIME" rm -f "$c" >/dev/null 2>&1 || true
    done
    "$RUNTIME" rm -f "$RENDERER" >/dev/null 2>&1 || true
    # quiet yard = the FACTORY's own faces swept, and only the factory's:
    # suffix-scoped fragments and dash-scoped planes. The union is another
    # face's evidence; this bench requires a quiet yard on entry and leaves
    # the union exactly as it found it.
    rm -f "$REPO"/cfs_mission/mission/orrery_defs/mission_applist_*.cmake 2>/dev/null || true
    rm -f "$REPO"/cfs_mission/mission/build-*/exe/cpu1/cf/cfe_es_startup.*.scr 2>/dev/null || true
}
trap cleanup EXIT

# a quiet yard is the precondition: a standing fleet owns the ports and the
# union's provenance; a factory bench sweeping beside it disturbs the yard
# rather than cleaning its own plane (fleet.sh down first; the cure names itself)
if "$RUNTIME" ps --format '{{.Names}}' 2>/dev/null | grep -qE '^orrery-(chief|deputy)$'; then
    echo "factory bench wants a quiet yard: a fleet is up (scripts/fleet.sh down)" >&2
    exit 1
fi

stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
[ -n "$stale" ] && "$RUNTIME" rm -f $stale >/dev/null || true

mapfile -t FACTS < <(uv run python -c "
from sim.fleet import scenario_vehicles
for v in scenario_vehicles('$SCENARIO'):
    p = v.ports
    print(v.name, v.instance, p.beacon, p.uplink, p.sensor, p.link_cmd)
")
[ "${#FACTS[@]}" -eq 2 ] || { echo "factory bench expects twin_cam's two vehicles" >&2; exit 1; }

# the organ's address, in the plane and in the container alike
SO="native/default_cpu1/apps/cam/cam.so"
UNION_SO="$REPO/cfs_mission/mission/build/$SO"

# --- the planes: fragments, builds, tables, stamps - each bird's own ----------
for fact in "${FACTS[@]}"; do
    read -r name _inst _b _u _s _c <<<"$fact"
    PLANE="cfs_mission/mission/build-$name"
    uv run python -m codegen.emit_applist --scenario "$SCENARIO" --vehicle "$name"
    if [ ! -x "$PLANE/exe/cpu1/container-start" ]; then
        echo "--- [$name] cold plane: building it (minutes, once) ---"
    fi
    ORRERY_VEHICLE="$name" bash "$REPO/scripts/mission_build.sh" all >"$WORK/build_$name.log" 2>&1 || {
        tail -5 "$WORK/build_$name.log" >&2
        echo "[$name] plane build failed" >&2
        exit 1
    }
    uv run python -m codegen.emit_startup --scenario "$SCENARIO" --vehicle "$name" \
        --write "$PLANE/exe/cpu1/cf" >/dev/null
    bash "$REPO/scripts/store_stage.sh" sweep --who "check_factory_planes ($name)" \
        --scenario "$SCENARIO" --stage "$PLANE/exe/cpu1/cf" >/dev/null
    ORRERY_VEHICLE="$name" bash "$REPO/scripts/firmware.sh" check || {
        echo "[$name] its own plane refused its own stamp" >&2
        exit 1
    }
done

# --- the host-side organ census: cut where the world says cut -----------------
[ -f "cfs_mission/mission/build-chief/$SO" ] || {
    echo "[census] the chief plane has no imager object file - a factory plane that compiled nothing?" >&2
    exit 1
}
[ ! -e "cfs_mission/mission/build-deputy/$SO" ] || {
    echo "[census] the deputy plane carries an imager the world never mounted on it" >&2
    exit 1
}
[ -f "$UNION_SO" ] || {
    echo "[census] the union plane has no imager to be absent from: is the all-parts build intact?" >&2
    exit 1
}
echo "--- census: cam compiled for the eye's bird, absent from its blind twin, whole on the union ---"

# --- boot each craft on its own plane, ONE AT A TIME ---------------------------
craft_wait() {  # craft_wait <container> <pattern>
    local container="$1" pattern="$2" waited=0
    while [ "$waited" -lt "$BOOT_TIMEOUT" ]; do
        "$RUNTIME" logs "$container" 2>&1 | grep -q "$pattern" && return 0
        sleep 1
        waited=$((waited + 1))
    done
    echo "craft never logged '$pattern' within ${BOOT_TIMEOUT}s" >&2
    return 1
}

for fact in "${FACTS[@]}"; do
    read -r name _inst beacon uplink sensor link_cmd <<<"$fact"
    ID="$("$RUNTIME" run -d --name "orrery-fbench-$name" --network host \
        --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -e ORRERY_VEHICLE="$name" \
        -e ORRERY_TLM_PORT="$beacon" -e ORRERY_CMD_PORT="$uplink" \
        -e ORRERY_ZMQ_SENSOR_ENDPOINT="tcp://127.0.0.1:$sensor" \
        -e ORRERY_ZMQ_CMD_ENDPOINT="tcp://127.0.0.1:$link_cmd" \
        -v "$REPO/cfs_mission/mission/build-$name:/work/cfs_mission/mission/build" \
        -v "$REPO:/work" orrery-cfs:dev \
        bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start")"
    CONTAINERS+=("$ID")
    craft_wait "$ID" "startup table: scenario door ($name)"
    craft_wait "$ID" "gs_tcp downlink :$beacon uplink :$uplink"
done

logs_chief="$("$RUNTIME" logs "${CONTAINERS[0]}" 2>&1 || true)"
logs_deputy="$("$RUNTIME" logs "${CONTAINERS[1]}" 2>&1 || true)"
grep -q "CAM App Initialized" <<<"$logs_chief" || {
    echo "[boot] the eye's craft never initialized its imager app" >&2
    exit 1
}
grep -q "CAM App Initialized" <<<"$logs_deputy" && {
    echo "[boot] the blind twin initialized an imager its binary cannot even hold" >&2
    exit 1
} || true
echo "--- boot: each craft woke ITS table; the imager app exists on one bus only ---"

# --- the MOUNT witness: read inside the containers themselves -----------------
"$RUNTIME" exec "${CONTAINERS[0]}" test -f "/work/cfs_mission/mission/build/$SO" || {
    echo "[mount] the chief's container does not see its own plane's imager" >&2
    exit 1
}
if "$RUNTIME" exec "${CONTAINERS[1]}" test -e "/work/cfs_mission/mission/build/$SO"; then
    echo "[mount] the twin's container FOUND the imager at its build path: the union plane answered, factory badge or not" >&2
    exit 1
fi
echo "--- mount: inside the running containers - chief's binary holds the eye, deputy's never could ---"

# --- the wire: one paced world, the operator's own ports -----------------------
RUNTIME="$RUNTIME" bash "$REPO/scripts/renderer.sh" stage "$SCENARIO" "$RENDERER"
PYTHONUNBUFFERED=1 uv run python -m sim.forge_scenario --scenario "$SCENARIO" \
    --duration "$SIM_DURATION" --zmq --pace >"$WORK/sim.log" 2>&1 &
SIM_PID=$!
sleep 3
kill -0 "$SIM_PID" 2>/dev/null || {
    echo "world died at startup: a host link port is already taken?" >&2
    tail -3 "$WORK/sim.log" >&2 || true
    exit 1
}

cat >"$WORK/witness.py" <<'PYEOF'
"""Order housekeeping on a beacon; report what the eye's HK packet answers."""

import json
import sys
import time

from codegen.eds2cosmos import build_eds
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

# the addresses are READ from the generated defs, never copied: the EDS and
# the registries are the only places a part's numbers are written (behavior
# registry law: a witness that hand-copies a mid listens to a stale number
# in perfect silence - tests/test_witness_provenance.py refuses the copy)
PKTS = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
HK_MID = PKTS["CAM_HK_TLM"].msgid
SEND_HK = PKTS["CAM_SEND_HK"].msgid


def mid_of(packet: bytes) -> int:
    return ((packet[0] & 0x3F) << 8) | packet[1]


def main() -> int:
    want = sys.argv[1]  # "answer" (the eye's bird) or "silence" (the blind twin)
    client = GroundClient(tlm_port=int(sys.argv[2]), cmd_port=int(sys.argv[3]))
    deadline = time.time() + 15
    client.send_packet(build_cmd(SEND_HK, 0))
    hk = None
    others = 0
    while time.time() < deadline:
        packet = client.recv_packet(deadline)
        if packet and len(packet) > 7:
            if mid_of(packet) == HK_MID:
                hk = len(packet)
            else:
                others += 1
        if hk and others >= 5:
            break
    print(json.dumps({"want": want, "cam_hk_bytes": hk, "other_frames": others}))
    if want == "answer":
        return 0 if hk else 1
    return 0 if (hk is None and others >= 5) else 1


raise SystemExit(main())
PYEOF

read -r _name _inst chief_beacon chief_uplink _rest <<<"${FACTS[0]}"
read -r _name _inst deputy_beacon deputy_uplink _rest <<<"${FACTS[1]}"
echo "--- [eye] CAM_HK answered on the operator's port ---"
PYTHONPATH="$REPO" uv run python "$WORK/witness.py" answer "$chief_beacon" "$chief_uplink" \
    >"$WORK/witness_chief.json" || {
    cat "$WORK/witness_chief.json" >&2 || true
    echo "[eye] the declared authority refused to answer" >&2
    exit 1
}
cat "$WORK/witness_chief.json"
echo "--- [twin] selective silence: the beacon streams, the eye is not in it ---"
PYTHONPATH="$REPO" uv run python "$WORK/witness.py" silence "$deputy_beacon" "$deputy_uplink" \
    >"$WORK/witness_deputy.json" || {
    cat "$WORK/witness_deputy.json" >&2 || true
    echo "[twin] the blind bird answered with an eye it never compiled, or heard nothing at all" >&2
    exit 1
}
cat "$WORK/witness_deputy.json"

wait "$SIM_PID" 2>/dev/null || true
SIM_PID=""
for c in "${CONTAINERS[@]}"; do
    "$RUNTIME" rm -f "$c" >/dev/null 2>&1 || true
done
CONTAINERS=()
"$RUNTIME" rm -f "$RENDERER" >/dev/null 2>&1 || true

# --- the yard goes home quiet: the FACTORY faces swept, the union untouched ----
# Scoped sweeps only, and the precondition above guarantees why: the per-vehicle
# faces are named by their suffix (mission_applist_<vehicle>.cmake), the union's
# fragment and tables have none. A bench that sweeps the union's evidence while
# someone's fleet flies it is disturbing the yard, not cleaning its own (the
# 2026-12-01 chain caught exactly this bench doing exactly that).
rm -f cfs_mission/mission/orrery_defs/mission_applist_*.cmake
rm -f "$REPO"/cfs_mission/mission/build-*/exe/cpu1/cf/cfe_es_startup.*.scr 2>/dev/null || true
bash "$REPO/scripts/firmware.sh" check

echo "FACTORY CHECK OK: one world document, two binaries - stamps, mounts, boots and wire all agree the eye was compiled exactly where it was declared"
