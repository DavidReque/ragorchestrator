#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT_DIR"

go build ./...
docker compose -f deployments/docker/docker-compose.yml build api parser chunker embedder search
