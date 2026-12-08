"""Takes: a recording and what is known about it. Format in DESIGN.md.

A take is a folder with mic.wav, reference.wav, optionally cleaned.wav, and take.json.
Live sessions are saved in the same shape, so anything recorded can be replayed.

take.json holds, in this order: `kind`, `created` (ISO 8601 local time with offset),
`note`, `labels` (a list of `{"start", "end", "what"}`, seconds from the start),
`config` (the config that produced cleaned.wav, or null) and `code_version` (the git
commit that produced it, or null). The folder itself is not stored: it is wherever
the file is. Unknown keys are an error, as in configs.

Takes written by the live tool (sessions and problem takes) add, right after `config`:
`config_digest` (that config's digest) and, when the config came from a profile rather
than `--config` or `NOIRATE_CONFIG`, `profile` (its name).

Problem takes saved by the live tool also add, after those: `source` ("auto" when the
watcher saved it around a detection, "marked" when the user asked with `mark`), `session`
(the live session's folder name) and `events` (what was detected inside the take, each
with `at_s`, its position in seconds from the take's start). These are written only
when set, so other takes and older files look as they always did.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, get_args

import numpy as np

from noirate import paths
from noirate.audio import read_wav

DATA = paths.DATA  # data/ in the repository, or NOIRATE_DATA
CORPUS = DATA / "corpus"
SESSIONS = DATA / "sessions"

Kind = Literal["echo", "voice", "mixed", "problem", "session"]
What = Literal["speakers_only", "voice_only", "voice_over_speakers", "silence"]
Source = Literal["auto", "marked"]

TAKE_FILE = "take.json"
MIC_FILE = "mic.wav"
REFERENCE_FILE = "reference.wav"
CLEANED_FILE = "cleaned.wav"
# A live session's folder also holds these, both made as the session starts.
METRICS_FILE = "metrics.jsonl"
EVENTS_FILE = "events.jsonl"


@dataclass(frozen=True)
class Label:
    """What was happening between two times, in seconds from the start."""

    start: float
    end: float
    what: What

    def __post_init__(self) -> None:
        if self.what not in get_args(What):
            raise ValueError(
                f"Unknown label {self.what!r}. Use one of: {', '.join(get_args(What))}."
            )
        if not 0 <= self.start < self.end:
            raise ValueError(
                f"A label must start at 0 or later and end after it starts, got {self.start} to {self.end}."
            )


@dataclass
class Take:
    """One recording and what is known about it. `folder` holds the files."""

    folder: Path
    kind: Kind
    created: str  # ISO 8601, local time with offset
    note: str = ""
    labels: list[Label] = field(default_factory=list)
    config: dict | None = None  # the config that produced cleaned.wav, if any
    code_version: str | None = None  # git commit that produced cleaned.wav, if any
    source: Source | None = None  # problem takes: saved by the watcher, or marked by the user
    session: str | None = None  # problem takes: the live session's folder name
    events: list[dict] = field(default_factory=list)  # detections inside, with "at_s"
    config_digest: str | None = None  # live takes: the digest of `config`
    profile: str | None = None  # live takes: the profile the config came from, if any

    def __post_init__(self) -> None:
        if self.kind not in get_args(Kind):
            raise ValueError(
                f"Unknown take kind {self.kind!r}. Use one of: {', '.join(get_args(Kind))}."
            )
        if self.source is not None and self.source not in get_args(Source):
            raise ValueError(
                f"Unknown source {self.source!r}. Use one of: {', '.join(get_args(Source))}."
            )
        if not all(isinstance(event, dict) for event in self.events):
            raise ValueError("Each of a take's events must be a JSON object.")
        if datetime.fromisoformat(self.created).utcoffset() is None:
            raise ValueError(
                f"The take's time {self.created!r} has no UTC offset. "
                "Give local time with its offset, like 2026-12-07T17:06:30+00:00."
            )

    def mic(self) -> np.ndarray:
        """Raw microphone, shape (frames,)."""
        samples = read_wav(self.folder / MIC_FILE)
        if samples.shape[1] != 1:
            raise ValueError(
                f"{self.folder / MIC_FILE} should be mono, it has {samples.shape[1]} channels."
            )
        return samples[:, 0]

    def reference(self) -> np.ndarray:
        """Speaker feed, shape (frames, 2)."""
        samples = read_wav(self.folder / REFERENCE_FILE)
        if samples.shape[1] != 2:
            raise ValueError(
                f"{self.folder / REFERENCE_FILE} should be stereo, it has {samples.shape[1]} channels."
            )
        return samples

    def to_dict(self) -> dict[str, Any]:
        """What goes in take.json. The live and problem-take keys only when set."""
        data = {
            "kind": self.kind,
            "created": self.created,
            "note": self.note,
            "labels": [
                {"start": float(x.start), "end": float(x.end), "what": x.what} for x in self.labels
            ],
            "config": self.config,
        }
        if self.config_digest is not None:
            data["config_digest"] = self.config_digest
        if self.profile is not None:
            data["profile"] = self.profile
        data["code_version"] = self.code_version
        if self.source is not None:
            data["source"] = self.source
        if self.session is not None:
            data["session"] = self.session
        if self.events:
            data["events"] = self.events
        return data

    def save(self) -> None:
        """Writes take.json. Sound files are written by whoever recorded them.

        Written to a temporary file and renamed, so a crash cannot leave half a file.
        """
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / TAKE_FILE
        partial = path.with_suffix(".json.partial")
        partial.write_text(json.dumps(self.to_dict(), indent=2) + "\n")
        partial.replace(path)


def load(folder: Path) -> Take:
    """Reads a take folder's take.json."""
    path = Path(folder) / TAKE_FILE
    if not path.exists():
        raise FileNotFoundError(f"{folder} has no {TAKE_FILE}, so it is not a take.")
    data = json.loads(path.read_text())
    allowed = {"kind", "created", "note", "labels", "config", "code_version"}
    allowed |= {"source", "session", "events", "config_digest", "profile"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ValueError(f"{path} has unknown keys: {', '.join(unknown)}.")
    try:
        labels = [
            Label(float(x["start"]), float(x["end"]), x["what"]) for x in data.get("labels", [])
        ]
        return Take(
            folder=Path(folder),
            kind=data["kind"],
            created=data["created"],
            note=data.get("note", ""),
            labels=labels,
            config=data.get("config"),
            code_version=data.get("code_version"),
            source=data.get("source"),
            session=data.get("session"),
            events=list(data.get("events", [])),
            config_digest=data.get("config_digest"),
            profile=data.get("profile"),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{path} is not a valid take: {error}") from None


def corpus(kind: Kind | None = None) -> list[Take]:
    """Every take under data/corpus, oldest first, optionally of one kind.

    Folders without a take.json (one still being written, say) are skipped.
    """
    if not CORPUS.is_dir():
        return []
    found = [load(folder) for folder in CORPUS.iterdir() if (folder / TAKE_FILE).is_file()]
    if kind is not None:
        found = [take for take in found if take.kind == kind]
    return sorted(found, key=lambda take: (datetime.fromisoformat(take.created), take.folder.name))


def slug(name: str) -> str:
    """Lower-case letters, digits and hyphens only; "take" if nothing is left."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "take"


def new_folder(parent: Path, name: str) -> Path:
    """A new, empty take folder named with the date, time and a slug of `name`.

    Like `2026-12-07_170630_first-take`, so folders sort by when they were made. If
    that exists already (two in one second), `-2`, `-3`... is added.
    """
    base = f"{datetime.now().strftime('%Y-%m-%d_%H%M%S')}_{slug(name)}"
    parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 1000):
        folder = parent / (base if attempt == 1 else f"{base}-{attempt}")
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(f"Could not make a new folder for {name!r} in {parent}.")
