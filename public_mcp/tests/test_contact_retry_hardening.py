"""Retry-safe idempotent contact delivery, SSRF/input contract, and atomic limiter tests.

All outbound HTTP traffic in this module targets an in-process localhost
FakeContactSink bound to 127.0.0.1:0. Zero external network calls are made.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import http.client
import json
import os
import re
import socket
import ssl
import sys
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from public_mcp import contact, limiter
from public_mcp.content import Corpus
from public_mcp.registry import VERSION, catalog_hash
from public_mcp.server import PublicServer
from public_mcp.tests.test_public_mcp import SALT

BASE_ARGS = {
    "name": "Ada Lovelace",
    "email": "ada@analytical-engine.org",
    "topic": "engineering",
    "message": (
        "Enjoyed your article on distributed reliability and wanted to ask "
        "about idempotent contact retries."
    ),
}


def _env(**overrides: str) -> dict[str, str]:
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


class FakeConditionalCheckFailed(Exception):
    def __init__(self, message: str = "conditional check failed"):
        super().__init__(message)
        self.response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class FakeTransactionCanceled(Exception):
    def __init__(self, reasons: list[dict[str, str]]):
        super().__init__("transaction canceled")
        self.response = {
            "Error": {"Code": "TransactionCanceledException"},
            "CancellationReasons": reasons,
        }


class FakeTransactionalDynamoClient:
    """In-memory DynamoDB emulator supporting atomic transact_write_items and update_item."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.tx_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    @staticmethod
    def _validate_attr_names(
        expr: str | None,
        names: dict[str, str] | None,
    ) -> None:
        if expr and "#state" in expr:
            assert names == {"#state": "state"}

    @staticmethod
    def _eval_condition(
        item: dict[str, Any] | None,
        expr: str | None,
        values: dict[str, dict[str, str]],
        names: dict[str, str] | None = None,
    ) -> bool:
        FakeTransactionalDynamoClient._validate_attr_names(expr, names)
        if not expr:
            return True
        norm = " ".join(expr.split())
        if norm == "attribute_not_exists(attempts) OR attempts < :maximum":
            if item is None or "attempts" not in item:
                return True
            return int(item["attempts"]) < int(values[":maximum"]["N"])
        if norm == "attribute_not_exists(pk) OR replay_until <= :now":
            if item is None or "pk" not in item:
                return True
            return int(item.get("replay_until", 0)) <= int(values[":now"]["N"])
        if (
            norm
            == "replay_until > :now AND (#state = :retryable OR (#state = :pending AND lease_until <= :now))"
        ):
            if item is None:
                return False
            now = int(values[":now"]["N"])
            if int(item.get("replay_until", 0)) <= now:
                return False
            state = item.get("state")
            if state == values[":retryable"]["S"]:
                return True
            return (
                state == values[":pending"]["S"]
                and int(item.get("lease_until", 0)) <= now
            )
        if norm == "replay_until > :now AND #state = :delivered":
            return (
                item is not None
                and int(item.get("replay_until", 0)) > int(values[":now"]["N"])
                and item.get("state") == values[":delivered"]["S"]
            )
        if norm == "replay_until > :now AND #state = :ambiguous":
            return (
                item is not None
                and int(item.get("replay_until", 0)) > int(values[":now"]["N"])
                and item.get("state") == values[":ambiguous"]["S"]
            )
        if norm == "replay_until > :now AND #state = :pending AND lease_until > :now":
            now = int(values[":now"]["N"])
            return (
                item is not None
                and int(item.get("replay_until", 0)) > now
                and item.get("state") == values[":pending"]["S"]
                and int(item.get("lease_until", 0)) > now
            )
        if norm == "replay_until > :now AND #state = :failed":
            return (
                item is not None
                and int(item.get("replay_until", 0)) > int(values[":now"]["N"])
                and item.get("state") == values[":failed"]["S"]
            )
        if norm == "attempt_token = :token AND #state = :pending":
            return (
                item is not None
                and item.get("attempt_token") == values[":token"]["S"]
                and item.get("state") == values[":pending"]["S"]
            )
        raise AssertionError(f"Unsupported ConditionExpression in fake: {expr}")

    @staticmethod
    def _apply_update(
        store: dict[str, dict[str, Any]],
        params: dict[str, Any],
    ) -> None:
        pk = params["Key"]["pk"]["S"]
        item = store.setdefault(pk, {"pk": pk})
        expr = " ".join(params["UpdateExpression"].split())
        names = params.get("ExpressionAttributeNames")
        FakeTransactionalDynamoClient._validate_attr_names(expr, names)
        values = params["ExpressionAttributeValues"]

        if expr == "SET expires_at = :ttl ADD attempts :one":
            item["expires_at"] = int(values[":ttl"]["N"])
            item["attempts"] = int(item.get("attempts", 0)) + int(values[":one"]["N"])
            return
        if (
            expr
            == "SET #state = :pending, attempt_token = :token, created_at = :now, replay_until = :replay_until, lease_until = :lease, expires_at = :ttl"
        ):
            item["state"] = values[":pending"]["S"]
            item["attempt_token"] = values[":token"]["S"]
            item["created_at"] = int(values[":now"]["N"])
            item["replay_until"] = int(values[":replay_until"]["N"])
            item["lease_until"] = int(values[":lease"]["N"])
            item["expires_at"] = int(values[":ttl"]["N"])
            return
        if (
            expr
            == "SET #state = :pending, attempt_token = :token, lease_until = :lease"
        ):
            item["state"] = values[":pending"]["S"]
            item["attempt_token"] = values[":token"]["S"]
            item["lease_until"] = int(values[":lease"]["N"])
            return
        if expr == "SET #state = :state, lease_until = :zero":
            item["state"] = values[":state"]["S"]
            item["lease_until"] = int(values[":zero"]["N"])
            return
        if expr in (
            "SET #state = :delivered",
            "SET #state = :ambiguous",
            "SET #state = :pending",
            "SET #state = :failed",
        ):
            placeholder = expr.split(" = ", 1)[1]
            item["state"] = values[placeholder]["S"]
            return
        raise AssertionError(f"Unsupported UpdateExpression in fake: {expr}")

    def transact_write_items(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self.tx_calls.append(kwargs)
            transact_items = kwargs["TransactItems"]
            reasons: list[dict[str, str]] = []
            any_failed = False
            for entry in transact_items:
                update = entry["Update"]
                pk = update["Key"]["pk"]["S"]
                ok = self._eval_condition(
                    self.items.get(pk),
                    update.get("ConditionExpression"),
                    update.get("ExpressionAttributeValues", {}),
                    update.get("ExpressionAttributeNames"),
                )
                if ok:
                    reasons.append({"Code": "None"})
                else:
                    reasons.append({"Code": "ConditionalCheckFailed"})
                    any_failed = True
            if any_failed:
                # Strict atomic rollback: no item in self.items is mutated.
                raise FakeTransactionCanceled(reasons)
            staged = copy.deepcopy(self.items)
            for entry in transact_items:
                self._apply_update(staged, entry["Update"])
            self.items = staged
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def update_item(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self.update_calls.append(kwargs)
            pk = kwargs["Key"]["pk"]["S"]
            ok = self._eval_condition(
                self.items.get(pk),
                kwargs.get("ConditionExpression"),
                kwargs.get("ExpressionAttributeValues", {}),
                kwargs.get("ExpressionAttributeNames"),
            )
            if not ok:
                raise FakeConditionalCheckFailed()
            self._apply_update(self.items, kwargs)
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def attempts(self, pk: str) -> int:
        return int(self.items.get(pk, {}).get("attempts", 0))

    def idem_records(self) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in self.items.items() if k.startswith("contact:idem:")}


class FakeContactSink:
    """Localhost HTTP test double for the upstream /contact endpoint.

    Supports scripted per-request behaviors including:
    - numeric HTTP status responses (200, 400, 429, 500, 501, 502, 503, 504)
    - ("redirect", location_url) returning HTTP 302 with Location header
    - "accept_then_drop_response": reads and records the accepted POST payload
      into `self.accepted` and abruptly closes the TCP socket with zero response
    - ("gate", entered_event, release_event, status): pauses mid-request to test
      concurrent in-flight PENDING lease guards deterministically
    """

    def __init__(self, script: list[Any]):
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.accepted: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/contact"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _make_handler(self):
        sink = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                with sink._lock:
                    idx = len(sink.requests)
                    sink.requests.append(
                        {
                            "path": self.path,
                            "payload": payload,
                            "headers": dict(self.headers),
                        }
                    )
                    action = sink.script[idx] if idx < len(sink.script) else 200

                if action == "accept_then_drop_response":
                    with sink._lock:
                        sink.accepted.append(payload)
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()
                    return

                if isinstance(action, tuple) and action[0] == "gate":
                    _, entered, release, status = action
                    entered.set()
                    release.wait(timeout=5.0)
                    action = status

                if isinstance(action, tuple) and action[0] == "redirect":
                    _, location = action
                    self.send_response(302)
                    self.send_header("Location", location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                status = int(action)
                if 200 <= status < 300:
                    with sink._lock:
                        sink.accepted.append(payload)
                body = (
                    b'{"ok":true}' if 200 <= status < 300 else b'{"error":"upstream"}'
                )
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)
        return False


def _route_to_localhost_sink(sink: FakeContactSink):
    """Patch _post_contact to exercise the real _post_contact transport against localhost."""
    real_post = contact._REAL_POST_CONTACT

    def routed_post(url: str, payload: dict[str, str]) -> int:
        assert contact.is_allowed_contact_url(url)
        return real_post(sink.url, payload, timeout=contact.CONTACT_TIMEOUT_SECONDS)

    return patch.object(contact, "_post_contact", side_effect=routed_post)


# ---------------------------------------------------------------------------
# 1. Retry-safe idempotent contact delivery + ambiguous lost-response safety
# ---------------------------------------------------------------------------


def test_transient_503_then_200_in_call_retry_uses_one_quota_slot():
    db = FakeTransactionalDynamoClient()
    now = 1800000000
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink([503, 200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        patch.object(contact, "RETRY_BACKOFF_SECONDS", 0.01),
        _route_to_localhost_sink(sink),
    ):
        res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.10"
        )

    assert res["data"]["ok"] is True
    assert res["data"]["delivered"] is True
    assert len(sink.requests) == 2
    assert len(sink.accepted) == 1
    assert db.attempts(f"contact:day:{day}") == 1

    peer_pk = (
        f"contact:peer:{day}:"
        f"{limiter.contact_peer_key(SALT.encode(), day, '198.51.100.10')}"
    )
    assert db.attempts(peer_pk) == 1

    idem_records = db.idem_records()
    assert len(idem_records) == 1
    idem_pk, record = next(iter(idem_records.items()))
    assert record["state"] == limiter.STATE_DELIVERED
    assert record["created_at"] == now
    assert record["replay_until"] == now + 86_400
    assert record["expires_at"] == now + 172_800

    # Zero PII in DynamoDB keys or records.
    serialized_db = json.dumps(db.items)
    for secret in (
        "198.51.100.10",
        BASE_ARGS["email"],
        BASE_ARGS["name"],
        BASE_ARGS["message"],
    ):
        assert secret not in serialized_db
        assert secret not in idem_pk


def test_full_outage_503_then_later_caller_retry_200_reuses_quota_even_when_full():
    db = FakeTransactionalDynamoClient()
    now = 1800000100
    day = now // 86400
    # Cap per-IP to 1 so after Call 1 reserves the only slot, quota is already full!
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink([503, 503, 200]) as sink,
        patch.dict(os.environ, _env(CONTACT_LIMIT_PER_IP_DAY="1"), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        patch.object(contact, "RETRY_BACKOFF_SECONDS", 0.01),
        _route_to_localhost_sink(sink),
    ):
        first = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.11"
        )
        assert first["data"]["ok"] is False
        assert first["data"]["delivered"] is False
        assert first["data"]["error_code"] == "contact_delivery_failed"
        assert len(sink.requests) == 2
        assert len(sink.accepted) == 0
        assert db.attempts(f"contact:day:{day}") == 1
        assert (
            next(iter(db.idem_records().values()))["state"] == limiter.STATE_RETRYABLE
        )

        # Distinct message from same peer is rate-limited (quota 1/1 is full).
        distinct_args = contact.SendContactMessageInput.model_validate(
            {
                **BASE_ARGS,
                "message": "A completely different message that should be rate-limited now.",
            }
        )
        blocked = contact.execute(
            "send_contact_message", distinct_args, VERSION, source_ip="198.51.100.11"
        )
        assert blocked["data"]["ok"] is False
        assert blocked["data"]["error_code"] == "contact_rate_limited"
        assert len(sink.requests) == 2

        # Caller retry of the original message reuses its reserved quota slot and succeeds!
        second = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.11"
        )

    assert second["data"]["ok"] is True
    assert second["data"]["delivered"] is True
    assert len(sink.requests) == 3
    assert len(sink.accepted) == 1
    assert db.attempts(f"contact:day:{day}") == 1
    assert next(iter(db.idem_records().values()))["state"] == limiter.STATE_DELIVERED


