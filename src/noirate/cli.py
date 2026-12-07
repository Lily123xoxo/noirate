"""The `noirate` command. Subcommands: devices, record, replay, score, sweep,
listen, live, mark, events, profile. Each prints plain sentences and exits non-zero on failure.

The offline ones (replay, score, sweep, listen) are in `commands_offline`, the ones that
use the sound devices in `commands_live`. Each module adds its own subcommands, and
each subcommand sets `run`: a function taking the parsed arguments and returning the
exit code.
"""

import argparse
import sys

from noirate import commands_live, commands_offline


def parser() -> argparse.ArgumentParser:
    """The whole command line, with every module's subcommands."""
    top = argparse.ArgumentParser(
        prog="noirate",
        description="Removes what the speakers are playing from the microphone.",
    )
    subparsers = top.add_subparsers(title="commands", metavar="COMMAND")
    commands_offline.register(subparsers)
    commands_live.register(subparsers)
    return top


def main(argv: list[str] | None = None) -> None:
    """Runs one subcommand. Exits with its code when that is not 0."""
    top = parser()
    args = top.parse_args(argv)
    if not hasattr(args, "run"):
        top.print_help(sys.stderr)
        print("\nGive a command, for example: noirate score", file=sys.stderr)
        sys.exit(2)
    code = args.run(args)
    if code:
        sys.exit(code)
