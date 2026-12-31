"""Offline collector boundaries; no claim about deployed CloudWatch persistence."""

import datetime as dt
import json
from unittest.mock import Mock

import pytest

from public_mcp import usage_report as u

NOW = dt.datetime(2026, 10, 19, 12, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 10, 18)


def config():
    return {
        "version": 1,
        "region": "us-east-1",
        "raw_log_retention_days": 14,
        "services": {
            "production": {
                "log_group": "/aws/lambda/caskeycoding-public-mcp",
                "service_started_at_utc": "2026-09-01T00:00:00Z",
                "telemetry_verified": True,
            }
        },
    }


def metric(**changes):
    return dict(
        tool="get_public_content",
        version="1.0.0",
        outcome="ok",
        duration_ms=2.5,
        count=1,
        telemetry_class="external",
        response_bytes=300,
        cache_status="pinned_snapshot",
        source_age_seconds=None,
        source_age_reason="publication_date_unavailable",
        **changes,
    )


def event(value=None):
    return {
        "timestamp": int(u.midnight(DAY).timestamp() * 1000),
        "message": json.dumps(value or metric()),
    }


def collect(client, receipt=None, day=DAY):
    return u.collect_day(
        client, u.service_config(receipt or config(), "production"), day, NOW
    )


@pytest.mark.parametrize(
    ("raw_hint", "expected"),
    [
        (None, "unknown"),
        ("", "unknown"),
        (" \t\n", "unknown"),
        ("claude-desktop/1.2", "claude"),
        ("Claude-Code/2.1", "claude"),
        ("ANTHROPIC-SDK", "claude"),
        ("ChatGPT-User/1.0", "chatgpt"),
        ("OpenAI/1.0", "chatgpt"),
        ("openai-chatgpt", "chatgpt"),
        ("Cursor/0.50", "cursor"),
        ("cursor-agent", "cursor"),
        ("Cursor Visual Studio Code", "cursor"),
        ("VSCode/1.105", "vscode"),
        ("Visual Studio Code/1.105", "vscode"),
        ("Gemini-CLI/0.20", "gemini"),
        ("google gemini client", "gemini"),
        ("curl/8.12", "other"),
        ("python-requests/2.32", "other"),
        ("TOPSECRET-UA-CANARY-xyz789", "other"),
        ("unknown-bot", "other"),
        ("Claude OpenAI Cursor", "claude"),
        ("ChatGPT Cursor", "chatgpt"),
        ("Visual Studio Code Gemini", "vscode"),
        (42, "unknown"),
    ],
)
def test_classify_client_family_is_coarse_deterministic_and_allowlisted(
    raw_hint, expected
):
    actual = u.classify_client_family(raw_hint)
    assert actual == expected
    assert actual in u.CLIENT_FAMILIES
    assert len(actual) <= max(map(len, u.CLIENT_FAMILIES))
    assert actual != raw_hint


def test_extra_fields_never_leave_parser_or_aggregates():
    value = metric(arguments="PRIVATE_SENTINEL", client_id="PRIVATE_SENTINEL")
    clean = u.parse_metric(json.dumps(value))
    assert "PRIVATE_SENTINEL" not in json.dumps(clean)
    result = collect(
        Mock(filter_log_events=Mock(return_value={"events": [event(value)]}))
    )
    assert result["status"] == "available"
    assert "PRIVATE_SENTINEL" not in json.dumps(result)


@pytest.mark.parametrize(
    "wrap",
    [
        lambda s: s,
        lambda s: "[INFO]\t2026-10-18T00:00:00Z\trequest-id\t" + s,
        lambda s: json.dumps({"logger": "public_mcp.metrics", "message": s}),
    ],
)
def test_lambda_metric_wrappers(wrap):
    assert u.parse_metric(wrap(json.dumps(metric())))["tool"] == "get_public_content"


@pytest.mark.parametrize(
    "key,value",
    [
        ("tool", "arbitrary"),
        ("telemetry_class", "attacker"),
        ("outcome", "isError"),
        ("version", "private"),
        ("duration_ms", float("nan")),
        ("response_bytes", True),
        ("source_age_reason", "raw exception"),
    ],
)
def test_invalid_dimensions_and_nonfinite_values_rejected(key, value):
    value_dict = metric()
    value_dict[key] = value
    with pytest.raises(ValueError):
        u.parse_metric(json.dumps(value_dict))


