"""`live.run` when the sound devices stop delivering sound (the Mac sleeps, a device
changes): it ends the session, waits, and starts a new one, without exiting. noirate-io and
the pipeline are fakes, and waiting is a fake clock, so nothing really waits."""

import os
import signal
from pathlib import Path

import pytest
from fakes import FakePipeline, FakeStream, numbered_block
from test_commands_live import run as run_command

from noirate import helper, live, takes
from noirate.config import Config


@pytest.fixture(autouse=True)
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The pid file, mark notes, sessions and corpus all in a temporary folder."""
    monkeypatch.setattr(live, "PID_FILE", tmp_path / "live.pid")
    monkeypatch.setattr(takes, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(takes, "CORPUS", tmp_path / "corpus")
    return tmp_path


@pytest.fixture
def pipelines(monkeypatch: pytest.MonkeyPatch) -> list[FakePipeline]:
    """Every pipeline `run` makes, in order."""
    made: list[FakePipeline] = []

    def make(config: Config) -> FakePipeline:
        made.append(FakePipeline())
        return made[-1]

    monkeypatch.setattr(live, "Pipeline", make)
    return made


class FakeTime:
    """A clock that only moves when something sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self.on_sleep = None  # called with the number of sleeps so far

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(len(self.slept))

    def __call__(self) -> float:
        return self.now


class Opener:
    """Stands in for `helper.open_stream`: each call takes the next outcome, a stream to
    return or an error to raise, and notes when it was called and whether noirate-io's lines
    were to be passed on."""

    def __init__(self, outcomes: list, clock: FakeTime, before=None) -> None:
        self.outcomes = list(outcomes)
        self.clock = clock
        self.before = before
        self.at: list[float] = []
        self.echo: list[bool] = []

    def __call__(self, play_to=None, echo_stderr: bool = True):
        self.at.append(self.clock())
        self.echo.append(echo_stderr)
        if self.before is not None:
            self.before(len(self.at))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def stopped() -> helper.DevicesUnavailable:
    return helper.DevicesUnavailable(
        "Stopped: the combined device stopped delivering sound. The microphone or speakers "
        "may have been unplugged or changed; start noirate-io again."
    )


def blocks(count: int) -> list:
    return [numbered_block(i) for i in range(count)]


def interrupt_at(i: int):
    def before(j: int) -> None:
        if j == i:
            os.kill(os.getpid(), signal.SIGINT)

    return before


def sessions(elsewhere: Path) -> list[Path]:
    return sorted((elsewhere / "sessions").iterdir())


def test_devices_stopping_gives_two_sessions_and_no_exit(
    elsewhere: Path,
    pipelines: list[FakePipeline],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    clock = FakeTime()
    first = FakeStream(blocks(150), fail_with=stopped())
    second = FakeStream(blocks(500), before=interrupt_at(100))
    opener = Opener([first, second], clock)
    monkeypatch.setattr(helper, "open_stream", opener)

    summary = live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)

    assert summary is not None and summary.blocks == 101 and not summary.devices_stopped
    folders = sessions(elsewhere)
    assert len(folders) == 2 and summary.folder == folders[1]
    for folder in folders:
        assert takes.load(folder).kind == "session"  # the first was finished cleanly too
    assert first.closed and second.closed
    assert opener.at == [0.0, 2.0]  # one wait of 2 s in between
    # A fresh pipeline for the new session; each saw only its own session's blocks.
    assert len(pipelines) == 2 and [p.calls for p in pipelines] == [150, 101]
    assert opener.echo == [True, False]
    assert not (elsewhere / "live.pid").exists()
    said = capsys.readouterr().err
    assert said.count("The sound devices stopped delivering sound") == 1
    assert "The sound devices are back after 2 s. Starting a new session." in said
    assert said.count("Ran for") == 2


