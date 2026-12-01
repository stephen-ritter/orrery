#!/usr/bin/env bash
# First-bird flight: the stranger's clean-clone proof (FACTORY 3c).
#
#   scripts/check_first_bird.sh        (~15 min; it takes the yard and returns it)
#
# Rung 3's exit line, flown rather than promised: a stranger writes one
# TOML file and the whole circuit answers - compose learns the bird from
# the file, the mission init builds ITS plane cold, the boot door reads
# its own wake list, the ground derives defs and a carries screen for a
# name nobody ever added anywhere. No edits outside the file. Ever.
#
# What makes it a proof and not a demo:
#   - CLONE-FIRST: a `git clone` of this tree, not this tree;
#   - the scenario is EXTRACTED FROM THE DOC (the `my-first-bird` fence
#     in docs/your_first_mission.md): the doc is executable or this bench
#     goes red - the five-edit tour cannot quietly rot into fiction;
#   - the yard's pinned cFS SOURCE rides into the clone (a 500 MB fetch
#     is not what this rung exists to re-test) - but NOTHING COMPILED
#     does: `up` on the cold clone yard is the stranger's own first
#     command, and the shipped init builds union and bird plane alike.
#     A bench that pre-builds what its flyer must build leaves that door
#     untested (dead-wire law, 2026-12-01: a door no flight trusted is a
#     door no test tested);
#   - ground side in the clone: regen_defs writes SAT_WREN's defs AND the
#     derived carries screen, then every widget on that screen is
#     re-checked against the defs it will run on;
#   - bench laws honored: the fleet found flying is taken down and
#     restored on exit (RESTORE_FLEET=1, part-landing's precedent), the
#     clone tears down with the run, and no host file is edited (host
#     git status checked unchanged at the end).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${RUNTIME:-docker}"
WORK="${WORK:-/tmp/opencode/first_bird}"
CLONE="$WORK/clone"
DOC="$REPO/docs/your_first_mission.md"
SCEN_REL="sim/scenarios/my_first_bird.toml"
OPERATIONAL="sim/scenarios/twin_ops.toml"
DURATION="${DURATION:-120}"          # world seconds; the digest prints at its end
RESTORE_FLEET="${RESTORE_FLEET:-1}"  # 0 = leave the yard quiet (runner-owned chains)
BIRD=wren
FLEET_WAS_UP=0
SUCCEEDED=0

restore() {
    local rc=$?
    # landing order: the clone's fleet first (its project, its containers),
    # then the clone itself, then the operator's yard back the way it was
    if [ -d "$CLONE" ]; then
        (cd "$CLONE" && bash scripts/fleet.sh down "$SCEN_REL" >/dev/null 2>&1) || true
        rm -rf "$WORK"
    fi
    if [ "$RESTORE_FLEET" = 1 ] && [ "$FLEET_WAS_UP" = 1 ]; then
        echo "--- restoring the operational fleet ($OPERATIONAL, perpetual) ---"
        (cd "$REPO" && DURATION=inf bash scripts/fleet.sh up "$OPERATIONAL" >/dev/null) ||
            echo "first-bird: RESTORE FAILED - the yard needs scripts/fleet.sh up $OPERATIONAL" >&2
    fi
    if [ $rc -eq 0 ] && [ "$SUCCEEDED" = 1 ]; then
        echo "FIRST BIRD FLIGHT OK: a stranger's one TOML file, cloned repo, cold plane, derived screen"
    fi
    return $rc
}
trap restore EXIT

echo "=== takeoff checks ===================================================="
HOST_GIT="$(git -C "$REPO" status --porcelain)"
if grep -qE '^orrery-(chief|deputy)$' <<<"$("$RUNTIME" ps --format '{{.Names}}' 2>/dev/null || true)"; then
    FLEET_WAS_UP=1
    echo "[pre] a fleet is flying - taking it down for the run (restored on exit)"
    (cd "$REPO" && bash scripts/fleet.sh down >/dev/null)
