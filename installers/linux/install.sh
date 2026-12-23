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
DEVICE_ID=${LAB_MONITOR_DEVICE_ID:-}
CA_BUNDLE=${LAB_MONITOR_CA_BUNDLE:-}

if [[ -z $LAB_ID || -z $NODE_URL || -z $CREDENTIAL_SOURCE ]]; then
  echo "Set LAB_MONITOR_LAB_ID, LAB_MONITOR_NODE_URL, and LAB_MONITOR_CREDENTIAL_SOURCE" >&2
  exit 2
fi
if [[ ! -f $CREDENTIAL_SOURCE ]]; then
  echo "Credential source file missing" >&2
  exit 2
fi
# Prefer the release-bundled runtime. It is copied under /opt so the service
# never depends on an administrator's home directory or development venv.
RUNTIME=/usr/bin/python3.12
RUNTIME_CHECK=$RUNTIME
if [[ -x "$SCRIPT_DIR/runtime/bin/python3.12" ]]; then
  RUNTIME_CHECK="$SCRIPT_DIR/runtime/bin/python3.12"
  RUNTIME=/opt/lab-monitor/runtime/bin/python3.12
elif [[ ! -x $RUNTIME ]]; then
  echo "No trusted Python 3.12 runtime found (bundle runtime or /usr/bin/python3.12 required)" >&2
  exit 2
fi
"$RUNTIME_CHECK" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' || { echo "Python runtime is not 3.12" >&2; exit 2; }

echo "STEP:Stopping existing service if needed"
if systemctl is-active --quiet lab-monitor.service; then
  systemctl stop lab-monitor.service
fi
echo "STEP:Creating persistent directories and ownership"
id lab-monitor &>/dev/null || useradd --system --home-dir /var/lib/lab-monitor --shell /usr/sbin/nologin lab-monitor
install -d -m 0700 -o lab-monitor -g lab-monitor /var/lib/lab-monitor
install -d -m 0755 /opt/lab-monitor
if [[ -x "$SCRIPT_DIR/runtime/bin/python3.12" ]]; then
  echo "STEP:Installing root-managed Python runtime"
  install -d -m 0755 -o root -g root /opt/lab-monitor/runtime
  cp -a "$SCRIPT_DIR/runtime/." /opt/lab-monitor/runtime/
  chown -R root:root /opt/lab-monitor/runtime
  chmod 0755 /opt/lab-monitor/runtime /opt/lab-monitor/runtime/bin /opt/lab-monitor/runtime/lib
  RUNTIME=/opt/lab-monitor/runtime/bin/python3.12
fi
runuser -u lab-monitor -- test -x "$RUNTIME" || { echo "Service account cannot execute Python runtime" >&2; exit 1; }
runuser -u lab-monitor -- "$RUNTIME" -c 'import ssl, venv; assert __import__("sys").version_info[:2] == (3, 12)' || { echo "Service account cannot use Python runtime" >&2; exit 1; }
if [[ $(realpath -- "$CREDENTIAL_SOURCE") != /var/lib/lab-monitor/credential ]]; then
  install -m 0600 -o lab-monitor -g lab-monitor "$CREDENTIAL_SOURCE" /var/lib/lab-monitor/credential
fi
echo "STEP:Installing application files"
"$RUNTIME" -m venv --clear /opt/lab-monitor/venv
echo "STEP:Installing dependencies from local wheelhouse"
if [[ -n ${LAB_MONITOR_WHEELHOUSE:-} ]]; then
  /opt/lab-monitor/venv/bin/pip install --no-index --find-links "$LAB_MONITOR_WHEELHOUSE" "${LAB_MONITOR_PACKAGE_WHEEL:-lab-monitor[linux]}"
else
  /opt/lab-monitor/venv/bin/pip install --upgrade "$SOURCE_DIR[linux]"
fi

echo "STEP:Validating application as service account"
runuser -u lab-monitor -- test -x /opt/lab-monitor/venv/bin/python3.12 || { echo "Service account cannot execute application Python" >&2; exit 1; }
runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/python3.12 -c 'import agent, dbus_next, httpx, psutil, ssl; print(agent.__version__)' >/dev/null
runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --version

INIT_ARGS=(--data-dir /var/lib/lab-monitor config init --lab "$LAB_ID" --node-url "$NODE_URL" --credential-file /var/lib/lab-monitor/credential)
if [[ -n $CA_BUNDLE ]]; then
  [[ -f $CA_BUNDLE && -r $CA_BUNDLE ]] || { echo "Configured CA bundle is not readable" >&2; exit 2; }
  if [[ $CA_BUNDLE != /var/lib/lab-monitor/node-ca.pem ]]; then
    install -m 0644 -o lab-monitor -g lab-monitor "$CA_BUNDLE" /var/lib/lab-monitor/node-ca.pem
  fi
  INIT_ARGS+=(--ca-bundle /var/lib/lab-monitor/node-ca.pem)
fi
if [[ -n $DISPLAY_NAME ]]; then INIT_ARGS+=(--name "$DISPLAY_NAME"); fi
if [[ -n $DEVICE_ID ]]; then INIT_ARGS+=(--device-id "$DEVICE_ID"); fi
echo "STEP:Saving machine configuration"
runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor "${INIT_ARGS[@]}"
if [[ -n $DEVICE_ID ]]; then
  CONFIG_ID=$(runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/python3.12 -c 'import json; print(json.load(open("/var/lib/lab-monitor/config.json", encoding="utf-8"))["device_id"])')
  if [[ $CONFIG_ID != "$DEVICE_ID" ]]; then
    echo "Persistent device UUID does not match the enrolled UUID; service was not registered" >&2
    exit 1
  fi
fi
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
