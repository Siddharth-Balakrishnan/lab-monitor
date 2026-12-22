# Project context

Status: Phase 7A.2 shared LAN/Windows preparation is underway on `feature/phase-7a2-windows-native-pilot`, branched from `2593d68`. The separate Phase 7A.1 Ubuntu pilot remains in place. The user identifies the working pilot agent as 0.6.2; the service is active/enabled. No CAI deployment has occurred.

## Phase 6 checkpoint

- Synced main to Phase 5B PR #1 merge; the 65-test baseline passed. PR #1 Python and Linux-package checks passed; CodeRabbit remained pending, with no failed or cancelled checks observed.
- Added a macOS boot-session adapter, LaunchDaemon runtime, service diagnostics, native installer/uninstaller and plist, shared installer platform paths, Intel-only offline build preparation, and Intel-only macOS bootstrap selection. This is historical Phase 6 portable preparation, not Apple Silicon support. Stable release metadata still advertises no macOS artifact.
- Apple documents that `kIOMessageSystemWillPowerOff` is not delivered to user-space clients. No reliable LaunchDaemon shutdown indication or retrospective authoritative record was established. The adapter therefore never treats SIGTERM as shutdown and does not classify an unfinished previous session as unexpected without evidence. This is a release gate.
- Final Linux suite result: **70 passed**, 26 third-party deprecation warnings. Both final GitHub Actions runs passed: `tests` at `50647362031` and `macOS Intel portable tests` at `50647362051`. The Intel runner read the native boot-session UUID and boot time, linted the LaunchDaemon plist, confirmed x86_64, and passed its portable tests (4 passed, 1 intentionally skipped). This CI did not install the LaunchDaemon or exercise real shutdown, restart, sleep, or power-loss behavior. Shell syntax, Python compilation, and wheel/sdist build passed. Installer xterm screenshots at 80/100/120 columns on dark/light backgrounds were regenerated from the original RIT image, with explicit simulated-demonstration labels. No service was installed or power event performed on the development host.
- Carry forward Linux native systemd/upgrades and shutdown cancellation, Windows native EXE/Inno/SCM/Fast Startup, Docker volume lifecycle, production signing key, and CAI deployment gates.

## Phase 7A.1 pilot preparation checkpoint

- The baseline at `320c38e` was clean and both local/remote feature branch refs matched. Created `feature/phase-7a1-linux-pilot-prep` directly from that checkpoint without merging to main or merging another branch. Baseline suite before Phase 7A.1 changes: 70 passed, 26 existing dependency deprecation warnings. Current suite after dashboard catalog and real-ingestion tests: 73 passed, same 26 warnings. `docker compose -f infrastructure/compose.pilot.yaml config --quiet` passed; no image was built or started.
- Dashboard reads only central file-backed store state; fresh store reports 0 labs/devices/events and no runtime demo seed path was found. Test fixtures are under pytest temporary directories. Catalog changes for devices are now returned during dashboard polling and trigger reload of the current URL. New central lab registration remains restart-required through the existing CLI.
- Preparing four isolated containers: central, LAB-LINUX, LAB-MAC, LAB-TEST, each with separate persistent volumes; node containers use distinct UIDs. Host ports bind only to loopback for reviewed Nginx proxying. This config is not deployed.
- Exact credential-separated provisioning and the Ubuntu pilot sequence are in `docs/linux-pilot-preparation.md`. At this preparation checkpoint no genuine agent had connected; the later successful native connection and dashboard verification are recorded below.
- Native install, service verification, network isolation/recovery, reboot, shutdown, upgrade, and uninstall require approval for the specific pilot host and operations. No privileged action, network policy change, public exposure, or live server mutation was performed.

## Phase 7A.1 local pilot setup checkpoint

