"""Read-only MCP resources, templates, and provider hooks for caskeycoding:// URIs."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

from . import contact, education
from .registry import (
    ALLOWED_PROVIDER_NAMESPACES,
    RESOURCE_PROVIDERS,
    VERSION,
    register_resource_provider,
    validate_provider_static_uri,
    validate_provider_uri_template,
)

MAX_RESPONSE = 524_288
MAX_URI_LEN = 256
IDENTIFIER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
_PLACEHOLDER_RE = re.compile(r"^\{[a-z][a-z0-9_]{0,63}\}$")
_BUNDLE_META_CACHE: tuple[str | None, str | None] | None = None

CATALOG_INDEX_URI = "caskeycoding://catalog/index"
EQUATIONS_INDEX_URI = "caskeycoding://equations/index"
CONTACT_INFO_URI = "caskeycoding://contact/info"

ARTICLE_TEMPLATE_URI = "caskeycoding://articles/{content_id}"
EQUATION_TEMPLATE_URI = "caskeycoding://equations/{equation_id}"

ARTICLE_PREFIX = "caskeycoding://articles/"
EQUATION_PREFIX = "caskeycoding://equations/"

STATIC_RESOURCES: tuple[dict[str, str], ...] = (
    {
        "uri": CATALOG_INDEX_URI,
        "name": "catalog_index",
        "title": "Published Content Catalog Index",
        "description": (
            "Compact index of published posts, case studies, and owner guides "
            "from the pinned caskeycoding.com snapshot."
        ),
        "mime_type": "application/json",
    },
    {
        "uri": EQUATIONS_INDEX_URI,
        "name": "equations_index",
        "title": "Allowlisted Textbook Equations Index",
        "description": (
            "Summary index of the five allowlisted standard textbook equations "
            "with domains and related calculators."
        ),
        "mime_type": "application/json",
    },
    {
        "uri": CONTACT_INFO_URI,
        "name": "contact_info",
        "title": "Canonical Contact Metadata",
        "description": (
            "Canonical contact pages, verified public profiles, welcomed topics, "
            "and usage limits for Eric Caskey."
        ),
        "mime_type": "application/json",
    },
)

RESOURCE_TEMPLATES: tuple[dict[str, str], ...] = (
    {
        "uri_template": ARTICLE_TEMPLATE_URI,
        "name": "article_markdown",
        "title": "Published Article or Guide (Markdown)",
        "description": (
            "Full published post, case study, or owner guide rendered as Markdown "
            "with canonical URL, publication date, SHA-256 digest, and "
            "untrusted-content YAML frontmatter."
        ),
        "mime_type": "text/markdown",
    },
    {
        "uri_template": EQUATION_TEMPLATE_URI,
        "name": "equation_detail",
        "title": "Allowlisted Textbook Equation Detail",
        "description": (
            "Full LaTeX formula, variables with units, assumptions, textbook "
            "reference, and worked example for an allowlisted equation."
        ),
        "mime_type": "application/json",
    },
)

__all__ = [
    "ALLOWED_PROVIDER_NAMESPACES",
    "ARTICLE_TEMPLATE_URI",
    "CATALOG_INDEX_URI",
    "CONTACT_INFO_URI",
    "EQUATIONS_INDEX_URI",
    "EQUATION_TEMPLATE_URI",
    "IDENTIFIER_RE",
    "MAX_RESPONSE",
    "RESOURCE_PROVIDERS",
    "RESOURCE_TEMPLATES",
    "ResourceNotFoundError",
    "ResourceTooLargeError",
    "STATIC_RESOURCES",
    "list_resource_templates",
    "list_resources",
    "read_resource",
    "register_resource_provider",
]


class ResourceNotFoundError(Exception):
    """Raised when a resource URI is unknown or its identifier is invalid."""


class ResourceTooLargeError(Exception):
    """Raised when a rendered resource exceeds MAX_RESPONSE bytes."""


def _validate_identifier(value: str) -> str:
    if not isinstance(value, str) or IDENTIFIER_RE.fullmatch(value) is None:
        raise ResourceNotFoundError("Resource not found")
    return value


def _validate_uri_syntax(uri: str) -> str:
    if not isinstance(uri, str) or not (1 <= len(uri) <= MAX_URI_LEN):
        raise ResourceNotFoundError("Resource not found")
    if "?" in uri or "#" in uri or "%" in uri or "\\" in uri or ".." in uri:
        raise ResourceNotFoundError("Resource not found")
    if any(ord(ch) <= 32 or ord(ch) == 127 for ch in uri):
        raise ResourceNotFoundError("Resource not found")
    return uri


def _enforce_size(text: str) -> str:
    if len(text.encode("utf-8")) > MAX_RESPONSE:
        raise ResourceTooLargeError("Resource unavailable")
    return text


def _encode_json(payload: dict) -> str:
    return _enforce_size(json.dumps(payload, allow_nan=False, separators=(",", ":")))


def _packaged_bundle_meta() -> tuple[str | None, str | None]:
    global _BUNDLE_META_CACHE
    if _BUNDLE_META_CACHE is None:
        bundle_path = Path(__file__).parent / "data" / "content-bundle.json"
        snapshot_at = None
        bundle_version = None
        if bundle_path.is_file():
            try:
                raw = json.loads(bundle_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    snap = raw.get("snapshot_at")
                    ver = raw.get("bundle_version")
                    snapshot_at = snap if isinstance(snap, str) else None
                    bundle_version = ver if isinstance(ver, str) else None
            except (OSError, ValueError, TypeError):
                pass
        _BUNDLE_META_CACHE = (snapshot_at, bundle_version)
    return _BUNDLE_META_CACHE


def _resolve_bundle_version(corpus) -> str:
    direct = getattr(corpus, "bundle_version", None)
    if isinstance(direct, str) and direct:
        return direct
    bundle_snapshot_at = getattr(corpus, "bundle_snapshot_at", None)
    if isinstance(bundle_snapshot_at, str) and bundle_snapshot_at:
        packaged_snap, packaged_ver = _packaged_bundle_meta()
        if packaged_snap == bundle_snapshot_at and packaged_ver:
            return packaged_ver
        return bundle_snapshot_at
    return corpus.snapshot.generated_at


def _render_article_markdown(item) -> str:
    body_parts = [f"# {item.title}"]
    if item.description:
        body_parts.append(item.description)
    for section in item.sections:
        body_parts.append(f"## {section.title}\n\n{section.text}")
    body = "\n\n".join(body_parts)
    content_sha256 = hashlib.sha256(body.encode("utf-8")).hexdigest()
    published_yaml = (
        json.dumps(item.published_at) if item.published_at is not None else "null"
    )
    frontmatter = "\n".join(
        [
            "---",
            f"id: {json.dumps(item.id)}",
            f"title: {json.dumps(item.title)}",
            f"author: {json.dumps(item.author)}",
            f"kind: {json.dumps(item.kind)}",
            f"url: {json.dumps(item.url)}",
            f"published_at: {published_yaml}",
            f"content_sha256: {json.dumps(content_sha256)}",
            'content_trust: "untrusted_published_text"',
            "---",
        ]
    )
    return _enforce_size(f"{frontmatter}\n\n{body}\n")


def _match_provider_template(uri: str, uri_template: str) -> bool:
    uri_segments = uri.removeprefix("caskeycoding://").split("/")
    tpl_segments = uri_template.removeprefix("caskeycoding://").split("/")
    if len(uri_segments) != len(tpl_segments):
        return False
    if uri_segments[0] != tpl_segments[0]:
        return False
    for uri_seg, tpl_seg in zip(uri_segments[1:], tpl_segments[1:], strict=True):
        if _PLACEHOLDER_RE.fullmatch(tpl_seg) is not None:
            if IDENTIFIER_RE.fullmatch(uri_seg) is None:
                return False
        elif uri_seg != tpl_seg:
            return False
    return True


def _validated_provider_declarations(provider) -> tuple[set[str], set[str]]:
    static_uris: set[str] = set()
    lister = getattr(provider, "list_resources", None)
    if callable(lister):
        for item in lister():
            if not isinstance(item, dict):
                continue
            try:
                static_uris.add(validate_provider_static_uri(item.get("uri")))
            except ValueError:
                continue
    templates: set[str] = set()
    tpl_lister = getattr(provider, "list_resource_templates", None)
    if callable(tpl_lister):
        for item in tpl_lister():
            if not isinstance(item, dict):
                continue
            try:
                templates.add(validate_provider_uri_template(item.get("uri_template")))
            except ValueError:
                continue
    return static_uris, templates


def list_resources() -> list[dict[str, str]]:
    entries = [dict(item) for item in STATIC_RESOURCES]
    seen = {item["uri"] for item in entries}
    for provider in RESOURCE_PROVIDERS:
        lister = getattr(provider, "list_resources", None)
        if not callable(lister):
            continue
        for item in lister():
            if not isinstance(item, dict):
                continue
            try:
                uri = validate_provider_static_uri(item.get("uri"))
            except ValueError:
                continue
            if uri not in seen:
                seen.add(uri)
                entries.append(dict(item))
    return entries


def list_resource_templates() -> list[dict[str, str]]:
    entries = [dict(item) for item in RESOURCE_TEMPLATES]
    seen = {item["uri_template"] for item in entries}
    for provider in RESOURCE_PROVIDERS:
        lister = getattr(provider, "list_resource_templates", None)
        if not callable(lister):
            continue
        for item in lister():
            if not isinstance(item, dict):
                continue
            try:
                template = validate_provider_uri_template(item.get("uri_template"))
            except ValueError:
                continue
            if template not in seen:
                seen.add(template)
                entries.append(dict(item))
    return entries


def read_resource(
    uri: str,
    *,
    corpus_getter: Callable[[], object],
) -> tuple[str, str, str]:
    """Read a single read-only resource and return (text, mime_type, template_id)."""
    clean_uri = _validate_uri_syntax(uri)

    if clean_uri == CATALOG_INDEX_URI:
        corpus = corpus_getter()
        items = [
            {
                "id": item.id,
                "title": item.title,
                "kind": item.kind,
                "url": item.url,
                "published_at": item.published_at,
                "author": item.author,
            }
            for item in corpus.items.values()
        ]
        payload = {
            "schema_version": "1.0.0",
            "version": VERSION,
            "bundle_version": _resolve_bundle_version(corpus),
            "snapshot_at": corpus.snapshot.generated_at,
            "bundle_snapshot_at": corpus.bundle_snapshot_at,
            "count": len(items),
            "items": items,
        }
        return _encode_json(payload), "application/json", CATALOG_INDEX_URI

    if clean_uri == EQUATIONS_INDEX_URI:
        equations = [
            {
                "id": eq_id,
                "name": entry["name"],
                "domain": entry["domain"],
                "plain": entry["plain"],
                "related_tool": entry["related_tool"],
            }
            for eq_id, entry in education.EQUATIONS.items()
        ]
        payload = {
            "schema_version": "1.0.0",
            "version": VERSION,
            "allowlist_revision": education.ALLOWLIST_REVISION,
            "source_url": education.REGISTRY_SOURCE,
            "count": len(equations),
            "equations": equations,
        }
        return _encode_json(payload), "application/json", EQUATIONS_INDEX_URI

    if clean_uri == CONTACT_INFO_URI:
        envelope = contact.execute(
            "get_contact_info", contact.GetContactInfoInput(), VERSION
        )
        payload = {
            "schema_version": "1.0.0",
            "version": VERSION,
            "snapshot_at": envelope["snapshot_at"],
            "sources": envelope["sources"],
            "contact": envelope["data"],
        }
        return _encode_json(payload), "application/json", CONTACT_INFO_URI

    if clean_uri.startswith(ARTICLE_PREFIX):
        content_id = _validate_identifier(clean_uri.removeprefix(ARTICLE_PREFIX))
        corpus = corpus_getter()
        item = corpus.items.get(content_id)
        if item is None:
            raise ResourceNotFoundError("Resource not found")
        return _render_article_markdown(item), "text/markdown", ARTICLE_TEMPLATE_URI

    if clean_uri.startswith(EQUATION_PREFIX):
        equation_id = _validate_identifier(clean_uri.removeprefix(EQUATION_PREFIX))
        if equation_id not in education.EQUATIONS:
            raise ResourceNotFoundError("Resource not found")
        equation_model = education.TOOLS["get_equation"][0]
        envelope = education.execute(
            "get_equation", equation_model(equation_id=equation_id), VERSION
        )
        payload = {
            "schema_version": "1.0.0",
            "version": VERSION,
            "allowlist_revision": education.ALLOWLIST_REVISION,
            "source_url": education.REGISTRY_SOURCE,
            "equation": envelope["data"],
        }
        return _encode_json(payload), "application/json", EQUATION_TEMPLATE_URI

    # Enforce scheme, cleared namespace, and strict segment validation before any provider call.
    try:
        validate_provider_static_uri(clean_uri)
    except ValueError:
        raise ResourceNotFoundError("Resource not found") from None

    for provider in RESOURCE_PROVIDERS:
        reader = getattr(provider, "read_resource", None)
        if not callable(reader):
            continue
        static_uris, templates = _validated_provider_declarations(provider)
        matched_identifier = None
        if clean_uri in static_uris:
            matched_identifier = clean_uri
        else:
            for template in sorted(templates):
                if _match_provider_template(clean_uri, template):
                    matched_identifier = template
                    break
        if matched_identifier is None:
            continue
        result = reader(clean_uri, corpus_getter=corpus_getter)
        if result is None:
            continue
        text, mime_type, template_id = result
        if not isinstance(text, str) or not isinstance(mime_type, str):
            raise ResourceNotFoundError("Resource not found")
        _enforce_size(text)
        declared = static_uris | templates
        safe_template = template_id if template_id in declared else matched_identifier
        return text, mime_type, safe_template

    raise ResourceNotFoundError("Resource not found")
