# Lab Monitor agent guide

Read `README.md`, `PROJECT_CONTEXT.md`, and all files under `docs/` before implementing a phase. Phase 6 portable implementation is accepted. Phase 7A.1 local Linux pilot preparation and installer recovery fixes are accepted. Phase 7A.2 shared LAN pilot infrastructure and Windows installer preparation are approved on `feature/phase-7a2-windows-native-pilot`. Preserve the Ubuntu pilot data and loopback endpoints. Stop before enabling LAN listeners, changing firewall/trust stores, or installing remotely, and request specific approval. The Mac laboratory's available validation machine is Apple Silicon arm64; both arm64 and Intel x86_64 macOS are future targets. Do not begin macOS implementation, packaging, or remote installation before explicit Phase 7A.3 approval. Native macOS release approval remains blocked by shutdown feasibility and native validation. Do not perform privileged recovery or service changes, reboot/shutdown, deploy, or run native power tests without explicit approval for those actions.

## Invariants

- Git operations are authorized for this project. Keep secrets, tokens, local config, JSONL histories, and development data out of commits. Do not force-push or merge without approval.
- Persist history in append-only JSONL and mutable state in JSON. No database, queue, or Git log transport.
- The computer agent must work offline. Keep original events on the originating computer indefinitely unless an administrator explicitly removes them.
- A missing heartbeat is not proof of shutdown. A service stop is not proof of machine shutdown.
- No daily uptime, utilization, personal activity, screenshots, keystrokes, browser history, or app usage.
- UTC on disk; local timezone only for display. Stable device and event IDs survive retries and renames.
- Never claim Windows or macOS support is validated from Linux tests. A service runtime must be system-wide or root-managed and traversable/executable by its restricted service account; never depend on an administrator's home directory. No deployment without approval.
- macOS target bundles must eventually be separate native arm64 and x86_64 offline artifacts with packaged runtimes/dependencies; neither architecture may require Rosetta or target-host development tools. No such new macOS artifact is approved or production-ready yet.
- Phase 7B.1 management, Phase 7B.2 authentication/settings, Phase 7B.2.1 UI refinement, and Phase 7B.3 heartbeat enrollment are preserved. Phase 7B.4 automated device enrollment is the active approved scope on `feature/phase-7b4-device-enrollment`; stop before Phase 7B.5. Local pilot central recreation may use its existing volume after backup and isolated validation. Do not change pilot data, initialize its CA, enable LAN listeners, deploy, or perform native installs/power tests. Browser screenshots are required when the computer-use host is available; never treat synthetic data as live pilot evidence.

## Work pattern

Use type hints, small modules, standard library first, and meaningful pytest cases. Keep development and production configuration separate. Update `PROJECT_CONTEXT.md` with progress and evidence after each phase. At phase end report implementation, files, tests, limitations, decisions needing approval, and next steps. Preserve persistent data on updates and uninstall unless an administrator explicitly opts to remove it.
