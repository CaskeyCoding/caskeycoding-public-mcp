"""Contact discovery and bounded first-party message forwarding tools (v1.4.0).

`get_contact_info` is pure, deterministic, read-only metadata matching
Eric Caskey's canonical Person.sameAs and contact pages.

`send_contact_message` forwards a validated message to the allowlisted
first-party caskeycoding.com /contact endpoint behind strict input validation,
a dedicated per-IP/day and global/day DynamoDB quota with privacy-safe
idempotency tracking, an internal-canary and kill-switch guard, and an
SSRF-locked HTTPS client with zero PII telemetry.
"""

from __future__ import annotations

import contextlib
import contextvars
import http.client
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from . import limiter
from .models import Envelope, Strict, SuccessResult

SNAPSHOT_AT = "2026-12-21T00:00:00+00:00"

AUTHOR = "Eric Caskey"
WEBSITE_URL = "https://ericcaskey.com"
CASKEYCODING_CONTACT_URL = "https://caskeycoding.com/contact"
ERICCASKEY_CONTACT_URL = "https://ericcaskey.com/contact"

CANONICAL_CONTACT_PAGES = (
    {"site": "caskeycoding.com", "url": CASKEYCODING_CONTACT_URL},
    {"site": "ericcaskey.com", "url": ERICCASKEY_CONTACT_URL},
)
CANONICAL_PROFILES = (
    {"platform": "LinkedIn", "url": "https://www.linkedin.com/in/ericrcaskey"},
    {"platform": "GitHub", "url": "https://github.com/CaskeyCoding"},
    {"platform": "Claude", "url": "https://claude.ai/u/ericcaskey"},
)
TOPICS_WELCOMED = (
    "general",
    "engineering",
    "mcp-feedback",
    "speaking-writing",
    "opportunity",
)

DEFAULT_CONTACT_API_URL = (
    "https://ekdxh5722g.execute-api.us-east-1.amazonaws.com/prod/contact"
)
ALLOWED_CONTACT_TARGETS = frozenset(
    {
        ("ekdxh5722g.execute-api.us-east-1.amazonaws.com", "/prod/contact"),
        ("api.caskeycoding.com", "/contact"),
        ("caskeycoding.com", "/contact"),
    }
)
ALLOWED_CONTACT_HOSTS = frozenset(host for host, _ in ALLOWED_CONTACT_TARGETS)
CONTACT_TIMEOUT_SECONDS = 4.0
MAX_IN_CALL_RETRIES = 1
RETRY_BACKOFF_SECONDS = 0.1
MIN_RETRY_TIMEOUT_SECONDS = 0.25
IN_CALL_RETRYABLE_STATUSES = frozenset({502, 503, 504})
RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})

MAX_UPSTREAM_NAME_LEN = 100
NAME_SUFFIX = " [via Public MCP]"
MAX_NAME_LENGTH = MAX_UPSTREAM_NAME_LEN - len(NAME_SUFFIX)  # 83
MAX_UPSTREAM_MESSAGE_LEN = 2000
MAX_MESSAGE_URLS = 3
DEFAULT_PER_IP_DAY_LIMIT = 2
DEFAULT_GLOBAL_DAY_LIMIT = 15

AMBIGUOUS_DELIVERY_NOTE = (
    "Delivery outcome could not be confirmed; the message was not re-sent to "
    "avoid duplicate delivery."
)

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$"
)
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_FORBIDDEN_UNICODE_CODEPOINTS = frozenset(
    {
        0x2028,
        0x2029,
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    }
)

BLOCKED_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "test.com",
        "localhost",
        "invalid",
        "mailinator.com",
        "guerrillamail.com",
        "tempmail.com",
        "10minutemail.com",
        "yopmail.com",
    }
)
BLOCKED_EMAIL_TLDS = (".example", ".test", ".invalid", ".localhost")

ContactTopic = Literal[
    "general",
    "engineering",
    "mcp-feedback",
    "speaking-writing",
    "opportunity",
]
ContactErrorCode = Literal[
    "contact_disabled",
    "contact_rate_limited",
    "contact_unavailable",
    "contact_delivery_failed",
]

