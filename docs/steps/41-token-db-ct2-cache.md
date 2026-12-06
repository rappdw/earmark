# Step 41: Token commands never make a database; CTranslate2 build cached

Brief: `docs/PLAN.md`, "Step 41". Depends on step 40 (`docs/steps/40-person-tokens.md`), step
26 (`docs/steps/26-gpu-image.md`) and step 34 (`open_existing_job_store`).

## 1. Outcome

- `earmark token add|rotate|revoke|list` with no `EARMARK_DATA_DIR/earmark.db` exit 1, create
  nothing, and print a message naming the absolute database path, the setting, and the
  compose form of the same command (`docker compose run --rm worker token add dan`), which
  never carries a token.
- With a database, each of the four writes `database: <absolute path>` to stderr before it
  acts. Everything else is step 40's behaviour; stdout is unchanged (the token alone for
  `add` and `rotate`).
- `Dockerfile.gpu` has five stages, `uv`, `devel`, `ct2`, `build`, `runtime`. `ct2` compiles
  CTranslate2 and builds its wheel from the shared `devel` base and copies nothing from the
  build context. A change under `src/` or to `pyproject.toml`/`uv.lock` no longer rebuilds
  it. The swap is still the last uv command, in `build`.
- `docs/deploy.md` §7 and §20.9 and `docs/runbook-spark.md` phase 10 document the container
  form, the new message, an optional alias, how to remove a stray host `data/`, and what now
  rebuilds CTranslate2. `docs/ARCHITECTURE.md` is updated (already done by this plan; §9).

## 2. Findings

### 2.1 The "never create" half is already true in the step 40 code

I checked before planning. `_token_store_or_exit` in `src/earmark/cli.py` calls
`jobs.open_existing_job_store`, which raises `MissingDatabaseError` when the data directory
or `earmark.db` is missing, before anything is opened. I ran it in an empty scratch
directory with a clean environment:

```
$ earmark token add dan
earmark token: EARMARK_DATA_DIR (/…/w/data) does not exist; nothing was created.
  Run it where the service's database is: docker compose exec api earmark token ...
exit=1        # and the directory stayed empty
$ mkdir data && earmark token list
earmark token: there is no job database in EARMARK_DATA_DIR (/…/w/data); nothing was created.
exit=1        # data/ stayed empty
```

So the operator's host must already have had a `./data/earmark.db`. A bare `earmark submit`
creates one (by design), and so did `earmark jobs` before step 34. `docs/deploy.md` §19.3
already warns about that file. The step 40 code wrote the token into that existing stray
database, and nothing told the operator which database it was. **The part of this step that
would have caught the incident is the new `database:` line on stderr, plus the docs on the
stray `data/`.** The missing-database message is reworded as the brief asks. The guard
itself does not change. See §10 for the decision this raises.

### 2.2 Where the step 40 tests constrain the order of output

`tests/test_cli_token.py::test_add_invalid_labels` asserts that the rejected label is not in
stderr. Its labels include `Alex`, `a b`, `a_b` and `é`. pytest names `tmp_path` after the
parametrised test id, e.g. `…/test_add_invalid_labels_a_b_0/`, so the absolute database path
contains `a_b`, `Alex` or `é`. **If the `database:` line were printed before the label check,
that unchanged step 40 test would fail.** So for `add`, `rotate` and `revoke` the CLI calls
`tokens.check_label(label)` first (exit 2, as now) and prints the `database:` line only after
it passes. `TokenStore.add/rotate/revoke` already call `check_label` first, so calling it in
the CLI changes no behaviour.

### 2.3 Docker and BuildKit behaviour (docs.docker.com, read 2026-12-06)

- **Cache invalidation** (`/build/cache/invalidation/`): COPY and ADD, and RUN with a bind
  mount, are invalidated by the metadata of the files they read. A RUN is not invalidated
  between builds unless its instruction, its parent layer or an ARG it sees changes. A stage
  with no COPY or ADD from the context and no `RUN --mount=type=bind` from the context does
  not depend on the context. The page implies this but does not state it, so the
  structural test enforces those three conditions.
- **ARG and the cache** (Dockerfile reference, "Impact on build caching"): a changed ARG value
  causes a cache miss at its first use in a stage, not at its definition. A global ARG
  (before the first FROM) must be redeclared with a bare `ARG NAME` inside a stage before
  that stage can use it. So `CT2_VERSION`/`CUDA_ARCH` are declared in `ct2` (and
  `CT2_VERSION` in `runtime`, for the check), and **not** in `build`.
