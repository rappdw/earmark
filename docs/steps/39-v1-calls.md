# Step 39: Two-channel calls on /v1, and whoami

The brief's rules are the spec, agreed with earshot with the operator's go (2026-11-30): the
fields of `POST /v1/calls`, the silence skip, the merge order, the harmonize rule, the
transcript additions, `whoami`, contract 1.2. This plan does not reopen them. Where the brief is
silent, the plan decides; each such decision is listed in section 8.

## Decisions the user should know about

1. **Contract section numbers stay put.** Sections 1 to 12 keep their numbers (the brief
   cites section 9, 10 and 12). The new text goes in new sections 13 to 16, and "Revisions"
   moves from 13 to 17. The fixture's `about` line says "earmark /v1/calls section 5"; that
   text is earshot's, pinned by hash, and does not match. The contract cites the fixture by
   path and sha256 instead. (8.1)
2. **A channel with no speech in it does not fail the call.** The brief does not cover it. A
   muted operator's mic (noise above -70 dBFS, no words) is a likely case: Whisper's VAD finds
   nothing and the engine raises "no speech found". Here that channel stays `transcribed`,
   contributes no segments, has `language` and `duration_s` `null`, and adds the warning
   `no speech found on the near channel`. The job fails only when no channel has any speech.
   This outcome is not cached, so a repeat request transcribes that channel again. (8.2)
3. **A skipped channel's `duration_s` is `null`.** Only the first 300 s are decoded to
   measure the peak, so the full length of a skipped channel is not known. (8.3)
4. **DELETE follows shared transcripts transitively.** Deleting a call deletes both channel
   transcripts. Every finished job sharing either one is deleted too, with its own other
   transcripts, until nothing more is shared. This is section 9's rule applied to each channel.
   For transcription jobs alone it purges exactly the same set as today. A skipped channel's
   transcript key counts as well, so the rule needs no stored per-channel state. (8.4)
5. **Peaks are rounded to one decimal before the -70.0 comparison**, as earshot's ffmpeg
   `volumedetect` output is. `peak_dbfs` is that rounded value. (8.5)
6. **A worker without PyAV fails call jobs.** The peak is measured with PyAV, from the
   `transcribe` extra. The default images include it. A `remote`-ASR install built without
   the extra fails each call job with a message that names the extra, and the worker warns at
   startup. (8.6)
7. **New error texts:** the 415 for a call that is not multipart, the file-count 422 naming
   `near` or `far`, the unknown-field 422 listing the call's fields, `harmonize must be 'true'
   or 'false'`, and the summary route's 409 on a call. (8.7)

Nothing here is blocked. No dependency is added.

## 1. Outcome

`POST /v1/calls` takes a call recording's `near` (the operator's mic) and `far` (the call
tap) channels in one multipart request and queues one job of kind `call`. The worker measures
each channel's peak over its first 300 s, skips a dead channel, and transcribes the other
channel or both, one after the other. Each channel's transcript is the same cached transcript
that `/v1/transcriptions` makes of that audio with those options. `GET
/v1/jobs/{id}/transcript` merges the two channel transcripts into one list in which each
segment is marked `near` or `far`. With harmonize on (the default), it drops the near copies
of remote speech by earshot's rule, so the merge is computed per request and never
re-transcribes anything. `DELETE` purges both channels under section 9's sharing rule.
`GET /v1/whoami` answers `{"label": "operator", "api_version": "1.2"}`. `contract/api-v1.md`
becomes 1.2 with its pin, examples and revision row, and the docs follow. `/v1/transcriptions`
behaves exactly as before.

## 2. Findings

### 2.1 The shared fixture and the reference

- `sha256sum tests/fixtures/calls/harmonize.json` gives
  `cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5`, the brief's hash.
- I loaded earshot's `harmonize_channels` from `~/.cache/earmark-step39-ref/earshot_reference.py`
  with `importlib` and ran it over the 16 cases (scratch script, `python3 -I`). All 16 give
  their `dropped` indexes. The fixture's `rule` is `{"min_overlap": 0.5, "ratio": 0.8}`, and
  the reference's defaults are the same. (I removed the `__pycache__` that this created next
  to the reference.)
- Reference details the implementation must reproduce:
  - Far segments are sorted by `(start, end or start)`. The sort is stable, so equal keys
    keep their input order.
  - For each near segment: `ns = float(start or 0.0)` and `ne = float(end or ns)`. It finds
    the last far segment with `start < ne` (`bisect_left(starts, ne) - 1`). From there it walks
    **backwards** while `start >= ns - longest`, where `longest` is the longest far segment.
    It adds `ov = min(ne, fe) - max(ns, fs)` when `ov > 0`, and collects texts in that
    (descending) order. Finally it reverses the texts into time order.
  - **Sum in the same order.** Floating-point addition is not associative, so a fraction
    right at 0.5 could flip if the sum ran in another order. Implement the same descending
    walk. Do not write an ascending loop.
  - `difflib.SequenceMatcher(None, a, b)` with default arguments (autojunk on), and `ratio() >=
    0.8`.
  - It returns the kept segments **as the same objects**, in input order, and the count it
    dropped.
- The reference's silence check runs ffmpeg on the original file, which earmark does not
  have. earmark measures the peak with PyAV instead (2.2).

### 2.2 The peak "as decoded for transcription"

- I read `faster_whisper/audio.py` from the faster-whisper 1.2.1 wheel, the version in
  `uv.lock`, downloaded into the scratch directory with sha256
  `79a66ad5…a7`. `decode_audio(path, sampling_rate=16000)` does the following:
  - opens the file with `av.open(path, mode="r", metadata_errors="ignore")`;
  - decodes `audio=0`, skipping frames that raise `av.error.InvalidDataError`, and sets
    `frame.pts = None` ("Ignore timestamp check");
  - resamples with `AudioResampler(format="s16", layout="mono", rate=16000)`, flushes with
    `None`, and divides by 32768.0.

  So the decoded peak is `max|s16| / 32768`. The smallest non-zero peak is 1/32768, which is
  -90.3 dBFS. A clipped -32768 sample needs an int32 cast before `abs` (int16 overflows).
- I checked this in a scratch venv with `av==18.1.0` (the locked version) and numpy 2.5.5.
  This was outside the project `.venv`, and the venv has been removed. A streaming meter
  (resample frame by frame, stop after 300 × 16000 samples, flush only when the file ended
  first) gave the same peak as `decode_audio` on every file:

  | File | `decode_audio` | Meter |
  |---|---|---|
  | 16 kHz mono tone, amplitude 8000 | -12.2 | -12.2 |
  | Digital zero | no signal | no signal |
  | ±1 LSB | -90.3 | -90.3 |
  | Amplitude 9 | -72.2 | -72.2 |
  | 44.1 kHz stereo, one side silent | -18.3 | -18.3 |
  | ±full scale | 0.0 | 0.0 |
  | 16 kHz FLAC written by PyAV | -12.2 | -12.2 |

  A 1 s limit read exactly 16000 samples. The stereo downmix averages the two channels, which
  is why one silent side costs about 6 dB.
- **Bad input.** Text bytes open without error, with **0 audio streams**, and then
  `decode(audio=0)` raises `IndexError`. faster-whisper's runtime maps this to
  `no audio stream`. An empty file and a truncated RIFF header raise
  `av.error.InvalidDataError`, which is a `ValueError` subclass. The meter checks
  `container.streams.audio` before decoding, and maps `InvalidDataError` and `EOFError`
  (`faster_whisper.DECODE_ERROR_NAMES`) to `UnusableAudioError`.
- **Dead end:** do not call `runtime.decode_audio` to measure. It decodes the whole file, about
  230 MB of float32 per hour at 16 kHz, only to read 300 s of it.
- `round(20*log10(p), 1)`:

  | Amplitude | dBFS |
  |---|---|
  | 1 | -90.3 |
  | 3 | -80.8 |
  | 6 | -74.7 |
  | 10 | -70.3 |
  | 11 | -69.5 |
  | 8192 | -12.0 |
  | 16384 | -6.0 |
  | 32767 | `-0.0`, normalise it to `0.0` |

  `round(-69.95, 1) == -70.0`, so a value that rounds to -70.0 is skipped.

### 2.3 The code as it is

- `api/upload.py` handles exactly one file field, `file`. The body limit is
  `max_file_bytes + 128 KiB`. File data from one `parser.write` is buffered in `state.pending`
  and written to the single `state.writer`. **With two file fields, one network chunk can end
  `near` and begin `far`**, so pending data must carry its writer, and the size check is per
  writer.
- `ONE_FILE` is `"the form must have exactly one file field named 'file'"`, which is the same
  text as a `'{name}'` template filled in with `file`.
- `jobs.mark_purged` finds the jobs that share a transcript by equal `dedupe_key`. A call's
  key covers both files and `harmonize`, so the purge needs another way to find them: the
  transcript keys (5.6).
- `jobs.active_upload_files()` returns only `upload_file`. **A call's `far` file must be added
  to it**, or the API's startup sweep deletes the staged far audio of a queued call.
  `Staging.release(job)` must remove both files.
- `decode_key(sha, options)` is the one cache key for `/v1` transcripts.
  `transcribe.base.decoded_key_for(episode, options)` gives the same key from an upload
  episode. A call's channel built with `sources.audio_episode(job, sha)` and
  `job.decode_options()` therefore lands in the same `transcripts/<decode_key>/` as a
  `/v1/transcriptions` job with that audio and those options. No new cache is needed.
- `FakeTranscriber` returns the same segments for every episode. The call tests need a
  different script per channel, so it gains per-key `scripts` and `languages`.
- The jobs table's `kind` has a `CHECK (kind IN ('ingest', 'summary'))`, and SQLite cannot
  alter a CHECK. A new kind means a table rebuild, as migrations `0004` and `0006` did.
- Starlette 1.10.0 (installed): `Request.state` wraps `scope["state"]`, which uvicorn and the
  TestClient copy for each request (`self.app_state.copy()`). The bearer middleware can
  therefore set the token's label in `scope["state"]` for the route to read, safely per
  request. Step 40 sets other labels the same way.
- `tests/test_docs.py::test_readme_http_api_lists_every_route` compares the README's route
  paragraph with the router, so the README must list both new routes.
- `contract/api-v1.md`'s tests check: the hash pin, the examples (`EXAMPLE_NAMES`,
  `build_examples`), that the section 10 table equals the code's messages, the section
  numbers 1 to 13, and the revisions in section 13.

### 2.4 Step 40, read for shape

Step 40 adds an owner to every `/v1` job, per-person dedupe and per-person transcript caches,
and makes `whoami` return the token's label. To make that one change and not a rework:

- **One function computes a job's transcript keys:** `Job.transcript_keys()`. The runner, the
  transcript reader and the purge all use it, or `decode_key` through
  `job.decode_options()`. Step 40 puts the owner into that one place.
- **The purge closure** queries candidates by content hash and then filters by transcript
  key in Python. Step 40 adds an owner filter to that query.
- **Dedupe keys** are built in one function for each kind. Step 40 adds the owner to each.
- **`whoami`** reads the label the middleware put in the request scope.
- Nothing here relies on a cache being shared across tokens. Sharing happens only through
  equal transcript keys, which step 40 makes per person.

## 3. Files

| File | Change |
|---|---|
| `src/earmark/calls.py` | **New**, standard library and `earmark.models` only. Constants; `peak_dbfs`, `skip_reason`, `decide_skips`; `norm_text`, `harmonize`; `CallSegment`, `merge_channels`, `call_text`; `ChannelInput` and `call_channels(job)`. |
| `src/earmark/transcribe/levels.py` | **New.** `PyAvLevelMeter`, which imports `av` and `numpy` only inside `peak`, and `pyav_available()`. |
| `src/earmark/models.py` | `JobKind` and `V1Kind` add `call`; `CallChannel`, `ChannelStatus`; `CALL_FILE_FIELDS`, `CALL_FORM_FIELDS`; `CallFields`; `harmonize_invalid` in `REQUEST_ERROR_TYPES`; `ChannelResult`, `CallChannels`; `JobResult.channels`; `Job.far_upload_file`, `far_content_sha256`, `harmonize`, `_call_rules`, `transcript_keys()`; `v1_kind`. |
| `src/earmark/db.py` | Migration `0007_calls` (table rebuild). |
| `src/earmark/jobs.py` | `NewJob` fields; `_validate` for a call; `_call_dedupe_key`; the INSERT and `_row_to_job` columns; `PurgeGroup`, `purge_group`, and `mark_purged` by closure; `active_upload_files` with far files. |
| `src/earmark/staging.py` | `upload_files(job)`; `release` removes both of a call's files. |
| `src/earmark/pipeline/stages.py` | `LevelMeter` Protocol; `Backends.meter: LevelMeter \| None = None`. |
| `src/earmark/fakes.py` | `FakeLevelMeter` (a stdlib WAV reader); `FakeTranscriber(scripts=, languages=)`; `FakeBackends.meter`. |
| `src/earmark/pipeline/factory.py` | `METERS` registry keyed by `asr_backend`; `build_backends` sets `meter`; `build_worker` warns when PyAV is missing. |
| `src/earmark/pipeline/runner.py` | `run` dispatches `kind == "call"` to `_call`, which returns a `JobResult`. |
| `src/earmark/api/upload.py` | `receive_files` (several file fields), `ReceivedFiles`, `ONE_FILE_NAMED`. `receive_upload` keeps its signature and becomes a wrapper. |
| `src/earmark/api/auth.py` | `OPERATOR_LABEL`, `TOKEN_LABEL_STATE`, `token_label(request)`. The middleware sets the label on success. |
| `src/earmark/api/v1.py` | `API_V1_VERSION = "1.2"`; `POST /v1/calls`; `GET /v1/whoami`. |
| `src/earmark/api/schemas.py` | `V1Whoami`. |
| `src/earmark/submission.py` | `Intake.submit_call`. |
| `src/earmark/v1_jobs.py` | `CALL_ONLY_MULTIPART`, `NOT_A_SUMMARY_CALL`, `NO_SPEECH_WARNING`; the call transcript views; `read_call_transcript` (dispatched from `read_v1_transcript`); `read_v1_summary`'s 409 for a call; `purge_job` by closure. |
| `src/earmark/cli.py` | `_job_lines`: subject `call` for a call job. |
| `contract/api-v1.md` | Version 1.2 (4.10). |
| `tests/fixtures/calls/harmonize.json` | Unchanged (already committed, pinned). |
| `tests/wav_helpers.py` | **New.** `wav_bytes`, `square`, `silence`, `concat`. |
| `tests/calls_env.py` | **New.** A `CallEnv` over `v1_env`: `post_call`, `submit_call`, `scripted(...)`. |
| `tests/test_calls.py` | **New.** The pure logic, with the fixture table and its pin. |
| `tests/test_levels.py` | **New.** Both meters (PyAV under `slow`). |
| `tests/test_api_v1_calls.py` | **New.** End to end through the API and the worker on the fakes. |
| `tests/test_jobs_calls.py` | **New.** Store: enqueue, dedupe, closure, staging queries, migration. |
| `tests/test_leaks.py` | **Add** `test_v1_call_job_leaks_nothing` and `test_whoami_leaks_nothing`; existing tests unchanged. |
| `tests/test_api_v1_contract.py`, `tests/api_v1_examples.py` | The pin, messages, statuses, sections, revisions, the new examples, and the frozen 1.1 bodies. |
| `tests/test_stages.py`, `tests/test_factory.py` | Meter conformance; `METERS` covers every `AsrBackend`; the warning; light imports. |
| `tests/test_docs.py` | Deploy §20 covers calls and whoami. |
| `README.md` | The routes paragraph and the `/v1` paragraph. |
| `docs/deploy.md` | §20: new 20.7 and 20.8, and 20.6 covers calls. |
| `docs/ARCHITECTURE.md` | Already edited by this plan (8.9). Change it only where the code had to differ, and say so. |
| `CLAUDE.md` | "The service today (after step 39)": one clause on calls and `whoami`. |

## 4. Interfaces

### 4.1 `models.py`

```python
JobKind = Literal["ingest", "summary", "call"]
V1Kind = Literal["transcription", "summary", "call"]
CallChannel = Literal["near", "far"]
ChannelStatus = Literal["transcribed", "skipped"]
CALL_FILE_FIELDS: Final = ("near", "far")
CALL_FORM_FIELDS: Final = ("initial_prompt", "language", "harmonize")
# REQUEST_ERROR_TYPES gains "harmonize_invalid"


