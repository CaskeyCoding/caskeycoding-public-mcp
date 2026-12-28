import copy
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import public_mcp.bundle as bundle_module
import public_mcp.content as content_module
from public_mcp import build as build_module
from public_mcp.content import Corpus
from public_mcp.models import Search
from public_mcp.tests.test_content_bundle import _bundle_with_posts
from public_mcp.tests.test_search_guard import QUESTIONS


DATA_ROOT = Path(__file__).parents[1] / "data"


def _real_inputs():
    bundle_bytes = (DATA_ROOT / "content-bundle.json").read_bytes()
    return (
        json.loads((DATA_ROOT / "public_content.json").read_text(encoding="utf-8")),
        json.loads((DATA_ROOT / "approved_ids.json").read_text(encoding="utf-8")),
        json.loads(bundle_bytes),
        hashlib.sha256(bundle_bytes).hexdigest(),
    )


def _serialized_stats(stats):
    return [[dict(counts), length] for counts, length in stats]


def _index_from_corpus(corpus, bundle_sha256):
    return {
        "schema_version": 1,
        "bundle_sha256": bundle_sha256,
        "tokenizer": "public_mcp.content._tokens",
        "artifacts": {
            identifier: _serialized_stats(corpus._field_stats[identifier])
            for identifier in corpus.bundle_ids
        },
    }


@pytest.fixture(scope="module")
def runtime_corpus():
    document, selected_ids, bundle, _ = _real_inputs()
    return Corpus(document, selected_ids, bundle)


@pytest.fixture(scope="module")
def prebuilt_corpus():
    return Corpus.load(cache=False)


@pytest.fixture(scope="module")
def valid_index(runtime_corpus):
    return _index_from_corpus(runtime_corpus, _real_inputs()[3])


def test_prebuilt_and_runtime_search_statistics_are_identical(
    prebuilt_corpus, runtime_corpus
):
    assert prebuilt_corpus._field_stats == runtime_corpus._field_stats
    assert prebuilt_corpus._average_lengths == runtime_corpus._average_lengths
    assert prebuilt_corpus._idf == runtime_corpus._idf


def test_prebuilt_and_runtime_ranking_are_identical(prebuilt_corpus, runtime_corpus):
    queries = [question for question, _ in QUESTIONS]
    queries.extend(
        text
        for item in runtime_corpus.items.values()
        for text in (item.title, item.description)
    )

    for query in queries:
        assert prebuilt_corpus.rank(query) == runtime_corpus.rank(query), query


def test_prebuilt_and_runtime_search_execute_are_identical(
    prebuilt_corpus, runtime_corpus
):
    now = datetime(2026, 12, 13, 12, tzinfo=UTC)
    for question, _ in QUESTIONS:
        args = Search(query=question, limit=7)
        prebuilt = prebuilt_corpus.execute("search_public_content", args, now=now)
        runtime = runtime_corpus.execute("search_public_content", args, now=now)
        prebuilt.pop("retrieved_at")
        runtime.pop("retrieved_at")
        assert prebuilt == runtime, question


def _wrong_bundle_hash(index):
    index["bundle_sha256"] = "0" * 64


def _missing_artifact(index):
    index["artifacts"].pop(next(iter(index["artifacts"])))


def _extra_artifact(index):
    entry = copy.deepcopy(next(iter(index["artifacts"].values())))
    index["artifacts"]["extra-id"] = entry


def _three_fields(index):
    next(iter(index["artifacts"].values())).pop()


def _five_fields(index):
    entry = next(iter(index["artifacts"].values()))
    entry.append(copy.deepcopy(entry[0]))


def _zero_count(index):
    counts = next(iter(index["artifacts"].values()))[0][0]
    counts[next(iter(counts))] = 0


def _non_int_count(index):
    counts = next(iter(index["artifacts"].values()))[0][0]
    counts[next(iter(counts))] = "1"


def _wrong_length(index):
    entry = next(iter(index["artifacts"].values()))[0]
    entry[1] += 1


def _wrong_schema_version(index):
    index["schema_version"] = 2


@pytest.mark.parametrize(
    "mutation",
    [
        _wrong_bundle_hash,
        _missing_artifact,
        _extra_artifact,
        _three_fields,
        _five_fields,
        _zero_count,
        _non_int_count,
        _wrong_length,
        _wrong_schema_version,
    ],
    ids=lambda mutation: mutation.__name__,
)
def test_malformed_index_fails_closed(valid_index, mutation):
    document, selected_ids, bundle, bundle_sha256 = _real_inputs()
    index = copy.deepcopy(valid_index)
    mutation(index)

    with pytest.raises(ValueError):
        Corpus(
            document,
            selected_ids,
            bundle,
            index=index,
            bundle_sha256=bundle_sha256,
        )


def test_index_without_bundle_hash_fails_closed(valid_index):
    document, selected_ids, bundle, _ = _real_inputs()

    with pytest.raises(ValueError):
        Corpus(document, selected_ids, bundle, index=valid_index)


def test_bundle_hash_without_index_fails_closed():
    document, selected_ids, bundle, bundle_sha256 = _real_inputs()

    with pytest.raises(ValueError):
        Corpus(document, selected_ids, bundle, bundle_sha256=bundle_sha256)


def test_load_without_index_fails_closed(tmp_path, monkeypatch):
    for filename in (
        "public_content.json",
        "approved_ids.json",
        "content-bundle.json",
    ):
        (tmp_path / filename).write_bytes((DATA_ROOT / filename).read_bytes())
    monkeypatch.setattr(content_module, "DATA_ROOT", tmp_path, raising=False)

    with pytest.raises(ValueError):
        Corpus.load(cache=False)


def test_artifact_cap_fails_closed_with_index_present():
    document, selected_ids, _, _ = _real_inputs()
    bundle = _bundle_with_posts(501 - len(selected_ids))
    one_item_bundle = _bundle_with_posts(1)
    one_item_corpus = Corpus(document, selected_ids, one_item_bundle)
    stats = _serialized_stats(one_item_corpus._field_stats["generated-post-0"])
    bundle_sha256 = "0" * 64
    index = {
        "schema_version": 1,
        "bundle_sha256": bundle_sha256,
        "tokenizer": "public_mcp.content._tokens",
        "artifacts": {item["id"]: copy.deepcopy(stats) for item in bundle["artifacts"]},
    }

    with pytest.raises(ValueError, match="artifact cap exceeded"):
        Corpus(
            document,
            selected_ids,
            bundle,
            index=index,
            bundle_sha256=bundle_sha256,
        )


def test_build_data_files_include_content_index():
    assert "content-index.json" in build_module.DATA_FILES


def test_build_rejects_mismatched_content_index(tmp_path, monkeypatch):
    monkeypatch.setattr(
        Corpus,
        "load",
        classmethod(
            lambda cls: SimpleNamespace(
                items={"approved": object()}, bundle_ids={"bundle"}
            )
        ),
    )
    monkeypatch.setattr(bundle_module, "build_index", lambda raw: {"mismatch": True})

    def unexpected_packaging(*args, **kwargs):
        raise AssertionError("packaging continued with a mismatched index")

    monkeypatch.setattr(build_module.subprocess, "run", unexpected_packaging)
    output = tmp_path / "output"

    with pytest.raises(ValueError, match="content index does not match the bundle"):
        build_module.build(tmp_path / "wheels", output)

    assert not output.exists()
