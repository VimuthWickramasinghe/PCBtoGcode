/**
 * Tooling Library, Per-Machine Tool Assignment, Plan Processors (CNC Milling Order),
 * and Custom Dispatch Routines Builder.
 */
window.ToolingView = {
  activeTab: 'tools', // 'tools' | 'plans' | 'routines'
  selectedMachineId: '',
  selectedPlanId: '',
  editingPlanDraft: null,
  selectedRoutineId: '',
  editingRoutineDraft: null,
  toolFilterCat: 'all',
  toolSearch: '',
  _helpRegistered: false,

  _numVal(id, fallback) {
    const raw = document.getElementById(id)?.value;
    if (raw === undefined || raw === null || String(raw).trim() === '') return fallback;
    const n = Number(raw);
    return Number.isFinite(n) ? n : fallback;
  },

  async _postJson(url, payload) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    const txt = await res.text();
    let out = null;
    try {
      out = txt ? JSON.parse(txt) : {};
    } catch (e) {
      throw new Error(`Server returned HTTP ${res.status} (non-JSON). If you updated KiBlocks, restart the web server.`);
    }
    if (!res.ok || !out?.success) {
      const msg = out?.error || `Request failed with HTTP ${res.status}`;
      throw new Error(res.status === 404 ? `${msg} — restart ./pcb_run.sh webapp to load updated backend routes.` : msg);
    }
    return out;
  },

  _labelWithHelp(forId, text, helpKey) {
    return `
      <span class="field-label-row">
        <label class="field-label" for="${forId}">${text}</label>
        <button type="button" class="info-tip-btn" data-help-key="${helpKey}" aria-label="Explain ${App.esc(text)}">
          <span data-icon="info"></span>
        </button>
      </span>
    `;
  },

  _ensureHelpRegistered() {
    if (this._helpRegistered || typeof App.registerHelpItems !== 'function') return;
    this._helpRegistered = true;

    const svgCutParams = `
      <svg viewBox="0 0 264 118" xmlns="http://www.w3.org/2000/svg">
        <rect x="14" y="64" width="236" height="30" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1.3"/>
        <rect x="14" y="58" width="236" height="6" fill="var(--warn-fg)" opacity="0.75"/>
        <polygon points="88,18 106,18 97,64" fill="var(--text-primary)"/>
        <rect x="92" y="6" width="10" height="12" fill="var(--border-strong)"/>
        <path d="M97 64 L166 64" stroke="var(--accent)" stroke-width="2" stroke-dasharray="4 2"/>
        <line x1="166" y1="58" x2="166" y2="68" stroke="var(--ok-fg)" stroke-width="1.5"/>
        <text x="145" y="25" font-size="9" font-weight="700" fill="var(--text-primary)">Tip Diameter &amp; V-Angle</text>
        <text x="145" y="38" font-size="8.5" fill="var(--text-secondary)">Stepover = track spacing fraction</text>
        <text x="166" y="52" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--ok-fg)">Cut Depth (-Z)</text>
        <text x="132" y="84" text-anchor="middle" font-size="8.5" font-weight="600" fill="var(--warn-fg)">Copper + FR-4 Substrate</text>
      </svg>`;

    const svgPlanOrder = `
      <svg viewBox="0 0 264 102" xmlns="http://www.w3.org/2000/svg">
        <rect x="10" y="12" width="54" height="32" rx="4" fill="var(--bg-surface)" stroke="var(--accent)" stroke-width="1.4"/>
        <text x="37" y="31" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--text-primary)">1. Align</text>
        <path d="M66 28 L76 28" stroke="var(--text-muted)" stroke-width="1.6"/>
        <rect x="78" y="12" width="54" height="32" rx="4" fill="var(--bg-surface)" stroke="var(--accent)" stroke-width="1.4"/>
        <text x="105" y="31" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--text-primary)">2. Drill</text>
        <path d="M134 28 L144 28" stroke="var(--text-muted)" stroke-width="1.6"/>
        <rect x="146" y="12" width="54" height="32" rx="4" fill="var(--ok-bg)" stroke="var(--ok-fg)" stroke-width="1.4"/>
        <text x="173" y="31" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--ok-fg)">3. Copper</text>
        <path d="M202 28 L212 28" stroke="var(--text-muted)" stroke-width="1.6"/>
        <rect x="214" y="12" width="42" height="32" rx="4" fill="var(--bg-surface)" stroke="var(--warn-fg)" stroke-width="1.4"/>
        <text x="235" y="31" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--warn-fg)">4. Cut</text>
        <text x="132" y="68" text-anchor="middle" font-size="9" font-weight="600" fill="var(--text-secondary)">Reorder stages or turn unused steps Off.</text>
        <text x="132" y="83" text-anchor="middle" font-size="8.5" fill="var(--text-muted)">Dispatch &amp; G-code files follow this exact order.</text>
      </svg>`;

    App.registerHelpItems({
      tl_dia: { title: 'Tool Diameter (mm)', descHtml: 'Physical cutting width of the endmill, drill bit, or V-bit tip (e.g. <code>0.2</code> mm for trace V-bit, <code>1.0</code> mm for bulk clearing or cutouts).', diagramSvg: svgCutParams },
      tl_depth: { title: 'Cut Depth (-mm)', descHtml: 'Negative Z depth from copper surface (<code>Z=0</code>). Typical values: <code>-0.04</code> mm for copper isolation, <code>-0.06</code> mm for solder mask, <code>-2.0</code> to <code>-2.5</code> mm for through-holes/cutouts with a sacrificial spoilboard (bounded by Machine Settings Max Drill Depth).', diagramSvg: svgCutParams },
      tl_feed: { title: 'XY Feed Rate (mm/min)', descHtml: 'Horizontal speed while cutting. Slower feeds prevent fragile <code>0.2 mm</code> V-bits from snapping; larger clearing endmills can run faster (<code>450</code>+ mm/min).' },
      tl_plunge: { title: 'Z Plunge Rate (mm/min)', descHtml: 'Downward entry speed when lowering the bit into copper or FR-4 fiberglass (typically <code>60–120</code> mm/min).' },
      tl_rpm: { title: 'Spindle Speed (RPM)', descHtml: 'Rotational speed command (<code>M3 S...</code>). Automatically capped to the assigned machine\'s Max Spindle RPM safety limit.' },
      tl_stepover: { title: 'Stepover Ratio (0.1–0.95)', descHtml: 'Fraction of the tool diameter overlapped between adjacent clearing or isolation passes (<code>0.55</code> removes ridges cleanly without leaving copper slivers).' },
      tl_passes: { title: 'Depth / Offset Passes', descHtml: 'Number of side isolation passes (isolation V-bit) or depth increments (slot/cutout endmill).' },
      tl_peck: { title: 'Peck Step (mm)', descHtml: 'Vertical depth cut per peck retraction cycle when drilling holes (e.g. <code>0.4</code> mm clears fiberglass dust without overheating bits).' },
      tl_assign: { title: 'Machine Tool Assignments', descHtml: 'Select which physical tools from your Tool Library belong to each CNC machine. Different machines keep completely separate speeds, feeds, and bit sizes.' },
      pl_order: { title: 'Plan Processor & Milling Sequence Order', descHtml: 'Defines the exact order KiBlocks executes CNC milling stages (e.g. Drills before Copper vs. Copper before Drills) and injects optional <code>M0</code> pauses or custom G-code headers/footers.', diagramSvg: svgPlanOrder },
      pl_hooks: { title: 'Post-Processor Header & Footer G-Code', descHtml: 'Custom controller commands injected automatically at the top (after <code>G21 G90</code>) or bottom (before <code>M2</code>) of every generated program (e.g. vacuum relay <code>M8/M9</code>).' },
      rt_builder: { title: 'Custom Dispatch Routine', descHtml: 'Reusable mini-program (e.g. spindle warmup, fixture probe, datum verification) shown as a one-click button inside the Dispatch View for selected machines.' },
    });
  },

  async render(vp, forcedTab = null, focusMachineId = null) {
    this._ensureHelpRegistered();
    if (forcedTab) this.activeTab = forcedTab;
    await App.loadTooling();
    if (focusMachineId) this.selectedMachineId = focusMachineId;
    this._syncSelections();
    this._renderPage(vp);
  },

  _data() {
    return App.state.tooling || { tools: [], plans: [], routines: [], machines: App.state.machines || [], categories: {}, roles: [], stage_catalog: [], routine_step_types: [] };
  },

  _syncSelections() {
    const d = this._data();
    const machines = d.machines?.length ? d.machines : (App.state.machines || []);
    if (!this.selectedMachineId || !machines.some(m => (m.machine_id || m._id) === this.selectedMachineId)) {
      this.selectedMachineId = App.state.defaultMachineId || machines[0]?.machine_id || '';
    }
    const plans = d.plans || [];
    if (!this.selectedPlanId || !plans.some(p => (p.plan_id || p._id) === this.selectedPlanId)) {
      this.selectedPlanId = d.default_plan_id || plans[0]?.plan_id || '';
    }
    const curPlan = plans.find(p => (p.plan_id || p._id) === this.selectedPlanId) || plans[0];
    if (curPlan && (!this.editingPlanDraft || this.editingPlanDraft.plan_id !== curPlan.plan_id)) {
      this.editingPlanDraft = JSON.parse(JSON.stringify(curPlan));
    }
    const routines = d.routines || [];
    if (!this.selectedRoutineId || !routines.some(r => (r.routine_id || r._id) === this.selectedRoutineId)) {
      this.selectedRoutineId = routines[0]?.routine_id || '';
    }
    const curRoutine = routines.find(r => (r.routine_id || r._id) === this.selectedRoutineId);
    if (curRoutine && (!this.editingRoutineDraft || this.editingRoutineDraft.routine_id !== curRoutine.routine_id)) {
      this.editingRoutineDraft = JSON.parse(JSON.stringify(curRoutine));
    }
  },

  _renderPage(vp) {
    const d = this._data();
    const tools = d.tools || [];
    const plans = d.plans || [];
    const routines = d.routines || [];

    vp.innerHTML = `
      <div class="page-container">
        <div class="job-console-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <span class="mode-badge mode-badge-job" style="margin-bottom:4px;">Job Processing · CAM Tooling &amp; Plans</span>
            <h1 class="page-h1">Tooling, Plan Processors &amp; Routines</h1>
            <p class="page-desc">Configure CNC cutting tools per machine, customize stage execution order (Plan Processors), and build custom Dispatch routines.</p>
          </div>
          <div class="segmented" style="background:rgba(7,11,20,0.75); border-color:rgba(34,211,238,0.32);" role="tablist" aria-label="Tooling and Process Tabs">
            <button type="button" class="seg-btn ${this.activeTab === 'tools' ? 'active' : ''}" onclick="ToolingView.switchTab('tools')">Tools (${tools.length})</button>
            <button type="button" class="seg-btn ${this.activeTab === 'plans' ? 'active' : ''}" onclick="ToolingView.switchTab('plans')">Plans (${plans.length})</button>
            <button type="button" class="seg-btn ${this.activeTab === 'routines' ? 'active' : ''}" onclick="ToolingView.switchTab('routines')">Routines (${routines.length})</button>
          </div>
        </div>

        <div id="tooling-tab-body">
          ${this.activeTab === 'tools' ? this._renderToolsTab() : (this.activeTab === 'plans' ? this._renderPlansTab() : this._renderRoutinesTab())}
        </div>
      </div>
    `;
    App.hydrateIcons(vp);
  },

  switchTab(tab) {
    this.activeTab = tab;
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'tooling') this._renderPage(vp);
  },

  // ── TAB 1: TOOL LIBRARY & PER-MACHINE TOOL ASSIGNMENT ──
  _sortedToolsForRole(tools, role) {
    const matchOrder = (t) => {
      if (t.category === role) return 0;
      if (role === 'clearing' && (t.category === 'mask_clear' || t.category === 'slot_milling')) return 1;
      if (role === 'slot_milling' && (t.category === 'cutout' || t.category === 'clearing')) return 1;
      if (role === 'cutout' && t.category === 'slot_milling') return 1;
      if (role === 'isolation' && t.category === 'engraving') return 1;
      return 2;
    };
    return [...tools].sort((a, b) => matchOrder(a) - matchOrder(b) || (a.tool_dia_mm - b.tool_dia_mm));
  },

  setToolFilter(cat) {
    this.toolFilterCat = cat || 'all';
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'tooling') this._renderPage(vp);
  },

  setToolSearch(val) {
    this.toolSearch = String(val || '');
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'tooling') {
      const el = document.getElementById('tl-library-grid');
      if (el) {
        el.innerHTML = this._renderToolCardsHtml();
        App.hydrateIcons(el);
      }
    }
  },

  _filteredTools() {
    const d = this._data();
    const tools = d.tools || [];
    const q = (this.toolSearch || '').trim().toLowerCase();
    return tools.filter(t => {
      if (this.toolFilterCat !== 'all' && t.category !== this.toolFilterCat) return false;
      if (q) {
        const hay = `${t.tool_id || ''} ${t.name || ''} ${t.category || ''} ${t.notes || ''} ${t.tool_dia_mm}mm`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  },

  _renderToolCardsHtml() {
    const d = this._data();
    const allTools = d.tools || [];
    const tools = this._filteredTools();
    const machines = App.state.machines?.length ? App.state.machines : (d.machines || []);
    const cats = d.categories || {};
    if (!tools.length) {
      return `<div class="card" style="grid-column:1/-1; text-align:center; padding:26px;"><div class="field-hint">No tools match this filter. Click <strong>All</strong> or add a custom tool.</div></div>`;
    }
    return tools.map(t => {
      const tid = t.tool_id || t._id;
      const catLbl = cats[t.category]?.label || t.category;
      const usedBy = machines.filter(mc => {
        const eq = Array.isArray(mc.equipped_tool_ids) ? mc.equipped_tool_ids : [];
        const pins = Object.entries(mc.assigned_tools || {})
          .filter(([k, v]) => k !== 'extra_tool_ids' && v && v !== 'auto')
          .map(([, v]) => v);
        return eq.includes(tid) || pins.includes(tid);
      }).map(mc => mc.name);
      return `
        <div class="card" style="display:flex; flex-direction:column; gap:10px;">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
            <div style="display:flex; align-items:flex-start; gap:10px; min-width:0;">
              ${typeof Icons !== 'undefined' && Icons.toolBitSvg ? Icons.toolBitSvg(t, { size: 'thumb' }) : ''}
              <div style="min-width:0;">
                <div style="font-size:15px; font-weight:700;">${App.esc(t.name)}</div>
                <div class="field-hint mono">${App.esc(tid)} &middot; ${App.esc(catLbl)}</div>
              </div>
            </div>
            <span class="pill pill-design_verified mono" style="flex-shrink:0;">${t.tool_dia_mm} mm${t.v_angle_deg ? ` / ${t.v_angle_deg}&deg;` : ''}</span>
          </div>
          <div class="card-subtle" style="padding:8px 12px; display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:8px; font-size:12px;">
            <div><div class="field-hint">Depth</div><div class="mono" style="font-weight:600;">${t.cut_depth_mm} mm</div></div>
            <div><div class="field-hint">Feed / Plunge</div><div class="mono" style="font-weight:600;">${t.feed_rate_mm_min} / ${t.plunge_rate_mm_min}</div></div>
            <div><div class="field-hint">RPM &middot; Passes</div><div class="mono" style="font-weight:600;">${t.spindle_rpm} &middot; ${t.passes}x</div></div>
          </div>
          ${usedBy.length ? `<div class="field-hint">Equipped on: <strong>${usedBy.map(n => App.esc(n)).join(', ')}</strong></div>` : '<div class="field-hint">Not ticked on any CNC machine yet</div>'}
          ${t.notes ? `<div class="field-hint">${App.esc(t.notes)}</div>` : ''}
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding-top:8px; border-top:1px solid var(--border-hairline);">
            <div style="display:flex; gap:6px;">
              <button type="button" class="btn btn-secondary btn-sm" onclick="ToolingView.openToolModal('${App.esc(tid)}', false)"><span data-icon="edit"></span><span>Edit</span></button>
              <button type="button" class="btn btn-secondary btn-sm" onclick="ToolingView.openToolModal('${App.esc(tid)}', true)"><span data-icon="copy"></span><span>Clone</span></button>
            </div>
            <button type="button" class="btn btn-danger btn-sm" ${allTools.length <= 1 ? 'disabled' : ''} onclick="ToolingView.deleteTool('${App.esc(tid)}')"><span data-icon="trash"></span><span>Delete</span></button>
          </div>
        </div>
      `;
    }).join('');
  },

  _renderToolsTab() {
    const d = this._data();
    const tools = d.tools || [];
    const machines = App.state.machines?.length ? App.state.machines : (d.machines || []);
    const cats = d.categories || {};
    const countsByCat = {};
    tools.forEach(t => { countsByCat[t.category] = (countsByCat[t.category] || 0) + 1; });
    const defM = machines.find(x => x.is_default) || machines[0];
    const eqCount = defM ? (Array.isArray(defM.equipped_tool_ids) ? defM.equipped_tool_ids.length : tools.length) : 0;

    return `
      <div class="callout callout-info mb-6" style="display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;">
        <div style="display:flex; align-items:center; gap:10px;">
          <span data-icon="info"></span>
          <span>
            <strong>Machine Tool Racks &amp; Smart Selection live in Machines &amp; Controllers.</strong>
            Tick (<span class="mono">&check;</span>) any number of V-bits, endmills, and drill diameters on each CNC machine — KiBlocks automatically picks the optimal bit per PCB hole diameter and board density.
            ${defM ? `<span class="mono">(${App.esc(defM.name)}: ${eqCount} bits ticked)</span>` : ''}
          </span>
        </div>
        <button type="button" class="btn btn-secondary btn-sm" onclick="ToolingView.openMachineToolRack('${App.esc(defM?.machine_id || defM?._id || '')}')">
          <span data-icon="cpu"></span><span>Configure Machine Tools</span>
        </button>
      </div>

      <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:10px; flex-wrap:wrap;">
        <div>
          <h3 style="margin:0; font-size:16px; font-weight:700;">Tool Library (${tools.length})</h3>
          <p class="field-hint">Default &amp; custom V-bits, flat endmills, slot cutters, corn cutout endmills, and carbide drill bits.</p>
        </div>
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
          <input id="tl-tool-search" class="input" style="width:200px; height:32px;" placeholder="Search bit or size..." value="${App.esc(this.toolSearch || '')}" oninput="ToolingView.setToolSearch(this.value)">
          <button type="button" class="btn btn-secondary btn-sm" onclick="ToolingView.restoreDefaultTools()" title="Restore any missing starter V-bits, endmills, and drill bits">Restore Defaults</button>
          <button type="button" class="btn btn-primary" onclick="ToolingView.openToolModal(null, false)">
            <span data-icon="plus"></span><span>Add Tool</span>
          </button>
        </div>
      </div>

      <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:14px;">
        <button type="button" class="btn ${this.toolFilterCat === 'all' ? 'btn-primary' : 'btn-secondary'} btn-sm" onclick="ToolingView.setToolFilter('all')">All (${tools.length})</button>
        ${Object.values(cats).map(c => `<button type="button" class="btn ${this.toolFilterCat === c.id ? 'btn-primary' : 'btn-secondary'} btn-sm" onclick="ToolingView.setToolFilter('${App.esc(c.id)}')">${App.esc(c.label)} (${countsByCat[c.id] || 0})</button>`).join('')}
      </div>

      <div id="tl-library-grid" class="grid-2" style="gap:14px;">
        ${this._renderToolCardsHtml()}
      </div>
    `;
  },

  async openMachineToolRack(mid) {
    await App.switchView('machines');
    if (mid && typeof MachinesView !== 'undefined') {
      MachinesView.openMachineModal(mid, false, 'tools');
    }
  },

  async applyToWorkspace(mid) {
    try {
      await this._postJson('/api/tools/apply_workspace', { machine_id: mid });
      alert('Synced machine tool parameters to workspace tool_config.json.');
    } catch (err) {
      alert(err.message || 'Sync failed.');
    }
  },

  async restoreDefaultTools() {
    try {
      const out = await this._postJson('/api/tools/restore_defaults', {});
      await App.loadTooling();
      const vp = document.getElementById('app-viewport');
      if (vp && App.state.activeView === 'tooling') this._renderPage(vp);
      alert(out.added_count > 0 ? `Restored ${out.added_count} default tool(s).` : 'All default tools are already present.');
    } catch (err) {
      alert(err.message || 'Could not restore default tools.');
    }
  },

  openToolModal(toolId = null, isClone = false) {
    this._ensureHelpRegistered();
    const d = this._data();
    const cats = d.categories || {};
    const src = toolId ? (d.tools || []).find(t => (t.tool_id || t._id) === toolId) : null;
    const isEdit = !!(src && !isClone);
    const seed = src ? JSON.parse(JSON.stringify(src)) : {
      name: '', category: 'isolation', tool_dia_mm: 0.2, v_angle_deg: 30, cut_depth_mm: -0.04,
      feed_rate_mm_min: 300, plunge_rate_mm_min: 80, spindle_rpm: 10000, passes: 1, stepover: 0.55,
      safe_z_mm: 5.0, clear_copper: true, engrave_edge: true, peck_step_mm: 0.4, notes: '',
    };
    if (isClone && src) seed.name = `${src.name} (Copy)`;
    const L = (id, text, key) => this._labelWithHelp(id, text, key);

    const bodyHtml = `
      <form id="tool-edit-form" novalidate onsubmit="event.preventDefault(); ToolingView.saveToolModal();" style="display:flex; flex-direction:column; gap:12px;">
        <input type="hidden" id="t-edit-id" value="${isEdit ? App.esc(src.tool_id || src._id) : ''}">
        <div id="t-modal-err" class="hidden" style="padding:8px 12px; border-radius:6px; background:var(--danger-bg, #fee2e2); color:var(--danger-fg, #b91c1c); font-size:12.5px; font-weight:600;"></div>
        <div id="t-modal-bit-preview">
          ${typeof Icons !== 'undefined' && Icons.toolBitSvg ? Icons.toolBitSvg(seed, { size: 'detail' }) : ''}
        </div>
        <div class="grid-2">
          <div class="field-group">
            <label class="field-label" for="t-name">Tool Name</label>
            <input id="t-name" class="input" required placeholder="e.g. 20deg 0.1mm Carbide V-Bit" value="${App.esc(seed.name || '')}" oninput="ToolingView.refreshToolModalPreview()">
          </div>
          <div class="field-group">
            <label class="field-label" for="t-cat">Tool Category</label>
            <select id="t-cat" class="select" onchange="ToolingView.refreshToolModalPreview()">
              ${Object.values(cats).map(c => `<option value="${App.esc(c.id)}" ${c.id === seed.category ? 'selected' : ''}>${App.esc(c.label)}</option>`).join('')}
            </select>
          </div>
        </div>
        <div class="grid-4">
          <div class="field-group">${L('t-dia', 'Diameter (mm)', 'tl_dia')}<input id="t-dia" type="number" step="any" min="0.05" class="input mono" value="${seed.tool_dia_mm}" oninput="ToolingView.refreshToolModalPreview()"></div>
          <div class="field-group"><label class="field-label" for="t-angle">V-Angle (deg, 0=flat)</label><input id="t-angle" type="number" step="any" min="0" max="120" class="input mono" value="${seed.v_angle_deg ?? 0}" oninput="ToolingView.refreshToolModalPreview()"></div>
          <div class="field-group">${L('t-depth', 'Cut Depth (mm)', 'tl_depth')}<input id="t-depth" type="number" step="any" max="0" class="input mono" value="${seed.cut_depth_mm}" oninput="ToolingView.refreshToolModalPreview()"></div>
          <div class="field-group">${L('t-rpm', 'Spindle RPM', 'tl_rpm')}<input id="t-rpm" type="number" step="100" min="0" class="input mono" value="${seed.spindle_rpm}"></div>
        </div>
        <div class="grid-4">
          <div class="field-group">${L('t-feed', 'XY Feed (mm/min)', 'tl_feed')}<input id="t-feed" type="number" step="any" min="10" class="input mono" value="${seed.feed_rate_mm_min}"></div>
          <div class="field-group">${L('t-plunge', 'Z Plunge (mm/min)', 'tl_plunge')}<input id="t-plunge" type="number" step="any" min="5" class="input mono" value="${seed.plunge_rate_mm_min}"></div>
          <div class="field-group">${L('t-stepover', 'Stepover (0.05–0.98)', 'tl_stepover')}<input id="t-stepover" type="number" step="any" min="0.05" max="0.98" class="input mono" value="${seed.stepover}"></div>
          <div class="field-group">${L('t-passes', 'Passes', 'tl_passes')}<input id="t-passes" type="number" step="1" min="1" max="20" class="input mono" value="${seed.passes}"></div>
        </div>
        <div class="grid-3">
          <div class="field-group"><label class="field-label" for="t-safez">Safe Z (mm)</label><input id="t-safez" type="number" step="any" min="0.5" class="input mono" value="${seed.safe_z_mm}"></div>
          <div class="field-group">${L('t-peck', 'Drill Peck Step (mm)', 'tl_peck')}<input id="t-peck" type="number" step="any" min="0.05" class="input mono" value="${seed.peck_step_mm ?? 0.4}"></div>
          <div class="field-group" style="justify-content:flex-end;">
            <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;"><input id="t-clear" type="checkbox" ${seed.clear_copper ? 'checked' : ''}><span>Enable full non-copper clearing</span></label>
            <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;"><input id="t-edge" type="checkbox" ${seed.engrave_edge ? 'checked' : ''}><span>Engrave board copper edge</span></label>
          </div>
        </div>
        <div class="field-group"><label class="field-label" for="t-notes">Notes</label><input id="t-notes" class="input" value="${App.esc(seed.notes || '')}" placeholder="e.g. Titanium-coated V-bit for fine QFP pads"></div>
      </form>
    `;
    const footerHtml = `
      <button type="button" class="btn btn-secondary" onclick="App.closeModal()">Cancel</button>
      <button type="button" class="btn btn-primary" onclick="ToolingView.saveToolModal()"><span data-icon="check"></span><span>${isEdit ? 'Save Tool' : 'Create Tool'}</span></button>
    `;
    App.openModal(isEdit ? `Edit Tool (${src.tool_id || src._id})` : 'Add Custom CNC Tool', bodyHtml, footerHtml);
  },

  refreshToolModalPreview() {
    const el = document.getElementById('t-modal-bit-preview');
    if (!el || typeof Icons === 'undefined' || !Icons.toolBitSvg) return;
    el.innerHTML = Icons.toolBitSvg({
      name: (document.getElementById('t-name')?.value || '').trim(),
      category: document.getElementById('t-cat')?.value || 'isolation',
      tool_dia_mm: this._numVal('t-dia', 0.2),
      v_angle_deg: this._numVal('t-angle', 0),
      cut_depth_mm: this._numVal('t-depth', -0.04),
    }, { size: 'detail' });
  },

  async saveToolModal() {
    const errEl = document.getElementById('t-modal-err');
    const showErr = (msg) => {
      if (errEl) { errEl.textContent = msg; errEl.classList.remove('hidden'); }
      else alert(msg);
    };
    if (errEl) errEl.classList.add('hidden');

    const editId = (document.getElementById('t-edit-id')?.value || '').trim();
    const rawName = (document.getElementById('t-name')?.value || '').trim();
    const dia = this._numVal('t-dia', 0.2);
    let cutDepth = this._numVal('t-depth', -0.04);
    if (cutDepth > 0) cutDepth = -cutDepth;
    if (!rawName) {
      showErr('Please enter a Tool Name.');
      document.getElementById('t-name')?.focus();
      return;
    }

    const payload = {
      tool_id: editId || undefined,
      create_new: !editId,
      name: rawName,
      category: document.getElementById('t-cat')?.value || 'isolation',
      tool_dia_mm: dia,
      v_angle_deg: this._numVal('t-angle', 0),
      cut_depth_mm: cutDepth,
      spindle_rpm: Math.round(this._numVal('t-rpm', 10000)),
      feed_rate_mm_min: this._numVal('t-feed', 300),
      plunge_rate_mm_min: this._numVal('t-plunge', 80),
      stepover: this._numVal('t-stepover', 0.55),
      passes: Math.max(1, Math.round(this._numVal('t-passes', 1))),
      safe_z_mm: this._numVal('t-safez', 5.0),
      peck_step_mm: this._numVal('t-peck', 0.4),
      clear_copper: !!document.getElementById('t-clear')?.checked,
      engrave_edge: !!document.getElementById('t-edge')?.checked,
      notes: (document.getElementById('t-notes')?.value || '').trim(),
    };
    try {
      await this._postJson('/api/tools/save', payload);
      App.closeModal();
      await App.loadTooling();
      const vp = document.getElementById('app-viewport');
      if (vp && App.state.activeView === 'tooling') this._renderPage(vp);
    } catch (err) {
      showErr(err.message || 'Could not save tool.');
    }
  },

  async deleteTool(tid) {
    if (!confirm(`Delete tool ${tid}?`)) return;
    try {
      await this._postJson('/api/tools/delete', { tool_id: tid });
      await App.loadTooling();
      const vp = document.getElementById('app-viewport');
      if (vp && App.state.activeView === 'tooling') this._renderPage(vp);
    } catch (err) {
      alert(err.message || 'Delete failed.');
    }
  },

  // ── TAB 2: PLAN PROCESSORS (ORDER OF CNC MILLING) ──
  _renderPlansTab() {
    const d = this._data();
    const plans = d.plans || [];
    const roles = d.roles || [];
    const p = this.editingPlanDraft || plans[0] || { name: 'New Plan', stages: d.stage_catalog || [] };
    const stages = p.stages || [];

    return `
      <div class="split-sidebar-main">
        <div class="card" style="display:flex; flex-direction:column; gap:10px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span style="font-weight:700; font-size:14px;">Saved Plan Processors</span>
            <button type="button" class="btn btn-primary btn-sm" onclick="ToolingView.newPlanDraft()"><span data-icon="plus"></span><span>New</span></button>
          </div>
          ${plans.map(pl => {
            const active = pl.plan_id === this.selectedPlanId && p.plan_id === pl.plan_id;
            const enabledCnt = (pl.stages || []).filter(s => s.enabled !== false).length;
            return `
              <div class="card-subtle" style="padding:10px 12px; cursor:pointer; ${active ? 'border-color:var(--accent); background:var(--accent-soft);' : ''}" onclick="ToolingView.selectPlan('${App.esc(pl.plan_id)}')">
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                  <strong style="font-size:13px;">${App.esc(pl.name)}</strong>
                  ${pl.is_default ? '<span class="pill pill-in_production">Default</span>' : ''}
                </div>
                <div class="field-hint mono mt-1">${App.esc(pl.plan_id)} &middot; ${enabledCnt}/${(pl.stages || []).length} stages enabled</div>
              </div>
            `;
          }).join('')}
        </div>

        <div class="card" style="display:flex; flex-direction:column; gap:14px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
            <span class="field-label-row">
              <h3 style="margin:0; font-size:16px; font-weight:700;">${p.plan_id ? `Edit Plan Processor (${App.esc(p.plan_id)})` : 'New Plan Processor'}</h3>
              <button type="button" class="info-tip-btn" data-help-key="pl_order" aria-label="Explain Plan Processor Stage Order"><span data-icon="info"></span></button>
            </span>
            <div style="display:flex; gap:8px;">
              ${p.plan_id && plans.length > 1 ? `<button type="button" class="btn btn-danger btn-sm" onclick="ToolingView.deletePlan('${App.esc(p.plan_id)}')">Delete Plan</button>` : ''}
              <button type="button" class="btn btn-primary btn-sm" onclick="ToolingView.savePlan()"><span data-icon="check"></span><span>Save Plan Processor</span></button>
            </div>
          </div>

          <div class="grid-2">
            <div class="field-group">
              <label class="field-label" for="pl-name">Plan Name</label>
              <input id="pl-name" class="input" value="${App.esc(p.name || '')}" onchange="ToolingView.editingPlanDraft.name = this.value">
            </div>
            <div class="field-group">
              <label class="field-label" for="pl-desc">Description</label>
              <input id="pl-desc" class="input" value="${App.esc(p.description || '')}" onchange="ToolingView.editingPlanDraft.description = this.value">
            </div>
          </div>

          <label style="display:flex; align-items:center; gap:8px; font-size:13px; cursor:pointer;">
            <input type="checkbox" ${p.is_default ? 'checked' : ''} onchange="ToolingView.editingPlanDraft.is_default = this.checked">
            <span>Set as global default Plan Processor for new Jobs</span>
          </label>

          <div style="border-top:1px solid var(--border-hairline); padding-top:10px;">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
              <strong style="font-size:13.5px;">CNC Milling Stage Execution Order (Top to Bottom)</strong>
              <span class="field-hint">Use Up/Down arrows to reorder; uncheck stages to skip generating them</span>
            </div>
            <div style="display:flex; flex-direction:column; gap:8px;">
              ${stages.map((st, idx) => `
                <div class="card-subtle" style="padding:10px 12px; display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; ${st.enabled === false ? 'opacity:0.55;' : ''}">
                  <div style="display:flex; align-items:center; gap:10px; min-width:0; flex:1 1 200px;">
                    <span class="pill ${st.enabled === false ? 'pill-draft' : 'pill-in_production'} mono">#${idx + 1}</span>
                    <input type="checkbox" ${st.enabled !== false ? 'checked' : ''} title="Enable or Skip stage" onchange="ToolingView.togglePlanStage(${idx}, this.checked)">
                    <div>
                      <div style="font-weight:600; font-size:13px;">${App.esc(st.label)} <span class="mono field-hint">(${App.esc(st.id)})</span></div>
                      <div class="field-hint">${App.esc(st.description || '')}</div>
                    </div>
                  </div>
                  <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                    <select class="select" style="width:auto; height:28px; font-size:12px;" title="Tool role for this stage" onchange="ToolingView.editingPlanDraft.stages[${idx}].role = this.value">
                      ${roles.map(r => `<option value="${App.esc(r.role)}" ${r.role === st.role ? 'selected' : ''}>${App.esc(r.label)}</option>`).join('')}
                    </select>
                    <button type="button" class="btn btn-secondary btn-sm" ${idx === 0 ? 'disabled' : ''} onclick="ToolingView.movePlanStage(${idx}, -1)" title="Move earlier"><span data-icon="arrowUp"></span></button>
                    <button type="button" class="btn btn-secondary btn-sm" ${idx === stages.length - 1 ? 'disabled' : ''} onclick="ToolingView.movePlanStage(${idx}, 1)" title="Move later"><span data-icon="arrowDown"></span></button>
                  </div>
                </div>
              `).join('')}
            </div>
          </div>

          <div style="border-top:1px solid var(--border-hairline); padding-top:10px;">
            <span class="field-label-row mb-2">
              <span class="field-label" style="font-weight:600;">Post-Processor Custom G-Code Hooks (Optional)</span>
              <button type="button" class="info-tip-btn" data-help-key="pl_hooks" aria-label="Explain Post-Processor Hooks"><span data-icon="info"></span></button>
            </span>
            <div class="grid-2">
              <div class="field-group">
                <label class="field-label" for="pl-hdr">Start Header Lines (after G21 G90)</label>
                <textarea id="pl-hdr" rows="3" class="input mono" style="height:auto; padding:8px;" placeholder="; e.g. M8 (Dust Vacuum On)" onchange="ToolingView.editingPlanDraft.header_gcode = this.value">${App.esc(p.header_gcode || '')}</textarea>
              </div>
              <div class="field-group">
                <label class="field-label" for="pl-ftr">End Footer Lines (before M2)</label>
                <textarea id="pl-ftr" rows="3" class="input mono" style="height:auto; padding:8px;" placeholder="; e.g. M9 (Dust Vacuum Off)" onchange="ToolingView.editingPlanDraft.footer_gcode = this.value">${App.esc(p.footer_gcode || '')}</textarea>
              </div>
            </div>
          </div>
        </div>
      </div>
    `;
  },

  selectPlan(planId) {
    this.selectedPlanId = planId;
    const p = (this._data().plans || []).find(x => x.plan_id === planId);
    this.editingPlanDraft = p ? JSON.parse(JSON.stringify(p)) : null;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  newPlanDraft() {
    this.selectedPlanId = '';
    this.editingPlanDraft = {
      name: 'Custom Milling Plan',
      description: 'Custom stage sequence',
      stages: JSON.parse(JSON.stringify(this._data().stage_catalog || [])),
      header_gcode: '',
      footer_gcode: '',
      is_default: false,
    };
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  togglePlanStage(idx, checked) {
    if (!this.editingPlanDraft?.stages?.[idx]) return;
    this.editingPlanDraft.stages[idx].enabled = !!checked;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  movePlanStage(idx, delta) {
    const arr = this.editingPlanDraft?.stages;
    if (!arr) return;
    const target = idx + delta;
    if (target < 0 || target >= arr.length) return;
    const tmp = arr[idx];
    arr[idx] = arr[target];
    arr[target] = tmp;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  async savePlan() {
    if (!this.editingPlanDraft) return;
    const payload = {
      ...this.editingPlanDraft,
      create_new: !this.editingPlanDraft.plan_id,
      name: (document.getElementById('pl-name')?.value || this.editingPlanDraft.name || '').trim(),
      description: (document.getElementById('pl-desc')?.value || this.editingPlanDraft.description || '').trim(),
      header_gcode: document.getElementById('pl-hdr')?.value ?? this.editingPlanDraft.header_gcode ?? '',
      footer_gcode: document.getElementById('pl-ftr')?.value ?? this.editingPlanDraft.footer_gcode ?? '',
    };
    const res = await fetch('/api/plans/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const out = await res.json();
    if (!out.success) { alert(out.error || 'Could not save Plan Processor.'); return; }
    this.selectedPlanId = out.plan.plan_id;
    this.editingPlanDraft = JSON.parse(JSON.stringify(out.plan));
    await App.loadTooling();
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  async deletePlan(planId) {
    if (!confirm(`Delete Plan Processor ${planId}?`)) return;
    const res = await fetch('/api/plans/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ plan_id: planId }) });
    const out = await res.json();
    if (!out.success) { alert(out.error || 'Delete failed.'); return; }
    this.selectedPlanId = '';
    this.editingPlanDraft = null;
    await App.loadTooling();
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  // ── TAB 3: CUSTOM DISPATCH ROUTINES BUILDER ──
  _renderRoutinesTab() {
    const d = this._data();
    const routines = d.routines || [];
    const machines = App.state.machines?.length ? App.state.machines : (d.machines || []);
    const stepTypes = d.routine_step_types || [];
    const r = this.editingRoutineDraft || routines[0] || {
      name: 'New Dispatch Routine', description: '', color: 'blue', machine_ids: [],
      confirm_before_run: true, show_in_dispatch: true, use_raw_gcode: false,
      steps: [{ type: 'retract_safe_z', params: { z: 10.0 } }], gcode: '',
    };

    const previewGcode = r.use_raw_gcode ? (r.gcode || '') : this._compileStepsPreview(r.steps || [], r.name || 'Custom Routine');

    return `
      <div class="split-sidebar-main">
        <div class="card" style="display:flex; flex-direction:column; gap:10px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span style="font-weight:700; font-size:14px;">Saved Routines</span>
            <button type="button" class="btn btn-primary btn-sm" onclick="ToolingView.newRoutineDraft()"><span data-icon="plus"></span><span>New</span></button>
          </div>
          ${routines.length === 0 ? '<p class="field-hint">No routines saved yet.</p>' : routines.map(rt => {
            const active = rt.routine_id === this.selectedRoutineId && r.routine_id === rt.routine_id;
            const scopeLbl = (!rt.machine_ids || !rt.machine_ids.length) ? 'All Machines' : `${rt.machine_ids.length} Machine(s)`;
            return `
              <div class="card-subtle" style="padding:10px 12px; cursor:pointer; ${active ? 'border-color:var(--accent); background:var(--accent-soft);' : ''}" onclick="ToolingView.selectRoutine('${App.esc(rt.routine_id)}')">
                <div style="font-weight:600; font-size:13px;">${App.esc(rt.name)}</div>
                <div class="field-hint mono mt-1">${App.esc(rt.routine_id)} &middot; ${App.esc(scopeLbl)}</div>
              </div>
            `;
          }).join('')}
        </div>

        <div class="card" style="display:flex; flex-direction:column; gap:14px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
            <span class="field-label-row">
              <h3 style="margin:0; font-size:16px; font-weight:700;">${r.routine_id ? `Edit Routine (${App.esc(r.routine_id)})` : 'New Custom Dispatch Routine'}</h3>
              <button type="button" class="info-tip-btn" data-help-key="rt_builder" aria-label="Explain Custom Dispatch Routines"><span data-icon="info"></span></button>
            </span>
            <div style="display:flex; gap:8px;">
              ${r.routine_id ? `<button type="button" class="btn btn-danger btn-sm" onclick="ToolingView.deleteRoutine('${App.esc(r.routine_id)}')">Delete</button>` : ''}
              <button type="button" class="btn btn-primary btn-sm" onclick="ToolingView.saveRoutine()"><span data-icon="check"></span><span>Save Routine</span></button>
            </div>
          </div>

          <div class="grid-3">
            <div class="field-group">
              <label class="field-label" for="rt-name">Routine Button Name</label>
              <input id="rt-name" class="input" value="${App.esc(r.name || '')}" onchange="ToolingView.editingRoutineDraft.name = this.value">
            </div>
            <div class="field-group">
              <label class="field-label" for="rt-desc">Tooltip Description</label>
              <input id="rt-desc" class="input" value="${App.esc(r.description || '')}" onchange="ToolingView.editingRoutineDraft.description = this.value">
            </div>
            <div class="field-group">
              <label class="field-label" for="rt-color">Dispatch Button Color</label>
              <select id="rt-color" class="select" onchange="ToolingView.editingRoutineDraft.color = this.value">
                ${['blue', 'emerald', 'amber', 'purple', 'rose'].map(c => `<option value="${c}" ${c === (r.color || 'blue') ? 'selected' : ''}>${c.charAt(0).toUpperCase() + c.slice(1)}</option>`).join('')}
              </select>
            </div>
          </div>

          <div style="display:flex; flex-wrap:wrap; gap:14px; align-items:center; font-size:12.5px;">
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer;"><input type="checkbox" ${r.show_in_dispatch !== false ? 'checked' : ''} onchange="ToolingView.editingRoutineDraft.show_in_dispatch = this.checked"><span>Show in Dispatch View</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer;"><input type="checkbox" ${r.confirm_before_run !== false ? 'checked' : ''} onchange="ToolingView.editingRoutineDraft.confirm_before_run = this.checked"><span>Ask pre-flight confirm before streaming</span></label>
            <label style="display:flex; align-items:center; gap:6px; cursor:pointer;"><input type="checkbox" ${r.use_raw_gcode ? 'checked' : ''} onchange="ToolingView.toggleRoutineRawMode(this.checked)"><span>Edit Raw G-Code Directly</span></label>
          </div>

          <div class="card-subtle" style="padding:10px 12px;">
            <div class="field-label mb-2">Available on Machines (uncheck all = available everywhere)</div>
            <div style="display:flex; flex-wrap:wrap; gap:12px; font-size:12.5px;">
              ${machines.map(mc => {
                const mid = mc.machine_id || mc._id;
                const checked = Array.isArray(r.machine_ids) && r.machine_ids.includes(mid);
                return `<label style="display:flex; align-items:center; gap:6px; cursor:pointer;"><input type="checkbox" ${checked ? 'checked' : ''} onchange="ToolingView.toggleRoutineMachine('${App.esc(mid)}', this.checked)"><span>${App.esc(mc.name)}</span></label>`;
              }).join('')}
            </div>
          </div>

          ${r.use_raw_gcode ? `
            <div class="field-group">
              <label class="field-label" for="rt-raw-gcode">Raw Routine G-Code</label>
              <textarea id="rt-raw-gcode" rows="9" class="input mono" style="height:auto; padding:10px;" onchange="ToolingView.editingRoutineDraft.gcode = this.value">${App.esc(r.gcode || previewGcode)}</textarea>
            </div>
          ` : `
            <div style="border-top:1px solid var(--border-hairline); padding-top:10px;">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; flex-wrap:wrap;">
                <strong style="font-size:13.5px;">Visual Step Builder</strong>
                <div style="display:flex; gap:6px; align-items:center;">
                  <select id="rt-add-step-type" class="select" style="width:auto; height:30px; font-size:12px;">
                    ${stepTypes.map(st => `<option value="${App.esc(st.type)}">${App.esc(st.label)}</option>`).join('')}
                  </select>
                  <button type="button" class="btn btn-secondary btn-sm" onclick="ToolingView.addRoutineStep()"><span data-icon="plus"></span><span>Add Step</span></button>
                </div>
              </div>
              <div style="display:flex; flex-direction:column; gap:8px;">
                ${(r.steps || []).map((st, idx) => this._renderRoutineStepRow(st, idx, (r.steps || []).length)).join('')}
              </div>
            </div>
            <div class="field-group">
              <label class="field-label">Compiled G-Code Preview</label>
              <pre class="mono" style="margin:0; padding:10px; border-radius:6px; background:var(--bg-sidebar); border:1px solid var(--border-hairline); font-size:11.5px; white-space:pre-wrap; max-height:190px; overflow:auto;">${App.esc(previewGcode)}</pre>
            </div>
          `}
        </div>
      </div>
    `;
  },

  _renderRoutineStepRow(st, idx, total) {
    const p = st.params || {};
    const stepLabels = {};
    (this._data().routine_step_types || []).forEach(x => { stepLabels[x.type] = x.label; });
    let inputsHtml = '';
    if (st.type === 'retract_safe_z') {
      inputsHtml = `<label class="field-hint">Z(mm)</label><input type="number" step="0.5" class="input mono" style="width:76px; height:28px;" value="${p.z ?? 10}" onchange="ToolingView.updateStepParam(${idx}, 'z', Number(this.value))">`;
    } else if (st.type === 'spindle_on') {
      inputsHtml = `<label class="field-hint">RPM</label><input type="number" step="500" class="input mono" style="width:82px; height:28px;" value="${p.rpm ?? 10000}" onchange="ToolingView.updateStepParam(${idx}, 'rpm', Number(this.value))"><label class="field-hint">Dwell(s)</label><input type="number" step="0.5" class="input mono" style="width:66px; height:28px;" value="${p.dwell_s ?? 1.5}" onchange="ToolingView.updateStepParam(${idx}, 'dwell_s', Number(this.value))">`;
    } else if (st.type === 'move_xy' || st.type === 'park') {
      inputsHtml = `<label class="field-hint">X</label><input type="number" step="1" class="input mono" style="width:72px; height:28px;" value="${p.x ?? 0}" onchange="ToolingView.updateStepParam(${idx}, 'x', Number(this.value))"><label class="field-hint">Y</label><input type="number" step="1" class="input mono" style="width:72px; height:28px;" value="${p.y ?? 0}" onchange="ToolingView.updateStepParam(${idx}, 'y', Number(this.value))">${st.type === 'move_xy' ? `<label style="display:flex;align-items:center;gap:4px;font-size:11.5px;"><input type="checkbox" ${p.machine_coords ? 'checked' : ''} onchange="ToolingView.updateStepParam(${idx}, 'machine_coords', this.checked)">G53</label>` : ''}`;
    } else if (st.type === 'move_z') {
      inputsHtml = `<label class="field-hint">Z</label><input type="number" step="0.5" class="input mono" style="width:72px; height:28px;" value="${p.z ?? 5}" onchange="ToolingView.updateStepParam(${idx}, 'z', Number(this.value))"><label class="field-hint">Feed</label><input type="number" step="10" class="input mono" style="width:76px; height:28px;" value="${p.feed ?? 200}" onchange="ToolingView.updateStepParam(${idx}, 'feed', Number(this.value))">`;
    } else if (st.type === 'probe_z') {
      inputsHtml = `<label class="field-hint">Target Z</label><input type="number" step="0.5" class="input mono" style="width:72px; height:28px;" value="${p.target_z ?? -5}" onchange="ToolingView.updateStepParam(${idx}, 'target_z', Number(this.value))"><label class="field-hint">Feed</label><input type="number" step="10" class="input mono" style="width:72px; height:28px;" value="${p.feed ?? 60}" onchange="ToolingView.updateStepParam(${idx}, 'feed', Number(this.value))">`;
    } else if (st.type === 'zero_work') {
      inputsHtml = `<select class="select" style="width:auto; height:28px; font-size:12px;" onchange="ToolingView.updateStepParam(${idx}, 'axes', this.value)"><option value="Z" ${p.axes === 'Z' ? 'selected' : ''}>Zero Z</option><option value="XY" ${p.axes === 'XY' ? 'selected' : ''}>Zero XY</option><option value="XYZ" ${p.axes === 'XYZ' ? 'selected' : ''}>Zero XYZ</option></select><label class="field-hint">Z Off</label><input type="number" step="0.05" class="input mono" style="width:72px; height:28px;" value="${p.offset_z ?? 0}" onchange="ToolingView.updateStepParam(${idx}, 'offset_z', Number(this.value))">`;
    } else if (st.type === 'dwell') {
      inputsHtml = `<label class="field-hint">Seconds</label><input type="number" step="0.5" class="input mono" style="width:76px; height:28px;" value="${p.seconds ?? 1}" onchange="ToolingView.updateStepParam(${idx}, 'seconds', Number(this.value))">`;
    } else if (st.type === 'pause_m0') {
      inputsHtml = `<input class="input" style="height:28px; min-width:0; width:100%; max-width:340px; flex:1 1 180px;" value="${App.esc(p.message || '')}" placeholder="Prompt message" onchange="ToolingView.updateStepParam(${idx}, 'message', this.value)">`;
    } else if (st.type === 'raw_gcode') {
      inputsHtml = `<input class="input mono" style="height:28px; min-width:0; width:100%; max-width:340px; flex:1 1 180px;" value="${App.esc(p.code || '')}" placeholder="G-code line" onchange="ToolingView.updateStepParam(${idx}, 'code', this.value)">`;
    }

    return `
      <div class="card-subtle" style="padding:8px 10px; display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <span class="pill pill-draft mono">${idx + 1}</span>
          <strong style="font-size:12.5px;">${App.esc(stepLabels[st.type] || st.type)}</strong>
          ${inputsHtml}
        </div>
        <div style="display:flex; gap:4px;">
          <button type="button" class="btn btn-secondary btn-sm" ${idx === 0 ? 'disabled' : ''} onclick="ToolingView.moveRoutineStep(${idx}, -1)"><span data-icon="arrowUp"></span></button>
          <button type="button" class="btn btn-secondary btn-sm" ${idx === total - 1 ? 'disabled' : ''} onclick="ToolingView.moveRoutineStep(${idx}, 1)"><span data-icon="arrowDown"></span></button>
          <button type="button" class="btn btn-danger btn-sm" onclick="ToolingView.removeRoutineStep(${idx})"><span data-icon="trash"></span></button>
        </div>
      </div>
    `;
  },

  _compileStepsPreview(steps, title) {
    const out = [`; === ${title} ===`, 'G21 ; Millimeters', 'G90 ; Absolute mode'];
    (steps || []).forEach(st => {
      const p = st.params || {};
      if (st.type === 'retract_safe_z') out.push(`G53 G0 Z${Number(p.z ?? 10).toFixed(3)}`);
      else if (st.type === 'spindle_on') { out.push(`M3 S${Number(p.rpm ?? 10000)}`); if (Number(p.dwell_s ?? 1.5) > 0) out.push(`G4 P${Number(p.dwell_s ?? 1.5).toFixed(2)}`); }
      else if (st.type === 'spindle_off') out.push('M5');
      else if (st.type === 'move_xy') out.push(`${p.machine_coords ? 'G53 ' : ''}G0 X${Number(p.x ?? 0).toFixed(3)} Y${Number(p.y ?? 0).toFixed(3)}`);
      else if (st.type === 'move_z') out.push(`G1 Z${Number(p.z ?? 5).toFixed(3)} F${Number(p.feed ?? 200).toFixed(1)}`);
      else if (st.type === 'probe_z') out.push(`G38.2 Z${Number(p.target_z ?? -5).toFixed(3)} F${Number(p.feed ?? 60).toFixed(1)}`);
      else if (st.type === 'zero_work') out.push(p.axes === 'XYZ' ? `G10 L20 P1 X0 Y0 Z${Number(p.offset_z ?? 0).toFixed(3)}` : (p.axes === 'XY' ? 'G10 L20 P1 X0 Y0' : `G10 L20 P1 Z${Number(p.offset_z ?? 0).toFixed(3)}`));
      else if (st.type === 'dwell') out.push(`G4 P${Number(p.seconds ?? 1).toFixed(2)}`);
      else if (st.type === 'pause_m0') { out.push(`(MSG, ${p.message || 'Pause'})`); out.push('M0'); }
      else if (st.type === 'park') out.push('M5', 'G53 G0 Z10.000', `G53 G0 X${Number(p.x ?? 270).toFixed(3)} Y${Number(p.y ?? 0).toFixed(3)}`);
      else if (st.type === 'raw_gcode' && p.code) out.push(String(p.code).trim());
    });
    return out.join('\n') + '\n';
  },

  selectRoutine(rid) {
    this.selectedRoutineId = rid;
    const rt = (this._data().routines || []).find(x => x.routine_id === rid);
    this.editingRoutineDraft = rt ? JSON.parse(JSON.stringify(rt)) : null;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  newRoutineDraft() {
    this.selectedRoutineId = '';
    this.editingRoutineDraft = {
      name: 'New Dispatch Routine', description: '', color: 'purple', machine_ids: [],
      confirm_before_run: true, show_in_dispatch: true, use_raw_gcode: false,
      steps: [{ type: 'retract_safe_z', params: { z: 10.0 } }], gcode: '',
    };
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  toggleRoutineRawMode(useRaw) {
    if (!this.editingRoutineDraft) return;
    if (useRaw && !this.editingRoutineDraft.gcode) {
      this.editingRoutineDraft.gcode = this._compileStepsPreview(this.editingRoutineDraft.steps || [], this.editingRoutineDraft.name || 'Custom Routine');
    }
    this.editingRoutineDraft.use_raw_gcode = !!useRaw;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  toggleRoutineMachine(mid, checked) {
    if (!this.editingRoutineDraft) return;
    const set = new Set(this.editingRoutineDraft.machine_ids || []);
    if (checked) set.add(mid);
    else set.delete(mid);
    this.editingRoutineDraft.machine_ids = Array.from(set);
  },

  addRoutineStep() {
    if (!this.editingRoutineDraft) return;
    const stType = document.getElementById('rt-add-step-type')?.value || 'retract_safe_z';
    const meta = (this._data().routine_step_types || []).find(x => x.type === stType);
    this.editingRoutineDraft.steps = this.editingRoutineDraft.steps || [];
    this.editingRoutineDraft.steps.push({ type: stType, params: JSON.parse(JSON.stringify(meta?.params || {})) });
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  updateStepParam(idx, key, val) {
    if (!this.editingRoutineDraft?.steps?.[idx]) return;
    this.editingRoutineDraft.steps[idx].params = this.editingRoutineDraft.steps[idx].params || {};
    this.editingRoutineDraft.steps[idx].params[key] = val;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  moveRoutineStep(idx, delta) {
    const arr = this.editingRoutineDraft?.steps;
    if (!arr || idx + delta < 0 || idx + delta >= arr.length) return;
    const tmp = arr[idx]; arr[idx] = arr[idx + delta]; arr[idx + delta] = tmp;
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  removeRoutineStep(idx) {
    if (!this.editingRoutineDraft?.steps) return;
    this.editingRoutineDraft.steps.splice(idx, 1);
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  async saveRoutine() {
    if (!this.editingRoutineDraft) return;
    const payload = {
      ...this.editingRoutineDraft,
      create_new: !this.editingRoutineDraft.routine_id,
      name: (document.getElementById('rt-name')?.value || this.editingRoutineDraft.name || '').trim(),
      description: (document.getElementById('rt-desc')?.value || this.editingRoutineDraft.description || '').trim(),
      color: document.getElementById('rt-color')?.value || this.editingRoutineDraft.color || 'blue',
      gcode: this.editingRoutineDraft.use_raw_gcode ? (document.getElementById('rt-raw-gcode')?.value ?? this.editingRoutineDraft.gcode) : undefined,
    };
    const res = await fetch('/api/routines/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const out = await res.json();
    if (!out.success) { alert(out.error || 'Could not save routine.'); return; }
    this.selectedRoutineId = out.routine.routine_id;
    this.editingRoutineDraft = JSON.parse(JSON.stringify(out.routine));
    await App.loadTooling();
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },

  async deleteRoutine(rid) {
    if (!confirm(`Delete custom routine ${rid}?`)) return;
    const res = await fetch('/api/routines/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ routine_id: rid }) });
    const out = await res.json();
    if (!out.success) { alert(out.error || 'Delete failed.'); return; }
    this.selectedRoutineId = '';
    this.editingRoutineDraft = null;
    await App.loadTooling();
    const vp = document.getElementById('app-viewport');
    if (vp) this._renderPage(vp);
  },
};
