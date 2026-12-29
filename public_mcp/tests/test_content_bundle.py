import base64
import copy
import json
import re
import unittest
from datetime import UTC, datetime
from pathlib import Path

import pytest

import public_mcp.content as content_module
from public_mcp import public_labs, registry
from public_mcp.content import Corpus, InvalidRequest
from public_mcp.models import Content, Dataset, Listing, Methodology, Search


DATA_ROOT = Path(__file__).parents[1] / "data"
SNAPSHOT_AT = "2026-12-13T21:26:37Z"
EXPLICIT_SELECTION_WORDING = re.compile(
    r"explicit(ly)?\s+(release\s+)?select", re.IGNORECASE
)
INLINE_BUNDLE = {
    "schema_version": 2,
    "snapshot_at": SNAPSHOT_AT,
    "artifacts": [
        {
            "id": "bundle-post-one",
            "title": "First served bundle post",
            "url": "https://caskeycoding.com/blog/bundle-post-one",
            "published_at": "2026-12-01T12:00:00Z",
            "published_at_reason": None,
            "kind": "article",
            "description": "The first served bundle selection.",
            "author": "Eric Caskey",
            "source_name": "Caskey Coding",
            "license": "All rights reserved.",
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": "A served bundle line<br/>with x < y.",
                }
            ],
            "dataset": None,
            "limitations": [],
        },
        {
            "id": "bundle-post-two",
            "title": "Second served bundle post",
            "url": "https://caskeycoding.com/blog/bundle-post-two",
            "published_at": "2026-12-02T12:00:00Z",
            "published_at_reason": None,
            "kind": "article",
            "description": "The second served bundle selection.",
            "author": "Eric Caskey",
            "source_name": "Caskey Coding",
            "license": "All rights reserved.",
            "sections": [
                {
                    "id": "details",
                    "title": "Details",
                    "text": "More served bundle text.",
                }
            ],
            "dataset": None,
            "limitations": [],
        },
        {
            "id": "case-study-served-example",
            "title": "Served bundle case study",
            "url": "https://caskeycoding.com/case-studies/served-example",
            "published_at": "2026-12-03T12:00:00Z",
            "published_at_reason": None,
            "kind": "article",
            "description": "A case study in the served bundle.",
            "author": "Eric Caskey",
            "source_name": "Caskey Coding",
            "license": "All rights reserved.",
            "sections": [
                {
                    "id": "outcome",
                    "title": "Outcome",
                    "text": "The served bundle case study outcome.",
                }
            ],
            "dataset": None,
            "limitations": [],
        },
    ],
}


def _real_inputs():
    document = json.loads(
        (DATA_ROOT / "public_content.json").read_text(encoding="utf-8")
    )
    approved_ids = json.loads(
        (DATA_ROOT / "approved_ids.json").read_text(encoding="utf-8")
    )
    return document, approved_ids


def _inline_corpus():
    document, approved_ids = _real_inputs()
    return Corpus(document, approved_ids, copy.deepcopy(INLINE_BUNDLE))


def _assert_explicit_selection_wording_absent(value):
    assert EXPLICIT_SELECTION_WORDING.search(json.dumps(value)) is None


def _ranking_corpus():
    document, approved_ids = _real_inputs()
    bundle = _bundle_with_posts(2)
    body_text = " ".join(
        ["ordinary"] * 80 + ["zephyrine", "widget"] + ["ordinary"] * 80
    )
    title_match_text = " ".join(["ordinary"] * 162)
    bundle["artifacts"][0].update(
        {
            "id": "aaa-body-only",
            "title": "Body only ranking fixture",
            "url": "https://caskeycoding.com/blog/aaa-body-only",
            "description": "Ranking fixture description.",
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": body_text,
                }
            ],
        }
    )
    bundle["artifacts"][1].update(
        {
            "id": "zzz-title-match",
            "title": "Zephyrine",
            "url": "https://caskeycoding.com/blog/zzz-title-match",
            "description": "Ranking fixture description.",
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": title_match_text,
                }
            ],
        }
    )
    return Corpus(document, approved_ids, bundle)


def _description_weighting_corpus():
    document, approved_ids = _real_inputs()
    bundle = _bundle_with_posts(2)
    bundle["artifacts"][0].update(
        {
            "id": "aaa-text-only",
            "title": "Ranking fixture first",
            "url": "https://caskeycoding.com/blog/aaa-text-only",
            "description": "Ranking fixture description.",
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": " ".join(["ordinary"] * 20 + ["quorvex"]),
                }
            ],
        }
    )
    bundle["artifacts"][1].update(
        {
            "id": "zzz-description-only",
            "title": "Ranking fixture second",
            "url": "https://caskeycoding.com/blog/zzz-description-only",
            "description": " ".join(["ordinary"] * 15 + ["quorvex"]),
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": "Ranking fixture body text.",
                }
            ],
        }
    )
    return Corpus(document, approved_ids, bundle)


