"""ICMP check through the system `ping` (raw sockets need root; the setuid ping does not).

This is the only module in the core that starts a process (enforced by tests/test_boundaries.py): a fixed program
path, a fixed argument list built from validated values, no shell. The host has already passed the allowlist and a
strict IP-or-host-name check, so it can never be read as an option.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from typing import Any

from infra_sentinel.checks import CheckOutcome, _check_host_literal
from infra_sentinel.domain.states import CheckState

_SUMMARY_RE = re.compile(r"(\d+) packets transmitted, (\d+) (?:packets )?received")
_RTT_RE = re.compile(r"= [\d.]+/([\d.]+)/[\d.]+")


def ping_argv(host: str, count: int, timeout_s: int) -> list[str]:
    _check_host_literal(host)
    if host.startswith("-"):
        raise ValueError("refusing an option-like host")
    program = "/sbin/ping" if sys.platform == "darwin" else (shutil.which("ping") or "/bin/ping")
    # macOS: -t is the overall timeout; Linux (iputils): -w is the overall deadline. -n: no reverse lookups.
    deadline = ["-t", str(timeout_s)] if sys.platform == "darwin" else ["-w", str(timeout_s)]
    return [program, "-n", "-q", "-c", str(count), *deadline, "--", host]


def parse(output: str) -> tuple[int, int, float | None]:
    """(transmitted, received, average round-trip ms or None)."""
    summary = _SUMMARY_RE.search(output)
    if not summary:
        raise ValueError("unrecognised ping output")
    rtt = _RTT_RE.search(output)
    return int(summary.group(1)), int(summary.group(2)), float(rtt.group(1)) if rtt else None


def run(target: str, params: Mapping[str, Any], timeout_s: int) -> CheckOutcome:
    count = int(params.get("count", 3))
    warn_ms = float(params.get("latency_warn_ms", 200))
    expected = f"{count} replies, average below {warn_ms:g} ms"
    try:
        argv = ping_argv(target, count, timeout_s)
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s + 2, check=False)  # noqa: S603
        sent, received, average = parse(done.stdout)
    except subprocess.TimeoutExpired:
        return CheckOutcome(CheckState.FAIL, "no reply within the timeout", expected, error="TimeoutExpired")
    except (OSError, ValueError) as e:
        return CheckOutcome(CheckState.UNKNOWN, f"ping could not run: {e}"[:200], expected, error=type(e).__name__)
    loss = round(100.0 * (sent - received) / sent, 1) if sent else 100.0
    data = {"sent": sent, "received": received, "loss_pct": loss, "avg_ms": average}
    if received == 0:
        return CheckOutcome(CheckState.FAIL, f"no replies ({sent} sent)", expected, data=data)
    observed = f"{received}/{sent} replies, average {average:g} ms" if average is not None else f"{received}/{sent}"
    if received < sent or (average is not None and average > warn_ms):
        return CheckOutcome(CheckState.WARN, observed, expected, average, data=data)
    return CheckOutcome(CheckState.PASS, observed, expected, average, data=data)
