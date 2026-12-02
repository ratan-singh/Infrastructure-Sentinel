"""Configuration loading and validation (ADR-0002, ADR-0004)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

import infra_sentinel.config as config
from infra_sentinel.config import (
    DEFAULT_DATA_DIR,
    DEFAULT_ENV_FILE,
    SENTINEL_DIR,
    ConfigError,
    Settings,
    detect_checkout,
    load_settings,
    resolve_env_file,
)


def _env_file(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / "sentinel.env"
    path.write_text(text)
    path.chmod(mode)
    return path


def test_defaults(tmp_path: Path) -> None:
    loaded = load_settings(tmp_path / "absent.env")
    s = loaded.settings
    assert (s.environment, s.host, s.port, s.allow_lan) == ("development", "127.0.0.1", 8710, False)
    assert s.log_level == "INFO"
    assert DEFAULT_DATA_DIR is not None and s.db_path == DEFAULT_DATA_DIR / "sentinel.sqlite3"
    assert (s.device_poll_after_s, s.device_stale_after_s) == (15, 60)
    assert not loaded.env_file_found and loaded.warnings == []


def test_default_env_file_is_sentinels_own() -> None:
    # The tests run from a source checkout, whatever its directory is called.
    assert SENTINEL_DIR is not None
    assert (SENTINEL_DIR / "core" / "pyproject.toml").is_file() and (SENTINEL_DIR / "agent").is_dir()
    assert DEFAULT_ENV_FILE == SENTINEL_DIR / ".env"
    assert DEFAULT_DATA_DIR == SENTINEL_DIR / "data"


# --- F6: implicit paths only in a source checkout; explicit paths in production -----------------------------------


def _fake_module(root: Path, *parts: str, pyproject: bool) -> Path:
    module = root.joinpath(*parts, "config.py")
    module.parent.mkdir(parents=True)
    module.write_text("")
    if pyproject:
        (module.parents[2] / "pyproject.toml").write_text("")
    return module


def test_detect_checkout(tmp_path: Path) -> None:
    checkout = _fake_module(tmp_path / "a", "infra-sentinel", "core", "src", "infra_sentinel", pyproject=True)
    assert detect_checkout(checkout) == (tmp_path / "a" / "infra-sentinel").resolve()
    no_project = _fake_module(tmp_path / "b", "infra-sentinel", "core", "src", "infra_sentinel", pyproject=False)
    assert detect_checkout(no_project) is None
    installed = _fake_module(
        tmp_path / "c", "venv", "lib", "python3.12", "site-packages", "infra_sentinel", pyproject=False
    )
    assert detect_checkout(installed) is None
    assert detect_checkout(Path("/config.py")) is None


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Behave like an installed package: no source checkout, so no implicit paths."""
    monkeypatch.setattr(config, "DEFAULT_ENV_FILE", None)
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", None)


@pytest.mark.usefixtures("installed")
def test_installed_package_requires_a_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_env_file() == (None, "none")
    with pytest.raises(ConfigError) as err:
        load_settings()
    assert err.value.problems == [
        "SENTINEL_DATA_DIR: must be set: this is not a source checkout, so there is no default data directory"
    ]
    monkeypatch.setenv("SENTINEL_DATA_DIR", str(tmp_path / "data"))
    loaded = load_settings()
    assert loaded.settings.db_path == tmp_path / "data" / "sentinel.sqlite3"
    assert (loaded.env_file, loaded.env_file_found, loaded.env_file_source) == (None, False, "none")


def test_production_requires_an_explicit_data_dir(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="SENTINEL_DATA_DIR must be set explicitly in production"):
        load_settings(_env_file(tmp_path, "SENTINEL_ENVIRONMENT=production\n"))
    loaded = load_settings(_env_file(tmp_path, f"SENTINEL_ENVIRONMENT=production\nSENTINEL_DATA_DIR={tmp_path}\n"))
    assert loaded.settings.environment == "production" and loaded.settings.data_path == tmp_path


def test_production_refuses_the_implicit_checkout_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _env_file(tmp_path, f"SENTINEL_ENVIRONMENT=production\nSENTINEL_DATA_DIR={tmp_path}\n")
    monkeypatch.setattr(config, "DEFAULT_ENV_FILE", path)
    with pytest.raises(ConfigError, match="name the settings file explicitly"):
        load_settings()
    assert load_settings(path).env_file_source == "argument"
    monkeypatch.setenv("SENTINEL_ENV_FILE", str(path))
    assert load_settings().env_file_source == "SENTINEL_ENV_FILE"


# --- F4: an unreadable settings file is a configuration error, not a crash ----------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode-000 file")
def test_unreadable_env_file_is_a_config_error(tmp_path: Path) -> None:
    path = _env_file(tmp_path, "SENTINEL_PORT=8799\n", mode=0o000)
    try:
        with pytest.raises(ConfigError) as err:
            load_settings(path)
    finally:
        path.chmod(0o600)
    assert err.value.problems == [f"cannot read settings file {path}: Permission denied"]


