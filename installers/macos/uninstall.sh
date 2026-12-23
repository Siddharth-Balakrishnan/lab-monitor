#!/bin/sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo 'Run with administrator privileges' >&2; exit 1; }
launchctl bootout system/edu.rit.labmonitor.agent >/dev/null 2>&1 || true
rm -f '/Library/LaunchDaemons/edu.rit.labmonitor.agent.plist'
rm -rf '/Library/LabMonitor'
echo 'Service and binaries removed. /Library/Application Support/LabMonitor remains intact.'
