"""DNS check: does a name resolve through this machine's resolver (and to the expected addresses, if given)."""

from __future__ import annotations

import socket
import time
from collections.abc import Mapping
from typing import Any

from infra_sentinel.checks import CheckOutcome
from infra_sentinel.domain.states import CheckState


def run(target: str, params: Mapping[str, Any], timeout_s: int) -> CheckOutcome:
    expected_addresses = set(params.get("expect_addresses", []))
    expected = f"resolves to {', '.join(sorted(expected_addresses))}" if expected_addresses else "resolves"
    started = time.perf_counter()
    try:
        # getaddrinfo has no timeout of its own; the scheduler enforces timeout_s around the whole run.
        infos = socket.getaddrinfo(target, None, proto=socket.IPPROTO_TCP)
    except OSError as e:
        return CheckOutcome(
            CheckState.FAIL, f"does not resolve: {e.strerror or type(e).__name__}", expected, error=type(e).__name__
        )
    latency = round((time.perf_counter() - started) * 1000, 1)
    addresses = sorted({str(info[4][0]) for info in infos})
    observed = f"{', '.join(addresses[:6])} in {latency:g} ms"
    if expected_addresses and not expected_addresses <= set(addresses):
        missing = ", ".join(sorted(expected_addresses - set(addresses)))
        return CheckOutcome(
            CheckState.FAIL, f"{observed}; missing {missing}", expected, latency, data={"addresses": addresses}
        )
    return CheckOutcome(CheckState.PASS, observed, expected, latency, data={"addresses": addresses})