def test_never_reads_a_dotenv_from_the_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Simulates running from another directory whose .env belongs to some other application.
    (tmp_path / ".env").write_text("SENTINEL_PORT=9999\nOPENAI_API_KEY=sk-not-for-sentinel\n")
    monkeypatch.chdir(tmp_path)
    loaded = load_settings(tmp_path / "sentinel" / ".env")
    assert loaded.settings.port == 8710
    assert "OPENAI_API_KEY" not in os.environ


def test_env_file_is_used(tmp_path: Path) -> None:
    loaded = load_settings(_env_file(tmp_path, "SENTINEL_PORT=8799\nSENTINEL_LOG_LEVEL=DEBUG\n"))
    assert loaded.env_file_found and loaded.settings.port == 8799 and loaded.settings.log_level == "DEBUG"


def test_environment_variable_beats_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTINEL_PORT", "8798")
    assert load_settings(_env_file(tmp_path, "SENTINEL_PORT=8799\n")).settings.port == 8798


def test_env_file_location_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _env_file(tmp_path, "SENTINEL_PORT=8797\n")
    monkeypatch.setenv("SENTINEL_ENV_FILE", str(path))
    assert resolve_env_file() == (path, "SENTINEL_ENV_FILE")
    assert load_settings().settings.port == 8797


@pytest.mark.parametrize(
    ("line", "setting"),
    [
        ("SENTINEL_PORT=80", "SENTINEL_PORT"),
        ("SENTINEL_PORT=70000", "SENTINEL_PORT"),
        ("SENTINEL_PORT=eighty", "SENTINEL_PORT"),
        ("SENTINEL_HOST=lab-pi.local", "SENTINEL_HOST"),
        ("SENTINEL_DATA_DIR=relative/dir", "SENTINEL_DATA_DIR"),
        ("SENTINEL_LOG_LEVEL=CHATTY", "SENTINEL_LOG_LEVEL"),
        ("SENTINEL_ENVIRONMENT=staging", "SENTINEL_ENVIRONMENT"),
        ("SENTINEL_PROT=8710", "SENTINEL_PROT"),
        ("OPENAI_API_KEY=sk-test-value-must-not-leak", "OPENAI_API_KEY"),
        # F5: the cross-field LAN check must not echo the address either.
        ("SENTINEL_HOST=0.0.0.0", "SENTINEL_HOST"),
        ("SENTINEL_HOST=198.51.100.172", "SENTINEL_HOST"),
    ],
)
def test_invalid_values_name_the_setting_but_never_echo_the_value(tmp_path: Path, line: str, setting: str) -> None:
    with pytest.raises(ConfigError) as err:
        load_settings(_env_file(tmp_path, line + "\n"))
    text = "\n".join(err.value.problems)
    assert setting in text
    assert line.split("=", 1)[1] not in text


def test_foreign_keys_are_explained(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as err:
        load_settings(_env_file(tmp_path, "OPENAI_API_KEY=x\n"))
    assert err.value.problems == ["OPENAI_API_KEY: not a Sentinel setting (only SENTINEL_* keys belong in this file)"]


def test_lan_needs_explicit_opt_in(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="SENTINEL_ALLOW_LAN=true"):
        load_settings(_env_file(tmp_path, "SENTINEL_HOST=0.0.0.0\n"))
    loaded = load_settings(_env_file(tmp_path, "SENTINEL_HOST=0.0.0.0\nSENTINEL_ALLOW_LAN=true\n"))
    assert not loaded.settings.is_loopback
    assert any("plain HTTP" in w for w in loaded.warnings)


def test_ipv6_loopback_is_loopback(tmp_path: Path) -> None:
    loaded = load_settings(_env_file(tmp_path, "SENTINEL_HOST=::1\n"))
    assert loaded.settings.is_loopback and loaded.warnings == []


def test_stale_window_must_cover_two_polls(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="at least twice"):
        load_settings(_env_file(tmp_path, "SENTINEL_DEVICE_POLL_AFTER_S=30\nSENTINEL_DEVICE_STALE_AFTER_S=50\n"))


def test_shared_env_file_warns_in_development(tmp_path: Path) -> None:
    loaded = load_settings(_env_file(tmp_path, "SENTINEL_PORT=8799\n", mode=0o644))
    assert any("chmod 600" in w for w in loaded.warnings)


def test_shared_env_file_is_refused_in_production(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="chmod 600"):
        load_settings(
            _env_file(tmp_path, f"SENTINEL_ENVIRONMENT=production\nSENTINEL_DATA_DIR={tmp_path}\n", mode=0o644)
        )


def test_public_view_masks_secret_settings() -> None:
    class WithSecret(Settings):
        jenkins_token: SecretStr = SecretStr("")

    view = WithSecret(_env_file=None, jenkins_token=SecretStr("super-secret-value")).public_view()  # type: ignore[call-arg]
    assert view["SENTINEL_JENKINS_TOKEN"] == "********"
    assert "super-secret-value" not in repr(view)


def test_settings_are_immutable(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "absent.env").settings
    with pytest.raises(ValidationError):
        settings.port = 1  # type: ignore[misc]
