"""Build versioned content bundles from published Caskey Coding output."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .content import field_stats


BASE_URL = "https://caskeycoding.com"
USER_AGENT = "caskeycoding-public-mcp-bundle/1"
LICENSE = "All rights reserved. Attribution does not grant redistribution rights."
LIMITATIONS = [
    "Published owner text from caskeycoding.com as of the bundle snapshot; "
    "quote with the canonical link.",
    "Finance content is educational engineering, not investment advice.",
]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,119}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class BundleSection(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    text: Annotated[str, Field(max_length=4000)]


class BundleArtifact(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    url: str
    published_at: str | None
    published_at_reason: str | None
    kind: Literal["article", "dataset", "methodology"]
    description: Annotated[str, Field(max_length=2000)]
    author: str
    source_name: str
    license: str
    sections: Annotated[list[BundleSection], Field(max_length=200)]
    dataset: None
    limitations: list[str]


class SourceFile(Strict):
    url: str
    sha256: Sha256
    bytes: Annotated[int, Field(ge=0)]


class CaseStudyPageSources(Strict):
    sha256: Sha256
    count: Annotated[int, Field(ge=0)]


class BundleSources(Strict):
    llms_full: SourceFile
    blog_index: SourceFile
    manifest: SourceFile
    case_study_pages: CaseStudyPageSources


class BundleCounts(Strict):
    posts: Annotated[int, Field(ge=0)]
    case_studies: Annotated[int, Field(ge=0)]
    dropped_posts_not_in_index: Annotated[int, Field(ge=0)]
    dropped_posts_future: Annotated[int, Field(ge=0)]
    dropped_pages_not_in_manifest: Annotated[int, Field(ge=0)]
    dropped_non_post_blocks: Annotated[int, Field(ge=0)]


class Bundle(Strict):
    schema_version: Literal[2]
    bundle_version: str
    snapshot_at: str
    sources: BundleSources
    counts: BundleCounts
    artifacts: Annotated[list[BundleArtifact], Field(max_length=490)]


def _post_header(lines: list[str], index: int) -> str | None:
    if index + 3 >= len(lines):
        return None
    if not lines[index].startswith("# ") or len(lines[index]) == 2:
        return None
    if lines[index + 1].strip():
        return None
    match = re.fullmatch(r"URL: https://caskeycoding\.com/blog/(\S+)", lines[index + 2])
    if match is None or not lines[index + 3].startswith("Published: "):
        return None
    return match.group(1)


class ParsedPosts(list[dict]):
    dropped_non_post_blocks: list[list[str]]


def parse_posts(text: str) -> list[dict]:
    lines = text.splitlines()
    outside_fence = []
    fenced = False
    for line in lines:
        outside_fence.append(not fenced)
        if line.startswith("```"):
            fenced = not fenced
    starts = [
        index
        for index in range(len(lines))
        if outside_fence[index] and _post_header(lines, index)
    ]
    posts = ParsedPosts()
    posts.dropped_non_post_blocks = []
    for position, start in enumerate(starts):
        next_start = starts[position + 1] if position + 1 < len(starts) else len(lines)
        slug = _post_header(lines, start)
        cursor = start + 4
        author = ""
        topic = None
        tags = []
        if cursor < next_start and lines[cursor].startswith("Author: "):
            author = lines[cursor][8:]
            cursor += 1
        if cursor < next_start and lines[cursor].startswith("Topic: "):
            topic = lines[cursor][7:]
            cursor += 1
        if cursor < next_start and lines[cursor].startswith("Tags: "):
            tags = [tag.strip() for tag in lines[cursor][6:].split(",") if tag.strip()]
            cursor += 1
        if cursor < next_start and not lines[cursor].strip():
            cursor += 1
        description = ""
        if cursor < next_start and lines[cursor].startswith("> "):
            description = lines[cursor][2:]
            cursor += 1
        if cursor < next_start and not lines[cursor].strip():
            cursor += 1
        end = next_start
        for index in range(cursor, next_start):
            if outside_fence[index] and lines[index].startswith("# "):
                end = index
                posts.dropped_non_post_blocks.append(lines[index:next_start])
                break
        body = "\n".join(lines[cursor:end]).rstrip()
        body_lines = body.splitlines()
        if body_lines and body_lines[-1] == "---":
            body = "\n".join(body_lines[:-1]).rstrip()
        posts.append(
            {
                "slug": slug,
                "title": lines[start][2:],
                "published": lines[start + 3][11:],
                "author": author,
                "topic": topic,
                "tags": tags,
                "description": description,
                "body": body,
            }
        )
    return posts


def published_slugs(index_json: str) -> set[str]:
    return {post["slug"] for post in json.loads(index_json)["posts"]}


def case_study_entries(manifest_json: str) -> dict[str, dict]:
    entries = {}
    for entry in json.loads(manifest_json):
        if entry.get("kind") != "case-study" or entry.get("access") != "public":
            continue
        slug = entry["slug"].removeprefix("/case-studies/")
        entries[slug] = {
            "title": entry["title"],
            "description": entry["description"],
            "since": entry["dates"]["since"],
        }
    return entries


class CaseStudyParser(HTMLParser):
    ignored_tags = {"script", "style", "nav", "svg"}
    ignored_classes = {
        "case-study-page-back",
        "artifact-badges",
        "artifact-meta-line",
        "case-study-section-number",
        "sr-only",
    }
    block_tags = {
        "p",
        "li",
        "h3",
        "h4",
        "figcaption",
        "blockquote",
        "tr",
        "div",
        "section",
        "header",
        "footer",
        "dl",
        "dt",
        "dd",
        "figure",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.main_seen = False
        self.in_main = False
        self.main_depth = 0
        self.stopped = False
        self.ignore_tag = None
        self.ignore_depth = 0
        self.in_h1 = False
        self.h1_depth = 0
        self.in_h2 = False
        self.heading_parts = []
        self.current_title = "Overview"
        self.current_lines = []
        self.current_parts = []
        self.sections = []

    def flush_line(self):
        line = re.sub(r"\s+", " ", "".join(self.current_parts)).strip()
        if line:
            self.current_lines.append(line)
        self.current_parts = []

    def finish_section(self):
        self.flush_line()
        self.sections.append((self.current_title, "\n".join(self.current_lines)))
        self.current_lines = []
        self.current_parts = []

    def handle_starttag(self, tag, attrs):
        if self.stopped:
            return
        if not self.main_seen:
            if tag == "main":
                self.main_seen = True
                self.in_main = True
                self.main_depth = 1
            return
        if not self.in_main:
            return
        if self.ignore_tag is not None:
            if tag == self.ignore_tag:
                self.ignore_depth += 1
            return
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())
        if (
            tag in self.ignored_tags
            or classes & self.ignored_classes
            or attributes.get("aria-hidden") == "true"
        ):
            self.ignore_tag = tag
            self.ignore_depth = 1
            return
        if tag == "main":
            self.main_depth += 1
            return
        if self.in_h1:
            if tag == "h1":
                self.h1_depth += 1
            return
        if tag == "h1":
            self.in_h1 = True
            self.h1_depth = 1
            return
        if tag == "h2":
            self.finish_section()
            self.in_h2 = True
            self.heading_parts = []
            return
        if self.in_h2:
            return
        if tag == "li":
            self.flush_line()
            self.current_parts.append("- ")

    def handle_endtag(self, tag):
        if self.stopped:
            return
        if not self.in_main:
            return
        if self.ignore_tag is not None:
            if tag == self.ignore_tag:
                self.ignore_depth -= 1
                if self.ignore_depth == 0:
                    self.ignore_tag = None
            return
        if tag == "main":
            self.main_depth -= 1
            if self.main_depth == 0:
                if not self.in_h2:
                    self.finish_section()
                self.in_main = False
            return
        if self.in_h1:
            if tag == "h1":
                self.h1_depth -= 1
                if self.h1_depth == 0:
                    self.in_h1 = False
            return
        if self.in_h2:
            if tag == "h2":
                title = re.sub(r"\s+", " ", "".join(self.heading_parts)).strip()
                self.in_h2 = False
                if title == "Related":
                    self.stopped = True
                    self.in_main = False
                else:
                    self.current_title = title
                    self.current_lines = []
                    self.current_parts = []
            return
        if tag == "span":
            self.current_parts.append(" ")
        if tag in self.block_tags:
            self.flush_line()

    def handle_data(self, data):
        if (
            not self.in_main
            or self.stopped
            or self.ignore_tag is not None
            or self.in_h1
        ):
            return
        if self.in_h2:
            self.heading_parts.append(data)
        else:
            self.current_parts.append(data)

    def finish(self):
        if self.in_main and not self.in_h2 and not self.stopped:
            self.finish_section()
            self.in_main = False
        return self.sections


def case_study_sections(html: str) -> list[tuple[str, str]]:
    parser = CaseStudyParser()
    parser.feed(html)
    parser.close()
    return parser.finish()


def absolutize_markdown_links(text: str) -> str:
    """Rewrite root-relative Markdown links outside fenced code blocks."""
    output = []
    fenced = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            output.append(line)
            continue
        if fenced:
            output.append(line)
        else:
            output.append(re.sub(r"\]\(/(?!/)", f"]({BASE_URL}/", line))
    return "".join(output)


def markdown_sections(body: str) -> list[tuple[str, str]]:
    sections = []
    title = "Introduction"
    parts = []
    fenced = False

    def append_section():
        text = absolutize_markdown_links("".join(parts)).strip()
        if title != "Introduction" or text:
            sections.append((title, text))

    for line in body.splitlines(keepends=True):
        if line.startswith("```"):
            fenced = not fenced
            parts.append(line)
            continue
        if not fenced and line.startswith("## "):
            append_section()
            title = line[3:].rstrip("\r\n")
            parts = []
        else:
            parts.append(line)
    append_section()
    return sections


def _pack_splits(parts: list[str], separator: str, limit: int) -> list[str]:
    pieces = []
    current = None
    for part in parts:
        if len(part) > limit:
            if current is not None:
                pieces.append(current)
                current = None
            pieces.extend(_split_text(part, limit))
            continue
        candidate = part if current is None else current + separator + part
        if len(candidate) <= limit:
            current = candidate
        else:
            pieces.append(current)
            current = part
    if current is not None:
        pieces.append(current)
    return pieces


def _split_text(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    if "\n\n" in text:
        return _pack_splits(text.split("\n\n"), "\n\n", limit)
    if "\n" in text:
        return _pack_splits(text.split("\n"), "\n", limit)
    return [text[start : start + limit] for start in range(0, len(text), limit)]


def chunk(title, text, limit=4000) -> list[tuple[str, str]]:
    if limit < 1:
        raise ValueError("chunk limit must be positive")
    pieces = _split_text(text, limit)
    return [
        (title if index == 0 else f"{title} (part {index + 1})", piece)
        for index, piece in enumerate(pieces)
    ]


def section_id(title, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    base = base[:60].strip("-") or "section"
    result = base
    suffix = 2
    while result in used:
        result = f"{base}-{suffix}"
        suffix += 1
    used.add(result)
    return result


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source_file(path: str, text: str) -> dict:
    encoded = text.encode("utf-8")
    return {
        "url": f"{BASE_URL}{path}",
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "bytes": len(encoded),
    }


def _bundle_sections(raw_sections: list[tuple[str, str]]) -> list[dict]:
    used = set()
    sections = []
    for title, text in raw_sections:
        for part_title, part_text in chunk(title, text.strip()):
            sections.append(
                {
                    "id": section_id(part_title, used),
                    "title": part_title[:240],
                    "text": part_text.strip(),
                }
            )
    return sections


def _artifact(
    artifact_id: str,
    title: str,
    description: str,
    url: str,
    published: str,
    author: str,
    raw_sections: list[tuple[str, str]],
) -> dict:
    return {
        "id": artifact_id,
        "title": title[:240],
        "description": description[:2000],
        "url": url,
        "kind": "article",
        "published_at": f"{published}T00:00:00Z",
        "published_at_reason": None,
        "author": author,
        "source_name": "Caskey Coding",
        "license": LICENSE,
        "limitations": LIMITATIONS.copy(),
        "sections": _bundle_sections(raw_sections),
        "dataset": None,
    }


def build(
    llms_full: str,
    blog_index: str,
    manifest: str,
    pages: dict[str, str],
    snapshot_at: str,
) -> dict:
    if not snapshot_at.endswith("Z"):
        raise ValueError("snapshot_at must be a UTC timestamp ending Z")
    snapshot_date = datetime.fromisoformat(snapshot_at[:-1] + "+00:00").date()
    index_slugs = published_slugs(blog_index)
    dropped_not_in_index = 0
    dropped_future = 0
    included_posts = []
    count_match = re.search(r"(\d+) posts, newest first\.", llms_full)
    if count_match is None:
        raise ValueError("post count line missing")
    parsed_posts = parse_posts(llms_full)
    if len(parsed_posts) != int(count_match.group(1)):
        raise ValueError("post count mismatch")
    if not index_slugs.issubset({post["slug"] for post in parsed_posts}):
        raise ValueError("index slug missing from text")
    if any(
        block[0] != "# Public MCP reference"
        for block in parsed_posts.dropped_non_post_blocks
    ):
        raise ValueError("unexpected non-post block")
    for post in parsed_posts:
        if post["slug"] not in index_slugs:
            dropped_not_in_index += 1
            continue
        if post["published"] > snapshot_date.isoformat():
            dropped_future += 1
            continue
        included_posts.append(post)
    included_posts.sort(key=lambda post: post["slug"])
    included_posts.sort(key=lambda post: post["published"], reverse=True)

    entries = case_study_entries(manifest)
    included_pages = {slug: pages[slug] for slug in sorted(entries) if slug in pages}
    dropped_pages = sum(slug not in entries for slug in pages)

    artifacts = [
        _artifact(
            post["slug"],
            post["title"],
            post["description"],
            f"{BASE_URL}/blog/{post['slug']}",
            post["published"],
            post["author"],
            markdown_sections(post["body"]),
        )
        for post in included_posts
    ]
    artifacts.extend(
        _artifact(
            f"case-study-{slug}",
            entries[slug]["title"],
            entries[slug]["description"],
            f"{BASE_URL}/case-studies/{slug}",
            entries[slug]["since"],
            "Eric Caskey",
            case_study_sections(included_pages[slug]),
        )
        for slug in included_pages
    )

    if len(artifacts) > 490:
        raise ValueError("bundle artifact cap exceeded")

    identifiers = [artifact["id"] for artifact in artifacts]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("duplicate artifact id")
    if any(not artifact["sections"] for artifact in artifacts):
        raise ValueError("artifact has zero sections")

    canonical_artifacts = json.dumps(
        artifacts, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    page_hashes = "".join(
        f"{slug}\n{_sha256(included_pages[slug])}\n" for slug in included_pages
    )
    bundle = {
        "schema_version": 2,
        "bundle_version": (
            f"{snapshot_date.isoformat().replace('-', '')}-"
            f"{hashlib.sha256(canonical_artifacts).hexdigest()[:12]}"
        ),
        "snapshot_at": snapshot_at,
        "sources": {
            "llms_full": _source_file("/llms-full.txt", llms_full),
            "blog_index": _source_file("/blog-index.json", blog_index),
            "manifest": _source_file("/manifest.json", manifest),
            "case_study_pages": {
                "sha256": _sha256(page_hashes),
                "count": len(included_pages),
            },
        },
        "counts": {
            "posts": len(included_posts),
            "case_studies": len(included_pages),
            "dropped_posts_not_in_index": dropped_not_in_index,
            "dropped_posts_future": dropped_future,
            "dropped_pages_not_in_manifest": dropped_pages,
            "dropped_non_post_blocks": len(parsed_posts.dropped_non_post_blocks),
        },
        "artifacts": artifacts,
    }
    return Bundle.model_validate(bundle).model_dump(mode="python")


def _fetch_text(url: str, timeout: int) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"fetch failed with status {response.status}: {url}")
        return response.read().decode("utf-8")


def fetch(base="https://caskeycoding.com", timeout=20) -> dict:
    base = base.rstrip("/")
    llms_full = _fetch_text(f"{base}/llms-full.txt", timeout)
    blog_index = _fetch_text(f"{base}/blog-index.json", timeout)
    manifest = _fetch_text(f"{base}/manifest.json", timeout)
    pages = {
        slug: _fetch_text(f"{base}/case-studies/{slug}", timeout)
        for slug in sorted(case_study_entries(manifest))
    }
    return {
        "llms_full": llms_full,
        "blog_index": blog_index,
        "manifest": manifest,
        "pages": pages,
    }


def render_text(bundle: dict) -> str:
    blocks = []
    for artifact in bundle["artifacts"]:
        blocks.extend(
            [
                artifact["id"],
                artifact["title"],
                artifact["url"],
                artifact["description"],
            ]
        )
        for section in artifact["sections"]:
            blocks.extend([section["title"], section["text"]])
    return "\n\n".join(blocks)


def _snapshot_at(value):
    return value or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_bundle(path: Path, bundle: dict):
    document = json.dumps(bundle, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(document.encode("utf-8"))


def build_index(bundle_bytes: bytes) -> dict:
    bundle = json.loads(bundle_bytes)
    return {
        "schema_version": 1,
        "bundle_sha256": hashlib.sha256(bundle_bytes).hexdigest(),
        "tokenizer": "public_mcp.content._tokens",
        "artifacts": {
            item["id"]: [[dict(counts), length] for counts, length in field_stats(item)]
            for item in bundle["artifacts"]
        },
    }


def write_index(bundle_path, index_path):
    bundle_path = Path(bundle_path)
    index_path = Path(index_path)
    document = json.dumps(
        build_index(bundle_path.read_bytes()), separators=(",", ":"), sort_keys=True
    )
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_bytes((document + "\n").encode("utf-8"))


def _print_summary(bundle: dict):
    counts = bundle["counts"]
    print(
        f"posts={counts['posts']} case_studies={counts['case_studies']} "
        f"dropped_posts_not_in_index={counts['dropped_posts_not_in_index']} "
        f"dropped_posts_future={counts['dropped_posts_future']} "
        f"dropped_pages_not_in_manifest={counts['dropped_pages_not_in_manifest']}"
    )


def _pr_body(
    bundle: dict,
    previous: dict | None,
    scan_sha256: str,
    index_sha256: str,
    scanned_text_bytes: int,
) -> str:
    current_ids = {artifact["id"] for artifact in bundle["artifacts"]}
    lines = [
        f"# chore(backend): refresh public MCP content bundle {bundle['bundle_version']}",
        "",
        f"snapshot_at: {bundle['snapshot_at']}",
        f"bundle_version: {bundle['bundle_version']}",
        f"counts: {json.dumps(bundle['counts'], sort_keys=True)}",
        "",
    ]
    if previous is None:
        lines.extend(["first bundle", ""])
    else:
        previous_ids = {artifact["id"] for artifact in previous["artifacts"]}
        for title, identifiers in (
            ("Added ids", sorted(current_ids - previous_ids)),
            ("Removed ids", sorted(previous_ids - current_ids)),
        ):
            lines.extend([f"## {title}", ""])
            lines.extend(f"- {identifier}" for identifier in identifiers)
            if not identifiers:
                lines.append("- none")
            lines.append("")
    lines.extend(["## Sources", ""])
    for name in ("llms_full", "blog_index", "manifest"):
        source = bundle["sources"][name]
        lines.append(
            f"- {source['url']}: sha256 {source['sha256']}; bytes {source['bytes']}"
        )
    pages = bundle["sources"]["case_study_pages"]
    lines.extend(
        [
            f"- case-study pages: sha256 {pages['sha256']}; count {pages['count']}",
            "",
            f"content-index.json: sha256 {index_sha256}",
            f"public-mcp-private scan: exit 0; scanned text {scanned_text_bytes} "
            f"bytes, sha256 {scan_sha256}",
            "",
            "Data-only change: no code changed.",
            "",
            "Deploy stays manual and owner-approved; run `python "
            "public_mcp/tools/probe_live.py` after the deploy.",
            "",
        ]
    )
    return "\n".join(lines)


def _refresh(args):
    sources = fetch()
    bundle = build(**sources, snapshot_at=_snapshot_at(args.snapshot_at))
    specs_root = args.specs_root.resolve()
    scanner = specs_root / "_shared" / "tooling" / "voice_scan.py"
    rendered = render_text(bundle)
    if not scanner.is_file():
        print("disclosure scan failed (exit 1); bundle not written")
        print(f"scanner not found: {scanner}")
        return 1
    scanned_text_bytes = len(rendered.encode("utf-8"))
    with tempfile.TemporaryDirectory() as temporary_directory:
        text_path = Path(temporary_directory) / "content-bundle.txt"
        text_path.write_bytes(rendered.encode("utf-8"))
        if (
            not text_path.is_file()
            or text_path.stat().st_size == 0
            or text_path.stat().st_size != scanned_text_bytes
        ):
            print("disclosure scan input missing or empty; bundle not written")
            return 1
        result = subprocess.run(
            [
                sys.executable,
                str(scanner),
                "--profile",
                "public-mcp-private",
                "--root",
                temporary_directory,
                "--files",
                "content-bundle.txt",
                "--require-files",
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=specs_root,
        )
    if result.returncode != 0:
        print(f"disclosure scan failed (exit {result.returncode}); bundle not written")
        output = "\n".join(part for part in (result.stdout, result.stderr) if part)
        for line in output.splitlines()[-20:]:
            print(line)
        return 1

    previous = None
    if args.out.exists():
        previous = json.loads(args.out.read_text(encoding="utf-8"))
    _write_bundle(args.out, bundle)
    index_path = args.out.with_name("content-index.json")
    write_index(args.out, index_path)
    index_sha256 = hashlib.sha256(index_path.read_bytes()).hexdigest()
    args.pr_body_out.parent.mkdir(parents=True, exist_ok=True)
    args.pr_body_out.write_text(
        _pr_body(bundle, previous, _sha256(rendered), index_sha256, scanned_text_bytes),
        encoding="utf-8",
    )
    _print_summary(bundle)
    return 0


def _build(args):
    sources = fetch()
    bundle = build(**sources, snapshot_at=_snapshot_at(args.snapshot_at))
    _write_bundle(args.out, bundle)
    write_index(args.out, args.out.with_name("content-index.json"))
    if args.text_out is not None:
        args.text_out.parent.mkdir(parents=True, exist_ok=True)
        args.text_out.write_bytes((render_text(bundle) + "\n").encode("utf-8"))
    _print_summary(bundle)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build")
    build_parser.add_argument("--out", type=Path, required=True)
    build_parser.add_argument("--snapshot-at")
    build_parser.add_argument("--text-out", type=Path)
    refresh_parser = subparsers.add_parser("refresh")
    refresh_parser.add_argument("--specs-root", type=Path, required=True)
    refresh_parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).parent / "data" / "content-bundle.json",
    )
    refresh_parser.add_argument("--snapshot-at")
    refresh_parser.add_argument(
        "--pr-body-out", type=Path, default=Path("content-bundle-pr.md")
    )
    index_parser = subparsers.add_parser("index")
    index_parser.add_argument("--bundle", type=Path, required=True)
    index_parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "build":
        return _build(args)
    if args.command == "index":
        write_index(args.bundle, args.out)
        return 0
    return _refresh(args)


if __name__ == "__main__":
    raise SystemExit(main())
