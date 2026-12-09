#!/usr/bin/env bash
# The mission build, in the only form that works: inside the cFS image, as
# the host user, with the repo mounted at /work.
#
#   scripts/mission_build.sh [prep|build|install|all|run]   (default: all)
#   ORRERY_VEHICLE=chief scripts/mission_build.sh all       (one bird's plane)
#
# Three things happen here, in this order, each because it was once missing:
#
#   1. the IMAGE exists. On a fresh machine the tag does not, and a Docker
#      Hub pull fails for an image defined by a file in this repository;
#      building it once from that file beats being a registry nobody keeps
#      current.
#   2. the CORE exists. `scripts/fetch_cfs.sh` runs INSIDE the container,
#      where git can write the tree and a fresh clone needs only network.
#      Idempotent: on a normal machine it costs half a second and one log
#      line naming the core that will be compiled against.
#   3. the build itself, and its provenance stamp (`build.sh` ends by
#      stamping a content hash of its inputs; every launcher demands it).
#
# WHY A FILE AND NOT A LINE IN verify.sh: checks run in a child shell
# (`timeout … bash -c`), where a shell function is invisible - first rc=127
# ("command not found"), then rc=125 when the function carried $REPO instead
# of its value. A script is the same command a human types, and a script
# cannot be invisible to anything.
#
# Container ONLY: cfs_mission/mission/build/CMakeCache.txt remembers /work,
# so a host run fails cmake's source-directory check - harmlessly, and with
# no binary at the end.
#
# --user is not cosmetic: launchers boot the mission as the host user, and a
# root-owned build tree aborts PSP boot with 'open: Permission denied'.
# --hostname and USER are pinned here for the opposite reason they are NOT
# pinned in the launchers: cFE compiles BUILDUSER and BUILDHOST into
# core-cpu1 and the GNU build-id hashes them, so two containers used to
# yield two binaries differing in 30 bytes with identical physics - "did my
# build change anything?" was then unanswerable by digest. Pinned, a build
# differs from any other build of the same tree only in the build-minute
# cFE stamps: two builds inside one minute are byte-identical, and a diff
# larger than a minute's worth is a real change.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${RUNTIME:-docker}"
CFS_IMAGE="${CFS_IMAGE:-orrery-cfs:dev}"
VERB="${1:-all}"

case "$VERB" in
    prep | build | install | all | run) ;;
    *)
        echo "usage: $0 [prep|build|install|all|run]" >&2
        exit 2
        ;;
esac

if ! "$RUNTIME" info >/dev/null 2>&1; then
    echo "mission_build: $RUNTIME is not answering - the mission builds only inside $CFS_IMAGE" >&2
    exit 1
fi

if ! "$RUNTIME" image inspect "$CFS_IMAGE" >/dev/null 2>&1; then
    echo "mission_build: no $CFS_IMAGE here yet - building it from docker/cfs.Dockerfile"
    echo "               (once, a couple of minutes: scripts/image.sh)"
    CFS_IMAGE="$CFS_IMAGE" bash "$REPO/scripts/image.sh" cfs
fi

# The recorder sizes the flying scenario declared must be on disk before cmake
# sees the app that includes them (codegen/emit_store). A scenario's own header
# is left exactly as the yard door landed it; an absent one lands as the union
# default - no vehicle claims a recorder - because a quiet yard means the union,
# and a build that failed for a missing generated file teaches nothing about
# the flight software it never reached.
[ -f "$REPO/cfs_mission/mission/orrery_defs/inc/orrery_store.h" ] ||
    (cd "$REPO" && uv run python -m codegen.emit_store >/dev/null)

# Factory face (FIRMWARE-FACTORY step 1a): `ORRERY_VEHICLE=chief` in the host
# environment builds ONE bird's plane (`mission/build-chief`) instead of the
# shared one. The name is checked here so the host refuses its own typos
# before a container starts; build.sh re-checks in case it was run directly.
RUN_ARGS=()
if [ -n "${ORRERY_VEHICLE:-}" ]; then
    if ! [[ "$ORRERY_VEHICLE" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
        echo "mission_build: ORRERY_VEHICLE=$ORRERY_VEHICLE names no plane" \
            "(lowercase alphanumerics, - and _)" >&2
        exit 2
    fi
    RUN_ARGS=(-e "ORRERY_VEHICLE=$ORRERY_VEHICLE")
fi

exec "$RUNTIME" run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
    --hostname orrery-build -e USER=orrery-build \
    "${RUN_ARGS[@]}" \
    -v "$REPO":/work "$CFS_IMAGE" \
    bash -c 'set -euo pipefail
        cd /work
        scripts/fetch_cfs.sh
        # The container gets its OWN edslink cache (build-fsw). The one at
        # edslink/build belongs to the host - it carries the CPython binding
        # the tests import, and a CMake cache refuses to be reinterpreted from
        # a different path, so a container that configured it poisoned every
        # host build afterwards (and vice versa: measured, both directions).
        # Static archives rebuilt here cost seconds and are byte-identical;
        # edslink/build.sh now also refuses across worlds if anyone routes it
        # back into the shared directory by hand.
        export EDSLINK_BUILD_DIR=/work/edslink/build-fsw
        cd cfs_mission
        exec ./build.sh "$1"' _ "$VERB"
