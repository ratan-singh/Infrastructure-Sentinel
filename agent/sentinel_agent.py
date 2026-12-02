#!/usr/bin/env python3
# ruff: noqa: UP006, UP035, UP045 -- runs on Python 3.9 (monitored hosts): keeps typing.Dict/List/Optional forms.
"""Infrastructure Sentinel Node Agent: reads local Linux or macOS metrics and pushes them to Sentinel.

One file, Python 3.9+, standard library only, read-only on the host. It needs no root and no listening port. On
Linux it reads /proc and /sys (including the serial and USB devices attached: sysfs only, no device is opened), calls
statvfs() on the configured filesystems, asks the kernel whether the clock is synchronised, and runs no commands. On
macOS (MacCollector) it asks the kernel directly (sysctl, Mach CPU ticks, statvfs) and runs only the read-only tools
listed in MAC_TOOLS, for what macOS offers no call for. Either way it optionally lists Docker containers (read-only
GET on the Docker socket, only with "docker": true), and POSTs reports
to Sentinel with its own host-bound token. If Sentinel is unreachable it keeps collecting into a bounded queue
(oldest samples dropped first, and the number dropped is reported) and retries with exponential backoff and jitter.

  sentinel_agent.py --config /etc/sentinel-agent/agent.json          run (systemd)
  sentinel_agent.py --config agent.json --once                        collect one sample and print it (no network)
  sentinel_agent.py --config agent.json --root tests/fixtures/pi      read /proc and /sys from a fixture tree

Config (JSON): {"core_url": "http://198.51.100.172:8710", "token_file": "/etc/sentinel-agent/token",
                "interval_s": 30, "mounts": ["/"], "processes": ["dockerd"], "queue_max": 240, "timeout_s": 10,
                "docker": false, "containers": [], "devices": [], "units": []}
  containers: Docker containers that must be running and healthy (needs "docker": true)
  devices:    serial devices that must be attached: "ttyACM0" (macOS: "cu.usbmodem1101"), "303a:1001" (USB
              vendor:product) or "serial:<USB serial>"
  units:      services that must be running: systemd units ("docker" or "docker.service"); on macOS launchd labels
              ("com.docker.vmnetd"), looked up as system/<label>, then gui/<uid>/<label>
Protocol: docs/adr/0005-agent-protocol.md.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import datetime as dt
import json
import logging
import os
import plistlib
import random
import re
import signal
import socket
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

AGENT_VERSION = "0.5.1"
PROTOCOL = 1
MAX_BATCH = 20  # samples per report
BACKOFF_MAX_S = 300
TOKEN_RE = re.compile(r"sntl_[A-Za-z0-9_-]{43}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,127}")  # container, unit and device names
DEVICE_RE = re.compile(r"tty(ACM|USB)\d+|cu\.[A-Za-z0-9_.-]{1,80}|[0-9a-f]{4}:[0-9a-f]{4}|serial:[A-Za-z0-9_.:-]{1,64}")
TIME_ERROR = 5  # adjtimex(): the kernel clock is not synchronised
TAINT_OOPS = 128  # /proc/sys/kernel/tainted, flag D: the kernel died (oops) since boot
TAINT_WARN = 512  # flag W: a kernel warning since boot
DOCKER_REPLY_MAX = 1024 * 1024
MAX_CONTAINERS = 50

log = logging.getLogger("sentinel-agent")

StatVfs = Callable[[str], Any]


class AgentError(Exception):
    pass


# --- Configuration --------------------------------------------------------------------------------------------------


class Config:
    def __init__(self, raw: Dict[str, Any]) -> None:
        known = {
            "core_url",
            "token_file",
            "interval_s",
            "mounts",
            "processes",
            "queue_max",
            "timeout_s",
            "docker",
            "docker_socket",
            "containers",
            "devices",
            "units",
        }
        unknown = set(raw) - known
        if unknown:
            raise AgentError(f"unknown config keys: {sorted(unknown)}")
        self.core_url = str(raw.get("core_url", "")).rstrip("/")
        if not re.match(r"^https?://[^/\s?#]+$", self.core_url):
            raise AgentError("core_url must look like http://<host>:<port>")
        self.token_file = str(raw.get("token_file", "/etc/sentinel-agent/token"))
        self.interval_s = _int(raw.get("interval_s", 30), 10, 600, "interval_s")
        self.mounts = [str(m) for m in raw.get("mounts", ["/"])]
        if not self.mounts or not all(m.startswith("/") for m in self.mounts):
            raise AgentError("mounts must be a non-empty list of absolute paths")
        self.processes = [str(p) for p in raw.get("processes", [])]
        self.queue_max = _int(raw.get("queue_max", 240), 1, 10000, "queue_max")
        self.timeout_s = _int(raw.get("timeout_s", 10), 1, 60, "timeout_s")
        self.docker = raw.get("docker", False)
        if not isinstance(self.docker, bool):
            raise AgentError("docker must be true or false")
        self.docker_socket = str(raw.get("docker_socket", "/var/run/docker.sock"))
        if not self.docker_socket.startswith("/"):
            raise AgentError("docker_socket must be an absolute path")
        self.containers = _names(raw.get("containers", []), NAME_RE, "containers")
        if self.containers and not self.docker:
            raise AgentError('containers need "docker": true')
        self.devices = _names(raw.get("devices", []), DEVICE_RE, "devices")
        self.units = _names(raw.get("units", []), NAME_RE, "units")


def _int(value: Any, lo: int, hi: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise AgentError(f"{name} must be an integer between {lo} and {hi}")
    return value


def _names(value: Any, pattern: re.Pattern[str], name: str) -> List[str]:
    if (
        not isinstance(value, list)
        or len(value) > 50
        or not all(isinstance(v, str) and pattern.fullmatch(v) for v in value)
    ):
        raise AgentError(f"{name} must be a list of names (see the config help at the top of sentinel_agent.py)")
    return list(value)


def load_config(path: str) -> Config:
    try:
        with open(path, encoding="utf-8") as f:
            return Config(json.load(f))
    except (OSError, ValueError) as e:
        raise AgentError(f"cannot read config {path}: {e}") from None


def read_token(path: str) -> str:
    try:
        st = os.stat(path)
        with open(path, encoding="ascii", errors="replace") as f:
            token = f.read().strip()
    except OSError as e:
        raise AgentError(f"cannot read token file {path}: {e.strerror}") from None
    if st.st_mode & 0o077:
        raise AgentError(f"token file {path} is accessible to other users; run: chmod 600 {path}")
    if not TOKEN_RE.fullmatch(token):
        raise AgentError(f"token file {path} does not contain a Sentinel token")
    return token


# --- Collectors -----------------------------------------------------------------------------------------------------


class Collector:
    """Reads one sample. `root` is "/" on a host, or a fixture tree in tests."""

    def __init__(
        self,
        cfg: Config,
        root: str = "/",
        statvfs: Optional[StatVfs] = None,
        clock_state: Optional[Callable[[], int]] = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.root = root
        self.statvfs: StatVfs = statvfs or os.statvfs
        # The kernel's clock state is only read on the real host (a fixture tree has no kernel to ask).
        self.clock_state = clock_state or (
            kernel_clock_state if root == "/" and sys.platform.startswith("linux") else None
        )
        self.monotonic = monotonic
        self._prev_cpu: Optional[Tuple[int, int]] = None
        self._oom_last: Optional[int] = None
        self._oom_events: Deque[Tuple[float, int]] = collections.deque()
        self._platform: Optional[Dict[str, str]] = None
        self._prev_io: Optional[Tuple[float, Dict[str, Tuple[int, int]], Dict[str, Tuple[int, int, int, int]]]] = None

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel.lstrip("/"))

    def read(self, rel: str) -> str:
        with open(self.path(rel), encoding="utf-8", errors="replace") as f:
            return f.read()

    def sample(self, now: Optional[dt.datetime] = None) -> Dict[str, Any]:
        metrics: Dict[str, Any] = {}
        errors: List[Dict[str, str]] = []
        for name, fn in (
            ("cpu", self.cpu),
            ("load", self.load),
            ("memory", self.memory),
            ("uptime", self.uptime),
            ("disks", self.disks),
            ("temperature", self.temperature),
            ("throttling", self.throttling),
            ("network", self.network),
            ("processes", self.processes),
            ("platform", self.platform),
            ("throughput", self.throughput),
            ("top_processes", self.top_processes),
            ("time", self.time_sync),
            ("kernel", self.kernel),
            ("devices", self.devices),
            ("units", self.units),
            ("containers", self.containers),
        ):
            try:
                metrics.update(fn())
            except Exception as e:  # one collector failing never stops the others
                errors.append({"collector": name, "message": f"{type(e).__name__}: {e}"[:200]})
        observed = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds").replace("+00:00", "Z")
        return {"observed_at": observed, "metrics": metrics, "errors": errors}

    def cpu(self) -> Dict[str, Any]:
        fields = [int(x) for x in self.read("/proc/stat").splitlines()[0].split()[1:]]
        idle = fields[3] + (fields[4] if len(fields) > 4 else 0)  # idle + iowait
        total = sum(fields[:8])  # guest time is already included in user/nice
        out: Dict[str, Any] = {"cpu_count": os.cpu_count() if self.root == "/" else self._fixture_cpu_count()}
        if self._prev_cpu is not None:
            d_total, d_idle = total - self._prev_cpu[0], idle - self._prev_cpu[1]
            if d_total > 0:
                out["cpu_used_pct"] = round(100.0 * (d_total - d_idle) / d_total, 1)
        self._prev_cpu = (total, idle)
        return out

    def _fixture_cpu_count(self) -> int:
        return sum(1 for line in self.read("/proc/stat").splitlines() if re.match(r"cpu\d+ ", line))

    def load(self) -> Dict[str, Any]:
        parts = self.read("/proc/loadavg").split()
        return {"load_1m": float(parts[0]), "load_5m": float(parts[1]), "load_15m": float(parts[2])}

    def memory(self) -> Dict[str, Any]:
        info: Dict[str, int] = {}
        for line in self.read("/proc/meminfo").splitlines():
            m = re.match(r"(\w+):\s+(\d+)", line)
            if m:
                info[m.group(1)] = int(m.group(2)) * 1024
        total, available = info["MemTotal"], info.get("MemAvailable", info.get("MemFree", 0))
        swap_total, swap_free = info.get("SwapTotal", 0), info.get("SwapFree", 0)
        return {
            "mem_total_bytes": total,
            "mem_available_bytes": available,
            "mem_used_pct": round(100.0 * (total - available) / total, 1) if total else None,
            "swap_total_bytes": swap_total,
            "swap_used_bytes": swap_total - swap_free,
            "swap_used_pct": round(100.0 * (swap_total - swap_free) / swap_total, 1) if swap_total else 0.0,
        }

    def uptime(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"uptime_s": int(float(self.read("/proc/uptime").split()[0]))}
        with contextlib.suppress(OSError):  # boot_id is absent on some kernels: reboot detection just stays off
            out["boot_id"] = self.read("/proc/sys/kernel/random/boot_id").strip()
        return out

    def read_only_filesystems(self) -> Dict[str, bool]:
        """Mount point -> whether the *filesystem* is read-only (its superblock option in /proc/self/mountinfo), as
        when ext4 remounts itself read-only after errors. The per-mount flag (and statvfs) is not used: the agent's
        own sandbox (ProtectSystem=strict) mounts everything read-only for the agent alone."""
        out: Dict[str, bool] = {}
        for line in self.read("/proc/self/mountinfo").splitlines():
            left, sep, right = line.partition(" - ")
            fields, rest = left.split(), right.split()
            if sep and len(fields) >= 5 and len(rest) >= 3:
                out[fields[4].replace("\\040", " ")] = "ro" in rest[2].split(",")  # the last (top) mount wins
        return out

    def disks(self) -> Dict[str, Any]:
        disks = {}
        try:
            read_only = self.read_only_filesystems()
        except OSError:
            read_only = {}  # no claim either way
        for mount in self.cfg.mounts:
            st = self.statvfs(mount)
            total, avail = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
            used = total - st.f_bfree * st.f_frsize
            disks[mount] = {
                "total_bytes": total,
                "free_bytes": avail,
                "used_pct": round(100.0 * used / (used + avail), 1) if used + avail else None,
                "inodes_total": st.f_files,
                "inodes_used_pct": round(100.0 * (st.f_files - st.f_ffree) / st.f_files, 1) if st.f_files else None,
                # A filesystem the kernel remounted read-only after errors (a failing SD card, typically).
                "read_only": read_only.get(mount),
            }
        return {"disks": disks}

    def temperature(self) -> Dict[str, Any]:
        base = self.path("/sys/class/thermal")
        temps = []
        if os.path.isdir(base):
            for zone in sorted(os.listdir(base)):
                if zone.startswith("thermal_zone"):
                    try:
                        temps.append(int(self.read(f"/sys/class/thermal/{zone}/temp").strip()) / 1000.0)
                    except (OSError, ValueError):
                        continue
        return {"temp_c": round(max(temps), 1)} if temps else {}

    def throttling(self) -> Dict[str, Any]:
        """Raspberry Pi power state. Prefers the kernel's `rpi_volt` hwmon device (under-voltage now), which is what
        current kernels ask for: reading the deprecated firmware file there logs a kernel warning (and taints the
        kernel) once per boot, so it is read only where no hwmon device exists. Absent elsewhere: not an error."""
        hwmon = self.path("/sys/class/hwmon")
        if os.path.isdir(hwmon):
            for dev in sorted(os.listdir(hwmon)):
                with contextlib.suppress(OSError, ValueError):
                    if self.read(f"/sys/class/hwmon/{dev}/name").strip() == "rpi_volt":
                        alarm = int(self.read(f"/sys/class/hwmon/{dev}/in0_lcrit_alarm").strip())
                        return {"throttling": {"source": "hwmon", "under_voltage_now": bool(alarm)}}
        try:
            raw = self.read("/sys/devices/platform/soc/soc:firmware/get_throttled").strip()
        except OSError:
            return {}
        flags = int(raw, 16)
        return {
            "throttling": {
                "flags": flags,
                "under_voltage_now": bool(flags & 0x1),
                "throttled_now": bool(flags & 0x4),
                "under_voltage_since_boot": bool(flags & 0x10000),
                "throttled_since_boot": bool(flags & 0x40000),
            }
        }

    def network(self) -> Dict[str, Any]:
        base = self.path("/sys/class/net")
        interfaces = {}
        for name in sorted(os.listdir(base)):
            if name == "lo":
                continue
            try:
                state = self.read(f"/sys/class/net/{name}/operstate").strip()
            except OSError:
                state = "unknown"
            interfaces[name] = state
        return {"interfaces": interfaces}

    def platform(self) -> Dict[str, Any]:
        """Operating system, kernel, architecture, CPU model and board (static: read once)."""
        if self._platform is None:
            info: Dict[str, str] = {}
            with contextlib.suppress(OSError):
                for line in self.read("/etc/os-release").splitlines():
                    key, _, value = line.partition("=")
                    if key == "PRETTY_NAME" and value.strip():
                        info["os"] = value.strip().strip('"')[:80]
            with contextlib.suppress(OSError):
                info["kernel"] = self.read("/proc/sys/kernel/osrelease").strip()[:80]
            with contextlib.suppress(OSError):
                for line in self.read("/proc/cpuinfo").splitlines():
                    key, _, value = line.partition(":")
                    key, value = key.strip(), value.strip()
                    if key == "model name" and value and "cpu_model" not in info:
                        info["cpu_model"] = value[:80]
                    elif key == "Model" and value:  # Raspberry Pi: the board name
                        info["board"] = value[:80]
            if self.root == "/":
                info["arch"] = os.uname().machine
            self._platform = info
        return {"platform": dict(self._platform)} if self._platform else {}

    def _physical(self, kind: str, name: str) -> bool:
        """A real device (it has a `device` link): no loopback, bridges, veth, loop, dm or md devices."""
        return os.path.exists(self.path(f"/sys/{kind}/{name}/device"))

    def _io_counters(self) -> Tuple[Dict[str, Tuple[int, int]], Dict[str, Tuple[int, int, int, int]]]:
        """Counters since boot of physical devices: network (bytes received, sent) and disk (reads, bytes read,
        writes, bytes written)."""
        net: Dict[str, Tuple[int, int]] = {}
        for line in self.read("/proc/net/dev").splitlines()[2:]:
            name, _, rest = line.partition(":")
            name, fields = name.strip(), rest.split()
            if len(fields) >= 9 and self._physical("class/net", name):
                net[name] = (int(fields[0]), int(fields[8]))  # bytes received, bytes sent
        disk: Dict[str, Tuple[int, int, int, int]] = {}
        with contextlib.suppress(OSError):
            for line in self.read("/proc/diskstats").splitlines():
                f = line.split()
                if len(f) >= 10 and self._physical("block", f[2]):
                    # reads completed, bytes read, writes completed, bytes written (sectors are 512 bytes)
                    disk[f[2]] = (int(f[3]), int(f[5]) * 512, int(f[7]), int(f[9]) * 512)
        return net, disk

    def throughput(self) -> Dict[str, Any]:
        """Network and disk throughput of physical devices, from counters since the previous sample."""
        now = self.monotonic()
        net, disk = self._io_counters()
        prev, self._prev_io = self._prev_io, (now, net, disk)
        if prev is None or now - prev[0] <= 0:
            return {}  # rates need two readings
        span = now - prev[0]

        def rate(new: int, old: int) -> float:
            return round(max(0, new - old) / span, 1)  # a counter reset reads as 0, never negative

        out: Dict[str, Any] = {}
        ifaces = {
            n: {"rx_bps": rate(v[0], prev[1][n][0]), "tx_bps": rate(v[1], prev[1][n][1])}
            for n, v in net.items()
            if n in prev[1]
        }
        if ifaces:
            out["net"] = {
                "rx_bps": round(sum(i["rx_bps"] for i in ifaces.values()), 1),
                "tx_bps": round(sum(i["tx_bps"] for i in ifaces.values()), 1),
                "interfaces": ifaces,
            }
        devices = {
            n: {
                "read_iops": rate(v[0], prev[2][n][0]),
                "read_bps": rate(v[1], prev[2][n][1]),
                "write_iops": rate(v[2], prev[2][n][2]),
                "write_bps": rate(v[3], prev[2][n][3]),
            }
            for n, v in disk.items()
            if n in prev[2]
        }
        if devices:
            keys = ("read_bps", "write_bps", "read_iops", "write_iops")
            totals = {k: round(sum(d[k] for d in devices.values()), 1) for k in keys}
            out["disk_io"] = {**totals, "devices": devices}
        return out

    def top_processes(self) -> Dict[str, Any]:
        """Memory (resident) by process name, the 8 largest, and how many processes run."""
        page = os.sysconf("SC_PAGE_SIZE") if self.root == "/" else 4096
        groups: Dict[str, List[int]] = {}
        count = 0
        for pid in os.listdir(self.path("/proc")):
            if not pid.isdigit():
                continue
            try:
                resident = int(self.read(f"/proc/{pid}/statm").split()[1])
                comm = self.read(f"/proc/{pid}/comm").strip()[:40] or "?"
            except (OSError, ValueError, IndexError):
                continue  # the process ended while we looked
            count += 1
            if resident > 0:  # kernel threads have no resident memory of their own
                g = groups.setdefault(comm, [0, 0])
                g[0] += 1
                g[1] += resident * page
        top = sorted(groups.items(), key=lambda kv: -kv[1][1])[:8]
        return {
            "process_count": count,
            "top_processes": [{"name": n, "count": c, "rss_bytes": r} for n, (c, r) in top],
        }

    def processes(self) -> Dict[str, Any]:
        if not self.cfg.processes:
            return {}
        counts = {name: 0 for name in self.cfg.processes}
        proc = self.path("/proc")
        for pid in os.listdir(proc):
            if not pid.isdigit():
                continue
            try:
                comm = self.read(f"/proc/{pid}/comm").strip()
            except OSError:
                continue  # the process ended while we looked
            if comm in counts:
                counts[comm] += 1
        return {"processes": counts}

    def time_sync(self) -> Dict[str, Any]:
        """Is the system clock synchronised (NTP)? The kernel's own flag, as `timedatectl` reports it; else
        systemd-timesyncd's marker file. Absent when neither can say."""
        if self.clock_state is not None:
            with contextlib.suppress(OSError):
                return {"time_synced": self.clock_state() != TIME_ERROR, "time_sync_source": "kernel"}
        if os.path.exists(self.path("/run/systemd/timesync/synchronized")):
            return {"time_synced": True, "time_sync_source": "timesyncd"}
        return {}

    def kernel(self) -> Dict[str, Any]:
        """Out-of-memory kills (counted per hour by this agent), filesystem error counters, and a kernel oops or
        warning since boot. Each part is optional: older kernels or other filesystems simply leave it out."""
        out: Dict[str, Any] = {}
        with contextlib.suppress(OSError):
            for line in self.read("/proc/vmstat").splitlines():
                key, _, value = line.partition(" ")
                if key == "oom_kill":
                    out.update(self._oom(int(value)))
        with contextlib.suppress(OSError, ValueError):
            tainted = int(self.read("/proc/sys/kernel/tainted").strip())
            out["kernel_tainted"] = {
                "value": tainted,
                "oops": bool(tainted & TAINT_OOPS),
                "warning": bool(tainted & TAINT_WARN),
            }
        errors: Dict[str, int] = {}
        with contextlib.suppress(OSError):
            for dev in sorted(os.listdir(self.path("/sys/fs/ext4"))):
                with contextlib.suppress(OSError, ValueError):
                    errors[dev] = int(self.read(f"/sys/fs/ext4/{dev}/errors_count").strip())
        if errors:
            out["fs_errors"] = errors
        return out

    def _oom(self, since_boot: int) -> Dict[str, Any]:
        now = self.monotonic()
        if self._oom_last is not None and since_boot > self._oom_last:
            self._oom_events.append((now, since_boot - self._oom_last))
        self._oom_last = since_boot
        while self._oom_events and now - self._oom_events[0][0] > 3600:
            self._oom_events.popleft()
        return {"oom_kills_since_boot": since_boot, "oom_kills_1h": sum(n for _, n in self._oom_events)}

    def devices(self) -> Dict[str, Any]:
        """Serial devices (ttyACM*, ttyUSB*) from sysfs, with their USB identity, and which required ones match; and
        (0.5) every attached USB device other than hubs, with the serial ports it provides. sysfs only, never /dev:
        the agent's service sandbox (PrivateDevices) hides /dev, and no device is ever opened."""
        out: Dict[str, Any] = {}
        tty_dirs: Dict[str, List[str]] = {}  # USB device folder -> its serial ports
        base = self.path("/sys/class/tty")
        if os.path.isdir(base):  # otherwise no claim either way
            found: List[Dict[str, str]] = []
            for name in sorted(os.listdir(base)):
                if re.fullmatch(r"tty(ACM|USB)\d+", name):
                    usb_dir = self._usb_device_dir(os.path.join(base, name, "device"))
                    found.append({"tty": name, **(self._usb_info(usb_dir) if usb_dir else {})})
                    if usb_dir:
                        tty_dirs.setdefault(usb_dir, []).append(name)
            out["serial_devices"] = found[:20]  # an empty list means: none attached
            if self.cfg.devices:
                out["devices_required"] = {
                    s: [d["tty"] for d in found if _device_matches(s, d)] for s in self.cfg.devices
                }
        usb = self._usb_devices(tty_dirs)
        if usb is not None:
            out["usb_devices"] = usb
        return out

    def _usb_devices(self, tty_dirs: Dict[str, List[str]]) -> Optional[List[Dict[str, Any]]]:
        """Attached USB devices from /sys/bus/usb/devices: not interfaces ("1-1:1.0"), root hubs ("usb1") or hubs."""
        base = self.path("/sys/bus/usb/devices")
        if not os.path.isdir(base):
            return None
        found: List[Dict[str, Any]] = []
        for name in sorted(os.listdir(base)):
            if ":" in name or name.startswith("usb"):
                continue
            here = os.path.realpath(os.path.join(base, name))
            if not os.path.exists(os.path.join(here, "idVendor")) or _read_attr(here, "bDeviceClass") == "09":
                continue
            item: Dict[str, Any] = {"port": name[:32], **self._usb_info(here)}
            speed = _read_attr(here, "speed")
            if re.fullmatch(r"\d{1,6}(\.\d{1,3})?", speed):
                item["speed_mbps"] = float(speed)
            if here in tty_dirs:
                item["ttys"] = tty_dirs[here][:8]
            found.append(item)
        return found[:32]

    @staticmethod
    def _usb_device_dir(device_link: str) -> Optional[str]:
        here = os.path.realpath(device_link)
        for _ in range(4):  # interface, then the USB device (one more level for usb-serial ports)
            if os.path.exists(os.path.join(here, "idVendor")):
                return here
            here = os.path.dirname(here)
        return None

    @staticmethod
    def _usb_info(here: str) -> Dict[str, str]:
        info = {}
        for key, attr in (
            ("vendor_id", "idVendor"),
            ("product_id", "idProduct"),
            ("product", "product"),
            ("manufacturer", "manufacturer"),
            ("serial", "serial"),
        ):
            value = _read_attr(here, attr)
            if value or os.path.exists(os.path.join(here, attr)):
                info[key] = value
        return info

    def units(self) -> Dict[str, Any]:
        """Whether each required systemd service is running: its control group holds processes (no systemctl, no
        D-Bus). "unknown" when this host has no systemd control groups to look at."""
        if not self.cfg.units:
            return {}
        return {"units": {unit: self._unit_state(unit) for unit in self.cfg.units}}

    def _unit_state(self, unit: str) -> str:
        """ "running" when the service's control group holds processes, "stopped" when it holds none, "unknown"
        when this host has no systemd control groups to look at."""
        bases = [
            b
            for b in ("/sys/fs/cgroup/system.slice", "/sys/fs/cgroup/systemd/system.slice")
            if os.path.isdir(self.path(b))
        ]
        name = unit if "." in unit else unit + ".service"
        state = "unknown" if not bases else "stopped"
        for b in bases:
            with contextlib.suppress(OSError):
                if self.read(f"{b}/{name}/cgroup.procs").strip():
                    state = "running"
        return state

    def containers(self) -> Dict[str, Any]:
        """Docker containers: state and health, plus which are required (only with "docker": true).

        The socket is asked only while the Docker service is running: systemd starts Docker when its socket is used
        (socket activation), so asking a stopped Docker would start it, a change on the host (agent 0.5.1)."""
        if not self.cfg.docker:
            return {}
        if self._unit_state("docker") == "stopped":
            return {"containers": {}, "containers_required": self.cfg.containers, "docker_stopped": True}
        items = docker_get(self.cfg.docker_socket, "/containers/json?all=1", self.cfg.timeout_s)
        found: Dict[str, Dict[str, str]] = {}
        for c in items[:MAX_CONTAINERS] if isinstance(items, list) else []:
            names = c.get("Names") or ["?"]
            status = str(c.get("Status", ""))
            health = (
                "unhealthy"
                if "(unhealthy)" in status
                else "healthy"
                if "(healthy)" in status
                else "starting"
                if "health: starting" in status
                else "none"
            )
            found[str(names[0]).lstrip("/")[:128]] = {
                "state": str(c.get("State", "unknown")),
                "health": health,
                "image": str(c.get("Image", ""))[:80],
                "status": status[:80],
            }
        return {"containers": found, "containers_required": self.cfg.containers}