def test_accept_then_drop_response_marks_ambiguous_and_never_resends():
    """Mandatory acceptance test: lost response after server acceptance must NEVER resend."""
    db = FakeTransactionalDynamoClient()
    now = 1800000200
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink(["accept_then_drop_response", 200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        call_1 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.20"
        )
        # Call 1: sink accepted exactly 1 request, zero automatic resend, honest unconfirmed error.
        assert len(sink.accepted) == 1
        assert len(sink.requests) == 1
        assert call_1["data"]["ok"] is False
        assert call_1["data"]["delivered"] is False
        assert call_1["data"]["error_code"] == "contact_delivery_failed"
        assert call_1["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE
        assert call_1["data"]["fallback_url"] == contact.CASKEYCODING_CONTACT_URL
        assert db.attempts(f"contact:day:{day}") == 1
        assert (
            next(iter(db.idem_records().values()))["state"] == limiter.STATE_AMBIGUOUS
        )

        # Validate strict output contract compatibility.
        contact.SendContactMessageResult.model_validate(call_1, strict=True)

        # Call 2 (caller retries identical message): MUST NOT re-forward and MUST NOT burn quota!
        call_2 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.20"
        )

    assert len(sink.accepted) == 1
    assert len(sink.requests) == 1
    assert db.attempts(f"contact:day:{day}") == 1
    assert call_2["data"]["ok"] is False
    assert call_2["data"]["delivered"] is False
    assert call_2["data"]["error_code"] == "contact_delivery_failed"
    assert call_2["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE
    contact.SendContactMessageResult.model_validate(call_2, strict=True)


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("SECRET_TIMEOUT"),
        OSError("SECRET_SOCK_IO_ERROR"),
        urllib.error.URLError(TimeoutError("SECRET_WRAPPED_TIMEOUT")),
        urllib.error.URLError(ssl.SSLEOFError("SECRET_TLS_EOF")),
        ssl.SSLEOFError("SECRET_DIRECT_TLS_EOF"),
        ssl.SSLError("SECRET_GENERIC_TLS_ERROR"),
        http.client.RemoteDisconnected("SECRET_REMOTE_DISCONNECT"),
        http.client.BadStatusLine("SECRET_BAD_STATUS"),
        http.client.IncompleteRead(b"SECRET_PARTIAL"),
        ConnectionResetError("SECRET_CONN_RESET"),
    ],
)
def test_uncertain_transport_errors_mark_ambiguous_and_never_resend(exc):
    db = FakeTransactionalDynamoClient()
    now = 1800000250
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    calls = 0

    def failing_post(url, payload):
        nonlocal calls
        calls += 1
        raise exc

    with (
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        patch.object(contact, "_post_contact", side_effect=failing_post),
    ):
        r1 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.21"
        )
        r2 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.21"
        )

    assert calls == 1
    assert db.attempts(f"contact:day:{day}") == 1
    assert next(iter(db.idem_records().values()))["state"] == limiter.STATE_AMBIGUOUS
    for res in (r1, r2):
        assert res["data"]["ok"] is False
        assert res["data"]["error_code"] == "contact_delivery_failed"
        assert res["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE
        assert "SECRET_" not in json.dumps(res)


@pytest.mark.parametrize(
    "pre_write_exc",
    [
        urllib.error.URLError(ConnectionRefusedError("refused")),
        ConnectionRefusedError("direct_refused"),
        urllib.error.URLError(socket.gaierror(11001, "dns_failed")),
        socket.gaierror(11001, "direct_dns_failed"),
        urllib.error.URLError(ssl.SSLCertVerificationError("cert_invalid")),
        ssl.SSLCertVerificationError("direct_cert_invalid"),
    ],
)
def test_pre_write_connect_dns_and_tls_cert_errors_mark_retryable_and_reuse_quota(
    pre_write_exc,
):
    db = FakeTransactionalDynamoClient()
    now = 1800000275
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    attempts = 0

    def flaky_post(url, payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise pre_write_exc
        return 200

    with (
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        patch.object(contact, "_post_contact", side_effect=flaky_post),
    ):
        r1 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.22"
        )
        assert (
            attempts == 1
        )  # No blind in-call retry on pre-write transport setup errors
        assert r1["data"]["ok"] is False
        assert r1["data"]["note"] is None
        assert (
            next(iter(db.idem_records().values()))["state"] == limiter.STATE_RETRYABLE
        )
        assert db.attempts(f"contact:day:{day}") == 1

        r2 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.22"
        )

    assert attempts == 2
    assert r2["data"]["ok"] is True
    assert r2["data"]["delivered"] is True
    assert db.attempts(f"contact:day:{day}") == 1
    assert next(iter(db.idem_records().values()))["state"] == limiter.STATE_DELIVERED


