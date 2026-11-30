# Step 40: A token for each person on /v1

The brief's rules are the spec, agreed with earshot with the operator's go (2026-11-30):
per-person tokens and their labels; `/v1` only for person tokens, 403 elsewhere; the 404 for
another token's job, identical to an unknown id; per-person dedupe and per-person caches with
no internal reuse across people; revocation (purge, or `--keep-jobs`); `whoami` at 1.3;
`EARMARK_API_TOKEN` unchanged as `operator`. This plan does not reopen them. Where the brief
is silent, the plan decides; each such decision is listed here and in section 8.

Nothing is blocked. No dependency is added.

## Decisions the user should know about

1. **A job belongs to an owner id, not to a label.** Each person token row gets an opaque
   owner id (`uuid4().hex`) when it is added. `rotate` keeps it, so the person keeps their
   jobs. A revoked label that is added again gets a new owner id, so the old jobs and the old
   transcript caches stay unreachable even with `--keep-jobs`. The operator's owner id is the
   string `operator`. (8.1)
2. **No files move on the Spark.** The transcript cache key gains the owner only for
   person tokens: for `operator` it is byte for byte the step 36 key. Cache paths are derived
   at read time from the job row, so every existing job keeps finding its
   `transcripts/<decode_key>/` directory. The database migration is additive: a new
   `jobs.owner` column with default `operator`, a `tokens` table, two indexes, and no table
   rebuild. (2.2, 4.2)
3. **The operator token no longer sees people's jobs on the unversioned routes.** `GET /jobs`,
   `GET /jobs/{id}` and `GET /jobs/{id}/transcript` show only the operator's jobs; a person's
   job id is 404 there. Otherwise the operator token would reveal, through `GET /jobs`, when
   and what kind of audio each person sends, and through `episode_key` whether two people sent
   the same audio. `earmark jobs` and `earmark transcript` in local mode follow the same
   rule, so both modes agree. With only `EARMARK_API_TOKEN` nothing changes, because every
   job is the operator's. (8.2)
4. **Revocation details the brief leaves open.**
   - A queued job is failed with `the token was revoked` and is also marked purged in the
     same update. That clears its stored `initial_prompt` and makes it a tombstone, like the
     finished jobs.
   - A running job is purged by the worker as soon as it ends. The worker checks for revoked
     owners on every poll and after every job. The same check catches a job enqueued in a race
     with the revocation, and a stale job that `requeue_stale` put back in the queue.
   - Running `earmark token revoke <label>` (without `--keep-jobs`) on a label with no active
     token purges the jobs of that label's revoked tokens, including jobs kept earlier with
     `--keep-jobs`. This also finishes a purge that a disk error interrupted. It exits 1 only
     when there is nothing to revoke and nothing to purge.

   (8.3)
5. **The token format** is `earmark_` followed by `secrets.token_urlsafe(32)`: 43 URL-safe
   characters, 256 bits, 51 characters in all. (8.4)
6. **Where logs carry the label.**
   - The enqueue lines of person jobs end with ` for <label>`. The operator's lines are
     unchanged, so the step 36 and 39 log tests and any of the operator's log greps still
     hold.
   - The middleware's 403 line and its 401 line for a revoked token name the label.
   - The worker's and the CLI's revocation lines name the label.
   - The `earmark token` commands' messages name the label.
   - The worker's per-job lines carry only job ids, as today. The enqueue line maps each job
     id to a label.

   (8.5)
7. **`earmark token` works only on an existing local database.** It never creates one and
   ignores `EARMARK_API_URL`. On the Spark it runs in the `api` container. Otherwise a run on
   the Mac with client mode set would quietly issue tokens into a local database that the
   server never reads. (8.6)
8. **Tests that pin the version number change with it.** These tests pin `1.2` and are
   updated to `1.3`, which is the brief's own contract change:
   - `tests/test_api_v1_calls.py::test_whoami_*`;
   - `tests/test_api_v1_contract.py`: the hash, the version, the section count, the
     revisions and the whoami example.

   `tests/test_db.py`'s pins of schema version 7 also become 8. No other existing test
   changes. (8.7)
9. **The data directory is the operator's.** Whoever can read `EARMARK_DATA_DIR` can still
   read every job row and every transcript. Person tokens separate the people who use the
   API, not the people who run the host. `docs/deploy.md` section 20 says so. (8.8)

## 1. Outcome

The operator runs `earmark token add <label>` on the Spark and gives the printed token to a
family member. That token works on `/v1` only. Every `/v1` job belongs to the token holder
who created it. Another token, the operator's included, gets the same 404 for that job as for
an unknown id. Dedupe, transcript caches and purges are per person, so two people who send
the same audio get two jobs and two transcriptions.

- **`rotate`** swaps the token and keeps the person's jobs.
- **`revoke`** makes the token answer 401 and purges the person's jobs. Finished jobs get
  tombstones. Queued jobs fail. Running jobs are purged when they end. With `--keep-jobs`,
  the jobs stay.
- **`list`** shows labels and times, never a secret.
- **`whoami`** answers the token's own label and `"api_version": "1.3"`.

`EARMARK_API_TOKEN` alone behaves exactly as before, and existing data on the Spark stays
valid with no file migration. `contract/api-v1.md` becomes 1.3, and the deploy doc, the
architecture and `CLAUDE.md` follow.

## 2. Findings

### 2.1 The code as it is (read on 2026-11-30, after step 39)

- **`api/auth.py`.**
  - `BearerAuthMiddleware(app, *, token, public_paths)` compares the SHA-256 digest of the
    presented token with the operator's digest (`hmac.compare_digest`).
  - On success it sets `scope["state"][TOKEN_LABEL_STATE] = OPERATOR_LABEL`. `token_label()`
    reads it, and `whoami` uses that.
  - A websocket with a wrong token is closed with 1008.
  - Rejections log `rejected <method> <path> from <ip>: <reason>`.
- **`tests/test_api_v1_calls.py::test_auth_sets_operator_label`** asserts
  `scope["state"] == {TOKEN_LABEL_STATE: OPERATOR_LABEL}` exactly, so the middleware must not
  add a second key to `state`. The `Principal` therefore goes in a scope key of its own,
  `"earmark.principal"`. I checked with FastAPI 0.165.0 and Starlette 1.10.0, installed: a key
  that a pure ASGI middleware sets in `scope` is visible as `request.scope[...]` in the route,
  and the label in `scope["state"]` still reaches `request.state`. The scope is per request,
  so it needs no copy.
- **`api/v1.py`.** Every job route calls `v1_job(store, job_id)` (`v1_jobs.py`), which
  returns None for an unknown or mail job, so the route answers 404 `JOB_NOT_FOUND`. `DELETE`
  calls `purge_job(store, artifacts, staging, job_id)`, and its `OSError` branch calls
  `v1_job` again. `whoami` reads `token_label(request)`.
- **Cache keys.**
  - `models.decode_key(sha, options)` is the first 20 hex of
    `sha256(json ["v1", sha, initial_prompt, language])`.
  - It is reached three ways:
    - `Job.transcript_keys()`, through `job.decode_options()`;
    - `v1_jobs._dkey` and `read_call_transcript`, through `job.decode_options()`;
    - the transcriber (`CachedTranscriber`, `FakeTranscriber`), through
      `transcribe.base.decoded_key_for(episode, options)`, where the options are the job's
      `decode_options()` passed by the runner.
  - **All three get `DecodeOptions` from `Job.decode_options()`.** Putting the owner into
    `DecodeOptions` therefore makes every cache path per owner without changing the
    `Transcriber` protocol, the fakes, or the engines.
  - The engines read only `options.initial_prompt` and `options.language`
    (`faster_whisper.py:432-433`, `remote.py:277-278`). `with_decode_options` builds the
    ASR profile from those two only. An `owner` field therefore never reaches a remote ASR
    server or the profile.
- **Dedupe.**
  - `jobs._v1_dedupe_key`, `_summary_dedupe_key` and `_call_dedupe_key` build the
    delivery-free keys.
  - `jobs_active_dedupe` is a partial UNIQUE index on `dedupe_key` alone. Per-owner dedupe
    must therefore put the owner into the key: with the owner only in the WHERE clause, two
    people sending the same request at once would hit the unique index.
- **Purge.**
  - `_purge_closure` selects candidates by content hash and filters them by
    `transcript_keys()`.
  - `purge_group(job_id)` and `mark_purged(job_id)` are the store's entry points.
    `tests/test_jobs.py` and `tests/test_jobs_calls.py` call them positionally, so a new
    `owner` parameter must be keyword-only with the default `operator`.
- **`test_models.py::test_decode_key...`** pins `decode_key(SHA, DecodeOptions()) ==
  "d42fe62736ec2972c0de"`. Keeping the operator's key unchanged keeps that test, and every
  cached transcript on the Spark, valid.
- **`/v1` uploads write nothing under `episodes/`.** The runner calls `write_episode` and
  `record_share` only when `options is None`, which means mail jobs. An upload's audio is the
  staged file, not a copy under `episodes/`. The only per-content state a `/v1` job shares is
  therefore `transcripts/<decode_key>/`. Summaries are under `summaries/<job_id>/` and staged
  files are named by uuid, so neither is shared.
- **`tests/api_v1_examples.py`** monkeypatches `earmark.jobs.uuid.uuid4`. The tokens module
  must make its owner ids with its own `uuid` import (`earmark.tokens.uuid`), so the examples'
  job ids stay fixed.
