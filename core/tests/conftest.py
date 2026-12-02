"""Shared fixtures.

Network isolation (a safeguard since S0): every test runs with a guard that refuses any socket connection or name
lookup that is not loopback (127.0.0.0/8, ::1, localhost). The API tests use FastAPI's in-process client, which opens
no sockets at all.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from infra_sentinel.app import create_app
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings, load_settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import migrate
from infra_sentinel.db.repositories.tokens import TokenRepository
from infra_sentinel.security.tokens import Scope

T0 = dt.datetime(2026, 11, 24, 10, 0, 0, tzinfo=dt.UTC)


class NetworkBlockedError(RuntimeError):
    pass


def _is_loopback(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode()
    if not isinstance(host, str):
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_sendto = socket.socket.sendto
    real_getaddrinfo = socket.getaddrinfo

    def check(sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address[0]):
            raise NetworkBlockedError(f"S0 tests may only use loopback; blocked connection to {address[0]!r}")

    def connect(self: socket.socket, address: Any) -> None:
        check(self, address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check(self, address)
        return real_connect_ex(self, address)

    def sendto(self: socket.socket, data: Any, *args: Any) -> int:
        check(self, args[-1])
        return real_sendto(self, data, *args)  # type: ignore[call-overload,no-any-return]

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _is_loopback(host):
            raise NetworkBlockedError(f"S0 tests may only use loopback; blocked name lookup of {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", sendto)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No SENTINEL_* variable from the developer's shell may influence a test."""
    for key in list(os.environ):
        if key.startswith("SENTINEL_"):
            monkeypatch.delenv(key)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(tmp_path / "absent.env", data_dir=tmp_path / "data").settings


@pytest.fixture
def db(settings: Settings, clock: FixedClock) -> Database:
    database = Database(settings.db_path)
    migrate(database, settings.backups_dir, clock, "test")
    return database


@pytest.fixture
def make_token(db: Database, clock: FixedClock) -> Callable[[Scope], tuple[str, str]]:
    """Creates a token; returns (token_id, token)."""

    def make(scope: Scope, name: str = "test") -> tuple[str, str]:
        with db.connect() as conn:
            record, token = TokenRepository(conn, clock).create(name, scope, "test")
        return record.id, token

    return make


@pytest.fixture
def admin_token(make_token: Callable[[Scope], tuple[str, str]]) -> str:
    return make_token(Scope.ADMIN)[1]


@pytest.fixture
def device_token(make_token: Callable[[Scope], tuple[str, str]]) -> str:
    return make_token(Scope.DEVICE)[1]


@pytest.fixture
def app_client(settings: Settings, db: Database, clock: FixedClock) -> Iterator[TestClient]:
    # No live scheduler: monitoring is driven explicitly (Scheduler.tick / evaluate_hosts) so tests stay exact.
    with TestClient(create_app(settings, clock=clock, run_scheduler=False), raise_server_exceptions=False) as client:
        yield client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
