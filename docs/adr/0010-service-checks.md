# ADR-0010: Service checks and the Jenkins connector

- Status: Accepted (S2, 2026-11-24).

## Context

S2 adds active checks: Sentinel itself contacts services (HTTP, TCP, DNS, ICMP ping, the Jenkins API) instead of
only receiving agent reports. This is the first time the core reaches the network or starts a process, so it brings
an SSRF risk (a check pointed at an arbitrary address) and a robustness risk (a hung check stalling monitoring).

## Decision

**One interface.** A runner is `run(target, params, timeout_s) -> CheckOutcome`, where the outcome is PASS / WARN /
FAIL / UNKNOWN plus what was observed, what was expected, the latency and a small `data` object. Runners turn target
failures into FAIL and never raise for them. Outcome to state: PASS → HEALTHY, WARN → DEGRADED, FAIL → CRITICAL,
UNKNOWN → UNKNOWN. A check with no result for 3 intervals, or one that was just enabled, is UNKNOWN (ADR-0006: missing
evidence is never healthy).

**Allowlist (SSRF guard).** `SENTINEL_CHECK_ALLOWLIST` lists the IP addresses, CIDR ranges and exact host names checks
may target; the default is loopback only. A target is parsed strictly per kind (URL with an http/https scheme and no
credentials or fragment; `host:port`; a bare IP or host name) and its host must be on the list. This is checked when a
check is added (`sentinel check add` refuses) **and again before every run** (a narrowed allowlist takes effect
without deleting checks; the run is recorded as UNKNOWN `NotAllowlisted` and nothing is contacted). Alternate address
spellings (`2130706433`, `0x7f.0.0.1`, `127.1`) are host names, not addresses, so they match nothing unless listed
literally. Host names are matched literally, not resolved: listing a name is an explicit decision to trust it.

**No hidden hops.** HTTP checks never follow redirects (a 3xx is judged as a status), never use a proxy (environment
variables and the macOS system proxy are ignored), verify TLS certificates and read at most 64 KB.

**Process execution.** Ping uses the system `ping` (raw ICMP sockets need root; the setuid `ping` does not), with a
fixed program path and argument list built from validated values, `--` before the host and no shell. It is the only
place the core starts a process. `tests/test_boundaries.py` pins which module may import which network or process
module: `checks/http.py` (urllib, http.client), `checks/tcp.py` and `checks/dns.py` (socket), `checks/ping.py`
(subprocess). Nothing else in the core may.

**Non-blocking execution.** The scheduler tick submits due checks to a bounded thread pool (`SENTINEL_CHECK_CONCURRENCY`,
default 8) and collects finished ones on later ticks, so a slow check never delays host evaluation. A check running
longer than its timeout plus 5 s is recorded as UNKNOWN `Timeout` and abandoned; it is not resubmitted while its old
thread is still running, so a hung target cannot pile up threads. A runner exception is recorded as UNKNOWN, never as
a pass. Every result and state change is stored (`check_results`, `check_events`; same retention as host data).

**Jenkins connector.** A `jenkins` check reads the JSON API (`/api/json`, `/computer/api/json`, `/queue/api/json`,
`/job/<name>/api/json`, each with a `tree=` filter) and reports reachability, executors, nodes, queue and the
configured critical jobs. FAIL: unreachable, authentication refused, all nodes offline, a critical job whose last
completed build failed, was aborted or never ran. WARN: quieting down, stuck queue items, a long queue, an unstable
job, no success for `max_success_age_h`, a build running longer than `long_build_min`. Credentials are optional and
live in a mode-600 file holding `user:api-token` (checked when the check is added and at every run); the API and
dashboard never show where the file is, and the credential never appears in results, logs or errors.

**Configuration through the CLI** (`sentinel check add|list|run|disable|enable|remove`) and, since S5, the admin API
and dashboard (ADR-0013). Either way the server enforces the allowlist, which only the settings file can change: an
admin token can add checks, but never toward an address the settings file does not list.

## Consequences

- Sentinel can only reach what the settings file lists. A deployment lists only the hosts and services it is meant to
  watch (for example the board and the lab's test hosts); anything else is never contacted.
- Ping latency includes process start-up (a few ms). DNS uses the host resolver, so its timeout is enforced by the
  runner (abandon), not by the lookup itself.
- A Jenkins check needs the server's URL and, if it requires authentication, credentials in a mode-600 file
  (decision D-S8).
