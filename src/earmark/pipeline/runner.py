"""Run one claimed job through the stages and map the outcome onto the job store."""

import logging
import re
import time
import traceback
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from earmark.artifacts import ArtifactStore
from earmark.calls import (
    NO_SPEECH_WARNING,
    PEAK_WINDOW_S,
    call_channels,
    decide_skips,
    harmonize,
    merge_channels,
    peak_dbfs,
)
from earmark.errors import (
    EarmarkError,
    MaybeDelivered,
    PermanentError,
    SkipEpisode,
    TransientError,
)
from earmark.jobs import Claim, JobStore, LeaseLostError
from earmark.link_jobs import link_failure_text
from earmark.log import redact, scrub_urls
from earmark.mail.message import DEFAULT_MAX_ATTACHMENT_BYTES, compose_mail
from earmark.models import (
    GUID_SHA256_PREFIX,
    OPERATOR_OWNER,
    CallChannel,
    CallChannels,
    ChannelResult,
    Clock,
    Episode,
    Job,
    JobResult,
    SummaryInput,
    SummaryRecord,
    Transcript,
    scrub_surrogates,
    utc_now,
    youtube_key,
)
from earmark.pipeline.stages import AudioFetcher, Backends, OutgoingMail, Resolver
from earmark.recipients import RecipientPolicy, mask_address
from earmark.sources import (
    audio_episode,
    clean_title,
    content_episode,
    sha256_file,
    url_file_title,
)
from earmark.staging import Staging
from earmark.summarize.base import (
    INPUT_CHANGED,
    INPUT_MISSING,
    INPUT_UNREADABLE,
    NOT_CONFIGURED,
    check_result,
)
from earmark.tokens import TokenStore
from earmark.transcribe.base import NoSpeechError, UnusableAudioError
from earmark.transcribe.levels import METER_MISSING
from earmark.transcripts import episode_for_job
from earmark.v1_jobs import purge_revoked
from earmark.youtube.links import video_id_from_canonical

logger = logging.getLogger(__name__)


@dataclass
class _RunState:
    episode: Episode | None = None
    first_shared_at: datetime | None = None


MAX_ERROR_CHARS: Final = 500
_WHITESPACE: Final = re.compile(r"\s+")


def describe_error(exc: BaseException, secrets: Iterable[str] = ()) -> str:
    """One short line for ``job.error`` and warnings: collapsed, redacted, capped."""
    if isinstance(exc, EarmarkError):
        text = exc.message
    else:
        text = f"unexpected error: {type(exc).__name__}"
        message = scrub_urls(str(exc))
        if message:
            text += f": {message}"
        frames = traceback.extract_tb(exc.__traceback__)
        if frames:
            last = frames[-1]
            text += f" (at {Path(last.filename).name}:{last.lineno} in {last.name})"
    text = _WHITESPACE.sub(" ", scrub_surrogates(text)).strip()
    text = redact(text, secrets)
    if len(text) > MAX_ERROR_CHARS:
        text = text[: MAX_ERROR_CHARS - 1] + "…"
    return text or type(exc).__name__


