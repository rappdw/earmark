import subprocess
import sys
import typing
from pathlib import Path

import pytest
from pydantic import SecretStr

from earmark import config
from earmark.artifacts import ArtifactStore
from earmark.config import ConfigError, Settings, env_var
from earmark.fakes import (
    FakeAudioFetcher,
    FakeMailer,
    FakeNotifier,
    FakeResolver,
    FakeSummarizer,
    FakeTranscriber,
    FakeYoutubeSource,
)
from earmark.models import utc_now
from earmark.pipeline import factory
from tests.factories import TO, new_podcast_job

SHARE = "https://podcasts.apple.com/us/podcast/x/id1200361736?i=1000802907981&uo=4"

FIELDS: dict[str, tuple[typing.Any, typing.Mapping[str, object]]] = {
    "resolver_backend": (config.ResolverBackend, factory.RESOLVERS),
    "fetch_backend": (config.FetchBackend, factory.FETCHERS),
    "youtube_backend": (config.YoutubeBackend, factory.YOUTUBE_SOURCES),
    "asr_backend": (config.AsrBackend, factory.TRANSCRIBERS),
    "mail_backend": (config.MailBackend, factory.MAILERS),
    "notify_backend": (config.NotifyBackend, factory.NOTIFIERS),
    "llm_backend": (config.LlmBackend, factory.SUMMARIZERS),
}


def _fake_settings(tmp_path: Path, **overrides: typing.Any) -> Settings:
    values: dict[str, typing.Any] = dict.fromkeys(FIELDS, "fake")
    values.update(overrides)
    return Settings(_env_file=None, data_dir=tmp_path / "data", **values)


