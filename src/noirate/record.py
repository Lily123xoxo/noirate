"""Recording takes for the corpus. Never plays anything."""

import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

from noirate import helper, pipeline, takes
from noirate.audio import BLOCK, RATE, SILENCE_DB, level_db, write_wav
from noirate.config import DEFAULT_PATH, Config
from noirate.takes import CLEANED_FILE, MIC_FILE, REFERENCE_FILE, Kind, Label, Take

REPO = Path(__file__).resolve().parents[2]

# A speaker feed counts as silent when no 10 ms block of it is louder than this. The
# tap delivers exact zeros when nothing plays; this leaves room for dither and rounding.
SILENT_DBFS = -80.0

# In these kinds, cleaned.wav is what was actually sent during a live call: evidence,
# not something a replay may overwrite.
LIVE_KINDS = ("problem", "session")


class RecordError(ValueError):
    """A take that was refused or could not be made, with a sentence saying what to do."""


def labels_for(kind: Kind, seconds: float, quiet_until: float | None) -> list[Label]:
    """The labelled time ranges of a new take, or a `RecordError` if they cannot be made."""
    if quiet_until is not None and kind != "mixed":
        raise RecordError(
            "--quiet-until is only for mixed takes. Leave it out, or use --kind mixed."
        )
    if kind == "echo":
        return [Label(0.0, seconds, "speakers_only")]
    if kind == "voice":
        return [Label(0.0, seconds, "voice_only")]
    if kind == "mixed":
        if quiet_until is None or not 0 < quiet_until < seconds:
            raise RecordError(
                f"A mixed take needs --quiet-until: the second you start talking, more than 0 "
                f"and less than the take's {seconds:g} s."
            )
        return [
            Label(0.0, quiet_until, "speakers_only"),
            Label(quiet_until, seconds, "voice_over_speakers"),
        ]
    raise RecordError(
        f"Only echo, voice and mixed takes can be recorded; {kind} takes come from the live tool."
    )


def _check_feed(kind: Kind, reference: np.ndarray) -> None:
    """Refuses a `voice` take whose speaker feed was not silent, and an `echo` take whose
    feed was. Silent means no 10 ms block above `SILENT_DBFS`."""
    blocks = reference[: len(reference) // BLOCK * BLOCK].reshape(-1, BLOCK * 2)
    power = np.mean(np.square(blocks, dtype=np.float64), axis=1)
    loudest = int(np.argmax(power)) if len(power) else 0
    loudest_db = level_db(blocks[loudest]) if len(power) else SILENCE_DB
    if kind == "voice" and loudest_db > SILENT_DBFS:
        raise RecordError(
            f"The speakers were playing something during this voice take (up to "
            f"{loudest_db:.0f} dBFS, {loudest * BLOCK / RATE:.1f} s in). A voice take needs "
            "silent speakers: pause all sound, including notifications, and record it again. "
            "Nothing was saved."
        )
    if kind == "echo" and loudest_db <= SILENT_DBFS:
        raise RecordError(
            "Nothing came through the speakers during this echo take, so there is nothing to "
            "cancel. Start the music or stream, check the volume is up, and record it again. "
            "Nothing was saved."
        )


def record(
    kind: Kind,
    seconds: float,
    name: str,
    note: str = "",
    quiet_until: float | None = None,
    corpus: Path | None = None,
) -> Take:
    """Captures the microphone and the speaker feed for `seconds` into a new take in
    data/corpus, labelled according to `kind` (an `echo` take is speakers_only
    throughout, a `voice` take is voice_only). Refuses a `voice` take if the speaker
    feed was not silent, and an `echo` take if it was.

    A `mixed` take needs `quiet_until`: speakers_only from 0 to it, voice_over_speakers
    from it to the end. `corpus` defaults to `takes.CORPUS`. Never plays anything: the
    stream is opened without a play-to device. The take folder is only made once the
    sound has passed the checks, so a refused or failed take leaves nothing behind.
    """
    if not seconds > 0:
        raise RecordError(f"A take must last more than 0 seconds, not {seconds:g}.")
    labels = labels_for(kind, seconds, quiet_until)
    wanted = round(seconds * RATE / BLOCK)
    created = datetime.now().astimezone().isoformat(timespec="seconds")

    mic = np.zeros(wanted * BLOCK, dtype=np.float32)
    reference = np.zeros((wanted * BLOCK, 2), dtype=np.float32)
    got = 0
    stream = helper.open_stream(None)
    try:
        for mic_block, reference_block in stream.blocks():
            start = got * BLOCK
            mic[start : start + BLOCK] = mic_block
            reference[start : start + BLOCK] = reference_block
            got += 1
            if got == wanted:
                break
    finally:
        stream.close()
    if got < wanted:
        raise RecordError(
            f"noirate-io stopped after {got * BLOCK / RATE:.1f} s of the {seconds:g} s asked for. "
            "Nothing was saved; record it again."
        )
    if stream.capture_drops:
        print(
            f"Note: noirate-io dropped {stream.capture_drops} blocks during the take, so it has "
            "short gaps.",
            file=sys.stderr,
        )

    _check_feed(kind, reference)

    folder = takes.new_folder(corpus if corpus is not None else takes.CORPUS, name)
    try:
        write_wav(folder / MIC_FILE, mic)
        write_wav(folder / REFERENCE_FILE, reference)
        take = Take(folder=folder, kind=kind, created=created, note=note, labels=labels)
        take.save()
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return take


def code_version() -> str | None:
    """The git commit of this checkout, with "+dirty" if files differ from it; None
    outside git. Reads git state only (no index refresh).

    An installed copy (the standalone app) has no `.git` beside it, and git is not run
    at all: on a Mac without Apple's developer tools, /usr/bin/git opens their installer.
    """
    if not (REPO / ".git").exists():
        return None
    try:
        commit = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        changes = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(REPO), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return f"{commit}+dirty" if changes else commit


def replay(take: Take, config_path: Path | None = None, out: Path | None = None) -> Path:
    """Runs a take through the pipeline with a config (default: configs/default.json),
    writes the cleaned sound and returns its path.

    Without `out`, writes the take's cleaned.wav and records the config and code version
    in its take.json. For `problem` and `session` takes, whose cleaned.wav is what went
    out live, it writes `replay-<config digest>.wav` instead and leaves take.json alone.
    The microphone and reference are trimmed to the shorter of the two; a trailing
    partial 10 ms block is dropped (see `pipeline.run`).
    """
    config = Config.load(config_path or DEFAULT_PATH)
    mic = take.mic()
    reference = take.reference()
    length = min(len(mic), len(reference))
    cleaned, _ = pipeline.run(config, mic[:length], reference[:length])

    updates_take = out is None and take.kind not in LIVE_KINDS
    if out is None:
        name = CLEANED_FILE if updates_take else f"replay-{config.digest()}.wav"
        out = take.folder / name
    write_wav(out, cleaned)
    if updates_take:
        take.config = config.to_dict()
        take.code_version = code_version()
        take.save()
    return out
