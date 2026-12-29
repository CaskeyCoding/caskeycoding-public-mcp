"""Public Lab discovery from a pinned, public-only caskeycoding.com manifest."""

import base64
import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .models import Identifier, Strict, SuccessResult

FETCHED_AT = "2026-12-28T03:50:02.903019+00:00"
SNAPSHOT_AT = FETCHED_AT
MANIFEST_SHA256 = "5fece258058e5e8aa1c1176ed8e56983f2725018efe491fc84e6b4dfa3a171fe"
LabKind = Literal["visualization", "demo", "game", "tool"]
LabStatus = Literal["production", "experiment", "in-progress", "on-the-record"]


class LabSearchInput(Strict):
    query: Annotated[
        str,
        StringConstraints(min_length=1, max_length=120),
        Field(
            description="Title search query, 1 to 120 characters. Exact, prefix, substring, then word matches are ranked in that order."
        ),
    ]
    limit: Annotated[int, Field(ge=1, le=25)] = Field(
        default=5,
        description="Maximum number of matching labs to return, 1 to 25 (default 5).",
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque cursor from pagination.next_cursor; reuse it only with the same query and limit.",
    )


class LabLookupInput(Strict):
    title: Annotated[
        str,
        StringConstraints(min_length=1, max_length=160),
        Field(
            description="Exact public Lab title from search_public_labs; matching ignores letter case and repeated whitespace."
        ),
    ]


class LabRow(Strict):
    lab_id: Identifier
    title: Annotated[str, Field(max_length=240)]
    url: Annotated[str, Field(max_length=500)]
    kind: LabKind
    status: LabStatus
    description: Annotated[str, Field(max_length=2000)]
    match_tier: Annotated[int, Field(ge=0, le=3)]


class LabSearchResult(SuccessResult[list[LabRow]]):
    pass


class LabLookupData(Strict):
    found: bool
    lab_id: Identifier | None
    title: Annotated[str, Field(max_length=240)] | None
    url: Annotated[str, Field(max_length=500)] | None
    kind: LabKind | None
    status: LabStatus | None
    description: Annotated[str, Field(max_length=2000)] | None

    @model_validator(mode="after")
    def found_matches_fields(self):
        fields = (
            self.lab_id,
            self.title,
            self.url,
            self.kind,
            self.status,
            self.description,
        )
        complete = all(value is not None for value in fields)
        present = any(value is not None for value in fields)
        if (self.found and not complete) or (not self.found and present):
            raise ValueError("found requires either every lab field or none")
        if self.found and not self.url.startswith("https://caskeycoding.com/lab/"):
            raise ValueError("found labs require a canonical Lab URL")
        return self


class LabLookupResult(SuccessResult[LabLookupData]):
    pass


TITLES = {
    "search_public_labs": "Search Public Labs",
    "get_public_lab": "Get Public Lab",
}
TOOLS = {
    "search_public_labs": (
        LabSearchInput,
        "Search public interactive Lab pages on caskeycoding.com by title. Results are ranked by exact title, prefix, substring, then significant-word match, with canonical URLs and digest-bound pagination that rejects changed offsets, filters, and limits. Use get_public_lab with a returned title for an exact lookup.",
        {"query": "Six Rounds"},
        LabSearchResult,
    ),
    "get_public_lab": (
        LabLookupInput,
        "Look up one public interactive Lab by its exact title, ignoring letter case and repeated whitespace. Returns found=false with no metadata when there is no exact match; use search_public_labs to discover titles and canonical URLs.",
        {"title": "Six Rounds"},
        LabLookupResult,
    ),
}
ANNOTATIONS = {
    name: {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    }
    for name in TITLES
}

