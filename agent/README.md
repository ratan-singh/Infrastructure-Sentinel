# Infrastructure Sentinel Node Agent

A small, read-only service that reports host health to Sentinel: CPU, load, memory and swap, filesystem and inode
usage, uptime and reboots, temperature, Raspberry Pi throttling, network interface state, configured processes,
systemd services and serial devices, Docker containers (opt-in), clock synchronisation and kernel trouble
(out-of-memory kills, filesystem errors, read-only filesystems, oops). One Python file (3.9+, standard library only);
no root, no listening port. On Linux it runs no commands. Since 0.4 it also runs on macOS (see "On a Mac" below).

## How it works

- Every `interval_s` (default 30 s) it reads `/proc`, `/sys` and `statvfs()` for the configured mounts.
- It POSTs reports to `<core_url>/api/v1/agent/report` with its own token. The token is bound to one host in Sentinel,
  so the host's identity never depends on what the agent claims.
- If Sentinel is unreachable it keeps collecting into a bounded queue (`queue_max` samples, oldest dropped first; the
  number dropped is reported) and retries with exponential backoff and jitter (up to 5 minutes).
- One failing collector (for example a missing mount) is reported as an error; the others still report.
- Sentinel marks the host OFFLINE when no report arrives for 120 s, UNKNOWN when its latest metrics are older than
  75 s, and records `offline`, `recovered` and `rebooted` events.

## What it reports, and how Sentinel judges it

