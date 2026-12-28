import inspect
import json
import logging
import socket
import urllib.request
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from public_mcp import evidence, registry
from public_mcp.content import Corpus, InvalidRequest
from public_mcp.models import Artifact, result_contract

REAL_QUOTE = (
    "No account or API key is required. Ask the client to list public artifacts"
)
EXPECTED_ANNOTATIONS = {
    "read_only_hint": True,
    "destructive_hint": False,
    "idempotent_hint": True,
    "open_world_hint": False,
}
NULL_CITATION_FIELDS = ("content_id", "section_id", "url", "published_at", "title")


@pytest.fixture(scope="module")
def real_corpus():
    return Corpus.load()


def _make_item(
    identifier,
    title,
    sections,
    *,
    description="General published engineering notes",
    url=None,
    limitations=None,
):
    return Artifact.model_validate(
        {
            "id": identifier,
            "title": title,
            "url": url or f"https://caskeycoding.com/blog/{identifier}",
            "published_at": "2026-01-02T03:04:05+00:00",
            "published_at_reason": None,
            "kind": "article",
            "description": description,
            "author": "Test Author",
            "source_name": "Caskey Coding",
            "license": "Owner-approved synthetic test prose",
            "sections": [
                {"id": section_id, "title": section_title, "text": text}
                for section_id, section_title, text in sections
            ],
            "dataset": None,
            "limitations": limitations or ["Synthetic source limitation"],
        },
        strict=True,
    )


def _corpus(*items, snapshot_at=evidence.SNAPSHOT_AT):
    return SimpleNamespace(
        items={item.id: item for item in items},
        bundle_snapshot_at=snapshot_at,
    )


def _split_item():
    return _make_item(
        "split-evidence",
        "Alpha topic notes",
        [
            ("section-a", "First section", "Alpha appears alone in this section."),
            ("section-b", "Second section", "Beta appears alone in another section."),
        ],
        description="Alpha is the topic of this artifact",
    )


def _combined_item():
    return _make_item(
        "combined-evidence",
        "General engineering notes",
        [
            (
                "combined-section",
                "Combined evidence",
                "Alpha and beta co-occur here. Alpha appears twice in this passage.",
            )
        ],
    )


def _assert_result_contract(name, raw):
    result_model = evidence.TOOLS[name][3]
    result_model.model_validate(raw, strict=True).model_dump()
    validated = result_contract(result_model).validate_python(raw, strict=True)
    validated.model_dump()
    assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000
    assert raw["status"] == "ok"


def _assert_unverified(raw):
    assert raw["data"]["verified"] is False
    assert all(raw["data"][field] is None for field in NULL_CITATION_FIELDS)
    assert raw["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 0,
        "total_count": 0,
    }


@pytest.mark.parametrize("name", list(evidence.TOOLS))
def test_tool_module_contract_and_examples(name, real_corpus):
    input_model, description, example, result_model = evidence.TOOLS[name]
    assert isinstance(description, str) and description
    assert result_model in {
        evidence.EvidenceResult,
        evidence.CitationVerificationResult,
    }
    assert set(evidence.TITLES) == set(evidence.TOOLS)
    assert set(evidence.ANNOTATIONS) == set(evidence.TOOLS)
    assert evidence.TITLES[name]
    assert evidence.ANNOTATIONS[name] == EXPECTED_ANNOTATIONS
    assert name not in registry.REGISTRY
    assert name not in json.dumps(registry.generated_catalog())

    args = input_model.model_validate(example, strict=True)
    raw = evidence.execute(name, args, corpus=real_corpus)
    _assert_result_contract(name, raw)
    assert raw["snapshot_at"] == real_corpus.bundle_snapshot_at
    if name == "find_public_evidence":
        assert raw["data"]["found"] is True
    else:
        assert raw["data"]["verified"] is True


