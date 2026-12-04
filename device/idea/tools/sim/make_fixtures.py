#!/usr/bin/env python3
"""Write the synthetic replies behind the console's screens into fixtures/<variant>/.

Each variant (healthy, warnings, critical) already has summary.json and systems.json;
this adds what the other screens fetch, shaped exactly as Sentinel's console endpoints
answer (sentinel/core/src/infra_sentinel/api/console.py, api-v1.md):

    incidents.json                 GET /api/v1/device/incidents
    incident-<id>.json             GET /api/v1/device/incidents/{id}
    system-host-<id>.json          GET /api/v1/device/systems/host/{id}
    system-service-<id>.json       GET /api/v1/device/systems/service/{id}
    readiness.json                 GET /api/v1/device/readiness

Names are made up (lab-server-3, ci-api, ...); values are deterministic. The critical
variant carries the data behind the owner-approved renders (03-host, 05-incident).

    python tools/sim/make_fixtures.py          # rewrite the files
    python tools/sim/make_fixtures.py --check  # fail if any is stale
"""

from __future__ import annotations

import argparse
import json
import sys
import zlib
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
VARIANTS = ("healthy", "warnings", "critical")
LEVEL = {"DEGRADED": "warn", "CRITICAL": "crit", "OFFLINE": "crit"}
WORD = {"HEALTHY": "UP", "DEGRADED": "WARN", "CRITICAL": "DOWN", "OFFLINE": "DOWN", "UNKNOWN": "NO DATA"}


def seed(text: str) -> int:
    return zlib.crc32(text.encode("ascii"))


