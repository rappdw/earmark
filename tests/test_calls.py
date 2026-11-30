"""The pure logic of two-channel calls: the silence skip, the merge and harmonize."""

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from earmark.calls import (
    HARMONIZE_MIN_OVERLAP,
    HARMONIZE_RATIO,
    CallSegment,
    SkipDecision,
    call_channels,
    call_text,
    decide_skips,
    harmonize,
    merge_channels,
    norm_text,
    peak_dbfs,
    skip_reason,
)
from earmark.models import Segment
from tests.calls_env import make_call_job
from tests.factories import make_job

FIXTURE = Path(__file__).parent / "fixtures" / "calls" / "harmonize.json"
FIXTURE_SHA256 = "cb48664528fca496e508ee32fa6029d16e72a9f6c3cb10056646e5a037829eb5"
_FIXTURE: dict[str, Any] = json.loads(FIXTURE.read_text("utf-8"))


@dataclass(frozen=True)
class Seg:
    channel: str
    start: float | None
    end: float | None
    text: str | None


def _segs(raw: list[dict[str, Any]]) -> list[Seg]:
    return [Seg(d["channel"], d.get("start"), d.get("end"), d.get("text")) for d in raw]


# -- the shared fixture, case for case ---------------------------------------------------------


def test_harmonize_fixture_is_pinned() -> None:
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == FIXTURE_SHA256


def test_harmonize_fixture_rule_matches_constants() -> None:
    assert _FIXTURE["rule"] == {"min_overlap": HARMONIZE_MIN_OVERLAP, "ratio": HARMONIZE_RATIO}


def test_harmonize_fixture_has_sixteen_cases() -> None:
    assert len(_FIXTURE["cases"]) == 16


@pytest.mark.parametrize("case", _FIXTURE["cases"], ids=[c["name"] for c in _FIXTURE["cases"]])
def test_harmonize_fixture_case(case: dict[str, Any]) -> None:
    segs = _segs(case["segments"])
    kept, dropped = harmonize(segs)
    dropped_indexes = [i for i, s in enumerate(segs) if not any(s is k for k in kept)]
    assert dropped_indexes == case["dropped"]
    assert dropped == len(case["dropped"])
    assert [segs.index(k) for k in kept] == sorted(segs.index(k) for k in kept)  # input order


# -- the reference's edges ---------------------------------------------------------------------


def test_harmonize_reference_edges() -> None:
    far_ok = Seg("far", 10.0, 14.0, "so the migration lands on Friday")
    near = Seg("near", 10.0, 14.0, "So the migration lands on Friday.")
    # a far start of None is ignored: nothing to compare against
    assert harmonize([Seg("far", None, 14.0, "so the migration lands on Friday"), near])[1] == 0
    # a far end of None counts as its start: zero length, no overlap
    assert harmonize([Seg("far", 10.0, None, "so the migration lands on Friday"), near])[1] == 0
    # a near start of None reads as 0.0
    early = Seg("near", None, 4.0, "Good morning everyone")
    far_early = Seg("far", 0.0, 4.0, "good morning everyone")
    assert harmonize([far_early, early]) == ([far_early], 1)
    # near end before start is kept
    backwards = Seg("near", 14.0, 10.0, "So the migration lands on Friday.")
    assert harmonize([far_ok, backwards]) == ([far_ok, backwards], 0)
    # only the far copy is ever kept; far segments are never dropped
    assert harmonize([far_ok, near]) == ([far_ok], 1)