def test_duplicate_post_delivered_replay_skips_sink_and_quota():
    db = FakeTransactionalDynamoClient()
    now = 1800000300
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    upper_email_args = contact.SendContactMessageInput.model_validate(
        {**BASE_ARGS, "email": BASE_ARGS["email"].upper()}
    )

    with (
        FakeContactSink([200]) as sink,
        patch.dict(os.environ, _env(CONTACT_LIMIT_PER_IP_DAY="1"), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        first = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.30"
        )
        replay = contact.execute(
            "send_contact_message", upper_email_args, VERSION, source_ip="198.51.100.30"
        )

    assert first["data"]["ok"] is True
    assert first["data"]["delivered"] is True
    assert replay["data"]["ok"] is True
    assert replay["data"]["delivered"] is True
    assert len(sink.requests) == 1
    assert len(sink.accepted) == 1
    assert db.attempts(f"contact:day:{day}") == 1


@pytest.mark.parametrize("mode", ["delivered", "ambiguous"])
def test_cross_midnight_replay_preserves_delivered_and_ambiguous_with_zero_new_quota(
    mode,
):
    """23:59:59Z -> 00:00:01Z uses one contact:idem:<digest> key, 0 resends, 0 day+1 quota."""
    db = FakeTransactionalDynamoClient()
    t_before_midnight = int(datetime(2026, 12, 27, 23, 59, 59, tzinfo=UTC).timestamp())
    t_after_midnight = int(datetime(2026, 12, 28, 0, 0, 1, tzinfo=UTC).timestamp())
    day_1 = t_before_midnight // 86400
    day_2 = t_after_midnight // 86400
    assert day_2 == day_1 + 1

    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    script = [200, 200] if mode == "delivered" else ["accept_then_drop_response", 200]

    with (
        FakeContactSink(script) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        _route_to_localhost_sink(sink),
    ):
        with patch.object(limiter.time, "time", return_value=t_before_midnight):
            r1 = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.31"
            )
        with patch.object(limiter.time, "time", return_value=t_after_midnight):
            r2 = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.31"
            )

    assert len(sink.requests) == 1
    assert len(sink.accepted) == 1
    assert len(db.idem_records()) == 1
    idem_pk = next(iter(db.idem_records()))
    assert re.fullmatch(r"contact:idem:[0-9a-f]{64}", idem_pk)
    assert db.attempts(f"contact:day:{day_1}") == 1
    assert db.attempts(f"contact:day:{day_2}") == 0

    if mode == "delivered":
        assert r1["data"]["ok"] is True
        assert r2["data"]["ok"] is True
        assert r2["data"]["delivered"] is True
    else:
        assert r1["data"]["ok"] is False
        assert r1["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE
        assert r2["data"]["ok"] is False
        assert r2["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE


@pytest.mark.parametrize("mode", ["delivered", "ambiguous"])
def test_exact_24h_logical_replay_boundary_vs_48h_physical_ttl(mode):
    """T0 + 86_399 replays/preserves; T0 + 86_400 re-initializes atomically while TTL is active."""
    db = FakeTransactionalDynamoClient()
    t0 = 1800000000
    day_0 = t0 // 86400
    day_1 = (t0 + 86_400) // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    script = [200, 200] if mode == "delivered" else ["accept_then_drop_response", 200]

    with (
        FakeContactSink(script) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        _route_to_localhost_sink(sink),
    ):
        with patch.object(limiter.time, "time", return_value=t0):
            r0 = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.32"
            )
        idem_pk, rec_t0 = next(iter(db.idem_records().items()))
        token_0 = rec_t0["attempt_token"]
        assert rec_t0["created_at"] == t0
        assert rec_t0["replay_until"] == t0 + 86_400
        assert rec_t0["expires_at"] == t0 + 172_800

        # T0 + 86_399: still strictly inside 24h guaranteed logical replay window.
        with patch.object(limiter.time, "time", return_value=t0 + 86_399):
            r_just_before = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.32"
            )
        assert len(sink.requests) == 1
        assert db.attempts(f"contact:day:{day_0}") == 1
        assert db.attempts(f"contact:day:{day_1}") == 0
        if mode == "delivered":
            assert r0["data"]["ok"] is True
            assert r_just_before["data"]["ok"] is True
        else:
            assert r0["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE
            assert r_just_before["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE

        # T0 + 86_400: physical record still exists (expires_at = T0 + 172_800),
        # but logical replay window expired -> atomic fresh reservation with new token!
        assert db.items[idem_pk]["expires_at"] > t0 + 86_400
        with patch.object(limiter.time, "time", return_value=t0 + 86_400):
            r_at_24h = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.32"
            )

    assert r_at_24h["data"]["ok"] is True
    assert r_at_24h["data"]["delivered"] is True
    assert len(sink.requests) == 2
    assert db.attempts(f"contact:day:{day_1}") == 1
    rec_after = db.items[idem_pk]
    assert rec_after["state"] == limiter.STATE_DELIVERED
    assert rec_after["created_at"] == t0 + 86_400
    assert rec_after["replay_until"] == t0 + 172_800
    assert rec_after["expires_at"] == t0 + 259_200
    assert rec_after["attempt_token"] != token_0


def test_stalled_worker_a_cannot_overwrite_reclaimed_worker_b_ambiguous_state():
    """Fencing regression: Stalled A -> Reclaimed B (AMBIGUOUS) -> Stale A RETRYABLE -> Caller C."""
    db = FakeTransactionalDynamoClient()
    t0 = 1800000350
    day = t0 // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with patch.dict(os.environ, _env(), clear=False):
        # 1. Worker A reserves at t0.
        res_a = limiter.reserve_contact_delivery(
            "198.51.100.35",
            email=args.email,
            topic=args.topic,
            name=args.name,
            message=args.message,
            client=db,
            now=t0,
            lease_seconds=15,
        )
        assert res_a.decision == "send"
        assert res_a.idem_pk is not None
        assert res_a.attempt_token is not None
        assert res_a.lease_until == t0 + 15

        # 2. Worker B reclaims the expired lease at t0 + 16 with a new fencing token.
        res_b = limiter.reserve_contact_delivery(
            "198.51.100.35",
            email=args.email,
            topic=args.topic,
            name=args.name,
            message=args.message,
            client=db,
            now=t0 + 16,
            lease_seconds=15,
        )
        assert res_b.decision == "send"
        assert res_b.idem_pk == res_a.idem_pk
        assert res_b.attempt_token is not None
        assert res_b.attempt_token != res_a.attempt_token
        assert res_b.lease_until == t0 + 31

        # 3. Worker B experiences lost response and records AMBIGUOUS at t0 + 17.
        assert (
            limiter.complete_contact_delivery(
                res_b.idem_pk,
                limiter.STATE_AMBIGUOUS,
                attempt_token=res_b.attempt_token,
                client=db,
                now=t0 + 17,
            )
            is True
        )
        assert db.items[res_b.idem_pk]["state"] == limiter.STATE_AMBIGUOUS

        # 4. Stalled Worker A attempts late RETRYABLE completion at t0 + 18 -> FENCED!
        assert (
            limiter.complete_contact_delivery(
                res_a.idem_pk,
                limiter.STATE_RETRYABLE,
                attempt_token=res_a.attempt_token,
                client=db,
                now=t0 + 18,
            )
            is False
        )
        assert db.items[res_b.idem_pk]["state"] == limiter.STATE_AMBIGUOUS

        # 5. Caller C arrives at t0 + 19 -> still sees AMBIGUOUS, 0 resend, 1 total quota slot!
        with (
            FakeContactSink([200]) as sink,
            patch.object(limiter, "_dynamodb_client", return_value=db),
            patch.object(limiter.time, "time", return_value=t0 + 19),
            _route_to_localhost_sink(sink),
        ):
            res_c = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.35"
            )

    assert len(sink.requests) == 0
    assert res_c["data"]["ok"] is False
    assert res_c["data"]["error_code"] == "contact_delivery_failed"
    assert res_c["data"]["note"] == contact.AMBIGUOUS_DELIVERY_NOTE
    assert db.attempts(f"contact:day:{day}") == 1