class CallFields(V1UploadFields):
    """The text fields of POST /v1/calls. initial_prompt and language as V1UploadFields."""

    harmonize: bool = True
    # field_validator("harmonize", mode="before"): a str is stripped and lower-cased;
    # "true" -> True, "false" -> False; anything else (including "", "1", "yes", a non-str)
    # raises PydanticCustomError("harmonize_invalid", "harmonize must be 'true' or 'false'").
    # pydantic's lax bool parsing must never see the raw value.


class ChannelResult(Model):
    status: ChannelStatus
    reason: str | None  # the skip reason, else None
    peak_dbfs: float | None  # rounded to 0.1, finite; None = digital zero
    language: str | None  # None when skipped or no speech
    duration_s: Seconds | None  # None when skipped or no speech
    no_speech: bool = False  # transcribed, but the engine found no speech (nothing cached)


class CallChannels(Model):
    near: ChannelResult
    far: ChannelResult


class JobResult(Model):
    duration_s: Seconds
    language: str | None = None
    channels: CallChannels | None = None  # call jobs only; older rows load without it
```

`Job` gains `far_upload_file: UploadFileName | None = None`,
`far_content_sha256: Sha256Hex | None = None`, and `harmonize: bool | None = None`.

- **`_call_rules` validator.** When `kind == "call"`:
  - `delivery == "none"` and `source == "upload"`;
  - all of `upload_file`, `content_sha256`, `far_upload_file`, `far_content_sha256` and
    `harmonize` are set.

  For any other kind, `far_upload_file`, `far_content_sha256` and `harmonize` are `None`. The
  existing validators already cover the rest: no `to`, `instructions`, `title` or
  `upload_name`.
- **`decode_options()`** is unchanged. It already returns the options for a call, which is
  delivery `none` and not a summary.

```python
def transcript_keys(self) -> tuple[str, ...]:
    """Decode keys of the cached transcripts this /v1 job reads: (decode_key(content_sha256,
    options),) for a transcription; near's then far's for a call (one entry when the two
    hashes are equal); () for a mail job or a summary. The one place step 40 changes."""

def v1_kind(job: Job) -> V1Kind:   # "summary" | "call" | "transcription"
```

### 4.2 `db.py`: migration `0007_calls`

Use 0006's pattern: `CREATE TABLE jobs_0007 (...) STRICT` with every 0006 column, then:

- change `kind`'s check to `CHECK (kind IN ('ingest', 'summary', 'call'))`;
- add `far_upload_file TEXT`, `far_content_sha256 TEXT`, and
  `harmonize INTEGER CHECK (harmonize IN (0, 1))`;
- `INSERT INTO jobs_0007 (<all 0006 columns>) SELECT <all 0006 columns> FROM jobs`, so the new
  columns are NULL;
- `DROP TABLE jobs` and `ALTER TABLE jobs_0007 RENAME TO jobs`;
- recreate the three indexes `jobs_active_dedupe`, `jobs_by_status` and `jobs_by_dedupe`,
  exactly as before.

There are no new indexes and no foreign keys. `SCHEMA_VERSION` becomes 7. Per-channel results
go in the existing `result` JSON (`JobResult.channels`), so they need no column.

### 4.3 `jobs.py`

```python
@dataclass(frozen=True, slots=True)
class NewJob:
    ...  # existing fields, then:
    far_upload_file: str | None = None
    far_content_sha256: str | None = None
    harmonize: bool | None = None

def _call_dedupe_key(near_sha: str, far_sha: str, initial_prompt: str | None,
                     language: str | None, harmonize: bool) -> str:
    """sha256 of json ["call", "sha256:"+near, "sha256:"+far, initial_prompt, language,
    harmonize] (ensure_ascii=False, separators=(",", ":")). The first element differs from
    every other kind's key, and order matters: near and far swapped is another request."""

@dataclass(frozen=True, slots=True)
class PurgeGroup:
    job: Job                     # the named job
    jobs: tuple[Job, ...]        # the named job first, then the others by seq
    keys: frozenset[str]         # the union of their transcript_keys()

class JobStore:
    def purge_group(self, job_id: str) -> PurgeGroup:
        """Read-only. The finished jobs that DELETE would purge with job_id (5.6).
        Raises JobNotFoundError (unknown, mail job, bad id) and JobActiveError (queued,
        running). A summary or an already purged job: a group of that job alone."""
    def mark_purged(self, job_id: str) -> list[Job]:  # same signature; closure for ingest/call
    def active_upload_files(self) -> set[str]:        # upload_file and far_upload_file
```

- **`_validate` for a call** (`kind == "call"`) requires:
  - `delivery == "none"` and `source == "upload"`;
  - no `to`, `instructions`, `title`, `upload_name` or `url`;
  - `upload_file`, `content_sha256`, `far_upload_file`, `far_content_sha256` all set, and
    `harmonize is not None`.

  The subject it returns is `"sha256:" + content_sha256`, which is not otherwise used for a
  call. Every other kind must have `far_*` and `harmonize` `None`, or `ValueError`.
- **`enqueue`** checks `kind == "call"` first, then the existing summary, `/v1` and mail
  branches. It inserts the three new columns, with `harmonize` as `int` or NULL.
- **`_row_to_job`** reads `harmonize` as `None if row is None else bool(row)`.

### 4.4 `calls.py` (pure)

```python
SILENT_PEAK_DBFS: Final = -70.0
PEAK_WINDOW_S: Final = 300.0
HARMONIZE_MIN_OVERLAP: Final = 0.5
HARMONIZE_RATIO: Final = 0.8
SILENT_NO_SIGNAL: Final = "silent (no signal)"


