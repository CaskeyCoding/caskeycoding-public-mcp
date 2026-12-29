"""Curated public lab recipes and static, source-reviewed fault expectations."""

import base64
import binascii
import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .models import Identifier, Strict, SuccessResult

SOURCE_COMMIT = "a20d5bf1689004b95d6598a57dfae4faa36cd20f"
SNAPSHOT_AT = "2026-12-28T04:17:09+00:00"

LAB_ORDER = ("entropy", "six-rounds", "trip-the-guard", "visual-axioms")
UNKNOWN_MATRIX_NOTE = "No curated fault matrix is published for this lab id."
NO_FAULT_MATCH_NOTE = (
    "Fault matrix exists for this lab; no case matched the requested fault_id."
)
MATRIX_NOTE = "Static source-reviewed fault expectations for this public lab."

RECIPE_LIMITATIONS = [
    "Recipes are curated from public lab UI labels at the recorded source commit; interactive labs run in the visitor browser and are not executed by MCP.",
    "Public UI labels and behavior may change after source_commit; these recipes do not control a browser or verify a live session.",
]
FAULT_LIMITATIONS = [
    "Fault matrices are static source-reviewed expectations, not live fault-injection results; MCP never executes submitted inputs against labs.",
    "Labs run in the visitor browser; behavior may evolve after source_commit.",
]

FaultId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,58}$")]
SourceCommit = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
LabUrl = Annotated[
    str,
    StringConstraints(pattern=r"^https://caskeycoding\.com/lab/[a-z0-9-]+$"),
    Field(max_length=300),
]


class ListLabRecipesInput(Strict):
    lab_id: Identifier | None = Field(
        default=None,
        description="Optional public lab identifier, such as six-rounds or entropy.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum recipes to return, from 1 to 50; default 20.",
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque cursor from a previous call with the same lab_id filter and limit.",
    )


class GetLabRecipeInput(Strict):
    lab_id: Identifier = Field(
        description="Public lab identifier whose curated recipes should be returned."
    )


class InspectFaultMatrixInput(Strict):
    lab_id: Identifier = Field(
        description="Public lab identifier whose static fault matrix should be inspected."
    )
    fault_id: FaultId | None = Field(
        default=None,
        description="Optional stable fault identifier used to select one curated case.",
    )


class LabRecipeRow(Strict):
    recipe_id: Identifier
    lab_id: Identifier
    title: Annotated[str, Field(max_length=160)]
    url: LabUrl
    duration_minutes: Annotated[int, Field(ge=1, le=30)]
    starting_state: Annotated[str, Field(min_length=10, max_length=400)]
    control_to_change: Annotated[str, Field(min_length=2, max_length=120)]
    control_options: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=120)]],
        Field(min_length=1, max_length=12),
    ]
    what_to_watch: Annotated[str, Field(min_length=10, max_length=400)]
    expected_observation: Annotated[str, Field(min_length=10, max_length=500)]
    caveat: Annotated[str, Field(min_length=10, max_length=400)]
    source_commit: SourceCommit

    @model_validator(mode="after")
    def canonical_lab_url(self):
        if self.url != f"https://caskeycoding.com/lab/{self.lab_id}":
            raise ValueError("url must be the canonical public page for lab_id")
        return self


class GetLabRecipeData(Strict):
    found: bool
    recipes: Annotated[list[LabRecipeRow], Field(max_length=10)]

    @model_validator(mode="after")
    def found_matches_recipes(self):
        if self.found != (len(self.recipes) > 0):
            raise ValueError("found must match whether recipes are present")
        if len({row.lab_id for row in self.recipes}) > 1:
            raise ValueError("recipes must belong to one lab")
        return self


class FaultRow(Strict):
    fault_id: FaultId
    label: Annotated[str, Field(min_length=2, max_length=120)]
    cause_class: Literal[
        "invalid_input",
        "boundary_value",
        "missing_data",
        "guard_rejection",
        "stale_or_empty_state",
        "resource_limit",
    ]
    symptom: Annotated[str, Field(min_length=5, max_length=300)]
    guard_expectation: Annotated[str, Field(min_length=5, max_length=300)]
    related_control_hint: Annotated[str, Field(max_length=120)] | None


