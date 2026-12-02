#!/bin/sh
# Install or update the Infrastructure Sentinel Node Agent on a Mac (launchd). Run with sudo on the Mac, from the
# folder holding sentinel_agent.py (ADR-0020):
#
#   sudo ./install_macos.sh --core-url http://<sentinel address>:8710 --token-file ./<host>.token [--user <account>]
#                           [--mounts / /Volumes/Data] [--processes Runner] [--units com.docker.vmnetd]
#                           [--devices 303a:1001 serial:<USB serial> cu.usbmodem1101] [--interval 30]
#                           [--docker [--containers name ...]] [--python /usr/bin/python3]
#   sudo ./install_macos.sh --move-core http://<new sentinel address>:8710
#
# The agent runs as a LaunchDaemon, so it starts at boot with nobody logged in, under an ordinary account: --user,
# by default the account that ran sudo. Never as root. It adds exactly: /usr/local/sentinel-agent/ (the agent),
# /usr/local/etc/sentinel-agent/ (agent.json, and the token readable only by that account), the daemon
# /Library/LaunchDaemons/com.infra-sentinel.agent.plist and its log /Library/Logs/sentinel-agent.log. Re-running it
# updates the agent and writes agent.json again from the options given (give them all); the token is replaced only
# with --token-file. On a Mac the agent runs only the read-only tools listed in MAC_TOOLS (sentinel_agent.py).
# --docker reads Docker Desktop's socket in that account's home. --move-core: as in install.sh.
set -eu

LABEL=com.infra-sentinel.agent
PLIST=/Library/LaunchDaemons/$LABEL.plist
CODE=/usr/local/sentinel-agent
ETC=/usr/local/etc/sentinel-agent
LOG=/Library/Logs/sentinel-agent.log
CORE_URL=""
MOVE_CORE=""
TOKEN_FILE=""
RUN_AS=""
PYTHON=/usr/bin/python3
MOUNTS="/"
PROCESSES=""
INTERVAL=30
UNITS=""
DEVICES=""
CONTAINERS=""
DOCKER=0
HERE=$(cd "$(dirname "$0")" && pwd)

while [ $# -gt 0 ]; do
  case "$1" in
    --core-url) CORE_URL=$2; shift 2 ;;
    --move-core) MOVE_CORE=$2; shift 2 ;;
    --token-file) TOKEN_FILE=$2; shift 2 ;;
    --user) RUN_AS=$2; shift 2 ;;
    --python) PYTHON=$2; shift 2 ;;
    --interval) INTERVAL=$2; shift 2 ;;
    --mounts) shift; MOUNTS=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do MOUNTS="$MOUNTS $1"; shift; done ;;
    --processes) shift; PROCESSES=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do PROCESSES="$PROCESSES $1"; shift; done ;;
    --units) shift; UNITS=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do UNITS="$UNITS $1"; shift; done ;;
    --devices) shift; DEVICES=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do DEVICES="$DEVICES $1"; shift; done ;;
    --containers) shift; CONTAINERS=""; while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do CONTAINERS="$CONTAINERS $1"; shift; done ;;
    --docker) DOCKER=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

[ "$(uname -s)" = Darwin ] || { echo "this installer is for macOS; on Linux use install.sh" >&2; exit 2; }
[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 2; }

if [ -n "$MOVE_CORE" ]; then
  [ -z "$CORE_URL$TOKEN_FILE" ] || { echo "--move-core changes only the core address: give it alone" >&2; exit 2; }
  [ -f "$ETC/agent.json" ] || { echo "--move-core needs an installed agent" >&2; exit 2; }
  # move-core: begin
  "$PYTHON" - "$MOVE_CORE" "$ETC/agent.json" <<'PY'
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
  launchctl kickstart -k "system/$LABEL"
  echo "sentinel-agent now reports to $MOVE_CORE (token and settings unchanged)"
  exit 0
fi

