#!/usr/bin/env bash
# Bring up COSMOS CE (the sanctioned ~/Projects/cosmos/openc3.sh flow) and
# install the orrery plugin gem. Idempotent: safe to re-run; re-run after
# regenerating cmd/tlm defs to pick up new packet layouts.
#
#   COSMOS_HOME=~/Projects/cosmos  openc3 checkout (has openc3.sh + .env)
#   OPENC3_API_PASSWORD            api password, default: orrery-dev
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COSMOS_HOME="${COSMOS_HOME:-$HOME/Projects/cosmos}"
export OPENC3_API_PASSWORD="${OPENC3_API_PASSWORD:-orrery-dev}"

# The station must BE the pinned station (cosmos.lock). This deployment ran a
# v6.4-era checkout against 7.5-era images for months - openc3.sh sources the
# checkout's .env, so an old checkout and `:latest` images drift apart silently,
# and every API the checks use answered correctly the whole time. The flight side
# has never been allowed that silence; the ground side is not now.
# Absent checkout -> this clones it (a fresh machine needs one command here too).
bash "$REPO/scripts/get_cosmos.sh" || exit 1

run_cli() {
    # openc3.sh cli wants a TTY; `script -qc` fakes one from non-tty contexts
    ( cd "$REPO" && script -qc "$COSMOS_HOME/openc3.sh cli $*" /dev/null )
}

echo "--- starting COSMOS CE stack ---"
( cd "$COSMOS_HOME" && ./openc3.sh run )

echo "--- waiting for bootstrap (init container) ---"
# NOTE: `openc3.sh run` RECREATES the init container, so bootstrap (~2 min of
# gem seeding) restarts on every script run; waiting is real work, not a no-op.
booted=0
for i in $(seq 1 90); do
    # capture-then-grep: `docker logs | grep -q` under pipefail can NEVER
    # succeed once the log grows past grep's read buffer - grep -q exits at
    # the match, docker logs takes SIGPIPE (141), pipefail poisons the pipe.
    # The hang this caused was indistinguishable from a slow bootstrap.
    ILOGS="$(docker logs cosmos-openc3-cosmos-init-1 2>&1 || true)"
    if grep -q "all done" <<<"$ILOGS"; then
        booted=1
        break
    fi
    [ $((i % 6)) -eq 0 ] && echo "  still bootstrapping ($((i * 5))s)..."
    sleep 5
done
if [ "$booted" -ne 1 ]; then
    echo "init never reported 'all done' — log tail:" >&2
    docker logs cosmos-openc3-cosmos-init-1 2>&1 | tail -10 >&2
    exit 1
fi

echo "--- API password + plugin gem ---"
# setpassword only SEEDS the initial password ("Password has already been
# set" thereafter - changing it is a web-interface act). Stations bootstrapped
# before 2026-11-23 were seeded the previous default; they keep it until re-keyed
# in the web UI or re-bootstrapped - export OPENC3_API_PASSWORD to match
# until then.
run_cli setpassword >/dev/null 2>&1 || true