- **The README's CLI table.** `tests/test_docs.py::test_readme_commands_cover_cli` requires
  one README row per registered command, including typer groups (`"token add"` and so on).
  `tests/test_cli.py::test_cli_commands_are_exactly` counts only `app.registered_commands`,
  so adding the `token` group does not change it.
- **`create_app(settings, store=...)`.** Tests pass `JobStore` subclasses. The app builds its
  `TokenStore` from `store.database`, a new read-only property of `JobStore`.

### 2.2 The data on the Spark, and why no files move

Everything on the Spark today belongs to `operator`.

- **The job rows.** Migration `0008_tokens` adds `owner TEXT NOT NULL DEFAULT 'operator'`.
  SQLite fills the default into existing rows without rewriting the table. I checked on
  SQLite 3.53.1: `ALTER TABLE ... ADD COLUMN owner TEXT NOT NULL DEFAULT 'operator' CHECK
  (...)` on a STRICT table with rows gives them `operator`, and the CHECK refuses a bad value.
- **The transcript cache.** `transcripts/<decode_key>/` is derived from (content hash,
  prompt, language, owner) whenever a job is read, run or purged. For `operator` the payload
  stays the four-element list it is today, so the key is the same string, and every existing
  job finds its directory where it already is. A person's payload has five elements, so it
  can never equal the operator's.
- **Summaries, uploads, downloads and `episodes/`** are per job, per uuid, or written only by
  mail jobs (operator only). None of them change.

So step 40 needs no file migration, only the additive database migration. The test
`test_step39_data_stays_readable` (6.8) proves it from a schema-7 database built the old way.

### 2.3 Things checked in the sandbox

- **SQLite.** On 3.53.1, `NOT GLOB '*[^a-z0-9-]*'` with `length(...) BETWEEN 1 AND 32`
  refuses `Kim`, `k m`, `''`, 33 characters and `é`, and accepts `kim` and `a-b`.
  `label != 'operator'` refuses the reserved label. `GLOB` character-class negation is in
  every SQLite version CI could use.
- **Token length.** `secrets.token_urlsafe(32)` returns 43 characters.
- **Installed versions.** typer 0.29.2 (`app.add_typer` exists), starlette 1.10.0,
  fastapi 0.165.0.

### 2.4 Dead ends to avoid

- **Do not keep the owner only in a WHERE clause for dedupe.** The partial unique index on
  `dedupe_key` would then raise `IntegrityError` when two people send the same request at
  once.
- **Do not use the label as the owner.** A revoked label can be added again, and with a
  label-based owner the new holder would see the old person's kept jobs and get their
  cache hits.
- **Do not change the operator's key payloads,** either the decode key or the dedupe keys.
  Changing the decode key would make every existing `/v1` job 410 and leave orphaned
  directories. Changing the dedupe keys would break dedupe for jobs in flight during the
  upgrade.
- **Do not add a second key to `scope["state"]`.** A step 39 test pins its exact contents.
- **Do not add `owner` to the `Transcriber` protocol or to `decoded_key_for`'s signature.**
  `DecodeOptions` already flows to every caller.
- **Do not cache token lookups in the middleware.** The brief requires changes to take effect
  at once.
- **Do not log `Authorization`.** Do not log the presented credential, its hash, or a prefix
  of either, not even on a 401.

## 3. Files

| File | Change |
|---|---|
| `src/earmark/models.py` | `OPERATOR_OWNER`, `OwnerId`, `Principal`, `OPERATOR_PRINCIPAL`; `DecodeOptions.owner`; `decode_key` per owner; `Job.owner` with its rule; `decode_options()` carries the owner. |
| `src/earmark/db.py` | Migration `0008_tokens` (append only). `SCHEMA_VERSION` becomes 8. |
| `src/earmark/tokens.py` | **New.** `TokenStore` and its errors, `new_token`, `token_sha256`, `valid_label`, `TokenInfo`, `TokenLookup`, `RevokeOutcome`. Imports the standard library, `earmark.db` and `earmark.models` only. |
| `src/earmark/jobs.py` | `NewJob.owner`; owner in the dedupe keys; insert and read `owner`; `database` property; `get_owned`; `list_recent(owner=)`; `purge_group`/`mark_purged(owner=)`; closure filter; `fail_revoked_queued`, `unpurged_finished`, `running_count`. |
| `src/earmark/v1_jobs.py` | `v1_job(..., owner=)`, `purge_job(..., owner=)`; `REVOKED` text; `RevocationPurge`; `purge_owner_jobs`; `purge_revoked`. |
| `src/earmark/submission.py` | `submit_v1`, `submit_call`, `submit_summary` take `principal`; person enqueue lines end ` for <label>`. |
| `src/earmark/api/auth.py` | Person-token lookup, the 403, the principal in the scope, the 503 on a store error; `FORBIDDEN_DETAIL`, `PRINCIPAL_SCOPE_KEY`, `token_principal`, `STORE_UNAVAILABLE_DETAIL` (moved here). |
| `src/earmark/api/app.py` | Builds `TokenStore(store.database)` and passes it to the middleware; re-imports `STORE_UNAVAILABLE_DETAIL` from `auth`. |
| `src/earmark/api/v1.py` | `API_V1_VERSION = "1.3"`; every route passes the principal or the owner. |
| `src/earmark/api/routes.py` | The unversioned job routes are the operator's only. |
| `src/earmark/pipeline/runner.py` | `Pipeline.purge_revoked()`. |
| `src/earmark/pipeline/worker.py` | Calls `purge_revoked()` after `requeue_stale` and after each job. |
| `src/earmark/cli.py` | The `token` group (`add`, `rotate`, `revoke`, `list`); local `jobs` and `transcript` are the operator's only. |
| `contract/api-v1.md` | Version 1.3 (4.11). |
| `tests/api_v1_examples.py` | `STEP39_EXAMPLES` frozen; the new examples `whoami-person` and `forbidden`. |
| `tests/v1_env.py` | `V1Env.person(label) -> dict[str, str]`, the headers of a new person token (6.0). |
| `tests/test_tokens.py` | **New.** `TokenStore` and the token format. |
| `tests/test_jobs_owners.py` | **New.** Owners in the store: dedupe, closure, revocation queries, golden keys. |
| `tests/test_api_v1_people.py` | **New.** The acceptance tests over HTTP with two people and the operator. |
| `tests/test_cli_token.py` | **New.** `earmark token`. |
| `tests/test_worker.py`, `tests/test_leaks.py`, `tests/test_db.py`, `tests/test_models.py` | New tests (section 6). Existing tests unchanged, except `test_db`'s schema-version pins (8.7). |
| `tests/test_api_v1_calls.py`, `tests/test_api_v1_contract.py` | Only the `1.2` pins and the contract structure (8.7). |
| `README.md` | Four CLI rows: `token add`, `token rotate`, `token revoke`, `token list`. The HTTP API paragraph keeps its routes. |
| `docs/deploy.md` | New §20.9 "A token for each person" (4.12). §20.8's whoami text reads `1.3`. |
| `docs/ARCHITECTURE.md` | Already edited by this plan (8.9). |
| `CLAUDE.md` | The secret rule lists person tokens (4.13). |
| `docs/PLAN.md` | Status row 40 → `done` (by the orchestrator, after verification). |

There are no new settings, so `Settings` and `.env.example` are unchanged.

## 4. Interfaces

### 4.1 `models.py`

```python
OPERATOR_OWNER: Final = "operator"
OPERATOR_LABEL: Final = "operator"  # api.auth re-exports it under the same name
OwnerId = Annotated[str, StringConstraints(pattern=r"^(operator|[0-9a-f]{32})$")]


@dataclass(frozen=True, slots=True)
class Principal:
    """Who a request's token belongs to: the label for logs and whoami, the owner for jobs."""

    label: str
    owner: str


OPERATOR_PRINCIPAL: Final = Principal(OPERATOR_LABEL, OPERATOR_OWNER)


class DecodeOptions(Model):
    initial_prompt: str | None = None
    language: str | None = None
    owner: OwnerId = OPERATOR_OWNER  # scopes the cache only; no engine reads it


def decode_key(content_sha256: str, options: DecodeOptions) -> str:
    """parts = ["v1", sha, initial_prompt, language]; if options.owner != OPERATOR_OWNER:
    parts.append("owner:" + options.owner). Then json.dumps(parts, ensure_ascii=False,
    separators=(",", ":")), sha256, first 20 hex. The operator's key is the step 36 key."""
```

**`Job`.**

- **The field:** `owner: OwnerId = OPERATOR_OWNER`.
- **A new validator** (or an extension of `_delivery_rules`): when `delivery == "mail"`,
  `owner` must be `operator`, else `ValueError("a mail job belongs to the operator")`.
- **`decode_options()`** returns
  `DecodeOptions(initial_prompt=..., language=..., owner=self.owner)`. It is unchanged
  otherwise, still `None` for mail and summary jobs.
- **`transcript_keys()`** is unchanged in code. It is per owner through `decode_options()`.

### 4.2 `db.py`: migration `0008_tokens`

Append one migration. Do not edit the earlier ones.

