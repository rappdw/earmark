"""LlmOptions, the Ollama model-name rules, and the light import of the options module."""

import subprocess
import sys
from typing import Any

import pytest
from pydantic import SecretStr

from earmark.config import ConfigError, Settings
from earmark.summarize import options as opts
from earmark.summarize.options import (
    LlmOptions,
    ollama_model_ref,
    parse_ollama_source,
)


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_backend": "ollama",
        "llm_base_url": "http://ollama:11434",
        "llm_model": "gpt-oss:120b",
        "llm_context_tokens": 131072,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("backend", ["ollama", "llama_cpp", "vllm"])
def test_llm_options_from_settings(backend: str) -> None:
    s = settings(
        llm_backend=backend,
        llm_api_key=SecretStr("key-123"),
        llm_max_output_tokens=4096,
        llm_timeout_seconds=90,
        llm_max_transcript_chars=50_000,
    )
    options = LlmOptions.from_settings(s)
    assert options.backend == backend
    assert options.base_url == "http://ollama:11434"
    assert options.host == "ollama:11434"
    assert options.model == "gpt-oss:120b"
    assert options.api_key is not None
    assert options.api_key.get_secret_value() == "key-123"
    assert options.max_output_tokens == 4096
    assert options.timeout_s == 90
    assert options.max_transcript_chars == 50_000
    # the setting is Ollama's num_ctx; the other two report their own context
    assert options.context_tokens == (131072 if backend == "ollama" else None)


@pytest.mark.parametrize("backend", ["none", "fake"])
def test_llm_options_refuse_non_server_backends(backend: str) -> None:
    with pytest.raises(ValueError, match="not a model server backend"):
        LlmOptions.from_settings(settings(llm_backend=backend))


def test_llm_options_problems() -> None:
    def problems(**overrides: Any) -> list[str]:
        with pytest.raises(ConfigError) as caught:
            LlmOptions.from_settings(settings(**overrides))
        return caught.value.errors

    assert problems(llm_base_url=None) == [opts.URL_REQUIRED.format(backend="ollama")]
    assert problems(llm_model=None) == [opts.MODEL_REQUIRED.format(backend="ollama")]
    assert problems(llm_context_tokens=None) == [opts.CONTEXT_REQUIRED]
    assert problems(llm_context_tokens=8192 + 1023, llm_max_output_tokens=8192) == [
        opts.CONTEXT_TOO_SMALL.format(need=8192 + 1024)
    ]
    everything = problems(llm_base_url=None, llm_model=None, llm_context_tokens=None)
    assert everything == [
        opts.URL_REQUIRED.format(backend="ollama"),
        opts.MODEL_REQUIRED.format(backend="ollama"),
        opts.CONTEXT_REQUIRED,
    ]
    four = problems(llm_base_url=None, llm_model="x:cloud", llm_context_tokens=9000)
    assert four == [
        opts.URL_REQUIRED.format(backend="ollama"),
        opts.CLOUD_MODEL,
        opts.CONTEXT_TOO_SMALL.format(need=8192 + 1024),
    ]
    for text in everything + four:
        assert "x:cloud" not in text
        assert "9000" not in text


def test_llm_options_context_at_the_limit_is_accepted() -> None:
    options = LlmOptions.from_settings(settings(llm_context_tokens=8192 + 1024))
    assert options.context_tokens == 9216


@pytest.mark.parametrize(
    "model", ["gpt-oss:120b-cloud", "gpt-oss:cloud", "GPT-OSS:Cloud", "ns/m:20b-CLOUD"]
)
def test_ollama_cloud_model_refused(model: str) -> None:
    with pytest.raises(ConfigError) as caught:
        LlmOptions.from_settings(settings(llm_model=model))
    assert caught.value.errors == [opts.CLOUD_MODEL]
    assert model not in str(caught.value)
    # the other servers take the same name: it is only Ollama that forwards it
    for backend in ("vllm", "llama_cpp"):
        assert (
            LlmOptions.from_settings(settings(llm_backend=backend, llm_model=model)).model == model
        )


@pytest.mark.parametrize("model", ["x:local:local", "x:cloud:local"])
def test_ollama_model_suffixes_refused(model: str) -> None:
    with pytest.raises(ConfigError) as caught:
        LlmOptions.from_settings(settings(llm_model=model))
    assert caught.value.errors == [opts.MODEL_SUFFIXES]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-oss:120b", ("gpt-oss:120b", None)),
        ("gpt-oss:120b-cloud", ("gpt-oss:120b", "cloud")),
        ("gpt-oss:cloud", ("gpt-oss", "cloud")),
        ("x:Local", ("x", "local")),
        ("x:local:local", ("x:local", "local")),
        ("registry.example.com:5000/m-cloud", ("registry.example.com:5000/m-cloud", None)),
        ("registry.example.com:5000/m", ("registry.example.com:5000/m", None)),
        ("plain", ("plain", None)),
    ],
)
def test_parse_ollama_source(model: str, expected: tuple[str, str | None]) -> None:
    assert parse_ollama_source(model) == expected


@pytest.mark.parametrize(
    ("model", "ref"),
    [
        ("gpt-oss:120b", "gpt-oss:120b:local"),
        ("gpt-oss", "gpt-oss:local"),
        ("x:local", "x:local"),
        ("x:LOCAL", "x:LOCAL"),
    ],
)
def test_ollama_model_ref(model: str, ref: str) -> None:
    assert ollama_model_ref(model) == ref


def test_options_module_is_light() -> None:
    code = (
        "import sys, earmark.summarize.options;"
        "bad = [m for m in ('httpx2', 'httpcore2', 'earmark.summarize.http') if m in sys.modules];"
        "print(bad)"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"
