#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root" >&2
  exit 1
fi
systemctl disable --now lab-monitor.service || true
rm -f /etc/systemd/system/lab-monitor.service
systemctl daemon-reload
rm -rf /opt/lab-monitor
echo "Service removed. /var/lib/lab-monitor and its historical records were preserved."
