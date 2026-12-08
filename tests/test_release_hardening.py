from __future__ import annotations

import hashlib
import hmac
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.routes import scim
from scripts.audit_eval_datasets import audit_manifest
from src.acl import apply_acl_template, normalize_acl
from src.backup_service import schedule_process_restart
from src.connectors.service import public_connector, rotate_webhook_secret, verify_connector_webhook
from src.db.models import Base, SourceConnector, User
from src.feedback_router import CATEGORY_ANSWER, classify_feedback
from src.ingest_guard import guard_chunks
from src.mcp_stdio import mcp_child_env, resolve_mcp_launch, sandbox_status
from src.runtime_profile import answer_capabilities, capabilities, validate_runtime_profile
from src.web_loader import WebFetchError, extract_main_text, is_public_ip, validate_url


class _Item:
    def __init__(self, text: str, metadata: dict | None = None):
        self.text = text
        self.metadata = metadata or {}


def test_runtime_capabilities_distinguish_extractive_and_remote_generation(monkeypatch):
    extractive = answer_capabilities({"llm": {"backend": "extractive"}})
    remote = answer_capabilities(
        {
            "llm": {
                "backend": "openai",
                "openai": {"base_url": "https://example.invalid/v1", "model": "chat"},
            }
        }
    )

    assert extractive["mode"] == "extractive"
    assert extractive["supports_article_summary"] is False
    assert remote["mode"] == "generative"
    assert remote["supports_article_summary"] is True
    assert remote["data_boundary"] == "external_service"
    assert remote["cost_model"] == "provider_token_billing"


def test_runtime_capabilities_report_single_node_boundaries(monkeypatch):
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "chroma")
    monkeypatch.setenv("KG_BACKEND", "sqlite")
    monkeypatch.setenv("ZHIGE_DEPLOYMENT_MODE", "single-node")
    payload = capabilities({"llm": {"backend": "extractive"}})

    assert payload["deployment"]["topology"] == "single-node"
    assert payload["deployment"]["ha_supported"] is False
    assert payload["deployment"]["horizontal_scaling_supported"] is False
    assert payload["enterprise"]["document_acl_templates"] is True
    assert payload["external_sources"]["connectors"]["mode"] == "polling_with_optional_webhook"

    monkeypatch.setenv("ZHIGE_DEPLOYMENT_MODE", "ha")
    with pytest.raises(RuntimeError, match="前置条件未满足"):
        validate_runtime_profile({"vector_store": {"backend": "chroma"}})


def test_sentinel_urls_count_as_shared_redis(monkeypatch):
    sentinel = (
        "redis+sentinel://sentinel-1:26379,sentinel-2:26379,"
        "sentinel-3:26379/zhige-master"
    )
    monkeypatch.setenv("REDIS_URL", sentinel)
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URL", sentinel)
    monkeypatch.setenv("CACHE_STORAGE_URL", sentinel)
    payload = capabilities({"llm": {"backend": "extractive"}})

    assert payload["deployment"]["rate_limit_shared"] is True
    assert payload["deployment"]["cache_shared"] is True
    assert payload["deployment"]["redis_shared"] is True
    assert payload["enterprise"]["directory_sync"]["groups_sync"] is True
    assert payload["enterprise"]["directory_sync"]["sso"] is True


def test_acl_template_normalization_and_override():
    assert normalize_acl(" hr, compliance,hr ") == "hr,compliance"
    assert normalize_acl("hr,*") == "*"
    with pytest.raises(ValueError):
        normalize_acl(" , ")
    with pytest.raises(ValueError):
        normalize_acl("hr\x00finance")

    items = [_Item("a", {"acl": "old"}), _Item("b", {"department": "old"})]
    changed = apply_acl_template(
        items,
        {"id": "tpl-1", "name": "人力制度", "acl": "hr,legal", "department": "hr"},
    )
    assert changed == 2
    assert all(item.metadata["acl"] == "hr,legal" for item in items)
    assert all(item.metadata["department"] == "hr" for item in items)
    assert all(item.metadata["acl_template_id"] == "tpl-1" for item in items)


