"""Cleaning up the data folder: the cap on problem takes (oldest automatic clips first,
then marked ones, other kinds never), the cap on session folders (never the running one),
stale compiled Python files and old mark notes. Only what is positively Noirate's is
deleted: files a person put there, links and anything else stay. Everything is made up in a
temporary folder."""

import os
import sys
import time
from pathlib import Path

import pytest

from noirate import storage, takes
from noirate.storage import Removed
from noirate.takes import Take

# ------------------------------------------------------------------------------ problem takes


def take(
    corpus: Path,
    minute: int,
    size: int,
    source: str | None = None,
    kind: str = "problem",
    name: str = "problem-auto-broken-stream",
) -> Path:
    """A take as Noirate saves it, `size` bytes of sound, named for 18:`minute` that day."""
    folder = corpus / f"2026-12-07_18{minute:02d}00_{name}"
    folder.mkdir(parents=True)
    (folder / takes.MIC_FILE).write_bytes(b"\0" * size)
    Take(folder, kind, f"2026-12-07T18:{minute:02d}:00+00:00", source=source).save()
    return folder


def test_under_the_cap_nothing_is_deleted(tmp_path: Path) -> None:
    folder = take(tmp_path, 1, 1000, "auto")
    assert storage.enforce_cap(tmp_path, cap_bytes=10_000) == []
    assert folder.exists()


def test_oldest_automatic_clips_go_first_then_marked_never_other_kinds(tmp_path: Path) -> None:
    echo = take(tmp_path, 0, 50_000, kind="echo", name="first-take")
    session = take(tmp_path, 0, 50_000, kind="session", name="problem-looking-session")
    marked_old = take(tmp_path, 1, 1000, "marked", name="problem-marked-from-the-menu")
    before_clips = take(tmp_path, 2, 1000, name="problem")  # no source: marked
    auto_old = take(tmp_path, 3, 1000, "auto")
    auto_new = take(tmp_path, 9, 1000, "auto", name="problem-auto-voice-cut")
    marked_new = take(tmp_path, 8, 1000, "marked", name="problem-music-leaked")

    # Five problem takes of about 1.2 kB each; room for three.
    assert storage.enforce_cap(tmp_path, cap_bytes=3 * 1300) == [
        Removed(auto_old),
        Removed(auto_new),
    ]
    assert storage.enforce_cap(tmp_path, cap_bytes=1300) == [
        Removed(marked_old),
        Removed(before_clips),
    ]
    assert marked_new.exists() and echo.exists() and session.exists()

    # Even a cap of nothing leaves other kinds alone.
    assert storage.enforce_cap(tmp_path, cap_bytes=0) == [Removed(marked_new)]
    assert echo.exists() and session.exists()


def test_unreadable_takes_are_left_alone(tmp_path: Path) -> None:
    odd = tmp_path / "2026-12-07_180000_problem"
    odd.mkdir()
    (odd / takes.TAKE_FILE).write_text("{not json")
    (odd / takes.MIC_FILE).write_bytes(b"\0" * 5000)
    assert storage.enforce_cap(tmp_path, cap_bytes=0) == []
    assert odd.exists()


def test_a_file_put_in_a_problem_take_stays_and_is_not_counted(tmp_path: Path) -> None:
    old = take(tmp_path, 1, 1000, "auto")
    (old / "my notes.txt").write_bytes(b"x" * 100_000)
    new = take(tmp_path, 2, 1000, "auto")
    # Counting the notes would put the two over a cap of 3000 and delete the old one too.
    assert storage.enforce_cap(tmp_path, cap_bytes=3000) == []

    removed = storage.enforce_cap(tmp_path, cap_bytes=1500)
    assert removed == [Removed(old, ("my notes.txt",))]
    assert sorted(path.name for path in old.iterdir()) == ["my notes.txt"], "only Noirate's went"
    assert new.exists()
    assert storage.said(removed[0], "problem take", "problem takes") == (
        f"Deleted the old problem take {old} to keep problem takes under their cap. Left "
        "my notes.txt there because it was not made by Noirate, so the folder stays."
    )
    # Without its take.json the folder is no longer Noirate's, and is never looked at again.
    assert storage.enforce_cap(tmp_path, cap_bytes=0) == [Removed(new)]
    assert old.exists()


def test_a_replay_noirate_wrote_into_a_problem_take_is_counted_and_deleted(
    tmp_path: Path,
) -> None:
    old = take(tmp_path, 1, 1000, "auto")
    (old / "replay-3e7d7efd42.wav").write_bytes(b"\0" * 5000)  # as `noirate replay` names it
    new = take(tmp_path, 2, 1000, "auto")
    # Not counting the replay would leave the two under a cap of 4000 and delete nothing.
    assert storage.enforce_cap(tmp_path, cap_bytes=4000) == [Removed(old)]
    assert not old.exists() and new.exists()


def test_a_file_only_looking_like_a_replay_is_not_noirates(tmp_path: Path) -> None:
    old = take(tmp_path, 1, 1000, "auto")
    (old / "replay-of-the-call.wav").write_bytes(b"\0" * 5000)
    assert storage.enforce_cap(tmp_path, cap_bytes=0) == [Removed(old, ("replay-of-the-call.wav",))]


