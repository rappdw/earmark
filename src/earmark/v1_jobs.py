"""The /v1 API's reads and its purge: a delivery-free job's transcript and its deletion.

Imports the models, the artifact store, the job store and staging only: no FastAPI and no
heavy libraries. Reads write nothing and log nothing. Logs carry ids and counts, never the
prompt, a file name or transcript text.
"""

import logging
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from earmark.artifacts import ArtifactStore
from earmark.calls import NO_SPEECH_WARNING as NO_SPEECH_WARNING
from earmark.calls import call_channels, call_text, harmonize, merge_channels
from earmark.errors import PermanentError
from earmark.jobs import JobActiveError, JobNotFoundError, JobStore
from earmark.models import (
    MAX_SUMMARY_INSTRUCTIONS_CHARS,
    CallChannel,
    ChannelStatus,
    Job,
    JobId,
    Principal,
    Segment,
    content_key,
    decode_key,
)
from earmark.staging import Staging, upload_files
from earmark.tokens import REVOKED_JOB_ERROR as REVOKED_JOB_ERROR
from earmark.tokens import TokenStore
from earmark.transcripts import (
    JSON_MEDIA_TYPE,
    NOT_YET,
    NOT_YET_AT_STAGE,
    SKIPPED,
    TEXT_MEDIA_TYPE,
    TranscriptFile,
    TranscriptUnavailable,
)

logger = logging.getLogger(__name__)

V1TranscriptFormat = Literal["json", "text"]

PURGED: Final = "this job was deleted; its transcript is gone"
V1_FAILED: Final = "this job has no transcript; it failed"
V1_GONE: Final = "the transcript of this job is gone; send the audio again"
V1_UNREADABLE: Final = "the transcript of this job is unreadable; send the audio again"
STILL_ACTIVE: Final = "this job is still {status}; delete it once it has finished"
V1_ONLY_MULTIPART: Final = (
    "send a multipart form (Content-Type: multipart/form-data) with the audio in a field "
    "named 'file'"
)
DELETE_FAILED: Final = "could not delete the transcript files; try again"
CALL_ONLY_MULTIPART: Final = (
    "send a multipart form (Content-Type: multipart/form-data) with the audio in fields "
    "named 'near' and 'far'"
)
NOT_A_SUMMARY_CALL: Final = (
    "this job is a call; fetch its transcript from /v1/jobs/{job_id}/transcript"
)

LINK_MAX_BODY_BYTES: Final = 64 * 1024
LINK_BODY_TOO_LARGE: Final = "request body is larger than 64 KiB"
LINK_ONLY_JSON: Final = "send JSON (Content-Type: application/json) with the field url"
LINK_MISSING_BODY: Final = "request body is missing; send a JSON object with url"

SUMMARIES_OFF: Final = "summaries are not configured on this server (EARMARK_LLM_BACKEND)"
SUMMARY_ONLY_JSON: Final = (
    "send JSON (Content-Type: application/json) with the fields transcript and instructions"
)
SUMMARY_BODY_TOO_LARGE: Final = (
    "the request body is larger than {limit}, the most a transcript at the server's cap can "
    "take (EARMARK_LLM_MAX_TRANSCRIPT_CHARS)"
)
SUMMARY_MISSING_BODY: Final = (
    "request body is missing; send a JSON object with transcript and instructions"
)
TRANSCRIPT_TOO_LONG: Final = (
    "transcript is too long (at most {n} characters on this server; "
    "EARMARK_LLM_MAX_TRANSCRIPT_CHARS)"
)
SUMMARY_NOT_YET: Final = "this job has no summary yet; it is {status}"
SUMMARY_NOT_YET_AT_STAGE: Final = "this job has no summary yet; it is {status} (stage: {stage})"
SUMMARY_FAILED: Final = "this job has no summary; it failed"
SUMMARY_SKIPPED: Final = "this job has no summary; it was skipped"
NOT_A_SUMMARY: Final = (
    "this job is a transcription; fetch its transcript from /v1/jobs/{job_id}/transcript"
)
NOT_A_TRANSCRIPTION: Final = "this job is a summary; fetch it from /v1/jobs/{job_id}/summary"
SUMMARY_PURGED: Final = "this job was deleted; its summary is gone"
SUMMARY_GONE: Final = "the summary of this job is gone; send the transcript again"
SUMMARY_UNREADABLE: Final = "the summary of this job is unreadable; send the transcript again"
SUMMARY_DELETE_FAILED: Final = "could not delete the summary files; try again"

