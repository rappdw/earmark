# earmark

One repo for a small system: a podcast episode or a piece of audio, shared from the
operator's iPhone, ends up as a note filed by the operator's PKA instances, each with its
own context.

- Part 1, the iOS Shortcut: `docs/shortcut.md`, and a file to import from step 31.
- Part 2, the service on the homelab's DGX Spark: `src/earmark/`.
- Part 3, the receiving skill each chosen PKA instance installs from this repo's plugin
  marketplace: `plugins/earmark-pka/` (built in step 30, never run in a PKA; its contract checker is step 29).

The three seams are the request (`POST /transcriptions`), the mail contract
(`contract: 2` since step 32; the receiving skill still accepts `contract: 1`), and the `/v1`
API for programs such as earshot (`contract/api-v1.md`, step 36). AMAP, outside this repo, carries the mail from the service to each PKA.
`docs/ARCHITECTURE.md` "System" has the parts, the seams, the definition of done and the
repo layout. The service files nothing; the PKA files, through the receiving skill.

The service today (after step 39): a request is an Apple Podcasts episode link, a YouTube
video link, a direct audio URL, or an uploaded file, with a destination address and instructions. The worker
resolves or downloads the audio, transcribes it, caches the transcript, emails the
transcript note and the instructions to the destination as two Markdown attachments (signing
in to SMTP with a password, or with OAuth XOAUTH2 from a mail file, step 38), and
sends an ntfy push. A `/v1` summary request (step 37) sends a transcript and instructions to a
local model server on the Spark and keeps the result for its client; no cloud model, no mail,
no push. A `/v1` warm request (step 42, `POST /v1/summaries/warm`) has the API process ask the
local model server to load the summary model, after answering; that is the API's only outbound
call. On the Spark the worker runs the GPU image (`Dockerfile.gpu`, step 26),
which builds CTranslate2 with CUDA. A `/v1` upload is transcribed and kept for its client,
with no mail and no push. A link on `/v1` (an Apple Podcasts episode, a YouTube video or a direct
audio URL, `POST /v1/links`, step 43) is downloaded, transcribed and kept for its client the same
way. A `/v1` call (step 39) is the two channels of a call recording,
transcribed one after the other, with a silent channel skipped and the near copies of remote
speech dropped from the merged transcript; `GET /v1/whoami` checks a token. From step 40 the
operator can issue a `/v1` token to each person (`earmark token`); a person's jobs, dedupe and
transcripts are theirs alone.

## Status

Being built step by step from `docs/PLAN.md`. Check the status table there before
assuming a module exists.

- `docs/ARCHITECTURE.md`: the design. Decisions, module layout, contracts, data layout,
  config, security rules. This is the source of truth for how pieces fit; update it in
  the same change whenever a contract changes.
- `docs/PLAN.md`: the ordered steps, their acceptance criteria, and the build loop. Its
  "Re-scope" section is the record of the operator's decisions and the mail contract.
- `docs/steps/NN-<slug>.md`: the detailed plan written for each step when it is dispatched.
- A step being `done` means its part's code and tests pass. It does not mean the system
  works: that is the runbook's last phase, the one-episode check.

## Build loop

Each step runs as plan → implement → verify, with a separate agent per role:
`step-planner` (Opus), `step-implementer` (Sonnet), `step-verifier` (Sonnet), defined in
`.claude/agents/`. `/step NN` runs the loop from step NN onward (`--one` for a single
step); the protocol is in `docs/PLAN.md`. One commit per verified step on the `impl`
branch, pushed by `/step` once verified, with CI green before the next step starts; on
green, `main` is fast-forwarded to that commit. Do not push otherwise without being asked.

## Commands

```bash
uv sync                      # install (add --extra transcribe for local Whisper, --extra youtube for yt-dlp)
make check                   # the gate: ruff check + ruff format --check + mypy + pytest
make samples                 # regenerate contract/samples/v1/ from the mail code
claude plugin validate --strict .   # the manifests (by hand; not in CI)
uv run pytest tests/test_jobs.py -k claim     # one test
uv run pytest -m network     # opt-in tests (markers: network, slow, gpu, smtp); publishes to ntfy.sh
uv run earmark serve         # the API
uv run earmark worker        # job runner (--once to drain one job)
uv run earmark doctor        # check config and backends
```

