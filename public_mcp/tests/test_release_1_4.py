"""Release contract, registration, packaging, and telemetry tests for public_mcp v1.4.0."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from public_mcp import build, registry, usage_report
from public_mcp.content import Corpus
from public_mcp.server import SERVER_INSTRUCTIONS, PublicServer

CONTACT_TOOLS = ("get_contact_info", "send_contact_message")
MANIFEST_PATH = Path(__file__).parents[1] / "server.json"


def test_v140_version_registration_annotations_and_packaging():
    assert registry.VERSION == "1.5.0"
    assert len(registry.REGISTRY) == 28
    assert "1.4.0" in [entry["version"] for entry in registry.VERSION_HISTORY]
    assert registry.VERSION_HISTORY[-1]["version"] == "1.5.0"
    assert "none are deprecated in 1.5.0" in registry.COMPATIBILITY_POLICY

    for name in CONTACT_TOOLS:
        assert name in registry.REGISTRY
        assert name in registry.TOOL_TITLES
        assert name in usage_report.TOOLS
        assert name not in registry.IMPLEMENTED_UNRELEASED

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

    assert "contact.py" in build.RUNTIME_FILES
    assert "get_contact_info" in SERVER_INSTRUCTIONS
    assert "send_contact_message" in SERVER_INSTRUCTIONS

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["version"] == "1.5.0"
    assert len(manifest["description"]) <= 100

    server = PublicServer(Corpus.load())
    listed = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert len(listed) == 28
    assert listed["get_contact_info"].annotations.read_only_hint is True
    assert listed["get_contact_info"].annotations.destructive_hint is False
    assert listed["get_contact_info"].annotations.idempotent_hint is True
    assert listed["get_contact_info"].annotations.open_world_hint is False

    assert listed["send_contact_message"].annotations.read_only_hint is False
    assert listed["send_contact_message"].annotations.destructive_hint is False
    assert listed["send_contact_message"].annotations.idempotent_hint is False
    assert listed["send_contact_message"].annotations.open_world_hint is True


@pytest.mark.parametrize("version", ("1.4.0", "1.4.1"))
@pytest.mark.parametrize("tool_name", CONTACT_TOOLS)
def test_v140_usage_report_accepts_contact_tools_and_version(tool_name, version):
    raw = json.dumps(
        {
            "tool": tool_name,
            "version": version,
            "outcome": "ok",
            "duration_ms": 14.5,
            "count": 1,
            "telemetry_class": "external",
            "response_bytes": 512,
            "cache_status": "pinned_snapshot",
            "source_age_seconds": None,
            "source_age_reason": "publication_date_unavailable",
        }
    )
    parsed = usage_report.parse_metric(raw)
    assert parsed["tool"] == tool_name
    assert parsed["version"] == version
