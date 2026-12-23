# Phase 7A.1 pilot preparation

This procedure prepares a small pilot for **one** Ubuntu computer. It does not authorize installation or reboot/shutdown testing. Use only after the operator approves the specific host, install window, and power test. No live CAI server, DNS, Nginx, firewall, or public endpoint has been changed. Windows and macOS enrollment is not authorized by this guide.

## What the dashboard displays

The central dashboard uses the central service's file-backed `CentralStore`. Fresh central storage has zero laboratories, devices, and events; there are no production seed records. A device becomes visible when an authenticated node snapshot or accepted historical event registers its stable UUID. `ONLINE` derives from fresh agent heartbeats carried in a complete node snapshot. Historical startup/shutdown entries come from agent JSONL events forwarded by that node. The dashboard polls every 15 seconds and keeps its current content on refresh failure.

Device membership changes for an already registered laboratory update the catalog revision. Open dashboard pages automatically reload on the next poll when the revision changes, retaining the existing URL filters. This makes a new device visible after node provisioning/restart and its next central snapshot. A new laboratory still requires central credential/lab provisioning and central restart because the current CLI exclusively locks the central data directory and there are no authenticated mutation endpoints. No dashboard-based registration is implemented.

The minimal future dashboard provisioning proposal is an authenticated central-admin API operation to register a lab ID/name/node UUID, generate a random node token once, atomically update the central credential/lab files and live in-memory store, and return the token exactly once over HTTPS. It should include CSRF protection for browser use, audit-safe logs without token values, validation, and tests for concurrent registration and restart recovery. Device tokens should remain provisioned through the assigned node CLI or a separately scoped node-admin API, never through central admin credentials. This mutation scope is not implemented here.

## Pilot topology

`infrastructure/compose.pilot.yaml` prepares central plus three independent node containers:

| Laboratory | Display name | Host proxy port | Container identity |
| --- | --- | ---: | ---: |
| `LAB-LINUX` | CAI Linux Laboratory | 8201 | UID 10011 |
| `LAB-MAC` | Mac Laboratory | 8202 | UID 10012 |
| `LAB-TEST` | Testing Laboratory | 8203 | UID 10013 |

Central uses loopback port 8100 and UID 10002. The nodes each have their own named persistent volume, container UID, config, credentials, devices, logs, and forwarding state. Their central connection uses the Compose-only `http://central:8100` route and central-specific node credential. Host-published service ports bind to `127.0.0.1`; host Nginx can proxy them after approval. Docker's internal network is isolated from direct public ingress. Protect the Docker host and firewall, allow HTTPS only through the reviewed proxy, and test each lab's route from its actual network before enrollment. Same-server containers do not prove that the CAI, Mac, or Windows lab networks can reach one another.

The `pilot-secrets/` mounts below are runtime provisioning files, not application history. Create them with mode 0700 and files with mode 0600; assign directory ownership to the relevant container UID (`10002`, `10011`, `10012`, or `10013`). Each node receives only its own secret directory. The central admin token stays central-only. Remove one-time node enrollment-token copies from the central staging directory after secure transfer; nodes retain token hashes. Keep a separately protected backup of credentials and all persistent volumes. Do not run `down -v`.

The local development setup completed on the Ubuntu development host has the central dashboard at `http://127.0.0.1:8100/login`, with node health URLs at `http://127.0.0.1:8201/health`, `:8202/health`, and `:8203/health`. All ports are loopback-only. To read the central administrator credential directly into a local terminal, run:

```sh
cd /path/to/LabMonitor
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml exec central cat /run/provisioning/central-admin.token
```

Do not paste this output into logs, chat, screenshots, or a terminal transcript. The genuine dashboard screenshot is stored outside the repository at `$XDG_DATA_HOME/lab-monitor/pilot-dashboard-local.png`; it contains no registered computer or event sample data. Development credentials and volumes are local-only and are ignored by Git.

## Provisioning commands

Run these on an approved Docker host after staging the project and creating the restricted secret directories. Do not put token contents in shell commands. The CLI writes freshly generated credentials to files.

