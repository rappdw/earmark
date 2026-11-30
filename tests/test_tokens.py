"""The token store: the token format, labels, rotation, revocation and lookups."""

import hashlib
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from earmark.db import Database, open_database
from earmark.models import Principal
from earmark.tokens import (
    LABEL_RESERVED,
    LABEL_RULE,
    LABEL_TAKEN,
    NO_TOKEN,
    NOTHING_TO_REVOKE,
    PERSON_TOKEN_RE,
    LabelError,
    LabelTakenError,
    TokenStore,
    UnknownLabelError,
    check_label,
    new_token,
    token_sha256,
)
from tests.factories import MutableClock


def _store(tmp_path: Path) -> tuple[TokenStore, MutableClock, Database]:
    clock = MutableClock()
    db = open_database(tmp_path / "earmark.db")
    return TokenStore(db, clock=clock), clock, db


def test_new_token_format() -> None:
    token = new_token()
    assert len(token) == 51
    assert token.startswith("earmark_")
    assert PERSON_TOKEN_RE.fullmatch(token)
    assert len({new_token() for _ in range(1000)}) == 1000


def test_token_sha256_is_the_hex_digest() -> None:
    assert token_sha256("earmark_x") == hashlib.sha256(b"earmark_x").hexdigest()


def test_owner_ids_are_drawn_in_the_tokens_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``earmark.tokens.uuid`` is the uuid module: the example builder patches uuid4 through
    ``earmark.jobs.uuid``, and the owner id is drawn from the same call."""
    import uuid

    store, _, _ = _store(tmp_path)
    monkeypatch.setattr("earmark.tokens.uuid.uuid4", lambda: uuid.UUID(int=7))
    found = store.lookup(store.add("alex"))
    assert found is not None
    assert found.principal.owner == uuid.UUID(int=7).hex


@pytest.mark.parametrize("label", ["Alex", "a b", "a_b", "", "x" * 33, "é", "a\n"])
def test_check_label_rejects(label: str) -> None:
    with pytest.raises(LabelError) as info:
        check_label(label)
    assert str(info.value) == LABEL_RULE


def test_check_label_reserved_and_valid() -> None:
    with pytest.raises(LabelError) as info:
        check_label("operator")
    assert str(info.value) == LABEL_RESERVED
    assert check_label("a-1") == "a-1"
    assert check_label("x" * 32) == "x" * 32


def test_add_lookup_and_duplicate(tmp_path: Path) -> None:
    store, _, db = _store(tmp_path)
    token = store.add("alex")
    found = store.lookup(token)
    assert found is not None
    assert found.principal.label == "alex"
    assert len(found.principal.owner) == 32
    assert not found.revoked
    with pytest.raises(LabelTakenError) as info:
        store.add("alex")
    assert str(info.value) == LABEL_TAKEN.format(label="alex")
    with db.connect() as conn:
        stored = conn.execute("SELECT token_sha256 FROM tokens").fetchone()[0]
    assert stored == token_sha256(token)
    assert token not in (tmp_path / "earmark.db").read_bytes().decode("latin-1")


def test_lookup_malformed_never_opens_a_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, db = _store(tmp_path)
    calls: list[int] = []
    original = Database.connect

    def spy(self: Database) -> object:
        calls.append(1)
        return original(self)

    monkeypatch.setattr(Database, "connect", spy)
    assert store.lookup("nope") is None
    assert store.lookup("earmark_short") is None
    assert store.lookup("earmark_" + "a" * 44) is None
    assert calls == []
    assert store.lookup("earmark_" + "a" * 43) is None  # well formed, so it looks it up
    assert calls == [1]
    assert db is not None


def test_rotate_keeps_the_owner(tmp_path: Path) -> None:
    store, clock, _ = _store(tmp_path)
    old = store.add("alex")
    before = store.lookup(old)
    assert before is not None
    clock.advance(60)
    new = store.rotate("alex")
    assert new != old
    assert store.lookup(old) is None
    after = store.lookup(new)
    assert after is not None
    assert after.principal == before.principal
    (info,) = store.list()
    assert info.rotated_at is not None
    assert info.rotated_at - info.created_at == timedelta(seconds=60)
    with pytest.raises(UnknownLabelError) as err:
        store.rotate("nobody")
    assert str(err.value) == NO_TOKEN.format(label="nobody")


def test_revoke_cases(tmp_path: Path) -> None:
    store, _, _ = _store(tmp_path)
    token = store.add("alex")
    owner = store.lookup(token)
    assert owner is not None
    # An active token, jobs not kept: revoked now, and its owner is to be purged.
    outcome = store.revoke("alex", keep_jobs=False)
    assert outcome.revoked_now
    assert outcome.purge == (owner.principal,)
    revoked = store.lookup(token)
    assert revoked is not None
    assert revoked.revoked
    # Nothing active left: the revoked row is purged again (jobs not kept).
    again = store.revoke("alex", keep_jobs=False)
    assert not again.revoked_now
    assert again.purge == (owner.principal,)
    # keep_jobs on a label with no active token.
    with pytest.raises(UnknownLabelError) as err:
        store.revoke("alex", keep_jobs=True)
    assert str(err.value) == NO_TOKEN.format(label="alex")
    # Never existed.
    with pytest.raises(UnknownLabelError) as err2:
        store.revoke("ghost", keep_jobs=False)
    assert str(err2.value) == NOTHING_TO_REVOKE.format(label="ghost")


def test_revoke_keep_jobs_then_purge(tmp_path: Path) -> None:
    store, _, _ = _store(tmp_path)
    store.add("alex")
    kept = store.revoke("alex", keep_jobs=True)
    assert kept.revoked_now
    assert kept.purge == ()
    (info,) = store.list()
    assert info.keep_jobs
    later = store.revoke("alex", keep_jobs=False)
    assert not later.revoked_now
    assert len(later.purge) == 1
    (info,) = store.list()
    assert not info.keep_jobs


def test_readded_label_gets_a_new_owner(tmp_path: Path) -> None:
    store, _, _ = _store(tmp_path)
    first = store.lookup(store.add("alex"))
    store.revoke("alex", keep_jobs=True)
    second = store.lookup(store.add("alex"))
    assert first is not None
    assert second is not None
    assert first.principal.owner != second.principal.owner
    assert [i.label for i in store.list()] == ["alex", "alex"]


def test_list_is_ordered_and_has_no_secret(tmp_path: Path) -> None:
    store, _, _ = _store(tmp_path)
    store.add("sam")
    store.add("alex")
    infos = store.list()
    assert [i.label for i in infos] == ["alex", "sam"]
    assert not hasattr(infos[0], "owner")
    assert not hasattr(infos[0], "token_sha256")


def test_owners_to_purge(tmp_path: Path) -> None:
    from dataclasses import replace

    from earmark.jobs import JobStore
    from tests.factories import new_v1_job

    store, clock, db = _store(tmp_path)
    jobs = JobStore(db, clock=clock)
    principal = store.lookup(store.add("alex"))
    assert principal is not None
    owner = principal.principal.owner
    enqueued = jobs.enqueue(replace(new_v1_job(), owner=owner))
    assert store.owners_to_purge() == []  # not revoked
    store.revoke("alex", keep_jobs=False)
    assert store.owners_to_purge() == [Principal("alex", owner)]
    claim = jobs.claim_next()
    assert claim is not None
    assert store.owners_to_purge() == []  # only a running job: left to the worker
    jobs.complete(claim)
    assert store.owners_to_purge() == [Principal("alex", owner)]
    jobs.mark_purged(enqueued.job.id, owner=owner)
    assert store.owners_to_purge() == []


def test_table_checks(tmp_path: Path) -> None:
    _, _, db = _store(tmp_path)
    good = ("a" * 32, "alex", "b" * 64, "2026-11-30T00:00:00+00:00")
    sql = "INSERT INTO tokens (owner, label, token_sha256, created_at) VALUES (?, ?, ?, ?)"
    with closing(sqlite3.connect(tmp_path / "earmark.db")) as conn:
        assert db is not None
        for bad in (
            ("x" * 32, "alex", "b" * 64, "t"),
            ("a" * 31, "alex", "b" * 64, "t"),
            ("a" * 32, "operator", "b" * 64, "t"),
            ("a" * 32, "Alex", "b" * 64, "t"),
            ("a" * 32, "alex", "z" * 64, "t"),
            ("a" * 32, "alex", "b" * 63, "t"),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql, bad)
        conn.execute(sql, good)
        with pytest.raises(sqlite3.IntegrityError):  # two unrevoked rows, one label
            conn.execute(sql, ("c" * 32, "alex", "d" * 64, "t"))
        conn.execute("UPDATE tokens SET revoked_at = 't'")
        conn.execute(sql, ("c" * 32, "alex", "d" * 64, "t"))