def test_pre_send_lease_expiry_guard_refuses_initial_post_and_in_call_retry():
    db = FakeTransactionalDynamoClient()
    t0 = 1800000380
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    # Case 1: Clock advances past lease_until before attempt 0 -> 0 HTTP POSTs made.
    clock_values = iter([t0, t0 + 15])
    with (
        FakeContactSink([200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", side_effect=lambda: next(clock_values)),
        _route_to_localhost_sink(sink),
    ):
        res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.36"
        )
    assert res["data"]["ok"] is False
    assert res["data"]["error_code"] == "contact_unavailable"
    assert len(sink.requests) == 0

    # Case 2: Attempt 0 runs while lease is valid (returns 503), then lease expires
    # before retry -> refuses to transmit attempt 1!
    db2 = FakeTransactionalDynamoClient()
    now_box = [t0]

    def advancing_post(url, payload):
        now_box[0] = t0 + 15  # Lease expires during attempt 0
        return 503

    with (
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db2),
        patch.object(limiter.time, "time", side_effect=lambda: now_box[0]),
        patch.object(contact, "RETRY_BACKOFF_SECONDS", 0.01),
        patch.object(contact, "_post_contact", side_effect=advancing_post) as post_mock,
    ):
        res2 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.37"
        )
    assert res2["data"]["ok"] is False
    assert res2["data"]["error_code"] == "contact_delivery_failed"
    assert post_mock.call_count == 1


