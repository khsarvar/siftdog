"""KEY_FILE: the key Siftdog makes when none is set, written so a failed start can't leave a
broken key file behind."""

import errno
import hashlib
import os

import pytest

from siftdog import keyfile
from siftdog.keyfile import KeyFileError, create_key, fingerprint, read_key, replace_key


def no_space(*args):
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def test_create_key_writes_a_private_file(tmp_path):
    path = tmp_path / "data" / "api-key"
    key = create_key(str(path))
    assert read_key(str(path)) == key and key.startswith("sd_")
    assert path.stat().st_mode & 0o777 == 0o600
    assert os.listdir(path.parent) == ["api-key"]  # no staging file left behind


@pytest.mark.parametrize("create", [create_key, replace_key])
def test_a_failed_write_leaves_no_key_file(tmp_path, monkeypatch, create):
    """A full disk (or a crash) mid-write must not leave an empty key file: every later start
    would refuse to run on it."""
    path = tmp_path / "api-key"
    monkeypatch.setattr(keyfile.os, "fsync", no_space)
    with pytest.raises(KeyFileError, match="KEY_FILE .*No space left on device"):
        create(str(path))
    assert os.listdir(tmp_path) == []


def test_replace_key_keeps_the_old_key_when_the_write_fails(tmp_path, monkeypatch):
    path = tmp_path / "api-key"
    path.write_text("sd_old\n")
    monkeypatch.setattr(keyfile.os, "fsync", no_space)
    with pytest.raises(KeyFileError):
        replace_key(str(path))
    assert read_key(str(path)) == "sd_old" and os.listdir(tmp_path) == ["api-key"]


def test_a_key_that_appeared_meanwhile_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "api-key"

    def link_after_another_server(src, dst):
        path.write_text("sd_theirs\n")
        raise FileExistsError(errno.EEXIST, "exists")

    monkeypatch.setattr(keyfile.os, "link", link_after_another_server)
    assert create_key(str(path)) == "sd_theirs"
    assert read_key(str(path)) == "sd_theirs" and os.listdir(tmp_path) == ["api-key"]


def test_filesystems_without_hard_links_still_get_a_key(tmp_path, monkeypatch):
    def unsupported(src, dst):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(keyfile.os, "link", unsupported)
    path = tmp_path / "api-key"
    key = create_key(str(path))
    assert read_key(str(path)) == key and os.listdir(tmp_path) == ["api-key"]
    assert path.stat().st_mode & 0o777 == 0o600


def test_fingerprint_matches_sha256sum_and_reveals_none_of_the_key():
    key = "my-own-key-0123456789"
    digest = hashlib.sha256(key.encode()).hexdigest()
    assert fingerprint(key) == f"sha256:{digest[:12]}"
    assert key[:4] not in fingerprint(key)
