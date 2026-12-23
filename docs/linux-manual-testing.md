# Linux installation and native validation (Phase 1)

Use a disposable Ubuntu/Debian VM or dedicated test machine. These instructions have **not** been executed on the development host. A real shutdown/reboot is required to validate logind delivery; ordinary unit tests only simulate the signal.

## Prerequisites

- Linux x86_64 with systemd/logind, Python 3.12+ including `venv`, and network access to install Python dependencies.
- An administrator-provisioned device credential file and the Phase 2 node for network testing. See `node-operations.md`.
- A snapshot or backup before native power tests. Ensure no important work is running on the test machine.

## Install or update

From the project directory, set `LAB_MONITOR_LAB_ID=LAB-01`, `LAB_MONITOR_NODE_URL=https://your-node.example`, `LAB_MONITOR_CREDENTIAL_SOURCE=/path/to/token-file`, and optionally `LAB_MONITOR_DISPLAY_NAME='LAB-PC-01'`; then run `sudo -E bash installers/linux/install.sh`. The script creates an unprivileged service account, a private `/var/lib/lab-monitor` directory, a Python virtual environment under `/opt/lab-monitor`, and enables the systemd service. An existing config retains its device UUID; an update stops and restarts the service without writing a shutdown event. The script does not delete `events.jsonl` or mutable state. A changed laboratory ID is refused and requires an explicit migration plan.

Check `systemctl status lab-monitor.service`, `sudo ls -l /var/lib/lab-monitor`, and `sudo runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor status`. Review `agent.log` for a `logind watcher unavailable` error; that indicates degraded shutdown capture.

## Native test sequence

1. Record `device_id` from `config show` and copy `events.jsonl` to a separate test evidence location.
2. Restart only the service with `sudo systemctl restart lab-monitor.service`. Check that event count and startup ID have not changed; no shutdown event should appear.
3. Disconnect network on the VM. Confirm the service continues and `session-state.json` updates `last_known_active_at`; `events.jsonl` remains readable and `sync-state.json` retains pending events. Restore network and confirm pending IDs are acknowledged without deleting local history.
4. Restore network, then perform a **normal VM reboot**. After boot, inspect events: prior session should have one `shutdown`; new boot should have one `startup`; no `unexpected_shutdown` for the prior session.
5. On a separate disposable VM snapshot, force power off without guest shutdown. After boot, inspect events: prior session should have `unexpected_shutdown` with `last_known_active_at` and `exact_shutdown_at: null`; no fabricated confirmed shutdown.
6. Test normal poweroff, sleep/wake, logout, and a second service restart. Only poweroff/reboot should create confirmed shutdown, and sleep/logout/restart should not.
7. Re-run the installer with the same lab and changed display name. Confirm the device ID and historical event IDs remain unchanged.
8. Run `sudo bash installers/linux/uninstall.sh`. Confirm `/var/lib/lab-monitor/events.jsonl` and `config.json` remain. The script removes service installation and app files only.

`lab-monitor --version`, `status`, `config show`, `config set-name NAME`, `events list`, `events export --format csv --output /tmp/events.csv`, and `doctor` are available. `config show` redacts the credential path; commands do not print credential contents. For development, set `LAB_MONITOR_DATA_DIR` or use `--data-dir <path>`.

## Later native Ubuntu pilot evidence

The earlier Phase 1 procedure above was a planned validation checklist. A later 0.6.1 personal Ubuntu pilot has now reported native service-restart, node outage/recovery, real reboot, and offline normal shutdown/power-on synchronization results. See [Phase 7A.1 native Linux pilot validation](linux-pilot-validation.md) for evidence boundaries, the separate 93-test portable result, and lifecycle commands still pending approval. Unexpected power-loss recovery and cancelled logind shutdown requests remain unverified.

## Evidence and limitations

Record distro, systemd/logind version, Python version, boot IDs, event IDs and timestamps, service journal, and whether a delay inhibitor was held. Verify actual shutdown time budget and whether a canceled shutdown request can produce a notification. `PrepareForShutdown(true)` marks an OS-initiated shutdown request; behavior for every cancellation path remains unproven. The service writes locally and attempts bounded upload before releasing the inhibitor. Never use this procedure on the developer's active machine without explicit approval.

## Phase 5 shared installation checks

`installers/linux/install.sh` offers an interactive connection test after configuring the agent and before enabling the service. `--unattended` runs the same test in JSON mode and continues with a warning if the node is offline. After starting systemd, it checks service state and looks for the service's genuine heartbeat acknowledgment. `lab-monitor doctor` checks local storage and configuration; `lab-monitor test --verbose` adds bounded DNS, TCP, TLS, health, enrollment, and node-to-central checks. `lab-monitor test --json` is suitable for deployment automation. Do not treat a failed ICMP ping as evidence of node unavailability; this implementation uses DNS, TCP, and HTTP instead.
