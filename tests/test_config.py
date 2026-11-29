import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from earmark import config as cfg
from earmark.config import ConfigError, Settings, env_var, load_settings, redact_url

ROOT = Path(__file__).resolve().parents[1]


def test_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.api_token is None
    assert s.host == "127.0.0.1"
    assert s.port == 8787
    assert s.data_dir == Path("./data")
    assert s.resolver_backend == "apple"
    assert s.fetch_backend == "http"
    assert s.youtube_backend == "ytdlp"
    assert s.asr_backend == "faster_whisper"
    assert s.notify_backend == "ntfy"
    assert (s.asr_model, s.asr_device, s.asr_compute_type) == ("large-v3", "auto", "auto")
    assert s.asr_language is None
    assert s.asr_base_url is None
    assert s.asr_api_key is None
    assert s.asr_max_upload_mb is None
    assert s.keep_audio is False
    assert s.allowed_recipients == ()
    assert s.max_upload_mb == 1024
    assert s.dedupe_window_s == 600
    assert s.ntfy_url is None
    assert s.ntfy_token is None
    assert s.max_audio_mb == 1024
    assert s.max_feed_mb == 20
    assert s.allow_private_fetch is False
    assert s.job_max_attempts == 4
    assert s.job_lease_seconds == 900
    assert s.worker_poll_seconds == 2.0
    assert s.log_level == "INFO"


def test_reads_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_PORT", "9000")
    monkeypatch.setenv("EARMARK_KEEP_AUDIO", "true")
    s = load_settings(env_file=None)
    assert s.port == 9000
    assert s.keep_audio is True


def test_reads_dotenv_in_cwd(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("EARMARK_PORT=9001\n")
    assert load_settings().port == 9001


def test_env_overrides_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("EARMARK_PORT=9001\n")
    monkeypatch.setenv("EARMARK_PORT", "9002")
    assert load_settings().port == 9002


def test_unprefixed_vars_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "1")
    monkeypatch.setenv("HOST", "0.0.0.0")  # noqa: S104  # a test value, never bound
    s = load_settings(env_file=None)
    assert s.port == 8787
    assert s.host == "127.0.0.1"


def test_unknown_earmark_key_ignored(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("EARMARK_PROT=1\n")
    assert load_settings().port == 8787


def test_empty_values_are_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_API_TOKEN", "")
    monkeypatch.setenv("EARMARK_ASR_LANGUAGE", "")
    monkeypatch.setenv("EARMARK_HOST", "")
    s = load_settings(env_file=None)
    assert s.api_token is None
    assert s.asr_language is None
    assert s.host == "127.0.0.1"


def test_secret_fields_are_secretstr() -> None:
    names = {
        n for n in Settings.model_fields if n.endswith(("_token", "_key", "_secret", "_password"))
    }
    for n in names:
        assert Settings.model_fields[n].annotation == SecretStr | None, n
    assert names == {"api_token", "asr_api_key", "llm_api_key", "ntfy_token", "smtp_password"}


_SECRETS = {
    "EARMARK_API_TOKEN": "sentinel-a1",
    "EARMARK_ASR_API_KEY": "sentinel-b2",
    "EARMARK_NTFY_TOKEN": "sentinel-c3",
    "EARMARK_SMTP_PASSWORD": "sentinel d4 with spaces",
}


def test_secrets_hidden_in_repr_and_str(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in _SECRETS.items():
        monkeypatch.setenv(k, v)
    s = load_settings(env_file=None)
    for v in _SECRETS.values():
        assert v not in repr(s)
        assert v not in str(s)
    assert sorted(s.secret_values()) == sorted(_SECRETS.values())


def test_secret_values_lists_only_set_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings(_env_file=None).secret_values() == []
    monkeypatch.setenv("EARMARK_ASR_API_KEY", "only-one")
    assert load_settings(env_file=None).secret_values() == ["only-one"]


@pytest.mark.parametrize(
    ("name", "value", "echo_check"),
    [
        ("EARMARK_PORT", "0", False),
        ("EARMARK_PORT", "70000", False),
        ("EARMARK_JOB_MAX_ATTEMPTS", "0", False),
        ("EARMARK_WORKER_POLL_SECONDS", "0", False),
        ("EARMARK_MAX_AUDIO_MB", "-1", False),
        ("EARMARK_ASR_BACKEND", "whisperx-sentinel", True),
        ("EARMARK_RESOLVER_BACKEND", "none", False),
        ("EARMARK_LOG_LEVEL", "verbose-sentinel", True),
        ("EARMARK_ASR_DEVICE", "gpu-sentinel", True),
        ("EARMARK_ASR_COMPUTE_TYPE", "float8-sentinel", True),
        ("EARMARK_ASR_BATCH_SIZE", "-1", False),
        ("EARMARK_ASR_BATCH_SIZE", "65", False),
        ("EARMARK_ASR_LANGUAGE", "english-sentinel", True),
        ("EARMARK_ASR_MODEL", " ", False),
        ("EARMARK_ASR_BASE_URL", "ftp://sentinel-host/v1", True),
        ("EARMARK_ASR_BASE_URL", "sentinel-nohost", True),
        ("EARMARK_ASR_BASE_URL", "http://user:sentinel-pw@h/v1", True),
        ("EARMARK_ASR_BASE_URL", "http://h/v1?k=sentinel-q", True),
        ("EARMARK_ASR_BASE_URL", "http://h:99999/v1", False),
        ("EARMARK_ASR_API_KEY", "sentinel key", True),
        ("EARMARK_ASR_TIMEOUT_SECONDS", "0", False),
    ],
)
def test_invalid_values_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, echo_check: bool
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    exc = info.value
    assert any(line.startswith(f"{name}:") for line in exc.errors)
    assert "input_value" not in str(exc)
    assert exc.__cause__ is None
    assert exc.__suppress_context__
    if echo_check:
        assert value not in str(exc)
        assert value.lower() not in str(exc).lower()


def test_notify_backend_none_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_NOTIFY_BACKEND", "none")
    assert load_settings(env_file=None).notify_backend == "none"


def test_all_backends_accept_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "RESOLVER_BACKEND",
        "FETCH_BACKEND",
        "YOUTUBE_BACKEND",
        "ASR_BACKEND",
        "NOTIFY_BACKEND",
        "MAIL_BACKEND",
    ):
        monkeypatch.setenv(f"EARMARK_{name}", "fake")
    s = load_settings(env_file=None)
    assert s.resolver_backend == s.fetch_backend == s.asr_backend == s.notify_backend == "fake"
    assert s.mail_backend == s.youtube_backend == "fake"


def test_log_level_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_LOG_LEVEL", "debug")
    assert load_settings(env_file=None).log_level == "DEBUG"


def test_settings_frozen() -> None:
    s = Settings(_env_file=None)
    with pytest.raises(ValidationError):
        Settings.__setattr__(s, "port", 1)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://bob:hunter2@ntfy.example/topic", "https://bob:****@ntfy.example/topic"),
        ("https://bob@ntfy.example/topic", "https://bob@ntfy.example/topic"),
        ("https://ntfy.example/topic", "https://ntfy.example/topic"),
        ("https://bob:pw@ntfy.example:8080/t?x=1", "https://bob:****@ntfy.example:8080/t?x=1"),
        ("not a url [", "not a url ["),
    ],
)
def test_redact_url(url: str, expected: str) -> None:
    assert redact_url(url) == expected


