# Lab Monitor

Lab Monitor is a file-based laboratory computer monitor. Each computer records power-session events in local JSONL, sends them to its laboratory heartbeat node when reachable, and sends periodic heartbeats for live availability. Laboratory nodes forward records and status to a central FastAPI dashboard.

**Current status:** Phases 0–6 portable implementations are present. One Ubuntu 0.6.1 pilot has passed native service restart, node outage/recovery, reboot, and offline normal shutdown/power-on synchronization checks. This validates only the reported personal Ubuntu host and does not close Linux cancellation, unexpected power-loss, production TLS, or lifecycle gates. See `PROJECT_CONTEXT.md` and [Linux pilot validation](docs/linux-pilot-validation.md).

Phase 7A.1 provides a three-laboratory local Docker topology and one-Ubuntu-computer pilot. See [Linux pilot preparation](docs/linux-pilot-preparation.md). The local pilot is not a college-wide deployment. No CAI deployment has been made.

Phase 7B.1 adds single-administrator laboratory and heartbeat-node management to the central dashboard, including expected device counts, credential rotation, and history-preserving retirement. This is a development branch checkpoint, not a CAI deployment. See [laboratory management](docs/laboratory-management.md).

Phase 7B.2 provides one Argon2id administrator, protected browser sessions, recovery, and editable service origins with staged node-ingest migration. Phase 7B.2.1 refines the settings/login forms and event-derived power timeline. Phase 7B.3 adds laboratory-scoped heartbeat enrollment codes, local node key/CSR generation, restricted CA signing, certificate renewal and a signed CRL. These are development implementations; the local visual review and native LAN/TLS checks remain gates. The CAI CA has not been initialized and no live network listeners were changed. See [administrator and network settings](docs/phase-7b2-admin-auth-settings.md) and [heartbeat-node enrollment](docs/heartbeat-node-enrollment.md).

## Design documents

- [Technical specification](docs/technical-spec.md)
- [Event schema and HTTP contracts](docs/api-contracts.md)
- [Platform power-event approach](docs/platform-power-events.md)
- [Roadmap and test strategy](docs/roadmap-and-testing.md)
- [Linux installation and manual validation](docs/linux-manual-testing.md)
- [Native Ubuntu pilot validation](docs/linux-pilot-validation.md)
- [Heartbeat node operations and API](docs/node-operations.md)
- [Central server operations and API](docs/central-operations.md)
- [RIT Virtusa COE Lab pilot installation procedure](docs/rit-virtusa-deployment.md)

Source development requires Python 3.12+, `psutil`, `httpx`, and Linux `dbus-next` for logind shutdown notifications. The Linux 0.6.1 offline bundle includes a relocatable Python 3.12 runtime installed under `/opt/lab-monitor/runtime/`, so a target does not need a separately installed Python. The node and central server use FastAPI and Uvicorn. Persistent storage uses only JSON and JSONL. Git version control is enabled; no external deployment has been made.

For isolated development: `uv sync --extra linux --extra node --extra central --extra test`, then `uv run lab-monitor --version` and `uv run pytest -q`. `lab-monitor --data-dir <path> config init --lab LAB-01 --node-url https://node.example --credential-file <path>` prepares a local identity. The node must provision that device ID, and the central server must provision that node ID before the full sync path is active.

## Web dashboard (Phase 4)

The central service serves an offline-capable Jinja2 dashboard at `/login` on its existing port. Use the central administrator credential file created during initialization. See [dashboard documentation](docs/dashboard.md) for routes, timezone settings, browser security, and local validation. No separate frontend service is required.

## Phase 5 Windows preparation and diagnostics

Windows adapter, native SCM service source, PyInstaller specifications, and Inno Setup source are prepared. Native Windows executable, installer, and power-event validation are still required. See [Windows installation](docs/windows-installation.md) and [manual validation](docs/windows-manual-validation.md). Linux and Windows administrative CLIs expose `test --json` for installation diagnostics; the laboratory node offers an authenticated, read-only per-device diagnostics endpoint. No synthetic event or heartbeat is created by a connection test.

## Phase 5B signed distribution and interactive installer

The macOS adapter and LaunchDaemon preparation currently target Intel, with no approved macOS release. The available Mac laboratory validation machine is Apple Silicon (arm64), so revised work is planned for separate native arm64 and x86_64 offline bundles without Rosetta or development-tool prerequisites. Both architectures remain blocked on native validation and unresolved genuine-shutdown detection. See [macOS installation preparation](docs/macos-installation.md).

The Linux offline bundle and signed bootstrap are prepared for an approved release. The eventual command is `curl -fsSL https://lab.cai-server.site/install.sh | sh`; the source template intentionally fails closed until a production verification key is pinned. Phase 7A.2 Windows/LAN preparation and activation gates are in [the Phase 7A.2 guide](docs/phase-7a2-lan-windows-preparation.md) and [Windows installation](docs/windows-installation.md). See [Linux installation](docs/linux-installation.md), [bootstrap](docs/bootstrap-installation.md), [offline USB](docs/offline-usb-installation.md), [release packaging](docs/release-packaging.md), and [release signing](docs/release-signing.md). Windows native service and power behavior and real Linux lifecycle operations remain validation gates. No CAI deployment was performed.
