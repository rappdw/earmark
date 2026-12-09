"""Composition root: the only place that constructs backends from Settings.

Each registry maps a backend name (a value of the matching ``Literal`` in
``earmark.config``) to a builder. Later steps add their backend by adding one entry; a
builder imports its heavy modules inside the function, never at module top.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from earmark.artifacts import ArtifactStore
from earmark.config import ConfigError, Settings, env_var
from earmark.fakes import (
    FAKE_SENDER,
    FakeAudioFetcher,
    FakeLevelMeter,
    FakeMailer,
    FakeNotifier,
    FakeResolver,
    FakeSummarizer,
    FakeTranscriber,
    FakeYoutubeSource,
)
from earmark.jobs import JobStore, open_job_store
from earmark.models import Clock, utc_now
from earmark.pipeline.runner import Pipeline
from earmark.pipeline.stages import (
    AudioFetcher,
    Backends,
    LevelMeter,
    Mailer,
    Notifier,
    Resolver,
    Summarizer,
    Transcriber,
    YoutubeSource,
)
from earmark.pipeline.worker import Worker, heartbeat_interval
from earmark.staging import Staging
from earmark.transcribe.levels import pyav_available

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BuildContext:
    settings: Settings
    artifacts: ArtifactStore
    clock: Clock


type Builder[T] = Callable[[BuildContext], T]


def _http_fetcher(ctx: BuildContext) -> AudioFetcher:
    from earmark.audio import build_http_fetcher

    return build_http_fetcher(ctx.settings, ctx.artifacts)


def _apple_resolver(ctx: BuildContext) -> Resolver:
    from earmark.resolve.resolver import build_apple_resolver

    return build_apple_resolver(ctx.settings)


def _ytdlp_source(ctx: BuildContext) -> YoutubeSource:
    from earmark.youtube.ytdlp import build_ytdlp_source

    return build_ytdlp_source(ctx.settings)


def _faster_whisper_transcriber(ctx: BuildContext) -> Transcriber:
    from earmark.transcribe.faster_whisper import build_faster_whisper_transcriber

    return build_faster_whisper_transcriber(ctx.settings, ctx.artifacts)


def _remote_transcriber(ctx: BuildContext) -> Transcriber:
    from earmark.transcribe.remote import build_remote_transcriber

    return build_remote_transcriber(ctx.settings, ctx.artifacts)


def _pyav_meter(ctx: BuildContext) -> LevelMeter:
    from earmark.transcribe.levels import PyAvLevelMeter

    return PyAvLevelMeter()


def _smtp_mailer(ctx: BuildContext) -> Mailer:
    from earmark.mail.smtp import build_smtp_mailer

    return build_smtp_mailer(ctx.settings)


def _ntfy_notifier(ctx: BuildContext) -> Notifier | None:
    from earmark.notify.ntfy import build_ntfy_notifier

    return build_ntfy_notifier(ctx.settings)


def _local_summarizer(ctx: BuildContext) -> Summarizer:
    from earmark.summarize.build import build_summarizer

    return build_summarizer(ctx.settings)


RESOLVERS: Final[Mapping[str, Builder[Resolver]]] = {
    "apple": _apple_resolver,
    "fake": lambda ctx: FakeResolver(),
}
FETCHERS: Final[Mapping[str, Builder[AudioFetcher]]] = {
    "fake": lambda ctx: FakeAudioFetcher(ctx.artifacts),
    "http": _http_fetcher,
}
YOUTUBE_SOURCES: Final[Mapping[str, Builder[YoutubeSource]]] = {
    "fake": lambda ctx: FakeYoutubeSource(),
    "ytdlp": _ytdlp_source,
}
TRANSCRIBERS: Final[Mapping[str, Builder[Transcriber]]] = {
    "fake": lambda ctx: FakeTranscriber(ctx.artifacts),
    "faster_whisper": _faster_whisper_transcriber,
    "remote": _remote_transcriber,
}
METERS: Final[Mapping[str, Builder[LevelMeter]]] = {
    "fake": lambda ctx: FakeLevelMeter(),
    "faster_whisper": _pyav_meter,
    "remote": _pyav_meter,
}
MAILERS: Final[Mapping[str, Builder[Mailer]]] = {
    "fake": lambda ctx: FakeMailer(
        sender=ctx.settings.smtp_from or FAKE_SENDER, outbox=ctx.settings.data_dir / "outbox"
    ),
    "smtp": _smtp_mailer,
}
NOTIFIERS: Final[Mapping[str, Builder[Notifier | None]]] = {
    "fake": lambda ctx: FakeNotifier(),
    "none": lambda ctx: None,
    "ntfy": _ntfy_notifier,
}
SUMMARIZERS: Final[Mapping[str, Builder[Summarizer | None]]] = {
    "fake": lambda ctx: FakeSummarizer(
        model=ctx.settings.llm_model or "fake-llm",
        max_output_tokens=ctx.settings.llm_max_output_tokens,
    ),
    "llama_cpp": _local_summarizer,
    "none": lambda ctx: None,
    "ollama": _local_summarizer,
    "vllm": _local_summarizer,
}


def _lookup[T](
    registry: Mapping[str, Builder[T]], field: str, name: str, problems: list[str]
) -> Builder[T] | None:
    builder = registry.get(name)
    if builder is None:
        choices = ", ".join(sorted(registry))
        problems.append(
            f"{env_var(field)}: backend {name!r} is not built into this version of earmark "
            f"(choose one of: {choices})"
        )
    return builder


def build_backends(
    settings: Settings, artifacts: ArtifactStore, *, clock: Clock = utc_now
) -> Backends:
    problems: list[str] = []
    resolver = _lookup(RESOLVERS, "resolver_backend", settings.resolver_backend, problems)
    fetcher = _lookup(FETCHERS, "fetch_backend", settings.fetch_backend, problems)
    youtube = _lookup(YOUTUBE_SOURCES, "youtube_backend", settings.youtube_backend, problems)
    transcriber = _lookup(TRANSCRIBERS, "asr_backend", settings.asr_backend, problems)
    mailer = _lookup(MAILERS, "mail_backend", settings.mail_backend, problems)
    notifier = _lookup(NOTIFIERS, "notify_backend", settings.notify_backend, problems)
    summarizer = _lookup(SUMMARIZERS, "llm_backend", settings.llm_backend, problems)
    if (
        problems
        or resolver is None
        or fetcher is None
        or youtube is None
        or transcriber is None
        or mailer is None
        or notifier is None
        or summarizer is None
    ):
        raise ConfigError(problems)
    ctx = BuildContext(settings=settings, artifacts=artifacts, clock=clock)
    link_resolver: Resolver | None = None
    link_fetcher: AudioFetcher | None = None
    if settings.allow_private_fetch:
        # A person's link job always gets the private-address guard (step 43).
        guarded = BuildContext(
            settings=settings.model_copy(update={"allow_private_fetch": False}),
            artifacts=artifacts,
            clock=clock,
        )
        link_resolver = resolver(guarded)
        link_fetcher = fetcher(guarded)
    return Backends(
        link_resolver=link_resolver,
        link_fetcher=link_fetcher,
        resolver=resolver(ctx),
        fetcher=fetcher(ctx),
        youtube=youtube(ctx),
        transcriber=transcriber(ctx),
        mailer=mailer(ctx),
        notifier=notifier(ctx),
        summarizer=summarizer(ctx),
        meter=METERS[settings.asr_backend](ctx),
    )


def warn_if_no_meter(settings: Settings) -> None:
    """Call jobs need PyAV (the transcribe extra) to measure a channel; say so at startup."""
    if settings.asr_backend != "fake" and not pyav_available():
        logger.warning(
            "PyAV (the transcribe extra) is not installed: "
            "call jobs (POST /v1/calls) will fail on this worker"
        )


def build_resolver(settings: Settings, *, clock: Clock = utc_now) -> Resolver:
    """Build only the resolver (for ``earmark resolve``); no other backend is built or checked."""
    problems: list[str] = []
    builder = _lookup(RESOLVERS, "resolver_backend", settings.resolver_backend, problems)
    if builder is None:
        raise ConfigError(problems)
    ctx = BuildContext(settings=settings, artifacts=ArtifactStore(settings.data_dir), clock=clock)
    return builder(ctx)


def build_worker(
    settings: Settings, *, jobs: JobStore | None = None, clock: Clock = utc_now
) -> Worker:
    artifacts = ArtifactStore(settings.data_dir)
    backends = build_backends(settings, artifacts, clock=clock)
    warn_if_no_meter(settings)
    jobs = jobs or open_job_store(settings, clock=clock)
    staging = Staging(settings.data_dir)
    # A crashed job is still "running" here, so its partial download is kept for the retry.
    staging.sweep_downloads(jobs.running_job_ids())
    pipeline = Pipeline(
        backends,
        artifacts,
        jobs,
        staging=staging,
        secrets=settings.secret_values(),
        clock=clock,
        max_attachment_bytes=settings.max_attachment_mb * 1024 * 1024,
        recipient_policy=settings.recipient_policy(),
    )
    if settings.allow_private_fetch:
        logger.info(
            "EARMARK_ALLOW_PRIVATE_FETCH is on: it applies to mail jobs and the operator's "
            "/v1 links, never to a person's"
        )
    logger.info(
        "backends: resolver=%s fetch=%s youtube=%s asr=%s mail=%s notify=%s llm=%s",
        settings.resolver_backend,
        settings.fetch_backend,
        settings.youtube_backend,
        settings.asr_backend,
        settings.mail_backend,
        settings.notify_backend,
        settings.llm_backend,
    )
    return Worker(
        jobs,
        pipeline,
        poll_seconds=settings.worker_poll_seconds,
        heartbeat_seconds=heartbeat_interval(settings.job_lease_seconds),
    )
