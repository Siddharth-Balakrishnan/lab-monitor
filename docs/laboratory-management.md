# Phase 7B.1 laboratory management

This phase adds live, single-administrator laboratory and node management to the existing central dashboard. It does not change event schema, node-to-central API routes, JSONL history, or device enrollment. It does not create production records.

## Create a laboratory and register its node

1. Initialize the heartbeat node locally using the existing node CLI and record the node UUID. The node creates its own identity; do not invent or reuse a UUID.
2. Sign in to the central dashboard and open **Laboratories**.
3. Enter the laboratory identifier, display name, node UUID, and expected device count. The identifier accepts the existing safe format, including lowercase IDs such as `rit-virtusa`.
4. Central atomically writes the lab metadata and node credential hash, then displays a random node-to-central bearer credential once. It is not the central administrator credential or an agent device credential.
5. Transfer the value using the existing protected operations path. Install it in the node's restricted credential file, then use the node `configure-central` workflow to point it at the central HTTPS ingress. Do not put it in a command argument or log. The node cannot authenticate until it is configured with the new value.
6. Confirm the node becomes `ONLINE` in the dashboard. Its first complete fresh snapshot dynamically registers devices; the expected device count is an operator target and does not create placeholder computers.

The central process updates its in-memory laboratory and authentication indexes after durable atomic JSON replacement; normal dashboard changes need no central restart. One Uvicorn process and one central data-directory owner remain required.

## Edit, rotate, and retire

- Edit the laboratory name and expected count from its page. Expected count is informational and is never used to synthesize devices.
- **Rotate node credential** requires typing `ROTATE`, immediately replaces the stored hash, and displays the replacement once. The old token stops working immediately. The node must be updated through its restricted credential-file/configuration procedure or it will remain unreachable. This action can interrupt node forwarding until that is done.
- **Retire laboratory** requires typing `RETIRE`, revokes node authentication, marks the lab `RETIRED`, and prevents further node heartbeat or event submissions. It preserves the laboratory metadata, device metadata, and all historical event JSONL files. Retirement is permanent in this phase; use a new identifier for a future lab. Existing historical queries remain available.
- Retired labs are excluded from active summary totals, while their historical devices remain queryable. They are not counted as unreachable nodes.

Every mutation uses the existing opaque browser session and CSRF token. There is still one administrator credential and no roles or additional accounts. These routes do not replace API bearer authentication and do not let a node credential use the dashboard.

## Recovery and CLI

The existing CLI remains available for initial central recovery/inspection and controlled offline maintenance. `lab-monitor-central add-lab` still generates its credential file and is intended for a stopped central process under the data-directory lock. Do not use it concurrently with the server. The new dashboard is preferred for routine lab create/edit/retire and node credential rotation because those changes are applied to the running process.

No user-facing device enrollment code, automatic node certificate enrollment, password hashing, session revocation workflow, universal bootstrap mode, or CAI deployment is included in 7B.1. Those are later separately gated 7B phases.
