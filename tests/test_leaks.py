"""Instructions, destination addresses and direct URLs stay out of logs and pushes."""

import io
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from earmark.api.app import create_app
from earmark.audio import HttpAudioFetcher
from earmark.config import Settings
from earmark.errors import PermanentError
from earmark.fakes import FakeTranscriber, make_fake_backends
from earmark.fetch import MIB, PermanentFetchError
from earmark.jobs import NewJob
from earmark.log import configure_logging
from earmark.models import Job, Segment
from earmark.notify.ntfy import NtfyClient, NtfyNotifier, NtfyOptions
from tests.factories import new_podcast_job, new_upload_job, new_url_job, new_youtube_job
from tests.http_helpers import mock_fetcher
from tests.ntfy_stub import PUBLISHED, TOPIC_URL, json_reply
from tests.oauth_stub import TokenReply, TokenStub, token_json, token_stub_factory
from tests.pipeline_env import CANON, PipelineEnv, make_env
from tests.smtp_stub import REPLY_SENTINEL, SmtpStub, stub_factory, trusted_test_context

pytestmark = pytest.mark.usefixtures("restore_root_logging", "restore_library_loggers")

TOKEN = "leak-token-77aa"
INSTRUCTIONS = "INSTR-TOKEN-5c1e summarise the budget"
SECRET_TO = "zelda.secret@example.org"
MASKED_TO = "z…@example.org"
OTHER_TO = "you@example.org"
DIRECT_URL = "https://audio.example.net/private/PATH-TOKEN-91d2.mp3?sig=QUERY-TOKEN-a77b"
FILENAME = "FILE-TOKEN-3b8f.m4a"
TITLE = "TITLE-TOKEN-0d4e"
YOUTUBE_ID = "jNQXAC9IVRw"
YOUTUBE_URL = f"https://www.youtube.com/watch?v={YOUTUBE_ID}"
URL_TOKENS = ("PATH-TOKEN", "QUERY-TOKEN", "/private/", "?sig=")


@pytest.fixture
def log_stream() -> io.StringIO:
    stream = io.StringIO()
    configure_logging(
        "DEBUG", (), stream=stream
    )  # no secrets to redact: our own code must be clean
    return stream


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        api_token=SecretStr(TOKEN),
        data_dir=tmp_path / "data",
        allowed_recipients=(OTHER_TO, SECRET_TO),
    )


def _drive_requests(env: PipelineEnv, tmp_path: Path) -> None:
    """A JSON podcast request, a JSON URL request and an upload, run to done; then a failure."""
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_app(_settings(tmp_path), store=env.jobs), headers=headers) as client:
        podcast = client.post(
            "/transcriptions",
            json={"url": CANON, "to": SECRET_TO, "instructions": INSTRUCTIONS, "title": TITLE},
        )
        direct = client.post(
            "/transcriptions",
            json={"url": DIRECT_URL, "to": SECRET_TO, "instructions": INSTRUCTIONS},
        )
        upload = client.post(
            "/transcriptions",
            files={"file": (FILENAME, b"ID3" + bytes(500), "audio/mp4")},
            data={"to": SECRET_TO, "instructions": INSTRUCTIONS, "title": TITLE},
        )
        assert [r.status_code for r in (podcast, direct, upload)] == [202, 202, 202]
        client.get("/jobs")
        for _ in range(3):
            done = env.worker.run_once()
            assert done is not None
            assert done.status == "done"
        env.fakes.fetcher.fail_next(
            PermanentFetchError("audio URL on audio.example.net returned 404", host="x")
        )
        failing = client.post(
            "/transcriptions",
            json={"url": DIRECT_URL + "2", "to": SECRET_TO, "instructions": INSTRUCTIONS},
        )
        assert failing.status_code == 202
        failed = env.worker.run_once()
        assert failed is not None
        assert failed.status == "failed"
        client.get(f"/jobs/{failed.id}")


def test_instructions_never_logged(tmp_path: Path, log_stream: io.StringIO) -> None:
    _drive_requests(make_env(tmp_path), tmp_path)
    text = log_stream.getvalue()
    assert "enqueued job" in text  # the requests really were logged
    assert "INSTR-TOKEN" not in text
    assert "summarise the budget" not in text
    assert TITLE not in text
    assert FILENAME not in text


def test_recipient_masked_in_logs(tmp_path: Path, log_stream: io.StringIO) -> None:
    _drive_requests(make_env(tmp_path), tmp_path)
    text = log_stream.getvalue()
    assert MASKED_TO in text
    assert "zelda.secret" not in text
    assert SECRET_TO not in text


def test_direct_url_host_only_in_logs(tmp_path: Path, log_stream: io.StringIO) -> None:
    _drive_requests(make_env(tmp_path), tmp_path)
    text = log_stream.getvalue()
    assert "audio.example.net" in text
    for token in URL_TOKENS:
        assert token not in text


def test_direct_url_host_only_in_logs_real_fetcher(tmp_path: Path, log_stream: io.StringIO) -> None:
    served: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        served.append(str(request.url))
        if "gone" not in request.url.params and request.url.params.get("sig") == "QUERY-TOKEN-a77b":
            return httpx2.Response(200, headers={"Content-Type": "audio/mpeg"}, content=b"ID3abc")
        return httpx2.Response(404)

    fakes = make_fake_backends(tmp_path / "data")
    http = HttpAudioFetcher(fakes.artifacts, mock_fetcher(handler), max_bytes=MIB)
    env = make_env(tmp_path, fakes=fakes, backends=replace(fakes.backends(), fetcher=http))
    env.jobs.enqueue(new_url_job(DIRECT_URL, to=SECRET_TO, instructions=INSTRUCTIONS))
    env.jobs.enqueue(new_url_job(DIRECT_URL + "&gone=1", to=SECRET_TO))
    ok = env.worker.run_once()
    gone = env.worker.run_once()
    assert ok is not None
    assert gone is not None
    assert (ok.status, gone.status) == ("done", "failed")
    assert len(served) == 2  # the real URL, with its query, was requested...
    text = log_stream.getvalue()
    assert "audio.example.net" in text
    for token in URL_TOKENS:  # ...and appears nowhere in the logs
        assert token not in text
    assert gone.error is not None
    assert "audio.example.net" in gone.error
    for token in URL_TOKENS:
        assert token not in gone.error
    assert INSTRUCTIONS not in text