class Pipeline:
    def __init__(
        self,
        backends: Backends,
        artifacts: ArtifactStore,
        jobs: JobStore,
        *,
        staging: Staging,
        secrets: Sequence[str] = (),
        clock: Clock = utc_now,
        max_attachment_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES,
        recipient_policy: RecipientPolicy | None = None,
    ) -> None:
        self._clock = clock
        self._max_attachment_bytes = max_attachment_bytes
        self._recipient_policy = recipient_policy
        self._b = backends
        self._artifacts = artifacts
        self._jobs = jobs
        self._staging = staging
        self._secrets = tuple(secrets)

    # -- public -----------------------------------------------------------------------

    def purge_revoked(self) -> None:
        """Delete the jobs of revoked tokens: queued ones fail, finished ones are purged, and a
        running one is purged by the sweep after it ends. Raises only sqlite3.Error."""
        swept = purge_revoked(
            self._jobs, self._artifacts, self._staging, TokenStore(self._jobs.database)
        )
        for principal, done in swept:
            if done.purged or done.failed_queued or done.running:
                logger.info(
                    "revoked token %s: %d job(s) purged, %d queued job(s) failed, %d running",
                    principal.label,
                    done.purged,
                    done.failed_queued,
                    done.running,
                )

    def run(
        self,
        claim: Claim,
        *,
        interruptible: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> Job | None:
        """Run ``claim`` to an outcome and return the job as stored; None if the lease was lost."""
        job = claim.job
        state = _RunState()
        try:
            result: JobResult | None = None  # None for a summary job; a call sets its own
            outgoing: tuple[OutgoingMail, JobResult] | None = None
            with interruptible():
                if job.kind == "summary":
                    self._summarize(claim)
                elif job.kind == "call":
                    result = self._call(claim)
                else:
                    transcript = self._stage_work(claim, state)
                    result = JobResult(
                        duration_s=transcript.duration_s, language=transcript.language
                    )
                    if job.delivery != "none":
                        self._jobs.set_stage(claim, "deliver")
                        outgoing = (self._compose(job, state, transcript), result)
            # Delivery runs outside the interruptible window: a SIGTERM waits for it.
            if outgoing is None:
                done = self._jobs.complete(claim, result)
            else:
                done = self._deliver(claim, *outgoing)
        except LeaseLostError:
            logger.warning("lost the lease on job %s; abandoning it", job.id)
            return None
        except SkipEpisode as exc:
            logger.info("job %s skipped: %s", job.id, exc.message)
            return self._finish(claim, state.episode, exc, skip=True)
        except PermanentError as exc:
            logger.warning("job %s failed permanently: %s", job.id, exc.message)
            return self._finish(claim, state.episode, exc, transient=False)
        except TransientError as exc:
            logger.warning("job %s failed transiently: %s", job.id, exc.message)
            return self._finish(
                claim, state.episode, exc, transient=True, retry_after_s=exc.retry_after_s
            )
        except Exception as exc:
            logger.error("job %s raised an unexpected error", job.id, exc_info=exc)
            return self._finish(claim, state.episode, exc, transient=True)
        self.finish(done, state.episode)
        return done

    def finish(self, job: Job, episode: Episode | None) -> None:
        """A job reached a terminal state: delete its staged audio, then notify."""
        self._staging.release(job)
        self.notify(job, episode)

    def notify(self, job: Job, episode: Episode | None) -> None:
        notifier = self._b.notifier
        if notifier is None or job.delivery == "none":
            return
        try:
            notifier.notify(job, episode)
        except Exception as exc:
            logger.warning("notifier failed for job %s", job.id, exc_info=exc)
            try:
                self._jobs.add_warning(
                    job.id, f"notify failed: {describe_error(exc, self._secrets)}"
                )
            except Exception:
                logger.warning(
                    "could not record the notify failure on job %s", job.id, exc_info=True
                )

    def load_episode(self, job: Job) -> Episode | None:
        try:
            return episode_for_job(job, self._artifacts)
        except (PermanentError, OSError):
            return None

    # -- outcomes ---------------------------------------------------------------------

    def _finish(
        self,
        claim: Claim,
        episode: Episode | None,
        exc: Exception,
        *,
        skip: bool = False,
        transient: bool = False,
        retry_after_s: float | None = None,
    ) -> Job | None:
        """Write a failure outcome, then notify if the job is terminal."""
        text = link_failure_text(exc) if claim.job.is_link() else describe_error(exc, self._secrets)
        try:
            if skip:
                job = self._jobs.skip(claim, text)
            else:
                job = self._jobs.fail(claim, text, transient=transient, retry_after_s=retry_after_s)
        except LeaseLostError:
            logger.warning("lost the lease on job %s; abandoning it", claim.job.id)
            return None
        if job.status != "queued":
            self.finish(job, episode)
        return job

    # -- stages -----------------------------------------------------------------------

    def _warn(self, job_id: str, warnings: Iterable[str]) -> None:
        for warning in warnings:
            self._jobs.add_warning(job_id, warning)

    def _link_backends(self, job: Job) -> tuple[Resolver, AudioFetcher]:
        """The operator's link job follows EARMARK_ALLOW_PRIVATE_FETCH; a person's never does."""
        b = self._b
        if job.owner == OPERATOR_OWNER:
            return b.resolver, b.fetcher
        return b.link_resolver or b.resolver, b.link_fetcher or b.fetcher

    def _link_work(self, claim: Claim, state: _RunState) -> Transcript:
        """A /v1 link job: resolve the link, download its audio, transcribe it by its bytes.

        Never uses ``fetcher.fetch`` or the ``episodes/`` cache: the transcript is keyed by the
        downloaded bytes and the request's options, per owner, as an upload's is.
        """
        job = claim.job
        jobs = self._jobs
        b = self._b
        staging = self._staging
        if job.url is None:
            raise PermanentError("link job without a url")
        options = job.decode_options()
        if options is None:  # unreachable: a link job is delivery-free
            raise PermanentError("a link job without decode options")
        resolver, fetcher = self._link_backends(job)

        jobs.set_stage(claim, "resolve")
        audio_url = job.url
        video_id = ""
        title: str | None
        if job.source == "apple_podcasts":
            resolved = resolver.resolve(job.url)
            title = clean_title(resolved.title)
            audio_url = resolved.audio_url
            if not audio_url:
                raise PermanentError("the episode has no audio URL", link_failure="not_found")
        elif job.source == "youtube":
            video_id = video_id_from_canonical(job.url)
            resolved = b.youtube.resolve(video_id)
            if resolved.source != "youtube" or resolved.key != youtube_key(video_id):
                raise PermanentError("the YouTube source returned another video")
            title = clean_title(resolved.title)
        else:
            title = url_file_title(job.url)
        jobs.set_link_title(claim, title)

        jobs.set_stage(claim, "fetch")
        staging.clear_download(job.id)
        destination = staging.download_destination(job.id)
        if job.source == "youtube":
            audio = b.youtube.download(video_id, destination)
        else:
            audio = fetcher.download(audio_url, destination)

        content = content_episode(sha256_file(audio))
        jobs.set_link_content(claim, content.guid.removeprefix(GUID_SHA256_PREFIX), content.key)
        state.episode = content
        transcript = b.transcriber.cached(content, options)
        if transcript is None:
            jobs.set_stage(claim, "transcribe")
            transcript = b.transcriber.transcribe(content, audio, options)
        else:
            logger.info("job %s: transcript for %s is cached", job.id, content.key)
        if transcript.episode_key != content.key:
            raise PermanentError("transcriber returned a transcript for another episode")
        self._warn(job.id, transcript.warnings)
        return transcript

    def _stage_work(self, claim: Claim, state: _RunState) -> Transcript:
        job = claim.job
        jobs = self._jobs
        b = self._b
        staging = self._staging

        if job.is_link():
            return self._link_work(claim, state)

        jobs.set_stage(claim, "resolve")
        audio: Path | None = None
        if job.source == "apple_podcasts":
            if job.url is None:
                raise PermanentError("ingest job without a url")
            episode = b.resolver.resolve(job.url)
        elif job.source == "upload":
            if job.upload_file is None or job.content_sha256 is None:
                raise PermanentError("upload job without its file")
            audio = staging.upload_path(job.upload_file)
            if not audio.is_file():
                raise PermanentError("the uploaded audio is missing; upload it again")
            if sha256_file(audio) != job.content_sha256:
                raise PermanentError("the uploaded audio changed after it was received")
            episode = audio_episode(job, job.content_sha256)
        elif job.source == "youtube":
            if job.url is None:
                raise PermanentError("ingest job without a url")
            video_id = video_id_from_canonical(job.url)
            episode = b.youtube.resolve(video_id)
            if episode.source != "youtube" or episode.key != youtube_key(video_id):
                raise PermanentError("the YouTube source returned another video")
        elif job.source == "url":
            if job.url is None:
                raise PermanentError("ingest job without a url")
            jobs.set_stage(claim, "fetch")
            staging.clear_download(job.id)
            audio = b.fetcher.download(job.url, staging.download_destination(job.id))
            episode = audio_episode(job, sha256_file(audio))
        else:
            raise PermanentError("unknown source")
        state.episode = episode
        options = job.decode_options()
        if options is None:
            self._artifacts.write_episode(episode)
            jobs.set_episode_key(claim, episode.key)
            state.first_shared_at = self._artifacts.record_share(episode.key, job.shared_at)
            transcript = b.transcriber.cached(episode)
        else:
            jobs.set_episode_key(claim, episode.key)
            transcript = b.transcriber.cached(episode, options)
        if transcript is None:
            if audio is None:
                jobs.set_stage(claim, "fetch")
                if job.source == "youtube":
                    staging.clear_download(job.id)
                    audio = b.youtube.download(
                        video_id_from_canonical(job.url or ""),
                        staging.download_destination(job.id),
                    )
                else:
                    audio = b.fetcher.fetch(episode)
            jobs.set_stage(claim, "transcribe")
            if options is None:
                transcript = b.transcriber.transcribe(episode, audio)
            else:
                transcript = b.transcriber.transcribe(episode, audio, options)
        else:
            logger.info("job %s: transcript for %s is cached", job.id, episode.key)
        if transcript.episode_key != episode.key:
            raise PermanentError("transcriber returned a transcript for another episode")
        self._warn(job.id, transcript.warnings)
        return transcript

    def _call(self, claim: Claim) -> JobResult:
        """Measure both channels, skip a dead one, transcribe the rest; nothing is merged here
        (the transcript reader merges and harmonizes per request)."""
        job = claim.job
        started = time.monotonic()
        self._jobs.set_stage(claim, "resolve")
        inputs = call_channels(job)
        paths: dict[CallChannel, Path] = {}
        for item in inputs:
            path = self._staging.upload_path(item.upload_file)
            if not path.is_file():
                raise PermanentError(
                    f"the uploaded {item.channel} audio is missing; upload it again"
                )
            if sha256_file(path) != item.content_sha256:
                raise PermanentError(
                    f"the uploaded {item.channel} audio changed after it was received"
                )
            paths[item.channel] = path
        self._jobs.set_stage(claim, "transcribe")
        meter = self._b.meter
        if meter is None:
            raise PermanentError(METER_MISSING)
        options = job.decode_options()
        if options is None:  # unreachable: a call job always has decode options
            raise PermanentError("a call job without decode options")
        dbfs: dict[CallChannel, float | None] = {}
        for item in inputs:
            try:
                peak = meter.peak(paths[item.channel], PEAK_WINDOW_S)
            except UnusableAudioError as exc:
                raise UnusableAudioError(f"{item.channel} channel: {exc.message}") from exc
            dbfs[item.channel] = peak_dbfs(peak)
        skips = decide_skips(dbfs["near"], dbfs["far"])
        reasons: dict[CallChannel, str | None] = {"near": skips.near, "far": skips.far}

        transcripts: dict[CallChannel, Transcript] = {}
        results: dict[CallChannel, ChannelResult] = {}
        no_speech: list[tuple[CallChannel, NoSpeechError]] = []
        for item in inputs:
            channel = item.channel
            peak_db = dbfs[channel]
            seen = "no signal" if peak_db is None else f"peak {peak_db:.1f} dBFS"
            reason = reasons[channel]
            if reason is not None:
                results[channel] = ChannelResult(
                    status="skipped",
                    reason=reason,
                    peak_dbfs=peak_db,
                    language=None,
                    duration_s=None,
                )
                logger.info("job %s: %s channel: %s, skipped", job.id, channel, seen)
                continue
            episode = audio_episode(job, item.content_sha256)
            transcriber = self._b.transcriber
            transcript = transcriber.cached(episode, options)
            was_cached = transcript is not None
            try:
                if transcript is None:
                    transcript = transcriber.transcribe(episode, paths[channel], options)
            except UnusableAudioError as exc:
                raise UnusableAudioError(f"{channel} channel: {exc.message}") from exc
            except NoSpeechError as exc:
                no_speech.append((channel, exc))
                results[channel] = ChannelResult(
                    status="transcribed",
                    reason=None,
                    peak_dbfs=peak_db,
                    language=None,
                    duration_s=None,
                    no_speech=True,
                )
                self._warn(job.id, [NO_SPEECH_WARNING.format(channel=channel)])
                logger.info(
                    "job %s: %s channel: %s, transcribed, no speech found", job.id, channel, seen
                )
                continue
            if transcript.episode_key != episode.key:
                raise PermanentError("transcriber returned a transcript for another episode")
            transcripts[channel] = transcript
            self._warn(job.id, transcript.warnings)
            results[channel] = ChannelResult(
                status="transcribed",
                reason=None,
                peak_dbfs=peak_db,
                language=transcript.language,
                duration_s=transcript.duration_s,
            )
            logger.info(
                "job %s: %s channel: %s, transcribed%s",
                job.id,
                channel,
                seen,
                " (cached)" if was_cached else "",
            )
        if not transcripts:
            channel, first = no_speech[0]
            raise NoSpeechError(f"{channel} channel: {first.message}") from first

        durations = [t.duration_s for t in transcripts.values()]
        if job.language is not None:
            language: str | None = job.language
        else:
            found = {t.language for t in transcripts.values()}
            language = found.pop() if len(found) == 1 else None
        near_t, far_t = transcripts.get("near"), transcripts.get("far")
        merged = merge_channels(near_t.segments if near_t else (), far_t.segments if far_t else ())
        dropped = 0
        if job.harmonize:
            merged, dropped = harmonize(merged)
        near_n = sum(1 for s in merged if s.channel == "near")
        logger.info(
            "job %s: call merged: %d segments (%d near, %d far), harmonize %s, %d dropped, %.1f s",
            job.id,
            len(merged),
            near_n,
            len(merged) - near_n,
            "on" if job.harmonize else "off",
            dropped,
            time.monotonic() - started,
        )
        return JobResult(
            duration_s=max(durations),
            language=language,
            channels=CallChannels(near=results["near"], far=results["far"]),
        )

    def _summarize(self, claim: Claim) -> None:
        """One model call on the staged input; the summary is written only if it is whole."""
        job = claim.job
        self._jobs.set_stage(claim, "summarize")
        summarizer = self._b.summarizer
        if summarizer is None:
            raise PermanentError(NOT_CONFIGURED)
        if job.upload_file is None or job.content_sha256 is None:
            raise PermanentError(INPUT_MISSING)
        path = self._staging.upload_path(job.upload_file)
        if not path.is_file():
            raise PermanentError(INPUT_MISSING)
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != job.content_sha256:
            raise PermanentError(INPUT_CHANGED)
        try:
            request = SummaryInput.model_validate_json(raw)
        except (ValidationError, UnicodeDecodeError):
            raise PermanentError(INPUT_UNREADABLE) from None
        started = time.monotonic()
        result = summarizer.summarize(request)
        elapsed = time.monotonic() - started
        check_result(result, max_output_tokens=summarizer.max_output_tokens)
        self._artifacts.write_summary(
            SummaryRecord(
                job_id=job.id,
                backend=summarizer.backend,
                model=result.model,
                text=result.text,
                warnings=result.warnings,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                context_tokens=result.context_tokens,
                created_at=self._clock(),
            )
        )
        self._warn(job.id, result.warnings)
        prompt = "?" if result.prompt_tokens is None else result.prompt_tokens
        completion = "?" if result.completion_tokens is None else result.completion_tokens
        logger.info(
            "job %s: summary of %d transcript and %d instructions characters by %s model %s: "
            "%s prompt tokens, %s output tokens, %.1f s",
            job.id,
            len(request.transcript),
            len(request.instructions),
            summarizer.backend,
            result.model,
            prompt,
            completion,
            elapsed,
        )

    # -- delivery ---------------------------------------------------------------------

    def _compose(self, job: Job, state: _RunState, transcript: Transcript) -> OutgoingMail:
        episode = state.episode
        first_shared_at = state.first_shared_at
        if episode is None or first_shared_at is None:
            raise PermanentError("no episode to deliver")  # unreachable after _stage_work
        if job.to is None:
            raise PermanentError("this request has no destination address; share it again")
        policy = self._recipient_policy
        if policy is not None and not policy.allows(job.to):
            raise PermanentError(
                "the destination is no longer allowed by EARMARK_ALLOWED_RECIPIENTS; "
                "nothing was sent"
            )
        return compose_mail(
            job,
            episode,
            transcript,
            first_shared_at=first_shared_at,
            sender=self._b.mailer.sender,
            sender_name=self._b.mailer.sender_name,
            date=self._clock(),
            max_attachment_bytes=self._max_attachment_bytes,
        )

    def _deliver(self, claim: Claim, mail: OutgoingMail, result: JobResult) -> Job:
        """Send ``mail`` with the delivery state written around it; return the finished job."""
        job = claim.job
        if job.delivery_state == "sent":
            logger.warning("job %s is already marked sent; completing it without sending", job.id)
            return self._jobs.complete(claim, result)
        self._jobs.mark_sending(claim, mail.message_id)
        try:
            self._b.mailer.send(mail)
        except MaybeDelivered:
            raise  # the state stays `sending`: the next attempt resends and says so
        except Exception:
            self._jobs.clear_sending(claim)
            raise
        done = self._jobs.complete_sent(claim, result)
        logger.info("job %s: sent to %s", job.id, mask_address(mail.recipient))
        return done
