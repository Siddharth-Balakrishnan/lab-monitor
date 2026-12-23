#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root" >&2
  exit 1
fi

UNATTENDED=false
UPGRADE=false
if [[ ${1:-} == --unattended ]]; then UNATTENDED=true
elif [[ ${1:-} == --upgrade ]]; then UPGRADE=true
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

if [[ $UPGRADE == false && ( -z $LAB_ID || -z $NODE_URL || -z $CREDENTIAL_SOURCE ) ]]; then
  echo "Set LAB_MONITOR_LAB_ID, LAB_MONITOR_NODE_URL, and LAB_MONITOR_CREDENTIAL_SOURCE" >&2
  exit 2
fi
if [[ $UPGRADE == false && ! -f $CREDENTIAL_SOURCE ]]; then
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

echo "STEP:Creating persistent directories and ownership"
id lab-monitor &>/dev/null || useradd --system --home-dir /var/lib/lab-monitor --shell /usr/sbin/nologin lab-monitor
install -d -m 0700 -o lab-monitor -g lab-monitor /var/lib/lab-monitor
install -d -m 0755 /opt/lab-monitor
if [[ -x "$SCRIPT_DIR/runtime/bin/python3.12" && ! -x /opt/lab-monitor/runtime/bin/python3.12 ]]; then
  echo "STEP:Installing root-managed Python runtime"
  install -d -m 0755 -o root -g root /opt/lab-monitor/runtime
  cp -a "$SCRIPT_DIR/runtime/." /opt/lab-monitor/runtime/
  chown -R root:root /opt/lab-monitor/runtime
  chmod 0755 /opt/lab-monitor/runtime /opt/lab-monitor/runtime/bin /opt/lab-monitor/runtime/lib
  RUNTIME=/opt/lab-monitor/runtime/bin/python3.12
fi
runuser -u lab-monitor -- test -x "$RUNTIME" || { echo "Service account cannot execute Python runtime" >&2; exit 1; }
runuser -u lab-monitor -- "$RUNTIME" -c 'import ssl, venv; assert __import__("sys").version_info[:2] == (3, 12)' || { echo "Service account cannot use Python runtime" >&2; exit 1; }
if [[ $UPGRADE == false && $(realpath -- "$CREDENTIAL_SOURCE") != /var/lib/lab-monitor/credential ]]; then
  install -m 0600 -o lab-monitor -g lab-monitor "$CREDENTIAL_SOURCE" /var/lib/lab-monitor/credential
