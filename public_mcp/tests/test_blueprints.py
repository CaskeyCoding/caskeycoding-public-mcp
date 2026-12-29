"""Contract and hostile-input tests for the unwired blueprint catalog."""

import base64
import copy
import inspect
import json

import pytest
from pydantic import ValidationError

from public_mcp import blueprints, registry
from public_mcp.content import InvalidRequest
from public_mcp.models import result_contract

EXPECTED_ANNOTATIONS = {
    "read_only_hint": True,
    "destructive_hint": False,
    "idempotent_hint": True,
    "open_world_hint": False,
}
DETAIL_FIELDS = set(blueprints.BLUEPRINT_FIELDS)


def valid_record():
    return copy.deepcopy(blueprints._BLUEPRINTS[0])


def call(name, arguments):
    input_model = blueprints.TOOLS[name][0]
    args = input_model.model_validate(arguments, strict=True)
    return blueprints.execute(name, args)


def assert_result_contract(name, raw):
    result_model = blueprints.TOOLS[name][3]
    direct = result_model.model_validate(raw, strict=True)
    assert direct.model_dump() == raw
    union = result_contract(result_model)
    validated = union.validate_python(raw, strict=True)
    assert validated.model_dump() == raw
    assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000


def encode_cursor(payload):
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode("ascii")


def test_curated_seed_integrity():
    records = blueprints._BLUEPRINTS
    assert 8 <= len(records) <= 10
    assert {record["source_repo"] for record in records} == set(
        blueprints.SourceRepo.__args__
    )
    assert all(
        sum(item["source_repo"] == repo for item in records) <= 3
        for repo in blueprints.SourceRepo.__args__
    )
    identifiers = [record["blueprint_id"] for record in records]
    assert identifiers == sorted(set(identifiers))
    assert set(blueprints._BY_ID) == set(identifiers)
    for record in records:
        blueprints.validate_blueprint_record(record)
        assert "Permission is hereby granted" in record["license_notice"]
        assert "The above copyright notice" in record["license_notice"]
        assert len(record["license_notice"].encode("utf-8")) <= 3000
        assert 1 <= len(record["content"].splitlines()) <= 80
        assert len(record["content"]) <= 4000
        assert len(record["content"].encode("utf-8")) <= 3500
        assert max(map(len, record["content"].splitlines())) < 160
        assert record["url"] == (
            f"https://github.com/{record['source_repo']}/blob/"
            f"{record['source_commit']}/{record['source_path']}"
        )
        assert ".." not in record["source_path"].split("/")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("source_path", "../secret.md"),
        ("source_path", "scripts/../secret.md"),
        ("source_path", ".."),
        ("source_path", "./x"),
        ("source_commit", "a" * 39),
        ("license_spdx", "Apache-2.0"),
        ("license_notice", "a" * 3100),
        ("content", "\n".join(["x"] * 81)),
        ("content", "x" * 2000 + "\n" + "y" * 2000),
        ("title", "x"),
        ("summary", "too short"),
        ("source_repo", "CaskeyCoding/not-allowlisted"),
        ("blueprint_id", "Uppercase_ID"),
        ("title", 123),
        ("title", None),
        ("content", 123),
    ],
)
def test_validate_blueprint_record_rejects_bad_fields(key, value):
    record = valid_record()
    record[key] = value
    if key in {"source_path", "source_commit"} and isinstance(value, str):
        record["url"] = (
            f"https://github.com/{record['source_repo']}/blob/"
            f"{record['source_commit']}/{record['source_path']}"
        )
    with pytest.raises(ValueError):
        blueprints.validate_blueprint_record(record)


def test_validate_blueprint_record_rejects_missing_license_phrases():
    for phrase in ("Permission is hereby granted", "The above copyright notice"):
        record = valid_record()
        record["license_notice"] = record["license_notice"].replace(phrase, "removed")
        with pytest.raises(ValueError):
            blueprints.validate_blueprint_record(record)


def test_validate_blueprint_record_rejects_url_mismatch():
    record = valid_record()
    record["url"] = record["url"].replace("github.com", "example.com")
    with pytest.raises(ValueError):
        blueprints.validate_blueprint_record(record)


