"""The warm-up client: one load request to Ollama, in earmark's words, through the guard."""

import logging
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from earmark.config import Settings
from earmark.fakes import FakeWarmer
from earmark.summarize import http
from earmark.summarize.base import Warmer
from earmark.summarize.ollama import OLLAMA_NO_MODEL, OLLAMA_TOO_OLD
from earmark.summarize.warm import AlwaysLoadedWarmer, OllamaWarmer, build_warmer
from tests.http_helpers import ScriptedNetwork, StaticResolver, raw_response
from tests.llm_stub import LlmStub, StubReply, ollama_error, ollama_load, ollama_version

HOST = "127.0.0.1:11434"
JSON = (("Content-Type", "application/json"),)
GENERATE = ("POST", "/api/generate")
VERSION = ("GET", "/api/version")


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_backend": "ollama",
        "llm_base_url": "http://127.0.0.1:11434",
        "llm_model": "gpt-oss:120b",
        "llm_context_tokens": 131072,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def ollama(stub: LlmStub, **overrides: Any) -> OllamaWarmer:
    warmer = build_warmer(settings(**overrides), transport=stub.transport)
    assert isinstance(warmer, OllamaWarmer)
    return warmer


def warm(warmer: OllamaWarmer, label: str = "alex") -> None:
    warmer.start(label)
    assert warmer.join(5)


def test_build_warmer_types() -> None:
    assert build_warmer(settings(llm_backend="none")) is None
    assert isinstance(build_warmer(settings(llm_backend="fake")), FakeWarmer)
    for backend in ("llama_cpp", "vllm"):
        built = build_warmer(settings(llm_backend=backend, llm_context_tokens=None))
        assert isinstance(built, AlwaysLoadedWarmer)
    assert isinstance(build_warmer(settings()), OllamaWarmer)


def test_build_warmer_contacts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    network = ScriptedNetwork()
    build_warmer(settings(), resolve=StaticResolver({"ollama": ["10.0.0.5"]}), network=network)
    assert network.connects == []


def test_ollama_and_fake_answer_alike() -> None:
    assert OllamaWarmer.state == FakeWarmer.state == "loading"
    assert AlwaysLoadedWarmer.state == "always_loaded"
    warmers: list[Warmer] = [FakeWarmer(), AlwaysLoadedWarmer()]
    assert [w.state for w in warmers] == ["loading", "always_loaded"]


@pytest.mark.parametrize(
    ("model", "ref"), [("gpt-oss:120b", "gpt-oss:120b:local"), ("x:local", "x:local")]
)
def test_warm_load_request_body(model: str, ref: str) -> None:
    script = {VERSION: [ollama_version("0.40.21")], GENERATE: [ollama_load(ref)]}
    with LlmStub(script) as stub:
        warm(ollama(stub, llm_model=model))
        assert [(r.method, r.path) for r in stub.requests] == [VERSION, GENERATE]
        body = stub.calls(*GENERATE)[0].json()
    assert body == {"model": ref, "options": {"num_ctx": 131072}}
    for absent in ("prompt", "keep_alive", "stream", "shift", "truncate", "messages"):
        assert absent not in body