```sh
cd /path/to/LabMonitor/infrastructure
umask 077
mkdir -p pilot-secrets/central pilot-secrets/linux pilot-secrets/mac pilot-secrets/test
chmod 700 pilot-secrets pilot-secrets/central pilot-secrets/linux pilot-secrets/mac pilot-secrets/test
sudo chown 10002:10002 pilot-secrets/central
sudo chown 10011:10011 pilot-secrets/linux
sudo chown 10012:10012 pilot-secrets/mac
sudo chown 10013:10013 pilot-secrets/test
docker compose -f compose.pilot.yaml build

# Initialize central and separate node identities before starting services.
docker compose -f compose.pilot.yaml run --rm central lab-monitor-central --data-dir /data init --admin-token-file /run/provisioning/central-admin.token
docker compose -f compose.pilot.yaml run --rm node-linux lab-monitor-node --data-dir /data init --lab LAB-LINUX --admin-token-file /run/provisioning/node-admin.token
docker compose -f compose.pilot.yaml run --rm node-mac lab-monitor-node --data-dir /data init --lab LAB-MAC --admin-token-file /run/provisioning/node-admin.token
docker compose -f compose.pilot.yaml run --rm node-test lab-monitor-node --data-dir /data init --lab LAB-TEST --admin-token-file /run/provisioning/node-admin.token

# Read the three stable UUIDs. These show metadata only, never credentials.
docker compose -f compose.pilot.yaml run --rm node-linux lab-monitor-node --data-dir /data show
docker compose -f compose.pilot.yaml run --rm node-mac lab-monitor-node --data-dir /data show
docker compose -f compose.pilot.yaml run --rm node-test lab-monitor-node --data-dir /data show

# Substitute each UUID printed by `show`; these issue distinct node-to-central tokens.
docker compose -f compose.pilot.yaml run --rm central lab-monitor-central --data-dir /data add-lab --lab LAB-LINUX --name 'CAI Linux Laboratory' --node-id <LINUX_NODE_UUID> --token-file /run/provisioning/lab-linux-central.token
docker compose -f compose.pilot.yaml run --rm central lab-monitor-central --data-dir /data add-lab --lab LAB-MAC --name 'Mac Laboratory' --node-id <MAC_NODE_UUID> --token-file /run/provisioning/lab-mac-central.token
docker compose -f compose.pilot.yaml run --rm central lab-monitor-central --data-dir /data add-lab --lab LAB-TEST --name 'Testing Laboratory' --node-id <TEST_NODE_UUID> --token-file /run/provisioning/lab-test-central.token

# Copy each one-time central-issued credential into only its matching node secret directory.
sudo install -m 600 pilot-secrets/central/lab-linux-central.token pilot-secrets/linux/central.token
sudo install -m 600 pilot-secrets/central/lab-mac-central.token pilot-secrets/mac/central.token
sudo install -m 600 pilot-secrets/central/lab-test-central.token pilot-secrets/test/central.token
sudo rm pilot-secrets/central/lab-linux-central.token pilot-secrets/central/lab-mac-central.token pilot-secrets/central/lab-test-central.token

# Configure independent node forwarding credentials before the nodes start.
docker compose -f compose.pilot.yaml run --rm node-linux lab-monitor-node --data-dir /data configure-central --url http://central:8100 --credential-file /run/provisioning/central.token --allow-local-http
docker compose -f compose.pilot.yaml run --rm node-mac lab-monitor-node --data-dir /data configure-central --url http://central:8100 --credential-file /run/provisioning/central.token --allow-local-http
docker compose -f compose.pilot.yaml run --rm node-test lab-monitor-node --data-dir /data configure-central --url http://central:8100 --credential-file /run/provisioning/central.token --allow-local-http
```

Start and inspect the four independent services:

```sh
docker compose -f compose.pilot.yaml up -d
docker compose -f compose.pilot.yaml ps
docker compose -f compose.pilot.yaml logs --tail=100 central node-linux node-mac node-test
```

