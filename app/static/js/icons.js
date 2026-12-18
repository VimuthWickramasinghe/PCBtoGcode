/**
 * Vector SVG Icon Library (Lucide-aligned, consistent 1.75px stroke, zero emojis).
 */
const Icons = {
  _wrap(path, size = 16) {
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
  },
  dashboard: () => Icons._wrap('<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>'),
  orders: () => Icons._wrap('<path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1"/>'),
  jobs: () => Icons._wrap('<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 21V9"/>'),
  cost: () => Icons._wrap('<circle cx="12" cy="12" r="9"/><path d="M14.8 9A2 2 0 0 0 13 8h-2a2 2 0 0 0 0 4h2a2 2 0 0 1 0 4h-2a2 2 0 0 1-1.8-1M12 6v2m0 8v2"/>'),
  account: () => Icons._wrap('<circle cx="12" cy="8" r="4"/><path d="M20 21a8 8 0 0 0-16 0"/>'),
  backup: () => Icons._wrap('<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 9 0 0 0 18 0V5"/><path d="M3 12a9 9 0 0 0 18 0"/>'),
  palette: () => Icons._wrap('<circle cx="13.5" cy="6.5" r=".5" fill="currentColor"/><circle cx="17.5" cy="10.5" r=".5" fill="currentColor"/><circle cx="8.5" cy="7.5" r=".5" fill="currentColor"/><circle cx="6.5" cy="12.5" r=".5" fill="currentColor"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/>'),
  plus: () => Icons._wrap('<path d="M12 5v14M5 12h14"/>', 15),
  kanban: () => Icons._wrap('<rect x="3" y="3" width="5" height="18" rx="1"/><rect x="10" y="3" width="5" height="12" rx="1"/><rect x="17" y="3" width="5" height="15" rx="1"/>', 14),
  table: () => Icons._wrap('<path d="M3 6h18M3 12h18M3 18h18M9 6v12"/>', 14),
  download: () => Icons._wrap('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>', 14),
  trash: () => Icons._wrap('<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>', 14),
  alert: () => Icons._wrap('<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>', 16),
  check: () => Icons._wrap('<polyline points="20 6 9 17 4 12"/>', 15),
  eye: () => Icons._wrap('<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>', 14),
  sun: () => Icons._wrap('<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>', 15),
  moon: () => Icons._wrap('<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>', 15),
  clock: () => Icons._wrap('<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>', 15),
  upload: () => Icons._wrap('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>', 15),
  folder: () => Icons._wrap('<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>', 15),
  folderOpen: () => Icons._wrap('<path d="m6 14 1.45-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.55 6a2 2 0 0 1-1.94 1.5H4a2 2 0 0 1-2-2V5c0-1.1.9-2 2-2h3.93a2 2 0 0 1 1.66.9l.82 1.2a2 2 0 0 0 1.66.9H18a2 2 0 0 1 2 2v2"/>', 15),
  file: () => Icons._wrap('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>', 14),
  chevronDown: () => Icons._wrap('<polyline points="6 9 12 15 18 9"/>', 14),
  chevronRight: () => Icons._wrap('<polyline points="9 18 15 12 9 6"/>', 14),
  arrowLeft: () => Icons._wrap('<line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/>', 15),
  cpu: () => Icons._wrap('<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><line x1="9" y1="1" x2="9" y2="4"/><line x1="15" y1="1" x2="15" y2="4"/><line x1="9" y1="20" x2="9" y2="23"/><line x1="15" y1="20" x2="15" y2="23"/>', 15),
  info: () => Icons._wrap('<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>', 14),
  flip: () => Icons._wrap('<path d="M8 3H5a2 2 0 0 0-2 2v14c0 1.1.9 2 2 2h3"/><path d="M16 3h3a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-3"/><path d="M12 20v2M12 14v2M12 8v2M12 2v2"/>', 14),
  zoomIn: () => Icons._wrap('<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/>', 14),
  zoomOut: () => Icons._wrap('<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="8" y1="11" x2="14" y2="11"/>', 14),
  close: () => Icons._wrap('<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>', 16),
  layers: () => Icons._wrap('<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>', 15),
  machines: () => Icons._wrap('<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M7 20h10M9 16v4M15 16v4M8 8v4M16 8v4M7 10h10"/>', 15),
  refresh: () => Icons._wrap('<polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>', 14),
  edit: () => Icons._wrap('<path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>', 14),
  copy: () => Icons._wrap('<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>', 14),
  tooling: () => Icons._wrap('<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>', 15),
  arrowUp: () => Icons._wrap('<line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/>', 13),
  arrowDown: () => Icons._wrap('<line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/>', 13),
  externalLink: () => Icons._wrap('<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>', 13),
  menu: () => Icons._wrap('<line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/>', 18),
  sliders: () => Icons._wrap('<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>', 15),

  toolBitSvg(tool, opts = {}) {
    const t = tool || {};
    const cat = String(t.category || 'isolation').toLowerCase();
    const dia = Math.max(0.05, Number(t.tool_dia_mm ?? 0.2));
    const vAng = Math.max(0, Math.min(120, Number(t.v_angle_deg ?? 0)));
    const depth = Number(t.cut_depth_mm ?? -0.04);
    const nameStr = String(t.name || '');
    const size = opts.size === 'detail' ? 'detail' : (opts.size === 'mini' ? 'mini' : 'thumb');

    // Category palette using CSS custom properties so illustrations adapt cleanly to Light & Dark modes
    const accents = {
      isolation: { fg: '#2563eb', soft: 'rgba(37,99,235,0.14)', tag: 'V-Bit' },
      engraving: { fg: '#7c3aed', soft: 'rgba(124,58,237,0.14)', tag: 'Chamfer' },
      clearing: { fg: '#0d9488', soft: 'rgba(13,148,136,0.14)', tag: 'Flat Mill' },
      drilling: { fg: '#0284c7', soft: 'rgba(2,132,199,0.14)', tag: 'Carbide Drill' },
      mask_clear: { fg: '#16a34a', soft: 'rgba(22,163,74,0.14)', tag: 'Mask Bit' },
      slot_milling: { fg: '#d97706', soft: 'rgba(217,119,6,0.14)', tag: 'Slot Mill' },
      cutout: { fg: '#dc2626', soft: 'rgba(220,38,38,0.14)', tag: 'Corn Mill' },
    };
    const pal = accents[cat] || accents.isolation;
    const isVBit = cat === 'isolation' || cat === 'engraving' || vAng > 0;
    const isDrill = cat === 'drilling';
    const isCorn = cat === 'cutout' || nameStr.toLowerCase().includes('corn');
    const isMask = cat === 'mask_clear';
    const isSlot = cat === 'slot_milling';

    // Scale cutter half-width proportionally (3.175mm 1/8" shank = 14px half-width in 56px wide stage)
    const shankHalf = 11.5;
    const shankLeft = 28 - shankHalf;
    const shankRight = 28 + shankHalf;
    const ratio = Math.max(0.08, Math.min(1.0, dia / 3.175));
    const fluteHalf = Math.max(1.3, Math.min(shankHalf, 1.0 + Math.sqrt(ratio) * 10.5));
    const fluteLeft = 28 - fluteHalf;
    const fluteRight = 28 + fluteHalf;

    // Micro-drill collar color encodes bit size at a glance (cyan micro, green/blue mid, amber heavy)
    const collarCol = isDrill
      ? (dia <= 0.45 ? '#06b6d4' : (dia <= 1.1 ? '#2563eb' : '#d97706'))
      : pal.fg;

    let cutterGeom = '';
    if (isVBit) {
      const angEff = vAng > 0 ? vAng : 30;
      const tipHalf = Math.max(0.8, Math.min(4.0, (dia / 0.8) * 3.0));
      const coneTopY = 23;
      const tipY = 53;
      // Narrower V-angle starts tapering higher/sharper; wider V-angle tapers lower/blunter
      const shoulderOffset = Math.max(10, Math.min(24, 28 - (angEff - 15) * 0.22));
      const taperStartY = tipY - shoulderOffset;
      cutterGeom = `
        <path d="M ${shankLeft} 7 L ${shankRight} 7 L ${shankRight} ${taperStartY} L ${28 + tipHalf} ${tipY} L ${28 - tipHalf} ${tipY} L ${shankLeft} ${taperStartY} Z"
              fill="var(--bg-surface)" stroke="var(--text-primary)" stroke-width="1.35" stroke-linejoin="round"/>
        <path d="M ${shankLeft} ${coneTopY} L ${shankRight} ${coneTopY}" stroke="var(--border-strong)" stroke-width="1"/>
        <polygon points="28,${taperStartY + 1} ${shankRight},${taperStartY} ${28 + tipHalf},${tipY} 28,${tipY}"
                 fill="${pal.soft}" stroke="none"/>
        <line x1="28" y1="${taperStartY}" x2="28" y2="${tipY}" stroke="${pal.fg}" stroke-width="1.25"/>
        <line x1="10" y1="53.5" x2="46" y2="53.5" stroke="${pal.fg}" stroke-width="1.2" stroke-dasharray="2 2"/>
      `;
    } else if (isDrill) {
      const tipDrop = Math.max(2.0, fluteHalf * 0.68);
      const bodyEndY = 54 - tipDrop;
      const helixSteps = [25, 31, 37, 43, 49].map(yy =>
        `<line x1="${(fluteLeft + 0.4).toFixed(1)}" y1="${yy}" x2="${(fluteRight - 0.4).toFixed(1)}" y2="${(yy + 3.2).toFixed(1)}" stroke="${collarCol}" stroke-width="1.15" stroke-linecap="round"/>`
      ).join('');
      cutterGeom = `
        <rect x="${shankLeft}" y="6" width="${shankHalf * 2}" height="12" rx="1.5" fill="var(--bg-surface)" stroke="var(--text-primary)" stroke-width="1.3"/>
        <rect x="${shankLeft}" y="15" width="${shankHalf * 2}" height="3.8" fill="${collarCol}" opacity="0.88"/>
        <polygon points="${shankLeft},18.8 ${shankRight},18.8 ${fluteRight},23.5 ${fluteLeft},23.5" fill="var(--bg-sidebar)" stroke="var(--text-primary)" stroke-width="1.2"/>
        <path d="M ${fluteLeft} 23.5 L ${fluteRight} 23.5 L ${fluteRight} ${bodyEndY} L 28 54.5 L ${fluteLeft} ${bodyEndY} Z"
              fill="var(--bg-surface)" stroke="var(--text-primary)" stroke-width="1.3" stroke-linejoin="round"/>
        ${helixSteps}
        <circle cx="28" cy="54.5" r="1.1" fill="${collarCol}"/>
      `;
    } else if (isCorn) {
      const diamondRows = [27, 33, 39, 45, 50].map(yy =>
        `<path d="M ${fluteLeft.toFixed(1)} ${yy} L ${fluteRight.toFixed(1)} ${yy + 3} M ${fluteRight.toFixed(1)} ${yy} L ${fluteLeft.toFixed(1)} ${yy + 3}" stroke="${pal.fg}" stroke-width="1" opacity="0.9"/>`
      ).join('');
      cutterGeom = `
        <rect x="${shankLeft}" y="6" width="${shankHalf * 2}" height="15" rx="1.5" fill="var(--bg-surface)" stroke="var(--text-primary)" stroke-width="1.3"/>
        <polygon points="${shankLeft},21 ${shankRight},21 ${fluteRight},25.5 ${fluteLeft},25.5" fill="var(--bg-sidebar)" stroke="var(--text-primary)" stroke-width="1.2"/>
        <path d="M ${fluteLeft} 25.5 L ${fluteRight} 25.5 L ${fluteRight} 52.5 L 28 54.5 L ${fluteLeft} 52.5 Z"
              fill="${pal.soft}" stroke="var(--text-primary)" stroke-width="1.3" stroke-linejoin="round"/>
        ${diamondRows}
      `;
    } else {
      // Flat Endmill (clearing, mask_clear, slot_milling)
      const flutes = [28, 35, 42, 49].map(yy =>
        `<line x1="${(fluteLeft + 0.4).toFixed(1)}" y1="${yy}" x2="${(fluteRight - 0.4).toFixed(1)}" y2="${(yy - 4).toFixed(1)}" stroke="${pal.fg}" stroke-width="1.25" stroke-linecap="round"/>`
      ).join('');
      const tipGuide = isMask
        ? `<rect x="11" y="52.5" width="34" height="3" rx="1" fill="#16a34a" opacity="0.55"/>`
        : (isSlot
          ? `<rect x="${(fluteLeft - 4).toFixed(1)}" y="51.5" width="${((fluteHalf + 4) * 2).toFixed(1)}" height="4" fill="none" stroke="${pal.fg}" stroke-width="1" stroke-dasharray="2 1.5"/>`
          : `<line x1="11" y1="53.5" x2="45" y2="53.5" stroke="${pal.fg}" stroke-width="1.25"/>`);
      cutterGeom = `
        ${tipGuide}
        <rect x="${shankLeft}" y="6" width="${shankHalf * 2}" height="15" rx="1.5" fill="var(--bg-surface)" stroke="var(--text-primary)" stroke-width="1.3"/>
        <polygon points="${shankLeft},21 ${shankRight},21 ${fluteRight},25 ${fluteLeft},25" fill="var(--bg-sidebar)" stroke="var(--text-primary)" stroke-width="1.2"/>
        <rect x="${fluteLeft}" y="25" width="${fluteHalf * 2}" height="28.5" fill="var(--bg-surface)" stroke="var(--text-primary)" stroke-width="1.3"/>
        <rect x="${fluteLeft}" y="25" width="${fluteHalf * 2}" height="28.5" fill="${pal.soft}"/>
        ${flutes}
      `;
    }

    if (size === 'thumb' || size === 'mini') {
      const w = size === 'mini' ? 30 : 42;
      const h = size === 'mini' ? 36 : 50;
      const badgeTxt = isVBit && vAng > 0 ? `${Math.round(vAng)}°` : `${dia}mm`;
      return `
        <svg width="${w}" height="${h}" viewBox="0 0 56 66" xmlns="http://www.w3.org/2000/svg"
             style="flex-shrink:0; border-radius:6px; background:var(--bg-sidebar); border:1px solid var(--border-hairline);"
             aria-label="${badgeTxt} ${pal.tag} illustration">
          ${cutterGeom}
          <rect x="3" y="55" width="50" height="9.5" rx="2.5" fill="${pal.soft}"/>
          <text x="28" y="62.2" text-anchor="middle" font-size="7.2" font-weight="700" font-family="var(--font-mono)" fill="${pal.fg}">${badgeTxt}</text>
        </svg>
      `;
    }

    // Detailed annotated schematic used in Tool Edit / Add modal
    const absDepth = Math.abs(depth);
    const cuTop = 74;
    const isThru = absDepth >= 0.8;
    const substrateH = 26;
    const plungePx = isThru ? substrateH + 5 : Math.max(4, Math.min(18, Math.round(absDepth * 70)));
    const specLine1 = isVBit && vAng > 0 ? `Tip ${dia} mm · ${vAng}° V-Bit` : `Diameter Ø ${dia} mm (${pal.tag})`;
    const specLine2 = `Cut Z: ${depth} mm (${isThru ? 'Through FR-4' : (isMask ? 'UV Solder Mask' : 'Surface Copper')})`;
    return `
      <svg viewBox="0 0 280 112" width="100%" style="max-height:116px; display:block; border-radius:8px; background:var(--bg-sidebar); border:1px solid var(--border-hairline);" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${pal.tag} profile diagram">
        <g transform="translate(8, 8) scale(1.38)">
          ${cutterGeom}
        </g>
        <!-- Workpiece cross-section schematic on right -->
        <text x="96" y="19" font-size="10.5" font-weight="700" fill="var(--text-primary)">${specLine1}</text>
        <text x="96" y="34" font-size="9.2" font-family="var(--font-mono)" fill="${pal.fg}">${specLine2}</text>
        <text x="96" y="48" font-size="8.5" fill="var(--text-secondary)">3.175mm (1/8&quot;) collet shank → scaled flute geometry</text>

        <rect x="96" y="${cuTop}" width="168" height="${substrateH}" rx="2" fill="var(--warn-bg)" stroke="var(--warn-fg)" stroke-width="1"/>
        <rect x="96" y="${cuTop - 4}" width="168" height="4" fill="${isMask ? '#16a34a' : '#d97706'}" opacity="0.82"/>
        <!-- Simulated kerf / cut profile -->
        ${isVBit
          ? `<polygon points="168,${cuTop - 4} 192,${cuTop - 4} 183,${cuTop - 4 + plungePx} 177,${cuTop - 4 + plungePx}" fill="var(--bg-sidebar)" stroke="${pal.fg}" stroke-width="1.2"/>`
          : `<rect x="172" y="${cuTop - 4}" width="16" height="${plungePx}" fill="var(--bg-sidebar)" stroke="${pal.fg}" stroke-width="1.2"/>`
        }
        <text x="100" y="${cuTop + 16}" font-size="8.5" font-weight="600" fill="var(--warn-fg)">${isThru ? 'Through FR-4 PCB' : 'Copper + FR-4'}</text>
        <text x="200" y="${cuTop + 16}" font-size="8.5" font-family="var(--font-mono)" fill="${pal.fg}">${depth} mm</text>
      </svg>
    `;
  },

  toolPreviewChipsHtml(toolMeta, drillingCatalog) {
    const tm = toolMeta || {};
    const dc = Array.isArray(drillingCatalog) ? drillingCatalog : [];
    const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const drlDepths = dc
      .map(d => Number(d.cut_depth_mm))
      .filter(v => Number.isFinite(v));
    const drlDepthTxt = drlDepths.length
      ? (Math.min(...drlDepths) === Math.max(...drlDepths)
        ? ` @ ${Math.min(...drlDepths)}mm`
        : ` @ ${Math.max(...drlDepths)}..${Math.min(...drlDepths)}mm`)
      : (tm.drilling?.cut_depth_mm !== undefined ? ` @ ${tm.drilling.cut_depth_mm}mm` : '');
    const drlTxt = dc.length > 1
      ? `${dc.length} sizes (${dc.map(d => `${d.tool_dia_mm}mm`).join(', ')})${drlDepthTxt}`
      : (tm.drilling ? `${tm.drilling.name} (${tm.drilling.tool_dia_mm}mm)${drlDepthTxt}` : 'None');
    const roleTxt = (t) => {
      if (!t || !t.name) return '--';
      return t.adapted_from ? `${t.name} (Adapted)` : t.name;
    };
    const items = [
      { label: 'Iso', t: tm.isolation, txt: roleTxt(tm.isolation), col: 'var(--accent)' },
      { label: 'Clear', t: tm.clearing, txt: roleTxt(tm.clearing), col: 'var(--text-primary)' },
      { label: 'Mask', t: tm.mask_clear, txt: roleTxt(tm.mask_clear), col: 'var(--text-primary)' },
      { label: 'Drills', t: tm.drilling, txt: drlTxt, col: 'var(--ok-fg)' },
      { label: 'Cutout', t: tm.cutout, txt: roleTxt(tm.cutout), col: 'var(--text-primary)' },
    ];
    return `<div style="display:flex; flex-wrap:wrap; gap:6px; margin-top:4px;">${items.map(it => `
      <span title="${esc(it.t?.reason || '')}" style="display:inline-flex; align-items:center; gap:5px; padding:3px 6px; border-radius:6px; background:var(--bg-surface); border:1px solid var(--border-hairline);">
        ${it.t ? Icons.toolBitSvg(it.t, { size: 'mini' }) : ''}
        <span><strong style="color:${it.col};">${it.label}:</strong> ${esc(it.txt)}</span>
      </span>
    `).join('')}</div>`;
  },
};
