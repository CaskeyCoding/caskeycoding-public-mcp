import base64
import hashlib
import inspect
import json
import re
import socket
from datetime import datetime

import pytest
from pydantic import ValidationError

from public_mcp import art_provenance as mod
from public_mcp.content import InvalidRequest
from public_mcp.models import result_contract
from public_mcp.registry import REGISTRY, VERSION, catalog_hash

EXPECTED_IDS = {
    "checks-fable-001",
    "checks-kimi-001",
    "cut-astra-001",
    "cut-fable-001",
    "first-impressions-astra-001",
    "first-impressions-fable-001",
    "first-impressions-k3-001",
    "frontier-20261227-astra-001",
    "frontier-20261227-fable-001",
    "frontier-20261227-gemini-001",
    "frontier-20261227-k3-001",
    "wander-fable-001",
}
EXPECTED_COLLECTIONS = [
    {
        "series_slug": "checks",
        "series_title": "The Week of Checks",
        "work_count": 2,
        "active_count": 2,
        "withdrawn_count": 0,
    },
    {
        "series_slug": "cut",
        "series_title": "What Was Cut",
        "work_count": 2,
        "active_count": 2,
        "withdrawn_count": 0,
    },
    {
        "series_slug": "first-impressions",
        "series_title": "First Impressions",
        "work_count": 3,
        "active_count": 3,
        "withdrawn_count": 0,
    },
    {
        "series_slug": "frontier-20261227",
        "series_title": "Frontier 20261227",
        "work_count": 4,
        "active_count": 4,
        "withdrawn_count": 0,
    },
    {
        "series_slug": "wander",
        "series_title": "Wander",
        "work_count": 1,
        "active_count": 1,
        "withdrawn_count": 0,
    },
]
TITLE_CANARY = "ACTIVE_TITLE_CANARY_441"
CAPTION_CANARY = "CAPTION_CANARY_552"
PROMPT_CANARY = "PROMPT_CANARY_663"
LIMITATION_CANARY = "LIM_CANARY_774"
TOOL_CANARY = "SCRIPT_TOOL_CANARY_885"
ARTIST_CANARY = "ARTIST_CANARY_996"
WRONG_NOTICE = "WRONG_NOTICE_SHOULD_BE_IGNORED"
ACTIVE_CANARIES = (
    TITLE_CANARY,
    CAPTION_CANARY,
    PROMPT_CANARY,
    LIMITATION_CANARY,
    TOOL_CANARY,
    ARTIST_CANARY,
    "a" * 64,
)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("network access is forbidden in these tests")

    monkeypatch.setattr(socket, "socket", denied)


def validate_result(name, raw):
    result_model = mod.TOOLS[name][3]
    direct = result_model.model_validate(raw, strict=True)
    direct.model_dump()
    union = result_contract(result_model).validate_python(raw, strict=True)
    union.model_dump()
    assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000


def execute(name, payload):
    input_model = mod.TOOLS[name][0]
    args = input_model.model_validate(payload, strict=True)
    raw = mod.execute(name, args)
    assert raw["status"] == "ok"
    validate_result(name, raw)
    return raw


def _synthetic_active():
    return {
        "schemaVersion": 2,
        "id": "synthetic-active-441",
        "series": {"slug": "synthetic-series", "title": "Synthetic Series", "order": 1},
        "title": TITLE_CANARY,
        "caption": CAPTION_CANARY,
        "prompt": {"text": PROMPT_CANARY, "evidence": "verified-record"},
        "artist": {"creditLabel": ARTIST_CANARY},
        "rendering": {"method": "script-code", "tool": TOOL_CANARY},
        "created": {"date": "2026-12-01"},
        "publishedAt": "2026-12-02T00:00:00Z",
        "provenance": {"kind": "records", "limitations": LIMITATION_CANARY},
        "images": {
            "artwork": {"type": "image/png", "sha256": "a" * 64},
            "thumbnail": {"type": "image/webp"},
        },
    }


def _synthetic_withdrawal():
    record = _synthetic_active()
    record.update(
        {
            "id": "synthetic-withdrawn-441",
            "recordType": "withdrawal",
            "theme": "synthetic",
            "edition": "one",
            "catalogedOn": "2026-12-03",
            "withdrawnAt": "2026-12-04T00:00:00Z",
            "editorialUpdated": "2026-12-04T00:00:00Z",
            "notice": WRONG_NOTICE,
        }
    )
    return record


