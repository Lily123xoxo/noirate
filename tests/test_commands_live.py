"""The device commands: arguments, plain-sentence output, and failures that exit 1 with
a sentence. noirate-io and the live loop are replaced; nothing touches a device."""

import argparse
import json
from pathlib import Path

import pytest
from fakes import FakeStream
from test_record import blocks

from noirate import commands_live, helper, live, takes


@pytest.fixture(autouse=True)
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(live, "PID_FILE", tmp_path / "live.pid")
    monkeypatch.setattr(takes, "SESSIONS", tmp_path / "sessions")
    monkeypatch.setattr(takes, "CORPUS", tmp_path / "corpus")
    return tmp_path


def run(*argv: str) -> int:
    top = argparse.ArgumentParser(prog="noirate")
    commands_live.register(top.add_subparsers())
    args = top.parse_args(list(argv))
    return args.run(args)


DEVICES = {
    "microphone": {"name": "MacBook Pro Microphone", "uid": "Mic"},
    "speakers": {"name": "MacBook Pro Speakers", "uid": "Spk"},
    "play_to": [{"name": "BlackHole 2ch", "uid": "BH2", "channels": 2, "virtual": True}],
}


def test_devices_lists_what_noirate_io_found(monkeypatch, capsys) -> None:
    monkeypatch.setattr(helper, "devices", lambda: DEVICES)
    assert run("devices") == 0
    out = capsys.readouterr().out
    assert "Microphone: MacBook Pro Microphone (Mic)." in out
    assert "BlackHole 2ch (BH2), virtual, 2 channels." in out
    assert "brew install" not in out


def test_devices_says_how_to_get_blackhole(monkeypatch, capsys) -> None:
    monkeypatch.setattr(helper, "devices", lambda: {**DEVICES, "play_to": []})
    assert run("devices") == 0
    assert "brew install --cask blackhole-2ch" in capsys.readouterr().out


def test_noirate_io_failure_is_one_sentence_and_exit_1(monkeypatch, capsys) -> None:
    def broken():
        raise helper.NoirateIOError("noirate-io could not list the devices: it broke.")

    monkeypatch.setattr(helper, "devices", broken)
    assert run("devices") == 1
    assert capsys.readouterr().err.strip() == "noirate-io could not list the devices: it broke."


def test_record_saves_a_take(monkeypatch, capsys, elsewhere: Path) -> None:
    monkeypatch.setattr(helper, "open_stream", lambda play_to=None: FakeStream(blocks(1, 0.1, 0.3)))
    code = run("record", "--kind", "echo", "--seconds", "1", "--name", "song", "--note", "loud")
    assert code == 0
    saved = takes.corpus()
    assert len(saved) == 1 and saved[0].note == "loud"
    assert f"Saved the take in {saved[0].folder}." in capsys.readouterr().out


def test_record_mixed_without_quiet_until_fails_before_recording(monkeypatch, capsys) -> None:
    def never(*args, **kwargs):
        raise AssertionError("should not record")

    monkeypatch.setattr(helper, "open_stream", never)
    assert run("record", "--kind", "mixed", "--seconds", "5", "--name", "x") == 1
    assert "--quiet-until" in capsys.readouterr().err


def test_record_refusal_exits_1(monkeypatch, capsys, elsewhere: Path) -> None:
    monkeypatch.setattr(helper, "open_stream", lambda play_to=None: FakeStream(blocks(1, 0.1, 0.3)))
    assert run("record", "--kind", "voice", "--seconds", "1", "--name", "talk") == 1
    assert "speakers were playing" in capsys.readouterr().err
    assert takes.corpus() == []


def test_record_rejects_bad_seconds() -> None:
    with pytest.raises(SystemExit):
        run("record", "--kind", "echo", "--seconds", "0", "--name", "x")


