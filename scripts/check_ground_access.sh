#!/usr/bin/env bash
# Contact-rung acceptance: one verdict, two wires, a trajectory that does not move.
#
# Bones are check_pair_digest.sh's anchored flight (chief_contact.toml - a
# line-by-line clone of chief.toml plus the [[ground_station]] registry and
# the vehicle's reference to it, flown under the SAME pins ENABLE@9
# SET_GAIN@16 for 100 s), with the contact probe dialed into both the beacon
# and the truth stream WHILE it flies:
#
#   ground_probe.py verdicts  the access frame arrives on BOTH wires, agrees
#                             field-for-field per frame, matches an INDEPENDENT
#                             first-principles recompute of the elevation, and
#                             crosses dark-to-lit once, when the geometry says.
#   THE PAIRED-DIGEST WITNESS (live, no history - owner policy 2026-12-01)
#                             THIS bench flies chief.toml plain first, then
#                             chief_contact.toml under identical pins, and
#                             the two digests must be bit-identical: the
#                             station computes access and feeds no physics,
#                             so any difference means the planet feed leaked
#                             into the dynamics. SCOPE, honestly (audit
#                             2026-12-01): that digest hashes attitude
#                             cadence - (tick, |omega|), sim/lockstep.py -
#                             so it catches a leak that moves rates, not
#                             one that only moves the orbit; the probe's
#                             independent recompute is the verdict's body.
#
# WHY THIS SEAT FLIES FORCE-LINKED (and says so on every line). The contact
# door (GROUND-LINK b) enforces the horizon on both the beacon and the uplink,
# and this bench's control legs COMMAND AT FRAME 9 - deep in the dark of a
# scenario whose AOS is t=12. Enforce would refuse those commands (correctly:
# that is the door's job, and scripts/check_contact.sh is where that job is
# graded, in the dark, with no bypass). What this bench grades is the CONTENT
# of the verdict, and a force-linked wire is the only wire on which dark rows
# can be compared at all - so it engages the BOOT-ENV door for its own flight,
# asserts the mission booted FORCE-LINK, and the probe then proves the bypass
# does not falsify anything: the dark rows still arrive, still reading
# visible=0, frame for frame with the source. The digest is untouched either
# way: the door, open or shut, feeds no physics - which is exactly what the
# digest gate here keeps checking.
#
# The paired-digest witness is the headline of this bench (the verdict's own
# truth is the probe's); a split between the plain and contact legs fails the
# run even when every verdict passed. Both legs fly HERE, in this session -
# no baseline is read or written anywhere.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
# The yard must fly what this tree built: refuse a stale mission binary
# before the container starts (scripts/firmware.sh).
bash "$REPO/scripts/firmware.sh" check

# --- plain leg: chief.toml, the SAME pins, before any contact world exists ---
echo "--- plain leg (chief.toml, ENABLE@9 SET_GAIN@16, 100 sim-s) ---"
PLAIN_LOG="${PLAIN_LOG:-/tmp/opencode/ground_access_plain.log}"
if ! SIM_MODULE=sim.forge_scenario \
    SIM_ARGS="--scenario sim/scenarios/chief.toml" \
    START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
    bash scripts/fly_world.sh >"$PLAIN_LOG" 2>&1; then
    echo "PLAIN LEG FAILED:"
    tail -8 "$PLAIN_LOG"
    exit 1
fi
plain_digest="$(grep -oE 'sha256 [0-9a-f]{64}' "$PLAIN_LOG" | tail -1 | cut -d' ' -f2)"
[ -n "$plain_digest" ] || { echo "plain leg printed no digest"; tail -8 "$PLAIN_LOG"; exit 1; }
echo "[plain]   digest $plain_digest"

