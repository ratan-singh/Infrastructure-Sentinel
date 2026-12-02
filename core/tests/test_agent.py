"""The Node Agent (agent/sentinel_agent.py): collectors on fixture snapshots, queueing, and the protocol
end to end against the real core API (in process; no network)."""

from __future__ import annotations

import ast
import datetime as dt
import importlib.util
import json
import os
import plistlib
import re
import shutil
import sys
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.domain.states import HealthState
from infra_sentinel.monitor import evaluate_hosts, host_policy

AGENT_PATH = Path(__file__).resolve().parents[2] / "agent" / "sentinel_agent.py"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "agent" / "pi"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sentinel_agent", AGENT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


agent = _load()


def fake_statvfs(path: str) -> Any:
    # 100 GiB filesystem, 4 KiB blocks: 70 % used, 25 % of inodes used.
    blocks = 100 * 1024**3 // 4096
    return SimpleNamespace(
        f_frsize=4096,
        f_blocks=blocks,
        f_bfree=int(blocks * 0.30),
        f_bavail=int(blocks * 0.30),
        f_files=1_000_000,
        f_ffree=750_000,
    )


def config(**overrides: Any) -> Any:
    raw = {
        "core_url": "http://198.51.100.172:8710",
        "token_file": "/unused",
        "interval_s": 30,
        "mounts": ["/"],
        "processes": ["dockerd", "app-cli"],
    } | overrides
    return agent.Config(raw)


# --- Python 3.9 and dependencies ------------------------------------------------------------------------------------


def test_agent_is_python39_and_stdlib_only() -> None:
    source = AGENT_PATH.read_text()
    tree = ast.parse(source, feature_version=(3, 9))  # lab hosts may run Python 3.9
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}
    assert not imported & {"pty", "multiprocessing", "socketserver", "http"}
    # Commands: only on macOS, only in MacSystem.tool, only the fixed read-only tools of MAC_TOOLS (ADR-0020).
    mac = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "MacSystem")
    tool = next(n for n in mac.body if isinstance(n, ast.FunctionDef) and n.name == "tool")
    in_tool = set(map(id, ast.walk(tool)))
    subprocess_imports = [n for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom)
                          and "subprocess" in {a.name for a in n.names} | {getattr(n, "module", None)}]  # fmt: skip
    assert subprocess_imports and all(id(n) in in_tool for n in subprocess_imports)
    assert not re.search(r"\bos\.(system|popen|exec\w*|spawn\w*|fork\w*)\b", source)
    assert {argv[0] for argv in agent.MAC_TOOLS.values()} == {
        "/usr/sbin/netstat", "/usr/sbin/ioreg", "/bin/ps", "/bin/launchctl"}  # fmt: skip
    assert agent.MAC_TOOLS["launchctl"] == ["/bin/launchctl", "print"]  # read-only: print, never load or kickstart


# --- Collectors -----------------------------------------------------------------------------------------------------


def test_collectors_read_the_fixture_exactly(tmp_path: Path) -> None:
    root = tmp_path / "pi"
    shutil.copytree(FIXTURE, root)
    collector = agent.Collector(config(), root=str(root), statvfs=fake_statvfs)
    first = collector.sample(dt.datetime(2026, 11, 24, 10, 0, 0, tzinfo=dt.UTC))
    assert first["observed_at"] == "2026-11-24T10:00:00Z" and first["errors"] == []
    m = first["metrics"]
    assert "cpu_used_pct" not in m and m["cpu_count"] == 4  # no delta yet: no claim
    assert (m["load_1m"], m["load_5m"], m["load_15m"]) == (0.52, 0.61, 0.70)
    assert m["mem_total_bytes"] == 3884332 * 1024 and m["mem_available_bytes"] == 1553732 * 1024
    assert m["mem_used_pct"] == 60.0 and m["swap_used_pct"] == 20.0
    assert m["uptime_s"] == 93612 and m["boot_id"] == "6f1f0e3c-0b55-4d8b-9a35-2f7c1d6e9a01"
    assert m["temp_c"] == round(61850 / 1000, 1)
    assert m["throttling"] == {
        "flags": 0x50000,
        "under_voltage_now": False,
        "throttled_now": False,
        "under_voltage_since_boot": True,
        "throttled_since_boot": True,
    }
    assert m["interfaces"] == {"eth0": "up", "wlan0": "dormant"}
    assert m["processes"] == {"dockerd": 1, "app-cli": 0}
    assert m["disks"]["/"]["used_pct"] == 70.0 and m["disks"]["/"]["inodes_used_pct"] == 25.0

    # CPU is a delta between two readings of /proc/stat.
    (root / "proc" / "stat").write_text("cpu  1600 0 700 8600 600 0 0 0 0 0\ncpu0 1 0 0 0 0 0 0 0 0 0\n")
    second = collector.sample()
    assert second["metrics"]["cpu_used_pct"] == round(100 * (1500 - 700) / 1500, 1)


