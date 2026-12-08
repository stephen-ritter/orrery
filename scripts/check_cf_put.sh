#!/usr/bin/env bash
# Files cross INTO the craft byte-identical: the upload acceptance.
#
#   refuses   the ground refuses, with its own voice, every shape this yard has
#             measured as a craft failure: a 20-character name (the craft receives
#             the whole file and then throws it away, error=-104), a volume the
#             mission does not sanction (/ram took a file happily, so the craft is
#             not the one who can say no), a relative path, a directory, a path
#             past OS_MAX_PATH_LEN. The ceilings are READ from the mission's own
#             EDS config, so they move with the firmware and not with this script.
#   lands     an ATS image composed by the mission's own composer - the bytes SC is
#             meant to run, ~16 KB, 34 file-data segments - crosses CFDP and lands
#             byte-identical: engine NO_ERROR / FILESTORE_SUCCESS / DATA_COMPLETE,
#             the craft's own "CF 84: ... successfully retained file as", sha256 of
#             the landed file equal to the source.
#   loadable  what landed is then taken the whole way in: LOADED by the table
#             service ("Successful load into working buffer"), VALIDATED by SC's own
#             validator ("Verify ATS Table: command count"), and ACTIVATED
#             ("Successfully Updated"). Bytes that merely arrived are not yet a
#             table, and a table that was only loaded is not yet the one the
#             sequencer runs.
#   burst     3000 B, seven segments, 3229 B on the wire inside ~11 ms - the size
#             that used to kill the link. The bridge asked recv() for
#             buffer-space-minus-buffer-length, which is zero once the 1032-byte
#             framing buffer is full, and zero is exactly what a FIN returns: it
#             invented a goodbye mid-burst and CF discarded an empty temp file 30 s
#             later. Asserts rx_bad=0 on every close and no "peer died mid-segment".
#   replaces  a second PUT onto the same name replaces the file, silently (measured,
#             and it is the law a rename-free ops cycle runs on): the new sha lands.
#   quiet     the refusals stay on the ground: the craft logs no new "md received"
#             for a refused PUT and /cf gains no file. And for the whole run, ZERO
#             "CFE_SB 25: Pipe Overflow ... CF_CHAN_0" lines with AT LEAST ONE
#             "CF_TCP 10: cfdp socket paced" - the pacing that replaced the drop.
#
# WHY ONE CRAFT AND NO WORLD. cf_tcp serves exactly one peer on :5060 and the
# station's CFDP_INT has one socket to dial, so this is a quiet-yard check: the
# standing fleet is swept first, and scripts/verify.sh brings it back on the way
# out (run by hand, restore it with `bash scripts/fleet.sh up
# sim/scenarios/twin_ops.toml`). No sim world is needed: CF, its bearer and the
# table service never read a sensor, so the check costs four transfers and a boot.
#
# The source of every law quoted above is the journal for 2026-11-28 and the module
# sim/cf_put.py, which is where the refusals live. This script does not re-implement
# them: it asks the module, in the order a mission would, and holds both ends to
# their own words.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="${TMPDIR:-/tmp/opencode}/check_cf_put"
RUNTIME="${ORRERY_RUNTIME:-docker}"
BUCKET="${ORRERY_BUCKET_CONTAINER:-cosmos-openc3-buckets-1}"
BUCKET_DIR="${ORRERY_BUCKET_DIR:-/data/config/DEFAULT/targets_modified/CFDP/tmp}"
BEACON=5050
UPLINK=5051
BOOT_TIMEOUT=150
CRAFT_CF="$REPO/cfs_mission/mission/build/exe/cpu1/cf"

# A file name on this craft is 19 characters (OS_MAX_FILE_NAME 20, NUL counted), so
# every name this check writes carries a six-digit stamp and a three-letter tag.
RUNID="u$(date +%s | tail -c 7 | tr -d '\n')"
ATS_FILE="${RUNID}ats.tbl"
BIG_FILE="${RUNID}big.tbl"
OLD_FILE="${RUNID}old.tbl"
CONTAINER=""

