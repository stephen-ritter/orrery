#!/usr/bin/env bash
# The station's scriptrunner ACL, amended for the bench's own law.
#
# OpenC3 7.5.1 ships a narrow `scriptrunner` key set (openc3-redis/users.acl):
# script bookkeeping only. But the bench's acceptance pilots ARE scripts, and
# the Python SDK talks to Redis directly (no HTTP fallback): cmd() reads the
# target command hashes and writes the {SCOPE__CMD}TARGET stream, tlm() reads
# the telemetry hashes and the TELEMETRY streams. Out of the box that is
# NOPERM - a station where no script can command a craft. (The pre-pin
# deployment never noticed because an old bootstrap had left the runtime ACL
# broader than the file; the pinned init bootstrap of 2026-11-29 enforced the
# file, and the pilot path died exactly there, mid-burn.)
#
# The bench's ruling: SR scripts fly the craft, so the sandbox must reach the
# flight keyspace. This amends the FILE (both redis containers share the one
# bind mount) - additive key patterns on the existing scriptrunner line; a
# duplicate `user` line is a fatal ACL error, redis will not start twice until
# it is merged. Idempotent: run it any time the checkout is refreshed.
#
#   usage: scripts/cosmos_bench_acl.sh
set -euo pipefail

COSMOS_HOME="${COSMOS_HOME:-$HOME/Projects/cosmos}"
ACL="$COSMOS_HOME/openc3-redis/users.acl"
# The pattern list as MEASURED on the 2026-11-29 bus-verdict flight (run 72
# flew every API on it, zero NOPERM): get_tlm_values reads {scope}__tlm__* and
# {scope}__override__* (CvtModel._get_overrides); connect_interface reads
# {scope}__openc3_interfaces - one ~*__openc3* covers that whole family
# (interface_status, routers, plugin_status, and the openc3cmd streams too);
# CFDP transactions ride DEFAULT__USER__CFDP*; Script Runner's own bookkeeping
# wants script-locks/breakpoints/log_messages and the anycable channels.
NEEDLE='~*__tlm__* ~*__override__* ~*__openc3* ~*__openc3tlm__* ~*__targets ~*__stash* ~DEFAULT__USER__CFDP* ~*__COMMAND__* ~*__TELEMETRY__* ~*__DECOM__* ~*__DECOMCMD__* ~*__COMMANDCNTS__* ~*CMD* ~*ACKCMD* ~*script-locks ~*script-breakpoints ~*openc3_log_messages &__anycable__ &_action_cable_internal &script-api:*'

if [ ! -f "$ACL" ]; then
    echo "cosmos_bench_acl: no ACL file at $ACL - nothing to amend" >&2
    exit 1
fi

if grep -qF -- '~*__openc3* ' "$ACL"; then
    echo "cosmos_bench_acl: bench law already in $ACL"
    exit 0
fi

# Anchor on the upstream line's own opening: insert after `resetchannels `.
# Patterns go BEFORE the -@all section so the command set stays as shipped.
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
