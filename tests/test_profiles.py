"""Profiles: the named configs shipped in the package, which one `live` runs, and that
the menu bar app accepts the same names in the settings file. Nothing here reads the real settings file (see
`settings_file` in conftest)."""

import re
from pathlib import Path

import pytest

from noirate import paths, profiles, settings
from noirate.config import DEFAULT_PATH, Config

REPO = Path(__file__).resolve().parents[1]

# The default config's digest before profiles existed. "standard" must keep it, so a
# Mac that never chose a profile runs exactly what it ran before.
TODAYS_DIGEST = "3e7d7efd42"


def test_three_profiles_with_names_and_titles() -> None:
    assert [(p.name, p.title) for p in profiles.PROFILES] == [
        ("standard", "Standard"),
        ("protect-voice-careful", "Protect voice (careful)"),
        ("protect-voice-eager", "Protect voice (eager)"),
    ]
    assert all(profile.about.endswith(".") for profile in profiles.PROFILES)


def test_standard_is_todays_default_config() -> None:
    standard = profiles.get("standard")
    assert standard.file == paths.PACKAGED_CONFIG
    assert standard.load() == Config.load(DEFAULT_PATH) == Config()
    assert standard.load().digest() == TODAYS_DIGEST


def test_no_settings_file_means_the_standard_profile_with_todays_digest(
    settings_file: Path,
) -> None:
    assert not settings_file.exists()
    choice = profiles.choose(None, settings.load().profile, environ={})
    assert choice.profile is not None and choice.profile.name == "standard"
    assert choice.path == paths.PACKAGED_CONFIG
    assert Config.load(choice.path).digest() == TODAYS_DIGEST


def test_the_voice_profiles_are_the_default_plus_the_setting() -> None:
    careful = profiles.get("protect-voice-careful").load()
    eager = profiles.get("protect-voice-eager").load()
    assert careful == Config(protect_voice="careful")
    assert eager == Config(protect_voice="eager")


def test_every_profile_travels_inside_the_package() -> None:
    package = Path(profiles.__file__).resolve().parent
    for profile in profiles.PROFILES:
        assert profile.file.is_file()
        assert package in profile.file.resolve().parents
        assert not profile.file.is_symlink()


def test_configs_links_to_the_packaged_profiles() -> None:
    """`sweep` and `listen` read configs/; those are links, so there is one copy each."""
    for name in ("protect-voice-careful", "protect-voice-eager"):
        in_configs = REPO / "configs" / f"{name}.json"
        assert in_configs.is_symlink()
        assert in_configs.resolve() == profiles.get(name).file.resolve()
    assert (REPO / "configs" / "default.json").resolve() == profiles.get("standard").file


def test_an_unknown_name_lists_the_real_ones() -> None:
    with pytest.raises(profiles.UnknownProfile) as error:
        profiles.get("loud")
    assert str(error.value) == (
        "There is no profile called 'loud'. The profiles are: standard, "
        "protect-voice-careful and protect-voice-eager."
    )


def test_the_chosen_profile_is_used() -> None:
    choice = profiles.choose(None, "protect-voice-eager", environ={})
    assert choice.profile == profiles.get("protect-voice-eager")
    assert choice.path == profiles.get("protect-voice-eager").file
    line = choice.line(choice.profile.load())
    assert line == (
        "Profile: Protect voice (eager) (protect-voice-eager), config "
        f"protect-voice-eager.json, digest {Config(protect_voice='eager').digest()}."
    )


def test_config_wins_over_the_profile(tmp_path: Path) -> None:
    given = tmp_path / "mine.json"
    environ = {paths.CONFIG_VARIABLE: str(tmp_path / "other.json")}
    choice = profiles.choose(str(given), "protect-voice-careful", environ=environ)
    assert choice.path == given and choice.profile is None
    line = choice.line(Config())
    assert "mine.json" in line and "given with --config" in line
    assert "(protect-voice-careful) is not used" in line


def test_the_environment_variable_wins_over_the_profile(tmp_path: Path) -> None:
    environ = {paths.CONFIG_VARIABLE: str(tmp_path / "other.json")}
    choice = profiles.choose(None, "protect-voice-careful", environ=environ)
    assert choice.path == tmp_path / "other.json" and choice.profile is None
    assert f"given with {paths.CONFIG_VARIABLE}" in choice.line(Config())


def test_the_menu_bar_app_accepts_the_same_profile_names() -> None:
    """AppCore's `LocalSettings.profileNames` decides whether the app takes the settings
    file as one the tool accepts (and so whether it offers "Save the last minute"); it
    must hold the names here, in the same order."""
    swift = (REPO / "audio-io" / "Sources" / "AppCore" / "LocalSettings.swift").read_text()
    line = re.search(r"static let profileNames = \[(.*)\]", swift)
    assert line is not None
    assert tuple(re.findall(r'"([^"]+)"', line.group(1))) == profiles.NAMES
