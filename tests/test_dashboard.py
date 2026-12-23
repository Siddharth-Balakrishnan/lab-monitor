"""Browser dashboard behavior against isolated central file repositories."""
from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from central_server.api import create_app
from central_server.cli import add_lab, initialize
from central_server.dashboard import format_filter_date, format_local_timestamp, parse_filter_date
from central_server.store import CentralStore
from shared.events import new_event, utc_now


@pytest.fixture
def dashboard(tmp_path: Path):
    directory = tmp_path / "central"
    admin = tmp_path / "admin-token"
    initialize(directory, admin)
    add_lab(directory, "LAB-01", "Laboratory <One>", str(uuid4()), tmp_path / "node-token")
    store = CentralStore(directory)
    client = TestClient(create_app(directory, store=store))
    return client, store, admin.read_text().strip(), (tmp_path / "node-token").read_text().strip()


def login(client: TestClient, credential: str):
    page = client.get('/login')
    assert page.status_code == 200
    from html.parser import HTMLParser
    class Nonce(HTMLParser):
        value = ''
        def handle_starttag(self, tag, attrs):
            fields = dict(attrs)
            if tag == 'input' and fields.get('name') == 'nonce': self.value = fields['value']
    nonce = Nonce(); nonce.feed(page.text)
    return client.post('/login', data={'nonce': nonce.value, 'credential': credential}, follow_redirects=False)


def event(store, *, device=None, name='lab-pc', kind='startup', stamp='2026-12-19T08:00:00Z', metadata=None):
    item = new_event(device_id=device or str(uuid4()), laboratory_id='LAB-01', system_hostname=name,
        display_name=name if name != 'lab-pc' else None, operating_system='linux', power_session_id='linux:boot-1',
        event_type=kind, event_timestamp=stamp, timestamp_source={'startup':'os_boot_time','shutdown':'os_shutdown_notification','unexpected_shutdown':'recovery_observation'}[kind], metadata=metadata)
    assert store.ingest_events('LAB-01', [item])['acknowledged_event_ids'] == [item['event_id']]
    return item


def snapshot(store, device_id, *, status='ONLINE', name='lab-pc', session='linux:boot-1'):
    store.receive_part('LAB-01', {'snapshot_id':str(uuid4()), 'generated_at':store.now(), 'part_count':1, 'part_index':0,
        'devices':[{'device_id':device_id,'laboratory_id':'LAB-01','system_hostname':name,'display_name':None,
        'operating_system':'linux','status':status,'power_session_id':session,
        'last_heartbeat_received_at':utc_now(), 'last_heartbeat_age_seconds':0}]})


def test_login_protection_logout_and_api_compatibility(dashboard):
    client, store, admin, node = dashboard
    assert client.get('/', follow_redirects=False).status_code == 303
    assert client.get('/dashboard/refresh').status_code == 401
    assert client.get('/dashboard/export/csv').status_code == 401
    assert login(client, node).status_code == 401
    assert login(client, admin).status_code == 303
    assert client.cookies.get('lab_monitor_session')
    assert client.get('/').status_code == 200
    assert client.get('/api/v1/summary').status_code == 401
    assert client.get('/api/v1/summary', headers={'Authorization':'Bearer '+admin}).status_code == 200
    assert client.post('/logout', data={'csrf':'wrong'}).status_code == 403
    from html.parser import HTMLParser
    class Csrf(HTMLParser):
        value = ''
        def handle_starttag(self, tag, attrs):
            fields = dict(attrs)
            if tag == 'input' and fields.get('name') == 'csrf': self.value = fields['value']
    csrf = Csrf(); csrf.feed(client.get('/').text)
    assert client.post('/logout', data={'csrf':csrf.value}, follow_redirects=False).status_code == 303
    assert client.get('/dashboard/refresh').status_code == 401


def test_session_expiry_and_throttle(dashboard):
    client, store, admin, _ = dashboard
    for _ in range(5): assert login(client, 'invalid').status_code == 401
    assert login(client, admin).status_code == 401
    auth = client.app.state.browser_auth
    auth.attempts.clear()
    assert login(client, admin).status_code == 303
    token = client.cookies['lab_monitor_session']
    auth.sessions[token].expires_at = auth.clock() - 1
    assert client.get('/dashboard/refresh').status_code == 401