# JSON's worst case is six bytes for one escaped character; twice that is room to spare.
_BODY_BYTES_PER_CHAR: Final = 12
_BODY_SLACK_BYTES: Final = 64 * 1024


@dataclass(frozen=True, slots=True)
class SummaryLimits:
    """The caps of POST /v1/summaries; None in place of it means summaries are off."""

    max_transcript_chars: int

    @property
    def max_body_bytes(self) -> int:
        chars = self.max_transcript_chars + MAX_SUMMARY_INSTRUCTIONS_CHARS
        return _BODY_BYTES_PER_CHAR * chars + _BODY_SLACK_BYTES


def delete_message(job: Job | None) -> str:
    """The 500 text for a failed file deletion on this kind of job."""
    return SUMMARY_DELETE_FAILED if job is not None and job.kind == "summary" else DELETE_FAILED


class V1SummaryView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: JobId
    model: str
    text: str
    warnings: tuple[str, ...]


class V1SegmentView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: float
    end: float
    text: str


class V1CallSegmentView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: float
    end: float
    text: str
    channel: CallChannel


class V1ChannelView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: ChannelStatus
    reason: str | None
    language: str | None
    duration_s: float | None
    peak_dbfs: float | None


class V1ChannelsView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    near: V1ChannelView
    far: V1ChannelView


class V1HarmonizeView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool
    dropped: int


class V1CallTranscriptView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: JobId
    language: str | None
    duration_s: float
    segments: tuple[V1CallSegmentView, ...]
    warnings: tuple[str, ...]
    channels: V1ChannelsView
    harmonize: V1HarmonizeView


class V1TranscriptView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: JobId
    language: str | None
    duration_s: float
    segments: tuple[V1SegmentView, ...]
    warnings: tuple[str, ...]


def v1_job(store: JobStore, job_id: str, *, owner: str) -> Job | None:
    """The job, or None when it is unknown, not a delivery-free job, or another owner's."""
    job = store.get_owned(job_id, owner)
    if job is None or job.delivery != "none":
        return None
    return job


def _dkey(job: Job) -> str:
    options = job.decode_options()
    if job.content_sha256 is None or options is None:  # a delivery-free job always has both
        raise PermanentError("a /v1 job without its audio hash")
    return decode_key(job.content_sha256, options)


def _check_readable(job: Job) -> None:
    """The states in which a delivery-free job has no transcript yet or any more."""
    if job.purged_at is not None:
        raise TranscriptUnavailable("gone", PURGED)
    if job.status in ("queued", "running"):
        if job.stage is None:
            detail = NOT_YET.format(status=job.status)
        else:
            detail = NOT_YET_AT_STAGE.format(status=job.status, stage=job.stage)
        raise TranscriptUnavailable("not_ready", detail)
    if job.status == "failed":
        raise TranscriptUnavailable("not_ready", V1_FAILED)
    if job.status == "skipped":
        raise TranscriptUnavailable("not_ready", SKIPPED)


def read_call_transcript(
    job: Job, artifacts: ArtifactStore, fmt: V1TranscriptFormat
) -> TranscriptFile:
    """The merged transcript of a call job, computed from its two channel transcripts.

    Writes nothing and logs nothing. Raises TranscriptUnavailable.
    """
    _check_readable(job)
    options = job.decode_options()
    result = job.result
    if options is None or result is None or result.channels is None:
        raise TranscriptUnavailable("unreadable", V1_UNREADABLE)
    results = {"near": result.channels.near, "far": result.channels.far}
    segments: dict[str, tuple[Segment, ...]] = {"near": (), "far": ()}
    warnings: list[str] = []
    for item in call_channels(job):
        channel = results[item.channel]
        if channel.status != "transcribed" or channel.no_speech:
            continue
        try:
            transcript = artifacts.read_decoded(
                decode_key(item.content_sha256, options), content_key(item.content_sha256)
            )
        except (PermanentError, OSError):
            raise TranscriptUnavailable("unreadable", V1_UNREADABLE) from None
        if transcript is None:
            raise TranscriptUnavailable("gone", V1_GONE)
        segments[item.channel] = transcript.segments
        warnings.extend(w for w in transcript.warnings if w not in warnings)
    warnings.extend(
        NO_SPEECH_WARNING.format(channel=name)
        for name in ("near", "far")
        if results[name].no_speech
    )
    merged = merge_channels(segments["near"], segments["far"])
    dropped = 0
    if job.harmonize:
        merged, dropped = harmonize(merged)
    if fmt == "text":
        return TranscriptFile("text", call_text(merged).encode("utf-8"), TEXT_MEDIA_TYPE, None)

    def channel_view(name: str) -> V1ChannelView:
        item = results[name]
        return V1ChannelView(
            status=item.status,
            reason=item.reason,
            language=item.language,
            duration_s=item.duration_s,
            peak_dbfs=item.peak_dbfs,
        )

    view = V1CallTranscriptView(
        job_id=job.id,
        language=result.language,
        duration_s=result.duration_s,
        segments=tuple(
            V1CallSegmentView(start=s.start, end=s.end, text=s.text, channel=s.channel)
            for s in merged
        ),
        warnings=tuple(warnings),
        channels=V1ChannelsView(near=channel_view("near"), far=channel_view("far")),
        harmonize=V1HarmonizeView(enabled=bool(job.harmonize), dropped=dropped),
    )
    data = (view.model_dump_json(indent=2) + "\n").encode("utf-8")
    return TranscriptFile("json", data, JSON_MEDIA_TYPE, None)


