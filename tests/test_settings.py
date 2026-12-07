"""The local settings file, data/settings.json: missing means saving sound is off; it can
turn saving on or leave it off; anything else is an error saying what to fix. Every
test reads a temporary file (see `settings_file` in conftest), never the real one."""

import json
from pathlib import Path

import pytest

from noirate import profiles, settings
from noirate.settings import Settings, SettingsError


def write(path: Path, data: object) -> None:
    path.write_text(json.dumps(data))


def test_no_file_means_saving_sound_is_off(settings_file: Path) -> None:
    assert not settings_file.exists()
    assert settings.load() == Settings(save_clips=False)


def test_the_default_is_off() -> None:
    assert Settings().save_clips is False


def test_the_file_turns_saving_on(settings_file: Path) -> None:
    write(settings_file, {"save_clips": True})
    assert settings.load().save_clips is True


def test_the_file_can_leave_saving_off(settings_file: Path) -> None:
    write(settings_file, {"save_clips": False})
    assert settings.load().save_clips is False


def test_an_empty_object_means_the_defaults(settings_file: Path) -> None:
    write(settings_file, {})
    assert settings.load() == Settings()


def test_an_unknown_key_is_an_error(settings_file: Path) -> None:
    write(settings_file, {"save_clip": True})
    with pytest.raises(SettingsError) as error:
        settings.load()
    assert str(error.value) == (
        f"Unknown setting(s) in {settings_file}: save_clip. Known settings are: profile, "
        "save_clips. Check the spelling."
    )


@pytest.mark.parametrize("value", ["true", 1, None, [True]])
def test_a_value_that_is_not_true_or_false_is_an_error(settings_file: Path, value) -> None:
    write(settings_file, {"save_clips": value})
    with pytest.raises(SettingsError, match="save_clips in .* must be true or false, not"):
        settings.load()


def test_not_an_object_is_an_error(settings_file: Path) -> None:
    write(settings_file, [True])
    with pytest.raises(SettingsError, match=r'must be a JSON object, like \{"save_clips": true\}'):
        settings.load()


def test_broken_json_is_an_error_saying_what_to_do(settings_file: Path) -> None:
    settings_file.write_text('{"save_clips": tru')
    with pytest.raises(SettingsError, match="is not valid JSON.*delete it to keep numbers only"):
        settings.load()


def test_another_path_can_be_given(tmp_path: Path) -> None:
    path = tmp_path / "elsewhere.json"
    write(path, {"save_clips": True})
    assert settings.load(path).save_clips is True


def test_the_real_file_is_in_the_ignored_data_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the file really is (the fixture moves it for tests): data/ in the repository
    folder, which git ignores, so a person's own choice is never published. Only the path
    is looked at; the real file is not read."""
    monkeypatch.undo()
    repo = Path(settings.__file__).resolve().parents[2]
    assert settings.PATH == repo / "data" / "settings.json"
    assert "data/" in (repo / ".gitignore").read_text().splitlines()


# ------------------------------------------------------------------------------ profile


def test_no_file_means_the_standard_profile(settings_file: Path) -> None:
    assert settings.load().profile == "standard"


def test_the_file_chooses_a_profile(settings_file: Path) -> None:
    write(settings_file, {"profile": "protect-voice-careful"})
    assert settings.load() == Settings(save_clips=False, profile="protect-voice-careful")


@pytest.mark.parametrize("value", ["loud", "Standard", 1, None, ["standard"]])
def test_an_unknown_profile_is_an_error_listing_the_real_ones(settings_file: Path, value) -> None:
    write(settings_file, {"profile": value})
    with pytest.raises(SettingsError) as error:
        settings.load()
    assert str(error.value) == (
        f"profile in {settings_file} must be the name of a profile, not {json.dumps(value)}. "
        "The profiles are: standard, protect-voice-careful and protect-voice-eager."
    )


def test_saving_a_profile_creates_the_file(tmp_path: Path) -> None:
    path = tmp_path / "new" / "settings.json"
    settings.save_profile("protect-voice-eager", path)
    assert json.loads(path.read_text()) == {"profile": "protect-voice-eager"}
    assert settings.load(path).save_clips is False  # saving sound stays off


def test_saving_a_profile_keeps_save_clips(settings_file: Path) -> None:
    write(settings_file, {"save_clips": True})
    settings.save_profile("protect-voice-careful")
    assert json.loads(settings_file.read_text()) == {
        "save_clips": True,
        "profile": "protect-voice-careful",
    }
    settings.save_profile("standard")
    assert settings.load() == Settings(save_clips=True, profile="standard")


def test_turning_save_clips_on_or_off_keeps_the_profile(settings_file: Path) -> None:
    """The other way round: a person edits save_clips by hand in a file that already has
    a profile, as the README says; the profile stays chosen."""
    settings.save_profile("protect-voice-eager")
    data = json.loads(settings_file.read_text())
    write(settings_file, data | {"save_clips": True})
    assert settings.load() == Settings(save_clips=True, profile="protect-voice-eager")
    write(settings_file, data | {"save_clips": False})
    assert settings.load() == Settings(save_clips=False, profile="protect-voice-eager")


def test_saving_an_unknown_profile_writes_nothing(settings_file: Path) -> None:
    with pytest.raises(profiles.UnknownProfile):
        settings.save_profile("loud")
    assert not settings_file.exists()


def test_a_broken_file_is_reported_not_overwritten(settings_file: Path) -> None:
    settings_file.write_text('{"save_clips": tru')
    with pytest.raises(SettingsError, match="is not valid JSON"):
        settings.save_profile("protect-voice-careful")
    assert settings_file.read_text() == '{"save_clips": tru'
    assert not settings_file.with_name("settings.json.partial").exists()