def test_platform_throughput_and_top_processes(tmp_path: Path) -> None:
    """Agent 0.3: what the host runs, physical network and disk throughput, and the largest memory users."""
    root = tmp_path / "pi"
    shutil.copytree(FIXTURE, root)
    now = [100.0]
    collector = agent.Collector(config(), root=str(root), statvfs=fake_statvfs, monotonic=lambda: now[0])
    m = collector.sample()["metrics"]
    assert m["platform"] == {
        "os": "Ubuntu 24.04.3 LTS",
        "kernel": "6.8.0-1040-raspi",
        "board": "Raspberry Pi 4 Model B Rev 1.4",
    }
    assert "net" not in m and "disk_io" not in m  # rates need two readings: no claim yet
    assert m["process_count"] == 4  # kthreadd counts as a process but owns no resident memory
    assert m["top_processes"] == [
        {"name": "dockerd", "count": 1, "rss_bytes": 30000 * 4096},
        {"name": "containerd", "count": 1, "rss_bytes": 12000 * 4096},
        {"name": "systemd", "count": 1, "rss_bytes": 3000 * 4096},
    ]

    # 10 s later: eth0 received 5 MB and sent 1 MB, wlan0 nothing; veth and lo are virtual and never counted.
    (root / "proc" / "net" / "dev").write_text(
        (root / "proc" / "net" / "dev")
        .read_text()
        .replace("1000000000  900000", "1005000000  905000")
        .replace("200000000  500000", "201000000  501000")
        .replace("7000000   5000", "9000000   6000")
    )
    # mmcblk0: 20 reads of 4000 sectors, 100 writes of 20000 sectors; the partition and loop0 are ignored.
    (root / "proc" / "diskstats").write_text(
        " 179       0 mmcblk0 50020 100 4004000 30000 80100 2000 6020000 90000 0 70000 120000\n"
        " 179       1 mmcblk0p1 900 0 90000 300 2 0 8 1 0 300 301\n"
        "   7       0 loop0 99 0 9900 1 0 0 0 0 0 1 1\n"
    )
    now[0] = 110.0
    m = collector.sample()["metrics"]
    assert m["net"] == {
        "rx_bps": 500000.0,
        "tx_bps": 100000.0,
        "interfaces": {"eth0": {"rx_bps": 500000.0, "tx_bps": 100000.0}, "wlan0": {"rx_bps": 0.0, "tx_bps": 0.0}},
    }
    assert m["disk_io"] == {
        "read_bps": 4000 * 512 / 10,
        "write_bps": 20000 * 512 / 10,
        "read_iops": 2.0,
        "write_iops": 10.0,
        "devices": {"mmcblk0": {"read_iops": 2.0, "read_bps": 204800.0, "write_iops": 10.0, "write_bps": 1024000.0}},
    }
    # A counter that went backwards (interface reset) reads as zero, never negative.
    (root / "proc" / "net" / "dev").write_text((root / "proc" / "net" / "dev").read_text().replace("1005000000", "10"))
    now[0] = 120.0
    assert collector.sample()["metrics"]["net"]["interfaces"]["eth0"]["rx_bps"] == 0.0


def test_one_failing_collector_does_not_stop_the_others(tmp_path: Path) -> None:
    root = tmp_path / "pi"
    shutil.copytree(FIXTURE, root)
    (root / "proc" / "meminfo").unlink()

    def broken_statvfs(path: str) -> Any:
        raise FileNotFoundError(2, "No such file or directory", path)

    sample = agent.Collector(config(mounts=["/data"]), root=str(root), statvfs=broken_statvfs).sample()
    failed = {e["collector"] for e in sample["errors"]}
    assert failed == {"memory", "disks"}
    assert sample["metrics"]["load_1m"] == 0.52 and "mem_used_pct" not in sample["metrics"]


def test_optional_sources_missing_are_not_errors(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    shutil.copytree(FIXTURE, root)
    shutil.rmtree(root / "sys" / "class" / "thermal")
    shutil.rmtree(root / "sys" / "devices")
    sample = agent.Collector(config(processes=[]), root=str(root), statvfs=fake_statvfs).sample()
    assert sample["errors"] == []
    assert "temp_c" not in sample["metrics"] and "throttling" not in sample["metrics"]
    assert "processes" not in sample["metrics"]


# --- Config and token -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"core_url": "ftp://x"}, "core_url"),
        ({"interval_s": 5}, "interval_s"),
        ({"interval_s": True}, "interval_s"),
        ({"mounts": ["relative"]}, "mounts"),
        ({"queue_max": 0}, "queue_max"),
        ({"surprise": 1}, "unknown config"),
    ],
)
def test_config_validation(change: dict[str, Any], message: str) -> None:
    with pytest.raises(agent.AgentError, match=message):
        config(**change)


def test_token_file_rules(tmp_path: Path) -> None:
    token = "sntl_" + "A" * 43
    path = tmp_path / "token"
    path.write_text(token + "\n")
    path.chmod(0o600)
    assert agent.read_token(str(path)) == token
    path.chmod(0o640)
    with pytest.raises(agent.AgentError, match="chmod 600"):
        agent.read_token(str(path))
    path.chmod(0o600)
    path.write_text("secret-but-not-a-token")
    with pytest.raises(agent.AgentError) as err:
        agent.read_token(str(path))
    assert "secret-but-not-a-token" not in str(err.value)


# --- Queueing and backoff ---------------------------------------------------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def make_agent(post: Callable[..., tuple[int, bytes]], queue_max: int = 5) -> tuple[Any, FakeClock]:
    clock = FakeClock()
    collector = agent.Collector(config(queue_max=queue_max), root=str(FIXTURE), statvfs=fake_statvfs)
    return agent.Agent(config(queue_max=queue_max), "sntl_" + "A" * 43, collector, post=post, clock=clock), clock


