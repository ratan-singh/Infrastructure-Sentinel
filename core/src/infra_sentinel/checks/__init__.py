"""Service checks (S2; ADR-0010): HTTP(S), TCP, DNS, ping and Jenkins, behind one interface.

Every check run returns a `CheckOutcome` (PASS / WARN / FAIL / UNKNOWN, with what was observed and what was expected).
Targets must be on the allowlist (`SENTINEL_CHECK_ALLOWLIST`), checked when a check is added and again before every
run, so Sentinel can never be pointed at arbitrary addresses (SSRF). Runners never raise for target failures; the
scheduler still isolates them (timeouts, exceptions) so one check can never stop another.
"""

from __future__ import annotations

import ipaddress
import re
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from infra_sentinel.domain.states import CheckState

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
HOSTNAME_RE = re.compile(rf"(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*")
KINDS = ("http", "tcp", "dns", "ping", "jenkins")


class CheckConfigError(ValueError):
    """A check definition that must not be stored or run (bad target, not allowlisted, bad parameters)."""


@dataclass(frozen=True)
class CheckOutcome:
    outcome: CheckState
    observed: str
    expected: str
    latency_ms: float | None = None
    error: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


Runner = Callable[[str, Mapping[str, Any], int], CheckOutcome]


# --- Allowlist ------------------------------------------------------------------------------------------------------


class Allowlist:
    """Addresses (IP or CIDR) and exact host names that checks may target. Host names are matched literally (they are
    not resolved to decide), so allowing a name is an explicit decision to trust whatever it resolves to."""

    def __init__(self, entries: Sequence[str]) -> None:
        self.networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        self.names: set[str] = set()
        for raw in entries:
            entry = raw.strip()
            if not entry:
                continue
            try:
                self.networks.append(ipaddress.ip_network(entry, strict=False))
                continue
            except ValueError:
                pass
            if not HOSTNAME_RE.fullmatch(entry):
                raise CheckConfigError(f"allowlist entry {entry!r} is not an IP address, CIDR range or host name")
            self.names.add(entry.lower().rstrip("."))

    def permits(self, host: str) -> bool:
        try:
            address = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            return host.lower().rstrip(".") in self.names
        return any(address in net for net in self.networks)

    def describe(self) -> str:
        return ", ".join([str(n) for n in self.networks] + sorted(self.names)) or "(empty)"


def target_host(kind: str, target: str) -> str:
    """The host a check would contact, parsed strictly per kind. Raises CheckConfigError for malformed targets."""
    if kind in ("http", "jenkins"):
        url = urllib.parse.urlsplit(target)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise CheckConfigError("target must be an http:// or https:// URL")
        if url.username or url.password:
            raise CheckConfigError("credentials do not belong in the URL (use credential_file for Jenkins)")
        if url.fragment:
            raise CheckConfigError("target URL must not contain a fragment")
        return url.hostname
    if kind == "tcp":
        return split_host_port(target)[0]
    if kind in ("dns", "ping"):
        _check_host_literal(target)
        return target
    raise CheckConfigError(f"unknown check kind {kind!r}; expected one of {', '.join(KINDS)}")


def split_host_port(target: str) -> tuple[str, int]:
    match = re.fullmatch(r"\[([0-9A-Fa-f:.]+)\]:(\d{1,5})|([^:\[\]]+):(\d{1,5})", target)
    if not match:
        raise CheckConfigError("target must be host:port (IPv6 as [address]:port)")
    host = match.group(1) or match.group(3)
    port = int(match.group(2) or match.group(4))
    if not 1 <= port <= 65535:
        raise CheckConfigError("port must be between 1 and 65535")
    _check_host_literal(host)
    return host, port


def _check_host_literal(host: str) -> None:
    """An IP address or a host name: never anything a command line could read as an option."""
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass
    if not HOSTNAME_RE.fullmatch(host):
        raise CheckConfigError(f"{host!r} is not an IP address or host name")


def ensure_allowed(kind: str, target: str, allowlist: Allowlist) -> str:
    host = target_host(kind, target)
    if not allowlist.permits(host):
        raise CheckConfigError(f"{host} is not on SENTINEL_CHECK_ALLOWLIST ({allowlist.describe()})")
    return host