def test_live_passes_its_options_on(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(live, "run", lambda config, **kwargs: calls.append((config, kwargs)))
    assert run("live", "--dry-run", "--record") == 0
    assert calls[0][1] == {"play_to": None, "record": True, "dry_run": True}


def test_live_with_a_device_and_a_dry_run_exits_1(capsys) -> None:
    assert run("live", "--play-to", "BH2", "--dry-run") == 1
    assert "not both" in capsys.readouterr().err


def test_live_with_a_missing_config_exits_1(capsys, tmp_path: Path) -> None:
    assert run("live", "--dry-run", "--config", str(tmp_path / "nope.json")) == 1
    assert "No config file" in capsys.readouterr().err


def test_live_when_another_copy_runs_exits_3(capsys) -> None:
    with live.pid_file():
        assert run("live", "--dry-run") == commands_live.ALREADY_RUNNING_EXIT == 3
    assert "noirate live is already running" in capsys.readouterr().err


def test_live_without_blackhole_exits_4(monkeypatch, capsys) -> None:
    """Its own code, so Noirate.app can say BlackHole is missing and offer to get it."""
    monkeypatch.setattr(helper, "devices", lambda: {**DEVICES, "play_to": []})
    assert run("live") == commands_live.BLACKHOLE_MISSING_EXIT == 4
    err = capsys.readouterr().err
    assert "BlackHole is not installed" in err


def test_live_with_blackhole_does_not_exit_4(monkeypatch) -> None:
    monkeypatch.setattr(helper, "devices", lambda: DEVICES)
    played_to = []
    monkeypatch.setattr(live, "run", lambda config, **kwargs: played_to.append(kwargs))
    assert run("live") == 0


def test_mark_with_nothing_running_exits_1(capsys, clips_on) -> None:
    assert run("mark", "it crackled") == 1
    assert "not running" in capsys.readouterr().err


def test_mark_note_is_optional(monkeypatch) -> None:
    notes = []
    monkeypatch.setattr(live, "mark", notes.append)
    assert run("mark") == 0
    assert notes == [""]


# ---------------------------------------------------------------------------------- events


def session_with(elsewhere: Path, name: str, lines: list[dict] | None) -> Path:
    folder = elsewhere / "sessions" / name
    folder.mkdir(parents=True)
    if lines is not None:
        text = "".join(json.dumps(line) + "\n" for line in lines)
        (folder / live.EVENTS_FILE).write_text(text)
    return folder


def line(elapsed: float, sign: str, detail: str, started: bool) -> dict:
    return {
        "time": "2026-12-07T18:15:02+00:00",
        "elapsed_s": elapsed,
        "sign": sign,
        "detail": detail,
        "numbers": {},
        "started_clip": started,
    }


def test_events_with_no_sessions(capsys) -> None:
    assert run("events") == 0
    assert "no live sessions yet" in capsys.readouterr().out


def test_events_when_nothing_was_caught(elsewhere: Path, capsys) -> None:
    session_with(elsewhere, "2026-12-07_170000_live", [line(5, "slow", "Old.", True)])
    session_with(elsewhere, "2026-12-07_180000_live", [])
    assert run("events") == 0
    assert "Nothing was caught in session 2026-12-07_180000_live" in capsys.readouterr().out


def test_events_of_a_session_from_before_watching(elsewhere: Path, capsys) -> None:
    session_with(elsewhere, "2026-12-07_175703_live", None)
    assert run("events") == 0
    assert "before the live tool watched for problems" in capsys.readouterr().out


def test_events_lists_newest_first_with_their_clips(elsewhere: Path, capsys) -> None:
    folder = session_with(
        elsewhere,
        "2026-12-07_180000_live",
        [
            line(65.0, "slow", "A block took 6.75 ms to process.", True),
            line(70.0, "too_loud", "The output jumped.", False),
            line(200.0, "broken_stream", "Sound was lost.", True),
        ],
    )
    clip = elsewhere / "corpus" / "2026-12-07_180125_problem-auto-slow"
    takes.Take(
        clip,
        "problem",
        "2026-12-07T18:01:25+00:00",
        source="auto",
        session=folder.name,
        events=[
            line(65.0, "slow", "A block took 6.75 ms to process.", True) | {"at_s": 20.0},
            line(70.0, "too_loud", "The output jumped.", False) | {"at_s": 25.0},
        ],
    ).save()
    assert run("events", "--session", str(folder)) == 0
    out = capsys.readouterr().out.splitlines()
    assert (
        out[0] == "Caught 3 possible problems in session 2026-12-07_180000_live, most recent first:"
    )
    assert out[1].startswith("  18:15:02, 3 min 20 s in: Sound was lost.")
    assert "not in the corpus" in out[1]
    assert out[2] == f"  18:15:02, 1 min 10 s in: The output jumped. Clip: {clip}"
    assert out[3] == f"  18:15:02, 1 min 5 s in: A block took 6.75 ms to process. Clip: {clip}"
    assert "replay" in out[4]


def test_events_of_a_missing_session_exits_1(elsewhere: Path, capsys) -> None:
    assert run("events", "--session", str(elsewhere / "nope")) == 1
    assert "There is no session folder" in capsys.readouterr().err
