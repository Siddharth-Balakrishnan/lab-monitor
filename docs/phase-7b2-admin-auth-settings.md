# Phase 7B.2 — Administrator authentication and deployment settings

This phase keeps one administrator account and the existing authenticated node identities. It adds no roles, database, or history rewrite.

## Administrator credentials

New central installations use a hidden password prompt (`lab-monitor-central init`) and require 12–1024 characters. Passwords are stored as Argon2id hashes through `argon2-cffi`; plaintext is never written to application logs or config. The account remains singular. Login forms have a short-lived HttpOnly/SameSite=Strict nonce cookie, dashboard mutations require a per-session CSRF value, session IDs are random opaque values held only in memory, and password changes revoke all sessions before issuing a new session to the current browser. Login failures are throttled per source address (five per five minutes) and globally (20 per five minutes) per server process.

Existing `admin_hash` installations migrate on the first successful administrator login: the supplied legacy token is verified and atomically replaced with an Argon2id password hash. Existing node credential entries are preserved byte-for-byte at the JSON value level. A server restart invalidates all browser sessions. Recovery is offline and intentionally requires stopping the central service so the server's exclusive data-directory lock is released:

```sh
sudo systemctl stop lab-monitor-central # native service, if used
lab-monitor-central --data-dir /path/to/central-data recover-admin
sudo systemctl start lab-monitor-central
```

For Compose, stop only the central service, run the same CLI inside that service image with the persistent data mount, then start central again. Do not run recovery against a directory while another central process owns it. The CLI prompts without echo, verifies the storage structure, and replaces only `credentials.json` using atomic JSON replacement. Recovery cannot retrieve the prior password; it sets a replacement and preserves laboratory credentials and event files. Container/service restart naturally revokes sessions.

The browser supports password change at **Settings → Administrator account**. Current and new passwords are not retained in browser storage. Use HTTPS in deployed environments. `Secure` is forced whenever an HTTPS dashboard origin is configured; plain HTTP cookies are possible only for explicit loopback development. Behind Nginx/Cloudflare, preserve HTTPS to the browser and configure the dashboard HTTPS origin in settings. The dashboard does not trust forwarded headers to decide cookie security.

## Service origins and node migration

**Settings → Network & Domains** stores three unique service origins (dashboard, central ingest, and installer distribution) in central `config.json`, using atomic replacement. Production origins must be HTTPS; HTTP is accepted only for loopback development. A URL must be an origin without user info, path, query, or fragment. Empty fields are allowed while provisioning. These values are not embedded in application logic.

Changing the ingest origin creates a durable staged migration containing the old and target origins and a row for each active enrolled node. A node polls the authenticated central configuration endpoint. Before it receives a credential-bearing request at the new origin, the node validates the origin and probes the target with normal HTTPX certificate verification, no redirect following, and its node credential. The target must authenticate that node and return the same migration ID. It durably saves a rollback point and acknowledges `prepared`. An administrator must separately type `ACTIVATE`; nodes then switch their persistent central URL and acknowledge the exact new origin. Offline nodes remain pending and retry when they reconnect. The dashboard keeps the migration visible. A typed `ROLLBACK` instructs prepared/switched nodes to restore the old URL. Retiring a node makes it a terminal migration row without deleting its history. Keep both routes and valid certificates working until all active nodes are confirmed and operational; old-route retirement is manual.

The central endpoint serves the same configuration on both old and new origins during migration. This mechanism does not provision DNS, Nginx, Cloudflare, certificates, firewall rules, or trust stores. Dashboard and distribution origin changes are configuration only: they do not rewrite signed bootstrap manifests, public routes, or already installed clients.

## Security boundaries and deferred checks

