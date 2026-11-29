/**
 * Jobs Race-Line Board & Embedded gcode_paralel_manufacture.py Job Studio
 * - Each Job can contain 1 or more A4 Sheets (S01, S02, ...)
 * - Race-Line Board shows every Job progressing Waiting List -> In Production -> Testing -> Shipping -> Done
 * - Opening a Job renders its Sheet Progress Strip + Full Embedded gcode_paralel_manufacture.py UI
 *   (Dispatch, Gerber, Units, Sheets, CNC Bed, Macros; Checklist removed completely)
 */
const JobsRaceLine = {
  _listenerAttached: false,

  _ensureIframeSyncListener() {
    if (this._listenerAttached) return;
    this._listenerAttached = true;
    window.addEventListener('message', async ev => {
      if (ev.data && ev.data.type === 'job_progress_updated' && ev.data.job_id) {
        await App.refreshData();
        if (App.state.activeView === 'jobs/detail' && App.state.activeJobId === ev.data.job_id) {
          this.refreshJobStripOnly(ev.data.job_id);
        }
      }
    });
  },

  stageLabel(st) {
    return ({
      waiting_list: 'Waiting List',
      in_production: 'In Production',
      testing_inspection: 'Testing & Inspection',
      shipping: 'Shipping',
      done: 'Completed',
      completed: 'Completed',
    }[st] || st);
  },

  render(vp) {
    this._ensureIframeSyncListener();
    const bar = document.getElementById('top-action-bar');
    bar.innerHTML = `
      <div class="segmented" role="group">
        <button type="button" class="seg-btn ${!App.state.jobsCompact ? 'active' : ''}" onclick="JobsRaceLine.setCompact(false)">Race-Line</button>
        <button type="button" class="seg-btn ${App.state.jobsCompact ? 'active' : ''}" onclick="JobsRaceLine.setCompact(true)">Compact</button>
      </div>
      <button type="button" class="btn btn-primary" onclick="App.switchView('orders/create-job')">
        <span data-icon="plus"></span><span>New Job from Orders</span>
      </button>
    `;

    const jobs = [...App.state.jobs].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
    const activeJobs = jobs.filter(j => j.status !== 'shipping' && j.status !== 'done');
    const shipmentJobs = jobs.filter(j => j.status === 'shipping');
    const completedJobs = jobs.filter(j => j.status === 'done');

    vp.innerHTML = `
      <div class="page-container">
        <div class="page-header">
          <h1 class="page-h1">Production Jobs &amp; Race-Line</h1>
          <p class="page-desc">Each Job owns generated G-code packages &amp; 1 or more A4 Copper Sheets. Finished jobs advance to Shipment Stage Jobs and Completed Jobs below, updating all orders and boards together.</p>
        </div>

        ${jobs.length === 0 ? `
          <div class="card" style="text-align:center; padding:42px;">
            <p class="field-hint mb-4">No manufacturing jobs generated yet.</p>
            <button type="button" class="btn btn-primary" onclick="App.switchView('orders/create-job')">Create Job from Verified Orders</button>
          </div>
        ` : `
          <div class="mb-6">
            ${activeJobs.length === 0 ? `
              <div class="card" style="padding:20px; text-align:center;">
                <p class="field-hint" style="margin:0;">All jobs have moved into <strong>Shipment Stage Jobs</strong> or <strong>Completed Jobs</strong> below.</p>
              </div>
            ` : (App.state.jobsCompact ? this.renderCompact(activeJobs) : this.renderRaceLine(activeJobs))}
          </div>

          ${this._renderStageJobsTable({
            id: 'shipment-stage-jobs',
            title: 'Shipment Stage Jobs',
            pillClass: 'pill-shipping',
            subtitle: 'Completed CNC jobs awaiting final customer delivery. Orders and boards in these jobs are set to Shipping until marked completed together.',
            jobs: shipmentJobs,
            stageKind: 'shipping',
            emptyText: 'No jobs in shipment stage yet.',
          })}

          ${this._renderStageJobsTable({
            id: 'completed-jobs',
            title: 'Completed Jobs',
            pillClass: 'pill-done',
            subtitle: 'Finished production jobs with all linked orders and boards marked Completed.',
            jobs: completedJobs,
            stageKind: 'done',
            emptyText: 'No completed jobs yet.',
          })}
        `}
      </div>
    `;
    App.hydrateIcons(vp);
    App.hydrateIcons(bar);
  },

  setCompact(compact) {
    App.state.jobsCompact = compact;
    this.render(document.getElementById('app-viewport'));
  },

  _renderJobOrdersBadges(job, fallbackStatus) {
    const orderIds = job.order_ids || [];
    if (orderIds.length === 0) return '<span class="field-hint">No linked orders</span>';
    return `<div style="display:flex; flex-direction:column; gap:4px;">${orderIds.map(oid => {
      const ord = (App.state.orders || []).find(o => o._id === oid);
      const st = ord?.status || fallbackStatus;
      const lbl = ord?.project_name ? `${oid} · ${ord.project_name}` : oid;
      return `
        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
          <button type="button" class="btn btn-ghost btn-sm mono" style="padding:1px 6px; font-size:11.5px; height:auto;" onclick="event.stopPropagation(); OrdersView.openDetail('${App.esc(oid)}')">${App.esc(lbl)}</button>
          <span class="pill pill-${App.esc(st)}" style="font-size:10.5px;">${App.esc(this.stageLabel(st))}</span>
        </div>
      `;
    }).join('')}</div>`;
  },

  _renderJobBoardsBadges(job, fallbackStatus) {
    const boards = [];
    for (const sh of (job.sheets || [])) {
      for (const u of (sh.packed_units || [])) {
        boards.push({
          unit_id: u.unit_id,
          status: u.unit_status || fallbackStatus,
          sheet_id: sh.sheet_id,
        });
      }
    }
    if (boards.length === 0) {
      return `<span class="mono field-hint">${job.total_units || 0} pcs</span>`;
    }
    const maxVisible = 8;
    const shown = boards.slice(0, maxVisible);
    const hiddenCount = boards.length - shown.length;
    return `
      <div style="display:flex; flex-direction:column; gap:4px;">
        <span class="field-hint mono" style="font-size:11px;">${boards.length} board(s) &middot; ${App.esc(this.stageLabel(fallbackStatus))}</span>
        <div style="display:flex; flex-wrap:wrap; gap:4px;">
          ${shown.map(b => `<span class="pill pill-${App.esc(b.status)} mono" style="font-size:10.5px;" title="${App.esc(b.sheet_id)}: ${App.esc(b.unit_id)} (${App.esc(this.stageLabel(b.status))})">${App.esc(b.unit_id)}</span>`).join('')}
          ${hiddenCount > 0 ? `<span class="pill pill-${App.esc(fallbackStatus)} mono" style="font-size:10.5px;">+${hiddenCount} more</span>` : ''}
        </div>
      </div>
    `;
  },

  _renderStageJobsTable({ id, title, pillClass, subtitle, jobs, stageKind, emptyText }) {
    const fallbackStatus = stageKind === 'done' ? 'completed' : 'shipping';
    return `
      <section id="${App.esc(id)}" style="margin-top:26px;">
        <div style="display:flex; justify-content:space-between; align-items:flex-end; gap:12px; flex-wrap:wrap; margin-bottom:10px;">
          <div>
            <div style="display:flex; align-items:center; gap:8px;">
              <h2 style="margin:0; font-size:17px; font-weight:700;">${App.esc(title)}</h2>
              <span class="pill ${App.esc(pillClass)} mono">${jobs.length}</span>
            </div>
            <p class="field-hint" style="margin:3px 0 0 0;">${App.esc(subtitle)}</p>
          </div>
        </div>
        <div class="table-wrap">
          <table class="notion-table">
            <thead>
              <tr>
                <th>Job ID</th>
                <th>Title</th>
                <th>Orders</th>
                <th>Boards</th>
                <th>Final Cost</th>
                <th>Stage</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${jobs.length === 0 ? `
                <tr><td colspan="7" class="field-hint" style="text-align:center; padding:20px;">${App.esc(emptyText)}</td></tr>
              ` : jobs.map(j => {
                const fc = j.final_costing || {};
                return `
                  <tr style="cursor:pointer;" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">
                    <td class="mono"><strong>${App.esc(j.job_id)}</strong></td>
                    <td>${App.esc(j.title || j.job_id)}</td>
                    <td onclick="event.stopPropagation();">${this._renderJobOrdersBadges(j, fallbackStatus)}</td>
                    <td>${this._renderJobBoardsBadges(j, fallbackStatus)}</td>
                    <td class="mono">
                      <strong>${App.esc(fc.symbol || '')}${fc.final_cost ?? 0}</strong>
                      <div class="field-hint">${fc.total_time_minutes || 0} min CNC</div>
                    </td>
                    <td><span class="pill pill-${App.esc(j.status)}">${App.esc(this.stageLabel(j.status))}</span></td>
                    <td onclick="event.stopPropagation();">
                      <div style="display:flex; gap:6px; flex-wrap:wrap;">
                        ${stageKind === 'shipping' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(j.job_id)}', 'done')">Mark Completed</button>` : ''}
                        <button type="button" class="btn btn-secondary btn-sm" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">Open Studio</button>
                        <a href="/bucket/download/gcode/${encodeURIComponent(j.job_id)}" class="btn btn-secondary btn-sm">G-Code ZIP</a>
                        ${stageKind === 'done' ? `<button type="button" class="btn btn-danger btn-sm" onclick="JobsRaceLine.deleteJob('${App.esc(j.job_id)}')">Delete</button>` : ''}
                      </div>
                    </td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      </section>
    `;
  },

  renderCompact(jobs) {
    return `
      <div class="table-wrap">
        <table class="notion-table">
          <thead>
            <tr>
              <th>Job ID</th>
              <th>Title</th>
              <th>Sheets</th>
              <th>Units</th>
              <th>Completion</th>
              <th>Stage</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${jobs.map(j => {
              const pct = j.progress_percent || 0;
              const sheets = j.sheets || [];
              return `
                <tr style="cursor:pointer;" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">
                  <td class="mono"><strong>${App.esc(j.job_id)}</strong></td>
                  <td>${App.esc(j.title || j.job_id)}</td>
                  <td class="mono">${sheets.map(s => `${App.esc(s.sheet_id)} (${s.progress_percent || 0}%)`).join(' &middot; ')}</td>
                  <td class="mono">${j.total_units || 0} pcs</td>
                  <td class="mono">${pct}%</td>
                  <td><span class="pill pill-${j.status}">${this.stageLabel(j.status)}</span></td>
                  <td onclick="event.stopPropagation();">
                    <div style="display:flex; gap:6px; flex-wrap:wrap;">
                      ${j.status === 'testing_inspection' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(j.job_id)}', 'shipping')">Move to Shipping</button>` : ''}
                      <button type="button" class="btn btn-primary btn-sm" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">Open Studio</button>
                      <a href="/bucket/download/gcode/${encodeURIComponent(j.job_id)}" class="btn btn-secondary btn-sm">G-Code ZIP</a>
                      <button type="button" class="btn btn-danger btn-sm" onclick="JobsRaceLine.deleteJob('${App.esc(j.job_id)}')">Delete</button>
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

  renderRaceLine(jobs) {
    return `
      <div class="raceline-shell">
        <div class="raceline-header-bar">
          <div>Waiting List / Job</div>
          <div>Manufacturing Track (0% &rarr; 100%)</div>
          <div>Stage</div>
          <div>Final Cost</div>
          <div>Actions</div>
        </div>

        ${jobs.map(j => {
          const pct = j.progress_percent || 0;
          const sheets = j.sheets || [];
          const fc = j.final_costing || {};
          return `
            <div class="raceline-row" style="cursor:pointer;" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">
              <div class="raceline-track-grid">
                <div>
                  <div style="display:flex; align-items:center; gap:8px;">
                    <span class="mono" style="font-weight:700; font-size:14px;">${App.esc(j.job_id)}</span>
                    <span class="field-hint mono">${sheets.length} sheet(s) &middot; ${j.total_units || 0} pcs</span>
                  </div>
                  <div style="font-size:12.5px; color:var(--text-secondary); margin-top:2px;">${App.esc(j.title || '')}</div>
                </div>

                <div class="race-lane">
                  <div class="race-track-bar">
                    <div class="race-track-fill" style="width:${pct}%;"></div>
                    <div class="race-marker" style="left:${Math.max(5, Math.min(95, pct))}%;">${pct}%</div>
                  </div>
                </div>

                <div><span class="pill pill-${j.status}">${this.stageLabel(j.status)}</span></div>

                <div class="mono" style="font-size:12.5px;">
                  <strong>${App.esc(fc.symbol || '')}${fc.final_cost ?? 0}</strong>
                  <div class="field-hint">${fc.total_time_minutes || 0} min CNC</div>
                </div>

                <div style="display:flex; gap:6px; justify-content:flex-end; flex-wrap:wrap;" onclick="event.stopPropagation();">
                  ${j.status === 'testing_inspection' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(j.job_id)}', 'shipping')">Move to Shipping</button>` : ''}
                  <button type="button" class="btn btn-primary btn-sm" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">Open</button>
                  <button type="button" class="btn btn-danger btn-sm" onclick="JobsRaceLine.deleteJob('${App.esc(j.job_id)}')" title="Delete Job">
                    <span data-icon="trash"></span>
                  </button>
                </div>
              </div>

              <!-- Per-Sheet Sub-Progress inside this Job -->
              <div style="display:flex; flex-wrap:wrap; gap:8px; padding-top:6px; border-top:1px dashed var(--border-hairline);">
                ${sheets.map(s => `
                  <span class="pill pill-${s.status} mono" style="font-size:11.5px;">
                    ${App.esc(s.sheet_id)}: ${s.progress_percent || 0}% (${s.total_units || 0} pcs)
                  </span>
                `).join('')}
              </div>
            </div>
          `;
        }).join('')}
      </div>
    `;
  },

  _renderTopDetailActions(job) {
    return `
      <button type="button" class="btn btn-secondary btn-sm" onclick="App.switchView('jobs')">
        <span data-icon="arrowLeft"></span><span>All Jobs</span>
      </button>
      <a href="/bucket/download/gcode/${encodeURIComponent(job.job_id)}" class="btn btn-secondary btn-sm">
        <span data-icon="download"></span><span>Download G-Code (.zip)</span>
      </a>
      ${job.status === 'testing_inspection' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(job.job_id)}', 'shipping')">Move to Shipping</button>` : ''}
      ${job.status === 'shipping' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(job.job_id)}', 'done')">Mark Completed</button>` : ''}
      ${job.status === 'done' ? `<button type="button" class="btn btn-danger btn-sm" onclick="JobsRaceLine.deleteJob('${App.esc(job.job_id)}')">Delete Completed Job</button>` : ''}
    `;
  },

  renderJobDetail(vp, jobId) {
    this._ensureIframeSyncListener();
    const job = App.state.jobs.find(j => j.job_id === jobId || j._id === jobId);
    if (!job) {
      vp.innerHTML = `<div class="page-container"><div class="card">Job not found. <button class="btn btn-secondary btn-sm" onclick="App.switchView('jobs')">Back to Jobs</button></div></div>`;
      return;
    }

    const bar = document.getElementById('top-action-bar');
    bar.innerHTML = this._renderTopDetailActions(job);

    const dashUrl = job.dashboard_url || `/bucket/job/${encodeURIComponent(job.job_id)}/guides/index.html`;

    vp.innerHTML = `
      <div class="page-container" style="max-width:1440px;">
        <!-- Live Sheet Progress Strip (updates in real time as Dispatch G-code boxes are checked) -->
        <div id="job-detail-strip" class="mb-3">
          ${this._renderJobStripHtml(job)}
        </div>

        <!-- Embedded gcode_paralel_manufacture.py CAM Studio (Gerber Inspection, Units, Sheets, Dispatch, CNC Bed, Macros; Checklist removed) -->
        <div class="cam-iframe-wrap">
          <iframe id="job-cam-iframe" src="${App.esc(dashUrl)}" title="gcode_paralel_manufacture CAM Studio"></iframe>
        </div>
      </div>
    `;
    App.hydrateIcons(vp);
    App.hydrateIcons(bar);
  },

  _renderJobStripHtml(job) {
    const fc = job.final_costing || {};
    return `
      <div class="card" style="padding:12px 16px;">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:10px;">
          <div style="display:flex; align-items:center; gap:10px;">
            <strong class="mono" style="font-size:15px;">${App.esc(job.job_id)}</strong>
            <span style="font-weight:600;">${App.esc(job.title || '')}</span>
            <span class="pill pill-${job.status}">${this.stageLabel(job.status)}</span>
          </div>
          <div class="mono field-hint" style="display:flex; gap:14px;">
            <span>Progress: <strong>${job.progress_percent || 0}%</strong></span>
            <span>Units: <strong>${job.total_units || 0} pcs</strong></span>
            <span>Final CNC Cost: <strong>${App.esc(fc.symbol || '')}${fc.final_cost ?? 0}</strong> (${fc.total_time_minutes || 0} min)</span>
          </div>
        </div>

        <div class="sheet-strip-grid">
          ${(job.sheets || []).map(sh => `
            <div class="card-subtle" style="padding:8px 12px;">
              <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:5px;">
                <strong class="mono" style="font-size:12.5px;">${App.esc(sh.title || sh.sheet_id)}</strong>
                <span class="pill pill-${sh.status}" style="font-size:10.5px;">${sh.progress_percent || 0}% &middot; ${this.stageLabel(sh.status)}</span>
              </div>
              <div class="race-track-bar" style="height:6px; margin-bottom:6px;">
                <div class="race-track-fill" style="width:${sh.progress_percent || 0}%;"></div>
              </div>
              <div class="field-hint mono" style="font-size:11px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;" title="${App.esc((sh.packed_units || []).map(u => u.unit_id).join(', '))}">
                Units: ${(sh.packed_units || []).map(u => u.unit_id).join(', ') || 'None'}
              </div>
            </div>
          `).join('')}
        </div>
      </div>
    `;
  },

  refreshJobStripOnly(jobId) {
    const job = App.state.jobs.find(j => j.job_id === jobId || j._id === jobId);
    const el = document.getElementById('job-detail-strip');
    if (job && el) el.innerHTML = this._renderJobStripHtml(job);
    if (job) {
      const bar = document.getElementById('top-action-bar');
      if (bar) {
        bar.innerHTML = this._renderTopDetailActions(job);
        App.hydrateIcons(bar);
      }
    }
  },

  async advanceStatus(jobId, status) {
    await fetch('/api/jobs/update_status', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId, status }),
    });
    await App.refreshData();
    if (App.state.activeView === 'jobs/detail') {
      this.renderJobDetail(document.getElementById('app-viewport'), jobId);
    } else {
      this.render(document.getElementById('app-viewport'));
    }
  },

  async deleteJob(jobId) {
    if (!confirm(`Delete Job ${jobId} and its G-code/SVG bucket files permanently?`)) return;
    await fetch('/api/jobs/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    });
    await App.refreshData();
    App.switchView('jobs');
  },
};
