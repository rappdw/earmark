"""POST /v1/calls, GET /v1/whoami and the call jobs, over the real app, worker and fakes."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from earmark.api.auth import (
    OPERATOR_LABEL,
    TOKEN_LABEL_STATE,
    UNAUTHORIZED_DETAIL,
    BearerAuthMiddleware,
)
from earmark.api.schemas import job_view
from earmark.api.upload import EMPTY_FILE, NOT_AUDIO, ONE_FILE_NAMED, UNKNOWN_FIELD, too_large
from earmark.api.v1 import API_V1_VERSION
from earmark.artifacts import ArtifactStore
from earmark.cli import _job_lines
from earmark.errors import TransientError
from earmark.models import DecodeOptions, Episode, Segment, Transcript, decode_key
from earmark.pipeline.stages import Backends
from earmark.transcribe.base import NoSpeechError, UnusableAudioError
from earmark.transcripts import V1_ELSEWHERE
from earmark.v1_jobs import (
    CALL_ONLY_MULTIPART,
    DELETE_FAILED,
    NOT_A_SUMMARY_CALL,
    PURGED,
    V1_FAILED,
    V1_GONE,
    V1_UNREADABLE,
)
from tests.asgi_helpers import call_asgi
from tests.calls_env import CallEnv, call_env, key, scripted
from tests.multipart_helpers import Part, content_type, multipart_body, split
from tests.v1_env import AUTH, TOKEN
from tests.wav_helpers import silence, square, wav_bytes

NEAR = wav_bytes(square(16384))  # -6.0 dBFS
FAR = wav_bytes(square(8192))  # -12.0 dBFS
NEAR_SEGMENTS = (
    Segment(start=0.0, end=4.0, text="Good morning, everyone."),
    Segment(start=4.3, end=8.4, text="so the migration lands on Friday"),
)
FAR_SEGMENTS = (
    Segment(start=4.2, end=8.5, text="So the migration lands on Friday."),
    Segment(start=8.6, end=12.0, text="Great, see you then."),
)
ALLOWED = "near, far, initial_prompt, language, harmonize"


def loud(n: int = 0) -> bytes:
    """A distinct loud channel: each n is other bytes (and so another cache key)."""
    return wav_bytes(square(8000 + n))


class Recorder:
    """Wraps the transcriber, recording the episode key of every cached and transcribe call."""

    def __init__(self) -> None:
        self.inner: Any = None
        self.cached_keys: list[str] = []
        self.transcribe_keys: list[str] = []
        self.fail_on: dict[int, Exception] = {}  # the nth transcribe call (1-based)

    def cached(
        self, episode: Episode, options: DecodeOptions | None = None, /
    ) -> Transcript | None:
        self.cached_keys.append(episode.key)
        found: Transcript | None = self.inner.cached(episode, options)
        return found

    def transcribe(
        self, episode: Episode, audio: Path, options: DecodeOptions | None = None, /
    ) -> Transcript:
        self.transcribe_keys.append(episode.key)
        failure = self.fail_on.get(len(self.transcribe_keys))
        if failure is not None:
            raise failure
        done: Transcript = self.inner.transcribe(episode, audio, options)
        return done

    def hook(self, backends: Backends) -> Backends:
        self.inner = backends.transcriber
        return replace(backends, transcriber=self)


def _prompt_in_db(v1: CallEnv, job_id: str) -> str | None:
    with closing(sqlite3.connect(v1.data_dir / "earmark.db")) as conn:
        row = conn.execute("SELECT initial_prompt FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return None if row is None else row[0]


def _example_env(tmp_path: Path, rec: Recorder | None = None, **kwargs: Any) -> Any:
    fakes = scripted(tmp_path / "data", near=(NEAR, NEAR_SEGMENTS), far=(FAR, FAR_SEGMENTS))
    hook = None if rec is None else rec.hook
    return call_env(tmp_path, fakes=fakes, backends_hook=hook, **kwargs)


# -- 6.3 end to end ---------------------------------------------------------------------------


def test_call_end_to_end(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        posted = v1.post_call(NEAR, FAR)
        assert posted.status_code == 202
        job_id = posted.json()["job_id"]
        assert posted.json() == {"job_id": job_id, "status": "queued"}
        assert posted.headers["Location"] == f"/v1/jobs/{job_id}"
        queued = v1.client.get(f"/v1/jobs/{job_id}").json()
        assert (queued["kind"], queued["status"], queued["language"]) == ("call", "queued", None)
        assert v1.run().status == "done"
        view = v1.client.get(f"/v1/jobs/{job_id}").json()
        assert (view["kind"], view["status"], view["stage"]) == ("call", "done", "transcribe")
        assert (view["duration_s"], view["language"]) == (12.0, "en")

        served = v1.transcript(job_id)
        assert served.status_code == 200
        assert served.headers["Cache-Control"] == "no-store"
        assert served.headers["content-type"].startswith("application/json")
        body = json.loads(served.text)
        assert list(body) == [
            "job_id",
            "language",
            "duration_s",
            "segments",
            "warnings",
            "channels",
            "harmonize",
        ]
        assert body["segments"] == [
            {"start": 0.0, "end": 4.0, "text": "Good morning, everyone.", "channel": "near"},
            {
                "start": 4.2,
                "end": 8.5,
                "text": "So the migration lands on Friday.",
                "channel": "far",
            },
            {"start": 8.6, "end": 12.0, "text": "Great, see you then.", "channel": "far"},
        ]
        assert body["channels"] == {
            "near": {
                "status": "transcribed",
                "reason": None,
                "language": "en",
                "duration_s": 8.4,
                "peak_dbfs": -6.0,
            },
            "far": {
                "status": "transcribed",
                "reason": None,
                "language": "en",
                "duration_s": 12.0,
                "peak_dbfs": -12.0,
            },
        }
        assert body["harmonize"] == {"enabled": True, "dropped": 1}
        assert body["warnings"] == []
        assert (body["job_id"], body["language"], body["duration_s"]) == (job_id, "en", 12.0)

        text = v1.transcript(job_id, "text")
        assert text.status_code == 200
        assert text.headers["Cache-Control"] == "no-store"
        assert text.headers["content-type"].startswith("text/plain")
        assert text.text == (
            "[00:00:00] near: Good morning, everyone.\n"
            "[00:00:04] far: So the migration lands on Friday.\n"
            "[00:00:08] far: Great, see you then.\n"
        )
        assert v1.uploads == []  # both staged files released


def test_call_harmonize_false_reuses_channel_transcripts(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        first = v1.submit_call(NEAR, FAR)
        v1.run()
        assert v1.fakes.transcriber.computed == 2
        second = v1.submit_call(NEAR, FAR, harmonize="false")
        assert second != first
        assert v1.run().status == "done"
        assert v1.fakes.transcriber.computed == 2  # nothing transcribed again
        body = v1.transcript(second).json()
        assert len(body["segments"]) == 4
        assert body["harmonize"] == {"enabled": False, "dropped": 0}
        assert "so the migration lands on Friday" in [s["text"] for s in body["segments"]]
        assert len(v1.transcript(first).json()["segments"]) == 3


def test_call_harmonize_values(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        expected = {"TRUE": True, "False": False, " true ": True, "false": False}
        for i, (value, wanted) in enumerate(expected.items()):
            job_id = v1.submit_call(loud(i), loud(100 + i), harmonize=value)
            job = v1.jobs.get(job_id)
            assert job is not None
            assert job.harmonize is wanted
        absent = v1.jobs.get(v1.submit_call(loud(50), loud(51)))
        assert absent is not None
        assert absent.harmonize is True


def test_call_channels_run_near_then_far(tmp_path: Path) -> None:
    rec = Recorder()
    with _example_env(tmp_path, rec) as v1:
        v1.submit_call(NEAR, FAR)
        v1.run()
    assert rec.transcribe_keys == [key(NEAR), key(FAR)]
    assert rec.cached_keys == [key(NEAR), key(FAR)]


def test_call_shares_cache_with_transcriptions(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        v1.submit(payload=NEAR, filename="near.wav", content_type="audio/wav")
        v1.run()
        assert v1.fakes.transcriber.computed == 1
        call = v1.submit_call(NEAR, FAR)
        v1.run()
        assert v1.fakes.transcriber.computed == 2  # only far
        assert v1.transcript(call).status_code == 200
        v1.submit(payload=FAR, filename="far.wav", content_type="audio/wav")
        v1.run()
        assert v1.fakes.transcriber.computed == 2  # the call already made it


def test_call_language_rules(tmp_path: Path) -> None:
    fakes = scripted(
        tmp_path / "data",
        near=(NEAR, NEAR_SEGMENTS),
        far=(FAR, FAR_SEGMENTS),
        languages={NEAR: "en", FAR: "de"},
    )
    other_near, other_far = loud(1), loud(2)
    with call_env(tmp_path, fakes=fakes) as v1:
        mixed = v1.submit_call(NEAR, FAR)
        assert v1.client.get(f"/v1/jobs/{mixed}").json()["language"] is None
        v1.run()
        assert v1.client.get(f"/v1/jobs/{mixed}").json()["language"] is None
        channels = v1.transcript(mixed).json()["channels"]
        assert (channels["near"]["language"], channels["far"]["language"]) == ("en", "de")
        same = v1.submit_call(other_near, other_far)  # the fake's default, en, for both
        v1.run()
        assert v1.client.get(f"/v1/jobs/{same}").json()["language"] == "en"
        requested = v1.submit_call(NEAR, FAR, language="fr")
        assert v1.client.get(f"/v1/jobs/{requested}").json()["language"] == "fr"
        v1.run()
        done = v1.client.get(f"/v1/jobs/{requested}").json()
        assert done["language"] == "fr"
        assert v1.transcript(requested).json()["language"] == "fr"


def test_call_no_speech_channel(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        v1.fakes.transcriber.fail_next(NoSpeechError("no speech found in x.wav"))
        job_id = v1.submit_call(NEAR, FAR)
        assert v1.run().status == "done"
        body = v1.transcript(job_id).json()
        assert body["channels"]["near"] == {
            "status": "transcribed",
            "reason": None,
            "language": None,
            "duration_s": None,
            "peak_dbfs": -6.0,
        }
        assert body["warnings"] == ["no speech found on the near channel"]
        assert {s["channel"] for s in body["segments"]} == {"far"}
        assert body["duration_s"] == 12.0
        job = v1.jobs.get(job_id)
        assert job is not None
        assert "no speech found on the near channel" in job.warnings
        text = v1.transcript(job_id, "text").text
        assert "near:" not in text


def test_call_no_speech_anywhere_fails(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        v1.fakes.transcriber.fail_next(NoSpeechError("no speech found in x.wav"))
        job_id = v1.submit_call(wav_bytes(silence()), loud())
        job = v1.run()
        assert (job.id, job.status) == (job_id, "failed")
        assert job.error is not None
        assert job.error.startswith("far channel: no speech found")


def test_call_transient_far_retries_with_near_cached(tmp_path: Path) -> None:
    rec = Recorder()
    rec.fail_on = {2: TransientError("far hiccup")}
    with _example_env(tmp_path, rec) as v1:
        job_id = v1.submit_call(NEAR, FAR)
        assert v1.run().status == "queued"  # near was transcribed, far failed
        assert v1.fakes.transcriber.computed == 1
        v1.clock.advance(3600)
        done = v1.run()
        assert (done.id, done.status) == (job_id, "done")
        assert v1.fakes.transcriber.computed == 2
        assert v1.transcript(job_id).json()["harmonize"]["dropped"] == 1
    assert rec.transcribe_keys == [key(NEAR), key(FAR), key(FAR)]  # near came from the cache


def test_call_summary_route_409(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        job_id = v1.submit_call(NEAR, FAR)
        v1.run()
        response = v1.client.get(f"/v1/jobs/{job_id}/summary")
        assert response.status_code == 409
        assert response.json() == {"detail": NOT_A_SUMMARY_CALL}


def test_call_unversioned_transcript_route_409(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        job_id = v1.submit_call(NEAR, FAR)
        v1.run()
        response = v1.client.get(f"/jobs/{job_id}/transcript")
        assert response.status_code == 409
        assert response.json() == {"detail": V1_ELSEWHERE}


def test_call_transcript_states(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        queued = v1.submit_call(NEAR, FAR)
        early = v1.transcript(queued)
        assert (early.status_code, early.json()["detail"]) == (
            409,
            "this job has no transcript yet; it is queued",
        )
        v1.run()
        options = DecodeOptions()
        near_key = decode_key(sha256(NEAR).hexdigest(), options)
        artifacts: ArtifactStore = v1.fakes.artifacts
        saved = artifacts.decoded_json_path(near_key).read_bytes()
        artifacts.decoded_json_path(near_key).write_text("{not json", encoding="utf-8")
        corrupt = v1.transcript(queued)
        assert (corrupt.status_code, corrupt.json()["detail"]) == (500, V1_UNREADABLE)
        artifacts.decoded_json_path(near_key).write_bytes(saved)
        assert v1.transcript(queued).status_code == 200
        artifacts.remove_decoded(near_key)
        gone = v1.transcript(queued)
        assert (gone.status_code, gone.json()["detail"]) == (410, V1_GONE)
        assert v1.transcript(queued, "text").status_code == 410
        # a failed call has no transcript
        failed = v1.submit_call(NEAR, b"ID3" + bytes(64))
        assert v1.run().status == "failed"
        refused = v1.transcript(failed)
        assert (refused.status_code, refused.json()["detail"]) == (409, V1_FAILED)


def test_call_lists_in_cli(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        job_id = v1.submit_call(NEAR, FAR)
        job = v1.jobs.get(job_id)
        assert job is not None
        view = job_view(job)
        assert view.kind == "call"
        line = _job_lines(view)[0]
        assert line.split("  ")[-1] == "call"


# -- 6.2 the silence skip, with generated audio -----------------------------------------------


def _skipped_case(tmp_path: Path, near: bytes, far: bytes) -> tuple[dict[str, Any], Recorder]:
    rec = Recorder()
    with call_env(tmp_path, backends_hook=rec.hook) as v1:
        job_id = v1.submit_call(near, far)
        assert v1.run().status == "done"
        return v1.transcript(job_id).json(), rec


def test_call_near_silent_is_skipped(tmp_path: Path) -> None:
    near, far = wav_bytes(square(3)), wav_bytes(square(8192))
    body, rec = _skipped_case(tmp_path, near, far)
    assert body["channels"]["near"] == {
        "status": "skipped",
        "reason": "silent (peak -80.8 dB)",
        "language": None,
        "duration_s": None,
        "peak_dbfs": -80.8,
    }
    assert body["channels"]["far"]["status"] == "transcribed"
    assert body["channels"]["far"]["peak_dbfs"] == -12.0
    assert rec.cached_keys == [key(far)]
    assert rec.transcribe_keys == [key(far)]
    assert body["segments"]
    assert {s["channel"] for s in body["segments"]} == {"far"}


def test_call_far_silent_is_skipped(tmp_path: Path) -> None:
    near, far = wav_bytes(square(8192)), wav_bytes(square(3))
    body, rec = _skipped_case(tmp_path, near, far)
    assert body["channels"]["far"]["reason"] == "silent (peak -80.8 dB)"
    assert body["channels"]["near"]["status"] == "transcribed"
    assert rec.cached_keys == rec.transcribe_keys == [key(near)]
    assert {s["channel"] for s in body["segments"]} == {"near"}


def test_call_both_silent_transcribes_both(tmp_path: Path) -> None:
    near, far = wav_bytes(square(3)), wav_bytes(square(6))
    body, rec = _skipped_case(tmp_path, near, far)
    assert [body["channels"][c]["reason"] for c in ("near", "far")] == [None, None]
    assert [body["channels"][c]["status"] for c in ("near", "far")] == ["transcribed"] * 2
    assert [body["channels"][c]["peak_dbfs"] for c in ("near", "far")] == [-80.8, -74.7]
    assert rec.transcribe_keys == [key(near), key(far)]


def test_call_digital_zero(tmp_path: Path) -> None:
    near, far = wav_bytes(silence()), wav_bytes(square(8192))
    body, rec = _skipped_case(tmp_path, near, far)
    assert body["channels"]["near"]["reason"] == "silent (no signal)"
    assert body["channels"]["near"]["peak_dbfs"] is None
    assert key(near) not in rec.cached_keys + rec.transcribe_keys


def test_call_threshold_edges(tmp_path: Path) -> None:
    body, _ = _skipped_case(tmp_path, wav_bytes(square(10)), FAR)
    assert body["channels"]["near"]["status"] == "skipped"
    assert body["channels"]["near"]["peak_dbfs"] == -70.3
    other = tmp_path / "other"
    body, _ = _skipped_case(other, wav_bytes(square(11)), FAR)
    assert body["channels"]["near"]["status"] == "transcribed"
    assert body["channels"]["near"]["peak_dbfs"] == -69.5


def test_call_peaks_measured_on_cache_hit(tmp_path: Path) -> None:
    with _example_env(tmp_path, no_dedupe=True) as v1:
        v1.submit_call(NEAR, FAR)
        v1.run()
        assert len(v1.fakes.meter.calls) == 2
        v1.submit_call(NEAR, FAR)
        v1.run()
        assert len(v1.fakes.meter.calls) == 4  # measured again, though both were cached
        assert v1.fakes.transcriber.computed == 2
        assert [c.max_seconds for c in v1.fakes.meter.calls] == [300.0] * 4


def test_call_decode_failure_fails_job(tmp_path: Path) -> None:
    rec = Recorder()
    with call_env(tmp_path, backends_hook=rec.hook) as v1:
        job_id = v1.submit_call(NEAR, b"ID3" + bytes(64))
        job = v1.run()
        assert (job.id, job.status) == (job_id, "failed")
        assert job.error is not None
        assert job.error.startswith("far channel: could not decode")
        assert v1.uploads == []
    assert rec.cached_keys == rec.transcribe_keys == []


def test_call_transcriber_decode_failure_fails_job(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        v1.fakes.transcriber.fail_next(UnusableAudioError("could not decode x.wav: bad"))
        v1.submit_call(NEAR, FAR)
        job = v1.run()
        assert job.status == "failed"
        assert job.error == "near channel: could not decode x.wav: bad"


def test_call_without_a_meter_fails_permanently(tmp_path: Path) -> None:
    from earmark.transcribe.levels import METER_MISSING

    def hook(backends: Backends) -> Backends:
        return replace(backends, meter=None)

    with call_env(tmp_path, backends_hook=hook) as v1:
        v1.submit_call(NEAR, FAR)
        job = v1.run()
        assert (job.status, job.error) == ("failed", METER_MISSING)


def test_call_missing_or_changed_staged_file_fails(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        v1.submit_call(NEAR, FAR)
        job = v1.jobs.list_recent()[0]
        assert job.far_upload_file is not None
        (v1.data_dir / "uploads" / job.far_upload_file).write_bytes(b"changed")
        failed = v1.run()
        assert failed.error == "the uploaded far audio changed after it was received"
        v1.submit_call(loud(1), loud(2))
        second = v1.jobs.list_recent()[0]
        assert second.upload_file is not None
        (v1.data_dir / "uploads" / second.upload_file).unlink()
        assert v1.run().error == "the uploaded near audio is missing; upload it again"


# -- 6.4 validation ---------------------------------------------------------------------------

REFUSALS: list[tuple[str, int, str]] = [
    ("json", 415, CALL_ONLY_MULTIPART),
    ("no near", 422, ONE_FILE_NAMED.format(name="near")),
    ("no far", 422, ONE_FILE_NAMED.format(name="far")),
    ("neither", 422, ONE_FILE_NAMED.format(name="near")),
    ("two near", 422, ONE_FILE_NAMED.format(name="near")),
    ("two far", 422, ONE_FILE_NAMED.format(name="far")),
    ("file field", 422, UNKNOWN_FIELD.format(name="file", allowed=ALLOWED)),
    ("to field", 422, UNKNOWN_FIELD.format(name="to", allowed=ALLOWED)),
    ("harmonize yes", 422, "harmonize must be 'true' or 'false'"),
    ("harmonize empty", 422, "harmonize must be 'true' or 'false'"),
    ("harmonize 1", 422, "harmonize must be 'true' or 'false'"),
    ("harmonize twice", 422, "field 'harmonize' is given more than once"),
    ("harmonize file", 422, "field 'harmonize' must be a text field"),
    ("near text", 415, NOT_AUDIO),
    ("far text", 415, NOT_AUDIO),
    ("empty far", 422, EMPTY_FILE),
    ("long prompt", 422, "initial_prompt is too long (at most 1000 characters)"),
    (
        "bad language",
        422,
        "language must be a Whisper language code such as 'en'; "
        "leave it out to detect the language",
    ),
]


def _refused(v1: CallEnv, case: str) -> Any:
    if case == "json":
        return v1.client.post("/v1/calls", json={"near": "x"})
    if case == "no near":
        return v1.post_call(None, FAR)
    if case == "no far":
        return v1.post_call(NEAR, None)
    if case == "neither":
        return v1.client.post(
            "/v1/calls",
            content=multipart_body([Part("language", "en")]),
            headers={"Content-Type": content_type()},
        )
    if case == "two near":
        return v1.post_call(NEAR, FAR, extra_files=[("near", NEAR)])
    if case == "two far":
        return v1.post_call(NEAR, FAR, extra_files=[("far", FAR)])
    if case == "file field":
        return v1.post_call(NEAR, FAR, extra_files=[("file", NEAR)])
    if case == "to field":
        return v1.post_call(NEAR, FAR, to="you@example.org")
    if case.startswith("harmonize ") and case != "harmonize twice" and case != "harmonize file":
        value = {"harmonize yes": "yes", "harmonize empty": "", "harmonize 1": "1"}[case]
        return v1.post_call(NEAR, FAR, harmonize=value)
    if case == "harmonize twice":
        return v1.post_call(NEAR, FAR, harmonize=["true", "false"])
    if case == "harmonize file":
        return v1.post_call(NEAR, FAR, extra_files=[("harmonize", b"true")])
    if case == "near text":
        return v1.post_call(b"hello", FAR, near_name="notes.txt", content_type="text/plain")
    if case == "far text":
        return v1.post_call(NEAR, b"hello", far_name="notes.txt", far_content_type="text/plain")
    if case == "empty far":
        return v1.post_call(NEAR, b"")
    if case == "long prompt":
        return v1.post_call(NEAR, FAR, initial_prompt="x" * 1001)
    if case == "bad language":
        return v1.post_call(NEAR, FAR, language="xx")
    raise AssertionError(case)


@pytest.mark.parametrize(("case", "status", "detail"), REFUSALS, ids=[r[0] for r in REFUSALS])
def test_call_refusals(tmp_path: Path, case: str, status: int, detail: str) -> None:
    with call_env(tmp_path) as v1:
        response = _refused(v1, case)
        assert response.status_code == status, response.text
        assert response.json() == {"detail": detail}
        assert v1.uploads == []
        assert v1.jobs.list_recent() == []


def test_call_each_file_capped(tmp_path: Path) -> None:
    cap = 2048
    with call_env(tmp_path, max_upload_bytes=cap) as v1:
        over = b"R" * (cap + 1)
        exact = b"R" * cap
        for near, far in ((over, exact), (exact, over)):
            refused = v1.post_call(near, far)
            assert refused.status_code == 413
            assert refused.json() == {"detail": too_large(cap).detail}
            assert v1.uploads == []
        # both files at the cap: the cap is per file, and the body limit is doubled
        accepted = v1.post_call(exact, b"S" * cap)
        assert accepted.status_code == 202, accepted.text
        assert len(v1.uploads) == 2


def test_call_declared_length_over_limit(tmp_path: Path) -> None:
    cap = 2048
    with call_env(tmp_path, max_upload_bytes=cap) as v1:
        limit = 2 * cap + 128 * 1024
        result = call_asgi(
            v1.client.app,
            path="/v1/calls",
            headers={
                "Content-Type": content_type(),
                "Content-Length": str(limit + 1),
                **AUTH,
            },
            chunks=[b"x" * 100],
        )
        assert result.status == 413
        assert result.json() == {"detail": too_large(cap).detail}
        assert result.receive_calls == 0  # the body was never read
        assert v1.uploads == []


@pytest.mark.parametrize("size", [None, 7])
def test_call_chunk_spanning_both_files(tmp_path: Path, size: int | None) -> None:
    near = b"RIFF" + bytes(range(256)) * 3
    far = b"RIFF" + bytes(reversed(range(256))) * 2
    body = multipart_body(
        [
            Part("near", near, "n.wav", "audio/wav"),
            Part("far", far, "f.wav", "audio/wav"),
            Part("harmonize", "false"),
        ]
    )
    chunks = [body] if size is None else split(body, size)
    with call_env(tmp_path) as v1:
        result = call_asgi(
            v1.client.app,
            path="/v1/calls",
            headers={"Content-Type": content_type(), **AUTH},
            chunks=chunks,
        )
        assert result.status == 202, result.body
        job = v1.jobs.get(result.json()["job_id"])
        assert job is not None
        assert job.content_sha256 == sha256(near).hexdigest()
        assert job.far_content_sha256 == sha256(far).hexdigest()
        assert job.harmonize is False
        assert (v1.data_dir / "uploads" / str(job.upload_file)).read_bytes() == near
        assert (v1.data_dir / "uploads" / str(job.far_upload_file)).read_bytes() == far


def test_call_route_needs_token(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        body = multipart_body(
            [Part("near", NEAR, "n.wav", "audio/wav"), Part("far", FAR, "f.wav", "audio/wav")]
        )
        for headers in ({}, {"Authorization": "Bearer wrong-token"}):
            result = call_asgi(
                v1.client.app,
                path="/v1/calls",
                headers={"Content-Type": content_type(), **headers},
                chunks=[body],
            )
            assert result.status == 401
            assert result.receive_calls == 0
        assert v1.uploads == []


def test_whoami_needs_token(tmp_path: Path) -> None:
    with call_env(tmp_path) as v1:
        for headers in ({}, {"Authorization": "Bearer wrong-token"}):
            result = call_asgi(v1.client.app, method="GET", path="/v1/whoami", headers=headers)
            assert result.status == 401
            assert result.json() == {"detail": UNAUTHORIZED_DETAIL}
            assert result.receive_calls == 0


def test_call_upload_aborts_when_the_client_disconnects(tmp_path: Path) -> None:
    body = multipart_body(
        [Part("near", NEAR, "n.wav", "audio/wav"), Part("far", FAR, "f.wav", "audio/wav")]
    )
    with call_env(tmp_path) as v1:
        result = call_asgi(
            v1.client.app,
            path="/v1/calls",
            headers={"Content-Type": content_type(), **AUTH},
            chunks=split(body, 5000),
            disconnect_after=3,
        )
        assert result.status == 400
        assert v1.uploads == []
        assert v1.jobs.list_recent() == []


# -- 6.5 dedupe -------------------------------------------------------------------------------


def test_call_dedupe(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        first = v1.submit_call(NEAR, FAR)
        assert len(v1.uploads) == 2
        assert v1.submit_call(NEAR, FAR) == first
        assert len(v1.uploads) == 2  # the duplicate's files were released
        v1.run()
        assert v1.submit_call(NEAR, FAR) == first  # done, inside the window
        assert v1.uploads == []
        others = [
            v1.submit_call(loud(1), FAR),
            v1.submit_call(NEAR, loud(2)),
            v1.submit_call(FAR, NEAR),
            v1.submit_call(NEAR, FAR, initial_prompt="names"),
            v1.submit_call(NEAR, FAR, language="en"),
            v1.submit_call(NEAR, FAR, harmonize="false"),
        ]
        assert len({first, *others}) == 7
        assert v1.client.delete(f"/v1/jobs/{first}").status_code == 200
        assert v1.submit_call(NEAR, FAR) not in {first, *others}


# -- 6.6 delete -------------------------------------------------------------------------------


def _transcript_dirs(v1: CallEnv, *audio: bytes) -> list[bool]:
    options = DecodeOptions()
    return [
        v1.fakes.artifacts.has_decoded(decode_key(sha256(a).hexdigest(), options)) for a in audio
    ]


def test_call_delete_purges_both_channels(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        job_id = v1.submit_call(NEAR, FAR, initial_prompt="PROMPT-KEEP")
        v1.run()
        options = DecodeOptions(initial_prompt="PROMPT-KEEP")
        keys = [decode_key(sha256(a).hexdigest(), options) for a in (NEAR, FAR)]
        assert all(v1.fakes.artifacts.has_decoded(k) for k in keys)
        assert _prompt_in_db(v1, job_id) == "PROMPT-KEEP"
        deleted = v1.client.delete(f"/v1/jobs/{job_id}")
        assert deleted.status_code == 200
        assert deleted.json()["purged_at"] is not None
        assert not any(v1.fakes.artifacts.has_decoded(k) for k in keys)
        assert _prompt_in_db(v1, job_id) is None
        gone = v1.transcript(job_id)
        assert (gone.status_code, gone.json()["detail"]) == (410, PURGED)
        assert v1.client.get(f"/v1/jobs/{job_id}").json()["purged_at"] is not None
        assert v1.files() == []
        assert v1.client.delete(f"/v1/jobs/{job_id}").json() == deleted.json()


def test_call_delete_refuses_active(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        job_id = v1.submit_call(NEAR, FAR)
        queued = v1.client.delete(f"/v1/jobs/{job_id}")
        assert queued.status_code == 409
        assert "still queued" in queued.json()["detail"]
        assert len(v1.uploads) == 2
        claim = v1.jobs.claim_next()
        assert claim is not None
        running = v1.client.delete(f"/v1/jobs/{job_id}")
        assert running.status_code == 409
        assert "still running" in running.json()["detail"]
        assert len(v1.uploads) == 2


def test_call_delete_purges_sharing_transcription(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        # a transcription of the near audio, then a call that shares its transcript
        t = v1.submit(payload=NEAR, filename="n.wav", content_type="audio/wav")
        v1.run()
        call = v1.submit_call(NEAR, FAR)
        v1.run()
        assert _transcript_dirs(v1, NEAR, FAR) == [True, True]
        assert v1.client.delete(f"/v1/jobs/{call}").status_code == 200
        assert v1.client.get(f"/v1/jobs/{t}").json()["purged_at"] is not None
        assert _transcript_dirs(v1, NEAR, FAR) == [False, False]
    other = tmp_path / "other"
    with _example_env(other) as v1:
        # a call, then a transcription of its far audio: deleting that purges the call, and so
        # the near transcript too (the rule is followed transitively)
        call = v1.submit_call(NEAR, FAR)
        v1.run()
        t = v1.submit(payload=FAR, filename="f.wav", content_type="audio/wav")
        v1.run()
        assert v1.fakes.transcriber.computed == 2
        assert v1.client.delete(f"/v1/jobs/{t}").status_code == 200
        assert v1.client.get(f"/v1/jobs/{call}").json()["purged_at"] is not None
        assert _transcript_dirs(v1, NEAR, FAR) == [False, False]


def test_call_delete_closure(tmp_path: Path) -> None:
    a, b, d = loud(1), loud(2), loud(3)
    with call_env(tmp_path) as v1:
        c1 = v1.submit_call(a, b)
        v1.run()
        c2 = v1.submit_call(b, d)
        v1.run()
        t = v1.submit(payload=d, filename="d.wav", content_type="audio/wav")
        v1.run()
        assert _transcript_dirs(v1, a, b, d) == [True, True, True]
        assert v1.client.delete(f"/v1/jobs/{c1}").status_code == 200
        for job_id in (c2, t):
            assert v1.client.get(f"/v1/jobs/{job_id}").json()["purged_at"] is not None
        assert _transcript_dirs(v1, a, b, d) == [False, False, False]


def test_call_delete_leaves_other_options(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        german = v1.submit(payload=NEAR, filename="n.wav", content_type="audio/wav", language="de")
        v1.run()
        call = v1.submit_call(NEAR, FAR, language="en")
        v1.run()
        assert v1.client.delete(f"/v1/jobs/{call}").status_code == 200
        assert v1.client.get(f"/v1/jobs/{german}").json()["purged_at"] is None
        assert v1.transcript(german).status_code == 200


def test_call_delete_skipped_channel_key(tmp_path: Path) -> None:
    quiet = wav_bytes(square(3))
    with call_env(tmp_path) as v1:
        t = v1.submit(payload=quiet, filename="q.wav", content_type="audio/wav")
        v1.run()
        call = v1.submit_call(quiet, FAR)
        v1.run()
        channels = v1.transcript(call).json()["channels"]
        assert channels["near"]["status"] == "skipped"
        assert v1.client.delete(f"/v1/jobs/{call}").status_code == 200
        assert v1.client.get(f"/v1/jobs/{t}").json()["purged_at"] is not None


def test_call_delete_leaves_active_sharer(tmp_path: Path) -> None:
    a, b, c = loud(1), loud(2), loud(3)
    with call_env(tmp_path) as v1:
        first = v1.submit_call(a, b)
        v1.run()
        waiting = v1.submit_call(a, c)
        assert v1.fakes.transcriber.computed == 2
        assert v1.client.delete(f"/v1/jobs/{first}").status_code == 200
        assert v1.client.get(f"/v1/jobs/{waiting}").json()["status"] == "queued"
        assert v1.run().id == waiting
        assert v1.fakes.transcriber.computed == 4  # near again, and the new far
        assert v1.transcript(waiting).status_code == 200


def test_call_delete_files_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _example_env(tmp_path) as v1:
        job_id = v1.submit_call(NEAR, FAR, initial_prompt="still here")
        v1.run()
        real = ArtifactStore.remove_decoded

        def broken(self: ArtifactStore, dkey: str) -> int:
            raise OSError("disk says no")

        monkeypatch.setattr(ArtifactStore, "remove_decoded", broken)
        failed = v1.client.delete(f"/v1/jobs/{job_id}")
        assert failed.status_code == 500
        assert failed.json() == {"detail": DELETE_FAILED}
        assert _prompt_in_db(v1, job_id) == "still here"
        assert v1.client.get(f"/v1/jobs/{job_id}").json()["purged_at"] is None
        monkeypatch.setattr(ArtifactStore, "remove_decoded", real)
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 200
        assert _prompt_in_db(v1, job_id) is None


def test_call_delete_removes_late_sharer_keys(tmp_path: Path) -> None:
    """A job that finishes between purge_group and mark_purged brings its keys along."""
    a, b, d = loud(1), loud(2), loud(3)
    with call_env(tmp_path) as v1:
        c1 = v1.submit_call(a, b)
        v1.run()
        store = v1.jobs
        original = store.purge_group

        def group_then_finish(job_id: str, **kwargs: Any) -> Any:
            group = original(job_id, **kwargs)
            late = v1.submit_call(b, d)  # shares b; finishes after the group was read
            v1.run()
            assert late
            return group

        store.purge_group = group_then_finish  # type: ignore[method-assign]
        assert v1.client.delete(f"/v1/jobs/{c1}").status_code == 200
        assert _transcript_dirs(v1, a, b, d) == [False, False, False]


# -- 6.7 whoami -------------------------------------------------------------------------------


def _state(v1: CallEnv) -> tuple[int, list[str], bytes]:
    with closing(sqlite3.connect(v1.data_dir / "earmark.db")) as conn:
        count = int(conn.execute("SELECT count(*) FROM jobs").fetchone()[0])
    files = sorted(str(p.relative_to(v1.data_dir)) for p in v1.data_dir.rglob("*") if p.is_file())
    return count, files, (v1.data_dir / "earmark.db").read_bytes()


def test_whoami(tmp_path: Path) -> None:
    with _example_env(tmp_path) as v1:
        v1.submit_call(NEAR, FAR)
        before = _state(v1)
        for _ in range(5):
            response = v1.client.get("/v1/whoami")
            assert response.status_code == 200
            assert response.json() == {"label": "operator", "api_version": "1.5"}
            assert response.headers["Cache-Control"] == "no-store"
            assert list(response.json()) == ["label", "api_version"]
        assert _state(v1) == before
        assert API_V1_VERSION == "1.5"
        assert v1.client.get("/v1/whoami").json()["api_version"] == API_V1_VERSION
        wrong = v1.client.get("/v1/whoami", headers={"Authorization": "Bearer not-the-token"})
        assert wrong.status_code == 401
        assert wrong.json() == {"detail": "missing or invalid API token"}
        assert wrong.headers["WWW-Authenticate"] == 'Bearer realm="earmark"'
        assert TOKEN not in wrong.text


def test_auth_sets_operator_label() -> None:
    seen: dict[str, Any] = {}

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.update(scope["state"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    from pydantic import SecretStr

    app = BearerAuthMiddleware(inner, token=SecretStr(TOKEN))
    result = call_asgi(app, method="GET", path="/v1/whoami", headers=AUTH)
    assert result.status == 204
    assert seen == {TOKEN_LABEL_STATE: OPERATOR_LABEL}
    seen.clear()
    open_path = call_asgi(app, method="GET", path="/healthz")
    assert open_path.status == 204
    assert seen == {}  # a public path carries no label
    assert call_asgi(app, method="GET", path="/v1/whoami").status == 401
