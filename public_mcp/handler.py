"""HTTP API payload-v2 Lambda entry; fresh SDK lifecycle on every invocation."""

import base64
import binascii
import importlib
import json
import logging
import os
import time
from pathlib import Path

from .limiter import admit

MAX_BODY = 16384
MAX_RESPONSE = 524288
MAX_JSON_DEPTH = 16
# Mirrors mcp.server.streamable_http_manager.HANDSHAKE_PROTOCOL_VERSIONS so
# fast-path ping/notifications avoid eagerly importing the full MCP SDK.
# Guarded by an explicit SDK parity test in public_mcp/tests/.
HANDSHAKE_PROTOCOL_VERSIONS = frozenset(
    (
        "2024-11-05",
        "2025-03-26",
        "2025-06-18",
        "2025-11-25",
    )
)
_SUPPORTED_PROTOCOL_VERSIONS = HANDSHAKE_PROTOCOL_VERSIONS
_PING_KEYS = frozenset({"jsonrpc", "id", "method", "params"})
_NOTIFICATION_KEYS = frozenset({"jsonrpc", "method", "params"})
_DISCOVERY_PATHS = frozenset(
    {
        "/healthz",
        "/server.json",
        "/.well-known/mcp.json",
        "/.well-known/mcp/server-card.json",
    }
)
_CAPABILITIES = {"tools": True, "resources": True, "prompts": True}
_DISCOVERY_CACHE = None
_SDK_RUNTIME = None
_LAZY_EXPORTS = {
    "Corpus": (".content", "Corpus"),
    "Mangum": ("mangum", "Mangum"),
    "PublicServer": (".server", "PublicServer"),
    "TransportSecuritySettings": (
        "mcp.server.transport_security",
        "TransportSecuritySettings",
    ),
}
METRICS_LOGGER = logging.getLogger("public_mcp.metrics")


def __getattr__(name):
    spec = _LAZY_EXPORTS.get(name)
    if spec is not None:
        module_name, attr_name = spec
        module = (
            importlib.import_module(module_name, __package__)
            if module_name.startswith(".")
            else importlib.import_module(module_name)
        )
        return getattr(module, attr_name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _load_sdk_runtime():
    global _SDK_RUNTIME
    if _SDK_RUNTIME is None:
        import asyncio

        from mangum import Mangum
        from mcp.server.transport_security import TransportSecuritySettings

        from .contact import reset_request_source_ip, set_request_source_ip
        from .content import Corpus
        from .server import PublicServer

        _SDK_RUNTIME = (
            asyncio,
            Mangum,
            TransportSecuritySettings,
            reset_request_source_ip,
            set_request_source_ip,
            Corpus,
            PublicServer,
        )
    return _SDK_RUNTIME


def _load_bridge_module():
    from . import bridge

    return bridge


def _load_static_discovery():
    global _DISCOVERY_CACHE
    if _DISCOVERY_CACHE is None:
        root = Path(__file__).parent
        manifest = json.loads((root / "server.json").read_text(encoding="utf-8"))
        catalog_path = root / "generated" / "catalog.json"
        registry_hash = None
        if catalog_path.is_file():
            catalog_data = json.loads(catalog_path.read_text(encoding="utf-8"))
            registry_hash = catalog_data.get("registry_hash")
        _DISCOVERY_CACHE = {
            "manifest": manifest,
            "registry_hash": registry_hash,
        }
    return _DISCOVERY_CACHE


def _discovery_version():
    try:
        return _load_static_discovery()["manifest"].get("version", "unknown")
    except (OSError, ValueError, TypeError, KeyError):
        return "unknown"


class DeadlineApp:
    def __init__(self, app, seconds=10):
        self.app = app
        self.seconds = seconds

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            import asyncio

            await asyncio.wait_for(self.app(scope, receive, send), timeout=self.seconds)
        else:
            await self.app(scope, receive, send)


class DropThirdParty(logging.Filter):
    def filter(self, record):
        return record.name == "public_mcp.metrics"


def configure_logs():
    # Suppress SDK validation/exception and HTTP wire logs before any input processing.
    for namespace in (
        "mcp",
        "mangum",
        "httpx",
        "httpx2",
        "httpcore",
        "httpcore2",
        "boto3",
        "botocore",
        "urllib3",
    ):
        logger = logging.getLogger(namespace)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
        logger.setLevel(logging.CRITICAL + 1)
    root = logging.getLogger()
    for output in root.handlers:
        if type(output).__name__ == "LogCaptureHandler":
            continue
        if not any(isinstance(rule, DropThirdParty) for rule in output.filters):
            output.addFilter(DropThirdParty())
    logging.getLogger("public_mcp.metrics").setLevel(logging.INFO)


def _set_content_length(headers, body):
    for key in [k for k in headers if k.lower() == "content-length"]:
        del headers[key]
    headers["content-length"] = str(len(body.encode("utf-8")))


def _json_response(status, body, extra_headers=None):
    headers = {
        "content-type": "application/json",
        "content-length": str(len(body.encode("utf-8"))),
        "cache-control": "no-store",
    }
    if extra_headers:
        headers.update(extra_headers)
    return {
        "statusCode": status,
        "headers": headers,
        "body": body,
        "isBase64Encoded": False,
    }


def response(status, text, extra_headers=None):
    return _json_response(status, json.dumps({"message": text}), extra_headers)


def _content_type_is_json(headers):
    content_type = headers.get("content-type", "")
    content_types = [
        part.strip().lower() for part in content_type.split(";")[0].split(",")
    ]
    return "application/json" in content_types


def _accept_allows_json(headers):
    accept = headers.get("accept", "")
    accept_types = [
        part.strip().split(";")[0].strip().lower() for part in accept.split(",")
    ]
    return any(
        media in ("*/*", "application/json", "application/*") for media in accept_types
    )


def _valid_protocol_version_header(headers):
    protocol_version = headers.get("mcp-protocol-version")
    return protocol_version is None or protocol_version in _SUPPORTED_PROTOCOL_VERSIONS


def _valid_streamable_http_headers(headers):
    return (
        _content_type_is_json(headers)
        and _accept_allows_json(headers)
        and _valid_protocol_version_header(headers)
    )


def _exceeds_max_depth(value, max_depth=MAX_JSON_DEPTH):
    stack = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, dict):
            next_depth = depth + 1
            if next_depth > max_depth:
                return True
            for child in current.values():
                if isinstance(child, (dict, list)):
                    stack.append((child, next_depth))
        elif isinstance(current, list):
            next_depth = depth + 1
            if next_depth > max_depth:
                return True
            for child in current:
                if isinstance(child, (dict, list)):
                    stack.append((child, next_depth))
    return False


