"""The commands that use the sound devices: devices, record, live and mark; events,
which lists what the live tool's watcher caught; and profile, which shows or changes the
profile `live` runs.

Each subcommand sets `run`, a function taking the parsed arguments and returning the
exit code (see `cli`). Output is plain sentences; a failure prints one saying what to
do next and returns 1.
"""

import argparse
import json
import sys
import textwrap
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from noirate import helper, live, paths, profiles, settings, takes
from noirate.config import Config, ConfigError
from noirate.record import RecordError, labels_for, record

# Failures that are reported as their sentence rather than a traceback.
EXPECTED = (
    helper.NoirateIOError,
    live.LiveError,
    RecordError,
    ConfigError,
    settings.SettingsError,
    profiles.UnknownProfile,
    FileNotFoundError,
)

# `live` exits with these so Noirate.app can tell them from a failure: another copy is
# already running (wait and try again), or BlackHole is not installed (say so, offer
# its download page, check again now and then). Other failures exit 1.
ALREADY_RUNNING_EXIT = 3
BLACKHOLE_MISSING_EXIT = 4


def _fail(error: Exception) -> int:
    print(str(error), file=sys.stderr)
    return 1


def _guarded(command: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """Turns the expected failures into a sentence on standard error and exit code 1."""

    def run(args: argparse.Namespace) -> int:
        try:
            return command(args)
        except EXPECTED as error:
            return _fail(error)

    return run


def _devices(args: argparse.Namespace) -> int:
    found = helper.devices()
    microphone, speakers = found.get("microphone"), found.get("speakers")
    if microphone:
        print(f"Microphone: {microphone['name']} ({microphone['uid']}).")
    else:
        print("There is no default microphone.")
    if speakers:
        print(f"Speakers it listens to: {speakers['name']} ({speakers['uid']}).")
    else:
        print("No speaker device was found to listen to.")
    targets = found.get("play_to", [])
    if targets:
        print("It can play the cleaned sound to:")
        for device in targets:
            kind = "virtual" if device.get("virtual") else "hardware"
            print(f"  {device['name']} ({device['uid']}), {kind}, {device['channels']} channels.")
    else:
        print("There is no device it can play the cleaned sound to.")
    if not any("BlackHole" in device["name"] for device in targets):
        print(live.INSTALL_BLACKHOLE)
    return 0


def _record(args: argparse.Namespace) -> int:
    labels_for(args.kind, args.seconds, args.quiet_until)  # refuse bad options before recording
    what = {
        "echo": "Play the music or stream through the speakers and stay quiet.",
        "voice": "Talk; keep the speakers silent.",
        "mixed": f"Speakers only until {args.quiet_until or 0:g} s, then talk over them.",
    }[args.kind]
    print(f"Recording {args.seconds:g} s for a {args.kind} take. {what}")
    try:
        take = record(
            args.kind, args.seconds, args.name, note=args.note, quiet_until=args.quiet_until
        )
    except KeyboardInterrupt:
        print("Stopped before the take was finished. Nothing was saved.", file=sys.stderr)
        return 130
    print(f"Saved the take in {take.folder}.")
    return 0


def _live(args: argparse.Namespace) -> int:
    choice = profiles.choose(args.config, settings.load().profile)
    config = Config.load(choice.path)
    print(choice.line(config), file=sys.stderr)
    try:
        live.run(
            config,
            play_to=args.play_to,
            record=args.record,
            dry_run=args.dry_run,
            profile=choice.profile.name if choice.profile is not None else None,
        )
    except live.AlreadyRunning as error:
        print(str(error), file=sys.stderr)
        return ALREADY_RUNNING_EXIT
    except live.BlackHoleMissing as error:
        print(str(error), file=sys.stderr)
        return BLACKHOLE_MISSING_EXIT
    return 0


def _mark(args: argparse.Namespace) -> int:
    live.mark(args.note)
    print(
        f"Asked the live tool to save the last {live.MARK_SECONDS} seconds as a problem take. "
        "It says where the take went in its own window."
    )
    return 0


RESTARTED = (
    "The live tool was running, so it was asked to stop. Noirate's menu bar app starts it "
    "again within a couple of seconds, with the new profile. If you started it yourself in "
    "Terminal, start it again there with `uv run noirate live`."
)


def _profile_overridden() -> str:
    """A sentence when NOIRATE_CONFIG is set, which `live` uses over any profile; else ""."""
    given = paths.given_config()
    if given is None:
        return ""
    return (
        f"{paths.CONFIG_VARIABLE} is set ({given}), so `live` runs that config, not the "
        "profile. Unset it to use the profile."
    )


def _profile(args: argparse.Namespace) -> int:
    current = settings.load().profile
    if args.name is None:
        print(f"The live tool runs the {current} profile ({profiles.get(current).title}).")
        print("The profiles:")
        for profile in profiles.PROFILES:
            mark = " (current)" if profile.name == current else ""
            text = f"{profile.name}{mark}: {profile.title}. {profile.about}"
            print(textwrap.fill(text, 88, initial_indent="  ", subsequent_indent="    "))
        print(
            "Switch with `uv run noirate profile <name>`, or from Noirate's menu under "
            '"Voice over music".'
        )
    else:
        _switch(args.name, current, args.leave_running)
    overridden = _profile_overridden()
    if overridden:
        print(overridden)
    return 0


def _switch(name: str, current: str, leave_running: bool) -> None:
    """Writes the choice and, unless told not to, asks a running live tool to stop so that
    it starts again with it."""

    chosen = profiles.get(name)  # refuses an unknown name before anything is written
    if chosen.name == current:
        print(f"The {chosen.name} profile ({chosen.title}) is already the one in use.")
        return
    settings.save_profile(chosen.name)
    print(f"Switched to the {chosen.name} profile ({chosen.title}), in {settings.PATH}.")
    if leave_running:
        print("The live tool, if it is running, keeps its old profile until it starts again.")
    elif live.ask_to_stop() is not None:
        print(RESTARTED)
    else:
        print("The live tool is not running. It uses this profile the next time it starts.")


def _latest_session() -> Path | None:
    """The newest folder in data/sessions; folder names sort by when they were made."""
    if not takes.SESSIONS.is_dir():
        return None
    folders = sorted(path for path in takes.SESSIONS.iterdir() if path.is_dir())
    return folders[-1] if folders else None


def _clips(session: str) -> dict[tuple[str, float], Path]:
    """Problem takes in the corpus from `session`, by the (sign, elapsed_s) of each
    detection inside them. Takes that cannot be read are skipped."""
    found: dict[tuple[str, float], Path] = {}
    if not takes.CORPUS.is_dir():
        return found
    for folder in sorted(takes.CORPUS.iterdir()):
        if not (folder / takes.TAKE_FILE).is_file():
            continue
        try:
            take = takes.load(folder)
        except (ValueError, OSError):
            continue
        if take.kind != "problem" or take.session != session:
            continue
        for event in take.events:
            key = (event.get("sign"), event.get("elapsed_s"))
            found.setdefault(key, folder)
    return found


def _when(line: dict) -> str:
    """Like "18:15:02, 12 min 5 s in"."""
    minutes, seconds = divmod(round(float(line.get("elapsed_s", 0))), 60)
    into = f"{minutes} min {seconds} s in" if minutes else f"{seconds} s in"
    try:
        return f"{datetime.fromisoformat(line['time']).strftime('%H:%M:%S')}, {into}"
    except (KeyError, TypeError, ValueError):
        return into


def _events(args: argparse.Namespace) -> int:
    if args.session:
        folder = Path(args.session)
        if not folder.is_dir():
            raise FileNotFoundError(
                f"There is no session folder {folder}. Sessions are in {takes.SESSIONS}."
            )
    else:
        folder = _latest_session()
        if folder is None:
            print("There are no live sessions yet. Start one with `uv run noirate live`.")
            return 0
    path = folder / live.EVENTS_FILE
    if not path.is_file():
        print(
            f"Session {folder.name} was run before the live tool watched for problems, so "
            "nothing was caught in it. Newer sessions list what they catch."
        )
        return 0
    lines = []
    for text in path.read_text().splitlines():
        try:
            lines.append(json.loads(text))
        except json.JSONDecodeError:
            continue  # a line cut short by a crash
    if not lines:
        print(
            f"Nothing was caught in session {folder.name}: its numbers showed no sign of a problem."
        )
        return 0

    clips = _clips(folder.name)
    count = "1 possible problem" if len(lines) == 1 else f"{len(lines)} possible problems"
    print(f"Caught {count} in session {folder.name}, most recent first:")
    any_clip = False
    for line in reversed(lines):
        text = f"  {_when(line)}: {line.get('detail', line.get('sign', 'unknown'))}"
        clip = clips.get((line.get("sign"), line.get("elapsed_s")))
        if clip is not None:
            text += f" Clip: {clip}"
            any_clip = True
        elif line.get("started_clip"):
            text += " It started a clip, which is not in the corpus (deleted, or not saved)."
        print(text)
    if any_clip:
        print(
            "Each clip holds mic.wav, reference.wav and cleaned.wav (what was sent). Try a fix "
            "on one with `uv run noirate replay <clip folder> --config <config>`."
        )
    elif _saving_is_off():
        print("Saving sound is off, so there are no clips of these: only the numbers.")
    return 0


def _saving_is_off() -> bool:
    """True when the settings file leaves saving sound off. A file that cannot be read
    says nothing either way here: `events` still lists what was caught, and `live` is
    what reports the file."""
    try:
        return not settings.load().save_clips
    except settings.SettingsError:
        return False


def _positive(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError(f"must be more than 0, not {text}")
    return value


def register(subparsers: argparse._SubParsersAction) -> None:
    """Adds devices, record, live, mark, events and profile to the `noirate` command."""
    devices = subparsers.add_parser(
        "devices", help="show the microphone, the speakers and where sound can be played"
    )
    devices.set_defaults(run=_guarded(_devices))

    rec = subparsers.add_parser("record", help="record a take for the corpus (plays nothing)")
    rec.add_argument("--kind", required=True, choices=["echo", "voice", "mixed"])
    rec.add_argument("--seconds", required=True, type=_positive, help="how long to record")
    rec.add_argument("--name", required=True, help="a few words for the folder name")
    rec.add_argument("--note", default="", help="what was playing, how loud, anything else")
    rec.add_argument(
        "--quiet-until",
        type=_positive,
        default=None,
        help="mixed takes only: the second you start talking",
    )
    rec.set_defaults(run=_guarded(_record))

    run = subparsers.add_parser(
        "live", help="clean the microphone live and play it to BlackHole for Discord"
    )
    run.add_argument(
        "--config",
        help="pipeline settings (default: NOIRATE_CONFIG, or the profile chosen with "
        "`noirate profile`)",
    )
    run.add_argument("--play-to", help="device UID to play to (default: BlackHole)")
    run.add_argument(
        "--record",
        action="store_true",
        help="also save the session's sound in data/sessions (only if saving sound is on)",
    )
    run.add_argument(
        "--dry-run", action="store_true", help="capture, clean and log, but play nowhere"
    )
    run.set_defaults(run=_guarded(_live))

    mark = subparsers.add_parser(
        "mark",
        help="save the running live tool's last minute as a problem take (only if saving "
        "sound is on)",
    )
    mark.add_argument("note", nargs="?", default="", help="what sounded wrong")
    mark.set_defaults(run=_guarded(_mark))

    events = subparsers.add_parser(
        "events", help="list what the live tool caught in its last session, newest first"
    )
    events.add_argument(
        "--session", metavar="FOLDER", help="a session folder (default: the most recent)"
    )
    events.set_defaults(run=_guarded(_events))

    profile = subparsers.add_parser(
        "profile",
        help="show the profile the live tool runs and the others, or switch to another",
    )
    profile.add_argument(
        "name", nargs="?", default=None, help=f"the profile to switch to: {profiles.listed()}"
    )
    profile.add_argument(
        "--leave-running",
        action="store_true",
        help="only write the choice; do not ask a running live tool to stop (the menu bar "
        "app restarts it itself)",
    )
    profile.set_defaults(run=_guarded(_profile))