- Verified clean starting checkpoint `ccb5f8b` on `feature/phase-7a1-linux-pilot-prep`; the requested baseline was **73 passed**, with 26 existing dependency deprecation warnings.
- Built the Linux x64 0.6.0 development bundle outside the repository under `$XDG_DATA_HOME/lab-monitor/pilot-releases/0.6.0/` (3,671,063 bytes; SHA-256 `33018c748237fcce67db4ef4f95af4af2a9978ebc283c41cdcc62913305a8967`). Verified the Ed25519 release signature and archive checksums with the dedicated development public key; offline installation of all bundled wheels passed without package-index access. The development private key is outside the repository and is not a production key.
- Built and started `lab-monitor-pilot-central-1`, `lab-monitor-pilot-node-linux-1`, `lab-monitor-pilot-node-mac-1`, and `lab-monitor-pilot-node-test-1`. All four report healthy. Host ports are bound only to loopback: central 8100, nodes 8201/8202/8203. Independent named volumes are `lab-monitor-pilot_central-data`, `lab-monitor-pilot_lab-linux-data`, `lab-monitor-pilot_lab-mac-data`, and `lab-monitor-pilot_lab-test-data`. Existing unrelated containers were not modified.
- Provisioned three distinct node identities and node-to-central credentials. Central authenticated summary shows **3 laboratories, 3 connected nodes, 0 computers, 0 power events**. These are genuine running service/node records; no simulated computer or event records were created. The local dashboard URL is `http://127.0.0.1:8100/login`; retrieve the administrator token locally with the command in `docs/linux-pilot-preparation.md` rather than copying it into chat or documentation.
- A real screenshot of the authenticated local dashboard is stored outside Git at `$XDG_DATA_HOME/lab-monitor/pilot-dashboard-local.png`. It shows three online laboratory nodes and zero registered computers/events. The dashboard is polling automatically; the already verified dashboard catalog revision refreshes newly registered devices after a node snapshot. New laboratory provisioning remains a central CLI/restart operation.
- Removed `internal: true` from the pilot bridge network because it prevented Docker from publishing the configured host ports. Every published binding remains explicitly restricted to `127.0.0.1`.
- At this checkpoint no genuine agent heartbeat had been verified. The 0.6.0 installation stopped because of a private-home Python runtime; that issue was addressed in 0.6.1 and the subsequent approved installation outcome is recorded below. No power state was changed during initial pilot setup.

## Phase 7A.1 runtime recovery and installer fix

- The first local install exposed that the venv interpreter symlink resolved into the administrator's uv Python tree under a private home directory. The service account could not traverse it. Existing `/var/lib/lab-monitor` data and the enrolled credential were preserved; no permission was loosened. The paused installer was canceled before any further system operation.
- Linux installers now prefer the verified bundle's Python 3.12 runtime and copy it to root-managed `/opt/lab-monitor/runtime/`. They fall back only to `/usr/bin/python3.12`, recreate the app venv using that trusted location, and verify runtime imports and CLI execution as `lab-monitor` before writing config or registering the service. The installer checks the resulting UUID against an explicitly enrolled UUID and refuses service registration on mismatch.
- Interactive and unattended paths now forward `LAB_MONITOR_DEVICE_ID` through the privileged boundary to system `config init`. Release bundles choose their bundled Python for the temporary installer UI, so target systems need no separately installed Python when the runtime is included.
- Linux release 0.6.1 was built outside Git and verified with the Phase 7A.1 development Ed25519 key. It contains the relocatable Python 3.12.16 x86_64 runtime and regular-file-only archive entries (the safe extractor rejects symlinks). Relocation execution, SSL/venv imports, offline wheel installation, agent imports, and `lab-monitor --version` passed. Its 73,554,147-byte archive SHA-256 is `3a05063632b04b591998db86edf4b0c3791fdf321c06e0223c117ddc82a44cf2`.
- Tests: **77 passed**, 26 existing third-party deprecation warnings. Tests include private-home traversal denial, root-managed runtime accessibility model, UUID forwarding, and installer script checks. A host-specific test fixture was isolated from `/var/lib/lab-monitor` after the partial native install made it inaccessible to the development user; no assertions were weakened.
- The native runtime recovery and service install were subsequently completed with user approval, and genuine heartbeat/event synchronization is confirmed in the following section. Linux distro/runtime coverage beyond this Ubuntu host, logind shutdown/cancellation, Windows and macOS native gates, Docker volume lifecycle, production signing, and CAI deployment remain open.

## Phase 7A.1 native pilot and dashboard time format

