from pathlib import Path

import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def load_compose() -> dict:
    return yaml.safe_load(
        (REPOSITORY_ROOT / "deployments/docker/docker-compose.yml").read_text()
    )


def load_search_manifest() -> tuple[dict, dict]:
    documents = list(
        yaml.safe_load_all(
            (REPOSITORY_ROOT / "deployments/k8s/search-deployment.yaml").read_text()
        )
    )
    deployment = next(document for document in documents if document["kind"] == "Deployment")
    service = next(document for document in documents if document["kind"] == "Service")
    return deployment, service


def load_api_manifest() -> dict:
    documents = list(
        yaml.safe_load_all(
            (REPOSITORY_ROOT / "deployments/k8s/api-deployment.yaml").read_text()
        )
    )
    return next(document for document in documents if document["kind"] == "Deployment")


def test_compose_search_is_internal_and_depends_on_postgres_and_migrations():
    search = load_compose()["services"]["search"]

    assert search["build"] == {
        "context": "../../services/search",
        "dockerfile": "Dockerfile",
    }
    assert search["depends_on"] == {
        "postgres": {"condition": "service_healthy"},
        "migrate": {"condition": "service_completed_successfully"},
    }
    assert "ports" not in search
    assert "volumes" not in search
    assert "RABBITMQ_URL" not in search["environment"]
    assert any("localhost:8090/readyz" in str(item) for item in search["healthcheck"]["test"])


def test_compose_search_receives_model_and_database_configuration():
    search = load_compose()["services"]["search"]

    assert search["environment"] == {
        "DATABASE_URL": "postgres://rag:rag@postgres:5432/rag?sslmode=disable",
        "SEARCH_HTTP_ADDR": ":8090",
        "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
        "EMBEDDING_DIMENSIONS": "384",
        "EMBEDDER_VERSION": "sentence-transformers-v1",
        "SENTENCE_TRANSFORMERS_HOME": "/opt/model-cache",
        "LLM_BACKEND": "${LLM_BACKEND:-}",
        "LLM_BASE_URL": "${LLM_BASE_URL:-}",
        "LLM_MODEL": "${LLM_MODEL:-}",
        "LLM_API_KEY": "${LLM_API_KEY:-}",
        "LLM_TIMEOUT": "50s",
        "ANSWER_CONTEXT_CHUNKS": "5",
        "ANSWER_NEIGHBOR_WINDOW": "${ANSWER_NEIGHBOR_WINDOW:-0}",
        "ANSWER_MAX_CONTEXT_CHARS": "${ANSWER_MAX_CONTEXT_CHARS:-16000}",
        "RERANK_MODEL": "${RERANK_MODEL:-}",
        "RERANK_MAX_CANDIDATES": "${RERANK_MAX_CANDIDATES:-50}",
    }


def test_compose_search_llm_configuration_is_optional_and_interpolated():
    search = load_compose()["services"]["search"]
    environment = search["environment"]

    assert environment["LLM_BACKEND"] == "${LLM_BACKEND:-}"
    assert environment["LLM_BASE_URL"] == "${LLM_BASE_URL:-}"
    assert environment["LLM_MODEL"] == "${LLM_MODEL:-}"
    assert environment["LLM_API_KEY"] == "${LLM_API_KEY:-}"
    assert environment["LLM_TIMEOUT"] == "50s"
    assert environment["ANSWER_CONTEXT_CHUNKS"] == "5"
    assert "sk-" not in str(environment)


def test_compose_api_calls_internal_search_and_waits_for_it():
    api = load_compose()["services"]["api"]

    assert api["environment"]["SEARCH_SERVICE_URL"] == "http://search:8090"
    assert api["environment"]["SEARCH_SERVICE_TIMEOUT"] == "15s"
    assert api["environment"]["ANSWER_SERVICE_TIMEOUT"] == "60s"
    assert api["environment"]["ADMIN_API_KEY"] == "${ADMIN_API_KEY:-dev-admin-key}"
    assert api["depends_on"]["search"] == {"condition": "service_healthy"}


def test_kubernetes_search_deployment_is_private_and_non_root():
    deployment, service = load_search_manifest()
    pod_spec = deployment["spec"]["template"]["spec"]
    container = pod_spec["containers"][0]
    env = {item["name"]: item for item in container["env"]}

    assert deployment["metadata"]["name"] == "rag-search"
    assert deployment["spec"]["replicas"] == 1
    assert deployment["spec"]["selector"]["matchLabels"] == {
        "app": "rag",
        "component": "search",
    }
    assert container["image"] == "rag-search:dev"
    assert container["envFrom"] == [{"configMapRef": {"name": "rag-config"}}]
    assert env["DATABASE_URL"]["valueFrom"]["secretKeyRef"] == {
        "name": "rag-secrets",
        "key": "DATABASE_URL",
    }
    assert "RABBITMQ_URL" not in env
    assert "volumes" not in pod_spec
    assert "volumeMounts" not in container

    assert pod_spec["securityContext"]["runAsUser"] == 10004
    assert pod_spec["securityContext"]["runAsGroup"] == 10004
    assert pod_spec["securityContext"]["runAsNonRoot"] is True
    assert pod_spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]

    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["selector"] == {"app": "rag", "component": "search"}
    assert service["spec"]["ports"] == [
        {"name": "http", "port": 8090, "targetPort": "http"}
    ]


