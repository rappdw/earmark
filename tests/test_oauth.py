"""The token client (``earmark.mail.oauth``) against the token stub: no network, real TLS."""

import base64
import socket
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr

from earmark.errors import PermanentError, TransientError
from earmark.mail import oauth
from earmark.mail.mailfile import MailAccount, load_mail_account
from earmark.mail.net import DEFAULT_CONTEXT_FACTORY
from earmark.mail.oauth import (
    TokenResponseError,
    TokenSource,
    parse_token_response,
    xoauth2_initial_response,
)
from tests.mail_file_helpers import CLIENT_ID, SCOPE, setter, write_mail_files
from tests.oauth_stub import (
    CLIENT_SECRET,
    TokenReply,
    TokenStub,
    error_body,
    token_json,
    token_stub_factory,
)
from tests.smtp_stub import REPLY_SENTINEL, trusted_test_context

make_token_stub = pytest.fixture(token_stub_factory)
StubMaker = Callable[..., TokenStub]
SOURCE = Path(__file__).resolve().parents[1] / "src" / "earmark" / "mail"


def account_in(tmp_path: Path) -> MailAccount:
    mail_path, _ = write_mail_files(tmp_path)
    return load_mail_account(mail_path, "earmark")


def source_for(
    tmp_path: Path,
    stub: TokenStub,
    *,
    timeout_s: float = 5.0,
    clock: Callable[[], float] | None = None,
) -> TokenSource:
    kwargs = {} if clock is None else {"clock": clock}
    return TokenSource(
        account_in(tmp_path),
        timeout_s=timeout_s,
        socket_factory=stub.socket_factory,
        context_factory=trusted_test_context,
        **kwargs,
    )


def fetch(source: TokenSource, budget: float = 5.0) -> oauth.AccessToken:
    return source.fetch(end=time.monotonic() + budget)


def body(name: str = "tok", *, expires_in: object = 28800) -> bytes:
    return token_json(name, expires_in=expires_in)


# -- the pure parser ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (3600, 3600),
        ("3600", 3600),
        ("03600", 3600),
        (1, 1),
        (31_536_000, 31_536_000),
        (0, None),
        (-5, None),
        (31_536_001, None),
        (3600.0, None),
        ("3600.0", None),
        (" 3600", None),
        ("+3600", None),
        ("\uff13\uff16\uff10\uff10", None),
        ("12345678901", None),
        (True, None),
        (None, None),
    ],
    ids=repr,
)
def test_parse_expires_in(value: object, expected: int | None) -> None:
    token, expires = parse_token_response(token_json("abc", expires_in=value))
    assert token.get_secret_value() == "abc"
    assert expires == expected


def test_parse_expires_in_missing() -> None:
    assert parse_token_response(b'{"access_token":"a","token_type":"Bearer"}')[1] is None


@pytest.mark.parametrize("token_type", ["Bearer", "bearer", "BEARER"])
def test_parse_token_type_accepted(token_type: str) -> None:
    parse_token_response(token_json("a", token_type=token_type))


@pytest.mark.parametrize("raw", ['"mac"', '""', "1", "null", None])
def test_parse_token_type_refused(raw: str | None) -> None:
    fields = '"access_token":"a"' + ("" if raw is None else f',"token_type":{raw}')
    with pytest.raises(TokenResponseError, match="token_type is not bearer"):
        parse_token_response(("{" + fields + "}").encode())


@pytest.mark.parametrize(
    ("token", "reason"),
    [
        (None, "no access_token"),
        ("", "no access_token"),
        (123, "no access_token"),
        ("a b", "characters earmark cannot send"),
        ("a\x01b", "characters earmark cannot send"),
        ("a\nb", "characters earmark cannot send"),
        ("é", "characters earmark cannot send"),
    ],
)
def test_parse_access_token(token: object, reason: str) -> None:
    import json

    document: dict[str, object] = {"token_type": "Bearer"}
    if token is not None:
        document["access_token"] = token
    with pytest.raises(TokenResponseError, match=reason):
        parse_token_response(json.dumps(document).encode())


