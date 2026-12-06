# Step 42: Warm the summary model: POST /v1/summaries/warm

Planned 2026-12-06 against `impl` at `41d4468`. The brief is `docs/PLAN.md` "Step 42". The
operator gave the go for the API process to contact the model server for this route on
2026-12-06; `docs/PLAN.md` now records it.

**One change to the brief's letter, needed for its goal (section 8, D1):** the Ollama load
request also carries `options: {"num_ctx": EARMARK_LLM_CONTEXT_TOKENS}`. The brief says "only
the model". Ollama's code reloads a loaded model whenever a request's `num_ctx` differs from the
one it was loaded with, so a load without `num_ctx` would load the model at Ollama's default
context, and the summary that follows would unload and load it again: about twice the wait the
route exists to remove. Still no prompt and no `keep_alive`.

## 1. Outcome

`POST /v1/summaries/warm` exists under `/v1`, behind the same bearer middleware as every `/v1`
route. It never reads the body. With `EARMARK_LLM_BACKEND=none` it answers 503 with the existing
`SUMMARIES_OFF` text. Otherwise it answers at once 202 `{"state": "loading"}` (Ollama, and the
fake) or `{"state": "always_loaded"}` (llama-server, vLLM), with `Cache-Control: no-store`, and
creates no job, no row and no file.

For Ollama, after the answer has been sent, the API process starts one background load on a
daemon thread: `GET /api/version` (the 0.40.17 floor), then `POST /api/generate` with
`{"model": "<model>:local", "options": {"num_ctx": <context>}}`. Both go through the same
`LocalEndpoint` and `LocalNetworkBackend` the worker uses. At most one load runs per API
process. A failure is logged in earmark's own words and changes nothing else.

`whoami` answers `"1.4"`. `contract/api-v1.md` is at 1.4, with a new section 18 for the route
and Revisions moved to section 19. Its hash pin and examples are updated, and the 1.0 to 1.3
examples still hold. `docs/deploy.md` 21, `docs/ARCHITECTURE.md`, `CLAUDE.md` and `README.md`
describe the API's new outbound call.

## 2. Findings

### 2.1 Ollama's load request (checked in its source)

I read the source of the latest release **v0.40.21** (2026-12-04) and of the floor
**v0.40.17**. I fetched `server/routes.go`, `server/sched.go`, `api/types.go` and `docs/api.md`
raw from GitHub into a temp dir, read them without executing anything, and deleted them. The
newest tag is v0.40.22-rc0, which I did not read. Both versions agree on every point below.

- **An empty prompt loads the model.** `GenerateHandler` parses the model ref, looks the model
  up, then calls `scheduleRunnerForModel(ctx, m, caps, req.Options, req.KeepAlive, req.Shift)`,
  which waits until the runner is loaded. Then `if req.Prompt == ""` it answers
  `c.JSON(200, GenerateResponse{Model, CreatedAt, Done: true, DoneReason: "load"})`. That answer
  is one plain JSON object whatever `stream` says, so `LocalEndpoint._read` (which parses the
  whole body as JSON) reads it. `docs/api.md` "Load a model" documents the same thing:
  `{"model": "llama3.2"}` gives "A single JSON object".
  - The HTTP request stays open for the whole load (about 80 s for gpt-oss-120b on the Spark).
    It must therefore be read with `generation=True` (`EARMARK_LLM_TIMEOUT_SECONDS`, 3600 s by
    default). The metadata timeout is `min(60, …)`, which would cut off a slow load.
- **`:local` is honoured on `/api/generate` exactly as on `/api/chat`.** The handler calls
  `parseAndValidateModelRef(req.Model)`. A `cloud` source is proxied. For a `local` source
  whose manifest has a `RemoteHost`, the answer is 404 `model '…' not found` (routes.go line
  378 in both versions). So `ollama_model_ref(model)` is right here, and a 404 means "no local
  model".
- **Why `num_ctx` must be sent (D1).** `sched.go` `runnerRef.reloadReason`:
  - It compares the loaded runner's `Options.Runner` with the request's, and gives
    `"runner options changed"` (a reload) when they differ. `api.Runner` is `{NumCtx, NumBatch,
    NumGPU, MainGPU, UseMMap, NumThread, DraftNumPredict}`. `num_predict` is not in it.
  - When the request has no `num_ctx`, `usesAutomaticNumCtx` is true (unless
    `OLLAMA_CONTEXT_LENGTH` or the Modelfile sets one) and Ollama sizes the context itself.
  - The context is copied from the loaded runner only when **both** the runner and the request
    are auto. The worker's chat always sends `num_ctx`, so it is never auto.
  - So a warm-up without `num_ctx` loads at an automatic context, and the first summary
    (`num_ctx` 131072) reloads the model. With the same `num_ctx` the options are equal and the
    summary uses the loaded runner. `num_batch`, `num_gpu` and `use_mmap` are sent by neither
    request, so they resolve the same way for both.
- **`shift` does not matter for the load.** `launchContextShift` "ignores shift:false so that
  clients with different shift settings share a runner". A runner launched for the warm-up
  (no `shift`) serves the chat's `shift: false` without a reload; the chat enforces it per
  request. The warm-up sends no `shift` and no `truncate`.
- **Keep-alive.** With no `keep_alive`, `sessionDuration` is nil:
  - A new load uses `envconfig.KeepAlive()` (`OLLAMA_KEEP_ALIVE`).
  - On an already loaded model, `useLoadedRunner` stops the expiry timer and leaves the duration
    unchanged. When the request finishes, the timer restarts.
  - So each warm-up restarts the server's own countdown: "asks the model server to load the
    model, or to keep it loaded".
- **Concurrent use.** On a loaded runner `useLoadedRunner` only raises a refcount, so a warm-up
  while a summary is generating answers at once and takes no `OLLAMA_NUM_PARALLEL` slot. When
  two requests arrive while the model is unloaded, the scheduler loads it once.
- **The other load route.** `/api/chat` with `"messages": []` also loads (`DoneReason: "load"`).
  The brief names `/api/generate`, which is the documented load call, so the plan keeps it.

None of this was run against a real Ollama: there is no Ollama, GPU or Docker here. The
operator's check on the Spark (section 7.3) is what proves it.

### 2.2 Starlette and FastAPI (checked on the installed packages)

