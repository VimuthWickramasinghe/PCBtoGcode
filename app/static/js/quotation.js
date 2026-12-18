/**
 * Cost & Quotation Studio
 * - Logical costing engine controls:
 *   1. Service Charge: Toggle Enabled/Disabled, Percentage (%) vs Static Charge (Per Board or Per Order)
 *   2. Base Substrate, Engineering & Area Rules + Workshop Currency sync
 *   3. Solder Mask Colors: Enable/Disable any color (None Free, Green, Black, etc.), edit costs/swatches, add custom colors
 *   4. All Selectable PCB Options: Silkscreen, Surface Finish, Copper Layers, Thickness, Copper Weight, Material, Extras
 *   5. Automated Gerber/DFM Complexity Rules & Finalized CNC Machining Rates
 *   6. Live Sticky Cost Simulator showing exact real-time backend breakdown
 */
const QuotationView = {
  cfg: {},
  draft: {},
  currencies: {},
  activeCurrency: 'LKR',
  activeGroupFilter: 'all',
  dirty: false,
  saveBanner: null,
  _simTimer: null,
  sim: {
    width: 80,
    height: 60,
    quantity: 5,
    layer_count: '2',
    material: 'FR-4 Standard TG130-140',
    thickness_mm: '1.6',
    copper_weight: '1oz',
    solder_mask_color: 'green',
    silkscreen_color: 'white',
    surface_finish: 'LeadFree_HASL',
    distinct_designs: 1,
    gold_fingers: false,
    castellated_holes: false,
    without_producer_mark: false,
  },
  previewResult: null,

  OPTION_GROUP_META: [
    { key: 'silkscreen', title: 'Silkscreen Legend Colors', desc: 'Component markings ("None" is Free & warns in Create Order)', hasHex: true, canAdd: true, addTitle: 'Silkscreen Ink', placeholder: 'e.g. Yellow Ink', defaultHex: '#facc15', defaultCost: 150, protectedKeys: ['none', 'white'] },
    { key: 'surface_finish', title: 'Surface Finish Options', desc: 'Pad plating exposed through solder mask', hasHex: true, canAdd: true, addTitle: 'Surface Finish', placeholder: 'e.g. Immersion Silver', defaultHex: '#e2e8f0', defaultCost: 350, protectedKeys: ['Bare_Copper'] },
    { key: 'layers', title: 'Copper Layers & Area Multipliers', desc: 'Enable/disable layer counts or add new layer tiers (e.g. 6 Layers)', hasMultiplier: true, canAdd: true, addTitle: 'Layer Tier', placeholder: 'e.g. 6 Layers', keyPlaceholder: 'Layers # (e.g. 6)', defaultMult: 3.6, defaultCost: 0, protectedKeys: ['1', '2'] },
    { key: 'thickness', title: 'Board Thickness (mm)', desc: 'FR-4 / core thicknesses offered in Create Order', hasHex: false, canAdd: true, addTitle: 'Thickness', placeholder: 'e.g. 2.4 mm (Heavy)', keyPlaceholder: 'mm (e.g. 2.4)', defaultCost: 220, protectedKeys: ['1.6'] },
    { key: 'copper_weight', title: 'Copper Foil Weight', desc: 'Finished copper thickness options', hasHex: false, canAdd: true, addTitle: 'Copper Weight', placeholder: 'e.g. 3 oz (105 µm)', defaultCost: 850, protectedKeys: ['1oz'] },
    { key: 'materials', title: 'Base Material Substrates', desc: 'Laminate types & per-board material surcharges', hasHex: false, canAdd: true, addTitle: 'Material', placeholder: 'e.g. Polyimide Flex', defaultCost: 650, protectedKeys: ['FR-4 Standard TG130-140'] },
    { key: 'extras', title: 'Special Process & Multi-Design Options', desc: 'Toggle built-in flags or add custom special process options', hasHex: false, canAdd: true, addTitle: 'Special Option', placeholder: 'e.g. Edge Plating', defaultCost: 400, allowAllDisabled: true, protectedKeys: ['extra_design', 'gold_fingers', 'castellated_holes', 'without_producer_mark'] },
    { key: 'fabrication_methods', title: 'Fabrication Methods', desc: 'Manufacturing pipelines shown in Create Order', hasHex: false, canAdd: true, addTitle: 'Fabrication Method', placeholder: 'e.g. Factory Outsource', defaultCost: 0, protectedKeys: ['CNC Milling'] },
    { key: 'ecad_tools', title: 'ECAD Tools', desc: 'Gerber generator tools offered in Create Order', hasHex: false, canAdd: true, addTitle: 'ECAD Tool', placeholder: 'e.g. Proteus / DipTrace', defaultCost: 0, protectedKeys: ['KiCad'] },
  ],

  DFM_RULE_META: [
    { key: 'small_vcut', label: 'Small Sub-Dimension V-Cut Fee', threshField: 'threshold_mm', threshLabel: 'Max Side < (mm)', step: '0.5' },
    { key: 'complex_slots', label: 'Complex / Milled Slots Fee', threshField: null },
    { key: 'high_hole_density', label: 'High Hole Density Fee', threshField: 'threshold_holes', threshLabel: 'Holes > count', step: '50' },
    { key: 'micro_drill', label: 'Micro-Drill Bit Surcharge', threshField: 'threshold_mm', threshLabel: 'Drill < (mm)', step: '0.05' },
    { key: 'extra_tool', label: 'Extra Distinct Drill Sizes Fee', threshField: 'threshold_tools', threshLabel: 'Free Tools <= count', step: '1', unitSuffix: '/tool' },
  ],

  _clone(obj) {
    return JSON.parse(JSON.stringify(obj || {}));
  },

  _currSymbol() {
    const c = this.currencies[this.activeCurrency] || {};
    return c.symbol || (this.draft.currency?.symbol || 'Rs. ');
  },

  _currFactor() {
    const c = this.currencies[this.activeCurrency] || {};
    return Number(c.factor) || 1.0;
  },

  _fmtPriceBadge(lkrVal) {
    const v = Number(lkrVal) || 0;
    if (v <= 0) return `<span class="cost-free-pill">Free</span>`;
    const conv = Math.round(v * this._currFactor() * 100) / 100;
    const sym = this._currSymbol();
    const numTxt = this._currFactor() === 1 ? Math.round(conv).toLocaleString() : conv.toFixed(2);
    return `<span class="opt-price">+${App.esc(sym)}${numTxt}</span>`;
  },

  async render(vp) {
    const container = vp || document.getElementById('app-viewport');
    if (!container) return;

    const res = await fetch('/api/quotation_config');
    const data = await res.json();
    this.cfg = data.config || {};
    this.draft = this._clone(this.cfg);
    this.currencies = data.currencies || {};
    this.activeCurrency = (data.active_currency || this.draft.currency?.code || 'LKR').toUpperCase();
    this.dirty = false;
    this.saveBanner = null;
    this._syncSimSelections();

    this._renderDom(container);
    await this.runPreviewNow();
  },

  _syncSimSelections() {
    const cat = this.draft.option_catalog || {};
    const ensureEnabled = (group, field, fallback) => {
      const list = cat[group] || [];
      const enabled = list.filter(x => x.enabled !== false);
      if (!enabled.length) return;
      if (!enabled.some(x => String(x.key) === String(this.sim[field]))) {
        this.sim[field] = String(enabled[0].key || fallback);
      }
    };
    ensureEnabled('solder_mask', 'solder_mask_color', 'green');
    ensureEnabled('silkscreen', 'silkscreen_color', 'white');
    ensureEnabled('surface_finish', 'surface_finish', 'LeadFree_HASL');
    ensureEnabled('layers', 'layer_count', '2');
    ensureEnabled('thickness', 'thickness_mm', '1.6');
    ensureEnabled('copper_weight', 'copper_weight', '1oz');
    ensureEnabled('materials', 'material', 'FR-4 Standard TG130-140');
  },

  _renderDom(container) {
    const d = this.draft;
    const svc = d.default_service_charge || { enabled: true, type: 'percentage', static_scope: 'per_board', value: 15 };
    const svcType = svc.type === 'flat' ? 'static' : (svc.type || 'percentage');
    const svcEnabled = svc.enabled !== false;
    const svcScope = svc.static_scope || 'per_board';
    const cat = d.option_catalog || {};
    const masks = cat.solder_mask || [];
    const dfm = d.dfm_rules || {};
    const currSym = this._currSymbol();

    let svcDesc = '';
    if (!svcEnabled) {
      svcDesc = 'Service charge is disabled (Rs. 0 added to quotes).';
    } else if (svcType === 'percentage') {
      svcDesc = `Adds <strong>${Number(svc.value || 0)}%</strong> on top of the manufacturing subtotal per board (scales linearly with quantity).`;
    } else if (svcScope === 'per_order') {
      svcDesc = `Adds a fixed <strong>LKR ${Number(svc.value || 0).toLocaleString()}</strong> once per order regardless of quantity (divided across boards in Per-Board column).`;
    } else {
      svcDesc = `Adds a static <strong>LKR ${Number(svc.value || 0).toLocaleString()}</strong> to every board (Order Total = Per Board &times; Quantity).`;
    }

    container.innerHTML = `
      <div class="page-container" style="max-width:1360px;">
        <div class="order-hub-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <span class="mode-badge mode-badge-order" style="margin-bottom:4px;">Order Management · Quoting &amp; Catalog</span>
            <h1 class="page-h1">Cost &amp; Quotation Rules</h1>
            <p class="page-desc">Configure logical per-board &amp; order pricing, enable/disable PCB options &amp; solder mask colors, add custom colors, and switch Service Charge between Percentage (%) and Static Charge.</p>
          </div>
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span id="qc-save-status" class="pill ${this.dirty ? 'pill-shipping' : (this.saveBanner ? 'pill-design_verified' : 'pill-draft')}">
              ${this.dirty ? 'Unsaved changes' : (this.saveBanner ? App.esc(this.saveBanner) : 'Synced with DB')}
            </span>
            <button type="button" class="btn btn-secondary btn-sm" onclick="QuotationView.resetDefaults()">Reset Defaults</button>
            <button type="button" class="btn btn-primary" onclick="QuotationView.saveConfig()">
              <span data-icon="check"></span><span>Save Quotation Rules</span>
            </button>
          </div>
        </div>

        <div class="split-quotation">
          <!-- LEFT COLUMN: CONFIGURATION CARDS -->
          <div style="display:flex; flex-direction:column; gap:16px;">

            <!-- 1. SERVICE CHARGE RATE (STATIC OR PERCENTAGE) -->
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:12px;">
                <div>
                  <h3 style="margin:0; font-size:15px; font-weight:600;">1. Service Charge Rate</h3>
                  <div class="field-hint">Choose Percentage (%) or a fixed Static Charge applied per board or per order</div>
                </div>
                <label style="display:inline-flex; align-items:center; gap:8px; cursor:pointer;">
                  <span class="field-hint" style="font-weight:600;" id="qc-svc-enabled-lbl">${svcEnabled ? 'Enabled' : 'Disabled'}</span>
                  <span class="notion-switch">
                    <input id="qc-svc-enabled" type="checkbox" ${svcEnabled ? 'checked' : ''} onchange="QuotationView.setServiceEnabled(this.checked)">
                    <span class="notion-slider"></span>
                  </span>
                </label>
              </div>

              <div class="grid-3" style="opacity:${svcEnabled ? '1' : '0.5'}; pointer-events:${svcEnabled ? 'auto' : 'none'};">
                <div class="field-group">
                  <label class="field-label">Rate Type</label>
                  <div class="segmented" style="width:100%; justify-content:space-between;">
                    <button type="button" class="seg-btn ${svcType === 'percentage' ? 'active' : ''}" style="flex:1; justify-content:center;" onclick="QuotationView.setServiceType('percentage')">Percentage (%)</button>
                    <button type="button" class="seg-btn ${svcType === 'static' ? 'active' : ''}" style="flex:1; justify-content:center;" onclick="QuotationView.setServiceType('static')">Static Charge</button>
                  </div>
                </div>

                <div class="field-group">
                  <label class="field-label" for="qc-svc-val">${svcType === 'percentage' ? 'Percentage Rate (%)' : 'Static Amount (LKR base)'}</label>
                  <div style="display:flex; align-items:center; gap:6px;">
                    <input id="qc-svc-val" type="number" min="0" step="${svcType === 'percentage' ? '0.5' : '10'}" class="input mono" value="${svc.value ?? 15}" oninput="QuotationView.onServiceValInput(this.value)">
                    <span class="unit-highlight-badge">${svcType === 'percentage' ? '%' : 'LKR'}</span>
                  </div>
                </div>

                <div class="field-group">
                  <label class="field-label">${svcType === 'static' ? 'Static Charge Scope' : 'Scaling Rule'}</label>
                  ${svcType === 'static' ? `
                    <div class="segmented" style="width:100%; justify-content:space-between;">
                      <button type="button" class="seg-btn ${svcScope === 'per_board' ? 'active' : ''}" style="flex:1; justify-content:center;" onclick="QuotationView.setServiceScope('per_board')">Per Board</button>
                      <button type="button" class="seg-btn ${svcScope === 'per_order' ? 'active' : ''}" style="flex:1; justify-content:center;" onclick="QuotationView.setServiceScope('per_order')">Per Order</button>
                    </div>
                  ` : `
                    <div class="input mono" style="display:flex; align-items:center; background:var(--bg-elevated); color:var(--text-secondary); font-size:12px;">Applied to Board Subtotal</div>
                  `}
                </div>
              </div>

              <div class="svc-summary-box" id="qc-svc-summary">
                <span>${svcDesc}</span>
                <span class="pill ${svcEnabled ? 'pill-design_verified' : 'pill-draft'} mono">
                  ${!svcEnabled ? 'OFF' : (svcType === 'percentage' ? `${svc.value ?? 0}%` : `Static LKR ${svc.value ?? 0} (${svcScope === 'per_order' ? 'Order' : 'Board'})`)}
                </span>
              </div>
            </div>

            <!-- 2. BASE CURRENCY & SUBSTRATE RATES -->
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:12px;">
                <div>
                  <h3 style="margin:0; font-size:15px; font-weight:600;">2. Currency Display &amp; Base Substrate Rates (LKR)</h3>
                  <div class="field-hint">All base prices are stored in LKR and displayed in your active workshop currency (${App.esc(this.activeCurrency)} / ${App.esc(currSym)})</div>
                </div>
              </div>
              <div class="grid-3">
                <div class="field-group">
                  <label class="field-label" for="qc-curr">Active Display Currency</label>
                  <select id="qc-curr" class="select mono" onchange="QuotationView.onCurrencyChange(this.value)">
                    ${['LKR', 'USD', 'EUR', 'GBP', 'INR'].map(c => {
                      const info = this.currencies[c] || {};
                      return `<option value="${c}" ${this.activeCurrency === c ? 'selected' : ''}>${c} (${info.symbol || ''}) &middot; ${info.country || ''}</option>`;
                    }).join('')}
                  </select>
                </div>
                <div class="field-group"><label class="field-label" for="qc-cm2">Substrate Rate / cm&sup2; (LKR)</label><input id="qc-cm2" type="number" min="0" step="0.5" class="input mono" value="${d.price_per_cm2 ?? 6}" oninput="QuotationView.onBaseField('price_per_cm2', this.value, 0)"></div>
                <div class="field-group"><label class="field-label" for="qc-minarea">Min Chargeable Area (cm&sup2;)</label><input id="qc-minarea" type="number" min="1" step="1" class="input mono" value="${d.min_area_cm2 ?? 25}" oninput="QuotationView.onBaseField('min_area_cm2', this.value, 1)"></div>
                <div class="field-group"><label class="field-label" for="qc-setup">CAM Prep Fee / Board (LKR)</label><input id="qc-setup" type="number" min="0" step="10" class="input mono" value="${d.base_setup_fee ?? 250}" oninput="QuotationView.onBaseField('base_setup_fee', this.value, 0)"></div>
                <div class="field-group"><label class="field-label" for="qc-eng">Engineering Fee / Board (LKR)</label><input id="qc-eng" type="number" min="0" step="10" class="input mono" value="${d.engineering_fee ?? 100}" oninput="QuotationView.onBaseField('engineering_fee', this.value, 0)"></div>
                <div class="field-group"><label class="field-label">Base Rate Model</label><div class="input mono" style="display:flex; align-items:center; background:var(--bg-elevated); font-size:12px;">Linear (Per Board &times; Qty)</div></div>
              </div>
            </div>

            <!-- 3. SOLDER MASK COLORS (ENABLE/DISABLE, PRICE, HEX, ADD CUSTOM COLORS) -->
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
                <div>
                  <h3 style="margin:0; font-size:15px; font-weight:600;">3. Solder Mask Colors</h3>
                  <div class="field-hint">Toggle which solder mask options appear in Create Order (${masks.filter(m => m.enabled !== false).length} of ${masks.length} active). Set cost to <strong>0</strong> for Free.</div>
                </div>
                <span class="pill pill-design_verified mono">${masks.filter(m => m.enabled !== false).length} Enabled</span>
              </div>

              <div class="catalog-list">
                ${masks.map((m, idx) => {
                  const enabled = m.enabled !== false;
                  const canDelete = m.custom || !['none', 'green', 'black'].includes(m.key);
                  return `
                    <div class="catalog-row ${enabled ? '' : 'is-disabled'}" data-cat-row="solder_mask-${idx}">
                      <div class="catalog-left">
                        <label class="notion-switch" title="${enabled ? 'Enabled in Create Order' : 'Disabled in Create Order'}">
                          <input type="checkbox" ${enabled ? 'checked' : ''} onchange="QuotationView.toggleCatalogItem('solder_mask', ${idx}, this.checked)">
                          <span class="notion-slider"></span>
                        </label>
                        <input type="color" class="color-swatch-input" value="${App.esc(m.hex || '#156c3e')}" onchange="QuotationView.updateCatalogField('solder_mask', ${idx}, 'hex', this.value)" title="Pick board preview color">
                        <input type="text" class="input" style="max-width:175px; height:30px; font-weight:600;" value="${App.esc(m.label)}" oninput="QuotationView.updateCatalogField('solder_mask', ${idx}, 'label', this.value)">
                        ${m.key === 'none' ? `<span class="pill pill-cancelled" style="font-size:10.5px;">Triggers No-Mask Alert</span>` : ''}
                        ${m.custom ? `<span class="pill pill-testing_inspection" style="font-size:10.5px;">Custom</span>` : ''}
                      </div>
                      <div class="catalog-right">
                        <span class="field-hint">LKR</span>
                        <input type="number" min="0" step="10" class="input mono" style="width:90px; height:30px; text-align:right;" value="${Number(m.cost_lkr || 0)}" oninput="QuotationView.updateCatalogCost('solder_mask', ${idx}, this.value)">
                        <span id="qc-badge-solder_mask-${idx}">${this._fmtPriceBadge(m.cost_lkr)}</span>
                        ${!enabled ? `<span class="cost-disabled-pill">Hidden</span>` : ''}
                        ${canDelete ? `<button type="button" class="btn btn-ghost btn-sm" style="height:28px; padding:0 7px; color:var(--danger-fg);" onclick="QuotationView.removeCatalogItem('solder_mask', ${idx})" title="Remove color"><span data-icon="trash"></span></button>` : ''}
                      </div>
                    </div>
                  `;
                }).join('')}
              </div>

              <div class="add-option-bar">
                <strong style="font-size:12.5px;">Add Custom Color:</strong>
                <input id="qc-new-solder_mask-hex" type="color" class="color-swatch-input" value="#0ea5e9" title="Board color swatch">
                <input id="qc-new-solder_mask-label" type="text" class="input" style="max-width:185px; height:30px;" placeholder="e.g. Cyan / Orange">
                <input id="qc-new-solder_mask-cost" type="number" min="0" step="10" class="input mono" style="max-width:110px; height:30px;" placeholder="Cost (LKR)" value="180">
                <button type="button" class="btn btn-secondary btn-sm" onclick="QuotationView.addCustomOption('solder_mask')">
                  <span data-icon="plus"></span><span>Add Color</span>
                </button>
              </div>
            </div>

            <!-- 4. ALL PCB SPECIFICATION OPTIONS (SILKSCREEN, FINISH, LAYERS, THICKNESS, COPPER, MATERIAL, EXTRAS) -->
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:12px;">
                <div>
                  <h3 style="margin:0; font-size:15px; font-weight:600;">4. Board Option Availability &amp; Surcharges</h3>
                  <div class="field-hint">Enable or disable individual options offered during order creation and set per-board surcharges</div>
                </div>
                <div class="segmented" style="flex-wrap:wrap;">
                  ${[
                    { k: 'all', l: 'All' },
                    { k: 'silkscreen', l: 'Silkscreen' },
                    { k: 'surface_finish', l: 'Finish' },
                    { k: 'layers', l: 'Layers' },
                    { k: 'thickness', l: 'Thickness' },
                    { k: 'copper_weight', l: 'Copper' },
                    { k: 'materials', l: 'Material' },
                    { k: 'extras', l: 'Extras' },
                    { k: 'fabrication_methods', l: 'Fab Method' },
                    { k: 'ecad_tools', l: 'ECAD Tools' },
                  ].map(t => `<button type="button" class="seg-btn ${this.activeGroupFilter === t.k ? 'active' : ''}" style="font-size:11.5px; height:24px; padding:0 8px;" onclick="QuotationView.setGroupFilter('${t.k}')">${t.l}</button>`).join('')}
                </div>
              </div>

              <div style="display:flex; flex-direction:column; gap:14px;">
                ${this.OPTION_GROUP_META
                  .filter(gm => this.activeGroupFilter === 'all' || this.activeGroupFilter === gm.key)
                  .map(gm => {
                    const items = cat[gm.key] || [];
                    return `
                      <div>
                        <div style="display:flex; justify-content:space-between; align-items:baseline; margin-bottom:6px;">
                          <strong style="font-size:13px;">${gm.title}</strong>
                          <span class="field-hint">${gm.desc}</span>
                        </div>
                        <div class="catalog-list">
                          ${items.map((it, idx) => {
                            const enabled = it.enabled !== false;
                            const canDel = it.custom && !gm.protectedKeys.includes(it.key);
                            return `
                              <div class="catalog-row ${enabled ? '' : 'is-disabled'}" data-cat-row="${gm.key}-${idx}">
                                <div class="catalog-left">
                                  <label class="notion-switch">
                                    <input type="checkbox" ${enabled ? 'checked' : ''} onchange="QuotationView.toggleCatalogItem('${gm.key}', ${idx}, this.checked)">
                                    <span class="notion-slider"></span>
                                  </label>
                                  ${gm.hasHex ? `<input type="color" class="color-swatch-input" value="${App.esc(it.hex || '#cbd5e1')}" onchange="QuotationView.updateCatalogField('${gm.key}', ${idx}, 'hex', this.value)">` : ''}
                                  <input type="text" class="input" style="max-width:210px; height:30px; font-weight:500;" value="${App.esc(it.label)}" oninput="QuotationView.updateCatalogField('${gm.key}', ${idx}, 'label', this.value)">
                                  ${gm.key === 'silkscreen' && it.key === 'none' ? `<span class="pill pill-cancelled" style="font-size:10px;">No-Silk Alert</span>` : ''}
                                </div>
                                <div class="catalog-right">
                                  ${gm.hasMultiplier ? `
                                    <span class="field-hint">Area &times;</span>
                                    <input type="number" min="0.1" step="0.1" class="input mono" style="width:72px; height:30px; text-align:right;" value="${Number(it.multiplier ?? 1.0)}" oninput="QuotationView.updateCatalogMultiplier('${gm.key}', ${idx}, this.value)">
                                  ` : ''}
                                  <span class="field-hint">+LKR</span>
                                  <input type="number" min="0" step="10" class="input mono" style="width:88px; height:30px; text-align:right;" value="${Number(it.cost_lkr || 0)}" oninput="QuotationView.updateCatalogCost('${gm.key}', ${idx}, this.value)">
                                  <span id="qc-badge-${gm.key}-${idx}">${this._fmtPriceBadge(it.cost_lkr)}</span>
                                  ${canDel ? `<button type="button" class="btn btn-ghost btn-sm" style="height:28px; padding:0 7px; color:var(--danger-fg);" onclick="QuotationView.removeCatalogItem('${gm.key}', ${idx})"><span data-icon="trash"></span></button>` : ''}
                                </div>
                              </div>
                            `;
                          }).join('')}
                        </div>
                        ${gm.canAdd ? `
                          <div class="add-option-bar">
                            <span class="field-hint"><strong>Add ${gm.addTitle || gm.key}:</strong></span>
                            ${gm.hasHex ? `<input id="qc-new-${gm.key}-hex" type="color" class="color-swatch-input" value="${gm.defaultHex || '#0ea5e9'}" title="Preview swatch color">` : ''}
                            ${gm.keyPlaceholder ? `<input id="qc-new-${gm.key}-key" type="text" class="input mono" style="max-width:128px; height:30px;" placeholder="${gm.keyPlaceholder}">` : ''}
                            <input id="qc-new-${gm.key}-label" type="text" class="input" style="max-width:190px; height:30px;" placeholder="${gm.placeholder || 'Name'}">
                            ${gm.hasMultiplier ? `<input id="qc-new-${gm.key}-mult" type="number" min="0.1" step="0.1" class="input mono" style="max-width:96px; height:30px;" value="${gm.defaultMult || 3.6}" title="Area Multiplier (x)">` : ''}
                            <input id="qc-new-${gm.key}-cost" type="number" min="0" step="10" class="input mono" style="max-width:105px; height:30px;" value="${gm.defaultCost ?? 0}" title="Surcharge (LKR)">
                            <button type="button" class="btn btn-secondary btn-sm" onclick="QuotationView.addCustomOption('${gm.key}')">
                              <span data-icon="plus"></span><span>Add</span>
                            </button>
                          </div>
                        ` : ''}
                      </div>
                    `;
                  }).join('')}
              </div>
            </div>

            <!-- 5. AUTOMATED GERBER / DFM EXTRA-CHARGE RULES -->
            <div class="card">
              <div style="margin-bottom:10px;">
                <h3 style="margin:0; font-size:15px; font-weight:600;">5. Automated Gerber &amp; DFM Extra-Charge Rules</h3>
                <div class="field-hint">Automatically triggered during Gerber scanning based on board geometry, hole count, and drill tools</div>
              </div>
              <div class="catalog-list">
                ${this.DFM_RULE_META.map(rm => {
                  const rule = dfm[rm.key] || { enabled: true, cost_lkr: 0 };
                  const enabled = rule.enabled !== false;
                  return `
                    <div class="catalog-row ${enabled ? '' : 'is-disabled'}">
                      <div class="catalog-left">
                        <label class="notion-switch">
                          <input type="checkbox" ${enabled ? 'checked' : ''} onchange="QuotationView.toggleDfmRule('${rm.key}', this.checked)">
                          <span class="notion-slider"></span>
                        </label>
                        <span style="font-size:13px; font-weight:500;">${rm.label}</span>
                      </div>
                      <div class="catalog-right">
                        ${rm.threshField ? `
                          <span class="field-hint">${rm.threshLabel}</span>
                          <input type="number" min="0" step="${rm.step}" class="input mono" style="width:82px; height:30px; text-align:right;" value="${rule[rm.threshField] ?? 0}" oninput="QuotationView.updateDfmField('${rm.key}', '${rm.threshField}', this.value)">
                        ` : ''}
                        <span class="field-hint">LKR</span>
                        <input type="number" min="0" step="10" class="input mono" style="width:88px; height:30px; text-align:right;" value="${Number(rule.cost_lkr || 0)}" oninput="QuotationView.updateDfmField('${rm.key}', 'cost_lkr', this.value)">
                        <span id="qc-dfm-badge-${rm.key}">${this._fmtPriceBadge(rule.cost_lkr)}</span>
                      </div>
                    </div>
                  `;
                }).join('')}
              </div>
            </div>

            <!-- 6. FINALIZED CNC MACHINING RATES -->
            <div class="card">
              <div style="margin-bottom:10px;">
                <h3 style="margin:0; font-size:15px; font-weight:600;">6. Finalized CNC Machining Rates (G-Code Production Jobs)</h3>
                <div class="field-hint">Used when panelizing verified orders onto A4 FR-4 sheets to compute final machining time + wear + material cost</div>
              </div>
              <div class="grid-4">
                <div class="field-group"><label class="field-label" for="qc-hourly">CNC Hourly Rate (LKR/hr)</label><input id="qc-hourly" type="number" min="0" step="100" class="input mono" value="${d.machine_hourly_rate ?? 4500}" oninput="QuotationView.onBaseField('machine_hourly_rate', this.value, 0)"></div>
                <div class="field-group"><label class="field-label" for="qc-a4">Raw A4 FR-4 Sheet (LKR)</label><input id="qc-a4" type="number" min="0" step="50" class="input mono" value="${d.raw_a4_material_cost ?? 1500}" oninput="QuotationView.onBaseField('raw_a4_material_cost', this.value, 0)"></div>
                <div class="field-group"><label class="field-label" for="qc-twear">Tool Change Fee (LKR)</label><input id="qc-twear" type="number" min="0" step="10" class="input mono" value="${d.tool_change_fee ?? 150}" oninput="QuotationView.onBaseField('tool_change_fee', this.value, 0)"></div>
                <div class="field-group"><label class="field-label" for="qc-hwear">Bit Wear / Hole (LKR)</label><input id="qc-hwear" type="number" min="0" step="0.5" class="input mono" value="${d.hole_wear_fee ?? 2}" oninput="QuotationView.onBaseField('hole_wear_fee', this.value, 0)"></div>
              </div>
            </div>
          </div>

          <!-- RIGHT STICKY COLUMN: LIVE COST SIMULATOR -->
          <div class="sticky-preview-col">
            <div class="card">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:10px;">
                <div>
                  <h3 style="margin:0; font-size:15px; font-weight:600;">Live Cost Simulator</h3>
                  <div class="field-hint">Tests your live rules &amp; enabled options</div>
                </div>
                <span class="pill pill-in_production mono">${App.esc(this.activeCurrency)}</span>
              </div>

              <div class="grid-3 mb-3">
                <div class="field-group"><label class="field-label" for="sim-w">Width (mm)</label><input id="sim-w" type="number" min="5" class="input mono" style="height:30px;" value="${this.sim.width}" oninput="QuotationView.onSimChange('width', this.value, true)"></div>
                <div class="field-group"><label class="field-label" for="sim-h">Height (mm)</label><input id="sim-h" type="number" min="5" class="input mono" style="height:30px;" value="${this.sim.height}" oninput="QuotationView.onSimChange('height', this.value, true)"></div>
                <div class="field-group"><label class="field-label" for="sim-qty">Quantity</label><input id="sim-qty" type="number" min="1" class="input mono" style="height:30px;" value="${this.sim.quantity}" oninput="QuotationView.onSimChange('quantity', this.value, true)"></div>
              </div>

              <div class="grid-2 mb-3">
                <div class="field-group">
                  <label class="field-label" for="sim-mask">Solder Mask (Active)</label>
                  <select id="sim-mask" class="select" style="height:30px;" onchange="QuotationView.onSimChange('solder_mask_color', this.value)">
                    ${(cat.solder_mask || []).filter(m => m.enabled !== false).map(m => `<option value="${App.esc(m.key)}" ${this.sim.solder_mask_color === m.key ? 'selected' : ''}>${App.esc(m.label)}</option>`).join('')}
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label" for="sim-silk">Silkscreen (Contrast Sync)</label>
                  <select id="sim-silk" class="select" style="height:30px;" onchange="QuotationView.onSimChange('silkscreen_color', this.value)">
                    ${(cat.silkscreen || []).filter(s => s.enabled !== false).map(s => `<option value="${App.esc(s.key)}" ${this.sim.silkscreen_color === s.key ? 'selected' : ''}>${App.esc(s.label)}</option>`).join('')}
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label" for="sim-finish">Surface Finish</label>
                  <select id="sim-finish" class="select" style="height:30px;" onchange="QuotationView.onSimChange('surface_finish', this.value)">
                    ${(cat.surface_finish || []).filter(f => f.enabled !== false).map(f => `<option value="${App.esc(f.key)}" ${this.sim.surface_finish === f.key ? 'selected' : ''}>${App.esc(f.label)}</option>`).join('')}
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label" for="sim-layers">Copper Layers</label>
                  <select id="sim-layers" class="select" style="height:30px;" onchange="QuotationView.onSimChange('layer_count', this.value)">
                    ${(cat.layers || []).filter(l => l.enabled !== false).map(l => `<option value="${App.esc(l.key)}" ${String(this.sim.layer_count) === String(l.key) ? 'selected' : ''}>${App.esc(l.label)} (${l.multiplier}x)</option>`).join('')}
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label" for="sim-thickness">Thickness</label>
                  <select id="sim-thickness" class="select" style="height:30px;" onchange="QuotationView.onSimChange('thickness_mm', this.value)">
                    ${(cat.thickness || []).filter(t => t.enabled !== false).map(t => `<option value="${App.esc(t.key)}" ${String(this.sim.thickness_mm) === String(t.key) ? 'selected' : ''}>${App.esc(t.label)}</option>`).join('')}
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label" for="sim-cu">Copper Weight</label>
                  <select id="sim-cu" class="select" style="height:30px;" onchange="QuotationView.onSimChange('copper_weight', this.value)">
                    ${(cat.copper_weight || []).filter(c => c.enabled !== false).map(c => `<option value="${App.esc(c.key)}" ${this.sim.copper_weight === c.key ? 'selected' : ''}>${App.esc(c.label)}</option>`).join('')}
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label" for="sim-mat">Base Material</label>
                  <select id="sim-mat" class="select" style="height:30px;" onchange="QuotationView.onSimChange('material', this.value)">
                    ${(cat.materials || []).filter(m => m.enabled !== false).map(m => `<option value="${App.esc(m.key)}" ${this.sim.material === m.key ? 'selected' : ''}>${App.esc(m.label)}</option>`).join('')}
                  </select>
                </div>
              </div>

              <div id="qc-sim-output">
                ${this._renderSimulatorResultHtml()}
              </div>

              <div style="display:flex; justify-content:flex-end; margin-top:14px;">
                <button type="button" class="btn btn-primary" style="width:100%;" onclick="QuotationView.saveConfig()">
                  <span data-icon="check"></span><span>Save &amp; Sync Draft Orders</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    `;
    App.hydrateIcons(container);
  },

  _renderSimulatorResultHtml() {
    const c = this.previewResult;
    if (!c) {
      return `<div class="card-subtle field-hint">Calculating live quote...</div>`;
    }
    const sym = App.esc(c.symbol || '');
    const qty = c.quantity || 1;
    return `
      <div class="table-wrap mb-3" style="max-height:240px; overflow-y:auto;">
        <table class="notion-table" style="font-size:12px;">
          <thead>
            <tr>
              <th style="padding:6px 10px;">Cost Item</th>
              <th style="padding:6px 10px; text-align:right;">Per Board</th>
              <th style="padding:6px 10px; text-align:right;">&times; ${qty}</th>
            </tr>
          </thead>
          <tbody>
            ${(c.breakdown || []).map(b => `
              <tr>
                <td style="padding:5px 10px;">${App.esc(b.item)}</td>
                <td class="mono field-hint" style="padding:5px 10px; text-align:right;">${sym}${b.unit_cost}</td>
                <td class="mono" style="padding:5px 10px; text-align:right;">${sym}${b.cost}</td>
              </tr>
            `).join('')}
            <tr>
              <td style="padding:6px 10px; font-weight:600;">${App.esc(c.service_charge_label || 'Service Charge')}</td>
              <td class="mono field-hint" style="padding:6px 10px; text-align:right;">${sym}${c.unit_service_charge}</td>
              <td class="mono" style="padding:6px 10px; text-align:right; font-weight:600;">${sym}${c.service_charge}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px;">
        <div class="card-subtle" style="padding:10px;">
          <div class="field-hint">Estimated Per Board</div>
          <div class="mono" style="font-size:17px; font-weight:700; color:var(--accent);">${sym}${c.unit_cost}</div>
        </div>
        <div class="card-subtle" style="padding:10px;">
          <div class="field-hint">Estimated Order Total</div>
          <div class="mono" style="font-size:17px; font-weight:700;">${sym}${c.total_cost}</div>
        </div>
      </div>
    `;
  },

  _markDirty() {
    this.dirty = true;
    this.saveBanner = null;
    const st = document.getElementById('qc-save-status');
    if (st) {
      st.className = 'pill pill-shipping';
      st.textContent = 'Unsaved changes';
    }
    clearTimeout(this._simTimer);
    this._simTimer = setTimeout(() => this.runPreviewNow(), 80);
  },

  async runPreviewNow() {
    try {
      const res = await fetch('/api/quotation_config/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          config: this.draft,
          currency: this.activeCurrency,
          specs: {
            dimensions_mm: { width: Number(this.sim.width) || 50, height: Number(this.sim.height) || 50 },
            quantity: Math.max(1, parseInt(this.sim.quantity, 10) || 1),
            layer_count: this.sim.layer_count || '2',
            material: this.sim.material,
            thickness_mm: this.sim.thickness_mm,
            copper_weight: this.sim.copper_weight,
            solder_mask_color: this.sim.solder_mask_color,
            silkscreen_color: this.sim.silkscreen_color,
            surface_finish: this.sim.surface_finish,
            distinct_designs: this.sim.distinct_designs,
            gold_fingers: this.sim.gold_fingers,
            castellated_holes: this.sim.castellated_holes,
            without_producer_mark: this.sim.without_producer_mark,
          },
        }),
      });
      const out = await res.json();
      if (out.success && out.costing) {
        this.previewResult = out.costing;
        const host = document.getElementById('qc-sim-output');
        if (host) host.innerHTML = this._renderSimulatorResultHtml();
      }
    } catch (e) {
      console.warn('Preview calculation failed:', e);
    }
  },

  setGroupFilter(groupKey) {
    this.activeGroupFilter = groupKey;
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  setServiceEnabled(checked) {
    this.draft.default_service_charge = Object.assign(
      { enabled: true, type: 'percentage', static_scope: 'per_board', value: 15 },
      this.draft.default_service_charge,
      { enabled: !!checked }
    );
    this.dirty = true;
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  setServiceType(mode) {
    const cur = this.draft.default_service_charge || {};
    let nextVal = Number(cur.value || 0);
    if (mode === 'static' && cur.type === 'percentage' && nextVal === 15) nextVal = 250;
    if (mode === 'percentage' && cur.type === 'static' && nextVal > 100) nextVal = 15;
    this.draft.default_service_charge = {
      enabled: cur.enabled !== false,
      type: mode,
      static_scope: cur.static_scope || 'per_board',
      value: nextVal,
    };
    this.dirty = true;
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  setServiceScope(scope) {
    this.draft.default_service_charge = Object.assign(
      { enabled: true, type: 'static', static_scope: 'per_board', value: 250 },
      this.draft.default_service_charge,
      { static_scope: scope }
    );
    this.dirty = true;
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  onServiceValInput(val) {
    const num = Math.max(0, parseFloat(val) || 0);
    this.draft.default_service_charge = Object.assign(
      { enabled: true, type: 'percentage', static_scope: 'per_board', value: 0 },
      this.draft.default_service_charge,
      { value: num }
    );
    const svc = this.draft.default_service_charge;
    const sumEl = document.getElementById('qc-svc-summary');
    if (sumEl) {
      const txt = svc.type === 'percentage'
        ? `Adds <strong>${num}%</strong> on top of the manufacturing subtotal per board (scales linearly with quantity).`
        : (svc.static_scope === 'per_order'
          ? `Adds a fixed <strong>LKR ${num.toLocaleString()}</strong> once per order regardless of quantity (divided across boards in Per-Board column).`
          : `Adds a static <strong>LKR ${num.toLocaleString()}</strong> to every board (Order Total = Per Board &times; Quantity).`);
      const badgeTxt = svc.type === 'percentage' ? `${num}%` : `Static LKR ${num} (${svc.static_scope === 'per_order' ? 'Order' : 'Board'})`;
      sumEl.innerHTML = `<span>${txt}</span><span class="pill pill-design_verified mono">${badgeTxt}</span>`;
    }
    this._markDirty();
  },

  onCurrencyChange(code) {
    this.activeCurrency = code;
    const cInfo = this.currencies[code] || {};
    this.draft.currency = Object.assign({}, this.draft.currency, {
      code,
      symbol: cInfo.symbol || 'Rs. ',
    });
    this.dirty = true;
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  onBaseField(field, val, minVal = 0) {
    this.draft[field] = Math.max(minVal, parseFloat(val) || 0);
    this._markDirty();
  },

  toggleCatalogItem(group, idx, checked) {
    const list = (this.draft.option_catalog || {})[group] || [];
    if (!list[idx]) return;
    if (!checked && group !== 'extras') {
      const activeOthers = list.filter((it, i) => i !== idx && it.enabled !== false);
      if (activeOthers.length === 0) {
        alert('At least one option in this category must remain enabled.');
        this._renderDom(document.getElementById('app-viewport'));
        return;
      }
    }
    list[idx].enabled = !!checked;
    this.dirty = true;
    this._syncSimSelections();
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  updateCatalogField(group, idx, field, val) {
    const list = (this.draft.option_catalog || {})[group] || [];
    if (!list[idx]) return;
    list[idx][field] = val;
    this._markDirty();
  },

  updateCatalogCost(group, idx, val) {
    const list = (this.draft.option_catalog || {})[group] || [];
    if (!list[idx]) return;
    const cost = Math.max(0, parseFloat(val) || 0);
    list[idx].cost_lkr = cost;
    const badge = document.getElementById(`qc-badge-${group}-${idx}`);
    if (badge) badge.innerHTML = this._fmtPriceBadge(cost);
    this._markDirty();
  },

  updateCatalogMultiplier(group, idx, val) {
    const list = (this.draft.option_catalog || {})[group] || [];
    if (!list[idx]) return;
    list[idx].multiplier = Math.max(0.1, parseFloat(val) || 1.0);
    this._markDirty();
  },

  addCustomOption(group) {
    const keyEl = document.getElementById(`qc-new-${group}-key`);
    const lblEl = document.getElementById(`qc-new-${group}-label`);
    const costEl = document.getElementById(`qc-new-${group}-cost`);
    const hexEl = document.getElementById(`qc-new-${group}-hex`);
    const multEl = document.getElementById(`qc-new-${group}-mult`);
    const rawKey = (keyEl?.value || '').trim();
    const rawLabel = (lblEl?.value || '').trim();
    const label = rawLabel || (group === 'layers' && rawKey ? `${rawKey} Layers` : (group === 'thickness' && rawKey ? `${rawKey} mm` : ''));
    if (!label) {
      alert('Please enter a name or value for the new option first.');
      return;
    }
    const cat = this.draft.option_catalog || {};
    const list = cat[group] || [];
    const existingKeys = new Set(list.map(x => String(x.key).toLowerCase()));

    let key = '';
    if (group === 'materials' || group === 'fabrication_methods' || group === 'ecad_tools') {
      key = rawKey || label;
    } else if (group === 'layers') {
      const mNum = rawKey.match(/\d+/) || label.match(/\d+/);
      key = mNum ? mNum[0] : (label.toLowerCase().replace(/[^a-z0-9]+/g, '_') || '6');
    } else if (group === 'thickness') {
      const mNum = (rawKey || label).match(/\d+(\.\d+)?/);
      key = mNum ? mNum[0] : (label.toLowerCase().replace(/[^a-z0-9.]+/g, '_') || '2.4');
    } else {
      key = rawKey || label.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'custom';
    }

    const baseKey = key;
    let n = 2;
    while (existingKeys.has(key.toLowerCase())) { key = `${baseKey}_${n++}`; }

    const item = {
      key,
      label,
      cost_lkr: Math.max(0, parseFloat(costEl?.value) || 0),
      enabled: true,
      custom: true,
    };
    if (group === 'solder_mask' || group === 'silkscreen' || group === 'surface_finish') {
      item.hex = hexEl?.value || '#0ea5e9';
    }
    if (group === 'layers') {
      item.multiplier = Math.max(0.1, parseFloat(multEl?.value) || 1.0);
    }
    list.push(item);
    cat[group] = list;
    this.draft.option_catalog = cat;
    this.dirty = true;
    this._syncSimSelections();
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  removeCatalogItem(group, idx) {
    const list = (this.draft.option_catalog || {})[group] || [];
    if (list.length <= 1) return;
    list.splice(idx, 1);
    if (group !== 'extras' && !list.some(x => x.enabled !== false) && list[0]) {
      list[0].enabled = true;
    }
    this.dirty = true;
    this._syncSimSelections();
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  toggleDfmRule(ruleKey, checked) {
    this.draft.dfm_rules = this.draft.dfm_rules || {};
    this.draft.dfm_rules[ruleKey] = Object.assign({}, this.draft.dfm_rules[ruleKey], { enabled: !!checked });
    this.dirty = true;
    this._renderDom(document.getElementById('app-viewport'));
    this.runPreviewNow();
  },

  updateDfmField(ruleKey, field, val) {
    this.draft.dfm_rules = this.draft.dfm_rules || {};
    const num = Math.max(0, parseFloat(val) || 0);
    this.draft.dfm_rules[ruleKey] = Object.assign({}, this.draft.dfm_rules[ruleKey], { [field]: num });
    if (field === 'cost_lkr') {
      const badge = document.getElementById(`qc-dfm-badge-${ruleKey}`);
      if (badge) badge.innerHTML = this._fmtPriceBadge(num);
    }
    this._markDirty();
  },

  onSimChange(field, val, isNumeric = false) {
    this.sim[field] = isNumeric ? (parseFloat(val) || 1) : val;
    if (field === 'solder_mask_color' && typeof GerberCanvas !== 'undefined') {
      const cat = this.draft.option_catalog || {};
      const mObj = (cat.solder_mask || []).find(m => m.key === val);
      const enabledSilks = (cat.silkscreen || []).filter(s => s.enabled !== false).map(s => s.key);
      const nextSilk = GerberCanvas.resolveContrastSilkscreen(val, mObj?.hex, this.sim.silkscreen_color, enabledSilks);
      this.sim.silkscreen_color = nextSilk;
      const silkSel = document.getElementById('sim-silk');
      if (silkSel) silkSel.value = nextSilk;
    }
    clearTimeout(this._simTimer);
    this._simTimer = setTimeout(() => this.runPreviewNow(), 40);
  },

  async saveConfig() {
    const payload = Object.assign({}, this.draft, {
      sync_account_currency: true,
    });
    const res = await fetch('/api/quotation_config/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const out = await res.json();
    if (!out.success) {
      alert(out.error || 'Failed saving quotation config.');
      return;
    }
    this.cfg = out.config || this.draft;
    this.draft = this._clone(this.cfg);
    this.activeCurrency = (out.active_currency || this.activeCurrency).toUpperCase();
    if (typeof OrderWizard !== 'undefined') {
      OrderWizard.data.quotationConfig = this.cfg;
      OrderWizard.data.priceLabels = out.price_labels || OrderWizard.data.priceLabels;
      OrderWizard.data.activeCurrency = this.activeCurrency;
      OrderWizard.data.activeCountry = out.active_country || OrderWizard.data.activeCountry;
    }
    this.dirty = false;
    const syncedTxt = out.updated_drafts > 0
      ? `Saved · ${out.updated_drafts} draft(s) updated`
      : 'Saved & Synced';
    this.saveBanner = syncedTxt;
    await App.loadOrders();
    this._renderDom(document.getElementById('app-viewport'));
    await this.runPreviewNow();
  },

  async resetDefaults() {
    if (!confirm('Reset all costing rules, solder mask colors, and service charge back to defaults?')) return;
    const res = await fetch('/api/quotation_config/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reset_defaults: true }),
    });
    const out = await res.json();
    if (out.success) {
      this.cfg = out.config || {};
      this.draft = this._clone(this.cfg);
      this.dirty = false;
      this.saveBanner = 'Defaults restored';
      await App.loadOrders();
      this._renderDom(document.getElementById('app-viewport'));
      await this.runPreviewNow();
    }
  },
};
