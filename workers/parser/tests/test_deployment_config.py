from pathlib import Path

import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def test_parser_image_installs_all_declared_runtime_dependencies():
    dockerfile = (REPOSITORY_ROOT / "workers/parser/Dockerfile").read_text()

    assert '"pydantic>=2.0,<3.0"' in dockerfile
    assert '"pika>=1.3,<2.0"' in dockerfile
    assert '"pymupdf>=1.24,<2.0"' in dockerfile
    assert '"psycopg[binary]>=3.2,<4.0"' in dockerfile
    assert '"python-docx>=1.1,<2.0"' in dockerfile
    assert '"openpyxl>=3.1,<4.0"' in dockerfile
    assert '"python-pptx>=1.0,<2.0"' in dockerfile
    assert '"beautifulsoup4>=4.12,<5.0"' in dockerfile
    assert '"defusedxml>=0.7,<1.0"' in dockerfile
    assert "RUN useradd --create-home --uid 10001 parser" in dockerfile
    assert "USER parser" in dockerfile


def test_compose_parser_receives_database_url():
    compose = yaml.safe_load(
        (REPOSITORY_ROOT / "deployments/docker/docker-compose.yml").read_text()
    )
    parser_service = compose["services"]["parser"]

    assert parser_service["environment"]["DATABASE_URL"] == (
        "postgres://rag:rag@postgres:5432/rag?sslmode=disable"
    )


def test_compose_parser_has_runtime_configuration_and_dependencies():
    compose = yaml.safe_load(
        (REPOSITORY_ROOT / "deployments/docker/docker-compose.yml").read_text()
    )
    parser_service = compose["services"]["parser"]

    assert parser_service["environment"]["UPLOAD_DIR"] == "/var/lib/rag/uploads"
    assert parser_service["environment"]["PARSER_MAX_ATTEMPTS"] == "3"
    assert parser_service["environment"]["PARSER_VERSION"] == "parser-v2"
    assert parser_service["environment"]["CHUNKER_VERSION"] == "structure-v1"
    assert compose["services"]["chunker"]["environment"]["CHUNKER_VERSION"] == (
        "structure-v1"
    )
    assert parser_service["depends_on"] == {
        "postgres": {"condition": "service_healthy"},
        "rabbitmq": {"condition": "service_healthy"},
        "migrate": {"condition": "service_completed_successfully"},
    }
    assert parser_service["volumes"] == ["rag-uploads:/var/lib/rag/uploads"]


def test_kubernetes_parser_receives_database_url_from_secret():
    manifest_path = REPOSITORY_ROOT / "deployments/k8s/parser-deployment.yaml"
    manifest_text = manifest_path.read_text()
    deployment = yaml.safe_load(manifest_text)
    containers = deployment["spec"]["template"]["spec"]["containers"]
    parser_container = next(container for container in containers if container["name"] == "parser")
    database_env = next(item for item in parser_container["env"] if item["name"] == "DATABASE_URL")

    assert database_env["valueFrom"]["secretKeyRef"] == {
        "name": "rag-secrets",
        "key": "DATABASE_URL",
    }
    assert "value" not in database_env
    assert "postgres://" not in manifest_text
    assert "postgresql://" not in manifest_text
    assert "rag:rag" not in manifest_text


def test_kubernetes_parser_config_supplies_parser_runtime_values():
    config = next(
        document
        for document in yaml.safe_load_all(
            (REPOSITORY_ROOT / "deployments/k8s/config.yaml").read_text()
        )
        if document["kind"] == "ConfigMap"
    )

    assert config["data"]["UPLOAD_DIR"] == "/var/lib/rag/uploads"
    assert config["data"]["PARSER_MAX_ATTEMPTS"] == "3"
    assert config["data"]["PARSER_VERSION"] == "parser-v2"
    assert config["data"]["CHUNKER_VERSION"] == "structure-v1"


