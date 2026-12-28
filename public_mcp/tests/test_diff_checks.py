"""Contract and behavioral tests for the unwired static diff-check tools."""

import ast
import inspect
import json
import logging
import time
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from public_mcp import diff_checks, registry
from public_mcp.content import InvalidRequest
from public_mcp.diff_checks import (
    DiffLintData,
    DiffLintInput,
    ProofPairData,
    ProofPairInput,
    execute,
)
from public_mcp.models import result_contract

LINT = "lint_test_diff_axioms"
PROOF = "check_proof_pair"
EXPECTED_ANNOTATIONS = {
    "read_only_hint": True,
    "destructive_hint": False,
    "idempotent_hint": True,
    "open_world_hint": False,
}
EXPECTED_LIMITATIONS = [
    "Static line-prefix heuristics on test diff text only; files are never read and diff content is never executed, parsed as code, or logged.",
    "Submitted diff text and file paths are never echoed in results; counts cover test-file blocks only unless noted.",
    "A clean verdict means only that these four static rules and assertion-count checks found no flagged pattern; it is not proof of correctness.",
]
SCOPE_NOTE = "Proof-pair completeness checks declared flags and counts only; it does not run tests or verify the diff itself."


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr("socket.socket", deny)
    monkeypatch.setattr("socket.create_connection", deny)
    monkeypatch.setattr("urllib.request.urlopen", deny)


def check_envelope(raw, result_model):
    assert raw["status"] == "ok"
    result_model.model_validate(raw, strict=True).model_dump()
    result_contract(result_model).validate_python(raw, strict=True).model_dump()
    assert len(json.dumps(raw, allow_nan=False).encode("utf-8")) < 480_000
    assert raw["schema_version"] == "1.0.0"
    assert raw["dataset_id"] is None
    assert raw["as_of"] is None
    assert raw["as_of_reason"]
    assert raw["sources"] == []
    assert raw["units"] == "published_text"
    assert raw["methodology_url"] == "https://caskeycoding.com/mcp"
    assert raw["methodology_url_reason"] is None
    assert raw["pagination"] == {
        "next_cursor": None,
        "truncated": False,
        "count": 1,
        "total_count": 1,
    }
    assert datetime.fromisoformat(raw["retrieved_at"]).tzinfo is not None
    assert datetime.fromisoformat(raw["snapshot_at"]).tzinfo is not None
    return raw


def lint(diff_text):
    args = DiffLintInput.model_validate({"diff": diff_text}, strict=True)
    return check_envelope(execute(LINT, args), diff_checks.DiffLintResult)


def proof(**changes):
    payload = {
        "change_kind": "behavior_change",
        "positive_test_added_or_updated": True,
        "negative_control_present": True,
        "negative_control_red_on_fault": True,
        "net_assertion_delta": 2,
        "escape_hatch_count": 0,
    }
    payload.update(changes)
    args = ProofPairInput.model_validate(payload, strict=True)
    raw = check_envelope(execute(PROOF, args), diff_checks.ProofPairResult)
    assert raw["data"]["scope_note"] == SCOPE_NOTE
    assert raw["limitations"] == [
        "Caller-declared proof flags are checked against a fixed policy table only; tests and negative controls are never executed by this server.",
        "merge_candidate means declared flags pass this checklist only and never authorizes merge or deploy by itself.",
    ]
    return raw


def counts_by_rule(data):
    return {row["rule_id"]: row["count"] for row in data["escape_hatches"]}


def valid_diff_data():
    return {
        "files_changed": 1,
        "test_files_touched": 1,
        "test_files_deleted": 0,
        "assertions_added": 2,
        "assertions_removed": 1,
        "net_assertion_delta": 1,
        "escape_hatches": [
            {
                "rule_id": "bare_except",
                "count": 0,
                "severity": "medium",
                "note": "Bare except note.",
            },
            {
                "rule_id": "pdb_or_breakpoint",
                "count": 0,
                "severity": "medium",
                "note": "Debugger note.",
            },
            {
                "rule_id": "skip_or_xfail_marker",
                "count": 0,
                "severity": "medium",
                "note": "Skip note.",
            },
            {
                "rule_id": "tautological_assert",
                "count": 0,
                "severity": "high",
                "note": "Tautology note.",
            },
        ],
        "total_escape_hatches": 0,
        "verdict": "clean",
        "lines_processed": 5,
    }


