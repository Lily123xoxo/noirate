"""The voice guard (`protect_voice`) on made-up signals: the linear filter, the blend,
and the pipeline with each mode. Default behaviour is covered by the pipeline tests."""

import time

import numpy as np
import pytest
from signals import scaled_to, speechy, stream, through_room

from noirate import pipeline
from noirate.audio import BLOCK, RATE, level_db
from noirate.config import Config
from noirate.pipeline import Pipeline
from noirate.score import split
from noirate.voice_guard import Blend, LinearEcho


def run_filter(echo: LinearEcho, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
    out = np.zeros(len(mic) // BLOCK * BLOCK)
    for start in range(0, len(out), BLOCK):
        out[start : start + BLOCK] = echo.process(
            mic[start : start + BLOCK], reference[start : start + BLOCK]
        )
    return out


def test_linear_filter_learns_a_made_up_room() -> None:
    rng = np.random.default_rng(1)
    reference = stream(10, rng)
    mic = through_room(reference, rng)
    echo = LinearEcho()
    out = run_filter(echo, mic, reference)
    settled = slice(5 * RATE, len(out))
    assert echo.adapted
    assert level_db(mic[settled]) - level_db(out[settled]) >= 12.0


def test_linear_filter_leaves_the_microphone_alone_with_silent_speakers() -> None:
    """It only subtracts what it predicts from the feed: no feed, nothing taken away."""
    rng = np.random.default_rng(2)
    mic = scaled_to(speechy(2, rng), -35)
    out = run_filter(LinearEcho(), mic, np.zeros((len(mic), 2), dtype=np.float32))
    assert np.array_equal(out, mic[: len(out)].astype(np.float64))


def test_linear_filter_starts_again_after_garbage() -> None:
    echo = LinearEcho()
    echo.adapted = True
    echo.weights[:] = np.inf
    mic = np.full(BLOCK, 0.01, dtype=np.float32)
    out = echo.process(mic, np.full((BLOCK, 2), 0.1, dtype=np.float32))
    assert np.array_equal(out, mic.astype(np.float64))
    assert not echo.adapted
    assert np.all(echo.weights == 0)


def test_blend_needs_a_known_mode() -> None:
    with pytest.raises(ValueError, match="careful"):
        Blend("on")


@pytest.mark.parametrize("mode", ["careful", "eager"])
def test_blend_stays_off_until_the_filter_has_learned_the_room(mode: str) -> None:
    blend = Blend(mode)
    echo = LinearEcho()
    rng = np.random.default_rng(3)
    for _ in range(50):
        echo.process(scaled_to(speechy(0.01, rng), -30), np.zeros((BLOCK, 2), np.float32))
        assert blend.update(echo, 1e-4, 1e-4) == 0.0


def made_up_mix() -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """Made-up music for 20 s, a made-up voice at the same level over the second half."""
    rng = np.random.default_rng(5)
    reference = stream(20, rng)
    echo = scaled_to(through_room(reference, rng), -42)
    half = 10 * RATE
    voice = np.zeros(len(echo), dtype=np.float32)
    voice[half:] = scaled_to(speechy(10, rng), -42)
    return echo, voice, reference, half


def figures(mode: str) -> tuple[float, float]:
    """(dB of music removed with nobody talking, dB of voice lost under the music)."""
    echo, voice, reference, half = made_up_mix()
    stream_left, voice_left, _, _ = split(Config(protect_voice=mode), echo, voice, reference)
    alone = slice(3 * RATE, half)
    under = slice(half, len(voice_left))
    return (
        level_db(echo[alone]) - level_db(stream_left[alone]),
        level_db(voice[under]) - level_db(voice_left[under]),
    )


def test_protecting_the_voice_keeps_more_of_it() -> None:
    """Measured 2026-12-07: off 25.8 dB removed and 7.2 dB of voice lost; careful 24.5 and
    2.9; eager 19.4 and 0.8. Careful costs at most 2 dB of music with nobody talking."""
    off_alone, off_lost = figures("off")
    careful_alone, careful_lost = figures("careful")
    eager_alone, eager_lost = figures("eager")
    assert off_lost >= 5.0
    assert careful_lost <= off_lost - 3.0
    assert eager_lost <= careful_lost
    assert careful_alone >= off_alone - 2.0
    assert eager_alone >= 15.0


@pytest.mark.parametrize("mode", ["careful", "eager"])
def test_protected_output_is_finite_and_capped(mode: str) -> None:
    rng = np.random.default_rng(6)
    reference = stream(1, rng)
    mic = through_room(reference, rng)
    mic[100] = np.nan
    reference[200, 0] = np.inf
    out, stats = pipeline.run(Config(protect_voice=mode), mic, reference)
    assert np.all(np.isfinite(out))
    assert np.max(np.abs(out)) <= 1.0
    assert stats.blocks == len(mic) // BLOCK


@pytest.mark.parametrize("mode", ["careful", "eager"])
def test_protected_blocks_are_fast_enough_for_live_use(mode: str) -> None:
    """Measured 2026-12-07: about 0.4 to 0.5 ms a block on average, against 0.07 without."""
    rng = np.random.default_rng(10)
    reference = stream(5, rng)
    mic = through_room(reference, rng)
    p = Pipeline(Config(protect_voice=mode))
    times = []
    for i in range(0, len(mic), BLOCK):
        start = time.perf_counter()
        p.process(mic[i : i + BLOCK], reference[i : i + BLOCK])
        times.append(time.perf_counter() - start)
    average_ms = 1000 * float(np.mean(times))
    print(f"{mode}: per block average {average_ms:.3f} ms, worst {1000 * max(times):.3f} ms")
    assert average_ms < 3.0


def test_the_default_does_not_protect_the_voice() -> None:
    assert Config().protect_voice == "off"
    assert Config.load().protect_voice == "off"
    assert Pipeline(Config())._guard is None
