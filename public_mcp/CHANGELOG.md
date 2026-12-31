# Public MCP changelog

## 1.5.0 (2026-12-28)

- Promoted 14 read-only catalog tools across art provenance, public architecture blueprints, retained catalog changes, test-diff and proof-pair checks, passage evidence and citation verification, lab recipes and fault matrices, and public lab discovery, bringing the released surface to 28 MCP tools and 27 read-only REST/OpenAPI tools.
- Integrated 30 public interactive labs into `list_public_artifacts`, `search_public_content`, and `get_public_content` with additive `CatalogKind` contracts and `lab-<lab_id>` IDs while preserving article-only filters, cursor integrity, and held-content exclusions. `send_contact_message` remains MCP-only and is excluded from the REST bridge.
- Refreshed art provenance to 12 active works in five collections and expanded retained public changes to a 150-entry December 28 snapshot with four verified historical baselines.
- Refreshed the published Signal Atlas bundle to `as_of` 2026-12-22 with 129 series and 10 held IDs omitted, moved the failure boundary to 2027-01-18, and selected a new unheld readback pair; the three Atlas tools remain unreleased.
- Updated source-clearance documentation, privacy copy, usage telemetry enums, server metadata, generated catalog/reference artifacts, and the public mirror surface for the 1.5.0 release.

## 1.4.1 (2026-12-21)

- Fast-pathed JSON-RPC `ping` and `notifications/initialized` in `public_mcp/handler.py` directly after HTTP enabled/host/origin/path/body-size/POST, header, and JSON-RPC 2.0 envelope validation, avoiding DynamoDB rate-limit roundtrips, ASGI/Mangum lifecycle setup, and content-bundle loading while preserving `cache-control: no-store` and exact MCP response shapes.
- Deferred `Corpus.load()` inside `PublicServer` (`public_mcp/server.py` + `public_mcp/handler.py`) until the first content/search tool invocation so cold-start `initialize`, `ping`, `notifications/initialized`, `tools/list`, education, and contact calls avoid parsing `content-bundle.json` and `content-index.json`.
- Cached the boto3 DynamoDB client in `public_mcp/limiter.py` across warm Lambda invocations.
- Added `"repository"` metadata (`https://github.com/CaskeyCoding/caskeycoding-public-mcp`) to `public_mcp/server.json`, added an allowlist-based sanitized mirror exporter at `public_mcp/scripts/export_public_mirror.py`, made the monorepo lockstep test in `test_usage_report.py` skip cleanly when `src/handlers/ops_kpi_rollup.py` is absent in the standalone mirror, and bumped the package/manifest/catalog version to `1.4.1` (retaining `1.4.0` in `ALLOWED_VERSIONS`).

## 1.4.0 (2026-12-21)

- Added `public_mcp/contact.py` with two live contact tools (`get_contact_info` and `send_contact_message`), bringing the released tool surface to 14 tools.
- `get_contact_info` (`readOnlyHint=true`, `idempotentHint=true`, `openWorldHint=false`) returns deterministic canonical contact pages (`https://caskeycoding.com/contact`, `https://ericcaskey.com/contact`), verified `Person.sameAs` profiles (LinkedIn, GitHub, Claude), welcomed topics, and human-confirmation / quota guidance for `send_contact_message`.
- `send_contact_message` (`readOnlyHint=false`, `destructiveHint=false`, `idempotentHint=false`, `openWorldHint=true`) validates sender name/email/message/topic strictly (rejecting control characters, reserved/test/disposable email domains, and `> 3` URLs before quota is consumed), enforces dedicated UTC daily DynamoDB quotas (`2/day/IP`, `15/day global`) via `limiter.admit_contact`, blocks internal canary invocations and kill-switch disables, locks outbound HTTPS `POST` requests to an explicit first-party host allowlist without unsafe redirects, and keeps `public_mcp.metrics` 100% PII-free.
- Bound incoming `requestContext.http.sourceIp` into a transient per-invocation `ContextVar` in `handler.py` (reset in `finally:`, never logged or persisted), packaged `contact.py` in `build.RUNTIME_FILES`, added both tools and version `1.4.0` to `usage_report.py` and `ops_kpi_rollup.py`, and bumped `server.json` and generated catalog/reference files to `1.4.0`.

## 1.3.0 (2026-12-19)

- Refreshed the content bundle to 87 published posts and 13 case studies (100 bundled artifacts, 106 total with the six owner guides), adding `spec-driven-folder-structure-the-work-side` and `spec-driven-folder-structure-keeping-it-trustworthy` and resetting the 30-day freshness window.
- Promoted all seven standard-math educational tools from `education.py` into live `REGISTRY` (`list_equations`, `get_equation`, `calculate_option_greeks`, `simulate_drawdowns`, `calculate_implied_volatility`, `calculate_bootstrap_ci`, and `calculate_shannon_entropy`), bringing the released tool surface to 12 tools.
- Added interactive Entropy Explorer link-back (`https://caskeycoding.com/lab/entropy`) to `calculate_shannon_entropy` and `get_equation(equation_id="shannon-entropy")` citations.
- Packaged `education.py` in `build.RUNTIME_FILES`, added all seven educational tools and version `1.3.0` to `usage_report.py`, updated server instructions and `server.json` to `1.3.0`, and kept Signal Atlas tools unreleased.

## 1.2.0 (2026-12-18)

- Added MCP server discovery metadata (`title`, `description`, `instructions`, `websiteUrl`, and HTTPS `icons`), human-readable tool titles, `idempotentHint: true` annotations, and descriptions for every tool input parameter.
- Improved `get_dataset_info` and `get_methodology` descriptions with `caskeycoding.com` context and ID discovery guidance.
- Added additive output fields: `published_at` and `author` on `ArtifactRow`/`SearchRow`, `id`/`title`/`description`/`url` on `DatasetInfoData`, `description` on `ContentData`/`MethodologyData`, and optional `pagination.total_count`.
- Added optional `sort: "default" | "published_desc"` on `list_public_artifacts` (keeping default catalog order unchanged) and optional `section_id` filtering on `get_public_content`.
- Added lightweight suffix stemming in search tokenization, deferred excerpt generation until after pagination, upgraded excerpts to word-boundary prose-first snippets clamped to 320 characters, absolutized root-relative Markdown links and trimmed section whitespace in the content bundle, and added `Retry-After: 60` on HTTP `429` responses.

## 1.1.1 (2026-12-14)

- The content bundle's search index is prebuilt at bundle build time and bound to the bundle by SHA-256; the first request no longer tokenizes the corpus. Results and ranking are unchanged.

## 1.1.0 (2026-12-13)

- Corpus is every published post and case study from the site's published output, in a versioned bundle.
- Ranked search.
- Results turn stale 30 days after the bundle snapshot.
- Resources and prompts capabilities no longer advertised.
- Content ids up to 120 characters.

## 1.0.0 (2026-10-19)

- Initial five owner-content tools. Provider-backed tools remain held.