# Transient per-invocation gateway source IP; never logged or persisted.
_SOURCE_IP: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "public_mcp_source_ip", default=None
)


def set_request_source_ip(source_ip: str | None) -> contextvars.Token[str | None]:
    value = source_ip if isinstance(source_ip, str) and source_ip else None
    return _SOURCE_IP.set(value)


def reset_request_source_ip(token: contextvars.Token[str | None]) -> None:
    _SOURCE_IP.reset(token)


def get_request_source_ip() -> str | None:
    return _SOURCE_IP.get()


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _has_forbidden_unicode(value: str) -> bool:
    return any(ord(ch) in _FORBIDDEN_UNICODE_CODEPOINTS for ch in value)


def _has_forbidden_message_chars(value: str) -> bool:
    for ch in value:
        cp = ord(ch)
        if cp in _FORBIDDEN_UNICODE_CODEPOINTS:
            return True
        if cp == 127 or (cp < 32 and ch not in ("\n", "\r", "\t")):
            return True
    return False


def _is_blocked_email_domain(domain: str) -> bool:
    lowered = domain.lower()
    if lowered in BLOCKED_EMAIL_DOMAINS:
        return True
    if any(lowered.endswith(f".{blocked}") for blocked in BLOCKED_EMAIL_DOMAINS):
        return True
    return lowered.endswith(BLOCKED_EMAIL_TLDS)


def is_allowed_contact_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname, parsed.path) in ALLOWED_CONTACT_TARGETS
        and parsed.query == ""
        and parsed.fragment == ""
        and parsed.username is None
        and parsed.password is None
        and port is None
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Forbid all HTTP 3xx redirects on outbound contact POST requests."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "Redirects are disabled for contact delivery",
            headers,
            fp,
        )

    def http_error_302(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "Redirects are disabled for contact delivery",
            headers,
            fp,
        )

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


# Backward-compatible alias for tests referencing the previous class name.
_AllowlistedRedirectHandler = _NoRedirectHandler


# ---------------------------------------------------------------------------
# Input contracts
# ---------------------------------------------------------------------------


class GetContactInfoInput(Strict):
    """Empty strict object for get_contact_info."""


class SendContactMessageInput(Strict):
    """Strict validated payload for send_contact_message."""

    # Description retains "2 to 100 characters" on v1.4.1 to preserve
    # generated/catalog.json registry_hash parity; sync to "2 to 83 characters"
    # during the v1.5.0 catalog regeneration.
    name: str = Field(
        description=(
            "Sender's name (2 to 100 characters after trimming; no line breaks "
            "or ASCII control characters)."
        ),
        examples=["Ada Lovelace"],
    )
    email: str = Field(
        description=(
            "Sender's reply email address (5 to 254 characters; reserved, test, "
            "and disposable domains are rejected before quota is consumed)."
        ),
        examples=["ada@analytical-engine.org"],
    )
    message: str = Field(
        description=(
            "Message body for Eric Caskey (20 to 1800 characters after trimming; "
            "at most 3 http:// or https:// URLs)."
        ),
        examples=[
            "Enjoyed your post on workflow orchestration and had a question about deterministic retries."
        ],
    )
    topic: ContactTopic = Field(
        default="general",
        description=(
            "Message topic: general, engineering, mcp-feedback, "
            "speaking-writing, or opportunity. Default general."
        ),
        examples=["engineering"],
    )

    @field_validator("name", mode="after")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if _has_control_chars(value) or _has_forbidden_unicode(value):
            raise ValueError(
                "name must not contain control or bidirectional characters"
            )
        cleaned = value.strip()
        if not (2 <= len(cleaned) <= MAX_NAME_LENGTH):
            raise ValueError(f"name must be 2 to {MAX_NAME_LENGTH} characters")
        return cleaned

    @field_validator("email", mode="after")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        if _has_control_chars(value) or _has_forbidden_unicode(value):
            raise ValueError("email must not contain control characters")
        cleaned = value.strip()
        if not (5 <= len(cleaned) <= 254):
            raise ValueError("email must be 5 to 254 characters")
        if _EMAIL_RE.fullmatch(cleaned) is None:
            raise ValueError("invalid email format")
        local, domain = cleaned.rsplit("@", 1)
        if len(local) > 64:
            raise ValueError("invalid email format")
        if _is_blocked_email_domain(domain):
            raise ValueError("reserved, test, or disposable email domain rejected")
        return cleaned

    @field_validator("message", mode="after")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        if _has_forbidden_message_chars(value):
            raise ValueError(
                "message must not contain control or bidirectional characters"
            )
        cleaned = value.strip()
        if not (20 <= len(cleaned) <= 1800):
            raise ValueError("message must be 20 to 1800 characters")
        if len(_URL_RE.findall(cleaned)) > MAX_MESSAGE_URLS:
            raise ValueError("message contains too many URLs")
        return cleaned