def test_env_example_lists_every_field() -> None:
    found: list[str] = []
    for line in (ROOT / ".env.example").read_text().splitlines():
        m = re.match(r"^#?\s*(EARMARK_[A-Z0-9_]+)=", line)
        if m:
            found.append(m.group(1))
    assert set(found) == {env_var(f) for f in Settings.model_fields}
    assert len(found) == len(set(found))


def test_env_example_values_are_defaults() -> None:
    assert Settings(_env_file=ROOT / ".env.example") == Settings(_env_file=None)


def test_asr_settings_normalised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_ASR_DEVICE", "CUDA")
    monkeypatch.setenv("EARMARK_ASR_COMPUTE_TYPE", " Int8 ")
    monkeypatch.setenv("EARMARK_ASR_MODEL", "  small ")
    monkeypatch.setenv("EARMARK_ASR_LANGUAGE", "auto")
    s = load_settings(env_file=None)
    assert (s.asr_device, s.asr_compute_type, s.asr_model, s.asr_language) == (
        "cuda",
        "int8",
        "small",
        None,
    )
    monkeypatch.setenv("EARMARK_ASR_LANGUAGE", "Haw")
    assert load_settings(env_file=None).asr_language == "haw"


def test_batch_size_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings(_env_file=None).asr_batch_size == 0
    monkeypatch.setenv("EARMARK_ASR_BATCH_SIZE", "")
    assert load_settings(env_file=None).asr_batch_size == 0
    monkeypatch.setenv("EARMARK_ASR_BATCH_SIZE", "8")
    assert load_settings(env_file=None).asr_batch_size == 8
    for bad in ("-1", "65"):
        monkeypatch.setenv("EARMARK_ASR_BATCH_SIZE", bad)
        with pytest.raises(ConfigError, match="EARMARK_ASR_BATCH_SIZE"):
            load_settings(env_file=None)


def test_asr_model_dir_path(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings(env_file=None).asr_model_dir is None
    monkeypatch.setenv("EARMARK_ASR_MODEL_DIR", "/models")
    assert load_settings(env_file=None).asr_model_dir == Path("/models")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://ntfy.sh/topic", "https://ntfy.sh/topic"),
        ("http://ntfy.tail1234.ts.net:8080/earmark", "http://ntfy.tail1234.ts.net:8080/earmark"),
        ("https://host/prefix/topic", "https://host/prefix/topic"),
        ("https://ntfy.sh/topic/", "https://ntfy.sh/topic"),
        ("  https://ntfy.sh/a_b-C9  ", "https://ntfy.sh/a_b-C9"),
    ],
)
def test_ntfy_url_accepted(monkeypatch: pytest.MonkeyPatch, url: str, expected: str) -> None:
    monkeypatch.setenv("EARMARK_NTFY_URL", url)
    s = load_settings(env_file=None)
    assert s.ntfy_url is not None
    assert s.ntfy_url.get_secret_value() == expected


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://ntfy.sh", "must end in the topic name"),
        ("https://ntfy.sh/", "must end in the topic name"),
        ("https://ntfy.sh/sentinel.topic", "must end in the topic name"),
        ("https://ntfy.sh/" + "s" * 65, "must end in the topic name"),
        ("https://bob:sentinel-pw@ntfy.sh/topic", "EARMARK_NTFY_TOKEN"),
        ("https://ntfy.sh/topic?auth=sentinel-q", "query or fragment"),
        ("https://ntfy.sh/topic#sentinel-f", "query or fragment"),
        ("ftp://ntfy.sh/sentinel-topic", "http(s) topic URL"),
        ("sentinel-nohost", "http(s) topic URL"),
    ],
)
def test_ntfy_url_refused(monkeypatch: pytest.MonkeyPatch, url: str, message: str) -> None:
    monkeypatch.setenv("EARMARK_NTFY_URL", url)
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert line.startswith("EARMARK_NTFY_URL: ")
    assert message in line
    assert "sentinel" not in line


