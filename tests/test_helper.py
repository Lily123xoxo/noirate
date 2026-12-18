"""helper: noirate-io's block format read from bytes, the header check, failures carrying
noirate-io's sentence, and when noirate-io is rebuilt. No devices: noirate-io is replaced by
bytes in memory or by a small script that pretends to be it."""

import io
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from noirate import helper
from noirate.audio import BLOCK
from noirate.config import Config
from noirate.pipeline import Pipeline

HEADER_LINE = b'{"rate": 48000, "block": 480, "mic_channels": 1, "reference_channels": 2}\n'


def capture_bytes(blocks: int, partial: int = 0) -> tuple[bytes, np.ndarray]:
    """`blocks` whole capture blocks (and `partial` extra bytes), and the frames in them."""
    frames = np.arange(blocks * BLOCK * 3, dtype=np.float32).reshape(-1, 3) / 1e6
    data = frames.astype("<f4").tobytes() + b"\x00" * partial
    return data, frames


class FakeProcess:
    """Enough of a Popen for `Stream`: pipes in memory and a fixed exit code."""

    def __init__(self, stdout: bytes, code: int = 0, stderr: bytes = b"") -> None:
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.stdin = io.BytesIO()
        self.returncode = code

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def poll(self) -> int:
        return self.returncode


def stream_over(process: FakeProcess, plays: bool = False) -> helper.Stream:
    log = helper.NoirateIOLog(process.stderr, echo=False)
    log.start()
    log.join()
    return helper.Stream(process=process, rate=48000, block=BLOCK, plays=plays, log=log)


def test_blocks_parse_into_the_shapes_the_pipeline_takes() -> None:
    data, frames = capture_bytes(3, partial=100)
    blocks = list(helper.read_blocks(io.BytesIO(data)))

    assert len(blocks) == 3  # the partial block at the end is dropped
    pipeline = Pipeline(Config())
    for i, (mic, reference) in enumerate(blocks):
        assert mic.shape == (BLOCK,) and reference.shape == (BLOCK, 2)
        assert mic.dtype == np.float32 and reference.dtype == np.float32
        assert mic.flags.c_contiguous and reference.flags.c_contiguous
        rows = frames[i * BLOCK : (i + 1) * BLOCK]
        np.testing.assert_array_equal(mic, rows[:, 0])
        np.testing.assert_array_equal(reference, rows[:, 1:])
        assert pipeline.process(mic, reference).shape == (BLOCK,)


def test_each_block_is_a_new_array() -> None:
    data, _ = capture_bytes(2)
    (mic1, _), (mic2, _) = helper.read_blocks(io.BytesIO(data))
    mic1[:] = 0
    assert mic2.any()


def test_header_is_accepted_when_it_matches() -> None:
    assert helper.parse_header(HEADER_LINE) == helper.HEADER


@pytest.mark.parametrize(
    "line",
    [
        b'{"rate": 48000, "block": 512, "mic_channels": 1, "reference_channels": 2}\n',
        b'{"rate": 44100, "block": 480, "mic_channels": 1, "reference_channels": 2}\n',
        b'{"rate": 48000, "block": 480, "mic_channels": 1}\n',
        b"not json\n",
        b"\x00\x01\x02",
    ],
)
def test_header_mismatch_is_a_clear_error(line: bytes) -> None:
    with pytest.raises(helper.HeaderMismatch, match="rebuild noirate-io"):
        helper.parse_header(line)


def test_stream_ends_quietly_on_a_normal_stop() -> None:
    data, _ = capture_bytes(2)
    stream = stream_over(FakeProcess(data, code=0))
    assert len(list(stream.blocks())) == 2


def test_failure_carries_noirate_io_last_sentence() -> None:
    data, _ = capture_bytes(1)
    stderr = (
        b"noirate-io: Streaming. Stop with Ctrl-C.\n"
        b"noirate-io: Stopped: the combined device stopped delivering sound.\n"
    )
    stream = stream_over(FakeProcess(data, code=2, stderr=stderr))
    with pytest.raises(helper.DevicesUnavailable, match="^Stopped: the combined device stopped"):
        list(stream.blocks())


@pytest.mark.parametrize(
    ("code", "error", "try_again"),
    [
        (2, "^Could not start the combined device", True),
        (1, "^Could not start the combined device", False),
        (64, "^noirate-io was started the wrong way", False),
        (6, "^Could not start the combined device", False),
    ],
)
def test_exit_code_2_alone_means_try_again(code: int, error: str, try_again: bool) -> None:
    """Told apart by noirate-io's exit code, not its sentence, which is the same here."""
    stderr = b"noirate-io: Could not start the combined device (Core Audio error x).\n"
    stream = stream_over(FakeProcess(b"", code=code, stderr=stderr))
    with pytest.raises(helper.NoirateIOError, match=error) as raised:
        list(stream.blocks())
    assert isinstance(raised.value, helper.DevicesUnavailable) is try_again


