#!/bin/sh
# Install or update the Infrastructure Sentinel Node Agent on a Linux host (systemd). Run as root on the host.
#
#   sudo ./install.sh --core-url http://<sentinel address>:8710 --token-file ./agent.token [--mounts / /data]
#                     [--processes dockerd th-cli] [--interval 30] [--units docker otbr-agent]
#                     [--devices 303a:1001 serial:<USB serial> ttyACM0] [--docker [--containers name ...]]
#   sudo ./install.sh --move-core http://<new sentinel address>:8710
#   ./install.sh --check [--core-url URL]            (no sudo needed; changes nothing: says what an install would do)
#
# --move-core points an installed agent at another Sentinel core (the core moved to another host) and restarts it:
# only `core_url` changes; the token, the other settings and the agent itself are kept as they are. Reports queued
# while the old core was unreachable are sent to the new one.
#
# Creates the system user `sentinel-agent`, copies the agent to /opt/sentinel-agent, writes /etc/sentinel-agent/
# (agent.json, and the token readable only by that user), and enables the service. Re-running it updates the agent
# and config; the token is replaced only when --token-file is given. Nothing outside those paths is changed, except
# with --docker: a systemd drop-in gives the service the `docker` group so it can list containers. That group can
# control Docker, which on most hosts is equivalent to root: the agent itself only ever sends one read-only GET
# (/containers/json), but enable it only where that trade-off is acceptable.
#
# Nothing already on the host is changed: no packages, no Python environments (the agent uses only the system's own
# /usr/bin/python3 and its standard library), no other service. systemd is never reloaded while another unit has
# changes on disk it has not loaded yet (a reload would make them current); a new service needs no reload at all.
# The service gives way to the host's own work: lowest CPU and I/O priority, capped memory and CPU.
set -eu

CORE_URL=""
MOVE_CORE=""
TOKEN_FILE=""
MOUNTS="/"
PROCESSES=""
INTERVAL=30
UNITS=""
DEVICES=""
CONTAINERS=""
DOCKER=0
DROPIN_CHANGED=0
CHECK_ONLY=0
DROPIN=/etc/systemd/system/sentinel-agent.service.d
UNIT=/etc/systemd/system/sentinel-agent.service
PYTHON=/usr/bin/python3  # the system's own Python, as the service runs it; never a virtual environment
HERE=$(cd "$(dirname "$0")" && pwd)

# Units (other than this agent) whose files changed on disk since systemd loaded them: a `systemctl daemon-reload`
# would make those changes current, so this script does not reload while there are any. "?" when it cannot tell.
pending_reloads() {
  out=$(systemctl show -p Id -p NeedDaemonReload '*' 2>/dev/null) || { echo "?"; return 0; }
  printf '%s\n' "$out" | grep -q '^Id=' || { echo "?"; return 0; }
  printf '%s\n\n' "$out" | awk 'BEGIN { RS = "" } /NeedDaemonReload=yes/ {
    n = split($0, lines, "\n"); id = ""
    for (i = 1; i <= n; i++) if (lines[i] ~ /^Id=/) id = substr(lines[i], 4)
    if (id != "" && id != "sentinel-agent.service") printf "%s ", id }'
}

# Reload systemd only when nothing else is waiting for a reload. Returns 1 (and says why) otherwise.
safe_reload() {
  waiting=$(pending_reloads)
  if [ -n "$waiting" ]; then
    echo "not reloading systemd: other units have changes on disk it has not loaded (${waiting% }); a reload would" >&2
    echo "make them current. Ask whoever changed them, or reload later yourself: systemctl daemon-reload" >&2
    return 1
  fi
  systemctl daemon-reload
}

while [ $# -gt 0 ]; do
  case "$1" in
    --core-url) CORE_URL=$2; shift 2 ;;
    --move-core) MOVE_CORE=$2; shift 2 ;;
    --token-file) TOKEN_FILE=$2; shift 2 ;;
    --interval) INTERVAL=$2; shift 2 ;;
    --mounts) shift; MOUNTS=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do MOUNTS="$MOUNTS $1"; shift; done ;;
    --processes) shift; PROCESSES=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do PROCESSES="$PROCESSES $1"; shift; done ;;
    --units) shift; UNITS=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do UNITS="$UNITS $1"; shift; done ;;
    --devices) shift; DEVICES=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do DEVICES="$DEVICES $1"; shift; done ;;
    --containers) shift; CONTAINERS=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do CONTAINERS="$CONTAINERS $1"; shift; done ;;
    --docker) DOCKER=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

[ "$CHECK_ONLY" -eq 1 ] || [ "$(id -u)" -eq 0 ] || { echo "run as root (sudo), or with --check" >&2; exit 2; }
command -v systemctl >/dev/null || { echo "systemd is required" >&2; exit 2; }
[ -x "$PYTHON" ] && "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
  || { echo "$PYTHON 3.9 or newer is required (the system's own Python)" >&2; exit 2; }

