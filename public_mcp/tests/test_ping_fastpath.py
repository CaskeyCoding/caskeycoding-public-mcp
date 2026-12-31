"""Tests for JSON-RPC ping/notifications fast-path and lazy Corpus loading."""

from __future__ import annotations

import json
import os
import time
from unittest.mock import patch

import pytest

from public_mcp import content as content_module
from public_mcp.handler import handler
from public_mcp.tests.test_public_mcp import corpus, event

ENABLED_ENV = {
    "PUBLIC_MCP_ENABLED": "true",
    "HOST_ALLOWED": "mcp.caskeycoding.com",
}


@pytest.mark.parametrize(
    ("req_id", "payload"),
    [
        (1, {"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        ("req-42", {"jsonrpc": "2.0", "id": "req-42", "method": "ping", "params": {}}),
        (7, {"jsonrpc": "2.0", "id": 7, "method": "ping", "params": None}),
        (
            "meta-1",
            {
                "jsonrpc": "2.0",
                "id": "meta-1",
                "method": "ping",
                "params": {"_meta": {"progressToken": 1}},
            },
        ),
    ],
)
def test_ping_fastpath_returns_empty_result_without_corpus_or_dynamo(req_id, payload):
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.Corpus.load") as load_mock,
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        resp = handler(event(payload), {})

    assert resp["statusCode"] == 200
    assert resp["isBase64Encoded"] is False
    assert resp["headers"]["content-type"] == "application/json"
    assert resp["headers"]["cache-control"] == "no-store"
    assert json.loads(resp["body"]) == {"jsonrpc": "2.0", "id": req_id, "result": {}}
    load_mock.assert_not_called()
    admit_mock.assert_not_called()


def test_ping_fastpath_preserves_origin_and_security_headers():
    payload = {"jsonrpc": "2.0", "id": 10, "method": "ping"}
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.Corpus.load") as load_mock,
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        allowed_resp = handler(
            event(payload, origin="https://caskeycoding.com"),
            {},
        )
        blocked_origin = handler(
            event(payload, origin="https://evil.invalid"),
            {},
        )
        blocked_host = handler(
            event(payload, host="evil.invalid"),
            {},
        )
        wrong_path = event(payload)
        wrong_path["rawPath"] = "/other"
        not_found = handler(wrong_path, {})
        get_req = event(payload)
        get_req["requestContext"]["http"]["method"] = "GET"
        method_not_allowed = handler(get_req, {})

    assert allowed_resp["statusCode"] == 200
    assert allowed_resp["headers"]["cache-control"] == "no-store"
    assert allowed_resp["headers"]["content-type"] == "application/json"
    assert json.loads(allowed_resp["body"]) == {
        "jsonrpc": "2.0",
        "id": 10,
        "result": {},
    }
    assert blocked_origin["statusCode"] == 403
    assert blocked_origin["headers"]["cache-control"] == "no-store"
    assert blocked_host["statusCode"] == 421
    assert not_found["statusCode"] == 404
    assert method_not_allowed["statusCode"] == 405
    load_mock.assert_not_called()
    admit_mock.assert_not_called()


def test_ping_fastpath_respects_kill_switch_and_body_size_limit():
    payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    with (
        patch.dict(
            os.environ,
            {**ENABLED_ENV, "PUBLIC_MCP_ENABLED": "false"},
            clear=False,
        ),
        patch("public_mcp.handler.Corpus.load") as load_mock,
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        disabled = handler(event(payload), {})

    assert disabled["statusCode"] == 503
    load_mock.assert_not_called()
    admit_mock.assert_not_called()

    oversized = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "ping",
        "params": {"pad": "x" * 20000},
    }
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.Corpus.load") as load_mock,
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        too_large = handler(event(oversized), {})

    assert too_large["statusCode"] == 413
    load_mock.assert_not_called()
    admit_mock.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
    ],
)
def test_notifications_initialized_fastpath_returns_202_without_io(payload):
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.Corpus.load") as load_mock,
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        resp = handler(event(payload), {})

    assert resp["statusCode"] == 202
    assert resp["body"] == ""
    assert resp["headers"]["cache-control"] == "no-store"
    assert resp["headers"]["content-type"] == "application/json"
    load_mock.assert_not_called()
    admit_mock.assert_not_called()


