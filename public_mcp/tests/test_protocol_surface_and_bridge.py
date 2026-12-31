"""Tests for MCP resources, prompts, discovery fast-paths, REST/OpenAPI bridge, and handler hardening."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError

from public_mcp import bridge, build, contact, education, prompts, registry, resources
from public_mcp import handler as handler_module
from public_mcp.content import Corpus, InvalidRequest
from public_mcp.handler import handler
from public_mcp.models import Strict, SuccessResult
from public_mcp.server import PublicServer
from public_mcp.tests.test_public_mcp import corpus, event, fixture

ENABLED_ENV = {
    "PUBLIC_MCP_ENABLED": "true",
    "HOST_ALLOWED": "mcp.caskeycoding.com",
}

FORBIDDEN_DISCOVERY_MODULES = (
    "mangum",
    "mcp",
    "pydantic",
    "public_mcp.server",
    "public_mcp.content",
    "public_mcp.contact",
    "public_mcp.registry",
    "public_mcp.models",
    "public_mcp.bridge",
)


def http_event(
    path: str,
    *,
    method: str = "GET",
    body: object = "",
    query: str = "",
    **extra_headers: str,
) -> dict:
    headers = {"host": "mcp.caskeycoding.com", **extra_headers}
    if method == "POST" and "content-type" not in {k.lower() for k in headers}:
        headers["content-type"] = "application/json"
    return {
        "version": "2.0",
        "routeKey": f"{method} {path}",
        "rawPath": path,
        "rawQueryString": query,
        "headers": headers,
        "requestContext": {
            "http": {
                "method": method,
                "path": path,
                "sourceIp": "192.0.2.7",
                "protocol": "HTTP/1.1",
            },
            "stage": "$default",
        },
        "body": body if isinstance(body, str) else json.dumps(body),
        "isBase64Encoded": False,
    }


def _nested_dict(depth: int) -> dict:
    node: dict = {}
    for _ in range(depth - 1):
        node = {"a": node}
    return node


def _capture_metrics(fn):
    stream = io.StringIO()
    sink = logging.StreamHandler(stream)
    metrics_logger = logging.getLogger("public_mcp.metrics")
    metrics_logger.addHandler(sink)
    try:
        result = fn()
    finally:
        metrics_logger.removeHandler(sink)
    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    return result, [json.loads(line) for line in lines], stream.getvalue()


# ---------------------------------------------------------------------------
# 1. Shared registry & resource extension hooks
# ---------------------------------------------------------------------------


class _ExtInput(Strict):
    key: str


class _ExtData(Strict):
    key: str
    value: str


class _ExtResult(SuccessResult[_ExtData]):
    pass


def test_register_tool_module_integrates_with_server_and_bridge_without_editing_them():
    def _execute(name, args, tool_version):
        return {
            "schema_version": "1.0.0",
            "tool_version": tool_version,
            "dataset_id": None,
            "as_of": None,
            "as_of_reason": "Static extension fixture",
            "retrieved_at": "2026-12-27T00:00:00+00:00",
            "snapshot_at": "2026-12-27T00:00:00+00:00",
            "coverage": {"basis": "extension fixture"},
            "status": "ok",
            "sources": [],
            "units": "published_text",
            "methodology_url": None,
            "methodology_url_reason": "Not applicable",
            "limitations": ["Fixture only"],
            "pagination": {"next_cursor": None, "truncated": False, "count": 1},
            "data": {"key": args.key, "value": f"echo:{args.key}"},
        }

    ext_module = SimpleNamespace(
        SNAPSHOT_AT="2026-12-27T00:00:00+00:00",
        TITLES={"ext_demo_lookup": "Extension Demo Lookup"},
        ANNOTATIONS={
            "ext_demo_lookup": {
                "read_only_hint": True,
                "destructive_hint": False,
                "idempotent_hint": True,
                "open_world_hint": False,
            }
        },
        TOOLS={
            "ext_demo_lookup": (
                _ExtInput,
                "Read-only extension lookup fixture.",
                {"key": "alpha"},
                _ExtResult,
            )
        },
        execute=_execute,
    )

    try:
        registered = registry.register_tool_module(
            ext_module, wave="next", release_state="released"
        )
        assert registered == ["ext_demo_lookup"]
        assert ext_module in registry.TOOL_MODULES
        assert "ext_demo_lookup" in registry.REGISTRY

        server = PublicServer(None)
        tools = {t.name for t in asyncio.run(server.list_tools())}
        assert "ext_demo_lookup" in tools
        call_res = asyncio.run(server.call_tool("ext_demo_lookup", {"key": "alpha"}))
        assert call_res.is_error is False
        assert call_res.structured_content["data"] == {
            "key": "alpha",
            "value": "echo:alpha",
        }

        doc = bridge.openapi_document()
        assert "/tools/ext_demo_lookup" in doc["paths"]
        with (
            patch.dict(os.environ, ENABLED_ENV, clear=False),
            patch("public_mcp.handler.admit", return_value=True),
        ):
            http_res = handler(
                http_event(
                    "/tools/ext_demo_lookup",
                    method="POST",
                    body={"key": "beta"},
                ),
                {},
            )
        assert http_res["statusCode"] == 200
        assert json.loads(http_res["body"])["data"] == {
            "key": "beta",
            "value": "echo:beta",
        }
    finally:
        registry.REGISTRY.pop("ext_demo_lookup", None)
        registry.TOOL_TITLES.pop("ext_demo_lookup", None)
        registry.TOOL_ANNOTATIONS.pop("ext_demo_lookup", None)
        registry.INVENTORY.pop("ext_demo_lookup", None)
        if ext_module in registry.TOOL_MODULES:
            registry.TOOL_MODULES.remove(ext_module)


def test_register_tool_module_rejects_all_14_released_collisions_and_rolls_back_atomically():
    baseline_hash = registry.catalog_hash()
    baseline_registry = dict(registry.REGISTRY)
    baseline_titles = dict(registry.TOOL_TITLES)
    baseline_annotations = dict(registry.TOOL_ANNOTATIONS)
    baseline_inventory = dict(registry.INVENTORY)
    baseline_modules = list(registry.TOOL_MODULES)
    baseline_unreleased_modules = list(registry.UNRELEASED_TOOL_MODULES)
    baseline_unreleased_names = registry.IMPLEMENTED_UNRELEASED

    def _shadow_execute(name, args, tool_version="1.4.1"):
        raise AssertionError("shadow module must never execute")

    # Attempt to shadow every single released v1.4.1 tool name (in both release states).
    for released_name in tuple(baseline_registry):
        for state in ("released", "unreleased"):
            shadow_mod = SimpleNamespace(
                TITLES={released_name: f"Shadow {released_name}"},
                ANNOTATIONS={
                    released_name: {
                        "read_only_hint": True,
                        "destructive_hint": False,
                        "idempotent_hint": True,
                        "open_world_hint": False,
                    }
                },
                TOOLS={
                    released_name: (
                        _ExtInput,
                        f"Shadow description for {released_name}.",
                        {"key": "shadow"},
                        _ExtResult,
                    )
                },
                execute=_shadow_execute,
            )
            with pytest.raises(ValueError, match="collision"):
                registry.register_tool_module(shadow_mod, release_state=state)

    # Multi-tool atomic rollback: entry 1 is brand new, entry 2 collides with released tool.
    atomic_mod = SimpleNamespace(
        TITLES={
            "brand_new_atomic_tool": "Brand New Atomic Tool",
            "list_public_artifacts": "Shadow List",
        },
        ANNOTATIONS={
            "brand_new_atomic_tool": {
                "read_only_hint": True,
                "destructive_hint": False,
                "idempotent_hint": True,
                "open_world_hint": False,
            },
            "list_public_artifacts": {
                "read_only_hint": True,
                "destructive_hint": False,
                "idempotent_hint": True,
                "open_world_hint": False,
            },
        },
        TOOLS={
            "brand_new_atomic_tool": (
                _ExtInput,
                "First entry before colliding second entry.",
                {"key": "a"},
                _ExtResult,
            ),
            "list_public_artifacts": (
                _ExtInput,
                "Second entry collides with released tool.",
                {"key": "b"},
                _ExtResult,
            ),
        },
        execute=_shadow_execute,
    )
    with pytest.raises(ValueError, match="collision"):
        registry.register_tool_module(atomic_mod, release_state="released")

    # Multi-tool atomic rollback on bad annotation key in entry 2.
    bad_ann_mod = SimpleNamespace(
        TITLES={"brand_new_ok_tool": "OK", "brand_new_bad_ann_tool": "Bad"},
        ANNOTATIONS={
            "brand_new_bad_ann_tool": {"unknown_hint": True},
        },
        TOOLS={
            "brand_new_ok_tool": (
                _ExtInput,
                "First ok entry.",
                {"key": "a"},
                _ExtResult,
            ),
            "brand_new_bad_ann_tool": (
                _ExtInput,
                "Second bad annotation entry.",
                {"key": "b"},
                _ExtResult,
            ),
        },
        execute=_shadow_execute,
    )
    with pytest.raises(ValueError, match="unknown annotation"):
        registry.register_tool_module(bad_ann_mod, release_state="released")

    # Collision with IMPLEMENTED_UNRELEASED (Atlas) is also rejected.
    atlas_collide_mod = SimpleNamespace(
        TOOLS={
            "list_atlas_series": (
                _ExtInput,
                "Collides with unreleased atlas.",
                {"key": "x"},
                _ExtResult,
            )
        },
        execute=_shadow_execute,
    )
    with pytest.raises(ValueError, match="collision"):
        registry.register_tool_module(atlas_collide_mod, release_state="unreleased")

    assert registry.catalog_hash() == baseline_hash
    assert registry.REGISTRY == baseline_registry
    assert registry.TOOL_TITLES == baseline_titles
    assert registry.TOOL_ANNOTATIONS == baseline_annotations
    assert registry.INVENTORY == baseline_inventory
    assert registry.TOOL_MODULES == baseline_modules
    assert registry.UNRELEASED_TOOL_MODULES == baseline_unreleased_modules
    assert registry.IMPLEMENTED_UNRELEASED == baseline_unreleased_names
    assert "brand_new_atomic_tool" not in registry.REGISTRY
    assert "brand_new_atomic_tool" not in registry.INVENTORY
    assert "brand_new_ok_tool" not in registry.REGISTRY


def test_k31_catalog_module_unreleased_default_and_released_end_to_end():
    baseline_hash = registry.catalog_hash()
    baseline_unreleased_names = registry.IMPLEMENTED_UNRELEASED
    tool_name = "get_lab_proof_fixture"

    def _k31_execute(name, args, tool_version="1.4.1", *, corpus=None):
        if args.key == "missing":
            raise InvalidRequest("unknown proof")
        return {
            "schema_version": "1.0.0",
            "tool_version": tool_version,
            "dataset_id": None,
            "as_of": None,
            "as_of_reason": "Static lab proof fixture",
            "retrieved_at": "2026-12-27T00:00:00+00:00",
            "snapshot_at": "2026-12-27T00:00:00+00:00",
            "coverage": {"basis": "pinned lab proofs fixture"},
            "status": "ok",
            "sources": [],
            "units": "published_text",
            "methodology_url": None,
            "methodology_url_reason": "Not applicable",
            "limitations": ["Fixture only"],
            "pagination": {"next_cursor": None, "truncated": False, "count": 1},
            "data": {"key": args.key, "value": f"proof:{args.key}"},
        }

    k31_mod = SimpleNamespace(
        SNAPSHOT_AT="2026-12-27T00:00:00+00:00",
        TITLES={tool_name: "Get Lab Proof Fixture"},
        ANNOTATIONS={
            tool_name: {
                "read_only_hint": True,
                "destructive_hint": False,
                "idempotent_hint": True,
                "open_world_hint": False,
            }
        },
        TOOLS={
            tool_name: (
                _ExtInput,
                "Read-only lab proof catalog fixture.",
                {"key": "six-rounds"},
                _ExtResult,
            )
        },
        execute=_k31_execute,
    )

    # Phase 1: default release_state="unreleased" (fail-closed).
    try:
        reg_unreleased = registry.register_tool_module(k31_mod, wave="next")
        assert reg_unreleased == [tool_name]
        assert k31_mod in registry.UNRELEASED_TOOL_MODULES
        assert k31_mod not in registry.TOOL_MODULES
        assert tool_name in registry.IMPLEMENTED_UNRELEASED
        assert tool_name not in registry.REGISTRY
        assert registry.INVENTORY[tool_name]["release_state"] == "unreleased"
        assert registry.catalog_hash() == baseline_hash
        assert f"/tools/{tool_name}" not in bridge.openapi_document()["paths"]

        server = PublicServer(None)
        listed_names = {t.name for t in asyncio.run(server.list_tools())}
        assert tool_name not in listed_names

        with (
            patch.dict(os.environ, ENABLED_ENV, clear=False),
            patch("public_mcp.handler.admit") as admit_mock,
        ):
            unreleased_http = handler(
                http_event(
                    f"/tools/{tool_name}", method="POST", body={"key": "six-rounds"}
                ),
                {},
            )
        assert unreleased_http["statusCode"] == 404
        admit_mock.assert_not_called()
    finally:
        registry.IMPLEMENTED_UNRELEASED = baseline_unreleased_names
        registry.INVENTORY.pop(tool_name, None)
        if k31_mod in registry.UNRELEASED_TOOL_MODULES:
            registry.UNRELEASED_TOOL_MODULES.remove(k31_mod)

    # Phase 2: explicit release_state="released" works end-to-end through mcp.Client + REST + OpenAPI.
    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = self.rfile.read(
                int(self.headers.get("Content-Length", "0"))
            ).decode()
            req = event(payload, **{k.lower(): v for k, v in self.headers.items()})
            req["headers"]["host"] = "mcp.caskeycoding.com"
            res = handler(req, {})
            self.send_response(res["statusCode"])
            for key, value in res.get("headers", {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(res.get("body", "").encode())

    http_srv = HTTPServer(("127.0.0.1", 0), Bridge)
    worker = threading.Thread(target=http_srv.serve_forever, daemon=True)
    worker.start()

    try:
        reg_released = registry.register_tool_module(
            k31_mod, wave="next", release_state="released"
        )
        assert reg_released == [tool_name]
        assert f"/tools/{tool_name}" in bridge.openapi_document()["paths"]

        with (
            patch.dict(os.environ, ENABLED_ENV, clear=False),
            patch("public_mcp.handler.admit", return_value=True),
        ):
            ok_rest = handler(
                http_event(
                    f"/tools/{tool_name}", method="POST", body={"key": "six-rounds"}
                ),
                {},
            )
            assert ok_rest["statusCode"] == 200
            assert json.loads(ok_rest["body"])["data"] == {
                "key": "six-rounds",
                "value": "proof:six-rounds",
            }

            bad_rest = handler(
                http_event(
                    f"/tools/{tool_name}", method="POST", body={"key": "missing"}
                ),
                {},
            )
            assert bad_rest["statusCode"] == 400
            assert json.loads(bad_rest["body"]) == {"message": "Invalid request"}

            async def check_mcp():
                async with Client(
                    f"http://127.0.0.1:{http_srv.server_port}/mcp", mode="auto"
                ) as client:
                    tools = {t.name for t in (await client.list_tools()).tools}
                    assert tool_name in tools
                    ok_call = await client.call_tool(tool_name, {"key": "six-rounds"})
                    assert ok_call.is_error is False
                    assert ok_call.structured_content["data"] == {
                        "key": "six-rounds",
                        "value": "proof:six-rounds",
                    }
                    bad_call = await client.call_tool(tool_name, {"key": "missing"})
                    assert bad_call.is_error is True
                    assert bad_call.structured_content["status"] == "failed"

            asyncio.run(check_mcp())
    finally:
        http_srv.shutdown()
        http_srv.server_close()
        worker.join()
        registry.REGISTRY.pop(tool_name, None)
        registry.TOOL_TITLES.pop(tool_name, None)
        registry.TOOL_ANNOTATIONS.pop(tool_name, None)
        registry.INVENTORY.pop(tool_name, None)
        if k31_mod in registry.TOOL_MODULES:
            registry.TOOL_MODULES.remove(k31_mod)

    assert registry.catalog_hash() == baseline_hash


def test_register_resource_provider_hook_and_template_clamping():
    class _Provider:
        def list_resources(self):
            return [
                {
                    "uri": "caskeycoding://lab/summary",
                    "name": "lab_summary",
                    "title": "Lab Proofs Summary",
                    "description": "Read-only lab proof summary.",
                    "mime_type": "application/json",
                }
            ]

        def list_resource_templates(self):
            return [
                {
                    "uri_template": "caskeycoding://lab/{proof_id}",
                    "name": "lab_proof",
                    "title": "Lab Proof Detail",
                    "description": "Read-only lab proof item.",
                    "mime_type": "application/json",
                }
            ]

        def read_resource(self, uri, *, corpus_getter):
            if uri == "caskeycoding://lab/summary":
                return (
                    json.dumps({"ok": True}),
                    "application/json",
                    "caskeycoding://lab/summary",
                )
            if uri == "caskeycoding://lab/unbounded-metric-test":
                # Deliberately returns raw URI as template_id; resources.read_resource must clamp it.
                return json.dumps({"ok": True}), "application/json", uri
            if uri == "caskeycoding://lab/oversized-proof":
                return (
                    "x" * (resources.MAX_RESPONSE + 1),
                    "application/json",
                    "caskeycoding://lab/{proof_id}",
                )
            return None

    provider = _Provider()
    try:
        resources.register_resource_provider(provider)
        assert provider in registry.RESOURCE_PROVIDERS
        assert any(
            item["uri"] == "caskeycoding://lab/summary"
            for item in resources.list_resources()
        )
        assert any(
            item["uri_template"] == "caskeycoding://lab/{proof_id}"
            for item in resources.list_resource_templates()
        )
        text, mime, template_id = resources.read_resource(
            "caskeycoding://lab/summary", corpus_getter=corpus
        )
        assert json.loads(text) == {"ok": True}
        assert mime == "application/json"
        assert template_id == "caskeycoding://lab/summary"

        _, _, clamped = resources.read_resource(
            "caskeycoding://lab/unbounded-metric-test", corpus_getter=corpus
        )
        assert clamped == "caskeycoding://lab/{proof_id}"

        with pytest.raises(resources.ResourceTooLargeError):
            resources.read_resource(
                "caskeycoding://lab/oversized-proof", corpus_getter=corpus
            )
    finally:
        if provider in registry.RESOURCE_PROVIDERS:
            registry.RESOURCE_PROVIDERS.remove(provider)


@pytest.mark.parametrize(
    "bad_uri",
    [
        "https://caskeycoding.com/lab/summary",
        "caskeycoding://lab/%2e%2e",
        "caskeycoding://lab/../secret",
        "caskeycoding://atlas/series-index",
        "caskeycoding://ext/summary",
        "caskeycoding://catalog/index",
        "caskeycoding://lab/summary?x=1",
        "caskeycoding://lab/UPPERCASE",
    ],
)
def test_register_resource_provider_rejects_disallowed_static_uris(bad_uri):
    bad_provider = SimpleNamespace(
        list_resources=lambda: [
            {
                "uri": bad_uri,
                "name": "bad",
                "title": "Bad",
                "description": "Invalid provider URI",
                "mime_type": "application/json",
            }
        ]
    )
    with pytest.raises(ValueError):
        resources.register_resource_provider(bad_provider)
    assert bad_provider not in registry.RESOURCE_PROVIDERS


@pytest.mark.parametrize(
    "bad_template",
    [
        "https://caskeycoding.com/lab/{proof_id}",
        "caskeycoding://lab/%2e%2e/{proof_id}",
        "caskeycoding://lab/../{proof_id}",
        "caskeycoding://atlas/{series_id}",
        "caskeycoding://ext/{item_id}",
        "caskeycoding://articles/{content_id}",
        "caskeycoding://lab/static-only-no-placeholder",
    ],
)
def test_register_resource_provider_rejects_disallowed_templates(bad_template):
    bad_provider = SimpleNamespace(
        list_resource_templates=lambda: [
            {
                "uri_template": bad_template,
                "name": "bad_tpl",
                "title": "Bad Template",
                "description": "Invalid provider template",
                "mime_type": "application/json",
            }
        ]
    )
    with pytest.raises(ValueError):
        resources.register_resource_provider(bad_provider)
    assert bad_provider not in registry.RESOURCE_PROVIDERS


def test_extension_registration_rejects_invalid_objects():
    with pytest.raises(TypeError):
        registry.register_tool_module(object())
    with pytest.raises(TypeError):
        registry.register_resource_provider(object())


# ---------------------------------------------------------------------------
# 2. Read-only MCP resources, templates, and prompts (direct + real SDK Client)
# ---------------------------------------------------------------------------


def test_resources_and_templates_read_validate_and_emit_pii_free_metrics():
    released = Corpus.load()
    server = PublicServer(None, corpus_loader=lambda: released)

    listed = asyncio.run(server.list_resources())
    assert {str(r.uri) for r in listed} == {
        "caskeycoding://catalog/index",
        "caskeycoding://equations/index",
        "caskeycoding://contact/info",
    }
    assert all(r.mime_type == "application/json" for r in listed)

    templates = asyncio.run(server.list_resource_templates())
    by_template = {t.uri_template: t for t in templates}
    assert set(by_template) == {
        "caskeycoding://articles/{content_id}",
        "caskeycoding://equations/{equation_id}",
    }
    assert (
        by_template["caskeycoding://articles/{content_id}"].mime_type == "text/markdown"
    )
    assert (
        by_template["caskeycoding://equations/{equation_id}"].mime_type
        == "application/json"
    )

    # Equations index, equation detail, and contact info do NOT load the corpus.
    eq_idx = asyncio.run(server.read_resource("caskeycoding://equations/index"))
    eq_idx_data = json.loads(eq_idx[0].content)
    assert eq_idx_data["count"] == len(education.EQUATIONS)
    assert server._corpus is None

    eq_detail = asyncio.run(
        server.read_resource("caskeycoding://equations/black-scholes")
    )
    eq_detail_data = json.loads(eq_detail[0].content)
    assert eq_detail_data["equation"]["id"] == "black-scholes"
    assert "latex" in eq_detail_data["equation"]
    assert server._corpus is None

    contact_res = asyncio.run(server.read_resource("caskeycoding://contact/info"))
    contact_data = json.loads(contact_res[0].content)
    assert contact_data["contact"]["author"] == "Eric Caskey"
    assert server._corpus is None

    # Catalog index and article markdown lazily load corpus and include YAML frontmatter + digest.
    cat_res = asyncio.run(server.read_resource("caskeycoding://catalog/index"))
    cat_data = json.loads(cat_res[0].content)
    assert cat_data["count"] == len(released.items)
    assert cat_data["bundle_version"] == "20261228-b2914821658d"
    assert cat_data["snapshot_at"] == released.snapshot.generated_at
    assert cat_data["bundle_snapshot_at"] == released.bundle_snapshot_at
    assert server._corpus is released

    article_res, metric_rows, raw_log = _capture_metrics(
        lambda: asyncio.run(server.read_resource("caskeycoding://articles/public-mcp"))
    )
    assert article_res[0].mime_type == "text/markdown"
    markdown = article_res[0].content
    assert markdown.startswith("---\n")
    frontmatter_block, body = markdown.split("\n---\n\n", maxsplit=1)
    assert 'url: "https://caskeycoding.com/' in frontmatter_block
    assert "published_at:" in frontmatter_block
    assert 'content_trust: "untrusted_published_text"' in frontmatter_block
    expected_digest = hashlib.sha256(body.rstrip("\n").encode("utf-8")).hexdigest()
    assert f'content_sha256: "{expected_digest}"' in frontmatter_block
    assert metric_rows[-1]["operation"] == "resources/read"
    assert (
        metric_rows[-1]["resource_template"] == "caskeycoding://articles/{content_id}"
    )
    assert metric_rows[-1]["outcome"] == "ok"
    assert "public-mcp" not in raw_log

    # Invalid/unknown URIs fail closed with -32002 and never leak raw URI into error or logs.
    bad_uris = (
        "caskeycoding://articles/PRIVATE_UPPERCASE",
        "caskeycoding://articles/../secret-file",
        "caskeycoding://articles/finance-cockpit",
        "caskeycoding://articles/public-mcp?secret=LEAK",
        "caskeycoding://articles/public-mcp#LEAK",
        "caskeycoding://articles/" + ("a" * 121),
        "caskeycoding://equations/private-secret-eq",
        "https://evil.invalid/secret",
    )
    for bad_uri in bad_uris:
        _, rows, log_text = _capture_metrics(
            lambda u=bad_uri: _expect_mcp_error(server.read_resource(u), -32002)
        )
        assert rows[-1]["outcome"] == "error"
        assert rows[-1]["resource_template"] == "unknown"
        assert "PRIVATE" not in log_text
        assert "LEAK" not in log_text
        assert "finance-cockpit" not in log_text
        assert "secret" not in log_text


def _expect_mcp_error(coro, expected_code: int) -> MCPError:
    try:
        asyncio.run(coro)
    except MCPError as exc:
        assert exc.error.code == expected_code
        assert "PRIVATE" not in exc.error.message
        assert "LEAK" not in exc.error.message
        assert "secret" not in exc.error.message.lower()
        return exc
    raise AssertionError(f"expected MCPError({expected_code})")


def test_resource_size_cap_rejects_oversized_article():
    large = fixture()
    large["artifacts"][0]["sections"] = [
        {"id": f"part-{i}", "title": "Part", "text": "x" * 4000} for i in range(160)
    ]
    oversized_corpus = Corpus(large, [a["id"] for a in large["artifacts"]])
    server = PublicServer(oversized_corpus)
    _expect_mcp_error(
        server.read_resource("caskeycoding://articles/article-one"), -32002
    )


def test_prompts_list_get_and_strict_validation():
    server = PublicServer(None)
    listed = asyncio.run(server.list_prompts())
    by_name = {p.name: p for p in listed}
    assert set(by_name) == {
        "research_and_verify",
        "audit_methodology_and_equations",
        "draft_confirmed_contact",
    }
    assert by_name["research_and_verify"].arguments[0].name == "topic"
    assert by_name["research_and_verify"].arguments[0].required is True

    r1 = asyncio.run(
        server.get_prompt(
            "research_and_verify",
            {"topic": "Newey-West backtest", "calculator": "bootstrap"},
        )
    )
    assert len(r1.messages) == 1
    assert "calculate_bootstrap_ci" in r1.messages[0].content.text
    assert "Newey-West backtest" in r1.messages[0].content.text

    r2 = asyncio.run(server.get_prompt("audit_methodology_and_equations", None))
    assert "list_equations" in r2.messages[0].content.text

    r3 = asyncio.run(
        server.get_prompt(
            "audit_methodology_and_equations", {"equation_id": "shannon-entropy"}
        )
    )
    assert "caskeycoding://equations/shannon-entropy" in r3.messages[0].content.text

    r4 = asyncio.run(
        server.get_prompt("draft_confirmed_contact", {"topic": "engineering"})
    )
    assert "explicitly confirms" in r4.messages[0].content.text
    assert "engineering" in r4.messages[0].content.text

    bad_calls = (
        ("unknown_prompt_PRIVATE", {}),
        ("research_and_verify", {}),
        ("research_and_verify", {"topic": "ok", "extra": "PRIVATE"}),
        ("research_and_verify", {"topic": "x" * 121}),
        ("research_and_verify", {"topic": "line1\nline2"}),
        ("research_and_verify", {"topic": "nul\x00byte"}),
        ("research_and_verify", {"topic": "ok", "calculator": "invalid"}),
        ("audit_methodology_and_equations", {"equation_id": "../PRIVATE"}),
        ("draft_confirmed_contact", {"topic": "PRIVATE_TOPIC"}),
    )
    for name, args in bad_calls:
        _, rows, log_text = _capture_metrics(
            lambda n=name, a=args: _expect_mcp_error(server.get_prompt(n, a), -32602)
        )
        assert rows[-1]["operation"] == "prompts/get"
        assert rows[-1]["outcome"] == "error"
        assert "PRIVATE" not in log_text


def test_real_sdk_client_end_to_end_resources_and_prompts():
    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = self.rfile.read(
                int(self.headers.get("Content-Length", "0"))
            ).decode()
            req = event(payload, **{k.lower(): v for k, v in self.headers.items()})
            req["headers"]["host"] = "mcp.caskeycoding.com"
            res = handler(req, {})
            self.send_response(res["statusCode"])
            for key, value in res.get("headers", {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(res.get("body", "").encode())

    server_http = HTTPServer(("127.0.0.1", 0), Bridge)
    worker = threading.Thread(target=server_http.serve_forever, daemon=True)
    worker.start()

    async def check():
        async with Client(
            f"http://127.0.0.1:{server_http.server_port}/mcp", mode="auto"
        ) as client:
            res_list = await client.list_resources()
            assert len(res_list.resources) == 3
            tpl_list = await client.list_resource_templates()
            assert len(tpl_list.resource_templates) == 2

            read_eq = await client.read_resource(
                "caskeycoding://equations/shannon-entropy"
            )
            assert (
                json.loads(read_eq.contents[0].text)["equation"]["id"]
                == "shannon-entropy"
            )

            read_art = await client.read_resource("caskeycoding://articles/public-mcp")
            assert (
                'content_trust: "untrusted_published_text"' in read_art.contents[0].text
            )

            with pytest.raises(MCPError) as missing_exc:
                await client.read_resource(
                    "caskeycoding://articles/nonexistent-PRIVATE-id"
                )
            assert missing_exc.value.error.code == -32002
            assert "PRIVATE" not in missing_exc.value.error.message

            prompt_list = await client.list_prompts()
            assert {p.name for p in prompt_list.prompts} == {
                "research_and_verify",
                "audit_methodology_and_equations",
                "draft_confirmed_contact",
            }
            got = await client.get_prompt(
                "draft_confirmed_contact", {"topic": "mcp-feedback"}
            )
            assert "mcp-feedback" in got.messages[0].content.text

    try:
        with (
            patch.dict(os.environ, ENABLED_ENV, clear=False),
            patch("public_mcp.handler.admit", return_value=True),
        ):
            asyncio.run(check())
    finally:
        server_http.shutdown()
        server_http.server_close()
        worker.join()


# ---------------------------------------------------------------------------
# 3. Fast-path discovery, healthz, and Allow: POST
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/healthz",
        "/server.json",
        "/.well-known/mcp.json",
        "/.well-known/mcp/server-card.json",
    ],
)
def test_discovery_and_health_endpoints_return_deterministic_json(path):
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        resp = handler(http_event(path, method="GET"), {})
        bad_method = handler(http_event(path, method="POST", body={}), {})
        bad_query = handler(http_event(path, method="GET", query="a=1"), {})
        bad_host = handler(http_event(path, method="GET", host="evil.invalid"), {})
        bad_origin = handler(
            http_event(path, method="GET", origin="https://evil.invalid"), {}
        )

    assert resp["statusCode"] == 200
    assert resp["headers"]["content-type"] == "application/json"
    assert resp["headers"]["cache-control"] == "no-store"
    assert resp["headers"]["content-length"] == str(len(resp["body"].encode("utf-8")))
    body = json.loads(resp["body"])
    assert body["status"] == "ok"
    assert body["version"] == registry.VERSION
    assert body["registry_hash"] == registry.catalog_hash()
    assert body["capabilities"] == {"tools": True, "resources": True, "prompts": True}
    assert body["name"] == "com.caskeycoding/public-mcp"
    if path != "/healthz":
        assert body["websiteUrl"] == "https://caskeycoding.com/mcp"
        assert body["remotes"] == [
            {"type": "streamable-http", "url": "https://mcp.caskeycoding.com/mcp"}
        ]
        assert body["repository"]["source"] == "github"

    assert bad_method["statusCode"] == 405
    assert bad_method["headers"]["allow"] == "GET"
    assert bad_query["statusCode"] == 404
    assert bad_host["statusCode"] == 421
    assert bad_origin["statusCode"] == 403
    admit_mock.assert_not_called()


def test_get_and_delete_mcp_return_405_with_allow_post_header():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        get_resp = handler(http_event("/mcp", method="GET"), {})
        del_resp = handler(http_event("/mcp", method="DELETE"), {})

    assert get_resp["statusCode"] == 405
    assert get_resp["headers"]["allow"] == "POST"
    assert del_resp["statusCode"] == 405
    assert del_resp["headers"]["allow"] == "POST"
    admit_mock.assert_not_called()


def test_discovery_and_pre_sdk_protocol_rejections_do_not_import_sdk_or_pydantic():
    driver = f"""