`make check` must pass before a step is called done. Do not loosen lint, type, or test
configuration to make it pass.

## Shape of the service

```
POST /transcriptions ─► jobs table (SQLite) ─► worker ─► Pipeline
  resolve ─► fetch ─► transcribe ─► deliver ─► notify
```

The whole repo's layout is "Repo layout" in `docs/ARCHITECTURE.md`.

- Every stage is a `Protocol` in `earmark/pipeline/stages.py` with a real backend and a
  fake in `earmark/fakes.py`. Backends are chosen by config in
  `earmark/pipeline/factory.py`, the only place that constructs them.
- Every stage is idempotent and cache-aware: outputs live under
  `data/episodes/<episode_key>/`, and a stage whose output already exists returns it
  without redoing the work. Retries and re-shares rely on this.
- earmark is not a system of record. Its state is the job table and the transcript cache
  under `EARMARK_DATA_DIR`. A database from `v0.1.0-full-pipeline` is refused at startup,
  never migrated.

## Rules that are easy to get wrong

- **Tests run with no network, GPU, or credentials.** Sockets are blocked in the default
  suite. Use recorded fixtures, stubs on unix sockets, and the fakes; put anything live
  behind a marker.
- **Heavy dependencies are optional extras, imported lazily** (faster-whisper and
  CTranslate2, the `transcribe` extra; yt-dlp, `yt-dlp-ejs` and Deno, the `youtube` extra,
  step 32). `import earmark` and the default test suite must work without them.
- **Errors carry retry intent.** Raise `TransientError` (retry with backoff),
  `PermanentError` (fail now), or `SkipEpisode` (e.g. subscriber-only episode, no public
  feed). The worker treats anything else as transient.
- **Feeds, enclosure URLs, titles, and transcripts are untrusted**, and from step 24 so
  are client-supplied URLs, uploads, their file names, titles, and instructions. All
  third-party fetches go through `earmark/fetch.py` (scheme check, private-address block,
  size cap); it is also the only path to a direct audio URL, and the resolver takes only
  Apple Podcasts episode links. The one exception is YouTube (step 32): yt-dlp makes its own
  requests, for YouTube only, given a URL earmark builds from a validated video id, with no
  cookies, plugins, config or proxies, and with a stream check and the size cap; the
  private-address guard does not cover it (`docs/ARCHITECTURE.md` "Security"). Anything that
  becomes a file name or YAML goes through `earmark/sanitize.py`.
- **Never log or print a secret**: the API token, the ASR key, the LLM key
  (`EARMARK_LLM_API_KEY`), the ntfy URL and token, from step 25 the SMTP password, and from step 38 the OAuth client
  secret (read from the file the mail file names, never held in `Settings`), the access token and
  the XOAUTH2 initial response, and from step 40 the person tokens of `/v1` (`earmark_…`),
  their hashes, and any part of either; `earmark token add` and `rotate` print a token once,
  to stdout, and nowhere else. `Settings` holds the others as `SecretStr`.
- **Recipients and instructions must not leak** (step 24). Instructions never appear in
  logs or pushes. An address appears in logs and pushes only masked (`j…@example.org`).
  A direct URL appears in logs and pushes host-only. For a `/v1` job (step 36) no log line
  carries the upload's file name (never stored), the `initial_prompt` or transcript text;
  logs carry ids, sizes, timings, status and errors. A summary job's (step 37) transcript,
  instructions and output never appear in a log or in `job.error`. (Step 40) logs name a
  person by their token's label.
- **The recipient allowlist is the gate** (step 24). Every `to` is checked against
  `EARMARK_ALLOWED_RECIPIENTS`. Unset refuses every request. `all` is the operator's
  written acceptance of a risk, warned about at startup and by doctor. earmark never
  defaults the recipient or the sender. A `/v1` job has no `to`, sends nothing, and has the
  bearer token as its only gate.
- **`/v1` is a contract** (step 36): `contract/api-v1.md`, pinned by hash, at 1.5 with
  per-person tokens (step 40); additive changes only; a breaking change is `/v2`; the
  unversioned routes stay as they are.
