"""The device commands: arguments, plain-sentence output, and failures that exit 1 with
a sentence. noirate-io and the live loop are replaced; nothing touches a device."""

import argparse
import json
import os
import signal
from pathlib import Path

import pytest
from fakes import FakeStream
from test_record import blocks

from noirate import commands_live, helper, live, paths, takes
from noirate.config import Config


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
    assert calls[0][1] == {
        "play_to": None,
        "record": True,
        "dry_run": True,
        "profile": "standard",
    }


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


# --------------------------------------------------------------------------------- profile


@pytest.fixture
def no_config_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(paths.CONFIG_VARIABLE, raising=False)


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> list:
    """What would have been sent with os.kill. Nothing is sent to any process."""
    sent: list = []
    monkeypatch.setattr(os, "kill", lambda pid, number: sent.append((pid, number)))
    return sent


def live_calls(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(live, "run", lambda config, **kwargs: calls.append((config, kwargs)))
    return calls


def test_live_with_no_settings_file_runs_the_standard_profile(
    monkeypatch, capsys, settings_file: Path, no_config_variable
) -> None:
    calls = live_calls(monkeypatch)
    assert run("live", "--dry-run") == 0
    config, kwargs = calls[0]
    assert config == Config() and config.digest() == "3e7d7efd42"
    assert kwargs["profile"] == "standard"
    err = capsys.readouterr().err
    assert "Profile: Standard (standard), config default.json, digest 3e7d7efd42." in err
    assert not settings_file.exists()


def test_live_runs_the_chosen_profile(
    monkeypatch, capsys, settings_file: Path, no_config_variable
) -> None:
    settings_file.write_text(json.dumps({"profile": "protect-voice-careful"}))
    calls = live_calls(monkeypatch)
    assert run("live", "--dry-run") == 0
    config, kwargs = calls[0]
    assert config == Config(protect_voice="careful")
    assert kwargs["profile"] == "protect-voice-careful"
    assert "Profile: Protect voice (careful) (protect-voice-careful)" in capsys.readouterr().err


def test_live_config_wins_over_the_profile(
    monkeypatch, capsys, settings_file: Path, tmp_path: Path, no_config_variable
) -> None:
    settings_file.write_text(json.dumps({"profile": "protect-voice-eager"}))
    mine = tmp_path / "mine.json"
    mine.write_text(json.dumps({"noise_suppression": True}))
    calls = live_calls(monkeypatch)
    assert run("live", "--dry-run", "--config", str(mine)) == 0
    config, kwargs = calls[0]
    assert config == Config(noise_suppression=True) and kwargs["profile"] is None
    err = capsys.readouterr().err
    assert "Using mine.json" in err and "(protect-voice-eager) is not used" in err


def test_live_config_variable_wins_over_the_profile(
    monkeypatch, settings_file: Path, tmp_path: Path
) -> None:
    settings_file.write_text(json.dumps({"profile": "protect-voice-eager"}))
    mine = tmp_path / "mine.json"
    mine.write_text(json.dumps({"output_gain_db": -3}))
    monkeypatch.setenv(paths.CONFIG_VARIABLE, str(mine))
    calls = live_calls(monkeypatch)
    assert run("live", "--dry-run") == 0
    assert calls[0][0] == Config(output_gain_db=-3) and calls[0][1]["profile"] is None


def test_live_with_an_unknown_profile_exits_1(
    monkeypatch, capsys, settings_file: Path, no_config_variable
) -> None:
    settings_file.write_text(json.dumps({"profile": "loud"}))
    calls = live_calls(monkeypatch)
    assert run("live", "--dry-run") == 1
    assert calls == []
    assert "The profiles are: standard, protect-voice-careful and" in capsys.readouterr().err


def test_profile_lists_them_and_the_current_one(
    capsys, settings_file: Path, no_config_variable
) -> None:
    assert run("profile") == 0
    out = capsys.readouterr().out
    assert out.startswith("The live tool runs the standard profile (Standard).\n")
    assert "  standard (current): Standard. " in out
    assert "  protect-voice-careful: Protect voice (careful). " in out
    assert "  protect-voice-eager: Protect voice (eager). " in out
    assert "noirate profile <name>" in out and "Voice over music" in out
    assert not settings_file.exists()  # listing writes nothing


def test_profile_shows_the_chosen_one(capsys, settings_file: Path, no_config_variable) -> None:
    settings_file.write_text(json.dumps({"profile": "protect-voice-eager"}))
    assert run("profile") == 0
    out = capsys.readouterr().out
    assert "runs the protect-voice-eager profile (Protect voice (eager))." in out
    assert "  protect-voice-eager (current): " in out


def test_profile_says_when_the_config_variable_overrides_it(
    capsys, monkeypatch, settings_file: Path
) -> None:
    monkeypatch.setenv(paths.CONFIG_VARIABLE, "/somewhere/mine.json")
    assert run("profile") == 0
    assert "NOIRATE_CONFIG is set (/somewhere/mine.json)" in capsys.readouterr().out


def test_switching_with_nothing_running(capsys, settings_file: Path, signals: list) -> None:
    assert run("profile", "protect-voice-careful") == 0
    assert json.loads(settings_file.read_text()) == {"profile": "protect-voice-careful"}
    out = capsys.readouterr().out
    assert "Switched to the protect-voice-careful profile (Protect voice (careful))" in out
    assert "not running. It uses this profile the next time it starts." in out
    assert signals == []


def test_switching_keeps_save_clips(settings_file: Path, clips_on, signals: list) -> None:
    assert run("profile", "protect-voice-eager") == 0
    assert json.loads(settings_file.read_text()) == {
        "save_clips": True,
        "profile": "protect-voice-eager",
    }


def test_switching_asks_a_running_tool_to_stop(capsys, settings_file: Path, signals: list) -> None:
    """This test holds the pid file, standing in for a running live tool; os.kill is a
    fake, so no signal is sent to anything."""
    with live.pid_file():
        assert run("profile", "protect-voice-careful") == 0
    assert signals == [(os.getpid(), signal.SIGTERM)]
    out = capsys.readouterr().out
    assert commands_live.RESTARTED in out
    assert "within a couple of seconds" in out and "start it again there" in out


def test_switching_with_leave_running_sends_nothing(
    capsys, settings_file: Path, signals: list
) -> None:
    """What the menu bar app runs: it restarts the tool itself."""
    with live.pid_file():
        assert run("profile", "protect-voice-eager", "--leave-running") == 0
    assert signals == []
    assert json.loads(settings_file.read_text()) == {"profile": "protect-voice-eager"}
    assert "keeps its old profile until it starts again" in capsys.readouterr().out


def test_switching_to_the_current_one_changes_nothing(
    capsys, settings_file: Path, signals: list
) -> None:
    with live.pid_file():
        assert run("profile", "standard") == 0
    assert signals == [] and not settings_file.exists()
    assert "already the one in use" in capsys.readouterr().out


def test_switching_to_an_unknown_profile_exits_1(
    capsys, settings_file: Path, signals: list
) -> None:
    with live.pid_file():
        assert run("profile", "loud") == 1
    assert signals == [] and not settings_file.exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "There is no profile called 'loud'. The profiles are: standard, "
        "protect-voice-careful and protect-voice-eager.\n"
    )


def test_switching_with_a_broken_settings_file_exits_1(
    capsys, settings_file: Path, signals: list
) -> None:
    settings_file.write_text("{")
    assert run("profile", "protect-voice-careful") == 1
    assert settings_file.read_text() == "{" and signals == []
    assert "is not valid JSON" in capsys.readouterr().err
