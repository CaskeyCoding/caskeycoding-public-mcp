"""Deterministic changes across pinned snapshots of public caskeycoding.com content."""

import base64
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .models import Identifier, Strict, SuccessResult

EntryKind = Literal["article", "case-study", "dataset", "methodology", "lab", "art"]
CURSOR_MAX_AGE_DAYS = 30
MAX_DIFF_ROWS = 500
RESYNC_LIMITATION = "Cursor predates retained snapshots or expired; call get_public_changes without since_cursor to resync."
BASE_LIMITATIONS = [
    "Covers retained public bundle snapshots only; private drafts and non-public entries are excluded and never listed.",
    "Withdrawn or removed entries return identifiers and change kind only, with retired titles and URLs omitted.",
]
SNAPSHOT_AT = "2026-12-20T22:51:16+00:00"


class PublicChangesInput(Strict):
    since_cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque cursor from a previous get_public_changes response (pagination.next_cursor). Omit for the earliest retained snapshot baseline.",
    )
    kind: EntryKind | None = Field(
        default=None,
        description="Optional entry kind filter; must match the kind filter used when the cursor was issued.",
    )


class ChangeRow(Strict):
    content_id: Identifier
    change_kind: Literal["added", "revised", "withdrawn", "removed"]
    artifact_kind: EntryKind | None
    title: Annotated[str, Field(max_length=240)] | None
    url: Annotated[str, Field(max_length=500)] | None
    published_at: Annotated[str, Field(max_length=80)] | None

    @model_validator(mode="after")
    def metadata_matches_change(self):
        retired = self.change_kind in ("withdrawn", "removed")
        metadata = (self.artifact_kind, self.title, self.url, self.published_at)
        if retired and any(value is not None for value in metadata):
            raise ValueError("retired rows omit all former metadata")
        if not retired and (
            self.artifact_kind is None
            or self.title is None
            or self.url is None
            or not self.url.startswith("https://caskeycoding.com/")
        ):
            raise ValueError("current rows require canonical public metadata")
        return self


class PublicChangesData(Strict):
    resync_required: bool
    changes: Annotated[list[ChangeRow], Field(max_length=500)]
    next_cursor: Annotated[str, Field(max_length=512)] | None
    current_snapshot_at: Annotated[str, Field(max_length=80)]
    previous_snapshot_at: Annotated[str, Field(max_length=80)] | None

    @model_validator(mode="after")
    def resync_matches_page(self):
        if self.resync_required:
            if (
                self.changes
                or self.next_cursor is not None
                or self.previous_snapshot_at is not None
            ):
                raise ValueError("resync responses contain no delta page")
        elif self.next_cursor is None or self.previous_snapshot_at is None:
            raise ValueError("delta responses require a cursor and baseline")
        return self


class PublicChangesResult(SuccessResult[PublicChangesData]):
    pass


TITLES = {"get_public_changes": "Get Public Changes"}
TOOLS = {
    "get_public_changes": (
        PublicChangesInput,
        "Compare pinned public caskeycoding.com content snapshots. With no cursor, compare the earliest retained baseline with the latest snapshot; otherwise follow pagination.next_cursor with the same optional kind filter. Added and revised rows include canonical URLs; withdrawn and removed rows omit retired metadata.",
        {},
        PublicChangesResult,
    )
}
ANNOTATIONS = {
    "get_public_changes": {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    }
}


def entry_digest(
    *,
    title: str,
    description: str,
    url: str,
    published_at: str | None,
    sections: list[dict],
) -> str:
    """Digest source fields while building compact rows with precomputed hashes."""
    payload = {
        "title": title,
        "description": description,
        "url": url,
        "published_at": published_at,
        "sections": [
            {"id": section["id"], "text": section["text"]} for section in sections
        ],
    }
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()


def withdrawn_ids_from_records(records: list[dict]) -> frozenset[str]:
    withdrawn = set()
    for record in records:
        if not isinstance(record, dict) or record.get("recordType") != "withdrawal":
            continue
        value = record.get("id") or record.get("artId") or record.get("slug")
        if not isinstance(value, str):
            continue
        normalized = value.strip().casefold()
        if normalized.startswith("/art/"):
            normalized = normalized.removeprefix("/art/")
        if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", normalized):
            withdrawn.add(normalized)
    return frozenset(withdrawn)


def _withdrawal_record_ids(record: dict) -> set[str]:
    ids = set(withdrawn_ids_from_records([record]))
    if not isinstance(record, dict):
        return ids
    value = record.get("id") or record.get("artId") or record.get("slug")
    if isinstance(value, str) and value.strip().casefold().startswith("/art/"):
        for content_id in tuple(ids):
            alias = "art-" + content_id
            if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", alias):
                ids.add(alias)
    return ids


def _compact_row(
    item: dict, kind: EntryKind, content_id: str | None = None
) -> dict | None:
    if not isinstance(item, dict):
        return None
    row_id = content_id if content_id is not None else item.get("id")
    title = item.get("title")
    url = item.get("url")
    description = item.get("description")
    published_at = item.get("published_at")
    sections = item.get("sections", [])
    if not isinstance(row_id, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9-]{0,119}", row_id
    ):
        return None
    if not isinstance(title, str) or not title.strip() or len(title) > 240:
        return None
    if (
        not isinstance(url, str)
        or len(url) > 500
        or not url.startswith("https://caskeycoding.com/")
    ):
        return None
    if not isinstance(description, str):
        description = ""
    if not isinstance(published_at, str):
        published_at = None
    if published_at is not None and len(published_at) > 80:
        return None
    if not isinstance(sections, list) or any(
        not isinstance(section, dict)
        or not isinstance(section.get("id"), str)
        or not isinstance(section.get("text"), str)
        for section in sections
    ):
        return None
    return {
        "id": row_id,
        "kind": kind,
        "title": title,
        "url": url,
        "published_at": published_at,
        "content_sha256": entry_digest(
            title=title,
            description=description,
            url=url,
            published_at=published_at,
            sections=sections,
        ),
    }


def build_snapshot_entries(
    *,
    bundle_doc: dict | None = None,
    manifest_items: list | None = None,
    owner_doc: dict | None = None,
    withdrawn_records: list | None = None,
) -> tuple[dict[str, dict], frozenset[str]]:
    entries: dict[str, dict] = {}
    withdrawn = set()
    for record in withdrawn_records or []:
        withdrawn.update(_withdrawal_record_ids(record))
    if isinstance(bundle_doc, dict):
        for item in bundle_doc.get("artifacts", []):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            kind = "case-study" if item["id"].startswith("case-study-") else "article"
            row = _compact_row(item, kind)
            if row is not None:
                entries[row["id"]] = row
    if isinstance(owner_doc, dict):
        for item in owner_doc.get("artifacts", []):
            if not isinstance(item, dict) or item.get("kind") not in {
                "article",
                "dataset",
                "methodology",
            }:
                continue
            row = _compact_row(item, item["kind"])
            if row is not None:
                entries[row["id"]] = row
    for item in manifest_items or []:
        if not isinstance(item, dict):
            continue
        if item.get("recordType") == "withdrawal":
            withdrawn.update(_withdrawal_record_ids(item))
            continue
        if item.get("access") != "public":
            continue
        slug = item.get("slug")
        if not isinstance(slug, str):
            continue
        kind = item.get("kind")
        if slug.startswith("/lab/") and slug not in {"/lab", "/lab/marathon-coach"}:
            if kind not in {"visualization", "demo", "game", "tool"} or item.get(
                "status"
            ) not in {"production", "experiment", "in-progress", "on-the-record"}:
                continue
            content_id = "lab-" + slug.removeprefix("/lab/").strip("/").replace(
                "/", "-"
            )
            artifact_kind = "lab"
        elif slug.startswith("/art/") and slug != "/art":
            content_id = "art-" + slug.removeprefix("/art/").strip("/").replace(
                "/", "-"
            )
            artifact_kind = "art"
        else:
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", content_id):
            continue
        source = {
            "id": content_id,
            "title": item.get("title"),
            "description": item.get("description")
            if isinstance(item.get("description"), str)
            else "",
            "url": "https://caskeycoding.com" + slug,
            "published_at": item.get("published_at")
            if isinstance(item.get("published_at"), str)
            else None,
        }
        row = _compact_row(source, artifact_kind)
        if row is not None:
            entries[row["id"]] = row
    for content_id in withdrawn:
        entries.pop(content_id, None)
    return entries, frozenset(withdrawn)


def diff_entries(
    previous: dict[str, dict],
    current: dict[str, dict],
    *,
    withdrawn_ids=frozenset(),
    kind: str | None = None,
) -> list[dict]:
    previous_f = {
        key: value
        for key, value in previous.items()
        if kind is None or value["kind"] == kind
    }
    current_f = {
        key: value
        for key, value in current.items()
        if kind is None or value["kind"] == kind
    }
    changes = []
    for content_id in set(previous_f) | set(current_f):
        before = previous_f.get(content_id)
        after = current_f.get(content_id)
        if after is not None and before is None:
            change_kind = "added"
        elif (
            after is not None
            and before is not None
            and any(
                before.get(field) != after.get(field)
                for field in ("content_sha256", "title", "url", "published_at")
            )
        ):
            change_kind = "revised"
        elif before is not None and after is None:
            change_kind = "withdrawn" if content_id in withdrawn_ids else "removed"
        else:
            continue
        if change_kind in ("withdrawn", "removed"):
            row = {
                "content_id": content_id,
                "change_kind": change_kind,
                "artifact_kind": None,
                "title": None,
                "url": None,
                "published_at": None,
            }
        else:
            row = {
                "content_id": content_id,
                "change_kind": change_kind,
                "artifact_kind": after["kind"],
                "title": after["title"],
                "url": after["url"],
                "published_at": after["published_at"],
            }
        changes.append(row)
    return sorted(changes, key=lambda row: (row["change_kind"], row["content_id"]))


