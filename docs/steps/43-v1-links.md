# Step 43: Transcribe a link on /v1: POST /v1/links

Planned 2026-12-08 against `impl` at `bb9aaa0`. The brief is `docs/PLAN.md` "Step 43". earshot
accepted the shape and asked that the 1.5 text pin (1) every fixed refusal and failure text in
one list, verbatim, and (2) `title` and `source` present as `null` on upload, call and summary
jobs, shown in the examples. Both are planned (section 4.9, section 4.10).

**Decisions the operator should know about** (each is in section 8 with its reason):

- **D1. A link job's `/v1` `kind` is `transcription`.** The brief says "a new `/v1` job kind for
  a link". This plan adds a new kind of job, but shows it as `kind: "transcription"` with
  `source` saying it came from a link: its transcript has exactly the transcription's shape, and
  the existing 409 texts ("this job is a transcription; …") stay right. Internally it is
  `kind = 'ingest'`, so no table rebuild. Changing it to a new value `"link"` later is additive.
- **D2. A person's link job always gets the private-address guard**, even when the operator set
  `EARMARK_ALLOW_PRIVATE_FETCH=true`. Until now only the operator's token could make the server
  fetch an arbitrary URL; this route gives that to person tokens. The operator's own link jobs
  follow the setting, as the mail path does.
- **D3. DELETE of a link job also removes its link and title** from the row (`url`, `title`
  set to NULL), with the prompt, so the database no longer says what was transcribed.
- **D4. An Apple episode with no public audio ends `skipped`, not `failed`**, as on the mail
  path; its `error` is one of the pinned texts. The brief listed it among failures.
- **D5. The brief says "runs to `succeeded`"; the status is `done`.**
- **D6. Every attempt downloads the audio.** The transcript is keyed by the downloaded bytes
  (as an upload's is), so a link sent again after the dedupe window re-downloads and then
  usually finds its transcript in the cache. A YouTube download is not always byte-identical,
  in which case it is transcribed again.

Nothing in the brief is impossible as written.

## 1. Outcome

`POST /v1/links` takes JSON `{"url", "initial_prompt"?, "language"?}` with the operator's or a
person's token, classifies the link synchronously (an Apple Podcasts episode, a YouTube video, a
direct http(s) audio URL), refuses bad links with fixed 422 texts, and answers 202
`{"job_id", "status"}`. The worker resolves the link (Apple: lookup and feed; YouTube: yt-dlp
metadata; direct: nothing), records a cleaned title, downloads the audio into
`data/downloads/<job_id>.<ext>` through `fetch.py` (or yt-dlp for YouTube), hashes it, and
transcribes it with the request's decode options into the per-owner `transcripts/<decode_key>/`
cache, exactly as an upload. No mail, no push. The job is read with `GET /v1/jobs/{id}` (now with
`title` and `source` on every job), its transcript with `GET /v1/jobs/{id}/transcript`, and it is
deleted with `DELETE`. A failed or skipped link job's `error` is always one of a closed list of
fixed texts. `whoami` answers `"1.5"`. `contract/api-v1.md` 1.5 has a new section 19 with the
route and the one list of its texts, Revisions moved to 20, the examples updated. The mail path's
`malformed` and `unsupported_host` texts are reworded; nothing else of it changes.

## 2. Findings

All checked against the code at `bb9aaa0` and by running snippets with `uv run python` in the
sandbox (no network needed; nothing below depends on an external API).

### 2.1 The URL classification already does what the brief asks

`sources.parse_source_url` (step 24, step 32) was run on the brief's cases:

| Input | Result |
|---|---|
| `https://youtu.be/k3Jx9Qp2LmA?si=abc` and `youtube.com/watch?v=k3Jx9Qp2LmA&t=10` | both `SourceUrl("youtube", "https://www.youtube.com/watch?v=k3Jx9Qp2LmA")`: one dedupe key |
| `https://media.example.org/episodes/talk-42.mp3#t=3` | `("url", "…/talk-42.mp3")`, fragment dropped |
| `podcasts.apple.com/us/podcast/x/id1200361736?i=1000655720058` | `("apple_podcasts", "https://podcasts.apple.com/us/podcast/id1200361736?i=1000655720058")` |
| `hello`, `ftp://x/y` | `malformed` |
| `https://u:p@cdn.example/a.mp3` | `credentials` |
| `https://music.apple.com/x` | `not_episode` |
| `http://192.168.1.1/a.mp3`, `https://x.example:8443/a.mp3` | accepted as `url`: the private-address check happens at fetch time, in the worker |