def test_ntfy_url_is_secretstr(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings.model_fields["ntfy_url"].annotation == SecretStr | None
    monkeypatch.setenv("EARMARK_NTFY_URL", "https://ntfy.sh/sentinel-topic-5")
    s = load_settings(env_file=None)
    assert "https://ntfy.sh/sentinel-topic-5" in s.secret_values()
    assert "sentinel-topic-5" not in repr(s)
    assert ("EARMARK_NTFY_URL", "**********") in s.redacted_items()


def test_ntfy_token_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_NTFY_TOKEN", "  tk_abc123  ")
    token = load_settings(env_file=None).ntfy_token
    assert token is not None
    assert token.get_secret_value() == "tk_abc123"
    monkeypatch.setenv("EARMARK_NTFY_TOKEN", "sentinel token")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert line.startswith("EARMARK_NTFY_TOKEN: ")
    assert "printable ASCII without spaces" in line
    assert "sentinel" not in line
    monkeypatch.setenv("EARMARK_NTFY_TOKEN", "   ")
    assert load_settings(env_file=None).ntfy_token is None


def test_secret_values_include_bare_ntfy_topic() -> None:
    url = "https://ntfy.sh/sentinel-topic-5"
    s = Settings(_env_file=None, ntfy_url=SecretStr(url))
    assert s.secret_values() == [url, "sentinel-topic-5"]


def test_secret_values_skip_short_ntfy_topic() -> None:
    url = "https://ntfy.example/earmark"
    assert Settings(_env_file=None, ntfy_url=SecretStr(url)).secret_values() == [url]
    eleven = "https://ntfy.example/abcdefghijk"
    assert Settings(_env_file=None, ntfy_url=SecretStr(eleven)).secret_values() == [eleven]


def test_secret_values_topic_with_path_prefix() -> None:
    url = "https://host/ntfy/sentinel-topic-77"
    assert Settings(_env_file=None, ntfy_url=SecretStr(url)).secret_values() == [
        url,
        "sentinel-topic-77",
    ]


def test_settings_fields_are_exactly() -> None:
    assert tuple(Settings.model_fields) == (
        "api_token",
        "api_url",
        "host",
        "port",
        "data_dir",
        "resolver_backend",
        "fetch_backend",
        "youtube_backend",
        "asr_backend",
        "notify_backend",
        "mail_backend",
        "asr_model",
        "asr_device",
        "asr_compute_type",
        "asr_batch_size",
        "asr_language",
        "asr_model_dir",
        "asr_base_url",
        "asr_api_key",
        "asr_max_upload_mb",
        "asr_timeout_seconds",
        "keep_audio",
        "allowed_recipients",
        "max_upload_mb",
        "dedupe_window_s",
        "ntfy_url",
        "ntfy_token",
        "max_audio_mb",
        "max_feed_mb",
        "allow_private_fetch",
        "job_max_attempts",
        "job_lease_seconds",
        "worker_poll_seconds",
        "smtp_auth",
        "mail_config",
        "mail_account",
        "smtp_host",
        "smtp_port",
        "smtp_security",
        "smtp_username",
        "smtp_password",
        "smtp_from",
        "smtp_timeout_s",
        "max_attachment_mb",
        "llm_backend",
        "llm_base_url",
        "llm_model",
        "llm_api_key",
        "llm_context_tokens",
        "llm_max_output_tokens",
        "llm_timeout_seconds",
        "llm_max_transcript_chars",
        "log_level",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("you@example.org", ("you@example.org",)),
        ("a@example.org,b@example.org", ("a@example.org", "b@example.org")),
        (" a@example.org , b@Example.ORG ,", ("a@example.org", "b@example.org")),
        ("a@example.org,a@EXAMPLE.org,b@example.org", ("a@example.org", "b@example.org")),
        ("Alice@example.org,alice@example.org", ("Alice@example.org", "alice@example.org")),
        ("all", ("all",)),
        (" ALL ", ("all",)),
        ("All,", ("all",)),
    ],
)
def test_allowed_recipients_parsing(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: tuple[str, ...]
) -> None:
    monkeypatch.setenv("EARMARK_ALLOWED_RECIPIENTS", raw)
    assert load_settings(env_file=None).allowed_recipients == expected


