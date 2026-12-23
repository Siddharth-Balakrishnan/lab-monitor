# Linux installation paths

Linux x86-64 offline bundles target Ubuntu/Debian with systemd and an administrator account. The development 0.6.3 bundle includes a relocatable Python 3.12 runtime and all dependency wheels; it does not depend on Python under an administrator's home directory. The installer installs the runtime under `/opt/lab-monitor/runtime/`, creates `/opt/lab-monitor/venv` from it, and checks runtime imports and CLI execution as the `lab-monitor` account before enabling the service. An existing `/usr/bin/python3.12` can be used when no bundled runtime is present. No Python installation is needed on the target for a bundle that contains `runtime/`.

Online bootstrap, after an approved production signing public key is pinned and a release deployed:

```sh
curl -fsSL https://lab.cai-server.site/install.sh | sh
```

The bootstrap reads interactive input from `/dev/tty`, verifies signed manifests and the archive, and extracts to a temporary directory. It never needs Git or a private GitHub account. For a downloaded archive or USB, verify the signed manifest with `scripts/verify_release.py` and an independently trusted public key, extract the archive, then run `sh lab-monitor-VERSION/install.sh`. The bundle creates a temporary UI venv from its wheelhouse and runs the Rich/Questionary installer. Unattended mode sets `LAB_MONITOR_UNATTENDED=1`, `LAB_MONITOR_ACCEPT=1`, and the existing `LAB_MONITOR_LAB_ID`, `LAB_MONITOR_NODE_URL`, and `LAB_MONITOR_CREDENTIAL_SOURCE` variables.

The wizard checks compatibility before changing the system, generates or accepts a stable UUID before enrollment, runs read-only connection diagnostics, confirms the plan, then calls the systemd installer. The device UUID and optional `LAB_MONITOR_CA_BUNDLE` path are forwarded through interactive and unattended installer paths. A selected CA PEM is copied to `/var/lib/lab-monitor/node-ca.pem` and configured as `tls_ca_file`, so HTTPX verifies an internal HTTPS node with that trusted root. No TLS verification bypass is used. The system installer uses `pip install --no-index --find-links` against the bundled wheelhouse and preserves `/var/lib/lab-monitor`. A central outage or disconnected node does not prevent an explicitly accepted offline install. The running service's real heartbeat is checked after installation where available. The installer never creates a synthetic power event for testing.

### Recover an installation that points into an administrator home

This command is for the current local pilot only. It verifies the development-signed 0.6.1 bundle, safely extracts it, then invokes the installer with the existing enrolled UUID and credential path. It recreates only `/opt/lab-monitor/venv` and runtime files; it preserves `/var/lib/lab-monitor` and refuses to register the service if its configured UUID differs. Run it from the project root after reviewing the displayed operations. It requires sudo and must not be used as a production release command.

```sh
set -eu
RELEASE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/lab-monitor/pilot-releases/0.6.1"
TRUSTED_KEY="${XDG_CONFIG_HOME:-$HOME/.config}/lab-monitor-dev-signing/phase7a1-dev-public.pem"
python3 scripts/verify_release.py --directory "$RELEASE_DIR" --trusted-key "$TRUSTED_KEY"
EXTRACT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-monitor-recovery.XXXXXX")"
.venv/bin/python -c 'import sys; from pathlib import Path; from installer.release import safe_extract; safe_extract(Path(sys.argv[1]), Path(sys.argv[2]))' \
  "$RELEASE_DIR/lab-monitor-0.6.1-linux-x64.tar.gz" "$EXTRACT_DIR"
BUNDLE="$EXTRACT_DIR/lab-monitor-0.6.1"
read -r -p 'Existing enrolled device UUID: ' LAB_MONITOR_DEVICE_ID
sudo /usr/bin/env \
  LAB_MONITOR_LAB_ID=LAB-LINUX \
  LAB_MONITOR_NODE_URL=http://127.0.0.1:8201 \
  LAB_MONITOR_DISPLAY_NAME="$(hostname)" \
  LAB_MONITOR_DEVICE_ID="$LAB_MONITOR_DEVICE_ID" \
  LAB_MONITOR_CREDENTIAL_SOURCE="$HOME/.config/lab-monitor/credentials/$LAB_MONITOR_DEVICE_ID" \
  LAB_MONITOR_WHEELHOUSE="$BUNDLE/wheelhouse" \
  LAB_MONITOR_PACKAGE_WHEEL='lab-monitor[linux]==0.6.1' \
  /usr/bin/bash "$BUNDLE/system-install.sh" --unattended
```

The credential value is never passed on the command line. The installer copies the existing credential file with restricted ownership and mode. It uses the bundle runtime, not the project venv or administrator home, for the service environment. Check `systemctl is-enabled --quiet lab-monitor.service`, `systemctl is-active --quiet lab-monitor.service`, `sudo -u lab-monitor /opt/lab-monitor/venv/bin/lab-monitor doctor`, and `sudo -u lab-monitor /opt/lab-monitor/venv/bin/lab-monitor test --verbose` after it completes. The user later confirmed the 0.6.1 recovery install, active/enabled service, genuine heartbeat acknowledgment, and startup event synchronization. See `linux-pilot-validation.md` for later native evidence and the prepared 0.6.2 lifecycle procedure.

For development from this source tree, set the installer variables and run `sudo installers/linux/install.sh`. That path may use PyPI and is not an offline package. `--unattended` skips the terminal connection prompt. Upgrades use the existing config and must keep the same lab and node address. If an upgrade fails, inspect `systemctl status lab-monitor.service` and `/var/lib/lab-monitor/agent.log`, then rerun the previously verified offline bundle; do not delete local history or change UUID. The script does not provide automatic binary rollback. Test upgrades in a disposable VM before production use.
