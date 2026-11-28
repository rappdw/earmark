"""The model-server connection policy: local addresses only, no redirects, no proxies, no
cookies, capped answers, and no server text in any message."""

import json
import logging
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpcore2
import pytest
import pytest_socket
from pydantic import SecretStr

from earmark.config import Settings
from earmark.errors import PermanentError, TransientError
from earmark.fetch import system_resolve
from earmark.summarize import http
from earmark.summarize.build import build_summarizer
from earmark.summarize.http import LocalAddressError, LocalNetworkBackend
from earmark.summarize.ollama import OllamaSummarizer
from earmark.summarize.openai_compat import OpenAICompatSummarizer
from tests.http_helpers import ScriptedNetwork, StaticResolver, raw_response
from tests.llm_stub import (
    CHAT,
    LLAMA_COUNT,
    LlmStub,
    StubReply,
    llama_input_tokens,
    llama_props,
    script_for,
)
from tests.summary_env import INSTRUCTIONS, TRANSCRIPT, summary_env, summary_input

JSON = (("Content-Type", "application/json"),)
KEY = "sentinel-llm-key-37"


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_backend": "llama_cpp",
        "llm_base_url": "http://ollama:11434",
        "llm_model": "example-model",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def build(**kwargs: Any) -> OllamaSummarizer | OpenAICompatSummarizer:
    overrides = kwargs.pop("settings", {})
    return build_summarizer(settings(**overrides), **kwargs)


def happy_responses() -> list[bytes]:
    """The three raw answers of a llama-server job: props, count and chat."""
    return [
        raw_response(200, JSON, b'{"default_generation_settings": {"n_ctx": 131072}}'),
        raw_response(200, JSON, b'{"input_tokens": 100}'),
        raw_response(
            200,
            JSON,
            json.dumps(
                {
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                }
            ).encode(),
        ),
    ]


@contextmanager
def stubbed(
    script: dict[tuple[str, str], list[StubReply]], **overrides: Any
) -> Iterator[tuple[OllamaSummarizer | OpenAICompatSummarizer, LlmStub]]:
    with LlmStub(script) as stub:
        summarizer = build_summarizer(settings(**overrides), transport=stub.transport())
        try:
            yield summarizer, stub
        finally:
            summarizer.close()


# -- the connect policy --------------------------------------------------------------------


def test_local_backend_refuses_public_resolution() -> None:
    network = ScriptedNetwork()
    summarizer = build(resolve=StaticResolver({"ollama": ["8.8.8.8"]}), network=network)
    with pytest.raises(LocalAddressError) as caught:
        summarizer.summarize(summary_input())
    assert caught.value.message == http.LOCAL_REFUSED.format(host="ollama", address="8.8.8.8")
    assert network.connects == []


def test_local_backend_refuses_mixed_resolution() -> None:
    network = ScriptedNetwork()
    summarizer = build(resolve=StaticResolver({"ollama": ["10.0.0.5", "8.8.8.8"]}), network=network)
    with pytest.raises(LocalAddressError) as caught:
        summarizer.summarize(summary_input())
    assert "8.8.8.8" in caught.value.message
    assert network.connects == []


@pytest.mark.parametrize("address", ["100.64.0.1", "169.254.169.254", "fe80::1"])
def test_local_backend_refuses_tailnet_and_link_local(address: str) -> None:
    network = ScriptedNetwork()
    backend = LocalNetworkBackend(StaticResolver({"ollama": [address]}), inner=network)
    with pytest.raises(LocalAddressError) as caught:
        backend.connect_tcp("ollama", 11434)
    assert caught.value.message == http.LOCAL_REFUSED.format(host="ollama", address=address)
    assert network.connects == []


def test_local_backend_connects_to_checked_address(tmp_path: Path) -> None:
    network = ScriptedNetwork({"10.0.0.5": happy_responses()})
    resolver = StaticResolver({"ollama": ["10.0.0.5"]})

    def hook(backends: Any) -> Any:
        summarizer = build(resolve=resolver, network=network)
        return replace(backends, summarizer=summarizer)

    with summary_env(tmp_path, backend="llama_cpp", backends_hook=hook) as v1:
        job_id = v1.submit_summary()
        assert v1.run().status == "done"
        assert v1.summary(job_id).json()["text"] == "ok"
    assert network.connects == [("10.0.0.5", 11434)] * 3
    assert resolver.queries == ["ollama"] * 3