def test_validate_blueprint_record_rejects_missing_and_extra_keys():
    missing = valid_record()
    missing.pop("content")
    with pytest.raises(ValueError):
        blueprints.validate_blueprint_record(missing)
    extra = valid_record()
    extra["path"] = "other.md"
    with pytest.raises(ValueError):
        blueprints.validate_blueprint_record(extra)


@pytest.mark.parametrize("record", [None, [], "record", 42])
def test_validate_blueprint_record_rejects_non_dict(record):
    with pytest.raises(ValueError):
        blueprints.validate_blueprint_record(record)


def test_private_key_canary_rejected():
    record = valid_record()
    canary = "-----BEGIN " + "TEST PRIVATE" + " KEY-----"
    record["content"] += "\n" + canary
    with pytest.raises(ValueError, match="forbidden pattern"):
        blueprints.validate_blueprint_record(record)


def test_aws_canary_rejected():
    record = valid_record()
    record["content"] += "\n" + "AKIA" + "0" * 16
    with pytest.raises(ValueError, match="forbidden pattern"):
        blueprints.validate_blueprint_record(record)


def test_secret_assignment_canary_rejected():
    record = valid_record()
    canary = "api" + "_key = '" + "0123456789abcdef" * 2 + "'"
    record["content"] += "\n" + canary
    with pytest.raises(ValueError, match="forbidden pattern"):
        blueprints.validate_blueprint_record(record)


@pytest.mark.parametrize("field", ("content", "license_notice"))
@pytest.mark.parametrize("surrogate", ("\ud800", "\udfff", "abc\ud800def"))
@pytest.mark.parametrize(
    "canary",
    (
        "AKIA" + "0" * 16,
        "-----BEGIN " + "TEST PRIVATE" + " KEY-----",
        "api_" + "key = '" + "0123456789abcdef0123456789abcdef" + "'",
    ),
)
def test_invalid_utf8_errors_are_static(field, surrogate, canary):
    record = valid_record()
    record[field] = canary + surrogate + record[field]
    with pytest.raises(ValueError) as excinfo:
        blueprints.validate_blueprint_record(record)
    error = excinfo.value
    expected = "bad license" if field == "license_notice" else "invalid field"
    assert type(error) is ValueError
    assert str(error) in {"bad license", "invalid field"}
    assert str(error) == expected
    assert error.args == (expected,)
    rendered = (str(error), repr(error.args), ascii(str(error)), ascii(error.args))
    for text in rendered:
        for fragment in ("AKIA", "PRIVATE", "0123456789abcdef"):
            assert fragment not in text
        assert "\ud800" not in text
        assert "\udfff" not in text
        assert "\\ud8" not in text.lower()


@pytest.mark.parametrize(
    "canary",
    [
        "C:" + chr(92) + "Users" + chr(92) + "eric",
        "C:" + "/Users/eric",
        "D:" + "/agent-temp/x",
        "/Users/eric/x",
        "/home/eric/x",
        "/root/x",
    ],
)
def test_local_path_canaries_rejected(canary):
    record = valid_record()
    record["content"] += "\n" + canary
    with pytest.raises(ValueError, match="forbidden pattern"):
        blueprints.validate_blueprint_record(record)


def test_detail_model_accepts_complete_record_and_validates_url():
    data = blueprints.BlueprintDetailData.model_validate(
        {"found": True, **valid_record()}, strict=True
    )
    assert data.found is True
    bad = {"found": True, **valid_record()}
    bad["url"] = "https://example.com/not-the-source"
    with pytest.raises(ValidationError):
        blueprints.BlueprintDetailData.model_validate(bad, strict=True)


def test_detail_model_forbids_not_found_payload():
    data = {"found": False, **{key: None for key in DETAIL_FIELDS}}
    empty = blueprints.BlueprintDetailData.model_validate(data, strict=True)
    assert empty.found is False
    data["content"] = "must not leak"
    with pytest.raises(ValidationError):
        blueprints.BlueprintDetailData.model_validate(data, strict=True)


def test_get_blueprint_known_id_returns_full_record():
    expected = blueprints._BLUEPRINTS[0]
    raw = call("get_blueprint", {"blueprint_id": expected["blueprint_id"]})
    assert_result_contract("get_blueprint", raw)
    assert raw["status"] == "ok"
    assert raw["data"] == {"found": True, **expected}
    assert raw["data"]["content"]
    assert "Permission is hereby granted" in raw["data"]["license_notice"]
    assert len(raw["data"]["license_notice"].encode("utf-8")) <= 3000
    assert raw["sources"] == [
        {
            "provider": expected["source_repo"],
            "citation": expected["url"],
            "retrieved_at": blueprints.SNAPSHOT_AT,
        }
    ]
    assert raw["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 1,
        "total_count": 1,
    }


