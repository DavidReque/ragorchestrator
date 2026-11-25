#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
COMPOSE_FILE="$ROOT_DIR/deployments/docker/docker-compose.yml"

compose() {
    docker compose -f "$COMPOSE_FILE" "$@"
}

case "${1:-}" in
    config)
        compose config
        ;;
    up)
        compose up --build -d
        ;;
    down)
        compose down --remove-orphans
        ;;
    restart)
        if [ "$#" -gt 1 ]; then
            shift
            compose restart "$@"
        else
            compose restart
        fi
        ;;
    logs)
        shift
        if [ "$#" -gt 0 ] && [ -n "${1:-}" ]; then
            compose logs -f "$@"
        else
            compose logs -f
        fi
        ;;
    db-shell)
        compose exec postgres psql -U rag -d rag
        ;;
    clean)
        compose down --volumes --remove-orphans
        find "$ROOT_DIR" \( -name __pycache__ -o -name .pytest_cache \) -type d -prune -exec rm -rf {} +
        ;;
    *)
        printf 'Usage: %s {config|up|down|restart|logs [SERVICE...]|db-shell|clean}\n' "$0" >&2
        exit 2
        ;;
esac
