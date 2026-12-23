# Phase 7B.5 installer and deployment preparation

This is a development runbook, not permission to deploy. No command in this document has been run against CAI, live Nginx/Cloudflare configuration, a native service, or a physical machine. Production PKI and signing keys must be provisioned separately under approved custody.

## Current development support

| Platform | Installer mode | Portable tested | Artifact built | Native tested | Release-ready |
|---|---|---:|---:|---:|---:|
| Linux x86_64 | Agent, heartbeat node, sequential combined | Yes, tests and isolated bundle | Development-only bundle | No new installer lifecycle test | No |
| Windows x86_64 | Existing agent installer source only | Existing portable tests | No Phase 7B.5 artifact | No | No |
| macOS arm64 | Unavailable | No | No | No | No |
| macOS x86_64 | Unavailable | Prior preparation only | No | No | No |

“Combined” means the node is installed and verified first; agent enrollment is then a resumable second wizard flow. The two services, identities, credentials, and data directories are independent. The node service currently binds `0.0.0.0:8201`; host firewall and interface restrictions are a deployment gate. Do not activate it on a real host until network policy is reviewed.

## Trust and bootstrap

Linux bootstrap verifies the stable document signature, the version manifest signature, then the archive byte count and SHA-256 before extraction. The bootstrap is POSIX shell and needs curl and OpenSSL 3, not Python. The release public key is embedded in the deployed bootstrap or supplied through the explicitly development-only `LAB_MONITOR_TRUSTED_KEY_FILE` override. A trust key downloaded from the same unauthenticated artifact host is not trusted. The curl-to-shell command still trusts the TLS-protected distribution origin to deliver the bootstrap itself; for higher assurance, download the bootstrap, independently verify its reviewed digest/signature, then run it. No bootstrap is published by this phase.

Central HTTPS discovery returns only the approved lab node URL and public CA certificate after validating an active node record. The installer authenticates central with normal system CA roots, then verifies the node TLS handshake and hostname against that CA before sending the one-use device code. It never trusts an arbitrary mDNS response or the node’s self-presented CA. Node enrollment generates its EC private key and CSR locally and sends the CSR with an HTTPS-authenticated, lab-scoped, expiring code. Central signs only the configured lab hostname. Release signing and infrastructure CA keys have separate purposes; no production key was created.

## Local bundle commands

Example commands (replace `$RELEASE_ROOT` and `$DEV_KEY` with the private development-only locations used by the operator):

```sh
uv run pytest -q
uv run python scripts/build_linux_release.py \
  --version 0.6.8 \
  --base-url https://lab.cai-server.site \
  --signing-key "$DEV_KEY" \
  --output "$RELEASE_ROOT"
uv run python scripts/verify_release.py \
  --directory "$RELEASE_ROOT/0.6.8" \
  --trusted-key /securely-stored/development-public.pem
```

Use a fresh, empty output root for each immutable version. Keep private keys, manifests with internal hostnames, enrollment codes, central data and machine JSONL outside Git. Inspect `sha256sum` and manifest size before transfer. Extract into a private temporary directory only after signature verification. The local Python version of safe extraction rejects traversal, links and special files.

For a source checkout where a trusted release public key is provisioned independently:

```sh
curl -fsSL https://lab.cai-server.site/install.sh | sh
```

The URL is a future distribution location, not a currently published Phase 7B.5 installer. Do not run this command until a reviewed signed bootstrap and release are actually served there.

## Operator preparation: personal Ubuntu laptop

1. Build and verify the immutable Linux bundle in a private output directory.
2. Transfer only the artifact, manifest, detached signature, checksum file, and independently trusted public key through approved secure media.
3. For a new heartbeat node, generate a lab-scoped short-lived code in the central dashboard. On the target, select heartbeat installation, enter the approved hostname and central HTTPS origin, then enter the code at the hidden prompt. The node private key remains local.
4. For a computer agent, use the same distribution bundle, select agent installation, enter laboratory ID and central HTTPS origin, then enter the device code at the hidden prompt. The UUID is generated/persisted before code redemption.
5. Do not install both services on the Ubuntu pilot machine until separately approved. The current user approval only permits development and local dashboard update.

## Future CAI server deployment outline — Phase 7B.6 gate

