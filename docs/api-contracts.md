# Data schema and HTTP contracts (proposed v1)

These are the version 1 event and wire contracts. Phase 2 implements agent-to-node traffic and Phase 3 implements node-to-central traffic. The central API also provides the equivalent `/api/v1/nodes/*` paths documented in `central-operations.md`. Every version change must be explicit.

## Event JSONL schema

One UTF-8 JSON object per complete line; no line mutation. Required keys: `schema_version` (integer `1`), `event_id` (UUID), `device_id` (UUID), `laboratory_id` (restricted string such as `LAB-01`), `system_hostname` (nonempty string), `operating_system` (`linux|windows|macos`), `power_session_id` (opaque stable string scoped to device), `event_type` (`startup|shutdown|unexpected_shutdown`), `event_timestamp` (UTC ISO 8601 with `Z`), `timestamp_source` (`agent_clock|os_boot_time|os_shutdown_notification|recovery_observation`). `display_name` is optional string or null. `metadata` is optional bounded JSON object. Unknown fields are rejected for v1 until a versioned extension exists.

Example startup:

```json
{"schema_version":1,"event_id":"fa0178cf-f0d7-49eb-a56e-a7588e3af5df","device_id":"cbec6262-1a32-4b66-8d96-582faec3c603","laboratory_id":"LAB-01","system_hostname":"labpc-01","display_name":"Front Row 01","operating_system":"linux","power_session_id":"linux:839f0b1b-914f-43bc-a063-c76092c132df","event_type":"startup","event_timestamp":"2026-12-19T08:00:00Z","timestamp_source":"agent_clock"}
```

Example recovery (the event time is when recovery was observed, not the shutdown time):

```json
{"schema_version":1,"event_id":"996ac8e4-01f8-4b37-99e7-9685a86f3b03","device_id":"cbec6262-1a32-4b66-8d96-582faec3c603","laboratory_id":"LAB-01","system_hostname":"labpc-01","operating_system":"linux","power_session_id":"linux:previous-boot-token","event_type":"unexpected_shutdown","event_timestamp":"2026-12-19T08:00:00Z","timestamp_source":"recovery_observation","metadata":{"last_known_active_at":"2026-12-18T17:42:30Z","exact_shutdown_at":null}}
```

The `unexpected_shutdown` metadata keys above are mandatory for that type. `shutdown` means a confirmed OS shutdown notification, with source `os_shutdown_notification`. For a shutdown, the timestamp is notification time, not necessarily the exact power-off instant. A UUID event ID is generated once before append and remains unchanged through every retry and hop. Receivers preserve the event object and add reception timestamps only to separate state/metadata files.

## Configuration and state

`config.json` schema 1 includes `device_id`, `laboratory_id`, `heartbeat_node_url`, `heartbeat_interval_seconds` (default 30), `sync_interval_seconds` (default 60), `retry` (`initial_seconds`, `maximum_seconds`, `multiplier`, `jitter_fraction`), `auth` (credential reference or enrolled token), optional `display_name`, and last observed `system_hostname`. TLS verification is on by default. Production enrollment requires HTTPS; local development may explicitly permit loopback HTTP. Secret file or credential reference is preferred to embedding a raw token in exportable config.

`session-state.json` includes schema version, active `power_session_id`, startup and confirmed-shutdown event IDs, `last_known_active_at`, and the state of the current session. `sync-state.json` includes schema version, acknowledged event IDs, and last successful synchronization time. Session state is reconstructed from local events after an interrupted write. A lost sync state causes safe retransmission of retained events; it cannot be inferred from local history alone. Node state similarly records central acknowledgments and last-seen device snapshots.

## Common HTTP rules

All requests use `Content-Type: application/json`, schema version `1`, UTC timestamps, and bearer credentials in `Authorization`. Credentials are scoped to the configured lab and authenticated at every hop. Production transport is HTTPS with verified server certificates. Wrong lab, invalid schema, oversize request, and malformed identifiers are rejected before path construction. Batch limit initially 100 events and 1 MiB; tune only after measurement. Use `400` for malformed content, `401/403` for authentication/authorization, `413` for oversized body, and `503` for unavailable durable storage. A receiver must never return an acknowledgment before `fsync` succeeds.

## Agent → lab node

The Phase 2 node implements the paths below and aliases `/api/v1/events/batch` and `/api/v1/heartbeats`. The agent transport uses the alias paths. See `node-operations.md` for provisioning and operational details.

`POST /api/v1/agent/events` body:

```json
{"schema_version":1,"laboratory_id":"LAB-01","device_id":"cbec6262-1a32-4b66-8d96-582faec3c603","events":[{"schema_version":1,"event_id":"fa0178cf-f0d7-49eb-a56e-a7588e3af5df","device_id":"cbec6262-1a32-4b66-8d96-582faec3c603","laboratory_id":"LAB-01","system_hostname":"labpc-01","operating_system":"linux","power_session_id":"linux:839f0b1b-914f-43bc-a063-c76092c132df","event_type":"startup","event_timestamp":"2026-12-19T08:00:00Z","timestamp_source":"agent_clock"}]}
```

Response `200` after durable append: `{"schema_version":1,"acknowledged_event_ids":["fa0178cf-f0d7-49eb-a56e-a7588e3af5df"],"rejected":[]}`. Duplicate identical IDs are included in acknowledgments. A duplicate ID with different payload is a conflict and rejected. Partial success is represented with `rejected: [{"event_id":"...","code":"..."}]`; the sender keeps rejected records for inspection and retries only transient failures. A mixed batch may acknowledge valid records only after those records are durable.