def test_parse_long_token_accepted() -> None:
    long = "Ab0._-" * 400
    assert parse_token_response(token_json(long))[0].get_secret_value() == long


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'"x"', b"[" * 2000 + b"]" * 2000, b"\xff"])
def test_parse_body_shape(raw: bytes) -> None:
    with pytest.raises(TokenResponseError):
        parse_token_response(raw)


def test_parse_ignores_other_fields_and_keeps_no_refresh_token() -> None:
    result = parse_token_response(token_json("a", refresh_token="r-1", scope="x", ext_expires_in=9))
    assert isinstance(result[0], SecretStr)
    assert "r-1" not in repr(result)


def test_initial_response_is_the_stated_framing() -> None:
    raw = xoauth2_initial_response("earmark@example.org", SecretStr("tok-1"))
    assert base64.b64decode(raw.get_secret_value()) == (
        b"user=earmark@example.org\x01auth=Bearer tok-1\x01\x01"
    )
    assert "tok-1" not in repr(raw)


# -- the request -------------------------------------------------------------------------


def test_request_shape(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub(TokenReply(body=body("tok-9")))
    token = fetch(source_for(tmp_path, stub))
    assert token.value.get_secret_value() == "tok-9"
    [request] = stub.requests
    assert (request.method, request.path) == ("POST", "/oauth2/token")
    expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {expected}"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert request.headers["accept"] == "application/json"
    assert request.headers["user-agent"].startswith("earmark/")
    assert request.headers["host"] == "smtp.test"
    assert "cookie" not in request.headers
    assert (
        request.body
        == b"grant_type=client_credentials&scope=https%3A%2F%2Fmail.example.org%2F.default"
    )
    assert SCOPE.replace(":", "%3A").replace("/", "%2F") in request.body.decode()


def test_request_without_scope_is_only_the_grant(
    tmp_path: Path, make_token_stub: StubMaker
) -> None:
    mail_path, _ = write_mail_files(tmp_path, mutate=setter("provider.oauth_scope", None))
    stub = make_token_stub()
    TokenSource(
        load_mail_account(mail_path, "earmark"),
        timeout_s=5.0,
        socket_factory=stub.socket_factory,
        context_factory=trusted_test_context,
    ).fetch(end=time.monotonic() + 5)
    assert stub.requests[0].body == b"grant_type=client_credentials"


def test_fetch_with_chunked_reply(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub(TokenReply(body=body("tok-c"), chunked=True))
    assert fetch(source_for(tmp_path, stub)).value.get_secret_value() == "tok-c"


@pytest.mark.parametrize("status", [201, 204])
def test_status_200_needed(tmp_path: Path, make_token_stub: StubMaker, status: int) -> None:
    stub = make_token_stub(TokenReply(status=status, body=body("tok")))
    with pytest.raises(PermanentError, match="not 200"):
        fetch(source_for(tmp_path, stub))


@pytest.mark.parametrize("status", [400, 401, 403])
def test_400_401_403_are_permanent_and_name_file_and_account(
    tmp_path: Path, make_token_stub: StubMaker, status: int
) -> None:
    stub = make_token_stub(TokenReply(status=status, body=error_body()))
    source = source_for(tmp_path, stub)
    with pytest.raises(PermanentError) as info:
        fetch(source)
    message = info.value.message
    assert "smtp.test" in message
    assert f"HTTP {status}" in message
    assert f"account earmark in EARMARK_MAIL_CONFIG ({tmp_path / 'mail.json'})" in message
    for mark in (CLIENT_SECRET, REPLY_SENTINEL, CLIENT_ID, "/oauth2/token"):
        assert mark not in message


@pytest.mark.parametrize("status", [500, 502, 503, 408, 429])
def test_5xx_408_429_are_transient(tmp_path: Path, make_token_stub: StubMaker, status: int) -> None:
    stub = make_token_stub(TokenReply(status=status, body=error_body()))
    with pytest.raises(TransientError) as info:
        fetch(source_for(tmp_path, stub))
    assert CLIENT_SECRET not in info.value.message


@pytest.mark.parametrize("status", [404, 405])
def test_other_4xx_is_permanent(tmp_path: Path, make_token_stub: StubMaker, status: int) -> None:
    stub = make_token_stub(TokenReply(status=status, body=error_body()))
    with pytest.raises(PermanentError, match=f"HTTP {status}"):
        fetch(source_for(tmp_path, stub))


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_is_not_followed(tmp_path: Path, make_token_stub: StubMaker, status: int) -> None:
    stub = make_token_stub(
        TokenReply(status=status, headers=(("Location", "https://smtp.test/elsewhere"),))
    )
    with pytest.raises(PermanentError, match="redirect"):
        fetch(source_for(tmp_path, stub))
    assert len(stub.requests) == 1
    assert stub.connections == 1


@pytest.mark.parametrize("chunked", [False, True])
def test_size_cap(tmp_path: Path, make_token_stub: StubMaker, chunked: bool) -> None:
    cap = oauth.TOKEN_RESPONSE_MAX_BYTES
    exact = body("tok").ljust(cap)
    assert len(exact) == cap
    stub = make_token_stub(TokenReply(body=exact, chunked=chunked))
    assert fetch(source_for(tmp_path, stub)).value.get_secret_value() == "tok"
    stub = make_token_stub(TokenReply(body=body("tok").ljust(cap + 1), chunked=chunked))
    with pytest.raises(PermanentError, match="more than 64 KiB"):
        fetch(source_for(tmp_path, stub))


def test_unusable_200_body_is_permanent_and_names_no_value(
    tmp_path: Path, make_token_stub: StubMaker
) -> None:
    stub = make_token_stub(TokenReply(body=b'{"access_token":"a b","token_type":"Bearer"}'))
    with pytest.raises(PermanentError, match="cannot use: the access_token has characters"):
        fetch(source_for(tmp_path, stub))


def test_token_endpoint_certificate_is_verified(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub()
    source = TokenSource(
        account_in(tmp_path),
        timeout_s=5.0,
        socket_factory=stub.socket_factory,
        context_factory=DEFAULT_CONTEXT_FACTORY,
    )
    with pytest.raises(PermanentError, match="did not verify") as info:
        fetch(source)
    assert "provider.oauth_token_url" in info.value.message
    assert stub.requests == []


def test_connection_refused_is_transient(tmp_path: Path) -> None:
    def refuse(host: str, port: int, timeout: float) -> socket.socket:
        raise ConnectionRefusedError

    source = TokenSource(
        account_in(tmp_path),
        timeout_s=5.0,
        socket_factory=refuse,
        context_factory=trusted_test_context,
    )
    with pytest.raises(TransientError, match=r"\(ConnectionRefusedError\)"):
        fetch(source)


def test_hang_up_after_the_request_is_transient(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub(TokenReply(hang_up=True))
    with pytest.raises(TransientError, match="RemoteDisconnected"):
        fetch(source_for(tmp_path, stub))


def test_token_timeout_is_transient_and_bounded(
    tmp_path: Path, make_token_stub: StubMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "TOKEN_TIMEOUT_S", 0.5)
    stub = make_token_stub(TokenReply(stall=True))
    started = time.monotonic()
    with pytest.raises(TransientError, match=r"did not answer within 0\.5 s"):
        fetch(source_for(tmp_path, stub), budget=5.0)
    assert time.monotonic() - started < 2.0
    stub = make_token_stub(TokenReply(stall=True))
    with pytest.raises(TransientError, match="EARMARK_SMTP_TIMEOUT_S"):
        fetch(source_for(tmp_path, stub, timeout_s=0.4), budget=0.4)


def test_dripping_token_endpoint_is_cut_off(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub(TokenReply(body=body("tok"), drip_s=0.2))
    started = time.monotonic()
    with pytest.raises(TransientError):
        fetch(source_for(tmp_path, stub, timeout_s=0.6), budget=0.6)
    assert time.monotonic() - started < 2.0


def test_no_time_left_makes_no_request(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub()
    source = source_for(tmp_path, stub)
    with pytest.raises(TransientError, match="EARMARK_SMTP_TIMEOUT_S"):
        source.fetch(end=time.monotonic() - 1)
    assert stub.connections == 0


def test_secret_is_read_at_every_fetch(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub()
    source = source_for(tmp_path, stub)
    fetch(source)
    (tmp_path / "client-secret").write_bytes(b"rotated-secret\n")
    fetch(source)
    first, second = (r.headers["authorization"] for r in stub.requests)
    assert base64.b64decode(first.split()[1]) == f"{CLIENT_ID}:{CLIENT_SECRET}".encode()
    assert base64.b64decode(second.split()[1]) == f"{CLIENT_ID}:rotated-secret".encode()


def test_secret_unreadable_at_fetch_is_permanent(
    tmp_path: Path, make_token_stub: StubMaker
) -> None:
    stub = make_token_stub()
    source = source_for(tmp_path, stub)
    (tmp_path / "client-secret").chmod(0o644)
    with pytest.raises(PermanentError) as info:
        fetch(source)
    assert "client-secret" in info.value.message
    assert "must be 0600 or 0400" in info.value.message
    assert CLIENT_SECRET not in info.value.message
    assert stub.connections == 0


# -- reuse -------------------------------------------------------------------------------


def test_token_is_cached_until_five_minutes_before_expiry(
    tmp_path: Path, make_token_stub: StubMaker
) -> None:
    now = [0.0]
    stub = make_token_stub(
        TokenReply(body=body("tok-1", expires_in=1000)),
        TokenReply(body=body("tok-2", expires_in=1000)),
    )
    source = source_for(tmp_path, stub, clock=lambda: now[0])
    end = time.monotonic() + 60
    assert source.token(end=end).value.get_secret_value() == "tok-1"
    now[0] = 699.0
    assert source.token(end=end).value.get_secret_value() == "tok-1"
    assert len(stub.requests) == 1
    now[0] = 701.0
    assert source.token(end=end).value.get_secret_value() == "tok-2"
    assert len(stub.requests) == 2


@pytest.mark.parametrize("expires_in", [None, 0, "3600.0", 31_536_001, 300, 60])
def test_token_without_a_usable_expiry_is_not_reused(
    tmp_path: Path, make_token_stub: StubMaker, expires_in: object
) -> None:
    stub = make_token_stub(TokenReply(body=body("tok", expires_in=expires_in)))
    source = source_for(tmp_path, stub)
    end = time.monotonic() + 60
    source.token(end=end)
    source.token(end=end)
    assert len(stub.requests) == 2


def test_discard_drops_only_the_cached_token(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub(TokenReply(body=body("tok-1")), TokenReply(body=body("tok-2")))
    source = source_for(tmp_path, stub)
    end = time.monotonic() + 60
    first = source.token(end=end)
    other = oauth.AccessToken(SecretStr("x"), 10, 5.0)
    source.discard(other)
    assert source.token(end=end) is first
    source.discard(first)
    assert source.token(end=end).value.get_secret_value() == "tok-2"


def test_used_once_token_leaves_the_cache_alone(tmp_path: Path, make_token_stub: StubMaker) -> None:
    stub = make_token_stub(
        TokenReply(body=body("tok-1")), TokenReply(body=body("tok-2", expires_in=None))
    )
    source = source_for(tmp_path, stub)
    end = time.monotonic() + 60
    first = source.token(end=end)
    assert fetch(source).value.get_secret_value() == "tok-2"
    assert source.token(end=end) is first


def test_source_has_no_debug_or_redirect_follow() -> None:
    text = (SOURCE / "oauth.py").read_text()
    for needle in ("set_debuglevel", "set_tunnel", "urllib.request", "httpx2"):
        assert needle not in text, needle