def peak_dbfs(peak: float) -> float | None:
    """None when peak == 0.0 (digital zero); else round(20*log10(peak), 1) + 0.0 (no -0.0).
    ValueError for a peak outside [0, 1] or not finite."""


def skip_reason(dbfs: float | None) -> str:
    """'silent (no signal)' for None, else f'silent (peak {dbfs:.1f} dB)'."""


@dataclass(frozen=True, slots=True)
class SkipDecision:
    near: str | None  # the reason the near channel is skipped, or None to transcribe it
    far: str | None


def decide_skips(near_dbfs: float | None, far_dbfs: float | None) -> SkipDecision:
    """silent(x) := x is None or x <= SILENT_PEAK_DBFS. A channel is skipped only when it is
    silent and the other is not; when both are silent, neither is skipped."""


def norm_text(text: str | None) -> str:
    """NFKC, casefold, every char with isalnum() False -> ' ', split, ' '.join."""


class HarmonizeSegment(Protocol):
    @property
    def channel(self) -> str: ...
    @property
    def start(self) -> float | None: ...
    @property
    def end(self) -> float | None: ...
    @property
    def text(self) -> str | None: ...


def harmonize[S: HarmonizeSegment](segments: Sequence[S]) -> tuple[list[S], int]:
    """earshot's rule (5.4). Returns the kept segments as the same objects in input order,
    and how many near segments were dropped."""


@dataclass(frozen=True, slots=True)
class CallSegment:
    start: float
    end: float
    text: str
    channel: CallChannel


def merge_channels(near: Sequence[Segment], far: Sequence[Segment]) -> list[CallSegment]:
    """One list sorted by (start, end, 0 for near / 1 for far); stable within a channel."""


def call_text(segments: Sequence[CallSegment]) -> str:
    """'[HH:MM:SS] near: text\\n' per segment (format_hms(start); text whitespace-collapsed;
    '[HH:MM:SS] near:' when the text is empty), ''.join; '' for no segments."""


@dataclass(frozen=True, slots=True)
class ChannelInput:
    channel: CallChannel
    upload_file: str
    content_sha256: str


def call_channels(job: Job) -> tuple[ChannelInput, ChannelInput]:
    """(near, far) of a call job; ValueError for another kind."""
```

### 4.5 The meter: stage, fake, real, factory

```python
# pipeline/stages.py
class LevelMeter(Protocol):
    def peak(self, audio: Path, max_seconds: float, /) -> float:
        """The largest |sample| in [0.0, 1.0] over the first max_seconds of the audio as
        decoded for transcription (16 kHz mono; s16 / 32768). Raises UnusableAudioError when
        the file is not decodable audio or decodes to no samples, PermanentError when the
        meter cannot run on this worker."""
        ...


@dataclass(frozen=True, slots=True)
class Backends:
    ...
    summarizer: Summarizer | None = None
    meter: LevelMeter | None = None  # None: call jobs fail permanently (METER_MISSING)
```

- **`FakeLevelMeter(FakeStage[MeterCall])`** in `fakes.py`, with
  `MeterCall(audio: Path, max_seconds: float)`. It records the call, then raises any queued
  failure. Then it reads the file with `wave`:
  - `wave.Error` or `EOFError` becomes
    `UnusableAudioError(f"could not decode {audio.name}: not a WAV file")`;
  - anything but 1 channel at 2 bytes per sample becomes
    `UnusableAudioError(f"could not decode {audio.name}: the fake meter reads 16-bit mono WAV only")`;
  - it reads `min(nframes, int(max_seconds * framerate))` frames;
  - zero frames becomes `UnusableAudioError(f"{audio.name} contains no audio")`;
  - it returns `max(abs(s)) / 32768`, using `array("h")` (byteswap on a big-endian host). The
    WAV's own frame rate is honoured, so a test can cover the 300 s window with a small,
    low-rate file. `computed` counts the files it read.
- **`PyAvLevelMeter`** in `transcribe/levels.py` follows 2.2:
  - It imports `av`, `av.error` and `numpy` with `importlib.import_module` inside `peak`.
    `ModuleNotFoundError` or `ImportError` raises `PermanentError(METER_MISSING)`.
  - It opens the file with `av.open(str(audio), mode="r", metadata_errors="ignore")`.
  - No audio stream raises
    `UnusableAudioError(f"could not decode {audio.name}: no audio stream")`.
  - It decodes `audio=0`, skipping frames that raise `InvalidDataError`. It sets
    `frame.pts = None` and resamples with `AudioResampler(format="s16", layout="mono",
    rate=16000)`. Each output frame is `to_ndarray().reshape(-1)[:limit - seen]`; it takes
    `abs` of an int32 cast and the max. It stops once `seen >= limit` (`int(max_seconds *
    16000)`), and flushes with `resample(None)` only when the stream ended first.
  - `InvalidDataError` or `EOFError` on open or decode raises
    `UnusableAudioError(f"could not decode {audio.name}: {detail}")`, where `detail` comes
    from `faster_whisper._decode_detail`. Import `_decode_detail` and `DECODE_ERROR_NAMES`
    inside `peak`. At module top, `levels.py` imports only the standard library,
    `earmark.errors` and `earmark.transcribe.base`, so the factory can import
    `pyav_available` cheaply.
  - Zero samples raise `UnusableAudioError(f"{audio.name} contains no audio")`. Any other
    exception propagates, and the runner treats it as transient.
  - It returns `peak / 32768.0`.
- **`pyav_available() -> bool`** is `importlib.util.find_spec("av") is not None`, which
  imports nothing.
- **The message:**

  ```python
  METER_MISSING: Final = (
      "this worker cannot measure a call's audio: PyAV is missing; install the "
      "transcribe extra (uv sync --extra transcribe)"
  )
  ```

  It lives in `transcribe/levels.py`.
- **The factory:**
  - `METERS: Final[Mapping[str, Builder[LevelMeter]]]` is
    `{"fake": lambda ctx: FakeLevelMeter(), "faster_whisper": _pyav_meter, "remote": _pyav_meter}`,
    keyed by `settings.asr_backend`. `_pyav_meter` imports `transcribe.levels` inside the
    builder.
  - `build_backends` passes `meter=METERS[settings.asr_backend](ctx)`. The key always exists,
    because `asr_backend` was already looked up.
  - `build_worker` calls `warn_if_no_meter(settings)`, which logs a WARNING when
    `settings.asr_backend != "fake"` and `not pyav_available()`. The factory imports
    `pyav_available` from `transcribe.levels`, which is light. The WARNING reads:
    `"PyAV (the transcribe extra) is not installed: call jobs (POST /v1/calls) will fail on this worker"`.
- **`make_fake_backends`** sets `meter=FakeLevelMeter()`, and `FakeBackends.backends()` passes
  it on.
- **`FakeTranscriber`** gains `scripts: Mapping[str, Sequence[Segment]] | None = None` and
  `languages: Mapping[str, str] | None = None`, keyed by episode key. When the episode's key is
  in `scripts`, those segments are used. When it is in `languages` and no language was
  requested, that language is used. Otherwise nothing changes.

### 4.6 The runner (`pipeline/runner.py`)

In `run()`, inside the interruptible window:

```python
if job.kind == "summary":
    self._summarize(claim)
elif job.kind == "call":
    result = self._call(claim)
else:
    ...  # unchanged
```

Then `complete(claim, result)`. A call has no delivery.

`_call(claim) -> JobResult` does the following:

1. **Check the files.** `set_stage(claim, "resolve")`. For each `ChannelInput` from
   `call_channels(job)`, in the order near then far:
   - The staged path must exist, else
     `PermanentError("the uploaded {channel} audio is missing; upload it again")`.
   - Its `sha256_file` must equal the stored hash, else
     `PermanentError("the uploaded {channel} audio changed after it was received")`.
2. **Measure.** `set_stage(claim, "transcribe")`. `meter = self._b.meter`; when it is `None`,
   raise `PermanentError(METER_MISSING)`.
   - Measure near, then far, with `meter.peak(path, PEAK_WINDOW_S)`.
   - A `UnusableAudioError` is re-raised as
     `UnusableAudioError(f"{channel} channel: {exc.message}")`, so the job fails.
   - `dbfs = peak_dbfs(peak)`, then `decide_skips(near_dbfs, far_dbfs)`.
3. **Transcribe each kept channel**, near then far. A skipped channel gets no call of any kind
   on the transcriber.
   - Build the episode with `audio_episode(job, sha)` and the options with
     `job.decode_options()`.
   - `transcript = transcriber.cached(ep, options)`. If that is `None`, call
     `transcriber.transcribe(ep, path, options)`.
   - A `NoSpeechError` makes the channel `transcribed` with `no_speech=True`. Keep the
     exception.
   - A `UnusableAudioError` from the transcriber is re-raised with the channel prefix, as in
     step 2.
   - `transcript.episode_key != ep.key` raises
     `PermanentError("transcriber returned a transcript for another episode")`.
   - Copy the transcript's warnings to the job with `self._warn`. A no-speech channel adds
     `NO_SPEECH_WARNING.format(channel=...)`.
4. **No speech anywhere.** When no channel has a transcript (every transcribed channel had no
   speech), re-raise the first `NoSpeechError`, prefixed with its channel, as a
   `NoSpeechError`. The job fails.
5. **Build the result.**
   - Each `ChannelResult`:
     - `transcribed`, with `transcript.language` and `transcript.duration_s`; or
     - `transcribed` with `no_speech=True`, and `language` and `duration_s` `None`; or
     - `skipped`, with `reason` set and `language` and `duration_s` `None`.

     It always has its `peak_dbfs`.
   - `duration_s` is the largest `duration_s` among the channels that have one.
   - `language` is `job.language` when the request gave one. Otherwise it is the common
     language of the channels that have a transcript, when they all have the same non-`None`
     language, and else `None`.
6. **Log** without content (5.8):
   - one line per channel;
   - one line after the merge, with the segment counts and the number harmonize dropped. The
     merge and harmonize run here only for that log line; nothing is stored.
   - Return `JobResult(duration_s=..., language=..., channels=CallChannels(...))`.

`Pipeline.finish` → `staging.release(job)` then removes both staged files (4.8).

### 4.7 Upload reader (`api/upload.py`)

```python
ONE_FILE_NAMED: Final = "the form must have exactly one file field named '{name}'"
ONE_FILE: Final = ONE_FILE_NAMED.format(name=FILE_FIELD)  # text unchanged


@dataclass(frozen=True, slots=True)
class ReceivedFiles:
    fields: dict[str, str]
    writers: dict[str, UploadWriter]  # one per file field, complete, uncommitted


async def receive_files(
    headers: Headers,
    stream: AsyncIterator[bytes],
    staging: Staging,
    *,
    max_file_bytes: int,
    file_fields: tuple[str, ...],
    text_fields: tuple[str, ...],
) -> ReceivedFiles:
    """Like receive_upload for several file fields, each exactly once. The body limit is
    len(file_fields) * max_file_bytes + MULTIPART_OVERHEAD_BYTES; each file is capped at
    max_file_bytes. Every staged writer is aborted before an exception leaves."""
