"""Stand-ins for noirate-io and the pipeline, so the live half is tested without devices."""

from collections.abc import Callable, Iterator

import numpy as np

from noirate.audio import BLOCK, SCALE
from noirate.pipeline import PipelineStats


def numbered_block(i: int) -> tuple[np.ndarray, np.ndarray]:
    """A block whose samples say which block it is, exactly in 16 bits: the mic is
    i/SCALE * 8, left is minus that, right is a quarter of it."""
    value = np.float32(((i % 1000) + 1) * 8 / SCALE)
    mic = np.full(BLOCK, value, dtype=np.float32)
    reference = np.empty((BLOCK, 2), dtype=np.float32)
    reference[:, 0] = -value
    reference[:, 1] = value / 4
    return mic, reference


class FakeClock:
    """A clock the fake stream moves on by 10 ms per block."""

    def __init__(self) -> None:
        self.ticks = 0  # whole 10 ms steps, so differences come out exact

    def advance(self) -> None:
        self.ticks += 1

    def __call__(self) -> float:
        return 1000 + self.ticks / 100


class FakeStream:
    """Yields made-up blocks, keeps what is played, and can run a hook before each block
    (to send a signal or stop the loop partway through)."""

    def __init__(
        self,
        blocks: list[tuple[np.ndarray, np.ndarray]],
        clock: FakeClock | None = None,
        before: Callable[[int], None] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self._blocks = blocks
        self.clock = clock
        self.before = before
        self.fail_with = fail_with
        self.played: list[np.ndarray] = []
        self.capture_drops = 0
        self.closed = False

    def blocks(self) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        for i, block in enumerate(self._blocks):
            if self.before is not None:
                self.before(i)
            if self.clock is not None:
                self.clock.advance()
            yield block
        if self.fail_with is not None:
            raise self.fail_with

    def play(self, cleaned: np.ndarray) -> None:
        assert cleaned.shape == (BLOCK,) and cleaned.dtype == np.float32
        self.played.append(cleaned.copy())

    def close(self) -> None:
        self.closed = True


class FakePipeline:
    """Halves the microphone. Raises on the blocks in `fail_on`, returns NaN on those in
    `nan_on`, and counts a cap trigger on those in `cap_on`."""

    def __init__(
        self, fail_on: set[int] = frozenset(), nan_on: set[int] = frozenset(), cap_on=frozenset()
    ):
        self.fail_on, self.nan_on, self.cap_on = fail_on, nan_on, cap_on
        self._stats = PipelineStats()
        self.calls = 0

    @property
    def stats(self) -> PipelineStats:
        return self._stats

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
        i = self.calls
        self.calls += 1
        if i in self.fail_on:
            raise RuntimeError(f"made-up failure on block {i}")
        out = (mic * np.float32(0.5)).astype(np.float32)
        if i in self.nan_on:
            out[3] = np.nan
        if i in self.cap_on:
            self._stats.cap_triggers += 1
            power = float(np.mean(np.square(out, dtype=np.float64)))
            self._stats.capped_loudest = max(self._stats.capped_loudest, power)
        self._stats.blocks += 1
        return out