def test_concurrent_active_pending_lease_blocks_double_delivery_and_double_quota():
    db = FakeTransactionalDynamoClient()
    now = 1800000400
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    entered = threading.Event()
    release = threading.Event()
    first_result: dict[str, Any] = {}

    with (
        FakeContactSink([("gate", entered, release, 200)]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):

        def run_first():
            first_result["res"] = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.40"
            )

        worker = threading.Thread(target=run_first)
        worker.start()
        assert entered.wait(timeout=5.0)

        # Concurrent duplicate arrives while first call holds active PENDING lease.
        concurrent = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.40"
        )
        release.set()
        worker.join(timeout=5.0)

    assert concurrent["data"]["ok"] is False
    assert concurrent["data"]["delivered"] is False
    assert concurrent["data"]["error_code"] == "contact_unavailable"
    assert first_result["res"]["data"]["ok"] is True
    assert first_result["res"]["data"]["delivered"] is True
    assert len(sink.requests) == 1
    assert len(sink.accepted) == 1
    assert db.attempts(f"contact:day:{day}") == 1


def test_expired_pending_lease_reclaims_original_quota_slot():
    db = FakeTransactionalDynamoClient()
    t0 = 1800000500
    day = t0 // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink([200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        _route_to_localhost_sink(sink),
    ):
        # Reserve at t0 and simulate a crashed worker leaving PENDING with lease_until = t0 + 15.
        res = limiter.reserve_contact_delivery(
            "198.51.100.41",
            email=args.email,
            topic=args.topic,
            name=args.name,
            message=args.message,
            client=db,
            now=t0,
            lease_seconds=15,
        )
        assert (res.decision, res.error_code) == ("send", None)
        assert res.idem_pk is not None
        assert db.attempts(f"contact:day:{day}") == 1

        # Before lease expiry: rejected as in_progress.
        with patch.object(limiter.time, "time", return_value=t0 + 10):
            blocked = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.41"
            )
        assert blocked["data"]["ok"] is False
        assert blocked["data"]["error_code"] == "contact_unavailable"
        assert len(sink.requests) == 0

        # After lease expiry: reclaimed without consuming a second quota slot.
        with patch.object(limiter.time, "time", return_value=t0 + 16):
            recovered = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.41"
            )

    assert recovered["data"]["ok"] is True
    assert recovered["data"]["delivered"] is True
    assert len(sink.requests) == 1
    assert db.attempts(f"contact:day:{day}") == 1
    assert db.items[res.idem_pk]["state"] == limiter.STATE_DELIVERED


