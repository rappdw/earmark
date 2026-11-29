# Step 38: Mail sign-in with OAuth (XOAUTH2) from a mail file

Planned 2026-11-29 against the code at `6d0d1c8` (after step 37b). The facts about the token
request, the SMTP exchange, the mail file and the secret file are the brief's Inputs (from the
AMAP router agent, read from its released code); this plan treats them as the spec and does not
reopen option A (a separate mail file of earmark's own).

## Decisions the user should know about

- **The From header gets the account's `from_name` as its display name** when the mail file
  gives one: `From: earmark <earmark@example.org>`. `contract/mail-v1.md` and `mail-v2.md` say
  nothing about the From header, so the contract does not fix it (checked; see 2.6). The
  address, the envelope sender, the EHLO name and the `Message-ID` domain are unchanged, and
  the frozen and generated samples do not change (they are built without a name). Password
  mode gets no display name.
- **One time budget for the whole send.** With `xoauth2`, the token request, the SMTP session
  and the one retry after a refused token all fit inside `EARMARK_SMTP_TIMEOUT_S` (default
  60, at most 90). The token request is also capped at 30 s. This keeps the worker's stop
  grace (pinned by `tests/test_deploy.py`) valid. The cost: a slow token endpoint leaves less
  time for SMTP; the operator can raise the setting to 90.
- **The file checks run when the mailer is built** (worker startup, `earmark doctor`), not
  when any process loads its settings. `earmark serve` never sends mail, so the API
  container needs neither file mounted. Settings load does the checks that need no file
  (the conflicts, the required pair, an absolute path). See Deviation 8.1.
- **The token request uses the standard library's `http.client`**, in a client of its own in
  `mail/oauth.py`, not `fetch.py` and not httpx2. See 2.4 and Deviation 8.2.
- **earmark is stricter than the router in two places:** it refuses a mail file that group
  or others can write (whoever can write it can point the token request and the secret file
  elsewhere), and it refuses an `access_token` with characters outside printable ASCII
  (they would break the XOAUTH2 framing). See 5.2 and 5.3.
- **The client secret is read again at every token request**, not only at startup, so a
  rotated secret needs no restart. Startup still reads it once, to fail fast.
- **With `password`, `EARMARK_MAIL_CONFIG` and `EARMARK_MAIL_ACCOUNT` are refused** (naming
  them), the mirror of the brief's rule for the `EARMARK_SMTP_*` settings under `xoauth2`.
- **`.env.example` comments out `EARMARK_SMTP_SECURITY=starttls`.** It is the default, but
  as a set line it would make every `xoauth2` setup copied from the example refuse to start.
  An existing `.env` with that line must drop it when switching; `docs/deploy.md` 8.8 says
  so.

Nothing in the brief is impossible as written. Two items are met in a different place than
the brief's wording suggests (file checks at mailer build; mounts in a documented
`compose.override.yaml` rather than `compose.yaml`), each explained under Deviations.

## 1. Outcome

`EARMARK_SMTP_AUTH=xoauth2` makes the `smtp` mailer read the server, port, security, sender
address, display name and OAuth client from an account in a mail file (`EARMARK_MAIL_CONFIG`,
`EARMARK_MAIL_ACCOUNT`) in the AMAP router's `mail.json` format, and the client secret from
the secret file that account names. It obtains an access token with one client-credentials
`POST`, keeps it in memory, reuses it until 300 s before it expires, and signs in with
`AUTH XOAUTH2`. A refused token is replaced and the send retried once. Errors keep their retry
intent and never carry a secret, a token, an initial response, a token-endpoint body or SMTP
reply text. Doctor checks both files offline and runs a token fetch plus login check online.
`docs/deploy.md` 8.8, the runbook's phase 5, `.env.example`, the README, `CLAUDE.md` and
`docs/ARCHITECTURE.md` cover it. `EARMARK_SMTP_AUTH=password` (the default) behaves exactly
as before.

## 2. Findings

### 2.1 The current mailer (`src/earmark/mail/smtp.py`, read in full)

- `SmtpMailer.send` opens one connection per message: `_open` (an `smtplib.SMTP` or
  `SMTP_SSL` subclass whose `_get_socket` takes the injected `SocketFactory` and arms
  `_Deadline`), `_handshake` (EHLO, STARTTLS, EHLO, `client.login`), `_transaction` (MAIL,
  RCPT, DATA, payload, final reply). Errors from smtplib are classified in `_classify` and
  raised `from None`; messages carry host, phase, code and enhanced status only.
- `_Deadline(timeout_s)` fixes its end at construction (`monotonic() + timeout_s`) and is
  armed on the raw socket; its timer shuts down a `socket.fromfd` duplicate. It works for any
  stream socket, so it can bound an HTTP request on a socket earmark opens.
- `check_login` is the doctor path: connect, TLS, EHLO, AUTH, QUIT.
- Password-mode messages are pinned exactly by `tests/test_smtp.py` (for example
  `"...; check EARMARK_SMTP_USERNAME and EARMARK_SMTP_PASSWORD"`,
  `"check EARMARK_SMTP_HOST"`, `"check EARMARK_SMTP_SECURITY and EARMARK_SMTP_PORT"`). They
  must stay byte-identical.
- `doctor/online.py` and `doctor/__init__.py` import `DEFAULT_CONTEXT_FACTORY`,
  `ContextFactory` and `SocketFactory` from `earmark.mail.smtp`; tests use
  `smtp.DEFAULT_CONTEXT_FACTORY`. Moving them needs re-exports.

### 2.2 smtplib and XOAUTH2 (read `/usr/lib/python3.13/smtplib.py`, Python 3.13.5)

- `SMTP.auth(mechanism, authobject)` sends `AUTH <mech> <b64>` and loops on 334, calling
  `authobject(challenge)`; after `_MAXCHALLENGE = 5` it raises `SMTPException` whose text is
  `repr((code, resp))`, that is **the server's reply text**. **Do not use `SMTP.auth` or
  `SMTP.login` for XOAUTH2.** Drive it with `client.docmd("AUTH", "XOAUTH2 " + b64)` and, on
  334, `client.docmd("")`, which writes exactly `\r\n` (`putcmd` with empty args). That keeps
  every reply in earmark's hands and answers the challenge with one empty line, as the spec
  says.
- `client.esmtp_features["auth"]` holds the AUTH list after EHLO (old `AUTH=` lines are
  merged in). `has_extn("auth")` tells whether AUTH is offered at all.
- smtplib puts no limit on an outgoing command's length; an 8-hour provider token is a few
  KB, and RFC 4954 allows AUTH lines up to 12288 octets. The stub's `_Lines` reader copes.

### 2.3 What the contract says about From (read `contract/mail-v1.md`, `contract/mail-v2.md`)

Neither file mentions the From header (v1 fixes the subject and body; v2 lists only note
changes). The samples carry `From: earmark@example.org` because the sample inputs use that
address with no name. The contract checker (`earmark_mail_contract.py`) and the receiver do
not read From. `tests/checker_helpers.py` reads `From` only to compare messages. So the
display name is allowed and changes no sample. `email.headerregistry.Address` with
`email.policy.SMTP` quotes specials and RFC 2047-encodes non-ASCII; checked here:
`Address(display_name='Earmark, "the" <evil@example.net>', addr_spec='earmark@example.org')`
renders `From: "Earmark, \"the\" <evil@example.net>" <earmark@example.org>`, and
`email.utils.getaddresses` gives back exactly one address, the real one.

### 2.4 The token request: why `http.client` (prototyped here)

- `fetch.py` is GET only, follows redirects by hand (up to 20), and enforces the
  public-address guard meant for client-supplied URLs. The token URL comes from the
  operator's file, like the ntfy, ASR and SMTP endpoints, which already have their own
  clients ("Operator-configured endpoints" in ARCHITECTURE). So not `fetch.py`.
- httpx2 2.16.2 (installed) has per-operation timeouts only; a server that drips bytes is
  never cut off, and its `HTTPTransport` does not expose the socket to the `_Deadline`
  watchdog. The whole send must fit the worker's stop grace (2.7), so the token request needs
  the same watchdog as the SMTP session.
- `http.client.HTTPSConnection` with `connect()` overridden to call the mailer's
  `SocketFactory` path, arm the deadline, and `context.wrap_socket(raw, server_hostname=host)`
  gives that, with the same injection points as SMTP. It never follows redirects, reads no
  proxy variables and keeps no cookies. **Prototyped in the sandbox** (a scratch script, not
  committed): a `POST` over a `socket.socketpair()` (AF_UNIX) to a `BaseHTTPRequestHandler`
  served over TLS with `tests/fixtures/tls/server.pem` for `smtp.test`:
  - 200 with `Content-Length`, and 200 chunked: both read; TLSv1.3.
  - 302 with `Location`: returned as 302, not followed.
  - a 70 KiB body: `read(65537)` returned 65537 bytes, so the cap check works.
  - `ssl.create_default_context()` (system trust) against the test certificate:
    `ssl.SSLCertVerificationError`. Verification is on.
  - headers sent: `Accept`, `Accept-Encoding` (http.client adds `identity`), `Authorization`,
    `Content-Length`, `Content-Type`, `Host`, `User-Agent`; body exactly
    `grant_type=client_credentials`.
