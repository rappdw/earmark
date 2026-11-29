"""The OAuth token client for ``EARMARK_SMTP_AUTH=xoauth2``: one client-credentials request.

``http.client`` over earmark's own socket, so the request shares the mailer's watchdog,
socket factory and TLS context factory, follows no redirect, reads no proxy variable and
keeps no cookie. The token is kept in memory only.

Nothing the endpoint says reaches a message: a non-200 body is dropped, a 200 body is parsed
for three fields and dropped. No message carries the client id, the secret, the token, the
token URL's path or query. ``get_secret_value()`` is called only on the line that sends a
value.
"""

import base64
import http.client
import json
import logging
import re
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlencode

from pydantic import SecretStr

import earmark
from earmark.config import ConfigError
from earmark.errors import PermanentError, TransientError
from earmark.mail.mailfile import MailAccount, read_client_secret
from earmark.mail.net import (
    DEFAULT_CONTEXT_FACTORY,
    ContextFactory,
    Deadline,
    SocketFactory,
    raw_socket,
)

logger = logging.getLogger(__name__)

TOKEN_TIMEOUT_S: Final = 30.0
TOKEN_RESPONSE_MAX_BYTES: Final = 64 * 1024
TOKEN_REUSE_MARGIN_S: Final = 300.0
EXPIRES_IN_MAX_S: Final = 31_536_000
_DIGITS: Final = re.compile(r"[0-9]{1,10}")
_HOST_SHOWN_CHARS: Final = 100


@dataclass(frozen=True, slots=True)
class AccessToken:
    value: SecretStr
    expires_in_s: int | None  # None: used once, never cached
    fresh_until: float | None  # clock() value: obtained_at + expires_in - 300


class TokenResponseError(ValueError):
    """Which rule a 200 response broke; its text names the rule, never a value."""


def _expires_in(value: object) -> int | None:
    number: int | None = None
    if type(value) is int:
        number = value
    elif isinstance(value, str) and _DIGITS.fullmatch(value) is not None:
        number = int(value)
    if number is None or not 1 <= number <= EXPIRES_IN_MAX_S:
        return None
    return number


def parse_token_response(body: bytes) -> tuple[SecretStr, int | None]:
    """(access_token, expires_in) from a 200 body, or ``TokenResponseError``."""
    try:
        document = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise TokenResponseError("not JSON") from None
    if not isinstance(document, dict):
        raise TokenResponseError("not a JSON object")
    token = document.get("access_token")
    if not isinstance(token, str) or not token:
        raise TokenResponseError("no access_token")
    if any(not ("!" <= c <= "~") for c in token):
        raise TokenResponseError("the access_token has characters earmark cannot send")
    token_type = document.get("token_type")
    if not isinstance(token_type, str) or token_type.lower() != "bearer":
        raise TokenResponseError("token_type is not bearer")
    return SecretStr(token), _expires_in(document.get("expires_in"))


def xoauth2_initial_response(address: str, token: SecretStr) -> SecretStr:
    """base64 of ``user=<address>\\x01auth=Bearer <token>\\x01\\x01``."""
    raw = f"user={address}\x01auth=Bearer {token.get_secret_value()}\x01\x01"
    return SecretStr(base64.b64encode(raw.encode("ascii")).decode("ascii"))