# -- pushes -------------------------------------------------------------------------------


def _ntfy_with_capture() -> tuple[NtfyNotifier, list[bytes]]:
    bodies: list[bytes] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(request.read())
        return json_reply(200, PUBLISHED)

    options = NtfyOptions.from_settings(Settings(_env_file=None, ntfy_url=SecretStr(TOPIC_URL)))
    assert options is not None
    client = NtfyClient(options, transport=httpx2.MockTransport(handler))
    return NtfyNotifier(client), bodies


def _enqueue_source(env: PipelineEnv, source: str) -> Job:
    new: NewJob
    if source == "podcast":
        new = new_podcast_job(CANON, to=SECRET_TO, instructions=INSTRUCTIONS, title=TITLE)
    elif source == "url":
        new = new_url_job(DIRECT_URL, to=SECRET_TO, instructions=INSTRUCTIONS, title=TITLE)
    elif source == "youtube":
        new = new_youtube_job(YOUTUBE_URL, to=SECRET_TO, instructions=INSTRUCTIONS, title=TITLE)
    else:
        with env.staging.begin_upload("m4a") as writer:
            writer.write(b"ID3" + bytes(200))
            staged = writer.commit()
        new = new_upload_job(
            staged.sha256,
            to=SECRET_TO,
            upload_file=staged.name,
            upload_name=FILENAME,
            instructions=INSTRUCTIONS,
            title=TITLE,
        )
    return env.jobs.enqueue(new).job


def _push_for(tmp_path: Path, source: str, status: str) -> str:
    notifier, bodies = _ntfy_with_capture()
    fakes = make_fake_backends(tmp_path / "data")
    env = make_env(tmp_path, fakes=fakes, backends=replace(fakes.backends(), notifier=notifier))
    job = _enqueue_source(env, source)
    if status == "failed":
        fakes.transcriber.fail_next(PermanentError(f"cannot decode {DIRECT_URL} for {FILENAME}"))
    ran = env.worker.run_once()
    assert ran is not None
    assert ran.id == job.id
    assert ran.status == status
    [body] = bodies
    payload = json.loads(body)
    return str(payload["title"]) + "\n" + str(payload["message"]) + "\n" + body.decode()


@pytest.mark.parametrize("status", ["done", "failed"])
@pytest.mark.parametrize("source", ["podcast", "upload", "url", "youtube"])
def test_push_has_no_instructions_url_path_or_address(
    tmp_path: Path, source: str, status: str
) -> None:
    text = _push_for(tmp_path, source, status)
    assert text
    for token in ("INSTR-TOKEN", "summarise", SECRET_TO, "zelda", *URL_TOKENS):
        assert token not in text
    assert text.count("@") == text.count("To: z…@example.org")
    assert "To: z…@example.org" in text
    if source == "url":
        assert "audio.example.net" in text


@pytest.mark.parametrize("source", ["podcast", "upload", "url", "youtube"])
def test_push_carries_no_instructions(tmp_path: Path, source: str) -> None:
    assert "INSTR-TOKEN" not in _push_for(tmp_path, source, "done")


@pytest.mark.parametrize("status", ["done", "failed"])
def test_direct_url_host_only_in_push(tmp_path: Path, status: str) -> None:
    text = _push_for(tmp_path, "url", status)
    assert "audio.example.net" in text
    for token in URL_TOKENS:
        assert token not in text
    if status == "done":
        assert "https://" not in text


def test_youtube_job_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    """Logs and the push: no instructions, a masked address, no URL, no guid."""
    notifier, bodies = _ntfy_with_capture()
    fakes = make_fake_backends(tmp_path / "data")
    env = make_env(tmp_path, fakes=fakes, backends=replace(fakes.backends(), notifier=notifier))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_app(_settings(tmp_path), store=env.jobs), headers=headers) as client:
        posted = client.post(
            "/transcriptions",
            json={
                "url": f"https://youtu.be/{YOUTUBE_ID}?si=SI-TOKEN-4e2a&t=9",
                "to": SECRET_TO,
                "instructions": INSTRUCTIONS,
                "title": TITLE,
            },
        )
        assert posted.status_code == 202
    ran = env.worker.run_once()
    assert ran is not None
    assert ran.status == "done"
    logs = log_stream.getvalue()
    assert f"YouTube video {YOUTUBE_ID}" in logs
    assert MASKED_TO in logs
    [body] = bodies
    push = body.decode()
    for text in (logs, push):
        assert "INSTR-TOKEN" not in text
        assert "summarise the budget" not in text
        assert "zelda.secret" not in text
        assert "SI-TOKEN" not in text
        assert "watch?v=" not in text
        assert "youtu.be" not in text
        assert "youtube:" not in text  # the guid
    assert "https://" not in push


def test_failed_push_scrubs_urls_from_the_reason(tmp_path: Path) -> None:
    text = _push_for(tmp_path, "upload", "failed")
    assert "Reason:" in text
    assert "PATH-TOKEN" not in text
    assert "QUERY-TOKEN" not in text


# -- the SMTP password (step 25) ---------------------------------------------------------

SMTP_PASSWORD = "abcd efgh ijkl mnop"
make_stub = pytest.fixture(stub_factory)


