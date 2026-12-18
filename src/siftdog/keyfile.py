"""KEY_FILE: an API key kept in a file, so Docker can start without a setup step.

The Docker image sets KEY_FILE=/data/api-key. When `siftdog` would otherwise refuse to start
(no keys, listening beyond localhost), it writes a new random key there and serves with it
instead: the server still never serves without a key. The file is created once, readable only
by its owner, and the full key is printed only in the startup message of the start that made
it, which is the one time a key appears in the server's own output. Later starts show only its
fingerprint. `siftdog key` prints it again; `siftdog key --rotate` replaces it.

The key in the file is accepted alongside API_KEYS and POLICY_FILE keys, under the name
"key-file", with the [default] policy."""

import hashlib
import os
import secrets
from pathlib import Path

PREFIX = "sd_"  # makes a leaked key recognisable to secret scanners and people


class KeyFileError(ValueError):
    """KEY_FILE can't be read or written, or holds no usable key."""


def new_key() -> str:
    """A random key: "sd_" and 64 hex characters (256 bits)."""
    return PREFIX + secrets.token_hex(32)


def read_key(path: str) -> str | None:
    """The key in `path`, or None if the file doesn't exist."""
    try:
        key = Path(path).expanduser().read_text().strip()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise KeyFileError(f"cannot read KEY_FILE {path}: {e.strerror}") from e
    if not key:
        raise KeyFileError(
            f"KEY_FILE {path} is empty: put a key in it, or delete it to have a new one made"
        )
    if len(key.split()) != 1:
        raise KeyFileError(f"KEY_FILE {path} must hold one key, with no spaces")
    return key


def _write_private(path: Path, key: str) -> None:
    """Write `key` to a new file at `path`, readable only by its owner, and flush it to disk."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
        f.flush()
        os.fsync(f.fileno())


def create_key(path: str) -> str:
    """Write a new key to `path`, which must not exist yet, readable only by its owner.

    The key is written to a staging file and then linked into place, so `path` never exists
    without a whole key in it: a crash or a full disk mid-write can't leave an empty key file
    that would stop every later start."""
    file = Path(path).expanduser()
    staging = file.with_name(f"{file.name}.{os.getpid()}.new")
    key = new_key()
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging.unlink(missing_ok=True)  # a leftover could have other permissions
        _write_private(staging, key)
        try:
            # Fails if a key appeared meanwhile (another server on the same volume).
            os.link(staging, file)
        except FileExistsError:
            if existing := read_key(path):
                return existing
            raise KeyFileError(f"KEY_FILE {path} appeared while a key was being written") from None
        except OSError:  # a filesystem without hard links: rename instead
            os.replace(staging, file)
    except OSError as e:
        raise KeyFileError(f"cannot create KEY_FILE {path}: {e.strerror}") from e
    finally:
        staging.unlink(missing_ok=True)
    return key


def replace_key(path: str) -> str:
    """Write a new key to `path`, replacing any key there, readable only by its owner."""
    file = Path(path).expanduser()
    staging = file.with_name(f"{file.name}.{os.getpid()}.new")
    key = new_key()
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging.unlink(missing_ok=True)  # a leftover could have other permissions
        _write_private(staging, key)
        os.replace(staging, file)
    except OSError as e:
        raise KeyFileError(f"cannot write KEY_FILE {path}: {e.strerror}") from e
    finally:
        staging.unlink(missing_ok=True)
    return key


def fingerprint(key: str) -> str:
    """Tells keys apart without revealing any of one: the start of its SHA-256, the same digest
    a policy file's key_sha256 holds (`printf %s "$KEY" | sha256sum`)."""
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()[:12]