def _title_weighting_corpus():
    document, approved_ids = _real_inputs()
    bundle = _bundle_with_posts(2)
    bundle["artifacts"][0].update(
        {
            "id": "aaa-description-only",
            "title": "Ranking fixture first",
            "url": "https://caskeycoding.com/blog/aaa-description-only",
            "description": " ".join(["ordinary"] * 15 + ["quorvex"]),
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": "Ranking fixture body text.",
                }
            ],
        }
    )
    bundle["artifacts"][1].update(
        {
            "id": "zzz-title-only",
            "title": " ".join(["ordinary"] * 15 + ["quorvex"]),
            "url": "https://caskeycoding.com/blog/zzz-title-only",
            "description": "Ranking fixture description.",
            "sections": [
                {
                    "id": "introduction",
                    "title": "Introduction",
                    "text": "Ranking fixture body text.",
                }
            ],
        }
    )
    return Corpus(document, approved_ids, bundle)


def _bundle_with_posts(count):
    artifacts = []
    for index in range(count):
        identifier = f"generated-post-{index}"
        artifacts.append(
            {
                "id": identifier,
                "title": f"Generated post {index}",
                "url": f"https://caskeycoding.com/blog/{identifier}",
                "published_at": "2026-12-01T12:00:00Z",
                "published_at_reason": None,
                "kind": "article",
                "description": "Generated post description.",
                "author": "Eric Caskey",
                "source_name": "Caskey Coding",
                "license": "All rights reserved.",
                "sections": [
                    {
                        "id": "introduction",
                        "title": "Introduction",
                        "text": "Generated post body.",
                    }
                ],
                "dataset": None,
                "limitations": [],
            }
        )
    return {
        "schema_version": 2,
        "snapshot_at": SNAPSHOT_AT,
        "artifacts": artifacts,
    }