def test_queue_is_bounded_and_drops_are_reported() -> None:
    sent: list[dict[str, Any]] = []

    def down(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
        return 0, b"connection refused"

    a, clock = make_agent(down, queue_max=3)
    for _ in range(5):
        a.collect()
    assert len(a.queue) == 3 and a.dropped == 2
    assert a.flush() == 0 and a.failures == 1 and a.next_send > clock.t  # backing off

    def up(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
        sent.append(json.loads(body))
        return 200, b"{}"

    a.post = up
    assert a.flush() is None  # still inside the backoff window
    clock.t = a.next_send
    assert a.flush() == 200
    assert len(sent) == 1 and sent[0]["dropped"] == 2 and len(sent[0]["samples"]) == 3
    assert not a.queue and a.dropped == 0 and a.failures == 0


def test_backoff_grows_with_jitter_and_is_capped() -> None:
    a, _ = make_agent(lambda *args: (503, b""))
    waits = []
    for failures in range(12):
        a.failures = failures
        waits.append(a.backoff_s())
    assert all(15 <= w <= agent.BACKOFF_MAX_S for w in waits)
    assert max(waits[8:]) <= agent.BACKOFF_MAX_S and waits[0] <= 30


def test_rejected_token_never_appears_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    a, _ = make_agent(lambda *args: (401, b'{"error":{"code":"unauthorized"}}'))
    a.collect()
    a.flush()
    assert "token rejected" in caplog.text and a.token not in caplog.text


# --- End to end against the real API (in process) -------------------------------------------------------------------


def test_reports_reach_the_core_and_are_idempotent(app_client: TestClient, db: Database, clock: FixedClock) -> None:
    with db.connect() as conn:
        host, token = HostRepository(conn, clock).create("lab-pi-test", "Lab Pi", "test")

    def post(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
        response = app_client.post(urllib.parse.urlsplit(url).path, content=body, headers=headers)
        return response.status_code, response.content

    collector = agent.Collector(config(), root=str(FIXTURE), statvfs=fake_statvfs)
    a = agent.Agent(config(), token, collector, post=post)
    a.queue.append(collector.sample(dt.datetime(2026, 11, 24, 9, 59, 30, tzinfo=dt.UTC)))
    a.queue.append(collector.sample(dt.datetime(2026, 11, 24, 10, 0, 0, tzinfo=dt.UTC)))
    assert a.flush() == 200 and not a.queue
    with db.connect() as conn:
        repo = HostRepository(conn, clock)
        latest = repo.latest_sample(host.id)
        stored = repo.get(host.id)
    assert latest is not None and latest.observed_at == "2026-11-24T10:00:00Z"
    assert latest.metrics["processes"] == {"dockerd": 1, "app-cli": 0}
    assert (
        stored is not None
        and stored.last_seen_at == "2026-11-24T10:00:00Z"
        and stored.agent_version == agent.AGENT_VERSION
    )
    # A retried report (same observations) is accepted again but stores nothing new.
    a.queue.append(collector.sample(dt.datetime(2026, 11, 24, 10, 0, 0, tzinfo=dt.UTC)))
    replies: list[bytes] = []

    def recording_post(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
        status, reply = post(url, body, headers, timeout)
        replies.append(reply)
        return status, reply

    a.post = recording_post
    assert a.flush() == 200
    assert json.loads(replies[-1]) == {"accepted": 0, "duplicates": 1, "rejected": 0}


def test_once_prints_a_sample_without_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "agent.json"
    cfg.write_text(json.dumps({"core_url": "http://198.51.100.172:8710", "mounts": ["/"]}))
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    assert agent.main(["--config", str(cfg), "--once", "--root", str(FIXTURE)]) == 0
    sample = json.loads(capsys.readouterr().out)
    assert sample["metrics"]["load_1m"] == 0.52 and "/" in sample["metrics"]["disks"]


# --- Inventory, time and kernel (S6+) -------------------------------------------------------------------------------


def _fixture_with_links(tmp_path: Path) -> Path:
    root = tmp_path / "pi"
    shutil.copytree(FIXTURE, root, symlinks=True)  # keep sysfs-style relative links
    return root


def test_serial_devices_units_time_and_kernel(tmp_path: Path) -> None:
    root = _fixture_with_links(tmp_path)
    cfg = config(devices=["303a:1001", "serial:0001", "ttyACM9"], units=["docker", "otbr-agent.service", "ssh"])
    now = [1000.0]
    collector = agent.Collector(
        cfg, root=str(root), statvfs=fake_statvfs, clock_state=lambda: 0, monotonic=lambda: now[0]
    )
    m = collector.sample()["metrics"]
    assert [d["tty"] for d in m["serial_devices"]] == ["ttyACM0", "ttyUSB0"]  # tty1 is not a serial device
    assert m["serial_devices"][0] == {
        "tty": "ttyACM0",
        "vendor_id": "303a",
        "product_id": "1001",
        "product": "USB JTAG/serial debug unit",
        "manufacturer": "Espressif",
        "serial": "F4:12:FA:00:11:22",
    }
    assert m["serial_devices"][1]["product"] == "CP2102 USB to UART Bridge Controller"  # one level deeper
    assert m["devices_required"] == {"303a:1001": ["ttyACM0"], "serial:0001": ["ttyUSB0"], "ttyACM9": []}
    assert m["units"] == {"docker": "running", "otbr-agent.service": "stopped", "ssh": "stopped"}
    assert (m["time_synced"], m["time_sync_source"]) == (True, "kernel")
    assert m["kernel_tainted"] == {"value": 4096, "oops": False, "warning": False}
    assert m["fs_errors"] == {"mmcblk0p2": 0} and m["disks"]["/"]["read_only"] is False
    assert (m["oom_kills_since_boot"], m["oom_kills_1h"]) == (2, 0)  # kills before the agent started are not "recent"

    (root / "proc" / "vmstat").write_text("oom_kill 5\n")
    now[0] += 60
    assert collector.sample()["metrics"]["oom_kills_1h"] == 3
    now[0] += 3601
    assert collector.sample()["metrics"]["oom_kills_1h"] == 0  # older than an hour

    unsynced = agent.Collector(cfg, root=str(root), statvfs=fake_statvfs, clock_state=lambda: agent.TIME_ERROR)
    assert unsynced.sample()["metrics"]["time_synced"] is False
    no_kernel = agent.Collector(cfg, root=str(root), statvfs=fake_statvfs)  # a fixture root: only the marker file
    assert no_kernel.sample()["metrics"]["time_sync_source"] == "timesyncd"


def test_read_only_means_the_filesystem_not_the_sandbox(tmp_path: Path) -> None:
    """Found on a Raspberry Pi test host: inside the service sandbox every mount is read-only for the agent. Only the
    filesystem's own (superblock) option counts, as when ext4 remounts itself read-only after errors."""
    root = _fixture_with_links(tmp_path)
    cfg = config(mounts=["/", "/boot/firmware", "/data"])

    def statvfs(path: str) -> Any:
        st = fake_statvfs(path)
        st.f_flag = os.ST_RDONLY  # what statvfs says inside the sandbox: must be ignored
        return st

    m = agent.Collector(cfg, root=str(root), statvfs=statvfs).sample()["metrics"]
    assert (m["disks"]["/"]["read_only"], m["disks"]["/boot/firmware"]["read_only"]) == (False, False)
    assert m["disks"]["/data"]["read_only"] is None  # not in mountinfo: no claim
    mountinfo = root / "proc" / "self" / "mountinfo"
    mountinfo.write_text(mountinfo.read_text().replace("ext4 /dev/sda2 rw", "ext4 /dev/sda2 ro,errors=remount-ro"))
    m = agent.Collector(cfg, root=str(root), statvfs=statvfs).sample()["metrics"]
    assert m["disks"]["/"]["read_only"] is True


def test_new_sources_missing_are_not_errors(tmp_path: Path) -> None:
    root = tmp_path / "bare"
    shutil.copytree(FIXTURE, root, symlinks=True)
    for rel in ("sys/class/tty", "sys/fs", "run", "proc/vmstat", "proc/sys/kernel/tainted"):
        target = root / rel
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    sample = agent.Collector(config(units=["docker"]), root=str(root), statvfs=fake_statvfs).sample()
    m = sample["metrics"]
    assert sample["errors"] == []
    assert m["units"] == {"docker": "unknown"}  # no systemd control groups to look at
    assert not {"serial_devices", "time_synced", "kernel_tainted", "fs_errors", "oom_kills_1h"} & set(m)


class _FakeDocker:
    """A Unix-socket server answering one Docker Engine API request (HTTP/1.0)."""

    def __init__(self, reply: bytes) -> None:
        import socket as socket_module
        import tempfile
        import threading

        self.path = os.path.join(tempfile.mkdtemp(prefix="sd", dir="/tmp"), "d.sock")  # Unix socket paths are short
        self.server = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(1)
        self.requests: list[bytes] = []

        def serve() -> None:
            conn, _ = self.server.accept()
            with conn:
                self.requests.append(conn.recv(4096))
                conn.sendall(reply)

        threading.Thread(target=serve, daemon=True).start()

    def close(self) -> None:
        self.server.close()
        os.unlink(self.path)


def test_docker_containers(tmp_path: Path) -> None:
    listing = [
        {"Names": ["/app-backend"], "State": "running", "Status": "Up 3 hours (healthy)", "Image": "example/backend"},
        {"Names": ["/app-frontend"], "State": "running", "Status": "Up 3 hours", "Image": "example/frontend"},
        {"Names": ["/app-db"], "State": "exited", "Status": "Exited (1) 2 minutes ago", "Image": "postgres"},
        {"Names": ["/otbr"], "State": "running", "Status": "Up 1 minute (health: starting)", "Image": "otbr"},
    ]
    fake = _FakeDocker(b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n" + json.dumps(listing).encode())
    try:
        cfg = config(docker=True, docker_socket=fake.path, containers=["app-backend", "app-db"])
        m = agent.Collector(cfg, root=str(_fixture_with_links(tmp_path)), statvfs=fake_statvfs).sample()["metrics"]
    finally:
        fake.close()
    assert fake.requests[0].startswith(b"GET /containers/json?all=1 HTTP/1.0\r\n")
    assert m["containers"]["app-backend"] == {
        "state": "running",
        "health": "healthy",
        "image": "example/backend",
        "status": "Up 3 hours (healthy)",
    }
    assert m["containers"]["app-db"]["state"] == "exited" and m["containers"]["otbr"]["health"] == "starting"
    assert m["containers"]["app-frontend"]["health"] == "none"
    assert m["containers_required"] == ["app-backend", "app-db"]


def test_a_stopped_docker_is_never_asked(tmp_path: Path) -> None:
    """Agent 0.5.1: systemd starts Docker when its socket is used, so the agent asks the socket only while the Docker
    service runs; a stopped Docker is reported as such, and stays stopped."""
    root = _fixture_with_links(tmp_path)
    (root / "sys/fs/cgroup/system.slice/docker.service/cgroup.procs").write_text("")  # the service holds no process
    cfg = config(docker=True, docker_socket=str(tmp_path / "absent.sock"), containers=["app-backend"])
    sample = agent.Collector(cfg, root=str(root), statvfs=fake_statvfs).sample()
    assert not sample["errors"]  # asking the (absent) socket would have been a collector error
    m = sample["metrics"]
    assert (m["containers"], m["containers_required"], m["docker_stopped"]) == ({}, ["app-backend"], True)


def test_docker_problems_are_collector_errors(tmp_path: Path) -> None:
    fake = _FakeDocker(b"HTTP/1.0 403 Forbidden\r\n\r\n{}")
    try:
        cfg = config(docker=True, docker_socket=fake.path)
        sample = agent.Collector(cfg, root=str(_fixture_with_links(tmp_path)), statvfs=fake_statvfs).sample()
    finally:
        fake.close()
    assert [e["collector"] for e in sample["errors"]] == ["containers"] and "403" in sample["errors"][0]["message"]
    missing = agent.Collector(
        config(docker=True, docker_socket="/nonexistent/docker.sock"), root=str(tmp_path), statvfs=fake_statvfs
    ).sample()
    assert "containers" in {e["collector"] for e in missing["errors"]}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"containers": ["app"]}, 'containers need "docker": true'),
        ({"docker": "yes"}, "docker must be true or false"),
        ({"devices": ["/dev/ttyACM0"]}, "devices must be a list of names"),
        ({"units": ["../../etc/passwd"]}, "units must be a list of names"),
        ({"docker": True, "docker_socket": "docker.sock"}, "docker_socket must be an absolute path"),
    ],
)
def test_new_config_validation(change: dict[str, Any], message: str) -> None:
    with pytest.raises(agent.AgentError, match=message):
        config(**change)


def test_raspberry_pi_power_prefers_hwmon_and_never_touches_the_deprecated_file(tmp_path: Path) -> None:
    """On current kernels reading .../get_throttled logs a kernel warning and taints the kernel (found on a Raspberry Pi
    test host): with the rpi_volt hwmon device present, the agent must not read it at all."""
    root = _fixture_with_links(tmp_path)
    hwmon = root / "sys" / "class" / "hwmon"
    (hwmon / "hwmon0").mkdir(parents=True)
    (hwmon / "hwmon0" / "name").write_text("cpu_thermal\n")
    (hwmon / "hwmon1").mkdir()
    (hwmon / "hwmon1" / "name").write_text("rpi_volt\n")
    (hwmon / "hwmon1" / "in0_lcrit_alarm").write_text("1\n")
    collector = agent.Collector(config(), root=str(root), statvfs=fake_statvfs)
    reads: list[str] = []
    original = collector.read

    def spy(rel: str) -> str:
        reads.append(rel)
        return original(rel)

    collector.read = spy  # type: ignore[method-assign]
    m = collector.sample()["metrics"]
    assert m["throttling"] == {"source": "hwmon", "under_voltage_now": True}
    assert not any("get_throttled" in r for r in reads)


def test_usb_devices_from_sysfs(tmp_path: Path) -> None:
    """Agent 0.5: every attached USB device except hubs, with the serial ports it provides (sysfs only)."""
    root = _fixture_with_links(tmp_path)
    usb = root / "sys" / "devices" / "platform" / "usb"
    relay = usb / "1-3"  # a USB relay board: no serial port
    relay.mkdir()
    for attr, value in (("idVendor", "16c0"), ("idProduct", "05df"), ("product", "USBRelay2"),
                        ("manufacturer", "www.dcttech.com"), ("bDeviceClass", "00"), ("speed", "1.5")):  # fmt: skip
        (relay / attr).write_text(value + "\n")
    (relay / "1-3:1.0").mkdir()
    hub = usb / "1-4"
    hub.mkdir()
    for attr, value in (("idVendor", "1a40"), ("idProduct", "0101"), ("bDeviceClass", "09")):
        (hub / attr).write_text(value + "\n")
    root_hub = usb / "usb1"
    root_hub.mkdir()
    (root_hub / "idVendor").write_text("1d6b\n")
    bus = root / "sys" / "bus" / "usb" / "devices"
    bus.mkdir(parents=True)
    for name in ("1-1", "1-2", "1-3", "1-4", "usb1"):
        (bus / name).symlink_to(f"../../../devices/platform/usb/{name}")
    (bus / "1-1:1.0").symlink_to("../../../devices/platform/usb/1-1/1-1:1.0")
    m = agent.Collector(config(), root=str(root), statvfs=fake_statvfs).sample()["metrics"]
    devices = {d["port"]: d for d in m["usb_devices"]}
    assert list(devices) == ["1-1", "1-2", "1-3"]  # no interface, hub or root hub
    assert devices["1-1"]["ttys"] == ["ttyACM0"] and devices["1-1"]["vendor_id"] == "303a"
    assert devices["1-2"]["ttys"] == ["ttyUSB0"]  # a usb-serial port, one level deeper
    assert devices["1-3"] == {"port": "1-3", "vendor_id": "16c0", "product_id": "05df", "product": "USBRelay2",
                              "manufacturer": "www.dcttech.com", "speed_mbps": 1.5}  # fmt: skip
    assert [d["tty"] for d in m["serial_devices"]] == ["ttyACM0", "ttyUSB0"]  # unchanged
    assert "usb_devices" not in agent.Collector(config(), root=str(FIXTURE), statvfs=fake_statvfs).sample()["metrics"]


# --- install.sh (S8 follow-up: moving the core to the always-on host) -------------------------------------------------

INSTALL_SH = AGENT_PATH.parent / "install.sh"


INSTALL_MACOS_SH = AGENT_PATH.parent / "install_macos.sh"


def move_core_program(script: Path = INSTALL_SH) -> str:
    """The Python program an installer runs for --move-core (between its markers)."""
    text = script.read_text(encoding="utf-8")
    block = text.split("# move-core: begin", 1)[1].split("# move-core: end", 1)[0]
    return block.split("<<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]


def test_install_scripts_are_valid_posix_sh() -> None:
    import subprocess

    sh = shutil.which("sh")
    assert sh is not None
    for name in ("install.sh", "uninstall.sh", "install_macos.sh", "uninstall_macos.sh"):
        script = AGENT_PATH.parent / name
        assert subprocess.run([sh, "-n", str(script)], capture_output=True, check=False).returncode == 0, name  # noqa: S603


def test_both_installers_move_a_core_the_same_way() -> None:
    assert move_core_program(INSTALL_MACOS_SH) == move_core_program(INSTALL_SH)


def test_the_macos_installer_writes_a_config_the_agent_accepts(tmp_path: Path) -> None:
    import subprocess

    text = INSTALL_MACOS_SH.read_text(encoding="utf-8")
    program = text.split("# move-core: end", 1)[1].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    args = ["http://192.0.2.10:8710", "30", " / /Volumes/Data", " Runner", " com.docker.vmnetd", " 303a:1001",
            " runner-db", "1", "/Users/ci/.docker/run/docker.sock", "/usr/local/etc/sentinel-agent/token"]  # fmt: skip
    done = subprocess.run([sys.executable, "-I", "-c", program, *args], capture_output=True, check=True)  # noqa: S603
    raw = json.loads(done.stdout)
    cfg = agent.Config(raw)  # the agent itself accepts what the installer writes
    assert cfg.mounts == ["/", "/Volumes/Data"] and cfg.units == ["com.docker.vmnetd"] and cfg.devices == ["303a:1001"]
    assert cfg.docker and cfg.docker_socket == "/Users/ci/.docker/run/docker.sock" and cfg.containers == ["runner-db"]
    assert raw["token_file"] == "/usr/local/etc/sentinel-agent/token"


SHOW_NONE = "Id=ssh.service\nNeedDaemonReload=no\n\nId=sentinel-agent.service\nNeedDaemonReload=yes\n"
SHOW_PENDING = SHOW_NONE + "\nNeedDaemonReload=yes\nId=nginx.service\n\nId=cron.service\nNeedDaemonReload=no\n"


def run_check(tmp_path: Path, show: str, *extra: str) -> tuple[int, str]:
    """install.sh --check with fake `id` and `systemctl` that record anything else they are asked to do."""
    import subprocess

    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    calls = tmp_path / "calls"
    (fake / "id").write_text('#!/bin/sh\n[ "$1" = "-u" ] && { echo 0; exit 0; }\nexit 1\n')
    (fake / "systemctl").write_text(
        "#!/bin/sh\ncase \"$1\" in\n  --version) echo 'systemd 249 (test)' ;;\n"
        f"  show) printf '%s' '{show}' ;;\n  is-active) echo active ;;\n"
        f"  *) echo \"$*\" >> '{calls}'; exit 99 ;;\nesac\n"
    )
    for f in fake.iterdir():
        f.chmod(0o755)
    env = {"PATH": f"{fake}:/usr/bin:/bin", "LC_ALL": "C"}
    command = ["/bin/sh", str(INSTALL_SH), "--check", *extra]
    done = subprocess.run(command, capture_output=True, text=True, env=env, check=False)  # noqa: S603
    assert not calls.exists(), f"--check asked systemd to act: {calls.read_text()}"
    return done.returncode, done.stdout + done.stderr


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="needs the system Python the installer uses")
def test_install_check_changes_nothing_and_reports_waiting_reloads(tmp_path: Path) -> None:
    code, out = run_check(tmp_path, SHOW_NONE)
    assert code == 0 and "nothing on this host is changed" in out
    assert "systemd reload: no other unit has changes waiting" in out  # its own unit does not count
    assert "user sentinel-agent: would be created" in out and "lowest CPU and I/O priority" in out
    assert "docker service: active" in out and re.search(r"^(containers|devices|serial device|USB device)", out, re.M)
    code, out = run_check(tmp_path, SHOW_PENDING, "--core-url", "http://127.0.0.1:9")
    assert code == 0 and "systemd reload: NOT done; other units have changes on disk: nginx.service" in out
    assert "core: http://127.0.0.1:9 does NOT answer from this host" in out


def test_installers_never_reload_systemd_behind_other_units() -> None:
    """A `systemctl daemon-reload` would make other units' changes on disk current: the installer reloads only
    through safe_reload (which refuses while any wait), and `enable` must not reload on its own."""
    text = INSTALL_SH.read_text(encoding="utf-8")
    code = [line for line in text.splitlines() if not line.lstrip().startswith(("#", "echo"))]
    assert sum("systemctl daemon-reload" in line for line in code) == 1  # inside safe_reload
    assert "systemctl enable --no-reload sentinel-agent.service" in text
    assert not re.search(r"systemctl enable (?!--no-reload)", text)
    assert "python3 " not in "\n".join(code).replace("/usr/bin/python3", "")  # never a PATH (or venv) python
    uninstall = (AGENT_PATH.parent / "uninstall.sh").read_text(encoding="utf-8")
    assert (
        "disable --no-reload --now" in uninstall and 'if [ -z "$waiting" ]; then systemctl daemon-reload' in uninstall
    )
    unit = (AGENT_PATH.parent / "sentinel-agent.service").read_text(encoding="utf-8")
    for line in ("Nice=19", "IOSchedulingClass=idle", "OOMScoreAdjust=900", "MemoryMax=64M", "CPUQuota=10%",
                 "ProtectSystem=strict", "ProtectHome=yes", "PrivateDevices=yes", "User=sentinel-agent"):  # fmt: skip
        assert line in unit, line


def test_move_core_changes_only_the_core_url(tmp_path: Path) -> None:
    import subprocess

    config = {"core_url": "http://198.51.100.172:8710", "token_file": "/etc/sentinel-agent/token", "interval_s": 30,
              "mounts": ["/", "/boot/firmware"], "units": ["docker"], "docker": True,
              "containers": ["certification-tool-backend-1"], "queue_max": 240, "timeout_s": 10}  # fmt: skip
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(config))

    def move(url: str) -> int:
        run = [sys.executable, "-I", "-c", move_core_program(), url, str(path)]
        return subprocess.run(run, capture_output=True, check=False).returncode  # noqa: S603

    assert move("http://192.0.2.10:8710/") == 0
    assert json.loads(path.read_text()) == config | {"core_url": "http://192.0.2.10:8710"}
    for bad in ("192.0.2.10:8710", "http://host/path", "ftp://host:21", "http://a b"):
        assert move(bad) != 0
    assert json.loads(path.read_text())["core_url"] == "http://192.0.2.10:8710"  # unchanged by refusals


