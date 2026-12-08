from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base
from src.extensions import ExtensionInfo
import src.plugin_market as marketplace
from src.connectors import service as connector_service


def _external(version: str = "1.0.0") -> ExtensionInfo:
    return ExtensionInfo(
        name="vendor-feed",
        source="entrypoint:zhige.connectors",
        version=version,
        origin="vendor_pkg.feed:factory",
    )


def _db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'plugins.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(marketplace, "SessionLocal", sessions)
    return sessions()


def test_external_plugin_requires_manifest_bound_approval(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    monkeypatch.setattr(marketplace, "list_connector_types", lambda: (_external(),))
    monkeypatch.setattr(marketplace, "list_llm_providers", lambda: ())

    catalog = marketplace.installed_plugins(db)
    plugin = next(item for item in catalog["plugins"] if item["name"] == "vendor-feed")
    assert plugin["status"] == "pending"
    assert plugin["manageable"] is True
    with pytest.raises(PermissionError, match="尚未.*批准"):
        marketplace.assert_extension_allowed("vendor-feed", "connector")

    approved = marketplace.decide_plugin(
        db,
        plugin_id=plugin["plugin_id"],
        checksum=plugin["manifest_checksum"],
        status="approved",
        admin_id="admin-1",
    )
    assert approved["status"] == "approved"
    marketplace.assert_extension_allowed("vendor-feed", "connector")

    monkeypatch.setattr(marketplace, "list_connector_types", lambda: (_external("2.0.0"),))
    with pytest.raises(PermissionError, match="尚未.*批准|清单已变化"):
        marketplace.assert_extension_allowed("vendor-feed", "connector")
    with pytest.raises(LookupError, match="校验和已变化"):
        marketplace.decide_plugin(
            db,
            plugin_id=plugin["plugin_id"],
            checksum=plugin["manifest_checksum"],
            status="approved",
            admin_id="admin-1",
        )
    db.close()


def test_builtin_plugins_are_visible_but_not_mutable(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    monkeypatch.setattr(marketplace, "list_connector_types", lambda: ())
    monkeypatch.setattr(marketplace, "list_llm_providers", lambda: ())
    catalog = marketplace.installed_plugins(db)
    qdrant = next(item for item in catalog["plugins"] if item["name"] == "qdrant")
    assert qdrant["status"] == "enabled"
    with pytest.raises(PermissionError, match="内置插件"):
        marketplace.decide_plugin(
            db,
            plugin_id=qdrant["plugin_id"],
            checksum=qdrant["manifest_checksum"],
            status="disabled",
            admin_id="admin-1",
        )
    db.close()


def test_connector_constructor_uses_runtime_approval_gate(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    monkeypatch.setattr(marketplace, "list_connector_types", lambda: (_external(),))
    monkeypatch.setattr(marketplace, "list_llm_providers", lambda: ())
    monkeypatch.setattr(connector_service, "get_connector_factory", lambda _: lambda cfg: cfg)
    with pytest.raises(PermissionError):
        connector_service.build_connector("vendor-feed", {"root": "/docs"})

    catalog = marketplace.installed_plugins(db)
    plugin = next(item for item in catalog["plugins"] if item["name"] == "vendor-feed")
    marketplace.decide_plugin(
        db,
        plugin_id=plugin["plugin_id"],
        checksum=plugin["manifest_checksum"],
        status="approved",
        admin_id="admin-1",
    )
    assert connector_service.build_connector("vendor-feed", {"root": "/docs"}) == {
        "root": "/docs"
    }
    db.close()