def test_allowed_recipients_empty_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_ALLOWED_RECIPIENTS", "")
    settings = load_settings(env_file=None)
    assert settings.allowed_recipients == ()
    assert settings.recipient_policy().refuses_all
    assert Settings(_env_file=None, allowed_recipients=(" ", "")).allowed_recipients == ()


def test_allowed_recipients_from_dotenv(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("EARMARK_ALLOWED_RECIPIENTS=a@example.org, b@example.org\n")
    assert load_settings(env_file=env).allowed_recipients == ("a@example.org", "b@example.org")


def test_allowed_recipients_all_cannot_be_combined(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_ALLOWED_RECIPIENTS", "all,a@example.org")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert line.startswith("EARMARK_ALLOWED_RECIPIENTS: ")
    assert "all cannot be combined with addresses" in line


def test_allowed_recipients_bad_entry_named_by_number(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_ALLOWED_RECIPIENTS", "a@example.org,SECRET-NOT-AN-ADDRESS,b@x.org")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert "entry 2 is not an email address" in line
    assert "SECRET" not in str(info.value)
    assert "a@example.org" not in str(info.value)


def test_recipient_policy_from_settings() -> None:
    assert Settings(_env_file=None).recipient_policy().refuses_all
    assert Settings(_env_file=None, allowed_recipients=("all",)).recipient_policy().allow_all
    policy = Settings(_env_file=None, allowed_recipients=("a@example.org",)).recipient_policy()
    assert policy.allows("a@example.org")
    assert not policy.allows("b@example.org")


def test_allowed_recipients_redacted_display_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    def shown(*recipients: str) -> str:
        items = dict(Settings(_env_file=None, allowed_recipients=recipients).redacted_items())
        return items["EARMARK_ALLOWED_RECIPIENTS"]

    assert shown() == ""
    assert shown("all") == "all"
    out = shown("zelda.secret@example.org", "bob@example.org")
    assert out == "b…@example.org, z…@example.org"
    assert "zelda" not in out


@pytest.mark.parametrize("name", ["EARMARK_MAX_UPLOAD_MB", "EARMARK_DEDUPE_WINDOW_S"])
def test_request_limits_validated(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "-1")
    with pytest.raises(ConfigError):
        load_settings(env_file=None)
    monkeypatch.setenv("EARMARK_MAX_UPLOAD_MB", "0")
    monkeypatch.setenv("EARMARK_DEDUPE_WINDOW_S", "0")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    assert [e.split(":")[0] for e in info.value.errors] == ["EARMARK_MAX_UPLOAD_MB"]
    monkeypatch.setenv("EARMARK_MAX_UPLOAD_MB", "5")
    assert load_settings(env_file=None).dedupe_window_s == 0


# -- mail settings (step 25) ---------------------------------------------------------------


def test_mail_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.mail_backend == "smtp"
    assert (s.smtp_host, s.smtp_port, s.smtp_username, s.smtp_password, s.smtp_from) == (
        None,
        None,
        None,
        None,
        None,
    )
    assert s.smtp_security == "starttls"
    assert s.smtp_timeout_s == 60.0
    assert s.max_attachment_mb == 10


def test_smtp_password_allows_spaces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_SMTP_PASSWORD", "  abcd efgh ijkl mnop \t")
    s = load_settings(env_file=None)
    assert s.smtp_password is not None
    assert s.smtp_password.get_secret_value() == "abcd efgh ijkl mnop"
    assert "abcd" not in repr(s)
    assert s.secret_values() == ["abcd efgh ijkl mnop"]
    assert ("EARMARK_SMTP_PASSWORD", "**********") in s.redacted_items()


@pytest.mark.parametrize("bad", ["abc\x01def", "pa\u00e9ss", "tab\tinside", "emoji\U0001f600"])
def test_smtp_password_rejects_control_and_non_ascii(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.setenv("EARMARK_SMTP_PASSWORD", bad)
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert line == (
        "EARMARK_SMTP_PASSWORD: Value error, must be printable ASCII (spaces allowed), "
        "without control characters"
    )
    assert bad not in str(info.value)


def test_smtp_username_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_SMTP_USERNAME", "  me@example.org ")
    assert load_settings(env_file=None).smtp_username == "me@example.org"
    for bad in ("two words", "caf\u00e9"):
        monkeypatch.setenv("EARMARK_SMTP_USERNAME", bad)
        with pytest.raises(ConfigError, match="must be printable ASCII without spaces"):
            load_settings(env_file=None)


def test_smtp_from_is_an_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_SMTP_FROM", " Earmark@Example.ORG ")
    assert load_settings(env_file=None).smtp_from == "Earmark@example.org"
    for bad in ("not an address", "a@b", "Name <a@example.org>", "a@example.org, b@example.org"):
        monkeypatch.setenv("EARMARK_SMTP_FROM", bad)
        with pytest.raises(ConfigError) as info:
            load_settings(env_file=None)
        assert info.value.errors == ["EARMARK_SMTP_FROM: Value error, must be one email address"]


def test_smtp_host_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_SMTP_HOST", " smtp.example.org ")
    assert load_settings(env_file=None).smtp_host == "smtp.example.org"
    for bad in ("smtp://smtp.example.org", "smtp.example.org/x", "me@smtp.example.org", "a b"):
        monkeypatch.setenv("EARMARK_SMTP_HOST", bad)
        with pytest.raises(ConfigError, match=r"must be a host name such as smtp\.example\.org"):
            load_settings(env_file=None)


def test_smtp_timeout_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    from earmark.config import SMTP_TIMEOUT_MAX_S

    monkeypatch.setenv("EARMARK_SMTP_TIMEOUT_S", str(SMTP_TIMEOUT_MAX_S))
    assert load_settings(env_file=None).smtp_timeout_s == SMTP_TIMEOUT_MAX_S
    for bad in (str(SMTP_TIMEOUT_MAX_S + 1), "0", "-5"):
        monkeypatch.setenv("EARMARK_SMTP_TIMEOUT_S", bad)
        with pytest.raises(ConfigError, match="EARMARK_SMTP_TIMEOUT_S"):
            load_settings(env_file=None)


def test_smtp_port_effective() -> None:
    assert Settings(_env_file=None).smtp_port_effective == 587
    assert Settings(_env_file=None, smtp_security="tls").smtp_port_effective == 465
    assert Settings(_env_file=None, smtp_port=2525).smtp_port_effective == 2525
    assert Settings(_env_file=None, smtp_port=2525, smtp_security="tls").smtp_port_effective == 2525


def test_smtp_security_is_lowercased_and_has_no_plaintext(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EARMARK_SMTP_SECURITY", " TLS ")
    assert load_settings(env_file=None).smtp_security == "tls"
    for bad in ("none", "plain", "ssl"):
        monkeypatch.setenv("EARMARK_SMTP_SECURITY", bad)
        with pytest.raises(ConfigError, match="EARMARK_SMTP_SECURITY"):
            load_settings(env_file=None)


def test_max_attachment_mb_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_MAX_ATTACHMENT_MB", "25")
    assert load_settings(env_file=None).max_attachment_mb == 25
    for bad in ("0", "-1"):
        monkeypatch.setenv("EARMARK_MAX_ATTACHMENT_MB", bad)
        with pytest.raises(ConfigError, match="EARMARK_MAX_ATTACHMENT_MB"):
            load_settings(env_file=None)


# -- EARMARK_API_URL (step 34) -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("https://earmark.example.com", "https://earmark.example.com"),
        ("https://earmark.example.com/", "https://earmark.example.com"),
        ("https://earmark.example.com:8443", "https://earmark.example.com:8443"),
        ("http://127.0.0.1:8787", "http://127.0.0.1:8787"),
        ("http://[::1]:8787", "http://[::1]:8787"),
        ("HTTPS://earmark.example.com", "https://earmark.example.com"),
    ],
)
def test_api_url_accepted(given: str, expected: str) -> None:
    assert Settings(_env_file=None, api_url=given).api_url == expected


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ("http://192.168.1.10:8787", cfg.API_URL_PLAIN_HTTP),
        ("http://localhost:8787", cfg.API_URL_PLAIN_HTTP),
        ("http://earmark.example.com", cfg.API_URL_PLAIN_HTTP),
        ("http://0.0.0.0:8787", cfg.API_URL_PLAIN_HTTP),
        ("ftp://earmark.example.com", cfg.API_URL_SHAPE),
        ("earmark.example.com", cfg.API_URL_SHAPE),
        ("https://u:p@earmark.example.com", cfg.API_URL_CREDENTIALS),
        ("https://earmark.example.com/api", cfg.API_URL_PATH),
        ("https://earmark.example.com/?x=1", cfg.API_URL_QUERY),
        ("https://earmark.example.com/#f", cfg.API_URL_QUERY),
        ("https://earmark.example.com:99999", cfg.API_URL_SHAPE),
    ],
)
def test_api_url_refused(monkeypatch: pytest.MonkeyPatch, given: str, message: str) -> None:
    monkeypatch.setenv("EARMARK_API_URL", given)
    with pytest.raises(ConfigError) as caught:
        load_settings(env_file=None)
    assert caught.value.errors == [f"EARMARK_API_URL: Value error, {message}"]
    host = given.split("//")[-1].split("/")[0].split(":")[0].rpartition("@")[2]
    if "." in host:
        assert host not in str(caught.value).replace(message, "")


def test_api_url_empty_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_API_URL", "")
    assert load_settings(env_file=None).api_url is None
    assert Settings(_env_file=None, api_url="  ").api_url is None


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.1.2.3", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("localhost", False),
        ("0.0.0.0", False),  # noqa: S104 - must not count as loopback
        ("192.168.1.10", False),
        ("earmark.example.com", False),
    ],
)
def test_is_loopback_ip(host: str, loopback: bool) -> None:
    assert cfg.is_loopback_ip(host) is loopback


