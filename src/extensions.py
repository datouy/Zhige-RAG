"""Runtime extension registries for LLM providers and source connectors."""
from __future__ import annotations

import importlib.metadata
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Tuple

from src.utils import get_logger


logger = get_logger("extensions")

LLM_ENTRYPOINT_GROUP = "zhige.llm_providers"
CONNECTOR_ENTRYPOINT_GROUP = "zhige.connectors"


@dataclass(frozen=True)
class ExtensionInfo:
    name: str
    source: str
    version: str = ""
    origin: str = ""

    def as_dict(self) -> Dict[str, str]:
        return {
            "name": self.name,
            "source": self.source,
            "version": self.version,
            "origin": self.origin,
        }


_LLM_FACTORIES: Dict[str, Callable[[Dict[str, Any]], Any]] = {}
_CONNECTOR_FACTORIES: Dict[str, Callable[..., Any]] = {}
_LLM_SOURCES: Dict[str, str] = {}
_CONNECTOR_SOURCES: Dict[str, str] = {}
_LLM_VERSIONS: Dict[str, str] = {}
_CONNECTOR_VERSIONS: Dict[str, str] = {}
_LLM_ORIGINS: Dict[str, str] = {}
_CONNECTOR_ORIGINS: Dict[str, str] = {}
_ENTRYPOINTS_LOADED = False
_LOCK = threading.RLock()


def _normalize_name(name: str) -> str:
    value = str(name or "").strip().lower()
    if not value or len(value) > 64 or not all(ch.isalnum() or ch in "_-" for ch in value):
        raise ValueError("扩展名称必须为 1-64 位字母、数字、下划线或连字符")
    return value


def _entry_points(group: str) -> Iterable[Any]:
    discovered = importlib.metadata.entry_points()
    if hasattr(discovered, "select"):
        return discovered.select(group=group)
    return discovered.get(group, ())  # type: ignore[union-attr]


def _load_entrypoints() -> None:
    global _ENTRYPOINTS_LOADED
    if _ENTRYPOINTS_LOADED:
        return
    with _LOCK:
        if _ENTRYPOINTS_LOADED:
            return
        for kind, group, target, sources, versions, origins in (
            ("llm", LLM_ENTRYPOINT_GROUP, _LLM_FACTORIES, _LLM_SOURCES, _LLM_VERSIONS, _LLM_ORIGINS),
            ("connector", CONNECTOR_ENTRYPOINT_GROUP, _CONNECTOR_FACTORIES, _CONNECTOR_SOURCES, _CONNECTOR_VERSIONS, _CONNECTOR_ORIGINS),
        ):
            try:
                entries = list(_entry_points(group))
            except Exception as exc:  # noqa: BLE001 - broken package metadata must not stop app startup
                logger.warning("读取 %s entry points 失败: %s", kind, exc)
                continue
            for entry in entries:
                try:
                    name = _normalize_name(entry.name)
                    if name in target:
                        logger.warning("扩展 %s:%s 与已注册项重名，保留先注册项", kind, name)
                        continue
                    factory = entry.load()
                    if not callable(factory):
                        raise TypeError("entry point 不是可调用工厂")
                    target[name] = factory
                    sources[name] = f"entrypoint:{group}"
                    versions[name] = str(
                        getattr(getattr(entry, "dist", None), "version", "") or "external"
                    )
                    origins[name] = str(getattr(entry, "value", "") or "")
                except Exception as exc:  # noqa: BLE001
                    logger.error("加载扩展 %s 失败: %s", getattr(entry, "name", "?"), exc)
        _ENTRYPOINTS_LOADED = True


def register_llm_provider(name: str, factory: Callable[[Dict[str, Any]], Any]) -> None:
    if not callable(factory):
        raise TypeError("LLM provider factory 必须可调用")
    normalized = _normalize_name(name)
    with _LOCK:
        _LLM_FACTORIES[normalized] = factory
        _LLM_SOURCES[normalized] = "runtime"
        _LLM_VERSIONS[normalized] = "built-in"
        _LLM_ORIGINS[normalized] = f"{factory.__module__}.{factory.__qualname__}"


def register_connector(name: str, factory: Callable[..., Any]) -> None:
    if not callable(factory):
        raise TypeError("Connector factory 必须可调用")
    normalized = _normalize_name(name)
    with _LOCK:
        _CONNECTOR_FACTORIES[normalized] = factory
        _CONNECTOR_SOURCES[normalized] = "runtime"
        _CONNECTOR_VERSIONS[normalized] = "built-in"
        _CONNECTOR_ORIGINS[normalized] = f"{factory.__module__}.{factory.__qualname__}"


def get_llm_provider(name: str) -> Callable[[Dict[str, Any]], Any] | None:
    _load_entrypoints()
    with _LOCK:
        return _LLM_FACTORIES.get(str(name or "").strip().lower())


def get_connector_factory(name: str) -> Callable[..., Any] | None:
    _load_entrypoints()
    with _LOCK:
        return _CONNECTOR_FACTORIES.get(str(name or "").strip().lower())


def list_llm_providers() -> Tuple[ExtensionInfo, ...]:
    _load_entrypoints()
    with _LOCK:
        return tuple(
            ExtensionInfo(
                name=name,
                source=_LLM_SOURCES.get(name, "runtime"),
                version=_LLM_VERSIONS.get(name, ""),
                origin=_LLM_ORIGINS.get(name, ""),
            )
            for name in sorted(_LLM_FACTORIES)
        )


def list_connector_types() -> Tuple[ExtensionInfo, ...]:
    _load_entrypoints()
    with _LOCK:
        return tuple(
            ExtensionInfo(
                name=name,
                source=_CONNECTOR_SOURCES.get(name, "runtime"),
                version=_CONNECTOR_VERSIONS.get(name, ""),
                origin=_CONNECTOR_ORIGINS.get(name, ""),
            )
            for name in sorted(_CONNECTOR_FACTORIES)
        )


def reset_extension_cache_for_tests() -> None:
    """Clear entry-point discovery while retaining explicitly registered plugins."""
    global _ENTRYPOINTS_LOADED
    with _LOCK:
        _ENTRYPOINTS_LOADED = False


__all__ = [
    "CONNECTOR_ENTRYPOINT_GROUP",
    "LLM_ENTRYPOINT_GROUP",
    "ExtensionInfo",
    "get_connector_factory",
    "get_llm_provider",
    "list_connector_types",
    "list_llm_providers",
    "register_connector",
    "register_llm_provider",
    "reset_extension_cache_for_tests",
]
