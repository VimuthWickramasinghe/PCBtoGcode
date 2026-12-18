/**
 * CNC Machines Fleet Manager View & Configuration Modal.
 * Supports multiple concurrent controller profiles across FluidNC, GRBL/grblHAL, Marlin CNC, and Klipper (Moonraker).
 */
window.MachinesView = {
  _pollTimer: null,
  _cmdReplies: {},
  _helpRegistered: false,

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

    const svgBedLimits = `
      <svg viewBox="0 0 264 132" xmlns="http://www.w3.org/2000/svg">
        <rect x="14" y="16" width="224" height="98" rx="6" fill="var(--bg-surface)" stroke="var(--accent)" stroke-width="2"/>
        <rect x="30" y="30" width="180" height="70" rx="4" fill="var(--ok-bg)" stroke="var(--ok-fg)" stroke-width="1.6" stroke-dasharray="5 3"/>
        <rect x="14" y="16" width="11" height="11" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1.2"/>
        <rect x="227" y="16" width="11" height="11" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1.2"/>
        <rect x="14" y="103" width="11" height="11" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1.2"/>
        <rect x="227" y="103" width="11" height="11" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1.2"/>
        <circle cx="14" cy="114" r="4" fill="var(--accent)"/>
        <text x="22" y="126" font-size="9" font-family="var(--font-mono)" fill="var(--text-secondary)">Origin (0,0)</text>
        <text x="120" y="61" text-anchor="middle" font-size="10.5" font-weight="700" fill="var(--ok-fg)">Safe Mill Zone (X × Y)</text>
        <text x="120" y="74" text-anchor="middle" font-size="9" fill="var(--text-secondary)">Usable PCB area inside clamps</text>
        <text x="126" y="11" text-anchor="middle" font-size="9" font-weight="600" fill="var(--accent)">Bed Travel Width (X) — full gantry reach</text>
        <text x="251" y="65" text-anchor="middle" transform="rotate(-90 251 65)" font-size="8.5" font-weight="600" fill="var(--accent)">Travel Y</text>
      </svg>`;

    const svgYSplit = `
      <svg viewBox="0 0 260 138" xmlns="http://www.w3.org/2000/svg">
        <rect x="72" y="8" width="116" height="122" rx="4" fill="var(--bg-surface)" stroke="var(--border-strong)" stroke-width="1.6"/>
        <rect x="76" y="68" width="108" height="58" rx="3" fill="var(--accent-soft)" opacity="0.85"/>
        <rect x="76" y="12" width="108" height="52" rx="3" fill="var(--ok-bg)" opacity="0.85"/>
        <line x1="56" y1="66" x2="204" y2="66" stroke="var(--warn-fg)" stroke-width="2" stroke-dasharray="5 3"/>
        <text x="130" y="37" text-anchor="middle" font-size="9.5" font-weight="700" fill="var(--ok-fg)">Part 2: Back Half</text>
        <text x="130" y="49" text-anchor="middle" font-size="8.5" fill="var(--text-secondary)">(Slide board forward to mill)</text>
        <text x="130" y="95" text-anchor="middle" font-size="9.5" font-weight="700" fill="var(--accent)">Part 1: Front Half</text>
        <text x="130" y="107" text-anchor="middle" font-size="8.5" fill="var(--text-secondary)">0 → Y-Split mm milled first</text>
        <rect x="190" y="57" width="62" height="17" rx="4" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1"/>
        <text x="221" y="68.5" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--warn-fg)">Y-Split Line</text>
        <text x="34" y="70" text-anchor="middle" font-size="8.5" fill="var(--text-muted)">A4 Sheet</text>
      </svg>`;

    const svgSafeZ = `
      <svg viewBox="0 0 260 120" xmlns="http://www.w3.org/2000/svg">
        <rect x="18" y="86" width="224" height="14" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1.2"/>
        <text x="130" y="96" text-anchor="middle" font-size="8.5" font-weight="600" fill="var(--warn-fg)">Copper PCB Surface (Z = 0 mm)</text>
        <rect x="115" y="76" width="30" height="10" rx="2" fill="var(--border-strong)"/>
        <text x="130" y="72" text-anchor="middle" font-size="8" fill="var(--text-muted)">Clamp / Trace</text>
        <line x1="22" y1="40" x2="238" y2="40" stroke="var(--ok-fg)" stroke-width="1.6" stroke-dasharray="5 3"/>
        <path d="M52 84 L52 40 L206 40 L206 84" fill="none" stroke="var(--accent)" stroke-width="2"/>
        <polygon points="150,36 158,40 150,44" fill="var(--accent)"/>
        <rect x="46" y="6" width="12" height="11" rx="1.5" fill="var(--border-strong)"/>
        <polygon points="46,17 58,17 52,37" fill="var(--text-primary)"/>
        <line x1="228" y1="40" x2="228" y2="86" stroke="var(--ok-fg)" stroke-width="1.4"/>
        <polygon points="225,46 228,40 231,46" fill="var(--ok-fg)"/>
        <polygon points="225,80 228,86 231,80" fill="var(--ok-fg)"/>
        <text x="148" y="25" text-anchor="middle" font-size="9.5" font-weight="700" fill="var(--accent)">Rapid travel moves safely at Safe Z</text>
        <text x="205" y="63" text-anchor="end" font-size="9" font-weight="700" fill="var(--ok-fg)">Safe Z</text>
      </svg>`;

    const svgZProbe = `
      <svg viewBox="0 0 264 128" xmlns="http://www.w3.org/2000/svg">
        <rect x="14" y="94" width="236" height="16" rx="2" fill="var(--bg-surface)" stroke="var(--border-strong)" stroke-width="1.5"/>
        <text x="86" y="105" text-anchor="middle" font-size="8.5" fill="var(--text-secondary)">CNC Machine Bed (Z = 0)</text>
        <rect x="166" y="64" width="44" height="30" rx="3" fill="var(--accent-soft)" stroke="var(--accent)" stroke-width="1.6"/>
        <rect x="176" y="58" width="24" height="6" rx="1.5" fill="var(--warn-fg)"/>
        <rect x="183" y="20" width="10" height="10" rx="1.5" fill="var(--border-strong)"/>
        <polygon points="183,30 193,30 188,52" fill="var(--text-primary)"/>
        <line x1="188" y1="52" x2="188" y2="58" stroke="var(--accent)" stroke-width="1.5" stroke-dasharray="2 2"/>
        <line x1="222" y1="58" x2="222" y2="94" stroke="var(--ok-fg)" stroke-width="1.5"/>
        <polygon points="219,64 222,58 225,64" fill="var(--ok-fg)"/>
        <polygon points="219,88 222,94 225,88" fill="var(--ok-fg)"/>
        <text x="150" y="12" text-anchor="middle" font-size="9" font-weight="700" fill="var(--text-primary)">Tool taps switch at (Probe X, Y)</text>
        <text x="232" y="79" font-size="8.5" font-weight="700" fill="var(--ok-fg)">Height</text>
        <text x="188" y="83" text-anchor="middle" font-size="8.5" font-weight="600" fill="var(--accent)">Switch</text>
      </svg>`;

    const svgTransports = `
      <svg viewBox="0 0 260 96" xmlns="http://www.w3.org/2000/svg">
        <rect x="10" y="10" width="114" height="34" rx="5" fill="var(--bg-surface)" stroke="var(--border-strong)" stroke-width="1.3"/>
        <text x="67" y="24" text-anchor="middle" font-size="9" font-weight="700" fill="var(--text-primary)">USB Serial</text>
        <text x="67" y="36" text-anchor="middle" font-size="8" fill="var(--text-secondary)">Direct USB cable</text>
        <rect x="136" y="10" width="114" height="34" rx="5" fill="var(--bg-surface)" stroke="var(--border-strong)" stroke-width="1.3"/>
        <text x="193" y="24" text-anchor="middle" font-size="9" font-weight="700" fill="var(--accent)">Wi-Fi WS (:80)</text>
        <text x="193" y="36" text-anchor="middle" font-size="8" fill="var(--text-secondary)">FluidNC WebSocket</text>
        <rect x="10" y="52" width="114" height="34" rx="5" fill="var(--bg-surface)" stroke="var(--border-strong)" stroke-width="1.3"/>
        <text x="67" y="66" text-anchor="middle" font-size="9" font-weight="700" fill="var(--ok-fg)">TCP Socket (:23)</text>
        <text x="67" y="78" text-anchor="middle" font-size="8" fill="var(--text-secondary)">grblHAL / Marlin bridge</text>
        <rect x="136" y="52" width="114" height="34" rx="5" fill="var(--bg-surface)" stroke="var(--border-strong)" stroke-width="1.3"/>
        <text x="193" y="66" text-anchor="middle" font-size="9" font-weight="700" fill="var(--warn-fg)">HTTP (:7125)</text>
        <text x="193" y="78" text-anchor="middle" font-size="8" fill="var(--text-secondary)">Klipper Moonraker</text>
      </svg>`;

    App.registerHelpItems({
      m_name: {
        title: 'Machine Name',
        descHtml: 'Any friendly label to recognize this CNC router across Dashboard, Create Job, and Dispatch Studio (e.g. <code>Shop 3018 GRBL</code>).',
      },
      m_firmware: {
        title: 'Controller Firmware',
        descHtml: 'The control software running inside your CNC electronics box. Selecting the right firmware lets KiBlocks automatically use compatible homing, unlock, stop, and position commands.',
        diagramSvg: svgTransports,
      },
      m_transport: {
        title: 'Connection Transport',
        descHtml: 'How KiBlocks connects to this machine. Choose <code>USB Serial</code> for a plugged-in USB cable, <code>Wi-Fi WebSocket</code> for FluidNC, <code>Raw TCP</code> for networked GRBL/Marlin, or <code>HTTP API</code> for Klipper.',
        diagramSvg: svgTransports,
      },
      m_host: {
        title: 'Network Host or IP Address',
        descHtml: 'The local Wi-Fi or LAN address of your machine (e.g. <code>192.168.8.109</code> or <code>cnc.local</code>). Only needed for Wi-Fi, TCP, or Klipper connections.',
      },
      m_net_port: {
        title: 'Network Port',
        descHtml: 'Communication port on the controller. Standard defaults are automatically filled when you pick firmware: <code>80</code> (FluidNC WebUI), <code>23</code> (TCP/Telnet), or <code>7125</code> (Moonraker).',
      },
      m_baudrate: {
        title: 'USB Serial Baudrate',
        descHtml: 'Data transfer speed over the USB cable in bits per second. Must match your controller firmware setting (typically <code>115200</code> for FluidNC/GRBL, <code>250000</code> for Marlin).',
      },
      m_serial_port: {
        title: 'USB Serial Device',
        descHtml: 'The USB port assigned by your OS when plugged in (e.g. <code>/dev/ttyUSB0</code> on Linux or <code>COM4</code> on Windows). Pick a specific port if connecting multiple USB machines at once.',
      },
      m_serial_custom: {
        title: 'Custom Serial Path',
        descHtml: 'Optional override if your USB adapter path is not shown in the dropdown (or a virtual/udev symlink like <code>/dev/cnc_mill</code>). Leave blank to use the selected dropdown device.',
      },
      m_bed_travel: {
        title: 'Bed Travel X & Y (Total Axis Limit)',
        descHtml: 'Maximum physical distance the spindle can travel from <code>(0, 0)</code> before hitting endstop limits. Used for tool-change parking and safety bounds.',
        diagramSvg: svgBedLimits,
      },
      m_safe_mill: {
        title: 'Safe Mill Area X & Y',
        descHtml: 'The inner copper-cutting area kept clear of hold-down clamps, screws, and bed corners. New jobs automatically panelize PCBs to stay inside this rectangle.',
        diagramSvg: svgBedLimits,
      },
      m_y_split: {
        title: 'Y-Split Threshold (Two-Half Flip Milling)',
        descHtml: 'When an A4 PCB sheet is deeper than your CNC bed Y axis, KiBlocks splits the job at this Y line so you cut the front half first, slide the board forward, and cut the back half.',
        diagramSvg: svgYSplit,
      },
      m_safe_z: {
        title: 'Safe Z Clearance Height',
        descHtml: 'Height (in mm above <code>Z = 0</code> copper top) the cutter lifts up to before rapid sideways travel moves, protecting traces and avoiding clamps.',
        diagramSvg: svgSafeZ,
      },
      m_spindle_rpm: {
        title: 'Max Spindle RPM',
        descHtml: 'Top speed supported by your spindle motor (e.g. <code>10000</code> RPM). KiBlocks uses this ceiling when sending <code>S...</code> speed commands.',
      },
      m_max_drill_depth: {
        title: 'Max Drill / Cutout Depth (-mm)',
        descHtml: 'Deepest negative Z plunge allowed by this machine below copper top (<code>Z = 0</code>), e.g. <code>-2.5</code> to <code>-5.0</code> mm when drilling through 1.6 mm FR-4 into a sacrificial spoilboard. Removes the old <code>-1.8</code> mm ceiling while still protecting your bed below this floor.',
      },
      m_drill_overcut: {
        title: 'Spoilboard Drill Overcut (+mm)',
        descHtml: 'Optional extra downward plunge added to every drill bit depth (from Tooling) to punch cleanly through bottom copper and into your sacrificial plywood (e.g. <code>0.0</code> uses your Tooling depths verbatim; <code>0.3</code> turns a <code>-2.0</code> mm bit into <code>-2.3</code> mm, capped at Max Drill Depth).',
      },
      m_z_probe: {
        title: 'Fixed Z-Probe / Tool Length Switch',
        descHtml: 'A stationary push-button touch switch mounted on the CNC bed corner so KiBlocks can automatically measure bit length after tool changes.',
        diagramSvg: svgZProbe,
      },
      m_probe_xy: {
        title: 'Fixed Probe X / Y Machine Position',
        descHtml: 'Exact machine coordinates (in <code>G53</code> machine space, not work zero) where the spindle centers directly over your stationary tool-length switch.',
        diagramSvg: svgZProbe,
      },
      m_switch_height: {
        title: 'Switch Height Above Bed (mm)',
        descHtml: 'Measured height from your flat CNC bed top up to the trigger point of the fixed tool-length switch. Used to calculate exact copper Z zero.',
        diagramSvg: svgZProbe,
      },
      m_default_chk: {
        title: 'Default Workshop Machine',
        descHtml: 'Automatically pre-selected when creating new manufacturing jobs or opening legacy standalone CNC endpoints.',
      },
      m_smart_tools: {
        title: 'Tick Tools Rack & Smart Selection',
        descHtml: 'Tick every physical V-bit, flat endmill, cutout corn bit, and carbide drill size mounted/available for this CNC machine. In <strong>Smart Auto</strong> mode, KiBlocks picks the optimal V-bit/endmill per PCB job and matches <strong>every hole diameter individually</strong> against your ticked drill bits.',
      },
      m_kinematics: {
        title: 'Machine Kinematics & Time Calculation',
        descHtml: 'Imported directly from your controller config (<code>axes.x/y/z</code> in FluidNC YAML, <code>$110-$122</code> in GRBL, or Klipper/Marlin). KiBlocks simulates trapezoidal acceleration/deceleration and corner junction speeds across every G-code move to estimate real machining duration per machine.',
      },
    });
  },

  async render(vp) {
    await Promise.all([
      App.loadMachines(),
      App.state.tooling?.tools?.length ? Promise.resolve() : App.loadTooling(),
    ]);
    this._renderContent(vp);
    this.startPolling();
  },

  startPolling() {
    this.stopPolling();
    this._pollTimer = setInterval(async () => {
      if (App.state.activeView !== 'machines') {
        this.stopPolling();
        return;
      }
      // Pause live auto-refresh while an input/modal inside MachinesView is actively edited
      const modalOpen = !document.getElementById('app-modal')?.classList.contains('hidden');
      const activeTag = document.activeElement?.tagName;
      if (modalOpen || activeTag === 'INPUT' || activeTag === 'SELECT' || activeTag === 'TEXTAREA') {
        return;
      }
      await App.loadMachines();
      const viewport = document.getElementById('app-viewport');
      if (viewport && App.state.activeView === 'machines') {
        this._renderContent(viewport);
      }
    }, 3500);
  },

  stopPolling() {
    if (this._pollTimer) {
      clearInterval(this._pollTimer);
      this._pollTimer = null;
    }
  },

  async refreshFleet() {
    await App.loadMachines(true);
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') {
      this._renderContent(vp);
    }
  },

  _fwCatalog() {
    return App.state.firmwares || {
      fluidnc: { id: 'fluidnc', label: 'FluidNC', transports: ['auto', 'ws', 'usb', 'tcp', 'telnet'], default_transport: 'auto', default_port: 80, default_baudrate: 115200, supports_sd_upload: true, home_cmd: '$H', unlock_cmd: '$X', stop_cmd: '\x18', description: 'ESP32 FluidNC via Wi-Fi WebSocket / HTTP / Telnet / USB Serial' },
      grbl: { id: 'grbl', label: 'GRBL 1.1 / grblHAL', transports: ['usb', 'tcp', 'auto'], default_transport: 'usb', default_port: 23, default_baudrate: 115200, supports_sd_upload: false, home_cmd: '$H', unlock_cmd: '$X', stop_cmd: '\x18', description: 'Standard GRBL / grblHAL controller over USB Serial or raw TCP socket' },
      marlin: { id: 'marlin', label: 'Marlin CNC', transports: ['usb', 'tcp', 'auto'], default_transport: 'usb', default_port: 23, default_baudrate: 250000, supports_sd_upload: false, home_cmd: 'G28', unlock_cmd: 'M999', stop_cmd: 'M112', description: 'Marlin CNC / RAMPS / SKR router over USB Serial or TCP bridge (G28, M114, M410)' },
      klipper: { id: 'klipper', label: 'Klipper (Moonraker)', transports: ['http'], default_transport: 'http', default_port: 7125, default_baudrate: 115200, supports_sd_upload: true, home_cmd: 'G28', unlock_cmd: 'FIRMWARE_RESTART', stop_cmd: 'EMERGENCY_STOP', description: 'Klipper motion host over Moonraker HTTP API (file upload & script dispatch)' },
    };
  },

  _renderContent(vp) {
    const machines = App.state.machines || [];
    const firmwares = this._fwCatalog();
    const onlineCount = machines.filter(m => m.live?.online).length;
    const streamingCount = machines.filter(m => m.live?.streaming).length;
    const defMachine = machines.find(m => m.is_default) || machines[0];
    const ports = App.state.usbPorts || [];

    vp.innerHTML = `
      <div class="page-container">
        <div class="job-console-banner">
          <div style="min-width:0; flex:1 1 280px;">
            <span class="mode-badge mode-badge-job" style="margin-bottom:4px;">Job Processing · CNC Fleet</span>
            <h1 class="page-h1">CNC Machines &amp; Controllers</h1>
            <p class="page-desc">Configure, save, and simultaneously connect multiple CNC mills across FluidNC, GRBL/grblHAL, Marlin, and Klipper.</p>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            <button type="button" class="btn btn-secondary" onclick="MachinesView.refreshFleet()">
              <span data-icon="refresh"></span><span>Scan USB &amp; Probe Fleet</span>
            </button>
            <button type="button" class="btn btn-secondary" onclick="MachinesView.openImportConfigModal()">
              <span data-icon="upload"></span><span>Import Config (.yaml / $$)</span>
            </button>
            <button type="button" class="btn btn-primary" onclick="MachinesView.openMachineModal(null, false)">
              <span data-icon="plus"></span><span>Add Machine</span>
            </button>
          </div>
        </div>

        <div class="grid-4 mb-6">
          <div class="card">
            <div class="field-label">Saved Machines</div>
            <div style="font-size:26px; font-weight:700; margin-top:4px;" class="mono">${machines.length}</div>
            <div class="field-hint mt-1">Persisted in MongoDB / JSON</div>
          </div>
          <div class="card">
            <div class="field-label">Connected Live</div>
            <div style="font-size:26px; font-weight:700; margin-top:4px; color:var(--ok-fg);" class="mono">${onlineCount}</div>
            <div class="field-hint mt-1">Simultaneous active bridges</div>
          </div>
          <div class="card">
            <div class="field-label">Active Streams</div>
            <div style="font-size:26px; font-weight:700; margin-top:4px; color:var(--accent);" class="mono">${streamingCount}</div>
            <div class="field-hint mt-1">${ports.length} USB serial port(s) detected</div>
          </div>
          <div class="card">
            <div class="field-label">Default Controller</div>
            <div style="font-size:15px; font-weight:700; margin-top:8px;">${App.esc(defMachine?.name || 'None')}</div>
            <div class="field-hint mono mt-1">${App.esc(defMachine?.machine_id || '--')} &middot; ${App.esc((defMachine?.firmware || '').toUpperCase())}</div>
          </div>
        </div>

        <div class="grid-2" style="gap:16px;">
          ${machines.map(m => this._renderMachineCard(m, firmwares, machines.length)).join('')}
        </div>
      </div>
    `;
    App.hydrateIcons(vp);
  },

  _renderMachineCard(m, firmwares, totalCount) {
    const mid = m.machine_id || m._id;
    const fwId = m.firmware || 'fluidnc';
    const fwMeta = m.firmware_info || firmwares[fwId] || { label: fwId.toUpperCase() };
    const live = m.live || {};
    const online = !!live.online;
    const mpos = Array.isArray(live.mpos) && live.mpos.length >= 3
      ? `${Number(live.mpos[0]).toFixed(3)}, ${Number(live.mpos[1]).toFixed(3)}, ${Number(live.mpos[2]).toFixed(3)}`
      : '--, --, --';
    const wa = m.work_area || {};
    const zp = m.z_probe || {};
    const kin = m.kinematics || {};
    const cfgMeta = m.config_import_meta || {};
    const kinRateLabel = `${Math.round(kin.max_rate_x_mm_min || 2000)}×${Math.round(kin.max_rate_y_mm_min || 2000)} Z${Math.round(kin.max_rate_z_mm_min || 600)} mm/min`;
    const kinAccLabel = `A ${Math.round(kin.accel_x_mm_s2 || 150)}/${Math.round(kin.accel_y_mm_s2 || 150)}/${Math.round(kin.accel_z_mm_s2 || 50)} mm/s²`;
    const backupLabel = cfgMeta.backup_count > 0
      ? `${cfgMeta.filename || 'Saved'} (${cfgMeta.backup_count} backup${cfgMeta.backup_count === 1 ? '' : 's'})`
      : 'None imported';
    const endpointLabel = m.firmware === 'klipper'
      ? `http://${m.host}:${m.net_port || 7125}`
      : (m.transport === 'usb'
        ? `USB ${m.serial_port || 'auto'} @ ${m.baudrate || 115200}`
        : (m.transport === 'tcp' || m.transport === 'telnet'
          ? `${m.transport.toUpperCase()} ${m.host}:${m.net_port || 23}`
          : `${(m.transport || 'auto').toUpperCase()} &middot; ${m.host}:${m.net_port || 80} / ${m.serial_port || 'auto'}`));
    const statusDotColor = online ? 'var(--ok-fg)' : 'var(--text-muted)';
    const statusPillClass = online ? 'pill-completed' : 'pill-draft';
    const replyState = this._cmdReplies[mid];
    const plans = App.state.tooling?.plans || [];
    const allTools = App.state.tooling?.tools || [];
    const planObj = plans.find(p => p.plan_id === m.process_plan_id);
    const eqIds = Array.isArray(m.equipped_tool_ids) ? m.equipped_tool_ids : [];
    const smartOn = m.smart_tool_select !== false;
    const pinnedCount = Object.entries(m.assigned_tools || {})
      .filter(([k, v]) => k !== 'extra_tool_ids' && v && v !== 'auto')
      .length;
    const rackLabel = allTools.length
      ? `${eqIds.length || allTools.length}/${allTools.length} bits ticked`
      : `${eqIds.length} bits ticked`;
    const modeLabel = smartOn ? (pinnedCount ? `Smart Auto + ${pinnedCount} pin` : 'Smart Auto') : 'Manual Pins';

    return `
      <div class="card" style="display:flex; flex-direction:column; gap:12px; ${m.is_default ? 'border-color: var(--accent);' : ''}">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:10px; flex-wrap:wrap;">
          <div>
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <span style="font-size:16px; font-weight:700;">${App.esc(m.name)}</span>
              ${m.is_default ? '<span class="pill pill-in_production">Default</span>' : ''}
            </div>
            <div class="field-hint mono mt-1">${App.esc(mid)} &middot; ${App.esc(fwMeta.label || fwId)} &middot; ${endpointLabel}</div>
          </div>
          <span class="pill ${statusPillClass}">
            <span style="width:7px; height:7px; border-radius:999px; background:${statusDotColor}; display:inline-block;"></span>
            <span>${App.esc(live.status || (online ? 'Online' : 'Offline'))}</span>
          </span>
        </div>

        <div class="card-subtle" style="padding:10px 12px; display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:8px; font-size:12px;">
          <div>
            <div class="field-hint">Machine Pos (XYZ mm)</div>
            <div class="mono" style="font-weight:600; margin-top:2px;">${App.esc(mpos)}</div>
          </div>
          <div>
            <div class="field-hint">Active Link</div>
            <div class="mono" style="font-weight:600; margin-top:2px;">${App.esc((live.transport_active || 'none').toUpperCase())} ${live.streaming ? '(Streaming)' : ''}</div>
          </div>
          <div>
            <div class="field-hint">Bed / Safe Mill Area</div>
            <div class="mono" style="margin-top:2px;">${wa.bed_travel_x_mm || 275}&times;${wa.bed_travel_y_mm || 170} mm (Mill ${wa.bed_milling_x_mm || 260}&times;${wa.bed_milling_y_mm || 165})</div>
          </div>
          <div>
            <div class="field-hint">Y-Split &middot; Z-Probe &middot; Drill Z Limit</div>
            <div class="mono" style="margin-top:2px;">${wa.y_split_threshold_mm || 165} mm &middot; ${zp.enabled ? `${zp.x_mm}, ${zp.y_mm} (H=${zp.switch_height_mm})` : 'Off'} &middot; Max ${wa.max_drill_depth_mm ?? -5.0}mm${Number(wa.drill_overcut_mm || 0) > 0 ? ` (+${wa.drill_overcut_mm})` : ''}</div>
          </div>
          <div>
            <div class="field-hint">Max Rate &amp; Accel (Time Est.)</div>
            <div class="mono" style="margin-top:2px;" title="Used to compute real CNC job duration">${App.esc(kinRateLabel)} &middot; ${App.esc(kinAccLabel)}</div>
          </div>
          <div>
            <div class="field-hint">Config File &amp; Backups</div>
            <div class="mono" style="margin-top:2px;">
              ${cfgMeta.latest_bucket_url
                ? `<a href="${App.esc(cfgMeta.latest_bucket_url)}?download=1" style="color:var(--accent); text-decoration:none; font-weight:600;" title="Download latest raw config backup">${App.esc(backupLabel)}</a>`
                : App.esc(backupLabel)}
            </div>
          </div>
        </div>

        ${live.last_error ? `<div class="callout callout-warning" style="padding:6px 10px; font-size:12px;"><span data-icon="alert"></span><span>${App.esc(live.last_error)}</span></div>` : ''}
        <div class="field-hint mono">Plan: <strong>${App.esc(planObj?.name || m.process_plan_id || 'PLAN-0001')}</strong> &middot; Tool Rack: <strong>${App.esc(rackLabel)}</strong> &middot; <span style="color:var(--accent); font-weight:600;">${App.esc(modeLabel)}</span></div>
        ${m.notes ? `<div class="field-hint">${App.esc(m.notes)}</div>` : ''}

        <div style="margin-top:auto; display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
          ${online ? `
            <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.toggleConnect('${App.esc(mid)}', 'disconnect')">Disconnect</button>
          ` : `
            <button type="button" class="btn btn-primary btn-sm" onclick="MachinesView.toggleConnect('${App.esc(mid)}', 'connect')">Connect</button>
          `}
          <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.sendQuickAction('${App.esc(mid)}', 'ping')">Ping</button>
          <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.sendQuickAction('${App.esc(mid)}', 'home')">Home</button>
          <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.sendQuickAction('${App.esc(mid)}', 'unlock')">Unlock</button>
          <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.sendQuickAction('${App.esc(mid)}', 'zero_xyz')">Zero XYZ</button>
          <button type="button" class="btn btn-danger btn-sm" onclick="MachinesView.sendQuickAction('${App.esc(mid)}', 'stop')">E-Stop</button>
        </div>

        <form onsubmit="event.preventDefault(); MachinesView.sendCustomMdi('${App.esc(mid)}');" style="display:flex; gap:6px; align-items:center;">
          <input id="mdi-input-${App.esc(mid)}" type="text" class="input mono" style="height:30px; font-size:12px;" placeholder="Send G-code / MDI to ${App.esc(mid)} (e.g. G0 X10 Y10 F600)">
          <button type="submit" class="btn btn-secondary btn-sm">Send</button>
        </form>
        ${replyState ? `<div class="mono field-hint" style="padding:4px 8px; border-radius:4px; background:var(--bg-sidebar); border:1px solid var(--border-hairline);">${replyState.ok ? 'OK' : 'ERR'}: ${App.esc(replyState.message)}</div>` : ''}

        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding-top:8px; border-top:1px solid var(--border-hairline); flex-wrap:wrap;">
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.openMachineModal('${App.esc(mid)}', false)">
              <span data-icon="edit"></span><span>Edit Config</span>
            </button>
            <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.openMachineModal('${App.esc(mid)}', false, 'kinematics')">
              <span data-icon="upload"></span><span>Config &amp; Backups</span>
            </button>
            <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.openToolsForMachine('${App.esc(mid)}')">
              <span data-icon="tooling"></span><span>Tick Tools &amp; Plan</span>
            </button>
            <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.openMachineModal('${App.esc(mid)}', true)">
              <span data-icon="copy"></span><span>Clone</span>
            </button>
            ${m.is_default ? '' : `<button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.setDefault('${App.esc(mid)}')">Set Default</button>`}
          </div>
          <button type="button" class="btn btn-danger btn-sm" ${totalCount <= 1 ? 'disabled title="At least one machine must remain"' : ''} onclick="MachinesView.deleteMachine('${App.esc(mid)}')">
            <span data-icon="trash"></span><span>Delete</span>
          </button>
        </div>
      </div>
    `;
  },

  async toggleConnect(machineId, action) {
    const res = await fetch('/api/machines/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: machineId, action }),
    });
    const out = await res.json();
    this._cmdReplies[machineId] = { ok: !!out.success, message: out.message || (out.success ? 'Updated' : 'Failed') };
    await App.loadMachines();
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },

  async sendQuickAction(machineId, quickAction) {
    const res = await fetch('/api/machines/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: machineId, quick_action: quickAction }),
    });
    const out = await res.json();
    this._cmdReplies[machineId] = { ok: !!out.success, message: out.message || (out.success ? 'Sent' : 'Failed') };
    await App.loadMachines();
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },

  async sendCustomMdi(machineId) {
    const inp = document.getElementById(`mdi-input-${machineId}`);
    const cmd = (inp?.value || '').trim();
    if (!cmd) return;
    const res = await fetch('/api/machines/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: machineId, cmd }),
    });
    const out = await res.json();
    this._cmdReplies[machineId] = { ok: !!out.success, message: out.message || (out.success ? 'OK' : 'Error') };
    if (out.success && inp) inp.value = '';
    await App.loadMachines();
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },

  async openToolsForMachine(machineId) {
    await this.openMachineModal(machineId, false, 'tools');
  },

  async openImportConfigModal() {
    const machines = App.state.machines || [];
    const def = machines.find(m => m.is_default) || machines[0];
    await this.openMachineModal(def ? (def.machine_id || def._id) : null, false, 'kinematics');
  },

  async setDefault(machineId) {
    const res = await fetch('/api/machines/set_default', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: machineId }),
    });
    const out = await res.json();
    if (!out.success) {
      alert(out.error || 'Could not update default machine.');
      return;
    }
    await App.loadMachines();
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },

  async deleteMachine(machineId) {
    if (!confirm(`Delete machine profile ${machineId}? Active connections for this machine will be closed.`)) return;
    const res = await fetch('/api/machines/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: machineId }),
    });
    const out = await res.json();
    if (!out.success) {
      alert(out.error || 'Delete failed.');
      return;
    }
    delete this._cmdReplies[machineId];
    await App.loadMachines();
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },

  async openMachineModal(machineId = null, isClone = false, initialTab = 'controller') {
    this._ensureHelpRegistered();
    if (!App.state.tooling?.tools?.length) {
      try { await App.loadTooling(); } catch (_) {}
    }
    const machines = App.state.machines || [];
    const firmwares = this._fwCatalog();
    const toolingData = App.state.tooling || {};
    const allTools = toolingData.tools || [];
    const allPlans = toolingData.plans || [{ plan_id: 'PLAN-0001', name: 'Standard Dual-Sided Plan' }];
    const allToolIds = allTools.map(t => t.tool_id || t._id).filter(Boolean);

    const src = machineId ? machines.find(m => (m.machine_id || m._id) === machineId) : null;
    const isEdit = !!(src && !isClone);
    const seed = src ? JSON.parse(JSON.stringify(src)) : {
      name: '',
      firmware: 'fluidnc',
      transport: 'auto',
      host: '192.168.8.110',
      net_port: 80,
      serial_port: 'auto',
      baudrate: 115200,
      work_area: {
        bed_travel_x_mm: 275,
        bed_travel_y_mm: 170,
        bed_milling_x_mm: 260,
        bed_milling_y_mm: 165,
        y_split_threshold_mm: 165,
        safe_z_mm: 5.0,
        spindle_max_rpm: 10000,
        max_drill_depth_mm: -5.0,
        drill_overcut_mm: 0.0,
      },
      z_probe: { enabled: true, x_mm: 272.001, y_mm: 135.002, switch_height_mm: 7.2 },
      kinematics: {
        max_rate_x_mm_min: 2000, max_rate_y_mm_min: 2000, max_rate_z_mm_min: 600,
        accel_x_mm_s2: 150, accel_y_mm_s2: 150, accel_z_mm_s2: 50,
        junction_deviation_mm: 0.01, arc_tolerance_mm: 0.002,
        spindle_spinup_sec: 1.5, tool_change_sec: 30, m0_confirm_sec: 15, time_calibration_factor: 1.0,
      },
      config_import_meta: { backup_count: 0 },
      equipped_tool_ids: [...allToolIds],
      smart_tool_select: true,
      assigned_tools: {
        isolation: 'auto',
        clearing: 'auto',
        drilling: 'auto',
        mask_clear: 'auto',
        slot_milling: 'auto',
        cutout: 'auto',
      },
      process_plan_id: toolingData.default_plan_id || 'PLAN-0001',
      notes: '',
      is_default: machines.length === 0,
    };
    if (isClone && src) {
      seed.name = `${src.name} (Copy)`;
      seed.is_default = false;
    }

    const tickedSet = new Set(
      Array.isArray(seed.equipped_tool_ids) && seed.equipped_tool_ids.length
        ? seed.equipped_tool_ids
        : allToolIds
    );
    const smartOn = seed.smart_tool_select !== false;
    const assigns = seed.assigned_tools || {};
    const kin = seed.kinematics || {};
    const seedPlanId = seed.process_plan_id || toolingData.default_plan_id || 'PLAN-0001';
    const activeTab = initialTab === 'tools' ? 'tools' : (initialTab === 'kinematics' ? 'kinematics' : 'controller');

    const fw = seed.firmware || 'fluidnc';
    const ports = App.state.usbPorts || [];
    const savedSerial = seed.serial_port || 'auto';
    const hasSavedPortInList = savedSerial === 'auto' || ports.some(p => p.device === savedSerial);

    const L = (id, text, key) => this._labelWithHelp(id, text, key);

    const bodyHtml = `
      <form id="machine-config-form" onsubmit="event.preventDefault(); MachinesView.saveMachineModal();" style="display:flex; flex-direction:column; gap:14px;">
        <input type="hidden" id="m-edit-id" value="${isEdit ? App.esc(src.machine_id || src._id) : ''}">

        <div style="display:flex; gap:8px; flex-wrap:wrap; padding-bottom:10px; border-bottom:1px solid var(--border-hairline);">
          <button type="button" id="m-tab-btn-controller" class="btn ${activeTab === 'controller' ? 'btn-primary' : 'btn-secondary'} btn-sm" onclick="MachinesView.switchModalTab('controller')">
            <span data-icon="cpu"></span><span>Controller, Bed &amp; Probe</span>
          </button>
          <button type="button" id="m-tab-btn-kinematics" class="btn ${activeTab === 'kinematics' ? 'btn-primary' : 'btn-secondary'} btn-sm" onclick="MachinesView.switchModalTab('kinematics')">
            <span data-icon="upload"></span><span>Config File, Kinematics &amp; Backups</span>
          </button>
          <button type="button" id="m-tab-btn-tools" class="btn ${activeTab === 'tools' ? 'btn-primary' : 'btn-secondary'} btn-sm" onclick="MachinesView.switchModalTab('tools')">
            <span data-icon="tooling"></span><span id="m-tab-tools-lbl">Tick Tools (${tickedSet.size}) &amp; Smart Plan</span>
          </button>
        </div>

        <div id="m-panel-controller" style="display:${activeTab === 'controller' ? 'flex' : 'none'}; flex-direction:column; gap:14px;">
          <div class="callout callout-info" style="padding:8px 12px; font-size:12px;">
            <span data-icon="info"></span>
            <span>Hover or click any <strong>info icon</strong> beside a field for a simple explanation and diagram.</span>
          </div>

          <div class="grid-2">
            <div class="field-group">
              ${L('m-name', 'Machine Name', 'm_name')}
              <input id="m-name" class="input" required placeholder="e.g. Lab Router #2 (GRBL)" value="${App.esc(seed.name || '')}">
            </div>
            <div class="field-group">
              ${L('m-firmware', 'Controller Firmware', 'm_firmware')}
              <select id="m-firmware" class="select" onchange="MachinesView.onModalFirmwareChange()">
                ${Object.values(firmwares).map(f => `<option value="${App.esc(f.id)}" ${f.id === fw ? 'selected' : ''}>${App.esc(f.label)}</option>`).join('')}
              </select>
            </div>
          </div>

          <div id="m-fw-desc" class="field-hint">${App.esc(firmwares[fw]?.description || '')}</div>

        <div class="grid-4">
          <div class="field-group">
            ${L('m-transport', 'Connection Mode', 'm_transport')}
            <select id="m-transport" class="select">
              ${this._transportOptionsHtml(fw, seed.transport)}
            </select>
          </div>
          <div class="field-group">
            ${L('m-host', 'Host / IP', 'm_host')}
            <input id="m-host" class="input mono" value="${App.esc(seed.host || '192.168.8.109')}" placeholder="192.168.8.109">
          </div>
          <div class="field-group">
            ${L('m-net-port', 'Network Port', 'm_net_port')}
            <input id="m-net-port" type="number" min="1" max="65535" class="input mono" value="${Number(seed.net_port || firmwares[fw]?.default_port || 80)}">
          </div>
          <div class="field-group">
            ${L('m-baud', 'Baudrate (USB)', 'm_baudrate')}
            <select id="m-baud" class="select mono">
              ${[9600, 57600, 115200, 230400, 250000].map(b => `<option value="${b}" ${Number(seed.baudrate || 115200) === b ? 'selected' : ''}>${b}</option>`).join('')}
            </select>
          </div>
        </div>

        <div class="grid-2">
          <div class="field-group">
            ${L('m-serial-port', 'USB Serial Device', 'm_serial_port')}
            <select id="m-serial-port" class="select mono">
              <option value="auto" ${savedSerial === 'auto' ? 'selected' : ''}>Auto-detect CNC USB</option>
              ${!hasSavedPortInList ? `<option value="${App.esc(savedSerial)}" selected>${App.esc(savedSerial)} (Saved)</option>` : ''}
              ${ports.map(p => `<option value="${App.esc(p.device)}" ${p.device === savedSerial ? 'selected' : ''}>${App.esc(p.device)} — ${App.esc(p.description || 'USB')}</option>`).join('')}
            </select>
          </div>
          <div class="field-group">
            ${L('m-serial-custom', 'Custom Serial Path', 'm_serial_custom')}
            <input id="m-serial-custom" class="input mono" placeholder="/dev/ttyUSB1 or COM4" value="">
          </div>
        </div>

        <div style="border-top:1px solid var(--border-hairline); padding-top:10px;">
          <div class="mb-2" style="display:flex; justify-content:space-between; align-items:baseline; gap:8px; flex-wrap:wrap;">
            <span class="field-label" style="font-weight:600; color:var(--text-primary);">Work Area &amp; Bed Limits (mm)</span>
            <span class="field-hint">Full axis travel vs. clamp-free PCB cutting region</span>
          </div>
          <div class="grid-4">
            <div class="field-group">
              ${L('m-bed-x', 'Bed Travel X', 'm_bed_travel')}
              <input id="m-bed-x" type="number" step="0.5" min="20" class="input mono" value="${seed.work_area?.bed_travel_x_mm ?? 275}">
            </div>
            <div class="field-group">
              ${L('m-bed-y', 'Bed Travel Y', 'm_bed_travel')}
              <input id="m-bed-y" type="number" step="0.5" min="20" class="input mono" value="${seed.work_area?.bed_travel_y_mm ?? 170}">
            </div>
            <div class="field-group">
              ${L('m-mill-x', 'Safe Mill X', 'm_safe_mill')}
              <input id="m-mill-x" type="number" step="0.5" min="10" class="input mono" value="${seed.work_area?.bed_milling_x_mm ?? 260}">
            </div>
            <div class="field-group">
              ${L('m-mill-y', 'Safe Mill Y', 'm_safe_mill')}
              <input id="m-mill-y" type="number" step="0.5" min="10" class="input mono" value="${seed.work_area?.bed_milling_y_mm ?? 165}">
            </div>
          </div>
          <div class="grid-3 mt-2">
            <div class="field-group">
              ${L('m-ysplit', 'Y-Split Threshold', 'm_y_split')}
              <input id="m-ysplit" type="number" step="0.5" min="10" class="input mono" value="${seed.work_area?.y_split_threshold_mm ?? 165}">
            </div>
            <div class="field-group">
              ${L('m-safez', 'Safe Z (mm)', 'm_safe_z')}
              <input id="m-safez" type="number" step="0.5" min="1" class="input mono" value="${seed.work_area?.safe_z_mm ?? 5}">
            </div>
            <div class="field-group">
              ${L('m-rpm', 'Max Spindle RPM', 'm_spindle_rpm')}
              <input id="m-rpm" type="number" step="500" min="0" class="input mono" value="${seed.work_area?.spindle_max_rpm ?? 10000}">
            </div>
          </div>
          <div class="grid-2 mt-2">
            <div class="field-group">
              ${L('m-max-drill', 'Max Drill / Cut Depth (-mm)', 'm_max_drill_depth')}
              <input id="m-max-drill" type="number" step="0.1" min="-10" max="-0.5" class="input mono" value="${seed.work_area?.max_drill_depth_mm ?? -5.0}" oninput="MachinesView.refreshModalSmartPreview()">
            </div>
            <div class="field-group">
              ${L('m-drill-extra', 'Spoilboard Drill Overcut (+mm)', 'm_drill_overcut')}
              <input id="m-drill-extra" type="number" step="0.05" min="0" max="3" class="input mono" value="${seed.work_area?.drill_overcut_mm ?? 0.0}" oninput="MachinesView.refreshModalSmartPreview()">
            </div>
          </div>
        </div>

        <div style="border-top:1px solid var(--border-hairline); padding-top:10px;">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
            <span class="field-label-row">
              <span class="field-label" style="font-weight:600; color:var(--text-primary);">Fixed Z-Probe / Tool Switch</span>
              <button type="button" class="info-tip-btn" data-help-key="m_z_probe" aria-label="Explain Fixed Z-Probe / Tool Switch">
                <span data-icon="info"></span>
              </button>
            </span>
            <label style="display:flex; align-items:center; gap:6px; font-size:12px; cursor:pointer;">
              <input type="checkbox" id="m-zp-en" ${seed.z_probe?.enabled !== false ? 'checked' : ''}>
              <span>Enabled</span>
            </label>
          </div>
          <div class="grid-3">
            <div class="field-group">
              ${L('m-zp-x', 'Probe X (mm)', 'm_probe_xy')}
              <input id="m-zp-x" type="number" step="0.001" class="input mono" value="${seed.z_probe?.x_mm ?? 272.001}">
            </div>
            <div class="field-group">
              ${L('m-zp-y', 'Probe Y (mm)', 'm_probe_xy')}
              <input id="m-zp-y" type="number" step="0.001" class="input mono" value="${seed.z_probe?.y_mm ?? 135.002}">
            </div>
            <div class="field-group">
              ${L('m-zp-h', 'Switch Height (mm)', 'm_switch_height')}
              <input id="m-zp-h" type="number" step="0.05" class="input mono" value="${seed.z_probe?.switch_height_mm ?? 7.2}">
            </div>
          </div>
        </div>

        <div class="grid-3" style="align-items:center;">
          <div class="field-group">
            <label class="field-label" for="m-plan-id">Default Plan Processor</label>
            <select id="m-plan-id" class="select" onchange="MachinesView.syncModalPlanSelect(this.value)">
              ${allPlans.map(p => `<option value="${App.esc(p.plan_id)}" ${p.plan_id === seedPlanId ? 'selected' : ''}>${App.esc(p.name)}</option>`).join('')}
            </select>
          </div>
          <div class="field-group">
            <label class="field-label" for="m-notes">Notes</label>
            <input id="m-notes" class="input" value="${App.esc(seed.notes || '')}" placeholder="e.g. Equipped with 0.1-0.2mm V-bits + full drill rack">
          </div>
          <div style="display:flex; align-items:center; gap:8px; margin-top:18px; font-size:13px;">
            <label style="display:flex; align-items:center; gap:8px; cursor:pointer;">
              <input type="checkbox" id="m-default" ${seed.is_default ? 'checked' : ''}>
              <span>Set as default workshop machine</span>
            </label>
            <button type="button" class="info-tip-btn" data-help-key="m_default_chk" aria-label="Explain Default Workshop Machine">
              <span data-icon="info"></span>
            </button>
          </div>
        </div>
        </div>

        <div id="m-panel-tools" style="display:${activeTab === 'tools' ? 'flex' : 'none'}; flex-direction:column; gap:12px;">
          <div class="card-subtle" style="padding:10px 12px; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;">
            <div style="display:flex; flex-direction:column; gap:4px; min-width:0; flex:1 1 220px;">
              <div style="display:flex; align-items:center; gap:8px;">
                <label style="display:flex; align-items:center; gap:8px; font-size:13px; font-weight:700; cursor:pointer;">
                  <input type="checkbox" id="m-smart-select" ${smartOn ? 'checked' : ''} onchange="MachinesView.onToolCheckboxChange()">
                  <span>Smart Auto-Select Tools per PCB &amp; Hole Size</span>
                </label>
                <button type="button" class="info-tip-btn" data-help-key="m_smart_tools" aria-label="Explain Smart Tool Selection"><span data-icon="info"></span></button>
              </div>
              <div class="field-hint">Tick all bits available for this machine below. Drill diameters match automatically per Gerber hole size.</div>
            </div>
            <div class="field-group" style="min-width:0; flex:1 1 190px;">
              <label class="field-label" for="m-tools-plan-id">Default Milling Plan Order</label>
              <select id="m-tools-plan-id" class="select" onchange="MachinesView.syncModalPlanSelect(this.value)">
                ${allPlans.map(p => `<option value="${App.esc(p.plan_id)}" ${p.plan_id === seedPlanId ? 'selected' : ''}>${App.esc(p.name)}</option>`).join('')}
              </select>
            </div>
          </div>

          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.applyToolKit('all')">Tick All (${allTools.length})</button>
              <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.applyToolKit('standard')">Standard Kit</button>
              <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.applyToolKit('fine_smd')">Fine SMD Kit</button>
              <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.applyToolKit('none')">Clear All</button>
            </div>
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
              <input id="m-tool-filter" type="text" class="input" style="flex:1 1 160px; max-width:220px; height:30px; font-size:12px;" placeholder="Filter tools or size..." oninput="MachinesView.filterModalTools(this.value)">
              <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.openGlobalToolLibrary()" title="Add or edit physical tool definitions">Tool Library &rarr;</button>
            </div>
          </div>

          <div id="m-tool-rack-groups" style="display:flex; flex-direction:column; gap:10px; max-height:310px; overflow-y:auto; padding-right:4px;">
            ${this._renderModalToolGroupsHtml(allTools, toolingData.categories || {}, tickedSet)}
          </div>

          <details class="card-subtle" style="padding:10px 12px;">
            <summary style="cursor:pointer; font-weight:700; font-size:12.5px; user-select:none;">Optional Per-Role Overrides (leave on Smart Auto unless pinning one fixed bit)</summary>
            <div class="grid-3" style="gap:10px; margin-top:10px;">
              ${(toolingData.roles || []).map(r => `
                <div class="field-group">
                  <label class="field-label" for="m-role-${App.esc(r.role)}" style="font-size:11.5px;">${App.esc(r.label)}</label>
                  <select id="m-role-${App.esc(r.role)}" class="select" data-initial-pin="${App.esc(assigns[r.role] || 'auto')}" onchange="MachinesView.refreshModalSmartPreview()"></select>
                </div>
              `).join('')}
            </div>
          </details>

          <div id="m-smart-preview" class="field-hint mono" style="padding:8px 10px; border-radius:6px; background:var(--bg-sidebar); border:1px solid var(--border-hairline); line-height:1.45;">
            Calculating smart tool rack preview...
          </div>
        </div>

        <div id="m-panel-kinematics" style="display:${activeTab === 'kinematics' ? 'flex' : 'none'}; flex-direction:column; gap:12px;">
          <div class="card-subtle" style="padding:10px 12px; display:flex; flex-direction:column; gap:10px;">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
              <div>
                <div style="font-size:13px; font-weight:700;">Import Controller Configuration File (with Automatic Backup)</div>
                <div class="field-hint">Supports FluidNC <code>config.yaml</code>, GRBL <code>$$</code> dumps, Klipper <code>printer.cfg</code>, Marlin <code>M503</code>, or JSON. Raw file is archived safely per machine.</div>
              </div>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                ${isEdit ? `<button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.pullLiveConfigIntoModal()" id="m-btn-pull-live"><span data-icon="refresh"></span><span>Pull Live Config from CNC</span></button>` : ''}
                <label class="btn btn-primary btn-sm" style="cursor:pointer;">
                  <span data-icon="upload"></span><span>Choose File</span>
                  <input id="m-cfg-file-input" type="file" accept=".yaml,.yml,.cfg,.conf,.ini,.txt,.nc,.json" style="display:none;" onchange="MachinesView.handleConfigFileSelect(this)">
                </label>
              </div>
            </div>

            <div class="grid-2" style="gap:10px;">
              <div class="field-group">
                <label class="field-label" for="m-cfg-filename">Source Filename</label>
                <input id="m-cfg-filename" class="input mono" placeholder="config.yaml or grbl_settings.txt" value="${App.esc(seed.config_import_meta?.filename || 'config.yaml')}">
              </div>
              <div class="field-group">
                <label class="field-label" for="m-cfg-target-mode">Import Target</label>
                <select id="m-cfg-target-mode" class="select">
                  ${isEdit ? `<option value="update" selected>Update "${App.esc(seed.name || src.machine_id)}" &amp; save backup</option>` : ''}
                  <option value="new" ${!isEdit ? 'selected' : ''}>Create as New CNC Machine + save backup</option>
                </select>
              </div>
            </div>

            <div class="field-group">
              <label class="field-label" for="m-cfg-raw-text">Raw Configuration Content (or Upload above)</label>
              <textarea id="m-cfg-raw-text" class="input mono" rows="5" style="font-size:11.5px; resize:vertical;" placeholder="Paste FluidNC config.yaml, GRBL $$ output ($110=..., $120=..., $130=...), Klipper printer.cfg, or Marlin M503..."></textarea>
            </div>

            <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
              <div style="display:flex; gap:12px; flex-wrap:wrap; font-size:12px;">
                <label style="display:flex; align-items:center; gap:5px; cursor:pointer;"><input type="checkbox" id="m-cfg-apply-wa" checked> Apply Bed/Spindle</label>
                <label style="display:flex; align-items:center; gap:5px; cursor:pointer;"><input type="checkbox" id="m-cfg-apply-kin" checked> Apply Rates &amp; Accel</label>
                <label style="display:flex; align-items:center; gap:5px; cursor:pointer;"><input type="checkbox" id="m-cfg-apply-name"> Apply Board Name</label>
              </div>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.parseConfigPreviewInModal()">Preview Parsed Values</button>
                <button type="button" class="btn btn-primary btn-sm" id="m-btn-import-cfg" onclick="MachinesView.importConfigInModal()">Import &amp; Save Backup</button>
              </div>
            </div>
            <div id="m-cfg-parse-status" class="field-hint mono" style="display:none; padding:7px 9px; border-radius:6px; background:var(--bg-surface); border:1px solid var(--border-hairline);"></div>
          </div>

          <div style="border-top:1px solid var(--border-hairline); padding-top:8px;">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; flex-wrap:wrap;">
              <span class="field-label-row">
                <span class="field-label" style="font-weight:700; color:var(--text-primary);">Kinematics &amp; Time Estimation Parameters</span>
                <button type="button" class="info-tip-btn" data-help-key="m_kinematics" aria-label="Explain Machine Kinematics"><span data-icon="info"></span></button>
              </span>
              <span class="field-hint">Auto-populated on config import; used to compute exact CNC machining times</span>
            </div>
            <div class="grid-3">
              <div class="field-group"><label class="field-label" for="m-kin-rx">Max Rate X (mm/min)</label><input id="m-kin-rx" type="number" step="50" min="30" class="input mono" value="${kin.max_rate_x_mm_min ?? 2000}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-ry">Max Rate Y (mm/min)</label><input id="m-kin-ry" type="number" step="50" min="30" class="input mono" value="${kin.max_rate_y_mm_min ?? 2000}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-rz">Max Rate Z (mm/min)</label><input id="m-kin-rz" type="number" step="20" min="15" class="input mono" value="${kin.max_rate_z_mm_min ?? 600}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-ax">Accel X (mm/s&sup2;)</label><input id="m-kin-ax" type="number" step="5" min="5" class="input mono" value="${kin.accel_x_mm_s2 ?? 150}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-ay">Accel Y (mm/s&sup2;)</label><input id="m-kin-ay" type="number" step="5" min="5" class="input mono" value="${kin.accel_y_mm_s2 ?? 150}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-az">Accel Z (mm/s&sup2;)</label><input id="m-kin-az" type="number" step="5" min="2" class="input mono" value="${kin.accel_z_mm_s2 ?? 50}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-jd">Junction Dev (mm)</label><input id="m-kin-jd" type="number" step="0.002" min="0.0005" class="input mono" value="${kin.junction_deviation_mm ?? 0.01}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-m0s">M0 Pause Est. (s)</label><input id="m-kin-m0s" type="number" step="1" min="0" class="input mono" value="${kin.m0_confirm_sec ?? 15}"></div>
              <div class="field-group"><label class="field-label" for="m-kin-tcs">Tool Change Est. (s)</label><input id="m-kin-tcs" type="number" step="1" min="0" class="input mono" value="${kin.tool_change_sec ?? 30}"></div>
            </div>
          </div>

          <div style="border-top:1px solid var(--border-hairline); padding-top:8px;">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; flex-wrap:wrap;">
              <span class="field-label" style="font-weight:700; color:var(--text-primary);">Saved Configuration Backups</span>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                ${isEdit ? `<button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.saveProfileBackupSnapshot()">Save Current Profile Snapshot</button>` : '<span class="field-hint">Save or import first to store backups</span>'}
              </div>
            </div>
            <div id="m-backups-list" style="display:flex; flex-direction:column; gap:6px; max-height:190px; overflow-y:auto;">
              <div class="field-hint">${isEdit ? 'Loading saved backups...' : 'No backups yet for unsaved machine.'}</div>
            </div>
          </div>
        </div>
      </form>
    `;

    const footerHtml = `
      ${isEdit ? `<button type="button" class="btn btn-secondary" onclick="MachinesView.syncWorkspaceToolConfig('${App.esc(src.machine_id || src._id)}')" title="Write resolved tools to workspace tool_config.json">Sync tool_config.json</button>` : ''}
      <button type="button" class="btn btn-secondary" onclick="App.closeModal()">Cancel</button>
      <button type="button" class="btn btn-primary" onclick="MachinesView.saveMachineModal()">
        <span data-icon="check"></span><span>${isEdit ? 'Save Machine Config' : 'Create Machine Profile'}</span>
      </button>
    `;
    App.openModal(
      isEdit ? `Configure CNC Machine (${src.machine_id || src._id})` : (isClone ? 'Clone CNC Machine Profile' : 'Add New CNC Machine'),
      bodyHtml,
      footerHtml
    );
    this._syncRoleOverrideDropdowns(true);
    this.refreshModalSmartPreview();
    if (isEdit) this.loadMachineBackupsInModal(src.machine_id || src._id);
  },

  switchModalTab(tab) {
    const isTools = tab === 'tools';
    const isKin = tab === 'kinematics';
    const cPanel = document.getElementById('m-panel-controller');
    const tPanel = document.getElementById('m-panel-tools');
    const kPanel = document.getElementById('m-panel-kinematics');
    const cBtn = document.getElementById('m-tab-btn-controller');
    const tBtn = document.getElementById('m-tab-btn-tools');
    const kBtn = document.getElementById('m-tab-btn-kinematics');
    if (cPanel) cPanel.style.display = (!isTools && !isKin) ? 'flex' : 'none';
    if (tPanel) tPanel.style.display = isTools ? 'flex' : 'none';
    if (kPanel) kPanel.style.display = isKin ? 'flex' : 'none';
    if (cBtn) cBtn.className = `btn ${(!isTools && !isKin) ? 'btn-primary' : 'btn-secondary'} btn-sm`;
    if (tBtn) tBtn.className = `btn ${isTools ? 'btn-primary' : 'btn-secondary'} btn-sm`;
    if (kBtn) kBtn.className = `btn ${isKin ? 'btn-primary' : 'btn-secondary'} btn-sm`;
  },

  handleConfigFileSelect(inputEl) {
    const file = inputEl?.files?.[0];
    if (!file) return;
    const fnEl = document.getElementById('m-cfg-filename');
    if (fnEl) fnEl.value = file.name;
    const reader = new FileReader();
    reader.onload = () => {
      const ta = document.getElementById('m-cfg-raw-text');
      if (ta) ta.value = String(reader.result || '');
      this.parseConfigPreviewInModal();
    };
    reader.readAsText(file);
  },

  _applyParsedFieldsToModal(parsed, opts = {}) {
    if (!parsed || !parsed.success) return;
    const applyWa = opts.applyWorkArea ?? !!document.getElementById('m-cfg-apply-wa')?.checked;
    const applyKin = opts.applyKinematics ?? !!document.getElementById('m-cfg-apply-kin')?.checked;
    const applyName = opts.applyName ?? !!document.getElementById('m-cfg-apply-name')?.checked;

    if (applyName && parsed.name) {
      const nEl = document.getElementById('m-name');
      if (nEl) nEl.value = parsed.name;
    }
    if (parsed.firmware) {
      const fwEl = document.getElementById('m-firmware');
      if (fwEl && fwEl.value !== parsed.firmware) {
        fwEl.value = parsed.firmware;
        this.onModalFirmwareChange();
      }
    }
    if (applyWa && parsed.work_area) {
      const wa = parsed.work_area;
      const setV = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined && v !== null) el.value = String(v); };
      setV('m-bed-x', wa.bed_travel_x_mm);
      setV('m-bed-y', wa.bed_travel_y_mm);
      setV('m-mill-x', wa.bed_milling_x_mm);
      setV('m-mill-y', wa.bed_milling_y_mm);
      setV('m-rpm', wa.spindle_max_rpm);
    }
    if (applyKin && parsed.kinematics) {
      const k = parsed.kinematics;
      const setV = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined && v !== null) el.value = String(v); };
      setV('m-kin-rx', k.max_rate_x_mm_min);
      setV('m-kin-ry', k.max_rate_y_mm_min);
      setV('m-kin-rz', k.max_rate_z_mm_min);
      setV('m-kin-ax', k.accel_x_mm_s2);
      setV('m-kin-ay', k.accel_y_mm_s2);
      setV('m-kin-az', k.accel_z_mm_s2);
      setV('m-kin-jd', k.junction_deviation_mm);
      setV('m-kin-m0s', k.m0_confirm_sec);
      setV('m-kin-tcs', k.tool_change_sec);
    }
  },

  async parseConfigPreviewInModal() {
    const content = document.getElementById('m-cfg-raw-text')?.value || '';
    const filename = document.getElementById('m-cfg-filename')?.value || '';
    const box = document.getElementById('m-cfg-parse-status');
    if (!content.trim()) {
      if (box) { box.style.display = 'block'; box.textContent = 'Paste or choose a configuration file first.'; }
      return null;
    }
    const res = await fetch('/api/machines/config/parse', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, filename }),
    });
    const out = await res.json();
    if (box) {
      box.style.display = 'block';
      if (!out.success) {
        box.innerHTML = `<span style="color:var(--danger-fg); font-weight:700;">Parse failed:</span> ${App.esc(out.error || 'Unknown format')}`;
        return null;
      }
      const det = (out.detected_fields || []).slice(0, 12).map(d => `<span class="pill pill-design_verified" style="font-size:10.5px;">${App.esc(d)}</span>`).join(' ');
      const warn = (out.warnings || []).map(w => `<div style="color:var(--warn-fg); margin-top:4px;">&#9888; ${App.esc(w)}</div>`).join('');
      box.innerHTML = `<div><strong>Detected:</strong> ${App.esc((out.format || '').toUpperCase())} (${App.esc((out.firmware || '').toUpperCase())})</div><div style="display:flex; flex-wrap:wrap; gap:4px; margin-top:4px;">${det}</div>${warn}`;
    }
    this._applyParsedFieldsToModal(out);
    return out;
  },

  async importConfigInModal() {
    const content = document.getElementById('m-cfg-raw-text')?.value || '';
    const filename = (document.getElementById('m-cfg-filename')?.value || 'config.yaml').trim() || 'config.yaml';
    const box = document.getElementById('m-cfg-parse-status');
    if (!content.trim()) {
      if (box) { box.style.display = 'block'; box.textContent = 'Upload or paste controller config text first.'; }
      return;
    }
    const targetMode = document.getElementById('m-cfg-target-mode')?.value || 'new';
    const editId = (document.getElementById('m-edit-id')?.value || '').trim();
    const createNew = (targetMode === 'new' || !editId);
    const btn = document.getElementById('m-btn-import-cfg');
    if (btn) { btn.disabled = true; btn.textContent = 'Importing & Saving Backup...'; }
    try {
      const res = await fetch('/api/machines/config/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          machine_id: createNew ? '' : editId,
          create_new: createNew,
          filename,
          content,
          source: 'upload',
          name: createNew ? ((document.getElementById('m-name')?.value || '').trim() || undefined) : undefined,
          host: (document.getElementById('m-host')?.value || '').trim() || undefined,
          apply_work_area: !!document.getElementById('m-cfg-apply-wa')?.checked,
          apply_kinematics: !!document.getElementById('m-cfg-apply-kin')?.checked,
          apply_name: !!document.getElementById('m-cfg-apply-name')?.checked,
        }),
      });
      const out = await res.json();
      if (!out.success) {
        if (box) { box.style.display = 'block'; box.innerHTML = `<span style="color:var(--danger-fg);">${App.esc(out.error || 'Import failed')}</span>`; }
        return;
      }
      const newMid = out.machine?.machine_id || editId;
      const edEl = document.getElementById('m-edit-id');
      if (edEl && newMid) edEl.value = newMid;
      this._applyParsedFieldsToModal(out.parsed);
      if (out.machine?.name && document.getElementById('m-name')) {
        document.getElementById('m-name').value = out.machine.name;
      }
      await App.loadMachines();
      this._renderBackupsHtml(newMid, out.backups || []);
      if (box) {
        box.style.display = 'block';
        box.innerHTML = `<strong style="color:var(--ok-fg);">Imported &amp; Backed Up:</strong> ${App.esc(out.backup?.stored_name || filename)} &middot; <a href="${App.esc(out.backup?.download_url || '#')}" style="color:var(--accent);">Download Backup</a>`;
      }
      const vp = document.getElementById('app-viewport');
      if (vp && App.state.activeView === 'machines') this._renderContent(vp);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Import & Save Backup'; }
    }
  },

  async pullLiveConfigIntoModal() {
    const mid = (document.getElementById('m-edit-id')?.value || '').trim();
    const box = document.getElementById('m-cfg-parse-status');
    const btn = document.getElementById('m-btn-pull-live');
    if (!mid) return;
    if (btn) { btn.disabled = true; btn.textContent = 'Pulling...'; }
    try {
      const res = await fetch('/api/machines/config/pull_live', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          machine_id: mid,
          host: (document.getElementById('m-host')?.value || '').trim() || undefined,
          apply_work_area: !!document.getElementById('m-cfg-apply-wa')?.checked,
          apply_kinematics: !!document.getElementById('m-cfg-apply-kin')?.checked,
          apply_name: !!document.getElementById('m-cfg-apply-name')?.checked,
        }),
      });
      const out = await res.json();
      if (!out.success) {
        if (box) { box.style.display = 'block'; box.innerHTML = `<span style="color:var(--warn-fg);">${App.esc(out.error || 'Could not reach controller')}</span>`; }
        return;
      }
      const ta = document.getElementById('m-cfg-raw-text');
      if (ta && out.raw_text) ta.value = out.raw_text;
      const fnEl = document.getElementById('m-cfg-filename');
      if (fnEl && out.backup?.filename) fnEl.value = out.backup.filename;
      this._applyParsedFieldsToModal(out.parsed);
      await App.loadMachines();
      this._renderBackupsHtml(mid, out.backups || []);
      if (box) {
        box.style.display = 'block';
        box.innerHTML = `<strong style="color:var(--ok-fg);">${App.esc(out.message || 'Pulled & Backed Up')}</strong> &middot; ${App.esc(out.backup?.stored_name || '')}`;
      }
    } finally {
      if (btn) { btn.disabled = false; btn.innerHTML = '<span data-icon="refresh"></span><span>Pull Live Config from CNC</span>'; App.hydrateIcons(btn); }
    }
  },

  async loadMachineBackupsInModal(mid) {
    if (!mid) return;
    try {
      const res = await fetch(`/api/machines/${encodeURIComponent(mid)}/backups`, { cache: 'no-store' });
      const out = await res.json();
      if (out.success) this._renderBackupsHtml(mid, out.backups || []);
    } catch (_) {}
  },

  _renderBackupsHtml(mid, backups) {
    const el = document.getElementById('m-backups-list');
    if (!el) return;
    if (!backups.length) {
      el.innerHTML = '<div class="field-hint">No saved configuration backups for this machine yet.</div>';
      return;
    }
    el.innerHTML = backups.map(b => `
      <div class="card-subtle" style="padding:7px 10px; display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; font-size:11.5px;">
        <div style="min-width:0; flex:1;">
          <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
            <strong class="mono">${App.esc(b.filename || b.stored_name)}</strong>
            <span class="pill pill-design_verified" style="font-size:10px;">${App.esc((b.format || 'cfg').toUpperCase())}</span>
            <span class="field-hint mono">${((b.size_bytes || 0) / 1024).toFixed(1)} KB &middot; ${App.esc(b.source || '')}</span>
          </div>
          <div class="field-hint mono" style="margin-top:2px;">${App.esc(b.created_at || '')}${b.parsed_summary ? ` &middot; ${App.esc(b.parsed_summary)}` : ''}</div>
        </div>
        <div style="display:flex; gap:5px; flex-wrap:wrap;">
          <button type="button" class="btn btn-secondary btn-sm" onclick="MachinesView.viewBackupFile('${App.esc(b.bucket_url || '')}')">View</button>
          <a href="${App.esc(b.download_url || '#')}" class="btn btn-secondary btn-sm">Download</a>
          <button type="button" class="btn btn-primary btn-sm" onclick="MachinesView.restoreBackup('${App.esc(mid)}', '${App.esc(b.stored_name)}')">Restore</button>
          <button type="button" class="btn btn-danger btn-sm" onclick="MachinesView.deleteBackup('${App.esc(mid)}', '${App.esc(b.stored_name)}')">Delete</button>
        </div>
      </div>
    `).join('');
  },

  async viewBackupFile(url) {
    if (!url) return;
    const res = await fetch(url, { cache: 'no-store' });
    const txt = await res.text();
    const ta = document.getElementById('m-cfg-raw-text');
    if (ta) {
      ta.value = txt;
      this.parseConfigPreviewInModal();
    } else {
      alert(txt.slice(0, 2000));
    }
  },

  async saveProfileBackupSnapshot() {
    const mid = (document.getElementById('m-edit-id')?.value || '').trim();
    if (!mid) return;
    const res = await fetch('/api/machines/config/backup_snapshot', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: mid }),
    });
    const out = await res.json();
    if (out.success) {
      await App.loadMachines();
      this._renderBackupsHtml(mid, out.backups || []);
    } else {
      alert(out.error || 'Snapshot backup failed.');
    }
  },

  async restoreBackup(mid, storedName) {
    if (!confirm(`Restore machine ${mid} settings and kinematics from backup "${storedName}"?`)) return;
    const res = await fetch('/api/machines/config/restore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: mid, stored_name: storedName }),
    });
    const out = await res.json();
    if (!out.success) {
      alert(out.error || 'Restore failed.');
      return;
    }
    this._applyParsedFieldsToModal(out.parsed, { applyWorkArea: true, applyKinematics: true });
    await App.loadMachines();
    this._renderBackupsHtml(mid, out.backups || []);
    const box = document.getElementById('m-cfg-parse-status');
    if (box) {
      box.style.display = 'block';
      box.innerHTML = `<strong style="color:var(--ok-fg);">Restored from backup:</strong> ${App.esc(storedName)}`;
    }
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },

  async deleteBackup(mid, storedName) {
    if (!confirm(`Delete backup file "${storedName}"?`)) return;
    const res = await fetch('/api/machines/config/delete_backup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_id: mid, stored_name: storedName }),
    });
    const out = await res.json();
    if (out.success) {
      await App.loadMachines();
      this._renderBackupsHtml(mid, out.backups || []);
    }
  },

  syncModalPlanSelect(planId) {
    const p1 = document.getElementById('m-plan-id');
    const p2 = document.getElementById('m-tools-plan-id');
    if (p1 && p1.value !== planId) p1.value = planId;
    if (p2 && p2.value !== planId) p2.value = planId;
    this.refreshModalSmartPreview();
  },

  openGlobalToolLibrary() {
    App.closeModal();
    if (typeof ToolingView !== 'undefined') ToolingView.activeTab = 'tools';
    App.switchView('tooling');
  },

  _renderModalToolGroupsHtml(tools, categories, tickedSet) {
    if (!tools.length) {
      return '<div class="field-hint">No tools found in library. Add tools in the Tooling view first.</div>';
    }
    const order = ['isolation', 'clearing', 'drilling', 'mask_clear', 'slot_milling', 'cutout', 'engraving'];
    const presentCats = Array.from(new Set(tools.map(t => t.category || 'isolation')));
    const orderedCats = [...order.filter(c => presentCats.includes(c)), ...presentCats.filter(c => !order.includes(c))];
    return orderedCats.map(cat => {
      const group = tools
        .filter(t => (t.category || 'isolation') === cat)
        .sort((a, b) => Number(a.tool_dia_mm || 0) - Number(b.tool_dia_mm || 0));
      const catLabel = categories[cat]?.label || cat;
      const tickedInCat = group.filter(t => tickedSet.has(t.tool_id || t._id)).length;
      return `
        <div class="card-subtle m-tool-cat-card" data-cat="${App.esc(cat)}" style="padding:9px 11px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:7px;">
            <div style="font-size:12.5px; font-weight:700;">
              ${App.esc(catLabel)}
              <span id="m-cat-cnt-${App.esc(cat)}" class="mono field-hint" style="font-weight:600;">(${tickedInCat}/${group.length})</span>
            </div>
            <div style="display:flex; gap:6px;">
              <button type="button" class="btn btn-secondary btn-sm" style="height:22px; padding:0 7px; font-size:11px;" onclick="MachinesView.toggleCatTools('${App.esc(cat)}', true)">All</button>
              <button type="button" class="btn btn-secondary btn-sm" style="height:22px; padding:0 7px; font-size:11px;" onclick="MachinesView.toggleCatTools('${App.esc(cat)}', false)">None</button>
            </div>
          </div>
          <div style="display:grid; grid-template-columns:repeat(auto-fill, minmax(235px, 1fr)); gap:6px;">
            ${group.map(t => {
              const tid = t.tool_id || t._id;
              const checked = tickedSet.has(tid);
              const hay = `${tid} ${t.name || ''} ${cat} ${catLabel} ${t.tool_dia_mm}mm`.toLowerCase();
              const bitThumb = typeof Icons !== 'undefined' && Icons.toolBitSvg ? Icons.toolBitSvg(t, { size: 'thumb' }) : '';
              return `
                <label class="m-tool-chk-item" data-search="${App.esc(hay)}" style="display:flex; align-items:center; gap:8px; padding:6px 8px; border-radius:6px; border:1px solid var(--border-hairline); background:var(--bg-surface); cursor:pointer; font-size:12px;">
                  <input type="checkbox" class="m-tool-chk" value="${App.esc(tid)}" data-cat="${App.esc(cat)}" ${checked ? 'checked' : ''} onchange="MachinesView.onToolCheckboxChange()" style="flex-shrink:0;">
                  ${bitThumb}
                  <div style="min-width:0;">
                    <div style="font-weight:600; line-height:1.25;">${App.esc(t.name)}</div>
                    <div class="mono field-hint" style="font-size:11px;">${t.tool_dia_mm}mm${t.v_angle_deg ? `/${t.v_angle_deg}&deg;` : ''} &middot; Z ${t.cut_depth_mm} &middot; F${t.feed_rate_mm_min}</div>
                  </div>
                </label>
              `;
            }).join('')}
          </div>
        </div>
      `;
    }).join('');
  },

  _collectCheckedToolIds() {
    return Array.from(document.querySelectorAll('#machine-config-form .m-tool-chk:checked'))
      .map(el => el.value)
      .filter(Boolean);
  },

  toggleCatTools(cat, checked) {
    document.querySelectorAll(`#machine-config-form .m-tool-chk[data-cat="${cat}"]`).forEach(el => {
      el.checked = !!checked;
    });
    this.onToolCheckboxChange();
  },

  applyToolKit(kitName) {
    const tools = App.state.tooling?.tools || [];
    const byId = new Set(tools.map(t => t.tool_id || t._id));
    const stdIds = new Set([
      'TOOL-0001', 'TOOL-0002', 'TOOL-0003', 'TOOL-0004', 'TOOL-0005', 'TOOL-0007',
      'TOOL-0011', 'TOOL-0012', 'TOOL-0015', 'TOOL-0019', 'TOOL-0022',
      'TOOL-0025', 'TOOL-0026', 'TOOL-0027', 'TOOL-0028', 'TOOL-0029', 'TOOL-0031', 'TOOL-0032',
    ]);
    const fineIds = new Set([
      'TOOL-0006', 'TOOL-0007', 'TOOL-0001', 'TOOL-0011', 'TOOL-0004',
      'TOOL-0012', 'TOOL-0013', 'TOOL-0014', 'TOOL-0018', 'TOOL-0019',
      'TOOL-0021', 'TOOL-0005', 'TOOL-0025', 'TOOL-0026', 'TOOL-0027', 'TOOL-0003', 'TOOL-0028',
    ]);
    document.querySelectorAll('#machine-config-form .m-tool-chk').forEach(el => {
      const tid = el.value;
      if (kitName === 'all') el.checked = byId.has(tid);
      else if (kitName === 'none') el.checked = false;
      else if (kitName === 'standard') el.checked = stdIds.has(tid);
      else if (kitName === 'fine_smd') el.checked = fineIds.has(tid);
    });
    this.onToolCheckboxChange();
  },

  filterModalTools(query) {
    const q = String(query || '').trim().toLowerCase();
    document.querySelectorAll('#machine-config-form .m-tool-cat-card').forEach(card => {
      let visibleInCat = 0;
      card.querySelectorAll('.m-tool-chk-item').forEach(item => {
        const hay = item.getAttribute('data-search') || '';
        const match = !q || hay.includes(q);
        item.style.display = match ? 'flex' : 'none';
        if (match) visibleInCat += 1;
      });
      card.style.display = visibleInCat > 0 ? 'block' : 'none';
    });
  },

  _syncRoleOverrideDropdowns(useInitialPins = false) {
    const tools = App.state.tooling?.tools || [];
    const roles = App.state.tooling?.roles || [];
    const cats = App.state.tooling?.categories || {};
    const tickedSet = new Set(this._collectCheckedToolIds());
    const tickedTools = tools.filter(t => tickedSet.has(t.tool_id || t._id));
    const pool = tickedTools.length ? tickedTools : tools;

    roles.forEach(r => {
      const sel = document.getElementById(`m-role-${r.role}`);
      if (!sel) return;
      const curVal = useInitialPins
        ? (sel.getAttribute('data-initial-pin') || 'auto')
        : (sel.value || 'auto');
      const sorted = [...pool].sort((a, b) => {
        const am = a.category === r.role ? 0 : 1;
        const bm = b.category === r.role ? 0 : 1;
        if (am !== bm) return am - bm;
        return Number(a.tool_dia_mm || 0) - Number(b.tool_dia_mm || 0);
      });
      const opts = [
        `<option value="auto" ${curVal === 'auto' ? 'selected' : ''}>&#9733; Smart Auto (Best from ticked)</option>`,
        ...sorted.map(t => {
          const tid = t.tool_id || t._id;
          const cl = cats[t.category]?.label || t.category;
          const prefix = t.category === r.role ? '' : `[${cl}] `;
          return `<option value="${App.esc(tid)}" ${curVal === tid ? 'selected' : ''}>${App.esc(prefix + t.name)} (${t.tool_dia_mm}mm)</option>`;
        }),
      ];
      sel.innerHTML = opts.join('');
      if (curVal !== 'auto' && !sorted.some(t => (t.tool_id || t._id) === curVal)) {
        sel.value = 'auto';
      }
    });
  },

  onToolCheckboxChange() {
    const checkboxes = Array.from(document.querySelectorAll('#machine-config-form .m-tool-chk'));
    const totalTicked = checkboxes.filter(c => c.checked).length;
    const lbl = document.getElementById('m-tab-tools-lbl');
    if (lbl) lbl.textContent = `Tick Tools (${totalTicked}) & Smart Plan`;
    const byCat = {};
    checkboxes.forEach(c => {
      const cat = c.getAttribute('data-cat') || 'other';
      byCat[cat] = byCat[cat] || { t: 0, total: 0 };
      byCat[cat].total += 1;
      if (c.checked) byCat[cat].t += 1;
    });
    Object.entries(byCat).forEach(([cat, st]) => {
      const el = document.getElementById(`m-cat-cnt-${cat}`);
      if (el) el.textContent = `(${st.t}/${st.total})`;
    });
    this._syncRoleOverrideDropdowns(false);
    this.refreshModalSmartPreview();
  },

  async refreshModalSmartPreview() {
    const el = document.getElementById('m-smart-preview');
    if (!el) return;
    const mid = (document.getElementById('m-edit-id')?.value || '').trim();
    const roles = App.state.tooling?.roles || [];
    const assigned = {};
    roles.forEach(r => {
      const v = document.getElementById(`m-role-${r.role}`)?.value;
      if (v) assigned[r.role] = v;
    });
    const equipped = this._collectCheckedToolIds();
    const smart = !!document.getElementById('m-smart-select')?.checked;
    const planId = document.getElementById('m-plan-id')?.value || 'PLAN-0001';
    const rawMaxDrill = Number(document.getElementById('m-max-drill')?.value ?? -5.0);
    const normMaxDrill = Number.isFinite(rawMaxDrill) && rawMaxDrill !== 0 ? (rawMaxDrill > 0 ? -rawMaxDrill : rawMaxDrill) : -5.0;
    const rawExtra = Number(document.getElementById('m-drill-extra')?.value ?? 0.0);
    try {
      const res = await fetch('/api/tools/preview_selection', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          machine_id: mid,
          work_area: {
            max_drill_depth_mm: Math.max(-10, Math.min(-0.5, normMaxDrill)),
            drill_overcut_mm: Math.max(0, Math.min(3, Number.isFinite(rawExtra) ? rawExtra : 0.0)),
          },
          equipped_tool_ids: equipped,
          smart_tool_select: smart,
          assigned_tools: assigned,
          plan_id: planId,
        }),
      });
      const out = await res.json();
      if (!out.success) { el.textContent = 'Preview unavailable.'; return; }
      const tm = out.tool_meta || {};
      const dc = out.drilling_catalog || [];
      el.innerHTML = `<div><strong>Active Resolution Preview (${equipped.length} bits ticked):</strong></div>`
        + (typeof Icons !== 'undefined' && Icons.toolPreviewChipsHtml ? Icons.toolPreviewChipsHtml(tm, dc) : '');
    } catch (_) {
      el.textContent = `Ticked ${equipped.length} tools.`;
    }
  },

  async syncWorkspaceToolConfig(machineId) {
    try {
      const res = await fetch('/api/tools/apply_workspace', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ machine_id: machineId }),
      });
      const out = await res.json();
      alert(out.success ? `Synced resolved tool config for ${machineId} to workspace tool_config.json.` : (out.error || 'Sync failed.'));
    } catch (err) {
      alert(err.message || 'Sync failed.');
    }
  },

  _transportOptionsHtml(fw, selectedTransport) {
    const firmwares = this._fwCatalog();
    const meta = firmwares[fw] || firmwares.fluidnc;
    const labels = {
      auto: 'Auto (Network / USB)',
      ws: 'Wi-Fi WebSocket (Port 80)',
      usb: 'USB Serial (CDC / CH340)',
      tcp: 'Raw TCP Socket',
      telnet: 'Telnet Stream (Port 23)',
      http: 'HTTP REST API (Moonraker)',
    };
    const trList = meta.transports || ['auto'];
    const active = trList.includes(selectedTransport) ? selectedTransport : meta.default_transport;
    return trList.map(t => `<option value="${t}" ${t === active ? 'selected' : ''}>${labels[t] || t.toUpperCase()}</option>`).join('');
  },

  onModalFirmwareChange() {
    const fw = document.getElementById('m-firmware')?.value || 'fluidnc';
    const firmwares = this._fwCatalog();
    const meta = firmwares[fw] || firmwares.fluidnc;
    const trSel = document.getElementById('m-transport');
    if (trSel) trSel.innerHTML = this._transportOptionsHtml(fw, meta.default_transport);
    const portInp = document.getElementById('m-net-port');
    if (portInp) portInp.value = String(meta.default_port || 80);
    const baudSel = document.getElementById('m-baud');
    if (baudSel && meta.default_baudrate) baudSel.value = String(meta.default_baudrate);
    const descEl = document.getElementById('m-fw-desc');
    if (descEl) descEl.textContent = meta.description || '';
  },

  async saveMachineModal() {
    const editId = (document.getElementById('m-edit-id')?.value || '').trim();
    const customSerial = (document.getElementById('m-serial-custom')?.value || '').trim();
    const selectedSerial = (document.getElementById('m-serial-port')?.value || 'auto').trim();
    const equippedIds = this._collectCheckedToolIds();
    if (document.querySelector('#machine-config-form .m-tool-chk') && equippedIds.length === 0) {
      alert('Please tick at least 1 tool in the Tick Tools & Smart Plan tab before saving.');
      this.switchModalTab('tools');
      return;
    }
    const roles = App.state.tooling?.roles || [];
    const assignedTools = {};
    roles.forEach(r => {
      const val = document.getElementById(`m-role-${r.role}`)?.value;
      if (val) assignedTools[r.role] = val;
    });
    const smartSelect = document.getElementById('m-smart-select');
    const rawMaxDrill = Number(document.getElementById('m-max-drill')?.value ?? -5.0);
    const normMaxDrill = Number.isFinite(rawMaxDrill) && rawMaxDrill !== 0 ? (rawMaxDrill > 0 ? -rawMaxDrill : rawMaxDrill) : -5.0;
    const rawDrillExtra = Number(document.getElementById('m-drill-extra')?.value ?? 0.0);
    const payload = {
      machine_id: editId || undefined,
      create_new: !editId,
      name: (document.getElementById('m-name')?.value || '').trim() || 'CNC Router',
      firmware: document.getElementById('m-firmware')?.value || 'fluidnc',
      transport: document.getElementById('m-transport')?.value || 'auto',
      host: (document.getElementById('m-host')?.value || '').trim() || '192.168.8.109',
      net_port: Number(document.getElementById('m-net-port')?.value || 80),
      serial_port: customSerial || selectedSerial || 'auto',
      baudrate: Number(document.getElementById('m-baud')?.value || 115200),
      work_area: {
        bed_travel_x_mm: Number(document.getElementById('m-bed-x')?.value || 275),
        bed_travel_y_mm: Number(document.getElementById('m-bed-y')?.value || 170),
        bed_milling_x_mm: Number(document.getElementById('m-mill-x')?.value || 260),
        bed_milling_y_mm: Number(document.getElementById('m-mill-y')?.value || 165),
        y_split_threshold_mm: Number(document.getElementById('m-ysplit')?.value || 165),
        safe_z_mm: Number(document.getElementById('m-safez')?.value || 5),
        spindle_max_rpm: Number(document.getElementById('m-rpm')?.value || 10000),
        max_drill_depth_mm: Math.max(-10, Math.min(-0.5, normMaxDrill)),
        drill_overcut_mm: Math.max(0, Math.min(3, Number.isFinite(rawDrillExtra) ? rawDrillExtra : 0.0)),
      },
      z_probe: {
        enabled: !!document.getElementById('m-zp-en')?.checked,
        x_mm: Number(document.getElementById('m-zp-x')?.value || 272.001),
        y_mm: Number(document.getElementById('m-zp-y')?.value || 135.002),
        switch_height_mm: Number(document.getElementById('m-zp-h')?.value || 7.2),
      },
      kinematics: {
        max_rate_x_mm_min: Number(document.getElementById('m-kin-rx')?.value || 2000),
        max_rate_y_mm_min: Number(document.getElementById('m-kin-ry')?.value || 2000),
        max_rate_z_mm_min: Number(document.getElementById('m-kin-rz')?.value || 600),
        accel_x_mm_s2: Number(document.getElementById('m-kin-ax')?.value || 150),
        accel_y_mm_s2: Number(document.getElementById('m-kin-ay')?.value || 150),
        accel_z_mm_s2: Number(document.getElementById('m-kin-az')?.value || 50),
        junction_deviation_mm: Number(document.getElementById('m-kin-jd')?.value || 0.01),
        m0_confirm_sec: Number(document.getElementById('m-kin-m0s')?.value || 15),
        tool_change_sec: Number(document.getElementById('m-kin-tcs')?.value || 30),
      },
      equipped_tool_ids: equippedIds,
      smart_tool_select: smartSelect ? !!smartSelect.checked : true,
      assigned_tools: assignedTools,
      process_plan_id: document.getElementById('m-plan-id')?.value || document.getElementById('m-tools-plan-id')?.value || 'PLAN-0001',
      notes: (document.getElementById('m-notes')?.value || '').trim(),
      is_default: !!document.getElementById('m-default')?.checked,
    };

    const res = await fetch('/api/machines/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const out = await res.json();
    if (!out.success) {
      alert(out.error || 'Failed to save CNC machine configuration.');
      return;
    }
    App.closeModal();
    await Promise.all([App.loadMachines(), App.loadTooling()]);
    const vp = document.getElementById('app-viewport');
    if (vp && App.state.activeView === 'machines') this._renderContent(vp);
  },
};
