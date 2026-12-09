#!/usr/bin/env bash
# The acceptance ladder, in one command, in the only order that works.
#
#   scripts/verify.sh --quick          THE FAST SCENARIO: one plant, every law that
#                                      does not need its own, minutes not hours
#   scripts/verify.sh --census         the deep census: every plant, the nightly beat
#   scripts/verify.sh                      offline + build + live (a full sweep)
#   scripts/verify.sh --tier offline       the mirrors, ~10 s
#   scripts/verify.sh --tier build         EDS database + mission image
#   scripts/verify.sh --tier live          the fleet ladder (needs the yard)
#   scripts/verify.sh --list               the plan and what each check proves
#   scripts/verify.sh --only fleet-fly      one check, by name fragment
#   scripts/verify.sh --only clock,modes   several, in one pass (comma list)
#
# TIERS ARE CUMULATIVE, on purpose. `--tier live` also runs offline and build,
# because scripts/fleet.sh launches the ALREADY-BUILT cfs_mission/mission/build/
# exe/cpu1/container-start: run a live check against a stale build directory and
# the fleet flies old firmware while the tree says otherwise. That is precisely
# the lie the fit digest was minted to catch, and a runner that let you
# ask for "just the live checks" would be handing it to you.
#
# WHY THIS FILE EXISTS. Every check predates it, and the order they had to run
# in lived in a head (this one's), which is the same as saying it lived in a
# conversation log. Five rules that have each already cost an afternoon are now
# structure rather than memory:
#
#   1. the yard is swept before any digest check - the twin check refuses to
#      anchor against a world that is already running ("start-frame anchor
#      missed: first frame at trigger was 2635"), and the sweep costs seconds;
#   2. a dirty tree does not fly digest checks - several checks record `git
#      status` as proof that the flight matched the commit, so editing files
#      under a running check voids that check's own receipt (--allow-dirty to
#      override, and know what you are voiding);
#   3. COSMOS is probed before the ground checks, not assumed: without a loaded
#      gem the wrap fails as a missing-packet timeout three minutes in, when a
#      two-second JSON-RPC call could have named the fix;
#   4. nothing is skipped quietly. A check that could not run is INCOMPLETE and
#      exits non-green with the command that fixes it - a SKIP that still
#      reports green is how a check quietly becomes folklore; and a check that
#      COULD NOT run because a dependency failed is BLOCKED, --keep-going
#      notwithstanding: collecting verdicts among peers never outranks physics;
#   4b. the yard itself now refuses stale firmware: every launcher of
#      container-start calls scripts/firmware.sh, which stamps the mission build
#      with a content hash of its inputs and refuses to boot a binary that does
#      not match this tree (ORRERY_ALLOW_STALE=1 to fly it knowingly). So even a
#      direct `scripts/fly_fleet.sh`, bypassing this runner, cannot fly
#      flight software the tree did not produce;
#   4c. a check is a command a child shell can resolve - a script or an argv, not
#       a shell function or a variable that lives only here (see below);
#   5. the yard is restored on the way out, so the standing perpetual fleet is
#      found as its operator left it (--no-restore to keep it down).
#
# Every check's own output is kept in $LOG_DIR (default
# /tmp/opencode/checks/<UTC stamp>/), one file per check: this script adds no
# verdict of its own beyond an exit code, because the checks are the authority.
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

