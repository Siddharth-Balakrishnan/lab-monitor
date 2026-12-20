#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root" >&2
  exit 1
fi

UNATTENDED=false
if [[ ${1:-} == --unattended ]]; then UNATTENDED=true
elif [[ $# -gt 0 ]]; then echo "Usage: install.sh [--unattended]" >&2; exit 2
fi
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SOURCE_DIR=$(cd -- "$SCRIPT_DIR/../.." && pwd)
LAB_ID=${LAB_MONITOR_LAB_ID:-}
NODE_URL=${LAB_MONITOR_NODE_URL:-}
DISPLAY_NAME=${LAB_MONITOR_DISPLAY_NAME:-}
CREDENTIAL_SOURCE=${LAB_MONITOR_CREDENTIAL_SOURCE:-}

if [[ -z $LAB_ID || -z $NODE_URL || -z $CREDENTIAL_SOURCE ]]; then
  echo "Set LAB_MONITOR_LAB_ID, LAB_MONITOR_NODE_URL, and LAB_MONITOR_CREDENTIAL_SOURCE" >&2
  exit 2
fi
if [[ ! -f $CREDENTIAL_SOURCE ]]; then
  echo "Credential source file missing" >&2
  exit 2
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "Python 3.12 or later is required" >&2
  exit 2
fi

echo "STEP:Stopping existing service if needed"
if systemctl is-active --quiet lab-monitor.service; then
  systemctl stop lab-monitor.service
fi
echo "STEP:Creating persistent directories and ownership"
id lab-monitor &>/dev/null || useradd --system --home-dir /var/lib/lab-monitor --shell /usr/sbin/nologin lab-monitor
install -d -m 0700 -o lab-monitor -g lab-monitor /var/lib/lab-monitor
install -d -m 0755 /opt/lab-monitor
if [[ $(realpath -- "$CREDENTIAL_SOURCE") != /var/lib/lab-monitor/credential ]]; then
  install -m 0600 -o lab-monitor -g lab-monitor "$CREDENTIAL_SOURCE" /var/lib/lab-monitor/credential
fi
echo "STEP:Installing application files"
python3 -m venv /opt/lab-monitor/venv
echo "STEP:Installing dependencies from local wheelhouse"
if [[ -n ${LAB_MONITOR_WHEELHOUSE:-} ]]; then
  /opt/lab-monitor/venv/bin/pip install --no-index --find-links "$LAB_MONITOR_WHEELHOUSE" "${LAB_MONITOR_PACKAGE_WHEEL:-lab-monitor[linux]}"
else
  /opt/lab-monitor/venv/bin/pip install --upgrade "$SOURCE_DIR[linux]"
fi

INIT_ARGS=(--data-dir /var/lib/lab-monitor config init --lab "$LAB_ID" --node-url "$NODE_URL" --credential-file /var/lib/lab-monitor/credential)
if [[ -n $DISPLAY_NAME ]]; then INIT_ARGS+=(--name "$DISPLAY_NAME"); fi
echo "STEP:Saving machine configuration"
runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor "${INIT_ARGS[@]}"
if [[ $UNATTENDED == false ]]; then
  read -r -p "Test node connection now? [Y/n] " TEST_REPLY
  if [[ ! $TEST_REPLY =~ ^[Nn]$ ]]; then
    runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor test --verbose || echo "Connection test reported failures; installation continues for offline operation."
  fi
else
  runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor test --json || echo "Connection test reported failures; installation continues for offline operation."
fi
echo "STEP:Registering systemd service"
install -m 0644 "$SCRIPT_DIR/lab-monitor.service" /etc/systemd/system/lab-monitor.service
systemctl daemon-reload
systemctl enable lab-monitor.service
echo "STEP:Starting systemd service"
systemctl restart lab-monitor.service
systemctl is-active --quiet lab-monitor.service && echo "Service running" || echo "WARNING: service is not running"
for attempt in 1 2 3; do
  if [[ -f /var/lib/lab-monitor/heartbeat-state.json ]]; then break; fi
  sleep 2
done
runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor doctor || true
echo "Installed Lab Monitor. Historical data remains in /var/lib/lab-monitor."
