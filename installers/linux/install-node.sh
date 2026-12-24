#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'Run as root' >&2; exit 1; }
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
STAGE=${LAB_MONITOR_NODE_STAGE_DIR:-}
WHEELHOUSE=${LAB_MONITOR_WHEELHOUSE:-}
VERSION=${LAB_MONITOR_VERSION:-}
APP=/opt/lab-monitor-node
DATA=/var/lib/lab-monitor-node
[[ -n $WHEELHOUSE && -n $VERSION ]] || { echo 'Verified bundle and version are required' >&2; exit 2; }
if [[ ! -f "$DATA/config.json" ]]; then
  [[ -n $STAGE && -f "$STAGE/config.json" && -f "$STAGE/pki/node-key.pem" && -f "$STAGE/pki/central-credential" ]] || { echo 'Completed authenticated node enrollment staging is required' >&2; exit 2; }
fi
RUNTIME=/opt/lab-monitor/runtime/bin/python3.12
if [[ -x "$SCRIPT_DIR/runtime/bin/python3.12" && ! -x "$RUNTIME" ]]; then
  install -d -m 0755 /opt/lab-monitor/runtime
  cp -a "$SCRIPT_DIR/runtime/." /opt/lab-monitor/runtime/
  chown -R root:root /opt/lab-monitor/runtime
elif [[ ! -x $RUNTIME ]]; then echo 'A root-managed Python 3.12 runtime is required' >&2; exit 2; fi
"$RUNTIME" -c 'import ssl,venv,sys; assert sys.version_info[:2] == (3,12)'
echo 'STEP:Creating heartbeat service identity and persistent storage'
id lab-monitor-node >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin lab-monitor-node
runuser -u lab-monitor-node -- test -x "$RUNTIME" || { echo 'Node service identity cannot execute the trusted runtime' >&2; exit 1; }
runuser -u lab-monitor-node -- "$RUNTIME" -c 'import ssl,venv,sys; assert sys.version_info[:2] == (3,12)' || { echo 'Node service identity cannot use the trusted runtime' >&2; exit 1; }
install -d -m 0700 -o lab-monitor-node -g lab-monitor-node "$DATA"
install -d -m 0755 -o root -g root "$APP/versions"
if [[ -n $STAGE && ! -f "$DATA/config.json" ]]; then
  cp -a "$STAGE/." "$DATA/"
  "$RUNTIME" "$SCRIPT_DIR/relocate_config.py" "$DATA/config.json" "$STAGE" "$DATA"
fi
if [[ -n $STAGE && -f "$DATA/config.json" ]]; then
  "$RUNTIME" - "$DATA/config.json" "$STAGE/config.json" <<'PY'
import json,sys
with open(sys.argv[1],encoding='utf-8') as f: active=json.load(f)
with open(sys.argv[2],encoding='utf-8') as f: incoming=json.load(f)
assert active.get('node_id')==incoming.get('node_id') and active.get('laboratory_id')==incoming.get('laboratory_id'), 'refusing to replace existing node identity'
PY
fi
chown -R lab-monitor-node:lab-monitor-node "$DATA"
if [[ -d "$DATA/pki" ]]; then
  chmod 0700 "$DATA/pki"
  find "$DATA/pki" -type f \( -name '*key*.pem' -o -name 'central-credential' -o -name 'enrollment-seed' \) -exec chmod 0600 {} +
fi
if [[ -f "$DATA/dashboard-auth.json" ]]; then chmod 0600 "$DATA/dashboard-auth.json"; fi
TARGET="$APP/versions/$VERSION"
if [[ ! -x "$TARGET/bin/python" ]]; then
  BUILD="$APP/.build-$VERSION-$$"
  rm -rf "$BUILD"
  echo 'STEP:Installing heartbeat service dependencies from offline wheelhouse'
  "$RUNTIME" -m venv "$BUILD"
  "$BUILD/bin/python" -m pip install --no-index --find-links "$WHEELHOUSE" "lab-monitor[node]==$VERSION" >/dev/null
  chown -R root:root "$BUILD"
  echo 'STEP:Validating heartbeat runtime before activation'
  runuser -u lab-monitor-node -- "$BUILD/bin/python" -c 'import cryptography,fastapi,httpx,uvicorn,jinja2,argon2,heartbeat_node.dashboard'
  runuser -u lab-monitor-node -- "$BUILD/bin/python" -m heartbeat_node.cli --version
  mv "$BUILD" "$TARGET"
fi
old_target=''
if [[ -L "$APP/current" ]]; then old_target=$(readlink "$APP/current")
elif [[ -d "$APP/venv" ]]; then old_target=/opt/lab-monitor-node/venv
fi
NEXT_LINK="$APP/.current-$$"
ln -s "$TARGET" "$NEXT_LINK"
mv -Tf "$NEXT_LINK" "$APP/current"
for script in "$TARGET"/bin/*; do
  if [[ -f "$script" && ! -L "$script" ]] && head -n1 "$script" | grep -F "$APP/.build-" >/dev/null; then
    sed -i "1s|^#!.*|#!/opt/lab-monitor-node/current/bin/python|" "$script"
  fi
done
chown -R lab-monitor-node:lab-monitor-node "$DATA"
echo 'STEP:Registering and starting heartbeat service'
install -m 0644 "$SCRIPT_DIR/lab-monitor-node.service" /etc/systemd/system/lab-monitor-node.service
systemctl daemon-reload
systemctl enable lab-monitor-node.service
if ! systemctl restart lab-monitor-node.service || ! systemctl is-active --quiet lab-monitor-node.service; then
  echo 'Heartbeat service failed to start; restoring prior application pointer.' >&2
  systemctl stop lab-monitor-node.service || true
  if [[ -n "$old_target" ]]; then ln -sfn "$old_target" "$NEXT_LINK"; mv -Tf "$NEXT_LINK" "$APP/current"; systemctl daemon-reload; systemctl restart lab-monitor-node.service || true; fi
  if [[ -z "$old_target" ]]; then systemctl disable lab-monitor-node.service || true; "$RUNTIME" -c 'from pathlib import Path; Path("/opt/lab-monitor-node/current").unlink(missing_ok=True)'; fi
  exit 1
fi
echo 'Heartbeat service is active; history remains in /var/lib/lab-monitor-node.'