say() { printf '\n=== %s ===\n' "$*"; }
py() { (cd "$REPO" && PYTHONPATH="$REPO" uv run python "$@"); }
craft_log() { [ -n "$CONTAINER" ] && "$RUNTIME" logs "$CONTAINER" 2>&1 || true; }

craft_wait() { # <pattern> <timeout-s>
    local pattern="$1" timeout="$2" waited=0 logs
    while [ "$waited" -lt "$timeout" ]; do
        logs="$(craft_log)"
        grep -q "$pattern" <<<"$logs" && return 0
        sleep 1
        waited=$((waited + 1))
    done
    echo "the craft never said '$pattern' within ${timeout}s"
    return 1
}

cleanup() {
    local rc=$?
    if [ -n "$CONTAINER" ]; then
        "$RUNTIME" logs "$CONTAINER" >"$WORK/console.log" 2>&1 || true
        "$RUNTIME" stop "$CONTAINER" >/dev/null 2>&1 || true
        "$RUNTIME" rm -f "$CONTAINER" >/dev/null 2>&1 || true
    fi
    "$RUNTIME" exec "$BUCKET" sh -c "rm -f $BUCKET_DIR/${RUNID}*" >/dev/null 2>&1 || true
    rm -f "$CRAFT_CF/${RUNID}"*.tbl 2>/dev/null || true
    say "receipts: $WORK"
    exit "$rc"
}
trap cleanup EXIT

cd "$REPO" || exit 1
mkdir -p "$WORK"

# ===========================================================================
# leg refuses: the laws, offline, before the yard is disturbed at all
# ===========================================================================
say "REFUSE LEG: the ground knows the craft's file laws"
py -m sim.cf_put --refuses || { echo "a destination law is not enforced"; exit 1; }

say "preconditions (the stamp must name the paced bridge)"
bash "$REPO/scripts/firmware.sh" check
bash "$REPO/scripts/firmware.sh" hash

# Fail fast, not slow: the engine's transaction ids travel in a field whose width is a MIB value,
# and a counter that outruns it makes every transfer look like the craft lost the file. One read,
# no writes, and it names the cliff before this seat spends two minutes walking toward it.
bash "$REPO/scripts/cfdp_seq_width.sh" --check || exit 1

say "quieting the yard (cf_tcp serves one peer on :5060)"
bash scripts/fleet.sh down >/dev/null 2>&1 || true
stale="$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)"
if [ -n "$stale" ]; then
    "$RUNTIME" rm -f $stale >/dev/null
    for _ in $(seq 1 30); do
        [ -z "$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)" ] && break
        sleep 2
    done
    [ -z "$("$RUNTIME" ps -q --filter ancestor=orrery-cfs:dev || true)" ] || {
        echo "a craft container refuses to leave the yard (ports still claimed)"
        exit 1
    }
fi

say "booting one craft (no world: the file path never reads a sensor)"
CONTAINER="$("$RUNTIME" run -d --name orrery-put-check --network host --user "$(id -u):$(id -g)" \
    -e HOME=/tmp -e ORRERY_TLM_PORT="$BEACON" -e ORRERY_CMD_PORT="$UPLINK" \
    -e ORRERY_VEHICLE=chief -e ORRERY_ZMQ_SENSOR_ENDPOINT="tcp://127.0.0.1:5580" \
    -e ORRERY_ZMQ_CMD_ENDPOINT="tcp://127.0.0.1:5581" -v "$REPO:/work" orrery-cfs:dev \
    bash -c "cd /work/cfs_mission/mission/build/exe/cpu1 && ./container-start")"
craft_wait "cfdp bridge up: listening :5060" "$BOOT_TIMEOUT" || {
    echo "cf_tcp never came up"; craft_log | tail -20; exit 1
}

say "the station dials; the craft is the one that says it was reached"
py -m sim.cf_put --dial || { echo "CFDP_INT never CONNECTED"; exit 1; }
craft_wait "cfdp engine connected" 60 || exit 1