def _connector_with_secret() -> tuple[SourceConnector, str]:
    connector = SourceConnector(
        id="connector-1",
        user_id="user-1",
        kb_id="kb-1",
        kind="github",
        name="docs",
        config_ciphertext="encrypted",
        state_json="{}",
        enabled=True,
        sync_status="idle",
        webhook_received_count=0,
    )
    secret = rotate_webhook_secret(connector)
    return connector, secret


def test_connector_webhook_shared_secret_and_github_hmac():
    connector, secret = _connector_with_secret()
    body = b'{"ref":"refs/heads/main"}'
    signature = "sha256=" + hmac.new(
        secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()

    assert verify_connector_webhook(
        connector, body=body, shared_secret=secret
    ) is True
    assert verify_connector_webhook(
        connector, body=body, github_signature=signature
    ) is True
    assert verify_connector_webhook(
        connector, body=body, shared_secret="wrong"
    ) is False
    public = public_connector(connector)
    assert public["webhook_enabled"] is True
    assert "webhook_secret" not in public
    assert public["webhook_url"].endswith(connector.id)


def test_mcp_container_launch_is_restricted_and_optional_remote(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MCP_SANDBOX_MODE", "container")
    monkeypatch.setenv("MCP_SANDBOX_IMAGE", "zhige/mcp-sandbox:test")
    monkeypatch.setenv("MCP_SANDBOX_WORKSPACE", str(workspace))
    monkeypatch.setenv("MCP_SANDBOX_DOCKER_HOST", "ssh://runner.example")
    monkeypatch.setenv("MCP_SANDBOX_NETWORK", "none")
    monkeypatch.setattr("src.mcp_stdio.shutil.which", lambda name: f"/usr/bin/{name}")

    command, args = resolve_mcp_launch("python", ["server.py"])
    rendered = " ".join([command, *args])
    assert command == "/usr/bin/docker"
    assert "-H ssh://runner.example" in rendered
    assert "--network none" in rendered
    assert "--read-only" in rendered
    assert "--cap-drop ALL" in rendered
    assert f"{workspace}:/workspace:ro" in rendered
    assert rendered.endswith("zhige/mcp-sandbox:test python server.py")
    assert sandbox_status()["remote_runner"] is True

    monkeypatch.delenv("MCP_SANDBOX_IMAGE")
    with pytest.raises(Exception, match="MCP_SANDBOX_IMAGE"):
        resolve_mcp_launch("python", [])


def test_mcp_child_environment_only_returns_allowlisted_secrets(monkeypatch):
    monkeypatch.setenv("MCP_ENV_ALLOWLIST", "MCP_PUBLIC_TOKEN")
    monkeypatch.setenv("MCP_PUBLIC_TOKEN", "allowed")
    monkeypatch.setenv("PRIVATE_API_KEY", "must-not-leak")
    child = mcp_child_env()
    assert child["MCP_PUBLIC_TOKEN"] == "allowed"
    assert "PRIVATE_API_KEY" not in child
    assert child["PYTHONIOENCODING"] == "utf-8"


def test_scim_token_validation(monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    monkeypatch.setenv("ZHIGE_SCIM_TOKEN", "a-secure-scim-token")
    scim.require_scim_token("Bearer a-secure-scim-token")
    with pytest.raises(HTTPException) as caught:
        scim.require_scim_token("Bearer wrong")
    assert caught.value.status_code == 401


def test_scim_user_lifecycle_and_last_admin_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    engine = create_engine(f"sqlite:///{tmp_path / 'scim.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        created = scim.create_scim_user(
            scim.SCIMUserBody(
                userName="alice",
                emails=[scim.SCIMEmail(value="alice@example.com")],
                department="finance",
                role="admin",
            ),
            db,
        )
        assert created["userName"] == "alice"
        assert created["role"] == "admin"
        assert created["active"] is True

        user = db.query(User).filter(User.username == "alice").one()
        with pytest.raises(HTTPException, match="至少保留一个启用中的管理员"):
            scim.patch_scim_user(
                user.id,
                scim.SCIMPatchBody(
                    Operations=[scim.SCIMPatchOperation(op="replace", path="active", value=False)]
                ),
                db,
            )
        scim.create_scim_user(
            scim.SCIMUserBody(
                userName="backup-admin",
                emails=[scim.SCIMEmail(value="backup-admin@example.com")],
                role="admin",
            ),
            db,
        )
        patched = scim.patch_scim_user(
            user.id,
            scim.SCIMPatchBody(
                Operations=[
                    scim.SCIMPatchOperation(op="replace", path="department", value="security"),
                    scim.SCIMPatchOperation(op="replace", path="role", value="editor"),
                ]
            ),
            db,
        )
        assert patched["department"] == "security"
        assert patched["role"] == "editor"
    finally:
        db.close()
        engine.dispose()


def test_feedback_classifier_respects_provider_and_confidence():
    class Provider:
        def __init__(self, label, confidence):
            self.label = label
            self.confidence = confidence

        def choice(self, *args, **kwargs):
            return SimpleNamespace(
                label=self.label,
                confidence=self.confidence,
                probabilities={self.label: self.confidence},
            )

    routed = classify_feedback(
        "报销金额错了",
        correction="应为 350 元",
        provider=Provider(CATEGORY_ANSWER, 0.9),
    )
    assert routed.category == CATEGORY_ANSWER
    assert routed.label == "事实错误"
    assert classify_feedback(
        "问题", provider=Provider(CATEGORY_ANSWER, 0.2), min_confidence=0.5
    ) is None
    assert classify_feedback("问题", provider=None) is None


def test_ingest_guard_flags_and_drops_semantic_failures():
    class Provider:
        def decide(self, text, spec):
            return {
                "quality": SimpleNamespace(normalized=0.1),
                "compliance": SimpleNamespace(probability=0.95),
            }

    chunks = [_Item("bad", {"source": "bad.md"}), _Item("also bad", {"source": "x.md"})]
    result = guard_chunks(
        chunks,
        Provider(),
        {"enabled": True, "action": "drop", "max_chunks": 1},
    )
    assert len(result.kept) == 1
    assert len(result.dropped) == 1
    assert result.report["checked"] == 1
    assert chunks[0].metadata["_guard_low_quality"] is True
    assert chunks[0].metadata["_guard_suspicious"] is True


def test_web_loader_rejects_private_and_non_http_and_extracts_main_text():
    assert is_public_ip("8.8.8.8") is True
    assert is_public_ip("127.0.0.1") is False
    with pytest.raises(WebFetchError, match="不允许抓取内网"):
        validate_url("http://127.0.0.1/admin")
    with pytest.raises(WebFetchError, match="仅支持"):
        validate_url("file:///etc/passwd")
    assert validate_url("http://127.0.0.1/admin", allow_private=True).hostname == "127.0.0.1"

    title, text = extract_main_text(
        "<html><head><title>制度</title></head><body><nav>菜单</nav>"
        "<main><h1>报销</h1><p>住宿标准为 350 元。</p><script>alert(1)</script></main></body></html>"
    )
    assert title == "制度"
    assert "住宿标准" in text
    assert "菜单" not in text
    assert "alert" not in text


def test_eval_manifest_has_unique_cases_and_holdout_coverage():
    report = audit_manifest()
    suites = {item["name"]: item for item in report["suites"]}
    assert report["unique_sample_ids"] == 280
    assert suites["local_readiness"]["samples"] == 42
    assert suites["local_holdout"]["samples"] == 16
    assert suites["public_enterprise_development"]["samples"] == 150
    assert suites["public_enterprise_holdout"]["samples"] == 50


def test_restore_restart_is_opt_in(monkeypatch):
    class Timer:
        def __init__(self, delay, callback):
            self.delay = delay
            self.callback = callback
            self.daemon = False
            self.started = False

        def start(self):
            self.started = True

    timers = []
    monkeypatch.setenv("ZHIGE_RESTORE_AUTO_RESTART_ALLOWED", "1")
    monkeypatch.setattr("src.backup_service.threading.Timer", lambda delay, cb: timers.append(Timer(delay, cb)) or timers[-1])
    assert schedule_process_restart(0.5) is True
    assert timers[0].delay == 0.5
    assert timers[0].started is True
    monkeypatch.setenv("ZHIGE_RESTORE_AUTO_RESTART_ALLOWED", "0")
    assert schedule_process_restart() is False