```

- **`_State`** gains:
  - `file_fields`;
  - `writers: dict[str, UploadWriter]`;
  - `current: UploadWriter | None`, the writer of the part being read;
  - `pending: list[tuple[UploadWriter, bytes]]`.
- **A file part.** The name is in `file_fields`. If that name already has a writer, the answer
  is 422 `ONE_FILE_NAMED.format(name=name)`. The audio check and `begin_upload` are as today,
  and the content type is checked per part. `filename` is recorded only when
  `file_fields == ("file",)`.
- **Unknown field.** The allowed list is `", ".join((*file_fields, *text_fields))`.
- **Writing.** After each `parser.write`, pending chunks are grouped by writer. For each
  writer, `writer.size + len(its chunks) > max_file_bytes` gives `too_large`. Then the chunks
  are written through the threadpool.
- **At the end:**
  1. For each name in `file_fields`, in order, a missing writer is 422
     `ONE_FILE_NAMED.format(name=name)`.
  2. Then any writer with `size == 0` is 422 `EMPTY_FILE`.
  3. Then UTF-8 decoding of the text fields.
- **`receive_upload(...)`** keeps its signature and messages. It calls `receive_files` with
  `file_fields=(FILE_FIELD,)` and returns `ReceivedUpload(fields, writers["file"],
  state.filename)`. Expose the filename through `ReceivedFiles` as a private-ish
  `filename: str | None = None` field, which is set only for the single `file` field.

### 4.8 Staging

```python
def upload_files(job: Job) -> tuple[str, ...]:
    """The staged upload names a job owns: (upload_file,) or, for a call, (upload_file,
    far_upload_file); () when none."""
```

`Staging.release(job)` removes each of them for `source == "upload"`. It never raises, as
today.

### 4.9 Intake and HTTP

```python
# submission.py
def submit_call(self, fields: CallFields, near: StagedUpload, far: StagedUpload, /) -> Enqueued:
    """Enqueue a call. Deletes both staged files when this raises or finds an existing job.
    Logs: 'enqueued job <id>: call of <n> and <m> bytes, harmonize on|off, no delivery
    (created=<bool>)'."""


# api/auth.py
OPERATOR_LABEL: Final = "operator"
TOKEN_LABEL_STATE: Final = "earmark_token_label"


def token_label(request: Request) -> str | None: ...  # getattr(request.state, ..., None)


# BearerAuthMiddleware: on an authorised http request,
#   scope.setdefault("state", {})[TOKEN_LABEL_STATE] = OPERATOR_LABEL  (step 40: the label)


# api/schemas.py
class V1Whoami(ApiModel):
    label: str
    api_version: str


# api/v1.py
API_V1_VERSION: Final = "1.2"
```

| Route | Behaviour |
|---|---|
| `POST /v1/calls` | Not `multipart/form-data` is 415 `CALL_ONLY_MULTIPART`. Then `receive_files(..., file_fields=CALL_FILE_FIELDS, text_fields=CALL_FORM_FIELDS)`, where `UploadRejected` becomes its status and detail, logged with `log_rejection`. Then `CallFields.model_validate(received.fields)`; a `ValidationError` is 422 `_validation_detail(exc, (*CALL_FILE_FIELDS, *CALL_FORM_FIELDS))`. Commit near, then far, in the threadpool; on any failure abort both writers and `release_staged` whichever was committed. Then `intake.submit_call`. 202 `V1Accepted` with `Location: /v1/jobs/{id}`. `ClientDisconnect` is a bare 400, as for transcriptions. |
| `GET /v1/whoami` | 200 `V1Whoami(label=token_label(request), api_version=API_V1_VERSION)` with `Cache-Control: no-store`. When the label is missing (unreachable behind the middleware), 401 `UNAUTHORIZED_DETAIL` with `WWW-Authenticate`. No log line, no store access, no file access. |

`v1_jobs.py` texts:

```python
CALL_ONLY_MULTIPART: Final = (
    "send a multipart form (Content-Type: multipart/form-data) with the audio in fields "
    "named 'near' and 'far'"
)
NOT_A_SUMMARY_CALL: Final = "this job is a call; fetch its transcript from /v1/jobs/{job_id}/transcript"  # literal "{job_id}", like NOT_A_SUMMARY
NO_SPEECH_WARNING: Final = "no speech found on the {channel} channel"
```

`read_v1_summary` answers `NOT_A_SUMMARY_CALL` for `kind == "call"` and keeps `NOT_A_SUMMARY`
for transcriptions. The call transcript views, with keys in this order:

```python
class V1CallSegmentView(BaseModel):  # frozen, extra="forbid"
    start: float
    end: float
    text: str
    channel: CallChannel


class V1ChannelView(BaseModel):
    status: ChannelStatus
    reason: str | None
    language: str | None
    duration_s: float | None
    peak_dbfs: float | None


class V1ChannelsView(BaseModel):
    near: V1ChannelView
    far: V1ChannelView


class V1HarmonizeView(BaseModel):
    enabled: bool
    dropped: int


class V1CallTranscriptView(BaseModel):
    job_id: JobId
    language: str | None
    duration_s: float
    segments: tuple[V1CallSegmentView, ...]
    warnings: tuple[str, ...]
    channels: V1ChannelsView
    harmonize: V1HarmonizeView


