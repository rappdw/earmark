"""The /v1 responses of contract/api-v1.md, built from fixed inputs by the real app.

``build_examples`` is the one source of the contract's examples: the contract test compares
each fenced block to what it returns. To change an example, call it from a scratch test and
paste the bodies into the contract.
"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pytest

from earmark.fakes import (
    FakeBackends,
    FakeSummarizer,
    FakeTranscriber,
    FakeYoutubeSource,
    make_fake_backends,
)
from earmark.fetch import PermanentFetchError
from earmark.models import Segment
from earmark.pipeline.stages import Backends
from earmark.tokens import TokenStore
from earmark.youtube.links import youtube_episode
from tests.calls_env import CallEnv, key
from tests.multipart_helpers import audio
from tests.pipeline_env import BlockingTranscriber, PipelineEnv
from tests.summary_env import CallbackSummarizer, SummaryEnv, summary_env
from tests.wav_helpers import square, wav_bytes

EXAMPLE_NAMES = (
    "accepted",
    "job-queued",
    "job-done",
    "transcript-json",
    "transcript-text",
    "deleted",
    "error",
    "summary-accepted",
    "summary-error",
    "summary-job-done",
    "summary",
    "call-accepted",
    "call-job-done",
    "call-transcript-json",
    "call-transcript-text",
    "whoami",
    "whoami-person",
    "forbidden",
    "summary-warm",
    "link-accepted",
    "link-job-queued",
    "link-job-done",
    "link-job-failed",
)
START = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
JOB_ID = "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01"
SUMMARY_JOB_ID = "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c"
SUMMARY_START = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
CALL_JOB_ID = "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d"
CALL_START = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
CALL_NEAR = wav_bytes(square(16384))  # -6.0 dBFS
CALL_FAR = wav_bytes(square(8192))  # -12.0 dBFS
CALL_NEAR_SEGMENTS = (
    Segment(start=0.0, end=4.0, text="Good morning, everyone."),
    Segment(start=4.3, end=8.4, text="so the migration lands on Friday"),
)
CALL_FAR_SEGMENTS = (
    Segment(start=4.2, end=8.5, text="So the migration lands on Friday."),
    Segment(start=8.6, end=12.0, text="Great, see you then."),
)
LINK_JOB_ID = "9e2d4f6a8b0c1d3e5f7a9b1c3d5e7f90"
FAILED_LINK_JOB_ID = "1a3c5e7f9b2d4f6a8c0e1b3d5f7a9c2e"
LINK_START = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
LINK_VIDEO_ID = "k3Jx9Qp2LmA"
SUMMARY_TEXT = "## Decisions\n\n- Ship the roadmap in March.\n"
SEGMENTS = (
    Segment(start=0.0, end=4.2, text="Good morning, everyone."),
    Segment(start=4.2, end=9.8, text="Let's start with the roadmap."),
)


def build_examples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """name -> the response body, exactly as the app sent it."""
    monkeypatch.setattr("earmark.jobs.uuid.uuid4", lambda: uuid.UUID(JOB_ID))
    holder: list[PipelineEnv] = []

    def hook(backends: Backends) -> Backends:
        def advance() -> None:  # the env is built after this hook runs, so look it up late
            holder[0].clock.advance(600)

        blocking = BlockingTranscriber(backends.transcriber, advance)
        summarizer = FakeSummarizer(text=SUMMARY_TEXT, model="example-model")
        timed = CallbackSummarizer(summarizer, lambda: holder[0].clock.advance(120))
        return replace(backends, transcriber=blocking, summarizer=timed)

    out: dict[str, str] = {}
    fakes = make_fake_backends(tmp_path / "data")
    fakes.youtube = FakeYoutubeSource(
        episodes={
            LINK_VIDEO_ID: youtube_episode(
                LINK_VIDEO_ID,
                title="The roadmap, explained",
                channel="Example Channel",
                published_at=None,
                published_date_only=False,
                duration_s=None,
            )
        }
    )
    fakes.transcriber = FakeTranscriber(
        fakes.artifacts,
        segments=SEGMENTS,  # every audio but the call's two channels
        scripts={key(CALL_NEAR): CALL_NEAR_SEGMENTS, key(CALL_FAR): CALL_FAR_SEGMENTS},
    )
    with summary_env(tmp_path, fakes=fakes, backends_hook=hook) as v1:
        holder.append(v1.env)
        v1.clock.now = START
        accepted = v1.post(payload=audio(64), language="en")
        assert accepted.status_code == 202
        out["accepted"] = accepted.text
        out["job-queued"] = v1.client.get(f"/v1/jobs/{JOB_ID}").text
        early = v1.transcript(JOB_ID)
        assert early.status_code == 409
        out["error"] = early.text
        v1.clock.advance(5)
        assert v1.run().status == "done"
        out["job-done"] = v1.client.get(f"/v1/jobs/{JOB_ID}").text
        out["transcript-json"] = v1.transcript(JOB_ID, "json").text
        out["transcript-text"] = v1.transcript(JOB_ID, "text").text
        v1.clock.advance(60)
        deleted = v1.client.delete(f"/v1/jobs/{JOB_ID}")
        assert deleted.status_code == 200
        out["deleted"] = deleted.text
        _summary_examples(v1, monkeypatch, out)
        _call_examples(CallEnv(v1.env, v1.client, v1.data_dir), monkeypatch, out)
        _link_examples(v1, fakes, monkeypatch, out)
    assert set(out) == set(EXAMPLE_NAMES)
    return out


def _summary_examples(v1: SummaryEnv, monkeypatch: pytest.MonkeyPatch, out: dict[str, str]) -> None:
    monkeypatch.setattr("earmark.jobs.uuid.uuid4", lambda: uuid.UUID(SUMMARY_JOB_ID))
    v1.clock.now = SUMMARY_START
    accepted = v1.post_summary()
    assert accepted.status_code == 202
    out["summary-accepted"] = accepted.text
    early = v1.summary(SUMMARY_JOB_ID)
    assert early.status_code == 409
    out["summary-error"] = early.text
    v1.clock.advance(5)
    assert v1.run().status == "done"
    out["summary-job-done"] = v1.client.get(f"/v1/jobs/{SUMMARY_JOB_ID}").text
    out["summary"] = v1.summary(SUMMARY_JOB_ID).text


def _call_examples(v1: CallEnv, monkeypatch: pytest.MonkeyPatch, out: dict[str, str]) -> None:
    drawn: list[int] = []

    def uuid4() -> uuid.UUID:
        # The two staged files are named first, so they need two other ids; then the job's.
        drawn.append(1)
        return uuid.UUID(int=len(drawn)) if len(drawn) <= 2 else uuid.UUID(CALL_JOB_ID)

    monkeypatch.setattr("earmark.jobs.uuid.uuid4", uuid4)
    v1.clock.now = CALL_START
    accepted = v1.post_call(CALL_NEAR, CALL_FAR, language="en")
    assert accepted.status_code == 202
    out["call-accepted"] = accepted.text
    v1.clock.advance(5)
    assert v1.run().status == "done"
    out["call-job-done"] = v1.client.get(f"/v1/jobs/{CALL_JOB_ID}").text
    out["call-transcript-json"] = v1.transcript(CALL_JOB_ID, "json").text
    out["call-transcript-text"] = v1.transcript(CALL_JOB_ID, "text").text
    out["whoami"] = v1.client.get("/v1/whoami").text
    # After the examples above, so their ids and times are unchanged.
    token = TokenStore(v1.jobs.database).add("alex")
    person = {"Authorization": f"Bearer {token}"}
    out["whoami-person"] = v1.client.get("/v1/whoami", headers=person).text
    out["forbidden"] = v1.client.get("/jobs", headers=person).text
    warm = v1.client.post("/v1/summaries/warm")
    assert warm.status_code == 202
    out["summary-warm"] = warm.text


def _link_examples(
    v1: SummaryEnv, fakes: FakeBackends, monkeypatch: pytest.MonkeyPatch, out: dict[str, str]
) -> None:
    monkeypatch.setattr("earmark.jobs.uuid.uuid4", lambda: uuid.UUID(LINK_JOB_ID))
    v1.clock.now = LINK_START
    accepted = v1.post_link(f"https://youtu.be/{LINK_VIDEO_ID}")
    assert accepted.status_code == 202
    out["link-accepted"] = accepted.text
    out["link-job-queued"] = v1.client.get(f"/v1/jobs/{LINK_JOB_ID}").text
    v1.clock.advance(5)
    assert v1.run().status == "done"
    out["link-job-done"] = v1.client.get(f"/v1/jobs/{LINK_JOB_ID}").text
    monkeypatch.setattr("earmark.jobs.uuid.uuid4", lambda: uuid.UUID(FAILED_LINK_JOB_ID))
    assert v1.post_link("https://media.example.org/episodes/talk-42.mp3").status_code == 202
    fakes.fetcher.fail_next(
        PermanentFetchError(
            "audio is larger than the 1 GiB limit (EARMARK_MAX_AUDIO_MB)", link_failure="too_large"
        )
    )
    v1.clock.advance(5)
    assert v1.run().status == "failed"
    out["link-job-failed"] = v1.client.get(f"/v1/jobs/{FAILED_LINK_JOB_ID}").text


# The seven bodies of contract/api-v1.md as step 36 shipped it (version 1.0), frozen: JSON
# bodies parsed, the text body verbatim. The test of version 1.1 checks that each still holds,
# apart from the added `kind`.
STEP36_EXAMPLES: Final[dict[str, Any]] = {
    "accepted": {"job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01", "status": "queued"},
    "job-queued": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "status": "queued",
        "stage": None,
        "error": None,
        "created_at": "2026-11-28T09:00:00Z",
        "updated_at": "2026-11-28T09:00:00Z",
        "language": "en",
        "duration_s": None,
        "purged_at": None,
    },
    "error": {"detail": "this job has no transcript yet; it is queued"},
    "job-done": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "status": "done",
        "stage": "transcribe",
        "error": None,
        "created_at": "2026-11-28T09:00:00Z",
        "updated_at": "2026-11-28T09:10:05Z",
        "language": "en",
        "duration_s": 9.8,
        "purged_at": None,
    },
    "transcript-json": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "language": "en",
        "duration_s": 9.8,
        "segments": [
            {"start": 0.0, "end": 4.2, "text": "Good morning, everyone."},
            {"start": 4.2, "end": 9.8, "text": "Let's start with the roadmap."},
        ],
        "warnings": [],
    },
    "transcript-text": (
        "[00:00:00] Good morning, everyone.\n[00:00:04] Let's start with the roadmap.\n"
    ),
    "deleted": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "status": "done",
        "stage": "transcribe",
        "error": None,
        "created_at": "2026-11-28T09:00:00Z",
        "updated_at": "2026-11-28T09:11:05Z",
        "language": "en",
        "duration_s": 9.8,
        "purged_at": "2026-11-28T09:11:05Z",
    },
}


# The eleven bodies of contract/api-v1.md as step 37 shipped it (version 1.1), frozen: JSON
# bodies parsed, the text body verbatim. The test of version 1.2 checks that each still holds.
STEP37_EXAMPLES: Final[dict[str, Any]] = {
    "accepted": {"job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01", "status": "queued"},
    "job-queued": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "kind": "transcription",
        "status": "queued",
        "stage": None,
        "error": None,
        "created_at": "2026-11-28T09:00:00Z",
        "updated_at": "2026-11-28T09:00:00Z",
        "language": "en",
        "duration_s": None,
        "purged_at": None,
    },
    "job-done": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "kind": "transcription",
        "status": "done",
        "stage": "transcribe",
        "error": None,
        "created_at": "2026-11-28T09:00:00Z",
        "updated_at": "2026-11-28T09:10:05Z",
        "language": "en",
        "duration_s": 9.8,
        "purged_at": None,
    },
    "transcript-json": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "language": "en",
        "duration_s": 9.8,
        "segments": [
            {"start": 0.0, "end": 4.2, "text": "Good morning, everyone."},
            {"start": 4.2, "end": 9.8, "text": "Let's start with the roadmap."},
        ],
        "warnings": [],
    },
    "transcript-text": (
        "[00:00:00] Good morning, everyone.\n[00:00:04] Let's start with the roadmap.\n"
    ),
    "deleted": {
        "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
        "kind": "transcription",
        "status": "done",
        "stage": "transcribe",
        "error": None,
        "created_at": "2026-11-28T09:00:00Z",
        "updated_at": "2026-11-28T09:11:05Z",
        "language": "en",
        "duration_s": 9.8,
        "purged_at": "2026-11-28T09:11:05Z",
    },
    "error": {"detail": "this job has no transcript yet; it is queued"},
    "summary-accepted": {"job_id": "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c", "status": "queued"},
    "summary-error": {"detail": "this job has no summary yet; it is queued"},
    "summary-job-done": {
        "job_id": "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c",
        "kind": "summary",
        "status": "done",
        "stage": "summarize",
        "error": None,
        "created_at": "2026-11-28T10:00:00Z",
        "updated_at": "2026-11-28T10:02:05Z",
        "language": None,
        "duration_s": None,
        "purged_at": None,
    },
    "summary": {
        "job_id": "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c",
        "model": "example-model",
        "text": "## Decisions\n\n- Ship the roadmap in March.\n",
        "warnings": [],
    },
}


# The six bodies of contract/api-v1.md as step 39 shipped it (version 1.2), frozen: the five
# call examples and whoami. The test of version 1.3 checks that each still holds.
STEP39_EXAMPLES: Final[dict[str, Any]] = {
    "call-accepted": {"job_id": "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d", "status": "queued"},
    "call-job-done": {
        "job_id": "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d",
        "kind": "call",
        "status": "done",
        "stage": "transcribe",
        "error": None,
        "created_at": "2026-11-30T09:00:00Z",
        "updated_at": "2026-11-30T09:20:05Z",
        "language": "en",
        "duration_s": 12.0,
        "purged_at": None,
    },
    "call-transcript-json": {
        "job_id": "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d",
        "language": "en",
        "duration_s": 12.0,
        "segments": [
            {"start": 0.0, "end": 4.0, "text": "Good morning, everyone.", "channel": "near"},
            {
                "start": 4.2,
                "end": 8.5,
                "text": "So the migration lands on Friday.",
                "channel": "far",
            },
            {"start": 8.6, "end": 12.0, "text": "Great, see you then.", "channel": "far"},
        ],
        "warnings": [],
        "channels": {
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
        },
        "harmonize": {"enabled": True, "dropped": 1},
    },
    "call-transcript-text": (
        "[00:00:00] near: Good morning, everyone.\n"
        "[00:00:04] far: So the migration lands on Friday.\n"
        "[00:00:08] far: Great, see you then.\n"
    ),
    "whoami": {"label": "operator", "api_version": "1.2"},
}


# The body that step 42 (version 1.4) added, frozen as it shipped it.
STEP42_EXAMPLES: Final[dict[str, Any]] = {"summary-warm": {"state": "loading"}}


# The two bodies that step 40 (version 1.3) added, frozen as it shipped them. The test of
# version 1.4 checks that each still holds, apart from `api_version`.
STEP40_EXAMPLES: Final[dict[str, Any]] = {
    "whoami-person": {"label": "alex", "api_version": "1.3"},
    "forbidden": {"detail": "this token may use only the /v1 API"},
}
