"""Reads the mail file and the secret file for ``EARMARK_SMTP_AUTH=xoauth2``.

The mail file is the AMAP router's ``mail.json`` format: one provider block and a set of
accounts. earmark reads the account it is told to use and ignores every other key. It never
writes, creates, chmods or renames either file.

A refusal names the file and the key (or the secret file) and the rule it broke, and never
a value read from the files other than the two paths and the account id, which the operator
wrote. The client secret is never in a message.
"""

import errno
import json
import os
import stat
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from pydantic import SecretStr

from earmark.config import ConfigError, SmtpSecurity, check_smtp_host
from earmark.recipients import normalize_address

MAIL_FILE_MAX_BYTES: Final = 1024 * 1024
SECRET_FILE_MAX_BYTES: Final = 8192
FROM_NAME_MAX_CHARS: Final = 64
CLIENT_ID_MAX_CHARS: Final = 1024
SCOPE_MAX_CHARS: Final = 1024
SECURITY: Final[Mapping[str, SmtpSecurity]] = {"starttls": "starttls", "implicit": "tls"}
_BAD_NAME_CATEGORIES: Final = frozenset({"Cc", "Cf", "Co", "Cn", "Zl", "Zp"})
_HOST_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")


@dataclass(frozen=True, slots=True)
class MailAccount:
    mail_file: Path  # as configured (absolute)
    account: str  # the key
    smtp_host: str
    smtp_port: int
    smtp_security: SmtpSecurity  # "starttls" or "tls"
    address: str
    from_name: str | None
    token_url: str  # https URL as written (stripped)
    token_host: str  # lower-cased
    token_port: int  # explicit or 443
    token_target: str  # path or "/", plus "?query" when present
    scope: str | None
    client_id: str
    secret_file: Path

    def where(self) -> str:
        return f"account {self.account} in EARMARK_MAIL_CONFIG ({self.mail_file})"


class _Refusal(Exception):  # noqa: N818  # internal control flow; carries the rule only
    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


def _errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno or 0, type(exc).__name__)


def _read_checked(path: Path, *, limit: int, forbidden_mode: int, mode_rule: str) -> bytes:
    """Open, check the descriptor, and read at most ``limit + 1`` bytes (``_Refusal``)."""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOCTTY | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise _Refusal(f"cannot be read ({_errno_name(exc)})") from None
    try:
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise _Refusal("is not a regular file")
            mode = stat.S_IMODE(info.st_mode)
            if mode & forbidden_mode:
                raise _Refusal(mode_rule.format(mode=f"{mode:04o}"))
            if info.st_size > limit:
                raise _Refusal("TOO_BIG")
            chunks: list[bytes] = []
            total = 0
            while total <= limit:
                chunk = os.read(fd, limit + 1 - total)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
        except OSError as exc:
            raise _Refusal(f"cannot be read ({_errno_name(exc)})") from None
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > limit:
        raise _Refusal("TOO_BIG")
    return data


def _fail(mail_file: Path, key: str | None, rule: str) -> str:
    where = f"EARMARK_MAIL_CONFIG ({mail_file}): "
    return where + (f"{key}: {rule}" if key else rule)


def _is_int(value: object) -> bool:
    return type(value) is int


def _obj(value: object) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _token_url(value: object) -> tuple[str, str, int, str] | str:
    """(url, host, port, target) or the rule it broke."""
    shape = "must be an https URL, such as https://login.example.org/token"
    if value is None:
        return "required for auth.method xoauth2"
    if not isinstance(value, str):
        return shape
    url = value.strip()
    if not url.isascii():
        return "must be an ASCII host name; write an internationalised name in its xn-- form"
    if not url or any(not ("!" <= c <= "~") for c in url):
        return shape
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return shape
    if parts.scheme.lower() != "https" or not host:
        return shape
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return "must not contain credentials"
    if parts.fragment or "#" in url:
        return "must not contain a fragment"
    if port == 0 or not set(host) <= _HOST_CHARS:
        return shape
    target = parts.path or "/"
    if "?" in url:
        target += "?" + parts.query
    return url, host, port or 443, target


