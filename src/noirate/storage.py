"""What Noirate keeps in its data folder, and how it is cleaned up. The rules are in
DESIGN.md, "What the app keeps on disk, and how it is cleaned up".

`KINDS` lists everything the app writes in its data folder by itself, each with its rule:
a new kind of file means a new entry there. `clean_up` applies every rule; `live` runs it
at the start of each session and once an hour, on a thread of its own.

Only what can be positively identified as Noirate's is ever deleted:

- A folder counts only if its name matches the pattern Noirate gives it and it holds
  Noirate's marker file: take.json in a take, metrics.jsonl in a session (made as the
  session starts).
- Inside it, only the files Noirate writes there are deleted, by name, the marker last
  (so a clean-up cut short is finished next time), then the folder if that left it empty.
  Anything else stays, and so does the folder; the sentence about it says which file was
  left and why. After that the folder no longer has a marker and is never looked at again.
- Caps count only Noirate's own files, so a file put there by hand never makes Noirate
  delete more of its own.
- Links are never followed: a link is not Noirate's, wherever it points. Only folders and
  files directly inside the data folder's own `sessions`, `corpus`, `python-cache` and
  `live-marks` are deleted.

The folder layout and take.json are the record of what is Noirate's. There is no separate
manifest: a second copy of those facts could drift from what is on disk (a crash between
writing a file and recording it, or files deleted by hand).
"""

import os
import re
import stat
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from noirate import paths, takes

DATA = paths.DATA  # the folder `live` cleans up; tests point it elsewhere

PROBLEM_CAP_BYTES = 500 * 1024 * 1024
SESSIONS_CAP_BYTES = 200 * 1024 * 1024
MARK_NOTE_SECONDS = 24 * 3600  # a note `mark` left that is older than this was never read

# Files Noirate writes in a take or session folder, in the order they are deleted: the
# marker last.
TAKE_FILES = (takes.MIC_FILE, takes.REFERENCE_FILE, takes.CLEANED_FILE, takes.TAKE_FILE)
SESSION_FILES = (
    takes.MIC_FILE,  # the three WAV files only with `live --record`
    takes.REFERENCE_FILE,
    takes.CLEANED_FILE,
    takes.EVENTS_FILE,
    takes.TAKE_FILE,  # written when the session ends
    takes.METRICS_FILE,
)

# Folder names, as `takes.new_folder` makes them: date, time, then the name's slug.
_STAMP = r"\d{4}-\d{2}-\d{2}_\d{6}_"
_PROBLEM_NAME = re.compile(_STAMP + r"problem(-[a-z0-9-]+)?")  # `live` names them "problem ..."
_SESSION_NAME = re.compile(_STAMP + r"(live|dry-run)(-\d+)?")
_MARK_NOTE = re.compile(r"\d+-\d+\.(txt|partial)")  # as `live.mark` names them
# `noirate replay` writes its result into a problem or session take as
# replay-<config digest>.wav (see `record.replay`): Noirate's own, so it is counted and
# deleted with the take.
_REPLAY = re.compile(r"replay-[0-9a-f]{10}\.wav")
_COMPILED = re.compile(r"(?P<module>[A-Za-z_]\w*)\.(?P<tag>[a-z]+-\d+)(\.opt-\d+)?\.pyc")


# ------------------------------------------------------------------------------ the parts


@dataclass(frozen=True)
class Removed:
    """A folder of Noirate's whose own files were deleted. `left` names whatever else was
    in it: that stays, and so does the folder."""

    folder: Path
    left: tuple[str, ...] = ()