# Seat sincerity: this bench's bypass is the boot env, ENGAGED HERE, and only
# here. A flag file left behind by some other act would make the flight
# force-linked for a reason this script cannot see, so it refuses to fly.
STALE_FLAG="$REPO/state/plants/chief_contact/chief/link_gate"
if [ -f "$STALE_FLAG" ]; then
    echo "GROUND ACCESS SEAT REFUSES TO FLY: a flag file this bench did not write:"
    sed 's/^/    /' "$STALE_FLAG"
    echo "    (fleet.sh down sweeps flag files; this seat's bypass is its own env)"
    exit 1
fi
# fly_world.sh passes the door through to the mission container when set.
export ORRERY_LINK_GATE=force-link
echo "[seat] flying FORCE-LINK (boot env): this seat grades verdict CONTENT;"
echo "       the door itself is graded by scripts/check_contact.sh"

FLIGHT_LOG="${FLIGHT_LOG:-/tmp/opencode/ground_access_flight.log}"
PROBE_LOG="${PROBE_LOG:-/tmp/opencode/contact_probe.log}"

echo "--- contact acceptance ground client (pre-dialed beacon + truth taps) ---"
# The probe dials BEFORE the world exists: a ZMQ SUB connected before the PUB
# binds queues everything, so the verdict stream is graded from frame 0 - the
# full pass, crossing included. The beacon TCP retries until the mission's
# gateway is up. fly_world then does its own boot (~30 s): the probe sits on
# an empty queue through all of it and loses nothing.
uv run python -m sim.contact_probe --instance 0 >"$PROBE_LOG" 2>&1 &
PROBE_PID=$!

echo "--- anchored flight (chief_contact.toml, ENABLE@9 SET_GAIN@16, 100 sim-s) ---"
SIM_MODULE=sim.forge_scenario \
    SIM_ARGS="--scenario sim/scenarios/chief_contact.toml" \
    START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
    LOG="$FLIGHT_LOG" \
    bash scripts/fly_world.sh >"$FLIGHT_LOG.out" 2>&1 &
FLY_PID=$!

probe_rc=0
wait "$PROBE_PID" || probe_rc=$?
rc=0
wait "$FLY_PID" || rc=$?
echo "--- flight (rc=$rc) ---"
grep -E "ROUND TRIP|ANCHOR|digest" "$FLIGHT_LOG.out" | tail -3 || true
# the bypass this bench claims must be the bypass the plant actually flew
if grep -q "LINK GATE boot:" "$FLIGHT_LOG.out"; then
    grep "LINK GATE boot:" "$FLIGHT_LOG.out" | tail -1
    grep -q "LINK GATE boot: FORCE-LINK" "$FLIGHT_LOG.out" || {
        echo "THE SEAT ASKED FOR FORCE-LINK AND THE PLANT DID NOT BOOT THAT WAY"
        rc=1
    }
else
    echo "no LINK GATE boot sentence in the flight log: the door never spoke"
    rc=1
fi

echo "--- contact verdicts (the probe's own words) ---"
tail -16 "$PROBE_LOG"

digest="$(grep -oE 'sha256 [0-9a-f]{64}' "$FLIGHT_LOG.out" | tail -1 | cut -d' ' -f2)"
if [ -z "$digest" ]; then
    echo "no trajectory digest in the flight log: the flight died before finishing"
    tail -8 "$FLIGHT_LOG.out"
    exit 1
fi
echo "[contact] digest $digest"

bad=0
[ "$digest" = "$plain_digest" ] || bad=1
if [ "$bad" -eq 1 ]; then
    echo "PAIR SPLIT - the station fed the physics it must only observe:"
    echo "  plain leg:   $plain_digest"
    echo "  contact leg: $digest"
fi

if [ "$probe_rc" -ne 0 ] || [ "$rc" -ne 0 ] || [ "$bad" -eq 1 ]; then
    echo "GROUND ACCESS RUN FAILED (probe=$probe_rc flight=$rc pair=$([ "$bad" -eq 1 ] && echo SPLIT || echo held))"
    exit 1
fi
echo "GROUND ACCESS RUN OK - verdict agreed on both wires; plain and contact legs bit-identical at ${digest:0:16}..."
