"""The watcher's rules on made-up numbers and made-up sound: each sign firing and not
firing, runs in a row, settling, the clip limits, and the leak measure on the first
real take when it is there. Nothing is played or recorded."""

import dataclasses

import numpy as np
import pytest
from signals import scaled_to, speechy, stream, through_room

from noirate import pipeline, takes, watch
from noirate.audio import RATE, level_db
from noirate.config import Config
from noirate.watch import Event, Second, Watcher, measure_leak

HEALTHY = Second(
    elapsed_s=1.0,
    mic_dbfs=-50.0,
    reference_dbfs=-40.0,
    cleaned_dbfs=-65.0,
    cap_triggers=0,
    peak_dbfs=-30.0,
    mic_peak_dbfs=-20.0,
    blocks=100,
    silenced=0,
    slowest_ms=1.0,
    noirate_io_dropped=0,
    noirate_io_filled=0,
)


def seconds(count: int, start: int = 1, **changes) -> list[Second]:
    """`count` whole seconds from `start`, healthy unless changed."""
    return [
        dataclasses.replace(HEALTHY, elapsed_s=float(s), **changes)
        for s in range(start, start + count)
    ]


def check(watcher: Watcher, many: list[Second]) -> list[Event]:
    found = []
    for second in many:
        found += watcher.check_second(second)
    return found


def test_healthy_seconds_raise_nothing() -> None:
    assert check(Watcher(), seconds(60)) == []


# ------------------------------------------------------------------------------ voice cut

CUT = {"reference_dbfs": -120.0, "mic_dbfs": -35.0, "cleaned_dbfs": -45.0}


def test_voice_cut_needs_two_seconds_in_a_row_and_reports_once_per_run() -> None:
    watcher = Watcher()
    many = seconds(5) + seconds(1, start=6, **CUT) + seconds(1, start=7)
    many += seconds(4, start=8, **CUT) + seconds(1, start=12) + seconds(2, start=13, **CUT)
    found = check(watcher, many)
    assert [e.sign for e in found] == ["voice_cut", "voice_cut"]
    assert [e.elapsed_s for e in found] == [9.0, 14.0]  # 6 alone did not; 8-11 once
    assert found[0].numbers["cut_db"] == 10.0
    assert "10.0 dB quieter" in found[0].detail


@pytest.mark.parametrize(
    "changes",
    [
        {"reference_dbfs": -60.0},  # the speakers were playing
        {"mic_dbfs": -46.0, "cleaned_dbfs": -60.0},  # nobody talking
        {"cleaned_dbfs": -41.0},  # only 6 dB quieter
    ],
)
def test_voice_cut_does_not_fire(changes: dict) -> None:
    assert check(Watcher(), seconds(5, **(CUT | changes))) == []


# ------------------------------------------------------------------------------- too loud


def test_too_loud_on_a_cap_trigger() -> None:
    (found,) = check(Watcher(), seconds(1, cap_triggers=2))
    assert found.sign == "too_loud"
    assert "safety cap triggered 2 times" in found.detail
    assert "-30.0 dBFS" in found.detail and "-20.0 dBFS" in found.detail
    assert found.numbers["mic_peak_dbfs"] == -20.0


def test_a_cap_trigger_on_comfort_noise_is_not_too_loud() -> None:
    """2026-12-07: 764 triggers in one session, every one on the canceller's comfort
    noise (at most -59.8 dBFS) over a microphone that had gone silent."""
    assert check(Watcher(), seconds(3, cap_triggers=80, capped_from_dbfs=-59.8)) == []
    assert check(Watcher(), seconds(3, cap_triggers=80, capped_from_dbfs=-50.0)) == []
    (found,) = check(Watcher(), seconds(1, cap_triggers=1, capped_from_dbfs=-49.9))
    assert found.sign == "too_loud" and found.numbers["capped_from_dbfs"] == -49.9


def test_too_loud_when_the_output_is_well_above_the_microphone() -> None:
    (found,) = check(Watcher(), seconds(1, peak_dbfs=-0.5, mic_peak_dbfs=-6.0))
    assert found.sign == "too_loud"
    assert found.numbers["peak_dbfs"] == -0.5 and found.numbers["mic_peak_dbfs"] == -6.0
    assert "5.5 dB louder than the microphone" in found.detail
    assert "-0.5 dBFS" in found.detail and "-6.0 dBFS" in found.detail


@pytest.mark.parametrize("mic_peak_dbfs", [0.0, -0.8, -1.0])
def test_a_loud_sample_is_fine_when_the_microphone_was_as_loud(mic_peak_dbfs: float) -> None:
    """2026-12-07: three clips at 0.0 dBFS where the microphone itself peaked at -0.8 to
    0.0 dBFS. Exactly 1 dB above the microphone is still fine."""
    assert check(Watcher(), seconds(3, peak_dbfs=0.0, mic_peak_dbfs=mic_peak_dbfs)) == []


