"""Compares configs over the corpus and keeps the record in results/history.jsonl.

Each line of the history is one config scored over the corpus as it was then: when,
the code version, the config file's name, the config itself and its digest, and every
score. Numbers only, never sound, so the file is committed.
"""

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from noirate import record, takes
from noirate.config import Config
from noirate.score import Score, count_cases, score_corpus

RESULTS = Path(__file__).resolve().parents[2] / "results"
HISTORY = RESULTS / "history.jsonl"
LISTEN_PREFIX = "listen"

LEGEND = """
Each figure is the average over the cases that measure it, with the worst case in brackets.
stream alone, stream under voice: dB quieter than at the microphone; higher is better, worst
  is the lowest.
voice lost: dB quieter than the voice going in; nearer 0 is better, worst is the highest.
cap: safety cap triggers, total over all cases (most in one case).
peak: the loudest output sample in any case.
A dash means no case in the corpus measures it yet."""


def config_name(path: Path) -> str:
    """What a config is called in tables and file names: its file name without .json."""
    return Path(path).stem


def _history_line(path: Path, config: Config, scores: list[Score]) -> dict[str, Any]:
    """One line of the history, figures rounded to 0.01 dB."""
    rounded = [
        {key: round(value, 2) if isinstance(value, float) else value for key, value in row.items()}
        for row in map(asdict, scores)
    ]
    return {
        "when": datetime.now().astimezone().isoformat(timespec="seconds"),
        "code_version": record.code_version(),
        "config_file": Path(path).name,
        "digest": config.digest(),
        "config": config.to_dict(),
        "scores": rounded,
    }


def sweep(config_paths: list[Path], record: bool = True) -> dict[str, list[Score]]:
    """Scores each config on the whole corpus. With `record`, appends one line per
    config to the history: date, code version, config, its digest, every score.

    Results are keyed by the config path as given. Every config file is read before
    anything is scored, so a typo in the last one fails at once. A corpus with nothing
    to score is an error, and nothing is recorded. Each config's line is appended as
    soon as it is scored, so an interrupted sweep keeps what it finished.
    """
    configs = {str(path): Config.load(Path(path)) for path in config_paths}
    if count_cases() == 0:
        raise ValueError(
            f"There is nothing to score in {takes.CORPUS}: it needs an echo take and a voice "
            "take, or a mixed or problem take. Record some first."
        )
    results = {}
    for path, config in configs.items():
        scores = score_corpus(config)
        results[path] = scores
        if record:
            HISTORY.parent.mkdir(parents=True, exist_ok=True)
            with HISTORY.open("a") as history:
                history.write(json.dumps(_history_line(Path(path), config, scores)) + "\n")
    return results


def _present(scores: list[Score], field: str) -> list[float]:
    """One figure from every case that measured it."""
    return [value for score in scores if (value := getattr(score, field)) is not None]


def _summary(values: list[float], worst: str) -> str:
    """'average (worst)' over the cases that measured it, or '-' if none did."""
    if not values:
        return "-"
    pick = min if worst == "min" else max
    return f"{sum(values) / len(values):.1f} ({pick(values):.1f})"


def table(results: dict[str, list[Score]]) -> str:
    """One row per config, averaged over cases, with the worst case alongside.

    Each figure is the plain average of the per-case figures (every case counts the
    same), then the worst single case in brackets: the smallest for the stream, the
    largest for the voice. A legend under the table says what each column means.
    """
    header = ("config", "cases", "stream alone", "stream under voice", "voice lost", "cap", "peak")
    rows = [header]
    for path, scores in results.items():
        caps = [s.cap_triggers for s in scores]
        rows.append(
            (
                config_name(Path(path)),
                str(len(scores)),
                _summary(_present(scores, "stream_alone_quieter"), "min"),
                _summary(_present(scores, "stream_under_voice_quieter"), "min"),
                _summary(_present(scores, "voice_quieter"), "max"),
                f"{sum(caps)} ({max(caps)})" if caps else "-",
                f"{max(s.peak_dbfs for s in scores):.1f} dBFS" if scores else "-",
            )
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    lines = [
        "  ".join(
            cell.ljust(width) if i == 0 else cell.rjust(width)
            for i, (cell, width) in enumerate(zip(row, widths))
        ).rstrip()
        for row in rows
    ]
    return "\n".join(lines) + "\n" + LEGEND


def listen(take_folder: Path, config_paths: list[Path]) -> list[Path]:
    """Writes one cleaned file per config for a take, named so they sort side by side,
    for comparing by ear. Returns the paths. Plays nothing.

    Files go in the take's folder as `listen-<config name>-<digest>.wav`: the shared
    prefix keeps them together, the name says which config, and the digest tells an
    edited config apart from the old one. The take's cleaned.wav and take.json are
    left alone. Every config is read before anything is written.
    """
    take = takes.load(Path(take_folder))
    configs = [(Path(path), Config.load(Path(path))) for path in config_paths]
    written = []
    for path, config in configs:
        out = take.folder / f"{LISTEN_PREFIX}-{config_name(path)}-{config.digest()}.wav"
        written.append(record.replay(take, config_path=path, out=out))
    return written
