"""Contract, bundle, telemetry, and link-back tests for public_mcp v1.3.0."""

import asyncio
import json
from pathlib import Path

import pytest

from public_mcp import build, content as content_module, registry, usage_report
from public_mcp.content import Corpus
from public_mcp.server import SERVER_INSTRUCTIONS, PublicServer
from public_mcp.tests.test_search_guard import QUESTIONS

DATA_ROOT = Path(__file__).parents[1] / "data"
EDUCATION_TOOLS = (
    "list_equations",
    "get_equation",
    "calculate_option_greeks",
    "simulate_drawdowns",
    "calculate_implied_volatility",
    "calculate_bootstrap_ci",
    "calculate_shannon_entropy",
)


def test_v130_bundle_counts_and_new_posts():
    bundle = json.loads((DATA_ROOT / "content-bundle.json").read_text(encoding="utf-8"))
    assert bundle["counts"]["posts"] == 89
    assert bundle["counts"]["case_studies"] == 13
    assert len(bundle["artifacts"]) == 102

    corpus = Corpus.load(cache=False)
    assert len(corpus.bundle_ids) == 102
    assert len(corpus.items) == 108
    for slug in (
        "spec-driven-folder-structure-the-work-side",
        "spec-driven-folder-structure-keeping-it-trustworthy",
    ):
        assert slug in corpus.bundle_ids
        assert slug in corpus.items


def test_v130_search_guard_rank_one_at_least_29_of_30(monkeypatch):
    monkeypatch.setattr(content_module, "_labs_catalog_active", lambda: False)
    corpus = Corpus.load()
    rank_one = sum(1 for question, ids in QUESTIONS if corpus.rank(question)[0] in ids)
    assert rank_one >= 29


def test_v130_education_promotion_and_atlas_still_unreleased():
    assert "1.3.0" in [entry["version"] for entry in registry.VERSION_HISTORY]
    assert len(registry.REGISTRY) >= 12
    for name in EDUCATION_TOOLS:
        assert name in registry.REGISTRY
        assert name in registry.TOOL_TITLES
        assert name not in registry.IMPLEMENTED_UNRELEASED
        assert name in usage_report.TOOLS

    atlas_unreleased = (
        "list_atlas_series",
        "get_atlas_series",
        "compare_atlas_series",
    )
    assert set(atlas_unreleased) <= set(registry.IMPLEMENTED_UNRELEASED)
    for atlas_name in atlas_unreleased:
        assert atlas_name not in registry.REGISTRY
    for unreleased_name in registry.IMPLEMENTED_UNRELEASED:
        assert unreleased_name not in registry.REGISTRY

    assert "education.py" in build.RUNTIME_FILES
    assert "list_equations" in SERVER_INSTRUCTIONS
    assert "calculate_shannon_entropy" in SERVER_INSTRUCTIONS


@pytest.mark.parametrize("tool_name", EDUCATION_TOOLS)
def test_v130_usage_report_accepts_education_tools_and_version(tool_name):
    raw = json.dumps(
        {
            "tool": tool_name,
            "version": "1.3.0",
            "outcome": "ok",
            "duration_ms": 1.2,
            "count": 1,
            "telemetry_class": "external",
            "response_bytes": 420,
            "cache_status": "pinned_snapshot",
            "source_age_seconds": None,
            "source_age_reason": "publication_date_unavailable",
        }
    )
    parsed = usage_report.parse_metric(raw)
    assert parsed["tool"] == tool_name
    assert parsed["version"] == "1.3.0"


def test_v130_entropy_explorer_linkback_and_non_reflection():
    server = PublicServer(Corpus.load())

    calc = asyncio.run(
        server.call_tool(
            "calculate_shannon_entropy",
            {"weights": [0.5, 0.25, 0.25], "unit": "bits"},
        )
    )
    assert not calc.is_error
    calc_sources = [
        (s["provider"], s["citation"]) for s in calc.structured_content["sources"]
    ]
    assert (
        "CaskeyCoding interactive Entropy Explorer",
        "https://caskeycoding.com/lab/entropy",
    ) in calc_sources
    assert (
        "CaskeyCoding equation registry (owner-authored)",
        "https://caskeycoding.com/lab/equations",
    ) in calc_sources

    eq = asyncio.run(
        server.call_tool("get_equation", {"equation_id": "shannon-entropy"})
    )
    assert not eq.is_error
    eq_sources = [
        (s["provider"], s["citation"]) for s in eq.structured_content["sources"]
    ]
    assert (
        "CaskeyCoding interactive Entropy Explorer",
        "https://caskeycoding.com/lab/entropy",
    ) in eq_sources

    # Text mode still includes the base explorer URL and never echoes caller text.
    sentinel = "PRIVATE_ENTROPY_LINKBACK_CHECK"
    text_calc = asyncio.run(
        server.call_tool("calculate_shannon_entropy", {"text": sentinel})
    )
    assert not text_calc.is_error
    wire = json.dumps(text_calc.structured_content)
    assert "https://caskeycoding.com/lab/entropy" in wire
    assert sentinel not in wire