def test_execute_signature_and_registry_invariance():
    parameters = inspect.signature(evidence.execute).parameters
    assert list(parameters) == ["name", "args", "tool_version", "corpus"]
    assert [parameter.kind for parameter in list(parameters.values())[:3]] == [
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ]
    assert parameters["tool_version"].default == "1.4.1"
    assert parameters["corpus"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["corpus"].default is None
    assert registry.VERSION == "1.4.1"
    assert (
        registry.catalog_hash()
        == "fdd9733c88ee408b6826a4fb3151640f94a154597152714bc55c81c21f19d9c2"
    )


def test_real_evidence_passages_are_exact_source_spans(real_corpus):
    args = evidence.EvidenceQueryInput.model_validate(
        {"question": "public MCP", "limit": 2}, strict=True
    )
    raw = evidence.execute("find_public_evidence", args, corpus=real_corpus)
    _assert_result_contract("find_public_evidence", raw)
    assert raw["data"]["found"] is True
    assert 1 <= len(raw["data"]["passages"]) <= 2
    assert raw["pagination"]["count"] == len(raw["data"]["passages"])
    assert raw["pagination"]["total_count"] >= len(raw["data"]["passages"])
    assert evidence.PUBLISHED_TEXT_LIMITATION in raw["limitations"]
    assert len(raw["sources"]) == len(raw["data"]["passages"])

    for row in raw["data"]["passages"]:
        item = real_corpus.items[row["content_id"]]
        section = next(
            section for section in item.sections if section.id == row["section_id"]
        )
        assert row["passage"] in section.text
        assert 1 <= len(row["passage"]) <= 360
        assert row["url"] == item.url
        assert row["url"].startswith("https://caskeycoding.com/")
        assert row["limitations"][-1] == evidence.PASSAGE_BOUNDARY_NOTE
        assert len(row["limitations"]) <= 20


def test_single_term_query_can_match_one_section():
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "alpha", "limit": 5},
        corpus=_corpus(_split_item()),
    )
    assert raw["data"]["found"] is True
    assert raw["data"]["topic_match_count"] == 1
    assert [row["section_id"] for row in raw["data"]["passages"]] == ["section-a"]
    assert raw["pagination"]["total_count"] == 1


def test_stopword_only_query_is_an_empty_success(real_corpus):
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "the and of", "limit": 2},
        corpus=real_corpus,
    )
    _assert_result_contract("find_public_evidence", raw)
    assert raw["data"] == {"found": False, "topic_match_count": 0, "passages": []}
    assert evidence.NO_TERMS_NOTE in raw["limitations"]
    assert raw["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 0,
        "total_count": 0,
    }


def test_split_terms_do_not_count_as_section_evidence():
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "alpha beta", "limit": 5},
        corpus=_corpus(_split_item()),
    )
    _assert_result_contract("find_public_evidence", raw)
    assert raw["data"]["found"] is False
    assert raw["data"]["topic_match_count"] == 1
    assert raw["data"]["passages"] == []
    assert raw["pagination"]["total_count"] == 0


def test_combined_section_is_returned_without_split_item_passages():
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "alpha beta", "limit": 5},
        corpus=_corpus(_split_item(), _combined_item()),
    )
    assert raw["data"]["found"] is True
    assert raw["data"]["topic_match_count"] == 1
    assert [row["content_id"] for row in raw["data"]["passages"]] == [
        "combined-evidence"
    ]
    assert raw["data"]["passages"][0]["section_id"] == "combined-section"


def test_evidence_ranking_limit_and_total_count():
    items = [
        _make_item(
            identifier,
            "Alpha beta guide",
            [("main", "Evidence", text)],
        )
        for identifier, text in [
            ("item-a", "Alpha beta alpha."),
            ("item-b", "Alpha beta alpha beta."),
            ("item-c", "Alpha beta."),
        ]
    ]
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "alpha beta", "limit": 2},
        corpus=_corpus(*items),
    )
    assert [row["content_id"] for row in raw["data"]["passages"]] == [
        "item-b",
        "item-a",
    ]
    assert raw["data"]["topic_match_count"] == 3
    assert raw["pagination"] == {
        "next_cursor": None,
        "truncated": True,
        "count": 2,
        "total_count": 3,
    }


def test_extract_passage_is_contiguous_and_bounded():
    long_middle = ("middle words " * 180) + "alpha" + (" ending words" * 180)
    texts = [
        "alpha " + "following words " * 180,
        long_middle,
        ("preceding words " * 180) + "alpha",
        "plain text without a query occurrence " * 60,
    ]
    for text in texts:
        assert len(text) > 2000
        passage = evidence.extract_passage(text, ["alpha"])
        assert passage in text
        assert 1 <= len(passage) <= 360
        assert not passage.startswith("...")
        assert not passage.endswith("...")

    bounded = evidence.extract_passage(long_middle, ["alpha"], limit=40)
    assert bounded in long_middle
    assert 1 <= len(bounded) <= 40


def test_extract_passage_short_text_returns_stripped_source():
    text = "  Alpha short passage with complete words.  "
    assert evidence.extract_passage(text, ["alpha"]) == text.strip()
    with pytest.raises(ValueError):
        evidence.extract_passage(text, ["alpha"], limit=361)


def test_passage_limitations_are_capped():
    item = _make_item(
        "many-limitations",
        "Alpha beta guide",
        [("main", "Evidence", "Alpha beta passage")],
        limitations=[f"Limitation {index}" for index in range(30)],
    )
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "alpha beta"},
        corpus=_corpus(item),
    )
    limitations = raw["data"]["passages"][0]["limitations"]
    assert len(limitations) == 16
    assert limitations[-1] == evidence.PASSAGE_BOUNDARY_NOTE


