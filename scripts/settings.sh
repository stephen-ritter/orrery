# Sourced by scripts: read a setting as docker compose does, from the environment
# first, else from the repository's .env (KEY=value lines; quotes are removed).
#
#   setting NAME [DEFAULT]    print the value, or DEFAULT when neither sets it

setting() {
    local name="$1" fallback="${2:-}" file line value
    if [[ -n "${!name+x}" ]]; then
        printf '%s\n' "${!name}"
        return
    fi
    file="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.env"
    line=$([[ -f "$file" ]] && grep -E "^[[:space:]]*(export[[:space:]]+)?${name}=" "$file" | tail -n 1 || true)
    if [[ -z "$line" ]]; then
        printf '%s\n' "$fallback"
        return
    fi
    value="${line#*=}"
    case "$value" in
        \"*\") value="${value:1:${#value}-2}" ;;
        \'*\') value="${value:1:${#value}-2}" ;;
        *)
            value="${value%%[[:space:]]#*}"
            value="${value%"${value##*[![:space:]]}"}"
            ;;
    esac
    printf '%s\n' "$value"
}

# The name docker compose gives an orrery image: [ORRERY_REGISTRY/]orrery-NAME:ORRERY_TAG.
image_name() {
    local registry tag
    registry="$(setting ORRERY_REGISTRY)"
    tag="$(setting ORRERY_TAG dev)"
    printf '%s\n' "${registry:+${registry}/}orrery-$1:${tag:-dev}"
}