Open the dashboard at `https://admin-lab.cai-server.site/login` only after approved TLS/proxy deployment. Authenticate using the central admin token from the protected `pilot-secrets/central/central-admin.token` file. Never use a node admin token or device token for central dashboard access.

## Enroll one Ubuntu pilot computer

For a fresh local pilot enrollment, use the development-signed 0.6.1 bundle at `$XDG_DATA_HOME/lab-monitor/pilot-releases/0.6.1/lab-monitor-0.6.1-linux-x64.tar.gz`; its matching development public key is under `$XDG_CONFIG_HOME/lab-monitor-dev-signing/`. The archive SHA-256 is `3a05063632b04b591998db86edf4b0c3791fdf321c06e0223c117ddc82a44cf2`. It includes the runtime and wheelhouse. The corresponding private key is outside the repository and must never be distributed. For the already-enrolled current host, use the recovery section of `docs/linux-installation.md` instead of starting a new enrollment.

This local development node uses explicitly permitted loopback HTTP, not production transport. Production must use HTTPS. For the first local agent, keep the installer open and launch it with:

```sh
PILOT_RELEASE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/lab-monitor/pilot-releases/0.6.1"
PILOT_EXTRACT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lab-monitor-pilot.XXXXXX")"
python3 scripts/verify_release.py --directory "$PILOT_RELEASE_DIR" --trusted-key "${XDG_CONFIG_HOME:-$HOME/.config}/lab-monitor-dev-signing/phase7a1-dev-public.pem"
.venv/bin/python -c 'import sys; from pathlib import Path; from installer.release import safe_extract; safe_extract(Path(sys.argv[1]), Path(sys.argv[2]))' \
  "$PILOT_RELEASE_DIR/lab-monitor-0.6.1-linux-x64.tar.gz" "$PILOT_EXTRACT_DIR"
sh "$PILOT_EXTRACT_DIR/lab-monitor-0.6.1/install.sh"
```

The extracted path is temporary and specific to this development session. If it has expired, verify the archive first and extract it to a private temporary directory. Do not use this local HTTP configuration for a remote host.

The installer should be configured for `LAB-LINUX` and `http://127.0.0.1:8201`. It generates a stable UUID before credentials are issued and waits for the credential file. While it is waiting, use another terminal. Record the UUID displayed by the installer and substitute it below. This provisioning step is not installation and is safe to perform before approving the host service install:

On the approved Docker host, with the test node stopped to release its single-writer lock:

```sh
cd /path/to/LabMonitor
DEVICE_UUID=<UUID_SHOWN_BY_INSTALLER>
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml stop node-linux
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml run --rm node-linux lab-monitor-node --data-dir /data add-device --device-id "$DEVICE_UUID" --token-file "/run/provisioning/device-$DEVICE_UUID.token"
install -d -m 700 "$HOME/.config/lab-monitor/credentials"
docker cp "lab-monitor-pilot-node-linux-1:/run/provisioning/device-$DEVICE_UUID.token" "$HOME/.config/lab-monitor/credentials/$DEVICE_UUID"
chmod 600 "$HOME/.config/lab-monitor/credentials/$DEVICE_UUID"
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml up -d node-linux
```

Select the credential path in the open installer: `$HOME/.config/lab-monitor/credentials/$DEVICE_UUID`. Do not print or paste the credential value. The CLI token file is an enrollment secret; after the agent installer has safely copied it into its restricted config, remove the staging copy from the node’s mounted provisioning directory with an administrator-controlled secure procedure. Do not stop/restart or change this machine until the user has approved the privileged install step. If you cancel before installation, keep the UUID and credential safely or explicitly revoke/re-provision it; do not assume a fresh UUID will match.

```sh
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml ps
```

After explicit approval, complete the installer’s connection check and installation during the approved window. On the computer, verify:

