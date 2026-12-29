"""Tests for lazy SDK imports in handler.py and cached list_tools() schemas in server.py."""

from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from mcp.server.streamable_http_manager import (
    HANDSHAKE_PROTOCOL_VERSIONS as SDK_HANDSHAKE_PROTOCOL_VERSIONS,
)

from public_mcp import handler as handler_module
from public_mcp import registry
from public_mcp import server as server_module
from public_mcp.models import CatalogListing
from public_mcp.server import PublicServer

HANDLER_PATH = Path(__file__).parents[1] / "handler.py"

FORBIDDEN_EAGER_MODULES = (
    "mangum",
    "mcp",
    "pydantic",
    "public_mcp.server",
    "public_mcp.content",
    "public_mcp.contact",
    "public_mcp.registry",
    "public_mcp.models",
)


def test_handshake_protocol_versions_constant_matches_sdk():
    expected = frozenset(SDK_HANDSHAKE_PROTOCOL_VERSIONS)
    assert isinstance(handler_module.HANDSHAKE_PROTOCOL_VERSIONS, frozenset)
    assert handler_module.HANDSHAKE_PROTOCOL_VERSIONS == expected
    assert handler_module._SUPPORTED_PROTOCOL_VERSIONS == expected


def test_handler_has_no_top_level_heavy_imports():
    tree = ast.parse(HANDLER_PATH.read_text(encoding="utf-8"))
    forbidden_roots = {
        "mangum",
        "mcp",
        "pydantic",
        "server",
        "content",
        "contact",
        "registry",
        "models",
        "public_mcp.server",
        "public_mcp.content",
        "public_mcp.contact",
        "public_mcp.registry",
        "public_mcp.models",
    }
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                assert root not in forbidden_roots, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".", 1)[0]
            assert module not in forbidden_roots, module
            assert root not in forbidden_roots, module