def _decode_json_body(event):
    raw = event.get("body") or ""
    if not isinstance(raw, str):
        return 400, None
    if len(raw.encode("utf-8")) > (
        MAX_BODY * 4 // 3 + 8 if event.get("isBase64Encoded") else MAX_BODY
    ):
        return 413, None
    try:
        decoded = (
            base64.b64decode(raw, validate=True)
            if event.get("isBase64Encoded")
            else raw.encode("utf-8")
        )
    except (binascii.Error, ValueError):
        return 400, None
    if len(decoded) > MAX_BODY:
        return 413, None
    try:
        document = json.loads(
            decoded,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        return 400, None
    if _exceeds_max_depth(document):
        return 400, None
    return 200, document


def _valid_optional_params(document):
    if "params" not in document:
        return True
    params = document["params"]
    if params is None:
        return True
    if not isinstance(params, dict):
        return False
    if "_meta" in params:
        meta = params["_meta"]
        if meta is not None and not isinstance(meta, dict):
            return False
    return True


def _fastpath_response(document, headers):
    if not isinstance(document, dict) or document.get("jsonrpc") != "2.0":
        return None
    method = document.get("method")
    if method not in ("ping", "notifications/initialized"):
        return None
    if not _valid_streamable_http_headers(headers):
        return None
    if not _valid_optional_params(document):
        return None
    if method == "ping":
        if "id" not in document or not set(document) <= _PING_KEYS:
            return None
        req_id = document["id"]
        if not isinstance(req_id, (str, int)) or isinstance(req_id, bool):
            return None
        body = json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "result": {}},
            separators=(",", ":"),
        )
        return _json_response(200, body)
    if "id" in document or not set(document) <= _NOTIFICATION_KEYS:
        return None
    return _json_response(202, "")


