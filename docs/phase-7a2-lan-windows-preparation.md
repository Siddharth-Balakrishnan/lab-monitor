# Phase 7A.2 shared LAN pilot and Windows preparation

## Scope and preserved pilot

Branch `feature/phase-7a2-windows-native-pilot` starts from checkpoint `2593d68`. This work prepares a Windows x64 development installer and LAN TLS configuration. The existing personal Ubuntu agent, its files/credentials, all four pilot containers/volumes, and loopback endpoint bindings remain untouched. The user reports five matching historical events in all three file tiers and zero pending events. This session confirmed `lab-monitor.service` active/enabled and agent version 0.6.2; an independent tier comparison was not possible because noninteractive sudo was unavailable. Existing Docker pilot containers were healthy, with dashboard/node ports still loopback-bound.

The Ubuntu host is the temporary LAN heartbeat host. Windows uses `LAB-TEST`; the future Apple M1 macOS target uses `LAB-MAC` but macOS code/packaging is out of scope until Phase 7A.3A. User-reported ICMP reachability to Windows and Mac does not prove TCP/443/TLS/API reachability. Mac uses Ethernet `en0`; test the actual TCP/TLS path from each device after explicit activation approval.

## LAN endpoint model

The three Compose node ports and central dashboard remain loopback-only. The prepared Nginx vhosts terminate HTTPS on a future stable college-LAN address and proxy to loopback node ports. Per-vhost `allow`/`deny all` rules are source-specific; `192.0.2.x` values and `lab.example.edu` names in templates are placeholders only. Replace them with college-controlled internal DNS names, the stable DHCP-reserved/static Ubuntu address, and source IPs actually observed by the Ubuntu host. If routing/NAT changes source addresses, allowlist the post-routing address. Keep the dashboard on `127.0.0.1:8100`; do not publish it on the LAN.

The only intended route for Windows is the LAB-TEST HTTPS vhost/upstream 8203. The future Mac route is LAB-MAC/8202. Agent credentials remain individually provisioned and scoped to a device and laboratory. Internal DNS and the internal CA must work without Internet. Public installer/dashboard domains are not agent endpoints.

Phase 7B.3 supports node certificate issuance for one administrator-configured DNS hostname, including `virtusa-12.local`; this does not activate a listener or resolve Docker/Avahi address selection. See the hostname diagnostics and correction procedure in [heartbeat-node enrollment](heartbeat-node-enrollment.md). Host Avahi may advertise Docker bridge addresses. The proposed safe correction is to discover the actual physical LAN interface and review a narrowly scoped Avahi `allow-interfaces=` setting, then test from a second client after separate approval. No Avahi, firewall, route, DNS, Nginx or trust-store changes were made. Native Windows and M1 client tests, cross-VLAN mDNS/TCP/TLS validation, certificate trust delivery and IPv6 behavior remain unverified.

## Development CA

`scripts/create_dev_lan_ca.sh` creates a development CA, leaf server key/certificate/fullchain, PEM root, and DER root certificate in a new private directory outside the repository. It refuses to overwrite an existing output directory or place material inside the repository. The private root and leaf keys must stay on the Ubuntu host and never be copied to clients or Git. The public root may be delivered to the Windows administrator through a separate trusted channel. The generated certificate must be reissued if the stable host address or SAN names change; certificate identity must match the URL the agent uses.

Generate only after choosing the proposed stable address and internal names:

```sh
PRIVATE_CA_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/lab-monitor/phase7a2-ca-$(date +%Y%m%d%H%M%S)"
LAN_IP='REPLACE_WITH_APPROVED_STABLE_LAN_ADDRESS'
scripts/create_dev_lan_ca.sh \
  --output-dir "$PRIVATE_CA_DIR" \
  --ip-san "$LAN_IP" \
  --dns-sans node-linux.lab.example.edu,node-mac.lab.example.edu,node-test.lab.example.edu
```

The script was exercised on the Ubuntu development host; the CA directory was mode 0700 and private keys mode 0600. Its generated development CA files are local and untracked. This CA is not a production trust anchor.

The shared agent configuration accepts optional `tls_ca_file`; `lab-monitor config init --ca-bundle /path/to/root-ca.pem` passes that root explicitly to HTTPX and to the TLS diagnostic. This matters because the bundled HTTPX/certifi trust bundle is not automatically the Windows machine root store. Existing configurations with no CA path retain their previous default verification. No `verify=False` or certificate bypass exists.

For Windows pre-install Test Connection, PowerShell/SChannel uses the OS trust store. With separate administrator approval, import the DER root certificate:

```powershell
Import-Certificate -FilePath C:\Secure\root-ca.cer -CertStoreLocation Cert:\LocalMachine\Root
```

The wizard separately copies the selected PEM root to restricted ProgramData and configures the bundled HTTPX client with it. Remove the LocalMachine root later only if it was added solely for this pilot and after verifying its thumbprint; see `docs/windows-native-validation.md`.

## Activation and connectivity commands — do not run before approval