def test_a_sample_at_exactly_minus_1_dbfs_is_fine() -> None:
    assert check(Watcher(), seconds(3, peak_dbfs=-1.0, mic_peak_dbfs=-40.0)) == []


# -------------------------------------------------------------------------- broken stream


@pytest.mark.parametrize(
    "changes, words",
    [
        ({"silenced": 1}, "1 block was replaced with silence"),
        ({"noirate_io_dropped": 3}, "noirate-io dropped 3 capture blocks"),
        ({"blocks": 97}, "97 blocks arrived"),
        ({"blocks": 103}, "103 blocks arrived"),
    ],
)
def test_broken_stream_fires(changes: dict, words: str) -> None:
    found = check(Watcher(), seconds(3) + seconds(1, start=4, **changes))
    assert len(found) == 1 and found[0].sign == "broken_stream" and found[0].elapsed_s == 4.0
    assert words in found[0].detail


def test_a_silent_microphone_is_a_broken_stream_after_the_first_2_s() -> None:
    """A session's first 100 to 150 ms of microphone are nothing; later, silence means
    Core Audio filled it in."""
    assert check(Watcher(), seconds(2, mic_silent=15)) == []
    (found,) = check(Watcher(), seconds(2) + seconds(1, start=3, mic_silent=27))
    assert found.sign == "broken_stream" and found.numbers["mic_silent"] == 27
    assert "the microphone delivered nothing for 27 blocks (270 ms)" in found.detail


def test_a_gap_in_the_input_is_a_broken_stream() -> None:
    (found,) = check(Watcher(), seconds(1, noirate_io_gaps=1))
    assert found.sign == "broken_stream" and found.numbers["noirate_io_gaps"] == 1
    assert "Core Audio left 1 gap in the input" in found.detail


def test_98_to_102_blocks_are_fine() -> None:
    assert check(Watcher(), seconds(2, blocks=98) + seconds(2, start=3, blocks=102)) == []


def test_block_counts_are_not_judged_in_the_first_2_s() -> None:
    """The first second of a real session had 93 blocks with nothing lost."""
    assert check(Watcher(), seconds(2, blocks=93)) == []
    late = check(Watcher(), seconds(2) + seconds(1, start=3, blocks=93))
    assert [event.sign for event in late] == ["broken_stream"]


def test_silence_filled_in_counts_only_after_the_first_2_s() -> None:
    watcher = Watcher()
    assert check(watcher, seconds(2, noirate_io_filled=14)) == []  # starting up
    found = check(watcher, seconds(1, start=3, noirate_io_filled=1))
    assert [e.sign for e in found] == ["broken_stream"]
    assert "noirate-io filled in silence 1 time" in found[0].detail


def test_the_part_second_at_the_end_is_not_counted_short() -> None:
    watcher = Watcher()
    last = dataclasses.replace(HEALTHY, elapsed_s=5.5, blocks=50)
    assert check(watcher, seconds(5) + [last]) == []


# ----------------------------------------------------------------------------------- slow


def test_slow_over_5_ms_only() -> None:
    found = check(Watcher(), seconds(1, slowest_ms=5.0) + seconds(1, start=2, slowest_ms=6.75))
    assert [(e.sign, e.elapsed_s) for e in found] == [("slow", 2.0)]
    assert "6.75 ms" in found[0].detail


# ------------------------------------------------------------------------------ the leak


def made_up(seed: int, voice_db: float | None) -> dict[str, np.ndarray]:
    """2 s of a made-up speaker feed through a made-up room, optionally with a made-up
    voice `voice_db` louder than the echo, and outputs: clean (the echo 30 dB down),
    leaking (3 dB down) and the raw microphone (a full leak)."""
    rng = np.random.default_rng(seed)
    reference = stream(LEAK_SECONDS, rng)
    echo = through_room(reference, rng)
    hiss = (10 ** (-70 / 20) * rng.standard_normal(len(echo))).astype(np.float32)
    voice = np.zeros_like(echo)
    if voice_db is not None:
        voice = scaled_to(speechy(LEAK_SECONDS, rng), level_db(echo) + voice_db)
    mic = echo + voice
    return {
        "reference": reference,
        "mic": mic,
        "clean": voice + np.float32(0.03) * echo + hiss,
        "leaking": voice + np.float32(0.7) * echo + hiss,
    }


LEAK_SECONDS = watch.LEAK_WINDOW_SECONDS


@pytest.mark.parametrize("voice_db", [None, 0.0, 6.0])
def test_leak_measure_tells_clean_from_leaking(voice_db: float | None) -> None:
    sound = made_up(1, voice_db)
    clean = measure_leak(sound["mic"], sound["reference"], sound["clean"])
    leaking = measure_leak(sound["mic"], sound["reference"], sound["leaking"])
    full = measure_leak(sound["mic"], sound["reference"], sound["mic"])
    assert clean.removed_db is not None and clean.removed_db > watch.LEAK_REMOVED_DB + 4
    assert leaking.removed_db is not None and leaking.removed_db < watch.LEAK_REMOVED_DB - 2
    assert full.removed_db == pytest.approx(0.0, abs=0.1)
    assert 29.0 <= clean.lag_ms <= 33.0  # the made-up room: left 30 ms away, right 32 ms