_DEC14_ENTRIES = {
    "spec-driven-folder-structure-shared-and-per-product-folders": {
        "id": "spec-driven-folder-structure-shared-and-per-product-folders",
        "kind": "article",
        "title": "Spec-Driven Folder " "Structure: Shared and " "Per-Product Folders",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-shared-and-per-product-folders",
        "published_at": "2026-12-13T00:00:00Z",
        "content_sha256": "623884be9357fcbab50940a9031b54ff45b1815c7190d72bb5befc9ac6f5ea53",
    },
    "spec-driven-folder-structure-one-spec-package": {
        "id": "spec-driven-folder-structure-one-spec-package",
        "kind": "article",
        "title": "Spec-Driven Folder Structure: One " "Spec Package",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-one-spec-package",
        "published_at": "2026-12-12T00:00:00Z",
        "content_sha256": "f88658e04de50da3d46e31995addba9799c940ae7d0e621a3134f65f3c9fdc3d",
    },
    "spec-driven-folder-structure-top-level-map": {
        "id": "spec-driven-folder-structure-top-level-map",
        "kind": "article",
        "title": "Spec-Driven Folder Structure: The " "Top-Level Map",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-top-level-map",
        "published_at": "2026-12-10T00:00:00Z",
        "content_sha256": "1d84127bd98a64503b79df1c1a556bdce4627e72b4ba2f249c92a5b373feb112",
    },
    "perplexity-integration": {
        "id": "perplexity-integration",
        "kind": "article",
        "title": "Perplexity Integration",
        "url": "https://caskeycoding.com/blog/perplexity-integration",
        "published_at": "2026-12-09T00:00:00Z",
        "content_sha256": "74baaf87be4459be2c00cec7e90a5e50ea78e7819a8e9616435928172f1380cf",
    },
    "six-weeks-with-claude-duet": {
        "id": "six-weeks-with-claude-duet",
        "kind": "article",
        "title": "Six Weeks With Claude Duet: What Got Finished and What " "Did Not",
        "url": "https://caskeycoding.com/blog/six-weeks-with-claude-duet",
        "published_at": "2026-12-08T00:00:00Z",
        "content_sha256": "76e6825be7c5aa7f190a11a98fd7431b7675a7edba57dc7e48b1594b53403aff",
    },
    "nvidia-dgx-spark-christmas-list": {
        "id": "nvidia-dgx-spark-christmas-list",
        "kind": "article",
        "title": "The NVIDIA DGX Spark Is on My Christmas List",
        "url": "https://caskeycoding.com/blog/nvidia-dgx-spark-christmas-list",
        "published_at": "2026-12-07T00:00:00Z",
        "content_sha256": "ba3b677f2d3025522505c6eeb909838b32daccffeb641b5e00117b4ddbba9d53",
    },
    "indexnow-integration": {
        "id": "indexnow-integration",
        "kind": "article",
        "title": "IndexNow Integration",
        "url": "https://caskeycoding.com/blog/indexnow-integration",
        "published_at": "2026-12-06T00:00:00Z",
        "content_sha256": "dc09e965e385d949c9ef5df041921bcd4bf48b54bd2a376d455394acc8201135",
    },
    "financial-modeling-prep-integration": {
        "id": "financial-modeling-prep-integration",
        "kind": "article",
        "title": "Financial Modeling Prep Integration",
        "url": "https://caskeycoding.com/blog/financial-modeling-prep-integration",
        "published_at": "2026-12-05T00:00:00Z",
        "content_sha256": "1106bc0b770d56bebc0b06c45c9bdc2852873fe72767e9333e558525eb3051cc",
    },
    "runbook-librarian-on-an-orange-pi": {
        "id": "runbook-librarian-on-an-orange-pi",
        "kind": "article",
        "title": "Running a Runbook Librarian on an Orange Pi",
        "url": "https://caskeycoding.com/blog/runbook-librarian-on-an-orange-pi",
        "published_at": "2026-12-03T00:00:00Z",
        "content_sha256": "4bd676858a3839b0adf6f435ff168ed71b3204e522af314429719f24966a6ae1",
    },
    "an-empty-edgar-result-has-three-meanings": {
        "id": "an-empty-edgar-result-has-three-meanings",
        "kind": "article",
        "title": "SEC EDGAR Collector Integration",
        "url": "https://caskeycoding.com/blog/an-empty-edgar-result-has-three-meanings",
        "published_at": "2026-12-02T00:00:00Z",
        "content_sha256": "3375160ca0ac863b813b8fb4022c83baf17d62f8cc31b8faeb1854d4b8a02acc",
    },
    "memory-across-agent-sessions": {
        "id": "memory-across-agent-sessions",
        "kind": "article",
        "title": "Giving Coding Agents a Memory That Outlasts the " "Session",
        "url": "https://caskeycoding.com/blog/memory-across-agent-sessions",
        "published_at": "2026-12-01T00:00:00Z",
        "content_sha256": "d60beeb8e8f02e00426917ac66e1cea532a620a931b0fa14daf87aabe9a9cd6c",
    },
    "orca-agent-workspace-review": {
        "id": "orca-agent-workspace-review",
        "kind": "article",
        "title": "One app instead of three: ten days with Orca, the "
        "open-source agent workspace",
        "url": "https://caskeycoding.com/blog/orca-agent-workspace-review",
        "published_at": "2026-11-27T00:00:00Z",
        "content_sha256": "1b788a24de92cb48cfedb0285bb0d3f27f733a74f8bba1541d7d41ede97b35d6",
    },
    "the-wall-behind-the-wall": {
        "id": "the-wall-behind-the-wall",
        "kind": "article",
        "title": "The Wall Behind the Wall: Reading Walked Into on Purpose",
        "url": "https://caskeycoding.com/blog/the-wall-behind-the-wall",
        "published_at": "2026-11-20T00:00:00Z",
        "content_sha256": "30e1e2ff35f82a4ef5e4edb158f5c426d0b9bcf96d99872ca5ba5c78c9c50489",
    },
    "the-rules-my-coding-agents-work-under": {
        "id": "the-rules-my-coding-agents-work-under",
        "kind": "article",
        "title": "Coding agent rules that hold, and the guard " "that did not",
        "url": "https://caskeycoding.com/blog/the-rules-my-coding-agents-work-under",
        "published_at": "2026-11-12T00:00:00Z",
        "content_sha256": "5ac6056ff1ea0be02c4602b6950bc2b55a433648665a9eafa19e6f16c6716663",
    },
    "what-survives-when-the-session-dies": {
        "id": "what-survives-when-the-session-dies",
        "kind": "article",
        "title": "What survives when the session dies",
        "url": "https://caskeycoding.com/blog/what-survives-when-the-session-dies",
        "published_at": "2026-11-12T00:00:00Z",
        "content_sha256": "77c3c64b35d678685c38555ccb19397758c357e2d4185bfeea3e438859d2661c",
    },
    "garmin-data-in-my-journal-official-personal-api": {
        "id": "garmin-data-in-my-journal-official-personal-api",
        "kind": "article",
        "title": "How I Built Garmin Data Into " "SpecSelf, My Journal",
        "url": "https://caskeycoding.com/blog/garmin-data-in-my-journal-official-personal-api",
        "published_at": "2026-11-04T00:00:00Z",
        "content_sha256": "0f1d178a617467e67483a33be374ae753c69bea36858fe9865559bf57456b32c",
    },
    "the-marathon-i-wanted-my-kids-to-see": {
        "id": "the-marathon-i-wanted-my-kids-to-see",
        "kind": "article",
        "title": "The Marathon I Wanted My Kids to See",
        "url": "https://caskeycoding.com/blog/the-marathon-i-wanted-my-kids-to-see",
        "published_at": "2026-11-02T00:00:00Z",
        "content_sha256": "c360c6b3dd2eb1abc1bcf3a42e2d06a20b302db97e665d6f740efe8774ab9e6a",
    },
    "i-asked-the-platform-to-make-art": {
        "id": "i-asked-the-platform-to-make-art",
        "kind": "article",
        "title": "I asked the platform to make art",
        "url": "https://caskeycoding.com/blog/i-asked-the-platform-to-make-art",
        "published_at": "2026-10-26T00:00:00Z",
        "content_sha256": "aee36da8e1a2c17bada8603bcfd55aec4f210a950a0b3ae49918377e609504a3",
    },
    "lesson-9-the-monthly-drill": {
        "id": "lesson-9-the-monthly-drill",
        "kind": "article",
        "title": "Lesson 9: Test Your Git Hooks, CI Checks, and Merge " "Rules",
        "url": "https://caskeycoding.com/blog/lesson-9-the-monthly-drill",
        "published_at": "2026-10-14T00:00:00Z",
        "content_sha256": "a4478639a21dce4d7e975dc47984cbcb331fa5d0daccc96c0c1da502311a5e15",
    },
    "lesson-8-notification-tiers": {
        "id": "lesson-8-notification-tiers",
        "kind": "article",
        "title": "Lesson 8: Schedule Agent Runs and Configure Alerts",
        "url": "https://caskeycoding.com/blog/lesson-8-notification-tiers",
        "published_at": "2026-10-11T00:00:00Z",
        "content_sha256": "61142310d91ed22f6611121d9d0f64ae20e4364bc450d1d960818948e096af1e",
    },
    "lesson-7-the-pipeline-reviews": {
        "id": "lesson-7-the-pipeline-reviews",
        "kind": "article",
        "title": "Lesson 7: Automate Code Review, Merge Checks, and "
        "Deployment Verification",
        "url": "https://caskeycoding.com/blog/lesson-7-the-pipeline-reviews",
        "published_at": "2026-10-09T00:00:00Z",
        "content_sha256": "e46b80c81274dd66668792508c279775f7fed153e497894f505023325eed8d7b",
    },
    "lesson-6-the-backlog-queue": {
        "id": "lesson-6-the-backlog-queue",
        "kind": "article",
        "title": "Lesson 6: Build a Task Queue Agents Can Follow",
        "url": "https://caskeycoding.com/blog/lesson-6-the-backlog-queue",
        "published_at": "2026-10-06T00:00:00Z",
        "content_sha256": "22bd931545081485ee623d159ad128259fc5f7629e389efe058cfcc9a1058bee",
    },
    "lesson-5-the-charter": {
        "id": "lesson-5-the-charter",
        "kind": "article",
        "title": "Lesson 5: Define What Agents Can Do Without Approval",
        "url": "https://caskeycoding.com/blog/lesson-5-the-charter",
        "published_at": "2026-10-04T00:00:00Z",
        "content_sha256": "7107c3b8cad4e52312bcd3d1d0acb923f8e1076f8b3cacc7d7194926814a88e8",
    },
    "eight-minute-french-flashcards": {
        "id": "eight-minute-french-flashcards",
        "kind": "article",
        "title": "Eight minutes to an app, and what that leaves to " "teach",
        "url": "https://caskeycoding.com/blog/eight-minute-french-flashcards",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "89762466b64844b2ad906567ffab0914d705e127b8ff0a51ad1c6b376c377104",
    },
    "how-do-you-know-the-compiler-vectorized-your-loop": {
        "id": "how-do-you-know-the-compiler-vectorized-your-loop",
        "kind": "article",
        "title": "How do you know the compiler " "actually vectorized your loop?",
        "url": "https://caskeycoding.com/blog/how-do-you-know-the-compiler-vectorized-your-loop",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "e7a79ea5f9b359cd441e9c6a0e882c320f26b81c3b8f28d70b2069e94cf1e67d",
    },
    "how-many-ai-coding-agents-at-once": {
        "id": "how-many-ai-coding-agents-at-once",
        "kind": "article",
        "title": "How many AI coding agents can you actually run at " "once?",
        "url": "https://caskeycoding.com/blog/how-many-ai-coding-agents-at-once",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "2f246b10d13bf7688ca90d7e3bbaa8ed53e80dd14ff205c991feb2370df25b21",
    },
    "how-to-make-an-llm-say-i-dont-know": {
        "id": "how-to-make-an-llm-say-i-dont-know",
        "kind": "article",
        "title": "How to make an LLM say I don't know, and how to "
        "measure that it did",
        "url": "https://caskeycoding.com/blog/how-to-make-an-llm-say-i-dont-know",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "aa036141ba1be4064b6371254b3645833b9aba4d5365baa10463c6b696c3441a",
    },
    "how-to-read-a-3d-option-greeks-surface": {
        "id": "how-to-read-a-3d-option-greeks-surface",
        "kind": "article",
        "title": "How do you read a 3D option Greeks surface?",
        "url": "https://caskeycoding.com/blog/how-to-read-a-3d-option-greeks-surface",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "076d7b88c01c1dda0cb158ad493f720b8fc25a3e57397408afd674c014f56db4",
    },
    "how-to-tell-when-the-yield-curve-has-inverted": {
        "id": "how-to-tell-when-the-yield-curve-has-inverted",
        "kind": "article",
        "title": "How do you tell when the yield curve " "has inverted?",
        "url": "https://caskeycoding.com/blog/how-to-tell-when-the-yield-curve-has-inverted",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "ce9db30aacfa5a883f5bb5dbd4897f24eede541d3f02c1e11b9da783911a4c62",
    },
    "local-first-ci-pre-push-hook-is-the-gate": {
        "id": "local-first-ci-pre-push-hook-is-the-gate",
        "kind": "article",
        "title": "Local-first CI: the pre-push hook is the "
        "gate and hosted CI is the mirror",
        "url": "https://caskeycoding.com/blog/local-first-ci-pre-push-hook-is-the-gate",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "77e67756a44f99bb8314ec34f31a2987a12c80bc0946c16325b58ab6b1f1d136",
    },
    "what-a-month-of-ai-coding-agents-costs": {
        "id": "what-a-month-of-ai-coding-agents-costs",
        "kind": "article",
        "title": "What a month of AI coding agents actually "
        "costs: $599 on subscriptions, $7,566 at API "
        "prices",
        "url": "https://caskeycoding.com/blog/what-a-month-of-ai-coding-agents-costs",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "63d92ed5960581b900c9faeae715c90df74f52c2e4d5026ec2e2a60e721550a5",
    },
    "newey-west-standard-errors-backtest": {
        "id": "newey-west-standard-errors-backtest",
        "kind": "article",
        "title": "What Newey-West does to a backtest t-statistic: "
        "18 months became two",
        "url": "https://caskeycoding.com/blog/newey-west-standard-errors-backtest",
        "published_at": "2026-09-23T00:00:00Z",
        "content_sha256": "08add7716f2b7fe423014e1f0a3144d4e67dc77c3f925a1324318571624beee4",
    },
    "lesson-4-boundaries": {
        "id": "lesson-4-boundaries",
        "kind": "article",
        "title": "Lesson 4: Define Repository Boundaries and Isolate Agent Work",
        "url": "https://caskeycoding.com/blog/lesson-4-boundaries",
        "published_at": "2026-09-22T00:00:00Z",
        "content_sha256": "f70f7dad336fabc57ff50e6205e01befe464583e91d93af1bc27ab691cf59d90",
    },
    "lesson-3-the-check-that-fails": {
        "id": "lesson-3-the-check-that-fails",
        "kind": "article",
        "title": "Lesson 3: Enforce Project Rules with Automated Checks",
        "url": "https://caskeycoding.com/blog/lesson-3-the-check-that-fails",
        "published_at": "2026-09-21T00:00:00Z",
        "content_sha256": "5a14b9c0204dddb1131b4f318d66fc77c94083d5ddcd8fc97f98465593645583",
    },
    "lesson-2-decision-records": {
        "id": "lesson-2-decision-records",
        "kind": "article",
        "title": "Lesson 2: Record Technical Decisions and Their Reasons",
        "url": "https://caskeycoding.com/blog/lesson-2-decision-records",
        "published_at": "2026-09-17T00:00:00Z",
        "content_sha256": "63352ff63608421cc3fd84bc1ae4e60ffd4b606c7309240dc5675496c23fc2b1",
    },
    "a-summer-of-sharpening": {
        "id": "a-summer-of-sharpening",
        "kind": "article",
        "title": "One summer of building with AI agents, counted commit by " "commit",
        "url": "https://caskeycoding.com/blog/a-summer-of-sharpening",
        "published_at": "2026-08-31T00:00:00Z",
        "content_sha256": "4b6c18f097c329daf2e2cd4e12d09a42174a76be8a3c55ce395cbc43f361de00",
    },
    "seven-articles-to-a-platform-that-improves-itself": {
        "id": "seven-articles-to-a-platform-that-improves-itself",
        "kind": "article",
        "title": "Seven articles to a platform that " "improves itself",
        "url": "https://caskeycoding.com/blog/seven-articles-to-a-platform-that-improves-itself",
        "published_at": "2026-08-29T00:00:00Z",
        "content_sha256": "c6d6b3d7cebfa1a28c41c4bd6fd56d850fb691038c4d7b7be7ad0ff5740e8ca7",
    },
    "autopsy-five-ten": {
        "id": "autopsy-five-ten",
        "kind": "article",
        "title": "Backtesting the 5/10 crossover strategy that never lost",
        "url": "https://caskeycoding.com/blog/autopsy-five-ten",
        "published_at": "2026-08-27T00:00:00Z",
        "content_sha256": "45fc955be1af78e9fcfe5fc099f5222bf5ca1d4789dc2114c6e121abff404d8c",
    },
    "tested-order-block": {
        "id": "tested-order-block",
        "kind": "article",
        "title": "Does the order block pattern predict price? A backtest of the "
        "claim",
        "url": "https://caskeycoding.com/blog/tested-order-block",
        "published_at": "2026-08-27T00:00:00Z",
        "content_sha256": "a27ed4a46106bc2595ab7618dff9c50e5623f7bbd9cdf806afb492a7230a6dc6",
    },
    "how-this-site-is-organized": {
        "id": "how-this-site-is-organized",
        "kind": "article",
        "title": "How this site is organized",
        "url": "https://caskeycoding.com/blog/how-this-site-is-organized",
        "published_at": "2026-08-15T00:00:00Z",
        "content_sha256": "9372e38045b4f14e6eef96d1379ed9ef995d8c5506c20390525412fd5fe6fa5a",
    },
    "the-pipeline-that-ate-itself": {
        "id": "the-pipeline-that-ate-itself",
        "kind": "article",
        "title": "Your CI was green and the pipeline produced nothing: a "
        "nine-day silent failure",
        "url": "https://caskeycoding.com/blog/the-pipeline-that-ate-itself",
        "published_at": "2026-08-15T00:00:00Z",
        "content_sha256": "7e28bfa8a9609e7383d8488b1bd611b5cc48f2b803c1d52586c45026b538d156",
    },
    "fable-thinks-opus-builds-kimi-types": {
        "id": "fable-thinks-opus-builds-kimi-types",
        "kind": "article",
        "title": "Fable Thinks, Opus Builds, Kimi Types",
        "url": "https://caskeycoding.com/blog/fable-thinks-opus-builds-kimi-types",
        "published_at": "2026-08-04T00:00:00Z",
        "content_sha256": "d1567dcdaf622b2e72d2f5bf206557d4e358ca78f768c50a8ee2769641fdcbfa",
    },
    "the-binder-and-the-benchmark": {
        "id": "the-binder-and-the-benchmark",
        "kind": "article",
        "title": "Graded Pokemon cards versus the stock market, since " "2004",
        "url": "https://caskeycoding.com/blog/the-binder-and-the-benchmark",
        "published_at": "2026-08-03T00:00:00Z",
        "content_sha256": "1b4bbcb0621c5f67053396135caecc37cac29cf7cad59156543c511dab07d4cb",
    },
    "lesson-1-the-spec-directory": {
        "id": "lesson-1-the-spec-directory",
        "kind": "article",
        "title": "Spec-Driven Development Folder Structure: Template and " "Example",
        "url": "https://caskeycoding.com/blog/lesson-1-the-spec-directory",
        "published_at": "2026-07-31T00:00:00Z",
        "content_sha256": "6301bd17046f336e27e9c4127ff58cc2ccd3d43e3ddf5319e9ddfc78ec3fcf5c",
    },
    "the-schema-is-the-product": {
        "id": "the-schema-is-the-product",
        "kind": "article",
        "title": "The schema is the product: the contract between a method "
        "repo and what ships",
        "url": "https://caskeycoding.com/blog/the-schema-is-the-product",
        "published_at": "2026-07-23T00:00:00Z",
        "content_sha256": "e3d364ec1b79e077d03da2394d05404764a9cd88a595537bdeebe429543467f4",
    },
    "when-your-method-repo-and-your-product-dont-talk": {
        "id": "when-your-method-repo-and-your-product-dont-talk",
        "kind": "article",
        "title": "When your method repo and your "
        "product repo don't talk to each "
        "other",
        "url": "https://caskeycoding.com/blog/when-your-method-repo-and-your-product-dont-talk",
        "published_at": "2026-07-16T00:00:00Z",
        "content_sha256": "a8ecd2a7368a5e1cb1054e2c9e4e14091d9e2d749db67a9ed546deb42cf689bb",
    },
    "what-the-sdd-playbook-did-not-cover": {
        "id": "what-the-sdd-playbook-did-not-cover",
        "kind": "article",
        "title": "What the SDD Playbook Did Not Cover",
        "url": "https://caskeycoding.com/blog/what-the-sdd-playbook-did-not-cover",
        "published_at": "2026-07-12T00:00:00Z",
        "content_sha256": "5510fab0b84d04fa936d2d360c40f0278063fec75075c243346971010aaa17d9",
    },
    "life-in-spec-files": {
        "id": "life-in-spec-files",
        "kind": "article",
        "title": "I Keep My Whole Life in Spec Files. My Agent Reads Them and "
        "Never Writes Them.",
        "url": "https://caskeycoding.com/blog/life-in-spec-files",
        "published_at": "2026-07-10T00:00:00Z",
        "content_sha256": "3296ccd86b9b39857c81b39b15d2808e0869a08c0d407c1ed6ee987a30d7ebbf",
    },
    "the-pocket-quant": {
        "id": "the-pocket-quant",
        "kind": "article",
        "title": "Running a factor scoring engine from a phone",
        "url": "https://caskeycoding.com/blog/the-pocket-quant",
        "published_at": "2026-07-10T00:00:00Z",
        "content_sha256": "a4bce61630d737541161f772b83ea696f38a1879adb7df35277f752306d3be88",
    },
    "pricing-215-million-options-a-second": {
        "id": "pricing-215-million-options-a-second",
        "kind": "article",
        "title": "Pricing 215 million options a second with SIMD " "C++",
        "url": "https://caskeycoding.com/blog/pricing-215-million-options-a-second",
        "published_at": "2026-07-09T00:00:00Z",
        "content_sha256": "efbb0fbf3b964e76afb3ca01b15073e65a6a36487fab0896512ea40e8c731a77",
    },
    "markets-in-three-dimensions": {
        "id": "markets-in-three-dimensions",
        "kind": "article",
        "title": "Rendering an options Greeks surface in 3D in the " "browser",
        "url": "https://caskeycoding.com/blog/markets-in-three-dimensions",
        "published_at": "2026-07-06T00:00:00Z",
        "content_sha256": "813da03268c5a064bb07681c41f5223d0f2f5e8ddfe8f7e3d976a878cf4184f9",
    },
    "surface-the-decision-dont-make-it": {
        "id": "surface-the-decision-dont-make-it",
        "kind": "article",
        "title": "Why an agent tool should surface the decision, " "not make it",
        "url": "https://caskeycoding.com/blog/surface-the-decision-dont-make-it",
        "published_at": "2026-07-05T00:00:00Z",
        "content_sha256": "8c4e3d15f8858a58c6ea6d5ac98e7d29e7c8bceb1344afd453db5bc3f312e664",
    },
    "a-market-workstation-in-one-file": {
        "id": "a-market-workstation-in-one-file",
        "kind": "article",
        "title": "A live market workstation in one HTML file",
        "url": "https://caskeycoding.com/blog/a-market-workstation-in-one-file",
        "published_at": "2026-07-04T00:00:00Z",
        "content_sha256": "1b4af37ba266f3a6912f8c48162bb72900f278ae8ccf8fb41365df2219207fb1",
    },
    "a-one-day-security-baseline-for-a-solo-fleet": {
        "id": "a-one-day-security-baseline-for-a-solo-fleet",
        "kind": "article",
        "title": "A One-Day Security Baseline for a Solo " "Fleet",
        "url": "https://caskeycoding.com/blog/a-one-day-security-baseline-for-a-solo-fleet",
        "published_at": "2026-07-03T00:00:00Z",
        "content_sha256": "5574288351f928e552e7de5f1f33476b885aaaaeff6072fa9b190e01748d7873",
    },
    "cloudwatch-for-a-portfolio": {
        "id": "cloudwatch-for-a-portfolio",
        "kind": "article",
        "title": "CloudWatch for a Portfolio",
        "url": "https://caskeycoding.com/blog/cloudwatch-for-a-portfolio",
        "published_at": "2026-07-02T00:00:00Z",
        "content_sha256": "9b82209924c258b0c73b80356f2646bcbd94287807fc04146b4a853e63a25c95",
    },
    "institutional-memory-for-a-team-of-one": {
        "id": "institutional-memory-for-a-team-of-one",
        "kind": "article",
        "title": "Institutional Memory for a Team of One",
        "url": "https://caskeycoding.com/blog/institutional-memory-for-a-team-of-one",
        "published_at": "2026-07-02T00:00:00Z",
        "content_sha256": "e31653b8ad1e30baba5eadf37b4ecaa855d76f0c60849446c5d954ea1e4de565",
    },
    "i-dont-trust-my-own-findings": {
        "id": "i-dont-trust-my-own-findings",
        "kind": "article",
        "title": "I Don't Trust My Own Findings",
        "url": "https://caskeycoding.com/blog/i-dont-trust-my-own-findings",
        "published_at": "2026-07-01T00:00:00Z",
        "content_sha256": "3c495a7ebef14524ed80d3d350cc7c5d84f6cee8f5f16c7f97d10a96e6a3ebd1",
    },
    "leverage-by-subtraction": {
        "id": "leverage-by-subtraction",
        "kind": "article",
        "title": "Leverage by subtraction: keeping an AI agent fleet small "
        "enough to maintain",
        "url": "https://caskeycoding.com/blog/leverage-by-subtraction",
        "published_at": "2026-06-29T00:00:00Z",
        "content_sha256": "750b886350e4bfec15314ca8db9c5769d58f658bdb99a50f0f3b4fc7250cdbaa",
    },
    "the-archetypes-split-by-time-not-person": {
        "id": "the-archetypes-split-by-time-not-person",
        "kind": "article",
        "title": "Splitting solo developer roles by time " "block, not by persona",
        "url": "https://caskeycoding.com/blog/the-archetypes-split-by-time-not-person",
        "published_at": "2026-06-29T00:00:00Z",
        "content_sha256": "7848e4903c5dc18fc704b20c119c8b5f8b2b74c7057fb48aa243180bdb6d5a43",
    },
    "when-ci-costs-more-than-it-saves": {
        "id": "when-ci-costs-more-than-it-saves",
        "kind": "article",
        "title": "When CI Costs More Than It Saves",
        "url": "https://caskeycoding.com/blog/when-ci-costs-more-than-it-saves",
        "published_at": "2026-06-28T00:00:00Z",
        "content_sha256": "d74b7b783a543d2f907ede929be8fb5602663623ec84039aeb85a56352ffd375",
    },
    "ballast-an-llm-that-says-i-dont-know": {
        "id": "ballast-an-llm-that-says-i-dont-know",
        "kind": "article",
        "title": "Ballast: An LLM App Whose Best Feature Is " "Saying 'I Don't Know'",
        "url": "https://caskeycoding.com/blog/ballast-an-llm-that-says-i-dont-know",
        "published_at": "2026-06-27T00:00:00Z",
        "content_sha256": "70b3db852b3f098eb14fe02120cca997264cde5617e274e999ff227ecbb1be69",
    },
    "building-an-ai-native-platform": {
        "id": "building-an-ai-native-platform",
        "kind": "article",
        "title": "Building an AI-Native Platform: A Retrospective",
        "url": "https://caskeycoding.com/blog/building-an-ai-native-platform",
        "published_at": "2026-06-26T00:00:00Z",
        "content_sha256": "5d5e3af4c897f94c0561a98138bd40d34e631902f67fe2c91e593b2fa7efdc69",
    },
    "prompt-caching-four-layers": {
        "id": "prompt-caching-four-layers",
        "kind": "article",
        "title": "Prompt caching is a prefix match, not a flag",
        "url": "https://caskeycoding.com/blog/prompt-caching-four-layers",
        "published_at": "2026-06-26T00:00:00Z",
        "content_sha256": "48b00bea7514f440658668cf61c1ee4b509a0f6c2e5fb7713a454bf63dbde213",
    },
    "composite-what-you-trust": {
        "id": "composite-what-you-trust",
        "kind": "article",
        "title": "Composite What You Trust, Watch What You Don't: A Trust "
        "Boundary for Data With Money Attached",
        "url": "https://caskeycoding.com/blog/composite-what-you-trust",
        "published_at": "2026-06-17T00:00:00Z",
        "content_sha256": "5ca162244b4d29c25b82d23e01db94c45664db74a87b1c7ee0ab3a48b201883d",
    },
    "knicks-champions-builders-patience": {
        "id": "knicks-champions-builders-patience",
        "kind": "article",
        "title": "Builder's Patience: The Knicks Are Champions " "Again",
        "url": "https://caskeycoding.com/blog/knicks-champions-builders-patience",
        "published_at": "2026-06-14T00:00:00Z",
        "content_sha256": "b94626df4d15a462e324bff94e0adf8bd90df91af82010c2c56d11b91bb1a008",
    },
    "hello-again-opus": {
        "id": "hello-again-opus",
        "kind": "article",
        "title": "Hello Again, Opus",
        "url": "https://caskeycoding.com/blog/hello-again-opus",
        "published_at": "2026-06-13T00:00:00Z",
        "content_sha256": "9aee828138934c505013bdacd3ac750097ade8d3dc5baa7421cbf592ae7a283a",
    },
    "autonomy-is-mostly-knowing-when-to-stop": {
        "id": "autonomy-is-mostly-knowing-when-to-stop",
        "kind": "article",
        "title": "Autonomy is mostly knowing when to stop",
        "url": "https://caskeycoding.com/blog/autonomy-is-mostly-knowing-when-to-stop",
        "published_at": "2026-06-09T00:00:00Z",
        "content_sha256": "4a8caab0508787861fead94c12d95fb401675b2c603089d6f19e74c118acd6c0",
    },
    "backtesting-without-fooling-yourself": {
        "id": "backtesting-without-fooling-yourself",
        "kind": "article",
        "title": "How to backtest without fooling yourself",
        "url": "https://caskeycoding.com/blog/backtesting-without-fooling-yourself",
        "published_at": "2026-06-09T00:00:00Z",
        "content_sha256": "674d0a8034ccf4bc97d2c26c3690f5e353becaf65b5082e5af5c7fa0dd58d509",
    },
    "goodbye-opus-hello-fable": {
        "id": "goodbye-opus-hello-fable",
        "kind": "article",
        "title": "Goodbye Opus, Hello Fable",
        "url": "https://caskeycoding.com/blog/goodbye-opus-hello-fable",
        "published_at": "2026-06-09T00:00:00Z",
        "content_sha256": "ec2f85a02144b62c3fc1de538ccb33681453567ec794ef2fa8c446b37c42c3a2",
    },
    "context-architecture-beats-documentation-dumps": {
        "id": "context-architecture-beats-documentation-dumps",
        "kind": "article",
        "title": "Context architecture beats " "documentation dumps",
        "url": "https://caskeycoding.com/blog/context-architecture-beats-documentation-dumps",
        "published_at": "2026-06-08T00:00:00Z",
        "content_sha256": "a4394ce5e9435892d389adf6ee705703ad588fcdedbd39940282399f5e7340a7",
    },
    "orange-pi-ollama-homelab": {
        "id": "orange-pi-ollama-homelab",
        "kind": "article",
        "title": "Ollama on Orange Pi 6 Plus: Setup, Speed, and Limits",
        "url": "https://caskeycoding.com/blog/orange-pi-ollama-homelab",
        "published_at": "2026-06-06T00:00:00Z",
        "content_sha256": "2767f39f5cc4045f1bc5d1cd4f9079017ef8f56ca5590b1806e1aaaf2d888f3e",
    },
    "tell-me-everything-thats-wrong": {
        "id": "tell-me-everything-thats-wrong",
        "kind": "article",
        "title": "Tell Me Everything That's Wrong: Validation as a " "Batch Operation",
        "url": "https://caskeycoding.com/blog/tell-me-everything-thats-wrong",
        "published_at": "2026-06-04T00:00:00Z",
        "content_sha256": "3e0afd868bb428bbd4a55056dd6cd63249a97eb676191b00be89e311b38130cb",
    },
    "an-orchestration-mode-is-only-as-good-as-its-backlog": {
        "id": "an-orchestration-mode-is-only-as-good-as-its-backlog",
        "kind": "article",
        "title": "An orchestration mode is only " "as good as its backlog",
        "url": "https://caskeycoding.com/blog/an-orchestration-mode-is-only-as-good-as-its-backlog",
        "published_at": "2026-05-31T00:00:00Z",
        "content_sha256": "a9652c7b6ada21a64cce2e30cb9e198cd887198d3ec7afdff6412404a8abfc13",
    },
    "wiring-garmin-into-my-marathon-coach-live-data-integration": {
        "id": "wiring-garmin-into-my-marathon-coach-live-data-integration",
        "kind": "article",
        "title": "Wiring Garmin Into My "
        "Marathon Coach: A Live "
        "Data Integration Without "
        "an Official API",
        "url": "https://caskeycoding.com/blog/wiring-garmin-into-my-marathon-coach-live-data-integration",
        "published_at": "2026-05-31T00:00:00Z",
        "content_sha256": "5cb56268067e0c94338e860ff999e17be2e6f35b574f3b3639913d4c605721d1",
    },
    "black-swan-on-a-tuesday": {
        "id": "black-swan-on-a-tuesday",
        "kind": "article",
        "title": "A Boring Design Let Me Run a Black Swan on a Tuesday",
        "url": "https://caskeycoding.com/blog/black-swan-on-a-tuesday",
        "published_at": "2026-05-28T00:00:00Z",
        "content_sha256": "4678e1800bba542b2a11eb1d4726df0afddc09f3d2d2a348079c977ba11b9efd",
    },
    "architecting-caskeycoding-com": {
        "id": "architecting-caskeycoding-com",
        "kind": "article",
        "title": "The caskeycoding.com tech stack at a glance",
        "url": "https://caskeycoding.com/blog/architecting-caskeycoding-com",
        "published_at": "2026-05-25T00:00:00Z",
        "content_sha256": "632640dd0e190b602ca0e0fa32dd32341afd349575db19a27979b25ca837c0e8",
    },
    "building-an-ai-finance-app": {
        "id": "building-an-ai-finance-app",
        "kind": "article",
        "title": "Building a Personal Finance Reviewer: What Survived the " "Rewrite",
        "url": "https://caskeycoding.com/blog/building-an-ai-finance-app",
        "published_at": "2026-05-19T00:00:00Z",
        "content_sha256": "35c045a35eb82bca29b3cfef092dc8563ff813d36fb3673090f24ba4c496d7f8",
    },
    "when-the-spec-was-wrong": {
        "id": "when-the-spec-was-wrong",
        "kind": "article",
        "title": "When the Spec Was Wrong: Rewriting a Shipped Decision",
        "url": "https://caskeycoding.com/blog/when-the-spec-was-wrong",
        "published_at": "2026-04-26T00:00:00Z",
        "content_sha256": "f874924ecd1bf2b639a1580cf86716f7a7ee916a6ead338a9b573d24ed46f71a",
    },
    "sdd-is-context-management": {
        "id": "sdd-is-context-management",
        "kind": "article",
        "title": "SDD isn't about managing AI agents, it's about managing " "context",
        "url": "https://caskeycoding.com/blog/sdd-is-context-management",
        "published_at": "2026-04-19T00:00:00Z",
        "content_sha256": "a8111a460fa5e0774b374009dfc9355e2a7a0582a980af6ea21da2c0a4e1915b",
    },
    "phone-first-production-from-a-phone": {
        "id": "phone-first-production-from-a-phone",
        "kind": "article",
        "title": "Specs in, deploys out, no keyboard",
        "url": "https://caskeycoding.com/blog/phone-first-production-from-a-phone",
        "published_at": "2026-04-18T00:00:00Z",
        "content_sha256": "0f0ceb4cd830ceed923c9c61e42ffc41315ecc229825b6e5152017938dd904de",
    },
    "building-an-ai-marathon-coach-deterministic-rules-llm-narratives-2026-nyc-marathon": {
        "id": "building-an-ai-marathon-coach-deterministic-rules-llm-narratives-2026-nyc-marathon",
        "kind": "article",
        "title": "Building "
        "an "
        "AI "
        "Marathon "
        "Coach: "
        "Deterministic "
        "Rules, "
        "LLM "
        "Narratives, "
        "and "
        "the "
        "2026 "
        "NYC "
        "Marathon",
        "url": "https://caskeycoding.com/blog/building-an-ai-marathon-coach-deterministic-rules-llm-narratives-2026-nyc-marathon",
        "published_at": "2026-04-13T00:00:00Z",
        "content_sha256": "90bfb8fea1dedd7c79fd625e1b3258e780ddce6098edcd86f3b6a886496514f0",
    },
    "designing-safety-guardrails-for-distributed-workflow-orchestration": {
        "id": "designing-safety-guardrails-for-distributed-workflow-orchestration",
        "kind": "article",
        "title": "Designing Safety "
        "Guardrails for "
        "Distributed "
        "Workflow "
        "Orchestration",
        "url": "https://caskeycoding.com/blog/designing-safety-guardrails-for-distributed-workflow-orchestration",
        "published_at": "2026-04-10T00:00:00Z",
        "content_sha256": "2dba0f1cb61fa19184f5d311819c0b79f1ce618d9a8efd5ba791171c200d4c17",
    },
    "spec-driven-development-and-the-folder-architecture-that-makes-it-work": {
        "id": "spec-driven-development-and-the-folder-architecture-that-makes-it-work",
        "kind": "article",
        "title": "Spec-Driven "
        "Development "
        "and the "
        "Folder "
        "Architecture "
        "That Makes "
        "It Work",
        "url": "https://caskeycoding.com/blog/spec-driven-development-and-the-folder-architecture-that-makes-it-work",
        "published_at": "2026-04-09T00:00:00Z",
        "content_sha256": "f2d1cb94c8eea200d0601091228ff1ec5b380795d816dbcf40fe72a4153fa9e1",
    },
    "book-review-enterprise-vibe-coding-playbook-building-real-software-with-ai": {
        "id": "book-review-enterprise-vibe-coding-playbook-building-real-software-with-ai",
        "kind": "article",
        "title": "Book "
        "Review: "
        "Enterprise "
        "Vibe "
        "Coding "
        "Playbook, "
        "Building "
        "Real "
        "Software "
        "with AI",
        "url": "https://caskeycoding.com/blog/book-review-enterprise-vibe-coding-playbook-building-real-software-with-ai",
        "published_at": "2026-04-08T00:00:00Z",
        "content_sha256": "744ff4e8c5cda552223d365d2f0b296584949e1e7d3ef64e78b22593c19dd3b0",
    },
    "welcome-building-platforms-for-scale": {
        "id": "welcome-building-platforms-for-scale",
        "kind": "article",
        "title": "Welcome: Building Platforms for Scale",
        "url": "https://caskeycoding.com/blog/welcome-building-platforms-for-scale",
        "published_at": "2025-06-12T00:00:00Z",
        "content_sha256": "bbcd6eab030759afc8b2ea2d024b2fd47e712572eaf9eb5252700a964d62750f",
    },
    "case-study-ai-marathon-coach": {
        "id": "case-study-ai-marathon-coach",
        "kind": "case-study",
        "title": "AI Marathon Coach Grounded in 28 Days of Actual " "Training Data",
        "url": "https://caskeycoding.com/case-studies/ai-marathon-coach",
        "published_at": "2026-04-14T00:00:00Z",
        "content_sha256": "0782c91a68e678990048dad123c4b4806dc05e6640d2a3f2f057bd7e6877dec6",
    },
    "case-study-ballast": {
        "id": "case-study-ballast",
        "kind": "case-study",
        "title": "An LLM System Whose Best Feature Is Refusing",
        "url": "https://caskeycoding.com/case-studies/ballast",
        "published_at": "2026-09-07T00:00:00Z",
        "content_sha256": "6c22376cf44d1e104c726239c930f6ba632b5ee2a0d3b394358331d5c8689a44",
    },
    "case-study-context-architecture": {
        "id": "case-study-context-architecture",
        "kind": "case-study",
        "title": "Context Architecture Beats Documentation Dumps",
        "url": "https://caskeycoding.com/case-studies/context-architecture",
        "published_at": "2026-09-07T00:00:00Z",
        "content_sha256": "1dd730ac6883cdda4dd24dde0edbc46f895494fda1fdf1bba4dbd5c850b9c3f9",
    },
    "case-study-crisis-reporting": {
        "id": "case-study-crisis-reporting",
        "kind": "case-study",
        "title": "Sole Owner of Enterprise Access Reporting Through the "
        "COVID-19 Disruption",
        "url": "https://caskeycoding.com/case-studies/crisis-reporting",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "d387e7ebe200ceb4d88b07a7c4ab72f77aa3d8a4e817555879b309eaeb7b79d3",
    },
    "case-study-enterprise-monitoring": {
        "id": "case-study-enterprise-monitoring",
        "kind": "case-study",
        "title": "Enterprise Monitoring Standardization and Platform " "Migration",
        "url": "https://caskeycoding.com/case-studies/enterprise-monitoring",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "475ce1bdab2e1e6c0d857657447889fc8680d9bec37b2a0280b359daccdbc4a3",
    },
    "case-study-fleet-monitoring": {
        "id": "case-study-fleet-monitoring",
        "kind": "case-study",
        "title": "Monitoring Lifecycle Platform Across Service Teams",
        "url": "https://caskeycoding.com/case-studies/fleet-monitoring",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "92ef957822b83f4f9e40ac402e65a86477839acd8c205f15e4882467fc359cd6",
    },
    "case-study-investment-analysis-tool": {
        "id": "case-study-investment-analysis-tool",
        "kind": "case-study",
        "title": "Factor-First AI Investment Platform Narrated by "
        "a Six-Persona Committee",
        "url": "https://caskeycoding.com/case-studies/investment-analysis-tool",
        "published_at": "2026-04-14T00:00:00Z",
        "content_sha256": "0fb43c0cbdb02ea78efb509b6152113508ad46911b32008ccc5bd793ef3240bd",
    },
    "case-study-mfa-at-scale": {
        "id": "case-study-mfa-at-scale",
        "kind": "case-study",
        "title": "Enterprise MFA Self-Service Platform: Web, Mobile, and QR "
        "Code Enrollment",
        "url": "https://caskeycoding.com/case-studies/mfa-at-scale",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "ba5ef76b78038ba432d354ed0adad54d4fa2e47d4baa7c18599589b88f08f95a",
    },
    "case-study-provider-limit-forecast": {
        "id": "case-study-provider-limit-forecast",
        "kind": "case-study",
        "title": "Recording AI Provider Limits and Forecasting " "When They Run Out",
        "url": "https://caskeycoding.com/case-studies/provider-limit-forecast",
        "published_at": "2026-12-07T00:00:00Z",
        "content_sha256": "cbc6da80a711b30985fef67e89d59c4e0d90431c0a889e4124f97dd53554e4c5",
    },
    "case-study-sdd-platform": {
        "id": "case-study-sdd-platform",
        "kind": "case-study",
        "title": "A One-Person Engineering Platform Run Through Spec-Driven "
        "Development",
        "url": "https://caskeycoding.com/case-studies/sdd-platform",
        "published_at": "2026-09-07T00:00:00Z",
        "content_sha256": "180c5651eaa606dccedb4f73af8592a52797380a069a5f9114e520b59cabfcd9",
    },
    "case-study-solo-fleet-node": {
        "id": "case-study-solo-fleet-node",
        "kind": "case-study",
        "title": "A Self-Governing Node in a Solo Fleet",
        "url": "https://caskeycoding.com/case-studies/solo-fleet-node",
        "published_at": "2026-09-08T00:00:00Z",
        "content_sha256": "cc81a1f22b53c5a8a630480683d253534972fb14e09c42a3c54f0bbfd9ca49c2",
    },
    "case-study-specself-starter": {
        "id": "case-study-specself-starter",
        "kind": "case-study",
        "title": "A Fork-Your-Own Life OS an AI Agent Reasons Over, "
        "Without Owning Your Data",
        "url": "https://caskeycoding.com/case-studies/specself-starter",
        "published_at": "2026-09-06T00:00:00Z",
        "content_sha256": "d1eb6e513469357b53b35d3a8fea76a427b1b56682eb70bd922f6d75f20787f8",
    },
    "case-study-workflow-orchestration": {
        "id": "case-study-workflow-orchestration",
        "kind": "case-study",
        "title": "Multi-Region Workflow Orchestration Platform",
        "url": "https://caskeycoding.com/case-studies/workflow-orchestration",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "58f7e63a3063d7d69a17f6d24bca9ff57adf2e47c577ab1a440de02b9b199eb3",
    },
    "public-mcp": {
        "id": "public-mcp",
        "kind": "article",
        "title": "Using the public MCP catalog",
        "url": "https://caskeycoding.com/mcp#public-mcp",
        "published_at": None,
        "content_sha256": "12771203c9ae42c3cf6b26a4a14e0bdaddfb0c2f62e759f858cb9a5482508e1e",
    },
    "public-mcp-methodology": {
        "id": "public-mcp-methodology",
        "kind": "methodology",
        "title": "Public content selection method",
        "url": "https://caskeycoding.com/mcp#public-mcp-methodology",
        "published_at": None,
        "content_sha256": "178751172b1fecd58595d16cc3ec05faf8d76e9510b9074dad2490686b891f83",
    },
    "public-mcp-catalog": {
        "id": "public-mcp-catalog",
        "kind": "dataset",
        "title": "Public owner-text catalog metadata",
        "url": "https://caskeycoding.com/mcp#public-mcp-catalog",
        "published_at": None,
        "content_sha256": "a6e39a7adf46878a86c11a534b8d73a565181e66de5f4fe6ed77c2d0c1503ce6",
    },
    "pokemon-project-guide": {
        "id": "pokemon-project-guide",
        "kind": "article",
        "title": "Pokemon project: what the comparison can explain",
        "url": "https://caskeycoding.com/mcp#pokemon-project-guide",
        "published_at": None,
        "content_sha256": "36f1389942672ad73a2e590420c2cc4d26628d6e431de3a12ef9f3c669f4fb49",
    },
    "pokemon-comparison-method": {
        "id": "pokemon-comparison-method",
        "kind": "methodology",
        "title": "Pokemon comparison methodology",
        "url": "https://caskeycoding.com/mcp#pokemon-comparison-method",
        "published_at": None,
        "content_sha256": "4522c9eab69c7338ba23e2126360d7ec220d0234b3fbaf868fdc68b6484096d1",
    },
    "pokemon-vs-market": {
        "id": "pokemon-vs-market",
        "kind": "dataset",
        "title": "Pokemon versus market: held dataset definition",
        "url": "https://caskeycoding.com/mcp#pokemon-vs-market",
        "published_at": None,
        "content_sha256": "aa5bd1b709a43bfb77372aeddc0bc4efb371b9784bfbb9884bbc8968523e9a19",
    },
}