# Every load here is a FORCED fresh load: unload first (a not-loaded plugin is
# not an error), then load. Same-version `cli load` otherwise prints "No version
# change detected" and skips plugin.txt reprocessing - and the 2026-11 switch to
# the pinned v7.5.1 proved that verdict can lie: v7 moved plugin storage (new
# bucket + gems volumes) while the old Redis model survived saying "0.1.3 is
# loaded". The station looked healthy - targets, interface, API answers - and
# telemetry froze when a microservice tried to read target files that were never
# extracted. A script that rebuilds the gem every run must not accept a cached
# load of a gem it just made; version bumps stay free to skip nothing now.
# Bump GEM_VERSION whenever plugin.txt changes anyway - it names what is flying.
# 0.1.5: the camera command surface (CAM_SET_CONFIG on its own interface).
# 0.1.8: EDS strings reach the ground as typed STRING - CFDP_DOWN paths can be
#        typed into the Command Installer; EOT filenames read as text.
# 0.1.9: CAM_CMD FC 1 ManifestCmd - the store inventory has a ground name.
#        (0.1.13 retired it: the store publishes its own inventory.)
# 0.1.10: target descriptions tell the mission, not the working plan; the
#         screens and defs a reader opens now read as the mission speaks.
# 0.1.14: the prebaked purge - thirteen silent modules left the dictionary
#         (63 -> 32 command packets, 298 -> 133 SPS rows). A station must not
#         offer commands for apps that no longer boot.
# 0.1.16: the truth frames grow the fuel ledger (TruthState 18 -> 22 f64:
#         remaining/spent kg, starved/throttled ticks). Only TRUTH_* targets
#         change: fuel is the world's book, never a beacon packet.
# 0.1.17: OBC_HK grows MISSION_CLOCK_S - the mission clock as CFE_TIME reads
#         it in a sensor frame's wake. The clock bench measures against it;
#         a station decoding SAT_* telemetry sees the same clock the craft
#         decides on.
# 0.1.18: the sc revival (sequence arc): SC_CMD/SC_SEND_HK/SC_WAKEUP enter
#         the command dictionary and SC_HK_TLM the frames - the ground now
#         commands and reads the stored-command service. SC's WAKEUP entry
#         is the nominal TC seat; the firmware wake is the sensor frame
#         (orrery_defs/config/sc_msgid_values.h), which the ground never
#         sends.
# 0.1.19: sps retires - SPS_CMD/SPS_HK_TLM leave the dictionary (retired IDs
#         stay holes, never recycled), and the wake law is corrected by
#         measurement: the sensor frame made SC refuse its wakeup once a
#         second at 8 B, so bsk_link now sends SC's OWN message on the 0.1.18
#         seat above (SC_WAKEUP). The defs now describe what flies: the station
#         can wake the sequencer with the packet the craft sends.
# 0.1.20: the union door opens - codegen promotes FC-dispatched subtype
#         payloads into dictionary commands (CFE_TBL_LOAD/VALIDATE/ACTIVATE,
#         SC_START_ATS; FUNCCODE pinned as STATE+default). The stored-ATS
#         ceremony can now be spoken with plain cmd() from Script Runner;
#         the ATS image itself still crosses by CFDP, never by command.
# 0.1.22: OBC_HK grows the fit report and the ages (88 -> 140 B): the verdict,
#         the four masks, one Fitted byte per catalog hardware type (FITTED/
#         UNFITTED/UNKNOWN - UNKNOWN until the world's manifest has been
#         heard) and per-source staleness ages in world frames against one
#         shared watermark. BSK_LINK_FIT_STATE_TLM is bus-internal like the
#         step ack (the operator reads the mirror, never a second copy of
#         the verdict).
# 0.1.23: the fit screen arrives on both SAT targets (fit_report.txt): the
#         mirrored verdict, the four masks, one row per catalog hardware
#         type and the staleness ages - the operator's surface for the
#         standing fit report, hand-written like every other screen.
# 0.1.24: the fit screen's staleness labels retold for a change-only report:
#         the fit-report age reads "ticks since it last spoke (silence is
#         normal)" — the old "since last re-announcement" promised a beat the
#         craft no longer sends, and an operator reading a frozen age should
#         not have to know the seat law to know the craft is healthy.
# 0.1.25: the contact rung joins the bus. SAT targets grow
#         BSK_LINK_CONTACT_STATE_TLM (its MsgId: visible, best-station
#         elevation and slant range - the union verdict across the vehicle's
#         referenced stations), and each TRUTH target's one file now carries
#         TWO packets - the state frame (id 1) and the same verdict on the
#         truth socket (id 2, topic-routed by the gateway) - which is what
#         the offline pins in tests/test_contact_world.py grade field-for-field.
# 0.1.26: the door closes (GROUND-LINK b). Each TRUTH target gains
#         GATE_STATE_TLM (id 3): the gateway's own state - force-linked?,
#         who spoke last, the latest verdict, rows seen, frames suppressed.
#         It flows ONLY while the wire is open, so "am I force-linked?" is a
#         glance and the indicator's silence is the honest reading of
#         enforce-out-of-contact. The sat-side defs are unchanged: the door
#         cuts streams, it never invents packets.
# 0.1.28: GROUND-LINK(c) grows ContactState to 80 B - CnrDb, MarginDb, RxPowerDbw,
#        FsplDb, DarkCode (LINK / BELOW HORIZON / BELOW MARGIN) on both truth targets.
# 0.1.27: the indicator learns to read itself. The EDS now carries the WORDS
#         (eds_model parses <States> off an entry, the defs print STATE
#         lines), so VISIBLE reads IN CONTACT / OUT OF CONTACT and the gate
#         row reads ENFORCE / FORCE-LINK, DEFAULT / BOOT ENV / FLAG FILE
#         instead of a bare 1. Same bytes, same offsets - only labels. Each
#         TRUTH target gains screens/link_gate.txt: the verdict and the door
#         side by side, with the three readings an operator can trust.
# 0.1.32: the power row lands - both SAT dictionaries decode POWERSTATE
#         (battery level, net/array/load watts). Not yet on the carries
#         screen: the one mount grammar catalogs sensors/effectors/camera,
#         and craft-level hardware (like the effector-nested tank, which
#         set the precedent) waits on a grammar rung of its own.
# 0.1.31: TWIN-MISSION - the GEO twins' carries screens gain the eye and
#         the store: [opnav]/[camstate] rows and the recorder line appear on
#         BOTH birds, and CAM_CMD scopes in for both. Nothing hand-written
#         per bird: the plant's mounts changed, the derived screens changed
#         with them - the same generation that caught the sun for 0.1.30.
# 0.1.30: the sunaspect row lands (FACTORY 4b) - SAT targets whose vehicles mount
#         sun cells gain the SUNASPECT packet and a sun box on their derived
#         carries screen. First frame row landed by pure selection: the defs and
#         the screen changed because a REGISTRY ROW did; nothing here was edited
#         per part.
# 0.1.29: SAT targets gain screens/carries.txt - GENERATED per vehicle by
#         codegen/emit_screens.py (scenario mounts x registry rows, every
#         widget an item that exists in the generated defs). The first
#         screen the ground does not hand-write: what a bird carries is
#         one row's fact, so the row says it (FACTORY 3b).
# 0.1.37: COMMAND-COUNT C1d - the count reaches the operator. Both SAT targets
#         gain screens/command_count.txt: the vehicle's own account of this ground
#         (GS_TCP_VCC_TLM, all twelve items - VCC against STATION_NEXT, ACCEPTED,
#         the two refusal tallies split by WHO owes (GCC_LOST: no stamper would
#         save these; GCC_STATION: the frame carried no number), LAST_BAD_* naming
#         the newest victim, RESYNCS, MET_SECS_AT_BOOT, ENFORCEMENT). The screen is
#         the indicator, never the control - same owner design as the link door - so
#         the cure is written rather than buttoned: interface_cmd on the interface
#         that owns that bird's counter (GS_TCP_INT / GS_TCP2_INT), because a
#         re-baseline spends the number line for EVERY writer on the vehicle. And
#         the limit is on the screen where it can be read, not discovered: the door
#         refuses a replayed byte stream, never a decision.
GEM_VERSION=0.1.38
rm -f "$REPO/cosmos_plugin"/openc3-cosmos-orrery-*.gem \
      # a stale gem in here gets bundled as DATA and re-extracts as a nested plugin on load
