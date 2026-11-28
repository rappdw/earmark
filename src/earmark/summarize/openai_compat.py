"""Summaries through an OpenAI-compatible chat endpoint: llama-server and vLLM.

Both count the prompt's tokens before generating (llama-server through
``/v1/chat/completions/input_tokens``, vLLM through ``/tokenize``), refuse a prompt that
cannot fit with the summary, and cross-check the server's own usage figures afterwards.
Nothing is ever truncated or kept from a partial read.
"""

import re
from typing import Final

from earmark.errors import PermanentError
from earmark.models import SummaryInput, SummaryResult
from earmark.summarize import http
from earmark.summarize._parse import context_refused, error_text, positive_int
from earmark.summarize.base import (
    CONTEXT_COUNTED,
    CONTEXT_OVERRUN,
    CONTEXT_PREFIX,
    CONTEXT_UNREAD,
)
from earmark.summarize.http import LocalEndpoint, Reply
from earmark.summarize.options import LlmOptions

PROMPT_SLACK_TOKENS: Final = 8
CHAT_PATH: Final = "/v1/chat/completions"
LLAMA_PROPS_PATH: Final = "/props"
LLAMA_COUNT_PATH: Final = "/v1/chat/completions/input_tokens"
VLLM_TOKENIZE_PATH: Final = "/tokenize"
EXCEED_CONTEXT_TYPE: Final = "exceed_context_size_error"
VLLM_CONTEXT_MARKER: Final = "maximum context length"

LLAMA_NO_CONTEXT: Final = (
    "could not read the context size from llama-server at {host} (GET /props); run one model "
    "per server, not router mode"
)
LLAMA_NO_COUNT: Final = (
    "llama-server at {host} cannot count a prompt's tokens (POST "
    "/v1/chat/completions/input_tokens); update llama.cpp (v1.1.0 has it)"
)
VLLM_NO_COUNT: Final = "could not count the prompt's tokens at vLLM on {host} (POST /tokenize)"
USAGE_MISSING: Final = (
    "the model server did not report token counts; earmark checked the prompt's size before "
    "the call only"
)

_VLLM_CONTEXT: Final = re.compile(r"maximum context length is (\d{1,12}) tokens")
_VLLM_PROMPT: Final = re.compile(r"contains (?:at least )?(\d{1,12}) input tokens")


def _error_dict(reply: Reply) -> dict[str, object] | None:
    data = reply.data
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            return error
    return None


