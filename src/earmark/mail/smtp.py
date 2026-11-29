"""The ``smtp`` mail backend, built on the standard library's ``smtplib``.

Import this module only from the factory's builder and from doctor.

earmark drives the SMTP transaction itself (``mail``, ``rcpt``, ``DATA``, the payload, the
final reply) instead of calling ``sendmail``, because ``sendmail`` cannot tell a loss before
the end of the data from a loss while waiting for the final reply, and the two need
different outcomes (docs/steps/25-delivery.md 2.1).

Every client is constructed with its host and port, so ``server_hostname`` is set for TLS,
and with an explicit ``local_hostname``, so no host-name lookup happens. TLS always
verifies the certificate and the host name. Nothing logs or raises the server's reply text,
which echoes addresses: errors made from ``smtplib`` exceptions are raised ``from None``.
"""

import contextlib
import logging
import re
import smtplib
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Self

from pydantic import SecretStr

from earmark.config import ConfigError, Settings, SmtpAuth, SmtpSecurity, env_var
from earmark.errors import EarmarkError, MaybeDelivered, PermanentError, TransientError
from earmark.mail.mailfile import MailAccount, load_mail_account
from earmark.mail.net import (
    DEFAULT_CONTEXT_FACTORY,
    ContextFactory,
    Deadline,
    SocketFactory,
    raw_socket,
)
from earmark.mail.oauth import AccessToken, TokenSource, xoauth2_initial_response
from earmark.pipeline.stages import OutgoingMail

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_CONTEXT_FACTORY",
    "ContextFactory",
    "LoginReport",
    "SmtpMailer",
    "SmtpOptions",
    "SocketFactory",
    "build_smtp_mailer",
    "enhanced_status",
]

_ENHANCED: Final = re.compile(rb" *([245])\.(\d{1,3})\.(\d{1,3})(?![0-9])")
_DOT_LINE: Final = re.compile(rb"(?m)^\.")

_BEFORE_SEND: Final = "before the message was sent"
_DURING_CHECK: Final = "during the login check"


def enhanced_status(reply: bytes) -> str | None:
    """The enhanced status code (``5.1.1``) a reply starts with, or None."""
    found = _ENHANCED.match(reply)
    if found is None:
        return None
    return f"{found.group(1).decode()}.{found.group(2).decode()}.{found.group(3).decode()}"