def test_warm_logs_the_answer(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    script = {VERSION: [ollama_version("0.40.21")], GENERATE: [ollama_load()]}
    with LlmStub(script) as stub:
        warm(ollama(stub))
    lines = [r.getMessage() for r in caplog.records if r.name == "earmark.summarize.warm"]
    assert lines[0] == "summary model warm-up for alex: load request started"
    assert re.fullmatch(
        rf"summary model warm-up for alex: the model server at {HOST} answered HTTP 200 "
        r"after \d+\.\d s",
        lines[1],
    )
    assert len(lines) == 2


def test_warm_second_start_while_in_flight_sends_one_load(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    hold = threading.Event()
    script = {
        VERSION: [ollama_version("0.40.21")] * 2,
        GENERATE: [ollama_load(), ollama_load()],
    }
    script[GENERATE][0] = StubReply(200, ollama_load().body, hold=hold)
    with LlmStub(script) as stub:
        warmer = ollama(stub)
        warmer.start("alex")
        assert stub.wait_for(*GENERATE)
        warmer.start("operator")
        assert any("a load request is already in flight" in r.getMessage() for r in caplog.records)
        hold.set()
        assert warmer.join(5)
        assert len(stub.calls(*GENERATE)) == 1
        warmer.start("alex")  # the slot was freed
        assert warmer.join(5)
        assert len(stub.calls(*GENERATE)) == 2


@pytest.mark.parametrize("case", ["500", "400", "404", "503-retry", "version-too-old", "not-json"])
def test_warm_failure_logged_without_server_text(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    echo = f"MARKECHO-{case}"
    version = ollama_version("0.40.21")
    expected: str
    generate: list[StubReply]
    if case == "500":
        generate = [ollama_error(500, echo)]
        expected = http.FAILED.format(host=HOST, status=500)
    elif case == "400":
        generate = [ollama_error(400, echo)]
        expected = http.REJECTED.format(host=HOST, status=400)
    elif case == "404":
        generate = [ollama_error(404, echo)]
        expected = OLLAMA_NO_MODEL.format(host=HOST, model="gpt-oss:120b")
    elif case == "503-retry":
        generate = [
            StubReply(503, b'{"error": "%s"}' % echo.encode(), (*JSON, ("Retry-After", "5")))
        ]
        expected = http.FAILED.format(host=HOST, status=503)
    elif case == "version-too-old":
        version = ollama_version("0.40.16")
        generate = []
        expected = OLLAMA_TOO_OLD.format(version="0.40.16", host=HOST)
    else:
        generate = [StubReply(200, echo.encode())]
        expected = http.UNREADABLE.format(host=HOST)
    with LlmStub({VERSION: [version], GENERATE: generate}) as stub:
        warm(ollama(stub))
        sent = len(stub.calls(*GENERATE))
    assert sent == (0 if case == "version-too-old" else 1)  # no retry, and none past the gate
    lines = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lines) == 1
    assert re.fullmatch(
        r"summary model warm-up for alex failed after \d+\.\d s: " + re.escape(expected),
        lines[0].getMessage(),
    )
    assert "MARKECHO" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


def test_warm_timeout_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    hold = threading.Event()
    script = {
        VERSION: [ollama_version("0.40.21")],
        GENERATE: [StubReply(200, ollama_load().body, hold=hold)],
    }
    with LlmStub(script) as stub:
        warm(ollama(stub, llm_timeout_seconds=0.5))
        hold.set()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].endswith(http.TIMEOUT.format(host=HOST, t="0.5"))


def test_warm_refuses_public_resolution(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    network = ScriptedNetwork()
    warmer = build_warmer(
        settings(llm_base_url="http://ollama:11434"),
        resolve=StaticResolver({"ollama": ["8.8.8.8"]}),
        network=network,
    )
    assert isinstance(warmer, OllamaWarmer)
    warm(warmer)
    assert network.connects == []
    refused = http.LOCAL_REFUSED.format(host="ollama", address="8.8.8.8")
    assert any(
        r.levelno == logging.WARNING and r.getMessage().endswith(refused) for r in caplog.records
    )


def test_warm_connects_to_the_checked_address() -> None:
    version = raw_response(200, JSON, b'{"version": "0.40.21"}')
    load = raw_response(200, JSON, b'{"model": "gpt-oss:120b:local", "done": true}')
    network = ScriptedNetwork({"10.0.0.5": [version, load]})
    warmer = build_warmer(
        settings(llm_base_url="http://ollama:11434"),
        resolve=StaticResolver({"ollama": ["10.0.0.5"]}),
        network=network,
    )
    assert isinstance(warmer, OllamaWarmer)
    warm(warmer)
    assert network.connects == [("10.0.0.5", 11434)] * 2
    sent = b"".join(s.written for s in network.streams)
    assert b"POST /api/generate" in sent


def test_start_survives_thread_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    script = {VERSION: [ollama_version("0.40.21")], GENERATE: [ollama_load()]}
    with LlmStub(script) as stub:
        warmer = ollama(stub)
        with monkeypatch.context() as patch:

            def refuse(self: threading.Thread) -> None:
                raise RuntimeError("can't start new thread")

            patch.setattr(threading.Thread, "start", refuse)
            warmer.start("alex")  # returns
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert errors == [
            "summary model warm-up for alex: could not start the load request (RuntimeError)"
        ]
        assert stub.requests == []
        warm(warmer)  # the slot was released
        assert len(stub.calls(*GENERATE)) == 1


def test_unexpected_failure_logged_by_type(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    def broken() -> Any:
        raise ZeroDivisionError("MARKSECRET")

    options = build_options()
    warmer = OllamaWarmer(options, broken)
    warm(warmer)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert re.fullmatch(
        r"summary model warm-up for alex failed after \d+\.\d s: ZeroDivisionError", errors[0]
    )
    assert "MARKSECRET" not in caplog.text


def build_options() -> Any:
    from earmark.summarize.options import LlmOptions

    return LlmOptions.from_settings(settings())
