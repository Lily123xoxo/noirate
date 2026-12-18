"""The live loop: noirate-io in, Pipeline, noirate-io out, with logging.

Numbers are logged always, and the watcher (`watch`) checks each second's numbers for
signs of a problem. Whether any sound is kept depends on `save_clips` in the local
settings file (`settings`), which is off unless that file turns it on; nothing on the
command line does.

- Off (the default): no sound is saved and none is held beyond the last two seconds the
  leak check needs. Detections are still logged, `mark` saves nothing and says so, and
  `--record` is refused.
- On: sound is kept in a rolling buffer in memory (two minutes). Two things save part
  of it as a `problem` take: `mark` (the last 60 s), and the watcher, which asks for the
  30 s around a detection. `--record` writes the whole session.

See decision 10 and "Watching for problems" in DESIGN.md before changing what is kept.

The loop itself is `serve`, which takes the stream and the pipeline as arguments so
tests can drive it with fakes; `run` wires up the real ones, the signals and the pid
file. Nothing slow happens on the loop's own thread: sound files are written by
background threads, checks run on the watcher's thread (fed through a queue, with a
copy of the sound the leak check needs), and a saved take is copied out of the rolling
buffer a second at a time between blocks rather than all at once.

How `mark` finds the live process: `run` holds an exclusive lock on `PID_FILE` for as
long as it runs, with its process id inside. The lock goes away with the process, so a
file left by a crash is recognised as stale (its lock is free) and replaced. `mark`
writes its note as a file in the folder next to it, then sends SIGUSR1. `ask_to_stop`
(used by `noirate profile`) finds it the same way and sends SIGTERM.
"""

import fcntl
import gc
import json
import os
import queue
import signal
import sys
import threading
import time
import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import IO, Protocol

import numpy as np

from noirate import helper, paths, settings, storage, takes, watch
from noirate.audio import BLOCK, RATE, SILENCE_DB, to_int16, write_wav
from noirate.config import Config
from noirate.pipeline import Pipeline, PipelineStats
from noirate.record import code_version
from noirate.takes import (
    CLEANED_FILE,
    EVENTS_FILE,
    METRICS_FILE,
    MIC_FILE,
    REFERENCE_FILE,
    Take,
)

ROLLING_SECONDS = 120
MARK_SECONDS = 60  # what `mark` saves
PID_FILE = paths.DATA / "live.pid"  # in data/, or in NOIRATE_DATA

SNAPSHOT_CHUNK = RATE  # frames of the rolling buffer copied per block while saving a take

# When the sound devices stop delivering sound (the Mac sleeps, a device changes), `run`
# waits and opens them again. See "When the devices stop" in DESIGN.md.
RETRY_SECONDS = 2.0  # between tries
STILL_WAITING_SECONDS = 60.0  # at most one "still waiting" sentence this often
PAUSE_STEP_SECONDS = 0.25  # a wait is slept in steps this long, so a stop is quick
# The data folder is cleaned up (`storage.clean_up`) at the start of each session and this
# often while it runs.
CLEAN_UP_EVERY_SECONDS = 3600.0

INSTALL_BLACKHOLE = (
    "BlackHole is not installed, so there is nowhere to send the cleaned sound. Run "
    "`brew install --cask blackhole-2ch` and reboot, or try it without playing with "
    "`uv run noirate live --dry-run`."
)


def saving_off_mark() -> str:
    """What the live tool says when a mark arrives while saving sound is off."""
    return (
        "Nothing was saved for the mark: saving sound is off, so the live tool holds no "
        f"sound. {settings.how_to_turn_on()}"
    )


def saving_off_mark_command() -> str:
    """What `mark` says when saving sound is off."""
    return f"Saving sound is off, so mark saved nothing. {settings.how_to_turn_on()}"


def saving_off_record() -> str:
    """Why `live --record` is refused when saving sound is off."""
    return (
        "Saving sound is off, so live --record is refused and nothing was started. "
        f"{settings.how_to_turn_on()}"
    )


def saving_line(save_clips: bool) -> str:
    """The one line `run` says at the start about what is kept."""
    if save_clips:
        return (
            f"Saving sound is on ({settings.PATH}): clips around detected problems and marks "
            f"are saved in {takes.CORPUS}."
        )
    return "Saving sound is off: only numbers are kept, no sound."


class LiveError(RuntimeError):
    """Something that stops the live tool, as a sentence saying what to do."""


class AlreadyRunning(LiveError):
    """Another live process holds the pid file. `live` exits with its own code for this
    (see `commands_live`), so Noirate.app can wait and retry instead of reporting a
    failure."""


class BlackHoleMissing(LiveError):
    """No BlackHole device to play to. `live` exits with its own code for this (see
    `commands_live`), so Noirate.app can say so and offer BlackHole's download page."""