class FaultMatrixData(Strict):
    available: bool
    lab_id: Identifier
    url: Annotated[str, Field(max_length=300)] | None
    fault_count: Annotated[int, Field(ge=0, le=30)]
    faults: Annotated[list[FaultRow], Field(max_length=30)]
    note: Annotated[str, Field(min_length=5, max_length=300)]
    source_commit: SourceCommit | None

    @model_validator(mode="after")
    def consistent_matrix(self):
        if self.fault_count != len(self.faults):
            raise ValueError("fault_count must equal the number of returned faults")
        if self.available != (self.url is not None and self.source_commit is not None):
            raise ValueError("available requires both url and source_commit")
        if not self.available:
            if self.faults or self.url is not None or self.source_commit is not None:
                raise ValueError("an unavailable matrix has no faults or provenance")
        else:
            if self.url != f"https://caskeycoding.com/lab/{self.lab_id}":
                raise ValueError("url must be the canonical public page for lab_id")
            if self.source_commit != SOURCE_COMMIT:
                raise ValueError("source_commit must match the curated source snapshot")
        return self


class LabRecipeListResult(SuccessResult[list[LabRecipeRow]]):
    pass


class GetLabRecipeResult(SuccessResult[GetLabRecipeData]):
    pass


class InspectFaultMatrixResult(SuccessResult[FaultMatrixData]):
    pass


TITLES = {
    "list_lab_recipes": "List Lab Recipes",
    "get_lab_recipe": "Get Lab Recipe",
    "inspect_lab_fault_matrix": "Inspect Lab Fault Matrix",
}

ANNOTATIONS = {
    "list_lab_recipes": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    },
    "get_lab_recipe": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    },
    "inspect_lab_fault_matrix": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    },
}

DESCRIPTIONS = {
    "list_lab_recipes": (
        "List short, curated experiments for public Caskey Coding labs. Each recipe "
        "names a verified UI control, its source-verified options, what to watch, an "
        "expected observation, and a caveat. Optionally filter by lab_id and paginate "
        "with limit and cursor. Labs run in the visitor browser and are not executed."
    ),
    "get_lab_recipe": (
        "Get all curated recipes for one public lab, such as six-rounds. A well-formed "
        "unknown lab_id is a successful answer with found=false and no recipes."
    ),
    "inspect_lab_fault_matrix": (
        "Inspect static fault and guard expectations curated from public lab source. "
        "Optionally select one fault_id. Unknown labs return available=false; a known "
        "lab with no matching fault_id remains available with an empty faults list."
    ),
}

EXAMPLES = {
    "list_lab_recipes": {"limit": 5},
    "get_lab_recipe": {"lab_id": "six-rounds"},
    "inspect_lab_fault_matrix": {"lab_id": "six-rounds"},
}

TOOLS = {
    "list_lab_recipes": (
        ListLabRecipesInput,
        DESCRIPTIONS["list_lab_recipes"],
        EXAMPLES["list_lab_recipes"],
        LabRecipeListResult,
    ),
    "get_lab_recipe": (
        GetLabRecipeInput,
        DESCRIPTIONS["get_lab_recipe"],
        EXAMPLES["get_lab_recipe"],
        GetLabRecipeResult,
    ),
    "inspect_lab_fault_matrix": (
        InspectFaultMatrixInput,
        DESCRIPTIONS["inspect_lab_fault_matrix"],
        EXAMPLES["inspect_lab_fault_matrix"],
        InspectFaultMatrixResult,
    ),
}

