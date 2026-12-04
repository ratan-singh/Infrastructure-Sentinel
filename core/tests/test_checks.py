"""S2 service checks: allowlist and SSRF guards, parameter validation, every runner against loopback mock servers
(HTTP, TCP, DNS, ping, a mock Jenkins), the non-blocking check runner, state/events/retention, the API, the device
summary and the CLI. Nothing here leaves the machine: the conftest guard refuses non-loopback sockets and lookups.
"""

from __future__ import annotations

import datetime as dt
import http.client
import http.server
import json
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.cli as cli
import infra_sentinel.monitor as monitor
from conftest import T0, bearer
from infra_sentinel.checks import (
    Allowlist,
    CheckConfigError,
    CheckOutcome,
    ensure_allowed,
    normalize_params,
    target_host,
)
from infra_sentinel.checks import dns as dns_check
from infra_sentinel.checks import http as http_check
from infra_sentinel.checks import jenkins as jenkins_check
from infra_sentinel.checks import ping as ping_check
from infra_sentinel.checks import tcp as tcp_check
from infra_sentinel.checks.reasons import plain_reason
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import ConfigError, Settings, load_settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.checks import CheckError, CheckRecord, CheckRepository
from infra_sentinel.domain.states import CheckState, HealthState
from infra_sentinel.monitor import CheckRunner, Scheduler, execute_check, run_retention

S = dt.timedelta(seconds=1)
LOOPBACK = Allowlist(["127.0.0.1", "::1", "localhost"])


# --- Mock servers ---------------------------------------------------------------------------------------------------

Route = tuple[int, dict[str, str], bytes]  # status, headers, body


class MockHTTP:
    """A loopback HTTP server whose answers are set per path by the test. Records the requests it receives."""

    def __init__(self) -> None:
        self.routes: dict[str, Route | Callable[[http.server.BaseHTTPRequestHandler], Route]] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.delay_s = 0.0
        mock = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                mock.requests.append((self.path, dict(self.headers)))
                time.sleep(mock.delay_s)
                path = self.path.split("?", 1)[0]
                route = mock.routes.get(path, (404, {}, b"not found"))
                status, headers, body = route(self) if callable(route) else route
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()

    def json(self, path: str, value: Any, status: int = 200) -> None:
        self.routes[path] = (status, {"Content-Type": "application/json"}, json.dumps(value).encode())

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def mock_http() -> Iterator[MockHTTP]:
    server = MockHTTP()
    yield server
    server.close()


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])  # nothing listens here once the socket closes


# --- Allowlist, targets and SSRF guards -----------------------------------------------------------------------------


class TestAllowlist:
    def test_addresses_ranges_and_exact_names(self) -> None:
        allow = Allowlist(["192.0.2.35", "198.51.100.0/25", "::1", "jenkins.lab", " "])
        assert allow.permits("192.0.2.35") and allow.permits("198.51.100.100") and allow.permits("[::1]")
        assert allow.permits("JENKINS.lab.")
        assert not allow.permits("192.0.2.32") and not allow.permits("198.51.100.200")
        assert not allow.permits("sub.jenkins.lab") and not allow.permits("jenkins.lab.evil.com")

    def test_invalid_entries_are_refused(self) -> None:
        for bad in ("http://x", "a b", "-x", "x/../y"):
            with pytest.raises(CheckConfigError):
                Allowlist([bad])

    def test_setting_validates_without_echoing_the_value(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError) as info:
            load_settings(tmp_path / "absent.env", data_dir=tmp_path, check_allowlist="203.0.113.1,s3cr3t value")
        assert "SENTINEL_CHECK_ALLOWLIST" in str(info.value) and "s3cr3t" not in str(info.value)
        assert load_settings(tmp_path / "absent.env", data_dir=tmp_path).settings.allowlist.describe() == (
            "127.0.0.1/32, ::1/128"
        )


@pytest.mark.parametrize(
    ("kind", "target", "host"),
    [
        ("http", "http://127.0.0.1:8700/v1/health", "127.0.0.1"),
        ("http", "https://jenkins.lab/x?y=1", "jenkins.lab"),
        ("http", "http://[::1]:8080/", "::1"),
        ("jenkins", "http://127.0.0.1:8080/", "127.0.0.1"),
        ("tcp", "127.0.0.1:22", "127.0.0.1"),
        ("tcp", "[::1]:443", "::1"),
        ("dns", "localhost", "localhost"),
        ("ping", "192.0.2.35", "192.0.2.35"),
    ],
)
def test_target_host(kind: str, target: str, host: str) -> None:
    assert target_host(kind, target) == host


@pytest.mark.parametrize(
    ("kind", "target"),
    [
        ("http", "file:///etc/passwd"),
        ("http", "ftp://127.0.0.1/"),
        ("http", "gopher://127.0.0.1:70/"),
        ("http", "http://user:pw@127.0.0.1/"),  # credentials in URLs
        ("http", "http://127.0.0.1@evil.example/"),
        ("http", "http://evil.example#@127.0.0.1/"),
        ("http", "http:///nohost"),
        ("tcp", "127.0.0.1"),
        ("tcp", "127.0.0.1:0"),
        ("tcp", "127.0.0.1:70000"),
        ("tcp", "-oProxyCommand=x:22"),
        ("dns", "-x"),
        ("ping", "-f"),
        ("ping", "127.0.0.1 -c 1000"),
        ("ping", "127.0.0.1;reboot"),
        ("smtp", "127.0.0.1"),
    ],
)
def test_malformed_or_dangerous_targets_are_refused(kind: str, target: str) -> None:
    with pytest.raises(CheckConfigError):
        ensure_allowed(kind, target, LOOPBACK)


