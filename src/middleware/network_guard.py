"""Network boundary for the zero-login local identity mode.

``ZHIGE_AUTH_MODE=local`` is convenient on a developer workstation, but every
request becomes the fixed local administrator.  Binding uvicorn to ``0.0.0.0``
therefore used to expose an administrator API to the whole network.  The guard
below keeps that mode useful for loopback clients while failing closed for any
remote TCP peer or forwarded public address.

The check is implemented as raw ASGI middleware so WebSocket upgrades receive
the same treatment as HTTP requests.  Browser writes are also checked for a
same-origin ``Origin``/``Referer`` to prevent a hostile site from driving the
local API through a user's browser.
"""
from __future__ import annotations

import ipaddress
import json
import os
from typing import Any, Optional
from urllib.parse import urlsplit

from src.team_auth import team_mode
from src.utils import get_logger

logger = get_logger("middleware.network_guard")

_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_TRUE_VALUES = {"1", "true", "yes", "on"}


def _header_map(scope: dict[str, Any]) -> dict[str, list[str]]:
    headers: dict[str, list[str]] = {}
    for raw_name, raw_value in scope.get("headers") or []:
        try:
            name = raw_name.decode("latin-1").lower()
            value = raw_value.decode("latin-1")
        except (AttributeError, UnicodeDecodeError):
            continue
        headers.setdefault(name, []).append(value)
    return headers


def _first_header(headers: dict[str, list[str]], name: str) -> str:
    values = headers.get(name.lower()) or []
    return values[0].strip() if values else ""


def _is_loopback_host(value: Any) -> bool:
    """Return whether an ASGI peer or proxy address is loopback.

    ``testclient`` is emitted only by Starlette's in-process test transport; a
    real TCP peer can never have that hostname.  A missing peer means the ASGI
    server is using a local Unix-domain socket or an in-process transport.
    """
    host = str(value or "").strip().strip("[]").lower()
    if not host or host in {"localhost", "testclient"}:
        return True
    host = host.split("%", 1)[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def _forwarded_addresses(headers: dict[str, list[str]]) -> list[str]:
    """Extract hop addresses without trusting their order for authorisation."""
    addresses: list[str] = []
    for raw in headers.get("x-forwarded-for") or []:
        addresses.extend(part.strip() for part in raw.split(",") if part.strip())
    for raw in headers.get("forwarded") or []:
        for item in raw.split(","):
            for part in item.split(";"):
                key, separator, value = part.strip().partition("=")
                if separator and key.lower() == "for":
                    value = value.strip().strip('"')
                    if value.startswith("[") and "]" in value:
                        value = value[1 : value.index("]")]
                    elif value.count(":") == 1:
                        value = value.split(":", 1)[0]
                    if value:
                        addresses.append(value)
    return addresses


def _origin_matches_host(origin: str, host: str, request_scheme: str) -> bool:
    if not origin or not host or origin.strip().lower() == "null":
        return False
    try:
        origin_parts = urlsplit(origin.strip())
        host_parts = urlsplit(f"//{host.strip()}")
    except ValueError:
        return False
    if origin_parts.scheme not in {"http", "https"} or not origin_parts.hostname:
        return False
    if not host_parts.hostname:
        return False
    try:
        origin_port = origin_parts.port or (
            443 if origin_parts.scheme == "https" else 80
        )
        host_port = host_parts.port or (443 if request_scheme == "https" else 80)
    except ValueError:
        # Malformed ports are not an origin we can safely authenticate.
        return False
    return (
        origin_parts.hostname.rstrip(".").lower()
        == host_parts.hostname.rstrip(".").lower()
        and origin_port == host_port
    )


def _cross_site_request(scope: dict[str, Any], headers: dict[str, list[str]]) -> bool:
    """Reject browser writes whose provenance is explicitly another site."""
    fetch_site = _first_header(headers, "sec-fetch-site").lower()
    if fetch_site == "cross-site":
        return True

    host = _first_header(headers, "host") or _first_header(headers, "x-forwarded-host")
    request_scheme = (
        _first_header(headers, "x-forwarded-proto")
        or str(scope.get("scheme") or "http")
    ).split(",", 1)[0].strip().lower()
    origin = _first_header(headers, "origin")
    if origin:
        return not _origin_matches_host(origin, host, request_scheme)

    referer = _first_header(headers, "referer")
    if referer:
        return not _origin_matches_host(referer, host, request_scheme)

    # Command-line clients normally omit browser provenance headers.  Modern
    # browsers include Origin on unsafe fetch/form requests and Sec-Fetch-Site on
    # navigations, so absence here does not grant a foreign page access.
    return False


def _remote_auth_override_enabled() -> bool:
    return os.getenv("ZHIGE_ALLOW_LOCAL_AUTH_REMOTE", "0").strip().lower() in _TRUE_VALUES


def _denial_reason(scope: dict[str, Any]) -> Optional[str]:
    if team_mode():
        return None

    headers = _header_map(scope)
    peer = (scope.get("client") or (None, None))[0]
    if not _remote_auth_override_enabled():
        if not _is_loopback_host(peer):
            return "remote_peer"
        forwarded = _forwarded_addresses(headers)
        if any(not _is_loopback_host(address) for address in forwarded):
            return "forwarded_client"

    method = str(scope.get("method") or "GET").upper()
    if scope.get("type") == "websocket" or method in _MUTATING_METHODS:
        if _cross_site_request(scope, headers):
            return "cross_site"
    return None


async def _send_http_denial(send: Any, reason: str) -> None:
    if reason == "cross_site":
        message = "已拒绝跨站写入：本机免登录模式只接受同源页面或本机命令行客户端"
        code = "local_auth_cross_site"
    else:
        message = (
            "本机免登录模式只允许回环地址访问；如需对外提供服务，请启用团队登录并配置 HTTPS 反向代理"
        )
        code = "local_auth_remote_blocked"
    body = json.dumps(
        {"error": code, "message": message, "reason": reason},
        ensure_ascii=False,
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class LocalAuthNetworkGuard:
    """Fail closed when zero-login identity is reachable beyond loopback."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        reason = _denial_reason(scope)
        if reason is None:
            await self.app(scope, receive, send)
            return

        peer = (scope.get("client") or ("unknown", 0))[0]
        logger.warning("本地免登录边界已拒绝请求 source=%s reason=%s", peer, reason)
        if scope.get("type") == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": reason})
            return
        await _send_http_denial(send, reason)


__all__ = ["LocalAuthNetworkGuard"]