def test_local_backend_tries_the_next_checked_address() -> None:
    network = ScriptedNetwork(
        {"10.0.0.6": happy_responses()}, fail={"10.0.0.5": httpcore2.ConnectError("refused")}
    )
    resolver = StaticResolver({"ollama": ["10.0.0.5", "10.0.0.6"]})
    result = build(resolve=resolver, network=network).summarize(summary_input())
    assert result.text == "ok"
    assert ("10.0.0.5", 11434) in network.connects
    assert ("10.0.0.6", 11434) in network.connects


@pytest.mark.parametrize("host", ["8.8.8.8", "[::ffff:8.8.8.8]"])
def test_local_backend_refuses_public_literal(host: str) -> None:
    network = ScriptedNetwork()
    backend = LocalNetworkBackend(StaticResolver(), inner=network)
    with pytest.raises(LocalAddressError) as caught:
        backend.connect_tcp(host, 11434)
    assert "is not a loopback or private address" in caught.value.message
    assert caught.value.message.startswith(f"refusing to send the transcript to {host}: ")
    assert network.connects == []


@pytest.fixture
def numeric_resolver() -> Iterator[None]:
    """Let getaddrinfo run for this test only: the numeric forms it checks need no DNS query."""
    pytest_socket.enable_socket()
    try:
        yield
    finally:
        pytest_socket.disable_socket(allow_unix_socket=True)


@pytest.mark.usefixtures("numeric_resolver")
def test_local_backend_numeric_host_forms() -> None:
    try:
        socket.getaddrinfo("2130706433", 80, flags=socket.AI_NUMERICHOST)
    except OSError:
        pytest.skip("this resolver does not read single-number host names")
    network = ScriptedNetwork({"127.0.0.1": [b""]})
    backend = LocalNetworkBackend(system_resolve, inner=network)
    with pytest.raises(LocalAddressError) as caught:
        backend.connect_tcp("134744072", 80)
    assert caught.value.message == http.LOCAL_REFUSED.format(host="134744072", address="8.8.8.8")
    backend.connect_tcp("2130706433", 80)
    assert network.connects == [("127.0.0.1", 80)]


def test_local_backend_refuses_unix_socket() -> None:
    with pytest.raises(PermanentError) as caught:
        LocalNetworkBackend().connect_unix_socket("/run/model.sock")
    assert caught.value.message == http.UNIX


@pytest.mark.parametrize("answer", ["gaierror", "empty"])
def test_resolution_failure_is_transient(answer: str) -> None:
    resolver = StaticResolver({"ollama": []} if answer == "empty" else {})
    summarizer = build(resolve=resolver, network=ScriptedNetwork())
    with pytest.raises(TransientError) as caught:
        summarizer.summarize(summary_input())
    assert caught.value.message == http.UNRESOLVED.format(host="ollama")


# -- the client ----------------------------------------------------------------------------


def test_client_ignores_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://192.168.1.10:3128")
    with stubbed(script_for("llama_cpp", content="ok")) as (summarizer, stub):
        assert summarizer.summarize(summary_input()).text == "ok"
        assert len(stub.requests) == 3


def test_client_never_follows_redirect() -> None:
    redirect = StubReply(302, b"", headers=(("Location", "http://example.com/"),))
    with stubbed({("GET", "/props"): [redirect]}) as (summarizer, stub):
        with pytest.raises(PermanentError) as caught:
            summarizer.summarize(summary_input())
        assert caught.value.message == http.REDIRECT.format(host="ollama:11434", status=302)
        assert len(stub.requests) == 1


