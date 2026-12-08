"""Redis URL parsing shared by cache, quota and health probes.

``redis+sentinel://host1:26379,host2:26379,host3:26379/master-name``
selects the current master through Sentinel.  Plain ``redis://`` URLs keep the
existing behavior, including managed services that expose a stable endpoint.
"""
from __future__ import annotations

from typing import Any, Dict, Tuple
from urllib.parse import parse_qs


def is_sentinel_url(url: str) -> bool:
    return str(url or "").strip().lower().startswith("redis+sentinel://")


def sentinel_parts(url: str) -> Tuple[list[Tuple[str, int]], str, Dict[str, str]]:
    raw = str(url or "").strip()
    prefix = "redis+sentinel://"
    if not raw.lower().startswith(prefix):
        raise ValueError("不是 redis+sentinel URL")
    body = raw[len(prefix) :]
    authority, separator, tail = body.partition("/")
    if not separator or not tail:
        raise ValueError("Sentinel URL 必须包含 /<master-name>")
    service, _, query = tail.partition("?")
    service = service.strip()
    if not service:
        raise ValueError("Sentinel master-name 不能为空")
    hosts: list[Tuple[str, int]] = []
    for item in authority.split(","):
        host, colon, port = item.strip().rpartition(":")
        if not colon or not host:
            raise ValueError("Sentinel 地址必须为 host:port")
        hosts.append((host, int(port)))
    if not hosts:
        raise ValueError("至少需要一个 Sentinel 地址")
    params = {key: values[-1] for key, values in parse_qs(query).items() if values}
    return hosts, service, params


def create_redis_client(url: str, **options: Any) -> Any:
    """Build a normal or Sentinel-backed Redis client without leaking secrets."""
    if not is_sentinel_url(url):
        import redis

        return redis.Redis.from_url(url, **options)
    import redis

    hosts, service, params = sentinel_parts(url)
    password = params.get("password") or None
    username = params.get("username") or None
    sentinel_kwargs: Dict[str, Any] = {
        "socket_connect_timeout": options.get("socket_connect_timeout", 0.5),
        "socket_timeout": options.get("socket_timeout", 0.5),
    }
    if password:
        sentinel_kwargs["password"] = password
    if username:
        sentinel_kwargs["username"] = username
    master_options = dict(options)
    if params.get("db"):
        master_options["db"] = int(params["db"])
    sentinel = redis.sentinel.Sentinel(
        hosts,
        sentinel_kwargs=sentinel_kwargs,
        **sentinel_kwargs,
    )
    return sentinel.master_for(service, **master_options)


__all__ = ["create_redis_client", "is_sentinel_url", "sentinel_parts"]
