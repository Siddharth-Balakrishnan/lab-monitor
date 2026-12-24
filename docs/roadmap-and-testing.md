# Development roadmap and validation strategy

The phases below are sequential delivery gates. Phases 0 through 6 portable implementation and Phase 7B.1–7B.6A.1 development are integrated into `main`. Native validation and deployment remain separate gates. The operator reports CAI central deployed from `7c1af1d`; this integration does not change the live deployment. Further CAI upgrades, laboratory installation, production keys and native service tests require separate approval. Every gate reports changed files, executed tests and results, limitations, approval decisions, and recommended next steps.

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

## Phase 6 — macOS preparation (portable implementation accepted; release gates open)

The existing implementation/build preparation targets Intel x86_64 only. Revised scope adds native Apple Silicon arm64 as the primary hardware target while retaining x86_64. No new macOS implementation is approved yet. Each future architecture requires its own self-contained offline runtime/dependency bundle, signed artifact, bootstrap selection, matching native build/CI, LaunchDaemon validation, and power-event evidence. Neither architecture is production-ready.

Shutdown feasibility remains unresolved: investigate a reliable system-context signal or authoritative retrospective evidence before claiming confirmed shutdown. Native Apple Silicon is primary; actual Intel compatibility testing is scheduled when Intel hardware is available. Linux tests do not satisfy either native gate.

## Phase 7A.1 — native Linux validation (pilot partly passed; lifecycle pending)

One Ubuntu x86_64 0.6.1 pilot has user-reported native evidence for install/service startup, service restart without event changes, node outage/recovery, real reboot, and offline normal shutdown/power-on followed by successful asynchronous event recovery. The user-reported and read-only node/central verification is recorded in `linux-pilot-validation.md`; 0.6.2 is a local development-signed artifact prepared for the upgrade path. Still pending: authorized upgrade and uninstall/reinstall data-preservation tests, direct agent-to-node-to-central comparison from the restricted local agent store, cancelled `PrepareForShutdown(true)` behavior, unexpected power-loss recovery, production TLS, and validation on other declared Linux releases. These outstanding checks must not be represented as passed from portable tests. Do not use this evidence to infer Windows/macOS support or broader lab rollout.

## Phase 7A.2 — shared LAN pilot infrastructure and Windows installer preparation (approved)

Prepare direct college-LAN routes, internal DNS, stable server addressing, trusted-CA HTTPS, and actual VLAN/client-isolation reachability checks. Keep runtime traffic independent of public DNS, Internet, VPNs, and tunnels. Continue Windows x86-64 PyInstaller/Inno Setup implementation and native build preparation for the confirmed Windows 11 x86-64 test computer. Validate SCM behavior, automatic startup before login, shutdown/preshutdown handling, Fast Startup enabled and disabled, sleep/hibernate, abrupt VM power loss, offline recovery, ACLs, upgrade, and uninstall. Do not claim support until native results pass. The public installer and admin domains are not heartbeat endpoints. This phase does not authorize LAN listener activation, firewall/trust-store mutation, or remote installation; request approval before those actions.

## Phase 7A.3A — Apple Silicon implementation and packaging

After separate approval, add native arm64 runtime and dependency bundling, LaunchDaemon and terminal installer integration, self-contained offline package, signed release manifest selection, bootstrap detection, and architecture-specific native CI/build validation. No target Mac may need Rosetta, Docker, Python, Homebrew, Git, or development tools. First investigate genuine shutdown evidence. Do not fabricate events or silently change the schema.

## Phase 7A.3B — native Apple Silicon hardware validation

On the available M1 macOS 26.5.1 host, with separate approval for privileged install and power operations, validate service-before-login, identity, permissions, diagnostics, TLS/heartbeat, offline persistence/recovery, service restart, sleep/wake, logout, shutdown/restart, upgrade, uninstall, and the shutdown evidence mechanism. The reported OS is a test environment, not a supported-version claim. Resolve shutdown feasibility before release approval.

## Phase 7A.3C — Intel compatibility validation

When genuine Intel hardware is available, repeat architecture-specific build, install, runtime, dependency, LaunchDaemon, network, persistence, upgrade/removal, and power tests. Do not infer Intel compatibility from arm64 or portable tests. Keep x86_64 unadvertised until its own release gate passes.

## Phase 7A.4 — Docker persistence and reliability validation

Verify node and central persistent volumes through container recreation, restart, upgrades, and interrupted writes without destructive volume cleanup. Run prolonged network outage, restart, acknowledgment-loss, deduplication, and recovery checks. Confirm no historical loss or duplicate records.

## Phase 7B.1 — centralized laboratory management (integrated; implemented)

Add single-administrator dashboard workflows for laboratory create/edit/retirement, unique node registration and credential rotation, and expected device counts. Persist mutable configuration by atomic JSON replacement and update the live central process without routine restarts. Retirement must revoke node submissions while preserving laboratory/device metadata and all JSONL history. Expected counts are informational and must never create placeholder devices. No production demo data.

