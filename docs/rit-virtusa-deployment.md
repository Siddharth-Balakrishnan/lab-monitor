# RIT Virtusa COE Lab pilot installation procedure

## Planned scope

- Laboratory name: **RIT Virtusa COE Lab**
- Laboratory ID: **`rit-virtusa`**
- Planned computers: **11 Ubuntu x86_64 PCs**
- Infrastructure: **CAI server**
- Agent-to-node transport: authenticated HTTPS over the college LAN, using an internally trusted CA bundle. No Internet route is required for routine monitoring.

This is an operator procedure only. It does not provision the laboratory or change the existing Ubuntu development pilot. Validate the CA address/SAN and actual TCP reachability before installing any computer. The CAI server address, node address, certificate, credentials, and service paths must be supplied through approved internal operations channels and must not be committed here.

## Signed Linux offline bundle

Development bundle 0.6.3 is built from this source with the existing Linux release builder. It includes a bundled Python 3.12 runtime, dependency wheelhouse, systemd installer, interactive installer, and the shared `--ca-bundle` HTTPX trust support. The package has no PyPI requirement during installation. The runtime still uses compatible host libc/system libraries; validate the exact Ubuntu release on a disposable PC/VM first. This is development signed, not a production release.

On the release-preparation machine, verify `manifest.json` signature and artifact checksum using the separately trusted development public key before copying the release directory to encrypted/restricted USB:

```sh
python3 scripts/verify_release.py \
  --directory "$RELEASE_DIR/0.6.3" \
  --trusted-key /secure/phase7-dashboard-dev-public.pem
```

Transfer the signed manifest, signature, archive, checksums, and public key together. Do not transfer the private signing key. Verify the bundle again on the administrator machine before installation. The target installer does not fetch Python or wheels. For a later production rollout, replace this development identity with an approved production signing key and verified trust distribution.

## Provision the laboratory and node

Use [central operations](central-operations.md#rit-virtusa-coe-lab-provisioning) for one-lab central registration, node ID retrieval, and the node-to-central credential. The central administrator token, node administrator token, node-to-central token, and device tokens are separate credentials. Stop the owning central/node process before running its exclusive-lock CLI.

Before the eleven PCs, validate one disposable/approved Ubuntu computer. Configure the node URL with the stable internal node address and provide the CA root PEM through a trusted channel. The exact URL must match the server certificate SAN.

## Interactive PC installation

1. On the computer, extract the verified Linux archive to a writable staging directory.
2. Run the bundle launcher with `sh`: `sh /path/to/lab-monitor-0.6.3/install.sh`. It invokes its included Python runtime and Rich/Questionary UI.
3. Use the hostname as the default display name, enter `rit-virtusa`, and enter the approved HTTPS node URL.
4. When asked for a trusted CA PEM path, select the delivered public CA root. Do not select or copy any private key.
5. Copy the generated UUID shown by the installer. On the node, stop the node service, use `lab-monitor-node add-device` for exactly that UUID, transfer the generated credential file securely back to this computer, and restart the node. See [node operations](node-operations.md#native-python-start).
6. Select the resulting per-device credential in the installer. Review diagnostics and installation summary before confirming privileged installation.
7. After installation, confirm systemd active/enabled, `lab-monitor doctor`, `lab-monitor test --verbose`, actual heartbeat acknowledgment, and the single startup event across agent, node, and central tiers.

The installer stores the CA root under `/var/lib/lab-monitor/node-ca.pem` with public-certificate read permissions and sets `tls_ca_file` in the agent config. Agent history and credentials remain under the existing persistent directory. Never print the token or paste it into a command argument.

## Unattended installation

After preparing the same stable identity, credential file, and CA PEM, set the environment variables in a root-controlled script or protected environment file. Do not put token contents in environment variables:

```sh
LAB_MONITOR_UNATTENDED=1 \
LAB_MONITOR_ACCEPT=1 \
LAB_MONITOR_LAB_ID=rit-virtusa \
LAB_MONITOR_NODE_URL='https://<approved-internal-node-address>' \
LAB_MONITOR_CREDENTIAL_SOURCE='/secure/path/device-token' \
LAB_MONITOR_CA_BUNDLE='/secure/path/college-root.pem' \
LAB_MONITOR_DEVICE_ID='<provisioned-device-uuid>' \
  sh /path/to/lab-monitor-0.6.3/install.sh
```

The `LAB_MONITOR_UNATTENDED=1` and acceptance variables above select the unattended branch in the bundle launcher. Installation invokes sudo as needed and preserves the CA path to the system installer. A central outage remains a warning; local installation and recording can continue.

## Lifecycle and historical retention

Do not upgrade, uninstall, or reinstall the established development agent as part of this procedure. For a future enrolled PC retirement, stop/remove its agent, then run the node `retire-device` command. This revokes the node credential while retaining node JSONL and central history. The original computer's event file must be retained according to the monitoring policy. Exact commands are documented in [node operations](node-operations.md#native-python-start).

## Dashboard power durations

The central details page totals only intervals bounded by stored startup/shutdown OS events, clamped to the persisted central onboarding timestamp. Current ON time is marked ongoing only when a fresh snapshot confirms the same session ONLINE. Time without enough evidence stays unknown. These are OS timestamp intervals, not physical power measurements; no daily uptime percentage is calculated. All stored timestamps and API/export values remain UTC; dashboard timestamps use the configured presentation timezone.
