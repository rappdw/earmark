"""The three model-server clients through the runner, over a stub on a unix socket.

Every case runs a summary job with ``summary_env`` and an ``LlmStub``. A refusal ends the
job, names its reason in earmark's own words, stores no summary and leaves no input behind.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from earmark.models import Job
from earmark.summarize import base, http
from earmark.summarize.ollama import OLLAMA_NO_MODEL, OLLAMA_TOO_OLD
from earmark.summarize.openai_compat import (
    LLAMA_NO_CONTEXT,
    LLAMA_NO_COUNT,
    USAGE_MISSING,
    VLLM_NO_COUNT,
)
from tests.llm_stub import (
    CHAT,
    LLAMA_COUNT,
    LlmStub,
    Route,
    StubReply,
    chat_completion,
    llama_exceeds,
    llama_input_tokens,
    llama_props,
    ollama_chat,
    ollama_error,
    ollama_too_long,
    ollama_version,
    script_for,
    vllm_tokenize,
    vllm_too_long,
    vllm_too_many_chars,
)
from tests.summary_env import SummaryEnv, summary_env

HOST = "127.0.0.1:11434"
OUTPUT = 8192
CHAT_PATHS = {"llama_cpp": CHAT, "vllm": CHAT, "ollama": "/api/chat"}
PREFLIGHT = {
    "llama_cpp": [("GET", "/props"), ("POST", LLAMA_COUNT)],
    "vllm": [("POST", "/tokenize")],
    "ollama": [("GET", "/api/version")],
}


@contextmanager
def case(
    tmp_path: Path,
    backend: str,
    script: dict[Route, list[StubReply]],
    *,
    max_attempts: int = 1,
    **settings: Any,
) -> Iterator[tuple[SummaryEnv, LlmStub]]:
    with (
        LlmStub(script) as stub,
        summary_env(
            tmp_path,
            backend=backend,
            stub=stub,
            max_attempts=max_attempts,
            settings_overrides=settings,
        ) as v1,
    ):
        yield v1, stub


def run_job(v1: SummaryEnv) -> Job:
    v1.submit_summary()
    return v1.run()


def assert_refused(v1: SummaryEnv, job: Job, expected: str) -> None:
    assert job.status == "failed"
    assert job.error == expected
    assert not (v1.data_dir / "summaries" / job.id).exists()
    assert v1.uploads == []


def refused(detail: str) -> str:
    return base.CONTEXT_REFUSED.format(prefix=base.CONTEXT_PREFIX, detail=detail)


def counted(prompt: int, context: int) -> str:
    return base.CONTEXT_COUNTED.format(
        prefix=base.CONTEXT_PREFIX,
        prompt=prompt,
        output=OUTPUT,
        need=prompt + OUTPUT,
        context=context,
    )


def overrun(prompt: int, completion: int, context: int) -> str:
    return base.CONTEXT_OVERRUN.format(
        prefix=base.CONTEXT_PREFIX, prompt=prompt, completion=completion, context=context
    )


def no_chat(stub: LlmStub, backend: str) -> None:
    assert stub.calls("POST", CHAT_PATHS[backend]) == []
    assert stub.unscripted == []


# -- llama-server --------------------------------------------------------------------------


def test_llama_cpp_refuses_before_generating(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(16384)],
        ("POST", LLAMA_COUNT): [llama_input_tokens(9000)],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, stub):
        assert_refused(v1, run_job(v1), counted(9000, 16384))
        no_chat(stub, "llama_cpp")
        assert stub.calls("POST", LLAMA_COUNT)[0].json()["model"] == "example-model"


def test_llama_cpp_count_refused(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(65536)],
        ("POST", LLAMA_COUNT): [llama_exceeds(70000, 65536)],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, stub):
        job = run_job(v1)
        assert_refused(v1, job, refused("70000 prompt tokens, 65536-token context"))
        no_chat(stub, "llama_cpp")


def test_llama_cpp_exceed_context_400(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(65536)],
        ("POST", LLAMA_COUNT): [llama_input_tokens(1000)],
        ("POST", CHAT): [llama_exceeds(70000, 65536)],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        error = refused("70000 prompt tokens, 65536-token context")
        assert_refused(v1, run_job(v1), error)


def test_llama_cpp_read_less_than_counted(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(65536)],
        ("POST", LLAMA_COUNT): [llama_input_tokens(50000)],
        ("POST", CHAT): [chat_completion("text", "stop", 32000, 20)],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        expected = base.CONTEXT_UNREAD.format(
            prefix=base.CONTEXT_PREFIX, seen=32000, expected=50000
        )
        assert_refused(v1, run_job(v1), expected)


def test_llama_cpp_context_shift_detected(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(65536)],
        ("POST", LLAMA_COUNT): [llama_input_tokens(50000)],
        ("POST", CHAT): [chat_completion("text", "stop", 50000, 20000)],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        assert_refused(v1, run_job(v1), overrun(50000, 20000, 65536))


@pytest.mark.parametrize(
    ("seen", "done"), [(993, True), (991, False)], ids=["993-done", "991-unread"]
)
def test_llama_cpp_slack(tmp_path: Path, seen: int, done: bool) -> None:
    script = {
        ("GET", "/props"): [llama_props(131072)],
        ("POST", LLAMA_COUNT): [llama_input_tokens(1000)],
        ("POST", CHAT): [chat_completion("text", "stop", seen, 20)],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        job = run_job(v1)
        if done:
            assert job.status == "done"
        else:
            expected = base.CONTEXT_UNREAD.format(
                prefix=base.CONTEXT_PREFIX, seen=seen, expected=1000
            )
            assert_refused(v1, job, expected)


@pytest.mark.parametrize(
    "n_ctx", [None, 0, True, "131072"], ids=["missing", "zero", "true", "string"]
)
def test_llama_cpp_props_unreadable(tmp_path: Path, n_ctx: Any) -> None:
    script = {("GET", "/props"): [llama_props(n_ctx)]}
    with case(tmp_path, "llama_cpp", script) as (v1, stub):
        assert_refused(v1, run_job(v1), LLAMA_NO_CONTEXT.format(host=HOST))
        assert stub.calls("POST", LLAMA_COUNT) == []


def test_llama_cpp_props_503_is_transient(tmp_path: Path) -> None:
    script = script_for("llama_cpp", content="ok")
    script[("GET", "/props")].insert(0, StubReply(503, b'{"error": "loading"}'))
    with case(tmp_path, "llama_cpp", script, max_attempts=4) as (v1, _):
        job_id = v1.submit_summary()
        assert v1.run().status == "queued"
        v1.clock.advance(3600)
        assert v1.run().status == "done"
        assert v1.summary(job_id).status_code == 200


def test_llama_cpp_no_count_route(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(65536)],
        ("POST", LLAMA_COUNT): [StubReply(404, b'{"error": "File Not Found"}')],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, stub):
        assert_refused(v1, run_job(v1), LLAMA_NO_COUNT.format(host=HOST))
        no_chat(stub, "llama_cpp")


def test_llama_cpp_count_unreadable(tmp_path: Path) -> None:
    script = {
        ("GET", "/props"): [llama_props(65536)],
        ("POST", LLAMA_COUNT): [StubReply(200, b'{"input_tokens": 0}')],
    }
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        assert_refused(v1, run_job(v1), http.UNREADABLE.format(host=HOST))


def test_llama_cpp_usage_missing_warns(tmp_path: Path) -> None:
    script = script_for("llama_cpp", content="ok")
    script[("POST", CHAT)] = [chat_completion("ok", usage=False)]
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        job_id = v1.submit_summary()
        assert v1.run().status == "done"
        assert v1.summary(job_id).json()["warnings"] == [USAGE_MISSING]


def test_llama_cpp_null_content_is_no_text(tmp_path: Path) -> None:
    script = script_for("llama_cpp", content="ok")
    script[("POST", CHAT)] = [chat_completion(None)]
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        expected = base.NO_TEXT.format(reason="stop")
        assert_refused(v1, run_job(v1), expected)


@pytest.mark.parametrize(
    "bad", [b'{"choices": []}', b'{"choices": [1]}', b'{"choices": [{}]}', b"[]"]
)
def test_chat_shape_unreadable(tmp_path: Path, bad: bytes) -> None:
    script = script_for("llama_cpp", content="ok")
    script[("POST", CHAT)] = [StubReply(200, bad)]
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        assert_refused(v1, run_job(v1), http.UNREADABLE.format(host=HOST))


# -- vLLM ----------------------------------------------------------------------------------


def test_vllm_refuses_before_generating(tmp_path: Path) -> None:
    script = {("POST", "/tokenize"): [vllm_tokenize(130000, 131072)]}
    with case(tmp_path, "vllm", script) as (v1, stub):
        assert_refused(v1, run_job(v1), counted(130000, 131072))
        no_chat(stub, "vllm")
        body = stub.calls("POST", "/tokenize")[0].json()
        assert body["add_generation_prompt"] is True
        assert [m["role"] for m in body["messages"]] == ["system", "user"]


@pytest.mark.parametrize("form", ["exact", "at_least", "characters"])
def test_vllm_context_400(tmp_path: Path, form: str) -> None:
    reply = {
        "exact": vllm_too_long(131072, 140000),
        "at_least": vllm_too_long(131072, 140000, at_least=True),
        "characters": vllm_too_many_chars(131072, 900000),
    }[form]
    detail = (
        "131072-token context"
        if form == "characters"
        else ("140000 prompt tokens, 131072-token context")
    )
    script = script_for("vllm", content="ok")
    script[("POST", CHAT)] = [reply]
    with case(tmp_path, "vllm", script) as (v1, _):
        assert_refused(v1, run_job(v1), refused(detail))


def test_vllm_tokenize_refuses_long_prompt(tmp_path: Path) -> None:
    script = {("POST", "/tokenize"): [vllm_too_long(262144, 262145, at_least=True)]}
    with case(tmp_path, "vllm", script) as (v1, stub):
        assert_refused(v1, run_job(v1), refused("no token counts given"))
        no_chat(stub, "vllm")


def test_vllm_tokenize_unreadable(tmp_path: Path) -> None:
    script = {("POST", "/tokenize"): [vllm_tokenize(None, 131072)]}
    with case(tmp_path, "vllm", script) as (v1, _):
        assert_refused(v1, run_job(v1), VLLM_NO_COUNT.format(host=HOST))


def test_vllm_tokenize_404(tmp_path: Path) -> None:
    script = {("POST", "/tokenize"): [StubReply(404, b'{"detail": "Not Found"}')]}
    with case(tmp_path, "vllm", script) as (v1, _):
        assert_refused(v1, run_job(v1), VLLM_NO_COUNT.format(host=HOST))


def test_vllm_max_tokens_capped_is_cut_off(tmp_path: Path) -> None:
    script = script_for("vllm", content="ok")
    script[("POST", CHAT)] = [chat_completion("partial", "length", 100, 20)]
    with case(tmp_path, "vllm", script) as (v1, _):
        expected = base.CUT_OFF.format(completion=20, limit=OUTPUT)
        assert_refused(v1, run_job(v1), expected)


def test_vllm_abort_is_stopped(tmp_path: Path) -> None:
    script = script_for("vllm", content="ok")
    script[("POST", CHAT)] = [chat_completion("partial", "abort", 100, 20)]
    with case(tmp_path, "vllm", script) as (v1, _):
        assert_refused(v1, run_job(v1), base.STOPPED.format(reason="abort"))


# -- Ollama --------------------------------------------------------------------------------


def ollama_script(chat: StubReply, version: str = "0.40.19") -> dict[Route, list[StubReply]]:
    return {("GET", "/api/version"): [ollama_version(version)], ("POST", "/api/chat"): [chat]}


def test_ollama_too_long_400(tmp_path: Path) -> None:
    with case(tmp_path, "ollama", ollama_script(ollama_too_long())) as (v1, _):
        assert_refused(v1, run_job(v1), refused("no token counts given"))


@pytest.mark.parametrize(
    "text",
    [
        "request (140000 tokens) exceeds the available context size (131072 tokens), try "
        "increasing it",
        "input length (140000 tokens) exceeds the model's maximum context length (131072 tokens)",
    ],
    ids=["llama_server_passthrough", "mlx"],
)
def test_ollama_other_context_refusals(tmp_path: Path, text: str) -> None:
    with case(tmp_path, "ollama", ollama_script(ollama_error(400, text))) as (v1, _):
        error = refused("140000 prompt tokens, 131072-token context")
        assert_refused(v1, run_job(v1), error)


@pytest.mark.parametrize("status", [400, 413, 500])
def test_ollama_context_error_on_any_status_is_permanent(tmp_path: Path, status: int) -> None:
    from tests.llm_stub import OLLAMA_TOO_LONG_TEXT

    script = ollama_script(ollama_error(status, OLLAMA_TOO_LONG_TEXT))
    with case(tmp_path, "ollama", script, max_attempts=4) as (v1, _):
        job = run_job(v1)
        assert_refused(v1, job, refused("no token counts given"))
        assert job.attempts == 1


def test_ollama_capped_output_is_cut_off(tmp_path: Path) -> None:
    script = ollama_script(ollama_chat("partial", "length", 100, 20))
    with case(tmp_path, "ollama", script) as (v1, _):
        assert_refused(v1, run_job(v1), base.CUT_OFF.format(completion=20, limit=OUTPUT))


def test_ollama_overrun_detected(tmp_path: Path) -> None:
    script = ollama_script(ollama_chat("text", "stop", 120000, 20000))
    with case(tmp_path, "ollama", script) as (v1, _):
        assert_refused(v1, run_job(v1), overrun(120000, 20000, 131072))


@pytest.mark.parametrize(
    ("version", "shown"),
    [("0.40.16", "0.40.16"), ("0.12.0", "0.12.0"), ("garbage", "garbage"), (None, "unknown")],
    ids=["0.40.16", "0.12.0", "garbage", "missing"],
)
def test_ollama_too_old(tmp_path: Path, version: str | None, shown: str) -> None:
    script = {("GET", "/api/version"): [ollama_version(version)]}
    with case(tmp_path, "ollama", script) as (v1, stub):
        job = run_job(v1)
        assert_refused(v1, job, OLLAMA_TOO_OLD.format(version=shown, host=HOST))
        no_chat(stub, "ollama")


@pytest.mark.parametrize("version", ["0.40.17", "0.41.0-rc1", "1.0.0"])
def test_ollama_new_enough(tmp_path: Path, version: str) -> None:
    script = ollama_script(ollama_chat("text"), version)
    with case(tmp_path, "ollama", script) as (v1, _):
        assert run_job(v1).status == "done"


@pytest.mark.parametrize(
    ("model", "asked"),
    [
        ("gpt-oss:120b", "gpt-oss:120b:local"),
        ("gpt-oss", "gpt-oss:local"),
        ("x:local", "x:local"),
        ("x:LOCAL", "x:LOCAL"),
    ],
)
def test_ollama_asks_for_the_local_model(tmp_path: Path, model: str, asked: str) -> None:
    script = ollama_script(ollama_chat("text"))
    with case(tmp_path, "ollama", script, llm_model=model) as (v1, stub):
        assert run_job(v1).status == "done"
        assert stub.calls("POST", "/api/chat")[0].json()["model"] == asked


def test_ollama_model_not_found(tmp_path: Path) -> None:
    script = ollama_script(ollama_error(404, "model 'example-model:local' not found"))
    with case(tmp_path, "ollama", script) as (v1, _):
        expected = OLLAMA_NO_MODEL.format(host=HOST, model="example-model")
        assert_refused(v1, run_job(v1), expected)


# -- every server: statuses, caps, timeouts ------------------------------------------------


def script_to_chat(backend: str, chat: StubReply) -> dict[Route, list[StubReply]]:
    script = script_for(backend, content="ok")
    script[("POST", CHAT_PATHS[backend])] = [chat]
    return script


STATUSES = [302, 401, 403, 404, 408, 418, 429, 500, 503, 200]


def expected_for(backend: str, status: int) -> tuple[str, bool]:
    """The error text and whether the job is retried."""
    if status == 302:
        return http.REDIRECT.format(host=HOST, status=302), False
    if status in (401, 403):
        return http.REFUSED_AUTH.format(host=HOST, status=status), False
    if status == 404:
        if backend == "ollama":
            return OLLAMA_NO_MODEL.format(host=HOST, model="example-model"), False
        return http.NOT_FOUND.format(host=HOST), False
    if status in (408, 429, 500, 503):
        return http.FAILED.format(host=HOST, status=status), True
    if status == 200:
        return http.UNREADABLE.format(host=HOST), False
    return http.REJECTED.format(host=HOST, status=status), False


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("backend", ["llama_cpp", "vllm", "ollama"])
def test_status_mapping(tmp_path: Path, backend: str, status: int) -> None:
    headers: tuple[tuple[str, str], ...] = (
        ("Content-Type", "application/json"),
        ("Retry-After", "120"),
        ("Location", "http://example.com/"),
    )
    if status == 200:
        reply = StubReply(200, b"not json MARKBODY", headers=headers)
    else:
        reply = StubReply(status, b'{"error": "MARKBODY"}', headers=headers)
    expected, transient = expected_for(backend, status)
    with case(tmp_path, backend, script_to_chat(backend, reply), max_attempts=4) as (v1, _):
        v1.submit_summary()
        job = v1.run()
        assert job.error == expected
        assert "MARKBODY" not in (job.error or "")
        if transient:
            assert job.status == "queued"
            assert (job.run_after - v1.clock()).total_seconds() == 120
            assert len(v1.uploads) == 1
        else:
            assert job.status == "failed"
            assert v1.uploads == []


def test_completion_over_cap_is_permanent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "COMPLETION_MAX_BYTES", 1024)
    script = script_to_chat("llama_cpp", chat_completion("x" * 2000))
    with case(tmp_path, "llama_cpp", script) as (v1, _):
        assert_refused(v1, run_job(v1), http.TOO_LARGE.format(host=HOST, mib=0))


def test_metadata_timeout_is_transient(tmp_path: Path) -> None:
    hold = threading.Event()
    script = {("GET", "/props"): [StubReply(200, b"{}", hold=hold)]}
    with case(tmp_path, "llama_cpp", script, max_attempts=4, llm_timeout_seconds=0.2) as (v1, _):
        job = run_job(v1)
        assert job.status == "queued"
        assert job.error == http.SLOW.format(host=HOST, t="0.2")