Gate: authentication and CSRF on every mutation; safe lowercase lab IDs; no duplicate node/lab identity; secrets hashed at rest and shown once; state survives restart; retirement prevents node authentication but does not change history bytes; dashboard catalog polling surfaces changes. Portable tests pass; production TLS and deployment validation remain open.

## Phase 7B.2 — single-administrator password and session hardening (integrated; implemented)

Retain one administrator. Add an established secure password hash, password change and recovery CLI, revocation of browser sessions after credential changes, CSRF coverage, login throttling, and safe migration from the current admin bearer-token credential. No RBAC or multiple administrator accounts.

Implemented: Argon2id password storage, hidden CLI initialization/recovery prompts, atomic migration from `admin_hash` at successful login, dashboard password change with session revocation, login throttling, nonce/CSRF protection, and Settings for the dashboard, ingest, and distribution origins. Ingest domain changes stage per-node authenticated migration with TLS-verified prepare, explicit activation, durable node rollback state, offline retry, and typed rollback. Dashboard UI is user-approved; real HTTPS proxy/TLS/domain changes remain gates. See `docs/phase-7b2-admin-auth-settings.md`.

## Phase 7B.2.1 — dashboard UI refinement (integrated; user-approved)

Settings remain a separate route with matching two-card desktop and stacked mobile layouts, theme-aware fields and inline accessible eye controls. Computer details use three ON/OFF/unknown duration cards, a known-time-only share bar, and a connected event timeline with matched intervals and explicit unknown gaps. Duration pairing is sorted by event time and power session, bounded to onboarding, and deduplicated. Cache-busted packaged assets and corresponding UI/calculation tests are included. The user approved the current UI. The integration audit could not establish a browser automation host, so additional browser screenshots are not claimed.

## Phase 7B.3 — authenticated heartbeat-node enrollment (implemented; native/deployment gates pending)

Use expiring single-use lab-scoped provisioning codes. The dashboard can register a lab without a placeholder node UUID/token, configure the approved hostname, issue/revoke a 10-minute code, show certificate state/expiration, and explicitly authorize a replacement. A node creates its UUID, P-256 key, CSR and request ID locally; exact retries are idempotent. Central checks CSR signature/key/CN/one exact DNS SAN and signs a seven-day server certificate using the established `cryptography` X.509 library. Node service has Uvicorn TLS cert/key support and a Linux CLI enrollment/renewal workflow. CA initialization is an explicit CLI step, not run on the personal pilot or in tests outside temporary directories. Central stores a hashed code/token, public cert metadata and signed CRL; no CA key is sent to nodes. Automatic renewal, signed CRL delivery and enrolled-agent CRL validation are implemented, with stale/invalid data failing network requests closed. Legacy agents remain CA-only for compatibility. Secure production CA custody, native supervisor/host/TLS/mDNS checks, and actual service reload behavior remain gates. See [heartbeat-node enrollment](heartbeat-node-enrollment.md).

## Phase 7B.4 — authenticated agent enrollment (integrated; implemented)

The dashboard issues hashed, expiring, lab-scoped device codes with configurable maximum uses and a one-time no-store display. The agent persists a stable UUID/request ID before contacting only its assigned heartbeat node. Central and node coordinate an authenticated prepare → local credential persistence/authentication → central commit flow; pending commits survive node restart. Exact retries preserve identity and token, mismatched payload retries fail, and prepared use reservations serialize concurrent requests. The node stages credential rotation so the old token remains valid until the new token is used. Retirement revokes central authentication and queues node revocation while preserving history/onboarding metadata. Existing-device re-enrollment codes must target one UUID and have a one-use cap. Raw codes are not permanent credentials. Linux development installer integration is complete; Windows/macOS universal modes and production trust distribution remain release gates.

Validation at the Phase 7B.4 checkpoint was 186 tests; the integrated suite is 192 passed with 26 existing third-party deprecation warnings. See `docs/heartbeat-node-enrollment.md` for request flow, CLI, failure states, CRL freshness, node replacement history warnings, and production CA custody plan. Development CA fixtures are isolated; no CA was initialized in the genuine pilot. The local central image was rebuilt/recreated only against its existing volume after an outside-repository backup and byte-identical JSONL verification. Native renewal supervisor behavior, secure bulk recovery from a lost node, retired-device reactivation and lab transfer, persistent rate limiting, production TLS/CA custody, and browser automation remain gates.

## Phase 7B.5 — universal installer and automated deployment preparation (development-complete; native/release gates pending)

Linux x86_64 development implementation is complete: signed Python-free POSIX bootstrap (OpenSSL 3 is the pre-runtime verifier), bundled Python 3.12 and offline wheels, trusted central discovery for agent enrollment, and separate systemd agent/node service installers. The private 0.6.8 development bundle and signatures were verified; it is not published. Windows and macOS artifacts remain unavailable and are not advertised. Native Linux installer lifecycle, certificate supervisor/CRL recovery, LAN behavior, and visual browser review remain outstanding. Integrated portable suite: 192 passed. No public release or CAI changes occurred.

