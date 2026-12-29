"""Probe the deployed public MCP endpoint without external dependencies."""

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from public_mcp import registry  # noqa: E402

DEFAULT_QUERY = "public MCP"
DEFAULT_EXPECT_ID = "public-mcp"
DEFAULT_GET_ID = "public-mcp"
_URL_PREFIX = "https://caskeycoding.com/"
_ARTIFACT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ProbeError(Exception):
    pass


def _post(url, method, params, request_id, timeout, protocol_version=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "caskeycoding-public-mcp-probe/1",
    }
    if protocol_version is not None:
        headers["MCP-Protocol-Version"] = protocol_version
    request = urllib.request.Request(
        url,
        data=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        ).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ProbeError(f"HTTP {response.status}")
            try:
                payload = json.loads(response.read())
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ProbeError("non-JSON body") from None
    except urllib.request.HTTPError as exc:
        raise ProbeError(f"HTTP {exc.code}") from None
    except urllib.request.URLError:
        raise ProbeError("URLError") from None
    if not isinstance(payload, dict):
        raise ProbeError("JSON-RPC response is not an object")
    if "error" in payload:
        raise ProbeError("JSON-RPC error")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ProbeError("missing result")
    return result


def _structured_content(result):
    if result.get("isError") is True:
        raise ProbeError("tool returned isError")
    content = result.get("structuredContent")
    if not isinstance(content, dict) or content.get("status") != "ok":
        raise ProbeError("structuredContent status is not ok")
    return content


