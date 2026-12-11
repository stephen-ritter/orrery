#!/usr/bin/env bash
# The rendered camera (CAM), staged: one rule, every flight harness.
#
#   scripts/renderer.sh stage <scenario.toml> [stem]
#   scripts/renderer.sh down  [stem]
#
# When a scenario carries [[camera]], the scene generator joins orrery the way
# every other part of it does: started by the harness that flies the world, and
# torn down by that harness when the world comes down. The generator is scryer,
# and orrery starts it either way: by default the build inside
# `orrery-render:dev` at the commit `scryer.lock` pins, so a cold machine needs
# no toolchain, no checkout and no driver hunt; `RENDERER=scryer-host` runs a
# seat's own build against its own GPU.
#
# Four rules still run this launch, and each one is here because of something
# that was measured going wrong.
#
# ONE: the renderer BINDS the scene socket and waits. scryer's REP answers the
# world's first message whenever it lands, so the renderer starts with orrery
# and no sentinel hands it over: a marker that is an EFFECT of streaming can only
# ever deadlock behind the streaming it reports. A readiness check that races the
# bind loses a camera on any boot: the world's first scene message physically
# needs a full scan, so it can reach a socket nothing has drawn on yet.
#
# TWO: no probe CONNECTION against the socket. The renderer owns the bind, and a
# connection while the world is waiting to be served poisons its latch. Waiting
# for readiness reads the kernel's socket table (`ss -tln`) instead: that is a
# fact about OUR bind, and it sends nothing.
#
# THREE: a squatter is refused before anything is staged, at orrery door
# (scripts/fleet.sh) and again here. A listener that is not ours accepts the
# world's connect with a silent scene and stalls the flight in silence.
#
# FOUR: what ran is nameable, and `down` clears it. The host backend owns
# `$STATE_DIR/fleet_<stem>_renderer.pid` and its log; the container backend owns
# no pidfile because compose owns that service. Both write
# `fleet_<stem>_renderer.json` - hash, commit, the device that drew - because a
# frame is evidence about a program, and the program has to be nameable.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${STATE_DIR:-/tmp/opencode}"
# The generator lives beside orrery by default. SCRYER_BIN overrides it when a
# harness has staged one of its own; SCRYER_HOME moves the whole checkout.
SCRYER_HOME="${SCRYER_HOME:-$REPO/../scryer}"
SCRYER_BIN="${SCRYER_BIN:-$SCRYER_HOME/target/release/scryer}"
SCRYER_ASSETS="${SCRYER_ASSETS:-$SCRYER_HOME/assets}"
# container: build the generator into an image and run it (the default).
# host: run a checkout's binary on this machine - RENDERER=scryer-host at the
# fleet door, or RENDERER_BACKEND=host called directly.
BACKEND="${RENDERER_BACKEND:-container}"
PORT="${CHIEF_VIZ:-5556}"
# Extra flags for the generator, word-split on purpose: a harness that wants the
# frames it is served written to disk (the acceptance runs do) says so here.
SCRYER_EXTRA="${SCRYER_ARGS:-}"

listening() { ss -tln | grep -qE ":$PORT([[:space:]]|$)"; }

refuse() {
    echo "renderer.sh: $*" >&2
    exit 2
}

# The binary, or the exact command that produces it. A cold machine with cargo
# and the generator's source gets a build here rather than a refusal minutes
# later at the world's render wait; a machine with neither is told both fixes.
resolve_binary() {
    [ -x "$SCRYER_BIN" ] && return 0
    if [ "${SCRYER_BUILD:-1}" = 1 ] && [ -f "$SCRYER_HOME/Cargo.toml" ] &&
            command -v cargo >/dev/null 2>&1; then
        echo "--- building the scene generator (release) in $SCRYER_HOME ---"
        (cd "$SCRYER_HOME" && cargo build --release -p scryer) >/dev/null ||
            refuse "the scene generator would not build in $SCRYER_HOME"
    fi
    [ -x "$SCRYER_BIN" ] || refuse "$SCRYER_BIN is not an executable:
             cargo build --release -p scryer in $SCRYER_HOME,
             or point SCRYER_BIN at a generator that is built"
}

