"""Watching a live session's numbers for signs of a problem.

Rules and thresholds are written down in DESIGN.md under "Watching for problems";
change them there and here together. This module only decides; `live` owns the sound
and saves the clips. Nothing here may run on the audio loop: checks that need sound
(the leak check) are given a copy and run on their own thread.

A rule that needs some seconds in a row reports once when the run reaches that length,
and again only after the run has been broken. The other rules report every second they
see something, so the numbers of each second are in events.jsonl.
"""

from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from noirate.audio import RATE, lag_ms, level_db

Sign = Literal["speaker_sound_in_output", "voice_cut", "too_loud", "broken_stream", "slow"]

# Starting values; see the table in DESIGN.md.
SETTLE_SECONDS = 5.0
LEAK_WINDOW_SECONDS = 2.0
# The leak check, calibrated on the first take (data/corpus/..._first-take) on
# 2026-12-07 with the default config, 2 s windows a second apart.
#
# The `lag_ms` clarity figure cannot tell a leak from a working canceller: speaker feed
# against the raw microphone (a full leak) gave 53 to 84 in the speakers-only part
# (0-10 s) and 12 to 78 while someone talked (12-28 s); against the cleaned output it gave
# 7 to 44 and 8 to 77. Its peak is just as sharp for a leftover 18 dB down, and a voice
# makes it swing both ways. So clarity only decides whether the feed can be found in
# the microphone at all (LEAK_CLARITY, the "clear match" line of `lag_ms`).
#
# What is judged instead is how much of the speaker sound in the microphone is gone
# from the output: the power that follows the feed linearly (coherence, debiased),
# in the microphone over the same in the output. A voice does not follow the feed, so
# it does not count as leaked sound. On the first take: 24 to 40 dB removed with only
# the speakers playing, 12 to 18 dB while talking; made-up leaks of 25, 50, 70 and 100%
# of the microphone read 12, 6, 3 and 0 dB in both parts. Windows where the speaker
# sound is less than LEAK_MIN_ECHO_SHARE_DB of the microphone are not judged: there a
# voice drowns the measure (6 to -1 dB on the cleaned output while talking loudly over
# quiet music).
LEAK_CLARITY = 8.0
LEAK_MIN_ECHO_SHARE_DB = -13.0  # judged windows of the first take: -1 to -13 dB
LEAK_REMOVED_DB = 6.0  # less removed than this is a leak; full leak 0, working 12+
LEAK_SEGMENT = 2048  # FFT frames for the coherence, about 43 ms
LEAK_WINDOWS_IN_A_ROW = 2
SPEAKERS_SILENT_DBFS = -80.0
VOICE_PRESENT_DBFS = -45.0
VOICE_CUT_DB = 6.0
VOICE_CUT_SECONDS = 2
PEAK_DBFS = -1.0
# A loud cleaned sample counts only if it is this much above the loudest raw microphone
# sample of the same second. On 2026-12-07 three clips were saved for cleaned samples at
# 0.0 dBFS, and each time the raw microphone itself had peaked at -0.8 to 0.0 dBFS: the
# input clipped and the output only matched it.
PEAK_ABOVE_MIC_DB = 1.0
# A 10 ms microphone block quieter than this means the microphone delivered nothing: on
# all 17 clips of 2026-12-07 a working microphone's quietest block was -52 to -77 dBFS
# (room noise), and blocks below -80 came only where Core Audio filled the input with
# zeros (session starts, gaps in the input, 6.5 s of the 20:56 clip).
MIC_SILENT_DBFS = -80.0
# A cap trigger only counts as "too loud" if the block it turned down was louder than
# this before. On 2026-12-07 the cap triggered 764 times in one session, and in every
# triggered block on the clips the canceller's output was at most -59.8 dBFS: its comfort
# noise, over a microphone that had gone silent. Nothing that quiet is a loud noise.
CAP_AUDIBLE_DBFS = -50.0
BLOCKS_PER_SECOND = (98, 102)
STARTUP_FILL_SECONDS = 2.0
SLOW_BLOCK_MS = 5.0

CLIP_BEFORE_SECONDS = 20.0
CLIP_AFTER_SECONDS = 10.0
CLIP_MIN_GAP_SECONDS = 60.0
CLIPS_PER_SESSION = 20
# The signs that may start a clip. "slow" is only logged: on 2026-12-07 eight clips were
# saved for blocks of 5.1 to 14.0 ms and none had anything to hear; the one slow block
# that lost sound was caught as "broken_stream" too.
CLIP_SIGNS: frozenset[Sign] = frozenset(
    {"speaker_sound_in_output", "voice_cut", "too_loud", "broken_stream"}
)

