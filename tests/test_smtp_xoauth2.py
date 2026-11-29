"""The ``smtp`` mailer with ``EARMARK_SMTP_AUTH=xoauth2``: the token stub and the SMTP stub."""

import base64
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from earmark.errors import PermanentError, TransientError
from earmark.fakes import make_fake_backends
from earmark.mail.net import DEFAULT_CONTEXT_FACTORY, ContextFactory
from earmark.mail.oauth import xoauth2_initial_response
from earmark.mail.smtp import LoginReport, SmtpMailer, SmtpOptions
from tests.factories import new_podcast_job
from tests.mail_file_helpers import (
    ADDRESS,
    CLIENT_ID,
    TOKEN_URL,
    setter,
    xoauth2_settings,
)
from tests.mail_helpers import parse_mail
from tests.oauth_stub import TokenReply, TokenStub, token_json, token_stub_factory
from tests.pipeline_env import CANON, make_env
from tests.smtp_stub import SmtpStub, stub_factory, trusted_test_context
from tests.test_smtp import make_mail

make_stub = pytest.fixture(stub_factory)
make_token_stub = pytest.fixture(token_stub_factory)
StubMaker = Callable[..., SmtpStub]
TokenStubMaker = Callable[..., TokenStub]

TOKEN = "tok-1"


def reply(token: str = TOKEN, *, expires_in: object = 28800) -> TokenReply:
    return TokenReply(body=token_json(token, expires_in=expires_in))


def build(
    tmp_path: Path,
    smtp: SmtpStub,
    tokens: TokenStub,
    *,
    security: str = "starttls",
    timeout_s: float = 5.0,
    clock: Callable[[], float] | None = None,
    context: ContextFactory = trusted_test_context,
) -> SmtpMailer:
    def mutate(document: dict[str, object]) -> None:
        setter("provider.smtp_security", "implicit" if security == "tls" else "starttls")(document)
        setter("provider.smtp_port", 465 if security == "tls" else 587)(document)

    settings = xoauth2_settings(tmp_path, mutate=mutate, smtp_timeout_s=timeout_s)
    options = SmtpOptions.from_settings(settings)
    return SmtpMailer(
        options,
        socket_factory=smtp.socket_factory,
        context_factory=context,
        token_socket_factory=tokens.socket_factory,
        clock=clock or time.monotonic,
    )


def smtp_stub(make_stub: StubMaker, security: str = "starttls", **knobs: object) -> SmtpStub:
    knobs.setdefault("auth_mechanisms", "PLAIN XOAUTH2")
    return make_stub(implicit_tls=security == "tls", **knobs)


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_send_fetches_a_token_and_delivers(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker, security: str
) -> None:
    smtp = smtp_stub(make_stub, security)
    tokens = make_token_stub(reply())
    build(tmp_path, smtp, tokens, security=security).send(make_mail())
    assert len(tokens.requests) == 1
    assert smtp.connections == 1
    assert smtp.xoauth2 == [(ADDRESS, TOKEN, True)]
    assert len(smtp.messages) == 1
    assert smtp.mail_from == [ADDRESS]
    assert smtp.auth == []  # no PLAIN or LOGIN
    assert set(smtp.ehlo_names) == {"example.org"}


def test_auth_line_is_the_stated_initial_response(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub)
    build(tmp_path, smtp, make_token_stub(reply())).send(make_mail())
    [raw] = smtp.xoauth2_raw
    expected = b"user=" + ADDRESS.encode() + b"\x01auth=Bearer " + TOKEN.encode() + b"\x01\x01"
    assert base64.b64decode(raw) == expected
    from pydantic import SecretStr

    assert raw == xoauth2_initial_response(ADDRESS, SecretStr(TOKEN)).get_secret_value()