def read_call_transcript(
    job: Job, artifacts: ArtifactStore, fmt: V1TranscriptFormat
) -> TranscriptFile: ...
```

`read_v1_transcript` begins with `if job.kind == "call": return read_call_transcript(...)`.
Its transcription path stays byte for byte the same.

### 4.10 `contract/api-v1.md` 1.2

Edit the text between the markers. New or changed text, in the contract's voice:

- **Intro, outside the markers.** After the 1.1 sentence add: "Version 1.2 (step 39,
  2026-11-30) added two-channel calls and `whoami`, additively."
- **§1, the Authentication bullet.** Add: "`GET /healthz`, outside `/v1`, is the one route
  that needs no token, and it stays that way: it answers `{"status": "ok"}` and nothing else.
  `GET /v1/whoami` (section 16) checks a token without creating anything."
- **§5 rows:**
  - `kind`: "`transcription`, `summary` or `call`. New values may be added; a client must not
    assume only these."
  - `language`: "For a transcription, the requested language until the job is done, then the
    transcript's language; `null` while the language is detected and unknown. For a call, the
    requested language when one was given; otherwise, once the job is done, the detected
    language when every channel in which speech was found agrees, else `null`. Always `null`
    for a summary."
  - `duration_s`: append "For a call, the longer of its channels."
- **§6.** Append: "A call's transcript adds to this shape (section 15)."
- **§7.** "…or is a transcription or a call job…".
- **§9.** Add a bullet after "Shared transcripts":
  "**Calls.** Deleting a call deletes the transcript of each of its channels (one per
  channel's audio with the call's `initial_prompt` and `language`), both staged files and the
  stored `initial_prompt`. The rule above applies to each channel: every finished job, a
  transcription or another call, that shares either transcript is deleted too, and so, in
  turn, is every finished job sharing a transcript of those. A queued or running call is
  refused with 409." In "What remains", add ", for a call its channels' peaks, skip reasons,
  languages and durations," and make it "a hash of the audio (of each channel's audio for a
  call)".
- **§10.** Add these rows, and change the 413 row's "When" to "A file is over the cap (each
  file of a call)":

  | Status | `detail` | When |
  |---|---|---|
  | 409 | `this job is a call; fetch its transcript from /v1/jobs/{job_id}/transcript` | The summary route on a call job |
  | 415 | `send a multipart form (Content-Type: multipart/form-data) with the audio in fields named 'near' and 'far'` | A call that is not multipart |
  | 422 | `unknown field '<name>' (allowed: near, far, initial_prompt, language, harmonize)` | Any other field of a call |
  | 422 | `the form must have exactly one file field named '<name>'` | A call without `near` or `far`, or with two of one |
  | 422 | `harmonize must be 'true' or 'false'` | Any other value of `harmonize` |
- **§12.** After the summary examples add: "A call of two 1-second 16 kHz mono WAV files,
  `near` peaking at -6.0 dBFS and `far` at -12.0 dBFS, sent with `language=en`", followed by
  the blocks `call-accepted`, `call-job-done`, `call-transcript-json`,
  `call-transcript-text`, and then "`GET /v1/whoami`:" and `whoami`. Each block is generated
  (6.0), never written by hand.
- **New §13 `POST /v1/calls`:**
  "Uploads the two channels of one call recording and queues one job of kind `call` that
  transcribes both. The body is `multipart/form-data` only; anything else is 415.

  | Field | Required | Meaning |
  |---|---|---|
  | `near` | yes, exactly one | The operator's own microphone: one audio file, checked as `file` is in section 2. |
  | `far` | yes, exactly one | The call's audio, everyone else: one audio file, checked the same way. |
  | `initial_prompt` | no | As in section 2, applied to both channels. |
  | `language` | no | As in section 2, applied to both channels. |
  | `harmonize` | no | `true` or `false`, in any case. Absent means `true`. Section 14. |

  Any other field is a 422, and so is a missing or repeated `near` or `far`. The size cap
  `EARMARK_MAX_UPLOAD_MB` applies to each file. Neither file's name is stored.

  The answer is 202 `{"job_id", "status"}` with `Location: /v1/jobs/<job_id>`. A request
  identical to one that is queued, running, or done within the dedupe window returns that
  job's id. Identical means the same `near` bytes, the same `far` bytes, and the same
  `initial_prompt`, `language` and `harmonize`; the same two files swapped are another
  request. A job that was deleted is never returned.

  The job transcribes the channels one after the other, each on its own with its own detected
  language, unless the silence skip (section 14) leaves one out. Each channel's transcript is
  the one `POST /v1/transcriptions` makes of that audio with the same `initial_prompt` and
  `language`, and is shared with such jobs and with other calls (section 9). A request after
  the window reuses them. A file that cannot be decoded fails the job, whichever channel it
  is. A channel in which no speech is found contributes no segments and a warning; when no
  channel has speech, the job fails."
- **New §14 "The silence skip and harmonize":**
  "**The silence skip.** Before transcribing, the server measures each channel's peak level
  over its first 300 s as decoded for transcription (16 kHz mono), in dBFS rounded to one
  decimal.
  - A channel whose peak is at or below **-70.0 dBFS** is skipped, but only when the other
    channel's peak is above that. When both are at or below it, both are transcribed.
  - A skipped channel is not transcribed and contributes no segments. Its `reason` reads
    `silent (peak -91.0 dB)`, with its peak to one decimal, or `silent (no signal)` when
    every sample is zero.
  - `peak_dbfs` is the rounded peak, or `null` when every sample is zero.

  **Harmonize.** Without headphones the microphone also hears the remote people, so their
  words are transcribed on both channels, the `near` copy wrongly as the operator's. With
  `harmonize` on, the server drops each `near` segment that duplicates overlapping `far`
  speech, and keeps the `far` copy. It never drops a `far` segment.
  1. **What is compared.** The `far` segments, ordered by `start`, then `end`. (earmark's
     segments always have both; the shared rule ignores a `far` segment without `start` and
     reads a missing `end` as `start`.)
  2. **Always kept.** A `near` segment with blank text, and one with `end <= start`; neither
     is compared.
  3. **Overlap.** Segments that only touch do not overlap. A `near` segment's overlap
     fraction is the sum of its intersections with every `far` segment that overlaps it,
     divided by its duration, capped at 1.0. Below 0.5 the segment is kept.
  4. **Normalization**, of each text on its own: Unicode NFKC, then Python's
     `str.casefold()`, then every character for which `str.isalnum()` is false becomes a
     space, then the words are joined with single spaces.
  5. **The match.** A is the `near` text, normalized. B is the overlapping `far` texts in
     time order, each normalized, blanks dropped, joined with single spaces. The segment is
     dropped when A and B are both non-empty and A is a substring of B, or Python's
     `difflib.SequenceMatcher(None, A, B).ratio()` is at least 0.8.

  The 16 cases in earmark's `tests/fixtures/calls/harmonize.json` (sha256
  `cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5`) are the rule's
  examples; earmark and earshot both test against them. With `harmonize` off nothing is
  dropped. Harmonize never re-transcribes: it is applied to the two channel transcripts each
  time the transcript is fetched."
- **New §15 "A call's transcript":**
  "`GET /v1/jobs/{job_id}/transcript` of a call job answers in the states of section 6.
  - `json`: section 6's shape, with these additions:
    - **`channel`** on each segment, `near` or `far`.
    - **`channels`**: `{"near": {…}, "far": {…}}`, each
      `{"status", "reason", "language", "duration_s", "peak_dbfs"}`.
      - `status` is `transcribed` or `skipped`.
      - `reason` is `null` or the skip reason.
      - `language` is the channel's language, or `null` when the channel was skipped or had
        no speech.
      - `duration_s` is the channel's length in seconds, or `null` when it was skipped or had
        no speech.
      - `peak_dbfs` is as in section 14.
    - **`harmonize`**: `{"enabled", "dropped"}`, whether harmonize was on and how many `near`
      segments it dropped. The dropped segments are not listed.
  - **Segments.** Both channels' segments are one list, sorted by `start`, then `end`, then
    `near` before `far`. `start` never decreases and `end >= start`. earmark adds no speaker
    labels.
  - **The other fields.** `language` and `duration_s` are as `GET /v1/jobs/{job_id}` shows
    them. `warnings` holds the channels' warnings, `near`'s first, each once, and
    `no speech found on the <channel> channel` for a channel in which no speech was found.
  - **`text`:** one line per segment, `[HH:MM:SS] near: text` or `[HH:MM:SS] far: text`.

  A transcription job's transcript is unchanged."
- **New §16 "GET /v1/whoami":**
  "Answers 200 `{"label", "api_version"}` with `Cache-Control: no-store`, or 401 for a
  missing or wrong token (section 1). It creates nothing and touches no job, so a client can
  call it to check its token.
  - `label` names the holder of the token: `operator` for the server's token. A client must
    not assume that value.
  - `api_version` is this contract's version as a string, `"1.2"`. A client may compare it to
    decide whether a route exists."
- **§17 Revisions** (renumbered from 13). Add:
  "**1.2** (step 39, 2026-11-30): two-channel calls (`POST /v1/calls`, the job kind `call`,
  the silence skip, harmonize, the transcript additions), `GET /v1/whoami`, and the statement
  that `/healthz` stays unauthenticated. Additive."

## 5. Behaviour and edge cases

### 5.1 Validation order on `POST /v1/calls`

1. The token, in the middleware. A 401 reads no body.
2. The media type. Not `multipart/form-data` is 415, before anything is read.
3. The declared `Content-Length` against `2 × cap + 128 KiB`; over that is 413.
4. Streaming parse, in part order, with the first failure winning:
   - an unknown field (422);
   - a repeated file field (422, naming it);
   - a file part that is not audio (415);
   - a text field sent as a file (422);
   - a repeated text field (422);
   - a text field over its byte cap (422);
   - a file over its cap (413);
   - more than 8 parts (422).
5. After the body:
   - a missing `near`, then a missing `far` (422; both missing names `near`);
   - an empty file (422 `the uploaded file is empty`);
   - a text field that is not UTF-8 (422).
6. `CallFields`: the prompt cap, the language, `harmonize` (422).
7. Commit both, then enqueue.

Any failure at any point leaves `uploads/` empty, and a dedupe hit releases both new files.

### 5.2 Silence skip

- Peaks are always measured, for both channels, even when both channel transcripts are cached.
  A decode failure in the meter fails the job, even with a cache hit.
- The comparison uses the rounded value: `peak_dbfs(x) is None or peak_dbfs(x) <= -70.0`.
- When both channels are silent, both are transcribed with `reason: null`, and both peaks are
  reported.
- When both are digital zero, both are transcribed; the transcriber decides what that yields.
- A skipped channel gets no `cached` and no `transcribe` call, and its staged file is released
  at the end like the other.
- The window is the first 300 s of decoded audio. A channel that is silent for 300 s and loud
  later is treated as silent; this is the agreed rule.

### 5.3 Merge

Segments are sorted by `(start, end, channel_order)`, with near as 0 and far as 1. The sort is
stable, so each channel's own order breaks ties.

### 5.4 Harmonize (`calls.harmonize`)

Follow 2.1 exactly. With `ns`, `ne` the near segment's start and end:

```python
far = sorted(
    (s for s in segments if s.channel == "far" and s.start is not None),
    key=lambda s: (float(s.start), float(s.end if s.end is not None else s.start)),
)
# ...
i = bisect_left(starts, ne) - 1
while i >= 0 and starts[i] >= ns - longest:  # descending, as the reference
    ...
