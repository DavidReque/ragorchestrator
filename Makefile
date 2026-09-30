SHELL := /bin/sh

.PHONY: help test test-unit test-integration build compose-config compose-up compose-down compose-restart logs db-shell k8s-validate acceptance-up acceptance-down clean

help: ## Show available targets
	@awk 'BEGIN { FS = ":.*##" } /^[a-zA-Z0-9_-]+:.*##/ { printf "%-20s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

test: test-unit ## Run unit tests

test-unit: ## Run Go and Python unit tests
	@./scripts/test.sh unit

test-integration: ## Run PostgreSQL-backed integration tests
	@./scripts/test.sh integration

build: ## Build Go packages and local Docker images
	@./scripts/build.sh

compose-config: ## Validate the Docker Compose configuration
	@./scripts/compose.sh config

compose-up: ## Start the local stack in the background
	@./scripts/compose.sh up

compose-down: ## Stop the local stack
	@./scripts/compose.sh down

compose-restart: ## Restart the local stack
	@./scripts/compose.sh restart

logs: ## Follow local stack logs, optionally: make logs SERVICE=chunker
	@./scripts/compose.sh logs $(SERVICE)

db-shell: ## Open psql in the local PostgreSQL container
	@./scripts/compose.sh db-shell

k8s-validate: ## Validate Kubernetes manifests with a client-side dry run
	@./scripts/k8s-validate.sh

acceptance-up: ## Start the local acceptance stack
	@./scripts/acceptance.sh up

acceptance-down: ## Stop the local acceptance stack and remove volumes
	@./scripts/acceptance.sh down

clean: ## Remove generated caches and Compose volumes
	@./scripts/compose.sh clean