_EMBEDDED_MANIFEST_ITEMS = [
    {
        "slug": "/lab/breadth",
        "title": "Breadth and Dispersion Board",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A board-level read of the whole universe: the percent of names above their "
        "50-day average, the raw advancer and decliner counts each day, and the "
        "cross-sectional dispersion of one-month returns. Counts are raw, never indexed; "
        "the 90-day data boundary is marked, not hidden.",
    },
    {
        "slug": "/lab/bull-or-bear",
        "title": "Bull or Bear",
        "kind": "game",
        "status": "experiment",
        "access": "public",
        "description": "A real price chart, cut off mid-story. Did it go up or down next? Build a "
        "streak.",
    },
    {
        "slug": "/lab/causal-bisect",
        "title": "Counterfactual Blame & Causal Bisection",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Bisect failing execution DAGs in O(log N) counterfactual probes, expose "
        "conjunctive and preempted cuts, and compute exact coalition Shapley blame live "
        "in the browser.",
    },
    {
        "slug": "/lab/chat-with-this-post",
        "title": "Chat with a post",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Ask a blog post questions. It answers only from the text, and shows you where.",
    },
    {
        "slug": "/lab/ci-slice",
        "title": "Sound Impact-Cone Test Slicing",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Toggle files in a live repository DAG to compare changed-file heuristics, "
        "fixed-point impact-cone slicing (CS-1 to CS-3), and brute-force CI suites.",
    },
    {
        "slug": "/lab/coach",
        "title": "Coach me",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "The coach reads a fixed sample athlete’s training and recovery, then explains a "
        "recommendation.",
    },
    {
        "slug": "/lab/correlation-regime",
        "title": "Correlation Regime Dynamics",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A rolling correlation matrix as a 3D field of bars. Scrub or play the "
        "calm-to-crisis shift and watch diversification collapse.",
    },
    {
        "slug": "/lab/drawdown-topology",
        "title": "Drawdown Topology",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A fan of Monte Carlo equity and drawdown paths. Toggle Gaussian vs fat-tailed "
        "regimes and watch the tails thicken.",
    },
    {
        "slug": "/lab/entropy",
        "title": "Shannon Entropy Explorer",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Drag weights across discrete outcomes to inspect Shannon entropy, normalized "
        "entropy, perplexity, surprisal, cross-entropy, and KL divergence in bits or "
        "nats.",
    },
    {
        "slug": "/lab/equations",
        "title": "Equations Index",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Every equation implemented on this platform, entropy to Black-Scholes, typeset "
        "by math domain and linked to the page or engine where it lives.",
    },
    {
        "slug": "/lab/factor-monitor",
        "title": "Factor History Monitor",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "Per-factor forward-return quintile spread and rank information coefficient over "
        "time, each with an indicative bootstrap band and a printed sample count. Ships "
        "dark until 60 resolved trading days exist, because an honest monitor refuses to "
        "draw a chart the sample cannot support.",
    },
    {
        "slug": "/lab/grade-portfolio",
        "title": "Grade a portfolio",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Get an AI review of a fixed sample portfolio, with model-generated grades and "
        "commentary.",
    },
    {
        "slug": "/lab/greeks-manifold",
        "title": "Option Greeks Manifold",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A long call's P&L as a 3D surface over spot price and time to expiry. Orbit it, "
        "and reshape it by any Greek.",
    },
    {
        "slug": "/lab/hyperproperties",
        "title": "Point Pins vs. Hyperproperties",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Drop 0D unit-test pins that pass green, then sweep monotonicity, subset "
        "dominance, float permutation symmetry, and mutant-killing adequacy live in the "
        "browser.",
    },
    {
        "slug": "/lab/insiders-vs-crowd",
        "title": "Insiders vs. the Crowd",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "Open-market insider purchases (SEC Form 4) against Reddit chatter for 550+ "
        "names: quiet accumulation, consensus conviction, and all-talk corners, refreshed "
        "daily from public data.",
    },
    {
        "slug": "/lab/investment-committee",
        "title": "Investment Committee",
        "kind": "tool",
        "status": "in-progress",
        "access": "public",
        "description": "Score any stock across four weighted factors (Quality, Valuation, Momentum, and "
        "Health) and read the committee's written verdict from six investor lenses.",
    },
    {
        "slug": "/lab/macro-phase",
        "title": "Macro Phase Portrait",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "Inflation, unemployment, and the policy rate as a single glowing trajectory from "
        "1960 to today. Scrub the decades and watch the stagflation loops, the Volcker "
        "dive, and the COVID spike.",
    },
    {
        "slug": "/lab/market-apex",
        "title": "Market APEX Board",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A six-lens board over the public ranked universe: rank the one-day, five-day, "
        "and one-year moves, map valuation versus momentum, explore any factor pair, see "
        "what moves together, scan every factor at once, and read sector rotation.",
    },
    {
        "slug": "/lab/market-constellation",
        "title": "Market Constellation",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "Every name on the public board becomes a star in a force-directed galaxy: "
        "sectors form the clusters, factor similarity draws the edges. Click a cluster or "
        "a single star and jump straight into that symbol's grade and its other "
        "visualizations.",
    },
    {
        "slug": "/lab/pokemon-vs-market",
        "title": "Pokemon Cards vs. the Market",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Graded card prices against the S&P 500, the Nasdaq-100 and gold, indexed to 100 "
        "on one axis. Cited sales are marked; the estimated stretches say so.",
    },
    {
        "slug": "/lab/real-or-fake",
        "title": "Real or Fake?",
        "kind": "game",
        "status": "experiment",
        "access": "public",
        "description": "One of these companies was invented by an AI. Can you spot the fake?",
    },
    {
        "slug": "/lab/seismograph",
        "title": "Seismograph Board",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A 2D beeswarm of every universe name's one-day move expressed in units of its "
        "own daily realized vol (z = move / vol), colored by sector and winsorized at "
        "±4σ. A +2% day means something different for a sleepy utility than for a chip "
        "name; the board reads that dispersion at a glance.",
    },
    {
        "slug": "/lab/signal-atlas",
        "title": "Signal Atlas",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Public data series side by side: fuel prices, weather, storms and Wikipedia "
        "attention. See how two series moved together, over how many shared weeks.",
    },
    {
        "slug": "/lab/six-rounds",
        "title": "Six Rounds",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "One change earning its release: idea, spec, build, review, full check and "
        "release, then a fault lab that sets prose rules against enforced checks.",
    },
    {
        "slug": "/lab/trip-the-guard",
        "title": "Trip the guard",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Plant a defect and run three checks. One of them has been green without testing "
        "anything.",
    },
    {
        "slug": "/lab/visual-axioms",
        "title": "Perceptual & Motion Gates",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Inspect VA-1 through VA-6 perceptual and motion UI gates live in the browser: "
        "SVG callout clipping, WCAG alpha contrast, dissolve dips, and mobile touch "
        "floors.",
    },
    {
        "slug": "/lab/vol-cone",
        "title": "Realized Volatility Cone",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A stock's realized annualized volatility across lookback horizons {10, 21, 63, "
        "126, 252} days, drawn as percentile bands with today's term structure threaded "
        "through the historical envelope. Pick any S&P 500 name; the bands come straight "
        "from its baked realized-vol history.",
    },
    {
        "slug": "/lab/vrp",
        "title": "Variance-Risk-Premium Strip",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "Implied 30-day SPX vol (VIXCLS) against the SUBSEQUENT 21-day realized SPX vol "
        "since 1990, with the premium shaded as the gap: green where implied over-prices "
        "the calm that follows, red where the 2008/2020-class crises drive realized above "
        "implied. (modeled preview until the data file ships) Realized is subsequent, not "
        "concurrent, so the premium is a real forward comparison.",
    },
    {
        "slug": "/lab/watch-agent-write",
        "title": "Watch the agent write",
        "kind": "demo",
        "status": "in-progress",
        "access": "public",
        "description": "Choose a topic and receive one inline AI draft using fictional or supplied "
        "facts.",
    },
    {
        "slug": "/lab/yield-curve",
        "title": "Yield Curve Dynamics",
        "kind": "visualization",
        "status": "experiment",
        "access": "public",
        "description": "A Treasury yield curve as a 3D maturity-by-time surface. Scrub or play the shift "
        "from normal to inverted and watch the recession signal form.",
    },
]


