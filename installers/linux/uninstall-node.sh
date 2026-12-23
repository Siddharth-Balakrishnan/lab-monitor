#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'Run as root' >&2; exit 1; }
systemctl disable --now lab-monitor-node.service || true
rm -f /etc/systemd/system/lab-monitor-node.service
systemctl daemon-reload
rm -rf /opt/lab-monitor-node
echo 'Heartbeat service and binaries removed. /var/lib/lab-monitor-node was preserved; central credential revocation is separate.'