- **Garbage collection** (`/build/cache/garbage-collection/`): the build cache is
  garbage-collected. On Docker Desktop the default `defaultKeepStorage` is 20 GB. Docker
  Engine has its own defaults, configurable under `builder.gc` in `daemon.json`. The CUDA
  devel base alone is about 6 GB, so GC or `docker builder prune` can evict the compiled
  layers. The docs say so. That is a cache miss, not a fault.
- **`docker compose run`** (`/reference/cli/docker/compose/run/`): usage `docker compose run
  [OPTIONS] SERVICE [COMMAND] [ARGS...]`. A given COMMAND overrides the service's `command`.
  Because the image's ENTRYPOINT is `earmark`, `docker compose run --rm worker token add dan`
  runs `earmark token add dan`. `--rm` removes the container. `worker` has no `depends_on`,
  so nothing else starts. The page does not say how arguments that start with `-` are passed
  after SERVICE, so the hint never relies on it (§5.1).
- `docker build --check` was **not** run here: there is no Docker in the sandbox. CI's
  `container.yml` runs `docker build --check -f Dockerfile.gpu .` on push. The new stages use
  only forms the file already uses: `FROM … AS lowercase`, ENV `key=value`, no heredocs, and
  `$CT2_VERSION` only where declared. `test_gpu_dockerfile_check_friendly` keeps guarding
  this.

### 2.4 Dead ends

- **Two literal `FROM nvidia/cuda:…-devel… AS ct2` / `AS build` chains** with duplicated apt
  and Python installs: BuildKit would dedupe the identical layers, but the text duplicates,
  and a drift between the two Pythons would break the wheel. Use one `devel` stage (§9).
- **`RUN --mount=type=bind,from=ct2,…` for the swap** instead of COPY: it works in BuildKit,
  but the existing static tests and helpers reason about COPY lines. A COPY of a ~10 MB
  wheel into a non-shipped stage costs nothing. Use COPY.
- **Keeping `ARG CT2_VERSION` in `build`**: it no longer needs it, because the wheel is
  matched by glob, and dropping it keeps a version bump from invalidating `build` except
  through the copied wheel.
- **Detecting Docker from the CLI**: rejected in the brief. Do not add it.

## 3. Files

| File | Change |
|---|---|
| `src/earmark/cli.py` | New missing-database message and compose hint; the `database:` line; label check before it; `RUN_IN_API_HINT` removed. |
| `Dockerfile.gpu` | `devel` and `ct2` stages; `build` copies the wheel and swaps; runtime copies the libs from `ct2`; header comment. |
| `tests/dockerfile_helpers.py` | `stage_bases()` and `stage_chain()` helpers (§4.3). |
| `tests/test_deploy_gpu.py` | Existing tests adapted to the new stages; new structural tests (§6). |
| `tests/test_cli_token.py` | The missing-database test replaced; new database-line tests. |
| `tests/test_leaks.py` | One new marked-values test for the missing-database path. |
| `tests/test_docs.py` | New needles for §7, §20.9 and runbook phase 10. |
| `docs/deploy.md` | §7.1 build cache note, §7.3 step 1 comment, §20.9 container form, message, alias, stray `data/`. |
| `docs/runbook-spark.md` | Phase 10: token commands, alias, stray `data/`, the cached rebuild. |
| `docs/ARCHITECTURE.md` | Done by this plan (§9). The implementer checks it and does not redo it. |

Nothing under `plugins/`, `contract/` or `CLAUDE.md` changes. No dependency is added.

## 4. Interfaces

### 4.1 `src/earmark/cli.py`

Constants (replace `RUN_IN_API_HINT`):

```python
NO_TOKEN_DATABASE: Final = (
    "earmark token: no earmark database at {path} (EARMARK_DATA_DIR); nothing was created."
)
TOKEN_COMPOSE_HINT: Final = (
    "  Under docker compose, run it in the worker container: docker compose run --rm worker "
    "token {args}"
)
TOKEN_NATIVE_HINT: Final = (
    "  On a native install, run it as the service's user with the service's EARMARK_DATA_DIR."
)
TOKEN_DATABASE_LINE: Final = "database: {path}"
LABEL_PLACEHOLDER: Final = "<label>"
```

Functions:

