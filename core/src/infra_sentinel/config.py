"""Configuration: SENTINEL_* settings, validated before anything starts.

Sources, highest priority first: explicit overrides (tests, CLI), SENTINEL_* environment variables, then the env file.
The env file is the `--env-file` argument, else the path in SENTINEL_ENV_FILE, else (only when running from a source
checkout) `.env` at the checkout root. Unknown or non-SENTINEL_ keys in the env file are rejected, so a typo or a
settings file copied from another application fails loudly. Error messages name the setting, never its value.

Implicit default paths (`.env` and `data/` at the checkout root) exist only in a source checkout. An installed package
has none: SENTINEL_DATA_DIR must be set. In production both the data directory and the settings file location must be
given explicitly, even in a checkout.
"""

from __future__ import annotations

import ipaddress
import os
import pathlib
import stat
import urllib.parse
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

if TYPE_CHECKING:
    from infra_sentinel.checks import Allowlist

ENV_FILE_VAR = "SENTINEL_ENV_FILE"
ENV_PREFIX = "SENTINEL_"

EnvFileSource = Literal["argument", "SENTINEL_ENV_FILE", "checkout default", "none"]


def detect_checkout(config_file: pathlib.Path) -> pathlib.Path | None:
    """The checkout root if this module runs from a source checkout (`<root>/core/src/infra_sentinel/`), otherwise
    None (for example, installed into site-packages). The root's own name does not matter."""
    parents = config_file.resolve().parents
    if len(parents) < 4:
        return None
    package, src, core, root = parents[0], parents[1], parents[2], parents[3]
    layout_ok = (package.name, src.name, core.name) == ("infra_sentinel", "src", "core")
    return root if layout_ok and (core / "pyproject.toml").is_file() else None


SENTINEL_DIR = detect_checkout(pathlib.Path(__file__))
DEFAULT_ENV_FILE = SENTINEL_DIR / ".env" if SENTINEL_DIR else None
DEFAULT_DATA_DIR = SENTINEL_DIR / "data" if SENTINEL_DIR else None

LAN_WARNING = (
    "listening on a non-loopback address over plain HTTP. This is the temporary, development-only decision D-S4 "
    "(see docs/adr/0004-auth-and-lan-transport.md): bearer tokens can be read by anyone able to capture "
    "traffic on this network. Never expose this port to the internet."
)


