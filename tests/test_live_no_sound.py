"""The live tool with saving sound off, as on a fresh install (no data/settings.json):
glitches are still found and logged, metrics are the same, but no sound is saved or held
beyond the leak check's two seconds; `mark` and `--record` are refused with a sentence
naming the file that turns saving on. Fake stream, pipeline and clock; every file goes
to a temporary folder."""

import json
import os
import signal
from pathlib import Path

import pytest
from fakes import FakeClock, FakePipeline, FakeStream, numbered_block
from test_commands_live import line, session_with
from test_commands_live import run as run_command
from test_live import make_session
from test_live_waiting import FakeTime, Opener, stopped

from noirate import helper, live, settings, takes, watch
from noirate.audio import RATE
from noirate.config import Config
from noirate.live import Controls, serve
from noirate.watch import Watcher

TURN_ON = 'To turn it on, put {"save_clips": true} in {path} and start the live tool again.'


def turn_on(path: Path) -> str:
    return TURN_ON.replace("{path}", str(path))


@pytest.fixture(autouse=True)
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The pid file, mark notes, sessions and corpus all in a temporary folder."""
    monkeypatch.setattr(live, "PID_FILE", tmp_path / "live.pid")
    monkeypatch.setattr(takes, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(takes, "CORPUS", tmp_path / "corpus")
    return tmp_path


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> list[live.Rolling]:
    """Every sound buffer the loop makes."""
    made: list[live.Rolling] = []

    class Held(live.Rolling):
        def __init__(self, seconds: float) -> None:
            super().__init__(seconds)
            made.append(self)

    monkeypatch.setattr(live, "Rolling", Held)
    return made


class LeakWindows(Watcher):
    """The real rules for each second's numbers; the leak check only notes the length of
    the window of sound it is given (the measure itself is tested in test_watch.py)."""

    def __init__(self) -> None:
        super().__init__()
        self.windows: list[int] = []

    def check_leak(self, elapsed_s, mic, reference, cleaned):
        self.windows.append(len(mic))
        return []


def serve_with_glitches(tmp_path: Path, watcher: Watcher | None = None):
    """10 s of sound with the safety cap triggering at 2 s and at 7 s."""
    session = make_session(tmp_path, watcher=watcher)
    clock = FakeClock()
    stream = FakeStream([numbered_block(i) for i in range(1000)], clock=clock)
    summary = serve(stream, FakePipeline(cap_on={150, 650}), session, clock=clock)
    return session, summary


def lines_of(path: Path) -> list[dict]:
    return [json.loads(text) for text in path.read_text().splitlines()]


# ---------------------------------------------------------------------------- the loop


def test_saving_follows_the_settings_file(tmp_path: Path, settings_file: Path) -> None:
    assert make_session(tmp_path).save_clips is False  # no file: off
    settings_file.write_text('{"save_clips": true}')
    assert make_session(tmp_path).save_clips is True


def test_a_glitch_is_logged_and_no_sound_is_saved_or_held(
    tmp_path: Path, held: list[live.Rolling]
) -> None:
    watcher = LeakWindows()
    session, summary = serve_with_glitches(tmp_path, watcher)

    assert session.save_clips is False
    found = lines_of(session.folder / live.EVENTS_FILE)
    assert [(e["sign"], e["elapsed_s"], e["started_clip"]) for e in found] == [
        ("too_loud", 2.0, False),
        ("too_loud", 7.0, False),
    ]
    assert summary.events == 2 and summary.problem_takes == []
    assert watcher.clips == 0  # no clip was even counted
    assert not (tmp_path / "corpus").exists()
    names = {path.name for path in session.folder.iterdir()}
    assert names == {live.METRICS_FILE, live.EVENTS_FILE, takes.TAKE_FILE}
    # The only sound held is the leak check's window, and the check still gets it.
    (ring,) = held
    assert ring.capacity == round(watch.LEAK_WINDOW_SECONDS * RATE)
    leak_frames = round(watch.LEAK_WINDOW_SECONDS * RATE)
    assert watcher.windows and set(watcher.windows) == {leak_frames}
    assert "numbers only" in takes.load(session.folder).note


TIMINGS = (
    "read_wait_max_ms",
    "loop_max_ms",
    "outside_pipeline_max_ms",
    "gc_collections",
    "gc_max_ms",
    "watcher_ms",
    "saving_ms",
)


def test_the_metrics_are_the_same_with_saving_on_or_off(
    tmp_path: Path, settings_file: Path, held: list[live.Rolling]
) -> None:
    off, _ = serve_with_glitches(tmp_path)
    settings_file.write_text('{"save_clips": true}')
    on, summary = serve_with_glitches(tmp_path)

    def comparable(session) -> list[dict]:
        # The clock, and how fast this machine and its threads are. Saving takes time on
        # other threads only when it is on.
        drop = {"time", "slowest_ms", *TIMINGS}
        return [
            {k: v for k, v in m.items() if k not in drop}
            for m in lines_of(session.folder / live.METRICS_FILE)
        ]

    assert len(comparable(off)) == 10
    assert comparable(off) == comparable(on)
    # With it on, as before: two minutes held, and the first glitch saved as a clip.
    assert held[1].capacity == live.ROLLING_SECONDS * RATE
    assert len(summary.problem_takes) == 1


def test_a_mark_saves_nothing_and_says_so(
    tmp_path: Path, settings_file: Path, capsys: pytest.CaptureFixture
) -> None:
    session = make_session(tmp_path)
    controls = Controls()
    marks = tmp_path / "marks"
    marks.mkdir()

    def before(i: int) -> None:
        if i == 250:
            (marks / "1-1.txt").write_text("music leaked")
            controls.mark()

    stream = FakeStream([numbered_block(i) for i in range(400)], before=before)
    summary = serve(stream, FakePipeline(), session, controls, clock=FakeClock())

    assert summary.problem_takes == [] and not (tmp_path / "corpus").exists()
    assert list(marks.iterdir()) == []  # the note was dropped, not kept for later
    said = capsys.readouterr().err
    assert (
        "Nothing was saved for the mark: saving sound is off, so the live tool holds no "
        f"sound. {turn_on(settings_file)}"
    ) in said


def test_record_asked_of_the_loop_records_nothing(tmp_path: Path) -> None:
    """`run` refuses this first; the loop does not record even if asked directly."""
    session = make_session(tmp_path, record=True)
    serve(FakeStream([numbered_block(i) for i in range(50)]), FakePipeline(), session)
    assert not (session.folder / takes.MIC_FILE).exists()
    assert "numbers only" in takes.load(session.folder).note


# ------------------------------------------------------------------------------- run


def test_run_says_saving_is_off_and_a_signalled_mark_saves_nothing(
    elsewhere: Path,
    settings_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """SIGUSR1 is what `mark` sends; with saving off the loop drops it with a sentence."""

    def before(i: int) -> None:
        if i == 150:
            os.kill(os.getpid(), signal.SIGUSR1)
        if i == 300:
            os.kill(os.getpid(), signal.SIGINT)

    stream = FakeStream([numbered_block(i) for i in range(1000)], before=before)
    monkeypatch.setattr(helper, "open_stream", lambda play_to=None, **kwargs: stream)

    summary = live.run(Config(), dry_run=True)

    assert summary is not None and summary.blocks == 301 and summary.problem_takes == []
    assert not (elsewhere / "corpus").exists()
    said = capsys.readouterr().err.splitlines()
    assert said[0] == "Saving sound is off: only numbers are kept, no sound."
    assert (
        "Nothing was saved for the mark: saving sound is off, so the live tool holds no "
        f"sound. {turn_on(settings_file)}"
    ) in said


def test_run_says_when_saving_is_on(
    elsewhere: Path, clips_on: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    stream = FakeStream([numbered_block(i) for i in range(5)])
    monkeypatch.setattr(helper, "open_stream", lambda play_to=None, **kwargs: stream)
    live.run(Config(), dry_run=True)
    first = capsys.readouterr().err.splitlines()[0]
    assert first == (
        f"Saving sound is on ({clips_on}): clips around detected problems and marks are "
        f"saved in {elsewhere / 'corpus'}."
    )


def test_a_mark_while_waiting_says_saving_is_off(
    elsewhere: Path, settings_file: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    clock = FakeTime()

    def before(n: int) -> None:
        if n == 1:
            os.kill(os.getpid(), signal.SIGUSR1)

    opener = Opener([stopped(), FakeStream([numbered_block(i) for i in range(5)])], clock, before)
    monkeypatch.setattr(helper, "open_stream", opener)
    monkeypatch.setattr(live, "Pipeline", lambda config: FakePipeline())

    summary = live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)

    assert summary is not None and summary.problem_takes == []
    assert "saving sound is off, so the live tool holds no sound" in capsys.readouterr().err


def never_opened(*args, **kwargs):
    raise AssertionError("nothing should be started")


def test_record_is_refused_before_anything_starts(
    elsewhere: Path, settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(helper, "open_stream", never_opened)
    monkeypatch.setattr(helper, "devices", never_opened)
    with pytest.raises(live.LiveError) as error:
        live.run(Config(), record=True)
    assert str(error.value) == (
        "Saving sound is off, so live --record is refused and nothing was started. "
        + turn_on(settings_file)
    )
    assert not (elsewhere / "sessions").exists() and not (elsewhere / "live.pid").exists()


def test_live_record_exits_1_with_the_sentence(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(helper, "open_stream", never_opened)
    assert run_command("live", "--dry-run", "--record") == 1
    err = capsys.readouterr().err
    assert err.strip().endswith(
        "Saving sound is off, so live --record is refused and nothing was started. "
        + turn_on(settings_file)
    )


def test_a_broken_settings_file_stops_live_with_what_to_fix(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    settings_file.write_text('{"save_clips": "yes"}')
    monkeypatch.setattr(helper, "open_stream", never_opened)
    assert run_command("live", "--dry-run") == 1
    assert f'save_clips in {settings_file} must be true or false, not "yes".' in (
        capsys.readouterr().err
    )


# ------------------------------------------------------------------------------ mark


def test_mark_is_refused_and_the_live_tool_is_not_asked(
    elsewhere: Path, settings_file: Path, capsys
) -> None:
    received = []
    previous = signal.signal(signal.SIGUSR1, lambda *_: received.append(True))
    try:
        with live.pid_file():
            assert run_command("mark", "it crackled") == 1
    finally:
        signal.signal(signal.SIGUSR1, previous)
    assert received == []
    assert not (elsewhere / "live-marks").exists()
    assert capsys.readouterr().err.strip() == (
        f"Saving sound is off, so mark saved nothing. {turn_on(settings_file)}"
    )


# ---------------------------------------------------------------------------- events


def caught(elsewhere: Path) -> Path:
    return session_with(
        elsewhere,
        "2026-12-07_180000_live",
        [line(65.0, "too_loud", "The output jumped.", False)],
    )


def test_events_with_saving_off_say_there_are_no_clips(elsewhere: Path, capsys) -> None:
    caught(elsewhere)
    assert run_command("events") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "  18:15:02, 1 min 5 s in: The output jumped."
    assert out[-1] == "Saving sound is off, so there are no clips of these: only the numbers."
    assert not any("Clip" in text or "replay" in text for text in out)


def test_events_with_saving_on_do_not_say_it_is_off(elsewhere: Path, clips_on, capsys) -> None:
    caught(elsewhere)
    assert run_command("events") == 0
    assert "Saving sound is off" not in capsys.readouterr().out


def test_events_still_list_what_was_caught_with_a_broken_settings_file(
    elsewhere: Path, settings_file: Path, capsys
) -> None:
    settings_file.write_text("{")
    caught(elsewhere)
    assert run_command("events") == 0
    out = capsys.readouterr().out
    assert "The output jumped." in out and "Saving sound is off" not in out


def test_the_sentences_name_the_real_file_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    assert str(settings.PATH) in live.saving_off_mark_command()
    assert settings.PATH.parent.name == "data"
