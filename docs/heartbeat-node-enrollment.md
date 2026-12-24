# Heartbeat node enrollment and certificates (Phase 7B.3)

This documents central heartbeat-node enrollment and the subsequent Phase 7B.4 device enrollment and certificate lifecycle. It is not a production PKI deployment. No CA private key or certificate has been created in the genuine local pilot volume.

## Architecture and durable state

The central service keeps hashed, 10-minute, 256-bit single-use enrollment codes in `node-enrollment.json`. Codes are scoped to one active laboratory, replaced/revoked when a new code is issued, and shown only in an authenticated no-store dashboard response. The node identity is generated and persisted on the heartbeat computer. That computer creates a P-256 private key and CSR locally and sends the CSR, identity, request UUID, and code in an HTTPS JSON body. A repeated exact request after a lost response receives the same token and certificate; a different request cannot replay the used code.

Central CA state is under `pki/`: `ca-key.pem` (private, mode 0600), `enrollment-seed` (private, mode 0600), `ca-cert.pem` (public), and `crl.pem` (public). `node-certificates.json` stores public certificates and serials only. Certificate and enrollment state is atomically replaced. Central credentials remain in `credentials.json`; per-node bearer values are SHA-256 hashed there. The central server retains exactly one active node identity and credential per laboratory. Enrollment code redemption replaces an existing node only if the administrator explicitly checked replacement and typed `REPLACE`; the former node bearer becomes invalid.

The CA signs a seven-day server certificate only after validating the CSR signature and P-256/P-384 or 2048–4096-bit RSA key, exact CN, exactly one DNS SAN equal to the admin-approved hostname, and absence of other CSR extensions. It creates its own constrained server-auth extensions. IP literals, wildcard names, extra SANs, CA requests and arbitrary extensions are rejected. The node key is never uploaded. The server returns a leaf certificate plus public CA certificate; it never returns private CA material.

The central API endpoints are:

| Method/path | Authorization | Purpose |
|---|---|---|
| `POST /api/v1/node-enrollment/redeem` | Short-lived scoped code in body, HTTPS | Initial enrollment; same exact request is idempotent |
| `POST /api/v1/nodes/certificate/renew` | Current node bearer | Sign a new key/CSR for the same approved hostname |
| `GET /api/v1/pki/ca.pem` | Public certificate only | Public CA certificate distribution |
| `GET /api/v1/pki/crl.pem` | Public CRL only | Revoked certificate serial list |

Enrollment is request-size limited and rate limited per observed source address (12 requests/minute in one central process). The default central service rejects enrollment over HTTP. Loopback HTTP requires the explicit development-only `serve --allow-local-http-enrollment` option, and the node client separately requires `--allow-local-http`. Redirects are not followed. Production reverse proxy operation must preserve the externally validated HTTPS scheme through the trusted local proxy configuration. No Cloudflare credential or CA private key is used by the browser.

### Certificate revocation guarantee

Retiring a lab revokes its node bearer and adds its current leaf serial to a signed CRL. Renewal adds the previous leaf serial to the CRL and gives the node a new locally generated key. The API and default HTTPX clients do **not** automatically fetch or enforce CRLs. Therefore the CRL is publication and operator evidence, not guaranteed immediate rejection at every agent. Leaves expire after seven days; compromised leaf keys can remain acceptable to clients that only trust the CA until expiry or until those clients receive CRL enforcement/trust changes. Offline nodes cannot receive renewal or revocation updates. Production must add a deliberate client-side revocation policy and protected CA lifecycle/backups before calling this a complete revocation system.

The CA key is an unencrypted PEM protected by central service-account filesystem permissions. It is suitable only for isolated development, not production key custody. CAI deployment must define encrypted storage/host protection, restricted backups, recovery and rotation. `init-node-ca` refuses to overwrite existing material. Never run it against the live pilot or use its output as production credentials.

## Operator workflow

On an isolated development central data directory, initialize the server as documented in [central operations](central-operations.md), then explicitly create development CA material only for a disposable test directory:

```sh
lab-monitor-central --data-dir ./central-dev init-node-ca --common-name 'Lab Monitor Development CA'
```

For a real deployment, the equivalent command belongs on the protected central host after CA key custody is approved. Do not copy `pki/ca-key.pem` or `pki/enrollment-seed` to a node, agent, distribution host, screenshot, or repository.

In Dashboard → Laboratories → Create laboratory, enter ID/name/expected computer count. Leave Heartbeat node UUID empty for automated enrollment. The lab is durable but has no active node until enrollment. Open its details, set the planned DNS hostname (for example `virtusa-12.local`), and generate the 10-minute code. Keep the one-time code in the installer terminal; it must not be included in URLs, screenshots, shell history, or ticket text. On an existing lab with an active node, replacement requires explicit confirmation and immediately invalidates its old central credential after the new node is successfully enrolled.

