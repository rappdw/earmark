"""16-bit mono WAV files built in memory with the standard library: no ffmpeg, no network."""

import io
import wave
from collections.abc import Sequence


def wav_bytes(samples: Sequence[int], rate: int = 16_000) -> bytes:
    """A WAV file of these samples (each -32768..32767), mono, 16-bit."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"".join(int(s).to_bytes(2, "little", signed=True) for s in samples))
    return buffer.getvalue()


def square(amplitude: int, seconds: float = 1.0, rate: int = 16_000) -> list[int]:
    """+amplitude, -amplitude, ... for ``seconds``."""
    return [amplitude if i % 2 == 0 else -amplitude for i in range(int(seconds * rate))]


def silence(seconds: float = 1.0, rate: int = 16_000) -> list[int]:
    return [0] * int(seconds * rate)


def concat(*parts: Sequence[int]) -> list[int]:
    return [s for part in parts for s in part]
