"""Owners in the job store: dedupe, the purge closure, and the revocation queries."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from earmark.db import open_database
from earmark.jobs import (
    JobActiveError,
    JobNotFoundError,
    JobStore,
    NewJob,
    _call_dedupe_key,
    _summary_dedupe_key,
    _v1_dedupe_key,
)
from earmark.models import OPERATOR_OWNER, DecodeOptions, Job, decode_key
from earmark.tokens import REVOKED_JOB_ERROR
from tests.factories import MutableClock, make_job, new_podcast_job, new_v1_job

A, B = "a" * 64, "b" * 64
ALEX, SAM = "a" * 32, "b" * 32


def _store(tmp_path: Path) -> JobStore:
    return JobStore(open_database(tmp_path / "earmark.db"), clock=MutableClock())


def _digest(parts: list[object]) -> str:
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _call(near: str, far: str, owner: str) -> NewJob:
    return NewJob(
        kind="call",
        source="upload",
        to=None,
        upload_file=f"{near[:32]}.wav",
        content_sha256=near,
        far_upload_file=f"{far[:32]}.wav",
        far_content_sha256=far,
        harmonize=True,
        delivery="none",
        owner=owner,
    )


def _finish(store: JobStore) -> None:
    claim = store.claim_next()
    assert claim is not None
    store.complete(claim)


def test_operator_keys_are_unchanged() -> None:
    """The step 36, 37 and 39 formulas, computed inline: the operator's keys never move."""
    assert _v1_dedupe_key(A, "p", "en") == _digest(
        ["ingest", "upload", "none", "sha256:" + A, "p", "en"]
    )
    summary = json.dumps(["summary", "sha256:" + A], separators=(",", ":"))
    assert _summary_dedupe_key(A) == hashlib.sha256(summary.encode("utf-8")).hexdigest()
    assert _call_dedupe_key(A, B, None, None, True) == _digest(
        ["call", "sha256:" + A, "sha256:" + B, None, None, True]
    )
    assert decode_key(A, DecodeOptions()) == _digest(["v1", A, None, None])[:20]
    assert decode_key(A, DecodeOptions(owner=OPERATOR_OWNER)) == decode_key(A, DecodeOptions())


def test_person_keys_differ() -> None:
    keys = {
        _v1_dedupe_key(A, None, None),
        _v1_dedupe_key(A, None, None, ALEX),
        _v1_dedupe_key(A, None, None, SAM),
    }
    assert len(keys) == 3
    assert (
        len({_summary_dedupe_key(A), _summary_dedupe_key(A, ALEX), _summary_dedupe_key(A, SAM)})
        == 3
    )
    assert (
        len(
            {
                _call_dedupe_key(A, B, None, None, True),
                _call_dedupe_key(A, B, None, None, True, ALEX),
                _call_dedupe_key(A, B, None, None, True, SAM),
            }
        )
        == 3
    )
    options = {o: decode_key(A, DecodeOptions(owner=o)) for o in (OPERATOR_OWNER, ALEX, SAM)}
    assert len(set(options.values())) == 3


