import base64
import inspect
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from public_mcp import public_labs, registry
from public_mcp.content import InvalidRequest
from public_mcp.models import result_contract

EXPECTED_HASH = "5ec97e2b1ee53e3e735cc31b37e8f734d5eff9ed75eaf9087d62e514a836adf1"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network access is disabled")

    monkeypatch.setattr("socket.socket", deny)


def validate_result(name, raw):
    model = public_labs.TOOLS[name][3]
    model.model_validate(raw, strict=True).model_dump()
    result_contract(model).validate_python(raw, strict=True).model_dump()
    assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000
    return raw


def execute(name, payload):
    input_model = public_labs.TOOLS[name][0]
    args = input_model.model_validate(payload, strict=True)
    return validate_result(name, public_labs.execute(name, args))


def synthetic_lab(lab_id, title):
    return {
        "lab_id": lab_id,
        "title": title,
        "url": "https://caskeycoding.com/lab/" + lab_id,
        "kind": "demo",
        "status": "in-progress",
        "description": "Synthetic public Lab",
    }


def manifest_item(**overrides):
    item = {
        "slug": "/lab/public-canary",
        "title": "PUBLIC_LAB_CANARY",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Public description",
    }
    item.update(overrides)
    return item


def encode_payload(payload):
    return base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")


def test_seed_contains_thirty_valid_unique_public_labs():
    assert public_labs.LAB_COUNT == 30
    assert len(public_labs._LABS) == 30
    assert re.fullmatch(r"[0-9a-f]{64}", public_labs.MANIFEST_SHA256)
    ids = [lab["lab_id"] for lab in public_labs._LABS]
    assert len(set(ids)) == 30
    assert ids == sorted(ids)
    for lab in public_labs._LABS:
        public_labs.LabRow.model_validate({**lab, "match_tier": 0}, strict=True)
        assert lab["url"].startswith("https://caskeycoding.com/lab/")
    six = next(lab for lab in public_labs._LABS if lab["title"] == "Six Rounds")
    assert six["lab_id"] == "six-rounds"
    assert six["url"] == "https://caskeycoding.com/lab/six-rounds"


def test_six_rounds_search_then_exact_lookup_is_the_discovery_flow():
    found = execute("search_public_labs", {"query": "Six Rounds"})
    assert found["status"] == "ok"
    assert found["data"][0]["title"] == "Six Rounds"
    assert found["data"][0]["url"] == "https://caskeycoding.com/lab/six-rounds"
    assert found["data"][0]["match_tier"] == 0
    assert found["snapshot_at"] == public_labs.SNAPSHOT_AT
    assert found["sources"] == [
        {
            "provider": "caskeycoding.com public manifest",
            "citation": "https://caskeycoding.com/manifest.json",
            "retrieved_at": public_labs.SNAPSHOT_AT,
        }
    ]
    looked_up = execute("get_public_lab", {"title": found["data"][0]["title"]})
    assert looked_up["data"]["found"] is True
    assert looked_up["data"]["lab_id"] == "six-rounds"
    assert looked_up["data"]["url"] == found["data"][0]["url"]
    assert looked_up["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 1,
        "total_count": 1,
    }


@pytest.mark.parametrize("title", ["six rounds", "  Six   Rounds  "])
def test_exact_lookup_normalizes_case_and_whitespace(title):
    raw = execute("get_public_lab", {"title": title})
    assert raw["data"]["found"] is True
    assert raw["data"]["title"] == "Six Rounds"


def test_exact_title_tier_beats_longer_and_word_only_matches():
    labs = [
        synthetic_lab("six-weeks", "Six Weeks With Claude Duet"),
        synthetic_lab("six-rounds-expanded", "Six Rounds Expanded"),
        synthetic_lab("six-rounds", "Six Rounds"),
    ]
    page, pagination = public_labs.search_labs(labs, "Six Rounds", 5)
    assert [row["title"] for row in page] == [
        "Six Rounds",
        "Six Rounds Expanded",
        "Six Weeks With Claude Duet",
    ]
    assert [row["match_tier"] for row in page] == [0, 1, 3]
    assert pagination["total_count"] == 3


