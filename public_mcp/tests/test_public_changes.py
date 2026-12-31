import base64
import inspect
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from public_mcp import changes, registry
from public_mcp.content import InvalidRequest
from public_mcp.models import result_contract

EXPECTED_HASH = "5ec97e2b1ee53e3e735cc31b37e8f734d5eff9ed75eaf9087d62e514a836adf1"
LATEST_NOW = datetime(2026, 12, 28, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network access is disabled")

    monkeypatch.setattr("socket.socket", deny)


def validate_result(raw):
    model = changes.PublicChangesResult
    model.model_validate(raw, strict=True).model_dump()
    result_contract(model).validate_python(raw, strict=True).model_dump()
    assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000
    return raw


def execute(args=None, *, now=LATEST_NOW):
    validated = changes.PublicChangesInput.model_validate(args or {}, strict=True)
    return validate_result(changes.execute("get_public_changes", validated, now=now))


def compact_row(content_id, *, kind="article", title=None, description=""):
    title = title or content_id.replace("-", " ").title()
    url = "https://caskeycoding.com/lab/example-" + content_id
    return {
        "id": content_id,
        "kind": kind,
        "title": title,
        "url": url,
        "published_at": "2026-01-02T00:00:00Z",
        "content_sha256": changes.entry_digest(
            title=title,
            description=description,
            url=url,
            published_at="2026-01-02T00:00:00Z",
            sections=[],
        ),
    }


def install_snapshots(monkeypatch, previous, current, withdrawn_ids=frozenset()):
    snapshots = {}
    for snapshot_at, entries, withdrawn in (
        ("2026-12-01T00:00:00Z", previous, frozenset()),
        ("2026-12-02T00:00:00Z", current, withdrawn_ids),
    ):
        snapshots[snapshot_at] = {
            "snapshot_at": snapshot_at,
            "source_commit": "0" * 40,
            "entries": entries,
            "ledger_sha256": changes._ledger_sha256(entries),
            "withdrawn_ids": withdrawn,
        }
    monkeypatch.setattr(changes, "SNAPSHOTS", snapshots)


def encode_payload(payload):
    return base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")


def test_seed_snapshots_match_verified_public_history():
    assert [seed[0] for seed in changes._SEED_SNAPSHOTS] == [
        "2026-12-14T00:52:07Z",
        "2026-12-19T20:03:53Z",
        "2026-12-20T22:51:16Z",
        "2026-12-28T13:45:23Z",
    ]
    assert [len(seed[2]) for seed in changes._SEED_SNAPSHOTS] == [104, 106, 106, 150]
    assert [changes._ledger_sha256(seed[2]) for seed in changes._SEED_SNAPSHOTS] == [
        "fde12e7b5c2c8dbef5b61611e9fc6e52166fcdf0fb9dbb219f6aa4abcb491f6d",
        "d204a70a6babea9a4c907dd0668b37d74ca7a65dc0576bda6eea5e4b596999e2",
        "b3654069faa8bc6c1cd664d4b06e92f96e58870b0beff0e04651b12cc1965203",
        "982d86b284704c783b0ca97ed9f5f97225a80e6cd9dcf14e67ad3bed9ceb6ec9",
    ]
    for _snapshot_at, _commit, entries in changes._SEED_SNAPSHOTS:
        for content_id, row in entries.items():
            assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", content_id)
            assert row["id"] == content_id
            assert row["kind"] in {
                "article",
                "case-study",
                "dataset",
                "methodology",
                "lab",
                "art",
            }
            assert re.fullmatch(r"[0-9a-f]{64}", row["content_sha256"])
    latest = changes._SEED_SNAPSHOTS[-1][2]
    assert sum(row["kind"] == "case-study" for row in latest.values()) == 13
    assert sum(row["kind"] == "lab" for row in latest.values()) == 30
    assert sum(row["kind"] == "art" for row in latest.values()) == 12
    assert {
        "public-mcp",
        "public-mcp-methodology",
        "pokemon-vs-market",
        "lab-six-rounds",
        "art-frontier-20261227-k3-001",
    } <= set(latest)


def test_real_historical_delta_has_inline_expected_ids_and_citations():
    raw = execute()
    data = raw["data"]
    assert raw["status"] == "ok"
    assert data["resync_required"] is False
    assert data["previous_snapshot_at"] == "2026-12-14T00:52:07Z"
    assert data["current_snapshot_at"] == "2026-12-28T13:45:23Z"
    by_id = {row["content_id"]: row for row in data["changes"]}
    assert (
        by_id["spec-driven-folder-structure-keeping-it-trustworthy"]["change_kind"]
        == "added"
    )
    assert by_id["spec-driven-folder-structure-the-work-side"]["change_kind"] == "added"
    assert by_id["an-empty-edgar-result-has-three-meanings"]["change_kind"] == "revised"
    assert by_id["a-market-workstation-in-one-file"]["change_kind"] == "revised"
    assert len(data["changes"]) == 139
    assert by_id["public-mcp"]["change_kind"] == "revised"
    assert by_id["lab-six-rounds"]["change_kind"] == "added"
    assert by_id["art-frontier-20261227-k3-001"]["change_kind"] == "added"
    assert data["next_cursor"] == raw["pagination"]["next_cursor"]
    assert raw["pagination"]["count"] == len(data["changes"])
    assert raw["pagination"]["total_count"] == len(data["changes"])
    for row in data["changes"]:
        if row["change_kind"] in {"added", "revised"}:
            assert row["url"].startswith("https://caskeycoding.com/")
    assert raw["sources"]
    assert raw["sources"][0]["citation"].startswith("https://caskeycoding.com/")
    datetime.fromisoformat(raw["snapshot_at"])


def test_latest_cursor_replays_as_empty_delta():
    first = execute()
    cursor = first["data"]["next_cursor"]
    replay = execute({"since_cursor": cursor})
    assert replay["data"] == {
        "resync_required": False,
        "changes": [],
        "next_cursor": cursor,
        "current_snapshot_at": "2026-12-28T13:45:23Z",
        "previous_snapshot_at": "2026-12-28T13:45:23Z",
    }
    assert replay["pagination"] == {
        "next_cursor": cursor,
        "truncated": False,
        "count": 0,
        "total_count": 0,
    }


def test_expired_and_unretained_cursors_require_resync():
    earliest = changes._SEED_SNAPSHOTS[0]
    expired = changes._encode_cursor(
        earliest[0], changes._ledger_sha256(earliest[2]), None
    )
    latest_dt = datetime.fromisoformat(
        changes._SEED_SNAPSHOTS[-1][0].replace("Z", "+00:00")
    )
    raw = execute({"since_cursor": expired}, now=latest_dt + timedelta(days=40))
    assert raw["data"]["resync_required"] is True
    assert raw["data"]["changes"] == []
    assert raw["data"]["next_cursor"] is None
    assert raw["data"]["previous_snapshot_at"] is None
    assert raw["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 0,
        "total_count": None,
    }
    assert changes.RESYNC_LIMITATION in raw["limitations"]

    unretained = changes._encode_cursor("2020-01-01T00:00:00Z", "0" * 64, None)
    other = execute({"since_cursor": unretained})
    assert other["data"]["resync_required"] is True
    assert other["status"] == "ok"


def test_tampered_cursor_hash_is_rejected():
    earliest = changes._SEED_SNAPSHOTS[0]
    ledger_hash = changes._ledger_sha256(earliest[2])
    replacement = "0" if ledger_hash[-1] != "0" else "1"
    tampered = changes._encode_cursor(earliest[0], ledger_hash[:-1] + replacement, None)
    with pytest.raises(InvalidRequest):
        execute({"since_cursor": tampered})


def test_kind_mismatch_and_malformed_cursors_are_rejected():
    earliest = changes._SEED_SNAPSHOTS[0]
    cursor = changes._encode_cursor(
        earliest[0], changes._ledger_sha256(earliest[2]), None
    )
    with pytest.raises(InvalidRequest):
        execute({"since_cursor": cursor, "kind": "lab"})
    with pytest.raises(InvalidRequest):
        execute({"since_cursor": "!!!not-base64!!!"})
    extra = {
        "snapshot_at": earliest[0],
        "ledger_sha256": changes._ledger_sha256(earliest[2]),
        "kind": None,
        "extra": True,
    }
    with pytest.raises(InvalidRequest):
        execute({"since_cursor": encode_payload(extra)})


def test_kind_filter_applies_before_diff_and_cursor_replay(monkeypatch):
    previous = {}
    current = {
        "article-new": compact_row("article-new", kind="article"),
        "lab-new": compact_row("lab-new", kind="lab"),
    }
    install_snapshots(monkeypatch, previous, current)
    raw = execute({"kind": "lab"}, now=datetime(2026, 12, 3, tzinfo=UTC))
    assert [
        (row["content_id"], row["artifact_kind"]) for row in raw["data"]["changes"]
    ] == [("lab-new", "lab")]
    cursor = raw["data"]["next_cursor"]
    replay = execute(
        {"kind": "lab", "since_cursor": cursor}, now=datetime(2026, 12, 3, tzinfo=UTC)
    )
    assert replay["data"]["changes"] == []
    assert replay["data"]["next_cursor"] == cursor
    articles = execute({"kind": "article"}, now=datetime(2026, 12, 3, tzinfo=UTC))
    assert [row["content_id"] for row in articles["data"]["changes"]] == ["article-new"]


def manifest_item(access_marker, title, description):
    item = {
        "kind": "demo",
        "status": "in-progress",
        "slug": "/lab/" + title.casefold().replace("_", "-").replace(" ", "-"),
        "title": title,
        "description": description,
    }
    if access_marker != "missing":
        item["access"] = access_marker
    return item


def test_private_manifest_items_never_enter_snapshots_or_execute(monkeypatch):
    canaries = (
        "CANARY_PRIVATE_TITLE_77q",
        "CANARY_DRAFT_TITLE_88r",
        "CANARY_NONE_TITLE_99s",
        "CANARY_MISSING_TITLE_00t",
    )
    markers = ("private", "draft", None, "missing")
    before_items = [manifest_item("public", "Public Canary", "before")]
    after_items = [manifest_item("public", "Public Canary", "after")]
    for marker, canary in zip(markers, canaries, strict=True):
        before_items.append(manifest_item(marker, canary, "before private text"))
        after_items.append(
            manifest_item(marker, canary + " revised", "after private text")
        )
    before, _ = changes.build_snapshot_entries(manifest_items=before_items)
    after, _ = changes.build_snapshot_entries(manifest_items=after_items)
    assert set(before) == set(after) == {"lab-public-canary"}
    diff = changes.diff_entries(before, after)
    assert [(row["content_id"], row["change_kind"]) for row in diff] == [
        ("lab-public-canary", "revised")
    ]
    install_snapshots(monkeypatch, before, after)
    raw = execute(now=datetime(2026, 12, 3, tzinfo=UTC))
    serialized = json.dumps({"before": before, "after": after, "result": raw})
    for canary in canaries:
        assert canary not in serialized
    assert [row["content_id"] for row in raw["data"]["changes"]] == [
        "lab-public-canary"
    ]


def test_withdrawal_record_normalization_and_builder_removal():
    records = [
        {"recordType": "withdrawal", "id": "RETIRED-item-1"},
        {"recordType": "withdrawal", "artId": "/art/Old-Art"},
        {"recordType": "withdrawal", "slug": "bad_slug"},
        {"recordType": "withdrawal", "id": 7},
        {"recordType": "other", "id": "not-withdrawn"},
        None,
    ]
    assert changes.withdrawn_ids_from_records(records) == frozenset(
        {"retired-item-1", "old-art"}
    )
    entries, withdrawn = changes.build_snapshot_entries(
        manifest_items=[
            {
                "access": "public",
                "kind": "demo",
                "status": "in-progress",
                "slug": "/art/old-art",
                "title": "Public art",
            },
            {"recordType": "withdrawal", "slug": "/art/old-art"},
        ]
    )
    assert entries == {}
    assert withdrawn == frozenset({"old-art", "art-old-art"})


def test_withdrawn_and_removed_rows_have_zero_retired_metadata(monkeypatch):
    retired = compact_row("retired-item-1", title="RETIRED_TITLE_CANARY_991z")
    retired["url"] = "https://caskeycoding.com/lab/secret-old-slug"
    previous = {
        "retired-item-1": retired,
        "removed-item-2": compact_row(
            "removed-item-2", title="REMOVED_TITLE_CANARY_992z"
        ),
    }
    pure = changes.diff_entries(
        previous, {}, withdrawn_ids=frozenset({"retired-item-1"})
    )
    by_id = {row["content_id"]: row for row in pure}
    assert by_id["retired-item-1"]["change_kind"] == "withdrawn"
    assert by_id["removed-item-2"]["change_kind"] == "removed"
    for row in pure:
        assert row["artifact_kind"] is None
        assert row["title"] is None
        assert row["url"] is None
        assert row["published_at"] is None
    assert "RETIRED_TITLE_CANARY_991z" not in json.dumps(pure)
    assert "secret-old-slug" not in json.dumps(pure)

    install_snapshots(monkeypatch, previous, {}, frozenset({"retired-item-1"}))
    raw = execute(now=datetime(2026, 12, 3, tzinfo=UTC))
    assert {
        row["content_id"]: row["change_kind"] for row in raw["data"]["changes"]
    } == {
        "retired-item-1": "withdrawn",
        "removed-item-2": "removed",
    }
    serialized = json.dumps(raw)
    assert "RETIRED_TITLE_CANARY_991z" not in serialized
    assert "REMOVED_TITLE_CANARY_992z" not in serialized
    assert "secret-old-slug" not in serialized


def valid_change_row(**overrides):
    row = {
        "content_id": "public-item",
        "change_kind": "added",
        "artifact_kind": "article",
        "title": "Public item",
        "url": "https://caskeycoding.com/blog/public-item",
        "published_at": None,
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize(
    "row",
    [
        valid_change_row(change_kind="withdrawn", title="retired title"),
        valid_change_row(url=None),
        valid_change_row(url="https://example.com/public-item"),
    ],
)
def test_change_row_validator_rejects_inconsistent_metadata(row):
    with pytest.raises(ValidationError):
        changes.ChangeRow.model_validate(row, strict=True)


def test_data_validator_rejects_resync_with_changes():
    with pytest.raises(ValidationError):
        changes.PublicChangesData.model_validate(
            {
                "resync_required": True,
                "changes": [valid_change_row()],
                "next_cursor": None,
                "current_snapshot_at": "2026-12-20T22:51:16Z",
                "previous_snapshot_at": None,
            },
            strict=True,
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"since_cursor": "x" * 513},
        {"since_cursor": 7},
        {"kind": "private"},
        {"unexpected": True},
    ],
)
def test_input_validation_is_strict(payload):
    with pytest.raises(ValidationError):
        changes.PublicChangesInput.model_validate(payload, strict=True)