def test_empty_pages_and_summary(dashboard):
    client, store, admin, _ = dashboard
    assert login(client, admin).status_code == 303
    assert 'No power events' in client.get('/').text
    assert 'No computers match' in client.get('/computers').text
    assert 'No computers are registered' in client.get('/laboratories/LAB-01').text
    assert client.get('/dashboard/refresh').json()['summary']['devices'] == 0
    assert 'Laboratory &lt;One&gt;' in client.get('/laboratories').text


def test_fresh_central_storage_has_no_seeded_records(tmp_path: Path):
    directory = tmp_path / 'fresh-central'
    admin_path = tmp_path / 'fresh-admin'
    initialize(directory, admin_path)
    store = CentralStore(directory)
    client = TestClient(create_app(directory, store=store))
    assert login(client, admin_path.read_text().strip()).status_code == 303
    page = client.get('/')
    assert 'No laboratories have been registered' in page.text
    assert 'No power events have been recorded' in page.text
    assert client.get('/dashboard/refresh').json()['summary'] == {
        'laboratories': 0, 'nodes_online': 0, 'nodes_unreachable': 0,
        'devices': 0, 'online': 0, 'shutdown': 0, 'unreachable': 0,
        'unknown': 0, 'never_seen': 0,
    }


def test_dashboard_refresh_reports_live_catalog_changes(dashboard):
    client, store, admin, _ = dashboard
    assert login(client, admin).status_code == 303
    page = client.get('/')
    initial = client.get('/dashboard/refresh').json()['catalog_revision']
    assert f'data-catalog-revision="{initial}"' in page.text
    registered = event(store, name='actual-ingestion-test')
    response = client.get('/dashboard/refresh').json()
    assert response['catalog_revision'] != initial
    assert response['summary']['devices'] == 1
    assert registered['device_id'] in {row['device_id'] for row in response['devices']}


def test_authenticated_node_event_ingestion_appears_in_dashboard(dashboard):
    client, store, admin, node_token = dashboard
    node_id = store.labs['LAB-01']['node_id']
    item = new_event(device_id=str(uuid4()), laboratory_id='LAB-01', system_hostname='pilot-real-host',
        display_name='Pilot computer', operating_system='linux', power_session_id='linux:test-boot',
        event_type='startup', event_timestamp=utc_now(), timestamp_source='os_boot_time')
    ingest = client.post('/api/v1/nodes/events/batch', headers={'Authorization':'Bearer '+node_token}, json={
        'schema_version':1, 'laboratory_id':'LAB-01', 'node_id':node_id, 'events':[item],
    })
    assert ingest.status_code == 200
    assert login(client, admin).status_code == 303
    response = client.get('/dashboard/refresh').json()
    assert response['summary']['devices'] == 1
    assert item['device_id'] in {row['device_id'] for row in response['devices']}
    history = client.get('/events').text
    assert 'Pilot computer' in history and 'Startup' in history


def test_details_unknown_escaping_unexpected_and_exports(dashboard):
    client, store, admin, _ = dashboard
    device = str(uuid4())
    event(store, device=device, name='<script>alert(1)</script>')
    event(store, device=device, name='<script>alert(1)</script>', kind='unexpected_shutdown', stamp='2026-12-19T10:00:00Z', metadata={'last_known_active_at':'2026-12-19T09:00:00Z','exact_shutdown_at':None})
    snapshot(store, device, name='<script>alert(1)</script>')
    assert login(client, admin).status_code == 303
    details = client.get(f'/computers/LAB-01/{device}').text
    assert '&lt;script&gt;' in details and '<script>alert(1)</script>' not in details
    assert 'Exact shutdown time: unknown' in details
    assert '19/12/2026 15:30:00' in details and '19/12/2026 14:30:00' in details  # discovery and last active, Asia/Kolkata
    assert client.get('/dashboard/refresh').json()['summary']['online'] == 1
    store.node_seen_mono.clear()
    details = client.get(f'/computers/LAB-01/{device}').text
    assert 'Last known availability: ONLINE' in details
    assert client.get('/dashboard/refresh').json()['summary']['unknown'] == 1
    csv = client.get('/dashboard/export/csv').text
    jsonl = client.get('/dashboard/export/jsonl').text
    assert 'unexpected_shutdown' in csv and 'unexpected_shutdown' in jsonl


