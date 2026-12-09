# The /v1 API

This file is the contract of earmark's `/v1` API, which programs on the operator's hardware
use to have audio transcribed without any mail or push: upload audio, fetch the transcript
by job id, delete it. Version 1.1 (step 37, 2026-11-28) added summaries on the operator's
local model, additively. Version 1.2 (step 39, 2026-11-30) added two-channel calls and `whoami`,
additively. Version 1.3 (step 40, 2026-11-30) added a token for each person, additively. Version 1.4
(step 42, 2026-12-06) added warming the summary model, additively. Version 1.5
(step 43, 2026-12-08) added transcribing a link, additively. It was written in step 36 (2026-11-28) for earshot, the operator's
meeting transcriber, which lives outside this repo. The text between the two markers below is
the contract; a test pins it by hash. `/v1` changes only additively (new optional fields, new
routes, new values of an informational field). A breaking change is `/v2`, with its own file.

<!-- api-v1:begin -->

## 1. Version and transport

This is version 1 of the API, under the path prefix `/v1`.

- **Authentication.** Every request carries `Authorization: Bearer <token>`. The token is the
  server's own or a person's (section 17). A revoked token is refused like a wrong one.
  Without it, or with a wrong token, the answer is 401 with `WWW-Authenticate: Bearer realm="earmark"`, and
  the body is not read. `GET /healthz`, outside `/v1`, is the one route that needs no token,
  and it stays that way: it answers `{"status": "ok"}` and nothing else. `GET /v1/whoami`
  (section 16) checks a token without creating anything.
- **Reaching the service.** It listens on loopback. A program on another machine reaches it
  over an SSH tunnel to `127.0.0.1:8787`, or through the operator's TLS proxy.
- **Bodies.** Request and response bodies are UTF-8. Every error is
  `{"detail": "<message>"}`.
- **Unknown fields.** A client must ignore fields it does not know in a 200 or 202 body. That
  is what "additive" means here.
- **Nothing is sent anywhere.** A `/v1` job sends no mail and no push. Its audio and
  transcript stay on the service's host, unless the operator chose a remote ASR server, which
  then receives the audio and the `initial_prompt`. A summary job sends its transcript and
  instructions only to the operator's local model server (section 3).
- **Links are fetched.** A link job (section 19) makes the server fetch the link's audio: from
  Apple Podcasts and the show's feed and audio host, from YouTube, or from the link's own host
  and wherever it redirects. Nothing of the request but the link itself goes to them.
- **Summaries are local.** They are made by a model server that the operator runs on the
  service's host or its private network, never by a cloud model.

## 2. POST /v1/transcriptions

Uploads one audio file and queues a transcription. The body is `multipart/form-data` only;
any other content type, JSON included, is 415.

| Field | Required | Meaning |
|---|---|---|
| `file` | yes, exactly one | The audio, with an audio content type (`audio/*`) or a file name ending in an audio extension such as `.flac`, `.m4a` or `.mp3`. |
| `initial_prompt` | no | Text that primes the decoder with names and terms. At most **1000 characters** after surrounding whitespace is stripped; longer is 422. Empty means none. |
| `language` | no | One of the 100 Whisper language codes listed in section 11, in any case. Empty or absent means the language is detected. The server's own language setting does not apply to `/v1`. |

Any other field, `to` and `title` included, is a 422. The size cap is the server's
`EARMARK_MAX_UPLOAD_MB` (1024 MiB unless the operator changed it); the 413's `detail` names
it.

The answer is 202 `{"job_id", "status"}` with `Location: /v1/jobs/<job_id>`. A request
identical to one **of the same token holder's** that is queued, running, or done within the
server's dedupe window (600 s unless the operator changed it) returns that job's id instead of
a new one. Identical means the same audio bytes, the same `initial_prompt` and the same
`language`. A job that was
deleted is never returned. Sending the same request again after the window makes a new job,
which reuses the cached transcript when the audio and options match and the token holder is
the same.

The file's name is used to check that it is audio and is not stored.

## 3. POST /v1/summaries

Queues one summary of a transcript on the operator's local model. The body is JSON only
(`Content-Type: application/json`); anything else is 415.

| Field | Required | Meaning |
|---|---|---|
| `transcript` | yes | The text to summarise. It is sent to the model as the user message, verbatim. |
| `instructions` | yes | What the summary should be. It is sent as the system message, verbatim. |

Both are non-blank strings, and any other field is a 422. Neither is stripped or changed.

- **Caps.** `instructions` is at most **20000 characters**. `transcript` is at most the
  server's `EARMARK_LLM_MAX_TRANSCRIPT_CHARS`, **400000 characters** unless the operator
  changed it, which is about a 4-hour meeting. Characters are Unicode code points. The 422
  names the cap. A body larger than 12 times the two caps is 413 before it is parsed.
- **Off.** When the operator has not configured a model server (`EARMARK_LLM_BACKEND`), the
  answer is 503 and the body is not read.
