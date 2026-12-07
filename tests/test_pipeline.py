"""The pipeline on made-up signals: passthrough, the safety cap, shapes, and cancelling."""

import time

import numpy as np
import pytest
from signals import scaled_to, speechy, stream, through_room

from noirate import pipeline
from noirate.audio import BLOCK, RATE, SCALE, level_db
from noirate.config import Config, SafetyCap
from noirate.pipeline import Pipeline

ALL_OFF = Config(
    echo_cancellation=False,
    high_pass_filter=False,
    noise_suppression=False,
    auto_gain_control=False,
)


class LoudBlockCanceller:
    """Stands in for WebRTC's module: changes nothing, except that it turns one chosen
    block up by `factor`, the way a bug might."""

    def __init__(self, loud_block: int, factor: float) -> None:
        self.loud_block = loud_block
        self.factor = factor
        self.calls = 0

    def process_reverse_stream(self, frame: object) -> None:
        pass

    def set_stream_delay_ms(self, delay_ms: int) -> None:
        pass

    def process_stream(self, frame) -> None:
        if self.calls == self.loud_block:
            samples = np.asarray(frame.data)
            samples[:] = np.clip(samples * self.factor, -32768, 32767)
        self.calls += 1


class NoiseFromNowhere(LoudBlockCanceller):
    """A stand-in canceller that outputs sound whatever came in."""

    def __init__(self) -> None:
        super().__init__(loud_block=-1, factor=1)

    def process_stream(self, frame) -> None:
        np.asarray(frame.data).fill(1000)