def test_try_again_without_a_sentence_still_says_what_happened() -> None:
    stream = stream_over(FakeProcess(b"", code=helper.EXIT_TRY_AGAIN))
    with pytest.raises(helper.DevicesUnavailable, match="stopped delivering sound"):
        list(stream.blocks())


def test_play_reports_devices_stopping_as_try_again() -> None:
    process = FakeProcess(
        b"", code=2, stderr=b"noirate-io: Stopped: the combined device stopped.\n"
    )
    stream = stream_over(process, plays=True)
    process.stdin.close()  # noirate-io has gone: writing fails
    with pytest.raises(helper.DevicesUnavailable, match="combined device stopped"):
        stream.play(np.zeros(BLOCK, dtype=np.float32))


def test_no_failure_after_closing_it_ourselves() -> None:
    stream = stream_over(FakeProcess(b"", code=-9))
    stream.close()
    assert list(stream.blocks()) == []


def test_play_sends_whole_little_endian_blocks() -> None:
    process = FakeProcess(b"")
    stream = stream_over(process, plays=True)
    cleaned = np.linspace(-1, 1, BLOCK, dtype=np.float32)
    stream.play(cleaned)
    sent = process.stdin.getvalue()
    assert len(sent) == helper.PLAY_BYTES
    np.testing.assert_array_equal(np.frombuffer(sent, dtype="<f4"), cleaned)
    with pytest.raises(ValueError):
        stream.play(cleaned[:100])


def test_play_without_a_device_is_refused() -> None:
    stream = stream_over(FakeProcess(b""))
    with pytest.raises(RuntimeError, match="without a play-to device"):
        stream.play(np.zeros(BLOCK, dtype=np.float32))


def test_log_adds_up_dropped_blocks_once() -> None:
    stderr = (
        b"noirate-io: In the last second: 3 capture blocks dropped because standard output was "
        b"not read fast enough.\n"
        b"noirate-io: In the last second: 2 capture blocks dropped because standard output was "
        b"not read fast enough; 1 gaps in the input from Core Audio.\n"
        b"noirate-io: Stopped: asked to stop. In total: 5 capture blocks dropped because ...\n"
    )
    log = helper.NoirateIOLog(io.BytesIO(stderr), echo=False)
    log.run()
    assert log.capture_drops == 5
    assert log.last_sentence().startswith("Stopped: asked to stop.")


# ------------------------------------------------------------ a script pretending to be noirate-io


def fake_noirate_io(tmp_path: Path, body: str) -> Path:
    """An executable Python script standing in for the noirate-io binary."""
    path = tmp_path / "noirate-io"
    path.write_text(f"#!{sys.executable}\nimport sys, time\n{body}\n")
    path.chmod(0o755)
    return path


def test_open_stream_reads_a_real_pipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data, frames = capture_bytes(4)
    (tmp_path / "blocks").write_bytes(data)
    script = fake_noirate_io(
        tmp_path,
        f"sys.stdout.buffer.write({HEADER_LINE!r})\n"
        f"sys.stdout.buffer.write(open({str(tmp_path / 'blocks')!r}, 'rb').read())\n"
        "sys.stderr.write('noirate-io: Stopped: standard output closed.\\n')\n",
    )
    monkeypatch.setattr(helper, "binary", lambda: script)
    stream = helper.open_stream(echo_stderr=False)
    try:
        blocks = list(stream.blocks())
    finally:
        stream.close()
    assert len(blocks) == 4
    np.testing.assert_array_equal(blocks[3][1], frames[3 * BLOCK :, 1:])


def test_open_stream_passes_on_the_programs_to_leave_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "arguments"
    script = fake_noirate_io(
        tmp_path,
        f"open({str(seen)!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        f"sys.stdout.buffer.write({HEADER_LINE!r})\n",
    )
    monkeypatch.setattr(helper, "binary", lambda: script)
    monkeypatch.delenv("NOIRATE_LEAVE_OUT", raising=False)
    helper.open_stream("X", echo_stderr=False).close()
    assert seen.read_text() == "stream --play-to X --leave-out com.hnc.Discord"

    monkeypatch.setenv("NOIRATE_LEAVE_OUT", "com.hnc.Discord, com.example.Call")
    helper.open_stream(echo_stderr=False).close()
    assert seen.read_text() == "stream --leave-out com.hnc.Discord --leave-out com.example.Call"

    monkeypatch.setenv("NOIRATE_LEAVE_OUT", "nothing")
    helper.open_stream(echo_stderr=False).close()
    assert seen.read_text() == "stream"


def test_open_stream_fails_with_noirate_io_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake_noirate_io(
        tmp_path,
        "sys.stderr.write('noirate-io: No device has the UID X (given for --play-to).\\n')\n"
        "sys.exit(1)",
    )
    monkeypatch.setattr(helper, "binary", lambda: script)
    with pytest.raises(helper.NoirateIOError, match="^No device has the UID X"):
        helper.open_stream("X", echo_stderr=False)


