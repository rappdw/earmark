"""The ``--online`` doctor checks: reachability only, read-only, and free.

Every HTTP client here follows the rules of ``notify.ntfy`` (no redirects, no proxy
variables, no cookies, a capped response, host-only messages). Nothing is published,
downloaded, or billed.
"""

import json
from collections.abc import Sequence
from typing import Final

import httpx2
from pydantic import SecretStr

from earmark.api_client import transport_error_message
from earmark.config import Settings
from earmark.doctor import Probes
from earmark.doctor.checks import OfflineChecks, collapse, guarded
from earmark.doctor.report import CheckResult, doctor_secrets
from earmark.endpoint import error_detail, host_label
from earmark.errors import EarmarkError
from earmark.fetch import USER_AGENT, BlockedAddressError, GuardedFetcher
from earmark.mail.smtp import DEFAULT_CONTEXT_FACTORY, SmtpMailer, SmtpOptions
from earmark.notify.ntfy import NtfyAuthError, NtfyClient, NtfyOptions
from earmark.resolve.itunes import LOOKUP_URL
from earmark.summarize._parse import clean_version, positive_int
from earmark.summarize.http import LocalEndpoint, Reply
from earmark.summarize.ollama import check_version
from earmark.summarize.openai_compat import LLAMA_NO_CONTEXT
from earmark.summarize.options import (
    SERVER_BACKENDS,
    LlmOptions,
    ollama_model_ref,
    parse_ollama_source,
)

MAX_BODY_BYTES: Final = 64 * 1024
MAX_LISTED_MODELS: Final = 5
MAX_MODEL_CHARS: Final = 100
OFFLINE_FAILED: Final = "offline check failed"
ALLOW_PRIVATE_HINT: Final = (
    "; if a filtering DNS resolver or the sandbox answers private addresses, "
    "see EARMARK_ALLOW_PRIVATE_FETCH"
)


def _timeout(timeout_s: float) -> httpx2.Timeout:
    return httpx2.Timeout(timeout_s, connect=min(5.0, timeout_s))


def probe_models(
    base_url: str,
    api_key: SecretStr | None,
    model: str,
    *,
    setting: str,  # "EARMARK_ASR", used in messages
    transport: httpx2.BaseTransport | None,
    timeout_s: float,
    secrets: Sequence[str],
) -> CheckResult:
    """``GET {base_url}/models``; never raises."""
    name = "asr server"
    host = host_label(base_url)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    secret_list = list(secrets)
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key.get_secret_value()}"
        secret_list.append(api_key.get_secret_value())
    status = 0
    content_type: str | None = None
    body = b""
    try:
        with (
            httpx2.Client(
                transport=transport or httpx2.HTTPTransport(),
                trust_env=False,
                follow_redirects=False,
                timeout=_timeout(timeout_s),
            ) as client,
            client.stream("GET", f"{base_url}/models", headers=headers) as response,
        ):
            status = response.status_code
            content_type = response.headers.get("Content-Type")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_BODY_BYTES:
                    break
            body = b"".join(chunks)[:MAX_BODY_BYTES]
    except httpx2.TimeoutException:
        return CheckResult(name, "fail", f"{host} did not answer within {timeout_s:g} s")
    except (httpx2.TransportError, httpx2.DecodingError) as exc:
        return CheckResult(name, "fail", f"could not reach {host}: {type(exc).__name__}")
    except httpx2.InvalidURL:
        return CheckResult(name, "fail", f"invalid {setting}_BASE_URL")
    if 300 <= status < 400:
        return CheckResult(
            name,
            "fail",
            f"{host} answered with a redirect (HTTP {status}); redirects are not "
            f"followed, check {setting}_BASE_URL",
        )
    if status in (401, 403):
        return CheckResult(
            name, "fail", f"{host} refused the request: HTTP {status} (check {setting}_API_KEY)"
        )
    if status == 404:
        return CheckResult(
            name,
            "warn",
            f"{host} is reachable but has no /models endpoint; cannot check {setting}_MODEL",
        )
    if status != 200:
        detail = error_detail(body, content_type, secret_list)
        return CheckResult(
            name, "fail", f"{host} answered HTTP {status}" + (f": {detail}" if detail else "")
        )
    ids = _model_ids(body)
    if ids is None:
        return CheckResult(name, "warn", f"{host} answered, but not with a model list")
    if model in ids:
        return CheckResult(name, "ok", f"{host} serves model {model}")
    shown = ", ".join(collapse(i)[:MAX_MODEL_CHARS] for i in ids[:MAX_LISTED_MODELS])
    return CheckResult(name, "warn", f"{host} does not list model {model} (it lists: {shown})")