RECIPES = (
    {
        "recipe_id": "entropy-log-base",
        "lab_id": "entropy",
        "title": "Shannon Entropy Explorer",
        "duration_minutes": 2,
        "starting_state": "Open the default 50 / 25 / 25 preset with Bits (log₂) selected under Logarithm base and Reference Q off.",
        "control_to_change": "Logarithm base",
        "control_options": ["Bits (log₂)", "Nats (ln)"],
        "what_to_watch": "Read Shannon Entropy H(P), Normalized Entropy, and Perplexity after selecting Nats (ln).",
        "expected_observation": "Entropy changes from 1.5 bits to about 1.0397 nats, while normalized entropy and perplexity stay unchanged.",
        "caveat": "This demonstrates a unit conversion for the same distribution; it does not estimate uncertainty from observed data.",
    },
    {
        "recipe_id": "entropy-preset-uncertainty",
        "lab_id": "entropy",
        "title": "Shannon Entropy Explorer",
        "duration_minutes": 3,
        "starting_state": "Open the default 50 / 25 / 25 preset in Bits (log₂), then compare it with Fair coin and Uniform 4 under Presets.",
        "control_to_change": "Presets",
        "control_options": ["50 / 25 / 25", "Fair coin", "Uniform 4", "Peaked 90/5/5"],
        "what_to_watch": "Watch Shannon Entropy H(P), Perplexity, and KL from Uniform as each preset is selected.",
        "expected_observation": "Fair coin reports 1 bit and Uniform 4 reports 2 bits; the default reports 1.5 bits, while Peaked 90/5/5 lowers entropy.",
        "caveat": "Preset values are exact textbook distributions, so the comparison says nothing about sampling error or a real process.",
    },
    {
        "recipe_id": "six-rounds-tamper-rules",
        "lab_id": "six-rounds",
        "title": "Six Rounds: One Change Earning Its Release",
        "duration_minutes": 3,
        "starting_state": "Choose Fault Lab (4), select Fault 1 Tampered File, and begin with Prose rules under Rules.",
        "control_to_change": "Rules",
        "control_options": ["Prose rules", "Enforced checks"],
        "what_to_watch": "Watch the stage badge and the Verdict row in Proof Receipt when switching to Enforced checks.",
        "expected_observation": "Prose rules presents an unchecked pass; Enforced checks reports a digest mismatch and refuses the altered file before upload.",
        "caveat": "The scene replays an authored recorded fault; it does not run a publisher or prove coverage beyond that scenario.",
    },
    {
        "recipe_id": "six-rounds-view-compare",
        "lab_id": "six-rounds",
        "title": "Six Rounds: One Change Earning Its Release",
        "duration_minutes": 2,
        "starting_state": "Start in Recorded Story (6) at Round 1 with Enforced checks selected, then use View to enter Fault Lab (4).",
        "control_to_change": "View",
        "control_options": ["Recorded Story (6)", "Fault Lab (4)", "Short Film (49s)"],
        "what_to_watch": "Watch the chapter strip, stage badge, and Proof Receipt as the view changes from the story to the fault scenes.",
        "expected_observation": "Fault Lab exposes the clean baseline and four fault scenes, including the default Stale Replay case with its review finding.",
        "caveat": "Changing views selects different deterministic presentations of the same recorded history, not new experimental evidence.",
    },
    {
        "recipe_id": "trip-guard-dead-test",
        "lab_id": "trip-the-guard",
        "title": "Trip the guard",
        "duration_minutes": 3,
        "starting_state": "Start over so the pipeline is at rest, choose A test that fails under Choose a defect to plant, and run the checks.",
        "control_to_change": "Choose a defect to plant",
        "control_options": [
            "A test that fails",
            "A config file that does not parse",
            "A credential in the source",
        ],
        "what_to_watch": "Watch the Test gate row and the Green where red was due status after the planted run.",
        "expected_observation": "The Test gate initially passes the defect aimed at it; Repair the Test gate and rerun to see the same defect fail.",
        "caveat": "The pipeline is an authored browser state machine, not a scan of a repository or a hosted CI run.",
    },
    {
        "recipe_id": "trip-guard-live-checks",
        "lab_id": "trip-the-guard",
        "title": "Trip the guard",
        "duration_minutes": 3,
        "starting_state": "Start over, choose A config file that does not parse, run the checks, then repeat with A credential in the source.",
        "control_to_change": "Choose a defect to plant",
        "control_options": [
            "A config file that does not parse",
            "A credential in the source",
            "A test that fails",
        ],
        "what_to_watch": "Watch Config format check, Secret scan, and Test gate across the two planted runs.",
        "expected_observation": "The config defect fails Config format check and the credential defect fails Secret scan, while the unrepaired Test gate stays green.",
        "caveat": "These generic fixtures demonstrate targeted fault injection only; their verdicts are not production security results.",
    },
    {
        "recipe_id": "visual-axioms-contrast-state",
        "lab_id": "visual-axioms",
        "title": "Perceptual & Motion Gates: What Green Builds Still Miss",
        "duration_minutes": 3,
        "starting_state": "Select 2. Contrast Trap and begin in Defect under State with Desktop (1440px) selected.",
        "control_to_change": "State",
        "control_options": ["Defect", "Remediated"],
        "what_to_watch": "Watch the visual_axioms verdict, VA-4 contrast ratios, and Active Findings after selecting Remediated.",
        "expected_observation": "Defect reports VA-4 failures; Remediated replaces the accent and glass colors and reports zero active violations.",
        "caveat": "The scorecard evaluates bundled specimens, not an arbitrary website or a full accessibility audit.",
    },
    {
        "recipe_id": "visual-axioms-mobile-stage",
        "lab_id": "visual-axioms",
        "title": "Perceptual & Motion Gates: What Green Builds Still Miss",
        "duration_minutes": 2,
        "starting_state": "Select 4. Mobile Touch Crunch in Defect, set Stage to Desktop (1440px), then switch to Mobile (375px).",
        "control_to_change": "Stage",
        "control_options": ["Desktop (1440px)", "Mobile (375px)"],
        "what_to_watch": "Watch VA-3 in Live VA-1..VA-7 Scorecard and Active Findings as the stage becomes narrow.",
        "expected_observation": "Desktop leaves the narrow-viewport touch check inactive; Mobile activates VA-3 and flags the undersized crowded controls.",
        "caveat": "The two synthetic stages exercise viewport rules but do not replace testing on physical touch devices.",
    },
)

