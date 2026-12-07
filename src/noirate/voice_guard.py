"""Protecting the voice from the canceller's echo suppressor, while music plays.

Measured on 2026-12-07 (DESIGN.md, "The voice while music plays"): WebRTC's canceller
cuts into the user's voice whenever the speakers are loud, even when the voice is far
louder than the music at the microphone. Its suppressor cannot be tuned through the
`livekit` package, so this works around it, with only numpy:

1. `LinearEcho`, a two-channel adaptive filter of our own, predicts the music in the
   microphone from the speaker feed and subtracts it. That removes about 13 dB of the
   music in the user's room (laptop speakers are not linear, so no more) and leaves the
   voice untouched: nothing is suppressed, only subtracted.
2. A second copy of WebRTC's module, given a silent feed, runs on what is left, so it
   has exactly the same filtering (and delay) as the main canceller but suppresses nothing.
3. `Blend` decides, block by block, how far the output moves from the canceller's output
   towards that voice-safe copy. Two ways, the `protect_voice` setting:
   - "eager": when the voice stands well above the music the filter says it left. Keeps
     the voice almost whole, but the speakers' distortion is not in that estimate, so
     loud music alone can set it off and some music comes back.
   - "careful": only when two witnesses agree, each measured against its own level in
     the last 3 s (a low percentile, as noise-floor trackers do): what the filter left
     over what it predicted, and the canceller's output over the microphone. With music
     alone both sit at their usual level. Saves less of the voice, brings back much less
     music. If someone talks for 3 s without a pause, the levels rise and it backs off:
     it fails towards the canceller.

Everything runs block by block, at about 0.4 to 0.5 ms a block on top of the canceller.
"""

import numpy as np

from noirate.audio import BLOCK, RATE

PARTITIONS = 16  # 160 ms of filter: the room's delay (46 to 72 ms seen) and its echo tail
STEP_MAX = 0.5  # largest adaptation step, a fraction of the full normalised step
STEP_WARM = 0.3  # step before the filter has learned the room
# All blend measures are over 300 Hz to 4 kHz, and map to a blend from 0 (all canceller)
# to 1 (all voice-safe) between a "from" and a "full" figure. Chosen on 2026-12-07
# (DESIGN.md, "The voice while music plays").
# "eager": voice over the leftover music the filter estimates (leak times prediction).
# 6 and 15 cut the voice less and let 1 to 2 dB more music through.
BLEND_FROM_DB = 8.0
BLEND_FULL_DB = 18.0
# "careful": both witnesses, in dB over their usual (20th percentile of the last 3 s).
CAREFUL_LEFT_FROM_DB = 10.0  # filter's leftover over its prediction
CAREFUL_LEFT_FULL_DB = 20.0
CAREFUL_OUTPUT_FROM_DB = 4.0  # the canceller's output over the microphone
CAREFUL_OUTPUT_FULL_DB = 8.0
CAREFUL_HISTORY_BLOCKS = 300
CAREFUL_PERCENTILE = 20.0
BLEND_ATTACK = 0.5  # per block, towards a higher blend: the start of a word is not lost
BLEND_RELEASE = 0.05  # per block, towards a lower one: about 200 ms, so it does not flutter

_SIZE = 2 * BLOCK
_BINS = BLOCK + 1
_SPEECH = (np.fft.rfftfreq(_SIZE, 1 / RATE) >= 300) & (np.fft.rfftfreq(_SIZE, 1 / RATE) < 4000)