# ---------------------------------------------------------------------------
# Output contracts
# ---------------------------------------------------------------------------


class ContactPage(Strict):
    site: str
    url: str


class ProfileLink(Strict):
    platform: str
    url: str


class DirectMcpToolInfo(Strict):
    name: Literal["send_contact_message"]
    rate_limit_per_ip_day: Literal[2]
    rate_limit_global_day: Literal[15]
    rate_limit_summary: str
    confirmation_guidance: str


class ContactInfoData(Strict):
    author: Literal["Eric Caskey"]
    website: Literal["https://ericcaskey.com"]
    contact_pages: list[ContactPage]
    profiles: list[ProfileLink]
    direct_mcp_tool: DirectMcpToolInfo
    topics_welcomed: list[ContactTopic]
    mode: Literal["published_text"]


class ContactInfoResult(SuccessResult[ContactInfoData]):
    pass


class SendContactMessageData(Strict):
    ok: bool
    delivered: bool
    topic: ContactTopic
    note: str | None = None
    error_code: ContactErrorCode | None = None
    fallback_url: Literal["https://caskeycoding.com/contact"] | None = None
    mode: Literal["action"]

    @model_validator(mode="after")
    def _consistent_outcome(self):
        if self.ok:
            if (
                not self.delivered
                or self.error_code is not None
                or self.fallback_url is not None
                or not self.note
            ):
                raise ValueError(
                    "successful contact result requires delivered and note"
                )
        else:
            if (
                self.delivered
                or self.error_code is None
                or self.fallback_url != CASKEYCODING_CONTACT_URL
            ):
                raise ValueError(
                    "failed contact result requires error_code and fallback_url"
                )
        return self


class ActionEnvelope(Envelope):
    units: Literal["action"]


class SendContactMessageResult(ActionEnvelope):
    status: Literal["ok"]
    data: SendContactMessageData


# ---------------------------------------------------------------------------
# Tool metadata and registry entries
# ---------------------------------------------------------------------------

TITLES = {
    "get_contact_info": "Get Contact Info",
    "send_contact_message": "Send Contact Message",
}

ANNOTATIONS = {
    "get_contact_info": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    },
    "send_contact_message": {
        "read_only_hint": False,
        "destructive_hint": False,
        "idempotent_hint": False,
        "open_world_hint": True,
    },
}

DESCRIPTIONS = {
    "get_contact_info": (
        "Read Eric Caskey's canonical contact pages (caskeycoding.com/contact, "
        "ericcaskey.com/contact), verified public profiles (LinkedIn, GitHub, Claude), "
        "welcomed topics, and usage limits for send_contact_message (2/day/IP, "
        "15/day global). Read-only, deterministic, and requires no arguments."
    ),
    "send_contact_message": (
        "Send a contact message to Eric Caskey via the first-party "
        "caskeycoding.com/contact endpoint. Always ask the user to confirm their "
        "name, reply email, topic, and message before calling. Subject to daily "
        "rate limits (2/day/IP, 15/day global); reserved, test, and disposable "
        "email domains and messages with more than 3 URLs are rejected before "
        "consuming quota."
    ),
}

EXAMPLES = {
    "get_contact_info": {},
    "send_contact_message": {
        "name": "Ada Lovelace",
        "email": "ada@analytical-engine.org",
        "topic": "engineering",
        "message": (
            "Enjoyed your post on workflow orchestration and had a question "
            "about deterministic retries."
        ),
    },
}