FAULT_MATRICES = {
    "entropy": (
        {
            "fault_id": "all-zero-weights",
            "label": "All weights are zero",
            "cause_class": "stale_or_empty_state",
            "symptom": "A distribution with no positive weight has no direct normalization.",
            "guard_expectation": "The engine marks a uniform fallback and the UI explains it until a positive weight is entered.",
            "related_control_hint": None,
        },
        {
            "fault_id": "bucket-limit",
            "label": "Bucket count reaches twenty",
            "cause_class": "resource_limit",
            "symptom": "Additional outcome buckets would exceed the closed editor limit.",
            "guard_expectation": "The engine slices inputs to MAX_BUCKETS and the Add bucket control is disabled at twenty buckets.",
            "related_control_hint": "+ Add bucket",
        },
        {
            "fault_id": "negative-query-weight",
            "label": "Negative or malformed query weight",
            "cause_class": "invalid_input",
            "symptom": "A URL weight token is negative, nonnumeric, NaN, or infinite.",
            "guard_expectation": "Strict query parsing rejects the list and falls back to the default weights without throwing.",
            "related_control_hint": None,
        },
        {
            "fault_id": "single-bucket",
            "label": "Only one outcome remains",
            "cause_class": "boundary_value",
            "symptom": "A one-outcome distribution has zero maximum entropy and no normalized ratio.",
            "guard_expectation": "Normalized entropy is null with an explanation, and bucket removal is disabled at the minimum.",
            "related_control_hint": None,
        },
        {
            "fault_id": "zero-support-reference",
            "label": "Reference Q misses positive P support",
            "cause_class": "missing_data",
            "symptom": "Reference Q assigns zero probability where P assigns positive probability.",
            "guard_expectation": "Cross-entropy and KL divergence are represented as infinite with a zero-support warning.",
            "related_control_hint": "Compare Q (KL / Cross-Entropy)",
        },
    ),
    "six-rounds": (
        {
            "fault_id": "held-series",
            "label": "Held Series",
            "cause_class": "guard_rejection",
            "symptom": "One held series appears among the public rows.",
            "guard_expectation": "Under Enforced checks, exact membership against allowed minus held rows refuses the upload.",
            "related_control_hint": "Rules",
        },
        {
            "fault_id": "skip-switch",
            "label": "Skip Switch",
            "cause_class": "guard_rejection",
            "symptom": "A bypass option or environment flag attempts to skip identity checks.",
            "guard_expectation": "Under Enforced checks, the unknown option is refused before planning.",
            "related_control_hint": "Rules",
        },
        {
            "fault_id": "stale-replay",
            "label": "Stale Replay",
            "cause_class": "stale_or_empty_state",
            "symptom": "An older file arrives with its own internally consistent receipt.",
            "guard_expectation": "The recorded scene lets publisher pins pass but has independent review catch the stale date and record the gap.",
            "related_control_hint": "Rules",
        },
        {
            "fault_id": "tampered-file",
            "label": "Tampered File",
            "cause_class": "guard_rejection",
            "symptom": "One value changes after the receipt is written.",
            "guard_expectation": "Under Enforced checks, a digest mismatch refuses the altered file before upload.",
            "related_control_hint": "Rules",
        },
    ),
    "trip-the-guard": (
        {
            "fault_id": "failing-test",
            "label": "A test that fails",
            "cause_class": "stale_or_empty_state",
            "symptom": "A planted unit-test failure is aimed at the initially dead Test gate.",
            "guard_expectation": "The unrepaired gate misses the defect; after Repair the Test gate, the same defect produces a failure.",
            "related_control_hint": "Choose a defect to plant",
        },
        {
            "fault_id": "malformed-config",
            "label": "A config file that does not parse",
            "cause_class": "invalid_input",
            "symptom": "A settings fixture is missing its closing brace.",
            "guard_expectation": "Config format check fails the targeted fixture while unrelated checks retain their expected results.",
            "related_control_hint": "Choose a defect to plant",
        },
        {
            "fault_id": "planted-secret",
            "label": "A credential in the source",
            "cause_class": "guard_rejection",
            "symptom": "A made-up credential-shaped assignment is planted in the source fixture.",
            "guard_expectation": "Secret scan fails the targeted fixture and reports one credential-shaped string.",
            "related_control_hint": "Choose a defect to plant",
        },
    ),
    "visual-axioms": (
        {
            "fault_id": "contrast-trap",
            "label": "Contrast Trap",
            "cause_class": "boundary_value",
            "symptom": "Accent text and translucent captions fall below their contrast floors.",
            "guard_expectation": "VA-4 computes composited contrast and fails ratios below 4.5:1 for normal text or 3.0:1 for large text.",
            "related_control_hint": "State",
        },
        {
            "fault_id": "dead-css-token",
            "label": "Dead CSS Token",
            "cause_class": "missing_data",
            "symptom": "A spacing declaration references an undefined custom property without a concrete fallback.",
            "guard_expectation": "VA-7 reports the unresolved token while the specimen shows spacing declarations collapsing to zero pixels.",
            "related_control_hint": "State",
        },
        {
            "fault_id": "mobile-touch-crunch",
            "label": "Mobile Touch Crunch",
            "cause_class": "boundary_value",
            "symptom": "Crowded toolbar targets shrink below the touch size and spacing floors at phone width.",
            "guard_expectation": "VA-3 activates at widths up to 480 pixels and flags targets that miss the size and spacing rules.",
            "related_control_hint": "Stage",
        },
        {
            "fault_id": "svg-callout-clipping",
            "label": "SVG Callout & Clipping",
            "cause_class": "boundary_value",
            "symptom": "A callout overlaps a stage label and an optical ring crosses the SVG viewBox boundary.",
            "guard_expectation": "VA-1 flags overlap above IoMin 0.04 and VA-2 flags clipping beyond the 1.5-pixel tolerance.",
            "related_control_hint": "State",
        },
        {
            "fault_id": "unregistered-morph",
            "label": "Unregistered Morph",
            "cause_class": "boundary_value",
            "symptom": "An unstacked dissolve dips in brightness and shifts the subject during transition.",
            "guard_expectation": "VA-5 checks brightness and backdrop limits while VA-6 checks centroid shift and aspect-ratio jump limits.",
            "related_control_hint": "State",
        },
    ),
}


