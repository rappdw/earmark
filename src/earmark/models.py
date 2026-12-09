"""Shared vocabulary: frozen pydantic models, key and hash functions, and type aliases.

Imports only the standard library and pydantic. Sequences are tuples (so models are
hashable and really immutable), datetimes are timezone-aware, and floats are finite.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from earmark.recipients import MAX_ADDRESS_CHARS as MAX_ADDRESS_CHARS
from earmark.recipients import normalize_address

Source = Literal["apple_podcasts", "upload", "url", "youtube"]
AUDIO_SOURCES: Final[frozenset[Source]] = frozenset({"upload", "url"})
LinkSource = Literal["apple_podcasts", "youtube", "url"]  # what POST /v1/links accepts
LINK_SOURCES: Final[frozenset[Source]] = frozenset({"apple_podcasts", "youtube", "url"})
AUDIO_SHOW_ID: Final = "audio"  # the synthetic show id of upload and url episodes
GUID_SHA256_PREFIX: Final = "sha256:"
YOUTUBE_SHOW_ID: Final = "youtube"  # the synthetic show id of a YouTube episode
GUID_YOUTUBE_PREFIX: Final = "youtube:"
YOUTUBE_ID: Final = re.compile(r"[A-Za-z0-9_-]{11}")
JobKind = Literal["ingest", "summary", "call"]
V1Kind = Literal["transcription", "summary", "call"]  # /v1's name for a job's kind
CallChannel = Literal["near", "far"]
ChannelStatus = Literal["transcribed", "skipped"]
JobStatus = Literal["queued", "running", "done", "failed", "skipped"]
TranscriptFormat = Literal["note", "text", "json"]
Stage = Literal[
    "resolve", "fetch", "transcribe", "summarize", "deliver", "notify"
]  # never "notify"
DeliveryState = Literal["sending", "sent"]
Delivery = Literal["mail", "none"]
Clock = Callable[[], datetime]

TERMINAL_STATUSES: Final[frozenset[JobStatus]] = frozenset({"done", "failed", "skipped"})
EPISODE_KEY_LENGTH: Final = 20
MAX_UTC_OFFSET_MIN: Final = 1439

MAX_URL_CHARS: Final = 2048
MAX_INSTRUCTIONS_CHARS: Final = 4000
MAX_TITLE_CHARS: Final = 200
REQUEST_ERROR_TYPES: Final = frozenset(
    {
        "url_empty",
        "url_too_long",
        "field_not_string",
        "to_invalid",
        "instructions_too_long",
        "title_too_long",
        "timestamp_out_of_range",
        "initial_prompt_too_long",
        "language_invalid",
        "transcript_empty",
        "instructions_empty",
        "summary_instructions_too_long",
        "harmonize_invalid",
    }
)
# The field names a request accepts, in the order error messages list them.
JSON_FIELDS: Final = ("url", "to", "instructions", "title", "timestamp")
FORM_FIELDS: Final = ("to", "instructions", "title", "timestamp")
LINK_FIELDS: Final = ("url", "initial_prompt", "language")  # POST /v1/links

MAX_INITIAL_PROMPT_CHARS: Final = 1000
WHISPER_PROMPT_TOKENS: Final = 223  # documentation only: 448 // 2 - 1, faster-whisper 1.2.1
# The language codes faster-whisper 1.2.1 accepts, in its order (a slow test pins the list).
WHISPER_LANGUAGES: Final[tuple[str, ...]] = (
    "af",
    "am",
    "ar",
    "as",
    "az",
    "ba",
    "be",
    "bg",
    "bn",
    "bo",
    "br",
    "bs",
    "ca",
    "cs",
    "cy",
    "da",
    "de",
    "el",
    "en",
    "es",
    "et",
    "eu",
    "fa",
    "fi",
    "fo",
    "fr",
    "gl",
    "gu",
    "ha",
    "haw",
    "he",
    "hi",
    "hr",
    "ht",
    "hu",
    "hy",
    "id",
    "is",
    "it",
    "ja",
    "jw",
    "ka",
    "kk",
    "km",
    "kn",
    "ko",
    "la",
    "lb",
    "ln",
    "lo",
    "lt",
    "lv",
    "mg",
    "mi",
    "mk",
    "ml",
    "mn",
    "mr",
    "ms",
    "mt",
    "my",
    "ne",
    "nl",
    "nn",
    "no",
    "oc",
    "pa",
    "pl",
    "ps",
    "pt",
    "ro",
    "ru",
    "sa",
    "sd",
    "si",
    "sk",
    "sl",
    "sn",
    "so",
    "sq",
    "sr",
    "su",
    "sv",
    "sw",
    "ta",
    "te",
    "tg",
    "th",
    "tk",
    "tl",
    "tr",
    "tt",
    "uk",
    "ur",
    "uz",
    "vi",
    "yi",
    "yo",
    "zh",
    "yue",
)
V1_FORM_FIELDS: Final = ("initial_prompt", "language")
MAX_SUMMARY_INSTRUCTIONS_CHARS: Final = 20_000
SUMMARY_FIELDS: Final = ("transcript", "instructions")
CALL_FILE_FIELDS: Final = ("near", "far")
CALL_FORM_FIELDS: Final = ("initial_prompt", "language", "harmonize")

EpisodeKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{20}$")]
JobId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
UploadFileName = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}\.[a-z0-9]{1,5}$")]
Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]

OPERATOR_OWNER: Final = "operator"
OPERATOR_LABEL: Final = "operator"
OwnerId = Annotated[str, StringConstraints(pattern=r"^(operator|[0-9a-f]{32})$")]


@dataclass(frozen=True, slots=True)
class Principal:
    """Who a request's token belongs to: the label for logs and whoami, the owner for jobs."""

    label: str
    owner: str