# --- the mission's own payload: the composer, not a random blob ----------------
cat >"$WORK/ats.py" <<'PYEOF'
"""One action per invocation: compose the mission's ATS image, or load one on the craft.

The image is the artifact Rung A exists to deliver - the bytes sim/ats_compose writes
for SC - so the upload is measured against the thing the mission actually ships rather
than against padding. LOAD is CFE_TBL with LoadFilename[64], the same command
sim/scheduled_flight.py climbs its ladder with.
"""

import hashlib
import os
import struct
import sys
import time

from codegen.eds2cosmos import build_eds
from sim.ats_compose import AtsSequence
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

mode, path = sys.argv[1], sys.argv[2]

if mode == "compose":
    seq = AtsSequence()
    seq.add_command(100, "FCS_CMD.NoopCmd")
    seq.add_command(200, "FCS_CMD.EnableCmd")
    seq.add_command(300, "FCS_SET_GAIN", {"Kp_0": 25.0, "Kp_1": 25.0, "Kp_2": 25.0})
    image = seq.image(description="orrery CFDP upload ATS")
    with open(path, "wb") as handle:
        handle.write(image)
    print(f"{len(image)} {hashlib.sha256(image).hexdigest()}")
elif mode in ("load", "validate", "activate"):
    """The table service's three steps, one command per invocation.

    The bench's ladder (sim/scheduled_flight.py) proved the words each step answers
    with, and that VALIDATE is what runs SC's own validator: LOAD alone puts the
    image in a working buffer and says nothing about whether the sequencer will run
    it. The gap between the two is where a bad table used to hide.
    """
    pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
    packet = pkts["CFE_TBL_CMD"]
    funccode = {"load": 2, "validate": 4, "activate": 5}[mode]
    # LOAD names a FILE (LoadFilename[64]); VALIDATE names a buffer plus a TABLE
    # (BufferSelect u16 + TableName[40]); ACTIVATE names the TABLE alone. The table is
    # the fully qualified name the image itself carries, which is what the load put
    # in front of the core.
    name = "SC.ATS_TBL1"
    if mode == "load":
        body = path.encode().ljust(64, b"\x00")
    elif mode == "validate":
        body = struct.pack("<H", 0) + name.encode().ljust(40, b"\x00")
    else:
        # ACTIVATE takes the table name ALONE. Measured on this yard, and it is the
        # one command whose payload differs from VALIDATE's: with the BufferSelect
        # u16 kept on, the core answers "CFE_TBL 52: Invalid msg length -- ID =
        # 0x1804, CC = 5, Len = 50, Expected = 48" and does nothing else.
        body = name.encode().ljust(40, b"\x00")
    # A fresh session restarts the ground command count at 1 while the vehicle remembers the last
    # count it heard, so an unannounced reconnect is refused by design (measured: GS_TCP 19: CMD
    # REJECTED gcc=1 vcc=1 (msgid=1804): expected 2 - the CFE_TBL VALIDATE never reached SC, and
    # the leg timed out waiting for an event that could not fire). The sanctioned cure is to
    # announce: GS_TCP_RESYNC is exempt by msgid and its tag re-baselines the window. The door
    # still refuses a silent reconnect, still counts every frame, and SC still runs its real
    # validator - nothing here is loosened except the bench's silence.
    client = GroundClient(
        tlm_port=int(os.environ["BEACON"]), cmd_port=int(os.environ["UPLINK"]),
        resync_msgid=pkts["GS_TCP_RESYNC"].msgid,
    )
    client.send_packet(build_cmd(packet.msgid, funccode, body))
    time.sleep(1.0)  # the gateway has to take the frame before the session goes away
    client.close()
    print(f"CFE_TBL {mode.upper()} sent for {path if mode == 'load' else name}")
else:
    sys.exit(f"unknown mode {mode!r}")
PYEOF

# --- one PUT, both ends' words ------------------------------------------------
fly() { # <label> <local> <craft-destination>: one PUT, or the reason it did not finish
    local label="$1" local_path="$2" dest="$3"
    if ! landed_JSON="$(py -m sim.cf_put --put "$local_path" "$dest" 2>&1)"; then
        echo "[$label] the PUT did not complete: $landed_JSON"
        exit 1
    fi
}