def read_v1_transcript(
    job: Job, artifacts: ArtifactStore, fmt: V1TranscriptFormat
) -> TranscriptFile:
    """The transcript of a delivery-free job. Raises TranscriptUnavailable."""
    if job.kind == "call":
        return read_call_transcript(job, artifacts, fmt)
    if job.kind == "summary":
        raise TranscriptUnavailable("not_ready", NOT_A_TRANSCRIPTION)
    _check_readable(job)
    if job.content_sha256 is None:  # a done link job has it; never let a gap escape as a 500
        raise TranscriptUnavailable("unreadable", V1_UNREADABLE)
    dkey = _dkey(job)
    if not artifacts.has_decoded(dkey):
        raise TranscriptUnavailable("gone", V1_GONE)
    if fmt == "text":
        try:
            data = artifacts.decoded_text_path(dkey).read_bytes()
        except FileNotFoundError:
            raise TranscriptUnavailable("gone", V1_GONE) from None
        except OSError:
            raise TranscriptUnavailable("unreadable", V1_UNREADABLE) from None
        return TranscriptFile("text", data, TEXT_MEDIA_TYPE, None)
    try:
        transcript = artifacts.read_decoded(dkey, job.episode_key or "")
    except (PermanentError, OSError):
        raise TranscriptUnavailable("unreadable", V1_UNREADABLE) from None
    if transcript is None:
        raise TranscriptUnavailable("gone", V1_GONE)
    view = V1TranscriptView(
        job_id=job.id,
        language=transcript.language,
        duration_s=transcript.duration_s,
        segments=tuple(
            V1SegmentView(start=s.start, end=s.end, text=s.text) for s in transcript.segments
        ),
        warnings=transcript.warnings,
    )
    data = (view.model_dump_json(indent=2) + "\n").encode("utf-8")
    return TranscriptFile("json", data, JSON_MEDIA_TYPE, None)


def read_v1_summary(job: Job, artifacts: ArtifactStore) -> bytes:
    """The JSON view of a summary job's output. Raises TranscriptUnavailable.

    Writes nothing and logs nothing. The first matching state decides.
    """
    if job.kind == "call":
        raise TranscriptUnavailable("not_ready", NOT_A_SUMMARY_CALL)
    if job.kind != "summary":
        raise TranscriptUnavailable("not_ready", NOT_A_SUMMARY)
    if job.purged_at is not None:
        raise TranscriptUnavailable("gone", SUMMARY_PURGED)
    if job.status in ("queued", "running"):
        if job.stage is None:
            detail = SUMMARY_NOT_YET.format(status=job.status)
        else:
            detail = SUMMARY_NOT_YET_AT_STAGE.format(status=job.status, stage=job.stage)
        raise TranscriptUnavailable("not_ready", detail)
    if job.status == "failed":
        raise TranscriptUnavailable("not_ready", SUMMARY_FAILED)
    if job.status == "skipped":
        raise TranscriptUnavailable("not_ready", SUMMARY_SKIPPED)
    try:
        record = artifacts.read_summary(job.id)
    except (PermanentError, OSError):
        raise TranscriptUnavailable("unreadable", SUMMARY_UNREADABLE) from None
    if record is None:
        raise TranscriptUnavailable("gone", SUMMARY_GONE)
    view = V1SummaryView(
        job_id=job.id, model=record.model, text=record.text, warnings=record.warnings
    )
    return (view.model_dump_json(indent=2) + "\n").encode("utf-8")


