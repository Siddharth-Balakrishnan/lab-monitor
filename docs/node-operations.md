# Phase 2 heartbeat node operations and API

## Automatic enrollment and TLS

See [heartbeat-node enrollment](heartbeat-node-enrollment.md) for dashboard code issuance, 10-minute expiry, the development Linux CLI, certificate constraints, TLS service options, renewal, and failure/recovery semantics. Enrollment creates the stable node UUID on the node and writes its private P-256 key and central bearer under node data with mode 0600. Uvicorn uses the issued certificate/key when configured. The node retains its JSONL events and forwarding state; central connectivity never gates agent ingestion. No enrollment or key provisioning was run on the live pilot in this phase.

The node is one process for one laboratory. It accepts only provisioned device IDs with their own bearer credentials. Administrative reads use a separate bearer token. It stores history in JSONL, metadata and credentials in JSON, and keeps current heartbeat freshness in memory. Phase 3 adds independent central forwarding; see `central-operations.md`.

## Native Python start

Install Python 3.12+ dependencies with `uv sync --extra node --extra linux --extra test` for development, or install the package with `[node]` on the node host. Use a private data directory outside the source tree in production. Example with local paths:

```sh
uv run --extra node lab-monitor-node --data-dir ./node-data init --lab LAB-01 --admin-token-file ./admin-token
uv run --extra node lab-monitor-node --data-dir ./node-data add-device --device-id DEVICE_UUID --token-file ./device-token
uv run --extra node lab-monitor-node --data-dir ./node-data serve --host 127.0.0.1 --port 8000
```

`DEVICE_UUID` comes from `lab-monitor config show` on the agent after local initialization. Provisioning refuses duplicates or laboratory reassignment. The generated token files are mode 0600; keep them in administrator-controlled storage, copy each device token to its agent's restricted credential file, and set `credential_file` in that agent's configuration. Restart the node after adding devices so its in-memory registration is refreshed. Never put a token in a shell argument, URL, or log. The admin token is required for `GET /api/v1/devices*`. `init --unreachable-threshold 90` sets the liveness threshold (seconds); restart after changing it.

For planned `rit-virtusa` enrollment, wait until the interactive installer displays its new stable UUID, then provision exactly that UUID on the matching node:

```sh
DEVICE_UUID='<UUID displayed by installer>'
sudo systemctl stop lab-monitor-node-rit-virtusa.service
sudo lab-monitor-node --data-dir /var/lib/lab-monitor/nodes/rit-virtusa \
  add-device --device-id "$DEVICE_UUID" \
  --token-file "/root/lab-monitor-secrets/rit-virtusa/device-$DEVICE_UUID.token"
sudo systemctl start lab-monitor-node-rit-virtusa.service
```

Securely transfer that token file to the computer and select it in the installer. Never display its contents.

To retire an enrolled development computer, stop/uninstall its agent first so it cannot continue retrying. Stop the laboratory node, revoke only the device credential, and start the node again:

```sh
DEVICE_UUID='<enrolled UUID>'
sudo systemctl stop lab-monitor-node-rit-virtusa.service
sudo lab-monitor-node --data-dir /var/lib/lab-monitor/nodes/rit-virtusa \
  retire-device --device-id "$DEVICE_UUID"
sudo systemctl start lab-monitor-node-rit-virtusa.service
```

`retire-device` removes the device's authentication hash and records a retirement timestamp in its metadata. It does not delete the device directory or any node JSONL history; central history remains unchanged. Once the new snapshot is accepted, the central device becomes `UNKNOWN` because it is no longer present in snapshots; no `RETIRED` availability state is introduced. The retired token file should be removed from administrator staging after revocation. The computer's own historical files remain untouched.

For local HTTP development use `http://127.0.0.1:8000` as the agent node URL. The agent accepts HTTP only for loopback addresses. Production agents require HTTPS with certificate verification. Terminate TLS at a trusted reverse proxy or provide HTTPS at the service boundary; use a hostname that resolves to the proxy, set access controls, and forward bearer headers without logging them. Do not expose plain HTTP beyond a trusted loopback/local test.

## Docker Compose preparation

From `infrastructure/`, copy `node.env.example` to `.env`, then run `docker compose build`. The Compose file binds the service to loopback by default, runs as UID 10001, and mounts a persistent named volume `node-data` at `/data`. Initialize before starting the service:

```sh
docker compose run --rm heartbeat-node lab-monitor-node --data-dir /data init --lab LAB-01 --admin-token-file /data/admin-token
docker compose run --rm heartbeat-node lab-monitor-node --data-dir /data add-device --device-id DEVICE_UUID --token-file /data/device-token
docker compose up -d heartbeat-node
```

Copy token files out through an administrator-only workflow, then remove plaintext copies from the node volume after securely storing them; the node retains only hashes in `credentials.json`. Compose uses `/health` for its health check. The image build and CLI smoke test passed; a containerized node service and persistent-volume lifecycle have not been exercised. A production deployment needs TLS, persistent volume backups, and node host permissions reviewed first.

The three-node CAI pilot topology and independent provisioning commands are documented in `linux-pilot-preparation.md`. Since the node process locks its data directory, stop that node before `add-device` or `configure-central`, then start it again. The next status snapshot exposes newly registered devices to central. Do not share admin or device tokens across node instances.

## HTTP endpoints

