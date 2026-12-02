"""The board deploy tool (deploy/device/deploy_sentinel_app.py), against a mock board on loopback.

The mock serves the board's file API (mkdir, upload, read-back) and Sentinel's two read-only endpoints on an ephemeral
127.0.0.1 port; the serial console is a fake. Nothing here reaches the real board, the LAN or the internet.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
import threading
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from infra_sentinel.security.tokens import generate_token

TOOL_PATH = Path(__file__).resolve().parents[2] / "deploy" / "device" / "deploy_sentinel_app.py"


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("deploy_sentinel_app", TOOL_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


tool = _load_tool()
TOKEN = generate_token()


# --- Mock board and Sentinel ----------------------------------------------------------------------------------------


@dataclass
class MockBoard:
    files: dict[str, bytes] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=set)
    requests: list[tuple[str, str]] = field(default_factory=list)
    fail_uploads: dict[str, int] = field(default_factory=dict)  # path -> uploads that fail (and delete the file)
    corrupt_reads: dict[str, int] = field(default_factory=dict)  # path -> read-backs that return wrong bytes
    summary: dict[str, Any] = field(
        default_factory=lambda: {
            "v": 1,
            "core_state": "HEALTHY",
            "poll_after_s": 15,
            "stale_after_s": 60,
            "generated_at": "x",
        }
    )
    health_status: int = 200


def _handler(board: MockBoard) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, status: int, body: bytes = b"{}") -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> bytes:
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def do_GET(self) -> None:
            board.requests.append(("GET", self.path))
            if self.path == "/api/v1/health":
                return self._send(board.health_status, b'{"status":"ok"}')
            if self.path == "/api/v1/device/summary":
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self._send(401)
                return self._send(200, json.dumps(board.summary).encode())
            if self.path.startswith("/files/"):
                path = self.path[len("/files") :]
                if path not in board.files:
                    return self._send(404)
                if board.corrupt_reads.get(path, 0) > 0:
                    board.corrupt_reads[path] -= 1
                    return self._send(200, b"corrupted")
                return self._send(200, board.files[path])
            return self._send(404)

        def do_POST(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            board.requests.append(("POST", self.path))
            body = self._body()
            if url.path == "/api/files/mkdir":
                board.dirs.add(json.loads(body)["path"])
                return self._send(200, b'{"ok":true}')
            if url.path == "/api/files/upload":
                path = urllib.parse.parse_qs(url.query)["path"][0]
                if board.fail_uploads.get(path, 0) > 0:
                    board.fail_uploads[path] -= 1
                    board.files.pop(path, None)  # like the real board: a failed upload deletes the file
                    return self._send(500)
                board.files[path] = body
                return self._send(200, b'{"ok":true}')
            return self._send(404)

        def do_DELETE(self) -> None:
            board.requests.append(("DELETE", self.path))
            return self._send(405)

    return Handler


@pytest.fixture
def mock() -> Iterator[tuple[MockBoard, str]]:
    board = MockBoard()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(board))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield board, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@dataclass
class FakeConsole:
    commands: list[str] = field(default_factory=list)
    publish_reply: str = 'cap call publish_app {"app_id":"sentinel"}\n{"ok":true,"app_id":"sentinel"}\n'
    jobs_reply: str = "no jobs\n"

    def __call__(self, cmd: str) -> str:
        self.commands.append(cmd)
        if cmd == tool.CONSOLE_PUBLISH:
            return self.publish_reply
        if cmd == tool.CONSOLE_REMOVE:
            return '{"ok":true,"app_id":"sentinel"}'
        if cmd == tool.CONSOLE_LUA_JOBS:
            return self.jobs_reply
        return ""


def _deploy(board: MockBoard, base: str, console: FakeConsole) -> list[str]:
    log: list[str] = []
    http = tool.urllib_http(timeout=5)
    plan = tool.build_plan(tool.render_config("http://198.51.100.172:8710", TOKEN))
    tool.deploy(tool.Board(base, http, console), http, plan, base, TOKEN, log.append)
    return log


# --- Package and inputs ---------------------------------------------------------------------------------------------


def test_real_package_is_valid() -> None:
    assert tool.validate_package()["id"] == "sentinel"


def test_oversized_script_is_refused(tmp_path: Path) -> None:
    """The board refused a 76 KB main.lua ("Lua script size invalid"); the tool refuses it before uploading."""
    app = _copy_app(tmp_path)
    (app / "scripts" / "sentinel_lab.lua").write_bytes(b"-- " + b"x" * tool.SCRIPT_MAX_BYTES + b"\n")
    with pytest.raises(tool.DeployError, match=r"scripts/sentinel_lab\.lua is \d+ bytes; the board refuses large"):
        tool.validate_package(app)
    assert all((tool.APP_SRC / rel).stat().st_size <= tool.SCRIPT_MAX_BYTES for rel in tool.PACKAGE_FILES)


def _copy_app(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    (app / "fonts").mkdir()  # console v3 (ADR-0022): the package's font faces
    for rel in ("launcher.json", *tool.PACKAGE_FILES):
        (app / rel).write_bytes((tool.APP_SRC / rel).read_bytes())
    return app


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "other"}, "id must be"),
        ({"schema_version": 2}, "schema_version"),
        ({"entry": "scripts/missing.lua"}, "does not exist"),
        ({"entry": "../other/scripts/main.lua"}, "package-relative"),
        ({"order": "2"}, "order must be an integer"),
        ({"visible": "yes"}, "visible must be a boolean"),
        ({"icon": "/system/icon.jpg"}, "icon must be"),
        ({"padding": "x" * 5000}, "limit is 4096"),
    ],
)
def test_invalid_packages_are_refused(tmp_path: Path, change: dict[str, Any], message: str) -> None:
    app = _copy_app(tmp_path)
    manifest = json.loads((app / "launcher.json").read_text()) | change
    (app / "launcher.json").write_text(json.dumps(manifest))
    with pytest.raises(tool.DeployError, match=message):
        tool.validate_package(app)


def test_a_config_json_in_the_package_is_refused(tmp_path: Path) -> None:
    app = _copy_app(tmp_path)
    (app / "config.json").write_text("{}")
    with pytest.raises(tool.DeployError, match="package files must be exactly"):
        tool.validate_package(app)


def test_token_file_rules(tmp_path: Path) -> None:
    good = tmp_path / "device.token"
    good.write_text(TOKEN + "\n")
    good.chmod(0o600)
    assert tool.read_token(good) == TOKEN
    good.chmod(0o644)
    with pytest.raises(tool.DeployError, match="chmod 600"):
        tool.read_token(good)
    bad = tmp_path / "bad.token"
    bad.write_text("not-a-token-secret-value")
    bad.chmod(0o600)
    with pytest.raises(tool.DeployError) as err:
        tool.read_token(bad)
    assert "not-a-token-secret-value" not in str(err.value)
    with pytest.raises(tool.DeployError, match="cannot read"):
        tool.read_token(tmp_path / "missing.token")


@pytest.mark.parametrize("url", ["http://198.51.100.172:8710", "https://203.0.113.5:8710/"])
def test_server_url_accepted(url: str) -> None:
    assert tool.validate_server_url(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8710",
        "http://0.0.0.0:8710",
        "http://mac.local:8710",
        "ftp://198.51.100.172",
        "http://198.51.100.172:8710/api",
        "http://user:pw@198.51.100.172:8710",
        "http://198.51.100.172:8710?x=1",
    ],
)
def test_server_url_refused(url: str) -> None:
    with pytest.raises(tool.DeployError):
        tool.validate_server_url(url)


@pytest.mark.parametrize("ip", ["127.0.0.1", "0.0.0.0", "::1", "fe80::1", "board.local"])  # noqa: S104
def test_board_ip_refused(ip: str) -> None:
    with pytest.raises(tool.DeployError):
        tool.validate_board_ip(ip)


def test_plan_order_and_masking() -> None:
    config = tool.render_config("http://198.51.100.172:8710", TOKEN)
    plan = tool.build_plan(config)
    assert [u.rel for u in plan.uploads] == [*tool.PACKAGE_FILES, "config.json", "launcher.json"]
    assert plan.uploads[len(tool.PACKAGE_FILES) - 1].rel == "scripts/main.lua"  # the entry after its modules
    assert TOKEN not in tool.masked(config) and "sntl_***" in tool.masked(config)
    assert all(u.path.startswith("/apps/sentinel/") for u in plan.uploads)


# --- Guards ---------------------------------------------------------------------------------------------------------


def test_board_refuses_anything_outside_the_app() -> None:
    def no_http(*args: Any) -> tuple[int, bytes]:
        raise AssertionError("must not be called")

    board = tool.Board("http://192.0.2.1", no_http, FakeConsole())
    for cmd in (
        "system_admin restart_device",
        'cap call remove_app {"app_id":"other"}',
        "wifi --set x y",
        'cap call publish_app {"app_id":"other"}',
    ):
        with pytest.raises(tool.DeployError, match="not allowed"):
            board.console(cmd)
    with pytest.raises(tool.DeployError, match="refusing to create"):
        board.mkdir("/apps/other")
    for path in (
        "/apps/other/scripts/main.lua",
        "/router_rules/router_rules.json",
        "/apps/sentinel/../other/x",
        "/apps/sentinelx/main.lua",
    ):
        with pytest.raises(tool.DeployError, match="refusing to touch"):
            board.upload(path, b"x")
        with pytest.raises(tool.DeployError, match="refusing to touch"):
            board.read_back(path)
    with pytest.raises(tool.DeployError, match="unsafe package path"):
        tool.board_path("../other/main.lua")


def test_tool_source_uses_only_get_and_post_and_no_processes() -> None:
    tree = ast.parse(TOOL_PATH.read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not imported & {"subprocess", "pty", "multiprocessing", "requests", "paramiko"}
    methods = {
        n.args[0].value
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr in ("_http", "http")
        and n.args
        and isinstance(n.args[0], ast.Constant)
    }
    assert methods == {"GET", "POST"}


# --- Deploy against the mock ----------------------------------------------------------------------------------------


def test_full_deploy(mock: tuple[MockBoard, str]) -> None:
    board, base = mock
    console = FakeConsole()
    log = _deploy(board, base, console)
    expected = {
        f"/apps/sentinel/{rel}": (tool.APP_SRC / rel).read_bytes() for rel in ("launcher.json", *tool.PACKAGE_FILES)
    }
    expected["/apps/sentinel/config.json"] = tool.render_config("http://198.51.100.172:8710", TOKEN)
    assert board.files == expected
    assert board.dirs == {"/apps", "/apps/sentinel", "/apps/sentinel/scripts", "/apps/sentinel/fonts"}
    uploads = [
        urllib.parse.parse_qs(urllib.parse.urlsplit(p).query)["path"][0]
        for m, p in board.requests
        if m == "POST" and p.startswith("/api/files/upload")
    ]
    assert uploads[-1] == "/apps/sentinel/launcher.json"
    assert board.requests[:2] == [("GET", "/api/v1/health"), ("GET", "/api/v1/device/summary")]
    assert {m for m, _ in board.requests} == {"GET", "POST"}
    assert all(
        p.startswith(
            ("/api/v1/", "/api/files/mkdir", "/api/files/upload?path=/apps/sentinel/", "/files/apps/sentinel/")
        )
        for _, p in board.requests
    )
    assert console.commands == [tool.CONSOLE_PUBLISH, tool.CONSOLE_LUA_JOBS]
    assert TOKEN not in "\n".join(log)


def test_failed_uploads_are_retried_and_verified(mock: tuple[MockBoard, str]) -> None:
    board, base = mock
    board.fail_uploads["/apps/sentinel/scripts/main.lua"] = 2
    board.corrupt_reads["/apps/sentinel/launcher.json"] = 1
    log = _deploy(board, base, FakeConsole())
    assert board.files["/apps/sentinel/scripts/main.lua"] == (tool.APP_SRC / "scripts/main.lua").read_bytes()
    assert any("main.lua (" in line and "on try 3" in line for line in log)
    assert any("launcher.json: read-back mismatch on try 1" in line for line in log)


def test_upload_that_never_succeeds_stops_before_publishing(mock: tuple[MockBoard, str]) -> None:
    board, base = mock
    board.fail_uploads["/apps/sentinel/config.json"] = 99
    console = FakeConsole()
    with pytest.raises(tool.DeployError, match="after 8 attempts"):
        _deploy(board, base, console)
    assert console.commands == []
    assert "/apps/sentinel/launcher.json" not in board.files  # the package never became visible


@pytest.mark.parametrize("setup", ["health_down", "bad_token", "schema"])
def test_sentinel_is_checked_before_touching_the_board(mock: tuple[MockBoard, str], setup: str) -> None:
    board, base = mock
    if setup == "health_down":
        board.health_status = 503
    elif setup == "schema":
        board.summary["v"] = 2
    log: list[str] = []
    http = tool.urllib_http(timeout=5)
    plan = tool.build_plan(tool.render_config("http://198.51.100.172:8710", TOKEN))
    token = generate_token() if setup == "bad_token" else TOKEN
    with pytest.raises(tool.DeployError):
        tool.deploy(tool.Board(base, http, FakeConsole()), http, plan, base, token, log.append)
    assert not any(p.startswith(("/api/files", "/files")) for _, p in board.requests)


def test_unconfirmed_publish_is_an_error(mock: tuple[MockBoard, str]) -> None:
    board, base = mock
    with pytest.raises(tool.DeployError, match="publish_app did not confirm"):
        _deploy(board, base, FakeConsole(publish_reply="Error: app package invalid"))


def test_warns_when_sentinel_is_open(mock: tuple[MockBoard, str]) -> None:
    board, base = mock
    jobs = "work_167c332d running path=/nand/apps/sentinel/scripts/main.lua\n"
    log = _deploy(board, base, FakeConsole(jobs_reply=jobs))
    assert any(line.startswith("NOTE: Sentinel is open") for line in log)


def test_remove_issues_only_remove_app_for_sentinel() -> None:
    console = FakeConsole()
    log: list[str] = []
    tool.remove(tool.Board("http://unused", tool.urllib_http(), console), log.append)
    assert console.commands == [tool.CONSOLE_REMOVE] == ['cap call remove_app {"app_id":"sentinel"}']


# --- CLI ------------------------------------------------------------------------------------------------------------


def test_dry_run_prints_the_plan_without_any_io(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    token_file = tmp_path / "device.token"
    token_file.write_text(TOKEN)
    token_file.chmod(0o600)
    code = tool.main(
        ["--token-file", str(token_file), "--board-ip", "198.51.100.192", "--server-url", "http://198.51.100.172:8710"]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "DRY RUN" in out and TOKEN not in out and '"token":"sntl_***"' in out
    assert out.index("upload?path=/apps/sentinel/config.json") < out.index("upload?path=/apps/sentinel/launcher.json")
    assert "console   cap call publish_app" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["--server-url", "http://127.0.0.1:8710"],
        ["--execute", "--board-ip", "198.51.100.192"],
        ["--board-ip", "localhost"],
    ],
)
def test_cli_refusals(argv: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def no_serial(port: str | None) -> Any:
        raise AssertionError("the serial console must not be opened")

    monkeypatch.setattr(tool, "serial_console", no_serial)
    assert tool.main(argv) == 2
    assert capsys.readouterr().err.startswith("deploy error: ")