```python
def token_hint_args(command: str, label: str | None = None, *, keep_jobs: bool = False) -> str:
    """The user's subcommand and arguments, safe to print: e.g. 'add dan',
    'revoke dan --keep-jobs', 'list'. A label that does not fullmatch tokens.LABEL_RE, or that
    starts with '-', becomes '<label>'; so no token (which has '_' and capitals) and no shell
    or option text is ever repeated."""


def _token_store_or_exit(
    command: str, *, label: str | None = None, keep_jobs: bool = False
) -> tuple[Settings, "JobStore"]: ...


def _say_database(store: "JobStore") -> None:
    """typer.echo(TOKEN_DATABASE_LINE.format(path=store.database.path.absolute()), err=True)"""
```

`_token_store_or_exit` order:

1. `settings = _load_or_exit()`; `configure_logging(...)`, as now.
2. `path = database_path(settings.data_dir).absolute()`. If `not path.is_file()`: write three
   lines to stderr, `NO_TOKEN_DATABASE.format(path=path)`,
   `TOKEN_COMPOSE_HINT.format(args=token_hint_args(command, label, keep_jobs=keep_jobs))` and
   `TOKEN_NATIVE_HINT`, then `raise typer.Exit(code=1)`. Nothing has been opened.
3. Otherwise `open_existing_job_store(settings)`. Catch `MissingDatabaseError` (the file went
   away in between) and print the same three lines with exit 1. Catch
   `(DatabaseSetupError, sqlite3.Error, OSError)` as now ("cannot open the job store").

Each command:

- `add LABEL`, `rotate LABEL`: `_token_store_or_exit(cmd, label=label)`, then
  `check_label(label)` (a `LabelError` goes to `_token_error_exit`, exit 2), then
  `_say_database(store)`, then step 40's body unchanged.
- `revoke LABEL [--keep-jobs]`: the same, with `keep_jobs=keep_jobs` passed to the store
  opener for the hint.
- `list`: `_token_store_or_exit("list")`, then `_say_database(store)`, then step 40's body.

`token_hint_args` examples, which must hold exactly:

