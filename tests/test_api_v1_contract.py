"""contract/api-v1.md: pinned by hash, and every example is a real response of the app."""

import hashlib
import json
import re

import pytest

from earmark.api import upload
from earmark.api.app import STORE_UNAVAILABLE_DETAIL
from earmark.api.auth import FORBIDDEN_DETAIL, UNAUTHORIZED_DETAIL
from earmark.api.v1 import API_V1_VERSION
from earmark.fetch import MIB, limit_text
from earmark.link_jobs import APPLE_SKIP_TEXTS, LINK_FAILURE_MESSAGES, LINK_JOB_TEXTS
from earmark.models import (
    LINK_FIELDS,
    MAX_INITIAL_PROMPT_CHARS,
    MAX_SUMMARY_INSTRUCTIONS_CHARS,
    WHISPER_LANGUAGES,
)
from earmark.resolve.apple import MESSAGES
from earmark.summarize.base import CONTEXT_PREFIX, NOT_CONFIGURED
from earmark.transcripts import JOB_NOT_FOUND, NOT_YET, NOT_YET_AT_STAGE, SKIPPED
from earmark.v1_jobs import (
    CALL_ONLY_MULTIPART,
    DELETE_FAILED,
    LINK_BODY_TOO_LARGE,
    LINK_MISSING_BODY,
    LINK_ONLY_JSON,
    NOT_A_SUMMARY,
    NOT_A_SUMMARY_CALL,
    NOT_A_TRANSCRIPTION,
    PURGED,
    STILL_ACTIVE,
    SUMMARIES_OFF,
    SUMMARY_BODY_TOO_LARGE,
    SUMMARY_DELETE_FAILED,
    SUMMARY_FAILED,
    SUMMARY_GONE,
    SUMMARY_MISSING_BODY,
    SUMMARY_NOT_YET,
    SUMMARY_NOT_YET_AT_STAGE,
    SUMMARY_ONLY_JSON,
    SUMMARY_PURGED,
    SUMMARY_SKIPPED,
    SUMMARY_UNREADABLE,
    TRANSCRIPT_TOO_LONG,
    V1_FAILED,
    V1_GONE,
    V1_ONLY_MULTIPART,
    V1_UNREADABLE,
)
from tests.api_v1_examples import (
    EXAMPLE_NAMES,
    STEP36_EXAMPLES,
    STEP37_EXAMPLES,
    STEP39_EXAMPLES,
    STEP40_EXAMPLES,
    STEP42_EXAMPLES,
    build_examples,
)
from tests.doc_helpers import between_markers, read_doc
from tests.test_docs import _assert_placeholders

# Version 1.4 (step 42) was 50cca8c13491d85e36ab7b46fa832907ffbcd4e03f355503232825a5931a7658.
# Version 1.0 (step 36) was 6823155ddaee3f08f01abb72735a7f3390f9a987a8ab619cf891dc9f3fab419d.
# Version 1.1 (step 37) was 89126dfad44ce1aa159548aa9226c3edac474f3c23c37d74c0afddb155ce9669.
# Version 1.2 (step 39) was 1a14de4af55ee21d324d6952901d902d218250399e32a1e25966c35aa3a8e8fe.
# Version 1.3 (step 40) was a1826e6ca0fdc874146da547ceb59b4494462f8bbee53edcc44ea0173a1bd0e6.
API_V1_SHA256 = "8ed162a416a3415d9b842241062055d7e15146dc2b3880bc7662c7875fefc5ba"


def _block() -> str:
    return between_markers(read_doc("contract/api-v1.md"), "api-v1").strip("\n") + "\n"


def test_api_v1_contract_is_pinned() -> None:
    assert hashlib.sha256(_block().encode("utf-8")).hexdigest() == API_V1_SHA256


def _example(name: str) -> tuple[str, str]:
    pattern = rf"<!-- api-v1-example:{re.escape(name)} -->\n\n```(\w+)\n(.*?)\n```"
    found = re.search(pattern, _block(), re.DOTALL)
    assert found is not None, name
    return found[1], found[2]


