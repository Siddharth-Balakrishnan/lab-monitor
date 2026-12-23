# Phase 4 dashboard

The dashboard runs inside the central FastAPI process on the same host and port as the existing API. Open `/login` and paste the central administrator credential from the restricted file created by `lab-monitor-central init`. A node credential cannot sign in. The UI has no external assets or frontend build step.

## Pages and data

`/` shows the existing central summary counts, laboratory node state, and recent power events. `/laboratories` and `/laboratories/{lab_id}` show node availability and computers. `/computers` searches, sorts, and paginates machines; `/computers/{lab_id}/{device_id}` shows identity, current and last-known availability, and the power event timeline. `/events` filters by laboratory, computer, name, OS, event type, and local calendar range, with 50-event pages. CSV and JSONL downloads at `/dashboard/export/csv` and `/dashboard/export/jsonl` apply those filters. Original UTC event records are not changed.

Event and API timestamps remain UTC. The presentation timezone is `dashboard_timezone` in central `config.json`, default `Asia/Kolkata`. All displayed timestamps use `DD/MM/YYYY HH:mm:ss` with the 24-hour clock (for example, `22/12/2026 13:35:42`) and no AM/PM marker. A shared Jinja formatter and one client-side `formatTimestamp` helper apply the same presentation to server-rendered values and polling updates. Local date filters display and accept `DD/MM/YYYY`; the server still converts the selected local start to inclusive UTC and the day after the selected local end to exclusive UTC. Existing ISO date query strings remain accepted. `unexpected_shutdown` shows discovery time, last known active time, and an unknown exact shutdown time. A normal shutdown is labeled as an OS notification rather than physical power-off.

The browser polls `/dashboard/refresh` every 15 seconds and on manual request. It updates status badges, lab counts, summary totals, device/node heartbeat timestamps, and the successful refresh time without reloading the page; no requests overlap. A changed laboratory/device catalog revision triggers an automatic reload of the current URL so newly registered labs/devices and changed lab names appear without manual refresh. On refresh failure, the last loaded data remains visible with a connection warning. Filters and sort are retained on catalog-triggered reload.

## Laboratory and node management

The single administrator can create laboratories, bind a unique heartbeat node UUID, set an expected computer count, edit name/count, rotate the node-to-central credential, and retire a laboratory from the Laboratories pages. Expected counts are informational and do not create devices. A newly generated node credential is shown once after create/rotation; it is hashed in central `credentials.json`. Transfer it into the node's restricted credential file. Rotation revokes the prior value immediately, and retirement revokes node access. Both keep laboratory, device, and event history. Retired labs remain available for historical review and are not counted in active summary totals. Every mutation requires the authenticated session's CSRF token. See [laboratory management](laboratory-management.md) for the operator sequence and limitations.

## Browser security

The existing central administrator token is checked server-side at login. JavaScript receives no bearer credential. An opaque HttpOnly, SameSite Strict cookie identifies a server-side in-memory session that expires after one hour. Logout invalidates it. A nonce cookie protects the login form; a session CSRF value protects logout. Five failed login attempts from an address within five minutes are throttled. In-memory sessions end on central restart. The read API retains its bearer authentication and does not accept the browser cookie.

Set `dashboard_secure_cookies` to `true` in central `config.json` when serving behind production HTTPS; stop the central process before editing the file. Use a trusted TLS reverse proxy and preserve the required production HTTPS transport. Local loopback HTTP testing may leave this setting false. Keep admin and node tokens in restricted files. `/assets` is public because it contains only CSS and JavaScript; all data pages, refresh, and browser exports require a session.

## Run and validate locally

```sh
uv sync --extra central --extra test
uv run lab-monitor-central --data-dir ./central-data serve --host 127.0.0.1 --port 8100
# Browse http://127.0.0.1:8100/login
uv run --extra central --extra test pytest -q
uv build
docker build -f infrastructure/central.Dockerfile -t lab-monitor-central:phase4 .
```

The [desktop screenshot](dashboard-desktop.png) and [mobile screenshot](dashboard-mobile.png) use temporary sample records under `/tmp`, separate from production data. Chrome headless was exercised at 1440 px and 390 px, including sign-in, navigation, theme switching, refresh failure, and mobile overflow. Other browser engines and physical devices remain untested.

Native Linux shutdown behavior and systemd upgrade testing remain outstanding. A canceled `PrepareForShutdown(true)` notification may leave an incorrect append-only shutdown record; the correction strategy in `platform-power-events.md` has not been implemented. No production deployment occurred.

## Phase 7B.4 device enrollment and power review

On an active laboratory details page, enroll its heartbeat node before issuing device codes. The separate Computer enrollment form defaults to a 24-hour expiry and suggests a maximum-use value from expected minus registered computers. The expected count is informational. Use an existing-computer selector only with the explicit re-enrollment checkbox; the generated code is then restricted to that UUID and one successful use. Type `ENROLL`; the raw code is shown once on a no-store response. Revoke active codes with the typed `REVOKE` confirmation. Do not copy codes into URLs, shell history, screenshots, or logs.

The development agent flow is:

```sh
sudo lab-monitor --data-dir /var/lib/lab-monitor enroll \
  --lab <LAB_ID> --node-url https://<approved-node-hostname>:8201
```

Enter the one-time code at the hidden prompt. On success the CLI prints the stable UUID, local credential location, node-authentication verification, and whether central commit is committed or pending. If the node is offline, no config/token is committed; retain local events and retry after connectivity returns. A central-pending result is retried by the node worker. Full interactive universal installer mode and signed CA trust distribution remain Phase 7B.5.

Manual local visual gate at `http://127.0.0.1:8100`: sign in, open a laboratory details page and verify the heartbeat state is separate from availability; inspect code expiry/use/status fields without generating a real pilot code; open the real computer details page and inspect the ON/OFF/unknown cards, known-time-only bar, connected timeline and interval labels. Use the Theme control to inspect both light and dark modes; resize to tablet/mobile widths. Do not generate test codes or modify the genuine pilot. The local browser automation host was unavailable during Phase 7B.4, so screenshot/visual acceptance remains pending.