def _is_file(path: Path) -> bool:
    """A regular file, not a link to one."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _is_folder(path: Path) -> bool:
    """A real folder, not a link to one."""
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _folders(parent: Path, name: re.Pattern[str], marker: str) -> list[Path]:
    """Noirate's folders directly in `parent`: real folders whose name matches `name` and
    that hold `marker` as a real file. Oldest first, as their names start with when they
    were made."""
    if not _is_folder(parent):
        return []
    return [
        folder
        for folder in sorted(parent.iterdir())
        if _is_folder(folder) and name.fullmatch(folder.name) and _is_file(folder / marker)
    ]


def _own_files(
    folder: Path, names: Sequence[str], patterns: Sequence[re.Pattern[str]] = ()
) -> tuple[list[Path], int]:
    """Real files in `folder` whose names match one of `patterns`, then those of `names`
    that are real files there, in order (the marker, last in `names`, goes last), and their
    bytes."""
    matched = (
        sorted(e for e in folder.iterdir() if any(p.fullmatch(e.name) for p in patterns))
        if patterns
        else []
    )
    found = [path for path in matched if _is_file(path)]
    found += [folder / name for name in names if _is_file(folder / name)]
    return found, sum(path.lstat().st_size for path in found)


def _remove(folder: Path, own: Iterable[Path]) -> Removed:
    """Deletes `own` in order, then `folder` if that left it empty."""
    for path in own:
        path.unlink(missing_ok=True)
    left = tuple(sorted(entry.name for entry in folder.iterdir()))
    if not left:
        folder.rmdir()
    return Removed(folder, left)


def said(removed: Removed, one: str, many: str) -> str:
    """What the log says about a folder deleted to keep `many` under their cap."""
    text = f"Deleted the old {one} {removed.folder} to keep {many} under their cap."
    if not removed.left:
        return text
    names = ", ".join(removed.left)
    was = "was" if len(removed.left) == 1 else "were"
    return f"{text} Left {names} there because it {was} not made by Noirate, so the folder stays."


# ------------------------------------------------------------------------------ the rules


def enforce_cap(corpus: Path, cap_bytes: int = PROBLEM_CAP_BYTES) -> list[Removed]:
    """Deletes the oldest `problem` takes until all of them together fit the cap:
    automatically saved clips first, then ones the user marked. Takes of any other kind
    are never touched. Returns what was deleted.

    A problem take without a `source` was saved by `mark` before clips existed, so it
    counts as marked. A folder whose take.json cannot be read is left alone: what it
    is cannot be told, so it is not deleted.
    """
    found: list[tuple[takes.Take, list[Path], int]] = []
    for folder in _folders(corpus, _PROBLEM_NAME, takes.TAKE_FILE):
        try:
            take = takes.load(folder)
        except (ValueError, OSError):
            continue
        if take.kind == "problem":
            own, size = _own_files(folder, TAKE_FILES, (_REPLAY,))
            found.append((take, own, size))

    total = sum(size for _, _, size in found)
    if total <= cap_bytes:
        return []

    def order(item: tuple[takes.Take, list[Path], int]) -> tuple[int, datetime, str]:
        take = item[0]
        marked = 0 if take.source == "auto" else 1
        return marked, datetime.fromisoformat(take.created), take.folder.name

    removed = []
    for take, own, size in sorted(found, key=order):
        if total <= cap_bytes:
            break
        removed.append(_remove(take.folder, own))
        total -= size
    return removed


def enforce_session_cap(
    sessions: Path, keep: Path | None = None, cap_bytes: int = SESSIONS_CAP_BYTES
) -> list[Removed]:
    """Deletes the oldest live session folders until all of them together fit the cap.
    Returns what was deleted, oldest first.

    `keep` (the running session) counts towards the total but is never deleted. A session
    that holds a recording (`live --record` writes WAV files into it) is neither counted
    nor deleted: the cap is for the logs, and a recording was asked for.
    """
    running = keep.resolve() if keep is not None else None
    found: list[tuple[Path, list[Path], int]] = []
    total = 0
    for folder in _folders(sessions, _SESSION_NAME, takes.METRICS_FILE):
        own, size = _own_files(folder, SESSION_FILES)
        if any(path.suffix == ".wav" for path in own):
            continue
        total += size
        if folder.resolve() != running:
            found.append((folder, own, size))

    removed = []
    for folder, own, size in found:
        if total <= cap_bytes:
            break
        removed.append(_remove(folder, own))
        total -= size
    return removed


def clean_python_cache(cache: Path) -> int:
    """Deletes Python's compiled files in `cache` (the app's PYTHONPYCACHEPREFIX) whose
    source file is gone, as after the app was moved or a module was dropped, and, when this
    Python uses `cache`, those made by another Python version. Folders this empties go too.
    Returns how many files were deleted.

    The cache mirrors the source's whole path: the file for
    /Applications/Noirate.app/.../config.py is .../config.cpython-314.pyc under `cache`.
    """
    if not _is_folder(cache):
        return 0
    prefix = sys.pycache_prefix
    ours = prefix is not None and Path(prefix).resolve() == cache.resolve()
    deleted = 0
    emptied: set[Path] = set()
    for top, _, files in os.walk(cache):  # does not go into links to folders
        here = Path(top)
        for name in files:
            found = _COMPILED.fullmatch(name)
            path = here / name
            if found is None or not _is_file(path):
                continue
            source = Path("/") / here.relative_to(cache) / f"{found['module']}.py"
            other_python = ours and found["tag"] != sys.implementation.cache_tag
            if other_python or not source.exists():
                path.unlink(missing_ok=True)
                deleted += 1
                emptied.add(here)
    for folder in sorted(emptied, key=lambda path: len(path.parts), reverse=True):
        while folder != cache and _is_folder(folder) and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
    return deleted


def clean_mark_notes(notes: Path, now: float | None = None) -> list[Path]:
    """Deletes notes `mark` left in `notes` more than MARK_NOTE_SECONDS ago: `live` reads
    each note within a second, and every note at its start, so these were never going to
    be read. Returns what was deleted."""
    if not _is_folder(notes):
        return []
    oldest = (time.time() if now is None else now) - MARK_NOTE_SECONDS
    deleted = []
    for path in sorted(notes.iterdir()):
        if _MARK_NOTE.fullmatch(path.name) and _is_file(path) and path.lstat().st_mtime < oldest:
            path.unlink(missing_ok=True)
            deleted.append(path)
    return deleted


# ----------------------------------------------------------------------- the list, and all


@dataclass(frozen=True)
class Kind:
    """One kind of thing the app writes in its data folder by itself, and its rule.
    `clean` takes the data folder and the running session's folder (or None) and returns
    sentences for the log; None means it is not cleaned here."""

    what: str
    where: str  # in the data folder
    rule: str
    clean: Callable[[Path, Path | None], list[str]] | None = None


def _sessions(data: Path, running: Path | None) -> list[str]:
    removed = enforce_session_cap(data / "sessions", keep=running, cap_bytes=SESSIONS_CAP_BYTES)
    return [said(each, "session folder", "session folders") for each in removed]


def _problem_takes(data: Path, running: Path | None) -> list[str]:
    removed = enforce_cap(data / "corpus", cap_bytes=PROBLEM_CAP_BYTES)
    return [said(each, "problem take", "problem takes") for each in removed]


def _python_cache(data: Path, running: Path | None) -> list[str]:
    cache = data / "python-cache"
    count = clean_python_cache(cache)
    if not count:
        return []
    files = "1 compiled Python file" if count == 1 else f"{count} compiled Python files"
    sentence = (
        f"Deleted {files} in {cache} that no copy of the app uses any more: their source "
        "is gone, or they were made by another Python version."
    )
    return [sentence]


def _mark_notes(data: Path, running: Path | None) -> list[str]:
    return [
        f"Deleted the note {path} that mark left more than a day ago and nothing read."
        for path in clean_mark_notes(data / "live-marks")
    ]


KINDS: tuple[Kind, ...] = (
    Kind(
        "session folders",
        "sessions/<date>_<time>_live/ (or _dry-run)",
        "200 MB for all together, oldest first; never the running session, never one "
        "holding a recording",
        _sessions,
    ),
    Kind(
        "problem takes",
        "corpus/<date>_<time>_problem.../",
        "500 MB for all together (with any replay `noirate replay` wrote into them): "
        "automatic clips first, then marked ones, oldest first",
        _problem_takes,
    ),
    Kind(
        "Python's compiled files (standalone app)",
        "python-cache/",
        "deleted once their source is gone, or made by another Python version",
        _python_cache,
    ),
    Kind("notes left by mark", "live-marks/", "deleted when over a day old", _mark_notes),
    Kind("the app's log", "app.log", "kept under 1 MB by the menu bar app (LogTrim in AppCore)"),
    Kind("the pid file", "live.pid", "removed by live as it stops; a stale one is replaced"),
    Kind("settings", "settings.json", "never touched"),
    Kind("other takes", "corpus/ (echo, voice, mixed)", "never touched"),
)


def clean_up(data: Path, running: Path | None = None) -> list[str]:
    """Applies every rule in KINDS to the data folder `data`, `running` being the session
    running now, if any. Returns sentences for the log: what was deleted, and anything a
    rule could not do. A rule that fails does not stop the others."""
    sentences: list[str] = []
    for kind in KINDS:
        if kind.clean is None:
            continue
        try:
            sentences += kind.clean(data, running)
        except OSError as error:
            sentences.append(f"Could not clean up {kind.what} in {data}: {error}")
    return sentences
