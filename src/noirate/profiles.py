"""Profiles: named configs shipped inside the package, one of which the live tool runs.

A profile is a config file with a name for the command line, a short title and a
sentence on what it is for. They travel in the package (as `default.json` does), so a
clone and the standalone app have the same ones; `configs/` in the repository links to
them, for `sweep` and `listen`. Which one `live` runs is the `profile` key in the local
settings file (`settings`); missing means "standard", which is the default config itself,
so a Mac that never chose one runs exactly what it always did. A config given with
`--config`, or through `NOIRATE_CONFIG`, still wins over the profile.

They exist so the two ways of protecting the voice while music plays can be tried on
real calls (see "The voice while music plays" in DESIGN.md). By ear the standard one was
the best, so it stays the default and the others are switched from the command line only
(`noirate profile`; decision 18). The menu bar app checks the names when it reads the
settings file (`LocalSettings.profileNames` in AppCore); a test checks the two agree.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from noirate import paths
from noirate.config import Config

STANDARD = "standard"
FOLDER = Path(__file__).resolve().parent / "profile-configs"


class UnknownProfile(ValueError):
    """A profile name that is not one of `PROFILES`, as a sentence listing the real ones."""


@dataclass(frozen=True)
class Profile:
    """One named config the live tool can run."""

    name: str  # for the command line and the settings file
    title: str  # for people to read
    file: Path
    about: str  # what it is for, in a sentence or two

    def load(self) -> Config:
        return Config.load(self.file)


PROFILES: tuple[Profile, ...] = (
    Profile(
        STANDARD,
        "Standard",
        paths.PACKAGED_CONFIG,  # the default config itself, so the digest is the same
        "The canceller as it has always been. It removes the most music, but while music "
        "plays it cuts bits of your voice, so it can sound rough and lossy, more so the "
        "louder the music.",
    ),
    Profile(
        "protect-voice-careful",
        "Protect voice (careful)",
        FOLDER / "protect-voice-careful.json",
        "Keeps more of your voice while music plays: about half the damage when the music "
        "is loud. A little more music gets through between words and when nobody talks.",
    ),
    Profile(
        "protect-voice-eager",
        "Protect voice (eager)",
        FOLDER / "protect-voice-eager.json",
        "Keeps your voice closest to how it sounds with no music, but lets music back "
        "through on loud passages, even when nobody is talking.",
    ),
)
NAMES: tuple[str, ...] = tuple(profile.name for profile in PROFILES)


def listed() -> str:
    """The profile names as a sentence's list: "a, b and c"."""
    return ", ".join(NAMES[:-1]) + " and " + NAMES[-1]


def get(name: str) -> Profile:
    """The profile called `name`. Any other name is `UnknownProfile`, listing the real ones."""
    for profile in PROFILES:
        if profile.name == name:
            return profile
    raise UnknownProfile(f"There is no profile called {name!r}. The profiles are: {listed()}.")


@dataclass(frozen=True)
class Choice:
    """The config `live` runs and where that choice came from."""

    path: Path
    profile: Profile | None  # None when a config was given instead
    given_by: str | None = None  # "--config" or the environment variable, when one was
    chosen: str = STANDARD  # the profile in the settings file, whether used or not

    def line(self, config: Config) -> str:
        """The start-up line saying what runs."""
        if self.profile is not None:
            return (
                f"Profile: {self.profile.title} ({self.profile.name}), config "
                f"{self.path.name}, digest {config.digest()}."
            )
        unused = (
            f" The profile in the settings file ({self.chosen}) is not used."
            if self.chosen != STANDARD
            else ""
        )
        return (
            f"Using {self.path.name} (digest {config.digest()}), given with {self.given_by}, "
            f"not a profile.{unused}"
        )


def choose(config: str | None, chosen: str, environ: Mapping[str, str] | None = None) -> Choice:
    """What `live` runs: `config` (from `--config`) if given, else `NOIRATE_CONFIG` if
    set, else the profile `chosen` in the settings file."""
    if config:
        return Choice(Path(config), None, "--config", chosen)
    given = paths.given_config(environ)
    if given is not None:
        return Choice(given, None, paths.CONFIG_VARIABLE, chosen)
    profile = get(chosen)
    return Choice(profile.file, profile, None, chosen)
