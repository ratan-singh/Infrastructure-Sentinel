"""Jenkins connector: reachability, API health, executors, queue and configured critical jobs.

Uses Jenkins' JSON API (`/api/json`, `/computer/api/json`, `/queue/api/json`, `/job/<name>/api/json`) with `tree=`
filters. Credentials (optional) come from a mode-600 file holding `user:api-token`; they are sent only to the
configured Jenkins URL and never appear in logs, results or errors.

Verdict, worst wins:
- FAIL: unreachable or non-2xx API, authentication refused, every executor offline, a critical job's last completed
  build FAILURE / ABORTED (or never built).
- WARN: Jenkins quieting down, stuck queue items, queue longer than `queue_warn`, a critical job UNSTABLE, its last
  success older than `max_success_age_h`, or a build running longer than `long_build_min`.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

from infra_sentinel.checks import CheckOutcome
from infra_sentinel.checks.http import FETCH_ERRORS, fetch
from infra_sentinel.checks.reasons import plain_reason
from infra_sentinel.domain.states import CheckState

ROOT_TREE = "mode,quietingDown,numExecutors"
COMPUTER_TREE = "busyExecutors,totalExecutors,computer[displayName,offline,temporarilyOffline]"
QUEUE_TREE = "items[id,stuck,blocked,buildable,inQueueSince,why,task[name]]"
JOB_TREE = (
    "lastBuild[number,result,building,timestamp,duration],lastCompletedBuild[number,result,timestamp],"
    "lastSuccessfulBuild[number,timestamp]"
)


class _Refused(Exception):
    def __init__(self, observed: str, error: str) -> None:
        super().__init__(observed)
        self.observed, self.error = observed, error


def _auth_header(credential_file: str | None) -> dict[str, str]:
    if not credential_file:
        return {}
    try:
        info = os.stat(credential_file)
        with open(credential_file, encoding="utf-8") as f:
            credential = f.read().strip()
    except OSError as e:
        raise _Refused(f"credential file unreadable ({e.strerror})", "CredentialFileError") from None
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise _Refused("credential file is readable by other users (chmod 600)", "CredentialFilePermissions")
    if ":" not in credential:
        raise _Refused("credential file must contain user:api-token", "CredentialFileFormat")
    return {"Authorization": "Basic " + base64.b64encode(credential.encode()).decode("ascii")}


def _get(base: str, path: str, tree: str, timeout_s: float, headers: Mapping[str, str]) -> tuple[Any, float]:
    url = f"{base}{path}?{urllib.parse.urlencode({'tree': tree})}"
    try:
        status, body, latency = fetch(url, timeout_s, headers)
    except FETCH_ERRORS as e:
        raise _Refused(f"no response from {path}: {plain_reason(e)}"[:200], type(e).__name__) from None
    if status in (401, 403):
        raise _Refused(f"authentication refused (HTTP {status})", "AuthenticationFailed")
    if not 200 <= status < 300:
        raise _Refused(f"{path} answered HTTP {status}", "HTTPError")
    try:
        return json.loads(body), latency
    except ValueError:
        raise _Refused(f"{path} did not return JSON (is this a Jenkins URL?)", "NotJenkins") from None


def _job_path(name: str) -> str:
    return "".join(f"/job/{urllib.parse.quote(part, safe='')}" for part in name.split("/"))


def run(target: str, params: Mapping[str, Any], timeout_s: int) -> CheckOutcome:
    base = target.rstrip("/")
    jobs = list(params.get("jobs", []))
    expected = "Jenkins reachable, executors online, queue moving" + (
        f", jobs {', '.join(jobs)} passing" if jobs else ""
    )
    now_ms = time.time() * 1000
    try:
        headers = _auth_header(params.get("credential_file"))
        root, latency = _get(base, "/api/json", ROOT_TREE, timeout_s, headers)
        computers, _ = _get(base, "/computer/api/json", COMPUTER_TREE, timeout_s, headers)
        queue, _ = _get(base, "/queue/api/json", QUEUE_TREE, timeout_s, headers)
        job_data = {name: _get(base, _job_path(name) + "/api/json", JOB_TREE, timeout_s, headers)[0] for name in jobs}
    except _Refused as refused:
        return CheckOutcome(CheckState.FAIL, refused.observed, expected, error=refused.error)

    fails: list[str] = []
    warns: list[str] = []
    nodes = computers.get("computer") or []
    online = [n for n in nodes if not n.get("offline")]
    total_exec, busy = int(computers.get("totalExecutors") or 0), int(computers.get("busyExecutors") or 0)
    if nodes and not online:
        fails.append("all build nodes offline")
    if root.get("quietingDown"):
        warns.append("Jenkins is quieting down (no new builds start)")
    items = queue.get("items") or []
    stuck = [i for i in items if i.get("stuck")]
    if stuck:
        warns.append(f"{len(stuck)} stuck queue item(s)")
    if len(items) > int(params.get("queue_warn", 10)):
        warns.append(f"queue of {len(items)}")

    job_summaries = {}
    for name, job in job_data.items():
        last_completed = job.get("lastCompletedBuild") or {}
        last_success = job.get("lastSuccessfulBuild") or {}
        last_build = job.get("lastBuild") or {}
        result = last_completed.get("result")
        job_summaries[name] = {
            "last_result": result,
            "last_completed": last_completed.get("number"),
            "last_success": last_success.get("number"),
            "building": bool(last_build.get("building")),
        }
        if result is None:
            fails.append(f"{name}: never completed a build")
        elif result in ("FAILURE", "ABORTED", "NOT_BUILT"):
            fails.append(f"{name}: last build #{last_completed.get('number')} {result}")
        elif result == "UNSTABLE":
            warns.append(f"{name}: last build #{last_completed.get('number')} UNSTABLE")
        age_h = params.get("max_success_age_h")
        if age_h and last_success.get("timestamp") and (now_ms - last_success["timestamp"]) / 3.6e6 > age_h:
            warns.append(f"{name}: no success for over {age_h} h")
        if last_build.get("building") and last_build.get("timestamp"):
            running_min = (now_ms - last_build["timestamp"]) / 60000
            if running_min > int(params.get("long_build_min", 180)):
                warns.append(f"{name}: build #{last_build.get('number')} running for {int(running_min)} min")

    data = {
        "executors_total": total_exec,
        "executors_busy": busy,
        "nodes_online": len(online),
        "nodes": len(nodes),
        "queue": len(items),
        "queue_stuck": len(stuck),
        "quieting_down": bool(root.get("quietingDown")),
        "jobs": job_summaries,
    }
    headline = f"{busy}/{total_exec} executors busy, {len(online)}/{len(nodes)} nodes online, queue {len(items)}"
    if fails:
        return CheckOutcome(CheckState.FAIL, "; ".join(fails)[:300], expected, latency, data=data)
    if warns:
        return CheckOutcome(CheckState.WARN, "; ".join(warns)[:300], expected, latency, data=data)
    return CheckOutcome(CheckState.PASS, headline, expected, latency, data=data)