# A bench's verdict IS its testimony, and a killed process keeps an unflushed
# stdout buffer: the 2026-12-05 hohmann gate ran 3600 s and left four lines in
# its log, because python block-buffers below ~8 KB when its stdout is a pipe
# and `timeout` then SIGTERMed it. Unbuffered, every stage line reaches the log
# the moment it is spoken, so a red gate can be read instead of inferred.
# (check_rendezvous.sh already did this for its own world; now no gate can lose
# its evidence this way.)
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
    "live|grand-tour|THE FAST SCENARIO: one plant, every law that does not need its own - the count law at the door, the operator's truth-wire read, the station's count book on both birds; each law declares its plant freshness and the session prints what each cost|bash scripts/tour_session.sh|",
    "live|cosmos-pin|the ground station on disk IS the pinned station: checkout and image tag agree|bash scripts/get_cosmos.sh --verify|ground"
    "live|truth-wire|the operator's truth-wire reader works on the first try: framed rows, planted separation [FOLDED 2026-12-09 into scripts/phase_truth.sh - same probe (sim.truth_client) and the same plant grade, live-green on a standing twin_ops yard: five framed rows in one command, median 100.000 m against the 100 m V-bar; former wrapper DELETED: git history holds the bytes, docs/fold_log.md holds the proof]|bash scripts/tour_session.sh --only truth|"
    "live|append-ats|a stored ladder is EXTENDED while it runs: the empty append is refused by name, the merged rows interleave BY TIME (NextAtsTime reads the appended 150 s before the original 180 s), AtpFreeBytes falls by the segment's own cost, the restart's skip voice speaks without double-firing (and the append waits for proof the first row fired - a torque frame on the default gains), and a REPLAYED APPEND_ATS (same bytes, count it already carried) dies at the bridge with the live ladder untouched - sc charged no error, said 'entries appended' once, free bytes unmoved|bash scripts/fly_append.sh|"
    "live|append-refusals|the three append refusals speak in GUARD order (target, source, fit), the fit refusal's three numbers match the ground's bytes converted to the craft's words, and a refused append leaves the ATS untouched|bash scripts/fly_append.sh --rung refusals|"
    "live|append-rollover|the ATP hands over mid-mission: appending to the IDLE ATS leaves the running one alone, SWITCH is queued (EID 31) for under a second and caught by a pulled housekeeping packet, and the handover is a KILL - every row left on ATS A is ABANDONED, which FCS counts as exactly four commands instead of five|bash scripts/fly_append.sh --rung rollover|"
    "live|append-jump|JUMP_ATS re-plans a RUNNING ladder: forward past a row and it resumes at the landing tag with the voice naming what it cost, past the end and the ATP DIES (its pending row never fires), with nothing running it is refused by name|bash scripts/fly_append.sh --rung jump|"
    "live|switch-drain|a rollover asked for against a DRAINING ladder is queued (EID 31, flag set on a pulled packet) then CANCELLED IN SILENCE - EID 34 never speaks, the command counter still counts the switch as accepted, and the recovery is START B, not a retry|bash scripts/fly_append.sh --rung drain|"
    "live|command-count|ENFORCEMENT in flight: stamped lands with the count quoted back, the REPLAY and the GAP both die at the door (EID 19 naming gcc/vcc/msgid, FCS unmoved), ONE resync heals and the killed frame lands, the BARE frame dies too (no count no obey), and the GS_TCP_VCC_TLM row closes the books (vcc=counter, rejected=2, bare=1, resyncs=1, offender named) and prices them: 1 refusal held for want of a number, 0 lost - the station's cost, not the craft's fault [FOLDED 2026-12-09 into scripts/phase_door.sh - same probe, one law on a standing yard, live-green; former wrapper DELETED: git history holds the bytes, docs/fold_log.md holds the proof] [FRESH PLANT REQUIRED: the count law numbers its own ground session]|bash scripts/tour_session.sh --only door|"
    "live|count-screen|the operator's half of the count law, flown FROM the station: the LOADED gem decodes all twelve rows on both birds (a same-version load installs nothing), the cure that ANSWERS is GS_TCP_RESYNC and the command after it is OBEYED, a SECOND ground's re-anchor makes this station's next frame die OUT OF WINDOW with the count and the message it carried named (LAST_BAD_*) while the station's own reply says SUCCESS, the two surfaces that look like doors and are not stay graded as such (protocol_cmd refused as unauthorized, interface_cmd moves the counter nothing), each bird keeps its own number line, and the books close accepted+3 lost+1 tagged+1 bare+0 resyncs+3 with the station left in step [FOLDED 2026-12-09 into scripts/phase_screen.sh - same probe (sim.gcc_screen_seat) and the gem-version refusal migrated with the claim, live-green on a standing yard: twelve rows on both birds, the cure answers, a desyncing second ground dies out of window naming its frame; former wrapper DELETED: git history holds the bytes, docs/fold_log.md holds the proof]|bash scripts/tour_session.sh --only screen|ground"
    "live|cam-command|a commanded eye lands on both views while the digests refuse to move|bash scripts/check_cam_command.sh|"
    "live|cam-record|image files cross the airgap byte-identical while physics refuses to move|bash scripts/check_cam_record.sh|"
    "live|cam-downlink|the ground names a file from the manifest and receives it byte-identical; the link heals without a bounce|bash scripts/check_cam_downlink.sh|ground"
    "live|cam-snap|the shutter pulse buys exactly one NEW frame: next-frame law, a pulse-only outlet, and nothing handed over free|bash scripts/check_cam_snap.sh|"
    "live|cam-store|a full store says no and spends only real receipts: inherited proven files recycle oldest-first, unproven ones stand|bash scripts/check_cam_store.sh|"
    "live|cam-ack|a class-2 receipt closes a frame's life: CF's EOT evicts on the spot, and no receipt means no eviction|bash scripts/check_cam_ack.sh|ground"
    "live|viz-record|the world's own the previous renderer recording is a real file: frames rise in sim time, a craft moved, the manifest names the decoders it ages with|bash scripts/check_viz_record.sh|"
    "live|ground-access|one verdict on two wires + an independent elevation recompute + the anchored digest that must not move (a CONTENT seat: it flies force-linked, and says so)|bash scripts/check_ground_access.sh|"
    "live|contact-door|the wire obeys the horizon: dark before AOS, silent after LOS, uplink refused in the dark, the shell's bypass heals the link mid-dark and the release re-cuts it|bash scripts/check_contact.sh|"
    "live|contact-fade|the wire obeys the margin: a pass the horizon opens and the door never does, uplink refused by margin not horizon, the bypass heals it anyway, and the console never once says IN CONTACT|bash scripts/check_fade.sh|"
    "live|contact-exhibit|three horizons one ear: the union horizon never blinks, and the door opens and shuts INSIDE it on the best-ear handoffs - IN CONTACT earned only by the site that can hear, darknesses named, the reason-note speaks at the final LOS|bash scripts/check_exhibit.sh|"
    "census|pair-digest|witness + anchored pair digests: the sim timeline, not the host clock|bash scripts/check_pair_digest.sh|"
    "census|fingerprint-scope|what the digest actually watches: a metre of orbit slips through, 1e-4 rad/s cannot|bash scripts/check_fingerprint_scope.sh|"
    "census|power|the budget speaks and the flight never hears it: digest unmoved, beacon closes the books|bash scripts/check_power.sh|"
    "census|ops-replay|the scheduled flight repeats itself AND disagrees with the reactive one|bash scripts/check_ops_replay.sh|"
    "census|fleet-fly|one world, N containers, both digests, no stale anchor|bash scripts/fly_fleet.sh|"
    "census|modes|the supervisor trips, refuses, and recovers on a live bus|bash scripts/check_plant_probe.sh --name MODES --scenario chief --duration 120 --probe sim.modes_probe|"
    "census|burn|the quota door, the per-tick stream, both ledgers on a live bus|bash scripts/check_plant_probe.sh --name BURN --scenario burn --duration inf --probe sim.burn_probe --tail \"FCS \" --tail burn --lockstep-note \"LOCKSTEP GATE DEAD: burn frames must never gate the barrier (see mission console)\"|"
    "census|fuel|the tank sells and the world withholds: EXACT-zero dry, starved ticks, an unbroken claim|bash scripts/check_plant_probe.sh --name FUEL --scenario fuel --duration inf --probe sim.fuel_probe --tail \"FCS \" --tail burn --lockstep-note \"LOCKSTEP GATE DEAD: burn frames must never gate the barrier (see mission console)\"|"
    "census|hohmann|a ground-computed transfer flies as ONE stored ATS: predicted apoapsis, circularized orbit, a stranded thin-tank ask|bash scripts/check_hohmann.sh|"
    "census|clock|the mission clock is the sensor feed's: wake-time skew under half a tick at BOTH paces|bash scripts/check_plant_probe.sh --name CLOCK --scenario chief --duration 90 --probe sim.clock_probe --probe-arg --authority-mode --probe-arg full --pace \" --pace\" --pace \"\" --leg-name paced --leg-name UNPACED --env ORRERY_LINK_GATE=force-link --tail BSK_LINK --tail TIME|"
    "census|subsecond|a tag carrying a fraction of a second fires on the frame whose timecode reads it: three-frame effect spacing at fsw 0.1, graded in frames AND the sensor frames' own SimTimeS|bash scripts/check_subsecond.sh|"
    "census|months-tag|a 30-day tag FIRES on its own frame and the 31-day rung stays stored: the clock-origin knob labels MET while physics integrates from zero, NextAtsTime reads the u64 tag whole|bash scripts/fly_months_tag.sh|"
    "census|sc-boot|the revived sequencer boots, stores nothing, refuses the phantom, answers ground|bash scripts/check_sc.sh|"
    "census|fit-handshake|the four boot verdicts: matched, silent, denied, abort|bash scripts/check_fit_handshake.sh|"
    "census|fit-report|the standing fit report: presence bytes the rows cannot see, ages that read the world's silence|bash scripts/check_fit_report.sh|"
    "census|two-eyes|one bird, two eyes, one law per eye: each keeps its own cadence and store, ids tallied on the raw port|bash scripts/check_two_eyes.sh|"
    "census|formation-eye|the sister vehicle through the whole loop: pixels have no mass, and the blob's crawl fits the orbit law|bash scripts/check_formation_eye.sh|ground"
    "census|cf-put|a composed ATS image flies INTO the craft and loads as a table; a name the craft cannot keep never leaves the ground|bash scripts/check_cf_put.sh|ground"
    "census|startup-table|the scenario is the core's wake list: silence undeclared, CAM_HK declared, heard on the raw port|bash scripts/check_startup_config.sh|"
    "census|ground-scope|the station offers each vehicle exactly what its scenario wakes - and takes it back cleanly|bash scripts/check_ground_scope.sh|ground"
    "census|scenario-image|the manifest decides which organs exist at all: cut plane boots clean, whole plane answers, union restored|bash scripts/check_scenario_image.sh|"
    "census|factory-planes|the factory face flown: per-bird planes mounted, the eye compiled only where declared, stamps mounts boots and wire agreeing bird by bird|bash scripts/check_factory_planes.sh|"
    "census|first-bird|the stranger's clean-clone proof: a git clone, a doc-extracted one-file mission, a cold plane through the shipped door, defs and a carries screen derived for a name the yard never knew|bash scripts/check_first_bird.sh|"
    "census|part-landing|the registry law flown, not asserted: one TOML line lands a registered part, and its acceptance exhibits arrive on their own|bash scripts/check_part_landing.sh|ground"
    "census|truth-exhibits|exhibits at device scale, truth uncommandable, refusal logged|bash scripts/check_truth_exhibits.sh|ground"
    "census|beacon-wrap|beacon table vs generated defs, both ways, 0 UNKNOWN|bash scripts/check_beacon_tables.sh|ground"
    "census|rendezvous|a chief climbs 80 km on two tagged legs and holds its boresight on the deputy: the plan was arithmetic before it was a table, the stare is truth-witnessed, and the flight records itself for the owner's replay|bash scripts/check_rendezvous.sh|ground"
)