RUN_AS=${RUN_AS:-${SUDO_USER:-}}
[ -n "$RUN_AS" ] && [ "$RUN_AS" != root ] || { echo "--user <account> is required: the agent never runs as root" >&2; exit 2; }
id "$RUN_AS" >/dev/null 2>&1 || { echo "there is no account named $RUN_AS" >&2; exit 2; }
# Without the Command Line Tools /usr/bin/python3 is only a stub that offers to install them.
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1 \
  || { echo "$PYTHON is not Python 3.9 or newer: run xcode-select --install, or give --python" >&2; exit 2; }
[ -n "$CORE_URL" ] || [ -f "$ETC/agent.json" ] || { echo "--core-url is required on first install" >&2; exit 2; }
[ -n "$TOKEN_FILE" ] || [ -f "$ETC/token" ] || { echo "--token-file is required on first install" >&2; exit 2; }
[ -z "$CONTAINERS" ] || [ "$DOCKER" -eq 1 ] || { echo "--containers needs --docker" >&2; exit 2; }
HOME_DIR=$(dscl . -read "/Users/$RUN_AS" NFSHomeDirectory 2>/dev/null | awk '{print $2}')
SOCKET=/var/run/docker.sock
[ -S "$HOME_DIR/.docker/run/docker.sock" ] && SOCKET=$HOME_DIR/.docker/run/docker.sock

install -d -m 0755 -o root -g wheel "$CODE" "$ETC"
install -m 0644 -o root -g wheel "$HERE/sentinel_agent.py" "$CODE/sentinel_agent.py"
install -m 0644 -o root -g wheel "$HERE/README.md" "$CODE/README.md"
if [ -n "$TOKEN_FILE" ]; then
  install -m 0600 -o "$RUN_AS" "$TOKEN_FILE" "$ETC/token"
else
  chown "$RUN_AS" "$ETC/token" && chmod 0600 "$ETC/token"  # the account may have changed
fi
if [ -n "$CORE_URL" ]; then
  "$PYTHON" - "$CORE_URL" "$INTERVAL" "$MOUNTS" "$PROCESSES" "$UNITS" "$DEVICES" "$CONTAINERS" "$DOCKER" "$SOCKET" \
    "$ETC/token" > "$ETC/agent.json" <<'PY'
import json, sys
core_url, interval, mounts, processes, units, devices, containers, docker, socket_path, token = sys.argv[1:11]
config = {"core_url": core_url, "token_file": token, "interval_s": int(interval), "mounts": mounts.split(),
          "processes": processes.split(), "units": units.split(), "devices": devices.split(),
          "docker": docker == "1", "containers": containers.split(), "queue_max": 240, "timeout_s": 10}
if docker == "1":
    config["docker_socket"] = socket_path
print(json.dumps(config, indent=2))
PY
  chown root:wheel "$ETC/agent.json"
  chmod 0644 "$ETC/agent.json"
fi
# The config must load before launchd keeps restarting a broken agent: check it as the account that runs it.
sudo -u "$RUN_AS" "$PYTHON" -c 'import sys; sys.path.insert(0, sys.argv[1]); import sentinel_agent as a; a.load_config(sys.argv[2]); a.read_token(a.load_config(sys.argv[2]).token_file)' "$CODE" "$ETC/agent.json"

touch "$LOG"
chown "$RUN_AS" "$LOG"
chmod 0644 "$LOG"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PYTHON</string><string>-I</string><string>$CODE/sentinel_agent.py</string><string>--config</string><string>$ETC/agent.json</string></array>
  <key>UserName</key><string>$RUN_AS</string>
  <key>WorkingDirectory</key><string>/</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>5</integer>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PLIST
chown root:wheel "$PLIST"
chmod 0644 "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "system/$LABEL" 2>/dev/null || true
launchctl bootstrap system "$PLIST"
launchctl enable "system/$LABEL"
echo "sentinel-agent installed: running as $RUN_AS, reporting to $(sed -n 's/.*"core_url": "\(.*\)".*/\1/p' "$ETC/agent.json")"
echo "log: $LOG; status: sudo launchctl print system/$LABEL | head -20"
