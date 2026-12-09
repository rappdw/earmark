"""POST /v1/summaries/warm: the route, its states, its ordering, and what it never does."""

import logging
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest

from earmark.fakes import FakeWarmer
from earmark.summarize.warm import OllamaWarmer
from earmark.tokens import TokenStore
from earmark.v1_jobs import SUMMARIES_OFF
from tests.asgi_helpers import call_asgi
from tests.llm_stub import (
    LlmStub,
    StubReply,
    ollama_chat,
    ollama_error,
    ollama_load,
    ollama_version,
)
from tests.multipart_helpers import Part, content_type, multipart_body
from tests.summary_env import SummaryEnv, summary_env
from tests.v1_env import AUTH, CalledError

WARM = "/v1/summaries/warm"
GENERATE = ("POST", "/api/generate")
VERSION = ("GET", "/api/version")
CHAT = ("POST", "/api/chat")


def _post(v1: SummaryEnv, headers: dict[str, str] | None = None) -> Any:
    return v1.client.post(WARM, headers=headers)


def test_warm_operator_token_is_loading(tmp_path: Path) -> None:
    fake = FakeWarmer()
    with summary_env(tmp_path, warmer=fake) as v1:
        response = _post(v1)
    assert response.status_code == 202
    assert response.json() == {"state": "loading"}
    assert response.headers["cache-control"] == "no-store"
    assert fake.starts == ["operator"]


def test_warm_person_token_is_loading(tmp_path: Path) -> None:
    fake = FakeWarmer()
    with summary_env(tmp_path, warmer=fake) as v1:
        response = _post(v1, v1.person("alex"))
    assert response.status_code == 202
    assert response.json() == {"state": "loading"}
    assert response.headers["cache-control"] == "no-store"
    assert fake.starts == ["alex"]


@pytest.mark.parametrize("kind", ["missing", "wrong", "revoked"])
def test_warm_needs_a_valid_token(tmp_path: Path, kind: str) -> None:
    fake = FakeWarmer()
    with summary_env(tmp_path, warmer=fake) as v1:
        headers: dict[str, str] = {}
        if kind == "wrong":
            headers = {"Authorization": "Bearer wrong-token"}
        elif kind == "revoked":
            tokens = TokenStore(v1.jobs.database)
            token = tokens.add("alex")
            tokens.revoke("alex", keep_jobs=False)
            headers = {"Authorization": f"Bearer {token}"}
        result = call_asgi(v1.client.app, path=WARM, headers=headers, chunks=[b"x" * 100])
    assert result.status == 401
    assert "www-authenticate" in result.headers
    assert result.receive_calls == 0
    assert fake.starts == []


def test_warm_off_is_503(tmp_path: Path) -> None:
    with summary_env(tmp_path, backend="none") as v1:
        result = call_asgi(
            v1.client.app,
            path=WARM,
            headers={**AUTH, "Content-Type": "application/json"},
            chunks=[b'{"a": 1}'],
        )
    assert result.status == 503
    assert result.json() == {"detail": SUMMARIES_OFF}
    assert result.receive_calls == 0


def test_create_app_injected_warmer_ignored_when_off(tmp_path: Path) -> None:
    fake = FakeWarmer()
    with summary_env(tmp_path, backend="none", warmer=fake) as v1:
        response = _post(v1)
    assert response.status_code == 503
    assert response.json() == {"detail": SUMMARIES_OFF}
    assert fake.starts == []


@pytest.mark.parametrize("backend", ["llama_cpp", "vllm"])
def test_warm_always_loaded_contacts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    from earmark import fetch
    from tests.llm_stub import script_for

    hits: list[str] = []

    def refuse(*args: object, **kwargs: object) -> None:
        hits.append("called")
        raise CalledError("an outbound request was attempted")

    with LlmStub(script_for(backend, content="x")) as stub:
        monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", refuse)
        monkeypatch.setattr(fetch.NetworkTransport, "handle_request", refuse)
        monkeypatch.setattr(socket.socket, "connect", refuse)
        with summary_env(tmp_path, backend=backend) as v1:
            response = _post(v1)
        assert response.status_code == 202
        assert response.json() == {"state": "always_loaded"}
        assert response.headers["cache-control"] == "no-store"
        assert hits == []
        assert stub.requests == []
    assert [t for t in threading.enumerate() if t.name == "earmark-warm"] == []


_BODIES = {
    "none": (None, []),
    "json": ("application/json", [b'{"transcript": "t", "instructions": "i"}']),
    "bad-json": ("application/json", [b'{"transcript": ']),
    "multipart": (
        content_type(),
        [multipart_body([Part("file", b"ID3" + bytes(64), "a.flac", "audio/flac")])],
    ),
    "text": ("text/plain", [b"plain words"]),
    "octet-1mib": ("application/octet-stream", [b"\0" * 65536] * 16),
}


