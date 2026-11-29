"""Socket plumbing shared by the SMTP mailer and the OAuth token client.

Standard library only. ``Deadline`` bounds a whole exchange by shutting the socket down from
a timer thread; ``raw_socket`` opens a connection (or asks a test's factory for one) and arms
the deadline on it.
"""

import contextlib
import socket
import ssl
import threading
import time
from collections.abc import Callable
from typing import Final

type SocketFactory = Callable[[str, int, float], socket.socket]  # (host, port, timeout)
type ContextFactory = Callable[[], ssl.SSLContext]

DEFAULT_CONTEXT_FACTORY: Final[ContextFactory] = ssl.create_default_context


class Deadline:
    """A whole-exchange deadline, enforced by shutting the socket down from a timer thread.

    Socket timeouts bound each blocking call, not the exchange: a server that drips one byte
    per interval never times out. The timer shuts down a duplicate of the socket's file
    descriptor (``socket.fromfd``), which ends a blocked read at once. It never touches the
    ``SSLSocket`` object itself, which is not safe to use from two threads.

    ``timeout_s`` is the value messages quote; ``end`` is an absolute ``time.monotonic()``
    deadline (default: now plus ``timeout_s``).
    """

    def __init__(self, timeout_s: float, *, end: float | None = None) -> None:
        self.timeout_s = timeout_s
        self._end = time.monotonic() + timeout_s if end is None else end
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._fd = -1
        self._family = socket.AF_INET
        self._armed = False
        self.expired = False

    def remaining(self) -> float:
        return self._end - time.monotonic()

    def arm(self, sock: socket.socket) -> None:
        with self._lock:
            self._fd = sock.fileno()
            self._family = sock.family
            self._armed = True
            timer = threading.Timer(max(0.0, self._end - time.monotonic()), self._fire)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _fire(self) -> None:
        with self._lock:
            if not self._armed:
                return
            self.expired = True
            with contextlib.suppress(OSError):
                duplicate = socket.fromfd(self._fd, self._family, socket.SOCK_STREAM)
                try:
                    duplicate.shutdown(socket.SHUT_RDWR)
                finally:
                    duplicate.close()

    def disarm(self) -> None:
        """Call before closing the client, so the descriptor cannot be reused under the timer."""
        with self._lock:
            self._armed = False
            timer = self._timer
        if timer is not None:
            timer.cancel()


def raw_socket(
    factory: SocketFactory | None, deadline: Deadline, host: str, port: int, timeout: float
) -> socket.socket:
    if factory is None:
        sock = socket.create_connection((host, port), timeout)
    else:
        sock = factory(host, port, timeout)
    deadline.arm(sock)
    return sock
