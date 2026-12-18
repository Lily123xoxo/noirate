"""Talks to `noirate-io`, the Swift program that does the device work.

Block format in DESIGN.md: a JSON line, then 10 ms blocks of float32, interleaved
mic, left, right. With a play-to device, cleaned mono blocks are written back.

noirate-io's standard error is always read, on a thread of its own: if it were piped and
never read, its once-a-second report would fill the pipe and stall it. Its lines are
passed on to our standard error and the last few are kept, so a failure can be reported
with noirate-io's own sentence.
"""

import json
import re
import signal
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import numpy as np

from noirate import paths
from noirate.audio import BLOCK, RATE

PACKAGE = paths.REPO / "audio-io"

# The only format this side understands. noirate-io's header must match it exactly.
HEADER = {"rate": RATE, "block": BLOCK, "mic_channels": 1, "reference_channels": 2}
CHANNELS = HEADER["mic_channels"] + HEADER["reference_channels"]
CAPTURE_BYTES = BLOCK * CHANNELS * 4  # 5760
PLAY_BYTES = BLOCK * 4  # 1920

# Exit codes of noirate-io (`ExitCode` in main.swift). Any other non-zero code, 1 included,
# is a failure a person has to fix.
EXIT_OK = 0
EXIT_TRY_AGAIN = 2  # the devices are not delivering sound right now; waiting may fix it
EXIT_USAGE = 64

# noirate-io's once-a-second report (`describe` in main.swift). Only "In the last second"
# lines are counted: the total at the end repeats them.
_DROPS = re.compile(r"In the last second: .*?(\d+) capture blocks dropped")
_FILLS = re.compile(r"In the last second: .*?(\d+) times silence was played")
_GAPS = re.compile(r"In the last second: .*?(\d+) gaps in the input from Core Audio")


class NoirateIOError(RuntimeError):
    """noirate-io failed, could not be built, or sent something this side cannot use. The
    message is a sentence a person can act on, usually noirate-io's own."""


class HeaderMismatch(NoirateIOError):
    """noirate-io's first line does not describe the block format this side expects."""


class DevicesUnavailable(NoirateIOError):
    """noirate-io stopped, or could not start, because the devices are not delivering sound
    right now: the Mac went to sleep, or a device was unplugged or is changing. Unlike
    other failures, waiting and starting noirate-io again can fix it. noirate-io says so with
    its own exit code (`EXIT_TRY_AGAIN`), not with a sentence to match."""


NOIRATE_IO_SOURCES = ("Sources/noirate-io", "Sources/AudioIO")


def _sources(package: Path) -> list[Path]:
    """The files noirate-io is built from.

    The package also holds the menu bar app. A change there, or to the manifest for
    its sake, must not make noirate-io look out of date: the next start would rebuild it
    for nothing, and when the app starts the tool at login that means a compile.
    """
    return [
        p for folder in NOIRATE_IO_SOURCES for p in (package / folder).rglob("*") if p.is_file()
    ]


def binary(package: Path = PACKAGE) -> Path:
    """Path to the release build of noirate-io, building it first if it is missing or
    older than its sources.

    When `NOIRATE_IO` names a program (as in the standalone app, which has no sources
    and no compiler), that is used as it is and nothing is built.
    """
    given = paths.noirate_io()
    if given is not None:
        if not given.is_file():
            raise NoirateIOError(
                f"{paths.IO_VARIABLE} names {given}, which is not there. Point it at "
                f"noirate-io, or unset it to use the one built in the repository."
            )
        return given

    path = package / ".build" / "release" / "noirate-io"
    newest = max((p.stat().st_mtime for p in _sources(package)), default=0.0)
    if path.exists() and path.stat().st_mtime >= newest:
        return path

    print("Building noirate-io (it is missing or its sources changed)...", file=sys.stderr)
    command = ["swift", "build", "-c", "release", "--package-path", str(package)]
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True)
    except FileNotFoundError:
        raise NoirateIOError(
            "swift is not installed, so noirate-io cannot be built. Install Xcode or the "
            "Command Line Tools, then try again."
        ) from None
    if result.returncode != 0 or not path.exists():
        tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-5:])
        raise NoirateIOError(
            f"Building noirate-io failed:\n{tail}\nRun `{' '.join(command)}` to see the whole error."
        )
    # A build that found nothing to do may leave the binary's time alone; mark it as
    # current so the next call does not build again.
    if path.stat().st_mtime < newest:
        path.touch()
    return path


