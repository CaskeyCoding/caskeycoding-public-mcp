"""Bounded read-only REST/OpenAPI 3.1 bridge dynamically derived from REGISTRY."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime

from pydantic import ValidationError

from . import contact, education
from .content import Corpus, InvalidRequest
from .registry import (
    REGISTRY,
    TOOL_TITLES,
    VERSION,
    catalog_hash,
    find_tool_module,
    format_unknown_tool_message,
    invoke_tool_module,
    tool_annotations,
)
from .usage_report import classify_client_family

LOGGER = logging.getLogger("public_mcp.metrics")

MAX_RESPONSE = 524_288
REST_BRIDGE_TIMEOUT_SECONDS = 10.0
EXCLUDED_BRIDGE_TOOLS = frozenset({"send_contact_message"})
_BRIDGE_EXEC_SEMAPHORE = threading.BoundedSemaphore(4)

_OPENAPI_CACHE: dict[str, object] = {
    "key": None,
    "document_json": "",
}


def is_allowed_tool(name: str) -> bool:
    """Allow only strictly read-only, non-destructive, closed-world tools."""
    if name not in REGISTRY or name in EXCLUDED_BRIDGE_TOOLS:
        return False
    annotations = tool_annotations(name)
    return (
        annotations.get("read_only_hint") is True
        and annotations.get("destructive_hint") is False
        and annotations.get("open_world_hint") is False
    )


def allowed_tool_names() -> tuple[str, ...]:
    return tuple(name for name in REGISTRY if is_allowed_tool(name))


def unknown_tool_message(name: str) -> str:
    """Return a privacy-safe 404 message for disallowed or unknown REST tool names."""
    if isinstance(name, str) and name in EXCLUDED_BRIDGE_TOOLS:
        return "Not found"
    return format_unknown_tool_message(
        name,
        allowed_tool_names(),
        list_hint="GET /openapi.json",
    )


def _openapi_cache_key():
    return tuple(
        (
            name,
            TOOL_TITLES.get(name, name.replace("_", " ").title()),
            REGISTRY[name][0],
            REGISTRY[name][1],
            id(REGISTRY[name][3]),
            tuple(sorted(tool_annotations(name).items())),
        )
        for name in REGISTRY
        if is_allowed_tool(name)
    )


def openapi_document() -> dict:
    """Build an OpenAPI 3.1.0 specification covering only read-only bridge tools."""
    paths: dict[str, dict] = {}
    for name in allowed_tool_names():
        input_model, description, example, result_contract = REGISTRY[name]
        annotations = tool_annotations(name)
        title = TOOL_TITLES.get(name, name.replace("_", " ").title())
        paths[f"/tools/{name}"] = {
            "post": {
                "operationId": name,
                "summary": title,
                "description": description,
                "x-mcp-annotations": {
                    "readOnlyHint": bool(annotations["read_only_hint"]),
                    "destructiveHint": bool(annotations["destructive_hint"]),
                    "idempotentHint": bool(annotations["idempotent_hint"]),
                    "openWorldHint": bool(annotations["open_world_hint"]),
                },
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": input_model.model_json_schema(),
                            "example": example,
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "Structured tool response",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    **result_contract.json_schema(),
                                }
                            }
                        },
                    },
                    "400": {
                        "description": "Invalid request",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"message": {"type": "string"}},
                                    "required": ["message"],
                                }
                            }
                        },
                    },
                    "404": {
                        "description": "Not found",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"message": {"type": "string"}},
                                    "required": ["message"],
                                }
                            }
                        },
                    },
                    "429": {
                        "description": "Rate limit exceeded",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"message": {"type": "string"}},
                                    "required": ["message"],
                                }
                            }
                        },
                    },
                },
            }
        }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Caskey Coding Public MCP Read-Only REST Bridge",
            "version": VERSION,
            "description": (
                "Bounded read-only HTTP bridge over caskeycoding.com Public MCP "
                "read-only tools. Write and side-effecting tools are excluded."
            ),
            "x-registry-hash": catalog_hash(),
        },
        "servers": [{"url": "https://mcp.caskeycoding.com"}],
        "paths": paths,
    }


def openapi_json() -> str:
    key = _openapi_cache_key()
    if _OPENAPI_CACHE["key"] != key:
        _OPENAPI_CACHE["key"] = key
        _OPENAPI_CACHE["document_json"] = json.dumps(
            openapi_document(), allow_nan=False, separators=(",", ":")
        )
    return str(_OPENAPI_CACHE["document_json"])


def _emit_metric(
    *,
    tool: str,
    outcome: str,
    duration_ms: float,
    count: int,
    telemetry_class: str,
    response_bytes: int,
    source_age_seconds: int | None,
    source_age_reason: str | None,
    reason: str | None = None,
    client_hint: str | None = None,
) -> None:
    # Only a fixed registry name is retained; caller-supplied unknown names are not.
    payload = {
        "tool": tool if isinstance(tool, str) and tool in REGISTRY else "unknown",
        "surface": "rest_bridge",
        "version": VERSION,
        "outcome": outcome,
        "duration_ms": round(duration_ms, 2),
        "count": count,
        "telemetry_class": telemetry_class,
        "client_family": classify_client_family(client_hint),
        "transport": "rest",
        "response_bytes": response_bytes,
        "cache_status": "pinned_snapshot",
        "source_age_seconds": source_age_seconds,
        "source_age_reason": source_age_reason,
    }
    if reason is not None:
        payload["reason"] = reason
    LOGGER.info(json.dumps(payload, separators=(",", ":")))


def _run_with_deadline(fn, budget_seconds: float):
    if budget_seconds <= 0:
        raise TimeoutError("deadline exceeded")
    if not _BRIDGE_EXEC_SEMAPHORE.acquire(blocking=False):
        raise TimeoutError("bridge concurrency saturated")

    lock = threading.Lock()
    done = threading.Event()
    state: dict[str, object] = {"status": "running", "value": None}

    def _worker() -> None:
        try:
            value = fn()
        except BaseException as exc:
            with lock:
                if state["status"] == "running":
                    state["status"] = "error"
                    state["value"] = exc
        else:
            with lock:
                if state["status"] == "running":
                    state["status"] = "ok"
                    state["value"] = value
        finally:
            done.set()
            _BRIDGE_EXEC_SEMAPHORE.release()

    worker = threading.Thread(target=_worker, daemon=True)
    try:
        worker.start()
    except Exception:
        _BRIDGE_EXEC_SEMAPHORE.release()
        raise

    finished = done.wait(timeout=budget_seconds)
    with lock:
        if not finished and state["status"] == "running":
            state["status"] = "timed_out"
        final_status = state["status"]
        final_value = state["value"]

    if final_status == "timed_out":
        raise TimeoutError("deadline exceeded")
    if final_status == "error":
        if isinstance(final_value, BaseException):
            raise final_value
        raise RuntimeError("tool execution failed")
    return final_value


def execute_tool(
    name: str,
    arguments: dict,
    *,
    telemetry_class: str = "external",
    corpus_loader=None,
    deadline_seconds: float | None = None,
    client_hint: str | None = None,
) -> tuple[int, str]:
    """Validate and execute one read-only tool, returning (http_status, json_body)."""
    start = time.monotonic()
    outcome = "error"
    reason: str | None = None
    count = 0
    response_bytes = 0
    source_age_seconds = None
    source_age_reason: str | None = "no_valid_content_result"
    try:
        if not is_allowed_tool(name):
            body = json.dumps(
                {"message": unknown_tool_message(name)}, separators=(",", ":")
            )
            response_bytes = len(body.encode("utf-8"))
            return 404, body

        effective_budget_s = (
            REST_BRIDGE_TIMEOUT_SECONDS
            if deadline_seconds is None
            else min(REST_BRIDGE_TIMEOUT_SECONDS, float(deadline_seconds))
        )
        if effective_budget_s <= 0:
            raise TimeoutError("deadline exceeded")

        entry = REGISTRY[name]
        try:
            args = entry[0].model_validate(arguments)
        except ValidationError:
            body = json.dumps({"message": "Invalid request"}, separators=(",", ":"))
            response_bytes = len(body.encode("utf-8"))
            return 400, body

        remaining_s = effective_budget_s - (time.monotonic() - start)
        if remaining_s <= 0:
            raise TimeoutError("deadline exceeded")

        def _invoke():
            loader = corpus_loader if corpus_loader is not None else Corpus.load
            if name in education.TOOLS:
                return education.execute(name, args, VERSION)
            if name in contact.TOOLS:
                return contact.execute(
                    name, args, VERSION, telemetry_class=telemetry_class
                )
            if (ext_mod := find_tool_module(name)) is not None:
                return invoke_tool_module(
                    ext_mod,
                    name,
                    args,
                    VERSION,
                    telemetry_class=telemetry_class,
                    corpus_getter=loader,
                )
            return loader().execute(name, args)

        try:
            raw = _run_with_deadline(_invoke, remaining_s)
            if (time.monotonic() - start) > effective_budget_s:
                raise TimeoutError("deadline exceeded")
            result = entry[3].validate_python(raw, strict=True).model_dump()
        except (InvalidRequest, education.InvalidEducationRequest, ValidationError):
            body = json.dumps({"message": "Invalid request"}, separators=(",", ":"))
            response_bytes = len(body.encode("utf-8"))
            return 400, body

        encoded = json.dumps(result, allow_nan=False, separators=(",", ":"))
        response_bytes = len(encoded.encode("utf-8"))
        if response_bytes > MAX_RESPONSE:
            body = json.dumps(
                {"message": "Response unavailable"}, separators=(",", ":")
            )
            response_bytes = len(body.encode("utf-8"))
            return 503, body

        if result.get("as_of"):
            source_age_seconds = max(
                0,
                int(
                    (
                        datetime.now(UTC) - datetime.fromisoformat(result["as_of"])
                    ).total_seconds()
                ),
            )
            source_age_reason = None
        else:
            source_age_reason = "publication_date_unavailable"

        outcome = "ok"
        count = result["pagination"]["count"]
        return 200, encoded
    except TimeoutError:
        reason = "timeout"
        body = json.dumps({"message": "Gateway timeout"}, separators=(",", ":"))
        response_bytes = len(body.encode("utf-8"))
        return 504, body
    except Exception:
        reason = "internal_error"
        body = json.dumps({"message": "Internal server error"}, separators=(",", ":"))
        response_bytes = len(body.encode("utf-8"))
        return 500, body
    finally:
        _emit_metric(
            tool=name,
            outcome=outcome,
            duration_ms=(time.monotonic() - start) * 1000,
            count=count,
            telemetry_class=telemetry_class,
            response_bytes=response_bytes,
            source_age_seconds=source_age_seconds,
            source_age_reason=source_age_reason,
            reason=reason,
            client_hint=client_hint,
        )