def test_token_is_reused_while_fresh_and_refetched_near_expiry(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    now = [0.0]
    smtp = smtp_stub(make_stub)
    tokens = make_token_stub(reply("tok-1"), reply("tok-2"))
    mailer = build(tmp_path, smtp, tokens, clock=lambda: now[0])
    mailer.send(make_mail())
    now[0] = 28800 - 301
    mailer.send(make_mail())
    assert len(tokens.requests) == 1
    now[0] = 28800 - 299
    mailer.send(make_mail())
    assert len(tokens.requests) == 2
    assert [t for _, t, _ in smtp.xoauth2] == ["tok-1", "tok-1", "tok-2"]


@pytest.mark.parametrize("expires_in", [None, 0, "3600.0", 31_536_001])
def test_token_without_expiry_is_used_once(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker, expires_in: object
) -> None:
    smtp = smtp_stub(make_stub)
    tokens = make_token_stub(reply(expires_in=expires_in))
    mailer = build(tmp_path, smtp, tokens)
    mailer.send(make_mail())
    mailer.send(make_mail())
    assert len(tokens.requests) == 2


def test_refused_token_is_replaced_and_the_send_retried_once(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, accept_tokens=frozenset({"tok-2"}))
    tokens = make_token_stub(reply("tok-1"), reply("tok-2"))
    mailer = build(tmp_path, smtp, tokens)
    mailer.send(make_mail())
    assert smtp.connections == 2
    assert len(tokens.requests) == 2
    assert len(smtp.messages) == 1
    assert smtp.xoauth2_after_challenge == [b""]  # the challenge is answered with an empty line
    mailer.send(make_mail())  # tok-2 comes from the cache: no new token request
    assert len(tokens.requests) == 2
    assert [t for _, t, _ in smtp.xoauth2] == ["tok-1", "tok-2", "tok-2"]


def test_second_refusal_is_permanent_with_the_hint(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, accept_tokens=frozenset())
    tokens = make_token_stub(reply("tok-1"), reply("tok-2"))
    with pytest.raises(PermanentError) as info:
        build(tmp_path, smtp, tokens).send(make_mail())
    message = info.value.message
    assert "reply 535, 5.7.8" in message
    assert f"account earmark in EARMARK_MAIL_CONFIG ({tmp_path / 'mail.json'})" in message
    assert len(tokens.requests) == 2
    assert smtp.connections == 2
    assert "MAIL" not in smtp.verbs
    for secret in ("tok-1", "tok-2", "SECRET-SENTINEL"):
        assert secret not in message


def test_direct_535_without_challenge_is_a_refusal(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, accept_tokens=frozenset({"tok-2"}), xoauth2_direct=True)
    tokens = make_token_stub(reply("tok-1"), reply("tok-2"))
    build(tmp_path, smtp, tokens).send(make_mail())
    assert smtp.xoauth2_after_challenge == []
    assert len(smtp.messages) == 1
    smtp = smtp_stub(make_stub, accept_tokens=frozenset(), xoauth2_direct=True)
    with pytest.raises(PermanentError, match="rejected the XOAUTH2 login"):
        build(tmp_path, smtp, make_token_stub(reply())).send(make_mail())


def test_xoauth2_4xx_is_transient_without_retry(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, xoauth2_reply="454 4.7.0 try later")
    tokens = make_token_stub(reply())
    with pytest.raises(TransientError, match=r"refused the login \(reply 454, 4\.7\.0\)"):
        build(tmp_path, smtp, tokens).send(make_mail())
    assert len(tokens.requests) == 1
    assert smtp.connections == 1


def test_odd_reply_code_is_permanent(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, xoauth2_reply="250 odd")
    with pytest.raises(PermanentError, match="answered the XOAUTH2 login with reply 250"):
        build(tmp_path, smtp, make_token_stub(reply())).send(make_mail())


def test_cached_token_refused_first_then_new_one_works(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub)
    tokens = make_token_stub(reply("tok-1"), reply("tok-2"))
    mailer = build(tmp_path, smtp, tokens)
    mailer.send(make_mail())
    smtp.accept_tokens = frozenset({"tok-2"})  # the provider has revoked tok-1
    mailer.send(make_mail())
    assert len(tokens.requests) == 2
    assert [t for _, t, _ in smtp.xoauth2] == ["tok-1", "tok-1", "tok-2"]
    assert len(smtp.messages) == 2


def test_retry_uses_the_same_budget(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, accept_tokens=frozenset({"tok-2"}))
    tokens = make_token_stub(
        TokenReply(body=token_json("tok-1"), delay_s=0.6),
        TokenReply(body=token_json("tok-2"), delay_s=0.6),
    )
    started = time.monotonic()
    with pytest.raises(TransientError, match="EARMARK_SMTP_TIMEOUT_S"):
        build(tmp_path, smtp, tokens, timeout_s=1.0).send(make_mail())
    assert time.monotonic() - started < 2.0
    assert smtp.messages == []


def test_check_login_xoauth2_sends_no_mail(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub)
    report = build(tmp_path, smtp, make_token_stub(reply())).check_login()
    assert report == LoginReport(
        tls_version=report.tls_version, xoauth2=True, token_expires_in_s=28800
    )
    assert report.tls_version.startswith("TLS")
    assert not {"MAIL", "RCPT", "DATA"} & set(smtp.verbs)
    assert smtp.verbs[-1] == "QUIT"


# -- a server that cannot do it: nothing is sent --------------------------------------------


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_server_without_xoauth2_fails_before_any_credential(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker, security: str
) -> None:
    smtp = smtp_stub(make_stub, security, auth_mechanisms="PLAIN LOGIN")
    tokens = make_token_stub(reply())
    with pytest.raises(PermanentError) as info:
        build(tmp_path, smtp, tokens, security=security).send(make_mail())
    assert "does not offer AUTH XOAUTH2" in info.value.message
    assert str(tmp_path / "mail.json") in info.value.message
    assert "PLAIN" not in info.value.message
    assert tokens.requests == []
    assert "AUTH" not in smtp.verbs


def test_server_without_auth_fails_before_any_credential(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, auth_mechanisms=None)
    tokens = make_token_stub(reply())
    with pytest.raises(PermanentError) as info:
        build(tmp_path, smtp, tokens).send(make_mail())
    assert "does not offer AUTH over TLS" in info.value.message
    assert (
        "provider.smtp_security and provider.smtp_port in EARMARK_MAIL_CONFIG" in info.value.message
    )
    assert tokens.requests == []


def test_no_starttls_hint_names_the_mail_file(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub, offer_starttls=False)
    tokens = make_token_stub(reply())
    with pytest.raises(PermanentError) as info:
        build(tmp_path, smtp, tokens).send(make_mail())
    assert "does not offer STARTTLS" in info.value.message
    hint = "provider.smtp_security and provider.smtp_port in EARMARK_MAIL_CONFIG"
    assert f"{hint} ({tmp_path / 'mail.json'})" in info.value.message
    assert "EARMARK_SMTP_SECURITY" not in info.value.message
    assert tokens.requests == []


def test_untrusted_smtp_certificate_hint_names_the_mail_file(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub)
    tokens = make_token_stub(reply())
    with pytest.raises(PermanentError) as info:
        build(tmp_path, smtp, tokens, context=DEFAULT_CONTEXT_FACTORY).send(make_mail())
    assert "did not verify" in info.value.message
    assert (
        f"check provider.smtp_host in EARMARK_MAIL_CONFIG ({tmp_path / 'mail.json'})"
        in info.value.message
    )
    assert "EARMARK_SMTP_HOST" not in info.value.message
    assert tokens.requests == []


def test_token_errors_propagate_with_their_retry_intent(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub)
    with pytest.raises(PermanentError, match="refused the client credentials"):
        build(tmp_path, smtp, make_token_stub(TokenReply(status=401))).send(make_mail())
    with pytest.raises(TransientError, match="HTTP 503"):
        build(tmp_path, smtp, make_token_stub(TokenReply(status=503))).send(make_mail())
    assert "MAIL" not in smtp.verbs


# -- through the runner ---------------------------------------------------------------------


def test_delivered_message_carries_the_display_name(
    tmp_path: Path, make_stub: StubMaker, make_token_stub: TokenStubMaker
) -> None:
    smtp = smtp_stub(make_stub)
    files = tmp_path / "files"
    files.mkdir()
    mailer = build(files, smtp, make_token_stub(reply()))
    assert mailer.sender_name == "earmark"
    fakes = make_fake_backends(tmp_path / "data")
    env = make_env(tmp_path, fakes=fakes, backends=replace(fakes.backends(), mailer=mailer))
    env.jobs.enqueue(new_podcast_job(CANON))
    job = env.worker.run_once()
    assert job is not None
    assert (job.status, job.delivery_state) == ("done", "sent")
    [data] = smtp.messages
    assert parse_mail(data).message["From"] == f"earmark <{ADDRESS}>"
    assert smtp.mail_from == [ADDRESS]


def test_options_are_the_accounts(tmp_path: Path) -> None:
    options = SmtpOptions.from_settings(xoauth2_settings(tmp_path))
    assert (options.host, options.port, options.security) == ("smtp.test", 587, "starttls")
    assert (options.sender, options.sender_name, options.auth) == (ADDRESS, "earmark", "xoauth2")
    assert (options.username, options.password) == (None, None)
    assert options.oauth is not None
    assert (options.oauth.client_id, options.oauth.token_url) == (CLIENT_ID, TOKEN_URL)
