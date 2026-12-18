#!/usr/bin/env bash
# Prep, build, install and stamp the orrery cFS mission against the unmodified
# core that scripts/fetch_cfs.sh fetches.
#
# Run inside orrery-firmware:dev, as the firmware service does, or as the host user
# (scripts/mission_build.sh); a root-owned tree breaks PSP boot. Host needs
# fs.mqueue.msg_max >= 32.
#
# usage: build.sh [prep|build|install|all|run]
# Environment: CFS_DIR, ORRERY_VEHICLE, BUILD_DIR, JOBS, EDSLINK_BUILD_DIR,
#              CFE_EDS_ENABLED, INSTALL_DEST (where install puts exe/, default
#              BUILD_DIR), ORRERY_NO_STAMP=1 (the caller stamps; services/firmware.py).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFS_DIR="${CFS_DIR:-$HERE/cFS}"
MISSION_DIR="$HERE/mission"
# ORRERY_VEHICLE selects mission/build-<vehicle>; unset selects the all-parts mission/build.
ORRERY_VEHICLE="${ORRERY_VEHICLE:-}"
export ORRERY_VEHICLE
if [ -n "$ORRERY_VEHICLE" ] && ! [[ "$ORRERY_VEHICLE" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "build.sh: ORRERY_VEHICLE=$ORRERY_VEHICLE names no safe build" \
        "(lowercase alphanumerics, - and _)" >&2
    exit 2
fi
BUILD_DIR="${BUILD_DIR:-$MISSION_DIR/build${ORRERY_VEHICLE:+-$ORRERY_VEHICLE}}"
INSTALL_DEST="${INSTALL_DEST:-$BUILD_DIR}"
JOBS="${JOBS:-$(nproc)}"
EDSLINK_BUILD_DIR="${EDSLINK_BUILD_DIR:-$HERE/../edslink/build}"

# Fail early, with the fix, when the cFS core has not been fetched.
require_core() {
    if [[ ! -f "$CFS_DIR/cfe/modules/core_api/fsw/inc/cfe.h" ]]; then
        echo "build.sh: no cFS core at $CFS_DIR" >&2
        echo "          fetch the pinned one:  scripts/fetch_cfs.sh" >&2
        exit 1
    fi
}

# Remove a build tree whose cache names a compiler or make program this toolchain lacks:
# cmake cannot reconfigure such a tree, it only fails its compiler check.
drop_foreign_cache() {
    local dir="$1" tool
    [[ -f "$dir/CMakeCache.txt" ]] || return 0
    while read -r tool; do
        if [[ -n "$tool" && ! -x "$tool" ]]; then
            echo "build.sh: $dir was configured with $tool, which this toolchain lacks;" \
                "building it from scratch" >&2
            rm -rf "$dir"
            return 0
        fi
    done < <(sed -nE 's/^CMAKE_(C_COMPILER|MAKE_PROGRAM):[A-Z]+=//p' "$dir/CMakeCache.txt")
}

edslink_prep() {
# Build the EdsLib database bsk_link links, rebuilding when any EDS XML is newer.
    drop_foreign_cache "$EDSLINK_BUILD_DIR"
    local archive="$EDSLINK_BUILD_DIR/obj/orrery_eds_db.a"
    if [[ ! -f "$archive" ]] ||
        find "$HERE/mission/orrery_defs/eds" -name '*.xml' -newer "$archive" 2>/dev/null | grep -q .; then
        # edslink/build.sh takes one verb per call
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
    drop_foreign_cache "$BUILD_DIR"
    # search-path entries are PARENTS of module directories
    export CFS_APP_PATH="$MISSION_DIR/apps"
    # The vehicle's app list is passed as a marker file: cFS's per-CPU cmake
    # passes do not see -D options given here.
    if [ -n "$ORRERY_VEHICLE" ]; then
        mkdir -p "$BUILD_DIR"
        printf '%s\n' "mission_applist_${ORRERY_VEHICLE}.cmake" \
            > "$BUILD_DIR/orrery_applist_choice"
    else
        rm -f "$BUILD_DIR/orrery_applist_choice"
    fi
    # The edslink build dir is passed the same way.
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
    # cmake install never prunes, so clear old app modules first.
    rm -f "$INSTALL_DEST"/exe/cpu*/cf/*.so
    DESTDIR="$INSTALL_DEST" cmake --build "$BUILD_DIR" --target mission-install
    # ATSs come from the ground. Every CPU keeps RTS 1 to 6: SC starts RTS 1 at boot.
    local cf
    for cf in "$INSTALL_DEST"/exe/cpu*/cf; do
        rm -f "$cf/sc_ats1.tbl"
    done
    prune_orphan_apps
}

# Delete object trees of mission apps no longer in this build's app list.
prune_orphan_apps() {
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

# Write the provenance stamp launchers check (scripts/firmware.sh).
stamp() {
    [ "${ORRERY_NO_STAMP:-0}" = 1 ] && return 0
    STAMP_FILE="$BUILD_DIR/orrery_firmware.sha" \
        bash "$HERE/../scripts/firmware.sh" stamp
}

verb="${1:-all}"
case "$verb" in prep | build | install | all) require_core ;; esac

case "$verb" in
    prep)    prep ;;
    build)   build && stamp ;;
    install) install && stamp ;;
    run)     run ;;
    all)     prep && build && install && stamp ;;
    *)       echo "usage: $0 [prep|build|install|all|run]" >&2; exit 2 ;;
esac