def valid_proof_data():
    return {
        "complete": True,
        "missing": [],
        "recommendation": "merge_candidate",
        "exempt_from_proof_pair": False,
        "scope_note": SCOPE_NOTE,
    }


def test_module_imports_and_calls_are_statically_inert():
    source = (Path(__file__).parents[1] / "diff_checks.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    top_imports = set()
    all_imports = set()
    forbidden_imports = {
        "re",
        "os",
        "sys",
        "subprocess",
        "logging",
        "socket",
        "urllib",
        "pathlib",
        "ast",
        "importlib",
        "statistics",
        "numpy",
    }
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            top_imports.add(("." * node.level) + (node.module or ""))
    assert top_imports == {"datetime", "typing", "pydantic", ".models"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = {alias.name.split(".")[0] for alias in node.names}
            all_imports.update(names)
            assert not names & forbidden_imports
        elif isinstance(node, ast.ImportFrom):
            imported = ("." * node.level) + (node.module or "")
            all_imports.add(imported)
            assert imported not in forbidden_imports
            if imported == ".content":
                assert node.col_offset > 0
                assert [alias.name for alias in node.names] == ["InvalidRequest"]
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in {
                    "open",
                    "eval",
                    "exec",
                    "compile",
                    "__import__",
                    "print",
                    "input",
                }
            elif isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {
                    "system",
                    "popen",
                    "run",
                    "Popen",
                    "call",
                    "check_output",
                    "set_trace",
                }
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert "correl" not in node.name.lower()
            assert "pearson" not in node.name.lower()
    assert all_imports <= {"datetime", "typing", "pydantic", ".models", ".content"}


def test_tool_contract_examples_and_registry_invariance():
    assert set(diff_checks.TOOLS) == {LINT, PROOF}
    assert diff_checks.TITLES == {
        LINT: "Lint Test Diff Axioms",
        PROOF: "Check Proof Pair",
    }
    assert list(inspect.signature(execute).parameters) == [
        "name",
        "args",
        "tool_version",
    ]
    assert inspect.signature(execute).parameters["tool_version"].default == "1.4.1"
    for name, (
        input_model,
        description,
        example,
        result_model,
    ) in diff_checks.TOOLS.items():
        assert description
        assert diff_checks.ANNOTATIONS[name] == EXPECTED_ANNOTATIONS
        args = input_model.model_validate(example, strict=True)
        raw = check_envelope(execute(name, args), result_model)
        assert raw["tool_version"] == "1.4.1"
        assert name not in registry.REGISTRY
        assert "atlas" not in name

    assert registry.VERSION == "1.4.1"
    assert registry.catalog_hash() == (
        "fdd9733c88ee408b6826a4fb3151640f94a154597152714bc55c81c21f19d9c2"
    )
    checked_in = json.loads(
        (Path(__file__).parents[1] / "generated" / "catalog.json").read_text(
            encoding="utf-8"
        )
    )
    assert checked_in == registry.generated_catalog()
    assert not set(diff_checks.TOOLS) & {tool["name"] for tool in checked_in["tools"]}


def test_canary_diff_counts_exactly_and_never_echoes_input():
    diff_text = "\n".join(
        [
            "diff --git a/tests/test_canarytokenalpha.py b/tests/test_canarytokenalpha.py",
            "index 0000000..1111111 100644",
            "--- a/tests/test_canarytokenalpha.py",
            "+++ b/tests/test_canarytokenalpha.py",
            "@@ -1 +1,2 @@",
            "+assert canarytokenbeta_value > 0",
            "+pytestmark = pytest.mark.skip  # canarytoken_gamma",
            "-assert canarytokendelta == 1",
        ]
    )
    raw = lint(diff_text)
    data = raw["data"]
    assert set(data) == {
        "files_changed",
        "test_files_touched",
        "test_files_deleted",
        "assertions_added",
        "assertions_removed",
        "net_assertion_delta",
        "escape_hatches",
        "total_escape_hatches",
        "verdict",
        "lines_processed",
    }
    assert data["files_changed"] == 1
    assert data["test_files_touched"] == 1
    assert data["test_files_deleted"] == 0
    assert data["assertions_added"] == 1
    assert data["assertions_removed"] == 1
    assert data["net_assertion_delta"] == 0
    assert data["total_escape_hatches"] == 1
    assert data["verdict"] == "review"
    assert data["lines_processed"] == 8
    assert counts_by_rule(data) == {
        "bare_except": 0,
        "pdb_or_breakpoint": 0,
        "skip_or_xfail_marker": 1,
        "tautological_assert": 0,
    }
    serialized = json.dumps(raw)
    for token in (
        "canarytokenalpha",
        "canarytokenbeta",
        "canarytoken_gamma",
        "canarytokendelta",
        "test_canary",
        "canarytokenalpha.py",
    ):
        assert token not in serialized
    assert raw["limitations"] == EXPECTED_LIMITATIONS


def test_both_tools_emit_no_logs_or_output(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    lint(
        "\n".join(
            [
                "diff --git a/tests/test_a.py b/tests/test_a.py",
                "+++ b/tests/test_a.py",
                "+assert True",
            ]
        )
    )
    lint(
        "\n".join(
            [
                "diff --git a/tests/test_a.py b/tests/test_a.py",
                "+++ b/tests/test_a.py",
                "+@pytest.mark.skip",
            ]
        )
    )
    proof()
    with pytest.raises(ValidationError):
        DiffLintInput.model_validate({"diff": ""}, strict=True)
    with pytest.raises(InvalidRequest):
        execute("drop_tables", {})
    assert caplog.records == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_assertion_counting_excludes_headers_context_and_non_test_blocks():
    diff_text = "\n".join(
        [
            "diff --git a/tests/test_x.py b/tests/test_x.py",
            "--- a/tests/assert.py",
            "+++ b/tests/test_a.py",
            "@@ -1 +1,3 @@",
            " assert untouched()",
            "+assert new_check()",
            "+assertion = 1",
            "+  assert  indented: True",
            "+# assert x",
            "-assert old_check()",
            "diff --git a/src/service.py b/src/service.py",
            "--- a/src/service.py",
            "+++ b/src/service.py",
            "+assert x == 1",
        ]
    )
    data = lint(diff_text)["data"]
    assert data["files_changed"] == 2
    assert data["test_files_touched"] == 1
    assert data["test_files_deleted"] == 0
    assert data["assertions_added"] == 2
    assert data["assertions_removed"] == 1
    assert data["net_assertion_delta"] == 1
    assert data["total_escape_hatches"] == 0
    assert data["verdict"] == "clean"
    assert data["lines_processed"] == 14


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/tests_foo/bar.py", False),
        ("src/test_utils.py", True),
        ("contest.py", False),
        ("tests/test_a.py", True),
        ("app/foo_test.py", True),
        ("src/components/X.test.tsx", True),
        ("contest/test.py", True),
        ("a/tests/test_a.py", True),
        ("b/src/component.spec.ts", True),
        ("src/component.spec.js", True),
        ("src/component.test.ts", True),
        ("src/contest.py", False),
    ],
)
def test_test_path_predicate(path, expected):
    assert diff_checks._is_test_path(path) is expected


def test_plain_diff_fallback_uses_file_header_blocks():
    diff_text = "\n".join(
        [
            "--- a/tests/test_a.py",
            "+++ b/tests/test_a.py",
            "+assert one()",
            "--- a/src/a.py",
            "+++ b/src/a.py",
            "+assert ignored()",
        ]
    )
    data = lint(diff_text)["data"]
    assert data["files_changed"] == 2
    assert data["test_files_touched"] == 1
    assert data["assertions_added"] == 1
    assert data["assertions_removed"] == 0
    assert data["net_assertion_delta"] == 1
    assert data["lines_processed"] == 6


def test_clean_diff_has_four_sorted_rows_and_fixed_metadata():
    diff_text = "\n".join(
        [
            "diff --git a/tests/test_clean.py b/tests/test_clean.py",
            "--- a/tests/test_clean.py",
            "+++ b/tests/test_clean.py",
            "@@ -0,0 +1 @@",
            "+assert value == 1",
        ]
    )
    raw = lint(diff_text)
    data = raw["data"]
    assert data["verdict"] == "clean"
    assert data["total_escape_hatches"] == 0
    assert [row["rule_id"] for row in data["escape_hatches"]] == [
        "bare_except",
        "pdb_or_breakpoint",
        "skip_or_xfail_marker",
        "tautological_assert",
    ]
    assert [row["severity"] for row in data["escape_hatches"]] == [
        "medium",
        "medium",
        "medium",
        "high",
    ]
    assert [row["count"] for row in data["escape_hatches"]] == [0, 0, 0, 0]
    assert all(row["note"] for row in data["escape_hatches"])
    other = lint(
        "\n".join(
            [
                "diff --git a/tests/test_other.py b/tests/test_other.py",
                "+++ b/tests/test_other.py",
                "+assert other_value == 2",
            ]
        )
    )
    assert [row["note"] for row in data["escape_hatches"]] == [
        row["note"] for row in other["data"]["escape_hatches"]
    ]


@pytest.mark.parametrize(
    ("added_lines", "expected_counts", "expected_added", "expected_verdict"),
    [
        (
            ['+@pytest.mark.skip("reason")', "+@pytest.mark.skipif(flag)"],
            {
                "bare_except": 0,
                "pdb_or_breakpoint": 0,
                "skip_or_xfail_marker": 2,
                "tautological_assert": 0,
            },
            0,
            "review",
        ),
        (
            ["+assert True", "+self.assertTrue(True)"],
            {
                "bare_except": 0,
                "pdb_or_breakpoint": 0,
                "skip_or_xfail_marker": 0,
                "tautological_assert": 2,
            },
            2,
            "high_risk",
        ),
        (
            ["+pdb.set_trace()", "+breakpoint()"],
            {
                "bare_except": 0,
                "pdb_or_breakpoint": 2,
                "skip_or_xfail_marker": 0,
                "tautological_assert": 0,
            },
            0,
            "review",
        ),
        (
            ["+except:", "+except Exception:"],
            {
                "bare_except": 1,
                "pdb_or_breakpoint": 0,
                "skip_or_xfail_marker": 0,
                "tautological_assert": 0,
            },
            0,
            "review",
        ),
    ],
)
def test_escape_hatches_and_verdicts(
    added_lines, expected_counts, expected_added, expected_verdict
):
    diff_text = "\n".join(
        [
            "diff --git a/tests/test_rules.py b/tests/test_rules.py",
            "+++ b/tests/test_rules.py",
            *added_lines,
        ]
    )
    data = lint(diff_text)["data"]
    assert counts_by_rule(data) == expected_counts
    assert sum(expected_counts.values()) == data["total_escape_hatches"]
    assert data["assertions_added"] == expected_added
    assert data["verdict"] == expected_verdict


def test_deleted_test_file_is_high_risk_and_devnull_is_not_an_added_line():
    diff_text = "\n".join(
        [
            "diff --git a/tests/test_gone.py b/tests/test_gone.py",
            "deleted file mode 100644",
            "--- a/tests/test_gone.py",
            "+++ /dev/null",
            "-assert old()",
        ]
    )
    data = lint(diff_text)["data"]
    assert data["files_changed"] == 1
    assert data["test_files_touched"] == 1
    assert data["test_files_deleted"] == 1
    assert data["assertions_added"] == 0
    assert data["assertions_removed"] == 1
    assert data["net_assertion_delta"] == -1
    assert data["total_escape_hatches"] == 0
    assert data["verdict"] == "high_risk"
    assert data["lines_processed"] == 5


def test_assertion_loss_without_file_deletion_is_high_risk():
    diff_text = "\n".join(
        [
            "diff --git a/tests/test_loss.py b/tests/test_loss.py",
            "--- a/tests/test_loss.py",
            "+++ b/tests/test_loss.py",
            "-assert old_one()",
            "-assert old_two()",
        ]
    )
    data = lint(diff_text)["data"]
    assert data["test_files_deleted"] == 0
    assert data["assertions_added"] == 0
    assert data["assertions_removed"] == 2
    assert data["net_assertion_delta"] == -2
    assert data["verdict"] == "high_risk"


def test_non_test_file_deletion_is_not_a_test_deletion():
    diff_text = "\n".join(
        [
            "diff --git a/src/foo.py b/src/foo.py",
            "deleted file mode 100644",
            "--- a/src/foo.py",
            "+++ /dev/null",
            "-assert old()",
        ]
    )
    data = lint(diff_text)["data"]
    assert data["files_changed"] == 1
    assert data["test_files_touched"] == 0
    assert data["test_files_deleted"] == 0
    assert data["assertions_added"] == 0
    assert data["assertions_removed"] == 0
    assert data["net_assertion_delta"] == 0
    assert data["verdict"] == "clean"


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data.update(net_assertion_delta=0),
        lambda data: data.update(total_escape_hatches=1),
        lambda data: data["escape_hatches"].pop(),
        lambda data: data["escape_hatches"].reverse(),
        lambda data: data.update(verdict="high_risk"),
        lambda data: data.update(test_files_deleted=1),
        lambda data: data.update(test_files_touched=0, test_files_deleted=1),
    ],
)
def test_diff_data_rejects_inconsistent_models(change):
    data = valid_diff_data()
    change(data)
    with pytest.raises(ValidationError):
        DiffLintData.model_validate(data, strict=True)


