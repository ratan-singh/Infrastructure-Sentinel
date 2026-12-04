"""TCP check: can a connection be opened to host:port, and how long does it take. Nothing is sent."""

from __future__ import annotations

import socket
import time
from collections.abc import Mapping
from typing import Any

from infra_sentinel.checks import CheckOutcome, split_host_port
from infra_sentinel.checks.reasons import plain_reason
from infra_sentinel.domain.states import CheckState


def run(target: str, params: Mapping[str, Any], timeout_s: int) -> CheckOutcome:
    host, port = split_host_port(target)
    warn_ms = float(params.get("latency_warn_ms", 500))
    expected = f"connection to port {port} within {warn_ms:g} ms"
    started = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            latency = round((time.perf_counter() - started) * 1000, 1)
    except OSError as e:
        return CheckOutcome(CheckState.FAIL, f"connection failed: {plain_reason(e)}", expected, error=type(e).__name__)
    outcome = CheckState.WARN if latency > warn_ms else CheckState.PASS
    return CheckOutcome(outcome, f"connected in {latency:g} ms", expected, latency)