@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/",  # 127.0.0.1 as an integer
        "http://0x7f.0.0.1/",
        "http://127.1/",
        "http://localhost.evil.example/",
        "http://192.0.2.32/",  # never targeted
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_alternate_spellings_of_addresses_are_not_allowlisted(url: str) -> None:
    with pytest.raises(CheckConfigError, match="not on SENTINEL_CHECK_ALLOWLIST"):
        ensure_allowed("http", url, LOOPBACK)


def test_allowlist_is_rechecked_at_every_run(mock_http: MockHTTP) -> None:
    mock_http.routes["/"] = (200, {}, b"ok")
    check = _record("http", mock_http.url + "/")
    assert execute_check(check, LOOPBACK).outcome is CheckState.PASS
    outcome = execute_check(check, Allowlist(["203.0.113.1"]))  # the allowlist was narrowed after the check was added
    assert (outcome.outcome, outcome.error) == (CheckState.UNKNOWN, "NotAllowlisted")
    assert len(mock_http.requests) == 1  # the refused run never contacted the target


class TestParams:
    def test_defaults(self) -> None:
        assert normalize_params("http", {}) == {"expect_status": [200], "latency_warn_ms": 1000}
        assert normalize_params("tcp", {}) == {"latency_warn_ms": 500}
        assert normalize_params("dns", {}) == {"expect_addresses": []}
        assert normalize_params("ping", {}) == {"count": 3, "latency_warn_ms": 200}
        assert normalize_params("jenkins", {}) == {"jobs": [], "queue_warn": 10, "long_build_min": 180}

    def test_values_are_validated(self) -> None:
        assert normalize_params("http", {"expect_status": [204, 200, 200], "contains": "ok"})["expect_status"] == [
            200,
            204,
        ]
        assert normalize_params("dns", {"expect_addresses": ["::1", "127.0.0.1"]}) == {
            "expect_addresses": ["127.0.0.1", "::1"]
        }
        bad = [
            ("http", {"expect_status": [99]}),
            ("http", {"expect_status": "200"}),
            ("http", {"latency_warn_ms": 0}),
            ("http", {"latency_warn_ms": True}),
            ("http", {"contains": ""}),
            ("http", {"count": 3}),  # a parameter of another kind
            ("dns", {"expect_addresses": ["example.com"]}),
            ("ping", {"count": 11}),
            ("jenkins", {"jobs": ["a;b"]}),
            ("jenkins", {"credential_file": "relative/path"}),
            ("nope", {}),
        ]
        for kind, params in bad:
            with pytest.raises(CheckConfigError):
                normalize_params(kind, params)


# --- Runners --------------------------------------------------------------------------------------------------------


class TestHTTP:
    def test_pass_fail_and_contains(self, mock_http: MockHTTP) -> None:
        mock_http.routes["/ok"] = (200, {}, b'{"status":"ok"}')
        mock_http.routes["/down"] = (503, {}, b"maintenance")
        ok = http_check.run(mock_http.url + "/ok", {"contains": '"ok"'}, 5)
        assert ok.outcome is CheckState.PASS and ok.observed.startswith("HTTP 200 in ") and ok.data == {"status": 200}
        assert ok.latency_ms is not None
        down = http_check.run(mock_http.url + "/down", {}, 5)
        assert (down.outcome, down.data) == (CheckState.FAIL, {"status": 503})
        accepted = http_check.run(mock_http.url + "/down", {"expect_status": [503]}, 5)
        assert accepted.outcome is CheckState.PASS
        missing = http_check.run(mock_http.url + "/ok", {"contains": "healthy"}, 5)
        assert missing.outcome is CheckState.FAIL and "expected text missing" in missing.observed

    def test_slow_response_warns(self, mock_http: MockHTTP) -> None:
        mock_http.routes["/"] = (200, {}, b"ok")
        mock_http.delay_s = 0.05
        assert http_check.run(mock_http.url + "/", {"latency_warn_ms": 1}, 5).outcome is CheckState.WARN

    def test_redirects_are_never_followed(self, mock_http: MockHTTP) -> None:
        other = MockHTTP()
        try:
            other.routes["/"] = (200, {}, b"reached")
            mock_http.routes["/"] = (302, {"Location": other.url + "/"}, b"")
            outcome = http_check.run(mock_http.url + "/", {}, 5)
            assert (outcome.outcome, outcome.data) == (CheckState.FAIL, {"status": 302})
            assert other.requests == []
        finally:
            other.close()

    def test_no_proxy_is_used(self, mock_http: MockHTTP, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in ("http_proxy", "HTTP_PROXY", "all_proxy"):
            monkeypatch.setenv(var, "http://192.0.2.1:3128")  # the guard would refuse a connection to it
        mock_http.routes["/"] = (200, {}, b"ok")
        assert http_check.run(mock_http.url + "/", {}, 5).outcome is CheckState.PASS

    def test_connection_refused_and_timeout_fail(self, mock_http: MockHTTP) -> None:
        refused = http_check.run(f"http://127.0.0.1:{closed_port()}/", {}, 2)
        assert refused.outcome is CheckState.FAIL and refused.observed == "no response: connection refused"
        mock_http.routes["/"] = (200, {}, b"ok")
        mock_http.delay_s = 1.5
        slow = http_check.run(mock_http.url + "/", {}, 1)
        assert slow.outcome is CheckState.FAIL and slow.error is not None

    def test_garbage_response_fails_cleanly(self) -> None:
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)

            def answer() -> None:
                conn, _ = server.accept()
                with conn:
                    conn.recv(1024)
                    conn.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")

            thread = threading.Thread(target=answer)
            thread.start()
            outcome = http_check.run(f"http://127.0.0.1:{server.getsockname()[1]}/", {}, 2)
            thread.join(2)
        assert outcome.outcome is CheckState.FAIL

    def test_body_read_is_capped(self, mock_http: MockHTTP) -> None:
        mock_http.routes["/big"] = (200, {}, b"x" * (http_check.MAX_BODY + 1000) + b"MARKER")
        assert http_check.run(mock_http.url + "/big", {"contains": "MARKER"}, 5).outcome is CheckState.FAIL


