"""Contract, behavior, and invariant tests for public_mcp v1.2.0."""

import asyncio
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from public_mcp import bundle as bundle_module
from public_mcp import content as content_module
from public_mcp import public_labs, registry
from public_mcp.content import Corpus, InvalidRequest
from public_mcp.handler import handler
from public_mcp.models import Content, Dataset, Listing, Methodology, Search
from public_mcp.server import PublicServer
from public_mcp.tests.test_content_bundle import (
    EXPLICIT_SELECTION_WORDING,
    _inline_corpus,
)
from public_mcp.tests.test_public_mcp import event
from public_mcp.tests.test_search_guard import QUESTIONS

DATA_ROOT = Path(__file__).parents[1] / "data"


def test_initialize_server_metadata_and_invariants():
    with (
        patch.dict(
            os.environ,
            {"PUBLIC_MCP_ENABLED": "true", "HOST_ALLOWED": "mcp.caskeycoding.com"},
        ),
        patch("public_mcp.handler.admit", return_value=True),
    ):
        resp = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "v12-test", "version": "1"},
                    },
                }
            ),
            {},
        )

    assert resp["statusCode"] == 200
    result = json.loads(resp["body"])["result"]
    server_info = result["serverInfo"]
    assert server_info["name"] == "CaskeyCoding public MCP"
    assert server_info["title"] == "Caskey Coding Public MCP"
    assert server_info["version"] == registry.VERSION
    assert server_info["websiteUrl"] == "https://caskeycoding.com/mcp"
    assert "caskeycoding.com" in server_info["description"]
    assert "Caskey Engineering" not in json.dumps(result)
    assert EXPLICIT_SELECTION_WORDING.search(json.dumps(result)) is None

    icons = server_info["icons"]
    assert len(icons) == 1
    assert icons[0]["src"].startswith("https://caskeycoding.com/")
    assert not icons[0]["src"].startswith("data:")

    instructions = result["instructions"]
    assert "caskeycoding.com" in instructions
    assert "Eric Caskey" in instructions
    assert "search_public_content" in instructions
    assert "list_public_artifacts" in instructions
    assert "get_public_content" in instructions
    assert "not investment advice" in instructions

    capabilities = result["capabilities"]
    assert "tools" in capabilities
    assert "resources" in capabilities
    assert capabilities["resources"]["subscribe"] is False
    assert capabilities["resources"]["listChanged"] is False
    assert "prompts" in capabilities
    assert capabilities["prompts"]["listChanged"] is False


def test_tools_list_titles_annotations_and_parameter_descriptions():
    server = PublicServer(Corpus.load())
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == set(registry.REGISTRY)

    for name, tool in by_name.items():
        assert tool.title == registry.TOOL_TITLES[name]
        expected = registry.tool_annotations(name)
        assert tool.annotations.read_only_hint is expected["read_only_hint"]
        assert tool.annotations.destructive_hint is expected["destructive_hint"]
        assert tool.annotations.idempotent_hint is expected["idempotent_hint"]
        assert tool.annotations.open_world_hint is expected["open_world_hint"]
        assert "oneOf" in tool.output_schema
        assert "FailureResult" in tool.output_schema.get("$defs", {})
        for param, schema in tool.input_schema["properties"].items():
            assert schema.get("description"), (name, param)

    assert (
        'list_public_artifacts(kind="dataset")'
        in by_name["get_dataset_info"].description
    )
    assert "caskeycoding.com" in by_name["get_dataset_info"].description
    assert (
        'list_public_artifacts(kind="methodology")'
        in by_name["get_methodology"].description
    )
    assert "caskeycoding.com" in by_name["get_methodology"].description


