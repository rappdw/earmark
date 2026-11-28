"""Summaries through Ollama's native chat API.

Gates on a version that refuses an over-long prompt instead of cutting it, asks only for the
local model (``<model>:local``, so Ollama never forwards the prompt to its cloud), sends
``truncate: false`` and ``shift: false``, and cross-checks the usage afterwards.
"""

import re
from typing import Final

from earmark.errors import PermanentError
from earmark.models import SummaryInput, SummaryResult
from earmark.summarize import http
from earmark.summarize._parse import clean_version, context_refused, error_text, positive_int
from earmark.summarize.base import (
    CONTEXT_OVERRUN,
    CONTEXT_PREFIX,
    MIN_OLLAMA_VERSION,
    parse_ollama_version,
)
from earmark.summarize.http import LocalEndpoint, Reply
from earmark.summarize.options import LlmOptions, ollama_model_ref

VERSION_PATH: Final = "/api/version"
CHAT_PATH: Final = "/api/chat"
CONTEXT_STATUSES: Final = frozenset({400, 413, 500})
CONTEXT_MARKERS: Final = (
    "longer than the context length",
    "exceeds the available context",
    "context size",
    "maximum context length",
)

OLLAMA_TOO_OLD: Final = (
    "Ollama {version} at {host} is older than 0.40.17, the first release that refuses an "
    "over-long prompt instead of cutting it; upgrade it"
)
OLLAMA_NO_MODEL: Final = (
    "model not found on {host} as a local model; check EARMARK_LLM_MODEL (ollama pull "
    "{model}); a cloud model is refused"
)
OLLAMA_USAGE_MISSING: Final = (
    "the model server did not report token counts; earmark relied on Ollama refusing an "
    "over-long prompt"
)

_TOKENS: Final = re.compile(r"\((\d{1,9}) tokens\)")


def check_version(endpoint: LocalEndpoint, reply: Reply) -> None:
    """Raise unless the ``/api/version`` reply is a release that refuses over-long prompts."""
    if not 200 <= reply.status < 300:
        raise endpoint.failure(reply)
    version = reply.data.get("version") if isinstance(reply.data, dict) else None
    parsed = parse_ollama_version(version) if isinstance(version, str) else None
    if parsed is None or parsed < MIN_OLLAMA_VERSION:
        raise PermanentError(
            OLLAMA_TOO_OLD.format(version=clean_version(version), host=endpoint.host)
        )


class OllamaSummarizer:
    def __init__(self, options: LlmOptions, endpoint: LocalEndpoint) -> None:
        self._options = options
        self._endpoint = endpoint

    @property
    def backend(self) -> str:
        return "ollama"

    @property
    def model(self) -> str:
        return self._options.model

    @property
    def max_output_tokens(self) -> int:
        return self._options.max_output_tokens

    def close(self) -> None:
        self._endpoint.close()

    def summarize(self, request: SummaryInput, /) -> SummaryResult:
        o = self._options
        context = o.context_tokens
        if context is None:  # LlmOptions.from_settings guarantees it for ollama
            raise ValueError("ollama needs a context size")
        check_version(self._endpoint, self._endpoint.get(VERSION_PATH))
        body: dict[str, object] = {
            "model": ollama_model_ref(o.model),
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": request.transcript},
            ],
            "stream": False,
            "truncate": False,
            "shift": False,
            "options": {"num_ctx": context, "num_predict": o.max_output_tokens},
        }
        reply = self._endpoint.post(
            CHAT_PATH, body, max_bytes=http.COMPLETION_MAX_BYTES, generation=True
        )
        if not 200 <= reply.status < 300:
            self._raise_failure(reply)
        return self._result(reply, context)

    def _raise_failure(self, reply: Reply) -> None:
        if reply.status in CONTEXT_STATUSES:
            text = error_text(reply.data)
            if text is not None and any(m in text.lower() for m in CONTEXT_MARKERS):
                numbers = [int(n) for n in _TOKENS.findall(text)]
                if len(numbers) == 2:
                    raise context_refused(positive_int(numbers[0]), positive_int(numbers[1]))
                raise context_refused(None, None)
        if reply.status == 404:
            raise PermanentError(
                OLLAMA_NO_MODEL.format(host=self._endpoint.host, model=self._options.model)
            )
        raise self._endpoint.failure(reply)

    def _result(self, reply: Reply, context: int) -> SummaryResult:
        unreadable = PermanentError(http.UNREADABLE.format(host=self._endpoint.host))
        data = reply.data
        if not isinstance(data, dict) or data.get("done") is not True:
            raise unreadable
        message = data.get("message")
        if not isinstance(message, dict):
            raise unreadable
        content = message.get("content")
        if not isinstance(content, str):
            raise unreadable
        done = data.get("done_reason")
        prompt = positive_int(data.get("prompt_eval_count"))
        completion = positive_int(data.get("eval_count"))
        warnings: tuple[str, ...] = ()
        if prompt is None or completion is None:
            warnings = (OLLAMA_USAGE_MISSING,)
        elif prompt + completion > context:
            raise PermanentError(
                CONTEXT_OVERRUN.format(
                    prefix=CONTEXT_PREFIX, prompt=prompt, completion=completion, context=context
                )
            )
        return SummaryResult(
            text=content,
            model=self._options.model,
            finish_reason=done if isinstance(done, str) else None,
            prompt_tokens=prompt,
            completion_tokens=completion,
            context_tokens=context,
            warnings=warnings,
        )