def test_ping_fastpath_invalid_headers_or_params_fall_through_to_sdk():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.Corpus.load", return_value=corpus()),
        patch("public_mcp.handler.admit", return_value=True) as admit_mock,
    ):
        missing_accept = handler(
            event({"jsonrpc": "2.0", "id": 1, "method": "ping"}, accept=""),
            {},
        )
        bad_proto = handler(
            event(
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                **{"mcp-protocol-version": "1999-01-01"},
            ),
            {},
        )
        bad_params = handler(
            event({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": "invalid"}),
            {},
        )
        notif_with_id = handler(
            event({"jsonrpc": "2.0", "id": 4, "method": "notifications/initialized"}),
            {},
        )

    assert missing_accept["statusCode"] == 406
    assert bad_proto["statusCode"] == 400
    assert bad_params["statusCode"] == 400
    assert notif_with_id["statusCode"] == 200
    assert json.loads(notif_with_id["body"])["error"]["code"] == -32601
    assert admit_mock.call_count == 4


def test_ping_fastpath_executes_under_2ms():
    req = event({"jsonrpc": "2.0", "id": 99, "method": "ping"})
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.Corpus.load") as load_mock,
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        # Warm once, then measure 25 iterations.
        handler(req, {})
        durations_ms = []
        for _ in range(25):
            started = time.perf_counter()
            resp = handler(req, {})
            durations_ms.append((time.perf_counter() - started) * 1000.0)
            assert resp["statusCode"] == 200

    durations_ms.sort()
    median_ms = durations_ms[len(durations_ms) // 2]
    assert median_ms < 2.0, f"expected median ping < 2.0 ms, got {median_ms:.3f} ms"
    load_mock.assert_not_called()
    admit_mock.assert_not_called()


def test_content_bundle_is_lazy_loaded_only_on_content_tool_call():
    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch.object(content_module, "_CACHE", None),
        patch("public_mcp.handler.Corpus.load", return_value=corpus()) as load_mock,
        patch("public_mcp.handler.admit", return_value=True),
    ):
        init_resp = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "lazy-test", "version": "1"},
                    },
                }
            ),
            {},
        )
        assert init_resp["statusCode"] == 200
        load_mock.assert_not_called()

        list_resp = handler(
            event({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            {},
        )
        assert list_resp["statusCode"] == 200
        load_mock.assert_not_called()

        edu_resp = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "list_equations", "arguments": {}},
                }
            ),
            {},
        )
        assert edu_resp["statusCode"] == 200
        assert json.loads(edu_resp["body"])["result"]["isError"] is False
        load_mock.assert_not_called()

        contact_resp = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "get_contact_info", "arguments": {}},
                }
            ),
            {},
        )
        assert contact_resp["statusCode"] == 200
        assert json.loads(contact_resp["body"])["result"]["isError"] is False
        load_mock.assert_not_called()

        bad_edu_resp = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "get_equation",
                        "arguments": {"equation_id": "nonexistent"},
                    },
                }
            ),
            {},
        )
        assert bad_edu_resp["statusCode"] == 200
        assert json.loads(bad_edu_resp["body"])["result"]["isError"] is True
        load_mock.assert_not_called()

        search_resp = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "list_public_artifacts",
                        "arguments": {"limit": 5},
                    },
                }
            ),
            {},
        )
        assert search_resp["statusCode"] == 200
        assert json.loads(search_resp["body"])["result"]["isError"] is False
        load_mock.assert_called_once()