def wave(key: str, base: int, spread: int, n: int = 30) -> list[int]:
    s = seed(key)
    out = []
    for i in range(n):
        s = (s * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(max(0, base + (s % (2 * spread + 1)) - spread))
    return out


# Hosts -------------------------------------------------------------------------------------------

SPECIAL_HOSTS = {
    # The host like the approved host render with temperature and swap.
    ("critical", "host_1a2b0002"): {
        "tiles": [
            ("CPU", 16, "8 cores", "ok"),
            ("RAM", 78, "5.9/7.5 GiB", "ok"),
            ("DISK", 72, "343/468 GiB", "ok"),
            ("TEMP", 90, "warns at 90 C", "warn"),
        ],
        "reasons": [
            ("temperature 90 C (expected < 87 C to clear)", "warn"),
            ("swap 99.4% (expected < 95% to clear)", "crit"),
        ],
        "since": "1 d 1 h",
        "kernel_level": "ok",
    },
    ("warnings", "host_1a2b0005"): {
        "tiles": [
            ("CPU", 7, "8 cores", "ok"),
            ("RAM", 52, "8.3/16 GiB", "ok"),
            ("DISK", 91, "425/468 GiB", "warn"),
            ("SWAP", 3, "", "ok"),
        ],
        "reasons": [("disk:/ 91% (expected < 90% to clear)", "warn")],
        "since": "42 min",
        "kernel_level": "ok",
    },
    ("warnings", "host_1a2b0004"): {
        "tiles": [
            ("CPU", 12, "4 cores", "ok"),
            ("RAM", 71, "2.7/3.8 GiB", "ok"),
            ("DISK", 38, "11/29 GiB", "ok"),
            ("TEMP", 61, "warns at 80 C", "ok"),
        ],
        "reasons": [("swap 80.1% (expected < 75% to clear)", "warn")],
        "since": "18 min",
        "kernel_level": "warn",
    },
}


def host_detail(variant: str, item: dict) -> dict:
    special = SPECIAL_HOSTS.get((variant, item["id"]), {})
    s = seed(item["id"])
    cpu, mem, disk = 2 + s % 9, 40 + s % 35, 30 + s % 40
    tiles = special.get(
        "tiles",
        [
            ("CPU", cpu, f"{4 + (s % 3) * 4} cores", "ok"),
            ("RAM", mem, f"{mem * 16 // 100}/16 GiB", "ok"),
            ("DISK", disk, f"{disk * 468 // 100}/468 GiB", "ok"),
            ("TEMP", 45 + s % 15, "warns at 90 C", "ok"),
        ],
    )
    live = item["state"] not in ("OFFLINE", "UNKNOWN")
    level_of = (lambda lv: lv) if live else (lambda lv: "none")
    since = special.get("since", f"{1 + s % 6} d {s % 23} h")
    rows = [
        {"t": "Containers", "v": f"{4 + s % 3}/{4 + s % 3} running", "l": level_of("ok")},
        {"t": "Services", "v": "3/3 running", "l": level_of("ok")},
        {"t": "Serial devices", "v": f"{s % 4} attached", "l": level_of("ok")},
        {"t": "USB devices", "v": f"{2 + s % 5} attached", "l": level_of("ok")},
        {"t": "Clock", "v": "synced, +0 s", "l": level_of("ok")},
        {
            "t": "Kernel",
            "v": "no problems" if special.get("kernel_level", "ok") == "ok" else "warning since boot",
            "l": level_of(special.get("kernel_level", "ok")),
        },
        {"t": "Network", "v": f"in {1 + s % 9}.{s % 10} KB/s, out {s % 5}.{s % 7} KB/s", "l": level_of("ok")},
    ]
    facts = [
        ["Last report", item.get("seen", "never")],
        ["Load", f"0.{10 + s % 80:02d} 0.{20 + s % 70:02d} 0.{30 + s % 60:02d}"],
        ["Uptime", f"{1 + s % 40}d {s % 24}h"],
        ["Agent", f"0.5.1 on {item['name']}"],
        ["Kernel", "6.8.0-generic"],
        ["Processes", str(180 + s % 200)],
    ]
    reasons = [{"t": t, "l": lv} for t, lv in special.get("reasons", [])]
    if not reasons and item["state"] != "HEALTHY":
        reasons = [{"t": f"{item['line']} (expected less to clear)", "l": LEVEL.get(item["state"], "warn")}]
    return {
        "v": 1,
        "kind": "host",
        "id": item["id"],
        "name": item["name"],
        "state": item["state"],
        "lines": [
            f"State: {item['state']} since {since} ago",
            f"Last report: {item.get('seen', 'never')}",
            f"Role: {item.get('sub', 'Lab test host')}",
        ],
        "sub": f"{item.get('sub', 'Lab test host')} - {item['name']} - Ubuntu 22.04",
        "tiles": [
            {"k": k, "v": v, "t": f"{v} C" if k == "TEMP" else f"{v}%", "s": sub, "l": level_of(lv)}
            for k, v, sub, lv in tiles
        ],
        "rows": rows,
        "facts": facts,
        "reasons": reasons,
        "series": {
            "cpu": wave(item["id"] + "cpu", tiles[0][1], 3),
            "mem": wave(item["id"] + "mem", tiles[1][1], 2),
            "temp": wave(item["id"] + "temp", 50, 4),
        },
    }


# Services ----------------------------------------------------------------------------------------


def service_detail(item: dict) -> dict:
    s = seed(item["id"])
    lat = item.get("lat") or 1
    bad = item["state"] != "HEALTHY"
    strip = "".join("W" if bad and i >= 20 else "P" for i in range(24))
    is_ping = item.get("type") == "ping"
    target = f"10.0.0.{10 + s % 40}" if is_ping else f"http://10.0.0.{10 + s % 40}:8080/health"
    facts = [["Target", target], ["Every", "30 s, timeout 5 s"]]
    if item["name"].endswith("-web-api"):
        facts.append(["version", "v3.2.0"])
    return {
        "v": 1,
        "kind": "service",
        "id": item["id"],
        "name": item["name"],
        "state": item["state"],
        "lines": [f"State: {item['state']} since {1 + s % 9} h {s % 59} min ago", f"{item.get('type')} {target}"],
        "word": WORD.get(item["state"], item["state"]),
        "type": item.get("type", "http"),
        "lat": lat,
        "avg": lat + (1 if not bad else 40),
        "max": lat * 2 + 3,
        "pct": 100,
        "runs": 30,
        "strip": strip,
        "obs": item["line"],
        "exp": "3/3 replies" if is_ping else "HTTP 200 within 1000 ms",
        "seen": item.get("seen", "never"),
        "facts": facts,
        "series": {"lat": wave(item["id"] + "lat", lat, max(1, lat // 5))},
    }


# Incidents ---------------------------------------------------------------------------------------

INCIDENTS = {
    "critical": [
        {
            "id": "inc_7e8f9a01",
            "title": "lab-server-3 CRITICAL",
            "severity": "CRITICAL",
            "status": "ACTIVE",
            "ack": True,
            "when": "for 1 d 2 h",
            "resource": ("lab-server-3", "host"),
            "summary": "temperature 90 C (expected < 87 C to clear); swap 99.4% (expected < 95% to clear)",
            "ack_by": "device:lab-board",
            "ack_ago": "2 h 27 min",
            "timeline": [
                ("2 h 27 min", "acknowledged"),
                ("1 d 1 h", "retitled"),
                ("1 d 1 h", "escalated"),
                ("1 d 2 h", "opened"),
            ],
            "fix": "Fix: free memory or add swap - try: free -h; ps aux --sort=-%mem | head",
            "evidence": [
                "Likely cause: the host is overloaded (memory and temperature)",
                "! temperature 90 C (expected < 87 C)",
                "! swap 99.4% (expected < 95%)",
            ],
        },
        {
            "id": "inc_7e8f9a02",
            "title": "build-mac-1-ping failing",
            "severity": "CRITICAL",
            "status": "RESOLVED",
            "ack": False,
            "when": "resolved 5 min ago",
            "resource": ("build-mac-1-ping", "check"),
            "summary": "0/3 replies (expected 3/3 replies)",
        },
        {
            "id": "inc_7e8f9a03",
            "title": "build-mac-1-ping failing",
            "severity": "CRITICAL",
            "status": "RESOLVED",
            "ack": True,
            "when": "resolved 47 min ago",
            "resource": ("build-mac-1-ping", "check"),
            "summary": "0/3 replies (expected 3/3 replies)",
        },
        {
            "id": "inc_7e8f9a04",
            "title": "ci-api degraded",
            "severity": "WARNING",
            "status": "RESOLVED",
            "ack": False,
            "when": "resolved 2 h 23 min ago",
            "resource": ("ci-api", "check"),
            "summary": "HTTP 200 in 1450 ms (expected within 1000 ms)",
        },
    ],
    "warnings": [
        {
            "id": "inc_0b1c2d01",
            "title": "build-mac-1 degraded",
            "severity": "WARNING",
            "status": "ACTIVE",
            "ack": False,
            "when": "for 42 min",
            "resource": ("build-mac-1", "host"),
            "summary": "disk:/ 91% (expected < 90% to clear)",
            "timeline": [("42 min", "opened")],
            "fix": "Fix: free disk space - try: du -xh / --max-depth=2 | sort -h | tail",
            "evidence": ["! disk:/ 91% used (expected < 90%)"],
        },
        {
            "id": "inc_0b1c2d02",
            "title": "lab-pi-2 degraded",
            "severity": "WARNING",
            "status": "ACTIVE",
            "ack": False,
            "when": "for 18 min",
            "resource": ("lab-pi-2", "host"),
            "summary": "swap 80.1% (expected < 75% to clear)",
            "timeline": [("18 min", "opened")],
            "evidence": ["! swap 80.1% (expected < 75%)"],
        },
        {
            "id": "inc_0b1c2d03",
            "title": "ci-api degraded",
            "severity": "WARNING",
            "status": "ACTIVE",
            "ack": True,
            "when": "for 9 min",
            "resource": ("ci-api", "check"),
            "ack_by": "admin",
            "ack_ago": "3 min",
            "summary": "HTTP 200 in 1450 ms (expected within 1000 ms)",
            "timeline": [("3 min", "acknowledged"), ("9 min", "opened")],
            "ai": {
                "t": "ci-api answers but slowly since the last deploy; the host is idle, so the service itself is "
                "the likely cause. Check its recent logs before restarting it.",
                "older": False,
                "when": "2 min ago",
            },
            "evidence": ["! HTTP 200 in 1450 ms (expected within 1000 ms)"],
        },
        {
            "id": "inc_0b1c2d04",
            "title": "lab-pi-1-runner failing",
            "severity": "CRITICAL",
            "status": "RESOLVED",
            "ack": True,
            "when": "resolved 1 h 4 min ago",
            "resource": ("lab-pi-1-runner", "check"),
            "summary": "connection refused (expected HTTP 200)",
        },
    ],
    "healthy": [
        {
            "id": "inc_5a6b7c01",
            "title": "lab-pi-2-ping failing",
            "severity": "CRITICAL",
            "status": "RESOLVED",
            "ack": True,
            "when": "resolved 3 h 10 min ago",
            "resource": ("lab-pi-2-ping", "check"),
            "summary": "0/3 replies (expected 3/3 replies)",
        },
        {
            "id": "inc_5a6b7c02",
            "title": "artifact-store degraded",
            "severity": "WARNING",
            "status": "RESOLVED",
            "ack": False,
            "when": "resolved 1 d 2 h ago",
            "resource": ("artifact-store", "check"),
            "summary": "HTTP 200 in 1210 ms (expected within 1000 ms)",
        },
    ],
}


def incident_item(i: dict) -> dict:
    return {k: i[k] for k in ("id", "title", "severity", "status", "ack", "when", "summary")}


def incident_detail(i: dict) -> dict:
    active = i["status"] == "ACTIVE"
    lines = [
        f"Severity: {i['severity']}",
        f"Status: {i['status']} ({i['when']})",
        f"Began: {i['when'].replace('for ', '')} ago" if active else "Began: 1 d ago",
        f"Now: {'CRITICAL' if i['severity'] == 'CRITICAL' and active else 'HEALTHY' if not active else 'DEGRADED'}",
        f"Resource: {i['resource'][0]} ({i['resource'][1]})",
    ]
    if i.get("ack_by"):
        lines.append(f"Acknowledged {i['ack_ago']} ago by {i['ack_by']}: acknowledged on the board")
    elif active:
        lines.append("Not acknowledged")
    if not active:
        lines.append("Resolution: recovered")
    lines += i.get("evidence", [f"! {i['summary']}"])
    if i.get("fix"):
        lines.append(i["fix"])
    lines.append("Timeline:")
    for when, what in i.get(
        "timeline", [("1 d", "opened"), (i["when"].replace("resolved ", "").replace(" ago", ""), "resolved")]
    ):
        lines.append(f"  {when} ago: {what}")
    return {
        "v": 1,
        "id": i["id"],
        "title": i["title"],
        "severity": i["severity"],
        "status": i["status"],
        "summary": i["summary"],
        "can_ack": active and not i.get("ack_by") and not i["ack"],
        "when": i["when"],
        "ack_by": i.get("ack_by") if i["ack"] else None,
        "ai": i.get("ai"),
        "lines": lines[:18],
    }


# Readiness ---------------------------------------------------------------------------------------


def profile(name: str, title: str, verdict: str, when: str, lines: list[tuple[str, str, str | None]]) -> dict:
    counts = {"pass": 0, "warn": 0, "fail": 0, "unknown": 0}
    for state, _, _ in lines:
        counts[state.lower() if state.lower() in counts else "unknown"] += 1
    out = {"name": name, "title": title, "verdict": verdict, "when": when, "lines": [], "counts": counts}
    for state, text, fix in lines:
        line = {"state": state, "text": text}
        if fix and state != "PASS":
            line["fix"] = fix
        out["lines"].append(line)
    return out


def host_profile(name: str, verdict: str = "READY") -> dict:
    lines = [
        ("PASS", "reachable: 3/3 replies, average 0.368 ms", None),
        ("PASS", "agent-and-resources: memory 41.7%; disk / 37.2% used; disk / 261.2 GB free", None),
        ("PASS", "docker: docker running", None),
        ("PASS", "time-sync: synchronised, offset +0 s", None),
    ]
    if verdict == "READY_WITH_WARNINGS":
        lines[1] = ("WARN", "agent-and-resources: memory 71.7%; swap 80.1% (optional)", "free memory on the host")
    return profile(name, f"{name} ready for tests", verdict, f"{2 + seed(name) % 5} min ago", lines)


def readiness(variant: str) -> dict:
    nightly = profile(
        "nightly-lab-pi-1",
        "Nightly tests on lab-pi-1",
        "READY",
        "3 min ago",
        [
            ("PASS", "reachable: 3/3 replies, average 0.6 ms", None),
            ("PASS", "web-api: HTTP 200 in 14.2 ms; version v3.2.0", None),
            ("PASS", "runner: state idle", None),
            ("PASS", "containers: 4/4 running", None),
            ("PASS", "time-sync: synchronised", None),
            ("PASS", "devices: 2 serial devices attached", None),
            ("PASS", "agent-and-resources: memory 41%; disk / 37% used", None),
        ],
    )
    items = {
        "healthy": [
            host_profile("lab-server-1"),
            nightly,
            host_profile("lab-server-2"),
            host_profile("test-rig-4"),
            host_profile("build-mac-1"),
        ],
        "warnings": [
            host_profile("lab-pi-2", "READY_WITH_WARNINGS"),
            host_profile("build-mac-1", "READY_WITH_WARNINGS"),
            nightly,
            host_profile("lab-server-1"),
            host_profile("test-rig-4"),
        ],
        "critical": [
            host_profile("lab-server-2", "READY_WITH_WARNINGS"),
            nightly,
            host_profile("lab-server-1"),
            host_profile("test-rig-4"),
            host_profile("build-mac-1"),
        ],
    }[variant]
    return {"v": 1, "items": items}


# Writing -----------------------------------------------------------------------------------------


def outputs() -> dict[Path, str]:
    files: dict[Path, str] = {}

    def put(variant: str, name: str, body: dict) -> None:
        files[FIXTURES / variant / name] = json.dumps(body, indent=1) + "\n"

    for variant in VARIANTS:
        systems = json.loads((FIXTURES / variant / "systems.json").read_text(encoding="ascii"))
        for item in systems["items"]:
            if item["kind"] == "host":
                put(variant, f"system-host-{item['id']}.json", host_detail(variant, item))
            else:
                put(variant, f"system-service-{item['id']}.json", service_detail(item))
        incidents = INCIDENTS[variant]
        put(
            variant,
            "incidents.json",
            {
                "v": 1,
                "active": sum(i["status"] == "ACTIVE" for i in incidents),
                "items": [incident_item(i) for i in incidents],
            },
        )
        for i in incidents:
            put(variant, f"incident-{i['id']}.json", incident_detail(i))
        put(variant, "readiness.json", readiness(variant))
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if a file is stale")
    args = parser.parse_args()
    files = outputs()
    stale = [p for p, text in files.items() if not p.is_file() or p.read_text(encoding="ascii") != text]
    if args.check:
        for path in stale:
            print(f"{path} is stale: run python {Path(__file__).name}", file=sys.stderr)
        return 1 if stale else 0
    for path in stale:
        path.write_text(files[path], encoding="ascii")
    print(f"{len(files)} fixtures, {len(stale)} written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