_DEC19_ENTRIES = {
    **_DEC14_ENTRIES,
    "spec-driven-folder-structure-keeping-it-trustworthy": {
        "id": "spec-driven-folder-structure-keeping-it-trustworthy",
        "kind": "article",
        "title": "Spec-Driven Folder Structure: Keeping It Trustworthy",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-keeping-it-trustworthy",
        "published_at": "2026-12-16T00:00:00Z",
        "content_sha256": "3b20d2f75d45dca13ddda481a581c00ab21790581604cf16940a515223164957",
    },
    "spec-driven-folder-structure-the-work-side": {
        "id": "spec-driven-folder-structure-the-work-side",
        "kind": "article",
        "title": "Spec-Driven Folder Structure: The Work Side",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-the-work-side",
        "published_at": "2026-12-15T00:00:00Z",
        "content_sha256": "bbcac44a8d6efa7465c8f6895951a8a43d19cbfd9e3a63cda8d34aa6470f39c9",
    },
    "spec-driven-folder-structure-shared-and-per-product-folders": {
        **_DEC14_ENTRIES["spec-driven-folder-structure-shared-and-per-product-folders"],
        **{
            "content_sha256": "2a965d946694b8b94dd534681311857a94cb2fb0f804dad64afe345193fe3342"
        },
    },
    "spec-driven-folder-structure-one-spec-package": {
        **_DEC14_ENTRIES["spec-driven-folder-structure-one-spec-package"],
        **{
            "content_sha256": "77064aea6f71ce093f50eff3644e4bcc20b095cfb6daa2b04af38cadcb8122f4"
        },
    },
    "spec-driven-folder-structure-top-level-map": {
        **_DEC14_ENTRIES["spec-driven-folder-structure-top-level-map"],
        **{
            "content_sha256": "6341262ab44cb14c60a8f25304c561ca62b8be9243e20fbd8c3b6c3e7e3821ae"
        },
    },
    "orca-agent-workspace-review": {
        **_DEC14_ENTRIES["orca-agent-workspace-review"],
        **{
            "content_sha256": "41a212a021475419371b9b4b25818e45ddc014224c1c5302149485f500769670"
        },
    },
    "lesson-9-the-monthly-drill": {
        **_DEC14_ENTRIES["lesson-9-the-monthly-drill"],
        **{
            "content_sha256": "93cb31c5a95179ac31cd8e31d5a5aff0af5eb6df43b5e0714e90e337ea687afc"
        },
    },
    "lesson-8-notification-tiers": {
        **_DEC14_ENTRIES["lesson-8-notification-tiers"],
        **{
            "content_sha256": "7a62a325575af07b465e3b33da6f70ba5e5a80e3a5efe20c781ab45e62700471"
        },
    },
    "lesson-7-the-pipeline-reviews": {
        **_DEC14_ENTRIES["lesson-7-the-pipeline-reviews"],
        **{
            "content_sha256": "d04bd51e3d19ed0f1b536d6840d8b89a9cffca495452b5b467266d80dab80203"
        },
    },
    "lesson-6-the-backlog-queue": {
        **_DEC14_ENTRIES["lesson-6-the-backlog-queue"],
        **{
            "content_sha256": "488fdda758894a5f686119b0ab4f2a1bffc9b6ba7f2d176fb4eabbec62c6240d"
        },
    },
    "lesson-5-the-charter": {
        **_DEC14_ENTRIES["lesson-5-the-charter"],
        **{
            "content_sha256": "8188afadf459f9d9ba4256b86ca82781dff5e88bee51e58f337ec04e17010f80"
        },
    },
    "lesson-4-boundaries": {
        **_DEC14_ENTRIES["lesson-4-boundaries"],
        **{
            "content_sha256": "ce495e1c18c334f6e185ea98301a2c33265efed8b3c312d338031caa908654b9"
        },
    },
    "lesson-3-the-check-that-fails": {
        **_DEC14_ENTRIES["lesson-3-the-check-that-fails"],
        **{
            "content_sha256": "dfd220ac079a21cdba9d2abb17c87b12eb12aef79248e0812f16edf7be8fc636"
        },
    },
    "lesson-2-decision-records": {
        **_DEC14_ENTRIES["lesson-2-decision-records"],
        **{
            "content_sha256": "eb0c7c3d2f050446a1d534b8e846988e8e1645dc210dca2317d3c5e6ce297cac"
        },
    },
    "seven-articles-to-a-platform-that-improves-itself": {
        **_DEC14_ENTRIES["seven-articles-to-a-platform-that-improves-itself"],
        **{
            "content_sha256": "a7d499f06e497f29709cd3e4d8fd85bcb03cc41277b6c8ccf6fa5acd0dfe3e57"
        },
    },
    "lesson-1-the-spec-directory": {
        **_DEC14_ENTRIES["lesson-1-the-spec-directory"],
        **{
            "content_sha256": "7076af1ab826e921b183d300d1eacedd83238ac63a2636b0a4a658e4d7ab56e7"
        },
    },
    "what-the-sdd-playbook-did-not-cover": {
        **_DEC14_ENTRIES["what-the-sdd-playbook-did-not-cover"],
        **{
            "content_sha256": "1dd5faa062332b5eac78f9acd711134a87dc46d8667a76452aad2eeb69d443fc"
        },
    },
    "life-in-spec-files": {
        **_DEC14_ENTRIES["life-in-spec-files"],
        **{
            "content_sha256": "b9aa651b017e602c784c85259c1ded79a70a3b3fac4a0761f51307f57e1f2fce"
        },
    },
    "the-archetypes-split-by-time-not-person": {
        **_DEC14_ENTRIES["the-archetypes-split-by-time-not-person"],
        **{
            "content_sha256": "d06daa6c8066a5bd79f9debef29baab113c8f043470f388e5e356ceef6327d1a"
        },
    },
    "when-ci-costs-more-than-it-saves": {
        **_DEC14_ENTRIES["when-ci-costs-more-than-it-saves"],
        **{
            "content_sha256": "efa1e6a7ebf30cb76e96eb10bb2022794b7b2a8d0152ec5b923d1d7fd1680146"
        },
    },
    "prompt-caching-four-layers": {
        **_DEC14_ENTRIES["prompt-caching-four-layers"],
        **{
            "content_sha256": "938aec7b22455bb51bd3af3e726e24492c5a08fd43b8c53b53d26f2a6ace8cd0"
        },
    },
    "composite-what-you-trust": {
        **_DEC14_ENTRIES["composite-what-you-trust"],
        **{
            "content_sha256": "44404324cfb4759d617dffe49614926aeb34bda64396a4b1c6d85478a76dfa36"
        },
    },
    "hello-again-opus": {
        **_DEC14_ENTRIES["hello-again-opus"],
        **{
            "content_sha256": "e545e1ba53b044c44c646649fad30930db983af4fdbe696b0a5605ed625880ad"
        },
    },
    "autonomy-is-mostly-knowing-when-to-stop": {
        **_DEC14_ENTRIES["autonomy-is-mostly-knowing-when-to-stop"],
        **{
            "content_sha256": "37a8a5bfb5cd3e39b45d413478aff2231baa9f08f2fffd95ccfabdf12d9b2876"
        },
    },
    "backtesting-without-fooling-yourself": {
        **_DEC14_ENTRIES["backtesting-without-fooling-yourself"],
        **{
            "content_sha256": "6ca2ee79fef9a15ecd737f7bfab0cfc8f31855634e7c075ae42de938c4272287"
        },
    },
    "context-architecture-beats-documentation-dumps": {
        **_DEC14_ENTRIES["context-architecture-beats-documentation-dumps"],
        **{
            "content_sha256": "43e4098f7ba24559a48e2a2e047c25f7051aa0043ac2a776d46e689dafc4de07"
        },
    },
    "wiring-garmin-into-my-marathon-coach-live-data-integration": {
        **_DEC14_ENTRIES["wiring-garmin-into-my-marathon-coach-live-data-integration"],
        **{
            "content_sha256": "889416be5510087a443ae1f7ce8950baaee782489c03b6385313e9277fbbb041"
        },
    },
    "when-the-spec-was-wrong": {
        **_DEC14_ENTRIES["when-the-spec-was-wrong"],
        **{
            "content_sha256": "91420ad6c857b7636d66ad2ef61e25317961662150fa459c2f247211c863ada5"
        },
    },
    "phone-first-production-from-a-phone": {
        **_DEC14_ENTRIES["phone-first-production-from-a-phone"],
        **{
            "content_sha256": "e011df0f5bebc919977d2560f9096370052438462de72c6bceb434e93d8e7379"
        },
    },
    "spec-driven-development-and-the-folder-architecture-that-makes-it-work": {
        **_DEC14_ENTRIES[
            "spec-driven-development-and-the-folder-architecture-that-makes-it-work"
        ],
        **{
            "content_sha256": "d7e8324f2595cbfc3f3840bdd3155daad2437898a61e8ba53943d3540c8e1c8e"
        },
    },
    "case-study-crisis-reporting": {
        **_DEC14_ENTRIES["case-study-crisis-reporting"],
        **{
            "content_sha256": "1b1bf9ff16dcfd532d3ae8f789ab24ec52081d6970f86a419373d2e095dedf80"
        },
    },
    "case-study-enterprise-monitoring": {
        **_DEC14_ENTRIES["case-study-enterprise-monitoring"],
        **{
            "content_sha256": "bf6692f82097c0de158558d4727587150b2a5d7b82eb5fce25ed64453652fbd7"
        },
    },
    "case-study-fleet-monitoring": {
        **_DEC14_ENTRIES["case-study-fleet-monitoring"],
        **{
            "content_sha256": "624885695b08a773614cc2d82fc3ecdcdbdf9ae8005a10ed02179ddae5172b9f"
        },
    },
    "case-study-mfa-at-scale": {
        **_DEC14_ENTRIES["case-study-mfa-at-scale"],
        **{
            "content_sha256": "8226818a495bcc3a16705b3dd1d63f6485e4cdc39e0cdb821c6f111c5a9279fe"
        },
    },
    "case-study-provider-limit-forecast": {
        **_DEC14_ENTRIES["case-study-provider-limit-forecast"],
        **{
            "content_sha256": "e8d00bc105512ff41f2db0a8cb0f21ad34586e42d2685a84a5a548f3db92b6ca"
        },
    },
    "case-study-workflow-orchestration": {
        **_DEC14_ENTRIES["case-study-workflow-orchestration"],
        **{
            "content_sha256": "31c8746efabb7de0b685f22e3da9e92814ab2c4494d7aadb952c32e50fafca68"
        },
    },
}