- User confirmed successful 0.6.1 native Ubuntu installation: systemd agent is active and enabled, a genuine heartbeat is acknowledged, and the real startup event has synchronized. The central file repository and dashboard show one real Linux computer and its startup event. The existing enrolled device identity and `/var/lib/lab-monitor` history were preserved; no synthetic event was added.
- Rebuilt/recreated only the local `lab-monitor-pilot-central-1` container with its existing `central-data` volume. The other three node containers remained up and unchanged. After their normal status-forwarding cycle, central again reported all three nodes online and the genuine Linux device online with one power event.
- Dashboard dates and times now display `DD/MM/YYYY HH:mm:ss` in `Asia/Kolkata` by default. A shared server formatter covers Jinja pages; the client helper formats successful refresh and live node/device heartbeat fields identically. Date filters display `DD/MM/YYYY` while converting to the same inclusive-start/exclusive-next-day UTC query bounds. APIs, event JSONL, synchronization, and raw CSV/JSONL event values remain UTC and unchanged.
- Regression coverage includes morning, afternoon, noon, midnight, UTC-to-IST conversion, IST date rollover, filter bounds, UTC raw export, and polling timestamp hooks. Full test result: **84 passed**, 26 existing third-party deprecation warnings. Headless Chrome verified the authenticated live overview and computer details against the real device, including 24-hour refresh, heartbeat and startup display; screenshots remain outside Git under the local pilot data directory.
- No reboot, shutdown, network interruption, service restart, agent reinstall, or non-central container operation was performed. Native shutdown, upgrade/uninstall, other Linux distributions, Windows/macOS, Docker volume recovery, production signing, and CAI deployment remain separate gates.

## Phase 7A.1 native Linux lifecycle preparation

- On 22/12/2026, the user reported that the real Ubuntu 0.6.1 pilot passed service restart without event-file hash change or false power events; Linux node outage with local retention and automatic recovery; genuine system reboot; and offline normal shutdown/power-on while the assigned node remained stopped. The agent resumed automatically, retained its existing identity/history, and queued two events for later upload. After node recovery, pending count reached zero and records reached node and central without visible duplicates. A transient forwarding warning immediately after recovery cleared asynchronously after forwarding succeeded; this is documented as expected retry behavior, not an identified defect.
- The user-reported native sequence contained five genuine startup/shutdown notifications, including offline shutdown and startup. Exact event IDs, device identity, power-session IDs, and timestamps are deliberately omitted from this public repository. The shutdown values are OS shutdown notification times; physical power-off times were not measured.
- Read-only verification of the running Linux node and central JSONL files found five records in each, with five unique IDs per tier. Event ID sets, original UTC timestamps, and power-session IDs matched across node and central; each appeared once, and the node had zero central-forwarding backlog. A fresh central process and all three node containers are healthy; `lab-monitor.service` is active and enabled. The agent-owned `/var/lib/lab-monitor` directory is mode 0700 and cannot be read by the development account without sudo. Therefore the agent-tier bytes, its zero-pending state, and the cross-tier event-ID comparison were not independently re-read in this session; the five-event/zero-pending facts above are user-provided native evidence.
- Version 0.6.2 was built as a genuinely newer, immutable **development-only** Linux x86_64 bundle outside Git and verified with the existing development Ed25519 public key. Archive size is 73,556,566 bytes; SHA-256 is `e6935ee8f9f98b7f5d40407576076670770102c575ff3f4758edd285913cb8ed`. Offline extraction, installation from bundled wheels, and `lab-monitor --version` succeeded. The production signing key was not used and no deployed/public stable manifest or CAI host was changed. The release builder wrote a local-only stable pointer inside the development release directory, which remains outside Git and unpublished.
- Added installer lifecycle regression tests for stable UUID, lab, node URL, display name, credential path, persistent file byte preservation in dry-run upgrade/uninstall paths, and refusal to change lab or node during upgrade. Existing agent same-boot restart tests continue to cover no duplicate startup. Full suite: **93 passed**, 26 existing third-party deprecation warnings.
- Exact backup, 0.6.2 upgrade, rollback, and data-preserving uninstall/reinstall commands are in `docs/linux-pilot-validation.md`. None of those privileged lifecycle operations has been run. The current service and pilot data remain intact.
- Native Ubuntu normal shutdown and restart observations are user-reported. Unexpected power loss, logind shutdown cancellation, service-account direct storage comparison, other Linux distributions, production TLS, Windows/macOS native validation, production signing, and CAI deployment remain open.

