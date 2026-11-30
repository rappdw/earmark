"""A token for each person: two person tokens and the operator's, against the fakes."""

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr

from earmark.api.app import create_app
from earmark.api.auth import FORBIDDEN_DETAIL, UNAUTHORIZED_DETAIL
from earmark.api.routes import build_router
from earmark.api.v1 import API_V1_VERSION
from earmark.artifacts import ArtifactStore
from earmark.config import Settings
from earmark.db import MIGRATIONS, open_database
from earmark.jobs import JobStore
from earmark.models import DecodeOptions, content_key, decode_key
from earmark.staging import Staging
from earmark.tokens import REVOKED_JOB_ERROR, TokenStore
from earmark.v1_jobs import purge_owner_jobs
from tests.asgi_helpers import call_asgi
from tests.calls_env import call_env
from tests.factories import MutableClock
from tests.pipeline_env import BlockingTranscriber
from tests.summary_env import INSTRUCTIONS, TRANSCRIPT
from tests.v1_env import AUTH, TOKEN, V1Env, v1_env
from tests.wav_helpers import square, wav_bytes

SUMMARIES = {"llm_backend": "fake", "llm_model": "example-model"}


def loud(n: int = 0) -> bytes:
    return wav_bytes(square(8000 + n))


def _owner(v1: V1Env, label: str) -> str:
    with closing(sqlite3.connect(v1.data_dir / "earmark.db")) as conn:
        row = conn.execute(
            "SELECT owner FROM tokens WHERE label = ? ORDER BY seq DESC", (label,)
        ).fetchone()
    return str(row[0])


def _dir_exists(v1: V1Env, audio: bytes, owner: str, **options: Any) -> bool:
    from hashlib import sha256

    key = decode_key(sha256(audio).hexdigest(), DecodeOptions(owner=owner, **options))
    return v1.fakes.artifacts.decoded_dir(key).exists()


def _revoke(v1: V1Env, label: str, *, keep_jobs: bool = False) -> Any:
    tokens = TokenStore(v1.jobs.database)
    outcome = tokens.revoke(label, keep_jobs=keep_jobs)
    return [
        purge_owner_jobs(v1.jobs, v1.fakes.artifacts, Staging(v1.data_dir), p.owner)
        for p in outcome.purge
    ]


def _post_summary(v1: V1Env, headers: dict[str, str] | None = None, text: str = TRANSCRIPT) -> Any:
    body = json.dumps({"transcript": text, "instructions": INSTRUCTIONS})
    return v1.client.post(
        "/v1/summaries",
        content=body.encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )


# -- 6.1 ownership ------------------------------------------------------------------------


