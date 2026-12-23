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
    keep_weeks: int = 0  # also the last archive of this many weeks
    keep_months: int = 0  # and of this many months
    exclude: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)  # containers this one needs, such as its database
    pre_backup: str = ""  # bash command run before anything of the app is copied or stopped, e.g. a database dump


KEEP_KEYS = {"keep_days": int, "keep_weeks": int, "keep_months": int}
APP_KEYS = {"backup": bool, "stop_timeout": int, "force_start": bool, "exclude": list, "depends_on": list,
            "pre_backup": str, **KEEP_KEYS}
SECTIONS = {"defaults": {"stop_timeout": int, **KEEP_KEYS}, "flash": KEEP_KEYS, "gatus": {"url": str, "token": str},
            "check": {"enabled": bool, "max_gb": int}}


def load(path):
    return parse(path.read_text(), path)


def parse(text, source):
    """Parse and validate. Anything unexpected is an error: a typo must not silently change what is backed up."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: {e}") from e
    unknown = set(data) - {*SECTIONS, "apps"}
    if unknown:
        raise ConfigError(f"{source}: unknown section {', '.join(sorted(unknown))}")
    result = {name: data.get(name, {}) for name in (*SECTIONS, "apps")}
    for name, allowed in SECTIONS.items():
        _check(result[name], allowed, f"{source} [{name}]")
    if len(result["gatus"]) == 1:
        raise ConfigError(f"{source} [gatus]: needs both url and token")
    if not isinstance(result["apps"], dict):
        raise ConfigError(f"{source}: 'apps' must be a table")
    for name, values in result["apps"].items():
        _check(values, APP_KEYS, f"{source} [apps.{name}]")
    return result


def _check(values, allowed, where):
    if not isinstance(values, dict):
        raise ConfigError(f"{where}: must be a table")
    for key, value in values.items():
        if key not in allowed:
            raise ConfigError(f"{where}: unknown setting '{key}'")
        if type(value) is not allowed[key]:
            raise ConfigError(f"{where}: '{key}' must be {allowed[key].__name__}")
        if allowed[key] is int and value < 0:
            raise ConfigError(f"{where}: '{key}' can't be negative")
        if allowed[key] is list and not all(isinstance(v, str) and v for v in value):
            raise ConfigError(f"{where}: '{key}' must be a list of non-empty strings")


def default_settings(config, keep_days=None):
    """-y > [defaults] > built-in"""
    values = dict(config["defaults"])
    if keep_days is not None:
        values["keep_days"] = keep_days
    return Settings(**values)


def flash_settings(config, keep_days=None):
    return Settings(**{**vars(default_settings(config, keep_days)), **config["flash"]})


def settings_for(name, config, presets, keep_days=None):
    """The app's own settings win over the defaults. An [apps.X] table replaces the preset for X, even if empty."""
    own = config["apps"].get(name, presets["apps"].get(name, {}))
    return Settings(**{**vars(default_settings(config, keep_days)), **own})
