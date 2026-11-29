"""The mail file and the secret file (``earmark.mail.mailfile``)."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from earmark.config import ConfigError
from earmark.mail.mailfile import MailAccount, load_mail_account, read_client_secret
from tests.mail_file_helpers import (
    ADDRESS,
    CLIENT_ID,
    MISSING,
    SCOPE,
    SECRET,
    TOKEN_URL,
    setter,
    write_mail_files,
)

Mutate = Callable[[dict[str, Any]], None]
MARKS = ("SECRET-SENTINEL-5d1c", CLIENT_ID, "/oauth2/token")


def refused(tmp_path: Path, **kwargs: Any) -> list[str]:
    """The ConfigError lines for a file set; each names the file and none leaks a value."""
    mail_path, _ = write_mail_files(tmp_path, **kwargs)
    with pytest.raises(ConfigError) as info:
        load_mail_account(mail_path, "earmark")
    assert info.value.errors
    for line in info.value.errors:
        assert str(mail_path) in line, line
        for mark in MARKS:
            assert mark not in line.replace(str(mail_path), ""), line
    return info.value.errors


def test_valid_file_with_unknown_keys_loads(tmp_path: Path) -> None:
    mail_path, secret_path = write_mail_files(
        tmp_path, mutate=setter("provider.oauth_token_url", TOKEN_URL + "?tenant=x")
    )
    account = load_mail_account(mail_path, "earmark")
    assert account == MailAccount(
        mail_file=mail_path,
        account="earmark",
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_security="starttls",
        address=ADDRESS,
        from_name="earmark",
        token_url=TOKEN_URL + "?tenant=x",
        token_host="smtp.test",
        token_port=443,
        token_target="/oauth2/token?tenant=x",
        scope=SCOPE,
        client_id=CLIENT_ID,
        secret_file=secret_path,
    )
    assert account.where() == f"account earmark in EARMARK_MAIL_CONFIG ({mail_path})"


def test_implicit_maps_to_tls_and_explicit_token_port(tmp_path: Path) -> None:
    def mutate(document: dict[str, Any]) -> None:
        setter("provider.smtp_security", "implicit")(document)
        setter("provider.smtp_port", 465)(document)
        setter("provider.oauth_token_url", "HTTPS://Smtp.Test:8443")(document)

    mail_path, _ = write_mail_files(tmp_path, mutate=mutate)
    account = load_mail_account(mail_path, "earmark")
    assert (account.smtp_security, account.smtp_port) == ("tls", 465)
    assert (account.token_host, account.token_port, account.token_target) == (
        "smtp.test",
        8443,
        "/",
    )


def test_mail_file_unreadable_kinds(tmp_path: Path) -> None:
    mail_path = tmp_path / "missing.json"
    with pytest.raises(ConfigError) as info:
        load_mail_account(mail_path, "earmark")
    assert info.value.errors == [f"EARMARK_MAIL_CONFIG ({mail_path}): cannot be read (ENOENT)"]
    with pytest.raises(ConfigError) as info:
        load_mail_account(tmp_path, "earmark")
    assert "is not a regular file" in info.value.errors[0]
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(ConfigError) as info:  # must not block
        load_mail_account(fifo, "earmark")
    assert "is not a regular file" in info.value.errors[0]


@pytest.mark.parametrize(
    ("content", "rule"),
    [
        (b"not json", "is not valid JSON"),
        (b"\xef\xbb\xbf{}", "is not valid JSON"),
        (b"\xff", "is not valid JSON"),
        (b"[" * 5000, "is not valid JSON"),
        (b"[]", "is not a JSON object"),
        (b" " * (1024 * 1024 + 1), "is larger than 1 MiB"),
    ],
)
def test_mail_file_content_kinds(tmp_path: Path, content: bytes, rule: str) -> None:
    path = tmp_path / "mail.json"
    path.write_bytes(content)
    path.chmod(0o600)
    with pytest.raises(ConfigError) as info:
        load_mail_account(path, "earmark")
    assert info.value.errors == [f"EARMARK_MAIL_CONFIG ({path}): {rule}"]


@pytest.mark.parametrize(("mode", "shown"), [(0o664, "0664"), (0o646, "0646")])
def test_mail_file_writable_by_others_is_refused(tmp_path: Path, mode: int, shown: str) -> None:
    [line] = refused(tmp_path, mail_mode=mode)
    assert f"can be written by group or others (mode {shown})" in line


def test_mail_file_mode_0644_is_allowed(tmp_path: Path) -> None:
    mail_path, _ = write_mail_files(tmp_path, mail_mode=0o644)
    load_mail_account(mail_path, "earmark")


@pytest.mark.parametrize("value", [MISSING, 2, "1", True, 1.0])
def test_version(tmp_path: Path, value: object) -> None:
    [line] = refused(tmp_path, mutate=setter("version", value))
    assert line.endswith("version: must be the integer 1")


@pytest.mark.parametrize(
    ("path", "value", "key"),
    [
        ("provider.smtp_host", MISSING, "provider.smtp_host"),
        ("provider.smtp_host", "smtp://x", "provider.smtp_host"),
        ("provider.smtp_host", "a b", "provider.smtp_host"),
        ("provider.smtp_host", 5, "provider.smtp_host"),
        ("provider.smtp_port", MISSING, "provider.smtp_port"),
        ("provider.smtp_port", 0, "provider.smtp_port"),
        ("provider.smtp_port", 65536, "provider.smtp_port"),
        ("provider.smtp_port", "587", "provider.smtp_port"),
        ("provider.smtp_port", True, "provider.smtp_port"),
        ("provider.smtp_security", MISSING, "provider.smtp_security"),
        ("provider.smtp_security", "tls", "provider.smtp_security"),
        ("provider.smtp_security", "STARTTLS", "provider.smtp_security"),
        ("provider.oauth_token_url", MISSING, "provider.oauth_token_url"),
        ("provider.oauth_token_url", None, "provider.oauth_token_url"),
        ("provider.oauth_token_url", "http://smtp.test/t", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https:///t", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https://u:p@smtp.test/t", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https://smtp.test/t#frag", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https://smtp.test:0/t", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https://smtp.test:x/t", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https://smtp.tést/t", "provider.oauth_token_url"),
        ("provider.oauth_token_url", "https://smtp.test/a b", "provider.oauth_token_url"),
        ("provider.oauth_token_url", 7, "provider.oauth_token_url"),
        ("provider.oauth_scope", "", "provider.oauth_scope"),
        ("provider.oauth_scope", 'a"b', "provider.oauth_scope"),
        ("provider.oauth_scope", "a\\b", "provider.oauth_scope"),
        ("provider.oauth_scope", "a\tb", "provider.oauth_scope"),
        ("provider.oauth_scope", "a" * 1025, "provider.oauth_scope"),
        ("provider.oauth_scope", 5, "provider.oauth_scope"),
    ],
)
def test_provider_keys(tmp_path: Path, path: str, value: object, key: str) -> None:
    [line] = refused(tmp_path, mutate=setter(path, value))
    assert f": {key}: " in line


def test_non_ascii_token_host_names_the_xn_rule(tmp_path: Path) -> None:
    [line] = refused(tmp_path, mutate=setter("provider.oauth_token_url", "https://smtp.tést/t"))
    assert "xn--" in line


def test_provider_not_an_object(tmp_path: Path) -> None:
    [line] = refused(tmp_path, mutate=setter("provider", []))
    assert line.endswith("provider: must be an object")


@pytest.mark.parametrize("value", [MISSING, None])
def test_scope_null_or_missing_means_no_scope(tmp_path: Path, value: object) -> None:
    mail_path, _ = write_mail_files(tmp_path, mutate=setter("provider.oauth_scope", value))
    assert load_mail_account(mail_path, "earmark").scope is None


@pytest.mark.parametrize(
    ("path", "value", "rule_key"),
    [
        ("accounts", MISSING, "accounts"),
        ("accounts", [], "accounts"),
        ("accounts.earmark", MISSING, "accounts"),
        ("accounts.earmark", 5, "accounts.earmark"),
        ("accounts.earmark.address", MISSING, "accounts.earmark.address"),
        ("accounts.earmark.address", "not an address", "accounts.earmark.address"),
        ("accounts.earmark.from_name", "x" * 65, "accounts.earmark.from_name"),
        ("accounts.earmark.from_name", "a​b", "accounts.earmark.from_name"),
        ("accounts.earmark.from_name", "a\nb", "accounts.earmark.from_name"),
        ("accounts.earmark.from_name", "=?utf-8?q?x?=", "accounts.earmark.from_name"),
        ("accounts.earmark.from_name", 5, "accounts.earmark.from_name"),
        ("accounts.earmark.auth", MISSING, "accounts.earmark.auth"),
        ("accounts.earmark.auth.method", MISSING, "accounts.earmark.auth.method"),
        ("accounts.earmark.auth.method", "password", "accounts.earmark.auth.method"),
        ("accounts.earmark.auth.method", "XOAUTH2", "accounts.earmark.auth.method"),
        ("accounts.earmark.auth.client_id", MISSING, "accounts.earmark.auth.client_id"),
        ("accounts.earmark.auth.client_id", "", "accounts.earmark.auth.client_id"),
        ("accounts.earmark.auth.client_id", "a:b", "accounts.earmark.auth.client_id"),
        ("accounts.earmark.auth.client_id", "a b", "accounts.earmark.auth.client_id"),
        ("accounts.earmark.auth.client_id", "é", "accounts.earmark.auth.client_id"),
        ("accounts.earmark.auth.client_id", "a" * 1025, "accounts.earmark.auth.client_id"),
        (
            "accounts.earmark.auth.client_secret_file",
            MISSING,
            "accounts.earmark.auth.client_secret_file",
        ),
        (
            "accounts.earmark.auth.client_secret_file",
            "relative/secret",
            "accounts.earmark.auth.client_secret_file",
        ),
        ("accounts.earmark.auth.client_secret_file", 7, "accounts.earmark.auth.client_secret_file"),
    ],
)
def test_account_keys(tmp_path: Path, path: str, value: object, rule_key: str) -> None:
    mutate = setter(path, value)
    if path == "accounts.earmark" and value is MISSING:  # the account is simply absent
        [line] = refused(tmp_path, mutate=lambda d: d["accounts"].pop("earmark"))
    else:
        [line] = refused(tmp_path, mutate=mutate)
    assert f": {rule_key}: " in line


def test_absent_account_does_not_list_the_others(tmp_path: Path) -> None:
    [line] = refused(tmp_path, mutate=lambda d: d["accounts"].pop("earmark"))
    assert "has no account earmark" in line
    assert "other" not in line.replace(str(tmp_path), "")


def test_every_key_problem_is_reported(tmp_path: Path) -> None:
    def mutate(document: dict[str, Any]) -> None:
        setter("provider.smtp_port", 0)(document)
        setter("accounts.earmark.address", "x")(document)
        setter("accounts.earmark.auth.client_id", "a:b")(document)

    lines = refused(tmp_path, mutate=mutate)
    assert [line.split(": ")[1] for line in lines] == [
        "provider.smtp_port",
        "accounts.earmark.address",
        "accounts.earmark.auth.client_id",
    ]


@pytest.mark.parametrize("value", [MISSING, None, "", "   "])
def test_from_name_blank_or_null_is_none(tmp_path: Path, value: object) -> None:
    mail_path, _ = write_mail_files(tmp_path, mutate=setter("accounts.earmark.from_name", value))
    assert load_mail_account(mail_path, "earmark").from_name is None


def test_from_name_is_stripped(tmp_path: Path) -> None:
    mail_path, _ = write_mail_files(tmp_path, mutate=setter("accounts.earmark.from_name", " Éa "))
    assert load_mail_account(mail_path, "earmark").from_name == "Éa"


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_secret_file_with_group_or_other_bits_is_refused(tmp_path: Path, mode: int) -> None:
    [line] = refused(tmp_path, secret_mode=mode)
    assert f"mode {mode:04o}" in line
    assert "must be 0600 or 0400" in line
    assert "client_secret_file (" in line


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_secret_file_modes_accepted(tmp_path: Path, mode: int) -> None:
    mail_path, _ = write_mail_files(tmp_path, secret_mode=mode)
    load_mail_account(mail_path, "earmark")


def test_secret_file_missing_and_directory(tmp_path: Path) -> None:
    mail_path, secret_path = write_mail_files(tmp_path)
    secret_path.unlink()
    with pytest.raises(ConfigError) as info:
        load_mail_account(mail_path, "earmark")
    assert "cannot be read (ENOENT)" in info.value.errors[0]
    secret_path.mkdir()
    with pytest.raises(ConfigError) as info:
        load_mail_account(mail_path, "earmark")
    assert "is not a regular file" in info.value.errors[0]


def test_secret_file_symlink_to_a_0600_file_is_accepted(tmp_path: Path) -> None:
    target = tmp_path / "real"
    target.write_bytes(SECRET)
    target.chmod(0o600)

    def mutate(document: dict[str, Any]) -> None:
        link = tmp_path / "link"
        link.symlink_to(target)
        setter("accounts.earmark.auth.client_secret_file", str(link))(document)

    mail_path, _ = write_mail_files(tmp_path, mutate=mutate)
    assert load_mail_account(mail_path, "earmark").secret_file == tmp_path / "link"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"s\n", "s"),
        (b"s\r\n", "s"),
        (b"s", "s"),
        (b" s ", " s "),
        (b" s \n", " s "),
        (b"x" * 8192, "x" * 8192),
    ],
)
def test_secret_content_accepted(tmp_path: Path, content: bytes, expected: str) -> None:
    mail_path, _ = write_mail_files(tmp_path, secret=content)
    account = load_mail_account(mail_path, "earmark")
    assert read_client_secret(account).get_secret_value() == expected


@pytest.mark.parametrize(
    ("content", "rule"),
    [
        (b"", "is empty"),
        (b"\n", "is empty"),
        (b"\r\n", "is empty"),
        (b"s\n\n", "on one line"),
        (b"s\r", "on one line"),
        (b"a\nb", "on one line"),
        (b"a\rb", "on one line"),
        (b"a\x00b", "on one line"),
        (b"x" * 8192 + b"\n", "is larger than 8192 bytes"),
        (b"x" * 8193, "is larger than 8192 bytes"),
        (b"\xff", "is not UTF-8"),
    ],
)
def test_secret_content_refused(tmp_path: Path, content: bytes, rule: str) -> None:
    [line] = refused(tmp_path, secret=content)
    assert rule in line


def test_secret_is_read_again_by_read_client_secret(tmp_path: Path) -> None:
    mail_path, secret_path = write_mail_files(tmp_path)
    account = load_mail_account(mail_path, "earmark")
    secret_path.write_bytes(b"rotated\n")
    assert read_client_secret(account).get_secret_value() == "rotated"


def test_loader_never_writes(tmp_path: Path) -> None:
    mail_path, secret_path = write_mail_files(tmp_path)
    before = {
        path: (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
        for path in (mail_path, secret_path)
    }
    names = sorted(p.name for p in tmp_path.iterdir())
    account = load_mail_account(mail_path, "earmark")
    read_client_secret(account)
    after = {
        path: (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
        for path in (mail_path, secret_path)
    }
    assert after == before
    assert sorted(p.name for p in tmp_path.iterdir()) == names
