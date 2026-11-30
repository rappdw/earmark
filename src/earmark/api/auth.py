"""Bearer-token authentication as a pure ASGI middleware.

It runs before routing and body parsing, so an unauthenticated request gets 401
whatever its path or body.
"""

import hashlib
import hmac
import logging
import sqlite3
from typing import Final

from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from earmark.config import Settings
from earmark.models import OPERATOR_LABEL as OPERATOR_LABEL
from earmark.models import OPERATOR_PRINCIPAL, Principal
from earmark.tokens import TokenStore

logger = logging.getLogger(__name__)

PUBLIC_PATHS: Final = frozenset({"/healthz"})
WWW_AUTHENTICATE: Final = 'Bearer realm="earmark"'
UNAUTHORIZED_DETAIL: Final = "missing or invalid API token"
FORBIDDEN_DETAIL: Final = "this token may use only the /v1 API"
STORE_UNAVAILABLE_DETAIL: Final = "the job store is unavailable; try again shortly"
TOKEN_LABEL_STATE: Final = "earmark_token_label"  # noqa: S105  # a request-state key
PRINCIPAL_SCOPE_KEY: Final = "earmark.principal"


def is_v1_path(path: str) -> bool:
    return path == "/v1" or path.startswith("/v1/")


def token_principal(request: Request) -> Principal | None:
    """The principal the middleware set for this request; None when none was set."""
    principal = request.scope.get(PRINCIPAL_SCOPE_KEY)
    return principal if isinstance(principal, Principal) else None


def token_label(request: Request) -> str | None:
    """The label the middleware set for this request's token; None when none was set."""
    label = getattr(request.state, TOKEN_LABEL_STATE, None)
    return label if isinstance(label, str) else None


class ApiTokenError(ValueError):
    """The configured token is unusable. str(exc) names the variable, never the value."""


def require_api_token(settings: Settings) -> SecretStr:
    token = settings.api_token
    if token is None or not token.get_secret_value().strip():
        raise ApiTokenError(
            "EARMARK_API_TOKEN is not set; refusing to serve the API without a token. "
            "Set it in the environment or in .env (for example to the output of: "
            "python -c 'import secrets; print(secrets.token_urlsafe(32))')."
        )
    if any(not "!" <= c <= "~" for c in token.get_secret_value()):
        raise ApiTokenError(
            "EARMARK_API_TOKEN must be printable ASCII without spaces, because it is sent "
            "in an HTTP header."
        )
    return token


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def bearer_credentials(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, rest = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return rest.strip() or None


def token_matches(presented: str, expected_digest: bytes) -> bool:
    return hmac.compare_digest(token_digest(presented), expected_digest)


class BearerAuthMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        token: SecretStr,
        tokens: TokenStore | None = None,
        public_paths: frozenset[str] = PUBLIC_PATHS,
    ) -> None:
        self.app = app
        self._digest = token_digest(token.get_secret_value())
        self._tokens = tokens
        self._public_paths = public_paths

    def _websocket_rejection(self, scope: Scope) -> str | None:
        """Only the operator's token may open a websocket; no database lookup."""
        credentials = bearer_credentials(Headers(scope=scope).get("authorization"))
        if credentials is None:
            return "no bearer token"
        if not token_matches(credentials, self._digest):
            return "wrong token"
        return None

    @staticmethod
    def _client(scope: Scope) -> str:
        client = scope.get("client")
        return str(client[0]) if client else "unknown"

    def _unauthorized(self, scope: Scope, reason: str) -> JSONResponse:
        logger.warning(
            "rejected %s %s from %s: %s",
            scope["method"],
            scope["path"],
            self._client(scope),
            reason,
        )
        return JSONResponse(
            {"detail": UNAUTHORIZED_DETAIL},
            status_code=401,
            headers={"WWW-Authenticate": WWW_AUTHENTICATE},
        )

    async def _authenticate(self, scope: Scope) -> Principal | JSONResponse:
        """The caller's principal, or the response that refuses it."""
        credentials = bearer_credentials(Headers(scope=scope).get("authorization"))
        if credentials is None:
            return self._unauthorized(scope, "no bearer token")
        if token_matches(credentials, self._digest):
            return OPERATOR_PRINCIPAL
        if self._tokens is None:
            return self._unauthorized(scope, "wrong token")
        try:
            found = await run_in_threadpool(self._tokens.lookup, credentials)
        except sqlite3.Error as exc:
            # No traceback: it could hold SQL parameters.
            logger.error("token store error during authentication: %s", type(exc).__name__)
            return JSONResponse(
                {"detail": STORE_UNAVAILABLE_DETAIL},
                status_code=503,
                headers={"Retry-After": "5"},
            )
        if found is None:
            return self._unauthorized(scope, "wrong token")
        if found.revoked:
            return self._unauthorized(scope, f"revoked token ({found.principal.label})")
        return found.principal

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "http":
            if scope["path"] in self._public_paths:
                await self.app(scope, receive, send)
                return
            outcome = await self._authenticate(scope)
            if isinstance(outcome, JSONResponse):
                await outcome(scope, receive, send)
                return
            if outcome.owner != OPERATOR_PRINCIPAL.owner and not is_v1_path(scope["path"]):
                logger.warning(
                    "refused %s %s from %s: token %s may use only /v1",
                    scope["method"],
                    scope["path"],
                    self._client(scope),
                    outcome.label,
                )
                forbidden = JSONResponse({"detail": FORBIDDEN_DETAIL}, status_code=403)
                await forbidden(scope, receive, send)
                return
            # Per request: uvicorn and the test client copy the lifespan state for each one.
            scope.setdefault("state", {})[TOKEN_LABEL_STATE] = outcome.label
            scope[PRINCIPAL_SCOPE_KEY] = outcome
        elif kind == "websocket" and self._websocket_rejection(scope) is not None:
            await WebSocketClose(code=1008)(scope, receive, send)
            return
        await self.app(scope, receive, send)
