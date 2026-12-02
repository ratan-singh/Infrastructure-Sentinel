"""Structured logs and audit records never carry credentials and always stay valid JSON (ADR-0004)."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import bearer
from infra_sentinel.clock import FixedClock
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.tokens import TokenRepository
from infra_sentinel.log import configure_logging
from infra_sentinel.security.tokens import Scope, generate_token, redact, redact_value


@pytest.fixture
def json_log() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    yield stream
    root = logging.getLogger()
    for handler in list(root.handlers):
        if handler.get_name() == "infra_sentinel":
            root.removeHandler(handler)


def _lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_lines_are_json(json_log: io.StringIO) -> None:
    logging.getLogger("infra_sentinel.test").info("hello", extra={"answer": 42})
    [line] = _lines(json_log)
    assert line["msg"] == "hello" and line["answer"] == 42 and line["level"] == "INFO"
    assert str(line["ts"]).endswith("Z")


def test_token_in_message_exception_and_extra_is_masked(json_log: io.StringIO) -> None:
    token = generate_token()
    log = logging.getLogger("infra_sentinel.test")
    log.info("presented %s", token)
    log.info("extra", extra={"credential": token})
    try:
        raise ValueError(f"bad token {token}")
    except ValueError:
        log.exception("failed")
    output = json_log.getvalue()
    assert token not in output
    assert output.count("sntl_***") >= 3


# --- F1: redaction happens before encoding, so output is always valid JSON ---------------------------------------

AWKWARD = 'password=a"b \\ c'  # a quote and a backslash right after a secret value: JSON escapes once broke here


def test_log_lines_stay_valid_json_with_quotes_and_backslashes(json_log: io.StringIO) -> None:
    token = generate_token()
    log = logging.getLogger("infra_sentinel.test")
    log.info("value: %s", AWKWARD)
    log.info("extra", extra={"nested": {"list": [AWKWARD, f"token {token}", 5, None]}, "obj": Path("/x")})
    try:
        raise ValueError(f'{AWKWARD} "{token}"')
    except ValueError:
        log.exception("failed")
    lines = _lines(json_log)  # raises if any line is not valid JSON
    assert len(lines) == 3
    assert lines[0]["msg"] == 'value: password=***"b \\ c'
    assert lines[1]["nested"] == {"list": ['password=***"b \\ c', "token sntl_***", 5, None]}
    assert lines[1]["obj"] == "/x"
    assert "password=***" in str(lines[2]["exc"]) and token not in json_log.getvalue()


def test_audit_values_are_redacted_and_stay_valid_json(db: Database, clock: FixedClock) -> None:
    token = generate_token()
    with db.connect() as conn:
        # Through the real path that failed before: a token whose name looks like a key=value secret.
        record, _ = TokenRepository(conn, clock).create(AWKWARD, Scope.DEVICE, "test")
        AuditRepository(conn, clock).record("test", "probe", "x", {"deep": [{"t": token}], "path": Path("/y")})
        rows = conn.execute(
            "SELECT ref, data, json_valid(data) AS ok FROM audit_events WHERE actor = 'test'"
        ).fetchall()
    assert all(r["ok"] == 1 for r in rows)
    data = {r["ref"]: json.loads(r["data"]) for r in rows}
    assert data[record.id] == {"name": 'password=***"b \\ c', "scope": "device"}
    assert data["x"] == {"deep": [{"t": "sntl_***"}], "path": "/y"}


def test_redact_value_handles_json_like_structures() -> None:
    token = generate_token()
    assert redact_value({"a": [token, (1, 2.5, True)], 3: None}) == {"a": ["sntl_***", [1, 2.5, True]], "3": None}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Authorization: Bearer abc.def-123", "Authorization: Bearer ***"),
        ("password=hunter2 user=x", "password=*** user=x"),
        ('{"api_key": "xyz123"}', '{"api_key": "***"}'),
        ("client_secret: s3cr3t", "client_secret: ***"),
        ("token id tok_0a1b2c3d stays", "token id tok_0a1b2c3d stays"),
    ],
)
def test_redaction_patterns(raw: str, expected: str) -> None:
    assert redact(raw) == expected


def test_api_traffic_never_logs_tokens(
    app_client: TestClient,
    db: Database,
    clock: FixedClock,
    make_token: Callable[[Scope], tuple[str, str]],
    json_log: io.StringIO,
) -> None:
    good_id, good = make_token(Scope.ADMIN)
    revoked_id, revoked = make_token(Scope.DEVICE)
    with db.connect() as conn:
        TokenRepository(conn, clock).revoke(revoked_id, "test")
    unknown = generate_token()
    app_client.get("/api/v1/status/self", headers=bearer(good))
    app_client.get("/api/v1/device/summary", headers=bearer(revoked))
    app_client.get("/api/v1/status/self", headers=bearer(unknown))
    app_client.get("/api/v1/status/self?token=" + unknown)
    output = json_log.getvalue()
    for token in (good, revoked, unknown):
        assert token not in output
    lines = _lines(json_log)
    access = [line for line in lines if line["logger"] == "infra_sentinel.access"]
    assert [(line["path"], line["status"]) for line in access] == [
        ("/api/v1/status/self", 200),
        ("/api/v1/device/summary", 401),
        ("/api/v1/status/self", 401),
        ("/api/v1/status/self", 401),
    ]
    assert all("request_id" in line for line in access)
    rejected = [line for line in lines if line["msg"] == "auth rejected"]
    assert {(line["reason"], line["token_id"]) for line in rejected} == {
        ("revoked token", revoked_id),
        ("unknown or malformed token", None),
        ("missing", None),
    }
    assert "authorization" not in output.lower()
    assert good_id  # the id (not the token) is what may appear in logs
