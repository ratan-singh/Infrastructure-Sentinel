#!/bin/sh
# Remove the Infrastructure Sentinel Node Agent from this Mac (run with sudo). Removes exactly what install_macos.sh
# added: the daemon, /usr/local/sentinel-agent, /usr/local/etc/sentinel-agent and the log.
# Afterwards, revoke the host's token on the Sentinel side: sentinel host rotate-token <name> (or disable the host).
set -eu
[ "$(uname -s)" = Darwin ] || { echo "this uninstaller is for macOS; on Linux use uninstall.sh" >&2; exit 2; }
[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 2; }
launchctl bootout system/com.infra-sentinel.agent 2>/dev/null || true
rm -f /Library/LaunchDaemons/com.infra-sentinel.agent.plist /Library/Logs/sentinel-agent.log
rm -rf /usr/local/sentinel-agent /usr/local/etc/sentinel-agent
echo "sentinel-agent removed"