def test_files_and_folders_of_a_persons_own_in_the_corpus_are_untouched(tmp_path: Path) -> None:
    (tmp_path / "readme.txt").write_text("mine")
    own = tmp_path / "my recordings"
    own.mkdir()
    (own / takes.TAKE_FILE).write_text('{"kind": "problem"}')
    (own / takes.MIC_FILE).write_bytes(b"\0" * 5000)
    no_marker = tmp_path / "2026-12-07_180000_problem-auto-broken-stream"
    no_marker.mkdir()
    (no_marker / takes.MIC_FILE).write_bytes(b"\0" * 5000)

    assert storage.enforce_cap(tmp_path, cap_bytes=0) == []
    assert (tmp_path / "readme.txt").exists()
    assert (own / takes.MIC_FILE).exists() and (no_marker / takes.MIC_FILE).exists()


def test_links_are_never_followed(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    outside = tmp_path / "outside"
    elsewhere = take(outside, 1, 1000, "auto")  # a real take, but not in the corpus
    (corpus / "2026-12-07_180200_problem-auto-broken-stream").parent.mkdir()
    (corpus / "2026-12-07_180200_problem-auto-broken-stream").symlink_to(elsewhere)
    linked = take(corpus, 3, 1000, "auto")
    (linked / takes.MIC_FILE).unlink()
    (linked / takes.MIC_FILE).symlink_to(outside / "big.wav")
    (outside / "big.wav").write_bytes(b"\0" * 100_000)

    assert storage.enforce_cap(corpus, cap_bytes=1000) == [], "the link's target is not counted"
    removed = storage.enforce_cap(corpus, cap_bytes=0)
    assert removed == [Removed(linked, (takes.MIC_FILE,))], "the link is not Noirate's: it stays"
    assert (outside / "big.wav").stat().st_size == 100_000
    assert (elsewhere / takes.MIC_FILE).exists() and (elsewhere / takes.TAKE_FILE).exists()


# ------------------------------------------------------------------------------- sessions


def session(sessions: Path, name: str, size: int, *files: str) -> Path:
    """A session folder as the live tool leaves it: metrics.jsonl of `size` bytes, an
    empty events.jsonl, and `files` (of 10 bytes each)."""
    folder = sessions / name
    folder.mkdir(parents=True)
    (folder / takes.METRICS_FILE).write_bytes(b"x" * size)
    (folder / takes.EVENTS_FILE).write_bytes(b"")
    for extra in files:
        (folder / extra).write_bytes(b"y" * 10)
    return folder


def test_oldest_sessions_go_first_and_never_the_running_one(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    running = session(sessions, "2026-12-01_090000_live", 5000)  # the oldest name, but running
    first = session(sessions, "2026-12-02_090000_live", 1000, takes.TAKE_FILE)
    second = session(sessions, "2026-12-03_090000_dry-run", 1000, takes.TAKE_FILE)
    third = session(sessions, "2026-12-03_090000_live-2", 1000, takes.TAKE_FILE)

    assert storage.enforce_session_cap(sessions, keep=running, cap_bytes=10_000) == []
    assert storage.enforce_session_cap(sessions, keep=running, cap_bytes=6100) == [
        Removed(first),
        Removed(second),
    ]
    assert storage.enforce_session_cap(sessions, keep=running, cap_bytes=0) == [Removed(third)]
    assert running.exists() and not first.exists() and not second.exists()


def test_a_session_holding_a_recording_is_kept_and_not_counted(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    recorded = session(sessions, "2026-12-01_090000_live", 100_000, takes.MIC_FILE)
    later = session(sessions, "2026-12-02_090000_live", 1000)
    assert storage.enforce_session_cap(sessions, cap_bytes=2000) == []
    assert storage.enforce_session_cap(sessions, cap_bytes=0) == [Removed(later)]
    assert (recorded / takes.MIC_FILE).exists()


def test_a_file_put_in_a_session_folder_stays_and_is_not_counted(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    old = session(sessions, "2026-12-01_090000_live", 1000, "notes.md")
    (old / "notes.md").write_bytes(b"z" * 100_000)
    new = session(sessions, "2026-12-02_090000_live", 1000)
    assert storage.enforce_session_cap(sessions, cap_bytes=2500) == []
    assert storage.enforce_session_cap(sessions, cap_bytes=1500) == [Removed(old, ("notes.md",))]
    assert [path.name for path in old.iterdir()] == ["notes.md"]
    assert new.exists()


def test_what_is_not_a_session_folder_is_untouched(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    (sessions / "summary.txt").parent.mkdir(parents=True)
    (sessions / "summary.txt").write_text("mine")
    mine = session(sessions, "my sessions", 1000)
    no_marker = sessions / "2026-12-01_090000_live"
    no_marker.mkdir()
    (no_marker / takes.EVENTS_FILE).write_text("")
    other_name = session(sessions, "2026-12-01_090000_test", 1000)
    outside = session(tmp_path / "outside", "2026-12-02_090000_live", 1000)
    (sessions / "2026-12-02_090000_live").symlink_to(outside)

    assert storage.enforce_session_cap(sessions, cap_bytes=0) == []
    assert (sessions / "summary.txt").exists() and mine.exists() and other_name.exists()
    assert (no_marker / takes.EVENTS_FILE).exists()
    assert (outside / takes.METRICS_FILE).exists()


# --------------------------------------------------------------------- compiled Python files


def compiled(cache: Path, source: Path, tag: str = "cpython-314") -> Path:
    """Where Python with PYTHONPYCACHEPREFIX=`cache` keeps the compiled `source`."""
    path = cache / str(source.parent).lstrip("/") / f"{source.stem}.{tag}.pyc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"compiled")
    return path


def test_compiled_files_whose_source_is_gone_are_deleted(tmp_path: Path) -> None:
    cache = tmp_path / "data" / "python-cache"
    app = tmp_path / "Noirate.app"
    (app / "noirate").mkdir(parents=True)
    (app / "noirate" / "live.py").write_text("")
    kept = compiled(cache, app / "noirate" / "live.py")
    dropped = compiled(cache, app / "noirate" / "dropped.py")
    moved = compiled(cache, tmp_path / "Old.app" / "noirate" / "live.py")
    mine = kept.parent / "notes.txt"
    mine.write_text("mine")

    assert storage.clean_python_cache(cache) == 2
    assert kept.exists() and mine.exists()
    assert not dropped.exists() and not moved.exists()
    assert not (cache / str(tmp_path / "Old.app").lstrip("/")).exists(), "emptied folders go"
    assert cache.exists()


def test_compiled_files_of_another_python_go_only_from_the_cache_this_python_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "python-cache"
    source = tmp_path / "app" / "config.py"
    source.parent.mkdir()
    source.write_text("")
    ours = compiled(cache, source, sys.implementation.cache_tag)
    other = compiled(cache, source, "cpython-399")

    monkeypatch.setattr(sys, "pycache_prefix", None)
    assert storage.clean_python_cache(cache) == 0
    monkeypatch.setattr(sys, "pycache_prefix", str(cache))
    assert storage.clean_python_cache(cache) == 1
    assert ours.exists() and not other.exists()


# ------------------------------------------------------------------------------ mark notes


def test_old_mark_notes_are_deleted(tmp_path: Path) -> None:
    notes = tmp_path / "live-marks"
    notes.mkdir()
    now = time.time()
    old_note = notes / "1765000000000000000-123.txt"
    old_partial = notes / "1765000000000000001-123.partial"
    new_note = notes / "1765000000000000002-123.txt"
    mine = notes / "todo.txt"
    for path in (old_note, old_partial, new_note, mine):
        path.write_text("note")
    for path in (old_note, old_partial, mine):
        os.utime(path, (now - 2 * 86400, now - 2 * 86400))

    assert storage.clean_mark_notes(notes, now=now) == [old_note, old_partial]
    assert new_note.exists() and mine.exists()


# ------------------------------------------------------------------------- everything at once


def test_clean_up_applies_every_rule_and_touches_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "PROBLEM_CAP_BYTES", 0)
    monkeypatch.setattr(storage, "SESSIONS_CAP_BYTES", 0)
    data = tmp_path / "data"
    clip = take(data / "corpus", 1, 1000, "auto")
    echo = take(data / "corpus", 2, 1000, kind="echo", name="first-take")
    running = session(data / "sessions", "2026-12-02_090000_live", 1000)
    old = session(data / "sessions", "2026-12-01_090000_live", 1000, takes.TAKE_FILE)
    stale = compiled(data / "python-cache", tmp_path / "Gone.app" / "noirate" / "live.py")
    note = data / "live-marks" / "1765000000000000000-1.partial"
    note.parent.mkdir()
    note.write_text("")
    os.utime(note, (time.time() - 2 * 86400,) * 2)
    for name in ("settings.json", "app.log", "live.pid"):
        (data / name).write_text("kept")

    said = storage.clean_up(data, running=running)
    assert said == [
        f"Deleted the old session folder {old} to keep session folders under their cap.",
        f"Deleted the old problem take {clip} to keep problem takes under their cap.",
        (
            f"Deleted 1 compiled Python file in {data / 'python-cache'} that no copy of the app "
            "uses any more: their source is gone, or they were made by another Python version."
        ),
        f"Deleted the note {note} that mark left more than a day ago and nothing read.",
    ]
    assert not clip.exists() and not old.exists() and not stale.exists() and not note.exists()
    assert echo.exists() and running.exists()
    assert all(
        (data / name).read_text() == "kept" for name in ("settings.json", "app.log", "live.pid")
    )
    assert storage.clean_up(data, running=running) == [], "nothing more to do"


def test_every_kind_the_app_writes_is_listed() -> None:
    listed = {kind.where.split("/")[0].split(" ")[0] for kind in storage.KINDS}
    assert listed == {
        "sessions",
        "corpus",
        "python-cache",
        "live-marks",
        "app.log",
        "live.pid",
        "settings.json",
    }
