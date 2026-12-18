"""
Job Creation & Multi-Sheet G-Code Bucket Generation Service.
Converts selected Verified Orders into a Manufacturing Job containing 1 or more
A4 Sheets, generates full G-code + SVG + CAM Dashboard packages via
gcode_paralel_manufacture.py into storage/buckets/gcode_packages/<job_id>/,
and removes the legacy Checklist tab while keeping Gerber Inspection.
"""
import os
import re
import sys
import json
import time
import shutil
import subprocess
from typing import Dict, Any, List, Optional, Tuple

from app.config import BASE_DIR
from app.services.machine_kinematics import estimate_job_time
from app.services.quotation_service import QuotationService


class JobPanelizerService:
    @staticmethod
    def _build_project_metadata(order: Dict[str, Any], order_id: str) -> Dict[str, Any]:
        pcb_info = order.get("pcb_info", {})
        phys = order.get("physical_specs", {})
        vis = order.get("visual_specs", {})
        files = order.get("pcb_files", {})
        layers_in = files.get("layers", {})
        drills_in = files.get("drills", {})

        def _layer_entry(key: str, role: str):
            ent = layers_in.get(key) or {}
            fn = ent.get("file")
            return {"file": fn, "type": "gerber", "role": role, "present": bool(fn)}

        drills_out = {}
        for dk, dv in drills_in.items():
            if isinstance(dv, dict) and dv.get("file"):
                drills_out[dk] = {
                    "file": dv["file"],
                    "type": "excellon",
                    "plated": bool(dv.get("plated", True)),
                    "present": True,
                }

        qty = int(pcb_info.get("batch", {}).get("quantity", 1))
        pcb_id = pcb_info.get("pcb_id", order_id)
        dims = phys.get("dimensions_mm", {"width": 50.0, "height": 50.0})
        sm_color = vis.get("solder_mask_color", "green")
        if sm_color == "none":
            sm_color = "green"
        silk_color = vis.get("silkscreen_color", "white")

        return {
            "$schema_version": "1.0.0",
            "pcb_info": {
                "pcb_id": pcb_id,
                "project_name": order.get("project_name", pcb_id),
                "revision": "v1.0",
                "ecad_software": pcb_info.get("tool_used", "KiCad"),
                "batch": {
                    "quantity": qty,
                    "unit_id_format": "{pcb_id}-{index:03d}",
                    "pcb_unit_ids": [f"{pcb_id}-{i + 1:03d}" for i in range(qty)],
                },
            },
            "physical_specs": {
                "dimensions_mm": {
                    "width": float(dims.get("width", 50.0)),
                    "height": float(dims.get("height", 50.0)),
                    "thickness": float(phys.get("thickness_mm", 1.6)),
                },
                "auto_dims": bool(phys.get("auto_dims", True)),
                "shape": "rectangular",
                "layer_count": int(phys.get("layer_count", 2)),
            },
            "visual_specs": {
                "solder_mask": {"top_color": sm_color, "bottom_color": sm_color},
                "silkscreen": {"top_color": silk_color, "bottom_color": silk_color},
            },
            "pcb_files": {
                "local_dir": "./",
                "layers": {
                    "outline": _layer_entry("outline", "edge_cuts"),
                    "copper_top": _layer_entry("copper_top", "f_cu"),
                    "copper_bottom": _layer_entry("copper_bottom", "b_cu"),
                    "mask_top": _layer_entry("mask_top", "f_mask"),
                    "mask_bottom": _layer_entry("mask_bottom", "b_mask"),
                    "silkscreen_top": _layer_entry("silkscreen_top", "f_silkscreen"),
                    "silkscreen_bottom": _layer_entry("silkscreen_bottom", "b_silkscreen"),
                },
                "drills": drills_out,
            },
        }

    @staticmethod
    def _patch_job_dashboard_html(html_path: str, job_id: str):
        """Adapt generated gcode_paralel_manufacture.py dashboard for bucket serving & Job Race-Line sync."""
        if not os.path.isfile(html_path):
            return
        with open(html_path, "r", encoding="utf-8", errors="replace") as f:
            html = f.read()

        # 1. Rewrite relative SVG/G-code paths to bucket routes cleanly (avoid leading double slash '//bucket/...')
        html = html.replace("../manufacture_svg/", f"/bucket/job/{job_id}/svg/")
        html = html.replace("../manufacture_gcode/", f"/bucket/job/{job_id}/gcode/")
        html = html.replace("./manufacture_svg/", f"/bucket/job/{job_id}/svg/")
        html = html.replace("./manufacture_gcode/", f"/bucket/job/{job_id}/gcode/")
        html = html.replace("/manufacture_svg/", f"/bucket/job/{job_id}/svg/")
        html = html.replace("/manufacture_gcode/", f"/bucket/job/{job_id}/gcode/")
        html = html.replace("manufacture_svg/", f"/bucket/job/{job_id}/svg/")
        html = html.replace("manufacture_gcode/", f"/bucket/job/{job_id}/gcode/")

        # 2. Remove Checklist tab button & Checklist section completely (per problems.md)
        html = re.sub(
            r'<button[^>]*data-tab="section-checklist"[^>]*>.*?</button>',
            "",
            html,
            flags=re.DOTALL,
        )
        html = re.sub(
            r'<!--\s*TAB 6:\s*CHECKLIST\s*-->.*?(?=<!--\s*TAB 7:)',
            "",
            html,
            flags=re.DOTALL,
        )

        # 3. Inject Job-scoped Dispatch <-> Race-Line sync & multi-machine parent bridge hook
        hook_script = f"""
<script>
(function() {{
  const JOB_ID = {json.dumps(job_id)};
  window.CAM_JOB_ID = JOB_ID;
  async function syncInitialDone() {{
    try {{
      const res = await fetch('/api/jobs/' + encodeURIComponent(JOB_ID));
      const data = await res.json();
      const job = data.job;
      if (!job) return;
      if (job.assigned_machine_id && !window.JOB_ASSIGNED_MACHINE_ID) {{
        window.JOB_ASSIGNED_MACHINE_ID = job.assigned_machine_id;
      }}
      dispatchDoneSet.clear();
      (job.sheets || []).forEach(sh => {{
        (sh.operations || []).forEach(op => {{
          if (op.completed && op.gcode_file) dispatchDoneSet.add(op.gcode_file);
        }});
      }});
      if (typeof renderFluidNCDispatcher === 'function') renderFluidNCDispatcher();
    }} catch (e) {{}}
  }}
  const origToggle = window.toggleDispatchDone;
  window.toggleDispatchDone = async function(gcodeFile, checked) {{
    if (typeof origToggle === 'function') origToggle(gcodeFile, checked);
    try {{
      await fetch('/api/jobs/toggle_op', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ job_id: JOB_ID, gcode_file: gcodeFile, completed: !!checked }})
      }});
      if (window.parent && window.parent !== window) {{
        window.parent.postMessage({{ type: 'job_progress_updated', job_id: JOB_ID }}, '*');
      }}
    }} catch (e) {{}}
  }};
  const origSetAll = window.setAllDispatchDone;
  window.setAllDispatchDone = async function(checked) {{
    const files = (typeof origSetAll === 'function') ? origSetAll(checked) : [];
    if (!files || !files.length) return files;
    try {{
      await fetch('/api/jobs/toggle_op', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ job_id: JOB_ID, gcode_files: files, completed: !!checked }})
      }});
      if (window.parent && window.parent !== window) {{
        window.parent.postMessage({{ type: 'job_progress_updated', job_id: JOB_ID }}, '*');
      }}
    }} catch (e) {{}}
    return files;
  }};
  window.addEventListener('DOMContentLoaded', syncInitialDone);
}})();
</script>
"""
        html = html.replace("</body>", hook_script + "\n</body>")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html)

    @staticmethod
    def ensure_dispatch_bulk_controls(html_path: str, job_id: str):
        """Upgrade any existing Job dashboard HTML in-place with Tick/Untick & Multi-Machine selector."""
        if not html_path or not os.path.isfile(html_path):
            return
        try:
            with open(html_path, "r", encoding="utf-8", errors="replace") as f:
                html = f.read()
            has_bulk = "btn-dispatch-tick-all" in html and "gcode_files: files" in html
            has_legacy_machine_shim = ('id="cnc-machine-select"' in html) or ("cam-legacy-machine-upgrade" in html)
            has_hm_dispatch = ('id="dispatch-heightmap-modal"' in html) or ("cam_heightmap_upgrade.js" in html)
            if has_bulk and has_legacy_machine_shim and has_hm_dispatch:
                return
            changed = False
            if "btn-dispatch-tick-all" not in html and 'id="dispatch-done-badge"' in html:
                bulk_btns = (
                    '<div class="inline-flex items-center gap-1" role="group" aria-label="Dispatch Bulk Selection">'
                    '<button type="button" id="btn-dispatch-tick-all" onclick="setAllDispatchDone(true)" '
                    'class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-600/20 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-emerald-500/35 font-mono text-[11px] font-semibold transition cursor-pointer" '
                    'data-tip="Tick all G-code steps in the current view"><span>Tick All</span></button>'
                    '<button type="button" id="btn-dispatch-untick-all" onclick="setAllDispatchDone(false)" '
                    'class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-800/90 hover:bg-rose-600 text-slate-300 hover:text-white border border-slate-700/80 hover:border-rose-500/40 font-mono text-[11px] font-semibold transition cursor-pointer" '
                    'data-tip="Untick all G-code steps in the current view"><span>Untick All</span></button>'
                    '</div>'
                )
                html = re.sub(
                    r'(<span[^>]*id="dispatch-done-badge"[^>]*>.*?</span>)',
                    r'\1' + bulk_btns,
                    html,
                    count=1,
                    flags=re.DOTALL,
                )
                changed = True
            if "gcode_files: files" not in html and "</body>" in html:
                extra_script = f"""
<script>
(function() {{
  const JOB_ID = {json.dumps(job_id)};
  window.setAllDispatchDone = async function(checked) {{
    if (typeof getFilteredDispatcherOps !== 'function') return [];
    const ops = getFilteredDispatcherOps();
    const files = ops.map(op => op.gcode_file).filter(Boolean);
    if (!files.length) return files;
    files.forEach(gf => {{ if (checked) dispatchDoneSet.add(gf); else dispatchDoneSet.delete(gf); }});
    try {{ localStorage.setItem('pcb_dispatch_done', JSON.stringify([...dispatchDoneSet])); }} catch (e) {{}}
    if (typeof renderFluidNCDispatcher === 'function') renderFluidNCDispatcher();
    if (typeof syncLiveDoneButton === 'function') syncLiveDoneButton();
    try {{
      await fetch('/api/jobs/toggle_op', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ job_id: JOB_ID, gcode_files: files, completed: !!checked }})
      }});
      if (window.parent && window.parent !== window) {{
        window.parent.postMessage({{ type: 'job_progress_updated', job_id: JOB_ID }}, '*');
      }}
    }} catch (e) {{}}
    return files;
  }};
}})();
</script>
"""
                html = html.replace("</body>", extra_script + "\n</body>")
                changed = True

            if 'id="cnc-machine-select"' not in html and "cam-legacy-machine-upgrade" not in html and "</body>" in html:
                machine_upgrade_script = f"""
<script id="cam-legacy-machine-upgrade">
(function() {{
  const JOB_ID = {json.dumps(job_id)};
  window.CAM_JOB_ID = JOB_ID;
  let _machines = [];
  let _activeMid = '';
  let _activeProf = null;

  const origFetch = window.fetch.bind(window);
  window.fetch = function(input, init) {{
    try {{
      const u = typeof input === 'string' ? input : (input && input.url) || '';
      if (u.includes('/api/fluidnc_') || u.includes('/api/cnc_') || u.includes('/api/send_existing_gcode') || u.includes('/api/macros_run') || u.includes('/api/heightmap') || u.includes('/api/gcode/') || u.includes('/api/board_alignment_probe')) {{
        if (_activeMid) {{
          const urlObj = new URL(u, window.location.origin);
          if (!urlObj.searchParams.get('machine_id')) urlObj.searchParams.set('machine_id', _activeMid);
          if (_activeProf && _activeProf.host) urlObj.searchParams.set('ip', _activeProf.host);
          if (typeof input === 'string') input = urlObj.pathname + urlObj.search;
          if (init && typeof init.body === 'string' && init.body.trim().startsWith('{{')) {{
            const parsed = JSON.parse(init.body);
            parsed.machine_id = _activeMid;
            if (_activeProf && _activeProf.host) parsed.ip = _activeProf.host;
            init = Object.assign({{}}, init, {{ body: JSON.stringify(parsed) }});
          }}
        }}
      }}
    }} catch (e) {{}}
    return origFetch(input, init);
  }};

  const OrigES = window.EventSource;
  if (OrigES) {{
    window.EventSource = function(url, cfg) {{
      try {{
        if (String(url).includes('/api/fluidnc_events') && _activeMid) {{
          const u = new URL(url, window.location.origin);
          u.searchParams.set('machine_id', _activeMid);
          url = u.pathname + u.search;
        }}
      }} catch (e) {{}}
      return new OrigES(url, cfg);
    }};
  }}

  function ensureMachineBar() {{
    const ipWrap = document.getElementById('cnc-ip-wrap') || document.getElementById('fluidnc-ip-input')?.parentElement;
    if (!ipWrap || document.getElementById('cnc-machine-select')) return;
    const box = document.createElement('div');
    box.className = 'flex items-center gap-1.5 bg-slate-900/90 border border-amber-500/35 rounded-lg px-2 py-1';
    box.setAttribute('data-tip', 'Select target CNC Machine Profile');
    box.innerHTML = '<span class="text-amber-400/90 font-mono text-[11px]">MACHINE</span>' +
      '<select id="cnc-machine-select" class="bg-transparent text-amber-200 font-mono text-xs font-semibold focus:outline-none max-w-[220px] cursor-pointer"></select>';
    ipWrap.parentElement.insertBefore(box, ipWrap);
    document.getElementById('cnc-machine-select').addEventListener('change', e => selectMachine(e.target.value, true));
  }}

  function applyMachine(prof, persist) {{
    if (!prof) return;
    _activeProf = prof;
    _activeMid = prof.machine_id || prof._id || '';
    const ip = prof.host || '192.168.8.109';
    if (typeof window.fluidncTargetIp !== 'undefined') window.fluidncTargetIp = ip;
    try {{ fluidncTargetIp = ip; }} catch (e) {{}}
    const inp = document.getElementById('fluidnc-ip-input');
    if (inp) inp.value = ip;
    const protoHost = prof.firmware === 'klipper' ? (ip + ':' + (prof.net_port || 7125)) : ip;
    document.querySelectorAll('a[href*="192.168.8.109"], a[data-cam-hdr-link="1"], #fluidnc-open-link, #fluidnc-frame-external-link').forEach(a => {{
      a.setAttribute('data-cam-hdr-link', '1');
      a.href = 'http://' + protoHost;
      const lbl = a.querySelector('span.font-mono');
      if (lbl) lbl.innerText = prof.transport === 'usb' ? (prof.name + ' · USB') : protoHost;
    }});
    const ipLbl = document.getElementById('fluidnc-embedded-ip-label');
    if (ipLbl) ipLbl.innerText = protoHost;
    const trSel = document.getElementById('cnc-transport-select');
    if (trSel && prof.transport) trSel.value = prof.transport;
    if (typeof window.initBridgeEventStream === 'function') window.initBridgeEventStream();
    if (typeof window.testFluidNCConnection === 'function') window.testFluidNCConnection();
    if (persist) {{
      origFetch('/api/jobs/assign_machine', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ job_id: JOB_ID, machine_id: _activeMid }}),
      }}).catch(() => {{}});
      if (window.parent && window.parent !== window) {{
        window.parent.postMessage({{ type: 'job_machine_changed', job_id: JOB_ID, machine_id: _activeMid }}, '*');
      }}
    }}
  }}

  function selectMachine(mid, persist) {{
    const prof = _machines.find(m => (m.machine_id || m._id) === mid) || _machines[0];
    if (!prof) return;
    const sel = document.getElementById('cnc-machine-select');
    if (sel) sel.value = prof.machine_id || prof._id;
    applyMachine(prof, persist);
  }}

  window.addEventListener('message', ev => {{
    if (ev.data && ev.data.type === 'select_machine' && ev.data.machine_id) {{
      selectMachine(ev.data.machine_id, false);
    }}
  }});

  window.addEventListener('DOMContentLoaded', async () => {{
    ensureMachineBar();
    try {{
      const [mRes, jRes] = await Promise.all([origFetch('/api/machines?probe=0'), origFetch('/api/jobs/' + encodeURIComponent(JOB_ID))]);
      const mData = mRes.ok ? await mRes.json() : {{}};
      const jData = jRes.ok ? await jRes.json() : {{}};
      _machines = mData.machines || [];
      const params = new URLSearchParams(window.location.search);
      const urlMid = (params.get('machine_id') || '').trim();
      const jobMid = jData.job?.assigned_machine_id || '';
      const defMid = urlMid || jobMid || mData.default_machine_id || (_machines[0] && _machines[0].machine_id) || '';
      const sel = document.getElementById('cnc-machine-select');
      if (sel && _machines.length) {{
        sel.innerHTML = _machines.map(m => {{
          const mid = m.machine_id || m._id;
          const ep = m.transport === 'usb' ? (m.serial_port || 'USB') : (m.host || '');
          return '<option value="' + mid + '" class="bg-slate-950 text-slate-100">' + m.name + ' (' + (m.firmware || '').toUpperCase() + ' · ' + ep + ')</option>';
        }}).join('');
        selectMachine(defMid, false);
      }}
    }} catch (e) {{}}
  }});
}})();
</script>
"""
                html = html.replace("</body>", machine_upgrade_script + "\n</body>")
                changed = True
            if 'id="dispatch-heightmap-modal"' not in html and "cam_heightmap_upgrade.js" not in html and "</body>" in html:
                html = html.replace("</body>", '<script src="/static/js/cam_heightmap_upgrade.js"></script>\n</body>')
                changed = True

            if changed:
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(html)
        except Exception:
            pass

    @staticmethod
    def _auto_level_job_bucket(
        job_id: str,
        gcode_dir: str,
        guides_dir: str,
        bucket_fs,
        machine_profile: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Purge stale leveled G-codes after slicing and re-level millable files if enabled."""
        removed = bucket_fs.clear_leveled_gcodes(job_id)
        if not os.path.isdir(gcode_dir):
            return 0
        try:
            from app.services.cnc_bridge import get_pipeline_module
            mod = get_pipeline_module()
            ui_cfg = mod.load_ui_config() if hasattr(mod, "load_ui_config") else {}
            if not ui_cfg.get("enable_heightmap_leveling", True):
                return 0
            mid = str((machine_profile or {}).get("machine_id") or (machine_profile or {}).get("_id") or "").strip() or None
            hm = bucket_fs.get_heightmap(machine_id=mid, job_id=job_id)
            if not hm and hasattr(mod, "load_saved_heightmap"):
                hm = mod.load_saved_heightmap()
            if not isinstance(hm, dict) or not (hm.get("points") or hm.get("z_grid")):
                return 0

            # Keep job guides/bed_heightmap.json aligned with the active machine heightmap used
            if guides_dir and os.path.isdir(guides_dir):
                try:
                    with open(os.path.join(guides_dir, "bed_heightmap.json"), "w", encoding="utf-8") as hf:
                        json.dump(hm, hf, indent=2)
                except Exception:
                    pass

            hm_id = str(hm.get("heightmap_id") or "").strip()
            hm_scanned = str(hm.get("scanned_at") or "").strip()
            hm_datum = str(hm.get("datum_mode") or "mean").strip()
            hm_mid = str(hm.get("machine_id") or mid or "").strip()
            al = mod.load_board_alignment() if hasattr(mod, "load_board_alignment") else None
            leveled_count = 0
            for fn in sorted(os.listdir(gcode_dir)):
                if not fn.lower().endswith(".gcode"):
                    continue
                fp = os.path.join(gcode_dir, fn)
                if not os.path.isfile(fp):
                    continue
                if hasattr(mod, "should_skip_heightmap_for_file") and mod.should_skip_heightmap_for_file(fn, is_macro=False):
                    continue
                with open(fp, "r", encoding="utf-8", errors="replace") as gf:
                    flat_txt = gf.read()
                res = mod.transform_gcode_with_heightmap(
                    flat_txt, hm, alignment_data=al, source_filename=fn, segment_len_mm=2.0
                )
                stats = res.get("stats") or {}
                if res.get("applied"):
                    bucket_fs.save_leveled_gcode(
                        job_id,
                        fn,
                        res["gcode"],
                        meta={
                            **stats,
                            "heightmap_id": hm_id,
                            "heightmap_scanned_at": hm_scanned,
                            "datum_mode": hm_datum,
                            "machine_id": hm_mid,
                            "source_sha256": stats.get("source_sha256") or bucket_fs.compute_text_sha256(flat_txt),
                            "stats": stats,
                        },
                    )
                    leveled_count += 1
            if leveled_count or removed:
                print(f"[AUTO-LEVEL] {job_id}: cleared {removed} stale file(s), leveled {leveled_count} file(s) using {hm_id or 'saved_heightmap'}")
            return leveled_count
        except Exception as exc:
            print(f"[AUTO-LEVEL WARN] {job_id}: skipped auto-leveling ({exc})")
            return 0

    @staticmethod
    def create_job_and_generate(
        job_id: str,
        orders: List[Dict[str, Any]],
        bucket_fs,
        currency_code: str = "LKR",
        machine_hourly_rate: float = 4500.0,
        raw_a4_material_cost: float = 1500.0,
        tool_change_fee: float = 150.0,
        hole_wear_fee: float = 2.0,
        machine_profile: Optional[Dict[str, Any]] = None,
        tool_config_override: Optional[Dict[str, Any]] = None,
        process_plan: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        job_dir = bucket_fs.create_job_package_dir(job_id)
        staging_dir = os.path.join(job_dir, "_staging")
        os.makedirs(staging_dir, exist_ok=True)

        pcb_to_order: Dict[str, str] = {}
        order_ids: List[str] = []
        proj_folders: List[str] = []

        for ord_doc in orders:
            oid = ord_doc["_id"]
            order_ids.append(oid)
            pcb_id = ord_doc.get("pcb_info", {}).get("pcb_id", oid)
            pcb_to_order[pcb_id] = oid
            proj_folders.append(oid)

            src_dir = bucket_fs.create_order_folder(oid)
            dst_dir = os.path.join(staging_dir, oid)
            os.makedirs(dst_dir, exist_ok=True)
            for root, _, files in os.walk(src_dir):
                for fn in files:
                    shutil.copy2(os.path.join(root, fn), os.path.join(dst_dir, fn))

            meta = JobPanelizerService._build_project_metadata(ord_doc, oid)
            with open(os.path.join(dst_dir, "project_metadata.json"), "w", encoding="utf-8") as mf:
                json.dump(meta, mf, indent=2)

        # Load base manufacture_config.json if available
        base_cfg_p = os.path.join(BASE_DIR, "manufacture_config.json")
        if os.path.isfile(base_cfg_p):
            with open(base_cfg_p, "r", encoding="utf-8") as cf:
                cfg = json.load(cf)
        else:
            cfg = {"copper_sheet": {"sheet_width_mm": 206.0, "sheet_height_mm": 300.0}, "cnc_limits": {"y_split_threshold_mm": 165.0}}

        gcode_dir = os.path.join(job_dir, "gcode")
        svg_dir = os.path.join(job_dir, "svg")
        guides_dir = os.path.join(job_dir, "guides")
        meta_out_p = os.path.join(job_dir, "manufacture_metadata.json")

        cfg["selected_projects"] = proj_folders
        if isinstance(machine_profile, dict):
            wa = machine_profile.get("work_area") or {}
            zp = machine_profile.get("z_probe") or {}
            limits = cfg.setdefault("cnc_limits", {})
            for k in (
                "bed_travel_x_mm", "bed_travel_y_mm", "bed_milling_x_mm", "bed_milling_y_mm",
                "y_split_threshold_mm", "safe_z_mm", "spindle_max_rpm",
                "max_drill_depth_mm", "drill_overcut_mm",
            ):
                if wa.get(k) is not None:
                    limits[k] = float(wa[k])
            if zp:
                zsw = cfg.setdefault("guides_and_fixturing", {}).setdefault("z_probe_limit_switch", {})
                if "enabled" in zp:
                    zsw["enabled"] = bool(zp["enabled"])
                if zp.get("x_mm") is not None:
                    zsw["x_mm"] = float(zp["x_mm"])
                if zp.get("y_mm") is not None:
                    zsw["y_mm"] = float(zp["y_mm"])
                if zp.get("switch_height_mm") is not None:
                    zsw["switch_height_mm"] = float(zp["switch_height_mm"])
            cfg["machine_profile"] = {
                "machine_id": machine_profile.get("machine_id") or machine_profile.get("_id"),
                "name": machine_profile.get("name", ""),
                "firmware": machine_profile.get("firmware", "fluidnc"),
                "transport": machine_profile.get("transport", "auto"),
                "host": machine_profile.get("host", "192.168.8.109"),
                "net_port": int(machine_profile.get("net_port") or 80),
                "serial_port": machine_profile.get("serial_port", "auto"),
                "baudrate": int(machine_profile.get("baudrate") or 115200),
                "work_area": wa,
                "z_probe": zp,
                "kinematics": machine_profile.get("kinematics") or {},
            }
        if isinstance(process_plan, dict):
            cfg["process_plan"] = {
                "plan_id": process_plan.get("plan_id") or process_plan.get("_id"),
                "name": process_plan.get("name", ""),
                "stages": process_plan.get("stages") or [],
                "header_gcode": process_plan.get("header_gcode", ""),
                "footer_gcode": process_plan.get("footer_gcode", ""),
                "insert_m0_between_stages": bool(process_plan.get("insert_m0_between_stages", False)),
            }

        # Synchronize breakaway mode, cutter diameter, clearing mode & cutout depth with assigned machine tools
        if isinstance(tool_config_override, dict):
            tag_strip = cfg.setdefault("pcb_tag_strip", {})
            cut_sec = tool_config_override.get("cutout") or {}
            sm_sec = tool_config_override.get("slot_milling") or {}
            caps = tool_config_override.get("capabilities") or {}
            rec_mode = str(tool_config_override.get("recommended_breakaway_mode") or "").strip()
            if rec_mode == "v_bit_only" or caps.get("v_bit_only_cutout"):
                tag_strip["breakaway_mode"] = "v_bit_only"
            if caps.get("v_bit_only_clearing"):
                cfg.setdefault("copper_clearing", {})["hybrid_bulk_clear"] = False
            eff_mill_dia = cut_sec.get("tool_dia") or sm_sec.get("tool_dia")
            if eff_mill_dia:
                tag_strip["milling_tool_dia_mm"] = float(eff_mill_dia)
            if cut_sec.get("cutout_depth") is not None:
                try:
                    c_depth = float(cut_sec["cutout_depth"])
                    if c_depth < 0:
                        scaled_half = max(-3.5, min(-0.25, round(c_depth * (0.85 / 1.8), 3)))
                        tag_strip["milling_cut_depth_per_side_mm"] = scaled_half
                except (TypeError, ValueError):
                    pass
            if isinstance(tool_config_override.get("tool_meta"), dict):
                drl_meta = tool_config_override["tool_meta"].get("drilling") or {}
                if drl_meta.get("tool_dia_mm"):
                    tag_strip.setdefault("mouse_bite_drill_dia_mm", float(drl_meta["tool_dia_mm"]))

        cfg["output_paths"] = {
            "gcode_dir": gcode_dir,
            "svg_dir": svg_dir,
            "guides_dir": guides_dir,
            "metadata_json": meta_out_p,
            "checklist_json": os.path.join(guides_dir, "checklist_state.json"),
            "html_dashboard": os.path.join(guides_dir, "index.html"),
        }
        job_cfg_p = os.path.join(job_dir, "manufacture_config.json")
        with open(job_cfg_p, "w", encoding="utf-8") as jcf:
            json.dump(cfg, jcf, indent=2)

        script_path = os.path.join(BASE_DIR, "gcode_paralel_manufacture.py")
        holders_path = os.path.join(BASE_DIR, "pcb_holders.json")
        if isinstance(tool_config_override, dict):
            tool_cfg_path = os.path.join(job_dir, "tool_config.json")
            with open(tool_cfg_path, "w", encoding="utf-8") as tcf:
                json.dump(tool_config_override, tcf, indent=2)
        else:
            tool_cfg_path = os.path.join(BASE_DIR, "tool_config.json")

        target_machine_ip = str((machine_profile or {}).get("host") or "").strip()
        cmd = [
            sys.executable, "-B", script_path,
            "--config", job_cfg_p,
            "--projects-dir", staging_dir,
            "--projects", *proj_folders,
            "--out-gcode", gcode_dir,
            "--out-svg", svg_dir,
            "--out-guides", guides_dir,
        ]
        if target_machine_ip:
            cmd.extend(["--fluidnc-ip", target_machine_ip])
        if os.path.isfile(holders_path):
            cmd.extend(["--holders", holders_path])
        if os.path.isfile(tool_cfg_path):
            cmd.extend(["--tool-config", tool_cfg_path])

        proc = subprocess.run(cmd, cwd=BASE_DIR, capture_output=True, text=True)
        shutil.rmtree(staging_dir, ignore_errors=True)

        sheets_out: List[Dict[str, Any]] = []
        total_holes = 0
        total_path_len = 0.0
        total_ops = 0

        if proc.returncode == 0 and os.path.isfile(meta_out_p):
            JobPanelizerService._patch_job_dashboard_html(os.path.join(guides_dir, "index.html"), job_id)
            with open(meta_out_p, "r", encoding="utf-8") as mf:
                mdata = json.load(mf)

            for s in mdata.get("sheets", []):
                snum = int(s.get("sheet_number", 1))
                sid = f"S{snum:02d}"
                packed_units = []
                for u in s.get("units", []):
                    pid = u.get("pcb_id", "")
                    oid = pcb_to_order.get(pid, "")
                    bb = u.get("bounding_box_on_sheet", {})
                    dims = u.get("pcb_dimensions_mm", {})
                    total_holes += int(u.get("drill_holes_count", 0))
                    total_path_len += 2.0 * (float(dims.get("width", 50)) + float(dims.get("height", 50))) * 4.0
                    packed_units.append({
                        "unit_id": u.get("unit_id"),
                        "order_id": oid,
                        "pcb_id": pid,
                        "project_name": u.get("project_name", pid),
                        "x_mm": round(float(bb.get("x_min", 0)), 2),
                        "y_mm": round(float(bb.get("y_min", 0)), 2),
                        "width_mm": round(float(dims.get("width", 50)), 2),
                        "height_mm": round(float(dims.get("height", 50)), 2),
                        "half": u.get("half", "front"),
                        "unit_status": "waiting_list",
                    })

                ops_out = []
                for op in s.get("cnc_bed_operations", []):
                    total_ops += 1
                    ops_out.append({
                        "op_id": op.get("op_id"),
                        "seq": op.get("seq"),
                        "step_code": op.get("step_code"),
                        "step_title": op.get("step_title"),
                        "work_type": op.get("work_type"),
                        "tool_name": op.get("tool_name"),
                        "gcode_file": op.get("gcode_file"),
                        "svg_file": op.get("svg_file"),
                        "bed_half": op.get("bed_half"),
                        "completed": False,
                    })

                sheets_out.append({
                    "sheet_id": sid,
                    "sheet_num": snum,
                    "title": f"Sheet {snum:02d}",
                    "status": "waiting_list",
                    "progress_percent": 0,
                    "total_units": len(packed_units),
                    "packed_units": packed_units,
                    "operations": ops_out,
                })

        # Fallback if orders had synthetic/empty Gerbers
        if not sheets_out:
            sheets_out, total_holes, total_path_len, total_ops = JobPanelizerService._fallback_pack(
                job_id, orders, gcode_dir, guides_dir
            )

        # Clear any stale pre-reslice leveled files and auto-level freshly sliced G-code when enabled
        JobPanelizerService._auto_level_job_bucket(
            job_id, gcode_dir, guides_dir, bucket_fs, machine_profile=machine_profile
        )

        all_ops_flat = [op for sh in sheets_out for op in (sh.get("operations") or [])]
        time_est = estimate_job_time(gcode_dir, all_ops_flat, machine_profile)
        per_file_est = time_est.get("per_file") or {}
        for sh in sheets_out:
            sh_sec = 0.0
            for op in (sh.get("operations") or []):
                fe = per_file_est.get(os.path.basename(str(op.get("gcode_file") or "")), {})
                if fe:
                    op["est_time_sec"] = fe.get("total_sec", 0.0)
                    op["est_motion_sec"] = fe.get("motion_sec", 0.0)
                    op["est_time_formatted"] = fe.get("formatted", "")
                    sh_sec += float(fe.get("total_sec", 0.0) or 0.0)
            sh["est_time_sec"] = round(sh_sec, 1)

        final_cost = QuotationService.calculate_final_machining_cost(
            toolpath_length_mm=max(float(time_est.get("cut_dist_mm") or 0.0), total_path_len, 450.0),
            holes_count=max(int(time_est.get("plunge_count") or 0), total_holes, 12),
            tool_changes_count=max(int(time_est.get("tool_changes") or 0), total_ops, 6),
            material_cost_lkr=float(raw_a4_material_cost) * len(sheets_out),
            machine_hourly_rate=machine_hourly_rate,
            currency_code=currency_code,
            tool_change_fee=tool_change_fee,
            hole_wear_fee=hole_wear_fee,
            override_total_time_min=time_est.get("total_minutes") if time_est.get("files_count") else None,
            motion_time_minutes=time_est.get("motion_minutes"),
            setup_pause_minutes=round(float(time_est.get("setup_pause_sec", 0.0)) / 60.0, 1),
            kinematics_summary=time_est.get("kinematics_summary", ""),
            formatted_time=time_est.get("formatted", ""),
        )

        # Build order traceability summaries
        updated_orders: List[Dict[str, Any]] = []
        for ord_doc in orders:
            oid = ord_doc["_id"]
            assigned_sheets = []
            unit_ids = []
            for sh in sheets_out:
                sh_units = [u["unit_id"] for u in sh["packed_units"] if u.get("order_id") == oid]
                if sh_units:
                    assigned_sheets.append(sh["sheet_id"])
                    unit_ids.extend(sh_units)
            updated_orders.append({
                "order_id": oid,
                "assigned_job_id": job_id,
                "assigned_sheets": assigned_sheets,
                "unit_ids": unit_ids,
            })

        total_units = sum(sh["total_units"] for sh in sheets_out)
        job_doc: Dict[str, Any] = {
            "_id": job_id,
            "job_id": job_id,
            "title": f"Production Job {job_id}",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "status": "waiting_list",
            "progress_percent": 0,
            "total_units": total_units,
            "sheets_count": len(sheets_out),
            "order_ids": order_ids,
            "sheets": sheets_out,
            "final_costing": final_cost,
            "time_estimate": {k: v for k, v in time_est.items() if k != "per_file"},
            "gcode_zip_url": f"/bucket/download/gcode/{job_id}",
            "dashboard_url": f"/bucket/job/{job_id}/guides/index.html",
            "assigned_machine_id": (machine_profile or {}).get("machine_id"),
            "assigned_machine_name": (machine_profile or {}).get("name"),
            "assigned_machine_snapshot": {
                "machine_id": (machine_profile or {}).get("machine_id"),
                "name": (machine_profile or {}).get("name"),
                "firmware": (machine_profile or {}).get("firmware", "fluidnc"),
                "transport": (machine_profile or {}).get("transport", "auto"),
                "host": (machine_profile or {}).get("host", "192.168.8.109"),
                "net_port": (machine_profile or {}).get("net_port", 80),
                "serial_port": (machine_profile or {}).get("serial_port", "auto"),
                "baudrate": (machine_profile or {}).get("baudrate", 115200),
                "work_area": (machine_profile or {}).get("work_area") or {},
                "kinematics": (machine_profile or {}).get("kinematics") or {},
            } if machine_profile else None,
            "assigned_plan_id": (process_plan or {}).get("plan_id") or (process_plan or {}).get("_id"),
            "assigned_plan_name": (process_plan or {}).get("name"),
            "assigned_tools_summary": (tool_config_override or {}).get("tool_meta", {}),
            "smart_tool_summary": (tool_config_override or {}).get("smart_summary", {}),
            "pipeline_exit_code": proc.returncode,
        }
        return job_doc, updated_orders

    @staticmethod
    def _fallback_pack(
        job_id: str,
        orders: List[Dict[str, Any]],
        gcode_dir: str,
        guides_dir: str,
    ) -> Tuple[List[Dict[str, Any]], int, float, int]:
        """Fallback packer & placeholder G-code/UI if an order lacks valid Gerber edges."""
        os.makedirs(gcode_dir, exist_ok=True)
        os.makedirs(guides_dir, exist_ok=True)

        sheets: List[Dict[str, Any]] = []
        curr_units: List[Dict[str, Any]] = []
        cx, cy, row_h = 18.0, 8.5, 0.0
        sheet_w, sheet_h, y_split = 206.0, 300.0, 165.0
        total_holes = 0
        total_len = 0.0

        def _flush_sheet(snum: int, units: List[Dict[str, Any]]):
            sid = f"S{snum:02d}"
            ops = []
            for idx, (sc, st) in enumerate([
                ("Step1", "Peck Drilling Holes"),
                ("Step3A", "Top Copper Isolation"),
                ("Step4A", "Bottom Copper Isolation"),
                ("Step7A", "Perimeter Cutout"),
            ], 1):
                gf = f"Sheet{snum:02d}_{sc}.gcode"
                with open(os.path.join(gcode_dir, gf), "w", encoding="utf-8") as f:
                    f.write(f"; {job_id} {sid} {st}\nG21\nG90\nG0 Z5.0\nM30\n")
                ops.append({
                    "op_id": f"{sid}-OP{idx:02d}",
                    "seq": idx,
                    "step_code": sc,
                    "step_title": st,
                    "work_type": st,
                    "tool_name": "CNC Tool",
                    "gcode_file": gf,
                    "svg_file": None,
                    "bed_half": "front",
                    "completed": False,
                })
            sheets.append({
                "sheet_id": sid,
                "sheet_num": snum,
                "title": f"Sheet {snum:02d}",
                "status": "waiting_list",
                "progress_percent": 0,
                "total_units": len(units),
                "packed_units": units,
                "operations": ops,
            })

        snum = 1
        for ord_doc in orders:
            oid = ord_doc["_id"]
            pcb_id = ord_doc.get("pcb_info", {}).get("pcb_id", oid)
            dims = ord_doc.get("physical_specs", {}).get("dimensions_mm", {"width": 50.0, "height": 50.0})
            jw, jh = float(dims.get("width", 50.0)), float(dims.get("height", 50.0))
            qty = int(ord_doc.get("pcb_info", {}).get("batch", {}).get("quantity", 1))
            total_holes += int((ord_doc.get("dfm") or {}).get("metrics", {}).get("total_holes", 10)) * qty

            for i in range(qty):
                if cx + jw > sheet_w - 5.0:
                    cx = 18.0
                    cy += row_h + 2.5
                    row_h = 0.0
                if cy + jh > sheet_h - 8.0 and curr_units:
                    _flush_sheet(snum, curr_units)
                    snum += 1
                    curr_units = []
                    cx, cy, row_h = 18.0, 8.5, 0.0

                curr_units.append({
                    "unit_id": f"{pcb_id}-{i + 1:03d}",
                    "order_id": oid,
                    "pcb_id": pcb_id,
                    "project_name": ord_doc.get("project_name", pcb_id),
                    "x_mm": round(cx, 2),
                    "y_mm": round(cy, 2),
                    "width_mm": jw,
                    "height_mm": jh,
                    "half": "front" if (cy + jh) <= y_split else "back",
                    "unit_status": "waiting_list",
                })
                cx += jw + 2.5
                row_h = max(row_h, jh)
                total_len += 2.0 * (jw + jh) * 4.0

        if curr_units:
            _flush_sheet(snum, curr_units)

        fallback_html = f"""<!DOCTYPE html><html><body style="font-family:sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;">
<h2>Job {job_id} G-Code Dispatch (Fallback Mode)</h2>
<p>Generated {len(sheets)} sheet(s) in bucket.</p>
<div style="display:flex; gap:8px; margin-bottom:12px;">
  <button type="button" id="btn-dispatch-tick-all" onclick="setAllDispatchDone(true)" style="padding:6px 12px; background:#059669; color:#fff; border:none; border-radius:6px; cursor:pointer;">Tick All</button>
  <button type="button" id="btn-dispatch-untick-all" onclick="setAllDispatchDone(false)" style="padding:6px 12px; background:#334155; color:#fff; border:none; border-radius:6px; cursor:pointer;">Untick All</button>
</div>
<div id="ops"></div>
<script>
const sheets = {json.dumps(sheets)};
const host = document.getElementById('ops');
sheets.forEach(sh => {{
  const h = document.createElement('h3'); h.textContent = sh.title; host.appendChild(h);
  sh.operations.forEach(op => {{
    const lbl = document.createElement('label'); lbl.style.display='block'; lbl.style.margin='6px 0';
    const cb = document.createElement('input'); cb.type='checkbox'; cb.checked = !!op.completed; cb.setAttribute('data-gcode-file', op.gcode_file);
    cb.onchange = async () => {{
      await fetch('/api/jobs/toggle_op', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify({{job_id:'{job_id}', gcode_file:op.gcode_file, completed:cb.checked}})}});
      if (window.parent && window.parent !== window) window.parent.postMessage({{type:'job_progress_updated', job_id:'{job_id}'}}, '*');
    }};
    lbl.appendChild(cb); lbl.appendChild(document.createTextNode(' ' + op.step_title + ' (' + op.gcode_file + ')'));
    host.appendChild(lbl);
  }});
}});
async function setAllDispatchDone(checked) {{
  const files = [];
  document.querySelectorAll('#ops input[type="checkbox"][data-gcode-file]').forEach(cb => {{
    cb.checked = !!checked;
    files.push(cb.getAttribute('data-gcode-file'));
  }});
  if (!files.length) return;
  await fetch('/api/jobs/toggle_op', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify({{job_id:'{job_id}', gcode_files:files, completed:!!checked}})}});
  if (window.parent && window.parent !== window) window.parent.postMessage({{type:'job_progress_updated', job_id:'{job_id}'}}, '*');
}}
</script></body></html>"""
        with open(os.path.join(guides_dir, "index.html"), "w", encoding="utf-8") as hf:
            hf.write(fallback_html)

        return sheets, total_holes, total_len, sum(len(s["operations"]) for s in sheets)