def _cursor(payload):
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _collection_signature(series_slug, limit, offset=0):
    return hashlib.sha256(
        json.dumps(
            ["list_art_collections", series_slug, limit, offset], sort_keys=True
        ).encode()
    ).hexdigest()


def test_seed_integrity_and_real_collection_counts():
    assert mod.SOURCE_COMMIT == "7cda4f192dcd1813b3b71c2b2c23fa0502d546f6"
    assert re.fullmatch(r"[0-9a-f]{40}", mod.SOURCE_COMMIT)
    assert len(mod._RECORDS) == 12
    assert {record["id"] for record in mod._RECORDS} == EXPECTED_IDS
    assert len(mod._BY_ID) == len(mod._RECORDS)
    for record in mod._RECORDS:
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", record["id"])
        projected = mod.provenance_from_record(record)
        parsed = mod.ArtProvenanceData.model_validate(projected, strict=True)
        assert projected["method_label"] == mod.METHOD_LABELS[projected["method"]]
        assert parsed.found is True
        assert parsed.withdrawn is False
    assert mod._COLLECTIONS == EXPECTED_COLLECTIONS
    result = execute("list_art_collections", {})
    assert result["data"] == EXPECTED_COLLECTIONS
    assert result["pagination"]["total_count"] == 5
    assert all(
        row["active_count"] + row["withdrawn_count"] == row["work_count"]
        for row in result["data"]
    )
    assert datetime.fromisoformat(mod.SNAPSHOT_AT).tzinfo is not None


def test_real_script_code_label_and_nullable_publication_date():
    result = execute("get_artwork_provenance", {"art_id": "wander-fable-001"})
    data = result["data"]
    assert data["method"] == "script-code"
    assert data["method_label"] == "Code (script)"
    assert data["method_label"] != "Image generation"
    synthetic = mod.provenance_from_record(_synthetic_active())
    assert synthetic["method"] == "script-code"
    assert synthetic["method_label"] == "Code (script)"
    checks = execute("get_artwork_provenance", {"art_id": "checks-kimi-001"})
    assert checks["data"]["published_at"] is None
    mod.ArtProvenanceData.model_validate(checks["data"], strict=True)


def test_real_asset_urls_mime_extensions_and_digest():
    result = execute("get_artwork_provenance", {"art_id": "checks-kimi-001"})
    data = result["data"]
    assert data["url"] == "https://caskeycoding.com/art/checks-kimi-001"
    assert (
        data["artwork_url"]
        == "https://caskeycoding.com/art/checks-kimi-001/artwork.png"
    )
    assert (
        data["thumbnail_url"]
        == "https://caskeycoding.com/art/checks-kimi-001/thumbnail.png"
    )
    assert (
        data["artwork_sha256"]
        == "79a9ed93b9968a7d6185bed20cd7c089fe2b95d1c8971a1523cb036b25424781"
    )
    assert re.fullmatch(r"[0-9a-f]{64}", data["artwork_sha256"])
    wander = mod.provenance_from_record(mod._BY_ID["wander-fable-001"])
    assert (
        wander["artwork_url"]
        == "https://caskeycoding.com/art/wander-fable-001/artwork.jpg"
    )
    assert (
        wander["thumbnail_url"]
        == "https://caskeycoding.com/art/wander-fable-001/thumbnail.webp"
    )


def test_synthetic_active_projection_carries_public_fields():
    projected = mod.provenance_from_record(_synthetic_active())
    mod.ArtProvenanceData.model_validate(projected, strict=True)
    assert projected["found"] is True
    assert projected["withdrawn"] is False
    assert projected["title"] == TITLE_CANARY
    assert projected["caption"] == CAPTION_CANARY
    assert projected["prompt_text"] == PROMPT_CANARY
    assert projected["provenance_limitations"] == LIMITATION_CANARY
    assert projected["rendering_tool"] == TOOL_CANARY
    assert projected["artist_credit"] == ARTIST_CANARY
    assert projected["artwork_sha256"] == "a" * 64
    assert projected["published_at"] == "2026-12-02T00:00:00Z"
    assert projected["withdrawn_at"] is None
    assert projected["notice"] is None