def test_open_stream_says_try_again_when_noirate_io_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake_noirate_io(
        tmp_path,
        "sys.stderr.write('noirate-io: There is no default microphone. Connect one.\\n')\nsys.exit(2)",
    )
    monkeypatch.setattr(helper, "binary", lambda: script)
    with pytest.raises(helper.DevicesUnavailable, match="^There is no default microphone"):
        helper.open_stream(echo_stderr=False)


def test_open_stream_refuses_a_different_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake_noirate_io(
        tmp_path,
        'sys.stdout.write(\'{"rate": 48000, "block": 960, "mic_channels": 1, '
        '"reference_channels": 2}\\n\'); sys.stdout.flush(); time.sleep(30)',
    )
    monkeypatch.setattr(helper, "binary", lambda: script)
    with pytest.raises(helper.HeaderMismatch, match='"block": 960'):
        helper.open_stream(echo_stderr=False)


# ------------------------------------------------------------------------------ building


def make_package(tmp_path: Path) -> tuple[Path, Path, Path]:
    package = tmp_path / "audio-io"
    source = package / "Sources" / "noirate-io" / "main.swift"
    source.parent.mkdir(parents=True)
    source.write_text("// made up")
    (package / "Package.swift").write_text("// made up")
    built = package / ".build" / "release" / "noirate-io"
    built.parent.mkdir(parents=True)
    built.write_text("binary")
    return package, source, built


def test_binary_is_not_rebuilt_when_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package, source, built = make_package(tmp_path)
    os.utime(source, (1000, 1000))
    os.utime(package / "Package.swift", (1000, 1000))
    os.utime(built, (2000, 2000))

    def no_build(*args, **kwargs):
        raise AssertionError("should not build")

    monkeypatch.setattr(subprocess, "run", no_build)
    assert helper.binary(package) == built


def test_binary_is_not_rebuilt_for_the_app_or_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package, source, built = make_package(tmp_path)
    app_source = package / "Sources" / "NoirateApp" / "main.swift"
    app_source.parent.mkdir(parents=True)
    app_source.write_text("// made up")
    os.utime(source, (1000, 1000))
    os.utime(built, (2000, 2000))
    os.utime(app_source, (3000, 3000))
    os.utime(package / "Package.swift", (3000, 3000))

    def no_build(*args, **kwargs):
        raise AssertionError("should not build")

    monkeypatch.setattr(subprocess, "run", no_build)
    assert helper.binary(package) == built


def test_binary_is_rebuilt_when_a_source_is_newer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package, source, built = make_package(tmp_path)
    os.utime(built, (1000, 1000))
    os.utime(source, (2000, 2000))
    calls = []

    def build(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", build)
    assert helper.binary(package) == built
    assert calls == [["swift", "build", "-c", "release", "--package-path", str(package)]]
    assert built.stat().st_mtime >= source.stat().st_mtime  # not rebuilt next time


def test_failed_build_says_how_to_see_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package, _, built = make_package(tmp_path)
    built.unlink()

    def build(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "error: something broke")

    monkeypatch.setattr(subprocess, "run", build)
    with pytest.raises(helper.NoirateIOError, match="something broke"):
        helper.binary(package)


def test_log_adds_up_silence_filled_in() -> None:
    stderr = (
        b"noirate-io: In the last second: 14 times silence was played because no cleaned block "
        b"was waiting.\n"
        b"noirate-io: In the last second: 2 capture blocks dropped because standard output was "
        b"not read fast enough; 1 times silence was played because no cleaned block was "
        b"waiting.\n"
        b"noirate-io: Stopped: asked to stop. In total: 15 times silence was played because ...\n"
    )
    log = helper.NoirateIOLog(io.BytesIO(stderr), echo=False)
    log.run()
    assert log.play_fills == 15 and log.capture_drops == 2
    stream = helper.Stream(process=FakeProcess(b""), rate=48000, block=BLOCK, log=log)
    assert stream.play_fills == 15


def test_log_adds_up_gaps_in_the_input() -> None:
    """2026-12-07: the microphone fell out of step with the speaker feed at a gap Core
    Audio left in the input, so the gaps go into the numbers too."""
    stderr = (
        b"noirate-io: In the last second: 1 gaps in the input from Core Audio.\n"
        b"noirate-io: In the last second: 2 capture blocks dropped because standard output was "
        b"not read fast enough; 2 gaps in the input from Core Audio.\n"
        b"noirate-io: Stopped: asked to stop. In total: 3 gaps in the input from Core Audio.\n"
    )
    log = helper.NoirateIOLog(io.BytesIO(stderr), echo=False)
    log.run()
    assert log.input_gaps == 3 and log.capture_drops == 2
    stream = helper.Stream(process=FakeProcess(b""), rate=48000, block=BLOCK, log=log)
    assert stream.input_gaps == 3