# What the generator is, as far as it can be known. Called directly, never
# inside `$( )`: it sets variables in the caller, and a subshell would keep them
# to itself - which is how a record once got written with an unbound version.
gather_identity() {
    # The bytes, the source they came from, and the version the source claims.
    # Every one of these is `unknown` rather than guessed: a frame is evidence
    # about a program, and a wrong name on it is worse than an admitted blank.
    SCRYER_SHA="$(sha256sum "$SCRYER_BIN" 2>/dev/null | cut -d' ' -f1 || echo unknown)"
    SCRYER_COMMIT="unknown"
    [ -d "$SCRYER_HOME/.git" ] &&
        SCRYER_COMMIT="$(cd "$SCRYER_HOME" && git rev-parse HEAD 2>/dev/null || echo unknown)"
    SCRYER_VERSION="unknown"
    [ -f "$SCRYER_HOME/Cargo.toml" ] &&
        SCRYER_VERSION="$(sed -n 's/^version = "\([^"]*\)".*/\1/p' "$SCRYER_HOME/Cargo.toml" | head -1)"
    [ -n "$SCRYER_VERSION" ] || SCRYER_VERSION="unknown"
}

# ---- the container backend: the door's default ------------------------------
#
# The generator built into `orrery-render:dev` (docker/render.Dockerfile, at the
# commit scryer.lock pins) is how a camera world starts rendering on a machine
# that has never heard of scryer: no Rust toolchain, no checkout beside this
# repository, no driver hunt. The host backend below stays for a seat that wants
# its own build against its own GPU - `RENDERER=scryer-host` at the fleet door.
# Neither backend probe-connects, and both write the same record the world reads
# back through /state.
COMPOSE="${COMPOSE:-docker compose -f $REPO/compose.yml -p orrery}"
# Standalone runs (`renderer.sh up` with no fleet.sh parent) still have to name the
# ids compose requires; a fleet.sh child already has them.
export ORRERY_UID="${ORRERY_UID:-$(id -u)}" ORRERY_GID="${ORRERY_GID:-$(id -g)}"
RENDER_IMAGE="${RENDER_IMAGE:-orrery-render:dev}"

# Which device path the container draws on, and the overlay that asks for it.
# Both are globals: a record written from a subshell loses the fact it carries.
# A seat that asks for hardware it cannot get is refused rather than quietly
# rendered somewhere else - the record would then describe a rasterizer that
# never touched the frames.
choose_device() {
    RENDER_OVERLAY=""
    case "${RENDER_GPU:-}" in
    "") RENDER_DEVICE="lavapipe (software)" ;;
    nvidia)
        docker info --format '{{join (keys .Runtimes) " "}}' 2>/dev/null | grep -qw nvidia ||
            refuse "RENDER_GPU=nvidia needs the NVIDIA Container Toolkit on this host: install it, or unset RENDER_GPU and render on the software device"
        RENDER_DEVICE="host GPU via the nvidia runtime"
        RENDER_OVERLAY="$REPO/docker/render-nvidia.yml"
        ;;
    dri)
        [ -e /dev/dri ] ||
            refuse "RENDER_GPU=dri and this host has no /dev/dri: unset RENDER_GPU and render on the software device"
        RENDER_DEVICE="host GPU via /dev/dri"
        RENDER_OVERLAY="$REPO/docker/render-dri.yml"
        ;;
    *) refuse "RENDER_GPU='${RENDER_GPU:-}' names no device path (nvidia, dri, or unset for software)" ;;
    esac
}

# What the image is, from the image: the layer digest, the revision label the
# Dockerfile stamped from scryer.lock, and the version the crate declares. The
# generator has no --version flag; the labels are what it says about itself.
image_identity() {
    SCRYER_SHA="$(docker image inspect --format '{{.Id}}' "$RENDER_IMAGE" 2>/dev/null |
        sed 's/^sha256://' || echo unknown)"
    SCRYER_COMMIT="$(docker image inspect --format \
        '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$RENDER_IMAGE" 2>/dev/null || true)"
    [ -n "$SCRYER_COMMIT" ] || SCRYER_COMMIT="unknown"
    SCRYER_VERSION="$(docker run --rm --entrypoint cat "$RENDER_IMAGE" /opt/scryer/VERSION 2>/dev/null |
        sed -n 's/^version=//p' | head -1)"
    [ -n "$SCRYER_VERSION" ] || SCRYER_VERSION="unknown"
}