- **Mail follows the contract exactly** (step 25): `contract: 2` since step 32 (contract 1
  is still accepted by the receiving skill), drafted by pka-skills and owned by this repo,
  still a draft. The texts are `contract/mail-v2.md` (a list of changes to
  `contract/mail-v1.md`; step 32) and `contract/mail-v1.md` (step 29), each pinned by a hash
  test. `contract/samples/v2/` is built by the mail code, and `contract/samples/v1/` is frozen
  (pinned by hash, never regenerated). A change to a key, file name, format, or rule is a contract revision with
  a version bump: a new `contract/mail-vN.md` and `contract/samples/vN/`, with
  `docs/PLAN.md` and `docs/ARCHITECTURE.md` updated together, never a quiet edit. Delivery
  is at-least-once: a resend keeps its `Message-ID` and `job_id`.
- **The contract checker has one copy and a 3.9 floor** (step 29). It lives in
  `plugins/earmark-pka/skills/earmark-receive/scripts/`, which holds the checker and the
  receiver (step 30), both to the 3.9 floor. It is standard library only, imports nothing from `earmark`, and is
  written to Python 3.9: ruff lints it at `py39`, mypy 1.20.2 in `tools/py39/` type-checks
  it (never bump it: mypy 2 cannot target 3.9), and its tests run under 3.9.6 and 3.8. Never
  copy it.
- **Intake is AMAP's job** (2026-11-24). AMAP is outside this repo. The service sends plain
  SMTP to a PKA instance's address and embeds no agent; no earmark code reads, polls or
  selects mail. The sender allowlist and DMARC are AMAP router config, which the operator
  sets for each PKA address; never write it up as something to ask a PKA for.
- **The receiving skill** (step 30). `SKILL.md` states the narrow scope as the operator's
  exception, and changing that scope is the operator's decision. Every change under
  `plugins/` needs a new plugin version in `plugin.json` and a `PLUGIN_RELEASES` row in
  `tests/test_plugin.py`. The receiver reads only the paths it is given, starts no process
  but `pka-tools version`, and writes only the filed note and `.pka/earmark/`.
- **Untrusted text in mail** (step 25). The body carries only text earmark generates.
  The subject carries the sanitised title, and the body says that the subject and the
  note contain third-party text. A title, guid, or instructions text can never inject a
  header. In the email, the requester's instructions appear only in the instructions
  attachment, verbatim, and the guid appears only inside the attachments.
- **Never truncate a transcript.** A transcript over the attachment cap fails the job
  with a message naming the setting; nothing is cut or split.
- **The GPU image's CUDA CTranslate2 is fragile** (step 26). In `Dockerfile.gpu` no `uv`
  command runs after the swap, and none at runtime: `uv sync` and `uv run` reinstall the
  locked CPU wheel. No `pip install` anywhere. `get_cuda_device_count() >= 1` does not
  prove the build; a transcription on the Spark does.
- **Summaries are local only** (step 37). `EARMARK_LLM_BASE_URL` must name a loopback or
  private address or a local name, checked at load and again at every connect; a host that
  reads as a number is refused at load. There is no cloud backend, and none is added without
  the operator. Ollama is asked for `<model>:local`, and a cloud model name is refused at
  startup. No silent truncation: a summary is
  stored only when the server provably read the whole input and the model stopped on its
  own. Ollama is called only through `/api/chat` with `truncate: false` and `shift: false`,
  version 0.40.17 or later. The API's warm-up (step 42) goes through the same checks, with one
  empty-prompt `/api/generate` that only loads the model. The model server's error text is never
  copied into a job, a log or a response.
- **Removed code stays removed.** What step 22 deleted is recoverable from the
  `v0.1.0-full-pipeline` tag. Bring nothing back without a plan step. Summaries under `/v1`
  (step 37) are not the old analysis stage: the analyzer, the vault, entities and search stay
  removed.

## Environment

This sandbox is aarch64 Linux with Python 3.13 and uv, and has no GPU, Docker, or ffmpeg.
`make check` downloads uv-managed CPython 3.9.6 and 3.8 the first time (with `--no-bin`, so
nothing lands in `~/.local/bin`), and syncs `tools/py39/.venv`.
The deployment target is a homelab with an NVIDIA GPU (DGX Spark, also aarch64). GPU
transcription and container builds cannot be verified here; say so rather than claiming
they work. The GPU image of step 26 is checked only by the operator's smoke test on the
Spark.
