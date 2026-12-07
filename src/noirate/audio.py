"""Reading and writing recordings, and the small measurements used everywhere.

Sound is float32 in -1..1 at 48 kHz. Mono is shape (frames,), multi-channel is
(frames, channels). Files are 16-bit WAV.

16-bit samples map to floats as `sample / 32768`, and floats go back as
`round(x * 32768)` clipped to the 16-bit range, so a file read and written again is
unchanged. The pipeline uses the same mapping for the canceller's 16-bit blocks.
"""

import wave
from pathlib import Path

import numpy as np

RATE = 48000
BLOCK = RATE // 100  # 10 ms, the only block size the canceller accepts

SCALE = 32768.0  # one 16-bit step is 1 / SCALE
SILENCE_DB = -120.0


def to_int16(samples: np.ndarray) -> np.ndarray:
    """Floats in -1..1 as 16-bit samples, rounded to the nearest step and clamped."""
    scaled = np.rint(np.clip(samples, -1.0, 1.0) * SCALE)
    return np.minimum(scaled, SCALE - 1).astype(np.int16)


def read_wav(path: Path) -> np.ndarray:
    """Samples from a 16-bit, 48 kHz WAV, shape (frames, channels). Anything else is an error."""
    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 2 or wav.getframerate() != RATE:
            raise ValueError(
                f"{path} is {8 * wav.getsampwidth()}-bit at {wav.getframerate()} Hz. "
                f"Only 16-bit WAV at {RATE} Hz can be read; convert it first."
            )
        channels = wav.getnchannels()
        raw = wav.readframes(wav.getnframes())
    pcm = np.frombuffer(raw, dtype="<i2").reshape(-1, channels)
    return pcm.astype(np.float32) / np.float32(SCALE)


def write_wav(path: Path, samples: np.ndarray) -> None:
    """Writes mono or multi-channel samples as 16-bit WAV, clamping to -1..1."""
    if samples.ndim not in (1, 2):
        raise ValueError(
            f"Expected samples of shape (frames,) or (frames, channels), got {samples.shape}."
        )
    frames = samples.reshape(len(samples), -1)
    pcm = to_int16(frames).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(frames.shape[1])
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(pcm.tobytes())


def level_db(samples: np.ndarray) -> float:
    """Average power in dBFS. Digital silence is -120."""
    if samples.size == 0:
        return SILENCE_DB
    power = float(np.mean(np.square(samples, dtype=np.float64)))
    return max(SILENCE_DB, 10 * float(np.log10(power + 1e-12)))


def lag_ms(reference: np.ndarray, mic: np.ndarray, max_ms: int = 250) -> tuple[float, float]:
    """How far the microphone trails the reference, and how clear that answer is
    (correlation peak over its typical value; below about 8 is no clear match).

    A multi-channel reference is mixed to mono first. Uses phase-only cross-correlation
    (each frequency weighted equally), which gives a sharp peak even for music, where
    plain correlation smears over the low notes.
    """
    if reference.ndim == 2:
        reference = reference.mean(axis=1)
    length = min(len(reference), len(mic))
    reference, mic = reference[:length], mic[:length]
    size = 1 << (2 * length - 1).bit_length()
    cross = np.fft.rfft(mic, size) * np.conj(np.fft.rfft(reference, size))
    cross /= np.abs(cross) + 1e-12
    correlation = np.fft.irfft(cross, size)
    reach = min(RATE * max_ms // 1000, length - 1)
    window = np.abs(np.concatenate([correlation[-reach:], correlation[: reach + 1]]))
    peak = int(np.argmax(window))
    return (peak - reach) * 1000 / RATE, float(window[peak] / (np.std(window) + 1e-12))
