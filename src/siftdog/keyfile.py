"""KEY_FILE: an API key kept in a file, so Docker can start without a setup step.

The Docker image sets KEY_FILE=/data/api-key. When `siftdog` would otherwise refuse to start
(no keys, listening beyond localhost), it writes a new random key there and serves with it
instead: the server still never serves without a key. The file is created once, readable only
by its owner, and the full key is printed only in the startup message of the start that made
it. `siftdog key` prints it again; `siftdog key --rotate` replaces it.

The key in the file is accepted alongside API_KEYS and POLICY_FILE keys, under the name
"key-file", with the [default] policy."""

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


def create_key(path: str) -> str:
    """Write a new key to `path`, which must not exist yet, readable only by its owner."""
    file = Path(path).expanduser()
    key = new_key()
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # O_EXCL: never overwrite a key that appeared meanwhile (another server on the volume).
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if existing := read_key(path):
            return existing
        raise KeyFileError(f"KEY_FILE {path} appeared while a key was being written") from None
    except OSError as e:
        raise KeyFileError(f"cannot create KEY_FILE {path}: {e.strerror}") from e
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    return key


def replace_key(path: str) -> str:
    """Write a new key to `path`, replacing any key there, readable only by its owner."""
    file = Path(path).expanduser()
    staging = file.with_name(file.name + ".new")
    key = new_key()
    try:
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging.unlink(missing_ok=True)  # a leftover could have other permissions
        fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(key + "\n")
        os.replace(staging, file)
    except OSError as e:
        raise KeyFileError(f"cannot write KEY_FILE {path}: {e.strerror}") from e
    return key


def masked(key: str) -> str:
    """Enough of a key to tell which one it is: "sd_4f9c…"."""
    return key[: len(PREFIX) + 4] + "…" if len(key) >= 16 else "…"
