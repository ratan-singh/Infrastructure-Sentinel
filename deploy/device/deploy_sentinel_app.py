#!/usr/bin/env python3
"""Deploy the Infrastructure Sentinel board app to ESP-Mosaico (ESP-Claw factory firmware).

The app is launched from the Mosaico Works app. This tool only installs Sentinel's own package, with the standard
ESP-Claw mechanism: upload files under /apps/sentinel/ (launcher.json last), then `publish_app`.

Modes (default: --dry-run):
  --dry-run   validate the package and print every planned call; touches no serial port and no network
  --execute   deploy to the board (over its serial console and its local HTTP file API)
  --remove    roll back with `remove_app`

Hard limits (enforced in code and tested): board writes only under /apps/sentinel/; HTTP only to the board's file API
(mkdir, upload, read-back) and two read-only Sentinel endpoints; console commands only `wifi --status`, `lua --jobs`
and publish/remove of this one app. Never /api/config, /api/restart, file DELETE, router rules, other apps or the BOOT
hotkey. The device token is read from a mode-600 file, sent only inside config.json, and never printed or saved here.

The dry run needs only Python 3.10+. --execute and --remove talk to the board's serial console through
claw_console.py (next to this file), which needs pyserial; the board's serial port is found automatically when exactly
one ESP USB-Serial/JTAG device is attached, otherwise name it with --serial-port:
  python3 deploy/device/deploy_sentinel_app.py --dry-run --token-file ~/.config/sentinel/device.token
  uv run --with pyserial python deploy/device/deploy_sentinel_app.py --execute --token-file <device token file>
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import pathlib
import re
import socket
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

APP_ID = "sentinel"
TOOL_DIR = pathlib.Path(__file__).resolve().parent
SENTINEL_DIR = TOOL_DIR.parents[1]  # the repository root
APP_SRC = SENTINEL_DIR / "device" / "app"
BOARD_APP_ROOT = f"/apps/{APP_ID}"  # relative to the board's DATA root (/nand)
DEVICE_ENTRY = f"/nand/apps/{APP_ID}/scripts/main.lua"
# Uploaded first (the entry, main.lua, after the modules it requires); then config.json; launcher.json last.
PACKAGE_FILES = (
    # Console v3 (ADR-0022): Sentinel Display (from Orbitron), Rajdhani; ASCII subsets (SIL OFL, see device/fonts/).
    "fonts/sentinel-display-bold.ttf",
    "fonts/rajdhani-semibold.ttf",
    "fonts/rajdhani-bold.ttf",
    "scripts/net.lua",
    "scripts/voice.lua",  # spoken alerts: the audio job (ADR-0021)
    "scripts/sentinel_base.lua",
    "scripts/sentinel_widgets.lua",
    "scripts/sentinel_home.lua",
    "scripts/sentinel_lab.lua",
    "scripts/sentinel_ops.lua",
    "scripts/sentinel_voice.lua",
    "scripts/sentinel_alert.lua",
    "scripts/main.lua",
)
# The board refuses a Lua script above a size it does not document ("Lua script size invalid: 76283 bytes", seen
# 2026-11-25; 35692 bytes ran): every file stays at or under 32 KiB, and larger code is split into modules.
SCRIPT_MAX_BYTES = 32 * 1024
BOARD_DIRS = ("/apps", BOARD_APP_ROOT, f"{BOARD_APP_ROOT}/scripts", f"{BOARD_APP_ROOT}/fonts")
UPLOAD_ATTEMPTS = 8  # a failed upload deletes the file on the board, so every upload is retried and read back
DEFAULT_SERVER_PORT = 8710
MANIFEST_MAX_BYTES = 4096
TOKEN_RE = re.compile(r"sntl_[A-Za-z0-9_-]{43}")

CONSOLE_WIFI_STATUS = "wifi --status"
CONSOLE_LUA_JOBS = "lua --jobs"
CONSOLE_PUBLISH = f'cap call publish_app {{"app_id":"{APP_ID}"}}'
CONSOLE_REMOVE = f'cap call remove_app {{"app_id":"{APP_ID}"}}'
ALLOWED_CONSOLE = frozenset({CONSOLE_WIFI_STATUS, CONSOLE_LUA_JOBS, CONSOLE_PUBLISH, CONSOLE_REMOVE})
SERVER_PATHS = frozenset({"/api/v1/health", "/api/v1/device/summary"})
PYSERIAL_HINT = (
    "--execute and --remove need pyserial, for example: "
    "uv run --with pyserial python deploy/device/deploy_sentinel_app.py ..."
)

Http = Callable[[str, str, bytes | None, dict[str, str]], tuple[int, bytes]]
Console = Callable[[str], str]


class DeployError(Exception):
    pass


# --- Package --------------------------------------------------------------------------------------------------------


def validate_package(app_dir: pathlib.Path = APP_SRC) -> dict[str, object]:
    """Check the package against the ESP-Claw app package spec (app_creator/references/app-package-spec.md)."""
    manifest_path = app_dir / "launcher.json"
    try:
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw)
    except (OSError, ValueError) as e:
        raise DeployError(f"cannot read {manifest_path}: {e}") from None
    problems = []
    if not isinstance(manifest, dict):
        raise DeployError("launcher.json must be a JSON object")
    if len(raw) > MANIFEST_MAX_BYTES:
        problems.append(f"launcher.json is {len(raw)} bytes; the limit is {MANIFEST_MAX_BYTES}")
    if manifest.get("schema_version") != 1:
        problems.append("schema_version must be 1")
    if manifest.get("id") != APP_ID:
        problems.append(f"id must be {APP_ID!r} (it must match the board package directory)")
    entry = manifest.get("entry")
    if not isinstance(entry, str) or not _safe_relative(entry) or not entry.endswith(".lua"):
        problems.append("entry must be a package-relative .lua path")
    elif not (app_dir / entry).is_file():
        problems.append(f"entry {entry} does not exist")
    if not isinstance(manifest.get("display_name", ""), str):
        problems.append("display_name must be a string")
    if not isinstance(manifest.get("args", {}), dict):
        problems.append("args must be an object")
    if type(manifest.get("order", 0)) is not int:
        problems.append("order must be an integer")
    if type(manifest.get("visible", True)) is not bool:
        problems.append("visible must be a boolean")
    if "icon" in manifest:
        icon = manifest["icon"]
        if not isinstance(icon, str) or not _safe_relative(icon) or not icon.endswith((".jpg", ".jpeg")):
            problems.append("icon must be a package-relative .jpg/.jpeg path")
    for rel in PACKAGE_FILES:
        size = (app_dir / rel).stat().st_size if (app_dir / rel).is_file() else 0
        if size > SCRIPT_MAX_BYTES:
            problems.append(f"{rel} is {size} bytes; the board refuses large scripts (keep each <= {SCRIPT_MAX_BYTES})")
    expected = {"launcher.json", *PACKAGE_FILES}
    present = {p.relative_to(app_dir).as_posix() for p in app_dir.rglob("*") if p.is_file()}
    if present != expected:
        problems.append(f"package files must be exactly {sorted(expected)}, found {sorted(present)}")
    if problems:
        raise DeployError("invalid app package: " + "; ".join(problems))
    return manifest


def _safe_relative(path: str) -> bool:
    return bool(path) and not path.startswith("/") and "\\" not in path and ".." not in path.split("/")


def board_path(rel: str) -> str:
    """Board path for a package-relative file; refuses anything outside /apps/sentinel/."""
    if not _safe_relative(rel):
        raise DeployError(f"refusing unsafe package path {rel!r}")
    return f"{BOARD_APP_ROOT}/{rel}"


# --- Token and config -----------------------------------------------------------------------------------------------


def read_token(path: pathlib.Path) -> str:
    """The device token from a private file. Never echoes the file's content."""
    try:
        info = path.stat()
    except OSError as e:
        raise DeployError(f"cannot read token file {path}: {e.strerror}") from None
    if not stat.S_ISREG(info.st_mode):
        raise DeployError(f"token file {path} is not a regular file")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise DeployError(f"token file {path} is accessible to other users; run: chmod 600 {path}")
    token = path.read_text(encoding="ascii", errors="replace").strip()
    if not TOKEN_RE.fullmatch(token):
        raise DeployError(f"token file {path} does not contain a Sentinel token (sntl_ + 43 characters)")
    return token


