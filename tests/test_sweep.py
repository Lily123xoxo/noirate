"""Sweep: the history it keeps, the table, and the files written for listening."""

import json
from pathlib import Path

import pytest
from made_up_takes import mixed_take

from noirate import sweep, takes
from noirate.config import Config
from noirate.score import Score

REAL_HISTORY = Path(sweep.__file__).resolve().parents[2] / "results" / "history.jsonl"


def write_config(folder: Path, name: str, **settings) -> Path:
    path = folder / f"{name}.json"
    path.write_text(json.dumps(Config(**settings).to_dict()))
    return path


def test_history_is_never_the_real_file(history_elsewhere: Path) -> None:
    assert sweep.HISTORY == history_elsewhere != REAL_HISTORY


def test_sweep_records_one_line_per_config(full_corpus: Path, tmp_path: Path) -> None:
    paths = [write_config(tmp_path, "plain"), write_config(tmp_path, "ns", noise_suppression=True)]
    results = sweep.sweep(paths)
    assert list(results) == [str(p) for p in paths]
    assert all(len(scores) == 4 for scores in results.values())

    lines = [json.loads(line) for line in sweep.HISTORY.read_text().splitlines()]
    assert len(lines) == 2
    first = lines[0]
    assert list(first) == ["when", "code_version", "config_file", "digest", "config", "scores"]
    assert "T" in first["when"] and first["when"][-6] in "+-"  # ISO date-time with offset
    assert first["config_file"] == "plain.json"
    assert first["digest"] == Config().digest()
    assert Config.from_dict(first["config"]) == Config()
    assert lines[1]["config"]["noise_suppression"] is True
    assert [s["case"] for s in first["scores"]] == [s.case for s in results[str(paths[0])]]
    assert set(first["scores"][0]) == {
        "case",
        "stream_alone_quieter",
        "stream_under_voice_quieter",
        "voice_quieter",
        "cap_triggers",
        "peak_dbfs",
    }


def test_sweep_without_record_writes_nothing(corpus: Path, tmp_path: Path) -> None:
    mixed_take(corpus / "m")
    sweep.sweep([write_config(tmp_path, "plain")], record=False)
    assert not sweep.HISTORY.exists()


def test_sweep_reads_every_config_before_scoring(corpus: Path, tmp_path: Path) -> None:
    mixed_take(corpus / "m")
    bad = tmp_path / "bad.json"
    bad.write_text('{"echo_cancelation": true}')
    with pytest.raises(ValueError, match="echo_cancelation"):
        sweep.sweep([write_config(tmp_path, "plain"), bad])
    assert not sweep.HISTORY.exists()


def test_sweep_on_an_empty_corpus_is_an_error(corpus: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="nothing to score"):
        sweep.sweep([write_config(tmp_path, "plain")])
    assert not sweep.HISTORY.exists()


def made_up_score(case: str, alone=None, under=None, voice=None, caps=0, peak=-20.0) -> Score:
    return Score(case, alone, under, voice, caps, peak)


def test_table_averages_and_worst_cases() -> None:
    results = {
        "configs/default.json": [
            made_up_score("a", alone=20.0, under=10.0, voice=2.0, caps=1, peak=-12.0),
            made_up_score("b", alone=16.0, under=14.0, voice=4.0, caps=0, peak=-9.0),
            made_up_score("c", alone=18.0, caps=2, peak=-30.0),
        ],
        "configs/noise-suppression.json": [made_up_score("c", alone=27.8)],
    }
    text = sweep.table(results)
    lines = text.splitlines()
    assert lines[0].split()[:2] == ["config", "cases"]
    default = lines[1].split()
    assert default[:2] == ["default", "3"]
    assert "18.0 (16.0)" in lines[1]  # stream alone: average, then the lowest
    assert "12.0 (10.0)" in lines[1]  # stream under voice: average, then the lowest
    assert "3.0 (4.0)" in lines[1]  # voice lost: average, then the highest
    assert "3 (2)" in lines[1]  # cap: total, then the most in one case
    assert "-9.0 dBFS" in lines[1]
    other = lines[2]
    assert other.startswith("noise-suppression") and "27.8 (27.8)" in other
    assert other.split()[4:6] == ["-", "-"]  # not measured by any case
    assert "worst" in text and "average" in text
    assert all(len(line) <= 100 for line in lines)


def test_listen_writes_one_file_per_config(tmp_path: Path) -> None:
    take = mixed_take(tmp_path / "take")
    before = (take.folder / takes.TAKE_FILE).read_text()
    paths = [write_config(tmp_path, "default"), write_config(tmp_path, "mono", reference="mono")]
    written = sweep.listen(take.folder, paths)
    assert [p.name for p in written] == [
        f"listen-default-{Config().digest()}.wav",
        f"listen-mono-{Config(reference='mono').digest()}.wav",
    ]
    assert all(p.parent == take.folder and p.exists() for p in written)
    assert (take.folder / takes.TAKE_FILE).read_text() == before
    assert not (take.folder / takes.CLEANED_FILE).exists()
