"""A model server stand-in: an HTTP/1.1 server on a unix socket with scripted replies.

The default suite blocks TCP sockets but allows unix sockets, so ``LlmStub`` gives the
summarizer clients a real HTTP round trip (h11 and httpcore2 included) without a network.
Every answer is built from the shapes in docs/steps/37-v1-summaries.md 2.2 and 10.2.2.
"""

import json
import shutil
import socketserver
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Self

import httpx2

JSON_HEADERS: tuple[tuple[str, str], ...] = (("Content-Type", "application/json"),)
Route = tuple[str, str]


@dataclass(frozen=True)
class StubReply:
    status: int = 200
    body: bytes = b"{}"
    headers: tuple[tuple[str, str], ...] = JSON_HEADERS
    hold: threading.Event | None = None  # wait for it (10 s cap) before replying


@dataclass(frozen=True)
class LlmRequest:
    method: str
    path: str
    headers: Mapping[str, str]  # names lower-cased
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    block_on_close = False
    stub: "LlmStub"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def address_string(self) -> str:
        return "unix"

    def log_message(self, *args: Any) -> None:
        pass

    def _serve(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        request = LlmRequest(
            method=self.command,
            path=self.path,
            headers={k.lower(): v for k, v in self.headers.items()},
            body=body,
        )
        reply = self.server.stub.next_reply(request)
        if reply.hold is not None:
            reply.hold.wait(10)
        try:
            self.send_response(reply.status)
            for name, value in reply.headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = _serve  # noqa: N815  # the name http.server dispatches on
    do_POST = _serve  # noqa: N815  # the name http.server dispatches on


class LlmStub:
    """Threaded server in a short temp dir. Each (method, path) has a queue of replies, each
    used once; an unscripted or exhausted route answers 418 and is recorded."""

    def __init__(self, script: Mapping[Route, Sequence[StubReply]] | None = None) -> None:
        self._queues: dict[Route, list[StubReply]] = {
            route: list(replies) for route, replies in (script or {}).items()
        }
        self._held: list[threading.Event] = []
        self._lock = threading.Lock()
        self.requests: list[LlmRequest] = []
        self.unscripted: list[LlmRequest] = []
        self._dir = Path(tempfile.mkdtemp(prefix="llm-"))
        self.socket_path = self._dir / "s"
        self._server = _Server(str(self.socket_path), _Handler)
        self._server.stub = self
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        for replies in self._queues.values():
            self._remember(replies)

    def _remember(self, replies: Sequence[StubReply]) -> None:
        self._held.extend(r.hold for r in replies if r.hold is not None)

    def add(self, method: str, path: str, *replies: StubReply) -> None:
        with self._lock:
            self._queues.setdefault((method, path), []).extend(replies)
            self._remember(replies)

    def next_reply(self, request: LlmRequest) -> StubReply:
        with self._lock:
            self.requests.append(request)
            queue = self._queues.get((request.method, request.path))
            if queue:
                return queue.pop(0)
            self.unscripted.append(request)
        return StubReply(418, b'{"error": "unscripted"}')

    def calls(self, method: str, path: str) -> list[LlmRequest]:
        with self._lock:
            return [r for r in self.requests if (r.method, r.path) == (method, path)]

    def wait_for(self, method: str, path: str, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.calls(method, path):
                return True
            time.sleep(0.005)
        return False

    def transport(self) -> httpx2.HTTPTransport:
        return httpx2.HTTPTransport(uds=str(self.socket_path))

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        for event in self._held:
            event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)
        shutil.rmtree(self._dir, ignore_errors=True)


# -- builders ------------------------------------------------------------------------------


def _json(status: int, data: object, **kwargs: Any) -> StubReply:
    return StubReply(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), **kwargs)


def ollama_version(version: str | None) -> StubReply:
    return _json(200, {} if version is None else {"version": version})


def ollama_chat(
    content: str,
    done_reason: str | None = "stop",
    prompt_eval_count: int | None = 100,
    eval_count: int | None = 20,
    thinking: str | None = None,
    **kwargs: Any,
) -> StubReply:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if thinking is not None:
        message["thinking"] = thinking
    data: dict[str, Any] = {
        "model": "example-model:local",
        "message": message,
        "done": True,
        "done_reason": done_reason,
    }
    if prompt_eval_count is not None:
        data["prompt_eval_count"] = prompt_eval_count
    if eval_count is not None:
        data["eval_count"] = eval_count
    return _json(200, data, **kwargs)


def ollama_load(model: str = "example-model:local") -> StubReply:
    """The 200 answer to a load request (an empty prompt): one JSON object, done_reason load."""
    return _json(200, {"model": model, "done": True, "done_reason": "load"})


OLLAMA_TOO_LONG_TEXT = (
    "the prompt is longer than the context length currently available to the model; shorten "
    "the prompt, adjust the context length in settings, or use a model with a longer context "
    "length"
)