class TestTCP:
    def test_open_and_closed_ports(self) -> None:
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            ok = tcp_check.run(f"127.0.0.1:{server.getsockname()[1]}", {}, 2)
        assert ok.outcome is CheckState.PASS and ok.observed.startswith("connected in")
        closed = tcp_check.run(f"127.0.0.1:{closed_port()}", {}, 2)
        assert closed.outcome is CheckState.FAIL and closed.error is not None


class TestDNS:
    def test_resolution_and_expected_addresses(self) -> None:
        ok = dns_check.run("localhost", {}, 2)
        assert ok.outcome is CheckState.PASS and "127.0.0.1" in ok.data["addresses"]
        assert dns_check.run("localhost", {"expect_addresses": ["127.0.0.1"]}, 2).outcome is CheckState.PASS
        wrong = dns_check.run("localhost", {"expect_addresses": ["203.0.113.99"]}, 2)
        assert wrong.outcome is CheckState.FAIL and "missing 203.0.113.99" in wrong.observed

    def test_unresolvable_name_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise socket.gaierror(8, "nodename nor servname provided, or not known")

        monkeypatch.setattr(socket, "getaddrinfo", fail)
        outcome = dns_check.run("missing.lab", {}, 2)
        assert (outcome.outcome, outcome.error) == (CheckState.FAIL, "gaierror")


MACOS_PING = """PING 192.0.2.35 (192.0.2.35): 56 data bytes

--- 192.0.2.35 ping statistics ---
3 packets transmitted, 3 packets received, 0.0% packet loss
round-trip min/avg/max/stddev = 4.120/5.333/7.001/1.200 ms
"""
LINUX_PING = """PING 203.0.113.5 (203.0.113.5) 56(84) bytes of data.

--- 203.0.113.5 ping statistics ---
3 packets transmitted, 2 received, 33.3333% packet loss, time 2003ms
rtt min/avg/max/mdev = 0.412/0.519/0.626/0.107 ms
"""
NO_REPLY = """--- 203.0.113.9 ping statistics ---
3 packets transmitted, 0 packets received, 100.0% packet loss
"""


class TestPing:
    def test_parse(self) -> None:
        assert ping_check.parse(MACOS_PING) == (3, 3, 5.333)
        assert ping_check.parse(LINUX_PING) == (3, 2, 0.519)
        assert ping_check.parse(NO_REPLY) == (3, 0, None)
        with pytest.raises(ValueError):
            ping_check.parse("ping: unknown host")

    def test_argv_is_fixed_and_option_safe(self) -> None:
        argv = ping_check.ping_argv("192.0.2.35", 3, 5)
        assert argv[0].endswith("ping") and argv[-2:] == ["--", "192.0.2.35"]
        assert ("-t" if sys.platform == "darwin" else "-w") in argv
        for bad in ("-f", "1.2.3.4 -c 9", "a;b", "$(x)"):
            with pytest.raises(ValueError):
                ping_check.ping_argv(bad, 3, 5)

    @pytest.mark.parametrize(
        ("output", "state"),
        [(MACOS_PING, CheckState.PASS), (LINUX_PING, CheckState.WARN), (NO_REPLY, CheckState.FAIL)],
    )
    def test_verdicts(self, monkeypatch: pytest.MonkeyPatch, output: str, state: CheckState) -> None:
        seen: list[Any] = []

        def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, output, "")

        monkeypatch.setattr(ping_check.subprocess, "run", fake_run)
        outcome = ping_check.run("203.0.113.5", {"count": 3, "latency_warn_ms": 200}, 5)
        assert outcome.outcome is state
        assert "shell" not in seen[0][1] and seen[0][1]["timeout"] == 7

    def test_slow_replies_warn_and_timeouts_fail(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            ping_check.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, MACOS_PING, "")
        )
        assert ping_check.run("203.0.113.5", {"latency_warn_ms": 5}, 5).outcome is CheckState.WARN

        def hang(argv: list[str], **kwargs: Any) -> Any:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        monkeypatch.setattr(ping_check.subprocess, "run", hang)
        assert ping_check.run("203.0.113.5", {}, 5).outcome is CheckState.FAIL

    def test_live_loopback_ping(self) -> None:
        if not Path(ping_check.ping_argv("127.0.0.1", 1, 2)[0]).exists():
            pytest.skip("no ping binary")
        outcome = ping_check.run("127.0.0.1", {"count": 1, "latency_warn_ms": 200}, 3)
        assert outcome.outcome is CheckState.PASS and outcome.data["received"] == 1


# --- Jenkins --------------------------------------------------------------------------------------------------------


NOW_MS = int(time.time() * 1000)