@pytest.mark.parametrize("name", list(_BODIES))
def test_warm_body_never_read(tmp_path: Path, name: str) -> None:
    kind, chunks = _BODIES[name]
    headers = dict(AUTH)
    if kind is not None:
        headers["Content-Type"] = kind
    fake = FakeWarmer()
    with summary_env(tmp_path, warmer=fake) as v1:
        result = call_asgi(v1.client.app, path=WARM, headers=headers, chunks=chunks)
    assert result.status == 202
    assert result.json() == {"state": "loading"}
    assert result.receive_calls == 0
    assert fake.starts == ["operator"]


def test_warm_large_body_through_testclient(tmp_path: Path) -> None:
    fake = FakeWarmer()
    with summary_env(tmp_path, warmer=fake) as v1:
        response = v1.client.post(
            WARM,
            content=b"\0" * (8 * 1024 * 1024),
            headers={"Content-Type": "application/octet-stream"},
        )
    assert response.status_code == 202
    assert response.json() == {"state": "loading"}


def _counts(v1: SummaryEnv) -> tuple[int, int]:
    with v1.jobs.database.connect() as conn:
        jobs = conn.execute("SELECT count(*) FROM jobs").fetchone()[0]
        tokens = conn.execute("SELECT count(*) FROM tokens").fetchone()[0]
    return int(jobs), int(tokens)


@pytest.mark.parametrize("variant", ["fake", "ollama"])
def test_warm_creates_nothing(tmp_path: Path, variant: str) -> None:
    script = {VERSION: [ollama_version("0.40.21")] * 5, GENERATE: [ollama_load()] * 5}
    with LlmStub(script) as stub:
        if variant == "fake":
            cm = summary_env(tmp_path, warmer=FakeWarmer())
        else:
            cm = summary_env(tmp_path, backend="ollama", stub=stub)
        with cm as v1:
            headers = v1.person("alex")
            before = (_counts(v1), v1.files(), v1.uploads)
            for body, kind in (
                (None, None),
                (b'{"transcript": "t", "instructions": "i"}', "application/json"),
                (b"ID3" + bytes(64), "audio/flac"),
                (b"plain", "text/plain"),
                (b"\0" * 1000, "application/octet-stream"),
            ):
                h = dict(headers)
                if kind is not None:
                    h["Content-Type"] = kind
                assert v1.client.post(WARM, content=body, headers=h).status_code == 202
                if isinstance(v1.warmer, OllamaWarmer):
                    assert v1.warmer.join(5)
            assert (_counts(v1), v1.files(), v1.uploads) == before


def test_warm_starts_after_the_body_is_sent(tmp_path: Path) -> None:
    events: list[str] = []

    class Ordered(FakeWarmer):
        def start(self, label: str, /) -> None:
            events.append("start")
            super().start(label)

    with summary_env(tmp_path, warmer=Ordered()) as v1:
        result = call_asgi(
            v1.client.app, path=WARM, headers=AUTH, on_send=lambda m: events.append(m["type"])
        )
    assert result.status == 202
    assert events == ["http.response.start", "http.response.body", "start"]


def test_warm_ollama_one_generate_after_the_answer(tmp_path: Path) -> None:
    hold = threading.Event()
    script = {
        VERSION: [StubReply(200, ollama_version("0.40.21").body, hold=hold)],
        GENERATE: [ollama_load()],
    }
    with LlmStub(script) as stub, summary_env(tmp_path, backend="ollama", stub=stub) as v1:
        response = _post(v1)
        assert response.status_code == 202  # the model server's reply is still held
        assert response.json() == {"state": "loading"}
        assert stub.wait_for(*VERSION)
        assert stub.calls(*GENERATE) == []
        hold.set()
        _join(v1)
        assert [(r.method, r.path) for r in stub.requests] == [VERSION, GENERATE]
        assert stub.calls(*GENERATE)[0].json() == {
            "model": "example-model:local",
            "options": {"num_ctx": 131072},
        }


def _join(v1: SummaryEnv) -> None:
    assert isinstance(v1.warmer, OllamaWarmer)
    assert v1.warmer.join(5)


