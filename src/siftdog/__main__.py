import argparse
import copy
import ipaddress
import logging
import sys
from typing import NoReturn

import anyio
import uvicorn
from uvicorn.config import LOGGING_CONFIG

from . import __version__
from .app import create_app, service_context
from .audit import AuditLog
from .config import Settings, get_settings
from .keyfile import KeyFileError, create_key, fingerprint, read_key, replace_key
from .mcp_server import build_mcp
from .policy import PolicyError, PolicySet
from .search_check import without_userinfo

log = logging.getLogger(__name__)

NO_KEYS = """\
siftdog: refusing to listen on {address} without API keys: anyone who can reach that address
could use this server to search and fetch pages.

Give it a key, or let it make one:
  make one:        KEY_FILE=~/.siftdog/api-key siftdog --host {host} --port {port}
  your own:        API_KEYS=<key> siftdog --host {host} --port {port}
                   (make a key with: openssl rand -hex 32; comma-separate several)
  docker run:      docker run -e API_KEYS=<key> -p 8000:8000 ghcr.io/siftdog/siftdog
  docker compose:  add API_KEYS=<key> to the .env file next to the compose file
Keys can also go in POLICY_FILE. Clients send one as "Authorization: Bearer <key>".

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


def would_serve_open(host: str, settings: Settings, policies: PolicySet) -> bool:
    """Without keys, anyone who can reach the port could use the server (and the operator's
    search API keys), so listening beyond this machine needs keys, or ALLOW_NO_AUTH when
    something in front already authenticates."""
    return not (policies.auth_required or settings.allow_no_auth or is_loopback(host))


def open_bind_error(host: str, port: int, settings: Settings, policies: PolicySet) -> str | None:
    """Fail closed (see `would_serve_open`). `main` makes a key in KEY_FILE first, if set."""
    if not would_serve_open(host, settings, policies):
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
    `?api_key=`, and the server's own log must hold neither keys nor queries (the one key it
    shows is one Siftdog made, once: see keyfile.py)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(without_query(arg) for arg in record.args)
        return True


class LeaveOutHealthChecks(logging.Filter):
    """Drop `GET /health` from the access log: Docker's healthcheck calls it every few
    seconds, which would bury everything else in `docker compose up` and `logs`."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) > 2 and args[2] == "/health")


def without_query(arg: object) -> object:
    if isinstance(arg, str) and arg.startswith("/") and "?" in arg:
        return arg.split("?", 1)[0] + "?[redacted]"
    return arg


def uvicorn_log_config() -> dict:
    """Uvicorn's logging, with its access log moved from stdout to stderr: stdout then carries
    only audit records (AUDIT_LOG's default), so a log shipper can read it as JSON lines. Logged
    request paths lose their query strings (`LeaveOutQueryStrings`), and health checks aren't
    logged (`LeaveOutHealthChecks`)."""
    config = copy.deepcopy(LOGGING_CONFIG)
    config["handlers"]["access"]["stream"] = "ext://sys.stderr"
    filters = config.setdefault("filters", {})
    filters["no_query"] = {"()": LeaveOutQueryStrings}
    filters["no_health"] = {"()": LeaveOutHealthChecks}
    for name in ("uvicorn.access", "uvicorn.error"):
        config["loggers"][name].setdefault("filters", []).append("no_query")
    config["loggers"]["uvicorn.access"]["filters"].append("no_health")
    return config


def log_audit_destination(settings: Settings) -> None:
    audit = AuditLog.from_settings(settings)
    if audit is None:
        log.info("audit log: off")
    else:
        queries = "" if audit.include_queries else " (search queries left out)"
        log.info("audit log: %s%s", audit.destination, queries)


WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", "[::]", ""})
SHOW_KEY = "`siftdog key` (Docker Compose: `docker compose exec api siftdog key`)"
TRY_QUERY = "latest python release"


def display_host(host: str) -> str:
    """How a client on this machine reaches `host`."""
    if host in WILDCARD_HOSTS:
        return "localhost"
    bare = host.strip("[]")
    return f"[{bare}]" if ":" in bare else host


def describe_keys(host: str, settings: Settings, policies: PolicySet) -> str:
    counts = policies.key_counts()
    if not counts:
        if is_loopback(host):
            return "none needed: only this machine can reach the server"
        return "none, and ALLOW_NO_AUTH=true: anyone who can reach the server can use it"
    parts = []
    for source, n in counts.items():
        if source == "KEY_FILE":
            parts.append(f"1 from KEY_FILE ({fingerprint(read_key(settings.key_file) or '')})")
        elif source == "POLICY_FILE":
            parts.append(f"{n} from POLICY_FILE {settings.policy_file}")
        else:
            parts.append(f"{n} from {source}")
    return ", ".join(parts)


