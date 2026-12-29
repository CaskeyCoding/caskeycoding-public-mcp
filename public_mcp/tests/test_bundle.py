import copy
import hashlib
import json
from html.parser import HTMLParser

import pytest

import public_mcp.bundle as bundle_module
from public_mcp.content import field_stats


SNAPSHOT_AT = "2026-12-13T12:00:00Z"
FINANCE_STATEMENT = "Finance content is educational engineering, not investment advice."
LONG_REGION = "\n\n".join(f"Paragraph {index} " + "x" * 3000 for index in range(3))
LLMS_FULL = f"""# Caskey Coding
Published owner content
Canonical source: https://caskeycoding.com
> This is the full-text companion to https://caskeycoding.com/llms.txt. 4 posts, newest first.
Snapshot input for tests

# Kept post

URL: https://caskeycoding.com/blog/kept-post
Published: 2026-12-01
Author: Eric Caskey
Topic: Engineering
Tags: python, publishing

> Kept post description.

Kept post introduction.
---

# Planted draft

URL: https://caskeycoding.com/blog/planted-draft
Published: 2026-12-02
Author: Eric Caskey

> Planted draft description.

PLANTED_DRAFT_BODY
---

# Future post

URL: https://caskeycoding.com/blog/future-post
Published: 2026-12-14
Author: Eric Caskey

> Future post description.

FUTURE_POST_BODY
---

# Code post

URL: https://caskeycoding.com/blog/code-post
Published: 2026-12-12
Author: Eric Caskey

> Code post description.

Before the code fence.
```
# not a header
## not a section
```
## Real section
{LONG_REGION}

# Public MCP reference
Guide: https://caskeycoding.com/mcp
TRAILER-SENTINEL-TEXT
## Troubleshooting
more trailer
{{"registry_version": "1.0.0"}}
"""
BLOG_INDEX = json.dumps(
    {
        "generatedAt": "2026-12-13T11:00:00Z",
        "count": 3,
        "posts": [
            {"slug": "kept-post", "title": "Kept post", "date": "2026-12-01"},
            {"slug": "future-post", "title": "Future post", "date": "2026-12-14"},
            {"slug": "code-post", "title": "Code post", "date": "2026-12-12"},
        ],
    }
)
MANIFEST = json.dumps(
    [
        {
            "kind": "case-study",
            "access": "public",
            "slug": "/case-studies/kept-case",
            "title": "Kept case",
            "description": "Kept case description.",
            "dates": {"since": "2026-11-01"},
        },
        {
            "kind": "case-study",
            "access": "private",
            "slug": "/case-studies/private-case",
            "title": "Private case",
            "description": "Private case description.",
            "dates": {"since": "2026-11-02"},
        },
        {
            "kind": "project",
            "access": "public",
            "slug": "/projects/other-entry",
            "title": "Other entry",
            "description": "Other entry description.",
            "dates": {"since": "2026-10-01"},
        },
    ]
)
KEPT_CASE_PAGE = """
<html><body>
<nav>NAV_SECRET</nav>
<main>
<h1>Kept case</h1>
<p>Case overview lead.</p>
<h2>Details</h2>
<p>Detail paragraph.</p>
<ul><li>First detail</li><li>Second detail</li></ul>
<h2>Results</h2>
<p>Result paragraph.</p>
<ul><li>First result</li></ul>
<script>SCRIPT_SECRET</script>
<h2>Related</h2>
<a href="/elsewhere">RELATED_SECRET</a>
</main>
</body></html>
"""
CHROME_CASE_PAGE = """
<main id="main"><article class="case-study-page">
<script type="application/ld+json">{"name": "Title"}</script>
<p class="case-study-page-back"><a href="/case-studies">← All Case Studies</a></p>
<div class="case-study-page-header"><img alt="" src="/x.png"/><div><span class="case-study-page-company">Prudential Financial</span><span class="case-study-page-meta">2016 – 2021<!-- --> · <!-- -->Remote Access SRE; owner of the platform</span></div></div>
<h1 class="case-study-page-title">Title</h1>
<div class="case-study-impact-callout"><p class="case-study-impact-callout-text">Led the move to a reliable platform.</p></div>
<section class="artifact-meta"><h2 class="sr-only">About this artifact</h2><p class="artifact-badges"><span class="artifact-chip">case-study</span><span class="epistemic-badge">on-the-record</span><span class="artifact-chip">archived</span></p><p class="artifact-meta-line">markets · automation · part of ... · since 2026</p><p class="artifact-disclosure">Hobbyist research, not investment advice.</p></section>
<div class="case-study-reading-layout"><div class="case-study-body"><section class="case-study-section"><div class="case-study-section-heading"><span class="case-study-section-number" aria-hidden="true">01</span><h2>The Problem</h2></div><p>Problem paragraph.</p></section>
<section class="case-study-section"><div class="case-study-section-heading"><h2>The Outcome</h2></div><p>Outcome paragraph.</p></section>
<h2>Related</h2><p>Related material.</p></div></div>
</article></main>
"""
PLANTED_CASE_PAGE = """
<html><body>
<nav>PLANTED_CASE_NAV</nav>
<main>
<h1>Planted case</h1>
<p>PLANTED_CASE_BODY</p>
<h2>Details</h2>
<p>Planted detail.</p>
<ul><li>Planted detail item</li></ul>
<h2>Results</h2>
<p>Planted result.</p>
<ul><li>Planted result item</li></ul>
<script>PLANTED_CASE_SCRIPT</script>
<h2>Related</h2>
<a href="/elsewhere">Planted related link</a>
</main>
</body></html>
"""
PRIVATE_CASE_PAGE = """
<html><body>
<main>
<h1>Private case</h1>
<p>PRIVATE_CASE_BODY</p>
</main>
</body></html>
"""
CASE_PAGES = {
    "kept-case": KEPT_CASE_PAGE,
    "planted-case": PLANTED_CASE_PAGE,
    "private-case": PRIVATE_CASE_PAGE,
}