@pytest.mark.parametrize("status_code", [400, 403, 404, 422, 429])
def test_4xx_is_never_retried_in_call(status_code):
    db = FakeTransactionalDynamoClient()
    now = 1800000600
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink([status_code, 200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.50"
        )

    assert res["data"]["ok"] is False
    assert res["data"]["delivered"] is False
    assert res["data"]["error_code"] == "contact_delivery_failed"
    assert len(sink.requests) == 1
    expected_state = (
        limiter.STATE_RETRYABLE if status_code == 429 else limiter.STATE_FAILED
    )
    assert next(iter(db.idem_records().values()))["state"] == expected_state


@pytest.mark.parametrize("status_code", [400, 501])
def test_terminal_failed_replay_returns_failure_without_forwarding_or_quota(
    status_code,
):
    """Non-retryable 400 and unlisted 501 persist FAILED; retries do not forward or burn quota."""
    db = FakeTransactionalDynamoClient()
    now = 1800000650
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink([status_code, 200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        r1 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.51"
        )
        r2 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.51"
        )

    assert len(sink.requests) == 1
    assert db.attempts(f"contact:day:{day}") == 1
    assert next(iter(db.idem_records().values()))["state"] == limiter.STATE_FAILED
    for res in (r1, r2):
        assert res["data"]["ok"] is False
        assert res["data"]["delivered"] is False
        assert res["data"]["error_code"] == "contact_delivery_failed"
        assert res["data"]["note"] is None


# ---------------------------------------------------------------------------
# 2. Contact input contract & cross-validation against src/handlers/contact.py
# ---------------------------------------------------------------------------


def test_max_83_char_name_and_1800_char_message_cross_validated_against_backend():
    repo_root = Path(__file__).resolve().parents[2]
    backend_contact_path = repo_root / "src" / "handlers" / "contact.py"

    db = FakeTransactionalDynamoClient()
    now = 1800000700
    max_name = "N" * 83
    max_message = "M" * 1800
    args = contact.SendContactMessageInput.model_validate(
        {
            "name": max_name,
            "email": "ada@analytical-engine.org",
            "topic": "speaking-writing",
            "message": max_message,
        }
    )

    with (
        FakeContactSink([200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        mcp_res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.60"
        )

    assert mcp_res["data"]["ok"] is True
    assert len(sink.accepted) == 1
    forwarded = sink.accepted[0]
    assert len(forwarded["name"]) == 100
    assert forwarded["name"] == f"{max_name} [via Public MCP]"
    assert len(forwarded["message"]) <= 2000

    # Standalone public mirror omits the monorepo src/ tree; in the monorepo,
    # cross-validate the exact forwarded JSON payload against POST /contact.
    if not backend_contact_path.exists():
        assert not (repo_root / "src").exists()
        return

    src_root = str(repo_root / "src")
    if src_root not in sys.path:
        sys.path.insert(0, src_root)
    from handlers import contact as backend_contact

    ses_mock = MagicMock()
    with patch.object(backend_contact, "_ses_client", return_value=ses_mock):
        backend_resp = backend_contact.handler(
            {
                "httpMethod": "POST",
                "path": "/contact",
                "body": json.dumps(forwarded),
            },
            None,
        )
    assert backend_resp["statusCode"] == 200
    assert json.loads(backend_resp["body"]) == {"ok": True}
    ses_mock.send_email.assert_called_once()


def test_84_char_name_rejected_before_quota():
    with pytest.raises(ValidationError):
        contact.SendContactMessageInput.model_validate({**BASE_ARGS, "name": "N" * 84})

    server = PublicServer(Corpus.load())
    with (
        patch.object(limiter, "reserve_contact_delivery") as reserve_mock,
        patch.object(limiter, "admit_contact") as admit_mock,
    ):
        res = asyncio.run(
            server.call_tool("send_contact_message", {**BASE_ARGS, "name": "N" * 84})
        )
    assert res.is_error
    reserve_mock.assert_not_called()
    admit_mock.assert_not_called()


def test_catalog_hash_preserved_on_v141():
    assert (
        catalog_hash()
        == "fdd9733c88ee408b6826a4fb3151640f94a154597152714bc55c81c21f19d9c2"
    )


@pytest.mark.parametrize(
    "bad_char",
    [
        "\x00",
        "\x1b",
        "\u2028",
        "\u2029",
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    ],
)
def test_bidi_nul_esc_and_line_separators_rejected_in_name_and_message(bad_char):
    with pytest.raises(ValidationError):
        contact.SendContactMessageInput.model_validate(
            {**BASE_ARGS, "name": f"Ada{bad_char}Lovelace"}
        )
    with pytest.raises(ValidationError):
        contact.SendContactMessageInput.model_validate(
            {**BASE_ARGS, "message": f"{BASE_ARGS['message']}{bad_char}tail"}
        )


def test_multiline_newlines_still_allowed_in_message():
    args = contact.SendContactMessageInput.model_validate(
        {**BASE_ARGS, "message": "Line one of the message.\n\nLine two of the message."}
    )
    assert "\n\n" in args.message


@pytest.mark.parametrize(
    "bad_email",
    [
        "ada..lovelace@domain.org",
        "ada@domain..org",
        ".ada@domain.org",
        "ada.@domain.org",
        "ada@-domain.org",
        "ada@domain-.org",
        "ada@sub.-domain.org",
        "ada@sub.domain-.org",
        "ada,bob@domain.org",
        "ada<bob>@domain.org",
        'ada"bob"@domain.org',
        "ada@domain.org,",
    ],
)
def test_malformed_emails_rejected_before_quota(bad_email):
    with pytest.raises(ValidationError):
        contact.SendContactMessageInput.model_validate(
            {**BASE_ARGS, "email": bad_email}
        )


# ---------------------------------------------------------------------------
# 3. Outbound SSRF pinning, 302 redirect refusal, and proxy bypass prevention
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "good_url",
    [
        "https://ekdxh5722g.execute-api.us-east-1.amazonaws.com/prod/contact",
        "https://api.caskeycoding.com/contact",
        "https://caskeycoding.com/contact",
    ],
)
def test_exact_allowlisted_host_path_pairs_accepted(good_url):
    assert contact.is_allowed_contact_url(good_url) is True


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://ekdxh5722g.execute-api.us-east-1.amazonaws.com/prod/other",
        "https://ekdxh5722g.execute-api.us-east-1.amazonaws.com/contact",
        "https://caskeycoding.com/prod/contact",
        "https://caskeycoding.com/contact/",
        "https://caskeycoding.com/contact?foo=bar",
        "https://caskeycoding.com/contact#section",
        "https://api.caskeycoding.com/contact?x=1",
        "https://api.caskeycoding.com/other",
        "https://caskeycoding.com:bad/contact",
        "https://caskeycoding.com:99999/contact",
    ],
)
def test_non_allowlisted_paths_queries_fragments_and_malformed_ports_rejected(bad_url):
    assert contact.is_allowed_contact_url(bad_url) is False


@pytest.mark.parametrize(
    "bad_port_url",
    [
        "https://caskeycoding.com:bad/contact",
        "https://caskeycoding.com:99999/contact",
    ],
)
def test_malformed_port_url_returns_contact_unavailable_pre_quota(bad_port_url):
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)
    with (
        patch.dict(os.environ, _env(PUBLIC_MCP_CONTACT_URL=bad_port_url), clear=False),
        patch.object(limiter, "reserve_contact_delivery") as reserve_mock,
        patch.object(contact, "_post_contact") as post_mock,
    ):
        res = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.69"
        )
    assert res["data"]["ok"] is False
    assert res["data"]["error_code"] == "contact_unavailable"
    reserve_mock.assert_not_called()
    post_mock.assert_not_called()


