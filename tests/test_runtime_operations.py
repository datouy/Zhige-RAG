from __future__ import annotations

from scripts import doctor


def _titles() -> list[tuple[str, str]]:
    return [(level, title) for level, title, _hint in doctor._findings]


def test_doctor_explains_single_node_and_accepts_sql_worker(monkeypatch):
    doctor._findings.clear()
    monkeypatch.setenv("ZHIGE_DEPLOYMENT_MODE", "single-node")
    monkeypatch.setenv("INGEST_JOB_BACKEND", "sql")
    monkeypatch.setenv("INGEST_EXECUTION_MODE", "worker")
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    monkeypatch.setenv("ZHIGE_COOKIE_SECURE", "1")

    doctor.check_runtime_topology({})

    findings = _titles()
    assert any("检索拓扑" in title and level == doctor.INFO for level, title in findings)
    assert any("单节点部署" in title and level == doctor.WARN for level, title in findings)
    assert not any("JSON 任务文件" in title for _, title in findings)
    assert not any("Secure Cookie" in title for _, title in findings)


def test_doctor_flags_unsafe_local_remote_and_json_worker(monkeypatch):
    doctor._findings.clear()
    monkeypatch.setenv("INGEST_JOB_BACKEND", "json")
    monkeypatch.setenv("INGEST_EXECUTION_MODE", "worker")
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "local")
    monkeypatch.setenv("ZHIGE_ALLOW_LOCAL_AUTH_REMOTE", "1")

    doctor.check_runtime_topology({})

    findings = _titles()
    assert any("JSON 任务文件" in title for _, title in findings)
    assert any("允许了远程来源" in title for _, title in findings)
    assert not any("网络边界已启用" in title for _, title in findings)


def test_doctor_fails_unsupported_ha_and_unknown_task_backend(monkeypatch):
    doctor._findings.clear()
    monkeypatch.setenv("ZHIGE_DEPLOYMENT_MODE", "ha")
    monkeypatch.setenv("INGEST_JOB_BACKEND", "json")

    doctor.check_runtime_topology({})

    assert any(
        level == doctor.FAIL and "部署组合不受支持" in title
        for level, title in _titles()
    )
