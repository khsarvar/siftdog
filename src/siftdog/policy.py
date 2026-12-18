"""Per-key access policy: which endpoints a key may call, which domains it may reach, whether
it may request LLM answers, how many pages one crawl may fetch, and how many requests it may
make per minute and per day.

Policies come from a TOML file named by POLICY_FILE, or the same TOML inline in POLICY:

    [default]                       # every key without its own section, and anonymous callers
    blocked_domains = ["internal.example.com"]

    [keys.research-agent]           # the name shows in errors and logs; the key never does
    allowed_domains = ["python.org", "github.com"]
    endpoints = ["search", "extract"]
    requests_per_minute = 30
    daily_requests = 2000
    allow_answers = false
    max_crawl_pages = 20

A [keys.<name>] section gives its rules to the keys `siftdog keys create <name>` made (KEY_STORE,
see keys.py). It can instead hold a key of its own, `key_sha256 = "<hex sha256 of the key>"` (or
`key = "..."`), for setups that keep keys in the policy. A section inherits every field it leaves
out from [default]. KEY_STORE keys without a section get [default], and so do keys in API_KEYS,
named api-key-1, api-key-2, ... in order. Limits are counted per name.
Domains match themselves and their subdomains.

Whether a key is required is decided at startup and never relaxed while the server runs: an
empty, missing or broken KEY_STORE refuses everyone, it never lets everyone in.

Rate limits are counted in memory, per server process, and reset when it restarts.
"""

import hashlib
import hmac
import logging
import os
import time
import tomllib
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .keys import KeyStoreError, StoredKey, looks_made_up, read_store

if TYPE_CHECKING:
    from .config import Settings

log = logging.getLogger(__name__)

ENDPOINTS = frozenset({"search", "extract", "crawl", "map"})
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
    source: str  # where the key came from: API_KEYS, POLICY_FILE, POLICY or KEY_STORE


