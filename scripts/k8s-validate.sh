#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
kubectl apply --dry-run=client -f "$ROOT_DIR/deployments/k8s/"
