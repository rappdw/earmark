"""The summary settings of a model server, checked without contacting it.

Light: the standard library, pydantic, ``earmark.config`` and ``earmark.endpoint`` only, so
the API can validate the settings at startup without importing an HTTP client. Every message
is earmark's own and carries no input value.
"""

from dataclasses import dataclass
from typing import Final, Literal, Self

from pydantic import SecretStr

from earmark.config import ConfigError, Settings
from earmark.endpoint import host_label

ServerBackend = Literal["ollama", "llama_cpp", "vllm"]
SERVER_BACKENDS: Final = ("ollama", "llama_cpp", "vllm")
CONTEXT_HEADROOM_TOKENS: Final = 1024
OllamaSource = Literal["local", "cloud"]

URL_REQUIRED: Final = (
    "EARMARK_LLM_BASE_URL: required when EARMARK_LLM_BACKEND={backend} (the model server's "
    "root URL, such as http://ollama:11434)"
)
MODEL_REQUIRED: Final = (
    "EARMARK_LLM_MODEL: required when EARMARK_LLM_BACKEND={backend} (the model name the "
    "server serves, such as gpt-oss:120b)"
)
CLOUD_MODEL: Final = (
    "EARMARK_LLM_MODEL: names an Ollama cloud model (a :cloud tag, or a tag ending in "
    "-cloud), which Ollama would send off this machine; use a model Ollama runs itself"
)
MODEL_SUFFIXES: Final = "EARMARK_LLM_MODEL: has more than one :local or :cloud suffix"
CONTEXT_REQUIRED: Final = (
    "EARMARK_LLM_CONTEXT_TOKENS: required when EARMARK_LLM_BACKEND=ollama (the context "
    "earmark asks Ollama for, num_ctx, such as 131072)"
)
CONTEXT_TOO_SMALL: Final = (
    "EARMARK_LLM_CONTEXT_TOKENS: must be at least EARMARK_LLM_MAX_OUTPUT_TOKENS + 1024 ({need})"
)

_CLOUD_TAG: Final = "-cloud"


def parse_ollama_source(model: str) -> tuple[str, OllamaSource | None]:
    """Split a model name as Ollama does: the name without its source suffix, and the source.

    Mirrors ``parseSourceSuffix`` in Ollama's ``internal/modelref``: the last ``:`` begins
    the suffix, which is ``cloud``, ``local``, or a tag without ``/`` ending in ``-cloud``.
    """
    text = model.strip()
    before, colon, suffix = text.rpartition(":")
    if not colon:
        return text, None
    suffix = suffix.strip()
    lowered = suffix.lower()
    if lowered == "cloud":
        return before, "cloud"
    if lowered == "local":
        return before, "local"
    if "/" not in suffix and lowered.endswith(_CLOUD_TAG):
        return f"{before}:{suffix[: -len(_CLOUD_TAG)]}", "cloud"
    return text, None


def ollama_model_ref(model: str) -> str:
    """The name earmark asks Ollama for: always a local model (``<model>:local``)."""
    _, source = parse_ollama_source(model)
    return model if source == "local" else f"{model}:local"


@dataclass(frozen=True, slots=True)
class LlmOptions:
    backend: ServerBackend
    base_url: str  # validated by Settings, no trailing slash
    model: str
    api_key: SecretStr | None
    context_tokens: int | None  # ollama only; None for the other two
    max_output_tokens: int
    timeout_s: float
    max_transcript_chars: int

    @property
    def host(self) -> str:
        return host_label(self.base_url)

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        """Every problem in one ConfigError; ValueError for none or fake (a caller bug)."""
        backend = settings.llm_backend
        if backend not in SERVER_BACKENDS:
            raise ValueError(f"{backend!r} is not a model server backend")
        problems: list[str] = []
        if settings.llm_base_url is None:
            problems.append(URL_REQUIRED.format(backend=backend))
        model = settings.llm_model
        if model is None:
            problems.append(MODEL_REQUIRED.format(backend=backend))
        context: int | None = None
        if backend == "ollama":
            if model is not None:
                base, source = parse_ollama_source(model)
                if source == "cloud":
                    problems.append(CLOUD_MODEL)
                if source is not None and parse_ollama_source(base)[1] is not None:
                    problems.append(MODEL_SUFFIXES)
            context = settings.llm_context_tokens
            need = settings.llm_max_output_tokens + CONTEXT_HEADROOM_TOKENS
            if context is None:
                problems.append(CONTEXT_REQUIRED)
            elif context < need:
                problems.append(CONTEXT_TOO_SMALL.format(need=need))
        if problems or settings.llm_base_url is None or model is None:
            raise ConfigError(problems)
        return cls(
            backend=backend,
            base_url=settings.llm_base_url.rstrip("/"),
            model=model,
            api_key=settings.llm_api_key,
            context_tokens=context,
            max_output_tokens=settings.llm_max_output_tokens,
            timeout_s=settings.llm_timeout_seconds,
            max_transcript_chars=settings.llm_max_transcript_chars,
        )