def _model_ids(body: bytes) -> list[str] | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    listed = data.get("data") if isinstance(data, dict) else None
    if not isinstance(listed, list):
        return None
    ids: list[str] = []
    for entry in listed:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            return None
        ids.append(entry["id"])
    return ids


def _by_name(results: Sequence[CheckResult], name: str) -> CheckResult | None:
    return next((r for r in results if r.name == name), None)


def _needs_ok(results: Sequence[CheckResult], needs: str) -> bool:
    found = _by_name(results, needs)
    return found is not None and found.status != "fail"


def run_online(
    settings: Settings,
    probes: Probes,
    offline: Sequence[CheckResult],
    checks: OfflineChecks,
) -> list[CheckResult]:
    s = settings
    secrets = doctor_secrets(s)
    results: list[CheckResult] = []

    def skipped(name: str) -> CheckResult:
        return CheckResult(name, "skip", OFFLINE_FAILED)

    if s.resolver_backend == "apple":
        results.append(
            guarded("apple lookup", lambda: apple_lookup(s, probes))
            if _needs_ok(offline, "resolver")
            else skipped("apple lookup")
        )
    if s.asr_backend == "remote":
        if _needs_ok(offline, "asr") and s.asr_base_url is not None:
            base = s.asr_base_url
            results.append(
                guarded(
                    "asr server",
                    lambda: probe_models(
                        base,
                        s.asr_api_key,
                        s.asr_model,
                        setting="EARMARK_ASR",
                        transport=probes.http_transport,
                        timeout_s=probes.timeout_s,
                        secrets=secrets,
                    ),
                )
            )
        else:
            results.append(skipped("asr server"))
    if s.mail_backend == "smtp":
        results.append(
            guarded("smtp", lambda: smtp_login(s, probes))
            if _needs_ok(offline, "mail")
            else skipped("smtp")
        )
    if s.notify_backend == "ntfy" and s.ntfy_url is not None:
        if _needs_ok(offline, "notify"):
            server, token = ntfy_checks(s, probes)
            results.append(server)
            if token is not None:
                results.append(token)
        else:
            results.append(skipped("ntfy server"))
    if s.llm_backend in SERVER_BACKENDS:
        results.append(
            guarded("llm server", lambda: llm_server(s, probes))
            if _needs_ok(offline, "llm")
            else skipped("llm server")
        )
    if s.api_url is not None:
        results.append(
            guarded("api server", lambda: api_health(s, probes))
            if _needs_ok(offline, "client mode")
            else skipped("api server")
        )
    return results


# -- the model server --------------------------------------------------------------------

LLM_SERVER: Final = "llm server"
LLAMA_RESERVE_TOKENS: Final = 4096
CHARS_PER_TOKEN: Final = 4
SAFETENSORS_WARNING: Final = (
    "the model is in safetensors format (Ollama's MLX runner), whose limit is the model's own "
    "context, not num_ctx; a summary that uses more than EARMARK_LLM_CONTEXT_TOKENS fails"
)


def _dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _finish(text: str, warnings: Sequence[str]) -> CheckResult:
    if warnings:
        return CheckResult(LLM_SERVER, "warn", "; ".join([text, *warnings]))
    return CheckResult(LLM_SERVER, "ok", text)