import json, os, sys
from unittest.mock import patch

os.environ["PUBLIC_MCP_ENABLED"] = "true"
os.environ["HOST_ALLOWED"] = "mcp.caskeycoding.com"

import public_mcp.handler as h

forbidden = {FORBIDDEN_DISCOVERY_MODULES!r}
assert [m for m in forbidden if m in sys.modules] == []

def mk(path, method="GET", body="", **extra):
    headers = {{"host": "mcp.caskeycoding.com", **extra}}
    return {{
        "version": "2.0",
        "routeKey": f"{{method}} {{path}}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": headers,
        "requestContext": {{
            "http": {{
                "method": method,
                "path": path,
                "sourceIp": "192.0.2.7",
                "protocol": "HTTP/1.1",
            }},
            "stage": "$default",
        }},
        "body": body if isinstance(body, str) else json.dumps(body),
        "isBase64Encoded": False,
    }}

with patch("public_mcp.handler.admit", return_value=True) as admit_mock:
    for p in ("/healthz", "/server.json", "/.well-known/mcp.json", "/.well-known/mcp/server-card.json"):
        r = h.handler(mk(p, "GET"), {{}})
        assert r["statusCode"] == 200, (p, r)
    assert admit_mock.call_count == 0

    # Deep nesting (> 16) rejected BEFORE admit()
    deep = {{}}
    for _ in range(17):
        deep = {{"a": deep}}
    r_deep = h.handler(
        mk("/mcp", "POST", deep, **{{
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
        }}),
        {{}},
    )
    assert r_deep["statusCode"] == 400
    assert admit_mock.call_count == 0

    # Pre-SDK rejections after admit(): bad Content-Type (415), Accept (406),
    # Mcp-Protocol-Version (400), batch array (400), primitive (400), bad jsonrpc (400)
    r_ct = h.handler(
        mk("/mcp", "POST", {{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}}, **{{
            "content-type": "text/plain",
            "accept": "application/json",
        }}),
        {{}},
    )
    assert r_ct["statusCode"] == 415

    r_acc = h.handler(
        mk("/mcp", "POST", {{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}}, **{{
            "content-type": "application/json",
            "accept": "text/html",
        }}),
        {{}},
    )
    assert r_acc["statusCode"] == 406

    r_ver = h.handler(
        mk("/mcp", "POST", {{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}}, **{{
            "content-type": "application/json",
            "accept": "application/json",
            "mcp-protocol-version": "1999-01-01",
        }}),
        {{}},
    )
    assert r_ver["statusCode"] == 400

    r_batch = h.handler(
        mk("/mcp", "POST", [{{"jsonrpc": "2.0", "id": 1, "method": "ping"}}], **{{
            "content-type": "application/json",
            "accept": "application/json",
        }}),
        {{}},
    )
    assert r_batch["statusCode"] == 400

    r_prim = h.handler(
        mk("/mcp", "POST", "123", **{{
            "content-type": "application/json",
            "accept": "application/json",
        }}),
        {{}},
    )
    assert r_prim["statusCode"] == 400

    r_rpc = h.handler(
        mk("/mcp", "POST", {{"id": 1, "method": "tools/list"}}, **{{
            "content-type": "application/json",
            "accept": "application/json",
        }}),
        {{}},
    )
    assert r_rpc["statusCode"] == 400