def jenkins_state(
    mock: MockHTTP,
    *,
    nodes_offline: bool = False,
    queue: list[dict[str, Any]] | None = None,
    jobs: dict[str, dict[str, Any]] | None = None,
    quieting: bool = False,
) -> None:
    mock.json("/api/json", {"mode": "NORMAL", "quietingDown": quieting, "numExecutors": 0})
    mock.json(
        "/computer/api/json",
        {
            "busyExecutors": 1,
            "totalExecutors": 4,
            "computer": [
                {"displayName": "built-in", "offline": nodes_offline},
                {"displayName": "agent-1", "offline": nodes_offline},
            ],
        },
    )
    mock.json("/queue/api/json", {"items": queue or []})
    for path, job in (jobs or {}).items():
        mock.json(path, job)


def job(result: str | None, *, success_age_h: float = 1, building_min: float | None = None) -> dict[str, Any]:
    last_success = {"number": 7, "timestamp": NOW_MS - int(success_age_h * 3.6e6)}
    last_build: dict[str, Any] = {"number": 9, "building": False, "timestamp": NOW_MS - 600_000}
    if building_min is not None:
        last_build = {"number": 10, "building": True, "timestamp": NOW_MS - int(building_min * 60000)}
    return {
        "lastBuild": last_build,
        "lastCompletedBuild": {"number": 9, "result": result, "timestamp": NOW_MS} if result else None,
        "lastSuccessfulBuild": last_success,
    }


class TestJenkins:
    def test_healthy(self, mock_http: MockHTTP) -> None:
        jenkins_state(
            mock_http,
            jobs={"/job/firmware/api/json": job("SUCCESS"), "/job/release/job/nightly/api/json": job("SUCCESS")},
        )
        outcome = jenkins_check.run(mock_http.url + "/", {"jobs": ["firmware", "release/nightly"]}, 5)
        assert outcome.outcome is CheckState.PASS, outcome.observed
        assert outcome.observed == "1/4 executors busy, 2/2 nodes online, queue 0"
        assert outcome.data["jobs"]["release/nightly"]["last_result"] == "SUCCESS"
        assert all("tree=" in path for path, _ in mock_http.requests)

    @pytest.mark.parametrize(
        ("setup", "state", "text"),
        [
            ({"jobs": {"/job/fw/api/json": job("FAILURE")}}, CheckState.FAIL, "fw: last build #9 FAILURE"),
            ({"jobs": {"/job/fw/api/json": job(None)}}, CheckState.FAIL, "fw: never completed a build"),
            ({"jobs": {"/job/fw/api/json": job("UNSTABLE")}}, CheckState.WARN, "UNSTABLE"),
            ({"jobs": {"/job/fw/api/json": job("SUCCESS", success_age_h=100)}}, CheckState.WARN, "no success"),
            ({"jobs": {"/job/fw/api/json": job("SUCCESS", building_min=500)}}, CheckState.WARN, "running for"),
            ({"nodes_offline": True, "jobs": {"/job/fw/api/json": job("SUCCESS")}}, CheckState.FAIL, "offline"),
            (
                {"queue": [{"id": 1, "stuck": True}], "jobs": {"/job/fw/api/json": job("SUCCESS")}},
                CheckState.WARN,
                "stuck",
            ),
            ({"quieting": True, "jobs": {"/job/fw/api/json": job("SUCCESS")}}, CheckState.WARN, "quieting down"),
        ],
    )
    def test_verdicts(self, mock_http: MockHTTP, setup: dict[str, Any], state: CheckState, text: str) -> None:
        jenkins_state(mock_http, **setup)
        outcome = jenkins_check.run(mock_http.url, {"jobs": ["fw"], "max_success_age_h": 48}, 5)
        assert outcome.outcome is state and text in outcome.observed, outcome.observed

    def test_long_queue_warns(self, mock_http: MockHTTP) -> None:
        jenkins_state(mock_http, queue=[{"id": i} for i in range(12)])
        assert "queue of 12" in jenkins_check.run(mock_http.url, {"queue_warn": 10}, 5).observed

    def test_not_jenkins_and_unreachable(self, mock_http: MockHTTP) -> None:
        mock_http.routes["/api/json"] = (200, {}, b"<html>router login</html>")
        assert jenkins_check.run(mock_http.url, {}, 5).error == "NotJenkins"
        assert jenkins_check.run(mock_http.url + "/missing", {}, 5).error == "HTTPError"
        assert jenkins_check.run(f"http://127.0.0.1:{closed_port()}", {}, 2).outcome is CheckState.FAIL

    def test_credentials_are_sent_but_never_exposed(self, mock_http: MockHTTP, tmp_path: Path) -> None:
        secret = "jenkins-user:11aa22bb33cc44dd55ee66ff77"

        def guarded(handler: http.server.BaseHTTPRequestHandler) -> Route:
            import base64

            expected = "Basic " + base64.b64encode(secret.encode()).decode()
            if handler.headers.get("Authorization") != expected:
                return 401, {}, b"auth required"
            return 200, {}, json.dumps({"quietingDown": False}).encode()

        jenkins_state(mock_http)
        mock_http.routes["/api/json"] = guarded
        refused = jenkins_check.run(mock_http.url, {}, 5)
        assert (refused.outcome, refused.error) == (CheckState.FAIL, "AuthenticationFailed")

        cred = tmp_path / "jenkins.cred"
        cred.write_text(secret + "\n")
        cred.chmod(0o644)
        loose = jenkins_check.run(mock_http.url, {"credential_file": str(cred)}, 5)
        assert loose.error == "CredentialFilePermissions"
        cred.chmod(0o600)
        ok = jenkins_check.run(mock_http.url, {"credential_file": str(cred)}, 5)
        assert ok.outcome is CheckState.PASS
        for outcome in (refused, loose, ok):
            assert "11aa22bb" not in json.dumps(outcome.__dict__, default=str)
        missing = jenkins_check.run(mock_http.url, {"credential_file": str(tmp_path / "absent")}, 5)
        assert missing.error == "CredentialFileError"