if [ "$CHECK_ONLY" -eq 1 ]; then
  echo "Sentinel agent: pre-installation check (nothing on this host is changed)"
  echo "python: $PYTHON $("$PYTHON" -c 'import platform; print(platform.python_version())') (standard library only)"
  echo "systemd: $(systemctl --version | head -n 1)"
  if id sentinel-agent >/dev/null 2>&1; then echo "user sentinel-agent: already there (kept)"
  else echo "user sentinel-agent: would be created (system account, no home, no login shell)"; fi
  for path in /opt/sentinel-agent /etc/sentinel-agent "$UNIT"; do
    if [ -e "$path" ]; then echo "$path: already there (updated)"; else echo "$path: would be created"; fi
  done
  waiting=$(pending_reloads)
  if [ "$waiting" = "?" ]; then echo "systemd reload: cannot tell whether other units wait for one; none is needed for a new service"
  elif [ -n "$waiting" ]; then echo "systemd reload: NOT done; other units have changes on disk: ${waiting% }"
  else echo "systemd reload: no other unit has changes waiting"; fi
  echo "service: runs as sentinel-agent, read-only, at most 64 MB and 10% of a CPU, lowest CPU and I/O priority"
  echo "docker service: $(systemctl is-active docker 2>/dev/null || true)"
  # What the agent would see now: one read-only sample (the agent's own --once; nothing is written or sent).
  DOCKER_JSON=false
  [ -S /var/run/docker.sock ] && [ -r /var/run/docker.sock ] && [ -w /var/run/docker.sock ] && DOCKER_JSON=true
  SUMMARY=$(cat <<'PY'
import json, sys
try:
    m = json.load(sys.stdin)["metrics"]
except Exception as e:
    print("sample: could not be taken (" + type(e).__name__ + ")")
    sys.exit(0)
c = m.get("containers")
if isinstance(c, dict):
    up = sum(1 for v in c.values() if v.get("state") == "running")
    bad = [n for n, v in c.items() if v.get("health") == "unhealthy"]
    print("containers: %d, %d running%s" % (len(c), up, (", unhealthy: " + ", ".join(bad)) if bad else ""))
else:
    print("containers: not readable without sudo (the service reads them when installed with --docker)")
for d in m.get("serial_devices") or []:
    print("serial device: %s  %s:%s  %s" % (d.get("tty"), d.get("vendor_id", "?"), d.get("product_id", "?"),
                                            d.get("product", "")))
for d in m.get("usb_devices") or []:
    tty = (" on " + ", ".join(d["ttys"])) if d.get("ttys") else ""
    print("USB device %s: %s:%s  %s%s" % (d.get("port"), d.get("vendor_id", "?"), d.get("product_id", "?"),
                                          d.get("product", ""), tty))
if not m.get("serial_devices") and not m.get("usb_devices"):
    print("devices: none attached (USB hubs are not listed)")
PY
)
  printf '{"core_url": "http://127.0.0.1:9", "mounts": ["/"], "docker": %s}' "$DOCKER_JSON" \
    | "$PYTHON" "$HERE/sentinel_agent.py" --config /dev/stdin --once 2>/dev/null | "$PYTHON" -c "$SUMMARY" || true
  if [ -n "$CORE_URL" ]; then
    "$PYTHON" - "$CORE_URL" <<'PY' || true
import json, sys, urllib.request
url = sys.argv[1].rstrip("/") + "/api/v1/health"
try:
    with urllib.request.urlopen(url, timeout=5) as r:
        print(f"core: {sys.argv[1]} answers (Sentinel {json.load(r).get('version', '?')})")
except Exception as e:
    print(f"core: {sys.argv[1]} does NOT answer from this host ({type(e).__name__}: {e})")
PY
  fi
  echo "nothing else is changed: no packages, no Python environments, no other service"
  exit 0
fi

if [ -n "$MOVE_CORE" ]; then
  [ -z "$CORE_URL$TOKEN_FILE" ] || { echo "--move-core changes only the core address: give it alone" >&2; exit 2; }
  [ -f /etc/sentinel-agent/agent.json ] || { echo "--move-core needs an installed agent" >&2; exit 2; }
  # move-core: begin
  "$PYTHON" - "$MOVE_CORE" /etc/sentinel-agent/agent.json <<'PY'
import json, re, sys
url, path = sys.argv[1].rstrip("/"), sys.argv[2]
if not re.match(r"^https?://[^/\s?#]+$", url) or len(url) > 200:  # the agent's own rule for core_url
    sys.exit("--move-core needs the core's URL, e.g. http://192.0.2.10:8710")
with open(path, encoding="utf-8") as f:
    config = json.load(f)
config["core_url"] = url
with open(path, "w", encoding="utf-8") as f:  # rewritten in place: the file keeps its owner and mode
    f.write(json.dumps(config, indent=2) + "\n")
PY
  # move-core: end
  systemctl restart sentinel-agent
  echo "sentinel-agent now reports to $MOVE_CORE (token and settings unchanged)"
  exit 0
