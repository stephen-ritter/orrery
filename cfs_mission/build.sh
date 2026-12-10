#!/usr/bin/env bash
# orrery mission build wrapper: prep, build, install and stamp a cFS mission
# whose defs and apps live entirely outside the cFS core, which is fetched from
# cfs_mission/cfs.lock by scripts/fetch_cfs.sh and never vendored or written into.
#
# Run inside orrery-cfs:dev (repo mounted at /work) as the host user:
#   docker run --user $(id -u):$(id -g)
# Launchers boot the mission with the same --user, so a root-owned build tree
# aborts PSP boot on 'open: Permission denied'. Host precondition: cFS SB pipes
# want fs.mqueue.msg_max >= 32; an unprivileged OSAL silently truncates to it.
#
# usage: build.sh [prep|build|install|all|run]
# Environment: CFS_DIR, ORRERY_VEHICLE, BUILD_DIR, JOBS, EDSLINK_BUILD_DIR,
#              CFE_EDS_ENABLED.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFS_DIR="${CFS_DIR:-$HERE/cFS}"
MISSION_DIR="$HERE/mission"
# ORRERY_VEHICLE binds this build to one spacecraft's plane,
# `mission/build-<vehicle>`, beside the shared `mission/build`. Unset means the
# shared directory and the shared stamp path.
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

# The link schema: bsk_link decodes with the EdsLib database that edslink/
# compiles from the same XML the ground defs come from. It needs host
# cmake/gcc/Lua, all present in the build image; the result is a plain static
# archive, built once and reused by the mission build.
# Fail early when the pinned core has not been fetched: cmake alone would report
# "source directory … does not exist", pointing at the build system rather than
# at scripts/fetch_cfs.sh.
require_core() {
    if [[ ! -f "$CFS_DIR/cfe/modules/core_api/fsw/inc/cfe.h" ]]; then
        echo "build.sh: no cFS core at $CFS_DIR" >&2
        echo "          fetch the pinned one:  scripts/fetch_cfs.sh" >&2
        exit 1
    fi
}

edslink_prep() {
# Rebuild the EdsLib database when any EDS XML is newer than the archive
# (cmake's own rule): a stale archive links code against an outdated schema,
# and bsk_link's runtime guard then reports the mismatch as a schema error.
    local archive="$EDSLINK_BUILD_DIR/obj/orrery_eds_db.a"
    if [[ ! -f "$archive" ]] ||
        find "$HERE/mission/orrery_defs/eds" -name '*.xml' -newer "$archive" 2>/dev/null | grep -q .; then
        # edslink/build.sh dispatches on $1 alone: "prep build" as one call
        # runs only prep, so chain the calls explicitly.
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
    # CFE_EDS_ENABLED=false deliberately: the in-tree EDS build encodes packet
    # headers and payloads with host little-endian bit-packing, which is not
    # CCSDS ground format. EDS XML remains the definition source: codegen/
    # eds2cosmos derives the COSMOS defs and gs_tcp MsgId table from it, and the
    # non-EDS runtime emits identical MsgIds with the big-endian headers ground
    # systems expect. The Basilisk link is the exception: it is not a CCSDS
    # ground packet, so bsk_link decodes it through the EdsLib runtime database.
    # The plane's identity travels as a marker file, not a cmake define: cFS
    # re-reads targets.cmake fresh in the per-CPU cmake invocations, and no -D
    # given here reaches them. A union prep removes the marker.
    if [ -n "$ORRERY_VEHICLE" ]; then
        mkdir -p "$BUILD_DIR"
        printf '%s\n' "mission_applist_${ORRERY_VEHICLE}.cmake" \
            > "$BUILD_DIR/orrery_applist_choice"
    else
        rm -f "$BUILD_DIR/orrery_applist_choice"
    fi
    # The EdsLib cache location travels by the same marker rule, for the same
    # reason: the per-CPU cmake re-reads bsk_link fresh and the -D below does
    # not reach it. The marker records which world prepared this plane, the
    # host cache or the container's build-fsw, and every later pass uses it.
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
    # cmake install never prunes, so an app the scenario dropped would survive
    # as an orphan .so in cf/; clear the install dirs first.
    rm -f "$BUILD_DIR"/exe/cpu*/cf/*.so
    DESTDIR="$BUILD_DIR" cmake --build "$BUILD_DIR" --target mission-install
    # Upstream sc stages its sample table images (sc_ats1 + sc_rts001..004)
    # beside the app, and its private header autostarts RTS 1 on power-on.
    # Those stored commands were never written by the mission, so the images
    # are removed after install; sequences arrive from the ground (CFE_TBL
    # load + SC switch) or not at all.
    rm -f "$BUILD_DIR"/exe/cpu*/cf/sc_ats1.tbl "$BUILD_DIR"/exe/cpu*/cf/sc_rts00[1-4].tbl
    # cmake prunes nothing when an app leaves the applist, so a plane rebuilt
    # after losing an app keeps that app's OBJECT tree even when the install
    # dir is clean. Only mission apps are candidates; core apps live outside
    # mission/apps and belong to every plane.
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
# refuse to fly a tree something else built (scripts/firmware.sh). Stamping runs
# as part of a successful build so the stamp cannot quietly go stale.
stamp() {
    # The stamp is per plane: build-<vehicle>/orrery_firmware.sha, over that
    # spacecraft's own fragment (firmware.sh reads ORRERY_VEHICLE).
    STAMP_FILE="$BUILD_DIR/orrery_firmware.sha" \
        bash "$HERE/../scripts/firmware.sh" stamp
}

verb="${1:-all}"
# Anything that compiles needs the core; `run` launches what is already built.
case "$verb" in prep | build | install | all) require_core ;; esac

case "$verb" in
    prep)    prep ;;
    build)   build && stamp ;;
    install) install && stamp ;;
    run)     run ;;
    all)     prep && build && install && stamp ;;
    *)       echo "usage: $0 [prep|build|install|all|run]" >&2; exit 2 ;;
esac