# --- Repository: definitions, state, events, retention ---------------------------------------------------------------


def _record(kind: str, target: str, params: dict[str, Any] | None = None, timeout_s: int = 5) -> CheckRecord:
    return CheckRecord(
        "chk_00000000",
        "t",
        kind,
        target,
        normalize_params(kind, params or {}),
        60,
        timeout_s,
        True,
        None,
        "2026-11-24T10:00:00Z",
        HealthState.UNKNOWN,
        "2026-11-24T10:00:00Z",
        None,
    )


def add_check(
    db: Database,
    clock: FixedClock,
    name: str,
    target: str,
    kind: str = "http",
    interval_s: int = 60,
    timeout_s: int = 5,
    params: dict[str, Any] | None = None,
) -> CheckRecord:
    with db.connect() as conn:
        return CheckRepository(conn, clock).create(
            name=name,
            kind=kind,
            target=target,
            params=normalize_params(kind, params or {}),
            interval_s=interval_s,
            timeout_s=timeout_s,
            host_id=None,
            actor="test",
        )


def check_events(db: Database, clock: FixedClock, check_id: str) -> list[str]:
    with db.connect() as conn:
        return [e.event for e in reversed(CheckRepository(conn, clock).events(check_id))]


def get_check(db: Database, clock: FixedClock, check_id: str) -> CheckRecord:
    with db.connect() as conn:
        check = CheckRepository(conn, clock).get(check_id)
    assert check is not None
    return check


def outcome(state: CheckState) -> CheckOutcome:
    return CheckOutcome(state, f"observed {state.value}", "expected")


class TestRepository:
    def test_create_validation(self, db: Database, clock: FixedClock) -> None:
        add_check(db, clock, "local-api", "http://127.0.0.1:8700/v1/health")
        for name, interval, timeout in [
            ("local-api", 60, 5),
            ("bad name", 60, 5),
            ("", 60, 5),
            ("é", 60, 5),
            ("x", 5, 2),
            ("x", 60, 0),
            ("x", 60, 61),
            ("x", 30, 30),
            ("x", 90000, 5),
        ]:
            with pytest.raises(CheckError):
                add_check(db, clock, name, "http://127.0.0.1/", interval_s=interval, timeout_s=timeout)

    def test_state_transitions_and_events(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock, "svc", "http://127.0.0.1/")
        steps = [
            CheckState.PASS,
            CheckState.PASS,
            CheckState.FAIL,
            CheckState.WARN,
            CheckState.PASS,
            CheckState.UNKNOWN,
        ]
        states = []
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            for step in steps:
                clock.advance(60 * S)
                states.append(repo.record(check, outcome(step), clock.now()))
            assert len(repo.results(check.id)) == 6 and repo.latest(check.id).outcome is CheckState.UNKNOWN  # type: ignore[union-attr]
        assert states == [
            HealthState.HEALTHY,
            HealthState.HEALTHY,
            HealthState.CRITICAL,
            HealthState.DEGRADED,
            HealthState.HEALTHY,
            HealthState.UNKNOWN,
        ]
        assert check_events(db, clock, check.id) == [
            "added",
            "state_changed",
            "failing",
            "state_changed",
            "recovered",
            "state_changed",
        ]

    def test_missing_results_become_unknown(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock, "svc", "http://127.0.0.1/", interval_s=60)
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            repo.record(check, outcome(CheckState.PASS), clock.now())
            clock.advance(180 * S)
            assert repo.mark_stale(clock.now()) == []  # exactly 3 intervals: not yet
            clock.advance(S)
            assert repo.mark_stale(clock.now()) == ["svc"]
            assert repo.mark_stale(clock.now()) == []
        assert get_check(db, clock, check.id).state is HealthState.UNKNOWN
        assert check_events(db, clock, check.id)[-1] == "stale"

    def test_enable_and_disable_reset_state(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock, "svc", "http://127.0.0.1/")
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            repo.record(check, outcome(CheckState.PASS), clock.now())
            disabled = repo.set_enabled("svc", False, "test")
            assert (disabled.enabled, disabled.state) == (False, HealthState.UNKNOWN)
            assert repo.due(clock.now()) == []
            enabled = repo.set_enabled("svc", True, "test")
            assert (enabled.state, enabled.last_run_at) == (HealthState.UNKNOWN, None)
            assert [c.name for c in repo.due(clock.now())] == ["svc"]  # runs again straight away
            with pytest.raises(CheckError):
                repo.set_enabled("nope", True, "test")
        assert check_events(db, clock, check.id)[-2:] == ["disabled", "enabled"]

    def test_due(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock, "svc", "http://127.0.0.1/", interval_s=30, timeout_s=5)
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            assert [c.id for c in repo.due(clock.now())] == [check.id]
            repo.record(check, outcome(CheckState.PASS), clock.now())
            assert repo.due(clock.now() + 29 * S) == []
            assert len(repo.due(clock.now() + 30 * S)) == 1

    def test_remove_deletes_history_but_keeps_the_audit(self, db: Database, clock: FixedClock) -> None:
        from infra_sentinel.db.repositories.audit import AuditRepository

        check = add_check(db, clock, "svc", "http://127.0.0.1/")
        keep = add_check(db, clock, "other", "http://127.0.0.1/")
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            repo.record(check, outcome(CheckState.FAIL), clock.now())
            repo.record(keep, outcome(CheckState.PASS), clock.now())
            assert repo.remove("svc", "test").id == check.id
            assert repo.get(check.id) is None and repo.results(check.id) == [] and repo.events(check.id) == []
            assert repo.latest(keep.id) is not None and len(repo.events(keep.id)) == 2
            assert any(
                e.event == "check.removed" and e.ref == check.id for e in AuditRepository(conn, clock).list_events()
            )
            with pytest.raises(CheckError):
                repo.remove("svc", "test")
            add_check(db, clock, "svc", "http://127.0.0.1/")  # the name is free again

    def test_retention(self, db: Database, clock: FixedClock, settings: Settings) -> None:
        check = add_check(db, clock, "svc", "http://127.0.0.1/")
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            repo.record(check, outcome(CheckState.PASS), clock.now())
            clock.advance(dt.timedelta(days=8))
            repo.record(check, outcome(CheckState.FAIL), clock.now())
        assert run_retention(db, clock, settings) == (1, 0)
        clock.advance(dt.timedelta(days=90))
        with db.connect() as conn:
            CheckRepository(conn, clock).record(check, outcome(CheckState.PASS), clock.now())
        removed = run_retention(db, clock, settings)
        assert removed[1] >= 2  # "added" and "failing" are older than 90 days
        with db.connect() as conn:
            assert len(CheckRepository(conn, clock).results(check.id)) == 1


