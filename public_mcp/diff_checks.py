"""Inert, deterministic static checks for test diffs and declared proof pairs.

Diff text is data only. This module never reads paths from it, executes or
parses it as code, logs it, or includes caller text in results. It uses only
line prefixes, fixed literal membership, stripping, splitting, and integer
counters; regular expressions and numeric parsing of diff text are not used.

Line accounting always uses ``diff.split("\n")``. Classification strips
trailing carriage returns from each line. If any line starts with ``diff --git
``, those lines delimit file blocks. Otherwise, ``--- `` lines delimit blocks
and ``files_changed`` counts non-devnull ``+++ `` headers. Paths come only from
the first two tokens after ``diff --git `` and non-devnull ``+++ `` headers;
they are discarded after classification.

A path is a test path when, after removing a leading ``a/`` or ``b/``, it starts
with ``tests/`` or ``test_``, contains ``/tests/``, ``/test/``, or ``/test_``,
or its basename starts with ``test_`` or ends with ``_test.py``, ``.test.ts``,
``.test.tsx``, ``.spec.ts``, or ``.spec.js``. The specified terminal
``/test.py`` case also matches. Thus ``src/test_utils.py`` and
``contest/test.py`` match, while ``src/tests_foo/bar.py`` and ``contest.py``
do not.

Added lines start with ``+`` but not ``+++``; removed lines start with ``-``
but not ``---``. Assertion and escape-hatch checks run only on these lines in
test blocks, after stripping surrounding whitespace. Assertions start with
``assert ``, ``assert(``, or ``self.assert``. Context lines and headers never
count. Deletion is marked by a non-added/non-removed ``deleted file mode``
line or a ``+++ /dev/null`` header.

Skip markers count when an added line contains one of the six fixed skip
substrings. This intentionally includes both ``pytest.mark.skip`` and
``pytest.mark.skipif``. Tautologies use exact membership after removing all
whitespace. Debugger lines contain ``pdb.set_trace`` or ``import pdb``, or
start with ``breakpoint(``. A bare except starts with the exact ``except:``
prefix, so ``except Exception:`` does not match. Each rule counts at most once
per added line. Four output rows always appear in alphabetical rule order.

A deleted test file, any tautological assertion, or a negative assertion delta
produces ``high_risk``. Otherwise any escape hatch produces ``review`` and the
remaining result is ``clean``.

Proof-pair checks are evaluated in canonical order: positive_test,
negative_control, negative_control_verified_red, no_assertion_loss, and
no_escape_hatches. Behavior changes and bug fixes require all five. Refactors
and test-only changes require positive_test, no_assertion_loss, and
no_escape_hatches. Documentation-only changes require only no_escape_hatches
and are marked exempt. Positive and negative controls require True; verified
red requires True, so False and None fail when required. No assertion loss
requires a nonnegative delta, and no escape hatches requires a zero count.

Missing checks contain only required failed checks in canonical order.
Escape hatches always prioritize ``inspect_changes``. A required negative
control explicitly observed not red, or assertion loss when that check is
required, also prioritizes ``inspect_changes``. Otherwise complete results are
``merge_candidate`` and incomplete results are ``add_proof_pair``.
Documentation-only inputs ignore negative-control and assertion fields.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .models import Strict, SuccessResult

SNAPSHOT_AT = "2026-12-27T00:00:00+00:00"

LINT_TOOL = "lint_test_diff_axioms"
PROOF_TOOL = "check_proof_pair"

_SKIP_SUBSTRINGS = (
    "pytest.mark.skip",
    "pytest.mark.xfail",
    "unittest.skip",
    "it.skip(",
    "describe.skip(",
    "xit(",
)
_TAUT_NORM = frozenset(
    {
        "assertTrue",
        "assertTrue()",
        "assertTrue(True)",
        "self.assertTrue(True)",
        "assert1==1",
        "assertTrue(1)",
        "assert1",
    }
)
_EXPECTED_SEVERITY = {
    "bare_except": "medium",
    "pdb_or_breakpoint": "medium",
    "skip_or_xfail_marker": "medium",
    "tautological_assert": "high",
}
_RULE_NOTES = {
    "bare_except": "Added bare except clause in test diff.",
    "pdb_or_breakpoint": "Added debugger or breakpoint in test diff.",
    "skip_or_xfail_marker": "Added skip or xfail marker in test diff.",
    "tautological_assert": "Added tautological assertion in test diff.",
}
_RULE_IDS = tuple(sorted(_EXPECTED_SEVERITY))

_DIFF_LIMITATIONS = [
    "Static line-prefix heuristics on test diff text only; files are never read and diff content is never executed, parsed as code, or logged.",
    "Submitted diff text and file paths are never echoed in results; counts cover test-file blocks only unless noted.",
    "A clean verdict means only that these four static rules and assertion-count checks found no flagged pattern; it is not proof of correctness.",
]
_PROOF_LIMITATIONS = [
    "Caller-declared proof flags are checked against a fixed policy table only; tests and negative controls are never executed by this server.",
    "merge_candidate means declared flags pass this checklist only and never authorizes merge or deploy by itself.",
]

PROOF_PAIR_SCOPE_NOTE = "Proof-pair completeness checks declared flags and counts only; it does not run tests or verify the diff itself."

ProofGap = Literal[
    "positive_test",
    "negative_control",
    "negative_control_verified_red",
    "no_assertion_loss",
    "no_escape_hatches",
]
_CHECK_ORDER = (
    "positive_test",
    "negative_control",
    "negative_control_verified_red",
    "no_assertion_loss",
    "no_escape_hatches",
)
_REQUIRED_BY_KIND = {
    "behavior_change": frozenset(_CHECK_ORDER),
    "bug_fix": frozenset(_CHECK_ORDER),
    "refactor_only": frozenset(
        {"positive_test", "no_assertion_loss", "no_escape_hatches"}
    ),
    "test_only": frozenset({"positive_test", "no_assertion_loss", "no_escape_hatches"}),
    "docs_only": frozenset({"no_escape_hatches"}),
}


class DiffLintInput(Strict):
    diff: Annotated[
        str,
        StringConstraints(min_length=1, max_length=12000),
        Field(
            description="Unified diff text treated as inert data (1 to 12000 chars, at most 800 lines, each line at most 2000 chars). Never executed, logged, or echoed."
        ),
    ]

    @model_validator(mode="after")
    def _bounded_lines(self):
        lines = self.diff.split("\n")
        if len(lines) > 800:
            raise ValueError("too many lines")
        if any(len(line.rstrip("\r")) > 2000 for line in lines):
            raise ValueError("line too long")
        return self


RuleId = Literal[
    "skip_or_xfail_marker",
    "tautological_assert",
    "pdb_or_breakpoint",
    "bare_except",
]


class EscapeHatchRow(Strict):
    rule_id: RuleId
    count: Annotated[int, Field(ge=0)]
    severity: Literal["low", "medium", "high"]
    note: Annotated[str, Field(max_length=160)]

    @model_validator(mode="after")
    def _severity_matches_rule(self):
        if self.severity != _EXPECTED_SEVERITY[self.rule_id]:
            raise ValueError("severity does not match rule")
        return self


def _compute_verdict(
    test_files_deleted, net_assertion_delta, counts_by_rule, total_escape_hatches
):
    if (
        test_files_deleted > 0
        or counts_by_rule["tautological_assert"] > 0
        or net_assertion_delta < 0
    ):
        return "high_risk"
    if total_escape_hatches > 0:
        return "review"
    return "clean"


class DiffLintData(Strict):
    files_changed: Annotated[int, Field(ge=0)]
    test_files_touched: Annotated[int, Field(ge=0)]
    test_files_deleted: Annotated[int, Field(ge=0)]
    assertions_added: Annotated[int, Field(ge=0)]
    assertions_removed: Annotated[int, Field(ge=0)]
    net_assertion_delta: Annotated[int, Field(ge=-100000, le=100000)]
    escape_hatches: Annotated[list[EscapeHatchRow], Field(min_length=4, max_length=4)]
    total_escape_hatches: Annotated[int, Field(ge=0)]
    verdict: Literal["clean", "review", "high_risk"]
    lines_processed: Annotated[int, Field(ge=1, le=800)]

    @model_validator(mode="after")
    def _consistent_counts_and_verdict(self):
        if self.net_assertion_delta != self.assertions_added - self.assertions_removed:
            raise ValueError("net assertion delta is inconsistent")
        if self.test_files_touched > self.files_changed:
            raise ValueError("test files exceed changed files")
        if self.test_files_deleted > self.test_files_touched:
            raise ValueError("deleted test files exceed touched test files")
        rule_ids = [row.rule_id for row in self.escape_hatches]
        if len(set(rule_ids)) != 4 or rule_ids != sorted(rule_ids):
            raise ValueError("escape hatch rows must contain four sorted rule ids")
        counts = {row.rule_id: row.count for row in self.escape_hatches}
        if self.total_escape_hatches != sum(counts.values()):
            raise ValueError("escape hatch total is inconsistent")
        expected = _compute_verdict(
            self.test_files_deleted,
            self.net_assertion_delta,
            counts,
            self.total_escape_hatches,
        )
        if self.verdict != expected:
            raise ValueError("verdict is inconsistent")
        return self


class DiffLintResult(SuccessResult[DiffLintData]):
    pass


class ProofPairInput(Strict):
    change_kind: Literal[
        "behavior_change", "bug_fix", "refactor_only", "test_only", "docs_only"
    ] = Field(
        description="Declared kind of change, selecting the required proof checks."
    )
    positive_test_added_or_updated: bool = Field(
        description="Whether a positive test was added or updated for the change."
    )
    negative_control_present: bool = Field(
        description="Whether a negative control accompanies the positive test."
    )
    negative_control_red_on_fault: bool | None = Field(
        description="Whether the negative control was observed failing on the fault; use null when unobserved."
    )
    net_assertion_delta: Annotated[int, Field(ge=-100000, le=100000)] = Field(
        description="Added minus removed assertions in the test diff."
    )
    escape_hatch_count: Annotated[int, Field(ge=0, le=10000)] = Field(
        description="Total declared skip, tautology, debugger, and bare-except escape hatches."
    )


class ProofPairData(Strict):
    complete: bool
    missing: Annotated[list[ProofGap], Field(max_length=5)]
    recommendation: Literal["merge_candidate", "add_proof_pair", "inspect_changes"]
    exempt_from_proof_pair: bool
    scope_note: Annotated[str, Field(max_length=200)]

    @model_validator(mode="after")
    def _consistent_recommendation(self):
        if self.complete != (len(self.missing) == 0):
            raise ValueError("completeness does not match missing checks")
        if len(set(self.missing)) != len(self.missing):
            raise ValueError("duplicate missing checks")
        if self.missing != sorted(self.missing, key=_CHECK_ORDER.index):
            raise ValueError("missing checks are out of canonical order")
        if self.complete and self.recommendation != "merge_candidate":
            raise ValueError("complete proof pair must be a merge candidate")
        if not self.complete and self.recommendation == "merge_candidate":
            raise ValueError("incomplete proof pair cannot be a merge candidate")
        return self


class ProofPairResult(SuccessResult[ProofPairData]):
    pass


TITLES = {
    LINT_TOOL: "Lint Test Diff Axioms",
    PROOF_TOOL: "Check Proof Pair",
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

EXAMPLES = {
    LINT_TOOL: {
        "diff": "\n".join(
            [
                "diff --git a/tests/test_example.py b/tests/test_example.py",
                "--- a/tests/test_example.py",
                "+++ b/tests/test_example.py",
                "+assert result == expected",
            ]
        )
    },
    PROOF_TOOL: {
        "change_kind": "behavior_change",
        "positive_test_added_or_updated": True,
        "negative_control_present": True,
        "negative_control_red_on_fault": True,
        "net_assertion_delta": 1,
        "escape_hatch_count": 0,
    },
}

TOOLS = {
    LINT_TOOL: (
        DiffLintInput,
        "Audit inert unified test-diff text with fixed line-prefix rules for assertion changes, test-file deletion, and four escape hatches. Caller text and paths are never echoed.",
        EXAMPLES[LINT_TOOL],
        DiffLintResult,
    ),
    PROOF_TOOL: (
        ProofPairInput,
        "Evaluate caller-declared positive-test, negative-control, assertion-delta, and escape-hatch flags against a fixed proof-pair policy. No tests are executed and no free text is accepted.",
        EXAMPLES[PROOF_TOOL],
        ProofPairResult,
    ),
}


def _is_test_path(path):
    if path.startswith(("a/", "b/")):
        path = path[2:]
    basename = path.rsplit("/", 1)[-1]
    return (
        path.startswith("tests/")
        or "/tests/" in path
        or "/test/" in path
        or path.startswith("test_")
        or "/test_" in path
        or basename.startswith("test_")
        or path.endswith("/test.py")
        or basename.endswith("_test.py")
        or basename.endswith(".test.ts")
        or basename.endswith(".test.tsx")
        or basename.endswith(".spec.ts")
        or basename.endswith(".spec.js")
    )


def _is_assertion(text):
    return (
        text.startswith("assert ")
        or text.startswith("assert(")
        or text.startswith("self.assert")
    )


def _segment_blocks(lines):
    git_separator = "diff --git "
    plain_separator = "--- "
    use_git = any(raw_line.rstrip("\r").startswith(git_separator) for raw_line in lines)
    separator = git_separator if use_git else plain_separator
    blocks = []
    current = None
    for raw_line in lines:
        line = raw_line.rstrip("\r")
        if line.startswith(separator):
            current = {
                "paths": [],
                "deleted": False,
                "added": [],
                "removed": [],
            }
            blocks.append(current)
            if use_git:
                current["paths"].extend(line[len(separator) :].split(" ")[:2])
            continue
        if current is None:
            continue
        if line.startswith("+++ ") and not line.startswith("+++ /dev/null"):
            path = line[4:]
            if path.startswith("b/"):
                path = path[2:]
            current["paths"].append(path)
        if not line.startswith(("+", "-")) and line.startswith("deleted file mode"):
            current["deleted"] = True
        if line.startswith("+++ /dev/null"):
            current["deleted"] = True
        if line.startswith("+") and not line.startswith("+++"):
            current["added"].append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            current["removed"].append(line[1:])
    return blocks, use_git


def _is_test_block(block):
    return any(_is_test_path(path) for path in block["paths"])


def _escape_count(added_lines, rule_id):
    count = 0
    for content in added_lines:
        text = content.strip()
        if rule_id == "skip_or_xfail_marker":
            matched = any(marker in text for marker in _SKIP_SUBSTRINGS)
        elif rule_id == "tautological_assert":
            matched = "".join(text.split()) in _TAUT_NORM
        elif rule_id == "pdb_or_breakpoint":
            matched = (
                "pdb.set_trace" in text
                or text.startswith("breakpoint(")
                or "import pdb" in text
            )
        else:
            matched = text.startswith("except:")
        if matched:
            count += 1
    return count


def _lint_diff(diff_text):
    lines = diff_text.split("\n")
    blocks, use_git = _segment_blocks(lines)
    if use_git:
        files_changed = len(blocks)
    else:
        files_changed = sum(
            1
            for raw_line in lines
            if raw_line.rstrip("\r").startswith("+++ ")
            and not raw_line.rstrip("\r").startswith("+++ /dev/null")
        )
    test_blocks = [block for block in blocks if _is_test_block(block)]
    added_lines = [content for block in test_blocks for content in block["added"]]
    removed_lines = [content for block in test_blocks for content in block["removed"]]
    assertions_added = sum(
        1 for content in added_lines if _is_assertion(content.strip())
    )
    assertions_removed = sum(
        1 for content in removed_lines if _is_assertion(content.strip())
    )
    counts = {rule_id: _escape_count(added_lines, rule_id) for rule_id in _RULE_IDS}
    total = sum(counts.values())
    test_files_deleted = sum(1 for block in test_blocks if block["deleted"])
    net_delta = assertions_added - assertions_removed
    return {
        "files_changed": files_changed,
        "test_files_touched": len(test_blocks),
        "test_files_deleted": test_files_deleted,
        "assertions_added": assertions_added,
        "assertions_removed": assertions_removed,
        "net_assertion_delta": net_delta,
        "escape_hatches": [
            {
                "rule_id": rule_id,
                "count": counts[rule_id],
                "severity": _EXPECTED_SEVERITY[rule_id],
                "note": _RULE_NOTES[rule_id],
            }
            for rule_id in _RULE_IDS
        ],
        "total_escape_hatches": total,
        "verdict": _compute_verdict(test_files_deleted, net_delta, counts, total),
        "lines_processed": len(lines),
    }


def _check_passes(check, args):
    if check == "positive_test":
        return args.positive_test_added_or_updated is True
    if check == "negative_control":
        return args.negative_control_present is True
    if check == "negative_control_verified_red":
        return args.negative_control_red_on_fault is True
    if check == "no_assertion_loss":
        return args.net_assertion_delta >= 0
    return args.escape_hatch_count == 0


def evaluate_proof_pair(args):
    required = _REQUIRED_BY_KIND[args.change_kind]
    missing = [
        check
        for check in _CHECK_ORDER
        if check in required and not _check_passes(check, args)
    ]
    complete = len(missing) == 0
    if (
        args.escape_hatch_count > 0
        or (
            "negative_control_verified_red" in required
            and args.negative_control_red_on_fault is False
        )
        or (args.net_assertion_delta < 0 and "no_assertion_loss" in required)
    ):
        recommendation = "inspect_changes"
    elif complete:
        recommendation = "merge_candidate"
    else:
        recommendation = "add_proof_pair"
    data = {
        "complete": complete,
        "missing": missing,
        "recommendation": recommendation,
        "exempt_from_proof_pair": args.change_kind == "docs_only",
        "scope_note": PROOF_PAIR_SCOPE_NOTE,
    }
    return ProofPairData.model_validate(data, strict=True).model_dump()


def _envelope(tool_version, data, limitations, basis, as_of_reason):
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": as_of_reason,
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {"basis": basis, "artifact_count": None},
        "status": "ok",
        "sources": [],
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": limitations,
        "pagination": {
            "next_cursor": None,
            "truncated": False,
            "count": 1,
            "total_count": 1,
        },
        "data": data,
    }


def execute(name: str, args, tool_version: str = "1.4.1") -> dict:
    if name not in TOOLS:
        from .content import InvalidRequest

        raise InvalidRequest()
    if isinstance(args, dict):
        args = TOOLS[name][0].model_validate(args)
    if name == LINT_TOOL:
        out = _envelope(
            tool_version,
            _lint_diff(args.diff),
            _DIFF_LIMITATIONS,
            "line-prefix static test-diff audit",
            "Static lint of caller-supplied inert diff text; no observation date",
        )
    else:
        out = _envelope(
            tool_version,
            evaluate_proof_pair(args),
            _PROOF_LIMITATIONS,
            "declared proof-pair policy table",
            "Fixed proof-pair policy evaluation; no observation date",
        )
    return TOOLS[name][3].model_validate(out, strict=True).model_dump()
