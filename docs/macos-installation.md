# Intel macOS preparation

Phase 6 provides an Intel macOS adapter, system LaunchDaemon, offline installer path, and portable tests. It is **not a validated macOS release**. No macOS artifact is published in the stable manifest.

The proposed initial validation target is Intel macOS 15 with Python 3.12, `venv`/`pip`, compatible x86_64 wheels, and a separately trusted OpenSSL 3 executable. macOS 15 support remains unclaimed until native tests pass. Other macOS versions are unclaimed. Apple Silicon is outside scope.

Data: `/Library/Application Support/LabMonitor/`. Binaries: `/Library/LabMonitor/`. Service: `/Library/LaunchDaemons/edu.rit.labmonitor.agent.plist`, running as `_labmonitor`. The system installer requires administrator rights. It preserves data, device UUID, credential, and JSONL records on upgrade and uninstall. It installs only from the bundled wheelhouse using `pip --no-index`.

The offline archive convention is `lab-monitor-VERSION-macos-intel.tar.gz`. A native Intel build host must run `python3.12 scripts/build_macos_release.py --version VERSION --output DIRECTORY`; then complete wheel compatibility, install, signature, and power-event validation before producing a signed manifest. Python 3.12 remains an explicit prerequisite. The source bootstrap will reject macOS until a signed manifest contains an approved Intel artifact; it additionally requires OpenSSL 3 because Apple-provided LibreSSL must not be assumed to support this Ed25519 verification workflow.

The installer supports the shared configuration, enrollment, diagnostics, offline continuation, upgrade, and read-only status flow. For a native installation, use a verified bundle's `install.sh`; `LAB_MONITOR_UNATTENDED=1` plus the documented environment variables enables unattended installation. The service management command is `launchctl print system/edu.rit.labmonitor.agent`. Run `lab-monitor test --verbose` and inspect `heartbeat-state.json` for genuine service acknowledgment.

## Native validation checklist

On a disposable Intel macOS 15 VM or machine, with separate approval for service installation and power operations:

1. Verify Python 3.12, pip/venv, OpenSSL 3, x86_64 wheels, and signed archive verification offline.
2. Install before user login; confirm the LaunchDaemon starts, runs as `_labmonitor`, and records one startup.
3. Verify credentials are readable only by the service identity and administrators; inspect ownership and mode of every state and log file.
4. Restart and stop/start the LaunchDaemon; confirm no startup or shutdown events are added.
5. Test user logout, sleep/wake, hibernation, genuine restart, and genuine shutdown; inspect boot UUID and event timestamps.
6. Disconnect the node, restart, reconnect, and verify all local records remain and pending events synchronize once.
7. Abruptly power off a disposable VM. Confirm the next boot has a new startup and leaves the previous ending unconfirmed; exact power-off time is unknown.
8. Upgrade, then uninstall. Confirm UUID, credentials, config, session/sync state, and historical JSONL survive.
9. Validate TLS trust with an internal CA, diagnostics, node receipt, central forwarding, and dashboard visibility.
10. Validate file locking, interrupted JSONL writes, and launchd KeepAlive after a crash.

Confirmed shutdown capture is not supported until a reliable system-context mechanism is identified and tested. Do not treat LaunchDaemon SIGTERM as a power event.