def test_all_curated_blueprints_still_execute_after_utf8_guard():
    assert len(blueprints._BLUEPRINTS) == 10
    for expected in blueprints._BLUEPRINTS:
        blueprints.validate_blueprint_record(expected)
        raw = call("get_blueprint", {"blueprint_id": expected["blueprint_id"]})
        assert_result_contract("get_blueprint", raw)
        assert raw["data"] == {"found": True, **expected}
        assert "Permission is hereby granted" in raw["data"]["license_notice"]


def test_get_blueprint_unknown_id_is_empty_and_not_echoed():
    unknown = "no-such-blueprint-xyz"
    raw = call("get_blueprint", {"blueprint_id": unknown})
    assert_result_contract("get_blueprint", raw)
    assert raw["status"] == "ok"
    assert raw["data"]["found"] is False
    assert set(raw["data"]) == {"found", *DETAIL_FIELDS}
    assert all(raw["data"][key] is None for key in DETAIL_FIELDS)
    assert raw["sources"] == []
    assert raw["pagination"]["count"] == 0
    assert raw["pagination"]["total_count"] == 0
    assert unknown not in json.dumps(raw)


@pytest.mark.parametrize("extra", ["path", "source_path", "url"])
def test_get_blueprint_forbids_path_and_url_inputs(extra):
    payload = {"blueprint_id": "ballast-local-ci-decision", extra: "other.md"}
    with pytest.raises(ValidationError):
        blueprints.GetBlueprintInput.model_validate(payload, strict=True)


@pytest.mark.parametrize("identifier", ["Uppercase", "under_score", "-leading"])
def test_get_blueprint_rejects_invalid_identifiers(identifier):
    with pytest.raises(ValidationError):
        blueprints.GetBlueprintInput.model_validate(
            {"blueprint_id": identifier}, strict=True
        )


def test_list_blueprints_paginates_without_duplicates():
    identifiers = []
    cursor = None
    pages = 0
    while True:
        arguments = {"limit": 3}
        if cursor is not None:
            arguments["cursor"] = cursor
        raw = call("list_blueprints", arguments)
        assert_result_contract("list_blueprints", raw)
        page_ids = [row["blueprint_id"] for row in raw["data"]]
        assert len(page_ids) <= 3
        identifiers.extend(page_ids)
        assert raw["pagination"]["count"] == len(page_ids)
        assert raw["pagination"]["total_count"] == len(blueprints._BLUEPRINTS)
        cursor = raw["pagination"]["next_cursor"]
        assert raw["pagination"]["truncated"] == (cursor is not None)
        assert all(
            "content" not in row and "license_notice" not in row for row in raw["data"]
        )
        pages += 1
        if cursor is None:
            break
    assert pages == 4
    assert identifiers == sorted(blueprints._BY_ID)
    assert len(identifiers) == len(set(identifiers))


def test_list_blueprints_repository_filter_and_sources():
    raw = call(
        "list_blueprints",
        {"source_repo": "CaskeyCoding/toolindex", "limit": 20},
    )
    assert_result_contract("list_blueprints", raw)
    expected = sorted(
        record["blueprint_id"]
        for record in blueprints._BLUEPRINTS
        if record["source_repo"] == "CaskeyCoding/toolindex"
    )
    assert [row["blueprint_id"] for row in raw["data"]] == expected
    assert {row["source_repo"] for row in raw["data"]} == {"CaskeyCoding/toolindex"}
    assert raw["pagination"]["total_count"] == len(expected)
    assert raw["sources"] == [
        {
            "provider": "CaskeyCoding/toolindex",
            "citation": "https://github.com/CaskeyCoding/toolindex",
            "retrieved_at": blueprints.SNAPSHOT_AT,
        }
    ]