# --- macOS (agent 0.4, ADR-0020) --------------------------------------------------------------------------------------


def _u(value: int, size: int = 8) -> bytes:
    return value.to_bytes(size, "little")


class FakeMac:
    """Canned answers for the macOS collector: sysctl values, CPU ticks and the read-only tools' output."""

    def __init__(self) -> None:
        self.ticks = [100, 50, 2**32 - 100, 0]  # user, system, idle, nice: the idle counter is about to wrap
        self.rx, self.tx, self.read_b = 1000, 500, 4096
        self.values = {
            "hw.logicalcpu": _u(8, 4), "hw.memsize": _u(16 * 2**30), "kern.memorystatus_level": _u(54, 4),
            "vm.swapusage": _u(4 * 2**30) + _u(3 * 2**30) + _u(2**30) + _u(16384, 4) + _u(1, 4),
            "kern.boottime": _u(1_700_000_000) + _u(0), "kern.bootsessionuuid": b"0C733D5C-5B2A\0",
            "kern.osproductversion": b"14.5\0", "kern.osrelease": b"23.5.0\0",
            "machdep.cpu.brand_string": b"Apple M2\0", "hw.model": b"Mac14,3\0",
        }  # fmt: skip
        self.services = {"system/com.docker.vmnetd": "running", "gui/501/com.example.runner": "not running"}
        self.calls: list[tuple[str, ...]] = []

    def sysctl(self, name: str, size: int = 256) -> bytes | None:
        return self.values.get(name)

    def cpu_ticks(self) -> list[int]:
        return list(self.ticks)

    def tool(self, name: str, *args: str) -> tuple[int, bytes]:
        self.calls.append((name, *args))
        if name == "netstat":
            return 0, (
                "Name  Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll\n"
                "lo0   16384 <Link#1>                          10     0       1000       10     0       1000     0\n"
                f"en0   1500  <Link#11>   3c:22:fb:00:00:01     10     0 {self.rx}       10     0 {self.tx}     0\n"
                f"en0   1500  192.0.2/24 192.0.2.50       10     -   {self.rx}     10     -   {self.tx}     -\n"
                "en0   1500  fe80::1%en0 fe80::1:2:3:4          10     -        100     10     -        100     -\n"
                "en1   1500  <Link#12>   3c:22:fb:00:00:02       0     0          0      0     0          0     0\n"
            ).encode()
        if name == "disks":
            stats = {"Operations (Read)": self.read_b // 4096, "Bytes (Read)": self.read_b,
                     "Operations (Write)": 2, "Bytes (Write)": 8192}  # fmt: skip
            return 0, plistlib.dumps([
                {"Statistics": stats, "IORegistryEntryChildren": [{"IOObjectClass": "IOMedia", "BSD Name": "disk0"}]},
                {"Statistics": {"Bytes (Read)": 0}},  # a driver without media (an empty card reader): left out
            ])  # fmt: skip
        if name == "usb":
            port = {"IOObjectClass": "IOSerialBSDClient", "IOCalloutDevice": "/dev/cu.usbmodem1101"}
            interface = {"IOObjectClass": "IOUSBHostInterface", "idVendor": 0x303A, "idProduct": 0x1001,
                         "IORegistryEntryChildren": [port]}  # fmt: skip
            board = {"IOObjectClass": "IOUSBHostDevice", "idVendor": 0x303A, "idProduct": 0x1001,
                     "USB Product Name": "ESP-Mosaico-Claw", "USB Vendor Name": "Espressif Systems",
                     "USB Serial Number": "A1B2C3D4E5F6", "IORegistryEntryChildren": [interface]}  # fmt: skip
            hub = {"IOObjectClass": "IOUSBHostDevice", "idVendor": 0x1A40, "idProduct": 0x0101,
                   "USB Product Name": "USB2.0 HUB", "IORegistryEntryChildren": [board]}  # fmt: skip
            return 0, plistlib.dumps([hub, board])  # ioreg lists the board twice: under its hub and on its own
        if name == "ps":
            return 0, (b"  20032 /sbin/launchd\n 1048576 /Applications/Runner.app/Contents/MacOS/Runner\n"
                       b" 524288 /Applications/Runner.app/Contents/MacOS/Runner\n   400 /usr/sbin/cron\n")  # fmt: skip
        if name == "launchctl":
            state = self.services.get(args[0])
            if state is None:
                return 113, b"Could not find service"
            return 0, f"{args[0]} = {{\n\tactive count = 1\n\tstate = {state}\n}}\n".encode()
        raise AssertionError(name)