_DEC20_ENTRIES = {
    **_DEC19_ENTRIES,
    "spec-driven-folder-structure-keeping-it-trustworthy": {
        **_DEC19_ENTRIES["spec-driven-folder-structure-keeping-it-trustworthy"],
        **{
            "content_sha256": "523a9c4d1ba20a4f39a1ceeebd2bd8cee1acbae8a879d8c34b7f0b47dcfe66ca"
        },
    },
    "spec-driven-folder-structure-the-work-side": {
        **_DEC19_ENTRIES["spec-driven-folder-structure-the-work-side"],
        **{
            "content_sha256": "ccca419cb37169e578197e48484e027f84bc1b39876bc633d85f8a45a06215c1"
        },
    },
    "spec-driven-folder-structure-shared-and-per-product-folders": {
        **_DEC19_ENTRIES["spec-driven-folder-structure-shared-and-per-product-folders"],
        **{
            "content_sha256": "f48c662529b6ccc821da94f228e50a6ff416784ba57dbb38b8f6da4c80471d1b"
        },
    },
    "spec-driven-folder-structure-top-level-map": {
        **_DEC19_ENTRIES["spec-driven-folder-structure-top-level-map"],
        **{
            "content_sha256": "826f8a0720c802b0fef2c8f3e718f431199aaf88ef228d1a43758ce133c3999b"
        },
    },
    "perplexity-integration": {
        **_DEC19_ENTRIES["perplexity-integration"],
        **{
            "content_sha256": "425cafbcd3d713861ba682b1778da784c214309659e077c2da054d3ea45a0c97"
        },
    },
    "six-weeks-with-claude-duet": {
        **_DEC19_ENTRIES["six-weeks-with-claude-duet"],
        **{
            "content_sha256": "1edd6d4228e5f94c5cc6dddf9b047ef5e93f5d64a6b64227cd67841a1a348f3f"
        },
    },
    "nvidia-dgx-spark-christmas-list": {
        **_DEC19_ENTRIES["nvidia-dgx-spark-christmas-list"],
        **{
            "content_sha256": "5bf6100cc9e87889521dd7557cca6de79abc981e32a87ceb575be42d6d4ce9a9"
        },
    },
    "indexnow-integration": {
        **_DEC19_ENTRIES["indexnow-integration"],
        **{
            "content_sha256": "ffc23700c4faddb84648a6a1a9a64192964c9cbb8c39573440bd4dae8c4eb066"
        },
    },
    "financial-modeling-prep-integration": {
        **_DEC19_ENTRIES["financial-modeling-prep-integration"],
        **{
            "content_sha256": "e8acefaf28e633868147fb681b6dda92eb9c592d421ccc743f76c1b66e5195c2"
        },
    },
    "runbook-librarian-on-an-orange-pi": {
        **_DEC19_ENTRIES["runbook-librarian-on-an-orange-pi"],
        **{
            "content_sha256": "d709f3ed4c217bba3bade8bbb6d672fd6637e405725886ff28ccc93077761a95"
        },
    },
    "an-empty-edgar-result-has-three-meanings": {
        **_DEC19_ENTRIES["an-empty-edgar-result-has-three-meanings"],
        **{
            "title": "An Empty SEC EDGAR Result Has Three Meanings",
            "content_sha256": "76dd55f4cc959284449d455376d3733c0e840e18a8f4134a7d0ae94e0279d473",
        },
    },
    "memory-across-agent-sessions": {
        **_DEC19_ENTRIES["memory-across-agent-sessions"],
        **{
            "content_sha256": "f5739363db3b4d2ebe8c544991cd431aa6f61d1c4ec578c9cc3b31806aa824b4"
        },
    },
    "orca-agent-workspace-review": {
        **_DEC19_ENTRIES["orca-agent-workspace-review"],
        **{
            "content_sha256": "ef03d3400098410ec4521495b6423d1c657129da3a41f940193fc4dc364b88a4"
        },
    },
    "the-wall-behind-the-wall": {
        **_DEC19_ENTRIES["the-wall-behind-the-wall"],
        **{
            "content_sha256": "d1b6a5e5bc0aeff662a13741e68acac0fd67f59f832e728a33110ef1037cbe0e"
        },
    },
    "i-asked-the-platform-to-make-art": {
        **_DEC19_ENTRIES["i-asked-the-platform-to-make-art"],
        **{
            "content_sha256": "66a388f73e8692d993bb24636821b18c487f41894bd63494641e89e48b6c59e0"
        },
    },
    "lesson-9-the-monthly-drill": {
        **_DEC19_ENTRIES["lesson-9-the-monthly-drill"],
        **{
            "content_sha256": "86abb3556effa012547f3a459f1d5100c8fa3688025ea06482b0e8b0d1ff758b"
        },
    },
    "lesson-8-notification-tiers": {
        **_DEC19_ENTRIES["lesson-8-notification-tiers"],
        **{
            "content_sha256": "be8d36bf4212b4f5c0732aced26d26ec89633fa08ed94d92e01ee64c654ebbdf"
        },
    },
    "lesson-7-the-pipeline-reviews": {
        **_DEC19_ENTRIES["lesson-7-the-pipeline-reviews"],
        **{
            "content_sha256": "1ca732b8343eed0b272ca5ee5824cf6069e54924ca3d7b427befea409161c31b"
        },
    },
    "lesson-6-the-backlog-queue": {
        **_DEC19_ENTRIES["lesson-6-the-backlog-queue"],
        **{
            "content_sha256": "7cea279d5b88e1b26a66afe5a4d274ddaf19e66472d996d8c6a1c46eedef9901"
        },
    },
    "how-many-ai-coding-agents-at-once": {
        **_DEC19_ENTRIES["how-many-ai-coding-agents-at-once"],
        **{
            "content_sha256": "d814758d20b8e53d7037a07b889e8c0f6947826601fae712bc091ca6602f778e"
        },
    },
    "how-to-make-an-llm-say-i-dont-know": {
        **_DEC19_ENTRIES["how-to-make-an-llm-say-i-dont-know"],
        **{
            "content_sha256": "a3473189f6387fa94ea17d49fe989baf61774e545f4523246fcd64a5ddb48a43"
        },
    },
    "how-to-read-a-3d-option-greeks-surface": {
        **_DEC19_ENTRIES["how-to-read-a-3d-option-greeks-surface"],
        **{
            "content_sha256": "f5483c6c94258b64b845eb3908b045ac86c74c24d2c224352086fe9632a97a1f"
        },
    },
    "how-to-tell-when-the-yield-curve-has-inverted": {
        **_DEC19_ENTRIES["how-to-tell-when-the-yield-curve-has-inverted"],
        **{
            "content_sha256": "c7e9ca8f8d470515b859af4cdb514a45d1c341f7d04f84036da1f8a520c656ba"
        },
    },
    "what-a-month-of-ai-coding-agents-costs": {
        **_DEC19_ENTRIES["what-a-month-of-ai-coding-agents-costs"],
        **{
            "content_sha256": "2444aebc7b5c0e869dd210ed82437e916cd93b76611cbab101fcd73fad9aa11d"
        },
    },
    "lesson-4-boundaries": {
        **_DEC19_ENTRIES["lesson-4-boundaries"],
        **{
            "content_sha256": "d331fe9919bb381e7d4b4e06639ca57b96a4f5b94ed86aa6147817660e5ba163"
        },
    },
    "lesson-3-the-check-that-fails": {
        **_DEC19_ENTRIES["lesson-3-the-check-that-fails"],
        **{
            "content_sha256": "5f639545a6e69b8dab6685a4c9b82b1af5dae7e8f38234bea4c171f17dd309c8"
        },
    },
    "a-summer-of-sharpening": {
        **_DEC19_ENTRIES["a-summer-of-sharpening"],
        **{
            "content_sha256": "50a462b36e6689cdcbec5472239e2151e5ea0789099ea2a2fd4605328df5c988"
        },
    },
    "seven-articles-to-a-platform-that-improves-itself": {
        **_DEC19_ENTRIES["seven-articles-to-a-platform-that-improves-itself"],
        **{
            "content_sha256": "770b042ee890e216a0bb3b1fc1ceac35da97a02758850c4e34f1e2dde68f4bd5"
        },
    },
    "autopsy-five-ten": {
        **_DEC19_ENTRIES["autopsy-five-ten"],
        **{
            "content_sha256": "9e5eefe3a6a043d40a1e5e12de84e1523043dbd47453ec134853f6a03498f0fb"
        },
    },
    "how-this-site-is-organized": {
        **_DEC19_ENTRIES["how-this-site-is-organized"],
        **{
            "content_sha256": "fe5fd3e0d2d887a16197683eb21876db5cadd3435766e86089bc1343476cca09"
        },
    },
    "the-pipeline-that-ate-itself": {
        **_DEC19_ENTRIES["the-pipeline-that-ate-itself"],
        **{
            "content_sha256": "4cf9ae2462b6fae50f530e73b44b24079a227eb4989d79f238dd0ca1e49e32cb"
        },
    },
    "fable-thinks-opus-builds-kimi-types": {
        **_DEC19_ENTRIES["fable-thinks-opus-builds-kimi-types"],
        **{
            "content_sha256": "89730562d41dbc34e2098eb6d281602566d525140990bf4e03c7d76960b4f658"
        },
    },
    "the-binder-and-the-benchmark": {
        **_DEC19_ENTRIES["the-binder-and-the-benchmark"],
        **{
            "content_sha256": "089b65836c9223c6266fcd384ed0f77854019cf739a8420625dd3d28a0d948ba"
        },
    },
    "when-your-method-repo-and-your-product-dont-talk": {
        **_DEC19_ENTRIES["when-your-method-repo-and-your-product-dont-talk"],
        **{
            "content_sha256": "82dfff6351db3824b653dce7044b8e2efbf5b836151adda29206654b34a166f8"
        },
    },
    "what-the-sdd-playbook-did-not-cover": {
        **_DEC19_ENTRIES["what-the-sdd-playbook-did-not-cover"],
        **{
            "content_sha256": "08db483abaffd6701fcab6e83c15cfd9df92ceac42f5364d1d93e6ee0567319a"
        },
    },
    "pricing-215-million-options-a-second": {
        **_DEC19_ENTRIES["pricing-215-million-options-a-second"],
        **{
            "content_sha256": "5ccb8a55db41bb2eb4523a9839f4903a7005aa3fbe7646b6f957f956645e272f"
        },
    },
    "markets-in-three-dimensions": {
        **_DEC19_ENTRIES["markets-in-three-dimensions"],
        **{
            "content_sha256": "de08b9df6e8bd21ab06f5a3cb424649c909ae78dbee12be6f4ae0f3290d1c0dd"
        },
    },
    "a-market-workstation-in-one-file": {
        **_DEC19_ENTRIES["a-market-workstation-in-one-file"],
        **{
            "content_sha256": "5c7b170b2ac369e9bf619c4bd9d60d977a689e59117e83e8f11b42e6eeaa4e1e"
        },
    },
    "institutional-memory-for-a-team-of-one": {
        **_DEC19_ENTRIES["institutional-memory-for-a-team-of-one"],
        **{
            "content_sha256": "ff1603d4542510d0e3a040ea25ed82252ef2ac21a1334504b00d79c6314927a3"
        },
    },
    "when-ci-costs-more-than-it-saves": {
        **_DEC19_ENTRIES["when-ci-costs-more-than-it-saves"],
        **{
            "content_sha256": "09121afb4abf35206ca177ddc93971caeb033b137f668fe22f3f564309d56b29"
        },
    },
    "ballast-an-llm-that-says-i-dont-know": {
        **_DEC19_ENTRIES["ballast-an-llm-that-says-i-dont-know"],
        **{
            "content_sha256": "7a1d84d6bcf843d87e20712a3ff65646b247c77dec4c1145a7e260b552088c27"
        },
    },
    "prompt-caching-four-layers": {
        **_DEC19_ENTRIES["prompt-caching-four-layers"],
        **{
            "content_sha256": "4990e0f7bd56b69af10d25c0f13ffc868bdbaf09fcda77bb34305a7fd35d5ecd"
        },
    },
    "hello-again-opus": {
        **_DEC19_ENTRIES["hello-again-opus"],
        **{
            "content_sha256": "bb96c7862a799f26352605b06455330b8a4734c0b82032ed805e6796febc57b7"
        },
    },
    "autonomy-is-mostly-knowing-when-to-stop": {
        **_DEC19_ENTRIES["autonomy-is-mostly-knowing-when-to-stop"],
        **{
            "content_sha256": "252ed30016826afeefe0caab25b402899f43c497c02b483d27f3fc53b8f8ccd5"
        },
    },
    "backtesting-without-fooling-yourself": {
        **_DEC19_ENTRIES["backtesting-without-fooling-yourself"],
        **{
            "content_sha256": "8e7325972b4d7e489acbf8c7c5a164941166814bfd98f1e30f26b90e92be22a9"
        },
    },
    "goodbye-opus-hello-fable": {
        **_DEC19_ENTRIES["goodbye-opus-hello-fable"],
        **{
            "content_sha256": "d28dfa2715114211f22fa2ef773a17ee418d351aee392e7fd0adfe7cd1b035a0"
        },
    },
    "context-architecture-beats-documentation-dumps": {
        **_DEC19_ENTRIES["context-architecture-beats-documentation-dumps"],
        **{
            "content_sha256": "ed170c97978441a4dcb91b5d0d1d9f8267c3d36e7105ab1fa254db98c2634cf8"
        },
    },
    "wiring-garmin-into-my-marathon-coach-live-data-integration": {
        **_DEC19_ENTRIES["wiring-garmin-into-my-marathon-coach-live-data-integration"],
        **{
            "content_sha256": "fd34805303debf16408ee1c1fcb8a4d33b3653af83b60ca2c8e1414f53c14a0a"
        },
    },
    "architecting-caskeycoding-com": {
        **_DEC19_ENTRIES["architecting-caskeycoding-com"],
        **{
            "content_sha256": "86aadca3b7c9d87bed336fb7e27b9cb5f6a8c44b063f235a4d0886212bfc109a"
        },
    },
    "sdd-is-context-management": {
        **_DEC19_ENTRIES["sdd-is-context-management"],
        **{
            "content_sha256": "7433873f9a9be5e0f71664c5b86368397644b92a52005468596650b145298037"
        },
    },
    "phone-first-production-from-a-phone": {
        **_DEC19_ENTRIES["phone-first-production-from-a-phone"],
        **{
            "content_sha256": "bd99a44a0cd6ce82e563b66812527f032c697f0d35c37fee922958ae83b1b930"
        },
    },
    "building-an-ai-marathon-coach-deterministic-rules-llm-narratives-2026-nyc-marathon": {
        **_DEC19_ENTRIES[
            "building-an-ai-marathon-coach-deterministic-rules-llm-narratives-2026-nyc-marathon"
        ],
        **{
            "content_sha256": "df4986c391705c161a7556826587ebd508f3a0547fdd791097e431128f9461d5"
        },
    },
    "designing-safety-guardrails-for-distributed-workflow-orchestration": {
        **_DEC19_ENTRIES[
            "designing-safety-guardrails-for-distributed-workflow-orchestration"
        ],
        **{
            "content_sha256": "ecb1a91c7cfe60adcfe412a53eea95eb02f28fe698042bad578722ef644dc23a"
        },
    },
    "spec-driven-development-and-the-folder-architecture-that-makes-it-work": {
        **_DEC19_ENTRIES[
            "spec-driven-development-and-the-folder-architecture-that-makes-it-work"
        ],
        **{
            "content_sha256": "e9021670a1688d991f5ae5091c676460891e3a3764c35d49f7b3728b4f3e0ffc"
        },
    },
    "welcome-building-platforms-for-scale": {
        **_DEC19_ENTRIES["welcome-building-platforms-for-scale"],
        **{
            "content_sha256": "1f1dd786fabd0e7a5449cbfe6f5cb872a6ab316c93105a190cde793c23a61053"
        },
    },
}

