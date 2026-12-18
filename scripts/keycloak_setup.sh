#!/usr/bin/env bash
# Configure a Keycloak realm for orrery: clients, roles and audience mappers from
# auth/orrery-clients.json, skipping what exists, then print the ORRERY_OIDC_* settings.
#   KEYCLOAK_ADMIN_PASSWORD=... scripts/keycloak_setup.sh --url https://sso.example.org --realm space-ops \
#       --console-url https://orrery.example.org
# python -m auth.setup --help lists automation clients and demo users.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec uv run python -m auth.setup "$@"