def _now() -> str:
    """Local time with its offset, to the second, as take.json wants it."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------- the parts


class BlockSource(Protocol):
    """What the loop needs of a stream; `helper.Stream` is one."""

    def blocks(self) -> Iterator[tuple[np.ndarray, np.ndarray]]: ...

    def play(self, cleaned: np.ndarray) -> None: ...


class Processor(Protocol):
    """What the loop needs of a pipeline; `Pipeline` is one."""

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray: ...

    @property
    def stats(self) -> PipelineStats: ...


class Collections:
    """Python's garbage collections, timed through `gc.callbacks`. A collection holds every
    Python thread, the loop's included, wherever it was started, so each is a pause the
    loop may have sat through. Taken once a second by `take`; the callback only appends."""

    def __init__(self) -> None:
        self._started: float | None = None
        self._done: list[float] = []  # milliseconds, since the last `take`

    def __call__(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._started = time.perf_counter()
        elif self._started is not None:
            self._done.append((time.perf_counter() - self._started) * 1000)
            self._started = None

    def take(self) -> tuple[int, float]:
        """How many collections finished since the last call, and the longest in ms."""
        # Swapped, not cleared: a collection set off while the new list is made still lands
        # in the old one, which is read after.
        done, self._done = self._done, []
        return len(done), max(done, default=0.0)


class Rolling:
    """The last `seconds` of microphone, speaker feed and cleaned sound, in rings
    allocated once. Written one 10 ms block at a time; capacity is whole blocks, so a
    block never straddles the end of a ring."""

    def __init__(self, seconds: float) -> None:
        self.capacity = max(1, round(seconds * RATE / BLOCK)) * BLOCK
        self.mic = np.zeros(self.capacity, dtype=np.float32)
        self.reference = np.zeros((self.capacity, 2), dtype=np.float32)
        self.cleaned = np.zeros(self.capacity, dtype=np.float32)
        self.position = 0  # where the next block goes
        self.filled = 0  # frames holding sound, up to capacity
        self.written = 0  # frames written since the start; frame f is at f % capacity

    def write(self, mic: np.ndarray, reference: np.ndarray, cleaned: np.ndarray) -> None:
        """Adds one block, overwriting the oldest once full."""
        start, end = self.position, self.position + BLOCK
        self.mic[start:end] = mic
        self.reference[start:end] = reference
        self.cleaned[start:end] = cleaned
        self.position = end % self.capacity
        self.filled = min(self.filled + BLOCK, self.capacity)
        self.written += BLOCK

    def last(self, frames: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Copies of the newest `frames` (or all there is) of microphone, speaker feed and
        cleaned sound, oldest first. For the leak check, which runs on another thread."""
        frames = min(frames, self.filled)
        start = (self.position - frames) % self.capacity
        if start + frames <= self.capacity:
            part = slice(start, start + frames)
            return self.mic[part].copy(), self.reference[part].copy(), self.cleaned[part].copy()
        tail, head = slice(start, self.capacity), slice(0, self.position)
        return (
            np.concatenate([self.mic[tail], self.mic[head]]),
            np.concatenate([self.reference[tail], self.reference[head]]),
            np.concatenate([self.cleaned[tail], self.cleaned[head]]),
        )


