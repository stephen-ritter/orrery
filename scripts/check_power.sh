#!/usr/bin/env bash
# POWER bench: the budget speaks, and it says nothing the flight heard.
#
# Two laws, one bench, in the order their damage arrives:
#
#  READ-ONLY (the cheaper flight, first): chief.toml and chief_power.toml
#  differ by exactly one [spacecraft.power] section - battery, array,
#  three wheel loads, 60 W of housekeeping - and the trajectory digest
#  MUST print IDENTICAL for both. The bskforge offline test proves the
#  module graph writes nothing back; this proves the FLEET path (rig
#  sampling, subscribers on module outputs, the eclipse module the array
#  demands) adds no tick, no rate, no nudge. If this moves, power steers
#  the plant and every anchored digest in the yard is a moving target.
#
#  STREAMING (the live fleet, second): the operator's question "is the
#  battery charging?" answers itself off the beacon. POWERSTATE frames
#  must arrive on chief's beacon; the three spend/earn fields must close
#  on the battery's own net to float noise (the sampled-not-derived law);
#  the sunlit plant must EARN (this world keeps the sun fixed and GEO
#  sits sunward of Earth, so the array is an always-earner HERE - the
#  eclipse drama lives in the bskforge offline tests, not this geometry);
#  loads must ride NEGATIVE (Basilisk sign law); and the level must RISE
#  across the watch, slowly and honestly.
#
# Addresses are READ from the EDS, never copied (the witness-provenance
# law). Quiet gaps between flight legs: paired benches want rest.
set -uo pipefail
cd "$(dirname "$0")/.."

DIGEST=""
flight() { # $1 = scenario, $2 = label; sets DIGEST
    local log="/tmp/opencode/power_$2.log"
    if ! SIM_MODULE=sim.forge_scenario \
        SIM_ARGS="--scenario $1" \
        START_FRAME=9 GAIN_FRAME=16 SIM_DURATION=100 \
        bash scripts/fly_world.sh >"$log" 2>&1; then
        echo "[$2] FLIGHT FAILED:"
        tail -8 "$log"
        return 1
    fi
    DIGEST="$(grep -oE 'trajectory sha256 [0-9a-f]{64}' "$log" | tail -1 | cut -d' ' -f3)"
    if [ -z "$DIGEST" ]; then
        echo "[$2] printed no digest:"
        tail -8 "$log"
        return 1
    fi
    echo "[$2] digest $DIGEST"
}

bash scripts/fleet.sh down >/dev/null 2>&1 || true
sleep 15

# --- leg 1: the read-only law, two flights -------------------------------
flight sim/scenarios/chief.toml bare || exit 1
D="$DIGEST"
sleep 10
flight sim/scenarios/chief_power.toml powered || exit 1
if [ "$DIGEST" != "$D" ]; then
    echo "READ-ONLY LAW BROKEN: the power section moved the trajectory digest"
    echo "  bare:    $D"
    echo "  powered: $DIGEST"
    echo "  a budget that steers the plant turns every anchored digest into"
    echo "  a moving target - re-read bskforge's TestReadOnlyLaw and the"
    echo "  [spacecraft.power] absence clause before anything else ships."
    exit 1
fi
echo "[read-only] UNMOVED at ${D:0:16}... - watts watched the flight and said nothing back"
sleep 10

# --- leg 2: the budget on the wire, live fleet ----------------------------
if ! ORRERY_LINK_GATE=force-link DURATION=900 \
    bash scripts/fleet.sh up sim/scenarios/twin_ops.toml \
    >/tmp/opencode/power_fleet_up.log 2>&1; then
    echo "FLEET UP FAILED:"
    tail -8 /tmp/opencode/power_fleet_up.log
    exit 1
fi
trap 'bash scripts/fleet.sh down sim/scenarios/twin_ops.toml >/dev/null 2>&1 || true' EXIT

# Boot, handshake, and enough ticks for the battery to move measurably.
sleep 45

cat > /tmp/opencode/power_read.py <<'PY'
from struct import unpack
from time import monotonic

from codegen.eds2cosmos import build_eds
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient

pkt = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}["BSK_LINK_POWER_STATE_TLM"]
MID, OFFSET = pkt.msgid, pkt.byte_offset("SimTimeS")
client = GroundClient(tlm_port=5050, cmd_port=5051)
rows: list[tuple[float, ...]] = []
deadline = monotonic() + 120
while monotonic() < deadline and len(rows) < 30:
    frame = client.recv_packet(deadline)
    if frame is None:
        break
    if int.from_bytes(frame[:2], "big") == MID:
        rows.append(unpack("<dQddddd", frame[OFFSET : OFFSET + 56]))
client.close()
if len(rows) < 5:
    raise SystemExit(f"only {len(rows)} POWERSTATE frames on the beacon")
levels = [r[2] for r in rows]
nets = [r[3] for r in rows]
arrays = [r[4] for r in rows]
hks = [r[5] for r in rows]
wheels = [r[6] for r in rows]
print(f"frames={len(rows)} first_level={levels[0]:.4f} last_level={levels[-1]:.4f}")
print(f"last: net={nets[-1]:+.2f} W array={arrays[-1]:+.2f} hk={hks[-1]:+.2f} wheels={wheels[-1]:+.2f}")
# sampled-not-derived: the loads plus the array close on the battery net.
for lvl, net, arr, hk, whl in zip(levels, nets, arrays, hks, wheels, strict=True):
    if abs(arr + hk + whl - net) > 1e-6:
        raise SystemExit(f"budget does not close: {arr}+{hk}+{whl} != {net}")
    if not 0.0 < lvl <= 1.0:
        raise SystemExit(f"battery level out of its books: {lvl}")
if arrays[-1] <= 0.0:
    raise SystemExit("the array earned nothing in a sun-fixed world")
if nets[-1] <= 0.0:
    raise SystemExit("a sunlit plant reported a deficit")
if hks[-1] >= 0.0 or wheels[-1] >= 0.0:
    raise SystemExit("loads must ride NEGATIVE (Basilisk sign law)")
if levels[-1] <= levels[0]:
    raise SystemExit(f"battery did not charge under sun: {levels[0]:.4f} -> {levels[-1]:.4f}")
print(f"BUDGET OK - charging {levels[0]:.4f} -> {levels[-1]:.4f}, net {nets[-1]:+.2f} W, closes to float noise")
PY

if ! OUT="$(uv run python - < /tmp/opencode/power_read.py 2>&1)"; then
    echo "POWER READ FAILED:"
    tail -20 <<<"$OUT"
    exit 1
fi
echo "$OUT" | tail -2
echo "POWER OK - the digest ignored the watts; the beacon counted them"
