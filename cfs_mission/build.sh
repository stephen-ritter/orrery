#!/usr/bin/env bash
# orrery mission build wrapper.
#
# Builds a cFS mission whose defs and apps live ENTIRELY outside the cFS core:
#   -DMISSION_DEFS=<mission>/orrery_defs   (defs dir outside MISSION_SOURCE_DIR)
#   CFS_APP_PATH=<mission>                    (extra module search path; finds apps/*)
# so the core stays pristine, which is the rule the pin exists to keep: cFS is
# fetched from cfs_mission/cfs.lock by scripts/fetch_cfs.sh, never vendored, and
# nothing of ours is ever written inside it. Run inside orrery-cfs:dev
# where the repo is mounted at /work - and run the CONTAINER as the host user
# (`docker run --user $(id -u):$(id -g)`): launchers boot the mission with that
# same --user, so a root-owned build tree aborts PSP boot on 'open: Permission
# denied'. (Host precondition: cFS SB pipes want fs.mqueue.msg_max >= 32; an
# unprivileged OSAL silently truncates to the sysctl, which only a root can
# raise via /etc/sysctl.d - pipes at depth 10 still fly lockstep just fine.)
#
# usage: build.sh [prep|build|install|all|run]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFS_DIR="${CFS_DIR:-$HERE/cFS}"
MISSION_DIR="$HERE/mission"
# Factory face (FIRMWARE-FACTORY step 1a): ORRERY_VEHICLE binds this build to
# ONE bird's plane, `mission/build-<vehicle>`, beside the shared `mission/build`
# (naming follows the `build-fsw` precedent). Unset means the yard's face:
# same directory, same stamp path, same everything - the factory face is
# strictly additive until step (1b) points launchers at it.
ORRERY_VEHICLE="${ORRERY_VEHICLE:-}"
export ORRERY_VEHICLE
if [ -n "$ORRERY_VEHICLE" ] && ! [[ "$ORRERY_VEHICLE" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "build.sh: ORRERY_VEHICLE=$ORRERY_VEHICLE names no safe plane" \
        "(lowercase alphanumerics, - and _)" >&2
    exit 2
fi
BUILD_DIR="${BUILD_DIR:-$MISSION_DIR/build${ORRERY_VEHICLE:+-$ORRERY_VEHICLE}}"
JOBS="${JOBS:-$(nproc)}"
EDSLINK_BUILD_DIR="${EDSLINK_BUILD_DIR:-$HERE/../edslink/build}"

# The link schema: bsk_link decodes with the EdsLib database that
# edslink/ compiles from the same XML the ground defs come from. It needs host
# cmake/gcc/Lua, all present in the build image; the result is a plain static
# archive, so it is built once and reused by the mission build.
# The core is fetched, not vendored (cfs_mission/cfs.lock). Without this check a
# mission build with no core fails inside cmake as "source directory … does not
# exist", which names the wrong thing and sends the reader to the build system
# when the answer is one command. Same sentinel the lock lists for a finished
# fetch, so "cmake can start" and "the fetch went the whole way" are one fact.
require_core() {
    if [[ ! -f "$CFS_DIR/cfe/modules/core_api/fsw/inc/cfe.h" ]]; then
        echo "build.sh: no cFS core at $CFS_DIR" >&2
        echo "          fetch the pinned one:  scripts/fetch_cfs.sh" >&2
        exit 1
    fi
}

edslink_prep() {
    # EXISTENCE is not FRESHNESS. Measured on the power rung: a firmware
    # rebuilt at 16:03 against EDS XML edited at 15:37 happily linked the
    # morning's orrery_eds_db.a, and bsk_link's runtime guard then reported
    # "PowerState is 0 bytes in schema but 56 in the registry table" - a
    # message that blames codegen for a build-cache staleness. The mtime
    # law is cmake's own: any XML newer than the archive rebuilds it.
    # (emit_frames rewrites cfe-topicids.xml on every run, so a codegen run
    # costs one edslink make: rare, bounded, and cheap beside a stale wire.)
    local archive="$EDSLINK_BUILD_DIR/obj/orrery_eds_db.a"
    if [[ ! -f "$archive" ]] ||
        find "$HERE/mission/orrery_defs/eds" -name '*.xml' -newer "$archive" 2>/dev/null | grep -q .; then
        # NOTE: edslink/build.sh dispatches on $1 alone - "prep build" as one
        # call silently runs only prep (cost a confusing build once). Chain
        # the calls explicitly.
        EDSLINK_BUILD_DIR="$EDSLINK_BUILD_DIR" EDSLINK_NO_PYTHON=1 \
            bash "$HERE/../edslink/build.sh" prep \
            && EDSLINK_BUILD_DIR="$EDSLINK_BUILD_DIR" EDSLINK_NO_PYTHON=1 \
                bash "$HERE/../edslink/build.sh" build
    fi
    [[ -f "$EDSLINK_BUILD_DIR/eds/edslib/fsw/libedslib_runtime_static.a" ]] \
        || EDSLINK_BUILD_DIR="$EDSLINK_BUILD_DIR" EDSLINK_NO_PYTHON=1 \
            bash "$HERE/../edslink/build.sh" build
}

prep() {
    edslink_prep
    # search-path entries are PARENTS of module directories
    export CFS_APP_PATH="$MISSION_DIR/apps"
    # NOTE: CFE_EDS_ENABLED=false deliberately. The in-tree EDS build (IC-era
    # EdsLib) encodes packet headers AND payloads with host little-endian
    # bit-packing (verified on the wire: EVS payloads arrive byte-swapped),
    # which is not CCSDS ground format. EDS XML remains the definition source
    # of truth: codegen/eds2cosmos derives the COSMOS defs + gs_tcp MsgId
    # table from it, and the non-EDS runtime emits identical MsgIds
    # (base|topic == EDS topic mapping; golden tests pin this) plus the
    # classic big-endian headers ground systems expect. The Basilisk *link*
    # is the exception: it is not a CCSDS ground packet, so bsk_link decodes
    # it straight through the EdsLib runtime database above.
    # The plane's IDENTITY travels as a marker file, not a cmake define:
    # cFS re-reads targets.cmake FRESH in the subordinate per-CPU cmake
    # invocations, and no -D given here reaches them - only files and the
    # exported mission_vars do (measured the hard way: a -D-fed plane still
    # ate the union fragment in its per-CPU pass). A union prep SWEEPS the
    # marker: a plane that was once a bird's must not keep its appetite
    # after the yard went quiet.
    if [ -n "$ORRERY_VEHICLE" ]; then
        mkdir -p "$BUILD_DIR"
        printf '%s\n' "mission_applist_${ORRERY_VEHICLE}.cmake" \
            > "$BUILD_DIR/orrery_applist_choice"
    else
        rm -f "$BUILD_DIR/orrery_applist_choice"
    fi
    # The EdsLib cache location travels by the SAME marker law, for the same
    # measured reason: the per-CPU cmake re-reads bsk_link fresh, and the
    # -D below does not reach it. A subordinate without the define fell back
    # to edslink/build and died on a fresh clone, where no gitignored
    # edslink/build exists - the host flow passed only because that accident
    # of history sat on every host machine (first-bird bench, 2026-12-01).
    # The marker records WHICH WORLD prepared this plane - host cache or the
    # container's build-fsw - and every later pass honors that record.
    mkdir -p "$BUILD_DIR"
    printf '%s\n' "$EDSLINK_BUILD_DIR" > "$BUILD_DIR/orrery_edslink_build"
    cmake -S "$CFS_DIR/cfe" -B "$BUILD_DIR" \
        -DMISSIONCONFIG=orrery \
        -DMISSION_DEFS="$MISSION_DIR/orrery_defs" \
        -DORRERY_EDSLINK_BUILD="$EDSLINK_BUILD_DIR" \
        -DSIMULATION=native \
        -DENABLE_UNIT_TESTS=FALSE \
        -DCFE_EDS_ENABLED="${CFE_EDS_ENABLED:-false}" \
        -DCMAKE_BUILD_TYPE=debug \
        -DCMAKE_INSTALL_PREFIX=/exe
}

build()   { cmake --build "$BUILD_DIR" --target mission-all -j "$JOBS"; }
install() {
    # A build plane holds only what THIS list builds. cmake install never
    # prunes, so an app the scenario cut would survive as an orphan .so in
    # cf/ - and "the image carries no eye" must not be a lie by residue.
    rm -f "$BUILD_DIR"/exe/cpu*/cf/*.so
    DESTDIR="$BUILD_DIR" cmake --build "$BUILD_DIR" --target mission-install
    # The factory ships no sequences: upstream sc stages its sample table
    # images (sc_ats1 + sc_rts001..004) beside the app, and its private
    # header autostarts RTS 1 on every power-on - a fresh boot would run
    # the sample chain, stored commands the mission never wrote, on a bus
    # whose law is that every command has a known author. The knob
    # (RTS_ID_AUTO_POWER_ON) sits unhooked in the app's private header and
    # the app stays pristine, so the mission answers at the image, after
    # install, beside the orphan-.so prune above. Boot then reads honestly:
    # SC logs its RTS load miss count, the auto-start of RTS 1 fails as
    # unallocated, HK shows a sequencer with nothing stored. Sequences
    # arrive from the ground (CFE_TBL load + SC switch) or not at all.
    rm -f "$BUILD_DIR"/exe/cpu*/cf/sc_ats1.tbl "$BUILD_DIR"/exe/cpu*/cf/sc_rts00[1-4].tbl
    # The same lie one directory up. cmake prunes NOTHING when an app leaves the
    # list, so a plane rebuilt after its bird lost an organ keeps that organ's
    # OBJECT tree even though the install dir is honest - and a census that reads
    # the plane rather than the image then testifies to hardware the fragment
    # refused (measured: an orphan apps/cam five days older than the run, sitting
    # in a deputy plane whose 7-app list named no imager). Only mission organs
    # are candidates: core apps are every plane's birthright and sit in no
    # mission/apps directory, so the union's own organs are never in question.
    prune_orphan_organs
}

prune_orphan_organs() {
    local frag apps dir name
    frag="$MISSION_DIR/orrery_defs/mission_applist.cmake"
    if [ -f "$BUILD_DIR/orrery_applist_choice" ]; then
        frag="$MISSION_DIR/orrery_defs/$(cat "$BUILD_DIR/orrery_applist_choice")"
    fi
    [ -f "$frag" ] || return 0
    apps=$(sed -n 's/^set(ORRERY_SCENARIO_APPLIST \(.*\))$/\1/p' "$frag")
    [ -n "$apps" ] || return 0
    for dir in "$BUILD_DIR"/native/default_cpu*/apps/*/; do
        [ -d "$dir" ] || continue
        name=$(basename "$dir")
        [ -d "$MISSION_DIR/apps/$name" ] || continue
        case " $apps " in
            *" $name "*) ;;
            *) rm -rf "$dir" ;;
        esac
    done
}
run()     { cd "$BUILD_DIR/exe/cpu1" && ./container-start; }

# Provenance: record the exact tree this binary came from, so every launcher can
# refuse to fly a yard something else built (scripts/firmware.sh). Stamping is
# part of a successful build rather than a separate chore - a stamp nobody
# remembers to take is a stamp that quietly goes stale, which is the failure
# this guard exists to close.
stamp() {
    # The stamp is PER PLANE: build-<vehicle>/orrery_firmware.sha, over that
    # bird's own fragment (firmware.sh reads ORRERY_VEHICLE). BUILD_DIR is the
    # authority on where this plane lives, so it names the path directly.
    STAMP_FILE="$BUILD_DIR/orrery_firmware.sha" \
        bash "$HERE/../scripts/firmware.sh" stamp
}

verb="${1:-all}"
# Anything that compiles needs the core; `run` does not (it launches what is
# already built, and refusing to bring a yard DOWN over a missing core is the
# same rule scripts/fleet.sh follows for provenance).
case "$verb" in prep | build | install | all) require_core ;; esac

case "$verb" in
    prep)    prep ;;
    build)   build && stamp ;;
    install) install && stamp ;;
    run)     run ;;
    all)     prep && build && install && stamp ;;
    *)       echo "usage: $0 [prep|build|install|all|run]" >&2; exit 2 ;;
esac
