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
#   THE DIGEST GATE           the anchored trajectory digest must land inside
#                             the known-good set of tests/baselines/
#                             pair_anchored_digest.txt - the station computes
#                             access and feeds no physics, so a moved digest
#                             means the planet feed leaked into the dynamics.
#
# The digest is the headline of this bench (the verdict's own truth is the
# probe's); a moved digest fails the run even when every verdict passed, and
# the pair script stays the place that ADDS to the known-good set. This bench
# only reads it - it never writes a baseline.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
# The yard must fly what this tree built: refuse a stale mission binary
# before the container starts (scripts/firmware.sh).
bash "$REPO/scripts/firmware.sh" check

FILE=tests/baselines/pair_anchored_digest.txt
[ -f "$FILE" ] || { echo "no anchored baseline at $FILE - fly scripts/check_pair_digest.sh first"; exit 1; }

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

echo "--- contact verdicts (the probe's own words) ---"
tail -16 "$PROBE_LOG"

digest="$(grep -oE 'sha256 [0-9a-f]{64}' "$FLIGHT_LOG.out" | tail -1 | cut -d' ' -f2)"
if [ -z "$digest" ]; then
    echo "no trajectory digest in the flight log: the flight died before finishing"
    tail -8 "$FLIGHT_LOG.out"
    exit 1
fi
echo "[digest] $digest"

bad=0
grep -qxF "$digest" "$FILE" || bad=1
if [ "$bad" -eq 1 ]; then
    echo "DIGEST MOVED - the station fed the physics it must only observe:"
    echo "  flight:   $digest"
    echo "  allowed:  $(tr '\n' ' ' <"$FILE")"
fi

if [ "$probe_rc" -ne 0 ] || [ "$rc" -ne 0 ] || [ "$bad" -eq 1 ]; then
    echo "GROUND ACCESS RUN FAILED (probe=$probe_rc flight=$rc digest=$([ "$bad" -eq 1 ] && echo MOVED || echo held))"
    exit 1
fi
echo "GROUND ACCESS RUN OK - verdict agreed on both wires, the anchored trajectory did not move"
