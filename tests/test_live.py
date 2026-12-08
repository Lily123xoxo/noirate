"""The live loop with a fake stream and pipeline: what is played, metrics lines, silence
when the pipeline fails, the rolling buffer saved by `mark`, recording, the pid file,
and `run` wired up with its signals. Every file goes to a temporary folder."""

import fcntl
import gc
import json
import os
import signal
import time
from pathlib import Path

import numpy as np
import pytest
from fakes import FakeClock, FakePipeline, FakeStream, numbered_block

from noirate import helper, live, storage, takes, watch
from noirate.audio import BLOCK, RATE, read_wav
from noirate.config import Config
from noirate.live import Controls, Rolling, Session, Snapshot, serve


@pytest.fixture(autouse=True)
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The pid file, mark notes, sessions and corpus all in a temporary folder."""
    monkeypatch.setattr(live, "PID_FILE", tmp_path / "live.pid")
    monkeypatch.setattr(takes, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(takes, "CORPUS", tmp_path / "corpus")
    return tmp_path


def make_session(tmp_path: Path, **changes) -> Session:
    folder = takes.new_folder(tmp_path / "sessions", "test")
    values = {
        "folder": folder,
        "config": Config(),
        "code_version": "abc1234",
        "play": True,
        "corpus": tmp_path / "corpus",
        "mark_dir": tmp_path / "marks",
    }
    return Session(**(values | changes))


def numbered(count: int) -> list:
    return [numbered_block(i) for i in range(count)]


def metrics(session: Session) -> list[dict]:
    lines = (session.folder / live.METRICS_FILE).read_text().splitlines()
    return [json.loads(line) for line in lines]


# ---------------------------------------------------------------------------------- loop


def test_every_block_is_processed_then_played(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    stream = FakeStream(numbered(50))
    summary = serve(stream, FakePipeline(), session, clock=FakeClock())

    assert summary.blocks == 50 and len(stream.played) == 50
    for i, played in enumerate(stream.played):
        np.testing.assert_array_equal(played, numbered_block(i)[0] * np.float32(0.5))
    assert summary.silenced == 0


def test_dry_run_plays_nothing(tmp_path: Path) -> None:
    session = make_session(tmp_path, play=False)
    stream = FakeStream(numbered(20))
    summary = serve(stream, FakePipeline(), session, clock=FakeClock())
    assert summary.blocks == 20 and stream.played == []
    assert "dry run" in takes.load(session.folder).note


def test_one_metrics_line_per_second(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    clock = FakeClock()
    made = []
    for i in range(350):  # 3.5 s: a steady tone, its feed 6 dB louder
        tone = np.float32(0.1) * np.sin(2 * np.pi * 1000 * (np.arange(BLOCK) + i * BLOCK) / RATE)
        tone = tone.astype(np.float32)
        made.append((tone, np.stack([2 * tone, 2 * tone], axis=1)))
    pipeline = FakePipeline(fail_on={150}, cap_on={10, 20, 250})
    serve(FakeStream(made, clock=clock), pipeline, session, clock=clock)

    lines = metrics(session)
    assert len(lines) == 4  # three whole seconds and the half at the end
    assert [line["blocks"] for line in lines] == [100, 100, 100, 50]
    assert [line["cap_triggers"] for line in lines] == [2, 0, 1, 0]
    assert [line["silenced"] for line in lines] == [0, 1, 0, 0]
    first = lines[0]
    assert set(first) == {
        "time",
        "elapsed_s",
        "mic_dbfs",
        "reference_dbfs",
        "cleaned_dbfs",
        "peak_dbfs",
        "mic_peak_dbfs",
        "cap_triggers",
        "blocks",
        "silenced",
        "slowest_ms",
        "noirate_io_dropped",
        "noirate_io_filled",
        "noirate_io_gaps",
        "mic_silent",
        "capped_from_dbfs",
        "read_wait_max_ms",
        "loop_max_ms",
        "outside_pipeline_max_ms",
        "gc_collections",
        "gc_max_ms",
        "watcher_ms",
        "saving_ms",
    }
    # A sine of amplitude 0.1 is -23.0 dBFS; doubled, -17.0; halved, -29.0.
    assert first["mic_dbfs"] == pytest.approx(-23.0, abs=0.1)
    assert first["reference_dbfs"] == pytest.approx(-17.0, abs=0.1)
    assert first["cleaned_dbfs"] == pytest.approx(-29.0, abs=0.1)
    assert first["peak_dbfs"] == pytest.approx(-26.0, abs=0.1)  # halved: peak 0.05
    assert first["mic_peak_dbfs"] == pytest.approx(-20.0, abs=0.1)  # peak 0.1
    assert first["noirate_io_filled"] == 0
    assert [line["mic_silent"] for line in lines] == [0, 0, 0, 0]
    # What the cap turned down, as it was before: the halved tone, -29.0 dBFS.
    assert [line["capped_from_dbfs"] for line in lines] == [-29.0, -120.0, -29.0, -120.0]
    assert first["elapsed_s"] == pytest.approx(1.0)
    assert 0 <= first["slowest_ms"] < 100


def test_metrics_count_a_silent_microphone_and_input_gaps(tmp_path: Path) -> None:
    """2026-12-07: while an audio driver was removed, Core Audio filled the microphone
    with zeros for seconds and left gaps in the input. Each second says how many blocks
    of the microphone were silent, and how many gaps noirate-io reported."""
    session = make_session(tmp_path)
    clock = FakeClock()
    rng = np.random.default_rng(3)
    made = []
    for i in range(250):
        mic = (0.01 * rng.standard_normal(BLOCK)).astype(np.float32)  # about -40 dBFS
        if 120 <= i < 135:
            mic[:] = 0.0  # the microphone delivered nothing
        if i == 140:
            mic *= np.float32(1e-3)  # -100 dBFS: as good as nothing
        made.append((mic, np.zeros((BLOCK, 2), dtype=np.float32)))

    def gap(i: int) -> None:
        if i == 160:
            stream.input_gaps = 2

    stream = FakeStream(made, clock=clock, before=gap)
    stream.input_gaps = 0
    serve(stream, FakePipeline(), session, clock=clock)
    lines = metrics(session)
    assert [line["mic_silent"] for line in lines] == [0, 16, 0]
    assert [line["noirate_io_gaps"] for line in lines] == [0, 2, 0]


class SlowWatcher(watch.Watcher):
    """Takes 20 ms to check the first second, on the watcher's thread. No leak check."""

    def check_second(self, second: watch.Second) -> list[watch.Event]:
        if second.elapsed_s == 1.0:
            time.sleep(0.02)
        return []

    def check_leak(self, elapsed_s, mic, reference, cleaned) -> list[watch.Event]:
        return []