## Goal

Record real power-session startup, confirmed shutdown, and inferred unexpected shutdown locally; forward durable event batches through a laboratory node to a central file repository; show current availability and historical events in a web dashboard.

## Hard constraints

No database, activity surveillance, or uptime/utilization calculations. Git is authorized for version control; credentials, machine config, historical events, and development data stay out of commits. The agent operates offline and retains all original history. No external deployment without approval.

## Architecture decisions

- Three processes: shared Python agent with platform adapters; one FastAPI node per lab; one FastAPI central server with Jinja2 dashboard.
- One-writer storage ownership per process/data directory; append-only JSONL with durable acknowledgments, atomic JSON state, and stable UUID identifiers.
- Agent-to-node and node-to-central use authenticated HTTPS in production and idempotent batch event ingestion. Heartbeats are ephemeral state, separate from event history.
- Current status is derived from fresh node and device heartbeats plus the latest power session, never solely from history insertion order.
- macOS native shutdown delivery remains a Phase 6 validation gate; see `docs/platform-power-events.md`.

## Network architecture clarification

- The college LAN is the primary path for agents to their lab heartbeat nodes and for nodes to central. Routine monitoring, enrollment, heartbeat, and synchronization must work without Internet access. No Tailscale, VPN, public tunnel, or public DNS dependency is part of Lab Monitor.
- Public `lab.cai-server.site` is reserved for installer/release distribution; `admin-lab.cai-server.site` is for administrator dashboard access. They are not heartbeat endpoints. Internal node FQDNs and a trusted college CA are required for deployment; operators must allocate a stable server address (prefer a DHCP reservation) and validate DNS, TCP/443, TLS, VLAN routing, and client-isolation behavior from every actual client network.
- The current personal pilot remains unchanged and loopback-only: central 8100, node ports 8201–8203, and the already-installed Ubuntu agent configuration. Prepared LAN Nginx templates are not installed. Windows and Mac node paths are templates only, not live or tested endpoints. No host interface, firewall, service, or container was changed for this clarification.

## Hardware compatibility correction

- The user corrected the Mac laboratory target: the available machine is Apple M1, arm64, macOS 26.5.1 build 25F80, hostname `admin-pc`; Ubuntu-to-Mac college-LAN reachability and SSH were confirmed. This is the primary future native macOS validation target, not evidence that the agent runs on macOS. Internal IP addresses are omitted from this public repository.
- The Windows test computer is user-confirmed as Windows 11 Home Single Language build 26300, AMD Ryzen 7 6800H, x86-64, hostname `SAN`. It remains unvalidated.
- Revised macOS compatibility targets are separate native arm64 and x86_64 releases, with no Rosetta or target-host development dependencies. Each offline artifact must package a compatible native Python runtime, dependencies, verifier, LaunchDaemon installer, diagnostics, and RIT-branded terminal UI. The existing adapter, builder, and bootstrap are Intel-oriented and do not yet meet these requirements.
- Future roadmap is split into Phase 7A.3A (Apple Silicon implementation/packaging), 7A.3B (native Apple Silicon validation), and 7A.3C (Intel validation when real Intel hardware becomes available). Supported macOS versions are undetermined; 26.5.1 is not a support claim. Native shutdown feasibility remains unresolved on both architectures. Neither is production-ready. No implementation or remote/privileged Mac installation was started in this documentation correction.

## Phase 7A.2 shared LAN and Windows preparation

