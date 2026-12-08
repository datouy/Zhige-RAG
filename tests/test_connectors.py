from __future__ import annotations

import base64
import sys
from types import SimpleNamespace

from src.connectors.base import ConnectorConfigError
from src.connectors.confluence import ConfluenceConnector
from src.connectors.feishu import FeishuConnector
from src.connectors.github import GitHubConnector
from src.connectors.s3 import S3Connector
from src.connectors.webdav import WebDAVConnector
from src.connectors.service import merge_redacted_config, redact_config


def test_github_connector_is_incremental(monkeypatch):
    head = {"sha": "head-1"}

    def fake_json(url, **_kwargs):
        if "git/ref/heads" in url:
            return {"object": head}
        if "git/trees" in url:
            return {
                "tree": [
                    {"type": "blob", "path": "docs/policy.md", "sha": "blob-1"},
                    {"type": "blob", "path": "logo.png", "sha": "blob-2"},
                ]
            }
        if "contents/docs/policy.md" in url:
            return {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(b"# Policy\n\nSeven days.").decode("ascii"),
            }
        raise AssertionError(url)

    monkeypatch.setattr("src.connectors.github.request_json", fake_json)
    connector = GitHubConnector({"repo": "acme/knowledge", "branch": "main"})

    first = connector.sync({})
    second = connector.sync(first.state)

    assert len(first.changed) == 1
    assert first.changed[0].source.startswith("github-policy-")
    assert first.changed[0].content == b"# Policy\n\nSeven days."
    assert second.changed == []
    assert second.deleted_sources == []


def test_confluence_connector_tracks_page_versions(monkeypatch):
    responses = [
        {
            "results": [
                {
                    "id": "42",
                    "title": "Travel Policy",
                    "version": {"number": 1, "when": "2026-01-01T00:00:00Z"},
                    "body": {"storage": {"value": "<p>Hotel limit is 450.</p>"}},
                }
            ]
        }
    ]
    monkeypatch.setattr(
        "src.connectors.confluence.request_json",
        lambda *_args, **_kwargs: responses.pop(0),
    )
    connector = ConfluenceConnector(
        {
            "base_url": "https://example.atlassian.net/wiki",
            "space": "DOCS",
            "bearer_token": "test-token",
        }
    )

    batch = connector.sync({})

    assert len(batch.changed) == 1
    assert batch.changed[0].source.startswith("confluence-Travel-Policy-")
    assert b"Hotel limit is 450" in batch.changed[0].content
    assert batch.state["files"]["42"]["version"] == "1"


def test_feishu_connector_reads_docx_nodes(monkeypatch):
    def fake_json(url, **_kwargs):
        if "tenant_access_token" in url:
            return {"code": 0, "tenant_access_token": "token"}
        if "/wiki/v2/spaces?" in url:
            return {"code": 0, "data": {"items": [{"space_id": "space-1"}], "has_more": False}}
        if "/nodes?" in url:
            return {
                "code": 0,
                "data": {
                    "items": [
                        {
                            "obj_token": "doc-1",
                            "obj_type": "docx",
                            "title": "Employee Handbook",
                            "obj_edit_time": "100",
                        }
                    ],
                    "has_more": False,
                },
            }
        if "raw_content" in url:
            return {"code": 0, "data": {"content": "Annual leave is 10 days."}}
        raise AssertionError(url)

    monkeypatch.setattr("src.connectors.feishu.request_json", fake_json)
    connector = FeishuConnector({"app_id": "app", "app_secret": "secret"})

    batch = connector.sync({})

    assert len(batch.changed) == 1
    assert batch.changed[0].source.startswith("feishu-Employee-Handbook-")
    assert "Annual leave is 10 days." in batch.changed[0].content.decode("utf-8")


def test_s3_connector_uses_etag_state(monkeypatch):
    objects = [
        {"Key": "policies/travel.md", "ETag": '"etag-1"'},
        {"Key": "policies/logo.png", "ETag": '"etag-2"'},
    ]

    class _Body:
        def read(self, _limit):
            return b"# Travel\n\nSeven days."

    class _Paginator:
        def paginate(self, **_kwargs):
            yield {"Contents": objects}

    class _Client:
        def get_paginator(self, name):
            assert name == "list_objects_v2"
            return _Paginator()

        def get_object(self, **_kwargs):
            return {"Body": _Body(), "LastModified": None}

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda *_a, **_k: _Client()))
    connector = S3Connector({"bucket": "docs", "prefix": "policies/", "max_files": 10})

    first = connector.sync({})
    second = connector.sync(first.state)

    assert len(first.changed) == 1
    assert first.changed[0].source.startswith("s3-travel-")
    assert second.changed == []


def test_connector_config_validation_and_redaction():
    try:
        GitHubConnector({"repo": "invalid"})
    except ConnectorConfigError:
        pass
    else:
        raise AssertionError("invalid repo must be rejected")

    assert redact_config(
        {"token": "secret", "nested": {"api_key": "hidden"}, "bucket": "docs"}
    ) == {"token": "***", "nested": {"api_key": "***"}, "bucket": "docs"}
    assert merge_redacted_config(
        {"token": "secret", "bucket": "old", "nested": {"api_key": "hidden"}},
        {"token": "***", "bucket": "new", "nested": {"api_key": "***"}},
    ) == {"token": "secret", "bucket": "new", "nested": {"api_key": "hidden"}}


def test_webdav_connector_recurses_and_skips_unchanged_files(monkeypatch):
    root = "https://files.example.com/dav/"
    folder = "https://files.example.com/dav/policies/"

    def listing(entries):
        return (
            '<d:multistatus xmlns:d="DAV:">'
            + "".join(entries)
            + "</d:multistatus>"
        ).encode()

    root_xml = listing(
        [
            '<d:response><d:href>/dav/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>',
            '<d:response><d:href>/dav/policies/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>',
        ]
    )
    folder_xml = listing(
        [
            '<d:response><d:href>/dav/policies/travel.md</d:href><d:propstat><d:prop>'
            '<d:displayname>Travel</d:displayname><d:getcontentlength>12</d:getcontentlength>'
            '<d:getetag>&quot;etag-1&quot;</d:getetag><d:resourcetype/></d:prop></d:propstat></d:response>',
            '<d:response><d:href>/dav/policies/logo.png</d:href><d:propstat><d:prop>'
            '<d:getcontentlength>10</d:getcontentlength><d:resourcetype/></d:prop></d:propstat></d:response>',
        ]
    )

    def fake_request(url, *, method="GET", **kwargs):
        if method == "PROPFIND" and url == root:
            return root_xml
        if method == "PROPFIND" and url == folder:
            return folder_xml
        if method == "GET" and url.endswith("travel.md"):
            return b"travel policy"
        raise AssertionError((url, method, kwargs))

    monkeypatch.setattr("src.connectors.webdav.request_bytes", fake_request)
    connector = WebDAVConnector(
        {
            "base_url": "https://files.example.com/dav",
            "username": "reader",
            "password": "secret",
            "max_files": 10,
        }
    )
    first = connector.sync({})
    second = connector.sync(first.state)

    assert len(first.changed) == 1
    assert first.changed[0].content == b"travel policy"
    assert first.changed[0].source.startswith("webdav-travel-")
    assert second.changed == []
