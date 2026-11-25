#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
K8S_DIR="$ROOT_DIR/deployments/k8s"

if command -v kubectl >/dev/null 2>&1 && kubectl cluster-info --request-timeout=2s >/dev/null 2>&1; then
    kubectl apply --dry-run=client -f "$K8S_DIR/"
    exit 0
fi

if command -v kubeconform >/dev/null 2>&1; then
    kubeconform -strict -summary "$K8S_DIR/"
    exit 0
fi

if command -v python >/dev/null 2>&1; then
    PYTHON_CMD=(python)
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_CMD=(python3)
elif command -v py >/dev/null 2>&1; then
    PYTHON_CMD=(py -3)
else
    printf '%s\n' 'No reachable Kubernetes cluster, kubeconform, or Python runtime found to validate manifests.' >&2
    exit 1
fi

"${PYTHON_CMD[@]}" - "$K8S_DIR" <<'EOF'
from pathlib import Path
import sys
import yaml

k8s_dir = Path(sys.argv[1])
files = sorted(k8s_dir.glob("*.yaml"))
if not files:
    raise SystemExit(f"No YAML manifests found in {k8s_dir}")

for path in files:
    docs = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
    if not docs:
        raise SystemExit(f"{path.name}: empty Kubernetes manifest")
    for doc in docs:
        if not isinstance(doc, dict):
            raise SystemExit(f"{path.name}: manifest document must be a mapping")
        for key in ("apiVersion", "kind"):
            if not isinstance(doc.get(key), str) or not doc[key].strip():
                raise SystemExit(f"{path.name}: missing {key}")
        meta = doc.get("metadata")
        if not isinstance(meta, dict) or not isinstance(meta.get("name"), str) or not meta["name"].strip():
            raise SystemExit(f"{path.name}: missing metadata.name")
    print(f"validated {path.name} ({len(docs)} document(s))")
EOF