def test_diff_data_rejects_verdict_inconsistent_with_test_deletion():
    data = valid_diff_data()
    data.update(test_files_deleted=1, verdict="clean")
    with pytest.raises(ValidationError):
        DiffLintData.model_validate(data, strict=True)


def test_escape_hatch_row_rejects_wrong_severity():
    data = valid_diff_data()
    data["escape_hatches"][0]["severity"] = "high"
    with pytest.raises(ValidationError):
        DiffLintData.model_validate(data, strict=True)


def test_diff_input_size_and_line_boundaries():
    exact = ("a" * 99 + "\n") * 118 + "b" * 200
    assert len(exact) == 12000
    DiffLintInput.model_validate({"diff": exact}, strict=True)
    DiffLintInput.model_validate({"diff": "\n".join(["+x"] * 800)}, strict=True)
    DiffLintInput.model_validate({"diff": "+" + "a" * 1999}, strict=True)
    for invalid in (
        "",
        "a" * 12001,
        "\n".join(["+x"] * 801),
        "+" + "a" * 2000,
    ):
        with pytest.raises(ValidationError):
            DiffLintInput.model_validate({"diff": invalid}, strict=True)


def test_line_accounting_splits_only_on_newline_and_strips_carriage_returns():
    diff_text = "\r\n".join(
        [
            "diff --git a/tests/test_crlf.py b/tests/test_crlf.py",
            "+++ b/tests/test_crlf.py",
            "+assert value",
        ]
    )
    assert lint(diff_text)["data"]["lines_processed"] == 3
    assert lint("+x\u2028+y")["data"]["lines_processed"] == 1


