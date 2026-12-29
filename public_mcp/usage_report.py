"""Coarse telemetry classification and operator-only private aggregate export.

Only metadata metrics matching a fixed schema leave memory. Raw CloudWatch
events, identifiers and exception messages are never written or printed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time

UTC = dt.timezone.utc
REGION = "us-east-1"
RAW_RETENTION_DAYS = 14
LOG_GROUPS = {
    "production": "/aws/lambda/caskeycoding-public-mcp",
    "canary": "/aws/lambda/caskeycoding-public-mcp-canary",
}
TOOLS = (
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
    "unknown",
)
ALLOWED_VERSIONS = (
    "1.0.0",
    "1.1.0",
    "1.1.1",
    "1.2.0",
    "1.3.0",
    "1.4.0",
    "1.4.1",
    "1.5.0",
)
CLASSES = ("external", "internal")
CLIENT_FAMILIES = (
    "claude",
    "chatgpt",
    "cursor",
    "vscode",
    "gemini",
    "other",
    "unknown",
)
TRANSPORTS = ("mcp", "rest")
CLIENT_FAMILY_KEYWORDS = (
    ("claude", ("claude", "anthropic")),
    ("chatgpt", ("chatgpt", "openai")),
    ("cursor", ("cursor",)),
    ("vscode", ("vscode", "visual studio code")),
    ("gemini", ("gemini",)),
)
COUNTS = (
    "requests",
    "ok",
    "error",
    "response_bytes_sum",
    "output_items_sum",
    "source_age_samples",
)
SUMS = ("duration_ms_sum", "source_age_seconds_sum")
MAX_BYTES = 131_072
MAX_PAGES = 100
MAX_EVENTS = 100_000
MAX_SECONDS = 90
DEFAULT_ROOT = Path.home() / "reviews/public-mcp-usage"


def classify_client_family(raw_hint: str | None) -> str:
    if not isinstance(raw_hint, str) or not raw_hint.strip():
        return "unknown"
    normalized = raw_hint.casefold()
    for family, keywords in CLIENT_FAMILY_KEYWORDS:
        if any(keyword in normalized for keyword in keywords):
            return family
    return "other"


def iso(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value
    ):
        raise ValueError("invalid_timestamp")
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def midnight(day):
    return dt.datetime.combine(day, dt.time(), UTC)


def utcnow():
    return dt.datetime.now(UTC)


def number(value, maximum, integer=False):
    if (
        type(value) not in ((int,) if integer else (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= maximum
    ):
        raise ValueError("invalid_number")
    return value


def read_json(path):
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("oversized")
    return json.loads(raw)


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def service_config(receipt, role):
    """Trust only operator-verified deployment mapping; there is no CLI log target."""
    if (
        not isinstance(receipt, dict)
        or type(receipt.get("version")) is not int
        or receipt["version"] != 1
        or receipt.get("region") != REGION
        or type(receipt.get("raw_log_retention_days")) is not int
        or receipt["raw_log_retention_days"] != RAW_RETENTION_DAYS
        or role not in ("production", "canary")
    ):
        raise ValueError("invalid_deployment_receipt")
    services = receipt.get("services")
    if not isinstance(services, dict) or not set(services) <= {"production", "canary"}:
        raise ValueError("invalid_deployment_receipt")
    source = services.get(role)
    if not isinstance(source, dict):
        raise ValueError("service_unavailable")
    group = source.get("log_group")
    if group != LOG_GROUPS[role]:
        raise ValueError("invalid_log_group")
    started = timestamp(source.get("service_started_at_utc"))
    if type(source.get("telemetry_verified")) is not bool:
        raise ValueError("invalid_deployment_receipt")
    clean = {
        "role": role,
        "log_group": group,
        "service_started_at_utc": iso(started),
        "telemetry_verified": source["telemetry_verified"],
    }
    clean["source_fingerprint"] = hashlib.sha256(
        json.dumps(clean, sort_keys=True).encode()
    ).hexdigest()
    return clean


def parse_metric(message):
    if not isinstance(message, str) or len(message.encode()) > 8192:
        raise ValueError("invalid_metric")
    # Exact Lambda text envelope or raw JSON. Never search arbitrary text for JSON.
    if message.startswith("[INFO]\t"):
        parts = message.split("\t", 3)
        if len(parts) != 4:
            raise ValueError("invalid_metric")
        message = parts[3]
    value = json.loads(message)
    if isinstance(value, dict) and "message" in value:
        if value.get("logger", "public_mcp.metrics") != "public_mcp.metrics":
            raise ValueError("invalid_logger")
        value = value["message"]
        if isinstance(value, str):
            value = json.loads(value)
    if not isinstance(value, dict):
        raise ValueError("invalid_metric")
    enums = {
        "tool": TOOLS,
        "version": ALLOWED_VERSIONS,
        "outcome": ("ok", "error"),
        "telemetry_class": CLASSES,
        "cache_status": ("pinned_snapshot",),
        "source_age_reason": (
            None,
            "publication_date_unavailable",
            "no_valid_content_result",
        ),
    }
    clean = {}
    for key, allowed in enums.items():
        if key not in value or value[key] not in allowed:
            raise ValueError("invalid_dimension")
        clean[key] = value[key]
    for key, maximum, integer in (
        ("duration_ms", 900_000, False),
        ("count", 1000, True),
        ("response_bytes", 6_000_000, True),
    ):
        clean[key] = number(value.get(key), maximum, integer)
    age = value.get("source_age_seconds")
    if "source_age_seconds" not in value or (age is None) != (
        clean["source_age_reason"] is not None
    ):
        raise ValueError("invalid_source_age")
    clean["source_age_seconds"] = None if age is None else number(age, 100_000_000_000)
    for key, allowed in (
        ("client_family", CLIENT_FAMILIES),
        ("transport", TRANSPORTS),
    ):
        candidate = value.get(key)
        clean[key] = (
            candidate if type(candidate) is str and candidate in allowed else None
        )
    return clean


def empty_rows():
    return [
        {
            "tool": tool,
            "version": "1.0.0",
            "telemetry_class": group,
            "cache_status": "pinned_snapshot",
            **dict.fromkeys(COUNTS + SUMS, 0),
        }
        for group in CLASSES
        for tool in TOOLS
    ]


def clean_rows(rows):
    if not isinstance(rows, list) or len(rows) != len(TOOLS) * len(CLASSES):
        raise ValueError("invalid_rows")
    clean, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid_row")
        key = (row.get("tool"), row.get("telemetry_class"))
        if (
            key[0] not in TOOLS
            or key[1] not in CLASSES
            or key in seen
            or row.get("version") not in ALLOWED_VERSIONS
            or row.get("cache_status") != "pinned_snapshot"
        ):
            raise ValueError("invalid_row")
        seen.add(key)
        out = {
            k: row[k] for k in ("tool", "telemetry_class", "version", "cache_status")
        }
        out["version"] = "1.0.0"
        for name in COUNTS + SUMS:
            out[name] = number(row.get(name), 1e18, name in COUNTS)
        if (
            out["requests"] != out["ok"] + out["error"]
            or out["source_age_samples"] > out["requests"]
        ):
            raise ValueError("invalid_totals")
        clean.append(out)
    return clean


def collect_day(client, service, day, now, overall_deadline=None):
    start, end = midnight(day), midnight(day + dt.timedelta(days=1))
    result = {
        "version": 1,
        "day": day.isoformat(),
        "collected_at_utc": iso(now),
        "source_fingerprint": service["source_fingerprint"],
        "status": "incomplete",
        "reason": None,
        "rows": [],
    }

    def fail(reason):
        result["reason"] = reason
        return result

    if not service["telemetry_verified"]:
        return fail("telemetry_unverified")
    if timestamp(service["service_started_at_utc"]) > start:
        return fail("before_verified_service_start")
    if end > now - dt.timedelta(hours=1):
        return fail("day_not_settled")
    if start < now - dt.timedelta(days=RAW_RETENTION_DAYS):
        return fail("raw_retention_gap")
    rows = empty_rows()
    index = {(r["tool"], r["telemetry_class"]): r for r in rows}
    request = {
        "logGroupName": service["log_group"],
        "startTime": int(start.timestamp() * 1000),
        # CloudWatch's endTime is inclusive; our UTC day end is exclusive.
        "endTime": int(end.timestamp() * 1000) - 1,
        "filterPattern": '"telemetry_class"',
        "limit": 1000,
    }
    tokens, total, deadline = set(), 0, time.monotonic() + MAX_SECONDS
    if overall_deadline is not None:
        deadline = min(deadline, overall_deadline)
    try:
        for _ in range(MAX_PAGES):
            if time.monotonic() >= deadline:
                return fail("collection_bound")
            response = client.filter_log_events(**request)
            events = response["events"]
            if not isinstance(events, list):
                return fail("invalid_collection")
            total += len(events)
            if total > MAX_EVENTS:
                return fail("collection_bound")
            for event in events:
                stamp = number(event["timestamp"], 1e15, True)
                if not request["startTime"] <= stamp <= request["endTime"]:
                    return fail("invalid_collection")
                value = parse_metric(event["message"])
                row = index[(value["tool"], value["telemetry_class"])]
                row["requests"] += 1
                row[value["outcome"]] += 1
                row["duration_ms_sum"] += value["duration_ms"]
                row["response_bytes_sum"] += value["response_bytes"]
                row["output_items_sum"] += value["count"]
                if value["source_age_seconds"] is not None:
                    row["source_age_samples"] += 1
                    row["source_age_seconds_sum"] += value["source_age_seconds"]
            token = response.get("nextToken")
            if not token:
                result.update(status="available", rows=rows)
                return result
            if not isinstance(token, str) or token in tokens:
                return fail("pagination_incomplete")
            tokens.add(token)
            request["nextToken"] = token
        return fail("collection_bound")
    except Exception:
        # SDK/parse/credential errors can carry raw events; fixed reason only.
        return fail("collection_failed")


def day_path(root, service, day):
    return root / "daily" / service["role"] / (day.isoformat() + ".json")


def save_day(root, service, result):
    if result["status"] == "available":
        clean = {
            key: result[key]
            for key in (
                "version",
                "day",
                "collected_at_utc",
                "source_fingerprint",
                "status",
                "reason",
            )
        }
        clean["rows"] = clean_rows(result["rows"])
        atomic_json(
            day_path(root, service, dt.date.fromisoformat(result["day"])), clean
        )


def build_report(root, service, now):
    end = now.astimezone(UTC).date()
    report = {
        "version": 1,
        "generated_at_utc": iso(now),
        "service_role": service["role"],
        "service_started_at_utc": service["service_started_at_utc"],
        "raw_log_retention_days": RAW_RETENTION_DAYS,
        "windows": [],
    }
    for days in (7, 14, 30):
        start = end - dt.timedelta(days=days)
        rows, missing = empty_rows(), []
        index = {(r["tool"], r["telemetry_class"]): r for r in rows}
        for offset in range(days):
            day = start + dt.timedelta(days=offset)
            try:
                saved = read_json(day_path(root, service, day))
                collected = timestamp(saved["collected_at_utc"])
                if (
                    saved["version"] != 1
                    or saved["status"] != "available"
                    or saved["day"] != day.isoformat()
                    or saved["source_fingerprint"] != service["source_fingerprint"]
                    or not service["telemetry_verified"]
                    or timestamp(service["service_started_at_utc"]) > midnight(day)
                    or not midnight(day + dt.timedelta(days=1)) + dt.timedelta(hours=1)
                    <= collected
                    <= now
                    or collected - midnight(day) > dt.timedelta(days=RAW_RETENTION_DAYS)
                ):
                    raise ValueError("invalid_archive")
                for row in clean_rows(saved["rows"]):
                    target = index[(row["tool"], row["telemetry_class"])]
                    for key in COUNTS + SUMS:
                        target[key] += row[key]
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                RecursionError,
                OverflowError,
            ):
                missing.append(day.isoformat())
        covered = days - len(missing)
        report["windows"].append(
            {
                "days": days,
                "start": start.isoformat(),
                "end_exclusive": end.isoformat(),
                "timezone": "UTC",
                "status": "available"
                if not missing
                else "incomplete"
                if covered
                else "unavailable",
                "covered_days": covered,
                "missing_days": missing,
                "counts_scope": "complete_window"
                if not missing
                else "covered_days_only",
                "rows": rows if covered else [],
            }
        )
    return report


def operator_client(profile):
    if (
        not isinstance(profile, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", profile)
        or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
        or os.environ.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
        or os.environ.get("AWS_CONTAINER_CREDENTIALS_FULL_URI")
    ):
        raise ValueError("operator_profile_required")
    import boto3
    from botocore.config import Config

    return boto3.Session(profile_name=profile, region_name=REGION).client(
        "logs",
        endpoint_url="https://logs.us-east-1.amazonaws.com",
        config=Config(
            connect_timeout=5, read_timeout=10, retries={"total_max_attempts": 1}
        ),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        help="Existing operator profile; otherwise use the trusted deployment receipt.",
    )
    parser.add_argument(
        "--deployment-receipt", type=Path, default=DEFAULT_ROOT / "deployment.json"
    )
    parser.add_argument("--output-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument(
        "--service", choices=("production", "canary"), default="production"
    )
    args = parser.parse_args(argv)
    now = utcnow()
    output = args.output_root / (args.service + ".json")
    try:
        deployment = read_json(args.deployment_receipt)
        service = service_config(deployment, args.service)
        client = operator_client(args.profile or deployment.get("operator_profile"))
        results = []
        deadline = time.monotonic() + 120
        for offset in range(1, RAW_RETENTION_DAYS + 1):
            result = collect_day(
                client, service, now.date() - dt.timedelta(days=offset), now, deadline
            )
            save_day(args.output_root, service, result)
            results.append(
                {
                    "day": result["day"],
                    "status": result["status"],
                    "reason": result["reason"],
                }
            )
        report = build_report(args.output_root, service, now)
        atomic_json(output, report)
        atomic_json(
            args.output_root
            / "runs"
            / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + args.service + ".json"),
            {
                "generated_at_utc": iso(now),
                "service_role": args.service,
                "days": results,
            },
        )
        print("Public MCP aggregate export written; inspect window availability.")
        return 0 if report["windows"][0]["status"] == "available" else 2
    except Exception:
        atomic_json(
            output,
            {
                "version": 1,
                "generated_at_utc": iso(now),
                "service_role": args.service,
                "status": "unavailable",
                "reason": "configuration_or_collection_failed",
            },
        )
        print("Public MCP aggregate export unavailable; verify operator configuration.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