def _invalid():
    from .content import InvalidRequest

    raise InvalidRequest() from None


def _recipe_row(row):
    return {
        **row,
        "url": f"https://caskeycoding.com/lab/{row['lab_id']}",
        "source_commit": SOURCE_COMMIT,
    }


def _cursor_signature(lab_id, limit, offset):
    return hashlib.sha256(
        json.dumps(["list_lab_recipes", lab_id, limit, offset], sort_keys=True).encode()
    ).hexdigest()


def _encode_cursor(offset, lab_id, limit):
    payload = {"offset": offset, "sig": _cursor_signature(lab_id, limit, offset)}
    return base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).decode()


def _decode_cursor(cursor, lab_id, limit, record_count):
    if cursor is None:
        return 0
    try:
        raw = base64.b64decode(cursor.encode("ascii"), altchars=b"-_", validate=True)
        position = json.loads(raw)
        if not isinstance(position, dict) or set(position) != {"offset", "sig"}:
            raise ValueError()
        offset = position["offset"]
        if type(offset) is not int or offset < 0 or offset >= record_count:
            raise ValueError()
        if position["sig"] != _cursor_signature(lab_id, limit, offset):
            raise ValueError()
        return offset
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error):
        _invalid()


def _envelope(tool_version, data, pagination, limitations, artifact_count):
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": "Curated source snapshot; no observation date applies",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {
            "basis": "Curated public lab UI recipes and source-reviewed expectations",
            "artifact_count": artifact_count,
        },
        "status": "ok",
        "sources": [
            {
                "provider": "Caskey Coding public lab pages",
                "citation": f"https://caskeycoding.com/lab/{lab_id}",
                "retrieved_at": SNAPSHOT_AT,
            }
            for lab_id in LAB_ORDER
        ],
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": list(limitations),
        "pagination": pagination,
        "data": data,
    }