def mac_statvfs(path: str) -> Any:
    blocks = 1000 * 1024**3 // 4096  # an APFS container 18 % full; "/" is the sealed, read-only system volume
    return SimpleNamespace(f_frsize=4096, f_blocks=blocks, f_bfree=int(blocks * 0.82), f_bavail=int(blocks * 0.82),
                           f_files=4_000_000_000, f_ffree=3_999_000_000,
                           f_flag=os.ST_RDONLY if path in ("/", "/Volumes/Backup") else 0)  # fmt: skip


def mac_collector(mac: FakeMac, clock: dict[str, float] | None = None, **cfg: Any) -> Any:
    t = clock if clock is not None else {"t": 100.0}
    return agent.MacCollector(config(**cfg), system=mac, statvfs=mac_statvfs, monotonic=lambda: t["t"],
                              wall=lambda: 1_700_003_600.5, uid=501, loadavg=lambda: (1.234, 0.5, 0.25))  # fmt: skip


def test_macos_collector_reports_the_same_metrics() -> None:
    mac, t = FakeMac(), {"t": 100.0}
    c = mac_collector(mac, t, mounts=["/", "/System/Volumes/Data", "/Volumes/Backup"], processes=["Runner", "Xcode"],
                      units=["com.docker.vmnetd", "com.example.runner", "com.example.absent"],
                      devices=["303a:1001", "cu.usbmodem1101", "serial:A1B2C3D4E5F6", "serial:NOPE"])  # fmt: skip
    first = c.sample()
    assert first["errors"] == [] and "cpu_used_pct" not in first["metrics"] and "net" not in first["metrics"]
    mac.ticks = [400, 150, 500, 0]  # +300 user, +100 system, +600 idle (through the 32-bit wrap)
    mac.rx, mac.tx, mac.read_b = 31000, 3500, 4096 + 30 * 4096
    t["t"] += 30
    sample = c.sample()
    m = sample["metrics"]
    assert sample["errors"] == []
    assert m["cpu_count"] == 8 and m["cpu_used_pct"] == 40.0 and m["load_1m"] == 1.23
    assert m["mem_total_bytes"] == 16 * 2**30 and m["mem_used_pct"] == 46.0  # 100 - memory pressure's free level
    assert m["mem_available_bytes"] == 16 * 2**30 * 54 // 100
    assert m["swap_used_bytes"] == 2**30 and m["swap_dynamic"] is True
    assert "swap_total_bytes" not in m and "swap_used_pct" not in m  # swap grows as needed: no size to judge against
    assert m["uptime_s"] == 3600 and m["boot_id"] == "0C733D5C-5B2A"
    assert m["disks"]["/"]["used_pct"] == 18.0 and m["disks"]["/"]["read_only"] is None  # sealed by design
    assert m["disks"]["/System/Volumes/Data"]["read_only"] is False and m["disks"]["/Volumes/Backup"]["read_only"]
    assert m["platform"] == {"os": "macOS 14.5", "kernel": "Darwin 23.5.0", "cpu_model": "Apple M2",
                             "board": "Mac14,3", "arch": os.uname().machine}  # fmt: skip
    assert m["interfaces"] == {"en0": "up"}  # only interfaces with an address: no idle Thunderbolt ports
    assert (m["net"]["rx_bps"], m["net"]["tx_bps"]) == (1000.0, 100.0)
    assert m["disk_io"]["read_bps"] == 4096.0 and m["disk_io"]["read_iops"] == 1.0
    assert list(m["disk_io"]["devices"]) == ["disk0"]
    assert m["process_count"] == 4 and m["processes"] == {"Runner": 2, "Xcode": 0}
    assert m["top_processes"][0] == {"name": "Runner", "count": 2, "rss_bytes": 1536 * 2**20}
    assert m["serial_devices"] == [{"tty": "cu.usbmodem1101", "vendor_id": "303a", "product_id": "1001",
                                    "product": "ESP-Mosaico-Claw", "manufacturer": "Espressif Systems",
                                    "serial": "A1B2C3D4E5F6"}]  # fmt: skip
    assert m["devices_required"] == {"303a:1001": ["cu.usbmodem1101"], "cu.usbmodem1101": ["cu.usbmodem1101"],
                                     "serial:A1B2C3D4E5F6": ["cu.usbmodem1101"], "serial:NOPE": []}  # fmt: skip
    assert m["units"] == {"com.docker.vmnetd": "running", "com.example.runner": "stopped",
                          "com.example.absent": "stopped"}  # fmt: skip
    assert not {"temp_c", "time_synced", "kernel_tainted", "oom_kills_1h"} & set(m)
    assert sum(1 for call in mac.calls if call[0] == "netstat") == 2  # once per sample, shared by two collectors


