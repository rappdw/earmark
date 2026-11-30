"""The real LevelMeter: a call channel's peak, decoded the way faster-whisper decodes it.

Module top imports the standard library, ``earmark.errors`` and ``earmark.transcribe.base``
only. PyAV and numpy are imported inside ``peak``, so the factory can import
``pyav_available`` without loading either.

The recipe is faster-whisper 1.2.1's ``decode_audio``: PyAV opens the file, bad frames are
skipped, each frame's timestamp is dropped, and the audio is resampled to s16, mono, 16 kHz.
Only the first ``max_seconds`` are decoded, so a multi-hour channel costs a few seconds.
"""

import importlib
import importlib.util
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

from earmark.errors import PermanentError
from earmark.transcribe.base import UnusableAudioError

SAMPLE_RATE: Final = 16_000
FULL_SCALE: Final = 32768.0
METER_MISSING: Final = (
    "this worker cannot measure a call's audio: PyAV is missing; install the "
    "transcribe extra (uv sync --extra transcribe)"
)


def pyav_available() -> bool:
    """Whether PyAV can be imported; imports nothing."""
    return importlib.util.find_spec("av") is not None


class PyAvLevelMeter:
    def peak(self, audio: Path, max_seconds: float, /) -> float:
        try:
            av = importlib.import_module("av")
            av_error = importlib.import_module("av.error")
            np = importlib.import_module("numpy")
        except ImportError:
            raise PermanentError(METER_MISSING) from None
        from earmark.transcribe.faster_whisper import DECODE_ERROR_NAMES, _decode_detail

        candidates = (getattr(av_error, name, None) for name in DECODE_ERROR_NAMES)
        bad_input: tuple[type[Exception], ...] = tuple(
            c for c in candidates if isinstance(c, type) and issubclass(c, Exception)
        )
        limit = int(max_seconds * SAMPLE_RATE)
        loudest = 0
        seen = 0

        def take(frames: Iterable[Any]) -> None:
            nonlocal loudest, seen
            for out in frames:
                samples = out.to_ndarray().reshape(-1)[: max(limit - seen, 0)]
                seen += int(samples.size)
                if samples.size:
                    loudest = max(loudest, int(np.abs(samples.astype(np.int32)).max()))

        try:
            with av.open(str(audio), mode="r", metadata_errors="ignore") as container:
                if len(container.streams.audio) == 0:
                    raise UnusableAudioError(f"could not decode {audio.name}: no audio stream")
                resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
                frames = iter(container.decode(audio=0))
                ended = False
                while seen < limit:
                    try:
                        frame = next(frames)
                    except StopIteration:
                        ended = True
                        break
                    except bad_input:
                        continue
                    frame.pts = None  # ignore the timestamp check, as faster-whisper does
                    take(resampler.resample(frame))
                if ended:
                    take(resampler.resample(None))
        except bad_input as exc:
            raise UnusableAudioError(
                f"could not decode {audio.name}: {_decode_detail(exc)}"
            ) from exc
        if seen == 0:
            raise UnusableAudioError(f"{audio.name} contains no audio")
        return loudest / FULL_SCALE