def test_additive_output_fields_and_pagination_total_count():
    corpus = Corpus.load()

    listed = corpus.execute("list_public_artifacts", Listing(limit=5))
    assert listed["pagination"]["count"] == 5
    assert listed["pagination"]["total_count"] == len(corpus._lab_state()["items"])
    assert listed["pagination"]["truncated"] is True
    for row in listed["data"]:
        assert "published_at" in row
        assert row["author"] == "Eric Caskey"
    # First 6 items are the undated owner guides
    assert listed["data"][0]["published_at"] is None

    searched = corpus.execute(
        "search_public_content", Search(query="Newey-West backtest", limit=2)
    )
    assert searched["pagination"]["count"] == 2
    assert searched["pagination"]["total_count"] >= 2
    top = searched["data"][0]
    assert top["id"] == "newey-west-standard-errors-backtest"
    assert top["published_at"] is not None
    assert top["author"] == "Eric Caskey"

    dataset = corpus.execute(
        "get_dataset_info", Dataset(dataset_id="public-mcp-catalog")
    )
    assert dataset["data"]["id"] == "public-mcp-catalog"
    assert dataset["data"]["title"] == "Public owner-text catalog metadata"
    assert dataset["data"]["description"]
    assert dataset["data"]["url"] == "https://caskeycoding.com/mcp#public-mcp-catalog"

    content = corpus.execute(
        "get_public_content", Content(content_id="public-mcp", limit=1)
    )
    assert content["data"]["description"]
    assert content["pagination"]["count"] == 1
    assert content["pagination"]["total_count"] == 2

    method = corpus.execute(
        "get_methodology", Methodology(methodology_id="public-mcp-methodology")
    )
    assert method["data"]["description"]


def test_listing_sort_published_desc_and_cursor_binding():
    corpus = _inline_corpus()

    default_order = corpus.execute("list_public_artifacts", Listing(limit=50))
    published_desc = corpus.execute(
        "list_public_artifacts", Listing(limit=50, sort="published_desc")
    )

    assert [row["id"] for row in published_desc["data"][:3]] == [
        "case-study-served-example",
        "bundle-post-two",
        "bundle-post-one",
    ]
    assert all(row["published_at"] is None for row in published_desc["data"][3:])
    assert [row["id"] for row in default_order["data"][-3:]] == [
        f"lab-{row['lab_id']}" for row in public_labs._LABS[-3:]
    ]

    first = corpus.execute("list_public_artifacts", Listing(limit=1, sort="default"))
    with pytest.raises(InvalidRequest):
        corpus.execute(
            "list_public_artifacts",
            Listing(
                limit=1,
                sort="published_desc",
                cursor=first["pagination"]["next_cursor"],
            ),
        )

    with pytest.raises(ValidationError):
        Search(query="methodology", sort="published_desc")


def test_content_section_id_filter_and_non_enumeration_failure():
    corpus = Corpus.load()

    single = corpus.execute(
        "get_public_content",
        Content(content_id="public-mcp", section_id="privacy"),
    )
    assert [s["id"] for s in single["data"]["sections"]] == ["privacy"]
    assert single["pagination"]["count"] == 1
    assert single["pagination"]["total_count"] == 1
    assert single["pagination"]["truncated"] is False

    with pytest.raises(InvalidRequest):
        corpus.execute(
            "get_public_content",
            Content(content_id="public-mcp", section_id="no-such-section"),
        )

    server = PublicServer(corpus)
    failure = asyncio.run(
        server.call_tool(
            "get_public_content",
            {"content_id": "public-mcp", "section_id": "secret-missing-section"},
        )
    )
    assert failure.is_error is True
    assert failure.structured_content["status"] == "failed"
    assert (
        failure.structured_content["data"]["error"]
        == "Invalid request or content unavailable"
    )
    assert "secret-missing-section" not in json.dumps(failure.structured_content)


def test_stemming_and_search_guard_rank_one_non_regression():
    assert content_module._tokens("routing routed routes") == ["rout", "rout", "rout"]
    assert content_module._tokens("classes class") == ["class", "class"]
    assert content_module._tokens("creation") == ["crea"]
    # Root < 3 chars is not over-stemmed; -ss is preserved.
    assert content_module._tokens("using ring bed gas boss") == [
        "using",
        "ring",
        "bed",
        "gas",
        "boss",
    ]

    corpus = Corpus.load()
    rank_one = sum(1 for question, ids in QUESTIONS if corpus.rank(question)[0] in ids)
    assert rank_one >= 28


