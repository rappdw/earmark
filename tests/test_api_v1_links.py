"""POST /v1/links and the link jobs, over the real app, worker and fakes."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from earmark.api.auth import UNAUTHORIZED_DETAIL
from earmark.errors import PermanentError, SkipEpisode, TransientError
from earmark.fakes import (
    DownloadCall,
    FakeAudioFetcher,
    FakeResolver,
    FetchCall,
    ResolveCall,
    YoutubeDownloadCall,
)
from earmark.fetch import BlockedAddressError, PermanentFetchError, TransientFetchError
from earmark.link_jobs import LINK_FAILURE_MESSAGES, LINK_GENERIC, LINK_JOB_TEXTS
from earmark.models import LINK_FIELDS
from earmark.pipeline.stages import Backends
from earmark.resolve.apple import MESSAGES, NO_AUDIO_REASON, NO_FEED_REASON
from earmark.resolve.rss import FeedFormatError
from earmark.tokens import TokenStore
from earmark.transcribe.base import NoSpeechError, UnusableAudioError
from earmark.transcripts import JOB_NOT_FOUND
from earmark.v1_jobs import (
    LINK_BODY_TOO_LARGE,
    LINK_MAX_BODY_BYTES,
    LINK_MISSING_BODY,
    LINK_ONLY_JSON,
    PURGED,
)
from earmark.youtube.ytdlp import REFUSALS, _refusal
from tests.v1_env import AUTH, V1Env, v1_env

APPLE_LINK = "https://podcasts.apple.com/us/podcast/some-show/id1200361736?i=1000655720058"
APPLE_CANON = "https://podcasts.apple.com/us/podcast/id1200361736?i=1000655720058"
YT_ID = "k3Jx9Qp2LmA"
YT_LINK = f"https://youtu.be/{YT_ID}?si=abc"
YT_CANON = f"https://www.youtube.com/watch?v={YT_ID}"
DIRECT = "https://media.example.org/episodes/talk-42.mp3"

LINK_HTTP_TEXTS = {
    UNAUTHORIZED_DETAIL,
    LINK_BODY_TOO_LARGE,
    LINK_ONLY_JSON,
    LINK_MISSING_BODY,
    "request body is not valid JSON",
    "request body must be a JSON object sent with Content-Type: application/json",
    "url is required",
    "url must be a string",
    "initial_prompt must be a string",
    "language must be a string",
    "url must not be empty",
    "url is too long (at most 2048 characters)",
    *MESSAGES.values(),
    "initial_prompt is too long (at most 1000 characters)",
    "language must be a Whisper language code such as 'en'; leave it out to detect the language",
}
UNKNOWN = "unknown field '{name}' (allowed: url, initial_prompt, language)"


def _row(v1: V1Env, job_id: str) -> dict[str, Any]:
    with closing(sqlite3.connect(v1.data_dir / "earmark.db")) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row)


def _view(v1: V1Env, job_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    response = v1.client.get(f"/v1/jobs/{job_id}", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


# -- accepting -------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["operator", "person"])
@pytest.mark.parametrize(
    ("link", "source", "canonical"),
    [
        (APPLE_LINK, "apple_podcasts", APPLE_CANON),
        (YT_LINK, "youtube", YT_CANON),
        (DIRECT + "#t=3", "url", DIRECT),
    ],
)
def test_link_accepted(tmp_path: Path, who: str, link: str, source: str, canonical: str) -> None:
    with v1_env(tmp_path) as v1:
        headers = v1.person("alex") if who == "person" else None
        response = v1.post_link(link, headers=headers)
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        assert response.json()["status"] == "queued"
        assert response.headers["location"] == f"/v1/jobs/{job_id}"
        row = _row(v1, job_id)
        assert (row["delivery"], row["kind"], row["source"], row["url"]) == (
            "none",
            "ingest",
            source,
            canonical,
        )
        assert row["recipient"] is None
        assert row["instructions"] == ""
        shown = _view(v1, job_id, headers)
        assert shown["kind"] == "transcription"
        assert shown["source"] == source
        assert shown["title"] is None


def test_link_needs_token(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        # The body would be a 422, so a 401 shows the body was not read.
        for headers in ({"Authorization": "Bearer wrong"}, {"Authorization": "x"}):
            response = v1.client.post("/v1/links", content=b"{}", headers=headers)
            assert response.status_code == 401
            assert response.json() == {"detail": UNAUTHORIZED_DETAIL}
        person = v1.person("alex")
        TokenStore(v1.jobs.database).revoke("alex", keep_jobs=True)
        revoked = v1.client.post("/v1/links", content=b"{}", headers=person)
        assert revoked.status_code == 401
        assert revoked.json() == {"detail": UNAUTHORIZED_DETAIL}


LONG = "https://media.example.org/" + "a" * 2030 + ".mp3"


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"url": "hello"}, MESSAGES["malformed"]),
        ({"url": "ftp://x/y"}, MESSAGES["malformed"]),
        ({"url": "https://podcasts.apple.com/us/podcast/x/id1200361736"}, MESSAGES["show_link"]),
        ({"url": "https://music.apple.com/x"}, MESSAGES["not_episode"]),
        ({"url": "https://u:p@cdn.example/a.mp3"}, MESSAGES["credentials"]),
        ({"url": "https://www.youtube.com/@channel"}, MESSAGES["youtube_not_video"]),
        ({"url": "https://youtu.be/short"}, MESSAGES["youtube_bad_id"]),
        ({"url": LONG}, "url is too long (at most 2048 characters)"),
        ({"url": ""}, "url must not be empty"),
        ({"url": "  "}, "url must not be empty"),
        ({"url": 5}, "url must be a string"),
        ({"url": None}, "url must be a string"),
        ({"url": DIRECT, "language": 3}, "language must be a string"),
        ({"url": DIRECT, "initial_prompt": 3}, "initial_prompt must be a string"),
        ({}, "url is required"),
        ({"url": DIRECT, "to": "a@b"}, UNKNOWN.format(name="to")),
        ({"url": DIRECT, "initial_prompt": "x" * 1001}, "initial_prompt is too long"),
        ({"url": DIRECT, "language": "xx"}, "language must be a Whisper language code"),
    ],
)
def test_link_refusals(tmp_path: Path, body: dict[str, Any], detail: str) -> None:
    if body.get("url") == LONG:
        body = {"url": "https://media.example.org/" + "a" * 2030 + "/b.mp3"}
        assert len(body["url"]) > 2048
    with v1_env(tmp_path) as v1:
        response = v1.post_link(json_body=body)
        assert response.status_code == 422, response.text
        got = response.json()["detail"]
        assert got.startswith(detail)
        texts = LINK_HTTP_TEXTS | {UNKNOWN.format(name="to")}
        assert any(got == t or got.startswith(t) for t in texts), got
        assert v1.jobs.list_recent(owner=None) == []


def test_link_refusal_texts_are_exact(tmp_path: Path) -> None:
    cases = [
        (
            {"url": DIRECT, "initial_prompt": "x" * 1001},
            "initial_prompt is too long (at most 1000 characters)",
        ),
        (
            {"url": DIRECT, "language": "xx"},
            "language must be a Whisper language code such as 'en'; "
            "leave it out to detect the language",
        ),
        ({"url": None, "language": 3}, "language must be a string; url must be a string"),
        ({"x": 1}, "url is required; " + UNKNOWN.format(name="x")),
    ]
    with v1_env(tmp_path) as v1:
        for body, detail in cases:
            response = v1.post_link(json_body=body)
            assert (response.status_code, response.json()["detail"]) == (422, detail), body


def test_link_options_null_and_empty_mean_absent(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        a = v1.post_link(json_body={"url": DIRECT, "initial_prompt": None, "language": None})
        b = v1.post_link(json_body={"url": DIRECT, "initial_prompt": " ", "language": ""})
        c = v1.post_link(json_body={"url": DIRECT})
        assert a.json()["job_id"] == b.json()["job_id"] == c.json()["job_id"]
        assert _row(v1, a.json()["job_id"])["initial_prompt"] is None


def test_link_body_errors(tmp_path: Path) -> None:
    json_type = {"Content-Type": "application/json"}
    with v1_env(tmp_path) as v1:
        post = v1.client.post
        text = post("/v1/links", content=b'{"url": "x"}', headers={"Content-Type": "text/plain"})
        assert (text.status_code, text.json()["detail"]) == (415, LINK_ONLY_JSON)
        multipart = post("/v1/links", files={"url": ("a", b"b")})
        assert (multipart.status_code, multipart.json()["detail"]) == (415, LINK_ONLY_JSON)
        big = b" " * (LINK_MAX_BODY_BYTES + 1)
        declared = post("/v1/links", content=big, headers=json_type)
        assert (declared.status_code, declared.json()["detail"]) == (413, LINK_BODY_TOO_LARGE)

        def stream() -> Any:
            yield b" " * LINK_MAX_BODY_BYTES
            yield b" "

        streamed = post("/v1/links", content=stream(), headers=json_type)
        assert (streamed.status_code, streamed.json()["detail"]) == (413, LINK_BODY_TOO_LARGE)
        empty = post("/v1/links", content=b"", headers=json_type)
        assert (empty.status_code, empty.json()["detail"]) == (422, LINK_MISSING_BODY)
        bad = post("/v1/links", content=b"{nope", headers=json_type)
        assert (bad.status_code, bad.json()["detail"]) == (
            422,
            "request body is not valid JSON",
        )
        for payload in (b"[]", b"null"):
            response = post("/v1/links", content=payload, headers=json_type)
            assert response.status_code == 422
            assert response.json()["detail"] == (
                "request body must be a JSON object sent with Content-Type: application/json"
            )
        assert v1.jobs.list_recent(owner=None) == []


def test_link_route_makes_no_outbound_call(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        for link in (APPLE_LINK, YT_LINK, DIRECT):
            v1.submit_link(link)
        fakes = v1.fakes
        assert fakes.resolver.call_count == 0
        assert fakes.fetcher.call_count == 0
        assert fakes.youtube.call_count == 0


# -- running ---------------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["apple", "youtube", "url"])
def test_link_runs_to_done(tmp_path: Path, source: str) -> None:
    link = {"apple": APPLE_LINK, "youtube": YT_LINK, "url": DIRECT}[source]
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(link)
        done = v1.run()
        assert done.status == "done"
        assert done.id == job_id
        shown = _view(v1, job_id)
        assert shown["status"] == "done"
        assert shown["stage"] == "transcribe"
        assert shown["error"] is None
        assert shown["duration_s"] is not None
        as_json = v1.transcript(job_id, "json")
        assert as_json.status_code == 200
        assert as_json.json()["segments"]
        as_text = v1.transcript(job_id, "text")
        assert as_text.status_code == 200
        assert as_text.text.startswith("[00:00:00]")
        fakes = v1.fakes
        assert not any(isinstance(c, FetchCall) for c in fakes.fetcher.calls)
        if source == "youtube":
            assert [
                c.video_id for c in fakes.youtube.calls if isinstance(c, YoutubeDownloadCall)
            ] == [YT_ID]
            assert fakes.fetcher.calls == []
        elif source == "apple":
            (call,) = fakes.fetcher.calls
            assert isinstance(call, DownloadCall)
            assert call.url == fakes.resolver.resolve(APPLE_CANON).audio_url
        else:
            assert fakes.fetcher.calls == [DownloadCall(DIRECT)]
        assert not (v1.data_dir / "episodes").exists() or _tree(v1.data_dir / "episodes") == []
        assert _tree(v1.data_dir / "downloads") == []
        assert fakes.mailer.call_count == 0
        assert fakes.notifier.call_count == 0


def test_link_stages_seen(tmp_path: Path) -> None:
    stages: list[str] = []
    with v1_env(tmp_path) as v1:
        original = v1.jobs.set_stage

        def spy(claim: Any, stage: Any) -> None:
            stages.append(stage)
            original(claim, stage)

        v1.jobs.set_stage = spy  # type: ignore[method-assign]
        v1.submit_link(DIRECT)
        v1.run()
    assert stages == ["resolve", "fetch", "transcribe"]


def test_link_job_keeps_the_hash_and_key(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        v1.run()
        row = _row(v1, job_id)
        assert len(row["content_sha256"]) == 64
        assert len(row["episode_key"]) == 20


# -- failures --------------------------------------------------------------------------------


def _unreachable() -> Exception:
    return TransientFetchError("could not resolve h.example", host="h.example")


FAILURES: list[tuple[str, str, Any, str, str]] = [
    # (id, link kind, error, status, expected text)
    ("unreachable", "url", _unreachable, "queued", LINK_FAILURE_MESSAGES["unreachable"]),
    (
        "http_error",
        "url",
        lambda: PermanentFetchError("audio request to h failed: HTTP 404", host="h", status=404),
        "failed",
        LINK_FAILURE_MESSAGES["http_error"],
    ),
    (
        "http_5xx",
        "url",
        lambda: TransientFetchError("audio request to h failed: HTTP 503", host="h", status=503),
        "queued",
        LINK_FAILURE_MESSAGES["http_error"],
    ),
    (
        "blocked",
        "url",
        lambda: BlockedAddressError("refusing to connect to h (10.0.0.1)", host="h"),
        "failed",
        LINK_FAILURE_MESSAGES["blocked"],
    ),
    (
        "not_audio",
        "url",
        lambda: PermanentFetchError("audio URL on h returned text/html", link_failure="not_audio"),
        "failed",
        LINK_FAILURE_MESSAGES["not_audio"],
    ),
    (
        "too_large",
        "url",
        lambda: PermanentFetchError("audio is larger than 1 GiB", link_failure="too_large"),
        "failed",
        LINK_FAILURE_MESSAGES["too_large"],
    ),
    (
        "refused",
        "url",
        lambda: PermanentFetchError("too many redirects for audio (more than 5)", host="h"),
        "failed",
        LINK_FAILURE_MESSAGES["refused"],
    ),
    (
        "not_found",
        "apple",
        lambda: PermanentError(
            "Apple Podcasts has no show 1 in the 'us' store.", link_failure="not_found"
        ),
        "failed",
        LINK_FAILURE_MESSAGES["not_found"],
    ),
    (
        "apple_unreadable",
        "apple",
        lambda: FeedFormatError("The show's feed from h is not valid XML.", host="h"),
        "failed",
        LINK_FAILURE_MESSAGES["apple_unreadable"],
    ),
    (
        "youtube_failed",
        "youtube",
        lambda: TransientError(
            "could not reach YouTube (ConnectError)", link_failure="youtube_failed"
        ),
        "queued",
        LINK_FAILURE_MESSAGES["youtube_failed"],
    ),
    (
        "unusable",
        "url",
        lambda: UnusableAudioError("could not decode x.mp3"),
        "failed",
        LINK_FAILURE_MESSAGES["not_audio"],
    ),
    (
        "no_speech",
        "url",
        lambda: NoSpeechError("no speech in x.mp3 (12.0 s)"),
        "failed",
        LINK_FAILURE_MESSAGES["no_speech"],
    ),
]


@pytest.mark.parametrize("case", FAILURES, ids=[c[0] for c in FAILURES])
def test_link_failure_texts(tmp_path: Path, case: tuple[str, str, Any, str, str]) -> None:
    name, kind, make, status, text = case
    link = {"apple": APPLE_LINK, "youtube": YT_LINK, "url": DIRECT}[kind]
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(link)
        fakes = v1.fakes
        stage: Any = {
            "apple": fakes.resolver,
            "youtube": fakes.youtube,
            "url": fakes.transcriber if name in ("unusable", "no_speech") else fakes.fetcher,
        }[kind]
        stage.fail_next(make())
        v1.run()
        shown = _view(v1, job_id)
        assert shown["status"] == status
        assert shown["error"] == text
        assert shown["error"] in LINK_JOB_TEXTS


def test_link_skipped_texts(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        a = v1.submit_link(APPLE_LINK)
        v1.fakes.resolver.fail_next(SkipEpisode(NO_AUDIO_REASON))
        v1.run()
        assert (_view(v1, a)["status"], _view(v1, a)["error"]) == ("skipped", NO_AUDIO_REASON)
        b = v1.submit_link(APPLE_LINK.replace("1000655720058", "1000655720059"))
        v1.fakes.resolver.fail_next(SkipEpisode(NO_FEED_REASON))
        v1.run()
        assert (_view(v1, b)["status"], _view(v1, b)["error"]) == ("skipped", NO_FEED_REASON)
        c = v1.submit_link(APPLE_LINK.replace("1000655720058", "1000655720060"))
        v1.fakes.resolver.fail_next(SkipEpisode("some other reason id=1000655720060"))
        v1.run()
        assert (_view(v1, c)["status"], _view(v1, c)["error"]) == ("skipped", LINK_GENERIC)


@pytest.mark.parametrize("key", sorted(REFUSALS))
def test_link_youtube_refusals(tmp_path: Path, key: str) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(YT_LINK)
        v1.fakes.youtube.fail_next(_refusal(key))
        v1.run()
        shown = _view(v1, job_id)
        assert shown["error"] == REFUSALS[key]
        assert shown["status"] == ("queued" if key == "rate_limited" else "failed")


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("SECRET-9 https://h.example/p?q=1"),
        PermanentError("odd text SECRET-9"),
        TransientError("odd transient SECRET-9"),
    ],
)
def test_link_unexpected_error(tmp_path: Path, exc: Exception) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        v1.fakes.fetcher.fail_next(exc)
        v1.run()
        shown = _view(v1, job_id)
        assert shown["error"] == LINK_GENERIC
        assert "SECRET-9" not in json.dumps(shown)
        assert "SECRET-9" not in json.dumps(_row(v1, job_id), default=str)


def test_link_error_view_filters(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        v1.clock.advance(5)
        claim = v1.jobs.claim_next()
        assert claim is not None
        v1.clock.advance(100_000)
        v1.jobs.requeue_stale()
        stored = _row(v1, job_id)["error"]
        assert stored is not None
        assert stored not in LINK_JOB_TEXTS
        assert _view(v1, job_id)["error"] == LINK_GENERIC


# -- people ----------------------------------------------------------------------------------


def test_link_other_person_404(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex = v1.person("alex")
        blake = v1.person("blake")
        job_id = v1.submit_link(DIRECT, headers=alex)
        v1.run()
        for who in (blake, None):
            get = v1.client.get(f"/v1/jobs/{job_id}", headers=who)
            tr = v1.transcript(job_id, headers=who)
            dele = v1.client.delete(f"/v1/jobs/{job_id}", headers=who)
            for response in (get, tr, dele):
                assert (response.status_code, response.json()) == (404, {"detail": JOB_NOT_FOUND})
        assert _view(v1, job_id, alex)["status"] == "done"
        assert v1.transcript(job_id, headers=alex).status_code == 200


# -- dedupe and the cache --------------------------------------------------------------------


def test_link_dedupe(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        first = v1.submit_link(YT_LINK)
        assert v1.submit_link(f"https://www.youtube.com/watch?v={YT_ID}&t=10") == first
        assert v1.submit_link(f"youtube.com/watch?v={YT_ID}") == first
        assert v1.submit_link(f"https://youtu.be/{YT_ID}") == first
        assert v1.submit_link(YT_LINK, initial_prompt="names") != first
        assert v1.submit_link(YT_LINK, language="de") != first
        assert v1.submit_link(YT_LINK, headers=v1.person("alex")) != first
        other = v1.submit_link("https://youtu.be/AAAAAAAAAAA")
        assert other != first
        v1.run()  # the first job, done: still the same job within the window
        assert v1.submit_link(YT_LINK) == first
        a = v1.submit_link(APPLE_LINK)
        assert v1.submit_link(APPLE_LINK.replace("some-show", "slug") + "&x=1") == a
        d = v1.submit_link(DIRECT)
        assert v1.submit_link(DIRECT + "#frag") == d


def test_link_dedupe_not_after_failure_or_delete(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        failed = v1.submit_link(DIRECT)
        v1.fakes.fetcher.fail_next(PermanentFetchError("nope", status=404, host="h"))
        v1.run()
        assert _view(v1, failed)["status"] == "failed"
        again = v1.submit_link(DIRECT)
        assert again != failed
        v1.run()
        assert _view(v1, again)["status"] == "done"
        assert v1.client.delete(f"/v1/jobs/{again}").status_code == 200
        third = v1.submit_link(DIRECT)
        assert third not in (failed, again)


def test_link_cache_per_person(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        alex, blake = v1.person("alex"), v1.person("blake")
        a = v1.submit_link(DIRECT, headers=alex)
        b = v1.submit_link(DIRECT, headers=blake)
        assert a != b
        v1.run_all()
        assert v1.fakes.transcriber.computed == 2
        assert v1.fakes.fetcher.downloads == 2
        assert v1.transcript(a, headers=alex).status_code == 200
        assert v1.transcript(b, headers=blake).status_code == 200


def test_link_reuses_transcript_after_window(tmp_path: Path) -> None:
    with v1_env(tmp_path, no_dedupe=True) as v1:
        first = v1.submit_link(DIRECT)
        v1.run()
        second = v1.submit_link(DIRECT)
        assert second != first
        v1.run()
        assert v1.fakes.fetcher.downloads == 2
        assert v1.fakes.transcriber.computed == 1
        assert v1.transcript(second).status_code == 200


# -- title and source ------------------------------------------------------------------------


def test_link_title_and_source(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        apple = v1.fakes.resolver.resolve(APPLE_CANON)
        messy = "Line one\nline\ttwo \x1b[31mred" + "x" * 300
        v1.fakes.resolver._episodes[APPLE_CANON] = apple.model_copy(update={"title": messy})
        a = v1.submit_link(APPLE_LINK)
        y = v1.submit_link(YT_LINK)
        d = v1.submit_link("https://h.example/media/talk%2042.mp3")
        root = v1.submit_link("https://h.example/")
        for job_id in (a, y, d, root):
            assert _view(v1, job_id)["title"] is None  # null before the run
        v1.run_all()
        shown = _view(v1, a)
        assert shown["source"] == "apple_podcasts"
        title = shown["title"]
        assert len(title) == 200
        assert "\n" not in title
        assert "\x1b" not in title
        assert title == ("Line one line two [31mred" + "x" * 300)[:200]
        assert _view(v1, y)["title"] == f"Fake video {YT_ID}"
        assert _view(v1, y)["source"] == "youtube"
        assert _view(v1, d)["title"] == "talk 42.mp3"
        assert _view(v1, d)["source"] == "url"
        assert _view(v1, root)["title"] is None


def test_link_title_set_before_a_fetch_failure(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        v1.fakes.fetcher.fail_next(PermanentFetchError("x", status=404, host="h"))
        v1.run()
        shown = _view(v1, job_id)
        assert shown["status"] == "failed"
        assert shown["title"] == "talk-42.mp3"


def test_v1_views_have_null_source_and_title(tmp_path: Path) -> None:
    from tests.calls_env import call_env
    from tests.summary_env import summary_env

    with v1_env(tmp_path / "a") as v1:
        job_id = v1.submit()
        v1.run()
        shown = _view(v1, job_id)
        assert "source" in shown
        assert "title" in shown
        assert shown["source"] is None
        assert shown["title"] is None
    with summary_env(tmp_path / "b") as sv:
        summary_id = sv.submit_summary()
        sv.run()
        shown = _view(sv, summary_id)
        assert shown["source"] is None
        assert shown["title"] is None
    with call_env(tmp_path / "c") as cv:
        from tests.test_api_v1_calls import FAR, NEAR

        response = cv.post_call(NEAR, FAR)
        assert response.status_code == 202
        shown = _view(cv, response.json()["job_id"])
        assert shown["source"] is None
        assert shown["title"] is None


# -- guarded backends for a person (D2) ------------------------------------------------------


def test_person_link_uses_guarded_backends(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def hook(backends: Backends) -> Backends:
        resolver = FakeResolver()
        fetcher = FakeAudioFetcher(holder["artifacts"])
        holder.update(link_resolver=resolver, link_fetcher=fetcher)
        return replace(backends, link_resolver=resolver, link_fetcher=fetcher)

    from earmark.fakes import make_fake_backends

    fakes = make_fake_backends(tmp_path / "data")
    holder["artifacts"] = fakes.artifacts
    with v1_env(tmp_path, fakes=fakes, backends_hook=hook) as v1:
        person = v1.person("alex")
        v1.submit_link(APPLE_LINK, headers=person)
        v1.submit_link(DIRECT, headers=person)
        v1.run_all()
        assert [type(c) for c in holder["link_resolver"].calls] == [ResolveCall]
        assert [c.url for c in holder["link_fetcher"].calls if isinstance(c, DownloadCall)] == [
            holder["link_resolver"].resolve(APPLE_CANON).audio_url,
            DIRECT,
        ]
        assert v1.fakes.resolver.calls == []
        assert v1.fakes.fetcher.calls == []
        v1.submit_link(APPLE_LINK + "&op=1")
        v1.submit_link(DIRECT + "?op=1")
        v1.run_all()
        assert len(v1.fakes.resolver.calls) == 1
        assert [c.url for c in v1.fakes.fetcher.calls if isinstance(c, DownloadCall)][-1].endswith(
            "?op=1"
        )


# -- delete ----------------------------------------------------------------------------------


def test_link_delete(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT, initial_prompt="PROMPT-X")
        v1.run()
        deleted = v1.client.delete(f"/v1/jobs/{job_id}")
        assert deleted.status_code == 200
        body = deleted.json()
        assert body["purged_at"] is not None
        assert body["title"] is None
        assert body["source"] == "url"
        row = _row(v1, job_id)
        assert row["url"] is None
        assert row["title"] is None
        assert row["initial_prompt"] is None
        gone = v1.transcript(job_id)
        assert (gone.status_code, gone.json()) == (410, {"detail": PURGED})
        again = v1.client.delete(f"/v1/jobs/{job_id}")
        assert again.status_code == 200
        assert again.json()["title"] is None


def test_link_delete_refused_while_queued(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        assert v1.client.delete(f"/v1/jobs/{job_id}").status_code == 409


def test_link_is_a_transcription_for_the_summary_route(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        v1.run()
        response = v1.client.get(f"/v1/jobs/{job_id}/summary")
        assert response.status_code == 409
        assert "this job is a transcription" in response.json()["detail"]


def test_unversioned_transcript_route_is_elsewhere(tmp_path: Path) -> None:
    with v1_env(tmp_path) as v1:
        job_id = v1.submit_link(DIRECT)
        v1.run()
        response = v1.client.get(f"/jobs/{job_id}/transcript", headers=AUTH)
        assert response.status_code == 409
        assert "/v1" in response.json()["detail"]


def test_link_fields_are_the_allowed_ones() -> None:
    assert tuple(LINK_FIELDS) == ("url", "initial_prompt", "language")