- **Dead end seen in the prototype:** `BaseHTTPRequestHandler` with `protocol_version =
  "HTTP/1.1"` waits for a second request on the kept-alive connection and, when the client
  closes, raises `BrokenPipeError` in its thread. Under `filterwarnings = ["error"]`
  (pyproject) an unhandled thread exception fails the test. The token stub must set
  `close_connection = True` after one request and catch `OSError` around `handle()`.

### 2.5 Settings mechanics (checked with the installed pydantic 2.14.4, pydantic-settings 2.16.3)

- `Settings.model_fields_set` contains fields set from the environment and from `.env`, and
  not fields whose variable is empty (`env_ignore_empty=True`). Checked: with
  `EARMARK_SMTP_SECURITY=tls EARMARK_SMTP_PORT=` the set is `['smtp_security']`; a `.env` with
  `EARMARK_SMTP_SECURITY=starttls` and `EARMARK_SMTP_TIMEOUT_S=60.0` gives both. So "set as
  well" is detectable even for a field with a default (`smtp_security`).
- `load_settings` turns each pydantic error into `"<EARMARK_NAME>: <msg>"`; a field
  validator's `ValueError` reads `"Value error, <text>"`, and a model-level error has an empty
  `loc` (today printed as `EARMARK: ...`). See 4.1 for how the cross-field errors name their
  setting.
- `.env.example` sets `EARMARK_SMTP_SECURITY=starttls` (a set line, not a comment), and
  `test_env_example_values_are_defaults` compares it to defaults. Commenting it out keeps
  that test and `test_env_example_lists_every_field` (which counts `#` lines too) passing.

### 2.6 Tests and docs that pin today's shape

- `tests/test_docs.py::test_deploy_doc_mail_section` asserts exactly 7 `smtp_*` fields; adding
  `smtp_auth` makes 8 (an expected edit, see 6.9).
- `tests/test_docs.py::test_readme_settings_reference_covers_every_field` and
  `tests/test_config.py::test_env_example_lists_every_field` need the three new settings.
- `tests/test_deploy.py::test_compose_shared_data` pins both services' volumes to
  `["data:/data"]`; the bind mounts go in a documented override (Deviation 8.6), so it stays.
- `tests/test_deploy.py::test_smtp_timeout_below_worker_stop_grace` pins
  `stop_grace_period >= SMTP_TIMEOUT_MAX_S + WORKER_STOP_MARGIN_S` (90 + 30 ≤ 120 s).
- The placeholder scan (`_assert_placeholders`) covers `DOCS`, `PLANS` and `CLAUDE.md`; this
  plan is added to `PLANS`.
- Mailer test doubles that will need `sender_name`: `tests/v1_env.py` (line 32),
  `tests/test_delivery.py` (line 252), `tests/test_worker.py` (`_SignalingSender`,
  lines 360–370). `FakeMailer` subclasses inherit it.

### 2.7 The stop grace

`config.py` documents that the worker's stop grace must be at least `SMTP_TIMEOUT_MAX_S +
WORKER_STOP_MARGIN_S`, because a stopping worker finishes the delivery in flight. A naive
XOAUTH2 send (30 s token + 90 s SMTP + 30 s token + 90 s SMTP) could take 240 s. Hence the
single budget (5.5).

### 2.8 What was not checked

No request was made to any token endpoint or mail provider (the sandbox rules forbid it).
The provider behaviour (8-hour tokens, the 334-then-535 refusal, whether a new token revokes
an old one) is the router agent's report. The operator's live check (7.3) is the only proof
against the real provider.

## 3. Files

New:

| File | Purpose |
|---|---|
| `src/earmark/mail/net.py` | `SocketFactory`, `ContextFactory`, `DEFAULT_CONTEXT_FACTORY`, `Deadline` (today's `_Deadline`, with an absolute end) and `raw_socket` (today's `_raw_socket`), moved out of `smtp.py` so `oauth.py` can share them without an import cycle. Standard library only. |
| `src/earmark/mail/mailfile.py` | Reads and validates the mail file and the secret file: `MailAccount`, `load_mail_account`, `read_client_secret`. Standard library plus `earmark.config` and `earmark.recipients`. Never writes. |
| `src/earmark/mail/oauth.py` | The token client: `AccessToken`, `parse_token_response` (pure), `TokenSource` (fetch, cache, discard), `xoauth2_initial_response`. `http.client` over `net.raw_socket`. |
| `tests/oauth_stub.py` | A TLS token endpoint on a socketpair (AF_UNIX), scripted replies, recorded requests. |
| `tests/mail_file_helpers.py` | Builds a valid mail file and a 0600 secret file under `tmp_path`, with per-key overrides and deletions. |
| `tests/test_mailfile.py` | The mail file and secret file rules. |
| `tests/test_oauth.py` | `parse_token_response`, `TokenSource` against the stub (request shape, cache, cap, redirect, errors, deadline). |
| `tests/test_smtp_xoauth2.py` | The mailer end to end with the token stub and the SMTP stub. |

Changed:

| File | Change |
|---|---|
| `src/earmark/config.py` | `smtp_auth`, `mail_config`, `mail_account`; a model validator for the conflicts; `check_smtp_host` extracted from `_check_smtp_host` for reuse; `load_settings` prints model-level lines as the validator wrote them. |
| `src/earmark/mail/smtp.py` | `SmtpOptions` gains `sender_name` and `oauth`; `username`/`password` become optional (exactly one mode); `from_settings` loads the mail file for `xoauth2`; XOAUTH2 in the handshake; the retry-once loop; mode-aware hints; `LoginReport` gains two fields; re-exports from `net.py`. |
| `src/earmark/mail/message.py` | `compose_mail(..., sender_name: str \| None = None)`; From becomes an `Address` when a name is given. |
| `src/earmark/pipeline/stages.py` | `Mailer.sender_name` property. |
| `src/earmark/pipeline/runner.py` | `_compose` passes `sender_name=self._b.mailer.sender_name`. |
| `src/earmark/fakes.py` | `FakeMailer(sender, outbox, sender_name=None)`. |
| `src/earmark/doctor/__init__.py` | `Probes.oauth_socket_factory`. |
| `src/earmark/doctor/checks.py` | `mail` reports the XOAUTH2 setup. |
| `src/earmark/doctor/online.py` | `smtp_login` passes the token socket factory and reports the token. |
| `tests/smtp_stub.py` | XOAUTH2 support (6.0). |
| `tests/test_config.py`, `tests/test_smtp.py`, `tests/test_message.py`, `tests/test_doctor.py`, `tests/test_leaks.py`, `tests/test_factory.py`, `tests/test_docs.py` | New tests (section 6); expected edits listed in 6.9. |
| `tests/v1_env.py`, `tests/test_delivery.py`, `tests/test_worker.py` | Their Mailer doubles gain `sender_name = None` (6.9). |
| `docs/deploy.md` | 4 (pointer), 8.4 (pointer), new 8.8; the override example. |
| `docs/runbook-spark.md` | Phase 5: the XOAUTH2 route and the PKA-side `mail status` check. |
| `.env.example` | The three settings; `EARMARK_SMTP_SECURITY` commented out. |
| `README.md` | The settings reference rows; the secret note. |
| `CLAUDE.md` | The secret rule lists the client secret, the access token and the initial response; "The service today" mentions the XOAUTH2 sign-in. |
| `docs/ARCHITECTURE.md` | Already edited by this plan (8.10). Change it only where the code had to differ, and say so. |

`compose.yaml` does not change.

## 4. Interfaces

### 4.1 Settings (`config.py`)

```python
SmtpAuth = Literal["password", "xoauth2"]
MAIL_ACCOUNT_PATTERN: Final = re.compile(r"[!-~]{1,64}")  # printable ASCII, no space
XOAUTH2_FROM_FILE: Final = (
    "smtp_host",
    "smtp_port",
    "smtp_security",
    "smtp_username",
    "smtp_password",
    "smtp_from",
)

smtp_auth: SmtpAuth = Field(
    "password", description="SMTP sign-in: password or xoauth2 (a mail file)."
)
mail_config: Path | None = Field(None, description="xoauth2: the mail file's absolute path.")
mail_account: str | None = Field(None, description="xoauth2: the account's key in the mail file.")
```

Field validators:

- `smtp_auth`, `mode="before"`: strip and lower-case (like `smtp_security`).
- `mail_config`: strip-empty is unset (pydantic already); must be absolute, else
  `"must be an absolute path, such as /etc/earmark/mail.json"`. No `~` expansion.
- `mail_account`: strip; empty is `None`; must match `MAIL_ACCOUNT_PATTERN`, else
  `"must be the account's key in the mail file: printable ASCII without spaces, at most 64
  characters"`.

A `model_validator(mode="after")` named `_check_mail_auth` collects lines, in this order, and
raises one `ValueError("\n".join(lines))` when any exist:

- `xoauth2`: for each name in `XOAUTH2_FROM_FILE` that is in `model_fields_set` and whose value
  is not `None`: `f"{env_var(name)}: must not be set with EARMARK_SMTP_AUTH=xoauth2; the mail
  file gives it (remove it from the environment or .env)"`.
- `xoauth2`: `EARMARK_MAIL_CONFIG: required when EARMARK_SMTP_AUTH=xoauth2` and the same for
  `EARMARK_MAIL_ACCOUNT`, when `None`.
