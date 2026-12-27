# Kubernetes

The manifests deploy the API, parser, and chunker independently. The API and parser share uploads at `/var/lib/rag/uploads`; the chunker uses PostgreSQL and RabbitMQ without that volume.

## Requirements

- A Kubernetes cluster and `kubectl`
- Development images named `rag-api:dev`, `rag-parser:dev`, and `rag-chunker:dev`
- A PostgreSQL URL and RabbitMQ URL held in a pre-created Secret
- A StorageClass that supports `ReadWriteMany` for the uploads PVC

## Create Secrets

Create `rag-secrets` with these keys. Use shell variables and do not print or commit their values:

```text
kubectl create secret generic rag-secrets \
  --from-literal=DATABASE_URL="$DATABASE_URL" \
  --from-literal=RABBITMQ_URL="$RABBITMQ_URL"
```

If you want to use `/admin/*` endpoints inside the cluster, add `ADMIN_API_KEY` to the same Secret:

```text
kubectl create secret generic rag-secrets \
  --from-literal=DATABASE_URL="$DATABASE_URL" \
  --from-literal=RABBITMQ_URL="$RABBITMQ_URL" \
  --from-literal=ADMIN_API_KEY="$ADMIN_API_KEY" \
  --dry-run=client -o yaml | kubectl apply -f -
```

## Validate Manifests

Run a client-side dry run before applying resources:

```text
make k8s-validate
```

Equivalent command:

```text
kubectl apply --dry-run=client -f deployments/k8s/
```

## Apply Resources

The migration Job reads the repository migrations from a generated ConfigMap. Do not hand-write or commit a second SQL copy.

```text
kubectl create configmap rag-migrations --from-file=db/migrations/
kubectl apply -f deployments/k8s/migration-job.yaml
kubectl wait --for=condition=complete job/rag-migrations
kubectl apply -f deployments/k8s/config.yaml \
  -f deployments/k8s/api-deployment.yaml \
  -f deployments/k8s/api-service.yaml \
  -f deployments/k8s/parser-deployment.yaml \
  -f deployments/k8s/chunker-deployment.yaml
```

Apply the API and worker Deployments only after `rag-migrations` completes successfully. The migration Job reads `DATABASE_URL` from `rag-secrets`; credentials are not embedded in the manifests or ConfigMap command.

### Optional OCR Parser

To enable offline Tesseract OCR for scanned PDFs without adding `tesseract-ocr` to the base parser image, build `rag-parser-ocr:dev` from `workers/parser/Dockerfile.ocr` and apply `deployments/k8s/optional/parser-ocr-deployment.yaml` **instead of** `deployments/k8s/parser-deployment.yaml` (both define `Deployment/rag-parser` with `1000m` CPU / `1Gi` memory limits on the OCR variant):

```text
docker build -f workers/parser/Dockerfile.ocr -t rag-parser-ocr:dev workers
kubectl apply -f deployments/k8s/optional/parser-ocr-deployment.yaml
```

## Runtime Notes

- The API is exposed internally through the `rag-api:8080` ClusterIP Service.
- The API exposes `/healthz` and `/readyz` probes.
- The `rag-uploads` PVC requests `ReadWriteMany` and requires compatible shared storage.
- If RWX storage is unavailable, API and parser uploads must not rely on node-local storage. Production object storage is the next evolution.