# A line of metrics that covers less than this is the part-second at the end of a
# session; its block count says nothing about the stream.
_FULL_SECOND = 0.99


@dataclass(frozen=True)
class Second:
    """One second of a live session, as the loop measured it."""

    elapsed_s: float
    mic_dbfs: float
    reference_dbfs: float
    cleaned_dbfs: float
    cap_triggers: int
    peak_dbfs: float  # the loudest cleaned sample
    mic_peak_dbfs: float  # the loudest raw microphone sample
    blocks: int
    silenced: int
    slowest_ms: float
    noirate_io_dropped: int
    noirate_io_filled: int  # times noirate-io played silence because no block was waiting
    noirate_io_gaps: int = 0  # gaps Core Audio left in the input, as noirate-io reported
    mic_silent: int = 0  # microphone blocks below MIC_SILENT_DBFS: it delivered nothing
    # The loudest block the safety cap turned down, as it was before; None if not known,
    # and then every cap trigger counts as too loud.
    capped_from_dbfs: float | None = None


@dataclass(frozen=True)
class Event:
    """One detection: what was seen, when, and the numbers behind it."""

    sign: Sign
    elapsed_s: float
    detail: str  # a sentence a person can read
    numbers: dict[str, float] = field(default_factory=dict)


# ------------------------------------------------------------------------ the leak measure


@dataclass(frozen=True)
class Leak:
    """What the leak measure found in one window. `removed_db` is None when the window
    could not be judged, and `why_not` says why."""

    removed_db: float | None
    echo_share_db: float | None  # the speaker sound's share of the microphone
    lag_ms: float
    clarity: float
    reference_dbfs: float
    why_not: str = ""


def _segments(signal: np.ndarray, size: int) -> np.ndarray:
    """Hann-windowed frames of `size`, half overlapping, as rows."""
    hop = size // 2
    count = (len(signal) - size) // hop + 1
    starts = hop * np.arange(count)
    return signal[starts[:, None] + np.arange(size)[None, :]] * np.hanning(size)


def _followed_power(reference: np.ndarray, signal: np.ndarray) -> tuple[float, float]:
    """How much of `signal`'s power follows `reference` linearly, and its whole power.

    Per frequency, the coherence of the two times the signal's power is the part a
    filter on the reference could produce. With K frames averaged, unrelated signals
    still show a coherence of about 1/K; that is taken off. Half-overlapping Hann frames
    behave like 0.95 K independent ones (measured on made-up noise, 2026-12-07).
    """
    ref = np.fft.rfft(_segments(reference, LEAK_SEGMENT), axis=1)
    sig = np.fft.rfft(_segments(signal, LEAK_SEGMENT), axis=1)
    count = 0.95 * ref.shape[0]
    ref_power = np.mean(np.abs(ref) ** 2, axis=0)
    sig_power = np.mean(np.abs(sig) ** 2, axis=0)
    cross = np.mean(sig * np.conj(ref), axis=0)
    coherence = np.abs(cross) ** 2 / (ref_power * sig_power + 1e-30)
    unbiased = np.clip((count * coherence - 1) / (count - 1), 0.0, 1.0)
    return float(np.sum(unbiased * sig_power)), float(np.sum(sig_power))


def measure_leak(mic: np.ndarray, reference: np.ndarray, cleaned: np.ndarray) -> Leak:
    """How many dB of the speaker sound in the microphone are gone from the output.

    `mic` (frames,), `reference` (frames, 2) or (frames,) and `cleaned` (frames,) cover
    the same time. The feed is lined up with the microphone first (`lag_ms`), because
    the frames are about as long as the delay through the room.
    """
    ref = reference.mean(axis=1) if reference.ndim == 2 else reference
    ref_db = round(level_db(ref), 1)
    if ref_db <= SPEAKERS_SILENT_DBFS:
        return Leak(None, None, 0.0, 0.0, ref_db, "the speakers were silent")
    lag, clarity = lag_ms(ref, mic)
    lag, clarity = round(lag, 1), round(clarity, 1)
    shift = round(lag * RATE / 1000)
    if clarity < LEAK_CLARITY or shift < 0:
        return Leak(None, None, lag, clarity, ref_db, "the speaker sound was not clear in the mic")
    if shift:
        ref, mic, cleaned = ref[:-shift], mic[shift:], cleaned[shift:]
    if len(ref) < 4 * LEAK_SEGMENT:
        return Leak(None, None, lag, clarity, ref_db, "the window was too short")
    in_mic, mic_power = _followed_power(ref, mic)
    share = round(10 * float(np.log10(in_mic / (mic_power + 1e-30) + 1e-30)), 1)
    if share < LEAK_MIN_ECHO_SHARE_DB:
        return Leak(None, share, lag, clarity, ref_db, "too little of the mic was speaker sound")
    in_output, _ = _followed_power(ref, cleaned)
    # Capped at 60 dB: past that the output holds nothing measurable of the feed.
    removed = 10 * float(np.log10(in_mic / (in_output + in_mic * 1e-6)))
    return Leak(round(removed, 1), share, lag, clarity, ref_db)