class ContentBundleTests(unittest.TestCase):
    def test_loads_lists_and_gets_bundle_content(self):
        _, approved_ids = _real_inputs()
        corpus = _inline_corpus()
        bundle_ids = [item["id"] for item in INLINE_BUNDLE["artifacts"]]

        listing = corpus.execute("list_public_artifacts", Listing(limit=50))
        lab_ids = [f"lab-{row['lab_id']}" for row in public_labs._LABS]
        self.assertEqual(
            [row["id"] for row in listing["data"]],
            approved_ids + bundle_ids + lab_ids,
        )

        content = corpus.execute(
            "get_public_content", Content(content_id="bundle-post-one")
        )
        self.assertEqual(
            content["data"]["url"], "https://caskeycoding.com/blog/bundle-post-one"
        )
        self.assertEqual(
            content["data"]["sections"],
            [
                {
                    **INLINE_BUNDLE["artifacts"][0]["sections"][0],
                    "mode": "published_text",
                }
            ],
        )

    def test_no_served_field_says_explicitly_selected(self):
        corpus = Corpus.load()
        results = []

        cursor = None
        while True:
            result = corpus.execute(
                "list_public_artifacts", Listing(limit=50, cursor=cursor)
            )
            results.append(("list_public_artifacts", result))
            cursor = result["pagination"]["next_cursor"]
            if cursor is None:
                break

        for query in ("methodology", "published", "finance"):
            cursor = None
            while True:
                result = corpus.execute(
                    "search_public_content",
                    Search(query=query, limit=50, cursor=cursor),
                )
                results.append((f"search_public_content: {query}", result))
                cursor = result["pagination"]["next_cursor"]
                if cursor is None:
                    break

        for identifier, item in corpus.items.items():
            results.append(
                (
                    f"get_public_content: {identifier}",
                    corpus.execute(
                        "get_public_content", Content(content_id=identifier)
                    ),
                )
            )
            if item.kind == "dataset":
                results.append(
                    (
                        f"get_dataset_info: {identifier}",
                        corpus.execute(
                            "get_dataset_info", Dataset(dataset_id=identifier)
                        ),
                    )
                )
            elif item.kind == "methodology":
                results.append(
                    (
                        f"get_methodology: {identifier}",
                        corpus.execute(
                            "get_methodology", Methodology(methodology_id=identifier)
                        ),
                    )
                )

        for label, result in results:
            with self.subTest(result=label):
                _assert_explicit_selection_wording_absent(result)
        for name, entry in registry.REGISTRY.items():
            with self.subTest(registry=name):
                _assert_explicit_selection_wording_absent(entry[1])

    def test_handwritten_less_than_still_raises(self):
        document, approved_ids = _real_inputs()
        document["artifacts"][0]["sections"][0]["text"] += " x < y"
        with self.assertRaises(ValueError):
            Corpus(document, approved_ids)

    def test_invalid_bundles_fail_closed(self):
        document, approved_ids = _real_inputs()
        cases = [
            ("wrong schema version", ("schema_version",), 1),
            (
                "URL on another host",
                ("artifacts", 0, "url"),
                "https://example.com/blog/bundle-post-one",
            ),
            (
                "URL path does not match id",
                ("artifacts", 0, "url"),
                "https://caskeycoding.com/blog/a-different-post",
            ),
            (
                "case study URL mismatch",
                ("artifacts", 2, "url"),
                "https://caskeycoding.com/blog/case-study-served-example",
            ),
            (
                "duplicate handwritten id",
                ("artifacts", 0, "id"),
                approved_ids[0],
            ),
            ("zero sections", ("artifacts", 0, "sections"), []),
            (
                "naive publication timestamp",
                ("artifacts", 0, "published_at"),
                "2026-12-01T12:00:00",
            ),
        ]
        for name, path, value in cases:
            with self.subTest(name=name):
                bundle = copy.deepcopy(INLINE_BUNDLE)
                target = bundle
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                if name == "duplicate handwritten id":
                    target["url"] = f"https://caskeycoding.com/blog/{approved_ids[0]}"
                with self.assertRaises(ValueError):
                    Corpus(document, approved_ids, bundle)

    def test_freshness_boundary_and_handwritten_envelope(self):
        corpus = _inline_corpus()
        at_boundary = datetime(2027, 1, 12, 21, 26, 37, tzinfo=UTC)
        after_boundary = datetime(2027, 1, 12, 21, 26, 38, tzinfo=UTC)

        current = corpus.execute("list_public_artifacts", Listing(), now=at_boundary)
        self.assertEqual(current["status"], "ok")

        stale = corpus.execute("list_public_artifacts", Listing(), now=after_boundary)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(
            stale["limitations"],
            [
                "Published text from caskeycoding.com as of the bundle snapshot; not a live feed. Held provider values are unavailable.",
                "Posts published after 2026-12-13 are not in this bundle.",
            ],
        )

        handwritten = corpus.execute(
            "get_public_content",
            Content(content_id="public-mcp"),
            now=after_boundary,
        )
        self.assertEqual(handwritten["status"], "ok")
        self.assertEqual(
            handwritten["coverage"]["basis"],
            "every published post and case study on caskeycoding.com at the "
            "bundle snapshot, selected owner text, and public interactive labs",
        )

    def test_search_sources_only_contain_the_page_rows(self):
        corpus = _inline_corpus()
        first = corpus.execute(
            "search_public_content", Search(query="served bundle", limit=1)
        )
        self.assertEqual(len(first["data"]), 1)
        self.assertEqual(
            [source["citation"] for source in first["sources"]],
            [first["data"][0]["url"]],
        )

        second = corpus.execute(
            "search_public_content",
            Search(
                query="served bundle",
                limit=1,
                cursor=first["pagination"]["next_cursor"],
            ),
        )
        self.assertEqual(len(second["data"]), 1)
        self.assertEqual(
            [source["citation"] for source in second["sources"]],
            [second["data"][0]["url"]],
        )

    def test_valid_offset_edits_are_rejected_in_all_content_modes(self):
        corpus = _inline_corpus()

        def edited(cursor):
            payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            payload["offset"] = 2
            return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

        listing = corpus.execute("list_public_artifacts", Listing(limit=1))
        search = corpus.execute(
            "search_public_content", Search(query="served bundle", limit=1)
        )
        content = corpus.execute(
            "get_public_content", Content(content_id="public-mcp", limit=1)
        )
        for name, args in (
            (
                "list_public_artifacts",
                Listing(limit=1, cursor=edited(listing["pagination"]["next_cursor"])),
            ),
            (
                "search_public_content",
                Search(
                    query="served bundle",
                    limit=1,
                    cursor=edited(search["pagination"]["next_cursor"]),
                ),
            ),
            (
                "get_public_content",
                Content(
                    content_id="public-mcp",
                    limit=1,
                    cursor=edited(content["pagination"]["next_cursor"]),
                ),
            ),
        ):
            with self.assertRaises(InvalidRequest, msg=name):
                corpus.execute(name, args)

    def test_title_match_outranks_body_match(self):
        corpus = _ranking_corpus()

        self.assertEqual(
            corpus.rank("zephyrine")[:2], ["zzz-title-match", "aaa-body-only"]
        )

    def test_plural_query_matches_singular_text(self):
        corpus = _ranking_corpus()

        self.assertIn("aaa-body-only", corpus.rank("widgets"))

    def test_artifact_cap_allows_exactly_500(self):
        document, approved_ids = _real_inputs()

        corpus = Corpus(
            document,
            approved_ids,
            _bundle_with_posts(500 - len(approved_ids)),
        )

        self.assertEqual(len(corpus.items), 500)

    def test_artifact_cap_rejects_501(self):
        document, approved_ids = _real_inputs()

        with self.assertRaisesRegex(ValueError, "artifact cap exceeded"):
            Corpus(
                document,
                approved_ids,
                _bundle_with_posts(501 - len(approved_ids)),
            )

    def test_real_files_and_corpus_cache(self):
        corpus = Corpus.load(cache=False)
        self.assertEqual(len(corpus.items), 6 + 102)
        self.assertEqual(len(corpus.bundle_ids), 102)
        self.assertIs(Corpus.load(), Corpus.load())

    def test_content_id_allows_82_characters(self):
        identifier = "a" * 82
        self.assertEqual(Content(content_id=identifier).content_id, identifier)