def test_metrics_say_where_the_loop_time_went(tmp_path: Path) -> None:
    """Each second also says where the loop's time went besides the pipeline, so a cleaned
    block that reached noirate-io late can be put down to waiting for the block, the loop's
    own work, a garbage collection or another thread."""
    session = make_session(tmp_path, watcher=SlowWatcher())
    clock = FakeClock()

    def before(i: int) -> None:
        if i == 150:
            time.sleep(0.1)  # the block comes late: the loop waits for it

    class SlowToPlay(FakeStream):
        def play(self, cleaned: np.ndarray) -> None:
            if len(self.played) == 250:
                time.sleep(0.02)  # handing the cleaned block over is slow
            super().play(cleaned)

    class Collecting(FakePipeline):
        def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
            if self.calls == 50:
                gc.collect()
            return super().process(mic, reference)

    stream = SlowToPlay(numbered(350), clock=clock, before=before)
    serve(stream, Collecting(), session, clock=clock)

    lines = metrics(session)
    assert lines[0]["gc_collections"] >= 1 and lines[0]["gc_max_ms"] > 0
    assert lines[1]["read_wait_max_ms"] >= 100 and lines[1]["loop_max_ms"] >= 100
    assert lines[1]["watcher_ms"] >= 20, "the first second was checked while the loop waited"
    assert lines[2]["outside_pipeline_max_ms"] >= 20 and lines[2]["loop_max_ms"] >= 20
    assert lines[2]["read_wait_max_ms"] < 100
    assert [line["saving_ms"] for line in lines] == [0, 0, 0, 0]
    assert gc.callbacks.count(None) == 0 and not any(
        isinstance(callback, live.Collections) for callback in gc.callbacks
    ), "the collection timer is taken out again"


