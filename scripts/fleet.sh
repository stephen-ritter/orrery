#!/usr/bin/env bash
# Fleet launcher: the scenario file IS the fleet, compose.yml is its engine.
#
#   scripts/fleet.sh up <scenario.toml> [--port-base N]   launch (detached)
#   scripts/fleet.sh run <scenario.toml>                  launch, fly, keep the evidence, stop
#   scripts/fleet.sh wait [scenario.toml]                 block out the flying world, land its receipt
#   scripts/fleet.sh down [scenario.toml]                 stop (default: all)
#   scripts/fleet.sh status [scenario.toml]               containers + world + last receipt
#
# Ports come from sim/fleet.py (the single authority) and reach compose.yml
# through the environment. A vehicle compose.yml does not name gets its service
# pair from an overlay codegen/compose_fleet.py lands beside it; the circuit is
# walked in docs/adding_a_spacecraft.md.
#
# DURATION=inf runs the world until `down` ends it at a tick boundary and prints
# the digest so far. `wait` and `run` end a finite flight themselves: the world's
# frames and logs land under state/flights/ BEFORE the teardown, because the
# camera store lives inside the world container and `down` deletes it.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${RUNTIME:-docker}"
COMPOSE_BASE="${COMPOSE:-docker compose -f $REPO/compose.yml -p orrery}"
COMPOSE="$COMPOSE_BASE"
# Compose resolves every service's `user:` while it reads the document, so the host ids
# go out for EVERY subcommand: `down` and `status` read the same document.
export ORRERY_UID="${ORRERY_UID:-$(id -u)}" ORRERY_GID="${ORRERY_GID:-$(id -g)}"
# The yard's own directory: created before any compose command reads the
# document, so a bind mount never makes it root-owned on a fresh seat.
STATE_DIR="${STATE_DIR:-$REPO/state}"
mkdir -p "$STATE_DIR"
DURATION="${DURATION:-600}"
# The world's scene socket (tcp/5556) has one answerer: scryer, staged by
# scripts/renderer.sh whenever a scenario carries [[camera]]. `scryer` is the
# build inside orrery-render:dev, at the commit scryer.lock pins; `scryer-host`
# runs this machine's own checkout against its own GPU. Any other `RENDERER`
# refuses with the reason. `RENDERER=external RENDERER_PID=<pid>` hands the
# socket to the caller - the mode for flying another generator against this
# world - and the pid must be live now, so the mode cannot smuggle a squatter
# past the guard. SCRYER_BIN points a host flight at a generator built
# elsewhere; SCRYER_ARGS carries its flags through.
RENDERER="${RENDERER:-scryer}"
export SCRYER_BIN="${SCRYER_BIN:-}"
export SCRYER_ARGS="${SCRYER_ARGS:-}"
# Factory face: ORRERY_FACTORY=1 flies every vehicle on its own build plane
# (mission/build-<vehicle>); unset flies the shared all-parts union. A plane is
# chosen by this flag, never because one happens to exist on disk.
FACTORY="${ORRERY_FACTORY:-0}"
FLEET=()
STEM=""
cd "$REPO"

parse_args() {
    SCENARIO=""; PORT_BASE=0
    SCENARIO="${1:-}"; shift || true
    while [ $# -gt 0 ]; do
        case "$1" in
            --port-base) PORT_BASE="${2:?--port-base needs a number}"; shift 2 ;;
            *) echo "fleet.sh: unknown option $1" >&2; exit 2 ;;
        esac
    done
}

