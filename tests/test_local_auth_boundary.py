from __future__ import annotations

import asyncio
import json

from src.middleware.network_guard import LocalAuthNetworkGuard


def _run(scope: dict, monkeypatch, *, team: bool = False, allow_remote: bool = False):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team" if team else "local")
    monkeypatch.setenv("ZHIGE_ALLOW_LOCAL_AUTH_REMOTE", "1" if allow_remote else "0")
    reached = []
    sent = []

    async def app(asgi_scope, receive, send):
        reached.append(asgi_scope)

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(LocalAuthNetworkGuard(app)(scope, receive, send))
    return reached, sent


def _http_scope(*, peer: str, method: str = "GET", headers: list[tuple[str, str]] = ()) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": "/api/v1/settings",
        "raw_path": b"/api/v1/settings",
        "query_string": b"",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers],
        "client": (peer, 50000),
        "server": ("127.0.0.1", 8000),
    }


def test_local_mode_rejects_remote_peer_even_when_bound_publicly(monkeypatch):
    reached, sent = _run(_http_scope(peer="203.0.113.8"), monkeypatch)

    assert reached == []
    assert sent[0]["status"] == 403
    body = json.loads(sent[1]["body"].decode("utf-8"))
    assert body["error"] == "local_auth_remote_blocked"


def test_local_mode_rejects_public_client_forwarded_by_loopback_proxy(monkeypatch):
    scope = _http_scope(
        peer="127.0.0.1",
        headers=[("x-forwarded-for", "127.0.0.1, 203.0.113.9")],
    )

    reached, sent = _run(scope, monkeypatch)

    assert reached == []
    assert sent[0]["status"] == 403
    assert json.loads(sent[1]["body"])["reason"] == "forwarded_client"


def test_team_mode_and_loopback_local_mode_keep_existing_access(monkeypatch):
    remote_scope = _http_scope(peer="203.0.113.10")
    reached_team, sent_team = _run(remote_scope, monkeypatch, team=True)
    reached_local, sent_local = _run(_http_scope(peer="127.0.0.1"), monkeypatch)

    assert len(reached_team) == 1 and sent_team == []
    assert len(reached_local) == 1 and sent_local == []


def test_local_mode_requires_same_origin_for_browser_writes(monkeypatch):
    cross_site = _http_scope(
        peer="127.0.0.1",
        method="POST",
        headers=[("host", "localhost:8000"), ("origin", "https://evil.example")],
    )
    same_origin = _http_scope(
        peer="127.0.0.1",
        method="POST",
        headers=[("host", "localhost:8000"), ("origin", "http://localhost:8000")],
    )

    reached_bad, sent = _run(cross_site, monkeypatch)
    reached_good, sent_good = _run(same_origin, monkeypatch)

    assert reached_bad == []
    assert sent[0]["status"] == 403
    assert json.loads(sent[1]["body"])["error"] == "local_auth_cross_site"
    assert len(reached_good) == 1 and sent_good == []


def test_local_mode_rejects_cross_site_websocket_handshake(monkeypatch):
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": "/ws/chat",
        "raw_path": b"/ws/chat",
        "query_string": b"",
        "headers": [
            (b"host", b"localhost:8000"),
            (b"origin", b"https://evil.example"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
        "subprotocols": [],
    }

    reached, sent = _run(scope, monkeypatch)

    assert reached == []
    assert sent == [{"type": "websocket.close", "code": 1008, "reason": "cross_site"}]


def test_remote_override_still_blocks_cross_site_writes(monkeypatch):
    scope = _http_scope(
        peer="10.0.0.8",
        method="POST",
        headers=[
            ("host", "knowledge.intranet:8000"),
            ("referer", "https://evil.example/form"),
        ],
    )

    reached, sent = _run(scope, monkeypatch, allow_remote=True)

    assert reached == []
    assert json.loads(sent[1]["body"])["reason"] == "cross_site"


def test_unknown_forwarded_address_and_malformed_origin_port_fail_closed(monkeypatch):
    forwarded = _http_scope(
        peer="127.0.0.1",
        headers=[("forwarded", "for=unknown")],
    )
    malformed = _http_scope(
        peer="127.0.0.1",
        method="POST",
        headers=[("host", "localhost:8000"), ("origin", "http://localhost:bad")],
    )

    reached_forwarded, sent_forwarded = _run(forwarded, monkeypatch)
    reached_malformed, sent_malformed = _run(malformed, monkeypatch)

    assert reached_forwarded == [] and sent_forwarded[0]["status"] == 403
    assert reached_malformed == [] and sent_malformed[0]["status"] == 403