| argv after `earmark` | hint `{args}` |
|---|---|
| `token add dan` | `add dan` |
| `token rotate dan` | `rotate dan` |
| `token revoke dan` | `revoke dan` |
| `token revoke dan --keep-jobs` | `revoke dan --keep-jobs` |
| `token list` | `list` |
| `token add operator` | `add operator` (valid shape; the reserved check is not this message's job) |
| `token add earmark_<43>` | `add <label>` |
| `token add "a b"`, `Alex`, `""`, `-- -x` | `add <label>` |

### 4.2 Output, exactly

No database, `earmark token revoke dan --keep-jobs`, cwd `/home/op/earmark`:

```
earmark token: no earmark database at /home/op/earmark/data/earmark.db (EARMARK_DATA_DIR); nothing was created.
  Under docker compose, run it in the worker container: docker compose run --rm worker token revoke dan --keep-jobs
  On a native install, run it as the service's user with the service's EARMARK_DATA_DIR.
```

stdout is empty. Exit 1.

With a database, in the container, `earmark token add dan`:

```
stdout: earmark_<43 chars>
stderr: database: /data/earmark.db
        token for 'dan' added; it is shown once and earmark keeps only its hash.
```

(Log lines may follow on stderr at the configured level.)

### 4.3 `tests/dockerfile_helpers.py`

```python
def stage_bases(text: str) -> dict[str, str]:
    """Each named stage -> the image or stage its FROM names."""


def stage_chain(text: str, stage: str) -> list[str]:
    """The named stages from the first internal ancestor down to ``stage``, e.g.
    stage_chain(gpu, "ct2") == ["devel", "ct2"]. Stops at an external image."""
```

### 4.4 `Dockerfile.gpu`, target text

The header comment gets one more sentence. The digests, the ENV block, the apt line, the
cmake flags, the runtime stage's user setup, the checks and the tail stay byte for byte.
Only the stage boundaries and the lines named here move.

```dockerfile
ARG CT2_VERSION=v4.9.0
ARG CUDA_ARCH=121

FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b6…a7d AS uv

# The CUDA devel base with uv, the build tools and the uv-managed Python. ct2 and build both
# start here, so the wheel is built with the very interpreter the venv uses.
FROM nvidia/cuda:12.9.1-cudnn-devel-ubuntu24.04@sha256:a2e1…067 AS devel
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    …unchanged…
RUN apt-get update \
 && …unchanged…
RUN uv python install 3.13.18

# CTranslate2 with CUDA, and its Python wheel. Reads nothing from the build context, so only
# the base, uv, Python, CT2_VERSION and CUDA_ARCH rebuild it; a source change does not.
FROM devel AS ct2
ARG CT2_VERSION
ARG CUDA_ARCH
RUN --mount=type=cache,target=/root/.cache/uv \
    git clone --depth 1 --branch "${CT2_VERSION}" --recursive https://github.com/OpenNMT/CTranslate2 /tmp/ct2 \
 && cmake -S /tmp/ct2 -B /tmp/ct2/build \
      …the same flags, unchanged… \
 && cmake --build /tmp/ct2/build -j"$(nproc)" --target install \
 && uv venv /opt/ct2-build \
 && uv pip install --python /opt/ct2-build/bin/python -r /tmp/ct2/python/install_requirements.txt \
 && CTRANSLATE2_ROOT=/opt/ctranslate2 uv build --wheel --no-build-isolation \
      --python /opt/ct2-build/bin/python --out-dir /opt/ct2-wheel /tmp/ct2/python \
 && rm -rf /tmp/ct2 /opt/ct2-build

FROM devel AS build
WORKDIR /src
COPY pyproject.toml uv.lock .python-version README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --extra transcribe --extra youtube
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --extra transcribe --extra youtube
COPY --from=ct2 /opt/ct2-wheel /tmp/ct2-wheel
# The swap is the last uv command in this file: a later `uv sync` or `uv run` would put the
# locked CPU-only PyPI wheel back.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python --no-deps --reinstall /tmp/ct2-wheel/ctranslate2-*.whl

FROM nvidia/cuda:12.9.1-cudnn-runtime-ubuntu24.04@sha256:d02c…802 AS runtime
…unchanged up to the copies…
COPY --from=build /opt/python /opt/python
COPY --from=ct2 /opt/ctranslate2/lib /opt/ctranslate2/lib
COPY --from=build /app/.venv /app/.venv
…build-time check, YouTube check, ENV, WORKDIR, USER, EXPOSE, ENTRYPOINT, CMD unchanged…
```

Rules:

- The swap RUN holds only the `uv pip install … --reinstall …` command. Nothing after the
  wheel path.
- There is no ARG in `build` or `devel`.
- No uv appears after the swap line, and none in `runtime`.
- `ct2` has no `/app/.venv` and no `uv sync`.

## 5. Behaviour and edge cases

### 5.1 Token commands

- **The check is `is_file()` on `database_path(data_dir)`**, before any open. A missing
  directory, a missing file, a directory named `earmark.db`, a dangling symlink, or a path
  that cannot be stat'ed all give the same message. Python 3.13's `Path.is_file` returns
  False on these errors, and nothing is created in any of these cases. A `data/` that holds
  only a stray `earmark.db-wal` or `-shm` is still "no database" and stays untouched.
- **One message for both cases** (no directory, or no file). Step 34's two `NO_DATA_DIR` /
  `NO_DATABASE` texts stay for `jobs` and `transcript`, which are unchanged.
- **The path is absolute** (`Path.absolute()`, not `resolve()`, as step 34 does). On the host
  it shows the cwd that the default `./data` was relative to. In the container it is
  `/data/earmark.db`. The brief's example shows a relative path, but its "e.g." leaves room;
  the absolute path is the more useful one.
- **The label check before the `database:` line** (§2.2): an invalid label gives exit 2,
  `LABEL_RULE` or `LABEL_RESERVED`, and no `database:` line. A taken label, an unknown label,
  or a revoke with nothing to purge gets the `database:` line first, then the step 40
  message. That is the incident's case: "label taken", now with the database named.
- **The order without a database:** the database check comes first, then the label. With no
  database and an invalid label, the exit is 1 and the hint says `<label>`; there is no
  label error. The brief says "first check".
- **The hint never carries a token:** a label is repeated only if it fullmatches `LABEL_RE`
  and does not start with `-`. A token has `_` and capitals, so it can never pass. Nothing
  from the environment (`EARMARK_API_TOKEN`, `EARMARK_API_URL`) appears.
- **`EARMARK_API_URL` stays ignored** by the token commands, as in step 40 (no HTTP client is
  imported).
- **stdout:** `add`/`rotate` print only the token line. `revoke` prints its one summary line,
  and `list` its table or `no tokens`, as in step 40. The `database:` line always goes to
  stderr.
- **Exit codes:** no database → 1; invalid label → 2; the rest as in step 40.
- **Nothing is logged** for the `database:` line. It is `typer.echo(..., err=True)`, like the
  other user-facing lines.
- `serve`, `worker`, `submit` (local), `jobs`, `transcript`, `doctor`: unchanged.

### 5.2 The image

- **What a source change rebuilds:** `build` from `COPY src` onward (the second `uv sync`, the
  wheel copy and the swap), then `runtime` from `COPY --from=build /app/.venv` onward, which
  includes both build-time checks. The `ct2` stage stays cached.
- **What a `pyproject.toml`/`uv.lock` change rebuilds:** `build` from its first COPY. `ct2`
  stays cached.
- **What rebuilds `ct2`:** a new `CT2_VERSION` or `CUDA_ARCH`, a change to the devel digest,
  the uv image, the ENV block, the apt line or the Python version, `--no-cache`, or an
  evicted cache (GC, `docker builder prune`).
- **The first build after this change compiles CTranslate2 once more.** The `ct2` RUN now has
  `devel` as its parent, not the old `build` layers, so it is a new cache entry. The docs say
  so, so the operator does not read it as a failure.
- **The swap's wheel glob** (`ctranslate2-*.whl`) matches exactly one wheel: `/opt/ct2-wheel`
  is fresh in `ct2`. If the uv build ever produced two, `uv pip install` would fail loudly,
  which is acceptable.
- **The build log's `-- CUDA architectures: 121`** appears only when `ct2` actually builds.
  On a cached build it shows as `CACHED`. Smoke step 1's comment says so.
- **Python parity:** both `ct2` and `build` get `/opt/python` from the same `devel` layer, so
  the wheel's `cp313` ABI and the venv's interpreter are the same build. `runtime` copies
  `/opt/python` from `build`.

## 6. Tests

All tests run offline. No fixtures to obtain: Dockerfile tests read text, and the CLI tests
use `tmp_path` (the autouse conftest fixture already `chdir`s there and isolates the
environment).

### 6.1 Brief acceptance → tests

| Acceptance (brief) | Tests |
|---|---|
| No database: each of `add/rotate/revoke/list` exits non-zero, prints path, setting and compose form, and leaves the data dir exactly as it was, not creating it when absent | `test_cli_token.py::test_token_without_database_creates_nothing` (parametrised: 4 commands × 3 layouts: no `data/`; empty `data/`; `data/` with `earmark.db-wal`, `earmark.db-shm` and `staging/x`). It snapshots `tmp_path` recursively (relative path, type, size, `st_mtime_ns`) before and after, asserts it is equal, exit 1, stdout `""`, and the three stderr lines exactly (§4.2) with `(tmp_path/"data"/"earmark.db").absolute()`. `EARMARK_API_URL`/`EARMARK_API_TOKEN` are set, as in the step 40 test it replaces. `test_token_without_database_hint_repeats_command` covers each row of §4.1's table except the token row. `test_token_without_database_names_configured_dir` (`EARMARK_DATA_DIR=elsewhere/d`): the message names `(tmp_path/"elsewhere/d/earmark.db")` and `elsewhere` is not created. |
| Hint never contains a token | `test_token_without_database_hint_never_has_a_token`: label = `tokens.new_token()`, for `add`, `rotate`, `revoke`. stderr contains `token add <label>` (etc.) and neither the token nor any 8-character window of its random part. Also in §6.2's leaks test. |
| Existing database: step 40 token tests pass unchanged | All of `tests/test_cli_token.py` except `test_token_needs_an_existing_database`, which is replaced by the tests above because its assertion on `docker compose exec api earmark token` is the text this step changes. No other step 40 test is edited. |
| Each command names the database on stderr; stdout only the token for `add`/`rotate` | `test_token_commands_name_the_database` (parametrised over the four commands, with the `data` fixture and `alex` added first where needed). stderr lines contain `f"database: {(data/'earmark.db').absolute()}"` exactly once. For `add`/`rotate`, `TOKEN_LINE.fullmatch(stdout)`. For `revoke`/`list`, `"database:" not in stdout`, and stdout equals what step 40's tests expect. `test_token_taken_label_names_the_database`: a second `add alex` gives exit 1, `LABEL_TAKEN` and the `database:` line. `test_token_invalid_label_has_no_database_line`: `add Alex` gives exit 2 and no `database:` in stderr. |
| Marked-values: no token, part, or hash anywhere but the one print | `test_leaks.py::test_person_tokens_leak_nothing` passes unchanged; its collected stderr now includes the `database:` lines. New `test_leaks.py::test_token_missing_database_leaks_nothing` (§6.2). |
| `Dockerfile.gpu` structure: CT2 stage has no COPY from the context; swap after the last `uv sync`; nothing after the swap runs `uv sync`/`uv run` | `test_deploy_gpu.py::test_gpu_ct2_stage_reads_no_context` (for every stage in `stage_chain(TEXT, "ct2")`: no `ADD`; every `COPY` has `--from=uv`; no `RUN` with `type=bind`; the only ARGs are bare `ARG CT2_VERSION` and `ARG CUDA_ARCH`, in `ct2`). Existing `test_gpu_swap_after_sync`, `test_gpu_swap_is_last_uv_command`, `test_gpu_no_uv_after_swap` and `test_gpu_runtime_has_no_uv` are kept as they are. New `test_gpu_nothing_after_swap_syncs`: no line after the swap matches `\buv\s+(sync|run)\b`, which the brief names explicitly. |
| Existing Dockerfile tests pass | `tests/test_deploy.py` unchanged and passing. `tests/test_deploy_gpu.py` adapted as in §6.3; each keeps its intent. |
| CI `docker build --check` passes | Not runnable here. `test_gpu_dockerfile_check_friendly` is kept, and the verifier confirms CI's `container.yml` after push (§8). |
| Spark cache across a source change, and the GPU smoke | Operator only. The docs say so (§7.1 note); no test claims it. |
| `make check` passes | §7. |

### 6.2 Criteria added by this plan

- `test_gpu_stages`: `[s for _, s in froms(TEXT)] == ["uv", "devel", "ct2", "build",
  "runtime"]`. `stage_bases` gives `devel` → the cuda devel image, `ct2` → `devel`, `build` →
  `devel`, and `runtime` → the cuda runtime image.
- `test_gpu_ct2_builds_library_and_wheel`: `_configure()` and the `uv build --wheel` RUN are
  both in `stage_lines(TEXT, "ct2")`. The RUN has `--out-dir /opt/ct2-wheel` and `rm -rf
  /tmp/ct2 /opt/ct2-build`. No line of the `ct2` chain contains `/app/.venv` or `uv sync`.
- `test_gpu_build_stage_takes_the_wheel`: `COPY --from=ct2 /opt/ct2-wheel /tmp/ct2-wheel` is
  in BUILD, after the last `uv sync` line and before the swap. BUILD has no `ARG` line and no
  `git clone`/`cmake`.
- `test_gpu_runtime_copies`: RUNTIME's COPY lines are exactly `COPY --from=build /opt/python
  /opt/python`, `COPY --from=ct2 /opt/ctranslate2/lib /opt/ctranslate2/lib` and `COPY
  --from=build /app/.venv /app/.venv`.
- `test_token_missing_database_leaks_nothing` (in `test_leaks.py`): with `EARMARK_API_TOKEN`
  set to a marked value and no database, run each command with a `new_token()` as the label
  (and `list`), with the log stream at DEBUG. Neither the token, any 8-char window of it,
  its SHA-256 (full or 16-char prefix), nor the marked API token appears in stdout, stderr or
  the logs.
- Docs tests in `tests/test_docs.py`:
  - `test_deploy_doc_person_tokens` gains needles: `docker compose run --rm worker token add
    alex`, `database: /data/earmark.db`, `no earmark database at`, `alias earmark='docker
    compose -f`, `fresh worker container`, `earmark_data`. It keeps `docker compose exec api`
    (§7.3 of the docs keeps that form as an equivalent).
  - New `test_deploy_doc_gpu_build_cache`: §7 (`section(deploy, "## 7. ")`) contains
    `CT2_VERSION`, `CUDA_ARCH`, `--no-cache`, `docker builder prune` and `once more`, and says
    it is unconfirmed on the Spark (needle `not yet confirmed`).
  - New `test_runbook_tokens_through_container`: Phase 10 contains `docker compose run --rm
    worker token`, `alias earmark=` and `deploy.md#209-a-token-for-each-person`.
    `test_runbook_phases_end_in_checks` must still pass (one `**Check:**`, no `###` after it).

### 6.3 Existing GPU tests to adapt (keep the intent)

New module constant: `CT2 = stage_lines(TEXT, "ct2")`.

- `test_gpu_cuda_arch_from_build_arg`: `BUILD.index("ARG CUDA_ARCH")` becomes
  `CT2.index(...) < CT2.index(configure)`.
- `test_gpu_ct2_version_matches_lock`: `"ARG CT2_VERSION" in CT2` and in `RUNTIME`, ordered
  before `_configure()` in CT2. The global default stays checked in the lines before the
  first FROM. Use `LINES[: LINES.index(first FROM)]` in place of `BUILD[0]` wherever the
  "before the first stage" slice is meant; after the change `BUILD[0]` is no longer the first
  FROM.
- `test_gpu_uv_pip_installs`: two RUNs. The build-venv install is the only `uv pip install`
  in CT2, and the swap is the only one in BUILD, with the exact strings as today. The
  "no `ctranslate2==`" check stays.
- `test_gpu_bindings_build`: look in the `ct2` RUN (the one containing `cmake -S`) for
  `uv venv /opt/ct2-build` before `-r …install_requirements.txt` before `uv build`, and
  `--out-dir /opt/ct2-wheel`. Drop the `uv build` before `--reinstall` same-RUN assertion;
  the textual order across stages is covered by `test_gpu_build_stage_takes_the_wheel`.
- `test_gpu_build_time_check`, `test_gpu_youtube_build_time_check`: "copies" means
  `COPY --from=build` or `COPY --from=ct2` (3 lines).
- `test_gpu_cuda_bases`: cuda stages are `["devel", "runtime"]`; the full stage list is as in
  `test_gpu_stages`.
- `test_gpu_runtime_libs`: `/opt/ctranslate2/lib` comes from `ct2`, the other two from
  `build`.
- Unchanged: `test_gpu_cmake_flags`, `_licence_note`, `_attribution`, `_no_pip`,
  `_python_matches_cpu_image`, `_venv_from_lock`, `_swap_after_sync`,
  `_swap_is_last_uv_command`, `_no_uv_after_swap`, `_runtime_has_no_uv`, `_images_pinned`
  (still 3 external images), `_no_own_dockerignore`, `_header_points_at_smoke_test`,
  `_dockerfile_check_friendly`.

## 7. Docs content (for the implementer)

### 7.1 `docs/deploy.md` §7.1, one new bullet under "Notes"

> **The build cache.** CTranslate2 is compiled in its own stage (`ct2`), which reads nothing
> from the checkout. After a `git pull` that changes only earmark's code or its locked
> dependencies, `docker compose build` rebuilds only the light layers: the venv sync, the
> swap, and the runtime copies and checks. A new `CT2_VERSION` or `CUDA_ARCH`, a new base
> image or uv image, `--no-cache`, or a pruned build cache (`docker builder prune`, or
> BuildKit's garbage collection, which can evict the large CUDA layers) compiles it again.
> The first build after this change (step 41) compiles it once more. That a source change
> reuses the cached compile is not yet confirmed on the Spark; check it the first time by
> watching for `CACHED` on the `ct2` step.

### 7.2 §7.3 smoke step 1

Change the comment to say that the `-- CUDA architectures: 121` line shows when CTranslate2 is
compiled, and that a cached build shows the step as `CACHED`. Keep every needle of
`test_deploy_doc_gpu_smoke`.

### 7.3 §20.9 "A token for each person"

- The main block becomes `docker compose run --rm worker token add alex`. Then one sentence:
  `docker compose exec api earmark token add alex` does the same while the API runs, because
  both containers share the `data` volume. Keep the systemd `sudo -u earmark` sentence.
- Each command first writes the database it used to stderr, e.g. `database:
  /data/earmark.db`. Check it.
- **Run on the host by mistake.** A bare `earmark token …` on the host looks for
  `./data/earmark.db` (relative to the current directory). Without one, it stops with the
  message from §4.2, quoted with a generic path, and creates nothing.
- **A stray `data/` on the host.** An earlier host command (`earmark submit`, or `earmark jobs`
  before step 34) may have created `./data/earmark.db` in the checkout. Under compose, the
  service's data is the `earmark_data` volume (`docker volume ls`), not that directory. The
  `database:` line names a path under the checkout, not `/data/…`. A token issued there never
  worked: issue it again in the container. To remove the stray copy, first check that
  `docker compose config` shows the services' `/data` as the `data` volume (not a bind mount
  of `./data`), then `rm -r ./data` in the checkout. On a native install `./data` may be the
  real data (§19.3); do not delete it.
- **An optional alias on the Spark:**
  ```bash
  alias earmark='docker compose -f /path/to/earmark/compose.yaml run --rm worker'
  ```
  Caveats: every `earmark` then starts a fresh worker container, on the GPU image, and takes
  a few seconds. Host files are not visible inside it. `transcript … > file` needs `-T`, so
  use the explicit `docker compose run --rm -T worker transcript …` for that. Never run `serve`
  or `worker` through it, which would start a second service. `\earmark` or `uv run earmark`
  still runs the host's copy.

Use `/path/to/earmark`, never a real home path.

### 7.4 `docs/runbook-spark.md` phase 10

Add bullets before `**Check:**`:

- After an upgrade that changes only code, `docker compose build` reuses the compiled
  CTranslate2 (deploy §7.1). Note whether the `ct2` step shows `CACHED`.
- Tokens for other people: `docker compose run --rm worker token add <label>`, with a link to
  [deploy.md section 20.9](deploy.md#209-a-token-for-each-person). Include the alias line and
  its caveat in one sentence, and the stray `./data` check-and-remove in one sentence.

Extend the Check with: `docker compose run --rm worker token list` prints `database:
/data/earmark.db` on stderr.

## 8. Verification

```bash
export TMPDIR=<a scratch dir>
uv run pytest tests/test_cli_token.py tests/test_deploy_gpu.py tests/test_deploy.py \
  tests/test_leaks.py tests/test_docs.py -q
make check
git diff --stat   # only the files of §3
```

By hand, in an empty scratch directory with a clean environment (`env -i HOME=$HOME
PATH=$PATH`), using `uv run --project <repo> --no-sync earmark …`:

- `token add dan`, `token revoke dan --keep-jobs`, `token list`: exit 1, the three lines, the
  directory still empty. Repeat with an empty `data/`.
- `token add earmark_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA`: the hint says `add <label>`.
- Make a database with `earmark submit` or by opening the store, then `token add dan`: stdout
  is the token alone, and stderr starts with `database: <abs>/data/earmark.db`.

Static checks of the Dockerfile:

- `grep -n '^FROM' Dockerfile.gpu` shows `uv`, `devel`, `ct2`, `build`, `runtime`.
- `ct2` and `devel` have no COPY except `--from=uv`.

After push, the verifier (or `/step`) confirms CI: `ci.yml` (`make check`) and
`container.yml`'s "Check Dockerfile.gpu" (`docker build --check`).

**Live smoke: the operator's, on the Spark. Not run here; do not claim it.**

1. `docker compose build worker` (the first time, it compiles once more).
2. Touch a file under `src/`, then `docker compose build worker`: the `ct2` RUN shows
   `CACHED`.
3. Smoke steps 2 and 4 of deploy §7.3.
4. `earmark token list` on the host: the new message. `docker compose run --rm worker token
   list`: `database: /data/earmark.db`.

## 9. Deviations

- **The "never create" guard already existed** (§2.1). This step rewords its message, adds the
  compose hint and the `database:` line, and documents the stray database. It does not change
  the guard.
- **A shared `devel` stage**, so `ct2` is `FROM devel`, not a second literal `FROM
  nvidia/cuda:…-devel…`. It is the same pinned image, uv and Python, as the brief requires,
  without duplicating the apt and Python layers, and it guarantees that the wheel's
  interpreter is the venv's.
- **The structural tests live in `tests/test_deploy_gpu.py`**, not `tests/test_deploy.py` as
  the brief says, because every `Dockerfile.gpu` test is there (ARCHITECTURE "What
  `tests/test_deploy.py` checks" says so). `test_deploy.py` itself does not change.
- **Existing GPU tests are adapted** (§6.3), because they name the `build` stage as the place
  where CTranslate2 is compiled. Each keeps its assertion's intent. This is unavoidable, and
  goes beyond the brief's "existing Dockerfile tests pass".
- **The replaced step 40 test** `test_token_needs_an_existing_database` asserted the old hint
  text, which the brief replaces.
- **The label check moves ahead of the `database:` line** for `add/rotate/revoke` (§2.2).
  Behaviour is unchanged, because the store did it first anyway.
- **A third message line** for native installs. The brief gives the compose form only; the
  systemd form is in §20.9 already, and the line costs nothing.
- **`docs/ARCHITECTURE.md` was edited by this plan**: the GPU image's stages, the wheel's
  origin, the runtime copies, the list of what `test_deploy_gpu.py` checks, and the CLI rule
  for `earmark token`. No contract (mail, `/v1`, request) changes.

## 10. Decision for the operator (not taken here)

The incident's cause was an existing stray database, and the guard against creating one was
already there (§2.1). This step makes the wrong database visible (`database:` on stderr) but
still writes a token into any existing `earmark.db`. If the operator wants the command to
**refuse** a likely-stray database, two options would need a decision and a later step:

- refuse when `EARMARK_DATA_DIR` is relative (the default `./data`) unless a flag is given;
- ask for confirmation when the database has no jobs and no tokens.

Neither is planned here.

## 11. Out of scope

- The CLI calling `docker compose` itself (rejected in the brief).
- Any change to `jobs`, `transcript`, `submit`, `serve`, `worker` or `doctor`.
- The CPU `Dockerfile`, `compose.yaml`, CI workflows.
- Building or running the GPU image, and confirming the cache on the Spark (the operator's).
- Step 42 (warming the summary model).