```sh
sudo systemctl is-active lab-monitor.service
sudo runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor test --verbose
sudo runuser -u lab-monitor -- /opt/lab-monitor/venv/bin/lab-monitor --data-dir /var/lib/lab-monitor status
sudo cat /var/lib/lab-monitor/heartbeat-state.json
```

`heartbeat-state.json` is written only after a genuine heartbeat acknowledgment by the running agent. `test` performs non-mutating checks and reports this separate acknowledgment. The 0.6.1 Ubuntu pilot later produced a genuine heartbeat and startup event visible in the authenticated dashboard; its service restart, node outage/recovery, reboot, and offline normal shutdown/power-on results are recorded in [native pilot validation](linux-pilot-validation.md). Screenshots and raw machine identity/history remain outside the public repository.

## Native pilot test gate

Use a disposable or explicitly approved Ubuntu pilot. Do not perform these steps on the development machine without separate approval.

1. Record OS/kernel/systemd versions, device UUID, and a protected copy of local `events.jsonl`, config, and sync state.
2. Verify systemd service registration, service account, storage permissions, a genuine heartbeat receipt, and matching central device/event records.
3. Block only that computer's route to its node (using an approved reversible lab network control). Verify new events persist locally and remain pending; do not disable the whole lab network.
4. Restore the route. Verify pending event IDs synchronize and histories on agent, node, and central contain one copy each.
5. Restart the agent service. Verify no false startup or shutdown event for the same boot ID.
6. Only after explicit approval for power testing, reboot and shut down the disposable target and inspect logind behavior, bounded shutdown sync, event timestamps, and dashboard history. Never use guessed network loss as shutdown evidence.
7. Upgrade from a reviewed local bundle; verify stable device UUID and preservation of all JSONL and state files.
8. Uninstall only after approval; verify local event history/config remains. Keep evidence and redacted command output.

Windows installer and macOS shutdown support remain unvalidated. Do not enroll or deploy either platform broadly. Signing keys/releases remain governed by `docs/release-signing.md`.

## Recovery after a private Python runtime was installed

The 0.6.0 pilot run created a venv whose Python symlink pointed into an administrator's private uv directory. Do not loosen home permissions. Release 0.6.1 includes a relocatable Python runtime, installs it under `/opt/lab-monitor/runtime/`, and checks the runtime and application CLI as the service account before registering the service. The user confirmed recovery on this already-enrolled host with its existing UUID and credential; the node was not reprovisioned and `/var/lib/lab-monitor` was preserved. Version 0.6.2 is prepared for an approved lifecycle test; exact backup, upgrade, rollback, and uninstall/reinstall commands are in `linux-pilot-validation.md`.

## Remaining infrastructure and approval gates

- Confirm ownership and approval for the CAI server and pilot Ubuntu host; provide a reviewed local Linux bundle and its verification key.
- For eventual LAN service, allocate a stable DHCP reservation/static address and college-managed internal DNS names for the three heartbeat endpoints. Validate trusted-CA HTTPS from each real lab/client network and check VLAN/client isolation; prepared templates are in `infrastructure/nginx/node-*.lan.conf.example`. Keep `lab.cai-server.site` for installer distribution and `admin-lab.cai-server.site` for dashboard access only. The current pilot remains loopback-only.
- Test DNS, routing, firewall and client reachability from all three laboratory networks. Do not infer Mac/Windows lab connectivity from the CAI Linux lab.
- Restrict and back up four data volumes and per-service secret paths. Verify container UID ownership and persistence across safe container recreation; do not delete volumes.
- Current central CLI lab registration requires central stop/restart. Current node device registration requires node stop/restart. The dashboard automatically refreshes device catalog changes after node snapshots; laboratory registration is visible after central restart/reload. A future authenticated central lab mutation API needs a separate scope review.
- The native Ubuntu 0.6.1 install and described power/synchronization checks were subsequently completed on the personal pilot host, as detailed in `linux-pilot-validation.md`. Upgrade, uninstall/reinstall, shutdown cancellation, unexpected power loss, production TLS, other Linux versions, public exposure, and CAI deployment remain unvalidated or unapproved.
