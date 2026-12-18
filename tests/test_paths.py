"""Where the tool keeps and finds things: the repository by default, and the environment
variables the standalone app sets (NOIRATE_DATA, NOIRATE_IO, NOIRATE_CONFIG)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from noirate import helper, paths, record
from noirate.config import DEFAULT_PATH, Config

REPO = Path(__file__).resolve().parents[1]


def test_defaults_are_the_repository() -> None:
    assert paths.REPO == REPO
    assert paths.data_folder({}) == REPO / "data"
    assert paths.default_config({}) == paths.PACKAGED_CONFIG
    assert paths.noirate_io({}) is None


def test_empty_variables_mean_the_defaults() -> None:
    empty = {paths.DATA_VARIABLE: "", paths.CONFIG_VARIABLE: "", paths.IO_VARIABLE: ""}
    assert paths.data_folder(empty) == REPO / "data"
    assert paths.default_config(empty) == paths.PACKAGED_CONFIG
    assert paths.noirate_io(empty) is None


def test_variables_move_each_place(tmp_path: Path) -> None:
    environ = {
        paths.DATA_VARIABLE: str(tmp_path / "data"),
        paths.CONFIG_VARIABLE: str(tmp_path / "my.json"),
        paths.IO_VARIABLE: str(tmp_path / "noirate-io"),
    }
    assert paths.data_folder(environ) == tmp_path / "data"
    assert paths.default_config(environ) == tmp_path / "my.json"
    assert paths.noirate_io(environ) == tmp_path / "noirate-io"


def test_leave_out_is_a_list_of_bundle_identifier_prefixes() -> None:
    assert paths.leave_out({paths.LEAVE_OUT_VARIABLE: "com.example.Call"}) == ["com.example.Call"]
    assert paths.leave_out({paths.LEAVE_OUT_VARIABLE: " a.b , c.d,"}) == ["a.b", "c.d"]


def test_discord_is_left_out_unless_the_variable_says_otherwise() -> None:
    assert paths.leave_out({}) == ["com.hnc.Discord"]
    assert paths.leave_out({paths.LEAVE_OUT_VARIABLE: ""}) == ["com.hnc.Discord"]
    assert paths.leave_out({paths.LEAVE_OUT_VARIABLE: " , "}) == ["com.hnc.Discord"]
    assert paths.leave_out({paths.LEAVE_OUT_VARIABLE: "nothing"}) == []


def test_a_home_folder_tilde_is_expanded() -> None:
    found = paths.data_folder({paths.DATA_VARIABLE: "~/Noirate data"})
    assert found == Path.home() / "Noirate data"


def test_the_packaged_default_config_is_the_one_in_configs() -> None:
    """configs/default.json is a link to the copy inside the package, so the two cannot
    drift apart, and the default the tool loads is that file."""
    in_configs = REPO / "configs" / "default.json"
    assert in_configs.resolve() == paths.PACKAGED_CONFIG.resolve()
    assert DEFAULT_PATH == paths.PACKAGED_CONFIG
    assert Config.load(DEFAULT_PATH) == Config.load(in_configs)


def _ask(code: str, **environment: str) -> dict:
    """Runs `code` in a fresh Python with only `environment` added, and returns the JSON
    it prints. The paths are read once at import, so a fresh process is the real test."""
    environ = {k: v for k, v in os.environ.items() if not k.startswith("NOIRATE_")}
    environ.update(environment)
    result = subprocess.run(
        [sys.executable, "-c", code], env=environ, capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


WHERE = """
import json
from noirate import config, live, settings, takes
print(json.dumps({
    "settings": str(settings.PATH), "pid": str(live.PID_FILE), "marks": str(live._mark_dir()),
    "corpus": str(takes.CORPUS), "sessions": str(takes.SESSIONS),
    "config": str(config.DEFAULT_PATH),
}))
"""


def test_noirate_data_moves_everything_under_data(tmp_path: Path) -> None:
    where = _ask(WHERE, NOIRATE_DATA=str(tmp_path), NOIRATE_CONFIG=str(tmp_path / "c.json"))
    assert where == {
        "settings": str(tmp_path / "settings.json"),
        "pid": str(tmp_path / "live.pid"),
        "marks": str(tmp_path / "live-marks"),
        "corpus": str(tmp_path / "corpus"),
        "sessions": str(tmp_path / "sessions"),
        "config": str(tmp_path / "c.json"),
    }


def test_without_the_variables_it_is_data_in_the_repository() -> None:
    where = _ask(WHERE)
    data = REPO / "data"
    assert where["settings"] == str(data / "settings.json")
    assert where["pid"] == str(data / "live.pid")
    assert where["corpus"] == str(data / "corpus")
    assert where["sessions"] == str(data / "sessions")
    assert where["config"] == str(paths.PACKAGED_CONFIG)


def test_python_m_noirate_is_the_command(tmp_path: Path) -> None:
    environ = {**os.environ, "NOIRATE_DATA": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-m", "noirate", "--help"],
        env=environ,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.startswith("usage: noirate ")
    assert "live" in result.stdout


def test_noirate_io_is_used_as_it_is_and_never_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "noirate-io"
    program.write_text("binary")
    monkeypatch.setenv(paths.IO_VARIABLE, str(program))

    def no_build(*args, **kwargs):
        raise AssertionError("nothing may be built when NOIRATE_IO is set")

    monkeypatch.setattr(subprocess, "run", no_build)
    # A package whose sources are newer than any build would normally be rebuilt.
    package = tmp_path / "audio-io"
    (package / "Sources" / "noirate-io").mkdir(parents=True)
    (package / "Sources" / "noirate-io" / "main.swift").write_text("// newer")
    assert helper.binary(package) == program


def test_a_missing_noirate_io_is_a_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(paths.IO_VARIABLE, str(tmp_path / "nowhere"))
    with pytest.raises(helper.NoirateIOError, match="NOIRATE_IO names .*nowhere, which is not"):
        helper.binary()


def test_code_version_does_not_run_git_outside_a_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the standalone app there is no .git, and on a Mac without Apple's developer
    tools running git would open their installer."""
    monkeypatch.setattr(record, "REPO", tmp_path)

    def no_git(*args, **kwargs):
        raise AssertionError("git must not run outside a clone")

    monkeypatch.setattr(subprocess, "run", no_git)
    assert record.code_version() is None