def _cap_warning(options: LlmOptions, context: int | None) -> list[str]:
    if context is None:
        return []
    chars = options.max_transcript_chars
    if chars // CHARS_PER_TOKEN + options.max_output_tokens <= context:
        return []
    return [
        f"a transcript at the cap (EARMARK_LLM_MAX_TRANSCRIPT_CHARS, about "
        f"{chars // CHARS_PER_TOKEN} tokens at {CHARS_PER_TOKEN} characters a token) and "
        f"EARMARK_LLM_MAX_OUTPUT_TOKENS ({options.max_output_tokens}) may not fit the "
        f"{context}-token context"
    ]


def _ok_reply(endpoint: LocalEndpoint, reply: Reply) -> Reply:
    if not 200 <= reply.status < 300:
        raise endpoint.failure(reply)
    return reply


def llm_server(settings: Settings, probes: Probes) -> CheckResult:
    """Ask the model server for its version and context. Sends no prompt; never raises an
    EarmarkError."""
    options = LlmOptions.from_settings(settings)
    endpoint = LocalEndpoint(options, transport=probes.llm_transport, timeout_s=probes.timeout_s)
    try:
        if options.backend == "ollama":
            return _ollama_server(options, endpoint)
        if options.backend == "llama_cpp":
            return _llama_server(options, endpoint)
        return _vllm_server(options, endpoint)
    except EarmarkError as exc:
        return CheckResult(LLM_SERVER, "fail", exc.message)
    finally:
        endpoint.close()


def _ollama_server(options: LlmOptions, endpoint: LocalEndpoint) -> CheckResult:
    host, model = options.host, options.model
    version_reply = endpoint.get("/api/version")
    check_version(endpoint, version_reply)
    version = clean_version(_dict(version_reply.data).get("version"))
    shown = ollama_model_ref(model)
    show = endpoint.post("/api/show", {"model": shown})
    if show.status == 404:
        return CheckResult(
            LLM_SERVER,
            "fail",
            f"{host} has no local model {model}; pull it with ollama pull {model} "
            "(a cloud model is refused)",
        )
    data = _dict(_ok_reply(endpoint, show).data)
    info = _dict(data.get("model_info"))
    details = _dict(data.get("details"))
    architecture = info.get("general.architecture")
    training = (
        positive_int(info.get(f"{architecture}.context_length"))
        if isinstance(architecture, str)
        else None
    ) or positive_int(details.get("context_length"))
    loaded = _loaded_context(endpoint, model)
    if loaded is None:
        state = "load state unknown"
    elif loaded == 0:
        state = "not loaded now"
    else:
        state = f"loaded with context {loaded}"
    known = "unknown" if training is None else str(training)
    text = (
        f"Ollama {version} at {host}: {model} is a local model, training context {known}, {state}"
    )
    warnings: list[str] = []
    asked = options.context_tokens
    effective = asked
    if asked is not None and training is not None and asked > training:
        warnings.append(
            f"EARMARK_LLM_CONTEXT_TOKENS ({asked}) is more than the model's training context "
            f"({training}), so Ollama uses {training}"
        )
        effective = training
    if details.get("format") == "safetensors":
        warnings.append(SAFETENSORS_WARNING)
    warnings.extend(_cap_warning(options, effective))
    return _finish(text, warnings)


def _loaded_context(endpoint: LocalEndpoint, model: str) -> int | None:
    """The loaded context of the model, 0 when it is not loaded, None when unknown."""
    try:
        reply = endpoint.get("/api/ps")
    except EarmarkError:
        return None
    if not 200 <= reply.status < 300:
        return None
    listed = _dict(reply.data).get("models")
    if not isinstance(listed, list):
        return None
    name = parse_ollama_source(model)[0]
    wanted = {name}
    if ":" not in name.rpartition("/")[2]:
        wanted.add(f"{name}:latest")
    for entry in listed:
        item = _dict(entry)
        if item.get("name") in wanted or item.get("model") in wanted:
            return positive_int(item.get("context_length"))
    return 0


