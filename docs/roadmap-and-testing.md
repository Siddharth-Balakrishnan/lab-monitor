# Development roadmap and validation strategy

The phases below are sequential delivery gates. Phases 0 through 3 have been implemented; Phase 4 requires explicit approval. Every gate reports changed files, executed tests and results, limitations, approval decisions, and recommended next steps.

## Phase 0 — foundation (complete)

Deliver architecture, data schema, API contracts, platform shutdown approach, limitations, directory skeleton, and testing plan. Verify documentation references and workspace structure. No runtime claims or tests of functionality.

## Phase 1 — shared core and Linux agent (implemented; native validation pending)

Build typed config validation, local UUID generation, single-writer locking, append-only JSONL with `fsync`, atomic JSON state, resilient JSONL reader, Linux boot ID adapter, logind delay-inhibitor shutdown integration, startup/recovery state machine, local last-active updates, and systemd service plus install/uninstall scripts. Preserve data across update/uninstall. Add a small CLI for enrollment/config inspection only if needed. Gate: repeated service starts in one boot yield one startup; new boot with unfinished prior session yields one clearly qualified unexpected shutdown; genuine shutdown yields one confirmed shutdown; offline operation keeps all events.

Tests: pure unit tests for configuration, UUID persistence, event schema, UTC serialization, interrupted JSONL tail, atomic replace failures, state rebuild, same-boot restarts, different-boot recovery, and no shutdown on generic stop. Linux integration tests on disposable VM/hardware for `PrepareForShutdown`, inhibitor release, bounded deadline, reboot/poweroff, sleep, and service restart. Never induce real shutdown on the developer workstation for a test.

## Phase 2 — lab node and synchronization (implemented; native/container validation pending)

Implement authenticated FastAPI node endpoints; durable event batch ingestion; rebuildable dedup index; lab-scoped device registration; in-memory availability; compact status snapshot; agent httpx sync with bounded retries and persisted acknowledgment state; node forwarding queue/state. Gate: a receiver acknowledges only durable events; retransmission after lost response produces one historical record; a server outage does not stop local recording; node restart preserves pending records.

Tests: ASGI endpoint tests for valid, invalid, duplicate, conflicting-ID, oversize, wrong-lab, and unauthorized requests; fault injection before append, after append before acknowledgment, and during state replace; simulated network disconnect/reconnect and delayed historical delivery. Confirm heartbeat traffic does not grow event JSONL.

## Phase 3 — central server (implemented; deployment validation pending)

Implement configurable multi-lab file repository, node authentication, event ingestion and deduplication, status snapshot ingestion, lab/device queries, date filters, and CSV/JSONL exports. Add dashboard read authentication. Gate: stable device IDs determine storage paths; renames retain history; stale lab nodes yield `UNKNOWN`; late events do not overwrite newer status; exported records match filtered source events.

Tests: multi-lab isolation, path traversal, node credential scoping, central restart, lost acknowledgment, malformed tail recovery, pagination/filter boundaries, UTC/timezone parsing, and export content. Exercise one-writer deployment rule.

## Phase 4 — dashboard

Build Jinja2 overview, lab summary, device list/detail, timezone presentation, event filters, and vanilla-JS status refresh. Show `NEVER SEEN` separately from `UNKNOWN`, `UNREACHABLE`, and `SHUTDOWN`. Gate: no full reload for routine status refresh, responsive layouts, keyboard access, and no forbidden utilization/uptime metrics.

Tests: route/template tests, representative status transitions, filter/export links, and browser inspection at desktop and narrow widths. Verify no sensitive credential data appears in HTML or browser responses.

## Phase 5 — Windows support

Implement Windows Service integration with native SCM preshutdown handling and verified boot-session identity. Package standalone x86_64 executable and EXE/MSI installer with display-name, lab, node URL, and hostname-use controls. Gate: native Windows 10 and 11 runs demonstrate automatic service start without login, service stop vs shutdown distinction, storage persistence, offline recovery, and installer upgrade/uninstall behavior.

Tests: Windows VM/hardware poweroff/restart, Fast Startup, hibernate, update/restart, abrupt power loss, and shutdown time budget. Build and validate installer on Windows; record OS build, artifact, and test evidence.

## Phase 6 — macOS Intel support

Prototype a system-context shutdown signal first. Implement macOS boot identity adapter and LaunchDaemon, plus terminal install/uninstall scripts and Intel-compatible package only after native hook feasibility is established. Gate: distinguish actual shutdown/restart from launchd stop and update, or explicitly document that confirmed shutdown cannot be captured and obtain a revised requirement before claiming full support.

Tests: native Intel macOS boot without login, shutdown/restart, sleep/wake, launchd restart, offline behavior, persistence, install/upgrade/uninstall, and package validation. Linux tests do not satisfy this gate.

## Phase 7 — deployment and reliability

Add Docker Compose for lab node and central with persistent volumes, health checks, scoped credentials, and CAI server deployment instructions. Run multi-machine/multi-lab and long-outage simulations. Gate: no data loss or duplicate history under interrupted upload/acknowledgment, node and central restarts, prolonged disconnection, and recovery. Review TLS, permissions, token rotation, backup/restore, bounded file growth for state/logs, and dashboard access. External deployment requires separate approval.

## Test layers and evidence

1. **Pure unit tests:** deterministic clocks, fake boot IDs, fault-injected filesystem and network interfaces; fast and platform-neutral.
2. **Service/API integration:** temp directories, ASGI clients, real JSONL files, process restarts, interruption at every durability boundary.
3. **Native platform tests:** real service manager and shutdown notifications on disposable target OS VMs or hardware. Record OS version, test steps, and observed files/events.
4. **End-to-end simulations:** multiple agents and labs, node and central outages, lost acknowledgments, late events, and exports.
5. **Manual dashboard review:** desktop/mobile layouts, timezone display, accessibility, live refresh, and no forbidden metrics.

Do not equate mocked shutdown callbacks with native shutdown validation. Preserve test data as fixtures only; never use actual administrator credentials in tests. A phase gate is incomplete when required tests are blocked—report the block explicitly.

## Design risks to resolve early

- macOS LaunchDaemon has no established reliable user-space shutdown hook in this design. Phase 6 requires a feasibility prototype and possibly a product decision.
- Windows Fast Startup/hibernate may complicate a stable power-session identifier. Validate against the actual OS behavior before shipping.
- `logind` can be absent or configured with a shorter delay window. Linux must degrade visibly and preserve history without false confirmations.
- JSONL scanning and ID-index rebuild cost grows with history. Start with bounded batches and monthly files; measure before introducing derived indexes. Never replace source files with an index as historical authority.
- A node restart loses in-memory freshness. Restored status remains stale until new device heartbeats; central should expose that uncertainty.
- Exact shutdown time is generally unknowable after an abrupt power loss. Recovery records a last-known-active bound and observation time only.