- Created dedicated branch `feature/phase-7a2-windows-native-pilot` from `2593d68`; no other branch was merged. Full suite baseline: **93 passed**, 26 existing third-party deprecation warnings.
- Read-only checks showed `lab-monitor.service` active and enabled, CLI `lab-monitor 0.6.2`, and all four Lab Monitor pilot containers healthy. Central/dashboard port 8100 and node ports 8201–8203 remain bound to loopback. No container, volume, Ubuntu agent, DNS, Nginx, firewall, trust store, remote machine, or CAI service was modified.
- The user reports five matching genuine events in agent/node/central and zero pending events. The repository's redacted cross-tier checker was attempted but could not run because noninteractive sudo authentication was unavailable; independent cross-tier equality is not claimed by this session.
- Added optional `tls_ca_file` config and `--ca-bundle` CLI support. HTTPX uses that explicit PEM CA bundle for HTTPS; TLS diagnostics use the same root and fail when the configured bundle is absent. No verification bypass is present. This change is source-only and was not installed on the Ubuntu pilot.
- Prepared source-restricted LAN Nginx templates with placeholder addresses/names and `deny all`, plus `scripts/create_dev_lan_ca.sh`. A development CA and server certificate were generated under the user's private config directory outside Git; the directory is 0700, private keys 0600, and OpenSSL chain verification passed. No private key, certificate, IP, or machine credential is tracked. The placeholders still need an approved stable LAN address/internal DNS and observed client-source addresses before activation.
- Updated the Inno Setup configuration wizard to accept an optional PEM CA bundle and pass the installed path to the agent config. Existing ProgramData configuration/history remains preserved on upgrades/removal by design. Fixed and ran the manual Windows x64 workflow. Actions run `51019552116` succeeded on its native Windows runner and uploaded `LabMonitorSetup-0.6.2-x64-dev`; the installer is 26,139,403 bytes with SHA-256 `c7ef06d9f1c1d60af7f499cda95a0593ff378460b862f516cb51cdb2021850d7`. The downloaded file matched the included checksum. Local verified copy is outside Git under `~/.local/share/lab-monitor/windows-dev/51019552116/payload/`. No production signing or public release occurred.
- Added a Windows 11 native validation procedure. The Windows runner built the package but cannot establish real target-PC install, SCM runtime, TLS, service startup before login, power events, upgrade, or uninstall. The physical Windows 11 computer still requires separately approved installation/testing.
- Added validated argument handling and tests for restricted vhost rendering, optional CA-bundle config persistence, actual HTTPX `verify` wiring, missing-CA diagnostics, and refusal to generate a CA inside the repository. Regression suite: **100 passed**, 26 existing deprecation warnings. Shell syntax, Python compilation, Compose configuration, and `git diff --check` pass. The manual Windows Actions build/artifact integrity still needs execution. LAN listener activation is deliberately held at the approval gate.

## Environment observed

Workspace was empty before Phase 0. Development host: Ubuntu 26.04.1 LTS x86_64, Python 3.14.4, Docker Compose v5.8.1, uv 0.13.7. `uv sync --extra linux --extra test` installed an isolated Python 3.12.16 environment and pytest. Windows and macOS build/validation environments were not available.

## Phase 0 validation

Parsed `pyproject.toml` with Python `tomllib`; confirmed all README design-document targets exist, directory skeleton exists, and no `.git` directory was created. Documentation-only scope means no agent, HTTP, service, or installer behavior has been tested.

## Reading order

`docs/technical-spec.md`, `docs/api-contracts.md`, `docs/platform-power-events.md`, `docs/roadmap-and-testing.md`, `docs/linux-manual-testing.md`, `docs/node-operations.md`, `docs/central-operations.md`.

## Phase 1 implementation

- Shared event schema and UTC helpers in `shared/events.py`; typed config and stable UUID in `agent/core/config.py`.
- Linux boot ID/boot-time adapter, logind delay-inhibitor watcher, startup/recovery/confirmed-shutdown state machine, periodic local checkpoints, structured rotating log.
- Durable JSONL append, incomplete-tail archive and repair, atomic JSON files, single-instance flock, persistent sync acknowledgment state and mockable transport interface.
- Linux systemd unit, install/uninstall scripts, administrative CLI, and isolated tests. No node, central server, real network transport, or dashboard code.
- Linux service has not been installed or power-tested on this development host. A real disposable VM test is required to verify logind notification behavior and installation.

## Phase 1 validation

`uv run --extra linux --extra test pytest -q`: 18 passed on isolated Python 3.12.16. `bash -n` passed for both Linux scripts; Python compile check passed; `uv build` produced source and wheel artifacts; CLI `--version` printed 0.1.0. Native reboot/poweroff, systemd service operation, and package installation were not run. No production network sync or shutdown upload exists in Phase 1. See `docs/linux-manual-testing.md` for the separate validation procedure.

## Phase 2 implementation

