#!/usr/bin/env bash
# COMMAND-COUNT C1d's operator seat: the count screen's promises, flown from the station.
#
# The screen (cosmos_plugin/targets/*/screens/command_count.txt) is graded offline against
# the defs in this repo (tests/test_cosmos_screens.py). This gate is the half an offline
# test cannot reach: the LOADED station, the LIVE row, and the cures the screen tells an
# operator to type. Every leg, its demands and what it does NOT prove are written out in
# sim/gcc_screen_seat.py; the receipts print there.
#
#   dictionary  the gem the station is running decodes every row the screen reads, and
#               the version loaded is the version this tree just built - because a
#               same-version `cli load` prints "No version change detected" and installs
#               NOTHING (scripts/cosmos_stack.sh keeps saying so, and the screens live
#               inside that gem).
#   read        the row lands and decodes on BOTH birds, values and all.
#   cure        GS_TCP_RESYNC from the station: RESYNCS ticks, the window comes to the
#               ground, and the next command is OBEYED. Flown twice.
#   desync      a second ground (this seat's bench) re-anchors the vehicle's MODEL of a
#               lawful station, and the station's next frame dies out of window - with
#               LAST_BAD naming the count this seat predicted and the message id the
#               generated defs give, while the station's own reply says SUCCESS.
#   no-handles  protocol_cmd is refused by the API as unauthorized, and interface_cmd
#               replies with a request id while moving the counter NOTHING (measured
#               2026-12-08, twice: as one string and split). The screen is only allowed
#               to promise what this leg re-grades every run.
#   two lines   each bird's window is its own: the deputy re-baselines through
#               GS_TCP2_INT and the chief never twitches.
#   books       accepted +3, out-of-window +1, tagged +1, bare +0, re-baselines +3, and
#               the seat leaves the station IN STEP (vcc + 1 == station_next).
#
# Why the fleet is booted FRESH here: a mission restart is exactly the moment a connected
# ground loses the window - the vehicle reopens at 0 and the station remembers its counter.
# That is not a condition to hide from; it is the condition the cure exists for, and the
# first run of this seat found it by accident before it was written into the seat.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COSMOS_HOME="${COSMOS_HOME:-$HOME/Projects/cosmos}"
export OPENC3_API_PASSWORD="${OPENC3_API_PASSWORD:-orrery-dev}"
cd "$REPO"

run_cli() {  # same fake-TTY dance cosmos_stack.sh uses
    ( cd "$REPO" && script -qc "$COSMOS_HOME/openc3.sh cli $*" /dev/null )
}

# The yard must fly what this tree built: refuse a stale mission binary up front.
bash "$REPO/scripts/firmware.sh" check

echo "--- both birds, freshly booted (the seat grades two number lines) ---"
DURATION=inf bash scripts/fleet.sh up sim/scenarios/twin_ops.toml

echo "--- the station, rebuilt and reloaded from this tree ---"
bash scripts/cosmos_stack.sh

WANT="$(sed -n 's/^GEM_VERSION=\(.*\)$/\1/p' "$REPO/scripts/cosmos_stack.sh" | head -1)"
LOADED="$(run_cli list DEFAULT 2>&1 | tr -d '\r' | sed -n 's/^openc3-cosmos-orrery-\(.*\)\.gem.*$/\1/p' | head -1)"
[ -n "$WANT" ] || { echo "no GEM_VERSION in scripts/cosmos_stack.sh - nothing to compare against" >&2; exit 1; }
if [ "$LOADED" != "$WANT" ]; then
    echo "STATION SEAT REFUSES TO FLY: the station runs orrery ${LOADED:-nothing} and this tree builds $WANT." >&2
    echo "    the screens this seat grades are INSIDE that gem, so grading a stale load" >&2
    echo "    would grade a station that is not the one on disk." >&2
    exit 1
fi
echo "[station] orrery $LOADED loaded: the gem this tree built, not a cached one"

LOG="${LOG:-/tmp/opencode/count_screen_seat.log}"
rc=0
uv run python -m sim.gcc_screen_seat 2>&1 | tee "$LOG" || rc=$?

# Leave the yard EMPTY. scripts/fleet.sh refuses to start a world whose renderer port
# already has a listener - a squatting the previous renderer is a real failure it will not paper over -
# and the listener is perfectly happy to be this seat's own fleet. verify.sh's restore
# then refuses, and the operator is left with no yard at all because a station seat could
# not put its toys away. Same shape as fly_world.sh: the seat brings the world it needs,
# the seat takes it back down, the harness restores the standing one.
trap 'code=$?; bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || {
    echo "count-screen: the yard is NOT empty - restore it with:"
    echo "    DURATION=inf bash scripts/fleet.sh up sim/scenarios/twin_ops.toml"
}; exit $code' EXIT

if [ "$rc" -ne 0 ]; then
    echo "COUNT SCREEN SEAT FAILED (rc=$rc); full log: $LOG"
    exit "$rc"
fi
grep -q "GCC SCREEN SEAT OK" "$LOG" || { echo "no OK line in $LOG: the seat never finished"; exit 1; }
echo "COUNT SCREEN OK (loaded gem decodes the screen's twelve rows on both birds, the cure"
echo "answers twice, a second ground's desync dies out of window naming its frame, the"
echo "station's reply is no verdict, the two fake doors stay fake, and each bird keeps its own line)"