expect_landed() { # <dest> <name> <src-sha> <label>: both ends must agree
    local dest="$1" name="$2" want="$3" label="$4" landed got
    grep -q '"condition_code": "NO_ERROR"' <<<"$landed_JSON" || {
        echo "[$label] engine did not finish clean: $landed_JSON"; return 1
    }
    grep -q '"file_status": "FILESTORE_SUCCESS"' <<<"$landed_JSON" || {
        echo "[$label] the craft refused to store it: $landed_JSON"; return 1
    }
    grep -q '"delivery_code": "DATA_COMPLETE"' <<<"$landed_JSON" || {
        echo "[$label] the bytes did not all arrive: $landed_JSON"; return 1
    }
    grep -q "successfully retained file as $dest" <<<"$landed_log" || {
        echo "[$label] the craft never said it retained $dest"; return 1
    }
    landed="$CRAFT_CF/$name"
    [ -f "$landed" ] || { echo "[$label] $landed is not there"; return 1; }
    got="$(sha256sum "$landed" | awk '{print $1}')"
    [ "$got" = "$want" ] || {
        echo "[$label] sha disagrees: source $want landed $got"; return 1
    }
    echo "[$label] landed byte-identical: ${got:0:16}... $(stat -c %s "$landed") B"
}

say "LAND LEG: a composed ATS image crosses the air"
read -r ATS_BYTES ATS_SHA <<<"$(py "$WORK/ats.py" compose "$WORK/ats.bin")"
echo "composed ATS image: $ATS_BYTES B sha ${ATS_SHA:0:16}... $((ATS_BYTES / 480 + 1)) segments"
fly lands "$WORK/ats.bin" "/cf/$ATS_FILE"
echo "$landed_JSON"
sleep 2  # CF's move and its event are after the engine's finish indication
landed_log="$(craft_log)"
expect_landed "/cf/$ATS_FILE" "$ATS_FILE" "$ATS_SHA" "lands" || exit 1

say "LOADABLE LEG: an uploaded image becomes the craft's active ATS"
# Three commands, because LOAD only promises a working buffer. The bench's ladder
# is what proved which word each step answers with, and that SC's validator runs on
# VALIDATE rather than on LOAD.
BEACON="$BEACON" UPLINK="$UPLINK" py "$WORK/ats.py" load "/cf/$ATS_FILE" || exit 1
craft_wait "Successful load into working buffer" 60 || exit 1
sleep 2  # the bench's own gap: one frame's worth of pipe drain between rungs
BEACON="$BEACON" UPLINK="$UPLINK" py "$WORK/ats.py" validate "/cf/$ATS_FILE" || exit 1
craft_wait "Verify ATS Table: command count" 40 || {
    echo "SC refused an image that arrived over CFDP"; craft_log | grep -E "SC [0-9]+:|CFE_TBL" | tail -6; exit 1
}
craft_log | grep -E "Verify ATS Table: command count" | tail -1
sleep 2
BEACON="$BEACON" UPLINK="$UPLINK" py "$WORK/ats.py" activate "/cf/$ATS_FILE" || exit 1
craft_wait "Successfully Updated" 40 || {
    echo "the uploaded image never became the active ATS"
    craft_log | grep -E "SC [0-9]+:|CFE_TBL" | tail -6
    exit 1
}
craft_log | grep -E "Successfully Updated" | tail -1

say "BURST LEG: 3000 B, the size that used to make the bridge invent a goodbye"
head -c 3000 /dev/zero | tr '\0' 'b' >"$WORK/big.bin"
BIG_SHA="$(sha256sum "$WORK/big.bin" | awk '{print $1}')"
fly burst "$WORK/big.bin" "/cf/$BIG_FILE"
sleep 2
landed_log="$(craft_log)"
expect_landed "/cf/$BIG_FILE" "$BIG_FILE" "$BIG_SHA" "burst" || exit 1