```python
Migration(
    "0008_tokens",
    (
        """
        CREATE TABLE tokens (
            seq INTEGER PRIMARY KEY,
            owner TEXT NOT NULL UNIQUE
                CHECK (length(owner) = 32 AND owner NOT GLOB '*[^0-9a-f]*'),
            label TEXT NOT NULL
                CHECK (length(label) BETWEEN 1 AND 32 AND label NOT GLOB '*[^a-z0-9-]*'
                       AND label != 'operator'),
            token_sha256 TEXT NOT NULL UNIQUE
                CHECK (length(token_sha256) = 64 AND token_sha256 NOT GLOB '*[^0-9a-f]*'),
            created_at TEXT NOT NULL,
            rotated_at TEXT,
            revoked_at TEXT,
            keep_jobs INTEGER NOT NULL DEFAULT 0 CHECK (keep_jobs IN (0, 1))
        ) STRICT
        """,
        "CREATE UNIQUE INDEX tokens_active_label ON tokens (label) WHERE revoked_at IS NULL",
        """
        ALTER TABLE jobs ADD COLUMN owner TEXT NOT NULL DEFAULT 'operator'
            CHECK (owner = 'operator' OR (length(owner) = 32 AND owner NOT GLOB '*[^0-9a-f]*'))
        """,
        "CREATE INDEX jobs_by_owner ON jobs (owner, status)",
    ),
)
```

There is no table rebuild and no foreign key: the operator has no row in `tokens`.
`SCHEMA_VERSION` becomes 8. In `docs/ARCHITECTURE.md`'s data layout the schema is 8.

### 4.3 `tokens.py` (new)

```python
TOKEN_PREFIX: Final = "earmark_"
PERSON_TOKEN_RE: Final = re.compile(r"earmark_[A-Za-z0-9_-]{43}")   # fullmatch only
LABEL_RE: Final = re.compile(r"[a-z0-9-]{1,32}")                     # fullmatch only
REVOKED_JOB_ERROR: Final = "the token was revoked"                   # v1_jobs re-exports it

LABEL_RULE: Final = "a label is 1 to 32 characters of a-z, 0-9 and '-'"
LABEL_RESERVED: Final = "'operator' is reserved for EARMARK_API_TOKEN"
LABEL_TAKEN: Final = "there is already a token labelled '{label}'; rotate or revoke it"
NO_TOKEN: Final = "no active token labelled '{label}'"
NOTHING_TO_REVOKE: Final = "no token labelled '{label}' to revoke, and no jobs of one to purge"

class TokenError(ValueError): """str(exc) is one of the texts above; never a token."""
class LabelError(TokenError): ...        # invalid or reserved
class LabelTakenError(TokenError): ...
class UnknownLabelError(TokenError): ...

def new_token() -> str:            # TOKEN_PREFIX + secrets.token_urlsafe(32)
def token_sha256(token: str) -> str:   # sha256(token.encode("utf-8", "surrogatepass")).hexdigest()
def check_label(label: str) -> str:    # returns label; LabelError(LABEL_RESERVED) for "operator",
                                       # LabelError(LABEL_RULE) unless LABEL_RE.fullmatch

@dataclass(frozen=True, slots=True)
class TokenInfo:                       # what `list` shows; no token, hash or owner id
    label: str
    created_at: datetime
    rotated_at: datetime | None
    revoked_at: datetime | None
    keep_jobs: bool

@dataclass(frozen=True, slots=True)
class TokenLookup:
    principal: Principal
    revoked: bool

@dataclass(frozen=True, slots=True)
class RevokeOutcome:
    revoked_now: bool                  # an active token was revoked by this call
    purge: tuple[Principal, ...]       # owners whose jobs to purge; () with keep_jobs

class TokenStore:
    def __init__(self, db: Database, *, clock: Clock = utc_now) -> None: ...
    def add(self, label: str) -> str:
        """check_label; LabelTakenError if an unrevoked row has the label. Inserts a row with
        owner uuid.uuid4().hex, the token's hash and created_at=now. Returns the token."""
    def rotate(self, label: str) -> str:
        """check_label; UnknownLabelError unless an unrevoked row has the label. Sets a new
        token_sha256 and rotated_at=now on that row (owner unchanged). Returns the new token."""
    def revoke(self, label: str, *, keep_jobs: bool) -> RevokeOutcome:
        """check_label. In one BEGIN IMMEDIATE:
        1. the unrevoked row with the label, if any: revoked_at=now, keep_jobs=int(keep_jobs);
        2. unless keep_jobs: UPDATE tokens SET keep_jobs = 0 WHERE label = :label AND
           revoked_at IS NOT NULL RETURNING owner, label -> purge;
        3. if no row was revoked in 1 and (keep_jobs or purge is empty): UnknownLabelError
           (NO_TOKEN with keep_jobs, else NOTHING_TO_REVOKE)."""
    def list(self) -> list[TokenInfo]:     # ORDER BY label, seq
    def lookup(self, token: str) -> TokenLookup | None:
        """None unless PERSON_TOKEN_RE.fullmatch(token); else SELECT owner, label, revoked_at
        FROM tokens WHERE token_sha256 = ?. Read-only, one connection."""
    def owners_to_purge(self) -> list[Principal]:
        """Revoked rows with keep_jobs = 0 that still own a job which is not purged and not
        running: SELECT owner, label FROM tokens t WHERE revoked_at IS NOT NULL AND keep_jobs = 0
        AND EXISTS (SELECT 1 FROM jobs j WHERE j.owner = t.owner AND j.purged_at IS NULL
        AND j.status != 'running') ORDER BY seq."""
```

- Times are stored as in `jobs.py`: fixed-width UTC ISO with microseconds. Reuse `jobs`'
  helpers by moving `_to_db`/`_from_db` to a shared place, or duplicate the two one-liners.
- `revoke` needs no `UnknownLabelError` for a label that never existed and has nothing to
  purge, beyond rule 3.
- No method logs. The CLI and the middleware do the logging.

### 4.4 `jobs.py`

```python
@dataclass(frozen=True, slots=True)
class NewJob:
    ...                                   # existing fields, then
    owner: str = OPERATOR_OWNER

def _owned(parts: list[object], owner: str) -> list[object]:
    """parts unchanged for the operator; else parts + ["owner:" + owner]."""
def _v1_dedupe_key(content_sha256, initial_prompt, language, owner: str = OPERATOR_OWNER) -> str
def _summary_dedupe_key(content_sha256, owner: str = OPERATOR_OWNER) -> str
def _call_dedupe_key(near_sha, far_sha, initial_prompt, language, harmonize,
                     owner: str = OPERATOR_OWNER) -> str
# the mail key (_dedupe_key) is unchanged: a mail job is always the operator's

class JobStore:
    @property
    def database(self) -> Database: ...
    def get_owned(self, job_id: str, owner: str) -> Job | None:
        """self.get(job_id) (so subclasses that override get still apply), None unless
        job.owner == owner."""
    def list_recent(self, limit: int = 20, *, status: JobStatus | None = None,
                    owner: str | None = None) -> list[Job]:
        """owner None: every job (internal use only); else AND owner = :owner."""
    def purge_group(self, job_id: str, *, owner: str = OPERATOR_OWNER) -> PurgeGroup
    def mark_purged(self, job_id: str, *, owner: str = OPERATOR_OWNER) -> list[Job]
        # both: JobNotFoundError when row["owner"] != owner, checked right after the
        # existing "unknown or mail job" check and before the active and purged checks
    def fail_revoked_queued(self, owner: str) -> list[Job]:
        """One BEGIN IMMEDIATE: UPDATE jobs SET status = 'failed', error = :error,
        purged_at = :now, initial_prompt = NULL, dedupe_key = 'purged:' || id,
        lease_token = NULL, updated_at = :now WHERE owner = :owner AND status = 'queued'
        AND delivery = 'none' RETURNING *. error is tokens.REVOKED_JOB_ERROR."""
    def unpurged_finished(self, owner: str) -> list[Job]:
        """delivery = 'none', owner, purged_at IS NULL, status in done/failed/skipped, by seq."""
    def running_count(self, owner: str) -> int
```

- **`_validate`:** `new.owner` must fully match `operator|[0-9a-f]{32}`, else `ValueError`.
  A mail job (`delivery == "mail"`) must have `owner == OPERATOR_OWNER`, else `ValueError`.
- **`enqueue`** passes `new.owner` to each delivery-free key function and inserts `owner`.
- **`_row_to_job`** reads `owner`.
- **`_purge_closure(conn, root)`:** the candidate query gains `AND owner = :owner`, bound to
  `root.owner`.
- **The `owner` defaults are `operator` and the parameters are keyword-only.** Existing
  callers and tests keep working, and every new caller in `v1_jobs` passes the owner
  explicitly.

### 4.5 `v1_jobs.py`