- Agent uses authenticated `httpx` requests for 30-second heartbeats and 60-second pending-event sync, bounded batches, local acknowledgment state, exponential backoff with jitter, and a single-flight network worker. Confirmed-shutdown callback persists first, then retries within its configured budget.
- One-lab FastAPI node supports per-device provisioning, bearer authentication, durable JSONL event ingestion, deduplication after restart, in-memory heartbeat freshness, status reads, and administrative read APIs. Registered device metadata and last heartbeat receipt are atomically stored. A node restart does not restore live heartbeat freshness.
- `ForwardingState` and `CentralForwarder` protocol prepare for Phase 3 without transmitting to a central server. Dockerfile and Compose configuration are prepared with persistent volume and health check.
- No central server, dashboard, database, message broker, Git repository, or external deployment was created.

## Phase 2 validation and limits

Baseline Phase 1 suite: 18 passed. Combined suite: 31 passed on isolated Python 3.12.16, including a real localhost Uvicorn integration test with two simulated agents, offline/recovery, duplicate/lost acknowledgment, restart, concurrency, status expiry, malformed inputs, and shutdown deadline cases. `docker compose config`, Docker image build, image CLI smoke test, Python compilation, and Linux shell syntax checks passed. The test client emitted third-party deprecation warnings; tests passed. Containerized node service operation was not exercised. Native Linux logind shutdown/reboot and systemd installation remain unvalidated. Cancellation of an OS shutdown request after `PrepareForShutdown(true)` may leave a recorded notification; this needs native validation and a policy decision if reproducible. Package version is 0.2.0.

## Phase 3 implementation

- Central FastAPI service and CLI provision multiple laboratories, separate node tokens, and an administrator token. Central stores events by lab/device/month in durable JSONL, deduplicates across restarts, and exposes lab/device summaries, filtered history, CSV and JSONL exports.
- Each lab node has a stable node UUID and optional central URL/credential file. A separate background worker sends bounded event batches and paginated live snapshots, persists central acknowledgments, and retries with exponential backoff. Agent-to-node ingestion remains independent of central availability.
- Central liveness uses server receipt plus monotonic elapsed time. Current device status becomes `UNKNOWN` when its node expires, after central restart before a new snapshot, or when a new snapshot omits the device. Last-known status remains in metadata. Historical event batches cannot make devices online.
- Version 1 event schema remains unchanged. `docs/platform-power-events.md` describes a proposed separate append-only correction record if native tests confirm shutdown cancellation can leave an incorrect shutdown event.
- `infrastructure/compose.yaml` now includes separate central and node persistent volumes; `compose.multi-lab.yaml` prepares a second lab node. No dashboard frontend, database, Git repository, or external deployment was added.

## Phase 3 validation and outstanding work

Baseline 31 tests passed. Expanded suite: 41 passed on isolated Python 3.12.16, including real localhost central + two lab nodes + four agents, a central outage and recovery, duplicate/lost acknowledgment, central/node restart, multi-lab isolation, status expiry, out-of-order history, filtering/exports, concurrent uploads, 51-device paginated snapshot, and incomplete JSONL recovery. Third-party TestClient deprecation warnings remain. Package build, central CLI version, node CLI help, Python compilation, Linux shell syntax, combined Compose configuration, both Docker image builds, and image CLI smoke checks passed. Native Linux logind shutdown behavior, actual systemd installation/upgrade, canceled-shutdown semantics, Docker persistent-volume lifecycle, and future Windows/macOS validation remain open. No CAI server deployment occurred.

## Phase 4 implementation and validation

