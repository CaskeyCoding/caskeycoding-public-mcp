import copy
import hashlib
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from public_mcp import registry

PROTOCOL_VERSION = "2025-06-18"
SCRIPT = Path(__file__).parents[1] / "tools" / "probe_live.py"
SPEC = importlib.util.spec_from_file_location("probe_live", SCRIPT)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


def envelope(request, result):
    return {"jsonrpc": "2.0", "id": request["id"], "result": result}


def canned_response(request):
    if request["method"] == "initialize":
        return envelope(
            request,
            {
                "capabilities": {},
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": {
                    "name": "CaskeyCoding public MCP",
                    "version": registry.VERSION,
                },
            },
        )
    if request["method"] == "tools/list":
        return envelope(
            request, {"tools": [{"name": name} for name in registry.REGISTRY]}
        )
    tool_name = request["params"]["name"]
    if tool_name == "search_public_content":
        return envelope(
            request,
            {
                "isError": False,
                "structuredContent": {
                    "status": "ok",
                    "data": [
                        {
                            "id": "public-mcp",
                            "url": "https://caskeycoding.com/writing/public-mcp",
                        }
                    ],
                },
            },
        )
    if tool_name == "get_public_content":
        return envelope(
            request,
            {
                "isError": False,
                "structuredContent": {
                    "status": "ok",
                    "data": {
                        "id": "public-mcp",
                        "url": "https://caskeycoding.com/writing/public-mcp",
                        "sections": [{"text": "Public MCP release notes."}],
                    },
                },
            },
        )
    raise AssertionError(f"unexpected tool: {tool_name}")


@pytest.fixture
def server_factory():
    running = []

    def start(overrides=None):
        overrides = overrides or {}
        state = SimpleNamespace(requests=[], headers=[])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                state.requests.append(request)
                state.headers.append(
                    {key.lower(): value for key, value in self.headers.items()}
                )
                key = request["method"]
                if key == "tools/call":
                    key = request["params"]["name"]
                status = 200
                response = overrides.get(key, canned_response(request))
                if callable(response):
                    response = response(request)
                response = copy.deepcopy(response)
                if isinstance(response, tuple):
                    status, response = response
                body = json.dumps(response).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        running.append((server, worker))
        state.url = f"http://127.0.0.1:{server.server_port}/mcp"
        return state

    yield start
    for server, worker in running:
        server.shutdown()
        server.server_close()
        worker.join()


def run_probe(server):
    lines = []
    status = probe.run(
        server.url,
        registry.VERSION,
        "public MCP",
        "public-mcp",
        "public-mcp",
        2,
        out=lines.append,
    )
    return status, lines


def test_all_correct(server_factory):
    status, lines = run_probe(server_factory())
    assert status == 0
    assert lines == [
        "PASS initialize",
        "PASS tools/list",
        "PASS search",
        "PASS get",
    ]


def test_wrong_server_version(server_factory):
    response = canned_response({"id": 1, "method": "initialize"})
    response["result"]["serverInfo"]["version"] = "wrong"
    status, lines = run_probe(server_factory({"initialize": response}))
    assert status == 1
    assert lines[0] == "FAIL initialize: wrong server version"


@pytest.mark.parametrize("extra", [False, True], ids=["missing", "extra"])
def test_registry_name_mismatch(server_factory, extra):
    names = list(registry.REGISTRY)
    if extra:
        names.append("unexpected_tool")
    else:
        names.pop()
    response = envelope({"id": 2}, {"tools": [{"name": name} for name in names]})
    status, lines = run_probe(server_factory({"tools/list": response}))
    assert status == 1
    assert lines[1].startswith("FAIL tools/list:")
    assert ("unexpected:" in lines[1]) == extra
    assert ("missing:" in lines[1]) != extra


def test_search_without_expected_id(server_factory):
    response = canned_response(
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "search_public_content"},
        }
    )
    response["result"]["structuredContent"]["data"][0]["id"] = "another-id"
    status, lines = run_probe(server_factory({"search_public_content": response}))
    assert status == 1
    assert lines[2] == "FAIL search: expected search result not found"


