#!/usr/bin/env bash
# The station's CFDP engine numbers its own transactions, and the wire carries that number in a
# field whose width is a MIB value. The vendor default is 1 byte (sequence_number_length = 0,
# meaning "1 byte"), so the engine can only number 256 transfers before its ids stop fitting.
#
# Measured 2026-12-08: the counter crossed 256 mid-sweep and fourteen seats went red at once.
# The file always landed - CF said "CF 84: ... successfully retained file as
# /cf/u712237ats.tbl" - but the craft echoed the id that FIT: the bench's 23__268 came back as
# transaction 23:12, temp file /cf/tmp/23_12.tmp. The engine looked up 268, found nothing, and
# raised "RuntimeError : Unknown transaction" instead of a Transaction-Finished. Every seat
# waiting on completion timed out at 120 s and blamed the transfer. Restarting the operator and
# re-running cosmos_stack.sh changed nothing, because the counter lives in redis and only goes up.
#
# The law: the field must be wider than the counter can grow inside one station lifetime. The
# engine's ids are already past a byte and a station is not going to be rebuilt every 255 puts,
# so 2 bytes it is (sequence_number_length = 1) - the same shape as the segment-size law, applied
# through the same bucket config overlay the yard already uses for cfdp_mib.rb.
#
#   scripts/cfdp_seq_width.sh          assert it (applies and restarts if the station drifted)
#   scripts/cfdp_seq_width.sh --check  never write; exit 1 if the station is one put from the cliff
set -euo pipefail

BUCKET="${ORRERY_BUCKET_CONTAINER:-cosmos-openc3-buckets-1}"
MS="${CFDP_MICROSERVICES:-DEFAULT__USER__CFDP DEFAULT__USER__CFDP2}"
WANT=1 # 1 => 2-byte sequence numbers on the wire
CHECK=0
[ "${1:-}" = "--check" ] && CHECK=1

drift=0
for ms in $MS; do
    f="/data/config/DEFAULT/microservices/$ms/app/models/cfdp_mib.rb"
    have="$(docker exec "$BUCKET" sh -c "grep -oE \"sequence_number_length'\\] = [0-9]+\" '$f' 2>/dev/null | grep -oE '[0-9]+$'" || true)"
    if [ "$have" = "$WANT" ]; then
        echo "  $ms: sequence_number_length=$have (2 bytes) - in step"
        continue
    fi
    drift=1
    if [ "$CHECK" -eq 1 ]; then
        echo "  $ms: sequence_number_length=${have:-MISSING} - the craft can only echo $(( (1 << (${have:-0} + 1)) )) ids;" \
             "the engine has already spent more than that. Run: bash scripts/cfdp_seq_width.sh" >&2
        continue
    fi
    docker exec "$BUCKET" sh -c "cp -n '$f' '$f.orig-seqwidth' 2>/dev/null || true; \
        sed -i \"s/entity\\[.sequence_number_length.\\] = [0-9].*/entity['sequence_number_length'] = $WANT # 1 = 2 BYTES: the craft echoes only what the field holds/\" '$f'"
    echo "  $ms: widened to $WANT (2 bytes)"
done

if [ "$drift" -eq 0 ]; then
    echo "CFDP SEQUENCE WIDTH OK ($WANT => 2-byte ids on both engines)"
    exit 0
fi
[ "$CHECK" -eq 1 ] && exit 1

echo "--- restarting the engines so the MIB is re-read ---"
docker restart cosmos-openc3-operator-1 >/dev/null
echo "done; prove it with: bash scripts/verify.sh --only cf-put"
