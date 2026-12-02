"""Remediation proposals (S8, ADR-0018): for each kind of problem, what a person can check and do, as commands to copy.

Proposals are text. Sentinel never runs them: the agent is read-only and Sentinel has no way to act on a host. Each
step says where it runs and whether it changes anything; read-only steps come first. Executing an approved fix from
Sentinel would need a separate, explicitly reviewed design (open decision D-S13, ADR-0018).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from infra_sentinel.db.repositories.checks import CheckRecord

_SAFE = re.compile(r"[^A-Za-z0-9._:/@+-]")


@dataclass(frozen=True)
class Step:
    where: str  # "lab-pi-1", "the Sentinel computer", "in person"
    text: str
    command: str | None = None
    changes: bool = False  # True: the command changes the host (restart, delete); read the text first


@dataclass(frozen=True)
class Proposal:
    title: str
    why: str
    steps: tuple[Step, ...]


def _q(value: str) -> str:
    """A value safe to put in a shell command shown to a person (names from the lab, never free text)."""
    return _SAFE.sub("", value)[:80] or "?"


MAC_AGENT = "system/com.infra-sentinel.agent"
MAC_AGENT_LOG = "/Library/Logs/sentinel-agent.log"


def _for_mac(kind: str, name: str, n: str, observed: str, host: str) -> Proposal | None:
    """The same problems on a Mac (agent 0.4, ADR-0020): launchd instead of systemd, macOS tools. A Mac reports no
    temperature, swap size or kernel counters, so those have no Mac proposals."""
    if kind == "unit":
        return Proposal(f"Service {name} is {observed}", "a launchd service the Mac must run is not running", (
            Step(host, "See its state (a daemon, else an agent of the logged-in user)",
                 f"launchctl print system/{n} 2>/dev/null | head -20 || launchctl print gui/$(id -u)/{n} | head -20"),
            Step(host, "Restart it (for an agent of the logged-in user: gui/$(id -u)/... without sudo)",
                 f"sudo launchctl kickstart -k system/{n}", changes=True),
        ))  # fmt: skip
    if kind == "process":
        return Proposal(f"Process {name} is not running", "a process the Mac must run is missing", (
            Step(host, "Look for it", f"pgrep -lf {n}"),
            Step(host, "Start the app or the service that runs it", None, changes=True),
        ))  # fmt: skip
    if kind == "device":
        return Proposal(f"Serial device {name} is not attached", "a required USB serial device is missing", (
            Step("in person", "Check the USB cable, port and hub of the device; try another port"),
            Step(host, "See what macOS sees", "ls /dev/cu.*; system_profiler SPUSBDataType | head -60"),
        ))  # fmt: skip
    if kind == "disk" and observed == "read-only":
        return Proposal(f"Filesystem {name} is read-only", "macOS mounted it read-only, usually after errors", (
            Step(host, "See how it is mounted", f"mount | grep ' {n} '"),
            Step("in person", "Back it up, then run First Aid on it in Disk Utility"),
        ))  # fmt: skip
    if kind in ("disk", "inodes"):
        return Proposal(f"Filesystem {name} is running out of space", f"{name} at {observed}", (
            Step(host, "See what uses it", f"df -h {n}; sudo du -xh -d 2 {n} 2>/dev/null | sort -h | tail -20"),
            Step(host, "Docker images, caches and Xcode data are frequent culprits",
                 "docker system df; du -sh ~/Library/Caches ~/Library/Developer 2>/dev/null"),
        ))  # fmt: skip
    if kind == "memory":
        return Proposal("Memory is under pressure", f"memory at {observed}", (
            Step(host, "See what uses it", "memory_pressure | tail -1; top -l 1 -o mem -n 15 -stats pid,command,mem"),
            Step(host, "Restart the process that grows, if it is a known service (see above)", None, changes=True),
        ))  # fmt: skip
    if kind == "cpu":
        return Proposal("CPU use is high", f"CPU at {observed}", (
            Step(host, "See what uses it", "top -l 2 -o cpu -n 15 -stats pid,command,cpu"),
        ))  # fmt: skip
    if kind == "time":
        return Proposal("The clock is not right", observed, (
            Step(host, "See the offset", "sntp time.apple.com"),
            Step(host, "Set the clock from the network", "sudo sntp -sS time.apple.com", changes=True),
        ))  # fmt: skip
    if kind in ("heartbeat", "report", "metrics"):
        return Proposal("The Mac's agent does not report", observed, (
            Step("in person", "Check that the Mac is on, awake (System Settings > Energy: prevent sleep) and online"),
            Step(host, "Check the agent", f"sudo launchctl print {MAC_AGENT} | head -20; tail -30 {MAC_AGENT_LOG}"),
            Step(host, "Restart the agent", f"sudo launchctl kickstart -k {MAC_AGENT}", changes=True),
        ))  # fmt: skip
    if kind == "collector":
        return Proposal(f"The agent cannot read {name}", observed, (
            Step(host, "See the agent's errors", f"tail -30 {MAC_AGENT_LOG}"),
        ))  # fmt: skip
    return None


def for_reason(check: str, observed: str, host: str, macos: bool = False) -> Proposal | None:
    kind, _, name = check.partition(":")
    n = _q(name)
    if macos and kind != "container":  # containers: Docker Desktop answers the same commands as on Linux
        return _for_mac(kind, name, n, observed, host)
    if kind == "container":
        return Proposal(f"Container {name} is {observed}", "a container the host must run is not running or healthy", (
            Step(host, "See its state and its last log lines",
                 f"docker ps -a --filter name={n} && docker logs --tail 50 {n}"),
            Step(host, "Start it again (the application may also have its own start script)", f"docker start {n}",
                 changes=True),
        ))  # fmt: skip
    if kind == "unit":
        return Proposal(f"Service {name} is {observed}", "a systemd service the host must run is not running", (
            Step(host, "See why it stopped", f"systemctl status {n} --no-pager; journalctl -u {n} -n 50 --no-pager"),
            Step(host, "Restart it", f"sudo systemctl restart {n}", changes=True),
        ))  # fmt: skip
    if kind == "process":
        return Proposal(f"Process {name} is not running", "a process the host must run is missing", (
            Step(host, "Look for it", f"pgrep -a {n}"),
            Step(host, "Start the service that runs it (for dockerd: docker)", "sudo systemctl restart docker",
                 changes=True),
        ))  # fmt: skip
    if kind == "device":
        return Proposal(f"Serial device {name} is not attached", "a required USB serial device is missing", (
            Step("in person", "Check the USB cable and port of the device; try another port"),
            Step(host, "See what the kernel saw", "ls -l /dev/ttyUSB* /dev/ttyACM* 2>/dev/null; dmesg | tail -20"),
        ))  # fmt: skip
    if kind == "disk" and observed == "read-only":
        return Proposal(f"Filesystem {name} is read-only", "the kernel stopped writing to it, usually after errors", (
            Step(host, "See why", f"dmesg | grep -i -e error -e ext4 -e mmc | tail -20; findmnt {n}"),
            Step(host, "Reboot; if it comes back read-only, check the disk (SD card or USB disk) before anything else",
                 "sudo reboot", changes=True),
        ))  # fmt: skip
    if kind in ("disk", "inodes"):
        what = "space" if kind == "disk" else "inodes (too many files)"
        return Proposal(f"Filesystem {name} is running out of {what}", f"{name} at {observed}", (
            Step(host, "See what uses it",
                 f"df -h {n}; sudo du -xh {n} --max-depth=2 2>/dev/null | sort -h | tail -20"),
            Step(host, "Docker images and logs are frequent culprits", "docker system df; journalctl --disk-usage"),
            Step(host, "Trim the system journal to a week", "sudo journalctl --vacuum-time=7d", changes=True),
        ))  # fmt: skip
    if kind in ("memory", "swap"):
        return Proposal(f"{kind.capitalize()} use is high", f"{kind} at {observed}", (
            Step(host, "See what uses it", "free -h; ps aux --sort=-rss | head -15"),
            Step(host, "Restart the process that grows, if it is a known service (see above)", None, changes=True),
        ))  # fmt: skip
    if kind == "cpu":
        return Proposal("CPU use is high", f"CPU at {observed}", (
            Step(host, "See what uses it", "top -b -n 1 | head -20"),
        ))  # fmt: skip
    if kind in ("temperature", "throttling"):
        return Proposal("Temperature or power problem", observed, (
            Step("in person", "Check the cooling and airflow, and the power supply (the official 5 V 3 A supply)"),
            Step(host, "See the readings", "vcgencmd measure_temp; vcgencmd get_throttled 2>/dev/null || true"),
        ))  # fmt: skip
    if kind == "time":
        return Proposal("The clock is not right", observed, (
            Step(host, "See its synchronisation", "timedatectl status"),
            Step(host, "Restart time synchronisation", "sudo systemctl restart systemd-timesyncd", changes=True),
        ))  # fmt: skip
    if kind in ("kernel", "fs"):
        return Proposal("Kernel trouble", observed, (
            Step(host, "See the kernel's messages",
                 "journalctl -k -b --no-pager | grep -i -e oom -e oops -e error | tail -30"),
            Step(host, "A reboot clears an oops; out-of-memory kills need the memory steps", "sudo reboot",
                 changes=True),
        ))  # fmt: skip
    if kind in ("heartbeat", "report", "metrics"):
        return Proposal("The host's agent does not report", observed, (
            Step("in person", "Check that the host is powered and on the network"),
            Step(host, "Check the agent", "systemctl status sentinel-agent --no-pager; "
                 "journalctl -u sentinel-agent -n 30 --no-pager"),
            Step(host, "Restart the agent", "sudo systemctl restart sentinel-agent", changes=True),
        ))  # fmt: skip
    if kind == "collector":
        return Proposal(f"The agent cannot read {name}", observed, (
            Step(host, "See the agent's errors", "journalctl -u sentinel-agent -n 30 --no-pager"),
        ))  # fmt: skip
    return None


def for_check(check: CheckRecord, host: str | None, macos: bool = False) -> Proposal:
    target = check.target
    where = "the Sentinel computer"
    if check.kind in ("http", "jenkins"):
        probe = f"curl -sv --max-time 10 {_q(target)} -o /dev/null"
    elif check.kind == "tcp":
        h, _, p = target.rpartition(":")
        probe = f"nc -vz -w 5 {_q(h)} {_q(p)}"
    elif check.kind == "dns":
        probe = f"dig +short {_q(target)}"
    else:
        probe = f"ping -c 3 {_q(target)}"
    steps = [Step(where, "Try it yourself from the Sentinel computer", probe)]
    if host:
        look = "docker ps; launchctl list | grep -v com.apple" if macos else "docker ps; systemctl --failed"
        steps.append(Step(host, f"On {host}, see whether the service behind it runs", look))
    else:
        steps.append(Step("in person", "Check that the device or service at the target is on and connected"))
    return Proposal(f"{check.name} is failing", f"{check.kind} {target}", tuple(steps))


def for_incident(evidence: dict[str, Any], resource_kind: str, host: str | None, check: CheckRecord | None,
                 key: str, macos: bool = False) -> list[Proposal]:  # fmt: skip
    """Proposals for an incident from its evidence: one per distinct reason, the check's own for a service.
    `macos`: the host is a Mac (its latest report says so), so the steps use macOS tools."""
    if resource_kind == "sentinel":
        return [
            Proposal(
                "Sentinel cannot reach the lab",
                "no remote target answers",
                (
                    Step(
                        "the Sentinel computer",
                        "Check its network connection (cable or Wi-Fi) and its route to the lab",
                        "ip route 2>/dev/null || netstat -rn | head -8",
                    ),
                ),
            )
        ]
    if resource_kind == "check" and check is not None:
        return [for_check(check, host, macos)]
    out, seen = [], set()
    for reason in evidence.get("reasons") or []:
        if not isinstance(reason, dict):
            continue
        name = str(reason.get("check", ""))
        if name.startswith("forecast:"):
            name = name.removeprefix("forecast:")
        proposal = for_reason(name, str(reason.get("observed", "")), host or "the host", macos)
        if proposal is not None and proposal.title not in seen:
            seen.add(proposal.title)
            out.append(proposal)
    return out[:4]


def proposal_view(p: Proposal) -> dict[str, Any]:
    steps = [{"where": s.where, "text": s.text, "command": s.command, "changes": s.changes} for s in p.steps]
    return {"title": p.title, "why": p.why, "steps": steps}