def purge_summary_job(store: JobStore, artifacts: ArtifactStore, staging: Staging, job: Job) -> Job:
    """Delete a finished summary job's output and any input left; the job is purged alone."""
    removed = artifacts.remove_summary(job.id)
    if job.upload_file is not None:
        staging.remove_upload(job.upload_file)
    purged = store.mark_purged(job.id, owner=job.owner)
    if not store.checkpoint():
        logger.debug("the database checkpoint after a purge was busy")
    logger.info("job %s purged (%d job(s), %d file(s) removed)", job.id, len(purged), removed)
    return purged[0]


def purge_job(
    store: JobStore, artifacts: ArtifactStore, staging: Staging, job_id: str, *, owner: str
) -> Job:
    """Delete a finished delivery-free job's transcript, staged file and prompt.

    Files go first, so a failure leaves the job unpurged and a retry works. Raises
    JobNotFoundError, JobActiveError, or OSError from the file deletions.
    """
    job = v1_job(store, job_id, owner=owner)
    if job is None:
        raise JobNotFoundError(job_id)
    if job.purged_at is not None:
        return job
    if job.status in ("queued", "running"):
        raise JobActiveError(job)
    if job.kind == "summary":
        return purge_summary_job(store, artifacts, staging, job)
    group = store.purge_group(job_id, owner=owner)
    removed = 0
    for key in sorted(group.keys):
        removed += artifacts.remove_decoded(key)
    for name in upload_files(job):
        staging.remove_upload(name)
    purged = store.mark_purged(job_id, owner=owner)
    # A job that finished between the two calls may share more transcripts.
    for key in sorted({k for j in purged for k in j.transcript_keys()} - group.keys):
        try:
            removed += artifacts.remove_decoded(key)
        except OSError as exc:
            logger.warning("could not delete a transcript: %s", type(exc).__name__)
    for other in purged[1:]:
        for name in upload_files(other):
            try:
                staging.remove_upload(name)
            except OSError as exc:
                logger.warning("could not delete a staged upload: %s", type(exc).__name__)
    if not store.checkpoint():
        logger.debug("the database checkpoint after a purge was busy")
    logger.info("job %s purged (%d job(s), %d file(s) removed)", job_id, len(purged), removed)
    return purged[0]


@dataclass(frozen=True, slots=True)
class RevocationPurge:
    """What a sweep of one revoked owner's jobs did."""

    purged: int  # finished jobs purged by this call (siblings included)
    failed_queued: int
    running: int  # left to the worker
    errors: int  # finished jobs whose files could not be deleted


def purge_owner_jobs(
    store: JobStore, artifacts: ArtifactStore, staging: Staging, owner: str
) -> RevocationPurge:
    """Fail the owner's queued jobs and purge its finished ones. Logs only a warning per
    job whose files could not be deleted; callers log the summary."""
    queued = store.fail_revoked_queued(owner)
    for failed in queued:
        staging.release(failed)
    purged = 0
    errors = 0
    for listed in store.unpurged_finished(owner):
        job = v1_job(store, listed.id, owner=owner)
        if job is None:
            continue
        if job.purged_at is not None:
            purged += 1  # a sibling that an earlier job's purge in this call took
            continue
        try:
            purge_job(store, artifacts, staging, job.id, owner=owner)
        except (JobActiveError, JobNotFoundError):
            continue  # requeued meanwhile; the next sweep catches it
        except OSError as exc:
            errors += 1
            logger.warning("could not delete the files of job %s: %s", job.id, type(exc).__name__)
            continue
        purged += 1
    return RevocationPurge(
        purged=purged,
        failed_queued=len(queued),
        running=store.running_count(owner),
        errors=errors,
    )


def purge_revoked(
    store: JobStore, artifacts: ArtifactStore, staging: Staging, tokens: TokenStore
) -> list[tuple[Principal, RevocationPurge]]:
    """``purge_owner_jobs`` for each revoked owner that still has jobs to purge."""
    return [
        (principal, purge_owner_jobs(store, artifacts, staging, principal.owner))
        for principal in tokens.owners_to_purge()
    ]
