# Siftdog — self-hosted web search and fetch for AI agents

[![CI](https://github.com/siftdog/siftdog/actions/workflows/ci.yml/badge.svg)](https://github.com/siftdog/siftdog/actions/workflows/ci.yml)
[![Tavily client compatibility](https://github.com/siftdog/siftdog/actions/workflows/compat.yml/badge.svg)](https://github.com/siftdog/siftdog/actions/workflows/compat.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![PyPI](https://img.shields.io/pypi/v/siftdog.svg)](https://pypi.org/project/siftdog/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

**[Website](https://siftdog.com/) · [Benchmark](https://siftdog.com/benchmark/) · [Blog](https://siftdog.com/blog/)**

**Siftdog is a self-hosted web search and fetch server for AI agents, with per-agent rules and
an audit log of every page.**

Your agents call Siftdog instead of the open web. Each agent's key carries its own policy:
which domains it may search, open and crawl (checked on every result, redirect and crawled
link), which endpoints it may call, and how often. The policy lives on the server, so a
prompt-injected agent can't loosen it. Every search, extract, crawl and map, refused or not, is
written as one JSON line to an audit log on your machine, listing the pages fetched and a
SHA-256 of the text returned for each. Page text has hidden elements and invisible characters
removed, and instruction-like phrases flagged, before the model reads it. MIT licensed, with a
built-in MCP server.

Already on Tavily? Point the official SDK at Siftdog's URL: the API is Tavily-compatible.
Search results come from SearXNG with no API key, or from your own Brave, Exa, Parallel or
Tavily key, falling back from one to the next.

<!-- mcp-name: io.github.siftdog/siftdog -->

- **Per-key policy**: allowed and blocked domains (enforced on every result, fetch, redirect and crawled link), allowed endpoints, `include_answer` on or off, crawl size caps, per-minute and daily rate limits. [More](#per-key-policy)
- **Audit log**, on by default: one JSON line per search, extract, crawl and map, from REST and MCP, with the key's name, every page fetched, a SHA-256 of the text returned for each page, and refusals. [More](#audit-log)
- **Hidden-content cleaning**: drops hidden elements and invisible Unicode from page text, and flags instruction-like phrases. [More](#hidden-content-cleaning)
- **Five search providers**: SearXNG (no key), Brave, Exa, Parallel or Tavily, in a fallback chain. [More](#search-providers)
- **Extraction** of clean markdown or text with [trafilatura](https://github.com/adbar/trafilatura); **ranking** with BM25 blended with the engine's order; `advanced` depth returns each page's most relevant chunks
- **Crawling and site maps** with depth, breadth, limit and path/domain filters
- **Answers** (`include_answer`) written by Claude from the retrieved results, optional
- **MCP server** for Claude Code, Claude Desktop, Cursor and other clients, over HTTP at `/mcp` or stdio with `siftdog mcp`; the same policies apply
- **SSRF protection**: private and internal addresses are blocked, including via redirects and DNS rebinding
- **Tavily-compatible API**, so moving from hosted Tavily, or back, is a base-URL change

## Quick start

### Docker Compose (includes SearXNG)

One file runs Siftdog and SearXNG. In an empty folder:

```bash
curl -fsSLO https://github.com/siftdog/siftdog/releases/latest/download/compose.yml
docker compose up -d --wait
docker compose logs api       # the API key it made, and requests to try with it
```

On its first start Siftdog makes an API key, keeps it in a Docker volume, and prints it with a
search request and a `claude mcp add` command that already carry it. It also checks that
SearXNG can search from your IP, and logs how to fix it if not. It never serves without a key.

Try a search, then ask for the address where cloud servers hand out their credentials, and read
the audit record of both:

```bash
KEY=$(docker compose exec -T api siftdog key)
curl -s localhost:8000/search -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"query": "latest python release", "search_depth": "advanced"}'
curl -s localhost:8000/extract -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"urls": ["http://169.254.169.254/latest/meta-data/"]}'    # refused: not a public address
docker compose logs api | grep '"event"'   # one JSON line per request: key, query, pages, outcome
```

A prompt-injected agent would ask for that second address. Siftdog refuses private, loopback
and link-local addresses, on every redirect too, and the audit log records the refusal.

The key's rules are in the `POLICY` block of `compose.yml` (60 requests a minute to start
with): edit them and run `docker compose up -d` to apply them. Your own keys and search API
keys go in a `.env` file next to `compose.yml`; [`.env.example`](.env.example) lists every
setting. OpenAPI docs are served at http://localhost:8000/docs.

From a clone of this repository, `docker compose up` runs the same services with the policy in
[`docker/policy.toml`](docker/policy.toml) (apply edits with `docker compose restart api`), and
`docker compose up --build` builds the image from the checkout.

### Docker image only

```bash
docker run --name siftdog -p 8000:8000 -v siftdog-data:/data ghcr.io/siftdog/siftdog
```

On its first start it makes an API key and prints it; `docker exec siftdog siftdog key` prints
it again, and the volume keeps it for the next container. To use your own key instead, add
`-e API_KEYS=<key>` (`openssl rand -hex 32` makes one). `/extract`, `/crawl` and `/map` work on
their own. For `/search`, either point it at a SearXNG
instance with the JSON format enabled (`-e SEARXNG_URL=http://your-searxng:8080`) or use a
search API key (`-e SEARCH_PROVIDERS=brave -e BRAVE_API_KEY=...`). Images are published for
`linux/amd64` and `linux/arm64`, tagged `latest` and by version (`0.6.0`, `0.6`).

### pip

```bash
pip install siftdog
SEARXNG_URL=http://your-searxng:8080 siftdog --port 8000
```

This listens on `127.0.0.1`, so keys are optional. To serve other machines
(`--host 0.0.0.0`), set `API_KEYS`, or set `KEY_FILE` to a path to have Siftdog make a key
there: without a key the server refuses to listen beyond localhost. Configuration is read from environment variables or a `.env` file (see
[Configuration](#configuration)).

## Give each agent its own rules

A policy file gives each agent its own key and limits, and the audit log records what it did:

```toml
# policy.toml  (POLICY_FILE=policy.toml)
[default]
blocked_domains = ["internal.example.com"]

[keys.docs-agent]
key = "replace-with-a-long-random-key"
allowed_domains = ["docs.python.org", "github.com"]
endpoints = ["search", "extract"]
requests_per_minute = 30
```

The audit log is on by default, one JSON line per request on stdout
(`AUDIT_LOG=/var/log/siftdog/audit.jsonl` writes a file instead):

```json
{"time": "2026-12-09T14:02:11.408Z", "event": "extract", "key": "docs-agent",
 "urls": ["https://docs.python.org/3/whatsnew/3.14.html", "https://internal.example.com/"],
 "results": [{"url": "https://docs.python.org/3/whatsnew/3.14.html",
              "sha256": "107112e591f84d4e8757707dd4c11691527cbf969efef0e1f02b0e2f8fbed14e"}],
 "failed": [{"url": "https://internal.example.com/", "error": "blocked by this key's domain policy"}],
 "outcome": "ok", "status": 200, "duration_ms": 412}
```

`docs-agent` can search and read only those two sites, at most 30 times a minute; a request
outside that gets `403` or `429`, and is logged too. See [Per-key policy](#per-key-policy) and
[Audit log](#audit-log).

## Use with MCP clients (Claude, Cursor, ...)

Siftdog is also an [MCP](https://modelcontextprotocol.io) server with four read-only tools:
`siftdog_search`, `siftdog_extract`, `siftdog_crawl` and `siftdog_map`.

**Connect to a running Siftdog server** (Streamable HTTP at `/mcp`). With Claude Code:

```bash
claude mcp add --transport http siftdog http://localhost:8000/mcp \
  --header "Authorization: Bearer <key>"      # omit it for a local siftdog without API_KEYS
```

Tool calls get the policy of the key that opened the connection, and appear in the audit log.

**Or run it locally over stdio** with [uv](https://docs.astral.sh/uv/), no server needed.
`SEARXNG_URL` (or a search API key) is only needed for `siftdog_search`:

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
`?api_key=<key>` to the URL for clients that can't set headers (Siftdog leaves query strings out
of its own log, but a proxy in front may log full URLs, so prefer the header). The HTTP endpoint
only answers requests addressed to `localhost` unless you list your hostname in
`MCP_ALLOWED_HOSTS`. Over stdio, the `[default]` policy applies.

## Migrate from Tavily

Point the official Tavily clients at your Siftdog server with `api_base_url`, and use one of
your Siftdog keys as the API key (a local `siftdog` without keys accepts any string).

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

To keep Tavily's index while you move, set `SEARCH_PROVIDERS=tavily` (or `tavily,searxng`) with
your `TAVILY_API_KEY`: your agents get Siftdog's policies and audit log, and results still come
from Tavily.

Tested with `tavily-python` 0.8.5 (search, extract, crawl, map; sync and async) and
`langchain-tavily` 0.2.18 (search, extract). The
[compatibility workflow](.github/workflows/compat.yml) reruns these checks
([`tests/test_tavily_sdk.py`](tests/test_tavily_sdk.py)) every week against the latest client
releases.

**Compatibility policy:** the request and response shapes of the four endpoints stay
Tavily-compatible. Anything Siftdog adds is an optional request field or an extra response field,
which Tavily clients ignore.

## How Siftdog compares

Siftdog isn't a search index. Hosted search APIs such as Tavily, Exa, Parallel and Brave run
their own indexes and serve them from their servers; Siftdog runs on yours and can use any of
them as its search backend, or SearXNG with no key. What it adds is the part you control: which
agent may reach what, a record of what each one fetched, and page text with hidden content
removed.

Other self-hosted tools that fetch pages for agents:

| | Siftdog | [Firecrawl](https://github.com/firecrawl/firecrawl) | [crw](https://github.com/fastcrw/crw) |
|---|---|---|---|
| License | MIT | AGPL-3.0 | AGPL-3.0 |
| Self-hosted | Yes | Yes | Yes (also a managed API) |
| Search source | SearXNG, or your Brave, Exa, Parallel or Tavily key | SearXNG if configured, else DuckDuckGo | SearXNG (bundled) |
| Tavily-compatible API | Yes | No (own API) | No (Firecrawl-compatible) |
| JavaScript rendering | No (static HTML) | Yes | Yes (Lightpanda, Chrome fallback) |
| MCP server | Yes (HTTP and stdio) | Yes | Yes |
| Language | Python | TypeScript | Rust |

Measured results: [Siftdog vs Tavily search benchmark](https://siftdog.com/benchmark/)
(reproducible with [`bench/`](bench/)).

**When to pick something else:** if you'd rather not run infrastructure, call a hosted search
API directly. If you need JavaScript-rendered pages or a scraping platform with more features,
look at Firecrawl or crw. Siftdog is for teams that want their agents' web search and fetch on
their own servers, under their own rules and logs, without being tied to one search provider.

### Where else you could put these controls

The rules and the record have to live where the agent can't change them. The usual places, and
where each one stops:

- **A model provider's web tools** (Anthropic web fetch, OpenAI web search): you pass allowed
  domains with each request, and they cover that provider's tool only. The fetch runs on the
  provider's side; Anthropic's web fetch isn't HIPAA-eligible.
- **A hosted search API's filters** (such as Tavily's `include_domains`): the agent sends them
  with each request, so they hold only if every agent sends them every time.
- **Hosted governance** (Nimble Web Governance, launched December 2026): per-key rules on the
  vendor's side that no team can widen, on Enterprise plans. Its audit log records rule changes.
- **An AI gateway** (LiteLLM's `/search`): routes searches across many providers and limits
  which search tools each key or team may call; domain filters are set per request.
- **An egress proxy** (Anthropic's sandbox-runtime, iron-proxy, Permit): allows or blocks hosts
  for each workload. Without TLS interception it matches HTTPS by domain, so it sees hostnames,
  not the text a model reads. Some, such as Pipelock, also scan the traffic they mediate for
  exfiltration and prompt injection.

Siftdog is the agent's web tool itself, run on your servers: it checks each key's rules on every
result, redirect and crawled link, and records what each agent searched, opened, was refused and
was given. It also works alongside an egress proxy, as the next section shows.

### Pair it with a locked-down sandbox

Turn off your agent's internet and keep its web search: let the sandbox the agent runs in reach
only Siftdog, and let Siftdog reach the web. The agent can still search and read pages, under its
key's rules and on the record, but every page it opens goes through Siftdog.

With Docker Compose, put the agent on an internal network that Siftdog also joins:

```yaml
# docker-compose.override.yml, next to Siftdog's docker-compose.yml
services:
  api:
    networks: [default, agents]
    environment:
      MCP_ALLOWED_HOSTS: api,api:*       # agents use http://api:8000/mcp
  agent:
    image: your-agent-image
    networks: [agents]                  # reaches Siftdog and nothing else
    environment:
      SIFTDOG_URL: http://api:8000
networks:
  agents:
    internal: true                      # no route out of this network
```

For a sandboxed process instead of a container, the same idea is a domain allowlist that names
Siftdog's host instead of the open web (in sandbox-runtime, `network.allowedDomains`). Two things
still leave the sandbox: calls to a hosted model, if the agent makes them from inside (give it a
route to that API too, or to an LLM gateway on the same network), and search queries, which
Siftdog sends to your search provider and records in the audit log.

## FAQ

### What is Siftdog?
A self-hosted web search and fetch server for AI agents, with per-agent rules and an audit log
of every page. Agents get web search, page extraction, crawling and site maps behind API keys
you issue. Each key has its own policy (domains, endpoints, rate limits), every operation goes
to the audit log, and hidden text is removed from fetched pages. Search comes from SearXNG or
your own Brave, Exa, Parallel or Tavily key. It serves a Tavily-compatible REST API and an MCP
server.

### How is it different from Tavily, Exa or Parallel?
Those are hosted search APIs with their own indexes. Siftdog runs on your servers and uses one
of them, or SearXNG, as its search backend. Your agents talk to Siftdog with keys you issue, so
the domain rules, rate limits and audit log are yours, and you can change or combine search
providers without touching agent code.

### Does it stop prompt injection?
It removes one common carrier: text hidden from human readers (hidden elements, zero-size or
off-screen text, invisible Unicode) that a model would still read. Instruction-like phrases in
visible text are flagged in the audit log, not removed. Stylesheet-hidden text and JavaScript
changes aren't detected, so treat fetched text as untrusted data. See
[Hidden-content cleaning](#hidden-content-cleaning).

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
from minutes to about a day. Siftdog checks this when it starts: its log has a
`search check:` line naming the engines that answered or failed. To avoid it, add a search API
key after SearXNG (`SEARCH_PROVIDERS=searxng,brave`) so searches fall back when engines are
blocked, or enable more engines in SearXNG's settings (the `searxng-settings` block of
`compose.yml`, or `docker/searxng/settings.yml` in a clone).

### Is it safe to expose Siftdog on a public server?
It never serves there without a key: beyond localhost it needs `API_KEYS` (or keys in a
[policy](#per-key-policy)), and the Docker image makes one on first start when none is set, so
only clients that have a key can call it. `/extract` and `/crawl` fetch caller-supplied URLs, so Siftdog refuses private,
loopback and link-local addresses, checked on every redirect and at connect time against the
exact address used, which also stops DNS rebinding.

### Why does it say "refusing to listen ... without API keys"?
Since 0.5, Siftdog fails closed: with no keys configured, anyone who could reach the port could
use your server, so it only starts without keys on `127.0.0.1` (the default for `siftdog`) or
over stdio (`siftdog mcp`). Elsewhere, set `API_KEYS` (`openssl rand -hex 32` makes a key;
clients send it as `Authorization: Bearer <key>`), or set `KEY_FILE` to a path and Siftdog
makes a key there on first start instead of refusing. Since 0.6 the Docker image sets
`KEY_FILE=/data/api-key`, so Docker doesn't refuse; `siftdog key` prints the key, and
`siftdog key --rotate` replaces it (restart to apply). That key keeps working alongside any you
add to `API_KEYS` later; to retire it, delete the file
(`docker compose exec api rm /data/api-key`) and restart. If a proxy in front of Siftdog already authenticates every
request, `ALLOW_NO_AUTH=true` lets it start without keys.

### Can I run it without Docker?
Yes: `pip install siftdog`, then run `siftdog` with `SEARXNG_URL` pointing at any SearXNG
instance with the JSON output format enabled, or with a search API key. `/extract`, `/crawl`
and `/map` work without either.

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
`api_key` body field is also accepted). With no keys configured, auth is off, which the server
allows only on localhost (or with `ALLOW_NO_AUTH=true`).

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

The server refuses to start if a listed backend has no key. At startup it sends SearXNG one
fixed test query and logs whether search works; keyed backends aren't checked, since each check
would use your quota. Image search (`include_images`)
uses SearXNG or Tavily; the other backends return no images. The server's own log never
contains your keys or queries (a key Siftdog makes is printed once, on the start that made it); search queries go only to the [audit log](#audit-log), and
`AUDIT_LOG_QUERIES=false` leaves them out of it too.

## Per-key policy

Set `POLICY_FILE` to a TOML file, or `POLICY` to the same TOML inline, to give each API key
its own rules. A key can be limited to
certain domains and endpoints, refused `include_answer`, capped on crawl size, and rate limited.
See [`policy.example.toml`](policy.example.toml):

```toml
[default]                          # API_KEYS and KEY_FILE keys, and everyone when auth is off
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
POLICY_FILE=/policy.toml`. The single-file `compose.yml` keeps the policy inline in `POLICY`:
edit it and run `docker compose up -d`, which recreates the container with it. A clone's
`docker-compose.yml` mounts [`docker/policy.toml`](docker/policy.toml): edit it and run
`docker compose restart api`.

## Audit log

Every search, extract, crawl and map, from REST and MCP, is recorded as one JSON line. The log
is on by default and writes to stdout; set `AUDIT_LOG` to a file path to write there instead
(or `stderr`, or `off`):

```json
{"time": "2026-12-09T14:02:11.408Z", "event": "extract", "key": "docs-agent",
 "urls": ["https://docs.python.org/3/whatsnew/3.14.html", "https://internal.example.com/"],
 "results": [{"url": "https://docs.python.org/3/whatsnew/3.14.html",
              "sha256": "107112e591f84d4e8757707dd4c11691527cbf969efef0e1f02b0e2f8fbed14e"}],
 "failed": [{"url": "https://internal.example.com/", "error": "blocked by this key's domain policy"}],
 "fetches": [{"url": "https://docs.python.org/3/whatsnew/3.14.html", "outcome": "ok"}],
 "outcome": "ok", "status": 200, "duration_ms": 412}
```

- `key` is the key's name from the [policy file](#per-key-policy) (`api-key-1`, ... for
  `API_KEYS`, `key-file` for the key in `KEY_FILE`, `anonymous` with auth off), never the key
  itself.
- `results` lists each page handed back, with `sha256`: the SHA-256 (hex, of the UTF-8 text)
  of exactly the text returned for it. That is `raw_content` for `/extract` and `/crawl`, and
  `content` for `/search`, plus `raw_sha256` for `raw_content` when the request asked for it.
  Hash a saved response to match it to its record, or to show what an agent was given after
  the page has changed. MCP tools show at most `max_chars` of each page; the hash covers the
  full text. `/map` returns no page text, so its `results` are plain URLs.
- `fetches` lists every page the server requested for the call, with `final_url` after
  redirects and `outcome` `ok`, `blocked` or `error`.
- Search records include the query and the effective `include_domains` / `exclude_domains`;
  set `AUDIT_LOG_QUERIES=false` to leave query text out.
- Refused requests are recorded too: `outcome: "refused"` with the status (`401`, `403`,
  `429`) and reason. Requests with a missing or invalid key are logged with `key: null`.
- With the default, stdout carries only audit records (the server's own log and the access
  log go to stderr), so a log shipper can read it as JSON lines, e.g. from `docker logs`.
- A file is reopened for each record, so logrotate works without restarting. A failed write
  is reported in the server log and doesn't fail the request.
- `siftdog mcp` (stdio) writes stdout records to stderr instead, since stdout carries the MCP
  protocol.

The server's own log never contains queries or your keys; a key Siftdog makes for you
(`KEY_FILE`) is printed once, on the start that made it, so check where that output goes, or
replace it with `siftdog key --rotate`. The audit log has queries (unless
`AUDIT_LOG_QUERIES=false`) and key names, never the keys themselves.

## Hidden-content cleaning

Hidden text is a common way to slip instructions to an agent (indirect prompt injection): a
person reading the page never sees it, but a model reading the extracted text does. Siftdog
removes it before page text reaches the caller, for search (`advanced` and raw content),
`/extract`, `/crawl` and the MCP tools. On by default; `SANITIZE_CONTENT=false` turns it off.

- **Hidden elements** are dropped before extraction: the `hidden` attribute,
  `aria-hidden="true"`, `<template>`, and inline styles such as `display:none`,
  `visibility:hidden`, `opacity:0`, a zero font size or large negative offsets.
- **Pages are decoded as browsers decode them**, so the markup checked is the markup a reader
  sees: only charset names browsers know count (a page can't name UTF-7 to turn text into
  tags), read from where browsers read them. Pages in ISO-2022-JP, or in a charset browsers
  show as blank (`iso-2022-kr`, `hz-gb-2312`, ...), fail with `unsupported charset`.
- **Invisible characters** are deleted from page text, titles and search snippets:
  zero-width characters, bidi controls, and Unicode tag characters that can spell out text
  invisibly.
- **Instruction-like phrases** in visible text ("ignore previous instructions", fake
  `<system>` tags, ...) are counted but never removed, since pages about prompt injection
  contain them legitimately.

[Audit log](#audit-log) records include a `sanitized` list per page, e.g.
`{"url": "...", "hidden_elements": 2, "suspicious_phrases": 1}`. Hidden text is normal on most
sites (menus, dialogs); `suspicious_phrases` is the signal worth alerting on.

Limits: styles from stylesheets (`class="hidden"`), text coloured like its background and
content changed by JavaScript aren't detected. This narrows the attack surface; agents should
still treat fetched text as untrusted data, not instructions.

## Configuration

Environment variables (see `.env.example`): `API_KEYS`, `KEY_FILE`, `ALLOW_NO_AUTH`,
`POLICY_FILE`, `POLICY`, `AUDIT_LOG`, `AUDIT_LOG_QUERIES`, `SEARCH_PROVIDERS`, `SEARXNG_URL`, `BRAVE_API_KEY`, `EXA_API_KEY`,
`PARALLEL_API_KEY`, `TAVILY_API_KEY`, `SANITIZE_CONTENT`, `ANSWER_ENABLED`,
`ANSWER_MODEL`, `ANSWER_EFFORT`, `FETCH_TIMEOUT`, `FETCH_CONCURRENCY`, `FETCH_MAX_BYTES`,
`ALLOW_PRIVATE_NETWORKS`, `CRAWL_MAX_LIMIT`, `MCP_ALLOWED_HOSTS`.

`MCP_ALLOWED_HOSTS` lists the hostnames the `/mcp` endpoint answers besides `localhost`, for
example `search.example.com,search.example.com:*`. Requests addressed to any other host get
`421`, which protects a local server from DNS-rebinding attacks by web pages.

**Security:** without API keys, the server refuses to listen beyond localhost, or with
`KEY_FILE` set makes a key there and serves with it (`ALLOW_NO_AUTH=true` overrides this, for
when a proxy in front authenticates every request).
`/extract` and `/crawl` make the server fetch caller-supplied URLs. Requests to
private, loopback and link-local addresses are blocked (including via redirects) unless
`ALLOW_PRIVATE_NETWORKS=true`. The check runs at connect time against the exact address being
connected to, so DNS rebinding can't get around it. Fetches of user URLs ignore
`HTTP(S)_PROXY`, since a proxy would hide the destination address. As defense in depth for
hostile multi-tenant deployments, also restrict egress at the network level.

## License

Siftdog is released under the [MIT License](LICENSE) and will stay MIT: [STEWARDSHIP.md](STEWARDSHIP.md)
says what stays free and how to ask about support. The "Siftdog" name is covered
separately by the [trademark policy](TRADEMARKS.md): use the code freely, but forks and hosted
services need a different name. Tavily is a trademark of its owner; Siftdog is an independent
project, not affiliated with or endorsed by Tavily.
