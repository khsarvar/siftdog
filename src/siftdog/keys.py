"""KEY_STORE: API keys made by `siftdog keys create <agent-name>`, one per agent.

The store is a JSON file (KEY_STORE; the Docker image sets /data/keys.json). For each key it
holds the agent's name, a short public ID and the key's SHA-256, never the key itself, so a copy
of the file, the volume or a backup can't be used to call the server. A key is shown once, by
the command that made it, in that command's own output: it is never in the server's log.

The name is what the audit log records and what links the key to a [keys.<name>] section of
the policy; without one, the key gets [default]. The server reads the store again when it
changes (policy.py), so keys made or revoked apply within a second, without a restart.

A key can expire (`--expires`); the server refuses it from then on. `siftdog keys rotate`
gives an agent a new key and lets its old one keep working for a while (24 hours by default),
so the agent can be updated before the old key stops. An agent has at most one key that doesn't
expire soon; expired keys are dropped from the store a week after they expire.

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
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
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
DEFAULT_GRACE = timedelta(hours=24)  # how long `rotate` leaves an agent's old key working
_KEEP_EXPIRED = timedelta(days=7)  # expired keys stay listed (and refused as expired) this long


class KeyStoreError(ValueError):
    """KEY_STORE can't be read or written, holds something invalid, or refuses a change."""


@dataclass(frozen=True)
class StoredKey:
    name: str  # the agent that uses it: in the audit log, and the [keys.<name>] it gets
    id: str  # public: names the key in `keys list` and `keys revoke`
    sha256: str  # hex SHA-256 of the whole key, as key_sha256 in a policy holds it
    created: str  # ISO 8601, UTC
    expires: str | None = None  # ISO 8601, UTC; refused from then on

    def expiry(self) -> datetime | None:
        return parse_time(self.expires) if self.expires else None

    def expired(self, now: datetime) -> bool:
        expiry = self.expiry()
        return expiry is not None and expiry <= now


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


def now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(text: str) -> datetime:
    """An ISO 8601 date or time; without a zone, UTC."""
    when = datetime.fromisoformat(text)
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def parse_duration(text: str) -> timedelta:
    """`30m`, `12h` or `90d`."""
    match = re.fullmatch(r"(\d+)([mhd])", text.strip())
    if not match or int(match[1]) == 0:
        raise KeyStoreError(f"{text!r} isn't a length of time: use for example 30m, 12h or 90d")
    unit = {"m": "minutes", "h": "hours", "d": "days"}[match[2]]
    return timedelta(**{unit: int(match[1])})


def parse_expiry(text: str, start: datetime) -> datetime:
    """When a key made at `start` expires: after a length of time (`90d`), or at a date or time
    (`2027-03-01`, `2027-03-01T12:00:00Z`)."""
    if re.fullmatch(r"\d+[mhd]", text.strip()):
        return start + parse_duration(text)
    try:
        when = parse_time(text.strip())
    except ValueError:
        raise KeyStoreError(
            f"{text!r} isn't a time to expire: use a length of time (90d, 12h) or a date "
            "(2027-03-01)"
        ) from None
    if when <= start:
        raise KeyStoreError(f"{iso(when)} has already passed")
    return when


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


def read_bytes(path: str) -> bytes | None:
    """The store file's contents, or None if it doesn't exist yet. Other OSErrors propagate."""
    try:
        return Path(path).expanduser().read_bytes()
    except FileNotFoundError:
        return None


def read_store(path: str) -> list[StoredKey]:
    """The keys in the store at `path`; none if the file doesn't exist yet."""
    try:
        data = read_bytes(path)
    except OSError as e:
        raise KeyStoreError(f"cannot read KEY_STORE {path}: {e.strerror}") from e
    return parse_store(data, path) if data is not None else []


