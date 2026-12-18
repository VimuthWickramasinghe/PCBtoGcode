/**
 * Real-Time HTML5 Canvas Gerber Inspect & Final Board Look Renderer
 * - Uses aligned transparent PyGerber raster layer PNGs (cached once on scan)
 * - Instantly re-colors Substrate (Solder Mask / Bare FR-4 Copper), Surface Finish pads,
 *   and Silkscreen in < 5ms without generating SVGs or server round-trips
 * - Supports Front / Back (mirrored X) views, hover/selection Z-priority layer elevation,
 *   interactive zoom/pan, and mm / inch unit HUD display
 */
const GerberCanvas = {
  WIDTH: 720,
  HEIGHT: 460,
  PAD: 24,

  MASK_COLORS: {
    none: '#c4b276',
    green: '#156c3e',
    matte_green: '#14532d',
    black: '#1c1e24',
    matte_black: '#16171b',
    red: '#991b1b',
    blue: '#1e40af',
    yellow: '#ca8a04',
    white: '#eceef1',
    purple: '#581c87',
  },

  FINISH_COLORS: {
    Bare_Copper: '#da802a',
    HASL: '#d4dce4',
    LeadFree_HASL: '#dfe7ef',
    ENIG: '#e8ba44',
  },

  SILK_COLORS: {
    none: null,
    white: '#f8fafc',
    black: '#1f2328',
  },

  _parseHexRgb(hex) {
    const clean = String(hex || '').trim().replace('#', '');
    if (clean.length !== 6) return null;
    const n = parseInt(clean, 16);
    if (Number.isNaN(n)) return null;
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  },

  _relLuminance(hex) {
    const rgb = this._parseHexRgb(hex);
    if (!rgb) return 0.1;
    const lin = rgb.map(v => {
      const c = v / 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
  },

  contrastRatio(hexA, hexB) {
    const l1 = this._relLuminance(hexA);
    const l2 = this._relLuminance(hexB);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  },

  resolveContrastSilkscreen(maskKey, maskHex, currentSilk = 'white', enabledSilkKeys = ['none', 'white', 'black']) {
    const mKey = String(maskKey || 'green').trim().toLowerCase();
    const cur = String(currentSilk || 'white').trim().toLowerCase();
    const avail = (enabledSilkKeys || []).map(k => String(k).toLowerCase());
    if (cur === 'none') return 'none';

    const hasWhite = avail.includes('white');
    const hasBlack = avail.includes('black');

    // Yellow and None/Bare FR-4 work well with either White or Black silkscreen
    if (mKey === 'yellow' || mKey.includes('yellow') || mKey === 'none') {
      if ((cur === 'white' || cur === 'black') && avail.includes(cur)) return cur;
      return hasWhite ? 'white' : (hasBlack ? 'black' : (avail[0] || cur));
    }

    const bgHex = maskHex || this.MASK_COLORS[mKey] || this.MASK_COLORS.green;
    const cWhite = this.contrastRatio(bgHex, '#f8fafc');
    const cBlack = this.contrastRatio(bgHex, '#1f2328');

    // Black mask -> force White silkscreen; White/bright mask -> force Black silkscreen
    const target = (mKey === 'white' || cBlack > cWhite) ? 'black' : 'white';
    if (avail.includes(target)) return target;
    return avail.find(k => k !== 'none') || cur;
  },

  isLowContrastCombo(maskKey, maskHex, silkKey, silkHex) {
    const mKey = String(maskKey || '').toLowerCase();
    const sKey = String(silkKey || '').toLowerCase();
    if (!sKey || sKey === 'none' || mKey === 'none' || mKey === 'yellow' || mKey.includes('yellow')) return false;
    const bg = maskHex || this.MASK_COLORS[mKey] || '#156c3e';
    const fg = silkHex || this.SILK_COLORS[sKey] || '#f8fafc';
    return this.contrastRatio(bg, fg) < 1.8;
  },

  INSPECT_COLORS: {
    copper_top: '#e11d48',
    copper_bottom: '#2563eb',
    mask_top: '#9333ea',
    mask_bottom: '#0d9488',
    silkscreen_top: '#f59e0b',
    silkscreen_bottom: '#10b981',
    outline: '#eab308',
    drills: '#06b6d4',
  },

  _imgCache: new Map(),
  _tintCache: new Map(),

  _loadImage(url, onReady) {
    if (!url) return null;
    const cached = this._imgCache.get(url);
    if (cached) {
      if (cached.ready) return cached.img;
      if (onReady && !cached.callbacks.includes(onReady)) cached.callbacks.push(onReady);
      return null;
    }
    const entry = { img: new Image(), ready: false, callbacks: onReady ? [onReady] : [] };
    entry.img.onload = () => {
      entry.ready = true;
      const cbs = entry.callbacks.splice(0, entry.callbacks.length);
      cbs.forEach(fn => { try { fn(); } catch (e) {} });
    };
    entry.img.src = url;
    this._imgCache.set(url, entry);
    return null;
  },

  _getTintedLayer(url, img, hexColor) {
    const key = `${url}|${hexColor}`;
    if (this._tintCache.has(key)) return this._tintCache.get(key);
    if (this._tintCache.size > 60) {
      const firstKey = this._tintCache.keys().next().value;
      this._tintCache.delete(firstKey);
    }
    const off = document.createElement('canvas');
    off.width = this.WIDTH;
    off.height = this.HEIGHT;
    const octx = off.getContext('2d');
    octx.clearRect(0, 0, this.WIDTH, this.HEIGHT);
    octx.drawImage(img, 0, 0, this.WIDTH, this.HEIGHT);
    octx.globalCompositeOperation = 'source-in';
    octx.fillStyle = hexColor;
    octx.fillRect(0, 0, this.WIDTH, this.HEIGHT);
    octx.globalCompositeOperation = 'source-over';
    this._tintCache.set(key, off);
    return off;
  },

  _prepareCanvas(canvas) {
    if (!canvas) return null;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = this.WIDTH * dpr;
    const targetH = this.HEIGHT * dpr;
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  },

  _boardGeometry(dimsMm, boardRectPx = null) {
    const wMm = Math.max(Number(dimsMm?.width) || 50, 10);
    const hMm = Math.max(Number(dimsMm?.height) || 50, 10);
    if (boardRectPx && Number(boardRectPx.w) > 4 && Number(boardRectPx.h) > 4) {
      const ox = Number(boardRectPx.x);
      const oy = Number(boardRectPx.y);
      const bw = Number(boardRectPx.w);
      const bh = Number(boardRectPx.h);
      const scale = Math.min(bw / wMm, bh / hMm);
      return { wMm, hMm, scale, bw, bh, ox, oy };
    }
    const scale = Math.min((this.WIDTH - this.PAD * 2) / wMm, (this.HEIGHT - this.PAD * 2) / hMm);
    const bw = wMm * scale;
    const bh = hMm * scale;
    const ox = (this.WIDTH - bw) / 2;
    const oy = (this.HEIGHT - bh) / 2;
    return { wMm, hMm, scale, bw, bh, ox, oy };
  },

  _formatDimText(dimsMm, units) {
    const wMm = Number(dimsMm?.width) || 0;
    const hMm = Number(dimsMm?.height) || 0;
    if (units === 'inch') {
      return `${(wMm / 25.4).toFixed(3)} x ${(hMm / 25.4).toFixed(3)} in`;
    }
    return `${wMm.toFixed(1)} x ${hMm.toFixed(1)} mm`;
  },

  _mixMaskTint(hex, rBoost = 38, gBoost = 48, bBoost = 30) {
    const clean = (hex || '#156c3e').replace('#', '');
    const n = parseInt(clean, 16);
    const r = Math.min(255, ((n >> 16) & 255) + rBoost);
    const g = Math.min(255, ((n >> 8) & 255) + gBoost);
    const b = Math.min(255, (n & 255) + bBoost);
    return `rgb(${r},${g},${b})`;
  },

  _roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.roundRect ? ctx.roundRect(x, y, w, h, r) : ctx.rect(x, y, w, h);
  },

  draw(canvas, opts, onImageReady) {
    const ctx = this._prepareCanvas(canvas);
    if (!ctx) return;

    const layers = opts.layers || [];
    const byKey = {};
    layers.forEach(l => {
      byKey[l.key] = { meta: l, img: this._loadImage(l.url, onImageReady) };
    });

    if (opts.mode === 'inspect') {
      this._drawInspect(ctx, byKey, opts);
    } else {
      this._drawFinalBoard(ctx, byKey, opts);
    }
  },

  _applyCamera(ctx, zoom, panX, panY, mirrorX) {
    ctx.save();
    ctx.translate(this.WIDTH / 2 + (panX || 0), this.HEIGHT / 2 + (panY || 0));
    ctx.scale((zoom || 1) * (mirrorX ? -1 : 1), zoom || 1);
    ctx.translate(-this.WIDTH / 2, -this.HEIGHT / 2);
  },

  _resolveMirrorX(opts) {
    if (opts && typeof opts.mirrorX === 'boolean') return opts.mirrorX;
    return (opts && opts.viewSide) === 'back';
  },

  _drawFinalBoard(ctx, byKey, opts) {
    const isDark = opts.themeMode === 'dark';
    const canvasBg = isDark ? '#1e2024' : '#f4f4f1';
    const holeFill = isDark ? '#141518' : '#e8e8e3';
    const maskKey = (opts.solderMask || 'green').toLowerCase();
    const silkKey = (opts.silkscreen || 'white').toLowerCase();
    const finishKey = opts.surfaceFinish || 'LeadFree_HASL';
    const side = opts.viewSide === 'back' ? 'back' : 'front';
    const mirrorX = this._resolveMirrorX(opts);

    ctx.fillStyle = canvasBg;
    ctx.fillRect(0, 0, this.WIDTH, this.HEIGHT);

    const geom = this._boardGeometry(opts.dimsMm, opts.boardRectPx);
    this._applyCamera(ctx, opts.zoom || 1, opts.panX || 0, opts.panY || 0, mirrorX);

    const maskHex = opts.maskHex || this.MASK_COLORS[maskKey] || this.MASK_COLORS.green;
    const isBare = maskKey === 'none';

    // Board substrate plate
    ctx.save();
    ctx.shadowColor = isDark ? 'rgba(0,0,0,0.45)' : 'rgba(15,23,42,0.14)';
    ctx.shadowBlur = 14;
    ctx.shadowOffsetY = 4;
    ctx.fillStyle = maskHex;
    this._roundRect(ctx, geom.ox - 4, geom.oy - 4, geom.bw + 8, geom.bh + 8, 6);
    ctx.fill();
    ctx.restore();

    ctx.strokeStyle = isDark ? '#cbd5e1' : '#37352f';
    ctx.lineWidth = 1.6;
    this._roundRect(ctx, geom.ox - 4, geom.oy - 4, geom.bw + 8, geom.bh + 8, 6);
    ctx.stroke();

    const cuKey = side === 'front' ? 'copper_top' : 'copper_bottom';
    const mkKey = side === 'front' ? 'mask_top' : 'mask_bottom';
    const skKey = side === 'front' ? 'silkscreen_top' : 'silkscreen_bottom';

    // 1. Copper layer
    if (byKey[cuKey]?.img) {
      const cuColor = isBare ? '#da802a' : this._mixMaskTint(maskHex);
      ctx.globalAlpha = isBare ? 0.96 : 0.56;
      ctx.drawImage(this._getTintedLayer(byKey[cuKey].meta.url, byKey[cuKey].img, cuColor), 0, 0);
      ctx.globalAlpha = 1.0;
    }

    // 2. Exposed Pads / Surface Finish (when solder mask is enabled)
    if (!isBare && byKey[mkKey]?.img) {
      const padColor = opts.finishHex || this.FINISH_COLORS[finishKey] || this.FINISH_COLORS.LeadFree_HASL;
      ctx.globalAlpha = 0.96;
      ctx.drawImage(this._getTintedLayer(byKey[mkKey].meta.url, byKey[mkKey].img, padColor), 0, 0);
      ctx.globalAlpha = 1.0;
    }

    // 3. Silkscreen Legend
    if (silkKey !== 'none' && byKey[skKey]?.img) {
      const inkColor = opts.silkHex || this.SILK_COLORS[silkKey] || (maskKey === 'white' ? '#1f2328' : '#f8fafc');
      ctx.globalAlpha = 0.96;
      ctx.drawImage(this._getTintedLayer(byKey[skKey].meta.url, byKey[skKey].img, inkColor), 0, 0);
      ctx.globalAlpha = 1.0;
    }

    // 4. Edge.Cuts outline
    if (byKey.outline?.img) {
      const edgeColor = isDark ? '#e2e8f0' : '#37352f';
      ctx.drawImage(this._getTintedLayer(byKey.outline.meta.url, byKey.outline.img, edgeColor), 0, 0);
    }

    // 5. Drilled Holes
    if (byKey.drills?.img) {
      ctx.drawImage(this._getTintedLayer(byKey.drills.meta.url, byKey.drills.img, holeFill), 0, 0);
    }

    ctx.restore();

    // Screen-space HUD Pills (Side + Units)
    const sideText = side === 'back' ? 'BACK SIDE (Flipped X)' : 'FRONT SIDE (Top)';
    this._drawHudPill(ctx, 12, 12, sideText, isDark ? 'rgba(15,23,42,0.82)' : 'rgba(255,255,255,0.88)', isDark ? '#e2e8f0' : '#1f2328');
    const dimLabel = `${this._formatDimText(opts.dimsMm, opts.units)}  [${(opts.units || 'mm').toUpperCase()}]`;
    this._drawHudPill(ctx, 12, this.HEIGHT - 32, dimLabel, isDark ? 'rgba(15,23,42,0.82)' : 'rgba(255,255,255,0.88)', isDark ? '#e2e8f0' : '#1f2328');
  },

  _drawInspect(ctx, byKey, opts) {
    const side = opts.viewSide === 'back' ? 'back' : (opts.viewSide === 'all' ? 'all' : 'front');
    const mirrorX = this._resolveMirrorX(opts);

    // Technical dark CAM backdrop + fine grid
    ctx.fillStyle = '#111318';
    ctx.fillRect(0, 0, this.WIDTH, this.HEIGHT);

    const geom = this._boardGeometry(opts.dimsMm, opts.boardRectPx);

    ctx.strokeStyle = 'rgba(148, 163, 184, 0.08)';
    ctx.lineWidth = 1;
    const gridPx = Math.max(18, (opts.units === 'inch' ? 12.7 : 10) * geom.scale * (opts.zoom || 1));
    for (let x = ((this.WIDTH / 2 + (opts.panX || 0)) % gridPx); x < this.WIDTH; x += gridPx) {
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, this.HEIGHT); ctx.stroke();
    }
    for (let y = ((this.HEIGHT / 2 + (opts.panY || 0)) % gridPx); y < this.HEIGHT; y += gridPx) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(this.WIDTH, y); ctx.stroke();
    }

    this._applyCamera(ctx, opts.zoom || 1, opts.panX || 0, opts.panY || 0, mirrorX);

    // Base Z-order adapts automatically between Front vs Back inspection
    const baseOrder = side === 'back'
      ? ['copper_top', 'mask_top', 'silkscreen_top', 'copper_bottom', 'mask_bottom', 'silkscreen_bottom', 'outline', 'drills']
      : ['copper_bottom', 'mask_bottom', 'silkscreen_bottom', 'copper_top', 'mask_top', 'silkscreen_top', 'outline', 'drills'];

    const visible = opts.visibleLayers || new Set(baseOrder);
    const focusKey = opts.hoveredLayer || opts.selectedLayer || null;
    const isVisibleForSide = key => {
      if (!visible.has(key)) return false;
      if (side === 'front' && key.endsWith('_bottom') && !opts.includeOppositeSide) return false;
      if (side === 'back' && key.endsWith('_top') && !opts.includeOppositeSide) return false;
      return true;
    };

    // Draw background / non-focused layers first
    baseOrder.forEach(key => {
      if (key === focusKey) return;
      if (!isVisibleForSide(key)) return;
      const item = byKey[key];
      if (!item?.img) return;
      const color = this.INSPECT_COLORS[key] || item.meta.color || '#cbd5e1';
      ctx.globalAlpha = focusKey ? 0.24 : 0.86;
      ctx.drawImage(this._getTintedLayer(item.meta.url, item.img, color), 0, 0);
    });

    // Bring hovered or selected layer strictly ABOVE all other layers
    if (focusKey && byKey[focusKey]?.img) {
      const item = byKey[focusKey];
      const color = this.INSPECT_COLORS[focusKey] || item.meta.color || '#ffffff';
      ctx.globalAlpha = 1.0;
      ctx.drawImage(this._getTintedLayer(item.meta.url, item.img, color), 0, 0);
    }
    ctx.globalAlpha = 1.0;
    ctx.restore();

    // Screen-space Inspection HUD
    const sideLabel = side === 'back'
      ? (mirrorX ? 'BACK VIEW (Mirrored X)' : 'BACK VIEW (Unmirrored)')
      : (side === 'front'
        ? (mirrorX ? 'FRONT VIEW (Mirrored X)' : 'FRONT VIEW (Top)')
        : (mirrorX ? 'ALL LAYERS (Mirrored X)' : 'ALL LAYERS'));
    this._drawHudPill(ctx, 12, 12, sideLabel, 'rgba(15,23,42,0.88)', '#e2e8f0');

    if (focusKey && byKey[focusKey]?.meta) {
      const fMeta = byKey[focusKey].meta;
      const tagText = `${opts.hoveredLayer ? 'Hover' : 'Pinned'} Above: ${fMeta.label}`;
      this._drawHudPill(ctx, 12, 42, tagText, 'rgba(30,41,59,0.92)', this.INSPECT_COLORS[focusKey] || '#f8fafc');
    }

    const uText = this._formatDimText(opts.dimsMm, opts.units) + `  |  Units: ${(opts.units || 'mm').toUpperCase()}`;
    this._drawHudPill(ctx, 12, this.HEIGHT - 32, uText, 'rgba(15,23,42,0.88)', '#cbd5e1');

    if (opts.cursorMm) {
      const { xMm, yMm } = opts.cursorMm;
      const coordTxt = opts.units === 'inch'
        ? `X ${(xMm / 25.4).toFixed(3)} in  Y ${(yMm / 25.4).toFixed(3)} in`
        : `X ${xMm.toFixed(2)} mm  Y ${yMm.toFixed(2)} mm`;
      this._drawHudPill(ctx, this.WIDTH - 205, this.HEIGHT - 32, coordTxt, 'rgba(15,23,42,0.88)', '#38bdf8');
    }
  },

  screenToBoardMm(canvas, clientX, clientY, opts) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const cx = ((clientX - rect.left) / rect.width) * this.WIDTH;
    const cy = ((clientY - rect.top) / rect.height) * this.HEIGHT;

    const zoom = opts.zoom || 1;
    const mirrorX = this._resolveMirrorX(opts);
    const worldX = ((cx - this.WIDTH / 2 - (opts.panX || 0)) / (zoom * (mirrorX ? -1 : 1))) + this.WIDTH / 2;
    const worldY = ((cy - this.HEIGHT / 2 - (opts.panY || 0)) / zoom) + this.HEIGHT / 2;

    const geom = this._boardGeometry(opts.dimsMm, opts.boardRectPx);
    const xMm = (worldX - geom.ox) / geom.scale;
    const yMm = geom.hMm - (worldY - geom.oy) / geom.scale;
    return { xMm, yMm };
  },

  _drawHudPill(ctx, x, y, text, bg, fg) {
    ctx.save();
    ctx.font = '600 11px ui-monospace, SFMono-Regular, Menlo, monospace';
    const tw = ctx.measureText(text).width;
    ctx.fillStyle = bg;
    this._roundRect(ctx, x, y, tw + 16, 22, 5);
    ctx.fill();
    ctx.strokeStyle = 'rgba(148,163,184,0.28)';
    ctx.lineWidth = 1;
    this._roundRect(ctx, x, y, tw + 16, 22, 5);
    ctx.stroke();
    ctx.fillStyle = fg;
    ctx.fillText(text, x + 8, y + 14.5);
    ctx.restore();
  },
};