@pytest.mark.parametrize(
    "diff_text",
    [
        ("a" * 99 + "\n") * 118 + "b" * 200,
        ("+diff --git " + "a" * 20 + "\n") * 300,
        ("+assert " + "a" * 100 + "\n") * 100,
    ],
)
def test_pathological_valid_diffs_complete_quickly(diff_text):
    assert len(diff_text) <= 12000
    start = time.perf_counter()
    lint(diff_text)
    assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize(
    ("change_kind", "overrides", "expected_exempt"),
    [
        ("behavior_change", {}, False),
        ("bug_fix", {}, False),
        (
            "refactor_only",
            {
                "negative_control_present": False,
                "negative_control_red_on_fault": None,
                "net_assertion_delta": 0,
            },
            False,
        ),
        (
            "test_only",
            {
                "negative_control_present": False,
                "negative_control_red_on_fault": None,
                "net_assertion_delta": 0,
            },
            False,
        ),
        (
            "docs_only",
            {
                "positive_test_added_or_updated": False,
                "negative_control_present": False,
                "negative_control_red_on_fault": False,
                "net_assertion_delta": -5,
            },
            True,
        ),
    ],
)
def test_proof_pair_complete_policy_table(change_kind, overrides, expected_exempt):
    data = proof(change_kind=change_kind, **overrides)["data"]
    assert data["complete"] is True
    assert data["missing"] == []
    assert data["recommendation"] == "merge_candidate"
    assert data["exempt_from_proof_pair"] is expected_exempt