# --- The non-blocking runner ----------------------------------------------------------------------------------------


def wait_for(predicate: Callable[[], bool], timeout_s: float = 5) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.01)


def loopback_settings(settings: Settings, **overrides: Any) -> Settings:
    return settings.model_copy(update={"check_allowlist": "127.0.0.1,::1,localhost", **overrides})


class TestCheckRunner:
    def test_due_checks_run_in_the_background_and_are_recorded(
        self, db: Database, clock: FixedClock, settings: Settings, mock_http: MockHTTP
    ) -> None:
        mock_http.routes["/health"] = (200, {}, b"ok")
        mock_http.routes["/down"] = (500, {}, b"")
        up = add_check(db, clock, "up", mock_http.url + "/health")
        down = add_check(db, clock, "down", mock_http.url + "/down")
        runner = CheckRunner(db, clock, loopback_settings(settings))
        try:
            assert runner.tick() == [] and set(runner.inflight) == {up.id, down.id}
            wait_for(lambda: all(i.future.done() for i in runner.inflight.values()))
            changes = runner.tick()
            assert {(c.host, c.to_state) for c in changes} == {
                ("up", HealthState.HEALTHY),
                ("down", HealthState.CRITICAL),
            }
            assert runner.inflight == {}
            runner.tick()
            assert runner.inflight == {}  # not due again until the interval passes
            clock.advance(60 * S)
            runner.tick()
            assert set(runner.inflight) == {up.id, down.id}
        finally:
            runner.shutdown()

    def test_a_hung_check_is_abandoned_without_blocking_others(
        self, db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = threading.Event()
        calls: list[str] = []

        def fake_execute(check: CheckRecord, allowlist: Allowlist) -> CheckOutcome:
            calls.append(check.name)
            if check.name == "hung":
                release.wait(10)
            return CheckOutcome(CheckState.PASS, "ok", "ok")

        monkeypatch.setattr(monitor, "execute_check", fake_execute)
        monkeypatch.setattr(monitor, "TIMEOUT_GRACE_S", -1)  # declare hung as soon as the timeout (1 s) has passed
        hung = add_check(db, clock, "hung", "http://127.0.0.1/", interval_s=10, timeout_s=1)
        fine = add_check(db, clock, "fine", "http://127.0.0.1/", interval_s=10, timeout_s=1)
        runner = CheckRunner(db, clock, settings)
        try:
            runner.tick()
            wait_for(lambda: runner.inflight[fine.id].future.done() and bool(runner.inflight[hung.id].started))
            time.sleep(0.02)
            runner.harvest()  # "fine" finished while "hung" is still blocked
            assert get_check(db, clock, fine.id).state is HealthState.HEALTHY
            assert hung.id in runner.abandoned and hung.id not in runner.inflight
            with db.connect() as conn:
                latest = CheckRepository(conn, clock).latest(hung.id)
            assert latest is not None and (latest.outcome, latest.error) == (CheckState.UNKNOWN, "Timeout")
            clock.advance(10 * S)
            runner.submit_due()
            assert hung.id not in runner.inflight  # never a second thread behind a hung one
            release.set()
            wait_for(lambda: runner.abandoned[hung.id].done())
            runner.submit_due()
            assert hung.id in runner.inflight
        finally:
            release.set()
            runner.shutdown()

    def test_a_runner_bug_is_unknown_never_a_pass(
        self, db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(check: CheckRecord, allowlist: Allowlist) -> CheckOutcome:
            raise KeyError("bug")

        monkeypatch.setattr(monitor, "execute_check", broken)
        check = add_check(db, clock, "svc", "http://127.0.0.1/")
        runner = CheckRunner(db, clock, settings)
        try:
            runner.tick()
            wait_for(lambda: runner.inflight[check.id].future.done())
            runner.tick()
        finally:
            runner.shutdown()
        with db.connect() as conn:
            latest = CheckRepository(conn, clock).latest(check.id)
        assert latest is not None and (latest.outcome, latest.error) == (CheckState.UNKNOWN, "KeyError")

    def test_results_of_removed_or_disabled_checks_are_dropped(
        self, db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = threading.Event()

        def slow(check: CheckRecord, allowlist: Allowlist) -> CheckOutcome:
            release.wait(5)
            return CheckOutcome(CheckState.PASS, "ok", "ok")

        monkeypatch.setattr(monitor, "execute_check", slow)
        gone = add_check(db, clock, "gone", "http://127.0.0.1/")
        paused = add_check(db, clock, "paused", "http://127.0.0.1/")
        runner = CheckRunner(db, clock, settings)
        try:
            runner.tick()
            with db.connect() as conn:
                repo = CheckRepository(conn, clock)
                repo.remove("gone", "test")
                repo.set_enabled("paused", False, "test")
            release.set()
            wait_for(lambda: all(i.future.done() for i in runner.inflight.values()))
            assert runner.harvest() == [] and runner.inflight == {}
        finally:
            runner.shutdown()
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            assert repo.get(gone.id) is None and repo.results(gone.id) == []
            assert repo.latest(paused.id) is None and repo.get(paused.id).state is HealthState.UNKNOWN  # type: ignore[union-attr]

    def test_scheduler_tick_includes_checks(
        self, db: Database, clock: FixedClock, settings: Settings, mock_http: MockHTTP
    ) -> None:
        mock_http.routes["/"] = (200, {}, b"ok")
        check = add_check(db, clock, "svc", mock_http.url + "/")
        scheduler = Scheduler(db, clock, loopback_settings(settings))
        try:
            scheduler.tick()
            wait_for(lambda: scheduler.checks.inflight[check.id].future.done())
            scheduler.tick()
        finally:
            scheduler.checks.shutdown()
        assert scheduler.status.last_error is None and get_check(db, clock, check.id).state is HealthState.HEALTHY

    def test_run_now(self, db: Database, clock: FixedClock, settings: Settings, mock_http: MockHTTP) -> None:
        mock_http.routes["/"] = (200, {}, b"ok")
        check = add_check(db, clock, "svc", mock_http.url + "/")
        result = CheckRunner(db, clock, loopback_settings(settings)).run_now(check)
        assert result.outcome is CheckState.PASS and get_check(db, clock, check.id).last_run_at is not None


# --- API and device summary -----------------------------------------------------------------------------------------


def test_checks_api(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, device_token: str, tmp_path: Path
) -> None:
    check = add_check(
        db,
        clock,
        "jenkins",
        "http://127.0.0.1:8080/",
        kind="jenkins",
        params={"credential_file": str(tmp_path / "cred"), "jobs": ["fw"]},
    )
    with db.connect() as conn:
        CheckRepository(conn, clock).record(check, outcome(CheckState.WARN), clock.now())
    assert app_client.get("/api/v1/checks").status_code == 401
    assert app_client.get("/api/v1/checks", headers=bearer(device_token)).status_code == 403
    listing = app_client.get("/api/v1/checks", headers=bearer(admin_token)).json()["checks"]
    assert [(c["name"], c["state"], c["latest"]["outcome"]) for c in listing] == [("jenkins", "DEGRADED", "WARN")]
    assert "credential_file" not in json.dumps(listing) and str(tmp_path) not in json.dumps(listing)
    detail = app_client.get(f"/api/v1/checks/{check.id}?limit=5", headers=bearer(admin_token)).json()
    assert [r["outcome"] for r in detail["results"]] == ["WARN"]
    assert [e["event"] for e in detail["events"]] == ["state_changed", "added"]
    assert app_client.get("/api/v1/checks/chk_00000000", headers=bearer(admin_token)).status_code == 404
    assert app_client.get(f"/api/v1/checks/{check.id}?limit=0", headers=bearer(admin_token)).status_code == 422


def test_device_summary_counts_services(
    app_client: TestClient, db: Database, clock: FixedClock, device_token: str
) -> None:
    with db.connect() as conn:
        repo = CheckRepository(conn, clock)
        for name, state in [("a-ok", CheckState.PASS), ("b-slow", CheckState.WARN), ("c-down", CheckState.FAIL)]:
            repo.record(add_check(db, clock, name, "http://127.0.0.1/"), outcome(state), clock.now())
        add_check(db, clock, "d-new", "http://127.0.0.1/")
        repo.set_enabled("a-ok", True, "test")
        disabled = add_check(db, clock, "e-off", "http://127.0.0.1/")
        repo.record(disabled, outcome(CheckState.FAIL), clock.now())
        repo.set_enabled("e-off", False, "test")
    body = app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()
    assert body["services"] == {"total": 4, "healthy": 1, "degraded": 1, "critical": 1, "offline": 0, "unknown": 1}
    assert body["attention"] == [
        {"name": "c-down", "state": "CRITICAL"},
        {"name": "b-slow", "state": "DEGRADED"},
        {"name": "d-new", "state": "UNKNOWN"},
    ]


# --- CLI ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def cli_env(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    env = tmp_path / "sentinel.env"
    env.write_text(f"SENTINEL_DATA_DIR={tmp_path / 'data'}\nSENTINEL_CHECK_ALLOWLIST=127.0.0.1,::1\n")
    env.chmod(0o600)
    args = ["--env-file", str(env)]
    assert cli.main([*args, "db", "migrate"]) == 0
    capsys.readouterr()
    return args


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_check_lifecycle(capsys: pytest.CaptureFixture[str], cli_env: list[str], mock_http: MockHTTP) -> None:
    mock_http.routes["/health"] = (200, {}, b'{"ok":true}')
    code, out, _ = run_cli(
        capsys,
        *cli_env,
        "check",
        "add",
        "--name",
        "webapp",
        "--kind",
        "http",
        "--target",
        mock_http.url + "/health",
        "--interval",
        "30",
        "--contains",
        "ok",
    )
    assert code == 0 and "added http check webapp" in out and "every 30 s" in out
    code, out, _ = run_cli(capsys, *cli_env, "check", "run", "webapp")
    assert code == 0 and out.startswith("webapp: PASS")
    mock_http.routes["/health"] = (503, {}, b"")
    code, out, _ = run_cli(capsys, *cli_env, "check", "run", "webapp")
    assert code == 1 and "FAIL" in out
    code, out, _ = run_cli(capsys, *cli_env, "check", "list")
    assert code == 0 and "webapp" in out and "CRITICAL" in out and "FAIL: HTTP 503" in out
    assert run_cli(capsys, *cli_env, "check", "disable", "webapp")[1] == "check webapp is disabled\n"
    assert run_cli(capsys, *cli_env, "check", "enable", "webapp")[1] == "check webapp is enabled\n"
    code, _, err = run_cli(capsys, *cli_env, "check", "run", "nope")
    assert code == 1 and "unknown check" in err
    code, out, _ = run_cli(capsys, *cli_env, "check", "remove", "webapp")
    assert code == 0 and "removed check webapp" in out
    assert run_cli(capsys, *cli_env, "check", "list")[1] == "no checks\n"
    assert run_cli(capsys, *cli_env, "check", "remove", "webapp")[0] == 1


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--kind", "http", "--target", "http://192.0.2.32/"], "not on SENTINEL_CHECK_ALLOWLIST"),
        (["--kind", "ping", "--target=-f"], "not an IP address or host name"),
        (["--kind", "http", "--target", "http://127.0.0.1/", "--count", "3"], "unknown parameters"),
        (["--kind", "tcp", "--target", "127.0.0.1:22", "--interval", "5"], "interval must be between"),
        (["--kind", "http", "--target", "http://127.0.0.1/", "--host", "ghost"], "unknown host"),
    ],
)
def test_cli_check_add_refusals(
    capsys: pytest.CaptureFixture[str], cli_env: list[str], extra: list[str], message: str
) -> None:
    code, out, err = run_cli(capsys, *cli_env, "check", "add", "--name", "x", *extra)
    assert code != 0 and message in err and out == ""
    assert run_cli(capsys, *cli_env, "check", "list")[1] == "no checks\n"


def test_cli_jenkins_credential_file_is_checked(
    capsys: pytest.CaptureFixture[str], cli_env: list[str], tmp_path: Path
) -> None:
    cred = tmp_path / "jenkins.cred"
    cred.write_text("user:token-value-123\n")
    cred.chmod(0o644)
    base = [
        "check",
        "add",
        "--name",
        "ci",
        "--kind",
        "jenkins",
        "--target",
        "http://127.0.0.1:8080/",
        "--credential-file",
        str(cred),
        "--jobs",
        "fw,release/nightly",
    ]
    code, _, err = run_cli(capsys, *cli_env, *base)
    assert code == 2 and "chmod 600" in err and "token-value" not in err
    cred.chmod(0o600)
    code, out, err = run_cli(capsys, *cli_env, *base)
    assert code == 0 and "token-value" not in out + err


def test_timestamps_are_utc_strings(db: Database, clock: FixedClock) -> None:
    check = add_check(db, clock, "svc", "http://127.0.0.1/")
    assert check.created_at == "2026-11-24T10:00:00Z" == T0.strftime("%Y-%m-%dT%H:%M:%SZ")


class TestPlainReason:
    """Check results are shown on the board and spoken: no Python exception text."""

    @pytest.mark.parametrize(
        ("exc", "words"),
        [
            (ConnectionRefusedError(61, "Connection refused"), "connection refused"),
            (OSError(65, "No route to host"), "no route to host"),
            (urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")), "connection refused"),
            (
                urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided, or not known")),
                "name does not resolve",
            ),
            (urllib.error.URLError("unknown url type: ftp"), "unknown url type: ftp"),
            (TimeoutError(), "timed out"),
            (urllib.error.URLError(TimeoutError("timed out")), "timed out"),
            (ssl.SSLCertVerificationError(1, "certificate verify failed"), "certificate not trusted"),
            (
                http.client.RemoteDisconnected("Remote end closed connection without response"),
                "connection closed without a reply",
            ),
            (http.client.BadStatusLine("SSH-2.0"), "not an HTTP reply"),
            (ValueError("unknown url type"), "invalid address"),
        ],
    )
    def test_words(self, exc: BaseException, words: str) -> None:
        assert plain_reason(exc) == words
        assert "Errno" not in plain_reason(exc) and "<" not in plain_reason(exc)

    def test_tcp_refused_reads_plainly(self) -> None:
        out = tcp_check.run(f"127.0.0.1:{closed_port()}", {}, 2)
        assert out.outcome is CheckState.FAIL and out.observed == "connection failed: connection refused"
