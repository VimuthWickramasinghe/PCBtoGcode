/**
 * Account Configuration & System Backup Pages
 */
const AccountBackupView = {
  async renderAccount(vp) {
    const res = await fetch('/api/account');
    const data = await res.json();
    const acc = data.account || {};

    vp.innerHTML = `
      <div class="page-container" style="max-width:760px;">
        <div class="page-header">
          <h1 class="page-h1">Account &amp; Database Configuration</h1>
          <p class="page-desc">Configure workshop identity, default currency/country (used automatically during Order creation), and MongoDB / bucket endpoints.</p>
        </div>

        <div class="card">
          <div class="grid-2">
            <div class="field-group"><label class="field-label" for="acc-op">Operator Name</label><input id="acc-op" class="input" value="${App.esc(acc.operator_name || '')}"></div>
            <div class="field-group"><label class="field-label" for="acc-ws">Workshop Name</label><input id="acc-ws" class="input" value="${App.esc(acc.workshop_name || '')}"></div>
            <div class="field-group"><label class="field-label" for="acc-country">Workshop Country</label><input id="acc-country" class="input" value="${App.esc(acc.country || 'Sri Lanka')}"></div>
            <div class="field-group">
              <label class="field-label" for="acc-curr">Active Currency</label>
              <select id="acc-curr" class="select mono">
                ${['LKR', 'USD', 'EUR', 'GBP', 'INR'].map(c => `<option value="${c}" ${(acc.default_currency || 'LKR') === c ? 'selected' : ''}>${c}</option>`).join('')}
              </select>
            </div>
            <div class="field-group"><label class="field-label" for="acc-ecad">Default ECAD Tool</label><input id="acc-ecad" class="input" value="${App.esc(acc.default_ecad_tool || 'KiCad')}"></div>
            <div class="field-group"><label class="field-label" for="acc-fab">Default Fabrication Method</label><input id="acc-fab" class="input" value="${App.esc(acc.default_fabrication_method || 'CNC Milling')}"></div>
            <div class="field-group" style="grid-column:span 2;"><label class="field-label" for="acc-mongo">MongoDB URI (or LocalDocDB)</label><input id="acc-mongo" class="input mono" value="${App.esc(acc.mongo_uri || 'local://storage/data')}"></div>
          </div>
          <div class="card-subtle mt-4 mono field-hint">
            Active Database Engine: <strong>${App.esc(acc.active_db_backend || 'LocalDocDB')}</strong> &middot; Bucket Store: <strong>${App.esc(acc.bucket_backend || 'local://storage/buckets')}</strong>
          </div>
          <div style="display:flex; justify-content:flex-end; margin-top:16px;">
            <button type="button" class="btn btn-primary" onclick="AccountBackupView.saveAccount()">Save Account Config</button>
          </div>
        </div>
      </div>
    `;
  },

  async saveAccount() {
    const payload = {
      operator_name: document.getElementById('acc-op').value,
      workshop_name: document.getElementById('acc-ws').value,
      country: document.getElementById('acc-country').value,
      default_currency: document.getElementById('acc-curr').value,
      default_ecad_tool: document.getElementById('acc-ecad').value,
      default_fabrication_method: document.getElementById('acc-fab').value,
      mongo_uri: document.getElementById('acc-mongo').value,
    };
    await fetch('/api/account/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    alert('Account settings saved.');
  },

  async renderBackup(vp) {
    const res = await fetch('/api/backup/status');
    const st = await res.json();
    const kb = ((st.storage_bytes || 0) / 1024).toFixed(1);

    vp.innerHTML = `
      <div class="page-container" style="max-width:860px;">
        <div class="page-header">
          <h1 class="page-h1">System Backup &amp; Database Export</h1>
          <p class="page-desc">Export MongoDB-compatible JSON collections or download a full archive of database collections and local bucket packages.</p>
        </div>

        <div class="grid-5 mb-4">
          <div class="card"><div class="field-label">Orders Stored</div><div class="mono" style="font-size:24px; font-weight:700; margin-top:4px;">${st.orders_count}</div></div>
          <div class="card"><div class="field-label">Jobs Stored</div><div class="mono" style="font-size:24px; font-weight:700; margin-top:4px;">${st.jobs_count}</div></div>
          <div class="card"><div class="field-label">CNC Machines</div><div class="mono" style="font-size:24px; font-weight:700; margin-top:4px;">${st.machines_count ?? 1}</div></div>
          <div class="card"><div class="field-label">Config Backups</div><div class="mono" style="font-size:24px; font-weight:700; margin-top:4px;">${st.machine_backups_count ?? 0}</div></div>
          <div class="card"><div class="field-label">Storage Size</div><div class="mono" style="font-size:24px; font-weight:700; margin-top:4px;">${kb} KB</div></div>
        </div>

        <div class="card mb-4">
          <h3 style="margin:0 0 8px 0; font-size:15px; font-weight:600;">Full System Archive (.zip)</h3>
          <p class="field-hint mb-4">Bundles all JSON collections (<code>storage/data</code>) plus uploaded Gerbers, machine config backups (<code>storage/buckets/machine_configs</code>), thumbnails, and generated G-code packages (<code>storage/buckets</code>).</p>
          <a href="/api/backup/export" class="btn btn-primary">
            <span data-icon="download"></span><span>Download Full System Backup (.zip)</span>
          </a>
        </div>

        <div class="card">
          <h3 style="margin:0 0 12px 0; font-size:15px; font-weight:600;">Export Individual Mongo-Compatible Collections (.json)</h3>
          <div style="display:flex; flex-wrap:wrap; gap:8px;">
            <a href="/api/backup/collection/orders" class="btn btn-secondary btn-sm">orders.json</a>
            <a href="/api/backup/collection/jobs" class="btn btn-secondary btn-sm">jobs.json</a>
            <a href="/api/backup/collection/machines" class="btn btn-secondary btn-sm">machines.json</a>
            <a href="/api/backup/collection/tools" class="btn btn-secondary btn-sm">tools.json</a>
            <a href="/api/backup/collection/process_plans" class="btn btn-secondary btn-sm">process_plans.json</a>
            <a href="/api/backup/collection/routines" class="btn btn-secondary btn-sm">routines.json</a>
            <a href="/api/backup/collection/quotation_config" class="btn btn-secondary btn-sm">quotation_config.json</a>
            <a href="/api/backup/collection/themes" class="btn btn-secondary btn-sm">themes.json</a>
            <a href="/api/backup/collection/account" class="btn btn-secondary btn-sm">account.json</a>
          </div>
        </div>
      </div>
    `;
    App.hydrateIcons(vp);
  },
};