- **The answer** is 202 `{"job_id", "status"}` with `Location: /v1/jobs/<job_id>`. A request
  identical to one of the same token holder's that is queued, running, or done within the
  server's dedupe window (600 s unless the operator changed it) returns that job's id instead
  of a new one. Identical means the same transcript and the same instructions. A job that failed or was deleted is never
  returned.
- **The input is deleted when the job ends.** The transcript and instructions wait on the
  service's disk only while the job is queued or running.
- **One call.** A summary is one model call. earmark does not chunk a transcript, so a client
  that has more text than fits must split it and combine the parts itself.

## 4. The prompt and Whisper's window

Whisper conditions on at most the last 223 tokens of the prompt and ignores what comes
before. 1000 characters is about 223 tokens of English names or plain prose, and more than
that for technical terms (about 630 characters fill the window) and for Chinese or Japanese
text (about 140). Put the most important terms last.

How far into the audio the prompt reaches depends on the server's decoding mode: with
sequential decoding it conditions the first windows and then the transcript's own text takes
over; with batched decoding it is applied to every chunk. The prompt is a hint, not a
guarantee.

## 5. GET /v1/jobs/{job_id}

Answers 200 with the job:

| Field | Meaning |
|---|---|
| `job_id` | The id. |
| `kind` | `transcription` (an upload or a link, section 19), `summary` or `call`. New values may be added; a client must not assume only these. |
| `status` | `queued`, `running`, `done`, `failed` or `skipped`. |
| `stage` | Where the job is or stopped: informational, `null` or a string; new values may be added. A summary job's stage is `summarize`. |
| `error` | Why a job failed or was skipped, or `null`. |
| `created_at`, `updated_at` | ISO 8601 times, UTC. |
| `language` | For a transcription, the requested language until the job is done, then the transcript's language; `null` while the language is detected and unknown. For a call, the requested language when one was given; otherwise, once the job is done, the detected language when every channel in which speech was found agrees, else `null`. Always `null` for a summary. |
| `duration_s` | The audio's length in seconds once the job is done, else `null`. For a call, the longer of its channels. Always `null` for a summary. |
| `purged_at` | When the job was deleted, else `null`. |
| `source` | `apple_podcasts`, `youtube` or `url` for a link job (section 19); `null` for an upload, a call and a summary. New values may be added. |
| `title` | For a link job, the episode's title (Apple), the video's title (YouTube), or the file name at the end of a direct link's path, as one line of at most 200 characters cleaned of control characters; `null` until the server has read the link, when there is none, and after `DELETE`. It is third-party text: show it as text, never as markup. Always `null` for an upload, a call and a summary. |

The answer is 404 for an id this API did not create, or one created with another person's
token (section 17), and the response carries
`Cache-Control: no-store`. A job that fails for a transient reason is retried by the service
with a delay; its `status` goes back to `queued` between attempts.

## 6. GET /v1/jobs/{job_id}/transcript

`?format=json` (the default) or `?format=text`; anything else is 422. A 200 carries
`Cache-Control: no-store`, and a fetch can be repeated until the job is deleted.

- `json`: `{"job_id", "language", "duration_s", "segments", "warnings"}`, where `segments`
  is a list of `{"start", "end", "text"}` in seconds. Segments are in order, `start` never
  decreases and `end >= start`. `warnings` is a list of strings.
- `text`: `text/plain; charset=utf-8`, one `[HH:MM:SS] text` line per segment.

Other states: 404 for an unknown job; 409 when the job is queued, running, failed or
skipped; 410 when it was deleted or its transcript is gone; 500 when the stored transcript
cannot be read. A summary job answers 409 here, naming the summary route. Section 10 lists the
`detail` of each. A call's transcript adds to this shape (section 15). A link job's transcript is a
transcription's.

## 7. GET /v1/jobs/{job_id}/summary

A 200 carries `Cache-Control: no-store`, and a fetch can be repeated until the job is
deleted. The body is `{"job_id", "model", "text", "warnings"}`:

- `text` is the model's Markdown exactly as the server returned it. It is untrusted text
  that earmark does not interpret: it may contain anything the model wrote.
- `model` is the operator's model name.
- `warnings` is a list of strings.

Other states: 404 for an unknown job; 409 when the job is queued, running, failed or skipped,
or is a transcription or a call job; 410 when it was deleted or its summary is gone; 500 when the stored
summary cannot be read. Section 10 lists the `detail` of each.

## 8. When a summary job fails

A summary job is `done` only when the model server provably read the whole input and the
model stopped on its own. Otherwise it fails with an `error` that earmark wrote, and nothing
is stored. No summary of part of the input is ever stored or served. The texts a client may
act on:

- Every input-fit failure starts with
  `the transcript and instructions do not fit the model's context`. A transcript under the
  character cap can still be too long for the model; the job then fails, and the client
  should send less.
- A summary that the model did not finish starts with `the summary was cut off`.
- A worker with no model server configured says
  `summaries are not configured on the worker (EARMARK_LLM_BACKEND is none)`.

## 9. DELETE /v1/jobs/{job_id}

Deletes a finished job's data: the transcript files, any staged upload, and the stored
`initial_prompt`. It answers 200 with the job as `GET` shows it, now with `purged_at` set.
A repeated `DELETE` answers 200 with the same job, so a client can retry after a lost answer.