scenario_facts() {
    # FLEET lines: "name instance beacon uplink sensor link_cmd"
    mapfile -t FLEET < <(uv run python -c "
from sim.fleet import scenario_vehicles
for v in scenario_vehicles('$SCENARIO', port_base=$PORT_BASE):
    p = v.ports
    print(v.name, v.instance, p.beacon, p.uplink, p.sensor, p.link_cmd)
")
    [ "${#FLEET[@]}" -ge 1 ] || { echo "fleet.sh: $SCENARIO has no [[spacecraft]] blocks" >&2; exit 2; }
    STEM="$(basename "$SCENARIO" .toml)"

    local fact name instance beacon uplink sensor cmd var
    local -a want=()
    for fact in "${FLEET[@]}"; do
        read -r name instance beacon uplink sensor cmd <<<"$fact"
        var="$(tr '[:lower:]' '[:upper:]' <<<"$name")"
        export "${var}_BEACON=$beacon" "${var}_UPLINK=$uplink" \
            "${var}_SENSOR=$sensor" "${var}_CMD=$cmd"
        want+=("$name")
    done
    local _stranger _cure
    _cure="$(uv run python -m codegen.compose_fleet --scenario "$SCENARIO" 2>&1 >/dev/null)" || {
        # the door refused: reserved name, illegal name, env collision.
        # Speak the module's sentence (it names the why and the cure).
        echo "fleet.sh: ${_cure#compose_fleet: }" >&2
        exit 2
    }
    for name in "${want[@]}"; do
        case " chief deputy " in
            *" $name "*) ;;
            *)
                _stranger="$name"
                if [ "$FACTORY" != 1 ]; then
                    echo "fleet.sh: '$name' is not a compose bird; its services fly ITS own" \
                        "build plane, so ask for the factory face: ORRERY_FACTORY=1 scripts/fleet.sh up ..." >&2
                    exit 2
                fi
                ;;
        esac
    done

    # the scenario must be visible inside the world container
    local abs; abs="$(realpath "$SCENARIO")"
    case "$abs" in
        "$REPO"/*) export ORRERY_SCENARIO="/work/${abs#"$REPO"/}" ;;
        "$STATE_DIR"/*) export ORRERY_SCENARIO="/state/${abs#"$STATE_DIR"/}" ;;
        *) echo "fleet.sh: $SCENARIO is not under the yard's roots ($REPO, $STATE_DIR);" \
               " the world container cannot see it" >&2; exit 2 ;;
    esac
}

export_env() {
    export ORRERY_REPO="$REPO" ORRERY_STATE="$STATE_DIR" ORRERY_DURATION="$DURATION"
    # contact-gate flag files: one per vehicle under
    # state/plants/, addressed by the RUNNING scenario's stem so two fleets
    # never share a bypass. Container-visible /work paths (gs_tcp and the
    # gateway both mount the repo there); `down` clears them.
    local _fact _name _inst _b _u _s _c _var
    for _fact in "${FLEET[@]}"; do
        read -r _name _inst _b _u _s _c <<<"$_fact"
        _var="$(tr '[:lower:]' '[:upper:]' <<<"$_name")"
        export "${_var}_LINK_GATE_FILE=/work/state/plants/${STEM}/${_name}/link_gate"
    done
    local _n _i _b _u sensor cmd extra=""
    if [ "$FACTORY" = 1 ]; then
        # each bird's container sees its own plane AT THE SAME CONTAINER PATH
        # (compose stacks the bind over the repo mount), so container-start,
        # the gate-file rule and the store stage all stay path-ignorant; and
        # the mission init learns exactly which planes to build.
        local _fact _names=""
        for _fact in "${FLEET[@]}"; do
            _n="${_fact%% *}"
            export "ORRERY_PLANE_$(tr '[:lower:]' '[:upper:]' <<<"$_n")=$REPO/cfs_mission/mission/build-$_n"
            _names+="$_n "
        done
        export ORRERY_FACTORY_VEHICLES="${_names% }"
    fi
    if [ "${#FLEET[@]}" -eq 1 ]; then
        read -r _n _i _b _u sensor cmd <<<"${FLEET[0]}"
        [ "$_i" != 0 ] && extra="--instance $_i"
    elif [ "$PORT_BASE" != 0 ]; then
        extra="--port-base $PORT_BASE"
    fi
    # A plant whose target MOVES has to have its boresight flown. The stare is a
    # WORLD option (--gaze chaser:target:ENGAGE_S, sim/gaze.py) that no plant can
    # declare: TOML names hardware and geometry, not harness switches. So the yard
    # names the pair by stem. lunar_pair engages at 0 because the bearing turns
    # 0.064 deg/s and the half-field is 0.286 deg: a held attitude is off the edge
    # in 4.5 s and 20 deg away by the end of the arc, and a store full of sky
    # witnesses nothing. The plant's sigma_BN is the t=0 gaze frame, so the law
    # starts on the line of sight with no pointing to recover, only rate to build.
    case "$STEM" in
        lunar_pair) extra="$extra --gaze deputy:chief:0" ;;
    esac
    export ORRERY_SIM_EXTRA="$extra"
}

firmware_gate() {
    # No image or mission builds happen here: compose.yml carries them (image
    # `build:` and the mission init service). Orrery flies what this tree built
    # (scripts/firmware.sh); `down` and `status` stay available for stale fleets
    # without that check. A cold machine is the one tree with nothing to vouch for
    # - nothing built and nothing flying - so the rule lives where it bites: the
    # per-bird boot gate after the init, which refuses any binary that cannot
    # account for this tree.
    if [ -x "cfs_mission/mission/build/exe/cpu1/core-cpu1" ] ||
            "$RUNTIME" ps --format '{{.Names}}' 2>/dev/null | grep -q orrery-; then
        bash "$REPO/scripts/firmware.sh" check
    else
        echo "[up] nothing built, nothing flying: a cold machine - the init builds, the boot gate vouches"
    fi
}

scenario_up() {
    firmware_gate
    scenario_facts
    export_env

    # A scenario naming a vehicle compose.yml does not gets a generated
    # overlay: one service pair per stranger, addressed by the scenario's
    # stem, never hand-edited. Canonical scenarios write nothing. Overlay
    # first, template second: compose's documented merge order.
    local _overlay="$STATE_DIR/compose/${STEM}.fleet.yml" _strangers
    _strangers="$(uv run python -m codegen.compose_fleet --scenario "$SCENARIO" --write "$_overlay" 2>/dev/null)" || exit 2
    if [ -n "$_strangers" ]; then
        COMPOSE="$COMPOSE_BASE -f $_overlay"
        echo "[${STEM}] generated services: ${_strangers//$' '/, }"
    else
        COMPOSE="$COMPOSE_BASE"
    fi

    fleet_down

    # The camera guard runs after the teardown: a standing fleet is itself a
    # listener on tcp/5556, so asking first would refuse to restore a fleet
    # merely because it was up. Anything still holding the port afterwards
    # left its world behind, which is what the guard exists to refuse.
    # A scenario carrying [[camera]] brings up orrery's scene generator on
    # tcp/5556 through scripts/renderer.sh (bind and wait, never
    # probe-connect, the pidfile this door clears). Asking before any
    # container starts turns an unowned port into one actionable line.
    if grep -qE '^[[:space:]]*\[\[camera\]\]' "$SCENARIO" 2>/dev/null; then
        case "$RENDERER" in
        scryer | scryer-host)
            # orrery-door squat guard: the world's REP connects to tcp/5556
            # (the renderer owns it), so a listener here BEFORE anything starts
            # is a renderer squatting from a dead world - it would accept the
            # world's connect with a silent scene (measured: a silent stall
            # mid-flight).
            if ss -tln | grep -qE ':5556([[:space:]]|$)'; then
                echo "[$STEM] tcp/5556 already has a listener: clear the squatting renderer" >&2
                echo "        (scripts/renderer.sh down; pkill -x scryer for a host one; docker ps for a stray)" >&2
                return 1
            fi
            # scryer is the image build (scryer.lock's commit, no host toolchain);
            # scryer-host is this machine's own checkout against its own GPU.
            if [ "$RENDERER" = scryer-host ]; then
                echo "[$STEM] renderer=scryer-host: this machine's build, not the image"
                export RENDERER_BACKEND=host
            fi
            bash "$REPO/scripts/renderer.sh" stage "$SCENARIO" "$STEM" || return 1
            # The world reads orrery's state directory as /state, so this is the
            # in-container path of the record renderer.sh just wrote: what renders
            # this world's cameras is then a fact the world can stamp into its own
            # flight manifest, not a guess about a process it cannot see.
            export ORRERY_RENDERER_RECORD="/state/fleet_${STEM}_renderer.json"
            ;;
        external)
            # The caller owns the scene socket for this flight and orrery
            # stages nothing. The pid must be a live process now, or the
            # listener on the port is a generator outliving its world and
            # the guard keeps its teeth.
            if [ -z "${RENDERER_PID:-}" ] || ! kill -0 "$RENDERER_PID" 2>/dev/null; then
                echo "[$STEM] RENDERER=external needs RENDERER_PID: a live process owning tcp/5556" >&2
                return 1
            fi
            if ! ss -tln | grep -qE ':5556([[:space:]]|$)'; then
                echo "[$STEM] RENDERER=external: pid $RENDERER_PID is alive but nothing listens on tcp/5556" >&2
                return 1
            fi
            echo "[$STEM] renderer=external: tcp/5556 belongs to pid $RENDERER_PID; orrery stages none"
            ;;
        *)
            echo "[$STEM] RENDERER='$RENDERER' names no renderer orrery runs:" >&2
            echo "        the scene socket belongs to scryer, staged by" >&2
            echo "        scripts/renderer.sh - 'scryer' for the image build, 'scryer-host'" >&2
            echo "        for this machine's own. To fly some other generator against this" >&2
            echo "        world, say RENDERER=external RENDERER_PID=<pid> and own the port" >&2
            echo "        yourself." >&2
            return 1
            ;;
        esac
    fi

    # A dead world can outlive its container by seconds while its exit path
    # drains Basilisk, and a craft that connects to it completes the
    # handshake with a dying peer: the socket lives, frames never come, and
    # the first tick stalls on an ack nobody will send. Wait for the old
    # sockets to die, and name the squatter if one refuses.
    local port waited=0 fact _n _i _b _u
    for fact in "${FLEET[@]}"; do
        read -r _n _i _b _u port _ <<<"$fact"
        for port in "$port" "${_}"; do
            while ss -tln | grep -qE ":${port}([[:space:]]|$)"; do
                if [ "$waited" -ge 30 ]; then
                    echo "[$STEM] tcp/$port still held 30 s after down:" >&2
                    ss -tlnp | grep -E ":${port}([[:space:]]|$)" >&2 || true
                    echo "        kill the squatting process before flying" >&2
                    return 1
                fi
                sleep 1; waited=$((waited + 1))
            done
        done
    done

    # fit knobs: a world that lies about its fit prints the lie here and
    # forwards it to the world verbatim (see sim/fit_probe.py)
    local fit_args="" part
    for part in ${FIT_DECLARE:-}; do fit_args+=" --fit-declare $part"; done
    for part in ${FIT_HIDE:-}; do fit_args+=" --fit-hide $part"; done
    [ -n "${FIT_DECLARE_ID:-}" ] && fit_args+=" --fit-declare-id $FIT_DECLARE_ID"
    [ -n "${FIT_DIGEST:-}" ] && fit_args+=" --fit-digest $FIT_DIGEST"
    [ -n "$fit_args" ] && echo "[${STEM}] FIT INJECTION declare='${FIT_DECLARE:-}' hide='${FIT_HIDE:-}' id='${FIT_DECLARE_ID:-}' digest='${FIT_DIGEST:-}'"
    export ORRERY_FIT_ARGS="$fit_args"

    # launch-era host logs must not survive as evidence (containers log to
    # their containers now)
    rm -f "$STATE_DIR"/fleet_*_truth.log "$STATE_DIR/fleet_${STEM}_sim.log"

    # The wake list is a scenario fact: one startup table per vehicle
    # (docs/what_the_scenario_rules.md). The generator clears stale tables
    # first, container-start lands its own at boot and says so, and the wait
    # below reads that sentence - a craft quietly booting the image fallback
    # is a refused boot, not a coincidence. Under ORRERY_FACTORY each bird's
    # table goes into that bird's own plane.
    if [ "$FACTORY" = 1 ]; then
        local _fact _v
        for _fact in "${FLEET[@]}"; do
            _v="${_fact%% *}"
            uv run python -m codegen.emit_startup --scenario "$SCENARIO" --vehicle "$_v" \
                --write "cfs_mission/mission/build-$_v/exe/cpu1/cf" || return 1
        done
    else
        uv run python -m codegen.emit_startup --scenario "$SCENARIO" \
            --write "cfs_mission/mission/build/exe/cpu1/cf" || return 1
    fi

    # The build list is a scenario fact too: it is cut to this world before
    # compose builds it, so a scenario that never grew a camera compiles no
    # camera (codegen/emit_applist), and the binary carries the recorder
    # sizes the flying scenario declared (codegen/emit_store). `down`
    # restores both to the all-parts union with no claimed recorder;
    # ORRERY_FACTORY lands one fragment per bird and no union fragment.
    if [ "$FACTORY" = 1 ]; then
        local _fact _v
        for _fact in "${FLEET[@]}"; do
            _v="${_fact%% *}"
            uv run python -m codegen.emit_applist --scenario "$SCENARIO" \
                --vehicle "$_v" || return 1
        done
    else
        uv run python -m codegen.emit_applist --scenario "$SCENARIO" || return 1
    fi
    uv run python -m codegen.emit_store --scenario "$SCENARIO" || return 1

    # The rule lives in scripts/store_stage.sh; this door calls it beside the
    # craft's own boot script (orrery_defs/cpu1/container-start), because a
    # bench that runs its own craft never passes through `up`. Clearing before
    # compose touches anything keeps the handover clean, and it is where the
    # operator's override is translated: FRESH_STORE cannot cross a `docker`
    # boundary, so `up` writes cf/KEEP_STORE with the scenario stem it was
    # seeded for, and a fresh `up` clears a stale one.
    CF_STAGE="cfs_mission/mission/build/exe/cpu1/cf"
    if [ "$FACTORY" = 1 ]; then
        # an empty store is a scenario fact in EVERY plane orrery flies
        local _fact _v
        for _fact in "${FLEET[@]}"; do
            _v="${_fact%% *}"
            bash scripts/store_stage.sh sweep --who "fleet.sh up ${STEM} (plane $_v)" \
                --scenario "$SCENARIO" --stage "cfs_mission/mission/build-$_v/exe/cpu1/cf" || return 1
        done
    else
        bash scripts/store_stage.sh sweep --who "fleet.sh up ${STEM}" \
            --scenario "$SCENARIO" --stage "$CF_STAGE" || return 1
    fi

    # a cold machine builds both images and the mission inside `up` (the
    # compose init services; the mission install rewrites the image's own
    # fallback table, never the per-vehicle ones); the boot wait must
    # outlast a real build
    local wait_max=120
    local _cold=0
    if [ "$FACTORY" = 1 ]; then
        # a factory orrery is cold if ANY bird's plane is missing: init builds
        # every named plane, and a fresh one is minutes, not seconds
        local _fact _v
        for _fact in "${FLEET[@]}"; do
            _v="${_fact%% *}"
            [ -x "cfs_mission/mission/build-$_v/exe/cpu1/container-start" ] || _cold=1
        done
    else
        "$RUNTIME" image inspect orrery-cfs:dev >/dev/null 2>&1 || _cold=1
        [ -x "cfs_mission/mission/build/exe/cpu1/container-start" ] || _cold=1
    fi
    if [ "$_cold" = 1 ]; then
        echo "[${STEM}] cold start: compose is building the images and the mission (once; minutes)"
        wait_max=2400
    fi
    # Shared machinery first; craft last and one at a time. A booting craft
    # copies cf/cfe_es_startup.<vehicle>.scr over the single shared
    # cf/cfe_es_startup.scr, and ES opens that file seconds into its own
    # boot - so two craft booting together let the last copier decide who
    # woke what, and a vehicle loses the organs its scenario declared while
    # the world keeps rendering and says nothing. Starting each craft after
    # the previous one has spoken its boot sentence makes the copy exclusive.
    local -a wave0=("sync" "world")
    $COMPOSE up -d --remove-orphans "${wave0[@]}" >/dev/null

    local fact name instance beacon uplink _s _l
    for fact in "${FLEET[@]}"; do
        read -r name instance beacon uplink _s _l <<<"$fact"
        echo "--- [$name] instance $instance: beacon :$beacon uplink :$uplink ---"
        $COMPOSE up -d "$name" "truth-$name" >/dev/null
        local booted=0 _ craft_log
        for _ in $(seq 1 "$wait_max"); do
            # capture-then-grep: pipefail + grep -q + SIGPIPE (cosmos_stack.sh).
            # Both sentences must be in the record: the door's startup-table
            # line (this vehicle booted ITS wake list, not the image
            # fallback) and the ground door opening on ITS ports.
            craft_log="$($RUNTIME logs "orrery-$name" 2>&1 || true)"
            if grep -q "startup table: scenario door" <<<"$craft_log" &&
                    grep -q "gs_tcp downlink :$beacon uplink :$uplink" <<<"$craft_log"; then
                booted=1
                break
            fi
            # an EXITED craft will never speak: say so now, with its last
            # lines, instead of letting the operator watch a wait that
            # cannot end (sparrow's 127 stared at a full wait_max before
            # this line existed)
            if [ "$($RUNTIME inspect -f '{{.State.Running}}' "orrery-$name" 2>/dev/null || true)" = "false" ]; then
                echo "[$name] container EXITED during boot (rc=$(
                    $RUNTIME inspect -f '{{.State.ExitCode}}' "orrery-$name" 2>/dev/null || echo '?'))," >&2
                echo "    its last lines:" >&2
                tail -3 <<<"$craft_log" | sed 's/^/    /' >&2
                break
            fi
            sleep 1
        done
        if [ "$booted" -ne 1 ]; then
            echo "[$name] FAILED to boot on its own ports (see $RUNTIME logs orrery-$name);" \
                 "a 'build default' line there means the startup table never landed" >&2
            return 1
        fi
    done
    # orrery flew a binary the mission init built from THIS tree: verify the
    # stamp now, not before the build - compose is the build now. A refusal
    # here has already left nothing stale booted (init rebuilt what it found).
    # The factory face grades EVERY bird against ITS OWN plane's stamp: no
    # craft boots on another bird's provenance.
    if [ "$FACTORY" = 1 ]; then
        local _fact
        for _fact in "${FLEET[@]}"; do
            ORRERY_VEHICLE="${_fact%% *}" bash "$REPO/scripts/firmware.sh" check
        done
        echo "[${STEM}] factory face: every craft on its own plane, every stamp its own"
    else
        bash "$REPO/scripts/firmware.sh" check
    fi
    echo "[${STEM}] world up (${#FLEET[@]} vehicles, one world, doc compose.yml)"
    echo "         world:  $RUNTIME logs orrery-world"
}

legacy_pids_down() {
    # pre-compose launchers ran the world and gateways as host processes;
    # their pidfiles still get taken down politely (world first, to its
    # completion: a perpetual run prints digests on SIGTERM)
    local pidfile _
    for pidfile in "$STATE_DIR"/fleet_*_sim.pid "$STATE_DIR"/fleet_*_truth.pid; do
        [ -f "$pidfile" ] || continue
        kill "$(cat "$pidfile")" >/dev/null 2>&1 || true
        for _ in $(seq 1 15); do
            kill -0 "$(cat "$pidfile")" 2>/dev/null || break
            sleep 1
        done
        kill "$(cat "$pidfile")" >/dev/null 2>&1 || true
        rm -f "$pidfile"
    done
}

fleet_down() {
    legacy_pids_down
    # The renderer is a host process, so orrery takes it down the way it takes
    # down everything it started: politely, by the pidfile, before the containers
    # are torn down. This is the teardown that makes "a renderer cannot outlive its
    # world" true for every harness, because every `up` runs `down` first.
    bash "$REPO/scripts/renderer.sh" down || true
    $COMPOSE down -t 35 --remove-orphans >/dev/null 2>&1 || true
    local name
    while read -r name; do
        [ -n "$name" ] || continue
        "$RUNTIME" rm -f "$name" >/dev/null 2>&1 || true
    done < <("$RUNTIME" ps -a --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null || true)
    rm -f "$STATE_DIR"/fleet_*.compose.json 2>/dev/null || true
    # The quiet fleet means the union: sweep the scenario's fragments, land a
    # header with no recorder claimed, and reinstall the plane that face builds.
    # All three: the stamp gate counts the applist fragment as an input
    # (scripts/firmware.sh, provenance_inputs), so a tree swept without a rebuild
    # is a tree its own binary can no longer account for, and every later `up`
    # refuses it. Fragments are the trigger because only a teardown removes them:
    # a tree already at the union face has nothing left to restore here.
    if [ -n "$(ls cfs_mission/mission/orrery_defs/mission_applist*.cmake 2>/dev/null)" ]; then
        uv run python -m codegen.emit_applist --sweep-all >/dev/null || true
        # Landed rather than deleted: a cmake build that never passes through this
        # door still needs a header to include, and the union face claims no recorder.
        uv run python -m codegen.emit_store >/dev/null || true
        if [ -f "cfs_mission/mission/build/CMakeCache.txt" ]; then
            bash "$REPO/scripts/mission_build.sh" install >/dev/null 2>&1 ||
                echo "[down] union reinstall FAILED - the plane still carries a scenario's cuts" >&2
        else
            # A factory-only cold clone never had the union as its face: there is
            # no quiet image to restore here, and the cold-machine clause of the
            # next `up` builds one the moment any orrery shape asks for it.
            echo "[down] no union plane here to reinstall - this tree has only ever flown planes"
        fi
    fi
    # The per-vehicle wake lists tear down with them. container-start lands a
    # table over the shared cf/cfe_es_startup.scr at every boot whose
    # ORRERY_VEHICLE matches one on disk, so dead tables are a booby-trapped
    # union: a wake list left by a gone scenario silently replaces the
    # current one and the craft loses the organs that table does not name.
    # `up` clears before it writes; `down` must clear after, or "quiet fleet
    # means the all-parts union" is a sentence with a hole in it. The glob
    # covers the factory planes too.
    rm -f cfs_mission/mission/build*/exe/cpu1/cf/cfe_es_startup.*.scr 2>/dev/null || true
    # The link-gate flag files are plant equipment: down clears them, so a
    # fresh plant can never inherit a bypass. An unremembered flag is the
    # moment enforcement is needed MOST, and this teardown is why the rule can
    # afford the convenience of force-link at all.
    if [ -d "$REPO/state/plants" ]; then
        local swept
        swept="$(find "$REPO/state/plants" -name link_gate -type f 2>/dev/null || true)"
        if [ -n "$swept" ]; then
            find "$REPO/state/plants" -name link_gate -type f -delete
            echo "[down] swept link-gate flag files (the next plant enforces):" >&2
            printf '         %s\n' $swept >&2
        fi
    fi
    # A seeded-store override is plant equipment too. It is scoped to the
    # scenario that seeded it, but a crashed bench must not leave a shield
    # standing for the next flight to trip over: down ends its life, loudly.
    local _keep
    for _keep in cfs_mission/mission/build*/exe/cpu1/cf/KEEP_STORE; do
        [ -e "$_keep" ] || continue
        echo "[down] swept the store-seed override: $(head -n1 "$_keep" | tr -d '[:space:]')" >&2
        rm -f "$_keep"
    done
    [ -n "${SCENARIO:-}" ] && echo "[${STEM:-?}] down" || true
}

