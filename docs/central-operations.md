# Phase 3 central server and multi-laboratory synchronization

## Automated heartbeat-node enrollment

Register a laboratory through Dashboard → Laboratories without a node UUID to leave it pending for automated enrollment. Enter the expected computer count. On its detail page set the exact internal DNS hostname and generate a short-lived code. The code appears once in an authenticated no-store page. Replacing an active node requires a typed confirmation; it revokes the prior bearer only when new enrollment completes. Full local Linux workflow, API formats, CA custody, limitations and recovery semantics are in [heartbeat-node-enrollment.md](heartbeat-node-enrollment.md).

On a protected future central host, initialize its node CA once after approved key custody and storage backup:

```sh
lab-monitor-central --data-dir /var/lib/lab-monitor-central init-node-ca --common-name 'Lab Monitor Node CA'
```

This command refuses overwrite, prints only the public certificate path, and stores the private CA key plus enrollment derivation seed under `<data-dir>/pki/` with restrictive permissions. Do not run this against the local pilot or use generated keys as production credentials without an approved deployment and custody plan. The public CA endpoint is `GET /api/v1/pki/ca.pem`; the signed public CRL is `GET /api/v1/pki/crl.pem`. Central uses one process, atomic JSON state files and a directory lock; rate limiting is process-local. Newly enrolled agents validate and enforce signed CRL freshness, while legacy agent configurations without CRL configuration retain CA-only compatibility. Offline revocation cannot be immediate. See `heartbeat-node-enrollment.md` and the Phase 7B.5 deployment runbook for current trust and renewal behavior.

Architecture invariant: the central server receives records/status from laboratory nodes; computer agents communicate only with their assigned node. The dashboard is served by the same central FastAPI process. No external deployment has been performed.

## Native local setup

Use Python 3.12+ and `uv sync --extra linux --extra node --extra central --extra test`. Keep data and token files in private directories. Example with two labs and four simulated computers:

```sh
uv run lab-monitor-central --data-dir ./central-data init
uv run lab-monitor-node --data-dir ./node-1 init --lab LAB-01 --admin-token-file ./secrets/node-1-admin
uv run lab-monitor-node --data-dir ./node-2 init --lab LAB-02 --admin-token-file ./secrets/node-2-admin
uv run lab-monitor-node --data-dir ./node-1 show
uv run lab-monitor-node --data-dir ./node-2 show
uv run lab-monitor-central --data-dir ./central-data add-lab --lab LAB-01 --name 'Laboratory 1' --node-id NODE_1_UUID --token-file ./secrets/node-1-central
uv run lab-monitor-central --data-dir ./central-data add-lab --lab LAB-02 --name 'Laboratory 2' --node-id NODE_2_UUID --token-file ./secrets/node-2-central
uv run lab-monitor-node --data-dir ./node-1 configure-central --url http://127.0.0.1:8100 --credential-file ./secrets/node-1-central
uv run lab-monitor-node --data-dir ./node-2 configure-central --url http://127.0.0.1:8100 --credential-file ./secrets/node-2-central
```

Substitute the stable `node_id` printed by each node's `show` command. Provision each agent's device ID on its own lab node with `add-device --device-id ... --token-file ...`; point each agent at that node URL and its device token. Start the three services in separate terminals:

```sh
uv run lab-monitor-central --data-dir ./central-data serve --host 127.0.0.1 --port 8100
uv run lab-monitor-node --data-dir ./node-1 serve --host 127.0.0.1 --port 8000
uv run lab-monitor-node --data-dir ./node-2 serve --host 127.0.0.1 --port 8001
```

The central CLI also provides `--version`, `list-labs`, `list-devices`, and `status`. Stop a service before adding labs, devices, or changing its central configuration; each service holds an exclusive data-directory lock. The node sends a complete status snapshot every 30 seconds and retries historical forwarding every 60 seconds by default. These are configurable as `central_heartbeat_interval_seconds` and `forward_interval_seconds` in node `config.json` while stopped. Retry backoff starts at 2 seconds and caps at 60 seconds. A failed central request never delays agent-to-node durability acknowledgments.