def test_filters_local_date_and_pagination(dashboard):
    client, store, admin, _ = dashboard
    first = event(store, stamp='2026-12-18T20:00:00Z')  # Dec 19 local
    event(store, stamp='2026-12-19T20:00:00Z')  # Dec 20 local
    for n in range(51): event(store, name=f'pc-{n:02d}', stamp='2026-12-19T08:00:00Z')
    assert login(client, admin).status_code == 303
    response = client.get('/events?from_date=2026-12-19&to_date=2026-12-19&name=lab-pc')
    assert response.status_code == 200 and '1</small>' in response.text
    exported = client.get('/dashboard/export/jsonl?from_date=2026-12-19&to_date=2026-12-19&name=lab-pc').text
    assert first['event_id'] in exported and exported.count('\n') == 1
    page = client.get('/events?name=pc-&page=2')
    assert 'page=1' in page.text and 'pc-50' in page.text
    assert client.get('/events?from_date=bad').status_code == 400


def test_computer_search_and_status_filter(dashboard):
    client, store, admin, _ = dashboard
    entry = event(store, name='Renamed & reviewed')
    snapshot(store, entry['device_id'], status='SHUTDOWN', name='Renamed & reviewed')
    assert login(client, admin).status_code == 303
    assert 'Renamed &amp; reviewed' in client.get('/computers?name=reviewed&status=SHUTDOWN').text
    assert 'No computers match' in client.get('/computers?status=ONLINE').text
    assert 'LAB-01' in client.get('/laboratories/LAB-01').text


@pytest.mark.parametrize(('utc_stamp', 'expected'), [
    ('2026-12-22T02:05:06Z', '22/12/2026 07:35:06'),  # morning
    ('2026-12-22T08:05:06Z', '22/12/2026 13:35:06'),  # afternoon
    ('2026-12-21T18:30:00Z', '22/12/2026 00:00:00'),  # midnight and date rollover
    ('2026-12-22T06:30:00Z', '22/12/2026 12:00:00'),  # noon
    ('2026-12-21T18:29:59Z', '21/12/2026 23:59:59'),  # before IST date rollover
])
def test_dashboard_24_hour_ist_timestamp_format(utc_stamp, expected):
    assert format_local_timestamp(utc_stamp) == expected


def test_dashboard_date_filter_display_and_utc_export_are_consistent(dashboard):
    client, store, admin, _ = dashboard
    before = event(store, stamp='2026-12-21T18:29:59Z')
    start = event(store, stamp='2026-12-21T18:30:00Z')
    end = event(store, stamp='2026-12-22T18:29:59Z')
    after = event(store, stamp='2026-12-22T18:30:00Z')
    assert login(client, admin).status_code == 303

    page = client.get('/events?from_date=22/12/2026&to_date=22/12/2026')
    assert 'value="22/12/2026"' in page.text
    assert 'From (DD/MM/YYYY)' in page.text and 'Through (DD/MM/YYYY)' in page.text
    assert format_filter_date('2026-12-22') == '22/12/2026'
    assert parse_filter_date('22/12/2026').isoformat() == '2026-12-22'

    exported = client.get('/dashboard/export/jsonl?from_date=22/12/2026&to_date=22/12/2026').text
    assert start['event_id'] in exported and end['event_id'] in exported
    assert before['event_id'] not in exported and after['event_id'] not in exported
    assert '2026-12-21T18:30:00Z' in exported


