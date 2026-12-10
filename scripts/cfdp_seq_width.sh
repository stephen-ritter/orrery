#!/usr/bin/env bash
# Assert the CFDP MIB sequence_number_length (2-byte transaction ids) in the
# station's bucket config, and warn when the engine's redis transaction counter
# nears that field's capacity.
#
#   scripts/cfdp_seq_width.sh          apply and restart the engine on drift
#   scripts/cfdp_seq_width.sh --check  read-only; exit 1 on drift or overflow
#
# Environment: ORRERY_BUCKET_CONTAINER, CFDP_MICROSERVICES,
# ORRERY_API_CONTAINER, ORRERY_REDIS_CONTAINER.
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

# A wider field is only safe while the redis transaction counter fits it: the
# counter only goes up, so check it against the field's capacity.
API="${ORRERY_API_CONTAINER:-cosmos-openc3-cosmos-cmd-tlm-api-1}"
BUCKET_REDIS="${ORRERY_REDIS_CONTAINER:-cosmos-openc3-redis-1}"
# redis-cli ships in the redis container, not the API image; the password comes from the API's env.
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
