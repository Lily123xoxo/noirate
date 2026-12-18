"""Where the tool keeps its files and finds what it runs, and how the environment moves them.

Run from a clone of the repository, everything is found relative to it: `data/` for
what the tool keeps, `audio-io/` for noirate-io, and the default config shipped inside
this package. The standalone app (see "Packaging as a standalone app" in DESIGN.md) has
no repository, so it sets these environment variables instead:

- `NOIRATE_DATA`: the folder that takes the place of `data/`: sessions, the corpus,
  `settings.json`, the pid file and the notes `mark` leaves.
- `NOIRATE_IO`: the noirate-io program to run. Used as it is; nothing is built.
- `NOIRATE_CONFIG`: the config `live`, `replay` and `score` use when none is given
  (for `live`, it also wins over the profile chosen in `settings.json`).

One more variable is not a place. `NOIRATE_LEAVE_OUT` names the programs whose sound
noirate-io keeps out of the speaker feed, by the start of their bundle identifier,
separated by commas. The default is Discord (`com.hnc.Discord`), which removes its own
sound itself; the word `nothing` puts every program's sound back in the feed (see
"Leaving Discord out of the speaker feed" in DESIGN.md).

Unset or empty means the default, so a clone behaves exactly as it does without them.
They are read once, when the tool starts, except `NOIRATE_IO` and `NOIRATE_LEAVE_OUT`,
which are read each time noirate-io is started.
"""

import os
from collections.abc import Mapping
from pathlib import Path

DATA_VARIABLE = "NOIRATE_DATA"
IO_VARIABLE = "NOIRATE_IO"
CONFIG_VARIABLE = "NOIRATE_CONFIG"
LEAVE_OUT_VARIABLE = "NOIRATE_LEAVE_OUT"

# Programs that remove their own sound from the microphone themselves, so their sound is
# kept out of the speaker feed: Discord, its other builds and its helper processes.
DEFAULT_LEAVE_OUT = ("com.hnc.Discord",)
LEAVE_NOTHING_OUT = "nothing"  # the value of NOIRATE_LEAVE_OUT that leaves no program out

# The folder above `src/` in a clone. In an installed copy this is wherever the package
# was installed, and nothing should be looked for there unless it exists.
REPO = Path(__file__).resolve().parents[2]

# The default config travels inside the package, so an installed copy has it too.
# `configs/default.json` in the repository is a link to this file.
PACKAGED_CONFIG = Path(__file__).resolve().parent / "default.json"


def _given(name: str, environ: Mapping[str, str] | None) -> Path | None:
    """The path in environment variable `name`, with ~ expanded; None if unset or empty."""
    value = (os.environ if environ is None else environ).get(name, "")
    return Path(value).expanduser() if value else None


def data_folder(environ: Mapping[str, str] | None = None) -> Path:
    """`NOIRATE_DATA`, or `data/` in the repository."""
    return _given(DATA_VARIABLE, environ) or REPO / "data"


def default_config(environ: Mapping[str, str] | None = None) -> Path:
    """`NOIRATE_CONFIG`, or the default config shipped in the package."""
    return given_config(environ) or PACKAGED_CONFIG


def given_config(environ: Mapping[str, str] | None = None) -> Path | None:
    """`NOIRATE_CONFIG` if it is set, else None. `live` uses it over the chosen profile."""
    return _given(CONFIG_VARIABLE, environ)


def noirate_io(environ: Mapping[str, str] | None = None) -> Path | None:
    """`NOIRATE_IO`, or None to use (and, if needed, build) the repository's own."""
    return _given(IO_VARIABLE, environ)


def leave_out(environ: Mapping[str, str] | None = None) -> list[str]:
    """The bundle identifier prefixes of the programs kept out of the speaker feed:
    `NOIRATE_LEAVE_OUT`, or Discord. Empty when the variable says `nothing`."""
    value = (os.environ if environ is None else environ).get(LEAVE_OUT_VARIABLE, "")
    given = [part.strip() for part in value.split(",") if part.strip()]
    if not given:
        return list(DEFAULT_LEAVE_OUT)
    return [] if given == [LEAVE_NOTHING_OUT] else given


DATA = data_folder()