def _last_sentence(text: str) -> str:
    """The last non-empty line of noirate-io's standard error, without its "noirate-io: "."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    return lines[-1].removeprefix("noirate-io: ")


def devices() -> dict:
    """What `noirate-io devices` reports: the microphone, the speaker device that would be
    tapped, and the devices sound could be played to."""
    command = [str(binary()), "devices"]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        sentence = _last_sentence(result.stderr) or f"it exited with code {result.returncode}"
        raise NoirateIOError(f"noirate-io could not list the devices: {sentence}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise NoirateIOError(
            "noirate-io's device list is not valid JSON. Rebuild it with "
            "`swift build -c release --package-path audio-io` and try again."
        ) from None


def parse_header(line: bytes) -> dict:
    """Checks noirate-io's first line against `HEADER` and returns it. Anything else, even
    a valid line describing another format, is a `HeaderMismatch`: blocks of another
    shape would be read as garbage, not as sound."""
    try:
        header = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        header = None
    if header != HEADER:
        shown = line[:200].decode("utf-8", "replace").strip() or "nothing"
        raise HeaderMismatch(
            f"noirate-io described its blocks as {shown}, but this side reads "
            f"{json.dumps(HEADER)}. The two halves are out of step: rebuild noirate-io with "
            "`swift build -c release --package-path audio-io`, and update both if the "
            "block format in DESIGN.md changed."
        )
    return header


def read_blocks(pipe: IO[bytes]) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Reads whole capture blocks from `pipe` until it ends.

    Yields (mic, reference): fresh, contiguous float32 arrays of shapes (480,) and
    (480, 2), as `Pipeline.process` requires. A partial block at the end is dropped.
    """
    while True:
        data = pipe.read(CAPTURE_BYTES)
        if not data or len(data) < CAPTURE_BYTES:
            return
        frames = np.frombuffer(data, dtype="<f4").reshape(BLOCK, CHANNELS)
        mic = np.ascontiguousarray(frames[:, 0], dtype=np.float32)
        reference = np.ascontiguousarray(frames[:, 1:], dtype=np.float32)
        yield mic, reference