def test_302_redirect_refused_even_to_allowlisted_host():
    db = FakeTransactionalDynamoClient()
    now = 1800000800
    day = now // 86400
    redirect_location = "https://api.caskeycoding.com/contact"
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with FakeContactSink([("redirect", redirect_location)]) as sink:
        # Direct _post_contact raises HTTPError(302) and never follows Location.
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            contact._post_contact(
                sink.url, {"name": "A", "email": "a@b.co", "message": "x" * 20}
            )
        assert exc_info.value.code == 302
        exc_info.value.close()

    with (
        FakeContactSink([("redirect", redirect_location), 200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        _route_to_localhost_sink(sink),
    ):
        with patch.object(limiter.time, "time", return_value=now):
            r1 = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.70"
            )
        with patch.object(limiter.time, "time", return_value=now + 60):
            r2 = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.70"
            )

    assert len(sink.requests) == 1  # Redirect refusal is never retried or re-forwarded.
    assert len(sink.accepted) == 0
    assert next(iter(db.idem_records().values()))["state"] == limiter.STATE_FAILED
    peer_pk = (
        f"contact:peer:{day}:"
        f"{limiter.contact_peer_key(SALT.encode(), day, '198.51.100.70')}"
    )
    assert db.attempts(peer_pk) == 1
    assert db.attempts(f"contact:day:{day}") == 1
    assert r1["data"] == r2["data"]
    for res in (r1, r2):
        assert res["data"]["ok"] is False
        assert res["data"]["delivered"] is False
        assert res["data"]["error_code"] == "contact_delivery_failed"
        assert res["data"]["note"] is None
        assert res["data"]["fallback_url"] == contact.CASKEYCODING_CONTACT_URL
        wire = json.dumps(res)
        for secret in (
            redirect_location,
            "198.51.100.70",
            BASE_ARGS["email"],
            BASE_ARGS["name"],
            BASE_ARGS["message"],
        ):
            assert secret not in wire


