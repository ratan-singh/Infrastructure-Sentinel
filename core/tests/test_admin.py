"""S5: configuring and debugging Sentinel without a shell. Host, check, channel, token and profile management over
the API (validated, audited, admin-only, secrets never returned), settings, storage and audit views, backups with
pruning and a safe, reversible restore, and the CLI equivalents (host remove, db backups, db restore).
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.cli as cli
from conftest import T0, bearer
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.backups import BackupError, list_backups, prune_backups, restore_database
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import backup_database
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.security.secret_store import delete_secret, secrets_dir, store_secret

TELEGRAM_TOKEN = "123456789:AAH_abcdefghijklmnopqrstuvwxyz012"


def audit_events(db: Database, clock: FixedClock) -> list[str]:
    with db.connect() as conn:
        return [e.event for e in AuditRepository(conn, clock).list_events()]


def test_everything_needs_an_admin_token(app_client: TestClient, device_token: str) -> None:
    calls = [
        ("post", "/api/v1/hosts", {"name": "x"}),
        ("post", "/api/v1/checks", {}),
        ("get", "/api/v1/tokens", None),
        ("post", "/api/v1/tokens", {"name": "x", "scope": "admin"}),
        ("get", "/api/v1/admin/settings", None),
        ("get", "/api/v1/admin/backups", None),
        ("post", "/api/v1/admin/backups", None),
        ("post", "/api/v1/notifications/channels", {}),
        ("get", "/api/v1/admin/audit", None),
    ]
    for method, path, body in calls:
        assert app_client.request(method.upper(), path, headers=bearer(device_token), json=body).status_code == 403
        assert app_client.request(method.upper(), path, json=body).status_code == 401, path


# --- Hosts ----------------------------------------------------------------------------------------------------------


def test_host_lifecycle(app_client: TestClient, db: Database, clock: FixedClock, admin_token: str) -> None:
    h = bearer(admin_token)
    added = app_client.post("/api/v1/hosts", json={"name": "lab-pi-1", "role": "Test harness"}, headers=h).json()
    assert added["token"].startswith("sntl_") and added["host"]["name"] == "lab-pi-1"
    assert "--core-url http://" in added["install"] and "--token-file ./lab-pi-1.token" in added["install"]
    host_id = added["host"]["id"]
    assert app_client.post("/api/v1/hosts", json={"name": "lab-pi-1"}, headers=h).status_code == 409
    assert app_client.post("/api/v1/hosts", json={"name": "bad name"}, headers=h).status_code == 422
    assert app_client.post("/api/v1/hosts", json={"name": "x", "extra": 1}, headers=h).status_code == 422
    # The agent token works for reporting, and only it.
    report = {
        "protocol": 1,
        "agent_version": "0.1.0",
        "hostname": "pi",
        "seq": 1,
        "sent_at": "2026-11-24T10:00:00Z",
        "dropped": 0,
        "samples": [{"observed_at": "2026-11-24T10:00:00Z", "metrics": {}, "errors": []}],
    }
    assert app_client.post("/api/v1/agent/report", json=report, headers=bearer(added["token"])).status_code == 200
    rotated = app_client.post(f"/api/v1/hosts/{host_id}/rotate-token", headers=h).json()
    assert rotated["token"] != added["token"] and len(rotated["revoked"]) == 1
    assert app_client.post("/api/v1/agent/report", json=report, headers=bearer(added["token"])).status_code == 401
    disabled = app_client.patch(f"/api/v1/hosts/{host_id}", json={"enabled": False}, headers=h).json()
    assert disabled["enabled"] is False
    assert app_client.delete(f"/api/v1/hosts/{host_id}", headers=h).json() == {"removed": "lab-pi-1"}
    assert app_client.get(f"/api/v1/hosts/{host_id}", headers=h).status_code == 404
    assert app_client.delete(f"/api/v1/hosts/{host_id}", headers=h).status_code == 404
    assert app_client.post("/api/v1/agent/report", json=report, headers=bearer(rotated["token"])).status_code == 401
    assert {"host.created", "host.disabled", "host.removed", "token.revoked"} <= set(audit_events(db, clock))


def test_rename_a_host_and_change_its_role(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, settings: Settings,
    capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:  # fmt: skip
    from infra_sentinel.db.repositories.readiness import ReadinessRepository
    from infra_sentinel.readiness import parse_profile

    h = bearer(admin_token)
    added = app_client.post("/api/v1/hosts", json={"name": "test-mac-1", "role": "Mac"}, headers=h).json()
    app_client.post("/api/v1/hosts", json={"name": "lab-pi-1"}, headers=h)
    host_id, token = added["host"]["id"], added["token"]
    profile = {"name": "runner", "title": "Runner", "requirements": [{"name": "mac", "host": "test-mac-1"}]}
    with db.connect() as conn:
        ReadinessRepository(conn, clock).save_profile(parse_profile(profile), "test")
    url = f"/api/v1/hosts/{host_id}"
    renamed = app_client.patch(url, json={"name": "qa-mac", "role": "Test runner Mac M1"}, headers=h).json()
    assert renamed["id"] == host_id and renamed["name"] == "qa-mac" and renamed["role"] == "Test runner Mac M1"
    assert renamed["profiles_updated"] == ["runner"]
    with db.connect() as conn:
        definition = ReadinessRepository(conn, clock).profile_by_name("runner").definition  # type: ignore[union-attr]
        names = [t["name"] for t in app_client.get("/api/v1/tokens", headers=h).json()["tokens"]]
    assert definition["requirements"][0]["host"] == "qa-mac" and "agent:qa-mac" in names
    at = "2026-11-24T10:00:00Z"
    report = {"protocol": 1, "agent_version": "0.4.0", "hostname": "mac", "seq": 1, "sent_at": at, "dropped": 0,
              "samples": [{"observed_at": at, "metrics": {}, "errors": []}]}  # fmt: skip
    assert app_client.post("/api/v1/agent/report", json=report, headers=bearer(token)).status_code == 200  # same agent
    assert app_client.patch(url, json={"name": "lab-pi-1"}, headers=h).status_code == 409
    assert app_client.patch(url, json={"name": "bad name"}, headers=h).status_code == 422
    assert app_client.patch(url, json={"role": "(bad)"}, headers=h).status_code == 422
    assert app_client.patch(url, json={}, headers=h).status_code == 422
    assert app_client.patch(url, json={"role": ""}, headers=h).json()["role"] == ""
    events = [e["event"] for e in app_client.get(url, headers=h).json()["events"]]
    assert "renamed" in events
    assert {"host.renamed", "host.role_changed"} <= set(audit_events(db, clock))
    # The same from the command line.
    env_file = tmp_path / "same.env"  # the CLI on the same database as the API above
    env_file.write_text(f"SENTINEL_DATA_DIR={settings.db_path.parent}\n")
    env_file.chmod(0o600)
    env = ["--env-file", str(env_file)]
    assert cli.main([*env, "host", "rename", "qa-mac", "qa-mac-2"]) == 0
    assert "readiness profiles updated: runner" in capsys.readouterr().out
    assert cli.main([*env, "host", "set-role", "qa-mac-2", "QA"]) == 0
    with db.connect() as conn:
        host = HostRepository(conn, clock).get(host_id)
    assert host is not None and (host.name, host.role) == ("qa-mac-2", "QA")


def test_removing_a_host_detaches_its_checks(db: Database, clock: FixedClock) -> None:
    with db.connect() as conn:
        host, _ = HostRepository(conn, clock).create("pi", "", "t")
        conn.execute(
            "INSERT INTO metric_samples (host_id, observed_at, received_at, metrics, errors) VALUES"
            " (?, '2026-11-24T10:00:00Z', '2026-11-24T10:00:00Z', '{}', '[]')",
            (host.id,),
        )
        check = CheckRepository(conn, clock).create(
            name="c",
            kind="tcp",
            target="127.0.0.1:1",
            params={"latency_warn_ms": 500},
            interval_s=60,
            timeout_s=5,
            host_id=host.id,
            actor="t",
        )
        HostRepository(conn, clock).remove("pi", "t")
        assert CheckRepository(conn, clock).get(check.id).host_id is None  # type: ignore[union-attr]
        assert conn.execute("SELECT count(*) FROM metric_samples").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


# --- Checks ---------------------------------------------------------------------------------------------------------


def test_check_lifecycle(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, settings: Settings
) -> None:
    h = bearer(admin_token)
    body = {"name": "dead-port", "kind": "tcp", "target": "127.0.0.1:9", "interval_s": 30, "timeout_s": 2}
    created = app_client.post("/api/v1/checks", json=body, headers=h).json()
    assert created["name"] == "dead-port" and created["state"] == "UNKNOWN"
    assert app_client.post("/api/v1/checks", json=body, headers=h).status_code == 409
    refused = app_client.post("/api/v1/checks", json=body | {"name": "x", "target": "192.0.2.32:80"}, headers=h)
    assert refused.status_code == 422 and "not on SENTINEL_CHECK_ALLOWLIST" in refused.json()["error"]["message"]
    for bad in ({"params": {"count": 3}}, {"interval_s": 5}, {"kind": "smtp"}, {"host": "ghost"}, {"secret": "u:t"}):
        assert app_client.post("/api/v1/checks", json=body | {"name": "y"} | bad, headers=h).status_code == 422, bad
    ran = app_client.post(f"/api/v1/checks/{created['id']}/run", headers=h).json()
    assert ran["latest"]["outcome"] == "FAIL" and ran["state"] == "CRITICAL"
    off = app_client.patch(f"/api/v1/checks/{created['id']}", json={"enabled": False}, headers=h).json()
    assert off["enabled"] is False and off["state"] == "UNKNOWN"
    assert app_client.delete(f"/api/v1/checks/{created['id']}", headers=h).json() == {"removed": "dead-port"}
    assert app_client.post(f"/api/v1/checks/{created['id']}/run", headers=h).status_code == 404
    assert {"check.created", "check.disabled", "check.removed"} <= set(audit_events(db, clock))


def test_jenkins_secret_is_stored_privately_and_removed_with_the_check(
    app_client: TestClient, admin_token: str, settings: Settings
) -> None:
    h = bearer(admin_token)
    body = {"name": "ci", "kind": "jenkins", "target": "http://127.0.0.1:8080/", "secret": "bot:11aa22bb33cc"}
    created = app_client.post("/api/v1/checks", json=body, headers=h)
    assert created.status_code == 200 and "11aa22bb" not in created.text and "credential_file" not in created.text
    [stored] = list(secrets_dir(settings.data_path).iterdir())
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600 and stored.read_text() == "bot:11aa22bb33cc\n"
    assert stat.S_IMODE(stored.parent.stat().st_mode) == 0o700
    listing = app_client.get("/api/v1/checks", headers=h).text
    assert "11aa22bb" not in listing and str(stored) not in listing
    app_client.delete(f"/api/v1/checks/{created.json()['id']}", headers=h)
    assert not stored.exists()


# --- Channels -------------------------------------------------------------------------------------------------------


def test_channel_lifecycle(
    app_client: TestClient, admin_token: str, settings: Settings, db: Database, clock: FixedClock
) -> None:
    h = bearer(admin_token)
    bad = app_client.post(
        "/api/v1/notifications/channels",
        headers=h,
        json={"name": "p", "kind": "telegram", "chat_id": "42", "secret": "nope"},
    )
    assert bad.status_code == 422 and "not a Telegram bot token" in bad.json()["error"]["message"]
    assert list(secrets_dir(settings.data_path).glob("*")) == [] if secrets_dir(settings.data_path).exists() else True
    created = app_client.post(
        "/api/v1/notifications/channels",
        headers=h,
        json={
            "name": "phone",
            "kind": "telegram",
            "chat_id": "42",
            "secret": TELEGRAM_TOKEN,
            "min_severity": "CRITICAL",
        },
    )
    assert created.status_code == 200, created.text
    assert TELEGRAM_TOKEN not in created.text and created.json()["target"] == "42"
    channel_id = created.json()["id"]
    [stored] = list(secrets_dir(settings.data_path).iterdir())
    assert stored.read_text().strip() == TELEGRAM_TOKEN
    dupe = app_client.post(
        "/api/v1/notifications/channels",
        headers=h,
        json={"name": "phone", "kind": "webhook", "url": "http://127.0.0.1:9/x"},
    )
    assert dupe.status_code == 409
    both = app_client.post(
        "/api/v1/notifications/channels",
        headers=h,
        json={"name": "w", "kind": "webhook", "url": "http://127.0.0.1:9/", "secret": "a", "credential_file": "/x"},
    )
    assert both.status_code == 422
    hook = app_client.post(
        "/api/v1/notifications/channels",
        headers=h,
        json={"name": "hook", "kind": "webhook", "url": "http://127.0.0.1:9/hook"},
    ).json()
    test = app_client.post(f"/api/v1/notifications/channels/{hook['id']}/test", headers=h).json()
    assert test["delivered"] is False and test["error"].startswith("no response")
    paused = app_client.patch(f"/api/v1/notifications/channels/{channel_id}", json={"enabled": False}, headers=h)
    assert paused.json()["enabled"] is False
    assert app_client.delete(f"/api/v1/notifications/channels/{channel_id}", headers=h).json() == {"removed": "phone"}
    assert not stored.exists()
    assert {"channel.created", "channel.disabled", "channel.removed"} <= set(audit_events(db, clock))


# --- Tokens, whoami, settings, storage, audit -----------------------------------------------------------------------


def test_tokens(app_client: TestClient, admin_token: str, make_token: Any) -> None:
    h = bearer(admin_token)
    me = app_client.get("/api/v1/auth/whoami", headers=h).json()
    assert me["scope"] == "admin" and me["name"] == "test"
    created = app_client.post("/api/v1/tokens", json={"name": "board", "scope": "device"}, headers=h).json()
    assert created["token"].startswith("sntl_") and created["record"]["scope"] == "device"
    assert app_client.post("/api/v1/tokens", json={"name": "x", "scope": "agent"}, headers=h).status_code == 422
    assert app_client.post("/api/v1/tokens", json={"name": "\x00", "scope": "admin"}, headers=h).status_code == 422
    listing = app_client.get("/api/v1/tokens", headers=h).json()["tokens"]
    assert {t["name"] for t in listing} >= {"test", "board"} and all("hash" not in json.dumps(t) for t in listing)
    assert sum(t["current"] for t in listing) == 1
    revoked = app_client.post(f"/api/v1/tokens/{created['record']['id']}/revoke", headers=h).json()
    assert revoked["active"] is False and revoked["signed_out"] is False
    assert app_client.post(f"/api/v1/tokens/{created['record']['id']}/revoke", headers=h).status_code == 409
    assert app_client.post("/api/v1/tokens/tok_00000000/revoke", headers=h).status_code == 404
    agent_host = app_client.post("/api/v1/hosts", json={"name": "pi"}, headers=h).json()
    agent_tokens = [t for t in app_client.get("/api/v1/tokens", headers=h).json()["tokens"] if t["scope"] == "agent"]
    assert agent_tokens[0]["host_id"] == agent_host["host"]["id"]
    assert app_client.post(f"/api/v1/tokens/{agent_tokens[0]['id']}/revoke", headers=h).status_code == 409
    own = app_client.post(f"/api/v1/tokens/{me['token_id']}/revoke", headers=h).json()
    assert own["signed_out"] is True and app_client.get("/api/v1/auth/whoami", headers=h).status_code == 401


def test_settings_storage_and_audit(app_client: TestClient, admin_token: str, db: Database, clock: FixedClock) -> None:
    h = bearer(admin_token)
    settings = app_client.get("/api/v1/admin/settings", headers=h).json()
    assert settings["settings"]["SENTINEL_PORT"] == "8710" and settings["allowlist"] == "127.0.0.1/32, ::1/128"
    storage = app_client.get("/api/v1/admin/storage", headers=h).json()
    assert storage["database_bytes"] > 0 and storage["rows"]["api_tokens"] == 1 and storage["rows"]["hosts"] == 0
    assert storage["retention"] == {"metrics_days": 7, "events_days": 90, "backup_keep": 30, "last_run_at": None}
    app_client.post("/api/v1/hosts", json={"name": "pi"}, headers=h)
    events = app_client.get("/api/v1/admin/audit?limit=5", headers=h).json()["events"]
    assert events[0]["event"] == "host.created" and events[0]["actor"] == "token:test"
    assert app_client.get("/api/v1/admin/audit?limit=0", headers=h).status_code == 422


# --- Backups --------------------------------------------------------------------------------------------------------


def test_backups_and_restore_over_the_api(
    app_client: TestClient, admin_token: str, db: Database, clock: FixedClock, settings: Settings
) -> None:
    h = bearer(admin_token)
    app_client.post("/api/v1/hosts", json={"name": "before"}, headers=h)
    made = app_client.post("/api/v1/admin/backups", headers=h).json()
    assert made["name"].startswith("sentinel-") and made["size_bytes"] > 0
    app_client.post("/api/v1/hosts", json={"name": "after"}, headers=h)
    listing = app_client.get("/api/v1/admin/backups", headers=h).json()
    assert [b["name"] for b in listing["backups"]] == [made["name"]] and listing["keep"] == 30
    url = f"/api/v1/admin/backups/{made['name']}/restore"
    assert app_client.post(url, json={"confirm": "no"}, headers=h).status_code == 422
    assert app_client.post("/api/v1/admin/backups/../../etc/restore", json={"confirm": "x"}, headers=h).status_code in (
        404,
        409,
    )
    assert (
        app_client.post(
            "/api/v1/admin/backups/sentinel-20991231T000000Z-x.sqlite3/restore",
            json={"confirm": "sentinel-20991231T000000Z-x.sqlite3"},
            headers=h,
        ).status_code
        == 409
    )
    restored = app_client.post(url, json={"confirm": made["name"]}, headers=h).json()
    assert restored["restored"] == made["name"] and restored["safety_backup"].endswith("-pre-restore.sqlite3")
    names = [x["name"] for x in app_client.get("/api/v1/hosts", headers=h).json()["hosts"]]
    assert names == ["before"]  # "after" was added after the backup
    assert "database.restored" in audit_events(db, clock)
    undo = app_client.post(
        f"/api/v1/admin/backups/{restored['safety_backup']}/restore",
        json={"confirm": restored["safety_backup"]},
        headers=h,
    ).json()
    assert undo["restored"] == restored["safety_backup"]
    assert sorted(x["name"] for x in app_client.get("/api/v1/hosts", headers=h).json()["hosts"]) == ["after", "before"]


def test_restore_refuses_damaged_or_foreign_files(db: Database, clock: FixedClock, settings: Settings) -> None:
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    junk = settings.backups_dir / "sentinel-20261124T100000Z-junk.sqlite3"
    junk.write_bytes(b"this is not a database")
    with pytest.raises(BackupError, match="not a readable SQLite database"):
        restore_database(db, settings.backups_dir, junk.name, clock, "t")
    other = settings.backups_dir / "sentinel-20261124T100001Z-other.sqlite3"
    with sqlite3.connect(other) as conn:
        conn.execute("CREATE TABLE something (x)")
    with pytest.raises(BackupError, match="not a Sentinel database"):
        restore_database(db, settings.backups_dir, other.name, clock, "t")
    with pytest.raises(BackupError, match="not a Sentinel backup name"):
        restore_database(db, settings.backups_dir, "../sentinel.sqlite3", clock, "t")
    assert not any(b.label == "pre-restore" for b in list_backups(settings.backups_dir))  # refused before touching


def test_restore_of_an_older_schema_migrates_forward(db: Database, clock: FixedClock, settings: Settings) -> None:
    from infra_sentinel.db.migrate import load_migrations, migrate

    old = Database(settings.data_path / "old.sqlite3")
    migrate(old, settings.backups_dir, clock, "t", load_migrations()[:2])  # a database from S1 (schema 2)
    backup = backup_database(old, settings.backups_dir, clock, "s1")
    result = restore_database(db, settings.backups_dir, backup.name, clock, "t")
    assert result.schema_version == 2 and result.migration.applied[-1] == load_migrations()[-1].label


def test_prune_keeps_the_newest(settings: Settings) -> None:
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    for i in range(6):
        (settings.backups_dir / f"sentinel-2026112{i}T100000Z-manual.sqlite3").write_bytes(b"x")
    (settings.backups_dir / "notes.txt").write_text("not a backup")
    removed = prune_backups(settings.backups_dir, 4)
    assert removed == ["sentinel-20261121T100000Z-manual.sqlite3", "sentinel-20261120T100000Z-manual.sqlite3"]
    assert (settings.backups_dir / "notes.txt").exists() and len(list_backups(settings.backups_dir)) == 4


def test_secret_store_only_deletes_its_own_files(tmp_path: Path) -> None:
    path = store_secret(tmp_path, "channel", "value")
    outside = tmp_path / "elsewhere.secret"
    outside.write_text("keep me")
    assert delete_secret(tmp_path, str(outside)) is False and outside.exists()
    assert delete_secret(tmp_path, str(tmp_path / "secrets" / "../elsewhere.secret")) is False
    assert delete_secret(tmp_path, str(path)) is True and not path.exists()
    with pytest.raises(ValueError):
        store_secret(tmp_path, "channel", "two\nlines")


# --- CLI ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def cli_env(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    env = tmp_path / "sentinel.env"
    env.write_text(f"SENTINEL_DATA_DIR={tmp_path / 'data'}\n")
    env.chmod(0o600)
    args = ["--env-file", str(env)]
    assert cli.main([*args, "db", "migrate"]) == 0
    capsys.readouterr()
    return args


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_host_remove_and_restore(capsys: pytest.CaptureFixture[str], cli_env: list[str], tmp_path: Path) -> None:
    token_file = tmp_path / "pi.token"
    assert run_cli(capsys, *cli_env, "host", "add", "--name", "pi", "--token-file", str(token_file))[0] == 0
    code, out, _ = run_cli(capsys, *cli_env, "db", "backup")
    assert code == 0
    backup_name = Path(out.split("backup written: ")[1].strip()).name
    code, out, _ = run_cli(capsys, *cli_env, "host", "remove", "pi")
    assert code == 0 and "removed host pi" in out and "revoked" in out
    assert run_cli(capsys, *cli_env, "host", "remove", "pi")[0] == 1
    code, out, _ = run_cli(capsys, *cli_env, "db", "backups")
    assert code == 0 and backup_name in out
    code, out, _ = run_cli(capsys, *cli_env, "db", "restore", backup_name)
    assert code == 0 and "restore that to undo" in out
    assert "pi" in run_cli(capsys, *cli_env, "host", "list")[1]
    code, _, err = run_cli(capsys, *cli_env, "db", "restore", "sentinel-nope.sqlite3")
    assert code == 1 and "not a Sentinel backup name" in err
    assert os.environ.get("SENTINEL_DATA_DIR") is None


def test_now(clock: FixedClock) -> None:
    assert clock.now() == T0
