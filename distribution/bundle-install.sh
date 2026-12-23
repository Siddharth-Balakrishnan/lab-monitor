#!/bin/sh
set -eu
BUNDLE=${1:-$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)}
PYTHON=${LAB_MONITOR_PYTHON:-}
if [ -z "$PYTHON" ] && [ -x "$BUNDLE/runtime/bin/python3.12" ]; then
  PYTHON="$BUNDLE/runtime/bin/python3.12"
fi
PYTHON=${PYTHON:-python3.12}
"$PYTHON" -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))' || { echo 'Python 3.12 required' >&2; exit 2; }
TMP=$(mktemp -d "${TMPDIR:-/tmp}/lab-monitor-ui.XXXXXXXX")
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
"$PYTHON" -m venv "$TMP/venv"
"$TMP/venv/bin/pip" install --no-index --find-links "$BUNDLE/wheelhouse" 'lab-monitor[installer]' >/dev/null
if [ "${LAB_MONITOR_UNATTENDED:-0}" = 1 ]; then
  if [ "${LAB_MONITOR_DRY_RUN:-0}" = 1 ]; then
    "$TMP/venv/bin/python" -m installer.cli --bundle "$BUNDLE" --unattended --dry-run
  else
    "$TMP/venv/bin/python" -m installer.cli --bundle "$BUNDLE" --unattended
  fi
else
  "$TMP/venv/bin/python" -m installer.cli --bundle "$BUNDLE"
fi
