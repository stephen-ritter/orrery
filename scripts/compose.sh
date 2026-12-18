#!/usr/bin/env bash
# docker compose with the overlays a workstation needs: compose.auth.yml (sign-in through a
# development Keycloak with one user per role) and, when COSMOS's network exists,
# compose.cosmos.yml (control reaches the COSMOS that scripts/cosmos_stack.sh starts and
# installs each run's targets). The services run the code built into their images.
#
#   scripts/compose.sh up -d          start or update the services
#   scripts/compose.sh build          rebuild every image (EDS and flight-software changes)
#   ORRERY_DEV=1 scripts/compose.sh up -d     add compose.dev.yml: this checkout's code and
#                                             ../bskforge in the services, without a rebuild
#   ORRERY_AUTH=0 scripts/compose.sh up -d    no sign-in: every API open
# With ORRERY_OIDC_ISSUER set, the services use that issuer and no development Keycloak starts.
# Each setting is read from the environment, else from .env, as docker compose reads it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
# shellcheck source=scripts/settings.sh
source scripts/settings.sh

if [[ "$(setting ORRERY_REGISTRY)" == */ ]]; then
    echo "compose.sh: write ORRERY_REGISTRY without a trailing slash, e.g. ghcr.io/example" >&2
    exit 1
fi
files=(-f compose.yml)
if [[ "$(setting ORRERY_DEV 0)" != 0 ]]; then
    # A missing mount source becomes an empty directory that hides the image's bskforge.
    if [[ ! -f ../bskforge/src/bskforge/__init__.py ]]; then
        echo "compose.sh: ORRERY_DEV=1 needs a bskforge checkout at ../bskforge" >&2
        exit 1
    fi
    files+=(-f compose.dev.yml)
fi
if [[ "$(setting ORRERY_AUTH 1)" != 0 && -z "$(setting ORRERY_OIDC_ISSUER)" ]]; then
    files+=(-f compose.auth.yml)
fi
if docker network inspect cosmos_default >/dev/null 2>&1; then
    files+=(-f compose.cosmos.yml)
else
    echo "compose.sh: no cosmos_default network: runs fly without COSMOS" >&2
fi
exec docker compose "${files[@]}" "$@"