def test_description_weight_beats_text_and_equal_weights_reverse_order(monkeypatch):
    monkeypatch.setattr(content_module, "_labs_catalog_active", lambda: False)
    corpus = _description_weighting_corpus()
    assert corpus.rank("quorvex") == ["zzz-description-only", "aaa-text-only"]

    monkeypatch.setattr(content_module, "_FIELD_WEIGHTS", (1.0, 1.0, 1.0, 1.0))
    equal_weights_corpus = _description_weighting_corpus()
    assert equal_weights_corpus.rank("quorvex") == [
        "aaa-text-only",
        "zzz-description-only",
    ]


def test_committed_bundle_artifacts_all_carry_finance_statement():
    bundle = json.loads((DATA_ROOT / "content-bundle.json").read_text(encoding="utf-8"))

    assert bundle["artifacts"]
    assert all(
        "Finance content is educational engineering, not investment advice."
        in item["limitations"]
        for item in bundle["artifacts"]
    )


def test_title_weight_beats_description_and_swap_reverses_order(monkeypatch):
    monkeypatch.setattr(content_module, "_labs_catalog_active", lambda: False)
    corpus = _title_weighting_corpus()
    assert corpus.rank("quorvex") == ["zzz-title-only", "aaa-description-only"]

    monkeypatch.setattr(content_module, "_FIELD_WEIGHTS", (2.0, 3.0, 1.5, 1.0))
    swapped_weights_corpus = _title_weighting_corpus()
    assert swapped_weights_corpus.rank("quorvex") == [
        "aaa-description-only",
        "zzz-title-only",
    ]


def test_methodology_selection_title_and_revert_mutation(tmp_path, monkeypatch):
    corpus = Corpus.load(cache=False)
    result = corpus.execute(
        "get_public_content", Content(content_id="public-mcp-methodology")
    )
    selection = next(
        section
        for section in result["data"]["sections"]
        if section["id"] == "selection"
    )
    assert selection["title"] == "How the catalog is built"

    for filename in (
        "public_content.json",
        "approved_ids.json",
        "content-bundle.json",
        "content-index.json",
    ):
        (tmp_path / filename).write_bytes((DATA_ROOT / filename).read_bytes())
    document_path = tmp_path / "public_content.json"
    document = json.loads(document_path.read_text(encoding="utf-8"))
    methodology = next(
        item for item in document["artifacts"] if item["id"] == "public-mcp-methodology"
    )
    methodology["sections"][0]["title"] = "Explicit release selection"
    document_path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(content_module, "DATA_ROOT", tmp_path)

    reverted = Corpus.load(cache=False).execute(
        "get_public_content", Content(content_id="public-mcp-methodology")
    )
    reverted_selection = next(
        section
        for section in reverted["data"]["sections"]
        if section["id"] == "selection"
    )
    assert reverted_selection["title"] == "Explicit release selection"
    with pytest.raises(AssertionError):
        _assert_explicit_selection_wording_absent(reverted)


if __name__ == "__main__":
    unittest.main()
