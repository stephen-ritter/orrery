#!/usr/bin/env bash
# Amend the OpenC3 scriptrunner key set in openc3-redis/users.acl so bench
# scripts can command and read telemetry: the shipped ACL is script
# bookkeeping only, while the Python SDK talks to redis directly. Additive key
# patterns are inserted into the existing scriptrunner line; a duplicate user
# line would stop redis. Idempotent; restarts the redis containers.
#
#   scripts/cosmos_bench_acl.sh
#
# Environment: COSMOS_HOME (openc3 checkout, default ~/Projects/cosmos).
set -euo pipefail

COSMOS_HOME="${COSMOS_HOME:-$HOME/Projects/cosmos}"
ACL="$COSMOS_HOME/openc3-redis/users.acl"
# Key patterns for the redis surfaces the SDK touches: telemetry and override
# hashes, interface/router/plugin status, CFDP microservices, command and
# decommutation tables, Script Runner bookkeeping, and anycable channels.
NEEDLE='~*__tlm__* ~*__override__* ~*__openc3* ~*__openc3tlm__* ~*__targets ~*__stash* ~DEFAULT__USER__CFDP* ~*__COMMAND__* ~*__TELEMETRY__* ~*__DECOM__* ~*__DECOMCMD__* ~*__COMMANDCNTS__* ~*CMD* ~*ACKCMD* ~*script-locks ~*script-breakpoints ~*openc3_log_messages &__anycable__ &_action_cable_internal &script-api:*'

if [ ! -f "$ACL" ]; then
    echo "cosmos_bench_acl: no ACL file at $ACL - nothing to amend" >&2
    exit 1
fi

if grep -qF -- '~*__openc3* ' "$ACL"; then
    echo "cosmos_bench_acl: bench rules already in $ACL"
    exit 0
fi

# Anchor on the upstream line's opening; patterns go before -@all so the shipped command set stays.
sed -i "s|resetkeys resetchannels ~running-script\*|resetkeys resetchannels ~running-script* $NEEDLE|" "$ACL"
if ! grep -qF -- "$NEEDLE" "$ACL"; then
    echo "cosmos_bench_acl: anchor not found in $ACL - the upstream line changed; amend by hand" >&2
    exit 1
fi

echo "cosmos_bench_acl: amended $ACL; restarting redis so Valkey re-reads it"
docker restart cosmos-openc3-redis-1 cosmos-openc3-redis-ephemeral-1 >/dev/null
sleep 15
docker ps --format '{{.Names}} {{.Status}}' | grep -E 'redis-1|redis-ephemeral-1'
echo "cosmos_bench_acl: done (microservices reconnect on their own; verify with a scripted cmd())"