def test_diff_row_cap_reports_truncation(monkeypatch):
    current = {f"item-{index}": compact_row(f"item-{index}") for index in range(501)}
    install_snapshots(monkeypatch, {}, current)
    raw = execute(now=datetime(2026, 12, 3, tzinfo=UTC))
    assert len(raw["data"]["changes"]) == 500
    assert raw["pagination"]["truncated"] is True
    assert raw["pagination"]["count"] == 500
    assert raw["pagination"]["total_count"] == 501

    second = execute(
        {"since_cursor": raw["pagination"]["next_cursor"]},
        now=datetime(2026, 12, 3, tzinfo=UTC),
    )
    assert len(second["data"]["changes"]) == 1
    assert second["pagination"]["truncated"] is False
    recovered = {row["content_id"] for row in raw["data"]["changes"]}
    recovered.update(row["content_id"] for row in second["data"]["changes"])
    assert recovered == set(current)

    replay = execute(
        {"since_cursor": second["pagination"]["next_cursor"]},
        now=datetime(2026, 12, 3, tzinfo=UTC),
    )
    assert replay["data"]["resync_required"] is False
    assert replay["data"]["changes"] == []
    assert replay["pagination"]["truncated"] is False

    appended = dict(changes.SNAPSHOTS)
    appended["2026-12-03T00:00:00Z"] = {
        "snapshot_at": "2026-12-03T00:00:00Z",
        "source_commit": "1" * 40,
        "entries": {**current, "item-new": compact_row("item-new")},
    }
    appended["2026-12-03T00:00:00Z"]["ledger_sha256"] = changes._ledger_sha256(
        appended["2026-12-03T00:00:00Z"]["entries"]
    )
    monkeypatch.setattr(changes, "SNAPSHOTS", appended)
    new_delta = execute(
        {"since_cursor": second["pagination"]["next_cursor"]},
        now=datetime(2026, 12, 3, tzinfo=UTC),
    )
    assert new_delta["data"]["changes"] == [
        {
            "content_id": "item-new",
            "change_kind": "added",
            "artifact_kind": "article",
            "title": "Item New",
            "url": "https://caskeycoding.com/lab/example-item-new",
            "published_at": "2026-01-02T00:00:00Z",
        }
    ]