# -- EARMARK_LLM_* (step 37) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "given",
    [
        "http://127.0.0.1:11434",
        "http://127.8.9.10",
        "http://[::1]:8000",
        "http://10.0.0.5",
        "http://172.16.0.1",
        "http://172.31.255.254",
        "http://192.168.1.10:8080",
        "http://[fd00::1]",
        "http://localhost:11434",
        "http://ollama:11434",
        "http://llm",
        "http://host.docker.internal:11434",
        "http://spark.local",
        "http://box.lan",
        "http://gpu.home.arpa",
        "http://app.localhost:8080",
        "https://ollama/",
        "HTTP://Ollama:11434/",
        "http://[::ffff:127.0.0.1]:8000",
    ],
)
def test_llm_base_url_accepted(given: str) -> None:
    stored = Settings(_env_file=None, llm_base_url=given).llm_base_url
    assert stored is not None
    assert not stored.endswith("/")
    assert stored.split("://")[0] in ("http", "https")
    assert stored.split("://", 1)[1].lower() == given.split("://", 1)[1].rstrip("/").lower()


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ("http://8.8.8.8", cfg.LLM_URL_NOT_LOCAL),
        ("http://1.1.1.1:11434", cfg.LLM_URL_NOT_LOCAL),
        ("http://172.32.0.1", cfg.LLM_URL_NOT_LOCAL),
        ("http://172.15.255.255", cfg.LLM_URL_NOT_LOCAL),
        ("http://100.64.0.1", cfg.LLM_URL_NOT_LOCAL),
        ("http://169.254.169.254", cfg.LLM_URL_NOT_LOCAL),
        ("http://[fe80::1]", cfg.LLM_URL_NOT_LOCAL),
        ("http://0.0.0.0:11434", cfg.LLM_URL_NOT_LOCAL),
        ("http://[::ffff:8.8.8.8]", cfg.LLM_URL_NOT_LOCAL),
        ("http://api.example.com", cfg.LLM_URL_NOT_LOCAL),
        ("http://ollama.com", cfg.LLM_URL_NOT_LOCAL),
        ("http://-bad", cfg.LLM_URL_NOT_LOCAL),
        ("http://my.internal.example.org", cfg.LLM_URL_NOT_LOCAL),
        ("https://llm.example.org/v1", cfg.LLM_URL_PATH),
        ("http://127.0.0.1/v1", cfg.LLM_URL_PATH),
        ("http://user:pw@127.0.0.1", cfg.LLM_URL_CREDENTIALS),
        ("http://127.0.0.1?x=1", cfg.LLM_URL_QUERY),
        ("http://127.0.0.1/#frag", cfg.LLM_URL_QUERY),
        ("ftp://127.0.0.1", cfg.LLM_URL_SHAPE),
        ("http://", cfg.LLM_URL_SHAPE),
        ("127.0.0.1:11434", cfg.LLM_URL_SHAPE),
        ("http://127.0.0.1:99999", cfg.LLM_URL_SHAPE),
        ("http://2130706433:1", cfg.LLM_URL_NUMERIC_HOST),
        ("http://0x7f000001", cfg.LLM_URL_NUMERIC_HOST),
        ("http://017700000001", cfg.LLM_URL_NUMERIC_HOST),
        ("http://134744072", cfg.LLM_URL_NUMERIC_HOST),
        ("http://0x08080808:11434", cfg.LLM_URL_NUMERIC_HOST),
        ("http://127.1", cfg.LLM_URL_NUMERIC_HOST),
        ("http://ollama.0x1", cfg.LLM_URL_NUMERIC_HOST),
        ("http://123", cfg.LLM_URL_NUMERIC_HOST),
    ],
)
def test_llm_base_url_refused(monkeypatch: pytest.MonkeyPatch, given: str, message: str) -> None:
    monkeypatch.setenv("EARMARK_LLM_BASE_URL", given)
    with pytest.raises(ConfigError) as caught:
        load_settings(env_file=None)
    assert caught.value.errors == [f"EARMARK_LLM_BASE_URL: Value error, {message}"]
    shown = str(caught.value).replace(message, "")
    for piece in re.findall(r"[A-Za-z0-9.-]{4,}", given.split("//")[-1]):
        assert piece not in shown, piece  # the input never reaches the message


