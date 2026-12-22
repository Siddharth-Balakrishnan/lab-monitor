# Lab Monitor agent guide

Read `README.md`, `PROJECT_CONTEXT.md`, and all files under `docs/` before implementing a phase. Phase 6 portable implementation is accepted. Phase 7A.1 local Linux pilot preparation and installer recovery fixes are approved. Do not perform privileged recovery or service changes, reboot/shutdown, deploy, or run native power tests without explicit approval for those actions. Native macOS release approval remains blocked by shutdown feasibility and native validation. Do not advance beyond the approved Phase 7A.1 scope without explicit approval.

## Invariants

- Git operations are authorized for this project. Keep secrets, tokens, local config, JSONL histories, and development data out of commits. Do not force-push or merge without approval.
- Persist history in append-only JSONL and mutable state in JSON. No database, queue, or Git log transport.
- The computer agent must work offline. Keep original events on the originating computer indefinitely unless an administrator explicitly removes them.
- A missing heartbeat is not proof of shutdown. A service stop is not proof of machine shutdown.
- No daily uptime, utilization, personal activity, screenshots, keystrokes, browser history, or app usage.
- UTC on disk; local timezone only for display. Stable device and event IDs survive retries and renames.
- Never claim Windows or macOS support is validated from Linux tests. A service runtime must be system-wide or root-managed and traversable/executable by its restricted service account; never depend on an administrator's home directory. No deployment without approval.

## Work pattern

Use type hints, small modules, standard library first, and meaningful pytest cases. Keep development and production configuration separate. Update `PROJECT_CONTEXT.md` with progress and evidence after each phase. At phase end report implementation, files, tests, limitations, decisions needing approval, and next steps. Preserve persistent data on updates and uninstall unless an administrator explicitly opts to remove it.