OPERATOR_PRINCIPAL: Final = Principal(OPERATOR_LABEL, OPERATOR_OWNER)


def utc_now() -> datetime:
    """The default Clock."""
    return datetime.now(UTC)


def episode_key(source: str, show_id: str, guid: str) -> str:
    """Stable 20-hex-character key for an episode. The parts are not normalised."""
    if not source or not show_id or not guid:
        raise ValueError("source, show_id and guid must not be empty")
    if ":" in source or ":" in show_id:
        raise ValueError("source and show_id must not contain ':'")
    digest = hashlib.sha256(f"{source}:{show_id}:{guid}".encode()).hexdigest()
    return digest[:EPISODE_KEY_LENGTH]


def content_key(sha256_hex: str) -> str:
    """Key of content-identified audio: ``episode_key("local", "file", sha256_hex)``."""
    return episode_key("local", "file", sha256_hex)


_SHA256_GUID: Final = re.compile("sha256:[0-9a-f]{64}")


def youtube_key(video_id: str) -> str:
    """``episode_key("youtube", "youtube", "youtube:" + video_id)``; ValueError if not an id."""
    if YOUTUBE_ID.fullmatch(video_id) is None:
        raise ValueError("not a YouTube video id")
    return episode_key("youtube", YOUTUBE_SHOW_ID, GUID_YOUTUBE_PREFIX + video_id)


def source_key(source: Source, show_id: str, guid: str) -> str:
    """``content_key`` for upload and url (guid ``sha256:`` + 64 hex), ``youtube_key`` for
    youtube (guid ``youtube:`` + the video id), else ``episode_key``."""
    if source == "youtube":
        if show_id != YOUTUBE_SHOW_ID or not guid.startswith(GUID_YOUTUBE_PREFIX):
            raise ValueError("a youtube episode needs show_id 'youtube' and a youtube: guid")
        return youtube_key(guid[len(GUID_YOUTUBE_PREFIX) :])
    if source in AUDIO_SOURCES:
        if show_id != AUDIO_SHOW_ID or _SHA256_GUID.fullmatch(guid) is None:
            raise ValueError("an upload or url episode needs show_id 'audio' and a sha256 guid")
        return content_key(guid[len(GUID_SHA256_PREFIX) :])
    return episode_key(source, show_id, guid)


def is_episode_key(value: str) -> bool:
    return re.fullmatch("[0-9a-f]{20}", value) is not None