def test_llm_base_url_empty_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_LLM_BASE_URL", "")
    assert load_settings(env_file=None).llm_base_url is None
    assert Settings(_env_file=None, llm_base_url="  ").llm_base_url is None


def test_is_local_ip() -> None:
    import ipaddress

    def local(text: str) -> bool:
        return cfg.is_local_ip(ipaddress.ip_address(text))

    for yes in (
        "127.0.0.1",
        "127.255.255.255",
        "10.255.255.255",
        "172.16.0.0",
        "172.31.255.255",
        "192.168.0.1",
        "::1",
        "fc00::1",
        "fdff:ffff::1",
        "::ffff:10.0.0.1",
        "::ffff:127.0.0.1",
    ):
        assert local(yes), yes
    for no in (
        "0.0.0.0",  # noqa: S104  # an address to refuse, not a bind
        "8.8.8.8",
        "172.15.255.255",
        "172.32.0.0",
        "100.64.0.1",
        "100.127.255.255",
        "169.254.1.1",
        "192.169.0.1",
        "::",
        "fe80::1",
        "ff02::1",
        "2001:db8::1",
        "::ffff:8.8.8.8",
        "::ffff:169.254.169.254",
        "fbff::1",
    ):
        assert not local(no), no


def test_reads_as_number() -> None:
    for yes in ("0", "123", "0x", "0X1f", "a.123", "a.0xff.", "2130706433"):
        assert cfg.reads_as_number(yes), yes
    for no in ("ollama", "llm1", "1password", "0xg", "x0x1", "123.lan", "a.b"):
        assert not cfg.reads_as_number(no), no


