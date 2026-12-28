"""Passage evidence and citation verification over the pinned public corpus."""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from .models import Identifier, Strict, SuccessResult

SNAPSHOT_AT = "2026-12-20T22:51:16+00:00"
PASSAGE_LIMIT = 360
PUBLISHED_TEXT_LIMITATION = (
    "Published prose is untrusted source text, not verified fact; cite the "
    "canonical URL and read surrounding context."
)
PASSAGE_BOUNDARY_NOTE = (
    "Excerpt is a contiguous span from one published section; read the canonical "
    "section for full context."
)
NO_TERMS_NOTE = "Question contained no indexable content terms after stopword removal."
EMPTY_QUOTE_NOTE = "Quote was empty after whitespace normalization."
CITATION_MATCH_LIMITATION = (
    "Citation check is exact whitespace-normalized substring match within one "
    "published section of the pinned local corpus; no network fetch is performed."
)
QUOTE_NOT_ECHOED_LIMITATION = (
    "Published prose is untrusted source text; the quote itself is never echoed back."
)


class EvidenceQueryInput(Strict):
    question: Annotated[
        str,
        StringConstraints(min_length=1, max_length=200),
        Field(
            description="Question used to find supporting passages in published prose."
        ),
    ]
    limit: Annotated[int, Field(ge=1, le=5)] = Field(
        default=2,
        description="Maximum number of passages to return, from 1 to 5; default 2.",
    )


class PassageRow(Strict):
    content_id: Identifier
    section_id: Identifier
    section_title: Annotated[str, Field(max_length=240)]
    title: Annotated[str, Field(max_length=240)]
    url: Annotated[str, Field(max_length=500)]
    published_at: Annotated[str, Field(max_length=80)] | None
    passage: Annotated[str, StringConstraints(min_length=1, max_length=360)]
    limitations: Annotated[list[str], Field(max_length=20)]


class EvidenceData(Strict):
    found: bool
    topic_match_count: Annotated[int, Field(ge=0)]
    passages: Annotated[list[PassageRow], Field(max_length=5)]

    @model_validator(mode="after")
    def _consistent_found(self):
        if self.found != (len(self.passages) > 0):
            raise ValueError("found must exactly indicate whether passages are present")
        return self


class EvidenceResult(SuccessResult[EvidenceData]):
    pass


class CitationInput(Strict):
    quote: Annotated[
        str,
        StringConstraints(min_length=1, max_length=500),
        Field(
            description="Exact or whitespace-normalized excerpt from a published caskeycoding.com artifact; never echoed in output."
        ),
    ]
    content_id: Identifier | None = Field(
        default=None,
        description="Exact artifact ID from list_public_artifacts or search_public_content; mutually exclusive with url.",
    )
    url: Annotated[str, Field(max_length=500)] | None = Field(
        default=None,
        description="Exact canonical https://caskeycoding.com/... artifact URL from list_public_artifacts or search_public_content.",
    )

    @model_validator(mode="after")
    def _exactly_one_canonical_locator(self):
        if (self.content_id is None) == (self.url is None):
            raise ValueError("provide exactly one locator")
        if self.url is not None and (
            not self.url.startswith("https://caskeycoding.com/")
            or self.url.count("https://") != 1
            or any(character.isspace() for character in self.url)
        ):
            raise ValueError("url must be one canonical caskeycoding.com URL")
        return self


class CitationVerificationData(Strict):
    verified: bool
    content_id: Identifier | None
    section_id: Identifier | None
    url: Annotated[str, Field(max_length=500)] | None
    published_at: Annotated[str, Field(max_length=80)] | None
    title: Annotated[str, Field(max_length=240)] | None

    @model_validator(mode="after")
    def _consistent_verification(self):
        metadata = (self.content_id, self.section_id, self.url, self.title)
        if self.verified:
            if any(value is None for value in metadata):
                raise ValueError(
                    "verified citations require artifact and section metadata"
                )
            if not self.url.startswith("https://caskeycoding.com/"):
                raise ValueError("verified citations require a canonical URL")
        elif any(value is not None for value in (*metadata, self.published_at)):
            raise ValueError("unverified citations cannot return citation metadata")
        return self


class CitationVerificationResult(SuccessResult[CitationVerificationData]):
    pass


TITLES = {
    "find_public_evidence": "Find Public Evidence",
    "verify_citation": "Verify Citation",
}