def test_real_citation_verifies_by_content_id_and_exact_url(real_corpus):
    item = real_corpus.items["public-mcp"]
    for locator in ({"content_id": "public-mcp"}, {"url": item.url}):
        args = evidence.CitationInput.model_validate(
            {"quote": REAL_QUOTE, **locator}, strict=True
        )
        raw = evidence.execute("verify_citation", args, corpus=real_corpus)
        _assert_result_contract("verify_citation", raw)
        assert raw["data"] == {
            "verified": True,
            "content_id": "public-mcp",
            "section_id": "connect",
            "url": item.url,
            "published_at": item.published_at,
            "title": item.title,
        }
        assert raw["sources"] == [
            {
                "provider": item.source_name,
                "citation": item.url,
                "retrieved_at": evidence.SNAPSHOT_AT,
            }
        ]
        assert raw["pagination"]["count"] == 1
        assert REAL_QUOTE not in json.dumps(raw)


def test_citation_whitespace_is_normalized(real_corpus):
    whitespace_quote = "  " + " \n\t ".join(REAL_QUOTE.split()) + "  "
    raw = evidence.execute(
        "verify_citation",
        {"quote": whitespace_quote, "content_id": "public-mcp"},
        corpus=real_corpus,
    )
    assert raw["data"]["verified"] is True
    assert raw["data"]["section_id"] == "connect"


