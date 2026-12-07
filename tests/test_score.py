"""Scoring: the flip split, mixes of echo and voice takes, labelled takes, the corpus."""

from pathlib import Path

import numpy as np
import pytest
from made_up_takes import echo_take, mixed_take, voice_take, write_take
from signals import scaled_to, speechy, stream, through_room

from noirate import pipeline, score, takes
from noirate.audio import BLOCK, RATE, SCALE, level_db
from noirate.config import Config
from noirate.score import quieter_per_second, score_labelled, score_mix, split
from noirate.takes import Label

ALL_OFF = Config(
    echo_cancellation=False,
    high_pass_filter=False,
    noise_suppression=False,
    auto_gain_control=False,
)
NO_CANCELLER = Config(echo_cancellation=False, noise_suppression=True)


def made_up_mix(seconds: int = 12, voice_db: float = -30):
    """Echo throughout, a voice over the second half: (echo, voice, reference, half)."""
    rng = np.random.default_rng(5)
    reference = stream(seconds, rng)
    echo = scaled_to(through_room(reference, rng), -42)
    half = seconds // 2 * RATE
    voice = np.zeros(len(echo), dtype=np.float32)
    voice[half:] = scaled_to(speechy(seconds - seconds // 2, rng), voice_db)
    return echo, voice, reference, half


def test_split_is_exact_when_nothing_processes() -> None:
    echo, voice, reference, _ = made_up_mix()
    stream_left, voice_left, output, stats = split(ALL_OFF, echo, voice, reference)
    step = 1 / SCALE
    assert np.max(np.abs(stream_left - echo)) <= step
    assert np.max(np.abs(voice_left - voice)) <= step
    assert np.max(np.abs(output - (echo + voice))) <= step
    assert stats.blocks == len(echo) // BLOCK


def test_split_recovers_each_part_without_the_canceller() -> None:
    """Truth known: each part run through the same pipeline on its own. High-pass and
    noise suppression are close enough to linear for the split to land within 1 dB."""
    echo, voice, reference, half = made_up_mix()
    stream_left, voice_left, _, _ = split(NO_CANCELLER, echo, voice, reference)
    echo_alone, _ = pipeline.run(NO_CANCELLER, echo, reference)
    voice_alone, _ = pipeline.run(NO_CANCELLER, voice, reference)
    after = slice(half, len(echo))
    assert level_db(stream_left[after]) == pytest.approx(level_db(echo_alone[after]), abs=1.0)
    assert level_db(voice_left[after]) == pytest.approx(level_db(voice_alone[after]), abs=1.0)


def test_split_with_the_canceller() -> None:
    """Before the voice starts both runs are identical, so the split is exact there. Under
    the voice, the stream comes out well down and the voice mostly intact."""
    echo, voice, reference, half = made_up_mix(voice_db=-30)
    stream_left, voice_left, output, _ = split(Config(), echo, voice, reference)
    echo_alone, _ = pipeline.run(Config(), echo, reference)
    assert np.array_equal(stream_left[:half], echo_alone[:half])
    assert np.all(voice_left[:half] == 0)
    after = slice(half, len(output))
    assert level_db(echo[after]) - level_db(stream_left[after]) >= 8.0
    assert level_db(voice[after]) - level_db(voice_left[after]) <= 6.0


def test_split_rejects_parts_of_different_lengths() -> None:
    with pytest.raises(ValueError, match="must match"):
        split(Config(), np.zeros(BLOCK), np.zeros(2 * BLOCK), np.zeros((BLOCK, 2)))


def test_quieter_per_second_pools_seconds_and_skips_silence() -> None:
    before = np.full(5 * RATE // 2, 0.1, dtype=np.float32)  # 2.5 s
    after = before.copy()
    after[: 2 * RATE] *= 0.1  # 20 dB quieter in the first two seconds
    # 0..2.5 s cuts into 0..1 and 1..2.5 (the half second joins the last second).
    assert quieter_per_second(before, after, [(0, len(before))]) == pytest.approx(
        (20 + level_db(before[RATE:]) - level_db(after[RATE:])) / 2
    )
    silent = np.zeros(RATE, dtype=np.float32)
    assert quieter_per_second(silent, silent, [(0, RATE)]) is None
    assert quieter_per_second(before, after, [(RATE, RATE)]) is None


def capture_split(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Records what `score_mix` hands to `split`."""
    seen = {}
    real = score.split

    def spy(config, echo, voice, reference):
        seen.update(echo=echo, voice=voice, reference=reference)
        return real(config, echo, voice, reference)

    monkeypatch.setattr(score, "split", spy)
    return seen


@pytest.mark.parametrize("voice_seconds", [3, 8])
def test_score_mix_layout_and_levels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, voice_seconds: float
) -> None:
    echo = echo_take(tmp_path / "e", seconds=10)
    voice = voice_take(tmp_path / "v", seconds=voice_seconds)
    seen = capture_split(monkeypatch)
    result = score_mix(ALL_OFF, echo, voice, 6.0)

    half = 5 * RATE
    end = half + min(voice_seconds, 5) * RATE  # a short voice cuts the echo; a long one is cut
    assert len(seen["echo"]) == len(seen["voice"]) == len(seen["reference"]) == end
    assert np.all(seen["voice"][:half] == 0)
    over = slice(half, end)
    assert level_db(seen["voice"][over]) - level_db(seen["echo"][over]) == pytest.approx(
        6.0, abs=0.01
    )
    assert result.case == "e + v, voice +6 dB"
    for figure in (
        result.stream_alone_quieter,
        result.stream_under_voice_quieter,
        result.voice_quieter,
    ):
        assert figure == pytest.approx(0.0, abs=0.01)
    assert result.cap_triggers == 0


def test_score_mix_keeps_a_loud_mix_below_full_scale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = np.random.default_rng(4)
    reference = stream(10, rng)
    loud = scaled_to(through_room(reference, rng), -12)
    echo = write_take(tmp_path / "e", "echo", loud, reference, [], "2026-12-07T10:00:00+00:00")
    voice = voice_take(tmp_path / "v")
    seen = capture_split(monkeypatch)
    result = score_mix(ALL_OFF, echo, voice, 12.0)
    assert np.max(np.abs(seen["echo"]) + np.abs(seen["voice"])) <= score.FULL_SCALE + 1e-6
    assert result.voice_quieter == pytest.approx(0.0, abs=0.01)
    assert result.stream_under_voice_quieter == pytest.approx(0.0, abs=0.01)


def test_score_mix_with_the_default_config(tmp_path: Path) -> None:
    echo = echo_take(tmp_path / "e")
    voice = voice_take(tmp_path / "v")
    result = score_mix(Config(), echo, voice, 6.0)
    assert result.stream_alone_quieter >= 15.0
    assert result.stream_under_voice_quieter >= 8.0
    assert result.voice_quieter <= 6.0
    assert -60 < result.peak_dbfs <= 0


def test_score_mix_refuses_takes_that_cannot_be_scored(tmp_path: Path) -> None:
    echo = echo_take(tmp_path / "e", seconds=6)
    voice = voice_take(tmp_path / "v")
    with pytest.raises(ValueError, match="needs at least 8 s"):
        score_mix(Config(), echo, voice, 0.0)
    long_echo = echo_take(tmp_path / "e2")
    short_voice = voice_take(tmp_path / "v2", seconds=0.5)
    with pytest.raises(ValueError, match="needs at least 1 s"):
        score_mix(Config(), long_echo, short_voice, 0.0)
    with pytest.raises(ValueError, match="not a voice take"):
        score_mix(Config(), long_echo, long_echo, 0.0)


def test_score_labelled(tmp_path: Path) -> None:
    take = mixed_take(tmp_path / "m")
    plain = score_labelled(ALL_OFF, take)
    assert plain.stream_alone_quieter == pytest.approx(0.0, abs=0.01)
    assert plain.case == "m"
    cleaned = score_labelled(Config(), take)
    assert cleaned.stream_alone_quieter >= 15.0
    assert cleaned.stream_under_voice_quieter is None and cleaned.voice_quieter is None


def test_score_labelled_skips_the_settling_seconds(tmp_path: Path) -> None:
    take = mixed_take(tmp_path / "m")
    take.labels = [Label(0, 3, "speakers_only"), Label(4, 6, "voice_over_speakers")]
    assert score_labelled(Config(), take).stream_alone_quieter is None
    with pytest.raises(ValueError, match="only mixed and problem"):
        score_labelled(Config(), echo_take(tmp_path / "e"))


def test_score_corpus_with_only_a_labelled_take(corpus: Path) -> None:
    """The corpus as it is today: one mixed take, no echo or voice takes."""
    mixed_take(corpus / "m")
    assert score.count_cases() == 1
    scores = score.score_corpus(Config())
    assert [s.case for s in scores] == ["m"]


def test_score_corpus_every_case(full_corpus: Path) -> None:
    assert score.count_cases() == len(score.VOICE_OVER_ECHO_DB) + 1
    scores = score.score_corpus(Config())
    assert [s.case for s in scores] == [
        "echo + voice, voice +0 dB",
        "echo + voice, voice +6 dB",
        "echo + voice, voice +12 dB",
        "mixed",
    ]


def test_score_corpus_when_empty(corpus: Path) -> None:
    assert score.count_cases() == 0
    assert score.score_corpus(Config()) == []


def first_take() -> takes.Take | None:
    found = [t for t in takes.corpus() if t.folder.name.endswith("_first-take")]
    return found[0] if found else None


@pytest.mark.skipif(first_take() is None, reason="the first take is not in data/corpus")
def test_first_real_take_reproduces_the_measured_figure() -> None:
    """DESIGN.md: default config, 18.2 dB quieter, per-second average over seconds 3 to 10."""
    take = first_take()
    assert take is not None
    result = score_labelled(Config.load(), take)
    assert result.stream_alone_quieter == pytest.approx(18.2, abs=0.05)
    assert result.cap_triggers == 0
    assert result.voice_quieter is None