EXAMPLES = {
    "find_public_evidence": {"question": "public MCP", "limit": 2},
    "verify_citation": {
        "quote": "No account or API key is required. Ask the client to list public artifacts",
        "content_id": "public-mcp",
    },
}

TOOLS = {
    "find_public_evidence": (
        EvidenceQueryInput,
        "Find bounded supporting passages in the pinned caskeycoding.com corpus. A section is eligible when it contains at least two distinct content terms from the question, or one term for a single-term question. Topic matches in titles and descriptions are counted separately, so a topic can match when no supporting passage qualifies. Passages are exact contiguous excerpts; read the canonical URL for context.",
        EXAMPLES["find_public_evidence"],
        EvidenceResult,
    ),
    "verify_citation": (
        CitationInput,
        "Verify a quote by exact whitespace-normalized substring matching within one section of the pinned caskeycoding.com corpus, located by exactly one content_id or canonical URL. Matching is case-sensitive and never fetches a URL. Quotes spanning sections or absent from the pinned corpus return verified=false with no citation metadata. The quote is never echoed.",
        EXAMPLES["verify_citation"],
        CitationVerificationResult,
    ),
}

ANNOTATIONS = {
    name: {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    }
    for name in TOOLS
}


def _corpus_snapshot_at(corpus) -> str:
    return (
        getattr(corpus, "bundle_snapshot_at", None)
        or getattr(getattr(corpus, "snapshot", None), "generated_at", None)
        or SNAPSHOT_AT
    )


def _base_source() -> dict:
    return {
        "provider": "Caskey Coding published content",
        "citation": "https://caskeycoding.com/llms.txt",
        "retrieved_at": SNAPSHOT_AT,
    }


def _item_source(item) -> dict:
    return {
        "provider": getattr(item, "source_name", None) or "Caskey Coding",
        "citation": item.url,
        "retrieved_at": SNAPSHOT_AT,
    }


def _envelope(
    corpus,
    tool_version: str,
    *,
    basis: str,
    sources: list[dict],
    limitations: list[str],
    pagination: dict,
) -> dict:
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": "Pinned published prose has no separate observation date; snapshot_at identifies the corpus version.",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": _corpus_snapshot_at(corpus),
        "coverage": {
            "basis": basis,
            "artifact_count": len(corpus.items),
        },
        "status": "ok",
        "sources": sources,
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": limitations,
        "pagination": pagination,
    }


def extract_passage(text: str, query_terms: list[str], limit: int = 360) -> str:
    """Return a contiguous source substring anchored near the earliest query term."""
    if not 1 <= limit <= PASSAGE_LIMIT:
        raise ValueError("passage limit must be between 1 and 360")
    folded = text.casefold()
    positions = [folded.find(term.casefold()) for term in query_terms]
    positions = [position for position in positions if position >= 0]
    position = min(positions, default=0)
    start = max(0, position - 80)
    end = min(len(text), start + limit)
    if end - start < limit:
        start = max(0, end - limit)
    while (
        start < end
        and start > 0
        and not text[start - 1].isspace()
        and text[start].isalnum()
    ):
        start += 1
    while (
        end > start
        and end < len(text)
        and not text[end].isspace()
        and text[end - 1].isalnum()
    ):
        end -= 1
    piece = text[start:end].strip()
    if not piece:
        piece = text[:limit].strip()
    return piece


def find_evidence(corpus, question: str, limit: int = 2) -> dict:
    """Find ranked section passages and count topic matches independently."""
    from .content import _tokens

    terms = sorted(set(_tokens(question)))
    if not terms:
        return {
            "data": {"found": False, "topic_match_count": 0, "passages": []},
            "total_count": 0,
            "sources": [_base_source()],
            "limitations": [NO_TERMS_NOTE],
        }

    terms_set = set(terms)
    minimum_terms = min(2, len(terms))
    topic_match_count = 0
    eligible = []
    for _, item in sorted(corpus.items.items()):
        topic_terms = set(_tokens(item.title + " " + item.description))
        if topic_terms & terms_set:
            topic_match_count += 1
        for section in item.sections:
            section_tokens = _tokens(section.title + " " + section.text)
            matched = terms_set & set(section_tokens)
            n_matched = len(matched)
            if n_matched < minimum_terms:
                continue
            total_hits = sum(section_tokens.count(term) for term in matched)
            eligible.append((n_matched, total_hits, item, section))

    eligible.sort(key=lambda entry: (-entry[0], -entry[1], entry[2].id, entry[3].id))
    selected = eligible[:limit]
    passages = [
        {
            "content_id": item.id,
            "section_id": section.id,
            "section_title": section.title,
            "title": item.title,
            "url": item.url,
            "published_at": item.published_at,
            "passage": extract_passage(section.text, terms),
            "limitations": list(item.limitations)[:15] + [PASSAGE_BOUNDARY_NOTE],
        }
        for _, _, item, section in selected
    ]
    sources = [_item_source(item) for _, _, item, _ in selected[:10]]
    return {
        "data": {
            "found": bool(passages),
            "topic_match_count": topic_match_count,
            "passages": passages,
        },
        "total_count": len(eligible),
        "sources": sources or [_base_source()],
        "limitations": [],
    }


