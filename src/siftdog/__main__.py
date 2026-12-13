import argparse
import copy
import ipaddress
import logging
import sys
from typing import NoReturn

import anyio
import uvicorn
from uvicorn.config import LOGGING_CONFIG

from .app import create_app, service_context
from .audit import AuditLog
from .config import Settings, get_settings
from .mcp_server import build_mcp
from .policy import PolicyError, PolicySet

log = logging.getLogger(__name__)

NO_KEYS = """\
siftdog: refusing to listen on {address} without API keys: anyone who can reach that address
could use this server to search and fetch pages.

Set API_KEYS to a long random key (comma-separate several), or give keys in POLICY_FILE:
  generate a key:  openssl rand -hex 32
  pip:             API_KEYS=<key> siftdog --host {host} --port {port}
  docker run:      docker run -e API_KEYS=<key> -p 8000:8000 ghcr.io/khsarvar/siftdog
  docker compose:  add API_KEYS=<key> to the .env file next to docker-compose.yml
Clients send it as "Authorization: Bearer <key>".

To serve only this machine, listen on localhost instead: siftdog --host 127.0.0.1
If a proxy in front of Siftdog already authenticates every request, set ALLOW_NO_AUTH=true."""


def fail(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    raise SystemExit(2)


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:  # another hostname, or "" (all interfaces)
        return False


def open_bind_error(host: str, port: int, settings: Settings, policies: PolicySet) -> str | None:
    """Fail closed: without keys, anyone who can reach the port could use the server (and the
    operator's search API keys), so listening beyond this machine needs keys, or ALLOW_NO_AUTH
    when something in front already authenticates."""
    if policies.auth_required or settings.allow_no_auth or is_loopback(host):
        return None
    address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return NO_KEYS.format(address=address, host=host, port=port)


def stdio_settings(settings: Settings) -> Settings:
    """Over stdio, stdout carries the MCP protocol: audit records bound for stdout would corrupt
    it, so they go to stderr."""
    if settings.audit_log == "-":
        return settings.model_copy(update={"audit_log": "stderr"})
    return settings


def run_mcp_stdio(settings: Settings, policies: PolicySet) -> None:
    """Serve the MCP tools over stdin/stdout for local MCP clients (Claude Desktop, Cursor, ...)."""
    settings = stdio_settings(settings)
    log_audit_destination(settings)
    holder = {}
    mcp = build_mcp(lambda: holder["service"], settings, policies)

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


class LeaveOutQueryStrings(logging.Filter):
    """Cut the query string from the request paths uvicorn logs: HTTP access lines, and
    WebSocket handshakes on its error log. MCP clients that can't set headers send their key as
    `?api_key=`, and the server's own log must hold neither keys nor queries."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(without_query(arg) for arg in record.args)
        return True


def without_query(arg: object) -> object:
    if isinstance(arg, str) and arg.startswith("/") and "?" in arg:
        return arg.split("?", 1)[0] + "?[redacted]"
    return arg


def uvicorn_log_config() -> dict:
    """Uvicorn's logging, with its access log moved from stdout to stderr: stdout then carries
    only audit records (AUDIT_LOG's default), so a log shipper can read it as JSON lines. Logged
    request paths lose their query strings (`LeaveOutQueryStrings`)."""
    config = copy.deepcopy(LOGGING_CONFIG)
    config["handlers"]["access"]["stream"] = "ext://sys.stderr"
    config.setdefault("filters", {})["no_query"] = {"()": LeaveOutQueryStrings}
    for name in ("uvicorn.access", "uvicorn.error"):
        config["loggers"][name].setdefault("filters", []).append("no_query")
    return config


def log_audit_destination(settings: Settings) -> None:
    audit = AuditLog.from_settings(settings)
    if audit is None:
        log.info("audit log: off")
    else:
        queries = "" if audit.include_queries else " (search queries left out)"
        log.info("audit log: %s%s", audit.destination, queries)


def log_access(host: str, settings: Settings, policies: PolicySet) -> None:
    if policies.auth_required:
        source = f", policy file {settings.policy_file}" if settings.policy_file else ""
        log.info("API keys: %d%s", len(policies.entries), source)
    elif is_loopback(host):
        log.info("API keys: none; only this machine can reach the server")
    else:
        log.warning(
            "API keys: none, and ALLOW_NO_AUTH=true: anyone who can reach %s can use it", host
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Siftdog API server.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["serve", "mcp"],
        default="serve",
        help="'serve' (default) runs the HTTP API with MCP at /mcp; 'mcp' serves MCP over stdio.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to listen on (default 127.0.0.1). Any other address needs API_KEYS.",
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    configure_logging()
    settings = get_settings()
    try:
        policies = PolicySet.load(settings.api_keys, settings.policy_file)
    except PolicyError as e:
        fail(f"siftdog: {e}")
    if args.command == "mcp":
        run_mcp_stdio(settings, policies)
        return
    if problem := open_bind_error(args.host, args.port, settings, policies):
        fail(problem)
    log_access(args.host, settings, policies)
    log_audit_destination(settings)
    uvicorn.run(
        create_app(settings, policies=policies),
        host=args.host,
        port=args.port,
        log_config=uvicorn_log_config(),
    )


if __name__ == "__main__":
    main()