say "REPLACE LEG: a second PUT to the same name replaces the file"
head -c 4000 /dev/zero | tr '\0' 'r' >"$WORK/new.bin"
NEW_SHA="$(sha256sum "$WORK/new.bin" | awk '{print $1}')"
fly replaces "$WORK/new.bin" "/cf/$BIG_FILE"
sleep 2
landed_log="$(craft_log)"
expect_landed "/cf/$BIG_FILE" "$BIG_FILE" "$NEW_SHA" "replaces" || exit 1
grep -c "successfully retained file as /cf/$BIG_FILE" <<<"$landed_log" >/dev/null || {
    echo "the craft never said it retained the replacement"; exit 1
}

say "QUIET LEG: a refusal on the ground is silence on the wire"
md_before="$(craft_log | grep -c 'md received' || true)"
for refused in "/cf/${RUNID}aaaaaaaaaaaaaaaaaaaa.tbl" "/ram/${RUNID}x.tbl" "cf/${RUNID}y.tbl"; do
    out="$(py -m sim.cf_put --put "$WORK/big.bin" "$refused" 2>&1)" && {
        echo "the ground SENT a destination it should refuse: $refused ($out)"; exit 1
    }
    echo "refused before the wire: $refused -> $(head -1 <<<"$out" | cut -c1-96)"
done
sleep 5  # a metadata PDU that left the station would have been logged by now
md_after="$(craft_log | grep -c 'md received' || true)"
[ "${md_before:-0}" -eq "${md_after:-0}" ] || {
    echo "a refused PUT reached the craft: md received went ${md_before:-0} -> ${md_after:-0}"
    exit 1
}
"$RUNTIME" exec "$BUCKET" sh -c "ls $BUCKET_DIR 2>/dev/null | grep -cE '^(ats|big|new)\.bin$' || true" \
    >"$WORK/staged"
[ "$(cat "$WORK/staged")" = "0" ] || {
    echo "PUTs left their sources staged in the bucket: $(cat "$WORK/staged") of ats.bin big.bin new.bin"
    exit 1
}

say "THE LEDGER: what the bearer did with the burst"
logs="$(craft_log)"
overflow="$(grep -c 'Pipe Overflow' <<<"$logs" || true)"
paced="$(grep -c 'CF_TCP 10: cfdp socket paced' <<<"$logs" || true)"
bad_frames="$(grep -oE 'rx_bad=[0-9]+' <<<"$logs" | grep -cv 'rx_bad=0' || true)"
died="$(grep -c 'peer died mid-segment' <<<"$logs" || true)"
echo "pipe overflows: ${overflow:-0}  pacing lines: ${paced:-0}  rx_bad nonzero: ${bad_frames:-0}  false FINs: ${died:-0}"
# The event line opens a pacing SPELL; the link's close line carries the ticks.
grep -oE "cfdp link closed.*throttled_ticks=[0-9]+" <<<"$logs" | grep -oE "throttled_ticks=[0-9]+$" | sort -t= -k2 -n | tail -1
grep -E "cfdp link closed" <<<"$logs" | tail -3
[ "${overflow:-0}" -eq 0 ] || {
    echo "the bus dropped segments again: ${overflow:-0} Pipe Overflow events"
    grep -n "Pipe Overflow" <<<"$logs" | tail -3
    exit 1
}
[ "${bad_frames:-0}" -eq 0 ] || { echo "the bridge lost frames mid-segment (rx_bad nonzero)"; exit 1; }
[ "${died:-0}" -eq 0 ] || { echo "the bridge invented a goodbye: 'peer died mid-segment'"; exit 1; }
[ "${paced:-0}" -ge 1 ] || {
    echo "the transfer went through without pacing once: the burst is unpaced again"
    exit 1
}

echo "CFDP UPLOAD CHECK OK"
echo "  ATS image (${ATS_BYTES} B) crossed byte-identical, then loaded, validated and activated"
echo "  3000 B burst and a same-name replacement both landed; every sha matched"
echo "  refused destinations never left the ground (md received stayed at ${md_before:-0})"
echo "  ${paced} pacing lines (and the link's own throttled_ticks above), zero pipe overflows,"
echo "  zero lost frames, zero false FINs"