def test_multi_page_change_deltas_are_lossless_and_offset_bound(monkeypatch):
    current = {
        f"item-{index:04d}": compact_row(
            f"item-{index:04d}", kind="lab" if index % 2 else "article"
        )
        for index in range(1250)
    }
    install_snapshots(monkeypatch, {}, current)
    moment = datetime(2026, 12, 3, tzinfo=UTC)
    pages = []
    cursor = None
    while True:
        payload = {} if cursor is None else {"since_cursor": cursor}
        page = execute(payload, now=moment)
        pages.append(page)
        cursor = page["pagination"]["next_cursor"]
        if not page["pagination"]["truncated"]:
            break
    assert [len(page["data"]["changes"]) for page in pages] == [500, 500, 250]
    recovered = [row for page in pages for row in page["data"]["changes"]]
    assert len({row["content_id"] for row in recovered}) == 1250
    assert {row["content_id"] for row in recovered} == set(current)
    replay = execute({"since_cursor": cursor}, now=moment)
    assert replay["data"]["changes"] == []

    position = json.loads(
        base64.urlsafe_b64decode(pages[0]["pagination"]["next_cursor"].encode())
    )
    position["offset"] = 501
    with pytest.raises(InvalidRequest):
        execute({"since_cursor": encode_payload(position)}, now=moment)


