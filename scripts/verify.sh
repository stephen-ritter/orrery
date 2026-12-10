#!/usr/bin/env bash
# The acceptance ladder, in one command, in the only order that works.
#
#   scripts/verify.sh                      offline + build + the mission
#   scripts/verify.sh --tier offline       the mirrors, ~10 s
#   scripts/verify.sh --tier build         EDS database + mission image
#   scripts/verify.sh --tier live          the mission (needs orrery)
#   scripts/verify.sh --list               the plan and what each check proves
#   scripts/verify.sh --only mission       the one live check, by name
#
# One live check: scripts/mission.sh flies one satellite through the project's
# capabilities in one timeline, and sim/mission.py grades it into one report
# with one verdict and one wall time: 10 features, about 4.5 minutes.
#
# Tiers are cumulative: --tier live also runs offline and build, because
# scripts/fleet.sh launches the ALREADY-BUILT cfs_mission/mission/build/
# exe/cpu1/container-start, and a live check against a stale build directory
# flies old firmware while the tree says otherwise.
#
# Structure, not memory:
#   1. orrery comes down before any digest check: anchored checks refuse to
#      anchor against a running world;
#   2. a dirty tree does not fly digest checks - the `git status` they record is
#      the receipt that the flight matched the commit (--allow-dirty overrides,
#      and the override voids what it overrides);
#   3. COSMOS is probed, not assumed: a missing gem otherwise fails as a
#      three-minute timeout when a two-second JSON-RPC call names the fix;
#   4. nothing is skipped quietly: a check that could not run is INCOMPLETE and
#      exits non-green with its fix; a check whose dependency failed is BLOCKED
#      even under --keep-going;
#   5. stale firmware is refused by scripts/firmware.sh at every boot of
#      container-start (ORRERY_ALLOW_STALE=1 to fly knowingly);
#   6. a check is a command a child shell can resolve - a script or an argv,
#      never a shell function living only here;
#   7. orrery is restored on the way out, so the standing fleet is found as its
#      operator left it (--no-restore to keep it down).
#
# Every check's output stays in $LOG_DIR (default
# /tmp/opencode/checks/<UTC stamp>/), one file per check: this script adds no
# verdict beyond an exit code, because the checks are the authority.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

TIER=live
KEEP_GOING=0
LIST_ONLY=0
ALLOW_DIRTY=0
NO_RESTORE=0
ONLY=""
GATE_TIMEOUT="${GATE_TIMEOUT:-3600}"

# A bench's verdict is its testimony, and a killed process keeps an unflushed
# stdout buffer: python block-buffers below ~8 KB when its stdout is a pipe, so
# a gate ended by `timeout` can leave its stage lines unwritten. Unbuffered,
# every line reaches the log the moment it is spoken and a red gate can be read
# instead of inferred.
export PYTHONUNBUFFERED=1
LOG_DIR="${GATE_LOG_DIR:-/tmp/opencode/checks/$(date -u +%Y%m%d-%H%M%SZ)}"
STATE_DIR="${STATE_DIR:-/tmp/opencode}"
PERPETUAL="${PERPETUAL_SCENARIO:-sim/scenarios/twin_ops.toml}"

# tier | check | what it proves | command | tag
GATES=(
    "offline|pytest|mirrors, registry, coverage, policy, fit handshake|uv run pytest -q|"
    "offline|ruff|no lint debt|uv run ruff check .|"
    "offline|format|generated and hand-written surfaces are formatted|uv run ruff format --check .|"
    "offline|types|no untyped drift in the harness|uv run ty check .|"
    "build|cfs-pin|the core on disk IS the pinned core: right commit, pristine, complete|bash scripts/fetch_cfs.sh --verify|"
    "build|edslink|EDS database + binding: each container's REAL size, checked against struct.pack|bash edslink/build.sh all|"
    "build|mission-build|cFS builds, every registry row resolves against the linked schema|bash scripts/mission_build.sh|"
    "live|mission|one satellite, ten features, one report: identity, the loop, the door, imaging, the store, a file down, the ladder, comms, scope, reboot|bash scripts/mission.sh|"
)

declare -A TIER_RANK=([offline]=1 [build]=2 [live]=3)

