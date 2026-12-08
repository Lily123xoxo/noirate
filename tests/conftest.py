"""Shared fixtures: a made-up corpus in a temporary folder, guards that keep every test
away from the real results/history.jsonl, data/settings.json and the data folder `live`
cleans up, and `clips_on` for the tests that need saving sound turned on."""

import json
from pathlib import Path

import pytest
from made_up_takes import echo_take, mixed_take, voice_take

from noirate import settings, storage, sweep, takes


@pytest.fixture(autouse=True)
def history_elsewhere(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Every test writes history to a temporary file, never to the real one."""
    path = tmp_path_factory.mktemp("results") / "history.jsonl"
    monkeypatch.setattr(sweep, "HISTORY", path)
    return path


@pytest.fixture(autouse=True)
def settings_file(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Every test reads settings from a temporary path, not the real data/settings.json
    (which may turn saving sound on). It does not exist, so saving sound is off, as on
    a fresh install."""
    path = tmp_path_factory.mktemp("settings") / "settings.json"
    monkeypatch.setattr(settings, "PATH", path)
    return path


@pytest.fixture(autouse=True)
def clean_up_elsewhere(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """`live` cleans up an empty temporary folder in every test, never the real data folder."""
    path = tmp_path_factory.mktemp("data")
    monkeypatch.setattr(storage, "DATA", path)
    return path


@pytest.fixture
def clips_on(settings_file: Path) -> Path:
    """Turns saving sound on the way a person does: with the settings file."""
    settings_file.write_text(json.dumps({"save_clips": True}))
    return settings_file


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty corpus folder that `takes.corpus()` reads instead of data/corpus."""
    folder = tmp_path / "corpus"
    folder.mkdir()
    monkeypatch.setattr(takes, "CORPUS", folder)
    return folder


@pytest.fixture
def full_corpus(corpus: Path) -> Path:
    """One echo, one voice and one mixed take."""
    echo_take(corpus / "echo")
    voice_take(corpus / "voice")
    mixed_take(corpus / "mixed")
    return corpus