## Phase 7B.6A — manual deployment preparation and isolated installer validation (prepared; central subsequently deployed by operator)

Central-only Compose and strict Nginx origin templates, production key/CA custody instructions, operator runbooks for laptop/CAI/Cloudflare/dashboard/virtusa-12/virtusa-13/remaining PCs, and isolated installer validation are prepared. The complete suite is 195 passed, with 26 existing third-party warnings. No native VM is presently configured on the development laptop, so portable/container checks do not close the native Ubuntu 24.04 install/service gate. See `docs/phase-7b6a-operator-runbook.md` and `docs/phase-7b6a-validation-matrix.md`. The operator alone performs all real installation and configuration after approval.

## Phase 7B.6A.1 — local heartbeat dashboard and extended outage resilience

Development scope: read-only node-local browser dashboard on loopback and optional node HTTPS path, separate node-local authentication, shared power-duration calculation, offline backlog and certificate/CRL failure visibility, signed development package, and operator-only live central upgrade instructions. Seven-day leaf lifetime and 24-hour signed CRL freshness remain fail-closed. Native service restart, long outage and LAN TLS validation remain gates. The operator reports central already deployed on CAI at 7B.6A checkpoint; this branch must not modify it.

## Phase 7B.6B — further approved CAI and laboratory deployment (not started here)

Prepare an operator runbook for dedicated persistent volumes, least-exposure loopback Nginx/Compose bindings, and Cloudflare routes: ingest host for node forwarding and authenticated provisioning only; admin host for dashboard/admin APIs; distribution host for verified release material only. Include exact commands, dashboard fields, secret handling, health/backup checks, atomic rollout and rollback. Never serve secrets or repository internals. This work does not authorize changes to CAI, Cloudflare, DNS, firewall, host services, or existing pilot volumes.

## Phase 7C — CAI server deployment

Prepare and review Nginx/TLS configuration for `lab.cai-server.site` and `admin-lab.cai-server.site`, static immutable release hosting, protected dashboard proxy, persistent central storage, health checks, backups, and atomic release promotion. Deployment, DNS, firewall, and public exposure each require explicit approval.

## Phase 7D — pilot installation and rollout

After the native and release gates pass, install on an approved disposable or pilot lab cohort. Verify enrollment, dashboards, historical export, offline resilience, upgrades, backup/restore, and removal while retaining logs. Expand in stages only after reviewing pilot evidence and obtaining approval.

## Pre-rollout dashboard and RIT Virtusa pilot preparation

Before laboratory rollout, the central computer details view shows centrally calculated ON, OFF, and unknown durations since persisted onboarding, event-to-event duration badges, and an ON/OFF proportion of classified time. These values are derived from the complete stored power-event history, clamped to onboarding, and leave missing/ambiguous intervals unknown. They are not physical power measurements or daily uptime. The planned `RIT Virtusa COE Lab` identifier is `rit-virtusa`, with 11 Ubuntu PCs on CAI server infrastructure. See `docs/rit-virtusa-deployment.md`; no lab registration or agent installation is performed by that document.

## Test layers and evidence

1. **Pure unit tests:** deterministic clocks, fake boot IDs, fault-injected filesystem and network interfaces; fast and platform-neutral.
2. **Service/API integration:** temp directories, ASGI clients, real JSONL files, process restarts, interruption at every durability boundary.
3. **Native platform tests:** real service manager and shutdown notifications on disposable target OS VMs or hardware. Record OS version, test steps, and observed files/events.
4. **End-to-end simulations:** multiple agents and labs, node and central outages, lost acknowledgments, late events, and exports.
5. **Manual dashboard review:** desktop/mobile layouts, timezone display, accessibility, live refresh, and no forbidden metrics.

Do not equate mocked shutdown callbacks with native shutdown validation. Preserve test data as fixtures only; never use actual administrator credentials in tests. A phase gate is incomplete when required tests are blocked—report the block explicitly.

## Design risks to resolve early

- macOS user-space shutdown feasibility remains unresolved for both Apple Silicon arm64 and Intel x86_64; Phase 7A.3A/3B/3C are separate release gates. The current Intel adapter does not infer shutdown from SIGTERM or classify an old session as unexpected without evidence. Apple Silicon does not remove this limitation.
- Windows Fast Startup/hibernate may complicate a stable power-session identifier. Validate against the actual OS behavior before shipping.
- `logind` can be absent or configured with a shorter delay window. Linux must degrade visibly and preserve history without false confirmations.
- JSONL scanning and ID-index rebuild cost grows with history. Start with bounded batches and monthly files; measure before introducing derived indexes. Never replace source files with an index as historical authority.
- A node restart loses in-memory freshness. Restored status remains stale until new device heartbeats; central should expose that uncertainty.
- Exact shutdown time is generally unknowable after an abrupt power loss. Recovery records a last-known-active bound and observation time only.
