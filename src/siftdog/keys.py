"""KEY_STORE: API keys made by `siftdog keys create <agent-name>`, one per agent.

The store is a JSON file (KEY_STORE; the Docker image sets /data/keys.json). For each key it
holds the agent's name, a short public ID and the key's SHA-256, never the key itself, so a copy
of the file, the volume or a backup can't be used to call the server. A key is shown once, by
the command that made it, in that command's own output: it is never in the server's log.

The name is what the audit log records and what links the key to a [keys.<name>] section of
the policy; without one, the key gets [default]. The server reads the store again when it
changes (policy.py), so keys made or revoked apply within a second, without a restart.

A key reads siftdog_<id>_<secret><checksum>: an 8-character public ID that names the key in
`siftdog keys list` and `revoke` without revealing it, a 43-character secret (256 bits) and a
6-character checksum (CRC32 of everything before it), all base62. The checksum lets the server,
and secret scanners, tell a mistyped or made-up key from one Siftdog made. KEY_PATTERN is the
regex for scanners."""

import json
import os
import re
import secrets
import string
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: writes aren't locked against each other
    fcntl = None

PREFIX = "siftdog_"
KEY_PATTERN = re.compile(r"siftdog_[0-9A-Za-z]{8}_[0-9A-Za-z]{49}")
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_ALPHABET = string.digits + string.ascii_uppercase + string.ascii_lowercase
_ID_LENGTH, _SECRET_LENGTH, _CHECKSUM_LENGTH = 8, 43, 6
_VERSION = 1


class KeyStoreError(ValueError):
    """KEY_STORE can't be read or written, holds something invalid, or refuses a change."""


@dataclass(frozen=True)
class StoredKey:
    name: str  # the agent that uses it: in the audit log, and the [keys.<name>] it gets
    id: str  # public: names the key in `keys list` and `keys revoke`
    sha256: str  # hex SHA-256 of the whole key, as key_sha256 in a policy holds it
    created: str  # ISO 8601, UTC


def _base62(n: int, width: int) -> str:
    digits = []
    for _ in range(width):
        n, d = divmod(n, 62)
        digits.append(_ALPHABET[d])
    return "".join(reversed(digits))


def _random(length: int) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def _checksum(body: str) -> str:
    return _base62(zlib.crc32(body.encode()), _CHECKSUM_LENGTH)


def new_key() -> tuple[str, str]:
    """A new key and its public ID."""
    key_id = _random(_ID_LENGTH)
    body = f"{PREFIX}{key_id}_{_random(_SECRET_LENGTH)}"
    return body + _checksum(body), key_id


def looks_made_up(key: str) -> bool:
    """True for a key in Siftdog's format whose checksum is wrong: mistyped or made up, so it
    can be refused without looking it up."""
    if not KEY_PATTERN.fullmatch(key):
        return False
    body, checksum = key[:-_CHECKSUM_LENGTH], key[-_CHECKSUM_LENGTH:]
    return _checksum(body) != checksum


def digest(key: str) -> str:
    return sha256(key.encode()).hexdigest()


def check_name(name: str) -> None:
    """Agent names: lowercase letters, digits, - and _, so they can be written as
    [keys.<name>] in TOML. api-key-N names API_KEYS keys, and anonymous and default mean
    something already."""
    if not NAME_PATTERN.fullmatch(name):
        raise KeyStoreError(
            f"{name!r} can't name an agent: use lowercase letters, digits, - and _ "
            "(up to 63, starting with a letter or digit), for example claude-code"
        )
    if name in ("anonymous", "default") or re.fullmatch(r"api-key-\d+", name):
        raise KeyStoreError(f"{name!r} is reserved: pick another name for the agent")


def read_store(path: str) -> list[StoredKey]:
    """The keys in the store at `path`; none if the file doesn't exist yet."""
    file = Path(path).expanduser()
    try:
        raw = json.loads(file.read_text())
    except FileNotFoundError:
        return []
    except OSError as e:
        raise KeyStoreError(f"cannot read KEY_STORE {path}: {e.strerror}") from e
    except ValueError as e:
        raise KeyStoreError(f"KEY_STORE {path} is not valid JSON: {e}") from e
    if not isinstance(raw, dict) or not isinstance(raw.get("keys"), list):
        raise KeyStoreError(f'KEY_STORE {path} must be an object with a "keys" list')
    if raw.get("version") != _VERSION:
        raise KeyStoreError(
            f"KEY_STORE {path} is version {raw.get('version')!r}; this Siftdog reads version "
            f"{_VERSION}"
        )
    keys = []
    for i, item in enumerate(raw["keys"]):
        try:
            key = StoredKey(**item)
        except TypeError as e:
            raise KeyStoreError(f"KEY_STORE {path}: key {i + 1} is malformed") from e
        if not (
            all(isinstance(v, str) for v in asdict(key).values())
            and NAME_PATTERN.fullmatch(key.name)
            and re.fullmatch(r"[0-9a-f]{64}", key.sha256)
        ):
            raise KeyStoreError(f"KEY_STORE {path}: key {i + 1} is malformed")
        keys.append(key)
    return keys


def _write(file: Path, keys: list[StoredKey]) -> None:
    """Replace the store with `keys`: written to a staging file, flushed to disk, then renamed
    into place, so a reader (the server) sees the old store or the new one, never a partial
    one, and a crash or a full disk leaves the old one."""
    staging = file.with_name(f"{file.name}.{os.getpid()}.new")
    text = json.dumps({"version": _VERSION, "keys": [asdict(k) for k in keys]}, indent=2)
    try:
        staging.unlink(missing_ok=True)  # a leftover could have other permissions
        fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(staging, file)
    finally:
        staging.unlink(missing_ok=True)


@contextmanager
def _locked(path: str) -> Iterator[Path]:
    """Hold the store's lock file, so two `siftdog keys` commands can't each write over the
    other's change."""
    file = Path(path).expanduser()
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(file.with_name(f"{file.name}.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError as e:
        raise KeyStoreError(f"cannot write KEY_STORE {path}: {e.strerror}") from e
    try:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield file
    finally:
        os.close(lock)


def create(path: str, name: str) -> tuple[str, StoredKey]:
    """Make a key for agent `name`, save its hash in the store, and return the key."""
    check_name(name)
    with _locked(path) as file:
        keys = read_store(path)
        if existing := next((k for k in keys if k.name == name), None):
            raise KeyStoreError(
                f"{name} already has a key ({existing.id}). Revoke it first to make a new one: "
                f"siftdog keys revoke {name}"
            )
        ids = {k.id for k in keys}
        key, key_id = new_key()
        while key_id in ids:  # 62^8 IDs: practically never
            key, key_id = new_key()
        stored = StoredKey(
            name=name,
            id=key_id,
            sha256=digest(key),
            created=datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
        try:
            _write(file, [*keys, stored])
        except OSError as e:
            raise KeyStoreError(f"cannot write KEY_STORE {path}: {e.strerror}") from e
    return key, stored


def revoke(path: str, name_or_id: str) -> list[StoredKey]:
    """Remove the keys of agent `name_or_id`, or the key with that ID. Returns them."""
    with _locked(path) as file:
        keys = read_store(path)
        gone = [k for k in keys if name_or_id in (k.name, k.id)]
        if gone:
            try:
                _write(file, [k for k in keys if k not in gone])
            except OSError as e:
                raise KeyStoreError(f"cannot write KEY_STORE {path}: {e.strerror}") from e
    return gone
