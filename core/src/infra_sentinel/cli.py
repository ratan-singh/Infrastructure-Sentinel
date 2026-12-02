"""`sentinel` command line.

  sentinel [--env-file PATH] check-config
  sentinel [--env-file PATH] serve [--migrate]
  sentinel [--env-file PATH] db migrate | status | backup | backups | restore NAME
  sentinel [--env-file PATH] token create --name NAME --scope {admin,device} [--token-file PATH]
  sentinel [--env-file PATH] token list [--all]
  sentinel [--env-file PATH] token revoke TOKEN_ID
  sentinel [--env-file PATH] device pair-code --name NAME [--ttl-min N]
  sentinel [--env-file PATH] host add --name NAME [--role ROLE] [--token-file PATH]
  sentinel [--env-file PATH] host list | rotate-token NAME [--token-file PATH] | disable NAME | enable NAME
                                  | remove NAME
  sentinel [--env-file PATH] check add --name N --kind http|tcp|dns|ping|jenkins --target T [options]
  sentinel [--env-file PATH] check list | run NAME | disable NAME | enable NAME | remove NAME
  sentinel [--env-file PATH] incident list [--all] | show ID | ack ID [--note TEXT]
  sentinel [--env-file PATH] notify add --name N --kind webhook|telegram|board ... | list | test N | disable N
                                    | enable N
                                  | remove N
  sentinel [--env-file PATH] readiness add|update --file F | list | run NAME [--refresh] | show NAME [--run ID]
                                     | export NAME | remove NAME

Exit codes: 0 success, 1 operation failed, 2 configuration or usage problem.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import logging
import os
import pathlib
import sqlite3
import sys
from collections.abc import Callable, Sequence
from typing import Any

from infra_sentinel import __version__
from infra_sentinel.checks import CheckConfigError, ensure_allowed, normalize_params
from infra_sentinel.clock import SystemClock
from infra_sentinel.config import ConfigError, LoadedSettings, load_settings
from infra_sentinel.db.backups import BackupError, list_backups, prune_backups, restore_database
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import MigrationError, backup_database, load_migrations, migrate, schema_status
from infra_sentinel.db.repositories.checks import CheckError, CheckRepository
from infra_sentinel.db.repositories.hosts import HostError, HostRepository
from infra_sentinel.db.repositories.incidents import IncidentError, IncidentRepository
from infra_sentinel.db.repositories.notifications import ChannelError, NotificationRepository
from infra_sentinel.db.repositories.pairing import (
    DEFAULT_TTL_MIN,
    MAX_TTL_MIN,
    MIN_TTL_MIN,
    PairingError,
    PairingRepository,
)
from infra_sentinel.db.repositories.readiness import ReadinessError, ReadinessRepository, ResultRecord
from infra_sentinel.db.repositories.tokens import TokenError, TokenRepository
from infra_sentinel.domain.states import CheckState, Severity
from infra_sentinel.log import configure_logging
from infra_sentinel.monitor import CheckRunner
from infra_sentinel.notifier import Notifier, notify_policy
from infra_sentinel.notify import ChannelConfigError, duration_text, normalize_channel
from infra_sentinel.security.pairing import ADDRESS_PLACEHOLDER, board_server_url, format_code
from infra_sentinel.security.secret_store import credential_file_problem
from infra_sentinel.security.tokens import ISSUABLE_SCOPES, Scope

OK, FAILED, USAGE = 0, 1, 2
NOT_DETERMINED = 3  # `readiness run`: the verdict is UNKNOWN
Handler = Callable[[argparse.Namespace, LoadedSettings], int]
# Failures a database command can hit (corrupt or unreadable file, disk full, permissions). Reported as one line,
# never as a traceback.
STORAGE_ERRORS = (MigrationError, sqlite3.Error, OSError)


def _actor() -> str:
    try:
        return f"cli:{getpass.getuser()}"
    except Exception:
        return "cli:unknown"


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def cmd_check_config(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    print(f"configuration OK (infra-sentinel {__version__})")
    if loaded.env_file is None:
        print("env file: none (not a source checkout; use SENTINEL_ENV_FILE or --env-file to name one)")
    else:
        state = "found" if loaded.env_file_found else "not present; using defaults"
        print(f"env file: {loaded.env_file} ({state}; chosen by {loaded.env_file_source})")
    for key, value in loaded.settings.public_view().items():
        print(f"  {key}={value}")
    print(f"  database: {loaded.settings.db_path}")
    for warning in loaded.warnings:
        print(f"warning: {warning}")
    return OK


def _schema_ready(db: Database) -> str | None:
    """None if the database exists and is at the latest schema; otherwise what is wrong."""
    if not db.path.exists():
        return f"no database at {db.path}; run `sentinel db migrate` first"
    try:
        with db.connect() as conn:
            status = schema_status(conn, load_migrations())
    except STORAGE_ERRORS as e:
        return str(e)
    if status.pending:
        labels = ", ".join(m.label for m in status.pending)
        return f"schema migrations pending ({labels}); run `sentinel db migrate`"
    return None


def cmd_serve(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    import uvicorn

    from infra_sentinel.app import create_app

    settings = loaded.settings
    configure_logging(settings.log_level)
    log = logging.getLogger("infra_sentinel.serve")
    for warning in loaded.warnings:
        log.warning(warning)
    # Defence in depth: Settings validation already enforces this, but a Settings object built without validation
    # (pydantic's model_copy(update=...) skips validators) must still never bind a LAN address without the opt-in.
    if not (settings.is_loopback or settings.allow_lan):
        log.error("not starting: listen address is not loopback and SENTINEL_ALLOW_LAN is not true")
        return USAGE
    db = Database(settings.db_path)
    problem = _schema_ready(db)
    if problem and args.migrate:
        try:
            result = migrate(db, settings.backups_dir, SystemClock(), _actor())
        except STORAGE_ERRORS as e:
            log.error("migration failed", extra={"error": str(e)})
            return FAILED
        log.info(
            "schema migrated",
            extra={"applied": list(result.applied), "backup": str(result.backup) if result.backup else None},
        )
        problem = _schema_ready(db)
    if problem:
        log.error("not starting: " + problem)
        return USAGE
    log.info("starting", extra={"host": settings.host, "port": settings.port, "version": __version__})
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
    )
    return OK


def cmd_db_migrate(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    settings = loaded.settings
    try:
        result = migrate(Database(settings.db_path), settings.backups_dir, SystemClock(), _actor())
    except STORAGE_ERRORS as e:
        _err(f"migration failed: {e}")
        return FAILED
    if not result.applied:
        print(f"schema up to date (version {result.to_version}); nothing to do")
        return OK
    print(f"migrated schema {result.from_version} -> {result.to_version}: applied {', '.join(result.applied)}")
    print(f"backup: {result.backup}" if result.backup else "backup: none (new database)")
    print(f"database: {settings.db_path}")
    return OK


def cmd_db_status(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    db = Database(loaded.settings.db_path)
    migrations = load_migrations()
    print(f"database: {db.path}")
    if not db.path.exists():
        print(
            f"not created yet; schema version 0 of {len(migrations)}; pending: "
            + ", ".join(m.label for m in migrations)
        )
        return OK
    try:
        with db.connect() as conn:
            status = schema_status(conn, migrations)
    except STORAGE_ERRORS as e:
        _err(f"database problem: {e}")
        return FAILED
    pending = ", ".join(m.label for m in status.pending) or "none"
    print(f"schema version {status.current_version} of {status.latest_version}; pending: {pending}")
    return OK


def cmd_db_backup(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    settings = loaded.settings
    try:
        path = backup_database(Database(settings.db_path), settings.backups_dir, SystemClock(), "manual")
    except STORAGE_ERRORS as e:
        _err(f"backup failed: {e}")
        return FAILED
    print(f"backup written: {path}")
    for name in prune_backups(settings.backups_dir, settings.backup_keep):
        print(f"pruned old backup {name} (keeping the newest {settings.backup_keep})")
    return OK


def cmd_db_backups(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    backups = list_backups(loaded.settings.backups_dir)
    if not backups:
        print(f"no backups in {loaded.settings.backups_dir}")
        return OK
    print(f"{'NAME':<52} {'CREATED':<21} SIZE")
    for b in backups:
        print(f"{b.name:<52} {b.created_at:<21} {b.size_bytes / 1e6:.1f} MB")
    return OK


def cmd_db_restore(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    settings = loaded.settings
    db = Database(settings.db_path)
    try:
        result = restore_database(db, settings.backups_dir, args.name, SystemClock(), _actor())
    except BackupError as e:
        _err(f"restore refused: {e}")
        return FAILED
    except STORAGE_ERRORS as e:
        _err(f"restore failed: {e}")
        return FAILED
    print(f"restored {result.restored} (schema version {result.schema_version})")
    print(f"the database as it was before is saved as {result.safety_backup}; restore that to undo")
    if result.migration.applied:
        print(f"migrated forward: {', '.join(result.migration.applied)}")
    print("tokens, hosts, checks and incidents are now as they were in the backup; a token created later is gone")
    return OK


def _token_repo_call(loaded: LoadedSettings, action: Callable[[TokenRepository], int]) -> int:
    db = Database(loaded.settings.db_path)
    problem = _schema_ready(db)
    if problem:
        _err(problem)
        return USAGE
    try:
        with db.connect() as conn:
            return action(TokenRepository(conn, SystemClock()))
    except TokenError as e:
        _err(str(e))
        return FAILED
    except STORAGE_ERRORS as e:
        _err(f"database error: {e}")
        return FAILED


class _TokenOutput:
    """Delivers a new token once: printed, or (with a path) written to a new mode-600 file and never shown.

    The file is claimed before the token exists (O_EXCL: never overwrite), so a token is only created if it can be
    stored, and the file is private from its first byte. If writing fails, the caller revokes the token."""

    def __init__(self, target: pathlib.Path | None) -> None:
        self.target = target
        self.fd: int | None = None
        self.written = False

    def claim(self) -> str | None:
        if self.target is None:
            return None
        try:
            self.fd = os.open(self.target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return f"refusing to overwrite {self.target}; choose a path that does not exist yet"
        except OSError as e:
            return f"cannot create {self.target}: {e.strerror}"
        os.fchmod(self.fd, 0o600)
        return None

    def deliver(self, token: str) -> str:
        """Hand the token over; returns the line telling the operator where it went. Raises OSError on failure."""
        if self.fd is None or self.target is None:
            return (
                f"token: {token}\nThis token is shown only once. Store it securely; Sentinel keeps only its "
                "SHA-256 hash."
            )
        with os.fdopen(self.fd, "w", encoding="ascii") as f:
            self.fd = None  # now owned (and closed) by the file object
            f.write(token + "\n")
        self.written = True
        return f"token written to {self.target} (mode 600); it is not shown. Sentinel keeps only its SHA-256 hash."

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.target is not None and not self.written:
            self.target.unlink(missing_ok=True)  # only the empty file this command created


def cmd_token_create(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    out = _TokenOutput(args.token_file)
    problem = out.claim()
    if problem:
        _err(problem)
        return USAGE

    def action(repo: TokenRepository) -> int:
        record, token = repo.create(args.name, Scope(args.scope), _actor())
        try:
            where = out.deliver(token)
        except OSError as e:
            repo.revoke(record.id, _actor())  # a token nobody can read must not stay valid
            _err(f"could not write {out.target} ({e.strerror}); token {record.id} was revoked")
            return FAILED
        print(f"created token {record.id} (name={record.name}, scope={record.scope.value})")
        print(where)
        return OK

    try:
        return _token_repo_call(loaded, action)
    finally:
        out.close()


def cmd_token_list(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(repo: TokenRepository) -> int:
        records = repo.list_tokens(include_revoked=args.all)
        if not records:
            print("no tokens" if args.all else "no active tokens")
            return OK
        print(f"{'ID':<13} {'SCOPE':<7} {'STATUS':<8} {'CREATED':<21} {'LAST USED':<21} NAME")
        for r in records:
            status = "active" if r.active else "revoked"
            print(f"{r.id:<13} {r.scope.value:<7} {status:<8} {r.created_at:<21} {r.last_used_at or '-':<21} {r.name}")
        return OK

    return _token_repo_call(loaded, action)


def cmd_token_revoke(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(repo: TokenRepository) -> int:
        record = repo.revoke(args.token_id, _actor())
        print(f"revoked {record.id} (name={record.name}, scope={record.scope.value}) at {record.revoked_at}")
        return OK

    return _token_repo_call(loaded, action)


def _ttl_minutes(value: str) -> int:
    try:
        minutes = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a whole number of minutes") from None
    if not MIN_TTL_MIN <= minutes <= MAX_TTL_MIN:
        raise argparse.ArgumentTypeError(f"a pairing code lives {MIN_TTL_MIN}-{MAX_TTL_MIN} minutes")
    return minutes


def cmd_device_pair_code(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    """A one-time code for a board (ADR-0023), printed once with the two Vibe Mode keys to set."""

    def action(conn: sqlite3.Connection) -> int:
        record, code = PairingRepository(conn, SystemClock()).create(args.name, _actor(), args.ttl_min)
        shown = format_code(code)
        server = board_server_url([loaded.settings.host], loaded.settings.port)
        print(f'pairing code {record.id} for board "{record.name}":')
        print(f"\n    {shown}\n")
        print(f"It works once and expires at {record.expires_at} (in {args.ttl_min} min).")
        print("It is shown only now; Sentinel keeps only its SHA-256 hash.")
        print("On the board, in Vibe Mode > Settings > Shared information, set:")
        print(f"  sentinel_server = {server}")
        print(f"  sentinel_code   = {shown}")
        if ADDRESS_PLACEHOLDER in server:
            print(f"(replace {ADDRESS_PLACEHOLDER} with the address the board reaches this Sentinel at)")
        print("The board exchanges the code for its own device token (see `sentinel token list`).")
        return OK

    return _host_call(loaded, action)


def _host_call(loaded: LoadedSettings, action: Callable[[sqlite3.Connection], int]) -> int:
    db = Database(loaded.settings.db_path)
    problem = _schema_ready(db)
    if problem:
        _err(problem)
        return USAGE
    try:
        with db.connect() as conn:
            return action(conn)
    except (HostError, TokenError, CheckError, IncidentError, ChannelError, ReadinessError, PairingError) as e:
        _err(str(e))
        return FAILED
    except STORAGE_ERRORS as e:
        _err(f"database error: {e}")
        return FAILED


def cmd_host_add(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    out = _TokenOutput(args.token_file)
    problem = out.claim()
    if problem:
        _err(problem)
        return USAGE

    def action(conn: sqlite3.Connection) -> int:
        host, token = HostRepository(conn, SystemClock()).create(args.name, args.role, _actor())
        try:
            where = out.deliver(token)
        except OSError as e:
            HostRepository(conn, SystemClock()).rotate_token(host.name, _actor())  # replaces the unreadable token
            _err(
                f"could not write {out.target} ({e.strerror}); host {host.name} was added but its token was "
                "revoked: run `sentinel host rotate-token`"
            )
            return FAILED
        print(f"added host {host.name} ({host.id}); its agent token authenticates only this host")
        print(where)
        return OK

    try:
        return _host_call(loaded, action)
    finally:
        out.close()


def cmd_host_remove(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        host = HostRepository(conn, SystemClock()).remove(args.name, _actor())
        print(f"removed host {host.name} ({host.id}); its agent token is revoked")
        return OK

    return _host_call(loaded, action)


def cmd_host_list(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        hosts = HostRepository(conn, SystemClock()).list_hosts()
        if not hosts:
            print("no hosts")
            return OK
        print(f"{'NAME':<24} {'STATE':<9} {'ENABLED':<8} {'LAST REPORT':<21} {'ID':<14} ROLE")
        for h in hosts:
            print(
                f"{h.name:<24} {h.state.value:<9} {'yes' if h.enabled else 'no':<8} {h.last_seen_at or '-':<21} "
                f"{h.id:<14} {h.role}"
            )
        return OK

    return _host_call(loaded, action)


def cmd_host_rotate(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    out = _TokenOutput(args.token_file)
    problem = out.claim()
    if problem:
        _err(problem)
        return USAGE

    def action(conn: sqlite3.Connection) -> int:
        repo = HostRepository(conn, SystemClock())
        host, token, revoked = repo.rotate_token(args.name, _actor())
        try:
            where = out.deliver(token)
        except OSError as e:
            repo.rotate_token(host.name, _actor())
            _err(f"could not write {out.target} ({e.strerror}); the new token was revoked too; run it again")
            return FAILED
        print(f"rotated the agent token of {host.name}; revoked: {', '.join(revoked) or 'none'}")
        print(where)
        return OK

    try:
        return _host_call(loaded, action)
    finally:
        out.close()


def cmd_host_enable(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    enabled = args.host_command == "enable"

    def action(conn: sqlite3.Connection) -> int:
        host = HostRepository(conn, SystemClock()).set_enabled(args.name, enabled, _actor())
        print(f"host {host.name} is {'enabled' if host.enabled else 'disabled'}")
        return OK

    return _host_call(loaded, action)


def cmd_host_rename(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    from infra_sentinel.readiness import rename_host_in_profiles

    def action(conn: sqlite3.Connection) -> int:
        clock = SystemClock()
        host = HostRepository(conn, clock).rename(args.name, args.new_name, _actor())
        profiles = rename_host_in_profiles(conn, clock, args.name, host.name, _actor())
        print(f"host {args.name} is now {host.name} (its agent, token and history are unchanged)")
        if profiles:
            print(f"readiness profiles updated: {', '.join(profiles)}")
        return OK

    return _host_call(loaded, action)


def cmd_host_set_role(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        host = HostRepository(conn, SystemClock()).set_role(args.name, args.role, _actor())
        print(f"host {host.name}: role {host.role!r}")
        return OK

    return _host_call(loaded, action)


def _csv_ints(value: str) -> list[int]:
    try:
        return [int(v) for v in value.split(",") if v.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("expected comma-separated integers") from None


def cmd_check_add(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    raw = {
        "expect_status": args.expect_status,
        "latency_warn_ms": args.latency_warn_ms,
        "contains": args.contains,
        "capture": args.capture or None,
        "expect_addresses": args.expect_address or None,
        "count": args.count,
        "jobs": [j for j in args.jobs.split(",") if j] if args.jobs else None,
        "credential_file": str(args.credential_file.resolve()) if args.credential_file else None,
        "queue_warn": args.queue_warn,
        "max_success_age_h": args.max_success_age_h,
        "long_build_min": args.long_build_min,
    }
    try:
        params = normalize_params(args.kind, {k: v for k, v in raw.items() if v is not None})
        ensure_allowed(args.kind, args.target, loaded.settings.allowlist)
    except CheckConfigError as e:
        _err(f"check not added: {e}")
        return USAGE
    if args.credential_file:
        problem = credential_file_problem(args.credential_file)
        if problem:
            _err(f"check not added: {problem}")
            return USAGE

    def action(conn: sqlite3.Connection) -> int:
        host_id = None
        if args.host:
            host = HostRepository(conn, SystemClock()).get_by_name(args.host)
            if host is None:
                raise HostError(f"unknown host {args.host!r}")
            host_id = host.id
        check = CheckRepository(conn, SystemClock()).create(
            name=args.name,
            kind=args.kind,
            target=args.target,
            params=params,
            interval_s=args.interval,
            timeout_s=args.timeout,
            host_id=host_id,
            actor=_actor(),
        )
        print(f"added {check.kind} check {check.name} ({check.id}) on {check.target}, every {check.interval_s} s")
        return OK

    return _host_call(loaded, action)


def cmd_check_list(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        repo = CheckRepository(conn, SystemClock())
        checks = repo.list_checks()
        if not checks:
            print("no checks")
            return OK
        print(f"{'NAME':<22} {'KIND':<8} {'STATE':<9} {'ENABLED':<8} {'LAST RUN':<21} TARGET / LAST RESULT")
        for c in checks:
            latest = repo.latest(c.id)
            print(
                f"{c.name:<22} {c.kind:<8} {c.state.value:<9} {'yes' if c.enabled else 'no':<8} "
                f"{c.last_run_at or '-':<21} {c.target}"
            )
            if latest:
                print(f"{'':<70}{latest.outcome.value}: {latest.observed}")
        return OK

    return _host_call(loaded, action)


def cmd_check_run(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        check = CheckRepository(conn, SystemClock()).get_by_name(args.name)
        if check is None:
            raise CheckError(f"unknown check {args.name!r}")
        outcome = CheckRunner(Database(loaded.settings.db_path), SystemClock(), loaded.settings).run_now(check)
        latency = f" ({outcome.latency_ms:g} ms)" if outcome.latency_ms is not None else ""
        print(f"{check.name}: {outcome.outcome.value}{latency}: {outcome.observed}")
        print(f"expected: {outcome.expected}")
        return OK if outcome.outcome is CheckState.PASS else FAILED

    return _host_call(loaded, action)


def cmd_check_enable(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    enabled = args.check_command == "enable"

    def action(conn: sqlite3.Connection) -> int:
        check = CheckRepository(conn, SystemClock()).set_enabled(args.name, enabled, _actor())
        print(f"check {check.name} is {'enabled' if check.enabled else 'disabled'}")
        return OK

    return _host_call(loaded, action)


def cmd_check_remove(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        check = CheckRepository(conn, SystemClock()).remove(args.name, _actor())
        print(f"removed check {check.name} ({check.id}) with its results and events")
        return OK

    return _host_call(loaded, action)


def _incident_line(i: Any) -> str:
    ack = "acked" if i.acknowledged_at else ("-" if not i.active else "NO")
    since = i.opened_at if i.active else i.resolved_at
    return f"{i.id:<13} {i.status:<9} {i.severity.value:<9} {ack:<6} {since:<21} {i.title}"


def cmd_incident_list(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        incidents = IncidentRepository(conn, SystemClock()).list_incidents("all" if args.all else "active", 200)
        if not incidents:
            print("no active incidents" if not args.all else "no incidents")
            return OK
        print(f"{'ID':<13} {'STATUS':<9} {'SEVERITY':<9} {'ACKED':<6} {'SINCE':<21} TITLE")
        for i in incidents:
            print(_incident_line(i))
        return OK

    return _host_call(loaded, action)


def cmd_incident_show(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        repo = IncidentRepository(conn, SystemClock())
        i = repo.get(args.id)
        if i is None:
            raise IncidentError(f"unknown incident {args.id}")
        end = dt.datetime.fromisoformat(i.resolved_at) if i.resolved_at else SystemClock().now()
        print(f"{i.id}: {i.title}")
        print(f"  status {i.status}, severity {i.severity.value}, current state {i.current_state.value}")
        print(f"  {i.summary}")
        print(
            f"  started {i.started_at}, opened {i.opened_at}, last seen {i.last_observed_at}, "
            f"duration {duration_text(end - dt.datetime.fromisoformat(i.started_at))}"
        )
        if i.resolved_at:
            print(f"  resolved {i.resolved_at}: {i.resolution}")
        if i.acknowledged_at:
            note = f" ({i.ack_note})" if i.ack_note else ""
            print(f"  acknowledged {i.acknowledged_at} by {i.acknowledged_by}{note}")
        print("  timeline:")
        for e in reversed(repo.events(i.id)):
            print(f"    {e.at}  {e.event}")
        notes = NotificationRepository(conn, SystemClock())
        names = {c.id: c.name for c in notes.channels()}
        history = notes.history(50, incident_id=i.id)
        if history:
            print("  notifications:")
            for n in reversed(history):
                extra = n.error or n.reason or ""
                print(f"    {n.created_at}  {names.get(n.channel_id, n.channel_id)}  {n.event}  {n.status}  {extra}")
        return OK

    return _host_call(loaded, action)


def cmd_incident_ack(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        incident, changed = IncidentRepository(conn, SystemClock()).acknowledge(args.id, _actor(), args.note)
        print(f"incident {incident.id} {'acknowledged' if changed else 'was already acknowledged'}: {incident.title}")
        return OK

    return _host_call(loaded, action)


def cmd_notify_add(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    raw: dict[str, object | None] = {
        "url": args.url,
        "chat_id": args.chat_id,
        "credential_file": str(args.credential_file.resolve()) if args.credential_file else None,
    }
    if args.kind == "board":  # spoken alerts on the Mosaico board (ADR-0021): no address, no secret
        if any(v is not None for v in raw.values()):
            _err("channel not added: a board channel takes no --url, --chat-id or --credential-file")
            return USAGE
        raw = {"speech": False} if args.chime_only else {}
    elif args.chime_only:
        _err("channel not added: --chime-only applies to board channels")
        return USAGE
    try:
        params = normalize_channel(args.kind, {k: v for k, v in raw.items() if v is not None})
    except ChannelConfigError as e:
        _err(f"channel not added: {e}")
        return USAGE
    if args.credential_file:
        problem = credential_file_problem(args.credential_file, need_colon=args.kind == "telegram")
        if problem:
            _err(f"channel not added: {problem}")
            return USAGE

    def action(conn: sqlite3.Connection) -> int:
        channel = NotificationRepository(conn, SystemClock()).add_channel(
            args.name, args.kind, params, Severity(args.min_severity.upper()), _actor()
        )
        print(f"added {channel.kind} channel {channel.name} ({channel.id}) for {channel.min_severity.value} and above")
        print(f"send a test message with: sentinel notify test {channel.name}")
        if channel.kind == "board":
            print("the board speaks while its Sentinel app is open with voice alerts on (More tab)")
        return OK

    return _host_call(loaded, action)


def cmd_notify_list(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        channels = NotificationRepository(conn, SystemClock()).channels()
        if not channels:
            print("no remote channels (incidents are shown in the dashboard and on the board)")
            return OK
        print(f"{'NAME':<20} {'KIND':<9} {'MIN':<9} {'ENABLED':<8} {'LAST SUCCESS':<21} LAST FAILURE")
        for c in channels:
            failure = f"{c.last_failure_at} {c.last_error}" if c.last_failure_at else "-"
            print(
                f"{c.name:<20} {c.kind:<9} {c.min_severity.value:<9} {'yes' if c.enabled else 'no':<8} "
                f"{c.last_success_at or '-':<21} {failure}"
            )
        return OK

    return _host_call(loaded, action)


def cmd_notify_test(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        notes = NotificationRepository(conn, SystemClock())
        channel = notes.channel_by_name(args.name)
        if channel is None:
            raise ChannelError(f"unknown channel {args.name!r}")
        if channel.kind == "board":  # collected by the board, not sent from here
            if not channel.enabled:
                _err(f"channel {channel.name} is disabled; enable it first")
                return FAILED
            notes.enqueue_test(channel.id, SystemClock().now())
            print(f"test queued for {channel.name}: the board says it within about 15 s if its Sentinel app is open"
                  " with voice alerts on (see `sentinel notify list` for the result)")  # fmt: skip
            return OK
        notifier = Notifier(Database(loaded.settings.db_path), SystemClock(), notify_policy(loaded.settings))
        try:
            error = notifier.send_test(channel)
        finally:
            notifier.shutdown()
        if error:
            _err(f"test message to {channel.name} failed: {error}")
            return FAILED
        print(f"test message sent to {channel.name}")
        return OK

    return _host_call(loaded, action)


def cmd_notify_enable(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    enabled = args.notify_command == "enable"

    def action(conn: sqlite3.Connection) -> int:
        channel = NotificationRepository(conn, SystemClock()).set_channel_enabled(args.name, enabled, _actor())
        print(f"channel {channel.name} is {'enabled' if channel.enabled else 'disabled'}")
        return OK

    return _host_call(loaded, action)


def cmd_notify_set_credential(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    path = args.credential_file.resolve()

    def action(conn: sqlite3.Connection) -> int:
        repo = NotificationRepository(conn, SystemClock())
        channel = repo.channel_by_name(args.name)
        if channel is None:
            raise ChannelError(f"unknown channel {args.name!r}")
        if channel.kind == "webhook" and "credential_file" not in channel.params:
            _err("credential not changed: this webhook channel has no credential file")
            return USAGE
        problem = credential_file_problem(path, need_colon=channel.kind == "telegram")
        if problem:
            _err(f"credential not changed: {problem}")
            return USAGE
        repo.set_channel_credential(channel.name, str(path), _actor())
        print(f"channel {channel.name} now reads its credential from {path}")
        print(f"check it with: sentinel notify test {channel.name}")
        return OK

    return _host_call(loaded, action)


def cmd_notify_remove(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        channel = NotificationRepository(conn, SystemClock()).remove_channel(args.name, _actor())
        print(f"removed channel {channel.name} ({channel.id}) and its delivery history")
        return OK

    return _host_call(loaded, action)


def _load_profile_file(path: pathlib.Path) -> dict[str, Any] | None:
    import json

    from infra_sentinel.readiness import ProfileError, parse_profile

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        _err(f"cannot read {path}: {e.strerror or type(e).__name__}")
        return None
    except ValueError as e:
        _err(f"{path} is not valid JSON: {e}")
        return None
    try:
        return parse_profile(data)
    except ProfileError as e:
        _err(f"invalid profile in {path}:")
        for problem in e.problems:
            _err(f"  {problem}")
        return None


def _cmd_readiness_save(args: argparse.Namespace, loaded: LoadedSettings, create_only: bool) -> int:
    from infra_sentinel.readiness import unresolved_references

    definition = _load_profile_file(args.file)
    if definition is None:
        return USAGE

    def action(conn: sqlite3.Connection) -> int:
        repo = ReadinessRepository(conn, SystemClock())
        profile, created = repo.save_profile(definition, _actor(), create_only=create_only)
        print(
            f"{'added' if created else 'updated'} readiness profile {profile.name} "
            f"({len(definition['requirements'])} requirements, version {profile.definition_sha})"
        )
        for missing in unresolved_references(conn, SystemClock(), definition):
            print(f"  note: {missing} does not exist yet; it will evaluate UNKNOWN")
        return OK

    return _host_call(loaded, action)


def cmd_readiness_add(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    return _cmd_readiness_save(args, loaded, create_only=True)


def cmd_readiness_update(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    return _cmd_readiness_save(args, loaded, create_only=False)


def cmd_readiness_list(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        profiles = ReadinessRepository(conn, SystemClock()).profiles()
        if not profiles:
            print("no readiness profiles")
            return OK
        print(f"{'NAME':<22} {'VERDICT':<20} {'EVALUATED':<21} {'SCHEDULE':<9} TITLE")
        for p in profiles:
            schedule = f"{p.schedule_every_s} s" if p.schedule_every_s else "on demand"
            verdict = p.last_verdict.value if p.last_verdict else "-"
            print(f"{p.name:<22} {verdict:<20} {p.last_evaluated_at or '-':<21} {schedule:<9} {p.title}")
        return OK

    return _host_call(loaded, action)


def _print_results(results: Sequence[ResultRecord]) -> None:
    for r in results:
        flag = "M" if r.mandatory else "O"
        print(f"  {flag} {r.state.value:<8} {r.name:<24} {r.observed}")
        if r.state.value != "PASS":
            print(f"      why: {r.rationale}")
            if r.remediation:
                print(f"      fix: {r.remediation}")
    print("  (M = mandatory, O = optional)")


def _print_run(repo: ReadinessRepository, name: str, run: Any) -> None:
    from infra_sentinel.domain.readiness import changes

    refreshed = ", checks re-run first" if run.refreshed else ""
    print(f"{name}: {run.verdict.value}  (run {run.id}, {run.finished_at}, by {run.actor}{refreshed})")
    results = repo.results(run.id)
    _print_results(results)
    previous = repo.previous_run(run)
    if previous is not None:
        diff = changes(
            [(r.name, r.state.value) for r in repo.results(previous.id)], [(r.name, r.state.value) for r in results]
        )
        if diff:
            print(f"changes since run {previous.id} ({previous.verdict.value}):")
            for c in diff:
                print(f"  {c['name']}: {c['from'] or 'new'} -> {c['to'] or 'removed'}")
        else:
            print(f"no changes since run {previous.id}")


def cmd_readiness_run(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    from infra_sentinel.readiness import run_profile

    db = Database(loaded.settings.db_path)
    problem = _schema_ready(db)
    if problem:
        _err(problem)
        return USAGE
    try:
        outcome = run_profile(db, SystemClock(), loaded.settings, args.name, "cli", _actor(), refresh=args.refresh)
        with db.connect() as conn:
            _print_run(ReadinessRepository(conn, SystemClock()), args.name, outcome.run)
    except ReadinessError as e:
        _err(str(e))
        return FAILED
    except STORAGE_ERRORS as e:
        _err(f"database error: {e}")
        return FAILED
    verdict = outcome.run.verdict.value
    return {"READY": OK, "READY_WITH_WARNINGS": OK, "NOT_READY": FAILED}.get(verdict, NOT_DETERMINED)


def cmd_readiness_show(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        repo = ReadinessRepository(conn, SystemClock())
        profile = repo.profile_by_name(args.name)
        if profile is None:
            raise ReadinessError(f"unknown readiness profile {args.name!r}")
        print(f"{profile.name}: {profile.title} (version {profile.definition_sha}, updated {profile.updated_at})")
        run = repo.run(args.run) if args.run else next(iter(repo.runs(profile.id, 1)), None)
        if run is None or run.profile_id != profile.id:
            print("no run yet: `sentinel readiness run " + profile.name + "`" if not args.run else "no such run")
            return OK if not args.run else FAILED
        _print_run(repo, profile.name, run)
        history = repo.runs(profile.id, 10)
        print("recent runs: " + ", ".join(f"{r.id} {r.verdict.value}" for r in history))
        return OK

    return _host_call(loaded, action)


def cmd_readiness_export(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    import json

    def action(conn: sqlite3.Connection) -> int:
        profile = ReadinessRepository(conn, SystemClock()).profile_by_name(args.name)
        if profile is None:
            raise ReadinessError(f"unknown readiness profile {args.name!r}")
        print(json.dumps(profile.definition, indent=2))
        return OK

    return _host_call(loaded, action)


def cmd_readiness_remove(args: argparse.Namespace, loaded: LoadedSettings) -> int:
    def action(conn: sqlite3.Connection) -> int:
        profile = ReadinessRepository(conn, SystemClock()).remove_profile(args.name, _actor())
        print(f"removed readiness profile {profile.name} and its run history")
        return OK

    return _host_call(loaded, action)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sentinel", description="Infrastructure Sentinel core service")
    parser.add_argument("--version", action="version", version=f"infra-sentinel {__version__}")
    parser.add_argument(
        "--env-file",
        type=pathlib.Path,
        default=None,
        help="settings file (default: SENTINEL_ENV_FILE, else .env in a source checkout)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check-config", help="validate configuration and print it (secrets masked)")
    p.set_defaults(handler=cmd_check_config)

    p = sub.add_parser("serve", help="run the API server")
    p.add_argument("--migrate", action="store_true", help="apply pending schema migrations (with backup) first")
    p.set_defaults(handler=cmd_serve)

    db = sub.add_parser("db", help="database maintenance").add_subparsers(dest="db_command", required=True)
    db.add_parser("migrate", help="create the database or apply pending migrations").set_defaults(
        handler=cmd_db_migrate
    )
    db.add_parser("status", help="show the schema version").set_defaults(handler=cmd_db_status)
    db.add_parser("backup", help="write a consistent copy of the database").set_defaults(handler=cmd_db_backup)
    db.add_parser("backups", help="list backups, newest first").set_defaults(handler=cmd_db_backups)
    p = db.add_parser("restore", help="restore a backup (the current database is backed up first; safe while running)")
    p.add_argument("name", help="a backup file name from `sentinel db backups`")
    p.set_defaults(handler=cmd_db_restore)

    tok = sub.add_parser("token", help="manage API tokens").add_subparsers(dest="token_command", required=True)
    p = tok.add_parser("create", help="create a token (shown once, or written to --token-file)")
    p.add_argument("--name", required=True)
    p.add_argument("--scope", required=True, choices=[s.value for s in ISSUABLE_SCOPES])
    p.add_argument(
        "--token-file",
        type=pathlib.Path,
        help="write the token to this new file (mode 600) instead of printing it; never overwrites a file",
    )
    p.set_defaults(handler=cmd_token_create)
    p = tok.add_parser("list", help="list tokens (never shows token values)")
    p.add_argument("--all", action="store_true", help="include revoked tokens")
    p.set_defaults(handler=cmd_token_list)
    p = tok.add_parser("revoke", help="revoke a token immediately")
    p.add_argument("token_id")
    p.set_defaults(handler=cmd_token_revoke)

    dev = sub.add_parser("device", help="boards running the Sentinel console").add_subparsers(
        dest="device_command", required=True
    )
    p = dev.add_parser("pair-code", help="a one-time code that pairs a board (shown once; ADR-0023)")
    p.add_argument("--name", required=True, help="the board's name; its device token gets this name")
    p.add_argument("--ttl-min", type=_ttl_minutes, default=DEFAULT_TTL_MIN,
                   help=f"minutes the code works ({MIN_TTL_MIN}-{MAX_TTL_MIN}, default {DEFAULT_TTL_MIN})")  # fmt: skip
    p.set_defaults(handler=cmd_device_pair_code)

    host = sub.add_parser("host", help="manage monitored hosts").add_subparsers(dest="host_command", required=True)
    p = host.add_parser("add", help="add a host and issue its agent token (shown once, or written to --token-file)")
    p.add_argument("--name", required=True, help="letters, digits, '.', '_' or '-' (shown on the board)")
    p.add_argument("--role", default="", help="free text, e.g. 'Test harness' or 'Jenkins'")
    p.add_argument("--token-file", type=pathlib.Path, help="write the agent token to this new file (mode 600)")
    p.set_defaults(handler=cmd_host_add)
    host.add_parser("list", help="list hosts and their state").set_defaults(handler=cmd_host_list)
    p = host.add_parser("rotate-token", help="revoke the host's agent token and issue a new one")
    p.add_argument("name")
    p.add_argument("--token-file", type=pathlib.Path, help="write the new token to this new file (mode 600)")
    p.set_defaults(handler=cmd_host_rotate)
    for verb in ("disable", "enable"):
        p = host.add_parser(verb, help=f"{verb} monitoring of a host")
        p.add_argument("name")
        p.set_defaults(handler=cmd_host_enable)
    p = host.add_parser("remove", help="delete a host, its samples and events (its agent token is revoked)")
    p.add_argument("name")
    p.set_defaults(handler=cmd_host_remove)
    p = host.add_parser("rename", help="give a host another name (agent, token and history stay; profiles follow)")
    p.add_argument("name")
    p.add_argument("new_name")
    p.set_defaults(handler=cmd_host_rename)
    p = host.add_parser("set-role", help="change a host's role (free text; empty to clear)")
    p.add_argument("name")
    p.add_argument("role")
    p.set_defaults(handler=cmd_host_set_role)

    chk = sub.add_parser("check", help="manage service checks").add_subparsers(dest="check_command", required=True)
    p = chk.add_parser("add", help="add an HTTP, TCP, DNS, ping or Jenkins check (target must be allowlisted)")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=["http", "tcp", "dns", "ping", "jenkins"])
    p.add_argument("--target", required=True, help="URL (http, jenkins), host:port (tcp), name (dns), host (ping)")
    p.add_argument("--interval", type=int, default=60, help="seconds between runs (default 60)")
    p.add_argument("--timeout", type=int, default=10, help="seconds per run (default 10)")
    p.add_argument("--host", help="show the check under this host from the inventory")
    p.add_argument("--expect-status", type=_csv_ints, help="http: accepted status codes, e.g. 200,204")
    p.add_argument("--latency-warn-ms", type=int, help="http/tcp/ping: warn above this latency")
    p.add_argument("--contains", help="http: text the response body must contain")
    p.add_argument("--capture", action="append", help="http: a JSON field to record, e.g. version (repeatable)")
    p.add_argument("--expect-address", action="append", help="dns: an address the name must resolve to")
    p.add_argument("--count", type=int, help="ping: echo requests per run (default 3)")
    p.add_argument("--jobs", help="jenkins: critical jobs, comma separated (folders as a/b)")
    p.add_argument("--credential-file", type=pathlib.Path, help="jenkins: mode-600 file with user:api-token")
    p.add_argument("--queue-warn", type=int, help="jenkins: warn when the queue is longer (default 10)")
    p.add_argument("--max-success-age-h", type=int, help="jenkins: warn when a job has not succeeded for this long")
    p.add_argument("--long-build-min", type=int, help="jenkins: warn when a build runs longer (default 180)")
    p.set_defaults(handler=cmd_check_add)
    chk.add_parser("list", help="list checks, state and last result").set_defaults(handler=cmd_check_list)
    p = chk.add_parser("run", help="run a check now and record the result (exit 0 only on PASS)")
    p.add_argument("name")
    p.set_defaults(handler=cmd_check_run)
    for verb in ("disable", "enable"):
        p = chk.add_parser(verb, help=f"{verb} a check")
        p.add_argument("name")
        p.set_defaults(handler=cmd_check_enable)
    p = chk.add_parser("remove", help="delete a check with its results and events (re-add it to change it)")
    p.add_argument("name")
    p.set_defaults(handler=cmd_check_remove)

    inc = sub.add_parser("incident", help="incidents").add_subparsers(dest="incident_command", required=True)
    p = inc.add_parser("list", help="active incidents (--all: also resolved)")
    p.add_argument("--all", action="store_true")
    p.set_defaults(handler=cmd_incident_list)
    p = inc.add_parser("show", help="one incident with its timeline and notifications")
    p.add_argument("id")
    p.set_defaults(handler=cmd_incident_show)
    p = inc.add_parser("ack", help="acknowledge an active incident (stops reminders)")
    p.add_argument("id")
    p.add_argument("--note", help="optional note, up to 200 characters")
    p.set_defaults(handler=cmd_incident_ack)

    nfy = sub.add_parser("notify", help="remote notification channels").add_subparsers(
        dest="notify_command", required=True
    )
    p = nfy.add_parser("add", help="add a webhook, Telegram or board (spoken alerts) channel")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=["webhook", "telegram", "board"])
    p.add_argument("--chime-only", action="store_true", help="board: a chime and the text, no spoken sentence")
    p.add_argument("--url", help="webhook: the URL to POST to")
    p.add_argument("--chat-id", help="telegram: numeric chat id or @channelname")
    p.add_argument("--credential-file", type=pathlib.Path,
                   help="mode-600 file: telegram bot token, or a webhook bearer token")  # fmt: skip
    p.add_argument("--min-severity", choices=["warning", "critical"], default="warning",
                   help="send incidents of this severity and above (default warning)")  # fmt: skip
    p.set_defaults(handler=cmd_notify_add)
    nfy.add_parser("list", help="channels and their delivery status").set_defaults(handler=cmd_notify_list)
    p = nfy.add_parser("test", help="send a test message now (exit 0 only if delivered)")
    p.add_argument("name")
    p.set_defaults(handler=cmd_notify_test)
    for verb in ("disable", "enable"):
        p = nfy.add_parser(verb, help=f"{verb} a channel")
        p.add_argument("name")
        p.set_defaults(handler=cmd_notify_enable)
    p = nfy.add_parser("remove", help="delete a channel and its delivery history")
    p.add_argument("name")
    p.set_defaults(handler=cmd_notify_remove)
    p = nfy.add_parser("set-credential", help="point a channel at another mode-600 credential file (after a move)")
    p.add_argument("name")
    p.add_argument("--credential-file", type=pathlib.Path, required=True)
    p.set_defaults(handler=cmd_notify_set_credential)

    rdy = sub.add_parser("readiness", help="readiness profiles and runs").add_subparsers(
        dest="readiness_command", required=True
    )
    p = rdy.add_parser("add", help="add a profile from a JSON file")
    p.add_argument("--file", type=pathlib.Path, required=True)
    p.set_defaults(handler=cmd_readiness_add)
    p = rdy.add_parser("update", help="replace a profile's definition from a JSON file (history is kept)")
    p.add_argument("--file", type=pathlib.Path, required=True)
    p.set_defaults(handler=cmd_readiness_update)
    rdy.add_parser("list", help="profiles and their latest verdict").set_defaults(handler=cmd_readiness_list)
    p = rdy.add_parser("run", help="evaluate a profile now (exit 0 ready, 1 not ready, 3 unknown)")
    p.add_argument("name")
    p.add_argument("--refresh", action="store_true", help="re-run the referenced checks first")
    p.set_defaults(handler=cmd_readiness_run)
    p = rdy.add_parser("show", help="the latest (or a given) run with explanations and changes")
    p.add_argument("name")
    p.add_argument("--run", type=int, help="a run id")
    p.set_defaults(handler=cmd_readiness_show)
    p = rdy.add_parser("export", help="print a profile's definition as JSON")
    p.add_argument("name")
    p.set_defaults(handler=cmd_readiness_export)
    p = rdy.add_parser("remove", help="delete a profile and its run history")
    p.add_argument("name")
    p.set_defaults(handler=cmd_readiness_remove)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        loaded = load_settings(args.env_file)
    except ConfigError as e:
        _err("configuration error:")
        for problem in e.problems:
            _err(f"  {problem}")
        return USAGE
    handler: Handler = args.handler
    return handler(args, loaded)