class NaiveMainParser(HTMLParser):
    block_tags = {
        "p",
        "li",
        "h1",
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
        self.in_main = False
        self.main_depth = 0
        self.stopped = False
        self.ignore_tag = None
        self.ignore_depth = 0
        self.in_h2 = False
        self.heading_parts = []
        self.current_parts = []
        self.lines = []

    def flush_line(self):
        line = " ".join("".join(self.current_parts).split())
        if line:
            self.lines.append(line)
        self.current_parts = []

    def handle_starttag(self, tag, attrs):
        if self.stopped:
            return
        if not self.in_main:
            if tag == "main":
                self.in_main = True
                self.main_depth = 1
            return
        if self.ignore_tag is not None:
            if tag == self.ignore_tag:
                self.ignore_depth += 1
            return
        if tag in {"script", "style"}:
            self.ignore_tag = tag
            self.ignore_depth = 1
            return
        if tag == "main":
            self.main_depth += 1
            return
        if tag == "h2":
            self.flush_line()
            self.in_h2 = True
            self.heading_parts = []
            return
        if self.in_h2:
            return
        if tag == "li":
            self.flush_line()
            self.current_parts.append("- ")

    def handle_endtag(self, tag):
        if self.stopped or not self.in_main:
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
                self.flush_line()
                self.in_main = False
            return
        if self.in_h2:
            if tag == "h2":
                title = " ".join("".join(self.heading_parts).split())
                self.in_h2 = False
                if title == "Related":
                    self.stopped = True
                    self.in_main = False
                elif title:
                    self.lines.append(title)
            return
        if tag == "span":
            self.current_parts.append(" ")
        if tag in self.block_tags:
            self.flush_line()

    def handle_data(self, data):
        if not self.in_main or self.stopped or self.ignore_tag is not None:
            return
        if self.in_h2:
            self.heading_parts.append(data)
        else:
            self.current_parts.append(data)

    def finish(self):
        if self.in_main and not self.in_h2 and not self.stopped:
            self.flush_line()
        return self.lines


def naive_main_lines(html):
    parser = NaiveMainParser()
    parser.feed(html)
    parser.close()
    return parser.finish()


def build_bundle():
    return bundle_module.build(LLMS_FULL, BLOG_INDEX, MANIFEST, CASE_PAGES, SNAPSHOT_AT)


def fixture_sources(blog_index=BLOG_INDEX):
    return {
        "llms_full": LLMS_FULL,
        "blog_index": blog_index,
        "manifest": MANIFEST,
        "pages": CASE_PAGES,
    }


def generated_post_sources(count):
    blocks = [
        "# Caskey Coding",
        "> This is the full-text companion to https://caskeycoding.com/llms.txt. "
        f"{count} posts, newest first.",
    ]
    index_posts = []
    for index in range(count):
        slug = f"generated-post-{index}"
        index_posts.append({"slug": slug})
        blocks.append(
            f"""# Generated post {index}

URL: https://caskeycoding.com/blog/{slug}
Published: 2026-12-01

> Generated post description.

Generated post body.
---"""
        )
    return "\n\n".join(blocks), json.dumps({"posts": index_posts})


def fake_specs_root(tmp_path):
    root = tmp_path / "specs"
    scanner = root / "_shared" / "tooling" / "voice_scan.py"
    scanner.parent.mkdir(parents=True)
    scanner.write_text(
        "import json\n"
        "import os\n"
        "import sys\n"
        "print(json.dumps(sys.argv))\n"
        "raise SystemExit(int(os.environ.get('FAKE_SCAN_EXIT', '0')))\n",
        encoding="utf-8",
    )
    return root


def refresh_args(root, out, body):
    return [
        "refresh",
        "--specs-root",
        str(root),
        "--out",
        str(out),
        "--pr-body-out",
        str(body),
        "--snapshot-at",
        SNAPSHOT_AT,
    ]


def artifact(bundle, artifact_id):
    return next(item for item in bundle["artifacts"] if item["id"] == artifact_id)


def test_only_indexed_dated_posts_and_manifest_pages_enter():
    bundle = build_bundle()

    assert {item["id"] for item in bundle["artifacts"]} == {
        "kept-post",
        "code-post",
        "case-study-kept-case",
    }
    serialized = json.dumps(bundle)
    assert "planted-draft" not in serialized
    assert "PLANTED_DRAFT_BODY" not in serialized
    assert "future-post" not in serialized
    assert "FUTURE_POST_BODY" not in serialized
    assert "planted-case" not in serialized
    assert "PLANTED_CASE_BODY" not in serialized
    assert bundle["counts"] == {
        "posts": 2,
        "case_studies": 1,
        "dropped_posts_not_in_index": 1,
        "dropped_posts_future": 1,
        "dropped_pages_not_in_manifest": 2,
        "dropped_non_post_blocks": 1,
    }


def test_trailer_excluded():
    bundle = build_bundle()

    serialized = json.dumps(bundle)
    assert "TRAILER-SENTINEL-TEXT" not in serialized
    assert "Troubleshooting" not in serialized
    assert "registry_version" not in serialized
    assert bundle["counts"].get("dropped_non_post_blocks") == 1
    oldest = artifact(bundle, "kept-post")
    assert oldest["sections"][-1]["text"] == "Kept post introduction."


def test_separator_stripped():
    bundle = build_bundle()

    assert all(
        not section["text"].endswith("---")
        for item in bundle["artifacts"]
        for section in item["sections"]
    )


def test_unexpected_top_level_block_fails():
    llms_full = LLMS_FULL.replace("# Public MCP reference", "# Something else")

    with pytest.raises(ValueError, match="unexpected non-post block"):
        bundle_module.build(llms_full, BLOG_INDEX, MANIFEST, CASE_PAGES, SNAPSHOT_AT)


def test_access_filter():
    bundle = build_bundle()

    assert "PRIVATE_CASE_BODY" not in json.dumps(bundle)
    assert "case-study-private-case" not in {item["id"] for item in bundle["artifacts"]}


def test_post_parser_reads_optional_metadata():
    posts = bundle_module.parse_posts(LLMS_FULL)

    assert len(posts) == 4
    kept = next(post for post in posts if post["slug"] == "kept-post")
    assert kept["topic"] == "Engineering"
    assert kept["tags"] == ["python", "publishing"]
    assert kept["description"] == "Kept post description."
    assert kept["body"] == "Kept post introduction."


def test_fenced_header_example_does_not_split_post():
    llms_full = """# Caskey Coding
> This is the full-text companion to https://caskeycoding.com/llms.txt. 1 posts, newest first.

# Real post

URL: https://caskeycoding.com/blog/real-post
Published: 2026-12-01

> Real post description.

Before the fence.
```
# Fake

URL: https://caskeycoding.com/blog/not-a-post
Published: 2026-01-01
```
AFTER-FENCE-SENTINEL
"""
    blog_index = json.dumps({"posts": [{"slug": "real-post"}]})

    bundle = bundle_module.build(llms_full, blog_index, "[]", {}, SNAPSHOT_AT)

    assert len(bundle["artifacts"]) == 1
    text = "\n".join(section["text"] for section in bundle["artifacts"][0]["sections"])
    assert "# Fake" in text
    assert "URL: https://caskeycoding.com/blog/not-a-post" in text
    assert "Published: 2026-01-01" in text
    assert "AFTER-FENCE-SENTINEL" in text
    assert "not-a-post" not in {item["id"] for item in bundle["artifacts"]}


def test_post_count_mismatch_fails():
    llms_full = LLMS_FULL.replace("4 posts, newest first", "5 posts, newest first")

    with pytest.raises(ValueError, match="post count mismatch"):
        bundle_module.build(llms_full, BLOG_INDEX, MANIFEST, CASE_PAGES, SNAPSHOT_AT)


def test_post_count_line_missing_fails():
    llms_full = "\n".join(
        line for line in LLMS_FULL.splitlines() if "posts, newest first." not in line
    )

    with pytest.raises(ValueError, match="post count line missing"):
        bundle_module.build(llms_full, BLOG_INDEX, MANIFEST, CASE_PAGES, SNAPSHOT_AT)


def test_index_slug_missing_from_text_fails():
    index = json.loads(BLOG_INDEX)
    index["posts"].append({"slug": "missing-post"})

    with pytest.raises(ValueError, match="index slug missing from text"):
        bundle_module.build(
            LLMS_FULL, json.dumps(index), MANIFEST, CASE_PAGES, SNAPSHOT_AT
        )


def test_code_fences_do_not_create_headers_or_sections():
    code = artifact(build_bundle(), "code-post")

    assert "# not a header" in code["sections"][0]["text"]
    assert "## not a section" in code["sections"][0]["text"]
    assert all(section["title"] != "not a section" for section in code["sections"])
    assert any(section["title"] == "Real section" for section in code["sections"])


def test_sections_are_bounded_and_long_region_has_part_titles():
    bundle = build_bundle()

    assert all(
        len(section["text"]) <= 4000
        for item in bundle["artifacts"]
        for section in item["sections"]
    )
    code = artifact(bundle, "code-post")
    assert any(
        section["title"] == "Real section (part 2)" for section in code["sections"]
    )
    pieces = bundle_module.chunk("Long region", LONG_REGION)
    assert "\n\n".join(text for _, text in pieces) == LONG_REGION


def test_chunk_round_trip_for_paragraph_line_and_hard_splits():
    paragraphs = "\n\n".join(("a" * 2500, "b" * 2500, "c" * 1000))
    lines = "\n".join(("a" * 2500, "b" * 2500))
    long_line = "x" * 9000

    paragraph_pieces = bundle_module.chunk("Paragraphs", paragraphs)
    line_pieces = bundle_module.chunk("Lines", lines)
    hard_pieces = bundle_module.chunk("Hard", long_line)

    assert "\n\n".join(text for _, text in paragraph_pieces) == paragraphs
    assert "\n".join(text for _, text in line_pieces) == lines
    assert "".join(text for _, text in hard_pieces) == long_line
    assert paragraph_pieces[1][0] == "Paragraphs (part 2)"
    assert line_pieces[1][0] == "Lines (part 2)"
    assert hard_pieces[2][0] == "Hard (part 3)"


def test_case_study_chrome_stripped():
    sections = bundle_module.case_study_sections(CHROME_CASE_PAGE)

    assert [title for title, _ in sections] == [
        "Overview",
        "The Problem",
        "The Outcome",
    ]
    texts = [text for _, text in sections]
    lines = [line for text in texts for line in text.splitlines()]
    assert "All Case Studies" not in "\n".join(texts)
    assert "on-the-record" not in lines
    assert "case-study" not in lines
    assert "archived" not in lines
    assert "01" not in lines
    assert "About this artifact" not in [title for title, _ in sections]
    overview = texts[0]
    assert (
        "Prudential Financial 2016" in overview
        or "Prudential Financial\n2016" in overview
    )
    assert "Financial2016" not in overview
    assert "Led the move to a reliable platform." in overview.splitlines()


def test_case_study_disclosure_kept():
    sections = bundle_module.case_study_sections(CHROME_CASE_PAGE)

    lines = {line for _, text in sections for line in text.splitlines() if line.strip()}
    assert "Hobbyist research, not investment advice." in lines
    assert "case-study on-the-record archived" not in lines
    assert "markets · automation · part of ... · since 2026" not in lines


def test_case_study_strip_removes_only_known_chrome():
    sections = bundle_module.case_study_sections(CHROME_CASE_PAGE)

    naive_lines = {line for line in naive_main_lines(CHROME_CASE_PAGE) if line.strip()}
    built_lines = {
        line
        for title, text in sections
        for line in [title, *text.splitlines()]
        if line.strip()
    }
    assert naive_lines - built_lines == {
        "← All Case Studies",
        "About this artifact",
        "case-study on-the-record archived",
        "markets · automation · part of ... · since 2026",
        "01",
        "Title",
    }


def test_bundle_limitations_carry_finance_statement():
    bundle = build_bundle()

    assert bundle["artifacts"]
    assert all(FINANCE_STATEMENT in item["limitations"] for item in bundle["artifacts"])
    assert all(
        item["limitations"] == bundle_module.LIMITATIONS for item in bundle["artifacts"]
    )


def test_case_study_sections_exclude_chrome_and_related_material():
    case = artifact(build_bundle(), "case-study-kept-case")

    assert [section["title"] for section in case["sections"]] == [
        "Overview",
        "Details",
        "Results",
    ]
    serialized = json.dumps(case["sections"])
    assert "NAV_SECRET" not in serialized
    assert "SCRIPT_SECRET" not in serialized
    assert "RELATED_SECRET" not in serialized
    assert "Related" not in serialized
    assert "- First detail\n- Second detail" in case["sections"][1]["text"]
    assert "- First result" in case["sections"][2]["text"]


def test_bundle_artifact_cap_allows_490():
    llms_full, blog_index = generated_post_sources(490)

    bundle = bundle_module.build(llms_full, blog_index, "[]", {}, SNAPSHOT_AT)

    assert len(bundle["artifacts"]) == 490


def test_bundle_artifact_cap_rejects_491():
    llms_full, blog_index = generated_post_sources(491)

    with pytest.raises(ValueError, match="bundle artifact cap exceeded"):
        bundle_module.build(llms_full, blog_index, "[]", {}, SNAPSHOT_AT)


def test_build_is_deterministic():
    first = build_bundle()
    second = build_bundle()

    canonical_first = json.dumps(
        first, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    canonical_second = json.dumps(
        second, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    assert canonical_first.encode() == canonical_second.encode()
    assert first["bundle_version"] == second["bundle_version"]


def test_build_index_matches_field_stats():
    bundle_bytes = json.dumps(build_bundle(), sort_keys=True).encode("utf-8")

    index = bundle_module.build_index(bundle_bytes)

    assert index["schema_version"] == 1
    assert index["bundle_sha256"] == hashlib.sha256(bundle_bytes).hexdigest()
    assert index["tokenizer"] == "public_mcp.content._tokens"
    assert set(index["artifacts"]) == {
        item["id"] for item in build_bundle()["artifacts"]
    }
    for item in build_bundle()["artifacts"]:
        expected = [[dict(counts), length] for counts, length in field_stats(item)]
        assert index["artifacts"][item["id"]] == expected


def test_source_hash_uses_utf8_fixture_bytes():
    bundle = build_bundle()

    assert (
        bundle["sources"]["llms_full"]["sha256"]
        == hashlib.sha256(LLMS_FULL.encode("utf-8")).hexdigest()
    )
    assert bundle["sources"]["llms_full"]["bytes"] == len(LLMS_FULL.encode("utf-8"))


def test_artifact_id_limit_and_long_slug_acceptance():
    bundle = build_bundle()
    invalid = copy.deepcopy(bundle["artifacts"][0])
    invalid["id"] = "a" * 121
    with pytest.raises(ValueError):
        bundle_module.BundleArtifact.model_validate(invalid)

    long_slug = "a" * 82
    long_bundle = bundle_module.build(
        LLMS_FULL.replace("kept-post", long_slug),
        BLOG_INDEX.replace("kept-post", long_slug),
        MANIFEST,
        CASE_PAGES,
        SNAPSHOT_AT,
    )
    assert long_slug in {item["id"] for item in long_bundle["artifacts"]}


def test_render_text_contains_every_section_text():
    bundle = build_bundle()

    rendered = bundle_module.render_text(bundle)
    for item in bundle["artifacts"]:
        for section in item["sections"]:
            assert section["text"] in rendered


def test_section_id_collisions_get_numeric_suffixes():
    used = set()

    assert bundle_module.section_id("A title", used) == "a-title"
    assert bundle_module.section_id("A title", used) == "a-title-2"
    assert bundle_module.section_id("A title", used) == "a-title-3"


def test_main_build_writes_json_and_text_without_network(tmp_path, monkeypatch, capsys):
    output = tmp_path / "content-bundle.json"
    text_output = tmp_path / "content-bundle.txt"
    monkeypatch.setattr(
        bundle_module,
        "fetch",
        lambda: {
            "llms_full": LLMS_FULL,
            "blog_index": BLOG_INDEX,
            "manifest": MANIFEST,
            "pages": CASE_PAGES,
        },
    )

    bundle_module.main(
        [
            "build",
            "--out",
            str(output),
            "--snapshot-at",
            SNAPSHOT_AT,
            "--text-out",
            str(text_output),
        ]
    )

    assert json.loads(output.read_text(encoding="utf-8")) == build_bundle()
    index_output = output.with_name("content-index.json")
    assert json.loads(index_output.read_text(encoding="utf-8")) == (
        bundle_module.build_index(output.read_bytes())
    )
    assert text_output.read_text(encoding="utf-8").rstrip("\n") == (
        bundle_module.render_text(build_bundle())
    )
    summary = capsys.readouterr().out
    assert "posts=2" in summary
    assert "case_studies=1" in summary


def test_index_subcommand_writes_prebuilt_index_without_fetch(tmp_path, monkeypatch):
    bundle_path = tmp_path / "bundle.json"
    bundle_bytes = json.dumps(build_bundle(), sort_keys=True).encode("utf-8")
    bundle_path.write_bytes(bundle_bytes)
    output = tmp_path / "nested" / "content-index.json"

    def unexpected_fetch():
        raise AssertionError("index command fetched sources")

    monkeypatch.setattr(bundle_module, "fetch", unexpected_fetch)

    assert (
        bundle_module.main(
            ["index", "--bundle", str(bundle_path), "--out", str(output)]
        )
        == 0
    )

    assert json.loads(output.read_text(encoding="utf-8")) == (
        bundle_module.build_index(bundle_bytes)
    )
    assert output.read_bytes().endswith(b"\n")


def test_refresh_passing_scan_writes_bundle_and_data_only_pr_body(
    tmp_path, monkeypatch
):
    root = fake_specs_root(tmp_path)
    out = tmp_path / "content-bundle.json"
    body = tmp_path / "content-bundle-pr.md"
    monkeypatch.setenv("FAKE_SCAN_EXIT", "0")
    monkeypatch.setattr(bundle_module, "fetch", fixture_sources)
    completed = []
    real_run = bundle_module.subprocess.run

    def recording_run(*args, **kwargs):
        result = real_run(*args, **kwargs)
        completed.append(result)
        return result

    monkeypatch.setattr(bundle_module.subprocess, "run", recording_run)

    assert bundle_module.main(refresh_args(root, out, body)) == 0

    refreshed = json.loads(out.read_text(encoding="utf-8"))
    assert refreshed == build_bundle()
    index_path = out.with_name("content-index.json")
    index_bytes = index_path.read_bytes()
    assert json.loads(index_bytes) == bundle_module.build_index(out.read_bytes())
    pr_body = body.read_text(encoding="utf-8")
    assert refreshed["bundle_version"] in pr_body
    assert f"content-index.json: sha256 {hashlib.sha256(index_bytes).hexdigest()}" in (
        pr_body
    )
    assert "public-mcp-private scan: exit 0" in pr_body
    assert "Data-only change: no code changed." in pr_body
    assert "first bundle" in pr_body
    for name in ("llms_full", "blog_index", "manifest"):
        source = refreshed["sources"][name]
        assert source["url"] in pr_body
        assert f"sha256 {source['sha256']}; bytes {source['bytes']}" in pr_body
    pages = refreshed["sources"]["case_study_pages"]
    assert f"sha256 {pages['sha256']}; count {pages['count']}" in pr_body
    rendered = bundle_module.render_text(refreshed)
    scanned_text_bytes = len(rendered.encode("utf-8"))
    scan_sha256 = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    assert f"scanned text {scanned_text_bytes} bytes, sha256 {scan_sha256}" in pr_body
    scanner_argv = json.loads(completed[0].stdout)
    assert scanner_argv[scanner_argv.index("--profile") + 1] == "public-mcp-private"
    assert scanner_argv[scanner_argv.index("--files") + 1] == "content-bundle.txt"
    assert "--require-files" in scanner_argv


def test_refresh_empty_scan_input_writes_nothing(tmp_path, monkeypatch, capsys):
    root = fake_specs_root(tmp_path)
    out = tmp_path / "content-bundle.json"
    body = tmp_path / "content-bundle-pr.md"
    monkeypatch.setenv("FAKE_SCAN_EXIT", "0")
    monkeypatch.setattr(bundle_module, "fetch", fixture_sources)
    monkeypatch.setattr(bundle_module, "render_text", lambda bundle: "")

    assert bundle_module.main(refresh_args(root, out, body)) == 1

    assert "disclosure scan input missing or empty; bundle not written" in (
        capsys.readouterr().out
    )
    assert not out.exists()
    assert not out.with_name("content-index.json").exists()
    assert not body.exists()


def test_refresh_failed_scan_preserves_bundle_and_writes_no_pr_body(
    tmp_path, monkeypatch
):
    root = fake_specs_root(tmp_path)
    out = tmp_path / "content-bundle.json"
    body = tmp_path / "content-bundle-pr.md"
    original = b'{"old": true}\n'
    out.write_bytes(original)
    index_path = out.with_name("content-index.json")
    original_index = b'{"old_index": true}\n'
    index_path.write_bytes(original_index)
    monkeypatch.setenv("FAKE_SCAN_EXIT", "1")
    monkeypatch.setattr(bundle_module, "fetch", fixture_sources)

    assert bundle_module.main(refresh_args(root, out, body)) == 1

    assert out.read_bytes() == original
    assert index_path.read_bytes() == original_index
    assert not body.exists()


def test_refresh_missing_scanner_writes_nothing(tmp_path, monkeypatch):
    root = tmp_path / "missing-specs"
    out = tmp_path / "content-bundle.json"
    body = tmp_path / "content-bundle-pr.md"
    monkeypatch.setattr(bundle_module, "fetch", fixture_sources)

    assert bundle_module.main(refresh_args(root, out, body)) == 1

    assert not out.exists()
    assert not out.with_name("content-index.json").exists()
    assert not body.exists()


def test_refresh_second_bundle_lists_removed_ids(tmp_path, monkeypatch):
    root = fake_specs_root(tmp_path)
    out = tmp_path / "content-bundle.json"
    body = tmp_path / "content-bundle-pr.md"
    monkeypatch.setenv("FAKE_SCAN_EXIT", "0")
    monkeypatch.setattr(bundle_module, "fetch", fixture_sources)
    assert bundle_module.main(refresh_args(root, out, body)) == 0
    reduced_index = json.loads(BLOG_INDEX)
    reduced_index["posts"] = [
        post for post in reduced_index["posts"] if post["slug"] != "kept-post"
    ]
    reduced_index["count"] = len(reduced_index["posts"])
    monkeypatch.setattr(
        bundle_module,
        "fetch",
        lambda: fixture_sources(json.dumps(reduced_index)),
    )

    assert bundle_module.main(refresh_args(root, out, body)) == 0

    removed = body.read_text(encoding="utf-8").split("## Removed ids", 1)[1]
    assert "- kept-post" in removed


def test_fetch_reads_only_manifest_case_study_pages(monkeypatch):
    requested = []

    class Response:
        status = 200

        def __init__(self, text):
            self.text = text

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return self.text.encode("utf-8")

    def fake_urlopen(request, timeout):
        url = request.full_url
        requested.append((url, request.get_header("User-agent"), timeout))
        if url.endswith("/llms-full.txt"):
            return Response(LLMS_FULL)
        if url.endswith("/blog-index.json"):
            return Response(BLOG_INDEX)
        if url.endswith("/manifest.json"):
            return Response(MANIFEST)
        if url.endswith("/case-studies/kept-case"):
            return Response(KEPT_CASE_PAGE)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(bundle_module.urllib.request, "urlopen", fake_urlopen)
    fetched = bundle_module.fetch()

    assert fetched["pages"] == {"kept-case": KEPT_CASE_PAGE}
    assert [url for url, _, _ in requested] == [
        "https://caskeycoding.com/llms-full.txt",
        "https://caskeycoding.com/blog-index.json",
        "https://caskeycoding.com/manifest.json",
        "https://caskeycoding.com/case-studies/kept-case",
    ]
    assert all(
        agent == "caskeycoding-public-mcp-bundle/1" and timeout == 20
        for _, agent, timeout in requested
    )
