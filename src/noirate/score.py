"""Scores a config against recordings. Method in DESIGN.md, "Getting better over time".

The core trick: mix a real `echo` take with a real `voice` take in software, run the
pipeline twice, the second time with the voice flipped upside down. Adding the two
outputs cancels the voice and leaves what remains of the stream; subtracting does the
opposite. That gives separate numbers for each without anyone listening.

How the figures are averaged, deliberately:

- **Stream figures are per-second averages.** The range is cut into whole seconds (a
  remainder shorter than a second joins the last one), each second's "dB quieter" is
  worked out on its own, and those are averaged. Every second counts the same, so a
  quiet passage that leaks counts as much as a loud one; an average over the whole
  range would be dominated by the loudest seconds and read higher (20.6 against 18.2
  dB on the first take). Seconds where the microphone is digitally silent are left
  out: there is nothing to remove.
- **The voice figure is one average over the whole overlap.** Speech has pauses, and in
  a pause the "voice" is only room hiss: a per-second figure there would measure what
  happens to hiss, not to the voice. Over the whole range, the loud speech dominates.
- **The first `SETTLE_SECONDS` of every recording are not measured**, because the
  canceller is still learning the room then. Live, it learns once per session.
"""

from dataclasses import dataclass
from itertools import pairwise
from typing import NamedTuple

import numpy as np

from noirate import pipeline, takes
from noirate.audio import BLOCK, RATE, SILENCE_DB, level_db
from noirate.config import Config
from noirate.pipeline import PipelineStats
from noirate.takes import Take

SETTLE_SECONDS = 3.0  # not measured at the start of a recording: the canceller is learning
VOICE_OVER_ECHO_DB = (0.0, 6.0, 12.0)  # level differences each echo and voice pair is mixed at
MIN_MEASURED_SECONDS = 1.0  # the least a mix must leave to measure, alone and under the voice
LABELLED_KINDS = ("mixed", "problem")
FULL_SCALE = 0.99  # a mix is kept below this, so neither run of the split is clamped


@dataclass(frozen=True)
class Score:
    """All figures in dB. "Quieter" is input level minus output level: higher is better
    for the stream, lower is better for the voice. None: this case cannot measure it."""

    case: str  # which takes, at what level difference
    stream_alone_quieter: float | None
    stream_under_voice_quieter: float | None
    voice_quieter: float | None
    cap_triggers: int
    peak_dbfs: float


class Split(NamedTuple):
    """What `split` separates. `stats` belong to the plain run (echo plus voice), which
    is the run that matches a real microphone."""

    stream: np.ndarray
    voice: np.ndarray
    output: np.ndarray
    stats: PipelineStats


def split(config: Config, echo: np.ndarray, voice: np.ndarray, reference: np.ndarray) -> Split:
    """Returns (what is left of the stream, what is left of the voice, plain output,
    stats of the plain run).

    Runs the pipeline on echo + voice and on echo - voice. Half the sum of the outputs
    is what is left of the stream, half the difference what is left of the voice. This
    is exact for processing that is linear (and the same both times), and gets less
    trustworthy the less linear the processing is.

    Measured on made-up signals (2026-12-07): with echo cancellation off, high-pass and
    noise suppression included, both parts come back within 1 dB. With it on, the
    canceller's suppressor treats echo + voice and echo - voice slightly differently,
    so some voice ends up in the stream estimate: it reads about 22 dB below the voice
    whatever the true echo is (a true -80 dBFS echo under a -42 dBFS voice read as -66).
    So `stream_under_voice_quieter` cannot show much more than the voice's level over
    the echo plus 22 dB (22, 28 and 34 dB at 0, 6 and 12), and a figure near that is
    "at least this good", not a measurement. Gain control
    and the safety cap stepping in make it worse.

    echo, voice: shape (frames,); reference: shape (frames, 2), the same length. As in
    `pipeline.run`, a trailing partial 10 ms block is dropped from the outputs.
    """
    echo = np.asarray(echo, dtype=np.float32)
    voice = np.asarray(voice, dtype=np.float32)
    if echo.shape != voice.shape:
        raise ValueError(
            f"The echo has shape {echo.shape} and the voice {voice.shape}; they must match."
        )
    plus, stats = pipeline.run(config, echo + voice, reference)
    minus, _ = pipeline.run(config, echo - voice, reference)
    return Split((plus + minus) / 2, (plus - minus) / 2, plus, stats)