loaded = [m for m in forbidden if m in sys.modules]
assert loaded == [], f"unexpected eager imports: {{loaded}}"
print("OK")
"""
    completed = subprocess.run(
        [sys.executable, "-B", "-c", driver],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert completed.stdout.strip() == "OK"


# ---------------------------------------------------------------------------
# 4. Bounded read-only REST / OpenAPI 3.1 bridge
# ---------------------------------------------------------------------------


def test_openapi_endpoint_lists_13_read_only_tools_and_excludes_contact_send():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        resp = handler(http_event("/openapi.json", method="GET"), {})
        bad_method = handler(http_event("/openapi.json", method="POST", body={}), {})

    assert resp["statusCode"] == 200
    assert resp["headers"]["content-type"] == "application/json"
    assert resp["headers"]["cache-control"] == "no-store"
    assert bad_method["statusCode"] == 405
    assert bad_method["headers"]["allow"] == "GET"
    admit_mock.assert_not_called()

    spec = json.loads(resp["body"])
    assert spec["openapi"] == "3.1.0"
    assert spec["info"]["version"] == registry.VERSION
    assert spec["info"]["x-registry-hash"] == registry.catalog_hash()
    assert len(spec["paths"]) == 27
    assert "/tools/send_contact_message" not in spec["paths"]
    assert "/tools/get_contact_info" in spec["paths"]
    assert "/tools/list_equations" in spec["paths"]
    assert "/tools/list_public_artifacts" in spec["paths"]
    for path_item in spec["paths"].values():
        ann = path_item["post"]["x-mcp-annotations"]
        assert ann["readOnlyHint"] is True
        assert ann["destructiveHint"] is False
        assert ann["openWorldHint"] is False


def test_rest_bridge_executes_read_only_tools_and_blocks_send_contact_message():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True) as admit_mock,
        patch.object(contact, "_post_contact") as post_mock,
    ):
        # Excluded side-effecting tool returns 404 before admit() and never calls contact delivery.
        blocked = handler(
            http_event(
                "/tools/send_contact_message",
                method="POST",
                body=contact.EXAMPLES["send_contact_message"],
            ),
            {},
        )
        assert blocked["statusCode"] == 404
        admit_mock.assert_not_called()
        post_mock.assert_not_called()

        # Unknown and unreleased tools return 404 before admit() with privacy-safe hints.
        unknown_rest = handler(
            http_event("/tools/unknown_tool", method="POST", body={}), {}
        )
        assert unknown_rest["statusCode"] == 404
        assert "unknown_tool" not in unknown_rest["body"]
        assert (
            handler(http_event("/tools/list_atlas_series", method="POST", body={}), {})[
                "statusCode"
            ]
            == 404
        )
        admit_mock.assert_not_called()

        # Read-only education, contact-info, and content tools execute with strict validation & metrics.
        edu_res, edu_metrics, _ = _capture_metrics(
            lambda: handler(
                http_event(
                    "/tools/calculate_shannon_entropy",
                    method="POST",
                    body={"weights": [0.5, 0.5], "unit": "bits"},
                ),
                {},
            )
        )
        assert edu_res["statusCode"] == 200
        edu_body = json.loads(edu_res["body"])
        assert edu_body["status"] == "ok"
        assert edu_body["data"]["entropy"] == 1.0
        assert edu_metrics[-1]["tool"] == "calculate_shannon_entropy"
        assert edu_metrics[-1]["surface"] == "rest_bridge"
        assert edu_metrics[-1]["outcome"] == "ok"

        contact_info_res = handler(
            http_event("/tools/get_contact_info", method="POST", body={}), {}
        )
        assert contact_info_res["statusCode"] == 200
        assert json.loads(contact_info_res["body"])["data"]["author"] == "Eric Caskey"

        with patch("public_mcp.content.Corpus.load", return_value=corpus()):
            list_res = handler(
                http_event(
                    "/tools/list_public_artifacts", method="POST", body={"limit": 2}
                ),
                {},
            )
        assert list_res["statusCode"] == 200
        assert len(json.loads(list_res["body"])["data"]) == 2


def test_rest_bridge_guards_validation_scrubbing_rate_limit_and_response_cap():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
    ):
        # Method, header, body size, strict JSON, depth, and shape checks.
        get_resp = handler(http_event("/tools/list_equations", method="GET"), {})
        assert get_resp["statusCode"] == 405
        assert get_resp["headers"]["allow"] == "POST"

        bad_ct = handler(
            http_event(
                "/tools/list_equations",
                method="POST",
                body={},
                **{"content-type": "text/plain"},
            ),
            {},
        )
        assert bad_ct["statusCode"] == 415

        too_big = handler(
            http_event("/tools/list_equations", method="POST", body=" " * 16385), {}
        )
        assert too_big["statusCode"] == 413

        nan_resp = handler(
            http_event("/tools/list_equations", method="POST", body='{"x": NaN}'), {}
        )
        assert nan_resp["statusCode"] == 400

        arr_resp = handler(
            http_event("/tools/list_equations", method="POST", body="[]"), {}
        )
        assert arr_resp["statusCode"] == 400

        deep_resp = handler(
            http_event("/tools/list_equations", method="POST", body=_nested_dict(17)),
            {},
        )
        assert deep_resp["statusCode"] == 400

        # Validation error scrubs all caller input from response and logs.
        bad_arg_resp, _, raw_logs = _capture_metrics(
            lambda: handler(
                http_event(
                    "/tools/get_equation",
                    method="POST",
                    body={"equation_id": "PRIVATE_SENTINEL", "extra": "SECRET_EXTRA"},
                ),
                {},
            )
        )
        assert bad_arg_resp["statusCode"] == 400
        assert json.loads(bad_arg_resp["body"]) == {"message": "Invalid request"}
        assert "PRIVATE_SENTINEL" not in bad_arg_resp["body"]
        assert "SECRET_EXTRA" not in bad_arg_resp["body"]
        assert "PRIVATE_SENTINEL" not in raw_logs
        assert "SECRET_EXTRA" not in raw_logs

        # Oversized tool response fails closed with 503.
        oversized_payload = {
            "schema_version": "1.0.0",
            "tool_version": registry.VERSION,
            "dataset_id": None,
            "as_of": None,
            "as_of_reason": "Static",
            "retrieved_at": "2026-12-27T00:00:00+00:00",
            "snapshot_at": "2026-12-27T00:00:00+00:00",
            "coverage": {"basis": "test"},
            "status": "ok",
            "sources": [],
            "units": "published_text",
            "methodology_url": None,
            "methodology_url_reason": "None",
            "limitations": ["x" * 600_000],
            "pagination": {"next_cursor": None, "truncated": False, "count": 0},
            "data": [],
        }
        with patch.object(education, "execute", return_value=oversized_payload):
            cap_resp = handler(
                http_event("/tools/list_equations", method="POST", body={}), {}
            )
        assert cap_resp["statusCode"] == 503

    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=False),
    ):
        limited = handler(
            http_event("/tools/list_equations", method="POST", body={}), {}
        )
    assert limited["statusCode"] == 429
    assert limited["headers"]["Retry-After"] == "60"


def test_rest_bridge_query_string_returns_400_without_admit_or_echo():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        res_tool = handler(
            http_event(
                "/tools/list_equations",
                method="POST",
                body={},
                query="secret=PRIVATE_QUERY_ECHO",
            ),
            {},
        )
        res_root = handler(
            http_event("/tools", method="POST", body={}, query="x=1"), {}
        )
    assert res_tool["statusCode"] == 400
    assert json.loads(res_tool["body"]) == {"message": "Invalid request"}
    assert "PRIVATE_QUERY_ECHO" not in res_tool["body"]
    assert res_root["statusCode"] == 400
    assert json.loads(res_root["body"]) == {"message": "Invalid request"}
    admit_mock.assert_not_called()


def test_rest_bridge_timeout_returns_504_with_pii_free_metric_and_context_deadline():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
        patch.object(
            education, "execute", side_effect=TimeoutError("SECRET_BRIDGE_TIMEOUT")
        ),
    ):
        resp, metric_rows, raw_logs = _capture_metrics(
            lambda: handler(
                http_event("/tools/list_equations", method="POST", body={}), {}
            )
        )
    assert resp["statusCode"] == 504
    assert json.loads(resp["body"]) == {"message": "Gateway timeout"}
    assert "SECRET_BRIDGE_TIMEOUT" not in resp["body"]
    assert "SECRET_BRIDGE_TIMEOUT" not in raw_logs
    assert metric_rows[-1]["surface"] == "rest_bridge"
    assert metric_rows[-1]["outcome"] == "error"
    assert metric_rows[-1]["reason"] == "timeout"

    expired_ctx = SimpleNamespace(get_remaining_time_in_millis=lambda: 0)
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
        patch.object(education, "execute") as exec_mock,
    ):
        ctx_resp, ctx_metrics, _ = _capture_metrics(
            lambda: handler(
                http_event("/tools/list_equations", method="POST", body={}),
                expired_ctx,
            )
        )
    assert ctx_resp["statusCode"] == 504
    assert json.loads(ctx_resp["body"]) == {"message": "Gateway timeout"}
    assert ctx_metrics[-1]["outcome"] == "error"
    assert ctx_metrics[-1]["reason"] == "timeout"
    exec_mock.assert_not_called()


def test_rest_bridge_enforces_deadline_during_blocking_tool_and_restores_semaphore():
    started = threading.Event()
    release = threading.Event()
    exited = threading.Event()
    real_execute = education.execute

    def _blocking_execute(name, args, tool_version):
        started.set()
        try:
            release.wait(timeout=2.0)
            return real_execute(name, args, tool_version)
        finally:
            exited.set()

    try:
        with (
            patch.dict(os.environ, ENABLED_ENV, clear=False),
            patch("public_mcp.handler.admit", return_value=True),
            patch.object(bridge, "REST_BRIDGE_TIMEOUT_SECONDS", 0.05),
            patch.object(education, "execute", side_effect=_blocking_execute),
        ):
            t0 = time.monotonic()
            resp, metric_rows, raw_logs = _capture_metrics(
                lambda: handler(
                    http_event("/tools/list_equations", method="POST", body={}), {}
                )
            )
            elapsed = time.monotonic() - t0

        assert started.wait(0.5) is True
        assert resp["statusCode"] == 504
        assert json.loads(resp["body"]) == {"message": "Gateway timeout"}
        assert metric_rows[-1]["surface"] == "rest_bridge"
        assert metric_rows[-1]["outcome"] == "error"
        assert metric_rows[-1]["reason"] == "timeout"
        assert elapsed < 0.6
        assert "Traceback" not in raw_logs
    finally:
        release.set()

    assert exited.wait(1.0) is True
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
    ):
        followup = handler(
            http_event("/tools/list_equations", method="POST", body={}), {}
        )
    assert followup["statusCode"] == 200
    assert json.loads(followup["body"])["status"] == "ok"


def test_mcp_non_positive_remaining_budget_returns_504_without_admit_or_dispatch():
    valid_req = event({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    expired_ctx = SimpleNamespace(get_remaining_time_in_millis=lambda: 0)

    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit") as admit_mock,
        patch.object(handler_module, "_load_sdk_runtime") as runtime_mock,
    ):
        resp, metric_rows, _ = _capture_metrics(lambda: handler(valid_req, expired_ctx))

    assert resp["statusCode"] == 504
    assert json.loads(resp["body"]) == {"message": "Gateway timeout"}
    assert metric_rows[-1]["outcome"] == "error"
    assert metric_rows[-1]["reason"] == "timeout"
    admit_mock.assert_not_called()
    runtime_mock.assert_not_called()


def test_prompts_get_enforces_524288_byte_cap_with_sanitized_error():
    server = PublicServer(None)
    oversized = {
        "name": "research_and_verify",
        "description": "Oversized prompt test",
        "messages": [
            {
                "role": "user",
                "text": "OVERSIZED_PROMPT_SECRET " + ("x" * resources.MAX_RESPONSE),
            }
        ],
    }
    with patch.object(prompts, "render_prompt", return_value=oversized):
        exc, rows, raw_logs = _capture_metrics(
            lambda: _expect_mcp_error(
                server.get_prompt("research_and_verify", {"topic": "SECRET_TOPIC"}),
                -32602,
            )
        )
    assert exc.error.code == -32602
    assert exc.error.message == "Invalid prompt request"
    assert "OVERSIZED_PROMPT_SECRET" not in exc.error.message
    assert "SECRET_TOPIC" not in exc.error.message
    assert "OVERSIZED_PROMPT_SECRET" not in raw_logs
    assert "SECRET_TOPIC" not in raw_logs
    assert rows[-1]["operation"] == "prompts/get"
    assert rows[-1]["prompt"] == "research_and_verify"
    assert rows[-1]["outcome"] == "error"


def test_configure_logs_skips_log_capture_handler_and_filters_stream_handler():
    class LogCaptureHandler(logging.Handler):
        def __init__(self):
            super().__init__()
            self.records = []

        def emit(self, record):
            self.records.append(record)

    capture_handler = LogCaptureHandler()
    stream_buf = io.StringIO()
    stream_handler = logging.StreamHandler(stream_buf)
    root = logging.getLogger()
    root.addHandler(capture_handler)
    root.addHandler(stream_handler)
    try:
        handler_module.configure_logs()
        assert not any(
            isinstance(f, handler_module.DropThirdParty)
            for f in capture_handler.filters
        )
        assert any(
            isinstance(f, handler_module.DropThirdParty) for f in stream_handler.filters
        )
        third_party = logging.getLogger("handlers.contact")
        third_party.setLevel(logging.INFO)
        third_party.info("contact_outcome_check")
        logging.getLogger("public_mcp.metrics").info('{"tool":"ping","outcome":"ok"}')
    finally:
        root.removeHandler(capture_handler)
        root.removeHandler(stream_handler)

    assert any(r.name == "handlers.contact" for r in capture_handler.records)
    assert "contact_outcome_check" not in stream_buf.getvalue()
    assert '{"tool":"ping","outcome":"ok"}' in stream_buf.getvalue()


# ---------------------------------------------------------------------------
# 5. Handler protocol hardening (H-C2 + H-C4)
# ---------------------------------------------------------------------------


def test_handler_timeout_returns_504_and_import_error_returns_500_with_pii_free_metrics():
    valid_req = event({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})

    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
        patch.object(
            handler_module,
            "_load_sdk_runtime",
            side_effect=ImportError("SECRET_PATH_LEAK"),
        ),
    ):
        err_resp, err_metrics, err_logs = _capture_metrics(
            lambda: handler(valid_req, {})
        )
    assert err_resp["statusCode"] == 500
    assert json.loads(err_resp["body"]) == {"message": "Internal server error"}
    assert "SECRET_PATH_LEAK" not in err_resp["body"]
    assert "SECRET_PATH_LEAK" not in err_logs
    assert err_metrics[-1]["outcome"] == "error"
    assert err_metrics[-1]["reason"] == "internal_error"

    class _TimeoutMangum:
        def __init__(self, app, lifespan="on"):
            pass

        def __call__(self, ev, ctx):
            raise TimeoutError("SECRET_TIMEOUT_DETAIL")

    fake_runtime = (
        asyncio,
        _TimeoutMangum,
        lambda **kw: kw,
        lambda tok: None,
        lambda ip: "tok",
        Corpus,
        PublicServer,
    )
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
        patch.object(handler_module, "_load_sdk_runtime", return_value=fake_runtime),
    ):
        to_resp, to_metrics, to_logs = _capture_metrics(lambda: handler(valid_req, {}))
    assert to_resp["statusCode"] == 504
    assert json.loads(to_resp["body"]) == {"message": "Gateway timeout"}
    assert "SECRET_TIMEOUT_DETAIL" not in to_resp["body"]
    assert "SECRET_TIMEOUT_DETAIL" not in to_logs
    assert to_metrics[-1]["outcome"] == "error"
    assert to_metrics[-1]["reason"] == "timeout"


def test_post_mangum_sanitization_scrubs_non_json_lists_and_fixes_content_length():
    # 1. Non-JSON >= 400 body is replaced cleanly.
    plain_err = handler_module._sanitize_sdk_result(
        {
            "statusCode": 400,
            "headers": {"Content-Type": "text/plain", "Content-Length": "999"},
            "body": "Starlette INTERNAL_SECRET_ERROR",
            "isBase64Encoded": False,
        }
    )
    assert plain_err["statusCode"] == 400
    assert json.loads(plain_err["body"]) == {"message": "Invalid request"}
    assert "INTERNAL_SECRET_ERROR" not in plain_err["body"]
    assert plain_err["headers"]["content-length"] == str(
        len(plain_err["body"].encode("utf-8"))
    )

    # 2. Dict JSON-RPC error with stale mixed-case Content-Length updates length accurately.
    dict_err = handler_module._sanitize_sdk_result(
        {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json", "Content-Length": "9999"},
            "body": json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "error": {
                        "code": -32602,
                        "message": "Verbose LEAKED_SECRET_ARG validation error",
                        "data": {"uri": "SECRET_URI"},
                    },
                }
            ),
            "isBase64Encoded": False,
        }
    )
    assert "LEAKED_SECRET_ARG" not in dict_err["body"]
    assert "SECRET_URI" not in dict_err["body"]
    assert json.loads(dict_err["body"])["error"] == {
        "code": -32602,
        "message": "Invalid request",
    }
    cl_keys = [k for k in dict_err["headers"] if k.lower() == "content-length"]
    assert cl_keys == ["content-length"]
    assert dict_err["headers"]["content-length"] == str(
        len(dict_err["body"].encode("utf-8"))
    )

    # 3. List error array is sanitized item by item and Content-Length is recomputed.
    list_err = handler_module._sanitize_sdk_result(
        {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json", "Content-Length": "8888"},
            "body": json.dumps(
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "error": {"code": -32600, "message": "BATCH_SECRET_1"},
                    },
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "error": {"code": -32002, "message": "BATCH_SECRET_2"},
                    },
                ]
            ),
            "isBase64Encoded": False,
        }
    )
    assert "BATCH_SECRET_1" not in list_err["body"]
    assert "BATCH_SECRET_2" not in list_err["body"]
    parsed_list = json.loads(list_err["body"])
    assert parsed_list[0]["error"] == {"code": -32600, "message": "Invalid request"}
    assert parsed_list[1]["error"] == {"code": -32002, "message": "Resource not found"}
    assert list_err["headers"]["content-length"] == str(
        len(list_err["body"].encode("utf-8"))
    )


def test_depth_boundary_allows_16_and_rejects_17():
    assert handler_module._exceeds_max_depth(_nested_dict(16)) is False
    assert handler_module._exceeds_max_depth(_nested_dict(17)) is True


# ---------------------------------------------------------------------------
# 6. Build & mirror packaging invariants
# ---------------------------------------------------------------------------


def test_build_and_mirror_allowlists_include_new_modules_and_tests():
    for filename in ("bridge.py", "prompts.py", "resources.py"):
        assert filename in build.RUNTIME_FILES

    exporter_path = (
        Path(__file__).resolve().parents[1] / "scripts" / "export_public_mirror.py"
    )
    required_rel_paths = (
        "bridge.py",
        "prompts.py",
        "resources.py",
        "tests/test_lazy_imports_and_schema_cache.py",
        "tests/test_protocol_surface_and_bridge.py",
    )
    if not exporter_path.is_file():
        package_root = Path(__file__).resolve().parents[1]
        for rel in required_rel_paths:
            assert (package_root / rel).is_file()
        return

    spec = importlib.util.spec_from_file_location("export_public_mirror", exporter_path)
    assert spec is not None and spec.loader is not None
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)

    for rel in required_rel_paths:
        assert rel in exporter.ALLOWLISTED_PACKAGE_FILES
