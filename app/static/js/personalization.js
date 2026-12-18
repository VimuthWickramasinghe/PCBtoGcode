/**
 * Personalization Page:
 *   - Light Mode (default), Dark Mode, and Time-Scheduled switching
 *   - Separate Light & Dark theme color token editors with live Preview & Save
 *   - Save Presets + Export Preset (.json) + Import Preset (.json)
 */
const PersonalizationView = {
  prefs: {},

  async render(vp) {
    const container = vp || document.getElementById('app-viewport');
    if (!container) return;

    await App.loadTheme();
    const prefs = App.state.themePrefs || {};
    this.prefs = prefs;
    const defs = App.state.themeDefaults || {};
    const lt = Object.assign({}, defs.light || {}, prefs.light_overrides || {});
    const dk = Object.assign({}, defs.dark || {}, prefs.dark_overrides || {});
    const presets = prefs.presets || [];

    container.innerHTML = `
      <div class="page-container" style="max-width:960px;">
        <div class="page-header">
          <h1 class="page-h1">Personalize Appearance</h1>
          <p class="page-desc">Customize Light and Dark themes independently, configure automatic schedule switching, and share presets as JSON.</p>
        </div>

        <!-- Mode & Time Schedule -->
        <div class="card mb-4">
          <h3 style="margin:0 0 12px 0; font-size:15px; font-weight:600;">Active Theme Mode</h3>
          <div class="grid-3 mb-4">
            <button type="button" class="btn ${prefs.theme_mode === 'light' ? 'btn-primary' : 'btn-secondary'}" style="height:42px;" onclick="PersonalizationView.setMode('light')">
              <span data-icon="sun"></span><span>Light Mode (Default)</span>
            </button>
            <button type="button" class="btn ${prefs.theme_mode === 'dark' ? 'btn-primary' : 'btn-secondary'}" style="height:42px;" onclick="PersonalizationView.setMode('dark')">
              <span data-icon="moon"></span><span>Dark Mode</span>
            </button>
            <button type="button" class="btn ${prefs.theme_mode === 'auto_schedule' ? 'btn-primary' : 'btn-secondary'}" style="height:42px;" onclick="PersonalizationView.setMode('auto_schedule')">
              <span data-icon="clock"></span><span>Time Schedule</span>
            </button>
          </div>
          <div class="grid-2" style="max-width:440px;">
            <div class="field-group">
              <label class="field-label" for="sch-start">Dark Mode Starts (Hour 0-23)</label>
              <input id="sch-start" type="number" min="0" max="23" class="input mono" value="${prefs.schedule_dark_start ?? 19}">
            </div>
            <div class="field-group">
              <label class="field-label" for="sch-end">Light Mode Resumes (Hour 0-23)</label>
              <input id="sch-end" type="number" min="0" max="23" class="input mono" value="${prefs.schedule_dark_end ?? 7}">
            </div>
          </div>
          <div class="mt-3">
            <button type="button" class="btn btn-secondary btn-sm" onclick="PersonalizationView.saveSchedule()">Save Schedule Hours</button>
          </div>
        </div>

        <!-- Separate Light & Dark Editors -->
        <div class="grid-2 mb-4">
          <div class="card">
            <h3 style="margin:0 0 12px 0; font-size:15px; font-weight:600;">Light Theme Palette</h3>
            <div class="grid-2">
              <div class="field-group"><label class="field-label" for="lt-bg_canvas">Canvas</label><input id="lt-bg_canvas" type="color" class="input" style="padding:2px;" value="${lt.bg_canvas || '#ffffff'}"></div>
              <div class="field-group"><label class="field-label" for="lt-bg_sidebar">Sidebar</label><input id="lt-bg_sidebar" type="color" class="input" style="padding:2px;" value="${lt.bg_sidebar || '#f7f7f5'}"></div>
              <div class="field-group"><label class="field-label" for="lt-bg_surface">Cards</label><input id="lt-bg_surface" type="color" class="input" style="padding:2px;" value="${lt.bg_surface || '#ffffff'}"></div>
              <div class="field-group"><label class="field-label" for="lt-accent">Accent</label><input id="lt-accent" type="color" class="input" style="padding:2px;" value="${lt.accent || '#2383e2'}"></div>
            </div>
            <div style="display:flex; gap:8px; margin-top:14px;">
              <button type="button" class="btn btn-secondary btn-sm" onclick="PersonalizationView.previewTheme('light')">Preview</button>
              <button type="button" class="btn btn-primary btn-sm" onclick="PersonalizationView.saveThemeColors('light')">Save &amp; Apply Light</button>
              <button type="button" class="btn btn-ghost btn-sm" onclick="PersonalizationView.resetThemeColors('light')">Reset</button>
            </div>
          </div>

          <div class="card">
            <h3 style="margin:0 0 12px 0; font-size:15px; font-weight:600;">Dark Theme Palette</h3>
            <div class="grid-2">
              <div class="field-group"><label class="field-label" for="dk-bg_canvas">Canvas</label><input id="dk-bg_canvas" type="color" class="input" style="padding:2px;" value="${dk.bg_canvas || '#191919'}"></div>
              <div class="field-group"><label class="field-label" for="dk-bg_sidebar">Sidebar</label><input id="dk-bg_sidebar" type="color" class="input" style="padding:2px;" value="${dk.bg_sidebar || '#202020'}"></div>
              <div class="field-group"><label class="field-label" for="dk-bg_surface">Cards</label><input id="dk-bg_surface" type="color" class="input" style="padding:2px;" value="${dk.bg_surface || '#252525'}"></div>
              <div class="field-group"><label class="field-label" for="dk-accent">Accent</label><input id="dk-accent" type="color" class="input" style="padding:2px;" value="${dk.accent || '#3b95f5'}"></div>
            </div>
            <div style="display:flex; gap:8px; margin-top:14px;">
              <button type="button" class="btn btn-secondary btn-sm" onclick="PersonalizationView.previewTheme('dark')">Preview</button>
              <button type="button" class="btn btn-primary btn-sm" onclick="PersonalizationView.saveThemeColors('dark')">Save &amp; Apply Dark</button>
              <button type="button" class="btn btn-ghost btn-sm" onclick="PersonalizationView.resetThemeColors('dark')">Reset</button>
            </div>
          </div>
        </div>

        <!-- Presets + JSON Export / Import -->
        <div class="card">
          <h3 style="margin:0 0 12px 0; font-size:15px; font-weight:600;">Theme Presets (Save, Export &amp; Import JSON)</h3>
          <div style="display:flex; flex-wrap:wrap; gap:8px; margin-bottom:14px;">
            <input id="preset-name-input" type="text" class="input" style="flex:1 1 180px; max-width:260px;" placeholder="New preset name...">
            <button type="button" class="btn btn-primary" onclick="PersonalizationView.saveAsPreset()">Save Current as Preset</button>
            <button type="button" class="btn btn-secondary" onclick="PersonalizationView.exportPreset()">
              <span data-icon="download"></span><span>Export JSON</span>
            </button>
            <label class="btn btn-secondary" style="cursor:pointer;">
              <span data-icon="upload"></span><span>Import JSON</span>
              <input type="file" accept=".json" class="hidden" onchange="PersonalizationView.importPreset(event)">
            </label>
          </div>
          ${presets.length === 0 ? `<p class="field-hint">No saved presets yet.</p>` : `
            <div style="display:flex; flex-direction:column; gap:6px;">
              ${presets.map((p, idx) => `
                <div class="card-subtle" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; padding:8px 12px;">
                  <div><strong>${App.esc(p.name)}</strong> <span class="mono field-hint">(${App.esc(p.theme_mode)})</span></div>
                  <div style="display:flex; gap:6px;">
                    <button type="button" class="btn btn-secondary btn-sm" onclick="PersonalizationView.applyPreset(${idx})">Apply</button>
                    <button type="button" class="btn btn-ghost btn-sm" style="color:var(--danger-fg);" onclick="PersonalizationView.deletePreset(${idx})">Delete</button>
                  </div>
                </div>
              `).join('')}
            </div>
          `}
        </div>
      </div>
    `;
    App.hydrateIcons(container);
  },

  _collectOverrides(which) {
    const pfx = which === 'light' ? 'lt' : 'dk';
    return {
      bg_canvas: document.getElementById(`${pfx}-bg_canvas`).value,
      bg_sidebar: document.getElementById(`${pfx}-bg_sidebar`).value,
      bg_surface: document.getElementById(`${pfx}-bg_surface`).value,
      accent: document.getElementById(`${pfx}-accent`).value,
    };
  },

  async setMode(mode) {
    const res = await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ theme_mode: mode }),
    });
    const data = await res.json();
    App.applyTheme(data.theme);
    this.render();
  },

  async saveSchedule() {
    const start = parseInt(document.getElementById('sch-start').value, 10) || 19;
    const end = parseInt(document.getElementById('sch-end').value, 10) || 7;
    const res = await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schedule_dark_start: start, schedule_dark_end: end }),
    });
    const data = await res.json();
    App.applyTheme(data.theme);
    alert('Schedule saved.');
  },

  previewTheme(which) {
    const ov = this._collectOverrides(which);
    const base = Object.assign({}, App.state.themeDefaults[which] || {}, ov, { active_mode: which });
    App.applyTheme(base);
  },

  async saveThemeColors(which) {
    const payload = { theme_mode: which };
    payload[`${which}_overrides`] = this._collectOverrides(which);
    const res = await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    App.applyTheme(data.theme);
    this.render();
  },

  async resetThemeColors(which) {
    const payload = { theme_mode: which };
    payload[`${which}_overrides`] = {};
    const res = await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    App.applyTheme(data.theme);
    this.render();
  },

  async saveAsPreset() {
    const name = document.getElementById('preset-name-input').value.trim();
    if (!name) return alert('Please enter a preset name.');
    const presets = (this.prefs.presets || []).concat([{
      name,
      theme_mode: this.prefs.theme_mode || 'light',
      light_overrides: this._collectOverrides('light'),
      dark_overrides: this._collectOverrides('dark'),
    }]);
    await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ presets }),
    });
    this.render();
  },

  async applyPreset(idx) {
    const p = (this.prefs.presets || [])[idx];
    if (!p) return;
    const res = await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        theme_mode: p.theme_mode || 'light',
        light_overrides: p.light_overrides || {},
        dark_overrides: p.dark_overrides || {},
      }),
    });
    const data = await res.json();
    App.applyTheme(data.theme);
    this.render();
  },

  async deletePreset(idx) {
    const presets = [...(this.prefs.presets || [])];
    presets.splice(idx, 1);
    await fetch('/api/theme/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ presets }),
    });
    this.render();
  },

  async exportPreset() {
    const res = await fetch('/api/theme');
    const data = await res.json();
    const blob = new Blob([JSON.stringify(data.prefs, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `pcbtogcode_theme_preset_${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(url);
  },

  importPreset(event) {
    const file = event.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async (e) => {
      try {
        const parsed = JSON.parse(e.target.result);
        await fetch('/api/theme/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(parsed),
        });
        await App.loadTheme();
        this.render();
      } catch (err) {
        alert('Invalid preset JSON: ' + err.message);
      }
    };
    reader.readAsText(file);
  },
};

