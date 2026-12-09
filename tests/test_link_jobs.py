"""The closed set of a link job's texts, and the classifier that chooses them."""

import typing

import pytest

from earmark.errors import (
    EarmarkError,
    LinkFailure,
    MaybeDelivered,
    PermanentError,
    SkipEpisode,
    TransientError,
)
from earmark.fetch import BlockedAddressError, PermanentFetchError, TransientFetchError
from earmark.link_jobs import (
    LINK_FAILURE_MESSAGES,
    LINK_GENERIC,
    LINK_JOB_TEXTS,
    link_error_view,
    link_failure_text,
)
from earmark.pipeline.runner import describe_error
from earmark.resolve.apple import MESSAGES, NO_AUDIO_REASON, NO_FEED_REASON, UnsupportedUrlError
from earmark.resolve.apple_page import WrongShowError
from earmark.resolve.itunes import LookupFormatError
from earmark.resolve.resolver import (
    BAD_LOOKUP,
    EPISODE_NOT_FOUND,
    LOOKUP_REFUSED,
    NOT_IN_FEED,
    UNKNOWN_SHOW,
)
from earmark.resolve.rss import FeedFormatError
from earmark.transcribe.base import NoSpeechError, UnusableAudioError
from earmark.youtube.ytdlp import REFUSALS, _refusal


def test_texts_unique_ascii() -> None:
    assert len(set(LINK_JOB_TEXTS)) == len(LINK_JOB_TEXTS)
    assert len(LINK_JOB_TEXTS) == 10 + 2 + len(REFUSALS) + 1
    for text in LINK_JOB_TEXTS:
        assert text.isascii(), text
        assert text.isprintable(), text
        assert "://" not in text, text
        assert "<" not in text, text
        assert ">" not in text, text
        assert len(text) <= 300, text
    # The texts this step chose carry no number: nothing of a request can vary them.
    for text in (*LINK_FAILURE_MESSAGES.values(), LINK_GENERIC):
        assert not any(ch.isdigit() for ch in text.replace("EARMARK_MAX_AUDIO_MB", "")), text


def test_every_code_has_a_text() -> None:
    codes = set(typing.get_args(LinkFailure))
    assert set(LINK_FAILURE_MESSAGES) == codes
    assert len(codes) == 10
    assert LINK_JOB_TEXTS[:10] == tuple(LINK_FAILURE_MESSAGES[c] for c in LINK_FAILURE_MESSAGES)
    assert LINK_JOB_TEXTS[-1] == LINK_GENERIC


def test_link_failure_text_per_code() -> None:
    for code, text in LINK_FAILURE_MESSAGES.items():
        assert link_failure_text(PermanentError("anything SECRET-1", link_failure=code)) == text
        assert link_failure_text(TransientError("anything", link_failure=code)) == text


def test_skip_texts_and_refusals() -> None:
    assert link_failure_text(SkipEpisode(NO_FEED_REASON)) == NO_FEED_REASON
    assert link_failure_text(SkipEpisode(NO_AUDIO_REASON)) == NO_AUDIO_REASON
    assert link_failure_text(SkipEpisode("another reason SECRET-1")) == LINK_GENERIC
    for key, text in REFUSALS.items():
        assert link_failure_text(_refusal(key)) == text


def _exceptions() -> list[BaseException]:
    errors: list[BaseException] = [
        RuntimeError("SECRET-1"),
        ValueError(),
        KeyError("k"),
        OSError(2, "no such file"),
        EarmarkError("plain SECRET-1"),
        PermanentError("plain SECRET-1"),
        TransientError("plain SECRET-1", retry_after_s=5),
        MaybeDelivered("x"),
        SkipEpisode("x"),
        UnsupportedUrlError("malformed"),
        PermanentFetchError("x", host="h"),
        PermanentFetchError("x", status=404),
        TransientFetchError("x"),
        TransientFetchError("x", status=503),
        BlockedAddressError("x", host="h"),
        UnusableAudioError("could not decode a.mp3"),
        NoSpeechError("no speech in a.mp3 (3.0 s)"),
        FeedFormatError("The show's feed from h is not valid XML.", host="h"),
        LookupFormatError("unreadable"),
        WrongShowError("1", "2", "3"),
        PermanentError(NOT_IN_FEED),
        PermanentError(UNKNOWN_SHOW.format(show_id="1", country="us")),
        PermanentError(BAD_LOOKUP.format(country="us")),
        PermanentError(EPISODE_NOT_FOUND.format(episode_id="1", show_id="2")),
        TransientError(LOOKUP_REFUSED),
    ]
    errors += [_refusal(key) for key in REFUSALS]
    errors += [PermanentError(MESSAGES[p]) for p in MESSAGES]
    return errors


def test_link_failure_text_is_closed() -> None:
    errors = _exceptions()
    assert len(errors) >= 30
    for exc in errors:
        assert link_failure_text(exc) in LINK_JOB_TEXTS, repr(exc)


def test_link_failure_text_never_echoes_the_exception() -> None:
    for exc in (
        RuntimeError("SECRET-1 https://h.example/p?q=1"),
        PermanentError("SECRET-1"),
        TransientError("SECRET-1", link_failure="unreachable"),
        PermanentFetchError("SECRET-1 on host h", host="h", status=404),
    ):
        assert "SECRET-1" not in link_failure_text(exc)


def test_link_error_view() -> None:
    assert link_error_view(None) is None
    for text in LINK_JOB_TEXTS:
        assert link_error_view(text) == text
    for stored in (
        "worker stopped responding (no heartbeat for 900 s)",
        "the token was revoked",
        "unexpected error: RuntimeError: SECRET-1",
        "",
    ):
        assert link_error_view(stored) == LINK_GENERIC


def test_mail_messages_unchanged() -> None:
    """The code is extra: no message of the mail path changed, and describe_error ignores it."""
    cases: list[tuple[EarmarkError, str]] = [
        (
            PermanentFetchError("audio request to h failed: HTTP 404", host="h", status=404),
            "audio request to h failed: HTTP 404",
        ),
        (
            TransientFetchError("could not resolve h.example", host="h.example"),
            "could not resolve h.example",
        ),
        (
            BlockedAddressError("refusing to connect to h: not a public address; see X", host="h"),
            "refusing to connect to h: not a public address; see X",
        ),
        (PermanentError(NOT_IN_FEED, link_failure="not_found"), NOT_IN_FEED),
        (
            FeedFormatError("The show's feed from h is not valid XML.", host="h"),
            "The show's feed from h is not valid XML.",
        ),
        (UnusableAudioError("could not decode a.mp3"), "could not decode a.mp3"),
        (_refusal("private"), REFUSALS["private"]),
    ]
    for exc, message in cases:
        assert exc.message == message
        assert describe_error(exc) == message
    assert describe_error(NoSpeechError("no speech")) == "no speech"


def test_link_failure_default_is_none() -> None:
    assert EarmarkError("x").link_failure is None
    assert PermanentError("x").link_failure is None
    assert TransientError("x").link_failure is None
    assert SkipEpisode("x").link_failure is None
    assert PermanentError("x", link_failure="refused").link_failure == "refused"
    with pytest.raises(ValueError, match="retry_after_s"):
        TransientError("x", retry_after_s=-1)