def test_outcome_and_internal_calls_stay_separate():
    internal = metric()
    internal.update(telemetry_class="internal", outcome="error")
    result = collect(
        Mock(
            filter_log_events=Mock(return_value={"events": [event(), event(internal)]})
        )
    )
    rows = {
        row["telemetry_class"]: row
        for row in result["rows"]
        if row["tool"] == "get_public_content"
    }
    assert rows["external"]["requests"] == rows["external"]["ok"] == 1
    assert rows["external"]["error"] == 0
    assert rows["internal"]["error"] == 1
    assert rows["internal"]["ok"] == 0


def test_empty_paginated_pages_are_not_the_end_and_targets_are_fixed():
    client = Mock()
    client.filter_log_events.side_effect = [
        {"events": [], "nextToken": "next"},
        {"events": [event()]},
    ]
    assert collect(client)["status"] == "available"
    first, second = [call.kwargs for call in client.filter_log_events.call_args_list]
    assert first["logGroupName"] == config()["services"]["production"]["log_group"]
    assert first["startTime"] == int(u.midnight(DAY).timestamp() * 1000)
    assert (
        first["endTime"]
        == int(u.midnight(DAY + dt.timedelta(days=1)).timestamp() * 1000) - 1
    )
    assert first["filterPattern"] == '"telemetry_class"'
    assert second["nextToken"] == "next"


def test_zero_requires_verified_start_retention_and_settled_complete_day():
    client = Mock(filter_log_events=Mock(return_value={"events": []}))
    complete = collect(client)
    assert complete["status"] == "available"
    assert all(row["requests"] == 0 for row in complete["rows"])
    for day in (NOW.date(), NOW.date() - dt.timedelta(days=14)):
        result = collect(client, day=day)
        assert result["status"] != "available"
        assert result["rows"] == []
    for key, value in (
        ("telemetry_verified", False),
        ("service_started_at_utc", "2026-10-18T01:00:00Z"),
    ):
        receipt = config()
        receipt["services"]["production"][key] = value
        assert collect(client, receipt)["rows"] == []


@pytest.mark.parametrize(
    "responses",
    [
        [{"events": [], "nextToken": "same"}] * 3,
        [{"events": [{"message": "PRIVATE_SENTINEL", "timestamp": 0}]}],
    ],
)
def test_bounded_failure_hides_raw_events_and_errors(responses):
    client = Mock()
    client.filter_log_events.side_effect = responses
    result = collect(client)
    assert result["status"] == "incomplete"
    assert result["rows"] == []
    assert "PRIVATE_SENTINEL" not in json.dumps(result)
    assert client.filter_log_events.call_count <= 3
    client.filter_log_events.side_effect = RuntimeError("PRIVATE_SENTINEL")
    assert collect(client)["reason"] == "collection_failed"


def test_archive_supports_older_windows_without_inventing_raw_retention(tmp_path):
    service = u.service_config(config(), "production")
    rows = collect(Mock(filter_log_events=Mock(return_value={"events": [event()]})))[
        "rows"
    ]
    for offset in range(1, 31):
        day = NOW.date() - dt.timedelta(days=offset)
        saved = {
            "version": 1,
            "day": day.isoformat(),
            "status": "available",
            "reason": None,
            "collected_at_utc": u.iso(
                u.midnight(day + dt.timedelta(days=1)) + dt.timedelta(hours=2)
            ),
            "source_fingerprint": service["source_fingerprint"],
            "rows": rows,
        }
        u.save_day(tmp_path, service, saved)
    report = u.build_report(tmp_path, service, NOW)
    assert [window["status"] for window in report["windows"]] == ["available"] * 3
    assert report["windows"][2]["rows"][0]["requests"] >= 0
    assert report["windows"][2]["covered_days"] == 30
    assert report["raw_log_retention_days"] == 14
    u.day_path(tmp_path, service, DAY).unlink()
    window = u.build_report(tmp_path, service, NOW)["windows"][0]
    assert window["status"] == "incomplete"
    assert window["missing_days"] == [DAY.isoformat()]
    assert window["counts_scope"] == "covered_days_only"


