# ADR-0020: macOS hosts (Node Agent 0.4)

- Status: Accepted (2026-11-25; to monitor Macs that run test suites). Extends ADR-0005: the agent protocol is
  unchanged.

## Context

The Node Agent was Linux-only: it reads `/proc` and `/sys` and, by design, runs no commands. A Mac has neither, and
macOS offers no unprivileged system call for some of what the agent reports (interface and disk counters, launchd
service state, the USB identity of a serial port). Macs that run test suites have the Command Line Tools, hence
Python 3.9, the agent's minimum.

## Decision

**One agent, two collectors.** `sentinel_agent.py` picks `MacCollector` on macOS. It reports the same metrics under
the same names, so Sentinel's rules, incidents, readiness, forecasts, the dashboard and the board work unchanged.

**Kernel first, then five fixed read-only tools.** CPU (Mach `HOST_CPU_LOAD_INFO` ticks; the 32-bit counters wrap,
deltas are taken modulo 2^32), memory, swap, boot time and boot session, model and OS come from `sysctl` through
`ctypes`; filesystems from `statvfs()`; load from `os.getloadavg()`. For the rest the agent runs exactly the
commands in `MAC_TOOLS`: `netstat -ibn`, `ioreg` (block storage counters, USB devices), `ps -axo rss=,comm=` and
`launchctl print <target>`: fixed absolute paths and arguments, read-only, each with a timeout, once per sample.
`tests/test_agent.py` holds the agent to this: commands only in `MacSystem.tool`, only these tools, `launchctl` only
with `print`, no `os.system` or `exec`.

**What differs on a Mac, and why:**

| Metric | On a Mac | Why |
|---|---|---|
| Memory use | 100 % minus `kern.memorystatus_level` | macOS fills memory with caches; its memory pressure is what matters |
| Swap | bytes used, `swap_dynamic: true`, no size or percentage | macOS adds swap files as needed: a percentage of a growing total misleads (the Mac this was built on was at 72 % with no problem). No swap rule or forecast applies; the dashboard and board show "used, grows as needed" |
| `/` | usage (the APFS container's), no read-only claim | it is the sealed system volume, read-only by design; other volumes report their flag |
| Services | launchd labels: `system/<label>`, then `gui/<uid>/<label>` | daemons and the agents of the account the agent runs as |
| Serial devices | `/dev/cu.*` USB ports, identity from `ioreg` (vendor:product, product, serial) | matched as on Linux: by name, `vendor:product` or `serial:` |
| Interfaces | `en*` with an IPv4 address | every port, including idle Thunderbolt ones, reports itself "up" |
| Not reported | temperature, throttling, the clock's sync flag, kernel counters | not readable unprivileged; Sentinel still checks the clock's offset per report |

**Installed as a LaunchDaemon running as an ordinary account** (`install_macos.sh`, with sudo): it starts at boot
with nobody logged in, and runs as `--user` (by default the account that ran sudo), never root. That account owns
the token (mode 600) and can read Docker Desktop's socket in its home. The installer checks that `/usr/bin/python3`
is a real Python 3.9 (without the Command Line Tools it is a stub), validates the config and token as that account
before loading the daemon, and supports `--move-core` like the Linux installer (the same program, tested equal).

**Fixes for Mac hosts** use macOS tools: `launchctl print` and `sudo launchctl kickstart -k`, `memory_pressure`,
`top -l`, `sntp`, `system_profiler SPUSBDataType`, Disk Utility's First Aid. Sentinel knows a host is a Mac from its
latest report (`platform.os` starts with "macOS"). The add-host instructions show both installers.

## Consequences

- A Mac that sleeps stops reporting and becomes OFFLINE, as it should for a test runner; one that must be watched all
  the time needs "prevent sleep".
- Without root, processes are counted by name from `ps`, which sees every process; their memory is the resident size.
- The agent on a Mac costs a few `ps`/`ioreg`/`netstat` runs every 30 s (well under a second of CPU per minute).
- No temperature on Macs: the board's fourth tile shows swap use instead, without a level.