`POST /api/v1/agent/heartbeat` body: `{"schema_version":1,"laboratory_id":"LAB-01","device_id":"...","power_session_id":"...","system_hostname":"labpc-01","display_name":"Front Row 01","operating_system":"linux","sent_at":"2026-12-19T08:00:30Z"}`. Response `200` includes `received_at` in UTC. The node uses its own receive time for freshness while retaining `sent_at` as diagnostics. The agent updates its local `last_known_active_at` during operation even when the request fails. A heartbeat is never written to event JSONL.

## Lab node → central

`POST /api/v1/node/events` mirrors batch semantics and adds authenticated `laboratory_id` and `node_id`. Central acknowledges only after its own event file is durable. Node retains original forwarded events and pending IDs after any timeout or lost acknowledgment.

`POST /api/v1/node/status` includes schema version, `laboratory_id`, `node_id`, `sent_at`, and bounded `devices` entries containing `device_id`, `power_session_id`, last node-received device heartbeat UTC or null, and the latest confirmed power-session event IDs/timestamps. Central responds with `received_at`. Send periodic full snapshots plus immediate changes; central uses its receipt time for node liveness. A node restart can rebuild device history from JSONL, but it cannot claim a current device heartbeat until one is observed in the current node process. Status is replaceable state, not an append-only event.

## Central read APIs

`GET /api/v1/overview` returns counts, lab node statuses, and `as_of`. `GET /api/v1/laboratories` and `GET /api/v1/laboratories/{lab_id}/devices` return lab and device summaries with pagination. `GET /api/v1/devices/{device_id}` returns detail scoped by lab when needed. `GET /api/v1/devices/{device_id}/events?from=<UTC>&to=<UTC>&type=<event_type>&limit=<n>&cursor=<opaque>` filters inclusively from and exclusively to. `GET /api/v1/devices/{device_id}/export?format=csv|jsonl&from=...&to=...` streams matching events. API and dashboard require authenticated read access. Sort events by timestamp with event ID as tie breaker; retain raw event type and recovery metadata in exports.

## Idempotence and ordering rules

The `(laboratory_id, device_id, event_id)` key identifies an event. Reject an event if its credential scope, lab, or device differs from the request binding. Arrival order never determines power-session order. A recorded shutdown applies only to its own session; a newer startup supersedes it for live status. An older delayed `unexpected_shutdown` cannot override a currently fresh heartbeat. Node loss produces central `UNKNOWN`, even if the last known device state was online. A missing heartbeat never generates a historical event.

## Phase 5 authenticated node diagnostics

`GET /api/v1/diagnostics/device/{device_id}` requires the existing per-device bearer credential. It is read only: no heartbeat, event, or availability state is created. The response contains schema version, laboratory and device IDs, last genuine heartbeat receipt, whether central forwarding is configured, last successful central status and historical forwarding timestamps, and a count of pending central events. It does not expose credentials or the central URL. `401` means an invalid device credential; `400` means an invalid device ID. Agents use this endpoint for installation tests and do not receive central administrator credentials.

## Phase 7B.4 device enrollment and lifecycle

Device codes are separate from heartbeat enrollment codes. The administrator issues them through the authenticated laboratory page; central persists only a SHA-256 code hash and lifecycle metadata. Codes are scoped to one active lab, default to 24 hours (admin may choose 1–720 hours), and reserve uses durably during prepare. Codes for existing devices require a target UUID and one maximum use. Raw code is returned once in a no-store HTML response.

`POST /api/v1/devices/enroll` is the agent-to-node operation. It requires the exact schema-1 fields `laboratory_id`, stable `device_id`, stable `request_id`, `enrollment_code`, hostname, optional display name, and OS. It is HTTPS-only for non-loopback configurations, source-rate-limited, size-bounded, and does not accept node/central credentials from the agent. The node then calls central:

- `POST /api/v1/nodes/devices/enrollment/prepare` (node bearer, HTTPS) reserves a code use and returns a unique device credential, approved node URL, public CA certificate and signed CRL. Response is `Cache-Control: no-store`.
- The node durably stores the device token hash, then verifies that the token authenticates locally. It persists central-commit work before responding to the agent.
- `POST /api/v1/nodes/devices/enrollment/commit` durably registers metadata/credential state; repeated commit is idempotent. A node worker retries it following a central outage/restart.
- `POST /api/v1/nodes/devices/credential/confirm` confirms staged credential rotation only after the device uses the new token.
- `POST /api/v1/nodes/devices/revocations/ack` acknowledges removal of retired device credentials after node config polling.

An enrollment can be locally authenticated while central registration is still pending after a transient commit failure. The agent stores that state and prints it; the node worker retries it independently. If the node is unreachable, the agent does not create a local credential and reports failure. Retries with the same request ID and unchanged identity fields reuse the prepared token; changed request metadata is rejected. Cross-lab node authorization is checked before code acceptance. The raw device token is never returned to an administrator page.

Node `GET /api/v1/pki/crl.pem` exposes only a signed public CRL. Agents validate it against the enrolled CA, check issuer/signature/lastUpdate/nextUpdate and enable OpenSSL `VERIFY_CRL_CHECK_LEAF`. A valid cache is usable during an outage; stale/invalid CRL blocks network requests but does not block local event recording. CRLs cannot communicate a revocation to disconnected clients. Legacy configs without a CRL path retain the old CA-only behavior until explicitly migrated.