usage() {
    # the header comment IS the help: one place, no drift
    awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "${BASH_SOURCE[0]}"
}

# A check is a command a CHILD shell must resolve (`timeout … bash -c "$cmd"`):
# a script path or an argv, never a shell function defined here, and never a
# variable that lives only in this process. rc=127 came from the invisible
# function and rc=125 from $REPO arriving as a name instead of a value
# (`docker: invalid spec: :/work`). scripts/mission_build.sh is both fixes.

while [ $# -gt 0 ]; do
    case "$1" in
        --tier) TIER="${2:?--tier wants offline, build, live, or all}"; shift 2 ;;
        --keep-going) KEEP_GOING=1; shift ;;
        --list) LIST_ONLY=1; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        --no-restore) NO_RESTORE=1; shift ;;
        --only) ONLY="${2:?--only wants a name fragment}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "verify.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

[ "$TIER" = all ] && TIER=live
if [ -z "${TIER_RANK[$TIER]:-}" ]; then
    echo "verify.sh: no such tier '$TIER' (offline, build, live, all)" >&2
    exit 2
fi
WANTED_TIER="${TIER_RANK[$TIER]}"
# --only names a gate wherever it lives: asking for one thing should never be
# limited by which shelf it was filed on.
if [ -n "$ONLY" ] && [ "$WANTED_TIER" -lt "${TIER_RANK[live]}" ]; then
    WANTED_TIER="${TIER_RANK[live]}"
fi

# --- plan -------------------------------------------------------------------
# `--only` takes one name fragment or a comma-separated list, and a pass pays for
# the tiers once however many gates it selects. A fragment that matches nothing still selects nothing, so a
# typo says so in the plan rather than quietly flying less.
wanted_by_name() {
    local name="$1" frag
    [ -z "$ONLY" ] && return 0
    local IFS=','
    for frag in $ONLY; do
        frag="${frag// /}"
        [ -n "$frag" ] || continue
        # shellcheck disable=SC2254  # the fragment is the pattern, that is the feature
        [[ "$name" == *"${frag//\*/*}"* ]] && return 0
    done
    return 1
}

selected() {
    local entry tier name proves cmd tag rank
    for entry in "${GATES[@]}"; do
        IFS='|' read -r tier name proves cmd tag <<<"$entry"
        rank="${TIER_RANK[$tier]}"
        [ "$rank" -le "$WANTED_TIER" ] || continue
        wanted_by_name "$name" || continue
        printf '%s\n' "$tier|$name|$proves|$cmd|$tag"
    done
}

if [ "$LIST_ONLY" -eq 1 ]; then
    echo "tiers up to: $TIER    logs: $LOG_DIR"
    while IFS='|' read -r tier name proves cmd tag; do
        printf '  [%-7s] %-14s %s\n' "$tier" "$name" "$proves"
        if [ -n "$tag" ]; then
            printf '  %17s (COSMOS is probed with one JSON-RPC call before this runs)\n' ""
        fi
        printf '  %17s $ %s\n' "" "$cmd"
    done < <(selected)
    exit 0
fi

# --- preflight --------------------------------------------------------------
mkdir -p "$LOG_DIR"
RESULTS=()
FAILURES=0
SKIPPED=0
BLOCKED=0
RAN=0
BUILD_BROKEN=""
SWEPT=0
FLEET_AT_START=0
STOPPED_AT=""

fleet_count() { docker ps --filter name=orrery- --format '{{.Names}}' 2>/dev/null | grep -c . || true; }

# The probe asks for the thing the ground checks actually need, not for a web
# server: COSMOS answers JSON-RPC all day with no orrery gem loaded, and the
# wrap would then die on an unknown target three minutes in.
cosmos_answers() {
    GROUND_WHY="$(uv run python -c 'import sys

try:
    from sim.cosmos_api import login, rpc

    targets = set(rpc(login(), "get_target_names"))
except Exception as exc:  # noqa: BLE001 - "not ready" has many shapes, one message
    sys.exit(f"COSMOS did not answer: {type(exc).__name__}: {str(exc).splitlines()[0]}")

missing = sorted({"SAT_CHIEF", "TRUTH_CHIEF"} - targets)
if missing:
    sys.exit(f"loaded targets lack {missing} - the orrery gem is not loaded")
' </dev/null 2>&1)"
    [ -z "$GROUND_WHY" ]
}

