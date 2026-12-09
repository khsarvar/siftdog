# Siftdog — open-source web search API for AI agents, Tavily-compatible

[![CI](https://github.com/khsarvar/siftdog/actions/workflows/ci.yml/badge.svg)](https://github.com/khsarvar/siftdog/actions/workflows/ci.yml)
[![Tavily client compatibility](https://github.com/khsarvar/siftdog/actions/workflows/compat.yml/badge.svg)](https://github.com/khsarvar/siftdog/actions/workflows/compat.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![PyPI](https://img.shields.io/pypi/v/siftdog.svg)](https://pypi.org/project/siftdog/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

**[Website](https://siftdog.com/) · [Benchmark](https://siftdog.com/benchmark/) · [Blog](https://siftdog.com/blog/) · [Hosted waitlist](https://siftdog.com/hosted/)**

**Siftdog is an open-source web search, extract and crawl API for AI agents and LLM apps that you
run on your own servers, MIT licensed, with a built-in MCP server.** It works with no search API
key through SearXNG, or with your own Brave, Exa, Parallel or Tavily key, falling back from one
to the next. Searches still reach whichever engines or search APIs you configure.

It speaks the [Tavily](https://tavily.com) API: the same `/search`, `/extract`, `/crawl` and
`/map` endpoints with the same request and response shapes, so code written for Tavily
(including the official Python SDK and the LangChain integration) works by changing only the
base URL. That works in both directions, so adopting Siftdog doesn't lock you in.

<!-- mcp-name: io.github.khsarvar/siftdog -->

- **Search** through a [SearXNG](https://github.com/searxng/searxng) metasearch instance with no API key, or through Brave, Exa, Parallel or Tavily with your own key, in a fallback chain
- **Extraction** of clean markdown or text from web pages with [trafilatura](https://github.com/adbar/trafilatura)
- **Ranking**: BM25 relevance blended with the upstream engine's order; `advanced` depth fetches each page and returns its most relevant chunks
- **Answers** (`include_answer`) written by Claude from the retrieved results
- **Crawling and site maps** with depth, breadth, limit and regex path/domain filters
- **MCP server** for Claude Code, Claude Desktop, Cursor and other MCP clients, over HTTP at `/mcp` or stdio with `siftdog mcp`
- **SSRF protection**: private and internal addresses are blocked, including via redirects and DNS rebinding
- **MIT licensed**

## Use it as a drop-in Tavily replacement

Point the official Tavily clients at your Siftdog server with `api_base_url`. The key can be any
string when auth is disabled, or one of your `API_KEYS`.

```python
from tavily import TavilyClient

client = TavilyClient(api_key="your-siftdog-key", api_base_url="http://localhost:8000")
results = client.search("latest python release", search_depth="advanced", max_results=5)
pages = client.extract(urls=["https://en.wikipedia.org/wiki/Okapi_BM25"])
```

LangChain, through [`langchain-tavily`](https://github.com/tavily-ai/langchain-tavily):

```python
from langchain_tavily import TavilySearch

search = TavilySearch(
    max_results=5, tavily_api_key="your-siftdog-key", api_base_url="http://localhost:8000"
)
search.invoke({"query": "what is BM25 ranking"})
```

Tested with `tavily-python` 0.8.5 (search, extract, crawl, map; sync and async) and
`langchain-tavily` 0.2.18 (search, extract). The
[compatibility workflow](.github/workflows/compat.yml) reruns these checks
([`tests/test_tavily_sdk.py`](tests/test_tavily_sdk.py)) every week against the latest client
releases.

**Compatibility policy:** the request and response shapes of the four endpoints stay
Tavily-compatible. Anything Siftdog adds is an optional request field or an extra response field,
which Tavily clients ignore.

## Quick start

### Docker Compose (includes SearXNG)

The full stack, with a SearXNG instance for `/search`, using the published image:

```bash
git clone https://github.com/khsarvar/siftdog && cd siftdog
cp .env.example .env          # optional: set API_KEYS and ANTHROPIC_API_KEY
docker compose up
```

Try a search:

```bash
curl -s localhost:8000/search -H "Content-Type: application/json" \
  -d '{"query": "latest python release", "search_depth": "advanced"}'
```

If you set `API_KEYS`, add `-H "Authorization: Bearer <key>"`. OpenAPI docs are served at
http://localhost:8000/docs.

### Docker image only

```bash
docker run -p 8000:8000 ghcr.io/khsarvar/siftdog
```

`/extract`, `/crawl` and `/map` work on their own. For `/search`, point it at a SearXNG
instance with the JSON format enabled: `-e SEARXNG_URL=http://your-searxng:8080`. Images are
published for `linux/amd64` and `linux/arm64`, tagged `latest` and by version (`0.1.0`, `0.1`).

### pip

```bash
pip install siftdog
SEARXNG_URL=http://your-searxng:8080 siftdog --port 8000
```

Configuration is read from environment variables or a `.env` file (see
[Configuration](#configuration)).

## Use with MCP clients (Claude, Cursor, ...)

Siftdog is also an [MCP](https://modelcontextprotocol.io) server with four read-only tools:
`siftdog_search`, `siftdog_extract`, `siftdog_crawl` and `siftdog_map`.

**Connect to a running Siftdog server** (Streamable HTTP at `/mcp`). With Claude Code:

```bash
claude mcp add --transport http siftdog http://localhost:8000/mcp \
  --header "Authorization: Bearer <key>"      # omit the header if API_KEYS is empty
```

**Or run it locally over stdio** with [uv](https://docs.astral.sh/uv/), no server needed.
`SEARXNG_URL` is only needed for `siftdog_search`:

```bash
claude mcp add siftdog -e SEARXNG_URL=http://your-searxng:8080 -- uvx siftdog mcp
```

Claude Desktop (`claude_desktop_config.json`), Cursor (`.cursor/mcp.json`) and most other clients
take the same command as JSON:

```json
{
  "mcpServers": {
    "siftdog": {
      "command": "uvx",
      "args": ["siftdog", "mcp"],
      "env": { "SEARXNG_URL": "http://your-searxng:8080" }
    }
  }
}
```

API keys work as for the REST API: send `Authorization: Bearer <key>`, or append
`?api_key=<key>` to the URL for clients that can't set headers (URLs can end up in logs, so
prefer the header). The HTTP endpoint only answers requests addressed to `localhost` unless you
list your hostname in `MCP_ALLOWED_HOSTS`.

## Siftdog vs Tavily, Firecrawl and crw

| | Siftdog | [Tavily](https://tavily.com) | [Firecrawl](https://github.com/firecrawl/firecrawl) | [crw](https://github.com/fastcrw/crw) |
|---|---|---|---|---|
| License | MIT | Proprietary (hosted service) | AGPL-3.0 | AGPL-3.0 |
| Self-hosted | Yes | No | Yes | Yes (also a managed API) |
| Tavily-compatible API | Yes | — | No (own API) | No (own API) |
| Search source | SearXNG metasearch | Proprietary | — | SearXNG (bundled) |
| JavaScript rendering | No (static HTML) | — | Yes | Yes (Lightpanda, Chrome fallback) |
| MCP server | Yes (HTTP and stdio) | Yes | Yes | Yes |
| Language | Python | — | TypeScript | Rust |

Measured results: [Siftdog vs Tavily search benchmark](https://siftdog.com/benchmark/)
(reproducible with [`bench/`](bench/)).

**When to pick something else:** if you'd rather not run infrastructure, or you want Tavily's
neural reranking, use hosted Tavily. If you need JavaScript-rendered pages or a scraping
platform with more features, look at Firecrawl or crw. Siftdog is for teams that want a web
search API on their own servers, under a permissive license, with the option to keep or drop
Tavily-compatible clients.

## FAQ

### What is Siftdog?
Siftdog is an open-source web search and extraction API for AI agents that runs on
infrastructure you control. It uses SearXNG for search results, trafilatura for content
extraction and BM25 for relevance ranking, and serves a Tavily-compatible API (`/search`,
`/extract`, `/crawl`, `/map`) plus an MCP server.

### Is Siftdog a drop-in replacement for Tavily?
For the four core endpoints, yes. The request and response fields match Tavily's, and the
official `tavily-python` SDK and `langchain-tavily` work by setting `api_base_url`. The
differences: relevance scores come from BM25 rather than a neural reranker, `instructions`
(crawl/map) and `include_image_descriptions` (search) are accepted but ignored, and Tavily's
`/research` endpoint isn't implemented.

### Do I need a search API key?
No. By default search results come from SearXNG, which queries public search engines. If you
want a licensed index instead, or a fallback when public engines block your IP, add your own
key for Brave, Exa, Parallel or Tavily (see [Search providers](#search-providers)). The other
optional key is `ANTHROPIC_API_KEY`, used when a request sets `include_answer`.

### Does it work with LangChain?
Yes, through the official `langchain-tavily` package. Pass `api_base_url` pointing at your
Siftdog server, as in the example above.

### Does Siftdog have an MCP server?
Yes. The API server exposes MCP over Streamable HTTP at `/mcp`, and `uvx siftdog mcp` runs it
over stdio for local clients such as Claude Desktop and Cursor. See
[Use with MCP clients](#use-with-mcp-clients-claude-cursor-).

### Why does `/search` return 502 "failing engines"?
SearXNG gets its results by querying public search engines (Brave, DuckDuckGo, Google and
others), and those engines rate-limit or CAPTCHA an IP that sends many searches. When every
engine is failing, Siftdog returns `502` with the engines and reasons, for example
`failing engines: brave (Suspended: too many requests), duckduckgo (CAPTCHA)`, rather than an
empty result list your agent would mistake for "nothing found". Engines recover on their own,
from minutes to about a day. If some engines still work, you get their results and the server
logs which engines were down. To reduce blocking, enable more engines in
`docker/searxng/settings.yml` and avoid bursts of identical searches.

### Is it safe to expose Siftdog on a public server?
Set `API_KEYS` (or a [`POLICY_FILE`](#per-key-policy)) so only your clients can call it. `/extract` and `/crawl` fetch caller-supplied
URLs, so Siftdog refuses private, loopback and link-local addresses, checked on every redirect and
at connect time against the exact address used, which also stops DNS rebinding.

### Can I run it without Docker?
Yes: `pip install siftdog`, then run `siftdog` with `SEARXNG_URL` pointing at any SearXNG
instance with the JSON output format enabled. `/extract`, `/crawl` and `/map` work without
SearXNG.

## Local development

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
docker compose up searxng -d    # uncomment its `ports:` in docker-compose.yml first
.venv/bin/siftdog             # http://127.0.0.1:8000, docs at /docs
.venv/bin/pytest                # offline test suite
.venv/bin/ruff check . && .venv/bin/ruff format .
```

## API

All endpoints take JSON `POST` bodies and a `Authorization: Bearer <key>` header (a legacy
`api_key` body field is also accepted). If `API_KEYS` is empty, auth is disabled.

| Endpoint   | Purpose | Key parameters |
|------------|---------|----------------|
| `/search`  | Web search | `query`, `search_depth` (`basic`/`advanced`), `topic` (`general`/`news`), `time_range`, `max_results`, `chunks_per_source`, `include_answer`, `include_raw_content`, `include_images`, `include_domains`, `exclude_domains` |
| `/extract` | Clean content from up to 20 URLs | `urls`, `extract_depth`, `format` (`markdown`/`text`), `include_images` |
| `/crawl`   | Crawl a site and return page content | `url`, `max_depth`, `max_breadth`, `limit`, `select_paths`, `exclude_paths`, `select_domains`, `exclude_domains`, `allow_external`, `format` |
| `/map`     | List a site's URLs without content | same traversal parameters as `/crawl` |

Differences from hosted Tavily: `instructions` (crawl/map) and `include_image_descriptions` are
accepted but ignored; relevance scores come from BM25, not a neural reranker.

## Search providers

`SEARCH_PROVIDERS` lists the search backends in the order to try them. If one fails (bad key,
quota, blocked IP) or finds nothing, the next one answers; if all fail, `/search` returns `502`
naming each backend and why. Ranking, `advanced` chunk selection, domain filtering and answers
work the same on every backend.

| Name | Key | Notes |
|---|---|---|
| `searxng` (default) | none | Uses `SEARXNG_URL`. Public engines may rate-limit or CAPTCHA your IP. |
| `brave` | `BRAVE_API_KEY` | Brave's own index. Domains restricted with `site:`. |
| `exa` | `EXA_API_KEY` | Exa's own index; native domain, news and date filters. |
| `parallel` | `PARALLEL_API_KEY` | Parallel's own index; native domain and date filters. |
| `tavily` | `TAVILY_API_KEY` | Hosted Tavily, e.g. as a fallback while you migrate. |

```bash
SEARCH_PROVIDERS=brave,searxng   # Brave first, SearXNG if Brave fails
BRAVE_API_KEY=...
```

The server refuses to start if a listed backend has no key. Image search (`include_images`)
uses SearXNG or Tavily; the other backends return no images. Keys and queries are never logged.

## Per-key policy

Set `POLICY_FILE` to a TOML file to give each API key its own rules. A key can be limited to
certain domains and endpoints, refused `include_answer`, capped on crawl size, and rate limited.
See [`policy.example.toml`](policy.example.toml):

```toml
[default]                          # API_KEYS keys, and everyone when auth is off
blocked_domains = ["internal.example.com"]

[keys.docs-agent]
key = "replace-with-a-long-random-key"   # or key_sha256
allowed_domains = ["docs.python.org", "github.com"]
endpoints = ["search", "extract"]
requests_per_minute = 30
daily_requests = 2000
```

- **Domains** apply everywhere: search results, every page fetched (including each redirect
  hop), and links followed by `/crawl` and `/map`. `include_domains` is narrowed to the allowed
  domains; blocked domains are added to `exclude_domains`. Domains match their subdomains.
- **Refusals** are `403` (endpoint, domain or `include_answer` not allowed), `429` with
  `Retry-After` (rate limit), and `/extract` lists blocked URLs in `failed_results`. MCP tool
  calls get the same rules for the key that opened the connection; `siftdog mcp` over stdio
  uses `[default]`.
- Errors name the key (`docs-agent`), never the key itself. Rate limits are counted in memory
  per server process and reset on restart.
- An invalid policy file stops the server at startup.

With Docker, mount the file and set the variable, e.g. `-v ./policy.toml:/policy.toml:ro -e
POLICY_FILE=/policy.toml`.

## Audit log

Set `AUDIT_LOG` to a file path (or `-` for stdout, `stderr`) to record every search, extract,
crawl and map, from REST and MCP, as one JSON line:

```json
{"time": "2026-12-09T14:02:11.408Z", "event": "extract", "key": "docs-agent",
 "urls": ["https://docs.python.org/3/whatsnew/3.14.html", "https://internal.example.com/"],
 "results": ["https://docs.python.org/3/whatsnew/3.14.html"],
 "failed": [{"url": "https://internal.example.com/", "error": "blocked by this key's domain policy"}],
 "fetches": [{"url": "https://docs.python.org/3/whatsnew/3.14.html", "outcome": "ok"}],
 "outcome": "ok", "status": 200, "duration_ms": 412}
```

- `key` is the key's name from the [policy file](#per-key-policy) (`api-key-1`, ... for
  `API_KEYS`, `anonymous` with auth off), never the key itself.
- `fetches` lists every page the server requested for the call, with `final_url` after
  redirects and `outcome` `ok`, `blocked` or `error`.
- Search records include the query and the effective `include_domains` / `exclude_domains`;
  set `AUDIT_LOG_QUERIES=false` to leave query text out.
- Refused requests are recorded too: `outcome: "refused"` with the status (`401`, `403`,
  `429`) and reason. Requests with a missing or invalid key are logged with `key: null`.
- The file is reopened for each record, so logrotate works without restarting. A failed write
  is reported in the server log and doesn't fail the request.
- `siftdog mcp` (stdio) writes `-` to stderr, since stdout carries the MCP protocol.

The application log stays free of queries and keys; only the audit log has them.

## Hidden-content cleaning

Hidden text is a common way to slip instructions to an agent (indirect prompt injection): a
person reading the page never sees it, but a model reading the extracted text does. Siftdog
removes it before page text reaches the caller, for search (`advanced` and raw content),
`/extract`, `/crawl` and the MCP tools. On by default; `SANITIZE_CONTENT=false` turns it off.

- **Hidden elements** are dropped before extraction: the `hidden` attribute,
  `aria-hidden="true"`, `<template>`, and inline styles such as `display:none`,
  `visibility:hidden`, `opacity:0`, a zero font size or large negative offsets.
- **Invisible characters** are deleted from page text, titles and search snippets:
  zero-width characters, bidi controls, and Unicode tag characters that can spell out text
  invisibly.
- **Instruction-like phrases** in visible text ("ignore previous instructions", fake
  `<system>` tags, ...) are counted but never removed, since pages about prompt injection
  contain them legitimately.

With the [audit log](#audit-log) on, records include a `sanitized` list per page, e.g.
`{"url": "...", "hidden_elements": 2, "suspicious_phrases": 1}`. Hidden text is normal on most
sites (menus, dialogs); `suspicious_phrases` is the signal worth alerting on.

Limits: styles from stylesheets (`class="hidden"`), text coloured like its background and
content changed by JavaScript aren't detected. This narrows the attack surface; agents should
still treat fetched text as untrusted data, not instructions.

## Configuration

Environment variables (see `.env.example`): `API_KEYS`, `POLICY_FILE`, `AUDIT_LOG`,
`AUDIT_LOG_QUERIES`, `SEARCH_PROVIDERS`, `SEARXNG_URL`, `BRAVE_API_KEY`, `EXA_API_KEY`,
`PARALLEL_API_KEY`, `TAVILY_API_KEY`, `SANITIZE_CONTENT`, `ANSWER_ENABLED`,
`ANSWER_MODEL`, `ANSWER_EFFORT`, `FETCH_TIMEOUT`, `FETCH_CONCURRENCY`, `FETCH_MAX_BYTES`,
`ALLOW_PRIVATE_NETWORKS`, `CRAWL_MAX_LIMIT`, `MCP_ALLOWED_HOSTS`.

`MCP_ALLOWED_HOSTS` lists the hostnames the `/mcp` endpoint answers besides `localhost`, for
example `search.example.com,search.example.com:*`. Requests addressed to any other host get
`421`, which protects a local server from DNS-rebinding attacks by web pages.

**Security:** `/extract` and `/crawl` make the server fetch caller-supplied URLs. Requests to
private, loopback and link-local addresses are blocked (including via redirects) unless
`ALLOW_PRIVATE_NETWORKS=true`. The check runs at connect time against the exact address being
connected to, so DNS rebinding can't get around it. Fetches of user URLs ignore
`HTTP(S)_PROXY`, since a proxy would hide the destination address. As defense in depth for
hostile multi-tenant deployments, also restrict egress at the network level.

## License

Siftdog is released under the [MIT License](LICENSE). The "Siftdog" name is covered
separately by the [trademark policy](TRADEMARKS.md): use the code freely, but forks and hosted
services need a different name. Tavily is a trademark of its owner; Siftdog is an independent
project, not affiliated with or endorsed by Tavily.
