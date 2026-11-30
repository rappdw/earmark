from pathlib import Path

from mypy import api

from earmark.artifacts import ArtifactStore
from earmark.fakes import (
    FakeAudioFetcher,
    FakeLevelMeter,
    FakeMailer,
    FakeNotifier,
    FakeResolver,
    FakeSummarizer,
    FakeTranscriber,
    FakeYoutubeSource,
)
from earmark.mail.smtp import SmtpMailer
from earmark.pipeline.stages import (
    AudioFetcher,
    LevelMeter,
    Mailer,
    Notifier,
    Resolver,
    Summarizer,
    Transcriber,
    YoutubeSource,
)
from earmark.youtube.ytdlp import YtDlpYoutubeSource
from tests.factories import make_job

ROOT = Path(__file__).resolve().parent.parent


def test_fakes_satisfy_protocols(tmp_path: Path) -> None:
    artifacts = ArtifactStore(tmp_path / "data")
    resolver: Resolver = FakeResolver()
    fetcher: AudioFetcher = FakeAudioFetcher(artifacts)
    transcriber: Transcriber = FakeTranscriber(artifacts)
    notifier: Notifier = FakeNotifier()

    episode = resolver.resolve("https://example.com/e")
    audio = fetcher.fetch(episode)
    assert transcriber.cached(episode) is None
    transcript = transcriber.transcribe(episode, audio)
    assert transcriber.cached(episode) == transcript
    downloaded = fetcher.download("https://example.com/a.mp3", lambda ext: tmp_path / f"d.{ext}")
    assert downloaded.read_bytes() == b"fake audio\n"
    notifier.notify(make_job(), episode)
    assert transcript.episode_key == episode.key


def test_mailers_satisfy_the_protocol(tmp_path: Path) -> None:
    # Checked by mypy: both assignments fail the type check unless the classes fit `Mailer`.
    fake: Mailer = FakeMailer()
    real_class: type[Mailer] = SmtpMailer
    assert fake.sender
    assert real_class is SmtpMailer


def test_youtube_sources_satisfy_the_protocol(tmp_path: Path) -> None:
    # Checked by mypy: both assignments fail the type check unless the classes fit `YoutubeSource`.
    fake: YoutubeSource = FakeYoutubeSource()
    real_class: type[YoutubeSource] = YtDlpYoutubeSource
    episode = fake.resolve("jNQXAC9IVRw")
    path = fake.download("jNQXAC9IVRw", lambda ext: tmp_path / f"v.{ext}")
    assert episode.source == "youtube"
    assert path.read_bytes() == b"fake youtube audio\n"
    assert real_class is YtDlpYoutubeSource


SNIPPET = """\
from collections.abc import Callable
from pathlib import Path

from earmark.models import Episode, Transcript
from earmark.pipeline.stages import AudioFetcher, Transcriber


class BadFetcher:
    def fetch(self, episode: Episode) -> str:
        return ""


class BadTranscriber:
    def transcribe(self, episode: Episode) -> Transcript:
        raise NotImplementedError


class GoodFetcher:
    def fetch(self, ep: Episode) -> Path:
        return Path()

    def download(self, u: str, d: Callable[[str], Path]) -> Path:
        return Path()


bad_fetcher: AudioFetcher = BadFetcher()
bad_transcriber: Transcriber = BadTranscriber()
good_fetcher: AudioFetcher = GoodFetcher()
"""


def test_protocol_mismatch_fails_mypy(tmp_path: Path) -> None:
    snippet = tmp_path / "snippet.py"
    snippet.write_text(SNIPPET)
    stdout, _stderr, status = api.run(
        [
            "--config-file",
            str(ROOT / "pyproject.toml"),
            "--cache-dir",
            str(tmp_path / ".mypy_cache"),
            "--no-error-summary",
            str(snippet),
        ]
    )
    assert status == 1
    lines = SNIPPET.splitlines()
    error_lines = {
        int(line.split(":")[1]): line for line in stdout.splitlines() if "error:" in line
    }
    bad_f = lines.index("bad_fetcher: AudioFetcher = BadFetcher()") + 1
    bad_t = lines.index("bad_transcriber: Transcriber = BadTranscriber()") + 1
    good = lines.index("good_fetcher: AudioFetcher = GoodFetcher()") + 1
    assert "[assignment]" in error_lines[bad_f]
    assert "[assignment]" in error_lines[bad_t]
    assert good not in error_lines


def test_meters_satisfy_the_protocol() -> None:
    from earmark.transcribe.levels import PyAvLevelMeter

    # Checked by mypy: the assignments fail the type check unless both meters fit.
    fake: LevelMeter = FakeLevelMeter()
    real: LevelMeter = PyAvLevelMeter()
    assert fake is not real


def test_summarizers_satisfy_the_protocol() -> None:
    # Checked by mypy: the assignment fails the type check unless FakeSummarizer fits.
    fake: Summarizer = FakeSummarizer()
    assert (fake.backend, fake.model, fake.max_output_tokens) == ("fake", "fake-llm", 8192)


def test_server_summarizers_conform() -> None:
    from earmark.config import LlmBackend, Settings
    from earmark.summarize.build import build_summarizer

    def settings(backend: LlmBackend) -> Settings:
        return Settings(
            _env_file=None,
            llm_backend=backend,
            llm_base_url="http://ollama:11434",
            llm_model="example-model",
            llm_context_tokens=131072,
        )

    from earmark.summarize.ollama import OllamaSummarizer
    from earmark.summarize.openai_compat import OpenAICompatSummarizer

    ollama = build_summarizer(settings("ollama"))
    assert isinstance(ollama, OllamaSummarizer)
    compat = build_summarizer(settings("vllm"))
    assert isinstance(compat, OpenAICompatSummarizer)
    # Checked by mypy: the assignments fail the type check unless both clients fit.
    first: Summarizer = ollama
    second: Summarizer = compat
    assert (first.backend, first.model, first.max_output_tokens) == (
        "ollama",
        "example-model",
        8192,
    )
    assert (second.backend, second.model, second.max_output_tokens) == (
        "vllm",
        "example-model",
        8192,
    )