def test_api_key_only_in_header(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    script = script_for("llama_cpp", content="ok")
    with stubbed(script, llm_api_key=SecretStr(KEY)) as (summarizer, stub):
        summarizer.summarize(summary_input(TRANSCRIPT, INSTRUCTIONS))
        assert [r.headers["authorization"] for r in stub.requests] == [f"Bearer {KEY}"] * 3
        for request in stub.requests:
            assert KEY not in request.path
            assert KEY.encode() not in request.body
    assert KEY not in caplog.text
    with stubbed({("GET", "/props"): [StubReply(401, b'{"error": "bad key"}')]}) as (
        refused,
        _,
    ):
        with pytest.raises(PermanentError) as caught:
            refused.summarize(summary_input())
        assert KEY not in caught.value.message


def test_no_key_no_authorization_header() -> None:
    with stubbed(script_for("llama_cpp", content="ok")) as (summarizer, stub):
        summarizer.summarize(summary_input())
        assert all("authorization" not in r.headers for r in stub.requests)


def test_cookies_not_kept() -> None:
    script = script_for("llama_cpp", content="ok")
    script[("GET", "/props")] = [
        StubReply(200, llama_props(131072).body, headers=(*JSON, ("Set-Cookie", "a=b; Path=/")))
    ]
    with stubbed(script) as (summarizer, stub):
        summarizer.summarize(summary_input())
        assert all("cookie" not in r.headers for r in stub.requests)


def test_metadata_over_cap_is_permanent() -> None:
    huge = StubReply(200, b'{"pad": "' + b"x" * (2 * 1024 * 1024) + b'"}')
    with stubbed({("GET", "/props"): [huge]}) as (summarizer, _):
        with pytest.raises(PermanentError) as caught:
            summarizer.summarize(summary_input())
        assert caught.value.message == http.TOO_LARGE.format(host="ollama:11434", mib=1)


@pytest.mark.parametrize(("status", "kind"), [(400, PermanentError), (500, TransientError)])
def test_error_body_never_copied(status: int, kind: type[Exception]) -> None:
    body = json.dumps({"error": {"message": "MARKECHO"}}).encode()
    with stubbed({("GET", "/props"): [StubReply(status, body)]}) as (summarizer, _):
        with pytest.raises(kind) as caught:
            summarizer.summarize(summary_input())
        assert "MARKECHO" not in str(caught.value)


def test_request_body_is_utf8_json() -> None:
    transcript = "Café ☕ 😀 end\u2028é"
    script = script_for("llama_cpp", content="ok")
    with stubbed(script) as (summarizer, stub):
        summarizer.summarize(summary_input(transcript, "Résumé."))
        expected = {
            "model": "example-model",
            "messages": [
                {"role": "system", "content": "Résumé."},
                {"role": "user", "content": transcript},
            ],
            "max_tokens": 8192,
            "stream": False,
        }
        sent = json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert stub.calls("POST", CHAT)[0].body == sent
        assert stub.calls("POST", LLAMA_COUNT)[0].body == sent
        assert stub.calls("POST", CHAT)[0].headers["content-type"] == "application/json"


def test_build_summarizer_makes_no_request(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    network = ScriptedNetwork()
    build(network=network, resolve=StaticResolver({"ollama": ["10.0.0.5"]}))
    assert network.connects == []
    lines = [r.getMessage() for r in caplog.records if r.name == "earmark.summarize.build"]
    assert lines == [
        "summaries: llama_cpp at ollama:11434, model example-model, output up to 8192 tokens, "
        "timeout 3600 s"
    ]


def test_build_summarizer_line_for_ollama(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    build(settings={"llm_backend": "ollama", "llm_context_tokens": 65536})
    lines = [r.getMessage() for r in caplog.records if r.name == "earmark.summarize.build"]
    assert lines[0].endswith(", num_ctx 65536")


def test_a_server_that_answers_a_list_is_unreadable() -> None:
    reply = StubReply(200, b"[]")
    with stubbed({("GET", "/props"): [reply]}) as (summarizer, _):
        with pytest.raises(PermanentError) as caught:
            summarizer.summarize(summary_input())
        assert "could not read the context size" in caught.value.message


def test_counts_must_be_positive_integers() -> None:
    script = {
        ("GET", "/props"): [llama_props(131072)],
        ("POST", LLAMA_COUNT): [llama_input_tokens(5)],
        ("POST", CHAT): [
            StubReply(
                200,
                b'{"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], '
                b'"usage": {"prompt_tokens": true, "completion_tokens": 20}}',
            )
        ],
    }
    with stubbed(script) as (summarizer, _):
        result = summarizer.summarize(summary_input())
        assert result.prompt_tokens is None  # a bool is not a count
        assert result.warnings