```

- **Null-like values follow the reference's `or`.** A near `start` of `None` reads as 0.0. A
  `None` end reads as start. A value of `0.0` behaves the same, since `0.0 or x` is `x`; this
  is harmless, because `end == 0.0` implies `start == 0.0` for valid segments. Use
  `s.start or 0.0` and `s.end or ns` for near, and `f.end or fs` for far, exactly as the
  reference, so even odd inputs agree.
- Blank near text (`not (text or "").strip()`) is kept, and so is `dur <= 0`. Both are
  checked before any lookup.
- With no far segments, everything is kept and 0 is dropped.

### 5.5 Transcript reading (`read_call_transcript`)

- **States**, as `read_v1_transcript`:
  - purged is 410 `PURGED`;
  - queued or running is 409 `NOT_YET` or `NOT_YET_AT_STAGE`;
  - failed is 409 `V1_FAILED`;
  - skipped is 409 `SKIPPED`.
- **No channels.** `job.result` or `job.result.channels` missing on a done call is 500
  `V1_UNREADABLE`, logged by the route as today.
- **Reading.** For each channel with `status == "transcribed"` and not `no_speech`,
  `artifacts.read_decoded(decode_key(sha, options), content_key(sha))`:
  - `None` is 410 `V1_GONE`;
  - `PermanentError` or `OSError` is 500 `V1_UNREADABLE`.
- **Build.** `merge_channels`, then `harmonize` when `job.harmonize`. The `dropped` count
  comes from that run, and is 0 when harmonize is off.
- **`json`:** `V1CallTranscriptView`, `model_dump_json(indent=2) + "\n"`, `application/json`.
  - `language` and `duration_s` come from `job.result`.
  - The channel views come from `job.result.channels`.
  - `warnings` are the transcripts' warnings, near then far, deduplicated with first
    occurrence kept, then the `no speech` warnings in channel order.
- **`text`:** `call_text(...)`, UTF-8, `text/plain; charset=utf-8`.
- It writes nothing and logs nothing; the route logs as today.

### 5.6 Purge by transcript keys

- **`purge_group` and `mark_purged`** share one helper, `_purge_closure(conn, root_row)`:

  ```
  members = {root.id: root}; keys = set(root.transcript_keys()); shas = root's hashes
  loop:
    rows = SELECT * FROM jobs WHERE delivery = 'none' AND kind IN ('ingest', 'call')
             AND purged_at IS NULL AND status IN ('done', 'failed', 'skipped')
             AND (content_sha256 IN (SELECT value FROM json_each(:shas))
                  OR far_content_sha256 IN (SELECT value FROM json_each(:shas)))
    add each row not in members whose transcript_keys() intersect keys; widen keys, shas
    until a pass adds nothing
  ```

  - The root itself is any finished `ingest` or `call` job. A summary and an already purged
    job take the existing paths.
  - **The same set as today for transcriptions.** Two transcription jobs share a key exactly
    when they share audio, prompt and language, which is exactly when their `/v1` dedupe keys
    are equal (and neither is purged). So a transcription-only database purges the same jobs as
    before.
  - `mark_purged` runs the closure inside `BEGIN IMMEDIATE`, then:

    ```sql
    UPDATE jobs SET purged_at = :now, initial_prompt = NULL, dedupe_key = 'purged:' || id,
      updated_at = :now WHERE id IN (...) RETURNING *
    ```

    It returns the named job first, then the others by `seq`.
- **`v1_jobs.purge_job`** for a finished `ingest` or `call` job, with files first so that a
  failure leaves the job unpurged:
  1. `group = store.purge_group(job_id)`.
  2. `artifacts.remove_decoded(k)` for each `k` in `sorted(group.keys)`.
  3. `staging.remove_upload(name)` for each name in `upload_files(job)`. An `OSError` in
     steps 2 or 3 is the route's 500 `DELETE_FAILED`.
  4. `purged = store.mark_purged(job_id)`.
  5. **Late keys.** A job that finished between the two calls may bring more keys. Remove
     each key of `{k for j in purged for k in j.transcript_keys()} - group.keys`. An
     `OSError` here is a WARNING with `type(exc).__name__`, not a failure.
  6. Remove the staged files of `purged[1:]` best-effort, as today, with both files of a call.
  7. Checkpoint, and log
     `job <id> purged (<n> job(s), <m> file(s) removed)`.
- **Active jobs** are never in the group. A queued or running call that shares a transcript is
  left alone. If it had already read that transcript, its later fetch is 410 `V1_GONE`, which
  matches section 9's existing rule.
- **A skipped channel's key is included.** A call's keys are always both channels', so the
  rule needs no stored per-channel state, and a failed call (which has no `channels`) is
  covered too.

### 5.7 Job view

`v1_job_view` is unchanged in code:

- `kind` comes from `v1_kind`;
- `language` is `result.language` when there is a result, else `job.language`;
- `duration_s` comes from `result`.

The runner fills `JobResult` (4.6, step 5) so that the contract's language rule and the
longer-channel duration hold.

### 5.8 Logs

Call job log lines carry only ids, sizes, peaks, skip reasons, counts and timings. These are
the exact forms:

- **`submit_call`:** `enqueued job <id>: call of <n> and <m> bytes, harmonize on, no delivery (created=True)`.
- **Runner, per channel:**
  - `job <id>: near channel: peak -12.0 dBFS, transcribed`
  - `… transcribed (cached)`
  - `… transcribed, no speech found`
  - `job <id>: far channel: no signal, skipped`
  - `job <id>: far channel: peak -80.8 dBFS, skipped`
- **Runner, at the end:**
  `job <id>: call merged: <k> segments (<a> near, <b> far), harmonize on, <d> dropped, <s> s`,
  where `<s>` is the job's elapsed time to one decimal.
- **The transcriber's own lines** name episode keys (content keys), not file names. That rule
  already holds.

Never in a call job's log: a file name, the prompt, or any transcript text. An error message
names the staged file (`<uuid>.<ext>`), never the client's.

`whoami` logs nothing, and the middleware's rejection line is unchanged.

### 5.9 Other routes on a call job

- The unversioned `GET /jobs/{id}/transcript` answers 409 `V1_ELSEWHERE`, as for any `/v1`
  job.
- `GET /jobs` and `earmark jobs` show `kind: call`; the CLI's subject column reads `call`.
- `GET /v1/jobs/{id}/summary` answers 409 `NOT_A_SUMMARY_CALL`.
- `DELETE` of a queued or running call is 409 `STILL_ACTIVE`.

### 5.10 Retries

A transient failure on far after near was transcribed requeues the job. The next attempt finds
near cached and transcribes only far. `release` on SIGTERM behaves as for any job.

## 6. Tests

### 6.0 Fixtures and helpers

- **`tests/fixtures/calls/harmonize.json`** is committed and pinned; do not edit it. Load it
  with `json.loads(path.read_text("utf-8"))`.
- **`tests/wav_helpers.py`** builds 16-bit mono WAVs in memory with the standard library
  `wave` module into a `BytesIO`, so it needs no ffmpeg and no network:

  ```python
  def wav_bytes(samples: Sequence[int], rate: int = 16_000) -> bytes
  def square(amplitude: int, seconds: float = 1.0, rate: int = 16_000) -> list[int]  # +a, -a, ...
  def silence(seconds: float = 1.0, rate: int = 16_000) -> list[int]
  ```

  Amplitude to dBFS, per 2.2: 3 is -80.8, 6 is -74.7, 10 is -70.3, 11 is -69.5, 8192 is
  -12.0, 16384 is -6.0.
- **`tests/calls_env.py`** wraps `v1_env`:
  - `CallEnv.post_call(near: bytes | None, far: bytes | None, *, near_name="near.wav",
    far_name="far.wav", content_type="audio/wav", extra_files=(), **fields)` posts
    `/v1/calls`; `None` leaves that part out;
  - `submit_call(...) -> str`;
  - `key(data: bytes) -> str` is `content_key(sha256(data))`;
  - `scripted(near=..., far=..., languages=...)` builds a `FakeTranscriber` with `scripts` and
    `languages` keyed by those keys.

  It builds the fakes with `make_fake_backends` and replaces the transcriber before
  `v1_env(fakes=...)`.
- **A recording transcriber** in `tests/test_api_v1_calls.py` wraps the fake and records the
  episode key of every `cached` and `transcribe` call. It is installed with `backends_hook`.
- **Examples** (`tests/api_v1_examples.py`):
  - Extend `build_examples` after the summary examples. Monkeypatch `uuid4` to
    `CALL_JOB_ID = "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d"` and set the clock to
    `2026-11-30T09:00:00Z`.
  - Install a scripted transcriber:
    - near: `(0.0, 4.0, "Good morning, everyone.")`, `(4.3, 8.4, "so the migration lands on Friday")`;
    - far: `(4.2, 8.5, "So the migration lands on Friday.")`, `(8.6, 12.0, "Great, see you then.")`.
  - Post near `wav_bytes(square(16384))` and far `wav_bytes(square(8192))` with
    `language=en`. Record `call-accepted`, advance 5 s, run, then record `call-job-done`,
    `call-transcript-json` and `call-transcript-text`. Then GET `/v1/whoami` for `whoami`.
  - Harmonize drops near's second segment (1 dropped), and the duration is 12.0.
  - Add the five names to `EXAMPLE_NAMES`.
  - **Do not disturb the 1.0 and 1.1 bodies.** The call examples run after the summary
    examples, on their own job id. Build the one `FakeTranscriber` of `build_examples` as
    `FakeTranscriber(artifacts, segments=SEGMENTS, scripts={near_key: ..., far_key: ...})`.
    The two keys are fixed by the WAV bytes, and every unscripted key, including the
    transcription example's audio, still gets `SEGMENTS`. The existing `BlockingTranscriber`
    hook wraps it as today. It advances the clock on each `transcribe`, so twice for the
    call; whatever times result are pasted.
- **Frozen 1.1 bodies.** Add `STEP37_EXAMPLES` to `tests/api_v1_examples.py`: all eleven 1.1
  bodies exactly as `contract/api-v1.md` holds them before this step. Copy them from the
  current file: JSON parsed, text verbatim.

### 6.1 "A test runs `tests/fixtures/calls/harmonize.json` as a table, case for case, and the file's sha256 is pinned."

In `tests/test_calls.py`:

- `test_harmonize_fixture_is_pinned`: the sha256 equals `cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5`.
- `test_harmonize_fixture_rule_matches_constants`: `rule == {"min_overlap": HARMONIZE_MIN_OVERLAP, "ratio": HARMONIZE_RATIO}`.
- `test_harmonize_fixture_case` is parametrized over the 16 cases, with ids from `name`.
  - Build a test-local frozen dataclass `Seg(channel, start, end, text)`, one per dict, in
    order.
  - Run `kept, dropped = harmonize(segs)`.
  - Assert that the dropped indexes `[i for i, s in enumerate(segs) if not any(s is k for k in kept)]`
    equal `case["dropped"]`, that `dropped == len(case["dropped"])`, and that `kept` keeps
    input order.
- `test_harmonize_fixture_has_sixteen_cases`.

### 6.2 Silence skip, with generated audio

- **Pure logic** (`tests/test_calls.py`):
  - `test_peak_dbfs`:
    - `0.0 → None`;
    - `1/32768 → -90.3`;
    - `3/32768 → -80.8`;
    - `10**-3.5 → -70.0`;
    - `32767/32768 → 0.0`, and not `-0.0` (check with `math.copysign`);
    - `1.0 → 0.0`;
    - out of range and NaN raise.
  - `test_skip_reason`: `None → "silent (no signal)"`, and `-91.0 → "silent (peak -91.0 dB)"`.
  - `test_decide_skips` is a parametrized table:

    | near | far | near reason | far reason |
    |---|---|---|---|
    | -80.8 | -12.0 | skip | — |
    | -12.0 | -80.8 | — | skip |
    | None | -12.0 | `silent (no signal)` | — |
    | -80.8 | -74.7 | — | — |
    | None | None | — | — |
    | -70.0 | -69.9 | skip | — |
    | -69.9 | -12 | — | — |
- **Meters** (`tests/test_levels.py`):
  - `test_fake_meter_reads_wav`: amplitudes 3, 8192 and 32767, and digital zero gives 0.0.
  - `test_fake_meter_window`: a WAV at 100 Hz of 300 s of zeros and then 1 s at 8192 gives
    0.0 with `max_seconds=300`, and 8192/32768 with 301.
  - `test_fake_meter_refuses_non_wav`: `UnusableAudioError` naming the file, for non-WAV
    bytes, an empty WAV and a stereo WAV.
  - `test_pyav_meter_without_av`: monkeypatch `importlib.import_module` in
    `earmark.transcribe.levels` to raise `ModuleNotFoundError(name="av")`. `peak` raises
    `PermanentError(METER_MISSING)`.
  - `@pytest.mark.slow test_pyav_meter_matches_decoded_peak`, under
    `pytest.importorskip("av")`. Use WAVs at 16 kHz and at 8 kHz (resampled), a digital-zero
    WAV, a 301 s 8 kHz WAV with silence and then a burst (window), and a text file. The first
    four must equal the fake meter's peak and `peak_dbfs`; the text file must raise
    `UnusableAudioError` with `no audio stream`.
- **End to end** (`tests/test_api_v1_calls.py`, with the recording transcriber):
  - `test_call_near_silent_is_skipped`: near `square(3)`, far `square(8192)`. Expect near
    `skipped` with reason `silent (peak -80.8 dB)` and `peak_dbfs -80.8`, and far
    `transcribed` at `-12.0`. The recorder saw only far's key, for both `cached` and
    `transcribe`, and every segment is `far`.
  - `test_call_far_silent_is_skipped`: the mirror case.
  - `test_call_both_silent_transcribes_both`: near `square(3)`, far `square(6)`. Both are
    transcribed, the reasons are `null`, the peaks are -80.8 and -74.7, and the recorder saw
    both keys.
  - `test_call_digital_zero`: near `silence()`, far `square(8192)`. Near reads
    `silent (no signal)` with `peak_dbfs` `null` and is never sent to the transcriber.
  - `test_call_threshold_edges`: amplitude 10 is skipped (-70.3); amplitude 11 is transcribed
    (-69.5).
  - `test_call_peaks_measured_on_cache_hit`: the second identical call made after the window
    still calls the meter twice. Check this with `fakes.meter.calls`.
  - `test_call_decode_failure_fails_job`: far is `audio(64)` (not WAV). The job is `failed`,
    the error starts with `far channel: could not decode`, the transcriber saw nothing, and
    both staged files are gone.
  - `test_call_transcriber_decode_failure_fails_job`: inject
    `UnusableAudioError("could not decode x.wav: bad")` through `fail_next` on the first
    transcribe. The job fails with the error prefixed `near channel:`.

### 6.3 "A call job runs end to end on the fake transcriber and serves the merged json and text with `channels` and `harmonize`. With `harmonize=false` nothing is dropped, and the channel transcripts are reused without transcribing again."

In `tests/test_api_v1_calls.py`:

- `test_call_end_to_end` uses the example script (6.0) without the language. Check:
  - 202, with the `Location` header;
  - the job view: `kind: call`, `status: done`, `stage: transcribe`, `duration_s: 12.0`,
    `language: "en"` (the fake's default for both channels);
  - the JSON has the three segments in order, with `channel` on each;
  - `channels` has the statuses, peaks -6.0 and -12.0, durations 8.4 and 12.0, and languages;
  - `harmonize == {"enabled": true, "dropped": 1}`;
  - `warnings == []`;
  - the keys are in the order `job_id, language, duration_s, segments, warnings, channels,
    harmonize`;
  - the text is exactly the three `[HH:MM:SS] near|far: ...` lines;
  - `Cache-Control: no-store` on both formats;
  - the mailer and notifier are never called (`v1_env`'s forbidding fakes).
- `test_call_harmonize_false_reuses_channel_transcripts`: after the first job,
  `transcriber.computed == 2`. Then submit the same files with `harmonize=false`, which makes
  a new job id. After it runs, `computed` is still 2. Its transcript has four segments, with
  the near bleed kept, and `harmonize == {"enabled": false, "dropped": 0}`.
- `test_call_harmonize_values`: `TRUE`, `False` and ` true ` are accepted, and the job stores
  the bool. An absent value means `true`.
- `test_call_channels_run_near_then_far`: the recorder's `transcribe` order is near's key,
  then far's.
- `test_call_shares_cache_with_transcriptions`: a `/v1/transcriptions` job of the near bytes
  with the same options, done first, means the call computes only far (`computed` goes up by
  1). A transcription of the far bytes after the call computes nothing.
- `test_call_language_rules`:
  - languages en and de with none requested give job language `null`, with channels en and
    de;
  - en and en give `"en"`;
  - a requested `fr` gives `"fr"`;
  - while queued, the requested language is shown, else `null`.
- `test_call_no_speech_channel`: `fail_next(NoSpeechError("no speech found in x.wav"))` on the
  first transcribe (near). The job is `done`; near is `transcribed` with `language` and
  `duration_s` null; the warning is `no speech found on the near channel`; all segments are
  far; `duration_s` is far's.
- `test_call_no_speech_anywhere_fails`: near is skipped as silent, and far raises
  `NoSpeechError`. The job is `failed`, with an error starting `far channel: no speech found`.
- `test_call_transient_far_retries_with_near_cached`: a wrapper raises `TransientError` on the
  second `transcribe` call. The job is requeued. Advance the clock, run again: done, and
  `computed == 2` in total.
- `test_call_summary_route_409`: the summary route answers 409 `NOT_A_SUMMARY_CALL`.
- `test_call_unversioned_transcript_route_409`: the unversioned route answers 409
  `V1_ELSEWHERE` (with the id formatted as the existing message does).
- `test_call_transcript_states`:
  - queued: 409 `this job has no transcript yet; it is queued`;
  - failed: 409 `V1_FAILED`;
  - a channel cache removed by hand: 410 `V1_GONE`;
  - a corrupt channel `transcript.json`: 500 `V1_UNREADABLE`.
- `test_call_lists_in_cli`: `cli._job_lines` of a call `JobView` shows the subject `call`.

### 6.4 "Validation: each refusal of `POST /v1/calls` is tested with its `detail`."

In `tests/test_api_v1_calls.py`, a parametrized `test_call_refusals` with `(case, status,
detail)`. After each refusal, `v1.uploads == []` and no job exists.

| Case | Status | `detail` |
|---|---|---|
| JSON body | 415 | `CALL_ONLY_MULTIPART` |
| no `near` | 422 | `the form must have exactly one file field named 'near'` |
| no `far` | 422 | the same with `'far'` |
| neither | 422 | the `'near'` text |
| two `near` | 422 | the `'near'` text |
| two `far` | 422 | the `'far'` text |
| a `file` field | 422 | `unknown field 'file' (allowed: near, far, initial_prompt, language, harmonize)` |
| a `to` field | 422 | the same with `'to'` |
| `harmonize=yes` | 422 | `harmonize must be 'true' or 'false'` |
| `harmonize=` (empty) | 422 | the same |
| `harmonize=1` | 422 | the same |
| `harmonize` twice | 422 | `field 'harmonize' is given more than once` |
| `harmonize` as a file | 422 | `field 'harmonize' must be a text field` |
| `near` as text/plain `notes.txt` | 415 | `NOT_AUDIO` |
| the same for `far` | 415 | `NOT_AUDIO` |
| an empty `far` | 422 | `the uploaded file is empty` |
| `initial_prompt` of 1001 chars | 422 | `initial_prompt is too long (at most 1000 characters)` |
| `language=xx` | 422 | the language text |

Separate tests:

- `test_call_each_file_capped`, with `max_upload_bytes=2048`:
  - near of 2049 bytes is 413 `too_large(2048).detail`, and so is far;
  - **both files at 2048 bytes are accepted**, which proves the cap is per file and the body
    limit is doubled. Use `wav_bytes` padded with silence to reach the length exactly, or any
    `audio/wav` bytes: the API does not decode.
- `test_call_declared_length_over_limit`: with `call_asgi`, a `Content-Length` above
  `2 × 2048 + 128 KiB` is 413, and the body is not read past the limit.
- `test_call_chunk_spanning_both_files`: one ASGI chunk that holds the end of `near` and the
  start of `far` (send the whole body as one chunk, and also as 7-byte chunks with
  `multipart_helpers.split`). Both staged files have the exact bytes, which is checked through
  the jobs' `content_sha256`.
- `test_call_route_needs_token` and `test_whoami_needs_token`: 401, and `receive_calls == 0`.

### 6.5 "Dedupe returns the same job for an identical request and a new one when any part differs."

`tests/test_api_v1_calls.py::test_call_dedupe`:

- An identical second post returns the same `job_id`. `v1.uploads` holds only the first job's
  two files, because the duplicates were released.
- After it ran and inside the window, the same again returns the same id.
- Each of these gives a new id: other near bytes, other far bytes, near and far swapped,
  another prompt, another language, `harmonize=false`.
- After a DELETE, the identical request gives a new id.

In `tests/test_jobs_calls.py`, `test_call_dedupe_key_distinct`: the call key never equals the
`/v1` transcription key for the same near hash and options, and swapping the hashes changes
the key.

### 6.6 "DELETE purges both channels. `/v1/transcriptions` behaves exactly as before, and its existing tests pass unchanged."

`tests/test_api_v1_calls.py`:

- `test_call_delete_purges_both_channels`:
  - both `transcripts/<key>/` directories are gone;
  - the prompt is gone from the database;
  - the transcript is 410 `PURGED`;
  - `GET` shows `purged_at`;
  - only the `earmark.db*` files remain under the data directory;
  - a repeated DELETE gives the same body.
- `test_call_delete_refuses_active`: queued and running both give 409 `STILL_ACTIVE`, and both
  staged files are kept.
- `test_call_delete_purges_sharing_transcription` covers both directions:
  - deleting the call purges a finished transcription of the near audio with the same options;
  - deleting a transcription of the far audio purges the call, and removes the call's near
    transcript too (the transitive rule).
- `test_call_delete_closure`: call C1 (A, B), call C2 (B, D), and transcription T(D), all
  done. DELETE of C1 marks C2 and T purged and removes the transcripts of A, B and D.
- `test_call_delete_leaves_other_options`: a transcription of A with `language=de` stays
  untouched by the purge of a call with `language=en`.
- `test_call_delete_skipped_channel_key`: a transcription T of a silent audio S, done, then a
  call with near S (skipped) and far loud, done. DELETE of the call purges T (8.4).
- `test_call_delete_leaves_active_sharer`: a queued call that shares near is left queued.
  When it runs, it transcribes near again.
- `test_call_delete_files_first`: with `remove_decoded` monkeypatched to raise, the answer is
  500 `DELETE_FAILED`, the call is unpurged and its prompt kept; a retry succeeds.
- **Unchanged files.** `/v1/transcriptions` keeps its behaviour. The verifier checks
  `git diff --stat HEAD -- tests/test_api_v1.py tests/test_v1_jobs.py tests/test_upload.py
  tests/test_api_v1_summaries.py`, which must be empty, and that those files pass.

`tests/test_jobs_calls.py`:

- `test_mark_purged_transcriptions_same_as_before`: three transcription jobs sharing options
  and one with another prompt. The purged set is exactly the dedupe group, which is the same
  assertion as `test_purge_marks_finished_siblings`, reached through the store.
- `test_purge_group_read_only`: the group equals what `mark_purged` then returns, and the
  database bytes are unchanged before `mark_purged`.

### 6.7 "`whoami` answers as stated and creates nothing."

`tests/test_api_v1_calls.py::test_whoami`:

- 200, with a body exactly `{"label": "operator", "api_version": "1.2"}` and
  `Cache-Control: no-store`.
- `api_version == API_V1_VERSION`.
- The jobs row count, the file list under the data directory and `earmark.db`'s bytes are the
  same before and after five calls.
- No log line contains `whoami` or the token. Use `log_stream`; this is in `test_leaks.py`
  as `test_whoami_leaks_nothing`.
- A wrong token gives 401 `missing or invalid API token`.
- `test_auth_sets_operator_label` checks the middleware's label directly.

### 6.8 "No log line carries a file name, the prompt or transcript text: the marked-values test covers call jobs."

`tests/test_leaks.py::test_v1_call_job_leaks_nothing`, modelled on `test_v1_job_leaks_nothing`:

- **Inputs:**
  - near name `MARKNEAR-q7.wav` and far name `MARKFAR-2c.wav`;
  - prompt `V1_PROMPT`;
  - near and far scripts whose texts contain `MARKTEXT-near` and `MARKTEXT-far`;
  - loud WAVs.
- **Calls:** submit, run, then GET the job, the transcript as json and text, and the summary
  route (409). DELETE, then GET again. Then a call whose far is not audio, which fails at the
  meter.
- **The logs must:**
  - contain `enqueued job`, `call merged`, `near channel: peak` and `purged`;
  - contain none of `MARKNEAR`, `MARKFAR`, `MARKPROMPT` or `MARKTEXT`.
- **After the purge,** no file under the data directory contains `MARKTEXT`, `MARKNEAR` or
  `MARKFAR`, the database and WAL included. `MARKPROMPT-4e1a` appears at most once (the failed
  job's row).

### 6.9 "The contract text, its hash pin and its examples are updated together, and the 1.1 examples still hold."

`tests/test_api_v1_contract.py`:

- **The pin.** `API_V1_SHA256` is the new hash. The comment keeps the 1.0 hash and adds:
  "Version 1.1 (step 37) was 89126dfad44ce1aa159548aa9226c3edac474f3c23c37d74c0afddb155ce9669."
- **`_code_messages`** adds the five texts of 4.10 §10, from the constants:
  - `ONE_FILE_NAMED.format(name="<name>")`;
  - `upload.UNKNOWN_FIELD.format(name="<name>", allowed="near, far, initial_prompt, language, harmonize")`;
  - `CALL_ONLY_MULTIPART`;
  - `NOT_A_SUMMARY_CALL`;
  - `"harmonize must be 'true' or 'false'"`.
- **`test_api_v1_error_statuses`** adds 415, 409 and 422 for these.
- **`test_api_v1_sections_are_numbered_in_order`** expects `range(1, 18)`.
- **`test_api_v1_revisions_listed`** splits on `"\n## 17. "` and adds `"**1.2** (step 39"`.
- **`test_api_v1_step37_examples_still_hold`** (new): every name in `STEP37_EXAMPLES` gives a
  current body exactly equal to the frozen one. JSON is compared parsed, and text verbatim.
  This also keeps `test_api_v1_step36_examples_still_hold`.
- **`test_api_v1_version_stated`** (new):
  - the block says `This is version 1` as before;
  - the intro says `Version 1.2 (step 39`;
  - `API_V1_VERSION == "1.2"`;
  - the `whoami` example's `api_version` equals it.
- **`test_api_v1_calls_rules_stated`** (new): section 14, with whitespace collapsed, contains:
  - `-70.0 dBFS`, `300 s`, `silent (no signal)`, `silent (peak -91.0 dB)`;
  - `0.5`, `0.8`, `NFKC`, `casefold()`, `isalnum()`, `SequenceMatcher`;
  - `tests/fixtures/calls/harmonize.json` and the fixture's sha256.

  Section 13 contains `EARMARK_MAX_UPLOAD_MB` and `swapped`. Section 15 contains `near before
  far` and `[HH:MM:SS] near: text`.
- **`test_api_v1_healthz_stays_open`** (new): section 1 says `/healthz` needs no token.
- **`test_api_v1_example_matches`** covers the five new names automatically.

### 6.10 Criteria this plan adds

- **Migration** (`tests/test_jobs_calls.py`):
  - `test_migration_0007_keeps_rows`: build a schema-6 database by applying the first six
    `MIGRATIONS`, insert a mail job, a `/v1` job and a summary, then open it. All three load
    unchanged, and `far_*` and `harmonize` are `NULL`.
  - `test_kind_and_harmonize_checks`: inserting `kind='other'` or `harmonize=2` raises
    `sqlite3.IntegrityError`.
- **Job model:** `test_job_call_rules` covers the `_call_rules` errors. `test_transcript_keys`
  covers a transcription, a call, a call whose near and far are identical (one key), a mail
  job and a summary (empty).
- **Staging** (`tests/test_jobs_calls.py`):
  - `test_active_upload_files_include_far`;
  - `test_release_removes_both`;
  - `test_api_startup_sweep_keeps_queued_call_files`: `create_app` over a store with a queued
    call keeps both files and removes a stray one.
- **Merge** (`tests/test_calls.py`):
  - `test_merge_order`: a tie on `start` is ordered by `end`; a tie on both puts near first;
    each channel's own order is stable.
  - `test_call_text_lines`, including an empty text.
- **Harmonize** (`tests/test_calls.py`):
  - `test_harmonize_reference_edges`:
    - a far `start` of None is ignored;
    - a far `end` of None counts as `start`;
    - a near `start` of None reads as 0.0;
    - near `end < start` is kept;
    - the summation order: a case whose fraction is exactly 0.5 after summing several far
      overlaps in descending order is dropped when the texts match.
  - `test_norm_text`: full-width characters fold under NFKC; `ß` casefolds to `ss`; punctuation
    runs collapse; Japanese is kept.
- **Stages and factory:**
  - `test_stages.py::test_meters_satisfy_the_protocol` for `FakeLevelMeter` and
    `PyAvLevelMeter`;
  - `test_factory.py::test_meters_cover_every_asr_backend`: `set(METERS) == set(get_args(AsrBackend))`;
  - `test_factory.py::test_worker_warns_without_pyav`: put the check in a small helper,
    `factory.warn_if_no_meter(settings)`, which `build_worker` calls. With
    `factory.pyav_available` monkeypatched to return False, `asr_backend="faster_whisper"`
    logs the WARNING and `asr_backend="fake"` logs nothing. With it returning True, nothing
    is logged;
  - the existing `test_pipeline_modules_import_light` still passes, because `levels.py`
    imports nothing heavy at module top.
- **Docs:** `test_docs.py::test_deploy_doc_calls_and_whoami`: §20 contains `/v1/calls`,
  `near=@`, `far=@`, `harmonize`, `/v1/whoami` and `-70.0 dBFS`. The README route test covers
  the two new routes automatically.

## 7. Verification

Run these from the repo root. They need no network beyond what `make check` already needs.

```bash
make check
uv run pytest tests/test_calls.py tests/test_levels.py tests/test_api_v1_calls.py \
  tests/test_jobs_calls.py tests/test_api_v1_contract.py tests/test_leaks.py -q
git diff --stat HEAD -- tests/test_api_v1.py tests/test_v1_jobs.py tests/test_upload.py \
  tests/test_api_v1_summaries.py           # must be empty: existing /v1 tests unchanged
sha256sum tests/fixtures/calls/harmonize.json
# cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5
```

**The PyAV meter's slow test** needs the `transcribe` extra. Where the extra is installed (the
operator's machine, or CI if it has it):
`uv run --extra transcribe pytest -m slow tests/test_levels.py`. In this sandbox, say it was
not run.

**Live smoke on the fakes**, in the sandbox. It uses real HTTP on loopback; pytest's socket
block does not apply.

```bash
export TMPDIR=$(mktemp -d) EARMARK_DATA_DIR=$TMPDIR/data EARMARK_API_TOKEN=smoke-token-1 \
  EARMARK_RESOLVER_BACKEND=fake EARMARK_FETCH_BACKEND=fake EARMARK_YOUTUBE_BACKEND=fake \
  EARMARK_ASR_BACKEND=fake EARMARK_MAIL_BACKEND=fake EARMARK_NOTIFY_BACKEND=none
uv run python -c "import sys; sys.path.insert(0, '.'); from tests.wav_helpers import wav_bytes, square, silence; \
  open('$TMPDIR/near.wav','wb').write(wav_bytes(square(16384))); open('$TMPDIR/far.wav','wb').write(wav_bytes(silence()))"
uv run earmark serve &           # wait until it listens on 127.0.0.1:8787
H="Authorization: Bearer $EARMARK_API_TOKEN"
curl -s -H "$H" http://127.0.0.1:8787/v1/whoami          # {"label":"operator","api_version":"1.2"}
curl -s -H "$H" -F "near=@$TMPDIR/near.wav;type=audio/wav" -F "far=@$TMPDIR/far.wav;type=audio/wav" \
  --form-string harmonize=TRUE http://127.0.0.1:8787/v1/calls     # 202 {"job_id": ...}
uv run earmark worker --once
curl -s -H "$H" http://127.0.0.1:8787/v1/jobs/<id>/transcript     # far skipped: "silent (no signal)", peak_dbfs null
curl -s -H "$H" "http://127.0.0.1:8787/v1/jobs/<id>/transcript?format=text"   # "[00:00:00] near: ..." lines
curl -s -X DELETE -H "$H" http://127.0.0.1:8787/v1/jobs/<id>      # purged_at set
curl -s http://127.0.0.1:8787/healthz                              # no token: {"status":"ok"}
kill %1; rm -rf "$TMPDIR"
```

Check the server's and the worker's output: no file name, and the `near channel:` and
`far channel:` lines with the peaks.

**On the Spark** (the operator, not here): a real call from earshot (16 kHz mono FLAC) on the
GPU image. near and far are transcribed; the near copies of remote speech are dropped; a
headphones call (no bleed) drops nothing; a call with the mic unplugged (digital zero) skips
near.

## 8. Deviations

### 8.1 Contract numbering, and the fixture's "section 5"

The new text is in sections 13 to 16, and Revisions moves to 17. Sections 1 to 12 keep their
numbers, so the brief's references (§9, §10, §12) and any client citing them still hold. The
fixture's `about` says "earmark /v1/calls section 5". The fixture is earshot's text, pinned by
hash, and cannot be edited; the contract names it by path and sha256.

### 8.2 A channel without speech

The brief has a channel either `transcribed` or `skipped`, and says a decode failure fails
the job. It does not cover an engine that decodes the audio and finds no speech, which
`faster_whisper` and `remote` raise as `NoSpeechError`. Failing a whole call because the
operator was muted would lose the far transcript, so that channel stays `transcribed` with no
segments and a warning, and the job fails only when no channel has speech. The outcome is not
cached. Caching it would mean writing an empty transcript, which would change what
`/v1/transcriptions` serves for the same audio. `ChannelResult.no_speech` records it so that
the transcript reader does not look for a cache.

### 8.3 `duration_s` of a skipped channel is `null`

The meter decodes at most 300 s, and a full decode of a skipped channel would cost what the
skip saves.

### 8.4 The purge closure, and the skipped channel's key

The brief says "Section 9's sharing rule applies to each channel." A call that is purged
because it shares one channel would otherwise leave its other channel's transcript on disk
under a deleted job, so the rule is applied until nothing more is shared. Including a skipped
channel's key keeps the rule a pure function of the row, which also covers failed calls with no
result. In the rare case that the same silent audio was also sent as a transcription, that
transcription is purged too. This only ever deletes more, never less.

### 8.5 Rounding before the threshold

earshot compares ffmpeg's one-decimal `max_volume` with -70.0. Rounding first reproduces that,
and makes `peak_dbfs`, `reason` and the decision agree. A value of -70.04 is therefore treated
as -70.0 and skipped.

### 8.6 PyAV for the meter, also under `remote`

"As decoded for transcription" is faster-whisper's decoder, which is PyAV. The `remote`
backend decodes nothing locally, so it uses the same PyAV path and needs the `transcribe`
extra for calls. That is in the images by default; without it, call jobs fail with
`METER_MISSING`, and the worker warns at startup. No new setting is added.

### 8.7 New error texts

These are needed by the new route and are additive in section 10:

- the 415 for a call that is not multipart (the existing 415 names `file`);
- `the form must have exactly one file field named '<name>'` (the existing `'file'` text is the
  same template);
- the call's unknown-field list;
- `harmonize must be 'true' or 'false'`;
- the summary route's 409 on a call (the existing text says "transcription").

The empty-file and not-audio texts are reused, and do not name the channel.

### 8.8 `harmonize` parsing

The brief says "`true` or `false` in any case". Surrounding whitespace is also stripped, as
for the sibling fields. An empty value is refused, not taken as absent: unlike `language`,
which documents empty as "detect", `harmonize` has no empty meaning.

### 8.9 Changes made to `docs/ARCHITECTURE.md` by this plan

- **"Module layout":** `calls.py`, `transcribe/levels.py`, and the `api/v1.py` routes.
- **"Domain models":**
  - the kind `call` and its fields;
  - `JobResult.channels`, `CallFields`;
  - `transcript_keys()`;
  - migration `0007_calls`.
- **"Stage contracts":** `LevelMeter` and `Backends.meter`.
- **"Runner and worker":** the call path.
- **"Jobs":**
  - the call dedupe key;
  - the purge by transcript keys (closure);
  - `active_upload_files` with far files.
- **"Data layout":** schema 7, and the two staged files of a call.
- **"HTTP API":**
  - the table rows for `POST /v1/calls` and `GET /v1/whoami`;
  - the `/v1` bullets: three kinds, calls, whoami, purge.
- **"Security":** the `/v1` leak rules cover calls, and `whoami` carries no secret.

## 9. Out of scope

- **Step 40:**
  - person tokens, labels other than `operator`, ownership, per-person dedupe and caches;
  - the 403 off `/v1`;
  - `api_version` 1.3;
  - `earmark token`.
- **Not added here:**
  - speaker diarization or labels (`Segment.speaker` stays unused on `/v1`);
  - an ffmpeg dependency;
  - a setting for the -70.0 dBFS threshold or the 300 s window;
  - channel selection (earshot's `--channels`).
- **No job listing, quota or cancel** on `/v1`.
- **CLI support for calls.** There is no `earmark submit` for calls, and client mode does not
  post calls. `earmark jobs` only shows them.