def validate_server_url(url: str) -> str:
    """The Sentinel address as the board will use it: http(s)://<LAN IP>:<port>, no path, never loopback."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path not in ("", "/"):
        raise DeployError("server URL must look like http://<IP address>:<port>")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise DeployError("server URL must not contain a query, fragment or credentials")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        raise DeployError("server URL must use an IP address (the board resolves no local host names)") from None
    if address.is_loopback or address.is_unspecified:
        raise DeployError("server URL must be this computer's LAN address as seen by the board, not loopback")
    return f"{parsed.scheme}://{parsed.netloc}"


def validate_board_ip(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise DeployError("board IP must be an IP address") from None
    if address.is_loopback or address.is_unspecified or address.version != 4:
        raise DeployError("board IP must be the board's IPv4 LAN address")
    return value


def render_config(server_url: str, token: str) -> bytes:
    return json.dumps({"server": server_url, "token": token}, separators=(",", ":")).encode("ascii")


def masked(data: bytes) -> str:
    return TOKEN_RE.sub("sntl_***", data.decode("ascii", "replace"))


# --- Plan -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Upload:
    rel: str
    data: bytes

    @property
    def path(self) -> str:
        return board_path(self.rel)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass
class Plan:
    uploads: list[Upload] = field(default_factory=list)

    def describe(self, board: str, server: str) -> list[str]:
        lines = [
            f"HTTP GET  {server}/api/v1/health                 (Sentinel answers from this computer)",
            f"HTTP GET  {server}/api/v1/device/summary         (the device token is accepted)",
        ]
        lines += [f'HTTP POST http://{board}/api/files/mkdir  {{"path":"{d}"}}' for d in BOARD_DIRS]
        for u in self.uploads:
            last = "  (last: makes the package visible)" if u.rel == "launcher.json" else ""
            lines.append(
                f"HTTP POST http://{board}/api/files/upload?path={u.path}  {len(u.data)} B, "
                f"up to {UPLOAD_ATTEMPTS} attempts{last}"
            )
            lines.append(f"HTTP GET  http://{board}/files{u.path}  (read back, sha256 {u.sha256[:16]}...)")
        lines.append(f"console   {CONSOLE_PUBLISH}")
        lines.append(f"console   {CONSOLE_LUA_JOBS}  (read-only; warns if Sentinel is open)")
        return lines


def build_plan(config: bytes, app_dir: pathlib.Path = APP_SRC) -> Plan:
    validate_package(app_dir)
    plan = Plan([Upload(rel, (app_dir / rel).read_bytes()) for rel in PACKAGE_FILES])
    plan.uploads.append(Upload("config.json", config))
    plan.uploads.append(Upload("launcher.json", (app_dir / "launcher.json").read_bytes()))
    return plan


# --- Guarded I/O ----------------------------------------------------------------------------------------------------


class Board:
    """The board's file API and console, restricted to what deploying this one app needs."""

    def __init__(self, base_url: str, http: Http, console: Console) -> None:
        self.base = base_url.rstrip("/")
        self._http = http
        self._console = console

    def console(self, cmd: str) -> str:
        if cmd not in ALLOWED_CONSOLE:
            raise DeployError(f"console command not allowed: {cmd!r}")
        return self._console(cmd)

    def mkdir(self, path: str) -> None:
        if path not in BOARD_DIRS:
            raise DeployError(f"refusing to create {path!r}")
        body = json.dumps({"path": path}).encode()
        headers = {"Content-Type": "application/json"}
        status, resp = self._http("POST", f"{self.base}/api/files/mkdir", body, headers)
        if status != 200:
            raise DeployError(f"mkdir {path} failed: HTTP {status} {resp[:120]!r}")

    def upload(self, path: str, data: bytes) -> int:
        self._check_app_path(path)
        url = f"{self.base}/api/files/upload?path={urllib.parse.quote(path)}"
        status, _ = self._http("POST", url, data, {"Content-Type": "application/octet-stream"})
        return status

    def read_back(self, path: str) -> bytes | None:
        self._check_app_path(path)
        status, body = self._http("GET", f"{self.base}/files{path}", None, {})
        return body if status == 200 else None

    @staticmethod
    def _check_app_path(path: str) -> None:
        if not path.startswith(BOARD_APP_ROOT + "/") or ".." in path.split("/"):
            raise DeployError(f"refusing to touch {path!r}: only {BOARD_APP_ROOT}/ belongs to this app")