| Area | Collected | Judged by the core (DEGRADED / CRITICAL) |
|---|---|---|
| Alive | every report | no report for 120 s: OFFLINE; metrics older than 75 s: UNKNOWN |
| CPU, memory, swap | use % | 85 / 95 %, 85 / 95 %, swap 80 / 100 % (only with swap; full swap alone is no emergency) |
| Disks (`mounts`) | use %, free bytes, inode use %, read-only flag | 85 / 95 % each; a read-only filesystem: CRITICAL |
| Temperature | hottest thermal zone | 75 / 82 C on ARM boards (Raspberry Pi); 90 / 98 C on x86 PCs |
| Raspberry Pi power | under-voltage, throttling (now and since boot) | now: DEGRADED |
| Processes (`processes`) | count by name | a listed process missing: CRITICAL |
| Docker (`docker`, `containers`) | every container: state, health, image, status | a listed container missing, stopped or unhealthy: CRITICAL; any other unhealthy or restarting: DEGRADED |
| Serial devices (`devices`) | ttyACM*/ttyUSB* with USB vendor:product, product, serial | a listed device not attached: CRITICAL |
| systemd services (`units`) | running or stopped (from the unit's control group) | a listed service not running: CRITICAL |
| Clock | kernel sync flag (as `timedatectl`); offset from Sentinel per report | not synchronised: DEGRADED; offset 5 s: DEGRADED, 5 min: CRITICAL |
| Kernel | OOM kills (last hour, since boot), ext4 error counters, oops / warning flags | OOM kill in the last hour, filesystem errors, oops since boot: DEGRADED |
| Platform (0.3) | OS name, kernel release, CPU model or board, architecture | shown only |
| Throughput (0.3) | bytes/s in and out per physical network interface; read / write bytes/s and IOPS per physical disk (from kernel counters, between two samples) | shown only |
| All processes (0.3) | how many run; the 8 largest names by resident memory | shown only |
| Also shown | load average, network interfaces, uptime and reboots, collector errors (DEGRADED) | |

A crossed threshold clears only 5 points below it (3 C for temperature). Incidents need the condition to last (60 s
critical, 5 min warning) across several reports. Readiness profiles can require containers, devices, services, a
synchronised clock and a maximum offset on top (`../docs/adr/0012-readiness.md`).

Serial devices are read from sysfs, not `/dev` (the service's sandbox hides `/dev`). Specify a device as its tty
name (`ttyACM0`, which can change after a replug), its USB `vendor:product` (`303a:1001`, any matching device) or,
most precisely, `serial:<USB serial>`. The installer prints what each listed device matched.

**Docker access is opt-in** (`--docker`): the service then gets the `docker` group through a systemd drop-in. Anyone
in that group can control Docker, which on most hosts is equivalent to root. The agent itself only ever sends one
read-only request (`GET /containers/json`) on the socket, but enable it only where that trade-off is acceptable.

## On a Mac (0.4, ADR-0020)

The same agent runs on macOS 12 or newer with the Mac's own Python 3.9 (it comes with the Command Line Tools:
`xcode-select --install` if `python3 --version` asks for them). It reports the same metrics with these differences:

| Area | On a Mac |
|---|---|
| CPU, load, memory | Mach CPU ticks and `sysctl`; memory use is macOS's memory pressure (100 % minus `kern.memorystatus_level`) |
| Swap | grows as needed on macOS, so only the bytes used are shown; no swap rule (memory pressure is the signal) |
| Disks | `statvfs()`; on APFS every volume reports the whole container. `/` is the sealed system volume, read-only by design: it gets no read-only claim; other volumes do |
| Services (`units`) | launchd labels (`com.docker.vmnetd`), looked up with `launchctl print system/<label>`, then `gui/<uid>/<label>` (the agents of the account the agent runs as) |
| Serial devices (`devices`) | `/dev/cu.*` USB ports with their USB identity (from `ioreg`); name them `cu.usbmodem1101`, `303a:1001` or `serial:<USB serial>` |
| Processes, throughput | `ps` (every process), `netstat -ibn` (the `en*` interfaces), `ioreg` (disk counters) |
| Docker | Docker Desktop's socket in the account's home (`~/.docker/run/docker.sock`), with `--docker` |
| Not on a Mac | temperature, power throttling, the clock's sync flag (the offset from Sentinel is still checked), kernel counters |

On a Mac the agent runs only five fixed, read-only commands (`MAC_TOOLS` in `sentinel_agent.py`: `netstat`,
`ioreg` twice, `ps`, `launchctl print`); everything else is asked of the kernel directly.

Install (with sudo; the agent itself runs as an ordinary account, by default the one that ran sudo, as a
LaunchDaemon that starts at boot with nobody logged in):

```sh
sudo ./install_macos.sh --core-url http://192.0.2.10:8710 --token-file ./<host>.token \
     --units com.docker.vmnetd --devices 303a:1001 --docker --containers <name>
```

Files: `/usr/local/sentinel-agent/`, `/usr/local/etc/sentinel-agent/` (`agent.json`, the token readable only by that
account), `/Library/LaunchDaemons/com.infra-sentinel.agent.plist`, log `/Library/Logs/sentinel-agent.log`. Status:
`sudo launchctl print system/com.infra-sentinel.agent | head -20`. Moving to another core: `sudo ./install_macos.sh
--move-core <url>`. Remove: `sudo ./uninstall_macos.sh`. A Mac that sleeps stops reporting (OFFLINE): set it never to
sleep (System Settings, Energy) if it must be monitored all the time.

## Install

On the Sentinel machine, add the host and write its token to a file:

```sh
cd core && uv run sentinel host add --name lab-pi-1 --role "test bench" --token-file /tmp/lab-pi-1.token
```

Copy `agent/` and the token file to the host (for example with `scp`). First, without sudo, see what an
install would do on that host, and what the agent would see there (Docker, serial and USB devices); it changes
nothing:

```sh
./install.sh --check --core-url http://<Sentinel address>:8710
```

Then install:

```sh
sudo ./install.sh --core-url http://<Sentinel address>:8710 --token-file ./lab-pi-1.token \
    --mounts / --processes dockerd
shred -u ./lab-pi-1.token   # the installed copy is in /etc/sentinel-agent/token (mode 600)
```

A test-harness host, with its services, its radio and its containers checked:

```sh
sudo ./install.sh --core-url http://<Sentinel address>:8710 --token-file ./lab-pi-1.token \
    --processes dockerd --units docker --devices 303a:1001 --docker --containers <container names>
```

`docker ps --format '{{.Names}}'` lists the container names; the installer prints each listed device and service.

The installer creates the `sentinel-agent` system user, installs `/opt/sentinel-agent/sentinel_agent.py`, writes
`/etc/sentinel-agent/agent.json` and the token, checks one collection as that user, and enables the hardened systemd
service (`sentinel-agent.service`: no new privileges, read-only system, no home access, no devices, 64 MB and 10 %
CPU caps, lowest CPU and I/O priority, first to go if memory runs out).

**Nothing already on the host is changed.** No packages are installed, no Python environment is touched (the agent
runs on the system's own `/usr/bin/python3` and its standard library), no other service is restarted. systemd is not
reloaded while another unit has changes on disk it has not loaded yet (a reload would make them current): a new
service needs no reload, and if an update needs one while others wait, the installer says so and leaves it.
`uninstall.sh` removes exactly what was added.

Check it: `systemctl status sentinel-agent` and `journalctl -u sentinel-agent`. On Sentinel: `sentinel host list`
or the dashboard.

## Configure

`/etc/sentinel-agent/agent.json`:

| Key | Default | Meaning |
|---|---|---|
| `core_url` | (required) | `http(s)://<address>:<port>` of Sentinel |
| `token_file` | `/etc/sentinel-agent/token` | the host's agent token (mode 600) |
| `interval_s` | 30 | seconds between samples (10-600) |
| `mounts` | `["/"]` | filesystems to report (absolute paths) |
| `processes` | `[]` | process names (as in `/proc/<pid>/comm`) that must be running |
| `units` | `[]` | systemd services that must be running (`docker` or `docker.service`) |
| `devices` | `[]` | serial devices that must be attached: `ttyACM0`, `303a:1001` or `serial:<USB serial>` |
| `docker` | `false` | list Docker containers (needs the `docker` group: `--docker`) |
| `containers` | `[]` | Docker containers that must be running and healthy (needs `docker`) |
| `docker_socket` | `/var/run/docker.sock` | the Docker Engine socket |
| `queue_max` | 240 | samples kept while Sentinel is unreachable (2 h at 30 s) |
| `timeout_s` | 10 | HTTP timeout |

Re-run `install.sh` with new options to change them (it writes the file again from the options given, so give all
of them), or edit the file and `sudo systemctl restart sentinel-agent`.

"Physical" means the kernel lists a device behind it (`/sys/class/net/<name>/device`, `/sys/block/<name>/device`):
loopback, Docker bridges, veth pairs, loop, device-mapper and RAID devices are left out, so nothing is counted twice.
Memory per process name adds up each process's resident memory, so pages shared between processes (a database's
shared buffers, for example) count once per process: an unprivileged agent cannot read the exact share of other
users' processes. Process names are visible to Sentinel's administrators.

## Update

Copy the new `sentinel_agent.py` next to `install.sh` and run `sudo ./install.sh` again (no options needed: the
existing config and token are kept).

## Move to another Sentinel core

When the core moves to another host: `sudo ./install.sh --move-core http://<new address>:8710`. Only `core_url`
changes; the token, the other settings and the agent stay as they are, and reports queued while the old core was
unreachable go to the new one. (Re-running with `--core-url` alone would reset the other settings.)

## Rotate the token

On Sentinel: `uv run sentinel host rotate-token lab-pi-1 --token-file /tmp/new.token` (the old token stops working
at once). On the host: `sudo ./install.sh --token-file ./new.token`.

## Uninstall

`sudo ./uninstall.sh` removes the service, `/opt/sentinel-agent`, `/etc/sentinel-agent` and the user. Then on
Sentinel disable the host (`sentinel host disable lab-pi-1`) or rotate its token.

## Diagnose

- `python3 sentinel_agent.py --config agent.json --once` prints one sample and sends nothing.
- `--root DIR` reads `/proc` and `/sys` from a copy (used by the tests).
- Logs never contain the token.