class OpenAICompatSummarizer:
    """``llama_cpp`` and ``vllm``; one instance serves one model on one server."""

    def __init__(self, options: LlmOptions, endpoint: LocalEndpoint) -> None:
        self._options = options
        self._endpoint = endpoint

    @property
    def backend(self) -> str:
        return self._options.backend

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
        messages = [
            {"role": "system", "content": request.instructions},
            {"role": "user", "content": request.transcript},
        ]
        if o.backend == "vllm":
            prompt_tokens, context = self._count_vllm(messages)
        else:
            context = self._llama_context()
            prompt_tokens = self._count_llama(messages)
        if prompt_tokens + o.max_output_tokens > context:
            raise PermanentError(
                CONTEXT_COUNTED.format(
                    prefix=CONTEXT_PREFIX,
                    prompt=prompt_tokens,
                    output=o.max_output_tokens,
                    need=prompt_tokens + o.max_output_tokens,
                    context=context,
                )
            )
        return self._generate(messages, prompt_tokens, context)

    # -- llama-server ----------------------------------------------------------------------

    def _llama_context(self) -> int:
        reply = self._endpoint.get(LLAMA_PROPS_PATH)
        if not 200 <= reply.status < 300:
            raise self._endpoint.failure(reply)
        data = reply.data
        settings = data.get("default_generation_settings") if isinstance(data, dict) else None
        n_ctx = positive_int(settings.get("n_ctx")) if isinstance(settings, dict) else None
        if n_ctx is None:
            raise PermanentError(LLAMA_NO_CONTEXT.format(host=self._endpoint.host))
        return n_ctx

    def _chat_body(self, messages: list[dict[str, str]]) -> dict[str, object]:
        o = self._options
        return {
            "model": o.model,
            "messages": messages,
            "max_tokens": o.max_output_tokens,
            "stream": False,
        }

    def _count_llama(self, messages: list[dict[str, str]]) -> int:
        reply = self._endpoint.post(LLAMA_COUNT_PATH, self._chat_body(messages))
        if 200 <= reply.status < 300:
            data = reply.data if isinstance(reply.data, dict) else {}
            tokens = positive_int(data.get("input_tokens"))
            if tokens is None:
                raise PermanentError(http.UNREADABLE.format(host=self._endpoint.host))
            return tokens
        self._raise_llama_refusal(reply)
        if reply.status == 404:
            raise PermanentError(LLAMA_NO_COUNT.format(host=self._endpoint.host))
        raise self._endpoint.failure(reply)

    def _raise_llama_refusal(self, reply: Reply) -> None:
        error = _error_dict(reply)
        if error is not None and error.get("type") == EXCEED_CONTEXT_TYPE:
            raise context_refused(
                positive_int(error.get("n_prompt_tokens")), positive_int(error.get("n_ctx"))
            )

    # -- vLLM ------------------------------------------------------------------------------

    def _count_vllm(self, messages: list[dict[str, str]]) -> tuple[int, int]:
        body: dict[str, object] = {
            "model": self._options.model,
            "messages": messages,
            "add_generation_prompt": True,
        }
        reply = self._endpoint.post(VLLM_TOKENIZE_PATH, body, max_bytes=http.TOKENIZE_MAX_BYTES)
        host = self._endpoint.host
        if 200 <= reply.status < 300:
            data = reply.data if isinstance(reply.data, dict) else {}
            count = positive_int(data.get("count"))
            limit = positive_int(data.get("max_model_len"))
            if count is None or limit is None:
                raise PermanentError(VLLM_NO_COUNT.format(host=host))
            return count, limit
        if reply.status == 400 and self._is_vllm_context_error(reply):
            # vLLM 0.34.1 refuses a prompt over twice max_model_len here, and the numbers in
            # that message are the tokenize limit, not the model's context: show none.
            raise context_refused(None, None)
        if reply.status == 404:
            raise PermanentError(VLLM_NO_COUNT.format(host=host))
        raise self._endpoint.failure(reply)

    @staticmethod
    def _is_vllm_context_error(reply: Reply) -> bool:
        text = error_text(reply.data)
        return text is not None and VLLM_CONTEXT_MARKER in text.lower()

    def _raise_vllm_refusal(self, reply: Reply) -> None:
        if reply.status != 400 or not self._is_vllm_context_error(reply):
            return
        text = error_text(reply.data) or ""
        context = _VLLM_CONTEXT.search(text)
        prompt = _VLLM_PROMPT.search(text)
        raise context_refused(
            positive_int(int(prompt.group(1))) if prompt else None,
            positive_int(int(context.group(1))) if context else None,
        )

    # -- the generating call ---------------------------------------------------------------

    def _generate(
        self, messages: list[dict[str, str]], counted: int, context: int
    ) -> SummaryResult:
        o = self._options
        reply = self._endpoint.post(
            CHAT_PATH,
            self._chat_body(messages),
            max_bytes=http.COMPLETION_MAX_BYTES,
            generation=True,
        )
        if not 200 <= reply.status < 300:
            if o.backend == "vllm":
                self._raise_vllm_refusal(reply)
            else:
                self._raise_llama_refusal(reply)
            raise self._endpoint.failure(reply)
        unreadable = PermanentError(http.UNREADABLE.format(host=self._endpoint.host))
        data = reply.data
        choices = data.get("choices") if isinstance(data, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(first, dict) or not isinstance(message, dict):
            raise unreadable
        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise unreadable
        finish = first.get("finish_reason")
        usage = data.get("usage") if isinstance(data, dict) else None
        prompt = completion = None
        if isinstance(usage, dict):
            prompt = positive_int(usage.get("prompt_tokens"))
            completion = positive_int(usage.get("completion_tokens"))
        warnings: tuple[str, ...] = ()
        if prompt is None or completion is None:
            warnings = (USAGE_MISSING,)
        else:
            if prompt < counted - PROMPT_SLACK_TOKENS:
                raise PermanentError(
                    CONTEXT_UNREAD.format(prefix=CONTEXT_PREFIX, seen=prompt, expected=counted)
                )
            if prompt + completion > context:
                raise PermanentError(
                    CONTEXT_OVERRUN.format(
                        prefix=CONTEXT_PREFIX,
                        prompt=prompt,
                        completion=completion,
                        context=context,
                    )
                )
        return SummaryResult(
            text=content,
            model=o.model,
            finish_reason=finish if isinstance(finish, str) else None,
            prompt_tokens=prompt,
            completion_tokens=completion,
            context_tokens=context,
            warnings=warnings,
        )