class LinearEcho:
    """A two-channel partitioned-block frequency-domain adaptive filter (overlap-save).

    The step size follows the "leakage" method of Valin (2007), as SpeexDSP's echo
    canceller does: it estimates how much of the predicted echo is still in what is left,
    and adapts only as fast as that leftover explains the error, so a voice does not
    pull the filter off. Not thread-safe; one per stream.
    """

    def __init__(self) -> None:
        self.weights = np.zeros((2, PARTITIONS, _BINS), complex)
        self.history = np.zeros((2, PARTITIONS, _BINS), complex)
        self._previous = np.zeros((2, BLOCK))
        self._power = np.full(_BINS, 1e-9)
        self._error_mean = np.zeros(_BINS)
        self._echo_mean = np.zeros(_BINS)
        self._covariance = 0.0
        self._variance = 1e-12
        self.leak = 0.5  # share of the predicted echo's power still in the error
        self.adapted = False  # the filter has learned the room well enough to be used
        self._mic_power = 1e-12
        self._echo_power = 0.0
        self._error_power = 1e-12
        self._zeros = np.zeros(BLOCK)
        # The last block's spectra of the error and the prediction, for `Blend`.
        self.error_spectrum = np.zeros(_BINS, complex)
        self.echo_spectrum = np.zeros(_BINS, complex)

    def reset(self) -> None:
        """Forgets the room, as if new."""
        self.__init__()

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
        """mic: (480,), reference: (480, 2). Returns the microphone with the predicted
        echo subtracted, float64, (480,)."""
        incoming = reference.T.astype(np.float64)
        frame = np.concatenate([self._previous, incoming], axis=1)
        self._previous = incoming
        self.history = np.roll(self.history, 1, axis=1)
        self.history[:, 0] = np.fft.rfft(frame, axis=1)
        echo = np.fft.irfft(np.einsum("cpk,cpk->k", self.weights, self.history), _SIZE)[BLOCK:]
        error = mic.astype(np.float64) - echo
        error_f = np.fft.rfft(np.concatenate([self._zeros, error]))
        echo_f = np.fft.rfft(np.concatenate([self._zeros, echo]))
        self.error_spectrum, self.echo_spectrum = error_f, echo_f

        feed = np.sum(np.abs(self.history[:, 0]) ** 2, axis=0)
        self._power = 0.9 * self._power + 0.1 * feed

        # Leakage: how the error's power moves with the prediction's, across bins.
        error_p, echo_p = np.abs(error_f) ** 2, np.abs(echo_f) ** 2
        self._error_mean = 0.65 * self._error_mean + 0.35 * error_p
        self._echo_mean = 0.65 * self._echo_mean + 0.35 * echo_p
        d_error, d_echo = error_p - self._error_mean, echo_p - self._echo_mean
        rate = 0.05 * min(1.0, float(np.sum(echo_p)) / (float(np.sum(error_p)) + 1e-20) + 0.05)
        self._covariance = (1 - rate) * self._covariance + rate * float(np.dot(d_error, d_echo))
        self._variance = (1 - rate) * self._variance + rate * float(np.dot(d_echo, d_echo))
        self.leak = float(np.clip(self._covariance / (self._variance + 1e-30), 0.005, 1.0))

        self._mic_power = 0.98 * self._mic_power + 0.02 * (float(np.dot(mic, mic)) + 1e-12)
        self._echo_power = 0.98 * self._echo_power + 0.02 * float(np.dot(echo, echo))
        self._error_power = 0.98 * self._error_power + 0.02 * float(np.dot(error, error))
        if (
            not self.adapted
            and self._echo_power > 0.5 * self._mic_power
            and self._error_power < 0.25 * self._mic_power
        ):
            self.adapted = True

        if self.adapted:
            step = np.minimum(STEP_MAX, self.leak * echo_p / (error_p + 1e-20))
        else:
            step = np.full(_BINS, STEP_WARM)
        gradient = np.conj(self.history) * (step * error_f / (PARTITIONS * self._power + 1e-12))
        # Keep each partition a causal block of filter taps (the overlap-save constraint).
        taps = np.fft.irfft(gradient, _SIZE, axis=2)
        taps[:, :, BLOCK:] = 0.0
        self.weights += np.fft.rfft(taps, axis=2)

        if not np.all(np.isfinite(error)) or not np.all(np.isfinite(self.weights)):
            self.reset()
            return mic.astype(np.float64)
        return error


def _ramp(value: float, start: float, full: float) -> float:
    return min(1.0, max(0.0, (value - start) / (full - start)))


class _Usual:
    """A low percentile of a value over the last blocks: its usual level with no voice."""

    def __init__(self) -> None:
        self._values = np.zeros(CAREFUL_HISTORY_BLOCKS)
        self._next = 0
        self._count = 0

    def add(self, value: float) -> None:
        self._values[self._next] = value
        self._next = (self._next + 1) % len(self._values)
        self._count += 1

    def ready(self) -> bool:
        return self._count >= len(self._values) // 2

    def level(self) -> float:
        filled = self._values[: min(self._count, len(self._values))]
        return float(np.percentile(filled, CAREFUL_PERCENTILE))


class Blend:
    """How much of the voice-safe path to use, 0..1, block by block. `mode` is
    "eager" or "careful" (see the module's docstring)."""

    def __init__(self, mode: str) -> None:
        if mode not in ("eager", "careful"):
            raise ValueError(f'The blend mode must be "eager" or "careful", not {mode!r}.')
        self.mode = mode
        self.amount = 0.0
        self._output_power = 1e-14
        self._mic_power = 1e-14
        self._left = _Usual()
        self._output = _Usual()

    def update(self, echo: LinearEcho, output_power: float, mic_power: float) -> float:
        """Moves the blend towards what this block says, and returns it.

        echo: the filter, after this block. output_power, mic_power: mean power of the
        canceller's output and of the microphone for this block.
        """
        # Half-block smoothing: the canceller's output is about 9 ms behind the microphone.
        self._output_power = 0.5 * self._output_power + 0.5 * (output_power + 1e-14)
        self._mic_power = 0.5 * self._mic_power + 0.5 * (mic_power + 1e-14)
        target = 0.0
        if echo.adapted:
            error_p = float(np.sum(np.abs(echo.error_spectrum[_SPEECH]) ** 2)) + 1e-20
            echo_p = float(np.sum(np.abs(echo.echo_spectrum[_SPEECH]) ** 2)) + 1e-20
            if self.mode == "eager":
                left = echo.leak * echo_p
                voice = max(error_p - left, 1e-20)
                target = _ramp(10 * np.log10(voice / left), BLEND_FROM_DB, BLEND_FULL_DB)
            else:
                left_db = 10 * float(np.log10(error_p / echo_p))
                output_db = 10 * float(np.log10(self._output_power / self._mic_power))
                self._left.add(left_db)
                self._output.add(output_db)
                if self._left.ready():
                    target = min(
                        _ramp(
                            left_db - self._left.level(),
                            CAREFUL_LEFT_FROM_DB,
                            CAREFUL_LEFT_FULL_DB,
                        ),
                        _ramp(
                            output_db - self._output.level(),
                            CAREFUL_OUTPUT_FROM_DB,
                            CAREFUL_OUTPUT_FULL_DB,
                        ),
                    )
        rate = BLEND_ATTACK if target > self.amount else BLEND_RELEASE
        self.amount += rate * (target - self.amount)
        return self.amount