# --- Parameters -----------------------------------------------------------------------------------------------------


def _int(params: Mapping[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise CheckConfigError(f"{key} must be an integer between {lo} and {hi}")
    return value


def normalize_params(kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and complete a check's parameters (unknown keys are refused)."""
    allowed: dict[str, set[str]] = {
        "http": {"expect_status", "latency_warn_ms", "contains", "capture"},
        "tcp": {"latency_warn_ms"},
        "dns": {"expect_addresses"},
        "ping": {"count", "latency_warn_ms"},
        "jenkins": {"credential_file", "jobs", "queue_warn", "max_success_age_h", "long_build_min"},
    }
    if kind not in allowed:
        raise CheckConfigError(f"unknown check kind {kind!r}; expected one of {', '.join(KINDS)}")
    unknown = set(params) - allowed[kind]
    if unknown:
        raise CheckConfigError(f"unknown parameters for {kind}: {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    if kind == "http":
        statuses = params.get("expect_status", [200])
        if (
            not isinstance(statuses, list)
            or not statuses
            or not all(isinstance(s, int) and not isinstance(s, bool) and 100 <= s <= 599 for s in statuses)
        ):
            raise CheckConfigError("expect_status must be a list of HTTP status codes")
        out["expect_status"] = sorted(set(statuses))
        out["latency_warn_ms"] = _int(params, "latency_warn_ms", 1000, 1, 60000)
        contains = params.get("contains")
        if contains is not None and (not isinstance(contains, str) or not 1 <= len(contains) <= 200):
            raise CheckConfigError("contains must be 1-200 characters")
        if contains is not None:
            out["contains"] = contains
        capture = params.get("capture")
        if capture is not None:
            if (
                not isinstance(capture, list)
                or not 1 <= len(capture) <= 5
                or not all(
                    isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}(\.[A-Za-z0-9_-]{1,40}){0,3}", c)
                    for c in capture
                )
            ):
                raise CheckConfigError("capture must be 1-5 JSON field paths such as version or data.state")
            out["capture"] = list(dict.fromkeys(capture))
    elif kind == "tcp":
        out["latency_warn_ms"] = _int(params, "latency_warn_ms", 500, 1, 60000)
    elif kind == "dns":
        expected = params.get("expect_addresses", [])
        try:
            out["expect_addresses"] = sorted({str(ipaddress.ip_address(a)) for a in expected})
        except (TypeError, ValueError):
            raise CheckConfigError("expect_addresses must be a list of IP addresses") from None
    elif kind == "ping":
        out["count"] = _int(params, "count", 3, 1, 10)
        out["latency_warn_ms"] = _int(params, "latency_warn_ms", 200, 1, 10000)
    elif kind == "jenkins":
        jobs = params.get("jobs", [])
        if not isinstance(jobs, list) or not all(
            isinstance(j, str) and re.fullmatch(r"[\w.\- /]{1,200}", j) for j in jobs
        ):
            raise CheckConfigError("jobs must be a list of Jenkins job names (folders as a/b)")
        out["jobs"] = jobs
        cred = params.get("credential_file")
        if cred is not None and (not isinstance(cred, str) or not cred.startswith("/")):
            raise CheckConfigError("credential_file must be an absolute path")
        if cred is not None:
            out["credential_file"] = cred
        out["queue_warn"] = _int(params, "queue_warn", 10, 1, 10000)
        out["long_build_min"] = _int(params, "long_build_min", 180, 1, 10080)
        age = params.get("max_success_age_h")
        if age is not None:
            out["max_success_age_h"] = _int(params, "max_success_age_h", 48, 1, 8760)
    return out


def runner(kind: str) -> Runner:
    from infra_sentinel.checks import dns, http, jenkins, ping, tcp

    runners: dict[str, Runner] = {
        "http": http.run,
        "tcp": tcp.run,
        "dns": dns.run,
        "ping": ping.run,
        "jenkins": jenkins.run,
    }
    return runners[kind]