def test_kubernetes_migration_job_uses_external_secret_and_migration_configmap():
    manifest_path = REPOSITORY_ROOT / "deployments/k8s/migration-job.yaml"
    manifest_text = manifest_path.read_text()
    job = yaml.safe_load(manifest_text)
    container = job["spec"]["template"]["spec"]["containers"][0]
    database_env = next(item for item in container["env"] if item["name"] == "DATABASE_URL")
    migration_mount = container["volumeMounts"][0]
    migration_volume = job["spec"]["template"]["spec"]["volumes"][0]

    assert job["apiVersion"] == "batch/v1"
    assert job["kind"] == "Job"
    assert job["metadata"]["name"] == "rag-migrations"
    assert container["image"] == "migrate/migrate"
    assert database_env["valueFrom"]["secretKeyRef"] == {
        "name": "rag-secrets",
        "key": "DATABASE_URL",
    }
    assert migration_mount == {
        "name": "migrations",
        "mountPath": "/migrations",
        "readOnly": True,
    }
    assert migration_volume == {
        "name": "migrations",
        "configMap": {"name": "rag-migrations"},
    }
    assert container["command"] == ["/bin/sh", "-c"]
    assert container["args"] == [
        'exec /migrate -path /migrations -database "$DATABASE_URL" up'
    ]
    assert "CREATE TABLE" not in manifest_text
    assert "ALTER TABLE" not in manifest_text


def test_readme_documents_kubernetes_migration_release_order():
    readme = (REPOSITORY_ROOT / "README.md").read_text()
    commands = [
        "kubectl create configmap rag-migrations --from-file=db/migrations/",
        "kubectl apply -f deployments/k8s/migration-job.yaml",
        "kubectl wait --for=condition=complete job/rag-migrations",
        "kubectl apply -f deployments/k8s/config.yaml",
    ]

    positions = [readme.index(command) for command in commands]

    assert positions == sorted(positions)
    assert "generated from the repository migrations" in readme
    assert "SQL" not in readme[positions[0] : positions[-1]]


def test_base_parser_dockerfile_remains_free_of_tesseract():
    dockerfile = (REPOSITORY_ROOT / "workers/parser/Dockerfile").read_text()

    assert "tesseract" not in dockerfile
    assert "apt-get" not in dockerfile


def test_parser_ocr_dockerfile_installs_tesseract_offline_and_runs_unprivileged():
    dockerfile = (REPOSITORY_ROOT / "workers/parser/Dockerfile.ocr").read_text()

    for expected in (
        "tesseract-ocr",
        "tesseract-ocr-eng",
        "tesseract-ocr-spa",
        "--no-install-recommends",
        "ENV OMP_THREAD_LIMIT=1",
        '"pydantic>=2.0,<3.0"',
        '"pika>=1.3,<2.0"',
        '"pymupdf>=1.24,<2.0"',
        '"psycopg[binary]>=3.2,<4.0"',
        '"python-docx>=1.1,<2.0"',
        '"openpyxl>=3.1,<4.0"',
        '"python-pptx>=1.0,<2.0"',
        '"beautifulsoup4>=4.12,<5.0"',
        '"defusedxml>=0.7,<1.0"',
        "RUN useradd --create-home --uid 10001 parser",
        "USER parser",
    ):
        assert expected in dockerfile


def test_compose_parser_ocr_is_isolated_under_ocr_profile():
    compose = yaml.safe_load(
        (REPOSITORY_ROOT / "deployments/docker/docker-compose.yml").read_text()
    )
    parser_service = compose["services"]["parser"]
    parser_ocr = compose["services"]["parser-ocr"]

    assert parser_service["environment"].get("OCR_ENABLED", "false") == "false"
    assert parser_ocr["profiles"] == ["ocr"]
    assert parser_ocr["build"]["dockerfile"] == "parser/Dockerfile.ocr"
    assert parser_ocr["environment"]["OCR_ENABLED"] == "true"
    assert parser_ocr["environment"]["OCR_DOC_TIMEOUT_SECONDS"] == "240"
    assert parser_ocr["environment"]["PARSER_VERSION"] == "parser-v2-ocr"


def test_kubernetes_optional_parser_ocr_manifest_has_dedicated_limits_and_security_context():
    manifest_path = (
        REPOSITORY_ROOT / "deployments/k8s/optional/parser-ocr-deployment.yaml"
    )
    manifest_text = manifest_path.read_text()
    deployment = yaml.safe_load(manifest_text)
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env_map = {
        item["name"]: item.get("value")
        for item in container["env"]
        if "value" in item
    }

    assert deployment["metadata"]["name"] == "rag-parser"
    assert container["image"] == "rag-parser-ocr:dev"
    assert container["resources"]["limits"] == {"cpu": "1000m", "memory": "1Gi"}
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["runAsNonRoot"] is True
    assert env_map["OCR_ENABLED"] == "true"
    assert env_map["OMP_THREAD_LIMIT"] == "1"
    assert "postgres://" not in manifest_text
    assert "amqp://" not in manifest_text
    assert "rag:rag" not in manifest_text