declare -A TIER_RANK=([offline]=1 [build]=2 [live]=3 [census]=4)

usage() {
    # the header comment IS the help: one place, no drift
    awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "${BASH_SOURCE[0]}"
}

# A check is a command a CHILD shell must resolve (`timeout … bash -c "$cmd"`):
# a script path or an argv, never a shell function defined here, and never a
# variable that lives only in this process. Both failures of the build check were
# that mistake - rc=127 when the function was invisible to the child, then
# rc=125 when $REPO arrived as a name instead of a value (`docker: invalid spec:
# :/work`). scripts/mission_build.sh is the fix, and it is also the command a
# human would type.

while [ $# -gt 0 ]; do
    case "$1" in
        --tier) TIER="${2:?--tier wants offline, build, live, or all}"; shift 2 ;;
        --keep-going) KEEP_GOING=1; shift ;;
        --list) LIST_ONLY=1; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        --no-restore) NO_RESTORE=1; shift ;;
        --quick) ONLY="grand-tour"; TIER=live; shift ;;
        --census) TIER=census; shift ;;
        --only) ONLY="${2:?--only wants a name fragment}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "verify.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

[ "$TIER" = all ] && TIER=census
if [ -z "${TIER_RANK[$TIER]:-}" ]; then
    echo "verify.sh: no such tier '$TIER' (offline, build, live, census, all)" >&2
    exit 2