- `password`: `EARMARK_MAIL_CONFIG: only used with EARMARK_SMTP_AUTH=xoauth2` and the same for
  `EARMARK_MAIL_ACCOUNT`, when set.

`load_settings`: for an error whose `loc` is empty, drop a leading `"Value error, "` from
`msg` and add each `\n`-separated line as it is. So `ConfigError.errors` is, for example,
`["EARMARK_SMTP_HOST: must not be set with EARMARK_SMTP_AUTH=xoauth2; ..."]`. Field errors
keep today's format. Direct `Settings(...)` raises `ValidationError` as today.

These checks apply whatever `EARMARK_MAIL_BACKEND` is. They read no file.

`check_smtp_host(value: str) -> str` (module function, the body of today's
`_check_smtp_host`, raising the same `ValueError`); the field validator calls it.

`secret_values()` and `redacted_items()` need no change (no new `SecretStr` setting; the path
and account are shown as they are).

### 4.2 `mail/net.py`

```python
type SocketFactory = Callable[[str, int, float], socket.socket]  # moved, same shape
type ContextFactory = Callable[[], ssl.SSLContext]
DEFAULT_CONTEXT_FACTORY: Final[ContextFactory] = ssl.create_default_context


class Deadline:
    def __init__(self, timeout_s: float, *, end: float | None = None) -> None: ...

    # timeout_s: the value messages quote; end: absolute time.monotonic() deadline,
    # default monotonic() + timeout_s. arm(sock), disarm(), expired, remaining() -> float.


def raw_socket(
    factory: SocketFactory | None, deadline: Deadline, host: str, port: int, timeout: float
) -> socket.socket: ...
```

`smtp.py` keeps `SocketFactory`, `ContextFactory`, `DEFAULT_CONTEXT_FACTORY` importable
(`from earmark.mail.net import ... as ...` re-exports, listed in `__all__` or used so ruff
does not flag them). `_Deadline` and `_raw_socket` in `smtp.py` become these.

### 4.3 `mail/mailfile.py`

```python
MAIL_FILE_MAX_BYTES: Final = 1024 * 1024
SECRET_FILE_MAX_BYTES: Final = 8192
FROM_NAME_MAX_CHARS: Final = 64
CLIENT_ID_MAX_CHARS: Final = 1024
SCOPE_MAX_CHARS: Final = 1024
SECURITY: Final[Mapping[str, SmtpSecurity]] = {"starttls": "starttls", "implicit": "tls"}


@dataclass(frozen=True, slots=True)
class MailAccount:
    mail_file: Path  # as configured (absolute)
    account: str  # the key
    smtp_host: str
    smtp_port: int
    smtp_security: SmtpSecurity  # "starttls" or "tls"
    address: str  # normalize_address(...)
    from_name: str | None
    token_url: str  # https URL as written (stripped)
    token_host: str  # urlsplit(...).hostname, lower-cased
    token_port: int  # explicit or 443
    token_target: str  # path or "/", plus "?query" when present
    scope: str | None
    client_id: str
    secret_file: Path

    def where(self) -> str: ...  # f"account {account} in EARMARK_MAIL_CONFIG ({mail_file})"


def load_mail_account(path: Path, account: str) -> MailAccount:
    """Read, validate, return. ConfigError (one line per problem found, see 5.2) otherwise;
    also reads the secret file once with read_client_secret and discards the value."""


def read_client_secret(account: MailAccount) -> SecretStr:
    """ConfigError naming the file and the rule; never the value. See 5.3."""
```

Messages are `"EARMARK_MAIL_CONFIG (<path>): <key path>: <rule>"` for the mail file, and
`"EARMARK_MAIL_CONFIG (<path>): accounts.<id>.auth.client_secret_file (<secret path>): <rule>"`
for the secret file. The key path uses dots (`accounts.earmark.auth.client_id`). No message
contains a value read from either file other than the two paths and the account id, which
come from the operator's own settings and file. `load_mail_account` stops at the first
structural failure (the file cannot be read, is not JSON, `version` is wrong, `provider` or
`accounts.<id>` is not an object) and otherwise reports every key problem it finds, in file
order: `version`, `provider.*`, `accounts.<id>.*`.

### 4.4 `mail/oauth.py`

```python
TOKEN_TIMEOUT_S: Final = 30.0
TOKEN_RESPONSE_MAX_BYTES: Final = 64 * 1024
TOKEN_REUSE_MARGIN_S: Final = 300.0
EXPIRES_IN_MAX_S: Final = 31_536_000


@dataclass(frozen=True, slots=True)
class AccessToken:
    value: SecretStr
    expires_in_s: int | None  # None: used once, never cached
    fresh_until: float | None  # clock() value; obtained_at + expires_in - 300


class TokenResponseError(ValueError):
    """Which rule a 200 response broke; its text names the rule, never a value."""


def parse_token_response(body: bytes) -> tuple[SecretStr, int | None]:
    """(access_token, expires_in) from a 200 body, or TokenResponseError. See 5.4."""


def xoauth2_initial_response(address: str, token: SecretStr) -> SecretStr:
    """base64 of f"user={address}\x01auth=Bearer {token}\x01\x01", ASCII."""


class TokenSource:
    """Not shared between processes; thread-safe (one lock)."""

    def __init__(
        self,
        account: MailAccount,
        *,
        timeout_s: float,  # EARMARK_SMTP_TIMEOUT_S, for messages
        socket_factory: SocketFactory | None = None,
        context_factory: ContextFactory = DEFAULT_CONTEXT_FACTORY,
        clock: Callable[[], float] = time.monotonic,
    ) -> None: ...
    def token(self, *, end: float) -> AccessToken: ...  # the cached token while fresh, else fetch()
    def fetch(
        self, *, end: float
    ) -> AccessToken: ...  # always a new request; caches it when it has an expiry
    def discard(self, token: AccessToken) -> None: ...  # drops it if it is the cached one
```