Before activation, confirm that current pilot ports still bind only to loopback:

```sh
docker ps --format '{{.Names}} {{.Ports}}' | grep lab-monitor-pilot
```

After a separate approval for Nginx/listener and firewall changes, stage the generated certificate/key with root-only key access, replace all placeholders in the relevant `infrastructure/nginx/node-*.lan.conf.example` files, install the reviewed vhosts, then validate and reload Nginx:

```sh
PRIVATE_CA_DIR='/path/to/private/phase7a2-ca-directory'
OUT="$(mktemp -d)"
LAN_ADDR='REPLACE_WITH_APPROVED_STABLE_LAN_ADDRESS'
LINUX_SOURCE='REPLACE_WITH_OBSERVED_LINUX_SOURCE_ADDRESS'
MAC_SOURCE='REPLACE_WITH_OBSERVED_MAC_SOURCE_ADDRESS'
WINDOWS_SOURCE='REPLACE_WITH_OBSERVED_WINDOWS_SOURCE_ADDRESS'
python3 scripts/render_lan_vhosts.py \
  --listen-address "$LAN_ADDR" \
  --linux-name node-linux.lab.example.edu --mac-name node-mac.lab.example.edu --test-name node-test.lab.example.edu \
  --linux-source "$LINUX_SOURCE" --mac-source "$MAC_SOURCE" --test-source "$WINDOWS_SOURCE" \
  --output-dir "$OUT"
sudo install -o root -g root -m 0644 "$PRIVATE_CA_DIR/fullchain.pem" /etc/ssl/certs/lab-monitor-dev-fullchain.pem
sudo install -o root -g root -m 0600 "$PRIVATE_CA_DIR/node.key" /etc/ssl/private/lab-monitor-dev.key
sudo install -o root -g root -m 0644 "$OUT/lab-monitor-node-test.conf" /etc/nginx/conf.d/lab-monitor-node-test.conf
sudo install -o root -g root -m 0644 "$OUT/lab-monitor-node-mac.conf" /etc/nginx/conf.d/lab-monitor-node-mac.conf
sudo nginx -t
sudo systemctl reload nginx
```

Replace the `.lab.example.edu` names above with names in the approved internal DNS zone and issue the leaf certificate with those exact DNS SANs. These are activation commands and are intentionally not executed in this phase. Preserve prior Nginx configuration before editing. Roll back only the added Lab Monitor vhosts and reload after validation:

```sh
sudo rm -f /etc/nginx/conf.d/lab-monitor-node-test.conf /etc/nginx/conf.d/lab-monitor-node-mac.conf
sudo nginx -t
sudo systemctl reload nginx
```

Leave Compose, data volumes, and unrelated vhosts alone. The Nginx allowlists are the source-specific restriction; do not open an unrestricted route.

From the Windows test computer, after activation and internal DNS provisioning:

```powershell
Resolve-DnsName node-test.<college-internal-zone>
Test-NetConnection node-test.<college-internal-zone> -Port 443
curl.exe --fail --cacert C:\Secure\root-ca.pem https://node-test.<college-internal-zone>/health
```

Then run the installer Test Connection and `lab-monitor.exe test --verbose`; confirm DNS, TCP, certificate validation, health/lab membership, device authentication, and central-forwarding status separately. A successful health request is not genuine heartbeat acknowledgment. After installation, check `heartbeat-state.json` and verify an actual service heartbeat was acknowledged. For the Mac, the analogous network checks are reserved for approved 7A.3 work; no Mac agent is installed.

## Windows development artifact

`.github/workflows/windows-package.yml` is a manually dispatched native Windows x64 build. Run `51019552116` succeeded on its Windows runner: it built onedir PyInstaller CLI/service distributions and an Inno Setup installer, derived version from `pyproject.toml`, computed SHA-256, and uploaded the 14-day Actions artifact `LabMonitorSetup-0.6.2-x64-dev`. The 26,139,403-byte installer hash is `c7ef06d9f1c1d60af7f499cda95a0593ff378460b862f516cb51cdb2021850d7`; the downloaded file matched `SHA256SUMS.txt`. Local copy: `~/.local/share/lab-monitor/windows-dev/51019552116/payload/LabMonitorSetup-0.6.2-x64.exe`. This is a development artifact; no release was published and no production key was used. Build success does not validate target Windows installation or service/power behavior.

The installer uses PyInstaller-bundled Python/dependencies, SCM service registration with automatic startup, a restricted LocalService account, host name defaults, per-device UUID enrollment, optional CA PEM selection, and the existing Test Connection wizard. ProgramData configuration/history are preserved on upgrade and uninstall by default. Native Windows behavior, service hosting, Inno compilation, ACLs, and power controls remain unverified until the M1-independent Windows x64 test computer procedure passes.

## No activation has occurred

No LAN listener, firewall rule, DNS entry, system trust store, remote computer, CAI server, or Ubuntu agent was changed. The local development CA is private and not a production credential. Stop at the approval gate before Nginx activation or remote Windows installation.