- The existing central FastAPI process now serves Jinja2 dashboard pages, local CSS/JavaScript, cookie-protected browser refresh and export routes. The bearer-authenticated central API remains unchanged.
- In-memory opaque browser sessions use the existing admin credential verifier, HttpOnly/SameSite cookies, expiry, logout, CSRF fields, and per-address login throttling. Production HTTPS must enable `dashboard_secure_cookies`.
- Overview, laboratories, scoped computer details, searchable/paginated inventory, and filtered/paginated history are implemented. Unexpected shutdown discovery and last-known-active times are distinguished from the unknown exact shutdown time. Presentation defaults to Asia/Kolkata while records remain UTC.
- The 41-test baseline passed after the two Phase 3 fixture corrections: a fixed historical shutdown clock and device selection by UUID. Neither changed the event-order or status assertions. Phase 4 adds six dashboard tests. The full 47-test suite passed; Chrome headless checks passed at desktop and 390 px mobile widths. Screenshots are `docs/dashboard-desktop.png` and `docs/dashboard-mobile.png`. Wheel packaging and central Docker image build passed. Browser engines beyond Chrome and physical devices remain untested.
- Native Linux logind shutdown behavior, actual systemd install/upgrade, canceled-shutdown semantics, Docker persistent-volume lifecycle, and Windows/macOS validation remain outstanding. No deployment was made.

## Phase 5 implementation and validation

- Shared event/session and HTTP transport code now select the Windows OS label through the platform adapter. A Windows power-state file tracks kernel boot epoch and a separate user-visible session UUID, including a new session after a confirmed preshutdown with unchanged kernel epoch (Fast Startup candidate). Portable tests cover normal service restart, shutdown, unexpected power loss, upgrade identity preservation, and offline event synchronization.
- pywin32 SCM service source accepts preshutdown, persists a shutdown event before bounded sync, and treats ordinary stop as service stop only. ProgramData is the default data directory; a Windows-compatible lock path uses `msvcrt`. PyInstaller onedir CLI/service specifications, Windows build script, Inno Setup wizard, and pre-enrollment connection test source are prepared. Neither Windows executable nor installer has been built or run on this Linux host.
- Shared diagnostics check local configuration/storage/credential, service state, genuine heartbeat receipt, pending events, DNS/TCP/TLS, node health and membership, authenticated read-only device enrollment, and central forwarding status reported by the node. The CLI exposes `test --json`, `doctor`, `service status`, and a safe sync request marker. Linux installer offers interactive or unattended connection checks and post-install service checks. Future macOS installer acceptance is documented; no macOS code was added.
- The original 47 tests passed at Phase 5 baseline. Eleven portable Phase 5 tests were added; the full suite passed 58/58 on Linux (26 third-party TestClient deprecation warnings). `uv build` produced a wheel containing the Windows adapter and service modules; Python compilation, Linux shell syntax, and CLI version checks passed. No Git metadata exists. Native Windows behavior, Inno compilation, pywin32 frozen-service hosting, ACLs, and real Fast Startup remain mandatory acceptance gates. Linux logind shutdown/cancellation and Docker volume lifecycle validation also remain open.

## Next gate

Phase 6 portable implementation is accepted. Native validation and release gates are tracked in `docs/roadmap-and-testing.md`; Phase 7 work requires explicit approval.

## Phase 5B release and installer work

- User authorized Git and explicitly chose the existing **public** `Siddharth-Balakrishnan/lab-monitor` repository after initially requesting private. Initial Phase 5A baseline commit `9166a55` was reviewed for records/secrets and pushed to `main`; Phase 5B was merged through PR #1. Phase 6 commits are on `feature/phase-6-macos-agent`; no force push or merge.
- Added POSIX signed bootstrap, immutable versioned Linux bundle builder, offline wheelhouse, Ed25519 manifest/artifact verification, shared Rich/Questionary installer, RIT logo converted from the supplied JPEG into pre-rendered terminal ANSI variants, GitHub Actions CI/build workflows, and Nginx examples for future domain split.
- Development-signed Linux 0.5.1 bundle (3,668,219 bytes) built with a private key outside the repository. Offline Python 3.12 wheel installation with `--no-index`, Ed25519 verification, and a local HTTP curl-to-sh unattended dry run passed. The expanded test suite passed 65/65 on Python 3.12 Linux; existing 58 tests remain passing. No privileged system install or CAI deployment was performed.
- Terminal screenshots under `docs/installer-*.png` are actual xterm captures of clearly marked simulated demonstrations at 80/100/120 columns on dark/light backgrounds. Native Windows packaging, Inno compilation, Windows power behavior, Linux systemd install/upgrade, logind cancellation, Docker volume lifecycle, and macOS feasibility remain separate gates.
- Production signing keys are not provisioned. The source bootstrap fails closed until a trusted production public key is pinned during release preparation. No Windows/macOS artifact is advertised.