def test_match_tier_precedes_alphabetical_order():
    labs = [
        synthetic_lab("alpha-lab", "Alpha Lab"),
        synthetic_lab("lab-expanded", "Lab Expanded"),
        synthetic_lab("lab", "Lab"),
    ]
    page, _ = public_labs.search_labs(labs, "lab", 5)
    assert [row["title"] for row in page] == ["Lab", "Lab Expanded", "Alpha Lab"]
    assert [row["match_tier"] for row in page] == [0, 1, 2]


def test_nonexact_and_unknown_titles_return_found_false_without_echo():
    for title in ("Six", "Nonexistent Lab Canary 123"):
        raw = execute("get_public_lab", {"title": title})
        assert raw["status"] == "ok"
        assert raw["data"] == {
            "found": False,
            "lab_id": None,
            "title": None,
            "url": None,
            "kind": None,
            "status": None,
            "description": None,
        }
        assert raw["pagination"] == {
            "next_cursor": None,
            "truncated": False,
            "count": 0,
            "total_count": 0,
        }
        assert title not in json.dumps(raw)


def test_private_nonlab_and_excluded_manifest_rows_are_never_indexed():
    items = [manifest_item()]
    for index, access in enumerate(("private", "draft", None)):
        items.append(
            manifest_item(
                access=access,
                slug=f"/lab/private-{index}",
                title=f"PRIVATE_LAB_CANARY_A{index}",
            )
        )
    items.append(
        {
            "slug": "/lab/private-missing",
            "title": "PRIVATE_LAB_CANARY_MISSING",
            "kind": "demo",
            "status": "in-progress",
            "description": "hidden",
        }
    )
    for index, kind in enumerate(("article", "post", "system")):
        items.append(
            manifest_item(
                kind=kind,
                slug=f"/lab/kind-{index}",
                title=f"PRIVATE_KIND_CANARY_{index}",
            )
        )
    items.extend(
        [
            manifest_item(
                status="archived", slug="/lab/archived", title="PRIVATE_STATUS_CANARY"
            ),
            manifest_item(slug="/lab", title="PRIVATE_HUB_CANARY"),
            manifest_item(slug="/lab/marathon-coach", title="PRIVATE_COACH_CANARY"),
        ]
    )
    index = public_labs.build_lab_index(items)
    assert [row["lab_id"] for row in index] == ["public-canary"]
    serialized = json.dumps(index)
    assert "PUBLIC_LAB_CANARY" in serialized
    assert "PRIVATE_" not in serialized


def test_lab_id_normalization_and_duplicate_resolution_are_deterministic():
    items = [
        manifest_item(slug="/lab/first-path", title="Second duplicate"),
        manifest_item(slug="/lab/First_Path", title="First duplicate"),
        manifest_item(slug="/lab/nested/Unique_Slug", title="Nested"),
    ]
    index = public_labs.build_lab_index(items)
    assert [(row["lab_id"], row["title"]) for row in index] == [
        ("first-path", "First duplicate"),
        ("unique-slug", "Nested"),
    ]


def test_pagination_walks_every_match_in_stable_order():
    expected, expected_page = public_labs.search_labs(public_labs._LABS, "board", 25)
    assert len(expected) >= 3
    assert expected_page["next_cursor"] is None
    first = execute("search_public_labs", {"query": "board", "limit": 1})
    assert first["pagination"]["count"] == 1
    assert first["pagination"]["truncated"] is True
    assert first["pagination"]["next_cursor"] is not None
    assert first["pagination"]["total_count"] == len(expected)
    rows = list(first["data"])
    cursor = first["pagination"]["next_cursor"]
    while cursor is not None:
        following = execute(
            "search_public_labs", {"query": "board", "limit": 1, "cursor": cursor}
        )
        assert following["pagination"]["total_count"] == len(expected)
        rows.extend(following["data"])
        cursor = following["pagination"]["next_cursor"]
    assert rows == expected
    assert len({row["lab_id"] for row in rows}) == len(expected)


