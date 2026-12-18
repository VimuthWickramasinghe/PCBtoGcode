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
      if (!ev.data) return;
      if ((ev.data.type === 'job_progress_updated' || ev.data.type === 'job_machine_changed') && ev.data.job_id) {
        await App.refreshData();
        if (App.state.activeView === 'jobs/detail' && App.state.activeJobId === ev.data.job_id) {
          this.refreshJobStripOnly(ev.data.job_id);
        } else if (App.state.activeView === 'jobs') {
          this.render(document.getElementById('app-viewport'));
        }
      }
    });
  },

  _machineEndpointLabel(m) {
    if (!m) return '';
    const fw = (m.firmware || 'fluidnc').toUpperCase();
    if ((m.transport || 'auto') === 'usb') return `${fw} · USB ${m.serial_port || 'auto'}`;
    const port = Number(m.net_port || (m.firmware === 'klipper' ? 7125 : 80));
    const hostPort = (m.firmware === 'klipper' || (port !== 80 && port > 0)) ? `${m.host}:${port}` : (m.host || '192.168.8.109');
    return `${fw} · ${hostPort}`;
  },

  _resolveJobMachine(job) {
    const machines = App.state.machines || [];
    const mid = job?.assigned_machine_id;
    return (
      (mid && machines.find(m => (m.machine_id || m._id) === mid)) ||
      job?.assigned_machine_snapshot ||
      machines.find(m => m.is_default) ||
      machines[0] ||
      null
    );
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
        <div class="job-console-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:4px;">
              <span class="mode-badge mode-badge-job">Job Processing · CNC Floor</span>
              <span class="mono" style="font-size:11px; color:#94a3b8;">${activeJobs.length} Active &middot; ${shipmentJobs.length} Shipping &middot; ${completedJobs.length} Done</span>
            </div>
            <h1 class="page-h1">Production Jobs &amp; Race-Line</h1>
            <p class="page-desc">Panelized A4 CNC milling jobs, G-code buckets &amp; sheet telemetry. Open any job tab below to run machine dispatch, bed probing, or selective area re-milling.</p>
          </div>
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span class="pill mono" style="background:rgba(16,185,129,0.16); color:#6ee7b7; border:1px solid rgba(16,185,129,0.35);">Controllers: ${App.state.machines.filter(m => m.live?.online).length}/${App.state.machines.length} Online</span>
          </div>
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
                      <div class="field-hint" title="${App.esc(fc.kinematics_summary || 'Estimated machining time')}">${App.esc(fc.formatted_time || `${fc.total_time_minutes || 0} min`)} CNC</div>
                    </td>
                    <td><span class="pill pill-${App.esc(j.status)}">${App.esc(this.stageLabel(j.status))}</span></td>
                    <td onclick="event.stopPropagation();">
                      <div style="display:flex; gap:6px; flex-wrap:wrap;">
                        ${stageKind === 'shipping' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(j.job_id)}', 'done')">Mark Completed</button>` : ''}
                        <button type="button" class="btn btn-secondary btn-sm" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">Open Tab</button>
                        <a href="${App.esc(this.jobDashboardUrl(j))}" target="_blank" rel="noopener" class="btn btn-ghost btn-sm" title="Open CAM Studio in new browser tab">
                          <span data-icon="externalLink"></span>
                        </a>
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
                      <button type="button" class="btn btn-primary btn-sm" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">Open Tab</button>
                      <a href="${App.esc(this.jobDashboardUrl(j))}" target="_blank" rel="noopener" class="btn btn-ghost btn-sm" title="Open CAM Studio in new browser tab">
                        <span data-icon="externalLink"></span>
                      </a>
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
          const jm = this._resolveJobMachine(j);
          const mTag = jm ? `${jm.name || j.assigned_machine_name || 'CNC'} (${this._machineEndpointLabel(jm)})` : (j.assigned_machine_name || '');
          return `
            <div class="raceline-row" style="cursor:pointer;" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">
              <div class="raceline-track-grid">
                <div style="min-width:0;">
                  <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; min-width:0;">
                    <span class="mono" style="font-weight:700; font-size:14px;">${App.esc(j.job_id)}</span>
                    <span class="field-hint mono">${sheets.length} sheet(s) &middot; ${j.total_units || 0} pcs</span>
                    ${mTag ? `<span class="pill pill-design_verified mono" style="font-size:10.5px; max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${App.esc(mTag)}">${App.esc(mTag)}</span>` : ''}
                  </div>
                  <div style="font-size:12.5px; color:var(--text-secondary); margin-top:2px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${App.esc(j.title || '')}</div>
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
                  <div class="field-hint" title="${App.esc(fc.kinematics_summary || 'Estimated machining time')}">${App.esc(fc.formatted_time || `${fc.total_time_minutes || 0} min`)} CNC</div>
                </div>

                <div style="display:flex; gap:6px; justify-content:flex-end; flex-wrap:wrap;" onclick="event.stopPropagation();">
                  ${j.status === 'testing_inspection' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(j.job_id)}', 'shipping')">Move to Shipping</button>` : ''}
                  <button type="button" class="btn btn-primary btn-sm" onclick="App.switchView('jobs/detail', '${App.esc(j.job_id)}')">Open Tab</button>
                  <a href="${App.esc(this.jobDashboardUrl(j))}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm" title="Open CAM Studio in new browser tab">
                    <span data-icon="externalLink"></span>
                  </a>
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

  jobDashboardUrl(job) {
    const effMachine = this._resolveJobMachine(job);
    const targetMid = job?.assigned_machine_id || effMachine?.machine_id || '';
    const dashBase = job?.dashboard_url || `/bucket/job/${encodeURIComponent(job?.job_id || '')}/guides/index.html`;
    return targetMid
      ? `${dashBase}${dashBase.includes('?') ? '&' : '?'}machine_id=${encodeURIComponent(targetMid)}`
      : dashBase;
  },

  _renderTopDetailActions(job) {
    const dashUrl = this.jobDashboardUrl(job);
    return `
      <a href="${App.esc(dashUrl)}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm" title="Pop out CAM Studio into a dedicated browser tab">
        <span data-icon="externalLink"></span><span>New Browser Tab</span>
      </a>
      <a href="/bucket/download/gcode/${encodeURIComponent(job.job_id)}" class="btn btn-secondary btn-sm">
        <span data-icon="download"></span><span>G-Code (.zip)</span>
      </a>
      ${job.status === 'testing_inspection' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(job.job_id)}', 'shipping')">Move to Shipping</button>` : ''}
      ${job.status === 'shipping' ? `<button type="button" class="btn btn-primary btn-sm" onclick="JobsRaceLine.advanceStatus('${App.esc(job.job_id)}', 'done')">Mark Completed</button>` : ''}
      ${job.status === 'done' ? `<button type="button" class="btn btn-danger btn-sm" onclick="JobsRaceLine.deleteJob('${App.esc(job.job_id)}')">Delete Completed Job</button>` : ''}
      <button type="button" class="btn btn-ghost btn-sm" onclick="App.closeJobTab('${App.esc(job.job_id)}')" title="Close ${App.esc(job.job_id)} tab">
        <span data-icon="close"></span>
      </button>
    `;
  },

  async renderJobDetail(vp, jobId) {
    this._ensureIframeSyncListener();
    if (!App.state.machines || App.state.machines.length === 0) {
      await App.loadMachines(false);
    }
    const job = App.state.jobs.find(j => j.job_id === jobId || j._id === jobId);
    if (!job) {
      vp.innerHTML = `<div class="page-container"><div class="card">Job not found. <button class="btn btn-secondary btn-sm" onclick="App.switchView('jobs')">Back to Jobs</button></div></div>`;
      return;
    }

    const bar = document.getElementById('top-action-bar');
    bar.innerHTML = this._renderTopDetailActions(job);

    const dashUrl = this.jobDashboardUrl(job);

    vp.innerHTML = `
      <div class="job-tab-shell">
        <div id="job-detail-strip" class="job-tab-subbar">
          ${this._renderJobStripHtml(job)}
        </div>
        <iframe id="job-cam-iframe" class="job-tab-frame" src="${App.esc(dashUrl)}" title="${App.esc(job.job_id)} CAM Studio"></iframe>
      </div>
    `;
    App.hydrateIcons(vp);
    App.hydrateIcons(bar);
    const activeM = this._resolveJobMachine(job);
    if (activeM) this.refreshJobTimeEstimate(job.job_id, activeM.machine_id || activeM._id || '');
  },

  async refreshJobTimeEstimate(jobId, machineId) {
    if (!jobId) return;
    try {
      const qs = new URLSearchParams({ job_id: jobId });
      if (machineId) qs.set('machine_id', machineId);
      const res = await fetch(`/api/jobs/estimate_time?${qs.toString()}`, { cache: 'no-store' });
      const out = await res.json();
      if (!out.success || !out.estimate) return;
      const el = document.getElementById('job-est-time-pill');
      if (el) {
        const est = out.estimate;
        el.textContent = `Est. ${est.formatted} (${out.final_costing?.symbol || ''}${out.final_costing?.final_cost ?? ''})`;
        el.title = `Machine: ${est.machine_name} | ${est.kinematics_summary} | Motion ${est.motion_formatted} + Setup/M0 ${est.setup_formatted}`;
      }
    } catch (_) {}
  },

  _renderJobStripHtml(job) {
    const fc = job.final_costing || {};
    const machines = App.state.machines || [];
    const activeMachine = this._resolveJobMachine(job);
    const activeMid = activeMachine?.machine_id || activeMachine?._id || job.assigned_machine_id || '';
    const wa = activeMachine?.work_area || {};
    const kin = activeMachine?.kinematics || {};
    const kinTip = kin.max_rate_x_mm_min
      ? `X/Y ${Math.round(kin.max_rate_x_mm_min)}×${Math.round(kin.max_rate_y_mm_min || kin.max_rate_x_mm_min)} Z${Math.round(kin.max_rate_z_mm_min || 600)} mm/min · Accel ${Math.round(kin.accel_x_mm_s2 || 150)} mm/s²`
      : (fc.kinematics_summary || '');
    const te = job.time_estimate || {};
    const timeLabel = te.formatted || fc.formatted_time || `${fc.total_time_minutes || 0} min`;
    const timeTitle = `Machine: ${activeMachine?.name || 'CNC'} | ${kinTip}${te.motion_formatted ? ` | Motion ${te.motion_formatted} + Setup ${te.setup_formatted}` : ''}`;
    const toolsSum = job.assigned_tools_summary || {};
    const toolEntries = Object.entries(toolsSum).map(([role, t]) => `${role}: ${t.name || t.tool_id} (${t.tool_dia_mm}mm)`).join(' | ');
    const epLbl = this._machineEndpointLabel(activeMachine);
    return `
      <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; flex:1 1 auto;">
        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
          <span class="pill pill-${job.status}">${this.stageLabel(job.status)}</span>
          ${job.assigned_plan_name ? `<span class="pill pill-in_production" title="${App.esc(toolEntries || 'Milling Plan Processor')}">${App.esc(job.assigned_plan_name)}${Object.keys(toolsSum).length ? ` &middot; ${Object.keys(toolsSum).length} Tools` : ''}</span>` : ''}
          ${(job.sheets || []).map(sh => `
            <span class="pill pill-${sh.status} mono" style="font-size:11px;" title="${App.esc((sh.packed_units || []).map(u => u.unit_id).join(', '))}">
              ${App.esc(sh.sheet_id)}: ${sh.progress_percent || 0}% (${(sh.packed_units || []).length || 0} pcs)
            </span>
          `).join('')}
        </div>
        <button type="button" id="btn-toggle-job-subbar" class="btn btn-secondary btn-sm job-subbar-toggle-btn" onclick="JobsRaceLine.toggleMobileSubbar()">
          <span data-icon="sliders"></span><span>Machine (${job.progress_percent || 0}%)</span>
        </button>
      </div>
      <div id="job-subbar-details" class="job-tab-subbar-details mobile-collapsed">
        <label for="job-detail-machine-select" class="field-hint" style="font-weight:600;">CNC:</label>
        <select id="job-detail-machine-select" class="select" style="width:auto; min-width:0; max-width:100%; flex:1 1 180px; height:28px; font-size:12px;" onchange="JobsRaceLine.onSelectJobMachine('${App.esc(job.job_id)}', this.value)">
          ${machines.length === 0
            ? `<option value="${App.esc(activeMid)}">${App.esc(job.assigned_machine_name || 'Default CNC')}</option>`
            : machines.map(m => {
                const mid = m.machine_id || m._id;
                return `<option value="${App.esc(mid)}" ${mid === activeMid ? 'selected' : ''}>${App.esc(m.name)} (${App.esc(this._machineEndpointLabel(m))})</option>`;
              }).join('')}
        </select>
        ${epLbl ? `<span class="pill pill-design_verified mono" style="font-size:11px;" title="Bed ${wa.bed_travel_x_mm || 275}x${wa.bed_travel_y_mm || 170}mm · ${App.esc(kinTip)}">${App.esc(epLbl)}</span>` : ''}
        <span id="job-est-time-pill" class="pill pill-in_production mono" style="font-size:11px;" title="${App.esc(timeTitle)}">Est. ${App.esc(timeLabel)} (${App.esc(fc.symbol || '')}${fc.final_cost ?? 0})</span>
        <button type="button" id="btn-job-reslice" class="btn btn-secondary btn-sm" onclick="JobsRaceLine.regenerateForMachine('${App.esc(job.job_id)}')" title="Re-generate G-code &amp; CAM Studio using this machine's IP, bed dimensions, Z-probe, tools &amp; plan">
          Re-Slice for Machine
        </button>
        <span class="mono field-hint" style="font-size:11.5px;">
          <strong>${job.progress_percent || 0}%</strong> &middot; ${job.total_units || 0} pcs
        </span>
      </div>
    `;
  },

  toggleMobileSubbar() {
    const det = document.getElementById('job-subbar-details');
    if (det) det.classList.toggle('mobile-collapsed');
  },

  async onSelectJobMachine(jobId, machineId) {
    if (!machineId) return;
    try {
      const res = await fetch('/api/jobs/assign_machine', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ job_id: jobId, machine_id: machineId }),
      });
      const out = await res.json();
      if (out.success && out.job) {
        const idx = (App.state.jobs || []).findIndex(j => j.job_id === jobId || j._id === jobId);
        if (idx >= 0) App.state.jobs[idx] = out.job;
        this.refreshJobStripOnly(jobId);
        const ifr = document.getElementById('job-cam-iframe');
        if (ifr && ifr.contentWindow) {
          ifr.contentWindow.postMessage({ type: 'select_machine', machine_id: machineId }, '*');
        }
      }
    } catch (e) {
      console.warn('Assign job machine failed:', e);
    }
  },

  async regenerateForMachine(jobId) {
    const sel = document.getElementById('job-detail-machine-select');
    const machineId = (sel?.value || '').trim();
    const btn = document.getElementById('btn-job-reslice');
    if (btn) { btn.disabled = true; btn.textContent = 'Re-Slicing...'; }
    try {
      const res = await fetch('/api/jobs/regenerate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ job_id: jobId, machine_id: machineId || undefined }),
      });
      const out = await res.json();
      if (!out.success) {
        alert(out.error || 'Could not re-generate job for selected machine.');
        return;
      }
      await App.refreshData();
      if (App.state.activeView === 'jobs/detail' && App.state.activeJobId === jobId) {
        this.renderJobDetail(document.getElementById('app-viewport'), jobId);
      }
    } catch (e) {
      alert('Error regenerating job: ' + e);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Re-Slice for Machine'; }
    }
  },

  refreshJobStripOnly(jobId) {
    const job = App.state.jobs.find(j => j.job_id === jobId || j._id === jobId);
    const el = document.getElementById('job-detail-strip');
    if (job && el) {
      const wasOpen = !document.getElementById('job-subbar-details')?.classList.contains('mobile-collapsed');
      el.innerHTML = this._renderJobStripHtml(job);
      if (wasOpen) document.getElementById('job-subbar-details')?.classList.remove('mobile-collapsed');
      App.hydrateIcons(el);
    }
    if (job) {
      if (App.state.activeView === 'jobs/detail' && App.state.activeJobId === jobId) {
        const bar = document.getElementById('top-action-bar');
        if (bar) {
          bar.innerHTML = this._renderTopDetailActions(job);
          App.hydrateIcons(bar);
        }
      }
      App.renderJobTabs();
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
    if (typeof App.closeJobTab === 'function') App.closeJobTab(jobId, false);
    await App.refreshData();
    App.switchView('jobs');
  },
};
