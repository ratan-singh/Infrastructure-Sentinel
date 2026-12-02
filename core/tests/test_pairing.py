"""Pairing a board with a one-time code (ADR-0023): the codes, their storage and lifetime, the admin endpoints, the
board's exchange without a token, its limits, the audit trail and logs, the CLI and schema 10."""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import io
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

import infra_sentinel.cli as cli
import infra_sentinel.db.repositories.pairing as pairing_repo
from conftest import bearer
from infra_sentinel.api.deps import RateLimiter
from infra_sentinel.api.pairing import PAIR_REFUSED
from infra_sentinel.clock import FixedClock, SystemClock
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import load_migrations, migrate, schema_status
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.pairing import Paired, PairingRepository
from infra_sentinel.db.repositories.tokens import TokenRepository
from infra_sentinel.log import configure_logging
from infra_sentinel.security.pairing import (
    CODE_ALPHABET,
    board_server_url,
    format_code,
    generate_code,
    hash_code,
    normalize_code,
)
from infra_sentinel.security.tokens import Scope

CODES = "/api/v1/device/pair-codes"
PAIR = "/api/v1/device/pair"
SUMMARY = "/api/v1/device/summary"
SHOWN = re.compile(r"[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}")
UNKNOWN = "ZZZZ-ZZZZ"  # well formed; the tests never create it (they fix the generator when it matters)