def test_is_local_host_name() -> None:
    for yes in (
        "localhost",
        "LOCALHOST",
        "localhost.",
        "a.localhost",
        "ollama",
        "llm-1",
        "a.internal",
        "host.docker.internal",
        "b.a.local",
        "x.lan",
        "x.home.arpa",
    ):
        assert cfg.is_local_host_name(yes), yes
    for no in (
        "",
        "example.com",
        "a.b",
        "internal.com",
        "x.lan.example.org",
        "-a",
        "a-",
        "a_b",
        "a" * 64,
        "127.0.0.1",
        "::1",
        "a..internal",
        ".internal",
        "2130706433",
        "0x7f000001",
        "a.123",
    ):
        assert not cfg.is_local_host_name(no), no


def test_llm_settings_defaults() -> None:
    s = Settings(_env_file=None)
    assert (s.llm_backend, s.llm_base_url, s.llm_model, s.llm_api_key) == ("none", None, None, None)
    assert s.llm_context_tokens is None
    assert (s.llm_max_output_tokens, s.llm_timeout_seconds, s.llm_max_transcript_chars) == (
        8192,
        3600.0,
        400_000,
    )


def test_llm_backend_is_lower_cased_and_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    spaced: dict[str, Any] = {"llm_backend": " Ollama "}
    assert Settings(_env_file=None, **spaced).llm_backend == "ollama"
    monkeypatch.setenv("EARMARK_LLM_PROVIDER", "anthropic")  # step 11's setting turns nothing on
    assert load_settings(env_file=None).llm_backend == "none"
    monkeypatch.setenv("EARMARK_LLM_BACKEND", "openai")
    with pytest.raises(ConfigError) as caught:
        load_settings(env_file=None)
    assert caught.value.errors[0].startswith("EARMARK_LLM_BACKEND: ")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("llm_context_tokens", 8191),
        ("llm_max_output_tokens", 255),
        ("llm_max_output_tokens", 131_073),
        ("llm_timeout_seconds", 0),
        ("llm_max_transcript_chars", 999),
        ("llm_max_transcript_chars", 10_000_001),
    ],
)
def test_llm_numeric_bounds(field: str, value: float) -> None:
    bad: dict[str, Any] = {field: value}
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **bad)
    edge: dict[str, Any] = {
        "llm_context_tokens": 8192,
        "llm_max_output_tokens": 256,
        "llm_timeout_seconds": 0.5,
        "llm_max_transcript_chars": 1000,
    }
    good: dict[str, Any] = {field: edge[field]}
    Settings(_env_file=None, **good)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("gpt-oss:120b", "gpt-oss:120b"),
        ("openai/gpt-oss-120b", "openai/gpt-oss-120b"),
        ("  llama3.3:70b-instruct-q4_K_M ", "llama3.3:70b-instruct-q4_K_M"),
        ("", None),
        ("   ", None),
    ],
)
def test_llm_model_accepted(given: str, expected: str | None) -> None:
    assert Settings(_env_file=None, llm_model=given).llm_model == expected


@pytest.mark.parametrize("given", ["two words", "tab\tname", "new\nline", "x" * 201, "bell\x07"])
def test_llm_model_refused(given: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_model=given)


def test_llm_api_key_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Settings(_env_file=None, llm_api_key=SecretStr("  sentinel-llm-key  "))
    assert s.llm_api_key is not None
    assert s.llm_api_key.get_secret_value() == "sentinel-llm-key"
    assert "sentinel-llm-key" in s.secret_values()
    assert "sentinel-llm-key" not in repr(s)
    assert ("EARMARK_LLM_API_KEY", "**********") in s.redacted_items()
    assert Settings(_env_file=None, llm_api_key=SecretStr("  ")).llm_api_key is None
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_api_key=SecretStr("two words"))


def test_earmark_config_redacts_the_llm_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from earmark.cli import app

    monkeypatch.setenv("EARMARK_LLM_API_KEY", "sentinel-llm-key-9f")
    result = CliRunner().invoke(app, ["config"])
    assert result.exit_code == 0
    assert "sentinel-llm-key-9f" not in result.output
    assert "EARMARK_LLM_API_KEY=**********" in result.output.replace(" ", "")


def test_env_example_has_the_llm_section() -> None:
    text = (ROOT / ".env.example").read_text()
    assert "EARMARK_LLM_BACKEND=none" in text
    assert "EARMARK_LLM_MAX_TRANSCRIPT_CHARS=400000" in text


# -- EARMARK_SMTP_AUTH=xoauth2 (step 38) -----------------------------------------------------

_XOAUTH2_CONFLICT = "must not be set with EARMARK_SMTP_AUTH=xoauth2; "
_FROM_FILE_VALUES = {
    "EARMARK_SMTP_HOST": "smtp.example.org",
    "EARMARK_SMTP_PORT": "587",
    "EARMARK_SMTP_SECURITY": "starttls",
    "EARMARK_SMTP_USERNAME": "mailer",
    "EARMARK_SMTP_PASSWORD": "sentinel-pw",
    "EARMARK_SMTP_FROM": "earmark@example.org",
}


