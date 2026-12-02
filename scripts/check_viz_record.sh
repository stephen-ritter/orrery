#!/usr/bin/env bash
# VIZ FLIGHT RECORDER: the world saves what it was, and the bytes say so.
#
#   scripts/check_viz_record.sh            # 20 sim-s of chief, recorded
#
# The recorder is vizInterface file mode (bskforge's [visualization]
# .save_file), ordered here by --viz-record so no committed scenario carries
# a recording stanza. Two laws make this a bench and not a demo, both probed
# on this yard's wheels (sim/viz_record.py carries the full text):
#
#   1. A recording world NEEDS a renderer: InitializeSimulation waits for
#      the the previous renderer handshake forever when the socket has no real peer (a
#      silent TCP acceptor and a bare ZMQ PULL are both refused - the wait
#      is for the application's greeting). So the bench boots the yard's
#      pinned renderer service FIRST, through the same compose profile the
#      camera fleet uses, and reaps it on EVERY exit path.
#   2. The verdict is the file's bytes, not the player opening it: frames
#      rise in sim time, the span covers the window, a craft MOVED, and the
#      manifest sidecar names the decoder generations the file ages with.
#
# Prerequisite: scripts/the fetch script (the renderer pin's verified unpack).
# The bench takes a QUIET GAP (the paired-bench law): twin_ops is a
# [[camera]] fleet whose world owns the render socket, so the fleet goes
# down for the record leg and the trap restores the perpetual face.
# Playback is deliberately NOT graded here: the owner opens the .bin in
# the previous renderer by hand; this bench only ever promises the file is real.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

SIM_DURATION="${SIM_DURATION:-20}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BIN="logs/viz/check-${STAMP}.bin"
mkdir -p logs/viz

# renderer door, same words as the fleet's [[camera]] gate: the binary must
# exist before any container mounts the directory.
viz_bin="$(sed -n 's/^binary = "\([^"]*\)".*/\1/p' "$REPO/the renderer pin")"
if [ ! -x "$REPO/$viz_bin" ]; then
    echo "RENDERER ABSENT: $viz_bin is not here - run scripts/the fetch script first" >&2
    exit 1
fi

# Quiet gap (the yard's paired-bench law): the render socket carries ONE
# world's dial, and twin_ops is a [[camera]] fleet that owns its renderer
# while up - a second world dialing in would hijack or deafen it. So the
# bench takes the gap the clock benches already take, and the EXIT trap
# restores the perpetual face it found.
FLEET_UP=0
if docker ps --format '{{.Names}}' | grep -q '^orrery-world$'; then
    FLEET_UP=1
    echo "== quiet gap: fleet down for the record leg (twin_ops restored on exit) =="
    bash scripts/fleet.sh down
fi

# squat guard (fleet.sh's own law), AFTER the gap: the world DIALS the
# renderer's socket, so a listener still here belongs to a zombie, not to
# the fleet - refuse, never share and never steal.
if ss -tln | grep -qE ':5556([[:space:]]|$)'; then
    echo "SQUATTER: tcp/5556 still listens after the gap (a stray renderer?)" >&2
    echo "        docker ps for a stray the previous renderer; pkill -9 -x the previous renderer.x86_64" >&2
    exit 1
fi

export ORRERY_REPO="$REPO" ORRERY_UID="$(id -u)" ORRERY_GID="$(id -g)"
docker compose --profile camera up -d camera >/dev/null
# every exit: reap OUR renderer, then put the fleet back exactly as found.
# A camera service left up by a bench is exactly the 23-hour zombie a fleet
# restore once mistook for health.
trap '
    docker compose --profile camera stop camera >/dev/null 2>&1 || true
    if [ "$FLEET_UP" = 1 ]; then
        DURATION=inf bash scripts/fleet.sh up sim/scenarios/twin_ops.toml >/dev/null 2>&1 || true
    fi
' EXIT
# one beat for the bind; the patience build waits for the world's messages,
# and the world retries the dial while the scene builds - order is forgiving
sleep 2

echo "== record leg: chief.toml, ${SIM_DURATION} sim-s -> $BIN =="
# rc of the world is NOT the recorder's verdict: chief.toml's own detumble
# threshold fails harmlessly at 20 s (rc 1), while a world that never got
# past the handshake dies by timeout (124). Only 124 names the renderer as
# suspect; every other fault the verdict leg below catches by the file's
# own bytes - a half flight cannot pass a span it never ran.
rc=0
timeout 300 uv run python -m sim.forge_scenario \
    --scenario sim/scenarios/chief.toml \
    --duration "$SIM_DURATION" \
    --viz-record "$BIN" || rc=$?
if [ "$rc" = 124 ]; then
    echo "RECORD RUN TIMED OUT: the world waited on the render socket" >&2
    echo "        renderer voice: docker logs orrery-camera" >&2
    exit 1
fi

echo "== verdict leg: grade the bytes, not the player =="
uv run python -m sim.viz_record grade "$BIN" --duration "$SIM_DURATION"
echo "VIZ RECORD OK: $BIN"
