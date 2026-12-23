(() => {
  const root = document.documentElement;
  const formatTimestamp = (value) => {
    if (!value) return '—';
    const instant = new Date(value);
    if (Number.isNaN(instant.getTime())) return '—';
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: root.dataset.zone || 'Asia/Kolkata',
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
    }).formatToParts(instant);
    const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
    return `${values.day}/${values.month}/${values.year} ${values.hour}:${values.minute}:${values.second}`;
  };
  const themeButton = document.getElementById('theme-button');
  try { root.dataset.theme = localStorage.getItem('lab-monitor-theme') === 'dark' ? 'dark' : 'light'; } catch (_) {}
  themeButton?.addEventListener('click', () => { root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark'; try { localStorage.setItem('lab-monitor-theme', root.dataset.theme); } catch (_) {} });
  document.querySelectorAll('.password-toggle').forEach(button => {
    button.addEventListener('click', () => {
      const input = button.closest('.password-control')?.querySelector('input');
      if (!input) return;
      const showing = input.type === 'password';
      input.type = showing ? 'text' : 'password';
      button.textContent = showing ? 'Hide' : 'Show';
      button.setAttribute('aria-pressed', String(showing));
      button.setAttribute('aria-label', `${showing ? 'Hide' : 'Show'} ${input.labels?.[0]?.textContent || 'password'}`);
    });
  });
  document.querySelectorAll('.settings-form,.migration-action').forEach(form => {
    form.addEventListener('submit', () => {
      if (form.dataset.submitting === 'true') return;
      form.dataset.submitting = 'true';
      form.setAttribute('aria-busy', 'true');
      const submit = form.querySelector('button[type="submit"]');
      if (submit) { submit.disabled = true; submit.dataset.originalText = submit.textContent; submit.textContent = 'Saving…'; }
    });
  });
  const timestampHints = [...document.querySelectorAll('.timestamp-help')];
  function placeTimestampHint(button) {
    const tooltip = document.getElementById(button.getAttribute('aria-describedby'));
    if (!tooltip) return;
    const rect = button.getBoundingClientRect();
    const width = tooltip.offsetWidth;
    const left = Math.max(12, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 12));
    tooltip.style.left = `${left}px`;
    const above = rect.top - tooltip.offsetHeight - 7;
    tooltip.style.top = `${above >= 8 ? above : Math.min(rect.bottom + 7, window.innerHeight - tooltip.offsetHeight - 12)}px`;
  }
  function closeTimestampHints(except) {
    timestampHints.forEach(button => {
      if (button !== except) button.setAttribute('aria-expanded', 'false');
    });
  }
  timestampHints.forEach(button => {
    button.addEventListener('pointerenter', () => { delete button.dataset.dismissed; placeTimestampHint(button); });
    button.addEventListener('focus', () => { delete button.dataset.dismissed; placeTimestampHint(button); });
    button.addEventListener('click', () => {
      delete button.dataset.dismissed;
      const opening = button.getAttribute('aria-expanded') !== 'true';
      closeTimestampHints(button);
      button.setAttribute('aria-expanded', String(opening));
      if (opening) placeTimestampHint(button);
    });
  });
  document.addEventListener('click', event => {
    if (!event.target.closest('.timestamp-heading')) closeTimestampHints();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      closeTimestampHints();
      if (document.activeElement?.classList.contains('timestamp-help')) {
        document.activeElement.dataset.dismissed = 'true';
        document.activeElement.blur();
      }
    }
  });
  window.addEventListener('resize', () => timestampHints.forEach(placeTimestampHint));
  window.addEventListener('scroll', () => timestampHints.forEach(placeTimestampHint), true);
  const refreshButton = document.getElementById('refresh-button');
  const warning = document.getElementById('connection-warning');
  const last = document.getElementById('last-refresh');
  let pending = false;
  async function refresh() {
    if (pending) return;
    pending = true;
    refreshButton && (refreshButton.disabled = true);
    try {
      const response = await fetch('/dashboard/refresh', {credentials:'same-origin', cache:'no-store'});
      if (response.status === 401) { window.location.assign('/login'); return; }
      if (!response.ok) throw new Error('refresh failed');
      const data = await response.json();
      if (data.catalog_revision && root.dataset.catalogRevision && data.catalog_revision !== root.dataset.catalogRevision) {
        window.location.reload();
        return;
      }
      document.querySelectorAll('[data-summary]').forEach(el => { const value = data.summary[el.dataset.summary]; if (value !== undefined) el.textContent = String(value); });
      const devices = new Map(data.devices.map(item => [item.device_id, item]));
      document.querySelectorAll('[data-device]').forEach(el => { const item = devices.get(el.dataset.device); if (!item) return; el.dataset.status = item.status; el.textContent = item.status; });
      document.querySelectorAll('[data-device-heartbeat]').forEach(el => { const item = devices.get(el.dataset.deviceHeartbeat); if (item) el.textContent = formatTimestamp(item.last_heartbeat_received_at); });
      const labs = new Map(data.laboratories.map(item => [item.laboratory_id, item]));
      document.querySelectorAll('[data-node]').forEach(el => { const item = labs.get(el.dataset.node); if (!item) return; el.dataset.status = item.node_status; el.textContent = item.node_status; });
      document.querySelectorAll('[data-node-heartbeat]').forEach(el => { const item = labs.get(el.dataset.nodeHeartbeat); if (item) el.textContent = formatTimestamp(item.last_node_heartbeat_at); });
      document.querySelectorAll('[data-lab-count]').forEach(el => { el.textContent = String(data.devices.filter(item => item.laboratory_id === el.dataset.labCount && item.status === el.dataset.countStatus).length); });
      if (last) last.textContent = formatTimestamp(data.refreshed_at);
      if (warning) warning.hidden = true;
    } catch (_) { if (warning) warning.hidden = false; }
    finally { pending = false; refreshButton && (refreshButton.disabled = false); }
  }
  refreshButton?.addEventListener('click', refresh);
  if (refreshButton) { refresh(); window.setInterval(refresh, 15000); }
})();