def test_withdrawal_strips_hostile_work_fields():
    projected = mod.provenance_from_record(_synthetic_withdrawal())
    assert projected["found"] is True
    assert projected["withdrawn"] is True
    assert projected["art_id"] == "synthetic-withdrawn-441"
    assert projected["url"] == "https://caskeycoding.com/art/synthetic-withdrawn-441"
    assert projected["series_slug"] == "synthetic-series"
    assert projected["series_title"] == "Synthetic Series"
    assert projected["withdrawn_at"] == "2026-12-04T00:00:00Z"
    assert projected["notice"] == mod.WITHDRAWAL_NOTICE
    assert projected["notice"] == "This artwork has been withdrawn."
    for field in mod._WITHDRAWN_WORK_FIELDS:
        assert projected[field] is None, field
    serialized = json.dumps(projected)
    for canary in (*ACTIVE_CANARIES, WRONG_NOTICE):
        assert canary not in serialized
    mod.ArtProvenanceData.model_validate(projected, strict=True)


def test_withdrawal_collection_counts_and_serialized_summary_are_safe():
    summaries = mod.collection_summaries([_synthetic_withdrawal()])
    assert summaries == [
        {
            "series_slug": "synthetic-series",
            "series_title": "Synthetic Series",
            "work_count": 1,
            "active_count": 0,
            "withdrawn_count": 1,
        }
    ]
    assert set(summaries[0]) == {
        "series_slug",
        "series_title",
        "work_count",
        "active_count",
        "withdrawn_count",
    }
    serialized = json.dumps(summaries)
    for canary in (*ACTIVE_CANARIES, WRONG_NOTICE):
        assert canary not in serialized
    mod.CollectionSummary.model_validate(summaries[0], strict=True)


def test_withdrawal_execute_envelope_strips_hostile_fields(monkeypatch):
    withdrawal = _synthetic_withdrawal()
    monkeypatch.setattr(mod, "_BY_ID", {**mod._BY_ID, withdrawal["id"]: withdrawal})
    result = execute("get_artwork_provenance", {"art_id": withdrawal["id"]})
    assert result["data"]["withdrawn"] is True
    assert result["data"]["notice"] == mod.WITHDRAWAL_NOTICE
    assert result["sources"] == [
        {
            "provider": "Caskey Coding /art gallery",
            "citation": "https://caskeycoding.com/art/synthetic-withdrawn-441",
            "retrieved_at": mod.SNAPSHOT_AT,
        }
    ]
    assert result["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 1,
        "total_count": 1,
    }
    serialized = json.dumps(result)
    for canary in (*ACTIVE_CANARIES, WRONG_NOTICE):
        assert canary not in serialized


def test_projection_key_sets_are_uniform_and_results_are_fresh():
    active = mod.provenance_from_record(_synthetic_active())
    withdrawn = mod.provenance_from_record(_synthetic_withdrawal())
    missing = mod.provenance_from_record(None)
    assert set(active) == set(withdrawn) == set(missing) == set(mod._PROVENANCE_KEYS)
    missing["title"] = "changed"
    assert mod.provenance_from_record(None)["title"] is None
    active["title"] = "changed"
    assert mod.provenance_from_record(_synthetic_active())["title"] == TITLE_CANARY


def test_missing_model_rejects_any_metadata():
    projected = mod.provenance_from_record(None)
    projected["title"] = "must not appear"
    with pytest.raises(ValidationError):
        mod.ArtProvenanceData.model_validate(projected, strict=True)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "leaked title"),
        ("artwork_sha256", "b" * 64),
        ("prompt_text", "leaked prompt"),
        ("published_at", "2026-12-02T00:00:00Z"),
        ("method", "script-code"),
    ],
)
def test_withdrawn_model_rejects_work_metadata(field, value):
    projected = mod.provenance_from_record(_synthetic_withdrawal())
    projected[field] = value
    with pytest.raises(ValidationError):
        mod.ArtProvenanceData.model_validate(projected, strict=True)


def test_withdrawn_model_rejects_wrong_notice():
    projected = mod.provenance_from_record(_synthetic_withdrawal())
    projected["notice"] = WRONG_NOTICE
    with pytest.raises(ValidationError):
        mod.ArtProvenanceData.model_validate(projected, strict=True)


@pytest.mark.parametrize(
    ("method", "label"),
    [("script-code", "Image generation"), ("browser-code", "Code (script)")],
)
def test_active_model_rejects_method_label_mismatch(method, label):
    projected = mod.provenance_from_record(_synthetic_active())
    projected["method"] = method
    projected["method_label"] = label
    with pytest.raises(ValidationError):
        mod.ArtProvenanceData.model_validate(projected, strict=True)


def test_found_model_rejects_unknown_withdrawal_state():
    projected = mod.provenance_from_record(_synthetic_active())
    projected["withdrawn"] = None
    with pytest.raises(ValidationError):
        mod.ArtProvenanceData.model_validate(projected, strict=True)


