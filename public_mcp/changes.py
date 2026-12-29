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
SNAPSHOT_AT = "2026-12-28T13:45:23+00:00"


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

_DEC28_ENTRIES = {
    "contract-checks-borrowed-from-rattle": {
        "id": "contract-checks-borrowed-from-rattle",
        "kind": "article",
        "title": "Contract Checks Borrowed From " "Rattle",
        "url": "https://caskeycoding.com/blog/contract-checks-borrowed-from-rattle",
        "published_at": "2026-12-23T00:00:00Z",
        "content_sha256": "148883b5e1104b81fae12703fe105c726c6cedfc55c9bb5cad421cfd8909a3ff",
    },
    "serverless-mcp-aws-lambda-100-score": {
        "id": "serverless-mcp-aws-lambda-100-score",
        "kind": "article",
        "title": "Building a 100/100 Serverless MCP " "Server on AWS Lambda",
        "url": "https://caskeycoding.com/blog/serverless-mcp-aws-lambda-100-score",
        "published_at": "2026-12-23T00:00:00Z",
        "content_sha256": "c08c7a5bf3d79709444eaf7dc69bfd31852f6220e434436bed2082d50346a06e",
    },
    "spec-driven-folder-structure-keeping-it-trustworthy": {
        "id": "spec-driven-folder-structure-keeping-it-trustworthy",
        "kind": "article",
        "title": "Spec-Driven Folder " "Structure: Keeping " "It Trustworthy",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-keeping-it-trustworthy",
        "published_at": "2026-12-16T00:00:00Z",
        "content_sha256": "ae8d938b366366bee824a1c4633b60da6db958d0c29d9a2d49c8f97bc494e4ef",
    },
    "spec-driven-folder-structure-the-work-side": {
        "id": "spec-driven-folder-structure-the-work-side",
        "kind": "article",
        "title": "Spec-Driven Folder " "Structure: The Work Side",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-the-work-side",
        "published_at": "2026-12-15T00:00:00Z",
        "content_sha256": "ccca419cb37169e578197e48484e027f84bc1b39876bc633d85f8a45a06215c1",
    },
    "spec-driven-folder-structure-shared-and-per-product-folders": {
        "id": "spec-driven-folder-structure-shared-and-per-product-folders",
        "kind": "article",
        "title": "Spec-Driven "
        "Folder "
        "Structure: "
        "Shared and "
        "Per-Product "
        "Folders",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-shared-and-per-product-folders",
        "published_at": "2026-12-13T00:00:00Z",
        "content_sha256": "fb564a86a1a98b6b569f30aa9b1171528a4113848ff77117cc04bf4c4121e138",
    },
    "spec-driven-folder-structure-one-spec-package": {
        "id": "spec-driven-folder-structure-one-spec-package",
        "kind": "article",
        "title": "Spec-Driven Folder " "Structure: One Spec " "Package",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-one-spec-package",
        "published_at": "2026-12-12T00:00:00Z",
        "content_sha256": "77064aea6f71ce093f50eff3644e4bcc20b095cfb6daa2b04af38cadcb8122f4",
    },
    "spec-driven-folder-structure-top-level-map": {
        "id": "spec-driven-folder-structure-top-level-map",
        "kind": "article",
        "title": "Spec-Driven Folder " "Structure: The Top-Level Map",
        "url": "https://caskeycoding.com/blog/spec-driven-folder-structure-top-level-map",
        "published_at": "2026-12-10T00:00:00Z",
        "content_sha256": "7d39f44c8b0ee5d48aecdc652f24a85d08f3f2a2293bc8f06ec3ecf88cb89994",
    },
    "perplexity-integration": {
        "id": "perplexity-integration",
        "kind": "article",
        "title": "Perplexity Integration",
        "url": "https://caskeycoding.com/blog/perplexity-integration",
        "published_at": "2026-12-09T00:00:00Z",
        "content_sha256": "ca6c3d0ef03380fd46d64c347996b15a260822a1fd9416cd47972fddda234b30",
    },
    "six-weeks-with-claude-duet": {
        "id": "six-weeks-with-claude-duet",
        "kind": "article",
        "title": "Six Weeks With Claude Duet: What Got " "Finished and What Did Not",
        "url": "https://caskeycoding.com/blog/six-weeks-with-claude-duet",
        "published_at": "2026-12-08T00:00:00Z",
        "content_sha256": "cd42d922ec7e5bd0648c47dd1270e8385208d15404616d29748156b5ab91108e",
    },
    "nvidia-dgx-spark-christmas-list": {
        "id": "nvidia-dgx-spark-christmas-list",
        "kind": "article",
        "title": "The NVIDIA DGX Spark Is on My Christmas " "List",
        "url": "https://caskeycoding.com/blog/nvidia-dgx-spark-christmas-list",
        "published_at": "2026-12-07T00:00:00Z",
        "content_sha256": "0bcc991ab6013acaa7edfdadf8d9e48e0a3758e8133185c79b15dc737c09bef7",
    },
    "indexnow-integration": {
        "id": "indexnow-integration",
        "kind": "article",
        "title": "IndexNow Integration",
        "url": "https://caskeycoding.com/blog/indexnow-integration",
        "published_at": "2026-12-06T00:00:00Z",
        "content_sha256": "ffc23700c4faddb84648a6a1a9a64192964c9cbb8c39573440bd4dae8c4eb066",
    },
    "financial-modeling-prep-integration": {
        "id": "financial-modeling-prep-integration",
        "kind": "article",
        "title": "Financial Modeling Prep Integration",
        "url": "https://caskeycoding.com/blog/financial-modeling-prep-integration",
        "published_at": "2026-12-05T00:00:00Z",
        "content_sha256": "e8acefaf28e633868147fb681b6dda92eb9c592d421ccc743f76c1b66e5195c2",
    },
    "runbook-librarian-on-an-orange-pi": {
        "id": "runbook-librarian-on-an-orange-pi",
        "kind": "article",
        "title": "Running a Runbook Librarian on an " "Orange Pi",
        "url": "https://caskeycoding.com/blog/runbook-librarian-on-an-orange-pi",
        "published_at": "2026-12-03T00:00:00Z",
        "content_sha256": "a320a4db90dac26b953815ba38bde819ce09e0998d22a796a028c812a1fbc70f",
    },
    "an-empty-edgar-result-has-three-meanings": {
        "id": "an-empty-edgar-result-has-three-meanings",
        "kind": "article",
        "title": "An Empty SEC EDGAR Result Has " "Three Meanings",
        "url": "https://caskeycoding.com/blog/an-empty-edgar-result-has-three-meanings",
        "published_at": "2026-12-02T00:00:00Z",
        "content_sha256": "ea43ff6c30fd0a3db266c82384ce12a781dd38e2df198e106e83b0dba8aec188",
    },
    "memory-across-agent-sessions": {
        "id": "memory-across-agent-sessions",
        "kind": "article",
        "title": "Giving Coding Agents a Memory That " "Outlasts the Session",
        "url": "https://caskeycoding.com/blog/memory-across-agent-sessions",
        "published_at": "2026-12-01T00:00:00Z",
        "content_sha256": "4fac5711005a212ea958d5d00263b3c0391e97a31ed610abdd914de6107d3fa0",
    },
    "orca-agent-workspace-review": {
        "id": "orca-agent-workspace-review",
        "kind": "article",
        "title": "One app instead of three: ten days with "
        "Orca, the open-source agent workspace",
        "url": "https://caskeycoding.com/blog/orca-agent-workspace-review",
        "published_at": "2026-11-27T00:00:00Z",
        "content_sha256": "f0c5271b8d15dec83b013df5d16a8ab1da560f436f380fa1818ed54d81078adf",
    },
    "the-wall-behind-the-wall": {
        "id": "the-wall-behind-the-wall",
        "kind": "article",
        "title": "The Wall Behind the Wall: Reading Walked Into " "on Purpose",
        "url": "https://caskeycoding.com/blog/the-wall-behind-the-wall",
        "published_at": "2026-11-20T00:00:00Z",
        "content_sha256": "2ec14278a466749c9d344cf57880b4e94b7223a937e5e3a9cc29a5d6d91693a5",
    },
    "the-rules-my-coding-agents-work-under": {
        "id": "the-rules-my-coding-agents-work-under",
        "kind": "article",
        "title": "Coding agent rules that hold, and " "the guard that did not",
        "url": "https://caskeycoding.com/blog/the-rules-my-coding-agents-work-under",
        "published_at": "2026-11-12T00:00:00Z",
        "content_sha256": "50ad12efddf09c29b03d7267d0458b3762a4227258b6610377fb29d81718b8cf",
    },
    "what-survives-when-the-session-dies": {
        "id": "what-survives-when-the-session-dies",
        "kind": "article",
        "title": "What survives when the session dies",
        "url": "https://caskeycoding.com/blog/what-survives-when-the-session-dies",
        "published_at": "2026-11-12T00:00:00Z",
        "content_sha256": "fba4e9c5428288b835d5310a6184207a0e4b3056ba06558591460adee6549621",
    },
    "garmin-data-in-my-journal-official-personal-api": {
        "id": "garmin-data-in-my-journal-official-personal-api",
        "kind": "article",
        "title": "How I Built Garmin Data " "Into SpecSelf, My " "Journal",
        "url": "https://caskeycoding.com/blog/garmin-data-in-my-journal-official-personal-api",
        "published_at": "2026-11-04T00:00:00Z",
        "content_sha256": "f4d1f01afb50425965150029dd3087c2ae37cf23ef6c6269b36098fe74a431d0",
    },
    "the-marathon-i-wanted-my-kids-to-see": {
        "id": "the-marathon-i-wanted-my-kids-to-see",
        "kind": "article",
        "title": "The Marathon I Wanted My Kids to " "See",
        "url": "https://caskeycoding.com/blog/the-marathon-i-wanted-my-kids-to-see",
        "published_at": "2026-11-02T00:00:00Z",
        "content_sha256": "0548bdb23238b3f7770af711bfce9c463f17212ec5238972daceb01cda5bb492",
    },
    "i-asked-the-platform-to-make-art": {
        "id": "i-asked-the-platform-to-make-art",
        "kind": "article",
        "title": "I asked the platform to make art",
        "url": "https://caskeycoding.com/blog/i-asked-the-platform-to-make-art",
        "published_at": "2026-10-26T00:00:00Z",
        "content_sha256": "66a388f73e8692d993bb24636821b18c487f41894bd63494641e89e48b6c59e0",
    },
    "lesson-9-the-monthly-drill": {
        "id": "lesson-9-the-monthly-drill",
        "kind": "article",
        "title": "Lesson 9: Test Your Git Hooks, CI Checks, " "and Merge Rules",
        "url": "https://caskeycoding.com/blog/lesson-9-the-monthly-drill",
        "published_at": "2026-10-14T00:00:00Z",
        "content_sha256": "86abb3556effa012547f3a459f1d5100c8fa3688025ea06482b0e8b0d1ff758b",
    },
    "lesson-8-notification-tiers": {
        "id": "lesson-8-notification-tiers",
        "kind": "article",
        "title": "Lesson 8: Schedule Agent Runs and Configure " "Alerts",
        "url": "https://caskeycoding.com/blog/lesson-8-notification-tiers",
        "published_at": "2026-10-11T00:00:00Z",
        "content_sha256": "be8d36bf4212b4f5c0732aced26d26ec89633fa08ed94d92e01ee64c654ebbdf",
    },
    "lesson-7-the-pipeline-reviews": {
        "id": "lesson-7-the-pipeline-reviews",
        "kind": "article",
        "title": "Lesson 7: Automate Code Review, Merge "
        "Checks, and Deployment Verification",
        "url": "https://caskeycoding.com/blog/lesson-7-the-pipeline-reviews",
        "published_at": "2026-10-09T00:00:00Z",
        "content_sha256": "1ca732b8343eed0b272ca5ee5824cf6069e54924ca3d7b427befea409161c31b",
    },
    "lesson-6-the-backlog-queue": {
        "id": "lesson-6-the-backlog-queue",
        "kind": "article",
        "title": "Lesson 6: Build a Task Queue Agents Can " "Follow",
        "url": "https://caskeycoding.com/blog/lesson-6-the-backlog-queue",
        "published_at": "2026-10-06T00:00:00Z",
        "content_sha256": "942d68848f9b14faaea13fc67298aeae219d19ac80aacc663d483f429e16ee41",
    },
    "lesson-5-the-charter": {
        "id": "lesson-5-the-charter",
        "kind": "article",
        "title": "Lesson 5: Define What Agents Can Do Without " "Approval",
        "url": "https://caskeycoding.com/blog/lesson-5-the-charter",
        "published_at": "2026-10-04T00:00:00Z",
        "content_sha256": "8188afadf459f9d9ba4256b86ca82781dff5e88bee51e58f337ec04e17010f80",
    },
    "eight-minute-french-flashcards": {
        "id": "eight-minute-french-flashcards",
        "kind": "article",
        "title": "Eight minutes to an app, and what that " "leaves to teach",
        "url": "https://caskeycoding.com/blog/eight-minute-french-flashcards",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "409a27137fb8b17c5b0ba7d89a63c72a2a5eea88a57fbe487802677549cf144b",
    },
    "how-do-you-know-the-compiler-vectorized-your-loop": {
        "id": "how-do-you-know-the-compiler-vectorized-your-loop",
        "kind": "article",
        "title": "How do you know the " "compiler actually " "vectorized your loop?",
        "url": "https://caskeycoding.com/blog/how-do-you-know-the-compiler-vectorized-your-loop",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "e7a79ea5f9b359cd441e9c6a0e882c320f26b81c3b8f28d70b2069e94cf1e67d",
    },
    "how-many-ai-coding-agents-at-once": {
        "id": "how-many-ai-coding-agents-at-once",
        "kind": "article",
        "title": "How many AI coding agents can you " "actually run at once?",
        "url": "https://caskeycoding.com/blog/how-many-ai-coding-agents-at-once",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "bce378734d728788537c3db3523d52d1361e516afa0bc5480fb73c65db041b90",
    },
    "how-to-make-an-llm-say-i-dont-know": {
        "id": "how-to-make-an-llm-say-i-dont-know",
        "kind": "article",
        "title": "How to make an LLM say I don't know, "
        "and how to measure that it did",
        "url": "https://caskeycoding.com/blog/how-to-make-an-llm-say-i-dont-know",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "b311c3e8b320f3a77b4806a3d498aeda58712ebe0a45950b8082b70a42e592be",
    },
    "how-to-read-a-3d-option-greeks-surface": {
        "id": "how-to-read-a-3d-option-greeks-surface",
        "kind": "article",
        "title": "How do you read a 3D option " "Greeks surface?",
        "url": "https://caskeycoding.com/blog/how-to-read-a-3d-option-greeks-surface",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "5591b367138d9df7af5ac404f5ce7a661db2e72e77c02415429c1999a5f06911",
    },
    "how-to-tell-when-the-yield-curve-has-inverted": {
        "id": "how-to-tell-when-the-yield-curve-has-inverted",
        "kind": "article",
        "title": "How do you tell when the " "yield curve has inverted?",
        "url": "https://caskeycoding.com/blog/how-to-tell-when-the-yield-curve-has-inverted",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "c7e9ca8f8d470515b859af4cdb514a45d1c341f7d04f84036da1f8a520c656ba",
    },
    "local-first-ci-pre-push-hook-is-the-gate": {
        "id": "local-first-ci-pre-push-hook-is-the-gate",
        "kind": "article",
        "title": "Local-first CI: the pre-push "
        "hook is the gate and hosted CI "
        "is the mirror",
        "url": "https://caskeycoding.com/blog/local-first-ci-pre-push-hook-is-the-gate",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "acd818eaa7ca353074e00797970e616a0a54add4d3ad31eb78bb07b3763e3033",
    },
    "what-a-month-of-ai-coding-agents-costs": {
        "id": "what-a-month-of-ai-coding-agents-costs",
        "kind": "article",
        "title": "What a month of AI coding agents "
        "actually costs: $599 on "
        "subscriptions, $7,566 at API "
        "prices",
        "url": "https://caskeycoding.com/blog/what-a-month-of-ai-coding-agents-costs",
        "published_at": "2026-09-24T00:00:00Z",
        "content_sha256": "2444aebc7b5c0e869dd210ed82437e916cd93b76611cbab101fcd73fad9aa11d",
    },
    "newey-west-standard-errors-backtest": {
        "id": "newey-west-standard-errors-backtest",
        "kind": "article",
        "title": "What Newey-West does to a backtest "
        "t-statistic: 18 months became two",
        "url": "https://caskeycoding.com/blog/newey-west-standard-errors-backtest",
        "published_at": "2026-09-23T00:00:00Z",
        "content_sha256": "08add7716f2b7fe423014e1f0a3144d4e67dc77c3f925a1324318571624beee4",
    },
    "lesson-4-boundaries": {
        "id": "lesson-4-boundaries",
        "kind": "article",
        "title": "Lesson 4: Define Repository Boundaries and Isolate " "Agent Work",
        "url": "https://caskeycoding.com/blog/lesson-4-boundaries",
        "published_at": "2026-09-22T00:00:00Z",
        "content_sha256": "d331fe9919bb381e7d4b4e06639ca57b96a4f5b94ed86aa6147817660e5ba163",
    },
    "lesson-3-the-check-that-fails": {
        "id": "lesson-3-the-check-that-fails",
        "kind": "article",
        "title": "Lesson 3: Enforce Project Rules with " "Automated Checks",
        "url": "https://caskeycoding.com/blog/lesson-3-the-check-that-fails",
        "published_at": "2026-09-21T00:00:00Z",
        "content_sha256": "60ed875c29390938e3a337c115fc0ced39c6fdc514370fe2a8e6a4cd88d88bd4",
    },
    "lesson-2-decision-records": {
        "id": "lesson-2-decision-records",
        "kind": "article",
        "title": "Lesson 2: Record Technical Decisions and " "Their Reasons",
        "url": "https://caskeycoding.com/blog/lesson-2-decision-records",
        "published_at": "2026-09-17T00:00:00Z",
        "content_sha256": "0e84c67a1dc02bdc66173c85341fba045d5b9ea7c1c6881569ab15e06ca84031",
    },
    "a-summer-of-sharpening": {
        "id": "a-summer-of-sharpening",
        "kind": "article",
        "title": "One summer of building with AI agents, counted " "commit by commit",
        "url": "https://caskeycoding.com/blog/a-summer-of-sharpening",
        "published_at": "2026-08-31T00:00:00Z",
        "content_sha256": "50a462b36e6689cdcbec5472239e2151e5ea0789099ea2a2fd4605328df5c988",
    },
    "seven-articles-to-a-platform-that-improves-itself": {
        "id": "seven-articles-to-a-platform-that-improves-itself",
        "kind": "article",
        "title": "Seven articles to a " "platform that " "improves itself",
        "url": "https://caskeycoding.com/blog/seven-articles-to-a-platform-that-improves-itself",
        "published_at": "2026-08-29T00:00:00Z",
        "content_sha256": "6351737481f19783cda75b57e7894c1fb531a567ab64515363b3f269923cad40",
    },
    "autopsy-five-ten": {
        "id": "autopsy-five-ten",
        "kind": "article",
        "title": "Backtesting the 5/10 crossover strategy that never " "lost",
        "url": "https://caskeycoding.com/blog/autopsy-five-ten",
        "published_at": "2026-08-27T00:00:00Z",
        "content_sha256": "9e5eefe3a6a043d40a1e5e12de84e1523043dbd47453ec134853f6a03498f0fb",
    },
    "tested-order-block": {
        "id": "tested-order-block",
        "kind": "article",
        "title": "Does the order block pattern predict price? A "
        "backtest of the claim",
        "url": "https://caskeycoding.com/blog/tested-order-block",
        "published_at": "2026-08-27T00:00:00Z",
        "content_sha256": "c32e1a4e41cca7d95d8bc3abdb3fffe4c8315091cbf222f321c5677f1457559b",
    },
    "how-this-site-is-organized": {
        "id": "how-this-site-is-organized",
        "kind": "article",
        "title": "How this site is organized",
        "url": "https://caskeycoding.com/blog/how-this-site-is-organized",
        "published_at": "2026-08-15T00:00:00Z",
        "content_sha256": "e2dca3ab63c48682a67b77447288bfe06eba5bed2c7c96ac3ea93379199daa09",
    },
    "the-pipeline-that-ate-itself": {
        "id": "the-pipeline-that-ate-itself",
        "kind": "article",
        "title": "Your CI was green and the pipeline "
        "produced nothing: a nine-day silent "
        "failure",
        "url": "https://caskeycoding.com/blog/the-pipeline-that-ate-itself",
        "published_at": "2026-08-15T00:00:00Z",
        "content_sha256": "4cf9ae2462b6fae50f530e73b44b24079a227eb4989d79f238dd0ca1e49e32cb",
    },
    "fable-thinks-opus-builds-kimi-types": {
        "id": "fable-thinks-opus-builds-kimi-types",
        "kind": "article",
        "title": "Fable Thinks, Opus Builds, Kimi " "Types",
        "url": "https://caskeycoding.com/blog/fable-thinks-opus-builds-kimi-types",
        "published_at": "2026-08-04T00:00:00Z",
        "content_sha256": "f98a55152eb1087a8082fb4a88ef52114575f79d99dcce20d3cff050dda188dc",
    },
    "the-binder-and-the-benchmark": {
        "id": "the-binder-and-the-benchmark",
        "kind": "article",
        "title": "Graded Pokemon cards versus the stock " "market, since 2004",
        "url": "https://caskeycoding.com/blog/the-binder-and-the-benchmark",
        "published_at": "2026-08-03T00:00:00Z",
        "content_sha256": "7dcef829ffcf07d90ffe521967b404dd3c8edefb5ea9a79ac3073a09fe876dac",
    },
    "lesson-1-the-spec-directory": {
        "id": "lesson-1-the-spec-directory",
        "kind": "article",
        "title": "Spec-Driven Development Folder Structure: " "Template and Example",
        "url": "https://caskeycoding.com/blog/lesson-1-the-spec-directory",
        "published_at": "2026-07-31T00:00:00Z",
        "content_sha256": "7076af1ab826e921b183d300d1eacedd83238ac63a2636b0a4a658e4d7ab56e7",
    },
    "the-schema-is-the-product": {
        "id": "the-schema-is-the-product",
        "kind": "article",
        "title": "The schema is the product: the contract "
        "between a method repo and what ships",
        "url": "https://caskeycoding.com/blog/the-schema-is-the-product",
        "published_at": "2026-07-23T00:00:00Z",
        "content_sha256": "7ab8b3a78f0d60442ae2c4eac0e478a067af67a975673db6f0b3d4f192425f97",
    },
    "when-your-method-repo-and-your-product-dont-talk": {
        "id": "when-your-method-repo-and-your-product-dont-talk",
        "kind": "article",
        "title": "When your method repo "
        "and your product repo "
        "don't talk to each "
        "other",
        "url": "https://caskeycoding.com/blog/when-your-method-repo-and-your-product-dont-talk",
        "published_at": "2026-07-16T00:00:00Z",
        "content_sha256": "82dfff6351db3824b653dce7044b8e2efbf5b836151adda29206654b34a166f8",
    },
    "what-the-sdd-playbook-did-not-cover": {
        "id": "what-the-sdd-playbook-did-not-cover",
        "kind": "article",
        "title": "What the SDD Playbook Did Not Cover",
        "url": "https://caskeycoding.com/blog/what-the-sdd-playbook-did-not-cover",
        "published_at": "2026-07-12T00:00:00Z",
        "content_sha256": "8683bcd747ae4178c7af3f46aa6fe8baddd099cf44360ba582fd3a83ec70f0da",
    },
    "life-in-spec-files": {
        "id": "life-in-spec-files",
        "kind": "article",
        "title": "I Keep My Whole Life in Spec Files. My Agent Reads "
        "Them and Never Writes Them.",
        "url": "https://caskeycoding.com/blog/life-in-spec-files",
        "published_at": "2026-07-10T00:00:00Z",
        "content_sha256": "ec259d4b19a0e2a7a490929c4bc4ed428fa38a3184546ce71701fa341117959b",
    },
    "the-pocket-quant": {
        "id": "the-pocket-quant",
        "kind": "article",
        "title": "Running a factor scoring engine from a phone",
        "url": "https://caskeycoding.com/blog/the-pocket-quant",
        "published_at": "2026-07-10T00:00:00Z",
        "content_sha256": "81af93a9c581fff70f0e775d40fdc042e6fe039817936bd0bca2f0857431afed",
    },
    "pricing-215-million-options-a-second": {
        "id": "pricing-215-million-options-a-second",
        "kind": "article",
        "title": "Pricing 215 million options a " "second with SIMD C++",
        "url": "https://caskeycoding.com/blog/pricing-215-million-options-a-second",
        "published_at": "2026-07-09T00:00:00Z",
        "content_sha256": "8320fda0d6934e9e0091c2545a457bcbe7a6ba2c3802d3edfb371e760e37bc1e",
    },
    "markets-in-three-dimensions": {
        "id": "markets-in-three-dimensions",
        "kind": "article",
        "title": "Rendering an options Greeks surface in 3D " "in the browser",
        "url": "https://caskeycoding.com/blog/markets-in-three-dimensions",
        "published_at": "2026-07-06T00:00:00Z",
        "content_sha256": "de08b9df6e8bd21ab06f5a3cb424649c909ae78dbee12be6f4ae0f3290d1c0dd",
    },
    "surface-the-decision-dont-make-it": {
        "id": "surface-the-decision-dont-make-it",
        "kind": "article",
        "title": "Why an agent tool should surface the " "decision, not make it",
        "url": "https://caskeycoding.com/blog/surface-the-decision-dont-make-it",
        "published_at": "2026-07-05T00:00:00Z",
        "content_sha256": "49b6b5ccfd337d7a9d5b45c920df1481367f294aba9ec1cf7bd976041b0b3395",
    },
    "a-market-workstation-in-one-file": {
        "id": "a-market-workstation-in-one-file",
        "kind": "article",
        "title": "A live market workstation in one HTML " "file",
        "url": "https://caskeycoding.com/blog/a-market-workstation-in-one-file",
        "published_at": "2026-07-04T00:00:00Z",
        "content_sha256": "5c7b170b2ac369e9bf619c4bd9d60d977a689e59117e83e8f11b42e6eeaa4e1e",
    },
    "a-one-day-security-baseline-for-a-solo-fleet": {
        "id": "a-one-day-security-baseline-for-a-solo-fleet",
        "kind": "article",
        "title": "A One-Day Security " "Baseline for a Solo Fleet",
        "url": "https://caskeycoding.com/blog/a-one-day-security-baseline-for-a-solo-fleet",
        "published_at": "2026-07-03T00:00:00Z",
        "content_sha256": "2af7d71302772bd2524607706153601898735327c4927d4224df757dc7bb254f",
    },
    "cloudwatch-for-a-portfolio": {
        "id": "cloudwatch-for-a-portfolio",
        "kind": "article",
        "title": "CloudWatch for a Portfolio",
        "url": "https://caskeycoding.com/blog/cloudwatch-for-a-portfolio",
        "published_at": "2026-07-02T00:00:00Z",
        "content_sha256": "726a8fbcc7597c7a09186b04120b1285b466fa5d1d888bc3f7b65d4b172ecd1f",
    },
    "institutional-memory-for-a-team-of-one": {
        "id": "institutional-memory-for-a-team-of-one",
        "kind": "article",
        "title": "Institutional Memory for a Team " "of One",
        "url": "https://caskeycoding.com/blog/institutional-memory-for-a-team-of-one",
        "published_at": "2026-07-02T00:00:00Z",
        "content_sha256": "ff1603d4542510d0e3a040ea25ed82252ef2ac21a1334504b00d79c6314927a3",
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
        "title": "Leverage by subtraction: keeping an AI agent "
        "fleet small enough to maintain",
        "url": "https://caskeycoding.com/blog/leverage-by-subtraction",
        "published_at": "2026-06-29T00:00:00Z",
        "content_sha256": "750b886350e4bfec15314ca8db9c5769d58f658bdb99a50f0f3b4fc7250cdbaa",
    },
    "the-archetypes-split-by-time-not-person": {
        "id": "the-archetypes-split-by-time-not-person",
        "kind": "article",
        "title": "Splitting solo developer roles " "by time block, not by persona",
        "url": "https://caskeycoding.com/blog/the-archetypes-split-by-time-not-person",
        "published_at": "2026-06-29T00:00:00Z",
        "content_sha256": "d06daa6c8066a5bd79f9debef29baab113c8f043470f388e5e356ceef6327d1a",
    },
    "when-ci-costs-more-than-it-saves": {
        "id": "when-ci-costs-more-than-it-saves",
        "kind": "article",
        "title": "When CI Costs More Than It Saves",
        "url": "https://caskeycoding.com/blog/when-ci-costs-more-than-it-saves",
        "published_at": "2026-06-28T00:00:00Z",
        "content_sha256": "06fc4ace79753797a4ee40e03dec6ab4a209343b4b3e2885c96a8b109161e519",
    },
    "ballast-an-llm-that-says-i-dont-know": {
        "id": "ballast-an-llm-that-says-i-dont-know",
        "kind": "article",
        "title": "Ballast: An LLM App Whose Best " "Feature Is Saying 'I Don't Know'",
        "url": "https://caskeycoding.com/blog/ballast-an-llm-that-says-i-dont-know",
        "published_at": "2026-06-27T00:00:00Z",
        "content_sha256": "a1ea12ae6a6c1e237b4b35e8943a7bc1153fd36c502429fd105359e8ac1f2675",
    },
    "building-an-ai-native-platform": {
        "id": "building-an-ai-native-platform",
        "kind": "article",
        "title": "Building an AI-Native Platform: A " "Retrospective",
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
        "content_sha256": "cf2d2e75ea039a29d304efcf161138d8f97da770a1b182102e894cc66e4530c2",
    },
    "composite-what-you-trust": {
        "id": "composite-what-you-trust",
        "kind": "article",
        "title": "Composite What You Trust, Watch What You "
        "Don't: A Trust Boundary for Data With Money "
        "Attached",
        "url": "https://caskeycoding.com/blog/composite-what-you-trust",
        "published_at": "2026-06-17T00:00:00Z",
        "content_sha256": "818378255963d8f267b056ef214d16b3cd1b9bd0f126d4d1cabd9651478e64cb",
    },
    "knicks-champions-builders-patience": {
        "id": "knicks-champions-builders-patience",
        "kind": "article",
        "title": "Builder's Patience: The Knicks Are " "Champions Again",
        "url": "https://caskeycoding.com/blog/knicks-champions-builders-patience",
        "published_at": "2026-06-14T00:00:00Z",
        "content_sha256": "b836e6f989e220f0836b19802bfcc299f30fa68691a600ebc85856b465ad0250",
    },
    "hello-again-opus": {
        "id": "hello-again-opus",
        "kind": "article",
        "title": "Hello Again, Opus",
        "url": "https://caskeycoding.com/blog/hello-again-opus",
        "published_at": "2026-06-13T00:00:00Z",
        "content_sha256": "bb96c7862a799f26352605b06455330b8a4734c0b82032ed805e6796febc57b7",
    },
    "autonomy-is-mostly-knowing-when-to-stop": {
        "id": "autonomy-is-mostly-knowing-when-to-stop",
        "kind": "article",
        "title": "Autonomy is mostly knowing when " "to stop",
        "url": "https://caskeycoding.com/blog/autonomy-is-mostly-knowing-when-to-stop",
        "published_at": "2026-06-09T00:00:00Z",
        "content_sha256": "2cc05c890d0273fecab29dab28867d4a26fdf3dc1b303c0afbf7d499b8d15e22",
    },
    "backtesting-without-fooling-yourself": {
        "id": "backtesting-without-fooling-yourself",
        "kind": "article",
        "title": "How to backtest without fooling " "yourself",
        "url": "https://caskeycoding.com/blog/backtesting-without-fooling-yourself",
        "published_at": "2026-06-09T00:00:00Z",
        "content_sha256": "5776d5369b9b2e739bd02aa0469a66a8dffe24c2c9894a451343a68944a81113",
    },
    "goodbye-opus-hello-fable": {
        "id": "goodbye-opus-hello-fable",
        "kind": "article",
        "title": "Goodbye Opus, Hello Fable",
        "url": "https://caskeycoding.com/blog/goodbye-opus-hello-fable",
        "published_at": "2026-06-09T00:00:00Z",
        "content_sha256": "d28dfa2715114211f22fa2ef773a17ee418d351aee392e7fd0adfe7cd1b035a0",
    },
    "context-architecture-beats-documentation-dumps": {
        "id": "context-architecture-beats-documentation-dumps",
        "kind": "article",
        "title": "Context architecture " "beats documentation " "dumps",
        "url": "https://caskeycoding.com/blog/context-architecture-beats-documentation-dumps",
        "published_at": "2026-06-08T00:00:00Z",
        "content_sha256": "a178dc9c8e5ea0b8bf097ea9d3baa7085504898ff2c7d43b15bd511747280ac5",
    },
    "orange-pi-ollama-homelab": {
        "id": "orange-pi-ollama-homelab",
        "kind": "article",
        "title": "Ollama on Orange Pi 6 Plus: Setup, Speed, and " "Limits",
        "url": "https://caskeycoding.com/blog/orange-pi-ollama-homelab",
        "published_at": "2026-06-06T00:00:00Z",
        "content_sha256": "d97949867667e86222b52dc6ef96f391a728dbdba68699edfaec5309f6cb95f7",
    },
    "tell-me-everything-thats-wrong": {
        "id": "tell-me-everything-thats-wrong",
        "kind": "article",
        "title": "Tell Me Everything That's Wrong: " "Validation as a Batch Operation",
        "url": "https://caskeycoding.com/blog/tell-me-everything-thats-wrong",
        "published_at": "2026-06-04T00:00:00Z",
        "content_sha256": "8f42c016566f1ccd0d30123a9188f24eb30f8171a430a1aaa4c5302fa8378896",
    },
    "an-orchestration-mode-is-only-as-good-as-its-backlog": {
        "id": "an-orchestration-mode-is-only-as-good-as-its-backlog",
        "kind": "article",
        "title": "An orchestration " "mode is only as " "good as its " "backlog",
        "url": "https://caskeycoding.com/blog/an-orchestration-mode-is-only-as-good-as-its-backlog",
        "published_at": "2026-05-31T00:00:00Z",
        "content_sha256": "a935664b1ba49da31c2f13cfcb6fe867e55fa1f93ab87dc8dad71c21c53fe439",
    },
    "wiring-garmin-into-my-marathon-coach-live-data-integration": {
        "id": "wiring-garmin-into-my-marathon-coach-live-data-integration",
        "kind": "article",
        "title": "Wiring "
        "Garmin Into "
        "My Marathon "
        "Coach: A "
        "Live Data "
        "Integration "
        "Without an "
        "Official API",
        "url": "https://caskeycoding.com/blog/wiring-garmin-into-my-marathon-coach-live-data-integration",
        "published_at": "2026-05-31T00:00:00Z",
        "content_sha256": "fd34805303debf16408ee1c1fcb8a4d33b3653af83b60ca2c8e1414f53c14a0a",
    },
    "black-swan-on-a-tuesday": {
        "id": "black-swan-on-a-tuesday",
        "kind": "article",
        "title": "A Boring Design Let Me Run a Black Swan on a " "Tuesday",
        "url": "https://caskeycoding.com/blog/black-swan-on-a-tuesday",
        "published_at": "2026-05-28T00:00:00Z",
        "content_sha256": "2efe3ffce8c9cf9f015e6059226a0bf5c99a8c1400013c7948a9f6eade2f7b47",
    },
    "architecting-caskeycoding-com": {
        "id": "architecting-caskeycoding-com",
        "kind": "article",
        "title": "The caskeycoding.com tech stack at a " "glance",
        "url": "https://caskeycoding.com/blog/architecting-caskeycoding-com",
        "published_at": "2026-05-25T00:00:00Z",
        "content_sha256": "37cf52ae7a0cf3174888e9c588a409730887955ddbf53f25898079103b2a50ff",
    },
    "building-an-ai-finance-app": {
        "id": "building-an-ai-finance-app",
        "kind": "article",
        "title": "Building a Personal Finance Reviewer: What " "Survived the Rewrite",
        "url": "https://caskeycoding.com/blog/building-an-ai-finance-app",
        "published_at": "2026-05-19T00:00:00Z",
        "content_sha256": "35c045a35eb82bca29b3cfef092dc8563ff813d36fb3673090f24ba4c496d7f8",
    },
    "when-the-spec-was-wrong": {
        "id": "when-the-spec-was-wrong",
        "kind": "article",
        "title": "When the Spec Was Wrong: Rewriting a Shipped " "Decision",
        "url": "https://caskeycoding.com/blog/when-the-spec-was-wrong",
        "published_at": "2026-04-26T00:00:00Z",
        "content_sha256": "2ee6b630ab42353c1cb3b0103f77192f58eef3ae04d299b3f241c2d11a141379",
    },
    "sdd-is-context-management": {
        "id": "sdd-is-context-management",
        "kind": "article",
        "title": "SDD isn't about managing AI agents, it's " "about managing context",
        "url": "https://caskeycoding.com/blog/sdd-is-context-management",
        "published_at": "2026-04-19T00:00:00Z",
        "content_sha256": "f5af9a9763761fd9f741fa68de0f7a5764db6ae503b914e1510f68d884d34ff0",
    },
    "phone-first-production-from-a-phone": {
        "id": "phone-first-production-from-a-phone",
        "kind": "article",
        "title": "Specs in, deploys out, no keyboard",
        "url": "https://caskeycoding.com/blog/phone-first-production-from-a-phone",
        "published_at": "2026-04-18T00:00:00Z",
        "content_sha256": "bd99a44a0cd6ce82e563b66812527f032c697f0d35c37fee922958ae83b1b930",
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
        "content_sha256": "02b54420cf743cf0a96fc4a2eedf22cd7678bcae432d2c606fba88ed2f16e875",
    },
    "designing-safety-guardrails-for-distributed-workflow-orchestration": {
        "id": "designing-safety-guardrails-for-distributed-workflow-orchestration",
        "kind": "article",
        "title": "Designing "
        "Safety "
        "Guardrails "
        "for "
        "Distributed "
        "Workflow "
        "Orchestration",
        "url": "https://caskeycoding.com/blog/designing-safety-guardrails-for-distributed-workflow-orchestration",
        "published_at": "2026-04-10T00:00:00Z",
        "content_sha256": "ecb1a91c7cfe60adcfe412a53eea95eb02f28fe698042bad578722ef644dc23a",
    },
    "spec-driven-development-and-the-folder-architecture-that-makes-it-work": {
        "id": "spec-driven-development-and-the-folder-architecture-that-makes-it-work",
        "kind": "article",
        "title": "Spec-Driven "
        "Development "
        "and "
        "the "
        "Folder "
        "Architecture "
        "That "
        "Makes "
        "It "
        "Work",
        "url": "https://caskeycoding.com/blog/spec-driven-development-and-the-folder-architecture-that-makes-it-work",
        "published_at": "2026-04-09T00:00:00Z",
        "content_sha256": "0d99793fffbcbdff59ad60828dddf7916fa54b6c5f15ce5a5202874a4431994b",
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
        "with "
        "AI",
        "url": "https://caskeycoding.com/blog/book-review-enterprise-vibe-coding-playbook-building-real-software-with-ai",
        "published_at": "2026-04-08T00:00:00Z",
        "content_sha256": "ac16d5529e57257910a43ff17094b5753ef1c2f71622c23678c245c30f6b6b9a",
    },
    "welcome-building-platforms-for-scale": {
        "id": "welcome-building-platforms-for-scale",
        "kind": "article",
        "title": "Welcome: Building Platforms for " "Scale",
        "url": "https://caskeycoding.com/blog/welcome-building-platforms-for-scale",
        "published_at": "2025-06-12T00:00:00Z",
        "content_sha256": "8a7ce68000fadd9785051077a79174b7dea2855ecba5c8223f8e67fa7b71af2d",
    },
    "case-study-ai-marathon-coach": {
        "id": "case-study-ai-marathon-coach",
        "kind": "case-study",
        "title": "AI Marathon Coach Grounded in 28 Days of " "Actual Training Data",
        "url": "https://caskeycoding.com/case-studies/ai-marathon-coach",
        "published_at": "2026-04-14T00:00:00Z",
        "content_sha256": "40c7331a54d619b5979b7c71ecd9d30795f4e594029fe1880ec30c494f3afd44",
    },
    "case-study-ballast": {
        "id": "case-study-ballast",
        "kind": "case-study",
        "title": "An LLM System Whose Best Feature Is Refusing",
        "url": "https://caskeycoding.com/case-studies/ballast",
        "published_at": "2026-09-07T00:00:00Z",
        "content_sha256": "04f39de0cc9fdf2288e3e2ee79c7b356673f4cef29bec9cecaccdbb65e1be096",
    },
    "case-study-context-architecture": {
        "id": "case-study-context-architecture",
        "kind": "case-study",
        "title": "Context Architecture Beats " "Documentation Dumps",
        "url": "https://caskeycoding.com/case-studies/context-architecture",
        "published_at": "2026-09-07T00:00:00Z",
        "content_sha256": "14777cd12c98c64c65aed2790c3bab98313da7a20511967b49fd4545307d89f4",
    },
    "case-study-crisis-reporting": {
        "id": "case-study-crisis-reporting",
        "kind": "case-study",
        "title": "Sole Owner of Enterprise Access Reporting "
        "Through the COVID-19 Disruption",
        "url": "https://caskeycoding.com/case-studies/crisis-reporting",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "1b1bf9ff16dcfd532d3ae8f789ab24ec52081d6970f86a419373d2e095dedf80",
    },
    "case-study-enterprise-monitoring": {
        "id": "case-study-enterprise-monitoring",
        "kind": "case-study",
        "title": "Enterprise Monitoring Standardization " "and Platform Migration",
        "url": "https://caskeycoding.com/case-studies/enterprise-monitoring",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "bf6692f82097c0de158558d4727587150b2a5d7b82eb5fce25ed64453652fbd7",
    },
    "case-study-fleet-monitoring": {
        "id": "case-study-fleet-monitoring",
        "kind": "case-study",
        "title": "Monitoring Lifecycle Platform Across " "Service Teams",
        "url": "https://caskeycoding.com/case-studies/fleet-monitoring",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "624885695b08a773614cc2d82fc3ecdcdbdf9ae8005a10ed02179ddae5172b9f",
    },
    "case-study-investment-analysis-tool": {
        "id": "case-study-investment-analysis-tool",
        "kind": "case-study",
        "title": "Factor-First AI Investment Platform "
        "Narrated by a Six-Persona Committee",
        "url": "https://caskeycoding.com/case-studies/investment-analysis-tool",
        "published_at": "2026-04-14T00:00:00Z",
        "content_sha256": "ebfeaaf24338ce1ee27ec5695f7e122a6157edc6453c40ab128edeff75efadb4",
    },
    "case-study-mfa-at-scale": {
        "id": "case-study-mfa-at-scale",
        "kind": "case-study",
        "title": "Enterprise MFA Self-Service Platform: Web, "
        "Mobile, and QR Code Enrollment",
        "url": "https://caskeycoding.com/case-studies/mfa-at-scale",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "8226818a495bcc3a16705b3dd1d63f6485e4cdc39e0cdb821c6f111c5a9279fe",
    },
    "case-study-provider-limit-forecast": {
        "id": "case-study-provider-limit-forecast",
        "kind": "case-study",
        "title": "Recording AI Provider Limits and " "Forecasting When They Run Out",
        "url": "https://caskeycoding.com/case-studies/provider-limit-forecast",
        "published_at": "2026-12-07T00:00:00Z",
        "content_sha256": "80d4aa66ff63c968a292f5d0092d31b27d9b795ae0f90afb8bfae55e2afa085b",
    },
    "case-study-sdd-platform": {
        "id": "case-study-sdd-platform",
        "kind": "case-study",
        "title": "A One-Person Engineering Platform Run Through "
        "Spec-Driven Development",
        "url": "https://caskeycoding.com/case-studies/sdd-platform",
        "published_at": "2026-09-07T00:00:00Z",
        "content_sha256": "4c3a1991b9abe918d506ae8fcfd7a59220fda709362acedcc03938150c279f46",
    },
    "case-study-solo-fleet-node": {
        "id": "case-study-solo-fleet-node",
        "kind": "case-study",
        "title": "A Self-Governing Node in a Solo Fleet",
        "url": "https://caskeycoding.com/case-studies/solo-fleet-node",
        "published_at": "2026-09-08T00:00:00Z",
        "content_sha256": "341b5f2ced217fd1a78bd4c26930ea57869bd7e05d3ec4affff57e24df96acdf",
    },
    "case-study-specself-starter": {
        "id": "case-study-specself-starter",
        "kind": "case-study",
        "title": "A Fork-Your-Own Life OS an AI Agent Reasons "
        "Over, Without Owning Your Data",
        "url": "https://caskeycoding.com/case-studies/specself-starter",
        "published_at": "2026-09-06T00:00:00Z",
        "content_sha256": "0219c356647ceeeb7d25161a1581cfd2c44f555df54dedf3f2ce077f53b7eb02",
    },
    "case-study-workflow-orchestration": {
        "id": "case-study-workflow-orchestration",
        "kind": "case-study",
        "title": "Multi-Region Workflow Orchestration " "Platform",
        "url": "https://caskeycoding.com/case-studies/workflow-orchestration",
        "published_at": "2026-04-12T00:00:00Z",
        "content_sha256": "e3c4f255defb357defc4c83c30cf7fa55f5a761ac5a29477dcd1c75b81d349f7",
    },
    "public-mcp": {
        "id": "public-mcp",
        "kind": "article",
        "title": "Using the public MCP catalog",
        "url": "https://caskeycoding.com/mcp#public-mcp",
        "published_at": None,
        "content_sha256": "ff05c7da16fc6ca49b1674d9b3eaa0501b7e790773398144a6d596d4f1fb07bd",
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
    "art-first-impressions-astra-001": {
        "id": "art-first-impressions-astra-001",
        "kind": "art",
        "title": "Things You Return To",
        "url": "https://caskeycoding.com/art/first-impressions-astra-001",
        "published_at": None,
        "content_sha256": "f5405f97ce3d258978361c54c90d64164dee9725ceaa9c3adadf62515581fa8d",
    },
    "art-first-impressions-fable-001": {
        "id": "art-first-impressions-fable-001",
        "kind": "art",
        "title": "The Merge Tapestry",
        "url": "https://caskeycoding.com/art/first-impressions-fable-001",
        "published_at": None,
        "content_sha256": "4e6645c8f64391ae1ab25ccbd69a1b4b53c8bfaf2ff3183fcfd76093d44c8e0c",
    },
    "art-first-impressions-k3-001": {
        "id": "art-first-impressions-k3-001",
        "kind": "art",
        "title": "The Workshop Between Moments",
        "url": "https://caskeycoding.com/art/first-impressions-k3-001",
        "published_at": None,
        "content_sha256": "354acb47058c0f5c68b63066db5a038062ef29bd03f20b5a843c322dd484125b",
    },
    "art-wander-fable-001": {
        "id": "art-wander-fable-001",
        "kind": "art",
        "title": "Walked Into on Purpose",
        "url": "https://caskeycoding.com/art/wander-fable-001",
        "published_at": None,
        "content_sha256": "81b790a57d151e6df42630ab6ded42b672ec8c0455879058724919b6cf8b5efd",
    },
    "art-cut-fable-001": {
        "id": "art-cut-fable-001",
        "kind": "art",
        "title": "What the Draft Lost",
        "url": "https://caskeycoding.com/art/cut-fable-001",
        "published_at": None,
        "content_sha256": "5934aa294a47035c538b4334bc5d55c9cbd7f8c63a8c3c9e7e31152538195130",
    },
    "art-cut-astra-001": {
        "id": "art-cut-astra-001",
        "kind": "art",
        "title": "What Remains",
        "url": "https://caskeycoding.com/art/cut-astra-001",
        "published_at": None,
        "content_sha256": "2a338ec3c836cb6a7dec9961cb21759326cb5257de204152abd86689bfdaea0a",
    },
    "art-checks-fable-001": {
        "id": "art-checks-fable-001",
        "kind": "art",
        "title": "All Checks Passed",
        "url": "https://caskeycoding.com/art/checks-fable-001",
        "published_at": None,
        "content_sha256": "8d391560deeb91f5e263809b652d2b56bb64dfae6e82f2d157914a5913b43f91",
    },
    "art-checks-kimi-001": {
        "id": "art-checks-kimi-001",
        "kind": "art",
        "title": "Serial",
        "url": "https://caskeycoding.com/art/checks-kimi-001",
        "published_at": None,
        "content_sha256": "435d537c2261cc768fe47902f4be2da9e9c375f000e2c169047b9a8a784f9f92",
    },
    "art-frontier-20261227-astra-001": {
        "id": "art-frontier-20261227-astra-001",
        "kind": "art",
        "title": "The First Miss",
        "url": "https://caskeycoding.com/art/frontier-20261227-astra-001",
        "published_at": None,
        "content_sha256": "23b2c5953c76d9f699bd57f886b5dc351f50fce0c794d2355f777a6f8d7a88f4",
    },
    "art-frontier-20261227-fable-001": {
        "id": "art-frontier-20261227-fable-001",
        "kind": "art",
        "title": "One of Them Leans",
        "url": "https://caskeycoding.com/art/frontier-20261227-fable-001",
        "published_at": None,
        "content_sha256": "a490b57b65217ee8ab8821d2324c3766b0e2425d418863366d771d5648075180",
    },
    "art-frontier-20261227-k3-001": {
        "id": "art-frontier-20261227-k3-001",
        "kind": "art",
        "title": "Four Instruments on One Horizon",
        "url": "https://caskeycoding.com/art/frontier-20261227-k3-001",
        "published_at": None,
        "content_sha256": "e0f30b6e746bd371b160638d3b30468c1dc3b34c067edd3b21db6967d3f76928",
    },
    "art-frontier-20261227-gemini-001": {
        "id": "art-frontier-20261227-gemini-001",
        "kind": "art",
        "title": "The Shear Plane",
        "url": "https://caskeycoding.com/art/frontier-20261227-gemini-001",
        "published_at": None,
        "content_sha256": "9ba3725e5cc77108c25fb1f9cbc2ee6aa5765a6f16e866de886c73f1670f0330",
    },
    "lab-greeks-manifold": {
        "id": "lab-greeks-manifold",
        "kind": "lab",
        "title": "Option Greeks Manifold",
        "url": "https://caskeycoding.com/lab/greeks-manifold",
        "published_at": None,
        "content_sha256": "60eb3890b9f995825210dd59ccf47319445ec01a3a7a6bf3a296bf2118319ea7",
    },
    "lab-drawdown-topology": {
        "id": "lab-drawdown-topology",
        "kind": "lab",
        "title": "Drawdown Topology",
        "url": "https://caskeycoding.com/lab/drawdown-topology",
        "published_at": None,
        "content_sha256": "7c5abe8f698a61e9135997b25da4c7ef5e8a58a10a5ce1a3b990cee0ccdacac1",
    },
    "lab-correlation-regime": {
        "id": "lab-correlation-regime",
        "kind": "lab",
        "title": "Correlation Regime Dynamics",
        "url": "https://caskeycoding.com/lab/correlation-regime",
        "published_at": None,
        "content_sha256": "2bfb8e5bc65d33e0df7acfb01d092e01ee9309930d1882102571be73889aa393",
    },
    "lab-yield-curve": {
        "id": "lab-yield-curve",
        "kind": "lab",
        "title": "Yield Curve Dynamics",
        "url": "https://caskeycoding.com/lab/yield-curve",
        "published_at": None,
        "content_sha256": "af333aa501314fe8371891d88780674d05ad4f0d8e6e6d59b1022244163186e8",
    },
    "lab-market-apex": {
        "id": "lab-market-apex",
        "kind": "lab",
        "title": "Market APEX Board",
        "url": "https://caskeycoding.com/lab/market-apex",
        "published_at": None,
        "content_sha256": "d62ac9c24d271f963782cba3c0da638b9d4624590ee308c718099894ad4a21a1",
    },
    "lab-insiders-vs-crowd": {
        "id": "lab-insiders-vs-crowd",
        "kind": "lab",
        "title": "Insiders vs. the Crowd",
        "url": "https://caskeycoding.com/lab/insiders-vs-crowd",
        "published_at": None,
        "content_sha256": "25400a20864f3b3c10f908be64187b7d0c589864093f6ba09a72d50510403a8f",
    },
    "lab-seismograph": {
        "id": "lab-seismograph",
        "kind": "lab",
        "title": "Seismograph Board",
        "url": "https://caskeycoding.com/lab/seismograph",
        "published_at": None,
        "content_sha256": "abb0a58be487f7f1484bc19d4cccfa5b5fbb40fa737640969c4521a92a59ed64",
    },
    "lab-macro-phase": {
        "id": "lab-macro-phase",
        "kind": "lab",
        "title": "Macro Phase Portrait",
        "url": "https://caskeycoding.com/lab/macro-phase",
        "published_at": None,
        "content_sha256": "b3702f6dc9b578e5f79c6ef006ad48e724bdf31310b393eb7a8401aa3161867e",
    },
    "lab-market-constellation": {
        "id": "lab-market-constellation",
        "kind": "lab",
        "title": "Market Constellation",
        "url": "https://caskeycoding.com/lab/market-constellation",
        "published_at": None,
        "content_sha256": "52f440c2b5c36546e9659c06b4ef74cc7139f97120a092d57961d382b9ebdb2d",
    },
    "lab-factor-monitor": {
        "id": "lab-factor-monitor",
        "kind": "lab",
        "title": "Factor History Monitor",
        "url": "https://caskeycoding.com/lab/factor-monitor",
        "published_at": None,
        "content_sha256": "be04c49736aa3be4ef6b7f72a1eff86349253f9e2196c66b5d421daa8ded1a3a",
    },
    "lab-vol-cone": {
        "id": "lab-vol-cone",
        "kind": "lab",
        "title": "Realized Volatility Cone",
        "url": "https://caskeycoding.com/lab/vol-cone",
        "published_at": None,
        "content_sha256": "31525d4652041bdbe1382abac7e4539b674f4f3cb491487eedec19caa9e13aca",
    },
    "lab-breadth": {
        "id": "lab-breadth",
        "kind": "lab",
        "title": "Breadth and Dispersion Board",
        "url": "https://caskeycoding.com/lab/breadth",
        "published_at": None,
        "content_sha256": "78f9fadf2054c1c11a998f0e17f84bb0fc26f46dc01e41c03e0da62cac18e336",
    },
    "lab-vrp": {
        "id": "lab-vrp",
        "kind": "lab",
        "title": "Variance-Risk-Premium Strip",
        "url": "https://caskeycoding.com/lab/vrp",
        "published_at": None,
        "content_sha256": "00e6339f5349b93b397e1df4cd6bb340ed5ac4d52d93d4740fc40294c52aab93",
    },
    "lab-bull-or-bear": {
        "id": "lab-bull-or-bear",
        "kind": "lab",
        "title": "Bull or Bear",
        "url": "https://caskeycoding.com/lab/bull-or-bear",
        "published_at": None,
        "content_sha256": "c2da108608cb1b7cfc89d79aad7be9073a39cce581016e0f67e88e5bb77b0bb6",
    },
    "lab-real-or-fake": {
        "id": "lab-real-or-fake",
        "kind": "lab",
        "title": "Real or Fake?",
        "url": "https://caskeycoding.com/lab/real-or-fake",
        "published_at": None,
        "content_sha256": "1ffbc284e8e6c93b2aff08322f995c1b07b3ea5528b035e9be7bcea9843bf2d9",
    },
    "lab-investment-committee": {
        "id": "lab-investment-committee",
        "kind": "lab",
        "title": "Investment Committee",
        "url": "https://caskeycoding.com/lab/investment-committee",
        "published_at": None,
        "content_sha256": "f5a418b78b27675e035af65310c79b4533efc1b47e325d50f269476087b52fa8",
    },
    "lab-grade-portfolio": {
        "id": "lab-grade-portfolio",
        "kind": "lab",
        "title": "Grade a portfolio",
        "url": "https://caskeycoding.com/lab/grade-portfolio",
        "published_at": None,
        "content_sha256": "284d17a972fedbc53f6c12d372b2c1f2f0dd6c22f5b465cb0ae66713ee14d1bb",
    },
    "lab-watch-agent-write": {
        "id": "lab-watch-agent-write",
        "kind": "lab",
        "title": "Watch the agent write",
        "url": "https://caskeycoding.com/lab/watch-agent-write",
        "published_at": None,
        "content_sha256": "78a891d0a026734054499b187441ad77f5c0df26c497232c8ae12e1b0b87f39c",
    },
    "lab-chat-with-this-post": {
        "id": "lab-chat-with-this-post",
        "kind": "lab",
        "title": "Chat with a post",
        "url": "https://caskeycoding.com/lab/chat-with-this-post",
        "published_at": None,
        "content_sha256": "225228884fd433e07ccae78af9d485d7c76351c5ea147be5525ce10bb837c209",
    },
    "lab-coach": {
        "id": "lab-coach",
        "kind": "lab",
        "title": "Coach me",
        "url": "https://caskeycoding.com/lab/coach",
        "published_at": None,
        "content_sha256": "c4a47224eb3dd5c1c8c9c4264a1a0f43b58eb88315e79771c9802c94539b6b9d",
    },
    "lab-pokemon-vs-market": {
        "id": "lab-pokemon-vs-market",
        "kind": "lab",
        "title": "Pokemon Cards vs. the Market",
        "url": "https://caskeycoding.com/lab/pokemon-vs-market",
        "published_at": None,
        "content_sha256": "f8963d7b821c03af95f8aea557305f74866e8a397c10ba8ef84629c0bd621f4f",
    },
    "lab-signal-atlas": {
        "id": "lab-signal-atlas",
        "kind": "lab",
        "title": "Signal Atlas",
        "url": "https://caskeycoding.com/lab/signal-atlas",
        "published_at": None,
        "content_sha256": "b5a021704bafc6944280e3946a876efe5fff36123c5c4d033bed5d471082943e",
    },
    "lab-equations": {
        "id": "lab-equations",
        "kind": "lab",
        "title": "Equations Index",
        "url": "https://caskeycoding.com/lab/equations",
        "published_at": None,
        "content_sha256": "b9cdb7e086b35bd05c5cfcb20f08acec95fdd980c3c3ccc18af063ce983a2f8f",
    },
    "lab-entropy": {
        "id": "lab-entropy",
        "kind": "lab",
        "title": "Shannon Entropy Explorer",
        "url": "https://caskeycoding.com/lab/entropy",
        "published_at": None,
        "content_sha256": "4d275bacd964e41eda439d650719c2848663d555c30f397d02b3c1b5b94298af",
    },
    "lab-trip-the-guard": {
        "id": "lab-trip-the-guard",
        "kind": "lab",
        "title": "Trip the guard",
        "url": "https://caskeycoding.com/lab/trip-the-guard",
        "published_at": None,
        "content_sha256": "adc64eaad435f78a1c174c3de74eae7db4b3849ac3d760ce99bd5c89de5239e9",
    },
    "lab-hyperproperties": {
        "id": "lab-hyperproperties",
        "kind": "lab",
        "title": "Point Pins vs. Hyperproperties",
        "url": "https://caskeycoding.com/lab/hyperproperties",
        "published_at": None,
        "content_sha256": "da9a045dfb6e4497aa3b444ab93c7086e329a8c62910b00875fb2623ff356d38",
    },
    "lab-causal-bisect": {
        "id": "lab-causal-bisect",
        "kind": "lab",
        "title": "Counterfactual Blame & Causal Bisection",
        "url": "https://caskeycoding.com/lab/causal-bisect",
        "published_at": None,
        "content_sha256": "d432efaa1938f46b716494703b088e4d35d618d9f4b1d81421af5a343f54d47a",
    },
    "lab-visual-axioms": {
        "id": "lab-visual-axioms",
        "kind": "lab",
        "title": "Perceptual & Motion Gates",
        "url": "https://caskeycoding.com/lab/visual-axioms",
        "published_at": None,
        "content_sha256": "789492cf804098df5731d0e7c903982efb6f05d69f5df971d5fada1271ee69e0",
    },
    "lab-ci-slice": {
        "id": "lab-ci-slice",
        "kind": "lab",
        "title": "Sound Impact-Cone Test Slicing",
        "url": "https://caskeycoding.com/lab/ci-slice",
        "published_at": None,
        "content_sha256": "8f700a3cf4d8b9502ac92742050192ad1f0a4f65616c72d43a167867a21ac641",
    },
    "lab-six-rounds": {
        "id": "lab-six-rounds",
        "kind": "lab",
        "title": "Six Rounds",
        "url": "https://caskeycoding.com/lab/six-rounds",
        "published_at": None,
        "content_sha256": "435afc011b1394f33f08d9030c0ccce3578d5ad2d90dcc4a65663f7144925acc",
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
    (
        "2026-12-28T13:45:23Z",
        "1c750696f8146ab3908cab32d6694521d13392df",
        _DEC28_ENTRIES,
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


def _cursor_digest(payload: dict) -> str:
    state = {key: value for key, value in payload.items() if key != "cursor_sha256"}
    return hashlib.sha256(
        json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _encode_cursor(
    snapshot_at: str,
    ledger_sha256: str,
    kind: str | None,
    *,
    baseline_snapshot_at: str | None = None,
    baseline_ledger_sha256: str | None = None,
    offset: int = 0,
) -> str:
    baseline_snapshot_at = baseline_snapshot_at or snapshot_at
    baseline_ledger_sha256 = baseline_ledger_sha256 or ledger_sha256
    payload = {
        "snapshot_at": snapshot_at,
        "ledger_sha256": ledger_sha256,
        "baseline_snapshot_at": baseline_snapshot_at,
        "baseline_ledger_sha256": baseline_ledger_sha256,
        "kind": kind,
        "offset": offset,
    }
    payload["cursor_sha256"] = _cursor_digest(payload)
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
            "baseline_snapshot_at",
            "baseline_ledger_sha256",
            "kind",
            "offset",
            "cursor_sha256",
        }:
            raise ValueError()
        for key in ("snapshot_at", "baseline_snapshot_at"):
            value = payload[key]
            if not isinstance(value, str) or not value or len(value) > 80:
                raise ValueError()
        for key in ("ledger_sha256", "baseline_ledger_sha256", "cursor_sha256"):
            value = payload[key]
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError()
        if payload["kind"] not in {
            None,
            "article",
            "case-study",
            "dataset",
            "methodology",
            "lab",
            "art",
        }:
            raise ValueError()
        offset = payload["offset"]
        if type(offset) is not int or offset < 0:
            raise ValueError()
        if payload["cursor_sha256"] != _cursor_digest(payload):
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
    name: str, args, tool_version: str = "1.5.0", *, now: datetime | None = None
) -> dict:
    if name not in TOOLS:
        raise _invalid_request()
    if isinstance(args, dict):
        args = PublicChangesInput.model_validate(args)
    now = datetime.now(UTC) if now is None else now
    if now.tzinfo is None or now.utcoffset() is None:
        raise _invalid_request()
    ordered = sorted(SNAPSHOTS)
    latest_snapshot_at = ordered[-1]
    latest = SNAPSHOTS[latest_snapshot_at]
    target_snapshot_at = latest_snapshot_at
    baseline_snapshot_at = ordered[0]
    offset = 0
    if args.since_cursor is not None:
        cur = _decode_cursor(args.since_cursor)
        if cur["kind"] != args.kind:
            raise _invalid_request()
        target_snapshot_at = cur["snapshot_at"]
        baseline_snapshot_at = cur["baseline_snapshot_at"]
        offset = cur["offset"]
        if target_snapshot_at not in SNAPSHOTS or baseline_snapshot_at not in SNAPSHOTS:
            out = _resync_envelope(tool_version, latest_snapshot_at)
            return PublicChangesResult.model_validate(out, strict=True).model_dump()
        target = SNAPSHOTS[target_snapshot_at]
        baseline = SNAPSHOTS[baseline_snapshot_at]
        if cur["ledger_sha256"] != target["ledger_sha256"]:
            raise _invalid_request()
        if cur["baseline_ledger_sha256"] != baseline["ledger_sha256"]:
            raise _invalid_request()
        target_dt = _snapshot_datetime(target_snapshot_at)
        baseline_dt = _snapshot_datetime(baseline_snapshot_at)
        latest_dt = _snapshot_datetime(latest_snapshot_at)
        if target_dt > latest_dt or baseline_dt > target_dt:
            raise _invalid_request()
        if now - target_dt > timedelta(days=CURSOR_MAX_AGE_DAYS):
            out = _resync_envelope(tool_version, latest_snapshot_at)
            return PublicChangesResult.model_validate(out, strict=True).model_dump()
        if offset == 0 and baseline_snapshot_at == target_snapshot_at:
            target_snapshot_at = latest_snapshot_at

    target = SNAPSHOTS[target_snapshot_at]
    baseline = SNAPSHOTS[baseline_snapshot_at]
    all_changes = diff_entries(
        baseline["entries"],
        target["entries"],
        withdrawn_ids=target.get("withdrawn_ids", frozenset()),
        kind=args.kind,
    )
    if offset > len(all_changes):
        raise _invalid_request()
    page_changes = all_changes[offset : offset + MAX_DIFF_ROWS]
    end = offset + len(page_changes)
    truncated = end < len(all_changes)
    if truncated:
        next_cursor = _encode_cursor(
            target_snapshot_at,
            target["ledger_sha256"],
            args.kind,
            baseline_snapshot_at=baseline_snapshot_at,
            baseline_ledger_sha256=baseline["ledger_sha256"],
            offset=end,
        )
    else:
        next_cursor = _encode_cursor(
            latest_snapshot_at, latest["ledger_sha256"], args.kind
        )
    data = {
        "resync_required": False,
        "changes": page_changes,
        "next_cursor": next_cursor,
        "current_snapshot_at": target_snapshot_at,
        "previous_snapshot_at": baseline_snapshot_at,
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
        artifact_count=len(target["entries"]),
        limitations=BASE_LIMITATIONS,
    )
    return PublicChangesResult.model_validate(out, strict=True).model_dump()