# The generator's extra flags (SCRYER_ARGS) reach the container through a
# generated overlay: compose replaces `command` wholesale, and a shell wrapper
# would take the container's SIGTERM instead of the generator. Refusing an
# argument that cannot be quoted safely beats writing a corrupt overlay.
args_overlay() {
    local where="$1" arg
    case "$SCRYER_EXTRA" in
    *[![:print:]]*) refuse "SCRYER_ARGS carries a control character: the render overlay cannot carry it" ;;
    esac
    for arg in $SCRYER_EXTRA; do
        case "$arg" in
        *'"'* | *"'"*) refuse "SCRYER_ARGS carries a quote ('$arg'): the render overlay cannot carry it" ;;
        esac
    done
    mkdir -p "$(dirname "$where")"
    {
        echo 'services:'
        echo '  render:'
        echo '    command:'
        printf '      - "--bind"\n      - "tcp://127.0.0.1:%s"\n' "$PORT"
        printf '      - "--assets"\n      - "/opt/scryer/assets"\n'
        for arg in $SCRYER_EXTRA; do printf '      - "%s"\n' "$arg"; done
    } >"$where"
}

container_stage() {
    local record="$1" overlay=()
    if listening; then
        [ "$(docker ps --filter name=^orrery-render$ --format '{{.Names}}' 2>/dev/null)" =
            "orrery-render" ] ||
            refuse "tcp/$PORT already has a listener that is not this fleet's render container - clear it before flying cameras"
        echo "--- renderer already staged (orrery-render on tcp/$PORT) ---"
        return 0
    fi
    choose_device
    bash "$REPO/scripts/image.sh" render >/dev/null ||
        refuse "the scene generator image would not build (scripts/image.sh render)"
    image_identity
    # The record has to land where the world can read it: compose mounts
    # $ORRERY_STATE as /state, and this script's own state directory is the
    # same one when the fleet door called it.
    export ORRERY_STATE="$STATE_DIR"
    if [ -n "$SCRYER_EXTRA" ]; then
        local cmd_overlay="$STATE_DIR/compose/${stem}.render.yml"
        args_overlay "$cmd_overlay"
        overlay+=(-f "$cmd_overlay")
    fi
    [ -n "$RENDER_OVERLAY" ] && overlay+=(-f "$RENDER_OVERLAY")
    # shellcheck disable=SC2086  # the overlay array is empty unless something was asked for
    $COMPOSE ${overlay[@]+"${overlay[@]}"} up -d render >/dev/null 2>&1 ||
        refuse "the render container would not start: $COMPOSE up -d render"
    # Rule ONE still holds with a container: the bind is the readiness, and it is
    # read from the socket table. A generator that cannot open a Vulkan device
    # says so here, in its own words, instead of leaving a world that waits for
    # frames from a service that is already gone.
    for ((t = 0; t < 60; ++t)); do
        listening && break
        sleep 0.5
    done
    if ! listening; then
        $COMPOSE ${overlay[@]+"${overlay[@]}"} logs --tail 8 render 2>&1 |
            sed -n 's/^/  render| /p' >&2 || true
        $COMPOSE ${overlay[@]+"${overlay[@]}"} stop render >/dev/null 2>&1 || true
        refuse "the render container bound nothing on tcp/$PORT in 30 s (its log above) - the image carries Mesa's software rasterizer, so a device failure here is a broken image or a refused socket, not a missing GPU"
    fi
    printf '{"name":"scryer","version":"%s","binary":"%s","sha256":"%s","commit":"%s","port":%s,"backend":"container","device":"%s","staged_utc":"%s"}\n' \
        "$SCRYER_VERSION" "image:$RENDER_IMAGE" "$SCRYER_SHA" "$SCRYER_COMMIT" \
        "$PORT" "$RENDER_DEVICE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$record"
    echo "--- renderer staged: orrery-render on tcp/$PORT, image sha256 ${SCRYER_SHA:0:16}" \
        "commit ${SCRYER_COMMIT:0:12} version $SCRYER_VERSION, device $RENDER_DEVICE ---"
}

container_down() {
    # `command -v` first: a seat with no container runtime still gets its stale
    # records cleared, and the door's teardown is not where a missing binary is
    # announced.
    if command -v "${COMPOSE%% *}" >/dev/null 2>&1; then
        $COMPOSE stop render >/dev/null 2>&1 || true
        $COMPOSE rm -f render >/dev/null 2>&1 || true
    fi
    # The container owns no pidfile, so nothing else pairs a record with the
    # generator that wrote it, and a record naming a stopped generator is the lie
    # `down` exists to prevent. Only container records: a host flight's record
    # describes a process this door did not stop.
    local where
    for where in "$STATE_DIR"/fleet_*_renderer.json; do
        if [ -f "$where" ] && grep -q '"backend":"container"' "$where"; then
            rm -f "$where"
        fi
    done
}