restore_fleet() {
    local code=$?
    if [ "$SWEPT" -eq 1 ] && [ "$NO_RESTORE" -eq 0 ] && [ "$FLEET_AT_START" -gt 0 ]; then
        echo "--- restoring the standing fleet ($PERPETUAL, perpetual) ---"
        DURATION=inf bash scripts/fleet.sh up "$PERPETUAL" >"$STATE_DIR/gates_restore.log" 2>&1 || {
            echo "verify.sh: RESTORE FAILED - see $STATE_DIR/gates_restore.log" >&2
            echo "          the fleet is EMPTY until this succeeds; re-run:" >&2
            echo "          DURATION=inf bash scripts/fleet.sh up $PERPETUAL" >&2
        }
    fi
    if [ -n "$STOPPED_AT" ]; then
        echo "verify.sh: stopped at '$STOPPED_AT'; the rest of the ladder did not run"
    fi
    echo "logs: $LOG_DIR"
    exit "$code"
}
trap restore_fleet EXIT

echo "=== orrery checks: tiers up to $TIER, logs $LOG_DIR ==="

if [ "$WANTED_TIER" -ge 3 ]; then
    FLEET_AT_START="$(fleet_count)"
    if [ "$FLEET_AT_START" -gt 0 ] && [ "$KEEP_GOING" -eq 0 ]; then
        echo "note: $FLEET_AT_START container(s) already running; they will be torn down and restored"
    fi
    if [ -n "$(git status --porcelain)" ] && [ "$ALLOW_DIRTY" -eq 0 ]; then
        echo "verify.sh: the tree is DIRTY, and live checks record 'git status' as their receipt."
        echo "          Commit or stash first, or pass --allow-dirty to fly anyway"
        echo "          (that voids the receipt those checks are collecting)."
        git status --porcelain | sed 's/^/            /'
        STOPPED_AT="dirty tree"
        exit 1
    fi
    if ! docker info >/dev/null 2>&1; then
        echo "verify.sh: docker is not answering, and every live check is a container" >&2
        STOPPED_AT="no docker"
        exit 1
    fi
fi

TIMEOUT_BIN=""
command -v timeout >/dev/null 2>&1 && TIMEOUT_BIN="timeout ${GATE_TIMEOUT}s"

# Two lines per check: a teardown runs for the better part of an hour, and a
# single line written only when a check finishes looks like a hang from the
# third check onward.
run_gate() {
    local tier=$1 name=$2 proves=$3 cmd=$4 log="$LOG_DIR/$1-$2.log"
    local start rc dur status
    printf '%-7s %-13s running    %s\n' "$tier" "$name" "$proves"
    start=$SECONDS
    # shellcheck disable=SC2086  # word splitting of TIMEOUT_BIN is the point
    # </dev/null is load-bearing: this runs inside `while read` over the gate
    # plan, so a gate (or a tool it spawns) that reads stdin DRAINS the rest
    # of the plan - three live gates went uneaten this way while the verdict
    # cheerfully counted only what survived. Gates get no stdin. Ever.
    $TIMEOUT_BIN bash -c "$cmd" </dev/null >"$log" 2>&1
    rc=$?
    dur=$((SECONDS - start))
    if [ "$rc" -eq 0 ]; then
        status=PASS
    elif [ "$rc" -eq 124 ]; then
        status="TIMEOUT (${GATE_TIMEOUT}s)"
    else
        status="FAIL (rc=$rc)"
    fi
    printf '        %-13s %-14s %ss\n' "" "$status" "$dur"
    [ "$status" = PASS ] || printf '                 log: %s\n' "$log"
    RESULTS+=("$status|$name")
    [ "$status" = PASS ] && return 0
    return 1
}

