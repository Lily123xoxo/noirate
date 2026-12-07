"""The live loop with the watcher and saving sound on: events.jsonl, clips around a
detection (timing, the gap, the per-session limit, what take.json says), `mark` saving
60 s, and the cap checked after each save. Fake stream, fake pipeline, fake clock; every
file goes to a temporary folder."""

import json
from pathlib import Path

import numpy as np
import pytest
from fakes import FakeClock, FakePipeline, FakeStream, numbered_block
from test_live import make_session

from noirate import live, storage, takes, watch
from noirate.audio import BLOCK
from noirate.live import Controls, serve
from noirate.watch import Event, Second, Watcher

# Every test here is about saving sound, so it is turned on through the settings file.
# What happens with it off is in test_live_no_sound.py.
pytestmark = pytest.mark.usefixtures("clips_on")


@pytest.fixture(autouse=True)
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The pid file, mark notes, sessions and corpus all in a temporary folder."""
    monkeypatch.setattr(live, "PID_FILE", tmp_path / "live.pid")
    monkeypatch.setattr(takes, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(takes, "CORPUS", tmp_path / "corpus")
    return tmp_path


class Scripted(Watcher):
    """Reports a made-up problem at the given seconds; the clip rules are the real ones.
    No leak check, which would only slow these tests down."""

    def __init__(self, at: set[float]) -> None:
        super().__init__()
        self.at = at

    def check_second(self, second: Second) -> list[Event]:
        if second.elapsed_s in self.at:
            return [Event("broken_stream", second.elapsed_s, f"Made up at {second.elapsed_s:g} s.")]
        return []

    def check_leak(self, elapsed_s, mic, reference, cleaned) -> list[Event]:
        return []


def run_for(tmp_path: Path, blocks: int, at: set[float], **changes):
    session = make_session(tmp_path, watcher=Scripted(at), **changes)
    clock = FakeClock()
    stream = FakeStream([numbered_block(i) for i in range(blocks)], clock=clock)
    summary = serve(stream, FakePipeline(), session, clock=clock)
    return session, summary


def events(session) -> list[dict]:
    text = (session.folder / live.EVENTS_FILE).read_text()
    return [json.loads(line) for line in text.splitlines()]


def mic_of_blocks(first: int, end: int) -> np.ndarray:
    return np.concatenate([numbered_block(j)[0] for j in range(first, end)])


def test_a_clip_is_the_20_s_before_and_10_s_after(tmp_path: Path) -> None:
    session, summary = run_for(tmp_path, 4000, {25.0})
    assert len(summary.problem_takes) == 1
    clip = takes.load(summary.problem_takes[0])
    # The second ending at 25 s ends after block 2499: the clip is blocks 500 to 3499.
    np.testing.assert_array_equal(clip.mic(), mic_of_blocks(500, 3500))
    assert clip.kind == "problem" and clip.source == "auto"
    assert clip.note == "Saved automatically: Made up at 25 s."
    assert clip.session == session.folder.name
    assert clip.config == session.config.to_dict() and clip.code_version == "abc1234"
    assert len(clip.events) == 1
    inside = clip.events[0]
    assert inside["at_s"] == 20.0 and inside["elapsed_s"] == 25.0
    assert inside["sign"] == "broken_stream" and inside["started_clip"] is True
    assert clip.folder.name.endswith("problem-auto-broken-stream")


def test_a_young_session_gives_a_shorter_clip(tmp_path: Path) -> None:
    _, summary = run_for(tmp_path, 2000, {5.0})
    clip = takes.load(summary.problem_takes[0])
    np.testing.assert_array_equal(clip.mic(), mic_of_blocks(0, 1500))
    assert clip.events[0]["at_s"] == 5.0


def test_a_session_ending_early_saves_what_there_is(tmp_path: Path) -> None:
    _, summary = run_for(tmp_path, 2500, {20.0})
    clip = takes.load(summary.problem_takes[0])
    np.testing.assert_array_equal(clip.mic(), mic_of_blocks(0, 2500))


def test_one_clip_covers_what_is_inside_it_and_one_a_minute(tmp_path: Path) -> None:
    session, summary = run_for(tmp_path, 9000, {10.0, 15.0, 50.0, 75.0})
    found = events(session)
    assert [(e["elapsed_s"], e["started_clip"]) for e in found] == [
        (10.0, True),
        (15.0, False),  # inside the first clip
        (50.0, False),  # under a minute after it: logged only
        (75.0, True),
    ]
    clips = sorted(takes.load(folder).events[0]["elapsed_s"] for folder in summary.problem_takes)
    assert clips == [10.0, 75.0]
    first = next(
        takes.load(f) for f in summary.problem_takes if takes.load(f).events[0]["elapsed_s"] == 10.0
    )
    assert [(e["elapsed_s"], e["at_s"]) for e in first.events] == [(10.0, 10.0), (15.0, 15.0)]


def test_clips_per_session_are_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "CLIPS_PER_SESSION", 2)
    monkeypatch.setattr(watch, "CLIP_MIN_GAP_SECONDS", 1.0)
    session, summary = run_for(tmp_path, 3000, {5.0, 10.0, 15.0})
    assert len(summary.problem_takes) == 2
    assert [e["started_clip"] for e in events(session)] == [True, True, False]
    assert summary.events == 3


def test_events_jsonl_from_the_real_watcher(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    clock = FakeClock()
    stream = FakeStream([numbered_block(i) for i in range(300)], clock=clock)
    summary = serve(stream, FakePipeline(cap_on={150}), session, clock=clock)

    (line,) = events(session)
    assert set(line) == {"time", "elapsed_s", "sign", "detail", "numbers", "started_clip"}
    assert line["sign"] == "too_loud" and line["elapsed_s"] == 2.0
    assert line["numbers"]["cap_triggers"] == 1 and line["started_clip"] is True
    assert "safety cap triggered 1 time" in line["detail"]
    assert summary.events == 1
    assert "The watcher caught 1 possible problem" in summary.text()


def test_a_slow_block_is_logged_without_a_clip(tmp_path: Path) -> None:
    """Slow blocks are only logged, and do not hold back the next real clip."""

    class SlowThenBroken(Scripted):
        def check_second(self, second: Second) -> list[Event]:
            if second.elapsed_s == 10.0:
                return [Event("slow", 10.0, "A block took 9.00 ms.")]
            return super().check_second(second)

    session = make_session(tmp_path, watcher=SlowThenBroken({30.0}))
    clock = FakeClock()
    stream = FakeStream([numbered_block(i) for i in range(5000)], clock=clock)
    summary = serve(stream, FakePipeline(), session, clock=clock)
    assert [(e["sign"], e["elapsed_s"], e["started_clip"]) for e in events(session)] == [
        ("slow", 10.0, False),
        ("broken_stream", 30.0, True),
    ]
    assert len(summary.problem_takes) == 1


def test_a_quiet_session_leaves_an_empty_events_file(tmp_path: Path) -> None:
    session, summary = run_for(tmp_path, 300, set())
    assert (session.folder / live.EVENTS_FILE).read_text() == ""
    assert summary.events == 0 and summary.problem_takes == []


def test_a_failing_check_is_skipped_not_fatal(tmp_path: Path, capsys) -> None:
    class Broken(Watcher):
        def check_second(self, second: Second) -> list[Event]:
            raise RuntimeError("made-up bug")

    session = make_session(tmp_path, watcher=Broken())
    summary = serve(
        FakeStream([numbered_block(i) for i in range(250)]),
        FakePipeline(),
        session,
        clock=FakeClock(),
    )
    assert summary.blocks == 250
    assert "skipped a second" in capsys.readouterr().err


def test_mark_saves_the_last_60_s(tmp_path: Path) -> None:
    controls = Controls()

    def before(i: int) -> None:
        if i == 7000:
            controls.mark()

    session = make_session(tmp_path, watcher=Scripted(set()))
    stream = FakeStream([numbered_block(i) for i in range(7100)], before=before)
    summary = serve(stream, FakePipeline(), session, controls, clock=FakeClock())
    marked = takes.load(summary.problem_takes[0])
    assert marked.source == "marked" and marked.session == session.folder.name
    assert len(marked.mic()) == live.MARK_SECONDS * 100 * BLOCK
    np.testing.assert_array_equal(marked.mic(), mic_of_blocks(1001, 7001))


def test_the_cap_is_checked_after_every_save(tmp_path: Path, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(storage, "enforce_cap", lambda corpus: calls.append(corpus) or [])
    _, summary = run_for(tmp_path, 9000, {10.0, 75.0})
    assert len(summary.problem_takes) == 2
    assert calls == [tmp_path / "corpus"] * 2