def test_active_model_rejects_withdrawal_metadata():
    projected = mod.provenance_from_record(_synthetic_active())
    projected["withdrawn_at"] = "2026-12-04T00:00:00Z"
    with pytest.raises(ValidationError):
        mod.ArtProvenanceData.model_validate(projected, strict=True)


def test_collection_summary_model_rejects_unbalanced_counts():
    with pytest.raises(ValidationError):
        mod.CollectionSummary.model_validate(
            {
                "series_slug": "synthetic-series",
                "series_title": "Synthetic Series",
                "work_count": 2,
                "active_count": 2,
                "withdrawn_count": 1,
            },
            strict=True,
        )


def test_collection_filter_and_unknown_filter():
    selected = mod._COLLECTIONS[0]["series_slug"]
    result = execute("list_art_collections", {"series_slug": selected})
    assert [row["series_slug"] for row in result["data"]] == [selected]
    assert result["pagination"]["count"] == 1
    assert result["pagination"]["total_count"] == 1
    missing = execute("list_art_collections", {"series_slug": "no-such-series-xyz"})
    assert missing["data"] == []
    assert missing["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 0,
        "total_count": 0,
    }


def test_collection_limit_one_paginates_in_deterministic_order():
    expected = [row["series_slug"] for row in mod._COLLECTIONS]
    assert len(expected) > 1
    cursor = None
    actual = []
    pages = 0
    while True:
        payload = {"limit": 1}
        if cursor is not None:
            payload["cursor"] = cursor
        result = execute("list_art_collections", payload)
        assert result["pagination"]["count"] == 1
        assert result["pagination"]["total_count"] == len(expected)
        actual.extend(row["series_slug"] for row in result["data"])
        cursor = result["pagination"]["next_cursor"]
        assert result["pagination"]["truncated"] == (cursor is not None)
        pages += 1
        if cursor is None:
            break
    assert pages == len(expected)
    assert actual == expected
    assert len(actual) == len(set(actual))


def test_cursor_reuse_with_different_limit_or_filter_is_invalid():
    first = execute("list_art_collections", {"limit": 1})
    cursor = first["pagination"]["next_cursor"]
    assert cursor is not None
    for payload in (
        {"limit": 2, "cursor": cursor},
        {"limit": 1, "series_slug": "checks", "cursor": cursor},
    ):
        args = mod.ListArtCollectionsInput.model_validate(payload, strict=True)
        with pytest.raises(InvalidRequest):
            mod.execute("list_art_collections", args)


@pytest.mark.parametrize("cursor", ["", "not-base64", "%%%%", "e30"])
def test_malformed_cursor_is_invalid(cursor):
    args = mod.ListArtCollectionsInput.model_validate(
        {"limit": 1, "cursor": cursor}, strict=True
    )
    with pytest.raises(InvalidRequest):
        mod.execute("list_art_collections", args)


@pytest.mark.parametrize(
    "position",
    [
        {"offset": 1},
        {"offset": 1, "sig": "wrong", "extra": True},
        {"offset": True, "sig": None},
        {"offset": -1, "sig": None},
        {"offset": 1.0, "sig": None},
        {"offset": 5, "sig": None},
        {"offset": 999, "sig": None},
        [1, 2],
    ],
)
def test_cursor_structure_signature_and_offsets_are_validated(position):
    signature = _collection_signature(None, 1)
    if isinstance(position, dict) and position.get("sig") is None and "sig" in position:
        position["sig"] = signature
    args = mod.ListArtCollectionsInput.model_validate(
        {"limit": 1, "cursor": _cursor(position)}, strict=True
    )
    with pytest.raises(InvalidRequest):
        mod.execute("list_art_collections", args)


def test_valid_offset_edit_is_rejected():
    first = execute("list_art_collections", {"limit": 1})
    payload = json.loads(base64.urlsafe_b64decode(first["pagination"]["next_cursor"]))
    payload["offset"] = 2
    args = mod.ListArtCollectionsInput.model_validate(
        {"limit": 1, "cursor": _cursor(payload)}, strict=True
    )
    with pytest.raises(InvalidRequest):
        mod.execute("list_art_collections", args)


def test_cursor_with_wrong_signature_is_invalid():
    args = mod.ListArtCollectionsInput.model_validate(
        {"limit": 1, "cursor": _cursor({"offset": 1, "sig": "0" * 64})},
        strict=True,
    )
    with pytest.raises(InvalidRequest):
        mod.execute("list_art_collections", args)