fi
WANTED_TIER="${TIER_RANK[$TIER]}"
if [ -n "$ONLY" ] && [ "$WANTED_TIER" -lt "${TIER_RANK[census]}" ]; then
    WANTED_TIER="${TIER_RANK[census]}"
fi

# --- plan -------------------------------------------------------------------
# `--only` takes one name fragment or a comma-separated list: `--only clock,modes`
# flies both in ONE pass - one offline tier, one build, one yard sweep. Asking for
# two gates and paying for two plants is what made a targeted re-flight feel
# expensive enough to skip, and "I'll just run the sweep" is how 3.3 hours came
# back on a Tuesday. A fragment that matches nothing still selects nothing, so a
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
YARD_AT_START=0
STOPPED_AT=""

yard_count() { docker ps --filter name=orrery- --format '{{.Names}}' 2>/dev/null | grep -c . || true; }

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

restore_yard() {
    local code=$?
    if [ "$SWEPT" -eq 1 ] && [ "$NO_RESTORE" -eq 0 ] && [ "$YARD_AT_START" -gt 0 ]; then
        echo "--- restoring the standing fleet ($PERPETUAL, perpetual) ---"
        DURATION=inf bash scripts/fleet.sh up "$PERPETUAL" >"$STATE_DIR/gates_restore.log" 2>&1 || {
            echo "verify.sh: RESTORE FAILED - see $STATE_DIR/gates_restore.log" >&2
            echo "          the yard is EMPTY until this succeeds; re-run:" >&2
            echo "          DURATION=inf bash scripts/fleet.sh up $PERPETUAL" >&2
        }
    fi
    if [ -n "$STOPPED_AT" ]; then
        echo "verify.sh: stopped at '$STOPPED_AT'; the rest of the ladder did not run"
    fi
    echo "logs: $LOG_DIR"
    exit "$code"
}
trap restore_yard EXIT