def test_refresh_uses_utc_api_and_templates_have_live_timestamp_hooks(dashboard):
    client, store, admin, _ = dashboard
    device = event(store, stamp='2026-12-22T08:05:06Z')
    snapshot(store, device['device_id'])
    assert login(client, admin).status_code == 303

    rendered = client.get(f"/computers/LAB-01/{device['device_id']}").text
    assert '22/12/2026 13:35:06' in rendered
    assert 'data-device-heartbeat="' + device['device_id'] + '"' in rendered
    response = client.get('/dashboard/refresh').json()
    assert response['refreshed_at'].endswith('+00:00') or response['refreshed_at'].endswith('Z')
    assert response['devices'][0]['last_heartbeat_received_at'].endswith('Z')

    javascript = (Path(__file__).resolve().parents[1] / 'central_server/dashboard_assets/static/dashboard.js').read_text()
    assert "hourCycle: 'h23'" in javascript
    assert "formatTimestamp(data.refreshed_at)" in javascript
    assert "[data-device-heartbeat]" in javascript and "[data-node-heartbeat]" in javascript


def test_timestamp_column_tooltips_cover_all_dashboard_tables(dashboard):
    client, store, admin, _ = dashboard
    device = event(store, stamp="2026-12-22T08:05:06Z")
    snapshot(store, device["device_id"])
    assert login(client, admin).status_code == 303

    pages = {
        "/": ("Recorded time",),
        "/laboratories/LAB-01": ("Last startup", "Last shutdown notification"),
        "/computers": ("Last startup", "Last shutdown notification", "Last heartbeat"),
        "/events": ("Timestamp",),
    }
    for route, headings in pages.items():
        html = client.get(route).text
        assert "24-hour format · Asia/Kolkata" in html
        assert 'class="timestamp-help"' in html
        assert 'aria-describedby="tip-' in html
        for heading in headings:
            assert heading in html
        assert "DD/MM/YYYY HH:mm:ss" in html


def test_timestamp_tooltip_uses_configured_presentation_timezone(dashboard):
    client, store, admin, _ = dashboard
    device = event(store)
    snapshot(store, device["device_id"])
    config_path = store.directory / "config.json"
    config = json.loads(config_path.read_text())
    config["dashboard_timezone"] = "Pacific/Auckland"
    config_path.write_text(json.dumps(config))
    client = TestClient(create_app(store.directory, store=store))
    assert login(client, admin).status_code == 303

    html = client.get("/computers").text
    assert "24-hour format · Pacific/Auckland" in html
    assert "24-hour format · Asia/Kolkata" not in html


def test_computer_details_show_complete_event_derived_durations(dashboard):
    client, store, admin, _ = dashboard
    device_id = str(uuid4())
    store.now = lambda: "2026-01-01T10:00:00Z"
    events = [
        new_event(device_id=device_id, laboratory_id="LAB-01", system_hostname="duration-pc", display_name=None,
                  operating_system="linux", power_session_id="boot-a", event_type="startup",
                  event_timestamp="2026-01-01T01:00:00Z", timestamp_source="os_boot_time"),
        new_event(device_id=device_id, laboratory_id="LAB-01", system_hostname="duration-pc", display_name=None,
                  operating_system="linux", power_session_id="boot-a", event_type="shutdown",
                  event_timestamp="2026-01-01T03:00:00Z", timestamp_source="os_shutdown_notification"),
        new_event(device_id=device_id, laboratory_id="LAB-01", system_hostname="duration-pc", display_name=None,
                  operating_system="linux", power_session_id="boot-b", event_type="startup",
                  event_timestamp="2026-01-01T05:00:00Z", timestamp_source="os_boot_time"),
    ]
    store.ingest_events("LAB-01", [events[1], events[2], events[0]])  # delayed/out-of-order arrival
    metadata = store.devices["LAB-01"][device_id]
    metadata["onboarded_at"] = "2026-01-01T00:00:00Z"
    path = store.directory / "laboratories" / "LAB-01" / "devices" / device_id / "device.json"
    from agent.storage.files import atomic_json
    atomic_json(path, metadata)
    snapshot(store, device_id, status="ONLINE", session="boot-b")
    assert login(client, admin).status_code == 303
    page = client.get(f"/computers/LAB-01/{device_id}").text
    assert "Total ON time" in page and "Total OFF time" in page
    assert "07h 00m 00s" in page  # two completed ON hours plus five ongoing hours
    assert "02h 00m 00s" in page
    assert "Unknown time" in page
    assert "not physical power measurements" in page
    assert 'aria-label="Information about Power event timeline"' in page
    assert 'id="tip-power-duration" role="tooltip"' in page
    assert "OFF · 02h 00m 00s" in page
    assert "ON · 05h 00m 00s · ongoing" in page
    assert page.count('class="power-metric ') == 3
    assert "Known time only" in page
    timeline = page.split('<ol class="timeline">', 1)[1]
    assert timeline.index("Startup") < timeline.index("OFF · 02h 00m 00s") < timeline.index("Shutdown")