def test_altered_quote_is_unverified_and_never_echoed(real_corpus, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    canary = "zqcanarytoken"
    altered = REAL_QUOTE + " " + canary
    raw = evidence.execute(
        "verify_citation",
        {"quote": altered, "content_id": "public-mcp"},
        corpus=real_corpus,
    )
    _assert_result_contract("verify_citation", raw)
    _assert_unverified(raw)
    serialized = json.dumps(raw)
    assert altered not in serialized
    assert canary not in serialized
    assert caplog.records == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_unknown_canonical_url_is_unverified_without_network(real_corpus, monkeypatch):
    def deny_network(*args, **kwargs):
        raise AssertionError("network forbidden")

    monkeypatch.setattr(socket, "socket", deny_network)
    monkeypatch.setattr(urllib.request, "urlopen", deny_network)
    raw = evidence.execute(
        "verify_citation",
        {
            "quote": REAL_QUOTE,
            "url": "https://caskeycoding.com/not-a-real-published-slug-xyz",
        },
        corpus=real_corpus,
    )
    _assert_unverified(raw)


def test_unknown_content_id_is_unverified(real_corpus):
    raw = evidence.execute(
        "verify_citation",
        {"quote": REAL_QUOTE, "content_id": "not-a-real-content-id"},
        corpus=real_corpus,
    )
    _assert_unverified(raw)


def test_cross_section_quote_is_not_verified():
    item = _make_item(
        "cross-sections",
        "Section boundaries",
        [
            ("first", "First", "This section ends with omega finale."),
            ("second", "Second", "Alpha opening begins the next section."),
        ],
    )
    raw = evidence.execute(
        "verify_citation",
        {"quote": "omega finale. Alpha opening", "content_id": item.id},
        corpus=_corpus(item),
    )
    _assert_unverified(raw)


def test_whitespace_only_quote_is_unverified_with_static_limitation(real_corpus):
    raw = evidence.execute(
        "verify_citation",
        {"quote": "   ", "content_id": "public-mcp"},
        corpus=real_corpus,
    )
    _assert_result_contract("verify_citation", raw)
    _assert_unverified(raw)
    assert evidence.EMPTY_QUOTE_NOTE in raw["limitations"]


def test_noncanonical_corpus_url_is_never_verified():
    item = _make_item(
        "noncanonical-source",
        "Synthetic source",
        [("main", "Main", "Alpha beta exact quote")],
        url="https://example.test/not-canonical",
    )
    raw = evidence.execute(
        "verify_citation",
        {"quote": "Alpha beta exact quote", "content_id": item.id},
        corpus=_corpus(item),
    )
    _assert_unverified(raw)


@pytest.mark.parametrize(
    "payload",
    [
        {"quote": REAL_QUOTE},
        {
            "quote": REAL_QUOTE,
            "content_id": "public-mcp",
            "url": "https://caskeycoding.com/mcp",
        },
        {"quote": "", "content_id": "public-mcp"},
        {"quote": "x" * 501, "content_id": "public-mcp"},
        {"quote": REAL_QUOTE, "content_id": "public-mcp", "section_id": "connect"},
        {
            "quote": REAL_QUOTE,
            "url": "https://caskeycoding.com.evil.test/blog/public-mcp",
        },
        {"quote": REAL_QUOTE, "url": "http://caskeycoding.com/blog/x"},
        {"quote": REAL_QUOTE, "url": "https://caskeycoding.com/blog/a b"},
        {"quote": REAL_QUOTE, "content_id": "Invalid Uppercase"},
    ],
)
def test_invalid_citation_inputs_are_rejected(payload):
    with pytest.raises(ValidationError):
        evidence.CitationInput.model_validate(payload, strict=True)


@pytest.mark.parametrize(
    "payload",
    [
        {"question": ""},
        {"question": "x" * 201},
        {"question": "alpha", "limit": 0},
        {"question": "alpha", "limit": 6},
        {"question": "alpha", "limit": 1.0},
        {"question": "alpha", "limit": True},
        {"question": "alpha", "extra": "forbidden"},
    ],
)
def test_invalid_evidence_inputs_are_rejected(payload):
    with pytest.raises(ValidationError):
        evidence.EvidenceQueryInput.model_validate(payload, strict=True)


def test_result_model_invariants_reject_inconsistent_metadata():
    passage = {
        "content_id": "combined-evidence",
        "section_id": "combined-section",
        "section_title": "Combined evidence",
        "title": "General engineering notes",
        "url": "https://caskeycoding.com/blog/combined-evidence",
        "published_at": None,
        "passage": "Alpha and beta co-occur here.",
        "limitations": [],
    }
    with pytest.raises(ValidationError):
        evidence.EvidenceData.model_validate(
            {"found": False, "topic_match_count": 0, "passages": [passage]},
            strict=True,
        )
    with pytest.raises(ValidationError):
        evidence.CitationVerificationData.model_validate(
            {
                "verified": False,
                "content_id": "caller-supplied-id",
                "section_id": None,
                "url": None,
                "published_at": None,
                "title": None,
            },
            strict=True,
        )
    with pytest.raises(ValidationError):
        evidence.CitationVerificationData.model_validate(
            {
                "verified": True,
                "content_id": "public-mcp",
                "section_id": None,
                "url": "https://caskeycoding.com/mcp#public-mcp",
                "published_at": None,
                "title": "Using the public MCP catalog",
            },
            strict=True,
        )


def test_default_lazy_corpus_and_synthetic_calls_use_no_network_or_logging(
    monkeypatch, caplog, capsys
):
    caplog.set_level(logging.DEBUG)

    def deny_network(*args, **kwargs):
        raise AssertionError("network forbidden")

    monkeypatch.setattr(socket, "socket", deny_network)
    monkeypatch.setattr(urllib.request, "urlopen", deny_network)

    found = evidence.execute(
        "find_public_evidence", evidence.EXAMPLES["find_public_evidence"]
    )
    verified = evidence.execute("verify_citation", evidence.EXAMPLES["verify_citation"])
    missing = evidence.execute(
        "verify_citation",
        {"quote": REAL_QUOTE + " absent", "content_id": "public-mcp"},
    )
    synthetic = evidence.execute(
        "find_public_evidence",
        {"question": "alpha beta"},
        corpus=_corpus(_combined_item()),
    )
    assert found["status"] == "ok"
    assert verified["data"]["verified"] is True
    _assert_unverified(missing)
    assert synthetic["data"]["found"] is True
    assert caplog.records == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_unknown_tool_name_raises_invalid_request():
    with pytest.raises(InvalidRequest):
        evidence.execute("unknown-evidence-tool", {}, corpus=_corpus())


def test_verify_helper_rejects_invalid_locators():
    corpus = _corpus(_combined_item())
    for kwargs in (
        {},
        {
            "content_id": "combined-evidence",
            "url": "https://caskeycoding.com/blog/combined-evidence",
        },
        {"url": "https://caskeycoding.com.evil.test/blog/combined-evidence"},
    ):
        with pytest.raises(InvalidRequest):
            evidence.verify_quote_in_corpus(corpus, "Alpha", **kwargs)


def test_execute_normalizes_dicts_and_preserves_tool_version():
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "alpha beta", "limit": 1},
        "9.9.9-test",
        corpus=_corpus(_combined_item()),
    )
    assert raw["tool_version"] == "9.9.9-test"
    assert raw["data"]["found"] is True


def test_snapshot_fallbacks_for_lightweight_corpora():
    generated = "2026-02-03T04:05:06+00:00"
    from_snapshot = SimpleNamespace(
        bundle_snapshot_at=None,
        snapshot=SimpleNamespace(generated_at=generated),
    )
    assert evidence._corpus_snapshot_at(from_snapshot) == generated
    empty = SimpleNamespace(items={}, bundle_snapshot_at=None)
    assert evidence._corpus_snapshot_at(empty) == evidence.SNAPSHOT_AT
    raw = evidence.execute(
        "find_public_evidence",
        {"question": "the and of"},
        corpus=empty,
    )
    assert raw["snapshot_at"] == evidence.SNAPSHOT_AT
    assert raw["coverage"]["artifact_count"] == 0