def _seconds(start: int, end: int) -> list[tuple[int, int]]:
    """Cuts samples start..end into whole seconds; a remainder joins the last second."""
    count = max(1, (end - start) // RATE)
    edges = [start + k * RATE for k in range(count)] + [end]
    return list(pairwise(edges))


def quieter_per_second(
    before: np.ndarray, after: np.ndarray, ranges: list[tuple[int, int]]
) -> float | None:
    """The per-second average of how much quieter `after` is than `before` over the
    given sample ranges, pooled (every second counts once). None if nothing to measure."""
    differences = []
    for start, end in ranges:
        if end <= start:
            continue
        for a, b in _seconds(start, end):
            level_in = level_db(before[a:b])
            if level_in <= SILENCE_DB:
                continue
            differences.append(level_in - level_db(after[a:b]))
    return float(np.mean(differences)) if differences else None


def quieter_whole(before: np.ndarray, after: np.ndarray, start: int, end: int) -> float | None:
    """How much quieter `after` is than `before`, as one average over start..end."""
    if end <= start:
        return None
    return level_db(before[start:end]) - level_db(after[start:end])


def peak_dbfs(peak: float) -> float:
    """The loudest sample, 0..1, in dBFS; silence is -120."""
    return max(SILENCE_DB, 20 * float(np.log10(peak))) if peak > 0 else SILENCE_DB


def _recording(take: Take) -> tuple[np.ndarray, np.ndarray]:
    """A take's microphone and reference, trimmed to the shorter of the two."""
    mic, reference = take.mic(), take.reference()
    length = min(len(mic), len(reference))
    return mic[:length], reference[:length]


def score_mix(config: Config, echo: Take, voice: Take, voice_over_echo_db: float) -> Score:
    """Scores one echo take with one voice take laid over its second half, the voice
    scaled to sit `voice_over_echo_db` above the echo at the microphone.

    Layout: the echo take's first half (rounded down to a 10 ms block) is the stream
    alone; it lets the canceller settle and gives `stream_alone_quieter`, measured from
    `SETTLE_SECONDS` to the half. The voice take's microphone starts at the half. If the
    voice is longer than the second half, its end is cut off; if it is shorter, the echo
    is cut off where the voice ends, so the mix always ends with the voice. The voice
    take's own reference is not used (its speakers were silent); the echo take's is.

    Levels: the voice is scaled so that its average power over the overlap, pauses
    included, is `voice_over_echo_db` above the echo's over the same samples. If echo
    and voice together could pass full scale, both are turned down by the same amount
    until they fit (the reference is left alone), since clamping would break the split.
    """
    for take, kind in ((echo, "echo"), (voice, "voice")):
        if take.kind != kind:
            raise ValueError(f"{take.folder.name} is a {take.kind} take, not a {kind} take.")
    echo_mic, reference = _recording(echo)
    voice_mic = voice.mic()

    half = len(echo_mic) // 2 // BLOCK * BLOCK
    settle = int(SETTLE_SECONDS * RATE)
    least = int(MIN_MEASURED_SECONDS * RATE)
    if half - settle < least:
        need = 2 * (SETTLE_SECONDS + MIN_MEASURED_SECONDS)
        raise ValueError(
            f"The echo take {echo.folder.name} is {len(echo_mic) / RATE:.1f} s long; scoring "
            f"needs at least {need:.0f} s. Record a longer one or move it out of the corpus."
        )
    overlap = min(len(voice_mic), len(echo_mic) - half) // BLOCK * BLOCK
    if overlap < least:
        raise ValueError(
            f"The voice take {voice.folder.name} is {len(voice_mic) / RATE:.1f} s long; "
            f"scoring needs at least {MIN_MEASURED_SECONDS:.0f} s. Record a longer one."
        )
    end = half + overlap
    echo_mic, reference = echo_mic[:end], reference[:end]

    placed = np.zeros(end, dtype=np.float32)
    voice_part = voice_mic[:overlap].astype(np.float64)
    if level_db(voice_part) <= SILENCE_DB:
        raise ValueError(
            f"The voice take {voice.folder.name} is silent where it would be mixed in. "
            "Check its mic.wav, or move it out of the corpus."
        )
    gain_db = level_db(echo_mic[half:end]) + voice_over_echo_db - level_db(voice_part)
    placed[half:end] = voice_part * 10 ** (gain_db / 20)
    # Clamping is not the same for echo + voice and echo - voice, so it would break the
    # split. If either could pass full scale, turn the microphone side down to fit.
    loudest = float(np.max(np.abs(echo_mic) + np.abs(placed)))
    if loudest > FULL_SCALE:
        echo_mic = (echo_mic * (FULL_SCALE / loudest)).astype(np.float32)
        placed *= np.float32(FULL_SCALE / loudest)

    stream_left, voice_left, _, stats = split(config, echo_mic, placed, reference)
    return Score(
        case=f"{echo.folder.name} + {voice.folder.name}, voice {voice_over_echo_db:+g} dB",
        stream_alone_quieter=quieter_per_second(echo_mic, stream_left, [(settle, half)]),
        stream_under_voice_quieter=quieter_per_second(echo_mic, stream_left, [(half, end)]),
        voice_quieter=quieter_whole(placed, voice_left, half, end),
        cap_triggers=stats.cap_triggers,
        peak_dbfs=peak_dbfs(stats.peak),
    )


def score_labelled(config: Config, take: Take) -> Score:
    """Scores a `mixed` or `problem` take on its labelled speakers_only ranges.

    `stream_alone_quieter` is the per-second average over all speakers_only ranges
    together, each cut to start no earlier than `SETTLE_SECONDS` into the recording and
    to end at the recording's end. With nothing left to measure it is None. The voice
    cannot be separated from the stream in a real mixed recording, so the other two
    figures are None. Cap triggers and peak cover the whole recording.
    """
    if take.kind not in LABELLED_KINDS:
        raise ValueError(
            f"{take.folder.name} is a {take.kind} take; only mixed and problem takes are "
            "scored on their labels."
        )
    mic, reference = _recording(take)
    out, stats = pipeline.run(config, mic, reference)
    settle = int(SETTLE_SECONDS * RATE)
    ranges = [
        (max(round(label.start * RATE), settle), min(round(label.end * RATE), len(out)))
        for label in take.labels
        if label.what == "speakers_only"
    ]
    return Score(
        case=take.folder.name,
        stream_alone_quieter=quieter_per_second(mic, out, ranges),
        stream_under_voice_quieter=None,
        voice_quieter=None,
        cap_triggers=stats.cap_triggers,
        peak_dbfs=peak_dbfs(stats.peak),
    )


def count_cases() -> int:
    """How many cases `score_corpus` would score, without scoring any."""
    found = takes.corpus()
    echoes = sum(take.kind == "echo" for take in found)
    voices = sum(take.kind == "voice" for take in found)
    labelled = sum(take.kind in LABELLED_KINDS for take in found)
    return echoes * voices * len(VOICE_OVER_ECHO_DB) + labelled


def score_corpus(config: Config) -> list[Score]:
    """Every case the corpus allows: each echo take with each voice take at each level
    difference in `VOICE_OVER_ECHO_DB`, plus every labelled (mixed or problem) take.
    Empty if the corpus has none of these. Order: mixes oldest echo first, then labelled
    takes oldest first."""
    found = takes.corpus()
    echoes = [take for take in found if take.kind == "echo"]
    voices = [take for take in found if take.kind == "voice"]
    scores = [
        score_mix(config, echo, voice, db)
        for echo in echoes
        for voice in voices
        for db in VOICE_OVER_ECHO_DB
    ]
    scores += [score_labelled(config, take) for take in found if take.kind in LABELLED_KINDS]
    return scores
