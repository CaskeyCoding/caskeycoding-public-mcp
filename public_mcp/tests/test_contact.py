"""Unit, security, quota, and PII-boundary tests for public_mcp v1.4.0 contact tools."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import urllib.error
import urllib.request
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from public_mcp import contact, limiter
from public_mcp.content import Corpus
from public_mcp.handler import handler
from public_mcp.registry import VERSION
from public_mcp.server import PublicServer
from public_mcp.tests.test_public_mcp import SALT, event

VALID_ARGS = {
    "name": "Ada Lovelace",
    "email": "ada@analytical-engine.org",
    "topic": "engineering",
    "message": (
        "Enjoyed your article on distributed reliability and wanted to share "
        "a question about deterministic retries."
    ),
}


class ConditionalCheckFailedException(Exception):
    def __init__(self, message: str = "limit reached"):
        super().__init__(message)
        self.response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class StatefulDynamoMock:
    """In-memory DynamoDB mock enforcing ConditionExpression on `attempts`."""

    def __init__(self):
        self.counts: dict[str, int] = {}
        self.calls: list[dict] = []

    def update_item(self, **kwargs):
        self.calls.append(kwargs)
        pk = kwargs["Key"]["pk"]["S"]
        maximum = int(kwargs["ExpressionAttributeValues"][":maximum"]["N"])
        current = self.counts.get(pk, 0)
        if current >= maximum:
            raise ConditionalCheckFailedException()
        self.counts[pk] = current + 1
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}


class _FakeHttpResponse:
    def __init__(self, status: int = 200, body: bytes = b'{"ok":true}'):
        self.status = status
        self._body = body

    def getcode(self) -> int:
        return self.status

    def read(self, amt: int | None = None) -> bytes:
        return self._body if amt is None else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _contact_env(**overrides):
    base = {
        "PUBLIC_MCP_ENABLED": "true",
        "HOST_ALLOWED": "mcp.caskeycoding.com",
        "RATE_LIMIT_TABLE": "isolated-public-mcp-counters",
        "RATE_LIMIT_IP_SALT": SALT,
        "PUBLIC_MCP_CONTACT_ENABLED": "true",
        "CONTACT_LIMIT_PER_IP_DAY": "2",
        "CONTACT_LIMIT_GLOBAL_DAY": "15",
    }
    base.update(overrides)
    return base


def test_get_contact_info_canonical_links_and_annotations():
    server = PublicServer(Corpus.load())
    tools = {t.name: t for t in asyncio.run(server.list_tools())}

    info_tool = tools["get_contact_info"]
    assert info_tool.annotations.read_only_hint is True
    assert info_tool.annotations.destructive_hint is False
    assert info_tool.annotations.idempotent_hint is True
    assert info_tool.annotations.open_world_hint is False
    assert info_tool.input_schema["additionalProperties"] is False

    send_tool = tools["send_contact_message"]
    assert send_tool.annotations.read_only_hint is False
    assert send_tool.annotations.destructive_hint is False
    assert send_tool.annotations.idempotent_hint is False
    assert send_tool.annotations.open_world_hint is True
    assert send_tool.input_schema["additionalProperties"] is False

    res = asyncio.run(server.call_tool("get_contact_info", {}))
    assert not res.is_error
    data = res.structured_content["data"]
    assert data["author"] == "Eric Caskey"
    assert data["website"] == "https://ericcaskey.com"
    assert [p["url"] for p in data["contact_pages"]] == [
        "https://caskeycoding.com/contact",
        "https://ericcaskey.com/contact",
    ]
    # Byte-for-byte parity with frontend/src/lib/entity.ts Person.sameAs
    assert [p["url"] for p in data["profiles"]] == [
        "https://www.linkedin.com/in/ericrcaskey",
        "https://github.com/CaskeyCoding",
        "https://claude.ai/u/ericcaskey",
    ]
    assert data["direct_mcp_tool"]["name"] == "send_contact_message"
    assert data["direct_mcp_tool"]["rate_limit_per_ip_day"] == 2
    assert data["direct_mcp_tool"]["rate_limit_global_day"] == 15
    assert "confirm" in data["direct_mcp_tool"]["confirmation_guidance"].lower()
    assert data["topics_welcomed"] == [
        "general",
        "engineering",
        "mcp-feedback",
        "speaking-writing",
        "opportunity",
    ]

    # Strict empty object rejects unexpected inputs
    rejected = asyncio.run(server.call_tool("get_contact_info", {"extra": "nope"}))
    assert rejected.is_error


def test_send_contact_message_happy_path_payload_and_2000_char_cap():
    captured: list[tuple[urllib.request.Request, float]] = []

    class FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float):
            captured.append((req, timeout))
            return _FakeHttpResponse(200, b'{"ok":true}')

    max_message = "A" * 1800
    args = contact.SendContactMessageInput.model_validate(
        {
            "name": "  Ada Lovelace  ",
            "email": "  ada@analytical-engine.org  ",
            "topic": "speaking-writing",
            "message": f"  {max_message}  ",
        }
    )

    with (
        patch.dict(os.environ, _contact_env(), clear=False),
        patch.object(limiter, "admit_contact", return_value=(True, None)) as quota_mock,
        patch.object(contact.urllib.request, "build_opener", return_value=FakeOpener()),
    ):
        result = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.42"
        )

    quota_mock.assert_called_once_with("198.51.100.42")
    assert len(captured) == 1
    req, timeout = captured[0]
    assert req.full_url == contact.DEFAULT_CONTACT_API_URL
    assert req.get_method() == "POST"
    assert timeout == 4.0
    assert req.get_header("Content-type") == "application/json"
    assert req.get_header("Accept") == "application/json"

    sent = json.loads(req.data.decode("utf-8"))
    assert sent["name"] == "Ada Lovelace [via Public MCP]"
    assert sent["email"] == "ada@analytical-engine.org"
    assert sent["message"] == (
        f"[Topic: speaking-writing | Source: mcp.caskeycoding.com]\n\n{max_message}"
    )
    assert len(sent["message"]) <= 2000

    data = result["data"]
    assert data == {
        "ok": True,
        "delivered": True,
        "topic": "speaking-writing",
        "note": "Message forwarded to Eric Caskey via caskeycoding.com/contact.",
        "error_code": None,
        "fallback_url": None,
        "mode": "action",
    }
    # Never echoes the full message back or claims guaranteed reply times
    wire = json.dumps(result)
    assert max_message not in wire
    assert "ada@analytical-engine.org" not in wire
    assert "Ada Lovelace" not in wire


@pytest.mark.parametrize(
    "bad_email",
    [
        "user@example.com",
        "user@sub.example.com",
        "user@example.org",
        "user@example.net",
        "user@test.com",
        "user@localhost",
        "user@invalid",
        "user@foo.example",
        "user@foo.test",
        "user@foo.invalid",
        "user@foo.localhost",
        "user@mailinator.com",
        "user@sub.mailinator.com",
        "user@guerrillamail.com",
        "user@tempmail.com",
        "user@10minutemail.com",
        "user@yopmail.com",
        "USER@EXAMPLE.COM",
    ],
)
def test_reserved_test_disposable_domains_rejected_before_quota(bad_email):
    server = PublicServer(Corpus.load())
    with patch.object(limiter, "admit_contact") as quota_mock:
        res = asyncio.run(
            server.call_tool(
                "send_contact_message",
                {**VALID_ARGS, "email": bad_email},
            )
        )
    assert res.is_error
    quota_mock.assert_not_called()


@pytest.mark.parametrize(
    "mutation",
    [
        {"name": "A"},  # too short
        {"name": "   A   "},  # too short after strip
        {"name": "N" * 101},  # too long
        {"name": "Ada\r\nBcc: evil@domain.org"},  # CRLF
        {"name": "Ada\nLovelace"},  # LF
        {"name": "Ada\x00Lovelace"},  # NUL
        {"name": "Ada\x1fLovelace"},  # ASCII control
        {"name": "Ada\x7fLovelace"},  # DEL
        {"email": "a@b.c"},  # TLD < 2
        {"email": "not-an-email"},
        {"email": "ada@domain.org\r\n"},  # CRLF on email
        {"email": "a" * 245 + "@domain.org"},  # > 254 chars
        {"message": "too short message"},  # < 20 chars
        {"message": "   short   "},  # < 20 after strip
        {"message": "M" * 1801},  # > 1800 chars
        {
            "message": (
                "Check https://a.org https://b.org http://c.org and HTTPS://d.org please."
            )
        },  # 4 URLs (> 3)
        {"topic": "spam"},  # invalid topic
        {"unexpected": "extra"},  # extra="forbid"
    ],
)
def test_input_validation_rejections_happen_before_quota(mutation):
    server = PublicServer(Corpus.load())
    payload = {**VALID_ARGS, **mutation}
    with patch.object(limiter, "admit_contact") as quota_mock:
        res = asyncio.run(server.call_tool("send_contact_message", payload))
    assert res.is_error
    quota_mock.assert_not_called()


def test_three_urls_in_message_are_allowed():
    args = contact.SendContactMessageInput.model_validate(
        {
            **VALID_ARGS,
            "message": (
                "Sharing three references: https://a.org http://b.org and https://c.org."
            ),
        }
    )
    assert args.topic == "engineering"
    # Default topic is general when omitted
    default_topic = contact.SendContactMessageInput.model_validate(
        {k: v for k, v in VALID_ARGS.items() if k != "topic"}
    )
    assert default_topic.topic == "general"


def test_contact_quota_per_ip_and_global_limits_and_fail_closed():
    limiter._salt_cache.clear()
    db = StatefulDynamoMock()
    now = 1800000000
    day = now // 86400

    with patch.dict(os.environ, _contact_env(), clear=False):
        # 2/day/IP allowed, 3rd from same IP blocked
        assert limiter.admit_contact("198.51.100.1", client=db, now=now) == (True, None)
        assert limiter.admit_contact("198.51.100.1", client=db, now=now) == (True, None)
        assert limiter.admit_contact("198.51.100.1", client=db, now=now) == (
            False,
            "contact_rate_limited",
        )

        # Verify exact HMAC key contract and absence of raw IP
        expected_digest = hmac.new(
            SALT.encode(), f"contact:{day}:198.51.100.1".encode(), hashlib.sha256
        ).hexdigest()
        expected_peer_pk = f"contact:peer:{day}:{expected_digest}"
        assert expected_peer_pk in db.counts
        assert f"contact:day:{day}" in db.counts
        assert "198.51.100.1" not in json.dumps(db.calls)

        # Global count is still 2 (3rd call failed peer check before incrementing global!)
        assert db.counts[f"contact:day:{day}"] == 2

        # IPv6 canonicalization maps expanded and compressed forms to the same bucket
        assert limiter.admit_contact("2001:0db8:0:0:0:0:0:1", client=db, now=now) == (
            True,
            None,
        )
        assert limiter.admit_contact("2001:db8::1", client=db, now=now) == (True, None)
        assert limiter.admit_contact("2001:db8::1", client=db, now=now) == (
            False,
            "contact_rate_limited",
        )

        # Fill remaining global quota (currently 4 of 15) across distinct IPs
        for idx in range(2, 13):
            ok, err = limiter.admit_contact(f"198.51.100.{idx}", client=db, now=now)
            assert (ok, err) == (True, None)
        assert db.counts[f"contact:day:{day}"] == 15

        # 16th global call from a fresh IP is rejected as contact_rate_limited
        assert limiter.admit_contact("198.51.100.99", client=db, now=now) == (
            False,
            "contact_rate_limited",
        )

        # Fail closed on missing/invalid IP
        assert limiter.admit_contact(None, client=db, now=now) == (
            False,
            "contact_unavailable",
        )
        assert limiter.admit_contact("not-an-ip", client=db, now=now) == (
            False,
            "contact_unavailable",
        )

    # Fail closed on missing table
    with patch.dict(os.environ, _contact_env(RATE_LIMIT_TABLE=""), clear=False):
        assert limiter.admit_contact("198.51.100.50", client=db, now=now) == (
            False,
            "contact_unavailable",
        )

    # Fail closed on missing/short salt
    with patch.dict(os.environ, _contact_env(RATE_LIMIT_IP_SALT="short"), clear=False):
        assert limiter.admit_contact("198.51.100.50", client=db, now=now) == (
            False,
            "contact_unavailable",
        )

    # Fail closed on unexpected DynamoDB error
    class BrokenDynamo:
        def update_item(self, **kwargs):
            raise RuntimeError("SECRET_DYNAMO_ERROR")

    with patch.dict(os.environ, _contact_env(), clear=False):
        assert limiter.admit_contact(
            "198.51.100.50", client=BrokenDynamo(), now=now
        ) == (
            False,
            "contact_unavailable",
        )


def test_internal_canary_and_kill_switch_refuse_before_quota():
    args = contact.SendContactMessageInput.model_validate(VALID_ARGS)
    with (
        patch.dict(os.environ, _contact_env(), clear=False),
        patch.object(limiter, "admit_contact") as quota_mock,
        patch.object(contact, "_post_contact") as post_mock,
    ):
        canary_res = contact.execute(
            "send_contact_message",
            args,
            VERSION,
            telemetry_class="internal",
            source_ip="127.0.0.1",
        )
    assert canary_res["data"]["ok"] is False
    assert canary_res["data"]["delivered"] is False
    assert canary_res["data"]["error_code"] == "contact_disabled"
    assert canary_res["data"]["fallback_url"] == "https://caskeycoding.com/contact"
    quota_mock.assert_not_called()
    post_mock.assert_not_called()

    with (
        patch.dict(
            os.environ, _contact_env(PUBLIC_MCP_CONTACT_ENABLED="false"), clear=False
        ),
        patch.object(limiter, "admit_contact") as quota_mock,
        patch.object(contact, "_post_contact") as post_mock,
    ):
        disabled_res = contact.execute(
            "send_contact_message",
            args,
            VERSION,
            telemetry_class="external",
            source_ip="198.51.100.5",
        )
    assert disabled_res["data"]["ok"] is False
    assert disabled_res["data"]["error_code"] == "contact_disabled"
    assert disabled_res["data"]["fallback_url"] == "https://caskeycoding.com/contact"
    quota_mock.assert_not_called()
    post_mock.assert_not_called()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://ekdxh5722g.execute-api.us-east-1.amazonaws.com/prod/contact",  # non-HTTPS
        "https://evil.invalid/contact",
        "https://169.254.169.254/latest/meta-data/",
        "https://caskeycoding.com.evil.invalid/contact",
        "https://user:pass@caskeycoding.com/contact",
        "https://caskeycoding.com:8443/contact",
        "file:///etc/passwd",
    ],
)
def test_ssrf_non_allowlisted_contact_url_refused_before_quota(bad_url):
    assert not contact.is_allowed_contact_url(bad_url)
    args = contact.SendContactMessageInput.model_validate(VALID_ARGS)
    with (
        patch.dict(
            os.environ, _contact_env(PUBLIC_MCP_CONTACT_URL=bad_url), clear=False
        ),
        patch.object(limiter, "admit_contact") as quota_mock,
        patch.object(contact, "_post_contact") as post_mock,
    ):
        res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.9"
        )
    assert res["data"]["ok"] is False
    assert res["data"]["error_code"] == "contact_unavailable"
    assert res["data"]["fallback_url"] == "https://caskeycoding.com/contact"
    quota_mock.assert_not_called()
    post_mock.assert_not_called()


def test_redirect_handler_blocks_non_allowlisted_redirect_target():
    redirect_handler = contact._AllowlistedRedirectHandler()
    req = urllib.request.Request(contact.DEFAULT_CONTACT_API_URL, method="POST")
    with pytest.raises(urllib.error.HTTPError):
        redirect_handler.redirect_request(
            req, None, 302, "Found", {}, "https://169.254.169.254/latest/meta-data"
        )
    with pytest.raises(urllib.error.HTTPError):
        redirect_handler.redirect_request(
            req, None, 302, "Found", {}, "http://caskeycoding.com/contact"
        )


@pytest.mark.parametrize(
    "effect",
    [
        urllib.error.HTTPError(
            contact.DEFAULT_CONTACT_API_URL,
            502,
            "SECRET_UPSTREAM_502_BODY",
            {},
            io.BytesIO(b"SECRET_UPSTREAM_BODY"),
        ),
        TimeoutError("SECRET_TIMEOUT_DETAIL"),
        urllib.error.URLError("SECRET_DNS_DETAIL"),
        502,
    ],
)
def test_upstream_failure_and_timeout_hide_raw_errors(effect):
    args = contact.SendContactMessageInput.model_validate(VALID_ARGS)
    post_patch = (
        patch.object(contact, "_post_contact", return_value=effect)
        if isinstance(effect, int)
        else patch.object(contact, "_post_contact", side_effect=effect)
    )
    with (
        patch.dict(os.environ, _contact_env(), clear=False),
        patch.object(limiter, "admit_contact", return_value=(True, None)),
        post_patch,
    ):
        res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.12"
        )
    data = res["data"]
    assert data["ok"] is False
    assert data["delivered"] is False
    assert data["error_code"] == "contact_delivery_failed"
    assert data["fallback_url"] == "https://caskeycoding.com/contact"
    wire = json.dumps(res)
    assert "SECRET_" not in wire
    assert VALID_ARGS["email"] not in wire
    assert VALID_ARGS["message"] not in wire


def test_handler_source_ip_contextvar_and_zero_pii_in_metrics():
    seen_ips: list[str | None] = []

    def fake_admit_contact(ip, **kwargs):
        seen_ips.append(ip)
        return True, None

    pii_name = "SENSITIVE_SENDER_NAME"
    pii_email = "sensitive.sender@private-domain.org"
    pii_message = (
        "SENSITIVE_MESSAGE_BODY discussing private architecture and custom workflows."
    )
    pii_ip = "203.0.113.77"

    rpc_event = event(
        {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {
                "name": "send_contact_message",
                "arguments": {
                    "name": pii_name,
                    "email": pii_email,
                    "topic": "engineering",
                    "message": pii_message,
                },
            },
        }
    )
    rpc_event["requestContext"]["http"]["sourceIp"] = pii_ip

    captured = io.StringIO()
    sink = logging.StreamHandler(captured)
    logging.getLogger().addHandler(sink)
    try:
        with (
            patch.dict(os.environ, _contact_env(), clear=False),
            patch("public_mcp.handler.admit", return_value=True),
            patch.object(limiter, "admit_contact", side_effect=fake_admit_contact),
            patch.object(contact, "_post_contact", return_value=200),
        ):
            resp = handler(rpc_event, {})
    finally:
        logging.getLogger().removeHandler(sink)

    assert resp["statusCode"] == 200
    assert seen_ips == [pii_ip]
    # ContextVar is always reset after handler completes
    assert contact.get_request_source_ip() is None

    body = json.loads(resp["body"])
    assert body["result"]["isError"] is False
    assert body["result"]["structuredContent"]["data"]["ok"] is True
    assert body["result"]["structuredContent"]["data"]["delivered"] is True

    # Metrics log contains strictly schema dimensions and ZERO PII
    log_text = captured.getvalue()
    rows = [json.loads(line) for line in log_text.splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["tool"] == "send_contact_message"
    assert rows[0]["version"] == VERSION
    assert rows[0]["outcome"] == "ok"
    assert rows[0]["client_family"] == "unknown"
    assert rows[0]["transport"] == "mcp"
    assert set(rows[0]) == {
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
    }
    for sentinel in (pii_name, pii_email, pii_message, pii_ip):
        assert sentinel not in log_text
        assert sentinel not in resp["body"]


def test_handler_contact_failure_records_error_outcome_with_zero_pii():
    pii_name = "FAIL_SENDER_NAME"
    pii_email = "fail.sender@private-domain.org"
    pii_message = "FAIL_MESSAGE_BODY that triggers a simulated 502 upstream failure."
    pii_ip = "203.0.113.88"

    rpc_event = event(
        {
            "jsonrpc": "2.0",
            "id": 43,
            "method": "tools/call",
            "params": {
                "name": "send_contact_message",
                "arguments": {
                    "name": pii_name,
                    "email": pii_email,
                    "topic": "general",
                    "message": pii_message,
                },
            },
        }
    )
    rpc_event["requestContext"]["http"]["sourceIp"] = pii_ip

    captured = io.StringIO()
    sink = logging.StreamHandler(captured)
    logging.getLogger().addHandler(sink)
    try:
        with (
            patch.dict(os.environ, _contact_env(), clear=False),
            patch("public_mcp.handler.admit", return_value=True),
            patch.object(
                limiter, "admit_contact", return_value=(False, "contact_rate_limited")
            ),
        ):
            resp = handler(rpc_event, {})
    finally:
        logging.getLogger().removeHandler(sink)

    assert resp["statusCode"] == 200
    assert contact.get_request_source_ip() is None
    structured = json.loads(resp["body"])["result"]["structuredContent"]
    assert structured["data"]["ok"] is False
    assert structured["data"]["error_code"] == "contact_rate_limited"
    assert structured["data"]["fallback_url"] == "https://caskeycoding.com/contact"

    log_text = captured.getvalue()
    rows = [json.loads(line) for line in log_text.splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["tool"] == "send_contact_message"
    assert rows[0]["outcome"] == "error"
    for sentinel in (pii_name, pii_email, pii_message, pii_ip):
        assert sentinel not in log_text
        assert sentinel not in resp["body"]


def test_send_contact_message_result_model_rejects_inconsistent_states():
    with pytest.raises(ValidationError):
        contact.SendContactMessageData.model_validate(
            {
                "ok": True,
                "delivered": False,
                "topic": "general",
                "note": "ok",
                "mode": "action",
            }
        )
    with pytest.raises(ValidationError):
        contact.SendContactMessageData.model_validate(
            {
                "ok": False,
                "delivered": False,
                "topic": "general",
                "error_code": "contact_disabled",
                "fallback_url": None,
                "mode": "action",
            }
        )
