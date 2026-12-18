"""Per-key access policy: which endpoints a key may call, which domains it may reach, whether
it may request LLM answers, how many pages one crawl may fetch, and how many requests it may
make per minute and per day.

Policies come from a TOML file named by POLICY_FILE, or the same TOML inline in POLICY:

    [default]                       # every key without its own section, and anonymous callers
    blocked_domains = ["internal.example.com"]

    [keys.research-agent]           # the name shows in errors and logs; the key never does
    key = "sk-research-..."         # or key_sha256 = "<hex sha256 of the key>"
    allowed_domains = ["python.org", "github.com"]
    endpoints = ["search", "extract"]
    requests_per_minute = 30
    daily_requests = 2000
    allow_answers = false
    max_crawl_pages = 20

A key section inherits every field it leaves out from [default]. Keys in API_KEYS get the
[default] policy and are named api-key-1, api-key-2, ... in order; the key in KEY_FILE gets it
too, named key-file (see keyfile.py). Limits are counted per key.
Domains match themselves and their subdomains.

Rate limits are counted in memory, per server process, and reset when it restarts.
"""

import hashlib
import hmac
import time
import tomllib
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .keyfile import KeyFileError, read_key

if TYPE_CHECKING:
    from .config import Settings

ENDPOINTS = frozenset({"search", "extract", "crawl", "map"})
KEY_FILE_NAME = "key-file"  # the name of KEY_FILE's key in errors and the audit log
_FIELDS = {
    "allowed_domains",
    "blocked_domains",
    "endpoints",
    "allow_answers",
    "requests_per_minute",
    "daily_requests",
    "max_crawl_pages",
}


class PolicyError(ValueError):
    """The policy file is invalid. Raised at startup so a typo never silently opens access."""


def _normalize_domain(domain: str) -> str:
    return domain.strip().lower().removeprefix("*.").rstrip(".")


