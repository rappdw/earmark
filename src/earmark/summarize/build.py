"""Builds the model-server client for the configured backend, without making a request."""

import logging

import httpcore2
import httpx2

from earmark.config import Settings
from earmark.fetch import Resolve, system_resolve
from earmark.summarize.http import LocalEndpoint
from earmark.summarize.ollama import OllamaSummarizer
from earmark.summarize.openai_compat import OpenAICompatSummarizer
from earmark.summarize.options import LlmOptions

logger = logging.getLogger(__name__)


def build_summarizer(
    settings: Settings,
    *,
    transport: httpx2.BaseTransport | None = None,
    resolve: Resolve = system_resolve,
    network: httpcore2.NetworkBackend | None = None,
) -> OllamaSummarizer | OpenAICompatSummarizer:
    """Build the client without making a request. ConfigError from LlmOptions."""
    options = LlmOptions.from_settings(settings)
    endpoint = LocalEndpoint(options, transport=transport, resolve=resolve, network=network)
    summarizer: OllamaSummarizer | OpenAICompatSummarizer
    extra = ""
    if options.backend == "ollama":
        summarizer = OllamaSummarizer(options, endpoint)
        extra = f", num_ctx {options.context_tokens}"
    else:
        summarizer = OpenAICompatSummarizer(options, endpoint)
    logger.info(
        "summaries: %s at %s, model %s, output up to %d tokens, timeout %g s%s",
        options.backend,
        options.host,
        options.model,
        options.max_output_tokens,
        options.timeout_s,
        extra,
    )
    return summarizer