```python
from earmark.tokens import REVOKED_JOB_ERROR as REVOKED_JOB_ERROR  # tokens imports no v1_jobs


def v1_job(store: JobStore, job_id: str, *, owner: str) -> Job | None:
    """None when unknown, not delivery-free, or another owner's. (owner is required.)"""


def purge_job(store, artifacts, staging, job_id: str, *, owner: str) -> Job:
    """As today; v1_job(..., owner=owner) first, so another owner's job is JobNotFoundError
    before any active or purged check; store.purge_group(job_id, owner=owner),
    store.mark_purged(job_id, owner=owner)."""


@dataclass(frozen=True, slots=True)
class RevocationPurge:
    purged: int  # finished jobs purged by this call (each named job; siblings included)
    failed_queued: int
    running: int  # left to the worker
    errors: int  # finished jobs whose files could not be deleted (OSError)


def purge_owner_jobs(
    store: JobStore, artifacts: ArtifactStore, staging: Staging, owner: str
) -> RevocationPurge:
    """1. for job in store.fail_revoked_queued(owner): staging.release(job);
    2. for job in store.unpurged_finished(owner): purge_job(..., job.id, owner=owner),
       counting each job whose purged_at it newly set; JobActiveError -> skip (it was
       requeued meanwhile; the next sweep catches it); OSError -> errors += 1, log WARNING
       "could not delete the files of job <id>: <ExcType>", go on;
    3. running = store.running_count(owner). Logs nothing else (callers log the summary)."""


def purge_revoked(
    store: JobStore, artifacts: ArtifactStore, staging: Staging, tokens: TokenStore
) -> list[tuple[Principal, RevocationPurge]]:
    """purge_owner_jobs for each of tokens.owners_to_purge()."""
```

For the `purged` count, step 2 counts the jobs whose `purged_at` was `None` before the call.
Siblings already purged by an earlier job's closure are skipped, because the loop re-reads
each job with `v1_job` and `purge_job` returns early when `purged_at` is set.

### 4.6 `submission.py`

```python
def submit_v1(self, fields, staged, /, *, principal: Principal = OPERATOR_PRINCIPAL) -> Enqueued
def submit_call(self, fields, near, far, /, *, principal: Principal = OPERATOR_PRINCIPAL) -> Enqueued
def submit_summary(self, fields, /, *, principal: Principal = OPERATOR_PRINCIPAL) -> Enqueued
```

- Each puts `owner=principal.owner` into `NewJob`.
- **The enqueue line.** Each keeps its exact enqueue line. When `principal.owner !=
  OPERATOR_OWNER`, it appends ` for <label>` after `(created=...)`, for example
  `enqueued job <id>: upload of 64 bytes, no delivery (created=True) for alex`.
- The mail submissions (`submit_url`, `submit_upload`) are unchanged: only the operator
  reaches them.

### 4.7 `api/auth.py`

```python
FORBIDDEN_DETAIL: Final = "this token may use only the /v1 API"
STORE_UNAVAILABLE_DETAIL: Final = "the job store is unavailable; try again shortly"  # moved
PRINCIPAL_SCOPE_KEY: Final = "earmark.principal"
OPERATOR_LABEL  # re-exported from models
TOKEN_LABEL_STATE  # unchanged

def token_principal(request: Request) -> Principal | None:
    """request.scope.get(PRINCIPAL_SCOPE_KEY) if it is a Principal, else None."""

def is_v1_path(path: str) -> bool:   # path == "/v1" or path.startswith("/v1/")

class BearerAuthMiddleware:
    def __init__(self, app, *, token: SecretStr, tokens: TokenStore | None = None,
                 public_paths: frozenset[str] = PUBLIC_PATHS) -> None
```

For an `http` scope:

1. **A public path** passes through as today, with no principal and no label.
2. **The credential.**
   - No bearer credential: 401, reason `no bearer token`.
   - It matches the operator's digest: principal `OPERATOR_PRINCIPAL`, and no database is
     touched.
   - Otherwise, when `tokens` is not None, `await run_in_threadpool(tokens.lookup, cred)`.
     - A `sqlite3.Error` logs ERROR `token store error during authentication:
       <ExcType>`, with no traceback, because it could hold SQL parameters. The answer is 503
       `{"detail": STORE_UNAVAILABLE_DETAIL}` with `Retry-After: 5`, and the body is not read.
     - None: 401, reason `wrong token`.
     - Revoked: 401, reason `revoked token (<label>)`.
     - Otherwise the principal is the looked-up one.
3. **A 401** is exactly today's response: the same body, the same `WWW-Authenticate`, and the
   same log line format (`rejected %s %s from %s: %s`).
4. **The 403.** For a principal other than the operator, when `not is_v1_path(scope["path"])`,
   log WARNING `refused <METHOD> <path> from <ip>: token <label> may use only /v1` and answer
   403 `{"detail": FORBIDDEN_DETAIL}`. The answer carries no `WWW-Authenticate` and the body
   is not read.
5. **Success.** Set `scope.setdefault("state", {})[TOKEN_LABEL_STATE] = principal.label` and
   `scope[PRINCIPAL_SCOPE_KEY] = principal`, then call the app.

A `websocket` scope is handled as today: only the operator token passes, and anything else is
closed with 1008, with no database lookup.

### 4.8 `api/app.py`, `api/v1.py`, `api/routes.py`

- **`create_app`:**
  `app.add_middleware(BearerAuthMiddleware, token=token, tokens=TokenStore(store.database))`.
  It keeps `STORE_UNAVAILABLE_DETAIL` importable from `earmark.api.app`.
- **`api/v1.py`:** `API_V1_VERSION: Final = "1.3"`.
  - A helper `_principal(request) -> Principal` reads `token_principal`. When it is None
    (unreachable behind the middleware) it raises the same 401 that `whoami` raises today.
  - `transcriptions`, `calls` and `post_summary` pass `principal=...` to the intake.
  - `get_job`, `get_transcript` and `get_summary` call
    `v1_job(store, job_id, owner=principal.owner)`, so each now takes `request: Request`.
  - `delete_job` calls `purge_job(..., owner=principal.owner)`, and its `OSError` branch
    calls `v1_job(..., owner=...)`.
  - `whoami` is unchanged in code: it reads the label, which now varies.
- **`api/routes.py`:**
  - `get_job` and `get_transcript` use `store.get_owned(job_id, OPERATOR_OWNER)`.
  - `list_jobs` uses `store.list_recent(limit, status=status, owner=OPERATOR_OWNER)`.
  - Only the operator reaches these routes, because of the 403.

### 4.9 `pipeline/runner.py`, `pipeline/worker.py`

```python
class Pipeline:
    def purge_revoked(self) -> None:
        """v1_jobs.purge_revoked(self._jobs, self._artifacts, self._staging,
        TokenStore(self._jobs.database)); for each owner with any count > 0 log INFO
        "revoked token <label>: <p> job(s) purged, <q> queued job(s) failed, <r> running".
        Never raises except sqlite3.Error (the worker loop already handles it)."""
```

- **`Worker.run_once`:**
  - after the `requeue_stale` loop and before `claim_next`, call
    `self._pipeline.purge_revoked()`;
  - after a claimed job ends (the `final` path, not the shutdown `_release` path), call it
    again.

  Import `TokenStore` at module level. `tokens.py` is light.

### 4.10 `cli.py`: `earmark token`

```python
token_app = typer.Typer(name="token", no_args_is_help=True,
                        help="Issue, rotate and revoke the /v1 tokens of other people.")
app.add_typer(token_app, name="token")

@token_app.command("add")      def token_add(label: str) -> None
@token_app.command("rotate")   def token_rotate(label: str) -> None
@token_app.command("revoke")   def token_revoke(label: str,
                                  keep_jobs: Annotated[bool, typer.Option("--keep-jobs",
                                  help="Keep the person's jobs; the token still stops.")] = False)
@token_app.command("list")     def token_list() -> None
```

- **Setup.** Every subcommand loads the settings and configures logging (as the other
  commands do), then opens the store with `open_existing_job_store(settings)`. On a missing
  directory or database it prints `earmark token: <reason>; nothing was created.` to stderr,
  then one hint line,
  `  Run it where the service's database is: docker compose exec api earmark token ...`,
  and exits 1. `EARMARK_API_URL` is ignored.
- **The store.** `TokenStore(store.database)` is used; `ArtifactStore(settings.data_dir)`
  and `Staging(settings.data_dir)` only for `revoke`.
- **Errors.**
  - `LabelError` prints `earmark token: <message>` to stderr and exits 2. The rejected label
    is never echoed.
  - `LabelTakenError` and `UnknownLabelError` print the same way and exit 1. They echo the
    label, which is valid by then.
  - A `DatabaseSetupError`, `sqlite3.Error` or `OSError` on open prints
    `earmark token: cannot open the job store: <exc>` and exits 1, as `jobs` does.
- **`add`.**
  - stdout gets exactly one line, the token, and nothing else.
  - stderr gets
    `token for '<label>' added; it is shown once and earmark keeps only its hash.`
  - It logs INFO `token for <label> added`.
- **`rotate`.**
  - stdout gets exactly the new token.
  - stderr gets
    `token for '<label>' rotated; the old one no longer works, and its jobs are kept.`
  - It logs INFO `token for <label> rotated`.
- **`revoke`.**
  - It calls `tokens.revoke(label, keep_jobs=...)`, then `purge_owner_jobs` for each
    principal in `outcome.purge`.
  - stdout gets one line, built from these parts:
    - `token for '<label>' revoked` when `revoked_now`, else
      `no active token for '<label>'`;
    - then `; its jobs are kept` when `keep_jobs`, else
      `; <p> job(s) purged, <q> queued job(s) failed`;
    - plus `, <r> running job(s) will be purged when they end` when `r > 0`.
  - It logs INFO `token for <label> revoked` (or `jobs of revoked token <label> purged`) with
    the same counts.
  - With `errors > 0` it adds a stderr line
    `earmark token: could not delete the files of <n> job(s); run the command again`, and
    exits 1. The token stays revoked.