scenario_status() {
    scenario_facts
    local world="dead" fact name _x gate flag
    world="$($RUNTIME ps --filter "name=orrery-world$" --format '{{.Status}}' 2>/dev/null || true)"
    [ -n "$world" ] || world="dead"
    echo "== $SCENARIO: ${#FLEET[@]} vehicles, world: $world =="
    for fact in "${FLEET[@]}"; do
        read -r name _x <<<"$fact"
        flag="$REPO/state/plants/$STEM/$name/link_gate"
        if [ -f "$flag" ]; then
            gate="$(head -1 "$flag") ($(sed -n '2p' "$flag"))"
        else
            gate="enforce (no flag)"
        fi
        printf '%-12s %-28s gate: %s\n' "orrery-$name" \
            "$($RUNTIME ps --filter "name=orrery-$name$" --format '{{.Status}}' 2>/dev/null || true)" \
            "$gate"
    done
    if [ "$world" != "dead" ]; then
        $RUNTIME logs --tail 1 orrery-world 2>&1 | sed 's/^/    /' || true
    fi
    flight_news
}

flight_news() {
    # The newest receipt for this plant. Receipts are named by their finish stamp,
    # so the newest name is the newest flight; it describes the last ENDED flight,
    # which this command's own world line says whether it is or not.
    local newest
    newest="$(ls -1d "$STATE_DIR"/flights/"${STEM}"-*/ 2>/dev/null | tail -1 || true)"
    [ -n "$newest" ] || { echo "    no receipt: this plant has never finished a flight here"; return 0; }
    uv run python -m sim.flight_receipt --show "${newest%/}" 2>/dev/null ||
        echo "    receipt unreadable: ${newest%/}"
}