def test_empty_archive_is_unavailable_and_changed_source_cannot_reuse_it(tmp_path):
    service = u.service_config(config(), "production")
    assert all(
        w["status"] == "unavailable" and not w["rows"]
        for w in u.build_report(tmp_path, service, NOW)["windows"]
    )
    day = collect(Mock(filter_log_events=Mock(return_value={"events": []})))
    u.save_day(tmp_path, service, day)
    changed = config()
    changed["services"]["production"]["service_started_at_utc"] = "2026-08-01T00:00:00Z"
    assert (
        u.build_report(tmp_path, u.service_config(changed, "production"), NOW)[
            "windows"
        ][0]["covered_days"]
        == 0
    )


def test_receipt_rejects_arbitrary_roles_region_and_missing_proof():
    for change in (
        lambda c: c.update(region="other"),
        lambda c: c["services"].update(private={}),
        lambda c: c["services"]["production"].update(log_group="https://example.com"),
    ):
        receipt = config()
        change(receipt)
        with pytest.raises(ValueError):
            u.service_config(receipt, "production")


def test_runtime_credentials_are_rejected(monkeypatch):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "runtime")
    with pytest.raises(ValueError):
        u.operator_client("operator-readonly")


def test_deployment_mapping_cannot_select_other_lambda_groups():
    receipt = config()
    receipt["services"]["production"]["log_group"] = "/aws/lambda/private-service"
    with pytest.raises(ValueError):
        u.service_config(receipt, "production")


def test_day_admits_final_millisecond_and_rejects_next_midnight():
    final = event()
    final["timestamp"] = (
        int(u.midnight(DAY + dt.timedelta(days=1)).timestamp() * 1000) - 1
    )
    client = Mock(filter_log_events=Mock(return_value={"events": [final]}))
    assert collect(client)["status"] == "available"
    final["timestamp"] += 1
    assert collect(client)["status"] == "incomplete"


@pytest.mark.parametrize("bound", ["MAX_PAGES", "MAX_EVENTS", "MAX_SECONDS"])
def test_collection_limits_are_explicit_incomplete(monkeypatch, bound):
    monkeypatch.setattr(u, bound, 0)
    client = Mock(filter_log_events=Mock(return_value={"events": [event()]}))
    result = collect(client)
    assert result["status"] == "incomplete"
    assert result["reason"] == "collection_bound"
    assert result["rows"] == []


def test_cli_uses_receipt_operator_profile_and_produces_complete_week(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(u, "utcnow", lambda: NOW)
    receipt = config()
    receipt["operator_profile"] = "existing-operator"
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    client = Mock(filter_log_events=Mock(return_value={"events": []}))
    factory = Mock(return_value=client)
    monkeypatch.setattr(u, "operator_client", factory)
    assert (
        u.main(["--deployment-receipt", str(path), "--output-root", str(tmp_path)]) == 0
    )
    factory.assert_called_once_with("existing-operator")
    report = json.loads((tmp_path / "production.json").read_text())
    assert report["windows"][0]["status"] == "available"
    assert report["windows"][2]["status"] == "incomplete"
    assert "existing-operator" not in json.dumps(report)


def test_ops_kpi_rollup_mirrors_usage_report_tools_and_metric_schema():
    """Lockstep guard: `src/handlers/ops_kpi_rollup.py` mirrors the pure
    `TOOLS`, `TELEMETRY_CLASSES`, `OUTCOMES`, and `parse_metric` validator from
    `public_mcp/usage_report.py` because only `src/**` is packaged into
    `BackendStack` Lambdas.
    """
    import importlib.util
    from pathlib import Path

    from public_mcp import registry

    rollup_path = (
        Path(__file__).resolve().parents[2] / "src" / "handlers" / "ops_kpi_rollup.py"
    )
    if not rollup_path.is_file():
        pytest.skip("monorepo lockstep file absent in standalone public mirror")
    spec = importlib.util.spec_from_file_location("ops_kpi_rollup", rollup_path)
    assert spec is not None and spec.loader is not None
    rollup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rollup)

    assert rollup.TOOLS == u.TOOLS
    assert set(rollup.REGISTERED_TOOLS) == set(registry.REGISTRY)
    assert rollup.TELEMETRY_CLASSES == u.CLASSES
    assert rollup.OUTCOMES == ("ok", "error")
    assert rollup.ALLOWED_VERSIONS == u.ALLOWED_VERSIONS
    assert rollup.CLIENT_FAMILIES == u.CLIENT_FAMILIES
    assert rollup.TRANSPORTS == u.TRANSPORTS

    for client_family in u.CLIENT_FAMILIES:
        for transport in u.TRANSPORTS:
            sample = json.dumps(
                {**metric(), "client_family": client_family, "transport": transport}
            )
            assert rollup.parse_metric(sample) == u.parse_metric(sample)

    for key, invalid in (
        ("client_family", "raw-client-name"),
        ("client_family", 42),
        ("transport", "smtp"),
        ("transport", False),
    ):
        sample = json.dumps({**metric(), key: invalid})
        assert rollup.parse_metric(sample) == u.parse_metric(sample)
        assert rollup.parse_metric(sample)[key] is None

    for tool in u.TOOLS:
        sample = json.dumps({**metric(), "tool": tool, "version": registry.VERSION})
        assert rollup.parse_metric(sample) == u.parse_metric(sample)

    for bad_key, bad_val in (
        ("tool", "unlisted"),
        ("telemetry_class", "spoofed"),
        ("outcome", "isError"),
        ("duration_ms", float("nan")),
        ("response_bytes", True),
    ):
        bad_raw = json.dumps({**metric(), bad_key: bad_val})
        with pytest.raises(ValueError):
            rollup.parse_metric(bad_raw)


