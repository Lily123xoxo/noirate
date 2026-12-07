"""The one processing path: microphone and speaker feed in, cleaned microphone out.

Live running and replay both go through `Pipeline`, one 10 ms block at a time, so a
score measured on recordings is a score for the live tool. Everything that changes
the sound is driven by `Config`.

Per block: the speaker feed goes to the canceller first (`process_reverse_stream`),
then the microphone (`process_stream`, which cleans it in place). WebRTC's module
takes 16-bit samples, so both are rounded to 16 bits on the way in. With
`protect_voice` on, the canceller's output is blended with a voice-safe path (see
`noirate.voice_guard`). After that come the output gain, the safety cap and the clamp
to -1..1.
"""

import math
from dataclasses import dataclass

import numpy as np
from livekit import rtc

from noirate.audio import BLOCK, RATE, SCALE
from noirate.config import Config
from noirate.voice_guard import Blend, LinearEcho


@dataclass
class PipelineStats:
    """Running counts, for logs and scores."""

    blocks: int = 0
    cap_triggers: int = 0  # blocks the safety cap had to turn down
    peak: float = 0.0  # loudest output sample so far, 0..1
    # The loudest block the cap turned down, as it was before (mean power, 0..1), since
    # this was last set to 0. The live loop sets it to 0 every second, so its metrics say
    # whether what the cap stopped could have been heard (see DESIGN.md, 2026-12-07).
    capped_loudest: float = 0.0


def _quantize(values: np.ndarray, pcm: np.ndarray) -> None:
    """Writes float samples into a 16-bit buffer, in place, without allocating.

    `values` is scratch space and is overwritten. NaN becomes 0 and anything outside
    -1..1 is clamped, so a bad input block cannot reach the canceller as garbage.
    """
    np.clip(values, -1.0, 1.0, out=values)
    np.nan_to_num(values, copy=False)
    np.multiply(values, SCALE, out=values)
    np.rint(values, out=values)
    np.minimum(values, SCALE - 1, out=values)
    np.copyto(pcm, values, casting="unsafe")