Installed: FastAPI 0.165.0, Starlette 1.10.0. I ran a throwaway script in the scratchpad with
the repo's `.venv` Python, without installing anything. It had a FastAPI app with one async
route taking only `request: Request`, returning
`JSONResponse(..., background=BackgroundTask(start, "x"))`, driven by a raw ASGI
`receive`/`send` with a 7000-byte body.

- `receive` was called **0** times, so the body is never read.
- The ASGI messages came in the order `http.response.start`, `http.response.body`, then the
  background function. `starlette/responses.py` `Response.__call__` sends the start and the body
  and then `await self.background()`.

So `BackgroundTask` gives a strict "after the answer was sent". Two things to avoid:

- **Do not run the load itself as the `BackgroundTask`.** The background runs inside the
  request's ASGI call. A load of 80 s (or up to the 3600 s timeout) would hold:
  - the connection's next keep-alive request;
  - uvicorn's graceful shutdown, which waits for open ASGI calls;
  - an anyio thread-pool token, for a sync task;
  - the `TestClient` call, which runs background tasks before it returns.
- **Do not use `run_in_threadpool` for the load**, for the same reason: it would hold one of
  anyio's 40 tokens for the length of the load.

The design (section 5.2) is therefore: the `BackgroundTask` calls `warmer.start(label)`, which
only takes a lock and starts a **dedicated daemon thread**, in microseconds. The thread does
the HTTP work. A daemon thread does not keep the process alive, so uvicorn's shutdown is not
delayed.

### 2.3 The code as it is

- `api/v1.py` `add_v1_routes(router, intake, *, artifacts, max_upload_bytes, summaries)`
  registers every `/v1` route on the unversioned router. `post_summary` answers 503
  `SUMMARIES_OFF` before reading the body when `summaries is None`.
- `api/app.py` `create_app(settings, *, store=None, max_upload_bytes=None)`:
  - It validates `LlmOptions.from_settings` for the three server backends, which contacts
    nothing.
  - It builds `SummaryLimits` unless the backend is `none`.
  - It has no lifespan.
- `API_V1_VERSION = "1.3"` lives in `api/v1.py`. These pin `"1.3"` and must move to `"1.4"`:
  - `tests/test_api_v1_calls.py` lines 882 and 886;
  - `tests/test_api_v1_people.py` lines 436 and 437;
  - `tests/test_docs.py` line 1760 (the `docs/deploy.md` §20.8 example);
  - `docs/deploy.md` line 1247;
  - `docs/ARCHITECTURE.md` line 1786.
- `summarize/http.py` `LocalEndpoint(options, *, transport=None, resolve=system_resolve,
  network=None, timeout_s=None)`:
  - It builds its `httpx2.Client` lazily on first use.
  - `close()` closes the client, and that closes an injected transport too, so a transport
    instance cannot be reused after `close()`. Hence the per-load transport factory in 4.2.
  - Every message it raises is earmark's own, with the host and status at most.
- `summarize/ollama.py` has these, all reusable:
  - `check_version(endpoint, reply)`;
  - `VERSION_PATH`;
  - `OLLAMA_NO_MODEL`, a `{host}` and `{model}` message.
- The private-address guard is `LocalNetworkBackend`.
  - Its messages say `refusing to send the transcript to {host}: …`. The warm-up sends no
    transcript, but the text is earmark's own and `docs/deploy.md` 21.8 already explains it, so
    it is reused as is (section 5.4).
- Import rules, pinned by tests:
  - `tests/test_factory.py::test_factory_imports_no_summarize_client` requires that importing
    `earmark.pipeline.factory` loads only `earmark.summarize` and `earmark.summarize.base`.
    `factory` imports `earmark.fakes`. So `FakeWarmer` (in `fakes.py`) may import only from
    `summarize.base`, which is where the `Warmer` protocol and `WarmState` go.
  - `summarize/options.py` must stay free of httpx2 (`test_options_module_is_light`).
  - `summarize/base.py` must stay free of httpx2, fastapi and `earmark.fetch`
    (`test_base_imports_only_light_modules`). Adding a `Protocol` and a `Literal` keeps it so.
- The API already loads httpx2 (`api/app.py` imports `earmark.fetch`), so `summarize/warm.py`
  adds no heavy import to `serve`.
- `compose.yaml` puts `api` and `worker` on the project's default network, and an `ollama`
  service in the operator's `compose.override.yaml` joins it. Route (a) therefore needs nothing
  new for the API. Route (b) gives only `worker` its `extra_hosts` today (`docs/deploy.md` line
  1485).
- Tests: `tests/llm_stub.py` `LlmStub` serves scripted replies on a unix socket.
  - `StubReply(hold=Event)` delays a reply. Every held event is set on `__exit__`, and each
    wait is capped at 10 s.
  - `stub.transport()` returns a **new** `httpx2.HTTPTransport` on each call.
  - `tests/http_helpers.py` has `StaticResolver` and `ScriptedNetwork`.
  - `tests/asgi_helpers.py` `call_asgi` counts `receive` calls.

## 3. Files