def test_each_token_sees_only_its_own_jobs(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        people = {"alex": v1.person("alex"), "sam": v1.person("sam"), "operator": AUTH}
        ids = {
            name: str(v1.post(payload=loud(i), headers=h).json()["job_id"])
            for i, (name, h) in enumerate(people.items())
        }
        v1.run_all()
        for me, headers in people.items():
            for owner, job_id in ids.items():
                got = v1.client.get(f"/v1/jobs/{job_id}", headers=headers)
                assert got.status_code == (200 if me == owner else 404), (me, owner)
                transcript = v1.transcript(job_id, headers=headers)
                assert transcript.status_code == (200 if me == owner else 404)


def test_other_persons_job_is_byte_identical_to_unknown(tmp_path: Path) -> None:
    with v1_env(tmp_path, settings_overrides=SUMMARIES) as v1:
        alex, sam = v1.person("alex"), v1.person("sam")
        done = str(v1.post(payload=loud(1), headers=alex).json()["job_id"])
        summary = str(_post_summary(v1, alex).json()["job_id"])
        v1.run_all()
        queued = str(v1.post(payload=loud(2), headers=alex).json()["job_id"])  # not run
        unknown = uuid.uuid4().hex

        def probe(job_id: str) -> list[tuple[int, bytes, list[tuple[str, str]]]]:
            out = []
            for method, path in (
                ("GET", f"/v1/jobs/{job_id}"),
                ("GET", f"/v1/jobs/{job_id}/transcript"),
                ("GET", f"/v1/jobs/{job_id}/transcript?format=text"),
                ("GET", f"/v1/jobs/{job_id}/summary"),
                ("DELETE", f"/v1/jobs/{job_id}"),
            ):
                r = v1.client.request(method, path, headers=sam)
                out.append((r.status_code, r.content, sorted(r.headers.items())))
            return out

        reference = probe(unknown)
        assert all(status == 404 for status, _, _ in reference)
        assert probe(done) == reference
        assert probe(summary) == reference
        assert probe(queued) == reference  # a DELETE of a queued job is 404, not 409
        assert v1.client.get(f"/v1/jobs/{done}", headers=alex).status_code == 200
        assert v1.client.get(f"/v1/jobs/{queued}", headers=alex).status_code == 200


def test_operator_is_one_person_on_v1(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")
        mine = v1.submit(payload=loud(1))
        theirs = str(v1.post(payload=loud(2), headers=alex).json()["job_id"])
        v1.run_all()
        assert v1.client.get(f"/v1/jobs/{theirs}").status_code == 404
        assert v1.client.get(f"/v1/jobs/{mine}", headers=alex).status_code == 404
        assert v1.client.get(f"/v1/jobs/{mine}").status_code == 200


def test_identical_uploads_make_two_jobs_and_two_transcriptions(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex, sam = v1.person("alex"), v1.person("sam")
        a = v1.post(payload=loud(1), headers=alex, initial_prompt="p", language="en").json()
        s = v1.post(payload=loud(1), headers=sam, initial_prompt="p", language="en").json()
        assert a["job_id"] != s["job_id"]
        v1.run_all()
        assert v1.fakes.transcriber.computed == 2
        a_owner, s_owner = _owner(v1, "alex"), _owner(v1, "sam")
        assert _dir_exists(v1, loud(1), a_owner, initial_prompt="p", language="en")
        assert _dir_exists(v1, loud(1), s_owner, initial_prompt="p", language="en")
        # A repeat by alex inside the window is alex's job again.
        again = v1.post(payload=loud(1), headers=alex, initial_prompt="p", language="en").json()
        assert again["job_id"] == a["job_id"]
        assert v1.run_all() == []


def test_identical_calls_and_summaries_per_person(tmp_path: Path) -> None:
    with call_env(tmp_path, settings_overrides=SUMMARIES) as v1:
        alex, sam = v1.person("alex"), v1.person("sam")
        near, far = loud(1), loud(2)
        a = v1.post_call(near, far, headers=alex).json()["job_id"]
        s = v1.post_call(near, far, headers=sam).json()["job_id"]
        assert a != s
        assert v1.post_call(near, far, headers=alex).json()["job_id"] == a
        v1.run_all()
        assert v1.fakes.transcriber.computed == 4  # two channels for each person
        sa, ss = _post_summary(v1, alex), _post_summary(v1, sam)
        assert sa.json()["job_id"] != ss.json()["job_id"]
        assert _post_summary(v1, alex).json()["job_id"] == sa.json()["job_id"]


def test_delete_leaves_the_other_persons_job(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        alex, sam = v1.person("alex"), v1.person("sam")
        audio = loud(1)
        a = str(v1.post(payload=audio, headers=alex).json()["job_id"])
        s = str(v1.post(payload=audio, headers=sam).json()["job_id"])
        v1.run_all()
        assert v1.client.delete(f"/v1/jobs/{a}", headers=alex).status_code == 200
        kept = v1.client.get(f"/v1/jobs/{s}", headers=sam).json()
        assert kept["purged_at"] is None
        assert v1.transcript(s, headers=sam).status_code == 200
        assert _dir_exists(v1, audio, _owner(v1, "sam"))
        assert not _dir_exists(v1, audio, _owner(v1, "alex"))


def test_delete_of_a_call_leaves_the_others_shared_audio(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        alex, sam = v1.person("alex"), v1.person("sam")
        near, far = loud(1), loud(2)
        call = v1.post_call(near, far, headers=alex).json()["job_id"]
        sams = str(v1.post(payload=near, headers=sam).json()["job_id"])
        v1.run_all()
        assert v1.client.delete(f"/v1/jobs/{call}", headers=alex).status_code == 200
        assert v1.client.get(f"/v1/jobs/{sams}", headers=sam).json()["purged_at"] is None
        assert v1.transcript(sams, headers=sam).status_code == 200


# -- 6.2 rotation and revocation -----------------------------------------------------------


def test_rotate_stops_old_token_keeps_jobs(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        tokens = TokenStore(v1.jobs.database)
        old = tokens.add("alex")
        job = str(v1.post(headers={"Authorization": f"Bearer {old}"}).json()["job_id"])
        v1.run_all()
        new = tokens.rotate("alex")
        assert (
            v1.client.get(f"/v1/jobs/{job}", headers={"Authorization": f"Bearer {old}"}).status_code
            == 401
        )
        fresh = {"Authorization": f"Bearer {new}"}
        assert v1.client.get(f"/v1/jobs/{job}", headers=fresh).status_code == 200
        assert v1.client.get("/v1/whoami", headers=fresh).json()["label"] == "alex"


def test_revoke_answers_401_like_a_wrong_token(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        tokens = TokenStore(v1.jobs.database)
        token = tokens.add("alex")
        headers = {"Authorization": f"Bearer {token}"}
        job = str(v1.post(headers=headers).json()["job_id"])
        v1.run_all()
        tokens.revoke("alex", keep_jobs=False)
        wrong = {"Authorization": "Bearer earmark_" + "x" * 43}
        for path in ("/v1/whoami", f"/v1/jobs/{job}"):
            a = v1.client.get(path, headers=headers)
            b = v1.client.get(path, headers=wrong)
            assert (a.status_code, a.content, a.headers["www-authenticate"]) == (
                b.status_code,
                b.content,
                b.headers["www-authenticate"],
            )
            assert a.status_code == 401
            assert a.json() == {"detail": UNAUTHORIZED_DETAIL}


def test_revoke_purges_finished_jobs(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        alex, sam = v1.person("alex"), v1.person("sam")
        t = str(v1.post(payload=loud(1), headers=alex).json()["job_id"])
        c = v1.post_call(loud(2), loud(3), headers=alex).json()["job_id"]
        op = v1.submit(payload=loud(1))
        sams = str(v1.post(payload=loud(1), headers=sam).json()["job_id"])
        v1.run_all()
        (result,) = _revoke(v1, "alex")
        assert (result.purged, result.failed_queued, result.running, result.errors) == (2, 0, 0, 0)
        for job_id in (t, c):
            job = v1.jobs.get(job_id)
            assert job is not None
            assert job.purged_at is not None
        owner = _owner(v1, "alex")
        for audio in (loud(1), loud(2), loud(3)):
            assert not _dir_exists(v1, audio, owner)
        assert v1.client.get(f"/v1/jobs/{op}").json()["purged_at"] is None
        assert v1.client.get(f"/v1/jobs/{sams}", headers=sam).json()["purged_at"] is None
        assert v1.transcript(op).status_code == 200
        assert v1.transcript(sams, headers=sam).status_code == 200


def test_revoke_fails_queued_jobs(tmp_path: Path) -> None:
    with call_env(tmp_path, settings_overrides=SUMMARIES) as v1:
        alex = v1.person("alex")
        ids = [
            str(v1.post(payload=loud(1), headers=alex, initial_prompt="secret").json()["job_id"]),
            str(v1.post_call(loud(2), loud(3), headers=alex).json()["job_id"]),
            str(_post_summary(v1, alex).json()["job_id"]),
        ]
        assert v1.uploads
        (result,) = _revoke(v1, "alex")
        assert (result.failed_queued, result.purged) == (3, 0)
        for job_id in ids:
            job = v1.jobs.get(job_id)
            assert job is not None
            assert job.status == "failed"
            assert job.error == REVOKED_JOB_ERROR
            assert job.purged_at is not None
            assert job.initial_prompt is None
        assert v1.uploads == []
        assert v1.env.worker.run_once() is None


def test_revoke_purges_a_running_job_when_it_ends(tmp_path: Path) -> None:
    seen: list[Any] = []
    holder: list[V1Env] = []

    def hook(backends: Any) -> Any:
        from dataclasses import replace

        def revoke() -> None:
            seen.extend(_revoke(holder[0], "alex"))

        return replace(backends, transcriber=BlockingTranscriber(backends.transcriber, revoke))

    with v1_env(tmp_path, backends_hook=hook) as v1:
        holder.append(v1)
        alex = v1.person("alex")
        job_id = str(v1.post(headers=alex).json()["job_id"])
        owner = _owner(v1, "alex")
        job = v1.run()
        assert job.id == job_id
        assert seen[0].running == 1
        final = v1.jobs.get(job_id)
        assert final is not None
        assert final.status == "done"
        assert final.purged_at is not None
        assert not _dir_exists(v1, _default_audio(), owner)


def _default_audio() -> bytes:
    from tests.multipart_helpers import audio

    return audio(64)


def test_revoke_keep_jobs_keeps_them(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        tokens = TokenStore(v1.jobs.database)
        token = tokens.add("alex")
        headers = {"Authorization": f"Bearer {token}"}
        job = str(v1.post(headers=headers).json()["job_id"])
        v1.run_all()
        assert _revoke(v1, "alex", keep_jobs=True) == []
        assert v1.client.get("/v1/whoami", headers=headers).status_code == 401
        stored = v1.jobs.get(job)
        assert stored is not None
        assert stored.purged_at is None
        owner = _owner(v1, "alex")
        assert _dir_exists(v1, _default_audio(), owner)
        v1.env.worker.run_once()  # the worker's sweep leaves kept jobs alone
        assert _dir_exists(v1, _default_audio(), owner)
        (result,) = _revoke(v1, "alex")
        assert result.purged == 1
        assert not _dir_exists(v1, _default_audio(), owner)


def test_readded_label_cannot_reach_old_jobs(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        tokens = TokenStore(v1.jobs.database)
        old = {"Authorization": f"Bearer {tokens.add('alex')}"}
        job = str(v1.post(headers=old).json()["job_id"])
        v1.run_all()
        _revoke(v1, "alex", keep_jobs=True)
        new = {"Authorization": f"Bearer {tokens.add('alex')}"}
        assert v1.client.get(f"/v1/jobs/{job}", headers=new).status_code == 404
        computed = v1.fakes.transcriber.computed
        again = str(v1.post(headers=new).json()["job_id"])
        assert again != job
        v1.run_all()
        assert v1.fakes.transcriber.computed == computed + 1


def test_token_changes_need_no_restart(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        tokens = TokenStore(v1.jobs.database)
        token = tokens.add("alex")  # after create_app
        headers = {"Authorization": f"Bearer {token}"}
        assert v1.client.get("/v1/whoami", headers=headers).status_code == 200
        job = str(v1.post(headers=headers).json()["job_id"])
        v1.run_all()
        tokens.revoke("alex", keep_jobs=False)
        assert v1.client.get("/v1/whoami", headers=headers).status_code == 401
        v1.env.worker.run_once()  # a worker built before the token swept the owner
        stored = v1.jobs.get(job)
        assert stored is not None
        assert stored.purged_at is not None


# -- 6.3 the 403 and the middleware ----------------------------------------------------------


def _unversioned_routes(v1: V1Env) -> list[tuple[str, str]]:
    router = build_router(
        create_app_intake(v1), artifacts=v1.fakes.artifacts, max_upload_bytes=1024
    )
    found: list[tuple[str, str]] = []
    for route in router.routes:
        assert isinstance(route, APIRoute)
        if route.path.startswith("/v1") or route.path == "/healthz":
            continue
        found.extend((m, route.path) for m in sorted(route.methods or ()))
    return found


def create_app_intake(v1: V1Env) -> Any:
    from earmark.recipients import RecipientPolicy
    from earmark.submission import Intake

    return Intake(v1.jobs, RecipientPolicy(allow_all=True, addresses=frozenset()), v1.env.staging)


def test_person_token_403_on_every_unversioned_route(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")
        routes = _unversioned_routes(v1)
        assert {("POST", "/transcriptions"), ("GET", "/jobs"), ("GET", "/jobs/{job_id}")} <= set(
            routes
        )
        assert ("GET", "/jobs/{job_id}/transcript") in routes
        for method, path in routes:
            url = path.replace("{job_id}", uuid.uuid4().hex)
            response = v1.client.request(method, url, headers=alex)
            assert response.status_code == 403, (method, path)
            assert response.json() == {"detail": FORBIDDEN_DETAIL}
        assert v1.client.get("/nonexistent", headers=alex).status_code == 403


def test_403_reads_no_body(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")

        def boom(n: int) -> None:
            raise AssertionError("the body was read")

        result = call_asgi(
            v1.client.app, path="/transcriptions", headers=alex, chunks=[b"x"], on_receive=boom
        )
        assert result.status == 403
        assert result.receive_calls == 0


def test_healthz_needs_no_token(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")
        assert v1.client.get("/healthz", headers={"Authorization": ""}).status_code == 200
        assert v1.client.get("/healthz", headers=alex).status_code == 200


def test_person_token_on_v1_routes_is_not_403(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")
        assert v1.client.get("/v1/whoami", headers=alex).status_code == 200
        assert v1.client.get("/v1/x", headers=alex).status_code == 404


def test_whoami_person_label(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        response = v1.client.get("/v1/whoami", headers=v1.person("alex"))
        assert response.json() == {"label": "alex", "api_version": "1.3"}
        assert API_V1_VERSION == "1.3"
        assert response.headers["Cache-Control"] == "no-store"
        assert v1.client.get("/v1/whoami").json()["label"] == "operator"


def test_auth_store_error_is_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")

        def broken(self: TokenStore, token: str) -> None:
            raise sqlite3.OperationalError("database is locked: SECRET-SQL")

        monkeypatch.setattr(TokenStore, "lookup", broken)
        response = v1.client.get("/v1/whoami", headers=alex)
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "5"
        assert response.json() == {"detail": "the job store is unavailable; try again shortly"}
        assert v1.client.get("/v1/whoami").status_code == 200  # the operator needs no lookup


def test_wrong_and_malformed_tokens_never_touch_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with v1_env(tmp_path) as v1:
        calls: list[str] = []
        original = TokenStore.lookup

        def spy(self: TokenStore, token: str) -> Any:
            calls.append(token)
            return original(self, token)

        monkeypatch.setattr(TokenStore, "lookup", spy)
        for bad in ("nope", "earmark_short", "earmark_" + "a" * 44):
            response = v1.client.get("/v1/whoami", headers={"Authorization": f"Bearer {bad}"})
            assert response.status_code == 401
        assert len(calls) == 3  # the middleware asks; the store itself skips the database
        with closing(sqlite3.connect(v1.data_dir / "earmark.db")) as conn:
            assert conn.execute("SELECT count(*) FROM tokens").fetchone()[0] == 0


# -- 6.6 and 6.8 ----------------------------------------------------------------------------


def test_unversioned_routes_hide_person_jobs(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")
        theirs = str(v1.post(payload=loud(1), headers=alex).json()["job_id"])
        mine = v1.submit(payload=loud(2))
        v1.run_all()
        listed = [j["id"] for j in v1.client.get("/jobs").json()["jobs"]]
        assert mine in listed
        assert theirs not in listed
        for path in (f"/jobs/{theirs}", f"/jobs/{theirs}/transcript"):
            response = v1.client.get(path)
            assert response.status_code == 404
            assert response.json() == {"detail": "job not found"}
        assert v1.client.get(f"/jobs/{mine}").status_code == 200


def test_step39_data_stays_readable(tmp_path: Path) -> None:
    """A schema 7 database with step 39 rows works unchanged: no file moves."""
    import hashlib

    from earmark.models import Segment, Transcript

    data = tmp_path / "data"
    path = data / "earmark.db"
    clock = MutableClock()
    old = open_database(path, migrations=MIGRATIONS[:7])
    sha_t, sha_n, sha_f = (hashlib.sha256(x).hexdigest() for x in (b"t", b"n", b"f"))
    now = clock().isoformat(timespec="microseconds")
    ids = ("1" * 32, "2" * 32)
    with old.transaction() as conn:
        for job_id, kind, up, sha, far_up, far_sha, harm in (
            (ids[0], "ingest", "a" * 32 + ".mp3", sha_t, None, None, None),
            (ids[1], "call", "b" * 32 + ".wav", sha_n, "c" * 32 + ".wav", sha_f, 1),
        ):
            conn.execute(
                """
                INSERT INTO jobs (id, kind, status, stage, source, dedupe_key, attempts,
                                  run_after, warnings, shared_at, created_at, updated_at,
                                  upload_file, content_sha256, delivery, far_upload_file,
                                  far_content_sha256, harmonize, episode_key)
                VALUES (?, ?, 'done', 'transcribe', 'upload', ?, 1, ?, '[]', ?, ?, ?, ?, ?,
                        'none', ?, ?, ?, ?)
                """,
                (
                    job_id,
                    kind,
                    job_id,
                    now,
                    now,
                    now,
                    now,
                    up,
                    sha,
                    far_up,
                    far_sha,
                    harm,
                    content_key(sha),
                ),
            )
    artifacts = ArtifactStore(data)

    def write(sha: str) -> str:
        payload = json.dumps(["v1", sha, None, None], ensure_ascii=False, separators=(",", ":"))
        dkey = hashlib.sha256(payload.encode()).hexdigest()[:20]
        artifacts.write_decoded(
            dkey,
            Transcript(
                episode_key=content_key(sha),
                language="en",
                duration_s=1.0,
                model="fake",
                segments=(Segment(start=0.0, end=1.0, text="old"),),
                asr_profile="fake",
            ),
        )
        return dkey

    keys = [write(sha_t), write(sha_n), write(sha_f)]
    settings = Settings(_env_file=None, api_token=SecretStr(TOKEN), data_dir=data)
    store = JobStore(open_database(path), clock=clock)
    with TestClient(create_app(settings, store=store), headers=AUTH) as client:
        for job_id in ids:
            job = store.get(job_id)
            assert job is not None
            assert job.owner == "operator"
            assert client.get(f"/v1/jobs/{job_id}").status_code == 200, job_id
        assert client.get(f"/v1/jobs/{ids[0]}/transcript").status_code == 200
        assert all(artifacts.decoded_dir(k).exists() for k in keys)
        assert client.delete(f"/v1/jobs/{ids[1]}").status_code == 200
        assert not artifacts.decoded_dir(keys[1]).exists()
        assert not artifacts.decoded_dir(keys[2]).exists()
        assert artifacts.decoded_dir(keys[0]).exists()
        assert client.delete(f"/v1/jobs/{ids[0]}").status_code == 200
        assert not artifacts.decoded_dir(keys[0]).exists()