No commands below have been executed. Before deployment, obtain explicit approval and take a tested backup. Create separate root-owned directories for application, release files, credentials, and central persistent data. Compose should publish only loopback ports `127.0.0.1:8110` (admin), `127.0.0.1:8111` (ingest), and `127.0.0.1:8112` (distribution). Keep existing historical volume names and never use `docker compose down -v`.

```sh
install -d -o root -g root -m 0755 /opt/lab-monitor
install -d -o root -g root -m 0700 /etc/lab-monitor/credentials
install -d -o root -g root -m 0750 /srv/lab-monitor/releases
# Review and transfer the signed image/source and release material first.
# Then, only after approval:
docker compose -f /opt/lab-monitor/compose.yaml config --quiet
docker compose -f /opt/lab-monitor/compose.yaml up -d --no-deps central
docker compose -f /opt/lab-monitor/compose.yaml ps
```

Initialize the central administrator using its CLI from a restricted terminal, and place the password in the protected input flow; do not pass it in process arguments. Provision the production CA under a documented custodian and backup/recovery policy. Never copy its private key to a node or agent. Back up central JSON/JSONL data and PKI together with encrypted access control before upgrades.

Existing Cloudflare tunnel route intent:

| Public host | Existing origin | Allowed content |
|---|---|---|
| `admin-lab.cai-server.site` | `http://127.0.0.1:8110` | Authenticated dashboard/admin API |
| `ingest-lab.cai-server.site` | `http://127.0.0.1:8111` | Required node forwarding and authenticated provisioning |
| `lab.cai-server.site` | `http://127.0.0.1:8112` | Signed manifests and immutable release artifacts only |

Cloudflare dashboard fields, Nginx configuration, tunnel routes, DNS, firewall and live service changes must be checked against the actual CAI host and approved separately. Distribution must not serve central data, credentials, source directories, or directory listings. The installer domain must never proxy to the administrator API.

## virtusa-12 and remaining Ubuntu PCs (future approved pilot)

Before a native install, verify the current hostname, routes and DNS-SD addresses without changing them:

```sh
hostnamectl status
ip -brief address
ip route get <central-or-peer-address>
getent ahosts virtusa-12.local
resolvectl query virtusa-12.local
systemctl is-active avahi-daemon
```

On virtusa-12 itself, compare `getent ahosts "$(hostname).local"` against `ip -brief address`. If self-resolution chooses a Docker bridge, inspect Avahi’s interface publishing configuration and Docker/VPN interfaces first. Do not blindly disable interfaces or edit Avahi; arrange an approved interface allow-list/deny-list and confirm the TLS SAN remains `virtusa-12.local`. A DHCP reservation or approved internal DNS record is preferable if mDNS cannot provide stable cross-VLAN discovery. IPv6 is not assumed; test DNS results, route selection, TCP, and TLS identity over each returned address.

After separately approved service installation, test `systemctl is-enabled/is-active lab-monitor-node.service`, authenticated `lab-monitor-node show`/diagnostics, `systemctl is-enabled/is-active lab-monitor.service`, `lab-monitor doctor`, and `lab-monitor test --verbose`. A successful ping is not HTTPS validation; verify the endpoint certificate hostname and authenticated response. For remaining PCs, use the same signed artifact and lab-scoped device code, never a per-PC build.

## Rollback and recovery

Before software changes, back up central and node persistent data plus the protected PKI, and record active application versions. A failed Linux installer attempts to restore the previous versioned venv pointer and restart the old service; inspect service status and logs before retrying. Never remove data directories to recover. For local source rollback, switch to the previously reviewed Git checkpoint only after preserving any uncommitted files; do not reset pilot storage. Revoke a compromised node/device credential through central rather than deleting event history. A lost heartbeat node may have unforwarded history that cannot be reconstructed from central; report that loss explicitly.

## Remaining gates

- Native systemd install/upgrade/rollback and permissions on Ubuntu 24.04, service start before login, actual LAN HTTPS and dynamic DNS/mDNS.
- Windows x64 native packaging, SCM lifecycle, shutdown/Fast Startup and installer validation.
- Apple Silicon and Intel macOS implementation, native bundle, LaunchDaemon and genuine-shutdown feasibility.
- Fresh CRL recovery and certificate supervisor transition on native services; disconnected revocation cannot be immediate.
- Production release key provisioning, independent bootstrap pin review, production CA custody, backup/rotation and trust-chain rollout.
- No CAI deployment, Cloudflare/Nginx/DNS/firewall change or public release is included in this phase.