# ------------------------------------------------------------------------------ the watcher


def _times(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


class Watcher:
    """Holds what the rules need to remember between seconds (runs in a row, whether
    the session has settled) and decides when a clip is due."""

    def __init__(self) -> None:
        self._last_elapsed = 0.0  # where the previous second ended
        self._voice_cut_run = 0
        self._leak_run = 0
        self._last_clip_at: float | None = None
        self.clips = 0  # clips started this session

    def check_second(self, second: Second) -> list[Event]:
        """The rules that need only numbers: voice cut, too loud, broken stream, slow."""
        started = self._last_elapsed
        self._last_elapsed = second.elapsed_s
        full = second.elapsed_s - started >= _FULL_SECOND
        at = second.elapsed_s
        events = []

        cut_by = second.mic_dbfs - second.cleaned_dbfs
        if (
            second.reference_dbfs <= SPEAKERS_SILENT_DBFS
            and second.mic_dbfs > VOICE_PRESENT_DBFS
            and cut_by > VOICE_CUT_DB
        ):
            self._voice_cut_run += 1
        else:
            self._voice_cut_run = 0
        if self._voice_cut_run == VOICE_CUT_SECONDS:
            events.append(
                Event(
                    "voice_cut",
                    at,
                    f"The voice was cut: the output was {cut_by:.1f} dB quieter than the "
                    f"microphone ({second.mic_dbfs:.1f} dBFS) with the speakers silent, for "
                    f"{VOICE_CUT_SECONDS} s in a row.",
                    {
                        "mic_dbfs": second.mic_dbfs,
                        "cleaned_dbfs": second.cleaned_dbfs,
                        "reference_dbfs": second.reference_dbfs,
                        "cut_db": round(cut_by, 1),
                    },
                )
            )

        # A loud output only counts when the microphone was not just as loud: if the
        # input clipped, the output matching it is not a fault of the cleaning.
        loud = (
            second.peak_dbfs > PEAK_DBFS
            and second.peak_dbfs - second.mic_peak_dbfs > PEAK_ABOVE_MIC_DB
        )
        # The cap turning down comfort noise over a silent microphone is not a jump.
        capped = second.cap_triggers > 0 and (
            second.capped_from_dbfs is None or second.capped_from_dbfs > CAP_AUDIBLE_DBFS
        )
        if capped or loud:
            parts = []
            if capped:
                parts.append(
                    f"the safety cap triggered {_times(second.cap_triggers, 'time', 'times')}"
                )
            if loud:
                above = second.peak_dbfs - second.mic_peak_dbfs
                parts.append(f"a cleaned sample was {above:.1f} dB louder than the microphone")
            events.append(
                Event(
                    "too_loud",
                    at,
                    f"The output jumped: {' and '.join(parts)}. Loudest cleaned sample "
                    f"{second.peak_dbfs:.1f} dBFS, loudest microphone sample "
                    f"{second.mic_peak_dbfs:.1f} dBFS.",
                    {
                        "cap_triggers": second.cap_triggers,
                        "peak_dbfs": second.peak_dbfs,
                        "mic_peak_dbfs": second.mic_peak_dbfs,
                    }
                    | (
                        {"capped_from_dbfs": second.capped_from_dbfs}
                        if second.capped_from_dbfs is not None
                        else {}
                    ),
                )
            )

        low, high = BLOCKS_PER_SECOND
        filled = second.noirate_io_filled if started >= STARTUP_FILL_SECONDS - 0.01 else 0
        # The stream is still starting in the first seconds (93 blocks in the first second
        # of the 2026-12-07 18:27 session, with nothing lost), so counts are not judged yet.
        settled = started >= STARTUP_FILL_SECONDS - 0.01
        wrong_count = full and settled and not low <= second.blocks <= high
        # The microphone delivers 100 to 150 ms of nothing when a session starts; later it
        # means Core Audio filled it in (2026-12-07, while an audio driver was removed).
        mic_silent = second.mic_silent if settled else 0
        gaps = second.noirate_io_gaps
        if (
            second.silenced
            or second.noirate_io_dropped
            or filled
            or wrong_count
            or mic_silent
            or gaps
        ):
            parts = []
            if second.silenced:
                parts.append(
                    f"{_times(second.silenced, 'block was', 'blocks were')} replaced with silence"
                )
            if second.noirate_io_dropped:
                parts.append(
                    f"noirate-io dropped {_times(second.noirate_io_dropped, 'capture block', 'capture blocks')}"
                )
            if filled:
                parts.append(f"noirate-io filled in silence {_times(filled, 'time', 'times')}")
            if wrong_count:
                parts.append(f"{second.blocks} blocks arrived in the second instead of about 100")
            if mic_silent:
                parts.append(
                    f"the microphone delivered nothing for {_times(mic_silent, 'block', 'blocks')} "
                    f"({mic_silent * 10} ms)"
                )
            if gaps:
                parts.append(f"Core Audio left {_times(gaps, 'gap', 'gaps')} in the input")
            events.append(
                Event(
                    "broken_stream",
                    at,
                    f"Sound was lost or late: {'; '.join(parts)}.",
                    {
                        "blocks": second.blocks,
                        "silenced": second.silenced,
                        "noirate_io_dropped": second.noirate_io_dropped,
                        "noirate_io_filled": second.noirate_io_filled,
                        "noirate_io_gaps": second.noirate_io_gaps,
                        "mic_silent": second.mic_silent,
                    },
                )
            )

        if second.slowest_ms > SLOW_BLOCK_MS:
            events.append(
                Event(
                    "slow",
                    at,
                    f"A block took {second.slowest_ms:.2f} ms to process, against a 10 ms budget.",
                    {"slowest_ms": second.slowest_ms},
                )
            )
        return events

    def check_leak(
        self, elapsed_s: float, mic: np.ndarray, reference: np.ndarray, cleaned: np.ndarray
    ) -> list[Event]:
        """The rule that needs sound: is the speaker feed still in the output? `mic`
        (frames,), `reference` (frames, 2) and `cleaned` (frames,) are the last
        LEAK_WINDOW_SECONDS, ending at `elapsed_s`. Called off the audio loop.

        Windows that start in the first SETTLE_SECONDS, or that cannot be judged, end a
        run of leaking windows.
        """
        if elapsed_s - LEAK_WINDOW_SECONDS < SETTLE_SECONDS - 0.01:
            self._leak_run = 0
            return []
        leak = measure_leak(mic, reference, cleaned)
        if leak.removed_db is None or leak.removed_db >= LEAK_REMOVED_DB:
            self._leak_run = 0
            return []
        self._leak_run += 1
        if self._leak_run != LEAK_WINDOWS_IN_A_ROW:
            return []
        return [
            Event(
                "speaker_sound_in_output",
                elapsed_s,
                f"Speaker sound was leaking into the output: only {leak.removed_db:.1f} dB of "
                f"it was removed over the last {LEAK_WINDOW_SECONDS:g} s, for "
                f"{LEAK_WINDOWS_IN_A_ROW} windows in a row.",
                {
                    "removed_db": leak.removed_db,
                    "echo_share_db": leak.echo_share_db,
                    "lag_ms": leak.lag_ms,
                    "clarity": leak.clarity,
                    "reference_dbfs": leak.reference_dbfs,
                },
            )
        ]

    def clip_due(self, event: Event) -> bool:
        """Whether this event should start a clip: its sign is in CLIP_SIGNS, and the gap
        and per-session limits allow one. A yes counts as a clip started; a sign that
        never clips uses up neither."""
        if event.sign not in CLIP_SIGNS:
            return False
        if self.clips >= CLIPS_PER_SESSION:
            return False
        last = self._last_clip_at
        if last is not None and event.elapsed_s - last < CLIP_MIN_GAP_SECONDS:
            return False
        self._last_clip_at = event.elapsed_s
        self.clips += 1
        return True
