"""KEY_STORE: the key format, and a store that keeps only hashes and is never left half-written."""

import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta

import pytest

from siftdog import keys
from siftdog.keys import (
    KEY_PATTERN,
    KeyStoreError,
    check_name,
    create,
    parse_expiry,
    read_store,
    revoke,
    rotate,
)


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


# Expiry and rotation

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


def test_expiry_is_a_length_of_time_or_a_date():
    assert parse_expiry("90d", T0) == T0 + timedelta(days=90)
    assert parse_expiry("12h", T0) == T0 + timedelta(hours=12)
    assert parse_expiry("2027-03-01", T0) == datetime(2027, 3, 1, tzinfo=UTC)
    assert parse_expiry("2027-03-01T12:00:00Z", T0) == datetime(2027, 3, 1, 12, tzinfo=UTC)
    for text, error in [
        ("2026-12-01", "already passed"),
        ("soon", "isn't a time to expire"),
        ("0d", "isn't a length of time"),
    ]:
        with pytest.raises(KeyStoreError, match=error):
            parse_expiry(text, T0)


def test_a_key_can_expire(tmp_path):
    path = str(tmp_path / "keys.json")
    _, stored = create(path, "ci-bot", T0 + timedelta(days=90), made=T0)
    assert stored.expires == "2027-03-18T10:00:00Z"
    assert not stored.expired(T0) and stored.expired(T0 + timedelta(days=90))
    assert read_store(path) == [stored]


def test_an_agent_whose_key_expired_can_get_a_new_one(tmp_path):
    path = str(tmp_path / "keys.json")
    create(path, "ci-bot", T0 + timedelta(hours=1), made=T0)
    with pytest.raises(KeyStoreError, match="siftdog keys rotate ci-bot"):
        create(path, "ci-bot", made=T0)
    create(path, "ci-bot", made=T0 + timedelta(hours=2))
    assert len(read_store(path)) == 2  # the expired one is kept a while, refused as expired


def test_rotate_leaves_the_old_key_working_for_the_grace_period(tmp_path):
    path = str(tmp_path / "keys.json")
    _, old = create(path, "claude-code", made=T0)
    _, new, (updated,) = rotate(path, "claude-code", timedelta(hours=24), made=T0)
    assert updated.id == old.id and updated.expires == "2026-12-19T10:00:00Z"
    assert new.expires is None and new.id != old.id
    assert read_store(path) == [updated, new]


def test_rotate_never_extends_an_old_key(tmp_path):
    path = str(tmp_path / "keys.json")
    _, old = create(path, "ci-bot", T0 + timedelta(hours=1), made=T0)
    _, _, (updated,) = rotate(path, "ci-bot", timedelta(hours=24), made=T0)
    assert updated == old


def test_rotate_now_removes_the_old_key(tmp_path):
    path = str(tmp_path / "keys.json")
    _, old = create(path, "claude-code", made=T0)
    _, new, gone = rotate(path, "claude-code", None, made=T0)
    assert gone == [old] and read_store(path) == [new]


def test_rotate_needs_a_key_to_replace(tmp_path):
    with pytest.raises(KeyStoreError, match="siftdog keys create nobody"):
        rotate(str(tmp_path / "keys.json"), "nobody")


def test_keys_expired_over_a_week_ago_are_dropped(tmp_path):
    path = str(tmp_path / "keys.json")
    _, old = create(path, "a", T0 + timedelta(hours=1), made=T0)
    create(path, "b", made=T0 + timedelta(days=7))
    assert [k.name for k in read_store(path)] == ["a", "b"]  # expired, but kept a week
    create(path, "c", made=T0 + timedelta(days=8))
    assert [k.name for k in read_store(path)] == ["b", "c"]


def test_a_store_with_a_bad_expiry_is_an_error(tmp_path):
    path = tmp_path / "keys.json"
    item = {"name": "a", "id": "x", "sha256": "ab" * 32, "created": "", "expires": "soon"}
    path.write_text(json.dumps({"version": 1, "keys": [item]}))
    with pytest.raises(KeyStoreError, match="key 1 is malformed"):
        read_store(str(path))


def test_a_write_syncs_the_directory_so_a_crash_cant_undo_it(tmp_path, monkeypatch):
    synced = []
    real_fsync = os.fsync

    def spy(fd):
        synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    create(str(tmp_path / "keys.json"), "a")
    assert synced == [False, True]  # the staged file, then its directory after the rename