def _xoauth2_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_SMTP_AUTH", "xoauth2")
    monkeypatch.setenv("EARMARK_MAIL_CONFIG", "/etc/earmark/mail.json")
    monkeypatch.setenv("EARMARK_MAIL_ACCOUNT", "earmark")


def test_xoauth2_settings_load(monkeypatch: pytest.MonkeyPatch) -> None:
    _xoauth2_env(monkeypatch)
    s = load_settings(env_file=None)
    assert s.smtp_auth == "xoauth2"
    assert s.mail_config == Path("/etc/earmark/mail.json")
    assert s.mail_account == "earmark"


@pytest.mark.parametrize("name", sorted(_FROM_FILE_VALUES))
@pytest.mark.parametrize("via", ["environment", "dotenv"])
def test_xoauth2_refuses_each_smtp_setting(
    name: str, via: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _xoauth2_env(monkeypatch)
    env_file: Path | None = None
    if via == "environment":
        monkeypatch.setenv(name, _FROM_FILE_VALUES[name])
    else:
        env_file = tmp_path / ".env"
        env_file.write_text(f"{name}={_FROM_FILE_VALUES[name]}\n")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=env_file)
    [line] = info.value.errors
    assert line.startswith(f"{name}: {_XOAUTH2_CONFLICT}")
    assert "sentinel-pw" not in line


def test_xoauth2_reports_every_conflict_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _xoauth2_env(monkeypatch)
    for name, value in _FROM_FILE_VALUES.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    assert [line.split(":")[0] for line in info.value.errors] == list(_FROM_FILE_VALUES)


def test_xoauth2_needs_mail_config_and_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_SMTP_AUTH", "xoauth2")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    assert info.value.errors == [
        "EARMARK_MAIL_CONFIG: required when EARMARK_SMTP_AUTH=xoauth2",
        "EARMARK_MAIL_ACCOUNT: required when EARMARK_SMTP_AUTH=xoauth2",
    ]
    monkeypatch.setenv("EARMARK_MAIL_CONFIG", "/etc/earmark/mail.json")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    assert info.value.errors == ["EARMARK_MAIL_ACCOUNT: required when EARMARK_SMTP_AUTH=xoauth2"]


def test_mail_settings_refused_with_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARMARK_MAIL_CONFIG", "/etc/earmark/mail.json")
    monkeypatch.setenv("EARMARK_MAIL_ACCOUNT", "earmark")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    assert info.value.errors == [
        "EARMARK_MAIL_CONFIG: only used with EARMARK_SMTP_AUTH=xoauth2",
        "EARMARK_MAIL_ACCOUNT: only used with EARMARK_SMTP_AUTH=xoauth2",
    ]


def test_mail_config_must_be_absolute(monkeypatch: pytest.MonkeyPatch) -> None:
    _xoauth2_env(monkeypatch)
    monkeypatch.setenv("EARMARK_MAIL_CONFIG", "mail.json")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert line.startswith("EARMARK_MAIL_CONFIG: ")
    assert "absolute path" in line


@pytest.mark.parametrize("value", ["a b", "é", "x" * 65])
def test_mail_account_pattern(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _xoauth2_env(monkeypatch)
    monkeypatch.setenv("EARMARK_MAIL_ACCOUNT", value)
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    [line] = info.value.errors
    assert line.startswith("EARMARK_MAIL_ACCOUNT: ")
    monkeypatch.setenv("EARMARK_MAIL_ACCOUNT", "x" * 64)
    assert load_settings(env_file=None).mail_account == "x" * 64


def test_smtp_auth_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _xoauth2_env(monkeypatch)
    monkeypatch.setenv("EARMARK_SMTP_AUTH", " XOAUTH2 ")
    assert load_settings(env_file=None).smtp_auth == "xoauth2"
    monkeypatch.setenv("EARMARK_SMTP_AUTH", "oauth")
    with pytest.raises(ConfigError) as info:
        load_settings(env_file=None)
    assert info.value.errors[0].startswith("EARMARK_SMTP_AUTH: ")


def test_empty_smtp_variable_is_not_a_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    _xoauth2_env(monkeypatch)
    monkeypatch.setenv("EARMARK_SMTP_HOST", "")
    assert load_settings(env_file=None).smtp_auth == "xoauth2"


def test_settings_load_reads_no_mail_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from earmark.mail.smtp import build_smtp_mailer

    _xoauth2_env(monkeypatch)
    missing = tmp_path / "absent.json"
    monkeypatch.setenv("EARMARK_MAIL_CONFIG", str(missing))
    settings = load_settings(env_file=None)  # loads: the file is read by the mailer's builder
    with pytest.raises(ConfigError) as info:
        build_smtp_mailer(settings)
    assert str(missing) in info.value.errors[0]
    assert "ENOENT" in info.value.errors[0]


def test_env_example_has_the_xoauth2_settings() -> None:
    text = (ROOT / ".env.example").read_text()
    for name in ("EARMARK_SMTP_AUTH", "EARMARK_MAIL_CONFIG", "EARMARK_MAIL_ACCOUNT"):
        assert f"# {name}=" in text, name
    assert "\n# EARMARK_SMTP_SECURITY=starttls\n" in text
    assert "\nEARMARK_SMTP_SECURITY=" not in text