On the heartbeat computer, with the supported development Linux package and its data directory, run:

```sh
lab-monitor-node --data-dir /var/lib/lab-monitor-node enroll \
  --lab rit-virtusa \
  --central-url https://ingest-lab.cai-server.site \
  --hostname virtusa-12.local
```

Paste the code at the hidden prompt. The node UUID is generated once, then its local P-256 key/CSR is created and sent. The node stores `pki/node-key.pem` and `pki/central-credential` at mode 0600, public chain/root at mode 0644, and versioned key/certificate files before atomically switching config paths. Do not supply secrets as command-line arguments.

For disposable loopback tests only, use an explicit URL and opt-in on both ends:

```sh
lab-monitor-central --data-dir /tmp/lm-central-test serve --host 127.0.0.1 --port 8100 --allow-local-http-enrollment
lab-monitor-node --data-dir /tmp/lm-node-test enroll --lab rit-virtusa \
  --central-url http://127.0.0.1:8100 --hostname virtusa-12.local --allow-local-http
```

To inspect the node without revealing secrets:

```sh
lab-monitor-node --data-dir /var/lib/lab-monitor-node show
lab-monitor-node --data-dir /var/lib/lab-monitor-node status
```

Start the node service with TLS from the generated paths. A native Linux unit may invoke `lab-monitor-node --data-dir … serve --host 0.0.0.0 --port 8201`; bind/firewall/source restrictions are deployment decisions and are not applied by enrollment. In the pilot Compose topology current published ports remain loopback only. Use one shared central forwarding origin in node configuration, not one public ingress host per lab.

Certificate renewal is available as an administrative node command while the node service is stopped (the service holds the single-writer lock):

```sh
sudo systemctl stop lab-monitor-node.service
sudo -u lab-monitor lab-monitor-node --data-dir /var/lib/lab-monitor-node renew-certificate
sudo systemctl start lab-monitor-node.service
```

The renewal command uses the existing node bearer and a new local key/CSR; the previous key remains on disk and its certificate serial is added to the central CRL. It stores new versioned files first and atomically updates the active file paths. If the command is interrupted, rerun it; a persisted local CSR and central fingerprint make exact retries return the same certificate. The Phase 7B.5 Linux installer obtains the public CA from the minimal central HTTPS discovery response and validates the node endpoint before code redemption; direct development CLI use still accepts an explicit `--ca-bundle` path.

## Device enrollment and lifecycle (Phase 7B.4)

An administrator issues a separate device code on the laboratory details page. Device codes are 256-bit random, SHA-256 hashed at rest, lab-scoped, expiry bounded (default 24 hours, maximum 30 days), and successful-use bounded. New-device codes can cover multiple uses; a code authorizing an existing identity must target one UUID and is limited to one use. Raw codes are shown once in an authenticated no-store response and entered at a hidden installer/CLI prompt. Expected computer count only suggests a default use count; it creates no placeholders.

The agent creates and persists its UUID and request ID before contacting its assigned node. It communicates only with that node over verified HTTPS. The node authenticates to central using its node credential; central checks lab/node membership and reserves the code use durably. Central returns a unique device bearer, approved node URL, CA certificate and signed CRL to the authenticated node; the node durably stores a hash and locally authenticates the new token before replying. Central commit is retried from the node's durable enrollment queue if the response or acknowledgment is lost. Exact retries reuse the same identity/token; changing request identity data is rejected. The agent saves the token and CA/CRL files with restrictive permissions and atomically saves config. It records whether central commit is complete or pending without reporting the enrollment code or token.

On a development Linux agent, the shared client is available through:

```sh
sudo lab-monitor --data-dir /var/lib/lab-monitor enroll --lab <LAB_ID> \
  --node-url https://<approved-node-hostname>:8201
```

The command prompts for the one-time code without echo. A computer that also hosts the lab node runs one ordinary agent enrollment as a monitored computer; the node itself retains its separate node identity. Do not install a second agent instance.

Existing computers must be explicitly targeted when an administrator enables re-enrollment. The node stages the new hash alongside the existing credential. The old token remains accepted until the device uses the new token; its first authenticated request promotes it and queues a central acknowledgment. Retiring a device revokes the central credential and the node removes its local credential on the next authenticated config poll; event files and onboarding metadata remain. Offline-node revocation is delayed until reconnection. Re-enrollment after retirement is not available through the ordinary code path and requires a separately reviewed administrative recovery procedure.

