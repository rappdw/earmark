"""The /v1 tokens of other people: a token store on the job database.

A token is ``earmark_`` and 43 URL-safe characters. Only its SHA-256 is stored. Each token row
has an opaque owner id that jobs carry; ``rotate`` keeps it, and a label added again gets a
new one. Imports the standard library, ``earmark.db`` and ``earmark.models`` only. No method
logs: the CLI and the middleware do, and they log labels, never a token or a hash.
"""

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from earmark.db import Database
from earmark.models import Clock, Principal, utc_now

TOKEN_PREFIX: Final = "earmark_"  # noqa: S105  # a public prefix, not a secret
PERSON_TOKEN_RE: Final = re.compile(r"earmark_[A-Za-z0-9_-]{43}")  # fullmatch only
LABEL_RE: Final = re.compile(r"[a-z0-9-]{1,32}")  # fullmatch only
REVOKED_JOB_ERROR: Final = "the token was revoked"

LABEL_RULE: Final = "a label is 1 to 32 characters of a-z, 0-9 and '-'"
LABEL_RESERVED: Final = "'operator' is reserved for EARMARK_API_TOKEN"
LABEL_TAKEN: Final = "there is already a token labelled '{label}'; rotate or revoke it"
NO_TOKEN: Final = "no active token labelled '{label}'"  # noqa: S105  # a message
NOTHING_TO_REVOKE: Final = "no token labelled '{label}' to revoke, and no jobs of one to purge"


class TokenError(ValueError):
    """``str(exc)`` is one of the texts above; never a token."""


class LabelError(TokenError):
    """The label is invalid or reserved."""


class LabelTakenError(TokenError): ...


class UnknownLabelError(TokenError): ...


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def check_label(label: str) -> str:
    """The label, or LabelError."""
    if label == "operator":
        raise LabelError(LABEL_RESERVED)
    if LABEL_RE.fullmatch(label) is None:
        raise LabelError(LABEL_RULE)
    return label


@dataclass(frozen=True, slots=True)
class TokenInfo:
    """What ``list`` shows: no token, hash or owner id."""

    label: str
    created_at: datetime
    rotated_at: datetime | None
    revoked_at: datetime | None
    keep_jobs: bool


@dataclass(frozen=True, slots=True)
class TokenLookup:
    principal: Principal
    revoked: bool


@dataclass(frozen=True, slots=True)
class RevokeOutcome:
    revoked_now: bool  # an active token was revoked by this call
    purge: tuple[Principal, ...]  # owners whose jobs to purge; () with keep_jobs


def _to_db(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def _opt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


_Principals = list[Principal]  # the ``list`` method below shadows the builtin in the class
_Infos = list[TokenInfo]


class TokenStore:
    def __init__(self, db: Database, *, clock: Clock = utc_now) -> None:
        self._db = db
        self._clock = clock

    def _now(self) -> str:
        return _to_db(self._clock())

    def add(self, label: str) -> str:
        """Issue a token for a new label. LabelError, LabelTakenError."""
        check_label(label)
        token = new_token()
        with self._db.transaction() as conn:
            taken = conn.execute(
                "SELECT 1 FROM tokens WHERE label = ? AND revoked_at IS NULL", (label,)
            ).fetchone()
            if taken is not None:
                raise LabelTakenError(LABEL_TAKEN.format(label=label))
            conn.execute(
                """
                INSERT INTO tokens (owner, label, token_sha256, created_at)
                VALUES (:owner, :label, :hash, :now)
                """,
                {
                    "owner": uuid.uuid4().hex,
                    "label": label,
                    "hash": token_sha256(token),
                    "now": self._now(),
                },
            )
        return token

    def rotate(self, label: str) -> str:
        """Swap the token of an active label; the owner, so the jobs, stay."""
        check_label(label)
        token = new_token()
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                UPDATE tokens SET token_sha256 = :hash, rotated_at = :now
                WHERE label = :label AND revoked_at IS NULL
                RETURNING seq
                """,
                {"hash": token_sha256(token), "now": self._now(), "label": label},
            ).fetchone()
            if row is None:
                raise UnknownLabelError(NO_TOKEN.format(label=label))
        return token

    def revoke(self, label: str, *, keep_jobs: bool) -> RevokeOutcome:
        """Stop the active token of ``label``; unless ``keep_jobs``, also name every owner of
        that label (kept ones included) whose jobs are to be purged."""
        check_label(label)
        with self._db.transaction() as conn:
            revoked = conn.execute(
                """
                UPDATE tokens SET revoked_at = :now, keep_jobs = :keep
                WHERE label = :label AND revoked_at IS NULL
                RETURNING seq
                """,
                {"now": self._now(), "keep": int(keep_jobs), "label": label},
            ).fetchone()
            purge: _Principals = []
            if not keep_jobs:
                rows = conn.execute(
                    """
                    UPDATE tokens SET keep_jobs = 0
                    WHERE label = :label AND revoked_at IS NOT NULL
                    RETURNING owner, label, seq
                    """,
                    {"label": label},
                ).fetchall()
                purge = [
                    Principal(r["label"], r["owner"])
                    for r in sorted(rows, key=lambda r: int(r["seq"]))
                ]
            if revoked is None and (keep_jobs or not purge):
                message = NO_TOKEN if keep_jobs else NOTHING_TO_REVOKE
                raise UnknownLabelError(message.format(label=label))
        return RevokeOutcome(revoked_now=revoked is not None, purge=tuple(purge))

    def list(self) -> _Infos:
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT label, created_at, rotated_at, revoked_at, keep_jobs
                FROM tokens ORDER BY label, seq
                """
            ).fetchall()
        return [
            TokenInfo(
                label=r["label"],
                created_at=datetime.fromisoformat(r["created_at"]),
                rotated_at=_opt(r["rotated_at"]),
                revoked_at=_opt(r["revoked_at"]),
                keep_jobs=bool(r["keep_jobs"]),
            )
            for r in rows
        ]

    def lookup(self, token: str) -> TokenLookup | None:
        """The holder of ``token``, or None for an unknown or malformed one (no database read
        for a malformed one)."""
        if PERSON_TOKEN_RE.fullmatch(token) is None:
            return None
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT owner, label, revoked_at FROM tokens WHERE token_sha256 = ?",
                (token_sha256(token),),
            ).fetchone()
        if row is None:
            return None
        return TokenLookup(Principal(row["label"], row["owner"]), row["revoked_at"] is not None)

    def owners_to_purge(self) -> _Principals:
        """Revoked owners, jobs not kept, that still have a job which is neither purged nor
        running."""
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT owner, label FROM tokens t
                WHERE revoked_at IS NOT NULL AND keep_jobs = 0
                  AND EXISTS (SELECT 1 FROM jobs j WHERE j.owner = t.owner
                              AND j.purged_at IS NULL AND j.status != 'running')
                ORDER BY seq
                """
            ).fetchall()
        return [Principal(r["label"], r["owner"]) for r in rows]