def test_search_row_with_wrong_host_url(server_factory):
    response = canned_response(
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "search_public_content"},
        }
    )
    response["result"]["structuredContent"]["data"][0]["url"] = (
        "https://example.com/blog/x"
    )
    status, lines = run_probe(server_factory({"search_public_content": response}))
    assert status == 1
    assert lines[2] == "FAIL search: expected search result not found"


def test_search_is_error(server_factory):
    response = canned_response(
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "search_public_content"},
        }
    )
    response["result"]["isError"] = True
    status, lines = run_probe(server_factory({"search_public_content": response}))
    assert status == 1
    assert lines[2] == "FAIL search: tool returned isError"


def test_get_with_empty_sections(server_factory):
    response = canned_response(
        {
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_public_content"},
        }
    )
    response["result"]["structuredContent"]["data"]["sections"] = []
    status, lines = run_probe(server_factory({"get_public_content": response}))
    assert status == 1
    assert lines[3] == "FAIL get: missing section text"


def test_get_with_empty_first_section_text(server_factory):
    response = canned_response(
        {
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_public_content"},
        }
    )
    response["result"]["structuredContent"]["data"]["sections"] = [
        {"id": "s", "title": "S", "text": ""}
    ]
    status, lines = run_probe(server_factory({"get_public_content": response}))
    assert status == 1
    assert lines[3] == "FAIL get: missing section text"


def test_get_with_wrong_host_url(server_factory):
    response = canned_response(
        {
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_public_content"},
        }
    )
    response["result"]["structuredContent"]["data"]["url"] = "https://example.com/mcp"
    status, lines = run_probe(server_factory({"get_public_content": response}))
    assert status == 1
    assert lines[3] == "FAIL get: wrong content url"


def test_http_500_on_initialize_skips_remaining_checks(server_factory):
    server = server_factory({"initialize": (500, {"error": "private response"})})
    status, lines = run_probe(server)
    assert status == 1
    assert lines[0] == "FAIL initialize: HTTP 500"
    assert lines[1:] == [
        f"FAIL {check}: skipped after initialize failure"
        for check in ("tools/list", "search", "get")
    ]
    assert all("private response" not in line for line in lines)


def test_json_rpc_error_on_tools_list(server_factory):
    response = {
        "jsonrpc": "2.0",
        "id": 2,
        "error": {"code": -32601, "message": "private response"},
    }
    status, lines = run_probe(server_factory({"tools/list": response}))
    assert status == 1
    assert lines[1] == "FAIL tools/list: JSON-RPC error"
    assert all("private response" not in line for line in lines)


def test_protocol_version_header_follows_initialize(server_factory):
    server = server_factory()
    status, _ = run_probe(server)
    assert status == 0
    assert [headers.get("mcp-protocol-version") for headers in server.headers] == [
        None,
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
    ]