def _smtp_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "mail_backend": "smtp",
        "smtp_host": "smtp.test",
        "smtp_username": "mailer",
        "smtp_password": SecretStr(SMTP_PASSWORD),
        "smtp_from": "earmark@example.org",
        "resolver_backend": "fake",
        "fetch_backend": "fake",
        "youtube_backend": "fake",
        "asr_backend": "fake",
        "notify_backend": "fake",
        "api_token": SecretStr(TOKEN),
        "data_dir": tmp_path / "data",
        "allowed_recipients": (OTHER_TO,),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_smtp_password_never_leaks(
    tmp_path: Path,
    log_stream: io.StringIO,
    make_stub: Callable[..., SmtpStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    from earmark.cli import app
    from earmark.doctor import Probes, run_doctor
    from earmark.mail.smtp import SmtpMailer, SmtpOptions

    stub = make_stub(auth_reply="535 5.7.8 rejected the password {password} for {user}")
    settings = _smtp_settings(tmp_path)
    options = SmtpOptions.from_settings(settings)
    mailer = SmtpMailer(
        options, socket_factory=stub.socket_factory, context_factory=trusted_test_context
    )
    fakes = make_fake_backends(tmp_path / "data")
    env = make_env(tmp_path, fakes=fakes, backends=replace(fakes.backends(), mailer=mailer))
    env.jobs.enqueue(new_podcast_job(CANON, to=OTHER_TO))
    failed = env.worker.run_once()
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error is not None
    assert "EARMARK_SMTP_PASSWORD" in failed.error  # it names the setting, never the value
    assert {auth[1] for auth in stub.auth} == {SMTP_PASSWORD}  # the stub did get it

    # Doctor, offline and online (the stub rejects the login again).
    probes = Probes(
        smtp_socket_factory=stub.socket_factory,
        smtp_context_factory=trusted_test_context,
        timeout_s=5.0,
    )
    doctor = [
        r.detail
        for online in (False, True)
        for r in run_doctor(settings, online=online, probes=probes)
    ]

    # `earmark config`, with the password in the environment.
    monkeypatch.setenv("EARMARK_SMTP_PASSWORD", SMTP_PASSWORD)
    monkeypatch.setenv("EARMARK_DATA_DIR", str(tmp_path / "data"))
    config = CliRunner().invoke(app, ["config"])
    assert config.exit_code == 0
    assert "EARMARK_SMTP_PASSWORD=**********" in config.stdout

    pushes = [repr(call.job) for call in fakes.notifier.calls]
    haystacks = [
        log_stream.getvalue(),
        failed.error,
        repr(failed),
        config.output,
        *doctor,
        *pushes,
    ]
    for text in haystacks:
        assert SMTP_PASSWORD not in text
        assert "efgh" not in text
    assert "smtp session failed" in log_stream.getvalue()  # the DEBUG log captured the run


# -- the OAuth client secret, the access token and the initial response (step 38) ------------

CLIENT_SECRET = "CLIENT-SECRET-SENTINEL-2b7e"
ACCESS_TOKENS = ("ACCESS-TOKEN-SENTINEL-9c41", "ACCESS-TOKEN-SENTINEL-77aa")
make_token_stub = pytest.fixture(token_stub_factory)


def test_xoauth2_secrets_never_leak(
    tmp_path: Path,
    log_stream: io.StringIO,
    make_stub: Callable[..., SmtpStub],
    make_token_stub: Callable[..., TokenStub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    from pydantic import SecretStr as Secret
    from typer.testing import CliRunner

    from earmark.cli import app
    from earmark.doctor import Probes, run_doctor
    from earmark.mail.oauth import xoauth2_initial_response
    from earmark.mail.smtp import SmtpMailer, SmtpOptions
    from tests.mail_file_helpers import ADDRESS, xoauth2_settings

    files = tmp_path / "files"
    files.mkdir()
    settings = xoauth2_settings(
        files,
        secret=CLIENT_SECRET.encode() + b"\n",
        data_dir=tmp_path / "data",
        api_token=Secret(TOKEN),
        allowed_recipients=(OTHER_TO,),
        resolver_backend="fake",
        fetch_backend="fake",
        youtube_backend="fake",
        asr_backend="fake",
        notify_backend="fake",
    )
    smtp = make_stub(auth_mechanisms="XOAUTH2", accept_tokens=frozenset())  # refuses and echoes
    ok_tokens = make_token_stub(
        *(
            TokenReply(body=token_json(t, echo=f"{CLIENT_SECRET} {REPLY_SENTINEL}"))
            for t in ACCESS_TOKENS
        )
    )
    bad_tokens = make_token_stub(
        TokenReply(
            status=400, body=json.dumps({"error": f"{CLIENT_SECRET} {REPLY_SENTINEL}"}).encode()
        )
    )

    def mailer(tokens: TokenStub) -> SmtpMailer:
        return SmtpMailer(
            SmtpOptions.from_settings(settings),
            socket_factory=smtp.socket_factory,
            context_factory=trusted_test_context,
            token_socket_factory=tokens.socket_factory,
        )

    # (1) every token refused: fails permanently after the one retry.
    fakes = make_fake_backends(tmp_path / "data")
    env = make_env(
        tmp_path, fakes=fakes, backends=replace(fakes.backends(), mailer=mailer(ok_tokens))
    )
    env.jobs.enqueue(new_podcast_job(CANON, to=OTHER_TO))
    refused = env.worker.run_once()
    assert refused is not None
    assert (refused.status, refused.error is not None) == ("failed", True)
    assert refused.error is not None
    assert "EARMARK_MAIL_CONFIG" in refused.error

    # (2) the token endpoint answers 400.
    two = tmp_path / "two"
    two.mkdir()
    fakes2 = make_fake_backends(two / "data")
    env2 = make_env(
        two, fakes=fakes2, backends=replace(fakes2.backends(), mailer=mailer(bad_tokens))
    )
    env2.jobs.enqueue(new_podcast_job(CANON, to=OTHER_TO))
    bad = env2.worker.run_once()
    assert bad is not None
    assert (bad.status, bad.error is not None) == ("failed", True)
    assert bad.error is not None
    assert "EARMARK_MAIL_CONFIG" in bad.error

    # (3) doctor, offline and online.
    probes = Probes(
        smtp_socket_factory=smtp.socket_factory,
        smtp_context_factory=trusted_test_context,
        oauth_socket_factory=ok_tokens.socket_factory,
        timeout_s=5.0,
    )
    doctor = [
        r.detail
        for online in (False, True)
        for r in run_doctor(settings, online=online, probes=probes)
    ]

    # (4) `earmark config` with the xoauth2 environment.
    monkeypatch.setenv("EARMARK_SMTP_AUTH", "xoauth2")
    monkeypatch.setenv("EARMARK_MAIL_CONFIG", str(files / "mail.json"))
    monkeypatch.setenv("EARMARK_MAIL_ACCOUNT", "earmark")
    monkeypatch.setenv("EARMARK_DATA_DIR", str(tmp_path / "data"))
    config = CliRunner().invoke(app, ["config"])
    assert config.exit_code == 0

    # (5) the pushes.
    pushes = [repr(call.job) for call in (*fakes.notifier.calls, *fakes2.notifier.calls)]

    marks = [CLIENT_SECRET, *ACCESS_TOKENS, REPLY_SENTINEL]
    marks += [
        xoauth2_initial_response(ADDRESS, Secret(t)).get_secret_value() for t in ACCESS_TOKENS
    ]
    marks.append(base64.b64encode(f"client-0f9a:{CLIENT_SECRET}".encode()).decode())
    haystacks = [
        log_stream.getvalue(),
        refused.error,
        bad.error,
        repr(refused),
        repr(bad),
        config.output,
        *doctor,
        *pushes,
    ]
    for text in haystacks:
        for mark in marks:
            assert mark not in text, mark

    # The test is not vacuous: the stubs did receive every value.
    assert {t for _, t, _ in smtp.xoauth2} >= set(ACCESS_TOKENS)
    assert smtp.xoauth2_raw
    assert any(
        CLIENT_SECRET in base64.b64decode(r.headers["authorization"].split()[1]).decode()
        for r in ok_tokens.requests
    )
    assert (
        "smtp session failed" in log_stream.getvalue()
        or "refused the XOAUTH2" in log_stream.getvalue()
    )
    assert "EARMARK_MAIL_CONFIG" in config.output


def _transcript_env(tmp_path: Path) -> PipelineEnv:
    fakes = make_fake_backends(tmp_path / "data")
    fakes.transcriber = FakeTranscriber(
        fakes.artifacts, segments=[Segment(start=0, end=5, text="SPOKEN-TOKEN-6e1f and more words")]
    )
    return make_env(tmp_path, fakes=fakes)


def test_transcript_route_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    env = _transcript_env(tmp_path)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_app(_settings(tmp_path), store=env.jobs), headers=headers) as client:
        podcast = client.post(
            "/transcriptions", json={"url": CANON, "to": SECRET_TO, "instructions": INSTRUCTIONS}
        )
        upload = client.post(
            "/transcriptions",
            files={"file": (FILENAME, b"ID3" + bytes(500), "audio/mp4")},
            data={"to": SECRET_TO, "instructions": INSTRUCTIONS},
        )
        for _ in range(2):
            done = env.worker.run_once()
            assert done is not None
            assert done.status == "done"
        env.fakes.fetcher.fail_next(PermanentFetchError("audio URL returned 404", host="x"))
        failing = client.post(
            "/transcriptions",
            json={"url": DIRECT_URL, "to": SECRET_TO, "instructions": INSTRUCTIONS},
        )
        failed = env.worker.run_once()
        assert failed is not None
        assert failed.status == "failed"
        ids = [r.json()["job_id"] for r in (podcast, upload, failing)]
        mark = log_stream.tell()
        bodies: list[tuple[int, str]] = []
        for job_id in [*ids, "a" * 32]:
            for fmt in ("note", "text", "json", "xml"):
                got = client.get(f"/jobs/{job_id}/transcript", params={"format": fmt})
                bodies.append((got.status_code, got.text))
        log_stream.seek(mark)
        text = log_stream.read()
    assert "transcript served as note" in text
    for secret in ("SPOKEN-TOKEN", "INSTR-TOKEN", SECRET_TO, MASKED_TO):
        assert secret not in text
    for status, body in bodies:
        assert INSTRUCTIONS not in body
        assert "INSTR-TOKEN" not in body
        assert SECRET_TO not in body
        if status != 200:
            assert "SPOKEN-TOKEN" not in body
    assert {s for s, _ in bodies} == {200, 404, 409, 422}


def test_unreadable_cache_logs_no_content(tmp_path: Path, log_stream: io.StringIO) -> None:
    env = _transcript_env(tmp_path)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_app(_settings(tmp_path), store=env.jobs), headers=headers) as client:
        posted = client.post("/transcriptions", json={"url": CANON, "to": SECRET_TO})
        job = env.worker.run_once()
        assert job is not None
        assert job.status == "done"
        path = env.fakes.artifacts.transcript_json_path(job.episode_key or "")
        path.write_text('"SPOKEN-TOKEN-6e1f"')
        mark = log_stream.tell()
        got = client.get(f"/jobs/{posted.json()['job_id']}/transcript")
        log_stream.seek(mark)
        text = log_stream.read()
    assert got.status_code == 500
    assert "unreadable" in text
    for haystack in (text, got.text):
        for banned in ("SPOKEN-TOKEN", "Traceback", "input_value"):
            assert banned not in haystack


def test_api_client_leaks_no_token(tmp_path: Path, log_stream: io.StringIO) -> None:
    from earmark import api_client as ac
    from earmark.models import TranscriptionRequest
    from tests.api_client_helpers import CLIENT_TOKEN, api_settings, in_process_transport

    token = SecretStr(CLIENT_TOKEN)
    url = "https://earmark.example.com"
    messages: list[str] = []

    def attempt(call: Callable[[], object]) -> None:
        try:
            call()
        except ac.ApiError as exc:
            for text in (exc.message, str(exc), repr(exc)):
                assert CLIENT_TOKEN not in text
            messages.append(exc.message)

    app = create_app(api_settings(tmp_path / "data"))
    real = ac.ApiClient(url, token, transport=in_process_transport(app))
    with real:
        accepted = real.submit_url(TranscriptionRequest(url=DIRECT_URL, to=OTHER_TO))
        attempt(lambda: real.submit_url(TranscriptionRequest(url=DIRECT_URL, to="x@example.com")))
        real.list_jobs(limit=5, status=None)
        real.get_job(accepted.job_id)
        attempt(lambda: real.get_job("a" * 32))
        attempt(lambda: real.transcript(accepted.job_id, "note"))
    wrong_app = create_app(api_settings(tmp_path / "other", token="another-token-123"))
    with ac.ApiClient(url, token, transport=in_process_transport(wrong_app)) as wrong:
        attempt(lambda: wrong.list_jobs(limit=1, status=None))

    def echo(request: httpx2.Request) -> httpx2.Response:
        seen = request.headers.get("authorization")
        path = request.url.path
        if path == "/401":
            return httpx2.Response(401, json={"detail": f"seen {seen}"})
        if path == "/422":
            return httpx2.Response(422, json={"detail": f"seen {seen}"})
        if path == "/500":
            return httpx2.Response(500, json={"detail": f"seen {seen}"})
        if path == "/302":
            return httpx2.Response(302, headers={"Location": f"http://x.example.net/{seen}"})
        return httpx2.Response(200, text=f"not json {seen}")

    with ac.ApiClient(url, token, transport=httpx2.MockTransport(echo)) as stub:
        for path in ("/401", "/422", "/500", "/302", "/other"):
            attempt(lambda path=path: stub._call("GET", path, expected=200))  # type: ignore[misc]
        attempt(lambda: stub.list_jobs(limit=1, status=None))
    assert any("seen Bearer **********" in m for m in messages)

    def boom(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"boom {CLIENT_TOKEN}", request=request)

    with ac.ApiClient(url, token, transport=httpx2.MockTransport(boom)) as broken:
        attempt(lambda: broken.list_jobs(limit=1, status=None))
    assert CLIENT_TOKEN not in log_stream.getvalue()


# -- /v1 ------------------------------------------------------------------------------------

V1_NAME = "MARKNAME-q7.flac"
V1_PROMPT = "MARKPROMPT-4e1a " + "x" * 984
V1_TEXT = "MARKTEXT-b83d the quarterly numbers"


def _v1_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_v1_job_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.v1_env import v1_env

    segments = (Segment(start=0.0, end=3.0, text=V1_TEXT),)
    with v1_env(tmp_path, segments=segments) as v1:
        job_id = v1.submit(filename=V1_NAME, initial_prompt=V1_PROMPT, language="en")
        done = v1.run()
        assert done.status == "done"
        assert done.upload_name is None
        v1.client.get(f"/v1/jobs/{job_id}")
        as_json = v1.transcript(job_id)
        as_text = v1.transcript(job_id, "text")
        assert V1_TEXT in as_json.text
        assert V1_TEXT in as_text.text
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 200
        v1.client.get(f"/v1/jobs/{job_id}")
        v1.transcript(job_id)
        # a failed job logs nothing of the request either
        v1.fakes.transcriber.fail_next(PermanentError("transcription failed"))
        failed_id = v1.submit(filename=V1_NAME, initial_prompt=V1_PROMPT[:-1] + "y", language="en")
        assert v1.run().id == failed_id
        files = _v1_bytes(tmp_path / "data")
    text = log_stream.getvalue()
    assert "enqueued job" in text  # the requests really were logged
    assert "purged" in text
    for marker in ("MARKNAME", "MARKPROMPT", "MARKTEXT"):
        assert marker not in text
    assert V1_NAME not in text
    # after the purge nothing of the first job is on disk, the database and its log included
    assert "earmark.db" in files
    for name, data in files.items():
        for needle in (b"MARKNAME", b"MARKTEXT"):
            assert needle not in data, (name, needle)
    # the first job's prompt is gone; the failed job's (kept until it is deleted) is the only copy
    assert sum(data.count(b"MARKPROMPT-4e1a") for data in files.values()) <= 1


def test_v1_job_purge_leaves_no_prompt_in_the_database(tmp_path: Path) -> None:
    from tests.v1_env import v1_env

    with v1_env(tmp_path) as v1:
        job_id = v1.submit(filename=V1_NAME, initial_prompt=V1_PROMPT)
        v1.run()
        before = _v1_bytes(tmp_path / "data")
        assert any(b"MARKPROMPT" in data for data in before.values())  # the check can see it
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 200
        after = _v1_bytes(tmp_path / "data")
    assert all(b"MARKPROMPT" not in data for data in after.values())


def test_v1_enqueue_log_line(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.v1_env import v1_env

    with v1_env(tmp_path) as v1:
        job_id = v1.submit(initial_prompt="p", language="de", payload=b"ID3" + bytes(61))
    lines = [ln for ln in log_stream.getvalue().splitlines() if "enqueued job" in ln]
    assert len(lines) == 1
    assert lines[0].endswith(
        f"enqueued job {job_id}: upload of 64 bytes, no delivery (created=True)"
    )


# -- links (step 43) -----------------------------------------------------------------------

LINK_APPLE = "https://podcasts.apple.com/us/podcast/id1200361736?i=1000655720058"
LINK_YT_ID = "k3Jx9Qp2LmA"
LINK_DIRECT = "https://audio.example.net/MARKPATH/x.mp3?sig=MARKQUERY"


def test_v1_link_job_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    from earmark.fakes import FakeYoutubeSource
    from earmark.youtube.links import youtube_episode
    from tests.v1_env import v1_env

    fakes = make_fake_backends(tmp_path / "data")
    apple = fakes.resolver.resolve(LINK_APPLE).model_copy(update={"title": "MARKTITLE-ap"})
    fakes.resolver = type(fakes.resolver)(episodes={LINK_APPLE: apple})
    fakes.youtube = FakeYoutubeSource(
        episodes={
            LINK_YT_ID: youtube_episode(
                LINK_YT_ID,
                title="MARKTITLE-yt",
                channel="MARKCHANNEL",
                published_at=None,
                published_date_only=False,
                duration_s=None,
            )
        }
    )
    segments = (Segment(start=0.0, end=3.0, text=V1_TEXT),)
    with v1_env(tmp_path, fakes=fakes, segments=segments) as v1:
        person = v1.person("alex")
        token = person["Authorization"].removeprefix("Bearer ")
        ids = [
            v1.submit_link(LINK_APPLE, headers=person, initial_prompt=V1_PROMPT),
            v1.submit_link(f"https://youtu.be/{LINK_YT_ID}", headers=person),
            v1.submit_link(LINK_DIRECT, headers=person),
        ]
        for job_id in ids:
            assert v1.run().id == job_id
            assert v1.client.get(f"/v1/jobs/{job_id}", headers=person).status_code == 200
            assert V1_TEXT in v1.transcript(job_id, headers=person).text
            assert V1_TEXT in v1.transcript(job_id, "text", headers=person).text
        # a failed link job logs nothing of the request either
        v1.fakes.fetcher.fail_next(
            PermanentFetchError("audio request failed", host="audio.example.net")
        )
        failed = v1.submit_link(LINK_DIRECT + "2", headers=person)
        assert v1.run().id == failed
        before = _v1_bytes(tmp_path / "data")
        assert any(b"MARKTITLE-ap" in data for data in before.values())  # the check can see it
        assert any(b"MARKPATH" in data for data in before.values())
        for job_id in (*ids, failed):
            assert v1.client.delete(f"/v1/jobs/{job_id}", headers=person).status_code == 200
        v1.jobs.checkpoint()
        files = _v1_bytes(tmp_path / "data")
    text = log_stream.getvalue()
    assert "enqueued job" in text
    assert "audio.example.net" in text  # a direct URL appears as its host
    assert "YouTube video " + LINK_YT_ID in text
    for marker in (
        "MARKPROMPT",
        "MARKTEXT",
        "MARKTITLE",
        "MARKCHANNEL",
        "MARKPATH",
        "MARKQUERY",
        "sig=",
        token,
    ):
        assert marker not in text, marker
    # after the purge nothing of the title or the link is on disk, the database included
    assert "earmark.db" in files
    for name, data in files.items():
        for needle in (b"MARKTITLE", b"MARKPATH", b"MARKQUERY", b"MARKPROMPT", b"MARKTEXT"):
            assert needle not in data, (name, needle)


# -- calls and whoami (step 39) ------------------------------------------------------------

CALL_NEAR_NAME = "MARKNEAR-q7.wav"
CALL_FAR_NAME = "MARKFAR-2c.wav"


def test_v1_call_job_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.calls_env import call_env, scripted
    from tests.wav_helpers import square, wav_bytes

    near = wav_bytes(square(16384))
    far = wav_bytes(square(8192))
    fakes = scripted(
        tmp_path / "data",
        near=(near, (Segment(start=0.0, end=3.0, text="MARKTEXT-near hello there"),)),
        far=(far, (Segment(start=3.0, end=6.0, text="MARKTEXT-far good morning"),)),
    )
    with call_env(tmp_path, fakes=fakes) as v1:
        job_id = v1.submit_call(
            near,
            far,
            near_name=CALL_NEAR_NAME,
            far_name=CALL_FAR_NAME,
            initial_prompt=V1_PROMPT,
            language="en",
        )
        done = v1.run()
        assert done.status == "done"
        assert done.upload_name is None
        v1.client.get(f"/v1/jobs/{job_id}")
        as_json = v1.transcript(job_id)
        as_text = v1.transcript(job_id, "text")
        assert "MARKTEXT-near" in as_json.text  # the check can see it
        assert "MARKTEXT-far" in as_text.text
        assert v1.client.get(f"/v1/jobs/{job_id}/summary").status_code == 409
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 200
        v1.client.get(f"/v1/jobs/{job_id}")
        v1.transcript(job_id)
        # a call whose far channel is not audio fails at the meter, and logs nothing of it
        failed_id = v1.submit_call(
            near,
            b"ID3" + bytes(64),
            near_name=CALL_NEAR_NAME,
            far_name=CALL_FAR_NAME,
            initial_prompt=V1_PROMPT[:-1] + "y",
            language="en",
        )
        failed = v1.run()
        assert (failed.id, failed.status) == (failed_id, "failed")
        assert failed.error is not None
        assert "MARK" not in failed.error
        files = _v1_bytes(tmp_path / "data")
    text = log_stream.getvalue()
    for expected in ("enqueued job", "call merged", "near channel: peak", "purged"):
        assert expected in text, expected
    for marker in ("MARKNEAR", "MARKFAR", "MARKPROMPT", "MARKTEXT"):
        assert marker not in text
    assert "earmark.db" in files
    for name, data in files.items():
        for needle in (b"MARKTEXT", b"MARKNEAR", b"MARKFAR"):
            assert needle not in data, (name, needle)
    assert sum(data.count(b"MARKPROMPT-4e1a") for data in files.values()) <= 1


def test_v1_call_log_lines(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.calls_env import call_env
    from tests.wav_helpers import silence, square, wav_bytes

    with call_env(tmp_path) as v1:
        job_id = v1.submit_call(wav_bytes(square(16384)), wav_bytes(silence()))
        v1.run()
    text = log_stream.getvalue()
    assert f"enqueued job {job_id}: call of " in text
    assert ", harmonize on, no delivery (created=True)" in text
    assert f"job {job_id}: near channel: peak -6.0 dBFS, transcribed" in text
    assert f"job {job_id}: far channel: no signal, skipped" in text
    assert f"job {job_id}: call merged: " in text
    assert " segments (" in text
    assert ", harmonize on, 0 dropped, " in text


def test_whoami_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.v1_env import TOKEN as V1_TOKEN
    from tests.v1_env import v1_env

    with v1_env(tmp_path) as v1:
        marker = log_stream.tell()
        for _ in range(3):
            assert v1.client.get("/v1/whoami").status_code == 200
        text = log_stream.getvalue()[marker:]
    assert "whoami" not in text
    assert V1_TOKEN not in log_stream.getvalue()
    assert "operator" not in text


# -- summaries (step 37) --------------------------------------------------------------------

SUMMARY_TRANSCRIPT = "MARKTRANSCRIPT-" + "t" * 20_000
SUMMARY_INSTRUCTIONS = "MARKINSTR-" + "i" * 200
SUMMARY_OUTPUT = "MARKOUTPUT-" + "o" * 200


def test_summary_job_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    from earmark.cli import app as cli_app
    from tests.summary_env import summary_env, summary_fakes

    fakes = summary_fakes(tmp_path, text=SUMMARY_OUTPUT)
    with summary_env(tmp_path, fakes=fakes, no_dedupe=True) as v1:
        job_id = v1.submit_summary(transcript=SUMMARY_TRANSCRIPT, instructions=SUMMARY_INSTRUCTIONS)
        assert v1.run().status == "done"
        assert v1.client.get(f"/v1/jobs/{job_id}").status_code == 200
        served = v1.summary(job_id)
        assert "MARKOUTPUT" in served.text  # the check can see it
        assert v1.transcript(job_id).status_code == 409
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 200
        assert v1.summary(job_id).status_code == 410
        # a failed job logs and records nothing of the request either
        fakes.summarizer.fail_next(PermanentError("summarising failed"))
        failed = v1.submit_summary(
            transcript=SUMMARY_TRANSCRIPT + "x", instructions=SUMMARY_INSTRUCTIONS
        )
        assert v1.run().status == "failed"
        # a rejected request is not logged with its text either
        refused = v1.post_summary(transcript=" ", instructions=SUMMARY_INSTRUCTIONS)
        assert refused.status_code == 422
        errors = [
            v1.client.get(f"/v1/jobs/{failed}").text,
            v1.client.get(f"/jobs/{failed}").text,
            refused.text,
        ]
        listing = v1.client.get("/jobs").text
        files = _v1_bytes(tmp_path / "data")
        from typer.testing import CliRunner

        shown = CliRunner().invoke(cli_app, ["jobs"], env={"EARMARK_DATA_DIR": str(v1.data_dir)})
    text = log_stream.getvalue()
    assert "enqueued job" in text  # the requests really were logged
    assert "summary of" in text
    assert "purged" in text
    for marker in ("MARKTRANSCRIPT", "MARKINSTR", "MARKOUTPUT"):
        assert marker not in text
        for shown_text in (*errors, listing, shown.output):
            assert marker not in shown_text
        # after the purge and the failure, nothing is on disk, the database and its log included
        assert "earmark.db" in files
        for name, data in files.items():
            assert marker.encode() not in data, (name, marker)


def test_summary_job_leaks_nothing_on_stub(tmp_path: Path, log_stream: io.StringIO) -> None:
    from typer.testing import CliRunner

    from earmark.cli import app as cli_app
    from tests.llm_stub import (
        CHAT,
        LLAMA_COUNT,
        LlmStub,
        StubReply,
        chat_completion,
        llama_input_tokens,
        llama_props,
    )
    from tests.summary_env import summary_env

    key = "sentinel-llm-key-37"
    echo = f"echo {SUMMARY_TRANSCRIPT} {SUMMARY_INSTRUCTIONS} {SUMMARY_OUTPUT}"
    script = {
        ("GET", "/props"): [llama_props(131072)] * 3,
        ("POST", LLAMA_COUNT): [llama_input_tokens(100)] * 3,
        ("POST", CHAT): [
            chat_completion(SUMMARY_OUTPUT),
            StubReply(400, json.dumps({"error": {"message": echo}}).encode()),
            StubReply(500, json.dumps({"error": echo}).encode()),
        ],
    }
    with (
        LlmStub(script) as stub,
        summary_env(
            tmp_path,
            backend="llama_cpp",
            stub=stub,
            no_dedupe=True,
            max_attempts=1,
            settings_overrides={"llm_api_key": key},
        ) as v1,
    ):
        job_id = v1.submit_summary(transcript=SUMMARY_TRANSCRIPT, instructions=SUMMARY_INSTRUCTIONS)
        assert v1.run().status == "done"
        assert "MARKOUTPUT" in v1.summary(job_id).text  # the check can see it
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 200
        failed = []
        for suffix in ("x", "y"):
            failed.append(
                v1.submit_summary(
                    transcript=SUMMARY_TRANSCRIPT + suffix, instructions=SUMMARY_INSTRUCTIONS
                )
            )
            assert v1.run().status == "failed"
        errors = [
            *(v1.client.get(f"/v1/jobs/{j}").text for j in failed),
            *(v1.client.get(f"/jobs/{j}").text for j in failed),
        ]
        listing = v1.client.get("/jobs").text
        files = _v1_bytes(tmp_path / "data")
        shown = CliRunner().invoke(cli_app, ["jobs"], env={"EARMARK_DATA_DIR": str(v1.data_dir)})
        assert all(r.headers["authorization"] == f"Bearer {key}" for r in stub.requests)
        assert stub.unscripted == []
    text = log_stream.getvalue()
    assert "summary of" in text
    assert "MARKECHO" not in text
    for marker in ("MARKTRANSCRIPT", "MARKINSTR", "MARKOUTPUT", key):
        assert marker not in text
        for shown_text in (*errors, listing, shown.output):
            assert marker not in shown_text
        assert "earmark.db" in files
        for name, data in files.items():
            assert marker.encode() not in data, (name, marker)
    assert all(
        "the model server at 127.0.0.1:11434" in e for e in (json.loads(errors[0])["error"],)
    )


def test_summary_enqueue_log_line(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.summary_env import summary_env

    with summary_env(tmp_path) as v1:
        job_id = v1.submit_summary(transcript="t" * 30, instructions="i" * 12)
        v1.post_summary(transcript="t" * 30, instructions="i" * 12)  # a dedupe hit
    lines = [ln for ln in log_stream.getvalue().splitlines() if "enqueued job" in ln]
    assert len(lines) == 2
    assert lines[0].endswith(
        f"enqueued job {job_id}: summary of 30 transcript and 12 instructions characters, "
        "no delivery (created=True)"
    )
    assert lines[1].endswith(
        f"enqueued job {job_id}: summary of 30 transcript and 12 instructions characters, "
        "no delivery (created=False)"
    )


# -- person tokens (step 40) ---------------------------------------------------------------


def test_person_enqueue_log_line(tmp_path: Path, log_stream: io.StringIO) -> None:
    from tests.v1_env import v1_env

    with v1_env(tmp_path) as v1:
        headers = v1.person("alex")
        job_id = str(v1.post(headers=headers, payload=b"ID3" + bytes(61)).json()["job_id"])
    lines = [ln for ln in log_stream.getvalue().splitlines() if "enqueued job" in ln]
    assert len(lines) == 1
    assert lines[0].endswith(
        f"enqueued job {job_id}: upload of 64 bytes, no delivery (created=True) for alex"
    )


def test_person_tokens_leak_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    import json
    import sqlite3
    from contextlib import closing

    from typer.testing import CliRunner

    from earmark.cli import app
    from earmark.tokens import token_sha256
    from tests.calls_env import call_env
    from tests.wav_helpers import square, wav_bytes

    runner = CliRunner()
    collected: list[str] = []

    def cli(*args: str) -> str:
        result = runner.invoke(app, ["token", *args])
        configure_logging("DEBUG", (), stream=log_stream)  # the command replaced the handler
        assert result.exit_code == 0, result.stderr
        collected.extend((result.stderr, result.stdout if args[0] == "list" else ""))
        return result.stdout

    def seen(response: Any) -> Any:
        collected.append(response.text)
        collected.append(repr(sorted(response.headers.items())))
        return response

    summaries = {"llm_backend": "fake", "llm_model": "example-model"}
    with call_env(tmp_path, settings_overrides=summaries) as v1:
        first = cli("add", "alex").strip()
        second = cli("rotate", "alex").strip()
        for token in (first, second):
            assert token.startswith("earmark_")
        old = {"Authorization": f"Bearer {first}"}
        new = {"Authorization": f"Bearer {second}"}
        client = v1.client
        assert seen(client.get("/v1/whoami", headers=old)).status_code == 401
        operator_job = v1.submit(payload=wav_bytes(square(9000)))
        job = seen(v1.post(headers=new, payload=wav_bytes(square(9001)))).json()["job_id"]
        seen(v1.post_call(wav_bytes(square(9002)), wav_bytes(square(9003)), headers=new))
        body = json.dumps({"transcript": "t", "instructions": "i"}).encode()
        seen(
            client.post(
                "/v1/summaries",
                content=body,
                headers={**new, "Content-Type": "application/json"},
            )
        )
        v1.run_all()
        for path in (f"/v1/jobs/{job}", f"/v1/jobs/{job}/transcript", "/v1/whoami"):
            assert seen(client.get(path, headers=new)).status_code == 200
        assert seen(client.get("/jobs", headers=new)).status_code == 403
        assert seen(client.get(f"/v1/jobs/{operator_job}", headers=new)).status_code == 404
        assert seen(client.delete(f"/v1/jobs/{job}", headers=new)).status_code == 200
        pending = seen(v1.post(headers=new, payload=wav_bytes(square(9004)))).json()["job_id"]
        cli("revoke", "alex")
        assert seen(client.get("/v1/whoami", headers=new)).status_code == 401
        v1.env.worker.run_once()
        cli("list")
        with closing(sqlite3.connect(v1.data_dir / "earmark.db")) as conn:
            (owner,) = conn.execute("SELECT owner FROM tokens").fetchone()
        for job_id in (job, pending):
            stored = v1.jobs.get(job_id)
            assert stored is not None
            collected.append(str(stored.error))
            collected.extend(stored.warnings)
    logs = log_stream.getvalue()
    text = "\n".join([logs, *collected])
    for token in (first, second):
        assert token not in text
        random_part = token[len("earmark_") :]
        for i in range(len(random_part) - 7):
            assert random_part[i : i + 8] not in text, "a window of a token leaked"
        digest = token_sha256(token)
        assert digest not in text
        assert digest[:16] not in text
    assert " for alex" in logs
    assert "revoked token (alex)" in logs
    assert "token alex may use only /v1" in logs
    assert owner not in logs


def test_token_missing_database_leaks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from earmark.cli import app
    from earmark.tokens import new_token, token_sha256

    marked = "marked-api-token-0123456789"
    monkeypatch.setenv("EARMARK_API_TOKEN", marked)
    monkeypatch.setenv("EARMARK_LOG_LEVEL", "DEBUG")
    runner = CliRunner()
    token = new_token()
    out: list[str] = []
    for argv in (["add", token], ["rotate", token], ["revoke", token], ["list"]):
        result = runner.invoke(app, ["token", *argv])
        assert result.exit_code == 1
        out.extend((result.stdout, result.stderr))
    text = "\n".join(out)
    assert not (tmp_path / "data").exists()
    assert token not in text
    assert marked not in text
    random_part = token[len("earmark_") :]
    for i in range(len(random_part) - 7):
        assert random_part[i : i + 8] not in text
    digest = token_sha256(token)
    assert digest not in text
    assert digest[:16] not in text


# -- warming the summary model (step 42) ---------------------------------------------------


def test_warm_leaks_nothing(tmp_path: Path, log_stream: io.StringIO) -> None:
    from earmark.summarize.warm import OllamaWarmer
    from earmark.tokens import TokenStore, token_sha256
    from tests.llm_stub import LlmStub, ollama_error, ollama_load, ollama_version
    from tests.multipart_helpers import Part, content_type, multipart_body
    from tests.summary_env import summary_env
    from tests.v1_env import TOKEN as V1_TOKEN

    key = "sentinel-llm-key-42"
    script = {
        ("GET", "/api/version"): [ollama_version("0.40.21")] * 4,
        ("POST", "/api/generate"): [
            ollama_error(500, "MARKECHO the model server's own words"),
            ollama_load(),
            ollama_error(400, "MARKECHO again"),
            ollama_load(),
        ],
    }
    collected: list[str] = []
    bodies = (
        (b'{"transcript": "MARKWARMBODY-json"}', "application/json"),
        (
            multipart_body([Part("file", b"ID3MARKWARMBODY-audio" + bytes(40), "a.flac")]),
            content_type(),
        ),
        (b"MARKWARMBODY-text", "text/plain"),
    )
    with (
        LlmStub(script) as stub,
        summary_env(
            tmp_path,
            backend="ollama",
            stub=stub,
            settings_overrides={"llm_api_key": key},
        ) as v1,
    ):
        token = TokenStore(v1.jobs.database).add("alex")
        person = {"Authorization": f"Bearer {token}"}
        assert isinstance(v1.warmer, OllamaWarmer)
        for i in range(4):
            body, kind = bodies[i % 3]
            who = person if i % 2 else {}
            response = v1.client.post(
                "/v1/summaries/warm", content=body, headers={**who, "Content-Type": kind}
            )
            assert response.status_code == 202
            collected += [response.text, repr(sorted(response.headers.items()))]
            assert v1.warmer.join(5)
        assert len(stub.calls("POST", "/api/generate")) == 4
        assert all(r.headers["authorization"] == f"Bearer {key}" for r in stub.requests)
        assert stub.unscripted == []
    logs = log_stream.getvalue()
    assert "summary model warm-up for alex: loading" in logs
    assert "summary model warm-up for operator: loading" in logs
    assert "failed after" in logs
    text = "\n".join([logs, *collected])
    assert "MARKECHO" not in text
    assert "MARKWARMBODY" not in text
    assert key not in text
    for secret in (V1_TOKEN, token):
        assert secret not in text
    random_part = token[len("earmark_") :]
    for i in range(len(random_part) - 7):
        assert random_part[i : i + 8] not in text, "a window of a token leaked"
    digest = token_sha256(token)
    assert digest not in text
    assert digest[:16] not in text