docker run --rm -v "$REPO/cosmos_plugin:/p" --user "$(id -u):$(id -g)" ruby:3.4-slim \
    sh -c "cd /p && VERSION=$GEM_VERSION gem build openc3-cosmos-orrery.gemspec \
           --output=/p/openc3-cosmos-orrery-$GEM_VERSION.gem" >/dev/null

# cwd ($REPO) is mounted as /openc3/local by `openc3.sh cli`
# Unload by the NAME THE REGISTRY ACTUALLY CARRIES, never by the version about
# to be installed: entries are versioned (openc3-cosmos-orrery-<ver>.gem__<n>),
# so unloading the NEW version's name before a bump is a silent no-op - the old
# entry survives, the load half-installs beside it, and the replace sweep then
# kills the freshly started microservices (bit the v0.1.13 bring-up: a Ruby
# backtrace, a listed entry, and no scope behind it). Anything else loaded
# (tools, demo) stays; first boot on a fresh station has nothing to unload.
for ENTRY in $(run_cli list DEFAULT 2>/dev/null \
        | grep -oE 'openc3-cosmos-orrery-[^ ]+\.gem__[0-9]+' || true); do
    echo "--- unloading $ENTRY ---"
    run_cli unload "$ENTRY" DEFAULT >/dev/null 2>&1 || true
