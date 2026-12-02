"""The `sentinel` command line, run in-process against temporary settings."""

from __future__ import annotations

import dataclasses
import os
import re
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest

import infra_sentinel.cli as cli
import infra_sentinel.config as config
import infra_sentinel.db.connection as connection
from infra_sentinel.clock import SystemClock
from infra_sentinel.config import LoadedSettings, load_settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.tokens import TokenRepository


@pytest.fixture
def env_args(tmp_path: Path) -> list[str]:
    env = tmp_path / "sentinel.env"
    env.write_text(f"SENTINEL_DATA_DIR={tmp_path / 'data'}\n")
    env.chmod(0o600)
    return ["--env-file", str(env)]


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_check_config(capsys: pytest.CaptureFixture[str], env_args: list[str]) -> None:
    code, out, _ = run(capsys, *env_args, "check-config")
    assert code == 0
    assert "configuration OK" in out and "SENTINEL_PORT=8710" in out and "SENTINEL_HOST=127.0.0.1" in out


def test_check_config_rejects_bad_values(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    env = tmp_path / "bad.env"
    env.write_text("SENTINEL_PORT=80\n")
    env.chmod(0o600)
    code, out, err = run(capsys, "--env-file", str(env), "check-config")
    assert code == 2 and "configuration error" in err and "SENTINEL_PORT" in err and out == ""


def test_db_lifecycle(capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "sentinel.sqlite3"
    code, out, _ = run(capsys, *env_args, "db", "status")
    assert code == 0 and "not created yet" in out and "0009_board_voice, 0010_device_pairing" in out
    assert not db_path.exists()  # status never creates the database
    code, out, _ = run(capsys, *env_args, "db", "migrate")
    assert code == 0 and "backup: none" in out
    assert "migrated schema 0 -> 10: applied 0001_initial, 0002_hosts, 0003_checks, 0004_incidents," in out
    code, out, _ = run(capsys, *env_args, "db", "migrate")
    assert code == 0 and "schema up to date (version 10)" in out
    code, out, _ = run(capsys, *env_args, "db", "status")
    assert "schema version 10 of 10; pending: none" in out
    code, out, _ = run(capsys, *env_args, "db", "backup")
    backup = Path(out.strip().removeprefix("backup written: "))
    assert code == 0 and backup.is_file() and stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_token_lifecycle(capsys: pytest.CaptureFixture[str], env_args: list[str]) -> None:
    run(capsys, *env_args, "db", "migrate")
    code, out, _ = run(capsys, *env_args, "token", "create", "--name", "mosaico", "--scope", "device")
    assert code == 0 and "shown only once" in out
    token = next(line.removeprefix("token: ") for line in out.splitlines() if line.startswith("token: "))
    token_id = out.split()[2]
    code, listing, _ = run(capsys, *env_args, "token", "list")
    assert code == 0 and token_id in listing and "mosaico" in listing and token not in listing
    code, out, _ = run(capsys, *env_args, "token", "revoke", token_id)
    assert code == 0 and f"revoked {token_id}" in out
    assert "no active tokens" in run(capsys, *env_args, "token", "list")[1]
    code, listing, _ = run(capsys, *env_args, "token", "list", "--all")
    assert "revoked" in listing and token not in listing
    code, _, err = run(capsys, *env_args, "token", "revoke", token_id)
    assert code == 1 and "already revoked" in err


def test_token_commands_need_a_migrated_database(capsys: pytest.CaptureFixture[str], env_args: list[str]) -> None:
    code, _, err = run(capsys, *env_args, "token", "create", "--name", "x", "--scope", "admin")
    assert code == 2 and "run `sentinel db migrate` first" in err


@pytest.mark.parametrize("scope", ["agent", "read", "root"])
def test_only_s0_scopes_are_offered(capsys: pytest.CaptureFixture[str], env_args: list[str], scope: str) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([*env_args, "token", "create", "--name", "x", "--scope", scope])
    assert exit_info.value.code == 2


def test_serve_refuses_an_unmigrated_database(
    capsys: pytest.CaptureFixture[str], env_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_start(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("server must not start")

    monkeypatch.setattr("uvicorn.run", must_not_start)
    assert cli.main([*env_args, "serve"]) == 2


def test_serve_migrate_then_start_on_loopback(
    capsys: pytest.CaptureFixture[str], env_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: started.update(kwargs))
    assert cli.main([*env_args, "serve", "--migrate"]) == 0
    assert started["host"] == "127.0.0.1" and started["port"] == 8710
    assert started["server_header"] is False and started["access_log"] is False and started["proxy_headers"] is False


# --- F2: database and OS failures are one-line errors, never tracebacks -------------------------------------------


def _corrupt_database(tmp_path: Path) -> None:
    db = tmp_path / "data" / "sentinel.sqlite3"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"this is not a sqlite database" * 100)


def test_migrate_on_a_corrupted_database_fails_cleanly(
    capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path
) -> None:
    _corrupt_database(tmp_path)
    code, out, err = run(capsys, *env_args, "db", "migrate")
    assert code == 1 and out == ""
    assert err.strip() == "migration failed: file is not a database"


def test_serve_migrate_on_a_corrupted_database_fails_cleanly(
    capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_start(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("server must not start")

    monkeypatch.setattr("uvicorn.run", must_not_start)
    _corrupt_database(tmp_path)
    assert cli.main([*env_args, "serve", "--migrate"]) == 1
    assert '"msg": "migration failed"' in capsys.readouterr().err


def test_migrate_reports_os_errors(
    capsys: pytest.CaptureFixture[str], env_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def disk_full(*args: Any, **kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli, "migrate", disk_full)
    code, _, err = run(capsys, *env_args, "db", "migrate")
    assert code == 1 and err.strip() == "migration failed: [Errno 28] No space left on device"


def test_backup_reports_os_errors(capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path) -> None:
    run(capsys, *env_args, "db", "migrate")
    (tmp_path / "data" / "backups").write_text("a file where the backups folder should be")
    code, _, err = run(capsys, *env_args, "db", "backup")
    assert code == 1 and err.startswith("backup failed: ")


def test_token_commands_report_database_errors(
    capsys: pytest.CaptureFixture[str], env_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(capsys, *env_args, "db", "migrate")

    def collide(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.IntegrityError("UNIQUE constraint failed: api_tokens.id")

    monkeypatch.setattr(TokenRepository, "create", collide)
    code, out, err = run(capsys, *env_args, "token", "create", "--name", "x", "--scope", "device")
    assert code == 1 and out == ""
    assert err.strip() == "database error: UNIQUE constraint failed: api_tokens.id"


def test_too_old_sqlite_is_a_clean_database_error(
    capsys: pytest.CaptureFixture[str], env_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(capsys, *env_args, "db", "migrate")
    monkeypatch.setattr(connection, "MIN_SQLITE_VERSION", (99, 0, 0))
    code, _, err = run(capsys, *env_args, "db", "status")
    assert code == 1 and "is too old; Sentinel needs 3.37 or newer" in err


# --- F4: an unreadable settings file is a configuration error (exit 2) ---------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode-000 file")
def test_unreadable_env_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    env = tmp_path / "locked.env"
    env.write_text("SENTINEL_PORT=8799\n")
    env.chmod(0o000)
    try:
        code, out, err = run(capsys, "--env-file", str(env), "check-config")
    finally:
        env.chmod(0o600)
    assert code == 2 and out == ""
    assert f"cannot read settings file {env}: Permission denied" in err


# --- F6: an installed package has no implicit settings file ---------------------------------------------------------


def test_check_config_without_a_source_checkout(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "DEFAULT_ENV_FILE", None)
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", None)
    code, _, err = run(capsys, "check-config")
    assert code == 2 and "SENTINEL_DATA_DIR: must be set" in err
    monkeypatch.setenv("SENTINEL_DATA_DIR", str(tmp_path / "data"))
    code, out, _ = run(capsys, "check-config")
    assert code == 0
    assert "env file: none (not a source checkout; use SENTINEL_ENV_FILE or --env-file to name one)" in out


# --- F8: serve never binds a LAN address without the opt-in, even with unvalidated settings ------------------------


def test_serve_refuses_unvalidated_lan_settings(
    capsys: pytest.CaptureFixture[str], env_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_start(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("server must not start")

    monkeypatch.setattr("uvicorn.run", must_not_start)
    real_load = cli.load_settings

    def load_and_tamper(env_file: Path | None = None) -> LoadedSettings:
        loaded = real_load(env_file)
        # model_copy(update=...) skips validation, so this host never went through the loopback check.
        tampered = loaded.settings.model_copy(update={"host": "0.0.0.0"})  # noqa: S104 (deliberately unvalidated)
        return dataclasses.replace(loaded, settings=tampered)

    monkeypatch.setattr(cli, "load_settings", load_and_tamper)
    run(capsys, *env_args, "db", "migrate")
    assert cli.main([*env_args, "serve"]) == 2
    assert "listen address is not loopback and SENTINEL_ALLOW_LAN is not true" in capsys.readouterr().err


# --- D0P-2: token create --token-file (the token never appears in the terminal) -------------------------------------


def _active_tokens(capsys: pytest.CaptureFixture[str], env_args: list[str]) -> str:
    return run(capsys, *env_args, "token", "list")[1]


def test_token_file_receives_the_token_privately(
    capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path
) -> None:
    run(capsys, *env_args, "db", "migrate")
    target = tmp_path / "device.token"
    code, out, err = run(
        capsys, *env_args, "token", "create", "--name", "mosaico", "--scope", "device", "--token-file", str(target)
    )
    assert code == 0 and err == ""
    token = target.read_text().strip()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert re.fullmatch(r"sntl_[A-Za-z0-9_-]{43}", token)
    assert token not in out and "it is not shown" in out
    settings = load_settings(Path(env_args[1])).settings
    with Database(settings.db_path).connect() as conn:
        record = TokenRepository(conn, SystemClock()).lookup(token)
    assert record is not None and record.active and record.scope.value == "device"


def test_token_file_never_overwrites(capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path) -> None:
    run(capsys, *env_args, "db", "migrate")
    target = tmp_path / "existing.token"
    target.write_text("keep me")
    code, _, err = run(
        capsys, *env_args, "token", "create", "--name", "x", "--scope", "device", "--token-file", str(target)
    )
    assert code == 2 and "refusing to overwrite" in err
    assert target.read_text() == "keep me"
    assert "no active tokens" in _active_tokens(capsys, env_args)


def test_token_file_in_a_missing_folder(
    capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path
) -> None:
    run(capsys, *env_args, "db", "migrate")
    code, _, err = run(
        capsys,
        *env_args,
        "token",
        "create",
        "--name",
        "x",
        "--scope",
        "device",
        "--token-file",
        str(tmp_path / "missing" / "device.token"),
    )
    assert code == 2 and "cannot create" in err
    assert "no active tokens" in _active_tokens(capsys, env_args)


def test_token_file_is_removed_when_no_token_is_created(
    capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path
) -> None:
    target = tmp_path / "device.token"  # the database was never migrated, so creation fails
    code, _, err = run(
        capsys, *env_args, "token", "create", "--name", "x", "--scope", "device", "--token-file", str(target)
    )
    assert code == 2 and "run `sentinel db migrate` first" in err
    assert not target.exists()


def test_token_is_revoked_if_the_file_cannot_be_written(
    capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(capsys, *env_args, "db", "migrate")

    def broken_fdopen(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli.os, "fdopen", broken_fdopen)
    target = tmp_path / "device.token"
    code, out, err = run(
        capsys, *env_args, "token", "create", "--name", "x", "--scope", "device", "--token-file", str(target)
    )
    assert code == 1 and "was revoked" in err and out == ""
    assert not target.exists()
    assert "no active tokens" in _active_tokens(capsys, env_args)
    assert "revoked" in run(capsys, *env_args, "token", "list", "--all")[1]


# --- S1: host commands ------------------------------------------------------------------------------------------------


def _lookup(env_args: list[str], token: str) -> Any:
    settings = load_settings(Path(env_args[1])).settings
    with Database(settings.db_path).connect() as conn:
        return TokenRepository(conn, SystemClock()).lookup(token)


def test_host_lifecycle(capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path) -> None:
    run(capsys, *env_args, "db", "migrate")
    first = tmp_path / "agent.token"
    code, out, err = run(
        capsys, *env_args, "host", "add", "--name", "lab-pi-1", "--role", "Lab Pi", "--token-file", str(first)
    )
    assert code == 0 and err == "" and "added host lab-pi-1" in out and "it is not shown" in out
    token = first.read_text().strip()
    assert stat.S_IMODE(first.stat().st_mode) == 0o600 and token not in out
    record = _lookup(env_args, token)
    assert record.scope.value == "agent" and record.host_id is not None

    code, listing, _ = run(capsys, *env_args, "host", "list")
    assert code == 0 and "lab-pi-1" in listing and "UNKNOWN" in listing and "Lab Pi" in listing

    second = tmp_path / "agent2.token"
    code, out, _ = run(capsys, *env_args, "host", "rotate-token", "lab-pi-1", "--token-file", str(second))
    assert code == 0 and f"revoked: {record.id}" in out
    assert _lookup(env_args, token).active is False and _lookup(env_args, second.read_text().strip()).active

    assert run(capsys, *env_args, "host", "disable", "lab-pi-1")[1].strip() == "host lab-pi-1 is disabled"
    assert "no" in run(capsys, *env_args, "host", "list")[1]
    assert run(capsys, *env_args, "host", "enable", "lab-pi-1")[1].strip() == "host lab-pi-1 is enabled"


@pytest.mark.parametrize(("name", "message"), [("bad name", "host name must be"), ("lab-pi-1", "already exists")])
def test_host_add_refusals(capsys: pytest.CaptureFixture[str], env_args: list[str], name: str, message: str) -> None:
    run(capsys, *env_args, "db", "migrate")
    run(capsys, *env_args, "host", "add", "--name", "lab-pi-1")
    code, _, err = run(capsys, *env_args, "host", "add", "--name", name)
    assert code == 1 and message in err


def test_host_commands_on_unknown_hosts(capsys: pytest.CaptureFixture[str], env_args: list[str]) -> None:
    run(capsys, *env_args, "db", "migrate")
    for argv in (["host", "rotate-token", "ghost"], ["host", "disable", "ghost"]):
        code, _, err = run(capsys, *env_args, *argv)
        assert code == 1 and "unknown host 'ghost'" in err
    assert run(capsys, *env_args, "host", "list")[1].strip() == "no hosts"