def test_cursor_rejects_changed_filter_or_limit():
    first = call("list_blueprints", {"limit": 2})
    cursor = first["pagination"]["next_cursor"]
    assert cursor is not None
    with pytest.raises(InvalidRequest):
        call(
            "list_blueprints",
            {
                "source_repo": "CaskeyCoding/toolindex",
                "limit": 2,
                "cursor": cursor,
            },
        )
    with pytest.raises(InvalidRequest):
        call("list_blueprints", {"limit": 3, "cursor": cursor})


@pytest.mark.parametrize(
    "cursor",
    [
        "garbage",
        "",
        "!!!!",
        "\u2603",
        encode_cursor([]),
        encode_cursor({"offset": 0}),
        encode_cursor({"offset": True, "sig": "bad"}),
    ],
)
def test_malformed_cursors_rejected(cursor):
    with pytest.raises(InvalidRequest):
        call("list_blueprints", {"limit": 2, "cursor": cursor})


def test_cursor_rejects_tampered_offsets_and_extra_keys():
    first = call("list_blueprints", {"limit": 2})
    cursor = first["pagination"]["next_cursor"]
    payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    with pytest.raises(InvalidRequest):
        call(
            "list_blueprints",
            {"limit": 2, "cursor": encode_cursor({**payload, "offset": 1})},
        )
    for offset in (-1, len(blueprints._BLUEPRINTS), True, "2"):
        tampered = {**payload, "offset": offset}
        with pytest.raises(InvalidRequest):
            call("list_blueprints", {"limit": 2, "cursor": encode_cursor(tampered)})
    with pytest.raises(InvalidRequest):
        call(
            "list_blueprints",
            {"limit": 2, "cursor": encode_cursor({**payload, "extra": 1})},
        )


def test_cursor_rejected_when_resync_filter_has_no_rows(monkeypatch):
    first = call("list_blueprints", {"limit": 1})
    cursor = first["pagination"]["next_cursor"]
    monkeypatch.setattr(blueprints, "_BLUEPRINTS", ())
    with pytest.raises(InvalidRequest):
        call("list_blueprints", {"limit": 1, "cursor": cursor})


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 0},
        {"limit": 51},
        {"limit": 2.0},
        {"limit": "2"},
        {"source_repo": "CaskeyCoding/private"},
        {"cursor": "x" * 513},
        {"path": "other.md"},
    ],
)
def test_list_input_rejects_invalid_arguments(arguments):
    with pytest.raises(ValidationError):
        blueprints.ListBlueprintsInput.model_validate(arguments, strict=True)


def test_execute_normalizes_dicts_and_rejects_unknown_tool():
    raw = blueprints.execute(
        "get_blueprint", {"blueprint_id": "toolindex-listing-manifest"}
    )
    assert raw["data"]["found"] is True
    with pytest.raises(InvalidRequest):
        blueprints.execute("not_a_tool", {})


def test_standard_tool_module_contract(monkeypatch):
    def deny_network(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr("socket.socket", deny_network)
    assert set(blueprints.TOOLS) == {"list_blueprints", "get_blueprint"}
    assert set(blueprints.TITLES) == set(blueprints.TOOLS)
    assert set(blueprints.ANNOTATIONS) == set(blueprints.TOOLS)
    assert list(inspect.signature(blueprints.execute).parameters) == [
        "name",
        "args",
        "tool_version",
    ]
    assert (
        inspect.signature(blueprints.execute).parameters["tool_version"].default
        == "1.5.0"
    )
    assert registry.VERSION == "1.5.0"
    assert registry.catalog_hash() == (
        "5ec97e2b1ee53e3e735cc31b37e8f734d5eff9ed75eaf9087d62e514a836adf1"
    )
    for name, (
        input_model,
        description,
        example,
        result_model,
    ) in blueprints.TOOLS.items():
        assert description
        assert blueprints.ANNOTATIONS[name] == EXPECTED_ANNOTATIONS
        assert name in registry.REGISTRY
        assert issubclass(result_model, blueprints.SuccessResult)
        args = input_model.model_validate(example, strict=True)
        raw = blueprints.execute(name, args)
        assert raw["status"] == "ok"
        assert raw["snapshot_at"] == blueprints.SNAPSHOT_AT
        assert raw["as_of"] is None
        assert raw["as_of_reason"]
        assert raw["methodology_url"] == "https://caskeycoding.com/mcp"
        assert raw["methodology_url_reason"] is None
        assert raw["units"] == "published_text"
        assert len(raw["limitations"]) == 2
        assert_result_contract(name, raw)