def check_server(http: Http, server_url: str, token: str) -> None:
    """Sentinel must answer, and accept the device token, before anything is sent to the board."""
    for path, headers in (("/api/v1/health", {}), ("/api/v1/device/summary", {"Authorization": f"Bearer {token}"})):
        if path not in SERVER_PATHS:
            raise DeployError(f"refusing server path {path!r}")
        status, body = http("GET", server_url + path, None, headers)
        if status != 200:
            hint = " (is the device token valid and of scope 'device'?)" if status in (401, 403) else ""
            raise DeployError(f"Sentinel at {server_url}{path} answered HTTP {status}{hint}")
        if path.endswith("/summary"):
            try:
                summary = json.loads(body)
            except ValueError:
                raise DeployError("Sentinel's device summary is not JSON") from None
            if summary.get("v") != 1:
                raise DeployError(f"Sentinel's device summary has schema {summary.get('v')!r}; the app needs 1")


def upload_verified(board: Board, item: Upload, log: Callable[[str], None]) -> None:
    for attempt in range(1, UPLOAD_ATTEMPTS + 1):
        status = board.upload(item.path, item.data)
        if status == 200:
            back = board.read_back(item.path)
            if back is not None and hashlib.sha256(back).hexdigest() == item.sha256:
                retry = "" if attempt == 1 else f" on try {attempt}"
                log(f"  uploaded {item.path} ({len(item.data)} B, verified){retry}")
                return
            log(f"  {item.path}: read-back mismatch on try {attempt}; uploading again")
        else:
            log(f"  {item.path}: HTTP {status} on try {attempt}; uploading again")
    raise DeployError(
        f"could not upload {item.path} after {UPLOAD_ATTEMPTS} attempts; the file may be missing on the "
        "board. Re-run the deploy, or roll back with --remove."
    )