def _llama_server(options: LlmOptions, endpoint: LocalEndpoint) -> CheckResult:
    host = options.host
    data = _dict(_ok_reply(endpoint, endpoint.get("/props")).data)
    n_ctx = positive_int(_dict(data.get("default_generation_settings")).get("n_ctx"))
    if n_ctx is None:
        return CheckResult(LLM_SERVER, "fail", LLAMA_NO_CONTEXT.format(host=host))
    slots = positive_int(data.get("total_slots"))
    known = "unknown" if slots is None else str(slots)
    text = f"llama-server at {host}: context {n_ctx} tokens per slot, {known} slot(s)"
    warnings: list[str] = []
    if n_ctx < options.max_output_tokens + LLAMA_RESERVE_TOKENS:
        warnings.append(
            f"that leaves less than {LLAMA_RESERVE_TOKENS} tokens for the transcript and "
            "instructions after EARMARK_LLM_MAX_OUTPUT_TOKENS"
        )
    if slots is not None and slots > 1:
        warnings.append("run it with -np 1, so one request has the whole context")
    warnings.extend(_cap_warning(options, n_ctx))
    return _finish(text, warnings)


def _vllm_server(options: LlmOptions, endpoint: LocalEndpoint) -> CheckResult:
    host, model = options.host, options.model
    version = "version unknown"
    try:
        reply = endpoint.get("/version")
        if 200 <= reply.status < 300:
            found = clean_version(_dict(reply.data).get("version"))
            if found != "unknown":
                version = found
    except EarmarkError:
        pass
    listed = _dict(_ok_reply(endpoint, endpoint.get("/v1/models")).data).get("data")
    entries = [_dict(e) for e in listed] if isinstance(listed, list) else []
    ids = [e["id"] for e in entries if isinstance(e.get("id"), str)]
    mine = next((e for e in entries if e.get("id") == model), None)
    limit = positive_int(mine.get("max_model_len")) if mine is not None else None
    known = "unknown" if limit is None else str(limit)
    text = f"vLLM {version} at {host}: {model}, max_model_len {known}"
    warnings: list[str] = []
    if mine is None:
        shown = ", ".join(collapse(i)[:MAX_MODEL_CHARS] for i in ids[:MAX_LISTED_MODELS])
        warnings.append(f"{host} does not list model {model} (it lists: {shown})")
    warnings.extend(_cap_warning(options, limit))
    return _finish(text, warnings)


def api_health(settings: Settings, probes: Probes) -> CheckResult:
    """``GET {api_url}/healthz``, without the token; never raises."""
    name = "api server"
    api_url = settings.api_url
    if api_url is None:  # the caller checked EARMARK_API_URL
        return CheckResult(name, "warn", "EARMARK_API_URL is not set")
    host = host_label(api_url)
    status = 0
    body = b""
    try:
        with (
            httpx2.Client(
                transport=probes.http_transport or httpx2.HTTPTransport(),
                trust_env=False,
                follow_redirects=False,
                timeout=_timeout(probes.timeout_s),
            ) as client,
            client.stream(
                "GET", f"{api_url}/healthz", headers={"User-Agent": USER_AGENT}
            ) as response,
        ):
            status = response.status_code
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_BODY_BYTES:
                    break
            body = b"".join(chunks)[:MAX_BODY_BYTES]
    except httpx2.HTTPError as exc:
        return CheckResult(name, "fail", transport_error_message(exc, host, probes.timeout_s))
    if 300 <= status < 400:
        return CheckResult(
            name,
            "fail",
            f"{host} answered with a redirect (HTTP {status}); redirects are not "
            "followed, check EARMARK_API_URL",
        )
    if status != 200:
        return CheckResult(name, "fail", f"{host} answered HTTP {status} on /healthz")
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("status") == "ok":
        return CheckResult(name, "ok", f"{host} answers /healthz")
    return CheckResult(name, "warn", f"{host} answered /healthz, but not as earmark does")