fi
[ -n "$CORE_URL" ] || [ -f /etc/sentinel-agent/agent.json ] || { echo "--core-url is required on first install" >&2; exit 2; }
[ -n "$TOKEN_FILE" ] || [ -f /etc/sentinel-agent/token ] || { echo "--token-file is required on first install" >&2; exit 2; }
[ -z "$CONTAINERS" ] || [ "$DOCKER" -eq 1 ] || { echo "--containers needs --docker" >&2; exit 2; }
[ "$DOCKER" -eq 0 ] || getent group docker >/dev/null || { echo "--docker: there is no docker group (is Docker installed?)" >&2; exit 2; }

getent group sentinel-agent >/dev/null || groupadd --system sentinel-agent
id sentinel-agent >/dev/null 2>&1 || useradd --system --gid sentinel-agent --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin sentinel-agent

install -d -m 0755 /opt/sentinel-agent
install -m 0644 "$HERE/sentinel_agent.py" /opt/sentinel-agent/sentinel_agent.py
install -m 0644 "$HERE/README.md" /opt/sentinel-agent/README.md
install -d -m 0750 -o root -g sentinel-agent /etc/sentinel-agent

if [ -n "$TOKEN_FILE" ]; then
  install -m 0600 -o sentinel-agent -g sentinel-agent "$TOKEN_FILE" /etc/sentinel-agent/token
fi

if [ -n "$CORE_URL" ]; then
  "$PYTHON" - "$CORE_URL" "$INTERVAL" "$MOUNTS" "$PROCESSES" "$UNITS" "$DEVICES" "$CONTAINERS" "$DOCKER" \
    > /etc/sentinel-agent/agent.json <<'PY'
import json, sys
core_url, interval, mounts, processes, units, devices, containers, docker = sys.argv[1:9]
print(json.dumps({"core_url": core_url, "token_file": "/etc/sentinel-agent/token", "interval_s": int(interval),
                  "mounts": mounts.split(), "processes": processes.split(), "units": units.split(),
                  "devices": devices.split(), "docker": docker == "1", "containers": containers.split(),
                  "queue_max": 240, "timeout_s": 10}, indent=2))
PY
  chown root:sentinel-agent /etc/sentinel-agent/agent.json
  chmod 0640 /etc/sentinel-agent/agent.json
  # The docker group, only while the config asks for containers (written and removed together with the config).
  if [ "$DOCKER" -eq 1 ]; then
    [ -f "$DROPIN/docker.conf" ] || DROPIN_CHANGED=1
    install -d -m 0755 "$DROPIN"
    printf '[Service]\nSupplementaryGroups=docker\n' > "$DROPIN/docker.conf"
  else
    [ ! -f "$DROPIN/docker.conf" ] || DROPIN_CHANGED=1
    rm -f "$DROPIN/docker.conf"
    rmdir "$DROPIN" 2>/dev/null || true
  fi
fi

# Check the configuration and collectors as the service user (with the groups the service will have) first.
GROUPS_ARG=""
CHECK=$(mktemp)
[ -f "$DROPIN/docker.conf" ] && GROUPS_ARG="-G docker"
# shellcheck disable=SC2086
runuser -u sentinel-agent -g sentinel-agent $GROUPS_ARG -- "$PYTHON" /opt/sentinel-agent/sentinel_agent.py \
  --config /etc/sentinel-agent/agent.json --once > "$CHECK"
"$PYTHON" - "$CHECK" <<'PY'
import json, sys
sample = json.load(open(sys.argv[1]))
for err in sample.get("errors", []):
    print(f"warning: collector {err['collector']}: {err['message']}")
m = sample.get("metrics", {})
for spec, ttys in (m.get("devices_required") or {}).items():
    print(f"device {spec}: {'on ' + ', '.join(ttys) if ttys else 'NOT ATTACHED'}")
for unit, state in (m.get("units") or {}).items():
    print(f"service {unit}: {state}")
if "time_synced" in m:
    print(f"clock synchronised: {m['time_synced']}")
PY
rm -f "$CHECK"

# The service: a new unit is loaded on demand (no reload); a changed one needs systemd reloaded, which is done only
# when no other unit waits for a reload. `enable --no-reload` avoids the reload `enable` would otherwise do.
NEED_RELOAD=$DROPIN_CHANGED
if [ -f "$UNIT" ] && ! cmp -s "$HERE/sentinel-agent.service" "$UNIT"; then NEED_RELOAD=1; fi
install -m 0644 "$HERE/sentinel-agent.service" "$UNIT"
if [ "$(systemctl show -p LoadState --value sentinel-agent.service 2>/dev/null)" = "not-found" ]; then NEED_RELOAD=1; fi
if [ "$NEED_RELOAD" -eq 1 ] && ! safe_reload; then
  if [ "$(systemctl show -p LoadState --value sentinel-agent.service 2>/dev/null)" != "loaded" ]; then
    echo "sentinel-agent is installed but not started (systemd must load it first)." >&2
    exit 3
  fi
  echo "sentinel-agent keeps its previous service settings until systemd is reloaded." >&2
fi
systemctl enable --no-reload sentinel-agent.service >/dev/null 2>&1
systemctl restart sentinel-agent.service
echo "sentinel-agent installed and running:"
systemctl --no-pager --lines=3 status sentinel-agent.service || true
