"""Cross-replica HA smoke test for the shared-storage topology.

The script intentionally reads secrets from an env file path supplied by the
caller and never prints them. It uploads through API replica 1, polls the job
on replica 2, then downloads the raw object through replica 2 and verifies the
SHA-256 of the bytes read from shared object storage.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Tuple
from urllib.parse import quote

import httpx


def _load_env(path: Path) -> None:
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key, value)


def _login_or_bootstrap(
    client: httpx.Client, base: str, env_path: Path
) -> Tuple[str, str]:
    env = os.environ
    password = env.get("ZHIGE_TEST_ADMIN_PASSWORD") or ("Adm_" + uuid.uuid4().hex)
    if not env.get("ZHIGE_TEST_ADMIN_PASSWORD"):
        with env_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\nZHIGE_TEST_ADMIN_PASSWORD={password}\n")
        env["ZHIGE_TEST_ADMIN_PASSWORD"] = password
    bootstrap = env.get("ZHIGE_BOOTSTRAP_TOKEN", "")
    if bootstrap:
        response = client.post(
            f"{base}/api/v1/team/bootstrap",
            json={
                "username": "ha-admin",
                "email": "ha-admin@example.test",
                "password": password,
                "bootstrap_token": bootstrap,
            },
        )
        if response.status_code < 400:
            return password, "bootstrap"
    login = client.post(
        f"{base}/api/v1/team/login",
        json={"login": "ha-admin", "password": password},
    )
    login.raise_for_status()
    return password, "login"


def _first_kb(client: httpx.Client, base: str) -> Dict[str, Any]:
    response = client.get(f"{base}/api/v1/kb")
    response.raise_for_status()
    payload = response.json()
    items = payload.get("knowledge_bases") or []
    if not items:
        created = client.post(
            f"{base}/api/v1/kb",
            json={"name": "HA smoke", "description": "shared-storage verification"},
        )
        created.raise_for_status()
        items = [created.json()]
    return dict(items[0])


def _wait_job(client: httpx.Client, base: str, job_id: str) -> Dict[str, Any]:
    last: Dict[str, Any] = {}
    for _ in range(120):
        response = client.get(f"{base}/api/v1/ingest/jobs/{quote(job_id, safe='')}")
        response.raise_for_status()
        last = dict(response.json())
        if last.get("status") in {"done", "failed", "dead_letter", "interrupted"}:
            return last
        time.sleep(0.5)
    raise RuntimeError(f"job did not finish: {last}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--api-1", default="http://127.0.0.1:18000")
    parser.add_argument("--api-2", default="http://127.0.0.1:18001")
    args = parser.parse_args()
    env_path = Path(args.env_file)
    _load_env(env_path)

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        ready1 = client.get(f"{args.api_1}/api/ready")
        ready1.raise_for_status()
        ready2 = client.get(f"{args.api_2}/api/ready")
        ready2.raise_for_status()
        deployment = ready2.json()["checks"]["deployment"]
        if not deployment.get("ha_supported"):
            raise RuntimeError(f"HA is not supported: {deployment}")

        password, auth_method = _login_or_bootstrap(client, args.api_1, env_path)
        os.environ["ZHIGE_TEST_ADMIN_PASSWORD"] = password
        kb = _first_kb(client, args.api_2)
        kb_id = str(kb["id"])
        filename = f"ha-smoke-{uuid.uuid4().hex}.txt"
        content = ("知阁跨实例共享存储验证\n" + "共享对象与向量分块\n" * 5000).encode("utf-8")

        upload = client.post(
            f"{args.api_1}/api/v1/ingest",
            data={"background": "true", "kb_id": kb_id},
            files={"file": (filename, content, "text/plain")},
        )
        upload.raise_for_status()
        job_id = str(upload.json().get("job_id") or "")
        if not job_id:
            raise RuntimeError(f"upload did not return a job id: {upload.text}")

        job = _wait_job(client, args.api_2, job_id)
        if job.get("status") != "done":
            raise RuntimeError(f"job failed: {job}")

        docs_response = client.get(
            f"{args.api_2}/api/v1/documents", params={"kb_id": kb_id}
        )
        docs_response.raise_for_status()
        documents = docs_response.json().get("documents") or []
        record = next((item for item in documents if item.get("source") == filename), None)
        if record is None:
            raise RuntimeError("cross-replica document ledger did not contain the upload")

        raw = client.get(
            f"{args.api_2}/api/v1/documents/{quote(filename, safe='')}/file",
            params={"kb_id": kb_id},
        )
        raw.raise_for_status()
        if hashlib.sha256(content).digest() != hashlib.sha256(raw.content).digest():
            raise RuntimeError("raw object bytes differ after cross-replica read")

        print(
            f"HA smoke passed: auth={auth_method}, job={job.get('status')}, "
            f"chunks={(job.get('result') or {}).get('chunks')}, "
            f"vector={deployment.get('vector_backend')}, "
            f"graph={deployment.get('graph_backend')}, "
            f"raw={deployment.get('raw_storage_mode')}, cross_replica=true"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
