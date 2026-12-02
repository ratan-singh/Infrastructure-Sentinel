#!/bin/zsh
# Install (or reinstall) the Sentinel core as a macOS LaunchAgent for the current user: starts at login, restarts if
# it exits, applies pending schema migrations at start (with an automatic backup), logs to logs/sentinel-core.log.
#   install:   deploy/launchd/install_core_agent.sh
#   uninstall: deploy/launchd/install_core_agent.sh --uninstall
#   restart:   launchctl kickstart -k gui/$(id -u)/com.example.infra-sentinel.core
#   status:    launchctl print gui/$(id -u)/com.example.infra-sentinel.core | head -20
# Settings come from .env as usual (e.g. SENTINEL_HOST / SENTINEL_ALLOW_LAN for the board).
set -euo pipefail

LABEL=com.example.infra-sentinel.core
SENTINEL=${0:A:h:h:h}  # the repository root
PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
DOMAIN=gui/$(id -u)
BIN=$SENTINEL/core/.venv/bin/sentinel

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
if [[ ${1:-} == --uninstall ]]; then
  rm -f "$PLIST"
  echo "uninstalled $LABEL"
  exit 0
fi

[[ -x $BIN ]] || { echo "missing $BIN: run 'uv sync' in core first" >&2; exit 1; }
"$BIN" check-config >/dev/null
mkdir -p "$SENTINEL/logs" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$BIN</string><string>serve</string><string>--migrate</string>
  </array>
  <key>WorkingDirectory</key><string>$SENTINEL/core</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$SENTINEL/logs/sentinel-core.log</string>
  <key>StandardErrorPath</key><string>$SENTINEL/logs/sentinel-core.log</string>
</dict>
</plist>
PLIST
plutil -lint "$PLIST" >/dev/null
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "installed $LABEL -> $PLIST"
