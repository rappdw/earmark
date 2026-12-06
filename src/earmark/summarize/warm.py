"""Asks the local model server to load the summary model: the API process's one outbound call.

``POST /v1/summaries/warm`` answers at once and, after the answer was sent, the route calls
``Warmer.start``. For Ollama that starts one daemon thread, which sends the version check and
one load request (the model, and ``num_ctx`` so the summary that follows finds the same
runner) through ``LocalEndpoint``, so the private-address guard, the timeouts and the
messages are the worker's. Nothing is retried; a failure is logged in earmark's own words.
"""

import logging
import threading
import time
from collections.abc import Callable
from typing import Final

import httpcore2
import httpx2

from earmark.config import Settings
from earmark.errors import EarmarkError, PermanentError
from earmark.fakes import FakeWarmer
from earmark.fetch import Resolve, system_resolve
from earmark.summarize.base import Warmer, WarmState
from earmark.summarize.http import LocalEndpoint
from earmark.summarize.ollama import OLLAMA_NO_MODEL, VERSION_PATH, check_version
from earmark.summarize.options import LlmOptions, ollama_model_ref

logger = logging.getLogger(__name__)

GENERATE_PATH: Final = "/api/generate"
THREAD_NAME: Final = "earmark-warm"


class AlwaysLoadedWarmer:
    """llama_cpp and vllm: the server keeps its one model loaded. Contacts nothing."""

    state: WarmState = "always_loaded"

    def start(self, label: str, /) -> None:
        return None


class OllamaWarmer:
    state: WarmState = "loading"

    def __init__(
        self,
        options: LlmOptions,
        endpoint_factory: Callable[[], LocalEndpoint],
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._options = options
        self._factory = endpoint_factory
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self, label: str, /) -> None:
        try:
            self._start(label)
        except Exception as exc:  # noqa: BLE001 - a raising background task would print a traceback
            logger.error(
                "summary model warm-up for %s: could not start the load request (%s)",
                label,
                _name(exc),
            )

    def _start(self, label: str) -> None:
        with self._lock:
            if self._thread is not None:
                busy = True
            else:
                busy = False
                thread = threading.Thread(
                    target=self._run, args=(label,), name=THREAD_NAME, daemon=True
                )
                self._thread = thread
                try:
                    thread.start()
                except RuntimeError as exc:
                    self._thread = None
                    logger.error(
                        "summary model warm-up for %s: could not start the load request (%s)",
                        label,
                        _name(exc),
                    )
                    return
        if busy:
            logger.info("summary model warm-up for %s: a load request is already in flight", label)
        else:
            logger.info("summary model warm-up for %s: load request started", label)

    def join(self, timeout: float) -> bool:
        """Wait for the load in flight, if any; True when none is left. For tests."""
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        with self._lock:
            return self._thread is None

    def _run(self, label: str) -> None:
        started = self._monotonic()
        endpoint: LocalEndpoint | None = None
        try:
            endpoint = self._factory()
            check_version(endpoint, endpoint.get(VERSION_PATH))
            body: dict[str, object] = {
                "model": ollama_model_ref(self._options.model),
                "options": {"num_ctx": self._options.context_tokens},
            }
            reply = endpoint.post(GENERATE_PATH, body, generation=True)
            if reply.status == 404:
                raise PermanentError(
                    OLLAMA_NO_MODEL.format(host=endpoint.host, model=self._options.model)
                )
            if not 200 <= reply.status < 300:
                raise endpoint.failure(reply)
            logger.info(
                "summary model warm-up for %s: the model server at %s answered HTTP %d "
                "after %.1f s",
                label,
                endpoint.host,
                reply.status,
                self._monotonic() - started,
            )
        except EarmarkError as exc:
            logger.warning(
                "summary model warm-up for %s failed after %.1f s: %s",
                label,
                self._monotonic() - started,
                exc.message,
            )
        except Exception as exc:  # noqa: BLE001 - reported by type name only
            logger.error(
                "summary model warm-up for %s failed after %.1f s: %s",
                label,
                self._monotonic() - started,
                _name(exc),
            )
        finally:
            try:
                if endpoint is not None:
                    endpoint.close()
            finally:
                with self._lock:
                    self._thread = None


def _name(exc: BaseException) -> str:
    return type(exc).__name__


def build_warmer(
    settings: Settings,
    *,
    transport: Callable[[], httpx2.BaseTransport] | None = None,
    resolve: Resolve = system_resolve,
    network: httpcore2.NetworkBackend | None = None,
) -> Warmer | None:
    """None for none; FakeWarmer for fake; AlwaysLoadedWarmer for llama_cpp and vllm;
    OllamaWarmer for ollama. Contacts nothing. ConfigError from LlmOptions."""
    backend = settings.llm_backend
    if backend == "none":
        return None
    if backend == "fake":
        return FakeWarmer()
    options = LlmOptions.from_settings(settings)
    if options.backend != "ollama":
        return AlwaysLoadedWarmer()

    def endpoint() -> LocalEndpoint:
        return LocalEndpoint(
            options,
            transport=None if transport is None else transport(),
            resolve=resolve,
            network=network,
        )

    return OllamaWarmer(options, endpoint)