## Authentication and transport

New central initialization prompts for one administrator password without echo. It is stored with Argon2id; use `recover-admin` with the service stopped to set a replacement. Older `admin_hash` credentials are migrated on the first successful browser/API administrator login. Existing per-node token hashes and node-scoped bearer authentication remain separate and compatible. The HTTP API still accepts bearer authentication for administrative API clients; the dashboard uses opaque, in-memory browser sessions and never exposes its bearer credential to JavaScript. See [Phase 7B.2 administrator and settings operations](phase-7b2-admin-auth-settings.md).

### RIT Virtusa COE Lab provisioning

Planned laboratory: **RIT Virtusa COE Lab**, ID **`rit-virtusa`**, 11 Ubuntu PCs, CAI server infrastructure. Lowercase IDs are accepted by the shared validator and used verbatim as filesystem directory names after full validation. No lab is created by this documentation.

Use service-owned data directories and an administrator-only secret directory. Stop the process that owns each data directory before running its CLI, because the server holds an exclusive lock:

```sh
CENTRAL_DATA=/var/lib/lab-monitor-central
NODE_DATA=/var/lib/lab-monitor/nodes/rit-virtusa
SECRETS=/root/lab-monitor-secrets/rit-virtusa
sudo install -d -o root -g root -m 0700 "$SECRETS"

# First-time initialization only. Enter the one administrator password at
# hidden prompts. Keep central-data and this operator session protected.
sudo lab-monitor-central --data-dir "$CENTRAL_DATA" init

# First-time node initialization only. Its administrator credential is node-local.
sudo lab-monitor-node --data-dir "$NODE_DATA" init --lab rit-virtusa \
  --admin-token-file "$SECRETS/node-admin.token"
NODE_ID=$(sudo lab-monitor-node --data-dir "$NODE_DATA" show |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["node_id"])')

# Stop central before changing its credential/laboratory files.
sudo systemctl stop lab-monitor-central.service
sudo lab-monitor-central --data-dir "$CENTRAL_DATA" add-lab \
  --lab rit-virtusa --name 'RIT Virtusa COE Lab' --node-id "$NODE_ID" \
  --token-file "$SECRETS/rit-virtusa-central.token"
# Copy this per-node central credential to a restricted file in NODE_DATA,
# then configure the node while it is stopped.
sudo install -o root -g lab-monitor-node -m 0640 \
  "$SECRETS/rit-virtusa-central.token" "$NODE_DATA/central-credential"
sudo systemctl stop lab-monitor-node-rit-virtusa.service
sudo lab-monitor-node --data-dir "$NODE_DATA" configure-central \
  --url https://<central-internal-host> \
  --credential-file "$NODE_DATA/central-credential"
sudo systemctl start lab-monitor-central.service
sudo systemctl start lab-monitor-node-rit-virtusa.service
```

The unit names and central URL above are deployment examples; use the names configured on the CAI server. Keep the central administrator token only in the central admin workflow. The node receives only its own node-to-central credential; every computer receives a separate device token.

To rotate the single administrator token, choose a new protected output path (the CLI refuses to overwrite it), stop central, rotate, restart, verify the new token, then remove the old plaintext token copy:

```sh
sudo systemctl stop lab-monitor-central.service
sudo lab-monitor-central --data-dir "$CENTRAL_DATA" rotate-admin-token \
  --token-file "$SECRETS/central-admin-rotated-2026-12.token"
sudo systemctl start lab-monitor-central.service
```

This compatibility command replaces the administrator password with a random value stored in the specified protected file. Prefer `recover-admin` for a human-chosen password entered through hidden prompts. No additional administrator account is created. Restarting central invalidates browser sessions.