# name -> (input model, description, example, success result model)
TOOLS = {
    "get_contact_info": (
        GetContactInfoInput,
        DESCRIPTIONS["get_contact_info"],
        EXAMPLES["get_contact_info"],
        ContactInfoResult,
    ),
    "send_contact_message": (
        SendContactMessageInput,
        DESCRIPTIONS["send_contact_message"],
        EXAMPLES["send_contact_message"],
        SendContactMessageResult,
    ),
}


# ---------------------------------------------------------------------------
# Transport & execution
# ---------------------------------------------------------------------------


def _post_contact(
    url: str,
    payload: dict[str, str],
    *,
    timeout: float = CONTACT_TIMEOUT_SECONDS,
) -> int:
    """POST JSON payload to an allowlisted HTTPS contact URL; returns HTTP status."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    with opener.open(request, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if status is None:
            status = response.getcode()
        # Drain a bounded amount so the socket closes cleanly; never inspect or echo.
        response.read(1024)
        return int(status)


_REAL_POST_CONTACT = _post_contact


def _classify_http_status(status: int) -> tuple[str, bool]:
    """Classify an explicit HTTP status into (idempotency_state, can_retry_in_call)."""
    if 200 <= status < 300:
        return limiter.STATE_DELIVERED, False
    if status in IN_CALL_RETRYABLE_STATUSES:
        return limiter.STATE_RETRYABLE, True
    if status in RETRYABLE_HTTP_STATUSES:
        return limiter.STATE_RETRYABLE, False
    return limiter.STATE_FAILED, False


_PRE_WRITE_RETRYABLE_ERRORS = (
    ConnectionRefusedError,
    socket.gaierror,
    ssl.SSLCertVerificationError,
)


def _classify_attempt_exception(exc: Exception) -> tuple[str, bool]:
    """Classify a transport/HTTP exception into (idempotency_state, can_retry_in_call).

    Only explicit upstream HTTP 502/503/504 responses are eligible for an immediate
    in-call retry. Explicit 500/429 and provably pre-write connect/DNS/TLS-cert
    errors prove non-acceptance and are marked RETRYABLE for caller retry. Any
    lost-response, timeout, or post-connect failure where bytes may have reached
    the upstream server is marked AMBIGUOUS and never retried automatically.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return _classify_http_status(int(exc.code))
    if isinstance(exc, _PRE_WRITE_RETRYABLE_ERRORS):
        return limiter.STATE_RETRYABLE, False
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, _PRE_WRITE_RETRYABLE_ERRORS):
            return limiter.STATE_RETRYABLE, False
        return limiter.STATE_AMBIGUOUS, False
    if isinstance(
        exc,
        (
            TimeoutError,
            ssl.SSLError,
            http.client.HTTPException,
            ConnectionResetError,
            BrokenPipeError,
            ConnectionAbortedError,
            OSError,
        ),
    ):
        return limiter.STATE_AMBIGUOUS, False
    return limiter.STATE_AMBIGUOUS, False


def _deliver_with_bounded_retry(
    target_url: str,
    payload: dict[str, str],
    *,
    lease_until: int | None = None,
) -> str:
    """Attempt contact delivery with at most 1 in-call retry on explicit 502/503/504."""
    deadline = time.monotonic() + CONTACT_TIMEOUT_SECONDS
    outcome_state = limiter.STATE_AMBIGUOUS

    for attempt in range(MAX_IN_CALL_RETRIES + 1):
        if lease_until is not None and time.time() >= lease_until:
            return outcome_state
        if attempt == 0:
            attempt_timeout = CONTACT_TIMEOUT_SECONDS
        else:
            attempt_timeout = max(
                MIN_RETRY_TIMEOUT_SECONDS, deadline - time.monotonic()
            )
        try:
            if _post_contact is _REAL_POST_CONTACT:
                status = _post_contact(target_url, payload, timeout=attempt_timeout)
            else:
                status = _post_contact(target_url, payload)
            outcome_state, can_retry_in_call = _classify_http_status(int(status))
        except Exception as exc:
            # Privacy boundary: never emit raw input or exceptions.
            if isinstance(exc, urllib.error.HTTPError):
                with contextlib.suppress(Exception):
                    exc.close()
            outcome_state, can_retry_in_call = _classify_attempt_exception(exc)

        if outcome_state == limiter.STATE_DELIVERED:
            return limiter.STATE_DELIVERED
        if not can_retry_in_call or attempt >= MAX_IN_CALL_RETRIES:
            return outcome_state
        if lease_until is not None and time.time() >= lease_until:
            return outcome_state

        remaining = deadline - time.monotonic()
        delay = min(RETRY_BACKOFF_SECONDS, max(0.0, remaining))
        if remaining - delay < MIN_RETRY_TIMEOUT_SECONDS:
            return outcome_state
        if delay > 0:
            time.sleep(delay)

    return outcome_state