def parse_store(data: bytes, path: str) -> list[StoredKey]:
    """The keys in a store file's contents; `path` is only for error messages."""
    try:
        raw = json.loads(data)
    except ValueError as e:  # UnicodeDecodeError too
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
        values = asdict(key)
        if values["expires"] is None:
            del values["expires"]
        try:
            valid = (
                all(isinstance(v, str) for v in values.values())
                and NAME_PATTERN.fullmatch(key.name)
                and re.fullmatch(r"[0-9a-f]{64}", key.sha256)
                and (key.expires is None or key.expiry())
            )
        except ValueError:
            valid = False
        if not valid:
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
        _sync_directory(file.parent)
    finally:
        staging.unlink(missing_ok=True)


def _sync_directory(directory: Path) -> None:
    """Flush the rename itself to disk: without this, a crash soon after a write can bring the
    old store back, and with it a key just revoked."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:
        pass  # a filesystem that can't sync a directory; the rename stands as written
    finally:
        os.close(fd)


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


def _new(keys: list[StoredKey], name: str, made: datetime, expires: datetime | None):
    ids = {k.id for k in keys}
    key, key_id = new_key()
    while key_id in ids:  # 62^8 IDs: practically never
        key, key_id = new_key()
    stored = StoredKey(
        name=name,
        id=key_id,
        sha256=digest(key),
        created=iso(made),
        expires=iso(expires) if expires else None,
    )
    return key, stored


def _save(path: str, file: Path, keys: list[StoredKey], when: datetime) -> None:
    """Write `keys`, leaving out those that expired more than a week before `when`."""
    keep = [k for k in keys if not k.expired(when - _KEEP_EXPIRED)]
    try:
        _write(file, keep)
    except OSError as e:
        raise KeyStoreError(f"cannot write KEY_STORE {path}: {e.strerror}") from e


def create(
    path: str, name: str, expires: datetime | None = None, *, made: datetime | None = None
) -> tuple[str, StoredKey]:
    """Make a key for agent `name`, save its hash in the store, and return the key."""
    check_name(name)
    made = made or now()
    with _locked(path) as file:
        keys = read_store(path)
        if active := [k for k in keys if k.name == name and not k.expired(made)]:
            raise KeyStoreError(
                f"{name} already has a key ({active[-1].id}). To give it a new one, with the "
                f"old one working for a while: siftdog keys rotate {name}"
            )
        key, stored = _new(keys, name, made, expires)
        _save(path, file, [*keys, stored], made)
    return key, stored


def rotate(
    path: str,
    name: str,
    grace: timedelta | None = DEFAULT_GRACE,
    expires: datetime | None = None,
    *,
    made: datetime | None = None,
) -> tuple[str, StoredKey, list[StoredKey]]:
    """Make a new key for agent `name`, and make its old keys expire after `grace` (or at once,
    with None). Returns the new key, its record, and the old keys as they are now; with no
    grace those are removed."""
    made = made or now()
    with _locked(path) as file:
        keys = read_store(path)
        old = [k for k in keys if k.name == name and not k.expired(made)]
        if not old:
            raise KeyStoreError(
                f"KEY_STORE has no key for {name} to rotate. Make one: siftdog keys create {name}"
            )
        if grace is None:
            kept = [k for k in keys if k not in old]
            changed = old
        else:
            until = made + grace
            changed = [
                k if k.expiry() and k.expiry() <= until else replace(k, expires=iso(until))
                for k in old
            ]
            kept = [changed[old.index(k)] if k in old else k for k in keys]
        key, stored = _new(keys, name, made, expires)
        _save(path, file, [*kept, stored], made)
    return key, stored, changed


def revoke(path: str, name_or_id: str) -> list[StoredKey]:
    """Remove the keys of agent `name_or_id`, or the key with that ID. Returns them."""
    with _locked(path) as file:
        keys = read_store(path)
        gone = [k for k in keys if name_or_id in (k.name, k.id)]
        if gone:
            _save(path, file, [k for k in keys if k not in gone], now())
    return gone
