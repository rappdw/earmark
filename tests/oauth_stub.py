"""A hand-written OAuth token endpoint for the tests, run over ``socket.socketpair()``.

No port is ever opened: ``TokenStub.socket_factory`` hands the client one end of a socketpair
and serves one HTTP request on the other, over TLS with the test-only certificate for the
name ``smtp.test`` (``tests/fixtures/tls``). Replies are scripted in order; the last repeats.
"""

import contextlib
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import Final

from tests.smtp_stub import REPLY_SENTINEL, _server_context

TOKEN_URL: Final = "https://smtp.test/oauth2/token"
CLIENT_SECRET: Final = "SECRET-SENTINEL-5d1c"


def token_json(
    token: str,
    *,
    token_type: str = "Bearer",  # noqa: S107  # a protocol word, not a password
    expires_in: object = 28800,
    **extra: object,
) -> bytes:
    document: dict[str, object] = {"access_token": token, "token_type": token_type}
    if expires_in is not None:
        document["expires_in"] = expires_in
    document.update(extra)
    return json.dumps(document).encode()


@dataclass
class TokenReply:
    status: int = 200
    body: bytes = b""
    headers: tuple[tuple[str, str], ...] = (("Content-Type", "application/json"),)
    chunked: bool = False
    stall: bool = False  # never answer (until released)
    drip_s: float | None = None  # send the reply one byte at a time
    hang_up: bool = False  # close after reading the request, with no reply
    delay_s: float = 0.0  # wait before answering


@dataclass
class TokenRequest:
    method: str
    path: str
    headers: dict[str, str]  # lower-cased names
    body: bytes


@dataclass
class TokenStub:
    replies: list[TokenReply] = field(
        default_factory=lambda: [TokenReply(body=token_json("tok-1"))]
    )
    requests: list[TokenRequest] = field(default_factory=list)
    connections: int = 0
    _threads: list[threading.Thread] = field(default_factory=list, repr=False)
    _release: threading.Event = field(default_factory=threading.Event, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def socket_factory(self, host: str, port: int, timeout: float) -> socket.socket:
        client, server = socket.socketpair()
        client.settimeout(timeout)
        self.connections += 1
        thread = threading.Thread(target=self._serve, args=(server,), daemon=True)
        self._threads.append(thread)
        thread.start()
        return client

    def join(self, timeout: float = 5.0) -> None:
        self._release.set()
        for thread in self._threads:
            thread.join(timeout)

    def close(self) -> None:
        self.join()

    def _next_reply(self) -> TokenReply:
        with self._lock:
            index = min(len(self.requests) - 1, len(self.replies) - 1)
            return self.replies[max(index, 0)]

    def _serve(self, conn: socket.socket) -> None:
        stub = self
        tls: socket.socket | None = None
        try:
            tls = _server_context().wrap_socket(conn, server_side=True)

            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                    pass

                def finish(self) -> None:
                    with contextlib.suppress(OSError):
                        super().finish()
                    for stream in (self.wfile, self.rfile):  # release the socket's references
                        with contextlib.suppress(OSError):
                            stream.close()

                def do_POST(self) -> None:
                    self.close_connection = True  # one request per connection
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length)
                    with stub._lock:
                        stub.requests.append(
                            TokenRequest(
                                "POST",
                                self.path,
                                {k.lower(): v for k, v in self.headers.items()},
                                body,
                            )
                        )
                    stub._answer(self, stub._next_reply())

            with contextlib.suppress(OSError):  # the client hung up or the deadline hit
                Handler(tls, ("unix", 0), _FakeServer())  # type: ignore[arg-type]
        except OSError:
            pass
        finally:
            for sock in (tls, conn):
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()

    def _answer(self, handler: BaseHTTPRequestHandler, reply: TokenReply) -> None:
        if reply.delay_s:
            self._release.wait(reply.delay_s)
        if reply.stall:
            self._release.wait(30)
            return
        if reply.hang_up:
            with contextlib.suppress(OSError, ValueError):
                handler.connection.unwrap()  # a clean TLS close: the client sees an EOF
            return
        handler.close_connection = True
        head = [f"HTTP/1.1 {reply.status} Reply\r\n"]
        for name, value in reply.headers:
            head.append(f"{name}: {value}\r\n")
        if reply.chunked:
            head.append("Transfer-Encoding: chunked\r\n")
            payload = (
                b"".join(
                    f"{len(piece):x}\r\n".encode() + piece + b"\r\n"
                    for piece in _pieces(reply.body, 4096)
                )
                + b"0\r\n\r\n"
            )
        else:
            head.append(f"Content-Length: {len(reply.body)}\r\n")
            payload = reply.body
        data = ("".join(head) + "Connection: close\r\n\r\n").encode() + payload
        try:
            if reply.drip_s is None:
                handler.wfile.write(data)
                handler.wfile.flush()
            else:
                for byte in data:
                    handler.wfile.write(bytes([byte]))
                    handler.wfile.flush()
                    time.sleep(reply.drip_s)
        except OSError:
            pass


def _pieces(data: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


class _FakeServer:
    """What ``BaseHTTPRequestHandler`` expects of its server: nothing."""


def error_body() -> bytes:
    """A token endpoint's error text, which echoes the secret: it must reach no message."""
    return json.dumps(
        {"error": "invalid_client", "error_description": f"{CLIENT_SECRET} {REPLY_SENTINEL}"}
    ).encode()


def token_stub_factory() -> Iterator[Callable[..., TokenStub]]:
    """The body of the ``make_token_stub`` fixture (``pytest.fixture(token_stub_factory)``)."""
    stubs: list[TokenStub] = []

    def make(*replies: TokenReply) -> TokenStub:
        stub = TokenStub(replies=list(replies)) if replies else TokenStub()
        stubs.append(stub)
        return stub

    yield make
    for stub in stubs:
        stub.close()
