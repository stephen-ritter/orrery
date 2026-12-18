#!/usr/bin/env bash
# The live smoke flight: chief, pair_ops and the wheel-failure lesson, unpaced.
# Each must end with run status ok and EQUIPMENT MATCHED onboard; the lesson must pass
# its grade. Needs the services (scripts/compose.sh up -d) and no run flying. Against the
# development Keycloak it signs in as compose.auth.yml's orrery-automation client.
#
#   scripts/smoke.sh                  every flight (about two minutes once firmware is built)
#   scripts/smoke.sh --only chief     one flight: chief, pair_ops or lesson
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
url="${ORRERY_CONTROL_URL:-http://127.0.0.1:8400}"
if [[ -z "${ORRERY_CLIENT_ID:-}" ]] &&
    curl -fsS "$url/api/auth/config" 2>/dev/null |
    grep -q '"issuer":"http://localhost:8180/realms/orrery"'; then
    export ORRERY_CLIENT_ID=orrery-automation ORRERY_CLIENT_SECRET=orrery-dev-secret
fi
exec uv run python -m control.smoke "$@"
