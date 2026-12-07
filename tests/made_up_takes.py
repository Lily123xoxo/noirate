"""Made-up takes written to temporary folders: echo, voice and mixed, in the real take
format. Nothing is played or recorded."""

from pathlib import Path

import numpy as np
from signals import scaled_to, speechy, stream, through_room

from noirate import takes
from noirate.audio import RATE, write_wav
from noirate.takes import Label, Take


def hiss(frames: int, rng: np.random.Generator) -> np.ndarray:
    """Room hiss at about -75 dBFS, as any real microphone has."""
    return (10 ** (-75 / 20) * rng.standard_normal(frames)).astype(np.float32)


def write_take(
    folder: Path,
    kind: str,
    mic: np.ndarray,
    reference: np.ndarray,
    labels: list[Label],
    created: str,
) -> Take:
    """Writes a take's sound files and take.json."""
    folder.mkdir(parents=True, exist_ok=True)
    write_wav(folder / takes.MIC_FILE, mic)
    write_wav(folder / takes.REFERENCE_FILE, reference)
    take = Take(folder=folder, kind=kind, created=created, note="made up", labels=labels)
    take.save()
    return take


def echo_take(folder: Path, seconds: float = 10, seed: int = 1) -> Take:
    """The made-up stream through the made-up room at -40 dBFS, nobody talking."""
    rng = np.random.default_rng(seed)
    reference = stream(seconds, rng)
    mic = scaled_to(through_room(reference, rng), -40)
    labels = [Label(0, seconds, "speakers_only")]
    return write_take(folder, "echo", mic, reference, labels, "2026-12-07T10:00:00+00:00")


def voice_take(folder: Path, seconds: float = 4, seed: int = 2) -> Take:
    """A made-up voice with silent speakers."""
    rng = np.random.default_rng(seed)
    mic = scaled_to(speechy(seconds, rng), -38) + hiss(int(seconds * RATE), rng)
    reference = np.zeros((len(mic), 2), dtype=np.float32)
    labels = [Label(0, seconds, "voice_only")]
    return write_take(folder, "voice", mic, reference, labels, "2026-12-07T11:00:00+00:00")


def mixed_take(folder: Path, seconds: float = 8, seed: int = 3) -> Take:
    """Speakers only throughout at -40 dBFS, labelled that way, as a `mixed` take."""
    rng = np.random.default_rng(seed)
    reference = stream(seconds, rng)
    mic = scaled_to(through_room(reference, rng), -40)
    labels = [Label(0, seconds, "speakers_only")]
    return write_take(folder, "mixed", mic, reference, labels, "2026-12-07T12:00:00+00:00")
