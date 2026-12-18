#!/usr/bin/env bash
# Firmware provenance: refuse to launch firmware this tree did not build.
#
#   scripts/firmware.sh stamp   write the stamp (cfs_mission/build.sh runs this)
#   scripts/firmware.sh check   fail if the stamp disagrees with this tree
#   scripts/firmware.sh current exit 0 if the build matches this tree, silently
#   scripts/firmware.sh hash    print the provenance hash
#   scripts/firmware.sh inputs  print the files the hash covers
#
# The stamp is a content hash (mtimes change on checkout) of the build inputs
# under cfs_mission/ plus the cFS pin. ORRERY_ALLOW_STALE=1 skips the check.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# ORRERY_VEHICLE selects mission/build-<vehicle>/; unset selects the all-parts mission/build/.
ORRERY_VEHICLE="${ORRERY_VEHICLE:-}"
if [ -n "$ORRERY_VEHICLE" ] && ! [[ "$ORRERY_VEHICLE" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "firmware.sh: ORRERY_VEHICLE=$ORRERY_VEHICLE names no build" \
        "(lowercase alphanumerics, - and _)" >&2
    exit 2
fi
FIRMWARE_DIR="$REPO/cfs_mission/mission/build${ORRERY_VEHICLE:+-$ORRERY_VEHICLE}"
EXE_DIR="${EXE_DIR:-$FIRMWARE_DIR/exe/cpu1}"
STAMP_FILE="${STAMP_FILE:-$FIRMWARE_DIR/orrery_firmware.sha}"
LOCK="${CFS_LOCK:-$REPO/cfs_mission/cfs.lock}"
GIT=(git -C "$REPO" -c safe.directory='*')

die() {
    echo "firmware.sh: $*" >&2
    exit 1
}

# The pinned cFS commit from cfs.lock, read with grep so it works inside and outside
# the build container. tests/test_firmware_guard.py keeps it in step with fetch_cfs.sh.
cfs_pin() {
    local pin
    pin=$(grep -m1 -E '^[[:space:]]*commit[[:space:]]*=' "$LOCK" 2>/dev/null |
        sed -E 's/^[^=]*=[[:space:]]*"([^"]*)".*/\1/')
    [ "${#pin}" -eq 40 ] ||
        die "cannot read a 40-character 'commit' from $LOCK - the cFS pin is unreadable"
    printf '%s\n' "$pin"
}

# The compiler the build uses, as target triple and version, or "none" without gcc.
toolchain() {
    if command -v gcc >/dev/null 2>&1; then
        printf '%s %s\n' "$(gcc -dumpmachine)" "$(gcc -dumpfullversion)"
    else
        echo none
    fi
}

# The cFS commit checked out on disk, or empty.
cfs_checkout() {
    local dir
    dir=$(grep -m1 -E '^[[:space:]]*checkout[[:space:]]*=' "$LOCK" 2>/dev/null |
        sed -E 's/^[^=]*=[[:space:]]*"([^"]*)".*/\1/')
    [ -n "$dir" ] && [ -d "$REPO/$dir" ] || return 0
    git -C "$REPO/$dir" -c safe.directory='*' rev-parse HEAD 2>/dev/null || echo "unreadable"
}


# Files the stamp covers: tracked files under cfs_mission/ except *.md and cfs.lock
# (its commit is hashed separately), plus the generated app-list fragment, store
# header, table defaults header and app-list marker. tests/test_firmware_guard.py
# pins this set.
provenance_inputs() {
    # NUL-separated so paths may contain spaces.
    (
        cd "$REPO" 2>/dev/null || die "cannot enter $REPO to list its inputs"
        {
            "${GIT[@]}" ls-files -z -- cfs_mission 2>/dev/null |
                grep -zv -E '\.md$|^cfs_mission/cfs\.lock$'
            if [ -n "$ORRERY_VEHICLE" ]; then
                # A vehicle stamp requires that vehicle's app-list fragment.
                frag="cfs_mission/mission/orrery_defs/mission_applist_${ORRERY_VEHICLE}.cmake"
                [ -f "$frag" ] ||
                    die "vehicle stamp needs its fragment $frag - land it with codegen.emit_applist --vehicle"
                printf '%s\0' "$frag"
            elif [ -f cfs_mission/mission/orrery_defs/mission_applist.cmake ]; then
                printf 'cfs_mission/mission/orrery_defs/mission_applist.cmake\0'
            fi
            # Generated store sizes, compiled into bsk_link.
            if [ -f cfs_mission/mission/orrery_defs/inc/orrery_store.h ]; then
                printf 'cfs_mission/mission/orrery_defs/inc/orrery_store.h\0'
            fi
            # Generated table defaults, built into the default table images.
            if [ -f cfs_mission/mission/orrery_defs/inc/orrery_tables.h ]; then
                printf 'cfs_mission/mission/orrery_defs/inc/orrery_tables.h\0'
            fi
            # The app-list choice cmake read for this build.
            if [ -f "${FIRMWARE_DIR#"$REPO"/}/orrery_applist_choice" ]; then
                printf '%s\0' "${FIRMWARE_DIR#"$REPO"/}/orrery_applist_choice"
            fi
        } | LC_ALL=C sort -z
    )
}

# sha256 over "hash  path" lines in a fixed order, plus the cFS pin and toolchain lines.
provenance() {
    # Run from the repo root: input paths are root-relative.
    (
        cd "$REPO" 2>/dev/null || die "cannot enter $REPO to hash it"
        local -a inputs=()
        mapfile -d '' -t inputs < <(provenance_inputs)
        [ "${#inputs[@]}" -gt 0 ] || die "no build inputs under cfs_mission/ - refusing to hash nothing"
        # Hash before piping so a missing file aborts instead of yielding a partial hash.
        local sums
        # -r: sha256sum with no arguments would hang reading stdin.
        sums=$(printf '%s\0' "${inputs[@]}" | xargs -0 -r sha256sum) ||
            die "a tracked cfs_mission file is missing from the tree - nothing trustworthy to hash"
        {
            printf '%s\n' "$sums"
            echo "cfs-pin $(cfs_pin)"
            echo "toolchain $(toolchain)"
        } | sha256sum | awk '{print $1}'
    )
}

# Fail unless the cFS checkout on disk is at the pinned commit.
check_core() {
    local got want
    want=$(cfs_pin) || return 1
    got=$(cfs_checkout)
    if [ -z "$got" ]; then
        echo "firmware: the cFS core is not fetched ($(lock_checkout))"
        echo "          fetch it:  scripts/fetch_cfs.sh"
        return 1
    fi
    if [ "$got" = "unreadable" ]; then
        echo "firmware: $(lock_checkout) exists but is not a readable git checkout"
        echo "          check it:  scripts/fetch_cfs.sh --verify"
        return 1
    fi
    if [ "$got" != "$want" ]; then
        echo "firmware: THE cFS CORE IS NOT THE PINNED ONE"
        echo "          on disk  ${got:0:12}"
        echo "          pinned   ${want:0:12} ($(lock_tag))"
        echo "          the core is pristine by rule: scripts/fetch_cfs.sh --verify names"
        echo "          the difference, and moves the pin only when that is the decision."
        return 1
    fi
    return 0
}

lock_checkout() {
    grep -m1 -E '^[[:space:]]*checkout[[:space:]]*=' "$LOCK" 2>/dev/null |
        sed -E 's/^[^=]*=[[:space:]]*"([^"]*)".*/\1/'
}

lock_tag() {
    grep -m1 -E '^[[:space:]]*tag[[:space:]]*=' "$LOCK" 2>/dev/null |
        sed -E 's/^[^=]*=[[:space:]]*"([^"]*)".*/\1/'
}


cmd=${1:-check}
case "$cmd" in
    hash)
        provenance
        ;;
    inputs)
        provenance_inputs | tr '\0' '\n'
        ;;
    stamp)
        # never stamp a build of an unpinned core
        check_core || exit 1
        hash=$(provenance) || exit 1
        mkdir -p "$(dirname "$STAMP_FILE")"
        printf '%s\n' "$hash" >"$STAMP_FILE" || die "cannot write $STAMP_FILE"
        echo "firmware: stamped provenance ${hash:0:12} (cFS $(cfs_pin | cut -c1-7))"
        ;;
    check)
        if [ "${ORRERY_ALLOW_STALE:-0}" = 1 ]; then
            echo "firmware: STALE FLYING - ORRERY_ALLOW_STALE=1, provenance not checked"
            exit 0
        fi
        want=$(provenance) || exit 1
        if [ ! -x "$EXE_DIR/core-cpu1" ]; then
            echo "firmware: nothing built at $EXE_DIR"
            echo "          build it:  ORRERY_VEHICLE=${ORRERY_VEHICLE:-<vehicle>} scripts/mission_build.sh all"
            exit 1
        fi
        if [ ! -f "$STAMP_FILE" ]; then
            echo "firmware: no provenance stamp at $STAMP_FILE"
            echo "          the binary predates this guard (or the build tree was partly"
            echo "          wiped). Rebuild once - build.sh stamps from now on - or fly it"
            echo "          knowingly with ORRERY_ALLOW_STALE=1."
            exit 1
        fi
        got=$(head -n1 "$STAMP_FILE")
        if [ "$got" != "$want" ]; then
            echo "firmware: THE MISSION ON DISK WAS NOT BUILT FROM THIS TREE"
            echo "          stamped $got"
            echo "          this tree $want"
            echo "          rebuild it (build.sh stamps), or ORRERY_ALLOW_STALE=1 to fly"
            echo "          the old binary knowingly."
            exit 1
        fi
        check_core || exit 1
        echo "firmware: provenance OK ${want:0:12} (cFS $(cfs_pin | cut -c1-7))"
        ;;
    current)
        if [ "${ORRERY_ALLOW_STALE:-0}" = 1 ]; then
            exit 0
        fi
        want=$(provenance) || exit 1
        [ -x "$EXE_DIR/core-cpu1" ] || exit 1
        [ -f "$STAMP_FILE" ] || exit 1
        [ "$(head -n1 "$STAMP_FILE")" = "$want" ] || exit 1
        check_core >/dev/null || exit 1
        ;;
    *)
        die "unknown verb '$cmd' (stamp, check, current, hash, inputs)"
        ;;
esac