def test_metrics_count_the_time_saving_problem_takes(tmp_path: Path, clips_on) -> None:
    session = make_session(tmp_path)
    controls = Controls()

    def before(i: int) -> None:
        if i == 30:
            controls.mark()
        if i == 150:
            time.sleep(0.3)  # the take is written meanwhile, on its own thread

    clock = FakeClock()
    stream = FakeStream(numbered(250), clock=clock, before=before)
    summary = serve(stream, FakePipeline(), session, controls, clock=clock)
    assert len(summary.problem_takes) == 1
    assert metrics(session)[1]["saving_ms"] > 0


def made_up_session(sessions: Path, name: str, size: int) -> Path:
    """A session folder as the live tool leaves it: metrics.jsonl of `size` bytes."""
    folder = sessions / name
    folder.mkdir(parents=True)
    (folder / live.METRICS_FILE).write_bytes(b"x" * size)
    return folder


def test_the_data_folder_is_cleaned_up_at_the_start_and_every_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """At the start of a session and then every CLEAN_UP_EVERY_SECONDS (an hour; a second
    here) the data folder is cleaned up, off the loop: here the oldest session folders go
    until all of them fit their cap, never the running one."""
    monkeypatch.setattr(live, "CLEAN_UP_EVERY_SECONDS", 1.0)
    monkeypatch.setattr(storage, "SESSIONS_CAP_BYTES", 650_000)
    data = tmp_path / "data"
    sessions = data / "sessions"
    oldest = made_up_session(sessions, "2026-12-01_090000_live", 100_000)
    older = made_up_session(sessions, "2026-12-02_090000_dry-run", 100_000)
    running = made_up_session(sessions, "2026-12-09_090000_live", 500_000)
    later: list[Path] = []

    def before(i: int) -> None:
        if i == 150:  # an old session folder turns up while this one runs
            later.append(made_up_session(sessions, "2026-11-30_090000_live", 100_000))
            time.sleep(0.2)  # a clean-up still running is not started again: let it finish

    session = make_session(tmp_path, folder=running, clean_data=data)
    clock = FakeClock()
    stream = FakeStream(numbered(350), clock=clock, before=before)
    serve(stream, FakePipeline(), session, clock=clock)

    assert not oldest.exists() and not later[0].exists()
    assert older.exists() and running.exists()
    said = capsys.readouterr().err
    for gone in (oldest, later[0]):
        assert (
            f"Deleted the old session folder {gone} to keep session folders under their cap."
            in said
        )


def test_the_data_folder_is_not_cleaned_up_unless_asked(tmp_path: Path) -> None:
    old = made_up_session(tmp_path / "sessions", "2026-12-01_090000_live", 1000)
    serve(FakeStream(numbered(20)), FakePipeline(), make_session(tmp_path), clock=FakeClock())
    assert old.exists()


def test_run_cleans_up_the_data_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def fake_serve(stream, pipeline, session, controls):
        seen.append(session.clean_data)
        controls.stop_requested = True
        return live.Summary(folder=session.folder)

    monkeypatch.setattr(live, "find_blackhole", lambda: ("uid", "BlackHole 2ch"))
    monkeypatch.setattr(live, "_open_when_ready", lambda *args: FakeStream([]))
    monkeypatch.setattr(live, "serve", fake_serve)
    live.run(Config())
    assert seen == [storage.DATA]  # a temporary folder in tests (conftest)


def test_session_take_records_config_and_version(tmp_path: Path) -> None:
    config = Config(noise_suppression=True)
    session = make_session(tmp_path, config=config, played_to="BlackHole 2ch")
    serve(FakeStream(numbered(5)), FakePipeline(), session, clock=FakeClock())
    take = takes.load(session.folder)
    assert take.kind == "session"
    assert take.config == config.to_dict() and take.code_version == "abc1234"
    assert take.config_digest == config.digest()
    assert take.profile is None  # a config given, not a profile
    assert "BlackHole 2ch" in take.note and "numbers only" in take.note