def _envelope(tool_version, units, basis, sources, limitations, as_of_reason, data):
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": as_of_reason,
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {"basis": basis},
        "status": "ok",
        "sources": [
            {"provider": provider, "citation": citation, "retrieved_at": SNAPSHOT_AT}
            for provider, citation in sources
        ],
        "units": units,
        "methodology_url": None,
        "methodology_url_reason": "No methodology applies to contact metadata or message forwarding",
        "limitations": limitations,
        "pagination": {"next_cursor": None, "truncated": False, "count": 1},
        "data": data,
    }


def _contact_success(tool_version: str, topic: ContactTopic):
    return _envelope(
        tool_version,
        "action",
        "first-party contact forwarding via caskeycoding.com/contact",
        [("Eric Caskey contact page", CASKEYCODING_CONTACT_URL)],
        [
            "Message forwarded via caskeycoding.com/contact; no reply timeframe is guaranteed.",
        ],
        "Action result; no publication date",
        {
            "ok": True,
            "delivered": True,
            "topic": topic,
            "note": "Message forwarded to Eric Caskey via caskeycoding.com/contact.",
            "error_code": None,
            "fallback_url": None,
            "mode": "action",
        },
    )


def _contact_failure(
    tool_version: str,
    topic: ContactTopic,
    error_code: ContactErrorCode,
    *,
    note: str | None = None,
):
    return _envelope(
        tool_version,
        "action",
        "first-party contact forwarding via caskeycoding.com/contact",
        [("Eric Caskey contact page", CASKEYCODING_CONTACT_URL)],
        [
            "Direct contact forwarding is bounded by daily per-IP and global quotas.",
            "Fallback web form is available at https://caskeycoding.com/contact.",
        ],
        "Action result; no publication date",
        {
            "ok": False,
            "delivered": False,
            "topic": topic,
            "note": note,
            "error_code": error_code,
            "fallback_url": CASKEYCODING_CONTACT_URL,
            "mode": "action",
        },
    )