def test_script_runs_from_any_working_directory(tmp_path):
    # Runs the file as a script, the way the deploy gate calls it; an import
    # path bug is invisible to the in-process tests above.
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def offline_digest(artifact):
    canonical = {
        "id": artifact["id"],
        "published_at": artifact["published_at"],
        "sections": [
            {"id": section["id"], "title": section["title"], "text": section["text"]}
            for section in artifact["sections"]
        ],
    }
    return hashlib.sha256(
        json.dumps(
            canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()


def content_response(
    request,
    content_id,
    sections,
    published_at="2026-12-26T00:00:00Z",
    pagination=None,
):
    structured = {
        "status": "ok",
        "data": {
            "id": content_id,
            "title": "Published guide",
            "description": "A published guide.",
            "author": "Caskey",
            "published_at": published_at,
            "url": f"https://caskeycoding.com/writing/{content_id}",
            "sections": sections,
            "mode": "published_text",
        },
    }
    if pagination is not None:
        structured["pagination"] = pagination
    return envelope(request, {"isError": False, "structuredContent": structured})


def run_digest_probe(server, expected):
    lines = []
    status = probe.run(
        server.url,
        registry.VERSION,
        "public MCP",
        "public-mcp",
        "public-mcp",
        2,
        out=lines.append,
        expect_sha256=expected,
    )
    return status, lines


def test_compute_artifact_digest_matches_bundle_and_content_shapes():
    bundle = {
        "id": "changed-guide",
        "published_at": "2026-12-26T00:00:00Z",
        "sections": [{"id": "s1", "title": "Café", "text": "Published body."}],
    }
    content_data = {
        "description": "Envelope metadata is excluded.",
        "sections": [
            {
                "mode": "published_text",
                "text": "Published body.",
                "title": "Café",
                "id": "s1",
            }
        ],
        "author": "Caskey",
        "published_at": "2026-12-26T00:00:00Z",
        "url": "https://caskeycoding.com/writing/changed-guide",
        "id": "changed-guide",
    }
    canonical_json = (
        '{"id":"changed-guide","published_at":"2026-12-26T00:00:00Z",'
        '"sections":[{"id":"s1","text":"Published body.","title":"Café"}]}'
    )
    expected = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    assert probe.compute_artifact_digest(bundle) == expected
    assert probe.compute_artifact_digest(content_data) == expected
    assert probe.compute_artifact_digest(bundle) == probe.compute_artifact_digest(
        content_data
    )


def test_compute_artifact_digest_is_deterministic_and_content_sensitive():
    artifact = {
        "id": "changed-guide",
        "published_at": "2026-12-26T00:00:00Z",
        "sections": [{"id": "s1", "title": "S1", "text": "Original text."}],
    }
    reordered = {
        "sections": [{"text": "Original text.", "title": "S1", "id": "s1"}],
        "published_at": "2026-12-26T00:00:00Z",
        "id": "changed-guide",
    }
    changed_text = copy.deepcopy(artifact)
    changed_text["sections"][0]["text"] = "Original text!"
    changed_date = copy.deepcopy(artifact)
    changed_date["published_at"] = "2026-12-25T00:00:00Z"
    original = probe.compute_artifact_digest(artifact)

    assert probe.compute_artifact_digest(reordered) == original
    assert probe.compute_artifact_digest(changed_text) != original
    assert probe.compute_artifact_digest(changed_date) != original


def test_real_corpus_digest_matches_across_pages(server_factory):
    from public_mcp.content import Corpus

    artifact = max(Corpus.load().items.values(), key=lambda item: len(item.sections))
    assert len(artifact.sections) > 10
    sections = [
        {
            "id": section.id,
            "title": section.title,
            "text": section.text,
            "mode": "published_text",
        }
        for section in artifact.sections
    ]
    split_at = len(sections) // 2
    cursor = "opaque-page-two"

    def get_content(request):
        arguments = request["params"]["arguments"]
        if arguments["content_id"] != artifact.id:
            return canned_response(request)
        if arguments.get("cursor") is None:
            return content_response(
                request,
                artifact.id,
                sections[:split_at],
                published_at=artifact.published_at,
                pagination={
                    "next_cursor": cursor,
                    "truncated": True,
                    "count": split_at,
                },
            )
        assert arguments["cursor"] == cursor
        return content_response(
            request,
            artifact.id,
            sections[split_at:],
            published_at=artifact.published_at,
            pagination={
                "next_cursor": None,
                "truncated": False,
                "count": len(sections) - split_at,
            },
        )

    expected = offline_digest(
        {
            "id": artifact.id,
            "published_at": artifact.published_at,
            "sections": sections,
        }
    )
    server = server_factory({"get_public_content": get_content})
    status, lines = run_digest_probe(server, {artifact.id: expected})

    assert status == 0
    assert lines == [
        "PASS initialize",
        "PASS tools/list",
        "PASS search",
        "PASS get",
        f"PASS artifact-freshness {artifact.id}",
    ]
    artifact_requests = [
        request
        for request in server.requests
        if request["method"] == "tools/call"
        and request["params"]["name"] == "get_public_content"
        and request["params"]["arguments"]["content_id"] == artifact.id
    ]
    assert len(artifact_requests) == 2
    assert all(
        request["params"]["arguments"]["limit"] == 50 for request in artifact_requests
    )
    assert artifact_requests[1]["params"]["arguments"]["cursor"] == cursor


def test_fetch_artifact_content_merges_51_sections_from_two_pages(server_factory):
    sections = [
        {"id": f"s{index}", "title": f"S{index}", "text": f"Body {index}"}
        for index in range(51)
    ]

    def get_content(request):
        if request["params"]["arguments"].get("cursor") == "page-two":
            return content_response(
                request,
                "long-guide",
                sections[50:],
                pagination={"next_cursor": None, "truncated": False, "count": 1},
            )
        return content_response(
            request,
            "long-guide",
            sections[:50],
            pagination={"next_cursor": "page-two", "truncated": True, "count": 50},
        )

    server = server_factory({"get_public_content": get_content})
    merged = probe.fetch_artifact_content(
        server.url, "long-guide", 2, PROTOCOL_VERSION, start_request_id=20
    )

    assert merged == {
        "id": "long-guide",
        "published_at": "2026-12-26T00:00:00Z",
        "sections": sections,
    }
    assert [request["id"] for request in server.requests] == [20, 21]


def test_stale_snapshot_fails_after_all_legacy_checks_pass(server_factory):
    fresh_sections = [
        {
            "id": "s1",
            "title": "S1",
            "text": "NEW_PUBLISHED_BODY_CANARY_AAA111 revised guidance.",
            "mode": "published_text",
        },
        {
            "id": "s2",
            "title": "S2",
            "text": "Second revised section.",
            "mode": "published_text",
        },
    ]
    stale_sections = [
        {
            "id": "s1",
            "title": "S1",
            "text": "STALE_OLD_BODY_CANARY_ZZZ999 previous guidance.",
            "mode": "published_text",
        },
        {
            "id": "s2",
            "title": "S2",
            "text": "Second previous section.",
            "mode": "published_text",
        },
    ]
    expected = offline_digest(
        {
            "id": "changed-guide",
            "published_at": "2026-12-26T00:00:00Z",
            "sections": fresh_sections,
        }
    )

    def get_content(request):
        if request["params"]["arguments"]["content_id"] == "changed-guide":
            return content_response(
                request,
                "changed-guide",
                stale_sections,
                published_at="2026-12-20T00:00:00Z",
            )
        return canned_response(request)

    server = server_factory({"get_public_content": get_content})
    status, lines = run_digest_probe(server, {"changed-guide": expected})

    assert status == 1
    assert lines[:4] == [
        "PASS initialize",
        "PASS tools/list",
        "PASS search",
        "PASS get",
    ]
    assert lines[-1] == "FAIL artifact-freshness changed-guide: digest mismatch"
    assert all("ZZZ999" not in line and expected not in line for line in lines)
    assert all("STALE" not in line for line in lines)


def test_matching_artifact_passes_alongside_existing_checks(server_factory):
    sections = [{"id": "s1", "title": "S1", "text": "Current published text."}]
    expected = offline_digest(
        {
            "id": "changed-guide",
            "published_at": "2026-12-26T00:00:00Z",
            "sections": sections,
        }
    )

    def get_content(request):
        if request["params"]["arguments"]["content_id"] == "changed-guide":
            return content_response(request, "changed-guide", sections)
        return canned_response(request)

    status, lines = run_digest_probe(
        server_factory({"get_public_content": get_content}),
        {"changed-guide": expected},
    )

    assert status == 0
    assert lines == [
        "PASS initialize",
        "PASS tools/list",
        "PASS search",
        "PASS get",
        "PASS artifact-freshness changed-guide",
    ]


def test_artifact_is_error_fails_without_leaking_tool_text(server_factory):
    def get_content(request):
        if request["params"]["arguments"]["content_id"] == "missing-artifact":
            return envelope(
                request,
                {
                    "isError": True,
                    "content": [{"type": "text", "text": "PRIVATE_UPSTREAM_CANARY"}],
                },
            )
        return canned_response(request)

    status, lines = run_digest_probe(
        server_factory({"get_public_content": get_content}),
        {"missing-artifact": "0" * 64},
    )

    assert status == 1
    assert lines[-1] == (
        "FAIL artifact-freshness missing-artifact: tool returned isError"
    )
    assert all("PRIVATE_UPSTREAM_CANARY" not in line for line in lines)


def test_artifact_http_error_fails_without_leaking_response_body(server_factory):
    def get_content(request):
        if request["params"]["arguments"]["content_id"] == "missing-artifact":
            return 500, {"error": {"message": "PRIVATE_UPSTREAM_CANARY"}}
        return canned_response(request)

    status, lines = run_digest_probe(
        server_factory({"get_public_content": get_content}),
        {"missing-artifact": "0" * 64},
    )

    assert status == 1
    assert lines[-1].startswith("FAIL artifact-freshness missing-artifact: HTTP 500")
    assert all("PRIVATE_UPSTREAM_CANARY" not in line for line in lines)


def test_multiple_artifacts_are_checked_in_sorted_order(server_factory):
    fresh_sections = [{"id": "s1", "title": "S1", "text": "Fresh text."}]
    stale_sections = [{"id": "s1", "title": "S1", "text": "Stale text."}]
    expected = offline_digest(
        {
            "id": "a-fresh",
            "published_at": "2026-12-26T00:00:00Z",
            "sections": fresh_sections,
        }
    )

    def get_content(request):
        content_id = request["params"]["arguments"]["content_id"]
        if content_id == "a-fresh":
            return content_response(request, content_id, fresh_sections)
        if content_id == "z-stale":
            return content_response(request, content_id, stale_sections)
        return canned_response(request)

    status, lines = run_digest_probe(
        server_factory({"get_public_content": get_content}),
        {"z-stale": expected, "a-fresh": expected},
    )

    assert status == 1
    assert lines[4:] == [
        "PASS artifact-freshness a-fresh",
        "FAIL artifact-freshness z-stale: digest mismatch",
    ]


def test_parse_expected_digests_accepts_unique_pairs():
    first = "a" * 64
    second = "b" * 64

    assert probe.parse_expected_digests(None) is None
    assert probe.parse_expected_digests([]) is None
    assert probe.parse_expected_digests(
        [f"changed-guide={first}", f"second-item={second}"]
    ) == {"changed-guide": first, "second-item": second}


@pytest.mark.parametrize(
    "entry",
    [
        "missing-separator",
        f"two={'0' * 64}={'0' * 64}",
        f"changed-guide={'A' * 64}",
        f"changed-guide={'0' * 63}",
        f"Bad_ID={'0' * 64}",
        f"bad id={'0' * 64}",
        f"changed-guide={'0' * 64} extra",
        42,
    ],
)
def test_parse_expected_digests_rejects_malformed_entries_without_echo(entry):
    with pytest.raises(ValueError) as excinfo:
        probe.parse_expected_digests([entry])

    assert str(excinfo.value) == "invalid --expect-sha256 entry"
    assert str(entry) not in str(excinfo.value)


def test_parse_expected_digests_rejects_duplicate_artifact_id():
    pair = f"changed-guide={'0' * 64}"

    with pytest.raises(ValueError) as excinfo:
        probe.parse_expected_digests([pair, pair])

    assert str(excinfo.value) == "duplicate artifact id in --expect-sha256"
    assert pair not in str(excinfo.value)


def test_main_passes_repeated_digest_flags_to_run(monkeypatch):
    expected = "a" * 64
    captured = {}

    def fake_run(*args, **kwargs):
        captured["args"] = args
        captured.update(kwargs)
        return 1

    monkeypatch.setattr(probe, "run", fake_run)
    status = probe.main(
        [
            "--url",
            "http://127.0.0.1:1/mcp",
            "--expect-sha256",
            f"changed-guide={expected}",
            "--expect-sha256",
            f"second-item={'0' * 64}",
        ]
    )

    assert status == 1
    assert captured["expect_sha256"] == {
        "changed-guide": expected,
        "second-item": "0" * 64,
    }


def test_main_defaults_expected_digests_to_none(monkeypatch):
    captured = {}

    def fake_run(*args, **kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(probe, "run", fake_run)

    assert probe.main([]) == 0
    assert captured["expect_sha256"] is None


def test_main_rejects_invalid_digest_flag_with_usage_error(capsys):
    entry = f"changed-guide={'X' * 64}"

    with pytest.raises(SystemExit) as excinfo:
        probe.main(["--expect-sha256", entry])

    assert excinfo.value.code == 2
    assert "invalid --expect-sha256 entry" in capsys.readouterr().err


def test_artifact_page_requests_use_protocol_and_unique_ids(server_factory):
    sections = [{"id": "s1", "title": "S1", "text": "Current published text."}]
    expected = offline_digest(
        {
            "id": "changed-guide",
            "published_at": "2026-12-26T00:00:00Z",
            "sections": sections,
        }
    )

    def get_content(request):
        if request["params"]["arguments"]["content_id"] != "changed-guide":
            return canned_response(request)
        if request["params"]["arguments"].get("cursor") == "next":
            return content_response(
                request,
                "changed-guide",
                sections,
                pagination={"next_cursor": None},
            )
        return content_response(
            request,
            "changed-guide",
            [],
            pagination={"next_cursor": "next", "truncated": True},
        )

    server = server_factory({"get_public_content": get_content})
    status, _ = run_digest_probe(server, {"changed-guide": expected})

    assert status == 0
    assert [headers.get("mcp-protocol-version") for headers in server.headers] == [
        None,
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
        PROTOCOL_VERSION,
    ]
    assert [request["id"] for request in server.requests] == [1, 2, 3, 4, 10, 11]


@pytest.mark.parametrize(
    "expected",
    [
        "not-a-mapping",
        {"bad id": "0" * 64},
        {"changed-guide": "A" * 64},
        {"changed-guide": "0" * 63},
        {"": "0" * 64},
    ],
)
def test_run_rejects_invalid_digest_configuration_before_http(expected):
    lines = []

    status = probe.run(
        "http://127.0.0.1:1/mcp",
        registry.VERSION,
        "public MCP",
        "public-mcp",
        "public-mcp",
        2,
        out=lines.append,
        expect_sha256=expected,
    )

    assert status == 1
    assert lines == ["FAIL artifact-freshness: invalid expected digest configuration"]


def test_empty_digest_mapping_preserves_default_requests_and_output(server_factory):
    server = server_factory()
    status, lines = run_digest_probe(server, {})

    assert status == 0
    assert lines == ["PASS initialize", "PASS tools/list", "PASS search", "PASS get"]
    assert [request["id"] for request in server.requests] == [1, 2, 3, 4]


def test_initialize_failure_skips_sorted_artifact_checks(server_factory):
    server = server_factory({"initialize": (500, {"error": "private response"})})

    status, lines = run_digest_probe(server, {"z-guide": "0" * 64, "a-guide": "0" * 64})

    assert status == 1
    assert lines == [
        "FAIL initialize: HTTP 500",
        "FAIL tools/list: skipped after initialize failure",
        "FAIL search: skipped after initialize failure",
        "FAIL get: skipped after initialize failure",
        "FAIL artifact-freshness a-guide: skipped after initialize failure",
        "FAIL artifact-freshness z-guide: skipped after initialize failure",
    ]


@pytest.mark.parametrize(
    "failure, expected_message",
    [
        ("wrong-id", "wrong content id"),
        ("missing-sections", "missing sections"),
        ("invalid-cursor", "invalid next cursor"),
        ("too-many-pages", "too many pages"),
    ],
)
def test_fetch_artifact_content_rejects_invalid_pages(
    server_factory, failure, expected_message
):
    def get_content(request):
        if failure == "wrong-id":
            return content_response(request, "another-guide", [])
        if failure == "missing-sections":
            response = content_response(request, "changed-guide", [])
            del response["result"]["structuredContent"]["data"]["sections"]
            return response
        if failure == "invalid-cursor":
            return content_response(
                request,
                "changed-guide",
                [],
                pagination={"next_cursor": 123},
            )
        return content_response(
            request,
            "changed-guide",
            [],
            pagination={"next_cursor": "forever", "truncated": True},
        )

    server = server_factory({"get_public_content": get_content})

    with pytest.raises(probe.ProbeError) as excinfo:
        probe.fetch_artifact_content(
            server.url,
            "changed-guide",
            2,
            PROTOCOL_VERSION,
            max_pages=1,
        )

    assert str(excinfo.value) == expected_message
