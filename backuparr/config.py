"""backuparr.toml and presets.toml: reading, checking, and the settings of one app."""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = "backuparr.toml"
PRESETS = Path(__file__).resolve().parent.parent / "presets.toml"


class ConfigError(Exception):
    pass


@dataclass
class Settings:
    backup: bool = True
    stop_timeout: int = 30  # seconds before docker kills it; 0 = don't stop the container
    force_start: bool = False  # start it afterwards even if it wasn't running
    keep_days: int = 3
    exclude: list[str] = field(default_factory=list)


APP_KEYS = {"backup": bool, "stop_timeout": int, "force_start": bool, "keep_days": int, "exclude": list}
DEFAULT_KEYS = ("stop_timeout", "keep_days")


def load(path):
    return parse(path.read_text(), path)


def parse(text, source):
    """Parse and validate. Anything unexpected is an error: a typo must not silently change what is backed up."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: {e}") from e
    unknown = set(data) - {"defaults", "apps"}
    if unknown:
        raise ConfigError(f"{source}: unknown section {', '.join(sorted(unknown))}")
    defaults, apps = data.get("defaults", {}), data.get("apps", {})
    if not isinstance(defaults, dict) or not isinstance(apps, dict):
        raise ConfigError(f"{source}: 'defaults' and 'apps' must be tables")
    _check(defaults, DEFAULT_KEYS, f"{source} [defaults]")
    for name, values in apps.items():
        if not isinstance(values, dict):
            raise ConfigError(f"{source}: apps.{name} must be a table")
        _check(values, APP_KEYS, f"{source} [apps.{name}]")
    return {"defaults": defaults, "apps": apps}


def _check(values, allowed, where):
    for key, value in values.items():
        if key not in allowed:
            raise ConfigError(f"{where}: unknown setting '{key}'")
        if type(value) is not APP_KEYS[key]:
            raise ConfigError(f"{where}: '{key}' must be {APP_KEYS[key].__name__}")
        if APP_KEYS[key] is int and value < 0:
            raise ConfigError(f"{where}: '{key}' can't be negative")
        if key == "exclude" and not all(isinstance(v, str) and v for v in value):
            raise ConfigError(f"{where}: 'exclude' must be a list of non-empty strings")


def default_settings(config, keep_days=None):
    """-y > [defaults] > built-in"""
    values = dict(config["defaults"])
    if keep_days is not None:
        values["keep_days"] = keep_days
    return Settings(**values)


def settings_for(name, config, presets, keep_days=None):
    """The app's own settings win over the defaults. An [apps.X] table replaces the preset for X, even if empty."""
    own = config["apps"].get(name, presets["apps"].get(name, {}))
    return Settings(**{**vars(default_settings(config, keep_days)), **own})
