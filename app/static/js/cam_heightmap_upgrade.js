/**
 * Legacy Job Dashboard Upgrader for Height-Map Dispatch, Bucket Storage & Pre-Send Preview.
 * Safely activates ONLY when an older cached job HTML lacks #dispatch-heightmap-modal.
 */
(function () {
  if (document.getElementById('dispatch-heightmap-modal')) return;

  function jobId() {
    if (window.CAM_JOB_ID) return window.CAM_JOB_ID;
    const m = window.location.pathname.match(/\/bucket\/job\/([^/]+)\//);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function apiBase() {
    return typeof window.getApiBase === 'function' ? window.getApiBase() : '';
  }

  function machinePayload(extra) {
    if (typeof window.getSelectedMachinePayload === 'function') {
      return window.getSelectedMachinePayload(extra || {});
    }
    return Object.assign({ job_id: jobId() }, extra || {});
  }

  let savedHms = [];
  let leveledMap = {};
  let pendingReq = null;
  let viewerCtx = { filename: '', mode: 'flat', gcode: '', bucketUrl: '', stats: null, intent: null };

  const origStream = window.streamGCodeToFluidNC;
  const origSend = window.sendGCodeToFluidNC;
  const origSendExisting = window.sendExistingGCode;

  function ensureDom() {
    if (!document.getElementById('dispatch-heightmap-modal')) {
      const wrap = document.createElement('div');
      wrap.innerHTML = `
        <div id="dispatch-heightmap-modal" class="hidden fixed inset-0 z-[76] bg-black/80 backdrop-blur-sm flex items-center justify-center p-2 sm:p-4">
          <div class="bg-[#0d111a] border border-cyan-500/50 rounded-2xl shadow-2xl w-full max-w-lg max-h-[94dvh] overflow-y-auto p-3.5 sm:p-5 space-y-4 text-slate-100">
            <div class="flex items-start justify-between gap-3 border-b border-slate-800 pb-3">
              <div class="min-w-0">
                <div class="flex items-center gap-2 flex-wrap">
                  <span id="dhm-action-pill" class="px-2 py-0.5 rounded-md bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 font-mono text-[11px] font-bold">Stream Live</span>
                  <h3 class="text-sm font-bold">Choose G-Code Leveling Mode</h3>
                </div>
                <div id="dhm-filename" class="text-xs font-mono text-amber-300 mt-1 truncate"></div>
              </div>
              <button type="button" id="dhm-close-btn" class="text-slate-400 hover:text-white text-xs cursor-pointer">Close</button>
            </div>
            <div class="bg-slate-900/90 border border-slate-800 rounded-xl p-3 space-y-2 text-xs">
              <div class="flex items-center justify-between gap-2">
                <label class="text-[11px] font-semibold text-slate-300 uppercase">Saved Bed Height-Map Mesh (Bucket)</label>
                <button type="button" id="dhm-scan-jump" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-cyan-300 border border-slate-700 text-[11px] cursor-pointer">Scan Bed (WebSocket)</button>
              </div>
              <select id="dhm-hm-select" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 font-mono text-xs text-slate-100"></select>
              <div id="dhm-bucket-status" class="text-[11px] text-slate-300"></div>
            </div>
            <div class="space-y-2.5 text-xs">
              <div class="p-3 rounded-xl border border-emerald-500/45 bg-emerald-950/20 space-y-2">
                <div class="font-bold text-emerald-300">Option 1: Generate G-Code According to Height Map</div>
                <p class="text-[11px] text-slate-300">Generates 2.0mm segmented bilinear Z-compensated G-code, saves it to the job bucket for later use, and opens the Preview before sending.</p>
                <div class="flex flex-wrap gap-2">
                  <button type="button" id="dhm-btn-gen-preview" class="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer">Generate Height-Map G-Code &amp; Preview</button>
                  <button type="button" id="dhm-btn-use-saved" class="hidden px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white font-semibold cursor-pointer">Preview Saved Bucket Copy</button>
                </div>
              </div>
              <div class="p-3 rounded-xl border border-slate-700/80 bg-slate-900/70 space-y-2">
                <div class="font-bold text-slate-200">Option 2: Use Flat Bed G-Code (Unmodified Z)</div>
                <div class="flex flex-wrap gap-2">
                  <button type="button" id="dhm-btn-preview-flat" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 font-semibold cursor-pointer">Preview Flat G-Code</button>
                  <button type="button" id="dhm-btn-send-flat" class="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-semibold cursor-pointer">Send Flat G-Code</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      `;
      document.body.appendChild(wrap.firstElementChild);
      document.getElementById('dhm-close-btn').onclick = closeModal;
      document.getElementById('dhm-scan-jump').onclick = function () {
        closeModal();
        if (typeof window.switchDashboardTab === 'function') window.switchDashboardTab('section-macros');
      };
      document.getElementById('dhm-btn-gen-preview').onclick = () => generateAndPreview(true);
      document.getElementById('dhm-btn-use-saved').onclick = () => previewSavedBucket();
      document.getElementById('dhm-btn-preview-flat').onclick = () => previewFlat();
      document.getElementById('dhm-btn-send-flat').onclick = () => executeFlat();
    }

    const gvModal = document.getElementById('gcode-viewer-modal');
    if (gvModal && !document.getElementById('gv-dispatch-footer')) {
      const card = gvModal.firstElementChild;
      if (card) {
        const banner = document.createElement('div');
        banner.id = 'gv-hm-banner';
        banner.className = 'hidden px-4 py-1.5 bg-slate-950/90 border-b border-slate-800 text-[11px] text-slate-300';
        card.insertBefore(banner, card.children[1] || null);

        const footer = document.createElement('div');
        footer.id = 'gv-dispatch-footer';
        footer.className = 'px-4 py-2.5 bg-slate-900/95 border-t border-slate-800 flex flex-wrap items-center justify-between gap-2';
        footer.innerHTML = `
          <div class="text-[11px] text-slate-400 font-mono">Preview toolpath before sending to machine (saved in bucket).</div>
          <div class="flex flex-wrap items-center gap-2">
            <button type="button" id="gv-act-stream" class="px-2.5 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-white text-xs font-semibold cursor-pointer">Stream</button>
            <button type="button" id="gv-act-upload" class="px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold cursor-pointer">Send to SD</button>
            <button type="button" id="gv-act-cut" class="px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold cursor-pointer">Upload &amp; Cut</button>
          </div>
        `;
        card.appendChild(footer);
        document.getElementById('gv-act-stream').onclick = () => confirmViewerSend('stream');
        document.getElementById('gv-act-upload').onclick = () => confirmViewerSend('upload');
        document.getElementById('gv-act-cut').onclick = () => confirmViewerSend('cut');
      }
    }
  }

  function closeModal() {
    pendingReq = null;
    document.getElementById('dispatch-heightmap-modal')?.classList.add('hidden');
  }

  let activeHmId = '';

  async function refreshBucketInfo(filename) {
    try {
      const mInfo = machinePayload({});
      const qs = new URLSearchParams({ filename: filename || '', job_id: jobId() });
      if (mInfo.machine_id) qs.set('machine_id', mInfo.machine_id);
      const res = await fetch(`${apiBase()}/api/gcode/bucket_status?${qs}`, { cache: 'no-store' });
      if (!res.ok) return;
      const d = await res.json();
      if (Array.isArray(d.saved_heightmaps)) savedHms = d.saved_heightmaps;
      activeHmId = d.active_heightmap_id || (savedHms[0]?.heightmap_id || '');
      if (filename) {
        if (d.has_leveled_in_bucket && d.leveled_meta) leveledMap[filename] = d.leveled_meta;
        else delete leveledMap[filename];
      }
    } catch (e) {}
  }

  async function openChoiceModal(actionType, filename, buttonEl) {
    ensureDom();
    pendingReq = { actionType, filename, buttonEl };
    await refreshBucketInfo(filename);

    const pills = { stream: 'Stream Live', upload: 'Send to SD Card', cut: 'Upload & Cut ($SD/Run)' };
    document.getElementById('dhm-action-pill').innerText = pills[actionType] || actionType;
    document.getElementById('dhm-filename').innerText = filename;

    const sel = document.getElementById('dhm-hm-select');
    sel.innerHTML = savedHms.length
      ? savedHms.map(h => {
        const mTag = h.probe_method === 'conductive' ? ' · Cond' : (h.probe_method === 'switch' ? ' · Sw' : '');
        return `<option value="${h.heightmap_id}">${h.heightmap_id}${mTag} · ${h.nx}x${h.ny} · ΔZ ${Number(h.range_mm || 0).toFixed(3)}mm</option>`;
      }).join('')
      : '<option value="">No scanned bed height-map in bucket yet</option>';
    const preferredHm = activeHmId || (savedHms[0]?.heightmap_id || '');
    if (preferredHm && Array.from(sel.options).some(o => o.value === preferredHm)) {
      sel.value = preferredHm;
    }

    const meta = leveledMap[filename];
    const selectedHmId = sel.value || preferredHm || '';
    const isFresh = Boolean(meta && !meta.is_stale && (!selectedHmId || meta.heightmap_id === selectedHmId));
    const st = document.getElementById('dhm-bucket-status');
    if (meta && isFresh) {
      st.innerHTML = `<span class="text-emerald-300 font-semibold">&#10003; Bucket Copy Ready:</span> ${meta.heightmap_id || 'HM'} (${Number(meta.z_offset_min_mm || 0).toFixed(3)}..${Number(meta.z_offset_max_mm || 0).toFixed(3)}mm)`;
    } else if (meta && !isFresh) {
      const reason = meta.stale_reason || (meta.heightmap_id !== selectedHmId ? `old HM ${meta.heightmap_id || '?'} != ${selectedHmId}` : 'source updated');
      st.innerHTML = `<span class="text-amber-300 font-semibold">&#9888; Cached Bucket Copy Stale:</span> ${reason}. Click Generate &amp; Preview to rebuild fresh.`;
    } else {
      st.innerHTML = 'No saved height-map leveled G-code in bucket yet. Generating will save it automatically.';
    }
    document.getElementById('dhm-btn-use-saved').classList.toggle('hidden', !isFresh);
    document.getElementById('dispatch-heightmap-modal').classList.remove('hidden');
  }

  function showPreview(gcodeText, filename, mode, bucketUrl, stats, intent) {
    ensureDom();
    viewerCtx = { filename, mode, gcode: gcodeText, bucketUrl, stats, intent };
    const modal = document.getElementById('gcode-viewer-modal');
    if (modal) {
      modal.classList.remove('hidden');
      document.getElementById('gv-filename').innerText = filename;
      document.getElementById('gv-filepath').innerText = bucketUrl || filename;
      if (typeof window.loadGCodeIntoViewer === 'function') window.loadGCodeIntoViewer(gcodeText, filename);
      if (mode === 'leveled' && typeof window.setGCodeViewMode === 'function') window.setGCodeViewMode('3d');
      const b = document.getElementById('gv-hm-banner');
      if (b) {
        b.innerHTML = mode === 'leveled'
          ? `<span class="text-emerald-300 font-bold">HEIGHT-MAP LEVELED</span> &bull; Saved in Bucket: <a href="${bucketUrl}" target="_blank" class="underline text-cyan-300">${bucketUrl}</a>`
          : '<span class="text-blue-300 font-semibold">FLAT BED G-CODE</span>';
        b.classList.remove('hidden');
      }
    }
  }

  async function generateAndPreview() {
    if (!pendingReq) return;
    const req = pendingReq;
    const hmId = document.getElementById('dhm-hm-select')?.value || '';
    const res = await fetch(`${apiBase()}/api/gcode/apply_heightmap`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(machinePayload({ filename: req.filename, heightmap_id: hmId, save_to_bucket: true })),
    });
    const d = await res.json();
    if (!d.success) { alert(d.error || 'No scanned height-map found yet.'); return; }
    if (d.leveled_meta) leveledMap[req.filename] = d.leveled_meta;
    closeModal();
    showPreview(d.gcode, req.filename, 'leveled', d.leveled_bucket_url, d.stats, { ...req, gcodeMode: 'leveled', heightmapId: hmId });
  }

  async function previewSavedBucket() {
    if (!pendingReq) return;
    const req = pendingReq;
    const hmId = document.getElementById('dhm-hm-select')?.value || activeHmId || '';
    const res = await fetch(`${apiBase()}/api/gcode/inspect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(machinePayload({ filename: req.filename, mode: 'leveled', heightmap_id: hmId })),
    });
    const d = await res.json();
    if (!d.success) return generateAndPreview();
    if (d.leveled_meta) leveledMap[req.filename] = d.leveled_meta;
    const effHmId = (d.leveled_meta && d.leveled_meta.heightmap_id) || d.active_heightmap_id || hmId;
    closeModal();
    showPreview(d.gcode, req.filename, d.mode || 'leveled', d.leveled_meta?.bucket_url || '', d.leveled_meta, { ...req, gcodeMode: d.mode || 'leveled', heightmapId: effHmId });
  }

  async function previewFlat() {
    if (!pendingReq) return;
    const req = pendingReq;
    const res = await fetch(`${apiBase()}/api/gcode/inspect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(machinePayload({ filename: req.filename, mode: 'flat' })),
    });
    const d = await res.json();
    if (!d.success) return;
    closeModal();
    showPreview(d.gcode, req.filename, 'flat', '', null, { ...req, gcodeMode: 'flat' });
  }

  async function sendDirect(actionType, filename, buttonEl, gcodeMode, gcodeText, hmId) {
    if (actionType === 'stream') {
      const res = await fetch(`${apiBase()}/api/fluidnc_stream_start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(machinePayload({ filename, gcode: gcodeText || '', gcode_mode: gcodeMode, heightmap_id: hmId || '' })),
      });
      const d = await res.json();
      if (!d.success) alert(d.error || d.message || 'Stream failed');
      else if (typeof window.startStreamStatusPolling === 'function') window.startStreamStatusPolling(buttonEl);
      return d.success;
    }
    const target = document.getElementById('fluidnc-target-select')?.value || 'sd';
    const res = await fetch(`${apiBase()}/api/send_existing_gcode`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(machinePayload({ filename, target, run: actionType === 'cut', gcode_mode: gcodeMode, gcode: gcodeText || '', heightmap_id: hmId || '' })),
    });
    const d = await res.json();
    if (!d.success) alert(d.error || d.message || 'Upload/Cut failed');
    return d.success;
  }

  async function executeFlat() {
    if (!pendingReq) return;
    const req = pendingReq;
    closeModal();
    return sendDirect(req.actionType, req.filename, req.buttonEl, 'flat', '', '');
  }

  async function confirmViewerSend(actionType) {
    if (typeof window.closeGCodeViewer === 'function') window.closeGCodeViewer();
    const hmId = viewerCtx.intent?.heightmapId || activeHmId || '';
    // Always let the server resolve & validate freshness from disk + active heightmap for file dispatches
    return sendDirect(actionType, viewerCtx.filename, viewerCtx.intent?.buttonEl, viewerCtx.mode, '', hmId);
  }

  window.streamGCodeToFluidNC = function (filename, btn) {
    return openChoiceModal('stream', filename, btn);
  };
  window.sendGCodeToFluidNC = function (filename, btn, runAfterUpload) {
    return openChoiceModal(runAfterUpload ? 'cut' : 'upload', filename, btn);
  };
  if (typeof origSendExisting === 'function' || true) {
    window.sendExistingGCode = function (filename) {
      const c = String(filename || '').trim();
      if (c && c !== '-') return openChoiceModal('upload', c, null);
    };
  }
  void origStream;
  void origSend;
})();