# --- macOS ----------------------------------------------------------------------------------------------------------

# The only commands the agent ever runs, on macOS, for what the system offers no call for: fixed absolute paths and
# arguments, all read-only. Everything else is asked of the kernel directly (sysctl and Mach CPU ticks through
# ctypes, filesystems through statvfs()).
MAC_TOOLS: Dict[str, List[str]] = {
    "netstat": ["/usr/sbin/netstat", "-ibn"],  # interface byte counters and addresses
    "disks": ["/usr/sbin/ioreg", "-a", "-r", "-c", "IOBlockStorageDriver", "-d", "2", "-l"],  # disk I/O counters
    "usb": ["/usr/sbin/ioreg", "-a", "-r", "-c", "IOUSBHostDevice", "-l"],  # USB devices and their serial ports
    "ps": ["/bin/ps", "-axo", "rss=,comm="],  # every process: resident memory (KiB) and its command
    "launchctl": ["/bin/launchctl", "print"],  # followed by one service target, e.g. system/com.docker.vmnetd
}
MAC_SERIAL_RE = re.compile(r"/dev/(cu\.[A-Za-z0-9_.-]{1,80})")
MAC_IPV4_NET_RE = re.compile(r"\d+(\.\d+){0,3}(/\d+)?")


class MacSystem:
    """What the macOS collector asks the system (a test replaces it with canned answers)."""

    def __init__(self, timeout_s: int = 10) -> None:
        import ctypes
        import ctypes.util

        self._ct: Any = ctypes
        self._libc: Any = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        self._libc.mach_host_self.restype = ctypes.c_uint32
        self.timeout_s = timeout_s

    def sysctl(self, name: str, size: int = 256) -> Optional[bytes]:
        buf = self._ct.create_string_buffer(size)
        length = self._ct.c_size_t(size)
        if self._libc.sysctlbyname(name.encode("ascii"), buf, self._ct.byref(length), None, self._ct.c_size_t(0)):
            return None
        return bytes(buf.raw[: length.value])

    def cpu_ticks(self) -> List[int]:
        """User, system, idle and nice ticks of all CPUs since boot (Mach HOST_CPU_LOAD_INFO, 32-bit counters)."""
        info = (self._ct.c_uint32 * 4)()
        count = self._ct.c_uint32(4)
        if self._libc.host_statistics(self._libc.mach_host_self(), 3, info, self._ct.byref(count)) != 0:
            raise OSError("host_statistics(HOST_CPU_LOAD_INFO) failed")
        return [int(v) for v in info]

    def tool(self, name: str, *args: str) -> Tuple[int, bytes]:
        """Run one of MAC_TOOLS; its exit status and output."""
        import subprocess

        try:
            done = subprocess.run(  # noqa: S603 (fixed absolute paths and arguments: MAC_TOOLS)
                [*MAC_TOOLS[name], *args], capture_output=True, timeout=self.timeout_s, check=False
            )
        except subprocess.TimeoutExpired:
            raise OSError(f"{MAC_TOOLS[name][0]} did not answer within {self.timeout_s} s") from None
        return done.returncode, done.stdout


