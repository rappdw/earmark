"""The two LevelMeters: the fake over a stdlib WAV reader, and the real one over PyAV."""

import importlib
import math
from pathlib import Path
from typing import Any

import pytest

from earmark.calls import PEAK_WINDOW_S, peak_dbfs
from earmark.errors import PermanentError
from earmark.fakes import FakeLevelMeter
from earmark.transcribe.base import UnusableAudioError
from earmark.transcribe.levels import METER_MISSING, PyAvLevelMeter, pyav_available
from tests.wav_helpers import concat, silence, square, wav_bytes


def _write(tmp_path: Path, data: bytes, name: str = "a.wav") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_fake_meter_reads_wav(tmp_path: Path) -> None:
    meter = FakeLevelMeter()
    for amplitude in (3, 8192, 32767):
        path = _write(tmp_path, wav_bytes(square(amplitude, 0.1)))
        assert meter.peak(path, PEAK_WINDOW_S) == amplitude / 32768
    zero = _write(tmp_path, wav_bytes(silence(0.1)))
    assert meter.peak(zero, PEAK_WINDOW_S) == 0.0
    assert meter.computed == 4
    assert [c.max_seconds for c in meter.calls] == [PEAK_WINDOW_S] * 4


def test_fake_meter_reads_negative_full_scale(tmp_path: Path) -> None:
    path = _write(tmp_path, wav_bytes([0, -32768, 0]))
    assert FakeLevelMeter().peak(path, 1.0) == 1.0


def test_fake_meter_window(tmp_path: Path) -> None:
    # 300 s of zeros at 100 Hz, then one second at 8192
    data = wav_bytes(concat(silence(300.0, 100), square(8192, 1.0, 100)), rate=100)
    path = _write(tmp_path, data)
    meter = FakeLevelMeter()
    assert meter.peak(path, 300.0) == 0.0
    assert meter.peak(path, 301.0) == 8192 / 32768


def test_fake_meter_refuses_non_wav(tmp_path: Path) -> None:
    stereo = _write(tmp_path, _stereo(), "stereo.wav")
    cases = {
        "text.wav": b"ID3" + bytes(64),
        "empty.wav": wav_bytes([]),
        "stereo.wav": stereo.read_bytes(),
    }
    meter = FakeLevelMeter()
    for name, data in cases.items():
        path = _write(tmp_path, data, name)
        with pytest.raises(UnusableAudioError, match=name):
            meter.peak(path, 1.0)
    assert meter.computed == 0


def test_fake_meter_replays_scripted_failures(tmp_path: Path) -> None:
    meter = FakeLevelMeter()
    meter.fail_next(PermanentError("boom"))
    path = _write(tmp_path, wav_bytes(square(100, 0.1)))
    with pytest.raises(PermanentError, match="boom"):
        meter.peak(path, 1.0)
    assert meter.peak(path, 1.0) == 100 / 32768


def _sine(amplitude: int, hertz: float, rate: int) -> list[int]:
    return [round(amplitude * math.sin(2 * math.pi * hertz * i / rate)) for i in range(rate)]


def _stereo() -> bytes:
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(16_000)
        writer.writeframes(bytes(400))
    return buffer.getvalue()


def test_pyav_meter_without_av(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(name: str, *args: Any, **kwargs: Any) -> Any:
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr("earmark.transcribe.levels.importlib.import_module", refuse)
    path = _write(tmp_path, wav_bytes(square(100, 0.1)))
    with pytest.raises(PermanentError) as caught:
        PyAvLevelMeter().peak(path, 1.0)
    assert caught.value.message == METER_MISSING
    assert not isinstance(caught.value, UnusableAudioError)


def test_pyav_available_reflects_the_import_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    assert pyav_available() is False
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    assert pyav_available() is True


@pytest.mark.slow
def test_pyav_meter_matches_decoded_peak(tmp_path: Path) -> None:
    pytest.importorskip("av")
    pytest.importorskip("numpy")
    real = PyAvLevelMeter()
    fake = FakeLevelMeter()
    cases = {
        "tone16.wav": wav_bytes(square(8000, 1.0, 16_000), 16_000),
        "tone8.wav": wav_bytes(_sine(8000, 500.0, 8_000), 8_000),
        "zero.wav": wav_bytes(silence(1.0, 16_000), 16_000),
        "clip.wav": wav_bytes([0, -32768, 32767, 0] * 4000, 16_000),
    }
    for name, data in cases.items():
        path = _write(tmp_path, data, name)
        expected = fake.peak(path, PEAK_WINDOW_S)
        actual = real.peak(path, PEAK_WINDOW_S)
        if name == "tone8.wav":  # resampled to 16 kHz: equal up to the filter's ripple
            assert actual == pytest.approx(expected, rel=0.05)
        else:
            assert actual == expected
            assert peak_dbfs(actual) == peak_dbfs(expected)
    # the window: 8 kHz, silent for 302 s and then a burst (a margin for the resampler's ringing)
    burst = wav_bytes(concat(silence(302.0, 8_000), square(8192, 1.0, 8_000)), rate=8_000)
    path = _write(tmp_path, burst, "burst.wav")
    assert real.peak(path, 300.0) == 0.0
    assert real.peak(path, 304.0) > 0.1
    # bytes libav opens as a container with no audio stream, and bytes it cannot open at all
    with pytest.raises(UnusableAudioError, match=r"notes\.txt: no audio stream"):
        real.peak(_write(tmp_path, b"x" * 5000, "notes.txt"), 1.0)
    with pytest.raises(UnusableAudioError, match=r"could not decode readme\.txt"):
        real.peak(_write(tmp_path, b"just some text\n" * 20, "readme.txt"), 1.0)
    with pytest.raises(UnusableAudioError, match=r"could not decode empty\.wav"):
        real.peak(_write(tmp_path, b"", "empty.wav"), 1.0)
    importlib.import_module("av")  # the extra is really installed
