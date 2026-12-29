"""Lockstep, schema-shape, and Spec 030 copy checks for public_mcp/server.json."""

import json
import re
from pathlib import Path

from public_mcp import registry
from public_mcp.server import SERVER_ICONS, SERVER_TITLE, SERVER_WEBSITE_URL
from public_mcp.tests.test_content_bundle import EXPLICIT_SELECTION_WORDING

MANIFEST_PATH = Path(__file__).parents[1] / "server.json"
EXPECTED_SCHEMA = (
    "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
)
EXPECTED_NAME = "com.caskeycoding/public-mcp"
EXPECTED_REMOTE_URL = "https://mcp.caskeycoding.com/mcp"
SERVER_NAME_PATTERN = re.compile(
    r"^[a-zA-Z0-9][a-zA-Z0-9.-]*[a-zA-Z0-9]/[a-zA-Z0-9][a-zA-Z0-9._-]*[a-zA-Z0-9]$"
)
ICON_SIZE_PATTERN = re.compile(r"^(\d+x\d+|any)$")
VALID_ICON_MIME_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/svg+xml",
    "image/webp",
}
RETIRED_OR_DISALLOWED_TERMS = (
    "caskey engineering",
    "caskey coding llc",
    "caskey coding, llc",
    "independent engineering practice",
    "independent practice",
    "my practice",
    "workflow assessment",
    "implementation pilot",
    "founder",
    "principal engineer",
    "cutting-edge",
    "world-class",
    "passionate",
    "thought leader",
    "thought leadership",
)


def _load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_server_manifest_matches_registry_and_server_metadata():
    manifest = _load_manifest()
    assert manifest["$schema"] == EXPECTED_SCHEMA
    assert manifest["name"] == EXPECTED_NAME
    assert 3 <= len(manifest["name"]) <= 200
    assert SERVER_NAME_PATTERN.match(manifest["name"])

    assert manifest["version"] == registry.VERSION
    assert manifest["version"] != "latest"

    assert manifest["title"] == SERVER_TITLE
    assert 1 <= len(manifest["title"]) <= 100

    description = manifest["description"]
    assert 1 <= len(description) <= 100
    assert "Eric Caskey" in description
    assert "caskeycoding.com" in description

    assert manifest["websiteUrl"] == SERVER_WEBSITE_URL
    assert manifest["websiteUrl"].startswith("https://")

    # Sanitized standalone public mirror repo (private backend stays private, PUBMCP-20).
    assert manifest["repository"] == {
        "url": "https://github.com/CaskeyCoding/caskeycoding-public-mcp",
        "source": "github",
    }
    assert "packages" not in manifest

    remotes = manifest["remotes"]
    assert remotes == [
        {
            "type": "streamable-http",
            "url": EXPECTED_REMOTE_URL,
        }
    ]

    icons = manifest["icons"]
    assert len(icons) == len(SERVER_ICONS)
    for manifest_icon, server_icon in zip(icons, SERVER_ICONS, strict=True):
        assert manifest_icon["src"] == server_icon.src
        assert manifest_icon["src"].startswith("https://caskeycoding.com/")
        assert len(manifest_icon["src"]) <= 255
        assert manifest_icon["mimeType"] == server_icon.mime_type
        assert manifest_icon["mimeType"] in VALID_ICON_MIME_TYPES
        assert manifest_icon["sizes"] == list(server_icon.sizes)
        assert all(ICON_SIZE_PATTERN.match(size) for size in manifest_icon["sizes"])

    # Official MCP Registry compact JSON limit is 131,072 bytes (128 KiB).
    compact = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    assert len(compact) <= 131_072


def test_server_manifest_respects_spec_030_and_hides_unreleased_tools():
    raw = MANIFEST_PATH.read_text(encoding="utf-8")
    lowered = raw.lower()
    for term in RETIRED_OR_DISALLOWED_TERMS:
        assert term not in lowered, term
    assert EXPLICIT_SELECTION_WORDING.search(raw) is None

    unreleased = (
        registry.HELD_INITIAL + registry.IMPLEMENTED_UNRELEASED + registry.LATER
    )
    for tool_name in unreleased:
        assert tool_name not in raw, tool_name
