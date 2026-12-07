"""Keeps saved clips within their share of the disk. Rules in DESIGN.md."""

import shutil
from datetime import datetime
from pathlib import Path

from noirate import takes

PROBLEM_CAP_BYTES = 500 * 1024 * 1024


def _size(folder: Path) -> int:
    """Bytes in every file under `folder`."""
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


def enforce_cap(corpus: Path, cap_bytes: int = PROBLEM_CAP_BYTES) -> list[Path]:
    """Deletes the oldest `problem` takes until all of them together fit the cap:
    automatically saved clips first, then ones the user marked. Takes of any other kind
    are never touched. Returns what was deleted.

    A problem take without a `source` was saved by `mark` before clips existed, so it
    counts as marked. A folder whose take.json cannot be read is left alone: what it
    is cannot be told, so it is not deleted.
    """
    found: list[tuple[takes.Take, int]] = []
    if corpus.is_dir():
        for folder in sorted(corpus.iterdir()):
            if not (folder / takes.TAKE_FILE).is_file():
                continue
            try:
                take = takes.load(folder)
            except (ValueError, OSError):
                continue
            if take.kind == "problem":
                found.append((take, _size(folder)))

    total = sum(size for _, size in found)
    if total <= cap_bytes:
        return []

    def order(item: tuple[takes.Take, int]) -> tuple[int, datetime, str]:
        take = item[0]
        marked = 0 if take.source == "auto" else 1
        return marked, datetime.fromisoformat(take.created), take.folder.name

    deleted = []
    for take, size in sorted(found, key=order):
        if total <= cap_bytes:
            break
        shutil.rmtree(take.folder, ignore_errors=True)
        if not take.folder.exists():
            total -= size
            deleted.append(take.folder)
    return deleted
