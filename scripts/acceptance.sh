#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
COMPOSE_FILE="$ROOT_DIR/deployments/docker/docker-compose.yml"

case "${1:-}" in
    up)
        docker compose -f "$COMPOSE_FILE" up --build -d
        printf '%s\n' 'Acceptance stack started. Follow docs/acceptance-testing.md for tenant creation, upload, polling, and chunk verification.'
        ;;
    down)
        docker compose -f "$COMPOSE_FILE" down --volumes --remove-orphans
        ;;
    *)
        printf 'Usage: %s {up|down}\n' "$0" >&2
        exit 2
        ;;
esac