def test_unbuilt_backend_name_names_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name that is a valid setting but has no builder fails with a ConfigError that says so."""
    without_ntfy = {k: v for k, v in factory.NOTIFIERS.items() if k != "ntfy"}
    monkeypatch.setattr(factory, "NOTIFIERS", without_ntfy)
    settings = _fake_settings(tmp_path, notify_backend="ntfy")
    with pytest.raises(ConfigError) as info:
        factory.build_backends(settings, ArtifactStore(tmp_path / "data"))
    [line] = info.value.errors
    assert line.startswith(f"{env_var('notify_backend')}: ")
    assert repr("ntfy") in line
    assert line.endswith(f"(choose one of: {', '.join(sorted(without_ntfy))})")


def test_every_default_backend_is_built(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    expected = {
        field for field, (_, registry) in FIELDS.items() if getattr(settings, field) not in registry
    }
    assert expected == set()
    for literal, registry in FIELDS.values():
        assert set(registry) == set(typing.get_args(literal))


def test_ntfy_without_url_builds_none(tmp_path: Path) -> None:
    settings = _fake_settings(tmp_path, notify_backend="ntfy")
    backends = factory.build_backends(settings, ArtifactStore(tmp_path / "data"))
    assert backends.notifier is None


def test_ntfy_with_url_builds_notifier(tmp_path: Path) -> None:
    from earmark.notify.ntfy import NtfyNotifier

    settings = _fake_settings(
        tmp_path, notify_backend="ntfy", ntfy_url=SecretStr("https://ntfy.test/sentinel-topic")
    )
    backends = factory.build_backends(settings, ArtifactStore(tmp_path / "data"))
    assert isinstance(backends.notifier, NtfyNotifier)  # built without a request: sockets blocked


def test_all_fake_builds_fakes(tmp_path: Path) -> None:
    artifacts = ArtifactStore(tmp_path / "data")
    b = factory.build_backends(_fake_settings(tmp_path), artifacts)
    assert isinstance(b.resolver, FakeResolver)
    assert isinstance(b.fetcher, FakeAudioFetcher)
    assert isinstance(b.youtube, FakeYoutubeSource)
    assert isinstance(b.transcriber, FakeTranscriber)
    assert isinstance(b.mailer, FakeMailer)
    assert isinstance(b.notifier, FakeNotifier)
    assert isinstance(b.summarizer, FakeSummarizer)
    none = factory.build_backends(_fake_settings(tmp_path, notify_backend="none"), artifacts)
    assert none.notifier is None


def test_registries_match_settings() -> None:
    for literal, registry in FIELDS.values():
        assert set(registry) <= set(typing.get_args(literal))
        assert "fake" in registry


def test_build_worker_runs_a_job(tmp_path: Path) -> None:
    settings = _fake_settings(tmp_path, allowed_recipients=(TO,))
    worker = factory.build_worker(settings)
    from earmark.jobs import open_job_store

    open_job_store(settings).enqueue(new_podcast_job(SHARE))
    job = worker.run_once()
    assert job is not None
    assert job.status == "done"
    assert job.episode_key is not None
    assert ArtifactStore(tmp_path / "data").has_transcript(job.episode_key)


def test_build_worker_config_error_touches_nothing(tmp_path: Path) -> None:
    settings = _fake_settings(tmp_path, asr_backend="remote")
    with pytest.raises(ConfigError) as info:
        factory.build_worker(settings)
    [line] = info.value.errors
    assert line.startswith("EARMARK_ASR_BASE_URL: required when EARMARK_ASR_BACKEND=remote")
    assert not (tmp_path / "data").exists()


def test_pipeline_modules_import_light() -> None:
    code = (
        "import sys\n"
        "import earmark.pipeline.runner, earmark.pipeline.worker, earmark.pipeline.factory\n"
        "heavy = {'fastapi', 'starlette', 'uvicorn', 'httpx2', 'faster_whisper', 'onnxruntime',\n"
        "         'numpy', 'yt_dlp', 'yt_dlp_ejs'}\n"
        "print(sorted(m for m in sys.modules if m.split('.')[0] in heavy))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"


def test_meters_cover_every_asr_backend() -> None:
    assert set(factory.METERS) == set(typing.get_args(config.AsrBackend))


def test_factory_builds_the_meter_of_each_backend(tmp_path: Path) -> None:
    from earmark.fakes import FakeLevelMeter
    from earmark.transcribe.levels import PyAvLevelMeter

    artifacts = ArtifactStore(tmp_path / "data")
    fake = factory.build_backends(_fake_settings(tmp_path), artifacts)
    assert isinstance(fake.meter, FakeLevelMeter)
    ctx = factory.BuildContext(
        settings=_fake_settings(tmp_path),
        artifacts=artifacts,
        clock=utc_now,
    )
    assert isinstance(factory.METERS["faster_whisper"](ctx), PyAvLevelMeter)
    assert isinstance(factory.METERS["remote"](ctx), PyAvLevelMeter)


def test_worker_warns_without_pyav(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    warning = (
        "PyAV (the transcribe extra) is not installed: "
        "call jobs (POST /v1/calls) will fail on this worker"
    )
    for available, backend, expected in (
        (False, "faster_whisper", True),
        (False, "remote", True),
        (False, "fake", False),
        (True, "faster_whisper", False),
    ):
        monkeypatch.setattr(factory, "pyav_available", lambda available=available: available)
        settings = _fake_settings(tmp_path, asr_backend=backend)
        caplog.clear()
        with caplog.at_level("WARNING", logger="earmark.pipeline.factory"):
            factory.warn_if_no_meter(settings)
        assert (warning in caplog.text) is expected, (available, backend)


def test_build_worker_warns_without_pyav(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(factory, "pyav_available", lambda: False)
    settings = _fake_settings(tmp_path, asr_backend="remote", asr_base_url="http://127.0.0.1:9/v1")
    with caplog.at_level("WARNING", logger="earmark.pipeline.factory"):
        factory.build_worker(settings)
    assert "call jobs (POST /v1/calls) will fail on this worker" in caplog.text


def test_pipeline_modules_do_not_import_pyav() -> None:
    code = (
        "import sys\n"
        "import earmark.pipeline.runner, earmark.pipeline.factory, earmark.transcribe.levels\n"
        "print(sorted(m for m in sys.modules if m.split('.')[0] in {'av', 'numpy'}))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"


def test_fetch_module_not_imported_by_factory() -> None:
    code = (
        "import sys\n"
        "import earmark.pipeline.factory\n"
        "print(sorted(m for m in ('httpx2', 'httpcore2', 'earmark.fetch', 'earmark.audio')\n"
        "             if m in sys.modules))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"


def test_factory_builds_apple_resolver(tmp_path: Path) -> None:
    from earmark.fetch import MIB
    from earmark.resolve.resolver import AppleResolver

    settings = _fake_settings(
        tmp_path, resolver_backend="apple", allow_private_fetch=True, max_feed_mb=3
    )
    resolver = factory.build_resolver(settings)
    assert isinstance(resolver, AppleResolver)
    assert resolver.max_bytes == 3 * MIB
    assert resolver.fetcher.allow_private is True
    default = factory.build_resolver(_fake_settings(tmp_path, resolver_backend="apple"))
    assert isinstance(default, AppleResolver)
    assert default.fetcher.allow_private is False


def test_build_backends_uses_apple_resolver(tmp_path: Path) -> None:
    from earmark.resolve.resolver import AppleResolver

    b = factory.build_backends(
        _fake_settings(tmp_path, resolver_backend="apple"), ArtifactStore(tmp_path / "data")
    )
    assert isinstance(b.resolver, AppleResolver)


def test_resolver_modules_not_imported_by_factory() -> None:
    code = (
        "import sys\n"
        "import earmark.pipeline.factory\n"
        "names = ('earmark.resolve.resolver', 'earmark.resolve.rss', 'earmark.resolve.itunes',\n"
        "         'earmark.resolve.apple_page', 'defusedxml')\n"
        "print(sorted(m for m in names if m in sys.modules))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"


def test_build_resolver_only_builds_resolver(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        resolver_backend="fake",
        asr_backend="faster_whisper",
    )
    assert isinstance(factory.build_resolver(settings), FakeResolver)
    assert not (tmp_path / "data").exists()


def test_build_resolver_unbuilt_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory, "RESOLVERS", {"fake": factory.RESOLVERS["fake"]})
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    with pytest.raises(ConfigError) as info:
        factory.build_resolver(settings)
    [line] = info.value.errors
    assert line.startswith("EARMARK_RESOLVER_BACKEND: ")


# -- digest builders ---------------------------------------------------------------------------


def test_build_worker_sweeps_downloads(tmp_path: Path) -> None:
    from earmark.db import open_database
    from earmark.jobs import JobStore, NewJob

    settings = _fake_settings(tmp_path)
    store = JobStore(open_database(tmp_path / "data" / "earmark.db"))
    store.enqueue(NewJob(source="url", to="you@example.org", url="https://audio.example.net/a.mp3"))
    claim = store.claim_next()  # a worker that crashed mid-download
    assert claim is not None
    running = claim.job.id
    downloads = tmp_path / "data" / "downloads"
    downloads.mkdir(parents=True)
    (downloads / f"{running}.mp3").write_bytes(b"partial of a running job")
    (downloads / f".{running}.mp3.abc.part").write_bytes(b"part")
    (downloads / f"{'2' * 32}.mp3").write_bytes(b"orphan")
    (downloads / "stray.txt").write_bytes(b"stray")
    factory.build_worker(settings)
    assert sorted(p.name for p in downloads.iterdir()) == sorted(
        [f"{running}.mp3", f".{running}.mp3.abc.part"]
    )


# -- the mail backend (step 25) ----------------------------------------------------------


def test_mailers_registry_matches_literal() -> None:
    assert set(factory.MAILERS) == set(typing.get_args(config.MailBackend)) == {"smtp", "fake"}


def test_smtp_missing_settings_is_config_error(tmp_path: Path) -> None:
    settings = _fake_settings(tmp_path, mail_backend="smtp")
    with pytest.raises(ConfigError) as info:
        factory.build_worker(settings)
    errors = info.value.errors
    assert [e.split(":")[0] for e in errors] == [
        "EARMARK_SMTP_HOST",
        "EARMARK_SMTP_FROM",
        "EARMARK_SMTP_USERNAME",
        "EARMARK_SMTP_PASSWORD",
    ]
    assert not (tmp_path / "data").exists()  # raised before the database was opened


def test_smtp_complete_builds_without_connecting(tmp_path: Path) -> None:
    from earmark.mail.smtp import SmtpMailer

    settings = _fake_settings(
        tmp_path,
        mail_backend="smtp",
        smtp_host="smtp.example.org",
        smtp_username="mailer",
        smtp_password=SecretStr("pw"),
        smtp_from="earmark@example.org",
    )
    backends = factory.build_backends(settings, ArtifactStore(tmp_path / "data"))  # sockets blocked
    assert isinstance(backends.mailer, SmtpMailer)
    assert backends.mailer.sender == "earmark@example.org"
    assert backends.mailer.options.port == 587


def test_fake_mailer_writes_outbox(tmp_path: Path) -> None:
    settings = _fake_settings(tmp_path, allowed_recipients=(TO,))
    worker = factory.build_worker(settings)
    from earmark.jobs import open_job_store

    job = open_job_store(settings).enqueue(new_podcast_job(SHARE)).job
    done = worker.run_once()
    assert done is not None
    assert done.delivery_state == "sent"
    eml = tmp_path / "data" / "outbox" / f"{job.id}.eml"
    assert eml.stat().st_mode & 0o777 == 0o600
    assert f"Message-ID: <earmark.{job.id}@example.org>".encode() in eml.read_bytes()
    assert b"From: earmark@example.org\r\n" in eml.read_bytes()  # FAKE_SENDER
    custom = _fake_settings(tmp_path / "other", smtp_from="me@example.net")
    mailer = factory.build_backends(custom, ArtifactStore(tmp_path / "other" / "data")).mailer
    assert mailer.sender == "me@example.net"


def test_xoauth2_builds_smtp_mailer(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from earmark.mail.smtp import SmtpMailer
    from tests.mail_file_helpers import xoauth2_settings

    files = tmp_path / "files"
    files.mkdir()
    base = xoauth2_settings(files)
    settings = base.model_copy(
        update={
            "data_dir": tmp_path / "data",
            **dict.fromkeys(FIELDS, "fake"),
            "mail_backend": "smtp",
        }
    )
    with caplog.at_level("INFO", logger="earmark.mail.smtp"):
        backends = factory.build_backends(
            settings, ArtifactStore(tmp_path / "data")
        )  # sockets blocked
    assert isinstance(backends.mailer, SmtpMailer)
    assert backends.mailer.sender == "earmark@example.org"
    assert backends.mailer.sender_name == "earmark"
    assert (
        "mail via smtp to smtp.test:587 (starttls), from domain example.org, "
        "XOAUTH2 with a token from smtp.test"
    ) in caplog.text
    assert "SECRET-SENTINEL" not in caplog.text


def test_xoauth2_bad_files_stop_the_worker(tmp_path: Path) -> None:
    from tests.mail_file_helpers import xoauth2_settings

    files = tmp_path / "files"
    files.mkdir()
    base = xoauth2_settings(files)
    (files / "client-secret").chmod(0o644)
    settings = base.model_copy(
        update={
            "data_dir": tmp_path / "data",
            **dict.fromkeys(FIELDS, "fake"),
            "mail_backend": "smtp",
        }
    )
    with pytest.raises(ConfigError) as info:
        factory.build_worker(settings)
    assert str(files / "mail.json") in str(info.value)
    assert "client_secret_file" in str(info.value)


def test_build_worker_logs_mail_backend(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="earmark.pipeline.factory"):
        factory.build_worker(_fake_settings(tmp_path))
    assert (
        "backends: resolver=fake fetch=fake youtube=fake asr=fake mail=fake notify=fake"
        in caplog.text
    )


def test_build_worker_passes_recipient_policy(tmp_path: Path) -> None:
    from earmark.jobs import open_job_store

    settings = _fake_settings(tmp_path, allowed_recipients=("someone.else@example.org",))
    worker = factory.build_worker(settings)
    open_job_store(settings).enqueue(new_podcast_job(SHARE))  # to=TO, no longer allowed
    job = worker.run_once()
    assert job is not None
    assert job.status == "failed"
    assert job.error is not None
    assert "EARMARK_ALLOWED_RECIPIENTS" in job.error
    outbox = tmp_path / "data" / "outbox"
    assert not outbox.exists() or not list(outbox.iterdir())


def test_build_worker_passes_clock_and_attachment_cap(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from earmark.jobs import open_job_store

    settings = _fake_settings(tmp_path, allowed_recipients=(TO,))
    at = datetime(2030, 5, 6, 7, 8, 9, tzinfo=UTC)
    worker = factory.build_worker(settings, clock=lambda: at)
    open_job_store(settings, clock=lambda: at).enqueue(new_podcast_job(SHARE))
    job = worker.run_once()
    assert job is not None
    [eml] = (tmp_path / "data" / "outbox").iterdir()
    assert b"Date: Mon, 06 May 2030 07:08:09 +0000\r\n" in eml.read_bytes()
    assert settings.max_attachment_mb == 10


def test_factory_does_not_import_smtp_module() -> None:
    code = (
        "import sys\n"
        "import earmark.pipeline.factory\n"
        "print(sorted(m for m in ('earmark.mail.smtp', 'smtplib') if m in sys.modules))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"


def test_youtube_registry_and_missing_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert set(factory.YOUTUBE_SOURCES) == {"fake", "ytdlp"}
    monkeypatch.setitem(sys.modules, "yt_dlp", None)
    with pytest.raises(ConfigError, match="uv sync --extra youtube"):
        factory.build_backends(
            _fake_settings(tmp_path, youtube_backend="ytdlp"), ArtifactStore(tmp_path / "data")
        )


def test_ytdlp_backend_builds_from_a_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from earmark.youtube import ytdlp
    from tests.ytdlp_fakes import fake_runtime

    fake = fake_runtime(tmp_path)
    monkeypatch.setattr(ytdlp, "load_runtime", lambda: fake.runtime)
    b = factory.build_backends(
        _fake_settings(tmp_path, youtube_backend="ytdlp"), ArtifactStore(tmp_path / "data")
    )
    assert isinstance(b.youtube, ytdlp.YtDlpYoutubeSource)
    assert not fake.sessions


def test_summarizer_none_builds_none_and_fake_builds_the_fake(tmp_path: Path) -> None:
    artifacts = ArtifactStore(tmp_path / "data")
    off = factory.build_backends(_fake_settings(tmp_path, llm_backend="none"), artifacts)
    assert off.summarizer is None
    on = factory.build_backends(
        _fake_settings(tmp_path, llm_backend="fake", llm_model="example-model"), artifacts
    )
    assert isinstance(on.summarizer, FakeSummarizer)
    assert on.summarizer.model == "example-model"
    assert on.summarizer.max_output_tokens == 8192
    default = factory.build_backends(_fake_settings(tmp_path, llm_backend="fake"), artifacts)
    assert isinstance(default.summarizer, FakeSummarizer)
    assert default.summarizer.model == "fake-llm"


def _server_settings(tmp_path: Path, backend: str, **overrides: typing.Any) -> Settings:
    values: dict[str, typing.Any] = {
        "llm_backend": backend,
        "llm_base_url": "http://ollama:11434",
        "llm_model": "example-model",
        "llm_context_tokens": 131072,
    }
    values.update(overrides)
    return _fake_settings(tmp_path, **values)


@pytest.mark.parametrize("backend", ["ollama", "llama_cpp", "vllm"])
def test_real_summarizer_builds(tmp_path: Path, backend: str) -> None:
    # The suite blocks sockets, so building without a failure proves no connection was made.
    built = factory.build_backends(
        _server_settings(tmp_path, backend), ArtifactStore(tmp_path / "data")
    )
    assert built.summarizer is not None
    assert built.summarizer.backend == backend
    assert built.summarizer.model == "example-model"
    assert built.summarizer.max_output_tokens == 8192


@pytest.mark.parametrize(
    ("backend", "overrides", "variable"),
    [
        ("llama_cpp", {"llm_base_url": None}, "EARMARK_LLM_BASE_URL"),
        ("vllm", {"llm_model": None}, "EARMARK_LLM_MODEL"),
        ("ollama", {"llm_context_tokens": None}, "EARMARK_LLM_CONTEXT_TOKENS"),
        ("ollama", {"llm_model": "gpt-oss:120b-cloud"}, "EARMARK_LLM_MODEL"),
    ],
    ids=["no-url", "no-model", "no-context", "cloud-model"],
)
def test_build_summarizer_config_errors(
    tmp_path: Path, backend: str, overrides: dict[str, typing.Any], variable: str
) -> None:
    settings = _server_settings(tmp_path, backend, **overrides)
    with pytest.raises(ConfigError) as info:
        factory.build_backends(settings, ArtifactStore(tmp_path / "data"))
    [line] = info.value.errors
    assert line.startswith(f"{variable}: ")
    with pytest.raises(ConfigError):
        factory.build_worker(settings)
    assert not (tmp_path / "data").exists()


def test_factory_imports_no_summarize_client() -> None:
    code = (
        "import sys\n"
        "import earmark.pipeline.factory\n"
        "print(sorted(m for m in sys.modules if m.startswith('earmark.summarize')))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "['earmark.summarize', 'earmark.summarize.base']"


def test_link_backends_guarded_when_private_fetch_on(tmp_path: Path) -> None:
    from earmark.audio import HttpAudioFetcher
    from earmark.resolve.resolver import AppleResolver

    settings = _fake_settings(
        tmp_path, allow_private_fetch=True, resolver_backend="apple", fetch_backend="http"
    )
    b = factory.build_backends(settings, ArtifactStore(tmp_path / "data"))
    assert isinstance(b.resolver, AppleResolver)
    assert isinstance(b.fetcher, HttpAudioFetcher)
    assert isinstance(b.link_resolver, AppleResolver)
    assert isinstance(b.link_fetcher, HttpAudioFetcher)
    assert b.resolver.fetcher.allow_private is True
    assert b.fetcher.fetcher.allow_private is True
    assert b.link_resolver.fetcher.allow_private is False
    assert b.link_fetcher.fetcher.allow_private is False
    assert b.link_resolver is not b.resolver
    assert b.link_fetcher is not b.fetcher
    assert settings.allow_private_fetch is True  # the setting itself is untouched


def test_link_backends_none_when_off(tmp_path: Path) -> None:
    b = factory.build_backends(_fake_settings(tmp_path), ArtifactStore(tmp_path / "data"))
    assert b.link_resolver is None
    assert b.link_fetcher is None
    off = _fake_settings(tmp_path, resolver_backend="apple", fetch_backend="http")
    plain = factory.build_backends(off, ArtifactStore(tmp_path / "data"))
    assert plain.link_resolver is None
    assert plain.link_fetcher is None


def test_worker_says_private_fetch_is_not_for_people(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    with caplog.at_level(logging.INFO, logger="earmark.pipeline.factory"):
        factory.build_worker(_fake_settings(tmp_path, allow_private_fetch=True))
    assert "never to a person's" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="earmark.pipeline.factory"):
        factory.build_worker(_fake_settings(tmp_path / "off"))
    assert "never to a person's" not in caplog.text


def test_link_jobs_module_imports_light() -> None:
    code = (
        "import sys\n"
        "import earmark.link_jobs, earmark.pipeline.factory\n"
        "heavy = {'httpx2', 'httpcore2', 'yt_dlp', 'defusedxml'}\n"
        "heavy_modules = {'earmark.fetch', 'earmark.audio', 'earmark.resolve.resolver'}\n"
        "print(sorted(m for m in sys.modules\n"
        "             if m.split('.')[0] in heavy or m in heavy_modules))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "[]"
