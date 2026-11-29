#!/usr/bin/env bash
# Fit-report acceptance: the operator's facts, flown three ways.
#
# The standing fit report turned the boot verdict into telemetry the craft
# re-announces every tick; this gate flies the three reads the fit screen
# promises, against the twin fleet (one world, two birds - the deputy is
# this bench's patient):
#
#   honest    both birds MATCHED, built == world digest, presence exactly
#             what the scenario's TOMLs declare, staleness ages small;
#   unfitted  the deputy WITHOUT its magnetometer block: the row masks do
#             NOT move (the bundle row stays claimed by the instruments
#             sharing it - the boot handshake was blind here by
#             construction) yet the presence byte reads UNFITTED, the
#             verdict stays MATCHED, and the field norm still lies 0 T;
#   freeze    arm the deputy, then stop the WORLD (docker pause: a real
#             SIGSTOP to the physics) while the craft keep their
#             wall-clock heartbeat: the fcs watchdog - living on the
#             scheduler wake a silent feed cannot silence - trips
#             ENABLED->SAFE after two housekeeping beats, the inert chief
#             stays in sense mode (the trip belongs to the armed law
#             only), OBC_HK keeps flowing against a frozen watermark (the
#             world dead, the craft alive), the latch holds past the
#             resume, and only a fresh ground ENABLE puts torque back on
#             the wire.
#
# Nothing here rebuilds or regenerates: the yard must fly what this tree
# built (scripts/firmware.sh says so), and every expectation comes from
# the same TOML loader the plant boots with (sim/fit_report_probe.py
# --expect), so the probe grades the craft against the manifest's own
# promise - never against a hand-kept copy that could rot beside it.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bash "$REPO/scripts/firmware.sh" check
RUNTIME="${RUNTIME:-docker}"
SCENARIO="sim/scenarios/twin_ops.toml"
WORLD="${WORLD:-orrery-world}"
LOG_DIR="${LOG_DIR:-/tmp/opencode}"
SCRATCH="$LOG_DIR/twin_ops_nomag.toml"
cd "$REPO"

DIGEST="$(uv run python -c 'from sim.parts import load_registry, registry_digest; print(registry_digest(load_registry()))')"

# Expectations: the masks the world WILL declare, per vehicle (hex).
mapfile -t EXPECT < <(uv run python -m sim.fit_report_probe --scenario "$SCENARIO" --expect)
mask_args=()
declare -A PRESENCE ROWMASK
for line in "${EXPECT[@]}"; do
    read -r name presence row <<<"$line"
    PRESENCE["$name"]="$presence"
    ROWMASK["$name"]="$row"
    mask_args+=(--mask "$name:$presence")
done
[ "${#PRESENCE[@]}" -eq 2 ] || { echo "expected a two-vehicle fleet, got ${#PRESENCE[@]}" >&2; exit 1; }
[ -n "${PRESENCE[deputy]:-}" ] && [ -n "${PRESENCE[chief]:-}" ] ||
    { echo "the fleet must name its vehicles chief and deputy" >&2; exit 1; }

boot() { # boot ONE fleet leg from a scenario file, perpetual
    bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true
    DURATION=inf bash "$REPO/scripts/fleet.sh" up "$1" >/dev/null
    sleep 5 # let the beacons answer before the probe's own patience starts
}

cleanup() { "$RUNTIME" unpause "$WORLD" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "=== leg 1: honest boot (what the screen shows when all is true) ==="
boot "$SCENARIO"
uv run python -m sim.fit_report_probe --scenario "$SCENARIO" --leg honest \
    --digest "$DIGEST" "${mask_args[@]}"

echo "=== leg 2: unfitted boot (the exit fly: delete the magnetometer) ==="
# The scratch world: deputy's magnetometer stanza removed - and the edit
# asserts itself, because a bench that silently edited nothing would grade
# its own folklore instead of the craft.
uv run python - "$SCENARIO" "$SCRATCH" <<'PY'
import sys
from pathlib import Path

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
lines = src.read_text().splitlines(keepends=True)
# Line-anchored: a prose mention of the heading in a comment must not be
# mistaken for a vehicle (the twin file's own header quotes it).
starts = [i for i, line in enumerate(lines) if line.strip() == "[[spacecraft]]"]
assert len(starts) == 2, f"expected two vehicles, found {len(starts)}"
head = "".join(lines[: starts[1]])
deputy = "".join(lines[starts[1] :])
stanzas = deputy.split("[[spacecraft.sensors]]")
victim = [s for s in stanzas[1:] if 'type = "magnetometer"' in s]
assert len(victim) == 1, f"deputy must mount exactly one magnetometer, found {len(victim)}"
assert victim[0].lstrip().startswith('type = "magnetometer"'), "the stanza must START with the type line"
kept = [s for s in stanzas[1:] if s is not victim[0]]
new = head + "[[spacecraft.sensors]]".join([stanzas[0], *kept])
assert new.count('type = "magnetometer"') == 1, "chief must still mount its magnetometer"
dst.write_text(new)
print(f"scratch scenario: deputy's magnetometer stanza removed -> {dst}")
PY
boot "$SCRATCH"
# The expectation re-renders from the EDITED file: whatever the world now
# declares is what the byte must say. The demanded ROW mask is the
# ORIGINAL - that number must not move, and that is the whole exhibit.
scratch_deputy="$(uv run python -m sim.fit_report_probe --scenario "$SCRATCH" --expect \
    | awk '$1=="deputy"{print $2}')"
uv run python -m sim.fit_report_probe --scenario "$SCRATCH" --leg unfitted \
    --digest "$DIGEST" --row-mask "${ROWMASK[deputy]}" \
    --mask "chief:${PRESENCE[chief]}" --mask "deputy:$scratch_deputy"

echo "=== leg 3: the world goes silent (watchdog, latch, recovery) ==="
boot "$SCENARIO"
uv run python -m sim.fit_report_probe --scenario "$SCENARIO" --leg freeze \
    --digest "$DIGEST" "${mask_args[@]}" --victim deputy --witness chief
echo "--- the craft's own words (EVS: the stall named on the event bus) ---"
"$RUNTIME" logs orrery-deputy 2>&1 | grep -E "rate feed stalled" | tail -2
if ! "$RUNTIME" logs orrery-chief 2>&1 | grep -qE "rate feed stalled"; then
    echo "chief: named no stall (its law was never armed) - as designed"
else
    echo "chief TRIPPED UNARMED - the law is not the only thing awake in a silence" >&2
    exit 1
fi

echo "--- restoring the operational fleet ($SCENARIO, perpetual) ---"
boot "$SCENARIO"
echo "FIT-REPORT GATE OK"