| File | Change |
|---|---|
| `src/earmark/summarize/base.py` | Add `WarmState` and the `Warmer` protocol (light). |
| `src/earmark/summarize/warm.py` | **New.** `GENERATE_PATH`, `AlwaysLoadedWarmer`, `OllamaWarmer`, `build_warmer`. |
| `src/earmark/fakes.py` | Add `FakeWarmer`. |
| `src/earmark/api/schemas.py` | Add `V1Warm`. |
| `src/earmark/api/v1.py` | `API_V1_VERSION = "1.4"`; the route; a `warmer` parameter on `build_v1_router` and `add_v1_routes`. |
| `src/earmark/api/routes.py` | `build_router(..., warmer=None)` passes it to `add_v1_routes`. |
| `src/earmark/api/app.py` | `create_app(..., warmer=None)`; builds one with `build_warmer` when none is given and the backend is not `none`. |
| `tests/test_summarize_warm.py` | **New.** `OllamaWarmer` and `build_warmer` over `LlmStub`, the guard, logs. |
| `tests/test_api_v1_warm.py` | **New.** The route: tokens, 503, states, the body, nothing created, ordering, logs. |
| `tests/asgi_helpers.py` | `call_asgi(..., on_send=None)`: a callback run for each message sent. |
| `tests/llm_stub.py` | Add `ollama_load()`, the 200 answer of a load request. |
| `tests/v1_env.py` | `v1_env(..., warmer=None)` passes it to `create_app`. |
| `tests/summary_env.py` | With `stub`, also builds the warmer over the stub (unless `warmer` is given). |
| `tests/api_v1_examples.py` | Example `summary-warm`; `STEP40_EXAMPLES` frozen. |
| `tests/test_api_v1_contract.py` | New hash, 19 sections, Revisions split at `## 19.`, version 1.4, section 18 stated, the step 40 examples still hold. |
| `tests/test_api.py` | `test_routes_are_exactly_the_kept_ones`: add the route, 14 routes. |
| `tests/test_api_v1.py` | `V1_ROUTES` gains `("POST", "/v1/summaries/warm")`. |
| `tests/test_api_v1_calls.py`, `tests/test_api_v1_people.py` | `"1.3"` becomes `"1.4"` (the version pins only). |
| `tests/test_leaks.py` | `test_warm_leaks_nothing`. |
| `tests/test_fakes.py` | `test_fake_warmer_records_labels`. |
| `tests/test_docs.py` | §21 needles and 21.11; §20.8 version; CLAUDE.md, ARCHITECTURE and README mentions. |
| `contract/api-v1.md` | 1.4: intro sentence, the 503 row, the example, section 16's version, new section 18, Revisions as section 19 with a 1.4 entry. |
| `docs/deploy.md` | 21.4 one sentence, 21.5 route (b) and its last paragraph, new 21.11, §20.8's example version. |
| `docs/ARCHITECTURE.md` | Flow, Module layout, Summarizing, HTTP API table, Security, Known risks 13. |
| `CLAUDE.md` | The service summary, and the "Summaries are local only" rule. |
| `README.md` | Route list and the `/v1` paragraph. |

No new dependency and no new setting.

## 4. Interfaces

### 4.1 `earmark/summarize/base.py` (append; keep it light)

```python
WarmState = Literal["loading", "always_loaded"]


class Warmer(Protocol):
    """Asks the model server to load the summary model. Built once per API process."""

    @property
    def state(self) -> WarmState: ...  # constant for the warmer's lifetime

    def start(self, label: str, /) -> None:
        """Start a background load unless one is in flight or none is needed. Never raises,
        never blocks on I/O: the route calls it after the answer has been sent."""
```

Import `Literal` and `Protocol` from `typing`. Nothing else is imported.

### 4.2 `earmark/summarize/warm.py` (new)