class Pipeline:
    """Holds the canceller and the safety cap for one stream. Not thread-safe.

    Config fields, as used here:
    - `reference`: "stereo" gives the canceller left and right separately; "mono" mixes
      them to one channel first.
    - `echo_cancellation`, `high_pass_filter`, `noise_suppression`, `auto_gain_control`:
      the module's four switches.
    - `stream_delay_ms`: when set, passed to the canceller before every microphone block
      as a hint of how far the microphone trails the feed. WebRTC requires it only when
      echo cancellation is on, so it is ignored when that is off.
    - `protect_voice`: "off" by default. "careful" or "eager": our own linear filter
      subtracts the predicted music, a second module with a silent feed (the same
      filtering, no suppression) runs on the result, and the output moves towards that
      copy while the voice clearly stands above the music (`noirate.voice_guard`).
    - `output_gain_db`: applied after the canceller, before the cap.
    - `safety_cap`: each output block's RMS may be at most `headroom_db` over the
      loudest raw-microphone block RMS of the last `window_ms` (this block included);
      louder blocks are scaled down to that ceiling and counted.

    The 16-bit buffers the canceller works on are allocated once here and reused, so
    a block costs one allocation: the returned array.
    """

    def __init__(self, config: Config) -> None:
        self._config = config
        self._apm = rtc.AudioProcessingModule(
            echo_cancellation=config.echo_cancellation,
            noise_suppression=config.noise_suppression,
            high_pass_filter=config.high_pass_filter,
            auto_gain_control=config.auto_gain_control,
        )
        self._delay_ms = config.stream_delay_ms if config.echo_cancellation else None
        self._mono = config.reference == "mono"
        channels = 1 if self._mono else 2

        # The frames wrap these bytearrays, and the numpy views write into the same
        # memory, so the canceller reads and cleans the samples without copies.
        self._mic_bytes = bytearray(BLOCK * 2)
        self._mic_pcm = np.frombuffer(self._mic_bytes, dtype=np.int16)
        self._mic_frame = rtc.AudioFrame(self._mic_bytes, RATE, 1, BLOCK)
        self._ref_bytes = bytearray(BLOCK * channels * 2)
        self._ref_pcm = np.frombuffer(self._ref_bytes, dtype=np.int16).reshape(BLOCK, channels)
        self._ref_frame = rtc.AudioFrame(self._ref_bytes, RATE, channels, BLOCK)

        self._guard: tuple[LinearEcho, Blend, rtc.AudioProcessingModule] | None = None
        if config.protect_voice != "off":
            safe = rtc.AudioProcessingModule(
                echo_cancellation=config.echo_cancellation,
                noise_suppression=config.noise_suppression,
                high_pass_filter=config.high_pass_filter,
                auto_gain_control=config.auto_gain_control,
            )
            self._guard = (LinearEcho(), Blend(config.protect_voice), safe)
            self._safe_bytes = bytearray(BLOCK * 2)
            self._safe_pcm = np.frombuffer(self._safe_bytes, dtype=np.int16)
            self._safe_frame = rtc.AudioFrame(self._safe_bytes, RATE, 1, BLOCK)
            # The safe copy hears silence from the speakers, in the same channel layout.
            self._silent_frame = rtc.AudioFrame(
                bytearray(BLOCK * channels * 2), RATE, channels, BLOCK
            )

        self._mic_scratch = np.empty(BLOCK, dtype=np.float32)
        self._ref_scratch = np.empty((BLOCK, channels), dtype=np.float32)

        self._gain = np.float32(10 ** (config.output_gain_db / 20))
        self._apply_gain = config.output_gain_db != 0.0
        # The cap compares mean powers (RMS squared), which saves square roots.
        self._headroom_power = 10 ** (config.safety_cap.headroom_db / 10)
        window_blocks = max(1, round(config.safety_cap.window_ms * RATE / 1000 / BLOCK))
        self._recent_power = np.zeros(window_blocks)
        self._recent_index = 0

        self._stats = PipelineStats()

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
        """Cleans one 10 ms block.

        mic: float32, shape (480,). reference: float32, shape (480, 2), what the
        speakers were sent during the same 10 ms. Returns float32, shape (480,),
        always within -1..1 and always passed through the safety cap.
        """
        if mic.shape != (BLOCK,) or mic.dtype != np.float32:
            raise ValueError(
                f"The microphone block must be float32 of shape ({BLOCK},), "
                f"got {mic.dtype} of shape {mic.shape}."
            )
        if reference.shape != (BLOCK, 2) or reference.dtype != np.float32:
            raise ValueError(
                f"The reference block must be float32 of shape ({BLOCK}, 2), "
                f"got {reference.dtype} of shape {reference.shape}."
            )

        # Speaker feed first, so the canceller knows what to expect in the microphone.
        ref = self._ref_scratch
        if self._mono:
            np.add(reference[:, 0], reference[:, 1], out=ref[:, 0])
            np.multiply(ref, np.float32(0.5), out=ref)
        else:
            np.copyto(ref, reference)
        _quantize(ref, self._ref_pcm)
        self._apm.process_reverse_stream(self._ref_frame)

        # Microphone: note its power (after clamping) for the cap, then clean in place.
        raw = self._mic_scratch
        np.clip(mic, -1.0, 1.0, out=raw)
        np.nan_to_num(raw, copy=False)
        mic_power = float(np.dot(raw, raw)) / BLOCK
        safe = self._voice_safe(raw, reference) if self._guard is not None else None
        _quantize(raw, self._mic_pcm)
        if self._delay_ms is not None:
            self._apm.set_stream_delay_ms(self._delay_ms)
        self._apm.process_stream(self._mic_frame)

        out = np.empty(BLOCK, dtype=np.float32)
        np.multiply(self._mic_pcm, np.float32(1 / SCALE), out=out)
        if safe is not None:
            out_power = float(np.dot(out, out)) / BLOCK
            amount = np.float32(self._guard[1].update(self._guard[0], out_power, mic_power))
            if amount > 0:
                out += amount * (safe - out)
        if self._apply_gain:
            np.multiply(out, self._gain, out=out)

        # Safety cap, as a stream: the ceiling follows the last `window_ms` of raw mic.
        self._recent_power[self._recent_index] = mic_power
        self._recent_index = (self._recent_index + 1) % len(self._recent_power)
        ceiling = self._headroom_power * float(self._recent_power.max())
        out_power = float(np.dot(out, out)) / BLOCK
        stats = self._stats
        if out_power > ceiling:
            np.multiply(out, np.float32(math.sqrt(ceiling / out_power)), out=out)
            stats.cap_triggers += 1
            stats.capped_loudest = max(stats.capped_loudest, out_power)
        np.clip(out, -1.0, 1.0, out=out)

        stats.blocks += 1
        stats.peak = max(stats.peak, float(out.max()), -float(out.min()))
        return out

    def _voice_safe(self, raw: np.ndarray, reference: np.ndarray) -> np.ndarray:
        """The microphone with the predicted music subtracted, through the silent-feed
        module: the same filtering as the canceller's output, nothing suppressed."""
        echo, _, module = self._guard
        reference = np.nan_to_num(np.clip(reference, -1.0, 1.0))
        left = echo.process(raw, reference).astype(np.float32)
        _quantize(left, self._safe_pcm)
        module.process_reverse_stream(self._silent_frame)
        if self._delay_ms is not None:
            module.set_stream_delay_ms(self._delay_ms)
        module.process_stream(self._safe_frame)
        return self._safe_pcm * np.float32(1 / SCALE)

    @property
    def stats(self) -> PipelineStats:
        """The running counts; the same object throughout, updated by every block."""
        return self._stats


def run(config: Config, mic: np.ndarray, reference: np.ndarray) -> tuple[np.ndarray, PipelineStats]:
    """Runs a whole recording through a fresh pipeline, block by block.

    mic: shape (frames,); reference: shape (frames, 2), the same length. A trailing
    partial block is dropped, so the output has `frames // 480 * 480` samples and
    sample i of the output lines up with sample i of the input.
    """
    mic = np.ascontiguousarray(mic, dtype=np.float32)
    reference = np.ascontiguousarray(reference, dtype=np.float32)
    if mic.ndim != 1 or reference.ndim != 2 or reference.shape[1] != 2:
        raise ValueError(
            f"Expected mic of shape (frames,) and reference of shape (frames, 2), "
            f"got {mic.shape} and {reference.shape}."
        )
    if len(mic) != len(reference):
        raise ValueError(
            f"The microphone has {len(mic)} frames and the reference {len(reference)}. "
            "Trim them to the same length first."
        )
    pipeline = Pipeline(config)
    blocks = len(mic) // BLOCK
    cleaned = np.empty(blocks * BLOCK, dtype=np.float32)
    for start in range(0, blocks * BLOCK, BLOCK):
        end = start + BLOCK
        cleaned[start:end] = pipeline.process(mic[start:end], reference[start:end])
    return cleaned, pipeline.stats