done
LOAD_OUT="$(run_cli load "/openc3/local/cosmos_plugin/openc3-cosmos-orrery-$GEM_VERSION.gem" DEFAULT 2>&1)"
LOAD_OUT="${LOAD_OUT//$'\r'/}"
printf '%s\n' "$LOAD_OUT" | grep -vE '^ ?\{|Container' | tail -2
# After a forced unload there is nothing for the station to call "no change".
# If it says so anyway, its registry is lying (the v7.5.1 switch proved a lying
# registry freezes telemetry behind green screens) - refuse to call that up.
if grep -q "No version change detected" <<<"$LOAD_OUT"; then
    echo "cosmos_stack: load right after a forced unload said 'No version change detected' - the plugin registry does not match storage; refusing to call that healthy" >&2
    exit 1
fi
# And a load may die outright instead of lying: the 2026-11-24 v0.1.5 bring-up
# crashed mid-load (Ruby backtrace ending at openc3cli:1133), the registry kept
# serving the OLD gem, and this script still printed "loaded" - because
# `script -qc` masks the child's exit code, set -e never saw anything. A
# top-level backtrace IS the crash signature; trust it, not the echo.
if grep -qE "in '<main>'" <<<"$LOAD_OUT"; then
    echo "cosmos_stack: plugin load CRASHED (backtrace in output) - the station is still serving the previous gem; re-run this script, and if it repeats, read the trace" >&2
    exit 1
fi

echo "--- tripwire: the registry must SERVE the defs, not merely list them ---"
# A green word from a wrapper is a claim; the registry is the proof (2026-11-24).
# Extended 2026-11-27 to the version-bump race: a half-installed entry LISTED
# fine and SERVED nothing - targets exist only once the gem's microservices have
# extracted the target files. So the acceptance question is not "did the load
# print", it is "does get_target_names answer SAT_CHIEF", and it polls: target
# extraction after a load is the station's own asynchronous work.
SERVED=0
for i in $(seq 1 36); do
    if ( cd "$REPO" && uv run python -c \
            'import sys; from sim.cosmos_api import login, rpc; sys.exit(0 if "SAT_CHIEF" in rpc(login(), "get_target_names") else 1)' ) \
            >/dev/null 2>&1; then
        SERVED=1
        break
    fi
    [ $((i % 6)) -eq 0 ] && echo "  SAT_CHIEF not serving yet ($((i * 5))s)..."
    sleep 5
done
if [ "$SERVED" -ne 1 ]; then
    echo "cosmos_stack: the station lists the gem but serves no SAT_CHIEF - a half-installed registry." >&2
    echo "  It must not be trusted to fly: unload the entry 'cli list' actually names and load again." >&2
    exit 1
fi

echo "COSMOS stack up, orrery plugin loaded and SERVING"
