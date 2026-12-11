import argparse
import logging

import anyio
import uvicorn

from .app import create_app, service_context
from .config import get_settings
from .mcp_server import build_mcp


def run_mcp_stdio() -> None:
    """Serve the MCP tools over stdin/stdout for local MCP clients (Claude Desktop, Cursor, ...)."""
    settings = get_settings()
    if settings.audit_log == "-":
        # stdout carries the MCP protocol here; audit lines would corrupt it.
        settings = settings.model_copy(update={"audit_log": "stderr"})
    holder = {}
    mcp = build_mcp(lambda: holder["service"], settings)

    async def main() -> None:
        async with service_context(settings) as holder["service"]:
            await mcp.run_stdio_async()

    anyio.run(main)


def configure_logging() -> None:
    """INFO to stderr, which matters for `mcp`: stdout carries the protocol. httpx logs every
    request URL at INFO, and Brave and SearXNG take the query in the URL, so httpx stays at
    WARNING: queries are never logged."""
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Siftdog API server.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["serve", "mcp"],
        default="serve",
        help="'serve' (default) runs the HTTP API with MCP at /mcp; 'mcp' serves MCP over stdio.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    configure_logging()
    if args.command == "mcp":
        run_mcp_stdio()
    else:
        uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
