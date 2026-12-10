#!/usr/bin/env bash
# The rendered camera (CAM), staged: one rule, every flight harness.
#
#   scripts/renderer.sh stage <scenario.toml> [stem]
#   scripts/renderer.sh down  [stem]
#
# When a scenario carries [[camera]], the scene generator joins orrery the way
# every other part of it does: started by the harness that flies the world, and
# torn down by that harness when the world comes down. The generator is scryer, a
# host process rendering offscreen - no X server, no image, no licensed unpack
# mounted read-only, and nothing to fetch before a camera world can fly.
#
# Four rules still run this launch, and each one is here because of something
# that was measured going wrong.
#
# ONE: the renderer BINDS the scene socket and waits. scryer's REP answers the
# world's first message whenever it lands, so the renderer starts with orrery
# and no sentinel hands it over: a marker that is an EFFECT of streaming can only
# ever deadlock behind the streaming it reports. (The renderer orrery used
# before this one closed its socket half a second after the bind, which no
# service-started world can beat - the first scene message physically needs a
# full scan - so a world could lose its camera on ANY boot. That is the fault this
# script no longer has to work around.)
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
# FOUR: the pidfile is orrery's. `$STATE_DIR/fleet_<stem>_renderer.pid` and its
# log beside it are what `down` clears, so a renderer cannot outlive its world and
# leave the next flight to discover it. What ran is printed at stage time - the
# binary's hash and, where the generator is a checkout, its commit - because a
# frame is evidence about a program and the program has to be nameable.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${STATE_DIR:-/tmp/opencode}"
# The generator lives beside orrery by default. SCRYER_BIN overrides it when a
# harness has staged one of its own; SCRYER_HOME moves the whole checkout.
SCRYER_HOME="${SCRYER_HOME:-$REPO/../scryer}"
SCRYER_BIN="${SCRYER_BIN:-$SCRYER_HOME/target/release/scryer}"
SCRYER_ASSETS="${SCRYER_ASSETS:-$SCRYER_HOME/assets}"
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

action="${1:-}"
# The stem keys the pidfile, so two fleets on one host teardown their own renderers.
# `stage` takes it third (its second argument is the scenario); `down` takes it
# second, and takes every stem's renderer when it is named by nobody.
stem="yard"
case "$action" in
stage) stem="${3:-yard}" ;;
down) stem="${2:-yard}" ;;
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