GROUND_OK=""
while IFS='|' read -r tier name proves cmd tag; do
    [ -n "$tier" ] || continue

    # A dependency is not a peer: --keep-going collects verdicts among
    # independent checks and must never override the fact that live checks fly
    # the firmware the build tier produces. Blocked live checks are reported
    # BEFORE the teardown, so a broken build does not even take the operator's
    # orrery down.
    if [ "$tier" = live ] && [ -n "$BUILD_BROKEN" ]; then
        printf '%-7s %-13s %-14s  the build tier did not pass (%s)\n' \
            "$tier" "$name" "BLOCKED" "$BUILD_BROKEN"
        RESULTS+=("BLOCKED|$name")
        BLOCKED=$((BLOCKED + 1))
        continue
    fi

    RAN=$((RAN + 1))

    if [ "$tier" = live ] && [ "$SWEPT" -eq 0 ]; then
        echo "--- tearing down the fleet (digest checks must anchor against nothing) ---"
        bash scripts/fleet.sh down </dev/null >"$LOG_DIR/sweep.log" 2>&1 || true
        SWEPT=1
    fi

    if [ "$tag" = ground ]; then
        if [ -z "$GROUND_OK" ]; then
            if cosmos_answers; then
                GROUND_OK=1
            else
                GROUND_OK=0
            fi
        fi
        if [ "$GROUND_OK" = 0 ]; then
            printf '%-7s %-13s %-14s  %s\n' "$tier" "$name" "INCOMPLETE" \
                "${GROUND_WHY:-COSMOS JSON-RPC did not answer}" | cut -c1-150
            echo "                 fix: bash scripts/cosmos_stack.sh   (loads the current gem)"
            RESULTS+=("INCOMPLETE|$name")
            SKIPPED=$((SKIPPED + 1))
            [ "$KEEP_GOING" -eq 1 ] && continue
            STOPPED_AT="$name (COSMOS not loaded)"
            exit 1
        fi
    fi

    if ! run_gate "$tier" "$name" "$proves" "$cmd"; then
        if [ "$tier" = build ]; then
            BUILD_BROKEN="$name"
        fi
        if [ "$KEEP_GOING" -eq 1 ]; then
            FAILURES=$((FAILURES + 1))
            continue
        fi
        FAILURES=$((FAILURES + 1))
        STOPPED_AT="$name"
        break
    fi
done < <(selected | tee "$LOG_DIR/gate-plan.txt")

# The verdict may only count what the plan promised; a plan that ran short is
# not success with fewer gates. A DECLARED stop (the first failure breaks the
# loop unless --keep-going) reports as such - it stopped, not vanished - and a
# shortfall with no declared stop is the runner itself failing.
PLANNED=$(grep -c . "$LOG_DIR/gate-plan.txt" 2>/dev/null || echo 0)
if [ "$PLANNED" -ne "$RAN" ]; then
    if [ -n "$STOPPED_AT" ]; then
        echo "verify.sh: the ladder STOPPED at '$STOPPED_AT' with the plan short -"
        echo "           plan had $PLANNED, $RAN ran, $((PLANNED - RAN)) gates never flew."
    else
        echo "verify.sh: the runner lost gates UNDECLARED - plan had $PLANNED, $RAN ran."
        echo "           planned:"
        cut -d'|' -f2 "$LOG_DIR/gate-plan.txt" | sed 's/^/             /'
    fi
    echo "           the verdict above is INCOMPLETE, not green."
    exit 1
fi

# --- verdict ----------------------------------------------------------------
echo
echo "=== verdict ==="
for result in "${RESULTS[@]}"; do
    printf '  %-14s %s\n' "${result%%|*}" "${result#*|}"
done
if [ "$BLOCKED" -gt 0 ]; then
    echo "BLOCKED: $BLOCKED check(s) never ran - the build tier failed ($BUILD_BROKEN)"
    echo "         Fix the build; the fleet was left as it was."
    exit 1
fi
if [ "$SKIPPED" -gt 0 ]; then
    echo "INCOMPLETE: $SKIPPED check(s) could not run - that is not a green run"
    exit 1
fi
if [ "$FAILURES" -gt 0 ]; then
    echo "FAILED: $FAILURES of $RAN check(s) did not pass"
    exit 1
fi
echo "ALL $RAN GATES PASS - tiers up to $TIER"