def test_fastpath_and_pre_sdk_guards_do_not_import_sdk_or_pydantic():
    driver = f"""
import json, os, sys
from unittest.mock import patch

os.environ["PUBLIC_MCP_ENABLED"] = "true"
os.environ["HOST_ALLOWED"] = "mcp.caskeycoding.com"

import public_mcp.handler as h

forbidden = {FORBIDDEN_EAGER_MODULES!r}
loaded_on_import = [m for m in forbidden if m in sys.modules]
assert loaded_on_import == [], f"eagerly imported: {{loaded_on_import}}"

def make_event(body, method="POST", path="/mcp", query="", **extra_headers):
    headers = {{
        "host": "mcp.caskeycoding.com",
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
        **extra_headers,
    }}
    return {{
        "version": "2.0",
        "routeKey": "ANY /mcp",
        "rawPath": path,
        "rawQueryString": query,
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
        "body": json.dumps(body) if not isinstance(body, str) else body,
        "isBase64Encoded": False,
    }}

# Fast-path ping (default and every supported protocol version)
ping_resp = h.handler(make_event({{"jsonrpc": "2.0", "id": 1, "method": "ping"}}), {{}})
assert ping_resp["statusCode"] == 200
assert json.loads(ping_resp["body"]) == {{"jsonrpc": "2.0", "id": 1, "result": {{}}}}

for version in sorted(h.HANDSHAKE_PROTOCOL_VERSIONS):
    r = h.handler(
        make_event(
            {{"jsonrpc": "2.0", "id": version, "method": "ping"}},
            **{{"mcp-protocol-version": version}},
        ),
        {{}},
    )
    assert r["statusCode"] == 200

# Fast-path notifications/initialized
notif_resp = h.handler(
    make_event({{"jsonrpc": "2.0", "method": "notifications/initialized"}}),
    {{}},
)
assert notif_resp["statusCode"] == 202
assert notif_resp["body"] == ""

# Pre-SDK guard responses must also avoid importing heavy SDK modules
assert h.handler(make_event({{}}, host="evil.invalid"), {{}})["statusCode"] == 421
assert h.handler(make_event({{}}, origin="https://evil.invalid"), {{}})["statusCode"] == 403
assert h.handler(make_event({{}}, path="/other"), {{}})["statusCode"] == 404
assert h.handler(make_event({{}}, method="GET"), {{}})["statusCode"] == 405
assert h.handler(make_event(" " * 16385), {{}})["statusCode"] == 413
assert h.handler(make_event('{{"x": NaN}}'), {{}})["statusCode"] == 400
with patch.dict(os.environ, {{"PUBLIC_MCP_ENABLED": "false"}}):
    assert h.handler(make_event({{}}), {{}})["statusCode"] == 503
with patch("public_mcp.handler.admit", return_value=False):
    rl = h.handler(
        make_event({{"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {{}}}}),
        {{}},
    )
    assert rl["statusCode"] == 429
    assert rl["headers"]["Retry-After"] == "60"

loaded_after_fastpath = [m for m in forbidden if m in sys.modules]
assert loaded_after_fastpath == [], f"loaded on fastpath/guards: {{loaded_after_fastpath}}"

# Non-fastpath admitted request lazily loads the SDK runtime and succeeds
with patch("public_mcp.handler.admit", return_value=True):
    init_resp = h.handler(
        make_event(
            {{
                "jsonrpc": "2.0",
                "id": 3,
                "method": "initialize",
                "params": {{
                    "protocolVersion": "2025-11-25",
                    "capabilities": {{}},
                    "clientInfo": {{"name": "lazy-probe", "version": "1"}},
                }},
            }}
        ),
        {{}},
    )
    assert init_resp["statusCode"] == 200
    assert "mangum" in sys.modules and "mcp" in sys.modules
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


def test_list_tools_caches_schemas_across_calls_and_instances():
    server_module._TOOL_DESCRIPTOR_CACHE["key"] = None
    calls = {"input": 0, "output": 0}
    orig_input = CatalogListing.model_json_schema
    listing_contract = registry.REGISTRY["list_public_artifacts"][3]
    orig_output = listing_contract.json_schema

    def tracked_input(*args, **kwargs):
        calls["input"] += 1
        return orig_input(*args, **kwargs)

    def tracked_output(*args, **kwargs):
        calls["output"] += 1
        return orig_output(*args, **kwargs)

    with (
        patch.object(CatalogListing, "model_json_schema", side_effect=tracked_input),
        patch.object(listing_contract, "json_schema", side_effect=tracked_output),
    ):
        first = asyncio.run(PublicServer(None, telemetry_class="external").list_tools())
        second = asyncio.run(
            PublicServer(None, telemetry_class="internal").list_tools()
        )
        third = asyncio.run(PublicServer(None, telemetry_class="external").list_tools())
        schema = PublicServer(None)._tool_input_schema("list_public_artifacts")

    assert calls == {"input": 1, "output": 1}
    assert len(first) == len(registry.REGISTRY)
    assert first == second == third
    assert schema == CatalogListing.model_json_schema()
    assert PublicServer(None)._tool_input_schema("nonexistent_tool") is None


def test_list_tools_and_input_schema_return_defensive_copies():
    server = PublicServer(None)
    first = asyncio.run(server.list_tools())
    expected_json = [
        tool.model_dump_json(by_alias=True, exclude_none=True) for tool in first
    ]

    # Mutate every mutable structure on the returned result.
    first[0].input_schema["properties"]["INJECTED_PROP"] = {"type": "string"}
    first[0].output_schema["$defs"]["INJECTED_DEF"] = {"type": "object"}
    first[0].annotations.read_only_hint = False
    first[0].name = "mutated_name"
    first.pop()

    second = asyncio.run(server.list_tools())
    assert [
        tool.model_dump_json(by_alias=True, exclude_none=True) for tool in second
    ] == expected_json
    assert "INJECTED_PROP" not in second[0].input_schema["properties"]
    assert "INJECTED_DEF" not in second[0].output_schema["$defs"]
    assert second[0].annotations.read_only_hint is True
    assert len(second) == len(registry.REGISTRY)

    # Also verify _tool_input_schema returns a fresh dict copy.
    input_copy = server._tool_input_schema("list_public_artifacts")
    assert input_copy is not None
    input_copy["properties"]["INJECTED_PROP"] = {"type": "string"}
    fresh_copy = server._tool_input_schema("list_public_artifacts")
    assert "INJECTED_PROP" not in fresh_copy["properties"]
