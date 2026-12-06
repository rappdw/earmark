"""``earmark token``: add, rotate, revoke and list, on the server's own database."""

import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from earmark.artifacts import ArtifactStore
from earmark.cli import app
from earmark.config import Settings
from earmark.jobs import open_job_store
from earmark.tokens import (
    LABEL_RESERVED,
    LABEL_RULE,
    LABEL_TAKEN,
    NOTHING_TO_REVOKE,
    TokenStore,
    new_token,
    token_sha256,
)
from tests.factories import new_v1_job

runner = CliRunner()
TOKEN_LINE = re.compile(r"earmark_[A-Za-z0-9_-]{43}\n")

pytestmark = pytest.mark.usefixtures("restore_root_logging")


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """A data directory with a migrated database (the cwd is tmp_path, so ./data)."""
    open_job_store(Settings(_env_file=None))
    return tmp_path / "data"


def _tokens() -> TokenStore:
    return TokenStore(open_job_store(Settings(_env_file=None)).database)


def _count(data: Path) -> int:
    with closing(sqlite3.connect(data / "earmark.db")) as conn:
        return int(conn.execute("SELECT count(*) FROM tokens").fetchone()[0])


def test_add_prints_only_the_token(data: Path) -> None:
    result = runner.invoke(app, ["token", "add", "alex"])
    assert result.exit_code == 0, result.stderr
    assert TOKEN_LINE.fullmatch(result.stdout)
    token = result.stdout.strip()
    assert "shown once" in result.stderr
    assert token not in result.stderr
    assert token.encode() not in (data / "earmark.db").read_bytes()
    found = _tokens().lookup(token)
    assert found is not None
    assert found.principal.label == "alex"


def test_add_reserved_label(data: Path) -> None:
    result = runner.invoke(app, ["token", "add", "operator"])
    assert result.exit_code == 2
    assert LABEL_RESERVED in result.stderr
    assert result.stdout == ""
    assert _count(data) == 0


@pytest.mark.parametrize("label", ["Alex", "a b", "a_b", "x" * 33, "é", "a\n"])
def test_add_invalid_labels(data: Path, label: str) -> None:
    result = runner.invoke(app, ["token", "add", label])
    assert result.exit_code == 2
    assert LABEL_RULE in result.stderr
    assert label not in result.stderr
    assert result.stdout == ""
    assert _count(data) == 0


def test_add_empty_label(data: Path) -> None:
    result = runner.invoke(app, ["token", "add", ""])
    assert result.exit_code == 2
    assert LABEL_RULE in result.stderr
    assert _count(data) == 0


def test_add_longest_and_dashed_labels(data: Path) -> None:
    assert runner.invoke(app, ["token", "add", "x" * 32]).exit_code == 0
    assert runner.invoke(app, ["token", "add", "a-1"]).exit_code == 0
    assert _count(data) == 2


def test_add_duplicate(data: Path) -> None:
    assert runner.invoke(app, ["token", "add", "alex"]).exit_code == 0
    again = runner.invoke(app, ["token", "add", "alex"])
    assert again.exit_code == 1
    assert LABEL_TAKEN.format(label="alex") in again.stderr
    assert runner.invoke(app, ["token", "revoke", "alex"]).exit_code == 0
    assert runner.invoke(app, ["token", "add", "alex"]).exit_code == 0


def test_rotate(data: Path) -> None:
    old = runner.invoke(app, ["token", "add", "alex"]).stdout.strip()
    owner = _tokens().lookup(old)
    result = runner.invoke(app, ["token", "rotate", "alex"])
    assert result.exit_code == 0, result.stderr
    assert TOKEN_LINE.fullmatch(result.stdout)
    new = result.stdout.strip()
    assert new != old
    assert _tokens().lookup(old) is None
    found = _tokens().lookup(new)
    assert owner is not None
    assert found is not None
    assert found.principal == owner.principal
    assert "its jobs are kept" in result.stderr
    missing = runner.invoke(app, ["token", "rotate", "nobody"])
    assert missing.exit_code == 1
    assert "no active token labelled 'nobody'" in missing.stderr


def test_revoke_outputs(data: Path) -> None:
    assert runner.invoke(app, ["token", "add", "alex"]).exit_code == 0
    done = runner.invoke(app, ["token", "revoke", "alex"])
    assert done.exit_code == 0, done.stderr
    assert done.stdout == "token for 'alex' revoked; 0 job(s) purged, 0 queued job(s) failed\n"
    nothing = runner.invoke(app, ["token", "revoke", "ghost"])
    assert nothing.exit_code == 1
    assert NOTHING_TO_REVOKE.format(label="ghost") in nothing.stderr
    unknown_keep = runner.invoke(app, ["token", "revoke", "ghost", "--keep-jobs"])
    assert unknown_keep.exit_code == 1
    # Kept first, then a later revoke without --keep-jobs purges and exits 0.
    assert runner.invoke(app, ["token", "add", "sam"]).exit_code == 0
    kept = runner.invoke(app, ["token", "revoke", "sam", "--keep-jobs"])
    assert kept.stdout == "token for 'sam' revoked; its jobs are kept\n"
    later = runner.invoke(app, ["token", "revoke", "sam"])
    assert later.exit_code == 0
    assert later.stdout == "no active token for 'sam'; 0 job(s) purged, 0 queued job(s) failed\n"


