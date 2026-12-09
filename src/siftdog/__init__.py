"""Self-hosted web search, extract and crawl for AI agents, with per-key policies and an audit
log. Tavily-compatible API and MCP server."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("siftdog")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0"