def test_session_take_records_the_profile(tmp_path: Path) -> None:
    session = make_session(tmp_path, profile="protect-voice-careful")
    serve(FakeStream(numbered(5)), FakePipeline(), session, clock=FakeClock())
    data = json.loads((session.folder / takes.TAKE_FILE).read_text())
    assert data["profile"] == "protect-voice-careful"
    assert data["config_digest"] == Config().digest()
    # Next to the config, before the code version.
    keys = list(data)
    assert keys.index("config") + 1 == keys.index("config_digest")
    assert keys.index("profile") + 1 == keys.index("code_version")


def test_stop_ends_the_loop_after_the_current_block(tmp_path: Path) -> None:
    controls = Controls()

    def before(i: int) -> None:
        if i == 30:
            controls.stop()

    stream = FakeStream(numbered(100), before=before)
    summary = serve(stream, FakePipeline(), make_session(tmp_path), controls, clock=FakeClock())
    assert summary.blocks == 31


def test_noirate_io_failure_still_finishes_the_session(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    stream = FakeStream(numbered(10), fail_with=helper.NoirateIOError("The device went away."))
    with pytest.raises(helper.NoirateIOError, match="device went away"):
        serve(stream, FakePipeline(), session, clock=FakeClock())
    assert takes.load(session.folder).kind == "session"
    assert sum(line["blocks"] for line in metrics(session)) == 10


def test_devices_stopping_ends_the_session_without_an_error(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    stream = FakeStream(numbered(10), fail_with=helper.DevicesUnavailable("Stopped: asleep."))
    summary = serve(stream, FakePipeline(), session, clock=FakeClock())
    assert summary.devices_stopped and summary.blocks == 10
    assert takes.load(session.folder).kind == "session"


# ---------------------------------------------------------------------- silence on failure


def test_a_failing_pipeline_plays_silence(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    clock = FakeClock()
    stream = FakeStream(numbered(60), clock=clock)
    pipeline = FakePipeline(fail_on={10, 11, 12}, nan_on={40})
    summary = serve(stream, pipeline, make_session(tmp_path), clock=clock)

    assert len(stream.played) == 60  # a block for every block, never a gap
    for i, played in enumerate(stream.played):
        if i in (10, 11, 12, 40):
            assert not played.any()
        else:
            assert played.any()
    assert summary.silenced == 4
    said = capsys.readouterr().err
    assert said.count("replaced with silence") == 1  # at most once a second
    assert "4 blocks were replaced with silence" in said


# -------------------------------------------------------------------------- rolling buffer


def test_snapshot_keeps_up_with_writes_at_the_smallest_chunk() -> None:
    """The worst case: copying one block per write still gives the buffer at the mark."""
    ring = Rolling(0.1)  # 10 blocks
    for i in range(15):
        ring.write(*numbered_block(i), numbered_block(i)[0])
    snapshot = Snapshot(ring, "note", "2026-12-07T17:00:00+00:00", chunk=BLOCK)
    i = 15
    while not snapshot.done:
        snapshot.step()
        ring.write(*numbered_block(i), numbered_block(i)[0])
        i += 1
    expected = np.concatenate([numbered_block(j)[0] for j in range(5, 15)])
    np.testing.assert_array_equal(snapshot.mic, expected)
    np.testing.assert_array_equal(snapshot.reference[:, 0], -expected)


def test_mark_saves_the_rolling_buffer_as_a_problem_take(tmp_path: Path, clips_on) -> None:
    session = make_session(tmp_path, rolling_seconds=1.0, profile="protect-voice-eager")
    controls = Controls()
    marks = tmp_path / "marks"
    marks.mkdir()

    def before(i: int) -> None:
        if i == 250:
            (marks / "1-1.txt").write_text("music leaked")
            controls.mark()

    stream = FakeStream(numbered(400), before=before)
    summary = serve(stream, FakePipeline(), session, controls, clock=FakeClock())

    assert len(summary.problem_takes) == 1
    take = takes.load(summary.problem_takes[0])
    assert take.folder.parent == tmp_path / "corpus"
    assert take.kind == "problem" and take.note == "music leaked"
    assert take.config == Config().to_dict() and take.code_version == "abc1234"
    assert take.config_digest == Config().digest() and take.profile == "protect-voice-eager"
    # The last second before the mark: blocks 151 to 250 (the mark is seen after 250).
    expected = np.concatenate([numbered_block(j)[0] for j in range(151, 251)])
    np.testing.assert_array_equal(take.mic(), expected)
    np.testing.assert_array_equal(take.reference()[:, 1], expected / 4)
    cleaned = read_wav(take.folder / takes.CLEANED_FILE)[:, 0]
    np.testing.assert_array_equal(cleaned, expected / 2)
    assert list(marks.iterdir()) == []  # the note was taken


def test_mark_before_the_buffer_is_full_saves_what_there_is(tmp_path: Path, clips_on) -> None:
    session = make_session(tmp_path, rolling_seconds=10.0)
    controls = Controls()

    def before(i: int) -> None:
        if i == 30:
            controls.mark()

    stream = FakeStream(numbered(40), before=before)
    summary = serve(stream, FakePipeline(), session, controls, clock=FakeClock())
    take = takes.load(summary.problem_takes[0])
    assert len(take.mic()) == 31 * BLOCK and take.note == ""


def test_mark_near_the_end_is_finished_at_stop(tmp_path: Path, clips_on) -> None:
    session = make_session(tmp_path, rolling_seconds=5.0)
    controls = Controls()

    def before(i: int) -> None:
        if i == 599:
            controls.mark()

    stream = FakeStream(numbered(601), before=before)
    summary = serve(stream, FakePipeline(), session, controls, clock=FakeClock())
    take = takes.load(summary.problem_takes[0])
    expected = np.concatenate([numbered_block(j)[0] for j in range(100, 600)])
    np.testing.assert_array_equal(take.mic(), expected)


def test_record_writes_the_whole_session(tmp_path: Path, clips_on) -> None:
    session = make_session(tmp_path, record=True)
    stream = FakeStream(numbered(120))
    serve(stream, FakePipeline(fail_on={7}), session, clock=FakeClock())

    take = takes.load(session.folder)
    expected = np.concatenate([numbered_block(j)[0] for j in range(120)])
    np.testing.assert_array_equal(take.mic(), expected)
    assert take.reference().shape == (120 * BLOCK, 2)
    cleaned = read_wav(session.folder / takes.CLEANED_FILE)[:, 0]
    assert len(cleaned) == 120 * BLOCK
    assert not cleaned[7 * BLOCK : 8 * BLOCK].any()  # what was played: silence
    assert "sound recorded" in take.note


# -------------------------------------------------------------------------------- pid file


def test_pid_file_lives_as_long_as_the_run(elsewhere: Path) -> None:
    path = elsewhere / "live.pid"
    with live.pid_file():
        assert path.read_text().strip() == str(os.getpid())
        refused = pytest.raises(live.LiveError, match=rf"already running \(process {os.getpid()}\)")
        with refused, live.pid_file():
            pass
        assert path.exists()  # the refused claim did not remove it
    assert not path.exists()


def test_a_stale_pid_file_is_replaced(elsewhere: Path, capsys: pytest.CaptureFixture) -> None:
    path = elsewhere / "live.pid"
    path.write_text("99999\n")  # left by a crash: nobody holds its lock
    with live.pid_file():
        assert path.read_text().strip() == str(os.getpid())
    assert "did not stop cleanly" in capsys.readouterr().err
    assert not path.exists()


def test_mark_when_nothing_runs(elsewhere: Path, clips_on) -> None:
    with pytest.raises(live.LiveError, match="not running"):
        live.mark("x")


def test_mark_with_a_stale_pid_file(elsewhere: Path, clips_on) -> None:
    path = elsewhere / "live.pid"
    path.write_text("99999\n")
    with pytest.raises(live.LiveError, match="not running"):
        live.mark("x")
    assert not path.exists()


def test_ask_to_stop_when_nothing_runs(elsewhere: Path) -> None:
    sent = []
    assert live.ask_to_stop(send=lambda *a: sent.append(a)) is None
    (elsewhere / "live.pid").write_text("99999\n")  # left by a crash: nobody holds it
    assert live.ask_to_stop(send=lambda *a: sent.append(a)) is None
    assert sent == [] and not (elsewhere / "live.pid").exists()


def test_ask_to_stop_sends_sigterm_to_the_holder(elsewhere: Path) -> None:
    """The pid file is held by this process, standing in for a running tool; the signal
    goes to a fake, never to a process."""
    sent = []
    with live.pid_file():
        assert live.ask_to_stop(send=lambda *a: sent.append(a)) == os.getpid()
    assert sent == [(os.getpid(), signal.SIGTERM)]


def test_ask_to_stop_when_it_stopped_just_now(elsewhere: Path) -> None:
    def gone(pid: int, number: int) -> None:
        raise ProcessLookupError

    with live.pid_file():
        assert live.ask_to_stop(send=gone) is None


def test_ask_to_stop_waits_for_a_tool_that_is_just_starting(elsewhere: Path) -> None:
    """Locked but no pid written yet: it waits, then gives up with a sentence."""
    sent, slept = [], []
    with open(elsewhere / "live.pid", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(live.LiveError, match="just starting"):
            live.ask_to_stop(send=lambda *a: sent.append(a), sleep=slept.append)
    assert sent == [] and len(slept) == 20 and sum(slept) == pytest.approx(1.0)


def test_mark_leaves_the_note_and_signals(elsewhere: Path, clips_on) -> None:
    received = []
    previous = signal.signal(signal.SIGUSR1, lambda *_: received.append(True))
    try:
        with live.pid_file():
            live.mark("chorus leaked")
    finally:
        signal.signal(signal.SIGUSR1, previous)
    assert received == [True]
    assert live._take_notes(elsewhere / "live-marks") == ["chorus leaked"]


# ------------------------------------------------------------------------------------- run


def test_run_without_blackhole_says_how_to_get_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "devices", lambda: {"play_to": [{"name": "Speakers", "uid": "S"}]})
    with pytest.raises(live.LiveError, match="brew install --cask blackhole-2ch.*--dry-run"):
        live.run(Config())


def test_run_finds_blackhole(monkeypatch: pytest.MonkeyPatch) -> None:
    found = {
        "play_to": [
            {"name": "BlackHole 16ch", "uid": "BH16"},
            {"name": "BlackHole 2ch", "uid": "BH2"},
        ]
    }
    monkeypatch.setattr(helper, "devices", lambda: found)
    assert live.find_blackhole() == ("BH2", "BlackHole 2ch")


def test_run_refuses_a_device_and_a_dry_run() -> None:
    with pytest.raises(live.LiveError, match="not both"):
        live.run(Config(), play_to="X", dry_run=True)


def test_run_wires_signals_mark_and_the_pid_file(
    elsewhere: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, clips_on
) -> None:
    """A dry run on a fake stream: `mark` from "another terminal" and then Ctrl-C."""
    pid_seen = []

    def before(i: int) -> None:
        if i == 150:
            pid_seen.append((elsewhere / "live.pid").read_text().strip())
            live.mark("from the test")
        if i == 300:
            os.kill(os.getpid(), signal.SIGINT)

    stream = FakeStream(numbered(1000), before=before)
    opened = []

    def open_stream(play_to=None, **kwargs):
        opened.append(play_to)
        return stream

    monkeypatch.setattr(helper, "open_stream", open_stream)
    handlers = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGUSR1)}

    summary = live.run(Config(), dry_run=True)

    assert opened == [None] and stream.closed and stream.played == []
    assert pid_seen == [str(os.getpid())]
    assert not (elsewhere / "live.pid").exists()
    assert {n: signal.getsignal(n) for n in handlers} == handlers  # put back
    assert summary.blocks == 301
    assert summary.folder.parent == elsewhere / "sessions"
    problem = takes.load(summary.problem_takes[0])
    assert problem.note == "from the test" and problem.folder.parent == elsewhere / "corpus"
    assert len(problem.mic()) == 151 * BLOCK
    said = capsys.readouterr().err
    assert "Dry run" in said and "Ran for" in said and "Problem take saved" in said