An administrator can edit display names and retire devices on computer details. Changing a device's laboratory is not available; it requires a reviewed migration workflow. Device codes and node codes are distinct and cannot authenticate routine traffic.

### Heartbeat replacement and history recovery

Before replacing an online heartbeat node, central requires a fresh snapshot reporting zero pending historical events. If the old node is unreachable, an administrator must explicitly acknowledge that unrecovered history may remain on disk; the credential is never reactivated for recovery. A secure bulk-recovery workflow is not automated yet. If the old node is lost, its local-only records may be unrecoverable. Central deduplicates later recovered events by event ID and rejects conflicting payloads. No event is fabricated.

### Automatic node certificate renewal and revocation

The optional node-local dashboard uses the same node data files and is described in [heartbeat dashboard](heartbeat-dashboard.md). Its separate password hash is local to the node; it is never the central administrator credential. A loopback listener remains usable during central or LAN certificate outages, while the LAN `/dashboard/` route requires the node's configured HTTPS certificate. Extended outage and CRL recovery behavior is in [extended outage recovery](extended-outage-recovery.md).

The node's persistent renewal worker starts renewal when two days remain, creates a new local P-256 key/CSR, authenticates with the node bearer, and stores versioned key/certificate files before an atomic active-config switch. It requests a supervised process restart so Uvicorn loads the new certificate; prior files remain for rollback. Errors use persisted exponential retry from 60 seconds up to six hours. Only exception types are logged. If retry-state storage fails, the worker remains alive and tries again next tick, but restart can lose that unsaved backoff. Generic service integration exists; native supervisor restart and real-network renewal remain later validation gates.

The central service issues a signed CRL valid for 24 hours. Nodes refresh it every five minutes with bounded backoff. Enrolled agents check the signed issuer, signature, validity window and freshness; they refresh from their node hourly over CA-verified TLS and enable OpenSSL leaf-CRL checking. A still-valid cached CRL may be used during a network outage. Once `nextUpdate` plus five minutes of allowed clock skew passes, network requests fail closed while local event recording continues. A disconnected agent cannot learn a new revocation immediately. Legacy agents without configured `tls_crl_file` retain CA-only compatibility until separately re-enrolled/upgraded.

### Production CA custody plan

Production preparation requires a dedicated CAI service identity, mode-restricted live CA storage, encrypted backups with controlled recovery, recorded key fingerprints, restore testing and a documented expiry/rotation window. The operator chose against encrypted live CA storage; do not describe it as an installed control. Back up the CA key, enrollment seed, certificate registry and CRL as one consistent encrypted generation. Rotation should ship a new verified trust chain, overlap old/new trust for a bounded migration, reissue node certificates, publish a new CRL, and retire the old CA only after acknowledgments. Native custody and restore tests remain operator gates.

### Legacy manual credential workflow (compatibility only)

The previous node CLI credential workflow remains for existing/manual installations:

```sh
DEVICE_UUID='UUID_FROM_AGENT_CONFIG'
DEVICE_TOKEN_FILE='/secure/operator-directory/device-token'
lab-monitor-node --data-dir /var/lib/lab-monitor-node add-device \
  --device-id "$DEVICE_UUID" --token-file "$DEVICE_TOKEN_FILE"
```

The node CLI creates the token file exclusively with mode 0600. Transfer it via an approved protected channel; never put it in Git or command output. To retire a development computer while retaining all local/node/central history:

```sh
lab-monitor-node --data-dir /var/lib/lab-monitor-node retire-device --device-id "$DEVICE_UUID"
```

This revokes that node's device credential and leaves JSONL records in place. Prefer authenticated dashboard device retirement and automated enrollment for newly provisioned computers; keep this CLI path for manually managed legacy credentials.

For the single administrator, use Settings → Administrator account to change its password (other sessions are invalidated and pending enrollment codes are revoked). For recovery, stop the central service, run `lab-monitor-central --data-dir … recover-admin` with hidden prompts, then restart central; recovery preserves lab/node credentials and history and revokes pending codes. Do not use legacy `rotate-admin-token` as a multi-account mechanism.

## LAN hostname discovery and Docker interface caveat

The intended endpoint uses a stable hostname such as `https://virtusa-12.local:8201`, and the certificate SAN must contain exactly that DNS name. A changed DHCP address does not require reissuing the certificate when the hostname remains stable. `.local` is multicast DNS and normally does not cross VLANs; validate name resolution, TCP reachability and CA/hostname verification separately from each real lab network. A successful ping is insufficient. Internal DNS plus DHCP reservation is a better choice if multicast is filtered; preserve the same DNS name in the certificate and settings.