`end` is an absolute `time.monotonic()` deadline (the send's budget). `clock` is only for
token freshness, so tests can move it without sleeping.

The request, exactly:

```
POST <token_target> HTTP/1.1
Host: <token_host>[:<port> when not 443]          (http.client)
Accept-Encoding: identity                         (http.client)
Content-Length: <n>                               (http.client)
Authorization: Basic base64(utf8(client_id + ":" + secret))
Content-Type: application/x-www-form-urlencoded
Accept: application/json
User-Agent: earmark/<version>

grant_type=client_credentials[&scope=<urlencoded scope>]
```

The body is `urllib.parse.urlencode` of `[("grant_type", "client_credentials")]` plus
`("scope", scope)` only when `scope is not None`. Nothing else is sent. `earmark.__version__`
gives the version (import from `earmark`, not from `fetch.py`, which loads httpx2).

### 4.5 `mail/smtp.py`

```python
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
    # __post_init__: ValueError unless (oauth is None and username and password are set)
    # or (oauth is not None and username is None and password is None)

    @property
    def auth(self) -> SmtpAuth: ...  # "xoauth2" when oauth is set
    @classmethod
    def from_settings(cls, settings: Settings) -> Self: ...
```

`from_settings` for `password` is unchanged (the four-variable `ConfigError`). For `xoauth2`
it calls `load_mail_account(settings.mail_config, settings.mail_account)` and builds host,
port, security, sender (`address`) and `sender_name` (`from_name`) from it, with
`timeout_s = settings.smtp_timeout_s`. (`mail_config` and `mail_account` are guaranteed by
4.1; if `None` anyway, the same "required" `ConfigError` lines.)

```python
@dataclass(frozen=True, slots=True)
class LoginReport:
    tls_version: str
    xoauth2: bool = False
    token_expires_in_s: int | None = None


class SmtpMailer:
    def __init__(
        self,
        options: SmtpOptions,
        *,
        socket_factory: SocketFactory | None = None,
        context_factory: ContextFactory = DEFAULT_CONTEXT_FACTORY,
        token_socket_factory: SocketFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None: ...

    # builds TokenSource(options.oauth, timeout_s=options.timeout_s,
    #   socket_factory=token_socket_factory, context_factory=context_factory, clock=clock)
    # when options.oauth is set
    sender: str  # property, unchanged
    sender_name: str | None  # property: options.sender_name

    def send(self, mail: OutgoingMail, /) -> None: ...
    def check_login(self, *, timeout_s: float | None = None) -> LoginReport: ...
```

`build_smtp_mailer(settings)` logs one line. Password mode: unchanged text. XOAUTH2:
`"mail via smtp to %s:%d (%s), from domain %s, XOAUTH2 with a token from %s"`
(host, port, security, domain, `token_host`).

### 4.6 Message, stage, fake, runner

- `compose_mail(..., sender: str, sender_name: str | None = None, ...)`: when `sender_name`
  is set, `msg["From"] = Address(display_name=sender_name, addr_spec=sender)`; otherwise
  `msg["From"] = sender` as today. Nothing else changes (`Message-ID`, envelope).
- `Mailer` protocol: add `@property def sender_name(self) -> str | None` ("the From display
  name, or None").
- `FakeMailer.__init__(self, sender=FAKE_SENDER, outbox=None, sender_name: str | None = None)`.
- `runner._compose` passes `sender_name=self._b.mailer.sender_name`.

### 4.7 Doctor

- `Probes.oauth_socket_factory: "SocketFactory | None" = None` (the token request's socket in
  tests; the TLS context comes from `smtp_context_factory`, as for SMTP).
- Offline `mail`, `xoauth2`, `ok`:
  `smtp to <host>:<port> (<security>), XOAUTH2 as <masked address> (account <id> in
  <mail file>), token from <token_host>, timeout <t> s`. Built from `built.options` (do not
  load the files twice). `FAIL` with `config_text(exc)` when the builder raises. Password mode
  unchanged.
- Online `smtp`, `xoauth2`: `SmtpMailer(options, socket_factory=probes.smtp_socket_factory,
  context_factory=probes.smtp_context_factory or DEFAULT_CONTEXT_FACTORY,
  token_socket_factory=probes.oauth_socket_factory)`, then `check_login(timeout_s=min(
  probes.timeout_s, options.timeout_s))` (one budget for the token and the login). `ok`:
  `<host>:<port>: <tls>, XOAUTH2 login accepted with a token from <token_host> (expires in
  <n> s), nothing sent`, or `(no expiry given, used once)`. `FAIL` with the error's message.
  Password mode unchanged.

### 4.8 CLI and HTTP

No new command, option or route. `earmark config` lists the three settings. `earmark
worker` exits 2 with the `ConfigError` lines when the files are wrong, as for any mailer
setting today.

## 5. Behaviour and edge cases

### 5.1 Which values come from where

| Value | `password` | `xoauth2` |
|---|---|---|
| server, port, security | `EARMARK_SMTP_HOST`, `_PORT` (default by security), `_SECURITY` | `provider.smtp_host`, `smtp_port`, `smtp_security` (`implicit` is `tls`) |
| envelope sender, From address, EHLO name, Message-ID domain | `EARMARK_SMTP_FROM` | `accounts.<id>.address` |
| From display name | none | `accounts.<id>.from_name` when a non-empty string |
| credentials | `EARMARK_SMTP_USERNAME`, `_PASSWORD` | `auth.client_id`, the secret file, the token |
| `user=` in XOAUTH2 | | the account address |
| session budget | `EARMARK_SMTP_TIMEOUT_S` | `EARMARK_SMTP_TIMEOUT_S`, for everything (5.5) |

### 5.2 The mail file rules (`load_mail_account`)

Opening and reading:

- `os.open(path, O_RDONLY | O_CLOEXEC | O_NOCTTY | O_NONBLOCK)` (follows a symlink; never
  blocks on a FIFO), then `os.fstat` on the descriptor, so the checks and the read are of the
  same file. `OSError` → `cannot be read (<errno name>)`. Not `S_ISREG` → `is not a regular
  file`. `st_mode & 0o022` → `can be written by group or others (mode 0NNN); make it 0644 or
  stricter` (earmark-only rule, 8.4). Larger than `MAIL_FILE_MAX_BYTES` → `is larger than
  1 MiB`. Read at most `MAIL_FILE_MAX_BYTES + 1` bytes.
- UTF-8 (`utf-8`, not `utf-8-sig`; a BOM is refused by `json`), `json.loads`; `ValueError`
  or `RecursionError` → `is not valid JSON`. Not an object → `is not a JSON object`.

Keys (each refusal names the key path; unknown keys are ignored at every level, and a JSON
`true`/`false` is never accepted where an integer is asked for: test `type(v) is int`):

| Key | Rule |
|---|---|
| `version` | `type is int and == 1`; else `version: must be the integer 1` |
| `provider` | an object |
| `provider.smtp_host` | a string passing `config.check_smtp_host` |
| `provider.smtp_port` | `int`, 1–65535 |
| `provider.smtp_security` | exactly `"starttls"` or `"implicit"` |
| `provider.oauth_token_url` | a string; `urlsplit`; scheme `https` (case-insensitive); a host, ASCII only (else `"must be an ASCII host name; write an internationalised name in its xn-- form"`); a valid port; no userinfo and no `@` in the netloc; no fragment. A query is allowed. Missing or `null` → `required for auth.method xoauth2`. Messages never echo the URL. |
| `provider.oauth_scope` | missing or `null` → no scope; else a string of 1–1024 characters from `0x20`–`0x7E` except `"` and `\` (RFC 6749 scope tokens and spaces) |
| `accounts` | an object |
| `accounts.<id>` | present (`has no account <id>`; never list the other ids) and an object |
| `.address` | a string passing `recipients.normalize_address` |
| `.from_name` | missing, `null` or blank → `None`; else a string, stripped, at most 64 characters, no character of category Cc, Cf, Co, Cn, Zl or Zp, and no `=?` |
| `.auth` | an object |
| `.auth.method` | exactly `"xoauth2"`; else `auth.method: must be xoauth2; earmark reads only xoauth2 accounts from a mail file` |
| `.auth.client_id` | a string, 1–1024 characters, each `!`–`~` (printable ASCII, no space), no `:` (`must not contain ':'`, the Basic scheme's separator) |
| `.auth.client_secret_file` | a string that is an absolute path; then the secret file's type and mode, below |

The secret file at load (`load_mail_account` calls `read_client_secret` once and drops the
value, so startup fails fast; later fetches read it again):

- Same open and `fstat` as above. `cannot be read (<errno>)`; `is not a regular file`;
  `st_mode & 0o077` → `has group or other permissions (mode 0NNN); it must be 0600 or 0400`.
- Read at most 8193 bytes; more than 8192 → `is larger than 8192 bytes`.
- Not UTF-8 → `is not UTF-8`.
- Remove one trailing `\r\n`, or else one trailing `\n`. Then any remaining `\r`, `\n` or
  `\x00` → `must hold the secret on one line, with no CR, LF or NUL other than one final
  line ending`. Empty → `is empty`.
- Nothing else is stripped: spaces are part of the secret.

earmark never writes, creates, chmods or renames either file. No ownership check (the
container runs as the operator's UID; a file it cannot read is `cannot be read (EACCES)`).

### 5.3 The token request (`TokenSource.fetch`)

1. `secret = read_client_secret(account)`; a `ConfigError` here becomes
   `PermanentError(str of its single line)` (it already names the file and rule).
2. Deadline: `end_token = min(end, monotonic() + TOKEN_TIMEOUT_S)`. If `end_token -
   monotonic() <= 0`: `TransientError` (the budget message below). `Deadline(timeout_s,
   end=end_token)` armed by `raw_socket` in the connection's `connect()`; per-operation
   socket timeout is the remaining time.
3. `_TokenConnection(http.client.HTTPSConnection)` overrides `connect()` only: `raw =
   raw_socket(factory, deadline, host, port, remaining)`; `self.sock =
   context.wrap_socket(raw, server_hostname=host)`; close `raw` if wrapping fails. Never call
   `set_debuglevel`, never set a tunnel.
4. `request("POST", token_target, body, headers)` (4.4); `getresponse()`; record
   `obtained_at = clock()` **before** sending (conservative expiry).
5. Status handling (the body of a non-200 is read up to the cap and discarded, never parsed
   into a message):

| Outcome | Error |
|---|---|
| 200 | parse (below) |
| other 2xx, 1xx | `PermanentError`: `the token endpoint at <host> answered HTTP <n>, not 200; check provider.oauth_token_url in EARMARK_MAIL_CONFIG (<file>)` |
| 3xx | `PermanentError`: `the token endpoint at <host> answered with a redirect (HTTP <n>), which earmark does not follow; check provider.oauth_token_url in ...` |
| 400, 401, 403 | `PermanentError`: `the token endpoint at <host> refused the client credentials (HTTP <n>); check <where()>: auth.client_id and the secret in auth.client_secret_file` |
| 408, 429, 5xx | `TransientError`: `the token endpoint at <host> failed: HTTP <n>` |
| other 4xx | `PermanentError`: `the token endpoint at <host> answered HTTP <n>; check provider.oauth_token_url in ...` |
| `ssl.SSLCertVerificationError` | `PermanentError`: `the TLS certificate of <host> did not verify: <verify_message>; check provider.oauth_token_url in ...` |
| deadline expired (any exception while `deadline.expired`) | `TransientError`: `the token endpoint at <host> did not answer within 30 s` when the 30 s cap was the binding end, else `the token request to <host> did not finish within EARMARK_SMTP_TIMEOUT_S (<t> s)` |
| `OSError`, `http.client.HTTPException` | `TransientError`: `could not get a token from <host> (<ExceptionType>)` |

   All raised `from None`. `<host>` is `token_host` (cut to 100 characters like `fetch._shorten`).
   Path, query, client id, secret and body never appear.
6. Size: a `Content-Length` over the cap, or `read(TOKEN_RESPONSE_MAX_BYTES + 1)` returning
   more than the cap → `PermanentError`: `the token endpoint at <host> returned more than
   64 KiB`. Exactly 64 KiB is allowed.
7. Always `deadline.disarm()` then close the connection, in `finally`.

`parse_token_response(body)` (pure; `TokenResponseError` text in quotes, wrapped by the caller
as `PermanentError(f"the token endpoint at {host} returned a token response earmark cannot
use: {reason}")`):

- `json.loads` (`ValueError`, `RecursionError`) → `"not JSON"`; not a dict → `"not a JSON
  object"`.
- `access_token`: a non-empty `str`, else `"no access_token"`; every character in `!`–`~`,
  else `"the access_token has characters earmark cannot send"` (the token sits between `\x01`
  separators and in a base64 SMTP line; earmark-only rule, 8.5).
- `token_type`: a `str` whose `.lower() == "bearer"`, else `"token_type is not bearer"`.
- `expires_in`: `type is int` (not `bool`) with `1 <= v <= 31536000`, or a `str` that
  `re.fullmatch(r"[0-9]{1,10}", v)` and whose `int(v)` is in that range → that integer.
  Anything else, including missing, `null`, `0`, a float, `"3600.0"`, `" 3600"`, `"+3600"`,
  non-ASCII digits, and out of range → `None` (the token is used once and not kept). Not an
  error.
- Every other field is ignored; a `refresh_token` is never read or kept.

The token is returned as `SecretStr`. `fetch` logs at INFO `smtp: fetched an XOAUTH2 token
from <host> (expires in <n> s)` or `(no expiry given, used once)`.

### 5.4 Reuse

- `token(end)`: under the lock, if a cached token exists and `clock() < fresh_until`, return
  it; else `fetch(end)`.
- `fresh_until = obtained_at + expires_in_s - TOKEN_REUSE_MARGIN_S`. With `expires_in_s <=
  300` it is never fresh, so it behaves as used-once. `expires_in_s is None` → not cached.
- `fetch` replaces the cache only when the new token has an expiry; a used-once token leaves
  the cache empty.
- `discard(token)` clears the cache when it holds that token object.
- The cache lives in the `SmtpMailer` the factory builds, so one per worker process. Doctor
  builds its own and drops it. Nothing about a token reaches disk, a log or the job store.
- Whether a new token revokes an older one is unknown (brief). If doctor `--online`, run
  while the worker holds a token, revokes it, the worker's next send gets a refusal and the
  retry-once path recovers. 5.6 handles it; the docs mention it.

### 5.5 One budget per send

- `send()` and `check_login()` fix `end = time.monotonic() + budget` once (`budget` is
  `options.timeout_s`, or `check_login`'s `timeout_s`).
- Each SMTP session uses `Deadline(budget, end=end)`; the token request uses `min(end,
  now + 30)`. The retry session uses the same `end`. When the retry starts with no time left,
  raise the existing transient deadline error (`the SMTP session with <host> did not finish
  within EARMARK_SMTP_TIMEOUT_S (<t> s)`).
- Password mode gets the same single end; with one session that is identical to today.
- So a whole `xoauth2` send never exceeds `SMTP_TIMEOUT_MAX_S` (90 s), and
  `test_smtp_timeout_below_worker_stop_grace` still states the real bound.

### 5.6 The XOAUTH2 handshake and the retry

In `_handshake`, after the EHLO over TLS (STARTTLS mode: EHLO, STARTTLS, EHLO; implicit: EHLO):

1. `progress.phase = "the login"`.
2. `if not client.has_extn("auth")`: `PermanentError`: `the SMTP server at <host> does not
   offer AUTH over TLS; check provider.smtp_security and provider.smtp_port in
   EARMARK_MAIL_CONFIG (<file>)`.
3. `"XOAUTH2" not in client.esmtp_features["auth"].upper().split()`: `PermanentError`:
   `the SMTP server at <host> does not offer AUTH XOAUTH2; check the provider block in
   EARMARK_MAIL_CONFIG (<file>)`. The offered names are server text and are not quoted. **No
   token is fetched and nothing is sent** in this case: the token is requested only after this
   check.
4. `token = tokens.token(end=end)`; `initial = xoauth2_initial_response(sender, token.value)`.
5. `code, reply = client.docmd("AUTH", "XOAUTH2 " + initial.get_secret_value())`.
6. `if code == 334: code, reply = client.docmd("")` (one empty line).
7. `235` → done. `5xx` → raise `_TokenRefused(token, code, enhanced_status(reply))`
   (a private `Exception` subclass, not an `EarmarkError`, `SMTPException` or `OSError`, so
   `send`'s classifiers let it through). `4xx` → `TransientError`: `the SMTP server at <host>
   refused the login (reply <code>[, <enhanced>])` (today's 4xx text). Any other code
   (another 334 included) → `PermanentError`: `the SMTP server at <host> answered the XOAUTH2
   login with reply <code>`.

`send` / `check_login` loop (xoauth2: two attempts; password: one):

```python
for attempt in (1, 2):
    try:
        return self._session(...)  # opens, handshakes, transacts, closes in finally
    except _TokenRefused as refused:
        self._tokens.discard(refused.token)
        if attempt == 2:
            raise PermanentError(
                f"the SMTP server at {host} rejected the XOAUTH2 login with a new token too "
                f"(reply {code}[, {enhanced}]); check {account.where()}: its address, "
                "auth.client_id, and the mailbox's permission to send by SMTP"
            ) from None
        logger.info(
            "smtp: %s refused the XOAUTH2 token (reply %d%s); getting a new one "
            "and trying once more",
            host,
            code,
            enhanced_suffix,
        )
```

The second attempt always calls `tokens.fetch` (never the cache, even if another thread
cached one): pass a flag to `_session` or call `fetch` explicitly. A refusal never reaches
MAIL, so the payload is never sent twice and `MaybeDelivered` cannot arise from it. A token
error (5.3) inside the handshake is an `EarmarkError` and propagates as is (it is "before the
message was sent", so the runner clears `sending`).

Password-mode behaviour, messages and `login()` call are unchanged.

### 5.7 Mode-aware hints

Password mode keeps today's exact strings. In xoauth2 mode:

| Situation | Hint in xoauth2 mode |
|---|---|
| SMTP certificate did not verify (host or chain) | `check provider.smtp_host in EARMARK_MAIL_CONFIG (<file>)` |
| no STARTTLS | `...; earmark never sends in plaintext (check provider.smtp_security and provider.smtp_port in EARMARK_MAIL_CONFIG (<file>))` |
| no AUTH over TLS | as 5.6 step 2 |
| deadline | unchanged (it is `EARMARK_SMTP_TIMEOUT_S` in both modes) |

Implement as two small methods on `SmtpOptions` (`host_hint()`, `security_hint()`) so the
format strings in `_classify` and `_handshake` stay single.

### 5.8 The From display name

`compose_mail` only; the `email` package quotes and encodes it (2.3). The 5.2 rule (no control,
format, private-use, unassigned or line/paragraph separator characters; no `=?`; at most 64
characters) means an operator typo cannot produce an encoded word or break the header, and
`email` refuses CR or LF anyway. The fake mailer and password mode pass `None`.

### 5.9 What is a secret, and where it may appear

- Client secret: read into `SecretStr`, used only to build the Basic header, never stored on
  an object beyond the request.
- Access token and the initial response: `SecretStr`; `get_secret_value()` only at the line
  that sends them.
- None of them, nor the token endpoint's body, nor any SMTP reply text, may appear in an
  exception message, a log record, `job.error`, a push, `earmark config` or doctor output.
  The token endpoint's and SMTP server's error texts are discarded; status codes and enhanced
  status codes are kept.
- The log redactor is configured from `Settings.secret_values()` before the mailer reads the
  secret, so it cannot redact these values; the rule is held by never formatting them, and
  proven by the leak test (6.6). Do not add them to `Settings`.

### 5.10 Deploy

- Containers: a `compose.override.yaml` next to `compose.yaml` adds two long-syntax bind
  mounts to the **worker only**, `read_only: true`, each with `target` equal to `source`
  (the mail file names the secret by its host path). Long syntax makes a missing source an
  error instead of an empty directory. Compose merges `volumes` by target, so `data:/data`
  stays. If the operator already has an override (the model server's network, deploy 21.5),
  the services merge in one file.
- `doctor` runs in the worker container (`docker compose run --rm worker doctor`), which has
  the mounts. The API container needs none.
- Native: the files at their paths, readable by the `earmark` user, mode 0600 for the
  secret.

## 6. Tests

### 6.0 Fixtures and helpers (no network, no real provider; all sockets are socketpairs)

- **`tests/oauth_stub.py`, `TokenStub`** (dataclass, like `SmtpStub`):
  - `socket_factory(host, port, timeout)`: `socket.socketpair()`, records `(host, port)`,
    serves the other end in a daemon thread: TLS with `tests/fixtures/tls/server.pem` (name
    `smtp.test`), one HTTP request through a `BaseHTTPRequestHandler` subclass with
    `protocol_version = "HTTP/1.1"` and `close_connection = True`, every `OSError` caught
    (2.4 dead end), then close.
  - Knobs: `replies: list[TokenReply]` consumed in order (the last repeats), where
    `TokenReply(status=200, body=b"...", headers=(("Content-Type", "application/json"),),
    chunked=False, stall=False, drip_s=None)`; helpers `token_json(token, *, token_type=
    "Bearer", expires_in=28800, **extra) -> bytes`.
  - Recorders: `requests: list[TokenRequest(method, path, headers (lower-cased names),
    body)]`, `connections`.
  - `join()`/`close()` release stalls and join threads; `token_stub_factory()` as the fixture
    body, like `stub_factory`.
  - Tests use the token URL `https://smtp.test/oauth2/token` (the one test certificate is for
    `smtp.test`; the fixtures README says the CA key is deleted, so no new certificate can be
    made, and `test_tls_fixtures_are_test_only` pins the directory). The context factory is
    `trusted_test_context`.
- **`tests/smtp_stub.py`**: add XOAUTH2 to `_auth` (before the LOGIN fallback):
  - decode the initial response, record `xoauth2: list[tuple[str, str, bool]]` (user, token,
    over TLS) and `xoauth2_raw: list[str]` (the base64 as sent);
  - knob `accept_tokens: frozenset[str] | None = None` (None: accept any); a refused token
    gets `xoauth2_challenge` (default `"334 " + base64 of
    '{"status":"400","schemes":"Bearer","scope":"' + REPLY_SENTINEL + '"}'`), then reads one
    line into `xoauth2_after_challenge: list[bytes]`, then writes `xoauth2_refusal` (default
    `f"535 5.7.8 Username and Password not accepted {_ECHO} {{token}}"`, `{token}` filled in
    so the leak test sees an echo);
  - knob `xoauth2_direct: bool = False`: refuse with the 535 at once, no 334;
  - knob `xoauth2_reply: str | None`: a fixed reply instead (for 454 and odd codes).
  - Existing knobs and defaults unchanged, so every existing test behaves the same.
- **`tests/mail_file_helpers.py`**: `write_mail_files(tmp_path, *, secret=b"SECRET-SENTINEL-
  5d1c\n", secret_mode=0o600, mail_mode=0o600, mutate: Callable[[dict], None] | None = None)
  -> tuple[Path, Path]` writing a valid file: `version 1`, provider `smtp.test`, 587,
  `starttls`, `https://smtp.test/oauth2/token`, scope `"https://mail.example.org/.default"`,
  account `earmark` with `earmark@example.org`, `from_name "earmark"`, client id
  `"client-0f9a"`, plus unknown keys at each level (`provider.imap_host`,
  `accounts.earmark.receive_from`, a second account `other` with `auth.method "password"`).
  `xoauth2_settings(tmp_path, **overrides) -> Settings` with `mail_backend="smtp"`,
  `smtp_auth="xoauth2"`, the two paths.

### 6.1 Brief: "With `password`, every existing mail test passes unchanged."

- Every test in `tests/test_smtp.py`, `tests/test_delivery.py`, `tests/test_message.py`,
  `tests/test_contract_samples.py` and the SMTP parts of `tests/test_doctor.py` and
  `tests/test_leaks.py` passes with no edit to its assertions (6.9 lists the only edits, all
  outside these assertions).
- `test_smtp.py::test_password_mode_never_contacts_a_token_endpoint`: a password-mode send
  with a `token_socket_factory` that raises `AssertionError`; it succeeds.
- `test_contract_samples` (existing) proves the samples are byte-identical (no display name).

### 6.2 Brief: end to end with a fake token server and a fake SMTP server on unix sockets (`tests/test_smtp_xoauth2.py`)

- `test_send_fetches_a_token_and_delivers` (both security modes): one token request, one
  SMTP connection, `stub.xoauth2 == [("earmark@example.org", TOKEN, True)]`, the message
  delivered, `MAIL FROM` is the account address, `stub.auth == []` (no PLAIN/LOGIN), the
  EHLO name is `example.org`.
- `test_token_request_shape`: method `POST`, path `/oauth2/token`; `authorization` is
  `Basic ` + base64(`client-0f9a:SECRET-SENTINEL-5d1c`); `content-type` is
  `application/x-www-form-urlencoded`; `accept` is `application/json`; body is
  `grant_type=client_credentials&scope=https%3A%2F%2Fmail.example.org%2F.default`; and with
  `oauth_scope: null`, exactly `grant_type=client_credentials`. No `cookie`, no `audience` or
  `resource` key.
- `test_token_is_reused_while_fresh_and_refetched_near_expiry`: a fake `clock`; sends at 0,
  at `28800 - 301` (one token request so far) and at `28800 - 299` (two requests); the second
  token is used by the third send.
- `test_token_without_expiry_is_used_once` (missing, `0`, `"3600.0"`, `31536001`): each of
  two sends makes its own request.
- `test_auth_line_is_the_stated_initial_response`: base64-decode `stub.xoauth2_raw[0]` equals
  `b"user=earmark@example.org\x01auth=Bearer " + TOKEN + b"\x01\x01"`, and equals
  `xoauth2_initial_response(...)`.
- `test_refused_token_is_replaced_and_the_send_retried_once`: `accept_tokens={"tok-2"}`,
  token stub replies `tok-1` then `tok-2`; two SMTP connections, two token requests, the
  message delivered once (`len(stub.messages) == 1`), `xoauth2_after_challenge == [b""]`.
  The first token is not reused afterwards (a third send uses `tok-2` from the cache, no new
  request).
- `test_second_refusal_is_permanent_with_the_hint`: `accept_tokens=frozenset()`; type
  `PermanentError`; message has `reply 535, 5.7.8`, `account earmark in EARMARK_MAIL_CONFIG
  (<path>)`; exactly two token requests and two connections; no `MAIL` verb.
- `test_direct_535_without_challenge_is_a_refusal`: `xoauth2_direct=True` behaves like the
  above (retry, then permanent).
- `test_xoauth2_4xx_is_transient_without_retry`: `xoauth2_reply="454 4.7.0 try later"`;
  `TransientError`, one token request, one connection.
- `test_cached_token_refused_first_then_new_one_works`: a send caches `tok-1`; the stub then
  refuses `tok-1`; the next send fetches `tok-2` and succeeds (covers a token revoked by
  another fetch, 5.4).
- `test_retry_uses_the_same_budget`: SMTP timeout 1.0 s, the first session's refusal arrives
  after the token stub stalls ~0.8 s; the send fails transiently within 2 s, naming
  `EARMARK_SMTP_TIMEOUT_S`, and never exceeds the budget by more than 1 s.
- `test_check_login_xoauth2_sends_no_mail`: `LoginReport(xoauth2=True,
  token_expires_in_s=28800)`, no `MAIL`, `RCPT` or `DATA`, last verb `QUIT`.

### 6.3 Brief: the token response rules (`tests/test_oauth.py`)

- `test_parse_expires_in` (parametrized): `3600`, `"3600"`, `"03600"`, `1`, `31536000` →
  the integer; `0`, `-5`, `31536001`, `3600.0`, `"3600.0"`, `" 3600"`, `"+3600"`, `"３６００"`,
  `"12345678901"`, `True`, `None`, missing → `None`.
- `test_parse_token_type` : `"Bearer"`, `"bearer"`, `"BEARER"` accepted; `"mac"`, `""`,
  missing, `1` → `TokenResponseError("token_type is not bearer")`.
- `test_parse_access_token`: missing, `""`, `123`, `"a b"`, `"a\x01b"`, `"a\nb"`, `"é"` →
  refused with the named reason; a 2 KB `[A-Za-z0-9._-]` token accepted.
- `test_parse_body_shape`: `b"not json"`, `b"[]"`, `b'"x"'`, a 2000-deep nested array →
  refused; extra fields and a `refresh_token` ignored (the result has no refresh token).
- `test_status_200_needed` (parametrized over 201, 204): `PermanentError` "not 200".
- `test_400_401_403_are_permanent_and_name_file_and_account`: message has the host, the HTTP
  code, `account earmark in EARMARK_MAIL_CONFIG (<path>)`; the stub's error body (which
  contains `SECRET-SENTINEL-5d1c` and `REPLY-SENTINEL`) is not in the message.
- `test_5xx_408_429_are_transient` (500, 502, 503, 408, 429).
- `test_other_4xx_is_permanent` (404, 405).
- `test_redirect_is_not_followed` (301, 302, 307, 308 with `Location:
  https://smtp.test/elsewhere`): `PermanentError` naming the redirect; `len(stub.requests) ==
  1` and `stub.connections == 1`.
- `test_size_cap`: a body of exactly 64 KiB (a valid JSON object padded with spaces) is
  accepted; 64 KiB + 1 refused (with `Content-Length`, and chunked).
- `test_token_endpoint_certificate_is_verified`: `context_factory=DEFAULT_CONTEXT_FACTORY`
  (system trust) → `PermanentError` "did not verify", naming `provider.oauth_token_url`.
- `test_network_error_is_transient`: a socket factory raising `ConnectionRefusedError` →
  `TransientError` `(ConnectionRefusedError)`; a stub that hangs up after the request →
  `TransientError` (`RemoteDisconnected`).
- `test_token_timeout_is_transient_and_bounded`: a stalling stub with `TOKEN_TIMEOUT_S`
  monkeypatched to 0.5 and a 5 s budget → `TransientError` "did not answer within 0.5 s"
  (the message formats the constant) in under 2 s; and with a 0.5 s budget, the
  `EARMARK_SMTP_TIMEOUT_S` message.
- `test_dripping_token_endpoint_is_cut_off`: `drip_s=0.2` over a 200 reply, budget 0.6 s →
  transient within 2 s (the watchdog, not per-read timeouts).
- `test_secret_is_read_at_every_fetch`: rewrite the secret file between two fetches; the
  second request's Basic header carries the new secret.
- `test_secret_unreadable_at_fetch_is_permanent`: chmod the secret 0644 after build → the
  fetch raises `PermanentError` naming the file and the mode rule, and makes no request.
- `test_source_has_no_debug_or_redirect_follow`: `oauth.py` contains no `set_debuglevel`,
  `set_tunnel`, `urllib.request`, `httpx2` (extends the existing source scan in
  `test_smtp.py::test_source_never_sets_debuglevel_or_makes_msgid`, which already globs
  `mail/*.py`; add the three new file names to its `>=` set).

### 6.4 Brief: the mail file and secret file rules, and the conflicting settings

`tests/test_mailfile.py`, each test asserting the `ConfigError` line names the file path and
the key path (or the secret file's path), and contains none of the marked values written in
the files (`SECRET-SENTINEL-5d1c`, `client-0f9a`, the token URL's path):

- `test_valid_file_with_unknown_keys_loads` (every field of `MailAccount`; `implicit` maps to
  `tls`; a query in the token URL is kept in `token_target`; port 443 default).
- `test_mail_file_unreadable_kinds`: missing (`ENOENT`), a directory, a FIFO (does not block),
  not JSON, a BOM, a JSON array, over 1 MiB, group-writable 0664, other-writable 0646.
- `test_version` (parametrized: missing, `2`, `"1"`, `true`, `1.0`).
- `test_provider_keys` (parametrized over each provider rule of 5.2: host missing/with a
  scheme/with a space; port missing/0/65536/"587"/true; security missing/"tls"/"STARTTLS";
  token URL missing/null/`http://`/no host/userinfo/fragment/non-ASCII host/not a string;
  scope `""`, with `"`, with `\t`, 1025 characters).
- `test_scope_null_or_missing_means_no_scope`.
- `test_account_keys` (accounts missing/not an object; the account absent, the message not
  naming `other`; the account not an object; address missing/invalid; from_name 65
  characters, `"a​b"`, `"a\nb"`, `"=?utf-8?q?x?="`, `5`; auth missing; method missing,
  `"password"`, `"XOAUTH2"`; client_id missing, `""`, `"a:b"`, `"a b"`, `"é"`, 1025
  characters; client_secret_file missing, relative, `7`).
- `test_from_name_blank_or_null_is_none`.
- `test_secret_file_rules` (parametrized): missing, a directory, 0640, 0604, 0644 refused;
  0600, 0400 accepted; a symlink to a 0600 file accepted.
- `test_secret_content_rules` (parametrized over bytes): `b""`, `b"\n"`, `b"\r\n"` → empty;
  `b"s\n"`, `b"s\r\n"`, `b"s"`, `b" s "` → `"s"`, `"s"`, `"s"`, `" s "`; `b"s\n\n"`, `b"s\r"`,
  `b"a\nb"`, `b"a\rb"`, `b"a\x00b"` → the one-line rule; 8192 bytes accepted; 8192 bytes plus
  `b"\n"` and 8193 bytes refused; `b"\xff"` → not UTF-8.
- `test_loader_never_writes`: the mail file's and secret's bytes, mode and mtime are
  unchanged after load, and no other file appears in their directory.

`tests/test_config.py`:

- `test_xoauth2_refuses_each_smtp_setting` (parametrized over the six, set through
  `monkeypatch.setenv` and also through a `.env` file): `ConfigError.errors` contains exactly
  `f"{name}: must not be set with EARMARK_SMTP_AUTH=xoauth2; ..."`.
- `test_xoauth2_reports_every_conflict_at_once`.
- `test_xoauth2_needs_mail_config_and_account` (each missing named; both).
- `test_mail_settings_refused_with_password`.
- `test_mail_config_must_be_absolute`; `test_mail_account_pattern`.
- `test_smtp_auth_values` (`XOAUTH2` lower-cased; `oauth` refused naming `EARMARK_SMTP_AUTH`).
- `test_empty_smtp_variable_is_not_a_conflict` (`EARMARK_SMTP_HOST=` with xoauth2 loads).
- `test_settings_load_reads_no_mail_file`: with `mail_config` pointing at a missing file,
  `load_settings` succeeds (the file is read by the mailer's builder, 8.1), and
  `build_smtp_mailer` then raises the `ConfigError`.

### 6.5 Brief: "A server without `XOAUTH2` fails before any credential is sent."

- `test_server_without_xoauth2_fails_before_any_credential` (both security modes, SMTP stub
  `auth_mechanisms="PLAIN LOGIN"`): `PermanentError` "does not offer AUTH XOAUTH2", naming
  the mail file; `token_stub.requests == []` (no secret sent to the token endpoint either);
  no `AUTH` verb at the SMTP stub; the message does not contain `PLAIN` (server text).
- `test_server_without_auth_fails_before_any_credential` (`auth_mechanisms=None`): the
  "does not offer AUTH over TLS" message with the mail-file hint; no token request.
- `test_no_starttls_hint_names_the_mail_file` and
  `test_untrusted_smtp_certificate_hint_names_the_mail_file` (5.7); no token request.

### 6.6 Brief: no message, log line, job error or doctor output contains the secret, the token or the initial response

`tests/test_leaks.py::test_xoauth2_secrets_never_leak`, modelled on
`test_smtp_password_never_leaks`:

- Marked values: secret `CLIENT-SECRET-SENTINEL-2b7e`, tokens `ACCESS-TOKEN-SENTINEL-9c41`
  and `ACCESS-TOKEN-SENTINEL-77aa`, and the two initial responses computed from them.
- The token stub's 400 body and a 200 body both contain the secret; the SMTP stub refuses
  every token and echoes it (`{token}`) and `REPLY_SENTINEL`.
- Drive: (1) a worker job through `make_env` with the xoauth2 `SmtpMailer` (DEBUG logging via
  `log_stream`): it fails permanently after the retry; (2) a second job with the token stub
  answering 400: fails permanently; (3) `run_doctor` offline and online with `Probes(
  smtp_socket_factory=..., smtp_context_factory=trusted_test_context,
  oauth_socket_factory=...)`; (4) `earmark config` via `CliRunner` with the xoauth2
  environment; (5) the pushes from the fake notifier.
- Assert none of the marked values, their base64 forms or `REPLY_SENTINEL` is in the log,
  either `job.error`, `repr(job)`, the config output, any doctor detail, or any push; assert
  the stubs did receive them (the test is not vacuous); assert `"EARMARK_MAIL_CONFIG"` is in
  the 400 job's error.
- Plus, in `tests/test_mailfile.py`, every refusal message is searched for
  `SECRET-SENTINEL-5d1c` (6.4).

### 6.7 Brief: doctor reports the offline checks, and `--online` runs against the fakes (`tests/test_doctor.py`)

- `test_mail_check_xoauth2_ok`: detail exactly `smtp to smtp.test:587 (starttls), XOAUTH2 as
  e…@example.org (account earmark in <path>), token from smtp.test, timeout 60 s`.
- `test_mail_check_xoauth2_fails_on_the_files` (a bad mode on the secret, a missing account):
  `FAIL` with the `ConfigError` line; nothing else in the run fails because of it.
- `test_mail_check_offline_makes_no_connection`: offline doctor with socket factories that
  raise `AssertionError`.
- `test_online_smtp_xoauth2_ok`: against both stubs; detail
  `smtp.test:587: TLSv1.3, XOAUTH2 login accepted with a token from smtp.test (expires in
  28800 s), nothing sent`; the SMTP stub saw no `MAIL`, `RCPT`, `DATA`.
- `test_online_smtp_xoauth2_used_once_wording` (no `expires_in`).
- `test_online_smtp_xoauth2_token_failure` (401 from the token stub): `FAIL` naming the
  account; the SMTP stub saw no `AUTH`.
- `test_online_smtp_skipped_when_mail_check_failed` for xoauth2.

### 6.8 Criteria this plan adds

- **Display name** (`tests/test_message.py`):
  `test_from_header_with_display_name` (`From: earmark <earmark@example.org>`, the header
  order unchanged), `test_hostile_display_name_yields_one_address` (the 2.3 example; parsed
  with `email.policy.default`, `msg["From"].addresses` has one `Address` whose `addr_spec` is
  the sender), `test_non_ascii_display_name_is_encoded`, `test_no_name_is_todays_header`.
  `tests/test_smtp_xoauth2.py::test_delivered_message_carries_the_display_name` through the
  runner (`sender_name` flows from the mail file to the delivered bytes).
- **Factory** (`tests/test_factory.py::test_xoauth2_builds_smtp_mailer`): `build_backends`
  with xoauth2 settings gives an `SmtpMailer` whose `sender` is the account address and
  `sender_name` is `earmark`, makes no connection, and logs the 4.5 line;
  `test_xoauth2_bad_files_stop_the_worker`: `build_worker` raises `ConfigError` naming the
  file.
- **CLI** (`tests/test_cli.py::test_worker_exits_2_on_a_bad_mail_file`): `earmark worker
  --once` exits 2 and prints the line.
- **Options invariant** (`tests/test_smtp.py::test_options_need_exactly_one_mode`).
- **Docs** (`tests/test_docs.py`):
  - `test_deploy_doc_xoauth2_section`: section 8 contains `EARMARK_SMTP_AUTH`,
    `EARMARK_MAIL_CONFIG`, `EARMARK_MAIL_ACCOUNT`, `XOAUTH2`, `client_secret_file`, `0600`,
    `0400`, `mail.json`, `mail status`, `receive_from`, `dmarc=pass`, and a sentence that
    earmark's account must never be added to the router's own `mail.json`.
  - `test_deploy_doc_mail_file_example_loads`: the JSON fence after `<!-- mail-file-example
    -->` parses; with its `client_secret_file` replaced by a 0600 file under `tmp_path`, it
    passes `load_mail_account` for the account named in the doc's
    `EARMARK_MAIL_ACCOUNT=` line.
  - `test_deploy_doc_xoauth2_override`: the YAML fence after `<!-- xoauth2-override -->`
    (loaded with `_compose_loader()`) gives `services.worker.volumes` of two `type: bind`
    entries with `read_only: true` and `target == source`, absolute; no `api` service entry.
  - `test_env_example_has_the_xoauth2_settings` (`tests/test_config.py`): the three names,
    `EARMARK_SMTP_SECURITY` as a comment.
  - `test_runbook_phase_5_covers_xoauth2`: phase 5 mentions `EARMARK_SMTP_AUTH=xoauth2`,
    `mail status` and the doctor `XOAUTH2 login accepted` line.
  - `CLAUDE.md` names the client secret, the access token and the initial response in its
    secret rule (a needle test alongside the existing CLAUDE.md checks).
  - `PLANS` gains `"docs/steps/38-mail-xoauth2.md"`, so the placeholder scan covers this plan;
    `docs/deploy.md`, `docs/runbook-spark.md`, `README.md`, `CLAUDE.md` and
    `docs/ARCHITECTURE.md` are already scanned.

### 6.9 Existing tests that must change (and why it is not loosening)

- `test_docs.py::test_deploy_doc_mail_section`: `len(names) == 7` becomes `== 8` (the new
  `smtp_auth` field is a real `smtp_*` setting and is then required in the section too).
- `test_smtp.py::test_source_never_sets_debuglevel_or_makes_msgid`: the expected file set
  grows by `net.py`, `mailfile.py`, `oauth.py` (more files scanned, not fewer).
- `tests/v1_env.py`, `tests/test_delivery.py` (line 252), `tests/test_worker.py`
  (`_SignalingSender`): add `sender_name: str | None = None` (or a property) so they still
  satisfy the `Mailer` protocol under mypy. No assertion changes.
- Any test that imports `smtp._Deadline` or `smtp._raw_socket` (none found by grep today):
  import from `earmark.mail.net`.

## 7. Verification

### 7.1 The gate

```bash
make check
```

### 7.2 Focused runs

```bash
uv run pytest tests/test_mailfile.py tests/test_oauth.py tests/test_smtp_xoauth2.py -q
uv run pytest tests/test_smtp.py tests/test_message.py tests/test_delivery.py tests/test_contract_samples.py -q
uv run pytest tests/test_config.py -k "xoauth2 or mail_ or smtp_auth or env_example" -q
uv run pytest tests/test_doctor.py -k "mail or smtp" -q
uv run pytest tests/test_leaks.py -k "xoauth2 or smtp" -q
uv run pytest tests/test_docs.py -k "deploy_doc or runbook or placeholders or readme_settings" -q
uv run pytest tests/test_deploy.py -k "stop_grace or compose" -q
git diff --stat -- contract/                 # empty: no contract or sample change
grep -rn "set_debuglevel\|urllib.request\|import httpx2" src/earmark/mail/   # empty
grep -rn "smtp.auth(\|\.login(" src/earmark/mail/smtp.py   # only the password-mode login() call
```

The verifier should also read `oauth.py` and check by eye that the response body and the SMTP
reply text never reach a message, and that `get_secret_value()` on the token and initial
response appears only where they are sent.

### 7.3 Live smoke (the operator, on the Spark and the PKA host; not run in this sandbox)

No live test is added: the sandbox may not call the provider. After the switch:

1. `docker compose run --rm worker doctor`: `ok mail smtp to <host>:587 (starttls), XOAUTH2
   as e…@example.org (account earmark in /etc/earmark/mail.json), token from <host>, ...`.
2. `docker compose run --rm worker doctor --online`: `ok smtp ...: TLSv1.3, XOAUTH2 login
   accepted with a token from <host> (expires in 28800 s), nothing sent`.
3. A real delivery (runbook phase 5 step 4), then on the PKA host the router's `mail status`
   shows earmark's message as delivered (DMARC passed for a `receive_from` sender).

## 8. Deviations

### 8.1 The file checks run at mailer build, not at every settings load

The brief says "Settings load checks `version == 1`, the account, ..., and the secret file's
path, type and mode". `Settings` is loaded by every command, including `earmark serve` and
`earmark config`, which never send mail. Checking files there would force the secret into
the API container and fail `serve` for a mail problem. So `Settings` does every check that
needs no file (4.1: conflicts, required pair, absolute path, account id), and
`SmtpOptions.from_settings` (called by the factory at worker startup and by doctor) loads and
checks both files, exactly where today's missing-`EARMARK_SMTP_*` `ConfigError` is raised.
The effect for the operator is the same: the worker refuses to start, naming the file, key
and rule.

### 8.2 The token request uses `http.client`, not `fetch.py` or httpx2

The brief asks the planner to choose and say why. Not `fetch.py`: it is for third-party URLs
(GET only, redirects followed, the public-address guard); the token URL is the operator's,
like the ntfy, ASR and SMTP endpoints, which have their own clients. Not httpx2: it cannot
bound a whole request, and the whole send must fit the worker's stop grace (2.7, 5.5).
`http.client` on earmark's own socket shares the SMTP mailer's watchdog, socket factory and
TLS context factory, and follows no redirects, reads no proxy variables and keeps no cookies
by construction. No dependency is added.

### 8.3 One budget for the token, the session and the retry

The brief gives the token request a 30 s timeout and the mailer a retry; it does not say how
they add up. They share `EARMARK_SMTP_TIMEOUT_S` (5.5), keeping the pinned stop-grace bound.

### 8.4 A mail file writable by group or others is refused

Not a router rule. The mail file chooses the token URL and the secret file's path, so
whoever can write it can send the client secret anywhere. Mode 0644 or stricter is required;
0600 is what the docs show.

### 8.5 An `access_token` outside printable ASCII is refused

Not a router rule. A token with a control character would break the `\x01`-separated
initial response or the SMTP line; refusing is safer than sending it. Provider tokens are
base64url or JWT text, so this should never trigger.

### 8.6 The mounts are a documented `compose.override.yaml`, not `compose.yaml`

The brief allows either. The paths are the operator's host paths, so they cannot be fixed in
`compose.yaml`, and a variable-driven mount would break every password-mode deployment.
`compose.yaml` and `test_compose_shared_data` stay as they are; the override example is
tested from the doc, like the CPU-worker override.

### 8.7 Other small choices

- Basic credentials are `base64(client_id ":" secret)` without form-urlencoding first, as the
  router does (RFC 6749 section 2.3.1 would encode them first). The `client_id` is limited to
  printable ASCII without `:`, so only the secret could differ, and the router's behaviour is
  the one known to work with the provider.
- A 2xx other than 200, a 403, and any 4xx other than 408/429 are permanent; the brief names
  only 400 and 401.
- The client secret is re-read at each token request (5.3); a bad secret file at runtime is a
  permanent job error naming the file and rule.
- `EARMARK_MAIL_CONFIG`/`ACCOUNT` are refused with `password` (4.1).
- `.env.example` comments out `EARMARK_SMTP_SECURITY=starttls` (2.5).
- `from_name` is optional in earmark's reading (missing, `null` or blank means no display
  name).

### 8.8 No change to the mail contract

The From display name is outside the contract (2.3); no version bump, no sample change.

### 8.9 Not a deviation, but stated: the stubs are socketpairs

The brief says "on unix sockets". Both stubs serve a `socket.socketpair()`, which is AF_UNIX
on Linux and allowed by `--allow-unix-socket`, exactly as the existing SMTP stub does. TLS runs
over them with the test certificate.

### 8.10 `docs/ARCHITECTURE.md` changes made by this plan

- "Module layout", `mail/`: `net.py`, `mailfile.py`, `oauth.py` (step 38).
- "Delivering", SMTP: the `EARMARK_SMTP_AUTH` modes, the mail file, the token, the XOAUTH2
  exchange, the retry, the budget, the display name; failure classes for the token endpoint.
- "Doctor": the `mail` and `smtp` details for XOAUTH2; `Probes.oauth_socket_factory`.
- "Configuration": rows for `SMTP_AUTH`, `MAIL_CONFIG`, `MAIL_ACCOUNT`; the `SMTP_*` rows say
  they are for `password` and refused with `xoauth2`.
- "Security": the token endpoint as the fifth operator endpoint (its client and rules); the
  two files; the secret list gains the client secret, the token and the initial response.

## 9. Out of scope

- Any grant other than client credentials; refresh tokens; OAUTHBEARER; XOAUTH2 for IMAP (earmark
  reads no mail).
- Reading the router's own `mail.json`, or plain `EARMARK_*` settings for the OAuth client
  (options B and C, not chosen).
- A display name in password mode (`EARMARK_SMTP_FROM_NAME`): not asked for.
- Writing, creating or rotating the mail file or the secret; persisting a token.
- Adding the mounted secret to the log redactor's list (5.9 explains why the rule holds
  without it).
- A send-rate cap (Backlog).
- Any change to the mail contract, the receiving skill, the plugin or the `/v1` API.