fi
# quiet-union face is what the clone inherits: the union build must carry
# the stamp of THIS tree with no scenario fragment inside it
(cd "$REPO" && bash scripts/firmware.sh check)

echo "=== the clone ========================================================="
rm -rf "$WORK"
mkdir -p "$WORK"
git clone -q "$REPO" "$CLONE"
# Infrastructure, not shortcuts: the pinned cFS SOURCE (plus its module
# store) rides along so the run does not hang on a 500 MB network fetch;
# nothing COMPILED rides. A warm union build is a host-world artifact -
# its CMake caches refuse reinterpretation across worlds (the yard's own
# edslink lesson) - and skipping it would skip the very cold-yard door a
# stranger's first `fleet.sh up` opens: images and the mission, built
# once by the shipped init. That door being unflown is how the compose
# loop died in silence for two rungs (dead-wire law, 2026-12-01). The
# core rides as SOURCE only: its in-tree build dirs are container
# output, root-owned and unreadable on purpose - pure residue.
tar -C "$REPO/cfs_mission" -cf - --exclude='cFS/build-*' cFS | tar -C "$CLONE/cfs_mission" -xf -
# The core's git data lives in the superproject's module store, and the
# worktree's .git file reaches it by RELATIVE path - so the store rides at
# the same relative position inside the clone. Verified layout: rev-parse
# answers the pinned commit and `submodule status --recursive` resolves,
# which is what keeps fetch_cfs.sh saying "nothing to do" instead of
# reaching for a network the yard does not have.
mkdir -p "$CLONE/.git/modules/cfs_mission"
cp -a --reflink=auto "$REPO/.git/modules/cfs_mission/cFS" "$CLONE/.git/modules/cfs_mission/"
echo "[clone] HEAD $(git -C "$CLONE" rev-parse --short HEAD), pinned sources carried, compiled artifacts: $(ls -d "$CLONE"/cfs_mission/mission/build* 2>/dev/null | wc -l) (must be 0)"
[ -z "$(ls -d "$CLONE"/cfs_mission/mission/build* 2>/dev/null)" ] || {
    echo "[clone] FAIL: a build tree came along - the cold-yard wire would go untested" >&2; exit 1; }

echo "=== the doc is the file ==============================================="
awk '/^```toml my-first-bird$/{f=1; next} f && /^```$/{exit} f' "$DOC" > "$CLONE/$SCEN_REL"
grep -q "name = \"$BIRD\"" "$CLONE/$SCEN_REL" || {
    echo "[doc] FAIL: the my-first-bird fence in docs/your_first_mission.md no longer yields a bird" >&2
    exit 1; }
echo "[doc] extracted $(wc -l < "$CLONE/$SCEN_REL") lines - the exact file the page shows"

echo "=== the stranger launches =============================================="
cd "$CLONE"
# nothing is built here - deliberately. `up` on a cold yard IS the
# stranger's first command, and the shipped init is the only builder.
UP_LOG="$WORK/up.log"
if ! ORRERY_FACTORY=1 DURATION="$DURATION" bash scripts/fleet.sh up "$SCEN_REL" 2>&1 | tee "$UP_LOG"; then
    # a stranger deserves more than "the launcher refused": print the shipped
    # init's own last words, and the craft's, before the teardown eats them
    echo "[up] FAIL: the launcher refused - the init container's own words:" >&2
    "$RUNTIME" logs --tail 150 orrery-mission-build 2>&1 | sed 's/^/[init] /' >&2 || true
    "$RUNTIME" logs --tail 10 "orrery-$BIRD" 2>&1 | sed 's/^/[bird] /' >&2 || true
    exit 1
fi
grep -q "generated services: $BIRD" "$UP_LOG" || {
    echo "[up] FAIL: the launcher never said it generated the stranger's services" >&2; exit 1; }