Node-to-central production URLs require HTTPS with certificate verification. The node CLI permits loopback HTTP for local tests; `--allow-local-http` additionally allows the internal Compose service name `central` **only for local Compose testing**. Use a trusted TLS reverse proxy or equivalent for actual deployment. Bind service ports to loopback by default and protect token files and volumes. Do not use multi-worker Uvicorn with one data directory.

## Central API

All POST requests require `Content-Type: application/json`, schema version 1, and a node-scoped bearer token. Request size is limited to 1 MiB. Read requests require the central admin bearer token except `/health`.

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Public process liveness |
| `POST /api/v1/nodes/events/batch` | Up to 100 historical events; durable per-ID acknowledgment |
| `POST /api/v1/nodes/heartbeat` | One part of a bounded, paginated live status snapshot |
| `GET /api/v1/laboratories`, `/{lab_id}`, `/{lab_id}/devices` | Lab and device summaries |
| `GET /api/v1/devices`, `/{device_id}`, `/{device_id}/events` | Device metadata and history |
| `GET /api/v1/events` | Filtered, paginated history |
| `GET /api/v1/summary` | Lab/node/device status counts |
| `GET /api/v1/export/jsonl`, `/api/v1/export/csv` | Filtered historical exports |

The Phase 0 paths `/api/v1/node/events` and `/api/v1/node/status` remain accepted aliases. Event batch body:

```json
{"schema_version":1,"laboratory_id":"LAB-01","node_id":"NODE_UUID","events":[{"schema_version":1,"event_id":"EVENT_UUID","device_id":"DEVICE_UUID","laboratory_id":"LAB-01","system_hostname":"labpc-01","operating_system":"linux","power_session_id":"linux:BOOT_ID","event_type":"startup","event_timestamp":"2026-12-19T08:00:00Z","timestamp_source":"os_boot_time"}]}
```

The response contains `schema_version`, `acknowledged_event_ids`, and `rejected` entries. Acknowledgment follows durable append and `fsync`. Repeating an identical ID is acknowledged again; conflicting payloads are rejected. An HTTP timeout may mean the acknowledgment was lost, so nodes retransmit. `400` means invalid envelope, snapshot, or batch count; `401` invalid scope/credential; `413` oversized request; `415` wrong content type; `503` unavailable durable storage. Per-event validation failures appear in `rejected`, without acknowledging those IDs.

A node snapshot contains `laboratory_id`, `node_id`, `snapshot_id`, UTC `generated_at`, `software_version`, zero-based `part_index`, `part_count`, and up to 50 device objects. Each device includes ID, laboratory ID, hostname/display name, OS, current node status, power session ID, last node-received heartbeat UTC, and monotonic heartbeat age in seconds. The central server commits live device metadata only after all parts arrive. Snapshot generation time must be recent; older snapshots are rejected. A maximum of 100 parts (5000 devices) is supported per snapshot in this version.

Historical query parameters: `laboratory_id`, `device_id`, `name` (hostname or display name), `operating_system`, `event_type`, `from` (inclusive UTC), `to` (exclusive UTC), `power_session_id`, `offset`, and `limit` (1–1000; default 100). Results are sorted by parsed UTC event time, lab ID, device ID, then event ID. The query response has `items`, `total`, `offset`, and `limit`; exports use the same filters. Summary keys are `laboratories`, `nodes_online`, `nodes_unreachable`, `devices`, `online`, `shutdown`, `unreachable`, `unknown`, and `never_seen`. No uptime or utilization values are calculated.

## Files and availability

`central-data/config.json` sets node expiry (90 seconds by default). `credentials.json` stores token hashes. Each laboratory has `laboratories/LAB-01/laboratory.json` and `devices/<device-uuid>/device.json` plus `events/YYYY-MM.jsonl`. Month selection uses the **original event timestamp**, never receipt time. `logs/central.log` contains structured diagnostics. JSONL files are append-only; atomic JSON state is derived metadata. On startup, the server rebuilds event dedup indexes and archives incomplete trailing fragments without discarding prior complete records.

