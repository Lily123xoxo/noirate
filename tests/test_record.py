"""record: takes made from a fake noirate-io stream into a temporary corpus, the labels for
each kind, and the takes it refuses."""

from pathlib import Path

import numpy as np
import pytest
from fakes import FakeStream

from noirate import helper, takes
from noirate.audio import BLOCK, RATE
from noirate.record import RecordError, record


def blocks(seconds: float, mic_level: float, feed_level: float, feed_from: float = 0.0):
    """Made-up blocks: a steady tone in the mic, and in the feed from `feed_from` seconds."""
    out = []
    for i in range(round(seconds * 100)):
        time = (np.arange(BLOCK) + i * BLOCK) / RATE
        tone = np.sin(2 * np.pi * 440 * time).astype(np.float32)
        mic = (mic_level * tone).astype(np.float32)
        level = feed_level if i / 100 >= feed_from else 0.0
        reference = np.stack([level * tone, -level * tone], axis=1).astype(np.float32)
        out.append((mic, reference))
    return out


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch):
    """Replaces noirate-io with a fake stream; returns a function that sets its blocks and
    records how the stream was opened."""
    opened: list = []

    def use(made: list, fail_with: Exception | None = None) -> list:
        def open_stream(play_to=None, **kwargs):
            opened.append(play_to)
            return FakeStream(made, fail_with=fail_with)

        monkeypatch.setattr(helper, "open_stream", open_stream)
        return opened

    return use


def test_echo_take_is_saved_with_labels(corpus: Path, capture) -> None:
    opened = capture(blocks(2, 0.1, 0.3))
    take = record("echo", 1.5, "Quiet Music", note="radio")

    assert opened == [None]  # never a play-to device
    assert take.folder.parent == corpus and take.folder.name.endswith("_quiet-music")
    loaded = takes.load(take.folder)
    assert loaded.kind == "echo" and loaded.note == "radio"
    assert [(x.start, x.end, x.what) for x in loaded.labels] == [(0.0, 1.5, "speakers_only")]
    assert len(loaded.mic()) == 150 * BLOCK
    assert loaded.reference().shape == (150 * BLOCK, 2)
    assert loaded.config is None


def test_voice_take_is_saved(corpus: Path, capture) -> None:
    capture(blocks(1, 0.1, 0.0))
    take = record("voice", 1, "talking")
    assert [x.what for x in takes.load(take.folder).labels] == ["voice_only"]


def test_mixed_take_is_labelled_at_quiet_until(corpus: Path, capture) -> None:
    capture(blocks(3, 0.1, 0.3))
    take = record("mixed", 3, "both", quiet_until=1.25)
    labels = [(x.start, x.end, x.what) for x in takes.load(take.folder).labels]
    assert labels == [(0.0, 1.25, "speakers_only"), (1.25, 3.0, "voice_over_speakers")]


@pytest.mark.parametrize("quiet_until", [None, 0.0, 3.0, 5.0])
def test_mixed_take_needs_a_sensible_quiet_until(corpus: Path, capture, quiet_until) -> None:
    opened = capture(blocks(3, 0.1, 0.3))
    with pytest.raises(RecordError, match="--quiet-until"):
        record("mixed", 3, "both", quiet_until=quiet_until)
    assert opened == []  # refused before recording anything
    assert list(corpus.iterdir()) == []


def test_quiet_until_is_only_for_mixed(corpus: Path, capture) -> None:
    capture(blocks(1, 0.1, 0.3))
    with pytest.raises(RecordError, match="only for mixed"):
        record("echo", 1, "x", quiet_until=0.5)


def test_voice_take_with_sound_in_the_speakers_is_refused(corpus: Path, capture) -> None:
    capture(blocks(2, 0.1, 0.01, feed_from=1.5))
    with pytest.raises(RecordError, match=r"speakers were playing something.*1\.5 s in"):
        record("voice", 2, "talking")
    assert list(corpus.iterdir()) == []


def test_echo_take_with_silent_speakers_is_refused(corpus: Path, capture) -> None:
    capture(blocks(2, 0.1, 0.0))
    with pytest.raises(RecordError, match="Nothing came through the speakers"):
        record("echo", 2, "music")
    assert list(corpus.iterdir()) == []


def test_noirate_io_stopping_early_saves_nothing(corpus: Path, capture) -> None:
    capture(blocks(1, 0.1, 0.3))
    with pytest.raises(RecordError, match=r"stopped after 1\.0 s of the 2 s"):
        record("echo", 2, "music")
    assert list(corpus.iterdir()) == []


def test_noirate_io_failure_is_passed_on(corpus: Path, capture) -> None:
    capture(blocks(0.5, 0.1, 0.3), fail_with=helper.NoirateIOError("The microphone went away."))
    with pytest.raises(helper.NoirateIOError, match="microphone went away"):
        record("echo", 2, "music")
    assert list(corpus.iterdir()) == []


@pytest.mark.parametrize("kind", ["problem", "session"])
def test_live_kinds_cannot_be_recorded(corpus: Path, capture, kind: str) -> None:
    capture(blocks(1, 0.1, 0.3))
    with pytest.raises(RecordError, match="come from the live tool"):
        record(kind, 1, "x")
