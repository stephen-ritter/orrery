#!/usr/bin/env bash
# docker compose with the overlays a workstation needs: compose.dev.yml (this checkout's
# code in the services), compose.auth.yml (sign-in through a development Keycloak with one
# user per role) and, when COSMOS's network exists, compose.cosmos.yml (control reaches the
# COSMOS that scripts/cosmos_stack.sh starts and installs each run's targets).
#
#   scripts/compose.sh up -d          start or update the services
#   scripts/compose.sh build          rebuild every image (EDS and flight-software changes)
#   ORRERY_DEV=0 scripts/compose.sh up -d     the images' own code, without compose.dev.yml
#   ORRERY_AUTH=0 scripts/compose.sh up -d    no sign-in: every API open
# With ORRERY_OIDC_ISSUER set, the services use that issuer and no development Keycloak starts.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

files=(-f compose.yml)
if [[ "${ORRERY_DEV:-1}" != 0 ]]; then
    files+=(-f compose.dev.yml)
fi
if [[ "${ORRERY_AUTH:-1}" != 0 && -z "${ORRERY_OIDC_ISSUER:-}" ]]; then
    files+=(-f compose.auth.yml)
fi
if docker network inspect cosmos_default >/dev/null 2>&1; then
    files+=(-f compose.cosmos.yml)
else
    echo "compose.sh: no cosmos_default network: runs fly without COSMOS" >&2
fi
exec docker compose "${files[@]}" "$@"
