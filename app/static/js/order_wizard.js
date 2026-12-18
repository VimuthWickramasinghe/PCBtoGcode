/**
 * Unified Single-Screen Create / Re-upload Order UI
 * Features:
 *   - 1. Gerber & Drill Source with Folder/ZIP/Multi-File Import & Live Folder Tree Preview
 *   - 2. Board Specifications arranged one setting below the other, info (i) buttons per setting,
 *        highlighted active units (mm vs inch, pcs, oz, designs), and instant price deltas
 *   - Live HTML5 <canvas> Preview:
 *       * Final Board Look: updates Solder Mask, Bare Copper, Silkscreen, Surface Finish, Units,
 *         and Front / Back (mirrored) views in real time (<5ms, zero SVG regeneration)
 *       * Gerber Inspect View: hover or select any layer to elevate it strictly above all layers,
 *         switch Front / Back / All Sides, toggle opposite side layers, Zoom & Pan, mm/inch readout
 *   - Live CNC DFM Check + Rough Cost Quotation + Draft / Verify Actions
 */
const OrderWizard = {
  SPEC_INFO: {
    name: 'Human-readable project name displayed in the Orders board and Job Production strips. Defaults to your imported folder or ZIP filename.',
    pcb_id: 'Sequential workshop identifier automatically assigned across all existing Orders and Jobs (e.g. PCB-0001). Engraved onto each breakaway sheet tag during G-code generation.',
    units: 'Coordinate units used in your Gerber & Drill preview and manufacturing setup. Millimeters (mm) are standard for CNC metric collets; Inches (mil) suit imperial ECAD exports. Automatically detected on scan (%MOMM / %MOIN).',
    dimensions: 'Physical Width (X) and Length (Y) automatically extracted from your uploaded Gerber Edge_Cuts outline or copper/mask layer bounds. Converts cleanly between mm and inches when toggling Gerber Units.',
    quantity: 'Number of physical PCB units to panelize across 206x300 mm A4 copper clad sheets. Uses static per-board linear pricing: Estimated Order Total = Estimated Per Board x Quantity.',
    tool: 'ECAD software that generated your Gerbers/Excellon drills (KiCad, EasyEDA, Altium, Eagle). Used to record CAM dialect expectations in project metadata.',
    fabrication: 'Manufacturing pipeline used by DFM checks. CNC Milling validates minimum trace/space (0.3 mm / 0.8 mm) and drill bit diameters (>= 0.8 mm via threshold).',
    layers: 'Number of copper signal planes. 1-Layer mills only Top Copper + Cutout; 2-Layer includes precision 4-pin X-mirroring for Bottom Copper isolation.',
    thickness: 'FR-4 / core dielectric thickness in millimeters (mm). 1.6 mm is standard rigid PCB thickness and determines dual-sided -0.85 mm CNC perimeter cutout depth.',
    copper: 'Finished copper foil weight per square foot (1 oz = 35 um standard, 2 oz = 70 um heavy current). 2 oz adds material surcharge and deeper Z isolation cutting.',
    material: 'Base dielectric substrate. Standard FR-4 TG130-140 handles general electronics; Aluminum improves thermal dissipation; Rogers targets RF impedance.',
    solder_mask: 'Protective resin coating over copper traces. Selecting "None / Bare Copper" is Free and skips mask steps, though solder mask is strongly recommended to prevent oxidation and solder bridges. Colors update the Final Board Look live.',
    silkscreen: 'Component labels, polarity marks, and pinouts printed on the board. Selecting "None" is Free, though Silkscreen is strongly recommended to prevent assembly mistakes.',
    surface_finish: 'Plating applied to exposed solder pads. Bare Copper is untreated; HASL / LeadFree HASL coat pads in tin-solder; ENIG immersion gold gives flat gold pads for fine-pitch ICs.',
    designs: 'Total distinct PCB outlines included in one Gerber file set (Panel-in-file). Following JLCPCB extra-charge rules, more than 1 distinct design incurs an extra CAM charge.',
    extras: 'Optional special processes: Gold Fingers adds chamfer beveling surcharge; Castellated Holes adds edge half-hole milling surcharge; Remove Order Mark omits workshop tracking stamps.',
  },

  data: {
    mode: 'new',
    orderId: null,
    pcbId: '',
    importType: 'folder_picker',
    folderName: '',
    zipBase64: '',
    zipName: '',
    filesPayload: [],
    folderPreview: null,
    folderFilter: 'all',
    folderCollapsed: false,
    snippetData: null,
    _localFileMap: {},
    _isDragOver: false,
    unitsUserSelected: false,
    manualDims: false,
    manualWidthMm: null,
    manualHeightMm: null,
    openInfos: new Set(),
    dirty: false,
    _skipAutoDraftOnLeave: false,
    _pendingSpecs: null,

    // Canvas Inspection & Visual State
    previewMode: 'final',     // 'final' | 'inspect'
    viewSide: 'front',        // 'front' | 'back' | 'all'
    mirrorBySide: { front: false, back: true, all: false },
    includeOppositeSide: false,
    visibleLayers: new Set(['outline', 'copper_top', 'copper_bottom', 'mask_top', 'mask_bottom', 'silkscreen_top', 'silkscreen_bottom', 'drills']),
    selectedLayer: null,      // Pinned above layer key
    hoveredLayer: null,       // Hovered above layer key
    zoom: 1.0,
    panX: 0,
    panY: 0,
    _dragging: false,
    _dragStart: null,
    _cursorMm: null,

    scannedOrder: null,
    priceLabels: {},
    activeCurrency: 'LKR',
    activeCountry: 'Sri Lanka',
    scanning: false,
    _estTimer: null,
  },

  ALL_INSPECT_LAYERS: ['outline', 'copper_top', 'copper_bottom', 'mask_top', 'mask_bottom', 'silkscreen_top', 'silkscreen_bottom', 'drills'],
  GERBER_PREFS_KEY: 'kiblocks_gerber_inspect_prefs_v1',

  _loadGerberInspectPrefs() {
    const def = {
      previewMode: 'final',
      viewSide: 'front',
      mirrorBySide: { front: false, back: true, all: false },
      includeOppositeSide: false,
      disabledLayers: [],
    };
    try {
      const raw = localStorage.getItem(this.GERBER_PREFS_KEY);
      if (!raw) return def;
      const p = JSON.parse(raw);
      const pm = (p.previewMode === 'inspect' || p.previewMode === 'final') ? p.previewMode : 'final';
      const vs = (p.viewSide === 'front' || p.viewSide === 'back' || p.viewSide === 'all') ? p.viewSide : 'front';
      const mbs = Object.assign({}, def.mirrorBySide, (p.mirrorBySide && typeof p.mirrorBySide === 'object') ? p.mirrorBySide : {});
      return {
        previewMode: pm,
        viewSide: (pm === 'final' && vs === 'all') ? 'front' : vs,
        mirrorBySide: {
          front: !!mbs.front,
          back: mbs.back !== undefined ? !!mbs.back : true,
          all: !!mbs.all,
        },
        includeOppositeSide: !!p.includeOppositeSide,
        disabledLayers: Array.isArray(p.disabledLayers) ? p.disabledLayers.map(String) : [],
      };
    } catch (e) {
      return def;
    }
  },

  _saveGerberInspectPrefs() {
    try {
      const disabled = this.ALL_INSPECT_LAYERS.filter(k => !this.data.visibleLayers.has(k));
      localStorage.setItem(this.GERBER_PREFS_KEY, JSON.stringify({
        previewMode: this.data.previewMode,
        viewSide: this.data.viewSide,
        mirrorBySide: this.data.mirrorBySide,
        includeOppositeSide: !!this.data.includeOppositeSide,
        disabledLayers: disabled,
      }));
    } catch (e) {}
  },

  _applySavedGerberInspectPrefs() {
    const p = this._loadGerberInspectPrefs();
    const disabledSet = new Set(p.disabledLayers);
    this.data.previewMode = p.previewMode;
    this.data.viewSide = p.viewSide;
    this.data.mirrorBySide = p.mirrorBySide;
    this.data.includeOppositeSide = p.includeOppositeSide;
    this.data.visibleLayers = new Set(this.ALL_INSPECT_LAYERS.filter(k => !disabledSet.has(k)));
  },

  _isMirrorEnabledForSide(side = null) {
    const s = side || ((this.data.previewMode === 'final' && this.data.viewSide === 'all') ? 'front' : this.data.viewSide) || 'front';
    const map = this.data.mirrorBySide || { front: false, back: true, all: false };
    return (typeof map[s] === 'boolean') ? map[s] : (s === 'back');
  },

  async startNew() {
    Object.assign(this.data, {
      mode: 'new',
      orderId: null,
      pcbId: '',
      importType: 'folder_picker',
      folderName: '',
      zipBase64: '',
      zipName: '',
      filesPayload: [],
      folderPreview: null,
      folderFilter: 'all',
      folderCollapsed: false,
      snippetData: null,
      _localFileMap: {},
      _isDragOver: false,
      unitsUserSelected: false,
      manualDims: false,
      manualWidthMm: null,
      manualHeightMm: null,
      openInfos: new Set(),
      _customNameEdited: false,
      selectedLayer: null,
      hoveredLayer: null,
      zoom: 1.0,
      panX: 0,
      panY: 0,
      _cursorMm: null,
      dirty: false,
      _skipAutoDraftOnLeave: false,
      _pendingSpecs: null,
      scannedOrder: null,
      scanning: false,
    });
    this._applySavedGerberInspectPrefs();
    await this._loadDefaults();
    App.switchView('orders/new');
  },

  async openResume(orderId) {
    const ord = App.state.orders.find(o => o._id === orderId);
    if (!ord) return;
    await this._loadDefaults();
    Object.assign(this.data, {
      mode: 'reupload',
      orderId: ord._id,
      pcbId: ord.pcb_info?.pcb_id || '',
      importType: 'folder_picker',
      folderName: '',
      zipBase64: '',
      zipName: '',
      filesPayload: [],
      folderPreview: this._buildPreviewFromOrder(ord),
      folderFilter: 'all',
      folderCollapsed: false,
      snippetData: null,
      _localFileMap: {},
      _isDragOver: false,
      unitsUserSelected: true,
      manualDims: (ord.physical_specs?.auto_dims === false),
      manualWidthMm: (ord.physical_specs?.auto_dims === false) ? (ord.physical_specs?.dimensions_mm?.width ?? null) : null,
      manualHeightMm: (ord.physical_specs?.auto_dims === false) ? (ord.physical_specs?.dimensions_mm?.height ?? null) : null,
      openInfos: new Set(),
      _customNameEdited: !!(ord.project_name && ord.project_name !== (ord.pcb_info?.pcb_id || '')),
      dirty: false,
      _skipAutoDraftOnLeave: false,
      _pendingSpecs: null,
      selectedLayer: null,
      hoveredLayer: null,
      zoom: 1.0,
      panX: 0,
      panY: 0,
      _cursorMm: null,
      scannedOrder: ord,
      scanning: false,
    });
    this._applySavedGerberInspectPrefs();
    App.switchView('orders/new');
    if (ord.status === 'draft' && (ord.pcb_files?.all_files || []).length > 0) {
      this._refreshDraftCostOnResume();
    }
  },

  async _refreshDraftCostOnResume() {
    if (!this.data.orderId) return;
    try {
      const specs = this._getCurrentSpecsOrDefaults();
      const res = await fetch('/api/orders/estimate_cost', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.assign({}, specs, {
          order_id: this.data.orderId,
          pcb_id: this.data.pcbId,
          rerender_preview: false,
          _cached_kicad_layers: this.data.scannedOrder?.pcb_files?.kicad_layers,
        })),
      });
      const data = await res.json();
      if (data.success && data.order) {
        this.data.scannedOrder = data.order;
        if (data.price_labels) this.data.priceLabels = data.price_labels;
        const idx = App.state.orders.findIndex(o => o._id === data.order._id);
        if (idx >= 0) App.state.orders[idx] = data.order;
        const costEl = document.getElementById('ow-cost-card');
        if (costEl) costEl.innerHTML = this._renderCostHtml();
      }
    } catch (e) {
      console.warn('Draft resume cost refresh failed:', e);
    }
  },

  async openReupload(orderId) {
    return this.openResume(orderId);
  },

  async _loadDefaults() {
    try {
      const [pidRes, qcRes] = await Promise.all([
        fetch('/api/orders/next_pcb_id'),
        fetch('/api/quotation_config'),
      ]);
      const pidData = await pidRes.json();
      const qcData = await qcRes.json();
      this.data.pcbId = pidData.pcb_id || 'PCB-0001';
      this.data.quotationConfig = qcData.config || {};
      this.data.priceLabels = qcData.price_labels || {};
      this.data.activeCurrency = qcData.active_currency || 'LKR';
      this.data.activeCountry = qcData.active_country || 'Sri Lanka';
    } catch (e) {
      console.warn('OrderWizard defaults error:', e);
    }
  },

  _getCatalogOptions(groupName, fallbackItems = []) {
    const cat = this.data.priceLabels?.catalog || this.data.quotationConfig?.option_catalog || {};
    const list = Array.isArray(cat[groupName]) && cat[groupName].length ? cat[groupName] : fallbackItems;
    const enabled = list.filter(it => it.enabled !== false);
    return enabled.length || groupName === 'extras' ? enabled : list;
  },

  _getAllCatalogOptions(groupName, fallbackItems = []) {
    const cat = this.data.priceLabels?.catalog || this.data.quotationConfig?.option_catalog || {};
    return Array.isArray(cat[groupName]) && cat[groupName].length ? cat[groupName] : fallbackItems;
  },

  _pickValidOption(groupName, currentVal, fallbackItems = []) {
    const opts = this._getCatalogOptions(groupName, fallbackItems);
    if (!opts.length) return currentVal;
    const match = opts.find(o => String(o.key).toLowerCase() === String(currentVal || '').toLowerCase());
    return match ? String(match.key) : String(opts[0].key);
  },

  _buildPreviewFromOrder(ord) {
    if (!ord || !ord.pcb_files) return null;
    const pf = ord.pcb_files;
    if (pf.file_details && pf.source_summary) {
      return {
        source_summary: pf.source_summary,
        file_details: pf.file_details,
        layers: pf.layers || {},
        drills: pf.drills || {},
        subfolders: [],
        is_pre_scan: false,
      };
    }
    const allFiles = pf.all_files || [];
    const fileDetails = allFiles.map(fp => {
      const roleInfo = this._guessRoleClient(fp);
      const clean = fp.replace(/\\/g, '/');
      const idx = clean.lastIndexOf('/');
      return {
        path: clean,
        stored_file: fp,
        name: idx >= 0 ? clean.slice(idx + 1) : clean,
        subfolder: idx >= 0 ? clean.slice(0, idx) : '/',
        size_bytes: 0,
        role: roleInfo.role,
        role_label: roleInfo.role_label,
        category: roleInfo.category,
      };
    });
    return {
      source_summary: {
        import_type: 'saved',
        source_label: ord.project_name || ord._id,
        total_files: fileDetails.length,
        total_bytes: 0,
        gerber_count: fileDetails.filter(f => f.category === 'gerber').length,
        drill_count: fileDetails.filter(f => f.category === 'drill').length,
      },
      file_details: fileDetails,
      layers: pf.layers || {},
      drills: pf.drills || {},
      subfolders: [],
      is_pre_scan: false,
    };
  },

  _guessRoleClient(filepath) {
    const fn = String(filepath || '').split(/[\\/]/).pop().toLowerCase();
    if (fn.includes('edge_cuts') || fn.includes('boardoutline') || fn.endsWith('.gko') || fn.endsWith('.gm1')) {
      return { role: 'outline', role_label: 'Edge Cuts / Outline', category: 'gerber' };
    }
    if (fn.includes('f_cu') || fn.includes('toplayer') || fn.endsWith('.gtl')) {
      return { role: 'copper_top', role_label: 'Top Copper (F.Cu)', category: 'gerber' };
    }
    if (fn.includes('b_cu') || fn.includes('bottomlayer') || fn.endsWith('.gbl')) {
      return { role: 'copper_bottom', role_label: 'Bottom Copper (B.Cu)', category: 'gerber' };
    }
    if (fn.includes('f_mask') || fn.includes('topsoldermask') || fn.endsWith('.gts')) {
      return { role: 'mask_top', role_label: 'Top Solder Mask', category: 'gerber' };
    }
    if (fn.includes('b_mask') || fn.includes('bottomsoldermask') || fn.endsWith('.gbs')) {
      return { role: 'mask_bottom', role_label: 'Bottom Mask', category: 'gerber' };
    }
    if (fn.includes('f_silk') || fn.includes('topsilkscreen') || fn.endsWith('.gto')) {
      return { role: 'silkscreen_top', role_label: 'Top Silkscreen', category: 'gerber' };
    }
    if (fn.includes('b_silk') || fn.includes('bottomsilkscreen') || fn.endsWith('.gbo')) {
      return { role: 'silkscreen_bottom', role_label: 'Bottom Silkscreen', category: 'gerber' };
    }
    if (fn.endsWith('.drl') || fn.endsWith('.xln') || fn.endsWith('.exc') || (fn.includes('drill') && fn.endsWith('.txt'))) {
      if (fn.includes('drl_map') || fn.includes('drill_report')) {
        return { role: 'other', role_label: 'Drill Report / Map', category: 'other' };
      }
      const isNpth = fn.includes('npth') || fn.includes('non_plated') || fn.includes('nonplated');
      return { role: isNpth ? 'drill_npth' : 'drill_pth', role_label: isNpth ? 'NPTH Drill' : 'PTH Drill', category: 'drill' };
    }
    if (fn.includes('paste') || fn.endsWith('.gtp') || fn.endsWith('.gbp')) {
      return { role: 'paste', role_label: 'Solder Paste', category: 'gerber' };
    }
    if (fn.endsWith('.gbrjob')) return { role: 'gbrjob', role_label: 'Gerber Job Metadata', category: 'meta' };
    if (fn.endsWith('.json')) return { role: 'metadata_json', role_label: 'Project Metadata JSON', category: 'meta' };
    if (fn.endsWith('.gbr') || fn.endsWith('.ger')) return { role: 'extra_gerber', role_label: 'Gerber File', category: 'gerber' };
    return { role: 'other', role_label: 'Auxiliary File', category: 'other' };
  },

  _buildClientFolderPreview(filesList, importType, sourceLabel) {
    const layers = {
      outline: { present: false },
      copper_top: { present: false },
      copper_bottom: { present: false },
      mask_top: { present: false },
      mask_bottom: { present: false },
      silkscreen_top: { present: false },
      silkscreen_bottom: { present: false },
    };
    const drills = {};
    let totalBytes = 0;

    const fileDetails = filesList.map(f => {
      const rel = (f.webkitRelativePath || f.relative_path || f.name || '').replace(/\\/g, '/').replace(/^\/+/, '');
      const base = rel.split('/').pop();
      const idx = rel.lastIndexOf('/');
      const sub = idx >= 0 ? rel.slice(0, idx) : '/';
      const info = this._guessRoleClient(base);
      const sz = f.size || 0;
      totalBytes += sz;
      if (layers[info.role]) layers[info.role].present = true;
      if (info.role.startsWith('drill_')) {
        const baseRole = info.role.replace('drill_', '');
        let key = baseRole;
        let idx = 2;
        while (Object.prototype.hasOwnProperty.call(drills, key)) {
          key = `${baseRole}_${idx}`;
          idx += 1;
        }
        drills[key] = { file: base, plated: baseRole === 'pth' };
      }
      return {
        path: rel,
        stored_file: base,
        name: base,
        subfolder: sub,
        size_bytes: sz,
        role: info.role,
        role_label: info.role_label,
        category: info.category,
      };
    });

    return {
      source_summary: {
        import_type: importType,
        source_label: sourceLabel,
        total_files: fileDetails.length,
        total_bytes: totalBytes,
        gerber_count: fileDetails.filter(f => f.category === 'gerber').length,
        drill_count: fileDetails.filter(f => f.category === 'drill').length,
      },
      file_details: fileDetails,
      layers,
      drills,
      subfolders: [],
      is_pre_scan: true,
    };
  },

  _formatBytes(bytes) {
    const b = Number(bytes) || 0;
    if (b === 0) return '-';
    if (b < 1024) return `${b} B`;
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${(b / (1024 * 1024)).toFixed(2)} MB`;
  },

  _getCurrentSpecsOrDefaults() {
    const d = this.data;
    const ord = d.scannedOrder;
    return ord ? {
      project_name: ord.project_name,
      quantity: ord.pcb_info?.batch?.quantity ?? 5,
      tool_used: ord.pcb_info?.tool_used || 'KiCad',
      units: ord.pcb_info?.units || 'mm',
      detected_units: ord.pcb_info?.detected_units || ord.pcb_files?.detected_units || null,
      dimensions_mm: (this.data.manualDims && this.data.manualWidthMm > 0.5 && this.data.manualHeightMm > 0.5)
        ? { width: this.data.manualWidthMm, height: this.data.manualHeightMm }
        : (ord.physical_specs?.dimensions_mm || null),
      gerber_dimensions_mm: ord.physical_specs?.gerber_dimensions_mm || ord.physical_specs?.dimensions_mm || null,
      auto_dims: (ord.physical_specs?.auto_dims !== false) && !this.data.manualDims,
      fabrication_method: ord.pcb_info?.fabrication_method || 'CNC Milling',
      distinct_designs: ord.pcb_info?.distinct_designs ?? 1,
      without_producer_mark: !!ord.pcb_info?.without_producer_mark,
      layer_count: ord.physical_specs?.layer_count ?? 2,
      thickness_mm: String(ord.physical_specs?.thickness_mm ?? 1.6),
      material: ord.physical_specs?.material || 'FR-4 Standard TG130-140',
      copper_weight: ord.physical_specs?.copper_weight || '1oz',
      surface_finish: ord.physical_specs?.surface_finish || 'LeadFree_HASL',
      gold_fingers: !!ord.physical_specs?.gold_fingers,
      castellated_holes: !!ord.physical_specs?.castellated_holes,
      custom_extras: Array.isArray(ord.physical_specs?.custom_extras) ? ord.physical_specs.custom_extras : [],
      solder_mask_color: ord.visual_specs?.solder_mask_color || 'green',
      silkscreen_color: ord.visual_specs?.silkscreen_color || 'white',
    } : (this.data._pendingSpecs || {
      project_name: d.pcbId || 'PCB-0001',
      quantity: 5,
      tool_used: 'KiCad',
      units: 'mm',
      detected_units: null,
      dimensions_mm: null,
      gerber_dimensions_mm: null,
      auto_dims: true,
      fabrication_method: 'CNC Milling',
      distinct_designs: 1,
      without_producer_mark: false,
      layer_count: 2,
      thickness_mm: '1.6',
      material: 'FR-4 Standard TG130-140',
      copper_weight: '1oz',
      surface_finish: 'LeadFree_HASL',
      gold_fingers: false,
      castellated_holes: false,
      custom_extras: [],
      solder_mask_color: 'green',
      silkscreen_color: 'white',
    });
  },

  _specRowHtml(key, title, subtitleHtml, controlHtml, extraRowClass = '') {
    const isOpen = this.data.openInfos.has(key);
    const infoText = this.SPEC_INFO[key] || '';
    return `
      <div class="spec-row-wrap ${extraRowClass}">
        <div class="spec-row">
          <div class="spec-meta">
            <div class="spec-label-line">
              <span>${title}</span>
              ${infoText ? `
                <button type="button" class="info-tip-btn ${isOpen ? 'active' : ''}" onclick="OrderWizard.toggleInfo('${key}')" title="${App.esc(infoText)}" aria-label="More information about ${title}">
                  <span data-icon="info"></span>
                </button>
              ` : ''}
            </div>
            ${subtitleHtml ? `<div class="field-hint">${subtitleHtml}</div>` : ''}
          </div>
          <div class="spec-control">
            ${controlHtml}
          </div>
        </div>
        ${infoText ? `
          <div id="info-drawer-${key}" class="spec-info-drawer ${isOpen ? '' : 'hidden'}">
            ${App.esc(infoText)}
          </div>
        ` : ''}
      </div>
    `;
  },

  toggleInfo(key) {
    if (this.data.openInfos.has(key)) this.data.openInfos.delete(key);
    else this.data.openInfos.add(key);
    const el = document.getElementById(`info-drawer-${key}`);
    if (el) el.classList.toggle('hidden', !this.data.openInfos.has(key));
    const btn = el?.previousElementSibling?.querySelector('.info-tip-btn');
    if (btn) btn.classList.toggle('active', this.data.openInfos.has(key));
  },

  renderPage(vp) {
    if (!this.data._inspectPrefsHydrated) {
      this._applySavedGerberInspectPrefs();
      this.data._inspectPrefsHydrated = true;
    }
    const d = this.data;
    const ord = d.scannedOrder;
    const pl = d.priceLabels || {};
    const mLbl = pl.mask || {};
    const sLbl = pl.silk || {};
    const fLbl = pl.finish || {};
    const cLbl = pl.copper || {};
    const tLbl = pl.thickness || {};
    const exLbl = pl.extras || {};

    const specs = this._getCurrentSpecsOrDefaults();
    const optText = (label, price) => (price && price !== 'Free' ? `${label} (${price})` : `${label} (Free)`);

    const defaultMaskFallback = [
      { key: 'none', label: 'None (Bare Copper)', hex: '#c4b276', formatted_cost: 'Free', enabled: true },
      { key: 'green', label: 'Green', hex: '#156c3e', formatted_cost: 'Free', enabled: true },
      { key: 'black', label: 'Black', hex: '#1c1e24', formatted_cost: mLbl.black || '+Rs. 180', enabled: true },
      { key: 'red', label: 'Red', hex: '#991b1b', formatted_cost: mLbl.red || '+Rs. 120', enabled: true },
      { key: 'blue', label: 'Blue', hex: '#1e40af', formatted_cost: mLbl.blue || '+Rs. 120', enabled: true },
    ];
    const defaultSilkFallback = [
      { key: 'none', label: 'None (No Ink)', hex: '#94a3b8', formatted_cost: sLbl.none || 'Free', enabled: true },
      { key: 'white', label: 'White', hex: '#f8fafc', formatted_cost: sLbl.white || 'Free', enabled: true },
      { key: 'black', label: 'Black', hex: '#1f2328', formatted_cost: sLbl.black || '', enabled: true },
    ];
    const defaultFinishFallback = [
      { key: 'Bare_Copper', label: 'Bare Copper', hex: '#da802a', formatted_cost: fLbl.Bare_Copper || 'Free', enabled: true },
      { key: 'HASL', label: 'HASL (Leaded)', hex: '#d4dce4', formatted_cost: fLbl.HASL || '', enabled: true },
      { key: 'LeadFree_HASL', label: 'LeadFree HASL', hex: '#dfe7ef', formatted_cost: fLbl.LeadFree_HASL || '', enabled: true },
      { key: 'ENIG', label: 'ENIG Immersion Gold', hex: '#e8ba44', formatted_cost: fLbl.ENIG || '', enabled: true },
    ];
    const defaultLayersFallback = [
      { key: '1', label: '1 Layer', multiplier: 0.7, formatted_cost: 'Free', enabled: true },
      { key: '2', label: '2 Layers', multiplier: 1.0, formatted_cost: 'Free', enabled: true },
      { key: '4', label: '4 Layers', multiplier: 2.4, formatted_cost: 'Free', enabled: true },
    ];
    const defaultThickFallback = ['0.8', '1.0', '1.2', '1.6', '2.0'].map(k => ({
      key: k, label: `${k} mm`, formatted_cost: tLbl[k] || 'Free', enabled: true,
    }));
    const defaultCopperFallback = [
      { key: '1oz', label: '1 oz (35 µm)', formatted_cost: cLbl['1oz'] || 'Free', enabled: true },
      { key: '2oz', label: '2 oz (70 µm)', formatted_cost: cLbl['2oz'] || '', enabled: true },
    ];
    const defaultMaterialFallback = [
      { key: 'FR-4 Standard TG130-140', label: 'FR-4 Standard TG130-140', formatted_cost: 'Free', enabled: true },
      { key: 'Aluminum Substrate', label: 'Aluminum Substrate', formatted_cost: '', enabled: true },
      { key: 'Rogers High-Freq', label: 'Rogers High-Freq', formatted_cost: '', enabled: true },
    ];
    const defaultFabFallback = [
      { key: 'CNC Milling', label: 'CNC Milling (A4 Sheet)', formatted_cost: 'Free', enabled: true },
    ];
    const defaultToolsFallback = ['KiCad', 'EasyEDA', 'Altium Designer', 'Eagle', 'Other'].map(t => ({
      key: t, label: t, formatted_cost: 'Free', enabled: true,
    }));

    const maskOpts = this._getCatalogOptions('solder_mask', defaultMaskFallback);
    const silkOpts = this._getCatalogOptions('silkscreen', defaultSilkFallback);
    const finishOpts = this._getCatalogOptions('surface_finish', defaultFinishFallback);
    const layerOpts = this._getCatalogOptions('layers', defaultLayersFallback);
    const thickOpts = this._getCatalogOptions('thickness', defaultThickFallback);
    const copperOpts = this._getCatalogOptions('copper_weight', defaultCopperFallback);
    const materialOpts = this._getCatalogOptions('materials', defaultMaterialFallback);
    const fabOpts = this._getCatalogOptions('fabrication_methods', defaultFabFallback);
    const toolOpts = this._getCatalogOptions('ecad_tools', defaultToolsFallback);
    const extrasList = this._getAllCatalogOptions('extras', [
      { key: 'extra_design', label: 'Extra Design in Gerber (>1)', formatted_cost: exLbl.extra_design || '', enabled: true },
      { key: 'gold_fingers', label: 'Gold Fingers', formatted_cost: exLbl.gold_fingers || '', enabled: true },
      { key: 'castellated_holes', label: 'Castellated Holes', formatted_cost: exLbl.castellated || '', enabled: true },
      { key: 'without_producer_mark', label: 'Remove Order Mark', formatted_cost: exLbl.remove_mark || '', enabled: true },
    ]);
    const extraByKey = Object.fromEntries(extrasList.map(x => [x.key, x]));
    const customExtraOpts = extrasList.filter(x =>
      !['extra_design', 'gold_fingers', 'castellated_holes', 'without_producer_mark'].includes(x.key) && x.enabled !== false
    );

    // Ensure currently displayed values belong to active enabled catalog entries
    specs.solder_mask_color = this._pickValidOption('solder_mask', specs.solder_mask_color, defaultMaskFallback);
    specs.silkscreen_color = this._pickValidOption('silkscreen', specs.silkscreen_color, defaultSilkFallback);
    const activeMaskObj = maskOpts.find(x => String(x.key).toLowerCase() === String(specs.solder_mask_color).toLowerCase());
    specs.silkscreen_color = this._resolveSilkForMask(
      specs.solder_mask_color,
      activeMaskObj,
      specs.silkscreen_color,
      silkOpts
    );
    specs.surface_finish = this._pickValidOption('surface_finish', specs.surface_finish, defaultFinishFallback);
    specs.layer_count = this._pickValidOption('layers', String(specs.layer_count), defaultLayersFallback);
    specs.thickness_mm = this._pickValidOption('thickness', String(specs.thickness_mm), defaultThickFallback);
    specs.copper_weight = this._pickValidOption('copper_weight', specs.copper_weight, defaultCopperFallback);
    specs.material = this._pickValidOption('materials', specs.material, defaultMaterialFallback);
    specs.fabrication_method = this._pickValidOption('fabrication_methods', specs.fabrication_method, defaultFabFallback);
    specs.tool_used = this._pickValidOption('ecad_tools', specs.tool_used, defaultToolsFallback);

    vp.innerHTML = `
      <div class="page-container" style="max-width:1380px;">
        <div class="order-hub-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <span class="mode-badge mode-badge-order" style="margin-bottom:4px;">Order Management · Gerber Intake &amp; Quoting</span>
            <h1 class="page-h1">${d.mode === 'reupload' ? 'Re-upload Gerbers &amp; Re-Verify Order' : 'Create PCB Order'}</h1>
            <p class="page-desc">Import Gerber &amp; Drill folders, configure Board Specifications with real-time canvas previews, inspect any Gerber layer, and confirm.</p>
          </div>
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span class="pill pill-design_verified mono">Auto ID: ${App.esc(d.pcbId || 'PCB-0001')}</span>
            <button type="button" class="btn btn-secondary btn-sm" onclick="App.switchView('orders')">
              <span data-icon="arrowLeft"></span><span>Back to Orders</span>
            </button>
          </div>
        </div>

        <div class="split-create-order">
          <!-- LEFT COLUMN: 1. SOURCE & FOLDER PREVIEW + 2. BOARD SPECIFICATIONS -->
          <div style="display:flex; flex-direction:column; gap:16px;">
            <!-- 1. Gerber & Drill Source -->
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
                <h3 style="margin:0; font-size:15px; font-weight:600;">1. Gerber &amp; Drill Source</h3>
                ${d.scanning ? `<span class="pill pill-in_production">Scanning Files...</span>` : (ord ? `<span class="pill pill-design_verified">${(ord.pcb_files?.all_files || []).length} files imported</span>` : (d.folderPreview ? `<span class="pill pill-testing_inspection">Previewing Folder</span>` : `<span class="pill pill-draft">Waiting for files</span>`))}
              </div>

              <div class="source-tabs">
                <button type="button" class="source-tab-btn ${d.importType === 'folder_picker' ? 'active' : ''}" onclick="OrderWizard.setSourceTab('folder_picker')">
                  <span style="display:flex; align-items:center; gap:6px; font-weight:600; font-size:13px;"><span data-icon="folder"></span>Folder Import</span>
                  <span class="field-hint">Select folder or enter path</span>
                </button>
                <button type="button" class="source-tab-btn ${d.importType === 'zip_base64' ? 'active' : ''}" onclick="OrderWizard.setSourceTab('zip_base64')">
                  <span style="display:flex; align-items:center; gap:6px; font-weight:600; font-size:13px;"><span data-icon="upload"></span>Upload .ZIP</span>
                  <span class="field-hint">KiCad / EasyEDA archive</span>
                </button>
                <button type="button" class="source-tab-btn ${d.importType === 'files_base64' ? 'active' : ''}" onclick="OrderWizard.setSourceTab('files_base64')">
                  <span style="display:flex; align-items:center; gap:6px; font-weight:600; font-size:13px;"><span data-icon="layers"></span>Select Files</span>
                  <span class="field-hint">Multiple .gbr / .drl files</span>
                </button>
              </div>

              ${d.importType === 'folder_picker' ? `
                <div class="source-dropzone ${d._isDragOver ? 'drag-over' : ''}"
                     ondragover="OrderWizard.onDragOver(event)"
                     ondragleave="OrderWizard.onDragLeave(event)"
                     ondrop="OrderWizard.onDrop(event)">
                  <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
                    <label class="btn btn-primary" style="cursor:pointer;">
                      <span data-icon="folder"></span><span>Select Gerber Folder...</span>
                      <input id="ow-folder-picker" type="file" webkitdirectory directory multiple class="hidden" onchange="OrderWizard.onFolderPicked(event)">
                    </label>
                    <span class="field-hint">Choose or drop a Gerber folder to preview its contents &amp; scan layers</span>
                  </div>
                  <div style="border-top:1px solid var(--border-hairline); padding-top:10px;">
                    <label class="field-label" for="ow-custom-folder">Or enter Custom Server Folder Path</label>
                    <div style="display:flex; gap:8px; margin-top:4px; flex-wrap:wrap;">
                      <input id="ow-custom-folder" type="text" class="input mono" style="flex:1; min-width:190px;" placeholder="e.g. . or ./project01 or /home/user/gerbers" value="${App.esc(d.folderName)}" onkeydown="if(event.key==='Enter'){event.preventDefault();OrderWizard.previewServerFolder();}">
                      <button type="button" class="btn btn-secondary" onclick="OrderWizard.previewServerFolder()">Preview Folder</button>
                      <button type="button" class="btn btn-primary" onclick="OrderWizard.scanServerFolder()">Scan &amp; Load</button>
                    </div>
                  </div>
                </div>
              ` : d.importType === 'zip_base64' ? `
                <div class="source-dropzone ${d._isDragOver ? 'drag-over' : ''}"
                     ondragover="OrderWizard.onDragOver(event)"
                     ondragleave="OrderWizard.onDragLeave(event)"
                     ondrop="OrderWizard.onDrop(event)">
                  <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
                    <label class="btn btn-primary" style="cursor:pointer;">
                      <span data-icon="upload"></span><span>Choose Gerber .ZIP Archive</span>
                      <input id="ow-zip-file" type="file" accept=".zip" class="hidden" onchange="OrderWizard.onZipPicked(event)">
                    </label>
                    <span class="field-hint mono">${App.esc(d.zipName || 'Drop or pick a KiCad / EasyEDA .zip archive')}</span>
                  </div>
                </div>
              ` : `
                <div class="source-dropzone ${d._isDragOver ? 'drag-over' : ''}"
                     ondragover="OrderWizard.onDragOver(event)"
                     ondragleave="OrderWizard.onDragLeave(event)"
                     ondrop="OrderWizard.onDrop(event)">
                  <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
                    <label class="btn btn-primary" style="cursor:pointer;">
                      <span data-icon="upload"></span><span>Select Multiple Gerber &amp; Drill Files</span>
                      <input id="ow-multi-files" type="file" multiple accept=".gbr,.gtl,.gbl,.gts,.gbs,.gto,.gbo,.gko,.gm1,.drl,.xln,.txt,.gbrjob,.json" class="hidden" onchange="OrderWizard.onMultiPicked(event)">
                    </label>
                    <span class="field-hint mono">${d.filesPayload.length ? `${d.filesPayload.length} file(s) staged` : 'Drop or pick Top/Bottom Copper, Mask, Silkscreen, Edge Cuts & Drill files'}</span>
                  </div>
                </div>
              `}

              <div id="ow-folder-preview-host">
                ${this._renderFolderPreviewHtml()}
              </div>
            </div>

            <!-- 2. Board Specifications (One Setting Below Another + Highlighted Quantity + Info Icons) -->
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:12px;">
                <h3 style="margin:0; font-size:15px; font-weight:600;">2. Board Specifications</h3>
                <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                  <button type="button" class="btn btn-ghost btn-sm" style="height:24px; padding:0 8px; font-size:11.5px; color:var(--accent);" onclick="App.switchView('quotation')" title="Add custom finishes, thicknesses, layers, colors &amp; rates">+ Add / Edit Types</button>
                  <span id="ow-active-qty-pill" class="unit-highlight-badge">
                    Quantity: ${specs.quantity} pcs
                  </span>
                </div>
              </div>

              <!-- Prominent RED alert when Solder Mask or Silkscreen is set to None -->
              <div id="ow-mask-silk-alert" class="alert-red-strong mb-4 ${(specs.solder_mask_color === 'none' || specs.silkscreen_color === 'none') ? '' : 'hidden'}">
                <span data-icon="alert" style="flex-shrink:0; margin-top:2px;"></span>
                <div>
                  <strong>Recommendation Warning:</strong> You disabled Solder Mask and/or Silkscreen (Free).
                  We strongly recommend keeping both <strong>Solder Mask</strong> (protects copper from oxidation &amp; solder bridges)
                  and <strong>Silkscreen</strong> (component references &amp; polarity markings) enabled.
                </div>
              </div>

              <div class="spec-list">
                ${this._specRowHtml(
                  'name',
                  'Order / Board Name',
                  'Defaults to the PCB ID (editable)',
                  `<input id="ow-name" type="text" class="input" placeholder="e.g. ${App.esc(d.pcbId || 'PCB-0001')}" value="${App.esc(specs.project_name || d.pcbId || 'PCB-0001')}" oninput="OrderWizard.onNameInput()">`
                )}

                ${this._specRowHtml(
                  'pcb_id',
                  'PCB ID',
                  'Auto-generated sequentially from DB',
                  `<input id="ow-pcb-id" type="text" class="input mono" readonly style="max-width:160px; background:var(--bg-elevated); font-weight:700;" value="${App.esc(d.pcbId)}">`
                )}

                ${this._specRowHtml(
                  'quantity',
                  'PCB Quantity',
                  'Number of boards (Order Total = Per Board &times; Quantity)',
                  `<div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; justify-content:flex-end;">
                    <div class="segmented" style="margin-right:2px; height:auto; flex-wrap:wrap;">
                      ${[1, 2, 5, 10, 20, 50].map(q => `<button type="button" class="seg-btn mono ${Number(specs.quantity) === q ? 'active' : ''}" data-qty-preset="${q}" onclick="OrderWizard.selectQty(${q})">${q}</button>`).join('')}
                    </div>
                    <input id="ow-qty" type="number" min="1" class="input mono" style="max-width:96px; font-weight:700; border-color:var(--accent);" value="${specs.quantity}" oninput="OrderWizard.onSpecChanged()">
                    <span class="unit-highlight-badge">pcs</span>
                  </div>`,
                  'spec-row-units'
                )}

                ${this._specRowHtml(
                  'units',
                  'Gerber Units',
                  specs.detected_units
                    ? `File header detected: <strong class="mono">${specs.detected_units === 'inch' ? 'INCH (%MOIN)' : 'MM (%MOMM)'}</strong>`
                    : 'Design coordinate units',
                  `<div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; justify-content:flex-end;">
                    <input type="hidden" id="ow-units" value="${App.esc(specs.units)}">
                    <div class="segmented">
                      <button type="button" id="btn-unit-mm" class="seg-btn ${specs.units === 'mm' ? 'active' : ''}" onclick="OrderWizard.selectUnits('mm')">mm (Millimeters)</button>
                      <button type="button" id="btn-unit-inch" class="seg-btn ${specs.units === 'inch' ? 'active' : ''}" onclick="OrderWizard.selectUnits('inch')">inch (Inches / mil)</button>
                    </div>
                  </div>`
                )}

                ${(() => {
                  const rawDims = specs.dimensions_mm;
                  const gDims = specs.gerber_dimensions_mm;
                  const isIn = specs.units === 'inch';
                  const fmtV = v => (v != null && Number(v) > 0 ? (isIn ? (Number(v) / 25.4).toFixed(3) : Number(v).toFixed(2)) : '');
                  const wVal = rawDims ? fmtV(rawDims.width) : '';
                  const hVal = rawDims ? fmtV(rawDims.height) : '';
                  const isMan = specs.auto_dims === false;
                  const dimSub = gDims
                    ? `<span id="ow-dim-source-hint">Allocated from Gerber (<strong class="mono">${Number(gDims.width).toFixed(2)} &times; ${Number(gDims.height).toFixed(2)} mm</strong>)${isMan ? ' &middot; <span style="color:var(--accent);">Manual override</span> <button type="button" class="btn btn-ghost btn-sm" style="height:20px; padding:0 6px; font-size:11px;" onclick="OrderWizard.resetDimsToGerber()">Use Gerber Size</button>' : ''}</span>`
                    : `<span id="ow-dim-source-hint">Auto-allocated from Gerber outline / bounds upon upload</span>`;
                  return this._specRowHtml(
                    'dimensions',
                    'Board Width &amp; Length',
                    dimSub,
                    `<div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; justify-content:flex-end;">
                      <input id="ow-dim-w" type="number" step="0.01" min="1" class="input mono" style="max-width:96px;" placeholder="Width" value="${App.esc(wVal)}" oninput="OrderWizard.onDimensionInput()">
                      <span class="field-hint mono">&times;</span>
                      <input id="ow-dim-h" type="number" step="0.01" min="1" class="input mono" style="max-width:96px;" placeholder="Length" value="${App.esc(hVal)}" oninput="OrderWizard.onDimensionInput()">
                      <span id="ow-dim-unit-badge" class="unit-highlight-badge">${isIn ? 'in' : 'mm'}</span>
                    </div>`
                  );
                })()}

                ${this._specRowHtml(
                  'tool',
                  'ECAD Tool',
                  'Gerber / drill generator software',
                  `<select id="ow-tool" class="select" onchange="OrderWizard.onSpecChanged()">
                    ${toolOpts.map(t => `<option value="${App.esc(t.key)}" ${specs.tool_used === t.key ? 'selected' : ''}>${App.esc(t.formatted_cost && t.formatted_cost !== 'Free' ? `${t.label} (${t.formatted_cost})` : t.label)}</option>`).join('')}
                  </select>`
                )}

                ${this._specRowHtml(
                  'fabrication',
                  'Fabrication Method',
                  'CNC isolation routing &amp; drilling pipeline',
                  `<select id="ow-fab" class="select" onchange="OrderWizard.onSpecChanged()">
                    ${fabOpts.map(fb => `<option value="${App.esc(fb.key)}" ${specs.fabrication_method === fb.key ? 'selected' : ''}>${App.esc(fb.formatted_cost && fb.formatted_cost !== 'Free' ? `${fb.label} (${fb.formatted_cost})` : fb.label)}</option>`).join('')}
                  </select>`
                )}

                ${this._specRowHtml(
                  'layers',
                  'Copper Layers',
                  'Number of routed copper planes',
                  `<select id="ow-layers" class="select" onchange="OrderWizard.onSpecChanged()">
                    ${layerOpts.map(l => {
                      const mult = l.multiplier != null ? ` (${l.multiplier}x)` : '';
                      const addon = l.formatted_cost && l.formatted_cost !== 'Free' ? ` ${l.formatted_cost}` : '';
                      return `<option value="${App.esc(l.key)}" ${String(specs.layer_count) === String(l.key) ? 'selected' : ''}>${App.esc(l.label)}${mult}${addon}</option>`;
                    }).join('')}
                  </select>`
                )}

                ${this._specRowHtml(
                  'thickness',
                  'Board Thickness',
                  'Rigid FR-4 core height',
                  `<select id="ow-thickness" class="select" onchange="OrderWizard.onSpecChanged()">
                    ${thickOpts.map(t => `<option value="${App.esc(t.key)}" ${String(specs.thickness_mm) === String(t.key) ? 'selected' : ''}>${App.esc(optText(t.label, t.formatted_cost || tLbl[t.key]))}</option>`).join('')}
                  </select>
                  <span class="unit-highlight-badge">mm</span>
                  <span class="opt-price" id="lbl-thick-cur">${App.esc((thickOpts.find(x => String(x.key) === String(specs.thickness_mm))?.formatted_cost) || tLbl[specs.thickness_mm] || 'Free')}</span>`
                )}

                ${this._specRowHtml(
                  'copper',
                  'Copper Weight',
                  'Foil thickness per sq ft',
                  `<select id="ow-cu" class="select" onchange="OrderWizard.onSpecChanged()">
                    ${copperOpts.map(c => `<option value="${App.esc(c.key)}" ${specs.copper_weight === c.key ? 'selected' : ''}>${App.esc(optText(c.label, c.formatted_cost || cLbl[c.key]))}</option>`).join('')}
                  </select>
                  <span class="unit-highlight-badge">oz / µm</span>
                  <span class="opt-price" id="lbl-cu-cur">${App.esc((copperOpts.find(x => x.key === specs.copper_weight)?.formatted_cost) || cLbl[specs.copper_weight] || 'Free')}</span>`
                )}

                ${this._specRowHtml(
                  'material',
                  'Base Material',
                  'Core PCB laminate type',
                  `<select id="ow-mat" class="select" onchange="OrderWizard.onSpecChanged()">
                    ${materialOpts.map(m => `<option value="${App.esc(m.key)}" ${specs.material === m.key ? 'selected' : ''}>${App.esc(optText(m.label, m.formatted_cost || 'Free'))}</option>`).join('')}
                  </select>`
                )}

                ${this._specRowHtml(
                  'solder_mask',
                  'Solder Mask Color',
                  `Protective coating (<span id="lbl-mask-cur" class="mono">${App.esc((maskOpts.find(x => x.key === specs.solder_mask_color)?.formatted_cost) || mLbl[specs.solder_mask_color] || 'Free')}</span>) — updates preview live`,
                  `<input type="hidden" id="ow-mask" value="${App.esc(specs.solder_mask_color)}">
                   <div class="swatch-grid">
                     ${maskOpts.map(sw => {
                       const priceTxt = sw.formatted_cost || mLbl[sw.key] || 'Free';
                       return `
                         <button type="button" class="swatch-btn ${specs.solder_mask_color === sw.key ? 'active' : ''}" data-mask-val="${App.esc(sw.key)}" onclick="OrderWizard.selectMask('${App.esc(sw.key)}')">
                           <span class="swatch-dot" style="background:${App.esc(sw.hex || '#156c3e')};"></span>
                           <span>${App.esc(sw.label)}</span>
                           <span class="opt-price">${App.esc(priceTxt)}</span>
                         </button>
                       `;
                     }).join('')}
                   </div>`
                )}

                ${this._specRowHtml(
                  'silkscreen',
                  'Silkscreen Legend',
                  `Component markings (<span id="lbl-silk-cur" class="mono">${App.esc((silkOpts.find(x => x.key === specs.silkscreen_color)?.formatted_cost) || sLbl[specs.silkscreen_color] || 'Free')}</span>) &middot; <span id="ow-silk-contrast-note">${App.esc(this._silkContrastHintText(specs.solder_mask_color, activeMaskObj, specs.silkscreen_color))}</span>`,
                  `<input type="hidden" id="ow-silk" value="${App.esc(specs.silkscreen_color)}">
                   <div class="swatch-grid">
                     ${silkOpts.map(sk => {
                       const priceTxt = sk.formatted_cost || sLbl[sk.key] || 'Free';
                       const disContrast = this._isSilkDisabledForMask(specs.solder_mask_color, activeMaskObj, sk, silkOpts);
                       return `
                         <button type="button" class="swatch-btn ${specs.silkscreen_color === sk.key ? 'active' : ''}" data-silk-val="${App.esc(sk.key)}" ${disContrast ? 'disabled title="Insufficient contrast against selected solder mask"' : ''} onclick="OrderWizard.selectSilk('${App.esc(sk.key)}')">
                           ${sk.key !== 'none' ? `<span class="swatch-dot" style="background:${App.esc(sk.hex || '#f8fafc')};"></span>` : ''}
                           <span>${App.esc(sk.label)}</span>
                           <span class="opt-price">${App.esc(priceTxt)}</span>
                         </button>
                       `;
                     }).join('')}
                   </div>`
                )}

                ${this._specRowHtml(
                  'surface_finish',
                  'Surface Finish',
                  'Exposed pad metalization — updates pads live',
                  `<select id="ow-finish" class="select" onchange="OrderWizard.onVisualSpecChanged()">
                    ${finishOpts.map(f => `<option value="${App.esc(f.key)}" ${specs.surface_finish === f.key ? 'selected' : ''}>${App.esc(optText(f.label, f.formatted_cost || fLbl[f.key]))}</option>`).join('')}
                  </select>
                  <span class="opt-price" id="lbl-finish-cur">${App.esc((finishOpts.find(x => x.key === specs.surface_finish)?.formatted_cost) || fLbl[specs.surface_finish] || 'Free')}</span>`
                )}

                ${(extraByKey.extra_design?.enabled !== false) ? this._specRowHtml(
                  'designs',
                  'Different Designs in File',
                  `Multiple outlines per archive (${App.esc(extraByKey.extra_design?.formatted_cost || exLbl['extra_design'] || '+Fee')}/extra)`,
                  `<input id="ow-designs" type="number" min="1" max="10" class="input mono" style="max-width:95px;" value="${specs.distinct_designs}" oninput="OrderWizard.onSpecChanged()">
                   <span class="unit-highlight-badge">designs</span>`
                ) : `<input id="ow-designs" type="hidden" value="1">`}

                ${(extraByKey.gold_fingers?.enabled !== false || extraByKey.castellated_holes?.enabled !== false || extraByKey.without_producer_mark?.enabled !== false || customExtraOpts.length > 0) ? this._specRowHtml(
                  'extras',
                  'Special Process Options',
                  'Additional CNC / finishing flags',
                  `<div style="display:flex; flex-direction:column; gap:6px; align-items:flex-end;">
                    ${(extraByKey.gold_fingers?.enabled !== false) ? `
                      <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;">
                        <input id="ow-gf" type="checkbox" ${specs.gold_fingers ? 'checked' : ''} onchange="OrderWizard.onSpecChanged()">
                        <span>Gold Fingers</span>
                        <span class="opt-price">${App.esc(extraByKey.gold_fingers?.formatted_cost || exLbl['gold_fingers'] || '')}</span>
                      </label>
                    ` : ''}
                    ${(extraByKey.castellated_holes?.enabled !== false) ? `
                      <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;">
                        <input id="ow-cast" type="checkbox" ${specs.castellated_holes ? 'checked' : ''} onchange="OrderWizard.onSpecChanged()">
                        <span>Castellated Holes</span>
                        <span class="opt-price">${App.esc(extraByKey.castellated_holes?.formatted_cost || exLbl['castellated'] || '')}</span>
                      </label>
                    ` : ''}
                    ${(extraByKey.without_producer_mark?.enabled !== false) ? `
                      <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;">
                        <input id="ow-nomark" type="checkbox" ${specs.without_producer_mark ? 'checked' : ''} onchange="OrderWizard.onSpecChanged()">
                        <span>Remove Order Mark</span>
                        <span class="opt-price">${App.esc(extraByKey.without_producer_mark?.formatted_cost || exLbl['remove_mark'] || '')}</span>
                      </label>
                    ` : ''}
                    ${customExtraOpts.map(cx => {
                      const isChk = Array.isArray(specs.custom_extras) && specs.custom_extras.includes(cx.key);
                      return `
                        <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;">
                          <input type="checkbox" data-custom-extra-key="${App.esc(cx.key)}" ${isChk ? 'checked' : ''} onchange="OrderWizard.onSpecChanged()">
                          <span>${App.esc(cx.label)}</span>
                          <span class="opt-price">${App.esc(cx.formatted_cost || 'Free')}</span>
                        </label>
                      `;
                    }).join('')}
                  </div>`
                ) : ''}
              </div>
            </div>
          </div>

          <!-- RIGHT COLUMN (STICKY): CANVAS GERBER & FINAL PREVIEW + DFM + LIVE COST -->
          <div class="sticky-preview-col">
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
                <div class="segmented">
                  <button type="button" id="tab-preview-final" class="seg-btn ${d.previewMode === 'final' ? 'active' : ''}" onclick="OrderWizard.setPreviewMode('final')">Final Board Look</button>
                  <button type="button" id="tab-preview-inspect" class="seg-btn ${d.previewMode === 'inspect' ? 'active' : ''}" onclick="OrderWizard.setPreviewMode('inspect')">Gerber Inspect View</button>
                </div>

                <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                  <div id="ow-side-toggle" class="segmented">
                    <button type="button" data-side="front" class="seg-btn ${d.viewSide === 'front' ? 'active' : ''}" onclick="OrderWizard.setViewSide('front')" title="Front Side (Top)">Front</button>
                    <button type="button" data-side="back" class="seg-btn ${d.viewSide === 'back' ? 'active' : ''}" onclick="OrderWizard.setViewSide('back')" title="Back Side">Back</button>
                    ${d.previewMode === 'inspect' ? `<button type="button" data-side="all" class="seg-btn ${d.viewSide === 'all' ? 'active' : ''}" onclick="OrderWizard.setViewSide('all')">All</button>` : ''}
                  </div>
                  <button type="button" id="ow-mirror-btn" class="btn btn-sm ${this._isMirrorEnabledForSide() ? 'btn-primary' : 'btn-secondary'}" style="height:28px; padding:0 8px; font-size:11.5px;" onclick="OrderWizard.toggleMirror()" aria-pressed="${this._isMirrorEnabledForSide() ? 'true' : 'false'}" title="Enable or disable horizontal X-mirroring for this view (remembered across switches)">
                    ${this._isMirrorEnabledForSide() ? 'Mirror: On' : 'Mirror: Off'}
                  </button>
                  <div style="display:inline-flex; gap:4px; align-items:center;">
                    <button type="button" class="btn btn-secondary btn-sm" style="height:28px; padding:0 7px;" onclick="OrderWizard.adjustZoom(-0.25)" title="Zoom Out"><span data-icon="zoomOut"></span></button>
                    <button type="button" class="btn btn-secondary btn-sm mono" style="height:28px; padding:0 7px; font-size:11px;" onclick="OrderWizard.resetViewCamera()" title="Reset Zoom &amp; Pan">${Math.round(d.zoom * 100)}%</button>
                    <button type="button" class="btn btn-secondary btn-sm" style="height:28px; padding:0 7px;" onclick="OrderWizard.adjustZoom(0.25)" title="Zoom In"><span data-icon="zoomIn"></span></button>
                  </div>
                </div>
              </div>

              <div id="ow-preview-body">
                ${this._renderPreviewHtml()}
              </div>
            </div>

            <!-- CNC DFM Check Card -->
            <div class="card" id="ow-dfm-card">
              ${this._renderDfmHtml()}
            </div>

            <!-- Live Cost Card -->
            <div class="card" id="ow-cost-card">
              ${this._renderCostHtml()}
            </div>

            <!-- Action Buttons -->
            <div class="card" id="ow-actions-bar" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; padding:14px 18px;">
              ${this._renderActionsHtml()}
            </div>
          </div>
        </div>
      </div>
    `;
    App.hydrateIcons(vp);
    this._scheduleCanvasRedraw();
  },

  _renderFolderPreviewHtml() {
    const d = this.data;
    const fp = d.folderPreview;
    if (!fp) return '';

    const sum = fp.source_summary || {};
    const allFiles = fp.file_details || [];
    const subfolders = fp.subfolders || [];
    const layers = fp.layers || {};
    const drills = fp.drills || {};

    const indexed = allFiles.map((f, idx) => Object.assign({ _idx: idx }, f));
    const filtered = indexed.filter(f => {
      if (d.folderFilter === 'pcb') return f.category === 'gerber' || f.category === 'drill';
      if (d.folderFilter === 'other') return f.category !== 'gerber' && f.category !== 'drill';
      return true;
    });

    const groups = [];
    const bySub = new Map();
    filtered.forEach(item => {
      const key = item.subfolder || '/';
      if (!bySub.has(key)) {
        const arr = [];
        bySub.set(key, arr);
        groups.push({ subfolder: key, items: arr });
      }
      bySub.get(key).push(item);
    });

    const roleClass = cat => (cat === 'gerber' ? 'role-gerber' : (cat === 'drill' ? 'role-drill' : (cat === 'meta' ? 'role-meta' : 'role-other')));
    const hasDrill = Object.keys(drills).length > 0;
    const readiness = [
      { label: 'Outline', ok: !!layers.outline?.present },
      { label: 'F.Cu', ok: !!layers.copper_top?.present },
      { label: 'B.Cu', ok: !!layers.copper_bottom?.present },
      { label: 'F.Mask', ok: !!layers.mask_top?.present },
      { label: 'F.Silk', ok: !!layers.silkscreen_top?.present },
      { label: 'Drills', ok: hasDrill },
    ];
    const sn = d.snippetData;

    return `
      <div class="folder-preview-box">
        <div class="folder-preview-head">
          <div class="folder-preview-title">
            <span data-icon="folderOpen"></span>
            <span class="mono" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${App.esc(sum.source_label || '')}">
              ${App.esc(sum.source_label || 'Imported Folder')}
            </span>
            <span class="pill ${fp.is_pre_scan ? 'pill-testing_inspection' : 'pill-design_verified'}" style="font-size:10.5px;">
              ${d.scanning ? 'Scanning...' : (fp.is_pre_scan ? 'Preview Only' : 'Imported')}
            </span>
          </div>

          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span class="field-hint mono">
              ${sum.total_files || allFiles.length} file(s)${sum.total_bytes ? ` &middot; ${this._formatBytes(sum.total_bytes)}` : ''} &middot; ${sum.gerber_count || 0} Gerber &middot; ${sum.drill_count || 0} Drill
            </span>
            <div class="segmented" style="padding:1px;">
              <button type="button" class="seg-btn ${d.folderFilter === 'all' ? 'active' : ''}" style="height:22px; font-size:11px; padding:0 7px;" onclick="OrderWizard.setFolderFilter('all')">All (${allFiles.length})</button>
              <button type="button" class="seg-btn ${d.folderFilter === 'pcb' ? 'active' : ''}" style="height:22px; font-size:11px; padding:0 7px;" onclick="OrderWizard.setFolderFilter('pcb')">PCB (${(sum.gerber_count || 0) + (sum.drill_count || 0)})</button>
              <button type="button" class="seg-btn ${d.folderFilter === 'other' ? 'active' : ''}" style="height:22px; font-size:11px; padding:0 7px;" onclick="OrderWizard.setFolderFilter('other')">Other</button>
            </div>
            ${fp.is_pre_scan && sum.import_type === 'folder' && allFiles.some(f => f.category === 'gerber' || f.category === 'drill') ? `
              <button type="button" class="btn btn-primary btn-sm" style="height:24px; font-size:11px;" onclick="OrderWizard.loadPreScanFolder()">Load &amp; Render</button>
            ` : ''}
            <button type="button" class="btn btn-ghost btn-sm" style="height:24px; padding:0 6px;" onclick="OrderWizard.toggleFolderCollapse()" title="${d.folderCollapsed ? 'Expand' : 'Collapse'}">
              <span data-icon="${d.folderCollapsed ? 'chevronRight' : 'chevronDown'}"></span>
            </button>
          </div>
        </div>

        ${d.folderCollapsed ? '' : `
          ${subfolders.length ? `
            <div class="folder-subfolders">
              <span class="field-hint" style="align-self:center; margin-right:4px;">Subfolders:</span>
              ${fp.display_path && fp.display_path !== '.' ? `
                <button type="button" class="folder-chip-btn" onclick="OrderWizard.browseParentFolder()">.. (Up)</button>
              ` : ''}
              ${subfolders.map((sf, sIdx) => `
                <button type="button" class="folder-chip-btn" onclick="OrderWizard.browseSubfolderByIdx(${sIdx})" title="Click to preview ${App.esc(sf.name)}">
                  <span data-icon="folder"></span>
                  <span>${App.esc(sf.name)}/</span>
                  <span class="field-hint">(${sf.pcb_files_count}/${sf.files_count})</span>
                </button>
              `).join('')}
            </div>
          ` : ''}

          <div class="folder-readiness">
            ${readiness.map(r => `
              <span class="ready-chip ${r.ok ? 'ok' : 'miss'}">${r.ok ? '&check;' : '&ndash;'} ${App.esc(r.label)}</span>
            `).join('')}
          </div>

          ${filtered.length === 0 ? `
            <div class="field-hint" style="padding:12px; text-align:center;">
              ${subfolders.length ? 'Select a subfolder above to inspect its Gerber &amp; Drill files.' : 'No files match this filter.'}
            </div>
          ` : `
            <div class="folder-tree">
              ${groups.map(grp => `
                ${(groups.length > 1 || grp.subfolder !== '/') ? `<div class="folder-group-label">${App.esc(grp.subfolder === '/' ? './' : grp.subfolder + '/')}</div>` : ''}
                ${grp.items.map(f => {
                  const isSel = sn && sn.path === f.path;
                  return `
                    <div class="folder-tree-row ${isSel ? 'selected' : ''}" onclick="OrderWizard.inspectFileByIdx(${f._idx})" title="Click to peek file header">
                      <div class="folder-tree-left">
                        <span data-icon="file" style="flex-shrink:0; color:var(--text-muted);"></span>
                        <span class="folder-file-name">${App.esc(f.name)}</span>
                      </div>
                      <div class="folder-tree-right">
                        <span class="field-hint mono" style="font-size:11px;">${this._formatBytes(f.size_bytes)}</span>
                        <span class="role-pill ${roleClass(f.category)}">${App.esc(f.role_label)}</span>
                      </div>
                    </div>
                  `;
                }).join('')}
              `).join('')}
            </div>
          `}

          ${sn ? `
            <div class="file-snippet-drawer">
              <div style="display:flex; justify-content:space-between; align-items:center;">
                <span><strong>${App.esc(sn.name)}</strong> (${this._formatBytes(sn.size_bytes)})${sn.truncated ? ' &middot; first 60 lines / 4 KB' : ''}</span>
                <button type="button" class="btn btn-ghost btn-sm" style="height:20px; color:#cbd5e1;" onclick="OrderWizard.closeSnippet()">Close</button>
              </div>
              <pre class="file-snippet-pre">${sn.loading ? 'Loading file preview...' : App.esc(sn.snippet || '(empty file)')}</pre>
            </div>
          ` : ''}
        `}
      </div>
    `;
  },

  _refreshFolderPreviewHost() {
    const host = document.getElementById('ow-folder-preview-host');
    if (host) {
      host.innerHTML = this._renderFolderPreviewHtml();
      App.hydrateIcons(host);
    }
  },

  setFolderFilter(f) { this.data.folderFilter = f; this._refreshFolderPreviewHost(); },
  toggleFolderCollapse() { this.data.folderCollapsed = !this.data.folderCollapsed; this._refreshFolderPreviewHost(); },
  closeSnippet() { this.data.snippetData = null; this._refreshFolderPreviewHost(); },

  loadPreScanFolder() {
    const p = this.data.folderPreview?.display_path || this.data.folderName;
    if (p) this.scanServerFolder(p);
  },
  browseSubfolderByIdx(sIdx) {
    const sf = this.data.folderPreview?.subfolders?.[sIdx];
    if (sf?.path) this.previewServerFolder(sf.path);
  },
  browseParentFolder() {
    const dp = (this.data.folderPreview?.display_path || '.').replace(/[\\/]+$/, '');
    const parent = dp.includes('/') ? (dp.slice(0, dp.lastIndexOf('/')) || '.') : '.';
    this.previewServerFolder(parent);
  },
  inspectFileByIdx(idx) {
    const f = this.data.folderPreview?.file_details?.[idx];
    if (f) this.inspectFile(f.stored_file, f.path, Number(f.size_bytes || 0));
  },

  async inspectFile(storedFile, displayPath, sizeBytes) {
    const d = this.data;
    if (d.snippetData && d.snippetData.path === displayPath) { this.closeSnippet(); return; }
    const name = String(displayPath || storedFile).split('/').pop();
    d.snippetData = { path: displayPath, stored_file: storedFile, name, size_bytes: sizeBytes, loading: true, snippet: '', truncated: false };
    this._refreshFolderPreviewHost();

    const localFile = d._localFileMap[storedFile] || d._localFileMap[displayPath];
    if (localFile && !d.orderId) {
      try {
        const text = await localFile.slice(0, 4096).text();
        const lines = text.split(/\r?\n/);
        d.snippetData = {
          path: displayPath, stored_file: storedFile, name, size_bytes: localFile.size,
          loading: false, snippet: lines.slice(0, 60).join('\n'), truncated: localFile.size > 4096 || lines.length > 60,
        };
        this._refreshFolderPreviewHost();
        return;
      } catch (e) {}
    }

    try {
      const res = await fetch('/api/orders/file_snippet', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          file: storedFile,
          stored_file: storedFile,
          order_id: d.folderPreview?.is_pre_scan ? '' : (d.orderId || ''),
          folder_name: d.folderPreview?.is_pre_scan ? (d.folderPreview?.display_path || d.folderName || '.') : '',
        }),
      });
      const out = await res.json();
      d.snippetData = {
        path: displayPath, stored_file: storedFile, name, size_bytes: out.size_bytes ?? sizeBytes,
        loading: false, snippet: out.success ? out.snippet : (out.error || 'Could not read file.'), truncated: !!out.truncated,
      };
    } catch (e) {
      d.snippetData.loading = false;
      d.snippetData.snippet = 'Error loading file snippet.';
    }
    this._refreshFolderPreviewHost();
  },

  _renderPreviewHtml() {
    const d = this.data;
    const ord = d.scannedOrder;
    if (d.scanning) {
      return `<div class="board-preview-frame"><span class="mono field-hint">Scanning Gerbers &amp; building layer masks...</span></div>`;
    }
    if (!ord || !(ord.pcb_files?.all_files || []).length) {
      return `<div class="board-preview-frame"><span class="field-hint">Select a Gerber folder, ZIP, or file set on the left for real-time Board &amp; Gerber Inspection.</span></div>`;
    }
    const layers = ord.pcb_files?.kicad_layers || [];
    const specs = this._collectFormSpecsOrState();
    const dims = this._getEffectiveDimsMm(ord, specs);
    const unitTag = specs.units === 'inch'
      ? `${(dims.width / 25.4).toFixed(3)} &times; ${(dims.height / 25.4).toFixed(3)} in`
      : `${Number(dims.width).toFixed(2)} &times; ${Number(dims.height).toFixed(2)} mm`;

    return `
      <div class="canvas-stage-wrap"
           onwheel="OrderWizard.onCanvasWheel(event)"
           onmousedown="OrderWizard.onCanvasMouseDown(event)"
           onmousemove="OrderWizard.onCanvasMouseMove(event)"
           onmouseup="OrderWizard.onCanvasMouseUp()"
           onmouseleave="OrderWizard.onCanvasMouseLeave()"
           ontouchstart="OrderWizard.onCanvasTouchStart(event)"
           ontouchmove="OrderWizard.onCanvasTouchMove(event)"
           ontouchend="OrderWizard.onCanvasTouchEnd(event)"
           ontouchcancel="OrderWizard.onCanvasTouchEnd(event)">
        <canvas id="ow-main-canvas" width="720" height="460"></canvas>
      </div>

      ${d.previewMode === 'inspect' ? `
        <div class="field-hint mono mt-2" style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px;">
          <span>Size: <strong id="ow-preview-dim-readout">${unitTag}</strong></span>
          <span>Hover or click a layer to pin above</span>
        </div>
        <div class="inspect-toolbar">
          <span class="field-hint">Scroll to zoom, drag to pan, switch Front / Back / All sides above.</span>
          <label style="display:flex; align-items:center; gap:5px; font-size:11.5px; cursor:pointer;">
            <input type="checkbox" ${d.includeOppositeSide ? 'checked' : ''} onchange="OrderWizard.toggleOppositeSide(this.checked)">
            <span>Show opposite side</span>
          </label>
        </div>
        <div class="inspect-layer-list">
          ${layers.map(l => {
            const pinned = d.selectedLayer === l.key;
            const hex = GerberCanvas.INSPECT_COLORS[l.key] || l.color || '#94a3b8';
            return `
              <div class="inspect-layer-row ${pinned ? 'pinned' : ''}"
                   data-layer-row-key="${App.esc(l.key)}"
                   onmouseenter="OrderWizard.setHoveredLayer('${App.esc(l.key)}')"
                   onmouseleave="OrderWizard.setHoveredLayer(null)"
                   onclick="OrderWizard.togglePinLayer('${App.esc(l.key)}')">
                <div style="display:flex; align-items:center; gap:7px; min-width:0;">
                  <input type="checkbox" ${d.visibleLayers.has(l.key) ? 'checked' : ''} onclick="event.stopPropagation();" onchange="OrderWizard.toggleLayerVisibility('${App.esc(l.key)}', this.checked)" title="Toggle visibility">
                  <span class="kicad-swatch" style="background:${App.esc(hex)};"></span>
                  <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-weight:${pinned ? '700' : '500'};" title="${App.esc(l.file)}">${App.esc(l.label)}</span>
                </div>
                <span class="field-hint mono" data-layer-tag="${App.esc(l.key)}" data-default-side="${App.esc(l.side || 'both')}" style="font-size:10.5px;">${pinned ? 'Pinned' : (l.side || 'both')}</span>
              </div>
            `;
          }).join('')}
        </div>
      ` : `
        <div class="field-hint mono mt-2" style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px;">
          <span>Size: <strong id="ow-preview-dim-readout">${unitTag}</strong></span>
          <span>Holes: ${ord.dfm?.metrics?.total_holes || 0} &middot; Mask: <strong>${App.esc(specs.solder_mask_color)}</strong> &middot; Silk: <strong>${App.esc(specs.silkscreen_color)}</strong></span>
        </div>
      `}
    `;
  },

  _getEffectiveDimsMm(ord, specs) {
    if (this.data.manualDims && this.data.manualWidthMm > 0.5 && this.data.manualHeightMm > 0.5) {
      return { width: this.data.manualWidthMm, height: this.data.manualHeightMm };
    }
    return specs?.dimensions_mm || ord?.physical_specs?.dimensions_mm || { width: 50, height: 50 };
  },

  _collectFormSpecsOrState() {
    if (document.getElementById('ow-mask')) return this._collectFormSpecs();
    return this._getCurrentSpecsOrDefaults();
  },

  _scheduleCanvasRedraw() {
    requestAnimationFrame(() => this.redrawCanvas());
  },

  redrawCanvas() {
    const canvas = document.getElementById('ow-main-canvas');
    const ord = this.data.scannedOrder;
    if (!canvas || !ord) return;
    const d = this.data;
    const specs = this._collectFormSpecsOrState();

    const cat = d.priceLabels?.catalog || d.quotationConfig?.option_catalog || {};
    const maskItem = (cat.solder_mask || []).find(x => String(x.key).toLowerCase() === String(specs.solder_mask_color).toLowerCase());
    const silkItem = (cat.silkscreen || []).find(x => String(x.key).toLowerCase() === String(specs.silkscreen_color).toLowerCase());
    const finishItem = (cat.surface_finish || []).find(x => String(x.key).toLowerCase() === String(specs.surface_finish).toLowerCase());

    const effSide = d.previewMode === 'final' && d.viewSide === 'all' ? 'front' : d.viewSide;
    GerberCanvas.draw(canvas, {
      mode: d.previewMode,
      viewSide: effSide,
      mirrorX: this._isMirrorEnabledForSide(effSide),
      includeOppositeSide: d.includeOppositeSide,
      layers: ord.pcb_files?.kicad_layers || [],
      visibleLayers: d.visibleLayers,
      selectedLayer: d.selectedLayer,
      hoveredLayer: d.hoveredLayer,
      solderMask: specs.solder_mask_color,
      maskHex: maskItem?.hex || ord.visual_specs?.solder_mask_hex,
      silkscreen: specs.silkscreen_color,
      silkHex: silkItem?.hex || ord.visual_specs?.silkscreen_hex,
      surfaceFinish: specs.surface_finish,
      finishHex: finishItem?.hex,
      dimsMm: this._getEffectiveDimsMm(ord, specs),
      boardRectPx: this.data.manualDims ? null : (ord.pcb_files?.board_rect_px || null),
      units: specs.units,
      themeMode: App.state.theme?.active_mode || 'light',
      zoom: d.zoom,
      panX: d.panX,
      panY: d.panY,
      cursorMm: d._cursorMm,
    }, () => this.redrawCanvas());
  },

  _renderDfmHtml() {
    const ord = this.data.scannedOrder;
    if (!ord) {
      return `<div style="display:flex; justify-content:space-between; align-items:center;"><h3 style="margin:0; font-size:14.5px; font-weight:600;">CNC Milling DFM Check</h3><span class="pill pill-draft">Pending Scan</span></div>`;
    }
    const dfm = ord.dfm || { status: 'pass', issues: [], metrics: {} };
    const issues = dfm.issues || [];
    const passed = dfm.status === 'pass' && issues.length === 0;
    const units = this._collectFormSpecsOrState().units;
    const minDia = dfm.metrics?.min_drill_dia_mm;
    const drillTxt = minDia != null
      ? (units === 'inch' ? `${(minDia / 25.4).toFixed(4)} in (${minDia} mm)` : `${minDia} mm`)
      : '?';

    return `
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
        <h3 style="margin:0; font-size:14.5px; font-weight:600;">CNC Milling &amp; Via Check</h3>
        <span class="pill ${passed ? 'pill-design_verified' : 'pill-cancelled'}">${passed ? 'DFM Passed' : `${issues.length} Issue(s)`}</span>
      </div>
      <div class="field-hint mono mb-2">
        Min Drill: ${drillTxt} &middot; Tools: ${(dfm.metrics?.drill_diameters || []).length} &middot; Slots: ${dfm.metrics?.total_slots || 0}
      </div>
      ${passed ? `
        <div class="callout callout-ok">
          <span data-icon="check"></span>
          <span>All trace widths, clearances, and via diameters meet CNC milling constraints.</span>
        </div>
      ` : `
        <div style="display:flex; flex-direction:column; gap:6px; max-height:170px; overflow-y:auto;">
          ${issues.map(iss => `
            <div class="callout callout-${iss.severity === 'error' ? 'error' : 'warning'}" style="padding:8px 10px;">
              <span data-icon="alert" style="flex-shrink:0;"></span>
              <div>
                <div style="font-weight:600; font-size:12.5px;">${App.esc(iss.title)}</div>
                <div style="font-size:12px;">${App.esc(iss.detail)}</div>
              </div>
            </div>
          `).join('')}
        </div>
      `}
    `;
  },

  _renderCostHtml() {
    const d = this.data;
    const ord = d.scannedOrder;
    const cost = ord?.costing;
    const svc = d.priceLabels?.service_charge || {};
    const svcSummary = svc.enabled === false
      ? 'Service Charge: Disabled'
      : (svc.type === 'static'
        ? `Static Service Charge: ${App.esc(d.activeCurrency)} ${svc.value ?? 0} (${svc.static_scope === 'per_order' ? 'Per Order' : 'Per Board'})`
        : `Service Charge: ${svc.value ?? 15}%`);
    if (!cost) {
      return `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:10px;">
          <h3 style="margin:0; font-size:14.5px; font-weight:600;">Estimated Cost</h3>
          <div style="display:flex; align-items:center; gap:8px;">
            <span class="field-hint mono">${App.esc(d.activeCurrency)} &middot; ${App.esc(d.activeCountry)}</span>
            <button type="button" class="btn btn-ghost btn-sm" style="height:24px; padding:0 8px; font-size:11.5px; color:var(--accent);" onclick="App.switchView('quotation')">Edit Rates</button>
          </div>
        </div>
        <div class="card-subtle" style="padding:10px; margin-bottom:10px; font-size:12px;">
          <div><strong>Static Linear Method:</strong> Per Board &times; Quantity &middot; <span class="mono">${svcSummary}</span></div>
          <div class="field-hint mt-1">Upload or scan Gerber files to populate the itemized PCB &amp; option costing breakdown.</div>
        </div>
        <div class="cost-kpi-grid">
          <div class="card-subtle" style="padding:10px;">
            <div class="field-hint">Estimated Per Board</div>
            <div class="mono" style="font-size:17px; font-weight:700; color:var(--accent);">--</div>
          </div>
          <div class="card-subtle" style="padding:10px;">
            <div class="field-hint">Estimated Order Total</div>
            <div class="mono" style="font-size:17px; font-weight:700;">--</div>
          </div>
        </div>
      `;
    }
    const sym = App.esc(cost.symbol || '');
    const qty = cost.quantity || (ord?.pcb_info?.batch?.quantity ?? 1);
    return `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:10px;">
        <h3 style="margin:0; font-size:14.5px; font-weight:600;">Estimated Cost (${App.esc(cost.currency)})</h3>
        <div style="display:flex; align-items:center; gap:8px;">
          <span class="field-hint mono">${App.esc(cost.country || d.activeCountry)} &middot; ${qty} pcs</span>
          <button type="button" class="btn btn-ghost btn-sm" style="height:24px; padding:0 8px; font-size:11.5px; color:var(--accent);" onclick="App.switchView('quotation')">Edit Rates</button>
        </div>
      </div>
      <div class="table-wrap mb-3" style="max-height:195px; overflow-y:auto;">
        <table class="notion-table" style="font-size:12px;">
          <thead>
            <tr>
              <th style="padding:6px 10px;">Cost Item</th>
              <th style="padding:6px 10px; text-align:right;">Per Board</th>
              <th style="padding:6px 10px; text-align:right;">&times; ${qty} pcs</th>
            </tr>
          </thead>
          <tbody>
            ${(cost.breakdown || []).map(b => `
              <tr>
                <td style="padding:5px 10px;">${App.esc(b.item)}</td>
                <td class="mono field-hint" style="padding:5px 10px; text-align:right;">${sym}${b.unit_cost ?? '-'}</td>
                <td class="mono" style="padding:5px 10px; text-align:right;">${sym}${b.cost}</td>
              </tr>
            `).join('')}
            <tr>
              <td style="padding:6px 10px; font-weight:600;">${App.esc(cost.service_charge_label || `Service Charge (${cost.service_charge_mode === 'percentage' ? cost.service_charge_value + '%' : 'Static'})`)}</td>
              <td class="mono field-hint" style="padding:6px 10px; text-align:right;">${sym}${cost.unit_service_charge ?? '-'}</td>
              <td class="mono" style="padding:6px 10px; text-align:right; font-weight:600;">${sym}${cost.service_charge}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px;">
        <div class="card-subtle" style="padding:10px;">
          <div class="field-hint">Estimated Per Board</div>
          <div class="mono" style="font-size:18px; font-weight:700; color:var(--accent);">${sym}${cost.unit_cost}</div>
        </div>
        <div class="card-subtle" style="padding:10px;">
          <div class="field-hint">Estimated Order Total (${qty} pcs)</div>
          <div class="mono" style="font-size:18px; font-weight:700;">${sym}${cost.total_cost}</div>
        </div>
      </div>
      <div class="field-hint mt-2">${cost.service_charge_mode === 'static_per_order' ? `Static linear board rates + fixed ${sym}${cost.service_charge} order service charge. Finalized CNC time cost is added after G-code generation.` : 'Static linear rate: Per Board cost &times; Quantity. Finalized CNC time cost is added after G-code generation.'}</div>
    `;
  },

  _renderActionsHtml() {
    const ord = this.data.scannedOrder;
    const hasFiles = !!(ord && (ord.pcb_files?.all_files || []).length > 0);
    const hasIssues = (ord?.dfm?.issues || []).length > 0;
    const canSaveDraft = !this.data.scanning && (!!this.data.orderId || this.data.dirty);
    const canVerify = hasFiles && !this.data.scanning;
    return `
      <button type="button" class="btn btn-ghost btn-sm" onclick="OrderWizard.resetScan()" title="Saves current work to Draft and opens a clean blank Order">
        New Blank Order
      </button>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <button type="button" class="btn btn-secondary" ${canSaveDraft ? '' : 'disabled'} onclick="OrderWizard.saveDraft()">
          Save as Draft
        </button>
        <button type="button" class="btn ${hasIssues ? 'btn-danger' : 'btn-primary'}" ${canVerify ? '' : 'disabled'} onclick="OrderWizard.confirmVerify()">
          <span data-icon="check"></span>
          <span>${hasIssues ? 'Ignore Issues & Continue' : 'Continue & Verify Design'}</span>
        </button>
      </div>
    `;
  },

  setSourceTab(tab) {
    if (document.getElementById('ow-name') && !this.data.scannedOrder) {
      this.data._pendingSpecs = Object.assign(this._getCurrentSpecsOrDefaults(), this._collectFormSpecs());
      this.data._pendingSpecs.thickness_mm = String(this.data._pendingSpecs.thickness_mm);
    }
    this.data.importType = tab;
    this.renderPage(document.getElementById('app-viewport'));
  },

  setPreviewMode(mode) {
    if (document.getElementById('ow-name') && !this.data.scannedOrder) {
      this.data._pendingSpecs = Object.assign(this._getCurrentSpecsOrDefaults(), this._collectFormSpecs());
      this.data._pendingSpecs.thickness_mm = String(this.data._pendingSpecs.thickness_mm);
    }
    this.data.previewMode = mode;
    if (mode === 'final' && this.data.viewSide === 'all') this.data.viewSide = 'front';
    this._saveGerberInspectPrefs();
    this.renderPage(document.getElementById('app-viewport'));
  },

  _syncMirrorBtnUI() {
    const mirBtn = document.getElementById('ow-mirror-btn');
    if (!mirBtn) return;
    const on = this._isMirrorEnabledForSide();
    mirBtn.textContent = on ? 'Mirror: On' : 'Mirror: Off';
    mirBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    mirBtn.className = `btn btn-sm ${on ? 'btn-primary' : 'btn-secondary'}`;
  },

  setViewSide(side) {
    this.data.viewSide = side;
    const sideEl = document.getElementById('ow-side-toggle');
    if (sideEl) {
      sideEl.querySelectorAll('.seg-btn').forEach(btn => {
        const key = (btn.dataset.side || btn.textContent.trim().toLowerCase());
        btn.classList.toggle('active', key === side);
      });
    }
    this._syncMirrorBtnUI();
    this._saveGerberInspectPrefs();
    this.redrawCanvas();
  },

  toggleMirror() {
    const effSide = (this.data.previewMode === 'final' && this.data.viewSide === 'all') ? 'front' : (this.data.viewSide || 'front');
    if (!this.data.mirrorBySide || typeof this.data.mirrorBySide !== 'object') {
      this.data.mirrorBySide = { front: false, back: true, all: false };
    }
    this.data.mirrorBySide[effSide] = !this._isMirrorEnabledForSide(effSide);
    this._syncMirrorBtnUI();
    this._saveGerberInspectPrefs();
    this.redrawCanvas();
  },

  toggleOppositeSide(checked) {
    this.data.includeOppositeSide = !!checked;
    this._saveGerberInspectPrefs();
    this.redrawCanvas();
  },

  toggleLayerVisibility(key, visible) {
    if (visible) this.data.visibleLayers.add(key);
    else this.data.visibleLayers.delete(key);
    this._saveGerberInspectPrefs();
    this.redrawCanvas();
  },

  setHoveredLayer(keyOrNull) {
    this.data.hoveredLayer = keyOrNull;
    this.redrawCanvas();
  },

  togglePinLayer(key) {
    this.data.selectedLayer = (this.data.selectedLayer === key) ? null : key;
    document.querySelectorAll('.inspect-layer-row').forEach(row => {
      const k = row.getAttribute('data-layer-row-key');
      const isPinned = k === this.data.selectedLayer;
      row.classList.toggle('pinned', isPinned);
      const tag = row.querySelector('[data-layer-tag]');
      if (tag) tag.textContent = isPinned ? 'Pinned' : (tag.getAttribute('data-default-side') || 'both');
    });
    this.redrawCanvas();
  },

  adjustZoom(delta) {
    this.data.zoom = Math.max(0.6, Math.min(5.0, Number((this.data.zoom + delta).toFixed(2))));
    const zBtn = document.querySelector('[onclick="OrderWizard.resetViewCamera()"]');
    if (zBtn) zBtn.textContent = `${Math.round(this.data.zoom * 100)}%`;
    this.redrawCanvas();
  },

  resetViewCamera() {
    this.data.zoom = 1.0;
    this.data.panX = 0;
    this.data.panY = 0;
    const zBtn = document.querySelector('[onclick="OrderWizard.resetViewCamera()"]');
    if (zBtn) zBtn.textContent = '100%';
    this.redrawCanvas();
  },

  onCanvasWheel(e) {
    e.preventDefault();
    this.adjustZoom(e.deltaY < 0 ? 0.2 : -0.2);
  },

  onCanvasMouseDown(e) {
    this.data._dragging = true;
    this.data._dragStart = { x: e.clientX, y: e.clientY, panX: this.data.panX, panY: this.data.panY };
  },

  onCanvasMouseMove(e) {
    const canvas = document.getElementById('ow-main-canvas');
    if (this.data._dragging && this.data._dragStart) {
      this.data.panX = this.data._dragStart.panX + (e.clientX - this.data._dragStart.x);
      this.data.panY = this.data._dragStart.panY + (e.clientY - this.data._dragStart.y);
      this.redrawCanvas();
      return;
    }
    if (canvas && this.data.previewMode === 'inspect' && this.data.scannedOrder) {
      const dimsMm = this._getEffectiveDimsMm(this.data.scannedOrder);
      const boardRectPx = this.data.manualDims ? null : (this.data.scannedOrder.pcb_files?.board_rect_px || null);
      this.data._cursorMm = GerberCanvas.screenToBoardMm(canvas, e.clientX, e.clientY, {
        dimsMm, boardRectPx, zoom: this.data.zoom, panX: this.data.panX, panY: this.data.panY, viewSide: this.data.viewSide,
        mirrorX: this._isMirrorEnabledForSide(this.data.viewSide),
      });
      this.redrawCanvas();
    }
  },

  onCanvasMouseUp() { this.data._dragging = false; this.data._dragStart = null; },
  onCanvasMouseLeave() { this.data._dragging = false; this.data._dragStart = null; this.data._cursorMm = null; this.redrawCanvas(); },
  onCanvasTouchStart(e) {
    if (!e.touches || !e.touches.length) return;
    if (e.touches.length === 1) {
      this.data._pinch = null;
      this.data._dragging = true;
      this.data._dragStart = { x: e.touches[0].clientX, y: e.touches[0].clientY, panX: this.data.panX, panY: this.data.panY };
    } else if (e.touches.length >= 2) {
      e.preventDefault();
      this.data._dragging = false;
      const dx = e.touches[0].clientX - e.touches[1].clientX;
      const dy = e.touches[0].clientY - e.touches[1].clientY;
      this.data._pinch = { dist: Math.max(10, Math.hypot(dx, dy)), zoom: this.data.zoom || 1.0 };
    }
  },
  onCanvasTouchMove(e) {
    if (!e.touches || !e.touches.length) return;
    e.preventDefault();
    if (e.touches.length === 1 && this.data._dragging && this.data._dragStart) {
      this.data.panX = this.data._dragStart.panX + (e.touches[0].clientX - this.data._dragStart.x);
      this.data.panY = this.data._dragStart.panY + (e.touches[0].clientY - this.data._dragStart.y);
      this.redrawCanvas();
    } else if (e.touches.length >= 2 && this.data._pinch) {
      const dx = e.touches[0].clientX - e.touches[1].clientX;
      const dy = e.touches[0].clientY - e.touches[1].clientY;
      const dist = Math.max(10, Math.hypot(dx, dy));
      const nextZ = Math.max(0.6, Math.min(5.0, Number((this.data._pinch.zoom * (dist / this.data._pinch.dist)).toFixed(2))));
      this.data.zoom = nextZ;
      const zBtn = document.querySelector('[onclick="OrderWizard.resetViewCamera()"]');
      if (zBtn) zBtn.textContent = `${Math.round(nextZ * 100)}%`;
      this.redrawCanvas();
    }
  },
  onCanvasTouchEnd(e) {
    if (!e.touches || e.touches.length === 0) {
      this.data._dragging = false;
      this.data._dragStart = null;
      this.data._pinch = null;
    } else if (e.touches.length === 1) {
      this.data._pinch = null;
      this.data._dragging = true;
      this.data._dragStart = { x: e.touches[0].clientX, y: e.touches[0].clientY, panX: this.data.panX, panY: this.data.panY };
    }
  },

  selectQty(q) {
    const inp = document.getElementById('ow-qty');
    if (inp) inp.value = String(q);
    this.onSpecChanged();
  },

  selectUnits(u) {
    this.data.unitsUserSelected = true;
    const inp = document.getElementById('ow-units');
    if (inp) inp.value = u;
    document.getElementById('btn-unit-mm')?.classList.toggle('active', u === 'mm');
    document.getElementById('btn-unit-inch')?.classList.toggle('active', u === 'inch');
    this._syncDimFieldsForUnit(u);
    this.redrawCanvas();
    this.onSpecChanged();
  },

  _syncDimFieldsForUnit(unit) {
    const wEl = document.getElementById('ow-dim-w');
    const hEl = document.getElementById('ow-dim-h');
    const bEl = document.getElementById('ow-dim-unit-badge');
    const rEl = document.getElementById('ow-preview-dim-readout');
    if (bEl) bEl.textContent = unit === 'inch' ? 'in' : 'mm';
    const ord = this.data.scannedOrder;
    const dims = this._getEffectiveDimsMm(ord, null);
    const hasDims = !!(this.data.manualDims || ord?.physical_specs?.dimensions_mm);
    if (hasDims && dims) {
      if (wEl) wEl.value = unit === 'inch' ? (Number(dims.width) / 25.4).toFixed(3) : Number(dims.width).toFixed(2);
      if (hEl) hEl.value = unit === 'inch' ? (Number(dims.height) / 25.4).toFixed(3) : Number(dims.height).toFixed(2);
      if (rEl) {
        rEl.innerHTML = unit === 'inch'
          ? `${(Number(dims.width) / 25.4).toFixed(3)} &times; ${(Number(dims.height) / 25.4).toFixed(3)} in`
          : `${Number(dims.width).toFixed(2)} &times; ${Number(dims.height).toFixed(2)} mm`;
      }
    }
  },

  onDimensionInput() {
    const unit = document.getElementById('ow-units')?.value || 'mm';
    const rawW = parseFloat(document.getElementById('ow-dim-w')?.value || '');
    const rawH = parseFloat(document.getElementById('ow-dim-h')?.value || '');
    const mult = unit === 'inch' ? 25.4 : 1.0;
    const wMm = Number.isFinite(rawW) ? Number((rawW * mult).toFixed(2)) : 0;
    const hMm = Number.isFinite(rawH) ? Number((rawH * mult).toFixed(2)) : 0;
    if (wMm > 0.5 && hMm > 0.5) {
      this.data.manualDims = true;
      this.data.manualWidthMm = wMm;
      this.data.manualHeightMm = hMm;
      const rEl = document.getElementById('ow-preview-dim-readout');
      if (rEl) {
        rEl.innerHTML = unit === 'inch'
          ? `${(wMm / 25.4).toFixed(3)} &times; ${(hMm / 25.4).toFixed(3)} in`
          : `${wMm.toFixed(2)} &times; ${hMm.toFixed(2)} mm`;
      }
      const gDims = this.data.scannedOrder?.physical_specs?.gerber_dimensions_mm;
      const hintEl = document.getElementById('ow-dim-source-hint');
      if (hintEl && gDims) {
        hintEl.innerHTML = `Allocated from Gerber (<strong class="mono">${Number(gDims.width).toFixed(2)} &times; ${Number(gDims.height).toFixed(2)} mm</strong>) &middot; <span style="color:var(--accent);">Manual override</span> <button type="button" class="btn btn-ghost btn-sm" style="height:20px; padding:0 6px; font-size:11px;" onclick="OrderWizard.resetDimsToGerber()">Use Gerber Size</button>`;
      }
      this.onSpecChanged();
    }
  },

  resetDimsToGerber() {
    this.data.manualDims = false;
    this.data.manualWidthMm = null;
    this.data.manualHeightMm = null;
    const unit = document.getElementById('ow-units')?.value || 'mm';
    const ord = this.data.scannedOrder;
    const gDims = ord?.physical_specs?.gerber_dimensions_mm || ord?.physical_specs?.dimensions_mm;
    if (ord && gDims) {
      ord.physical_specs.dimensions_mm = gDims;
      ord.physical_specs.auto_dims = true;
    }
    this._syncDimFieldsForUnit(unit);
    const hintEl = document.getElementById('ow-dim-source-hint');
    if (hintEl && gDims) {
      hintEl.innerHTML = `Allocated from Gerber (<strong class="mono">${Number(gDims.width).toFixed(2)} &times; ${Number(gDims.height).toFixed(2)} mm</strong>)`;
    }
    this.redrawCanvas();
    this.onSpecChanged();
  },

  _isYellowOrBare(maskVal, maskItem) {
    const mLow = String(maskVal || '').toLowerCase();
    const lblLow = String(maskItem?.label || '').toLowerCase();
    return mLow === 'none' || mLow === 'yellow' || mLow.includes('yellow') || lblLow.includes('yellow');
  },

  _resolveSilkForMask(maskVal, maskItem, curSilk, silkOpts) {
    if (this._isYellowOrBare(maskVal, maskItem) && String(curSilk || '').toLowerCase() !== 'none') {
      const avail = (silkOpts || []).map(s => String(s.key).toLowerCase());
      const curLow = String(curSilk || 'white').toLowerCase();
      if ((curLow === 'white' || curLow === 'black') && avail.includes(curLow)) return curLow;
    }
    const maskHex = maskItem?.hex || GerberCanvas.MASK_COLORS[String(maskVal).toLowerCase()] || '#156c3e';
    return GerberCanvas.resolveContrastSilkscreen(
      maskVal,
      maskHex,
      curSilk || 'white',
      (silkOpts || []).map(s => s.key)
    );
  },

  _isSilkDisabledForMask(maskVal, maskItem, silkObj, silkOpts) {
    const sLow = String(silkObj?.key || '').toLowerCase();
    const nonNoneCount = (silkOpts || []).filter(s => String(s.key).toLowerCase() !== 'none').length;
    if (nonNoneCount <= 1 || sLow === 'none' || this._isYellowOrBare(maskVal, maskItem)) return false;
    const mHex = maskItem?.hex || GerberCanvas.MASK_COLORS[String(maskVal).toLowerCase()] || '#156c3e';
    const sHex = silkObj?.hex || GerberCanvas.SILK_COLORS[sLow] || '#f8fafc';
    return GerberCanvas.contrastRatio(mHex, sHex) < 1.8;
  },

  _silkContrastHintText(maskVal, maskItem, silkVal) {
    if (String(silkVal || '').toLowerCase() === 'none') return 'Silkscreen disabled (Free)';
    const mLow = String(maskVal || '').toLowerCase();
    if (mLow === 'yellow' || mLow.includes('yellow') || String(maskItem?.label || '').toLowerCase().includes('yellow')) {
      return 'Yellow mask: both White & Black are suitable';
    }
    if (mLow === 'none') return 'Bare substrate: updates preview live';
    const maskName = maskItem?.label || maskVal;
    const sLabel = String(silkVal || '').toLowerCase() === 'black' ? 'Black' : (String(silkVal || '').toLowerCase() === 'white' ? 'White' : silkVal);
    return `Auto-contrasted (${sLabel}) for ${maskName} mask`;
  },

  selectMask(colorVal) {
    const inp = document.getElementById('ow-mask');
    if (inp) inp.value = colorVal;
    document.querySelectorAll('[data-mask-val]').forEach(btn => {
      btn.classList.toggle('active', btn.getAttribute('data-mask-val') === colorVal);
    });

    const silkOpts = this._getCatalogOptions('silkscreen', [
      { key: 'none' }, { key: 'white', hex: '#f8fafc' }, { key: 'black', hex: '#1f2328' },
    ]);
    const maskOpts = this._getCatalogOptions('solder_mask', []);
    const maskItem = maskOpts.find(x => String(x.key).toLowerCase() === String(colorVal).toLowerCase());
    const silkInp = document.getElementById('ow-silk');
    const curSilk = silkInp?.value || 'white';
    const nextSilk = this._resolveSilkForMask(colorVal, maskItem, curSilk, silkOpts);
    if (silkInp) {
      silkInp.value = nextSilk;
      document.querySelectorAll('[data-silk-val]').forEach(btn => {
        const sKey = btn.getAttribute('data-silk-val') || '';
        const sObj = silkOpts.find(x => String(x.key).toLowerCase() === sKey.toLowerCase()) || { key: sKey };
        const lowCR = this._isSilkDisabledForMask(colorVal, maskItem, sObj, silkOpts);
        btn.disabled = lowCR;
        btn.title = lowCR ? 'Insufficient contrast against selected solder mask' : '';
        btn.classList.toggle('active', sKey === nextSilk);
      });
    }
    this.onVisualSpecChanged();
  },

  selectSilk(colorVal) {
    const btn = document.querySelector(`[data-silk-val="${colorVal}"]`);
    if (btn && btn.disabled) return;
    const inp = document.getElementById('ow-silk');
    if (inp) inp.value = colorVal;
    document.querySelectorAll('[data-silk-val]').forEach(b => {
      b.classList.toggle('active', b.getAttribute('data-silk-val') === colorVal);
    });
    this.onVisualSpecChanged();
  },

  onDragOver(e) {
    e.preventDefault(); e.stopPropagation();
    if (!this.data._isDragOver) { this.data._isDragOver = true; e.currentTarget.classList.add('drag-over'); }
  },
  onDragLeave(e) {
    e.preventDefault(); e.stopPropagation();
    this.data._isDragOver = false; e.currentTarget.classList.remove('drag-over');
  },
  async onDrop(e) {
    e.preventDefault(); e.stopPropagation();
    this.data._isDragOver = false; e.currentTarget.classList.remove('drag-over');
    const dt = e.dataTransfer;
    if (!dt) return;

    const collected = [];
    let droppedFolderName = '';
    if (dt.items && dt.items.length && dt.items[0].webkitGetAsEntry) {
      const readEntry = async (entry, prefix = '') => {
        if (!entry || entry.name.startsWith('.')) return;
        if (entry.isFile) {
          await new Promise(resolve => entry.file(file => {
            Object.defineProperty(file, 'relative_path', { value: prefix + file.name, configurable: true });
            collected.push(file);
            resolve();
          }, () => resolve()));
        } else if (entry.isDirectory) {
          if (!droppedFolderName) droppedFolderName = entry.name;
          const reader = entry.createReader();
          const entries = await new Promise(resolve => {
            const all = [];
            const next = () => reader.readEntries(b => { if (!b.length) resolve(all); else { all.push(...b); next(); } }, () => resolve(all));
            next();
          });
          for (const ch of entries) await readEntry(ch, `${prefix}${entry.name}/`);
        }
      };
      for (const item of Array.from(dt.items)) {
        const entry = item.webkitGetAsEntry();
        if (entry) await readEntry(entry, '');
      }
    } else if (dt.files) {
      collected.push(...Array.from(dt.files));
    }
    const validFiles = collected.filter(f => !f.name.startsWith('.'));
    if (!validFiles.length) return;
    if (validFiles.length === 1 && validFiles[0].name.toLowerCase().endsWith('.zip')) {
      this.data.importType = 'zip_base64';
      await this._handleZipFile(validFiles[0]);
      return;
    }
    const importType = droppedFolderName ? 'folder_files_base64' : 'files_base64';
    const label = droppedFolderName || `${validFiles.length} Selected Files`;
    this.data.importType = droppedFolderName ? 'folder_picker' : 'files_base64';
    await this._stageAndScanFiles(validFiles, importType, label);
  },

  async onFolderPicked(event) {
    const fileList = Array.from(event.target.files || []).filter(f => !f.name.startsWith('.'));
    if (!fileList.length) return;
    const firstRel = fileList[0].webkitRelativePath || fileList[0].name;
    const rootName = firstRel.includes('/') ? firstRel.split('/')[0] : firstRel;
    this.data.importType = 'folder_picker';
    await this._stageAndScanFiles(fileList, 'folder_files_base64', rootName);
  },

  async onMultiPicked(event) {
    const fileList = Array.from(event.target.files || []).filter(f => !f.name.startsWith('.'));
    if (!fileList.length) return;
    this.data.importType = 'files_base64';
    await this._stageAndScanFiles(fileList, 'files_base64', `${fileList.length} Selected Files`);
  },

  onNameInput() {
    const val = (document.getElementById('ow-name')?.value || '').trim();
    this.data._customNameEdited = !!(val && val !== (this.data.pcbId || ''));
    this.onSpecChanged();
  },

  async _stageAndScanFiles(fileList, backendImportType, labelName) {
    const nameEl = document.getElementById('ow-name');
    if (nameEl && !nameEl.value.trim()) {
      nameEl.value = this.data.pcbId || 'PCB-0001';
    }
    this.data._localFileMap = {};
    fileList.forEach(f => {
      const rel = (f.webkitRelativePath || f.relative_path || f.name).replace(/\\/g, '/');
      this.data._localFileMap[f.name] = f;
      this.data._localFileMap[rel] = f;
    });
    this.data.folderPreview = this._buildClientFolderPreview(fileList, backendImportType, labelName);
    this.data.snippetData = null;
    this.data.folderCollapsed = false;
    this._refreshFolderPreviewHost();

    this.data.filesPayload = await Promise.all(fileList.map(async f => ({
      name: f.name,
      relative_path: f.webkitRelativePath || f.relative_path || f.name,
      content_base64: await this._readFileBase64(f),
    })));
    await this._runScanPreview({
      import_type: backendImportType,
      folder_label: labelName,
      files: this.data.filesPayload,
      project_name: document.getElementById('ow-name')?.value.trim() || this.data.pcbId || 'PCB-0001',
    });
  },

  async previewServerFolder(overridePath = null) {
    const pathVal = (overridePath != null ? overridePath : (document.getElementById('ow-custom-folder')?.value || '')).trim() || '.';
    this.data.folderName = pathVal;
    const input = document.getElementById('ow-custom-folder');
    if (input) input.value = pathVal;
    this.data.snippetData = null;
    this.data.folderCollapsed = false;
    try {
      const res = await fetch('/api/orders/preview_folder', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder_name: pathVal }),
      });
      const out = await res.json();
      if (!out.success) { alert(out.error || 'Folder not found on server.'); return; }
      out.is_pre_scan = true;
      this.data.folderPreview = out;
      this._refreshFolderPreviewHost();
    } catch (e) {
      alert('Failed previewing folder contents.');
    }
  },

  async scanServerFolder(overridePath = null) {
    const pathVal = (overridePath != null ? overridePath : (document.getElementById('ow-custom-folder')?.value || '')).trim();
    if (!pathVal) { alert('Please enter a server Gerber folder path or click Select Gerber Folder.'); return; }
    this.data.folderName = pathVal;
    const input = document.getElementById('ow-custom-folder');
    if (input) input.value = pathVal;
    const leaf = pathVal.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || pathVal;
    const nameEl = document.getElementById('ow-name');
    if (nameEl && !nameEl.value.trim()) {
      nameEl.value = this.data.pcbId || 'PCB-0001';
    }
    await this._runScanPreview({
      import_type: 'folder', folder_name: pathVal, project_name: nameEl?.value.trim() || this.data.pcbId || 'PCB-0001',
    });
  },

  async onZipPicked(event) {
    const file = event.target.files?.[0];
    if (file) await this._handleZipFile(file);
  },

  async _handleZipFile(file) {
    this.data.zipName = file.name;
    this.data.zipBase64 = await this._readFileBase64(file);
    const base = file.name.replace(/\.zip$/i, '');
    const nameEl = document.getElementById('ow-name');
    if (nameEl && !nameEl.value.trim()) {
      nameEl.value = this.data.pcbId || 'PCB-0001';
    }
    this.data.folderPreview = {
      source_summary: { import_type: 'zip_base64', source_label: file.name, total_files: 1, total_bytes: file.size || 0, gerber_count: 0, drill_count: 0 },
      file_details: [{ path: file.name, stored_file: file.name, name: file.name, subfolder: '/', size_bytes: file.size || 0, role: 'zip', role_label: 'Extracting ZIP Archive...', category: 'meta' }],
      layers: {}, drills: {}, subfolders: [], is_pre_scan: true,
    };
    this._refreshFolderPreviewHost();
    await this._runScanPreview({
      import_type: 'zip_base64', zip_name: file.name, zip_base64: this.data.zipBase64,
      project_name: nameEl?.value.trim() || this.data.pcbId || 'PCB-0001',
    });
  },

  _collectFormSpecs() {
    const defId = this.data.pcbId || 'PCB-0001';
    const out = {
      order_id: this.data.orderId,
      project_name: document.getElementById('ow-name')?.value.trim() || defId,
      pcb_id: this.data.pcbId,
      quantity: parseInt(document.getElementById('ow-qty')?.value, 10) || 5,
      tool_used: document.getElementById('ow-tool')?.value || 'KiCad',
      units: document.getElementById('ow-units')?.value || 'mm',
      _units_explicit: !!this.data.unitsUserSelected,
      auto_dims: !this.data.manualDims,
      fabrication_method: document.getElementById('ow-fab')?.value || 'CNC Milling',
      layer_count: document.getElementById('ow-layers')?.value || '2',
      thickness_mm: document.getElementById('ow-thickness')?.value || '1.6',
      copper_weight: document.getElementById('ow-cu')?.value || '1oz',
      solder_mask_color: document.getElementById('ow-mask')?.value || 'green',
      silkscreen_color: document.getElementById('ow-silk')?.value || 'white',
      surface_finish: document.getElementById('ow-finish')?.value || 'LeadFree_HASL',
      material: document.getElementById('ow-mat')?.value || 'FR-4 Standard TG130-140',
      distinct_designs: parseInt(document.getElementById('ow-designs')?.value, 10) || 1,
      gold_fingers: !!document.getElementById('ow-gf')?.checked,
      castellated_holes: !!document.getElementById('ow-cast')?.checked,
      without_producer_mark: !!document.getElementById('ow-nomark')?.checked,
      custom_extras: Array.from(document.querySelectorAll('[data-custom-extra-key]:checked')).map(el => el.getAttribute('data-custom-extra-key')),
    };
    if (this.data.manualDims && this.data.manualWidthMm > 0.5 && this.data.manualHeightMm > 0.5) {
      out.dimensions_mm = { width: Number(this.data.manualWidthMm.toFixed(2)), height: Number(this.data.manualHeightMm.toFixed(2)) };
    }
    return out;
  },

  async _runScanPreview(sourcePayload) {
    this.data.manualDims = false;
    this.data.manualWidthMm = null;
    this.data.manualHeightMm = null;
    this.data.scanning = true;
    this._refreshRightPanels();
    const payload = Object.assign({}, this._collectFormSpecs(), sourcePayload, { auto_dims: true });
    try {
      const res = await fetch('/api/orders/scan_preview', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      const result = await res.json();
      if (!result.success) {
        this.data.scanning = false;
        this._refreshRightPanels();
        this._refreshFolderPreviewHost();
        alert(result.error || 'Failed scanning Gerber files.');
        return;
      }
      this.data.scannedOrder = result.order;
      this.data.orderId = result.order._id;
      this.data.pcbId = result.order.pcb_info?.pcb_id || this.data.pcbId;
      this.data.priceLabels = result.price_labels || this.data.priceLabels;
      this.data.folderPreview = this._buildPreviewFromOrder(result.order);
      this.data.snippetData = null;
      this.data.dirty = false;
      this.data._pendingSpecs = null;
      this.data.scanning = false;
      await App.loadOrders();
      this.renderPage(document.getElementById('app-viewport'));
    } catch (e) {
      this.data.scanning = false;
      this._refreshRightPanels();
      alert('Network error scanning Gerber files.');
    }
  },

  _updateInlineAlertAndLabels(specs) {
    const alertEl = document.getElementById('ow-mask-silk-alert');
    if (alertEl) {
      alertEl.classList.toggle('hidden', !(specs.solder_mask_color === 'none' || specs.silkscreen_color === 'none'));
    }
    const qtyPill = document.getElementById('ow-active-qty-pill');
    if (qtyPill) qtyPill.textContent = `Quantity: ${specs.quantity} pcs`;
    document.querySelectorAll('[data-qty-preset]').forEach(btn => {
      btn.classList.toggle('active', Number(btn.getAttribute('data-qty-preset')) === Number(specs.quantity));
    });
    const pl = this.data.priceLabels || {};
    const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v || 'Free'; };
    const thPrice = (pl.thickness || {})[String(specs.thickness_mm)] ?? (pl.thickness || {})[Number(specs.thickness_mm).toFixed(1)];
    setTxt('lbl-thick-cur', thPrice);
    setTxt('lbl-cu-cur', (pl.copper || {})[specs.copper_weight]);
    setTxt('lbl-mask-cur', (pl.mask || {})[specs.solder_mask_color]);
    setTxt('lbl-silk-cur', (pl.silk || {})[specs.silkscreen_color]);
    setTxt('lbl-finish-cur', (pl.finish || {})[specs.surface_finish]);
    const cNote = document.getElementById('ow-silk-contrast-note');
    if (cNote) {
      const cat = this.data.priceLabels?.catalog || this.data.quotationConfig?.option_catalog || {};
      const mItem = (cat.solder_mask || []).find(x => String(x.key).toLowerCase() === String(specs.solder_mask_color).toLowerCase());
      const sItem = (cat.silkscreen || []).find(x => String(x.key).toLowerCase() === String(specs.silkscreen_color).toLowerCase());
      if (GerberCanvas.isLowContrastCombo(specs.solder_mask_color, mItem?.hex, specs.silkscreen_color, sItem?.hex)) {
        cNote.innerHTML = '<span style="color:var(--danger-fg); font-weight:600;">Low contrast with mask</span>';
      } else {
        cNote.textContent = this._silkContrastHintText(specs.solder_mask_color, mItem, specs.silkscreen_color);
      }
    }
  },

  onVisualSpecChanged() {
    this.onSpecChanged(false);
  },

  onSpecChanged() {
    this.data.dirty = true;
    const specs = this._collectFormSpecs();
    this._updateInlineAlertAndLabels(specs);
    // Redraw Final Board Look canvas immediately in real time (< 5ms)
    this.redrawCanvas();
    const actEl = document.getElementById('ow-actions-bar');
    if (!this.data.orderId) {
      if (actEl) { actEl.innerHTML = this._renderActionsHtml(); App.hydrateIcons(actEl); }
      return;
    }

    clearTimeout(this.data._estTimer);
    this.data._estTimer = setTimeout(async () => {
      try {
        const res = await fetch('/api/orders/estimate_cost', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(Object.assign({}, specs, {
            rerender_preview: false,
            _cached_kicad_layers: this.data.scannedOrder?.pcb_files?.kicad_layers,
          })),
        });
        const data = await res.json();
        if (data.success && data.order) {
          this.data.scannedOrder = data.order;
          this.data.dirty = false;
          if (data.price_labels) this.data.priceLabels = data.price_labels;
          const idx = App.state.orders.findIndex(o => o._id === data.order._id);
          if (idx >= 0) App.state.orders[idx] = data.order;
          const dfmEl = document.getElementById('ow-dfm-card');
          const costEl = document.getElementById('ow-cost-card');
          const actElNow = document.getElementById('ow-actions-bar');
          if (dfmEl) { dfmEl.innerHTML = this._renderDfmHtml(); App.hydrateIcons(dfmEl); }
          if (costEl) costEl.innerHTML = this._renderCostHtml();
          if (actElNow) { actElNow.innerHTML = this._renderActionsHtml(); App.hydrateIcons(actElNow); }
        }
      } catch (e) {
        console.warn('Estimate update failed:', e);
      }
    }, 150);
  },

  _refreshRightPanels() {
    const prevEl = document.getElementById('ow-preview-body');
    const dfmEl = document.getElementById('ow-dfm-card');
    const costEl = document.getElementById('ow-cost-card');
    const actEl = document.getElementById('ow-actions-bar');
    if (prevEl) { prevEl.innerHTML = this._renderPreviewHtml(); this._scheduleCanvasRedraw(); }
    if (dfmEl) { dfmEl.innerHTML = this._renderDfmHtml(); App.hydrateIcons(dfmEl); }
    if (costEl) costEl.innerHTML = this._renderCostHtml();
    if (actEl) { actEl.innerHTML = this._renderActionsHtml(); App.hydrateIcons(actEl); }
  },

  async autoSaveDraftBeforeLeave() {
    clearTimeout(this.data._estTimer);
    if (this.data._skipAutoDraftOnLeave) {
      this.data._skipAutoDraftOnLeave = false;
      return;
    }
    if (!this.data.scannedOrder && !this.data.orderId && !this.data.dirty) return;
    if (this.data.scannedOrder && this.data.scannedOrder.status && this.data.scannedOrder.status !== 'draft' && !this.data.dirty) return;
    const payload = document.getElementById('ow-name')
      ? this._collectFormSpecs()
      : (this.data._pendingSpecs || { order_id: this.data.orderId, pcb_id: this.data.pcbId });
    payload.allow_empty_draft = true;
    payload.auto_save = true;
    payload._cached_kicad_layers = this.data.scannedOrder?.pcb_files?.kicad_layers;
    try {
      const res = await fetch('/api/orders/save_draft', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      const out = await res.json();
      if (out.success && out.order) {
        this.data.orderId = out.order._id;
        this.data.scannedOrder = out.order;
        this.data.dirty = false;
      }
      await App.loadOrders();
    } catch (e) {
      console.warn('Auto-save draft failed:', e);
    }
  },

  _upsertOrderInState(ord) {
    if (!ord || !ord._id || typeof App === 'undefined') return;
    const idx = App.state.orders.findIndex(o => o._id === ord._id);
    if (idx >= 0) App.state.orders[idx] = ord;
    else App.state.orders.unshift(ord);
    const cnt = document.getElementById('nav-orders-count');
    if (cnt) cnt.textContent = App.state.orders.length;
  },

  async saveDraft() {
    clearTimeout(this.data._estTimer);
    if (!this.data.orderId && !this.data.dirty) return;
    if (this.data._submitting) return;
    this.data._submitting = true;
    const btn = document.querySelector('#ow-actions-bar button[onclick="OrderWizard.saveDraft()"]');
    const origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = 'Saving Draft...'; }
    try {
      const payload = Object.assign({}, this._collectFormSpecs(), {
        allow_empty_draft: true,
        _cached_kicad_layers: this.data.scannedOrder?.pcb_files?.kicad_layers,
      });
      const res = await fetch('/api/orders/save_draft', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      const out = await res.json();
      if (out.success) {
        this.data.dirty = false;
        this.data._skipAutoDraftOnLeave = true;
        this._upsertOrderInState(out.order);
        App.switchView('orders');
      } else alert(out.error || 'Failed saving draft.');
    } finally {
      this.data._submitting = false;
      if (btn && document.body.contains(btn)) { btn.disabled = false; btn.textContent = origText; }
    }
  },

  async confirmVerify() {
    clearTimeout(this.data._estTimer);
    if (!this.data.orderId || this.data._submitting) return;
    this.data._submitting = true;
    const btn = document.querySelector('#ow-actions-bar button[onclick="OrderWizard.confirmVerify()"]');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span>Verifying Design...</span>';
    }
    try {
      const payload = Object.assign({}, this._collectFormSpecs(), {
        _cached_kicad_layers: this.data.scannedOrder?.pcb_files?.kicad_layers,
      });
      const res = await fetch('/api/orders/confirm_verify', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      const out = await res.json();
      if (out.success) {
        this.data.dirty = false;
        this.data._skipAutoDraftOnLeave = true;
        this._upsertOrderInState(out.order);
        App.switchView('orders');
      } else alert(out.error || 'Failed verifying order.');
    } finally {
      this.data._submitting = false;
      if (btn && document.body.contains(btn)) {
        btn.disabled = false;
        const bar = document.getElementById('ow-actions-bar');
        if (bar) { bar.innerHTML = this._renderActionsHtml(); App.hydrateIcons(bar); }
      }
    }
  },

  async resetScan() {
    await this.autoSaveDraftBeforeLeave();
    this.data._skipAutoDraftOnLeave = true;
    await this.startNew();
  },

  _readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(r.result);
      r.onerror = reject;
      r.readAsDataURL(file);
    });
  },
};

window.addEventListener('beforeunload', () => {
  if (typeof App !== 'undefined' && App.state.activeView === 'orders/new' &&
      !OrderWizard.data._skipAutoDraftOnLeave &&
      (OrderWizard.data.scannedOrder || OrderWizard.data.orderId || OrderWizard.data.dirty)) {
    const payload = document.getElementById('ow-name')
      ? OrderWizard._collectFormSpecs()
      : { order_id: OrderWizard.data.orderId, pcb_id: OrderWizard.data.pcbId };
    payload.allow_empty_draft = true;
    payload.auto_save = true;
    if (navigator.sendBeacon) {
      navigator.sendBeacon('/api/orders/save_draft', new Blob([JSON.stringify(payload)], { type: 'application/json' }));
    }
  }
});
