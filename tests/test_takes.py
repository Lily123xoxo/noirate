"""Takes: take.json round trip, folders, the corpus listing, and replay."""

import json
import re
from pathlib import Path

import numpy as np
import pytest
from signals import stream, through_room

from noirate import record, takes
from noirate.audio import BLOCK, RATE, read_wav, write_wav
from noirate.config import Config
from noirate.takes import Label, Take


def make_take(
    folder: Path, kind: str = "mixed", created: str = "2026-12-07T17:06:30+00:00"
) -> Take:
    """A take with one second of made-up sound, plus a few odd frames at the end."""
    rng = np.random.default_rng(0)
    reference = stream(1.01, rng)
    folder.mkdir(parents=True, exist_ok=True)
    write_wav(folder / "mic.wav", through_room(reference, rng))
    write_wav(folder / "reference.wav", reference)
    take = Take(
        folder=folder,
        kind=kind,
        created=created,
        note="made up",
        labels=[Label(0, 1, "speakers_only")],
    )
    take.save()
    return take


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    take = Take(
        folder=tmp_path / "t",
        kind="mixed",
        created="2026-12-07T17:06:30+00:00",
        note="a note",
        labels=[Label(0.0, 10.0, "speakers_only"), Label(12.0, 28.0, "voice_over_speakers")],
        config=Config().to_dict(),
        code_version="abc1234",
    )
    take.save()
    assert takes.load(take.folder) == take
    data = json.loads((take.folder / "take.json").read_text())
    assert list(data) == ["kind", "created", "note", "labels", "config", "code_version"]
    assert data["labels"][1] == {"start": 12.0, "end": 28.0, "what": "voice_over_speakers"}


def test_load_rejects_unknown_keys_and_missing_files(tmp_path: Path) -> None:
    take = make_take(tmp_path / "t")
    data = json.loads((take.folder / "take.json").read_text())
    data["mood"] = "fine"
    (take.folder / "take.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="mood"):
        takes.load(take.folder)
    with pytest.raises(FileNotFoundError, match="not a take"):
        takes.load(tmp_path / "nothing")


def test_bad_values_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="kind"):
        Take(folder=tmp_path, kind="music", created="2026-12-07T17:06:30+00:00")
    with pytest.raises(ValueError, match="offset"):
        Take(folder=tmp_path, kind="echo", created="2026-12-07T17:06:30")
    with pytest.raises(ValueError):
        Label(5, 2, "silence")
    with pytest.raises(ValueError):
        Label(0, 2, "music")


def test_mic_and_reference_shapes(tmp_path: Path) -> None:
    take = make_take(tmp_path / "t")
    assert take.mic().ndim == 1
    assert take.reference().shape == (len(take.mic()), 2)


def test_new_folder_names_and_collisions(tmp_path: Path) -> None:
    first = takes.new_folder(tmp_path, "First Take!")
    assert first.is_dir() and not any(first.iterdir())
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}_first-take", first.name)
    second = takes.new_folder(tmp_path, "First Take!")
    assert second != first and second.is_dir()
    assert takes.new_folder(tmp_path, "???").name.endswith("_take")


def test_corpus_is_oldest_first_and_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(takes, "CORPUS", tmp_path)
    make_take(tmp_path / "b", kind="echo", created="2026-12-07T10:00:00+00:00")
    make_take(tmp_path / "a", kind="mixed", created="2026-12-07T12:00:00+00:00")
    # Later in absolute time than "b" despite the earlier clock reading: offsets count.
    make_take(tmp_path / "c", kind="echo", created="2026-12-07T09:30:00-01:00")
    (tmp_path / "half-written").mkdir()
    assert [t.folder.name for t in takes.corpus()] == ["b", "c", "a"]
    assert [t.folder.name for t in takes.corpus("echo")] == ["b", "c"]


def test_replay_writes_cleaned_and_records_config(tmp_path: Path) -> None:
    take = make_take(tmp_path / "t")
    path = record.replay(take)
    assert path == take.folder / "cleaned.wav"
    cleaned = read_wav(path)
    assert cleaned.shape == (len(take.mic()) // BLOCK * BLOCK, 1)
    saved = takes.load(take.folder)
    assert saved.config == Config.load().to_dict()
    assert saved.code_version is None or saved.code_version


def test_replay_with_other_config_and_out(tmp_path: Path) -> None:
    take = make_take(tmp_path / "t")
    config_path = tmp_path / "mono.json"
    config_path.write_text(json.dumps(Config(reference="mono").to_dict()))
    out = record.replay(take, config_path=config_path, out=tmp_path / "x.wav")
    assert out == tmp_path / "x.wav" and out.exists()
    assert not (take.folder / "cleaned.wav").exists()
    assert takes.load(take.folder).config is None


def test_replay_keeps_what_went_out_live(tmp_path: Path) -> None:
    take = make_take(tmp_path / "t", kind="problem")
    write_wav(take.folder / "cleaned.wav", np.zeros(RATE, dtype=np.float32))
    before = (take.folder / "cleaned.wav").read_bytes()
    out = record.replay(take)
    assert out.name == f"replay-{Config.load().digest()}.wav"
    assert (take.folder / "cleaned.wav").read_bytes() == before
    assert takes.load(take.folder).config is None


def test_problem_take_keys_round_trip(tmp_path: Path) -> None:
    events = [{"sign": "slow", "elapsed_s": 25.0, "at_s": 20.0, "started_clip": True}]
    take = Take(
        folder=tmp_path / "clip",
        kind="problem",
        created="2026-12-07T18:15:02+00:00",
        note="Saved automatically.",
        source="auto",
        session="2026-12-07_180000_live",
        events=events,
    )
    take.save()
    assert takes.load(take.folder) == take
    data = json.loads((take.folder / "take.json").read_text())
    assert list(data)[-3:] == ["source", "session", "events"]


def test_live_take_keys_round_trip(tmp_path: Path) -> None:
    """The live tool records the config's digest and the profile it came from, right
    after the config; takes without them look as they always did (see the round trip
    above)."""
    take = Take(
        folder=tmp_path / "session",
        kind="session",
        created="2026-12-07T22:30:00+00:00",
        config=Config(protect_voice="careful").to_dict(),
        config_digest=Config(protect_voice="careful").digest(),
        profile="protect-voice-careful",
    )
    take.save()
    assert takes.load(take.folder) == take
    data = json.loads((take.folder / "take.json").read_text())
    assert list(data)[4:8] == ["config", "config_digest", "profile", "code_version"]


def test_an_older_problem_take_still_loads(tmp_path: Path) -> None:
    folder = tmp_path / "old"
    folder.mkdir()
    old = {"kind": "problem", "created": "2026-12-07T17:06:30+00:00", "note": "x"}
    (folder / "take.json").write_text(json.dumps(old))
    take = takes.load(folder)
    assert take.source is None and take.session is None and take.events == []


def test_an_unknown_source_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown source 'guessed'"):
        Take(tmp_path, "problem", "2026-12-07T17:06:30+00:00", source="guessed")