@dataclass(frozen=True, slots=True)
class SmtpOptions:
    host: str
    port: int
    security: SmtpSecurity
    username: str | None
    password: SecretStr | None
    sender: str
    timeout_s: float
    sender_name: str | None = None
    oauth: MailAccount | None = None

    def __post_init__(self) -> None:
        by_password = self.username is not None and self.password is not None
        neither = self.username is None and self.password is None
        if not ((self.oauth is None and by_password) or (self.oauth is not None and neither)):
            raise ValueError("SmtpOptions needs a username and password, or an OAuth account")

    @property
    def auth(self) -> SmtpAuth:
        return "password" if self.oauth is None else "xoauth2"

    @property
    def local_hostname(self) -> str:
        return self.sender.rpartition("@")[2]

    def host_hint(self) -> str:
        if self.oauth is None:
            return "check EARMARK_SMTP_HOST"
        return f"check provider.smtp_host in EARMARK_MAIL_CONFIG ({self.oauth.mail_file})"

    def security_hint(self) -> str:
        if self.oauth is None:
            return "check EARMARK_SMTP_SECURITY and EARMARK_SMTP_PORT"
        return (
            "check provider.smtp_security and provider.smtp_port in EARMARK_MAIL_CONFIG "
            f"({self.oauth.mail_file})"
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        """``ConfigError`` naming every missing required variable, or the mail file's problems."""
        s = settings
        if s.smtp_auth == "xoauth2":
            if s.mail_config is None or s.mail_account is None:  # Settings forbids this
                raise ConfigError(
                    [
                        f"{env_var(name)}: required when EARMARK_SMTP_AUTH=xoauth2"
                        for name, value in (
                            ("mail_config", s.mail_config),
                            ("mail_account", s.mail_account),
                        )
                        if value is None
                    ]
                )
            account = load_mail_account(s.mail_config, s.mail_account)
            return cls(
                host=account.smtp_host,
                port=account.smtp_port,
                security=account.smtp_security,
                username=None,
                password=None,
                sender=account.address,
                timeout_s=s.smtp_timeout_s,
                sender_name=account.from_name,
                oauth=account,
            )
        missing = [
            env_var(name)
            for name, value in (
                ("smtp_host", s.smtp_host),
                ("smtp_from", s.smtp_from),
                ("smtp_username", s.smtp_username),
                ("smtp_password", s.smtp_password),
            )
            if value is None
        ]
        if missing:
            raise ConfigError(
                [f"{name}: required when EARMARK_MAIL_BACKEND=smtp" for name in missing]
            )
        if (
            s.smtp_host is None
            or s.smtp_from is None
            or s.smtp_username is None
            or s.smtp_password is None
        ):  # unreachable: `missing` was empty
            raise ConfigError(["EARMARK_SMTP_HOST: required when EARMARK_MAIL_BACKEND=smtp"])
        return cls(
            host=s.smtp_host,
            port=s.smtp_port_effective,
            security=s.smtp_security,
            username=s.smtp_username,
            password=s.smtp_password,
            sender=s.smtp_from,
            timeout_s=s.smtp_timeout_s,
        )


@dataclass(frozen=True, slots=True)
class LoginReport:
    tls_version: str  # for example "TLSv1.3"
    xoauth2: bool = False
    token_expires_in_s: int | None = None


class _TokenRefused(Exception):  # noqa: N818  # internal control flow, not an EarmarkError
    """The server answered AUTH XOAUTH2 with a 5xx. Never reaches MAIL, so nothing was sent."""

    def __init__(self, token: AccessToken, code: int, enhanced: str | None) -> None:
        super().__init__("the XOAUTH2 token was refused")
        self.token = token
        self.code = code
        self.enhanced = enhanced


class _Client(smtplib.SMTP):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        local_hostname: str,
        timeout: float,
        factory: SocketFactory | None,
        deadline: Deadline,
    ) -> None:
        self._factory = factory
        self._deadline = deadline
        super().__init__(host, port, local_hostname=local_hostname, timeout=timeout)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return raw_socket(self._factory, self._deadline, host, port, timeout)


class _TlsClient(smtplib.SMTP_SSL):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        local_hostname: str,
        timeout: float,
        context: ssl.SSLContext,
        factory: SocketFactory | None,
        deadline: Deadline,
    ) -> None:
        self._factory = factory
        self._deadline = deadline
        self._server_name = host
        super().__init__(
            host, port, local_hostname=local_hostname, timeout=timeout, context=context
        )

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw = raw_socket(self._factory, self._deadline, host, port, timeout)
        try:
            return self.context.wrap_socket(raw, server_hostname=self._server_name)
        except BaseException:
            raw.close()
            raise


@dataclass
class _Progress:
    phase: str = "the connection"
    payload_sent: bool = False


