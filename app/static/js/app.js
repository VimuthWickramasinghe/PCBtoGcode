/**
 * Global App Shell, Router, Theme Tokens & Dashboard View
 */
const App = {
  state: {
    activeView: 'orders',
    activeJobId: null,
    openJobTabs: [],
    ordersViewType: 'kanban',
    ordersSortDir: 'desc',
    ordersSearch: '',
    ordersFilterStatus: 'all',
    jobsCompact: false,
    orders: [],
    jobs: [],
    machines: [],
    tooling: null,
    firmwares: null,
    usbPorts: [],
    defaultMachineId: 'MCH-0001',
    selectedOrderIds: new Set(),
    theme: { active_mode: 'light' },
    themePrefs: {},
    themeDefaults: {},
  },
  _helpCatalog: {},
  _helpHideTimer: null,
  _activeHelpBtn: null,

  _sidebarOpen: false,

  async init() {
    this.hydrateIcons();
    this._initHelpPopover();
    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this._sidebarOpen) this.toggleSidebar(false);
    });
    window.addEventListener('resize', () => {
      if (window.innerWidth > 960 && this._sidebarOpen) this.toggleSidebar(false);
    });
    try {
      const saved = JSON.parse(sessionStorage.getItem('kiblocks_open_job_tabs') || '[]');
      if (Array.isArray(saved)) this.state.openJobTabs = saved.filter(Boolean);
    } catch (e) {}
    await Promise.all([this.loadTheme(), this.refreshData()]);
    this.renderJobTabs();
    this.switchView('orders');
  },

  toggleSidebar(force = null) {
    const next = (typeof force === 'boolean') ? force : !this._sidebarOpen;
    this._sidebarOpen = next;
    const shell = document.getElementById('app-shell');
    const btn = document.getElementById('mobile-nav-btn');
    if (shell) shell.classList.toggle('sidebar-open', next);
    if (btn) btn.setAttribute('aria-expanded', next ? 'true' : 'false');
  },

  hydrateIcons(root = document) {
    if (!root) return;
    root.querySelectorAll('[data-icon]').forEach(el => {
      const name = el.getAttribute('data-icon');
      if (Icons[name]) el.innerHTML = Icons[name]();
    });
  },

  async refreshData() {
    await Promise.all([this.loadOrders(), this.loadJobs(), this.loadMachines(false), this.loadTooling()]);
  },

  async loadTheme() {
    try {
      const res = await fetch('/api/theme');
      const data = await res.json();
      this.state.theme = data.theme || { active_mode: 'light' };
      this.state.themePrefs = data.prefs || {};
      this.state.themeDefaults = data.defaults || {};
      this.applyTheme(this.state.theme);
    } catch (e) {
      console.warn('Theme load error:', e);
    }
  },

  applyTheme(theme) {
    const html = document.documentElement;
    const isDark = theme.active_mode === 'dark';
    html.classList.toggle('dark', isDark);
    html.classList.toggle('light', !isDark);

    const tokenKeys = [
      'bg_canvas', 'bg_sidebar', 'bg_surface', 'bg_elevated', 'bg_hover',
      'bg_active', 'border_hairline', 'border_strong', 'text_primary',
      'text_secondary', 'text_muted', 'accent', 'accent_hover', 'accent_soft'
    ];
    tokenKeys.forEach(k => {
      const cssVar = `--${k.replace(/_/g, '-')}`;
      if (theme[k]) html.style.setProperty(cssVar, theme[k]);
      else html.style.removeProperty(cssVar);
    });

    const lbl = document.getElementById('sidebar-theme-label');
    if (lbl) lbl.textContent = isDark ? 'Dark Mode' : 'Light Mode';
  },

  async loadOrders() {
    const res = await fetch('/api/orders');
    const data = await res.json();
    this.state.orders = data.orders || [];
    const el = document.getElementById('nav-orders-count');
    if (el) el.textContent = this.state.orders.length;
  },

  async loadJobs() {
    const res = await fetch('/api/jobs');
    const data = await res.json();
    this.state.jobs = data.jobs || [];
    const el = document.getElementById('nav-jobs-count');
    if (el) el.textContent = this.state.jobs.length;
    const validIds = new Set(this.state.jobs.map(j => j.job_id || j._id));
    this.state.openJobTabs = (this.state.openJobTabs || []).filter(id => validIds.has(id));
    this._saveOpenJobTabs();
    this.renderJobTabs();
  },

  _saveOpenJobTabs() {
    try {
      sessionStorage.setItem('kiblocks_open_job_tabs', JSON.stringify(this.state.openJobTabs || []));
    } catch (e) {}
  },

  openJobTab(jobId) {
    if (!jobId) return;
    if (!this.state.openJobTabs.includes(jobId)) {
      this.state.openJobTabs.push(jobId);
      this._saveOpenJobTabs();
    }
    this.switchView('jobs/detail', jobId);
  },

  closeJobTab(jobId, switchAway = true) {
    const idx = this.state.openJobTabs.indexOf(jobId);
    if (idx < 0) return;
    this.state.openJobTabs.splice(idx, 1);
    this._saveOpenJobTabs();
    if (switchAway && this.state.activeView === 'jobs/detail' && this.state.activeJobId === jobId) {
      const nextId = this.state.openJobTabs[idx] || this.state.openJobTabs[idx - 1] || null;
      if (nextId) this.switchView('jobs/detail', nextId);
      else {
        this.state.activeJobId = null;
        this.switchView('jobs');
      }
      return;
    }
    this.renderJobTabs();
  },

  renderJobTabs() {
    const openIds = (this.state.openJobTabs || []).filter(id =>
      (this.state.jobs || []).some(j => (j.job_id || j._id) === id)
    );
    const isJobTabActive = (id) => this.state.activeView === 'jobs/detail' && this.state.activeJobId === id;

    // 1. Left Sidebar nested open job tabs under Jobs
    const sb = document.getElementById('sidebar-open-jobs');
    if (sb) {
      if (!openIds.length) {
        sb.classList.add('hidden');
        sb.innerHTML = '';
      } else {
        sb.classList.remove('hidden');
        sb.innerHTML = openIds.map(id => {
          const job = (this.state.jobs || []).find(j => (j.job_id || j._id) === id);
          const pct = job?.progress_percent ?? 0;
          const active = isJobTabActive(id);
          return `
            <div class="nav-subitem-row ${active ? 'active' : ''}" id="nav-job-${this.esc(id)}">
              <button type="button" class="nav-subitem-btn" onclick="App.switchView('jobs/detail', '${this.esc(id)}')" title="${this.esc(job?.title || id)}">
                <span class="mono truncate" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${this.esc(id)}</span>
                <span class="nav-count" style="font-size:10px; padding:0 5px;">${pct}%</span>
              </button>
              <button type="button" class="nav-tab-close" onclick="event.stopPropagation(); App.closeJobTab('${this.esc(id)}')" title="Close ${this.esc(id)} tab" aria-label="Close ${this.esc(id)} tab">&times;</button>
            </div>
          `;
        }).join('');
      }
    }

    // 2. Top Workspace Tab Strip (All Jobs + each selected/opened Job as a distinct tab)
    const bar = document.getElementById('workspace-job-tabs');
    if (bar) {
      const showStrip = openIds.length > 0 && (this.state.activeView === 'jobs' || this.state.activeView === 'jobs/detail');
      if (!showStrip) {
        bar.classList.add('hidden');
        bar.innerHTML = '';
      } else {
        bar.classList.remove('hidden');
        const jobsActive = this.state.activeView === 'jobs';
        bar.innerHTML = `
          <button type="button" role="tab" aria-selected="${jobsActive ? 'true' : 'false'}"
                  class="ws-job-tab ${jobsActive ? 'active' : ''}" onclick="App.switchView('jobs')">
            <span data-icon="jobs"></span>
            <span>All Jobs</span>
          </button>
          ${openIds.map(id => {
            const job = (this.state.jobs || []).find(j => (j.job_id || j._id) === id);
            const pct = job?.progress_percent ?? 0;
            const active = isJobTabActive(id);
            return `
              <div class="ws-job-tab ${active ? 'active' : ''}" role="tab" aria-selected="${active ? 'true' : 'false'}"
                   onclick="App.switchView('jobs/detail', '${this.esc(id)}')" title="${this.esc(job?.title || id)}">
                <span class="mono" style="font-weight:700;">${this.esc(id)}</span>
                <span class="pill pill-${this.esc(job?.status || 'waiting_list')}" style="font-size:10px; padding:0 5px;">${pct}%</span>
                <button type="button" class="ws-job-tab-close" onclick="event.stopPropagation(); App.closeJobTab('${this.esc(id)}')" title="Close tab" aria-label="Close ${this.esc(id)} tab">&times;</button>
              </div>
            `;
          }).join('')}
        `;
        this.hydrateIcons(bar);
      }
    }
  },

  async loadMachines(probe = false) {
    try {
      const res = await fetch(`/api/machines?probe=${probe ? '1' : '0'}`);
      const data = await res.json();
      this.state.machines = data.machines || [];
      if (data.firmwares) this.state.firmwares = data.firmwares;
      if (Array.isArray(data.ports)) this.state.usbPorts = data.ports;
      if (data.default_machine_id) this.state.defaultMachineId = data.default_machine_id;
      const el = document.getElementById('nav-machines-count');
      if (el) el.textContent = this.state.machines.length;
    } catch (e) {
      console.warn('Machines load error:', e);
    }
  },

  async loadTooling() {
    try {
      const res = await fetch('/api/tooling');
      this.state.tooling = await res.json();
    } catch (e) {
      console.warn('Tooling load error:', e);
    }
  },

  async switchView(viewName, param = null) {
    this.hideHelpPopover();
    this.toggleSidebar(false);
    if (this.state.activeView === 'orders/new' && viewName !== 'orders/new' && typeof OrderWizard !== 'undefined') {
      await OrderWizard.autoSaveDraftBeforeLeave();
    }
    if (this.state.activeView === 'machines' && viewName !== 'machines' && typeof MachinesView !== 'undefined') {
      MachinesView.stopPolling();
    }
    this.state.activeView = viewName;
    if (viewName === 'jobs/detail' && param) {
      this.state.activeJobId = param;
      if (!this.state.openJobTabs.includes(param)) {
        this.state.openJobTabs.push(param);
        this._saveOpenJobTabs();
      }
    }
    const workspaceMode = (viewName === 'jobs' || viewName === 'jobs/detail' || viewName === 'machines' || viewName === 'tooling')
      ? 'job'
      : ((viewName === 'account' || viewName === 'backup' || viewName === 'personalization') ? 'system' : 'order');
    const shell = document.getElementById('app-shell');
    if (shell) shell.setAttribute('data-workspace-mode', workspaceMode);
    const modePill = document.getElementById('app-mode-pill');
    if (modePill) {
      const modeCfg = {
        order: { cls: 'mode-badge mode-badge-order', txt: 'ORDER HUB' },
        job: { cls: 'mode-badge mode-badge-job', txt: 'JOB STUDIO · CNC' },
        system: { cls: 'mode-badge mode-badge-system', txt: 'SYSTEM' },
      }[workspaceMode];
      modePill.className = modeCfg.cls;
      modePill.textContent = modeCfg.txt;
    }

    const dock = document.getElementById('mobile-bottom-dock');
    if (dock) {
      dock.classList.toggle('hidden', viewName === 'jobs/detail');
      document.getElementById('dock-orders')?.classList.toggle('active', viewName === 'orders' || viewName === 'orders/create-job');
      document.getElementById('dock-new-order')?.classList.toggle('active', viewName === 'orders/new');
      document.getElementById('dock-jobs')?.classList.toggle('active', viewName === 'jobs' || viewName === 'jobs/detail');
      document.getElementById('dock-machines')?.classList.toggle('active', viewName === 'machines');
    }

    const navKey = viewName.startsWith('orders') ? 'orders' : (viewName === 'jobs/detail' ? '' : viewName);
    document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));
    if (navKey) {
      const activeNav = document.getElementById(`nav-${navKey}`);
      if (activeNav) activeNav.classList.add('active');
    }
    this.renderJobTabs();

    const titles = {
      dashboard: 'Workshop Overview',
      orders: 'PCB Orders',
      'orders/new': 'Create PCB Order',
      'orders/create-job': 'Create Manufacturing Job',
      jobs: 'Production Jobs & Race-Line',
      'jobs/detail': `${this.state.activeJobId || 'Job Studio'}`,
      machines: 'CNC Machines & Controllers',
      tooling: 'Tooling, Plan Processors & Routines',
      quotation: 'Cost & Quotation Config',
      account: 'Account Config',
      backup: 'System Backup',
      personalization: 'Personalize Theme',
    };
    document.getElementById('top-title').textContent = titles[viewName] || 'Workspace';
    document.getElementById('top-action-bar').innerHTML = '';

    const vp = document.getElementById('app-viewport');
    vp.classList.toggle('viewport-job-tab', viewName === 'jobs/detail');
    if (viewName === 'dashboard') this.renderDashboard(vp);
    else if (viewName === 'orders') OrdersView.render(vp);
    else if (viewName === 'orders/new') OrderWizard.renderPage(vp);
    else if (viewName === 'orders/create-job') OrdersView.renderCreateJobPage(vp);
    else if (viewName === 'jobs') JobsRaceLine.render(vp);
    else if (viewName === 'jobs/detail') JobsRaceLine.renderJobDetail(vp, this.state.activeJobId);
    else if (viewName === 'machines') MachinesView.render(vp);
    else if (viewName === 'tooling') ToolingView.render(vp);
    else if (viewName === 'quotation') QuotationView.render(vp);
    else if (viewName === 'account') AccountBackupView.renderAccount(vp);
    else if (viewName === 'backup') AccountBackupView.renderBackup(vp);
    else if (viewName === 'personalization') PersonalizationView.render(vp);

    this.hydrateIcons(vp);
    this.hydrateIcons(document.getElementById('top-action-bar'));
  },

  openModal(title, bodyHtml, footerHtml = '') {
    document.getElementById('app-modal-title').textContent = title;
    const body = document.getElementById('app-modal-body');
    const footer = document.getElementById('app-modal-footer');
    body.innerHTML = bodyHtml;
    if (footerHtml) {
      footer.innerHTML = footerHtml;
      footer.classList.remove('hidden');
    } else {
      footer.innerHTML = '';
      footer.classList.add('hidden');
    }
    document.getElementById('app-modal').classList.remove('hidden');
    this.hydrateIcons(document.getElementById('app-modal'));
  },

  closeModal() {
    this.hideHelpPopover();
    document.getElementById('app-modal').classList.add('hidden');
  },

  registerHelpItems(items) {
    Object.assign(this._helpCatalog, items || {});
  },

  _ensureHelpPopoverEl() {
    let pop = document.getElementById('ui-help-popover');
    if (!pop) {
      pop = document.createElement('div');
      pop.id = 'ui-help-popover';
      pop.className = 'help-popover';
      pop.setAttribute('role', 'tooltip');
      pop.addEventListener('mouseenter', () => {
        if (this._helpHideTimer) { clearTimeout(this._helpHideTimer); this._helpHideTimer = null; }
      });
      pop.addEventListener('mouseleave', () => this._scheduleHideHelpPopover());
      document.body.appendChild(pop);
    }
    return pop;
  },

  _initHelpPopover() {
    if (this._helpInitDone) return;
    this._helpInitDone = true;
    const findBtn = (t) => t && t.closest ? t.closest('.info-tip-btn[data-help-key]') : null;

    document.addEventListener('mouseover', (e) => {
      const btn = findBtn(e.target);
      if (btn) this.showHelpPopover(btn);
    });
    document.addEventListener('mouseout', (e) => {
      const btn = findBtn(e.target);
      if (!btn) return;
      if (e.relatedTarget && (btn.contains(e.relatedTarget) || document.getElementById('ui-help-popover')?.contains(e.relatedTarget))) return;
      this._scheduleHideHelpPopover();
    });
    document.addEventListener('focusin', (e) => {
      const btn = findBtn(e.target);
      if (btn) this.showHelpPopover(btn);
    });
    document.addEventListener('focusout', (e) => {
      const btn = findBtn(e.target);
      if (btn) this._scheduleHideHelpPopover();
    });
    document.addEventListener('click', (e) => {
      const btn = findBtn(e.target);
      if (btn) {
        e.preventDefault();
        e.stopPropagation();
        const pop = document.getElementById('ui-help-popover');
        if (this._activeHelpBtn === btn && pop?.classList.contains('visible')) this.hideHelpPopover();
        else this.showHelpPopover(btn);
        return;
      }
      if (!document.getElementById('ui-help-popover')?.contains(e.target)) {
        this.hideHelpPopover();
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') this.hideHelpPopover();
    });
    document.addEventListener('scroll', (e) => {
      if (this._activeHelpBtn && e.target !== document.getElementById('ui-help-popover')) {
        this.hideHelpPopover();
      }
    }, true);
  },

  _scheduleHideHelpPopover() {
    if (this._helpHideTimer) clearTimeout(this._helpHideTimer);
    this._helpHideTimer = setTimeout(() => this.hideHelpPopover(), 140);
  },

  showHelpPopover(btn) {
    const key = btn?.getAttribute('data-help-key');
    const item = key ? this._helpCatalog[key] : null;
    if (!item) return;
    if (this._helpHideTimer) { clearTimeout(this._helpHideTimer); this._helpHideTimer = null; }
    if (this._activeHelpBtn && this._activeHelpBtn !== btn) {
      this._activeHelpBtn.classList.remove('active');
    }
    this._activeHelpBtn = btn;
    btn.classList.add('active');

    const pop = this._ensureHelpPopoverEl();
    pop.innerHTML = `
      <div class="help-popover-title">${this.esc(item.title || '')}</div>
      <p class="help-popover-desc">${item.descHtml || ''}</p>
      ${item.diagramSvg ? `<div class="help-popover-diagram">${item.diagramSvg}</div>` : ''}
    `;
    pop.classList.add('visible');

    const rect = btn.getBoundingClientRect();
    const popW = pop.offsetWidth || 316;
    const popH = pop.offsetHeight || 160;
    const pad = 12;
    let left = rect.left + (rect.width / 2) - (popW / 2);
    left = Math.max(pad, Math.min(window.innerWidth - popW - pad, left));
    let top = rect.bottom + 8;
    if (top + popH > window.innerHeight - pad && rect.top - popH - 8 >= pad) {
      top = rect.top - popH - 8;
    } else if (top + popH > window.innerHeight - pad) {
      top = Math.max(pad, window.innerHeight - popH - pad);
    }
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  },

  hideHelpPopover() {
    if (this._helpHideTimer) { clearTimeout(this._helpHideTimer); this._helpHideTimer = null; }
    if (this._activeHelpBtn) {
      this._activeHelpBtn.classList.remove('active');
      this._activeHelpBtn = null;
    }
    const pop = document.getElementById('ui-help-popover');
    if (pop) pop.classList.remove('visible');
  },

  esc(str) {
    return String(str ?? '').replace(/[&<>"']/g, s => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]));
  },

  renderDashboard(vp) {
    const orders = this.state.orders;
    const jobs = this.state.jobs;
    const drafts = orders.filter(o => o.status === 'draft').length;
    const verified = orders.filter(o => o.status === 'design_verified').length;
    const inProd = orders.filter(o => o.status === 'in_production').length;
    const shippingOrd = orders.filter(o => o.status === 'shipping').length;
    const completedOrd = orders.filter(o => o.status === 'completed').length;
    const activeJobs = jobs.filter(j => j.status !== 'shipping' && j.status !== 'done').length;
    const shippingJobs = jobs.filter(j => j.status === 'shipping').length;
    const completedJobs = jobs.filter(j => j.status === 'done').length;
    const totalSheets = jobs.reduce((acc, j) => acc + (j.sheets_count || (j.sheets || []).length), 0);

    vp.innerHTML = `
      <div class="page-container">
        <div class="page-header">
          <h1 class="page-h1">Workshop Overview</h1>
          <p class="page-desc">Track PCB orders from Gerber import &amp; CNC verification through multi-sheet G-code production, shipment, and completion.</p>
        </div>

        <div class="grid-4 mb-6">
          <div class="card">
            <div class="field-label">Total Orders</div>
            <div class="mono" style="font-size:28px; font-weight:700; margin-top:4px;">${orders.length}</div>
            <div class="field-hint mt-1">${drafts} Draft &middot; ${verified} Verified</div>
          </div>
          <div class="card">
            <div class="field-label">Ready for Job</div>
            <div class="mono" style="font-size:28px; font-weight:700; margin-top:4px; color:var(--status-verified-fg);">${verified}</div>
            <div class="field-hint mt-1">Design verified orders</div>
          </div>
          <div class="card">
            <div class="field-label">In Production &amp; Shipping</div>
            <div class="mono" style="font-size:28px; font-weight:700; margin-top:4px; color:var(--accent);">${inProd + shippingOrd}</div>
            <div class="field-hint mt-1">${inProd} Producing &middot; ${shippingOrd} Shipping &middot; ${completedOrd} Done</div>
          </div>
          <div class="card">
            <div class="field-label">Production Jobs</div>
            <div class="mono" style="font-size:28px; font-weight:700; margin-top:4px;">${jobs.length}</div>
            <div class="field-hint mt-1">${activeJobs} Active &middot; ${shippingJobs} Shipping &middot; ${completedJobs} Completed (${totalSheets} sheets)</div>
          </div>
        </div>

        <div class="grid-2">
          <div class="card">
            <h3 style="margin:0 0 8px 0; font-size:15px; font-weight:600;">Start a Manufacturing Flow</h3>
            <p class="field-hint mb-4">Import Gerbers via folder picker, ZIP, or file selection, inspect layers in KiCad or Final Board View, and panelize into multi-sheet jobs.</p>
            <div style="display:flex; flex-wrap:wrap; gap:8px;">
              <button type="button" class="btn btn-primary" onclick="OrderWizard.startNew()">
                <span data-icon="plus"></span><span>New PCB Order</span>
              </button>
              <button type="button" class="btn btn-secondary" onclick="App.switchView('orders/create-job')">
                <span data-icon="layers"></span><span>Create Job</span>
              </button>
              <button type="button" class="btn btn-secondary" onclick="App.switchView('jobs')">
                <span data-icon="jobs"></span><span>Open Jobs Race-Line</span>
              </button>
              <button type="button" class="btn btn-secondary" onclick="App.switchView('machines')">
                <span data-icon="machines"></span><span>Manage Machines (${this.state.machines.length})</span>
              </button>
            </div>
            <div class="field-hint mono mt-3">
              Controllers connected: ${this.state.machines.filter(m => m.live?.online).length} / ${this.state.machines.length} live
            </div>
          </div>

          <div class="card">
            <h3 style="margin:0 0 8px 0; font-size:15px; font-weight:600;">Recent Orders</h3>
            ${orders.length === 0 ? `<p class="field-hint">No orders imported yet. Create your first order to begin.</p>` : `
              <div style="display:flex; flex-direction:column; gap:8px;">
                ${orders.slice(0, 4).map(o => `
                  <div class="card-subtle" style="padding:8px 12px; display:flex; justify-content:space-between; align-items:center; cursor:pointer;" onclick="${o.status === 'draft' ? `OrderWizard.openResume('${o._id}')` : `OrdersView.openDetail('${o._id}')`}">
                    <div>
                      <div style="font-weight:600; font-size:13px;">${App.esc(o.project_name)}</div>
                      <div class="mono field-hint">${App.esc(o.pcb_info?.pcb_id || o._id)} &middot; ${o.pcb_info?.batch?.quantity || 0} pcs</div>
                    </div>
                    <span class="pill pill-${o.status}">${OrdersView.statusLabel(o.status)}</span>
                  </div>
                `).join('')}
              </div>
            `}
          </div>
        </div>
      </div>
    `;
  }
};

window.addEventListener('DOMContentLoaded', () => App.init());
