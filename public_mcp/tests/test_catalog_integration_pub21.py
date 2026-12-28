"""PUB-21 catalog integration and K3.1 release-candidate contract tests."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import socket
import urllib.request
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from pydantic import ValidationError

from public_mcp import (
    art_provenance,
    atlas,
    blueprints,
    bridge,
    build,
    changes,
    content,
    diff_checks,
    evidence,
    lab_guides,
    public_labs,
    registry,
)
from public_mcp.content import Corpus, InvalidRequest
from public_mcp.handler import handler
from public_mcp.models import (
    CatalogArtifact,
    CatalogArtifactResult,
    CatalogArtifactRow,
    CatalogKind,
    CatalogListing,
    CatalogListingResult,
    CatalogSearch,
    CatalogSearchResult,
    CatalogSearchRow,
    Search,
)

EXPECTED_V141_HASH = "fdd9733c88ee408b6826a4fb3151640f94a154597152714bc55c81c21f19d9c2"
ENABLED_ENV = {
    "PUBLIC_MCP_ENABLED": "true",
    "HOST_ALLOWED": "mcp.caskeycoding.com",
}
K31_MODULES = (
    art_provenance,
    blueprints,
    changes,
    diff_checks,
    evidence,
    lab_guides,
    public_labs,
)
K31_RUNTIME_FILENAMES = (
    "art_provenance.py",
    "blueprints.py",
    "changes.py",
    "diff_checks.py",
    "evidence.py",
    "lab_guides.py",
    "public_labs.py",
)
K31_TOOL_NAMES = tuple(tool_name for mod in K31_MODULES for tool_name in mod.TOOLS)
ATLAS_TOOL_NAMES = (
    "list_atlas_series",
    "get_atlas_series",
    "compare_atlas_series",
)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    real_connect = socket.socket.connect

    def deny_external_connect(self, address):
        host = address[0] if isinstance(address, tuple) and address else ""
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise AssertionError(f"external network access is forbidden: {address!r}")
        return real_connect(self, address)

    def deny(*args, **kwargs):
        raise AssertionError("external network access is forbidden")

    monkeypatch.setattr(socket.socket, "connect", deny_external_connect)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(urllib.request, "urlopen", deny)


def _http_event(
    path: str,
    *,
    method: str = "POST",
    body: object = "",
    **extra_headers: str,
) -> dict:
    headers = {"host": "mcp.caskeycoding.com", **extra_headers}
    if method == "POST" and "content-type" not in {k.lower() for k in headers}:
        headers["content-type"] = "application/json"
    return {
        "version": "2.0",
        "routeKey": f"{method} {path}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": headers,
        "requestContext": {
            "http": {
                "method": method,
                "path": path,
                "sourceIp": "192.0.2.42",
                "protocol": "HTTP/1.1",
            },
            "stage": "$default",
        },
        "body": body if isinstance(body, str) else json.dumps(body),
        "isBase64Encoded": False,
    }


def _mcp_post(payload: dict) -> dict:
    resp = handler(
        _http_event(
            "/mcp",
            method="POST",
            body=payload,
            accept="application/json, text/event-stream",
        ),
        {},
    )
    assert resp["statusCode"] == 200, resp
    return json.loads(resp["body"])


def _mcp_list_tools() -> list[dict]:
    body = _mcp_post(
        {"jsonrpc": "2.0", "id": "list-tools", "method": "tools/list", "params": {}}
    )
    assert "result" in body, body
    return body["result"]["tools"]


def _mcp_call_tool(name: str, arguments: dict) -> dict:
    body = _mcp_post(
        {
            "jsonrpc": "2.0",
            "id": f"call-{name}",
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert "result" in body, body
    return body["result"]


def _rest_call_tool(name: str, arguments: dict) -> tuple[int, dict]:
    resp = handler(_http_event(f"/tools/{name}", method="POST", body=arguments), {})
    return resp["statusCode"], json.loads(resp["body"])


def _encode_cursor(payload: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def test_default_v141_fail_closed_staging_and_packaging_allowlist():
    assert len(K31_TOOL_NAMES) == 14
    assert registry.VERSION == "1.4.1"
    assert registry.catalog_hash() == EXPECTED_V141_HASH

    checked_in = json.loads(
        (Path(__file__).parents[1] / "generated" / "catalog.json").read_text(
            encoding="utf-8"
        )
    )
    assert checked_in == registry.generated_catalog()

    assert tuple(registry.UNRELEASED_TOOL_MODULES) == K31_MODULES
    assert atlas not in registry.TOOL_MODULES
    assert atlas not in registry.UNRELEASED_TOOL_MODULES

    for filename in K31_RUNTIME_FILENAMES:
        assert filename in build.RUNTIME_FILES

    for tool_name in K31_TOOL_NAMES:
        assert tool_name in registry.IMPLEMENTED_UNRELEASED
        assert tool_name not in registry.REGISTRY
        assert registry.INVENTORY[tool_name] == {
            "wave": "next",
            "release_state": "unreleased",
            "version": None,
        }
    for atlas_name in ATLAS_TOOL_NAMES:
        assert atlas_name in registry.IMPLEMENTED_UNRELEASED
        assert atlas_name not in registry.REGISTRY

    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
    ):
        mcp_tools = {tool["name"] for tool in _mcp_list_tools()}
        assert len(mcp_tools) == 14
        assert not (mcp_tools & set(K31_TOOL_NAMES))
        assert not (mcp_tools & set(ATLAS_TOOL_NAMES))

        openapi_resp = handler(_http_event("/openapi.json", method="GET"), {})
        assert openapi_resp["statusCode"] == 200
        openapi_paths = set(json.loads(openapi_resp["body"])["paths"])
        assert len(openapi_paths) == 13
        for tool_name in K31_TOOL_NAMES:
            assert f"/tools/{tool_name}" not in openapi_paths

    with (
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit") as admit_mock,
    ):
        for mod in K31_MODULES:
            for tool_name, entry in mod.TOOLS.items():
                status, body = _rest_call_tool(tool_name, entry[2])
                assert status == 404, (tool_name, status, body)
                assert body == {"message": "Not found"}
        assert admit_mock.call_count == 0

    with pytest.raises(ValidationError):
        Search.model_validate({"query": "Six Rounds", "kind": "lab"}, strict=True)

    v141_search = Corpus.load().execute(
        "search_public_content",
        Search.model_validate({"query": "Six Rounds", "limit": 50}, strict=True),
    )
    assert all(row["kind"] != "lab" for row in v141_search["data"])
    assert not any(row["id"] == "lab-six-rounds" for row in v141_search["data"])


def test_release_candidate_all_14_k31_tools_via_mcp_and_rest_and_atomic_restore():
    baseline_registry = dict(registry.REGISTRY)
    baseline_titles = dict(registry.TOOL_TITLES)
    baseline_annotations = dict(registry.TOOL_ANNOTATIONS)
    baseline_inventory = copy.deepcopy(registry.INVENTORY)
    baseline_unreleased = registry.IMPLEMENTED_UNRELEASED

    with (
        registry.release_candidate_context(),
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
    ):
        assert len(registry.REGISTRY) == 28
        assert len(bridge.allowed_tool_names()) == 27
        assert registry.REGISTRY["list_public_artifacts"][0] is CatalogListing
        assert registry.REGISTRY["search_public_content"][0] is CatalogSearch

        mcp_tools = {tool["name"] for tool in _mcp_list_tools()}
        assert len(mcp_tools) == 28
        assert set(K31_TOOL_NAMES) <= mcp_tools
        assert not (mcp_tools & set(ATLAS_TOOL_NAMES))

        openapi_resp = handler(_http_event("/openapi.json", method="GET"), {})
        assert openapi_resp["statusCode"] == 200
        openapi_doc = json.loads(openapi_resp["body"])
        assert len(openapi_doc["paths"]) == 27
        assert "/tools/send_contact_message" not in openapi_doc["paths"]
        for tool_name in K31_TOOL_NAMES:
            assert f"/tools/{tool_name}" in openapi_doc["paths"]

        status_write, _ = _rest_call_tool("send_contact_message", {})
        assert status_write == 404

        for mod in K31_MODULES:
            for tool_name, entry in mod.TOOLS.items():
                example_args = entry[2]

                mcp_result = _mcp_call_tool(tool_name, example_args)
                assert mcp_result["isError"] is False, (tool_name, mcp_result)
                mcp_structured = mcp_result["structuredContent"]
                assert mcp_structured["status"] == "ok", tool_name

                rest_status, rest_body = _rest_call_tool(tool_name, example_args)
                assert rest_status == 200, (tool_name, rest_status, rest_body)
                assert rest_body["status"] == "ok", tool_name

                if mod is evidence:
                    if tool_name == "find_public_evidence":
                        assert mcp_structured["data"]["found"] is True
                        assert rest_body["data"]["found"] is True
                    else:
                        assert mcp_structured["data"]["verified"] is True
                        assert rest_body["data"]["verified"] is True

                if mod is lab_guides:
                    assert "source_files" not in json.dumps(mcp_structured)
                    assert "source_files" not in json.dumps(rest_body)

    # Atomic restoration on normal exit
    assert registry.catalog_hash() == EXPECTED_V141_HASH
    assert registry.REGISTRY == baseline_registry
    assert registry.TOOL_TITLES == baseline_titles
    assert registry.TOOL_ANNOTATIONS == baseline_annotations
    assert registry.INVENTORY == baseline_inventory
    assert registry.IMPLEMENTED_UNRELEASED == baseline_unreleased

    # Atomic restoration on exception inside context manager
    with pytest.raises(RuntimeError, match="boom"):
        with registry.release_candidate_context():
            assert len(registry.REGISTRY) == 28
            raise RuntimeError("boom")

    assert registry.catalog_hash() == EXPECTED_V141_HASH
    assert registry.REGISTRY == baseline_registry
    assert registry.IMPLEMENTED_UNRELEASED == baseline_unreleased


def test_pub21_catalog_search_entry_point_all_five_assertions_mcp_and_rest():
    assert set(CatalogKind.__args__) == {"article", "dataset", "methodology", "lab"}
    assert set(content.CATALOG_TOOLS) == {
        "list_public_artifacts",
        "search_public_content",
        "get_public_content",
    }

    with (
        registry.release_candidate_context(),
        patch.dict(os.environ, ENABLED_ENV, clear=False),
        patch("public_mcp.handler.admit", return_value=True),
    ):
        # Assertion 1: search_public_content({"query": "Six Rounds"}) returns
        # canonical /lab/six-rounds record first on BOTH MCP and REST.
        mcp_search = _mcp_call_tool("search_public_content", {"query": "Six Rounds"})
        assert mcp_search["isError"] is False
        mcp_payload = CatalogSearchResult.model_validate(
            mcp_search["structuredContent"], strict=True
        ).model_dump()
        rest_status, rest_payload = _rest_call_tool(
            "search_public_content", {"query": "Six Rounds"}
        )
        assert rest_status == 200
        CatalogSearchResult.model_validate(rest_payload, strict=True)

        for payload in (mcp_payload, rest_payload):
            results = payload["data"]
            assert len(results) >= 2
            top = CatalogSearchRow.model_validate(results[0], strict=True).model_dump()
            assert top["id"] == "lab-six-rounds"
            assert top["kind"] == "lab"
            assert top["title"] == "Six Rounds"
            assert top["url"] == "https://caskeycoding.com/lab/six-rounds"
            assert urlparse(top["url"]).path == "/lab/six-rounds"

        returned_id = mcp_payload["data"][0]["id"]
        returned_title = mcp_payload["data"][0]["title"]
        returned_url = mcp_payload["data"][0]["url"]
        returned_description = mcp_payload["data"][0]["description"]

        # Assertion 2: get_public_content accepts that exact returned id and
        # returns the identical public record on BOTH MCP and REST.
        mcp_get = _mcp_call_tool("get_public_content", {"content_id": returned_id})
        assert mcp_get["isError"] is False
        mcp_item = CatalogArtifactResult.model_validate(
            mcp_get["structuredContent"], strict=True
        ).model_dump()
        rest_get_status, rest_item = _rest_call_tool(
            "get_public_content", {"content_id": returned_id}
        )
        assert rest_get_status == 200
        CatalogArtifactResult.model_validate(rest_item, strict=True)

        for item_payload in (mcp_item, rest_item):
            data = item_payload["data"]
            assert data["id"] == returned_id
            assert data["kind"] == "lab"
            assert data["title"] == returned_title
            assert data["description"] == returned_description
            assert data["url"] == returned_url
            assert urlparse(data["url"]).path == "/lab/six-rounds"
            assert data["mode"] == "published_text"
            assert len(data["sections"]) >= 1
            assert item_payload["sources"] == [
                {
                    "provider": "caskeycoding.com public manifest",
                    "citation": "https://caskeycoding.com/lab/six-rounds",
                    "retrieved_at": public_labs.SNAPSHOT_AT,
                }
            ]

        # Assertion 3: Explicit article-only (and every explicit non-lab kind)
        # filter excludes all lab records; kind="lab" returns only lab records.
        for non_lab_kind in ("article", "dataset", "methodology"):
            rest_filtered_status, rest_filtered = _rest_call_tool(
                "search_public_content",
                {"query": "Six Rounds", "kind": non_lab_kind, "limit": 50},
            )
            assert rest_filtered_status == 200
            assert all(row["kind"] == non_lab_kind for row in rest_filtered["data"])
            assert all(row["kind"] != "lab" for row in rest_filtered["data"])
            assert all(row["id"] != returned_id for row in rest_filtered["data"])

            mcp_list_filtered = _mcp_call_tool(
                "list_public_artifacts", {"kind": non_lab_kind, "limit": 50}
            )
            assert mcp_list_filtered["isError"] is False
            list_rows = mcp_list_filtered["structuredContent"]["data"]
            assert list_rows
            assert all(row["kind"] == non_lab_kind for row in list_rows)
            assert all(row["kind"] != "lab" for row in list_rows)

        rest_lab_list_status, rest_lab_list = _rest_call_tool(
            "list_public_artifacts", {"kind": "lab", "limit": 50}
        )
        assert rest_lab_list_status == 200
        CatalogListingResult.model_validate(rest_lab_list, strict=True)
        assert len(rest_lab_list["data"]) == public_labs.LAB_COUNT == 30
        assert all(
            CatalogArtifactRow.model_validate(row, strict=True).kind == "lab"
            for row in rest_lab_list["data"]
        )

        # Assertion 4: Opaque unkeyed SHA-256 digest-bound cursor continuation
        # preserves identical filter and ordering across mixed corpus + lab pages
        # without duplicates or omissions, and rejects tampered cursors.
        full_status, full_search = _rest_call_tool(
            "search_public_content", {"query": "Six Rounds", "limit": 50}
        )
        assert full_status == 200
        expected_ids = [row["id"] for row in full_search["data"]]
        expected_kinds = {row["kind"] for row in full_search["data"]}
        assert "lab" in expected_kinds and "article" in expected_kinds
        assert len(expected_ids) > 5

        walked_mcp_ids: list[str] = []
        walked_rest_ids: list[str] = []
        cursor = None
        first_cursor = None
        pages = 0
        while True:
            args = {"query": "Six Rounds", "limit": 5}
            if cursor is not None:
                args["cursor"] = cursor
            mcp_page = _mcp_call_tool("search_public_content", args)
            assert mcp_page["isError"] is False
            mcp_page_body = mcp_page["structuredContent"]

            rest_page_status, rest_page_body = _rest_call_tool(
                "search_public_content", args
            )
            assert rest_page_status == 200

            assert [r["id"] for r in mcp_page_body["data"]] == [
                r["id"] for r in rest_page_body["data"]
            ]
            assert mcp_page_body["pagination"] == rest_page_body["pagination"]
            walked_mcp_ids.extend(r["id"] for r in mcp_page_body["data"])
            walked_rest_ids.extend(r["id"] for r in rest_page_body["data"])

            cursor = mcp_page_body["pagination"]["next_cursor"]
            if first_cursor is None:
                first_cursor = cursor
            pages += 1
            if cursor is None:
                break

        assert pages >= 2
        assert walked_mcp_ids == expected_ids
        assert walked_rest_ids == expected_ids
        assert len(walked_mcp_ids) == len(set(walked_mcp_ids))

        # Verify opaque unkeyed SHA-256 digest payload and tamper rejection.
        assert first_cursor is not None
        decoded = json.loads(base64.urlsafe_b64decode(first_cursor.encode("ascii")))
        assert set(decoded) == {"offset", "filter"}
        assert decoded["offset"] == 5
        assert len(decoded["filter"]) == 64
        corpus = Corpus.load()
        expected_sig = hashlib.sha256(
            json.dumps(
                [
                    "search_public_content",
                    registry.VERSION,
                    corpus._lab_state()["digest"],
                    {"kind": None, "query": "Six Rounds"},
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        assert decoded["filter"] == expected_sig
        assert corpus._lab_state()["digest"] != corpus.digest

        tampered_cases = [
            {
                "query": "Six Rounds",
                "limit": 5,
                "kind": "article",
                "cursor": first_cursor,
            },
            {"query": "Six Rounds", "limit": 5, "kind": "lab", "cursor": first_cursor},
            {"query": "entropy", "limit": 5, "cursor": first_cursor},
            {
                "query": "Six Rounds",
                "limit": 5,
                "cursor": _encode_cursor({"offset": -1, "filter": expected_sig}),
            },
            {
                "query": "Six Rounds",
                "limit": 5,
                "cursor": _encode_cursor({"offset": 9999, "filter": expected_sig}),
            },
            {
                "query": "Six Rounds",
                "limit": 5,
                "cursor": _encode_cursor({"offset": True, "filter": expected_sig}),
            },
            {
                "query": "Six Rounds",
                "limit": 5,
                "cursor": _encode_cursor(
                    {
                        "offset": 5,
                        "filter": ("0" if expected_sig[0] != "0" else "1")
                        + expected_sig[1:],
                    }
                ),
            },
            {
                "query": "Six Rounds",
                "limit": 5,
                "cursor": _encode_cursor(
                    {"offset": 5, "filter": expected_sig, "extra": 1}
                ),
            },
            {"query": "Six Rounds", "limit": 5, "cursor": "!!!invalid-cursor!!!"},
        ]
        for bad_args in tampered_cases:
            bad_mcp = _mcp_call_tool("search_public_content", bad_args)
            assert bad_mcp["isError"] is True, bad_args
            assert bad_mcp["structuredContent"]["status"] == "failed"
            bad_rest_status, bad_rest_body = _rest_call_tool(
                "search_public_content", bad_args
            )
            assert bad_rest_status == 400, (bad_args, bad_rest_status, bad_rest_body)
            assert bad_rest_body == {"message": "Invalid request"}

        # Assertion 5: Held records (both corpus held/unapproved records AND
        # injected held/private/draft/excluded lab manifest rows) never enter
        # search_public_content, list_public_artifacts, get_public_content, or
        # cursor pages.
        for held_id in ("finance-cockpit", "lab-marathon-coach", "lab-private-held"):
            held_mcp = _mcp_call_tool("get_public_content", {"content_id": held_id})
            assert held_mcp["isError"] is True
            held_rest_status, _ = _rest_call_tool(
                "get_public_content", {"content_id": held_id}
            )
            assert held_rest_status == 400

        data_root = Path(__file__).parents[1] / "data"
        document = json.loads(
            (data_root / "public_content.json").read_text(encoding="utf-8")
        )
        approved_ids = json.loads(
            (data_root / "approved_ids.json").read_text(encoding="utf-8")
        )
        held_lab_manifest = [
            *public_labs._EMBEDDED_MANIFEST_ITEMS,
            {
                "slug": "/lab/held-canary-alpha",
                "title": "Six Rounds Held Canary Alpha",
                "kind": "demo",
                "status": "in-progress",
                "access": "private",
                "description": "HELD_LAB_CANARY_PRIVATE_771",
            },
            {
                "slug": "/lab/held-canary-beta",
                "title": "Six Rounds Held Canary Beta",
                "kind": "demo",
                "status": "in-progress",
                "access": "draft",
                "description": "HELD_LAB_CANARY_DRAFT_772",
            },
            {
                "slug": "/lab/held-canary-gamma",
                "title": "Six Rounds Held Canary Gamma",
                "kind": "demo",
                "status": "archived",
                "access": "public",
                "description": "HELD_LAB_CANARY_ARCHIVED_773",
            },
            {
                "slug": "/lab/marathon-coach",
                "title": "Six Rounds Marathon Coach",
                "kind": "demo",
                "status": "production",
                "access": "public",
                "description": "HELD_LAB_CANARY_COACH_774",
            },
        ]
        fixture_corpus = Corpus(document, approved_ids, lab_manifest=held_lab_manifest)
        # Validate CatalogArtifact construction for every public lab row.
        for lab_art in fixture_corpus._lab_state()["lab_items"].values():
            CatalogArtifact.model_validate(lab_art.model_dump(), strict=True)

        with patch("public_mcp.content.Corpus.load", return_value=fixture_corpus):
            collected_pages = []
            page_cursor = None
            while True:
                req = {"query": "Six Rounds", "limit": 4}
                if page_cursor is not None:
                    req["cursor"] = page_cursor
                st, page_body = _rest_call_tool("search_public_content", req)
                assert st == 200
                collected_pages.append(page_body)
                page_cursor = page_body["pagination"]["next_cursor"]
                if page_cursor is None:
                    break

            list_pages = []
            list_cursor = None
            while True:
                req = {"limit": 10}
                if list_cursor is not None:
                    req["cursor"] = list_cursor
                st, list_body = _rest_call_tool("list_public_artifacts", req)
                assert st == 200
                list_pages.append(list_body)
                list_cursor = list_body["pagination"]["next_cursor"]
                if list_cursor is None:
                    break

            serialized_all = json.dumps({"search": collected_pages, "list": list_pages})
            for canary in (
                "HELD_LAB_CANARY_PRIVATE_771",
                "HELD_LAB_CANARY_DRAFT_772",
                "HELD_LAB_CANARY_ARCHIVED_773",
                "HELD_LAB_CANARY_COACH_774",
                "held-canary-alpha",
                "held-canary-beta",
                "held-canary-gamma",
                "marathon-coach",
            ):
                assert canary not in serialized_all

            for held_id in (
                "lab-held-canary-alpha",
                "lab-held-canary-beta",
                "lab-held-canary-gamma",
                "lab-marathon-coach",
            ):
                with pytest.raises(InvalidRequest):
                    fixture_corpus.execute(
                        "get_public_content",
                        content.CATALOG_TOOLS["get_public_content"][0].model_validate(
                            {"content_id": held_id}, strict=True
                        ),
                    )
                st_held, _ = _rest_call_tool(
                    "get_public_content", {"content_id": held_id}
                )
                assert st_held == 400
                mcp_held = _mcp_call_tool("get_public_content", {"content_id": held_id})
                assert mcp_held["isError"] is True

            # Held corpus artifact (unapproved id) is rejected at Corpus construction.
            unapproved_doc = copy.deepcopy(document)
            unapproved_doc["artifacts"].append(
                {
                    **unapproved_doc["artifacts"][0],
                    "id": "held-corpus-canary",
                    "title": "HELD_CORPUS_CANARY_881",
                    "url": "https://caskeycoding.com/mcp#held-corpus-canary",
                }
            )
            with pytest.raises(ValueError, match="unapproved"):
                Corpus(unapproved_doc, approved_ids, lab_manifest=held_lab_manifest)
