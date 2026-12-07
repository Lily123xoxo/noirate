"""The first real take (the spike's recording), replayed with the default config.

Skipped when the take is not in data/corpus, which is the case anywhere but the Mac it was
recorded on: recordings are never committed.
"""

import numpy as np
import pytest

from noirate import pipeline, takes
from noirate.audio import BLOCK, RATE, level_db
from noirate.config import Config


def first_take() -> takes.Take | None:
    found = [t for t in takes.corpus() if t.folder.name.endswith("_first-take")]
    return found[0] if found else None


TAKE = first_take()


@pytest.mark.skipif(TAKE is None, reason="the first take is not in data/corpus")
def test_first_take_music_alone_comes_out_much_quieter() -> None:
    assert TAKE is not None
    config = Config.load()
    mic, reference = TAKE.mic(), TAKE.reference()
    length = min(len(mic), len(reference))
    out, stats = pipeline.run(config, mic[:length], reference[:length])
    mic = mic[: len(out)]

    # Speakers only from 0 to 10 s; the first 3 s are the canceller learning the room.
    part = slice(3 * RATE, 10 * RATE)
    quieter = level_db(mic[part]) - level_db(out[part])
    per_second = [
        level_db(mic[s * RATE : (s + 1) * RATE]) - level_db(out[s * RATE : (s + 1) * RATE])
        for s in range(3, 10)
    ]
    print(f"seconds 3-10: {quieter:.1f} dB quieter; per second {np.round(per_second, 1)}")
    assert quieter >= 12.0

    # The cap, checked independently of the pipeline's own count: no block over 6 dB
    # above the loudest raw-mic block of the last 300 ms.
    blocks = len(out) // BLOCK
    mic_rms = np.sqrt(np.mean(mic.reshape(blocks, BLOCK).astype(np.float64) ** 2, axis=1))
    out_rms = np.sqrt(np.mean(out.reshape(blocks, BLOCK).astype(np.float64) ** 2, axis=1))
    window = config.safety_cap.window_ms // 10
    headroom = 10 ** (config.safety_cap.headroom_db / 20)
    for b in range(blocks):
        assert out_rms[b] <= headroom * mic_rms[max(0, b - window + 1) : b + 1].max() * 1.0001
    assert np.max(np.abs(out)) <= 1.0
    assert stats.peak <= 1.0