echo "=== orrery checks: tiers up to $TIER, logs $LOG_DIR ==="

if [ "$WANTED_TIER" -ge 3 ]; then
    YARD_AT_START="$(yard_count)"
    if [ "$YARD_AT_START" -gt 0 ] && [ "$KEEP_GOING" -eq 0 ]; then
        echo "note: $YARD_AT_START container(s) already in the yard; they will be swept and restored"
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

# Two lines per check: a sweep runs for the better part of an hour, and a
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

# What the default path is NOT proving, said before it runs rather than after
# the fact: the census tier holds back the plant-physics and cold-boot flights,
# so the ladder names the debt and the command that pays it.
if [ "$WANTED_TIER" -ge "${TIER_RANK[live]}" ] && [ "$LIST_ONLY" -eq 0 ]; then
    bash scripts/impacted_seats.sh --debt 2>&1 | sed "s/^/  census: /" || true
fi

GROUND_OK=""
while IFS='|' read -r tier name proves cmd tag; do
    [ -n "$tier" ] || continue

    # A dependency is not a peer. --keep-going collects verdicts among checks
    # that are independent of each other; it must never override the physical
    # fact that live checks fly the firmware the build tier produces. This was
    # the worse half of the rc=127 discovery: the ladder walked into the fleet
    # after its own build check had failed. Note the order - blocked live checks
    # are reported BEFORE the sweep, so a broken build does not even take the
    # operator's yard down.
    if [ "$tier" = live ] && [ -n "$BUILD_BROKEN" ]; then
        printf '%-7s %-13s %-14s  the build tier did not pass (%s)\n' \
            "$tier" "$name" "BLOCKED" "$BUILD_BROKEN"
        RESULTS+=("BLOCKED|$name")
        BLOCKED=$((BLOCKED + 1))
        continue
    fi

    RAN=$((RAN + 1))

    if [ "$tier" = live ] && [ "$SWEPT" -eq 0 ]; then
        echo "--- sweeping the yard (digest checks must anchor against nothing) ---"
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

# The verdict may only count what the plan promised. A plan that ran short is
# not success with fewer gates. Two honest ways to run short, and the verdict
# names which: a DECLARED stop (the first failure breaks the loop unless
# --keep-going) is reported as such - it stopped, not vanished; a shortfall
# with no declared stop is the runner itself failing (a drained stdin once
# turned three uneaten live gates into "ALL PASS").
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
    echo "         Fix the build; the yard was left as it was."
    exit 1
fi
if [ "$SKIPPED" -gt 0 ]; then
    echo "INCOMPLETE: $SKIPPED check(s) could not run - that is not a green sweep"
    exit 1
fi
if [ "$FAILURES" -gt 0 ]; then
    echo "FAILED: $FAILURES of $RAN check(s) did not pass"
    exit 1
fi
echo "ALL $RAN GATES PASS - tiers up to $TIER"