- Malformed, duplicate, credential-bearing, non-HTTPS, non-origin, invalid-port, unsupported-scheme, link-local, unspecified, multicast, and reserved IP-literal URLs are rejected. Private LAN IP literals remain allowed for explicitly configured internal services. URL changes are admin-authenticated and CSRF-protected; duplicate submits are disabled in the browser.
- Ingest cutover performs live DNS/TCP/TLS/authentication verification from each node using its system trust roots and normal HTTPX verification. A TLS mismatch, untrusted or expired certificate, failed DNS, unreachable target, unexpected response, or redirect fails closed and leaves the node on its old origin. No credential is placed in a URL or forwarded through redirects.
- An authenticated administrator can still select an unintended HTTPS origin. The node will send its node credential only to the explicitly configured, certificate-verified migration target; administrators must verify DNS, ownership, and certificate issuance before activation. Compromised administrator credentials therefore remain a high-impact risk. Restrict central egress at deployment and review the staged target before activation. The application does not perform a separate central-side DNS/IP allowlist check because valid LAN ingress names can resolve to private addresses.
- Dashboard/distribution origins are not actively probed or fetched. Their certificates, DNS, redirects, and bootstrap compatibility must be checked by the operator before changing public routing. Signed installer manifests are independent and must be released/verified separately.
- Old/new ingress overlap and rollback have automated state-machine coverage, including offline nodes and server-process restart. Real DNS changes, CAI proxy behavior, TLS deployment, long-outage reconnection, and route retirement remain unverified.
- Login throttling is in-memory and resets on central restart; it is not a distributed or persistent lockout. This is appropriate for the current single-process central service, but public deployment still needs network-level rate limiting and monitoring.
- Argon2 verification is intentionally costful. Very high concurrent login load could consume CPU/memory; reverse-proxy request limits and operational monitoring are still required.
- Password/session, migration and storage fault paths are covered with isolated tests. Power events, stored history, and node credentials are not changed by administrator recovery or domain settings.

## Manual verification

1. Sign in using the existing administrator token/password. Confirm an older `admin_hash` is replaced by `admin_password_hash` and that node entries are unchanged.
2. Open **Settings**, change password using a unique development password, and confirm a second browser session is redirected to login. Sign in again using the replacement.
3. Set an HTTPS ingest target in a non-production fixture, save, confirm it remains **Staged**, then activate only after the target accepts the node's certificate-verified probe. Exercise rollback in an isolated fixture.
4. Verify dashboard access through a real HTTPS proxy has `Secure; HttpOnly; SameSite=Strict` cookies. For the local loopback pilot, use the existing `http://127.0.0.1:8100` URL.
5. Do not perform migration or credential recovery against pilot data until its backup and operator approval are confirmed.

## Local pilot recovery checkpoint

The Phase 7B.2 local verification created a protected backup at `~/.local/share/lab-monitor/pilot-backups/central-pre-7b2-20261223.tar.gz` before the actual legacy credential migration. It is outside the repository and mode 0600. The central volume remains `lab-monitor-pilot_central-data` and must not be deleted. No node volume was backed up, reset, or recreated.

If only administrator authentication needs repair, keep the current central image and use the hidden `recover-admin` CLI while central is stopped; that is safer than restoring an old snapshot. To roll back the central application to checkpoint `6121f4b`, use the following only while node credential registrations have not changed since the backup. It restores **only** `credentials.json`, leaving current `config.json` and JSONL history untouched, then rebuilds/recreates only central:

```sh
BACKUP=/home/s_b_yrrah/.local/share/lab-monitor/pilot-backups/central-pre-7b2-20261223.tar.gz
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml stop central
tar -xOzf "$BACKUP" ./credentials.json | docker run --rm -i --network none \
  -v lab-monitor-pilot_central-data:/data \
  --entrypoint python lab-monitor-central:pilot -c 'import json,os,sys,tempfile; raw=sys.stdin.buffer.read(); data=json.loads(raw); assert isinstance(data.get("admin_hash"),str); fd,path=tempfile.mkstemp(prefix=".credentials-rollback-",dir="/data"); f=os.fdopen(fd,"wb"); f.write(raw); f.flush(); os.fsync(f.fileno()); f.close(); os.chown(path,10002,10002); os.chmod(path,0o600); os.replace(path,"/data/credentials.json"); d=os.open("/data",os.O_RDONLY|os.O_DIRECTORY); os.fsync(d); os.close(d)'
git worktree add --detach /tmp/lab-monitor-7b1 6121f4b
docker build -t lab-monitor-central:pilot -f /tmp/lab-monitor-7b1/infrastructure/central.Dockerfile /tmp/lab-monitor-7b1
docker compose -p lab-monitor-pilot -f infrastructure/compose.pilot.yaml up -d --no-deps --force-recreate central
git worktree remove /tmp/lab-monitor-7b1
```

Do not restore the whole archive over a live volume: it could overwrite events received after the backup. Keep the backup until the administrator has finished visual review and confirmed sign-in.