def _alex_with_jobs(data: Path) -> tuple[str, str]:
    """Alex's token, and the id of one finished job and one queued one."""
    token = runner.invoke(app, ["token", "add", "alex"]).stdout.strip()
    store = open_job_store(Settings(_env_file=None))
    found = TokenStore(store.database).lookup(token)
    assert found is not None
    owner = found.principal.owner
    done = store.enqueue(replace(new_v1_job("a" * 64), owner=owner)).job
    claim = store.claim_next()
    assert claim is not None
    store.complete(claim)
    queued = store.enqueue(replace(new_v1_job("b" * 64), owner=owner)).job
    return done.id, queued.id


def test_revoke_counts_and_kept_jobs(data: Path) -> None:
    done, queued = _alex_with_jobs(data)
    result = runner.invoke(app, ["token", "revoke", "alex"])
    assert result.stdout == "token for 'alex' revoked; 1 job(s) purged, 1 queued job(s) failed\n"
    store = open_job_store(Settings(_env_file=None))
    assert store.get(done).purged_at is not None  # type: ignore[union-attr]
    assert store.get(queued).status == "failed"  # type: ignore[union-attr]


def test_revoke_reports_delete_errors(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _alex_with_jobs(data)

    def broken(self: ArtifactStore, key: str) -> int:
        raise PermissionError("denied")

    with monkeypatch.context() as patched:
        patched.setattr(ArtifactStore, "remove_decoded", broken)
        result = runner.invoke(app, ["token", "revoke", "alex"])
    assert result.exit_code == 1
    assert "could not delete the files of 1 job(s); run the command again" in result.stderr
    (info,) = _tokens().list()
    assert info.revoked_at is not None
    again = runner.invoke(app, ["token", "revoke", "alex"])  # finishes the purge
    assert again.exit_code == 0, again.stderr


def test_list_shows_no_secret(data: Path) -> None:
    empty = runner.invoke(app, ["token", "list"])
    assert empty.stdout == "no tokens\n"
    alex = runner.invoke(app, ["token", "add", "alex"]).stdout.strip()
    rotated = runner.invoke(app, ["token", "rotate", "alex"]).stdout.strip()
    sam = runner.invoke(app, ["token", "add", "sam"]).stdout.strip()
    runner.invoke(app, ["token", "revoke", "sam"])
    out = runner.invoke(app, ["token", "list"]).stdout
    assert out.splitlines()[0] == "LABEL  STATUS  CREATED  ROTATED  REVOKED"
    assert "alex  active  " in out
    assert "sam  revoked  " in out
    with closing(sqlite3.connect(data / "earmark.db")) as conn:
        owners = [r[0] for r in conn.execute("SELECT owner FROM tokens")]
    for secret in (alex, rotated, sam, *owners):
        assert secret not in out
    for token in (alex, rotated, sam):
        assert token_sha256(token) not in out
    runner.invoke(app, ["token", "add", "kim"])
    runner.invoke(app, ["token", "revoke", "kim", "--keep-jobs"])
    assert "kim  revoked (jobs kept)  " in runner.invoke(app, ["token", "list"]).stdout


COMMANDS = ["add", "rotate", "revoke", "list"]


def _argv(command: str, label: str = "dan", *extra: str) -> list[str]:
    return ["token", command, *([] if command == "list" else [label]), *extra]


def _snapshot(root: Path) -> dict[str, tuple[str, int, int]]:
    out: dict[str, tuple[str, int, int]] = {}
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        kind = "d" if path.is_dir() else "f"
        out[str(path.relative_to(root))] = (kind, 0 if kind == "d" else st.st_size, st.st_mtime_ns)
    return out


def _no_database_lines(path: Path, args: str) -> list[str]:
    return [
        f"earmark token: no earmark database at {path} (EARMARK_DATA_DIR); nothing was created.",
        "  Under docker compose, run it in the worker container: "
        f"docker compose run --rm worker token {args}",
        "  On a native install, run it as the service's user with the service's EARMARK_DATA_DIR.",
    ]


def _layout(tmp_path: Path, layout: str) -> None:
    if layout == "empty":
        (tmp_path / "data").mkdir()
    elif layout == "strays":
        (tmp_path / "data" / "staging").mkdir(parents=True)
        (tmp_path / "data" / "staging" / "x").write_bytes(b"x")
        (tmp_path / "data" / "earmark.db-wal").write_bytes(b"")
        (tmp_path / "data" / "earmark.db-shm").write_bytes(b"")


@pytest.mark.parametrize("layout", ["absent", "empty", "strays"])
@pytest.mark.parametrize("command", COMMANDS)
def test_token_without_database_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, layout: str
) -> None:
    monkeypatch.setenv("EARMARK_API_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("EARMARK_API_TOKEN", "t")
    _layout(tmp_path, layout)
    before = _snapshot(tmp_path)
    result = runner.invoke(app, _argv(command))
    assert result.exit_code == 1
    assert result.stdout == ""
    args = "list" if command == "list" else f"{command} dan"
    expected = _no_database_lines(tmp_path / "data" / "earmark.db", args)
    assert result.stderr.splitlines() == expected
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("argv", "hint"),
    [
        (["add", "dan"], "add dan"),
        (["rotate", "dan"], "rotate dan"),
        (["revoke", "dan"], "revoke dan"),
        (["revoke", "dan", "--keep-jobs"], "revoke dan --keep-jobs"),
        (["list"], "list"),
        (["add", "operator"], "add operator"),
        (["add", "a b"], "add <label>"),
        (["add", "Alex"], "add <label>"),
        (["add", ""], "add <label>"),
        (["add", "--", "-x"], "add <label>"),
    ],
)
def test_token_without_database_hint_repeats_command(
    tmp_path: Path, argv: list[str], hint: str
) -> None:
    result = runner.invoke(app, ["token", *argv])
    assert result.exit_code == 1
    assert result.stderr.splitlines()[1].endswith(f"docker compose run --rm worker token {hint}")
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("command", ["add", "rotate", "revoke"])
def test_token_without_database_hint_never_has_a_token(command: str) -> None:
    token = new_token()
    result = runner.invoke(app, ["token", command, token])
    assert result.exit_code == 1
    assert f"token {command} <label>" in result.stderr
    assert token not in result.stderr + result.stdout
    random_part = token[len("earmark_") :]
    for i in range(len(random_part) - 7):
        assert random_part[i : i + 8] not in result.stderr