scenario_from_world() {
    # `wait` with no plant named asks the world that flew. Its ORRERY_SCENARIO is a
    # container path; the yard's two roots are where the same file lives on the host.
    local declared
    declared="$($RUNTIME inspect orrery-world --format '{{range .Config.Env}}{{println .}}{{end}}' \
        2>/dev/null | grep '^ORRERY_SCENARIO=' | head -1 || true)"
    declared="${declared#ORRERY_SCENARIO=}"
    case "$declared" in
        /work/*) SCENARIO="$REPO/${declared#/work/}" ;;
        /state/*) SCENARIO="$STATE_DIR/${declared#/state/}" ;;
        *)
            echo "fleet.sh wait: no flying world to name a plant - say which scenario ended" >&2
            exit 2
            ;;
    esac
    [ -f "$SCENARIO" ] || { echo "fleet.sh wait: $SCENARIO is gone; the world flew without it" >&2; exit 2; }
}

scenario_wait() {
    # One finished flight, landed outside its containers: exit code, world log,
    # frame store, receipt (sim/flight_receipt.py). The receipt's directory is the
    # answer to "is it over", and `down` after it costs the flight nothing.
    local rc _fact _craft=() flight_dir
    "$RUNTIME" ps -a --filter "name=orrery-world$" --format '{{.Names}}' 2>/dev/null |
        grep -qx orrery-world || {
        echo "fleet.sh wait: no orrery-world container - nothing flew, so nothing to wait for" >&2
        exit 2
    }
    echo "[${STEM}] waiting for the world (duration ${DURATION})"
    rc="$($RUNTIME wait orrery-world 2>/dev/null | tail -1 || true)"
    case "$rc" in
        '' | *[!0-9]*) rc=1 ;;  # a codeless wait is a lost container, never a clean run
    esac
    flight_dir="$STATE_DIR/flights/${STEM}-$(date -u +%Y%m%dT%H%M%SZ)"
    for _fact in "${FLEET[@]}"; do _craft+=(--craft "orrery-${_fact%% *}"); done
    if ! uv run python -m sim.flight_receipt --runtime "$RUNTIME" --container orrery-world \
            --scenario "$SCENARIO" --out "$flight_dir" "${_craft[@]}"; then
        echo "[${STEM}] receipt FAILED - the frame store dies with the container; grab it by hand" >&2
    fi
    echo "[${STEM}] evidence: $flight_dir"
    return "$rc"
}

scenario_run() {
    # The unattended flight: up, the world's own duration, evidence, down. The
    # teardown waits for the copy because the frames are the run's only evidence.
    if [ "$DURATION" = inf ]; then
        echo "fleet.sh run: DURATION=inf never ends; fly it with up and stop it with down" >&2
        exit 2
    fi
    scenario_up
    local rc=0
    scenario_wait || rc=$?
    fleet_down
    return "$rc"
}

# The running plant's scenario stem, read off the world container itself -
# the shell that toggles a bypass must address the plant that is FLYING,
# never a remembered one. A compose fleet says so via the world's
# ORRERY_SCENARIO; a single-plant orrery (fly_world benches) via the mission
# container's ORRERY_LINK_GATE_FILE path: /work/state/plants/<stem>/<veh>/...
running_stem() {
    local line
    line="$($RUNTIME inspect orrery-world --format '{{range .Config.Env}}{{println .}}{{end}}' \
        2>/dev/null | grep '^ORRERY_SCENARIO=' | head -1 || true)"
    if [ -n "$line" ]; then
        basename "${line#ORRERY_SCENARIO=}" .toml
        return 0
    fi
    local name env
    for name in $("$RUNTIME" ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null); do
        env="$($RUNTIME inspect "$name" --format '{{range .Config.Env}}{{println .}}{{end}}' \
            2>/dev/null | grep '^ORRERY_LINK_GATE_FILE=' | head -1 || true)"
        [ -n "$env" ] || continue
        # path convention: <root>/state/plants/<stem>/<vehicle>/link_gate
        basename "$(dirname "$(dirname "${env#ORRERY_LINK_GATE_FILE=}")")"
        return 0
    done
    return 1
}

# The vehicles orrery is flying now: compose mission containers minus the
# orrery services (and minus a bench plant, named orrery-bench-*); a single
# plant answers from its own gate-file path instead.
running_vehicles() {
    local names
    names="$("$RUNTIME" ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null |
        sed 's|^orrery-||' |
        grep -vE '^(world|mission|sync|truth-|viz|bench-)' || true)"
    if [ -n "$names" ]; then
        printf '%s\n' "$names"
        return 0
    fi
    local name env
    for name in $("$RUNTIME" ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null); do
        env="$($RUNTIME inspect "$name" --format '{{range .Config.Env}}{{println .}}{{end}}' \
            2>/dev/null | grep '^ORRERY_LINK_GATE_FILE=' | head -1 || true)"
        [ -n "$env" ] || continue
        basename "$(dirname "${env#ORRERY_LINK_GATE_FILE=}")"
    done
}

# fleet.sh link-gate <vehicle|all> <enforce|force-link>: the contact door's
# control. Not a COSMOS command - during a blackout the uplink is the
# refused thing - but a file the bridge re-reads within a second, effective
# at the next frame. Every engage is loud here and on the console the bridge
# keeps, with who and when in the file itself. Default and absent are both
# enforce: forgetting can only make the bench more honest.
link_gate() {
    local target="${1:-}" state="${2:-}" note="${3:-}"
    [ -n "$target" ] && [ -n "$state" ] || {
        echo "usage: fleet.sh link-gate <vehicle|all> <enforce|force-link> [note]" >&2
        exit 2
    }
    case "$state" in enforce | force-link) ;; *)
        echo "fleet.sh link-gate: state must be enforce or force-link (got '$state')" >&2
        exit 2 ;;
    esac
    local stem
    stem="$(running_stem)" || {
        echo "fleet.sh link-gate: no running plant (orrery-world is not up);" >&2
        echo "                  the bypass is a live-fleet act by design" >&2
        exit 2
    }
    local names=() name
    if [ "$target" = all ]; then
        mapfile -t names < <(running_vehicles)
    else
        names=("$target")
    fi
    [ "${#names[@]}" -ge 1 ] || { echo "fleet.sh link-gate: no vehicles found" >&2; exit 2; }
    local who flag
    who="$(whoami)@$(hostname) $(date -Is)"
    for name in "${names[@]}"; do
        flag="$REPO/state/plants/$stem/$name/link_gate"
        mkdir -p "$(dirname "$flag")"
        {
            printf '%s\n' "$state"
            printf '%s\n' "$who"
            [ -n "$note" ] && printf 'note: %s\n' "$note"
            true
        } >"$flag"
        echo "[${stem}] LINK-GATE ${name} -> ${state} (${who})"
        echo "           ${flag}  - bridges re-read within ~1 s; truth rows keep telling the truth"
    done
}

command="${1:-}"; shift || true
case "$command" in
    up)
        [ $# -ge 1 ] || { echo "usage: fleet.sh up <scenario.toml> [--port-base N]" >&2; exit 2; }
        # The provenance gate lives in scenario_up, so every door that RAISES
        # craft passes through it (`up` and `run` alike).
        parse_args "$@"
        scenario_up
        ;;
    down)
        parse_args "$@"
        fleet_down
        ;;
    run)
        [ $# -ge 1 ] || { echo "usage: fleet.sh run <scenario.toml>" >&2; exit 2; }
        parse_args "$@"
        scenario_run
        ;;
    wait)
        if [ $# -ge 1 ]; then parse_args "$@"; else SCENARIO=""; fi
        [ -n "${SCENARIO:-}" ] || scenario_from_world
        scenario_facts
        scenario_wait
        ;;
    status)
        if [ $# -ge 1 ] && [ -n "${1:-}" ]; then
            parse_args "$@"
            scenario_status
        else
            mapfile -t names < <("$RUNTIME" ps -a --filter "name=orrery-" --format '{{.Names}}' |
                sed 's|^orrery-||')
            [ "${#names[@]}" -ge 1 ] || { echo "no missions"; exit 0; }
            for name in "${names[@]}"; do
                printf '%-18s %-28s\n' "orrery-$name" \
                    "$($RUNTIME ps --filter "name=orrery-$name$" --format '{{.Status}}' 2>/dev/null || true)"
            done
        fi
        ;;
    link-gate)
        link_gate "$@"
        ;;
    *)
        echo "usage: fleet.sh up|run <scenario.toml> [--port-base N] | wait|down|status [scenario.toml]" >&2
        echo "       or: fleet.sh link-gate <vehicle|all> <enforce|force-link> [note]" >&2
        exit 2
        ;;
esac
