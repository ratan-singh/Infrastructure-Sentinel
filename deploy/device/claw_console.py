#!/usr/bin/env python3
"""Read-only client for the ESP-Claw `app>` console on ESP-Mosaico.

Sends one console command at a time and returns the full response, with no
terminal scrollback limits. Each session writes a raw byte log to logs/serial/
(at the repository root; ignored by git).

Safety:
- Only commands on READ_ONLY allowlists run. Anything else needs --allow-unsafe:
  use it only when you know exactly what the command does to the board.
- The board uses the chip's USB-Serial/JTAG (VID 0x303A, PID 0x1001). On that
  interface DTR/RTS changes can reset the chip or set the download-boot flag:
  RTS=1/DTR=0 resets it; RTS=1/DTR=1 does nothing. The port opens with both lines
  asserted (pyserial's default) and they are never toggled.

The serial port is found automatically when exactly one ESP USB-Serial/JTAG device
is attached; otherwise name it with --port (for example /dev/ttyACM0 on Linux or
/dev/cu.usbmodem<location> on macOS).

Needs pyserial (`pip install pyserial`, or `uv run --with pyserial python ...`).

Usage:
  python deploy/device/claw_console.py "help" "cap groups"
  python deploy/device/claw_console.py --port /dev/ttyACM0 'cap call list_dir {"path":"/system/skills"}'
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import sys
import time
from typing import Any

# USB identity of the ESP chip's built-in USB-Serial/JTAG, which carries the board's console.
ESP_USB_VID = 0x303A
ESP_USB_PID = 0x1001
BAUD = 115200
PROMPT = "app>"
REPO = pathlib.Path(__file__).resolve().parents[2]
LOG_DIR = REPO / "logs" / "serial"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Console commands that only read state. A bare command (no args) or an exact match.
READ_ONLY_COMMANDS = {
    "help",
    "cap list",
    "cap groups",
    "hwmap",
    "skill",
    "ls",
    "wifi --status",
    "scheduler --list",
    "scheduler -l",
    "router --rules",
    "router --last",
    "lua --jobs",
}
# Commands allowed with any arguments (path listing only).
READ_ONLY_PREFIXES = ("ls ",)
# `cap call <name> <json>` capabilities that only read state.
READ_ONLY_CAPS = {
    "read_file",
    "list_dir",
    "list_skill",
    "scheduler_list",
    "scheduler_get",
    "lua_list_async_jobs",
    "lua_get_async_job",
    "lua_tail_async_job",
    "memory_list",
    "memory_recall",
    "list_router_rules",
    "get_router_rule",
    "system_query",
}


class PortNotFoundError(Exception):
    pass


def is_read_only(cmd: str) -> bool:
    c = " ".join(cmd.split())
    if c in READ_ONLY_COMMANDS or c.startswith(READ_ONLY_PREFIXES):
        return True
    m = re.match(r"^cap call (\S+)(?:\s+(.*))?$", c)
    if m and m.group(1) in READ_ONLY_CAPS:
        if m.group(2):
            json.loads(m.group(2))  # reject malformed JSON before it reaches the device
        return True
    return False


def find_port() -> str:
    """The serial device of the one attached ESP USB-Serial/JTAG; refuses to guess between several or none."""
    from serial.tools import list_ports  # type: ignore[import-not-found, import-untyped, unused-ignore]

    found = sorted(
        str(p.device) for p in list_ports.comports() if p.vid == ESP_USB_VID and p.pid == ESP_USB_PID and p.device
    )
    if len(found) == 1:
        return found[0]
    if not found:
        raise PortNotFoundError(
            f"no ESP USB-Serial/JTAG device ({ESP_USB_VID:04x}:{ESP_USB_PID:04x}) found; connect the board or "
            "name its serial port with --port"
        )
    raise PortNotFoundError(f"several ESP devices found ({', '.join(found)}); choose one with --port")


class ClawConsole:
    def __init__(self, port: str, log_path: pathlib.Path) -> None:
        import serial  # type: ignore[import-not-found, import-untyped, unused-ignore]

        self.log = open(log_path, "ab")  # noqa: SIM115 (closed in close())
        self.ser: Any = serial.Serial()
        self.ser.port = port
        self.ser.baudrate = BAUD
        self.ser.timeout = 0.05
        self.ser.exclusive = True
        # Leave DTR and RTS asserted (pyserial default). See module docstring.
        self.ser.dtr = True
        self.ser.rts = True
        self.ser.open()

    def close(self) -> None:
        self.ser.close()
        self.log.close()

    def _log(self, tag: bytes, data: bytes) -> None:
        stamp = dt.datetime.now().isoformat(timespec="milliseconds").encode()
        self.log.write(b"\n[" + stamp + b" " + tag + b"]\n" + data)
        self.log.flush()

    def read_until_idle(self, idle: float, total: float, want_prompt: bool) -> bytes:
        buf = bytearray()
        start = last = time.monotonic()
        while True:
            chunk: bytes = self.ser.read(4096)
            now = time.monotonic()
            if chunk:
                buf += chunk
                last = now
            idle_for = now - last
            tail = ANSI_RE.sub("", buf[-64:].decode("utf-8", "replace")).rstrip()
            at_prompt = tail.endswith(PROMPT)
            if (at_prompt or not want_prompt) and idle_for >= idle:
                break
            if now - start >= total:
                break
        if buf:
            self._log(b"RX", bytes(buf))
        return bytes(buf)

    def drain(self) -> bytes:
        return self.read_until_idle(idle=0.5, total=3.0, want_prompt=False)

    def run(self, cmd: str, idle: float = 1.0, total: float = 60.0) -> str:
        data = (cmd + "\r").encode()
        self._log(b"TX", data)
        self.ser.write(data)
        self.ser.flush()
        raw = self.read_until_idle(idle=idle, total=total, want_prompt=True)
        return clean(raw, cmd)


def clean(raw: bytes, cmd: str) -> str:
    text = ANSI_RE.sub("", raw.decode("utf-8", "replace")).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    # Drop the echoed command line and the trailing prompt.
    if lines and lines[0].strip().endswith(cmd.strip()):
        lines = lines[1:]
    while lines and (not lines[-1].strip() or lines[-1].strip() == PROMPT):
        lines.pop()
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("commands", nargs="+")
    ap.add_argument("--port", help="serial device of the board console (default: the one ESP USB-Serial/JTAG attached)")
    ap.add_argument("--idle", type=float, default=1.0, help="seconds of silence after the prompt before returning")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--out", type=pathlib.Path, help="write the (last) command's cleaned output here")
    ap.add_argument("--allow-unsafe", action="store_true", help="run non-allowlisted commands (at your own risk)")
    args = ap.parse_args()

    for cmd in args.commands:
        try:
            ok = is_read_only(cmd)
        except json.JSONDecodeError as e:
            print(f"refusing: malformed JSON in {cmd!r}: {e}", file=sys.stderr)
            return 2
        if not ok and not args.allow_unsafe:
            print(f"refusing non-read-only command without --allow-unsafe: {cmd!r}", file=sys.stderr)
            return 2

    try:
        port = args.port or find_port()
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        con = ClawConsole(port, LOG_DIR / f"{dt.date.today().isoformat()}.log")
    except PortNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except ImportError:
        print("error: this tool needs pyserial (pip install pyserial, or uv run --with pyserial ...)", file=sys.stderr)
        return 2
    try:
        pending = con.drain()
        if pending.strip():
            print("[pending output before first command]\n" + clean(pending, ""), file=sys.stderr)
        out = ""
        for cmd in args.commands:
            out = con.run(cmd, idle=args.idle, total=args.timeout)
            if len(args.commands) > 1:
                print(f"===== {cmd}")
            print(out)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(out + "\n")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
