"""The cap on problem takes: oldest automatic clips go first, then marked ones, and
takes of other kinds are never deleted. Everything in a temporary folder."""

from pathlib import Path

from noirate import storage
from noirate.takes import Take


def take(corpus: Path, name: str, kind: str, minute: int, size: int, source=None) -> Path:
    folder = corpus / name
    folder.mkdir(parents=True)
    (folder / "mic.wav").write_bytes(b"\0" * size)
    Take(folder, kind, f"2026-12-07T18:{minute:02d}:00+00:00", source=source).save()
    return folder


def test_under_the_cap_nothing_is_deleted(tmp_path: Path) -> None:
    take(tmp_path, "a", "problem", 1, 1000, "auto")
    assert storage.enforce_cap(tmp_path, cap_bytes=10_000) == []
    assert (tmp_path / "a").exists()


def test_oldest_automatic_clips_go_first_then_marked_never_other_kinds(tmp_path: Path) -> None:
    echo = take(tmp_path, "echo", "echo", 0, 50_000)
    session = take(tmp_path, "session", "session", 0, 50_000)
    marked_old = take(tmp_path, "marked-old", "problem", 1, 1000, "marked")
    before_clips = take(tmp_path, "before-clips", "problem", 2, 1000)  # no source: marked
    auto_old = take(tmp_path, "auto-old", "problem", 3, 1000, "auto")
    auto_new = take(tmp_path, "auto-new", "problem", 9, 1000, "auto")
    marked_new = take(tmp_path, "marked-new", "problem", 8, 1000, "marked")

    # Five problem takes of about 1.2 kB each; room for three.
    deleted = storage.enforce_cap(tmp_path, cap_bytes=3 * 1300)
    assert deleted == [auto_old, auto_new]
    deleted = storage.enforce_cap(tmp_path, cap_bytes=1300)
    assert deleted == [marked_old, before_clips]
    assert marked_new.exists() and echo.exists() and session.exists()

    # Even a cap of nothing leaves other kinds alone.
    assert storage.enforce_cap(tmp_path, cap_bytes=0) == [marked_new]
    assert echo.exists() and session.exists()


def test_unreadable_takes_are_left_alone(tmp_path: Path) -> None:
    odd = tmp_path / "odd"
    odd.mkdir()
    (odd / "take.json").write_text("{not json")
    (odd / "mic.wav").write_bytes(b"\0" * 5000)
    assert storage.enforce_cap(tmp_path, cap_bytes=0) == []
    assert odd.exists()
