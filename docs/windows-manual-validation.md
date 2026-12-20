# Native Windows validation checklist

Use a disposable Windows 10 and Windows 11 x86-64 VM with snapshots and a separate lab node. Obtain explicit authorization before installing, stopping services, rebooting, or powering off any real machine. Record OS build, installer hash, service account, node version, and UTC event IDs in each run.

1. Fresh offline install: display generated UUID, provision its credential, run Test Connection offline and online, confirm install continues offline and ProgramData ACLs restrict the credential. Confirm CLI output and JSON diagnostics redact the token.
2. Before login: boot VM and confirm `LabMonitorAgent` runs under LocalService, writes one startup, checkpoints active time, and sends a genuine acknowledged heartbeat when node is reachable.
3. Service stop/restart and upgrade: use SCM and installer while Windows remains powered on. Confirm neither creates startup/shutdown history; UUID, config, credential, JSONL, and sync state remain identical.
4. Full reboot and normal shutdown: capture actual SCM control delivery, event timestamp source, fsync completion, bounded sync duration, and subsequent startup. Confirm no duplicate events.
5. Fast Startup enabled then disabled: perform actual Windows shutdown and subsequent power-on in each mode. Verify new user-visible startup even if kernel boot time is retained; compare power-session IDs. Do not change policy automatically.
6. Sleep/wake and hibernate/resume: ensure no false startup, shutdown, or unexpected-shutdown records. Check that a long sleep does not cause incorrect boot identity from clock adjustments.
7. Abrupt VM power-off: after an active checkpoint, cut VM power and reboot. Confirm an unexpected-shutdown event with last-known-active time, discovery time, and `exact_shutdown_at: null`; no fabricated exact shutdown time.
8. Network outage: shut down while the node is unreachable, then reconnect and boot. Verify bounded shutdown, retained local events, later acknowledgment, and node/central history without duplication. Repeat with central down: agent-to-node success should continue and diagnostics should warn on forwarding.
9. Session/control corner cases: try canceled shutdown where possible, user logout, lock screen, service crash/recovery, and installer repair. Log any false shutdown, especially preshutdown cancellation; do not delete append-only records.
10. Uninstall: confirm service and binaries removed, ProgramData history and credential retained. Reinstall and confirm device UUID and history survive.
11. Dashboard: verify Windows OS label, live state, lab membership, offline/unknown state, and historical timeline. Confirm no direct agent-to-central connection.

Native tests must also verify Inno compilation, PyInstaller output, ACLs, Windows service startup before login, preshutdown callback delivery, Windows Fast Startup behavior, and installer Test Connection UI. Portable Linux tests establish only simulated state-machine behavior.