def test_a_failure_waiting_cannot_fix_exits_1_with_its_sentence(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    clock = FakeTime()
    sentence = "noirate-io is not allowed to use the microphone. Allow it in System Settings."
    opener = Opener([helper.NoirateIOError(sentence)], clock)
    monkeypatch.setattr(helper, "open_stream", opener)

    assert run_command("live", "--dry-run") == 1
    assert capsys.readouterr().err.strip().endswith(sentence)
    assert len(opener.at) == 1 and clock.slept == []
    assert not (elsewhere / "live.pid").exists()


def test_a_stream_failing_any_other_way_still_ends_the_run(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeTime()
    broken = FakeStream(
        blocks(20), fail_with=helper.NoirateIOError("noirate-io stopped with code 1.")
    )
    opener = Opener([broken, FakeStream(blocks(5))], clock)
    monkeypatch.setattr(helper, "open_stream", opener)

    with pytest.raises(helper.NoirateIOError, match="code 1"):
        live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)
    assert len(opener.at) == 1 and clock.slept == [] and broken.closed
    assert takes.load(sessions(elsewhere)[0]).kind == "session"


def test_repeated_failures_wait_2_s_each_time(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    clock = FakeTime()
    silent = FakeStream([], fail_with=stopped())  # starts, but no sound ever comes
    opener = Opener([stopped(), stopped(), silent, stopped(), FakeStream(blocks(5))], clock)
    monkeypatch.setattr(helper, "open_stream", opener)

    summary = live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)

    assert opener.at == [0.0, 2.0, 4.0, 6.0, 8.0]
    assert sum(clock.slept) == 8.0 and max(clock.slept) <= live.PAUSE_STEP_SECONDS
    assert silent.closed
    assert summary is not None and summary.blocks == 5
    assert len(sessions(elsewhere)) == 1  # tries that got no sound leave no session
    assert opener.echo == [True, False, False, False, False]  # noirate-io's lines once
    said = capsys.readouterr().err
    assert said.count("The sound devices stopped delivering sound") == 1
    assert "are back after 8 s" in said


def test_still_waiting_is_said_at_most_once_a_minute(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    clock = FakeTime()
    opener = Opener([stopped()] * 100 + [FakeStream(blocks(5))], clock)
    monkeypatch.setattr(helper, "open_stream", opener)

    live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)

    assert opener.at[-1] == 200.0
    lines = [line for line in capsys.readouterr().err.splitlines() if "Still waiting" in line]
    assert [line.split("(")[1].split(" so far")[0] for line in lines] == [
        "1 min 0 s",
        "2 min 0 s",
        "3 min 0 s",
    ]
    assert "noirate-io said: Stopped: the combined device stopped delivering sound" in lines[0]


def test_ctrl_c_while_waiting_stops_cleanly(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    clock = FakeTime()
    clock.on_sleep = lambda n: n == 3 and os.kill(os.getpid(), signal.SIGINT)
    opener = Opener([stopped()] * 10, clock)
    monkeypatch.setattr(helper, "open_stream", opener)
    handlers = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM)}

    summary = live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)

    assert summary is None
    assert len(clock.slept) == 3  # the wait ended at the signal, not 2 s later
    assert len(opener.at) == 1
    assert not (elsewhere / "live.pid").exists()
    assert {n: signal.getsignal(n) for n in handlers} == handlers
    assert "Stopped while waiting for the sound devices." in capsys.readouterr().err


def test_ctrl_c_while_waiting_exits_0(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the command, with real (shortened) sleeps."""
    monkeypatch.setattr(live, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(live, "PAUSE_STEP_SECONDS", 0.005)
    opener = Opener([stopped()] * 10, FakeTime(), before=interrupt_at(3))
    monkeypatch.setattr(helper, "open_stream", opener)

    assert run_command("live", "--dry-run") == 0
    assert len(opener.at) == 3
    assert not (elsewhere / "live.pid").exists()


def test_a_mark_while_waiting_saves_nothing(
    elsewhere: Path, pipelines: list, monkeypatch: pytest.MonkeyPatch, capsys, clips_on
) -> None:
    clock = FakeTime()

    def before(n: int) -> None:
        if n == 1:
            live.mark("while asleep")

    opener = Opener([stopped(), FakeStream(blocks(5))], clock, before=before)
    monkeypatch.setattr(helper, "open_stream", opener)

    summary = live.run(Config(), dry_run=True, sleep=clock.sleep, clock=clock)

    assert summary is not None and summary.problem_takes == []
    assert live._take_notes(elsewhere / "live-marks") == []
    assert "Nothing was saved for the mark" in capsys.readouterr().err
