#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT_DIR"

echo "==> Checking Go formatting (gofmt)..."
UNFORMATTED=$(gofmt -l cmd internal 2>/dev/null || true)
if [ -n "$UNFORMATTED" ]; then
    echo "ERROR: The following Go files are not formatted:"
    echo "$UNFORMATTED"
    echo "Run 'gofmt -w <file>' to fix."
    exit 1
fi
echo "Go format check passed."

echo "==> Running go vet..."
go vet ./cmd/... ./internal/...
echo "go vet passed."

if command -v ruff >/dev/null 2>&1; then
    echo "==> Running ruff check on Python code..."
    ruff check workers services
    echo "ruff check passed."
else
    echo "INFO: ruff not installed, skipping Python linting."
fi