def test_warm_two_calls_one_load(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    hold = threading.Event()
    script = {
        VERSION: [ollama_version("0.40.21")] * 2,
        GENERATE: [StubReply(200, ollama_load().body, hold=hold), ollama_load()],
    }
    with LlmStub(script) as stub, summary_env(tmp_path, backend="ollama", stub=stub) as v1:
        assert _post(v1).status_code == 202
        assert stub.wait_for(*GENERATE)
        second = _post(v1, v1.person("alex"))
        assert second.status_code == 202
        assert second.json() == {"state": "loading"}
        assert any(
            r.getMessage() == "summary model warm-up for alex: a load request is already in flight"
            for r in caplog.records
        )
        hold.set()
        _join(v1)
        assert len(stub.calls(*GENERATE)) == 1
        assert _post(v1).status_code == 202
        _join(v1)
        assert len(stub.calls(*GENERATE)) == 2  # the slot was freed


def test_warm_answer_is_the_same_in_every_load_state(tmp_path: Path) -> None:
    hold = threading.Event()
    script = {
        VERSION: [ollama_version("0.40.21")] * 3,
        GENERATE: [
            StubReply(200, ollama_load().body, hold=hold),
            ollama_error(500, "MARKECHO"),
            ollama_load(),
        ],
    }
    answers: list[tuple[int, bytes, dict[str, str]]] = []

    def call(v1: SummaryEnv) -> None:
        r = _post(v1)
        headers = {k: v for k, v in r.headers.items() if k != "date"}
        answers.append((r.status_code, r.content, headers))

    with LlmStub(script) as stub, summary_env(tmp_path, backend="ollama", stub=stub) as v1:
        call(v1)  # nothing in flight
        assert stub.wait_for(*GENERATE)
        call(v1)  # while the load is held
        hold.set()
        _join(v1)
        call(v1)  # after a successful load (this one fails)
        _join(v1)
        call(v1)  # after a failed load
        _join(v1)
    assert len(answers) == 4
    assert all(a == answers[0] for a in answers)
    assert answers[0][1] == b'{"state":"loading"}'


def test_warm_log_lines(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    script = {VERSION: [ollama_version("0.40.21")] * 2, GENERATE: [ollama_load()] * 2}
    with LlmStub(script) as stub, summary_env(tmp_path, backend="ollama", stub=stub) as v1:
        _post(v1)
        _join(v1)
        _post(v1, v1.person("alex"))
        _join(v1)
    lines = [r.getMessage() for r in caplog.records if "summary model warm-up" in r.getMessage()]
    assert lines[0] == "summary model warm-up for operator: loading"
    assert "summary model warm-up for operator: load request started" in lines
    assert "summary model warm-up for alex: loading" in lines
    assert "summary model warm-up for alex: load request started" in lines
    answered = [ln for ln in lines if "answered HTTP 200" in ln]
    assert len(answered) == 2
    assert all(re.search(r"after \d+\.\d s$", ln) for ln in answered)


def test_warm_does_not_hold_other_requests_or_shutdown(tmp_path: Path) -> None:
    hold = threading.Event()
    script = {
        VERSION: [ollama_version("0.40.21")] * 2,
        GENERATE: [StubReply(200, ollama_load().body, hold=hold), ollama_load()],
    }
    with LlmStub(script) as stub:
        cm = summary_env(tmp_path, backend="ollama", stub=stub)
        v1 = cm.__enter__()
        try:
            assert _post(v1).status_code == 202
            assert stub.wait_for(*GENERATE)
            started = time.monotonic()
            assert v1.client.get("/v1/whoami").status_code == 200
            assert time.monotonic() - started < 1
            started = time.monotonic()
            assert _post(v1).status_code == 202
            assert time.monotonic() - started < 1
            threads = [t for t in threading.enumerate() if t.name == "earmark-warm"]
            assert len(threads) == 1
            assert threads[0].daemon
        finally:
            started = time.monotonic()
            cm.__exit__(None, None, None)  # shutdown while the load is still held
            assert time.monotonic() - started < 2
        hold.set()
        _join(v1)


def test_summary_works_after_a_failed_warm(tmp_path: Path) -> None:
    script = {
        VERSION: [ollama_version("0.40.21")] * 2,
        GENERATE: [ollama_error(500, "MARKECHO")],
        CHAT: [ollama_chat("The summary.")],
    }
    with LlmStub(script) as stub, summary_env(tmp_path, backend="ollama", stub=stub) as v1:
        assert _post(v1).status_code == 202
        _join(v1)
        job_id = v1.submit_summary()
        assert v1.run().status == "done"
        assert v1.summary(job_id).json()["text"] == "The summary."


def test_whoami_is_1_4(tmp_path: Path) -> None:
    with summary_env(tmp_path) as v1:
        assert v1.client.get("/v1/whoami").json() == {"label": "operator", "api_version": "1.5"}


def test_warm_other_methods_405(tmp_path: Path) -> None:
    fake = FakeWarmer()
    with summary_env(tmp_path, warmer=fake) as v1:
        assert v1.client.get(WARM).status_code == 405
    assert fake.starts == []
