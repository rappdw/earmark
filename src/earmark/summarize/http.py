"""The HTTP side of a model-server client: a local-only network policy and a small endpoint.

Every request to the model server goes through ``LocalEndpoint``. Its network backend
resolves the host, refuses unless every address is loopback or private, and connects to the
address it checked, so a name that points at a public address never receives a transcript.
The endpoint follows no redirects, reads no proxy variables, keeps no cookies, caps every
response, and never copies server text into a message.
"""

import ipaddress
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

import httpcore2
import httpx2

from earmark.config import is_local_ip
from earmark.errors import PermanentError, TransientError
from earmark.fetch import (
    MIB,
    USER_AGENT,
    IPAddress,
    NetworkTransport,
    Resolve,
    parse_retry_after,
    system_resolve,
)
from earmark.models import utc_now
from earmark.summarize.options import LlmOptions

METADATA_MAX_BYTES: Final = 1 * MIB
TOKENIZE_MAX_BYTES: Final = 64 * MIB
COMPLETION_MAX_BYTES: Final = 16 * MIB
ERROR_MAX_BYTES: Final = 64 * 1024
CONNECT_TIMEOUT_S: Final = 10.0
METADATA_TIMEOUT_S: Final = 60.0
MAX_HOST_CHARS: Final = 100

REDIRECT: Final = (
    "the model server at {host} answered with a redirect (HTTP {status}); redirects are not "
    "followed, check EARMARK_LLM_BASE_URL"
)
REFUSED_AUTH: Final = (
    "the model server at {host} refused the request: HTTP {status} (check EARMARK_LLM_API_KEY)"
)
NOT_FOUND: Final = (
    "the model server at {host} answered HTTP 404 (check EARMARK_LLM_BASE_URL, the server's "
    "root URL, EARMARK_LLM_BACKEND and EARMARK_LLM_MODEL)"
)
FAILED: Final = "the model server at {host} failed: HTTP {status}"
REJECTED: Final = "the model server at {host} rejected the request: HTTP {status}"
UNREADABLE: Final = "the model server at {host} returned a response earmark cannot read"
TOO_LARGE: Final = "the model server at {host} returned more than {mib} MiB"
TIMEOUT: Final = (
    "the model server at {host} did not answer within {t} s (EARMARK_LLM_TIMEOUT_SECONDS)"
)
SLOW: Final = "the model server at {host} did not answer within {t} s; it may be busy or loading"
UNREACHABLE: Final = "the model server at {host} could not be reached: {error}"
LOCAL_REFUSED: Final = (
    "refusing to send the transcript to {host}: it resolves to {address}, which is not a "
    "loopback or private address"
)
LOCAL_REFUSED_LITERAL: Final = (
    "refusing to send the transcript to {host}: {address} is not a loopback or private address"
)
UNRESOLVED: Final = "could not resolve the model server {host}"
UNIX: Final = "refusing to connect to the model server over a unix socket"
INVALID_URL: Final = "invalid EARMARK_LLM_BASE_URL"


class LocalAddressError(PermanentError):
    """The model server's host is, or resolves to, an address that is not local."""


def _cut(host: str) -> str:
    return host if len(host) <= MAX_HOST_CHARS else host[: MAX_HOST_CHARS - 1] + "…"


def _parse_literal(host: str) -> IPAddress | None:
    text = host.strip("[]").partition("%")[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


class LocalNetworkBackend(httpcore2.NetworkBackend):
    """Resolves, checks that every address is local, and connects to the address it checked."""

    def __init__(
        self, resolve: Resolve = system_resolve, *, inner: httpcore2.NetworkBackend | None = None
    ) -> None:
        self._resolve = resolve
        self._inner: httpcore2.NetworkBackend = inner or httpcore2.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.NetworkStream:
        shown = _cut(host)
        literal = _parse_literal(host)
        candidates: list[IPAddress]
        if literal is not None:
            candidates = [literal]
            if not is_local_ip(literal):
                raise LocalAddressError(LOCAL_REFUSED_LITERAL.format(host=shown, address=literal))
        else:
            try:
                candidates = list(self._resolve(host, port))
            except OSError as exc:
                raise TransientError(UNRESOLVED.format(host=shown)) from exc
            if not candidates:
                raise TransientError(UNRESOLVED.format(host=shown))
            for address in candidates:
                if not is_local_ip(address):
                    raise LocalAddressError(LOCAL_REFUSED.format(host=shown, address=address))
        options = list(socket_options) if socket_options is not None else None
        last: Exception = TransientError(UNRESOLVED.format(host=shown))
        for address in candidates:
            try:
                return self._inner.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=options,
                )
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as exc:
                last = exc
        raise last

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.NetworkStream:
        raise PermanentError(UNIX)

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    data: object  # parsed JSON; None for an error body that is empty or not JSON
    retry_after_s: float | None = None


