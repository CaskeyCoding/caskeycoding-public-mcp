# Caskey Coding Public MCP (`com.caskeycoding/public-mcp`)

[![mcptry](https://mcptry.com/badge/com.caskeycoding/public-mcp)](https://mcptry.com/servers/com.caskeycoding/public-mcp) [![Glama MCP](https://glama.ai/mcp/servers/CaskeyCoding/caskeycoding-public-mcp/badges/score.svg)](https://glama.ai/mcp/servers/CaskeyCoding/caskeycoding-public-mcp) [![Listed in ToolIndex](https://toolindex.org/badges/caskeycoding-public-mcp.svg)](https://toolindex.org/tools/caskeycoding-public-mcp/) [![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-caskeycoding-caskeycoding-public-mcp-898843fd/badge.svg)](https://www.tensorblock.co/mcp/servers/github-caskeycoding-caskeycoding-public-mcp-898843fd)

Public Streamable HTTP Model Context Protocol (MCP) server for Eric Caskey's
published engineering posts, case studies, methodologies, dataset definitions,
textbook math calculators, and contact tools from
[caskeycoding.com](https://caskeycoding.com/mcp).

- **Live endpoint:** `https://mcp.caskeycoding.com/mcp` (Streamable HTTP, no API key or account required)
- **Website & docs:** [caskeycoding.com/mcp](https://caskeycoding.com/mcp)
- **Live status & score:** [mcptry.com/servers/com.caskeycoding/public-mcp](https://mcptry.com/servers/com.caskeycoding/public-mcp)
- **Official MCP Registry name:** `com.caskeycoding/public-mcp`

## Quickstart

### Claude Code / Claude Desktop

Add the remote MCP server via Claude Code CLI:

```bash
claude mcp add --transport http caskeycoding https://mcp.caskeycoding.com/mcp
```

Or in a JSON MCP configuration (`claude_desktop_config.json` / `.mcp.json`):

```json
{
  "mcpServers": {
    "caskeycoding": {
      "type": "http",
      "url": "https://mcp.caskeycoding.com/mcp"
    }
  }
}
```

### Cursor

Add to `.cursor/mcp.json` (or `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "caskeycoding": {
      "url": "https://mcp.caskeycoding.com/mcp"
    }
  }
}
```

### VS Code

Add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "caskeycoding": {
      "type": "http",
      "url": "https://mcp.caskeycoding.com/mcp"
    }
  }
}
```

If this server is useful in your agent workflow, star [CaskeyCoding/caskeycoding-public-mcp](https://github.com/CaskeyCoding/caskeycoding-public-mcp) on GitHub to bookmark updates.

## Tools (28 released)

### Published content & documentation (5 tools)

| Tool | Description |
| --- | --- |
| `list_public_artifacts` | List every published post, case study, and public interactive lab plus selected owner guides; filter by `kind` or sort newest first with `sort="published_desc"`. |
| `search_public_content` | Ranked search across published posts, case studies, public interactive labs, and owner guides with canonical links and prose excerpts. |
| `get_public_content` | Read bounded sections (or a single section via `section_id`) of a published post, case study, public interactive lab, or owner guide. |
| `get_dataset_info` | Read owner-authored dataset definitions and field schemas (`metadata_only_held`; held provider values are unavailable). |
| `get_methodology` | Read an owner-authored educational methodology with canonical link and structured sections. |

### Public catalog, labs, and engineering evidence (14 tools)

| Tool | Description |
| --- | --- |
| `list_art_collections` | List public art series with active and withdrawn work counts. |
| `get_artwork_provenance` | Read canonical public provenance for one artwork ID. |
| `list_blueprints` | List curated architecture excerpts from public MIT-licensed repositories. |
| `get_blueprint` | Read one curated public architecture blueprint. |
| `get_public_changes` | Compare retained public catalog snapshots with filterable, cursor-bound deltas. |
| `lint_test_diff_axioms` | Run deterministic static checks over a caller-supplied test diff without executing it. |
| `check_proof_pair` | Check caller-declared positive and negative proof-pair completeness flags. |
| `find_public_evidence` | Find bounded supporting passages in the pinned public corpus. |
| `verify_citation` | Verify an exact or whitespace-normalized quote against one canonical public artifact. |
| `list_lab_recipes` | List curated recipes for public interactive labs. |
| `get_lab_recipe` | Read curated recipes for one public lab. |
| `inspect_lab_fault_matrix` | Inspect static, source-reviewed fault expectations for a public lab. |
| `search_public_labs` | Search public interactive lab metadata from the pinned public manifest. |
| `get_public_lab` | Look up one public lab by exact normalized title. |

### Textbook math & deterministic calculators (7 tools)

| Tool | Description |
| --- | --- |
| `list_equations` | List the five allowlisted standard textbook formulas (`black-scholes`, `implied-vol-rootfind`, `gbm-monte-carlo`, `bootstrap-ci`, `shannon-entropy`). |
| `get_equation` | Retrieve LaTeX, variables with units, assumptions, textbook reference, and worked example for an allowlisted equation. |
| `calculate_option_greeks` | Deterministic Black-Scholes-Merton option value and Greeks (delta, gamma, vega, theta, rho). |
| `calculate_implied_volatility` | Bracketed bisection Black-Scholes-Merton implied volatility solver. |
| `simulate_drawdowns` | Seeded geometric Brownian motion (GBM) max-drawdown distribution simulation. |
| `calculate_bootstrap_ci` | Seeded nonparametric percentile bootstrap confidence interval for mean or median. |
| `calculate_shannon_entropy` | Shannon entropy, normalized entropy, perplexity, KL from uniform, and optional reference divergence (with link-back to `https://caskeycoding.com/lab/entropy`). |

### Contact tools (2 tools)

| Tool | Description |
| --- | --- |
| `get_contact_info` | Canonical contact pages (`caskeycoding.com/contact`, `ericcaskey.com/contact`), verified public profiles, welcomed topics, and confirmation guidance. |
| `send_contact_message` | Bounded first-party message forwarding via `caskeycoding.com/contact` (`2/day/IP`, `15/day` global UTC quotas; strict input validation and zero PII telemetry). |

## Directory Listings

- **mcptry:** [mcptry.com/servers/com.caskeycoding/public-mcp](https://mcptry.com/servers/com.caskeycoding/public-mcp) (live uptime and scoring checks)
- **Glama server directory:** [glama.ai/mcp/servers/CaskeyCoding/caskeycoding-public-mcp](https://glama.ai/mcp/servers/CaskeyCoding/caskeycoding-public-mcp) (browse the 28 tools, check the score, and test online with Glama's MCP Inspector)
- **Glama connector listing:** [glama.ai/mcp/connectors/com.caskeycoding/public-mcp](https://glama.ai/mcp/connectors/com.caskeycoding/public-mcp) (hosted remote Streamable-HTTP connector listing)
- **ToolIndex:** [toolindex.org/tools/caskeycoding-public-mcp/](https://toolindex.org/tools/caskeycoding-public-mcp/) (reviewed MCP tool listing and client setup guide)
- **TensorBlock MCP Index:** [tensorblock.co/mcp/servers/github-caskeycoding-caskeycoding-public-mcp-898843fd](https://www.tensorblock.co/mcp/servers/github-caskeycoding-caskeycoding-public-mcp-898843fd) (indexed server profile, metadata, and install configuration)

## Running tests locally

Requires Python 3.12:

```bash
pip install -r requirements.txt
python -m pytest public_mcp/tests -q
python -m ruff check public_mcp
python -m ruff format --check public_mcp
```

## License

Source code and tests in this repository are licensed under the MIT License
(see `LICENSE`). Published essays, blog posts, case studies, and owner-authored
prose snapshots packaged under `public_mcp/data/` remain Copyright (c) Eric
Caskey, All Rights Reserved (see `NOTICE` and `public_mcp/data/LICENSE`), with
canonical publications at `https://caskeycoding.com`.
