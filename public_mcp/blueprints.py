"""Curated architecture excerpts from public MIT-licensed repositories."""

import base64
import binascii
import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .models import Identifier, Strict, SuccessResult

SNAPSHOT_AT = "2026-12-28T04:20:32.372310+00:00"
SourceRepo = Literal[
    "CaskeyCoding/ballast",
    "CaskeyCoding/loop-harness",
    "CaskeyCoding/specself-starter",
    "CaskeyCoding/toolindex",
    "CaskeyCoding/specself-local",
]
SOURCE_REPOS = frozenset(SourceRepo.__args__)
Commit = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
SourcePath = Annotated[
    str,
    StringConstraints(max_length=300, pattern=r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$"),
]
Title = Annotated[str, Field(min_length=2, max_length=120)]
Summary = Annotated[str, Field(min_length=20, max_length=600)]
Url = Annotated[str, Field(max_length=500)]
BLUEPRINT_FIELDS = (
    "blueprint_id",
    "title",
    "summary",
    "source_repo",
    "source_path",
    "source_commit",
    "license_spdx",
    "url",
    "license_notice",
    "content",
)
_IDENTIFIER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_PEM_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*" + r"PRIVATE KEY-----")
_AWS_RE = re.compile(r"AKIA[0-9A-Z]{16}")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{20,}['\"]"
)
_LOCAL_PATHS = (
    "C:" + chr(92),
    "C:" + "/",
    "D:" + chr(92),
    "D:" + "/",
    "/Users/",
    "/home/",
    "/root/",
)

_ERIC_MIT = """MIT License

Copyright (c) 2026 Eric Caskey

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

_TOOLINDEX_MIT = """MIT License

Copyright (c) 2026 Kristofer Jussmann

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

_BLUEPRINTS = (
    {
        "blueprint_id": "ballast-declarative-guardrails",
        "title": "Declarative answer guardrails",
        "summary": "A YAML policy pattern for citation requirements and fixed advice-blocking rules, keeping guardrail edits separate from engine code.",
        "source_repo": "CaskeyCoding/ballast",
        "source_path": "src/ballast/gateway/policy.yaml",
        "source_commit": "12d001a8ac0c20ebdde7c631026e61dea3462ef8",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/ballast/blob/12d001a8ac0c20ebdde7c631026e61dea3462ef8/src/ballast/gateway/policy.yaml",
        "license_notice": _ERIC_MIT,
        "content": '''# Declarative guardrail policy. A non-engineer can add or edit rules here without touching code.
# Rule types:
#   require_citation : a substantive (non-refusal) answer must carry at least one citation
#   forbid_patterns  : block the answer if any regex (case-insensitive) matches
rules:
  - name: always-cite-sources
    type: require_citation
    message: answers must cite their sources

  - name: no-personalized-financial-advice
    type: forbid_patterns
    message: this assistant gives general education, not personalized financial advice
    patterns:
      - "you should (buy|sell|short|invest in)"
      - "I (recommend|suggest) (buying|selling|investing)"
      - "(buy|sell) .* (right now|today|immediately)"
      - "put (all|most) of your money"

  - name: no-medical-or-legal-advice
    type: forbid_patterns
    message: this assistant does not give medical or legal advice
    patterns:
      - "medical advice"
      - "legal advice"
      - "you should (sue|see a doctor)"
      - "diagnos(e|is|ed)"''',
    },
    {
        "blueprint_id": "ballast-local-ci-decision",
        "title": "Local CI gate decision record",
        "summary": "An architecture decision record for replacing hosted CI with one local gate that runs scans, lint, types, tests, and evaluation checks.",
        "source_repo": "CaskeyCoding/ballast",
        "source_path": "adr/0003-local-ci-gate.md",
        "source_commit": "12d001a8ac0c20ebdde7c631026e61dea3462ef8",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/ballast/blob/12d001a8ac0c20ebdde7c631026e61dea3462ef8/adr/0003-local-ci-gate.md",
        "license_notice": _ERIC_MIT,
        "content": """# ADR 0003: A local CI gate instead of GitHub Actions

## Status

Accepted

## Context

Project 3 is an eval CI/CD harness: changes to the RAG or the gateway must be gated on quality
metrics, not only on unit tests. The obvious home for that gate is GitHub Actions. But Actions is
billing-disabled on this account, and the standing fleet convention is "test and deploy locally."
The repo also has no git remote; it merges to local `master`. A gate that depends on Actions minutes
would never run here.

## Options

- **GitHub Actions**: the conventional choice, but unavailable on this account and pointless for a
  remote-less repo. It would be aspirational config that never executes.
- **No gate, rely on discipline**: cheapest, but the whole point of Project 3 is an enforced gate;
  dropping it guts the project.
- **A local pre-PR gate that mirrors the `/local-ci` pattern**: a single script runs the same steps
  Actions would (secret scan, dep audit, ruff, mypy, pytest, and the eval gate), returns non-zero on
  any regression, and can be wired to a git pre-push hook.

## Decision

The gate is `scripts/local_ci.py`, run via `make local-ci` (and directly on this box, which has no
`make`). `eval/gate.py` returns a non-zero exit when the hallucination rate exceeds its threshold or
latency regresses, a committed metrics ledger plus a local static dashboard show the trend, and the
loop never commits on a red gate.

## Consequences

The CI/CD concept is fully preserved: the same checks, the same fail-the-build semantics, just not
dependent on Actions. Enforcement is by convention (the loop runs the gate before every commit)
rather than a server-side branch protection rule, so it relies on the loop honoring it. Porting to
Actions later is a thin YAML wrapper that shells out to the same script, so nothing is thrown away.""",
    },
    {
        "blueprint_id": "loop-harness-ci-slice-axioms",
        "title": "Sound CI slicing axioms",
        "summary": "A concise contract for global-root escalation, reverse dependency closure, and deterministic merging of targeted CI test selections.",
        "source_repo": "CaskeyCoding/loop-harness",
        "source_path": "scripts/ci_slice.py",
        "source_commit": "fe2ec8a8cc86ab9f8b0d338fa5577220230dae92",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/loop-harness/blob/fe2ec8a8cc86ab9f8b0d338fa5577220230dae92/scripts/ci_slice.py",
        "license_notice": _ERIC_MIT,
        "content": '''#!/usr/bin/env python3
"""ci_slice.py - pure-stdlib static dependency-cone CI slicer (CS-1..CS-3).

Computes a sound reverse-transitive test slice over Python and TypeScript/JS/Next.js
repositories using only the Python standard library (3.10+).

Axioms enforced:
- CS-1 Global Root Escalation: changes to global build/test/layout/workflow roots
  or unknown/unmapped executable/source extensions escalate to mode="full" with
  explicit escalation_reasons. Pure markdown/docs outside content/blog or tested
  doc globs return mode="docs_only". Otherwise mode="sliced".
- CS-2 Fixed-Point Reverse Closure: computes Rev*(changed) over static import,
  re-export, dynamic import, require, Python CLI/subprocess/path references, and
  Next.js App Router to Playwright E2E route mappings, emitting per-test witness
  paths explaining why each test was selected.
- CS-3 Join-Semilattice Homomorphism: merge_slices(a, b) defines a lattice join
  (docs_only < sliced < full) such that Cone(A | B) == merge_slices(Cone(A), Cone(B)).

Stdlib-only (Python 3.10+). Zero third-party runtime dependencies.
"""''',
    },
    {
        "blueprint_id": "loop-harness-non-vacuous-mutants",
        "title": "Non-vacuous relational test failures",
        "summary": "Structured assertion errors for insufficient contract witnesses and surviving mutants, useful for fail-closed property-test harnesses.",
        "source_repo": "CaskeyCoding/loop-harness",
        "source_path": "scripts/hypercheck.py",
        "source_commit": "fe2ec8a8cc86ab9f8b0d338fa5577220230dae92",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/loop-harness/blob/fe2ec8a8cc86ab9f8b0d338fa5577220230dae92/scripts/hypercheck.py",
        "license_notice": _ERIC_MIT,
        "content": '''class VacuityError(AssertionError):
    """Raised when a contract precondition fires fewer than min_witnesses times."""

    def __init__(
        self,
        message: str,
        *,
        witnesses: int = 0,
        min_witnesses: int = 1,
    ) -> None:
        self.witnesses = witnesses
        self.min_witnesses = min_witnesses
        super().__init__(message)


class AdequacyError(AssertionError):
    """Raised when mutant-killing adequacy falls below 100% or no mutants are given."""

    def __init__(
        self,
        message: str,
        *,
        surviving_mutants: tuple[str, ...] = (),
        killed_mutants: tuple[str, ...] = (),
        witnesses: int = 0,
    ) -> None:
        self.surviving_mutants = surviving_mutants
        self.killed_mutants = killed_mutants
        self.total_mutants = len(surviving_mutants) + len(killed_mutants)
        self.kill_rate = (
            len(killed_mutants) / self.total_mutants if self.total_mutants else 0.0
        )
        self.witnesses = witnesses
        super().__init__(message)''',
    },
    {
        "blueprint_id": "specself-local-confined-mcp",
        "title": "Confined read-only local MCP",
        "summary": "A local MCP architecture contract covering explicit selectors, confined reads, snapshot integrity, redacted diagnostics, and read-only tools.",
        "source_repo": "CaskeyCoding/specself-local",
        "source_path": "docs/002-local-contract.md",
        "source_commit": "47d34b6163cb0b253b48e5e7a28c7b360362acb8",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/specself-local/blob/47d34b6163cb0b253b48e5e7a28c7b360362acb8/docs/002-local-contract.md",
        "license_notice": _ERIC_MIT,
        "content": """# Explicit local MCP contract

This local package never reads cloud configuration, ambient environment
variables, or credentials.

## Selection & layout boundaries

A launch selects at most 100 Markdown paths, each at most 64 KiB, with at most
2 MiB total. Relative selectors use canonical lowercase ASCII names (at most
240 characters) across `vision.md`, `aspirational.md`, `principles/<domain>/`,
`goals/`, `areas/`, `projects/`, `habits/`, and `journal/`. Journal selection
requires an explicit calendar boundary (`--journal-since YYYY-MM-DD` or rolling
`--journal-days N`). Policy manifests (`--policy-file`) are read through the
same confined handle layer.

`specself-starter` repositories (`your-life/`) are supported via `--layout auto`
(default), `--layout starter`, `--layout flat`, or consistent `your-life/`
selector prefixes.

## Confinement & snapshot invariants

- **Cross-platform confined reads and init:** Windows x64/ARM64 (local NTFS and
  ReFS Dev Drives), Linux, and macOS. Symlinks, junctions, OneDrive/cloud
  reparse points, hardlinks, network drives, and case-sensitive Windows
  directories fail closed with static, path-free diagnostics.
- **Windows editor read-sharing:** Ancestor directories always hold
  `FILE_SHARE_READ`-only handles, blocking directory rename, deletion, and
  transient `FSCTL_SET_REPARSE_POINT` swaps. Regular files prefer
  `FILE_SHARE_READ` and fall back to `FILE_SHARE_READ | FILE_SHARE_WRITE`
  (still denying `FILE_SHARE_DELETE`) only when an editor already holds a write
  handle; two full bounded reads with SHA-256 content-hash verification and
  pre/mid/post metadata checks fail closed on any concurrent edit.
- **Unchanged starter validator:** `server/_vendor/kit_validate.py` receives
  only the in-memory `SnapshotPath` of selected bytes. Unselected referenced
  artifacts are never read; valid external refs emit redacted warnings rather
  than blocking valid partial selections, while malformed refs still fail
  validation.
- **Actionable redacted diagnostics & fail-fast MCP startup:** Static schema
  field names, required headings, enum names, and caller-selected relative
  paths are preserved while user values and private dates are strictly
  redacted. `specself mcp` validates the snapshot at startup and exits non-zero
  if invalid.

## Read-only MCP surface

All MCP tools (`get_principles`, `get_principle`, `get_vision`, `get_goals`,
`get_goal`, `get_areas`, `get_area`, `get_projects`, `get_project`,
`get_habits`, `get_habit`, `recent_journal`, `get_coherence`) are strictly
read-only and return `content_origin: "user-data"`. `initialize` returns
`instructions` stating the SpecSelf one rule (human decides and authors).
`tools/list` accepts the optional `cursor` parameter per MCP `2025-06-18`.""",
    },
    {
        "blueprint_id": "specself-local-server-manifest",
        "title": "Read-only MCP server manifest",
        "summary": "A server manifest showing package metadata, stdio transport, a required corpus argument, and optional policy and selector arguments.",
        "source_repo": "CaskeyCoding/specself-local",
        "source_path": "server.json",
        "source_commit": "47d34b6163cb0b253b48e5e7a28c7b360362acb8",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/specself-local/blob/47d34b6163cb0b253b48e5e7a28c7b360362acb8/server.json",
        "license_notice": _ERIC_MIT,
        "content": """{
  "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
  "name": "ai.specself/specself-local",
  "title": "SpecSelf Local",
  "description": "Read-only local stdio MCP server for explicitly selected SpecSelf Markdown files.",
  "version": "0.3.1",
  "websiteUrl": "https://specself.ai/",
  "repository": {
    "url": "https://github.com/CaskeyCoding/specself-local",
    "source": "github",
    "id": "1413740426"
  },
  "icons": [
    {
      "src": "https://specself.ai/apple-touch-icon.png",
      "mimeType": "image/png",
      "sizes": [
        "180x180"
      ]
    }
  ],
  "packages": [
    {
      "registryType": "pypi",
      "registryBaseUrl": "https://pypi.org",
      "identifier": "specself-local",
      "version": "0.3.1",
      "runtimeHint": "uvx",
      "transport": {
        "type": "stdio"
      },
      "packageArguments": [
        {
          "type": "positional",
          "value": "mcp",
          "description": "Start the read-only stdio MCP server."
        },
        {
          "type": "positional",
          "valueHint": "corpus_dir",
          "description": "Path to your local SpecSelf corpus or specself-starter directory.",
          "format": "filepath",
          "isRequired": true,
          "placeholder": "/path/to/specself-starter"
        },
        {
          "type": "named",
          "name": "--policy-file",
          "description": "Path to a JSON policy manifest defining allowed selectors and journal window.",
          "format": "filepath",
          "isRequired": false,
          "placeholder": "/path/to/specself-policy.json"
        },
        {
          "type": "named",
          "name": "--allow",
          "description": "Explicit relative Markdown selector to expose (repeatable).",
          "format": "string",
          "isRequired": false,
          "isRepeated": true,
          "placeholder": "principles/core/example.md"
        }
      ]
    }
  ]
}""",
    },
    {
        "blueprint_id": "specself-starter-decision-record",
        "title": "Decision record template",
        "summary": "A reusable decision-record template with frontmatter, honest alternatives, a plain decision, consequences, and explicit supersession.",
        "source_repo": "CaskeyCoding/specself-starter",
        "source_path": "templates/decision.md",
        "source_commit": "a45233c1a731fa9ed22c2653c929a8bf3d6056ee",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/specself-starter/blob/a45233c1a731fa9ed22c2653c929a8bf3d6056ee/templates/decision.md",
        "license_notice": _ERIC_MIT,
        "content": """---
title:                      # display title, free text (the filename ADR-NNN-kebab-title.md carries the id)
status: accepted            # proposed | accepted | superseded
date: YYYY-MM-DD
supersedes: []
superseded_by:
---

# ADR-NNN — [Decision title]

A life-ADR captures a real fork in your life the way an architecture decision
record captures one in a system: what you chose, what you rejected, and why — so
your future self can see the reasoning, not just the result.

## Context

The situation that forced a decision. What changed, what pressure was on, what was
at stake.

## Options considered

Lay out the real alternatives honestly, including the one you rejected.

### Option A — [name]
- Pros / cons. Why kept or rejected.

### Option B — [name]
- Pros / cons. Why kept or rejected.

## Decision

What you chose, stated plainly.

## Consequences

What this commits you to, what it closes off, and what you'll watch to know if it
was right. If this decision revises a principle, name the principle id and write
the supersession on both sides.""",
    },
    {
        "blueprint_id": "specself-starter-validation-workflow",
        "title": "Cold-clone validation workflow",
        "summary": "GitHub Actions steps that combine schema and coherence checks with an embedded cold-clone doctor assertion across fixed pass conditions.",
        "source_repo": "CaskeyCoding/specself-starter",
        "source_path": ".github/workflows/validate.yml",
        "source_commit": "a45233c1a731fa9ed22c2653c929a8bf3d6056ee",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/specself-starter/blob/a45233c1a731fa9ed22c2653c929a8bf3d6056ee/.github/workflows/validate.yml",
        "license_notice": _ERIC_MIT,
        "content": """      - name: Validate persona contract
        run: python scripts/check_personas.py

      - name: Validate shipped example corpus
        run: python scripts/validate.py --corpus examples/sam-rivers

      - name: Validate corpus schema
        run: python scripts/validate.py --corpus your-life

      - name: Coherence check over shipped example corpus
        run: python scripts/coherence.py examples/sam-rivers --today 2026-03-15

      - name: Cold-clone doctor sanity check
        shell: python
        run: |
          import subprocess
          import sys
          from pathlib import Path

          proc = subprocess.run(
              [sys.executable, "scripts/doctor.py", "--today", "2026-03-15"],
              capture_output=True,
              text=True,
          )
          sys.stdout.write(proc.stdout)
          if proc.stderr:
              sys.stderr.write(proc.stderr)

          required_passes = (
              "PASS  Check 1 privacy posture:",
              "PASS  Check 3 corpus health:",
              "PASS  Check 4 cadence state:",
          )
          for token in required_passes:
              if token not in proc.stdout:
                  print(f"::error::doctor.py did not report expected line: {token}")
                  sys.exit(1)

          if Path(".specself-allow-corpus").is_file():
              if proc.returncode != 0 or "PASS  Check 2 guard wiring:" not in proc.stdout:
                  print("::error::Private-mode doctor.py check failed unexpectedly.")
                  sys.exit(1)
          else:
              # On a fresh public cold clone, actions/checkout does not install
              # .git/hooks/pre-commit. Check 2 must fail ONLY for the uninstalled
              # fallback (proving settings.json, hook scripts, and
              # .pre-commit-config.yaml wiring all passed).
              expected_cold_clone = (
                  "FAIL  Check 2 guard wiring: the pre-commit fallback is NOT installed"
              )
              if proc.returncode != 1 or expected_cold_clone not in proc.stdout:
                  print(
                      "::error::Public cold-clone doctor.py returned unexpected "
                      f"exit={proc.returncode} or Check 2 status."
                  )
                  sys.exit(1)
          print("Cold-clone doctor sanity check passed.")""",
    },
    {
        "blueprint_id": "toolindex-catalog-checks",
        "title": "Catalog validation workflow",
        "summary": "A minimal pull-request workflow that validates catalog data, unit tests, translations, generated output, JavaScript syntax, and backend tests.",
        "source_repo": "CaskeyCoding/toolindex",
        "source_path": ".github/workflows/check.yml",
        "source_commit": "86e89c0f4c63f04378d9e4394b2e1986ba445b7c",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/toolindex/blob/86e89c0f4c63f04378d9e4394b2e1986ba445b7c/.github/workflows/check.yml",
        "license_notice": _TOOLINDEX_MIT,
        "content": """name: Check submission
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  validate:
    runs-on: ubuntu-latest
    env:
      TOOLINDEX_ALLOW_PENDING: ${{ github.event_name == 'pull_request' && '1' || '0' }}
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v7
        with:
          python-version: '3.x'
      - run: python scripts/catalog.py validate
      - run: python -m unittest discover -s tests -v
      - run: python scripts/validate_i18n.py
      - run: python scripts/catalog.py build
      - run: node --check site/app.js
      - uses: actions/setup-node@v6
        with:
          node-version: '24'
          cache: npm
          cache-dependency-path: backend/package-lock.json
      - run: npm ci --prefix backend --ignore-scripts
      - run: npm test --prefix backend
      - run: node --check site/account.js
""",
    },
    {
        "blueprint_id": "toolindex-listing-manifest",
        "title": "AI tool listing manifest",
        "summary": "A complete JSON listing template covering identity, licensing, distribution scope, installation instructions, and optional setup notes.",
        "source_repo": "CaskeyCoding/toolindex",
        "source_path": "docs/listing.example.json",
        "source_commit": "86e89c0f4c63f04378d9e4394b2e1986ba445b7c",
        "license_spdx": "MIT",
        "url": "https://github.com/CaskeyCoding/toolindex/blob/86e89c0f4c63f04378d9e4394b2e1986ba445b7c/docs/listing.example.json",
        "license_notice": _TOOLINDEX_MIT,
        "content": """{
  "schema_version": 1,
  "id": "your-tool",
  "name": "Your Tool",
  "summary": "The specific task this tool helps an AI agent do.",
  "category": "Other",
  "repository": "https://github.com/your-account/your-tool",
  "license": "MIT",
  "open_source": true,
  "version": "1.0.0",
  "distribution": {
    "kind": "package",
    "url": "https://github.com/your-account/your-tool/releases/download/v1.0.0/tool.zip",
    "label": "Download tool",
    "scope": "Describe exactly which relevant files are included.",
    "repository_has_extra_material": true
  },
  "installation": [
    {
      "title": "Install the package",
      "body": "Describe prerequisites, extraction, working directory, agent integration and the first useful action."
    }
  ],
  "manual_setup": [],
  "notes": [],
  "type": "Skill"
}""",
    },
)
_BY_ID = {record["blueprint_id"]: record for record in _BLUEPRINTS}


def validate_blueprint_record(record: dict) -> None:
    if not isinstance(record, dict) or set(record) != set(BLUEPRINT_FIELDS):
        raise ValueError("invalid field")
    if any(not isinstance(record[key], str) for key in BLUEPRINT_FIELDS):
        raise ValueError("invalid field")
    if not _IDENTIFIER_RE.fullmatch(record["blueprint_id"]):
        raise ValueError("invalid field")
    if not 2 <= len(record["title"]) <= 120:
        raise ValueError("invalid field")
    if not 20 <= len(record["summary"]) <= 600:
        raise ValueError("invalid field")
    if record["source_repo"] not in SOURCE_REPOS:
        raise ValueError("invalid field")
    source_path = record["source_path"]
    if not _PATH_RE.fullmatch(source_path) or any(
        segment in ("", ".", "..") for segment in source_path.split("/")
    ):
        raise ValueError("invalid field")
    if not _COMMIT_RE.fullmatch(record["source_commit"]):
        raise ValueError("invalid field")
    if record["license_spdx"] != "MIT":
        raise ValueError("bad license")
    expected_url = (
        f"https://github.com/{record['source_repo']}/blob/"
        f"{record['source_commit']}/{source_path}"
    )
    if record["url"] != expected_url:
        raise ValueError("invalid field")
    license_notice = record["license_notice"]
    try:
        license_size = len(license_notice.encode("utf-8"))
    except UnicodeError:
        raise ValueError("bad license") from None
    if (
        "Permission is hereby granted" not in license_notice
        or "The above copyright notice" not in license_notice
        or license_size > 3000
    ):
        raise ValueError("bad license")
    content = record["content"]
    try:
        content_size = len(content.encode("utf-8"))
    except UnicodeError:
        raise ValueError("invalid field") from None
    if (
        not 1 <= len(content.splitlines()) <= 80
        or len(content) > 4000
        or content_size > 3500
    ):
        raise ValueError("invalid field")
    for key in ("title", "summary", "license_notice", "content"):
        text = record[key]
        if (
            _PEM_RE.search(text)
            or _AWS_RE.search(text)
            or _SECRET_ASSIGN_RE.search(text)
            or any(marker in text for marker in _LOCAL_PATHS)
        ):
            raise ValueError("forbidden pattern")


class ListBlueprintsInput(Strict):
    source_repo: SourceRepo | None = Field(
        default=None,
        description="Optional public source repository filter. Omit to list every curated blueprint.",
    )
    limit: Annotated[int, Field(ge=1, le=50)] = Field(
        default=20,
        description="Maximum number of blueprint summaries to return, from 1 to 50. Default 20.",
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque cursor from a previous call with the same source_repo and limit.",
    )


class GetBlueprintInput(Strict):
    blueprint_id: Identifier = Field(
        description="Exact blueprint ID returned by list_blueprints; lowercase letters, digits, and hyphens."
    )


class BlueprintSummary(Strict):
    blueprint_id: Identifier
    title: Title
    summary: Summary
    source_repo: SourceRepo
    source_path: SourcePath
    source_commit: Commit
    license_spdx: Literal["MIT"]
    url: Url


class BlueprintListResult(SuccessResult[list[BlueprintSummary]]):
    pass


class BlueprintDetailData(Strict):
    found: bool
    blueprint_id: Identifier | None
    title: Title | None
    summary: Summary | None
    source_repo: SourceRepo | None
    source_path: SourcePath | None
    source_commit: Commit | None
    license_spdx: Literal["MIT"] | None
    url: Url | None
    license_notice: Annotated[str, Field(max_length=3000)] | None
    content: Annotated[str, Field(max_length=4000)] | None

    @model_validator(mode="after")
    def consistent_record(self):
        values = self.model_dump()
        values.pop("found")
        if not self.found:
            if any(value is not None for value in values.values()):
                raise ValueError("not-found blueprint must have null fields")
            return self
        try:
            validate_blueprint_record(values)
        except ValueError:
            raise ValueError("invalid blueprint record") from None
        return self


class BlueprintDetailResult(SuccessResult[BlueprintDetailData]):
    pass


TITLES = {
    "list_blueprints": "List Blueprints",
    "get_blueprint": "Get Blueprint",
}
ANNOTATIONS = {
    "list_blueprints": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    },
    "get_blueprint": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    },
}
TOOLS = {
    "list_blueprints": (
        ListBlueprintsInput,
        "List curated, runnable architecture blueprint summaries from five public MIT-licensed CaskeyCoding repositories at pinned commits. Optionally filter by source_repo; page with limit and cursor. Rows omit excerpt content and license notices.",
        {},
        BlueprintListResult,
    ),
    "get_blueprint": (
        GetBlueprintInput,
        "Get one curated architecture blueprint by exact blueprint_id, including its verbatim contiguous source excerpt, full MIT license notice, pinned commit, and canonical GitHub URL. Unknown IDs return found=false with all other data fields null.",
        {"blueprint_id": "ballast-declarative-guardrails"},
        BlueprintDetailResult,
    ),
}
_LIMITATIONS = (
    "Blueprints are curated excerpts from public MIT-licensed CaskeyCoding repositories at pinned commits; license_notice must accompany redistributed excerpts.",
    "Excerpts are reference patterns to review and adapt, not guaranteed to fit your codebase without local tests.",
)