def test_settings_and_login_use_theme_design_and_versioned_assets(dashboard):
    client, _, admin, _ = dashboard
    page = client.get("/login").text
    assert re.search(r"/assets/dashboard\.css\?v=[a-f0-9]{12}", page)
    assert 'class="password-toggle"' in page and "eye-open" in page and "eye-closed" in page
    assert "Show</button>" not in page
    assert login(client, admin).status_code == 303
    settings = client.get("/settings").text
    assert "settings-grid" in settings
    assert settings.index("Administrator Account") < settings.index("Network &amp; Domains")
    assert re.search(r"/assets/dashboard\.css\?v=[a-f0-9]{12}", settings)
    assert "https://admin-lab.cai-server.site" not in settings  # no pilot domain is silently populated


def test_dashboard_package_assets_exist_under_installed_package_root():
    from central_server.dashboard import ROOT, dashboard_asset_version
    assert (ROOT / "templates" / "base.html").is_file()
    assert (ROOT / "templates" / "node-enrollment-once.html").is_file()
    assert (ROOT / "static" / "dashboard.css").is_file()
    assert len(dashboard_asset_version()) == 12


def test_dashboard_package_assets_exist_under_installed_package_root():
    from central_server.dashboard import ROOT, dashboard_asset_version
    assert (ROOT / "templates" / "base.html").is_file()
    assert (ROOT / "templates" / "node-enrollment-once.html").is_file()
    assert (ROOT / "static" / "dashboard.css").is_file()
    assert len(dashboard_asset_version()) == 12


def test_refined_settings_and_timeline_styles_are_theme_aware_and_responsive():
    css = (Path(__file__).resolve().parents[1] / "central_server/dashboard_assets/static/dashboard.css").read_text()
    js = (Path(__file__).resolve().parents[1] / "central_server/dashboard_assets/static/dashboard.js").read_text()
    assert ".settings-grid{display:grid;grid-template-columns:repeat(2" in css
    assert "@media(max-width:1000px){.settings-grid{grid-template-columns:1fr}" in css
    assert ".password-toggle svg" in css and ".eye-closed" in css
    assert 'html[data-theme="dark"]{--power-on:' in css
    assert ".timeline-shutdown .timeline-marker" in css
    assert ".interval-unknown" in css
    assert "button.textContent = showing" not in js


def test_timestamp_tooltip_styles_support_pointer_keyboard_and_themes():
    assets = Path(__file__).resolve().parents[1] / "central_server/dashboard_assets/static"
    css = (assets / "dashboard.css").read_text()
    javascript = (assets / "dashboard.js").read_text()
    assert ".timestamp-help:not([data-dismissed=\"true\"]):hover" in css
    assert ".timestamp-help:not([data-dismissed=\"true\"]):focus-visible" in css
    assert '.timestamp-help[aria-expanded="true"]' in css
    assert "var(--surface)" in css and "var(--ink)" in css
    assert "button.addEventListener('click'" in javascript
    assert "event.key === 'Escape'" in javascript


def test_power_duration_styles_cover_light_dark_and_mobile_layouts():
    css = (Path(__file__).resolve().parents[1] / "central_server/dashboard_assets/static/dashboard.css").read_text()
    assert ".duration-bar-on" in css and ".duration-bar-off" in css
    assert 'html[data-theme="dark"] .duration-bar-on' in css
    assert 'html[data-theme="dark"] .duration-bar-off' in css
    assert "@media(max-width:520px)" in css and ".power-totals" in css