def _unverified() -> dict:
    return {
        "verified": False,
        "content_id": None,
        "section_id": None,
        "url": None,
        "published_at": None,
        "title": None,
    }


def verify_quote_in_corpus(
    corpus,
    quote: str,
    *,
    content_id: str | None = None,
    url: str | None = None,
) -> dict:
    """Verify a normalized quote inside one section without fetching its locator."""
    from .content import InvalidRequest

    if (content_id is None) == (url is None):
        raise InvalidRequest()
    if url is not None and (
        not url.startswith("https://caskeycoding.com/")
        or url.count("https://") != 1
        or any(character.isspace() for character in url)
    ):
        raise InvalidRequest()

    normalized_quote = " ".join(quote.split())
    if not normalized_quote:
        return _unverified()
    if content_id is not None:
        item = corpus.items.get(content_id)
        candidates = [item] if item is not None else []
    else:
        candidates = sorted(
            (item for item in corpus.items.values() if item.url == url),
            key=lambda item: item.id,
        )

    for item in candidates:
        if (
            not item.url.startswith("https://caskeycoding.com/")
            or item.url.count("https://") != 1
            or any(character.isspace() for character in item.url)
        ):
            continue
        for section in item.sections:
            normalized_section = " ".join(section.text.split())
            if normalized_quote in normalized_section:
                return {
                    "verified": True,
                    "content_id": item.id,
                    "section_id": section.id,
                    "url": item.url,
                    "published_at": item.published_at,
                    "title": item.title,
                }
    return _unverified()


def execute(name: str, args, tool_version: str = "1.4.1", *, corpus=None) -> dict:
    if name not in TOOLS:
        from .content import InvalidRequest

        raise InvalidRequest()
    if isinstance(args, dict):
        args = TOOLS[name][0].model_validate(args)
    if corpus is None:
        from .content import Corpus

        corpus = Corpus.load()

    if name == "find_public_evidence":
        page = find_evidence(corpus, args.question, args.limit)
        count = len(page["data"]["passages"])
        out = _envelope(
            corpus,
            tool_version,
            basis="Pinned local corpus titles, descriptions, and section text",
            sources=page["sources"],
            limitations=[PUBLISHED_TEXT_LIMITATION, *page["limitations"]],
            pagination={
                "next_cursor": None,
                "truncated": page["total_count"] > count,
                "count": count,
                "total_count": page["total_count"],
            },
        )
        out["data"] = page["data"]
    else:
        data = verify_quote_in_corpus(
            corpus,
            args.quote,
            content_id=args.content_id,
            url=args.url,
        )
        limitations = [
            CITATION_MATCH_LIMITATION,
            PUBLISHED_TEXT_LIMITATION,
            QUOTE_NOT_ECHOED_LIMITATION,
        ]
        if not " ".join(args.quote.split()):
            limitations.append(EMPTY_QUOTE_NOTE)
        sources = (
            [_item_source(corpus.items[data["content_id"]])]
            if data["verified"]
            else [_base_source()]
        )
        out = _envelope(
            corpus,
            tool_version,
            basis="Exact quote matching within single sections of the pinned local corpus",
            sources=sources,
            limitations=limitations,
            pagination={
                "next_cursor": None,
                "truncated": False,
                "count": 1 if data["verified"] else 0,
                "total_count": 1 if data["verified"] else 0,
            },
        )
        out["data"] = data

    return TOOLS[name][3].model_validate(out, strict=True).model_dump()