def ollama_too_long() -> StubReply:
    return _json(400, {"error": OLLAMA_TOO_LONG_TEXT})


def ollama_error(status: int, text: str) -> StubReply:
    return _json(status, {"error": text})


def ollama_show(
    training: int | None = 131072, arch: str = "gptoss", fmt: str = "gguf"
) -> StubReply:
    info: dict[str, Any] = {"general.architecture": arch}
    if training is not None:
        info[f"{arch}.context_length"] = training
    return _json(200, {"details": {"format": fmt}, "model_info": info})


def ollama_ps(name: str | None, context_length: int | None = 131072) -> StubReply:
    models: list[dict[str, Any]] = []
    if name is not None:
        entry: dict[str, Any] = {"name": name, "model": name}
        if context_length is not None:
            entry["context_length"] = context_length
        models.append(entry)
    return _json(200, {"models": models})


def llama_props(n_ctx: Any, total_slots: int = 1) -> StubReply:
    settings: dict[str, Any] = {} if n_ctx is None else {"n_ctx": n_ctx}
    return _json(200, {"default_generation_settings": settings, "total_slots": total_slots})


def llama_input_tokens(n: int) -> StubReply:
    return _json(200, {"object": "response.input_tokens", "input_tokens": n})


def llama_exceeds(n_prompt: int, n_ctx: int) -> StubReply:
    return _json(
        400,
        {
            "error": {
                "code": 400,
                "message": f"request ({n_prompt} tokens) exceeds the available context size "
                f"({n_ctx} tokens), try increasing it",
                "type": "exceed_context_size_error",
                "n_prompt_tokens": n_prompt,
                "n_ctx": n_ctx,
            }
        },
    )


def vllm_tokenize(count: int | None, max_model_len: int | None) -> StubReply:
    data: dict[str, Any] = {"tokens": [1, 2, 3], "token_strs": None}
    if count is not None:
        data["count"] = count
    if max_model_len is not None:
        data["max_model_len"] = max_model_len
    return _json(200, data)


def vllm_too_long(max_len: int, n: int, *, at_least: bool = False) -> StubReply:
    qualifier = "at least " if at_least else ""
    return _json(
        400,
        {
            "error": {
                "message": f"This model's maximum context length is {max_len} tokens. However, "
                f"your prompt contains {qualifier}{n} input tokens, which exceeds this limit "
                "even without any output tokens. Please reduce the length of the input prompt.",
                "type": "BadRequestError",
                "param": "input_tokens",
                "code": 400,
            }
        },
    )


def vllm_too_many_chars(max_len: int, chars: int) -> StubReply:
    return _json(
        400,
        {
            "error": {
                "message": f"This model's maximum context length is {max_len} tokens. However, "
                f"your prompt contains {chars} characters (more than {max_len * 4} characters "
                "per token), so it cannot fit.",
                "type": "BadRequestError",
                "param": None,
                "code": 400,
            }
        },
    )


def vllm_models(*models: tuple[str, int | None]) -> StubReply:
    data = []
    for model_id, max_len in models:
        entry: dict[str, Any] = {"id": model_id, "object": "model"}
        if max_len is not None:
            entry["max_model_len"] = max_len
        data.append(entry)
    return _json(200, {"object": "list", "data": data})


def vllm_version(version: str) -> StubReply:
    return _json(200, {"version": version})


def chat_completion(
    content: str | None,
    finish_reason: str | None = "stop",
    prompt_tokens: int | None = 100,
    completion_tokens: int | None = 20,
    *,
    usage: bool = True,
    reasoning: str | None = None,
    **kwargs: Any,
) -> StubReply:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    data: dict[str, Any] = {
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}]
    }
    if usage:
        counts: dict[str, int] = {}
        if prompt_tokens is not None:
            counts["prompt_tokens"] = prompt_tokens
        if completion_tokens is not None:
            counts["completion_tokens"] = completion_tokens
        data["usage"] = counts
    return _json(200, data, **kwargs)


CHAT = "/v1/chat/completions"
LLAMA_COUNT = "/v1/chat/completions/input_tokens"


def script_for(
    backend: str, *, content: str, prompt: int = 100, completion: int = 20
) -> dict[Route, list[StubReply]]:
    """The happy path of one backend: the context and count, then the generation."""
    if backend == "llama_cpp":
        return {
            ("GET", "/props"): [llama_props(131072)],
            ("POST", LLAMA_COUNT): [llama_input_tokens(prompt)],
            ("POST", CHAT): [chat_completion(content, "stop", prompt, completion)],
        }
    if backend == "vllm":
        return {
            ("POST", "/tokenize"): [vllm_tokenize(prompt, 131072)],
            ("POST", CHAT): [chat_completion(content, "stop", prompt, completion)],
        }
    if backend == "ollama":
        return {
            ("GET", "/api/version"): [ollama_version("0.40.19")],
            ("POST", "/api/chat"): [ollama_chat(content, "stop", prompt, completion)],
        }
    raise ValueError(backend)