def test_leak_is_not_judged_when_a_voice_drowns_the_speakers() -> None:
    sound = made_up(2, 25.0)
    leak = measure_leak(sound["mic"], sound["reference"], sound["mic"])
    assert leak.removed_db is None and "too little" in leak.why_not


def test_leak_is_not_judged_with_the_speakers_silent() -> None:
    sound = made_up(3, 0.0)
    silent = np.zeros_like(sound["reference"])
    leak = measure_leak(sound["mic"], silent, sound["mic"])
    assert leak.removed_db is None and "silent" in leak.why_not


def windows(watcher: Watcher, sound: dict, which: list[str], start: float) -> list[Event]:
    found = []
    for i, name in enumerate(which):
        found += watcher.check_leak(start + i, sound["mic"], sound["reference"], sound[name])
    return found


def test_leak_needs_two_windows_in_a_row_and_reports_once_per_run() -> None:
    sound = made_up(4, 0.0)
    watcher = Watcher()
    order = ["leaking", "clean", "leaking", "leaking", "leaking", "clean", "leaking", "leaking"]
    found = windows(watcher, sound, order, start=10.0)
    assert [(e.sign, e.elapsed_s) for e in found] == [
        ("speaker_sound_in_output", 13.0),
        ("speaker_sound_in_output", 17.0),
    ]
    assert found[0].numbers["removed_db"] < watch.LEAK_REMOVED_DB
    assert "Speaker sound was leaking" in found[0].detail


def test_leak_is_not_judged_while_settling() -> None:
    sound = made_up(5, None)
    watcher = Watcher()
    # Windows ending at 2..6 s start inside the first 5 s; the one ending at 7 s does not.
    assert windows(watcher, sound, ["mic"] * 5, start=2.0) == []
    found = windows(watcher, sound, ["mic"] * 2, start=7.0)
    assert [e.elapsed_s for e in found] == [8.0]


def first_take() -> takes.Take | None:
    folder = takes.CORPUS / "2026-12-07_172424_first-take"
    return takes.load(folder) if (folder / takes.TAKE_FILE).is_file() else None


TAKE = first_take()


@pytest.mark.skipif(TAKE is None, reason="the first take is not in data/corpus")
def test_first_take_raw_mic_leaks_and_cleaned_output_does_not() -> None:
    """The calibration in watch.py: speakers only 0-10 s, talking over them 12-28 s."""
    assert TAKE is not None
    mic, reference = TAKE.mic(), TAKE.reference()
    length = min(len(mic), len(reference))
    cleaned, _ = pipeline.run(Config.load(), mic[:length], reference[:length])
    mic, reference = mic[: len(cleaned)], reference[: len(cleaned)]
    window = int(LEAK_SECONDS * RATE)
    judged = {"speakers": [], "talking": []}
    for start in [*range(9), *range(12, 27)]:
        part = slice(start * RATE, start * RATE + window)
        out = measure_leak(mic[part], reference[part], cleaned[part])
        full = measure_leak(mic[part], reference[part], mic[part])
        if out.removed_db is None:
            continue
        judged["speakers" if start < 9 else "talking"].append(out.removed_db)
        assert full.removed_db == pytest.approx(0.0, abs=0.1)
    print({name: sorted(values) for name, values in judged.items()})
    assert len(judged["speakers"]) == 9 and len(judged["talking"]) >= 5
    assert min(judged["speakers"] + judged["talking"]) > watch.LEAK_REMOVED_DB + 4


# ----------------------------------------------------------------------------------- clips


def event(at: float, sign: watch.Sign = "broken_stream") -> Event:
    return Event(sign, at, "made up")


def test_one_clip_a_minute() -> None:
    watcher = Watcher()
    due = [watcher.clip_due(event(at)) for at in (10.0, 30.0, 69.9, 70.0, 75.0, 130.0)]
    assert due == [True, False, False, True, False, True]


def test_at_most_20_clips_a_session() -> None:
    watcher = Watcher()
    due = [watcher.clip_due(event(60.0 * i)) for i in range(25)]
    assert due.count(True) == watch.CLIPS_PER_SESSION == 20
    assert due[:20] == [True] * 20 and watcher.clips == 20


def test_slow_never_starts_a_clip_and_uses_up_nothing() -> None:
    watcher = Watcher()
    assert "slow" not in watch.CLIP_SIGNS
    assert watcher.clip_due(event(10.0, "slow")) is False
    assert watcher.clip_due(event(20.0)) is True  # not held back by the slow block
    assert watcher.clip_due(event(85.0, "slow")) is False
    assert watcher.clip_due(event(90.0)) is True
    assert watcher.clips == 2