All POST bodies use JSON and `Authorization: Bearer <device-token>`. Only registered device IDs in this node's configured lab are accepted. The request body limit is 1 MiB and event batch limit is 100. Acknowledged event IDs mean JSONL append and `fsync` completed. A duplicate identical event ID is acknowledged again; a conflicting ID is rejected. A lost response can be safely retried.

- `GET /health`: public liveness, returns `{"status":"ok","laboratory_id":"LAB-01"}`.
- `POST /api/v1/heartbeats` (also `/api/v1/agent/heartbeat`): body includes `schema_version`, `laboratory_id`, `device_id`, `power_session_id`, `system_hostname`, optional `display_name`, `operating_system`, and UTC `sent_at`. Returns `{"schema_version":1,"received_at":"...Z"}`. Heartbeats update metadata and in-memory freshness, never historical JSONL.
- `POST /api/v1/events/batch` (also `/api/v1/agent/events`): body includes `schema_version`, `laboratory_id`, `device_id`, and `events` following `docs/api-contracts.md`. Returns `acknowledged_event_ids` and per-event `rejected` codes. Valid events in mixed batches are durably stored before acknowledgment.
- `GET /api/v1/devices`, `GET /api/v1/devices/{device_id}`, `GET /api/v1/devices/{device_id}/events`: require the administrator bearer token; return metadata/status or stored history. No credentials or token hashes are returned.

Example local request after provisioning (illustrative; keep the real bearer value in a restricted file or client secret store):

```http
POST /api/v1/heartbeats HTTP/1.1
Content-Type: application/json
Authorization: Bearer <device-token>

{"schema_version":1,"laboratory_id":"LAB-01","device_id":"DEVICE_UUID","power_session_id":"linux:BOOT_ID","system_hostname":"labpc-01","operating_system":"linux","sent_at":"2026-12-19T08:00:30Z"}
```

`400` indicates invalid envelope or heartbeat, `401` invalid/missing credential, `413` oversize body, `415` wrong content type, and `503` unavailable durable storage. Individual invalid events are returned in `rejected` without acknowledging those IDs. The agent retries transient failures; do not interpret an HTTP timeout as proof of failed storage.

## Availability and restart behavior

Default heartbeat interval is 30 seconds and the node expires live heartbeats after 90 seconds using monotonic elapsed time since receipt. Fresh heartbeat means `ONLINE`. A confirmed shutdown for the latest power session means `SHUTDOWN` once no fresher heartbeat exists. Expired heartbeat without confirmed shutdown means `UNREACHABLE`. A registered device with no activity is `NEVER SEEN`. After node restart, history is reconstructed but prior live heartbeat freshness is not trusted; a device with history and no new heartbeat is `UNKNOWN` unless its latest session has a confirmed shutdown. Delayed old shutdowns do not replace a newer live status. No missing heartbeat creates a shutdown record.

## Storage and forwarding preparation

`node-data/config.json` identifies the lab, stable node UUID, threshold, and optional central URL/credential-file path; `credentials.json` stores device token hashes. Each `devices/<device-id>/device.json` stores latest metadata and heartbeat receipt time. Events are stored under `devices/<device-id>/events/YYYY-MM.jsonl`. `forwarding-state/state.json` holds acknowledged central event IDs. The Phase 3 `CentralForwarder` sends bounded idempotent batches and updates that file only after central durable acknowledgment. The separate background loop sends status snapshots without adding historical events. `logs/node.log` stores diagnostics.

The node must run one worker per data directory. Parallel HTTP requests are serialized around file mutations by a process lock. Multiple Uvicorn workers or independent node processes pointing at the same directory are unsupported. Back up the persistent volume; deleting it loses the node's copies and credentials, although original agent histories remain on the computers.

## Phase 5 connection diagnostics

An enrolled agent can call `GET /api/v1/diagnostics/device/{device_id}` with its own bearer credential. This non-mutating endpoint reports the node's central forwarding status and pending event count without generating a heartbeat or historical event. The agent CLI `lab-monitor test --json` checks this endpoint; central outage is a warning for local installation. The node now persists the last successful central status snapshot time in `forwarding-state/state.json` so diagnostics can distinguish recent central contact from an old event acknowledgment.

## Universal installer enrollment (development Linux scope)

Use the Phase 7B.5 signed Linux bundle. The administrator first configures the heartbeat hostname and issues a short-lived heartbeat enrollment code in the central laboratory detail page. The operator selects **Install heartbeat node**, enters the central HTTPS origin and hostname, and supplies the code only at the hidden prompt. Device-agent enrollment is separate and uses a lab-scoped device code. Central discovery supplies the approved node URL and public CA over verified HTTPS; the installer validates node TLS before sending an agent code. Do not use `curl` output, mDNS results, or an arbitrary node certificate as a trust source.

Native systemd activation, LAN access/firewall policy, reboot, renewal-supervisor and node replacement remain separately approved deployment validations.
# Node-local dashboard (0.6.10 development)

The native node process serves a local, read-only dashboard on `http://127.0.0.1:8202/` and, when its TLS listener is configured, `https://APPROVED_NODE_HOST:8201/dashboard/`. Set the separate node-local login using the hidden `lab-monitor-node --data-dir /var/lib/lab-monitor-node set-dashboard-password` prompt; never reuse the central administrator password. The installer also prompts during node or combined mode. Exports and event history require login; the dashboard performs no central mutation. If the dashboard port is occupied, select another free loopback port via a reviewed systemd service override. Avoid public proxy or Cloudflare routes to this interface. Review [dashboard](heartbeat-dashboard.md) and [outage recovery](extended-outage-recovery.md) before operating it.