def test_cursor_is_bound_to_query_limit_signature_and_offset():
    first = execute("search_public_labs", {"query": "board", "limit": 1})
    cursor = first["pagination"]["next_cursor"]
    assert cursor is not None
    for payload in (
        {"query": "board", "limit": 2, "cursor": cursor},
        {"query": "market", "limit": 1, "cursor": cursor},
        {"query": "board", "limit": 1, "cursor": "!!!not-base64!!!"},
    ):
        with pytest.raises(InvalidRequest):
            execute("search_public_labs", payload)
    position = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    position["offset"] = 2
    with pytest.raises(InvalidRequest):
        execute(
            "search_public_labs",
            {
                "query": "board",
                "limit": 1,
                "cursor": encode_payload(position),
            },
        )
    sig = public_labs._search_signature("board", 1, 1)
    wrong_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    with pytest.raises(InvalidRequest):
        execute(
            "search_public_labs",
            {
                "query": "board",
                "limit": 1,
                "cursor": encode_payload({"offset": 1, "sig": wrong_sig}),
            },
        )
    with pytest.raises(InvalidRequest):
        execute(
            "search_public_labs",
            {
                "query": "board",
                "limit": 1,
                "cursor": encode_payload({"offset": 999, "sig": sig}),
            },
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"query": ""},
        {"query": "x" * 121},
        {"query": "board", "limit": 0},
        {"query": "board", "limit": 26},
        {"query": "board", "foo": 1},
    ],
)
def test_search_input_validation_is_strict(payload):
    with pytest.raises(ValidationError):
        public_labs.LabSearchInput.model_validate(payload, strict=True)


@pytest.mark.parametrize("payload", [{"title": ""}, {"title": "x" * 161}])
def test_lookup_input_validation_is_strict(payload):
    with pytest.raises(ValidationError):
        public_labs.LabLookupInput.model_validate(payload, strict=True)


def test_whitespace_only_domain_inputs_are_invalid_requests():
    with pytest.raises(InvalidRequest):
        execute("search_public_labs", {"query": " "})
    with pytest.raises(InvalidRequest):
        execute("get_public_lab", {"title": "  "})


def test_lookup_data_validator_rejects_partial_or_noncanonical_rows():
    base = {
        "found": False,
        "lab_id": None,
        "title": None,
        "url": None,
        "kind": None,
        "status": None,
        "description": None,
    }
    with pytest.raises(ValidationError):
        public_labs.LabLookupData.model_validate(
            {**base, "title": "Six Rounds"}, strict=True
        )
    with pytest.raises(ValidationError):
        public_labs.LabLookupData.model_validate(
            {
                "found": True,
                "lab_id": "six-rounds",
                "title": "Six Rounds",
                "url": "https://example.com/lab/six-rounds",
                "kind": "demo",
                "status": "in-progress",
                "description": "Public",
            },
            strict=True,
        )


def test_module_contract_and_public_registry_invariance():
    assert set(public_labs.TOOLS) == {"search_public_labs", "get_public_lab"}
    assert set(public_labs.TITLES) == set(public_labs.TOOLS)
    assert set(public_labs.ANNOTATIONS) == set(public_labs.TOOLS)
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
    ) in public_labs.TOOLS.items():
        assert public_labs.ANNOTATIONS[name] == expected_annotations
        args = input_model.model_validate(example, strict=True)
        raw = public_labs.execute(name, args)
        assert raw["status"] == "ok"
        result_model.model_validate(raw, strict=True).model_dump()
        result_contract(result_model).validate_python(raw, strict=True).model_dump()
        assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000
        assert name in registry.REGISTRY
    signature = inspect.signature(public_labs.execute)
    assert list(signature.parameters) == ["name", "args", "tool_version"]
    assert signature.parameters["tool_version"].default == "1.5.0"
    assert registry.VERSION == "1.5.0"
    assert registry.catalog_hash() == EXPECTED_HASH
    checked_in = json.loads(
        (Path(__file__).parents[1] / "generated" / "catalog.json").read_text(
            encoding="utf-8"
        )
    )
    assert checked_in == registry.generated_catalog()
