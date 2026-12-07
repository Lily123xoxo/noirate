"""The offline commands, run through `cli.main` the way the `noirate` script runs them."""

import json
from pathlib import Path

import pytest
from made_up_takes import mixed_take

from noirate import cli, sweep, takes
from noirate.config import Config


def run(capsys: pytest.CaptureFixture, *argv: str) -> tuple[int, str, str]:
    """Exit code, standard output and standard error of one command."""
    try:
        cli.main(list(argv))
        code = 0
    except SystemExit as exit:
        code = exit.code
    out, err = capsys.readouterr()
    return code, out, err


def write_config(folder: Path, name: str, **settings) -> Path:
    path = folder / f"{name}.json"
    path.write_text(json.dumps(Config(**settings).to_dict()))
    return path


def test_help_lists_the_offline_commands() -> None:
    text = cli.parser().format_help()
    for command in ("replay", "score", "sweep", "listen"):
        assert command in text


def test_no_command_shows_help_and_fails(capsys: pytest.CaptureFixture) -> None:
    code, _, err = run(capsys)
    assert code == 2 and "Give a command" in err


def test_score_prints_each_case(full_corpus: Path, capsys: pytest.CaptureFixture) -> None:
    code, out, _ = run(capsys, "score")
    assert code == 0
    assert "on 4 cases" in out
    assert "echo + voice, voice +12 dB: stream alone" in out
    assert "mixed: stream alone" in out and "dB quieter" in out
    assert not sweep.HISTORY.exists()


def test_score_on_an_empty_corpus_says_what_to_do(
    corpus: Path, capsys: pytest.CaptureFixture
) -> None:
    code, _, err = run(capsys, "score")
    assert code == 1
    assert "nothing to score" in err and "Record some first." in err


def test_score_with_a_missing_config(corpus: Path, capsys: pytest.CaptureFixture) -> None:
    code, _, err = run(capsys, "score", "--config", str(corpus / "nope.json"))
    assert code == 1 and "No config file" in err and "Check the path" in err


def test_sweep_prints_the_table_and_records(
    corpus: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    mixed_take(corpus / "m")
    paths = [str(write_config(tmp_path, "plain")), str(write_config(tmp_path, "mono"))]
    code, out, _ = run(capsys, "sweep", *paths, "--no-record")
    assert code == 0 and "stream alone" in out and "Nothing was added" in out
    assert not sweep.HISTORY.exists()

    code, out, _ = run(capsys, "sweep", *paths)
    assert code == 0 and "Added 2 line(s)" in out
    assert len(sweep.HISTORY.read_text().splitlines()) == 2


def test_sweep_with_a_bad_config(corpus: Path, tmp_path: Path, capsys) -> None:
    mixed_take(corpus / "m")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    code, out, err = run(capsys, "sweep", str(bad))
    assert code == 1 and "not valid JSON" in err and out == ""


def test_replay_writes_cleaned(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    take = mixed_take(tmp_path / "t")
    code, out, _ = run(capsys, "replay", str(take.folder))
    assert code == 0 and "Wrote" in out
    assert (take.folder / takes.CLEANED_FILE).exists()


def test_replay_of_a_folder_that_is_not_a_take(tmp_path: Path, capsys) -> None:
    code, _, err = run(capsys, "replay", str(tmp_path))
    assert code == 1 and "not a take" in err and "data/corpus/<name>" in err


def test_listen_writes_files(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    take = mixed_take(tmp_path / "t")
    config = write_config(tmp_path, "default")
    code, out, _ = run(capsys, "listen", str(take.folder), str(config))
    assert code == 0 and "Nothing was played" in out
    assert (take.folder / f"listen-default-{Config().digest()}.wav").exists()