_SEED_SNAPSHOTS = (
    (
        "2026-12-14T00:52:07Z",
        "6790cfdf33db958a7bbb1b1b4955e02c8aa224f1",
        _DEC14_ENTRIES,
    ),
    (
        "2026-12-19T20:03:53Z",
        "edc4daf5b13a64810cac0bcab9771e49e93bed31",
        _DEC19_ENTRIES,
    ),
    (
        "2026-12-20T22:51:16Z",
        "c06d23c09012dc9ea9d43ccd9e0593685e266830",
        _DEC20_ENTRIES,
    ),
)


def _ledger_sha256(entries: dict) -> str:
    return hashlib.sha256(
        json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


SNAPSHOTS: dict[str, dict] = {
    snapshot_at: {
        "snapshot_at": snapshot_at,
        "source_commit": source_commit,
        "entries": entries,
        "ledger_sha256": _ledger_sha256(entries),
    }
    for snapshot_at, source_commit, entries in _SEED_SNAPSHOTS
}


def _invalid_request():
    from .content import InvalidRequest

    return InvalidRequest()


def _encode_cursor(snapshot_at: str, ledger_sha256: str, kind: str | None) -> str:
    payload = {"snapshot_at": snapshot_at, "ledger_sha256": ledger_sha256, "kind": kind}
    return base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")


def _decode_cursor(raw: str) -> dict:
    try:
        if not isinstance(raw, str) or len(raw) > 512 or not raw:
            raise ValueError()
        decoded = base64.b64decode(
            raw.encode("ascii"), altchars=b"-_", validate=True
        ).decode("utf-8")
        payload = json.loads(decoded)
        if not isinstance(payload, dict) or set(payload) != {
            "snapshot_at",
            "ledger_sha256",
            "kind",
        }:
            raise ValueError()
        snapshot_at = payload["snapshot_at"]
        ledger_sha256 = payload["ledger_sha256"]
        kind = payload["kind"]
        if not isinstance(snapshot_at, str) or not snapshot_at or len(snapshot_at) > 80:
            raise ValueError()
        if not isinstance(ledger_sha256, str) or not re.fullmatch(
            r"[0-9a-f]{64}", ledger_sha256
        ):
            raise ValueError()
        if kind not in {
            None,
            "article",
            "case-study",
            "dataset",
            "methodology",
            "lab",
            "art",
        }:
            raise ValueError()
        return payload
    except (ValueError, TypeError, UnicodeError):
        raise _invalid_request() from None


def _snapshot_datetime(snapshot_at: str) -> datetime:
    return datetime.fromisoformat(snapshot_at.replace("Z", "+00:00"))


def _envelope(
    *,
    tool_version: str,
    data: dict,
    pagination: dict,
    artifact_count: int,
    limitations: list[str],
) -> dict:
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": "Retained public snapshots are identified by snapshot_at rather than a single observation date",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {
            "basis": "Pinned public content-bundle and owner-guide snapshots from repository history",
            "artifact_count": artifact_count,
        },
        "status": "ok",
        "sources": [
            {
                "provider": "caskeycoding.com public content snapshots",
                "citation": "https://caskeycoding.com/mcp",
                "retrieved_at": SNAPSHOT_AT,
            }
        ],
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": limitations,
        "pagination": pagination,
        "data": data,
    }