class SmtpMailer:
    """The ``smtp`` Mailer: one connection per message, closed afterwards."""

    def __init__(
        self,
        options: SmtpOptions,
        *,
        socket_factory: SocketFactory | None = None,
        context_factory: ContextFactory = DEFAULT_CONTEXT_FACTORY,
        token_socket_factory: SocketFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._options = options
        self._socket_factory = socket_factory
        self._context_factory = context_factory
        self._tokens: TokenSource | None = None
        if options.oauth is not None:
            self._tokens = TokenSource(
                options.oauth,
                timeout_s=options.timeout_s,
                socket_factory=token_socket_factory,
                context_factory=context_factory,
                clock=clock,
            )

    @property
    def sender(self) -> str:
        return self._options.sender

    @property
    def sender_name(self) -> str | None:
        return self._options.sender_name

    @property
    def options(self) -> SmtpOptions:
        return self._options

    def close(self) -> None:
        """No-op: there is no pooled connection."""

    # -- public -----------------------------------------------------------------------

    def send(self, mail: OutgoingMail, /) -> None:
        self._attempts(mail, self._options.timeout_s, _BEFORE_SEND)
        logger.info("smtp: message for job %s accepted by %s", mail.job_id, self._options.host)

    def check_login(self, *, timeout_s: float | None = None) -> LoginReport:
        """Connect, TLS, EHLO, AUTH, then QUIT. Sends no MAIL command."""
        budget = self._options.timeout_s if timeout_s is None else timeout_s
        return self._attempts(None, budget, _DURING_CHECK)

    # -- the session ------------------------------------------------------------------

    def _attempts(self, mail: OutgoingMail | None, budget: float, when: str) -> LoginReport:
        """One session, or with XOAUTH2 two when the first token is refused. One time budget."""
        opts = self._options
        end = time.monotonic() + budget
        attempts = 2 if opts.oauth is not None else 1
        for attempt in range(1, attempts + 1):
            deadline = Deadline(budget, end=end)
            if attempt > 1 and deadline.remaining() <= 0:
                raise TransientError(
                    f"the SMTP session with {opts.host} did not finish within "
                    f"EARMARK_SMTP_TIMEOUT_S ({budget:g} s)"
                )
            try:
                return self._session(mail, deadline, when, end=end, fresh_token=attempt > 1)
            except _TokenRefused as refused:
                if self._tokens is not None:
                    self._tokens.discard(refused.token)
                detail = f"reply {refused.code}" + (
                    f", {refused.enhanced}" if refused.enhanced else ""
                )
                if attempt == attempts and opts.oauth is not None:
                    raise PermanentError(
                        f"the SMTP server at {opts.host} rejected the XOAUTH2 login with a "
                        f"new token too ({detail}); check {opts.oauth.where()}: its address, "
                        "auth.client_id, and the mailbox's permission to send by SMTP"
                    ) from None
                logger.info(
                    "smtp: %s refused the XOAUTH2 token (%s); getting a new one and trying "
                    "once more",
                    opts.host,
                    detail,
                )
        raise AssertionError("unreachable")  # pragma: no cover

    def _session(
        self,
        mail: OutgoingMail | None,
        deadline: Deadline,
        when: str,
        *,
        end: float,
        fresh_token: bool,
    ) -> LoginReport:
        progress = _Progress()
        client: smtplib.SMTP | None = None
        token: AccessToken | None = None
        version: str | None = None
        try:
            context = self._context_factory()
            client = self._open(deadline, context)
            token = self._handshake(client, progress, context, end=end, fresh_token=fresh_token)
            if mail is not None:
                self._transaction(client, mail, progress, deadline)
            else:
                sock = client.sock
                version = sock.version() if isinstance(sock, ssl.SSLSocket) else None
                self._quit(client)
        except EarmarkError:
            raise
        except (smtplib.SMTPException, OSError) as exc:
            raise self._classify(exc, progress, deadline, when) from None
        finally:
            deadline.disarm()
            _close(client)
        return LoginReport(
            tls_version=version or "unknown",
            xoauth2=self._options.oauth is not None,
            token_expires_in_s=None if token is None else token.expires_in_s,
        )

    def _open(self, deadline: Deadline, context: ssl.SSLContext) -> smtplib.SMTP:
        """Connect and read the greeting. For ``tls`` the TLS handshake happens here."""
        opts = self._options
        timeout = max(0.001, min(deadline.timeout_s, deadline.remaining()))
        if opts.security == "tls":
            return _TlsClient(
                opts.host,
                opts.port,
                local_hostname=opts.local_hostname,
                timeout=timeout,
                context=context,
                factory=self._socket_factory,
                deadline=deadline,
            )
        return _Client(
            opts.host,
            opts.port,
            local_hostname=opts.local_hostname,
            timeout=timeout,
            factory=self._socket_factory,
            deadline=deadline,
        )

    def _handshake(
        self,
        client: smtplib.SMTP,
        progress: _Progress,
        context: ssl.SSLContext,
        *,
        end: float,
        fresh_token: bool,
    ) -> AccessToken | None:
        """EHLO, STARTTLS when asked, EHLO over TLS, then AUTH (only ever after TLS)."""
        opts = self._options
        if opts.security == "starttls":
            progress.phase = "EHLO"
            code, reply = client.ehlo()
            self._expect(code, reply, (250,), "EHLO")
            if not client.has_extn("starttls"):
                raise PermanentError(
                    f"the SMTP server at {opts.host} does not offer STARTTLS; earmark never "
                    f"sends in plaintext ({opts.security_hint()})"
                )
            progress.phase = "STARTTLS"
            client.starttls(context=context)
        progress.phase = "EHLO"
        code, reply = client.ehlo()
        self._expect(code, reply, (250,), "EHLO")
        progress.phase = "the login"
        if opts.oauth is not None and self._tokens is not None:
            return self._xoauth2_login(
                client, opts.oauth, self._tokens, end=end, fresh_token=fresh_token
            )
        if opts.username is None or opts.password is None:  # unreachable: SmtpOptions checks
            raise PermanentError("no SMTP credentials are configured")
        client.login(opts.username, opts.password.get_secret_value())
        return None

    def _xoauth2_login(
        self,
        client: smtplib.SMTP,
        account: MailAccount,
        tokens: TokenSource,
        *,
        end: float,
        fresh_token: bool,
    ) -> AccessToken:
        """AUTH XOAUTH2, driven by hand so no server text can reach an error. The token is
        requested only after the server is known to offer the mechanism."""
        opts = self._options
        if not client.has_extn("auth"):
            raise PermanentError(
                f"the SMTP server at {opts.host} does not offer AUTH over TLS; "
                f"{opts.security_hint()}"
            )
        if "XOAUTH2" not in client.esmtp_features["auth"].upper().split():
            raise PermanentError(
                f"the SMTP server at {opts.host} does not offer AUTH XOAUTH2; check the "
                f"provider block in EARMARK_MAIL_CONFIG ({account.mail_file})"
            )
        token = tokens.fetch(end=end) if fresh_token else tokens.token(end=end)
        initial = xoauth2_initial_response(opts.sender, token.value)
        code, reply = client.docmd("AUTH", "XOAUTH2 " + initial.get_secret_value())
        if code == 334:  # the error challenge: answer it with one empty line
            code, reply = client.docmd("")
        if code == 235:
            return token
        if 500 <= code < 600:
            raise _TokenRefused(token, code, enhanced_status(reply))
        if 400 <= code < 500:
            raise self._login_error(code, reply)
        raise PermanentError(
            f"the SMTP server at {opts.host} answered the XOAUTH2 login with reply {code}"
        )

    def _transaction(
        self, client: smtplib.SMTP, mail: OutgoingMail, progress: _Progress, deadline: Deadline
    ) -> None:
        progress.phase = "the sender"
        code, reply = client.mail(mail.sender)
        self._expect(code, reply, (250,), "the sender")
        progress.phase = "the recipient"
        code, reply = client.rcpt(mail.recipient)
        self._expect(code, reply, (250, 251), "the recipient")
        progress.phase = "DATA"
        code, reply = client.docmd("DATA")
        self._expect(code, reply, (354,), "DATA")
        progress.phase = "the message"
        payload = _DOT_LINE.sub(b"..", mail.data)
        if not payload.endswith(b"\r\n"):
            payload += b"\r\n"
        client.send(payload + b".\r\n")
        progress.payload_sent = True
        code, reply = client.getreply()
        if 200 <= code < 300:
            self._quit(client)
            return
        if 400 <= code < 600:
            raise self._reply_error("the message", code, reply)
        raise self._maybe_delivered(deadline)

    @staticmethod
    def _quit(client: smtplib.SMTP) -> None:
        with contextlib.suppress(smtplib.SMTPException, OSError):
            client.quit()

    # -- errors -----------------------------------------------------------------------

    def _expect(self, code: int, reply: bytes | str, ok: tuple[int, ...], phase: str) -> None:
        if code not in ok:
            raise self._reply_error(phase, code, reply)

    def _reply_error(self, phase: str, code: int, reply: bytes | str) -> EarmarkError:
        host = self._options.host
        enhanced = enhanced_status(reply if isinstance(reply, bytes) else reply.encode())
        detail = f"reply {code}" + (f", {enhanced}" if enhanced else "")
        message = f"the SMTP server at {host} refused {phase} ({detail})"
        if 500 <= code < 600:
            return PermanentError(message)
        return TransientError(message)

    def _maybe_delivered(self, deadline: Deadline) -> MaybeDelivered:
        host = self._options.host
        if deadline.expired:
            what = (
                f"did not finish within EARMARK_SMTP_TIMEOUT_S ({deadline.timeout_s:g} s) "
                "and did not confirm the message"
            )
        else:
            what = "did not confirm the message"
        return MaybeDelivered(
            f"the SMTP server at {host} {what}; it will be sent again, "
            "so the recipient may get it twice"
        )

    def _classify(
        self,
        exc: smtplib.SMTPException | OSError,
        progress: _Progress,
        deadline: Deadline,
        when: str,
    ) -> EarmarkError:
        host = self._options.host
        logger.debug("smtp session failed in %s: %s", progress.phase, type(exc).__name__)
        if isinstance(exc, ssl.SSLCertVerificationError):
            return PermanentError(
                f"the TLS certificate of {host} did not verify: {exc.verify_message}; "
                f"{self._options.host_hint()}"
            )
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            return self._login_error(exc.smtp_code, exc.smtp_error)
        if isinstance(exc, smtplib.SMTPNotSupportedError):
            return PermanentError(
                f"the SMTP server at {host} does not offer AUTH over TLS; "
                f"{self._options.security_hint()}"
            )
        if (
            progress.phase == "the login"
            and type(exc) is smtplib.SMTPException
            and "authentication method" in str(exc)
        ):
            return PermanentError(
                f"the SMTP server at {host} offers no supported AUTH mechanism "
                "(PLAIN, LOGIN or CRAM-MD5)"
            )
        if isinstance(exc, smtplib.SMTPResponseException):
            return self._reply_error(progress.phase, exc.smtp_code, exc.smtp_error)
        if progress.payload_sent:
            return self._maybe_delivered(deadline)
        if deadline.expired:
            return TransientError(
                f"the SMTP session with {host} did not finish within "
                f"EARMARK_SMTP_TIMEOUT_S ({deadline.timeout_s:g} s)"
            )
        return TransientError(
            f"lost the connection to the SMTP server at {host} {when} ({type(exc).__name__})"
        )

    def _login_error(self, code: int, reply: bytes | str) -> EarmarkError:
        host = self._options.host
        enhanced = enhanced_status(reply if isinstance(reply, bytes) else reply.encode())
        detail = f"reply {code}" + (f", {enhanced}" if enhanced else "")
        if 500 <= code < 600:
            return PermanentError(
                f"the SMTP server at {host} rejected the login ({detail}); "
                "check EARMARK_SMTP_USERNAME and EARMARK_SMTP_PASSWORD"
            )
        return TransientError(f"the SMTP server at {host} refused the login ({detail})")


def _close(client: smtplib.SMTP | None) -> None:
    if client is not None:
        with contextlib.suppress(smtplib.SMTPException, OSError):
            client.close()


def build_smtp_mailer(settings: Settings) -> SmtpMailer:
    """Validate the settings and build the mailer. Makes no connection."""
    options = SmtpOptions.from_settings(settings)
    if options.oauth is None:
        logger.info(
            "mail via smtp to %s:%d (%s), from domain %s",
            options.host,
            options.port,
            options.security,
            options.local_hostname,
        )
    else:
        logger.info(
            "mail via smtp to %s:%d (%s), from domain %s, XOAUTH2 with a token from %s",
            options.host,
            options.port,
            options.security,
            options.local_hostname,
            options.oauth.token_host,
        )
    return SmtpMailer(options)
