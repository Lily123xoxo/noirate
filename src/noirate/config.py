"""Pipeline settings: everything that changes the sound, in one value.

A `Config` is what gets compared in a sweep and recorded next to every score, so it
must round-trip through JSON exactly and have a stable short identifier.
"""

import hashlib
import json
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

from noirate import paths

# Shipped inside the package (configs/default.json links to it); NOIRATE_CONFIG moves it.
DEFAULT_PATH = paths.default_config()


class ConfigError(ValueError):
    """A config that cannot be used: an unknown key, or a value of the wrong kind."""


def _number(value: Any, name: str) -> float:
    """A JSON number as a float, so 6 and 6.0 give the same config and the same digest."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number, not {value!r}.")
    return float(value)


def _integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be a whole number, not {value!r}.")
    return value


def _check_keys(data: Any, allowed: set[str], where: str) -> None:
    if not isinstance(data, dict):
        raise ConfigError(f"{where} must be a JSON object, not {data!r}.")
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(
            f"Unknown setting(s) in {where}: {', '.join(unknown)}. "
            f"Known settings are: {', '.join(sorted(allowed))}. Check the spelling."
        )


@dataclass(frozen=True)
class SafetyCap:
    """Output may be at most `headroom_db` over the loudest the raw microphone has
    been in the last `window_ms`. See the safety rules in DESIGN.md."""

    headroom_db: float = 6.0
    window_ms: int = 300

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SafetyCap":
        """Builds the cap from parsed JSON; unknown keys are an error, missing ones default."""
        _check_keys(data, {f.name for f in fields(cls)}, "safety_cap")
        default = cls()
        headroom = _number(data.get("headroom_db", default.headroom_db), "safety_cap.headroom_db")
        window = _integer(data.get("window_ms", default.window_ms), "safety_cap.window_ms")
        if headroom < 0:
            raise ConfigError("safety_cap.headroom_db must be 0 or more.")
        if window < 10:
            raise ConfigError("safety_cap.window_ms must be at least 10 (one block).")
        return cls(headroom_db=headroom, window_ms=window)

    def to_dict(self) -> dict[str, Any]:
        return {"headroom_db": self.headroom_db, "window_ms": self.window_ms}


@dataclass(frozen=True)
class Config:
    """Every setting of the pipeline. Field meanings are in `Pipeline`."""

    reference: Literal["stereo", "mono"] = "stereo"
    echo_cancellation: bool = True
    high_pass_filter: bool = True
    noise_suppression: bool = False
    auto_gain_control: bool = False
    stream_delay_ms: int | None = None
    output_gain_db: float = 0.0
    safety_cap: SafetyCap = field(default_factory=SafetyCap)
    protect_voice: Literal["off", "careful", "eager"] = "off"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        """Builds a config from parsed JSON. Unknown keys are an error, so a typo in a
        config file cannot silently fall back to a default. Missing keys take the
        defaults above."""
        _check_keys(data, {f.name for f in fields(cls)}, "the config")
        default = cls()

        reference = data.get("reference", default.reference)
        if reference not in ("stereo", "mono"):
            raise ConfigError(f'reference must be "stereo" or "mono", not {reference!r}.')

        switches = {}
        for name in (
            "echo_cancellation",
            "high_pass_filter",
            "noise_suppression",
            "auto_gain_control",
        ):
            value = data.get(name, getattr(default, name))
            if not isinstance(value, bool):
                raise ConfigError(f"{name} must be true or false, not {value!r}.")
            switches[name] = value

        delay = data.get("stream_delay_ms", default.stream_delay_ms)
        if delay is not None:
            delay = _integer(delay, "stream_delay_ms")
            if delay < 0:
                raise ConfigError("stream_delay_ms must be 0 or more, or null.")

        protect = data.get("protect_voice", default.protect_voice)
        if protect not in ("off", "careful", "eager"):
            raise ConfigError(
                f'protect_voice must be "off", "careful" or "eager", not {protect!r}.'
            )

        gain = _number(data.get("output_gain_db", default.output_gain_db), "output_gain_db")
        cap = data.get("safety_cap")
        safety_cap = default.safety_cap if cap is None else SafetyCap.from_dict(cap)

        return cls(
            reference=reference,
            stream_delay_ms=delay,
            output_gain_db=gain,
            safety_cap=safety_cap,
            protect_voice=protect,
            **switches,
        )

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON-ready values; `Config.from_dict(c.to_dict()) == c`.

        `protect_voice` is written only when it is not "off", so every config from before
        it existed keeps its digest (results files and replay file names use it).
        """
        data = {
            "reference": self.reference,
            "echo_cancellation": self.echo_cancellation,
            "high_pass_filter": self.high_pass_filter,
            "noise_suppression": self.noise_suppression,
            "auto_gain_control": self.auto_gain_control,
            "stream_delay_ms": self.stream_delay_ms,
            "output_gain_db": self.output_gain_db,
            "safety_cap": self.safety_cap.to_dict(),
        }
        if self.protect_voice != "off":
            data["protect_voice"] = self.protect_voice
        return data

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "Config":
        """Reads a config file. Errors name the file so the message says what to fix."""
        try:
            data = json.loads(Path(path).read_text())
        except FileNotFoundError:
            raise FileNotFoundError(f"No config file at {path}.") from None
        except json.JSONDecodeError as error:
            raise ConfigError(f"{path} is not valid JSON: {error}.") from None
        try:
            return cls.from_dict(data)
        except ValueError as error:
            raise ConfigError(f"{path}: {error}") from None

    def digest(self) -> str:
        """A short stable identifier of the settings, for results and file names.

        The first 10 hex digits of a SHA-256 over the settings as sorted, compact JSON:
        equal settings give equal digests regardless of key order or 6 versus 6.0.
        """
        text = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()[:10]