def format_hms(seconds: float) -> str:
    """``HH:MM:SS`` with the fraction floored and hours unbounded."""
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("seconds must be finite and non-negative")
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


_LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")


def scrub_surrogates(text: str) -> str:
    """Each lone surrogate (U+D800-U+DFFF) becomes U+FFFD; otherwise unchanged."""
    if _LONE_SURROGATE.search(text) is None:
        return text
    return _LONE_SURROGATE.sub("\ufffd", text)


def _scrub_value(value: object) -> object:
    if isinstance(value, str):
        return scrub_surrogates(value)
    if isinstance(value, tuple | list):
        cleaned = [_scrub_value(v) for v in value]
        if all(a is b for a, b in zip(cleaned, value, strict=True)):
            return value
        return type(value)(cleaned)
    return value


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _scrub(cls, value: object) -> object:
        return _scrub_value(value)


class RequestFields(Model):
    to: str
    instructions: str = ""
    title: str | None = None
    timestamp: AwareDatetime | None = None

    @field_validator("to", mode="after")
    @classmethod
    def _normalise_to(cls, v: str) -> str:
        try:
            return normalize_address(v)
        except ValueError:
            raise PydanticCustomError("to_invalid", "to must be one email address") from None

    @field_validator("instructions", mode="before")
    @classmethod
    def _none_instructions(cls, v: object) -> object:
        return "" if v is None else v

    @field_validator("instructions", mode="after")
    @classmethod
    def _normalise_instructions(cls, v: str) -> str:
        v = v.strip()
        if len(v) > MAX_INSTRUCTIONS_CHARS:
            raise PydanticCustomError(
                "instructions_too_long",
                f"instructions is too long (at most {MAX_INSTRUCTIONS_CHARS} characters)",
            )
        return v

    @field_validator("title", mode="after")
    @classmethod
    def _normalise_title(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if len(v) > MAX_TITLE_CHARS:
            raise PydanticCustomError(
                "title_too_long", f"title is too long (at most {MAX_TITLE_CHARS} characters)"
            )
        return v

    @field_validator("timestamp", mode="after")
    @classmethod
    def _check_timestamp(cls, v: datetime | None) -> datetime | None:
        if v is not None:
            try:
                v.astimezone(UTC)
            except OverflowError:
                raise PydanticCustomError(
                    "timestamp_out_of_range", "timestamp is out of range"
                ) from None
        return v


class TranscriptionRequest(RequestFields):
    """The JSON body of ``POST /transcriptions``."""

    url: str

    @field_validator("url", mode="after")
    @classmethod
    def _normalise_url(cls, v: str) -> str:
        return _normalise_request_url(v)


def _normalise_request_url(v: str) -> str:
    v = v.strip()
    if not v:
        raise PydanticCustomError("url_empty", "url must not be empty")
    if len(v) > MAX_URL_CHARS:
        raise PydanticCustomError(
            "url_too_long", f"url is too long (at most {MAX_URL_CHARS} characters)"
        )
    return v


class UploadFields(RequestFields):
    """The text fields of a multipart upload."""


class DecodeOptions(Model):
    """Per-request decoding options of a /v1 job. ``language`` None means detect."""

    initial_prompt: str | None = None
    language: str | None = None
    owner: OwnerId = OPERATOR_OWNER  # scopes the cache only; no engine reads it


class V1UploadFields(Model):
    """The text fields of a /v1 multipart upload."""

    initial_prompt: str | None = None
    language: str | None = None

    @field_validator("initial_prompt", mode="after")
    @classmethod
    def _normalise_prompt(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if len(v) > MAX_INITIAL_PROMPT_CHARS:
            raise PydanticCustomError(
                "initial_prompt_too_long",
                f"initial_prompt is too long (at most {MAX_INITIAL_PROMPT_CHARS} characters)",
            )
        return v

    @field_validator("language", mode="after")
    @classmethod
    def _normalise_language(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().lower()
        if not v:
            return None
        if v not in WHISPER_LANGUAGES:
            raise PydanticCustomError(
                "language_invalid",
                "language must be a Whisper language code such as 'en'; "
                "leave it out to detect the language",
            )
        return v


class LinkFields(V1UploadFields):
    """The JSON body of ``POST /v1/links``."""

    url: str

    @field_validator("url", "initial_prompt", "language", mode="before")
    @classmethod
    def _must_be_string(cls, v: object, info: ValidationInfo) -> object:
        if v is None and info.field_name != "url":
            return None
        if not isinstance(v, str):
            raise PydanticCustomError("field_not_string", f"{info.field_name} must be a string")
        return v

    @field_validator("url", mode="after")
    @classmethod
    def _normalise_url(cls, v: str) -> str:
        return _normalise_request_url(v)


class CallFields(V1UploadFields):
    """The text fields of POST /v1/calls: V1UploadFields plus ``harmonize`` (default true)."""

    harmonize: bool = True

    @field_validator("harmonize", mode="before")
    @classmethod
    def _parse_harmonize(cls, v: object) -> object:
        if isinstance(v, bool):  # a model's own dump, never a form value
            return v
        if isinstance(v, str):
            word = v.strip().lower()
            if word == "true":
                return True
            if word == "false":
                return False
        raise PydanticCustomError("harmonize_invalid", "harmonize must be 'true' or 'false'")


class SummaryFields(Model):
    """The JSON body of POST /v1/summaries. Both kept verbatim (not stripped)."""

    transcript: str
    instructions: str

    @field_validator("transcript", mode="after")
    @classmethod
    def _check_transcript(cls, v: str) -> str:
        if not v.strip():
            raise PydanticCustomError("transcript_empty", "transcript must not be empty")
        return v

    @field_validator("instructions", mode="after")
    @classmethod
    def _check_instructions(cls, v: str) -> str:
        if not v.strip():
            raise PydanticCustomError("instructions_empty", "instructions must not be empty")
        if len(v) > MAX_SUMMARY_INSTRUCTIONS_CHARS:
            raise PydanticCustomError(
                "summary_instructions_too_long",
                f"instructions is too long (at most {MAX_SUMMARY_INSTRUCTIONS_CHARS} characters)",
            )
        return v


class SummaryInput(Model):
    """The staged input file of a summary job: what the worker sends to the model."""

    transcript: str
    instructions: str


class SummaryResult(Model):
    """What a Summarizer returns. The runner stores it only if check_result accepts it."""

    text: str
    model: str
    finish_reason: str | None  # "stop", "length", or the server's other value
    prompt_tokens: int | None = Field(None, ge=0)
    completion_tokens: int | None = Field(None, ge=0)
    context_tokens: int | None = Field(None, gt=0)
    warnings: tuple[str, ...] = ()


def summary_input_bytes(fields: SummaryFields) -> bytes:
    """The canonical JSON of a summary's input, so identical requests hash alike."""
    return json.dumps(
        {"instructions": fields.instructions, "transcript": fields.transcript},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def decode_key(content_sha256: str, options: DecodeOptions) -> str:
    """Key of the transcript of this audio made with these options (20 hex)."""
    if re.fullmatch("[0-9a-f]{64}", content_sha256) is None:
        raise ValueError("content_sha256 must be 64 lower-case hex characters")
    parts: list[str | None] = ["v1", content_sha256, options.initial_prompt, options.language]
    if options.owner != OPERATOR_OWNER:
        parts.append("owner:" + options.owner)
    payload = json.dumps(
        parts,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:EPISODE_KEY_LENGTH]


class EpisodeRef(Model):
    source: Source
    show_id: str
    episode_id: str
    country: str
    url: str


class Episode(Model):
    key: EpisodeKey
    source: Source
    show_id: Annotated[str, Field(min_length=1)]
    episode_id: str
    guid: Annotated[str, Field(min_length=1)]
    title: str
    show_title: str
    published_at: AwareDatetime | None
    duration_s: Seconds | None
    audio_url: str
    feed_url: str | None
    url: str
    description: str = ""
    feed_guid: str | None = None  # the matched feed item's <guid> (valid_guid), else None
    published_date_only: bool = False  # published_at is a calendar date at 00:00 UTC

    @field_validator("show_id")
    @classmethod
    def _no_colon(cls, value: str) -> str:
        if ":" in value:
            raise ValueError("show_id must not contain ':'")
        return value

    @model_validator(mode="after")
    def _key_matches(self) -> Self:
        if self.key != source_key(self.source, self.show_id, self.guid):
            raise ValueError("key does not match source, show_id and guid")
        return self


class Segment(Model):
    start: Seconds
    end: Seconds
    text: str
    speaker: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end < self.start:
            raise ValueError("end must be >= start")
        return self


class Transcript(Model):
    episode_key: EpisodeKey
    language: str | None
    duration_s: Seconds
    model: str
    segments: tuple[Segment, ...] = ()
    warnings: tuple[str, ...] = ()
    asr_profile: str | None = None  # backend, model and options; None before step 24

    def to_text(self) -> str:
        """One ``[HH:MM:SS] text`` line per segment; the content of ``transcript.txt``."""
        lines: list[str] = []
        for seg in self.segments:
            text = " ".join(seg.text.split())
            marker = f"[{format_hms(seg.start)}]"
            lines.append(f"{marker} {text}" if text else marker)
        return "".join(line + "\n" for line in lines)


class ShareRecord(Model):
    """Content of ``shared.json``: the earliest time the episode was shared."""

    episode_key: EpisodeKey
    first_shared_at: AwareDatetime


class ChannelResult(Model):
    """One channel of a finished call."""

    status: ChannelStatus
    reason: str | None  # the skip reason, else None
    peak_dbfs: float | None = Field(None, allow_inf_nan=False)  # None: digital zero
    language: str | None  # None when skipped or no speech
    duration_s: Seconds | None  # None when skipped or no speech
    no_speech: bool = False  # transcribed, but the engine found no speech (nothing cached)


class CallChannels(Model):
    near: ChannelResult
    far: ChannelResult


class JobResult(Model):
    duration_s: Seconds  # Transcript.duration_s of the finished job
    language: str | None = None  # the transcript's language
    channels: CallChannels | None = None  # call jobs only; older rows load without it


class SummaryRecord(Model):
    """summaries/<job_id>/summary.json."""

    job_id: JobId
    backend: str
    model: str
    text: str
    warnings: tuple[str, ...] = ()
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    context_tokens: int | None = None
    created_at: AwareDatetime


class Job(Model):
    id: JobId
    kind: JobKind
    status: JobStatus
    stage: Stage | None = None
    source: Source = "apple_podcasts"
    url: str | None  # apple_podcasts: canonical URL; url: the direct URL; upload: None
    to: str | None = None  # normalised; None only on jobs enqueued before step 24
    instructions: str = ""
    title: str | None = None
    upload_file: UploadFileName | None = None  # upload: the staged file's name under data/uploads
    upload_name: str | None = None  # upload: the client's file name, cleaned
    content_sha256: Sha256Hex | None = None  # upload: sha256 of the staged bytes
    episode_key: EpisodeKey | None = None
    attempts: int = Field(0, ge=0)
    run_after: AwareDatetime
    error: str | None = None
    warnings: tuple[str, ...] = ()
    result: JobResult | None = None
    shared_at: AwareDatetime
    created_at: AwareDatetime
    updated_at: AwareDatetime
    heartbeat_at: AwareDatetime | None = None
    # The requester's UTC offset in minutes, from the request's timestamp; None means UTC.
    utc_offset_min: int | None = Field(None, ge=-MAX_UTC_OFFSET_MIN, le=MAX_UTC_OFFSET_MIN)
    delivery_state: DeliveryState | None = None
    message_id: str | None = None
    sent_at: AwareDatetime | None = None
    resent: bool = False
    delivery: Delivery = "mail"
    initial_prompt: str | None = None  # /v1 only; cleared by a purge
    language: str | None = None  # /v1 only: the requested language; None means detect
    purged_at: AwareDatetime | None = None
    far_upload_file: UploadFileName | None = None  # call: the far channel's staged file
    far_content_sha256: Sha256Hex | None = None  # call: sha256 of the far channel's bytes
    harmonize: bool | None = None  # call only
    owner: OwnerId = OPERATOR_OWNER  # the token holder who made a /v1 job

    def is_link(self) -> bool:
        """A /v1 job made from a link: delivery 'none', kind 'ingest', source not 'upload'."""
        return self.delivery == "none" and self.kind == "ingest" and self.source in LINK_SOURCES

    def decode_options(self) -> DecodeOptions | None:
        """None for a mail job or a summary, else the options of this /v1 job."""
        if self.delivery == "mail" or self.kind == "summary":
            return None
        return DecodeOptions(
            initial_prompt=self.initial_prompt, language=self.language, owner=self.owner
        )

    @model_validator(mode="after")
    def _delivery_rules(self) -> Self:
        if self.delivery == "none":
            upload_shape = self.source == "upload" and self.title is None
            link_shape = (
                self.kind == "ingest" and self.source in LINK_SOURCES and self.upload_file is None
            )
            if (
                not (upload_shape or link_shape)
                or self.to is not None
                or self.instructions != ""
                or self.upload_name is not None
                or self.delivery_state is not None
            ):
                raise ValueError(
                    "a delivery-free job is an upload, or a link job, with no recipient or mail"
                )
        elif (
            self.initial_prompt is not None
            or self.language is not None
            or self.purged_at is not None
        ):
            raise ValueError("only a delivery-free job has decode options or a purge")
        if self.delivery == "mail" and self.owner != OPERATOR_OWNER:
            raise ValueError("a mail job belongs to the operator")
        return self

    @model_validator(mode="after")
    def _summary_rules(self) -> Self:
        if self.kind == "summary" and (
            self.delivery != "none"
            or self.source != "upload"
            or self.upload_file is None
            or not self.upload_file.endswith(".json")
            or self.initial_prompt is not None
            or self.language is not None
        ):
            raise ValueError("a summary job is a delivery-free upload of a .json input")
        return self

    @model_validator(mode="after")
    def _call_rules(self) -> Self:
        if self.kind == "call":
            if (
                self.delivery != "none"
                or self.source != "upload"
                or self.upload_file is None
                or self.content_sha256 is None
                or self.far_upload_file is None
                or self.far_content_sha256 is None
                or self.harmonize is None
            ):
                raise ValueError("a call job is a delivery-free upload of two channels")
        elif (
            self.far_upload_file is not None
            or self.far_content_sha256 is not None
            or self.harmonize is not None
        ):
            raise ValueError("only a call job has a far channel or harmonize")
        return self

    def transcript_keys(self) -> tuple[str, ...]:
        """Decode keys of the cached transcripts this /v1 job reads: one for a transcription,
        near's then far's for a call (one when the two hashes are equal), none for a mail
        job or a summary."""
        options = self.decode_options()
        if options is None or self.content_sha256 is None:
            return ()
        keys = [decode_key(self.content_sha256, options)]
        if self.kind == "call" and self.far_content_sha256 is not None:
            far = decode_key(self.far_content_sha256, options)
            if far not in keys:
                keys.append(far)
        return tuple(keys)

    @model_validator(mode="after")
    def _delivery_requirements(self) -> Self:
        if self.delivery_state in ("sending", "sent") and self.message_id is None:
            raise ValueError("a delivery in progress or done requires message_id")
        if self.delivery_state == "sent" and self.sent_at is None:
            raise ValueError("a sent delivery requires sent_at")
        return self

    @model_validator(mode="after")
    def _kind_requirements(self) -> Self:
        if self.source == "upload":
            if self.url is not None:
                raise ValueError("an upload job must not have a url")
            if self.upload_file is None or self.content_sha256 is None:
                raise ValueError("an upload job requires upload_file and content_sha256")
        else:
            if self.url is None and not (self.delivery == "none" and self.purged_at is not None):
                raise ValueError("a job requires url")
            if self.upload_file is not None:
                raise ValueError("only an upload job has upload_file")
        return self


def v1_kind(job: Job) -> V1Kind:
    """/v1's name for the job's kind."""
    if job.kind == "summary":
        return "summary"
    return "call" if job.kind == "call" else "transcription"