def _discovery_response(raw_path):
    static = _load_static_discovery()
    manifest = static["manifest"]
    registry_hash = static["registry_hash"]
    if raw_path == "/healthz":
        payload = {
            "status": "ok",
            "name": manifest["name"],
            "title": manifest["title"],
            "version": manifest["version"],
            "registry_hash": registry_hash,
            "capabilities": dict(_CAPABILITIES),
        }
    elif raw_path == "/server.json":
        payload = {
            **manifest,
            "status": "ok",
            "registry_hash": registry_hash,
            "capabilities": dict(_CAPABILITIES),
        }
    else:
        payload = {
            **manifest,
            "status": "ok",
            "registry_hash": registry_hash,
            "capabilities": dict(_CAPABILITIES),
            "protocolVersions": sorted(HANDSHAKE_PROTOCOL_VERSIONS),
            "transport": {
                "type": "streamable-http",
                "url": "https://mcp.caskeycoding.com/mcp",
                "stateless": True,
            },
            "endpoints": {
                "mcp": "https://mcp.caskeycoding.com/mcp",
                "healthz": "https://mcp.caskeycoding.com/healthz",
                "server_json": "https://mcp.caskeycoding.com/server.json",
                "openapi": "https://mcp.caskeycoding.com/openapi.json",
                "tools": "https://mcp.caskeycoding.com/tools/{tool_name}",
            },
            "authentication": {"required": False},
        }
    body = json.dumps(payload, allow_nan=False, separators=(",", ":"))
    return _json_response(200, body)


def _sanitize_error_object(error_value):
    code = error_value.get("code", -32600) if isinstance(error_value, dict) else -32600
    message = "Resource not found" if code == -32002 else "Invalid request"
    return {"code": code, "message": message}


def _sanitize_sdk_result(result):
    body = result.get("body", "")
    if len(body.encode("utf-8")) > MAX_RESPONSE:
        return response(503, "Response unavailable")
    status_code = result.get("statusCode", 200)
    headers = result.setdefault("headers", {})
    if body:
        try:
            parsed = json.loads(body)
        except (ValueError, TypeError):
            if status_code >= 400:
                return response(status_code, "Invalid request")
            headers["cache-control"] = "no-store"
            return result

        if isinstance(parsed, dict) and "error" in parsed:
            parsed["error"] = _sanitize_error_object(parsed["error"])
            rewritten = json.dumps(parsed)
            result["body"] = rewritten
            _set_content_length(headers, rewritten)
        elif isinstance(parsed, list):
            changed = False
            sanitized_list = []
            for item in parsed:
                if isinstance(item, dict) and "error" in item:
                    sanitized_item = dict(item)
                    sanitized_item["error"] = _sanitize_error_object(item["error"])
                    sanitized_list.append(sanitized_item)
                    changed = True
                else:
                    sanitized_list.append(item)
            if changed:
                rewritten = json.dumps(sanitized_list)
                result["body"] = rewritten
                _set_content_length(headers, rewritten)
            elif status_code >= 400:
                return response(status_code, "Invalid request")
    headers["cache-control"] = "no-store"
    return result


def _remaining_deadline_seconds(started, context, budget=10.0):
    remaining = budget - (time.monotonic() - started)
    if context is not None:
        getter = getattr(context, "get_remaining_time_in_millis", None)
        if callable(getter):
            remaining_ms = getter()
            if isinstance(remaining_ms, (int, float)) and not isinstance(
                remaining_ms, bool
            ):
                remaining = min(remaining, float(remaining_ms) / 1000.0)
    return remaining


def _emit_handler_error_metric(reason, telemetry_class):
    METRICS_LOGGER.info(
        json.dumps(
            {
                "tool": "unknown",
                "version": _discovery_version(),
                "outcome": "error",
                "reason": reason,
                "telemetry_class": telemetry_class,
            },
            separators=(",", ":"),
        )
    )