- **`list`.**
  - stdout gets a header and one row per token, newest state, ordered by label then seq.
    Columns are separated by two spaces: `LABEL  STATUS  CREATED  ROTATED  REVOKED`.
  - STATUS is `active`, `revoked`, or `revoked (jobs kept)`.
  - Times are formatted `%Y-%m-%dT%H:%M:%SZ` in UTC, and `-` when absent.
  - With no rows it prints `no tokens`.
  - It never prints a token, a hash, or an owner id.
- **Local `jobs` and `transcript`.** These use `get_owned(job_id, OPERATOR_OWNER)` and
  `list_recent(..., owner=OPERATOR_OWNER)`. A person's job id gives the existing "not found"
  output.

### 4.11 `contract/api-v1.md` 1.3

The implementer writes this text, computes the new hash, and moves the old hash into the pin
comment ("Version 1.2 (step 39) was 1a14de4a…").

- **The intro (outside the markers).** Add `Version 1.3 (step 40, 2026-11-30) added a token
  for each person, additively.`
- **§1 Authentication.** After the first sentence, add: "The token is the server's own or a
  person's (section 17). A revoked token is refused like a wrong one." The `/healthz`
  sentence stays.
- **§2, the dedupe paragraph.** "A request identical to one **of the same token holder's**
  that is queued, running, …". After "which reuses the cached transcript when the audio and
  options match", add "and the token holder is the same".
- **§3.** Read §3 and apply the same change to its dedupe sentence.
- **§5.** "The answer is 404 for an id this API did not create, **or one created with another
  person's token (section 17)**, …"
- **§9, "Shared transcripts".** "The transcript is shared by every job **of the same token
  holder** with the same audio, …". After the Calls bullet, add a bullet: "**Other
  people.** A job is never shared with another token holder's, and deleting one never touches
  another person's job."
- **§10, the table.**
  - The 401 row's "When" becomes `Any route, no, wrong or revoked token`.
  - The 404 row's "When" becomes `Unknown job, a job this API did not create, or another
    token holder's job`.
  - Add a row after the 401:
    `| 403 | \`this token may use only the /v1 API\` | A person's token on any route outside
    /v1 except /healthz |`
- **§12.**
  - The whoami example becomes `{ "label": "operator", "api_version": "1.3" }`.
  - Add `<!-- api-v1-example:whoami-person -->`, `{ "label": "alex", "api_version": "1.3" }`,
    introduced by "`GET /v1/whoami` with a person's token labelled `alex`:".
  - Add `<!-- api-v1-example:forbidden -->`,
    `{ "detail": "this token may use only the /v1 API" }`, introduced by "`GET /jobs` with a
    person's token, 403:".
- **§16.**
  - `label` names the token's holder: `operator` for the server's token, otherwise the label
    the operator gave the person's token (1 to 32 characters of `a-z`, `0-9` and `-`). A
    client must not assume either.
  - `api_version` reads `"1.3"`.