def test_kind_filtered_change_delta_continues_without_loss(monkeypatch):
    current = {
        f"item-{index:04d}": compact_row(
            f"item-{index:04d}", kind="lab" if index % 2 else "article"
        )
        for index in range(1250)
    }
    install_snapshots(monkeypatch, {}, current)
    moment = datetime(2026, 12, 3, tzinfo=UTC)
    rows = []
    cursor = None
    while True:
        payload = {"kind": "lab"}
        if cursor is not None:
            payload["since_cursor"] = cursor
        page = execute(payload, now=moment)
        rows.extend(page["data"]["changes"])
        cursor = page["pagination"]["next_cursor"]
        if not page["pagination"]["truncated"]:
            break
    assert len(rows) == 625
    assert len({row["content_id"] for row in rows}) == 625
    assert all(row["artifact_kind"] == "lab" for row in rows)
    assert (
        execute({"kind": "lab", "since_cursor": cursor}, now=moment)["data"]["changes"]
        == []
    )


def test_module_contract_and_public_registry_invariance():
    assert set(changes.TOOLS) == {"get_public_changes"}
    assert set(changes.TITLES) == set(changes.TOOLS)
    assert set(changes.ANNOTATIONS) == set(changes.TOOLS)
    expected_annotations = {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    }
    for name, (
        input_model,
        _description,
        example,
        result_model,
    ) in changes.TOOLS.items():
        assert changes.ANNOTATIONS[name] == expected_annotations
        args = input_model.model_validate(example, strict=True)
        raw = changes.execute(name, args)
        assert raw["status"] == "ok"
        result_model.model_validate(raw, strict=True).model_dump()
        result_contract(result_model).validate_python(raw, strict=True).model_dump()
        assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000
        assert name in registry.REGISTRY
    signature = inspect.signature(changes.execute)
    assert list(signature.parameters) == ["name", "args", "tool_version", "now"]
    assert signature.parameters["now"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["tool_version"].default == "1.5.0"
    assert registry.VERSION == "1.5.0"
    assert registry.catalog_hash() == EXPECTED_HASH
    checked_in = json.loads(
        (Path(__file__).parents[1] / "generated" / "catalog.json").read_text(
            encoding="utf-8"
        )
    )
    assert checked_in == registry.generated_catalog()
