# RIT Virtusa COE Lab deployment preparation

## Intended scope

- Laboratory name: **RIT Virtusa COE Lab**
- Laboratory ID: **`rit-virtusa`**
- Expected computers: **11 Ubuntu x86_64 PCs**
- `virtusa-12` is intended to run both the heartbeat node and one computer agent.
- The CAI server is separate from these 11 computers.
- Agent-to-node traffic uses verified HTTPS over the college LAN. Internet availability is not required for routine monitoring.

This is an operator preparation guide only. No laboratory record or CAI infrastructure is created or changed by this document. Production enrollment codes, node names, addresses, CA files, and credentials must be provided through approved protected channels and must not be committed here.

## Current installer status

Phase 7B.5 has one Linux x86_64 **development-only** bundle, version 0.6.8, built with bundled Python 3.12 and offline dependency wheels. It is stored outside the repository and is not published or production-signed. Its size, SHA-256, and signature verification procedure are recorded in `PROJECT_CONTEXT.md` and `docs/phase-7b5-deployment-runbook.md`. Do not treat a development key as a production trust anchor.

The installer generates/preserves device identity, obtains the approved node URL and public CA through authenticated central HTTPS discovery, validates node TLS, then prompts for a short-lived lab-scoped device code without echo. It receives a unique credential through the node. Normal install no longer requires manually copying a device token or entering a CA file path. The heartbeat-node installer uses a distinct short-lived node code and generates its private key/CSR locally. The operator workflow and validation gates are in the Phase 7B.5 runbook.

## Enrollment and staged pilot

After the eventual deployment is separately approved:

1. Create `rit-virtusa` through the authenticated central dashboard with expected count 11. Expected count is informational; it does not create placeholder computers.
2. Set the authorized heartbeat hostname for `virtusa-12` and issue a short-lived heartbeat enrollment code. The node installation mode enrolls the heartbeat identity and certificate.
3. Wait for the heartbeat service’s authenticated central status to show enrolled and reachable. Verify hostname resolution, TCP reachability, and TLS SAN from a different lab computer. ICMP alone does not establish service availability.
4. Select **Install both on this computer** on `virtusa-12`. The node is installed first; the agent enrollment is a resumable separate step and must produce one computer record for that host.
5. Use the same verified Linux artifact for the remaining computers. Issue a lab-scoped device code with an appropriate expiry and bounded use count; do not make per-computer builds.
6. Check each machine’s actual heartbeat acknowledgment, one genuine startup event in agent/node/central JSONL, and dashboard identity/status before expanding beyond the initial approved pilot.

The local development bundle is not authorized for a CAI or laboratory installation by this document. Before production use, validate target Ubuntu releases, trusted release-signing key distribution, production CA custody, internal HTTPS and name discovery, native systemd lifecycle, backup/recovery, and all required approvals. Keep LAN IP addresses, hostnames, tokens, certificates, and machine history out of public source control.

## Data and event interpretation

Agent event history remains on each origin computer; node and central retain durable copies. Uninstall defaults to preserving identity, configuration, queues, and history. Retirement is an authenticated central/node action and is distinct from local service uninstall. A normal shutdown event records an OS shutdown notification, not the exact instant of physical power-off. Missing heartbeats are never converted into shutdown events. The dashboard derives known ON/OFF intervals from OS events and retains unknown intervals; it does not calculate daily uptime.