- **A new §17, "Tokens for each person".** Its prose covers these points:
  - **Issuing.** The operator can give each person a token of their own. A client treats it
    as an opaque bearer token: the same header, the same 401.
  - **Ownership.** Every job belongs to the token holder whose token created it. With any
    other token (the server's own included), `GET /v1/jobs/{id}`, its transcript, its
    summary and `DELETE` answer 404 `job not found`, exactly as for an id that does not
    exist.
  - **Dedupe and caches.** Dedupe (sections 2, 3 and 13) and shared transcripts (section 9)
    apply within one token holder's jobs. Two people sending the same audio each get their
    own job, and each is transcribed. Neither can tell, from any answer or its timing,
    whether the other sent it.
  - **Rotation.** A rotated token stops working at once. The new token sees the same jobs.
  - **Revocation.** A revoked token is 401 `missing or invalid API token`. Its jobs are then
    deleted, finished jobs as `DELETE` deletes them and queued ones failed with
    `the token was revoked`, unless the operator kept them. Either way no token can reach
    them again.
  - **Scope.** A person's token may use `/v1` only. Every other route except `/healthz`
    answers 403 `this token may use only the /v1 API`.
  - **`whoami`** answers the token's own label (section 16).
- **§18 Revisions** (was §17). Add:
  "- **1.3** (step 40, 2026-11-30): a token for each person: ownership and the 404 for another
  holder's job, per-person dedupe and transcripts, rotation and revocation, the 403 outside
  `/v1`, `whoami`'s label. Additive."

### 4.12 `docs/deploy.md` §20.9 "A token for each person" (implementer writes)

Use placeholders only: `alex` as the label, `spark.example.com` and `127.0.0.1` as hosts, no
real token.

- **Issuing.** `docker compose exec api earmark token add alex`. Under systemd, run it as the
  service user with the service's environment: `sudo -u earmark ... earmark token add alex`.
  The token is printed once and earmark keeps only its hash, so a lost token is rotated, not
  recovered.
- **Giving it to someone safely.**
  - Hand it over end-to-end encrypted, or in person: for example AirDrop to their device, or
    a message in an end-to-end encrypted app that you delete afterwards.
  - Never send it by email or SMS, and never paste it into a shared document.
  - The person pastes it into the app, which keeps it in the device's Keychain.
  - Avoid keeping it in shell history or a file. Clear the terminal afterwards.
  - Their device also needs the WireGuard profile of §6.1.2.
- **Rotating.** `earmark token rotate alex`, then give the new token to its holder. The old
  one stops at once and the jobs stay.
- **Revoking.**
  - `earmark token revoke alex` stops the token and deletes alex's jobs.
  - Running jobs are deleted by the worker when they end.
  - `--keep-jobs` keeps them on disk, unreachable through any token.
  - Running `revoke alex` again later deletes kept jobs.
  - A revoked label can be added again, as a new token that cannot see the old jobs.
- **Listing.** `earmark token list` shows labels, status and times, never a token.
- **What a person token can do.** `/v1` only: anything else is 403. Only its holder's jobs
  are visible to it. The operator's token cannot see them either, on `/v1` or on the
  unversioned routes.
- **What it does not hide.** Whoever administers the host can read `EARMARK_DATA_DIR`: every
  job row and every transcript. A remote ASR server, if configured, receives everyone's audio.
- **§20.8.** Its whoami example reads `1.3`. Add that a person's token answers its own label.

### 4.13 `CLAUDE.md`

- **The "Never log or print a secret" rule.** After the OAuth items, add: "and from step 40
  the person tokens of `/v1` (`earmark_…`), their hashes, and any part of either; `earmark
  token add` and `rotate` print a token once, to stdout, and nowhere else".
- **The "Recipients and instructions must not leak" `/v1` sentence.** Add "(step 40) logs
  name a person by their token's label".
- **"`/v1` is a contract".** Mention 1.3 and per-person tokens in one clause.

## 5. Behaviour and edge cases

### 5.1 Authentication order

The middleware checks, in order:

1. a public path;
2. no credential (401);
3. the operator token;
4. the format check: a credential that does not fully match `PERSON_TOKEN_RE` is a wrong
   token (401) with no database read;
5. the lookup: a `sqlite3.Error` is 503;
6. unknown (401) or revoked (401);
7. a person token outside `/v1` (403);
8. success.

So a wrong token on an unversioned route is 401, not 403, and an unknown path outside `/v1`
with a person token is 403. The body is never read before step 8.

### 5.2 The 404 is identical

Another owner's job goes through exactly the code path of an unknown id. `v1_job` returns
None and the route raises `HTTPException(404, JOB_NOT_FOUND)`. That holds for `GET`,
transcript (any `format`), summary, and `DELETE`, and for `DELETE` it holds before the 409
for an active job and before the purged check. A test compares status, body bytes and the
full header list of both answers.

### 5.3 Caches and dedupe never cross owners

- Transcript keys differ by owner (4.1), so person B's identical upload misses A's cache and
  is transcribed: the fake's `computed` goes from 1 to 2. Calls get two channel
  transcriptions per person.
- A summary job is never cached, but its dedupe key is per owner, so B gets a new job.
- Inside one owner, step 36 to 39 behaviour is unchanged: a repeat after the window reuses
  the transcript, and section 9's closure runs.
- The closure filter `AND owner = :owner` means A's `DELETE` leaves B's job, transcript and
  staged file in place.

### 5.4 Rotation

- `rotate` updates the hash in one statement. A request in flight that was already
  authenticated with the old token completes. The next request with the old token is 401
  (`wrong token`: its hash is gone).
- `whoami` with the new token answers the same label, and `GET` on the old jobs works.

### 5.5 Revocation

- **The token.** Revoked rows keep their hash, so a revoked token is recognised and logged as
  `revoked token (<label>)`, and still answers 401 with the standard body.
- **A finished job** is purged through `purge_job` with the owner, with files first. Its
  closure can purge siblings of the same owner, and the loop skips them.
- **A queued job** is failed with `the token was revoked` and purged in one update, which
  sets `purged_at` and clears the prompt and dedupe key. Its staged files, one or two for a
  call, or the JSON for a summary, are removed by `staging.release(job)`.
- **A running job** is left alone. When it ends (`done`, `failed` or `skipped`), the worker's
  post-job sweep purges it, its transcript files included. If it was requeued (a transient
  failure, or `requeue_stale`), the next sweep fails and purges it as a queued job.
- **A race.** A request authenticated just before the revocation can enqueue just after it.
  The worker's pre-claim sweep fails and purges that job before any claim.
- **`--keep-jobs`.**
  - The token stops and every job stays as it is, including a running job that finishes
    later.
  - No token can reach them: the owner id has no active row, and a re-added label gets a new
    owner id.
- **Purging after `--keep-jobs`.** `revoke <label>` without `--keep-jobs`, on a label with
  no active token, sets `keep_jobs = 0` on all its revoked rows and purges their jobs.
- **Errors.** An `OSError` while deleting files is counted. The CLI exits 1 and asks for a
  rerun, and the worker retries on its next poll, logging a WARNING with the exception type
  only. `DELETE` from the API and the sweep may race on the same job. Both are idempotent, and
  a lost race surfaces as a counted error that the next sweep clears.
- **Mail jobs** are never touched: they are the operator's.

### 5.6 The operator

- `EARMARK_API_TOKEN` is the principal `("operator", "operator")`.
- **On `/v1`** it sees only jobs with owner `operator`, which are all jobs made before step 40.
- **On the unversioned routes** it sees only owner `operator` (8.2). Every mail job is the
  operator's, so those routes are unchanged for mail.
- **It cannot be added, rotated, revoked or listed:** `operator` is refused as a label, and
  `list` does not show it.

### 5.7 Logs

These are the exact forms:

- **The middleware:**
  - `rejected GET /v1/jobs/<id> from 10.0.0.2: revoked token (alex)` (WARNING);
  - `refused GET /jobs from 10.0.0.2: token alex may use only /v1` (WARNING);
  - `token store error during authentication: OperationalError` (ERROR).
- **Intake:** the existing lines, plus ` for alex` for a person.
- **The worker:** `revoked token alex: 3 job(s) purged, 1 queued job(s) failed, 0 running`.
  It logs nothing when all counts are 0.
- **The CLI:** `token for alex added|rotated|revoked`, and the revoke counts.

No line may contain a token, any part of one, or its hash, and no line contains an owner id
either. Owner ids are not secret, but logs name people by their label.

### 5.8 Things that do not change

- `JobView` and `V1JobView` gain no fields, and responses never carry an owner id or a label,
  except the label in `whoami`.
- `active_upload_files`, the startup sweeps, `requeue_stale` and `claim_next` cover all
  owners.
- The ASR profile, the transcript files' contents, and remote ASR requests are unchanged.

## 6. Tests

### 6.0 Fixtures and helpers

No recorded fixtures are needed. Everything runs on the fakes, with generated audio
(`tests/multipart_helpers.audio`, `tests/wav_helpers`).

- **`tests/v1_env.py`.** Add `V1Env.person(label: str) -> dict[str, str]`. It calls
  `TokenStore(self.jobs.database).add(label)` and returns
  `{"Authorization": f"Bearer {token}"}`. It also needs `V1Env.post(..., headers=None)` and
  `transcript(..., headers=None)`, or the tests pass `headers=` to `client` calls directly.
  The default client headers stay the operator's.
- **Calls.** `tests/calls_env.py` needs the same helper if the call tests use `CallEnv`:
  either a shared function `person_headers(jobs, label)`, or `CallEnv` built on `V1Env`.
- **Summaries.** `tests/summary_env.py` likewise, for the summary cases.

### 6.1 "Two person tokens and the operator token, against the fakes"

All of these are in `tests/test_api_v1_people.py`.

- **"Each sees only its own jobs, and the 404 bodies for another person's job and for an
  unknown id are identical."**
  - `test_each_token_sees_only_its_own_jobs`: alex, sam and the operator each submit a
    transcription. The worker runs them all. Each token `GET`s all three ids: 200 for its
    own, 404 for the others.
  - `test_other_persons_job_is_byte_identical_to_unknown`: for `GET /v1/jobs/{id}`,
    `/transcript`, `/transcript?format=text`, `/summary` and `DELETE`, the answer to sam for
    alex's job equals the answer to sam for a fresh `uuid4().hex`. It compares
    `status_code`, `content`, and `sorted(headers.items())`. A second case uses a queued job
    of alex's, with no worker run, for `DELETE` (404, not 409).
  - `test_operator_is_one_person_on_v1`: the operator gets 404 on alex's job, and alex gets
    404 on the operator's job.
- **"Identical uploads from two people make two jobs and two transcriptions."**
  - `test_identical_uploads_make_two_jobs_and_two_transcriptions`: alex and sam post the
    same bytes, prompt and language. The answers have different `job_id`s. After running,
    `fakes.transcriber.computed == 2`, and the two decode keys
    (`decode_key(sha, DecodeOptions(owner=...))` for each owner id) both exist on disk and
    differ.
  - A repeat by alex inside the window returns alex's job (per-person dedupe holds).
  - `test_identical_calls_and_summaries_per_person`: the same call from two people makes two
    jobs, and the far and near transcriptions run for each (`computed` grows by 2 per
    person). The same summary from two people makes two summary jobs.
- **"One person's DELETE leaves the other's job readable."**
  - `test_delete_leaves_the_other_persons_job`: alex and sam send the same audio and both
    finish. alex `DELETE`s. Sam's job has `purged_at` null, its transcript is 200, and its
    `transcripts/<key>/` exists.
  - The same test with a call on alex's side and a transcription on sam's that shares the
    near audio.

### 6.2 "`rotate` stops the old token and keeps the jobs; `revoke` gives 401 and purges as stated (finished, queued and running cases); `--keep-jobs` keeps them."

In `tests/test_api_v1_people.py`, through `TokenStore` and `v1_jobs.purge_owner_jobs`, the
functions the CLI calls:

- **`test_rotate_stops_old_token_keeps_jobs`.** Before rotation alex has a job. After, the
  old token gets 401, the new one gets 200 on the job and `whoami` answers `alex`.
- **`test_revoke_answers_401_like_a_wrong_token`.** After revocation the response's status,
  body and `WWW-Authenticate` equal those for a random wrong token, on `/v1/whoami` and on a
  job route.
- **`test_revoke_purges_finished_jobs`.** Two finished jobs of alex's: a transcription and a
  call. After revocation both are `purged_at` set (checked through `store.get`), their
  `transcripts/` dirs are gone, and the operator's and sam's jobs with the same audio are
  intact.
- **`test_revoke_fails_queued_jobs`.** alex has a queued transcription, a queued call and a
  queued summary. After revocation each is `failed`, has `error == "the token was revoked"`,
  has `purged_at` set and `initial_prompt` None, and its staged files are gone from
  `uploads/`. A worker run afterwards claims nothing of alex's.
- **`test_revoke_purges_a_running_job_when_it_ends`.** A `BlockingTranscriber` hook revokes
  alex during the transcription (callback: `TokenStore.revoke` and `purge_owner_jobs`, which
  reports `running == 1`). After `worker.run_once()` returns, the job is `done` and purged,
  and its transcript directory is gone.
- **`test_revoke_keep_jobs_keeps_them`.** With `--keep-jobs` the token is 401, and the jobs
  and their files remain. A later `revoke` of the same label without `--keep-jobs` purges
  them.
- **`test_readded_label_cannot_reach_old_jobs`.** alex revoked with `--keep-jobs`, then
  `add alex` again. The new token gets 404 on the old job. An identical upload with the new
  token is a new job and a new transcription (`computed` grows).
- **`test_token_changes_need_no_restart`.**
  - A token added after `create_app` works on the next request.
  - A token revoked while the app runs gets 401 on the next request.
  - The worker built before the token existed purges the revoked owner's job on its next
    `run_once`.

In `tests/test_worker.py`:

- **`test_worker_sweeps_a_job_enqueued_after_revocation`.** Enqueue a job for an owner whose
  token is revoked, directly through `JobStore.enqueue` to simulate the race. `run_once`
  claims nothing. The job is failed with `the token was revoked` and purged, and its staged
  file is gone.
- **`test_worker_sweeps_a_requeued_stale_job`.** A running job of a revoked owner with a
  stale heartbeat: `requeue_stale` puts it back in the queue, and the sweep in the same
  `run_once` fails and purges it.

### 6.3 "A person token gets 403 on every unversioned route, and `/healthz` needs no token."

In `tests/test_api_v1_people.py`:

- **`test_person_token_403_on_every_unversioned_route`.** Iterate
  `build_router(...).routes` (`APIRoute`s whose path does not start with `/v1` and is not
  `/healthz`). For each method, send a request with alex's token, with `{}` filled in by a
  random id. Each answer is 403 with exactly `{"detail": "this token may use only the /v1
  API"}`. A `/nonexistent` path is 403 too.
  - The route set must be non-empty and include `POST /transcriptions`, `GET /jobs`,
    `GET /jobs/{id}` and `GET /jobs/{id}/transcript`, so the test cannot pass vacuously.
- **`test_403_reads_no_body`.** With `call_asgi` and a `receive` that fails the test if it is
  called, `POST /transcriptions` with a person token is 403.
- **`test_healthz_needs_no_token`.** `/healthz` answers 200 with no token. With alex's token
  it is 200 too.
- **`test_person_token_on_v1_routes_is_not_403`.** `/v1/whoami` is 200 and an unknown
  `/v1/x` is 404.
- **`test_whoami_person_label`.** It answers `{"label": "alex", "api_version": "1.3"}` with
  `Cache-Control: no-store`. The operator gets `operator`.
- **`test_auth_store_error_is_503`.** A `TokenStore` whose `lookup` raises
  `sqlite3.OperationalError` gives a person token 503 with `Retry-After: 5` and the standard
  detail. The operator token still gets 200 on `/v1/whoami`.
- **`test_wrong_and_malformed_tokens_never_touch_the_store`.** A token without the prefix,
  or of the wrong length, gives 401 with `lookup` not called. A spy counts the calls.

### 6.4 "The `earmark token` commands are tested, including the reserved label, an invalid label, a duplicate, and `list` showing no secret."

In `tests/test_cli_token.py`, with `CliRunner` (mix_stderr=False, or the repo's existing
stderr pattern) and a data directory made by `open_job_store`:

- **`test_add_prints_only_the_token`.** stdout is exactly one line that matches
  `earmark_[A-Za-z0-9_-]{43}\n`. stderr has the "shown once" text and no token. The database
  file's bytes do not contain the token. `TokenStore.lookup(token)` finds `alex`.
- **`test_add_reserved_label`.** `operator` exits 2 with the reserved text, and nothing is
  inserted.
- **`test_add_invalid_labels`.** Parametrized over `"Alex"`, `"a b"`, `"a_b"`, `""`,
  `"x" * 33`, `"é"` and `"a\n"`. Each exits 2 with `LABEL_RULE`, the label is not echoed in
  the output, and nothing is inserted. A 32-character label and `"a-1"` succeed.
- **`test_add_duplicate`.** A second `add alex` exits 1 with `LABEL_TAKEN`. After
  `revoke alex`, `add alex` succeeds.
- **`test_rotate`.** It prints a different token. The old token's lookup is None, the new
  one has the same owner, and `rotate nobody` exits 1.
- **`test_revoke_outputs`.**
  - It prints the counts line.
  - `revoke --keep-jobs` on an unknown label exits 1.
  - `revoke` on a label with nothing to do exits 1 with `NOTHING_TO_REVOKE`.
  - `revoke` after `--keep-jobs` purges and exits 0.
- **`test_revoke_reports_delete_errors`.** Make one transcript dir's file unremovable, either
  by monkeypatching `ArtifactStore.remove_decoded` to raise `PermissionError`. The command
  exits 1 with the rerun message, and the token is still revoked.
- **`test_list_shows_no_secret`.**
  - After `add`, `rotate`, `add sam`, `revoke sam`, the output has a header, `alex  active`
    and `sam  revoked`.
  - It contains neither token, no hash (`token_sha256` of each), and no owner id read from
    the table.
  - An empty store prints `no tokens`.
- **`test_token_needs_an_existing_database`.**
  - With a missing data directory, and again with a missing database, every subcommand exits
    1, says nothing was created, and creates neither.
  - With `EARMARK_API_URL` set, `add` still works on the local database and makes no HTTP
    call. `httpx2` is not imported, or a transport spy shows it is unused.
- **The README rows:** `test_readme_commands_cover_cli`, which already exists, covers them.

### 6.5 "The marked-values test shows no token, no part of one, and no hash in any log, error or output except the one `add` or `rotate` print."

In `tests/test_leaks.py`, `test_person_tokens_leak_nothing(tmp_path, log_stream)`:

1. **Issue the tokens.** Through the CLI (`CliRunner`) on a v1 env's data directory,
   `token add alex`, then `token rotate alex`. Keep both tokens. They are the only stdout
   lines that may contain them.
2. **Drive every path.** With the old token, one request (401). With the new token:
   - submit a transcription, a call and a summary;
   - `GET` each, its transcript or summary, and `whoami`;
   - one unversioned route (403) and a request on another person's job id (404);
   - `DELETE`;
   - run the worker.
3. **Revoke.** `token revoke alex` with a queued job pending, then a request with the
   revoked token (401), and a worker run.
4. **Collect.** The searched text is:
   - the log stream;
   - every response's body and headers;
   - each job's `error` and `warnings` (`store.get`);
   - every CLI stdout and stderr, except the two token lines, which are checked to be
     exactly the token;
   - `token list` output.
5. **Search** for each of:
   - both full tokens;
   - every 8-character window of each token's 43-character random part;
   - each token's `token_sha256` hex, and its first 16 characters.

   None may be found.
6. **Assert the labels.** `"for alex"` appears in the enqueue lines, `"revoked token
   (alex)"` in the 401 line, and `"token alex may use only /v1"` in the 403 line.
7. **No owner id in logs.** The owner id, read from the table, is not in the log stream.

### 6.6 "`EARMARK_API_TOKEN` alone behaves exactly as before, and the existing `/v1` tests pass unchanged."

- **The whole existing suite passes,** with only the edits listed in 8.7.
- **`test_operator_keys_are_unchanged`** (`tests/test_jobs_owners.py`).
  - `_v1_dedupe_key`, `_summary_dedupe_key` and `_call_dedupe_key` with the default owner
    equal the values computed inline in the test from the step 36, 37 and 39 formulas
    (`hashlib.sha256(json.dumps([...]))`).
  - `decode_key(SHA, DecodeOptions())` is still `"d42fe62736ec2972c0de"`; the existing test
    covers this.
- **`test_person_keys_differ`.** For an owner `"a" * 32`, each key differs from the
  operator's and from owner `"b" * 32`'s. `_validate` refuses a mail job with a person owner
  and an owner that is not `operator` or 32 hex.
- **`test_unversioned_routes_hide_person_jobs`.**
  - alex submits a `/v1` job. With the operator token, `GET /jobs` does not list it, and
    `GET /jobs/{id}` and `GET /jobs/{id}/transcript` are 404 `job not found`.
  - The operator's own `/v1` job is still listed, with the step 36 behaviour.
  - Local `earmark jobs` and `earmark transcript <id>` (no `EARMARK_API_URL`) also hide it.

### 6.7 "The contract text, pin and examples are updated together, and the 1.1 and 1.2 examples still hold."

- **`tests/api_v1_examples.py`.**
  - `EXAMPLE_NAMES` gains `whoami-person` and `forbidden`.
  - `build_examples` creates alex's token with `TokenStore(...).add("alex")` in the call
    examples' env, after the existing examples, so their ids and times are unchanged. With
    it, `GET /v1/whoami` gives `whoami-person` and `GET /jobs` gives `forbidden`.
  - Add `STEP39_EXAMPLES`, the five call examples and `whoami` exactly as the 1.2 contract
    shows them. The contract's current call blocks and whoami are copied verbatim, so the
    whoami copy holds `"1.2"`.
- **`test_api_v1_step39_examples_still_hold`.** Every `STEP39_EXAMPLES` entry equals the
  current one, except that `whoami`'s `api_version` is `API_V1_VERSION` and every other
  field of it is equal. `step36` and `step37` stay as they are.
- **The existing contract tests**, updated per 8.7:
  - `test_api_v1_contract_is_pinned` (new hash);
  - `test_api_v1_example_matches`, which is parametrized and covers the new names;
  - `test_api_v1_examples_are_all_in_the_contract`;
  - `test_api_v1_error_table_matches`, where `_code_messages` gains `FORBIDDEN_DETAIL`;
  - `test_api_v1_error_statuses`, where `FORBIDDEN_DETAIL` is 403;
  - `test_api_v1_sections_are_numbered_in_order`, now `range(1, 19)`;
  - `test_api_v1_revisions_listed`, now split at `## 18.` with `**1.3** (step 40`;
  - `test_api_v1_version_stated`, now `1.3`.
- **`test_api_v1_person_tokens_stated`** (new). §17's flattened text contains `job not
  found`, `403`, `this token may use only the /v1 API`, `missing or invalid API token`,
  `the token was revoked`, `rotated` and `/healthz`. §10 has the 403 row.

### 6.8 Criteria this plan adds

- **`test_step39_data_stays_readable`** (`tests/test_db.py` or
  `tests/test_api_v1_people.py`). It proves no file migration is needed.
  - Build a database with `open_database(path, migrations=MIGRATIONS[:7])`, and insert one
    finished `/v1` transcription row and one finished call row with raw SQL. Copy the column
    list from migration 0007. These are step 39 rows, with no owner.
  - Write their transcripts with `ArtifactStore.write_decoded` under keys computed inline
    with the old formula (`hashlib`, not `decode_key`).
  - Open the database through `create_app` with all migrations. The operator token's
    `GET /v1/jobs/{id}/transcript` is 200 for both, and the rows read back with
    `owner == "operator"`.
  - `DELETE` removes exactly those directories.
- **`test_migration_0008`** (`tests/test_db.py`). The schema version is 8.
  - Every existing row has `owner = 'operator'`.
  - The `tokens` CHECKs refuse a bad owner, a bad label, `operator`, and a bad hash.
  - `tokens_active_label` refuses two unrevoked rows with one label and allows a revoked
    and an unrevoked one.
  - `jobs.owner`'s CHECK refuses `"x"`.
- **`test_purge_closure_stays_within_owner`** (`tests/test_jobs_owners.py`). An operator
  transcription, alex's with the same key inputs, and alex's call sharing it. `purge_group`
  of alex's call includes alex's transcription and not the operator's.
  `mark_purged(id, owner="b"*32)` on alex's job raises `JobNotFoundError`, even when the job
  is queued (not `JobActiveError`).
- **`test_fail_revoked_queued_and_queries`** (`tests/test_jobs_owners.py`).
  - `fail_revoked_queued` touches only that owner's queued delivery-free jobs.
  - `unpurged_finished` and `running_count` filter by owner.
  - `TokenStore.owners_to_purge` lists a revoked, non-kept owner only while it has
    non-running unpurged jobs.
- **`tests/test_tokens.py`.**
  - `new_token()` is 51 characters, matches `PERSON_TOKEN_RE`, and 1000 draws are distinct.
  - `token_sha256` is the hex sha256.
  - `add`, `rotate`, `revoke` and `list` follow 4.3, including `RevokeOutcome` for every
    case of rule 3.
  - `lookup` returns None for a malformed token without opening a connection (spy on
    `Database.connect`).
  - Owner ids come from `earmark.tokens.uuid`, not `earmark.jobs.uuid`.
- **`test_person_enqueue_log_line`** (`tests/test_leaks.py`). A person's transcription line
  is `enqueued job <id>: upload of 64 bytes, no delivery (created=True) for alex`. The
  existing operator test stays unchanged.

## 7. Verification

Use a scratch TMPDIR. Never run `pytest -m network`.

```bash
export TMPDIR=$(mktemp -d)   # or a directory under ~/.cache; remove it at the end
make check
uv run pytest tests/test_api_v1_people.py tests/test_tokens.py tests/test_jobs_owners.py \
  tests/test_cli_token.py -q
uv run pytest tests/test_leaks.py -k "person or token or whoami or enqueue" -q
uv run pytest tests/test_api_v1_contract.py tests/test_api_v1_calls.py tests/test_db.py -q
uv run pytest tests/test_worker.py -k "revok or sweep" -q
git diff --stat main -- tests/ | cat   # only the files 8.7 names change among existing tests
```

**A local smoke run** on the fakes, with no network and placeholders only:

```bash
demo=$(mktemp -d)
export EARMARK_API_TOKEN=demo-token EARMARK_ALLOWED_RECIPIENTS=you@example.org \
  EARMARK_DATA_DIR="$demo/data" EARMARK_RESOLVER_BACKEND=fake EARMARK_FETCH_BACKEND=fake \
  EARMARK_YOUTUBE_BACKEND=fake EARMARK_ASR_BACKEND=fake EARMARK_MAIL_BACKEND=fake \
  EARMARK_NOTIFY_BACKEND=fake EARMARK_LLM_BACKEND=fake EARMARK_PORT=8799
uv run earmark token list          # exit 1: no database yet; nothing created
uv run earmark worker --once       # creates and migrates the database
alex=$(uv run earmark token add alex)   # stdout is only the token
uv run earmark token list          # alex active; no token in the output
uv run earmark serve > "$demo/serve.log" 2>&1 & pid=$!; sleep 2
curl -s -H "Authorization: Bearer $alex" http://127.0.0.1:8799/v1/whoami      # alex, 1.3
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $alex" \
  http://127.0.0.1:8799/jobs                                                  # 403
printf 'ID3' > "$demo/a.mp3"; head -c 61 /dev/zero >> "$demo/a.mp3"
job=$(curl -s -H "Authorization: Bearer $alex" -F "file=@$demo/a.mp3;type=audio/mpeg" \
  http://127.0.0.1:8799/v1/transcriptions | python3 -c 'import json,sys;print(json.load(sys.stdin)["job_id"])')
curl -s -H "Authorization: Bearer demo-token" http://127.0.0.1:8799/v1/jobs/$job   # 404
uv run earmark worker --once
uv run earmark token revoke alex   # "... 1 job(s) purged ..."
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $alex" \
  http://127.0.0.1:8799/v1/whoami                                             # 401
kill $pid; ! grep -F "$alex" "$demo/serve.log"; ! grep -F "${alex:8:16}" "$demo/serve.log"
rm -rf "$demo" "$TMPDIR"
```

Remove any `pytest-of-*` directories created under the scratch TMPDIR.

**What cannot be verified here.** The compose form
`docker compose exec api earmark token add <label>` needs Docker, which is not in this
sandbox; the operator runs it on the Spark. No GPU path changes in this step.

## 8. Deviations

### 8.1 Owner ids, not labels, own jobs

The brief says "every `/v1` job belongs to the token that created it", says "a revoked label
can be added again; its old jobs stay unreachable", and has `rotate` keep the jobs. A label
cannot satisfy the first two together, and the token's hash cannot satisfy the third. An
opaque owner id per token row, kept across `rotate` and new on a re-add, satisfies all three.
The operator's owner id is the literal `operator`, which keeps existing rows and cache keys
valid.

### 8.2 The unversioned routes and local CLI show the operator's jobs only

The brief says "unversioned jobs are the operator's, as today". It also says nothing a person
does can be observed from another person's token, the operator's included on `/v1`. Today's
unversioned `GET /jobs` lists every job, `/v1` ones included, with `episode_key`, times,
status and results. Left alone, it would show the operator every person's activity and reveal
identical audio across people. The plan therefore filters those routes, and the local CLI
for consistency, to owner `operator`. With `EARMARK_API_TOKEN` alone every job is the
operator's, so behaviour is unchanged.

### 8.3 Revocation specifics

- **Queued jobs are also marked purged.** That clears the stored prompt and the dedupe key,
  as the brief's "the person's jobs are purged" implies.
- **"Purged when it ends" uses the worker's sweep.** The worker runs it on each poll and
  after each job, so a running job is purged right after it ends, with no signal between
  processes.
- **`revoke` on a label with no active token purges that label's revoked jobs.** This covers
  a purge that a disk error interrupted, and the purge of jobs kept earlier.

### 8.4 Token format

The brief says "256 random bits with a fixed, recognisable prefix". The plan picks
`earmark_` and `token_urlsafe(32)`. The middleware uses the format to skip the database for
anything that cannot be a person token.

### 8.5 Where the label is logged

The brief says logs carry the label. The plan adds it where a person is the subject of a line:
enqueue, 403, the 401 for a revoked token, revocation, and the token commands. Operator lines
stay byte-identical, so the existing log tests, `test_v1_enqueue_log_line` among them, pass
unchanged. The worker's per-job lines keep only the job id: the worker would need an extra
lookup per line, and the enqueue line already ties the id to a label.

### 8.6 `earmark token` and the database

The brief says it runs on the Spark, inside the container under compose. The plan requires an
existing database and ignores client mode, so the command cannot issue tokens into a database
that no server reads.

### 8.7 Existing tests that change

The brief makes the contract 1.3, so these tests move with it, and no other existing test
changes:

- **`tests/test_api_v1_calls.py`:** the two `"1.2"` assertions in the whoami tests become
  `"1.3"`. `test_auth_sets_operator_label` is unchanged.
- **`tests/test_api_v1_contract.py`:**
  - the hash, `API_V1_SHA256`, with the 1.2 hash moved into the comment;
  - `test_api_v1_revisions_listed`, now `## 18.` with the 1.3 row;
  - `test_api_v1_sections_are_numbered_in_order`, now `range(1, 19)`;
  - `test_api_v1_version_stated`, now `1.3`;
  - `_code_messages` and the status map, which gain `FORBIDDEN_DETAIL`.
- **`tests/test_db.py`:** the pins `SCHEMA_VERSION == 7` (lines 353, 577 and 725 today) and
  `MIGRATIONS[-1].name == "0007_calls"` (line 578) become 8 and `"0008_tokens"`.
  `tests/test_jobs_calls.py::test_migration_0007_keeps_rows` is unchanged.

### 8.8 What the token store does not protect

The data directory and database are readable by the host's administrator, and a remote ASR
server receives everyone's audio. The brief's privacy rule is about tokens, not the host. The
deploy doc and the architecture say so plainly.

### 8.9 Changes made to `docs/ARCHITECTURE.md` by this plan

- **"Decisions", the State row:** job owners, and the token hashes and labels.
- **"Module layout":** `tokens.py`; `v1_jobs.py`'s owner check, `purge_owner_jobs` and
  `purge_revoked`.
- **"Domain models":**
  - `DecodeOptions.owner`;
  - `decode_key` per owner, with the operator's key unchanged;
  - `Principal`;
  - `Job.owner` and the step 40 bullet.
- **"Jobs":**
  - the dedupe keys per owner;
  - the purge closure within one owner;
  - a new "Owners and revocation" bullet: migration `0008_tokens`, the `tokens` table, and
    the revocation purge and worker sweep.
- **"Data layout":** schema 8, and per-owner `transcripts/<decode_key>/` with the
  operator's keys unchanged.
- **"HTTP API":**
  - a "Person tokens" paragraph (the middleware's order, the 403, the 503, the scope keys);
  - the `whoami` row at `"1.3"`;
  - an "Ownership" bullet;
  - the unversioned routes showing the operator's jobs only.
- **"Security":**
  - a "The token store" bullet;
  - "Secrets" lists person tokens.

## 9. Out of scope

- Quotas, rate limits, a job listing on `/v1`, self-service token management, and token
  expiry. The brief rules them out or does not ask for them.
- An HTTP route for managing tokens: the CLI on the Spark is the only way.
- Showing the owner or label in `JobView`, `V1JobView`, or `earmark jobs`.
- A `doctor` check on tokens.
- The earshot apps, the Keychain and WireGuard setup on the devices, which live outside this
  repo.
- CLI client-mode support for person tokens. The CLI's client mode uses the unversioned
  routes, which a person token cannot reach.
- Re-keying the operator's existing cache under an owner-suffixed key, which is never needed
  (2.2).