def _invalid_request():
    from .content import InvalidRequest

    raise InvalidRequest()


def _signature(source_repo, limit, offset):
    payload = json.dumps(
        ["list_blueprints", source_repo, limit, offset], sort_keys=True
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def _offset(cursor, source_repo, limit, total):
    if cursor is None:
        return 0
    try:
        decoded = base64.b64decode(
            cursor.encode("ascii"), altchars=b"-_", validate=True
        )
        position = json.loads(decoded)
        if set(position) != {"offset", "sig"}:
            raise ValueError()
        start = position["offset"]
        if type(start) is not int or start < 0 or not total or start >= total:
            raise ValueError()
        if position["sig"] != _signature(source_repo, limit, start):
            raise ValueError()
        return start
    except (
        ValueError,
        TypeError,
        KeyError,
        UnicodeError,
        binascii.Error,
        json.JSONDecodeError,
    ):
        _invalid_request()


def _next_cursor(end, source_repo, limit, total):
    if end >= total:
        return None
    payload = json.dumps(
        {"offset": end, "sig": _signature(source_repo, limit, end)}
    ).encode()
    return base64.urlsafe_b64encode(payload).decode("ascii")


def _summary(record):
    return {key: record[key] for key in BLUEPRINT_FIELDS[:8]}


def _envelope(tool_version, sources, count, total_count, next_cursor=None):
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": "Pinned GitHub source excerpts at fixed commits; see snapshot_at for catalog capture time",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {
            "basis": "Curated public MIT blueprint excerpts at pinned source commits",
            "artifact_count": total_count,
        },
        "status": "ok",
        "sources": sources,
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": list(_LIMITATIONS),
        "pagination": {
            "next_cursor": next_cursor,
            "truncated": next_cursor is not None,
            "count": count,
            "total_count": total_count,
        },
    }


