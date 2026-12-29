import asyncio
import hashlib
import io
import json
import logging
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from mcp import Client
from pydantic import ValidationError

from public_mcp import atlas, contact, education, limiter
from public_mcp.content import Corpus, InvalidRequest
from public_mcp.handler import DeadlineApp, handler
from public_mcp.limiter import admit, peer_key
from public_mcp.models import Content, Listing, Search
from public_mcp.registry import (
    HELD_INITIAL,
    IMPLEMENTED_UNRELEASED,
    INVENTORY,
    LATER,
    NEXT,
    REGISTRY,
    UNRELEASED_TOOL_MODULES,
    VERSION,
    find_tool_module,
    generated_catalog,
    invoke_tool_module,
)
from public_mcp.server import PublicServer


def fixture():
    artifacts = []
    for name, kind in [
        ("article-one", "article"),
        ("dataset-one", "dataset"),
        ("method-one", "methodology"),
    ]:
        artifacts.append(
            {
                "id": name,
                "title": "Owner text " + name,
                "url": "https://caskeycoding.com/" + name,
                "published_at": None,
                "published_at_reason": "Publication date not provided",
                "kind": kind,
                "description": "Selected educational methodology text",
                "author": "Test owner",
                "source_name": "Owner",
                "license": "Owner-approved selected prose",
                "sections": [
                    {
                        "id": "section-" + str(i),
                        "title": str(i),
                        "text": "Educational methodology section " + str(i),
                    }
                    for i in range(3)
                ],
                "dataset": {
                    "fields": [
                        {
                            "name": "date",
                            "description": "Declared source date",
                            "unit": "ISO8601",
                        }
                    ],
                    "coverage": {"scope": "Fixture definitions only"},
                    "terms": "Provider values held",
                    "status": "metadata_only_held",
                }
                if kind == "dataset"
                else None,
                "limitations": ["Fixture only"],
            }
        )
    return {
        "schema_version": 1,
        "generated_at": "2026-10-19T00:00:00Z",
        "artifacts": artifacts,
    }


def corpus():
    document = fixture()
    return Corpus(document, [a["id"] for a in document["artifacts"]])


def event(body, **headers):
    return {
        "version": "2.0",
        "routeKey": "ANY /mcp",
        "rawPath": "/mcp",
        "rawQueryString": "",
        "headers": {
            "host": "mcp.caskeycoding.com",
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            **headers,
        },
        "requestContext": {
            "http": {
                "method": "POST",
                "path": "/mcp",
                "sourceIp": "192.0.2.7",
                "protocol": "HTTP/1.1",
            },
            "stage": "$default",
        },
        "body": json.dumps(body) if not isinstance(body, str) else body,
        "isBase64Encoded": False,
    }