class MacCollector(Collector):
    """The same sample on macOS. Differences: memory use is macOS's memory pressure (100 - kern.memorystatus_level);
    swap grows as needed, so only the bytes used are sent (marked swap_dynamic, no percentage to judge); "/" is the
    sealed system volume, read-only by design (its usage is the APFS container's, like the data volume's), so it gets
    no read-only claim; there is no temperature, clock flag or kernel counter an unprivileged process can read."""

    def __init__(
        self,
        cfg: Config,
        system: Optional[Any] = None,
        statvfs: Optional[StatVfs] = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        uid: Optional[int] = None,
        loadavg: Optional[Callable[[], Tuple[float, float, float]]] = None,
    ) -> None:
        super().__init__(cfg, root="/", statvfs=statvfs, monotonic=monotonic)
        self.clock_state = None
        self.sys: Any = system if system is not None else MacSystem(cfg.timeout_s)
        self.wall = wall
        self.uid = os.getuid() if uid is None else uid
        self.loadavg = loadavg or os.getloadavg
        self._prev_ticks: Optional[List[int]] = None
        self._cache: Dict[str, Any] = {}

    def sample(self, now: Optional[dt.datetime] = None) -> Dict[str, Any]:
        self._cache.clear()  # tool output is shared by the collectors of one sample, never across samples
        return super().sample(now)

    def _cached(self, key: str, fn: Callable[[], Any]) -> Any:
        """One run of a tool per sample, even when two collectors need its output."""
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    def _int(self, name: str) -> Optional[int]:
        raw = self.sys.sysctl(name, 8)
        return int.from_bytes(raw, "little") if raw else None

    def _str(self, name: str) -> Optional[str]:
        raw = self.sys.sysctl(name)
        return raw.split(b"\0", 1)[0].decode("utf-8", "replace") if raw else None

    def cpu(self) -> Dict[str, Any]:
        ticks = self.sys.cpu_ticks()
        out: Dict[str, Any] = {"cpu_count": self._int("hw.logicalcpu") or os.cpu_count()}
        if self._prev_ticks is not None:
            d = [(new - old) % 2**32 for new, old in zip(ticks, self._prev_ticks)]  # the counters wrap at 32 bits
            total = sum(d)
            if total > 0:
                out["cpu_used_pct"] = round(100.0 * (total - d[2]) / total, 1)
        self._prev_ticks = ticks
        return out

    def load(self) -> Dict[str, Any]:
        one, five, fifteen = self.loadavg()
        return {"load_1m": round(one, 2), "load_5m": round(five, 2), "load_15m": round(fifteen, 2)}

    def memory(self) -> Dict[str, Any]:
        total = self._int("hw.memsize") or 0
        out: Dict[str, Any] = {"mem_total_bytes": total}
        level = self._int("kern.memorystatus_level")  # memory available, in %, as macOS's memory pressure sees it
        if total and level is not None and 0 <= level <= 100:
            out["mem_available_bytes"] = total * level // 100
            out["mem_used_pct"] = float(100 - level)
        swap = self.sys.sysctl("vm.swapusage", 32)  # struct xsw_usage: total, available, used (64-bit), ...
        if swap and len(swap) >= 24:
            out["swap_used_bytes"] = int.from_bytes(swap[16:24], "little")
            out["swap_dynamic"] = True
        return out

    def uptime(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        raw = self.sys.sysctl("kern.boottime", 16)  # struct timeval: seconds, microseconds
        if raw and len(raw) >= 8:
            out["uptime_s"] = max(0, int(self.wall()) - int.from_bytes(raw[:8], "little"))
        session = self._str("kern.bootsessionuuid")  # a new one at every boot: reboot detection
        if session:
            out["boot_id"] = session[:64]
        return out

    def read_only_filesystems(self) -> Dict[str, bool]:
        return {m: bool(self.statvfs(m).f_flag & os.ST_RDONLY) for m in self.cfg.mounts if m != "/"}

    def temperature(self) -> Dict[str, Any]:
        return {}  # not readable without root on macOS

    def throttling(self) -> Dict[str, Any]:
        return {}

    def time_sync(self) -> Dict[str, Any]:
        return {}  # no unprivileged flag; Sentinel still measures the clock's offset from its own

    def kernel(self) -> Dict[str, Any]:
        return {}

    def _netstat(self) -> Tuple[Dict[str, Tuple[int, int]], List[str]]:
        """Byte counters of the en* interfaces (Ethernet, Wi-Fi), and which of them have an IPv4 address."""

        def read() -> Tuple[Dict[str, Tuple[int, int]], List[str]]:
            code, raw = self.sys.tool("netstat")
            if code != 0:
                raise OSError(f"netstat exited with {code}")
            counters: Dict[str, Tuple[int, int]] = {}
            addressed = set()
            for line in raw.decode("utf-8", "replace").splitlines()[1:]:
                f = line.split()
                if len(f) < 9 or not re.fullmatch(r"en\d+", f[0]):
                    continue
                if f[2].startswith("<Link#"):
                    with contextlib.suppress(
                        ValueError
                    ):  # the last 7 columns: Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll
                        counters[f[0]] = (int(f[-5]), int(f[-2]))
                elif MAC_IPV4_NET_RE.fullmatch(f[2]):
                    addressed.add(f[0])
            return counters, sorted(addressed)

        result: Tuple[Dict[str, Tuple[int, int]], List[str]] = self._cached("netstat", read)
        return result

    def network(self) -> Dict[str, Any]:
        return {"interfaces": {name: "up" for name in self._netstat()[1]}}

    def _io_counters(self) -> Tuple[Dict[str, Tuple[int, int]], Dict[str, Tuple[int, int, int, int]]]:
        net = self._netstat()[0]
        disk: Dict[str, Tuple[int, int, int, int]] = {}
        code, raw = self.sys.tool("disks")
        if code == 0 and raw.strip():
            for drv in plistlib.loads(raw):
                stats = drv.get("Statistics") if isinstance(drv, dict) else None
                children = drv.get("IORegistryEntryChildren") or [] if isinstance(drv, dict) else []
                bsd = next((c.get("BSD Name") for c in children if isinstance(c, dict) and c.get("BSD Name")), None)
                if isinstance(stats, dict) and isinstance(bsd, str):
                    disk[bsd] = (
                        int(stats.get("Operations (Read)", 0)),
                        int(stats.get("Bytes (Read)", 0)),
                        int(stats.get("Operations (Write)", 0)),
                        int(stats.get("Bytes (Write)", 0)),
                    )
        return net, disk

    def _processes(self) -> List[Tuple[str, int]]:
        """(name, resident bytes) of every process (ps sees them all, as /proc does on Linux)."""

        def read() -> List[Tuple[str, int]]:
            code, raw = self.sys.tool("ps")
            if code != 0:
                raise OSError(f"ps exited with {code}")
            rows = []
            for line in raw.decode("utf-8", "replace").splitlines():
                rss, _, command = line.strip().partition(" ")
                command = command.strip()
                if rss.isdigit() and command:
                    rows.append((os.path.basename(command)[:40] or "?", int(rss) * 1024))
            return rows

        result: List[Tuple[str, int]] = self._cached("ps", read)
        return result

    def top_processes(self) -> Dict[str, Any]:
        rows = self._processes()
        groups: Dict[str, List[int]] = {}
        for name, rss in rows:
            g = groups.setdefault(name, [0, 0])
            g[0] += 1
            g[1] += rss
        top = sorted(groups.items(), key=lambda kv: -kv[1][1])[:8]
        return {
            "process_count": len(rows),
            "top_processes": [{"name": n, "count": c, "rss_bytes": r} for n, (c, r) in top],
        }

    def processes(self) -> Dict[str, Any]:
        if not self.cfg.processes:
            return {}
        counts = {name: 0 for name in self.cfg.processes}
        for name, _ in self._processes():
            if name in counts:
                counts[name] += 1
        return {"processes": counts}

    def platform(self) -> Dict[str, Any]:
        if self._platform is None:
            info: Dict[str, str] = {}
            for key, name, prefix in (
                ("os", "kern.osproductversion", "macOS "),
                ("kernel", "kern.osrelease", "Darwin "),
                ("cpu_model", "machdep.cpu.brand_string", ""),
                ("board", "hw.model", ""),
            ):
                value = self._str(name)
                if value:
                    info[key] = (prefix + value)[:80]
            info["arch"] = os.uname().machine
            self._platform = info
        return {"platform": dict(self._platform)}

    def devices(self) -> Dict[str, Any]:
        """USB serial ports (/dev/cu.*) with the identity of the USB device each belongs to (ioreg)."""
        code, raw = self.sys.tool("usb")
        if code != 0:
            raise OSError(f"ioreg exited with {code}")
        found: Dict[str, Dict[str, str]] = {}

        def walk(node: Dict[str, Any], usb: Optional[Dict[str, Any]]) -> None:
            if "idVendor" in node and ("USB Product Name" in node or "USB Serial Number" in node):
                usb = node  # a USB device (its interfaces carry idVendor too, but no names)
            callout = node.get("IOCalloutDevice")
            match = MAC_SERIAL_RE.fullmatch(callout) if isinstance(callout, str) else None
            if match and usb is not None:
                found[match.group(1)] = {"tty": match.group(1), **_mac_usb_identity(usb)}
            for child in node.get("IORegistryEntryChildren") or []:
                if isinstance(child, dict):
                    walk(child, usb)

        for top in plistlib.loads(raw) if raw.strip() else []:
            if isinstance(top, dict):
                walk(top, None)
        devices = [found[k] for k in sorted(found)]  # a device under a hub is listed twice by ioreg: once here
        out: Dict[str, Any] = {"serial_devices": devices[:20]}
        if self.cfg.devices:
            out["devices_required"] = {
                s: [d["tty"] for d in devices if _device_matches(s, d)] for s in self.cfg.devices
            }
        return out

    def units(self) -> Dict[str, Any]:
        """Whether each required launchd service runs: `launchctl print system/<label>` (daemons), else
        gui/<uid>/<label> (agents of the user the agent runs as). Not found anywhere: stopped."""
        if not self.cfg.units:
            return {}
        states: Dict[str, str] = {}
        for label in self.cfg.units:
            state = "stopped"
            for target in (f"system/{label}", f"gui/{self.uid}/{label}"):
                try:
                    code, raw = self.sys.tool("launchctl", target)
                except OSError:
                    state = "unknown"
                    continue
                if code == 0:
                    found = re.search(r"^\s*state = (.+)$", raw.decode("utf-8", "replace"), re.M)
                    value = found.group(1).strip() if found else "unknown"
                    state = "running" if value == "running" else "stopped" if value == "not running" else value[:40]
                    break
            states[label] = state
        return {"units": states}


def _mac_usb_identity(usb: Dict[str, Any]) -> Dict[str, str]:
    info: Dict[str, str] = {}
    for key, attr in (("vendor_id", "idVendor"), ("product_id", "idProduct")):
        if isinstance(usb.get(attr), int):
            info[key] = f"{usb[attr]:04x}"
    for key, attr in (
        ("product", "USB Product Name"),
        ("manufacturer", "USB Vendor Name"),
        ("serial", "USB Serial Number"),
    ):
        if isinstance(usb.get(attr), str):
            info[key] = usb[attr][:64]
    return info


def make_collector(cfg: Config, root: str = "/") -> Collector:
    """The collector for this system: macOS, or Linux (also for a fixture tree)."""
    if sys.platform == "darwin" and root == "/":
        return MacCollector(cfg)
    return Collector(cfg, root=root)


def _device_matches(spec: str, device: Dict[str, str]) -> bool:
    if spec.startswith("serial:"):
        return device.get("serial") == spec[7:]
    if ":" in spec:
        return f"{device.get('vendor_id', '')}:{device.get('product_id', '')}".lower() == spec.lower()
    return device["tty"] == spec


def kernel_clock_state() -> int:
    """adjtimex() with modes = 0 only reads; returns the clock state (TIME_ERROR when not synchronised)."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    buf = ctypes.create_string_buffer(512)  # struct timex is ~208 bytes on 64-bit Linux; zeroed modes = read only
    state = libc.adjtimex(buf)
    if state < 0:
        raise OSError(ctypes.get_errno(), "adjtimex failed")
    return int(state)


def _read_attr(folder: str, name: str) -> str:
    """One sysfs attribute, stripped and cut to 64 characters; "" when it is absent or unreadable."""
    with contextlib.suppress(OSError, UnicodeDecodeError), open(os.path.join(folder, name), encoding="utf-8") as f:
        return f.read().strip()[:64]
    return ""


def docker_get(socket_path: str, path: str, timeout_s: int) -> Any:
    """One read-only GET to the Docker Engine API over its Unix socket (HTTP/1.0, so the reply ends at close)."""
    with contextlib.closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as s:
        s.settimeout(timeout_s)
        s.connect(socket_path)
        s.sendall(f"GET {path} HTTP/1.0\r\nHost: docker\r\nAccept: application/json\r\n\r\n".encode("ascii"))
        chunks, size = [], 0
        while size <= DOCKER_REPLY_MAX:
            chunk = s.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    status = head.split(b" ", 2)[1] if head.count(b" ") >= 1 else b"0"
    if status != b"200":
        raise OSError(f"Docker answered HTTP {status.decode('ascii', 'replace')}")
    return json.loads(body)


# --- Sending --------------------------------------------------------------------------------------------------------


Post = Callable[[str, bytes, Dict[str, str], int], Tuple[int, bytes]]


def urllib_post(url: str, body: bytes, headers: Dict[str, str], timeout: int) -> Tuple[int, bytes]:
    if not url.startswith(("http://", "https://")):
        raise AgentError("refusing non-HTTP URL")
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)  # noqa: S310 (checked above)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (checked above)
            return int(response.status), response.read()
    except urllib.error.HTTPError as e:
        return int(e.code), e.read()
    except (urllib.error.URLError, OSError) as e:
        return 0, str(getattr(e, "reason", e)).encode()


class Agent:
    def __init__(
        self,
        cfg: Config,
        token: str,
        collector: Collector,
        post: Post = urllib_post,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg, self.token, self.collector, self.post, self.clock = cfg, token, collector, post, clock
        self.queue: Deque[Dict[str, Any]] = collections.deque()
        self.dropped = 0
        self.seq = 0
        self.failures = 0
        self.next_send = 0.0
        self.hostname = socket.gethostname()

    def collect(self) -> None:
        if len(self.queue) >= self.cfg.queue_max:
            self.queue.popleft()  # bounded: the oldest sample goes first
            self.dropped += 1
        self.queue.append(self.collector.sample())

    def backoff_s(self) -> float:
        base = min(BACKOFF_MAX_S, self.cfg.interval_s * (2 ** min(self.failures, 10)))
        return float(base * random.uniform(0.5, 1.0))  # noqa: S311 (jitter, not security)

    def flush(self) -> Optional[int]:
        """Send queued samples (in batches). Returns the last HTTP status, or None if nothing was due."""
        if not self.queue or self.clock() < self.next_send:
            return None
        status = None
        while self.queue:
            batch = list(self.queue)[:MAX_BATCH]
            self.seq += 1
            report = {
                "protocol": PROTOCOL,
                "agent_version": AGENT_VERSION,
                "hostname": self.hostname,
                "seq": self.seq,
                "sent_at": _now_iso(),
                "dropped": self.dropped,
                "samples": batch,
            }
            body = json.dumps(report, separators=(",", ":")).encode()
            headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
            status, reply = self.post(self.cfg.core_url + "/api/v1/agent/report", body, headers, self.cfg.timeout_s)
            if 200 <= status < 300:
                for _ in batch:
                    self.queue.popleft()
                self.dropped, self.failures, self.next_send = 0, 0, 0.0
                continue
            self.failures += 1
            wait = self.backoff_s()
            self.next_send = self.clock() + wait
            reason = reply[:120].decode("utf-8", "replace")
            hint = " (token rejected: check or rotate it)" if status in (401, 403) else ""
            log.warning(
                "report not accepted: HTTP %s %s%s; %d queued; retry in %.0f s",
                status,
                reason,
                hint,
                len(self.queue),
                wait,
            )
            break
        return status


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def run_forever(agent: Agent) -> None:
    stop = {"now": False}

    def _stop(signum: int, frame: Any) -> None:
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("sentinel-agent %s reporting to %s every %d s", AGENT_VERSION, agent.cfg.core_url, agent.cfg.interval_s)
    next_collect = 0.0
    while not stop["now"]:
        now = agent.clock()
        if now >= next_collect:
            agent.collect()
            next_collect = now + agent.cfg.interval_s
        agent.flush()
        time.sleep(1)
    log.info("stopping; %d samples were still queued", len(agent.queue))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true", help="print one sample as JSON and exit (no network)")
    ap.add_argument("--root", default="/", help="read /proc and /sys under this directory (Linux fixtures)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
        collector = make_collector(cfg, root=args.root)
        if args.once:
            collector.sample()  # the first CPU sample has no delta yet
            time.sleep(1)
            print(json.dumps(collector.sample(), indent=2))
            return 0
        run_forever(Agent(cfg, read_token(cfg.token_file), collector))
        return 0
    except AgentError as e:
        log.error("%s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