def _digest(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


def _signature(path: str) -> tuple[int, int, int] | None:
    """What changes when the store is rewritten (each write renames a new file into place), or
    None if there's no store file."""
    try:
        st = os.stat(Path(path).expanduser())
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


@dataclass
class PolicySet:
    default: Policy = UNRESTRICTED
    entries: list[_KeyEntry] = field(default_factory=list)  # from API_KEYS and the policy
    # The rules of each [keys.<name>] section, for the KEY_STORE keys of agent <name>.
    rules: dict[str, Policy] = field(default_factory=dict)
    # Set at startup when there are keys, or KEY_STORE is set (unless ALLOW_NO_AUTH). Never
    # cleared while serving: with every key revoked, or the store lost, nobody gets in.
    require_key: bool = False
    key_store: str = ""
    reload_every: float = 1.0  # seconds between checks of KEY_STORE for changes
    clock: Callable[[], float] = time.monotonic
    _stored: list[_KeyEntry] = field(default_factory=list, repr=False)
    _seen: tuple[int, int, int] | None = field(default=None, repr=False)
    _checked: float = field(default=float("-inf"), repr=False)

    @property
    def auth_required(self) -> bool:
        return self.require_key

    @property
    def has_keys(self) -> bool:
        return bool(self.entries or self._stored)

    @property
    def stored_names(self) -> list[str]:
        """The agents with a key in KEY_STORE, in the order their keys were made."""
        return [entry.policy.name for entry in self._stored]

    def key_counts(self) -> dict[str, int]:
        """How many keys came from each source, in the order they were loaded."""
        counts: dict[str, int] = {}
        for entry in (*self.entries, *self._stored):
            counts[entry.source] = counts.get(entry.source, 0) + 1
        return counts

    def resolve(self, key: str | None) -> Policy | None:
        """The caller's policy, or None if a key is required and this one isn't valid."""
        self.refresh()
        if not self.require_key:
            return replace(self.default, name="anonymous")
        if not key or looks_made_up(key):
            return None
        digest = _digest(key)
        match = None
        # Check every entry so timing doesn't reveal which matched.
        for entry in (*self.entries, *self._stored):
            if hmac.compare_digest(entry.digest, digest):
                match = entry.policy
        return match

    def refresh(self) -> None:
        """Pick up keys made or revoked in KEY_STORE since the last look, checking at most once
        every `reload_every` seconds. A store that can't be read keeps the keys read before."""
        if not self.key_store:
            return
        now = self.clock()
        if now - self._checked < self.reload_every:
            return
        self._checked = now
        try:
            seen = _signature(self.key_store)
        except OSError as e:
            log.warning("cannot check KEY_STORE %s for changes: %s", self.key_store, e.strerror)
            return
        if seen == self._seen:
            return
        self._seen = seen  # a broken store is reported once, not on every check
        try:
            stored = read_store(self.key_store)
        except KeyStoreError as e:
            log.error("%s; still using the keys read before", e)
            return
        self._use_stored(stored)
        names = ", ".join(self.stored_names) or "none"
        log.info("API keys: KEY_STORE changed; agents with a key there now: %s", names)

    def _use_stored(self, stored: list[StoredKey]) -> None:
        self._stored = [
            _KeyEntry(
                bytes.fromhex(k.sha256),
                self.rules.get(k.name) or replace(self.default, name=k.name),
                "KEY_STORE",
            )
            for k in stored
        ]
        if self._stored:
            self.require_key = True  # a key made while serving without keys applies at once

    @classmethod
    def from_settings(cls, settings: "Settings") -> "PolicySet":
        return cls.load(
            settings.api_keys,
            settings.policy_file,
            policy=settings.policy,
            key_store=settings.key_store,
            allow_no_auth=settings.allow_no_auth,
        )

    @classmethod
    def load(
        cls,
        api_keys: list[str],
        policy_file: str = "",
        *,
        policy: str = "",
        key_store: str = "",
        allow_no_auth: bool = False,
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
        rules: dict[str, Policy] = {}
        for name, section in (raw.get("keys") or {}).items():
            if not isinstance(section, dict):
                raise PolicyError(f"[keys.{name}] must be a table")
            label = f"keys.{name}"
            rules[name] = replace(_parse(label, section, default), name=name)
            if "key" in section and "key_sha256" in section:
                raise PolicyError(f"[{label}]: set key or key_sha256, not both")
            if "key" in section:
                if not isinstance(section["key"], str) or not section["key"]:
                    raise PolicyError(f"[{label}]: key must be a non-empty string")
                digest = _digest(section["key"])
            elif "key_sha256" in section:
                try:
                    digest = bytes.fromhex(section["key_sha256"])
                except (TypeError, ValueError) as e:
                    raise PolicyError(f"[{label}]: key_sha256 must be hex") from e
                if len(digest) != 32:
                    raise PolicyError(f"[{label}]: key_sha256 must be 64 hex characters")
            else:
                continue  # rules only, for the keys `siftdog keys create {name}` makes
            entries.append(_KeyEntry(digest, rules[name], source))
        digests = [e.digest for e in entries]
        if len(set(digests)) != len(digests):
            raise PolicyError(f"the same key appears more than once in API_KEYS / {source}")
        names = [e.policy.name for e in entries]
        if len(set(names)) != len(names):
            raise PolicyError("key names must be unique (api-key-N is used for API_KEYS)")
        policies = cls(default=default, entries=entries, rules=rules, key_store=key_store)
        if key_store:
            try:
                policies._seen = _signature(key_store)
                policies._use_stored(read_store(key_store))
            except KeyStoreError as e:
                raise PolicyError(str(e)) from e
            except OSError as e:
                raise PolicyError(f"cannot read KEY_STORE {key_store}: {e.strerror}") from e
            policies._checked = policies.clock()
        policies.require_key = policies.has_keys or bool(key_store and not allow_no_auth)
        return policies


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