def test_harmonize_summation_order() -> None:
    # The overlaps of these three far segments, 0.21, 0.13 and 0.16 s, are exactly half a
    # second in all. Added from the earliest segment to the latest, floating point gives
    # 0.49999999999999994 and the near segment would be kept; added from the latest to the
    # earliest, as the reference does, it gives 0.5 and the near segment is dropped.
    spans = [(0.01, 0.22), (0.26, 0.39), (0.45, 0.61)]
    overlaps = [end - start for start, end in spans]
    ascending = 0.0
    for value in overlaps:
        ascending += value
    descending = 0.0
    for value in reversed(overlaps):
        descending += value
    assert ascending < HARMONIZE_MIN_OVERLAP <= descending
    near = Seg("near", 0.0, 1.0, "alpha beta gamma")
    far = [Seg("far", s, e, w) for (s, e), w in zip(spans, ("alpha", "beta", "gamma"), strict=True)]
    kept, dropped = harmonize([*far, near])
    assert dropped == 1
    assert kept == far


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "\uff28\uff45\uff4c\uff4c\uff4f\u3000\uff37\uff4f\uff52\uff4c\uff44",
            "hello world",
        ),  # full-width folds under NFKC
        ("Straße", "strasse"),  # casefold, not lower
        ("a --- b ... c", "a b c"),  # runs of punctuation collapse
        ("  ", ""),
        (None, ""),
        ("日本語、です。", "日本語 です"),  # other scripts are kept
    ],
)
def test_norm_text(text: str | None, expected: str) -> None:
    assert norm_text(text) == expected


# -- the silence skip --------------------------------------------------------------------------


def test_peak_dbfs() -> None:
    assert peak_dbfs(0.0) is None
    assert peak_dbfs(1 / 32768) == -90.3
    assert peak_dbfs(3 / 32768) == -80.8
    assert peak_dbfs(10**-3.5) == -70.0
    full = peak_dbfs(32767 / 32768)
    assert full == 0.0
    assert math.copysign(1.0, full) == 1.0  # not -0.0
    assert peak_dbfs(1.0) == 0.0
    for bad in (-0.1, 1.1, math.nan, math.inf):
        with pytest.raises(ValueError, match="peak"):
            peak_dbfs(bad)


def test_skip_reason() -> None:
    assert skip_reason(None) == "silent (no signal)"
    assert skip_reason(-91.0) == "silent (peak -91.0 dB)"


@pytest.mark.parametrize(
    ("near", "far", "skip_near", "skip_far"),
    [
        (-80.8, -12.0, "silent (peak -80.8 dB)", None),
        (-12.0, -80.8, None, "silent (peak -80.8 dB)"),
        (None, -12.0, "silent (no signal)", None),
        (-80.8, -74.7, None, None),
        (None, None, None, None),
        (-70.0, -69.9, "silent (peak -70.0 dB)", None),
        (-69.9, -12.0, None, None),
    ],
)
def test_decide_skips(
    near: float | None, far: float | None, skip_near: str | None, skip_far: str | None
) -> None:
    assert decide_skips(near, far) == SkipDecision(skip_near, skip_far)


# -- merge and text ----------------------------------------------------------------------------


def test_merge_order() -> None:
    near = [Segment(start=1.0, end=3.0, text="n1"), Segment(start=1.0, end=3.0, text="n2")]
    far = [
        Segment(start=1.0, end=2.0, text="f-short"),
        Segment(start=1.0, end=3.0, text="f1"),
        Segment(start=0.5, end=0.9, text="f-first"),
    ]
    merged = merge_channels(near, far)
    assert [s.text for s in merged] == ["f-first", "f-short", "n1", "n2", "f1"]
    assert [s.channel for s in merged] == ["far", "far", "near", "near", "far"]
    assert merge_channels((), ()) == []


def test_call_text_lines() -> None:
    segments = [
        CallSegment(0.0, 1.0, "  hello \n world ", "near"),
        CallSegment(3725.9, 3726.0, "", "far"),
        CallSegment(3.0, 4.0, "x", "far"),
    ]
    assert (
        call_text(segments) == "[00:00:00] near: hello world\n[01:02:05] far:\n[00:00:03] far: x\n"
    )
    assert call_text([]) == ""


def test_call_channels() -> None:
    near, far = call_channels(make_call_job())
    assert (near.channel, near.upload_file, near.content_sha256) == (
        "near",
        "1" * 32 + ".wav",
        "a" * 64,
    )
    assert (far.channel, far.upload_file, far.content_sha256) == (
        "far",
        "2" * 32 + ".wav",
        "b" * 64,
    )
    with pytest.raises(ValueError, match="not a call"):
        call_channels(make_job())