def smtp_login(settings: Settings, probes: Probes) -> CheckResult:
    """Log in to the SMTP server and quit. Sends no MAIL, RCPT or DATA."""
    name = "smtp"
    options = SmtpOptions.from_settings(settings)
    mailer = SmtpMailer(
        options,
        socket_factory=probes.smtp_socket_factory,
        context_factory=probes.smtp_context_factory or DEFAULT_CONTEXT_FACTORY,
        token_socket_factory=probes.oauth_socket_factory,
    )
    try:
        report = mailer.check_login(timeout_s=min(probes.timeout_s, options.timeout_s))
    except EarmarkError as exc:
        return CheckResult(name, "fail", exc.message)
    if options.oauth is not None:
        expiry = (
            "no expiry given, used once"
            if report.token_expires_in_s is None
            else f"expires in {report.token_expires_in_s} s"
        )
        return CheckResult(
            name,
            "ok",
            f"{options.host}:{options.port}: {report.tls_version}, XOAUTH2 login accepted "
            f"with a token from {options.oauth.token_host} ({expiry}), nothing sent",
        )
    return CheckResult(
        name,
        "ok",
        f"{options.host}:{options.port}: {report.tls_version}, login accepted, nothing sent",
    )


def apple_lookup(settings: Settings, probes: Probes) -> CheckResult:
    name = "apple lookup"
    owned = probes.fetcher is None
    fetcher = probes.fetcher or GuardedFetcher(
        allow_private=settings.allow_private_fetch, timeout=_timeout(probes.timeout_s)
    )
    try:
        document = fetcher.get(
            LOOKUP_URL,
            params={"id": "1", "entity": "podcast"},
            max_bytes=MAX_BODY_BYTES,
            purpose="iTunes lookup",
            deadline_s=15.0,
        )
    except BlockedAddressError as exc:
        hint = ALLOW_PRIVATE_HINT
        if "EARMARK_ALLOW_PRIVATE_FETCH" in exc.message:
            hint = "; a filtering DNS resolver or the sandbox may be answering private addresses"
        return CheckResult(name, "fail", exc.message + hint)
    except EarmarkError as exc:
        return CheckResult(name, "fail", exc.message)
    finally:
        if owned:
            fetcher.close()
    try:
        data = json.loads(document.content)
    except ValueError:
        data = None
    if isinstance(data, dict) and "resultCount" in data:
        return CheckResult(name, "ok", "itunes.apple.com is reachable")
    return CheckResult(name, "warn", "itunes.apple.com answered, but not with the expected JSON")


def ntfy_checks(settings: Settings, probes: Probes) -> tuple[CheckResult, CheckResult | None]:
    options = NtfyOptions.from_settings(settings)
    if options is None:  # the caller checked EARMARK_NTFY_URL
        return CheckResult("ntfy server", "warn", "EARMARK_NTFY_URL is not set"), None
    host = options.host
    client = NtfyClient(options, transport=probes.http_transport, timeout_s=probes.timeout_s)
    try:
        server = guarded("ntfy server", lambda: _ntfy_server(client, host))
        token: CheckResult | None = None
        if options.token is not None and server.status != "fail":

            def account() -> CheckResult:
                try:
                    info = client.account()
                except NtfyAuthError:
                    return CheckResult(
                        "ntfy token", "fail", f"ntfy at {host} rejected EARMARK_NTFY_TOKEN"
                    )
                except EarmarkError as exc:
                    return CheckResult("ntfy token", "warn", exc.message)
                if info.messages_remaining == 0:
                    return CheckResult(
                        "ntfy token",
                        "warn",
                        "token accepted, but today's message quota is used up",
                    )
                return CheckResult("ntfy token", "ok", "token accepted")

            token = guarded("ntfy token", account)
        return server, token
    finally:
        client.close()


def _ntfy_server(client: NtfyClient, host: str) -> CheckResult:
    name = "ntfy server"
    try:
        health = client.health()
    except EarmarkError as exc:
        return CheckResult(name, "fail", exc.message)
    if health.status == 200 and health.healthy is True:
        return CheckResult(name, "ok", f"ntfy at {host} is reachable")
    if health.status == 503 or (health.status == 200 and health.healthy is False):
        return CheckResult(name, "warn", f"ntfy at {host} reports itself unhealthy")
    if health.status == 404:
        return CheckResult(
            name,
            "warn",
            f"ntfy at {host} answered, but has no /v1/health (ntfy older than 2.x?)",
        )
    if health.status == 200:
        return CheckResult(name, "warn", f"ntfy at {host} answered, but not with a health report")
    return CheckResult(name, "warn", f"ntfy at {host} answered HTTP {health.status}")