def test_validate_refuses_bad_owners(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for bad in ("x", "A" * 32, "a" * 31, ""):
        with pytest.raises(ValueError, match="owner"):
            store.enqueue(replace(new_v1_job(), owner=bad))
    with pytest.raises(ValueError, match="mail job belongs to the operator"):
        store.enqueue(
            replace(new_podcast_job("https://podcasts.apple.com/us/podcast/x/id1?i=2"), owner=ALEX)
        )
    with pytest.raises(ValidationError, match="mail job belongs to the operator"):
        Job.model_validate({**make_job().model_dump(), "owner": ALEX})


def test_dedupe_is_per_owner(tmp_path: Path) -> None:
    store = _store(tmp_path)
    a = store.enqueue(replace(new_v1_job(A), owner=ALEX))
    s = store.enqueue(replace(new_v1_job(A), owner=SAM))
    op = store.enqueue(new_v1_job(A))
    assert len({a.job.id, s.job.id, op.job.id}) == 3
    again = store.enqueue(replace(new_v1_job(A), owner=ALEX))
    assert not again.created
    assert again.job.id == a.job.id
    assert a.job.owner == ALEX
    assert op.job.owner == OPERATOR_OWNER


def test_get_owned_and_list_recent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    mine = store.enqueue(replace(new_v1_job(A), owner=ALEX)).job
    other = store.enqueue(new_v1_job(B)).job
    assert store.get_owned(mine.id, ALEX) == store.get(mine.id)
    assert store.get_owned(mine.id, OPERATOR_OWNER) is None
    assert [j.id for j in store.list_recent(owner=ALEX)] == [mine.id]
    assert [j.id for j in store.list_recent(owner=OPERATOR_OWNER)] == [other.id]
    assert {j.id for j in store.list_recent()} == {mine.id, other.id}


def test_purge_closure_stays_within_owner(tmp_path: Path) -> None:
    store = _store(tmp_path)
    operator_job = store.enqueue(new_v1_job(A)).job
    alex_job = store.enqueue(replace(new_v1_job(A), owner=ALEX)).job
    alex_call = store.enqueue(_call(A, B, ALEX)).job
    for _ in range(3):
        _finish(store)
    group = store.purge_group(alex_call.id, owner=ALEX)
    ids = {j.id for j in group.jobs}
    assert ids == {alex_call.id, alex_job.id}
    assert operator_job.id not in ids
    purged = store.mark_purged(alex_call.id, owner=ALEX)
    assert {j.id for j in purged} == ids
    assert store.get(operator_job.id).purged_at is None  # type: ignore[union-attr]


def test_other_owner_is_not_found_even_when_active(tmp_path: Path) -> None:
    store = _store(tmp_path)
    queued = store.enqueue(replace(new_v1_job(A), owner=ALEX)).job
    with pytest.raises(JobNotFoundError):
        store.mark_purged(queued.id, owner=SAM)
    with pytest.raises(JobNotFoundError):
        store.purge_group(queued.id)
    with pytest.raises(JobActiveError):
        store.mark_purged(queued.id, owner=ALEX)


def test_fail_revoked_queued_and_queries(tmp_path: Path) -> None:
    store = _store(tmp_path)
    mine = store.enqueue(replace(new_v1_job(A, initial_prompt="secret"), owner=ALEX)).job
    theirs = store.enqueue(replace(new_v1_job(B), owner=SAM)).job
    op = store.enqueue(new_v1_job("c" * 64)).job
    assert store.running_count(ALEX) == 0
    failed = store.fail_revoked_queued(ALEX)
    assert [j.id for j in failed] == [mine.id]
    only = failed[0]
    assert only.status == "failed"
    assert only.error == REVOKED_JOB_ERROR
    assert only.purged_at is not None
    assert only.initial_prompt is None
    assert store.get(theirs.id).status == "queued"  # type: ignore[union-attr]
    assert store.get(op.id).status == "queued"  # type: ignore[union-attr]
    assert store.fail_revoked_queued(ALEX) == []
    # unpurged_finished and running_count filter by owner.
    claim = store.claim_next()
    assert claim is not None  # SAM's job, the oldest queued
    assert claim.job.id == theirs.id
    assert store.running_count(SAM) == 1
    assert store.running_count(ALEX) == 0
    assert store.unpurged_finished(SAM) == []
    store.complete(claim)
    assert [j.id for j in store.unpurged_finished(SAM)] == [theirs.id]
    assert store.unpurged_finished(ALEX) == []
    assert store.unpurged_finished(OPERATOR_OWNER) == []


def test_unversioned_mail_jobs_are_the_operators(tmp_path: Path) -> None:
    store = _store(tmp_path)
    job = store.enqueue(new_podcast_job("https://podcasts.apple.com/us/podcast/x/id1?i=2")).job
    assert job.owner == OPERATOR_OWNER


def test_fail_revoked_queued_clears_link(tmp_path: Path) -> None:
    from earmark.jobs import NewJob

    store = _store(tmp_path)
    link = NewJob(
        source="url",
        to=None,
        url="https://media.example.org/talk-42.mp3",
        delivery="none",
        owner=ALEX,
    )
    job = store.enqueue(link).job
    [failed] = store.fail_revoked_queued(ALEX)
    assert failed.id == job.id
    assert failed.url is None
    assert failed.title is None
    assert failed.purged_at is not None
    assert failed.status == "failed"
