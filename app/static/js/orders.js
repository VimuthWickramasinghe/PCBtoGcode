/**
 * Notion-Styled Orders Database (Kanban + Table Views)
 * Chronologically ordered by import time/date, Draft Re-upload/Cancel,
 * Thumbnail Cards, Order Detail Traceability Modal, and "Create Job" Selection Screen.
 */
const OrdersView = {
  COLUMNS: [
    { key: 'draft', label: 'Draft' },
    { key: 'design_verified', label: 'Design Verified' },
    { key: 'in_production', label: 'In Production' },
    { key: 'shipping', label: 'Shipping' },
    { key: 'completed', label: 'Completed' },
    { key: 'cancelled', label: 'Cancelled' },
  ],

  statusLabel(status) {
    const extra = {
      waiting_list: 'Waiting List',
      testing_inspection: 'Testing & Inspection',
      done: 'Completed',
    };
    if (extra[status]) return extra[status];
    const found = this.COLUMNS.find(c => c.key === status);
    return found ? found.label : status;
  },

  render(vp) {
    const bar = document.getElementById('top-action-bar');
    const verifiedSelectedCount = App.state.selectedOrderIds.size;

    bar.innerHTML = `
      <div class="segmented" role="group" aria-label="Database view type">
        <button type="button" class="seg-btn ${App.state.ordersViewType === 'kanban' ? 'active' : ''}" onclick="OrdersView.setViewType('kanban')">
          <span data-icon="kanban"></span><span>Board</span>
        </button>
        <button type="button" class="seg-btn ${App.state.ordersViewType === 'table' ? 'active' : ''}" onclick="OrdersView.setViewType('table')">
          <span data-icon="table"></span><span>Table</span>
        </button>
      </div>
      <button type="button" class="btn btn-secondary" onclick="OrdersView.toggleSort()">
        Sort: ${App.state.ordersSortDir === 'desc' ? 'Newest First' : 'Oldest First'}
      </button>
      <button type="button" class="btn btn-secondary" onclick="App.switchView('orders/create-job')">
        <span data-icon="layers"></span>
        <span>Create Job${verifiedSelectedCount ? ` (${verifiedSelectedCount})` : ''}</span>
      </button>
      <button type="button" class="btn btn-primary" onclick="OrderWizard.startNew()">
        <span data-icon="plus"></span><span>New Order</span>
      </button>
    `;

    const orders = this.getFilteredOrders();

    vp.innerHTML = `
      <div class="page-container">
        <div class="order-hub-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:4px;">
              <span class="mode-badge mode-badge-order">Order Management · Customer Intake</span>
            </div>
            <h1 class="page-h1">PCB Orders</h1>
            <p class="page-desc">Manage customer PCB quotes, Gerber verification &amp; DFM checks before batching verified orders into CNC Production Jobs.</p>
          </div>
          <div class="filter-bar-row">
            <input type="search" class="input" placeholder="Filter by PCB ID or name..." value="${App.esc(App.state.ordersSearch)}" oninput="OrdersView.setSearch(this.value)">
            <select class="select" onchange="OrdersView.setFilter(this.value)">
              <option value="all" ${App.state.ordersFilterStatus === 'all' ? 'selected' : ''}>All Statuses</option>
              ${this.COLUMNS.map(c => `<option value="${c.key}" ${App.state.ordersFilterStatus === c.key ? 'selected' : ''}>${c.label}</option>`).join('')}
            </select>
          </div>
        </div>

        <div id="orders-content">
          ${App.state.ordersViewType === 'kanban' ? this.renderKanban(orders) : this.renderTable(orders)}
        </div>
      </div>
    `;
    App.hydrateIcons(vp);
    App.hydrateIcons(bar);
  },

  getFilteredOrders() {
    let list = [...App.state.orders];
    const q = App.state.ordersSearch.trim().toLowerCase();
    const st = App.state.ordersFilterStatus;
    if (st !== 'all') list = list.filter(o => o.status === st);
    if (q) {
      list = list.filter(o =>
        (o.project_name || '').toLowerCase().includes(q) ||
        (o.pcb_info?.pcb_id || '').toLowerCase().includes(q) ||
        (o._id || '').toLowerCase().includes(q)
      );
    }
    list.sort((a, b) => {
      const cmp = (a.created_at || '').localeCompare(b.created_at || '');
      return App.state.ordersSortDir === 'desc' ? -cmp : cmp;
    });
    return list;
  },

  setViewType(t) { App.state.ordersViewType = t; this.render(document.getElementById('app-viewport')); },
  toggleSort() { App.state.ordersSortDir = App.state.ordersSortDir === 'desc' ? 'asc' : 'desc'; this.render(document.getElementById('app-viewport')); },
  setSearch(val) {
    App.state.ordersSearch = val;
    const host = document.getElementById('orders-content');
    if (host) {
      host.innerHTML = App.state.ordersViewType === 'kanban' ? this.renderKanban(this.getFilteredOrders()) : this.renderTable(this.getFilteredOrders());
      App.hydrateIcons(host);
    }
  },
  setFilter(val) { App.state.ordersFilterStatus = val; this.render(document.getElementById('app-viewport')); },

  renderKanban(orders) {
    return `
      <div class="kanban-board">
        ${this.COLUMNS.map(col => {
          const colOrders = orders.filter(o => o.status === col.key);
          return `
            <div class="kanban-col">
              <div class="kanban-col-head">
                <span class="pill pill-${col.key}">${col.label}</span>
                <span class="mono field-hint">${colOrders.length}</span>
              </div>
              ${colOrders.length === 0 ? `<div class="field-hint" style="padding:12px 4px; text-align:center;">No orders</div>` : colOrders.map(o => this.renderCard(o)).join('')}
            </div>
          `;
        }).join('')}
      </div>
    `;
  },

  renderCard(o) {
    const imgSrc = o.thumbnail_url || o.preview_top_url;
    const pcbId = o.pcb_info?.pcb_id || o._id;
    const qty = o.pcb_info?.batch?.quantity ?? 0;
    const cost = o.final_costing || o.costing || {};
    const costLabel = cost.final_cost != null ? `${cost.symbol || ''}${cost.final_cost} Final` : (cost.unit_cost != null ? `${cost.symbol || ''}${cost.unit_cost}/unit` : 'N/A');
    const totalLabel = cost.total_cost != null ? `${cost.symbol || ''}${cost.total_cost}` : '';
    const isSel = App.state.selectedOrderIds.has(o._id);

    return `
      <div class="job-card ${isSel ? 'selected' : ''}" onclick="${o.status === 'draft' ? `OrderWizard.openResume('${o._id}')` : `OrdersView.openDetail('${o._id}')`}">
        ${imgSrc ? `<img class="job-card-thumb" src="${App.esc(imgSrc)}" alt="${App.esc(o.project_name)}">` : `<div class="job-card-thumb" style="display:flex;align-items:center;justify-content:center;"><span class="field-hint mono">Draft Preview</span></div>`}
        <div class="job-card-body">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:6px;">
            <strong style="font-size:13.5px; line-height:1.3;">${App.esc(o.project_name)}</strong>
            ${o.status === 'design_verified' ? `
              <input type="checkbox" ${isSel ? 'checked' : ''} onclick="event.stopPropagation(); OrdersView.toggleSelect('${o._id}', this.checked)" title="Select for Production Job">
            ` : ''}
          </div>
          <div class="mono field-hint">${App.esc(pcbId)} &middot; ${qty} pcs${o.physical_specs?.dimensions_mm?.width ? ` &middot; ${o.physical_specs.dimensions_mm.width}&times;${o.physical_specs.dimensions_mm.height}mm` : ''}</div>
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:2px 8px; margin-top:2px;">
            <span class="mono" style="font-size:12px; font-weight:600; white-space:nowrap;">${App.esc(costLabel)}</span>
            ${totalLabel ? `<span class="field-hint mono" style="white-space:nowrap;">${App.esc(totalLabel)}</span>` : ''}
          </div>
          ${o.assigned_job_id ? `<div class="field-hint mono" style="margin-top:2px;">Job ${App.esc(o.assigned_job_id)} (${o.job_progress || 0}%)</div>` : ''}
          ${(o.status === 'shipping' || o.status === 'completed') ? `
            <div style="display:flex; justify-content:space-between; align-items:center; margin-top:4px;">
              <span class="pill pill-${o.status}" style="font-size:10.5px;">${qty} board(s) &middot; ${App.esc(this.statusLabel(o.status))}</span>
            </div>
          ` : ''}
          ${o.status === 'draft' ? `
            <div style="display:flex; gap:6px; margin-top:4px;">
              <button type="button" class="btn btn-primary btn-sm" style="flex:1;" onclick="event.stopPropagation(); OrderWizard.openResume('${o._id}')">Edit Draft</button>
              <button type="button" class="btn btn-secondary btn-sm" onclick="event.stopPropagation(); OrdersView.openDetail('${o._id}')" title="Order Details &amp; Delete">Details</button>
            </div>
          ` : ''}
        </div>
      </div>
    `;
  },

  renderTable(orders) {
    return `
      <div class="table-wrap">
        <table class="notion-table">
          <thead>
            <tr>
              <th style="width:36px;">Sel</th>
              <th>Preview</th>
              <th>Order Name</th>
              <th>PCB ID</th>
              <th>Units</th>
              <th>Cost</th>
              <th>Job &amp; Sheets</th>
              <th>Imported</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${orders.length === 0 ? `<tr><td colspan="10" class="field-hint" style="text-align:center; padding:24px;">No orders match filter.</td></tr>` : orders.map(o => {
              const cost = o.final_costing || o.costing || {};
              const costTxt = cost.final_cost != null ? `${cost.symbol || ''}${cost.final_cost}` : `${cost.symbol || ''}${cost.total_cost || 0}`;
              const unitTxt = cost.unit_cost != null ? `${cost.symbol || ''}${cost.unit_cost}/pc` : '';
              const imgSrc = o.thumbnail_url || o.preview_top_url;
              return `
                <tr style="cursor:pointer;" onclick="${o.status === 'draft' ? `OrderWizard.openResume('${o._id}')` : `OrdersView.openDetail('${o._id}')`}">
                  <td onclick="event.stopPropagation();">
                    ${o.status === 'design_verified' ? `<input type="checkbox" ${App.state.selectedOrderIds.has(o._id) ? 'checked' : ''} onchange="OrdersView.toggleSelect('${o._id}', this.checked)">` : ''}
                  </td>
                  <td>${imgSrc ? `<img src="${App.esc(imgSrc)}" style="width:48px; height:32px; object-fit:cover; border-radius:4px; border:1px solid var(--border-hairline);">` : '-'}</td>
                  <td><strong>${App.esc(o.project_name)}</strong></td>
                  <td class="mono">${App.esc(o.pcb_info?.pcb_id || o._id)}</td>
                  <td class="mono">${o.pcb_info?.batch?.quantity ?? 0} pcs</td>
                  <td class="mono">${App.esc(costTxt)} <span class="field-hint">${App.esc(unitTxt)}</span></td>
                  <td class="mono">${o.assigned_job_id ? `${App.esc(o.assigned_job_id)} (${(o.assigned_sheets || []).join(', ')})` : '-'}</td>
                  <td class="mono field-hint">${App.esc((o.created_at || '').replace('T', ' ').slice(0, 16))}</td>
                  <td><span class="pill pill-${o.status}">${this.statusLabel(o.status)}</span></td>
                  <td onclick="event.stopPropagation();">
                    <div style="display:flex; gap:6px;">
                      ${o.status === 'draft' ? `<button type="button" class="btn btn-primary btn-sm" onclick="OrderWizard.openResume('${o._id}')">Continue Draft</button>` : ''}
                      ${o.status === 'draft' ? `<button type="button" class="btn btn-ghost btn-sm" onclick="OrdersView.cancelOrder('${o._id}')">Cancel</button>` : ''}
                      <button type="button" class="btn btn-ghost btn-sm" onclick="OrdersView.openDetail('${o._id}')">Inspect</button>
                    </div>
                  </td>
                </tr>
              `;
            }).join('')}
          </tbody>
        </table>
      </div>
    `;
  },

  toggleSelect(orderId, checked) {
    if (checked) App.state.selectedOrderIds.add(orderId);
    else App.state.selectedOrderIds.delete(orderId);
    this.render(document.getElementById('app-viewport'));
  },

  async openDetail(orderId) {
    const o = App.state.orders.find(x => x._id === orderId);
    if (!o) return;

    const assignedJob = o.assigned_job_id ? App.state.jobs.find(j => j.job_id === o.assigned_job_id || j._id === o.assigned_job_id) : null;
    const rough = o.costing || {};
    const finalC = o.final_costing;
    const imgSrc = o.thumbnail_url || o.preview_top_url;

    const bodyHtml = `
      <div class="grid-2 mb-4">
        <div>
          ${imgSrc ? `<img src="${App.esc(imgSrc)}" style="width:100%; border-radius:8px; border:1px solid var(--border-hairline); background:var(--bg-elevated);">` : '<div class="card-subtle">No thumbnail generated yet</div>'}
          <div style="display:flex; gap:8px; margin-top:10px; flex-wrap:wrap;">
            <a href="/bucket/download/gerbers/${encodeURIComponent(o._id)}" class="btn btn-secondary btn-sm">
              <span data-icon="download"></span><span>Gerber ZIP</span>
            </a>
            ${o.assigned_job_id ? `
              <a href="/bucket/download/gcode/${encodeURIComponent(o.assigned_job_id)}" class="btn btn-secondary btn-sm">
                <span data-icon="download"></span><span>Job G-Code ZIP</span>
              </a>
              <button type="button" class="btn btn-primary btn-sm" onclick="App.closeModal(); App.switchView('jobs/detail', '${App.esc(o.assigned_job_id)}')">
                Open Job Tab
              </button>
            ` : ''}
          </div>
        </div>

        <div style="display:flex; flex-direction:column; gap:10px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="pill pill-${o.status}">${this.statusLabel(o.status)}</span>
            <span class="mono field-hint">${App.esc(o.pcb_info?.pcb_id || o._id)}</span>
          </div>
          <div class="card-subtle">
            <div class="field-hint">Specs</div>
            <div class="mono" style="font-size:12.5px; margin-top:3px;">
              ${o.pcb_info?.batch?.quantity ?? 0} pcs &middot; ${o.physical_specs?.layer_count}L &middot;
              ${o.physical_specs?.dimensions_mm?.width || 0}&times;${o.physical_specs?.dimensions_mm?.height || 0}mm &middot;
              Mask: ${App.esc(o.visual_specs?.solder_mask_color || 'green')} &middot;
              Silk: ${App.esc(o.visual_specs?.silkscreen_color || 'white')} &middot;
              ${App.esc(o.physical_specs?.surface_finish)}
            </div>
          </div>
          <div class="card-subtle">
            <div class="field-hint">Estimated Cost (${App.esc(rough.currency || 'LKR')})</div>
            <div class="mono" style="font-weight:700;">${App.esc(rough.symbol || '')}${rough.unit_cost || 0}/board &middot; Total ${App.esc(rough.symbol || '')}${rough.total_cost || 0}</div>
            ${finalC ? `
              <div class="field-hint mt-2">Finalized CNC Machining Cost</div>
              <div class="mono" style="font-weight:700; color:var(--accent);">${App.esc(finalC.symbol || '')}${finalC.unit_cost}/board &middot; Total ${App.esc(finalC.symbol || '')}${finalC.total_cost} (${finalC.total_time_minutes} min)</div>
            ` : ''}
          </div>
          <div class="card-subtle">
            <div class="field-hint">CNC DFM Summary</div>
            <div style="font-size:12.5px; margin-top:3px;">Status: <strong>${App.esc((o.dfm?.status || 'pass').toUpperCase())}</strong> &middot; Min Drill: ${o.dfm?.metrics?.min_drill_dia_mm || '?'}mm &middot; ${(o.dfm?.issues || []).length} issue(s)</div>
          </div>
        </div>
      </div>

      ${(o.unit_ids && o.unit_ids.length) ? `
        <div class="card-subtle">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
            <strong style="font-size:13px;">Production Traceability (Job ${App.esc(o.assigned_job_id || '-')})</strong>
            <span class="mono field-hint">Progress: ${o.job_progress ?? (assignedJob?.progress_percent || 0)}% &middot; Sheets: ${(o.assigned_sheets || []).join(', ')}</span>
          </div>
          <div style="display:flex; flex-wrap:wrap; gap:6px;">
            ${o.unit_ids.map(uid => {
              const uSt = (o.unit_statuses && o.unit_statuses[uid]) || (o.status === 'completed' ? 'completed' : (o.status === 'shipping' ? 'shipping' : (o.job_status || 'in_production')));
              return `<span class="pill pill-${App.esc(uSt)} mono">${App.esc(uid)} &middot; ${App.esc(this.statusLabel(uSt))}</span>`;
            }).join('')}
          </div>
        </div>
      ` : ''}
    `;

    const footerHtml = `
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        ${o.status === 'draft' ? `<button type="button" class="btn btn-primary btn-sm" onclick="App.closeModal(); OrderWizard.openResume('${o._id}')">Continue Draft</button>` : ''}
        ${o.status === 'draft' ? `<button type="button" class="btn btn-secondary btn-sm" onclick="OrdersView.cancelOrder('${o._id}', true)">Cancel Order</button>` : ''}
        <button type="button" class="btn btn-danger btn-sm" onclick="OrdersView.deleteOrder('${o._id}')">Delete Order</button>
      </div>
      <button type="button" class="btn btn-ghost btn-sm" onclick="App.closeModal()">Close</button>
    `;
    App.openModal(`${o.project_name} — Order Details`, bodyHtml, footerHtml);
  },

  async cancelOrder(orderId, fromModal = false) {
    await fetch('/api/orders/update_status', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order_id: orderId, status: 'cancelled' }),
    });
    if (fromModal) App.closeModal();
    await App.refreshData();
    this.render(document.getElementById('app-viewport'));
  },

  async deleteOrder(orderId) {
    if (!confirm('Delete this Order and its uploaded Gerber files?')) return;
    await fetch('/api/orders/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order_id: orderId }),
    });
    App.closeModal();
    App.state.selectedOrderIds.delete(orderId);
    await App.refreshData();
    this.render(document.getElementById('app-viewport'));
  },

  renderCreateJobPage(vp) {
    const verified = App.state.orders.filter(o => o.status === 'design_verified');

    vp.innerHTML = `
      <div class="page-container" style="max-width:980px;">
        <div class="order-hub-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:4px;">
              <span class="mode-badge mode-badge-order">Order Management &middot; Batch Dispatch</span>
            </div>
            <h1 class="page-h1">Create Manufacturing Job</h1>
            <p class="page-desc">Select Design Verified Orders below. Our A4 Panelizer (<code>gcode_paralel_manufacture.py</code>) packs units onto A4 sheets, generates CNC G-code packages, and calculates finalized machining costs.</p>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" onclick="App.switchView('orders')">
            <span data-icon="arrowLeft"></span><span>Back to Orders</span>
          </button>
        </div>

        <div class="card mb-4">
          <div class="grid-3 mb-3">
            <div class="field-group">
              <label class="field-label" for="cj-job-title">Job Name (Optional)</label>
              <input id="cj-job-title" type="text" class="input" placeholder="Auto-generated if left blank">
            </div>
            <div class="field-group">
              <label class="field-label" for="cj-machine-id">Target CNC Machine</label>
              <select id="cj-machine-id" class="select" onchange="OrdersView._updateCreateJobPlanPreview()">
                ${(App.state.machines || []).length === 0 ? `<option value="">Default CNC Profile</option>` : (App.state.machines || []).map(m => {
                  const mid = m.machine_id || m._id;
                  const wa = m.work_area || {};
                  const ep = (m.transport || 'auto') === 'usb' ? `USB ${m.serial_port || 'auto'}` : `${m.host || '192.168.8.109'}`;
                  return `<option value="${App.esc(mid)}" ${m.is_default ? 'selected' : ''}>${App.esc(m.name)} (${App.esc((m.firmware || 'fluidnc').toUpperCase())} &middot; ${App.esc(ep)} &middot; Mill ${wa.bed_milling_x_mm || 260}&times;${wa.bed_milling_y_mm || 165} mm)</option>`;
                }).join('')}
              </select>
            </div>
            <div class="field-group">
              <label class="field-label" for="cj-plan-id">Plan Processor (Milling Order)</label>
              <select id="cj-plan-id" class="select" onchange="OrdersView._updateCreateJobPlanPreview()">
                <option value="">Follow Machine's Assigned Plan</option>
                ${(App.state.tooling?.plans || []).map(p => `<option value="${App.esc(p.plan_id)}">${App.esc(p.name)}</option>`).join('')}
              </select>
            </div>
          </div>
          <div id="cj-plan-preview" class="field-hint mono mb-4" style="padding:7px 10px; border-radius:6px; background:var(--bg-sidebar); border:1px solid var(--border-hairline);"></div>

          <h3 style="margin:0 0 12px 0; font-size:15px; font-weight:600;">Select Verified Orders</h3>
          ${verified.length === 0 ? `
            <div class="callout callout-info">
              <span>No Design Verified Orders ready yet. Create and verify at least one Order first.</span>
            </div>
          ` : `
            <div style="display:flex; flex-direction:column; gap:10px;">
              ${verified.map(o => {
                const imgSrc = o.thumbnail_url || o.preview_top_url;
                const cost = o.costing || {};
                const qty = o.pcb_info?.batch?.quantity ?? 1;
                return `
                  <label class="card-subtle" style="display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; cursor:pointer; padding:10px 14px;">
                    <div style="display:flex; align-items:center; gap:12px; min-width:0; flex:1 1 240px;">
                      <input type="checkbox" ${App.state.selectedOrderIds.has(o._id) ? 'checked' : ''} onchange="OrdersView.toggleCreateJobSelect('${o._id}', this.checked)">
                      ${imgSrc ? `<img src="${App.esc(imgSrc)}" alt="${App.esc(o.project_name)}" style="width:76px; height:50px; object-fit:cover; border-radius:6px; border:1px solid var(--border-strong); background:var(--bg-surface); flex-shrink:0;">` : `<div style="width:76px; height:50px; border-radius:6px; border:1px dashed var(--border-strong); display:flex; align-items:center; justify-content:center; flex-shrink:0;" class="field-hint mono">No Img</div>`}
                      <div style="min-width:0;">
                        <div style="font-weight:600; font-size:14px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${App.esc(o.project_name)}</div>
                        <div class="mono field-hint" style="word-break:break-word;">
                          ${App.esc(o.pcb_info?.pcb_id)} &middot; ${qty} pcs &middot;
                          ${o.physical_specs?.dimensions_mm?.width || 50}&times;${o.physical_specs?.dimensions_mm?.height || 50} mm &middot;
                          Mask: ${App.esc(o.visual_specs?.solder_mask_color || 'green')}
                        </div>
                      </div>
                    </div>
                    <div style="text-align:right; margin-left:auto;" class="mono">
                      <div style="font-weight:600; font-size:13px;">${App.esc(cost.symbol || '')}${cost.total_cost || 0}</div>
                      <div class="field-hint">${App.esc(cost.symbol || '')}${cost.unit_cost || 0}/pc rough</div>
                    </div>
                  </label>
                `;
              }).join('')}
            </div>
          `}
        </div>

        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;" id="cj-footer">
          ${this._renderCreateJobFooterHtml()}
        </div>
      </div>
    `;
    this._updateCreateJobPlanPreview();
    App.hydrateIcons(vp);
  },

  async _updateCreateJobPlanPreview() {
    const el = document.getElementById('cj-plan-preview');
    if (!el) return;
    const mid = (document.getElementById('cj-machine-id')?.value || '').trim();
    const pid = (document.getElementById('cj-plan-id')?.value || '').trim();
    const m = (App.state.machines || []).find(x => (x.machine_id || x._id) === mid);
    const ep = m ? ((m.transport || 'auto') === 'usb' ? `USB ${m.serial_port || 'auto'}` : `${m.host || ''}${m.net_port && Number(m.net_port) !== 80 ? ':' + m.net_port : ''}`) : '';
    const mInfo = m ? `${m.name} (${(m.firmware || 'fluidnc').toUpperCase()} · ${ep}) | ` : '';
    const plans = App.state.tooling?.plans || [];
    const effPid = pid || m?.process_plan_id || App.state.tooling?.default_plan_id;
    const plan = plans.find(p => p.plan_id === effPid) || plans[0];
    const seqTxt = plan
      ? `Plan "${plan.name}": ${(plan.stages || []).filter(s => s.enabled !== false).map((s, i) => `${i + 1}. ${s.label}`).join(' -> ') || 'No enabled steps'}`
      : 'Milling order: Default Pipeline Sequence';
    const orderIds = Array.from(App.state.selectedOrderIds || []);
    el.innerHTML = `${App.esc(mInfo + seqTxt)}<div id="cj-smart-tool-line" style="margin-top:4px; color:var(--accent);">Resolving smart tool selection for ${orderIds.length} selected order(s)...</div>`;

    try {
      const res = await fetch('/api/tools/preview_selection', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ machine_id: mid, plan_id: effPid, order_ids: orderIds }),
      });
      const out = await res.json();
      const lineEl = document.getElementById('cj-smart-tool-line');
      if (!lineEl || !out.success) return;
      const tm = out.tool_meta || {};
      const dc = out.drilling_catalog || [];
      const hints = out.smart_summary?.hints || {};
      const pitchBadge = hints.is_fine_pitch ? ' [Fine-Pitch PCB Detected]' : '';
      lineEl.innerHTML = `<strong>Smart Tools${App.esc(pitchBadge)}:</strong>`
        + (typeof Icons !== 'undefined' && Icons.toolPreviewChipsHtml ? Icons.toolPreviewChipsHtml(tm, dc) : '');
    } catch (_) {}
  },

  toggleCreateJobSelect(orderId, checked) {
    if (checked) App.state.selectedOrderIds.add(orderId);
    else App.state.selectedOrderIds.delete(orderId);
    const ft = document.getElementById('cj-footer');
    if (ft) { ft.innerHTML = this._renderCreateJobFooterHtml(); App.hydrateIcons(ft); }
    this._updateCreateJobPlanPreview();
  },

  _generatingJob: false,

  _renderCreateJobFooterHtml() {
    const cnt = App.state.selectedOrderIds.size;
    return `
      <span class="field-hint mono">${cnt} order(s) selected</span>
      <button type="button" id="btn-cj-generate" class="btn btn-primary" ${cnt === 0 ? 'disabled' : ''} onclick="OrdersView.confirmGenerateJob()">
        <span data-icon="check"></span><span>Confirm &amp; Generate Job + G-Code Buckets</span>
      </button>
    `;
  },

  async confirmGenerateJob() {
    if (this._generatingJob) return;
    const orderIds = Array.from(App.state.selectedOrderIds);
    if (!orderIds.length) return;
    const btn = document.getElementById('btn-cj-generate');
    const origHtml = btn ? btn.innerHTML : '';
    this._generatingJob = true;
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span>Generating Job &amp; G-Code Buckets...</span>';
    }
    try {
      const title = (document.getElementById('cj-job-title')?.value || '').trim();
      const machineId = (document.getElementById('cj-machine-id')?.value || '').trim();
      const planId = (document.getElementById('cj-plan-id')?.value || '').trim();
      const res = await fetch('/api/jobs/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ order_ids: orderIds, title, machine_id: machineId || undefined, plan_id: planId || undefined }),
      });
      const out = await res.json();
      if (!out.success) {
        alert(out.error || 'Failed generating Manufacturing Job.');
        return;
      }
      App.state.selectedOrderIds.clear();
      await App.refreshData();
      App.switchView('jobs/detail', out.job.job_id);
    } catch (e) {
      alert('Failed generating Manufacturing Job: ' + e);
    } finally {
      this._generatingJob = false;
      if (btn && document.body.contains(btn)) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
    }
  },
};