def _console_ok(output: str, app_id: str = APP_ID) -> bool:
    """True if the console printed a JSON result like {"ok":true,"app_id":"sentinel"}."""
    match = re.search(r"\{[^{}]*\"ok\"\s*:\s*true[^{}]*\}", output)
    if match is None:
        return False
    return f'"{app_id}"' in match.group(0)


def deploy(board: Board, http: Http, plan: Plan, server_url: str, token: str, log: Callable[[str], None]) -> None:
    log(f"checking Sentinel at {server_url}")
    check_server(http, server_url, token)
    for d in BOARD_DIRS:
        board.mkdir(d)
    log(f"uploading {len(plan.uploads)} files (launcher.json last)")
    for item in plan.uploads:
        upload_verified(board, item, log)
    out = board.console(CONSOLE_PUBLISH)
    if not _console_ok(out):
        raise DeployError(f"publish_app did not confirm: {out.strip()[:200]}")
    log("published: Sentinel is now listed in the Works app")
    jobs = board.console(CONSOLE_LUA_JOBS)
    if any("running" in line and DEVICE_ENTRY in line for line in jobs.splitlines()):
        log(
            "NOTE: Sentinel is open on the board and still runs the old code. Close it (Back) and reopen it from Works."
        )


def remove(board: Board, log: Callable[[str], None]) -> None:
    out = board.console(CONSOLE_REMOVE)
    if not _console_ok(out):
        raise DeployError(f"remove_app did not confirm: {out.strip()[:200]}")
    log("removed /nand/apps/sentinel and refreshed the app registry")


# --- Real transports (used only by --execute / --remove) ------------------------------------------------------------


def urllib_http(timeout: float = 20.0) -> Http:
    def call(method: str, url: str, data: bytes | None, headers: dict[str, str]) -> tuple[int, bytes]:
        if not url.startswith(("http://", "https://")):
            raise DeployError(f"refusing non-HTTP URL {url!r}")
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310 (checked above)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (checked above)
                return int(response.status), response.read()
        except urllib.error.HTTPError as e:
            return int(e.code), e.read()
        except (urllib.error.URLError, OSError) as e:
            return 0, str(getattr(e, "reason", e)).encode()

    return call