class NoirateIOLog(threading.Thread):
    """Reads noirate-io's standard error to the end, passing lines on and keeping the last
    few. Also adds up the capture blocks noirate-io reports dropping, so a stall in Python
    shows up in the numbers, the times it played silence because no cleaned block was
    waiting, and the gaps Core Audio left in the input (where the microphone and the
    speaker feed can come back out of step)."""

    def __init__(self, pipe: IO[bytes], echo: bool = True) -> None:
        super().__init__(name="noirate-io stderr", daemon=True)
        self._pipe = pipe
        self.echo = echo  # pass lines on; may be switched on later
        self.lines: deque[str] = deque(maxlen=20)
        self.capture_drops = 0
        self.play_fills = 0
        self.input_gaps = 0

    def run(self) -> None:
        for raw in iter(self._pipe.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            self.lines.append(line)
            found = _DROPS.search(line)
            if found:
                self.capture_drops += int(found.group(1))
            found = _FILLS.search(line)
            if found:
                self.play_fills += int(found.group(1))
            found = _GAPS.search(line)
            if found:
                self.input_gaps += int(found.group(1))
            if self.echo:
                print(line, file=sys.stderr, flush=True)

    def last_sentence(self) -> str:
        """noirate-io's last line, without its prefix; empty if it said nothing."""
        return _last_sentence("\n".join(self.lines))


@dataclass
class Stream:
    """A running `noirate-io stream`."""

    process: subprocess.Popen
    rate: int
    block: int
    plays: bool = False  # opened with a play-to device
    log: NoirateIOLog | None = None
    _closing: bool = field(default=False, repr=False)

    @property
    def capture_drops(self) -> int:
        """Capture blocks noirate-io has reported dropping because they were not read in time."""
        return self.log.capture_drops if self.log else 0

    @property
    def play_fills(self) -> int:
        """Times noirate-io has reported playing silence because no cleaned block was waiting."""
        return self.log.play_fills if self.log else 0

    @property
    def input_gaps(self) -> int:
        """Gaps in the input that noirate-io has reported Core Audio leaving."""
        return self.log.input_gaps if self.log else 0

    def _failure(self, code: int) -> NoirateIOError:
        """An error for an exit code other than a normal stop, with noirate-io's sentence."""
        if self.log is not None:
            self.log.join(timeout=2)
        sentence = self.log.last_sentence() if self.log else ""
        if code == EXIT_USAGE:
            return NoirateIOError(f"noirate-io was started the wrong way: {sentence}")
        if code == EXIT_TRY_AGAIN:
            return DevicesUnavailable(sentence or "The sound devices stopped delivering sound.")
        return NoirateIOError(sentence or f"noirate-io stopped with exit code {code}.")

    def blocks(self) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """Yields (mic, reference) per 10 ms: shapes (480,) and (480, 2). Ends when
        noirate-io exits; raises `NoirateIOError` with its last sentence if it failed
        (`DevicesUnavailable` when the devices stopped delivering sound). Yields
        nothing once `close` has been called."""
        if self._closing:
            return
        yield from read_blocks(self.process.stdout)
        code = self.process.wait()
        if code != EXIT_OK and not self._closing:
            raise self._failure(code)

    def play(self, cleaned: np.ndarray) -> None:
        """Sends one cleaned block, shape (480,), to be played. Only valid when the
        stream was opened with a play-to device."""
        if not self.plays or self.process.stdin is None:
            raise RuntimeError("This stream was opened without a play-to device.")
        if cleaned.shape != (BLOCK,):
            raise ValueError(f"A cleaned block must have shape ({BLOCK},), got {cleaned.shape}.")
        data = np.asarray(cleaned, dtype="<f4").tobytes()
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except (BrokenPipeError, ValueError):
            # noirate-io has stopped taking blocks: it exited, or is exiting.
            try:
                code = self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                code = 1
            if code != EXIT_OK:
                raise self._failure(code) from None
            raise NoirateIOError("noirate-io stopped taking cleaned blocks.") from None

    def close(self) -> None:
        """Stops noirate-io the way a person would (SIGINT, or closing its input), waits for
        it, and frees the pipes. Safe to call more than once."""
        self._closing = True
        process = self.process
        if process.poll() is None:
            try:
                if self.plays and process.stdin is not None:
                    process.stdin.close()
                process.send_signal(signal.SIGINT)
            except (OSError, ValueError):
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except (OSError, ValueError):
                    pass
        if self.log is not None:
            self.log.join(timeout=2)


def open_stream(play_to: str | None = None, echo_stderr: bool = True) -> Stream:
    """Starts noirate-io. `play_to` is a device UID, or None to only capture.

    Reads and checks the header line before returning, so a stream that comes back is
    one whose blocks can be read. If noirate-io fails to start, raises `NoirateIOError` with
    its sentence (`DevicesUnavailable` if the devices are not delivering sound right now).
    `echo_stderr` passes noirate-io's messages on to our standard error.

    The programs `paths.leave_out` names (Discord, unless `NOIRATE_LEAVE_OUT` says
    otherwise) are kept out of the speaker feed, so what comes back as the reference does
    not have their sound in it.
    """
    command = [str(binary()), "stream"]
    if play_to is not None:
        command += ["--play-to", play_to]
    for prefix in paths.leave_out():
        command += ["--leave-out", prefix]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if play_to is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    log = NoirateIOLog(process.stderr, echo=echo_stderr)
    log.start()
    stream = Stream(process=process, rate=RATE, block=BLOCK, plays=play_to is not None, log=log)

    line = process.stdout.readline(1024)
    if not line:
        code = process.wait()
        stream.close()
        raise stream._failure(code if code != EXIT_OK else 1)
    try:
        header = parse_header(line)
    except HeaderMismatch:
        stream.close()
        raise
    stream.rate, stream.block = header["rate"], header["block"]
    return stream