def test_ambient_https_and_http_proxy_env_vars_are_ignored():
    proxy_hits: list[str] = []

    class SpyProxyHandler(BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            return

        def do_POST(self):
            proxy_hits.append(self.path)
            self.send_response(500)
            self.end_headers()

        def do_CONNECT(self):
            proxy_hits.append(self.path)
            self.send_response(500)
            self.end_headers()

    proxy_server = ThreadingHTTPServer(("127.0.0.1", 0), SpyProxyHandler)
    proxy_port = proxy_server.server_address[1]
    proxy_thread = threading.Thread(target=proxy_server.serve_forever, daemon=True)
    proxy_thread.start()
    try:
        proxy_url = f"http://127.0.0.1:{proxy_port}"
        with (
            FakeContactSink([200]) as sink,
            patch.dict(
                os.environ,
                {
                    "HTTP_PROXY": proxy_url,
                    "HTTPS_PROXY": proxy_url,
                    "http_proxy": proxy_url,
                    "https_proxy": proxy_url,
                },
                clear=False,
            ),
        ):
            status = contact._post_contact(
                sink.url,
                {
                    "name": "Ada",
                    "email": "ada@analytical-engine.org",
                    "message": "x" * 20,
                },
            )
            assert status == 200
            assert len(sink.accepted) == 1
            assert proxy_hits == []
    finally:
        proxy_server.shutdown()
        proxy_server.server_close()
        proxy_thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 4. Atomic DynamoDB limiter & IPv6 /64 normalization
# ---------------------------------------------------------------------------


def test_ipv6_slash_64_addresses_share_one_rate_limit_bucket():
    assert limiter.normalize_peer("2001:db8:abcd:1234::1") == "2001:db8:abcd:1234::/64"
    assert limiter.normalize_peer("2001:db8:abcd:1234::2") == "2001:db8:abcd:1234::/64"
    assert limiter.normalize_peer("2001:db8:abcd:1235::1") == "2001:db8:abcd:1235::/64"
    assert limiter.normalize_peer("198.51.100.1") == "198.51.100.1"

    db = FakeTransactionalDynamoClient()
    now = 1800000900
    with patch.dict(os.environ, _env(), clear=False):
        # Two distinct /128 host addresses in the same /64 consume the 2/day/IP quota together.
        assert limiter.admit_contact("2001:db8:abcd:1234::1", client=db, now=now) == (
            True,
            None,
        )
        assert limiter.admit_contact("2001:db8:abcd:1234::2", client=db, now=now) == (
            True,
            None,
        )
        assert limiter.admit_contact("2001:db8:abcd:1234::3", client=db, now=now) == (
            False,
            "contact_rate_limited",
        )
        # Different /64 gets its own bucket.
        assert limiter.admit_contact("2001:db8:abcd:1235::1", client=db, now=now) == (
            True,
            None,
        )


def test_transactional_global_cap_rollback_leaves_per_ip_bucket_unincremented():
    db = FakeTransactionalDynamoClient()
    now = 1800001000
    day = now // 86400
    minute = now // 60

    with patch.dict(
        os.environ,
        _env(
            CONTACT_LIMIT_PER_IP_DAY="2",
            CONTACT_LIMIT_GLOBAL_DAY="2",
            RATE_LIMIT_PER_IP_MINUTE="20",
            RATE_LIMIT_GLOBAL_MINUTE="1",
            RATE_LIMIT_GLOBAL_DAY="100",
        ),
        clear=False,
    ):
        # Fill contact global cap (2/2) using other peers.
        assert limiter.admit_contact("198.51.100.1", client=db, now=now) == (True, None)
        assert limiter.admit_contact("198.51.100.2", client=db, now=now) == (True, None)
        assert db.attempts(f"contact:day:{day}") == 2

        # Fresh peer hits global cap in admit_contact -> atomic rollback leaves its per-IP at 0!
        fresh_ip = "198.51.100.99"
        fresh_peer_pk = (
            f"contact:peer:{day}:"
            f"{limiter.contact_peer_key(SALT.encode(), day, fresh_ip)}"
        )
        assert limiter.admit_contact(fresh_ip, client=db, now=now) == (
            False,
            "contact_rate_limited",
        )
        assert fresh_peer_pk not in db.items
        assert db.attempts(fresh_peer_pk) == 0

        # Same rollback guarantee for reserve_contact_delivery: neither per-IP nor idem item written!
        res = limiter.reserve_contact_delivery(
            fresh_ip,
            email=BASE_ARGS["email"],
            topic=BASE_ARGS["topic"],
            name=BASE_ARGS["name"],
            message=BASE_ARGS["message"],
            client=db,
            now=now,
        )
        assert (res.decision, res.idem_pk, res.error_code) == (
            "rejected",
            None,
            "contact_rate_limited",
        )
        assert fresh_peer_pk not in db.items
        assert db.idem_records() == {}

        # Same rollback guarantee for general admit() when global minute cap is reached!
        ev1 = {"requestContext": {"http": {"sourceIp": "198.51.100.1"}}}
        ev2 = {"requestContext": {"http": {"sourceIp": "198.51.100.88"}}}
        assert limiter.admit(ev1, client=db, now=now) is True
        assert limiter.admit(ev2, client=db, now=now) is False
        ev2_peer_pk = (
            f"peer:{minute}:{limiter.peer_key(SALT.encode(), minute, '198.51.100.88')}"
        )
        assert ev2_peer_pk not in db.items


def test_botocore_client_without_transact_write_items_fails_closed():
    """Real botocore clients lacking transact_write_items must fail closed, never fall back."""

    class BotocoreLikeWithoutTransact:
        _service_model = object()

        def __init__(self) -> None:
            self.update_calls = 0

        def update_item(self, **kwargs):
            self.update_calls += 1
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    client = BotocoreLikeWithoutTransact()
    now = 1800001050
    with patch.dict(os.environ, _env(), clear=False):
        assert (
            limiter.admit(
                {"requestContext": {"http": {"sourceIp": "198.51.100.71"}}},
                client=client,
                now=now,
            )
            is False
        )
        assert limiter.admit_contact("198.51.100.71", client=client, now=now) == (
            False,
            "contact_unavailable",
        )
        res = limiter.reserve_contact_delivery(
            "198.51.100.71",
            email=BASE_ARGS["email"],
            topic=BASE_ARGS["topic"],
            name=BASE_ARGS["name"],
            message=BASE_ARGS["message"],
            client=client,
            now=now,
        )
        assert (res.decision, res.idem_pk, res.error_code) == (
            "rejected",
            None,
            "contact_unavailable",
        )
    assert client.update_calls == 0


def test_transaction_conflict_maps_to_contact_unavailable_not_rate_limited():
    class ConflictDynamo:
        def transact_write_items(self, **kwargs):
            raise FakeTransactionCanceled(
                [{"Code": "None"}, {"Code": "TransactionConflict"}]
            )

        def update_item(self, **kwargs):
            raise AssertionError("should not fall back to update_item")

    with patch.dict(os.environ, _env(), clear=False):
        assert limiter.admit_contact(
            "198.51.100.77", client=ConflictDynamo(), now=1800001100
        ) == (False, "contact_unavailable")
        res = limiter.reserve_contact_delivery(
            "198.51.100.77",
            email=BASE_ARGS["email"],
            topic=BASE_ARGS["topic"],
            name=BASE_ARGS["name"],
            message=BASE_ARGS["message"],
            client=ConflictDynamo(),
            now=1800001100,
        )
        assert (res.decision, res.idem_pk, res.error_code) == (
            "rejected",
            None,
            "contact_unavailable",
        )


def test_idempotency_key_exact_hmac_format_is_day_independent():
    salt = SALT.encode()
    peer_bucket = "2001:db8::/64"
    key = limiter.contact_idempotency_key(
        salt,
        peer_bucket,
        "  Ada@Analytical-Engine.ORG ",
        "engineering",
        "  Ada Lovelace ",
        "  Hello world message body here.  ",
    )
    expected_digest = hmac.new(
        salt,
        (
            f"{peer_bucket}\x1fada@analytical-engine.org\x1fengineering\x1f"
            "Ada Lovelace\x1fHello world message body here."
        ).encode(),
        hashlib.sha256,
    ).hexdigest()
    assert key == f"contact:idem:{expected_digest}"
    assert re.fullmatch(r"contact:idem:[0-9a-f]{64}", key)


def test_distinct_messages_strictly_capped_at_2_per_ip_and_15_global():
    db = FakeTransactionalDynamoClient()
    now = 1800001200
    day = now // 86400

    with (
        FakeContactSink([200] * 20) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        # Peer 1 sends 2 distinct messages -> both succeed; 3rd distinct message -> rate limited.
        for idx in range(2):
            args = contact.SendContactMessageInput.model_validate(
                {
                    **BASE_ARGS,
                    "message": f"Distinct message number {idx} from peer one.",
                }
            )
            res = contact.execute(
                "send_contact_message", args, VERSION, source_ip="198.51.100.1"
            )
            assert res["data"]["ok"] is True
        third = contact.SendContactMessageInput.model_validate(
            {**BASE_ARGS, "message": "Third distinct message from peer one must fail."}
        )
        blocked_ip = contact.execute(
            "send_contact_message", third, VERSION, source_ip="198.51.100.1"
        )
        assert blocked_ip["data"]["ok"] is False
        assert blocked_ip["data"]["error_code"] == "contact_rate_limited"

        # Fill remaining 13 global slots from distinct peers (total 15/15).
        for idx in range(2, 15):
            args = contact.SendContactMessageInput.model_validate(
                {**BASE_ARGS, "message": f"Distinct global message number {idx} here."}
            )
            res = contact.execute(
                "send_contact_message", args, VERSION, source_ip=f"198.51.100.{idx}"
            )
            assert res["data"]["ok"] is True

        # 16th distinct message from a brand-new peer hits global cap.
        sixteenth = contact.SendContactMessageInput.model_validate(
            {
                **BASE_ARGS,
                "message": "Sixteenth distinct global message must be blocked.",
            }
        )
        blocked_global = contact.execute(
            "send_contact_message", sixteenth, VERSION, source_ip="198.51.100.200"
        )
        assert blocked_global["data"]["ok"] is False
        assert blocked_global["data"]["error_code"] == "contact_rate_limited"

    assert len(sink.accepted) == 15
    assert db.attempts(f"contact:day:{day}") == 15


def test_legacy_update_item_only_client_fallback_supports_idempotent_replay():
    backing = FakeTransactionalDynamoClient()

    class UpdateItemOnlyClient:
        def update_item(self, **kwargs):
            return backing.update_item(**kwargs)

    legacy_db = UpdateItemOnlyClient()
    now = 1800001300
    day = now // 86400
    args = contact.SendContactMessageInput.model_validate(BASE_ARGS)

    with (
        FakeContactSink([200]) as sink,
        patch.dict(os.environ, _env(), clear=False),
        patch.object(limiter, "_dynamodb_client", return_value=legacy_db),
        patch.object(limiter.time, "time", return_value=now),
        _route_to_localhost_sink(sink),
    ):
        r1 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.80"
        )
        r2 = contact.execute(
            "send_contact_message", args, VERSION, source_ip="198.51.100.80"
        )

    assert r1["data"]["ok"] is True
    assert r2["data"]["ok"] is True
    assert len(sink.requests) == 1
    assert backing.attempts(f"contact:day:{day}") == 1