class _TokenConnection(http.client.HTTPSConnection):
    """An HTTPS connection on earmark's socket path; only ``connect`` differs."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout: float,
        context: ssl.SSLContext,
        factory: SocketFactory | None,
        deadline: Deadline,
    ) -> None:
        super().__init__(host, port, timeout=timeout, context=context)
        self._factory = factory
        self._deadline = deadline
        self._tls_context = context
        self._connect_timeout = timeout

    def connect(self) -> None:
        raw = raw_socket(self._factory, self._deadline, self.host, self.port, self._connect_timeout)
        try:
            self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class TokenSource:
    """Fetches, caches and discards the access token. Thread-safe; one per mailer."""

    def __init__(
        self,
        account: MailAccount,
        *,
        timeout_s: float,
        socket_factory: SocketFactory | None = None,
        context_factory: ContextFactory = DEFAULT_CONTEXT_FACTORY,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._account = account
        self._timeout_s = timeout_s
        self._socket_factory = socket_factory
        self._context_factory = context_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._cached: AccessToken | None = None

    def token(self, *, end: float) -> AccessToken:
        """The cached token while it is fresh, else a new one. ``end`` is a monotonic time."""
        with self._lock:
            cached = self._cached
            if (
                cached is not None
                and cached.fresh_until is not None
                and self._clock() < cached.fresh_until
            ):
                return cached
        return self.fetch(end=end)

    def discard(self, token: AccessToken) -> None:
        with self._lock:
            if self._cached is token:
                self._cached = None

    def fetch(self, *, end: float) -> AccessToken:
        """Always a new request. Caches the token when it comes with an expiry."""
        account = self._account
        host = account.token_host
        shown = host if len(host) <= _HOST_SHOWN_CHARS else host[: _HOST_SHOWN_CHARS - 1] + "…"
        try:
            secret = read_client_secret(account)
        except ConfigError as exc:
            raise PermanentError(exc.errors[0]) from None
        now = time.monotonic()
        end_token = min(end, now + TOKEN_TIMEOUT_S)
        capped = now + TOKEN_TIMEOUT_S <= end
        if end_token - now <= 0:
            raise self._out_of_time(shown, capped=False)
        deadline = Deadline(self._timeout_s, end=end_token)
        basic = base64.b64encode(
            f"{account.client_id}:{secret.get_secret_value()}".encode()
        ).decode("ascii")
        fields = [("grant_type", "client_credentials")]
        if account.scope is not None:
            fields.append(("scope", account.scope))
        headers = {
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": f"earmark/{earmark.__version__}",
        }
        status = 0
        body = b""
        too_big = False
        obtained_at = self._clock()
        conn: _TokenConnection | None = None
        response: http.client.HTTPResponse | None = None
        try:
            context = self._context_factory()
            conn = _TokenConnection(
                account.token_host,
                account.token_port,
                timeout=end_token - now,
                context=context,
                factory=self._socket_factory,
                deadline=deadline,
            )
            conn.request("POST", account.token_target, urlencode(fields), headers)
            response = conn.getresponse()
            status = response.status
            if status == 200:
                length = response.getheader("Content-Length")
                if (
                    length is not None
                    and length.isdigit()
                    and int(length) > TOKEN_RESPONSE_MAX_BYTES
                ):
                    too_big = True
                else:
                    body = response.read(TOKEN_RESPONSE_MAX_BYTES + 1)
                    too_big = len(body) > TOKEN_RESPONSE_MAX_BYTES
        except ssl.SSLCertVerificationError as exc:
            if deadline.expired:
                raise self._out_of_time(shown, capped=capped) from None
            raise PermanentError(
                f"the TLS certificate of {shown} did not verify: {exc.verify_message}; "
                f"check provider.oauth_token_url in EARMARK_MAIL_CONFIG ({account.mail_file})"
            ) from None
        except (OSError, http.client.HTTPException) as exc:
            if deadline.expired or isinstance(exc, TimeoutError):
                raise self._out_of_time(shown, capped=capped) from None
            raise TransientError(
                f"could not get a token from {shown} ({type(exc).__name__})"
            ) from None
        finally:
            deadline.disarm()
            if response is not None:  # a will-close response owns the socket's reader
                response.close()
            if conn is not None:
                conn.close()
        self._check_status(status, shown)
        if too_big:
            raise PermanentError(f"the token endpoint at {shown} returned more than 64 KiB")
        try:
            value, expires_in = parse_token_response(body)
        except TokenResponseError as exc:
            raise PermanentError(
                f"the token endpoint at {shown} returned a token response earmark cannot use: {exc}"
            ) from None
        fresh_until = (
            None if expires_in is None else obtained_at + expires_in - TOKEN_REUSE_MARGIN_S
        )
        token = AccessToken(value, expires_in, fresh_until)
        if expires_in is None:
            logger.info(
                "smtp: fetched an XOAUTH2 token from %s (no expiry given, used once)", shown
            )
        else:
            logger.info(
                "smtp: fetched an XOAUTH2 token from %s (expires in %d s)", shown, expires_in
            )
            with self._lock:
                self._cached = token
        return token

    def _out_of_time(self, shown: str, *, capped: bool) -> TransientError:
        if capped:
            return TransientError(
                f"the token endpoint at {shown} did not answer within {TOKEN_TIMEOUT_S:g} s"
            )
        return TransientError(
            f"the token request to {shown} did not finish within EARMARK_SMTP_TIMEOUT_S "
            f"({self._timeout_s:g} s)"
        )

    def _check_status(self, status: int, shown: str) -> None:
        account = self._account
        where_url = f"check provider.oauth_token_url in EARMARK_MAIL_CONFIG ({account.mail_file})"
        if status == 200:
            return
        if status in (400, 401, 403):
            raise PermanentError(
                f"the token endpoint at {shown} refused the client credentials (HTTP {status}); "
                f"check {account.where()}: auth.client_id and the secret in "
                "auth.client_secret_file"
            )
        if status in (408, 429) or 500 <= status < 600:
            raise TransientError(f"the token endpoint at {shown} failed: HTTP {status}")
        if 300 <= status < 400:
            raise PermanentError(
                f"the token endpoint at {shown} answered with a redirect (HTTP {status}), "
                f"which earmark does not follow; {where_url}"
            )
        if 200 <= status < 300 or status < 200:
            raise PermanentError(
                f"the token endpoint at {shown} answered HTTP {status}, not 200; {where_url}"
            )
        raise PermanentError(f"the token endpoint at {shown} answered HTTP {status}; {where_url}")


__all__ = [
    "EXPIRES_IN_MAX_S",
    "TOKEN_RESPONSE_MAX_BYTES",
    "TOKEN_REUSE_MARGIN_S",
    "TOKEN_TIMEOUT_S",
    "AccessToken",
    "TokenResponseError",
    "TokenSource",
    "parse_token_response",
    "xoauth2_initial_response",
]