def blocks_rms(samples: np.ndarray) -> np.ndarray:
    blocks = samples[: len(samples) // BLOCK * BLOCK].reshape(-1, BLOCK).astype(np.float64)
    return np.sqrt(np.mean(blocks**2, axis=1))


def noise(seconds: float, db: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return scaled_to(rng.standard_normal(int(seconds * RATE)).astype(np.float32), db)


def test_passthrough_when_everything_is_off() -> None:
    rng = np.random.default_rng(1)
    reference = stream(2, rng)
    mic = through_room(reference, rng) + noise(2, -30)
    mic *= 0.8 / np.max(np.abs(mic))  # stay below full scale, where clamping would differ
    out, stats = pipeline.run(ALL_OFF, mic, reference)
    assert np.max(np.abs(out - mic)) <= 0.5 / SCALE + 1e-9
    assert stats.cap_triggers == 0
    assert stats.blocks == len(mic) // BLOCK


def test_cap_turns_down_a_loud_block_and_leaves_the_rest() -> None:
    mic = noise(1, -40)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    loud = 50
    p = Pipeline(ALL_OFF)
    p._apm = LoudBlockCanceller(loud_block=loud, factor=10)  # 20 dB too loud

    out = np.concatenate(
        [p.process(mic[i : i + BLOCK], reference[i : i + BLOCK]) for i in range(0, len(mic), BLOCK)]
    )
    assert p.stats.cap_triggers == 1

    mic_rms, out_rms = blocks_rms(mic), blocks_rms(out)
    ceiling = 10 ** (6 / 20) * mic_rms[loud - 29 : loud + 1].max()  # 6 dB over the last 300 ms
    assert out_rms[loud] == pytest.approx(ceiling, rel=1e-3)
    others = np.ones(len(out_rms), dtype=bool)
    others[loud] = False
    span = np.repeat(others, BLOCK)
    assert np.max(np.abs(out[span] - mic[span])) <= 0.5 / SCALE + 1e-9


def test_cap_follows_the_window_not_the_whole_past() -> None:
    """Loud, then quiet for longer than the window: the ceiling must come down with it."""
    mic = np.concatenate([noise(0.5, -20), noise(1.0, -50, seed=1)])
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    config = Config(
        echo_cancellation=False, high_pass_filter=False, output_gain_db=12.0, safety_cap=SafetyCap()
    )
    out, stats = pipeline.run(config, mic, reference)
    # 12 dB of gain against 6 dB of headroom turns down every block, except the quiet
    # ones whose 300 ms window (30 blocks, this one included) still reaches back into
    # the loud part: the first 29 quiet blocks.
    assert stats.cap_triggers == len(mic) // BLOCK - 29
    # Once past the loud part, each block sits exactly at 6 dB over the loudest raw-mic
    # block of its own window: the ceiling has come down to the quiet level.
    mic_rms, out_rms = blocks_rms(mic), blocks_rms(out)
    for b in range(80, len(out_rms)):
        ceiling = 10 ** (6 / 20) * mic_rms[b - 29 : b + 1].max()
        assert out_rms[b] == pytest.approx(ceiling, rel=1e-3)
    assert level_db(out[int(0.9 * RATE) :]) < -40


def test_normal_gain_is_left_alone() -> None:
    mic = noise(1, -30)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    config = Config(echo_cancellation=False, high_pass_filter=False, output_gain_db=4.0)
    out, stats = pipeline.run(config, mic, reference)
    assert stats.cap_triggers == 0
    assert level_db(out) - level_db(mic) == pytest.approx(4.0, abs=0.05)


def test_silent_microphone_means_silent_output() -> None:
    mic = np.zeros(RATE // 10, dtype=np.float32)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    p = Pipeline(ALL_OFF)
    p._apm = NoiseFromNowhere()
    outs = [
        p.process(mic[i : i + BLOCK], reference[i : i + BLOCK]) for i in range(0, len(mic), BLOCK)
    ]
    assert all(np.all(o == 0) for o in outs)
    assert p.stats.cap_triggers == len(outs)


def test_output_is_clamped() -> None:
    mic = np.full(RATE // 10, 0.9, dtype=np.float32)
    mic[::2] = -0.9
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    config = Config(echo_cancellation=False, high_pass_filter=False, output_gain_db=5.0)
    out, stats = pipeline.run(config, mic, reference)
    assert np.max(np.abs(out)) <= 1.0
    assert stats.peak == 1.0


def test_nan_input_does_not_get_through() -> None:
    mic = noise(0.1, -30)
    mic[100] = np.nan
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    reference[200, 0] = np.nan
    out, _ = pipeline.run(Config(), mic, reference)
    assert np.all(np.isfinite(out))


@pytest.mark.parametrize(
    ("mic", "reference"),
    [
        (np.zeros(479, np.float32), np.zeros((480, 2), np.float32)),
        (np.zeros((480, 1), np.float32), np.zeros((480, 2), np.float32)),
        (np.zeros(480, np.float64), np.zeros((480, 2), np.float32)),
        (np.zeros(480, np.float32), np.zeros(480, np.float32)),
        (np.zeros(480, np.float32), np.zeros((480, 1), np.float32)),
        (np.zeros(480, np.float32), np.zeros((2, 480), np.float32)),
        (np.zeros(480, np.float32), np.zeros((480, 2), np.float64)),
    ],
)
def test_process_rejects_wrong_shapes(mic: np.ndarray, reference: np.ndarray) -> None:
    with pytest.raises(ValueError, match="shape"):
        Pipeline(Config()).process(mic, reference)


def test_run_length_and_mismatch() -> None:
    mic = np.zeros(3 * BLOCK + 100, dtype=np.float32)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    out, stats = pipeline.run(Config(), mic, reference)
    assert len(out) == 3 * BLOCK
    assert stats.blocks == 3
    with pytest.raises(ValueError, match="same length"):
        pipeline.run(Config(), mic, reference[:-1])


@pytest.mark.parametrize(("reference_mode", "at_least_db"), [("stereo", 15.0), ("mono", 10.0)])
def test_echo_only_comes_out_much_quieter(reference_mode: str, at_least_db: float) -> None:
    rng = np.random.default_rng(7)
    reference = stream(10, rng)
    mic = through_room(reference, rng)
    out, stats = pipeline.run(Config(reference=reference_mode), mic, reference)
    settled = slice(3 * RATE, len(out))
    assert level_db(mic[settled]) - level_db(out[settled]) >= at_least_db
    assert stats.cap_triggers == 0


def test_voice_without_speaker_sound_keeps_its_level() -> None:
    rng = np.random.default_rng(8)
    voice = scaled_to(speechy(6, rng), -38)
    mic = voice + 10 ** (-75 / 20) * rng.standard_normal(len(voice)).astype(np.float32)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    out, stats = pipeline.run(Config(), mic, reference)
    part = slice(RATE, len(out))
    assert level_db(out[part]) == pytest.approx(level_db(mic[part]), abs=2.0)
    assert stats.cap_triggers == 0


def test_stream_delay_hint_runs() -> None:
    rng = np.random.default_rng(9)
    reference = stream(1, rng)
    mic = through_room(reference, rng)
    out, _ = pipeline.run(Config(stream_delay_ms=30), mic, reference)
    assert out.shape == mic.shape


def test_blocks_are_fast_enough_for_live_use() -> None:
    """10 ms of sound must take well under 10 ms. Generous bound, to stay steady on a
    busy machine; the real figures are printed with `pytest -s`."""
    rng = np.random.default_rng(10)
    reference = stream(5, rng)
    mic = through_room(reference, rng)
    p = Pipeline(Config())
    times = []
    for i in range(0, len(mic), BLOCK):
        start = time.perf_counter()
        p.process(mic[i : i + BLOCK], reference[i : i + BLOCK])
        times.append(time.perf_counter() - start)
    average_ms, worst_ms = 1000 * float(np.mean(times)), 1000 * max(times)
    print(f"per block: average {average_ms:.3f} ms, worst {worst_ms:.3f} ms")
    assert average_ms < 2.0


def test_the_cap_records_how_loud_a_block_was_before_it_turned_it_down() -> None:
    """The live loop logs this every second, so a trigger on comfort noise over a silent
    microphone can be told from a real jump (DESIGN.md, 2026-12-07). The sound is the
    same as without it: the cap still turns the block down."""
    rng = np.random.default_rng(11)
    mic = scaled_to(rng.standard_normal(10 * BLOCK).astype(np.float32), -40.0)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    # 20 dB of gain and no canceller: every block is 14 dB over the cap's 6 dB.
    config = Config(echo_cancellation=False, high_pass_filter=False, output_gain_db=20.0)
    p = Pipeline(config)
    loudest = loudest_mic_db = -120.0
    for start in range(0, len(mic), BLOCK):
        block = mic[start : start + BLOCK]
        out = p.process(block, reference[start : start + BLOCK])
        loudest = max(loudest, level_db(block) + 20.0)
        loudest_mic_db = max(loudest_mic_db, level_db(block))  # the window holds all 10
        assert level_db(out) == pytest.approx(loudest_mic_db + 6.0, abs=0.1)
    assert p.stats.cap_triggers == 10
    assert 10 * np.log10(p.stats.capped_loudest) == pytest.approx(loudest, abs=0.1)
    p.stats.capped_loudest = 0.0  # what the live loop does every second
    p.process(np.zeros(BLOCK, dtype=np.float32), np.zeros((BLOCK, 2), dtype=np.float32))
    assert p.stats.capped_loudest == 0.0
