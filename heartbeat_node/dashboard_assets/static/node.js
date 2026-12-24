(() => {
  const root = document.documentElement;
  try { root.dataset.theme = localStorage.getItem('lab-monitor-theme') === 'dark' ? 'dark' : 'light'; } catch (_) {}
  document.getElementById('theme-button')?.addEventListener('click', () => {
    root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('lab-monitor-theme', root.dataset.theme); } catch (_) {}
  });
  document.querySelector('.password-toggle')?.addEventListener('click', (event) => {
    const button = event.currentTarget;
    const input = document.getElementById('node-password');
    if (!input) return;
    const visible = input.type === 'password';
    input.type = visible ? 'text' : 'password';
    button.setAttribute('aria-pressed', String(visible));
    button.setAttribute('aria-label', visible ? 'Hide password' : 'Show password');
  });
  const button = document.getElementById('refresh-button');
  const warning = document.getElementById('connection-warning');
  const last = document.getElementById('last-refresh');
  function stamp(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    const parts = new Intl.DateTimeFormat('en-GB', {timeZone: root.dataset.zone || 'Asia/Kolkata', day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(date);
    const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
    return `${values.day}/${values.month}/${values.year} ${values.hour}:${values.minute}:${values.second}`;
  }
  let busy = false;
  async function refresh() {
    if (busy) return;
    busy = true;
    if (button) button.disabled = true;
    try {
      const base = new URL('./', document.querySelector('.brand').href);
      const response = await fetch(new URL('refresh', base), {credentials: 'same-origin', cache: 'no-store'});
      if (response.status === 401) { window.location.assign(new URL('login', base)); return; }
      if (!response.ok) throw new Error('refresh failed');
      const data = await response.json();
      const info = data.overview;
      document.querySelectorAll('[data-summary]').forEach(el => { if (el.dataset.summary === 'registered') el.textContent = String(info.registered); });
      document.querySelectorAll('[data-count]').forEach(el => { el.textContent = String(info.counts[el.dataset.count] ?? 0); });
      document.querySelector('[data-pending]') && (document.querySelector('[data-pending]').textContent = String(info.pending));
      document.querySelector('[data-forwarded]') && (document.querySelector('[data-forwarded]').textContent = String(info.forwarded));
      document.querySelector('[data-central-state]') && (document.querySelector('[data-central-state]').textContent = data.diagnostics.central_state);
      const devices = new Map(info.devices.map(item => [item.device_id, item]));
      document.querySelectorAll('[data-device]').forEach(el => { const item = devices.get(el.dataset.device); if (item) { el.dataset.status = item.status; el.textContent = item.status; } });
      document.querySelectorAll('[data-device-heartbeat]').forEach(el => { const item = devices.get(el.dataset.deviceHeartbeat); if (item) el.textContent = stamp(item.last_heartbeat_received_at); });
      if (last) last.textContent = stamp(data.refreshed_at);
      if (warning) warning.hidden = true;
    } catch (_) { if (warning) warning.hidden = false; }
    finally { busy = false; if (button) button.disabled = false; }
  }
  button?.addEventListener('click', refresh);
  if (button) { refresh(); window.setInterval(refresh, 15000); }
})();
