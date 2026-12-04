"""共享 HTTP 客户端工具 —— 供 LLM / Embedding 的 OpenAI 兼容后端复用。

为什么要单独抽出来
------------------
LLM 与 Embedding 的远程后端都需要同一套东西：

1. ``POST`` JSON 并解析响应；
2. 解析 SSE 流式响应（LLM 需要，Embedding 不需要但应预留）；
3. **本地/内网地址自动绕过系统代理** —— 这是真实踩过的坑：国内开发机常配置
   全局 ``HTTP_PROXY``，urllib 默认会把 ``localhost`` 请求也发给代理，导致
   Ollama 明明在运行却永远连不上（表现为 502 Bad Gateway）；
4. 把 HTTP 错误翻译成**可操作的排查提示**（401/404/429/超时各有不同建议）。

放在一处实现，避免两个 provider 各写一套后逐渐漂移。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, Generator, Optional
from urllib.parse import urlparse


class RemoteServiceError(RuntimeError):
    """远程服务调用失败。消息中会附带可操作的排查提示。"""


# ----------------------------------------------------------------------
#  代理
# ----------------------------------------------------------------------
def is_local_endpoint(url: str) -> bool:
    """判断 URL 是否指向本机 / 内网地址。

    本地与私网地址必须显式清空代理，否则配了全局 ``HTTP_PROXY`` 的机器
    永远连不上本地服务。
    """
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    if host.startswith("192.168.") or host.startswith("10."):
        return True
    if host.startswith("172."):  # 私网段 172.16.0.0/12
        try:
            return 16 <= int(host.split(".")[1]) <= 31
        except (IndexError, ValueError):
            return False
    return host.endswith(".local") or host.endswith(".internal")


_NO_PROXY_OPENER: Optional[urllib.request.OpenerDirector] = None
_DEFAULT_OPENER: Optional[urllib.request.OpenerDirector] = None

# P0-3：本地端点长连接池（Ollama / 本地 vLLM）。
# urllib 每次 open() 都是短连接，高并发下 TLS/TCP 重建占大头。
# 这里对 is_local_endpoint(url)==True 的目标复用 http.client 连接，
# 非本地仍走 urllib（代理逻辑复杂，保持原行为）。
import http.client as _http_client
import threading as _threading

_POOLED_CONNS: Dict[str, list] = {}
_POOL_LOCK = _threading.Lock()
_POOL_MAX_PER_HOST = 8

# 响应体/SSE 行大小上限与异步连接池上限，统一在此处配置。
_MAX_RESPONSE_BYTES = int(os.getenv("HTTP_MAX_RESPONSE_BYTES", str(50 * 1024 * 1024)))
_MAX_SSE_LINE_BYTES = int(os.getenv("HTTP_MAX_SSE_LINE_BYTES", str(1024 * 1024)))
_ASYNC_MAX_CONNECTIONS = int(os.getenv("HTTP_ASYNC_MAX_CONNECTIONS", "100"))
_ASYNC_MAX_KEEPALIVE = int(os.getenv("HTTP_ASYNC_MAX_KEEPALIVE", "20"))


def _read_bounded(resp, label: str, url: str) -> bytes:
    """读取响应体并施加字节上限，防止无界 ``read()`` 打爆内存。"""
    data = resp.read(_MAX_RESPONSE_BYTES + 1)
    if len(data) > _MAX_RESPONSE_BYTES:
        raise RemoteServiceError(
            f"{label} 响应体超过上限 {_MAX_RESPONSE_BYTES} 字节 [url={url}]"
        )
    return data


_async_clients: Dict[bool, Any] = {}
_async_clients_lock = _threading.Lock()


def _get_async_client(trust_env: bool):
    """按代理策略复用 ``httpx.AsyncClient``，避免每个请求重建连接池。"""
    key = bool(trust_env)
    with _async_clients_lock:
        client = _async_clients.get(key)
        if client is None:
            import httpx

            client = httpx.AsyncClient(
                trust_env=key,
                limits=httpx.Limits(
                    max_connections=_ASYNC_MAX_CONNECTIONS,
                    max_keepalive_connections=_ASYNC_MAX_KEEPALIVE,
                ),
            )
            _async_clients[key] = client
        return client


def _pool_key(url: str) -> Optional[str]:
    try:
        p = urlparse(url)
        if not p.hostname:
            return None
        scheme = (p.scheme or "http").lower()
        port = p.port or (443 if scheme == "https" else 80)
        return f"{scheme}://{p.hostname}:{port}"
    except Exception:
        return None


def _take_pooled_conn(key: str, url: str):
    with _POOL_LOCK:
        lst = _POOLED_CONNS.get(key) or []
        while lst:
            conn = lst.pop()
            try:
                # 快速检查连接是否还活着（sock 存在且未关闭）
                sock = getattr(conn, "sock", None)
                if sock is None:
                    continue
                return conn
            except Exception:
                continue
    p = urlparse(url)
    scheme = (p.scheme or "http").lower()
    host = p.hostname or "localhost"
    port = p.port or (443 if scheme == "https" else 80)
    if scheme == "https":
        return _http_client.HTTPSConnection(host, port, timeout=30)
    return _http_client.HTTPConnection(host, port, timeout=30)


def _return_pooled_conn(key: str, conn) -> None:
    try:
        with _POOL_LOCK:
            lst = _POOLED_CONNS.setdefault(key, [])
            if len(lst) < _POOL_MAX_PER_HOST:
                lst.append(conn)
                return
    except Exception:
        pass
    try:
        conn.close()
    except Exception:
        pass


def _pooled_post(url: str, payload_bytes: bytes, headers: Dict[str, str], timeout: float):
    """本地端点走长连接池 POST，返回 (status, reason, body_bytes)。失败抛 URLError。"""
    key = _pool_key(url)
    if not key:
        raise urllib.error.URLError("bad url for pool")
    conn = _take_pooled_conn(key, url)
    p = urlparse(url)
    path = p.path or "/"
    if p.query:
        path += "?" + p.query
    try:
        conn.timeout = timeout
        conn.request("POST", path, body=payload_bytes, headers=headers)
        resp = conn.getresponse()
        status, reason = resp.status, resp.reason
        body = _read_bounded(resp, "本地服务", url)
        # 仅 2xx 复用连接，其余关闭防脏状态
        if 200 <= status < 300:
            _return_pooled_conn(key, conn)
        else:
            try:
                conn.close()
            except Exception:
                pass
        return status, reason, body, dict(resp.getheaders() or [])
    except Exception as exc:
        try:
            conn.close()
        except Exception:
            pass
        raise urllib.error.URLError(str(getattr(exc, "reason", exc))) from exc


def opener_for(url: str) -> urllib.request.OpenerDirector:
    """按目标地址返回 HTTP opener（本地地址禁用代理）。opener 可复用。"""
    global _NO_PROXY_OPENER, _DEFAULT_OPENER
    if is_local_endpoint(url):
        if _NO_PROXY_OPENER is None:
            _NO_PROXY_OPENER = urllib.request.build_opener(
                urllib.request.ProxyHandler({})
            )
        return _NO_PROXY_OPENER
    if _DEFAULT_OPENER is None:
        _DEFAULT_OPENER = urllib.request.build_opener()
    return _DEFAULT_OPENER


# ----------------------------------------------------------------------
#  请求构造
# ----------------------------------------------------------------------
def build_headers(api_key: str = "", extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra:
        headers.update(extra)
    return headers


def make_request(
    url: str, payload: Dict[str, Any], headers: Dict[str, str]
) -> urllib.request.Request:
    return urllib.request.Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )


# ----------------------------------------------------------------------
#  错误翻译
# ----------------------------------------------------------------------
_HTTP_HINTS = {
    401: "鉴权失败：请检查 api_key 是否正确或已过期。",
    403: "无权限：该 Key 可能未开通此模型。",
    404: "路径不存在：base_url 是否正确？（需包含 /v1 这类前缀）",
    422: "请求参数被拒绝：请检查模型名是否受支持。",
    429: "触发限流或余额不足：请稍后重试或检查配额。",
}


def describe_http_error(
    exc: urllib.error.HTTPError,
    *,
    label: str,
    url: str,
    model: str = "",
) -> str:
    detail = ""
    try:
        detail = exc.read(_MAX_RESPONSE_BYTES).decode("utf-8", errors="ignore")[:300]
    except Exception:  # noqa: BLE001 - 读错误体失败不应掩盖原始错误
        pass

    hint = _HTTP_HINTS.get(exc.code)
    if hint is None:
        if exc.code in (502, 503, 504) and is_local_endpoint(url):
            hint = (
                "本地服务不可达。若本机配置了 HTTP_PROXY/HTTPS_PROXY，"
                "请将本地地址加入 NO_PROXY，并确认服务已启动。"
            )
        else:
            hint = "请检查 base_url、模型名与账号状态。"

    return (
        f"{label} 返回 HTTP {exc.code} {exc.reason}。{hint} "
        f"[url={url}, model={model}] 响应：{detail}"
    )


def describe_url_error(
    exc: urllib.error.URLError,
    *,
    label: str,
    base_url: str,
    model: str = "",
) -> str:
    reason = getattr(exc, "reason", exc)
    if label == "ollama":
        return (
            f"无法连接 Ollama（{base_url}）：{reason}。"
            f"请确认 ① Ollama 已启动（`ollama serve`）；"
            f"② 已拉取模型（`ollama pull {model}`）；"
            f"③ 若在容器内运行，base_url 不能写 localhost，应指向宿主机。"
        )
    return (
        f"无法连接服务（{base_url}）：{reason}。"
        f"请检查网络、base_url 拼写与代理设置。"
    )


# ----------------------------------------------------------------------
#  请求执行
# ----------------------------------------------------------------------
def post_json(
    url: str,
    payload: Dict[str, Any],
    *,
    headers: Dict[str, str],
    timeout: float,
    label: str,
    model: str = "",
) -> Dict[str, Any]:
    """POST 并返回解析后的 JSON 对象（本地端点走长连接池）。"""
    raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    # 本地/内网：走长连接池，避免每次重建 TCP（TTFT -30% 起）
    if is_local_endpoint(url):
        try:
            status, reason, body, _ = _pooled_post(url, raw_bytes, headers, timeout)
        except urllib.error.URLError as exc:
            raise RemoteServiceError(
                describe_url_error(exc, label=label, base_url=url, model=model)
            ) from exc
        if status == 401:
            raise RemoteServiceError(f"{label} 鉴权失败：请检查 api_key [url={url}, model={model}]")
        if status == 404:
            raise RemoteServiceError(f"{label} 路径不存在：base_url 是否正确？ [url={url}, model={model}]")
        if status == 429:
            raise RemoteServiceError(f"{label} 触发限流或余额不足 [url={url}, model={model}]")
        if not (200 <= status < 300):
            hint = ""
            if status in (502, 503, 504):
                hint = "本地服务不可达。若配了 HTTP_PROXY 请将本地地址加入 NO_PROXY。"
            raise RemoteServiceError(
                f"{label} 返回 HTTP {status} {reason}。{hint} [url={url}, model={model}]"
            )
        raw = body.decode("utf-8", errors="ignore")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RemoteServiceError(f"{label} 返回了非 JSON 内容：{raw[:200]}") from exc
        if not isinstance(data, dict):
            raise RemoteServiceError(f"{label} 返回体不是对象：{raw[:200]}")
        return data
    request = make_request(url, payload, headers)
    try:
        with opener_for(url).open(request, timeout=timeout) as response:
            raw = _read_bounded(response, label, url).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as exc:
        raise RemoteServiceError(
            describe_http_error(exc, label=label, url=url, model=model)
        ) from exc
    except urllib.error.URLError as exc:
        raise RemoteServiceError(
            describe_url_error(exc, label=label, base_url=url, model=model)
        ) from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RemoteServiceError(f"{label} 返回了非 JSON 内容：{raw[:200]}") from exc
    if not isinstance(data, dict):
        raise RemoteServiceError(f"{label} 返回体不是对象：{raw[:200]}")
    return data


def post_sse(
    url: str,
    payload: Dict[str, Any],
    *,
    headers: Dict[str, str],
    timeout: float,
    label: str,
    model: str = "",
) -> Generator[Dict[str, Any], None, None]:
    """POST 并按 SSE 逐条产出解析后的 JSON 分片。

    会忽略注释行（``: keep-alive``）与空行，遇 ``data: [DONE]`` 结束。
    """
    request = make_request(url, payload, headers)
    try:
        response = opener_for(url).open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise RemoteServiceError(
            describe_http_error(exc, label=label, url=url, model=model)
        ) from exc
    except urllib.error.URLError as exc:
        raise RemoteServiceError(
            describe_url_error(exc, label=label, base_url=url, model=model)
        ) from exc

    with response:
        for raw_line in response:
            if len(raw_line) > _MAX_SSE_LINE_BYTES:
                continue
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if not line or not line.startswith("data:"):
                continue
            body = line[len("data:"):].strip()
            if body == "[DONE]":
                return
            try:
                obj = json.loads(body)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield obj


# ----------------------------------------------------------------------
#  可选异步后端（httpx）
# ----------------------------------------------------------------------
def _httpx_import_error() -> RemoteServiceError:
    return RemoteServiceError(
        "异步 HTTP 后端需要安装 httpx：pip install -r requirements-optional.txt"
    )


def _async_trust_env(url: str) -> bool:
    """异步后端同样要绕过本地/内网代理（与同步 ``opener_for`` 对齐）。"""
    return not is_local_endpoint(url)


async def async_post_json(
    url: str,
    payload: Dict[str, Any],
    *,
    headers: Dict[str, str],
    timeout: float,
    label: str,
    model: str = "",
) -> Dict[str, Any]:
    """异步 POST 并返回解析后的 JSON 对象（``httpx.AsyncClient``）。

    语义与 :func:`post_json` 一致，只是运行在事件循环里，不阻塞线程；
    用于多 worker / 高并发下给远程 LLM 与 Embedding 提供真正的非阻塞 I/O。
    未安装 ``httpx`` 时抛出带可操作提示的 :class:`RemoteServiceError`。
    """
    try:
        import httpx
    except ImportError as exc:
        raise _httpx_import_error() from exc

    client = _get_async_client(_async_trust_env(url))
    try:
        async with client.stream(
            "POST", url, json=payload, headers=headers, timeout=timeout
        ) as resp:
            if resp.status_code == 401:
                raise RemoteServiceError(f"{label} 鉴权失败：请检查 api_key [url={url}, model={model}]")
            if resp.status_code == 404:
                raise RemoteServiceError(f"{label} 路径不存在：base_url 是否正确？ [url={url}, model={model}]")
            if resp.status_code == 429:
                raise RemoteServiceError(f"{label} 触发限流或余额不足 [url={url}, model={model}]")
            if not (200 <= resp.status_code < 300):
                raise RemoteServiceError(
                    f"{label} 返回 HTTP {resp.status_code}。请检查 base_url、模型名与账号状态。[url={url}, model={model}]"
                )
            declared = resp.headers.get("content-length", "").strip()
            if declared.isdigit() and int(declared) > _MAX_RESPONSE_BYTES:
                raise RemoteServiceError(
                    f"{label} 响应体超过上限 {_MAX_RESPONSE_BYTES} 字节 [url={url}, model={model}]"
                )
            chunks = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > _MAX_RESPONSE_BYTES:
                    raise RemoteServiceError(
                        f"{label} 响应体超过上限 {_MAX_RESPONSE_BYTES} 字节 [url={url}, model={model}]"
                    )
                chunks.append(chunk)
            raw_bytes = b"".join(chunks)
        raw = raw_bytes.decode("utf-8", errors="ignore")
    except RemoteServiceError:
        raise
    except httpx.HTTPError as exc:
        raise RemoteServiceError(
            describe_url_error(exc, label=label, base_url=url, model=model)
        ) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RemoteServiceError(f"{label} 返回了非 JSON 内容：{raw[:200]}") from exc
    if not isinstance(data, dict):
        raise RemoteServiceError(f"{label} 返回体不是对象：{raw[:200]}")
    return data


async def async_post_sse(
    url: str,
    payload: Dict[str, Any],
    *,
    headers: Dict[str, str],
    timeout: float,
    label: str,
    model: str = "",
):
    """异步 POST 并按 SSE 逐条产出解析后的 JSON 分片（``httpx`` 流式）。

    语义与 :func:`post_sse` 一致：忽略注释行/空行，遇 ``data: [DONE]`` 结束。
    """
    try:
        import httpx
    except ImportError as exc:
        raise _httpx_import_error() from exc

    client = _get_async_client(_async_trust_env(url))
    try:
        async with client.stream("POST", url, json=payload, headers=headers, timeout=timeout) as resp:
            if resp.status_code == 401:
                raise RemoteServiceError(f"{label} 鉴权失败：请检查 api_key [url={url}, model={model}]")
            if resp.status_code == 404:
                raise RemoteServiceError(f"{label} 路径不存在：base_url 是否正确？ [url={url}, model={model}]")
            if resp.status_code == 429:
                raise RemoteServiceError(f"{label} 触发限流或余额不足 [url={url}, model={model}]")
            if not (200 <= resp.status_code < 300):
                raise RemoteServiceError(
                    f"{label} 返回 HTTP {resp.status_code}。请检查 base_url、模型名与账号状态。[url={url}, model={model}]"
                )
            async for raw_line in resp.aiter_lines():
                if len(raw_line) > _MAX_SSE_LINE_BYTES:
                    continue
                line = raw_line.strip()
                if not line or not line.startswith("data:"):
                    continue
                body = line[len("data:"):].strip()
                if body == "[DONE]":
                    return
                try:
                    obj = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    yield obj
    except RemoteServiceError:
        raise
    except httpx.HTTPError as exc:
        raise RemoteServiceError(
            describe_url_error(exc, label=label, base_url=url, model=model)
        ) from exc


async def close_async_http_clients() -> None:
    """Close shared async HTTP clients during application shutdown."""
    with _async_clients_lock:
        clients = list(_async_clients.values())
        _async_clients.clear()
    for client in clients:
        await client.aclose()


def close_sync_http_clients() -> None:
    """Close pooled synchronous local-backend connections."""
    with _POOL_LOCK:
        connections = [
            connection
            for values in _POOLED_CONNS.values()
            for connection in values
        ]
        _POOLED_CONNS.clear()
    for connection in connections:
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass


__all__ = [
    "RemoteServiceError",
    "build_headers",
    "describe_http_error",
    "describe_url_error",
    "is_local_endpoint",
    "make_request",
    "opener_for",
    "post_json",
    "post_sse",
    "async_post_json",
    "async_post_sse",
    "close_async_http_clients",
    "close_sync_http_clients",
]
