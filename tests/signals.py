"""Made-up signals for tests: nothing is played, recorded or synthesised by the OS."""

import numpy as np

from noirate.audio import RATE, level_db


def scaled_to(samples: np.ndarray, db: float) -> np.ndarray:
    """The same sound at an average level of `db` dBFS."""
    return (samples * 10 ** ((db - level_db(samples)) / 20)).astype(np.float32)


def speechy(seconds: float, rng: np.random.Generator, rate_hz: float = 3.7) -> np.ndarray:
    """Stands in for speech: band-limited noise switched on and off a few times a second,
    like syllables, with a slower swell like phrases."""
    n = int(seconds * RATE)
    noise = np.convolve(rng.standard_normal(n), np.hanning(9), mode="same")
    noise -= np.convolve(noise, np.ones(200) / 200, mode="same")  # take out the low rumble
    time = np.arange(n) / RATE
    envelope = np.clip(
        np.sin(2 * np.pi * rate_hz * time) + 0.3 * np.sin(2 * np.pi * 0.9 * time), 0, None
    )
    return (noise * envelope).astype(np.float32)


def stream(seconds: float, rng: np.random.Generator) -> np.ndarray:
    """A made-up speaker feed, different on left and right: a "voice" and a chord on the
    left, noise and a tone on the right. Shape (frames, 2), peak 0.5."""
    n = int(seconds * RATE)
    time = np.arange(n) / RATE
    chord = sum(np.sin(2 * np.pi * f * time) for f in (220.0, 277.2, 329.6))
    left = speechy(seconds, rng) + 0.05 * chord
    right = 0.5 * rng.standard_normal(n) * (1 + 0.5 * np.sin(2 * np.pi * 0.5 * time))
    right += 0.2 * np.sin(2 * np.pi * 523.3 * time)
    both = np.stack([left, right], axis=1)
    return (0.5 * both / np.max(np.abs(both))).astype(np.float32)


def room(rng: np.random.Generator, delay_ms: float, gain: float) -> np.ndarray:
    """A speaker-to-microphone path: a delay, a direct hit, then a short decaying tail."""
    delay = int(RATE * delay_ms / 1000)
    tail = int(RATE * 0.05)
    response = np.zeros(delay + tail)
    response[delay] = 1.0
    response[delay:] += 0.3 * rng.standard_normal(tail) * np.exp(-np.arange(tail) / (RATE * 0.01))
    return gain * response


def through_room(reference: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """What a microphone hears of `reference` (frames, 2) in the made-up room, plus a
    little hiss: left 30 ms away, right 32 ms."""
    n = len(reference)
    heard = np.convolve(reference[:, 0], room(rng, 30, 0.5))[:n]
    heard += np.convolve(reference[:, 1], room(rng, 32, 0.3))[:n]
    heard += 10 ** (-75 / 20) * rng.standard_normal(n)
    return heard.astype(np.float32)
