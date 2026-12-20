#!/bin/sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo 'Run with administrator privileges' >&2; exit 1; }
[ "$(uname -s):$(uname -m)" = 'Darwin:x86_64' ] || { echo 'Intel macOS required' >&2; exit 2; }
PYTHON=${LAB_MONITOR_PYTHON:-python3.12}
"$PYTHON" -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))' || { echo 'Python 3.12 required' >&2; exit 2; }
: "${LAB_MONITOR_LAB_ID:?missing lab ID}" "${LAB_MONITOR_NODE_URL:?missing node URL}" "${LAB_MONITOR_CREDENTIAL_SOURCE:?missing credential file}" "${LAB_MONITOR_WHEELHOUSE:?missing offline wheelhouse}"
[ -f "$LAB_MONITOR_CREDENTIAL_SOURCE" ] || { echo 'Credential source missing' >&2; exit 2; }
HERE=$(CDPATH= cd "$(dirname "$0")" && pwd)
DATA='/Library/Application Support/LabMonitor'
APP='/Library/LabMonitor'
PLIST='/Library/LaunchDaemons/edu.rit.labmonitor.agent.plist'
echo 'STEP:Stopping existing service if needed'
launchctl bootout system/edu.rit.labmonitor.agent >/dev/null 2>&1 || true
echo 'STEP:Creating persistent directories and ownership'
if ! id _labmonitor >/dev/null 2>&1; then
  NEXT_UID=$(dscl . -list /Users UniqueID | awk '$2 >= 500 && $2 < 600 { if ($2 > m) m=$2 } END { print m+1 }')
  dscl . -create /Users/_labmonitor
  dscl . -create /Users/_labmonitor UniqueID "$NEXT_UID"
  dscl . -create /Users/_labmonitor PrimaryGroupID 20
  dscl . -create /Users/_labmonitor UserShell /usr/bin/false
  dscl . -create /Users/_labmonitor NFSHomeDirectory /var/empty
fi
install -d -m 0700 -o _labmonitor -g staff "$DATA"
install -d -m 0755 -o root -g wheel "$APP"
if [ "$LAB_MONITOR_CREDENTIAL_SOURCE" != "$DATA/credential" ]; then
  install -m 0600 -o _labmonitor -g staff "$LAB_MONITOR_CREDENTIAL_SOURCE" "$DATA/credential"
fi
echo 'STEP:Installing application files'
"$PYTHON" -m venv "$APP/venv"
echo 'STEP:Installing dependencies from local wheelhouse'
"$APP/venv/bin/pip" install --no-index --find-links "$LAB_MONITOR_WHEELHOUSE" "${LAB_MONITOR_PACKAGE_WHEEL:?missing package version}"
echo 'STEP:Saving machine configuration'
set -- --data-dir "$DATA" config init --lab "$LAB_MONITOR_LAB_ID" --node-url "$LAB_MONITOR_NODE_URL" --credential-file "$DATA/credential"
if [ -n "${LAB_MONITOR_DISPLAY_NAME:-}" ]; then set -- "$@" --name "$LAB_MONITOR_DISPLAY_NAME"; fi
sudo -u _labmonitor "$APP/venv/bin/lab-monitor" "$@"
echo 'STEP:Registering native service'
install -m 0644 -o root -g wheel "$HERE/edu.rit.labmonitor.agent.plist" "$PLIST"
plutil -lint "$PLIST"
echo 'STEP:Starting native service'
launchctl bootstrap system "$PLIST"
launchctl kickstart -k system/edu.rit.labmonitor.agent
launchctl print system/edu.rit.labmonitor.agent