def compute_artifact_digest(content_data: dict) -> str:
    """Hash the canonical artifact shared by bundles and get_public_content.

    The canonical value is {"id": data["id"], "published_at":
    data.get("published_at"), "sections": [{"id": s["id"], "title":
    s.get("title"), "text": s["text"]} for s in data["sections"]]}. It is
    serialized with json.dumps(sort_keys=True, separators=(",", ":"),
    ensure_ascii=False), encoded as UTF-8, and hashed with SHA-256. Envelope
    metadata, mode, description, retrieved_at, and pagination are excluded so
    an offline bundle digest matches a fully paginated live artifact.
    """
    sections = content_data["sections"]
    if not isinstance(sections, list):
        raise ValueError("sections must be a list")
    canonical = {
        "id": content_data["id"],
        "published_at": content_data.get("published_at"),
        "sections": [
            {
                "id": section["id"],
                "title": section.get("title"),
                "text": section["text"],
            }
            for section in sections
        ],
    }
    serialized = json.dumps(
        canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _fetch_artifact_pages(
    url,
    content_id,
    timeout,
    protocol_version,
    next_request_id,
    max_pages,
):
    all_sections = []
    published_at = None
    cursor = None
    pages = 0
    while True:
        arguments = {"content_id": content_id, "limit": 50}
        if cursor:
            arguments["cursor"] = cursor
        request_id = next_request_id[0]
        next_request_id[0] += 1
        result = _post(
            url,
            "tools/call",
            {"name": "get_public_content", "arguments": arguments},
            request_id,
            timeout,
            protocol_version,
        )
        content = _structured_content(result)
        data = content.get("data")
        if not isinstance(data, dict) or data.get("id") != content_id:
            raise ProbeError("wrong content id")
        sections = data.get("sections")
        if not isinstance(sections, list):
            raise ProbeError("missing sections")
        if pages == 0:
            published_at = data.get("published_at")
        all_sections.extend(sections)
        pages += 1

        pagination = content.get("pagination")
        next_cursor = (
            pagination.get("next_cursor") if isinstance(pagination, dict) else None
        )
        if not next_cursor:
            break
        if not isinstance(next_cursor, str) or len(next_cursor) > 512:
            raise ProbeError("invalid next cursor")
        if pages + 1 > max_pages:
            raise ProbeError("too many pages")
        cursor = next_cursor

    return {
        "id": content_id,
        "published_at": published_at,
        "sections": all_sections,
    }


def fetch_artifact_content(
    url,
    content_id,
    timeout,
    protocol_version,
    start_request_id=100,
    max_pages=20,
) -> dict:
    return _fetch_artifact_pages(
        url,
        content_id,
        timeout,
        protocol_version,
        [start_request_id],
        max_pages,
    )


def parse_expected_digests(pairs: list[str] | None) -> dict[str, str] | None:
    if not pairs:
        return None
    expected_digests = {}
    for entry in pairs:
        if not isinstance(entry, str) or entry.count("=") != 1:
            raise ValueError("invalid --expect-sha256 entry")
        artifact_id, expected = entry.split("=")
        if not _ARTIFACT_ID_PATTERN.fullmatch(
            artifact_id
        ) or not _SHA256_PATTERN.fullmatch(expected):
            raise ValueError("invalid --expect-sha256 entry")
        if artifact_id in expected_digests:
            raise ValueError("duplicate artifact id in --expect-sha256")
        expected_digests[artifact_id] = expected
    return expected_digests


def _valid_expected_digests(expected_sha256):
    if expected_sha256 is None:
        return True
    if not isinstance(expected_sha256, dict):
        return False
    return all(
        isinstance(artifact_id, str)
        and _ARTIFACT_ID_PATTERN.fullmatch(artifact_id)
        and isinstance(expected, str)
        and _SHA256_PATTERN.fullmatch(expected)
        for artifact_id, expected in expected_sha256.items()
    )


def _reason(exc):
    if isinstance(exc, ProbeError):
        return str(exc)
    return type(exc).__name__


def run(
    url,
    expect_version,
    search_query,
    expect_id,
    get_id,
    timeout,
    out=print,
    expect_sha256=None,
) -> int:
    if not _valid_expected_digests(expect_sha256):
        out("FAIL artifact-freshness: invalid expected digest configuration")
        return 1
    try:
        result = _post(
            url,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {
                    "name": "caskeycoding-public-mcp-probe",
                    "version": "1",
                },
            },
            1,
            timeout,
        )
        server_info = result.get("serverInfo")
        if not isinstance(server_info, dict):
            raise ProbeError("missing serverInfo")
        if server_info.get("name") != "CaskeyCoding public MCP":
            raise ProbeError("wrong server name")
        if server_info.get("version") != expect_version:
            raise ProbeError("wrong server version")
        protocol_version = result.get("protocolVersion")
        if not isinstance(protocol_version, str) or not protocol_version:
            raise ProbeError("missing protocolVersion")
    except Exception as exc:
        out(f"FAIL initialize: {_reason(exc)}")
        for check in ("tools/list", "search", "get"):
            out(f"FAIL {check}: skipped after initialize failure")
        if expect_sha256:
            for artifact_id in sorted(expect_sha256):
                out(
                    f"FAIL artifact-freshness {artifact_id}: skipped after initialize failure"
                )
        return 1
    out("PASS initialize")
    passed = True

    try:
        result = _post(url, "tools/list", {}, 2, timeout, protocol_version)
        tools = result.get("tools")
        if not isinstance(tools, list):
            raise ProbeError("missing tools list")
        names = {
            tool.get("name")
            for tool in tools
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        }
        expected = set(registry.REGISTRY)
        if names != expected:
            missing = sorted(expected - names)
            unexpected = sorted(names - expected)
            details = []
            if missing:
                details.append(f"missing: {', '.join(missing)}")
            if unexpected:
                details.append(f"unexpected: {', '.join(unexpected)}")
            raise ProbeError("; ".join(details))
    except Exception as exc:
        passed = False
        out(f"FAIL tools/list: {_reason(exc)}")
    else:
        out("PASS tools/list")

    try:
        result = _post(
            url,
            "tools/call",
            {"name": "search_public_content", "arguments": {"query": search_query}},
            3,
            timeout,
            protocol_version,
        )
        content = _structured_content(result)
        rows = content.get("data")
        if not isinstance(rows, list) or not any(
            isinstance(row, dict)
            and row.get("id") == expect_id
            and isinstance(row.get("url"), str)
            and row["url"].startswith(_URL_PREFIX)
            for row in rows
        ):
            raise ProbeError("expected search result not found")
    except Exception as exc:
        passed = False
        out(f"FAIL search: {_reason(exc)}")
    else:
        out("PASS search")

    try:
        result = _post(
            url,
            "tools/call",
            {"name": "get_public_content", "arguments": {"content_id": get_id}},
            4,
            timeout,
            protocol_version,
        )
        content = _structured_content(result)
        data = content.get("data")
        if not isinstance(data, dict):
            raise ProbeError("missing content data")
        if data.get("id") != get_id:
            raise ProbeError("wrong content id")
        if not isinstance(data.get("url"), str) or not data["url"].startswith(
            _URL_PREFIX
        ):
            raise ProbeError("wrong content url")
        sections = data.get("sections")
        if (
            not isinstance(sections, list)
            or not sections
            or not isinstance(sections[0], dict)
            or not isinstance(sections[0].get("text"), str)
            or not sections[0]["text"]
        ):
            raise ProbeError("missing section text")
    except Exception as exc:
        passed = False
        out(f"FAIL get: {_reason(exc)}")
    else:
        out("PASS get")

    if expect_sha256:
        next_request_id = [10]
        for artifact_id, expected_hex in sorted(expect_sha256.items()):
            try:
                merged = _fetch_artifact_pages(
                    url,
                    artifact_id,
                    timeout,
                    protocol_version,
                    next_request_id,
                    20,
                )
                actual = compute_artifact_digest(merged)
                if actual != expected_hex:
                    passed = False
                    out(f"FAIL artifact-freshness {artifact_id}: digest mismatch")
                else:
                    out(f"PASS artifact-freshness {artifact_id}")
            except Exception as exc:
                passed = False
                out(f"FAIL artifact-freshness {artifact_id}: {_reason(exc)}")

    return 0 if passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://mcp.caskeycoding.com/mcp")
    parser.add_argument("--expect-version", default=registry.VERSION)
    parser.add_argument("--search-query", default=DEFAULT_QUERY)
    parser.add_argument("--expect-id", default=DEFAULT_EXPECT_ID)
    parser.add_argument("--get-id", default=DEFAULT_GET_ID)
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument(
        "--expect-sha256",
        action="append",
        default=None,
        metavar="ID=SHA256",
        help=(
            "Repeatable expected canonical digest (content_id=64 lowercase hex "
            "sha256) from the published revision; probes each artifact with full "
            "pagination."
        ),
    )
    args = parser.parse_args(argv)
    try:
        expected_digests = parse_expected_digests(args.expect_sha256)
    except ValueError as exc:
        parser.error(str(exc))
    return run(
        args.url,
        args.expect_version,
        args.search_query,
        args.expect_id,
        args.get_id,
        args.timeout,
        expect_sha256=expected_digests,
    )


if __name__ == "__main__":
    sys.exit(main())