Module docstring: why it exists (the API process's one outbound call), and that it goes through
`LocalEndpoint`.

```python
GENERATE_PATH: Final = "/api/generate"
THREAD_NAME: Final = "earmark-warm"


class AlwaysLoadedWarmer:
    """llama_cpp and vllm: the server keeps its one model loaded. Contacts nothing."""

    state: Final = "always_loaded"  # typed WarmState; mypy must accept it against the protocol

    def start(self, label: str, /) -> None: ...  # does nothing


class OllamaWarmer:
    state: Final = "loading"

    def __init__(
        self,
        options: LlmOptions,  # backend == "ollama", context_tokens set
        endpoint_factory: Callable[[], LocalEndpoint],
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None: ...
    def start(self, label: str, /) -> None: ...
    def join(self, timeout: float) -> bool:
        """Wait for the load in flight, if any; True when none is left. For tests."""


def build_warmer(
    settings: Settings,
    *,
    transport: Callable[[], httpx2.BaseTransport] | None = None,  # a factory: one per load
    resolve: Resolve = system_resolve,
    network: httpcore2.NetworkBackend | None = None,
) -> Warmer | None:
    """None for none; FakeWarmer for fake; AlwaysLoadedWarmer for llama_cpp and vllm;
    OllamaWarmer for ollama. Contacts nothing. ConfigError from LlmOptions."""
```

- If `Final` class attributes do not satisfy the protocol's read-only property under mypy, use
  a plain annotated class attribute (`state: WarmState = "loading"`) or a `@property`. Either
  is acceptable. Do not loosen mypy.
- `build_warmer` for `ollama`:
  - It computes `options = LlmOptions.from_settings(settings)` once.
  - It passes `OllamaWarmer` the factory
    `lambda: LocalEndpoint(options, transport=None if transport is None else transport(),
    resolve=resolve, network=network)`.
  - Each load gets a fresh endpoint and closes it in `finally`, so no client, connection or
    transport outlives a load or is shared between threads.
- The body of the load request is exactly
  `{"model": ollama_model_ref(options.model), "options": {"num_ctx": options.context_tokens}}`.
  It has no `prompt`, `keep_alive`, `stream`, `shift`, `truncate` or `num_predict`.
- `FakeWarmer` is imported inside `build_warmer` (or at the top; `warm.py` is not imported by
  the factory).

### 4.3 `earmark/fakes.py`

```python
class FakeWarmer:
    """Answers loading and records the label of each start; contacts nothing."""

    state: WarmState = "loading"

    def __init__(self) -> None:
        self.starts: list[str] = []

    def start(self, label: str, /) -> None:
        self.starts.append(label)
```

Import `WarmState` from `earmark.summarize.base`.

### 4.4 HTTP

```
POST /v1/summaries/warm
Authorization: Bearer <operator token or person token>
(any body, any Content-Type, or none; never read)

202  {"state": "loading" | "always_loaded"}     Cache-Control: no-store
401  {"detail": "missing or invalid API token"}  (middleware; missing, wrong, revoked)
503  {"detail": "summaries are not configured on this server (EARMARK_LLM_BACKEND)"}
405  for any other method (FastAPI's default; not in the contract)
```

`api/schemas.py`:

```python
class V1Warm(ApiModel):
    state: WarmState
```

`api/v1.py`:

```python
API_V1_VERSION: Final = "1.4"

def build_v1_router(intake, *, artifacts, max_upload_bytes, summaries=None,
                    warmer: Warmer | None = None) -> APIRouter
def add_v1_routes(router, intake, *, artifacts, max_upload_bytes, summaries=None,
                  warmer: Warmer | None = None) -> None

@router.post("/v1/summaries/warm", status_code=202)
async def warm_summaries(request: Request) -> Response:
    if warmer is None:
        raise HTTPException(status_code=503, detail=SUMMARIES_OFF)
    label = _principal(request).label
    state = warmer.state
    logger.info("summary model warm-up for %s: %s", label, state)
    background = BackgroundTask(warmer.start, label) if state == "loading" else None
    return JSONResponse(V1Warm(state=state).model_dump(mode="json"), status_code=202,
                        headers=_NO_STORE, background=background)
```

- Register it next to `post_summary`.
- `BackgroundTask` comes from `starlette.background`.
- The handler must not touch `request.stream()`, `request.body()`, `request.json()` or
  `request.form()`, and must not take a body parameter.

`api/routes.py`: `build_router(intake, *, artifacts, max_upload_bytes, summaries=None,
warmer=None)` passes `warmer=warmer` to `add_v1_routes`.

`api/app.py`:

```python
def create_app(
    settings, *, store=None, max_upload_bytes=None, warmer: Warmer | None = None
) -> FastAPI:
    ...
    if settings.llm_backend == "none":
        warmer = None
    elif warmer is None:
        from earmark.summarize.warm import build_warmer

        warmer = build_warmer(settings)
    ...
    build_router(..., summaries=summaries, warmer=warmer)
```

Build the warmer after the existing `LlmOptions.from_settings` check and before the store is
opened, or anywhere before `build_router`. It contacts nothing, and with bad settings the
earlier check has already raised. `test_create_app_refuses_bad_llm_settings` still requires
that no `data/` is created on a `ConfigError`.

### 4.5 Log lines (exact; logger `earmark.api.v1` for the first, `earmark.summarize.warm` for the rest)

| When | Level | Text |
|---|---|---|
| The route answers 202 | INFO | `summary model warm-up for <label>: <state>` |
| `start`: a load is started | INFO | `summary model warm-up for <label>: load request started` |
| `start`: one is in flight | INFO | `summary model warm-up for <label>: a load request is already in flight` |
| `start`: the thread cannot start | ERROR | `summary model warm-up for <label>: could not start the load request (<ExceptionType>)` |
| The load answered 2xx | INFO | `summary model warm-up for <label>: the model server at <host> answered HTTP <status> after <s> s` |
| The load failed, `EarmarkError` | WARNING | `summary model warm-up for <label> failed after <s> s: <exc.message>` |
| The load failed, anything else | ERROR | `summary model warm-up for <label> failed after <s> s: <ExceptionType>` |

- `<s>` is `%.1f`.
- `<label>` is the label of the token whose call started the load.
- No traceback is logged (`exc_info` is not used).
- Nothing from a request body or a server body ever reaches a log line.

## 5. Behaviour and edge cases

### 5.1 The route

1. **Order.**
   1. The middleware (401 for a missing, wrong or revoked token; the body is not read).
   2. `warmer is None` gives 503.
   3. The log line.
   4. The 202.
   5. After the body has been sent, `warmer.start(label)` for `loading`.
2. **The body is never read**, at any status and for any content type, JSON or multipart
   included; there is no 415, 413 or 422. uvicorn deals with the unread body itself. The test
   proves `receive_calls == 0`.
3. **Nothing created.** No `Intake` call, no `JobStore` write, no `Staging` write, no file
   under `EARMARK_DATA_DIR`, no token-table write (the middleware's lookup is a read).
4. **The answer does not depend on the load.** `state` is a constant of the warmer.
   - Whether a load is in flight, the model is already loaded, or the last load failed is
     never looked at before answering. `start` runs only after the answer has been sent.
   - `start` does no I/O and waits only on an uncontended lock, so the answer's timing does
     not depend on the load either.
   - This is the per-person rule (contract §17).
5. **`always_loaded`** (llama_cpp, vllm): no `BackgroundTask`, nothing contacted, and the
   one INFO route line.
6. **`fake`**: `loading`, and `FakeWarmer.starts` gets the label.
7. **Disconnects.** If the client goes away before the body is sent, Starlette may skip the
   background, and no load starts. That is fine: the slot is claimed only inside `start`, so
   nothing is left claimed.

### 5.2 `OllamaWarmer.start` and the thread

- `start(label)`:
  1. Under `self._lock`: if `self._thread` is not `None`, log "already in flight" and return.
  2. Otherwise create `threading.Thread(target=self._run, args=(label,), name=THREAD_NAME,
     daemon=True)`, store it in `self._thread`, and start it.
  3. If `start()` raises `RuntimeError`, set `self._thread = None` and log the ERROR line.
  4. Log "load request started" after the lock is released.
  - It never raises. Wrap the whole body so any unexpected `Exception` is logged by type and
    swallowed: a raising background task would print a traceback from Starlette.
- `_run(label)`:
  1. Record `started = monotonic()` and make `endpoint = endpoint_factory()`.
  2. `check_version(endpoint, endpoint.get(VERSION_PATH))`. Too old, or unparseable, is
     `OLLAMA_TOO_OLD` and no generate request is sent.
  3. `reply = endpoint.post(GENERATE_PATH, body, generation=True)`.
  4. A status of 404 raises `PermanentError(OLLAMA_NO_MODEL.format(host=endpoint.host,
     model=options.model))`.
  5. Any other non-2xx raises `endpoint.failure(reply)`.
  6. A 2xx is success, logged with its status. Its body is not checked beyond what
     `LocalEndpoint` does: a body that is not JSON is its `UNREADABLE` error.
  7. `except EarmarkError`: the WARNING line. `except Exception`: the ERROR line by type name.
  8. `finally`: `endpoint.close()`, then under the lock `self._thread = None`.
  - `PermanentError` and `TransientError` are treated alike: logged, no retry.
- **At most one load in flight per API process** (one uvicorn process). The slot covers the
  version check and the generate call together.
- **Timeouts.**
  - The version GET uses the metadata read timeout, `min(60 s, EARMARK_LLM_TIMEOUT_SECONDS)`.
  - The generate POST uses `EARMARK_LLM_TIMEOUT_SECONDS` (`generation=True`).
  - Connect is 10 s. A read timeout on the generate call is `TIMEOUT`, logged.
- **Shutdown.** The thread is a daemon and nothing joins it. Uvicorn's shutdown and the
  process exit are not delayed. `join` exists for tests only.
- **Other requests.** The thread is not in anyio's pool and not in the event loop, so a held
  load delays no other request, a second warm included.
- **Settings.** The warm-up uses the API process's settings. Under compose both services read
  the same `.env`. On a native install, `serve` and `worker` must share the `EARMARK_LLM_*`
  values, or the warm-up loads a different context; `docs/deploy.md` 21.11 says so.

### 5.3 What the load does on Ollama (for the docs)

- If the model is not loaded, Ollama loads it at `num_ctx` and keeps it for `OLLAMA_KEEP_ALIVE`.
- If it is loaded with the same `num_ctx`, Ollama restarts the keep-alive countdown.
- If it is loaded with another `num_ctx`, Ollama reloads it. The summary would have done the
  same.
- With `OLLAMA_MAX_LOADED_MODELS=1`, another loaded model is unloaded, as a summary would also
  cause.

### 5.4 Messages and leaks

- Every failure logged is an `EarmarkError.message` from `LocalEndpoint`, `check_version`,
  `LocalNetworkBackend` or `OLLAMA_NO_MODEL`. These carry the host, a status or a resolved
  address, never server text. Nothing goes into a job (there is none) or a response.
- The guard's message reads `refusing to send the transcript to <host>: …` even for the
  warm-up. Keep it. It is earmark's own, and `docs/deploy.md` 21.8 maps it to the fix. Do not
  add a new message for this.
- `EARMARK_LLM_API_KEY`, if set, travels only in the per-request `Authorization` header, as
  for the worker. `configure_logging` redacts secret values in any case.

## 6. Tests

All tests run without network, GPU or credentials. They use the fakes, `LlmStub` on a unix
socket, `StaticResolver` and `ScriptedNetwork`. Every test that starts a real load calls
`warmer.join(5)` and asserts it is `True` before it ends, so no thread outlives the test.
`filterwarnings = error` would also flag an unhandled thread exception.

### 6.1 Fixtures and helpers

- **`v1_env(..., warmer=None)`** passes `warmer` to `create_app`.
- **`summary_env(..., stub=..., warmer=None)`:**
  - With `stub` and no `warmer`, it builds
    `build_warmer(Settings(_env_file=None, data_dir=…, **overrides), transport=stub.transport)`.
    The method itself is the factory, which makes a new transport per load.
  - It passes the warmer to `v1_env` and exposes it as `SummaryEnv.warmer` (or the test keeps
    its own reference).
  - Without `stub`, `create_app` builds the warmer from settings. For `fake` that is a
    `FakeWarmer`; tests that inspect it inject their own `FakeWarmer()`.
- **`call_asgi(..., on_send: Callable[[dict[str, Any]], None] | None = None)`** calls `on_send`
  for each message before appending it to `result.sent`.
- **Ollama scripts:**
  - `("GET", "/api/version"): [ollama_version("0.40.21")]`.
  - `("POST", "/api/generate"): [StubReply(200, b'{"model":"example-model:local","done":true,"done_reason":"load"}')]`.
  - Add a builder `ollama_load()` to `tests/llm_stub.py` for the 200 reply. It is the shape of
    `docs/api.md` "Load a model" and of `GenerateHandler`'s load answer.
- **Settings for Ollama:** `summary_env(backend="ollama")` already sets
  `llm_base_url="http://127.0.0.1:11434"` and `llm_context_tokens=131072`.

### 6.2 The brief's acceptance criteria

| Criterion | Tests |
|---|---|
| 202 `loading` for the operator's and a person's token | `test_api_v1_warm.py::test_warm_operator_token_is_loading`, `::test_warm_person_token_is_loading` (the fake records `["operator"]` and `["alex"]`; the body is exactly `{"state": "loading"}`; `Cache-Control: no-store`) |
| 401 for a missing, wrong and revoked token | `::test_warm_needs_a_valid_token[missing\|wrong\|revoked]` (`call_asgi`; 401 with `WWW-Authenticate`; `receive_calls == 0`; `FakeWarmer.starts == []`); `test_api_v1.py::test_v1_routes_need_token` with the new `V1_ROUTES` entry |
| 503 when off | `::test_warm_off_is_503` (`summary_env(backend="none")`, `call_asgi` with a body; detail `SUMMARIES_OFF`; `receive_calls == 0`) |
| `always_loaded` for `llama_cpp` and `vllm`, nothing contacted | `::test_warm_always_loaded_contacts_nothing[llama_cpp\|vllm]`. The real `build_warmer` with no injection, inside an `LlmStub(script_for(backend, content="x"))`. `httpx2.HTTPTransport.handle_request`, `fetch.NetworkTransport.handle_request` and `socket.socket.connect` are monkeypatched to raise `CalledError`, as `test_summary_handler_makes_no_outbound_request_with_a_server_configured` does. Asserts 202 `{"state": "always_loaded"}`, no hits, `stub.requests == []`. Also `test_summarize_warm.py::test_build_warmer_types` (`none` gives `None`, `fake` a `FakeWarmer`, `llama_cpp`/`vllm` an `AlwaysLoadedWarmer`, `ollama` an `OllamaWarmer`; `build_warmer` makes no connect). |
| Any body, of any type and size, ignored and unread | `::test_warm_body_never_read[none\|json\|bad-json\|multipart\|text\|octet-1mib]` (`call_asgi`; 202 `loading`; `receive_calls == 0`; one start recorded). `::test_warm_large_body_through_testclient` (8 MiB `application/octet-stream` through `TestClient`; 202). |
| No job, no row and no file created | `::test_warm_creates_nothing` (fake and ollama-with-stub variants, parametrized). Before and after five warm calls with assorted bodies: the `jobs` row count (`SELECT count(*) FROM jobs` through `v1.jobs.database`), the `tokens` row count, `SummaryEnv.files()` and `v1.uploads` are equal. |
| The stub sees exactly one `/api/generate` with only the `:local` model (and `num_ctx`, D1), no prompt or `keep_alive`, after the answer was sent | `test_summarize_warm.py::test_warm_load_request_body[gpt-oss:120b\|x:local]`: the body equals `{"model": "<ref>", "options": {"num_ctx": 131072}}` (`gpt-oss:120b:local` and `x:local`), and `prompt`, `keep_alive`, `stream`, `shift`, `truncate` are absent. `test_api_v1_warm.py::test_warm_ollama_one_generate_after_the_answer`: the stub's `/api/version` reply is held on an `Event`; `client.post` returns 202 while the version reply is still held (so nothing waited on the model server); then the event is set, `join(5)`, and the stub saw one `GET /api/version` before one `POST /api/generate`. `::test_warm_starts_after_the_body_is_sent`: `call_asgi` with `on_send` and a `FakeWarmer` subclass whose `start` appends `"start"` to the same event list; the order is `http.response.start`, `http.response.body`, `start`. |
| Two calls during one load give one request | `test_api_v1_warm.py::test_warm_two_calls_one_load` (the generate reply is held; two warm calls by different tokens both answer 202 `loading`; the log has `a load request is already in flight` for the second; release; `join`; one `/api/generate`; a third call after the join gives a second generate, so the slot was freed). |
| A stub failure or timeout is logged without its text, and the next summary still works | `test_summarize_warm.py::test_warm_failure_logged_without_server_text[500\|400\|404\|503-retry\|version-too-old\|not-json]`. The stub's error bodies carry `MARKECHO-<n>`. Asserts the WARNING line's text (`FAILED`/`REJECTED`/`OLLAMA_NO_MODEL`/`OLLAMA_TOO_OLD`/`UNREADABLE` formatted with `127.0.0.1:11434`), and `MARKECHO` nowhere in `caplog.text`. For `version-too-old` there is no generate request. `::test_warm_timeout_logged` (`llm_timeout_seconds=0.5`, the generate reply held; the WARNING is `TIMEOUT` with `t="0.5"`; `join(5)`). `test_api_v1_warm.py::test_summary_works_after_a_failed_warm`: `summary_env(backend="ollama", stub=…)`; the script is version ×2, generate 500 echo, chat ok; warm, `join`, then `submit_summary` + `run()` gives `done` with the scripted text. |
| The private-address guard refuses a public resolution for the warm request as for a summary | `test_summarize_warm.py::test_warm_refuses_public_resolution`: `build_warmer(settings(llm_backend="ollama", llm_base_url="http://ollama:11434", llm_context_tokens=131072), resolve=StaticResolver({"ollama": ["8.8.8.8"]}), network=ScriptedNetwork())`; `start("alex")`; `join(5)`; `network.connects == []`; the WARNING carries `http.LOCAL_REFUSED.format(host="ollama", address="8.8.8.8")`. `::test_warm_connects_to_the_checked_address`: `{"ollama": ["10.0.0.5"]}` with scripted raw responses for version and generate; `network.connects == [("10.0.0.5", 11434)] * 2`. |
| The marked-values test shows no token or body in any log | `test_leaks.py::test_warm_leaks_nothing`. A person token `alex` and the operator token. Bodies containing `MARKWARMBODY-…` (JSON, multipart, text). An `llm_api_key` sentinel. A stub whose generate answers 500 `{"error": "MARKECHO …"}`. Calls by both tokens, `join`. Asserts the logs contain `summary model warm-up for alex: loading`, and contain neither token nor any 8-character window of the person token's random part, nor its `token_sha256` or `[:16]`, nor `MARKWARMBODY`, `MARKECHO` or the key. Also asserts `stub.requests` carried `Authorization: Bearer <key>` (the key went where it should). |
| `whoami` answers 1.4; the contract text, pin and examples are updated together | `test_api_v1_contract.py` (section 6.4); `test_api_v1_calls.py`, `test_api_v1_people.py` whoami tests at `"1.4"`; `test_api_v1_warm.py::test_whoami_is_1_4`. |
| `make check` passes | The gate. The Spark load of gpt-oss-120b is the operator's (section 7.3). |

### 6.3 Criteria added by this plan

| Criterion | Tests |
|---|---|
| The answer does not reveal the model's state (contract §17, brief "No crossing between people") | `test_api_v1_warm.py::test_warm_answer_is_the_same_in_every_load_state` (ollama stub). It compares the status, the body bytes and the headers other than `date`, for four calls: first call (nothing in flight), a call while the generate is held, a call after a successful load, and a call after a failed load (500). All are identical. |
| Logs carry the label and the state | `::test_warm_log_lines` (caplog: the route line for `operator` and for `alex`, `load request started`, and after `join` the `answered HTTP 200 after … s` line matching the regex `after \d+\.\d s$`). |
| The load never delays other requests or shutdown | `::test_warm_does_not_hold_other_requests_or_shutdown`. With the generate reply held: `GET /v1/whoami` answers 200 and a second warm answers 202 within 1 s each. Leaving the `summary_env` (TestClient shutdown) takes under 2 s while the load is still held. The warmer's thread is a daemon (`threading.enumerate()` has one `earmark-warm` thread with `daemon=True`). After the stub exits, `join(5)` is `True`. |
| `start` never raises | `test_summarize_warm.py::test_start_survives_thread_failure`: monkeypatch `threading.Thread.start` to raise `RuntimeError`. `start` returns, the ERROR line is logged, and a later `start` (unpatched) runs a load (the slot was released). |
| The warm-up's state matches the contract example | `test_summarize_warm.py::test_ollama_and_fake_answer_alike`: `OllamaWarmer.state == FakeWarmer.state == "loading"`, `AlwaysLoadedWarmer.state == "always_loaded"`. |
| `create_app` builds the warmer without contacting anything | Existing `test_create_app_accepts_complete_llm_settings` (socket connect refused) still passes. Add `test_api_v1_warm.py::test_create_app_injected_warmer_ignored_when_off` (`llm_backend="none"` with an injected `FakeWarmer`: 503, no start). |
| The import rules hold | Existing `test_factory_imports_no_summarize_client`, `test_options_module_is_light`, `test_base_imports_only_light_modules` pass unchanged. |
| GET is not the route | `test_api_v1_warm.py::test_warm_other_methods_405` (`GET`: 405, no start). |
| The fake records starts | `test_fakes.py::test_fake_warmer_records_labels`. |
| The route set | `test_api.py::test_routes_are_exactly_the_kept_ones` gains `("/v1/summaries/warm", frozenset({"POST"}))` and `len == 14`. `test_docs.py::test_readme_http_api_lists_every_route` passes once README lists the route. |

### 6.4 The contract tests (`tests/test_api_v1_contract.py`)

- **The pin.**
  - Add the comment `# Version 1.3 (step 40) was a1826e6ca0fdc874146da547ceb59b4494462f8bbee53edcc44ea0173a1bd0e6.`
  - Set `API_V1_SHA256` to the hash of the new block, computed with the file's own `_block()`
    after the contract is edited.
- **Sections.** `test_api_v1_sections_are_numbered_in_order` becomes `range(1, 20)`.
  `test_api_v1_revisions_listed` splits on `"\n## 19. "` and also asserts
  `"**1.4** (step 42"`.
- **Version.** `test_api_v1_version_stated`:
  - The intro has `"Version 1.4 (step 42"`.
  - `API_V1_VERSION == "1.4"`.
  - The whoami example and section 16 say `"1.4"`.
- **The new section.** `test_api_v1_warm_stated` checks that `_flat(18)` contains each of:
  - `POST /v1/summaries/warm`, `` `loading` ``, `` `always_loaded` ``, `202`;
  - `Cache-Control: no-store`, `503`, `not read`, `any other`;
  - `no job`, `shared`, `1.1`, `429`, `whoami`.
  - It also checks that the 503 row's "When" cell names `POST /v1/summaries/warm`.
- **The examples.**
  - `EXAMPLE_NAMES` gains `"summary-warm"`. `build_examples` sets
    `out["summary-warm"] = v1.client.post("/v1/summaries/warm").text`, after `forbidden`.
  - `STEP40_EXAMPLES` freezes `whoami-person`, as
    `{"label": "alex", "api_version": "1.3"}`, and `forbidden`.
  - `test_api_v1_step40_examples_still_hold` compares `whoami-person` with `api_version`
    replaced by `API_V1_VERSION`, and `forbidden` exactly.
  - The step 36, 37 and 39 tests are unchanged and pass.
- **Error table.** `test_api_v1_error_table_matches` is unchanged: the route adds no new
  `detail`.

### 6.5 Docs tests (`tests/test_docs.py`)

- `test_deploy_doc_summaries_section`:
  - `range(1, 12)`.
  - New needles: `/v1/summaries/warm`, `ollama ps`, `extra_hosts`, `always_loaded`.
- New `test_deploy_doc_warm_section`: section `### 21.11 ` (use the file's `section` helper)
  contains:
  - `POST /v1/summaries/warm`, `/api/generate`, `num_ctx`, `OLLAMA_KEEP_ALIVE`;
  - `api`, `extra_hosts`, `ollama ps`;
  - `summary model warm-up for`, `always_loaded`.
- The §20.8 assertion moves to `'"api_version":"1.4"'`.
- New `test_claude_md_states_warm`: flat `CLAUDE.md` contains `/v1/summaries/warm` and
  `step 42`.
- New `test_architecture_states_warm`: flat `docs/ARCHITECTURE.md` contains
  `POST /v1/summaries/warm`, `summarize/warm.py` or `warm.py (`, and `/api/generate`.

No fixtures need recording. The stub replies are built in code from the shapes in 2.1.

## 7. Verification

### 7.1 Commands

```bash
uv run pytest tests/test_summarize_warm.py tests/test_api_v1_warm.py -q
uv run pytest tests/test_api_v1_contract.py tests/test_api_v1.py tests/test_api.py \
  tests/test_api_v1_calls.py tests/test_api_v1_people.py tests/test_api_v1_summaries.py -q
uv run pytest tests/test_leaks.py -k "warm or summary or person" -q
uv run pytest tests/test_docs.py tests/test_factory.py tests/test_fakes.py \
  tests/test_summarize_options.py tests/test_summarize_base.py -q
make check
```

Never run `pytest -m network` for this step; nothing in it is behind a marker.

### 7.2 Checks by reading

- `git diff --stat` touches only the files in section 3 (plus `docs/steps/42-summary-warm.md`
  and the `docs/PLAN.md` line from planning).
- In `api/v1.py`, the warm handler reads nothing from the request but the principal.
- `summarize/warm.py` sends exactly one generate body, with no `prompt` or `keep_alive`.
- The diff adds no LAN address, private domain or other host name of the operator's
  deployment (the public repo keeps them out; the only host names in examples are `ollama`,
  `127.0.0.1` and `host.docker.internal`).
- `contract/api-v1.md`:
  - Section 1 is byte-identical to before.
  - The only edits are the intro sentence, the 503 row, the new example, section 16's
    version, the new section 18, and Revisions (now 19) with the 1.4 entry.

### 7.3 Live check: the operator's, on the Spark, not claimed here

There is no Ollama, GPU or Docker in this sandbox. The following goes in `docs/deploy.md` 21.11
and is for the operator to run after deploying:

```bash
docker compose exec ollama ollama ps          # empty: wait for OLLAMA_KEEP_ALIVE, or ollama stop gpt-oss:120b
curl -s -X POST -H "Authorization: Bearer $EARMARK_API_TOKEN" \
  http://127.0.0.1:8787/v1/summaries/warm     # {"state":"loading"} at once
docker compose logs api | grep 'summary model warm-up'
docker compose exec ollama ollama ps          # after about a minute: gpt-oss:120b, CONTEXT 131072
```

Then a summary (21.10) should start generating without the load. The verifier reports this as
not run.

## 8. Deviations

- **D1: `options.num_ctx` in the load request.** The brief says "with only the model … no
  prompt, and no `keep_alive`", and its acceptance says "only the `:local` model and no prompt
  or `keep_alive`".
  - The plan adds `"options": {"num_ctx": EARMARK_LLM_CONTEXT_TOKENS}`.
  - Without it, Ollama loads at an automatic context, and the worker's chat (which always sends
    `num_ctx`) then reloads with "runner options changed". Section 2.1 cites the code. The
    route would then cost a second full load instead of saving one.
  - It is still no prompt, no `keep_alive` (the server's `OLLAMA_KEEP_ALIVE` applies), no
    generation.
  - The contract is unaffected: it does not say what earmark sends to Ollama.
  - If the operator or earshot want the letter of the brief instead, delete the `options` key;
    the plan is otherwise unchanged.
- **D2: the version pins in older tests.** `tests/test_api_v1_calls.py`,
  `tests/test_api_v1_people.py` and `tests/test_docs.py` assert `"1.3"` literally. They move to
  `"1.4"`. That is a version bump, not a loosening.
- **D3: `docs/PLAN.md`.** The planner changed "operator go pending" to "operator go given
  2026-12-06" in the step 42 brief, recording the decision the orchestrator relayed. Nothing
  else in the brief was edited.
- **D4: a frozen `STEP40_EXAMPLES`.** The brief asks that "the 1.1 to 1.3 examples still hold".
  The 1.3 examples (`whoami-person`, `forbidden`) were never frozen, so this step freezes them
  as 1.3 shipped them and tests them.
- **Design note, not a deviation.** The brief's "in the background, after the answer" is met by
  a `BackgroundTask` that only starts a daemon thread (section 2.2). The load never runs in the
  request's ASGI call or in anyio's pool.

`docs/ARCHITECTURE.md` changes are the brief's own ("the API's new outbound call"), made by the
implementer as listed in section 9.1. No contract in it is broken.

## 9. Doc changes in detail

### 9.1 `docs/ARCHITECTURE.md`

- **"Flow"**, the sentence "The API handler makes no outbound network request." Add: "One
  exception, step 42: after answering `POST /v1/summaries/warm`, the API process may send one
  load request to the local model server (see "Summarizing")."
- **"Module layout"**, `summarize/`:
  - Add `warm.py (AlwaysLoadedWarmer, OllamaWarmer, build_warmer: the API's load request; step
    42)`.
  - Note that `base.py` also holds `WarmState` and `Warmer`.
- **"Summarizing"**, a new bullet **"Warming (step 42)"**. It states:
  - the route;
  - the states per backend;
  - the daemon thread and the one-in-flight rule;
  - the load request with `num_ctx` and why;
  - the guard, the version check and the timeouts, shared with the worker;
  - failures logged only.
- **"HTTP API" table**:
  - A new row `POST /v1/summaries/warm`: step 42; the body never read; 202 `{state}` with
    `no-store`; 401; 503; creates nothing.
  - The whoami row says `"1.4"` (step 42).
- **"Security"**, the "Summaries are local only" bullet: add that the API process's warm-up
  request goes through the same `LocalEndpoint` and guard, carries no transcript or
  instructions, and its failures are logged in earmark's words only.
- **"Known risks"**, a new item **13. Warming the model** (step 42):
  - It rests on Ollama keeping a runner whose `num_ctx` equals the request's (read at v0.40.17
    and v0.40.21).
  - Any token holder can keep the model resident, by calling the route, for as long as they
    keep calling. It is the same as sending summaries, but cheaper. With
    `OLLAMA_KEEP_ALIVE=10m` the memory returns ten minutes after the last call.
  - Not run on the Spark here.

### 9.2 `docs/deploy.md`

- **21.4**, after "The first summary after an idle spell waits…": "A client can hide that wait
  by calling `POST /v1/summaries/warm` first (21.11)."
- **21.5, route (b)**:
  - The YAML gives both `api` and `worker` `extra_hosts: ["host.docker.internal:host-gateway"]`.
  - The text says the API now needs the name too, for the warm-up.
- **21.5, last paragraph**: replace "it never contacts the model server" with "it contacts the
  model server only to warm the model (21.11), with the same checks as the worker".
- **New 21.11 "Warming the model"**:
  - What the route does and why: about 80 s of load versus 2.5 s with gpt-oss-120b loaded, as
    measured by earshot.
  - When earshot calls it.
  - The answers `loading` and `always_loaded`.
  - With Ollama, the one `POST /api/generate` with `<model>:local` and `num_ctx`: no prompt, no
    `keep_alive`, so `OLLAMA_KEEP_ALIVE` applies and each call restarts it.
  - Route (a) needs nothing (both containers are on compose's network). Route (b) needs the
    `api` `extra_hosts`. A native install's `serve` must reach the server and share the
    `EARMARK_LLM_*` settings.
  - The memory note: anyone with a token can keep the model loaded.
  - The log lines to grep, `summary model warm-up for`.
  - The check from section 7.3, marked as not run in this repository's sandbox.
- **20.8**: `"api_version":"1.4"`.

### 9.3 `CLAUDE.md`

- In "The service today", after the summary sentence: "A `/v1` warm request (step 42) has the
  API process ask the local model server to load the summary model, after answering; that is
  the API's only outbound call."
- In "Summaries are local only", add: "The API's warm-up (step 42) goes through the same
  checks."

### 9.4 `README.md`

- The route paragraph: add `` `POST /v1/summaries/warm` `` after `` `POST /v1/summaries` ``.
- The `/v1` paragraph: one sentence, "Since step 42, `POST /v1/summaries/warm` asks the model
  server to load the model ahead of a summary."

### 9.5 `contract/api-v1.md` (the text to use; wording may be tightened, the substance is fixed)

The intro, after the 1.3 sentence: "Version 1.4 (step 42, 2026-12-06) added warming the summary
model, additively."

The section 10 row:

```
| 503 | `summaries are not configured on this server (EARMARK_LLM_BACKEND)` | `POST /v1/summaries` or `POST /v1/summaries/warm` with no model server |
```

Section 12, after the `forbidden` example:

````
`POST /v1/summaries/warm` when the model server is Ollama, 202:

<!-- api-v1-example:summary-warm -->

```json
{ "state": "loading" }
```
````

Section 16: `"1.3"` becomes `"1.4"`. The two whoami examples follow from the app.

New section 18 (and `## 18. Revisions` becomes `## 19. Revisions`):

```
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
```

The Revisions entry:

```
- **1.4** (step 42, 2026-12-06): `POST /v1/summaries/warm` and its states `loading` and
  `always_loaded`. Additive.
```

If the implementation date is not 2026-12-06, use that date in both places.

## 10. Out of scope

- A status route, a hold time, warming at meeting start, a 429, or any rate limit (refused by
  earshot and the brief).
- Warming for `llama_cpp` and `vllm` (they keep their model loaded), and any change to the
  worker's summary path.
- Doctor changes. `doctor --online` already reports Ollama's loaded context.
- earshot's side: calling the route, its own rate limit, the `whoami` version check.
- Running it on the Spark: the operator's check in 7.3 and `docs/deploy.md` 21.11.
- The status table in `docs/PLAN.md` (the `/step` loop updates it).
