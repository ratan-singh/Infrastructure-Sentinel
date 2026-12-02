"""Scoped bearer-token authentication (ADR-0004)."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Response

import infra_sentinel.db.connection as connection
from conftest import bearer
from infra_sentinel.clock import FixedClock
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.tokens import TokenError, TokenRepository
from infra_sentinel.security.tokens import Scope, generate_token, hash_token

ADMIN_ONLY = "/api/v1/status/self"
DEVICE = "/api/v1/device/summary"
MakeToken = Callable[..., tuple[str, str]]


def _assert_unauthorized(response: Response) -> None:
    assert response.status_code == 401
    assert response.json() == {"error": {"code": "unauthorized", "message": "missing or invalid bearer token"}}
    assert response.headers["www-authenticate"] == "Bearer"


def test_token_format() -> None:
    a, b = generate_token(), generate_token()
    assert re.fullmatch(r"sntl_[A-Za-z0-9_-]{43}", a) and a != b
    assert re.fullmatch(r"[0-9a-f]{64}", hash_token(a))


def test_missing_token(app_client: TestClient) -> None:
    _assert_unauthorized(app_client.get(ADMIN_ONLY))


@pytest.mark.parametrize(
    "header",
    [
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer   ",
        "Bearer not-a-sentinel-token",
        "Bearer sntl_short",
        "Token sntl_" + "a" * 43,
    ],
)
def test_malformed_credentials(app_client: TestClient, header: str) -> None:
    _assert_unauthorized(app_client.get(ADMIN_ONLY, headers={"Authorization": header}))


def test_unknown_well_formed_token(app_client: TestClient) -> None:
    _assert_unauthorized(app_client.get(ADMIN_ONLY, headers=bearer(generate_token())))


def test_revocation_is_immediate(
    app_client: TestClient, db: Database, clock: FixedClock, make_token: MakeToken
) -> None:
    token_id, token = make_token(Scope.ADMIN)
    assert app_client.get(ADMIN_ONLY, headers=bearer(token)).status_code == 200
    with db.connect() as conn:
        TokenRepository(conn, clock).revoke(token_id, "test")
    _assert_unauthorized(app_client.get(ADMIN_ONLY, headers=bearer(token)))


def test_device_scope_cannot_use_admin_endpoint(app_client: TestClient, device_token: str) -> None:
    response = app_client.get(ADMIN_ONLY, headers=bearer(device_token))
    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": "forbidden", "message": "token scope 'device' does not allow this endpoint"}
    }


def test_scopes_on_device_endpoint(app_client: TestClient, device_token: str, admin_token: str) -> None:
    assert app_client.get(DEVICE, headers=bearer(device_token)).status_code == 200
    assert app_client.get(DEVICE, headers=bearer(admin_token)).status_code == 200  # admin may call everything


def test_scheme_is_case_insensitive(app_client: TestClient, admin_token: str) -> None:
    assert app_client.get(ADMIN_ONLY, headers={"Authorization": f"bearer {admin_token}"}).status_code == 200


def test_token_stored_only_as_hash(db: Database, make_token: MakeToken) -> None:
    _, token = make_token(Scope.DEVICE)
    stored = b"".join(p.read_bytes() for p in db.path.parent.glob(db.path.name + "*"))
    assert token.encode() not in stored
    assert hash_token(token).encode() in stored


@pytest.mark.parametrize("scope", [Scope.AGENT, Scope.READ])
def test_reserved_scopes_are_not_issued(db: Database, clock: FixedClock, scope: Scope) -> None:
    with db.connect() as conn, pytest.raises(TokenError, match="reserved"):
        TokenRepository(conn, clock).create("x", scope, "test")


def test_lifecycle_is_audited_without_secrets(db: Database, clock: FixedClock) -> None:
    with db.connect() as conn:
        repo = TokenRepository(conn, clock)
        record, token = repo.create("board", Scope.DEVICE, "cli:tester")
        repo.revoke(record.id, "cli:tester")
        with pytest.raises(TokenError, match="already revoked"):
            repo.revoke(record.id, "cli:tester")
        events = AuditRepository(conn, clock).list_events(ref=record.id)
    assert [(e.event, e.actor, e.data) for e in reversed(events)] == [
        ("token.created", "cli:tester", {"name": "board", "scope": "device"}),
        ("token.revoked", "cli:tester", {}),
    ]
    assert token not in repr(events)


def test_last_used_is_recorded_at_most_once_a_minute(
    app_client: TestClient, db: Database, clock: FixedClock, make_token: MakeToken
) -> None:
    token_id, token = make_token(Scope.DEVICE)

    def last_used() -> str | None:
        with db.connect() as conn:
            record = TokenRepository(conn, clock).get(token_id)
        assert record is not None
        return record.last_used_at

    app_client.get(DEVICE, headers=bearer(token))
    assert last_used() == "2026-11-24T10:00:00Z"
    clock.advance(dt.timedelta(seconds=30))
    app_client.get(DEVICE, headers=bearer(token))
    assert last_used() == "2026-11-24T10:00:00Z"
    clock.advance(dt.timedelta(seconds=31))
    app_client.get(DEVICE, headers=bearer(token))
    assert last_used() == "2026-11-24T10:01:01Z"


def test_fails_closed_when_token_store_is_unreadable(app_client: TestClient, db: Database, device_token: str) -> None:
    for path in db.path.parent.glob(db.path.name + "*"):
        Path(path).unlink()
    response = app_client.get(DEVICE, headers=bearer(device_token))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_unavailable"
    assert not db.path.exists()  # the request did not recreate an empty database


def test_too_old_sqlite_fails_closed(
    app_client: TestClient, device_token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # F2: the version check raises a sqlite3 error, so authentication answers 503 like any unreadable token store.
    monkeypatch.setattr(connection, "MIN_SQLITE_VERSION", (99, 0, 0))
    response = app_client.get(DEVICE, headers=bearer(device_token))
    assert response.status_code == 503 and response.json()["error"]["code"] == "auth_unavailable"