# grep -q over a PIPE is a liar under pipefail: it exits at the first match,
# the producer takes SIGPIPE flushing a build-sized stream, and pipefail
# reads the 141 as a refusal - the door refuses AFTER the proof was in the
# pipe (first-bird run 5, 2026-12-01: the stranger had booted, stamped and
# everything, and the bench called it dead). Capture once, grade the capture.
INIT_LOGS="$("$RUNTIME" logs orrery-mission-build 2>&1 || true)"
grep -q "\[factory\] building plane $BIRD" <<<"$INIT_LOGS" || {
    echo "[init] FAIL: the shipped mission init never built the bird's plane" >&2; exit 1; }
BIRD_LOGS="$("$RUNTIME" logs "orrery-$BIRD" 2>&1 || true)"
grep -q "startup table: scenario door ($BIRD)" <<<"$BIRD_LOGS" || {
    echo "[boot] FAIL: the bird did not witness its own wake list" >&2; exit 1; }
grep -q "gs_tcp downlink :5050 uplink :5051" <<<"$BIRD_LOGS" || {
    echo "[boot] FAIL: the ground door did not open on the derived ports" >&2; exit 1; }
echo "[up] cold plane built by the shipped init; boot door and gs_tcp both spoke for $BIRD"
# the receipt of the fresh build: the bird's binary the init just stamped
# vouches for THIS tree - the same per-vehicle gate the boot itself rides
ORRERY_VEHICLE="$BIRD" bash scripts/firmware.sh check

echo "=== the ground learns the name ========================================="
bash scripts/regen_defs.sh "$SCEN_REL" >/dev/null
SCREEN="cosmos_plugin/targets/SAT_${BIRD^^}/screens/carries.txt"
[ -f "$SCREEN" ] || { echo "[ground] FAIL: no derived screen for the stranger" >&2; exit 1; }
grep -q "TBOX .*\\[attitude\\]" "$SCREEN" && grep -q "TBOX .*\\[onboard\\]" "$SCREEN" || {
    echo "[ground] FAIL: the screen forgot what the mounts declared" >&2; exit 1; }
uv run python - <<'PYEOF'
from pathlib import Path
from codegen.emit_screens import read_tlm_packets

target = "SAT_WREN"
defs = read_tlm_packets(Path(f"cosmos_plugin/targets/{target}/cmd_tlm"))
screen = Path(f"cosmos_plugin/targets/{target}/screens/carries.txt").read_text(encoding="utf-8")
n = 0
for line in screen.splitlines():
    if not line.strip().startswith("LABELVALUE"):
        continue
    _verb, tgt, packet, item = line.split()
    assert tgt == target and packet in defs and item in defs[packet].items, f"lying widget: {line}"
    n += 1
assert n > 10, f"barely a catalog: {n} widgets"
print(f"[ground] SAT_WREN defs + carries screen derived; {n} widgets all resolve")
PYEOF

echo "=== the run writes its receipt ========================================="
deadline=$(( $(date +%s) + DURATION + 90 ))
while "$RUNTIME" inspect -f '{{.State.Running}}' orrery-world 2>/dev/null | grep -q true; do
    [ "$(date +%s)" -lt "$deadline" ] || { echo "[world] FAIL: the world outstayed its window" >&2; exit 1; }
    sleep 5
done
"$RUNTIME" logs orrery-world 2>&1 | grep -E "digest|sha256" | tail -2 | sed 's/^/[digest] /'

bash scripts/fleet.sh down "$SCEN_REL" | tail -1

# no host file was edited: the stranger's whole life stayed inside the clone
cd "$REPO"
[ "$(git status --porcelain)" = "$HOST_GIT" ] || {
    echo "[final] FAIL: the host tree changed during a bench that never touches it" >&2
    diff <(printf '%s\n' "$HOST_GIT") <(git status --porcelain) >&2 || true
    exit 1; }
echo "[final] host git status: untouched - every byte of the flight stayed in the clone"
SUCCEEDED=1
