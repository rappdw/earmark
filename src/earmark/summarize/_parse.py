"""Small parsing helpers shared by the model-server clients and the doctor."""

import re
from typing import Final

from earmark.errors import PermanentError
from earmark.summarize.base import CONTEXT_PREFIX, CONTEXT_REFUSED, context_detail

_VERSION_TEXT: Final = re.compile(r"[0-9A-Za-z.+-]{1,40}")


def positive_int(value: object) -> int | None:
    """An ``int`` (not a ``bool``) greater than 0, else None."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def clean_version(text: object) -> str:
    """A version string that fully matches ``[0-9A-Za-z.+-]{1,40}``, else ``unknown``."""
    if isinstance(text, str) and _VERSION_TEXT.fullmatch(text) is not None:
        return text
    return "unknown"


def error_text(data: object) -> str | None:
    """The ``error`` of an error body when it is a string, else ``error.message``."""
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if isinstance(error, str):
        return error
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str):
            return message
        return None
    message = data.get("message")  # vLLM's older error shape has no "error" key
    return message if isinstance(message, str) else None


def context_refused(prompt_tokens: int | None, context_tokens: int | None) -> PermanentError:
    """The failure for a prompt the server refused as longer than its context."""
    return PermanentError(
        CONTEXT_REFUSED.format(
            prefix=CONTEXT_PREFIX, detail=context_detail(prompt_tokens, context_tokens)
        )
    )