action="${1:-}"
# The stem keys the pidfile, so two fleets on one host teardown their own renderers.
# `stage` takes it third (its second argument is the scenario); `down` takes it
# second, and takes every stem's renderer when it is named by nobody.
stem="orrery"
case "$action" in
stage) stem="${3:-orrery}" ;;
down) stem="${2:-orrery}" ;;
esac
pidfile="$STATE_DIR/fleet_${stem}_renderer.pid"
vlog="$STATE_DIR/fleet_${stem}_renderer.log"
# What ran, beside the pid: the world mounts this directory as /state, so a
# recording's manifest can name the generator that drew its frames.
record="$STATE_DIR/fleet_${stem}_renderer.json"

case "$action" in
    stage)
        scenario="${2:?usage: scripts/renderer.sh stage <scenario.toml> [stem]}"
        grep -qE '^[[:space:]]*\[\[camera\]\]' "$scenario" ||
            refuse "$(basename "$scenario") carries no [[camera]] - nothing to stage"
        # The image backend owns no pidfile: compose owns the service and `down`
        # stops it. Everything after this point is the host backend's contract.
        if [ "$BACKEND" = container ]; then
            container_stage "$record"
            exit 0
        fi
        if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
            echo "--- renderer already staged (pid $(cat "$pidfile") on tcp/$PORT) ---"
            exit 0
        fi
        resolve_binary
        gather_identity
        [ -d "$SCRYER_ASSETS" ] ||
            echo "renderer.sh: no asset directory at $SCRYER_ASSETS - bodies draw with the generator's own stand-ins" >&2
        if listening; then
            refuse "tcp/$PORT already has a listener - sweep the squatting renderer before flying cameras"
        fi
        mkdir -p "$STATE_DIR"
        # detached from this shell's process group so a harness's SIGINT does not
        # take the camera out from under a world that is still flying.
        # shellcheck disable=SC2086  # word splitting is the documented interface
        setsid "$SCRYER_BIN" --bind "tcp://127.0.0.1:$PORT" \
            --assets "$SCRYER_ASSETS" $SCRYER_EXTRA >"$vlog" 2>&1 </dev/null &
        pid=$!
        echo "$pid" >"$pidfile"
        # What ran, as a record the world can read back through its `/state`
        # mount: the manifest of a flight recording names the generator that
        # drew its frames rather than guessing at a version in a source tree.
        printf '{"name":"scryer","version":"%s","binary":"%s","sha256":"%s","commit":"%s","port":%s,"pid":%s,"staged_utc":"%s"}\n' \
            "$SCRYER_VERSION" "$SCRYER_BIN" "$SCRYER_SHA" "$SCRYER_COMMIT" \
            "$PORT" "$pid" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$record"
        # The bind is the readiness this script waits for: no device, or a port
        # somebody else won, ends here with the generator's own words, rather
        # than as a world that waits for frames from a process that is gone.
        for ((t = 0; t < 60; ++t)); do
            listening && break
            kill -0 "$pid" 2>/dev/null || break
            sleep 0.5
        done
        if ! listening; then
            tail -4 "$vlog" | sed 's/^/    /' >&2 || true
            kill "$pid" >/dev/null 2>&1 || true
            rm -f "$pidfile" "$record"
            refuse "the generator bound nothing on tcp/$PORT in 30 s (log: $vlog) - it needs a Vulkan device; a machine without a GPU wants the software driver, e.g. VK_ICD_FILENAMES pointing at lavapipe"
        fi
        echo "--- renderer staged: scryer pid $pid on tcp/$PORT, sha256 ${SCRYER_SHA:0:16}" \
            "commit ${SCRYER_COMMIT:0:12} version $SCRYER_VERSION (log: $vlog) ---"
        ;;
    down)
        # Every stem's renderer when no stem is named: `down` is the teardown, and a
        # renderer left behind is the silent stall the next flight inherits. The
        # record goes with the process - a record naming a generator that is
        # no longer drawing anything is a lie a manifest would repeat.
        container_down
        shopt -s nullglob
        for file in "${pidfile}" "$STATE_DIR"/fleet_*_renderer.pid; do
            [ -f "$file" ] || continue
            pid="$(cat "$file")"
            kill "$pid" >/dev/null 2>&1 || true
            for _ in $(seq 1 10); do
                kill -0 "$pid" 2>/dev/null || break
                sleep 0.5
            done
            kill -9 "$pid" >/dev/null 2>&1 || true
            rm -f "$file" "${file%.pid}.json"
        done
        shopt -u nullglob
        ;;
    *)
        echo "usage: scripts/renderer.sh stage <scenario.toml> [stem]" >&2
        echo "       scripts/renderer.sh down  [stem]" >&2
        exit 2
        ;;
esac