class LocalEndpoint:
    """One model server's HTTP client. Raises only earmark's own messages."""

    def __init__(
        self,
        options: LlmOptions,
        *,
        transport: httpx2.BaseTransport | None = None,
        resolve: Resolve = system_resolve,
        network: httpcore2.NetworkBackend | None = None,
        timeout_s: float | None = None,  # doctor's probe timeout; None: the settings'
    ) -> None:
        self._options = options
        self._transport = transport
        self._resolve = resolve
        self._network = network
        self._timeout_s = timeout_s
        self._client: httpx2.Client | None = None

    @property
    def host(self) -> str:
        return self._options.host

    def _get_client(self) -> httpx2.Client:
        if self._client is None:
            transport = self._transport or NetworkTransport(
                LocalNetworkBackend(self._resolve, inner=self._network)
            )
            self._client = httpx2.Client(
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
        return self._client

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.close()

    def _read_seconds(self, generation: bool) -> float:
        if self._timeout_s is not None:
            return self._timeout_s
        if generation:
            return self._options.timeout_s
        return min(METADATA_TIMEOUT_S, self._options.timeout_s)

    def _timeout(self, generation: bool) -> httpx2.Timeout:
        read = self._read_seconds(generation)
        connect = CONNECT_TIMEOUT_S
        if self._timeout_s is not None:
            connect = min(connect, self._timeout_s)
        return httpx2.Timeout(connect=connect, read=read, write=read, pool=connect)

    def get(self, path: str, /, *, max_bytes: int = METADATA_MAX_BYTES) -> Reply:
        return self._request("GET", path, None, max_bytes, False)

    def post(
        self,
        path: str,
        body: Mapping[str, object],
        /,
        *,
        max_bytes: int = METADATA_MAX_BYTES,
        generation: bool = False,
    ) -> Reply:
        return self._request("POST", path, body, max_bytes, generation)

    def _request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        max_bytes: int,
        generation: bool,
    ) -> Reply:
        headers: dict[str, str] = {}
        if self._options.api_key is not None:
            headers["Authorization"] = f"Bearer {self._options.api_key.get_secret_value()}"
        content: bytes | None = None
        if body is not None:
            content = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        client = self._get_client()
        client.cookies.clear()
        timeout = self._timeout(generation)
        host = self.host
        try:
            with client.stream(
                method,
                self._options.base_url + path,
                content=content,
                headers=headers,
                timeout=timeout,
            ) as response:
                return self._read(response, max_bytes)
        except httpx2.ReadTimeout as exc:
            seconds = self._read_seconds(generation)
            if generation:
                raise PermanentError(TIMEOUT.format(host=host, t=f"{seconds:g}")) from exc
            raise TransientError(SLOW.format(host=host, t=f"{seconds:g}")) from exc
        except (httpx2.TimeoutException, httpx2.TransportError, httpx2.DecodingError) as exc:
            raise TransientError(UNREACHABLE.format(host=host, error=type(exc).__name__)) from exc
        except httpx2.InvalidURL as exc:
            raise PermanentError(INVALID_URL) from exc

    def _read(self, response: httpx2.Response, max_bytes: int) -> Reply:
        status = response.status_code
        host = self.host
        if 300 <= status < 400:
            raise PermanentError(REDIRECT.format(host=host, status=status))
        ok = 200 <= status < 300
        limit = max_bytes if ok else ERROR_MAX_BYTES
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                if ok:
                    raise PermanentError(TOO_LARGE.format(host=host, mib=max_bytes // MIB))
                break
        data: object = None
        try:
            data = json.loads(bytes(body[:limit]))
        except (ValueError, RecursionError):
            if ok:
                raise PermanentError(UNREADABLE.format(host=host)) from None
        if ok:
            return Reply(status, data)
        retry = parse_retry_after(response.headers.get("Retry-After"), utc_now())
        return Reply(status, data, retry_after_s=retry)

    def failure(self, reply: Reply) -> PermanentError | TransientError:
        host, status = self.host, reply.status
        if status in (401, 403):
            return PermanentError(REFUSED_AUTH.format(host=host, status=status))
        if status == 404:
            return PermanentError(NOT_FOUND.format(host=host))
        if status in (408, 429) or 500 <= status <= 599:
            return TransientError(
                FAILED.format(host=host, status=status), retry_after_s=reply.retry_after_s
            )
        return PermanentError(REJECTED.format(host=host, status=status))