Over 2048 characters is `malformed` inside `parse_source_url`; the route checks the length first
with its own text (4.4). `MESSAGES["unsupported_host"]` is reachable only through
`parse_apple_url` itself (`earmark resolve`, and the resolver's re-parse of a canonical URL),
never through `parse_source_url`. The new `malformed` text is 94 characters;
`tests/test_resolve_apple.py` caps every message at 100.

### 2.2 What the data model already allows, and what it refuses

- **No migration is needed.** The `jobs` table (migration 0007/0008) already allows
  `kind = 'ingest'`, `source IN ('apple_podcasts','upload','url','youtube')`,
  `delivery = 'none'`, and has `url`, `title`, `content_sha256`, `episode_key`,
  `initial_prompt`, `language`, `owner`.
- **`models.Job._delivery_rules` refuses it today:** "a delivery-free job is an upload with no
  recipient or mail" (it requires `source == "upload"` and `title is None`).
  `JobStore._validate` refuses the same. Both must learn the link job (4.2).
- **`Job._kind_requirements` requires `url` for every non-upload job.** D3 clears it on purge,
  so a purged delivery-free link job must be allowed `url = None`.
- **The transcript cache is keyed by audio bytes.** `models.decode_key(content_sha256,
  options)` and `transcribe.base.decoded_key_for(episode, options)`, which accepts only an
  episode of source `upload` or `url` whose guid is `sha256:<hex>`. An Apple or YouTube
  `Episode` cannot be used with options. Hence D6: the worker downloads, hashes, and builds a
  content-identified episode (source `url`, `content_key(sha)`), and the whole step-36/39/40
  machinery (`v1_jobs._dkey`, `Job.transcript_keys`, `_purge_closure`, per-owner keys) works
  unchanged once `content_sha256` is set on the row.
- **`v1_jobs._dkey` raises `PermanentError` when `content_sha256` is None.** A done link job
  always has it (the worker sets it before transcribing); the reader still maps its absence to
  the existing 500 `V1_UNREADABLE` rather than letting it escape (4.7).
- **`Staging.release` clears `downloads/<job_id>.*` only for `url` and `youtube` sources.** An
  Apple link job downloads there too, so release must clear it for every non-upload source.
- **The mail path's `fetcher.fetch(episode)` writes `episodes/<key>/audio.*`** and reuses a
  file found there. A link job must not use it: that cache is shared and unowned, and a hit
  would be observable across people. A link job uses `fetcher.download(url, destination)` only.

### 2.3 Import weight (a dead end to avoid)

`tests/test_factory.py` asserts that importing `earmark.pipeline.factory` (which imports the
runner) loads neither `httpx2`, `httpcore2`, `earmark.fetch`, `earmark.audio`, nor
`earmark.resolve.resolver`, `rss`, `itunes`, `apple_page` or `defusedxml`. **So the runner's
error classification cannot `isinstance`-check `fetch.PermanentFetchError`,
`resolver.*`, `rss.FeedFormatError` or `itunes.LookupFormatError`.** The plan therefore puts a
`link_failure` code on `errors.EarmarkError` (light), set at each raise site, and the classifier
reads only that code (4.6). `earmark.youtube.ytdlp` is light by design (it imports yt-dlp only
in `load_runtime`), so `REFUSALS` can be imported. `NO_FEED_REASON` and `NO_AUDIO_REASON` live
in `resolve/resolver.py` (heavy); they move to the light `resolve/apple.py` and are re-exported.

### 2.4 Where today's errors carry variable text

A failed link job may not show any of these, which is why a closed mapping is needed:

- `fetch.py`: `could not resolve <host>`, `… failed: <ExceptionClass>`, `… HTTP <status>`,
  `… (<size> of <length> bytes)`, `refusing … ({address}) …`.
- `resolver.py`: `UNKNOWN_SHOW` (show id, country), `EPISODE_NOT_FOUND` (ids), `BAD_LOOKUP`
  (country); `rss.FeedFormatError` (feed host); `apple_page.WrongShowError` (ids).
- `ytdlp.py`: `could not reach YouTube (<ExceptionClass>)`, `YouTube answered HTTP <n>…`,
  `_too_large` (MiB number). Its `REFUSALS` values are fixed ASCII sentences.
- Transcribers: `UnusableAudioError` and `NoSpeechError` name the file and a duration.
- Store-written texts: `requeue_stale`'s `worker stopped responding (no heartbeat for <n> s)`,
  and `the token was revoked`.
- `describe_error` of an unexpected exception: its class, `str(exc)` and a source line.

### 2.5 pydantic behaviour for the JSON body (checked)

A `LinkFields(V1UploadFields)` with `url: str` and a `mode="before"` validator on
`url`, `initial_prompt`, `language` that raises `PydanticCustomError("field_not_string",
f"{info.field_name} must be a string")` for a non-string (and for `None` on `url` only) gives,
via `model_validate_json`:

- `{"url": 5}` → `field_not_string`, loc `("url",)`, `url must be a string`;
- `{"url": null, "language": 3}` → `language must be a string` then `url must be a string`;
- `{"initial_prompt": null, "url": "x"}` → valid, both options `None`;
- `{"x": 1}` → `missing` (`url`) and `extra_forbidden` (`x`);
- `[]` and `null` → `model_type`, loc `()`, which `api.v1._validation_detail` prefixes to
  `("body",)` and `describe_validation_errors` turns into `request body must be a JSON object
  sent with Content-Type: application/json`.

### 2.6 Older servers

On a 1.4 server `POST /v1/links` with a valid token passes the bearer middleware (a `/v1` path)
and FastAPI answers 404 `{"detail": "Not Found"}`. earshot's second sign of an older server holds.

### 2.7 Nothing external to verify

No new dependency, no new library behaviour. yt-dlp, the Apple resolver and `fetch.py` are used
exactly as the mail path uses them (step 32, step 7, step 6). That a real YouTube and podcast
link transcribe on the Spark is the operator's check.

## 3. Files

Source:

| File | Change |
|---|---|
| `src/earmark/errors.py` | `LinkFailure` literal; `EarmarkError.link_failure` class attribute and keyword-only constructor argument; `TransientError` passes it through (4.6). |
| `src/earmark/models.py` | `LINK_SOURCES`, `LinkSource`, `LINK_FIELDS`, `LinkFields`; `"field_not_string"` in `REQUEST_ERROR_TYPES`; `Job.is_link()`; `_delivery_rules` and `_kind_requirements` relaxed for link jobs (4.2). |
| `src/earmark/resolve/apple.py` | Reworded `malformed` and `unsupported_host`; `NO_FEED_REASON`, `NO_AUDIO_REASON` moved here. |
| `src/earmark/resolve/resolver.py` | Re-export the two reasons (`from earmark.resolve.apple import NO_FEED_REASON as NO_FEED_REASON`, same for `NO_AUDIO_REASON`); `link_failure` on its raises (4.6). |
| `src/earmark/resolve/itunes.py`, `rss.py`, `apple_page.py` | `link_failure` on `LookupFormatError`, `FeedFormatError`, `WrongShowError`. Messages unchanged. |
| `src/earmark/fetch.py` | `link_failure` on `PermanentFetchError`, `TransientFetchError`, `BlockedAddressError` and at the too-large and not-audio raise sites. Messages unchanged. |
| `src/earmark/youtube/ytdlp.py` | `link_failure` on `_too_large` and on the non-refusal errors. Messages unchanged. |
| `src/earmark/transcribe/base.py` | `UnusableAudioError.link_failure = "not_audio"`, `NoSpeechError.link_failure = "no_speech"` (class attributes). |
| `src/earmark/link_jobs.py` | **New**, light. The job texts, `LINK_JOB_TEXTS`, `link_failure_text`, `link_error_view` (4.6). |
| `src/earmark/sources.py` | `clean_title`, `url_file_title`, `content_episode`, `link_subject`; `audio_episode` built on `content_episode` (4.5). |
| `src/earmark/jobs.py` | Link branch in `_validate` and `enqueue`; `_link_dedupe_key`; `set_link_title`, `set_link_content`; `mark_purged` and `fail_revoked_queued` also clear `url` and `title` (4.3). |
| `src/earmark/submission.py` | `Intake.submit_link`; `submit_url` uses `link_subject` (4.4). |
| `src/earmark/staging.py` | `release` clears the download of every non-upload job. |
| `src/earmark/pipeline/stages.py` | `Backends.link_resolver`, `Backends.link_fetcher` (both `None` by default) (4.8). |
| `src/earmark/pipeline/factory.py` | Builds the guarded `link_resolver`/`link_fetcher` when `allow_private_fetch` is on; one INFO line. |
| `src/earmark/pipeline/runner.py` | `_link_work`; `_finish` uses `link_failure_text` for a link job (4.5, 4.6). |
| `src/earmark/v1_jobs.py` | `LINK_ONLY_JSON`, `LINK_MISSING_BODY`, `LINK_BODY_TOO_LARGE`, `LINK_MAX_BODY_BYTES`; `read_v1_transcript` maps a missing hash to `V1_UNREADABLE`. |
| `src/earmark/api/schemas.py` | `V1JobView.source`, `V1JobView.title`; `v1_job_view` fills them and filters a link job's `error` (4.7). |
| `src/earmark/api/v1.py` | `POST /v1/links`; `API_V1_VERSION = "1.5"`. |

Contract and docs (the implementer writes these; nothing here is outside the step's brief):

| File | Change |
|---|---|
| `contract/api-v1.md` | 1.5 (4.9, 4.10). |
| `docs/ARCHITECTURE.md` | Module layout (`link_jobs.py`, the sources helpers); "Jobs" (link dedupe key, the two setters, purge clears url and title); "HTTP API" route table row for `POST /v1/links`, `whoami` `"1.5"`, the `/v1` bullets (kinds: a link is a transcription with `source`; `V1JobView` gains `source` and `title`); "Runner and worker" (`_link_work`, the closed error texts); "Fetching" (`link_failure` codes); "Security" (a link job's fetch path; D2; the leak rules for title and URL; purge clears them). |
| `docs/deploy.md` | New `### 20.10 A link` (what it does, nothing to set up, the curl check, D2 and D6 in one line each); 20.8's `whoami` answer `"1.5"`; 21.11 fix: earshot warms "when it submits audio for transcription and when a user opens a meeting that has a transcript but no summary". Section 11: one line that a person's `/v1` link is always guarded. |
| `docs/shortcut.md` | The 422 row's text becomes the new `malformed` text. |
| `docs/PLAN.md` | Status table: step 43 `done` (by the loop). |
| `CLAUDE.md` | Service summary: "an Apple Podcasts link, a YouTube link or a direct audio URL on `/v1` (`POST /v1/links`, step 43) is transcribed and kept for its client, with no mail and no push"; the `/v1` rule "at 1.5". |
| `README.md` | The `/v1` paragraph ("Since step 43, `POST /v1/links` …") and the route list. |

Tests (section 6): `tests/test_api_v1_links.py` (new), `tests/test_link_jobs.py` (new),
`tests/v1_env.py` (`post_link`, `submit_link`), `tests/api_v1_examples.py`,
`tests/test_api_v1_contract.py`, `tests/test_jobs.py`, `tests/test_models.py`,
`tests/test_fetch.py`, `tests/test_resolver.py`, `tests/test_ytdlp.py`, `tests/test_factory.py`,
`tests/test_staging.py`, `tests/test_sources.py`, `tests/test_leaks.py`, `tests/test_docs.py`,
and the `"1.4"` assertions in `tests/test_api_v1_calls.py`, `test_api_v1_warm.py`,
`test_api_v1_people.py`.

## 4. Interfaces

### 4.1 Texts

`resolve/apple.py` `MESSAGES` (only these two change; every route uses them):

```python
"malformed": "That is not a valid link. Share a podcast episode, a YouTube video or a link to an audio file.",
"unsupported_host": "This is not an Apple Podcasts episode link.",
```

`v1_jobs.py` (the route's own texts):

```python
LINK_MAX_BODY_BYTES: Final = 64 * 1024
LINK_BODY_TOO_LARGE: Final = "request body is larger than 64 KiB"
LINK_ONLY_JSON: Final = "send JSON (Content-Type: application/json) with the field url"
LINK_MISSING_BODY: Final = "request body is missing; send a JSON object with url"
```

`link_jobs.py` (a link job's `error`):

```python
LINK_FAILURE_MESSAGES: Final[Mapping[LinkFailure, str]] = MappingProxyType(
    {
        "unreachable": "A server on the way to the audio could not be reached, or the connection broke off.",
        "http_error": "A server on the way to the audio answered with an error.",
        "not_audio": "The link did not lead to audio that earmark can read.",
        "too_large": "The audio is larger than this server's limit (EARMARK_MAX_AUDIO_MB).",
        "blocked": "The link leads to a private network address, which earmark does not fetch.",
        "refused": "The link leads somewhere earmark does not fetch from: a scheme other than http or https, a user name or password, or too many redirects.",
        "not_found": "Apple Podcasts has no public episode at this link.",
        "apple_unreadable": "Apple Podcasts or the show's feed answered with something earmark cannot read.",
        "youtube_failed": "YouTube did not deliver the audio of this video.",
        "no_speech": "No speech was found in the audio.",
    }
)
LINK_GENERIC: Final = "The link could not be transcribed because of a problem on this server."
APPLE_SKIP_TEXTS: Final = (NO_FEED_REASON, NO_AUDIO_REASON)  # from resolve/apple.py
YOUTUBE_REFUSAL_TEXTS: Final = tuple(REFUSALS.values())  # from youtube/ytdlp.py
LINK_JOB_TEXTS: Final[tuple[str, ...]]  # every text above, each once, in this order:
# the ten LINK_FAILURE_MESSAGES in key order, APPLE_SKIP_TEXTS, YOUTUBE_REFUSAL_TEXTS, LINK_GENERIC
```

All are plain ASCII, contain no URL, host, id, number or exception text, and are distinct.

### 4.2 Models (`models.py`)

```python
LINK_SOURCES: Final[frozenset[Source]] = frozenset({"apple_podcasts", "youtube", "url"})
LinkSource = Literal["apple_podcasts", "youtube", "url"]
LINK_FIELDS: Final = ("url", "initial_prompt", "language")  # the order of the 422's "allowed"


class LinkFields(V1UploadFields):
    """The JSON body of POST /v1/links."""

    url: str
    # mode="before" on url, initial_prompt, language: None passes for the two options;
    # anything not a str raises PydanticCustomError("field_not_string", "<field> must be a string").
    # mode="after" on url: strip; "" -> url_empty "url must not be empty";
    # > MAX_URL_CHARS -> url_too_long "url is too long (at most 2048 characters)".
    # initial_prompt and language keep V1UploadFields' rules and texts.
```

`REQUEST_ERROR_TYPES` gains `"field_not_string"`. (`url_empty` and `url_too_long` are already in
it.) Reuse the exact texts of `TranscriptionRequest._normalise_url` (factor them into a shared
helper so the two cannot drift).

```python
class Job:
    def is_link(self) -> bool:
        """A /v1 job made from a link: delivery 'none', kind 'ingest', source not 'upload'."""
```

Validator changes:

- `_delivery_rules`, when `delivery == "none"`: valid if it is an upload as today, **or** a link
  job: `kind == "ingest"`, `source in LINK_SOURCES`, `to is None`, `instructions == ""`,
  `upload_file is None`, `upload_name is None`, `delivery_state is None` (`title` may be set,
  `content_sha256` may be set or not). The error text stays one sentence naming both shapes.
- `_kind_requirements`: a non-upload job requires `url`, except a delivery-free job whose
  `purged_at` is set (D3).
- `decode_options()` already returns options for a link job (delivery none, kind ingest).
  `transcript_keys()` already returns `()` while `content_sha256` is None.

### 4.3 Jobs (`jobs.py`)

```python
def _link_dedupe_key(
    source: Source,
    url: str,
    initial_prompt: str | None,
    language: str | None,
    owner: str = OPERATOR_OWNER,
) -> str:
    """sha256(json(_owned(["link", source, url, initial_prompt, language], owner)))"""
```

The first element `"link"` makes it unequal to every other key (mail: `"ingest"` with 5
elements; upload `"ingest"` with 6; `"summary"`; `"call"`).

- `_validate(new)`: a new branch **before** the existing `delivery == "none"` branch: when
  `new.delivery == "none"` and `new.source != "upload"`, require `kind == "ingest"`,
  `source in LINK_SOURCES`, `url` non-blank, `to is None`, `instructions == ""`,
  `title is None`, `upload_file`, `upload_name`, `content_sha256` all None, no far channel, no
  harmonize; return `new.url`.
- `enqueue`: a branch before the `content_sha256` one: `new.delivery == "none" and
  new.source != "upload"` → `_link_dedupe_key(new.source, new.url, new.initial_prompt,
  new.language, new.owner)`. The lookup SQL is unchanged (queued/running, or done within the
  window; failed, skipped and purged never returned).
- New fenced writes (same `_fenced` pattern as `set_episode_key`):

```python
def set_link_title(self, claim: Claim, title: str | None) -> None:
    """ValueError unless title is None or 1..200 characters with no control character."""


def set_link_content(self, claim: Claim, content_sha256: str, episode_key: str) -> None:
    """Sets content_sha256 and episode_key. ValueError unless 64 hex / 20 hex.
    Overwrites on a retry, whose download may differ."""
```

- `mark_purged` (the non-summary branch) and `fail_revoked_queued` also set `url = NULL,
  title = NULL`. Uploads, calls and summaries already have both NULL, so this changes nothing
  for them.

### 4.4 Intake and the route

```python
# submission.py
def submit_link(
    self, fields: LinkFields, /, *, principal: Principal = OPERATOR_PRINCIPAL
) -> Enqueued:
    """parse_source_url (raises UnsupportedUrlError), enqueue a link job. No recipient check."""
```

It enqueues `NewJob(source=parsed.source, to=None, url=parsed.url, delivery="none",
initial_prompt=fields.initial_prompt, language=fields.language, owner=principal.owner)` and logs
one line:

```
enqueued job <id>: link: <subject>, no delivery (created=<bool>)[ for <label>]
```

`<subject>` is `sources.link_subject(parsed)`: the canonical Apple URL, `YouTube video <id>`, or
`audio URL on <host>`. `submit_url` uses the same helper (its log line is unchanged).

```python
# api/v1.py, inside add_v1_routes
@router.post("/v1/links", status_code=202)
async def links(request: Request) -> Response: ...
```

In this order:

1. `media_type(content-type) != "application/json"` → 415 `LINK_ONLY_JSON` (body not read).
2. Read the body as `read_summary_body` does: `Content-Length` over `LINK_MAX_BODY_BYTES`, or
   more bytes than that read → 413 `LINK_BODY_TOO_LARGE`.
3. Empty → 422 `LINK_MISSING_BODY`.
4. `LinkFields.model_validate_json` → 422 `_validation_detail(exc, LINK_FIELDS,
   LINK_MISSING_BODY)`.
5. `principal = _principal(request)`; `run_in_threadpool(intake.submit_link, fields,
   principal=principal)`; `UnsupportedUrlError` → 422 `exc.message`.
6. 202 `V1Accepted` with `Location: /v1/jobs/<id>`.

`ClientDisconnect` → `Response(status_code=400)`, logged as the other routes do. A
`sqlite3.Error` is the app's existing 503. The handler makes no outbound request.

`API_V1_VERSION = "1.5"`.

### 4.5 The worker (`runner.py`, `sources.py`, `staging.py`)

`sources.py`:

```python
def clean_title(raw: str | None, /) -> str | None:
    """One line of untrusted text: _clean_text, cut to MAX_AUDIO_TITLE_CHARS (200), stripped; None if empty."""


def url_file_title(url: str, /) -> str | None:
    """clean_title(unquote(last non-empty path segment)), or None when the path has none."""


def content_episode(sha256_hex: str, /, *, title: str = "") -> Episode:
    """The content-identified Episode (source "url", show_id AUDIO_SHOW_ID, guid "sha256:<hex>",
    key content_key(hex)). audio_episode(job, hex) becomes content_episode with the job's source
    and audio_title(job), unchanged in result."""


def link_subject(parsed: SourceUrl, /) -> str: ...
```

`Pipeline._stage_work` starts with `if job.is_link(): return self._link_work(claim, state)`.

```python
def _link_work(self, claim: Claim, state: _RunState) -> Transcript:
```

1. `set_stage("resolve")`. `options = job.decode_options()` (never None here).
   `resolver, fetcher = self._link_backends(job)` (4.8).
   - `apple_podcasts`: `episode = resolver.resolve(job.url)`; `title = clean_title(episode.title)`;
     `audio_url = episode.audio_url`; if empty raise
     `PermanentError(NOT_IN_FEED, link_failure="not_found")`.
   - `youtube`: `video_id = video_id_from_canonical(job.url)`;
     `episode = self._b.youtube.resolve(video_id)`; the existing "returned another video" check;
     `title = clean_title(episode.title)`.
   - `url`: `title = url_file_title(job.url)`.
   - `jobs.set_link_title(claim, title)`.
2. `set_stage("fetch")`; `staging.clear_download(job.id)`;
   `destination = staging.download_destination(job.id)`; then
   `fetcher.download(audio_url, destination)` (Apple), `self._b.youtube.download(video_id,
   destination)` (YouTube), or `fetcher.download(job.url, destination)` (direct). Never
   `fetcher.fetch(episode)` (2.2).
3. `sha = sha256_file(audio)`; `content = content_episode(sha)` (no title: the transcript does not
   need it); `jobs.set_link_content(claim, sha, content.key)`; `state.episode = content`.
4. `transcript = transcriber.cached(content, options)`; if None, `set_stage("transcribe")` and
   `transcriber.transcribe(content, audio, options)`; else log
   `job <id>: transcript for <content key> is cached`. Check `transcript.episode_key ==
   content.key`; `self._warn(job.id, transcript.warnings)`; return it.

`run()` needs no change: a link job has `delivery == "none"`, so it completes with
`JobResult(duration_s, language)` and never reaches deliver or notify.

Nothing is written under `episodes/`: no `write_episode`, no `record_share`.

`Staging.release(job)`: for every non-upload job, `clear_download(job.id)` (was: `url` and
`youtube` only).

### 4.6 Error codes and the classifier

`errors.py`:

```python
LinkFailure = Literal[
    "unreachable",
    "http_error",
    "not_audio",
    "too_large",
    "blocked",
    "refused",
    "not_found",
    "apple_unreadable",
    "youtube_failed",
    "no_speech",
]


class EarmarkError(Exception):
    link_failure: LinkFailure | None = None  # class default; what a link job's error shows

    def __init__(self, message: str, *, link_failure: LinkFailure | None = None) -> None:
        super().__init__(message)
        self.message = message
        if link_failure is not None:
            self.link_failure = link_failure
```

`TransientError.__init__(message, *, retry_after_s=None, link_failure=None)` passes it on.
`SkipEpisode` is unchanged. The mail path never reads the code.

Where the codes are set (messages unchanged everywhere):

| Raise site | Code |
|---|---|
| `fetch.PermanentFetchError(…)` default | `http_error` when `status` is not None, else `refused` (scheme, no host, credentials, invalid URL, invalid Location, too many redirects, unix socket) |
| `fetch.TransientFetchError(…)` default | `http_error` when `status` is not None, else `unreachable` (resolve, connect, timeout, transport, deadline, empty, incomplete) |
| `fetch.BlockedAddressError` (both raises) | `blocked` (its `__init__` passes it, so the parent's default does not override it) |
| `GuardedFetcher._too_large` | `too_large` when `limit_name` is set (the audio download); `apple_unreadable` when not (a lookup, page or feed document over its cap) |
| `GuardedFetcher.download`, textual content type | `not_audio` |
| `resolver.py`: `BAD_LOOKUP`, `UNKNOWN_SHOW`, `EPISODE_NOT_FOUND` (both), `NOT_IN_FEED` | `not_found` |
| `resolver.py`: `LOOKUP_REFUSED` (transient) | `http_error` |
| `apple_page.WrongShowError` | `not_found` |
| `itunes.LookupFormatError`, `rss.FeedFormatError` | `apple_unreadable` |
| `ytdlp._too_large` | `too_large` |
| `ytdlp`: `_http_status_error` except 403, `could not reach YouTube (…)`, `cut short`, `took longer than 1 hour`, `was empty` | `youtube_failed` |
| `ytdlp._refusal(key)` | none: matched by text (below) |
| `UnusableAudioError` / `NoSpeechError` (class attributes) | `not_audio` / `no_speech` |

`link_jobs.py`:

```python
def link_failure_text(exc: BaseException, /) -> str:
    """The fixed text a link job's error shows for ``exc``; never the exception's own text."""
    # 1. SkipEpisode: exc.reason if exc.reason in APPLE_SKIP_TEXTS else LINK_GENERIC
    # 2. EarmarkError whose message is in YOUTUBE_REFUSAL_TEXTS: that message
    # 3. EarmarkError with link_failure set: LINK_FAILURE_MESSAGES[code]
    # 4. anything else (UnsupportedUrlError included): LINK_GENERIC


def link_error_view(error: str | None, /) -> str | None:
    """None stays None; a text in LINK_JOB_TEXTS as is; anything else LINK_GENERIC."""
```

`Pipeline._finish`: `text = link_failure_text(exc) if claim.job.is_link() else
describe_error(exc, self._secrets)`. Skip, permanent and transient handling (and retry delays)
are unchanged. The existing log lines (`job <id> failed permanently: <exc.message>` etc.) stay,
so the operator still sees the detailed reason in the log; those messages carry hosts, never a
URL path, as on the mail path.

`link_jobs.py` imports only `earmark.errors`, `earmark.resolve.apple`,
`earmark.youtube.ytdlp` (light) and the standard library.

### 4.7 The job view (`api/schemas.py`) and the reader

```python
class V1JobView(ApiModel):
    job_id: JobId
    kind: V1Kind
    status: JobStatus
    stage: Stage | None
    error: str | None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    language: str | None
    duration_s: float | None
    purged_at: AwareDatetime | None
    source: LinkSource | None  # new: link jobs only
    title: str | None  # new: link jobs only
```

`v1_job_view(job)`: for `job.is_link()`, `source = job.source`, `title = job.title`,
`error = link_error_view(job.error)`; otherwise `source = None`, `title = None`, `error` as today
(`scrub_urls`). `kind` stays `v1_kind(job)`, which gives `"transcription"` for a link job (D1).
The new fields go last, so the JSON of existing kinds only gains two `null` keys.

`v1_jobs.read_v1_transcript`: after `_check_readable`, a job with `content_sha256 is None` is
`TranscriptUnavailable("unreadable", V1_UNREADABLE)` (instead of the uncaught `PermanentError`).

### 4.8 Guarded fetching for a person's link (D2)

```python
# stages.py, Backends
link_resolver: Resolver | None = None  # set only when EARMARK_ALLOW_PRIVATE_FETCH is on
link_fetcher: AudioFetcher | None = None
```

`factory.build_backends`: when `settings.allow_private_fetch`, build a second resolver and
fetcher from the same registries with `BuildContext(settings.model_copy(update=
{"allow_private_fetch": False}), artifacts, clock)`; otherwise leave both `None`. `build_worker`
logs once at INFO: `EARMARK_ALLOW_PRIVATE_FETCH is on: it applies to mail jobs and the
operator's /v1 links, never to a person's`. If anything closes the main resolver or fetcher,
close these too.

`Pipeline._link_backends(job)`: the operator's job uses `(b.resolver, b.fetcher)`; a person's
uses `(b.link_resolver or b.resolver, b.link_fetcher or b.fetcher)`. YouTube is not affected
(yt-dlp only ever gets `https://www.youtube.com/watch?v=<id>`).

### 4.9 `contract/api-v1.md` 1.5

Outside the markers, the intro gains: `Version 1.5 (step 43, 2026-12-08) added transcribing a
link, additively.`

Inside:

- **§1**, "Nothing is sent anywhere": add a bullet **Links are fetched.** A link job (section
  19) makes the server fetch the link's audio: from Apple Podcasts and the show's feed and audio
  host, from YouTube, or from the link's own host and wherever it redirects. Nothing of the
  request but the link itself goes to them.
- **§5**: the `kind` row says `transcription` covers an upload and a link. Two new rows:
  - `source`: `apple_podcasts`, `youtube` or `url` for a link job (section 19); `null` for an
    upload, a call and a summary. New values may be added.
  - `title`: for a link job, the episode's title (Apple), the video's title (YouTube), or the
    file name at the end of a direct link's path, as one line of at most 200 characters cleaned
    of control characters; `null` until the server has read the link, when there is none, and
    after `DELETE`. It is third-party text: show it as text, never as markup. Always `null` for
    an upload, a call and a summary.
- **§6**: one sentence: a link job's transcript is a transcription's.
- **§9**: "Shared transcripts" also covers a link: its audio is the bytes the server
  downloaded, shared with the same holder's jobs of the same bytes and options, uploads
  included. "What remains": for a link job, its `source`; DELETE removes its link and `title`
  from the row.
- **§10**: before the table, one sentence: `POST /v1/links` and every `error` a link job can
  show are listed together in section 19. The table itself is unchanged.
- **§12**: the existing job views gain `"source": null, "title": null`; whoami examples show
  `"1.5"`; four new examples (4.10).
- **§16**: `"1.5"`.
- **§17**: "Dedupe (sections 2, 3, 13 and 19)".
- **§19. POST /v1/links** (new), drafted below; **§20. Revisions** (moved) gains
  `**1.5** (step 43, 2026-12-08): POST /v1/links, source and title on every job (null except on
  a link job), and the list of a link's texts in section 19. Additive.`

Draft of §19 (the implementer may tighten the prose; the texts and rules are fixed):

> ## 19. POST /v1/links
>
> Queues the transcription of the audio behind a link. The body is JSON only
> (`Content-Type: application/json`); anything else is 415. It is at most 64 KiB; larger is 413.
>
> | Field | Required | Meaning |
> |---|---|---|
> | `url` | yes | An Apple Podcasts episode link, a YouTube video link, or a direct `http` or `https` link to an audio file. At most **2048 characters** after surrounding whitespace is stripped. An Apple or YouTube link may leave out `https://`; a direct link may not. |
> | `initial_prompt` | no | As in section 2. `null` or empty means none. |
> | `language` | no | As in section 2. `null` or empty means the language is detected. |
>
> Any other field is a 422.
>
> - **Checked at once.** The server classifies the link without contacting anything. A link
>   that is not one of the three kinds, an Apple link that is not one episode, a YouTube link
>   that is not one video, or a link with a user name or password is a 422 with a text from the
>   list below. A direct link is not checked for being audio, or for its address, until the job
>   runs.
> - **The answer** is 202 `{"job_id", "status"}` with `Location: /v1/jobs/<job_id>`. A request
>   identical to one of the same token holder's that is queued, running, or done within the
>   server's dedupe window (600 s unless the operator changed it) returns that job's id.
>   Identical means the same link, the same `initial_prompt` and the same `language`. The same
>   link means: one Apple episode in the same store, whatever the link's slug or extra
>   parameters; one YouTube video in any of its link forms (`youtu.be/<id>`,
>   `youtube.com/watch?v=<id>`, `/shorts/<id>`, …); a direct link with the same text apart from
>   its `#fragment`. A job that failed, was skipped or was deleted is never returned.
> - **The job** is of kind `transcription`, with `source` and `title` (section 5). It is
>   `queued`, then `running` through the stages `resolve`, `fetch` and `transcribe`. Each
>   attempt downloads the audio again, at most `EARMARK_MAX_AUDIO_MB` (1024 MiB unless the
>   operator changed it). The server never fetches from a private network address for a
>   person's token. Its transcript, its 409, 410 and 500 answers, and `DELETE` are as for an
>   upload (sections 6 and 9); the transcript is shared with the holder's other jobs whose
>   audio has the same bytes and options, so a link sent again after the window usually finds
>   its transcript already made. Nothing is mailed or pushed.
> - **When it does not succeed**, the job ends `failed`, or `skipped` for an Apple episode that
>   has no public audio, and its `error` is one of the texts below, verbatim, never anything
>   else. A failure that may pass (a server that cannot be reached, an HTTP 5xx, YouTube
>   limiting requests) first puts the job back to `queued` with the same `error`, to be tried
>   again later; it is `failed` once no attempt is left.
> - **Since 1.5.** A client can read `api_version` from `GET /v1/whoami` (section 16). An older
>   server answers this route 404 `Not Found`.
>
> **Every fixed text of this route and of a link job.** When a request has several problems,
> `detail` joins their texts with `; `. Text in angle brackets varies.
>
> | Where | Text | When |
> |---|---|---|
> | 401 | `missing or invalid API token` | No, wrong or revoked token |
> | 413 | `request body is larger than 64 KiB` | |
> | 415 | `send JSON (Content-Type: application/json) with the field url` | |
> | 422 | `request body is missing; send a JSON object with url` | |
> | 422 | `request body is not valid JSON` | |
> | 422 | `request body must be a JSON object sent with Content-Type: application/json` | |
> | 422 | `unknown field '<name>' (allowed: url, initial_prompt, language)` | |
> | 422 | `url is required` | |
> | 422 | `url must be a string` | also `initial_prompt must be a string`, `language must be a string` (one row each) |
> | 422 | `url must not be empty` | |
> | 422 | `url is too long (at most 2048 characters)` | |
> | 422 | the six `MESSAGES` texts: malformed (new), `show_link`, `not_episode`, `credentials`, `youtube_not_video`, `youtube_bad_id` | one row each |
> | 422 | `initial_prompt is too long (at most 1000 characters)` | |
> | 422 | `language must be a Whisper language code such as 'en'; leave it out to detect the language` | |
> | 503 | `the job store is unavailable; try again shortly` | with `Retry-After: 5` |
> | `failed` | each of the ten `LINK_FAILURE_MESSAGES` | one row each, with its class in "When" |
> | `skipped` | `NO_FEED_REASON`, `NO_AUDIO_REASON` | one row each |
> | `failed` | each `REFUSALS` value of `youtube/ytdlp.py` (19) | one row each; `rate_limited` is retried first |
> | `failed` | `LINK_GENERIC` | anything else |

Every text in the table is written out verbatim, one per row (the draft above abbreviates). The
"Where" column is a status code or `` `failed` `` / `` `skipped` ``, never a bare three-digit
number for a job row, so the section-10 row regex is not confused (and that test is restricted
to section 10 anyway, 6.6).

### 4.10 The examples (`tests/api_v1_examples.py`)

New names, appended to `EXAMPLE_NAMES` and placed in §12 after `summary-warm`:

| Name | Request | Body |
|---|---|---|
| `link-accepted` | `POST /v1/links` `{"url": "https://youtu.be/k3Jx9Qp2LmA"}` at `LINK_START = 2026-12-08T09:00:00Z`, job id `LINK_JOB_ID = "9e2d4f6a8b0c1d3e5f7a9b1c3d5e7f90"` | `{"job_id": …, "status": "queued"}` |
| `link-job-queued` | `GET /v1/jobs/{id}` right after | `kind` `transcription`, `stage` null, `language` null, `source` `"youtube"`, `title` null |
| `link-job-done` | after one worker run | `stage` `transcribe`, `language` `"en"`, `duration_s` `9.8`, `source` `"youtube"`, `title` `"The roadmap, explained"` |
| `link-job-failed` | `POST` `{"url": "https://media.example.org/episodes/talk-42.mp3"}`, job id `FAILED_LINK_JOB_ID = "1a3c5e7f9b2d4f6a8c0e1b3d5f7a9c2e"`, the fake fetcher's `fail_next(PermanentFetchError("audio is larger than the 1 GiB limit (EARMARK_MAX_AUDIO_MB)", link_failure="too_large"))`, one run | `status` `failed`, `stage` `fetch`, `error` the `too_large` text, `source` `"url"`, `title` `"talk-42.mp3"` |

The YouTube fake is `FakeYoutubeSource(episodes={"k3Jx9Qp2LmA": youtube_episode("k3Jx9Qp2LmA",
title="The roadmap, explained", channel="Example Channel", published_at=None,
published_date_only=False, duration_s=None)})`; the transcriber is the builder's `SEGMENTS`
one. The bodies are what the builder returns; paste them into the contract.

The examples of earshot's ask (2): `job-queued`, `job-done`, `deleted` (upload),
`summary-job-done` and `call-job-done` each now end with `"source": null, "title": null`.

## 5. Behaviour and edge cases

1. **The 415 comes before anything is read**; then the byte cap; then an empty body; then
   validation; then URL classification. A 401 is the middleware's, before all of these.
2. **`url` length is checked by `LinkFields`** (`url is too long (at most 2048 characters)`)
   before `parse_source_url`, whose own length check stays as defence.
3. **`initial_prompt` and `language` follow `V1UploadFields` exactly**: stripped, empty means
   None, the 1000-character cap, the 100 codes in any case. JSON `null` means absent.
4. **Dedupe** uses the canonical URL and the normalised options, per owner. Two people sending
   the same link get two jobs, two downloads and two transcriptions (the decode key includes the
   owner). The same person sending `https://youtu.be/<id>` and `youtube.com/watch?v=<id>`
   gets one job. A transient failure leaves the job `queued`, so a repeat returns it.
5. **The title is set at the resolve stage**, before the download, so a fetch failure still
   shows it (the failed example). It is cleaned as untrusted text (`clean_title`: whitespace to
   spaces, controls and invisibles removed, 200 characters). Apple's and YouTube's titles are
   already cleaned to 500 by their resolvers; `clean_title` cuts further. A direct URL whose
   path is `/` or empty has `title` null.
6. **The title and the URL never reach a log line**, and the title never reaches `error` (the
   texts are fixed). The enqueue line names the canonical Apple URL, `YouTube video <id>`, or
   `audio URL on <host>`; the existing worker lines name hosts and keys.
7. **A link job writes nothing under `episodes/`** and never calls `fetcher.fetch`.
8. **`content_sha256` is overwritten on each attempt** by `set_link_content`; the purge
   closure and `transcript_keys` use whatever the last attempt downloaded. A job that failed
   before downloading has none and is purged alone.
9. **The classifier is closed.** `link_failure_text` returns only members of `LINK_JOB_TEXTS`,
   and `link_error_view` maps any stored text outside it (`requeue_stale`'s, the revocation
   text, anything written before this step) to `LINK_GENERIC`. The upload, call and summary
   views are unchanged.
10. **Messages on the mail path are unchanged**, except the two reworded `MESSAGES`. The new
    `link_failure` attribute changes no `message`, and `describe_error` does not read it.
11. **`retry_after_s`** still comes from the error (YouTube's rate limit: 3600 s; a 429's
    `Retry-After`), so a link retries on the same schedule as the mail path.
12. **D2 with fakes**: with `allow_private_fetch` off (every test default) `link_resolver` and
    `link_fetcher` are None and the main backends serve every job.
13. **Purge**: files first, as today. A link job has no staged upload; its download was released
    when it finished. `mark_purged` then clears `initial_prompt`, `url`, `title` and the dedupe
    key in the same update; the closure query and `secure_delete` are unchanged.
14. **`GET /jobs` (unversioned, operator only)** lists the operator's link jobs with `JobView`
    as for any job (a direct URL display-only, an Apple or YouTube URL whole). The unversioned
    transcript route answers its existing 409 `V1_ELSEWHERE`. A person's link jobs are not
    listed there.
15. **Revocation**: `fail_revoked_queued` fails a person's queued link jobs and clears their URL
    and title; finished ones go through `purge_job`.

## 6. Tests

Fixtures: none new. Everything runs offline against the fakes, `tests.http_helpers.mock_fetcher`
(a real `GuardedFetcher` over `httpx2.MockTransport`), the existing `guarded_fetcher_for` stub
network and resolver for address checks, and the recorded Apple fixtures in
`tests/fixtures/apple/`. `tests/v1_env.py` gains:

```python
def post_link(self, url: str | None = None, *, headers=None, json_body: Any = ..., **fields) -> Any
def submit_link(self, url: str, **fields) -> str   # asserts 202, returns job_id
```

### 6.1 The brief's criteria

| # | Criterion | Tests |
|---|---|---|
| A1 | 202 for the operator's and a person's token on an Apple, a YouTube and a direct link | `test_api_v1_links.py::test_link_accepted[operator-apple|operator-youtube|operator-url|person-…]` (6 cases; `Location` header; job row is `delivery none`, `kind ingest`, the right `source` and canonical `url`) |
| A2 | 401 without a valid token | `test_link_needs_token` (missing, wrong, revoked person token; body not read: a body that would 422 still gives 401) |
| A3 | 422 with the pinned text for each synchronous refusal and an unknown field | `test_link_refusals`, parametrized: `hello` → malformed; `ftp://x/y` → malformed; an Apple show link → `show_link`; `https://music.apple.com/x` → `not_episode`; `https://u:p@cdn.example/a.mp3` → `credentials`; `https://www.youtube.com/@channel` → `youtube_not_video`; `https://youtu.be/short` → `youtube_bad_id`; 2049 characters → url too long; `""` and `"  "` → url must not be empty; `{"url": 5}`, `{"url": null}`, `{"url": "x", "language": 3}` → must be a string; `{}` → url is required; `{"url": …, "to": "a@b"}` → unknown field; a 1001-character prompt; `language: "xx"`. Each asserts the exact `detail`, that it is in `LINK_HTTP_TEXTS` (6.6), and that no job was created. `test_link_body_errors`: 415 for `text/plain` and multipart; 413 for 64 KiB + 1 byte (declared and streamed); 422 empty body, invalid JSON, `[]`, `null` |
| A4 | Runs to `done` with no mail and no push; transcript in every format | `test_link_runs_to_done[apple|youtube|url]` (v1_env forbids mail and notify; stages seen: resolve, fetch, transcribe; `json` and `text` transcript; `fakes.fetcher.calls` holds a `DownloadCall` with the enclosure or the direct URL, never a `FetchCall`; YouTube used `youtube.download`; nothing under `data/episodes/`; `downloads/` empty afterwards) |
| A5 | Each failure class ends with its pinned text; an unexpected exception with the generic one; no exception or server text in `error` | `test_link_failure_texts`, parametrized over one injected error per code, built from the real classes: `TransientFetchError("could not resolve h.example", host=…)` (transient: status `queued`, error the `unreachable` text), `PermanentFetchError("audio request to h failed: HTTP 404", status=404)`, `BlockedAddressError(…)`, the textual-type `PermanentFetchError(…, link_failure="not_audio")`, too large, a `PermanentFetchError("too many redirects…")` → `refused`, `PermanentError(UNKNOWN_SHOW…, link_failure="not_found")` from the resolver fake, `FeedFormatError(…)` → `apple_unreadable`, ytdlp's transport `TransientError(…, link_failure="youtube_failed")`, `UnusableAudioError("could not decode x.mp3")`, `NoSpeechError(…)`; `test_link_skipped_texts` (`SkipEpisode(NO_AUDIO_REASON)` → `skipped` with that text); `test_link_youtube_refusals` (every `REFUSALS` key through the fake: the job's error equals the text; `rate_limited` leaves it `queued`); `test_link_unexpected_error` (`RuntimeError("SECRET-9 https://h.example/p?q=1")` and a `PermanentError("odd text SECRET-9")` without a code: error is `LINK_GENERIC`, `SECRET-9` absent from the row and the view); `test_link_error_view_filters` (a row whose error was written by `requeue_stale` shows `LINK_GENERIC`) |
| A6 | Another person's token gets 404 for the job, transcript and DELETE | `test_link_other_person_404` (and the operator's token on a person's job) |
| A7 | Dedupe: same person, URL in both YouTube spellings, options → same job; another person or other options → new job | `test_link_dedupe` (youtu.be vs youtube.com/watch vs scheme-less; queued and done-within-window; a different `initial_prompt`, a different `language`, another person: new ids); `test_link_dedupe_not_after_failure_or_delete`; `test_link_cache_per_person` (two people, one link: two transcriptions, `fakes.transcriber.computed == 2`); `test_link_reuses_transcript_after_window` (same person, `NoDedupeStore`: second job downloads again and finds the cache, `computed == 1`) |
| A8 | `title` and `source` right for each source, `null` on upload, call and summary jobs | `test_link_title_and_source` (Apple: the fake episode's title; YouTube: the video title; direct `…/talk%2042.mp3` → `talk 42.mp3`; direct `https://h.example/` → null; a title with `\n`, `\x1b` and 300 characters → one line of 200; null before the run, set after resolve even when fetch fails); `test_v1_views_have_null_source_and_title` (upload, call, summary: both keys present and `null`) |
| A9 | Mail path unchanged apart from the reworded texts | Existing `tests/test_api.py`, `test_submission.py`, `test_cli*.py`, `test_runner.py`, `test_delivery.py` pass unchanged (they assert through `MESSAGES`); `test_docs.py::ERROR_ROWS` and `docs/shortcut.md` carry the new `malformed` text; `test_resolve_apple.py::…messages_short…` still holds; `test_link_jobs.py::test_mail_messages_unchanged` (a sample of `fetch`, resolver and ytdlp errors keep their `message` byte for byte, and `describe_error` of each is what it was) |
| A10 | Marked-values test: no token, prompt, title or transcript text in any log; a direct URL only as its host | `test_leaks.py::test_v1_link_job_leaks_nothing` (a person token, `initial_prompt` `MARKPROMPT…`, a YouTube fake title `MARKTITLE-yt`, an Apple fake title `MARKTITLE-ap`, a direct URL `https://audio.example.net/MARKPATH/x.mp3?sig=MARKQUERY`, fake segments `MARKTEXT …`; submit, run, GET, transcript, DELETE; the captured log has none of the markers nor the token, and has `audio.example.net`); `test_v1_link_purge_leaves_no_title_or_url` (after DELETE and checkpoint, no `MARKTITLE` or `MARKPATH` in any file under the data dir, database and WAL included) |
| A11 | `whoami` 1.5; contract text, pin and examples updated together | `test_api_v1_contract.py` (6.6); the `"1.4"` assertions in `test_api_v1_calls.py`, `test_api_v1_warm.py`, `test_api_v1_people.py` become `API_V1_VERSION` / `"1.5"` |
| A12 | `make check` passes | the gate |

### 6.2 Criteria added by this plan

| # | Criterion | Tests |
|---|---|---|
| B1 | A person's link job is always guarded (D2) | `test_factory.py::test_link_backends_guarded_when_private_fetch_on` (apple resolver + http fetcher: `b.resolver.fetcher.allow_private is True`, `b.link_resolver.fetcher.allow_private is False`, same for `link_fetcher.fetcher`); `…_none_when_off`; `test_api_v1_links.py::test_person_link_uses_guarded_backends` (`Backends` with recording `link_fetcher`/`link_resolver`: a person's Apple and direct jobs use them, the operator's use the main ones) |
| B2 | DELETE clears the link and title (D3) | `test_jobs.py::test_mark_purged_clears_link_and_title`; `test_api_v1_links.py::test_link_delete` (200, `title` null afterwards, `source` kept, transcript 410, repeat DELETE 200); `test_jobs.py::test_fail_revoked_queued_clears_link` |
| B3 | Every fetch raise site carries the right code | `test_fetch.py::test_link_failure_codes` (through the existing stub network and `MockTransport`: DNS failure, connect failure, private literal, private resolution, scheme, credentials, redirect to `ftp:`, too many redirects, HTTP 404, HTTP 503, textual content type, over the cap with and without `limit_name`, empty body, short body) |
| B4 | Resolver and YouTube codes | `test_resolver.py::test_link_failure_codes` (recorded fixtures: `lookup_empty.json` → `not_found`; HTTP 400/403 lookup; an unreadable feed → `apple_unreadable`; `lookup_no_feed.json` → `SkipEpisode(NO_FEED_REASON)`); `test_ytdlp.py::test_link_failure_codes` (`_too_large`, transport, HTTP 500, cut short) |
| B5 | The classifier is closed and the texts are fixed | `test_link_jobs.py`: `test_texts_unique_ascii` (all of `LINK_JOB_TEXTS` distinct, printable ASCII, no `://`, no `<`/`>` placeholder, each at most 200 characters); `test_every_code_has_a_text`; `test_link_failure_text_is_closed` (hypothesis-free: a list of 30 exceptions of every kind, each result in `LINK_JOB_TEXTS`); `test_reasons_moved` (`resolver.NO_FEED_REASON is apple.NO_FEED_REASON`) |
| B6 | Model and store rules | `test_models.py::test_link_job_shape` (valid link job; refused with `to`, with `upload_file`, with `kind="call"`; purged link job without url valid; unpurged without url refused); `test_jobs.py::test_link_validate`, `test_link_dedupe_key_distinct` (never equals an upload, mail, summary or call key for the same strings), `test_set_link_title_rules`, `test_set_link_content_fenced` (`LeaseLostError` after a requeue) |
| B7 | Staging releases an Apple link's download | `test_staging.py::test_release_clears_download_for_every_link_source` |
| B8 | The import weight holds | existing `test_factory.py::test_pipeline_modules_import_light`, `test_fetch_module_not_imported_by_factory`, `test_resolver_modules_not_imported_by_factory` pass; add `earmark.link_jobs` to the light-import check |
| B9 | A done link job with no hash reads as unreadable, not a crash | `test_v1_jobs.py::test_transcript_without_hash_is_unreadable` |
| B10 | Docs | `test_docs.py`: `test_deploy_doc_v1_link` (20.10 exists; names `POST /v1/links`, `curl`, `EARMARK_MAX_AUDIO_MB`; says nothing to set up); `test_deploy_doc_warm_points` (21.11 says "opens a meeting" and not "when a meeting ends"); the 20.8 assertion to `"1.5"` |

### 6.3 The contract tests (`tests/test_api_v1_contract.py`)

- `API_V1_SHA256` = the new hash; add the comment line `# Version 1.4 (step 42) was
  50cca8c13491d85e36ab7b46fa832907ffbcd4e03f355503232825a5931a7658.`
- `_table_details()` reads section 10 only (`_section(10)`), so section 19's table is not
  counted there. `test_api_v1_error_table_matches` is otherwise unchanged.
- New `test_api_v1_link_texts_match`: the backticked texts of section 19's table equal, as a
  set and one row each, `LINK_HTTP_TEXTS ∪ set(LINK_JOB_TEXTS)`, where `LINK_HTTP_TEXTS` is
  built in the test from the constants (`UNAUTHORIZED_DETAIL`, `LINK_BODY_TOO_LARGE`,
  `LINK_ONLY_JSON`, `LINK_MISSING_BODY`, the two JSON texts, the unknown-field text with
  `<name>` and `LINK_FIELDS`, the six field texts, the six `MESSAGES` values for `malformed`,
  `show_link`, `not_episode`, `credentials`, `youtube_not_video`, `youtube_bad_id`, the prompt
  and language texts, `STORE_UNAVAILABLE_DETAIL`). `test_api_v1_link_text_statuses`: the
  "Where" of each job text is `failed`, except the two Apple reasons (`skipped`).
- `test_api_v1_sections_are_numbered_in_order`: `range(1, 21)`; `test_api_v1_revisions_listed`
  splits on `## 20. ` and also asserts `**1.5** (step 43`.
- `test_api_v1_version_stated`: `Version 1.5 (step 43`, `API_V1_VERSION == "1.5"`.
- The frozen-example tests: STEP36's allowed new keys become `{"kind", "source", "title"}`
  with `source` and `title` both `None`; STEP37's and STEP39's job views (`job-queued`,
  `job-done`, `deleted`, `summary-job-done`, `call-job-done`) must equal the frozen body plus
  exactly `{"source": None, "title": None}`; the other frozen bodies are compared exactly, as
  now. Add `STEP42_EXAMPLES = {"summary-warm": {"state": "loading"}}` with its own still-holds
  test.
- New `test_api_v1_link_examples_shape`: `link-job-queued` has `title` null and `source`
  `youtube`; `link-job-done` has the title; `link-job-failed`'s `error` is
  `LINK_FAILURE_MESSAGES["too_large"]`; every non-link job example has both keys null
  (earshot's ask 2).
- New `test_api_v1_section_19_states`: section 19 mentions `skipped`, `queued`, `404`,
  `2048 characters`, `EARMARK_MAX_AUDIO_MB`, `private network address`.

## 7. Verification

```bash
cd /home/sandy/dev/earmark
make check
uv run pytest tests/test_api_v1_links.py tests/test_link_jobs.py tests/test_api_v1_contract.py tests/test_leaks.py -q
uv run pytest tests/test_factory.py tests/test_fetch.py tests/test_resolver.py tests/test_ytdlp.py tests/test_jobs.py tests/test_models.py -q
git diff --stat bb9aaa0 -- src/earmark/fetch.py src/earmark/resolve src/earmark/youtube   # messages unchanged: review that only link_failure was added
```

Grep checks:

```bash
grep -rn "Share an episode from Apple Podcasts\|Only Apple Podcasts episode links" src docs/shortcut.md tests contract   # nothing
grep -n '"1.4"' tests/*.py src/earmark/api/v1.py                                                 # nothing but frozen examples' history
```

Live smoke in the sandbox (no GPU, no internet needed; a local HTTP server serves the audio).
Use a scratch directory; `EARMARK_ALLOW_PRIVATE_FETCH=true` so the operator's job may fetch from
loopback, which also shows D2 for a person:

```bash
S=$(mktemp -d); mkdir -p "$S/www"; python3 -c "
import wave,struct; w=wave.open('$S/www/talk-42.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(struct.pack('<h',1000)*16000); w.close()"
(cd "$S/www" && python3 -m http.server 8901 --bind 127.0.0.1) & WWW=$!
export EARMARK_DATA_DIR="$S/data" EARMARK_API_TOKEN=smoke-token-1 EARMARK_ALLOW_PRIVATE_FETCH=true \
  EARMARK_FETCH_BACKEND=http EARMARK_RESOLVER_BACKEND=fake EARMARK_YOUTUBE_BACKEND=fake \
  EARMARK_ASR_BACKEND=fake EARMARK_MAIL_BACKEND=fake EARMARK_NOTIFY_BACKEND=none EARMARK_LLM_BACKEND=none
EARMARK_HOST=127.0.0.1 EARMARK_PORT=8799 uv run earmark serve & API=$!; sleep 3
H="Authorization: Bearer smoke-token-1"
curl -s -H "$H" http://127.0.0.1:8799/v1/whoami                       # api_version 1.5
curl -s -H "$H" -H 'Content-Type: application/json' -d '{"url":"http://127.0.0.1:8901/talk-42.wav"}' http://127.0.0.1:8799/v1/links
curl -s -H "$H" -H 'Content-Type: application/json' -d '{"url":"https://youtu.be/k3Jx9Qp2LmA"}' http://127.0.0.1:8799/v1/links
curl -s -H "$H" -H 'Content-Type: application/json' -d '{"url":"hello"}' http://127.0.0.1:8799/v1/links   # 422 new malformed text
P=$(uv run earmark token add alex | tail -1)
curl -s -H "Authorization: Bearer $P" -H 'Content-Type: application/json' -d '{"url":"http://127.0.0.1:8901/talk-42.wav"}' http://127.0.0.1:8799/v1/links
uv run earmark worker --once; uv run earmark worker --once; uv run earmark worker --once
# GET each job: the operator's direct link is done with title "talk-42.wav", source "url";
# the YouTube one is done with the fake title; alex's is failed with the "private network address" text.
curl -s -H "$H" http://127.0.0.1:8799/v1/jobs/<id>; curl -s -H "$H" "http://127.0.0.1:8799/v1/jobs/<id>/transcript?format=text"
kill $API $WWW
```

`earmark serve` has no flags; it listens on `EARMARK_HOST:EARMARK_PORT`. `earmark token add`
prints the token alone on stdout (its `database:` line goes to stderr). If the worker's one INFO line about `EARMARK_ALLOW_PRIVATE_FETCH` is not in its
output, that is a finding.

Not verifiable here, and to be stated, not claimed: a real Apple Podcasts episode and a real
YouTube video transcribed on the Spark (the operator's check, `docs/deploy.md` 20.10).

## 8. Deviations

- **D1, `kind`.** The brief's "a new `/v1` job kind for a link" is implemented as a new kind of
  job shown as `kind: "transcription"` plus `source`. Reason: the transcript, the 409 texts and
  every client code path for a transcription apply unchanged; a new `kind` value would add a
  case for every client and a new 409 text for nothing `source` does not already say. It is
  additive to change later. The internal `kind` stays `ingest`, so there is no table rebuild.
- **D2, guarded fetch for persons.** Not in the brief. This step is the first to let a person's
  token make the server fetch a URL of the person's choosing; with
  `EARMARK_ALLOW_PRIVATE_FETCH=true` that would let any token holder reach the operator's
  private network. The operator's own jobs keep the setting.
- **D3, DELETE removes the link and title.** Not in the brief. Without it, a deleted job's row
  would still say what was transcribed, against the spirit of "DELETE deletes the data" (1.0
  §9) and of the step-36 leak rule that nothing of the request remains after a purge.
- **D4, `skipped`.** The brief lists "a subscriber-only Apple episode" among failures. The
  pipeline and the contract already have `skipped` for exactly this, with `error` set; the text
  is pinned either way.
- **D5, `done`.** The brief's "succeeded" is not a status; `done` is.
- **D6, download first.** The brief does not say how the transcript is cached. Keying it by
  bytes reuses the step 36 to 40 machinery (decode keys, per-owner caches, the purge closure)
  without a new key scheme, and never touches the shared, unowned `episodes/` cache.
- **The unreachable class is split** into four texts (`unreachable`, `http_error`, `not_audio`,
  `refused`) and Apple gets two of its own (`not_found`, `apple_unreadable`); YouTube's
  non-refusal failures get `youtube_failed`; `no_speech` is its own. The set is still closed
  and listed, which is what earshot asked for.
- **Section numbering.** The brief says Revisions "moves down one": the new route and its list
  are one section, 19, so Revisions is 20.
- **`docs/ARCHITECTURE.md`** is not edited by this plan; its updates are listed in section 3 for
  the implementer, as the brief assigns them to the step. No seam other than `/v1` changes; the
  mail contract is untouched (`make samples` produces no diff).

## 9. Out of scope

- A send or fetch rate cap per token (backlog). A person can make the server download up to
  `EARMARK_MAX_AUDIO_MB` per request; the contract does not promise a limit.
- Other podcast platforms, video files, playlists or whole shows.
- Caching by link identity (an Apple guid, a YouTube id) to skip a download.
- Exposing `title` or `source` on the unversioned API beyond today's `JobView`, or adding them
  to the mail path.
- Any change to `POST /transcriptions`, the mail contract, the Shortcut file (step 31 is not
  built), or `earmark submit`.
- earshot's share extension itself.