def serial_console(port: str | None) -> Console:  # pragma: no cover - needs the board
    def run(cmd: str) -> str:
        if str(TOOL_DIR) not in sys.path:
            sys.path.insert(0, str(TOOL_DIR))
        from claw_console import LOG_DIR, ClawConsole, PortNotFoundError, find_port

        try:
            device = port or find_port()
        except PortNotFoundError as e:
            raise DeployError(str(e)) from None
        except ImportError:
            raise DeployError(PYSERIAL_HINT) from None
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            con = ClawConsole(device, LOG_DIR / "sentinel-deploy.log")
        except ImportError:
            raise DeployError(PYSERIAL_HINT) from None
        try:
            con.drain()
            return str(con.run(cmd, idle=2.0, total=60))
        finally:
            con.close()

    return run


def discover_board_ip(console: Console) -> str:
    out = console(CONSOLE_WIFI_STATUS)
    match = re.search(r"sta_connected=1 .*?sta_ip=(\d+\.\d+\.\d+\.\d+)", out)
    if not match:
        raise DeployError("the board is not connected to Wi-Fi (wifi --status)")
    return validate_board_ip(match.group(1))


def local_ip_towards(ip: str) -> str:
    """This computer's address on the route to the board. A UDP connect only picks a route; no packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((ip, 80))
        return str(s.getsockname()[0])


# --- CLI ------------------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="default: plan only, no serial port or network")
    mode.add_argument("--execute", action="store_true", help="deploy the app to the board")
    mode.add_argument("--remove", action="store_true", help="remove the app from the board")
    ap.add_argument("--token-file", type=pathlib.Path, help="mode-600 file holding the device token")
    ap.add_argument("--board-ip", help="the board's IP address (default: read with `wifi --status` over serial)")
    ap.add_argument(
        "--server-url",
        help=f"Sentinel as the board reaches it (default: http://<this computer's address "
        f"towards the board>:{DEFAULT_SERVER_PORT})",
    )
    ap.add_argument(
        "--serial-port",
        help="serial device of the board console (default: the one ESP USB-Serial/JTAG device attached)",
    )
    args = ap.parse_args(argv)

    try:
        if args.remove:
            board = Board("http://unused", urllib_http(), serial_console(args.serial_port))
            remove(board, print)
            return 0
        token = read_token(args.token_file) if args.token_file else None
        if args.execute:
            if token is None:
                raise DeployError("--execute needs --token-file")
            console = serial_console(args.serial_port)
            board_ip = validate_board_ip(args.board_ip) if args.board_ip else discover_board_ip(console)
            server = validate_server_url(
                args.server_url or f"http://{local_ip_towards(board_ip)}:{DEFAULT_SERVER_PORT}"
            )
            plan = build_plan(render_config(server, token))
            http = urllib_http()
            deploy(Board(f"http://{board_ip}", http, console), http, plan, server, token, print)
            return 0
        # Dry run: no serial port, no network.
        board_label = validate_board_ip(args.board_ip) if args.board_ip else "<board IP from `wifi --status`>"
        server = (
            validate_server_url(args.server_url)
            if args.server_url
            else (f"http://<this computer's address towards the board>:{DEFAULT_SERVER_PORT}")
        )
        config = render_config(server, token or "sntl_" + "x" * 43)
        plan = build_plan(config)
        print("Sentinel board app: DRY RUN (nothing is sent; no serial port or network is used)")
        print(f"package {APP_SRC.relative_to(SENTINEL_DIR)} is valid; config.json would be {masked(config)}")
        if token is None:
            print("note: no --token-file given; --execute will need one")
        if not args.board_ip:
            print(f"console   {CONSOLE_WIFI_STATUS}  (read-only; finds the board's IP)")
        for line in plan.describe(board_label, server):
            print(line)
        print("never: /api/config, /api/restart, file DELETE, router rules, other apps' files, the BOOT hotkey")
        return 0
    except DeployError as e:
        print(f"deploy error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
