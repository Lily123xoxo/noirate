"""The commands that work on recordings already made: replay, score, sweep, listen.

None of them plays or records sound. Each prints plain sentences; a failure prints one
saying what went wrong and what to do, and exits non-zero.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from noirate import record, sweep, takes
from noirate.config import DEFAULT_PATH, Config
from noirate.score import Score, count_cases, score_corpus


class CommandError(Exception):
    """A failure to report as a sentence, with what to do next."""


def _dB(value: float | None) -> str:
    return "not measured" if value is None else f"{value:.1f} dB"


def describe(score: Score) -> str:
    """One case's figures as a sentence or two."""
    parts = []
    if score.stream_alone_quieter is not None:
        parts.append(f"stream alone {_dB(score.stream_alone_quieter)} quieter")
    if score.stream_under_voice_quieter is not None:
        parts.append(f"stream under the voice {_dB(score.stream_under_voice_quieter)} quieter")
    if score.voice_quieter is not None:
        parts.append(f"voice {_dB(score.voice_quieter)} quieter")
    if not parts:
        parts.append("no labelled speakers-only part to measure")
    times = "time" if score.cap_triggers == 1 else "times"
    return (
        f"{score.case}: {', '.join(parts)}. Safety cap triggered {score.cap_triggers} "
        f"{times}; loudest sample {score.peak_dbfs:.1f} dBFS."
    )


def _load_take(folder: str) -> takes.Take:
    try:
        return takes.load(Path(folder))
    except FileNotFoundError as error:
        raise CommandError(
            f"{error} Give the path of a take folder, like data/corpus/<name>."
        ) from None


def _cases() -> int:
    """How many cases the corpus allows; none is an error saying what to record."""
    cases = count_cases()
    if cases == 0:
        raise CommandError(
            f"There is nothing to score in {takes.CORPUS}: it needs an echo take and a voice "
            "take, or a mixed or problem take. Record some first."
        )
    return cases


def _replay(args: argparse.Namespace) -> None:
    take = _load_take(args.take)
    config_path = Path(args.config) if args.config else DEFAULT_PATH
    config = Config.load(config_path)
    print(f"Replaying {take.folder.name} with {config_path.name} (digest {config.digest()}).")
    out = record.replay(take, config_path=config_path)
    print(f"Wrote {out}.")


def _score(args: argparse.Namespace) -> None:
    config_path = Path(args.config) if args.config else DEFAULT_PATH
    config = Config.load(config_path)
    cases = _cases()
    plural = "case" if cases == 1 else "cases"
    print(f"Scoring {config_path.name} (digest {config.digest()}) on {cases} {plural}.")
    for score in score_corpus(config):
        print(describe(score))
    print("Nothing was added to the history; use sweep for that.")


def _sweep(args: argparse.Namespace) -> None:
    for path in args.configs:
        Config.load(Path(path))  # a bad config fails before the corpus is looked at
    cases = _cases()
    plural = "case" if cases == 1 else "cases"
    print(f"Scoring {len(args.configs)} config(s) on {cases} {plural} each.")
    results = sweep.sweep([Path(p) for p in args.configs], record=not args.no_record)
    print()
    print(sweep.table(results))
    print()
    if args.no_record:
        print("Nothing was added to the history (--no-record).")
    else:
        print(f"Added {len(results)} line(s) to {sweep.HISTORY}.")


def _listen(args: argparse.Namespace) -> None:
    _load_take(args.take)
    written = sweep.listen(Path(args.take), [Path(p) for p in args.configs])
    print(f"Wrote {len(written)} file(s), one per config:")
    for path in written:
        print(f"  {path}")
    print("Nothing was played. Open them side by side with mic.wav to compare by ear.")


def _guarded(command: Callable[[argparse.Namespace], None]) -> Callable[[argparse.Namespace], int]:
    """Runs a command, turning expected failures into a sentence and exit code 1."""

    def run(args: argparse.Namespace) -> int:
        try:
            command(args)
        except CommandError as error:
            print(error, file=sys.stderr)
            return 1
        except FileNotFoundError as error:
            print(f"{error} Check the path and try again.", file=sys.stderr)
            return 1
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1
        return 0

    return run


def register(subparsers: argparse._SubParsersAction) -> None:
    """Adds replay, score, sweep and listen to the `noirate` command."""
    replay = subparsers.add_parser(
        "replay",
        help="clean a take again with a config",
        description="Runs a take through the pipeline and writes the cleaned sound into its "
        "folder. For problem and session takes, writes replay-<digest>.wav and keeps "
        "what went out live.",
    )
    replay.add_argument("take", help="the take's folder")
    replay.add_argument("--config", help="config file (default: configs/default.json)")
    replay.set_defaults(run=_guarded(_replay))

    score = subparsers.add_parser(
        "score",
        help="score one config on the whole corpus",
        description="Scores a config on every case the corpus allows and prints each "
        "case. Does not add to the history.",
    )
    score.add_argument("--config", help="config file (default: configs/default.json)")
    score.set_defaults(run=_guarded(_score))

    sweep_parser = subparsers.add_parser(
        "sweep",
        help="compare configs on the corpus and keep the result",
        description="Scores each config on the whole corpus, prints one table and appends "
        "one line per config to results/history.jsonl.",
    )
    sweep_parser.add_argument("configs", nargs="+", metavar="CONFIG", help="config files")
    sweep_parser.add_argument(
        "--no-record", action="store_true", help="print the table only, add nothing to history"
    )
    sweep_parser.set_defaults(run=_guarded(_sweep))

    listen = subparsers.add_parser(
        "listen",
        help="write a take cleaned by each config, for comparing by ear",
        description="Writes listen-<config>-<digest>.wav per config into the take's folder. "
        "Plays nothing.",
    )
    listen.add_argument("take", help="the take's folder")
    listen.add_argument("configs", nargs="+", metavar="CONFIG", help="config files")
    listen.set_defaults(run=_guarded(_listen))
