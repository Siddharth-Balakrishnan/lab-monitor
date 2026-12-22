# Phase 7A.1 native Ubuntu pilot validation

## Evidence scope

The following results are for one personal Ubuntu x86_64 pilot using agent 0.6.1, reported by the user on 22/12/2026. They are native hardware observations, separate from portable pytest results:

- A bundled Python 3.12.16 runtime under `/opt`, the restricted `lab-monitor` account, and an enabled/active systemd service were used. A genuine authenticated heartbeat and event upload succeeded.
- A service restart left the exact local `events.jsonl` hash unchanged and added no duplicate startup or false shutdown.
- Stopping the assigned node left the agent running and local history intact. Diagnostics reported TCP failure; heartbeat and synchronization recovered after the node returned without restarting the agent.
- A real reboot recovered the agent and all four Docker containers with the four pilot volumes retained. The shutdown notification and new OS boot timestamp were recorded, the device UUID stayed stable, the power-session ID changed, and no false `unexpected_shutdown` was added.
- With the Linux node stopped, a normal shutdown and later physical power-on left events local. On reconnection, two pending events uploaded asynchronously: agent-to-node and node-to-central requests succeeded, the pending count reached zero, and the central dashboard showed five genuine records without visible duplicates. A temporary forwarding warning immediately after reconnect was cleared by automatic retry; forwarding ultimately succeeded, so the transient warning is not classified as a defect.

The five-event sequence included three startups and two normal OS shutdown notifications. Exact IDs, session IDs, hostname, and timestamps are omitted from this public repository to keep real machine history private. A shutdown event represents an OS shutdown notification, not a measured physical power-off time. These observations do not validate unexpected power loss or shutdown cancellation.

### Cross-tier inspection

Read-only inspection found five unique JSONL events on the Linux node and five on central. Their event ID sets, original UTC timestamps, and power-session IDs matched exactly across those two tiers; each ID occurred once. The node's central-forwarding backlog was zero. `lab-monitor.service` was active and enabled, and all four Docker containers were healthy.

The originating `/var/lib/lab-monitor` directory is owned by `lab-monitor` with mode 0700. The development account lacked read access, and noninteractive sudo authentication was unavailable during this inspection. The user supplied native evidence that the agent had five retained events and zero pending after recovery, but a direct source-agent file/ID re-read was not possible in this session. To inspect on the pilot host without printing records or credentials, run:

```sh
sudo -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor status
```

For a local-only detailed review, `events list` prints raw history and must not be copied into Git, public issue reports, or shared terminal transcripts.

## Development release 0.6.2

The newer 0.6.2 Linux x86_64 bundle is for local lifecycle testing only. It was signed by the existing development Ed25519 key, not a production key, and is not published or advertised by a deployed stable manifest. The builder's local-only `stable.json` points to 0.6.2 inside the private pilot release directory; that directory and its credentials/keys remain outside Git. Its local path is:

```text
${XDG_DATA_HOME:-$HOME/.local/share}/lab-monitor/pilot-releases/0.6.2/
```

The archive is 73,556,566 bytes with SHA-256 `e6935ee8f9f98b7f5d40407576076670770102c575ff3f4758edd285913cb8ed`. Signature, signed manifest, archive integrity, safe extraction, bundled Python runtime, offline wheel installation, and `lab-monitor --version` were verified. The runtime and dependency wheels require no target-side PyPI access.

## Backup and lifecycle gate

The following are **prepared commands only**. Run them only after explicit approval for service changes on this host. Do not use `docker compose down -v` or remove `/var/lib/lab-monitor`. Verify and safely extract the package before stopping the running service:

```sh
RELEASE_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/lab-monitor/pilot-releases"
RELEASE_DIR="$RELEASE_ROOT/0.6.2"
TRUSTED_KEY="$HOME/.config/lab-monitor-dev-signing/phase7a1-dev-public.pem"
python3 scripts/verify_release.py --directory "$RELEASE_DIR" --trusted-key "$TRUSTED_KEY"
EXTRACT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-monitor-0.6.2.XXXXXX")"
.venv/bin/python -c 'import sys; from pathlib import Path; from installer.release import safe_extract; safe_extract(Path(sys.argv[1]), Path(sys.argv[2]))' \
  "$RELEASE_DIR/lab-monitor-0.6.2-linux-x64.tar.gz" "$EXTRACT_DIR"
BUNDLE="$EXTRACT_DIR/lab-monitor-0.6.2"
DEVICE_ID="$(sudo /opt/lab-monitor/venv/bin/python3.12 -c 'import json; print(json.load(open("/var/lib/lab-monitor/config.json", encoding="utf-8"))["device_id"])')"
```

Then, during the approved lifecycle window, stop the service and make a root-only backup. The archive contains the device credential; keep the backup directory root-only and never add it to Git. Record the event hash after stopping the service:

```sh
sudo systemctl stop lab-monitor.service
sudo install -d -m 0700 /var/backups/lab-monitor
BACKUP="/var/backups/lab-monitor/data-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
sudo tar --acls --xattrs --numeric-owner -C /var/lib -czf "$BACKUP" lab-monitor
sudo chmod 0600 "$BACKUP"
EVENTS_BEFORE="$(sudo sha256sum /var/lib/lab-monitor/events.jsonl | cut -d' ' -f1)"
```

The **upgrade** command below supplies the current lab, loopback pilot node, existing credential path, and existing UUID. It omits a display-name override so the saved name is retained. It installs only from the verified bundle wheelhouse, then re-registers/restarts systemd:

```sh
sudo /usr/bin/env -u LAB_MONITOR_DISPLAY_NAME \
  LAB_MONITOR_LAB_ID=LAB-LINUX \
  LAB_MONITOR_NODE_URL=http://127.0.0.1:8201 \
  LAB_MONITOR_CREDENTIAL_SOURCE=/var/lib/lab-monitor/credential \
  LAB_MONITOR_DEVICE_ID="$DEVICE_ID" \
  LAB_MONITOR_WHEELHOUSE="$BUNDLE/wheelhouse" \
  LAB_MONITOR_PACKAGE_WHEEL='lab-monitor[linux]==0.6.2' \
  /usr/bin/bash "$BUNDLE/system-install.sh" --unattended
```

Immediately verify, without printing credentials:

```sh
systemctl is-enabled lab-monitor.service
systemctl is-active lab-monitor.service
sudo -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor doctor
sudo -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor status
sudo sha256sum /var/lib/lab-monitor/events.jsonl
test "$EVENTS_BEFORE" = "$(sudo sha256sum /var/lib/lab-monitor/events.jsonl | cut -d' ' -f1)"
```

Compare the event-file hash to a protected pre-upgrade hash, confirm the UUID/lab/event count/power-session are unchanged, and check that pending count is zero or that any pre-existing retry backlog is still present. The service may advance the last-active checkpoint during its normal run, so verify power-session continuity rather than requiring `session-state.json`'s checkpoint timestamp to stay byte-identical. Confirm the genuine heartbeat and forwarding recovery in the dashboard. Do not perform a reboot/shutdown as part of this installer lifecycle test.

### Rollback

Keep the already verified 0.6.1 bundle available. If the 0.6.2 application fails, verify/extract that immutable 0.6.1 bundle with the same development public key, then repeat the install command above with `BUNDLE` set to the extracted 0.6.1 directory and `LAB_MONITOR_PACKAGE_WHEEL='lab-monitor[linux]==0.6.1'`. Use the same UUID, lab, node URL, and credential file. Do not restore an older data backup over newer events unless data corruption has been confirmed; the normal rollback changes application files only.

### Uninstall and reinstall

After separately approved testing, the explicit uninstaller removes the systemd service and `/opt/lab-monitor` application/runtime files. It leaves `/var/lib/lab-monitor`—including UUID, config, credential, event JSONL, sync state, and power-session state—untouched:

```sh
sudo /usr/bin/bash "$BUNDLE/system-uninstall.sh"
```

Verify the service is absent and confirm `/var/lib/lab-monitor` remains. To **reinstall** (this is not an upgrade), run the same 0.6.2 install command above using the `DEVICE_ID` captured before uninstall. The existing config makes the planner treat it as an existing identity and preserves the saved display name and credential. Confirm one unchanged startup event for the current OS boot and no shutdown event. If uninstall has already happened, retrieve the retained ID before launching the install command:

```sh
DEVICE_ID="$(sudo /usr/bin/python3 -c 'import json; print(json.load(open("/var/lib/lab-monitor/config.json", encoding="utf-8"))["device_id"])')"
```

There is no data purge in the normal uninstaller. Destructive data removal is intentionally not included in this procedure.

To repeat the three-tier read-only check after reconnecting the pilot services, run this from the repository root. It prints only counts, match results, and pending counts; it does not print device UUIDs, event IDs, credentials, hostnames, or raw events:

```sh
sudo python3 scripts/verify_pilot_tiers.py
```

## Still-open acceptance gates

- Direct read-only comparison of local agent JSONL IDs/session IDs against the five node/central records; noninteractive sudo was unavailable during this turn.
- Native installer upgrade and uninstall/reinstall test on this host (pending explicit approval), including config/credential/hash comparisons.
- Agent shutdown cancellation after `PrepareForShutdown(true)`, abrupt power-loss recovery, and any other logind/systemd versions or Linux distributions.
- Production HTTPS/TLS validation, validated release-key deployment, Windows/macOS native gates, Docker persistence stress testing, CAI deployment, and broad rollout.