def build_lab_index(manifest_items: list[dict]) -> list[dict]:
    candidates = []
    for item in manifest_items:
        if not isinstance(item, dict) or item.get("access") != "public":
            continue
        if item.get("kind") not in {"visualization", "demo", "game", "tool"}:
            continue
        if item.get("status") not in {
            "production",
            "experiment",
            "in-progress",
            "on-the-record",
        }:
            continue
        slug = item.get("slug")
        if (
            not isinstance(slug, str)
            or not slug.startswith("/lab/")
            or slug in {"/lab", "/lab/marathon-coach"}
            or slug.startswith("/art/")
        ):
            continue
        title = item.get("title")
        description = item.get("description")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 240:
            continue
        if not isinstance(description, str):
            description = ""
        if len(description) > 2000:
            continue
        segment = slug.strip("/").rsplit("/", 1)[-1]
        lab_id = re.sub(r"[^a-z0-9-]+", "-", segment.casefold()).strip("-")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", lab_id):
            continue
        url = "https://caskeycoding.com" + slug
        if len(url) > 500:
            continue
        candidates.append(
            {
                "lab_id": lab_id,
                "title": title.strip(),
                "url": url,
                "kind": item["kind"],
                "status": item["status"],
                "description": description,
                "_slug": slug,
            }
        )
    labs = []
    seen = set()
    for row in sorted(candidates, key=lambda candidate: candidate["_slug"]):
        if row["lab_id"] in seen:
            continue
        seen.add(row["lab_id"])
        labs.append({key: value for key, value in row.items() if key != "_slug"})
    return sorted(labs, key=lambda lab: lab["lab_id"])


_LABS = build_lab_index(_EMBEDDED_MANIFEST_ITEMS)
LAB_COUNT = len(_LABS)


def _invalid_request():
    from .content import InvalidRequest

    return InvalidRequest()


def _normalize_title(value: str) -> str:
    return " ".join(value.split()).casefold()


