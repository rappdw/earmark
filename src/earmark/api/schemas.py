"""Response models for the HTTP API."""

from typing import Final, Literal, cast

from pydantic import AwareDatetime, BaseModel, ConfigDict

from earmark.link_jobs import link_error_view
from earmark.log import scrub_urls
from earmark.models import (
    DeliveryState,
    EpisodeKey,
    Job,
    JobId,
    JobKind,
    JobResult,
    JobStatus,
    LinkSource,
    Source,
    Stage,
    V1Kind,
    v1_kind,
)
from earmark.sources import display_url
from earmark.summarize.base import WarmState

VIEW_INSTRUCTIONS_CHARS: Final = 200


class ApiModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TranscriptionResponse(ApiModel):
    job_id: JobId
    status: JobStatus
    created: bool


class JobView(ApiModel):
    """What the API (and ``earmark jobs``) shows of a job. Never the raw ``Job``."""

    id: JobId
    kind: JobKind
    status: JobStatus
    stage: Stage | None
    source: Source
    url: str | None  # apple: canonical; url: display_url(job.url); upload: None
    to: str | None  # in full
    instructions: str  # at most 200 characters
    title: str | None
    episode_key: EpisodeKey | None
    attempts: int
    run_after: AwareDatetime
    error: str | None  # scrub_urls(job.error)
    warnings: tuple[str, ...]  # scrub_urls(each)
    result: JobResult | None
    delivery_state: DeliveryState | None
    sent_at: AwareDatetime | None
    shared_at: AwareDatetime
    created_at: AwareDatetime
    updated_at: AwareDatetime


def _shorten_instructions(text: str) -> str:
    if len(text) <= VIEW_INSTRUCTIONS_CHARS:
        return text
    return text[: VIEW_INSTRUCTIONS_CHARS - 1] + "…"


def job_view(job: Job) -> JobView:
    url: str | None
    if job.url is None:
        url = None
    elif job.source == "url":
        url = display_url(job.url)
    else:
        url = job.url
    return JobView(
        id=job.id,
        kind=job.kind,
        status=job.status,
        stage=job.stage,
        source=job.source,
        url=url,
        to=job.to,
        instructions=_shorten_instructions(job.instructions),
        title=job.title,
        episode_key=job.episode_key,
        attempts=job.attempts,
        run_after=job.run_after,
        error=None if job.error is None else scrub_urls(job.error),
        warnings=tuple(scrub_urls(w) for w in job.warnings),
        result=job.result,
        delivery_state=job.delivery_state,
        sent_at=job.sent_at,
        shared_at=job.shared_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


class V1Accepted(ApiModel):
    job_id: JobId
    status: JobStatus


class V1JobView(ApiModel):
    """What /v1 shows of a delivery-free job."""

    job_id: JobId
    kind: V1Kind
    status: JobStatus
    stage: Stage | None
    error: str | None  # scrub_urls(job.error)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    language: str | None
    duration_s: float | None
    purged_at: AwareDatetime | None
    source: LinkSource | None  # a link job's source; null for an upload, a call, a summary
    title: str | None  # a link job's cleaned title; null otherwise


def v1_job_view(job: Job) -> V1JobView:
    result = job.result
    link = job.is_link()
    error = None if job.error is None else scrub_urls(job.error)
    return V1JobView(
        job_id=job.id,
        kind=v1_kind(job),
        status=job.status,
        stage=job.stage,
        error=link_error_view(job.error) if link else error,
        created_at=job.created_at,
        updated_at=job.updated_at,
        language=result.language if result is not None else job.language,
        duration_s=None if result is None else result.duration_s,
        purged_at=job.purged_at,
        source=cast("LinkSource", job.source) if link else None,  # is_link: a LinkSource
        title=job.title if link else None,
    )


class V1Whoami(ApiModel):
    label: str
    api_version: str


class V1Warm(ApiModel):
    state: WarmState


class JobList(ApiModel):
    jobs: tuple[JobView, ...]


class Health(ApiModel):
    status: Literal["ok"]