class Tick:
    """A monotonic clock for the rate limiters, moved by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def tick(app_client: TestClient) -> Tick:
    t = Tick()
    app = app_client.app
    rt = app.state.runtime  # type: ignore[attr-defined]
    app.state.runtime = dataclasses.replace(  # type: ignore[attr-defined]
        rt, auth_failures=RateLimiter(20, 60.0, t), pair_attempts=RateLimiter(5, 60.0, t)
    )
    return t


@pytest.fixture
def json_log() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    yield stream
    root = logging.getLogger()
    for handler in list(root.handlers):
        if handler.get_name() == "infra_sentinel":
            root.removeHandler(handler)


def new_code(client: TestClient, admin_token: str, name: str = "lab-board", **extra: object) -> dict[str, Any]:
    response = client.post(CODES, json={"name": name, **extra}, headers=bearer(admin_token))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def pair(client: TestClient, code: object) -> Response:
    return client.post(PAIR, json={"code": code})


def assert_refused(response: Response) -> None:
    assert response.status_code == 401
    assert response.json() == {"error": {"code": "unauthorized", "message": PAIR_REFUSED}}


# --- The codes ------------------------------------------------------------------------------------------------------


def test_codes_are_eight_crockford_characters_shown_with_a_dash() -> None:
    assert CODE_ALPHABET == "0123456789ABCDEFGHJKMNPQRSTVWXYZ" and len(CODE_ALPHABET) == 32  # 5 bits each: 40 bits
    codes = {generate_code() for _ in range(200)}
    assert len(codes) == 200
    for code in codes:
        assert len(code) == 8 and set(code) <= set(CODE_ALPHABET) and not set(code) & set("ILOU")
        assert SHOWN.fullmatch(format_code(code)) and normalize_code(format_code(code)) == code
    assert format_code("ABCD2345") == "ABCD-2345"


@pytest.mark.parametrize(
    ("typed", "meant"),
    [
        ("ABCD-2345", "ABCD2345"),
        ("abcd-2345", "ABCD2345"),
        ("ABCD2345", "ABCD2345"),
        ("  ab cd - 23 45\n", "ABCD2345"),
        ("A-B-C-D-2-3-4-5", "ABCD2345"),
        ("oOiI-lL01", "00111101"),  # O is read as 0, I and L as 1
    ],
)
def test_typed_codes_are_normalised(typed: str, meant: str) -> None:
    assert normalize_code(typed) == meant


@pytest.mark.parametrize(
    "typed", ["", "ABCD-234", "ABCD-23456", "ABCU-2345", "ABCD_2345", "ABCD.2345", "ÄBCD-2345", "A" * 40, "sntl_x"]
)
def test_what_cannot_be_a_code_is_refused(typed: str) -> None:
    assert normalize_code(typed) is None


def test_only_the_sha256_is_kept() -> None:
    assert hash_code("ABCD2345") == hashlib.sha256(b"ABCD2345").hexdigest()


def test_suggested_server_address() -> None:
    assert board_server_url(["198.51.100.50"], 8710) == "http://198.51.100.50:8710"
    assert board_server_url(["127.0.0.1", "0.0.0.0", "203.0.113.2"], 8710) == "http://203.0.113.2:8710"  # noqa: S104
    assert board_server_url(["sentinel.lab"], 8711) == "http://sentinel.lab:8711"
    assert board_server_url(["fe80::1"], 8710) == "http://[fe80::1]:8710"
    assert board_server_url([None, "localhost", "::1", "127.0.0.1"], 8710) == "http://<Sentinel address>:8710"


# --- Creating, listing and cancelling (admin) -----------------------------------------------------------------------


def test_a_code_is_shown_once_and_stored_only_as_its_hash(
    app_client: TestClient, db: Database, admin_token: str
) -> None:
    created = new_code(app_client, admin_token)
    shown = str(created["code"])
    assert SHOWN.fullmatch(shown)
    record = created["record"]
    assert re.fullmatch(r"pc_[0-9a-f]{8}", record["id"])
    assert {k: record[k] for k in ("name", "created_at", "created_by", "expires_at", "expires_in_s", "state")} == {
        "name": "lab-board",
        "created_at": "2026-11-24T10:00:00Z",
        "created_by": "token:test",
        "expires_at": "2026-11-24T10:10:00Z",
        "expires_in_s": 600,
        "state": "unused",
    }
    assert created["server"] == "http://testserver:8710"  # the address the admin used (the test client's)
    listing = app_client.get(CODES, headers=bearer(admin_token))
    assert listing.json()["max_unused"] == 5 and [c["id"] for c in listing.json()["codes"]] == [record["id"]]
    plain = shown.replace("-", "")
    assert shown not in listing.text and plain not in listing.text
    stored = b"".join(p.read_bytes() for p in db.path.parent.glob(db.path.name + "*"))
    assert shown.encode() not in stored and plain.encode() not in stored
    assert hash_code(plain).encode() in stored


def test_lifetime_and_name_are_checked(app_client: TestClient, admin_token: str) -> None:
    h = bearer(admin_token)
    for body in (
        {"name": "b", "ttl_min": 0},
        {"name": "b", "ttl_min": 61},
        {"name": "b", "ttl_min": "soon"},
        {"name": ""},
        {"name": "x" * 65},
        {"name": "b", "scope": "admin"},
        {},
    ):
        assert app_client.post(CODES, json=body, headers=h).status_code == 422, body
    blank = app_client.post(CODES, json={"name": "   "}, headers=h)
    assert (
        blank.status_code == 422 and blank.json()["error"]["message"] == "board name must be 1-64 printable characters"
    )
    assert new_code(app_client, admin_token, ttl_min=1)["record"]["expires_at"] == "2026-11-24T10:01:00Z"
    assert new_code(app_client, admin_token, ttl_min=60)["record"]["expires_in_s"] == 3600


def test_at_most_five_unused_codes(app_client: TestClient, admin_token: str, clock: FixedClock, tick: Tick) -> None:
    h = bearer(admin_token)
    first = [new_code(app_client, admin_token, f"board-{i}") for i in range(5)]
    refused = app_client.post(CODES, json={"name": "board-5"}, headers=h)
    assert refused.status_code == 409
    assert refused.json()["error"]["message"] == (
        "at most 5 unused pairing codes may exist; cancel one or wait for one to expire"
    )
    cancelled = first[0]["record"]["id"]
    assert app_client.post(f"{CODES}/{cancelled}/cancel", headers=h).status_code == 200
    replacement = new_code(app_client, admin_token, "board-5")  # a cancelled code no longer counts
    assert pair(app_client, replacement["code"]).status_code == 200  # nor does a used one
    new_code(app_client, admin_token, "board-6")
    assert app_client.post(CODES, json={"name": "board-7"}, headers=h).status_code == 409
    clock.advance(dt.timedelta(minutes=10))  # nor do expired ones
    assert app_client.get(CODES, headers=h).json()["codes"] == []
    for i in range(5):
        new_code(app_client, admin_token, f"later-{i}")


def test_cancel(app_client: TestClient, admin_token: str, tick: Tick) -> None:
    h = bearer(admin_token)
    created = new_code(app_client, admin_token)
    code_id = created["record"]["id"]
    cancelled = app_client.post(f"{CODES}/{code_id}/cancel", headers=h)
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "cancelled" and cancelled.json()["cancelled_by"] == "token:test"
    assert app_client.get(CODES, headers=h).json()["codes"] == []
    again = app_client.post(f"{CODES}/{code_id}/cancel", headers=h)
    assert again.status_code == 409 and "is cancelled" in again.json()["error"]["message"]
    assert app_client.post(f"{CODES}/pc_00000000/cancel", headers=h).status_code == 404
    assert_refused(pair(app_client, created["code"]))  # a cancelled code pairs nothing
    used = new_code(app_client, admin_token)
    assert pair(app_client, used["code"]).status_code == 200
    late = app_client.post(f"{CODES}/{used['record']['id']}/cancel", headers=h)
    assert late.status_code == 409 and "is used" in late.json()["error"]["message"]


def test_only_an_admin_manages_codes(app_client: TestClient, admin_token: str, device_token: str) -> None:
    code_id = new_code(app_client, admin_token)["record"]["id"]
    calls = [("POST", CODES, {"name": "x"}), ("GET", CODES, None), ("POST", f"{CODES}/{code_id}/cancel", None)]
    for method, path, body in calls:
        forbidden = app_client.request(method, path, json=body, headers=bearer(device_token))
        assert forbidden.status_code == 403, path
        assert app_client.request(method, path, json=body).status_code == 401, path
    assert len(app_client.get(CODES, headers=bearer(admin_token)).json()["codes"]) == 1  # nothing was created


# --- The board's exchange (no token) --------------------------------------------------------------------------------


def test_a_code_becomes_a_working_device_token(app_client: TestClient, admin_token: str) -> None:
    created = new_code(app_client, admin_token)
    code_id = created["record"]["id"]
    response = pair(app_client, created["code"])  # no Authorization header
    assert response.status_code == 200 and response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    response.content.decode("ascii")
    body = response.json()
    assert set(body) == {"token", "token_id", "name"} and body["name"] == "lab-board"
    assert re.fullmatch(r"sntl_[A-Za-z0-9_-]{43}", body["token"])
    # An ordinary device token: reads the board's endpoints, nothing else; listed and revocable like any other.
    assert app_client.get(SUMMARY, headers=bearer(body["token"])).status_code == 200
    assert app_client.get("/api/v1/status/self", headers=bearer(body["token"])).status_code == 403
    assert app_client.get(CODES, headers=bearer(body["token"])).status_code == 403
    tokens = {t["id"]: t for t in app_client.get("/api/v1/tokens", headers=bearer(admin_token)).json()["tokens"]}
    issued = tokens[body["token_id"]]
    assert (issued["name"], issued["scope"], issued["created_by"]) == ("lab-board", "device", f"pair:{code_id}")
    assert app_client.get(CODES, headers=bearer(admin_token)).json()["codes"] == []
    revoke = app_client.post(f"/api/v1/tokens/{body['token_id']}/revoke", headers=bearer(admin_token))
    assert revoke.status_code == 200
    assert app_client.get(SUMMARY, headers=bearer(body["token"])).status_code == 401


@pytest.mark.parametrize("typed", ["01km-1z0a", "OIKM LZOA", " oikm-lz0a\n", "01-KM-1Z-0A", "01KM1Z0A"])
def test_the_code_may_be_typed_loosely(
    app_client: TestClient, admin_token: str, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    monkeypatch.setattr(pairing_repo, "generate_code", lambda: "01KM1Z0A")
    assert new_code(app_client, admin_token)["code"] == "01KM-1Z0A"
    assert pair(app_client, typed).status_code == 200


def test_a_code_works_once(app_client: TestClient, admin_token: str, tick: Tick) -> None:
    created = new_code(app_client, admin_token)
    assert pair(app_client, created["code"]).status_code == 200
    assert_refused(pair(app_client, created["code"]))
    tokens = app_client.get("/api/v1/tokens", headers=bearer(admin_token)).json()["tokens"]
    assert [t["name"] for t in tokens if t["scope"] == "device"] == ["lab-board"]  # one token, not two


def test_a_code_expires(app_client: TestClient, admin_token: str, clock: FixedClock, tick: Tick) -> None:
    early, late = new_code(app_client, admin_token, "early"), new_code(app_client, admin_token, "late")
    clock.advance(dt.timedelta(minutes=9, seconds=59))
    assert pair(app_client, early["code"]).status_code == 200
    clock.advance(dt.timedelta(seconds=1))
    assert_refused(pair(app_client, late["code"]))
    cancel = app_client.post(f"{CODES}/{late['record']['id']}/cancel", headers=bearer(admin_token))
    assert cancel.status_code == 409 and "is expired" in cancel.json()["error"]["message"]


def test_every_refusal_is_the_same_401(app_client: TestClient, admin_token: str, clock: FixedClock, tick: Tick) -> None:
    for typed in (UNKNOWN, "not a code", "", "ABCU-2345", "sntl_" + "a" * 43):
        assert_refused(pair(app_client, typed))
    tick.now += 61
    assert pair(app_client, 12345678).status_code == 422  # not a string: a malformed request, not an attempt
    assert app_client.post(PAIR, json={"code": "ABCD-2345", "token": "x"}).status_code == 422
    assert app_client.post(PAIR, json={}).status_code == 422


def test_attempts_are_limited_per_client(app_client: TestClient, admin_token: str, tick: Tick) -> None:
    created = new_code(app_client, admin_token)
    for _ in range(5):
        assert_refused(pair(app_client, UNKNOWN))
    limited = pair(app_client, created["code"])  # even the right code: 5 attempts a minute
    assert limited.status_code == 429 and limited.headers["retry-after"] == "60"
    assert limited.json()["error"] == {
        "code": "too_many_requests",
        "message": "too many pairing attempts; wait a minute",
    }
    tick.now += 61
    assert pair(app_client, created["code"]).status_code == 200


def test_failures_count_towards_the_auth_lockout(app_client: TestClient, admin_token: str, tick: Tick) -> None:
    created = new_code(app_client, admin_token)
    for _ in range(5):
        assert_refused(pair(app_client, UNKNOWN))
    bad = bearer("sntl_" + "B" * 43)
    for _ in range(15):
        assert app_client.get("/api/v1/status/self", headers=bad).status_code == 401
    # 5 pairing failures + 15 bad tokens = 20: the client is locked out, even with a valid admin token.
    assert app_client.get("/api/v1/status/self", headers=bearer(admin_token)).status_code == 429
    tick.now += 61
    for _ in range(20):
        assert app_client.get("/api/v1/status/self", headers=bad).status_code == 401
    locked = pair(app_client, created["code"])
    assert locked.status_code == 429 and locked.headers["retry-after"] == "60"
    assert locked.json()["error"]["message"] == "too many failed authentication attempts; try again later"
    tick.now += 61
    codes = app_client.get(CODES, headers=bearer(admin_token)).json()["codes"]
    assert [c["state"] for c in codes] == ["unused"]  # refused before the code was looked at
    assert pair(app_client, created["code"]).status_code == 200


def test_unreadable_database_fails_closed(app_client: TestClient, db: Database, admin_token: str) -> None:
    created = new_code(app_client, admin_token)
    for path in db.path.parent.glob(db.path.name + "*"):
        Path(path).unlink()
    response = pair(app_client, created["code"])
    assert response.status_code == 503 and response.json()["error"]["code"] == "auth_unavailable"
    assert not db.path.exists()


# --- Audit trail and logs -------------------------------------------------------------------------------------------


def test_audit_and_logs_never_hold_a_code_or_token(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, tick: Tick, json_log: io.StringIO
) -> None:
    h = bearer(admin_token)
    created, other = new_code(app_client, admin_token), new_code(app_client, admin_token, "spare")
    code_id, other_id = created["record"]["id"], other["record"]["id"]
    app_client.post(f"{CODES}/{other_id}/cancel", headers=h)
    assert_refused(pair(app_client, "QQQQ-RRRR"))
    paired = pair(app_client, created["code"]).json()
    with db.connect() as conn:
        # Everything after the test's own setup (migrations and the admin token, by actor "test").
        events = [e for e in reversed(AuditRepository(conn, clock).list_events()) if e.actor != "test"]
    assert [(e.event, e.actor, e.ref, e.data) for e in events] == [
        ("pair_code.created", "token:test", code_id, {"name": "lab-board", "expires_at": "2026-11-24T10:10:00Z"}),
        ("pair_code.created", "token:test", other_id, {"name": "spare", "expires_at": "2026-11-24T10:10:00Z"}),
        ("pair_code.cancelled", "token:test", other_id, {"name": "spare"}),
        ("token.created", f"pair:{code_id}", paired["token_id"], {"name": "lab-board", "scope": "device"}),
        (
            "device.paired",
            f"pair:{code_id}",
            code_id,
            {"token_id": paired["token_id"], "name": "lab-board", "client": "testclient"},
        ),
    ]
    secrets = [str(created["code"]), str(created["code"]).replace("-", ""), str(other["code"]), paired["token"]]
    secrets += ["QQQQ-RRRR", "QQQQRRRR"]
    audit_text = json.dumps([e.data for e in events]) + repr(events)
    log_text = json_log.getvalue()
    for secret in secrets:
        assert secret not in audit_text and secret not in log_text
    lines = [json.loads(line) for line in log_text.splitlines() if line.strip()]
    rejected = [line for line in lines if line["msg"] == "pairing rejected"]
    assert [(r["reason"], r["code_id"]) for r in rejected] == [("unknown", None)]
    [ok] = [line for line in lines if line["msg"] == "board paired"]  # logged at INFO, as in production
    assert (ok["code_id"], ok["token_id"], ok["board"]) == (code_id, paired["token_id"], "lab-board")


# --- CLI ------------------------------------------------------------------------------------------------------------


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


def test_cli_pair_code(capsys: pytest.CaptureFixture[str], env_args: list[str], tmp_path: Path) -> None:
    code, _, err = run(capsys, *env_args, "device", "pair-code", "--name", "lab-board")
    assert code == 2 and "run `sentinel db migrate` first" in err
    run(capsys, *env_args, "db", "migrate")
    code, out, err = run(capsys, *env_args, "device", "pair-code", "--name", "lab-board", "--ttl-min", "15")
    assert code == 0 and err == ""
    [shown] = set(SHOWN.findall(out))
    assert f"\n    {shown}\n" in out
    assert re.search(r"expires at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ \(in 15 min\)", out)
    assert "Vibe Mode > Settings > Shared information" in out
    assert "  sentinel_server = http://<Sentinel address>:8710\n" in out  # loopback core: the person fills it in
    assert f"  sentinel_code   = {shown}\n" in out
    assert "shown only now" in out
    db = Database(tmp_path / "data" / "sentinel.sqlite3")
    with db.connect() as conn:
        outcome = PairingRepository(conn, SystemClock()).redeem(shown.lower())
        assert isinstance(outcome, Paired) and outcome.token.scope is Scope.DEVICE
        assert outcome.code.created_by.startswith("cli:") and outcome.token.name == "lab-board"
        assert TokenRepository(conn, SystemClock()).lookup(outcome.secret) is not None


def test_cli_pair_code_limits(capsys: pytest.CaptureFixture[str], env_args: list[str]) -> None:
    run(capsys, *env_args, "db", "migrate")
    for ttl in ("0", "61", "soon"):
        with pytest.raises(SystemExit) as exit_info:
            cli.main([*env_args, "device", "pair-code", "--name", "b", "--ttl-min", ttl])
        assert exit_info.value.code == 2
    for i in range(5):
        assert run(capsys, *env_args, "device", "pair-code", "--name", f"b{i}")[0] == 0
    code, out, err = run(capsys, *env_args, "device", "pair-code", "--name", "b5")
    assert code == 1 and out == "" and "at most 5 unused pairing codes" in err
    code, _, err = run(capsys, *env_args, "device", "pair-code", "--name", " ")
    assert code == 1 and "board name must be" in err


# --- Schema 10 ------------------------------------------------------------------------------------------------------


def test_schema_10_adds_pairing_to_an_existing_database(tmp_path: Path, clock: FixedClock) -> None:
    db, backups = Database(tmp_path / "data" / "sentinel.sqlite3"), tmp_path / "data" / "backups"
    migrate(db, backups, clock, "test", migrations=load_migrations()[:9])
    with db.connect() as conn:
        _, token = TokenRepository(conn, clock).create("board", Scope.DEVICE, "test")
    result = migrate(db, backups, clock, "test")
    assert (result.from_version, result.to_version, result.applied) == (9, 10, ("0010_device_pairing",))
    assert result.backup is not None and result.backup.name.endswith("-pre-0010.sqlite3")
    with db.connect() as conn:
        assert schema_status(conn, load_migrations()).current_version == 10
        assert TokenRepository(conn, clock).lookup(token) is not None  # existing tokens are untouched
        repo = PairingRepository(conn, clock)
        record, code = repo.create("new-board", "test")
        assert repo.list_unused() == [record]
        assert isinstance(repo.redeem(code), Paired)