def domain_in(host: str, domains: Iterable[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


@dataclass(frozen=True)
class Policy:
    name: str = "default"
    allowed_domains: tuple[str, ...] = ()  # empty = any domain
    blocked_domains: tuple[str, ...] = ()
    endpoints: frozenset[str] = ENDPOINTS
    allow_answers: bool = True
    requests_per_minute: int | None = None
    daily_requests: int | None = None
    max_crawl_pages: int | None = None

    def allows_host(self, host: str) -> bool:
        if not host or domain_in(host, self.blocked_domains):
            return False
        return not self.allowed_domains or domain_in(host, self.allowed_domains)

    def allows_url(self, url: str) -> bool:
        return self.allows_host(urlsplit(url).hostname or "")

    @property
    def restricts_domains(self) -> bool:
        return bool(self.allowed_domains or self.blocked_domains)


UNRESTRICTED = Policy()


def _parse(name: str, raw: dict[str, Any], base: Policy) -> Policy:
    unknown = set(raw) - _FIELDS - {"key", "key_sha256"}
    if unknown:
        raise PolicyError(f"[{name}]: unknown setting(s) {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {"name": name}
    for key in ("allowed_domains", "blocked_domains"):
        if key in raw:
            domains = raw[key]
            if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
                raise PolicyError(f"[{name}]: {key} must be a list of domain names")
            values[key] = tuple(d for d in map(_normalize_domain, domains) if d)
    if "endpoints" in raw:
        endpoints = raw["endpoints"]
        if not isinstance(endpoints, list) or not set(endpoints) <= ENDPOINTS:
            raise PolicyError(
                f"[{name}]: endpoints must be a list of {', '.join(sorted(ENDPOINTS))}"
            )
        values["endpoints"] = frozenset(endpoints)
    if "allow_answers" in raw:
        if not isinstance(raw["allow_answers"], bool):
            raise PolicyError(f"[{name}]: allow_answers must be true or false")
        values["allow_answers"] = raw["allow_answers"]
    for key in ("requests_per_minute", "daily_requests", "max_crawl_pages"):
        if key in raw:
            n = raw[key]
            if isinstance(n, bool) or not isinstance(n, int) or n < 1:
                raise PolicyError(f"[{name}]: {key} must be a positive integer")
            values[key] = n
    return replace(base, **values)


@dataclass
class _KeyEntry:
    digest: bytes  # sha256 of the key; keys are compared by digest in constant time
    policy: Policy
    source: str  # where the key came from: API_KEYS, KEY_FILE, POLICY_FILE or POLICY


def _digest(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


@dataclass
class PolicySet:
    default: Policy = UNRESTRICTED
    entries: list[_KeyEntry] = field(default_factory=list)

    @property
    def auth_required(self) -> bool:
        return bool(self.entries)

    def key_counts(self) -> dict[str, int]:
        """How many keys came from each source, in the order they were loaded."""
        counts: dict[str, int] = {}
        for entry in self.entries:
            counts[entry.source] = counts.get(entry.source, 0) + 1
        return counts

    def resolve(self, key: str | None) -> Policy | None:
        """The caller's policy, or None if a key is required and this one isn't valid."""
        if not self.entries:
            return replace(self.default, name="anonymous")
        if not key:
            return None
        digest = _digest(key)
        match = None
        for entry in self.entries:  # check every entry so timing doesn't reveal which matched
            if hmac.compare_digest(entry.digest, digest):
                match = entry.policy
        return match

    @classmethod
    def from_settings(cls, settings: "Settings") -> "PolicySet":
        return cls.load(
            settings.api_keys,
            settings.policy_file,
            policy=settings.policy,
            key_file=settings.key_file,
        )

    @classmethod
    def load(
        cls, api_keys: list[str], policy_file: str = "", *, policy: str = "", key_file: str = ""
    ) -> "PolicySet":
        raw: dict[str, Any] = {}
        source = "POLICY" if policy.strip() else "POLICY_FILE"
        if policy_file and policy.strip():
            raise PolicyError("set POLICY_FILE or POLICY, not both")
        if policy_file:
            path = Path(policy_file)
            try:
                raw = tomllib.loads(path.read_text())
            except OSError as e:
                raise PolicyError(f"cannot read POLICY_FILE {policy_file}: {e.strerror}") from e
            except tomllib.TOMLDecodeError as e:
                raise PolicyError(f"POLICY_FILE {policy_file} is not valid TOML: {e}") from e
        elif policy.strip():
            try:
                raw = tomllib.loads(policy)
            except tomllib.TOMLDecodeError as e:
                raise PolicyError(f"POLICY is not valid TOML: {e}") from e
        unknown = set(raw) - {"default", "keys"}
        if unknown:
            raise PolicyError(f"unknown section(s) in {source}: {', '.join(sorted(unknown))}")
        default = _parse("default", raw.get("default", {}), UNRESTRICTED)
        if "key" in raw.get("default", {}) or "key_sha256" in raw.get("default", {}):
            raise PolicyError("[default] can't have a key; put keys under [keys.<name>]")
        entries = [
            _KeyEntry(_digest(k), replace(default, name=f"api-key-{i}"), "API_KEYS")
            for i, k in enumerate(api_keys, 1)
        ]
        if key_file:
            try:
                file_key = read_key(key_file)
            except KeyFileError as e:
                raise PolicyError(str(e)) from e
            if file_key is not None:
                entries.append(
                    _KeyEntry(_digest(file_key), replace(default, name=KEY_FILE_NAME), "KEY_FILE")
                )
        for name, section in (raw.get("keys") or {}).items():
            if not isinstance(section, dict):
                raise PolicyError(f"[keys.{name}] must be a table")
            label = f"keys.{name}"
            policy = replace(_parse(label, section, default), name=name)
            if "key" in section and "key_sha256" in section:
                raise PolicyError(f"[{label}]: set key or key_sha256, not both")
            if isinstance(section.get("key"), str) and section["key"]:
                digest = _digest(section["key"])
            elif isinstance(section.get("key_sha256"), str):
                try:
                    digest = bytes.fromhex(section["key_sha256"])
                except ValueError as e:
                    raise PolicyError(f"[{label}]: key_sha256 must be hex") from e
                if len(digest) != 32:
                    raise PolicyError(f"[{label}]: key_sha256 must be 64 hex characters")
            else:
                raise PolicyError(f"[{label}]: needs key or key_sha256")
            entries.append(_KeyEntry(digest, policy, source))
        digests = [e.digest for e in entries]
        if len(set(digests)) != len(digests):
            raise PolicyError(
                f"the same key appears more than once in API_KEYS / KEY_FILE / {source}"
            )
        names = [e.policy.name for e in entries]
        if len(set(names)) != len(names):
            raise PolicyError(
                "key names must be unique (api-key-N is used for API_KEYS, "
                f"{KEY_FILE_NAME} for KEY_FILE)"
            )
        return cls(default=default, entries=entries)


class RateLimiter:
    """Per-policy request counts: a sliding one-minute window and a UTC calendar day."""

    def __init__(self, clock=time.monotonic, today=lambda: datetime.now(UTC).date()):
        self._clock = clock
        self._today = today
        self._minute: dict[str, deque[float]] = {}
        self._daily: dict[str, tuple[Any, int]] = {}

    def check(self, policy: Policy) -> str | None:
        """Count one request. Returns None if allowed, else the reason it was refused (and
        doesn't count it)."""
        now = self._clock()
        window = self._minute.setdefault(policy.name, deque())
        while window and now - window[0] >= 60:
            window.popleft()
        if policy.requests_per_minute and len(window) >= policy.requests_per_minute:
            return f"rate limit of {policy.requests_per_minute} requests per minute reached"
        today = self._today()
        day, count = self._daily.get(policy.name, (today, 0))
        if day != today:
            count = 0
        if policy.daily_requests and count >= policy.daily_requests:
            return f"daily limit of {policy.daily_requests} requests reached; resets at 00:00 UTC"
        window.append(now)
        self._daily[policy.name] = (today, count + 1)
        return None

    def retry_after(self, policy: Policy) -> int:
        window = self._minute.get(policy.name)
        if policy.requests_per_minute and window and len(window) >= policy.requests_per_minute:
            return max(1, int(60 - (self._clock() - window[0])) + 1)
        now = datetime.now(UTC)
        return 86400 - (now.hour * 3600 + now.minute * 60 + now.second)
