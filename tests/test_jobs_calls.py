"""Call jobs in the job store: the table, the model rules, dedupe, purge groups and staging."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from earmark.api.app import create_app
from earmark.config import Settings
from earmark.db import APPLICATION_ID, MIGRATIONS, open_database
from earmark.jobs import (
    JobActiveError,
    JobNotFoundError,
    JobStore,
    NewJob,
    _call_dedupe_key,
    _v1_dedupe_key,
)
from earmark.models import DecodeOptions, Job, decode_key, v1_kind
from earmark.staging import Staging, upload_files
from tests.calls_env import make_call_job
from tests.factories import MutableClock, make_audio_job, make_job

A, B, C, D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


def _store(tmp_path: Path) -> tuple[JobStore, MutableClock]:
    clock = MutableClock()
    return JobStore(open_database(tmp_path / "earmark.db"), clock=clock), clock


def _call(
    near: str,
    far: str,
    *,
    prompt: str | None = None,
    language: str | None = None,
    harmonize: bool = True,
) -> NewJob:
    return NewJob(
        kind="call",
        source="upload",
        to=None,
        upload_file=f"{near[:32]}.wav",
        content_sha256=near,
        far_upload_file=f"{far[:32]}.wav",
        far_content_sha256=far,
        harmonize=harmonize,
        delivery="none",
        initial_prompt=prompt,
        language=language,
    )


def _transcription(sha: str, *, prompt: str | None = None, language: str | None = None) -> NewJob:
    return NewJob(
        source="upload",
        to=None,
        upload_file=f"{sha[:32]}.wav",
        content_sha256=sha,
        delivery="none",
        initial_prompt=prompt,
        language=language,
    )


def _finish(store: JobStore, job: Job) -> Job:
    """Claim the (only queued) job and complete it."""
    claim = store.claim_next()
    assert claim is not None
    assert claim.job.id == job.id
    return store.complete(claim)


# -- the table ---------------------------------------------------------------------------------


def _insert(conn: sqlite3.Connection, job_id: str, **extra: object) -> None:
    row: dict[str, object] = {
        "id": job_id,
        "kind": "ingest",
        "status": "queued",
        "source": "upload",
        "dedupe_key": "k-" + job_id,
        "run_after": "2026-01-01T00:00:00+00:00",
        "shared_at": "2026-01-01T00:00:00+00:00",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "upload_file": "1" * 32 + ".wav",
        "content_sha256": A,
        "delivery": "none",
    } | extra
    names = ", ".join(row)
    marks = ", ".join(f":{k}" for k in row)
    conn.execute(f"INSERT INTO jobs ({names}) VALUES ({marks})", row)  # noqa: S608


def test_migration_0007_keeps_rows(tmp_path: Path) -> None:
    path = tmp_path / "earmark.db"
    old = open_database(path, migrations=MIGRATIONS[:6])
    assert old.schema_version() == 6
    with old.connect() as conn:
        _insert(
            conn,
            "a" * 32,
            source="apple_podcasts",
            url="https://podcasts.apple.com/us/podcast/x/id1?i=2",
            recipient="you@example.org",
            instructions="keep me",
            upload_file=None,
            content_sha256=None,
            delivery="mail",
        )
        _insert(conn, "b" * 32, initial_prompt="prompt", language="en")
        _insert(
            conn,
            "c" * 32,
            kind="summary",
            upload_file="2" * 32 + ".json",
            content_sha256="3" * 64,
        )
        before = [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY seq")]
    db = open_database(path)
    assert db.identity() == (APPLICATION_ID, 8)
    with db.connect() as conn:
        after = [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY seq")]
        indexes = {r["name"] for r in conn.execute("PRAGMA index_list(jobs)")}
    assert indexes >= {"jobs_active_dedupe", "jobs_by_status", "jobs_by_dedupe"}
    assert len(after) == 3
    for old_row, new_row in zip(before, after, strict=True):
        assert new_row.pop("far_upload_file") is None
        assert new_row.pop("far_content_sha256") is None
        assert new_row.pop("harmonize") is None
        assert new_row.pop("owner") == "operator"
        assert new_row == old_row
    store = JobStore(db)
    jobs = [store.get(c * 32) for c in "abc"]
    assert [j.kind if j else None for j in jobs] == ["ingest", "ingest", "summary"]
    assert all(j is not None and j.harmonize is None for j in jobs)


def test_kind_and_harmonize_checks(tmp_path: Path) -> None:
    db = open_database(tmp_path / "earmark.db")
    with db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            _insert(conn, "a" * 32, kind="other")
        with pytest.raises(sqlite3.IntegrityError):
            _insert(conn, "b" * 32, kind="call", harmonize=2)
        _insert(conn, "c" * 32, kind="call", harmonize=0)
        _insert(conn, "d" * 32, kind="call", harmonize=1)
        assert conn.execute("SELECT harmonize FROM jobs ORDER BY seq").fetchall()[0][0] == 0


# -- the model ---------------------------------------------------------------------------------


def test_job_call_rules() -> None:
    good = make_call_job()
    assert good.kind == "call"
    assert v1_kind(good) == "call"
    data: dict[str, Any] = good.model_dump()
    breaks: list[dict[str, Any]] = [
        {"far_upload_file": None},
        {"far_content_sha256": None},
        {"harmonize": None},
        {"upload_file": None, "content_sha256": None},
        {"delivery": "mail", "to": "you@example.org"},
    ]
    for change in breaks:
        with pytest.raises(ValidationError):
            Job.model_validate(data | change)
    # another kind never has a far channel or harmonize
    others: list[dict[str, Any]] = [
        {"kind": "ingest", "far_upload_file": "2" * 32 + ".wav"},
        {"kind": "ingest", "far_content_sha256": B},
        {"kind": "ingest", "harmonize": True},
    ]
    for change in others:
        with pytest.raises(ValidationError, match="only a call job"):
            Job.model_validate(data | change)


def test_transcript_keys() -> None:
    options = DecodeOptions(initial_prompt="p", language="en")
    call = make_call_job(initial_prompt="p", language="en")
    assert call.transcript_keys() == (decode_key(A, options), decode_key(B, options))
    same = make_call_job(far_content_sha256=A, far_upload_file="3" * 32 + ".wav")
    assert same.transcript_keys() == (decode_key(A, DecodeOptions()),)
    transcription, _ = make_audio_job()
    assert transcription.transcript_keys() == ()  # a mail job
    delivery_free = make_call_job(
        kind="ingest", far_upload_file=None, far_content_sha256=None, harmonize=None
    )
    assert delivery_free.transcript_keys() == (decode_key(A, DecodeOptions()),)
    summary = Job.model_validate(
        delivery_free.model_dump() | {"kind": "summary", "upload_file": "4" * 32 + ".json"}
    )
    assert summary.transcript_keys() == ()
    assert make_job().transcript_keys() == ()


# -- enqueue and dedupe ------------------------------------------------------------------------


def test_call_dedupe_key_distinct() -> None:
    call = _call_dedupe_key(A, B, None, None, True)
    assert call != _v1_dedupe_key(A, None, None)
    assert call != _call_dedupe_key(B, A, None, None, True)  # swapped
    assert call != _call_dedupe_key(A, B, "p", None, True)
    assert call != _call_dedupe_key(A, B, None, "en", True)
    assert call != _call_dedupe_key(A, B, None, None, False)
    assert call == _call_dedupe_key(A, B, None, None, True)


def test_enqueue_call_round_trip_and_dedupe(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    first = store.enqueue(_call(A, B, prompt="p", harmonize=False))
    assert first.created
    job = store.get(first.job.id)
    assert job == first.job
    assert job is not None
    assert (job.far_upload_file, job.far_content_sha256, job.harmonize) == (
        B[:32] + ".wav",
        B,
        False,
    )
    assert store.enqueue(_call(A, B, prompt="p", harmonize=False)).job.id == job.id
    for other in (
        _call(A, B, prompt="p"),
        _call(B, A, prompt="p", harmonize=False),
        _call(A, C, prompt="p", harmonize=False),
        _call(A, B, harmonize=False),
        _call(A, B, prompt="p", language="en", harmonize=False),
    ):
        assert store.enqueue(other).created


@pytest.mark.parametrize(
    "change",
    [
        {"far_upload_file": None},
        {"far_content_sha256": None},
        {"harmonize": None},
        {"to": "you@example.org"},
        {"url": "https://x.example/a.mp3"},
        {"title": "t"},
        {"delivery": "mail"},
        {"source": "url"},
    ],
)
def test_enqueue_call_validates(tmp_path: Path, change: dict[str, Any]) -> None:
    store, _ = _store(tmp_path)
    with pytest.raises(ValueError, match="call job"):
        store.enqueue(replace(_call(A, B), **change))


def test_enqueue_refuses_call_fields_on_other_kinds(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    for change in ({"far_upload_file": "x.wav"}, {"far_content_sha256": B}, {"harmonize": True}):
        with pytest.raises(ValueError, match="only a call job"):
            store.enqueue(replace(_transcription(A), **change))


# -- the purge group ---------------------------------------------------------------------------


def test_mark_purged_transcriptions_same_as_before(tmp_path: Path) -> None:
    store, clock = _store(tmp_path)
    jobs = []
    for sha, prompt in ((A, "shared"), (A, "shared"), (A, "shared"), (A, "other")):
        clock.advance(1)
        # a distinct dedupe key for the three equal ones, as a finished one past the window
        job = store.enqueue(_transcription(sha, prompt=prompt)).job
        _finish(store, job)
        clock.advance(1000)
        jobs.append(job)
    assert len({j.id for j in jobs}) == 4
    purged = store.mark_purged(jobs[0].id)
    assert [j.id for j in purged] == [jobs[0].id, jobs[1].id, jobs[2].id]
    other = store.get(jobs[3].id)
    assert other is not None
    assert other.purged_at is None
    assert other.initial_prompt == "other"


def test_purge_group_read_only(tmp_path: Path) -> None:
    store, clock = _store(tmp_path)
    c1 = store.enqueue(_call(A, B)).job
    _finish(store, c1)
    clock.advance(1000)
    c2 = store.enqueue(_call(B, D)).job
    _finish(store, c2)
    clock.advance(1000)
    t = store.enqueue(_transcription(D)).job
    _finish(store, t)
    path = tmp_path / "earmark.db"
    store.checkpoint()
    before = path.read_bytes()
    group = store.purge_group(c1.id)
    assert path.read_bytes() == before
    assert group.job.id == c1.id
    assert [j.id for j in group.jobs] == [c1.id, c2.id, t.id]
    options = DecodeOptions()
    assert group.keys == {decode_key(sha, options) for sha in (A, B, D)}
    purged = store.mark_purged(c1.id)
    assert [j.id for j in purged] == [j.id for j in group.jobs]
    assert group.keys == frozenset(k for j in purged for k in j.transcript_keys())


def test_purge_group_states(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    queued = store.enqueue(_call(A, B)).job
    with pytest.raises(JobActiveError):
        store.purge_group(queued.id)
    with pytest.raises(JobNotFoundError):
        store.purge_group("0" * 32)
    with pytest.raises(JobNotFoundError):
        store.purge_group("not an id")
    _finish(store, queued)
    store.mark_purged(queued.id)
    group = store.purge_group(queued.id)
    assert (group.jobs, group.keys) == ((group.job,), frozenset())
    assert group.job.purged_at is not None


def test_purge_group_leaves_other_options_and_active_jobs(tmp_path: Path) -> None:
    store, clock = _store(tmp_path)
    call = store.enqueue(_call(A, B, language="en")).job
    _finish(store, call)
    clock.advance(1000)
    german = store.enqueue(_transcription(A, language="de")).job
    _finish(store, german)
    clock.advance(1000)
    waiting = store.enqueue(_call(A, C, language="en")).job  # queued: never in a group
    group = store.purge_group(call.id)
    assert [j.id for j in group.jobs] == [call.id]
    purged = store.mark_purged(call.id)
    assert [j.id for j in purged] == [call.id]
    again = store.get(waiting.id)
    assert again is not None
    assert (again.status, again.purged_at) == ("queued", None)
    other = store.get(german.id)
    assert other is not None
    assert other.purged_at is None


def test_purge_group_includes_a_skipped_channel_key(tmp_path: Path) -> None:
    # the group is a function of the rows: the key of a channel the worker skipped counts
    store, clock = _store(tmp_path)
    t = store.enqueue(_transcription(A)).job
    _finish(store, t)
    clock.advance(1000)
    call = store.enqueue(_call(A, B)).job
    _finish(store, call)
    assert [j.id for j in store.purge_group(call.id).jobs] == [call.id, t.id]


# -- staging -----------------------------------------------------------------------------------


def test_active_upload_files_include_far(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    queued = store.enqueue(_call(A, B)).job
    done = store.enqueue(_call(C, D)).job
    claim = store.claim_next()
    assert claim is not None
    assert claim.job.id == queued.id
    assert store.active_upload_files() == {
        queued.upload_file,
        queued.far_upload_file,
        done.upload_file,
        done.far_upload_file,
    }
    store.complete(claim)
    store.claim_next()
    assert store.active_upload_files() == {done.upload_file, done.far_upload_file}


def test_release_removes_both(tmp_path: Path) -> None:
    staging = Staging(tmp_path / "data")
    near = staging.stage_document(b"near", "wav")
    far = staging.stage_document(b"far", "wav")
    other = staging.stage_document(b"other", "wav")
    job = make_call_job(
        upload_file=near.name,
        content_sha256=near.sha256,
        far_upload_file=far.name,
        far_content_sha256=far.sha256,
    )
    assert upload_files(job) == (near.name, far.name)
    staging.release(job)
    assert sorted(p.name for p in staging.uploads_dir.iterdir()) == [other.name]
    assert upload_files(make_job()) == ()


def test_api_startup_sweep_keeps_queued_call_files(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    staging = Staging(tmp_path / "data")
    near = staging.stage_document(b"near", "wav")
    far = staging.stage_document(b"far", "wav")
    stray = staging.stage_document(b"stray", "wav")
    store.enqueue(
        NewJob(
            kind="call",
            source="upload",
            to=None,
            upload_file=near.name,
            content_sha256=near.sha256,
            far_upload_file=far.name,
            far_content_sha256=far.sha256,
            harmonize=True,
            delivery="none",
        )
    )
    settings = Settings(_env_file=None, api_token=SecretStr("t-1234"), data_dir=tmp_path / "data")
    create_app(settings, store=store)
    assert sorted(p.name for p in staging.uploads_dir.iterdir()) == sorted([near.name, far.name])
    assert stray.name not in {p.name for p in staging.uploads_dir.iterdir()}
