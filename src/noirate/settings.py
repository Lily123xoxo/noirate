"""Settings that do not change the sound: what the tool keeps, not how it cleans.

Kept apart from `Config`, which holds only what changes the sound and is recorded next
to every score. These are read from `data/settings.json` in the repository folder,
which git ignores, so a person's own choice is never published (the standalone app
keeps it in its own data folder; see `paths`). A missing file means
the defaults. Unknown keys and values of the wrong kind are an error, as in configs,
so a typo cannot silently leave a setting at its default.

Two settings:

- `save_clips` (default false): whether the live tool saves sound. When it is false the
  live tool keeps numbers only: no clips around a detected problem, nothing for `mark`,
  and `live --record` is refused. Nothing in the command line or the menu bar app turns
  it on; only this file does. See decision 10 in DESIGN.md.
- `profile` (default "standard"): which profile (`profiles`) `live` runs when no config
  is given. `noirate profile <name>` writes it, through `save_profile`, which keeps
  every other key as it was. The menu bar app only reads the file.

Neither changes a config or its digest: a profile is only a choice between configs.
"""

import json
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from noirate import paths, profiles

PATH = paths.DATA / "settings.json"  # in data/, or in NOIRATE_DATA

TURN_ON = '{"save_clips": true}'


class SettingsError(ValueError):
    """A settings file that cannot be used, as a sentence saying what to fix."""


@dataclass(frozen=True)
class Settings:
    """Everything in data/settings.json. Defaults are what a fresh install gets."""

    save_clips: bool = False
    profile: str = profiles.STANDARD

    @classmethod
    def from_dict(cls, data: Any, where: str = "the settings") -> "Settings":
        """Builds settings from parsed JSON. Unknown keys are an error; missing ones
        take the defaults above."""
        allowed = sorted(f.name for f in fields(cls))
        if not isinstance(data, dict):
            raise SettingsError(f"{where} must be a JSON object, like {TURN_ON}.")
        unknown = sorted(set(data) - set(allowed))
        if unknown:
            raise SettingsError(
                f"Unknown setting(s) in {where}: {', '.join(unknown)}. Known settings are: "
                f"{', '.join(allowed)}. Check the spelling."
            )
        save_clips = data.get("save_clips", cls.save_clips)
        if not isinstance(save_clips, bool):
            raise SettingsError(
                f"save_clips in {where} must be true or false, not {json.dumps(save_clips)}."
            )
        profile = data.get("profile", cls.profile)
        if not isinstance(profile, str) or profile not in profiles.NAMES:
            raise SettingsError(
                f"profile in {where} must be the name of a profile, not {json.dumps(profile)}. "
                f"The profiles are: {profiles.listed()}."
            )
        return cls(save_clips=save_clips, profile=profile)


def load(path: Path | None = None) -> Settings:
    """Reads the settings file (`PATH` unless given). Missing means the defaults."""
    path = path if path is not None else PATH
    try:
        text = path.read_text()
    except FileNotFoundError:
        return Settings()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise SettingsError(
            f"{path} is not valid JSON ({error}). Fix it, or delete it to keep numbers only."
        ) from None
    return Settings.from_dict(data, str(path))


def save_profile(name: str, path: Path | None = None) -> None:
    """Writes `name` as the chosen profile into the settings file (`PATH` unless given),
    creating it if needed and keeping every other key as it was. An unknown name is
    `profiles.UnknownProfile`; a settings file that cannot be read is reported as when
    loading it, and left alone rather than overwritten. Written to a temporary file and
    renamed, so a reader never sees half a file."""
    path = path if path is not None else PATH
    profiles.get(name)
    load(path)  # refuses a broken file before anything is written
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        data = {}
    data["profile"] = name
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(data, indent=2) + "\n")
    partial.replace(path)


def how_to_turn_on() -> str:
    """The sentence saying which file turns saving sound on."""
    return f"To turn it on, put {TURN_ON} in {PATH} and start the live tool again."
