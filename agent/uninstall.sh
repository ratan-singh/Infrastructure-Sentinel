#!/bin/sh
# Remove the Infrastructure Sentinel Node Agent from this host (run as root). Removes exactly what install.sh added:
# the service (and its docker drop-in, if any), /opt/sentinel-agent, /etc/sentinel-agent and the sentinel-agent user
# and group. Nothing else on the host is touched.
# Afterwards, revoke the host's token on the Sentinel side: sentinel host rotate-token <name> (or disable the host).
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 2; }

if systemctl list-unit-files sentinel-agent.service >/dev/null 2>&1; then
  systemctl disable --no-reload --now sentinel-agent.service 2>/dev/null || true
fi
rm -f /etc/systemd/system/sentinel-agent.service
rm -rf /etc/systemd/system/sentinel-agent.service.d
# systemd forgets the removed service at its next reload. Reload now only if no other unit has changes on disk that a
# reload would make current (as install.sh does).
waiting=$(systemctl show -p Id -p NeedDaemonReload '*' 2>/dev/null | awk 'BEGIN { RS = "" } /NeedDaemonReload=yes/ {
  n = split($0, lines, "\n"); id = ""
  for (i = 1; i <= n; i++) if (lines[i] ~ /^Id=/) id = substr(lines[i], 4)
  if (id != "" && id != "sentinel-agent.service") printf "%s ", id }') || waiting="?"
if [ -z "$waiting" ]; then systemctl daemon-reload; else echo "systemd not reloaded (other units wait for it): fine"; fi
rm -rf /opt/sentinel-agent /etc/sentinel-agent
id sentinel-agent >/dev/null 2>&1 && userdel sentinel-agent
getent group sentinel-agent >/dev/null && groupdel sentinel-agent
echo "sentinel-agent removed"
