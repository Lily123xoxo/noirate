"""Config: JSON round trip, strictness about unknown keys, and the digest."""

import json
from pathlib import Path

import pytest

from noirate.config import DEFAULT_PATH, Config, SafetyCap


def test_default_file_loads() -> None:
    config = Config.load()
    assert config == Config.load(DEFAULT_PATH)
    assert config.reference in ("stereo", "mono")
    assert config.safety_cap == SafetyCap(headroom_db=6.0, window_ms=300)


def test_round_trip_through_json() -> None:
    config = Config(
        reference="mono",
        echo_cancellation=False,
        noise_suppression=True,
        stream_delay_ms=45,
        output_gain_db=-3.5,
        safety_cap=SafetyCap(headroom_db=3.0, window_ms=500),
        protect_voice="careful",
    )
    assert Config.from_dict(json.loads(json.dumps(config.to_dict()))) == config


def test_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps(Config(stream_delay_ms=10).to_dict()))
    assert Config.load(path) == Config(stream_delay_ms=10)


@pytest.mark.parametrize(
    "data",
    [
        {"echo_cancelation": True},  # a typo
        {"safety_cap": {"headroom_db": 6.0, "window": 300}},
    ],
)
def test_unknown_keys_are_rejected(data: dict) -> None:
    with pytest.raises(ValueError, match="Unknown setting"):
        Config.from_dict(data)


@pytest.mark.parametrize(
    "data",
    [
        {"reference": "left"},
        {"echo_cancellation": "yes"},
        {"stream_delay_ms": 4.5},
        {"output_gain_db": "loud"},
        {"safety_cap": {"window_ms": 0}},
        {"protect_voice": True},
        {"protect_voice": "on"},
    ],
)
def test_bad_values_are_rejected(data: dict) -> None:
    with pytest.raises(ValueError):
        Config.from_dict(data)


def test_load_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"noise": true}')
    with pytest.raises(ValueError, match="bad.json"):
        Config.load(path)


def test_digest_is_short_stable_and_follows_settings() -> None:
    a = Config.from_dict({"output_gain_db": 0, "safety_cap": {"headroom_db": 6}})
    b = Config.from_dict({"safety_cap": {"window_ms": 300, "headroom_db": 6.0}})
    assert a == b
    assert a.digest() == b.digest()
    assert len(a.digest()) == 10
    assert Config(noise_suppression=True).digest() != a.digest()
    # Pinned so an accidental change to the digest recipe shows up: results files use it.
    assert Config().digest() == "3e7d7efd42"


def test_protect_voice_is_written_only_when_on() -> None:
    """So configs from before the setting keep their digests (results files use them)."""
    assert "protect_voice" not in Config().to_dict()
    assert Config.from_dict({"protect_voice": "off"}).digest() == Config().digest()
    assert Config(protect_voice="careful").to_dict()["protect_voice"] == "careful"
    assert Config(protect_voice="careful").digest() != Config().digest()
    assert Config(protect_voice="careful").digest() != Config(protect_voice="eager").digest()