def test_any_cursor_is_invalid_for_empty_filter():
    signature = _collection_signature("no-such-series-xyz", 1)
    args = mod.ListArtCollectionsInput.model_validate(
        {
            "limit": 1,
            "series_slug": "no-such-series-xyz",
            "cursor": _cursor({"offset": 0, "sig": signature}),
        },
        strict=True,
    )
    with pytest.raises(InvalidRequest):
        mod.execute("list_art_collections", args)


@pytest.mark.parametrize(
    "payload",
    [
        {"series_slug": "BAD_SLUG"},
        {"series_slug": "../x"},
        {"limit": 0},
        {"limit": 51},
        {"limit": 1.0},
        {"cursor": "x" * 513},
        {"unexpected": True},
    ],
)
def test_collection_input_validation(payload):
    with pytest.raises(ValidationError):
        mod.ListArtCollectionsInput.model_validate(payload, strict=True)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"art_id": "BAD_ID"},
        {"art_id": "../x"},
        {"art_id": 7},
        {"art_id": "valid-id", "slug": "valid-id"},
    ],
)
def test_provenance_input_validation(payload):
    with pytest.raises(ValidationError):
        mod.GetArtworkProvenanceInput.model_validate(payload, strict=True)


def test_unknown_artwork_returns_clean_not_found_result():
    requested_id = "nonexistent-art-999"
    assert requested_id not in mod._BY_ID
    result = execute("get_artwork_provenance", {"art_id": requested_id})
    data = result["data"]
    assert data["found"] is False
    assert all(value is None for key, value in data.items() if key != "found")
    assert result["sources"] == []
    assert result["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 0,
        "total_count": 0,
    }
    assert requested_id not in json.dumps(data)
    assert result["coverage"]["artifact_count"] == 0


def test_collection_summaries_skip_malformed_records():
    records = [None, {}, {"schemaVersion": 1}, _synthetic_withdrawal()]
    assert mod.collection_summaries(records)[0]["work_count"] == 1


def test_malformed_active_records_raise_value_error():
    for mutate in (
        lambda record: record.update(schemaVersion=1),
        lambda record: record["rendering"].update(method="unknown"),
        lambda record: record["images"]["artwork"].update(type="image/gif"),
        lambda record: record["images"]["artwork"].update(sha256="A" * 64),
        lambda record: record.update(id="BAD_ID"),
    ):
        record = _synthetic_active()
        mutate(record)
        with pytest.raises(ValueError):
            mod.provenance_from_record(record)


def test_standard_tool_contract_and_public_registry_invariance():
    assert set(mod.TOOLS) == set(mod.TITLES) == set(mod.ANNOTATIONS)
    assert list(inspect.signature(mod.execute).parameters) == [
        "name",
        "args",
        "tool_version",
    ]
    assert inspect.signature(mod.execute).parameters["tool_version"].default == "1.5.0"
    assert VERSION == "1.5.0"
    assert (
        catalog_hash()
        == "5ec97e2b1ee53e3e735cc31b37e8f734d5eff9ed75eaf9087d62e514a836adf1"
    )
    for name, (input_model, description, example, result_model) in mod.TOOLS.items():
        assert mod.TITLES[name]
        assert description
        assert mod.ANNOTATIONS[name] == {
            "read_only_hint": True,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        }
        assert name in REGISTRY
        assert "atlas" not in name
        args = input_model.model_validate(example, strict=True)
        raw = mod.execute(name, args)
        assert raw["status"] == "ok"
        assert raw["tool_version"] == "1.5.0"
        assert raw["snapshot_at"] == mod.SNAPSHOT_AT
        assert raw["as_of"] is None
        assert raw["as_of_reason"]
        assert raw["units"] == "published_text"
        assert raw["methodology_url"] == "https://caskeycoding.com/mcp"
        assert raw["methodology_url_reason"] is None
        assert datetime.fromisoformat(raw["retrieved_at"]).tzinfo is not None
        assert result_model is mod.TOOLS[name][3]
        validate_result(name, raw)
    example = execute("get_artwork_provenance", {"art_id": "wander-fable-001"})
    assert example["data"]["method_label"] == "Code (script)"


def test_execute_accepts_dict_and_rejects_unknown_tool():
    raw = mod.execute("get_artwork_provenance", {"art_id": "wander-fable-001"})
    validate_result("get_artwork_provenance", raw)
    with pytest.raises(InvalidRequest):
        mod.execute("unknown-art-tool", {})
