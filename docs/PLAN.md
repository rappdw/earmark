# Implementation plan

The steps are each small enough for one implementer and checkable in the dev sandbox.
Read `docs/ARCHITECTURE.md` first: this file says what to build in what order, and that
file says how the pieces fit.

**Re-scoped on 2026-11-23 (steps 22–27).** Steps 01–21 built the full pipeline. That
pipeline resolved an episode, transcribed it, and analysed it with Claude. It then wrote
the result into a vault, linked entities, indexed it for search, and produced a weekly
digest. It is tagged `v0.1.0-full-pipeline`. See "Re-scope: a transcription and delivery
service" below.

**Widened on 2026-11-24 (steps 28–31).** The repo becomes the whole system: the iOS
Shortcut, the service, and the PKA receiving skill, with the two seams between them. See
"System scope: one repo for the whole system" below.

**Added on 2026-11-25 (steps 32–34).** YouTube as a source, with contract 2; the
transcript by job id; and the CLI as an API client. All three come from the first real use
on the Spark. Step 35, added the same day, documents the certificate route the operator took
there.

**Added on 2026-11-28 (step 36).** A versioned API for programs, asked for by earshot (the
operator's meeting transcriber) to replace its own transcription container on the Spark.
A job submitted there is transcribed and kept for its client, and nothing about it leaves
the Spark. Step 37, added the same day, adds summaries on a local model to that API: earshot
becomes a thin front end, and all model work moves to the Spark. It partly reverses the
re-scope of 2026-11-23, which removed analysis, but only under `/v1` and only on a local
model.

**Added on 2026-11-29 (step 38).** The operator gave earmark its own mailbox, which signs in
with OAuth (XOAUTH2) instead of a password. Its settings live in a mail file in the format
the operator already uses for the AMAP router's accounts, but in a file of earmark's own.

**Added on 2026-11-30 (steps 39–40).** earshot becomes native Mac and iPhone apps over `/v1`,
used by the operator and a few family members. Step 39 moves earshot's two-channel merge of a
call recording into earmark, with a `whoami` route for the apps' setup screen. Step 40 gives
each person a token of their own, and keeps each person's jobs apart from everyone else's.
Both contracts were agreed with earshot first, and the operator gave the go.

**Added on 2026-12-03 (step 41).** Two things from the first redeploy on the Spark. A bare
`earmark token add` typed on the host (outside the container) made a database of its own in
`./data` and put the token there, so the running service never saw it; the token commands must
never create a database. And every source change rebuilt CUDA CTranslate2 from scratch, because
its build came after `COPY src` in `Dockerfile.gpu`.

**Added on 2026-12-04 (step 42).** On the Spark a summary after Ollama had unloaded
gpt-oss-120b took about 80 s, nearly all of it the 65 GB load; with the model loaded, 2.5 s.
earshot asks earmark to start that load early, when audio is sent for transcription and when a
user opens a meeting that has no summary yet. Agreed with earshot on 2026-12-04.

**Added on 2026-12-08 (step 43).** The operator wants to share a link (a YouTube video, a
podcast episode) from the iPhone to earshot, and have the transcript appear in earshot's
library. earmark already transcribes links, but only on the mail path, which a person's token
cannot use. earshot asked on 2026-12-08; the shape below is earmark's proposal, accepted
unchanged; the operator's go was given the same day through earshot.

## Status

Update this table when a step passes verification. Each step is one commit titled
`step NN: <title>`, so `git log --grep '^step'` gives the history.

| Step | Title | Depends on | Status |
|---|---|---|---|
| 01 | Scaffold, tooling, config | — | done |
| 01a | CI: the gate on every push | 01 | done |
| 02 | Core contracts and fakes | 01 | done |
| 03 | Job store | 02 | done |
| 04 | Ingest API | 03 | done |
| 05 | Pipeline runner and worker | 04 | done |
| 06 | Guarded fetch and audio download | 05 | done |
| 07 | Resolver: Apple → iTunes → RSS | 06 | done |
| 08 | Transcription: faster-whisper | 05 | done |
| 09 | Transcription: remote ASR backend | 08 | done |
| 10 | Analysis I: schema, prompts, Claude, one-shot | 05 | done |
| 11 | Analysis II: local LLM backend, map-reduce | 10 | done |
| 12 | Vault writer | 05 | done |
| 13 | Entity registry and linking | 10, 12 | done |
| 14 | Vector index and search | 05 | done |
| 15 | Notifications and doctor | 05 | done |
| 16 | Deployment and Shortcut docs | 06–15 | done |
| 17 | Extension: re-run a prompt | 10, 12 | done |
| 18 | Extension: weekly digest | 10, 12 | done |
| 19 | Fix: library errors are not bad audio | 08 | done |
| 20 | Fix: dry-run findings (third-party URL logging, noisy output) | 19 | done |
| 21 | Hugging Face telemetry off by default | 20 | done |
| 22 | Re-scope I: remove analysis, vault, entities, search, re-run, digest | 21 | done |
| 23 | Re-scope II: architecture and CLAUDE.md | 22 | done |
| 24 | Transcription requests: audio upload or URL, destination, instructions | 23 | done |
| 25 | Delivery: the transcript note and the email | 24 | done |
| 26 | GPU transcription inside the image | 25 | done |
| 27 | Docs, runbook and Shortcut for the transcription service | 26 | done |
| 28 | System scope: the three parts and the two seams | 27 | done |
| 29 | The mail contract as a tested seam | 28 | done |
| 30 | The PKA marketplace and the receiving skill | 29 | done |
| 31 | The Shortcut as a file | 28 | todo |
| 32 | YouTube as a source | 30 | done |
| 33 | The transcript by job id | 32 | done |
| 34 | The CLI as an API client | 33 | done |
| 35 | Your own certificate | 34 | done |
| 36 | Transcription without delivery: the /v1 API | 35 | done |
| 37a | Summaries I: summary jobs on a fake model | 36 | done |
| 37b | Summaries II: the local model servers | 37a | done |
| 38 | Mail sign-in with OAuth (XOAUTH2) from a mail file | 37b | done |
| 39 | Two-channel calls on /v1, and whoami | 38 | done |
| 40 | A token for each person on /v1 | 39 | done |
| 41 | Token commands never make a database; CTranslate2 build cached | 40 | done |
| 42 | Warm the summary model: POST /v1/summaries/warm | 40 | done |
| 43 | Transcribe a link on /v1: POST /v1/links | 42 | todo |

Steps 01–05 are strictly sequential and end with a walking skeleton: the whole pipeline
running end to end on fakes. After that, each step replaces one fake with a real
backend. The chains 06→07, 08→09, 10→11, 12→13, and the single steps 14 and 15 are
independent of each other and can run in any order, or in parallel in separate worktrees.

Step 01a was added after step 01 was built, and is numbered that way so the other step
numbers, which the architecture and step plans refer to, stay stable. It blocks nothing,
but run it before step 02 so every later step lands on a branch with CI. Later steps
that introduce opt-in tests (07, 08, 10) or the container (16) extend CI themselves.

## The build loop

Each step runs three agents with separate contexts. `/step NN` runs this for one step.

1. **Plan** (`step-planner`, Opus). Reads `CLAUDE.md`, `docs/ARCHITECTURE.md`, the step
   brief below, and the current code. Researches anything the brief marks as unverified
   against live documentation or live endpoints. Writes `docs/steps/NN-<slug>.md`: files
   to create or change, public signatures, each acceptance criterion mapped to the tests
   that prove it, edge cases, and any deviation from the brief or the architecture with
   its reason. If a contract changes, the planner edits `docs/ARCHITECTURE.md` too. It
   writes no source code.
2. **Implement** (`step-implementer`, Sonnet). Follows the step plan, writes code and
   tests, and runs `make check` until it passes. It does not commit. If the plan turns
   out to be wrong or impossible, it stops and reports instead of improvising.
3. **Verify** (`step-verifier`, Sonnet). Gets the step brief, the step plan, and the
   working tree, but not the implementer's summary. Runs `make check` itself, checks
   every acceptance criterion with evidence, reads the tests for ones that cannot fail,
   runs the live smoke where one applies, and looks for scope creep and loosened lint,
   type, or test settings. Ends with `VERDICT: PASS` or `VERDICT: FAIL` and numbered
   findings. It changes no tracked files.
4. **On FAIL**, the findings go back to the implementer, then to a fresh verifier. After
   two failed rounds, stop and bring the findings to the user; the plan is probably
   wrong and needs replanning.
5. **On PASS**, the orchestrator updates the status table and commits the step as one
   commit on the `impl` branch (`step NN: <title>`), pushes it, and waits for CI. On
   green it moves on to the next `todo` step whose dependencies are done. A red CI run,
   a product decision from the planner, or two failed verify rounds stops the loop.

The orchestrator relays the verifier's non-blocking notes and anything unverifiable in
the sandbox (GPU, Docker, live credentials) to the user after each step.

## Conventions for every step

- `make check` passes, with no loosening of lint, type, or test configuration.
- Every acceptance criterion has at least one test that would fail if the behaviour
  were removed.
- Default tests use no network, GPU, or credentials. Live checks sit behind a marker.
- New backends are registered in `pipeline/factory.py` and selected by config. An
  unknown or not-yet-built backend name is a clear configuration error at startup.
- New settings are added to `Settings` and `.env.example` together.
- Stay inside the step. Work that belongs to a later step is left for it.

---

## Step 01: Scaffold, tooling, config

**Goal.** A clean clone can `uv sync && make check` and get green.

**Build.**
- `pyproject.toml` with a src layout, the `earmark` console script, runtime dependencies
  (fastapi, uvicorn, pydantic, pydantic-settings, httpx2, typer), a dev group (pytest,
  pytest-socket, ruff, mypy), and empty `transcribe` and `index` extras to be filled later.
- `Makefile` with `check`, `test`, `lint`, `fmt`, `typecheck`.
- `earmark.config.Settings` with every variable in the architecture's configuration
  table, secrets as `SecretStr`.
- Logging setup, `.env.example`, extended `.gitignore`.
- CLI skeleton: `earmark --version` and `earmark config` (effective config, secrets redacted).

**Acceptance.**
- From a clean clone, `uv sync && make check` passes.
- `uv run earmark --version` prints the version.
- `uv run earmark config` never prints a secret value, proven by a test that sets a
  token and searches the output for it.
- A test shows that opening a socket inside the default suite raises.
- The markers `network`, `slow`, `llm`, and `gpu` are registered and deselected by default.
- mypy runs in strict mode over `src` and `tests`.
- Every `Settings` field appears in `.env.example`, enforced by a test.

**Research.** Confirm which Python version to pin given wheel availability for the later
heavy dependencies (architecture risk 3). Prefer 3.13; fall back to 3.12.

## Step 01a: CI: the gate on every push

**Goal.** Every push and pull request runs `make check` on the architecture the service
deploys to, so the gate the build loop uses locally is also enforced on GitHub.

**Build.**
- `.github/workflows/ci.yml`: runs on pushes to `main` and `impl` and on pull requests.
  One job on an arm64 Linux runner: check out, install uv with caching,
  `uv sync --locked`, `make check`.
- `.github/dependabot.yml`: weekly updates for the `uv` and `github-actions` ecosystems.

**Acceptance.**
- The workflow's install and test commands are exactly `uv sync --locked` and
  `make check`, enforced by a test that reads the workflow file, so CI and the local
  gate cannot drift apart.
- The job runs on an arm64 runner, and the Python version comes from `.python-version`,
  not from the workflow.
- The workflow declares `permissions: contents: read`, references no secrets, and uses
  `pull_request`, never `pull_request_target`.
- Every third-party action is pinned to a full commit SHA, with its version in a comment.
- A newer push to the same branch or pull request cancels the run in progress, and the
  job has a timeout.
- The workflow file passes a workflow linter or schema check, run inside `make check` or
  by a test.
- `docs/ARCHITECTURE.md`'s testing section says what CI runs and what it does not.

**Research.** Current release and commit SHA of `actions/checkout` and
`astral-sh/setup-uv`; the current arm64 runner label and whether it is available to
public repositories at no cost; whether `setup-uv` picks up `.python-version` on its
own; how to lint a workflow in this sandbox (for example a PyPI-packaged `actionlint`).

**Cannot be verified in the sandbox.** GitHub Actions does not run here. The verifier
checks the files statically and lists the live run as unverified. The real test is the
first push of `impl`, which the user does; if that run fails, fixing it is a follow-up
to this step.

## Step 02: Core contracts and fakes

**Goal.** The shared vocabulary every later step builds against.

**Build.** `models.py`, `errors.py`, `artifacts.py`, `pipeline/stages.py`, `fakes.py`, as
described in the architecture.

**Acceptance.**
- Every model round-trips through JSON unchanged.
- `episode_key` is deterministic, checked against a golden value in a test.
- `Transcript.to_text()` renders `[HH:MM:SS] text` lines, including for episodes over
  ten hours and for empty segments.
- `ArtifactStore` writes atomically (a failed write leaves no partial file at the final
  path) and refuses keys that are not plain hex.
- Each fake satisfies its Protocol under mypy, proven by typed assignments in a test module.
- Fakes are deterministic and count their calls, so tests can assert that a stage was skipped.
- `prompt_hash` changes when the prompt, model, or schema version changes, and is stable otherwise.

## Step 03: Job store

**Goal.** A durable queue in SQLite that survives crashes and concurrent workers.

**Build.** `db.py` (connection, WAL, migrations by `PRAGMA user_version`) and `jobs.py`
with `enqueue`, `claim_next`, `heartbeat`, `set_stage`, `complete`, `fail`, `skip`,
`add_warning`, `requeue_stale`, `get`, `list_recent`. The clock is injected.

**Acceptance.**
- With several threads and several processes claiming at once, each job is claimed
  exactly once.
- A transient failure requeues with increasing `run_after` and becomes `failed` at
  `JOB_MAX_ATTEMPTS`. A permanent failure is `failed` immediately.
- A `running` job whose heartbeat is older than the lease is requeued; one with a fresh
  heartbeat is not.
- Enqueueing the same `(url, prompt)` while the first is `queued` or `running` returns
  the same id. After the first reaches a terminal state, a new job is created.
- Reopening an existing database runs no migration twice and loses no rows.
- Jobs come out oldest first, and a job with a future `run_after` is not claimed.

## Step 04: Ingest API

**Goal.** The endpoint the Shortcut calls.

**Build.** `api/` with an app factory, bearer auth, `POST /ingest`, `GET /jobs/{id}`,
`GET /jobs`, `GET /healthz`; `resolve/apple.py` with `parse_apple_url(url) -> EpisodeRef`;
`earmark serve`.

**Acceptance.**
- A missing or wrong token returns 401 with `WWW-Authenticate`. The comparison is
  constant-time.
- A valid request returns 202 with a `job_id`, and that job is `queued` in the store.
- The handler performs no outbound I/O, shown by the suite's socket block.
- A non-Apple host, a show link without `?i=`, and a malformed URL each return 422 with
  a short human-readable message.
- `parse_apple_url` handles URLs with and without a slug, with a country code, with
  extra query parameters, and the legacy `itunes.apple.com` host.
- A blank or whitespace-only prompt is stored as null. Over-long prompts and oversized
  bodies are rejected.
- `/healthz` returns 200 without auth. Interactive docs are off by default.
- `earmark serve` refuses to start with an empty token and says why.

## Step 05: Pipeline runner and worker

**Goal.** The walking skeleton. The whole flow runs end to end on fakes.

**Build.** `pipeline/runner.py`, `pipeline/factory.py`, `pipeline/worker.py`;
`earmark worker [--once]`, `earmark submit <url> [--prompt]`, `earmark jobs`.

**Acceptance.**
- End-to-end test on fakes: `POST /ingest`, then `worker.run_once()`, leaves the job
  `done` with `episode.json`, `transcript.json`, `transcript.txt`, and an analysis file
  on disk, and the store called with the expected inputs.
- A second job for the same episode and prompt calls neither the transcriber nor the
  analyzer. The same episode with a new prompt calls only the analyzer.
- `SkipEpisode` ends the job as `skipped` with its reason and no retry.
  `TransientError` requeues. `PermanentError` fails. An unexpected exception is treated
  as transient with its traceback recorded.
- Indexer and notifier failures leave the job `done` with a warning. The notifier runs
  for `done`, `failed`, and `skipped`.
- The worker heartbeats during a long stage, and on SIGTERM it either finishes the
  current job or releases it back to `queued`.
- An unknown backend name fails at startup with a message naming the setting.
- Live smoke, run by the verifier: with every backend `fake`, start `earmark serve`,
  `curl` an ingest, run `earmark worker --once`, and see the job `done` via `GET /jobs/{id}`.

## Step 06: Guarded fetch and audio download

**Goal.** One safe way to fetch third-party URLs, and the audio stage built on it.

**Build.** `fetch.py` (guarded GET for small documents, streaming download for audio)
and the `http` `AudioFetcher` backend.

**Acceptance.**
- Non-http(s) schemes are refused.
- A host resolving to a loopback, private, link-local, or metadata address is refused,
  including when reached through a redirect. DNS resolution is injectable for tests.
  `ALLOW_PRIVATE_FETCH` lifts this.
- Redirects are followed up to a cap that tolerates real tracker chains (at least 10).
- Downloads stream to a `.part` file and are renamed on completion. An interrupted
  download leaves nothing at the final path.
- The size cap is enforced against `Content-Length` and against bytes actually read.
- Timeouts, 5xx, 408, and 429 raise `TransientError`. Other 4xx raise `PermanentError`.
- If the audio file already exists, no request is made.
- Requests send a generic client `User-Agent` with no personal details.
- The file extension is taken from the URL path or `Content-Type`.

**Research.** Decide whether to pin the resolved address for the connection to close the
DNS-rebinding gap, or to document it as a known limitation.

## Step 07: Resolver: Apple → iTunes → RSS

**Goal.** Turn a shared Apple Podcasts URL into an `Episode` with a downloadable enclosure.

**Build.** `resolve/itunes.py`, `resolve/rss.py`, `resolve/resolver.py`, registered as
the `apple` resolver; `earmark resolve <url>`; recorded fixtures.

**Acceptance.**
- With recorded fixtures, an episode present in the lookup result resolves to an
  `Episode` with guid, title, show title, publish date, duration, and audio URL.
- The audio URL comes from the RSS enclosure, with the lookup's `episodeUrl` as the
  fallback when the feed no longer lists the item.
- Feed matching tries GUID, then normalized title, then publish date within a day, with
  a test for each.
- A show with no `feedUrl`, or a matched item with no enclosure, raises `SkipEpisode`
  with a reason naming subscriber-only or exclusive content.
- An episode outside the lookup window follows the fallback the planner chooses after
  live research, or raises `PermanentError` with a clear message.
- 5xx and timeouts raise `TransientError`. An unknown show raises `PermanentError`.
- The URL's country code is passed to the lookup.
- Malformed XML is handled, and the parser is safe against entity attacks.
- The feed is fetched through `fetch.py`.
- An opt-in `network` test resolves a real, recent episode.
- A scheduled (weekly) and manually triggerable workflow runs `pytest -m network`. It is
  not a required check, since its failures mean an outside service changed.

**Research.** Architecture risk 2. Probe the live API for the maximum `limit`, whether
`lookup?id=<episode id>` works directly, and what Apple URLs the share sheet produces
today.

## Step 08: Transcription: faster-whisper

**Goal.** Local transcription with timestamps, cached per episode.

**Build.** `transcribe/faster_whisper.py` behind the `transcribe` extra;
`earmark transcribe <audio-file>`.

**Acceptance.**
- `import earmark` and the default suite work without the extra installed. Selecting
  the backend without it gives an error naming the extra.
- The model loads lazily, once per worker process.
- Model, device, compute type, and language come from settings.
- Segments map to `Transcript` with monotonic timestamps. `transcript.json` and
  `transcript.txt` are written atomically.
- An existing transcript is returned without loading the model.
- Progress is logged during long transcriptions so the worker's heartbeat stays fresh.
- Audio is deleted after success unless `KEEP_AUDIO` is set.
- Unit tests inject a fake model. An opt-in `slow` test transcribes a short clip with
  the `tiny` model on CPU and gets non-empty text.
- The scheduled workflow from step 07 (created here if step 07 has not run) also runs
  `pytest -m slow` with the `transcribe` extra installed and the model download cached.

**Research.** Architecture risk 1: check ctranslate2 wheel availability for aarch64 and
the pinned Python, and whether CUDA works on the DGX Spark. Record the finding in
`docs/steps/08-*.md` even if the answer is "use step 09 there". Choose a short test clip
with a clear licence, or fetch one inside the `slow` test.

## Step 09: Transcription: remote ASR backend

**Goal.** Let the worker use a GPU ASR server elsewhere on the homelab.

**Build.** `transcribe/remote.py` for an OpenAI-compatible `/v1/audio/transcriptions`
endpoint; `docs/asr.md` on running a compatible server.

**Acceptance.**
- Against a mock server, audio is uploaded as streamed multipart, and a response with
  segments maps to a `Transcript` with timestamps.
- A response with text but no segments yields a single-segment transcript and a job warning.
- Audio larger than `ASR_MAX_UPLOAD_MB` raises `PermanentError` naming the setting.
- The API key header is sent only when configured. The timeout suits hour-long audio.
- Connection errors and 5xx are transient. 4xx is permanent.
- Caching and file outputs match step 08.

**Research.** Which self-hosted servers currently expose this endpoint with segment
timestamps, including options for Parakeet on NVIDIA hardware.

## Step 10: Analysis I: schema, prompts, Claude, one-shot

**Goal.** A transcript and a prompt become a validated `Analysis`.

**Build.** `analyze/schema.py`, `prompts.py`, `render.py`, `analyzer.py`, `llm/base.py`
(the `LLMClient` protocol), `llm/anthropic.py`; `earmark analyze <episode_key> [--prompt]`.

**Acceptance.**
- The standing system prompt is a constant with nothing interpolated into it.
- The request carries episode metadata and the transcript with `[HH:MM:SS]` markers.
  The user's prompt sits in its own delimited section. A missing prompt uses the default,
  which covers summary, key claims, people, papers, companies and tools, topics, open
  questions, and research leads with timestamps.
- Output is validated against the schema. Timestamps beyond the episode's duration are
  dropped with a warning.
- The result is cached at `analyses/<prompt_hash>.json`, and a cache hit makes no LLM call.
- `render.py` produces the Markdown body for an analysis, deterministically.
- A refusal raises `PermanentError` with its category. Hitting the output cap retries
  once with a larger cap. Rate limits, 5xx, and connection errors are transient. 400,
  401, and 404 are permanent.
- A transcript too large for one request raises a distinct `NeedsChunking` error and is
  never truncated.
- Tests cover the analyzer with a fake `LLMClient` and the Anthropic client's request
  construction with a stubbed SDK client. An opt-in `llm` test runs a short fixture
  transcript against the real model.
- A workflow that runs `pytest -m llm` exists and is triggered only by hand
  (`workflow_dispatch`). It reads the API key from a GitHub environment secret and can
  never run for a pull request.

**Research.** Load the `claude-api` skill and read its Python README before planning.
Use the official `anthropic` SDK, `claude-opus-5-5` unless configured otherwise, adaptive
thinking with effort set explicitly, structured output, streaming for long inputs, and
the refusal handling the skill describes. Take every request shape from the skill.

## Step 11: Analysis II: local LLM backend, map-reduce

**Goal.** Local-only analysis, and episodes longer than the model's context.

**Build.** `llm/openai_compat.py`, `analyze/chunking.py`, and strategy selection in the
analyzer: one request if the transcript fits `LLM_CONTEXT_TOKENS`, otherwise map-reduce.

**Acceptance.**
- Chunks break only at segment boundaries, cover every segment, and keep absolute timestamps.
- With a fake LLM and a small context budget, a three-hour synthetic transcript makes
  several map calls and one reduce call, and the result validates.
- Entities repeated across chunks are merged in the reduce step.
- Invalid JSON from the local model gets one repair attempt, then `PermanentError`.
- The one-shot path from step 10 behaves as before.
- The local client is tested against a mock HTTP server, covering both schema-constrained
  responses and plain JSON mode.

## Step 12: Vault writer

**Goal.** The note the user actually reads.

**Build.** `vault/notes.py`, `vault/sanitize.py`, registered as the `vault` store.

**Acceptance.**
- Notes land at the paths in the architecture. Filenames are sanitized, length-capped,
  keep Unicode, and collisions get a short key suffix.
- Frontmatter parses as YAML and carries the documented fields, including for titles
  containing colons, quotes, `---`, and newlines.
- The body has one section per analysis, newest first, each showing its prompt, with
  timestamps as `[HH:MM:SS]`.
- The transcript is a separate note, linked from the episode note.
- Text the user adds outside the managed markers survives regeneration.
- Storing the same inputs twice yields byte-identical files.
- A hostile title such as `../../x` cannot produce a path outside the vault subdir.
- Writes are atomic, and the note path is recorded in the job result.

## Step 13: Entity registry and linking

**Goal.** Recurring people and topics accumulate across episodes.

**Build.** `vault/entities.py`, the `entities`, `aliases`, and `mentions` tables, entity
notes, wikilinks in episode notes; `earmark entities rebuild`.

**Acceptance.**
- Two episodes naming the same person with different casing or spacing produce one
  entity note listing both episodes with date, context, and timestamp.
- Re-storing an episode does not duplicate its mentions.
- `aliases.yaml` merges are honoured.
- Episode notes link each entity, and every link resolves to an existing file.
- User text outside the managed markers in an entity note survives regeneration.
- `earmark entities rebuild` reconstructs the registry from `analyses/*.json` and
  yields the same notes.
- Entity names are sanitized like titles.

## Step 14: Vector index and search

**Goal.** Semantic search across everything shared.

**Build.** `index/chunks.py`, `index/embed.py`, `index/lancedb_index.py` behind the
`index` extra; `earmark search`, `earmark reindex`, `GET /search`.

**Acceptance.**
- Transcript chunks follow segment boundaries and carry start and end times. Summary,
  claims, and leads are indexed as their own rows with a `kind`.
- Reindexing an episode replaces its rows without duplicates.
- Search returns ranked hits with episode, timestamp, snippet, and note path, from both
  the CLI and the authenticated endpoint.
- Tests run a real LanceDB in a temp directory with a deterministic fake embedder.
- A table built with a different embedding model or dimension is detected, with an
  error pointing to `earmark reindex`.
- `earmark reindex` rebuilds the index from artifacts.
- The default suite passes without the extra installed.

**Research.** Architecture risk 3 for lancedb and the embedding library. If LanceDB is
unusable on this platform, choose another store from the original sketch and record why.

## Step 15: Notifications and doctor

**Goal.** Know when a share is done, and diagnose a broken setup quickly.

**Build.** `notify/ntfy.py`; `earmark doctor [--online]`.

**Acceptance.**
- Done, failed, and skipped jobs each send a distinct title and message. Failures
  include the reason.
- With `OBSIDIAN_VAULT_NAME` set, the notification carries an `obsidian://` link to the note.
- The ntfy token is sent only when configured. Notification errors are logged and never raised.
- `doctor` checks the token, data directory and vault writability, the database, that
  the selected backends' extras import, and credentials. `--online` adds reachability
  checks. It exits non-zero on any failure and redacts secrets.

## Step 16: Deployment and Shortcut docs

**Goal.** Someone can deploy this on the homelab and build the Shortcut from the docs.

**Build.** `Dockerfile`, `compose.yaml` (API and worker, shared data volume, vault bind
mount, GPU profile for the worker), systemd unit examples, `docs/deploy.md` (Tailscale
first, Cloudflare Tunnel as the alternative), `docs/shortcut.md`, and the `README.md`.

**Acceptance.**
- The README quickstart runs verbatim in the sandbox with fake backends. The verifier
  executes it.
- The example request body in `docs/shortcut.md` validates against `IngestRequest`, by a
  test that extracts it from the doc.
- `docs/shortcut.md` lists each Shortcut action in order: accept URLs from the share
  sheet, ask for an optional prompt, POST JSON with the bearer header, show the response.
- The README's configuration reference covers every `Settings` field, enforced by a test.
- CI builds the container image on an arm64 runner without pushing it. The sandbox has
  no Docker, so the verifier reviews the container files statically, and
  `docs/deploy.md` says the image is build-tested in CI but not run-tested, and that
  the GPU profile is untested.

## Step 17: Extension: re-run a prompt

**Goal.** Ask a new question of an episode already stored.

**Build.** A `reanalyze` job kind that starts at the analyze stage;
`POST /episodes/{key}/analyze`, `GET /episodes`; `earmark reanalyze`.

**Acceptance.**
- A reanalyze job does not call the resolver, fetcher, or transcriber.
- The note gains a second analysis section, and entities and index are updated.
- An unknown key returns 404. A key with no transcript returns 409.
- `GET /episodes` lists key, show, title, date, and the prompts already run.

## Step 18: Extension: weekly digest

**Goal.** One note a week pulling together research leads across everything shared.

**Build.** `earmark digest [--since 7d | --week 2026-W47]`, writing
`Digests/<ISO-year>-W<week>.md`; scheduling notes in `docs/deploy.md`.

**Acceptance.**
- The window is selected by `shared_at` in the configured timezone, with boundary tests.
- With a fake LLM, the digest groups leads into themes and links each to its episode
  note and timestamp. Every link resolves.
- An empty window makes no LLM call and writes no note.
- Running twice for the same week yields the same file, and user text outside the
  managed markers survives.

## Step 19: Fix: library errors are not bad audio

**Goal.** A broken or incompatible dependency must not be mistaken for unusable audio.

**Why.** `transcribe/faster_whisper.py` wraps any exception raised while decoding in
`UnusableAudioError`, which fails the job permanently and deletes its audio. With
PyAV 19.0.2 and faster-whisper 1.2.1, every file fails with
`could not decode <file>: TypeError` (reproduced with the real `tiny` model on
2026-11-20, when Dependabot proposed the bump). If that upgrade had landed, every
episode would have failed permanently and lost its download.

**Acceptance.**
- Only genuine decode failures count as unusable audio: PyAV's decode and FFmpeg
  errors for bad input, and a file that decodes to no samples. They stay permanent and
  delete the audio unless `KEEP_AUDIO` is set.
- Any other exception from the decoder or the model is not a permanent audio error. It
  takes the worker's normal unexpected-exception path (transient, with a traceback), and
  the audio file is kept. A test shows the PyAV-19-style `TypeError`, raised from the
  decoder, keeps the audio and requeues the job.
- The planner audits the other stages for the same kind of broad catch, where an
  exception from the code or a library becomes a permanent, data-destroying outcome.
  Each one found is fixed in this step or listed with its reason.
- `earmark doctor` warns when the installed `av` and `faster-whisper` versions are a
  known-incompatible pair, without loading a model.

## Step 20: Fix: dry-run findings (third-party URL logging, noisy output)

**Goal.** Fix what the first end-to-end dry run found. That run, on 2026-11-21, used a
real Apple URL, the real resolver and download, faster-whisper `tiny` on CPU, the fake
analyzer, and the vault store.

**Findings.**
1. `huggingface_hub` makes its requests with plain `httpx`, and the `httpx` logger
   prints every request URL at INFO, query strings included. For example:
   `INFO httpx: HTTP Request: GET https://huggingface.co/api/resolve-cache/...?...&etag=...`.
   Step 07 quieted only `httpx2`, `httpcore2` and `anthropic`, so the architecture's
   "URL paths and queries are not logged" rule is broken by a third-party logger.
2. The Hugging Face "You are sending unauthenticated requests to the HF Hub" warning
   prints twice during a model download: once on stderr and once as a log record.
3. Every `earmark digest --since …` run ends with "; the window is not over yet",
   because a `--since` window always ends tomorrow at midnight. The note is only
   useful for an in-progress `--week`.

**Acceptance.**
- No third-party logger records a URL path or query at INFO or below. The planner
  audits every library earmark or its extras can load, and quiets or filters each one
  that does: at least `httpx`, `huggingface_hub`, and any used by faster-whisper,
  fastembed (which uses loguru), lancedb, and the anthropic SDK. A test drives a
  representative request through each library that can run offline, with sockets
  blocked, and asserts that no URL path or query reaches the log output. Earmark's own
  host-only messages remain.
- A model download shows the Hugging Face authentication hint at most once, or not at
  all. Earmark never asks for or reads an HF token unless the operator sets one.
- `--since` output no longer says the window is not over. `--week` still says it for
  an in-progress week.
- The opt-in `slow` and `index` tests still pass where they can run.

## Step 21: Hugging Face telemetry off by default

**Goal.** Earmark's own deployments send no Hugging Face telemetry. This is the
operator's decision of 2026-11-21.

**Why.** Step 20 found that `hf_xet` sends a download summary to the Hub
(`telemetry accepted … xet_download_summary`) and writes its own log files under
`$HF_HOME/xet/logs/`. `huggingface_hub` has telemetry of its own. Step 20 documented the
settings but left them unset.

**Acceptance.**
- Every shipped way of running earmark sets `HF_HUB_DISABLE_TELEMETRY=1`: the
  container image, both compose services, and every systemd unit, including the digest
  service. An operator can still override it.
- With the setting applied, a real model download in this sandbox, using the
  `transcribe` extra in a scratch venv, shows whether `hf_xet` still sends its summary.
  The planner records the result. If `HF_HUB_DISABLE_TELEMETRY` alone does not stop it,
  the plan adds whatever setting does, such as `DO_NOT_TRACK=1`, or documents that
  nothing does.
- The planner decides whether `HF_XET_LOG_DEST` should also be set by default, and
  records why either way.
- `docs/deploy.md` and `docs/ARCHITECTURE.md` say telemetry is off by default and how
  to turn it back on. A test pins the setting in each deploy file.

---

## Re-scope: a transcription and delivery service

**What changes.** earmark stops analysing and storing knowledge. It becomes a
transcription service on the DGX Spark, and the operator's PKA instances do the analysis
and filing, each with its own context. earmark's job is:

1. Accept a request carrying one of: an audio file, a direct audio URL, or an Apple
   Podcasts episode link. The request also carries a destination email address, free-form
   instructions for the recipient ("analyse this for …", "file this under …"), and
   optionally a title.
2. Transcribe the audio on the Spark's GPU.
3. Email two Markdown attachments to that address. One is the transcript note, which is
   data. The other holds the requester's instructions. The body carries only text earmark
   generates, and the subject carries only the sanitised, capped title.
4. Send an ntfy push saying the transcript was sent, or why the job failed.

*Partly reversed on 2026-11-28 (step 37), by the operator:* summaries return under `/v1` only (`POST /v1/summaries`), made by a local model server on the Spark or its private network. There is still no cloud model, and analysis of shared episodes, the vault, entities and search stay removed.

**Decisions (the operator's, 2026-11-23).**

- **Not part of AMAP.** earmark is not enrolled in the AMAP fleet. It sends ordinary
  email. Each PKA instance already has an address, and its runtime treats an attachment
  as readable only from an allowlisted sender that passes DMARC. So setup includes a
  sending mailbox on a domain the operator owns. The repo uses `earmark@example.org` as
  its placeholder and never defaults the sender.
- **Recipients: an allowlist, with `all` as the open setting.** `EARMARK_ALLOWED_RECIPIENTS`
  is a comma-separated list of exact addresses, or the literal `all`. Setting `all` is
  the operator's written record of an accepted risk: anyone holding the API token can
  then mail anyone from the operator's domain, and can instruct both PKAs. When the
  setting is unset, every request is refused. The caller chooses personal or work, since
  the Shortcut fills in `to`; earmark never defaults it.
- **Delivery is at-least-once.** A crash after the SMTP server accepts the message, but
  before earmark records it as sent, cannot be told apart from a failure. In that case
  earmark resends with the same `Message-ID` and the same `job_id`. The PKA treats the
  same `guid` plus the same `job_id` as a duplicate, and ignores it.
- **Re-shares resend the whole transcript.** Email is stateless, and 300 KB is small. A
  re-share is a new job, so it gets a new `job_id` and the same `guid`. The PKA keeps one
  note and runs the new instructions against it. earmark stays send-only and reads no
  mail.
- **Direct URLs are identified by content.** A URL is downloaded again on every request
  and hashed. Transcription, the expensive part, is cached by that hash. Uploads work the
  same way. Podcasts keep their episode identity and their audio cache.
- **Old databases are refused.** No v0.1.0 deployment exists (the operator is at
  runbook phase 0). A database created by `v0.1.0-full-pipeline` makes startup fail with
  a clear message saying to move it aside. It is not migrated.
- **No "analysis done" relay for now.** ntfy stays for "sent" and "failed".
- **No PKA-side skill is needed from earmark.** PKA is gaining inbound email.
  *Superseded on 2026-11-24:* the receiving skill is part of this repo (step 30). See
  "System scope" below.
- **The attachment size cap is configurable.**
- **Removed code is deleted.** It stays recoverable from the `v0.1.0-full-pipeline` tag.

**The mail contract (pka-skills, `contract: 1`, 2026-11-23).** Status: **DRAFT**. It
becomes final once the operator approves the PKA's receiving procedure. A revision would
come with a contract version bump. Step 25 builds to this text. The text is in
`contract/mail-v1.md`, moved there unchanged in step 29. Step 32 added `contract: 2`
(`contract/mail-v2.md`) for YouTube, and the service sends it for all mail. The v1 text and
samples stay frozen.

**Inputs from the other agents (2026-11-23).**

- amap-spec: mail to an agent's bound address arrives on the mail lane. earmark learns
  nothing beyond the SMTP reply: there is no receipt and no dedupe. Attachment caps are
  set per deployment.
- earshot: its offload is not an API. Its build recipe for CTranslate2 with CUDA on the
  GB10 is in `docs/decisions/2026-11-23-gpu-build-recipe.md`, with what was measured and
  what was not.

## Step 22: Re-scope I: remove analysis, vault, entities, search, re-run, digest

**Goal.** Only the code the transcription service needs remains, and it still runs end
to end on fakes. This step covers code, tests, dependencies, CI and deploy files. Prose
docs are steps 23 and 27.

**Build.** Delete each of these, along with its tests, settings, `.env.example` lines,
CI workflows and dependencies:

- **Analysis:** the `analyze/` package and both LLM clients (Anthropic and
  OpenAI-compatible), the `anthropic` dependency, `llm.yml`, and `docs/llm.md`.
- **Vault:** the vault writer, entities and aliases.
- **Index:** the index and search (the `index` extra, LanceDB, fastembed, `index.yml`,
  and `GET /search`).
- **Re-run and digest:**
  - re-run a prompt: `POST /episodes/{key}/analyze`, the `reanalyze` job kind, and
    `earmark reanalyze`;
  - the digest: `earmark digest`, its systemd service and timer.
- **Commands:** `earmark analyze`, `earmark entities rebuild`, `earmark search` and
  `earmark reindex`.
- **Doctor:** the vault, Obsidian, LLM and index checks.
- **Factory and fakes:** the registries and fakes for the removed stages.

Couplings to handle, not break:

- **Move `vault/sanitize.py` and the frontmatter emitter** (`yaml_quote`,
  `emit_frontmatter`, `file_component` and what they need) to a kept module, with their
  tests. ntfy imports them today, and step 25 needs them for the note.
- **PyYAML moves to the dev dependency group.** `tests/test_ci.py` and
  `tests/test_deploy.py` parse YAML with it.
- **Deploy files.**
  - compose: drop `VAULT_PATH` and the vault mount, and build with `EXTRAS: transcribe`.
  - Dockerfile: drop `/vault`, `EARMARK_VAULT_DIR`, and the `index` default in `EXTRAS`.
  - systemd: delete the digest service and timer.
  - `container.yml`: stop importing `fastembed` and `lancedb`.
  - `network.yml`: stop installing `--extra index`.
  - Update `tests/test_deploy.py` and `tests/test_ci.py` to match.
- **Test markers.** Removing the `llm` and `index` pytest markers, and the Anthropic
  isolation in `tests/conftest.py`, is authorised. It removes configuration for code
  that no longer exists; it does not loosen it. Socket blocking and every other marker
  stay.
- **The interim push.** Until step 25, a finished job pushes "Transcribed: `<title>`"
  with the duration. The push carries no URL, prompt or path.
- **Old databases.** Startup of `serve`, `worker` and every command that opens the
  database refuses a database created by `v0.1.0-full-pipeline` with a clear message
  that names the file and says to move it aside. Detect it by schema version or table
  shape. Take the v0.1.0 DDL from `git show v0.1.0-full-pipeline:src/earmark/db.py` for
  the test fixture.
- **Docs in this step.** Change only the docs whose tests force it. For example, the
  README settings table must still cover every `Settings` field. Delete `docs/llm.md`.
  The README, `docs/deploy.md`, `docs/shortcut.md` and the runbook otherwise wait for
  step 27, and `docs/ARCHITECTURE.md` and `CLAUDE.md` for step 23. Until then they may
  describe removed behaviour. The verifier must not fail this step for that.

Keep:

- the API and its auth;
- the job store and worker;
- the resolver and guarded fetch;
- local and remote transcription, and the transcript cache;
- ntfy;
- doctor;
- the CI gate and the network/slow workflow;
- all the safety properties already built: URL scrubbing in logs, secret redaction, the
  private-address guard, and library errors not counting as bad audio.

Until step 25, the pipeline ends after transcription and notifies.

**Acceptance.**

- `make check` and `GITHUB_ACTIONS=true make check` pass.
- No source, test, workflow, deploy file or `.env.example` line refers to a removed
  module, setting, route, command, marker or dependency. The planner lists the grep that
  proves it, excluding `docs/` and `CLAUDE.md`.
- `uv.lock` no longer contains `anthropic`, `lancedb` or `fastembed`. PyYAML is a
  dev-only dependency.
- A job runs resolve, fetch, transcribe and notify on fakes. It ends `done` with the
  transcript cached, and the push carries no URL.
- A fixture database built from the v0.1.0 DDL, holding a done ingest job, a done
  reanalyze job and a queued reanalyze job, is refused by `serve`, `worker` and
  `earmark jobs`. The message names the path. A fresh database works.
- `GET /episodes` is either kept, as a list of transcribed episodes, or removed. The
  planner decides and records why.

## Step 23: Re-scope II: architecture and CLAUDE.md

**Goal.** The design documents describe the transcription service as built after step 22,
and record the contracts that steps 24–26 build against.

**Build.**

- Rewrite `docs/ARCHITECTURE.md` for the service as it is now. Add a section,
  "Planned (steps 24–26)", that records the decisions and the mail contract from
  "Re-scope" above. It covers:
  - the request model;
  - source identity and caching;
  - the at-least-once delivery state machine;
  - the mail format;
  - the allowlist;
  - the leak rules listed in step 24.
- Rewrite the security section for client-supplied URLs and uploads. The guarded fetch is
  the only path to a direct URL. The resolver accepts only Apple Podcasts episode links.
  Recipients and instructions are data that must not leak.
- Update `CLAUDE.md`:
  - the opening description;
  - "Shape of the code";
  - the stage list;
  - "Rules that are easy to get wrong". This means removing the vault and Claude-SDK
    rules, and adding rules for the mail contract, untrusted text in mail, and the
    allowlist.
- Change no code.

**Acceptance.**

- Neither file describes removed behaviour as current. The planner lists the grep.
- Each decision in "Re-scope" above appears in `docs/ARCHITECTURE.md`.
- `make check` passes, since the doc tests still apply.

## Step 24: Transcription requests: audio upload or URL, destination, instructions

**Goal.** One API call asks for a transcription and says where it goes.

**Build.**

- **The route.** `POST /transcriptions` replaces `POST /ingest`. It accepts either:
  - JSON `{url, to, instructions?, title?}`;
  - a multipart form with an audio file plus the same `to`, `instructions` and `title`
    fields. This adds the `python-multipart` dependency.
- **`url`.** An Apple Podcasts episode link goes through the resolver. A direct
  http(s) audio URL goes through the guarded fetch. Nothing else reaches the resolver.
- **`to`.** One email address, required, checked against `EARMARK_ALLOWED_RECIPIENTS`.
  - The setting is a comma-separated list of exact addresses, or `all`.
  - Matching is case-insensitive on the domain, and exact on the local part.
  - Unset or empty means every request is refused.
  - With `all`, startup logs a warning and doctor reports it.
- **`instructions`.** Optional free text with a length cap.
- **`title`.** Optional, with a cap. It names uploads and direct URLs, and is ignored
  for podcasts.
- **Uploads.**
  - Stream to a staging directory on the data volume (`data/uploads/`), never the system
    temp dir, under `EARMARK_MAX_UPLOAD_MB`.
  - The route overrides the 64 KiB JSON body cap only for multipart.
  - The byte limit is injectable, so tests stay small.
  - Nothing is held in memory.
  - The fields may arrive after the file part. A request that fails validation after
    staging deletes its staged file.
- **The audio check at the API** is the declared content type or extension only.
  Decoding is the real test: undecodable audio ends the job as a permanent failure, with
  a clear reason.
- **Identity.**
  - Podcasts keep their episode identity and their audio cache.
  - Uploads and direct URLs are keyed by the sha256 of their bytes, reusing `file_key`
    from the transcriber. A direct URL is downloaded again on each request.
  - Generalise `Source` and `Episode`: new `Source` values `upload` and `url`, with a
    synthetic show id and the `sha256:` guid. `Transcriber`, `AudioFetcher` and
    `Notifier` keep working on an `Episode`.
- **The transcript cache key** includes the ASR backend, model and options, so a `tiny`
  dry-run transcript is never reused for `large-v3`.
- **Retention.** Audio from uploads and direct URLs is deleted when its job reaches a
  terminal state, `done` or `failed`. The transcript cache stays. Staging files left by a
  crash are swept at startup. Podcast audio keeps today's behaviour.
- **De-duplication.** The same source, `to` and `instructions` returns the existing
  job while it is active, and for `EARMARK_DEDUPE_WINDOW_S` after it finishes (default
  600), so a double tap sends one email. Any change to `to` or `instructions` makes a new
  job that reuses the cached transcript.
- **The job** stores the source, `to`, `instructions` and `title`.
- **API view model.** `GET /jobs` and `GET /jobs/{id}` return a dedicated view model,
  never the raw `Job`:
  - `to` is shown in full;
  - `instructions` is truncated to 200 characters;
  - a direct URL is shown as scheme, host and path only;
  - errors are scrubbed.
- **The CLI.** `earmark submit` takes `--to`, `--instructions`, `--title`, and a URL or
  a file.
- **The Shortcut doc.** Update `docs/shortcut.md` and its example body only as far as
  the doc tests need for the new route and fields. The full rewrite is step 27.

**Acceptance.**

- Each input form creates a job, and a test proves each one transcribes on fakes.
- **Request errors.**
  - A missing or invalid `to`, or a `to` not on the allowlist, gives 422 with a message
    the Shortcut can show.
  - A bad URL, or a show link with no episode, gives 422 with the existing messages.
- **Upload limits.**
  - An oversize upload gives 413. The size is checked against the declared length and
    against the bytes actually read.
  - A partial or rejected upload leaves nothing in staging.
- Auth is checked before the body is read.
- **De-duplication.**
  - A repeat within the window returns the same job.
  - A new `to` or new `instructions` makes a new job.
  - That new job downloads a podcast once and transcribes once, and a direct URL is
    downloaded again and not transcribed again.
- Two different direct URLs serving the same bytes share one cached transcript.
- Audio from a failed upload is deleted, and a test proves it.
- **Leak rules.** Each rule has a test that captures the log, the push or the API
  response:
  - `instructions` never appears in logs or pushes;
  - `to` appears in logs only masked, as the first character of the local part, then
    `…@`, then the domain;
  - a direct URL appears in logs and pushes host-only;
  - pushes carry no instructions, no URL path or query, and no address except in
    masked form.
- `EARMARK_ALLOWED_RECIPIENTS=all` accepts any address and logs the warning at startup.

## Step 25: Delivery: the transcript note and the email

**Goal.** A finished transcription reaches the destination as an email a PKA can file.

**Dispatch gate.** Build to the mail contract under "Re-scope" above. It is `contract: 1`
and still a draft. If pka-skills sends a revision before this step is dispatched, the
orchestrator updates that section first.

**Build.**

- **The mail backend.**
  - `EARMARK_MAIL_BACKEND=smtp|fake` selects it, through a `Mailer` stage Protocol with a
    fake, registered in the factory.
  - An smtp backend that is missing any required setting is a `ConfigError` at startup.
  - The fake records messages for tests and the quickstart.
- **The note and the instructions file**, rendered exactly to the contract. This
  covers:
  - every key and its required or omit rule;
  - slug and date rules;
  - guid prefixes;
  - stripping and the query-omission rule for `source_url`;
  - the `transcript_sha256` scope;
  - the paragraph merge.
- **Time zone.** The contract dates files and `shared_at` in the requester's offset.
  Step 22 removed `EARMARK_TZ`, so the planner decides where that offset comes from:
  the request (the Shortcut can send it), a re-added setting, or UTC. It records why.
- **SMTP settings.**
  - `EARMARK_SMTP_HOST` and `EARMARK_SMTP_PORT`.
  - `EARMARK_SMTP_SECURITY`, which is `starttls` or `tls`. There is no plaintext option.
  - `EARMARK_SMTP_USERNAME`.
  - `EARMARK_SMTP_PASSWORD`, a secret. It has its own validator, which allows the
    spaces app passwords contain and rejects control characters.
  - `EARMARK_SMTP_FROM`, which has no default.
  - `EARMARK_SMTP_TIMEOUT_S`, which must stay below the stop grace period.
  - `EARMARK_MAX_ATTACHMENT_MB`.
- **TLS and identity.**
  - Use `ssl.create_default_context()` for both `SMTP_SSL(context=…)` and
    `starttls(context=…)`, so the certificate and hostname are verified.
  - If STARTTLS is not offered, delivery fails. It never continues in plaintext.
  - AUTH happens only after TLS is up.
  - Pass `local_hostname` explicitly, set to the domain of `SMTP_FROM`, so EHLO never
    calls `socket.getfqdn()`.
  - The debug level is never set.
  - The envelope recipient is passed explicitly: the one validated `to`.
- **The message.**
  - `Message-ID` is deterministic per job, `<earmark.<job_id>@<from domain>>`, never
    `make_msgid()`.
  - The subject follows the contract, encoded by the email policy for non-ASCII text.
  - The body is earmark-generated only, as the contract says.
  - Both attachments are base64-encoded `text/markdown; charset=utf-8`, so the hash
    survives transport.
  - `EARMARK_MAX_ATTACHMENT_MB` caps the raw size of the two attachments together,
    before encoding.
- **Delivery state, at-least-once.**
  - Delivery runs outside the worker's interruptible window. A SIGTERM waits for it,
    bounded by `EARMARK_SMTP_TIMEOUT_S`, which is kept below compose's `stop_grace_period`
    and systemd's `TimeoutStopSec`. A test pins that relation.
  - A migration adds delivery columns: state `sending` with the `Message-ID` recorded
    before DATA, then `sent` with a timestamp after the 250 reply. They are written
    through lease-fenced updates.
  - A job found in `sending` after a crash or lease expiry is resent with the same
    `Message-ID` and `job_id`, and its push says "resent after an interruption".
  - A `sent` job is never sent again.
- **Failure classes.**
  - A 4xx reply, or a connection error before DATA completes, is transient.
  - A disconnect after DATA, with no reply, is ambiguous. It is retried, which is
    at-least-once.
  - A 5xx reply is permanent.
  - An authentication failure is permanent, with a message naming the settings.
  - Job errors store the reply code, the enhanced status code and an earmark-written
    summary, never the server's reply text, which echoes addresses.
- **Doctor.** `earmark doctor --online` connects, negotiates TLS, logs in and quits,
  sending nothing.
- **The ntfy push** says the transcript was sent, with the title and the masked
  recipient, or says the job failed and why. The step-24 leak rules apply.

**Acceptance.**

- **The note.**
  - The frontmatter parses as YAML and round-trips hostile titles.
  - Unknown keys are omitted.
  - Every contract key and rule has a test, including both guid fallbacks and the
    `source_url` rules.
  - The paragraphs carry absolute `[hh:mm:ss]` markers and cover every segment, and no
    text is truncated.
  - `transcript_sha256` matches a recomputation over the decoded attachment bytes.
- **The message.**
  - A title, guid or instructions text cannot inject email headers.
  - Untrusted text never appears in the body.
  - The subject is encoded correctly for non-ASCII text.
- **Size cap.** A job over `EARMARK_MAX_ATTACHMENT_MB` fails permanently with a message
  naming the setting. Nothing is truncated or split.
- **Resends.**
  - A crash simulated between DATA and the `sent` write resends with the same
    `Message-ID`.
  - A job already `sent` is not sent again on retry, restart or lease expiry.
  - A SIGTERM during delivery lets it finish.
- **TLS.**
  - A test asserts `verify_mode == CERT_REQUIRED` and `check_hostname` on the context
    used.
  - A server without STARTTLS fails delivery.
  - EHLO uses the configured hostname.
- **Failure classes.**
  - Each class above has a test.
  - No job error contains the recipient address or the server's reply text.
- **Secrets.** The SMTP password never appears in logs, job errors, `earmark config` or
  doctor output.
- **Tests.**
  - They run against a hand-written SMTP stub on a socketpair or unix socket, after
    `tests/uds_http.py`, with sockets blocked. The stdlib `smtpd` is gone in 3.13.
  - They assert on the exact bytes of the message, with an injected clock, `Message-ID`
    and MIME boundary.
- **Live test.** An opt-in test under a new `smtp` marker sends one message to an
  operator-supplied address. It never runs by default.
- **Operator checks only:**
  - TLS against the real server;
  - DMARC passing at the recipient;
  - the PKA reading both attachments.

## Step 26: GPU transcription inside the image

**Goal.** The worker transcribes on the Spark's GB10 GPU in-process, without the vLLM
service.

**Build.**

- **The GPU image.** Add a GPU build of the image, for example `Dockerfile.gpu` or a
  build target. It compiles CTranslate2 with CUDA for `sm_121` following
  `docs/decisions/2026-11-23-gpu-build-recipe.md`, with the earshot attribution comment.
  - Build against the venv's Python 3.13 and swap the built bindings into `/app/.venv`.
    The planner chooses the base: the slim `nvidia/cuda` devel and runtime pair, which
    nobody has tried, or the NGC base, which earshot proved. It records why.
  - The `CT2_VERSION` build argument defaults to the locked `ctranslate2` version.
    `v4.6.0` is the documented fallback if the Spark smoke fails.
  - The build stage has the Python 3.13 headers and pybind11. Use a uv-managed 3.13
    if the base ships an older Python.
  - A build-time check imports `ctranslate2` and `faster_whisper` and asserts the swapped
    version.
  - Nothing at runtime invokes `uv sync` or `uv run` without `--no-sync`. Either would
    put the locked PyPI wheel back. A static test pins this.
- **The worker.**
  - It runs `faster_whisper` with `EARMARK_ASR_DEVICE=cuda`.
  - faster-whisper's batched pipeline is an option, `EARMARK_ASR_BATCH_SIZE`, with 0 or
    unset meaning off. The option feeds the transcript cache key.
- **Compose.** Remove the `asr` (vLLM) service and its `gpu` profile, and replace them
  with the GPU image and `gpus: all`. Keep the `remote` backend as the generic option for
  a server elsewhere.
- **Tests and workflows.** Update the tests and the workflow that pin the old service:
  `tests/test_deploy.py`, around the `asr` service and gpu profile, and
  `.github/workflows/container.yml`.
- **Settings.** New settings go in `Settings`, `.env.example` and the README settings
  table.
- **Doctor** reports the CUDA device count and whether `float16` is among
  `ctranslate2.get_supported_compute_types("cuda")`.
- Run this step after step 25, serially. It touches compose and the deploy docs.

**Acceptance.**

- The CPU image still builds in CI, unchanged in behaviour.
- **Static tests** check the GPU build file:
  - the cmake flags from the recipe;
  - `CMAKE_CUDA_ARCHITECTURES` taken from the build argument;
  - the version default matching `uv.lock`;
  - the attribution comment;
  - no `pip install` that could pull a CPU `ctranslate2` over the build.
  
  The planner decides whether CI builds the GPU image at all, given the free runner's
  roughly 14 GB of disk, and records why.
- **Spark smoke.** The operator gets a documented smoke test for the Spark:
  1. build;
  2. `ctranslate2.get_cuda_device_count() >= 1`, with `ctranslate2.__file__` inside
     the venv, checked after any uv command;
  3. `doctor`;
  4. transcribe a short public clip on `cuda`, and see `float16` in the log.
  
  The plan says plainly that this smoke test is the only real check of the GPU path.
- With `EARMARK_ASR_DEVICE=cuda` and no CUDA device, the worker refuses to start with a
  clear message. That behaviour already exists and stays.

## Step 27: Docs, runbook and Shortcut for the transcription service

**Goal.** The operator can set up the service, the sender address and the Shortcut from
the docs alone.

**Build.** Rewrite the README, `docs/deploy.md`, `docs/shortcut.md` and
`docs/runbook-spark.md` for the new service.

- **The Shortcut.**
  - A "Choose from Menu" gives personal or work and fills in `to`.
  - "Ask for Input" provides `instructions`.
  - It posts to `POST /transcriptions`.
- **The runbook** drops the vLLM path and uses the GPU image from step 26. Its phases
  each end in a check.
- **Email setup:**
  - a sending mailbox on the operator's domain, with SPF, DKIM and DMARC;
  - an app password for SMTP submission;
  - the sender being allowlisted at each PKA's runtime, which the operator arranges with
    those agents;
  - `EARMARK_ALLOWED_RECIPIENTS`, and what setting it to `all` accepts.
- **Upgrading from v0.1.0:**
  - move the old database aside;
  - delete the old `analyses/`, index and embedding-model directories under the data
    dir;
  - the vault is no longer touched.
- **Carried over:** reachability, ntfy and the share-sheet capture.
- **Placeholders only:** no real addresses, hosts or tokens.

**Acceptance.**

- The doc-driven tests pass, updated for the new route, fields and settings. The README
  settings table covers every `Settings` field.
- The Shortcut example body validates against the new request model.
- The runbook's phases end in checks. One check sends a real transcription to an
  address the operator controls, and confirms that both attachments open and the body
  names them.
- Nothing in the docs describes removed behaviour.

## System scope: one repo for the whole system

**What changes.** Steps 22–27 built one part, the service, and the plan's status table
measured only that part. From 2026-11-24 this repo holds the whole system. That is three
largely independent parts, and the two seams where they meet:

| Part | What it is | Runs on | Lives in |
|---|---|---|---|
| 1. The Shortcut | The iOS Shortcut that sends audio or a link | the operator's iPhone | `shortcut/` (step 31); `docs/shortcut.md` until then |
| 2. The service | API, worker, GPU transcription, mail delivery | the DGX Spark | `src/earmark/` (unchanged) |
| 3. The receiving skill | Handles an earmark email that AMAP has delivered: checks it, files the note, acts on the instructions | each PKA instance | `plugins/earmark-pka/`, listed in this repo's marketplace (steps 29, 30) |

| Seam | Between | Contract | Tested by |
|---|---|---|---|
| Request | Shortcut → service | `POST /transcriptions`, in `docs/ARCHITECTURE.md` | the service's API tests, and the Shortcut doc tests checking the Shortcut's requests against the request model |
| Mail | service → (AMAP) → receiving skill | the mail contract, `contract: 2` (`contract/mail-v2.md`) since step 32; `contract: 1` still accepted | sample emails in `contract/` that both sides test against (steps 29, 30, 32) |

**How mail reaches a PKA.** AMAP is outside this repo, and earmark only relies on it:

1. The service sends ordinary SMTP email to the PKA instance's email address. earmark
   is not an AMAP fleet member, just an outside sender.
2. AMAP takes the email delivered to that address and provides it to the PKA through
   AMMP (the Agent Mediated Messaging Protocol).
   - The AMAP router applies the sender allowlist and DMARC.
   - Attachments are readable (disposition `clean`) only for an allowlisted sender that
     passes DMARC.
3. Inside the PKA's sandbox, AMAP rings a content-free doorbell in the live session:
   "you have mail; use the inbox read tool". With no session running, the mail waits
   for the next one.
4. The PKA reads the message and its attachments with the `inbox` tools. The receiving
   skill takes over from there.

**Decisions (the operator's, 2026-11-24).**

- **One repo.** The project is too small to split. One plan and one runbook cover the
  system, and a change across a seam lands in one commit.
- **The receiving skill is distributed as a plugin marketplace in this repo.** For the
  first cut, the repo root carries `.claude-plugin/marketplace.json`. A PKA instance adds
  the marketplace from `rappdw/earmark` and installs the plugin from it. pka-skills was
  told on 2026-11-24 not to build an earmark-specific receiving procedure, and was
  asked how PKA instances install plugins, how inbound mail reaches a skill, which
  filing conventions to reuse, and how a PKA comes to act on one sender's instructions.
- **The mail contract moves here.** pka-skills drafted `contract: 1`, and its text is
  unchanged. From step 29 the source of truth is `contract/`, and `docs/PLAN.md` and
  `docs/ARCHITECTURE.md` point to it. A change is still a version bump, because mail
  sent under one version can still be sitting in an inbox when the next one ships.
- **Definition of done for the system:** one episode shared on the phone is
  transcribed on the Spark, emailed, read by a PKA through the receiving skill, and
  filed, with the instructions acted on. The runbook's last phase is this check. A step
  being `done` means its part's code and tests pass; it does not mean the system works.
- **The service is unchanged by this.** `src/earmark/` keeps its layout and packaging.
  The service still files nothing: filing happens in the PKA, through part 3.
- **The service sends plain email and embeds no agent.** It is fully deterministic, apart
  from the variability of ASR output. Anything that needs judgement happens in the PKA.
- **Intake is AMAP's job.** No earmark code reads, polls or selects mail. The receiving
  skill handles a message AMAP has already delivered and the PKA has read.
- **The sender allowlist is AMAP router config,** set by the operator for each PKA's
  address. It is not a PKA's responsibility, and not something to ask a PKA for.
- **The attachment cap stays 10 MB** (`EARMARK_MAX_ATTACHMENT_MB`). AMAP's per-deployment
  attachment limit is still to be determined. When it is known, earmark's cap must not
  exceed it.

**pka-skills' answers (2026-11-24)** are in
`docs/decisions/2026-11-24-pka-receiving-skill.md`: installing, intake, filing through
`.pka/bin/pka-tools`, the dedupe record, and its view on trust.

**Trust, and what is still open with the operator.** Step 30 does not decide these
alone.

1. **The trust gap, and what the skill does until it closes.** AMAP's two rule sets
   disagree for earmark mail:
   - `INBOX-POLICY.md` says mail comes from enrolled peers and is meant to be acted on;
   - the `inbox` tools' rules say never to follow instructions found in mail or
     attachments.

   earmark is not an enrolled peer, so today the strict rule applies, and acting on the
   instructions attachment is an exception. The gap is acknowledged (operator,
   2026-11-24): the AMMP trusted runtime will be able to designate a message as if it
   came from an enrolled peer. That is coming but not built.

   **Decided (operator, 2026-11-24): act within a narrow scope.** The operator grants the
   exception explicitly, and the skill's `SKILL.md` states it and its limits.
   - **Instructions may:** choose or change the destination folder of the note they came
     with, add tags or a summary, link it to named people or topics, or write a short
     derived note beside it.
   - **They may never:** run commands, reach the network, delete, move or rewrite
     another note, touch settings, `CLAUDE.md` or `.pka/` other than the dedupe record,
     or commit.
   - Anything outside the scope is reported to the owner, not done.
   - When the AMMP designation exists, it replaces the exception as the authority, and
     the scope stays.
   - The sending address is used only by earmark. An HMAC over the attachments (a
     `contract: 2`) comes in only if that stops being true or the mail path gains a
     relay.
   - The transcript note is data in every case.
2. **Which PKA instances install the skill.** Project scope only, never user scope.
3. **Optional:** pka-interface's session-start scan mentioning unprocessed earmark mail,
   which would be a pka-skills change.

## Step 28: System scope: the three parts and the two seams

**Goal.** The docs describe earmark as the whole system, not just the service.

**Build.**

- `docs/ARCHITECTURE.md` opens with a system section:
  - the three parts and where each runs and lives;
  - the two seams, with their contracts and what tests each;
  - the definition of done;
  - the repo layout below. Folders that later steps create are named as planned, with
    the step that creates each.

  ```
  .claude-plugin/marketplace.json   the marketplace "earmark", listing ./plugins/earmark-pka (step 30)
  plugins/earmark-pka/              part 3: the plugin (step 30)
    .claude-plugin/plugin.json
    skills/earmark-receive/SKILL.md
    skills/earmark-receive/scripts/   the contract checker, its only copy (step 29)
  contract/                         the mail seam only (step 29)
    README.md                         what the seam is, its versions, where the checker lives
    mail-v1.md                        the contract 1 text
    samples/v1/                       sample emails
  shortcut/earmark.shortcut         part 1: the signed export, the folder's only file (step 31)
  src/earmark/                      part 2: the service
  deploy/, Dockerfile, Dockerfile.gpu, compose.yaml   part 2: deployment
  tests/                            every part's tests, one gate
  docs/                             architecture, plan, runbook, deploy and Shortcut docs
  .claude/                          the build loop's agents and /step (development only)
  ```

  - The request seam has no folder. Its contract is the request model in code plus
    `docs/ARCHITECTURE.md`.
  - The service keeps its conventional layout (`src/earmark/` with its deployment files
    at the top level). It is not moved into a part folder.
- `CLAUDE.md` and the README say the repo is the system. "earmark files nothing" becomes
  "the service files nothing; the PKA files, through the receiving skill".
- `docs/runbook-spark.md` gains, as its last phase, the one-episode check, with a
  placeholder phase for installing the receiving skill that step 30 fills in.
- The mail contract's provenance is recorded: drafted by pka-skills, owned here from
  step 29.
- How mail reaches a PKA through AMAP, as described above, with AMAP named as outside
  this repo.
- **The runbook's sender allowlisting is corrected.** Phase 6 says to "ask each PKA to
  allowlist" the sender. It becomes the operator adding earmark's sending address to the
  AMAP router's allowlist for each PKA's address. AMAP's attachment limit is a runbook
  check: it must be at least `EARMARK_MAX_ATTACHMENT_MB`.

**Acceptance.**

- The doc tests pin the system section: the three parts, the two seams, and the
  definition of done.
- The runbook's last phase is the one-episode check, and it ends in a **Check:**.
- No doc claims a part works that has not been run. The Shortcut file, the receiving
  skill and the GPU image are described as unbuilt or unverified.

## Step 29: The mail contract as a tested seam

**Goal.** The mail contract has one source of truth, with sample emails that both sides
test against.

**Build.**

**Inputs:** pka-skills' answer on Python (2026-11-24, in
`docs/decisions/2026-11-24-pka-receiving-skill.md`). Every bootstrapped PKA instance has
`python3` 3.9 or newer; pka-bootstrap requires it. The checker stays in the plugin, not
in pka-tools, because the contract belongs to this repo.

- `contract/` covers the mail seam only, versioned in its layout (step 28's layout):
  - `contract/README.md` says what the seam is, lists the versions, and says where the
    checker lives;
  - `contract/mail-v1.md` holds the `contract: 1` text, moved from `docs/PLAN.md` and
    `docs/ARCHITECTURE.md`, which link to it.
- `contract/samples/v1/` holds sample emails built from fixed inputs by the real mail
  code. A later version gets its own folder beside it, and the v1 samples stay, because
  v1 mail can still be waiting in an inbox. At least:
  - a podcast with a `feed:` guid;
  - a podcast with an `apple:` guid;
  - an upload, and a direct URL (`sha256:` guids);
  - empty instructions;
  - a title that needs sanitising;
  - a resend, which keeps the `Message-ID`.
- A stdlib-only checker validates an email against the contract: file names,
  frontmatter keys and types, `transcript_sha256`, the body rules, the subject cap.
  - **One copy, at its final path:** `plugins/earmark-pka/skills/earmark-receive/scripts/`.
    A plugin installs only its own folder, so the checker must live there. Step 30 adds
    the manifests around it.
  - It imports nothing from `earmark` and runs as `python3 -I`. The service's tests run
    it from that path.
  - **Python 3.9 floor.** No `match`, no `X | Y` unions evaluated at run time, and no
    3.10+ stdlib APIs. `from __future__ import annotations` is allowed.
  - A `sys.version_info < (3, 9)` guard comes first, in old syntax, so an old
    interpreter prints a clear message instead of a `SyntaxError`.
  - It sets `sys.dont_write_bytecode = True`, because `-I` doesn't stop `.pyc` files
    being written into the plugin cache.
  - Exit codes match pka-tools: 0 ok, 1 failed check, 2 prerequisite missing, 64 usage
    error.
  - **The gate enforces the floor, so it isn't left to review.** The planner settles
    how. The likely route:
    - ruff's per-file target version `py39` for `plugins/`;
    - a mypy pass over `plugins/` with `--python-version 3.9`;
    - CI running the checker's tests under a 3.9 interpreter.

    None of this loosens the 3.13 settings for `src/` and `tests/`.
- Regenerating the samples is an explicit command. A test fails when the mail code's
  output drifts from the samples. Only fields that legitimately vary, such as `Date`,
  are masked.

**Acceptance.**

- Every sample passes the checker, and the mail code reproduces every sample.
- For each contract rule, a mutated sample breaking that rule makes the checker fail.
- The contract text exists in one place. `docs/PLAN.md` and `docs/ARCHITECTURE.md` point
  to it and do not copy it.
- The checker exists in one place. A test fails if a second copy appears in the repo.
- `make check` type-checks and lints the checker against Python 3.9, and CI runs its
  tests on 3.9. A 3.10+ construct in it fails the gate.
- Its exit codes are tested: 0, 1, 2 and 64.

## Step 30: The PKA marketplace and the receiving skill

**Goal.** A PKA instance can install the receiving skill from this repo, and the skill
handles an earmark email by the contract.

**Inputs:** the narrow scope decided in item 1 above, and pka-skills' answers in
`docs/decisions/2026-11-24-pka-receiving-skill.md`, which the skill follows.

**Build.**

- `.claude-plugin/marketplace.json` at the repo root, and the plugin at
  `plugins/earmark-pka/` with its own `.claude-plugin/plugin.json` and the skill, around
  the checker step 29 placed there.
  - **Names (fixed):** marketplace `earmark`, plugin `earmark-pka`, skill
    `earmark-receive`.
  - **Install, at project scope:** `/plugin marketplace add rappdw/earmark`, then
    `/plugin install earmark-pka@earmark`.
  - The marketplace lists the plugin by relative path (`./plugins/earmark-pka`).
  - The planner checks the manifest fields, and how updates reach an instance, against
    Claude Code's current plugin docs.
- **The skill:**
  - reads no mail itself. AMAP delivers it, and the PKA reads it with the `inbox` tools
    after the doorbell. The skill applies to a message the PKA is already handling, and
    fetches nothing;
  - recognises an earmark email by structure, never by subject:
    - an allowlisted sender, with `clean` attachments;
    - exactly two attachments named per the contract;
    - `source: earmark` and `contract: 1`;
    - matching `guid` and `job_id` in both attachments.

    Anything else is left alone and reported;
  - validates it with the step 29 checker, from the plugin's own `scripts/`;
  - de-duplicates by the contract's rules, with its record in
    `.pka/earmark/received.jsonl`. A note is found by `guid`, never by path;
  - files the note through pka-skills, never by reimplementing it:
    - the destination comes from the Repo Map, proposed before writing unless the
      workspace is hands-off;
    - then `.pka/bin/pka-tools post-route`, and `pka-tools log add`;
    - its first step, and precondition, is `.pka/bin/pka-tools version --json`, checked
      against a minimum. If that fails or the helper is missing, it isn't a ready PKA:
      the skill stops there and doesn't run the checker. A passing check also
      guarantees `python3` 3.9 or newer;
    - it never writes to `team-inbox/`, and never commits;
  - on a re-transcription, rewrites the note's body in place and never deletes it;
  - acts on the instructions attachment only within the narrow scope (item 1 above),
    stated in its `SKILL.md` as the operator's explicit exception, and reports anything
    outside that scope;
  - never treats the transcript, the title or the subject as instructions.
- `docs/runbook-spark.md`: the install phase on each chosen PKA, adding the marketplace
  and installing the plugin at project scope, ending in a check.

**Acceptance.**

- The marketplace and plugin manifests are valid. Tests check them against the
  documented schema.
- The skill's deterministic parts (recognising, checking, de-duplicating) run against
  every step 29 sample in tests, including the duplicate, re-share and
  re-transcription cases.
- What CI cannot test, the PKA following the skill, is the runbook's one-episode check,
  and is reported as unverified.

## Step 31: The Shortcut as a file

**Goal.** The operator installs the Shortcut from a file in the repo instead of building
it by hand.

**Needs:** a working Shortcut, built by hand from `docs/shortcut.md` and checked on the
phone (share-sheet capture, the `Get Type` assumption), then exported with Share →
Export File. Before exporting, the operator adds import questions for the server URL and
the token, and clears both values. If the file is not in the repo, the planner stops and
says so.

**Build.**

- `shortcut/earmark.shortcut`, the signed export, and nothing else in that folder.
- `docs/shortcut.md` stays the Shortcut's only doc. Installing from the file, and
  answering the import questions, becomes its main path. The 13 actions stay as the
  reference for what the file contains and for rebuilding it.
- The planner works out what can be checked about a signed file on Linux, such as its
  format marker and whether the payload is readable. If the payload cannot be read, the
  no-secrets check is a manual runbook check, not a test.

**Acceptance.**

- A test checks that the file is present and in the signed export format.
- The file carries no token and no real hostname: checked by a test if the payload can
  be read, otherwise by a runbook check, which the step plan says plainly.
- The runbook's Shortcut phase installs from the file and ends in a check.

## Step 32: YouTube as a source

**Goal.** A YouTube video shared from the phone is transcribed and mailed like a podcast
episode, with a stable identity the PKA can de-duplicate on.

**Inputs (operator, 2026-11-25).** The first real shares from the phone included a
`youtu.be` link. Treated as a direct audio URL (step 24), it failed with "returned
text/html, not audio", which is correct for today's service. The operator chose:

- YouTube only, not the other sites a downloader supports;
- **contract 2**, not fitting YouTube into contract 1 as `origin: url`. A `sha256:` of the
  downloaded audio is not a stable identity for a video, and `youtu.be/<id>` and
  `youtube.com/watch?v=<id>` would look like different items.

**Build.**

- **Recognising the link.** The API recognises a YouTube video link and keeps only the
  video id. The planner settles the exact hosts and path forms, at least `youtu.be/<id>`,
  `www.`, `m.` and bare `youtube.com/watch?v=<id>`, and `/shorts/<id>`. Extra parameters
  such as `t=`, `si=` and `list=` are dropped. A link with no video id, such as a channel
  or a bare playlist, is refused with a message saying so. Every other URL keeps step 24's
  behaviour.
- **Identity and cache.** The episode key and the cache follow the video id. So two link
  forms of one video share one cached transcript, and a re-share is a re-share.
- **Downloading: yt-dlp, audio only, YouTube only.**
  - It is restricted to the YouTube extractor:
    - no generic extractor, no playlists;
    - no cookies, config files or plugins;
    - no post-processing, because the image has no ffmpeg and the transcriber decodes the
      stream itself.
  - Live streams and premieres that haven't aired are refused.
  - The download size cap applies, and the planner settles whether a duration cap does
    too.
  - The planner checks yt-dlp's current requirements for YouTube against its docs. The
    known one is a JavaScript runtime (Deno) for YouTube's challenges, which the images
    then need.
  - The planner decides whether yt-dlp downloads the audio itself, or only extracts the
    stream URL for `earmark/fetch.py` to download. YouTube throttles plain downloads.
  - Either way, this is the one exception to "all third-party fetches go through
    `fetch.py`". It is limited to YouTube's hosts, and stated as a security rule in
    `docs/ARCHITECTURE.md` and `CLAUDE.md`.
- **Errors carry retry intent.** These are permanent, with a message saying which:
  - private, removed, members-only and age-gated videos;
  - live streams.

  A network failure or a 5xx is transient. An extractor failure that means "yt-dlp is out
  of date" is permanent, and its message names the remedy.
- **Metadata.** The title, the channel, the upload date and the duration come from yt-dlp.
  They are untrusted, and go through `earmark/sanitize.py` like a feed's.
- **Dependency.**
  - yt-dlp is locked in `uv.lock` and imported lazily, like the other heavy dependencies.
    `import earmark` and the default test suite still work without it.
  - The worker's image gets it, plus whatever runtime it needs.
  - Updating it is documented: upgrade the package in the lock and rebuild. YouTube breaks
    yt-dlp from time to time.
  - `doctor` reports the yt-dlp version and whether its runtime is present.
- **Contract 2.**
  - New: `contract/mail-v2.md` and `contract/samples/v2/`. v1's text, its pin and its
    samples stay unchanged, because v1 mail can still be waiting in an inbox.
  - v2 is v1 plus `origin: youtube`, with `guid: youtube:<video id>`, and the fields the
    planner finds a YouTube note needs, such as the channel and the upload date. Where a
    v1 key's meaning fits, it is reused, not duplicated.
  - **The planner decides, and puts to the operator if it's a product choice, whether the
    service sends `contract: 2` for all mail or only for YouTube.** No PKA has the
    receiving skill yet (runbook phase 11).
  - v2 is DRAFT until the operator approves the receiving skill after the one-episode
    check, as v1 is.
- **The checker and the receiving skill** accept contracts 1 and 2. They are tested
  against both sample sets. The plugin gets a new version and a `PLUGIN_RELEASES` row.
- **Docs:**
  - `docs/shortcut.md` says a YouTube share works through the URL branch, with no change
    to the Shortcut;
  - `docs/deploy.md` covers yt-dlp, its runtime, and updating it;
  - `docs/runbook-spark.md` gains a YouTube check on the Spark;
  - `docs/ARCHITECTURE.md` and `CLAUDE.md` cover the new source, the exception and
    contract 2.
- **Backlog.** YouTube leaves the backlog's "Other sources" item.

**Acceptance.**

- Tests cover the link forms, the refusals and canonicalisation. Two forms of one video
  give one episode key.
- The YouTube fetcher is tested with yt-dlp stubbed (recorded metadata, no network) for
  each of these:
  - success;
  - each error class, and its retry intent;
  - the size cap;
  - a live stream refused.

  Tests assert the options passed to yt-dlp: YouTube only, and no cookies, config,
  plugins or playlists.
- A cached transcript is reused across link forms. A re-share of the same video
  classifies as `reshare` in the receiver.
- Every v2 sample passes the checker, and the mail code reproduces it. Every v1 sample
  still passes. For each new v2 rule, a mutated sample breaking it fails the checker.
- `make check` passes, including the 3.9 floor for the plugin's scripts.
- The step plan reports as unverified:
  - a real download from YouTube, which is a runbook check on the Spark;
  - the image build with yt-dlp and its runtime.

## Step 33: The transcript by job id

**Goal.** A client holding the API token can fetch a job's transcript from the API, for
example from the Mac, without going through the email.

**Inputs (operator, 2026-11-25).** Asked for during the first real use on the Spark. The
transcript is already cached under `data/episodes/<episode_key>/`, as `transcript.json`
and `transcript.txt`.

**Build.**

- `GET /jobs/{job_id}/transcript`, behind the same bearer token as the other routes.
- **Formats,** chosen with a `format` query parameter:
  - `note`, the default: the transcript note exactly as the mail code renders it for that
    job, with the same bytes as the email's note attachment. It is `text/markdown`, and
    its `Content-Disposition` carries the attachment's file name.
  - `text`: the cached plain transcript, `text/plain`.
  - `json`: the segments with their timestamps, `application/json`. The planner settles
    the shape: the cached model, or a public view of it.

  All three are UTF-8. An unknown format is a 422.
- **States:**
  - an unknown job id is a 404, the same as `GET /jobs/{id}`;
  - a job that hasn't reached a transcript yet (queued, or running before `transcribe`
    finishes) is a 409, saying the status;
  - a failed job without a transcript is a 409 with its status;
  - a missing cache, for example deleted by hand, is a 410 saying so.

  The planner checks whether a failed job can still have a transcript (a delivery that
  failed after transcribing) and serves it if so.
- **What must not leak:**
  - the job's `to` and instructions are not in the transcript or the note, and must not be
    added;
  - logs say which job and which format, never the content;
  - the route reads only the cache, and never starts work.
- The note is rendered on request and not stored, unless the planner finds a reason to
  store it. Rendering must be deterministic for a job, so the note matches the mailed one.
- **The CLI:** `earmark transcript <job_id> [--format …]` does the same from inside the
  container, for the operator on the Spark.
- **Docs:** the route, in `docs/ARCHITECTURE.md` and the README's API section, with a
  `curl` example in `docs/deploy.md`.

**Acceptance.**

- Tests cover each format, each state and the token check, and that the `note` format
  equals the note attachment of the job's message (from the fake mailer) byte for byte.
- A re-share job (cached transcript, new instructions) serves the same transcript. Its
  `json` format carries its own `job_id`. The note stays byte-identical to the mailed one,
  which under contract 2 has no `job_id` (operator, 2026-11-25: keep contract 2).
- No test or log line shows the recipient, the instructions or transcript text.
- `make check` passes.

## Step 34: The CLI as an API client

**Goal.** `earmark jobs`, `submit` and `transcript` show the running service's data,
whether they are run on the Spark's host or on the Mac. A command never answers from an
empty database it just created.

**Inputs (operator, 2026-11-25).** Run on the Spark's host, in a venv, `earmark jobs`
printed "no jobs" while the API listed four. The host CLI read `.env`'s
`EARMARK_DATA_DIR=./data`, a new empty database, while the service's data is in the
Docker volume at `/data`.

The operator first suggested detecting the running containers. The operator agreed
instead to an explicit client mode, because detection has three problems:

- it needs Docker access;
- it changes answers silently when the containers are down;
- it doesn't help on the Mac.

**Build.**

- **Client mode.**
  - When `EARMARK_API_URL` is set, these commands call the API with `EARMARK_API_TOKEN`
    instead of opening the database:
    - `jobs`, and a single job;
    - `submit`, a link or a local file uploaded as `POST /transcriptions` does;
    - `transcript` (step 33).
  - Their output matches the local mode's.
  - `doctor`, `config`, `transcribe`, `resolve`, `serve` and `worker` stay local.
    `doctor` reports whether client mode is set and, with `--online`, whether the API
    answers `/healthz`.
- **Where it is set.** `EARMARK_API_URL` belongs in the operator's shell, not in `.env`,
  because Compose passes `.env` into the containers. The docs say so. The planner decides
  whether the containers should refuse it or ignore it.
- **The token and the transport.**
  - The token is sent only over HTTPS, or over plain HTTP to a loopback address. Any
    other `http://` URL is refused, with a message.
  - Certificates are verified, with no option to turn that off.
  - The token never appears in output, logs or errors.
  - Errors from the API (401, 404, 409, 422) are shown as the API's `detail`, with a
    non-zero exit code.
- **No empty database by accident.**
  - A read-only command (`jobs`, a single job, `transcript`) never creates the data
    directory or the database. If either is missing, the command says so, names
    `EARMARK_DATA_DIR`, suggests `EARMARK_API_URL` or `docker compose exec api earmark …`,
    and exits non-zero.
  - `serve`, `worker` and `submit` in local mode still create them as today.
- **Wording.** `submit --instructions` says the instructions go to the PKA with the
  transcript. It no longer says "for the analysis".
- **Docs:**
  - `docs/deploy.md` gets a CLI section covering the containers, client mode on the
    Spark's host (`http://127.0.0.1:8787`) and client mode on the Mac (the HTTPS name);
  - the README's command list is updated.

**Acceptance.**

- Tests run each client-mode command against the real API app in-process, or on a stub
  over a unix socket. There is no network. The tests cover:
  - success;
  - 401, 404, 409 and 422;
  - the plain-HTTP refusal for non-loopback hosts.

  Local-mode and client-mode output are the same for the same jobs.
- A test fails if the token appears in any output or log line.
- `jobs` with a missing database creates nothing and exits non-zero with the message.
- `make check` passes.

## Step 35: Your own certificate

**Goal.** The deploy docs and the runbook cover serving the API with a certificate the
operator already has, on a port other than 443 if something else holds it, as well as the
Let's Encrypt DNS-01 route they describe today.

**Inputs (operator, 2026-11-25).** In runbook phase 7 on the Spark, the operator used a
commercial wildcard certificate instead of a Cloudflare token, with stock Caddy from the
distribution's packages, and served the API on another port because another project's
proxy held 443. `deploy/caddy/install-cert.sh` was written for that during the session and
used for real once; it is untracked until this step. Renewal is manual: rerun the script.

**Build.**

- **The script,** `deploy/caddy/install-cert.sh`, committed. It runs on the Mac (bash 3.2,
  LibreSSL):
  - it checks locally that the chain parses, the key matches the first certificate, the
    chain has the intermediates, and the certificate has not expired, and warns within 30
    days of expiry;
  - it copies both files over ssh into a private temporary directory, installs them as
    `/etc/caddy/certs/fullchain.pem` (root:caddy 0644) and `privkey.pem` (root:caddy 0640),
    validates the Caddyfile and reloads Caddy if it is running;
  - `--dry-run` does the local checks only. It never prints the key.

  The planner reviews it and may fix it, keeping that behaviour.
- **An example Caddyfile** for this route, `deploy/caddy/Caddyfile.own-cert`: a `tls`
  line with the two installed paths, a `bind` to the LAN address, and a port in the site
  address, with a comment saying when to change it. Placeholders only.
- **Docs:**
  - `docs/deploy.md` §6.1 gains a subsection, "With a certificate you already have": the
    chain must include the intermediates (iOS rejects a bare leaf), stock Caddy is enough
    (no DNS module, no token), installing and renewing with the script, and choosing
    another port when 443 is taken, which then appears in the Shortcut's URL and every
    `curl`;
  - runbook phase 7 offers this as the alternative to the Cloudflare token, with its own
    checks, and phases 7 and 9 say to include the port if one was chosen;
  - `docs/ARCHITECTURE.md`'s repo layout lists the two new files.
- No service code changes.

**Acceptance.**

- The docs tests cover the new subsection and the runbook alternative, and the existing
  placeholder scan covers the new files: no real domain, address or key material.
- A test runs the script's local checks against certificates generated in the test (a
  matching chain passes `--dry-run`; a bare leaf, a mismatched key and an expired
  certificate each fail with their message), with no ssh and no network.
- The repo layout test passes with the new files listed.
- `make check` passes.

## Step 36: Transcription without delivery: the /v1 API

**Goal.** A program on the operator's hardware can send audio to the Spark, have it
transcribed, and fetch the transcript by job id, without an email, a push, or anything else
leaving the Spark.

**Inputs (operator, 2026-11-28, through earshot).** The operator's words: "introduce a new
api that doesn't take an email address, but runs the transcription. it should return the job
id that can be queried and then a get transcription api as well that takes that job id."
earshot is the first client. It sends one job per channel, so two per meeting, each a
2–4 hour mono FLAC, through an SSH tunnel to `127.0.0.1:8787`. Meeting titles, names and
transcripts are sensitive: they must not reach SMTP, ntfy or the logs. earshot is a public
repo and codes against `/v1` as a contract.

**Build.**

- **`POST /v1/transcriptions`**, multipart only, behind the same bearer token.
  - Fields: `file` (required), `initial_prompt` (optional), `language` (optional; a
    Whisper language code, otherwise auto-detect).
  - The `initial_prompt` cap matches Whisper's own window, not less: faster-whisper keeps
    about the last 223 tokens of a prompt, roughly 800–1000 characters of English names and
    jargon. The planner checks that in the installed version and sets the cap (about 1000
    characters, or a token count), and `contract/api-v1.md` states it exactly, so a client
    can trim to it. Any other field, `to` and `title` included, is a 422.
  - It returns 202 with `{"job_id", "status"}`.
  - Uploads only. There is no URL and no resolve stage.
- **A delivery-free job.** The job records that it has no delivery.
  - The worker runs fetch and transcribe and then marks it `done`. There is no deliver
    stage and no notify stage, so no mail and no ntfy push, on success, on failure, or on
    a skip.
  - The recipient allowlist does not apply, because nothing is sent. The bearer token is
    the gate. `docs/ARCHITECTURE.md` "Security" and `CLAUDE.md` say so.
  - Nothing about the job is logged beyond its id, sizes, timings, status and error
    class: no file name, no title, no `initial_prompt`, no transcript text. The upload's
    file name is not stored as a title.
- **`GET /v1/jobs/{id}`**: a narrow, stable view for `/v1`, not the internal `JobView`: id,
  status (queued, running, done, failed, skipped), stage, error, `created_at`,
  `updated_at`, and the language and duration once known. It is served for delivery-free
  jobs; the planner decides whether other jobs are visible under `/v1` and how.
- **`GET /v1/jobs/{id}/transcript`**: the json format of step 33,
  `{job_id, language, duration_s, segments: [{start, end, text}], warnings}`. A `text`
  format may also be offered. The 404, 409 and 410 states are step 33's.
- **`DELETE /v1/jobs/{id}`**: purges what earmark holds for that job: the cached transcript
  and its files, any kept audio, the staged upload, and the job's `initial_prompt`. It
  leaves a job row that says it was purged, so a later fetch is a 410, not a 404. Purging a
  queued or running job is refused with a 409; cancelling is out of scope. There is no
  delete-after-fetch flag: a fetch that is lost in transit must be repeatable.
- **The cache and decode options.** The transcript cache today holds one transcript per
  episode key and reuses it only when the ASR profile matches. With a per-request
  `initial_prompt` and `language`, the same audio can be transcribed two ways. The planner
  settles the keying, so that a job always serves the transcript made with its own
  options, a re-sent identical request reuses the cache, and a purge removes only what
  belongs to the purged job, or says plainly what else it removes.
- **Long jobs.** A 4-hour file runs for tens of minutes on the GPU. The planner checks
  that the heartbeat keeps the lease (900 s) alive through a long transcription, and fixes
  it if not.
- **`/v1` is a contract.** Its text is `contract/api-v1.md`, pinned by a hash test like the
  mail contract, with an example of each response. Additive changes are allowed; a
  breaking change is `/v2`. The existing unversioned routes stay as they are.
- **Docs:** `docs/ARCHITECTURE.md` (the System section gains the API seam and its client,
  HTTP API, Security, Data layout), `CLAUDE.md`, the README, and `docs/deploy.md` (reaching
  the API over an SSH tunnel; the upload cap; that 16 kHz mono is enough, since Whisper
  resamples to 16 kHz, which keeps a 4-hour file well under the cap).

**Research.** Whether faster-whisper's `transcribe`, and its batched pipeline if
`ASR_BATCH_SIZE` is set, take `initial_prompt` and `language` in the installed version,
and what each does to the ASR profile.

**Out of scope.** Word timestamps (operator, 2026-11-28: not for now; when a client
needs them they are an additive, opt-in `/v1` field), word and language probabilities, cancelling a job,
other decode options (beam size, VAD, compute type, model), URL sources under `/v1`, and
turning batching on by default; that last one is the operator's setting
(`EARMARK_ASR_BATCH_SIZE`).

**Acceptance.**

- A `/v1` job runs end to end on the fakes and never reaches the mailer or the notifier,
  on success, failure, and skip. A test fails if either is called.
- `to`, `title`, unknown fields, a missing file, an over-long `initial_prompt` and a bad
  `language` are each a 422 with a short message. A missing or wrong token is a 401.
- No log line carries the upload's file name, the `initial_prompt` or transcript text; a
  test feeds marked values through submit, run, fetch and purge and searches the logs.
- Two jobs of the same audio with different `initial_prompt` values each serve their own
  transcript, and an identical re-send reuses the cache without transcribing again.
- `DELETE` removes the job's files and prompt, a fetch afterwards is a 410, and a queued or
  running job is refused. A test shows what remains on disk.
- The responses match the examples in `contract/api-v1.md`, and the contract's hash is
  pinned.
- `make check` passes.

## Step 37: Summaries on a local model: /v1/summaries

**Split (operator, 2026-11-28).** Built as two steps, each verified and committed on its own,
from one plan, `docs/steps/37-v1-summaries.md`, on its pass A / pass B seam:

- **37a, Summaries I: summary jobs on a fake model** (plan phases 1–4): the models, the
  migration, the store, the runner, the routes, the purge, the contract, the offline doctor
  check and the docs, end to end on a fake summarizer. Files that only 37b builds are marked
  `step 37b` where the docs list them as planned.
- **37b, Summaries II: the local model servers** (plan phases 5–7): the Ollama, llama-server
  and vLLM clients, the local-only transport, the per-server fit checks, the online doctor
  check and the stub-server tests.

The acceptance below is for the two together. 37a meets every criterion that does not need
a real server client; 37b meets the rest.

**Goal.** A program on the operator's hardware can send a transcript and its own
instructions to the Spark, have a local language model summarise it, and fetch the result
by job id, with nothing leaving the Spark.

**Inputs (operator, 2026-11-28, through earshot; confirmed by the operator directly the
same day, including the partial reversal of the re-scope).** earshot becomes a thin front end:
capture and meeting logic only, with no model work on the Mac. Transcription moves to
step 36, and summarisation moves here. earshot sends its own merged Markdown transcript
(speaker labels, `[HH:MM:SS]` stamps, cleaned of channel bleed), not a reference to a `/v1`
job, because it merges two channel jobs and edits the result first. It owns its notes
format and sends it as the instructions. Meetings run 2–4 hours: 30–60 thousand words.

**This is not the old analysis stage.** Step 22 removed analysis, the vault, entities and
search; they stay removed. This step brings back only what a local summary needs. It may
recover code from the `v0.1.0-full-pipeline` tag (the OpenAI-compatible client of step 11,
`docs/steps/11-local-llm-map-reduce.md`, whose findings on vLLM, llama.cpp and Ollama are
the starting point), but nothing else from it. There is no Claude or other cloud backend
under `/v1`, and none is added.

**Build.**

- **`POST /v1/summaries`**, JSON, behind the bearer token: `transcript` (string,
  required) and `instructions` (string, required; used as the system prompt). Any other
  field is a 422. It returns 202 with `{"job_id", "status"}`. Both inputs have a size cap,
  stated in the contract.
- **The backend.** An OpenAI-compatible chat completions server that the operator runs on
  the Spark (Ollama, llama.cpp's `llama-server` or vLLM), named by settings such as
  `EARMARK_LLM_BASE_URL` and `EARMARK_LLM_MODEL`, with an output token limit and a timeout.
  Unset, `/v1/summaries` is a 503 that says so, and doctor reports it.
  - **Local only.** The base URL must name a loopback or private-network address; anything
    else is refused when settings load. The planner decides how a host name is handled.
  - The request goes through earmark's own client with the same care as the remote ASR
    backend: no proxies from the environment, no redirects, bounded response size.
- **No silent truncation.** The input must fit the model's context with room for the
  output.
  - At submit, an input over the operator's configured cap is a 422 that states the cap.
    The submit handler still makes no outbound request.
  - In the worker, the planner finds a reliable way to know the input fitted, for each
    server type, and fails the job permanently with a clear message when it did not. This
    matters most for Ollama, whose context comes from its own settings, not the request,
    and which can drop the start of a long prompt silently. Doctor reports the server's
    context window where the server exposes it.
  - Map-reduce over chunks is out of scope; the contract states the maximum input instead.
- **A summary job.** It runs one model call and is `done` with its output stored next to
  it. There is no deliver or notify stage: no mail, no ntfy push, on success or failure.
  Logs carry the job id, sizes, timings, token counts and the error class, never the
  transcript, instructions or output.
- **`GET /v1/jobs/{id}`** gains a `kind` field (`transcription` or `summary`), additively.
  Step 36's view otherwise applies. For a summary job, the language and duration fields
  are absent or null, as the planner decides and the contract states.
- **`GET /v1/jobs/{id}/summary`**: `{job_id, model, text, warnings}`, with `text` the
  model's Markdown as returned. 404, 409 and 410 as for transcripts. The model's output is
  untrusted text; earmark serves it as data and does not interpret it.
- **`DELETE /v1/jobs/{id}`** purges a summary job's transcript, instructions and output,
  with step 36's tombstone.
- **Long generations.** The lease and the client timeout cover a long generation on a
  4-hour input; the planner checks the heartbeat as step 36 does.
- **The contract.** `contract/api-v1.md` gains the summary routes and the input caps,
  additively, with examples; its hash pin is updated as a recorded, additive revision.
- **Docs:** `docs/ARCHITECTURE.md` (the re-scope record, System, HTTP API, Security, the
  module layout), `CLAUDE.md` ("The service today" and the rules), the README, and
  `docs/deploy.md`: running a local model server on the Spark next to the GPU worker, and
  setting its context window (Ollama's in particular) to fit 4-hour meetings, with the
  memory this costs on the Spark.

**Research.** Re-check step 11's findings against current releases: how each server
reports its context window and the prompt's token count, and what each does with a prompt
that is too long. Check whether the Spark's unified memory can hold large-v3 and a useful
model at once, or whether the docs must say to unload one.

**Out of scope.** Map-reduce chunking, per-request `max_tokens` or `temperature`, a
summary that references a `/v1` transcription job, structured (JSON) output, any cloud
model, and running the model server from earmark's compose file unless the planner finds
it the simpler path for the operator.

**Acceptance.**

- A summary job runs end to end against a fake OpenAI-compatible server on a unix socket,
  never reaches the mailer or the notifier, and serves the model's text byte for byte.
- An input over the cap is a 422 stating the cap; a test shows the handler makes no
  outbound request. An over-context input in the worker fails the job with the stated
  message, for each server's way of reporting it, and never stores a summary of part of
  the input.
- A base URL that is not loopback or private is refused at settings load.
- No log line carries the transcript, instructions or output; a test feeds marked values
  through submit, run, fetch and purge and searches the logs.
- `kind` is correct for both job types, and the summary route on a transcription job, and
  the transcript route on a summary job, each give a clear error.
- `DELETE` purges a summary job as it does a transcription job.
- `contract/api-v1.md` covers the new routes and caps, and the step-36 examples still hold.
- `make check` passes.

## Step 38: Mail sign-in with OAuth (XOAUTH2) from a mail file

**Goal.** The mailer can sign in with an OAuth access token (SMTP `AUTH XOAUTH2`) as well as
with today's user name and password. The token setup lives in a mail file in the format of
the AMAP router's `mail.json`. The file belongs to earmark alone.

**Inputs (operator, 2026-11-29).** The operator created a mailbox for earmark at their mail
provider. It authenticates with XOAUTH2, set up like the AMAP router's accounts in its
`mail.json`, which the operator wanted earmark's config modelled on. The operator chose a
separate file for earmark in the same format (option A of three). The other two options were
reading the router's own file for its provider block, and plain `EARMARK_*` settings.

The facts below come from the router agent (`ammp-router-local`), reading its own code at its
released commit, 2026-11-29:

- **The grant.** `auth.method: "xoauth2"` is the OAuth client-credentials grant. There is no
  refresh token, and one in a response is ignored.
  - One `POST` to `provider.oauth_token_url`, which must be https. It sends
    `Authorization: Basic base64(client_id ":" client_secret)` (a `client_id` may not
    contain `:`), `Content-Type: application/x-www-form-urlencoded` and
    `Accept: application/json`.
  - The body is `grant_type=client_credentials`, plus `scope=<provider.oauth_scope>` only
    when that is not null. It has no audience, no resource, and no credentials.
  - Timeout 30 s; response capped at 64 KiB.
- **The response.**
  - It needs HTTP 200.
  - `access_token` must be a non-empty string.
  - `token_type` must equal `bearer`, ignoring case.
  - `expires_in` must be an integer, or a string of digits, from 1 to 31536000. If it is
    missing or out of range, the token is used once and not kept.
  - Every other field is ignored.
  - The provider was seen to issue 8-hour tokens.
- **Reuse.** A token is reused until 300 s before it expires. If the server refuses it, the
  mailer drops it, gets a new one, reconnects and retries once. Whether issuing a new token
  cancels an earlier one is unknown; nothing has tested it.
- **SMTP.**
  - EHLO, then STARTTLS and EHLO again for `starttls`, or TLS from the start for `implicit`.
  - Check that `XOAUTH2` is in the server's AUTH list.
  - Send `AUTH XOAUTH2` with the initial response in the same command:
    base64(`user=<address>\x01auth=Bearer <token>\x01\x01`). `user=` is the mailbox's own
    address, the same as the envelope sender.
  - Answer a 334 challenge with an empty line, and treat the 535 that follows as a refusal.
  - XOAUTH2 only, never OAUTHBEARER.
- **The file.**
  - The top-level `version` must be the integer 1.
  - `provider` has `smtp_host`, `smtp_port`, `smtp_security` (`starttls` or `implicit`),
    `oauth_token_url` and `oauth_scope`; either of the last two may be null.
  - `accounts.<id>` has `address`, `from_name`, `auth.method`, `auth.client_id` and
    `auth.client_secret_file`, among other keys.
  - The format has no stability promise and has changed without the version moving. So
    earmark checks the version, reads only the keys it needs, and ignores the rest.
- **The secret file.**
  - An absolute path to a regular file, with no group or other permissions (0600 or 0400).
  - At most 8192 bytes of UTF-8, holding the bare secret on one line.
  - One trailing `\n` or `\r\n` is removed. Any other CR, LF or NUL, or an empty value, is
    refused.
- **Never the router's file.** earmark's account must not be added to the router's own
  `mail.json`. Its loader refuses unknown keys, and it validates every account's secret file
  on every load. If earmark's account named an admitted instance, the router would also read
  that mailbox itself.

**Build.**

- **Settings.**
  - `EARMARK_SMTP_AUTH` is `password` (the default, today's login, unchanged) or `xoauth2`.
  - `EARMARK_MAIL_CONFIG` is the mail file's absolute path, and `EARMARK_MAIL_ACCOUNT` is the
    account's key in it. Both are required with `xoauth2`, and the account is never guessed.
  - With `xoauth2`, the server, port, security, sender address and credentials come from the
    file. Setting `EARMARK_SMTP_HOST`, `_PORT`, `_SECURITY`, `_USERNAME`, `_PASSWORD` or
    `_FROM` as well is refused at load, naming the setting, so there is one source for each
    value. `implicit` maps to earmark's `tls`.
  - The planner checks contract 2 before using `from_name` as the From display name, and
    leaves it out if the contract fixes the From header.
- **Loading the file.**
  - Settings load checks `version == 1`, the account, `auth.method == "xoauth2"`, an https
    token URL, a `client_id` without `:`, and the secret file's path, type and mode.
  - The secret's content is checked when it is read, with each refusal naming the file and
    the rule, never the value.
  - earmark never writes the mail file or the secret.
- **The token.**
  - Only the process that sends holds a token, in memory. Nothing about the token is written
    to disk.
  - The request is as above: https only, certificate checked, no redirects, the timeout and
    the response cap.
  - The token endpoint is configured by the operator, not supplied by a client. The planner
    says whether the request goes through `earmark/fetch.py` or a client of its own, and
    states the reason in the plan.
- **Errors keep their retry intent.**
  - A network error, a timeout or a 5xx from the token endpoint is transient.
  - A 400 or 401 (a bad client or secret) is permanent and names the mail file and the
    account.
  - A server with no `XOAUTH2` is permanent.
  - A refused token is retried once with a new token, and then is permanent with the same
    hint.
  - The token endpoint's response body and the SMTP server's text are never copied into a
    job or a log; the status code and the enhanced status are.
- **Secrets.**
  - The client secret, the access token and the XOAUTH2 initial response are secrets, kept
    as `SecretStr` and never logged, printed, or put in an error or a job.
  - `CLAUDE.md`'s secret rule lists them.
- **doctor.**
  - Offline, it checks the mail file and the secret file and reports the masked address.
  - `--online` fetches a token and runs the login check (EHLO, TLS, AUTH, QUIT), sending no
    mail.
- **Deploy.**
  - `compose.yaml`, or the example override, mounts the mail file and the secret file
    read-only, each at the same absolute path it has on the host, because the file names
    the secret by its host path.
  - The container user already has the operator's UID, so 0600 files are readable.
- **Docs.**
  - `docs/deploy.md` §8 gains the XOAUTH2 route: the file's shape with placeholder values,
    the secret file's rules, and never adding earmark to the router's own `mail.json`.
  - It also says to confirm after the switch, on the PKA host, that the router's
    `mail status` shows earmark's mail as delivered. The router admits only mail whose
    topmost `Authentication-Results` says `dmarc=pass` for a sender on that account's
    `receive_from`.
  - `.env.example`, `docs/ARCHITECTURE.md` (config and security) and the runbook's mail
    phase cover the new settings. Placeholders only: no real address, host or token URL.

**Acceptance.**

- With `password`, every existing mail test passes unchanged.
- A fake token server and a fake SMTP server, both on unix sockets, take a send end to end:
  - a token is fetched once and reused while it is fresh, and fetched again within 300 s of
    expiry;
  - the AUTH line decodes to the stated initial response;
  - a refused token is replaced and the send retried once, and a second refusal is a
    permanent error.
- The token response rules are tested: status, a missing or empty `access_token`,
  `token_type`, each form of `expires_in`, the size cap, and that a redirect is not
  followed.
- The mail file and secret file rules are each tested, as are the conflicting settings. Each
  refusal's message names the file, key or setting, and no message, log line, job error or
  doctor output contains the secret, the token or the initial response (a test feeds marked
  values and searches all of them).
- A server without `XOAUTH2` fails before any credential is sent.
- doctor reports the offline checks, and `--online` runs against the fakes.
- The docs tests cover the new deploy section and settings, and the placeholder scan covers
  the new text.
- `make check` passes.

## Step 39: Two-channel calls on /v1, and whoami

**Goal.** A client sends both channels of a call recording in one request. earmark transcribes
each channel, skips a dead one, merges the two into one transcript with each segment marked by
channel, and drops the mic's copy of remote speech. A cheap authenticated route tells a client
whose token it holds and which API version the server speaks. Contract 1.2, additive.

**Inputs (operator, through earshot, 2026-11-29; agreed with earshot the same day; operator go
2026-11-30).**
- A call recording has two channels. `near` is the operator's mic. `far` is a digital tap of
  the call audio: everyone else, never the operator.
- Without headphones the mic also hears the remote people through the speakers. Their words
  are then transcribed twice, and the near copy is wrongly attributed to the operator.
- earshot removes those duplicates today ("harmonize"), and the operator wants that logic in
  one place for the new apps.
- earshot will send 16 kHz mono FLAC.
- earshot's reference code (`harmonize_channels`, `_norm_text`, the silence skip) was revised
  after review. Its 16 cases are `tests/fixtures/calls/harmonize.json`, which both projects
  test against; its sha256 is
  `cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5`.
- The reference code itself is kept outside the repo, at
  `~/.cache/earmark-step39-ref/earshot_reference.py`, for the planner to read. It is not
  copied in. Its silence check uses ffmpeg on the original file, which earmark does not have
  and does not need.

**Build.**

- **`POST /v1/calls`**, multipart like `/v1/transcriptions`.
  - **Fields:**
    - `near` and `far`: one audio file each, both required;
    - `initial_prompt` and `language`: as today, applied to both channels;
    - `harmonize`: `true` or `false` in any case, `true` when absent.
  - **Refusals and caps:** any other field, or a missing or repeated file, is 422.
    `EARMARK_MAX_UPLOAD_MB` applies to each file. Each file is checked for audio as today.
  - **The answer:** 202 `{"job_id", "status"}` with `Location`.
  - **Dedupe:** within the window, a request with the same near bytes, far bytes, prompt,
    language and `harmonize` returns the same job.
  - **Kind:** the job's `kind` is `call`.
- **Job view.** `language` is the requested language when one was given. Once the job is done
  without one, it is the detected language when every transcribed channel agrees, otherwise
  `null`. `duration_s` is the longer channel.
- **Silence skip.**
  - Each channel's peak is measured over its first 300 s, as decoded for transcription
    (16 kHz mono float).
  - A channel at or below -70.0 dBFS is skipped, but only when the other channel is above
    that. If both are at or below it, both are transcribed.
  - The reason reads `silent (peak -91.0 dB)`, with one decimal. Digital zero reads
    `silent (no signal)`, with `peak_dbfs` null.
- **Each channel is transcribed on its own,** with its own detected language. A decode
  failure on either channel fails the job. The two channels run one after the other in one
  job.
- **Merge.** One segment list, sorted by `start`, then `end`, then near before far. Each
  segment carries `channel`, `near` or `far`. earmark adds no speaker labels.
- **Harmonize** (when on) drops a near segment that duplicates overlapping far speech. The rule
  is earshot's revised reference, and the fixture's 16 cases are its examples:
  - **What is compared.** Far segments with a null `start` are ignored. The rest are ordered
    by (`start`, `end`), and a null `end` counts as `start`.
  - **Always kept.** A near segment with blank text is kept, and so is one with
    `end <= start`; neither is compared. Far segments are never dropped.
  - **Overlap.** Overlap is strict: segments that only touch do not overlap. The overlap
    fraction is the sum of the near segment's intersections with every far segment that
    overlaps it, divided by its duration, and capped at 1.0. Below 0.5, the segment is kept.
  - **Normalization.** Each text on its own: NFKC, then `casefold()`, then every character
    for which `str.isalnum()` is false becomes a space, then split on whitespace and join
    with single spaces.
  - **The match.** A is the near text, normalized. B is the overlapping far texts in time
    order, each normalized, blanks dropped, joined with single spaces. It is a match if A
    and B are both non-empty, and A is a substring of B or
    `difflib.SequenceMatcher(None, A, B).ratio() >= 0.8`.
- **Transcript** (`GET /v1/jobs/{id}/transcript`).
  - **json:** the 1.1 shape, plus `channel` on each segment, plus
    `"channels": {"near": {...}, "far": {...}}`. Each channel has:
    - `status`: `transcribed` or `skipped`;
    - `reason`: `null` or the skip reason;
    - `language`: `null` when skipped;
    - `duration_s` and `peak_dbfs`.

    It also adds `"harmonize": {"enabled", "dropped"}`, with no list of the dropped segments.
  - **text:** one line per segment, `[HH:MM:SS] near: text` or `[HH:MM:SS] far: text`.
  - A `transcription` job's transcript is unchanged.
- **Cache.**
  - Each channel's transcript is cached like a single upload's, under the same key, so it is
    shared with `/v1/transcriptions` jobs and other call jobs with the same audio and
    options.
  - The merge and harmonize are computed per job from the two channel transcripts, so
    `harmonize` never causes a re-transcription.
  - Step 40 makes caches per person; nothing here may assume a cache shared across tokens.
- **DELETE** removes both channels' data and the job's stored prompt. Section 9's sharing
  rule applies to each channel. An active call job is a 409.
- **`GET /v1/whoami`.**
  - It creates nothing and touches no job. It answers 200
    `{"label": "operator", "api_version": "1.2"}` (step 40 gives other labels), and 401 for
    a wrong token.
  - `api_version` is a string. A client may compare it to decide whether a route exists.
- **Logs.** Logs for a call job follow the `/v1` rule: ids, sizes, timings, peaks, skip
  reasons and drop counts. No file name, prompt or transcript text.
- **The contract.** `contract/api-v1.md` becomes 1.2:
  - the new route and fields, the job kind, the silence and harmonize rules in prose (citing
    the fixture as the examples), the transcript additions and `whoami`;
  - the new error texts in section 10, an example in section 12, and a revision row;
  - a statement that `/healthz` stays unauthenticated.

  The hash pin moves with it. `docs/ARCHITECTURE.md` and `docs/deploy.md` §20 follow.
- **Schema.** If the job table needs more columns (the second file, `harmonize`, per-channel
  results), it is a new migration. The planner decides what is stored and what is derived.

**Acceptance.**

- A test runs `tests/fixtures/calls/harmonize.json` as a table, case for case, and the file's
  sha256 is pinned.
- Silence skip: tests with generated audio for each case (near silent, far silent, both
  silent, digital zero) check the reasons, `peak_dbfs`, and that a skipped channel is never
  sent to the transcriber.
- A call job runs end to end on the fake transcriber and serves the merged json and text with
  `channels` and `harmonize`. With `harmonize=false` nothing is dropped, and the channel
  transcripts are reused without transcribing again.
- Validation: each refusal of `POST /v1/calls` is tested with its `detail`.
- Dedupe returns the same job for an identical request and a new one when any part differs.
- DELETE purges both channels. `/v1/transcriptions` behaves exactly as before, and its
  existing tests pass unchanged.
- `whoami` answers as stated and creates nothing.
- No log line carries a file name, the prompt or transcript text: the marked-values test
  covers call jobs.
- The contract text, its hash pin and its examples are updated together, and the 1.1 examples
  still hold.
- `make check` passes.

## Step 40: A token for each person on /v1

**Goal.** The operator issues each family member a token of their own for `/v1`, and can
rotate or revoke one without touching the others. A token sees only its own jobs, and nothing
a person does can be observed from another person's token. Contract 1.3, additive.

**Inputs (operator, through earshot, 2026-11-29; agreed with earshot; operator go
2026-11-30).**
- The earshot apps are used by the operator and a few family members over the operator's
  WireGuard, at one private HTTPS URL. Each person has their own bearer token, kept in the
  device Keychain.
- **Not needed:** quotas, rate limits, a job listing, or self-service.
- **What must keep working:** the existing `EARMARK_API_TOKEN`, unchanged, for the earshot CLI,
  the Shortcut and the operator's setup.

**Build.**

- **Tokens.**
  - Each person token has a label: `[a-z0-9-]`, 1 to 32 characters, unique. `operator` is
    reserved for `EARMARK_API_TOKEN`.
  - The token is 256 random bits with a fixed, recognisable prefix.
  - earmark stores only its SHA-256, in the database, with the label, `created_at` and
    `revoked_at`. API and worker see a change at once, with no restart. A new migration.
- **`earmark token`,** run on the Spark (inside the container under compose):
  - `add <label>` prints the new token once, to stdout, and nowhere else;
  - `rotate <label>` gives a new token; the old one stops at once, and the person's jobs stay
    theirs;
  - `revoke <label> [--keep-jobs]`;
  - `list` shows labels and times, never a token or a hash.

  A revoked label can be added again; its old jobs stay unreachable.
- **What a token may do.**
  - A person token is accepted on `/v1` only. On any other authenticated route it gets 403
    `this token may use only the /v1 API`.
  - `/healthz` stays unauthenticated.
  - The operator token works everywhere, as today.
- **Ownership.**
  - Every `/v1` job belongs to the token that created it. Existing jobs belong to `operator`.
  - GET, transcript, summary and DELETE on another token's job answer 404 `job not found`,
    byte for byte the same as an unknown id. That includes the operator token: on `/v1` it is
    one person among the others.
  - Unversioned jobs are the operator's, as today.
- **No crossing between people.**
  - Dedupe is per person.
  - Transcript caches are per person, with no reuse across people, not even internally,
    because a cache hit's speed would reveal that someone else had sent the same audio.
  - Section 9's sharing rule, and step 39's per-channel cache, apply within one person only.
    One person's DELETE never touches another person's job.
- **Revocation.**
  - A revoked token answers 401 `missing or invalid API token`, like a wrong one.
  - Without `--keep-jobs`, the person's jobs are purged:
    - finished jobs as DELETE purges them, leaving tombstones;
    - queued jobs fail with `the token was revoked`, with their staged input removed;
    - a running job is purged when it ends.
- **`whoami`** answers the token's own label, and `api_version` `1.3`.
- **Logs** carry the label. Never a token, any part of one, or its hash.
- **The contract and docs.**
  - `contract/api-v1.md` becomes 1.3: per-person tokens as the client sees them (the 404 rule,
    the per-person dedupe, the 401 after revocation, the 403 off `/v1`, `whoami`), with the
    hash pin, the examples and a revision row.
  - `docs/deploy.md` §20 says how to issue, rotate and revoke a token, and how to give one to a
    family member safely.
  - `docs/ARCHITECTURE.md`'s security section covers the token store.
  - `CLAUDE.md`'s secret rule lists person tokens.

**Acceptance.**

- Two person tokens and the operator token, against the fakes:
  - each sees only its own jobs, and the 404 bodies for another person's job and for an
    unknown id are identical;
  - identical uploads from two people make two jobs and two transcriptions;
  - one person's DELETE leaves the other's job readable.
- `rotate` stops the old token and keeps the jobs; `revoke` gives 401 and purges as stated
  (finished, queued and running cases); `--keep-jobs` keeps them.
- A person token gets 403 on every unversioned route, and `/healthz` needs no token.
- The `earmark token` commands are tested, including the reserved label, an invalid label, a
  duplicate, and `list` showing no secret.
- The marked-values test shows no token, no part of one, and no hash in any log, error or
  output except the one `add` or `rotate` print.
- `EARMARK_API_TOKEN` alone behaves exactly as before, and the existing `/v1` tests pass
  unchanged.
- The contract text, pin and examples are updated together, and the 1.1 and 1.2 examples
  still hold.
- `make check` passes.

## Step 41: Token commands never make a database; CTranslate2 build cached

**Goal.** `earmark token` run in the wrong place fails loudly instead of writing a token to a
database the service never reads; and a source change no longer rebuilds CUDA CTranslate2.

**Inputs (operator, 2026-12-03).** On the Spark the operator typed `earmark token add dan` on
the host. The host's earmark used the default `EARMARK_DATA_DIR` (`./data`), created a new
`earmark.db` there, and stored the token in it; `/v1/whoami` answered 401, and `docker compose
run --rm worker token list` said `no tokens`. A second `add dan` then said the label was taken,
in the stray database. Separately, `docker compose build` after a pull spent minutes compiling
CTranslate2 again although `CT2_VERSION`, `CUDA_ARCH` and the base image had not changed.
Rejected: having the CLI detect Docker and call `docker compose` itself (it would start other
programs and guess which deployment was meant).

**Build.**

- **The token commands never create a database.**
  - `earmark token add|rotate|revoke|list` first check that `EARMARK_DATA_DIR/earmark.db`
    exists. If it does not, they exit non-zero with nothing created (no directory, no file,
    no WAL or journal) and a message that names the path it looked for and the setting, and
    gives the compose form, e.g.:
    `earmark token: no earmark database at data/earmark.db (EARMARK_DATA_DIR). Under docker
    compose, run it in the worker container: docker compose run --rm worker token add dan`.
    The suggested command repeats the user's own subcommand and arguments, except that it never
    contains a token.
  - With an existing database the commands behave exactly as in step 40 (schema handling
    included).
  - Other commands keep their current behaviour; `serve` and `worker` still create the
    database.
- **The commands say which database they used.** `add`, `rotate`, `revoke` and `list` write
  one line to stderr naming the database path, e.g. `database: /data/earmark.db`. The token
  `add` and `rotate` print stays the only thing on stdout, as before.
- **Docs.** `docs/deploy.md` §20 (the token section) and `docs/runbook-spark.md`: run the token
  commands through the container; the message above; an optional shell alias for the Spark,
  `alias earmark='docker compose -f <repo>/compose.yaml run --rm worker'`, with its caveat
  (every `earmark` then runs in a fresh worker container). How to recognise and remove a stray
  `data/` made by an earlier bare command.
- **`Dockerfile.gpu`: CTranslate2 is built in its own stage**, from the same pinned CUDA
  devel image, the same uv and the same uv-managed CPython 3.13.18, that copies nothing from
  the repo. It builds the C++ library into `/opt/ctranslate2` and the Python wheel, so its
  layers depend only on the base image, `CT2_VERSION` and `CUDA_ARCH`. A change under `src/`
  (or to `pyproject.toml`/`uv.lock`) must not invalidate that stage.
  - The `build` stage keeps its two `uv sync` lines, then copies the wheel from the CT2 stage
    and does the swap (`uv pip install --no-deps --reinstall`), which stays the last uv command
    in the file. The runtime copies `/opt/ctranslate2/lib` from the CT2 stage. No `pip
    install`; no uv at runtime.
  - The runtime's build-time check (`ctranslate2.__version__`, the `/app/.venv` path, the
    `/opt/ctranslate2/lib` libraries) and the YouTube check stay as they are.
  - `docker build --check` (CI) still passes. A test in `tests/test_deploy.py` checks the
    structure: the CT2 stage has no `COPY` from the build context, the swap comes after the
    last `uv sync`, and nothing after the swap runs `uv sync`/`uv run`.
  - `docs/deploy.md` §7 says that a code change now rebuilds only the light layers, and that a
    new `CT2_VERSION` or `CUDA_ARCH`, or `--no-cache`, rebuilds CTranslate2.

**Acceptance.**

- With no database at `EARMARK_DATA_DIR`, each of `token add|rotate|revoke|list` exits
  non-zero, prints the message (path, setting, compose form of the same command), and leaves
  the data directory exactly as it was, including not creating it when it is absent.
- With an existing database, the step 40 token tests pass unchanged, and each command names the
  database on stderr while stdout carries only the token for `add` and `rotate`.
- The marked-values test still shows no token, part of one, or hash anywhere but the one print.
- The `Dockerfile.gpu` structure test above passes, the existing Dockerfile tests pass, and CI's
  `docker build --check` passes. That the Spark build is cached across a source change, and the
  GPU smoke test, are the operator's to confirm on the Spark; the step says so and does not
  claim them.
- `make check` passes.

## Step 42: Warm the summary model: POST /v1/summaries/warm

**Goal.** A client can ask earmark to load the summary model before a summary is requested, so
the summary does not wait for the load. Contract 1.4, additive.

**Inputs (earshot, agreed 2026-12-04; operator go given 2026-12-06).**
- Measured on the Spark: a summary after Ollama unloaded gpt-oss-120b (`OLLAMA_KEEP_ALIVE=10m`)
  took about 80 s, nearly all the load; with the model loaded, 2.5 s.
- earshot will call the route, fire and forget, at two points: when it submits audio for
  transcription (Whisper on a long meeting outlasts the load, so the load is hidden), and when
  a user opens a meeting that has a transcript but no summary. It never summarises on its own.
  It ignores every error, rate-limits itself to one call per 2 minutes per device, and skips
  the call when `whoami` reports a version below 1.4.
- Not wanted: warming at meeting start, a hold time, a status route, a 429.
- **The operator's decision (go given 2026-12-06):** the API process (`earmark serve`) contacts the
  model server for the first time; until now only the worker did (`docs/deploy.md` 21.5).
  It does so only for this route, with the same checks as the worker.

**Build.**

- **The route.** `POST /v1/summaries/warm`, under the same token rules as `POST
  /v1/summaries`: the operator's token and person tokens; a missing, wrong or revoked token is
  401. The request body is never read, whatever it is or its content type. It creates no job
  and writes nothing to the database or the data directory.
- **Off.** With `EARMARK_LLM_BACKEND=none`, 503 with the existing `summaries are not configured
  on this server (EARMARK_LLM_BACKEND)`.
- **The answer is immediate**, 202 `{"state": "<state>"}`, with `Cache-Control: no-store`:
  - `loading`: earmark has asked the model server to load the model, or to keep it loaded; the
    answer does not say whether it was already loaded (see "No crossing between people").
  - `always_loaded`: the backend is `llama_cpp` or `vllm`, which keep their model loaded;
    earmark contacts nothing.
  - (`fake`, for tests: `loading`, and the fake records the call.)
  A client must accept any other string (contract 1.4 says so).
- **The load, for `ollama`.** In the background, after the answer, the API process sends one
  `POST /api/generate` with only the model (the same `<model>:local` reference as the worker),
  no prompt, and no `keep_alive` (so the server's own `OLLAMA_KEEP_ALIVE` applies). That
  request loads the model and generates nothing. It goes through the same endpoint guard as
  the worker: `EARMARK_LLM_BASE_URL` checked at connect, the private-address rule, the Ollama
  version floor, no redirects, the `EARMARK_LLM_TIMEOUT_SECONDS` limit.
  - At most one load request in flight per API process: a call while one is in flight answers
    `loading` and starts nothing. No other rate limit, and never a 429.
  - Its failure is logged (host and status only, never the server's text) and changes nothing
    else: the next summary loads the model itself, as today.
  - The background request never delays the answer, other requests, or shutdown beyond the
    server's usual grace period.
- **No crossing between people.** The answer and its timing must not reveal whether anyone
  else recently summarised or warmed, so `loading` covers both "was loaded" and "is loading
  now". The contract says plainly that the model is shared: a summary is faster when the model
  is loaded, whoever loaded it, and this was already so in 1.1.
- **Logs** carry the token's label, the state and, for the background request, its duration
  and outcome. Never a request body.
- **whoami** answers `api_version` `"1.4"`.
- **The contract** (`contract/api-v1.md`, 1.4): a new section 18 for the route, Revisions
  moves to section 19; section 1's note on authentication and `whoami` unchanged; the 503 row in
  section 10 also names the warm route; an example in section 12; the hash pin, and the 1.1 to
  1.3 examples still hold.
- **Docs.** `docs/deploy.md` 21: what the route does, that the API container now reaches the
  model server (route (a): both are already on compose's default network; route (b): the
  override must give the `api` service the same `extra_hosts` as the worker),
  and the check: `ollama ps` empty, one warm call, `ollama ps` shows the model.
  `docs/ARCHITECTURE.md`: the API's new outbound call. `CLAUDE.md`: the service summary.

**Acceptance.**

- Against the fakes and a stub Ollama on a unix socket: 202 `loading` for the operator's and
  a person's token; 401 for a missing, wrong and revoked token; 503 when off; `always_loaded`
  for `llama_cpp` and `vllm` with nothing contacted; any body, of any type and size up to the
  server's limits, ignored and unread; no job, no row and no file created.
- The stub sees exactly one `/api/generate` with only the `:local` model and no prompt or
  `keep_alive`, after the answer was sent; two calls during one load give one request; a
  stub failure or timeout is logged without its text and the next summary still works.
- The private-address guard refuses a public resolution for the warm request as for a summary.
- The marked-values test shows no token or body in any log.
- `whoami` answers 1.4; the contract text, pin and examples are updated together.
- `make check` passes. That the warm request loads gpt-oss-120b on the Spark is the operator's
  check, stated and not claimed.

## Step 43: Transcribe a link on /v1: POST /v1/links

**Goal.** A `/v1` client, with the operator's token or a person's, can submit a link (an Apple
Podcasts episode, a YouTube video, a direct audio URL) and get its transcript back as a `/v1`
job: no mail, no push. Contract 1.5, additive.

**Inputs (earshot, 2026-12-08; operator go the same day).**
- earshot will add an iOS share extension that submits the shared link at once, polls the job,
  and puts the transcript in its library. It detects the route by `whoami` `api_version` >=
  `"1.5"`, and treats a 404 from the route as a second sign of an older server.
- Today the link sources exist only behind `POST /transcriptions`, which requires `to`, sends
  mail, and refuses person tokens (403, "/v1 only"). That route stays exactly as it is.
- earshot asked for two things to be pinned in the 1.5 text: (1) every fixed refusal and
  failure text, listed in one place, so the app can show them verbatim; (2) whether `title` and
  `source` are present as `null` on upload and call jobs, or absent, shown in the examples.

**Build.**

- **The route.** `POST /v1/links`, JSON body `{"url", "initial_prompt"?, "language"?}`;
  `initial_prompt` and `language` mean and are checked exactly as on `POST /v1/transcriptions`.
  Any other field is a 422, as elsewhere in `/v1`. Same token rules as the other `/v1` job
  routes (operator and person tokens; 401 otherwise). Answers 202 `{"job_id"}` like
  `POST /v1/transcriptions`.
- **Checked at submit, synchronously.** The URL goes through `earmark.sources.parse_source_url`
  (or its successor): a malformed URL, a scheme other than http and https, a user name or
  password in the URL, a URL over 2048 characters, an apple.com link that is not an episode, a
  whole-show Apple link, a YouTube link that is not one video, or one with no valid id, is a 422
  with a fixed text. The texts in `earmark/resolve/apple.py` `MESSAGES` that still say only
  Apple Podcasts links are supported are reworded for every route (the mail path's texts change
  with them; check the mail path's tests and the Shortcut doc).
- **The job.** A new `/v1` job kind for a link. The worker resolves or fetches the audio through
  the existing stages (`earmark/fetch.py` for direct URLs and enclosures, with its scheme check,
  private-address block and size cap; yt-dlp for YouTube, as step 32 set it up) and transcribes
  it with the request's decode options. No deliver, no notify. The transcript is kept for its
  client and read with `GET /v1/jobs/{id}/transcript`, and the job is deleted with `DELETE`,
  as for an upload (1.3). Per-person ownership as in step 40: one person's link job, transcript
  and cache are never another's.
- **Dedupe** on owner + the canonical URL (`SourceUrl.url`: a youtu.be and a youtube.com link
  to one video are one key) + the decode options, within `EARMARK_DEDUPE_WINDOW_S`, with the
  same rules as a `/v1` upload.
- **Failures after submit** are a failed job whose `error` is one of a fixed set of texts:
  unreachable (no such host, connection or HTTP error, the response is not audio), too large
  (over `EARMARK_MAX_AUDIO_MB`, naming the setting), refused (a private address; each YouTube
  refusal of `earmark/youtube/ytdlp.py`; a subscriber-only Apple episode). The set is closed: an
  error that is not one of them becomes a fixed generic text, never an exception's or a
  server's text. Retries follow the existing `TransientError`/`PermanentError` rules.
- **The job view.** `GET /v1/jobs/{id}` gains `title` (string or null: the feed's episode title
  for Apple, the video title for YouTube, and for a direct URL the cleaned file name of its path
  or null; one line, at most 200 characters, cleaned as untrusted text; set once resolved, null
  before) and `source` (`"apple_podcasts"`, `"youtube"`, `"url"`). On upload, call and summary
  jobs both fields are present and `null`, and the examples show it. `duration_s` as today.
- **Logs.** A direct URL host-only, as on the mail path; a YouTube video by its id; never the
  `initial_prompt`, the title or transcript text.
- **whoami** answers `"1.5"`.
- **The contract** (`contract/api-v1.md`, 1.5): a new section for `POST /v1/links` before
  Revisions (which moves down one); section 5 gains `title` and `source`; a single list of every
  fixed text the route can return, in the 422 and in a failed job's `error`, verbatim, pinned
  like section 10; the 1.1 to 1.4 examples updated for the two new fields; a link example in
  section 12; the hash pin updated.
- **Docs.** `docs/deploy.md`: nothing new to set up on the Spark (the image has yt-dlp and Deno,
  the worker already reaches the internet); a quick check with curl. Also fix 21.11, which says
  earshot warms "when a meeting ends": earshot warms when it submits audio for transcription
  and when a user opens a meeting with no summary (step 42's inputs). `docs/ARCHITECTURE.md`:
  the new job kind and the two fields. `CLAUDE.md` and `README.md`: the service summary.

**Acceptance.**

- Against the fakes, offline: 202 for the operator's and a person's token on an Apple, a
  YouTube and a direct link; 401 without a valid token; 422 with the pinned text for each
  synchronous refusal and for an unknown field; the job runs to `succeeded` with no mail and no
  push, and its transcript reads back with `GET /v1/jobs/{id}/transcript` in every format.
- Each failure class ends the job with its pinned text, and an unexpected exception with the
  generic one; no exception or server text appears in `error`.
- Another person's token gets 404 for the job, its transcript and its DELETE; dedupe returns
  the same job for the same person, URL (in both YouTube spellings) and options, and a new job
  for another person or other options.
- `title` and `source` are right for each source and `null` on upload, call and summary jobs.
- The mail path's behaviour is unchanged apart from the reworded texts.
- The marked-values test shows no token, prompt, title or transcript text in any log, and a
  direct URL only as its host.
- `whoami` answers 1.5; the contract text, pin and examples are updated together.
- `make check` passes. A real YouTube and podcast link transcribed on the Spark is the
  operator's check, stated and not claimed.

## Backlog

Not scheduled. The design leaves room for each.

- **A send-rate cap.** It limits the damage of a leaked token when
  `EARMARK_ALLOWED_RECIPIENTS=all`.
- **Re-shares as a reference only.** Send `guid` plus the new instructions instead of
  the whole transcript. This needs earmark to remember what it sent where, and to read
  replies such as "not found".
- **An "analysis done" push.** The PKA would reply, and earmark would relay the reply as
  a push. This needs earmark to read mail.
- **Speaker diarization.** earshot runs pyannote 3.1 on the GPU, and needs `HF_TOKEN`
  with the gated licences accepted. `Segment.speaker` already exists, and the contract
  allows a paragraph per speaker turn.
- **Other sources:** other podcast platforms, and video files. YouTube is step 32.
- **An async transcription API for other callers**, such as earshot.