def test_macos_tool_failures_are_collector_errors() -> None:
    class Broken(FakeMac):
        def tool(self, name: str, *args: str) -> tuple[int, bytes]:
            if name == "launchctl":
                raise OSError("/bin/launchctl did not answer within 10 s")
            if name == "usb":
                return 1, b""
            return super().tool(name, *args)

    sample = mac_collector(Broken(), units=["com.docker.vmnetd"]).sample()
    assert sample["metrics"]["units"] == {"com.docker.vmnetd": "unknown"}
    assert [e["collector"] for e in sample["errors"]] == ["devices"] and "mem_used_pct" in sample["metrics"]


def test_a_mac_reports_to_the_core_and_is_judged_like_any_host(
    app_client: TestClient, db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch,
    admin_token: str, device_token: str,
) -> None:  # fmt: skip
    monkeypatch.setattr(agent, "_now_iso", lambda: clock.now().isoformat().replace("+00:00", "Z"))  # Sentinel's time
    with db.connect() as conn:
        host, token = HostRepository(conn, clock).create("test-mac", "test runner", "test")

    def post(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
        response = app_client.post(urllib.parse.urlsplit(url).path, content=body, headers=headers)
        return response.status_code, response.content

    c = mac_collector(FakeMac(), mounts=["/", "/System/Volumes/Data"], processes=[], units=["com.docker.vmnetd"],
                      devices=["303a:1001"])  # fmt: skip
    a = agent.Agent(config(), token, c, post=post)
    a.queue.append(c.sample(clock.now()))
    assert a.flush() == 200
    evaluate_hosts(db, clock, host_policy(settings))
    with db.connect() as conn:
        stored = HostRepository(conn, clock).get(host.id)
    # Swap in use without a fixed size, and the read-only system volume, are not problems on a Mac.
    assert stored is not None and stored.state is HealthState.HEALTHY and stored.state_reasons == []
    summary = app_client.get(f"/api/v1/hosts/{host.id}", headers={"Authorization": f"Bearer {admin_token}"}).json()
    assert summary["metrics"]["swap_dynamic"] is True and summary["metrics"]["swap_used_bytes"] == 2**30
    board = app_client.get("/api/v1/device/systems", headers={"Authorization": f"Bearer {device_token}"}).json()
    [item] = [i for i in board["items"] if i["name"] == "test-mac"]
    assert [t["k"] for t in item["tiles"]] == ["CPU", "RAM", "DISK", "SWAP"]  # no temperature on a Mac
    assert item["tiles"][3]["t"] == "1.0G" and item["tiles"][3]["l"] == "none"


@pytest.mark.skipif(sys.platform != "darwin", reason="reads this Mac")
def test_macos_collector_on_this_mac() -> None:
    c = agent.make_collector(config(mounts=["/"], processes=[]))
    assert isinstance(c, agent.MacCollector)
    c.sample()
    sample = c.sample()
    m = sample["metrics"]
    assert sample["errors"] == []
    assert 0 <= m["mem_used_pct"] <= 100 and m["mem_total_bytes"] > 2**30 and m["uptime_s"] > 0 and m["boot_id"]
    assert m["platform"]["os"].startswith("macOS ") and m["disks"]["/"]["read_only"] is None
    assert m["process_count"] > 10 and m["top_processes"] and "swap_dynamic" in m
