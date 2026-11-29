"""A valid mail file and secret file under ``tmp_path`` for the XOAUTH2 tests."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from earmark.config import Settings

SECRET = b"SECRET-SENTINEL-5d1c\n"
CLIENT_ID = "client-0f9a"
TOKEN_URL = "https://smtp.test/oauth2/token"
SCOPE = "https://mail.example.org/.default"
ADDRESS = "earmark@example.org"


def mail_document(secret_path: Path) -> dict[str, Any]:
    return {
        "version": 1,
        "provider": {
            "smtp_host": "smtp.test",
            "smtp_port": 587,
            "smtp_security": "starttls",
            "oauth_token_url": TOKEN_URL,
            "oauth_scope": SCOPE,
            "imap_host": "imap.test",
        },
        "accounts": {
            "earmark": {
                "address": ADDRESS,
                "from_name": "earmark",
                "receive_from": ["someone@example.net"],
                "auth": {
                    "method": "xoauth2",
                    "client_id": CLIENT_ID,
                    "client_secret_file": str(secret_path),
                },
            },
            "other": {
                "address": "other@example.org",
                "auth": {"method": "password", "password_file": "/nonexistent"},
            },
        },
    }


def write_mail_files(
    tmp_path: Path,
    *,
    secret: bytes = SECRET,
    secret_mode: int = 0o600,
    mail_mode: int = 0o600,
    mutate: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[Path, Path]:
    """(mail file, secret file); ``mutate`` edits the document before it is written."""
    secret_path = tmp_path / "client-secret"
    secret_path.write_bytes(secret)
    secret_path.chmod(secret_mode)
    document = mail_document(secret_path)
    if mutate is not None:
        mutate(document)
    mail_path = tmp_path / "mail.json"
    mail_path.write_text(json.dumps(document))
    mail_path.chmod(mail_mode)
    return mail_path, secret_path


def xoauth2_settings(
    tmp_path: Path,
    *,
    mutate: Callable[[dict[str, Any]], None] | None = None,
    secret: bytes = SECRET,
    **overrides: object,
) -> Settings:
    mail_path, _ = write_mail_files(tmp_path, mutate=mutate, secret=secret)
    values: dict[str, object] = {
        "mail_backend": "smtp",
        "smtp_auth": "xoauth2",
        "mail_config": mail_path,
        "mail_account": "earmark",
        **overrides,
    }
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]  # keyword passthrough


MISSING = object()


def setter(path: str, value: object) -> Callable[[dict[str, Any]], None]:
    """Set (or with the ``MISSING`` value delete) a dotted key in the document."""

    def apply(document: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        node: Any = document
        for key in parents:
            node = node[key]
        if value is MISSING:
            node.pop(last, None)
        else:
            node[last] = value

    return apply