- **Shared transcripts.** The transcript is shared by every job of the same token holder with
  the same audio, the same
  `initial_prompt` and the same `language`. Deleting one deletes the transcript for all of
  them, and every finished job that shared it becomes deleted too. A job of that kind that is
  still queued or running is left alone; if it had already found the transcript it finishes
  and its transcript is then 410, otherwise it makes its own.
- **Links.** A link job's audio is the bytes the server downloaded. Its transcript is shared
  with the same holder's other jobs, uploads included, whose audio has the same bytes and
  options, and deleting one deletes it for all of them.
- **Calls.** Deleting a call deletes the transcript of each of its channels (one per
  channel's audio with the call's `initial_prompt` and `language`), both staged files and the
  stored `initial_prompt`. The rule above applies to each channel: every finished job, a
  transcription or another call, that shares either transcript is deleted too, and so, in
  turn, is every finished job sharing a transcript of those. A queued or running call is
  refused with 409.
- **Other people.** A job is never shared with another token holder's, and deleting one never
  touches another person's job.
- **Active jobs.** A queued or running job is refused with 409. There is no cancel.
- **Summaries.** A summary job's summary file and any input left are removed. A summary is
  never shared between jobs, so deleting one deletes only that job.
- **What remains.** The job's row: its id, status, stage, error, times, language, duration,
  `purged_at`, for a link job its `source` (its link and `title` are removed), for a call its channels' peaks, skip reasons, languages and durations, and a
  hash of the audio (of each channel's audio for a call).
- **Not shredding.** Files are unlinked and the database overwrites freed space, but
  filesystem blocks and backups of the server's data directory are outside earmark's reach.

## 10. Errors

Every error is `{"detail": "<message>"}`. Text in angle brackets varies. `POST /v1/links` and
every `error` a link job can show are listed together in section 19.

| Status | `detail` | When |
|---|---|---|
| 401 | `missing or invalid API token` | Any route, no, wrong or revoked token |
| 403 | `this token may use only the /v1 API` | A person's token on any route outside /v1 except /healthz |
| 404 | `job not found` | Unknown job, a job this API did not create, or another token holder's job |
| 409 | `this job has no transcript yet; it is <status>` | Transcript of a queued or running job |
| 409 | `this job has no transcript yet; it is <status> (stage: <stage>)` | The same, once a stage is set |
| 409 | `this job has no transcript; it failed` | Transcript of a failed job |
| 409 | `this job has no transcript; it was skipped` | Transcript of a skipped job |
| 409 | `this job is still <status>; delete it once it has finished` | DELETE of a queued or running job |
| 409 | `this job has no summary yet; it is <status>` | Summary of a queued or running job |
| 409 | `this job has no summary yet; it is <status> (stage: <stage>)` | The same, once a stage is set |
| 409 | `this job has no summary; it failed` | Summary of a failed job |
| 409 | `this job has no summary; it was skipped` | Summary of a skipped job |
| 409 | `this job is a transcription; fetch its transcript from /v1/jobs/{job_id}/transcript` | The summary route on a transcription job |
| 409 | `this job is a summary; fetch it from /v1/jobs/{job_id}/summary` | The transcript route on a summary job |
| 409 | `this job is a call; fetch its transcript from /v1/jobs/{job_id}/transcript` | The summary route on a call job |
| 410 | `this job was deleted; its transcript is gone` | Transcript of a deleted job |
| 410 | `the transcript of this job is gone; send the audio again` | Its files are missing |
| 410 | `this job was deleted; its summary is gone` | Summary of a deleted job |
| 410 | `the summary of this job is gone; send the transcript again` | Its file is missing |
| 413 | `the upload is larger than the <limit> limit (EARMARK_MAX_UPLOAD_MB)` | A file is over the cap (each file of a call) |
| 413 | `the request body is larger than <limit>, the most a transcript at the server's cap can take (EARMARK_LLM_MAX_TRANSCRIPT_CHARS)` | A summary body over 12 times the caps |
| 415 | `send a multipart form (Content-Type: multipart/form-data) with the audio in a field named 'file'` | Not multipart |
| 415 | `send a multipart form (Content-Type: multipart/form-data) with the audio in fields named 'near' and 'far'` | A call that is not multipart |
| 415 | `send JSON (Content-Type: application/json) with the fields transcript and instructions` | A summary request that is not JSON |
| 415 | `the file does not look like audio: send it with an audio content type such as audio/mpeg, or a file name ending in an audio extension such as .mp3 or .m4a` | Not audio |
| 422 | `unknown field '<name>' (allowed: file, initial_prompt, language)` | Any other field of a transcription |
| 422 | `unknown field '<name>' (allowed: transcript, instructions)` | Any other field of a summary |
| 422 | `unknown field '<name>' (allowed: near, far, initial_prompt, language, harmonize)` | Any other field of a call |
| 422 | `the form must have exactly one file field named 'file'` | No file, or two |
| 422 | `the form must have exactly one file field named '<name>'` | A call without `near` or `far`, or with two of one |
| 422 | `harmonize must be 'true' or 'false'` | Any other value of `harmonize` |
| 422 | `the uploaded file is empty` | An empty file |
| 422 | `the multipart form is malformed` | A body that does not parse |
| 422 | `the multipart form has no boundary` | No boundary in the content type |
| 422 | `the multipart form is incomplete` | A truncated body |
| 422 | `the form has too many parts` | More than 8 parts |
| 422 | `field '<name>' is given more than once` | A repeated field |
| 422 | `field '<name>' must be a text field` | A text field sent as a file |
| 422 | `field '<name>' is too long` | A text field over its byte cap |
| 422 | `field '<name>' is not valid UTF-8` | A text field that is not UTF-8 |
| 422 | `initial_prompt is too long (at most 1000 characters)` | A prompt over the cap |
| 422 | `language must be a Whisper language code such as 'en'; leave it out to detect the language` | An unknown language |
| 422 | `format: Input should be 'json' or 'text'` | Another transcript format |
| 422 | `request body is missing; send a JSON object with transcript and instructions` | An empty summary body |
| 422 | `request body is not valid JSON` | A summary body that is not JSON |
| 422 | `request body must be a JSON object sent with Content-Type: application/json` | A summary body that is not an object |
| 422 | `transcript is required` | No `transcript` |
| 422 | `instructions is required` | No `instructions` |
| 422 | `transcript must not be empty` | A blank transcript |
| 422 | `instructions must not be empty` | Blank instructions |
| 422 | `instructions is too long (at most 20000 characters)` | Instructions over the cap |
| 422 | `transcript is too long (at most <n> characters on this server; EARMARK_LLM_MAX_TRANSCRIPT_CHARS)` | A transcript over the server's cap |
| 500 | `the transcript of this job is unreadable; send the audio again` | A stored transcript that does not parse |
| 500 | `the summary of this job is unreadable; send the transcript again` | A stored summary that does not parse |
| 500 | `could not delete the transcript files; try again` | DELETE could not remove a file |
| 500 | `could not delete the summary files; try again` | DELETE could not remove a file of a summary job |
| 503 | `summaries are not configured on this server (EARMARK_LLM_BACKEND)` | `POST /v1/summaries` or `POST /v1/summaries/warm` with no model server |
| 503 | `the job store is unavailable; try again shortly` | With `Retry-After: 5` |

## 11. The language codes

`language` is one of these 100 codes (a code is case-insensitive in a request):

<!-- api-v1-languages -->

```text
af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo fr gl gu ha haw
he hi hr ht hu hy id is it ja jw ka kk km kn ko la lb ln lo lt lv mg mi mk ml mn mr ms mt
my ne nl nn no oc pa pl ps pt ro ru sa sd si sk sl sn so sq sr su sv sw ta te tg th tk tl
tr tt uk ur uz vi yi yo zh yue
```

`yue` exists only in the `large-v3` model; with an older model a job asking for it fails.

## 12. Examples

Each block up to `DELETE` is the exact response of a job of 64 bytes of audio uploaded as
`meeting.flac` with `language=en` and no prompt. The summary examples follow them, and the call
examples follow those. The link examples (section 19) come last.

`POST /v1/transcriptions`, 202:

<!-- api-v1-example:accepted -->

```json
{ "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01", "status": "queued" }
```

`GET /v1/jobs/{job_id}` right after:

<!-- api-v1-example:job-queued -->

```json
{
  "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
  "kind": "transcription",
  "status": "queued",
  "stage": null,
  "error": null,
  "created_at": "2026-11-28T09:00:00Z",
  "updated_at": "2026-11-28T09:00:00Z",
  "language": "en",
  "duration_s": null,
  "purged_at": null,
  "source": null,
  "title": null
}
```

`GET /v1/jobs/{job_id}/transcript` before the job has run, 409:

<!-- api-v1-example:error -->

```json
{ "detail": "this job has no transcript yet; it is queued" }
```

`GET /v1/jobs/{job_id}` once done:

<!-- api-v1-example:job-done -->

```json
{
  "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
  "kind": "transcription",
  "status": "done",
  "stage": "transcribe",
  "error": null,
  "created_at": "2026-11-28T09:00:00Z",
  "updated_at": "2026-11-28T09:10:05Z",
  "language": "en",
  "duration_s": 9.8,
  "purged_at": null,
  "source": null,
  "title": null
}
```

`GET /v1/jobs/{job_id}/transcript?format=json`:

<!-- api-v1-example:transcript-json -->

```json
{
  "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
  "language": "en",
  "duration_s": 9.8,
  "segments": [
    { "start": 0.0, "end": 4.2, "text": "Good morning, everyone." },
    { "start": 4.2, "end": 9.8, "text": "Let's start with the roadmap." }
  ],
  "warnings": []
}
```

`GET /v1/jobs/{job_id}/transcript?format=text`:

<!-- api-v1-example:transcript-text -->

```text
[00:00:00] Good morning, everyone.
[00:00:04] Let's start with the roadmap.
```

`DELETE /v1/jobs/{job_id}`:

<!-- api-v1-example:deleted -->

```json
{
  "job_id": "3f9c2a7e5b1d4c8e9a6f0b2d4e6a8c01",
  "kind": "transcription",
  "status": "done",
  "stage": "transcribe",
  "error": null,
  "created_at": "2026-11-28T09:00:00Z",
  "updated_at": "2026-11-28T09:11:05Z",
  "language": "en",
  "duration_s": 9.8,
  "purged_at": "2026-11-28T09:11:05Z",
  "source": null,
  "title": null
}
```

`POST /v1/summaries` with the transcript `[00:00:00] **Alice:** Good morning, everyone.` and
the instructions `Summarise the decisions as a Markdown list.`, 202:

<!-- api-v1-example:summary-accepted -->

```json
{ "job_id": "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c", "status": "queued" }
```

`GET /v1/jobs/{job_id}/summary` before the job has run, 409:

<!-- api-v1-example:summary-error -->

```json
{ "detail": "this job has no summary yet; it is queued" }
```

`GET /v1/jobs/{job_id}` of the summary job once done:

<!-- api-v1-example:summary-job-done -->

```json
{
  "job_id": "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c",
  "kind": "summary",
  "status": "done",
  "stage": "summarize",
  "error": null,
  "created_at": "2026-11-28T10:00:00Z",
  "updated_at": "2026-11-28T10:02:05Z",
  "language": null,
  "duration_s": null,
  "purged_at": null,
  "source": null,
  "title": null
}
```

`GET /v1/jobs/{job_id}/summary`:

<!-- api-v1-example:summary -->

```json
{
  "job_id": "7b1e4d9a2c3f4e5a8b6c0d1e2f3a4b5c",
  "model": "example-model",
  "text": "## Decisions\n\n- Ship the roadmap in March.\n",
  "warnings": []
}
```

The call examples are of two 1-second 16 kHz mono WAV files, `near` peaking at -6.0 dBFS and
`far` at -12.0 dBFS, sent with `language=en`.

`POST /v1/calls`, 202:

<!-- api-v1-example:call-accepted -->

```json
{ "job_id": "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d", "status": "queued" }
```

`GET /v1/jobs/{job_id}` of the call once done:

<!-- api-v1-example:call-job-done -->

```json
{
  "job_id": "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d",
  "kind": "call",
  "status": "done",
  "stage": "transcribe",
  "error": null,
  "created_at": "2026-11-30T09:00:00Z",
  "updated_at": "2026-11-30T09:20:05Z",
  "language": "en",
  "duration_s": 12.0,
  "purged_at": null,
  "source": null,
  "title": null
}
```

`GET /v1/jobs/{job_id}/transcript?format=json` of the call:

<!-- api-v1-example:call-transcript-json -->

```json
{
  "job_id": "5c8d2b7a1e3f4a6b9c0d2e4f6a8b1c3d",
  "language": "en",
  "duration_s": 12.0,
  "segments": [
    { "start": 0.0, "end": 4.0, "text": "Good morning, everyone.", "channel": "near" },
    { "start": 4.2, "end": 8.5, "text": "So the migration lands on Friday.", "channel": "far" },
    { "start": 8.6, "end": 12.0, "text": "Great, see you then.", "channel": "far" }
  ],
  "warnings": [],
  "channels": {
    "near": {
      "status": "transcribed",
      "reason": null,
      "language": "en",
      "duration_s": 8.4,
      "peak_dbfs": -6.0
    },
    "far": {
      "status": "transcribed",
      "reason": null,
      "language": "en",
      "duration_s": 12.0,
      "peak_dbfs": -12.0
    }
  },
  "harmonize": { "enabled": true, "dropped": 1 }
}
```

`GET /v1/jobs/{job_id}/transcript?format=text` of the call:

<!-- api-v1-example:call-transcript-text -->

```text
[00:00:00] near: Good morning, everyone.
[00:00:04] far: So the migration lands on Friday.
[00:00:08] far: Great, see you then.
```

`GET /v1/whoami`:

<!-- api-v1-example:whoami -->

```json
{ "label": "operator", "api_version": "1.5" }
```

`GET /v1/whoami` with a person's token labelled `alex`:

<!-- api-v1-example:whoami-person -->

```json
{ "label": "alex", "api_version": "1.5" }
```

`GET /jobs` with a person's token, 403:

<!-- api-v1-example:forbidden -->

```json
{ "detail": "this token may use only the /v1 API" }
```

`POST /v1/summaries/warm` when the model server is Ollama, 202:

<!-- api-v1-example:summary-warm -->

```json
{ "state": "loading" }
```

`POST /v1/links` with `{"url": "https://youtu.be/k3Jx9Qp2LmA"}`, 202:

<!-- api-v1-example:link-accepted -->

```json
{ "job_id": "9e2d4f6a8b0c1d3e5f7a9b1c3d5e7f90", "status": "queued" }
```

`GET /v1/jobs/{job_id}` of that job right after; the title is not known yet:

<!-- api-v1-example:link-job-queued -->

```json
{
  "job_id": "9e2d4f6a8b0c1d3e5f7a9b1c3d5e7f90",
  "kind": "transcription",
  "status": "queued",
  "stage": null,
  "error": null,
  "created_at": "2026-12-08T09:00:00Z",
  "updated_at": "2026-12-08T09:00:00Z",
  "language": null,
  "duration_s": null,
  "purged_at": null,
  "source": "youtube",
  "title": null
}
```

The same job once done:

<!-- api-v1-example:link-job-done -->

```json
{
  "job_id": "9e2d4f6a8b0c1d3e5f7a9b1c3d5e7f90",
  "kind": "transcription",
  "status": "done",
  "stage": "transcribe",
  "error": null,
  "created_at": "2026-12-08T09:00:00Z",
  "updated_at": "2026-12-08T09:10:05Z",
  "language": "en",
  "duration_s": 9.8,
  "purged_at": null,
  "source": "youtube",
  "title": "The roadmap, explained"
}
```

A link job that failed: a direct link to `https://media.example.org/episodes/talk-42.mp3` whose
audio was over the cap. The title is known from the link:

<!-- api-v1-example:link-job-failed -->

```json
{
  "job_id": "1a3c5e7f9b2d4f6a8c0e1b3d5f7a9c2e",
  "kind": "transcription",
  "status": "failed",
  "stage": "fetch",
  "error": "The audio is larger than this server's limit (EARMARK_MAX_AUDIO_MB).",
  "created_at": "2026-12-08T09:10:05Z",
  "updated_at": "2026-12-08T09:10:10Z",
  "language": null,
  "duration_s": null,
  "purged_at": null,
  "source": "url",
  "title": "talk-42.mp3"
}
```

## 13. POST /v1/calls

Uploads the two channels of one call recording and queues one job of kind `call` that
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
channel has speech, the job fails.

## 14. The silence skip and harmonize

**The silence skip.** Before transcribing, the server measures each channel's peak level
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
time the transcript is fetched.

## 15. A call's transcript

`GET /v1/jobs/{job_id}/transcript` of a call job answers in the states of section 6.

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

A transcription job's transcript is unchanged.

## 16. GET /v1/whoami

Answers 200 `{"label", "api_version"}` with `Cache-Control: no-store`, or 401 for a
missing or wrong token (section 1). It creates nothing and touches no job, so a client can
call it to check its token.

- `label` names the holder of the token: `operator` for the server's token, otherwise the
  label the operator gave the person's token (1 to 32 characters of `a-z`, `0-9` and `-`). A
  client must not assume either.
- `api_version` is this contract's version as a string, `"1.5"`. A client may compare it to
  decide whether a route exists.

## 17. Tokens for each person

- **Issuing.** The operator can give each person a token of their own. A client treats it as
  an opaque bearer token: the same header, the same 401.
- **Ownership.** Every job belongs to the token holder whose token created it. With any other
  token (the server's own included), `GET /v1/jobs/{id}`, its transcript, its summary and
  `DELETE` answer 404 `job not found`, exactly as for an id that does not exist.
- **Dedupe and caches.** Dedupe (sections 2, 3, 13 and 19) and shared transcripts (section 9)
  apply within one token holder's jobs. Two people sending the same audio each get their own
  job, and each is transcribed. Neither can tell, from any answer or its timing, whether the
  other sent it.
- **Rotation.** A rotated token stops working at once. The new token sees the same jobs.
- **Revocation.** A revoked token is 401 `missing or invalid API token`. Its jobs are then
  deleted, finished jobs as `DELETE` deletes them and queued ones failed with
  `the token was revoked`, unless the operator kept them. Either way no token can reach them
  again.
- **Scope.** A person's token may use `/v1` only. Every other route except `/healthz`
  answers 403 `this token may use only the /v1 API`.
- **`whoami`** answers the token's own label (section 16).

## 18. POST /v1/summaries/warm

Asks the server to have the summary model loaded, so that a summary sent soon after does not
wait while the model server loads it. It is a hint: a summary works without it.

- **Tokens.** As for `POST /v1/summaries`: the server's token or a person's (section 17). A
  missing, wrong or revoked token is 401.
- **The body is not read**, whatever it is and whatever its content type. Send none.
- **Off.** When the operator has not configured a model server (`EARMARK_LLM_BACKEND`), the
  answer is 503 `summaries are not configured on this server (EARMARK_LLM_BACKEND)`.
- **The answer** comes at once: 202 `{"state": "<state>"}` with `Cache-Control: no-store`.
  - `loading`: the server has asked the model server to load the model, or to keep it loaded.
    It does not say whether the model was already loaded.
  - `always_loaded`: the operator's model server keeps its model loaded; nothing was asked
    of it.

  A client must accept any other string as `state`.
- **Best effort.** The model server is asked after the answer is sent. If that fails, nothing
  tells the client: the next summary loads the model itself, as it would without this call. A
  call while a load is under way starts no second one. There is no rate limit and no 429.
- **Nothing is created.** It makes no job and stores nothing, and it sends no transcript or
  instructions anywhere.
- **The model is shared.** One model serves every token holder, so a summary is faster while
  the model is loaded, whoever loaded it, by a summary or by this route; that was already so
  in 1.1. The answer and its timing are the same whether the model was loaded or not, so they
  say nothing of what anyone else did.
- **Since 1.4.** A client can read `api_version` from `GET /v1/whoami` (section 16) and skip
  this route on an older server.

## 19. POST /v1/links

Queues the transcription of the audio behind a link. The body is JSON only
(`Content-Type: application/json`); anything else is 415. It is at most 64 KiB; larger is 413.

| Field | Required | Meaning |
|---|---|---|
| `url` | yes | An Apple Podcasts episode link, a YouTube video link, or a direct `http` or `https` link to an audio file. At most **2048 characters** after surrounding whitespace is stripped. An Apple or YouTube link may leave out `https://`; a direct link may not. |
| `initial_prompt` | no | As in section 2. `null` or empty means none. |
| `language` | no | As in section 2. `null` or empty means the language is detected. |

Any other field is a 422. The token is the server's own or a person's (section 17).

- **Checked at once.** The server classifies the link without contacting anything. A link that
  is not one of the three kinds, an Apple link that is not one episode, a YouTube link that is
  not one video, or a link with a user name or password is a 422 with a text from the list
  below. A direct link is not checked for being audio, or for its address, until the job runs.
- **The answer** is 202 `{"job_id", "status"}` with `Location: /v1/jobs/<job_id>`. A request
  identical to one of the same token holder's that is queued, running, or done within the
  server's dedupe window (600 s unless the operator changed it) returns that job's id.
  Identical means the same link, the same `initial_prompt` and the same `language`. The same
  link means: one Apple episode in the same store, whatever the link's slug or extra
  parameters; one YouTube video in any of its link forms (`youtu.be/<id>`,
  `youtube.com/watch?v=<id>`, `/shorts/<id>`, ...); a direct link with the same text apart from
  its `#fragment`. A job that failed, was skipped or was deleted is never returned.
- **The job** is of kind `transcription`, with `source` and `title` (section 5). It is
  `queued`, then `running` through the stages `resolve`, `fetch` and `transcribe`. Each attempt
  downloads the audio again, at most `EARMARK_MAX_AUDIO_MB` (1024 MiB unless the operator
  changed it). The server never fetches from a private network address for a person's token.
  Its transcript, its 409, 410 and 500 answers, and `DELETE` are as for an upload (sections 6
  and 9); the transcript is shared with the holder's other jobs whose audio has the same bytes
  and options, so a link sent again after the window usually finds its transcript already
  made. Nothing is mailed or pushed.
- **When it does not succeed**, the job ends `failed`, or `skipped` for an Apple episode that
  has no public audio, and its `error` is one of the texts below, verbatim, never anything
  else. A failure that may pass (a server that cannot be reached, an HTTP 5xx, YouTube limiting
  requests) first puts the job back to `queued` with the same `error`, to be tried again later;
  it is `failed` once no attempt is left.
- **Since 1.5.** A client can read `api_version` from `GET /v1/whoami` (section 16). An older
  server answers this route 404 `Not Found`.

**Every fixed text of this route and of a link job.** When a request has several problems,
`detail` joins their texts with `; `. Text in angle brackets varies.

| Where | Text | When |
|---|---|---|
| 401 | `missing or invalid API token` | No, wrong or revoked token |
| 413 | `request body is larger than 64 KiB` | A body over 64 KiB |
| 415 | `send JSON (Content-Type: application/json) with the field url` | A body that is not JSON |
| 422 | `request body is missing; send a JSON object with url` | An empty body |
| 422 | `request body is not valid JSON` | A body that does not parse |
| 422 | `request body must be a JSON object sent with Content-Type: application/json` | A body that is not an object |
| 422 | `unknown field '<name>' (allowed: url, initial_prompt, language)` | Any other field |
| 422 | `url is required` | No `url` |
| 422 | `url must be a string` | `url` is not a string |
| 422 | `initial_prompt must be a string` | `initial_prompt` is neither a string nor `null` |
| 422 | `language must be a string` | `language` is neither a string nor `null` |
| 422 | `url must not be empty` | A blank `url` |
| 422 | `url is too long (at most 2048 characters)` | A `url` over the cap |
| 422 | `That is not a valid link. Share a podcast episode, a YouTube video or a link to an audio file.` | Not a link of the three kinds, or a scheme other than http and https |
| 422 | `This links to a whole show. Share a single episode instead.` | An Apple link to a whole show |
| 422 | `This Apple link is not a podcast episode.` | An apple.com link that is not an episode |
| 422 | `Links with a user name or password are not supported.` | A link with a user name or password |
| 422 | `This YouTube link is not a single video. Share a video, not a channel, playlist or search.` | A YouTube link that is not one video |
| 422 | `This YouTube link has no valid video id.` | A YouTube link whose video id is not valid |
| 422 | `initial_prompt is too long (at most 1000 characters)` | A prompt over the cap |
| 422 | `language must be a Whisper language code such as 'en'; leave it out to detect the language` | An unknown language |
| 503 | `the job store is unavailable; try again shortly` | With `Retry-After: 5` |
| `failed` | `A server on the way to the audio could not be reached, or the connection broke off.` | A server on the way could not be reached or broke off; retried first |
| `failed` | `A server on the way to the audio answered with an error.` | A server answered with an HTTP error; a 5xx, 408 or 429 is retried first |
| `failed` | `The link did not lead to audio that earmark can read.` | The link led to a web page or other text, or to audio that cannot be decoded |
| `failed` | `The audio is larger than this server's limit (EARMARK_MAX_AUDIO_MB).` | The audio is over `EARMARK_MAX_AUDIO_MB` |
| `failed` | `The link leads to a private network address, which earmark does not fetch.` | The link, or a redirect, leads to a private network address |
| `failed` | `The link leads somewhere earmark does not fetch from: a scheme other than http or https, a user name or password, or too many redirects.` | A scheme other than http or https, a user name or password, or too many redirects |
| `failed` | `Apple Podcasts has no public episode at this link.` | Apple has no such episode, or its feed lists no audio for it |
| `failed` | `Apple Podcasts or the show's feed answered with something earmark cannot read.` | An Apple answer or the show's feed cannot be read |
| `failed` | `YouTube did not deliver the audio of this video.` | yt-dlp could not reach YouTube or the download broke off; retried first |
| `failed` | `No speech was found in the audio.` | The audio decodes but holds no speech |
| `skipped` | `This show has no public RSS feed. It may be for subscribers only or exclusive to Apple Podcasts.` | The show has no public feed |
| `skipped` | `This episode has no public audio in the show's feed. It may be for subscribers only or exclusive to Apple Podcasts.` | The episode has no public audio (subscribers only) |
| `failed` | `This YouTube video is private.` | YouTube, `private` |
| `failed` | `This YouTube video is for channel members only.` | YouTube, `members` |
| `failed` | `This YouTube video is for YouTube Premium members only.` | YouTube, `premium` |
| `failed` | `This YouTube video is age-restricted, and earmark does not sign in to YouTube.` | YouTube, `age` |
| `failed` | `This YouTube video needs a signed-in account, and earmark does not sign in to YouTube.` | YouTube, `sign_in` |
| `failed` | `This YouTube video is unavailable: it was removed, or never existed.` | YouTube, `removed` |
| `failed` | `This YouTube video is not available in this server's country.` | YouTube, `geo` |
| `failed` | `This is a live stream. Share it again once it has ended and YouTube has processed the recording.` | YouTube, `live` |
| `failed` | `This premiere or live stream has not started yet. Share it again once it has aired.` | YouTube, `upcoming` |
| `failed` | `This live stream has just ended and YouTube is still processing it. Share it again later.` | YouTube, `post_live` |
| `failed` | `YouTube asked this server to sign in to prove it is not a bot, and earmark does not sign in. Share it again later.` | YouTube, `bot` |
| `failed` | `YouTube is limiting requests from this server; earmark tries again in an hour.` | YouTube, `rate_limited`; retried first |
| `failed` | `This YouTube link did not lead to a single video.` | YouTube, `not_video` |
| `failed` | `YouTube would not play this video.` | YouTube, `refused` |
| `failed` | `YouTube offered no audio-only stream for this video. yt-dlp may be out of date, or its JavaScript runtime missing: run earmark doctor (docs/deploy.md section 18).` | YouTube, `no_audio` |
| `failed` | `yt-dlp could not read this video, which usually means it is out of date: upgrade it and rebuild the images (docs/deploy.md section 18).` | YouTube, `out_of_date` |
| `failed` | `YouTube refused the download (HTTP 403), which usually means yt-dlp is out of date: upgrade it and rebuild the images (docs/deploy.md section 18).` | YouTube, `http_403` |
| `failed` | `yt-dlp chose a stream outside YouTube's media hosts; nothing was downloaded.` | YouTube, `off_host` |
| `failed` | `yt-dlp finished without writing the audio file; it may be out of date (docs/deploy.md section 18).` | YouTube, `nothing` |
| `failed` | `The link could not be transcribed because of a problem on this server.` | Anything else |

## 20. Revisions

- **1.0** (step 36, 2026-11-28): transcriptions.
- **1.1** (step 37, 2026-11-28): `kind`, the summary routes, the caps and section 8.
  Additive.
- **1.2** (step 39, 2026-11-30): two-channel calls (`POST /v1/calls`, the job kind `call`,
  the silence skip, harmonize, the transcript additions), `GET /v1/whoami`, and the statement
  that `/healthz` stays unauthenticated. Additive.
- **1.3** (step 40, 2026-11-30): a token for each person: ownership and the 404 for another
  holder's job, per-person dedupe and transcripts, rotation and revocation, the 403 outside
  `/v1`, `whoami`'s label. Additive.
- **1.4** (step 42, 2026-12-06): `POST /v1/summaries/warm` and its states `loading` and
  `always_loaded`. Additive.
- **1.5** (step 43, 2026-12-08): `POST /v1/links`, `source` and `title` on every job (`null`
  except on a link job), and the list of a link's texts in section 19. Additive.

<!-- api-v1:end -->
