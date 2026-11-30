"""Two-channel calls, pure: the silence skip, the merge and harmonize (step 39).

Standard library and ``earmark.models`` only. Nothing here reads a file or a clock. The
harmonize rule is earshot's, and ``tests/fixtures/calls/harmonize.json`` pins it case for
case; it reproduces the reference's order of operations on purpose, so even the floating
point sums agree.
"""

import math
import unicodedata
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Final, Protocol

from earmark.models import CallChannel, Job, Segment, format_hms

SILENT_PEAK_DBFS: Final = -70.0
PEAK_WINDOW_S: Final = 300.0
HARMONIZE_MIN_OVERLAP: Final = 0.5
HARMONIZE_RATIO: Final = 0.8
SILENT_NO_SIGNAL: Final = "silent (no signal)"
NO_SPEECH_WARNING: Final = "no speech found on the {channel} channel"


def peak_dbfs(peak: float) -> float | None:
    """The peak (0..1) in dBFS rounded to one decimal; None for digital zero."""
    if not math.isfinite(peak) or peak < 0.0 or peak > 1.0:
        raise ValueError("a peak must be a finite number between 0 and 1")
    if peak == 0.0:
        return None
    return round(20.0 * math.log10(peak), 1) + 0.0  # + 0.0 turns -0.0 into 0.0


def skip_reason(dbfs: float | None) -> str:
    if dbfs is None:
        return SILENT_NO_SIGNAL
    return f"silent (peak {dbfs:.1f} dB)"


@dataclass(frozen=True, slots=True)
class SkipDecision:
    near: str | None  # the reason the near channel is skipped, or None to transcribe it
    far: str | None


def _silent(dbfs: float | None) -> bool:
    return dbfs is None or dbfs <= SILENT_PEAK_DBFS


def decide_skips(near_dbfs: float | None, far_dbfs: float | None) -> SkipDecision:
    """A channel is skipped only when it is silent and the other one is not."""
    near_silent = _silent(near_dbfs)
    far_silent = _silent(far_dbfs)
    return SkipDecision(
        near=skip_reason(near_dbfs) if near_silent and not far_silent else None,
        far=skip_reason(far_dbfs) if far_silent and not near_silent else None,
    )


def norm_text(text: str | None) -> str:
    """The compare form of a text: NFKC, casefold, non-alphanumerics to spaces, one space."""
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in folded).split())


class HarmonizeSegment(Protocol):
    @property
    def channel(self) -> str: ...

    @property
    def start(self) -> float | None: ...

    @property
    def end(self) -> float | None: ...

    @property
    def text(self) -> str | None: ...


def harmonize[S: HarmonizeSegment](segments: Sequence[S]) -> tuple[list[S], int]:
    """Drop each near segment that duplicates overlapping far speech (earshot's rule).

    Returns the kept segments, the same objects in input order, and how many were dropped.
    """
    far = sorted(
        (s for s in segments if s.channel == "far" and s.start is not None),
        key=lambda s: (float(s.start or 0.0), float(s.end or s.start or 0.0)),
    )
    if not far:
        return list(segments), 0
    starts = [float(f.start or 0.0) for f in far]
    # Look back exactly as far as the longest far segment, so every one that can overlap is
    # visited.
    longest = max(float(f.end or f.start or 0.0) - float(f.start or 0.0) for f in far)
    kept: list[S] = []
    dropped = 0
    for seg in segments:
        if seg.channel != "near" or not (seg.text or "").strip():
            kept.append(seg)
            continue
        ns = float(seg.start or 0.0)
        ne = float(seg.end or ns)
        duration = ne - ns
        if duration <= 0:
            kept.append(seg)
            continue
        i = bisect_left(starts, ne) - 1
        texts: list[str] = []
        overlap_total = 0.0
        while i >= 0 and starts[i] >= ns - longest:  # descending, as the reference
            f = far[i]
            fs = float(f.start or 0.0)
            fe = float(f.end or fs)
            overlap = min(ne, fe) - max(ns, fs)
            if overlap > 0:
                overlap_total += overlap
                texts.append(f.text or "")
            i -= 1
        if min(overlap_total / duration, 1.0) < HARMONIZE_MIN_OVERLAP:
            kept.append(seg)
            continue
        a = norm_text(seg.text)
        b = " ".join(t for t in (norm_text(x) for x in reversed(texts)) if t)
        if a and b and (a in b or SequenceMatcher(None, a, b).ratio() >= HARMONIZE_RATIO):
            dropped += 1
            continue
        kept.append(seg)
    return kept, dropped


@dataclass(frozen=True, slots=True)
class CallSegment:
    start: float
    end: float
    text: str
    channel: CallChannel


def merge_channels(near: Sequence[Segment], far: Sequence[Segment]) -> list[CallSegment]:
    """One list sorted by (start, end, near before far); each channel's order breaks ties."""
    merged = [CallSegment(s.start, s.end, s.text, "near") for s in near]
    merged.extend(CallSegment(s.start, s.end, s.text, "far") for s in far)
    merged.sort(key=lambda s: (s.start, s.end, 0 if s.channel == "near" else 1))
    return merged


def call_text(segments: Sequence[CallSegment]) -> str:
    """``[HH:MM:SS] near: text`` per segment, one line each."""
    lines: list[str] = []
    for seg in segments:
        text = " ".join(seg.text.split())
        head = f"[{format_hms(seg.start)}] {seg.channel}:"
        lines.append(f"{head} {text}" if text else head)
    return "".join(line + "\n" for line in lines)


@dataclass(frozen=True, slots=True)
class ChannelInput:
    channel: CallChannel
    upload_file: str
    content_sha256: str


def call_channels(job: Job) -> tuple[ChannelInput, ChannelInput]:
    """(near, far) of a call job; ValueError for another kind."""
    if (
        job.kind != "call"
        or job.upload_file is None
        or job.content_sha256 is None
        or job.far_upload_file is None
        or job.far_content_sha256 is None
    ):
        raise ValueError("not a call job")
    return (
        ChannelInput("near", job.upload_file, job.content_sha256),
        ChannelInput("far", job.far_upload_file, job.far_content_sha256),
    )
