# Development roadmap and validation strategy

The phases below are sequential delivery gates. Phases 0 through 6 portable implementation are complete. The Phase 7 work packages below are a roadmap only and require explicit user approval before work begins. Every gate reports changed files, executed tests and results, limitations, approval decisions, and recommended next steps.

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

## Phase 7A.1 — native Linux validation (pilot partly passed; lifecycle pending)

One Ubuntu x86_64 0.6.1 pilot has user-reported native evidence for install/service startup, service restart without event changes, node outage/recovery, real reboot, and offline normal shutdown/power-on followed by successful asynchronous event recovery. The user-reported and read-only node/central verification is recorded in `linux-pilot-validation.md`; 0.6.2 is a local development-signed artifact prepared for the upgrade path. Still pending: authorized upgrade and uninstall/reinstall data-preservation tests, direct agent-to-node-to-central comparison from the restricted local agent store, cancelled `PrepareForShutdown(true)` behavior, unexpected power-loss recovery, production TLS, and validation on other declared Linux releases. These outstanding checks must not be represented as passed from portable tests. Do not use this evidence to infer Windows/macOS support or broader lab rollout.

## Phase 7A.2 — native Windows build and validation

Build x86-64 PyInstaller and Inno Setup artifacts on Windows. Validate SCM behavior, automatic startup before login, shutdown/preshutdown handling, Fast Startup enabled and disabled, sleep/hibernate, abrupt VM power loss, offline recovery, ACLs, upgrade, and uninstall. Do not claim support until native results pass.

## Phase 7A.3 — native Intel macOS shutdown investigation

Investigate an authoritative system-context shutdown/restart indication on disposable Intel macOS. Validate system LaunchDaemon stop, update, logout, sleep/wake, restart, shutdown, and abrupt power loss separately. Determine whether trustworthy retrospective records can recover an ended session. Do not fabricate shutdown events or change the event schema silently. Confirmed-shutdown support and any change in its requirements need a documented product decision.

## Phase 7A.4 — Docker persistence and reliability validation

Verify node and central persistent volumes through container recreation, restart, upgrades, and interrupted writes without destructive volume cleanup. Run prolonged network outage, restart, acknowledgment-loss, deduplication, and recovery checks. Confirm no historical loss or duplicate records.

## Phase 7B — production signing and release preparation

Provision and protect production signing credentials outside the repository. Verify trusted key distribution and rotation, reproducible Linux bundles, native Windows installer output, and macOS artifact eligibility only after 7A.3 passes. Ensure the stable manifest lists only validated artifacts. Test online and offline verification and document release rollback.

## Phase 7C — CAI server deployment

Prepare and review Nginx/TLS configuration for `lab.cai-server.site` and `admin-lab.cai-server.site`, static immutable release hosting, protected dashboard proxy, persistent central storage, health checks, backups, and atomic release promotion. Deployment, DNS, firewall, and public exposure each require explicit approval.

## Phase 7D — pilot installation and rollout

After the native and release gates pass, install on an approved disposable or pilot lab cohort. Verify enrollment, dashboards, historical export, offline resilience, upgrades, backup/restore, and removal while retaining logs. Expand in stages only after reviewing pilot evidence and obtaining approval.

## Test layers and evidence

1. **Pure unit tests:** deterministic clocks, fake boot IDs, fault-injected filesystem and network interfaces; fast and platform-neutral.
2. **Service/API integration:** temp directories, ASGI clients, real JSONL files, process restarts, interruption at every durability boundary.
3. **Native platform tests:** real service manager and shutdown notifications on disposable target OS VMs or hardware. Record OS version, test steps, and observed files/events.
4. **End-to-end simulations:** multiple agents and labs, node and central outages, lost acknowledgments, late events, and exports.
5. **Manual dashboard review:** desktop/mobile layouts, timezone display, accessibility, live refresh, and no forbidden metrics.

Do not equate mocked shutdown callbacks with native shutdown validation. Preserve test data as fixtures only; never use actual administrator credentials in tests. A phase gate is incomplete when required tests are blocked—report the block explicitly.

## Design risks to resolve early

- macOS user-space shutdown feasibility remains unresolved; Phase 7A.3 is a release gate. The current adapter does not infer shutdown from SIGTERM or classify an old session as unexpected without evidence.
- Windows Fast Startup/hibernate may complicate a stable power-session identifier. Validate against the actual OS behavior before shipping.
- `logind` can be absent or configured with a shorter delay window. Linux must degrade visibly and preserve history without false confirmations.
- JSONL scanning and ID-index rebuild cost grows with history. Start with bounded batches and monthly files; measure before introducing derived indexes. Never replace source files with an index as historical authority.
- A node restart loses in-memory freshness. Restored status remains stale until new device heartbeats; central should expose that uncertainty.
- Exact shutdown time is generally unknowable after an abrupt power loss. Recovery records a last-known-active bound and observation time only.