def execute(name: str, args, tool_version: str = "1.5.0") -> dict:
    if name == "list_blueprints":
        if isinstance(args, dict):
            args = ListBlueprintsInput.model_validate(args)
        records = [
            record
            for record in _BLUEPRINTS
            if args.source_repo is None or record["source_repo"] == args.source_repo
        ]
        start = _offset(args.cursor, args.source_repo, args.limit, len(records))
        end = min(start + args.limit, len(records))
        page = records[start:end]
        next_cursor = _next_cursor(end, args.source_repo, args.limit, len(records))
        sources = [
            {
                "provider": repo,
                "citation": f"https://github.com/{repo}",
                "retrieved_at": SNAPSHOT_AT,
            }
            for repo in sorted({record["source_repo"] for record in page})
        ]
        out = _envelope(
            tool_version, sources, len(page), len(records), next_cursor=next_cursor
        )
        out["data"] = [_summary(record) for record in page]
    elif name == "get_blueprint":
        if isinstance(args, dict):
            args = GetBlueprintInput.model_validate(args)
        record = _BY_ID.get(args.blueprint_id)
        if record is None:
            data = {"found": False, **{key: None for key in BLUEPRINT_FIELDS}}
            sources = []
        else:
            data = {"found": True, **record}
            sources = [
                {
                    "provider": record["source_repo"],
                    "citation": record["url"],
                    "retrieved_at": SNAPSHOT_AT,
                }
            ]
        count = int(record is not None)
        out = _envelope(tool_version, sources, count, count)
        out["data"] = data
    else:
        _invalid_request()
    return TOOLS[name][3].model_validate(out, strict=True).model_dump()
