"""The closed set of texts a link job (``POST /v1/links``) can end with.

A link job's ``error`` is never an exception's own text, a server's text, a host, an id or a
number: it is one of ``LINK_JOB_TEXTS``, chosen by the failure's ``link_failure`` code. Light
imports only: ``earmark.errors``, ``earmark.resolve.apple`` and ``earmark.youtube.ytdlp``
(which imports yt-dlp only in ``load_runtime``).
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from earmark.errors import EarmarkError, LinkFailure, SkipEpisode
from earmark.resolve.apple import NO_AUDIO_REASON, NO_FEED_REASON
from earmark.youtube.ytdlp import REFUSALS

LINK_FAILURE_MESSAGES: Final[Mapping[LinkFailure, str]] = MappingProxyType(
    {
        "unreachable": (
            "A server on the way to the audio could not be reached, or the connection broke off."
        ),
        "http_error": "A server on the way to the audio answered with an error.",
        "not_audio": "The link did not lead to audio that earmark can read.",
        "too_large": "The audio is larger than this server's limit (EARMARK_MAX_AUDIO_MB).",
        "blocked": "The link leads to a private network address, which earmark does not fetch.",
        "refused": (
            "The link leads somewhere earmark does not fetch from: a scheme other than http "
            "or https, a user name or password, or too many redirects."
        ),
        "not_found": "Apple Podcasts has no public episode at this link.",
        "apple_unreadable": (
            "Apple Podcasts or the show's feed answered with something earmark cannot read."
        ),
        "youtube_failed": "YouTube did not deliver the audio of this video.",
        "no_speech": "No speech was found in the audio.",
    }
)
LINK_GENERIC: Final = "The link could not be transcribed because of a problem on this server."
APPLE_SKIP_TEXTS: Final = (NO_FEED_REASON, NO_AUDIO_REASON)
YOUTUBE_REFUSAL_TEXTS: Final = tuple(REFUSALS.values())
LINK_JOB_TEXTS: Final[tuple[str, ...]] = (
    *LINK_FAILURE_MESSAGES.values(),
    *APPLE_SKIP_TEXTS,
    *YOUTUBE_REFUSAL_TEXTS,
    LINK_GENERIC,
)
_ALL: Final = frozenset(LINK_JOB_TEXTS)


def link_failure_text(exc: BaseException, /) -> str:
    """The fixed text a link job's error shows for ``exc``; never the exception's own text."""
    if isinstance(exc, SkipEpisode):
        return exc.reason if exc.reason in APPLE_SKIP_TEXTS else LINK_GENERIC
    if isinstance(exc, EarmarkError):
        if exc.message in YOUTUBE_REFUSAL_TEXTS:
            return exc.message
        if exc.link_failure is not None:
            return LINK_FAILURE_MESSAGES[exc.link_failure]
    return LINK_GENERIC


def link_error_view(error: str | None, /) -> str | None:
    """A stored link-job error as /v1 shows it: a fixed text, or the generic one."""
    if error is None:
        return None
    return error if error in _ALL else LINK_GENERIC