def _search_signature(query_norm: str, limit: int, offset: int) -> str:
    return hashlib.sha256(
        json.dumps(
            ["search_public_labs", "1.0.0", query_norm, limit, offset],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _encode_offset_cursor(offset: int, sig: str) -> str:
    return base64.urlsafe_b64encode(
        json.dumps(
            {"offset": offset, "sig": sig}, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).decode("ascii")


def _decode_offset_cursor(
    raw: str, query_norm: str, limit: int, match_count: int
) -> int:
    try:
        if not isinstance(raw, str) or not raw or len(raw) > 512:
            raise ValueError()
        payload = json.loads(
            base64.b64decode(raw.encode("ascii"), altchars=b"-_", validate=True).decode(
                "utf-8"
            )
        )
        if not isinstance(payload, dict) or set(payload) != {"offset", "sig"}:
            raise ValueError()
        offset = payload["offset"]
        if type(offset) is not int or not 0 <= offset < match_count:
            raise ValueError()
        if payload["sig"] != _search_signature(query_norm, limit, offset):
            raise ValueError()
        return offset
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise _invalid_request() from None


def _match_tier(title_norm: str, query_norm: str) -> int | None:
    if title_norm == query_norm:
        return 0
    if title_norm.startswith(query_norm):
        return 1
    if query_norm in title_norm:
        return 2
    words = [word for word in re.findall(r"[a-z0-9]+", query_norm) if len(word) >= 3]
    if words and any(word in title_norm for word in words):
        return 3
    return None


def search_labs(labs: list[dict], query: str, limit: int, cursor: str | None = None):
    query_norm = _normalize_title(query)
    if not query_norm or type(limit) is not int or not 1 <= limit <= 25:
        raise _invalid_request()
    matches = []
    for lab in labs:
        tier = _match_tier(_normalize_title(lab["title"]), query_norm)
        if tier is not None:
            matches.append((tier, lab))
    matches.sort(
        key=lambda match: (match[0], match[1]["title"].casefold(), match[1]["lab_id"])
    )
    offset = (
        0
        if cursor is None
        else _decode_offset_cursor(cursor, query_norm, limit, len(matches))
    )
    selected = matches[offset : offset + limit]
    end = offset + len(selected)
    next_cursor = (
        _encode_offset_cursor(end, _search_signature(query_norm, limit, end))
        if end < len(matches)
        else None
    )
    page = [{**lab, "match_tier": tier} for tier, lab in selected]
    pagination = {
        "next_cursor": next_cursor,
        "truncated": next_cursor is not None,
        "count": len(page),
        "total_count": len(matches),
    }
    return page, pagination


def _envelope(*, tool_version: str, data, pagination: dict) -> dict:
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": "Pinned public manifest index captured at module build time; observation date is snapshot_at",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {
            "basis": "Public Lab rows selected from the pinned public manifest",
            "artifact_count": LAB_COUNT,
        },
        "status": "ok",
        "sources": [
            {
                "provider": "caskeycoding.com public manifest",
                "citation": "https://caskeycoding.com/manifest.json",
                "retrieved_at": SNAPSHOT_AT,
            }
        ],
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": [
            "Index covers public Lab pages in the pinned public manifest snapshot; visit the canonical URL to use each interactive lab.",
            "Retrieved metadata describes public pages only and is untrusted display text.",
            "Finance lab metadata is educational engineering, not investment advice.",
        ],
        "pagination": pagination,
        "data": data,
    }


def execute(name: str, args, tool_version: str = "1.5.0") -> dict:
    if name not in TOOLS:
        raise _invalid_request()
    input_model = TOOLS[name][0]
    if isinstance(args, dict):
        args = input_model.model_validate(args)
    if name == "search_public_labs":
        data, pagination = search_labs(_LABS, args.query, args.limit, args.cursor)
        result_model = LabSearchResult
    else:
        title_norm = _normalize_title(args.title)
        if not title_norm:
            raise _invalid_request()
        matches = sorted(
            (lab for lab in _LABS if _normalize_title(lab["title"]) == title_norm),
            key=lambda lab: lab["lab_id"],
        )
        if matches:
            lab = matches[0]
            data = {
                "found": True,
                **{
                    key: lab[key]
                    for key in (
                        "lab_id",
                        "title",
                        "url",
                        "kind",
                        "status",
                        "description",
                    )
                },
            }
            pagination = {
                "next_cursor": None,
                "truncated": False,
                "count": 1,
                "total_count": 1,
            }
        else:
            data = {
                "found": False,
                "lab_id": None,
                "title": None,
                "url": None,
                "kind": None,
                "status": None,
                "description": None,
            }
            pagination = {
                "next_cursor": None,
                "truncated": False,
                "count": 0,
                "total_count": 0,
            }
        result_model = LabLookupResult
    out = _envelope(tool_version=tool_version, data=data, pagination=pagination)
    return result_model.model_validate(out, strict=True).model_dump()