def _list_recipes(args, tool_version):
    records = [
        _recipe_row(row)
        for row in sorted(RECIPES, key=lambda item: (item["lab_id"], item["recipe_id"]))
        if args.lab_id is None or row["lab_id"] == args.lab_id
    ]
    start = _decode_cursor(args.cursor, args.lab_id, args.limit, len(records))
    end = min(start + args.limit, len(records))
    next_cursor = (
        _encode_cursor(end, args.lab_id, args.limit) if end < len(records) else None
    )
    pagination = {
        "next_cursor": next_cursor,
        "truncated": next_cursor is not None,
        "count": end - start,
        "total_count": len(records),
    }
    return _envelope(
        tool_version,
        records[start:end],
        pagination,
        RECIPE_LIMITATIONS,
        len(RECIPES),
    )


def _get_recipe(args, tool_version):
    recipes = [
        _recipe_row(row)
        for row in sorted(RECIPES, key=lambda item: item["recipe_id"])
        if row["lab_id"] == args.lab_id
    ]
    data = {"found": bool(recipes), "recipes": recipes}
    pagination = {
        "next_cursor": None,
        "truncated": False,
        "count": len(recipes),
        "total_count": len(recipes),
    }
    return _envelope(tool_version, data, pagination, RECIPE_LIMITATIONS, len(RECIPES))


def _inspect_fault_matrix(args, tool_version):
    matrix = FAULT_MATRICES.get(args.lab_id)
    if matrix is None:
        data = {
            "available": False,
            "lab_id": args.lab_id,
            "url": None,
            "fault_count": 0,
            "faults": [],
            "note": UNKNOWN_MATRIX_NOTE,
            "source_commit": None,
        }
    else:
        faults = [
            dict(row)
            for row in sorted(matrix, key=lambda item: item["fault_id"])
            if args.fault_id is None or row["fault_id"] == args.fault_id
        ]
        note = (
            NO_FAULT_MATCH_NOTE
            if args.fault_id is not None and not faults
            else MATRIX_NOTE
        )
        data = {
            "available": True,
            "lab_id": args.lab_id,
            "url": f"https://caskeycoding.com/lab/{args.lab_id}",
            "fault_count": len(faults),
            "faults": faults,
            "note": note,
            "source_commit": SOURCE_COMMIT,
        }
    pagination = {
        "next_cursor": None,
        "truncated": False,
        "count": data["fault_count"],
        "total_count": data["fault_count"],
    }
    artifact_count = sum(len(rows) for rows in FAULT_MATRICES.values())
    return _envelope(tool_version, data, pagination, FAULT_LIMITATIONS, artifact_count)


def execute(name: str, args, tool_version: str = "1.5.0") -> dict:
    if name not in TOOLS:
        _invalid()
    input_model = TOOLS[name][0]
    if isinstance(args, dict):
        args = input_model.model_validate(args)
    if name == "list_lab_recipes":
        out = _list_recipes(args, tool_version)
    elif name == "get_lab_recipe":
        out = _get_recipe(args, tool_version)
    elif name == "inspect_lab_fault_matrix":
        out = _inspect_fault_matrix(args, tool_version)
    else:
        _invalid()
    return TOOLS[name][3].model_validate(out, strict=True).model_dump()