@pytest.mark.parametrize(
    ("change_kind", "overrides", "expected_missing", "expected_recommendation"),
    [
        (
            "behavior_change",
            {"positive_test_added_or_updated": False},
            ["positive_test"],
            "add_proof_pair",
        ),
        (
            "bug_fix",
            {
                "negative_control_present": False,
                "negative_control_red_on_fault": None,
            },
            ["negative_control", "negative_control_verified_red"],
            "add_proof_pair",
        ),
        (
            "behavior_change",
            {"negative_control_red_on_fault": False},
            ["negative_control_verified_red"],
            "inspect_changes",
        ),
        (
            "bug_fix",
            {"net_assertion_delta": -1},
            ["no_assertion_loss"],
            "inspect_changes",
        ),
        (
            "behavior_change",
            {
                "positive_test_added_or_updated": False,
                "escape_hatch_count": 1,
            },
            ["positive_test", "no_escape_hatches"],
            "inspect_changes",
        ),
        (
            "refactor_only",
            {
                "positive_test_added_or_updated": False,
                "negative_control_present": False,
                "negative_control_red_on_fault": None,
                "net_assertion_delta": 0,
            },
            ["positive_test"],
            "add_proof_pair",
        ),
        (
            "test_only",
            {
                "positive_test_added_or_updated": False,
                "negative_control_present": False,
                "negative_control_red_on_fault": None,
                "net_assertion_delta": 0,
            },
            ["positive_test"],
            "add_proof_pair",
        ),
        (
            "docs_only",
            {
                "positive_test_added_or_updated": False,
                "negative_control_present": False,
                "negative_control_red_on_fault": False,
                "net_assertion_delta": -5,
                "escape_hatch_count": 2,
            },
            ["no_escape_hatches"],
            "inspect_changes",
        ),
    ],
)
def test_proof_pair_gap_order_and_recommendation_priority(
    change_kind, overrides, expected_missing, expected_recommendation
):
    data = proof(change_kind=change_kind, **overrides)["data"]
    assert data["complete"] is False
    assert data["missing"] == expected_missing
    assert data["recommendation"] == expected_recommendation
    assert data["exempt_from_proof_pair"] is (change_kind == "docs_only")