def handler(event, context):
    started = time.monotonic()
    configure_logs()
    telemetry = (
        "internal" if os.environ.get("TELEMETRY_CLASS") == "internal" else "external"
    )
    try:
        if os.environ.get("PUBLIC_MCP_ENABLED", "false").lower() != "true":
            return response(503, "Service unavailable")
        request = event.get("requestContext", {}).get("http", {})
        headers = {k.lower(): v for k, v in event.get("headers", {}).items()}
        allowed = os.environ.get("HOST_ALLOWED", "mcp.caskeycoding.com").split(",")
        if headers.get("host") not in allowed:
            return response(421, "Invalid host")
        if headers.get("origin") not in (None, "https://caskeycoding.com"):
            return response(403, "Invalid origin")
        raw_path = event.get("rawPath")
        method = request.get("method")

        if event.get("rawQueryString", ""):
            if isinstance(raw_path, str) and (
                raw_path == "/tools" or raw_path.startswith("/tools/")
            ):
                return response(400, "Invalid request")
            return response(404, "Not found")

        if raw_path in _DISCOVERY_PATHS:
            if method != "GET":
                return response(405, "GET required", {"allow": "GET"})
            return _discovery_response(raw_path)

        if raw_path == "/openapi.json":
            if method != "GET":
                return response(405, "GET required", {"allow": "GET"})
            bridge = _load_bridge_module()
            return _json_response(200, bridge.openapi_json())

        if isinstance(raw_path, str) and raw_path.startswith("/tools/"):
            tool_name = raw_path.removeprefix("/tools/")
            if not tool_name or "/" in tool_name:
                return response(404, "Not found")
            if method != "POST":
                return response(405, "POST required", {"allow": "POST"})
            if not _content_type_is_json(headers):
                return response(415, "Unsupported media type")
            status, document = _decode_json_body(event)
            if status != 200:
                return response(
                    status,
                    "Request too large" if status == 413 else "Invalid request",
                )
            if not isinstance(document, dict):
                return response(400, "Invalid request")
            bridge = _load_bridge_module()
            if not bridge.is_allowed_tool(tool_name):
                return response(404, bridge.unknown_tool_message(tool_name))
            if not admit(event):
                return response(429, "Request unavailable", {"Retry-After": "60"})
            remaining = _remaining_deadline_seconds(started, context)
            if remaining <= 0:
                _emit_handler_error_metric("timeout", telemetry)
                return response(504, "Gateway timeout")
            bridge_status, bridge_body = bridge.execute_tool(
                tool_name,
                document,
                telemetry_class=telemetry,
                deadline_seconds=remaining,
                client_hint=headers.get("user-agent"),
            )
            return _json_response(bridge_status, bridge_body)

        if raw_path != "/mcp":
            return response(404, "Not found")

        if method != "POST":
            return response(405, "POST required", {"allow": "POST"})

        status, document = _decode_json_body(event)
        if status != 200:
            return response(
                status,
                "Request too large" if status == 413 else "Invalid request",
            )

        fast = _fastpath_response(document, headers)
        if fast is not None:
            return fast

        if _remaining_deadline_seconds(started, context) <= 0:
            _emit_handler_error_metric("timeout", telemetry)
            return response(504, "Gateway timeout")

        if not admit(event):
            return response(429, "Request unavailable", {"Retry-After": "60"})

        if not _content_type_is_json(headers):
            return response(415, "Unsupported media type")
        if not _accept_allows_json(headers):
            return response(406, "Not acceptable")
        if not _valid_protocol_version_header(headers):
            return response(400, "Invalid request")
        if not isinstance(document, dict) or document.get("jsonrpc") != "2.0":
            return response(400, "Invalid request")

        (
            asyncio_mod,
            mangum_cls,
            transport_security_cls,
            reset_request_source_ip,
            set_request_source_ip,
            corpus_cls,
            public_server_cls,
        ) = _load_sdk_runtime()
        server = public_server_cls(
            None,
            telemetry,
            corpus_loader=lambda: corpus_cls.load(),
            client_hint=headers.get("user-agent"),
        )
        configure_logs()  # MCPServer installs its own root logger configuration.
        app = server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            max_request_body_size=MAX_BODY,
            transport_security=transport_security_cls(
                allowed_hosts=allowed, allowed_origins=["https://caskeycoding.com"]
            ),
        )
        loop = asyncio_mod.new_event_loop()
        asyncio_mod.set_event_loop(loop)
        source_ip_token = set_request_source_ip(request.get("sourceIp"))
        try:
            remaining = _remaining_deadline_seconds(started, context)
            if remaining <= 0:
                _emit_handler_error_metric("timeout", telemetry)
                return response(504, "Gateway timeout")
            result = mangum_cls(DeadlineApp(app, remaining), lifespan="on")(
                event, context
            )
        finally:
            reset_request_source_ip(source_ip_token)
            loop.close()
            asyncio_mod.set_event_loop(None)
        return _sanitize_sdk_result(result)
    except TimeoutError:
        _emit_handler_error_metric("timeout", telemetry)
        return response(504, "Gateway timeout")
    except Exception:
        _emit_handler_error_metric("internal_error", telemetry)
        return response(500, "Internal server error")