def describe_search(settings: Settings) -> str:
    names = settings.search_providers or ["searxng"]
    chain = ", then ".join(
        f"SearXNG at {without_userinfo(settings.searxng_url)}" if name == "searxng" else name
        for name in names
    )
    if names == ["searxng"]:
        return f"{chain} (checking it now)"
    if "searxng" in names:
        return f"{chain} (checking SearXNG now)"
    return f"{chain} (not checked at startup: a check would use your quota)"


def describe_audit(settings: Settings) -> str:
    audit = AuditLog.from_settings(settings)
    if audit is None:
        return "off"
    queries = "" if audit.include_queries else ", search queries left out"
    return f"{audit.destination}, one JSON line per request{queries}"


def startup_message(
    host: str, port: int, settings: Settings, policies: PolicySet, new_key: str | None = None
) -> str:
    """What the server prints when it starts: where it is, its keys, search and audit log,
    and, when there's a key to show (just made) or none is needed, requests to try."""
    url = f"http://{display_host(host)}:{port}"
    lines = ["", f"Siftdog {__version__} on {url} (API docs: {url}/docs)"]
    if new_key:
        lines += [
            f"API key, made on this first start and saved in {settings.key_file}:",
            f"  {new_key}",
            f"  Show it again with {SHOW_KEY}.",
        ]
    else:
        lines.append(f"API keys: {describe_keys(host, settings, policies)}")
        if "KEY_FILE" in policies.key_counts():
            lines.append(f"  Show the key from KEY_FILE with {SHOW_KEY}.")
    lines += [f"Search: {describe_search(settings)}", f"Audit log: {describe_audit(settings)}"]
    if new_key or (not policies.auth_required and is_loopback(host)):
        bearer = f' \\\n    -H "Authorization: Bearer {new_key}"' if new_key else ""
        header = f' \\\n    --header "Authorization: Bearer {new_key}"' if new_key else ""
        lines += [
            "",
            "Try a search:",
            f'  curl {url}/search -H "Content-Type: application/json"{bearer} \\',
            f'    -d \'{{"query": "{TRY_QUERY}"}}\'',
            "Add it to Claude Code:",
            f"  claude mcp add --transport http siftdog {url}/mcp{header}",
        ]
    return "\n".join([*lines, ""])


def print_key(settings: Settings, rotate: bool) -> None:
    """`siftdog key`: the key in KEY_FILE on stdout, alone, so `KEY=$(siftdog key)` works."""
    path = settings.key_file
    if not path:
        fail(
            "siftdog: KEY_FILE is not set, so there's no key file. Keys come from API_KEYS or "
            "POLICY_FILE."
        )
    try:
        key = replace_key(path) if rotate else read_key(path)
    except KeyFileError as e:
        fail(f"siftdog: {e}")
    if key is None:
        fail(
            f"siftdog: there's no key in {path} yet. The server makes one on its first start "
            "when no other keys are set; `siftdog key --rotate` makes one now."
        )
    print(key)
    if rotate:
        print(
            f"siftdog: new key saved in {path}. Restart the server to use it (Docker Compose: "
            "docker compose restart api); until then the old key still works.",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Siftdog API server.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["serve", "mcp", "key"],
        default="serve",
        help="'serve' (default) runs the HTTP API with MCP at /mcp; 'mcp' serves MCP over "
        "stdio; 'key' prints the API key in KEY_FILE.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to listen on (default 127.0.0.1). Any other address needs an API key.",
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="With 'key': replace the key in KEY_FILE with a new one, and print it.",
    )
    args = parser.parse_args(argv)
    if args.rotate and args.command != "key":
        parser.error("--rotate goes with the 'key' command")
    configure_logging()
    settings = get_settings()
    if args.command == "key":
        print_key(settings, rotate=args.rotate)
        return
    try:
        policies = PolicySet.from_settings(settings)
    except PolicyError as e:
        fail(f"siftdog: {e}")
    if args.command == "mcp":
        run_mcp_stdio(settings, policies)
        return
    new_key = None
    if settings.key_file and would_serve_open(args.host, settings, policies):
        # Rather than refuse to start, make a key: it still never serves without one.
        try:
            new_key = create_key(settings.key_file)
            policies = PolicySet.from_settings(settings)
        except (KeyFileError, PolicyError) as e:
            fail(f"siftdog: {e}")
    if problem := open_bind_error(args.host, args.port, settings, policies):
        fail(problem)
    print(startup_message(args.host, args.port, settings, policies, new_key), file=sys.stderr)
    if not policies.auth_required and not is_loopback(args.host):
        log.warning(
            "API keys: none, and ALLOW_NO_AUTH=true: anyone who can reach %s can use it",
            args.host,
        )
    uvicorn.run(
        create_app(settings, policies=policies),
        host=args.host,
        port=args.port,
        log_config=uvicorn_log_config(),
    )


if __name__ == "__main__":
    main()