def test_evaluate_proof_pair_returns_validated_fixed_data():
    args = ProofPairInput.model_validate(
        {
            "change_kind": "refactor_only",
            "positive_test_added_or_updated": True,
            "negative_control_present": False,
            "negative_control_red_on_fault": None,
            "net_assertion_delta": 0,
            "escape_hatch_count": 0,
        },
        strict=True,
    )
    data = diff_checks.evaluate_proof_pair(args)
    ProofPairData.model_validate(data, strict=True)
    assert data == {
        "complete": True,
        "missing": [],
        "recommendation": "merge_candidate",
        "exempt_from_proof_pair": False,
        "scope_note": SCOPE_NOTE,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("positive_test_added_or_updated", 1),
        ("negative_control_present", "true"),
        ("negative_control_red_on_fault", 0),
        ("change_kind", "unknown_kind"),
        ("escape_hatch_count", -1),
        ("net_assertion_delta", 100001),
    ],
)
def test_proof_pair_input_rejects_wrong_types_and_ranges(field, value):
    payload = {
        "change_kind": "behavior_change",
        "positive_test_added_or_updated": True,
        "negative_control_present": True,
        "negative_control_red_on_fault": True,
        "net_assertion_delta": 2,
        "escape_hatch_count": 0,
    }
    payload[field] = value
    with pytest.raises(ValidationError):
        ProofPairInput.model_validate(payload, strict=True)


@pytest.mark.parametrize("extra", [{"diff": "text"}, {"notes": "free text"}])
def test_proof_pair_input_forbids_free_text(extra):
    payload = {
        "change_kind": "behavior_change",
        "positive_test_added_or_updated": True,
        "negative_control_present": True,
        "negative_control_red_on_fault": True,
        "net_assertion_delta": 2,
        "escape_hatch_count": 0,
        **extra,
    }
    with pytest.raises(ValidationError):
        ProofPairInput.model_validate(payload, strict=True)


def test_proof_pair_input_requires_every_field():
    payload = {
        "change_kind": "behavior_change",
        "positive_test_added_or_updated": True,
        "negative_control_present": True,
        "negative_control_red_on_fault": True,
        "net_assertion_delta": 2,
        "escape_hatch_count": 0,
    }
    for field in payload:
        incomplete = dict(payload)
        del incomplete[field]
        with pytest.raises(ValidationError):
            ProofPairInput.model_validate(incomplete, strict=True)


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data.update(missing=["positive_test"]),
        lambda data: data.update(
            complete=False,
            missing=["no_assertion_loss", "positive_test"],
            recommendation="add_proof_pair",
        ),
        lambda data: data.update(recommendation="add_proof_pair"),
        lambda data: data.update(
            complete=False,
            missing=["positive_test", "positive_test"],
            recommendation="add_proof_pair",
        ),
    ],
)
def test_proof_data_rejects_inconsistent_models(change):
    data = valid_proof_data()
    change(data)
    with pytest.raises(ValidationError):
        ProofPairData.model_validate(data, strict=True)


def test_execute_rejects_unknown_tool_without_echoing_the_name():
    with pytest.raises(InvalidRequest) as caught:
        execute("drop_tables", {})
    assert caught.value.args == ()
