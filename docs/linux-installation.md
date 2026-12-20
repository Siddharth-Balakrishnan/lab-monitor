# Linux installation paths (Phase 5B)

The declared offline bundle targets Ubuntu/Debian x86-64 with **Python 3.12 and its `venv`/`pip` support already installed**, systemd, and an administrator account. It includes all Python dependency wheels. It does not bundle a Python runtime. Check `python3.12 -m venv /tmp/lab-monitor-check` before any system change, then remove that test directory. The package was built and installed into an isolated Python 3.12 test environment on Linux. Privileged systemd installation and native shutdown behavior remain unvalidated.

Online bootstrap, after an approved production signing public key is pinned and a release deployed:

```sh
curl -fsSL https://lab.cai-server.site/install.sh | sh
```

The bootstrap reads interactive input from `/dev/tty`, verifies signed manifests and the archive, and extracts to a temporary directory. It never needs Git or a private GitHub account. For a downloaded archive or USB, verify the signed manifest with `scripts/verify_release.py` and an independently trusted public key, extract the archive, then run `sh lab-monitor-0.5.1/install.sh`. The bundle creates a temporary UI venv from its wheelhouse and runs the Rich/Questionary installer. Unattended mode sets `LAB_MONITOR_UNATTENDED=1`, `LAB_MONITOR_ACCEPT=1`, and the existing `LAB_MONITOR_LAB_ID`, `LAB_MONITOR_NODE_URL`, and `LAB_MONITOR_CREDENTIAL_SOURCE` variables.

The wizard checks compatibility before changing the system, generates a stable UUID before enrollment, runs read-only connection diagnostics, confirms the plan, then calls the existing systemd installer. The system installer uses `pip install --no-index --find-links` against the bundled wheelhouse and preserves `/var/lib/lab-monitor`. A central outage or disconnected node does not prevent an explicitly accepted offline install. The running service's real heartbeat is checked after installation where available. The installer never creates a synthetic power event for testing.

For development from this source tree, set the three existing environment variables and run `sudo installers/linux/install.sh`. That path may use PyPI and is not an offline package. `--unattended` skips the terminal connection prompt. Upgrades use the existing config and must keep the same lab and node address. If an upgrade fails, inspect `systemctl status lab-monitor.service` and `/var/lib/lab-monitor/agent.log`, then rerun the previously verified offline bundle; do not delete ProgramData-equivalent local history or change UUID. The current script does not provide automatic binary rollback. Test upgrades in a disposable VM before production use.