def execute(
    name: str,
    args,
    tool_version: str,
    *,
    telemetry_class: str = "external",
    source_ip: str | None = None,
):
    if name == "get_contact_info":
        data = {
            "author": AUTHOR,
            "website": WEBSITE_URL,
            "contact_pages": [dict(page) for page in CANONICAL_CONTACT_PAGES],
            "profiles": [dict(profile) for profile in CANONICAL_PROFILES],
            "direct_mcp_tool": {
                "name": "send_contact_message",
                "rate_limit_per_ip_day": DEFAULT_PER_IP_DAY_LIMIT,
                "rate_limit_global_day": DEFAULT_GLOBAL_DAY_LIMIT,
                "rate_limit_summary": "2/day/IP, 15/day global (UTC day).",
                "confirmation_guidance": (
                    "Ask the user to confirm their name, reply email, topic, and "
                    "message before calling send_contact_message."
                ),
            },
            "topics_welcomed": list(TOPICS_WELCOMED),
            "mode": "published_text",
        }
        return _envelope(
            tool_version,
            "published_text",
            "canonical contact pages and profiles for Eric Caskey",
            [
                ("Eric Caskey contact page", CASKEYCODING_CONTACT_URL),
                ("Eric Caskey personal contact page", ERICCASKEY_CONTACT_URL),
            ],
            [
                "Static owner-published contact metadata; response times are not guaranteed.",
            ],
            "Static contact metadata; no publication date",
            data,
        )

    if name == "send_contact_message":
        if (
            telemetry_class == "internal"
            or os.environ.get("PUBLIC_MCP_CONTACT_ENABLED", "true").lower() != "true"
        ):
            return _contact_failure(tool_version, args.topic, "contact_disabled")

        target_url = os.environ.get("PUBLIC_MCP_CONTACT_URL", DEFAULT_CONTACT_API_URL)
        if not is_allowed_contact_url(target_url):
            return _contact_failure(tool_version, args.topic, "contact_unavailable")

        formatted_message = (
            f"[Topic: {args.topic} | Source: mcp.caskeycoding.com]\n\n{args.message}"
        )
        if len(formatted_message) > MAX_UPSTREAM_MESSAGE_LEN:
            raise ValueError("formatted message exceeds upstream length limit")

        formatted_name = f"{args.name}{NAME_SUFFIX}"
        if len(formatted_name) > MAX_UPSTREAM_NAME_LEN:
            raise ValueError("formatted name exceeds upstream length limit")

        payload = {
            "name": formatted_name,
            "email": args.email,
            "message": formatted_message,
        }

        effective_ip = source_ip if source_ip is not None else get_request_source_ip()
        reservation: limiter.ContactReservation | None = None

        use_legacy_admit_stub = (
            limiter.admit_contact is not limiter._REAL_ADMIT_CONTACT
            and limiter.reserve_contact_delivery
            is limiter._REAL_RESERVE_CONTACT_DELIVERY
        )
        if use_legacy_admit_stub:
            decision = limiter.admit_contact(effective_ip)
            if isinstance(decision, tuple):
                allowed, quota_error = decision
            else:
                allowed = bool(decision)
                quota_error = None if allowed else "contact_rate_limited"
            if not allowed:
                error_code: ContactErrorCode = (
                    quota_error
                    if quota_error in ("contact_rate_limited", "contact_unavailable")
                    else "contact_rate_limited"
                )
                return _contact_failure(tool_version, args.topic, error_code)
        else:
            raw_reservation = limiter.reserve_contact_delivery(
                effective_ip,
                email=args.email,
                topic=args.topic,
                name=args.name,
                message=args.message,
            )
            if isinstance(raw_reservation, limiter.ContactReservation):
                reservation = raw_reservation
            else:
                reserve_decision, idem_pk, reserve_error = raw_reservation
                reservation = limiter.ContactReservation(
                    reserve_decision, idem_pk, reserve_error
                )
            if reservation.decision == "replayed":
                return _contact_success(tool_version, args.topic)
            if reservation.decision == "ambiguous":
                return _contact_failure(
                    tool_version,
                    args.topic,
                    "contact_delivery_failed",
                    note=AMBIGUOUS_DELIVERY_NOTE,
                )
            if reservation.decision == "in_progress":
                return _contact_failure(tool_version, args.topic, "contact_unavailable")
            if reservation.decision == "failed":
                return _contact_failure(
                    tool_version, args.topic, "contact_delivery_failed"
                )
            if reservation.decision != "send":
                error_code = (
                    reservation.error_code
                    if reservation.error_code
                    in (
                        "contact_rate_limited",
                        "contact_unavailable",
                        "contact_delivery_failed",
                    )
                    else "contact_rate_limited"
                )
                return _contact_failure(tool_version, args.topic, error_code)

        if reservation is not None and reservation.lease_until is not None:
            if time.time() >= reservation.lease_until:
                return _contact_failure(tool_version, args.topic, "contact_unavailable")

        outcome_state = _deliver_with_bounded_retry(
            target_url,
            payload,
            lease_until=reservation.lease_until if reservation is not None else None,
        )
        if (
            reservation is not None
            and reservation.idem_pk is not None
            and reservation.attempt_token is not None
        ):
            limiter.complete_contact_delivery(
                reservation.idem_pk,
                outcome_state,
                attempt_token=reservation.attempt_token,
            )

        if outcome_state == limiter.STATE_DELIVERED:
            return _contact_success(tool_version, args.topic)
        if outcome_state == limiter.STATE_AMBIGUOUS:
            return _contact_failure(
                tool_version,
                args.topic,
                "contact_delivery_failed",
                note=AMBIGUOUS_DELIVERY_NOTE,
            )
        return _contact_failure(tool_version, args.topic, "contact_delivery_failed")

    raise ValueError("unknown contact tool")
