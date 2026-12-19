"""Audit log: one JSON line per API or MCP operation, recording who asked (the key's policy
name, never the key), what they asked for, every URL the server fetched on their behalf,
what came back (each returned page's URL with a SHA-256 of the exact text handed back), and
whether the request was refused. Also a `keys.loaded` line when the server starts, listing its
keys (names, sources, IDs and expiry, never keys), and `keys.changed` when KEY_STORE changes.

On by default, to stdout. AUDIT_LOG chooses the destination: "-" (stdout), "stderr", or a file
path (appended; safe with logrotate, since the file is reopened for every record), so a log
shipper or OpenTelemetry collector can pick it up; "off" turns it off. `siftdog mcp` sends "-"
to stderr, since stdout carries the MCP protocol there. AUDIT_LOG_QUERIES=false leaves search
query text out of the records.

The audit log is separate from the application log, which never contains queries or keys.
A failed write is reported on the application log and does not fail the request.
"""

import hashlib
import json
import logging
import sys
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from .config import AUDIT_OFF

log = logging.getLogger(__name__)

# Fetches made while an operation runs. asyncio tasks copy the context but share this list,
# so fetches from gathered tasks land in the operation's record.
_fetches: ContextVar[list[dict] | None] = ContextVar("siftdog_audit_fetches", default=None)
# Pages where sanitizing removed or flagged something (see sanitize.py).
_sanitized: ContextVar[list[dict] | None] = ContextVar("siftdog_audit_sanitized", default=None)

REFUSED = {401, 403, 429}


def note_fetch(url: str, *, outcome: str, final_url: str | None = None, error: str | None = None):
    """Called by Fetcher for every page fetch attempt; a no-op outside an audited operation."""
    fetches = _fetches.get()
    if fetches is None:
        return
    entry: dict[str, Any] = {"url": url, "outcome": outcome}
    if final_url and final_url != url:
        entry["final_url"] = final_url
    if error:
        entry["error"] = error
    fetches.append(entry)


def note_sanitized(url: str, counts: dict[str, int]) -> None:
    """Called by extract() when a page had hidden content, invisible characters or
    instruction-like phrases; a no-op outside an audited operation."""
    sanitized = _sanitized.get()
    if sanitized is not None:
        sanitized.append({"url": url, **counts})


class AuditLog:
    def __init__(self, path: str, include_queries: bool = True):
        self.path = path
        self.include_queries = include_queries
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings) -> "AuditLog | None":
        if settings.audit_log == AUDIT_OFF:
            return None
        return cls(settings.audit_log, settings.audit_log_queries)

    @property
    def destination(self) -> str:
        return {"-": "stdout", "stderr": "stderr"}.get(self.path, self.path)

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            try:
                if self.path in ("-", "stderr"):
                    stream = sys.stdout if self.path == "-" else sys.stderr
                    stream.write(line)
                    stream.flush()
                else:
                    with open(self.path, "a", encoding="utf-8") as f:
                        f.write(line)
            except OSError as e:
                log.error("audit log write failed: %s", e.strerror or type(e).__name__)

    def refusal(
        self,
        event: str,
        status: int,
        error: str,
        key: str | None = None,
        key_id: str | None = None,
    ) -> None:
        """A request refused before any operation ran: a missing or unknown key (`key` None), or
        an expired one (`key` and `key_id` name it)."""
        record: dict[str, Any] = {"time": _now(), "event": event, "key": key}
        if key_id:
            record["key_id"] = key_id
        self.write({**record, "outcome": "refused", "status": status, "error": error})

    def keys_event(self, event: str, **fields: Any) -> None:
        """`keys.loaded` or `keys.changed`: which keys the server accepts, never the keys."""
        self.write({"time": _now(), "event": event, **fields})


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@asynccontextmanager
async def audited(
    audit: AuditLog | None, event: str, key: str, **fields: Any
) -> AsyncIterator[dict[str, Any]]:
    """Collect one operation's audit record. The body adds result fields to the yielded dict;
    exceptions carrying a `status` (OperationError) are recorded as refused or error."""
    if audit is not None and not audit.include_queries:
        fields.pop("query", None)
    record: dict[str, Any] = {"time": _now(), "event": event, "key": key, **fields}
    fetches: list[dict] = []
    sanitized: list[dict] = []
    token = _fetches.set(fetches)
    sanitized_token = _sanitized.set(sanitized)
    start = time.perf_counter()
    try:
        yield record
        record.update(outcome="ok", status=200)
    except Exception as e:
        status = getattr(e, "status", 500)
        record.update(
            outcome="refused" if status in REFUSED else "error",
            status=status,
            error=getattr(e, "message", None) or type(e).__name__,
        )
        raise
    finally:
        _fetches.reset(token)
        _sanitized.reset(sanitized_token)
        record["fetches"] = fetches
        if sanitized:
            record["sanitized"] = sanitized
        record["duration_ms"] = round((time.perf_counter() - start) * 1000)
        if audit is not None:
            audit.write(record)


def returned(url: str, text: str, raw_text: str | None = None) -> dict[str, str]:
    """One page handed back to the caller: its URL and the SHA-256 (hex, of the UTF-8 text) of
    exactly the text returned for it, so the record can be checked against what the agent read
    even after the page changes or serves different content to other visitors. `raw_text` is
    search's raw_content, hashed separately when the caller asked for it."""
    entry = {"url": url, "sha256": _sha256(text)}
    if raw_text is not None:
        entry["raw_sha256"] = _sha256(raw_text)
    return entry


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