def test_excerpt_runs_only_for_page_and_prefers_prose_with_word_boundaries():
    corpus = Corpus.load()
    calls = []
    real_excerpt = corpus.excerpt

    def tracked_excerpt(item, query):
        calls.append(item.id)
        return real_excerpt(item, query)

    with patch.object(corpus, "excerpt", side_effect=tracked_excerpt):
        result = corpus.execute(
            "search_public_content", Search(query="methodology", limit=2)
        )
    assert len(result["data"]) == 2
    assert len(calls) == 2

    # Word-boundary matching + prose preference over fenced code/Mermaid + <=320 clamp.
    document = json.loads(
        (DATA_ROOT / "public_content.json").read_text(encoding="utf-8")
    )
    approved_ids = json.loads(
        (DATA_ROOT / "approved_ids.json").read_text(encoding="utf-8")
    )
    bundle = {
        "schema_version": 2,
        "snapshot_at": "2026-12-13T21:26:37Z",
        "artifacts": [
            {
                "id": "excerpt-fixture",
                "title": "Excerpt test",
                "url": "https://caskeycoding.com/blog/excerpt-fixture",
                "published_at": "2026-12-01T00:00:00Z",
                "published_at_reason": None,
                "kind": "article",
                "description": "Intro without match. " + ("word " * 40),
                "author": "Eric Caskey",
                "source_name": "Caskey Coding",
                "license": "All rights reserved.",
                "sections": [
                    {
                        "id": "diagram",
                        "title": "Diagram",
                        "text": "```mermaid\ngraph TD\nA[quasar inside code]\n```",
                    },
                    {
                        "id": "prose",
                        "title": "Prose",
                        "text": (
                            "prefixwordquasarword should not match; "
                            + ("filler " * 25)
                            + "Here is a clean prose sentence about quasar telemetry "
                            + ("trailing " * 40)
                        ),
                    },
                ],
                "dataset": None,
                "limitations": [],
            },
            {
                "id": "unbroken-fixture",
                "title": "Unbroken token test",
                "url": "https://caskeycoding.com/blog/unbroken-fixture",
                "published_at": "2026-12-02T00:00:00Z",
                "published_at_reason": None,
                "kind": "article",
                "description": "x" * 500 + " zymurgy " + "y" * 500,
                "author": "Eric Caskey",
                "source_name": "Caskey Coding",
                "license": "All rights reserved.",
                "sections": [
                    {"id": "s1", "title": "S1", "text": "body"},
                ],
                "dataset": None,
                "limitations": [],
            },
        ],
    }
    fixture_corpus = Corpus(document, approved_ids, bundle)

    prose_excerpt = fixture_corpus.excerpt(
        fixture_corpus.items["excerpt-fixture"], "quasar"
    )
    assert len(prose_excerpt) <= 320
    assert "clean prose sentence about quasar telemetry" in prose_excerpt
    assert "graph TD" not in prose_excerpt
    assert prose_excerpt.startswith("…")
    assert prose_excerpt.endswith("…")

    unbroken_excerpt = fixture_corpus.excerpt(
        fixture_corpus.items["unbroken-fixture"], "zymurgy"
    )
    assert len(unbroken_excerpt) <= 320
    assert "zymurgy" in unbroken_excerpt


def test_bundle_absolutize_links_and_trim_whitespace():
    raw = (
        "\n\nSee [post](/blog/a-post), ![img](/blog/a.png), "
        "[abs](https://example.com/x), and [proto](//cdn.example.com/y).\n\n"
        "```markdown\n[keep-relative](/blog/in-code)\n```\n\n"
    )
    rewritten = bundle_module.absolutize_markdown_links(raw)
    assert "[post](https://caskeycoding.com/blog/a-post)" in rewritten
    assert "![img](https://caskeycoding.com/blog/a.png)" in rewritten
    assert "[abs](https://example.com/x)" in rewritten
    assert "[proto](//cdn.example.com/y)" in rewritten
    assert "[keep-relative](/blog/in-code)" in rewritten

    # Committed bundle has no root-relative Markdown links outside code fences
    # and no leading/trailing whitespace in section text.
    committed = json.loads(
        (DATA_ROOT / "content-bundle.json").read_text(encoding="utf-8")
    )
    relative_pattern = re.compile(r"\]\(/(?!/)")
    for artifact in committed["artifacts"]:
        for section in artifact["sections"]:
            text = section["text"]
            assert text == text.strip(), (artifact["id"], section["id"])
            fenced = False
            for line in text.splitlines():
                if line.lstrip().startswith("```"):
                    fenced = not fenced
                    continue
                if not fenced:
                    assert relative_pattern.search(line) is None, (
                        artifact["id"],
                        section["id"],
                        line,
                    )


def test_handler_429_emits_retry_after_and_keeps_exact_body():
    with (
        patch.dict(
            os.environ,
            {"PUBLIC_MCP_ENABLED": "true", "HOST_ALLOWED": "mcp.caskeycoding.com"},
        ),
        patch("public_mcp.handler.admit", return_value=False),
    ):
        resp = handler(event({}), {})

    assert resp["statusCode"] == 429
    assert resp["headers"]["Retry-After"] == "60"
    assert resp["headers"]["cache-control"] == "no-store"
    assert json.loads(resp["body"]) == {"message": "Request unavailable"}