def test_kubernetes_config_supplies_search_runtime_values():
    config = next(
        document
        for document in yaml.safe_load_all(
            (REPOSITORY_ROOT / "deployments/k8s/config.yaml").read_text()
        )
        if document["kind"] == "ConfigMap"
    )

    assert config["data"]["SEARCH_SERVICE_URL"] == "http://rag-search:8090"
    assert config["data"]["SEARCH_SERVICE_TIMEOUT"] == "15s"
    assert config["data"]["SEARCH_HTTP_ADDR"] == ":8090"
    assert config["data"]["EMBEDDING_MODEL"] == "sentence-transformers/all-MiniLM-L6-v2"
    assert config["data"]["EMBEDDING_DIMENSIONS"] == "384"
    assert config["data"]["EMBEDDER_VERSION"] == "sentence-transformers-v1"


def test_kubernetes_config_supplies_answer_runtime_values():
    config = next(
        document
        for document in yaml.safe_load_all(
            (REPOSITORY_ROOT / "deployments/k8s/config.yaml").read_text()
        )
        if document["kind"] == "ConfigMap"
    )

    assert config["data"]["LLM_BACKEND"] == ""
    assert config["data"]["LLM_BASE_URL"] == ""
    assert config["data"]["LLM_MODEL"] == ""
    assert config["data"]["LLM_TIMEOUT"] == "50s"
    assert config["data"]["ANSWER_CONTEXT_CHUNKS"] == "5"
    assert config["data"]["ANSWER_NEIGHBOR_WINDOW"] == "0"
    assert config["data"]["ANSWER_MAX_CONTEXT_CHARS"] == "16000"
    assert config["data"]["ANSWER_SERVICE_TIMEOUT"] == "60s"
    assert config["data"]["RERANK_MODEL"] == ""
    assert config["data"]["RERANK_MAX_CANDIDATES"] == "50"


def test_kubernetes_api_reads_optional_admin_api_key_from_secret():
    deployment = load_api_manifest()
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item for item in container["env"]}

    assert env["ADMIN_API_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "rag-secrets",
        "key": "ADMIN_API_KEY",
        "optional": True,
    }


def test_kubernetes_config_does_not_contain_admin_api_key():
    config = next(
        document
        for document in yaml.safe_load_all(
            (REPOSITORY_ROOT / "deployments/k8s/config.yaml").read_text()
        )
        if document["kind"] == "ConfigMap"
    )
    assert "ADMIN_API_KEY" not in config["data"]


def test_kubernetes_search_reads_optional_llm_api_key_from_secret():
    deployment, _ = load_search_manifest()
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item for item in container["env"]}

    assert env["LLM_API_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "rag-secrets",
        "key": "LLM_API_KEY",
        "optional": True,
    }


def test_search_image_preloads_the_model_and_runs_unprivileged():
    dockerfile = (REPOSITORY_ROOT / "services/search/Dockerfile").read_text()

    assert "FROM python:3.12-slim" in dockerfile
    assert "sentence-transformers/all-MiniLM-L6-v2" in dockerfile
    assert "cross-encoder/ms-marco-MiniLM-L-6-v2" in dockerfile
    assert "HF_HOME=/opt/model-cache" in dockerfile
    assert "SENTENCE_TRANSFORMERS_HOME=/opt/model-cache" in dockerfile
    assert "HF_HUB_OFFLINE=1" in dockerfile
    assert "TRANSFORMERS_OFFLINE=1" in dockerfile
    assert "useradd --create-home --uid 10004 search" in dockerfile
    assert "USER search" in dockerfile
    assert "EXPOSE 8090" in dockerfile
    assert "uvicorn" in dockerfile
    assert "postgres://" not in dockerfile
    assert "amqp://" not in dockerfile


def test_build_and_test_scripts_include_the_search_service():
    build_script = (REPOSITORY_ROOT / "scripts/build.sh").read_text()
    test_script = (REPOSITORY_ROOT / "scripts/test.sh").read_text()

    assert "api parser chunker embedder search" in build_script
    for path in (
        "services/search/tests/test_config.py",
        "services/search/tests/test_provider.py",
        "services/search/tests/test_service.py",
        "services/search/tests/test_api.py",
        "services/search/tests/test_deployment_config.py",
        "services/search/tests/test_repository.py",
        "services/search/tests/test_migration.py",
    ):
        assert path in test_script


def test_test_script_includes_auth_and_admin_packages():
    test_script = (REPOSITORY_ROOT / "scripts/test.sh").read_text()
    assert "./internal/auth" in test_script
    assert "./internal/admin" in test_script
    assert "./internal/documents" in test_script


def test_test_script_covers_every_go_package_and_python_test_file():
    test_script = (REPOSITORY_ROOT / "scripts/test.sh").read_text()

    go_test_dirs = sorted(
        {
            "./" + p.parent.relative_to(REPOSITORY_ROOT).as_posix()
            for root in ("cmd", "internal")
            for p in (REPOSITORY_ROOT / root).rglob("*_test.go")
        }
    )
    for pkg in go_test_dirs:
        assert pkg in test_script, f"Go package {pkg} missing from scripts/test.sh"

    py_test_files = sorted(
        p.relative_to(REPOSITORY_ROOT).as_posix()
        for root in (
            "workers/parser/tests",
            "workers/chunker/tests",
            "workers/embedder/tests",
            "services/search/tests",
        )
        for p in (REPOSITORY_ROOT / root).glob("test_*.py")
    )
    for test_file in py_test_files:
        assert test_file in test_script, f"Python test {test_file} missing from scripts/test.sh"
    assert "workers/shared/tests" in test_script


def test_search_manifests_do_not_embed_credentials():
    manifest_text = (
        REPOSITORY_ROOT / "deployments/k8s/search-deployment.yaml"
    ).read_text()

    assert "postgres://" not in manifest_text
    assert "postgresql://" not in manifest_text
    assert "amqp://" not in manifest_text
    assert "rag:rag" not in manifest_text
    assert "sk-" not in manifest_text
