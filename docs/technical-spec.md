# Technical specification — Phase 0

## Scope and boundaries

The agent owns device identity, local event history, and power-session state. Each lab node owns reception and forwarding for exactly one configured lab. The central server owns the aggregate file repository, status snapshot, read APIs, exports, and dashboard. Data flows agent → lab node → central; direct agent-to-central writes are excluded. Agents continue recording and retrying without either server.

```
Computer agent ── durable event batches + ephemeral heartbeats ──> Lab node
     local JSONL                                              local JSONL + JSON state
                                                               │
                                              durable batches + node/status heartbeats
                                                               ▼
                                                       Central + dashboard
                                                       lab/device JSONL + JSON
```

## Identity and configuration

On first authorized enrollment, generate a UUIDv4 device ID and persist it in `config.json`; subsequent starts load it. Never derive identity from hostname, MAC, or IP. Obtain hostname from the OS at each start, retaining optional administrator display name. Enrollment supplies `laboratory_id`, node URL, credential, heartbeat interval (30 s default), sync interval (60 s default), retry caps, and TLS settings. Validate ranges, URL scheme, lab ID syntax, and credential presence. Reassignment to another lab is an explicit admin operation with documented history handling, not a silent config edit. Paths default to `/var/lib/lab-monitor/`, `C:\ProgramData\LabMonitor\`, and `/Library/Application Support/LabMonitor/`; a configured override supports development/testing.

Local files: `config.json` (identity/config), `events.jsonl` (permanent originals), `sync-state.json` (acknowledged event IDs and last successful sync time), `session-state.json` (power-session token, startup/shutdown IDs, last known active UTC, session condition), `agent.log` (diagnostics, rotated with retention). Restrict data directory and credential permissions to service/admin principals. Do not log secrets.

## Power sessions and timestamps

Platform adapter returns a boot identifier or stable boot-time token. The agent holds a single-writer lock. On start, reconcile `session-state.json` with `events.jsonl`: if the current token is unchanged, do not append another startup. If the previous token differs and has no confirmed shutdown, append `unexpected_shutdown` tied to the old session with `metadata.last_known_active_at` and `metadata.exact_shutdown_at: null`; the event timestamp is the recovery observation time, not an asserted power-off time. Then append one `startup` for the current token. Rebuild mutable state from durable events after an interrupted state write. If boot identity is unavailable or ambiguous, fail conservatively and log the problem; never invent a shutdown or duplicate startup.

On a verified OS shutdown notification, append exactly one `shutdown` for the current session, flush and `fsync` the event file, then atomically update session state before network work. Retry uploads only within a configured shutdown deadline, leave unacknowledged events locally, and release the OS hook promptly. A service restart, update, SIGTERM, stop command, suspend, and network loss do not themselves produce shutdown records. Hardware power loss cannot be observed at the moment it happens; recovery is retrospective.

`timestamp_source` distinguishes `agent_clock`, `os_boot_time`, `os_shutdown_notification`, and `recovery_observation`. Event timestamps are ISO 8601 UTC with `Z`. Preserve original source timestamps; receivers add separate `received_at` metadata rather than rewriting events. Clock skew is displayed as a caveat and never treated as proof of ordering across devices.

## Filesystem durability and replay

For each JSONL append, serialize one bounded JSON object plus newline in UTF-8; write and flush, then `fsync` before confirming local persistence. A reader accepts complete valid lines and quarantines/logs an incomplete trailing fragment without discarding earlier valid records. Only a controlled maintenance path may truncate/repair a bad tail; it must preserve raw bytes and valid records. Mutable JSON writes use a temporary file in the same directory, flush/`fsync`, atomic replace, and directory flush where supported. Account for Windows replacement and sharing semantics in native tests. One process owns each store; use an OS lock to prevent concurrent writers. Daily/monthly storage rotation is allowed only at file boundaries, with stable event IDs and no history deletion.

Event transfer is at least once. A receiver validates the request envelope, appends valid new events durably, then acknowledges IDs; known IDs are acknowledged again. Receiver dedup indexes are rebuildable from JSONL, so an interrupted index write cannot lose an event. Sender acknowledgment state is a retry optimization: if lost or corrupt, resend retained events and let receiver deduplication resolve them. Never rely on a mutable cursor as the only record of a receiver's durability. Limit batch size and payload size. When some records are invalid, return per-ID rejection without acknowledging them, and continue accepting valid records where the contract allows. Retry timeouts and transient failures with bounded exponential backoff and jitter. A lost response causes safe retransmission. Agent and node retain all historical records; a node's pending queue/state survives central outages.

## Live status model

Heartbeats update in-memory last-seen state and a compact atomic JSON snapshot for restart recovery; they do not append to event JSONL. Central receives a node heartbeat every 30 s by default and has a configured node-unreachable threshold of 90 s. Device status is computed in this order: if the lab node is stale, `UNKNOWN` (while still showing its last known status/time); otherwise if the device heartbeat is fresh, `ONLINE`; otherwise if the latest relevant power session has a confirmed shutdown and no newer startup, `SHUTDOWN`; otherwise if a heartbeat/event was ever seen, `UNREACHABLE`; otherwise `NEVER SEEN`. The 90 s default device threshold is evaluated from node-reported last heartbeat time and receipt freshness. Registration is explicit via authenticated enrollment/first valid device record. Late historical events are compared by power-session identity and event time, never applied as a blind latest-write update. The central service restart loads the last status snapshot but treats it as stale until new node heartbeats arrive.

## Dashboard and storage

Central repository root is configurable. Events live under `logs/<lab-id>/<device-uuid>/events/YYYY-MM.jsonl`; `device.json` holds latest registration/display metadata. Validate lab IDs and UUIDs before constructing paths; reject traversal. Dashboard endpoints read files directly, filter dates in UTC after parsing user timezone input, page results, and stream bounded CSV/JSONL exports. Show total registered, online, shutdown, unreachable, unknown, and node availability; lab summary; device list; device detail with historical records and filters. Device rows show last startup, confirmed shutdown, node-received heartbeat, and successful synchronization timestamps when known. `NEVER SEEN` has its own count/state rather than being folded into another status. Vanilla JavaScript polls a status JSON endpoint and updates visible counters/rows without full reload. No daily uptime or utilization output.

## Security and operations

Use HTTPS in production with administrator-provisioned per-agent credentials scoped to one lab and a separate per-node central credential. Store secret material only in restricted config/secret files, support rotation, and compare credentials safely. Do not put tokens in URL paths or log bodies. Bound request size, event count, field lengths, and JSON depth; reject unknown lab/device bindings. FastAPI/Uvicorn serves node and central APIs; one worker per file store unless a single-writer coordinator is designed. Docker Compose mounts node/central storage volumes and uses health checks. Back up JSONL, JSON state, and credentials per operator policy; ensure backups preserve append-only history. Dashboard access requires authentication before exposing machine inventory; exact auth mechanism is a Phase 3 decision. Avoid exposing service APIs on public networks by default.

## Explicit non-goals

No user activity collection, utilization, daily uptime, Git transport, database, message broker, or central deletion of agent history. Heartbeat loss alone never emits a historical shutdown event.
# Phase 7B.6A.1 node-local read model

Each heartbeat process owns one local JSONL repository and its in-memory availability state. Its read-only dashboard shares that process and uses the same power-duration function as central. The node HTTPS API mounts a password-protected `/dashboard/` only with a configured TLS certificate; a second listener binds only `127.0.0.1` for certificate-outage diagnostics. Both access methods use a separate node-local Argon2id hash, opaque in-memory browser sessions and protected exports. Central administration, enrollment authorization and credential rotation remain central-only. Forwarding failures are recorded as stage/error class and time in atomic forwarding state, without serializing bearer tokens or full exception strings. The underlying agent→node→central event schema and durable acknowledgment contract are unchanged. See [node dashboard](heartbeat-dashboard.md) and [extended outage recovery](extended-outage-recovery.md).