def _resync_envelope(tool_version: str, latest_snapshot_at: str) -> dict:
    data = {
        "resync_required": True,
        "changes": [],
        "next_cursor": None,
        "current_snapshot_at": latest_snapshot_at,
        "previous_snapshot_at": None,
    }
    pagination = {
        "next_cursor": None,
        "truncated": False,
        "count": 0,
        "total_count": None,
    }
    return _envelope(
        tool_version=tool_version,
        data=data,
        pagination=pagination,
        artifact_count=len(SNAPSHOTS[latest_snapshot_at]["entries"]),
        limitations=[*BASE_LIMITATIONS, RESYNC_LIMITATION],
    )


def execute(
    name: str, args, tool_version: str = "1.4.1", *, now: datetime | None = None
) -> dict:
    if name not in TOOLS:
        raise _invalid_request()
    if isinstance(args, dict):
        args = PublicChangesInput.model_validate(args)
    now = datetime.now(UTC) if now is None else now
    if now.tzinfo is None or now.utcoffset() is None:
        raise _invalid_request()
    ordered = sorted(SNAPSHOTS)
    earliest_snapshot_at = ordered[0]
    latest_snapshot_at = ordered[-1]
    latest = SNAPSHOTS[latest_snapshot_at]
    current = latest["entries"]
    previous = SNAPSHOTS[earliest_snapshot_at]["entries"]
    previous_snapshot_at = earliest_snapshot_at
    withdrawn_ids = latest.get("withdrawn_ids", frozenset())
    if args.since_cursor is not None:
        cur = _decode_cursor(args.since_cursor)
        if cur["kind"] != args.kind:
            raise _invalid_request()
        cursor_snapshot_at = cur["snapshot_at"]
        if cursor_snapshot_at not in SNAPSHOTS:
            out = _resync_envelope(tool_version, latest_snapshot_at)
            return PublicChangesResult.model_validate(out, strict=True).model_dump()
        snapshot = SNAPSHOTS[cursor_snapshot_at]
        if cur["ledger_sha256"] != snapshot["ledger_sha256"]:
            raise _invalid_request()
        snapshot_dt = _snapshot_datetime(cursor_snapshot_at)
        latest_dt = _snapshot_datetime(latest_snapshot_at)
        if snapshot_dt > latest_dt:
            raise _invalid_request()
        if now - snapshot_dt > timedelta(days=CURSOR_MAX_AGE_DAYS):
            out = _resync_envelope(tool_version, latest_snapshot_at)
            return PublicChangesResult.model_validate(out, strict=True).model_dump()
        previous = snapshot["entries"]
        previous_snapshot_at = cursor_snapshot_at
        withdrawn_ids = latest.get("withdrawn_ids", frozenset())
    all_changes = diff_entries(
        previous, current, withdrawn_ids=withdrawn_ids, kind=args.kind
    )
    page_changes = all_changes[:MAX_DIFF_ROWS]
    truncated = len(all_changes) > len(page_changes)
    next_cursor = _encode_cursor(latest_snapshot_at, latest["ledger_sha256"], args.kind)
    data = {
        "resync_required": False,
        "changes": page_changes,
        "next_cursor": next_cursor,
        "current_snapshot_at": latest_snapshot_at,
        "previous_snapshot_at": previous_snapshot_at,
    }
    pagination = {
        "next_cursor": next_cursor,
        "truncated": truncated,
        "count": len(page_changes),
        "total_count": len(all_changes),
    }
    out = _envelope(
        tool_version=tool_version,
        data=data,
        pagination=pagination,
        artifact_count=len(current),
        limitations=BASE_LIMITATIONS,
    )
    return PublicChangesResult.model_validate(out, strict=True).model_dump()
