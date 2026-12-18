"""KEY_STORE: the key format, and a store that keeps only hashes and is never left half-written."""

import hashlib
import json
import os

import pytest

from siftdog import keys
from siftdog.keys import KEY_PATTERN, KeyStoreError, check_name, create, read_store, revoke


def test_keys_have_a_prefix_a_public_id_and_a_checksum():
    key, key_id = keys.new_key()
    assert KEY_PATTERN.fullmatch(key) and key.startswith(f"siftdog_{key_id}_")
    assert not keys.looks_made_up(key)
    typo = key[:20] + ("a" if key[20] != "a" else "b") + key[21:]
    assert keys.looks_made_up(typo)  # refused without a lookup
    # Anything else in another format is left to the ordinary comparison.
    assert not keys.looks_made_up("my-own-key") and not keys.looks_made_up("siftdog_short")


def test_a_new_key_is_shown_once_and_only_its_hash_is_kept(tmp_path):
    path = tmp_path / "data" / "keys.json"
    key, stored = create(str(path), "claude-code")
    text = path.read_text()
    assert key not in text and key[len("siftdog_") + 9 :] not in text
    assert stored.sha256 == hashlib.sha256(key.encode()).hexdigest()
    assert read_store(str(path)) == [stored]
    assert path.stat().st_mode & 0o777 == 0o600
    assert sorted(os.listdir(path.parent)) == ["keys.json", "keys.json.lock"]  # no staging file


def test_one_key_per_agent(tmp_path):
    path = str(tmp_path / "keys.json")
    _, first = create(path, "claude-code")
    with pytest.raises(KeyStoreError, match=f"already has a key \\({first.id}\\)"):
        create(path, "claude-code")
    create(path, "ci-bot")
    assert [k.name for k in read_store(path)] == ["claude-code", "ci-bot"]


def test_revoke_by_agent_name_or_key_id(tmp_path):
    path = str(tmp_path / "keys.json")
    _, a = create(path, "a")
    _, b = create(path, "b")
    assert revoke(path, "a") == [a]
    assert revoke(path, b.id) == [b]
    assert revoke(path, "nobody") == [] and read_store(path) == []


def test_a_failed_write_leaves_the_store_as_it_was(tmp_path, monkeypatch):
    path = str(tmp_path / "keys.json")
    _, kept = create(path, "kept")

    def no_space(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(keys.os, "fsync", no_space)
    with pytest.raises(KeyStoreError, match="cannot write KEY_STORE .*No space left on device"):
        create(path, "new")
    assert read_store(path) == [kept]
    assert sorted(os.listdir(tmp_path)) == ["keys.json", "keys.json.lock"]


def test_a_missing_store_has_no_keys(tmp_path):
    assert read_store(str(tmp_path / "keys.json")) == []


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("{", "not valid JSON"),
        ("[]", 'object with a "keys" list'),
        ('{"version": 2, "keys": []}', "version 2"),
        ('{"version": 1, "keys": [{"name": "a"}]}', "key 1 is malformed"),
        (
            json.dumps(
                {
                    "version": 1,
                    "keys": [{"name": "A B", "id": "x", "sha256": "ab" * 32, "created": ""}],
                }
            ),
            "key 1 is malformed",
        ),
    ],
)
def test_a_broken_store_is_an_error(tmp_path, content, error):
    path = tmp_path / "keys.json"
    path.write_text(content)
    with pytest.raises(KeyStoreError, match=error):
        read_store(str(path))


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("Claude", "can't name an agent"),
        ("docs.agent", "can't name an agent"),  # [keys.docs.agent] would be a nested table
        ("-agent", "can't name an agent"),
        ("", "can't name an agent"),
        ("api-key-1", "reserved"),
        ("anonymous", "reserved"),
        ("default", "reserved"),
    ],
)
def test_agent_names_must_work_as_policy_sections(name, error):
    with pytest.raises(KeyStoreError, match=error):
        check_name(name)


def test_agent_names_that_work():
    for name in ("claude-code", "ci_bot", "a", "agent-2"):
        check_name(name)