fi
echo "STEP:Installing application files"
VERSION=${LAB_MONITOR_VERSION:-source}
VERSION_SAFE=${VERSION//[^A-Za-z0-9_.-]/_}
install -d -m 0755 /opt/lab-monitor/versions
BUILD_VENV="/opt/lab-monitor/versions/.build-${VERSION_SAFE}-$$"
TARGET_VENV="/opt/lab-monitor/versions/${VERSION_SAFE}"
"$RUNTIME" -c 'import shutil,sys; shutil.rmtree(sys.argv[1],ignore_errors=True)' "$BUILD_VENV"
"$RUNTIME" -m venv "$BUILD_VENV"
echo "STEP:Installing dependencies from local wheelhouse"
if [[ -n ${LAB_MONITOR_WHEELHOUSE:-} ]]; then
  "$BUILD_VENV/bin/python" -m pip install --no-index --find-links "$LAB_MONITOR_WHEELHOUSE" "${LAB_MONITOR_PACKAGE_WHEEL:-lab-monitor[linux]}"
else
  "$BUILD_VENV/bin/python" -m pip install --upgrade "$SOURCE_DIR[linux]"
fi

echo "STEP:Validating application as service account"
runuser -u lab-monitor -- test -x "$BUILD_VENV/bin/python3.12" || { echo "Service account cannot execute application Python" >&2; exit 1; }
runuser -u lab-monitor -- "$BUILD_VENV/bin/python3.12" -c 'import agent, httpx, psutil, ssl; print(agent.__version__)' >/dev/null
runuser -u lab-monitor -- "$BUILD_VENV/bin/lab-monitor" --version
chown -R root:root "$BUILD_VENV"
if [[ ! -x "$TARGET_VENV/bin/python3.12" ]]; then mv "$BUILD_VENV" "$TARGET_VENV"; else "$RUNTIME" -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$BUILD_VENV"; fi
OLD_VENV=''
OLD_KIND=''
if [[ -L /opt/lab-monitor/venv ]]; then OLD_VENV=$(readlink /opt/lab-monitor/venv); OLD_KIND=link
elif [[ -d /opt/lab-monitor/venv ]]; then
  OLD_VENV="/opt/lab-monitor/versions/legacy-$(date +%s)-$$"
  OLD_KIND=directory
fi
NEXT_LINK="/opt/lab-monitor/.venv-$$"
ROLLBACK_ARMED=false
rollback_install() {
  result=$?
  if [[ $result -ne 0 && ${ROLLBACK_ARMED:-false} == true ]]; then
    systemctl stop lab-monitor.service 2>/dev/null || true
    if [[ -n "$OLD_VENV" ]]; then
      if [[ $OLD_KIND != directory || ! -d /opt/lab-monitor/venv ]]; then
        ln -sfn "$OLD_VENV" "$NEXT_LINK" && mv -Tf "$NEXT_LINK" /opt/lab-monitor/venv
      fi
      systemctl daemon-reload; systemctl restart lab-monitor.service || true
    else
      systemctl disable lab-monitor.service 2>/dev/null || true
      "$RUNTIME" -c 'from pathlib import Path; Path("/opt/lab-monitor/venv").unlink(missing_ok=True)'
    fi
  fi
}
trap rollback_install EXIT
ROLLBACK_ARMED=true
if systemctl is-active --quiet lab-monitor.service; then systemctl stop lab-monitor.service; fi
if [[ $OLD_KIND == directory ]]; then mv /opt/lab-monitor/venv "$OLD_VENV"; fi
ln -s "$TARGET_VENV" "$NEXT_LINK"
mv -Tf "$NEXT_LINK" /opt/lab-monitor/venv

INIT_ARGS=(--data-dir /var/lib/lab-monitor config init --lab "$LAB_ID" --node-url "$NODE_URL" --credential-file /var/lib/lab-monitor/credential)
if [[ $UPGRADE == false && -n $CA_BUNDLE ]]; then
  [[ -f $CA_BUNDLE && -r $CA_BUNDLE ]] || { echo "Configured CA bundle is not readable" >&2; exit 2; }
  if [[ $CA_BUNDLE != /var/lib/lab-monitor/node-ca.pem ]]; then
    install -m 0644 -o lab-monitor -g lab-monitor "$CA_BUNDLE" /var/lib/lab-monitor/node-ca.pem
  fi
  INIT_ARGS+=(--ca-bundle /var/lib/lab-monitor/node-ca.pem)
fi
if [[ -n $DISPLAY_NAME ]]; then INIT_ARGS+=(--name "$DISPLAY_NAME"); fi
if [[ -n $DEVICE_ID ]]; then INIT_ARGS+=(--device-id "$DEVICE_ID"); fi
if [[ $UPGRADE == true ]]; then
  echo "STEP:Validating existing machine configuration without changing identity"
  runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/python3.12 -c 'from pathlib import Path; from agent.core.config import load_config; c=load_config(Path("/var/lib/lab-monitor")); print(c.device_id)'
else
  echo "STEP:Saving machine configuration"
  runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor "${INIT_ARGS[@]}"
fi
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
if ! systemctl is-active --quiet lab-monitor.service; then
  echo "Agent service failed to start; restoring previous application version." >&2
  exit 1
fi
ROLLBACK_ARMED=false
trap - EXIT
echo "Service running"
for attempt in 1 2 3; do
  if [[ -f /var/lib/lab-monitor/heartbeat-state.json ]]; then break; fi
  sleep 2
done
runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor doctor || true
echo "Installed Lab Monitor. Historical data remains in /var/lib/lab-monitor."
