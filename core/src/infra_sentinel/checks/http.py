"""HTTP(S) check: status code, latency and (optionally) a text the body must contain.

With `capture`, named fields of a JSON response (`version`, `data.state`) are recorded in the result (`data.captured`)
and shown in the observation, for readiness requirements to assert on (S4).

Redirects are never followed (a 3xx is judged as a status like any other), so a check can never be redirected to a
host that is not on the allowlist. Proxies are never used (neither environment variables nor the macOS system proxy):
the check must measure the target itself. At most 64 KB of the body is read. TLS certificates are verified.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

from infra_sentinel.checks import CheckOutcome
from infra_sentinel.checks.reasons import plain_reason
from infra_sentinel.domain.states import CheckState

MAX_BODY = 64 * 1024
USER_AGENT = "infra-sentinel-check/1"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then raises HTTPError carrying the 3xx status


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
# Everything that means "no usable HTTP response": network errors, timeouts, malformed URLs and malformed responses.
FETCH_ERRORS: tuple[type[Exception], ...] = (OSError, ValueError, http.client.HTTPException)


def fetch(url: str, timeout_s: float, headers: Mapping[str, str] | None = None) -> tuple[int, bytes, float]:
    """GET without following redirects. Returns (status, first 64 KB of the body, latency in ms); raises one of
    FETCH_ERRORS when no usable HTTP response arrives."""
    if not url.startswith(("http://", "https://")):
        raise ValueError("only http(s) URLs")
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT, **(headers or {})})  # noqa: S310
    started = time.perf_counter()
    try:
        with _OPENER.open(request, timeout=timeout_s) as response:
            body = response.read(MAX_BODY)
            status = int(response.status)
    except urllib.error.HTTPError as e:
        body, status = e.read(MAX_BODY), int(e.code)
    return status, body, round((time.perf_counter() - started) * 1000, 1)


def capture_fields(body: bytes, fields: list[str]) -> dict[str, str]:
    """The requested fields of a JSON object body, as short strings. Missing fields (or a non-JSON body) are absent."""
    try:
        doc = json.loads(body)
    except ValueError:
        return {}
    out: dict[str, str] = {}
    for path in fields:
        value: Any = doc
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(value)
        out[path] = text.encode("ascii", "replace").decode("ascii")[:100]
    return out


def run(target: str, params: Mapping[str, Any], timeout_s: int) -> CheckOutcome:
    expected_status = list(params.get("expect_status", [200]))
    warn_ms = float(params.get("latency_warn_ms", 1000))
    contains = params.get("contains")
    expected = f"HTTP {'/'.join(map(str, expected_status))} within {warn_ms:g} ms" + (
        f" containing {contains!r}" if contains else ""
    )
    try:
        status, body, latency = fetch(target, timeout_s)
    except FETCH_ERRORS as e:
        return CheckOutcome(CheckState.FAIL, f"no response: {plain_reason(e)}"[:200], expected, error=type(e).__name__)
    observed = f"HTTP {status} in {latency:g} ms"
    data: dict[str, Any] = {"status": status}
    if params.get("capture"):
        captured = capture_fields(body, list(params["capture"]))
        data["captured"] = captured
        if captured:
            observed += "; " + ", ".join(f"{k}={v}" for k, v in captured.items())
    if status not in expected_status:
        return CheckOutcome(CheckState.FAIL, observed, expected, latency, data=data)
    if contains and contains.encode() not in body:
        return CheckOutcome(CheckState.FAIL, f"{observed}; expected text missing", expected, latency, data=data)
    outcome = CheckState.WARN if latency > warn_ms else CheckState.PASS
    return CheckOutcome(outcome, observed, expected, latency, data=data)
