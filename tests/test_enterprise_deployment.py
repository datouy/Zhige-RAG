from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import HTTPException

from api.main import app
from src.db.models import Base


ROOT = Path(__file__).resolve().parents[1]


def test_compose_enables_shared_rate_limit_and_cache():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    env = compose["services"]["api"]["environment"]
    assert "REDIS_URL=redis://redis:6379/0" in env
    assert "RATE_LIMIT_STORAGE_URL=redis://redis:6379/0" in env
    assert "CACHE_STORAGE_URL=redis://redis:6379/0" in env
    assert "ZHIGE_LOCAL_OVERRIDES_PATH=/app/data/local_overrides.yaml" in env
    assert "ZHIGE_MODEL_SETTINGS_READONLY=${ZHIGE_MODEL_SETTINGS_READONLY:-1}" in env
    assert "ZHIGE_COOKIE_SECURE=${ZHIGE_COOKIE_SECURE:-1}" in env
    assert "ZHIGE_TOKEN_RESPONSE_ENABLED=${ZHIGE_TOKEN_RESPONSE_ENABLED:-0}" in env
    assert any("ZHIGE_BOOTSTRAP_TOKEN=" in item and ":?" in item for item in env)
    healthcheck = compose["services"]["api"]["healthcheck"]["test"]
    assert any("/api/health/live" in item for item in healthcheck)


def test_kubernetes_probes_and_cpu_defaults_are_consistent():
    deployment_text = (ROOT / "k8s" / "deployment.yaml").read_text(encoding="utf-8")
    deployment = next(
        doc
        for doc in yaml.safe_load_all(deployment_text)
        if doc and doc.get("kind") == "Deployment"
    )
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert deployment["spec"]["strategy"]["type"] == "RollingUpdate"
    assert deployment["spec"]["replicas"] >= 3
    assert container["livenessProbe"]["httpGet"]["path"] == "/api/health/live"
    assert container["startupProbe"]["httpGet"]["path"] == "/api/health/live"
    assert container["readinessProbe"]["httpGet"]["path"] == "/api/ready"
    assert "nvidia.com/gpu" not in deployment_text
    assert "gpu: \"true\"" not in deployment_text
    assert "ZHIGE_SECRETS_KEY" in deployment_text
    configmap = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "k8s" / "configmap.yaml").read_text(encoding="utf-8")
        )
        if doc and doc.get("kind") == "ConfigMap"
    )
    # 多副本共享存储下模型配置由 ConfigMap/环境变量统一管理，禁止每个 Pod
    # 写各自的临时盘造成模型配置漂移。
    assert configmap["data"]["ZHIGE_MODEL_SETTINGS_READONLY"] == "1"
    assert "ZHIGE_LOCAL_OVERRIDES_PATH" not in configmap["data"]
    assert configmap["data"]["ZHIGE_DEPLOYMENT_MODE"] == "ha"
    assert configmap["data"]["VECTOR_STORE_BACKEND"] == "pgvector"
    assert configmap["data"]["KG_BACKEND"] == "postgres"
    assert configmap["data"]["RAW_STORAGE_BACKEND"] == "postgres"
    hpa = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "k8s" / "hpa.yaml").read_text(encoding="utf-8")
        )
        if doc and doc.get("kind") == "HorizontalPodAutoscaler"
    )
    assert hpa["spec"]["minReplicas"] >= 2
    assert hpa["spec"]["maxReplicas"] >= 4


def test_ci_actually_runs_regression_tests():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "python -m pytest tests" in ci
    assert "scripts/seed_eval_corpus.py" in ci
    assert "--fail-on-source-mismatch" in ci
    assert "--allow-empty-eval" not in ci


def test_runtime_images_include_postgres_backup_tools():
    for filename in ("Dockerfile", "Dockerfile.lite"):
        text = (ROOT / filename).read_text(encoding="utf-8")
        assert "postgresql-client" in text


def test_ingest_worker_uses_sql_queue_and_healthcheck_reads_the_same_backend():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    api_env = compose["services"]["api"]["environment"]
    worker_env = compose["services"]["ingest-worker"]["environment"]
    worker_healthcheck = compose["services"]["ingest-worker"]["healthcheck"]["test"]
    assert api_env.count("INGEST_JOB_BACKEND=sql") == 1
    assert worker_env.count("INGEST_JOB_BACKEND=sql") == 1
    assert any("worker_health(60)" in item for item in worker_healthcheck)
    assert not any("ingest_worker_heartbeat.json" in item for item in worker_healthcheck)
    assert (
        "ZHIGE_MODEL_SETTINGS_READONLY=${ZHIGE_MODEL_SETTINGS_READONLY:-1}"
        in worker_env
    )


def test_model_settings_api_rejects_writes_in_multi_replica_mode(monkeypatch):
    from api.routes import settings

    monkeypatch.setenv("ZHIGE_MODEL_SETTINGS_READONLY", "1")
    admin = SimpleNamespace(is_admin=True)
    with pytest.raises(HTTPException) as update_error:
        asyncio.run(
            settings.api_update_model_settings(
                settings.ModelSettingsBody(),
                current_user=admin,
            )
        )
    assert update_error.value.status_code == 409

    with pytest.raises(HTTPException) as reset_error:
        asyncio.run(settings.api_clear_model_settings(current_user=admin))
    assert reset_error.value.status_code == 409


def test_dependency_profiles_keep_optional_stacks_separate():
    def locked_packages(filename: str) -> set[str]:
        names = set()
        for line in (ROOT / filename).read_text(encoding="utf-8").splitlines():
            if "==" in line and not line.startswith(("#", " ")):
                names.add(line.split("==", 1)[0].lower())
        return names

    core = locked_packages("requirements.lock.txt")
    server = locked_packages("requirements-server.lock.txt")
    ocr = locked_packages("requirements-ocr.lock.txt")
    dev = locked_packages("requirements-dev.lock.txt")
    # httpx is also pulled in transitively by Chroma; the split still removes
    # the explicit server pin.  These packages are genuinely absent from
    # the core lock and appear only in their intended profiles.
    server_only = {"psycopg", "redis", "neo4j", "boto3"}
    ocr_only = {"pymupdf", "rapidocr-onnxruntime", "opencv-python"}

    assert core.isdisjoint(server_only | ocr_only)
    assert server_only <= server and server.isdisjoint(ocr_only)
    assert ocr_only <= ocr and ocr.isdisjoint(server_only)
    assert (server_only | ocr_only) <= dev


def test_incremental_connector_schema_and_cronjob_are_available():
    assert "source_connectors" in Base.metadata.tables
    cronjob = yaml.safe_load(
        (ROOT / "k8s" / "connector-sync-cronjob.yaml").read_text(encoding="utf-8")
    )
    assert cronjob["kind"] == "CronJob"
    command = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"][
        "containers"
    ][0]["command"]
    assert "scripts/sync_connectors.py" in command


def test_document_routes_are_registered_from_their_own_module():
    paths = app.openapi()["paths"]
    assert "/api/v1/documents/{doc_id}/chunks" in paths
    assert "/api/v1/documents/{doc_id}/file" in paths
    assert "/api/v1/documents/{doc_id}/page-image" in paths
    assert "/api/v1/documents/{record_id}/reindex" in paths
    assert "/api/v1/connectors" in paths
    assert "/api/v1/connectors/{connector_id}/sync" in paths