Avahi may publish addresses from Docker bridges or VPN interfaces, causing the host's own `.local` name to resolve to a bridge address. No correction was applied here. On the heartbeat host, inspect the route and address source:

```sh
ip route get <known-client-lan-address>
ip -brief address
avahi-resolve-host-name virtusa-12.local
getent ahosts virtusa-12.local
docker network ls
```

After identifying the actual physical LAN interface (do not guess its name), review Avahi's `allow-interfaces=` setting and restrict publication to that interface, with `deny-interfaces=` only if its behavior is verified for the installed Avahi version. Validate on the host and from a second client, and back up the existing config before any approved change. Alternatively use internal DNS/DHCP reservation. Do not add a static host mapping to a DHCP address, publish Docker bridge addresses, or turn off TLS checks. With IPv6, verify both A/AAAA routes and that the service listens on the selected address family; if IPv6 is not routed, use a hostname that resolves to the supported reachable family rather than relying on fallback behavior. VPNs and Docker are not part of ordinary agents.

The node can be configured with an explicit hostname override in enrollment. If `.local` discovery is unavailable, use an approved internal DNS name. This repository's tests prove CSR/SAN matching, not Avahi behavior, cross-VLAN access, mDNS address selection, TLS from a physical client, or native service startup. No LAN listener, DNS, Avahi, route or firewall changes were made.

## Deliberate limits and release gates

- Rate counters are in memory and reset on central restart; 256-bit codes and ten-minute expiry limit guessing, but persistent distributed rate limiting is not present. The service is single-process and the central lock enforces one writer.
- System clock drift can reject a valid code or certificate. Certificates allow only one minute of not-before skew; reliable time sync is required.
- An exact enrollment retry is safe after central restart. An unrecognized node with a different request ID cannot reuse a consumed code. A lost local filesystem or CA seed requires a new administrator code and can invalidate deterministic token recovery.
- Replacing a node revokes the old central bearer. An online old node must report zero pending records. If it is unreachable, replacement requires a typed acknowledgment of possible loss; automated secure bulk recovery is still deferred and old local history may be unrecovered.
- Central and node durable files are JSON/JSONL; public cert/CRL payloads and code records can grow. Event history remains append-only; enrollment state is separate.
- CRL enforcement is active only for newly enrolled agents carrying `tls_crl_file`; legacy CA-only configurations are backward compatible and do not gain revocation checks automatically. Disconnected clients cannot receive immediate revocation.
- The node TLS service uses Uvicorn cert/key options and renewal logic requests a supervisor restart. Native systemd lifecycle, TLS handshake from another machine, host interface binding, Docker host networking, Avahi, IPv6, automatic signed-installer CA trust, Windows/macOS heartbeat modes, and production CA custody remain unvalidated.
- Phase 7B.5 owns universal bootstrap/install-mode integration and automatic trust distribution. No unsupported Windows/macOS heartbeat artifact is advertised.

## Phase 7B.5 discovery and native installer integration

The Linux development installer discovers the selected laboratory's node from central HTTPS at `/api/v1/labs/{lab_id}/discovery`. The response is non-cacheable and contains only the lab ID, administrator-approved heartbeat URL, public CA, and certificate expiry. It contains no node credential or machine inventory. The client authenticates central with system trust, then requires a CA-verified HTTPS `/health` response from the exact approved node before transmitting the one-time device code. This prevents mDNS advertisements from acting as trust anchors.

For heartbeat mode, the node code is entered at a hidden terminal prompt. The node UUID is stable in node data, and an EC P-256 private key/CSR is generated locally; central authorizes the lab hostname and returns the leaf certificate, chain and unique central credential. The development Linux systemd unit is `lab-monitor-node.service`, its data directory is `/var/lib/lab-monitor-node`, and the agent remains an independent service/data owner. Combined installation installs the node first and leaves it working if agent setup must be resumed.

Systemd restarts the native node process after the existing renewal worker requests restart. Renewal writes a new versioned key/certificate, validates the pair, persists its config pointer, and retains prior files. Central revokes the old certificate at issuance, so there can be a short listener restart/CRL propagation window; a disconnected client cannot learn a new revocation immediately. Agent recovery fetches a fresh signed CRL over CA-verified TLS, validates its signature and freshness, then rebuilds the enforcing HTTP client. It never disables TLS verification. A valid still-fresh cached CRL is used during bounded transient outages; stale/invalid CRL plus unavailable refresh blocks network I/O while local event collection continues.

The bundle only supports Linux x86_64 as a development artifact. Windows native service mode and macOS arm64/x64 remain unavailable in the universal installer. No node service was installed in this phase.