@pytest.fixture(scope="module")
def examples(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    monkeypatch = pytest.MonkeyPatch()
    try:
        return build_examples(tmp_path_factory.mktemp("examples"), monkeypatch)
    finally:
        monkeypatch.undo()


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_api_v1_example_matches(name: str, examples: dict[str, str]) -> None:
    kind, body = _example(name)
    if name in ("transcript-text", "call-transcript-text"):
        assert kind == "text"
        assert body + "\n" == examples[name]
    else:
        assert kind == "json"
        assert json.loads(body) == json.loads(examples[name])


def test_api_v1_examples_are_all_in_the_contract() -> None:
    named = set(re.findall(r"<!-- api-v1-example:([a-z-]+) -->", _block()))
    assert named == set(EXAMPLE_NAMES)


def _table_details() -> list[tuple[int, str]]:
    rows = re.findall(r"^\| (\d{3}) \| `(.+?)` \|", _section(10), re.MULTILINE)
    return [(int(status), detail) for status, detail in rows]


def _code_messages() -> set[str]:
    allowed = "file, initial_prompt, language"
    limit = limit_text(1024 * MIB)
    too_large = upload.too_large(1024 * MIB).detail.replace(limit, "<limit>")
    return {
        UNAUTHORIZED_DETAIL,
        FORBIDDEN_DETAIL,
        JOB_NOT_FOUND,
        NOT_YET.format(status="<status>"),
        NOT_YET_AT_STAGE.format(status="<status>", stage="<stage>"),
        V1_FAILED,
        SKIPPED,
        STILL_ACTIVE.format(status="<status>"),
        PURGED,
        V1_GONE,
        too_large,
        V1_ONLY_MULTIPART,
        upload.NOT_AUDIO,
        upload.UNKNOWN_FIELD.format(name="<name>", allowed=allowed),
        upload.ONE_FILE,
        upload.ONE_FILE_NAMED.format(name="<name>"),
        upload.UNKNOWN_FIELD.format(
            name="<name>", allowed="near, far, initial_prompt, language, harmonize"
        ),
        CALL_ONLY_MULTIPART,
        NOT_A_SUMMARY_CALL,
        "harmonize must be 'true' or 'false'",
        upload.EMPTY_FILE,
        upload.MALFORMED,
        upload.NO_BOUNDARY,
        upload.INCOMPLETE,
        upload.TOO_MANY_PARTS,
        upload.FIELD_REPEATED.format(name="<name>"),
        upload.FIELD_NOT_TEXT.format(name="<name>"),
        upload.FIELD_TOO_LONG.format(name="<name>"),
        upload.FIELD_NOT_UTF8.format(name="<name>"),
        "initial_prompt is too long (at most 1000 characters)",
        "language must be a Whisper language code such as 'en'; "
        "leave it out to detect the language",
        "format: Input should be 'json' or 'text'",
        V1_UNREADABLE,
        DELETE_FAILED,
        STORE_UNAVAILABLE_DETAIL,
        SUMMARIES_OFF,
        SUMMARY_ONLY_JSON,
        SUMMARY_BODY_TOO_LARGE.format(limit="<limit>"),
        SUMMARY_MISSING_BODY,
        TRANSCRIPT_TOO_LONG.format(n="<n>"),
        SUMMARY_NOT_YET.format(status="<status>"),
        SUMMARY_NOT_YET_AT_STAGE.format(status="<status>", stage="<stage>"),
        SUMMARY_FAILED,
        SUMMARY_SKIPPED,
        NOT_A_SUMMARY,
        NOT_A_TRANSCRIPTION,
        SUMMARY_PURGED,
        SUMMARY_GONE,
        SUMMARY_UNREADABLE,
        SUMMARY_DELETE_FAILED,
        "transcript must not be empty",
        "instructions must not be empty",
        "instructions is too long (at most 20000 characters)",
        "unknown field '<name>' (allowed: transcript, instructions)",
        "transcript is required",
        "instructions is required",
        "request body is not valid JSON",
        "request body must be a JSON object sent with Content-Type: application/json",
    }


def test_api_v1_error_table_matches() -> None:
    table = {detail for _, detail in _table_details()}
    messages = _code_messages()
    assert table == messages
    assert len(_table_details()) == len(messages)  # each message once


def test_api_v1_error_statuses() -> None:
    by_detail = {detail: status for status, detail in _table_details()}
    assert by_detail[JOB_NOT_FOUND] == 404
    assert by_detail[PURGED] == 410
    assert by_detail[V1_GONE] == 410
    assert by_detail[V1_UNREADABLE] == 500
    assert by_detail[V1_ONLY_MULTIPART] == 415
    assert by_detail[STILL_ACTIVE.format(status="<status>")] == 409
    assert by_detail[UNAUTHORIZED_DETAIL] == 401
    assert by_detail[FORBIDDEN_DETAIL] == 403
    assert by_detail[SUMMARIES_OFF] == 503
    assert by_detail[SUMMARY_ONLY_JSON] == 415
    assert by_detail[SUMMARY_BODY_TOO_LARGE.format(limit="<limit>")] == 413
    assert by_detail[SUMMARY_MISSING_BODY] == 422
    assert by_detail[TRANSCRIPT_TOO_LONG.format(n="<n>")] == 422
    assert by_detail[SUMMARY_NOT_YET.format(status="<status>")] == 409
    assert by_detail[NOT_A_SUMMARY] == 409
    assert by_detail[NOT_A_TRANSCRIPTION] == 409
    assert by_detail[SUMMARY_PURGED] == 410
    assert by_detail[SUMMARY_GONE] == 410
    assert by_detail[SUMMARY_UNREADABLE] == 500
    assert by_detail[SUMMARY_DELETE_FAILED] == 500
    assert by_detail[CALL_ONLY_MULTIPART] == 415
    assert by_detail[NOT_A_SUMMARY_CALL] == 409
    assert by_detail[upload.ONE_FILE_NAMED.format(name="<name>")] == 422
    assert by_detail["harmonize must be 'true' or 'false'"] == 422
    assert (
        by_detail[
            upload.UNKNOWN_FIELD.format(
                name="<name>", allowed="near, far, initial_prompt, language, harmonize"
            )
        ]
        == 422
    )


def test_api_v1_languages_listed() -> None:
    found = re.search(r"<!-- api-v1-languages -->\n\n```text\n(.*?)\n```", _block(), re.DOTALL)
    assert found is not None
    assert tuple(found[1].split()) == WHISPER_LANGUAGES


def test_api_v1_cap_stated() -> None:
    block = _block()
    assert MAX_INITIAL_PROMPT_CHARS == 1000
    assert "1000 characters" in block
    assert "223 tokens" in block
    assert "EARMARK_MAX_UPLOAD_MB" in block
    assert "600 s" in block
    assert MAX_SUMMARY_INSTRUCTIONS_CHARS == 20_000
    for needle in (
        "20000 characters",
        "400000 characters",
        "EARMARK_LLM_MAX_TRANSCRIPT_CHARS",
        "EARMARK_LLM_BACKEND",
    ):
        assert needle in block, needle


def test_api_v1_contract_placeholders_only() -> None:
    _assert_placeholders(read_doc("contract/api-v1.md"), "contract/api-v1.md")


def _section(number: int) -> str:
    block = "\n" + _block()
    start = block.index(f"\n## {number}. ")
    following = re.search(rf"\n## {number + 1}\. ", block)
    assert following is not None
    return block[start : following.start()]


def test_api_v1_summary_failures_stated() -> None:
    text = re.sub(r"\s+", " ", _section(8))
    assert CONTEXT_PREFIX in text
    assert "the summary was cut off" in text
    assert NOT_CONFIGURED in text
    assert "ever stored or served" in text


def test_api_v1_revisions_listed() -> None:
    text = re.sub(r"\s+", " ", _block().split("\n## 20. ")[1])
    assert "**1.0** (step 36" in text
    assert "**1.1** (step 37" in text
    assert "**1.2** (step 39" in text
    assert "**1.3** (step 40" in text
    assert "**1.4** (step 42" in text
    assert "**1.5** (step 43" in text
    assert "Additive" in text


def test_api_v1_sections_are_numbered_in_order() -> None:
    numbers = [int(n) for n in re.findall(r"^## (\d+)\. ", _block(), re.MULTILINE)]
    assert numbers == list(range(1, 21))


def test_api_v1_step36_examples_still_hold(examples: dict[str, str]) -> None:
    assert set(STEP36_EXAMPLES) == {
        "accepted",
        "job-queued",
        "transcript-json",
        "error",
        "job-done",
        "transcript-text",
        "deleted",
    }
    for name, frozen in STEP36_EXAMPLES.items():
        current = examples[name]
        if name == "transcript-text":
            assert current == frozen
            continue
        old, new = frozen, json.loads(current)
        assert set(new) - set(old) <= {"kind", "source", "title"}, name
        assert {k: new[k] for k in old} == old, name
        assert new.get("source") is None, name
        assert new.get("title") is None, name


JOB_VIEWS = {"job-queued", "job-done", "deleted", "summary-job-done"}


def test_api_v1_step37_examples_still_hold(examples: dict[str, str]) -> None:
    assert set(STEP37_EXAMPLES) == {
        "accepted",
        "job-queued",
        "job-done",
        "transcript-json",
        "transcript-text",
        "deleted",
        "error",
        "summary-accepted",
        "summary-error",
        "summary-job-done",
        "summary",
    }
    for name, frozen in STEP37_EXAMPLES.items():
        current = examples[name]
        if name == "transcript-text":
            assert current == frozen
        elif name in JOB_VIEWS:
            assert json.loads(current) == {**frozen, "source": None, "title": None}, name
        else:
            assert json.loads(current) == frozen, name


def test_api_v1_step39_examples_still_hold(examples: dict[str, str]) -> None:
    assert set(STEP39_EXAMPLES) == {
        "call-accepted",
        "call-job-done",
        "call-transcript-json",
        "call-transcript-text",
        "whoami",
    }
    for name, frozen in STEP39_EXAMPLES.items():
        current = examples[name]
        if name == "call-transcript-text":
            assert current == frozen
        elif name == "whoami":
            assert json.loads(current) == {**frozen, "api_version": API_V1_VERSION}
        elif name == "call-job-done":
            assert json.loads(current) == {**frozen, "source": None, "title": None}
        else:
            assert json.loads(current) == frozen, name


def test_api_v1_step40_examples_still_hold(examples: dict[str, str]) -> None:
    assert set(STEP40_EXAMPLES) == {"whoami-person", "forbidden"}
    whoami = STEP40_EXAMPLES["whoami-person"]
    assert json.loads(examples["whoami-person"]) == {**whoami, "api_version": API_V1_VERSION}
    assert json.loads(examples["forbidden"]) == STEP40_EXAMPLES["forbidden"]


def test_api_v1_step42_examples_still_hold(examples: dict[str, str]) -> None:
    assert STEP42_EXAMPLES == {"summary-warm": {"state": "loading"}}
    for name, frozen in STEP42_EXAMPLES.items():
        assert json.loads(examples[name]) == frozen


def test_api_v1_version_stated() -> None:
    block = _block()
    assert "This is version 1 of the API" in block
    intro = read_doc("contract/api-v1.md").split("<!-- api-v1:begin -->")[0]
    assert "Version 1.5 (step 43" in re.sub(r"\s+", " ", intro)
    assert API_V1_VERSION == "1.5"
    _, whoami = _example("whoami")
    assert json.loads(whoami)["api_version"] == API_V1_VERSION
    assert f'`"{API_V1_VERSION}"`' in block


def _flat(number: int) -> str:
    return re.sub(r"\s+", " ", _section(number))


def test_api_v1_calls_rules_stated() -> None:
    rules = _flat(14)
    for needle in (
        "-70.0 dBFS",
        "300 s",
        "silent (no signal)",
        "silent (peak -91.0 dB)",
        "0.5",
        "0.8",
        "NFKC",
        "casefold()",
        "isalnum()",
        "SequenceMatcher",
        "tests/fixtures/calls/harmonize.json",
        "cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5",
    ):
        assert needle in rules, needle
    assert "EARMARK_MAX_UPLOAD_MB" in _flat(13)
    assert "swapped" in _flat(13)
    assert "near before far" in _flat(15) or "`near` before `far`" in _flat(15)
    assert "[HH:MM:SS] near: text" in _flat(15)


def test_api_v1_calls_fixture_hash_matches_the_file() -> None:
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "calls" / "harmonize.json"
    assert hashlib.sha256(fixture.read_bytes()).hexdigest() in _flat(14)


def test_api_v1_healthz_stays_open() -> None:
    text = _flat(1)
    assert "/healthz" in text
    assert "needs no token" in text


def test_api_v1_person_tokens_stated() -> None:
    text = _flat(17)
    for needle in (
        "job not found",
        "403",
        "this token may use only the /v1 API",
        "missing or invalid API token",
        "the token was revoked",
        "rotated",
        "/healthz",
    ):
        assert needle in text, needle
    assert any(status == 403 for status, _ in _table_details())


def test_api_v1_warm_stated() -> None:
    text = _flat(18)
    for needle in (
        "POST /v1/summaries/warm",
        "`loading`",
        "`always_loaded`",
        "202",
        "Cache-Control: no-store",
        "503",
        "not read",
        "any other",
        "no job",
        "shared",
        "1.1",
        "429",
        "whoami",
    ):
        assert needle in text, needle
    rows = re.findall(r"^\| 503 \| `.+?` \| (.+?) \|$", _block(), re.MULTILINE)
    assert any("POST /v1/summaries/warm" in when for when in rows)


# -- section 19: POST /v1/links ------------------------------------------------------------------


def _link_http_texts() -> set[str]:
    allowed = ", ".join(LINK_FIELDS)
    return {
        UNAUTHORIZED_DETAIL,
        LINK_BODY_TOO_LARGE,
        LINK_ONLY_JSON,
        LINK_MISSING_BODY,
        "request body is not valid JSON",
        "request body must be a JSON object sent with Content-Type: application/json",
        f"unknown field '<name>' (allowed: {allowed})",
        "url is required",
        "url must be a string",
        "initial_prompt must be a string",
        "language must be a string",
        "url must not be empty",
        "url is too long (at most 2048 characters)",
        *(
            MESSAGES[p]
            for p in (
                "malformed",
                "show_link",
                "not_episode",
                "credentials",
                "youtube_not_video",
                "youtube_bad_id",
            )
        ),
        "initial_prompt is too long (at most 1000 characters)",
        "language must be a Whisper language code such as 'en'; "
        "leave it out to detect the language",
        STORE_UNAVAILABLE_DETAIL,
    }


def _link_rows() -> list[tuple[str, str]]:
    rows = re.findall(r"^\| (`\w+`|\d{3}) \| `(.+?)` \|", _section(19), re.MULTILINE)
    return [(where, text) for where, text in rows]


def test_api_v1_link_texts_match() -> None:
    texts = [text for _, text in _link_rows()]
    expected = _link_http_texts() | set(LINK_JOB_TEXTS)
    assert set(texts) == expected
    assert len(texts) == len(expected)  # each text once


def test_api_v1_link_text_statuses() -> None:
    where = {text: w for w, text in _link_rows()}
    for text in LINK_JOB_TEXTS:
        assert where[text] == ("`skipped`" if text in APPLE_SKIP_TEXTS else "`failed`"), text
    assert where[LINK_BODY_TOO_LARGE] == "413"
    assert where[LINK_ONLY_JSON] == "415"
    assert where[LINK_MISSING_BODY] == "422"
    assert where[UNAUTHORIZED_DETAIL] == "401"
    assert where[STORE_UNAVAILABLE_DETAIL] == "503"


def test_api_v1_section_19_states() -> None:
    text = _flat(19)
    for needle in (
        "skipped",
        "queued",
        "404",
        "2048 characters",
        "EARMARK_MAX_AUDIO_MB",
        "private network address",
        "202",
        "Location: /v1/jobs/<job_id>",
    ):
        assert needle in text, needle


def test_api_v1_link_examples_shape(examples: dict[str, str]) -> None:
    queued = json.loads(examples["link-job-queued"])
    assert queued["title"] is None
    assert queued["source"] == "youtube"
    done = json.loads(examples["link-job-done"])
    assert done["title"] == "The roadmap, explained"
    assert done["source"] == "youtube"
    failed = json.loads(examples["link-job-failed"])
    assert failed["error"] == LINK_FAILURE_MESSAGES["too_large"]
    assert failed["source"] == "url"
    assert failed["title"] == "talk-42.mp3"
    for name in ("job-queued", "job-done", "deleted", "summary-job-done", "call-job-done"):
        body = json.loads(examples[name])
        assert body["source"] is None, name
        assert body["title"] is None, name
    # "present as null", not absent: the contract's own text shows the keys
    for name in ("job-queued", "call-job-done"):
        _, shown = _example(name)
        assert '"source": null' in shown
        assert '"title": null' in shown
