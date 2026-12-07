"""WAV files, levels and lag measurement."""

import wave
from pathlib import Path

import numpy as np
import pytest
from signals import stream

from noirate.audio import RATE, SCALE, lag_ms, level_db, read_wav, write_wav


def test_wav_round_trip_stereo(tmp_path: Path) -> None:
    rng = np.random.default_rng(0)
    samples = (rng.integers(-32768, 32768, size=(4800, 2)) / SCALE).astype(np.float32)
    write_wav(tmp_path / "s.wav", samples)
    back = read_wav(tmp_path / "s.wav")
    assert back.shape == (4800, 2)
    assert back.dtype == np.float32
    np.testing.assert_array_equal(back, samples)


def test_wav_round_trip_mono_within_rounding(tmp_path: Path) -> None:
    samples = np.linspace(-1, 1, 4800, dtype=np.float32)
    write_wav(tmp_path / "m.wav", samples)
    back = read_wav(tmp_path / "m.wav")
    assert back.shape == (4800, 1)
    assert np.max(np.abs(back[:, 0] - samples)) <= 1 / SCALE


def test_write_clamps(tmp_path: Path) -> None:
    write_wav(tmp_path / "loud.wav", np.array([2.0, -2.0, np.float32(0.5)], dtype=np.float32))
    back = read_wav(tmp_path / "loud.wav")[:, 0]
    assert back[0] == pytest.approx(1.0, abs=1 / SCALE)
    assert back[1] == -1.0
    assert back[2] == 0.5


def test_read_refuses_other_rates(tmp_path: Path) -> None:
    path = tmp_path / "44k.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\0\0" * 100)
    with pytest.raises(ValueError, match="44100"):
        read_wav(path)


def test_level_db() -> None:
    assert level_db(np.zeros(480)) == -120.0
    assert level_db(np.ones(480)) == pytest.approx(0.0, abs=1e-6)
    tone = np.sin(2 * np.pi * 1000 * np.arange(RATE) / RATE)
    assert level_db(0.5 * tone) == pytest.approx(-9.03, abs=0.01)


@pytest.mark.parametrize("delay_ms", [0.0, 12.5, 45.0])
def test_lag_ms_finds_a_known_delay(delay_ms: float) -> None:
    rng = np.random.default_rng(3)
    reference = stream(4, rng)
    shift = int(RATE * delay_ms / 1000)
    mic = np.zeros(len(reference), dtype=np.float32)
    mic[shift:] = (
        0.3 * reference[: len(reference) - shift, 0] + 0.1 * reference[: len(reference) - shift, 1]
    )
    mic += 1e-3 * rng.standard_normal(len(mic)).astype(np.float32)
    lag, clarity = lag_ms(reference, mic)
    assert lag == pytest.approx(delay_ms, abs=1000 / RATE)
    assert clarity >= 8


def test_lag_ms_unclear_without_a_match() -> None:
    rng = np.random.default_rng(4)
    _, clarity = lag_ms(rng.standard_normal(RATE), rng.standard_normal(RATE))
    assert clarity < 8