def _tool_request(path, arguments, user_agent=None, source_ip="203.0.113.99"):
    is_mcp = path == "/mcp"
    body = (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_equation", "arguments": arguments},
        }
        if is_mcp
        else arguments
    )
    headers = {
        "host": "mcp.caskeycoding.com",
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
    }
    if user_agent is not None:
        headers["user-agent"] = user_agent
    return {
        "version": "2.0",
        "routeKey": f"POST {path}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": headers,
        "requestContext": {
            "http": {
                "method": "POST",
                "path": path,
                "sourceIp": source_ip,
                "protocol": "HTTP/1.1",
            },
            "stage": "$default",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _tool_metric_rows(caplog):
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "public_mcp.metrics"
        and record.getMessage().startswith('{"tool"')
    ]


def test_mcp_and_rest_emit_one_coarse_dimensioned_metric_per_call(monkeypatch, caplog):
    import logging

    from public_mcp.handler import handler

    monkeypatch.setenv("PUBLIC_MCP_ENABLED", "true")
    monkeypatch.setenv("HOST_ALLOWED", "mcp.caskeycoding.com")
    monkeypatch.setattr("public_mcp.handler.admit", lambda _: True)
    arguments = {"equation_id": "black-scholes"}

    with caplog.at_level(logging.INFO, logger="public_mcp.metrics"):
        response = handler(_tool_request("/mcp", arguments, "Claude-Code/2.1"), {})
        assert response["statusCode"] == 200
        rows = _tool_metric_rows(caplog)
        assert len(rows) == 1
        assert rows[0]["telemetry_class"] == "external"
        assert rows[0]["client_family"] == "claude"
        assert rows[0]["transport"] == "mcp"

        caplog.clear()
        monkeypatch.setenv("TELEMETRY_CLASS", "internal")
        response = handler(_tool_request("/mcp", arguments), {})
        assert response["statusCode"] == 200
        rows = _tool_metric_rows(caplog)
        assert len(rows) == 1
        assert rows[0]["telemetry_class"] == "internal"
        assert rows[0]["client_family"] == "unknown"
        assert rows[0]["transport"] == "mcp"

        caplog.clear()
        monkeypatch.delenv("TELEMETRY_CLASS")
        canary = "TOPSECRET-UA-CANARY-xyz789"
        source_ip = "203.0.113.99"
        response = handler(
            _tool_request(
                "/tools/get_equation", arguments, canary, source_ip=source_ip
            ),
            {},
        )
        assert response["statusCode"] == 200
        rows = _tool_metric_rows(caplog)
        assert len(rows) == 1
        assert rows[0]["telemetry_class"] == "external"
        assert rows[0]["client_family"] == "other"
        assert rows[0]["transport"] == "rest"
        serialized = json.dumps(rows[0])
        assert canary not in serialized
        assert source_ip not in serialized
