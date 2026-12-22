(() => {
  const root = document.documentElement;
  const themeButton = document.getElementById('theme-button');
  try { root.dataset.theme = localStorage.getItem('lab-monitor-theme') === 'dark' ? 'dark' : 'light'; } catch (_) {}
  themeButton?.addEventListener('click', () => { root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark'; try { localStorage.setItem('lab-monitor-theme', root.dataset.theme); } catch (_) {} });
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
      const labs = new Map(data.laboratories.map(item => [item.laboratory_id, item]));
      document.querySelectorAll('[data-node]').forEach(el => { const item = labs.get(el.dataset.node); if (!item) return; el.dataset.status = item.node_status; el.textContent = item.node_status; });
      document.querySelectorAll('[data-lab-count]').forEach(el => { el.textContent = String(data.devices.filter(item => item.laboratory_id === el.dataset.labCount && item.status === el.dataset.countStatus).length); });
      if (last) last.textContent = new Intl.DateTimeFormat(undefined, {timeZone:root.dataset.zone || 'Asia/Kolkata',hour:'numeric',minute:'2-digit',second:'2-digit'}).format(new Date(data.refreshed_at));
      if (warning) warning.hidden = true;
    } catch (_) { if (warning) warning.hidden = false; }
    finally { pending = false; refreshButton && (refreshButton.disabled = false); }
  }
  refreshButton?.addEventListener('click', refresh);
  if (refreshButton) { refresh(); window.setInterval(refresh, 15000); }
})();
