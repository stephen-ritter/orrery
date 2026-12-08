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
#   scripts/cfdp_seq_width.sh --check  never write; exit 1 if the field drifted OR the counter has
#                                      reached the capacity of the field it rides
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
fi

# THE OTHER HALF OF THE LAW: a wider field is only safe while the counter fits
# it. The engine keeps its next id in redis and it only goes up, so a 2-byte
# field is a deadline, not a cure - and the deadline speaks in the same voice as
# today's fault (the craft echoes the id that FITS, the engine calls it Unknown
# transaction, and every seat times out blaming its own airgap). Read the
# engine's own counter and refuse a station that has reached the field, instead
# of letting the fourteenth timeout of the next sweep discover it.
API="${ORRERY_API_CONTAINER:-cosmos-openc3-cosmos-cmd-tlm-api-1}"
BUCKET_REDIS="${ORRERY_REDIS_CONTAINER:-cosmos-openc3-redis-1}"
# The password lives in the service that talks to redis, not in this script: read
# it from the API container's own environment so no secret is written into the
# repo. (The redis CLI is in the redis container - it is NOT in the API image,
# and a wrong pairing there fails with 127 under `set -e`.)
REDIS_PW="$(docker exec "$API" printenv OPENC3_REDIS_PASSWORD 2>/dev/null | tr -d '\r')"
capacity=$((1 << (8 * (WANT + 1))))
over=0
for ms in $MS; do
    seq=""
    if [ -n "$REDIS_PW" ]; then
        seq="$(docker exec "$BUCKET_REDIS" redis-cli --user openc3 --pass "$REDIS_PW" \
            --no-auth-warning GET "cfdp/$ms/transaction_seq_num" 2>/dev/null | tr -d '\r')" || seq=""
    fi
    if [ -z "$seq" ] || ! [ "$seq" -eq "$seq" ] 2>/dev/null; then
        echo "  $ms: no transaction counter read (no key yet, or redis unreadable) - not a verdict on the counter"
        continue
    fi
    if [ "$seq" -ge "$capacity" ]; then
        over=1
        echo "  $ms: counter at $seq and the field carries $capacity ids - ids are being truncated." >&2
        echo "        widen the MIB (WANT in this script) before flying transfers." >&2
    elif [ $((seq * 2)) -ge "$capacity" ]; then
        echo "  $ms: counter at $seq, past half the field's $capacity - the cliff is a station lifetime away"
    else
        echo "  $ms: counter at $seq of $capacity - ids fit"
    fi
done

if [ "$drift" -eq 0 ] && [ "$over" -eq 0 ]; then
    exit 0
fi
[ "$CHECK" -eq 1 ] && exit 1

echo "--- restarting the engines so the MIB is re-read ---"
docker restart cosmos-openc3-operator-1 >/dev/null
echo "done; prove it with: bash scripts/verify.sh --only cf-put"
