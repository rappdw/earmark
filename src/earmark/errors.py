"""Job outcomes as exceptions. Each subclass states what the runner should do next.

Messages are shown to the user and stored in SQLite: keep them short and free of secrets
and untrusted bulk text. Chain the cause with ``raise ... from exc``.
"""

import math
from typing import Literal

# Why a link job (``POST /v1/links``) failed, as a closed set. A link job's ``error`` is a fixed
# text chosen by this code (``earmark.link_jobs``), never the exception's own text.
LinkFailure = Literal[
    "unreachable",
    "http_error",
    "not_audio",
    "too_large",
    "blocked",
    "refused",
    "not_found",
    "apple_unreadable",
    "youtube_failed",
    "no_speech",
]


class EarmarkError(Exception):
    link_failure: LinkFailure | None = None  # class default; what a link job's error shows

    def __init__(self, message: str, *, link_failure: LinkFailure | None = None) -> None:
        super().__init__(message)
        self.message = message
        if link_failure is not None:
            self.link_failure = link_failure


class TransientError(EarmarkError):
    """Worth retrying. ``retry_after_s`` is a server-provided delay, if any."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_s: float | None = None,
        link_failure: LinkFailure | None = None,
    ) -> None:
        if retry_after_s is not None and (not math.isfinite(retry_after_s) or retry_after_s < 0):
            raise ValueError("retry_after_s must be finite and >= 0")
        super().__init__(message, link_failure=link_failure)
        self.retry_after_s = retry_after_s


class PermanentError(EarmarkError):
    """Retrying cannot help; the job fails."""


class MaybeDelivered(TransientError):  # noqa: N818  # name fixed by the plan; an outcome
    """The server may have accepted the message: the connection ended after the message
    data was sent and before the final reply. The runner keeps the delivery in `sending`."""


class SkipEpisode(EarmarkError):  # noqa: N818  # name fixed by the plan; a job outcome, not an error
    """The episode cannot be processed (no public feed, subscriber-only); the job is skipped."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