def load_mail_account(path: Path, account: str) -> MailAccount:
    """Read, validate, return. ``ConfigError`` otherwise (one line per problem found).

    Also reads the secret file once, so a bad one stops the worker at startup; the value is
    dropped.
    """
    try:
        data = _read_checked(
            path,
            limit=MAIL_FILE_MAX_BYTES,
            forbidden_mode=0o022,
            mode_rule="can be written by group or others (mode {mode}); make it 0644 or stricter",
        )
    except _Refusal as refusal:
        rule = "is larger than 1 MiB" if refusal.rule == "TOO_BIG" else refusal.rule
        raise ConfigError([_fail(path, None, rule)]) from None
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ConfigError([_fail(path, None, "is not valid JSON")]) from None
    root = _obj(document)
    if root is None:
        raise ConfigError([_fail(path, None, "is not a JSON object")])

    def structural(key: str | None, rule: str) -> ConfigError:
        return ConfigError([_fail(path, key, rule)])

    if not _is_int(root.get("version")) or root["version"] != 1:
        raise structural("version", "must be the integer 1")
    provider = _obj(root.get("provider"))
    if provider is None:
        raise structural("provider", "must be an object")
    accounts = _obj(root.get("accounts"))
    if accounts is None:
        raise structural("accounts", "must be an object")
    if account not in accounts:
        raise structural("accounts", f"has no account {account}")
    entry = _obj(accounts[account])
    if entry is None:
        raise structural(f"accounts.{account}", "must be an object")

    problems: list[str] = []

    def problem(key: str, rule: str) -> None:
        problems.append(_fail(path, key, rule))

    # provider
    host = provider.get("smtp_host")
    smtp_host = ""
    if not isinstance(host, str):
        problem("provider.smtp_host", "must be a host name such as smtp.example.org")
    else:
        try:
            smtp_host = check_smtp_host(host)
        except ValueError as exc:
            problem("provider.smtp_host", str(exc))
    port_value = provider.get("smtp_port")
    port = 0
    if isinstance(port_value, int) and type(port_value) is int and 1 <= port_value <= 65535:
        port = port_value
    else:
        problem("provider.smtp_port", "must be an integer from 1 to 65535")
    security_name = provider.get("smtp_security")
    security = SECURITY.get(security_name) if isinstance(security_name, str) else None
    if security is None:
        problem("provider.smtp_security", 'must be "starttls" or "implicit"')
    token = _token_url(provider.get("oauth_token_url"))
    token_url = token_host = token_target = ""
    token_port = 443
    if isinstance(token, str):
        problem("provider.oauth_token_url", token)
    else:
        token_url, token_host, token_port, token_target = token
    scope_value = provider.get("oauth_scope")
    scope: str | None = None
    if scope_value is not None:
        if (
            not isinstance(scope_value, str)
            or not 1 <= len(scope_value) <= SCOPE_MAX_CHARS
            or any(not (" " <= c <= "~") or c in '"\\' for c in scope_value)
        ):
            problem(
                "provider.oauth_scope",
                "must be 1 to 1024 printable ASCII characters, without quotes or backslashes",
            )
        else:
            scope = scope_value

    # the account
    base = f"accounts.{account}"
    address_value = entry.get("address")
    address = ""
    try:
        if not isinstance(address_value, str):
            raise ValueError
        address = normalize_address(address_value)
    except ValueError:
        problem(f"{base}.address", "must be one email address")
    from_name = _from_name(entry.get("from_name"), problem, f"{base}.from_name")
    client_id = ""
    secret_file = Path()
    auth = _obj(entry.get("auth"))
    if auth is None:
        problem(f"{base}.auth", "must be an object")
    else:
        if auth.get("method") != "xoauth2":
            problem(
                f"{base}.auth.method",
                "must be xoauth2; earmark reads only xoauth2 accounts from a mail file",
            )
        client_id_value = auth.get("client_id")
        if (
            not isinstance(client_id_value, str)
            or not 1 <= len(client_id_value) <= CLIENT_ID_MAX_CHARS
            or any(not ("!" <= c <= "~") for c in client_id_value)
        ):
            problem(
                f"{base}.auth.client_id",
                "must be 1 to 1024 printable ASCII characters without spaces",
            )
        elif ":" in client_id_value:
            problem(f"{base}.auth.client_id", "must not contain ':'")
        else:
            client_id = client_id_value
        secret_value = auth.get("client_secret_file")
        if not isinstance(secret_value, str) or not secret_value.strip().startswith("/"):
            problem(f"{base}.auth.client_secret_file", "must be an absolute path")
        else:
            secret_file = Path(secret_value.strip())
    if problems:
        # The secret file is read only when everything else is sound, so a refusal is not
        # buried; its own rule is reported once the rest is fixed.
        raise ConfigError(problems)
    result = MailAccount(
        mail_file=path,
        account=account,
        smtp_host=smtp_host,
        smtp_port=port,
        smtp_security=security or "starttls",
        address=address,
        from_name=from_name,
        token_url=token_url,
        token_host=token_host,
        token_port=token_port,
        token_target=token_target,
        scope=scope,
        client_id=client_id,
        secret_file=secret_file,
    )
    read_client_secret(result)
    return result


def _from_name(value: object, problem: Callable[[str, str], None], key: str) -> str | None:
    if value is None:
        return None
    rule = (
        "must be at most 64 characters, without control characters or '=?' "
        "(or leave it out for no display name)"
    )
    if not isinstance(value, str):
        problem(key, rule)
        return None
    name = value.strip()
    if not name:
        return None
    if (
        len(name) > FROM_NAME_MAX_CHARS
        or "=?" in name
        or any(unicodedata.category(c) in _BAD_NAME_CATEGORIES for c in name)
    ):
        problem(key, rule)
        return None
    return name


def read_client_secret(account: MailAccount) -> SecretStr:
    """The client secret. ``ConfigError`` names the file and the rule, never the value."""
    key = f"accounts.{account.account}.auth.client_secret_file ({account.secret_file})"

    def refuse(rule: str) -> ConfigError:
        return ConfigError([_fail(account.mail_file, key, rule)])

    try:
        data = _read_checked(
            account.secret_file,
            limit=SECRET_FILE_MAX_BYTES,
            forbidden_mode=0o077,
            mode_rule="has group or other permissions (mode {mode}); it must be 0600 or 0400",
        )
    except _Refusal as refusal:
        rule = (
            f"is larger than {SECRET_FILE_MAX_BYTES} bytes"
            if refusal.rule == "TOO_BIG"
            else refusal.rule
        )
        raise refuse(rule) from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise refuse("is not UTF-8") from None
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if any(c in text for c in "\r\n\x00"):
        raise refuse(
            "must hold the secret on one line, with no CR, LF or NUL other than one final "
            "line ending"
        )
    if not text:
        raise refuse("is empty")
    return SecretStr(text)