def test_token_without_database_names_configured_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EARMARK_DATA_DIR", "elsewhere/d")
    result = runner.invoke(app, ["token", "list"])
    assert result.exit_code == 1
    assert str(tmp_path / "elsewhere/d/earmark.db") in result.stderr
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_token_commands_name_the_database(data: Path, command: str) -> None:
    if command != "add":
        assert runner.invoke(app, ["token", "add", "alex"]).exit_code == 0
    result = runner.invoke(app, _argv(command, "alex"))
    assert result.exit_code == 0, result.stderr
    line = f"database: {(data / 'earmark.db').absolute()}"
    assert result.stderr.splitlines().count(line) == 1
    assert "database:" not in result.stdout
    if command in ("add", "rotate"):
        assert TOKEN_LINE.fullmatch(result.stdout)


def test_token_taken_label_names_the_database(data: Path) -> None:
    assert runner.invoke(app, ["token", "add", "alex"]).exit_code == 0
    result = runner.invoke(app, ["token", "add", "alex"])
    assert result.exit_code == 1
    assert LABEL_TAKEN.format(label="alex") in result.stderr
    assert f"database: {(data / 'earmark.db').absolute()}" in result.stderr


def test_token_invalid_label_has_no_database_line(data: Path) -> None:
    result = runner.invoke(app, ["token", "add", "Alex"])
    assert result.exit_code == 2
    assert "database:" not in result.stderr


def test_add_ignores_api_url_and_makes_no_http_call(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EARMARK_API_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("EARMARK_API_TOKEN", "t")
    sys.modules.pop("earmark.api_client", None)
    result = runner.invoke(app, ["token", "add", "alex"])
    assert result.exit_code == 0, result.stderr
    assert TOKEN_LINE.fullmatch(result.stdout)
    assert "earmark.api_client" not in sys.modules
    assert _count(data) == 1


def test_local_jobs_and_transcript_hide_person_jobs(data: Path) -> None:
    done, _ = _alex_with_jobs(data)
    listing = runner.invoke(app, ["jobs"])
    assert done not in listing.stdout
    one = runner.invoke(app, ["jobs", done])
    assert one.exit_code == 1
    assert "job not found" in one.stderr
    assert runner.invoke(app, ["transcript", done]).exit_code == 1
    store = open_job_store(Settings(_env_file=None))
    mine = store.enqueue(new_v1_job("c" * 64)).job
    assert mine.id in runner.invoke(app, ["jobs"]).stdout