class ContractTests(unittest.TestCase):
    def test_strict_per_tool_output_contracts_and_runtime_rejection(self):
        from jsonschema import Draft202012Validator

        released = Corpus.load()

        async def check():
            server = PublicServer(released)
            with (
                patch.object(limiter, "admit_contact", return_value=(True, None)),
                patch.object(contact, "_post_contact", return_value=200),
            ):
                for name, (input_model, _, example, contract) in REGISTRY.items():
                    validated_args = input_model.model_validate(example)
                    if name in education.TOOLS:
                        valid = education.execute(name, validated_args, VERSION)
                    elif name in contact.TOOLS:
                        valid = contact.execute(
                            name, validated_args, VERSION, source_ip="192.0.2.7"
                        )
                    else:
                        module = find_tool_module(name)
                        if module is None:
                            valid = released.execute(name, validated_args)
                        else:
                            valid = invoke_tool_module(
                                module,
                                name,
                                validated_args,
                                VERSION,
                                corpus=released,
                            )
                    contract.validate_python(valid, strict=True)
                    schema = {"type": "object", **contract.json_schema()}
                    validator = Draft202012Validator(schema)
                    validator.validate(valid)
                    extra = json.loads(json.dumps(valid))
                    if isinstance(extra["data"], list):
                        extra["data"][0]["PRIVATE_EXTRA"] = "secret"
                    elif "sections" in extra["data"]:
                        extra["data"]["sections"][0]["PRIVATE_EXTRA"] = "secret"
                    elif "fields" in extra["data"]:
                        extra["data"]["fields"][0]["PRIVATE_EXTRA"] = "secret"
                    else:
                        extra["data"]["PRIVATE_EXTRA"] = "secret"
                    wrong = {
                        **valid,
                        "data": {} if isinstance(valid["data"], list) else [],
                    }
                    mismatch = {**valid, "status": "failed"}
                    if name in education.TOOLS:
                        target = (education, "execute")
                    elif name in contact.TOOLS:
                        target = (contact, "execute")
                    else:
                        module = find_tool_module(name)
                        target = (
                            (module, "execute")
                            if module is not None
                            else (released, "execute")
                        )
                    for bad in (extra, wrong, mismatch):
                        with self.assertRaises(ValidationError):
                            contract.validate_python(bad, strict=True)
                        self.assertTrue(list(validator.iter_errors(bad)), name)
                        with patch.object(target[0], target[1], return_value=bad):
                            failure = await server.call_tool(name, example)
                            self.assertTrue(failure.is_error)
                            self.assertEqual(
                                failure.structured_content["status"], "failed"
                            )
                            self.assertNotIn(
                                "PRIVATE_EXTRA",
                                json.dumps(failure.structured_content),
                            )

        asyncio.run(check())

    def test_release_snapshot_examples_resolve_and_held_values_absent(self):
        released = Corpus.load()
        self.assertEqual(
            set(released.items) - released.bundle_ids,
            {
                "public-mcp",
                "public-mcp-methodology",
                "public-mcp-catalog",
                "pokemon-project-guide",
                "pokemon-comparison-method",
                "pokemon-vs-market",
            },
        )

        async def check():
            server = PublicServer(released)
            with (
                patch.object(limiter, "admit_contact", return_value=(True, None)),
                patch.object(contact, "_post_contact", return_value=200),
            ):
                for tool in generated_catalog()["tools"]:
                    result = await server.call_tool(tool["name"], tool["example"])
                    self.assertFalse(result.is_error, tool["name"])
                    self.assertEqual(result.structured_content["status"], "ok")
            held = await server.call_tool(
                "get_dataset_info", {"dataset_id": "pokemon-vs-market"}
            )
            self.assertEqual(
                held.structured_content["data"]["status"], "metadata_only_held"
            )
            self.assertNotIn('"values"', json.dumps(held.structured_content["data"]))
            method = await server.call_tool(
                "get_methodology", {"methodology_id": "pokemon-comparison-method"}
            )
            self.assertFalse(method.is_error)
            self.assertTrue(method.structured_content["data"]["sections"])

        asyncio.run(check())

    def test_generated_catalog_matches_registry(self):
        checked_in = json.loads(
            (Path(__file__).parents[1] / "generated" / "catalog.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(checked_in, generated_catalog())

    def test_exact_registry_and_schema_rejections(self):
        self.assertEqual(
            (len(INVENTORY), len(HELD_INITIAL), len(NEXT), len(LATER)), (52, 7, 13, 4)
        )
        self.assertEqual(len(UNRELEASED_TOOL_MODULES), 0)
        self.assertEqual(
            set(REGISTRY),
            {
                "list_public_artifacts",
                "search_public_content",
                "get_public_content",
                "get_dataset_info",
                "get_methodology",
                "list_equations",
                "get_equation",
                "calculate_option_greeks",
                "simulate_drawdowns",
                "calculate_implied_volatility",
                "calculate_bootstrap_ci",
                "calculate_shannon_entropy",
                "get_contact_info",
                "send_contact_message",
                "list_art_collections",
                "get_artwork_provenance",
                "list_blueprints",
                "get_blueprint",
                "get_public_changes",
                "lint_test_diff_axioms",
                "check_proof_pair",
                "find_public_evidence",
                "verify_citation",
                "list_lab_recipes",
                "get_lab_recipe",
                "inspect_lab_fault_matrix",
                "search_public_labs",
                "get_public_lab",
            },
        )
        for tool in generated_catalog()["tools"]:
            self.assertFalse(tool["input_schema"]["additionalProperties"])
        for invalid in (
            {"url": "http://169.254.169.254"},
            {"limit": True},
            {"limit": 51},
            {"limit": float("nan")},
            {"limit": "10"},
        ):
            with self.assertRaises(ValidationError):
                Listing.model_validate(invalid)
        with self.assertRaises(ValidationError):
            Search(query="x" * 161)

    def test_selection_and_private_fields_fail_closed(self):
        document = fixture()
        with self.assertRaises(ValueError):
            Corpus(document, ["article-one"])
        document["artifacts"][0]["score"] = 99
        with self.assertRaises(ValidationError):
            Corpus(document, [a["id"] for a in document["artifacts"]])
        document = fixture()
        document["artifacts"][0]["url"] = "http://169.254.169.254/latest/meta-data"
        with self.assertRaises(ValueError):
            Corpus(document, [a["id"] for a in document["artifacts"]])

    def test_pagination_bound_to_tool_filter_and_snapshot(self):
        data = corpus()
        first = data.execute("list_public_artifacts", Listing(limit=1))
        token = first["pagination"]["next_cursor"]
        self.assertTrue(first["pagination"]["truncated"])
        second = data.execute("list_public_artifacts", Listing(cursor=token, limit=1))
        self.assertNotEqual(first["data"][0]["id"], second["data"][0]["id"])
        for args in (
            Listing(cursor=token, kind="article"),
            Listing(cursor="malformed"),
        ):
            with self.assertRaises(InvalidRequest):
                data.execute("list_public_artifacts", args)
        with self.assertRaises(InvalidRequest):
            data.execute("search_public_content", Search(query="secret", cursor=token))
        sections = data.execute(
            "get_public_content", Content(content_id="article-one", limit=1)
        )
        self.assertEqual(len(sections["data"]["sections"]), 1)
        self.assertTrue(sections["pagination"]["truncated"])

    def test_metadata_and_null_honesty(self):
        server = PublicServer(corpus())

        async def check():
            for name, args in [
                ("get_dataset_info", {"dataset_id": "dataset-one"}),
                ("get_methodology", {"methodology_id": "method-one"}),
            ]:
                result = await server.call_tool(name, args)
                self.assertFalse(result.is_error)
                output = result.structured_content
                self.assertIsNone(output["as_of"])
                self.assertTrue(output["as_of_reason"])
                for field in (
                    "schema_version",
                    "tool_version",
                    "dataset_id",
                    "retrieved_at",
                    "coverage",
                    "status",
                    "sources",
                    "units",
                    "methodology_url",
                    "limitations",
                    "pagination",
                ):
                    self.assertIn(field, output)
                self.assertIn("Held provider values", json.dumps(output))
                self.assertNotIn('"price"', json.dumps(output))
            missing = await server.call_tool(
                "get_public_content", {"content_id": "finance-cockpit"}
            )
            self.assertTrue(missing.is_error)
            self.assertEqual(missing.structured_content["status"], "failed")
            self.assertIsNone(missing.structured_content["as_of"])
            self.assertNotIn("finance-cockpit", str(missing))

        asyncio.run(check())


SALT = "test-salt-0123456789abcdef0123456789"


class _Recorder:
    def __init__(self):
        self.calls = []

    def update_item(self, **kwargs):
        self.calls.append(kwargs)


class SaltTests(unittest.TestCase):
    def setUp(self):
        limiter._salt_cache.clear()
        self.addCleanup(limiter._salt_cache.clear)

    def peer_pk(self, client):
        return client.calls[0]["Key"]["pk"]["S"]

    def test_missing_or_short_salt_fails_closed_without_counter_writes(self):
        client = _Recorder()
        with patch.dict(os.environ, {"RATE_LIMIT_TABLE": "t"}, clear=False):
            os.environ.pop("RATE_LIMIT_IP_SALT", None)
            os.environ.pop("RATE_LIMIT_IP_SALT_PARAMETER", None)
            self.assertFalse(admit(event({}), client, now=1800000000))
            with patch.dict(os.environ, {"RATE_LIMIT_IP_SALT": "short"}):
                self.assertFalse(admit(event({}), client, now=1800000000))
        self.assertEqual(client.calls, [])

    def test_peer_key_is_keyed_hmac_not_plain_sha256(self):
        minute = 1800000000 // 60
        keys = []
        for salt in (SALT, SALT[::-1]):
            client = _Recorder()
            with patch.dict(
                os.environ, {"RATE_LIMIT_TABLE": "t", "RATE_LIMIT_IP_SALT": salt}
            ):
                self.assertTrue(admit(event({}), client, now=1800000000))
            pk = self.peer_pk(client)
            self.assertEqual(
                pk, f"peer:{minute}:{peer_key(salt.encode(), minute, '192.0.2.7')}"
            )
            keys.append(pk)
        unsalted = hashlib.sha256(f"{minute}:192.0.2.7".encode()).hexdigest()
        self.assertNotIn(unsalted, keys[0])
        self.assertNotEqual(keys[0], keys[1])

    def test_salt_from_ssm_parameter_is_fetched_once_and_decrypted(self):
        class Ssm:
            def __init__(self):
                self.calls = []

            def get_parameter(self, **kwargs):
                self.calls.append(kwargs)
                return {"Parameter": {"Value": SALT}}

        ssm, client = Ssm(), _Recorder()
        env = {
            "RATE_LIMIT_TABLE": "t",
            "RATE_LIMIT_IP_SALT_PARAMETER": "/public-mcp/ip-salt",
        }
        with patch.dict(os.environ, env):
            os.environ.pop("RATE_LIMIT_IP_SALT", None)
            self.assertTrue(admit(event({}), client, now=1800000000, ssm=ssm))
            self.assertTrue(admit(event({}), client, now=1800000000, ssm=ssm))
        self.assertEqual(
            ssm.calls, [{"Name": "/public-mcp/ip-salt", "WithDecryption": True}]
        )
        minute = 1800000000 // 60
        self.assertEqual(
            self.peer_pk(client),
            f"peer:{minute}:{peer_key(SALT.encode(), minute, '192.0.2.7')}",
        )

    def test_ssm_failure_fails_closed(self):
        class Broken:
            def get_parameter(self, **kwargs):
                raise RuntimeError("PRIVATE")

        client = _Recorder()
        env = {"RATE_LIMIT_TABLE": "t", "RATE_LIMIT_IP_SALT_PARAMETER": "/p"}
        with patch.dict(os.environ, env):
            os.environ.pop("RATE_LIMIT_IP_SALT", None)
            self.assertFalse(admit(event({}), client, now=1800000000, ssm=Broken()))
        self.assertEqual(client.calls, [])


class CounterTests(unittest.TestCase):
    def test_conditional_counter_contract_and_fail_closed(self):
        class Fake:
            def __init__(self):
                self.calls = []

            def update_item(self, **kwargs):
                self.calls.append(kwargs)

        client = Fake()
        with patch.dict(
            os.environ,
            {"RATE_LIMIT_TABLE": "isolated-counters", "RATE_LIMIT_IP_SALT": SALT},
        ):
            self.assertTrue(admit(event({}), client, now=1800000000))
            self.assertEqual(len(client.calls), 3)
            self.assertNotIn("192.0.2.7", json.dumps(client.calls))
            self.assertTrue(all("ConditionExpression" in item for item in client.calls))
            self.assertTrue(all(item["Key"].keys() == {"pk"} for item in client.calls))
            self.assertFalse(admit({"requestContext": {}}, client))
            invalid = event({})
            invalid["requestContext"]["http"]["sourceIp"] = "not-an-ip"
            before = len(client.calls)
            self.assertFalse(admit(invalid, client))
            self.assertEqual(len(client.calls), before)
            first_key = client.calls[0]["Key"]["pk"]["S"].split(":")[-1]
            self.assertTrue(admit(event({}), client, now=1800000060))
            later_key = client.calls[-3]["Key"]["pk"]["S"].split(":")[-1]
            self.assertNotEqual(first_key, later_key)
            ipv6 = event({})
            ipv6["requestContext"]["http"]["sourceIp"] = "2001:0db8:0:0:0:0:0:1"
            self.assertTrue(admit(ipv6, client, now=1800000000))
            expanded = client.calls[-3]["Key"]
            ipv6["requestContext"]["http"]["sourceIp"] = "2001:db8::1"
            self.assertTrue(admit(ipv6, client, now=1800000000))
            self.assertEqual(expanded, client.calls[-3]["Key"])
            with patch.object(
                client, "update_item", side_effect=RuntimeError("PRIVATE")
            ):
                self.assertFalse(admit(event({}), client))


class HandlerTests(unittest.TestCase):
    def test_transport_deadline_cancels_work(self):
        async def slow(scope, receive, send):
            await asyncio.sleep(1)

        async def check():
            with self.assertRaises(TimeoutError):
                await DeadlineApp(slow, seconds=0.001)({"type": "http"}, None, None)

        asyncio.run(check())

    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {"PUBLIC_MCP_ENABLED": "true", "HOST_ALLOWED": "mcp.caskeycoding.com"},
        )
        self.env.start()
        self.content = patch("public_mcp.handler.Corpus.load", return_value=corpus())
        self.content.start()
        self.rate = patch("public_mcp.handler.admit", return_value=True)
        self.rate.start()

    def tearDown(self):
        self.rate.stop()
        self.content.stop()
        self.env.stop()

    def test_actual_handler_negative_bounds_and_sanitized_sdk_error(self):
        self.assertEqual(handler(event(" " * 16385), {})["statusCode"], 413)
        self.assertEqual(
            handler(event({}, origin="https://evil.invalid"), {})["statusCode"], 403
        )
        self.assertEqual(handler(event({}, host="evil.invalid"), {})["statusCode"], 421)
        self.assertEqual(handler(event('{"limit":NaN}'), {})["statusCode"], 400)
        with patch("public_mcp.handler.admit", return_value=False):
            self.assertEqual(handler(event({}), {})["statusCode"], 429)
        with patch.dict(os.environ, {"PUBLIC_MCP_ENABLED": "false"}):
            self.assertEqual(handler(event({}), {})["statusCode"], 503)
        stream = io.StringIO()
        output = logging.StreamHandler(stream)
        logging.getLogger().addHandler(output)
        try:
            result = handler(
                event(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "search_public_content",
                            "arguments": {
                                "query": "PRIVATE_QUERY",
                                "url": "PRIVATE_SECRET",
                            },
                        },
                    }
                ),
                {},
            )
        finally:
            logging.getLogger().removeHandler(output)
        self.assertNotIn("PRIVATE", result["body"])
        self.assertNotIn("PRIVATE", stream.getvalue())
        self.assertTrue(json.loads(result["body"])["result"]["isError"])
        malformed = handler(
            event(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": {"PRIVATE_PROTOCOL_INPUT": "secret"}},
                }
            ),
            {},
        )
        self.assertNotIn("PRIVATE_PROTOCOL_INPUT", malformed["body"])

    def test_response_bound_and_telemetry_class_are_server_controlled(self):
        request = event(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "get_methodology",
                    "arguments": {"methodology_id": "method-one"},
                },
            }
        )
        large = fixture()
        large["artifacts"][2]["sections"] = [
            {"id": "part-" + str(i), "title": "Part", "text": "x" * 4000}
            for i in range(200)
        ]
        with patch(
            "public_mcp.handler.Corpus.load",
            return_value=Corpus(large, [a["id"] for a in large["artifacts"]]),
        ):
            output = handler(request, {})
        self.assertLessEqual(len(output["body"].encode()), 524288)
        self.assertTrue(json.loads(output["body"])["result"]["isError"])
        with patch.dict(os.environ, {"TELEMETRY_CLASS": "internal"}):
            captured = io.StringIO()
            sink = logging.StreamHandler(captured)
            logging.getLogger().addHandler(sink)
            try:
                handler(request, {})
            finally:
                logging.getLogger().removeHandler(sink)
            rows = [json.loads(line) for line in captured.getvalue().splitlines()]
            self.assertEqual(rows[0]["telemetry_class"], "internal")
            self.assertEqual(
                set(rows[0]),
                {
                    "tool",
                    "version",
                    "outcome",
                    "duration_ms",
                    "count",
                    "telemetry_class",
                    "client_family",
                    "transport",
                    "response_bytes",
                    "cache_status",
                    "source_age_seconds",
                    "source_age_reason",
                },
            )

    def test_real_sdk_two_modes_through_packaged_handler(self):
        class Bridge(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = self.rfile.read(
                    int(self.headers.get("Content-Length", "0"))
                ).decode()
                request = event(
                    payload, **{k.lower(): v for k, v in self.headers.items()}
                )
                request["headers"]["host"] = "mcp.caskeycoding.com"
                result = handler(request, {})
                self.send_response(result["statusCode"])
                for key, value in result.get("headers", {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(result.get("body", "").encode())

        bridge = HTTPServer(("127.0.0.1", 0), Bridge)
        worker = threading.Thread(target=bridge.serve_forever, daemon=True)
        worker.start()

        async def check(mode):
            async with Client(
                f"http://127.0.0.1:{bridge.server_port}/mcp", mode=mode
            ) as client:
                tools = await client.list_tools()
                self.assertEqual({t.name for t in tools.tools}, set(REGISTRY))
                # PUBMCP-25: the implemented-but-unreleased education tools
                # are not listed. Relative to REGISTRY alone this would hold
                # even if one were registered, so name them explicitly.
                self.assertFalse(
                    {t.name for t in tools.tools} & set(IMPLEMENTED_UNRELEASED)
                )
                for tool in tools.tools:
                    if tool.name == "send_contact_message":
                        self.assertFalse(tool.annotations.read_only_hint, tool.name)
                        self.assertFalse(tool.annotations.destructive_hint, tool.name)
                        self.assertFalse(tool.annotations.idempotent_hint, tool.name)
                        self.assertTrue(tool.annotations.open_world_hint, tool.name)
                    else:
                        self.assertTrue(tool.annotations.read_only_hint, tool.name)
                        self.assertFalse(tool.annotations.destructive_hint, tool.name)
                        self.assertTrue(tool.annotations.idempotent_hint, tool.name)
                        self.assertFalse(tool.annotations.open_world_hint, tool.name)
                    self.assertEqual(
                        tool.output_schema,
                        {"type": "object", **REGISTRY[tool.name][3].json_schema()},
                    )
                success = await client.call_tool(
                    "get_public_content", {"content_id": "article-one", "limit": 1}
                )
                self.assertFalse(success.is_error)
                self.assertEqual(
                    success.structured_content["data"]["mode"], "published_text"
                )
                self.assertTrue(success.structured_content["pagination"]["truncated"])
                actual_root = Path(__file__).parents[1] / "data"
                released = Corpus(
                    json.loads(
                        (actual_root / "public_content.json").read_text(
                            encoding="utf-8"
                        )
                    ),
                    json.loads(
                        (actual_root / "approved_ids.json").read_text(encoding="utf-8")
                    ),
                )
                with (
                    patch("public_mcp.handler.Corpus.load", return_value=released),
                    patch.object(limiter, "admit_contact", return_value=(True, None)),
                    patch.object(contact, "_post_contact", return_value=200),
                ):
                    for tool in generated_catalog()["tools"]:
                        real = await client.call_tool(tool["name"], tool["example"])
                        self.assertFalse(real.is_error, tool["name"])
                    pokemon = await client.call_tool(
                        "get_methodology",
                        {"methodology_id": "pokemon-comparison-method"},
                    )
                    self.assertFalse(pokemon.is_error)
                    self.assertEqual(
                        pokemon.structured_content["data"]["mode"], "published_text"
                    )
                unreleased_examples = {
                    **education.EXAMPLES,
                    **atlas.EXAMPLES,
                    **{
                        tool_name: entry[2]
                        for mod in UNRELEASED_TOOL_MODULES
                        for tool_name, entry in mod.TOOLS.items()
                    },
                }
                for name, args in [
                    ("get_market_history", {}),
                    # PUBMCP-25, spec 005 Atlas tools, and staged K3.1 catalog
                    # tools are implemented but unreleased. Their own valid
                    # examples are sent, so a call fails only because the tool
                    # is not served, never because the input is invalid.
                    *[(n, unreleased_examples[n]) for n in IMPLEMENTED_UNRELEASED],
                    ("get_public_content", {"content_id": "finance-cockpit"}),
                    ("list_public_artifacts", {"limit": 51}),
                    (
                        "search_public_content",
                        {"query": "PRIVATE", "url": "http://169.254.169.254"},
                    ),
                ]:
                    failure = await client.call_tool(name, args)
                    self.assertTrue(failure.is_error)
                    self.assertNotIn("PRIVATE", str(failure))

        try:
            asyncio.run(check("auto"))
            asyncio.run(check("legacy"))
        finally:
            bridge.shutdown()
            bridge.server_close()
            worker.join()


if __name__ == "__main__":
    unittest.main()