Node liveness is measured from server-side receipt with a monotonic clock. When a node expires, all its devices become `UNKNOWN`; their separate `last_known_status` remains visible. After a central restart, stored timestamps do not restore live availability. A new complete, fresh node snapshot is required. `ONLINE` also expires based on the device's age at snapshot generation plus elapsed time since generation. Historical event batches never change live status. Missing heartbeats never create shutdown events.

Each central device metadata file persists `onboarded_at`. Newly seen devices use the central server's first observation time (first accepted event or completed snapshot) as this boundary. Existing repositories without the field are upgraded atomically using the earliest stored event as the known-history boundary; a never-seen legacy registration uses its first recovered central observation. The details-page ON/OFF totals are calculated from the complete stored event list, clamped to this boundary. ON intervals require a session startup paired to that session's normal shutdown, an unexpected-shutdown event's last-known-active checkpoint, or a current ONLINE snapshot for the same ongoing session. OFF intervals require a normal OS shutdown notification followed by a later startup. All other time is shown as unknown. Overlap and duplicate event IDs cannot increase totals. Times are derived from OS notifications/boot timestamps and do not measure physical power state; no daily uptime is computed.

## Docker Compose and CAI server preparation

`infrastructure/compose.yaml` defines a central service and one lab node with separate named persistent volumes and health checks. `compose.multi-lab.yaml` adds a second independent node volume/port for local integration. Copy `central.env.example` to `infrastructure/.env` for loopback bindings, build images with `docker compose -f infrastructure/compose.yaml build`, and provision each volume using `docker compose run --rm` with the corresponding CLI before starting services. For local Compose testing, configure each node's central URL as `http://central:8100` using `--allow-local-http`. Keep generated plaintext token files in restricted storage and remove extra copies from shared volumes after provisioning.

For the prepared three-laboratory local pilot (`LAB-LINUX`, `LAB-MAC`, `LAB-TEST`), use `docs/linux-pilot-preparation.md` and `infrastructure/compose.pilot.yaml`. Central `add-lab` remains an offline/maintenance CLI and requires central to be stopped under its exclusive data lock. A device is dynamically added to central when an authorized event or node snapshot is accepted.

Phase 7B.1 adds authenticated dashboard management for creating a laboratory and binding its unique node UUID, editing the display name and expected device count, rotating a node credential, and retiring a lab. These durable JSON changes update the running central process and do not require routine restart. A fresh node credential is displayed once and only its hash is stored by central. Rotation takes effect immediately; update the node's restricted credential file before expecting it to reconnect. Retirement revokes node requests and preserves all lab/device/event history. Retired labs remain queryable and are excluded from active summary counts. Expected device counts never create device records. Read [laboratory management](laboratory-management.md) for steps, authentication boundaries, and recovery considerations. Node-local `add-device`/`retire-device` remain maintenance CLI actions that currently require stopping their node process.

For a later CAI server deployment, allocate persistent filesystem or Docker volumes separately for each node and central repository; back them up together with credential hashes and keep original agent histories on the computers. Place the central and node APIs behind authenticated TLS, configure DNS and firewall rules through the server administrator, choose one Uvicorn worker per data directory, verify restore and volume lifecycle, and validate native Linux shutdown behavior first. **No CAI deployment, public endpoint, DNS change, or firewall change was performed in Phase 3.**

## Phase 4 dashboard

The central service now serves the dashboard at `/login` on its existing port. Read `docs/dashboard.md` for session security, routes, local timezone filtering, exports, and browser validation. The Docker image includes templates, CSS, and JavaScript in the installed wheel. Production HTTPS should set `dashboard_secure_cookies: true` in `central-data/config.json`. The bearer-authenticated administrative API remains available unchanged.