class ConfigError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="forbid", frozen=True, validate_default=True)

    environment: Literal["development", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8710, ge=1024, le=65535)
    allow_lan: bool = False
    # The default is looked up when Settings is created: a source checkout's data/, otherwise none (required).
    data_dir: pathlib.Path | None = Field(default_factory=lambda: DEFAULT_DATA_DIR)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    device_poll_after_s: int = Field(default=15, ge=5, le=300)
    device_stale_after_s: int = Field(default=60, ge=10, le=3600)
    # Host monitoring (S1). The Node Agent reports every 30 s by default.
    host_stale_after_s: int = Field(default=75, ge=20, le=3600)
    host_offline_after_s: int = Field(default=120, ge=30, le=86400)
    evaluate_every_s: int = Field(default=10, ge=2, le=300)
    metrics_retention_days: int = Field(default=7, ge=1, le=90)
    events_retention_days: int = Field(default=90, ge=7, le=3650)
    # Service checks (S2). Only these targets may be checked: IP addresses, CIDR ranges or exact host names, comma
    # separated. Loopback only by default, so nothing is probed until targets are listed explicitly.
    check_allowlist: str = "127.0.0.1,::1"
    check_concurrency: int = Field(default=8, ge=1, le=32)
    # Incident rules (S3, ADR-0011): how long a condition must last before an incident opens, how long a resource
    # must stay healthy before it resolves, and how soon a returning condition reopens the same incident.
    incident_critical_after_s: int = Field(default=60, ge=0, le=86400)
    incident_warning_after_s: int = Field(default=300, ge=0, le=86400)
    incident_no_data_after_s: int = Field(default=600, ge=60, le=86400)
    incident_resolve_after_s: int = Field(default=120, ge=0, le=86400)
    incident_reopen_within_s: int = Field(default=900, ge=0, le=86400)
    # Notifications (S3). Cooldown defers repeat messages about one incident; reminders repeat for unacknowledged
    # CRITICAL incidents (0 = off); quiet hours (local time, HH:MM-HH:MM, empty = none) defer WARNING messages.
    notify_cooldown_s: int = Field(default=900, ge=0, le=86400)
    notify_remind_every_s: int = Field(default=3600, ge=0, le=86400)
    notify_quiet_hours: str = ""
    # Backups (S5): how many to keep; older ones are deleted by the hourly retention job and after each new backup.
    backup_keep: int = Field(default=30, ge=3, le=1000)
    # Trends and forecasts (S8, ADR-0018): hourly rollups are kept trend_retention_days; a forecast reaching a
    # resource's critical level within forecast_warn_days opens a WARNING incident, one reaching any level within
    # forecast_watch_days is shown as "watch"; forecasts are fitted on the last forecast_window_days.
    trend_retention_days: int = Field(default=180, ge=14, le=1825)
    forecast_warn_days: int = Field(default=7, ge=1, le=60)
    forecast_watch_days: int = Field(default=30, ge=7, le=365)
    forecast_window_days: int = Field(default=14, ge=3, le=90)
    # AI diagnostics (S7, ADR-0015): off by default and never in the monitoring path. The key lives in a mode-600
    # file named here, never in this settings file. ai_base_url allows an OpenAI-compatible endpoint (and tests).
    ai_enabled: bool = False
    ai_provider: Literal["openai"] = "openai"
    ai_model: str = Field(default="gpt-5.5", pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    ai_key_file: pathlib.Path | None = None
    ai_base_url: str = Field(default="https://api.openai.com/v1", pattern=r"^https?://[^\s?#]+$")
    ai_timeout_s: int = Field(default=120, ge=5, le=600)
    ai_daily_limit: int = Field(default=200, ge=1, le=10000)
    # The board's spoken alerts (ADR-0021) use the same provider and key: speech model, voice and persona. Default:
    # `onyx` as a calm British AI butler ("butler": its delivery and its wording); "announcer" is a plain
    # public-announcement style (it pairs well with the voice `alloy`).
    voice_model: str = Field(default="gpt-4o-mini-tts", pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    voice_name: str = Field(default="onyx", pattern=r"^[a-z]{1,32}$")
    voice_persona: Literal["butler", "announcer"] = "butler"

    @field_validator("host")
    @classmethod
    def _host_is_ip(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise ValueError("must be an IP address literal such as 127.0.0.1 (host names are not accepted)") from None
        return value

    @field_validator("check_allowlist")
    @classmethod
    def _allowlist_valid(cls, value: str) -> str:
        from infra_sentinel.checks import Allowlist, CheckConfigError

        try:
            Allowlist(value.split(","))
        except CheckConfigError:
            # Name the rule, not the offending entry (configuration errors never echo values).
            raise ValueError("every entry must be an IP address, a CIDR range or a host name") from None
        return value

    @field_validator("notify_quiet_hours")
    @classmethod
    def _quiet_hours_valid(cls, value: str) -> str:
        from infra_sentinel.notify import parse_quiet_hours

        try:
            parse_quiet_hours(value)
        except ValueError:
            raise ValueError("must be empty or a local time range HH:MM-HH:MM, for example 22:00-07:00") from None
        return value

    @field_validator("notify_remind_every_s")
    @classmethod
    def _remind_every_valid(cls, value: int) -> int:
        if 0 < value < 300:
            raise ValueError("must be 0 (no reminders) or at least 300 seconds")
        return value

    @field_validator("data_dir")
    @classmethod
    def _data_dir_usable(cls, value: pathlib.Path | None) -> pathlib.Path:
        if value is None:
            raise ValueError("must be set: this is not a source checkout, so there is no default data directory")
        if not value.is_absolute():
            raise ValueError("must be an absolute path")
        return value

    @model_validator(mode="after")
    def _cross_checks(self) -> Settings:
        if not self.is_loopback and not self.allow_lan:
            raise ValueError(
                "SENTINEL_HOST is not a loopback address. Listening on the LAN must be enabled explicitly with "
                "SENTINEL_ALLOW_LAN=true (plain HTTP; see ADR-0004)."
            )
        if self.device_stale_after_s < 2 * self.device_poll_after_s:
            raise ValueError("SENTINEL_DEVICE_STALE_AFTER_S must be at least twice SENTINEL_DEVICE_POLL_AFTER_S")
        if self.host_offline_after_s < self.host_stale_after_s:
            raise ValueError("SENTINEL_HOST_OFFLINE_AFTER_S must not be shorter than SENTINEL_HOST_STALE_AFTER_S")
        if self.forecast_watch_days < self.forecast_warn_days:
            raise ValueError("SENTINEL_FORECAST_WATCH_DAYS must not be shorter than SENTINEL_FORECAST_WARN_DAYS")
        if self.ai_enabled and self.ai_key_file is None:
            raise ValueError("SENTINEL_AI_ENABLED needs SENTINEL_AI_KEY_FILE (a mode-600 file holding the API key)")
        ai_url = urllib.parse.urlsplit(self.ai_base_url)
        if ai_url.scheme == "http" and ai_url.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(
                "SENTINEL_AI_BASE_URL must use https:// (plain http:// only on loopback): it carries the key"
            )
        if self.environment == "production" and "data_dir" not in self.model_fields_set:
            raise ValueError(
                "SENTINEL_DATA_DIR must be set explicitly in production "
                "(the source-checkout default is for development)"
            )
        return self

    @property
    def is_loopback(self) -> bool:
        return ipaddress.ip_address(self.host).is_loopback

    @property
    def allowlist(self) -> Allowlist:
        from infra_sentinel.checks import Allowlist

        return Allowlist(self.check_allowlist.split(","))

    @property
    def data_path(self) -> pathlib.Path:
        if self.data_dir is None:  # unreachable once validated; keeps the type precise
            raise ValueError("SENTINEL_DATA_DIR is not set")
        return self.data_dir

    @property
    def db_path(self) -> pathlib.Path:
        return self.data_path / "sentinel.sqlite3"

    @property
    def backups_dir(self) -> pathlib.Path:
        return self.data_path / "backups"

    def public_view(self) -> dict[str, str]:
        """Every setting as text for display, with secret values masked."""
        view: dict[str, str] = {}
        for name in type(self).model_fields:
            value = getattr(self, name)
            view[ENV_PREFIX + name.upper()] = "********" if isinstance(value, SecretStr) else str(value)
        return view


@dataclass(frozen=True)
class LoadedSettings:
    settings: Settings
    env_file: pathlib.Path | None
    env_file_found: bool
    env_file_source: EnvFileSource = "none"
    warnings: list[str] = field(default_factory=list)


def resolve_env_file(explicit: pathlib.Path | None = None) -> tuple[pathlib.Path | None, EnvFileSource]:
    """Which settings file to read, and why: the argument, SENTINEL_ENV_FILE, the checkout default, or none."""
    if explicit is not None:
        return explicit, "argument"
    from_env = os.environ.get(ENV_FILE_VAR)
    if from_env:
        return pathlib.Path(from_env), "SENTINEL_ENV_FILE"
    if DEFAULT_ENV_FILE is not None:
        return DEFAULT_ENV_FILE, "checkout default"
    return None, "none"


def load_settings(env_file: pathlib.Path | None = None, **overrides: Any) -> LoadedSettings:
    path, source = resolve_env_file(env_file)
    found = path is not None and path.is_file()
    if found and path is not None:
        _require_readable(path)
    try:
        # `_env_file` is pydantic-settings' documented per-instance env file argument; mypy can't see it without the
        # pydantic plugin, which the standalone mypy run doesn't load.
        settings = Settings(_env_file=path if found else None, **overrides)  # type: ignore[call-arg]
    except ValidationError as e:
        raise ConfigError([_describe(err) for err in e.errors()]) from None
    except OSError as e:  # the file changed between the check and the read
        raise ConfigError([_unreadable(path, e)]) from None
    warnings: list[str] = []
    if found and path is not None:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            message = f"{path} is accessible to other users (mode {oct(mode)}); run: chmod 600 {path}"
            if settings.environment == "production":
                raise ConfigError([message])
            warnings.append(message)
    if settings.environment == "production" and source == "checkout default" and found:
        raise ConfigError(
            [
                "in production, name the settings file explicitly with SENTINEL_ENV_FILE or --env-file "
                "(the .env default is for development)"
            ]
        )
    if not settings.is_loopback:
        warnings.append(LAN_WARNING)
    return LoadedSettings(settings, path, found, source, warnings)


def _require_readable(path: pathlib.Path) -> None:
    try:
        with path.open("rb"):
            pass
    except OSError as e:
        raise ConfigError([_unreadable(path, e)]) from None


def _unreadable(path: pathlib.Path | None, error: OSError) -> str:
    return f"cannot read settings file {path}: {error.strerror or type(error).__name__}"


def _describe(err: Any) -> str:
    """One validation error as text: the setting name and the problem, never the offending value."""
    loc = [str(part) for part in err.get("loc", ())]
    message = str(err.get("msg", "invalid value")).removeprefix("Value error, ")
    if not loc:
        return message
    name = loc[0]
    if name in Settings.model_fields:
        return f"{ENV_PREFIX}{name.upper()}: {message}"
    if err.get("type") == "extra_forbidden":
        if name.upper().startswith(ENV_PREFIX):
            return f"{name.upper()}: unknown Sentinel setting (check the spelling against .env.example)"
        return f"{name.upper()}: not a Sentinel setting (only {ENV_PREFIX}* keys belong in this file)"
    return f"{name.upper()}: {message}"