class Snapshot:
    """A copy of part of a `Rolling`, taken a piece at a time: the `frames` before frame
    `end` (counted like `Rolling.written`), or as much of that as the buffer still holds.
    By default, everything up to now.

    Call `step` before each `Rolling.write`. Writes overwrite the oldest frames, and the
    copy starts at the oldest it needs and copies at least a block more per step than a
    write adds, so it stays ahead of the overwriting and is exactly what was asked for.
    """

    def __init__(
        self,
        ring: Rolling,
        note: str,
        created: str,
        frames: int | None = None,
        end: int | None = None,
        source: takes.Source = "marked",
        name: str = "",
        chunk: int = SNAPSHOT_CHUNK,
    ):
        self._ring = ring
        self._chunk = max(BLOCK, chunk // BLOCK * BLOCK)
        self.note = note
        self.created = created
        self.source = source
        self.name = name or (f"problem {note[:40]}" if note else "problem")  # for the folder
        self.end = ring.written if end is None else min(end, ring.written)
        oldest = ring.written - ring.filled
        first = oldest if frames is None else max(oldest, self.end - frames)
        self.first = min(first, self.end)  # nothing, if all of it is gone already
        self.length = self.end - self.first
        self._start = self.first % ring.capacity
        self.mic = np.empty(self.length, dtype=np.float32)
        self.reference = np.empty((self.length, 2), dtype=np.float32)
        self.cleaned = np.empty(self.length, dtype=np.float32)
        self.copied = 0

    @property
    def done(self) -> bool:
        return self.copied >= self.length

    def step(self) -> None:
        """Copies up to one chunk more, wrapping round the ring as needed."""
        target = min(self.length, self.copied + self._chunk)
        ring = self._ring
        while self.copied < target:
            source = (self._start + self.copied) % ring.capacity
            count = min(target - self.copied, ring.capacity - source)
            to = slice(self.copied, self.copied + count)
            frm = slice(source, source + count)
            self.mic[to] = ring.mic[frm]
            self.reference[to] = ring.reference[frm]
            self.cleaned[to] = ring.cleaned[frm]
            self.copied += count

    def finish(self) -> None:
        """Copies the rest at once; only for when no more blocks will be written."""
        while not self.done:
            self.step()


class Recorder:
    """Writes the session's sound as it goes, on a thread of its own, so a slow disk
    cannot stall the loop. Files are 16-bit WAV, like every take."""

    def __init__(self, folder: Path) -> None:
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._files = {
            "mic": self._open(folder / MIC_FILE, 1),
            "reference": self._open(folder / REFERENCE_FILE, 2),
            "cleaned": self._open(folder / CLEANED_FILE, 1),
        }
        self._thread = threading.Thread(target=self._write, name="recorder", daemon=True)
        self._thread.start()

    @staticmethod
    def _open(path: Path, channels: int) -> wave.Wave_write:
        wav = wave.open(str(path), "wb")  # noqa: SIM115 - open for the session, closed in close()
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        return wav

    def add(self, mic: np.ndarray, reference: np.ndarray, cleaned: np.ndarray) -> None:
        """Queues one block. Never blocks. The arrays must not be changed afterwards."""
        self._queue.put((mic, reference, cleaned))

    def _write(self) -> None:
        while (item := self._queue.get()) is not None:
            mic, reference, cleaned = item
            self._files["mic"].writeframes(to_int16(mic).astype("<i2").tobytes())
            self._files["reference"].writeframes(to_int16(reference).astype("<i2").tobytes())
            self._files["cleaned"].writeframes(to_int16(cleaned).astype("<i2").tobytes())

    def close(self) -> None:
        """Writes what is queued, then finishes the files' headers."""
        self._queue.put(None)
        self._thread.join()
        for wav in self._files.values():
            wav.close()


class Controls:
    """What the signal handlers change: flags the loop checks between blocks. Setting a
    flag is all a handler does, so a signal can never interrupt a block half done."""

    def __init__(self) -> None:
        self.stop_requested = False
        self.mark_requested = False

    def stop(self, *_: object) -> None:
        self.stop_requested = True

    def mark(self, *_: object) -> None:
        self.mark_requested = True


@dataclass
class Session:
    """Where a live session writes and what it keeps."""

    folder: Path  # the session's own folder under data/sessions
    config: Config
    code_version: str | None
    play: bool  # False for a dry run: capture and process, play nowhere
    profile: str | None = None  # the profile `config` came from; None: a config was given
    record: bool = False
    # Whether sound may be kept: clips, marks, the rolling buffer. Not given: what the
    # settings file says, so nothing keeps sound unless that file turns it on.
    save_clips: bool = field(default_factory=lambda: settings.load().save_clips)
    corpus: Path | None = None  # where problem takes are saved; None: takes.CORPUS
    mark_dir: Path | None = None  # where `mark` leaves notes; None: next to PID_FILE
    rolling_seconds: float = ROLLING_SECONDS
    played_to: str = ""  # device name, for take.json's note
    created: str = field(default_factory=_now)
    watcher: watch.Watcher | None = None  # None: a new `watch.Watcher`
    # The data folder to clean up (`storage.clean_up`) at the start and every
    # CLEAN_UP_EVERY_SECONDS, with this session as the running one. None: not cleaned.
    clean_data: Path | None = None

    @property
    def problem_corpus(self) -> Path:
        return self.corpus if self.corpus is not None else takes.CORPUS


@dataclass
class Summary:
    """How a session went, for the message at the end."""

    folder: Path
    seconds: float = 0.0
    blocks: int = 0
    cap_triggers: int = 0
    silenced: int = 0
    slowest_ms: float = 0.0
    noirate_io_dropped: int = 0
    events: int = 0  # detections by the watcher
    problem_takes: list[Path] = field(default_factory=list)
    devices_stopped: bool = False  # ended because the devices stopped delivering sound

    def text(self) -> str:
        """A few plain sentences."""
        parts = [
            (
                f"Ran for {_duration(self.seconds)}: {self.blocks} blocks processed, safety cap triggered "
                f"{self.cap_triggers} times, {self.silenced} blocks replaced with silence, "
                f"slowest block {self.slowest_ms:.2f} ms."
            )
        ]
        if self.noirate_io_dropped:
            parts.append(
                f"noirate-io dropped {self.noirate_io_dropped} capture blocks because they were not "
                "read in time."
            )
        if self.events:
            caught = (
                "1 possible problem" if self.events == 1 else f"{self.events} possible problems"
            )
            parts.append(f"The watcher caught {caught}. See them with `uv run noirate events`.")
        for folder in self.problem_takes:
            parts.append(f"Problem take saved in {folder}.")
        parts.append(f"Numbers are in {self.folder / METRICS_FILE}.")
        return "\n".join(parts)


# --------------------------------------------------------------------------- the watcher


@dataclass(frozen=True)
class Found:
    """A detection, the session time it was logged at, and where in the stream: `frame`
    is `Rolling.written` when the second (or leak window) it was seen in ended."""

    event: watch.Event
    time: str
    frame: int
    started_clip: bool

    def line(self) -> dict:
        """Its line in events.jsonl."""
        return {
            "time": self.time,
            "elapsed_s": self.event.elapsed_s,
            "sign": self.event.sign,
            "detail": self.event.detail,
            "numbers": self.event.numbers,
            "started_clip": self.started_clip,
        }

    def in_take(self, first: int) -> dict:
        """As listed in a problem take that starts at frame `first`: the line, plus `at_s`,
        where in the take the second it was seen in ended."""
        return self.line() | {"at_s": round((self.frame - first) / RATE, 2)}


class Watching:
    """Runs a `watch.Watcher` on a thread of its own, so a slow check can never delay
    sound. The loop hands it each second's numbers (and a copy of the sound the leak
    check needs) through a queue. Every detection is a line in events.jsonl; those that
    start a clip are also put on `clips`, for the loop to save once their 10 s after
    have been captured. With `clips` False (saving sound is off) no detection starts a
    clip. A check that fails is reported and skipped, never fatal."""

    def __init__(self, folder: Path, watcher: watch.Watcher, clips: bool = True) -> None:
        self._watcher = watcher
        self._clips = clips
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._found: list[Found] = []
        self._checked = -1  # frame up to which every second has been checked
        self._closed = False
        self._condition = threading.Condition()
        self._busy_ms = 0.0  # time spent checking since the last `busy`
        self._busy_lock = threading.Lock()
        self.clips: queue.SimpleQueue[Found] = queue.SimpleQueue()
        # Line-buffered, like metrics.jsonl. Made at the start, so a session with an empty
        # file is one that was watched and had nothing caught.
        self._file: IO[str] = open(folder / EVENTS_FILE, "a", buffering=1)  # noqa: SIM115 - closed in close()
        self._thread = threading.Thread(target=self._run, name="watcher", daemon=True)
        self._thread.start()

    def put(
        self,
        time: str,
        second: watch.Second,
        frame: int,
        sound: tuple[np.ndarray, np.ndarray, np.ndarray] | None,
    ) -> None:
        """Queues one second to check. Never blocks. `sound` is (mic, reference, cleaned)
        of the last leak window, copies the loop no longer touches, or None."""
        self._queue.put((time, second, frame, sound))

    def _run(self) -> None:
        while (item := self._queue.get()) is not None:
            when, second, frame, sound = item
            began = time.perf_counter()
            try:
                events = self._watcher.check_second(second)
                if sound is not None:
                    events += self._watcher.check_leak(second.elapsed_s, *sound)
                for event in events:
                    started = self._clips and self._watcher.clip_due(event)
                    found = Found(event, when, frame, started)
                    self._file.write(json.dumps(found.line()) + "\n")
                    with self._condition:
                        self._found.append(found)
                    if found.started_clip:
                        self.clips.put(found)
            except Exception as error:  # noqa: BLE001 - watching must never stop the call
                _say(f"The problem watcher skipped a second because a check failed: {error!r}")
            with self._busy_lock:
                self._busy_ms += (time.perf_counter() - began) * 1000
            with self._condition:
                self._checked = frame
                self._condition.notify_all()

    def busy(self) -> float:
        """Milliseconds the watcher spent checking, on its own thread, since the last call.
        It shares the interpreter with the loop, so this is time the loop may have waited."""
        with self._busy_lock:
            busy, self._busy_ms = self._busy_ms, 0.0
        return busy

    def found(self) -> list[Found]:
        """Every detection so far, oldest first."""
        with self._condition:
            return list(self._found)

    def between(self, first: int, end: int, timeout: float = 5.0) -> list[Found]:
        """Detections seen between frames `first` and `end`. Waits (up to `timeout`) for
        the seconds up to `end` to be checked, so a take lists everything inside it."""
        with self._condition:
            self._condition.wait_for(lambda: self._closed or self._checked >= end, timeout)
            return [found for found in self._found if first <= found.frame <= end]

    def close(self) -> None:
        """Checks what is queued, then stops the thread and closes events.jsonl."""
        self._queue.put(None)
        self._thread.join()
        self._file.close()
        with self._condition:
            self._closed = True
            self._condition.notify_all()


# ----------------------------------------------------------------------- notes from mark


def _mark_dir(session: Session | None = None) -> Path:
    if session is not None and session.mark_dir is not None:
        return session.mark_dir
    return PID_FILE.with_name("live-marks")


def _take_notes(folder: Path) -> list[str]:
    """Reads and removes every note `mark` has left, oldest first."""
    if not folder.is_dir():
        return []
    notes = []
    for path in sorted(folder.glob("*.txt")):
        try:
            notes.append(path.read_text().strip())
            path.unlink()
        except FileNotFoundError:
            continue
    return notes


def _save_problem(snapshot: Snapshot, session: Session, events: list[dict]) -> Path:
    """Writes a finished snapshot as a `problem` take, with the detections inside it.
    take.json goes last, so the corpus never lists a take whose sound is still being
    written."""
    folder = takes.new_folder(session.problem_corpus, snapshot.name)
    write_wav(folder / MIC_FILE, snapshot.mic)
    write_wav(folder / REFERENCE_FILE, snapshot.reference)
    write_wav(folder / CLEANED_FILE, snapshot.cleaned)
    Take(
        folder=folder,
        kind="problem",
        created=snapshot.created,
        note=snapshot.note,
        config=session.config.to_dict(),
        config_digest=session.config.digest(),
        profile=session.profile,
        code_version=session.code_version,
        source=snapshot.source,
        session=session.folder.name,
        events=events,
    ).save()
    return folder


# ------------------------------------------------------------------------------ the loop


def _dbfs(sum_squares: float, samples: int) -> float:
    if samples == 0:
        return SILENCE_DB
    return round(max(SILENCE_DB, 10 * float(np.log10(sum_squares / samples + 1e-12))), 1)


def _valid(cleaned: object) -> bool:
    """True for a block that may be played: float32, shape (480,), every sample finite."""
    return (
        isinstance(cleaned, np.ndarray)
        and cleaned.shape == (BLOCK,)
        and cleaned.dtype == np.float32
        and bool(np.isfinite(cleaned).all())
    )


def _peak_dbfs(peak: float) -> float:
    if peak <= 0:
        return SILENCE_DB
    return round(max(SILENCE_DB, 20 * float(np.log10(peak))), 1)


def serve(
    stream: BlockSource,
    pipeline: Processor,
    session: Session,
    controls: Controls | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Summary:
    """Runs the loop until the stream ends or `controls.stop_requested`.

    Per block: process, then play (unless a dry run). If the pipeline raises, or returns
    anything but a full block of finite samples, a block of zeros is played instead and
    counted; nothing unprocessed or partial is ever played. Once a second, by `clock`,
    one line goes to metrics.jsonl and the same numbers to the watcher. The session's
    take.json is written however the loop ends. If the devices stop delivering sound
    (`helper.DevicesUnavailable`), the session ends like a normal stop, with
    `Summary.devices_stopped` set; any other `NoirateIOError` from the stream is raised again
    after the take.json is written.

    Problem takes: a clip the watcher asks for is the 30 s around its detection (20
    before, 10 after, less if the session is younger), saved once the 10 s after have
    been captured; a `mark` saves the last MARK_SECONDS. One take is copied out of the
    rolling buffer at a time; the others wait their turn. When the session ends, waiting
    clips are saved with what there is. After each save the problem takes are kept
    under their cap (`storage.enforce_cap`).

    With `session.save_clips` False none of that happens: detections are logged with
    `started_clip` false, a mark saves nothing and says so, and the buffer holds only
    the last leak window, which the leak check reads.

    Each second's line also says where the loop's time went outside the pipeline: the
    longest wait for a block, the longest whole pass of the loop, the longest time spent
    on anything but waiting and the pipeline, garbage collections, and the time the
    watcher and saving problem takes took on their own threads. See "What a live session
    leaves behind" in DESIGN.md.

    With `session.clean_data` set, that data folder is cleaned up (`storage.clean_up`) on
    a thread of its own at the start and every CLEAN_UP_EVERY_SECONDS.
    """
    controls = controls or Controls()
    folder = session.folder
    # Saving off: hold only the leak check's window, never the two minutes.
    ring = Rolling(session.rolling_seconds if session.save_clips else watch.LEAK_WINDOW_SECONDS)
    silence = np.zeros(BLOCK, dtype=np.float32)
    summary = Summary(folder=folder)
    stats = pipeline.stats

    snapshot: Snapshot | None = None
    savers: list[threading.Thread] = []
    pending: list[Found] = []  # clips asked for, oldest first, waiting for their 10 s after
    clip_frames = round((watch.CLIP_BEFORE_SECONDS + watch.CLIP_AFTER_SECONDS) * RATE)
    after_frames = round(watch.CLIP_AFTER_SECONDS * RATE)
    leak_frames = round(watch.LEAK_WINDOW_SECONDS * RATE)
    cap_lock = threading.Lock()  # one save at a time decides what to delete

    saving_ms: list[float] = []  # how long each save took, since the last metrics line
    saving_lock = threading.Lock()

    def save(done: Snapshot) -> None:
        began = time.perf_counter()
        try:
            save_take(done)
        finally:
            with saving_lock:
                saving_ms.append((time.perf_counter() - began) * 1000)

    def save_take(done: Snapshot) -> None:
        events = [found.in_take(done.first) for found in watching.between(done.first, done.end)]
        try:
            saved = _save_problem(done, session, events)
        except Exception as error:  # noqa: BLE001 - a full disk must not stop the call
            _say(f"Could not save the problem take: {error}")
            return
        summary.problem_takes.append(saved)
        how = "automatically" if done.source == "auto" else "as marked"
        _say(f"Saved {done.length / RATE:.0f} s {how} as a problem take: {saved}")
        try:
            with cap_lock:
                deleted = storage.enforce_cap(session.problem_corpus)
        except Exception as error:  # noqa: BLE001 - as above
            _say(f"Could not check the space problem takes use: {error}")
            return
        for removed in deleted:
            _say(storage.said(removed, "problem take", "problem takes"))

    def hand_off(done: Snapshot) -> None:
        thread = threading.Thread(target=save, args=(done,), name="save problem take")
        thread.start()
        savers.append(thread)

    def clean_up(data: Path) -> None:
        try:
            with cap_lock:  # a save may be deciding what to delete too
                sentences = storage.clean_up(data, running=folder)
        except Exception as error:  # noqa: BLE001 - a full disk must not stop the call
            _say(f"Could not clean up {data}: {error}")
            return
        for sentence in sentences:
            _say(sentence)

    cleaners: list[threading.Thread] = []

    def start_clean_up() -> None:
        """Starts cleaning up the data folder on its own thread, unless that already runs."""
        if session.clean_data is None or any(thread.is_alive() for thread in cleaners):
            return
        thread = threading.Thread(target=clean_up, args=(session.clean_data,), name="clean up")
        thread.start()
        cleaners.append(thread)

    def clip(found: Found) -> Snapshot:
        return Snapshot(
            ring,
            f"Saved automatically: {found.event.detail}",
            _now(),
            frames=clip_frames,
            end=found.frame + after_frames,
            source="auto",
            name=f"problem auto {found.event.sign}",
        )

    # Per-second counters.
    mic_sq = ref_sq = out_sq = 0.0
    second_blocks = second_silenced = second_mic_silent = 0
    second_slowest = second_peak = second_mic_peak = 0.0
    # Where the loop's time goes outside the pipeline, per second (all in ms).
    second_wait = second_loop = second_outside = 0.0
    collections = Collections()
    caps_before = stats.cap_triggers
    stats.capped_loudest = 0.0
    drops_before = getattr(stream, "capture_drops", 0)
    fills_before = getattr(stream, "play_fills", 0)
    gaps_before = getattr(stream, "input_gaps", 0)
    # Sum of squares of a 10 ms block below which the microphone delivered nothing.
    mic_silent_sq = BLOCK * 10 ** (watch.MIC_SILENT_DBFS / 10)
    last_error: Exception | None = None

    started = clock()
    tick = started
    cleaned_at = started
    # Line-buffered, so each second's line is on disk even if the process dies.
    metrics: IO[str] = open(folder / METRICS_FILE, "a", buffering=1)  # noqa: SIM115 - closed in finally
    watching = Watching(
        folder,
        session.watcher if session.watcher is not None else watch.Watcher(),
        clips=session.save_clips,
    )
    recorder = Recorder(folder) if session.record and session.save_clips else None

    def write_metrics(now: float) -> None:
        nonlocal mic_sq, ref_sq, out_sq, second_blocks, second_silenced, second_slowest
        nonlocal second_peak, second_mic_peak, caps_before, drops_before, fills_before, last_error
        nonlocal second_mic_silent, gaps_before, second_wait, second_loop, second_outside
        caps = stats.cap_triggers
        drops = getattr(stream, "capture_drops", 0)
        fills = getattr(stream, "play_fills", 0)
        gaps = getattr(stream, "input_gaps", 0)
        capped = stats.capped_loudest
        stats.capped_loudest = 0.0
        gc_count, gc_longest = collections.take()
        with saving_lock:
            saved_ms = sum(saving_ms)
            saving_ms.clear()
        line = {
            "time": _now(),
            "elapsed_s": round(now - started, 3),
            "mic_dbfs": _dbfs(mic_sq, second_blocks * BLOCK),
            "reference_dbfs": _dbfs(ref_sq, second_blocks * BLOCK * 2),
            "cleaned_dbfs": _dbfs(out_sq, second_blocks * BLOCK),
            "peak_dbfs": _peak_dbfs(second_peak),
            "mic_peak_dbfs": _peak_dbfs(second_mic_peak),
            "cap_triggers": caps - caps_before,
            "blocks": second_blocks,
            "silenced": second_silenced,
            "slowest_ms": round(second_slowest, 3),
            "noirate_io_dropped": drops - drops_before,
            "noirate_io_filled": fills - fills_before,
            "noirate_io_gaps": gaps - gaps_before,
            "mic_silent": second_mic_silent,
            "capped_from_dbfs": _dbfs(capped, 1) if caps > caps_before else SILENCE_DB,
            "read_wait_max_ms": round(second_wait, 3),
            "loop_max_ms": round(second_loop, 3),
            "outside_pipeline_max_ms": round(second_outside, 3),
            "gc_collections": gc_count,
            "gc_max_ms": round(gc_longest, 3),
            "watcher_ms": round(watching.busy(), 3),
            "saving_ms": round(saved_ms, 3),
        }
        metrics.write(json.dumps(line) + "\n")
        second = watch.Second(**{name: line[name] for name in watch.Second.__dataclass_fields__})
        sound = ring.last(leak_frames) if ring.filled >= leak_frames else None
        watching.put(line["time"], second, ring.written, sound)
        if second_silenced:
            blocks = "1 block was" if second_silenced == 1 else f"{second_silenced} blocks were"
            _say(
                f"{blocks} replaced with silence in the last second because the pipeline "
                f"failed: {last_error!r}"
            )
        mic_sq = ref_sq = out_sq = 0.0
        second_blocks = second_silenced = second_mic_silent = 0
        second_slowest = second_peak = second_mic_peak = 0.0
        second_wait = second_loop = second_outside = 0.0
        caps_before, drops_before, fills_before, gaps_before = caps, drops, fills, gaps

    gc.callbacks.append(collections)
    try:
        start_clean_up()
        ready = time.perf_counter()  # when the loop last asked for a block
        for mic, reference in stream.blocks():
            begun = time.perf_counter()
            second_wait = max(second_wait, (begun - ready) * 1000)
            try:
                cleaned = pipeline.process(mic, reference)
                if not _valid(cleaned):
                    raise ValueError("the pipeline returned something other than a clean block")
            except Exception as error:  # noqa: BLE001 - any failure plays silence instead
                cleaned = silence
                summary.silenced += 1
                second_silenced += 1
                last_error = error
            took_ms = (time.perf_counter() - begun) * 1000

            if session.play:
                stream.play(cleaned)

            if snapshot is not None:
                snapshot.step()  # before the write, which overwrites the oldest frames
            ring.write(mic, reference, cleaned)
            if recorder is not None:
                # mic and reference are new arrays every block; the cleaned one may not be.
                recorder.add(mic, reference, cleaned.copy())

            summary.blocks += 1
            second_blocks += 1
            block_sq = float(np.dot(mic, mic))
            mic_sq += block_sq
            if block_sq < mic_silent_sq:
                second_mic_silent += 1
            flat = reference.reshape(-1)
            ref_sq += float(np.dot(flat, flat))
            out_sq += float(np.dot(cleaned, cleaned))
            second_peak = max(second_peak, float(cleaned.max()), -float(cleaned.min()))
            second_mic_peak = max(second_mic_peak, float(mic.max()), -float(mic.min()))
            second_slowest = max(second_slowest, took_ms)
            summary.slowest_ms = max(summary.slowest_ms, took_ms)

            while not watching.clips.empty():
                pending.append(watching.clips.get())
            if snapshot is not None and snapshot.done:
                hand_off(snapshot)
                snapshot = None
            if snapshot is None and pending and ring.written >= pending[0].frame + after_frames:
                snapshot = clip(pending.pop(0))
            elif controls.mark_requested and snapshot is None:
                controls.mark_requested = False
                note = "; ".join(n for n in _take_notes(_mark_dir(session)) if n)
                if session.save_clips:
                    snapshot = Snapshot(ring, note, _now(), frames=MARK_SECONDS * RATE)
                    _say(
                        f"Marked: saving the last {snapshot.length / RATE:.0f} s as a problem take."
                    )
                else:
                    _say(saving_off_mark())

            now = clock()
            if now - tick >= 1.0:
                write_metrics(now)
                tick = now
            if now - cleaned_at >= CLEAN_UP_EVERY_SECONDS:
                start_clean_up()
                cleaned_at = now
            if controls.stop_requested:
                break
            # A pass's times count in the line written after it ends, so the time a line
            # takes to write is in the next one.
            done = time.perf_counter()
            second_loop = max(second_loop, (done - ready) * 1000)
            second_outside = max(second_outside, (done - begun) * 1000 - took_ms)
            ready = done
    except helper.DevicesUnavailable:
        summary.devices_stopped = True  # `run` waits for them and starts a new session
    finally:
        gc.callbacks.remove(collections)  # what it counted is still read below
        ended = clock()
        if second_blocks:
            write_metrics(ended)
        metrics.close()
        watching.close()  # checks what is still queued first
        while not watching.clips.empty():
            pending.append(watching.clips.get())
        summary.seconds = ended - started
        summary.cap_triggers = stats.cap_triggers
        summary.noirate_io_dropped = getattr(stream, "capture_drops", 0)
        summary.events = len(watching.found())
        # No more blocks will be written: finish what is being copied, then save the clips
        # still waiting with what there is.
        if snapshot is not None:
            snapshot.finish()
            hand_off(snapshot)
        for found in pending:
            waiting = clip(found)
            waiting.finish()
            hand_off(waiting)
        if recorder is not None:
            recorder.close()
        for thread in savers + cleaners:
            thread.join()
        _write_session_take(session)
    return summary


def _write_session_take(session: Session) -> None:
    """The session's take.json: what ran, and whether its sound was kept."""
    how = f"played to {session.played_to}" if session.play else "dry run, played nowhere"
    recorded = session.record and session.save_clips
    kept = "sound recorded" if recorded else "numbers only, no sound kept"
    left_out = paths.leave_out()
    if left_out:
        # The session's reference is not everything the speakers played. Sessions from
        # before 2026-12-18 have no such note: their reference was everything.
        kept += f"; {', '.join(left_out)} left out of the speaker feed"
    Take(
        folder=session.folder,
        kind="session",
        created=session.created,
        note=f"Live session, {how}; {kept}.",
        config=session.config.to_dict(),
        config_digest=session.config.digest(),
        profile=session.profile,
        code_version=session.code_version,
    ).save()


# -------------------------------------------------------------------------- the pid file


@contextmanager
def pid_file(path: Path | None = None) -> Iterator[Path]:
    """Claims the pid file for this process for as long as the block runs.

    Refuses with `AlreadyRunning` if another live process holds it. A file left by a run
    that crashed has no lock on it, and is taken over. Removed again at the end.
    """
    path = path if path is not None else PID_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as handle:  # closing it releases the lock
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            holder = handle.read().strip() or "unknown"
            raise AlreadyRunning(
                f"noirate live is already running (process {holder}). Stop that one with "
                "Ctrl-C in its window first."
            ) from None
        try:
            handle.seek(0)
            if handle.read().strip():
                _say(f"Replaced {path.name} left by a live run that did not stop cleanly.")
            handle.truncate(0)
            handle.write(f"{os.getpid()}\n")
            handle.flush()
            yield path
        finally:
            path.unlink(missing_ok=True)


class _JustStarting(Exception):
    """The pid file is locked but its process id is not written yet."""


def _holder(path: Path) -> int | None:
    """The pid of the live process holding `path`, or None if none does. A stale file,
    from a run that crashed, is removed on the way. `_JustStarting` if the lock is held
    and the pid is not written yet."""
    try:
        with open(path) as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                text = handle.read().strip()
                if not text.isdigit():
                    raise _JustStarting from None
                return int(text)
            path.unlink(missing_ok=True)  # nobody holds it: left by a crash
    except FileNotFoundError:
        return None
    return None


def _running_pid(path: Path) -> int:
    """The pid of the live process holding `path`, or a `LiveError` if none does."""
    try:
        pid = _holder(path)
    except _JustStarting:
        raise LiveError("noirate live is just starting. Try mark again in a moment.") from None
    if pid is None:
        raise LiveError(
            "noirate live is not running, so there is nothing to mark. Start it with "
            "`uv run noirate live`."
        )
    return pid


def ask_to_stop(
    send: Callable[[int, int], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int | None:
    """Asks the running live tool to stop, with SIGTERM, which it treats like Ctrl-C: it
    finishes its session and exits 0. Returns its pid, or None if none is running. Used
    when a change needs a fresh start (`noirate profile`); Noirate.app then starts it
    again. `send` stands in for `os.kill` in tests.

    A tool that has the lock but has not written its pid yet is waited for, up to 1 s:
    it has already read its config by then, so it does need the restart.
    """
    for _ in range(20):
        try:
            pid = _holder(PID_FILE)
        except _JustStarting:
            sleep(0.05)
            continue
        if pid is None:
            return None
        try:
            (send or os.kill)(pid, signal.SIGTERM)
        except ProcessLookupError:
            return None  # it stopped just now
        return pid
    raise LiveError(
        "noirate live is just starting and could not be asked to stop. Stop it and start "
        "it again, or quit Noirate and open it again."
    )


def mark(note: str) -> None:
    """Asks the running live loop to save its last MARK_SECONDS, with a note. Refused,
    without asking, when the settings file has saving sound off."""
    if not settings.load().save_clips:
        raise LiveError(saving_off_mark_command())
    pid = _running_pid(PID_FILE)
    notes = _mark_dir()
    notes.mkdir(parents=True, exist_ok=True)
    path = notes / f"{time.time_ns()}-{os.getpid()}.txt"
    partial = path.with_suffix(".partial")
    partial.write_text(note)
    partial.replace(path)  # whole notes only: the live process reads *.txt
    try:
        os.kill(pid, signal.SIGUSR1)
    except ProcessLookupError:
        path.unlink(missing_ok=True)
        raise LiveError(
            "noirate live is not running (it stopped just now), so nothing was saved."
        ) from None


# ------------------------------------------------------------------------------- running


def find_blackhole() -> tuple[str, str]:
    """(uid, name) of the BlackHole device to play to, preferring the 2-channel one."""
    found = [d for d in helper.devices().get("play_to", []) if "BlackHole" in d.get("name", "")]
    if not found:
        raise BlackHoleMissing(INSTALL_BLACKHOLE)
    found.sort(key=lambda d: "2ch" not in d["name"])
    return found[0]["uid"], found[0]["name"]


class _Started:
    """A stream whose first block has already been read, which is how `run` knows the
    devices really are delivering sound: noirate-io can start, say it is streaming, and still
    get nothing from a device that is asleep. Yields that block first, then the rest."""

    def __init__(
        self,
        stream: helper.Stream,
        rest: Iterator[tuple[np.ndarray, np.ndarray]],
        first: tuple[np.ndarray, np.ndarray] | None,
    ) -> None:
        self._stream = stream
        self._rest = rest
        self._first = first

    @classmethod
    def read_first(cls, stream: helper.Stream) -> "_Started":
        """Waits for the stream's first block. Raises what the stream raises."""
        rest = iter(stream.blocks())
        return cls(stream, rest, next(rest, None))

    def blocks(self) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        if self._first is not None:
            first, self._first = self._first, None
            yield first
        yield from self._rest

    def play(self, cleaned: np.ndarray) -> None:
        self._stream.play(cleaned)

    @property
    def capture_drops(self) -> int:
        return getattr(self._stream, "capture_drops", 0)

    @property
    def play_fills(self) -> int:
        return getattr(self._stream, "play_fills", 0)

    @property
    def input_gaps(self) -> int:
        return getattr(self._stream, "input_gaps", 0)

    def close(self) -> None:
        self._stream.close()


def _duration(seconds: float) -> str:
    """Like "35 s" or "3 min 5 s"."""
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


def _waiting() -> str:
    return (
        "The sound devices stopped delivering sound, probably because the Mac went to sleep "
        f"or a device changed. Waiting for them, trying again every {RETRY_SECONDS:g} s; "
        "stop with Ctrl-C."
    )


def _pause(seconds: float, controls: Controls, sleep: Callable[[float], None]) -> None:
    """Sleeps for `seconds`, in short steps so that a stop request ends it early."""
    left = seconds
    while left > 0 and not controls.stop_requested:
        step = min(PAUSE_STEP_SECONDS, left)
        sleep(step)
        left -= step


def _drop_mark(controls: Controls, save_clips: bool = True) -> None:
    """A mark while waiting has no sound to save: says so and drops its note."""
    if controls.mark_requested:
        controls.mark_requested = False
        _take_notes(_mark_dir())
        if save_clips:
            _say("Nothing was saved for the mark: there is no sound while waiting for the devices.")
        else:
            _say(saving_off_mark())


def _open_when_ready(
    play_to: str | None,
    controls: Controls,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    waiting_since: float | None = None,
    save_clips: bool = True,
) -> _Started | None:
    """Starts noirate-io and waits for its first block. While the devices are not delivering
    sound (`helper.DevicesUnavailable`, on starting or before the first block), waits
    RETRY_SECONDS and tries again, saying it is still waiting at most once every
    STILL_WAITING_SECONDS. Any other failure is raised, as before. Returns None if asked
    to stop while waiting.

    `waiting_since` is the `clock` time the wait began, if the session before ended
    because the devices stopped. noirate-io's own lines are passed on until the waiting
    starts and again once the devices are back, but not from each try in between, so a
    long wait does not fill the app's log.
    """
    said = waiting_since
    while not controls.stop_requested:
        stream = None
        try:
            stream = helper.open_stream(play_to, echo_stderr=waiting_since is None)
            started = _Started.read_first(stream)
        except helper.DevicesUnavailable as error:
            if stream is not None:
                stream.close()
            now = clock()
            if waiting_since is None or said is None:  # the first try failed: start waiting
                waiting_since = said = now
                _say(_waiting())
            elif now - said >= STILL_WAITING_SECONDS:
                said = now
                _say(
                    f"Still waiting for the sound devices ({_duration(now - waiting_since)} so "
                    f"far). noirate-io said: {error}"
                )
            _drop_mark(controls, save_clips)
            _pause(RETRY_SECONDS, controls, sleep)
            continue
        except BaseException:
            if stream is not None:
                stream.close()
            raise
        if waiting_since is not None:
            log = getattr(stream, "log", None)
            if log is not None:
                log.echo = True
            _drop_mark(controls, save_clips)  # the new session has no sound before now
            _say(
                f"The sound devices are back after {_duration(clock() - waiting_since)}. "
                "Starting a new session."
            )
        return started
    return None


def run(
    config: Config,
    play_to: str | None = None,
    record: bool = False,
    dry_run: bool = False,
    sessions: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    profile: str | None = None,
) -> Summary | None:
    """Runs until interrupted. Writes a line of levels per second to the session's
    metrics.jsonl and what the watcher catches to events.jsonl. Reads the settings file
    once, at the start, and says in one line whether saving sound is on. Only when it is:
    with `record`, also writes the session's sound, and on SIGUSR1 saves the last
    MARK_SECONDS as a `problem` take. With saving off, `record` is refused before
    anything starts. Any failure of the pipeline plays silence rather than unprocessed
    or partial sound.

    `play_to` is a device UID; None looks for BlackHole. `dry_run` captures, processes
    and logs but plays nowhere (noirate-io is started without a play-to device). Stops on
    Ctrl-C or SIGTERM, printing a summary of each session, or when noirate-io fails.

    When the devices stop delivering sound (the Mac sleeps, headphones are plugged in),
    the session ends as if stopped; then it waits, trying every RETRY_SECONDS, and starts
    a new session with a fresh `Pipeline` once sound comes again, since the canceller's
    state is stale after a gap. The pid file is held throughout, so Noirate.app never
    sees a failure. `profile` is the name of the profile `config` came from, recorded in
    each take.json (None when a config was given). `sleep` and `clock` are for tests.
    Returns the last session's summary, or None if it was stopped before a session
    started.
    """
    if dry_run and play_to is not None:
        raise LiveError("Give a device to play to, or ask for a dry run, not both.")
    save_clips = settings.load().save_clips
    if record and not save_clips:
        raise LiveError(saving_off_record())
    name = ""
    if not dry_run:
        if play_to is None:
            play_to, name = find_blackhole()
        else:
            name = next(
                (d["name"] for d in helper.devices().get("play_to", []) if d["uid"] == play_to),
                play_to,
            )

    pipeline = Pipeline(config)
    version = code_version()
    controls = Controls()
    handled = (signal.SIGINT, signal.SIGTERM, signal.SIGUSR1)
    # Handlers first: SIGUSR1's default would end the process, and `mark` may send it
    # as soon as the pid file exists.
    previous = {number: signal.getsignal(number) for number in handled}
    signal.signal(signal.SIGINT, controls.stop)
    signal.signal(signal.SIGTERM, controls.stop)
    signal.signal(signal.SIGUSR1, controls.mark)
    summary: Summary | None = None
    try:
        with pid_file():
            _take_notes(_mark_dir())  # notes for an earlier run are not for this one
            _say(saving_line(save_clips))
            waiting_since: float | None = None
            while True:
                stream = _open_when_ready(
                    play_to, controls, sleep, clock, waiting_since, save_clips
                )
                if stream is None:
                    _say("Stopped while waiting for the sound devices.")
                    break
                try:
                    parent = sessions if sessions is not None else takes.SESSIONS
                    folder = takes.new_folder(parent, "dry-run" if dry_run else "live")
                    session = Session(
                        folder=folder,
                        config=config,
                        code_version=version,
                        play=not dry_run,
                        record=record,
                        save_clips=save_clips,
                        played_to=name,
                        profile=profile,
                        clean_data=storage.DATA,
                    )
                    if dry_run:
                        _say("Dry run: capturing and cleaning, playing nowhere.")
                    else:
                        _say(f"Playing the cleaned sound to {name}. Set Discord's input to it.")
                    _say(f"Session folder: {folder}. Stop with Ctrl-C.")
                    summary = serve(stream, pipeline, session, controls)
                finally:
                    stream.close()
                _say(summary.text())
                if not summary.devices_stopped or controls.stop_requested:
                    break
                waiting_since = clock()
                _say(_waiting())
                pipeline = Pipeline(config)  # the canceller's state is stale after a gap
                _pause(RETRY_SECONDS, controls, sleep)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return summary
