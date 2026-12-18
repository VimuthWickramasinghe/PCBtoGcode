#!/usr/bin/env python3
"""
KiBlocks PCBFab — Gerber to G-Code Studio HTTP Server & REST API.
Supports Orders (Draft / Design Verified / In Production / Shipping / Completed / Cancelled),
Multi-Sheet Manufacturing Jobs backed by gcode_paralel_manufacture.py in buckets,
KiCad per-layer & Final Board Look PyGerber previews, customizable quotation rules,
Light/Dark design tokens, MongoDB / local JSON persistence, and CNC Bridge APIs.
"""
import os
import re
import sys
import errno
import json
import time
import queue
import base64
import shutil
import zipfile
import threading
import urllib.parse
import http.server
import socketserver
from typing import Dict, Any, List, Optional, Tuple

from app.config import BASE_DIR, DATA_DIR, BUCKETS_DIR, STORAGE_DIR, PORT, HOST, MONGO_URI, DB_NAME
from app.database import LocalDocDB, LocalBucketFS
from app.services import (
    DFMAnalyzer,
    GerberRasterRenderer,
    QuotationService,
    JobPanelizerService,
    ThemeService,
    MachineService,
    FIRMWARE_CATALOG,
    ToolingService,
    TOOL_CATEGORIES,
    TOOL_SLOT_ROLES,
    DEFAULT_PROCESS_STAGES,
    ROUTINE_STEP_TYPES,
)
from app.services.machine_kinematics import (
    estimate_gcode_time,
    estimate_job_time,
    format_duration_hms,
    normalize_kinematics,
    parse_machine_config_text,
)
from app.services import cnc_bridge

doc_db = LocalDocDB(DATA_DIR, mongo_uri=MONGO_URI, db_name=DB_NAME)
bucket_fs = LocalBucketFS(BUCKETS_DIR)

orders_col = doc_db.get_collection("orders")
jobs_col = doc_db.get_collection("jobs")
config_col = doc_db.get_collection("quotation_config")
theme_col = doc_db.get_collection("themes")
account_col = doc_db.get_collection("account")
_ID_LOCK = threading.RLock()

if config_col.count_documents() == 0:
    config_col.insert_one(QuotationService.DEFAULT_PRICING)
else:
    _cur_qcfg = config_col.find_one({}) or {}
    _norm_qcfg = QuotationService.normalize_config(_cur_qcfg)
    config_col.update_one({}, {"$set": _norm_qcfg})

if theme_col.count_documents() == 0:
    theme_col.insert_one({
        "_id": "user_theme_prefs",
        "theme_mode": "light",
        "schedule_dark_start": 19,
        "schedule_dark_end": 7,
        "light_overrides": {},
        "dark_overrides": {},
        "presets": [],
    })

if account_col.count_documents() == 0:
    account_col.insert_one({
        "_id": "workshop_account",
        "operator_name": "Workshop Admin",
        "workshop_name": "KiBlocks PCBFab Lab",
        "country": "Sri Lanka",
        "default_currency": "LKR",
        "default_fabrication_method": "CNC Milling",
        "default_ecad_tool": "KiCad",
        "mongo_uri": MONGO_URI or "local://storage/data",
        "bucket_backend": "local://storage/buckets (RUSTFS-compatible)",
    })

MachineService.ensure_seeded(doc_db.get_collection("machines"))


def _get_machines_col():
    return doc_db.get_collection("machines")


def _get_seeded_machines(sync_pool: bool = True) -> List[Dict[str, Any]]:
    docs = MachineService.ensure_seeded(_get_machines_col())
    if sync_pool:
        try:
            mod = cnc_bridge.get_pipeline_module()
            MachineService.sync_pool(docs, mod.CNC_POOL)
        except Exception:
            pass
    return docs


def _read_base_tool_config() -> Dict[str, Any]:
    tp = os.path.join(BASE_DIR, "tool_config.json")
    if os.path.isfile(tp):
        try:
            with open(tp, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            pass
    return {}


def _get_tools_col():
    return doc_db.get_collection("tools")


def _get_plans_col():
    return doc_db.get_collection("process_plans")


def _get_routines_col():
    return doc_db.get_collection("routines")


def _get_seeded_tooling():
    return ToolingService.ensure_seeded(
        _get_tools_col(),
        _get_plans_col(),
        _get_routines_col(),
        base_tool_cfg=_read_base_tool_config(),
    )


def _allocate_unique_entity_id(prefix: str, counter_key: str, col, id_field: str) -> str:
    with _ID_LOCK:
        used = set()
        for d in col.find():
            if d.get("_id"):
                used.add(str(d["_id"]))
            if d.get(id_field):
                used.add(str(d[id_field]))
        seq = int(_get_counter_doc().get(counter_key, 0))
        max_used = max([_extract_trailing_int(x) for x in used], default=0)
        cand = max(seq, max_used) + 1
        while f"{prefix}-{cand:04d}" in used:
            cand += 1
        _save_counter_val(counter_key, cand)
        return f"{prefix}-{cand:04d}"


def _allocate_unique_machine_id() -> str:
    return _allocate_unique_entity_id("MCH", "machine", _get_machines_col(), "machine_id")


ToolingService.ensure_seeded(
    doc_db.get_collection("tools"),
    doc_db.get_collection("process_plans"),
    doc_db.get_collection("routines"),
    base_tool_cfg=_read_base_tool_config(),
)


def _resolve_bridge_for_request(
    mod,
    machine_id: Optional[str] = None,
    ip: Optional[str] = None,
    job_id: Optional[str] = None,
):
    machines = _get_seeded_machines(sync_pool=True)
    by_id = {str(m.get("machine_id") or m.get("_id")): m for m in machines}
    mid = (machine_id or "").strip()
    if not mid and job_id:
        jdoc = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
        if jdoc and jdoc.get("assigned_machine_id"):
            mid = str(jdoc["assigned_machine_id"]).strip()
    if mid and mid in by_id:
        return mod.CNC_POOL.get_bridge(mid, profile=by_id[mid]), by_id[mid]
    if ip and ip.strip():
        found = mod.CNC_POOL.get_by_ip(ip.strip())
        if found is not None:
            return found, by_id.get(found.machine_id)
    def_doc = next((m for m in machines if m.get("is_default")), machines[0] if machines else None)
    def_id = (def_doc.get("machine_id") if def_doc else None) or mod.CNC_POOL.default_machine_id
    return mod.CNC_POOL.get_bridge(def_id, profile=def_doc), def_doc


def _effective_bridge_ip(br, raw_ip: str, explicit_mid: str) -> str:
    clean = (raw_ip or "").strip()
    if explicit_mid and br.machine_id == explicit_mid:
        if not clean or (clean == "192.168.8.109" and br.ip != "192.168.8.109"):
            return br.ip
    return clean or br.ip


def _has_valid_heightmap_points(hm_data: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(hm_data, dict):
        return False
    pts = hm_data.get("points") or []
    valid_pts = [p for p in pts if isinstance(p, dict) and p.get("dz") is not None and not p.get("skipped")]
    if len(valid_pts) >= 2:
        return True
    z_grid = hm_data.get("z_grid") or []
    return isinstance(z_grid, list) and len(z_grid) >= 2


def _resolve_active_heightmap(
    mod,
    bucket_fs_obj,
    hm_id: Optional[str] = None,
    machine_id: Optional[str] = None,
    job_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    hm = bucket_fs_obj.get_heightmap(hm_id=hm_id, machine_id=machine_id, job_id=job_id or None)
    if not _has_valid_heightmap_points(hm) and hasattr(mod, "load_saved_heightmap"):
        saved_hm = mod.load_saved_heightmap()
        if _has_valid_heightmap_points(saved_hm):
            hm = saved_hm
    if _has_valid_heightmap_points(hm) and not hm.get("heightmap_id"):
        hm = bucket_fs_obj.save_heightmap(hm, machine_id=hm.get("machine_id") or machine_id, job_id=job_id or None)
    return hm


def _sync_heightmap_and_relevel_job(
    mod,
    bucket_fs_obj,
    hm_data: Dict[str, Any],
    machine_id: Optional[str] = None,
    machine_name: str = "",
    job_id: Optional[str] = None,
) -> int:
    """Keep legacy macros/bed_heightmap.json in sync and rebuild job leveled G-codes when present."""
    if not isinstance(hm_data, dict):
        return 0
    hm_file = os.path.join(BASE_DIR, "macros", "bed_heightmap.json")
    try:
        os.makedirs(os.path.dirname(hm_file), exist_ok=True)
        with open(hm_file, "w", encoding="utf-8") as hf:
            json.dump(hm_data, hf, indent=2)
    except Exception:
        pass

    if not job_id:
        return 0
    guides_dir = os.path.join(bucket_fs_obj.buckets["gcode_packages"], job_id, "guides")
    if os.path.isdir(guides_dir):
        try:
            with open(os.path.join(guides_dir, "bed_heightmap.json"), "w", encoding="utf-8") as jf:
                json.dump(hm_data, jf, indent=2)
        except Exception:
            pass

    gcode_dir = os.path.join(bucket_fs_obj.buckets["gcode_packages"], job_id, "gcode")
    if not os.path.isdir(gcode_dir):
        return 0
    bucket_fs_obj.clear_leveled_gcodes(job_id)
    ui_cfg = mod.load_ui_config() if hasattr(mod, "load_ui_config") else {}
    if not ui_cfg.get("enable_heightmap_leveling", True) or not _has_valid_heightmap_points(hm_data):
        return 0

    al = mod.load_board_alignment() if hasattr(mod, "load_board_alignment") else None
    hm_id = str(hm_data.get("heightmap_id") or "").strip()
    hm_scanned = str(hm_data.get("scanned_at") or "").strip()
    hm_datum = str(hm_data.get("datum_mode") or "mean").strip()
    re_count = 0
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
        res_hm = mod.transform_gcode_with_heightmap(flat_txt, hm_data, alignment_data=al, source_filename=fn)
        stats = res_hm.get("stats") or {}
        if res_hm.get("applied"):
            bucket_fs_obj.save_leveled_gcode(
                job_id,
                fn,
                res_hm["gcode"],
                meta={
                    **stats,
                    "heightmap_id": hm_id,
                    "heightmap_scanned_at": hm_scanned,
                    "datum_mode": hm_datum,
                    "machine_id": machine_id or hm_data.get("machine_id", ""),
                    "machine_name": machine_name,
                    "heightmap_bucket_url": hm_data.get("bucket_url", ""),
                },
            )
            re_count += 1
    return re_count


def _relevel_jobs_with_active_heightmap(
    mod,
    bucket_fs_obj,
    jobs_col_obj=None,
    target_job_id: Optional[str] = None,
    hm_id: Optional[str] = None,
    machine_id: Optional[str] = None,
    machine_name: str = "",
) -> Tuple[int, Optional[Dict[str, Any]]]:
    """Rebuild leveled G-code files for `target_job_id` (or all jobs in bucket) using the active heightmap."""
    total_re = 0
    used_hm = None
    pkg_root = bucket_fs_obj.buckets.get("gcode_packages", "")
    job_ids: List[str] = []
    if target_job_id:
        job_ids = [target_job_id]
    elif pkg_root and os.path.isdir(pkg_root):
        job_ids = [
            jid for jid in sorted(os.listdir(pkg_root))
            if os.path.isdir(os.path.join(pkg_root, jid, "gcode"))
        ]

    for jid in job_ids:
        eff_mid = machine_id
        eff_mname = machine_name
        if not eff_mid and jobs_col_obj is not None:
            jdoc = jobs_col_obj.find_one({"_id": jid}) or jobs_col_obj.find_one({"job_id": jid})
            if isinstance(jdoc, dict):
                eff_mid = str(jdoc.get("assigned_machine_id") or "").strip() or None
                eff_mname = str(jdoc.get("assigned_machine_name") or eff_mname or "")
        hm = _resolve_active_heightmap(mod, bucket_fs_obj, hm_id=hm_id, machine_id=eff_mid, job_id=jid)
        if _has_valid_heightmap_points(hm):
            if used_hm is None:
                used_hm = hm
            total_re += _sync_heightmap_and_relevel_job(
                mod, bucket_fs_obj, hm, machine_id=eff_mid, machine_name=eff_mname, job_id=jid
            )
        else:
            bucket_fs_obj.clear_leveled_gcodes(jid)
    return total_re, used_hm


def _active_level_params(mod) -> Dict[str, float]:
    ucfg = mod.load_ui_config() if hasattr(mod, "load_ui_config") else {}
    return {
        "hm_high_spot_boost_mm": round(float(ucfg.get("hm_high_spot_boost_mm", 0.08)), 4),
        "hm_z_offset_mm": round(float(ucfg.get("hm_z_offset_mm", -0.02)), 4),
    }


def _ensure_leveled_gcode_for_request(
    mod,
    bucket_fs_obj,
    fname: str,
    flat_path: str,
    job_id: Optional[str] = None,
    machine_id: Optional[str] = None,
    machine_name: str = "",
    hm_id: Optional[str] = None,
    is_macro: bool = False,
    apply_alignment: bool = True,
    segment_len_mm: float = 2.0,
    save_to_bucket: bool = True,
    force_regenerate: bool = False,
    high_spot_boost_mm: Optional[float] = None,
    z_offset_mm: Optional[float] = None,
) -> Dict[str, Any]:
    """Return validated fresh leveled G-code (regenerating automatically if cached copy is stale or missing)."""
    hm = _resolve_active_heightmap(mod, bucket_fs_obj, hm_id=hm_id, machine_id=machine_id, job_id=job_id)
    skip_warp = hasattr(mod, "should_skip_heightmap_for_file") and mod.should_skip_heightmap_for_file(fname, is_macro=is_macro)
    if skip_warp:
        with open(flat_path, "r", encoding="utf-8", errors="replace") as gf:
            flat_txt = gf.read()
        return {
            "ok": True,
            "skipped": True,
            "mode": "flat",
            "gcode": flat_txt,
            "stats": {"applied": False, "skipped_reason": "macro_or_setup_file"},
            "meta": None,
            "bucket_url": "",
            "hm": hm,
            "regenerated": False,
        }

    lparams = _active_level_params(mod)
    if high_spot_boost_mm is not None:
        lparams["hm_high_spot_boost_mm"] = round(float(high_spot_boost_mm), 4)
    if z_offset_mm is not None:
        lparams["hm_z_offset_mm"] = round(float(z_offset_mm), 4)
    if not force_regenerate:
        is_fresh, _, cached_meta = bucket_fs_obj.check_leveled_gcode_freshness(
            job_id or None, fname, hm_data=hm, flat_path=flat_path, level_params=lparams
        )
        if is_fresh:
            if job_id:
                lev_p = os.path.join(bucket_fs_obj.buckets["gcode_packages"], job_id, "leveled", fname)
            else:
                lev_p = os.path.join(bucket_fs_obj.buckets["heightmaps"], "leveled_standalone", fname)
            if os.path.isfile(lev_p):
                with open(lev_p, "r", encoding="utf-8", errors="replace") as lf:
                    cached_txt = lf.read()
                if "KiBlocks Mesh-Bed Height-Map" in cached_txt:
                    return {
                        "ok": True,
                        "skipped": False,
                        "mode": "leveled",
                        "gcode": cached_txt,
                        "stats": (cached_meta or {}).get("stats") or (cached_meta or {}),
                        "meta": cached_meta,
                        "bucket_url": (cached_meta or {}).get("bucket_url", ""),
                        "hm": hm,
                        "regenerated": False,
                    }

    if not _has_valid_heightmap_points(hm):
        return {
            "ok": False,
            "needs_scan": True,
            "error": "No valid bed heightmap found in bucket. Please scan a bed mesh over WebSocket first.",
            "meta": None,
            "hm": hm,
        }

    with open(flat_path, "r", encoding="utf-8", errors="replace") as gf:
        flat_txt = gf.read()
    al = mod.load_board_alignment() if hasattr(mod, "load_board_alignment") else None
    res_hm = mod.transform_gcode_with_heightmap(
        flat_txt,
        hm,
        alignment_data=al,
        apply_alignment=apply_alignment,
        source_filename=fname,
        segment_len_mm=segment_len_mm,
        high_spot_boost_mm=high_spot_boost_mm,
        z_offset_mm=z_offset_mm,
    )
    stats = res_hm.get("stats") or {}
    applied = bool(res_hm.get("applied"))
    saved_lev = None
    if save_to_bucket and applied:
        saved_lev = bucket_fs_obj.save_leveled_gcode(
            job_id or None,
            fname,
            res_hm["gcode"],
            meta={
                **stats,
                "heightmap_id": hm.get("heightmap_id", ""),
                "heightmap_scanned_at": hm.get("scanned_at", ""),
                "datum_mode": hm.get("datum_mode", "mean"),
                "machine_id": machine_id or hm.get("machine_id", ""),
                "machine_name": machine_name,
                "heightmap_bucket_url": hm.get("bucket_url", ""),
                "stats": stats,
            },
        )
    return {
        "ok": True,
        "skipped": False,
        "mode": "leveled" if applied else "flat",
        "gcode": res_hm["gcode"],
        "stats": stats,
        "meta": saved_lev["meta"] if saved_lev else None,
        "bucket_url": saved_lev["bucket_url"] if saved_lev else "",
        "hm": hm,
        "regenerated": True,
    }


def _prepare_gcode_for_dispatch(
    mod,
    bucket_fs_obj,
    fname: str,
    gcode_mode: str,
    job_id: Optional[str] = None,
    machine_id: Optional[str] = None,
    machine_name: str = "",
    hm_id: Optional[str] = None,
    is_macro: bool = False,
    inline_gcode: Optional[str] = None,
    routine_id: str = "",
) -> Dict[str, Any]:
    """Resolve and validate G-code text for streaming or SD/LocalFS upload without serving stale leveled or inline files."""
    mode = (gcode_mode or "auto").lower().strip()
    has_inline = isinstance(inline_gcode, str) and bool(inline_gcode.strip())
    flat_p, resolved_macro = (None, False)
    if fname:
        flat_p, resolved_macro = cnc_bridge.resolve_gcode_path(fname, bucket_fs_obj, job_id=job_id, prefer_leveled=False)
    is_macro = bool(is_macro or resolved_macro or routine_id)

    # Custom routines / macros / unsaved inline buffers (when no flat manufacturing file exists on disk)
    if is_macro or routine_id or (has_inline and (mode == "inline" or not flat_p or not os.path.isfile(flat_p))):
        if has_inline:
            if not is_macro and mode in ("leveled", "auto") and hasattr(mod, "load_ui_config"):
                ucfg = mod.load_ui_config()
                want_lvl = (mode == "leveled") or ucfg.get("enable_heightmap_leveling", True)
                skip_w = hasattr(mod, "should_skip_heightmap_for_file") and mod.should_skip_heightmap_for_file(fname, is_macro=False)
                if want_lvl and not skip_w and "KiBlocks Mesh-Bed Height-Map" not in inline_gcode:
                    hm = _resolve_active_heightmap(mod, bucket_fs_obj, hm_id=hm_id, machine_id=machine_id, job_id=job_id)
                    if _has_valid_heightmap_points(hm):
                        al = mod.load_board_alignment() if hasattr(mod, "load_board_alignment") else None
                        res_hm = mod.transform_gcode_with_heightmap(inline_gcode, hm, alignment_data=al, source_filename=fname)
                        st = res_hm.get("stats") or {}
                        return {
                            "ok": True,
                            "gcode": res_hm["gcode"],
                            "effective_mode": "leveled" if res_hm.get("applied") else "flat",
                            "is_macro": False,
                            "heightmap_id": (hm or {}).get("heightmap_id", ""),
                            "stats": st,
                        }
                    if mode == "leveled":
                        return {"ok": False, "status": 400, "needs_scan": True, "error": "No valid bed heightmap found in bucket. Please scan a bed mesh first."}
            return {"ok": True, "gcode": inline_gcode, "effective_mode": "flat" if is_macro else (mode or "inline"), "is_macro": is_macro}

    if not flat_p or not os.path.isfile(flat_p):
        return {"ok": False, "status": 404, "error": f"File '{fname}' not found."}

    skip_warp = hasattr(mod, "should_skip_heightmap_for_file") and mod.should_skip_heightmap_for_file(fname, is_macro=is_macro)
    al = mod.load_board_alignment() if hasattr(mod, "load_board_alignment") else None

    if skip_warp:
        with open(flat_p, "r", encoding="utf-8", errors="replace") as gf:
            return {"ok": True, "gcode": gf.read(), "effective_mode": "flat", "is_macro": is_macro}

    if mode == "flat":
        with open(flat_p, "r", encoding="utf-8", errors="replace") as gf:
            flat_txt = gf.read()
        return {"ok": True, "gcode": mod.apply_alignment_to_gcode(flat_txt, al), "effective_mode": "flat", "is_macro": is_macro}

    ui_cfg = mod.load_ui_config() if hasattr(mod, "load_ui_config") else {}
    want_leveled = (mode == "leveled") or (mode == "auto" and ui_cfg.get("enable_heightmap_leveling", True))
    if want_leveled:
        lev_res = _ensure_leveled_gcode_for_request(
            mod,
            bucket_fs_obj,
            fname,
            flat_p,
            job_id=job_id,
            machine_id=machine_id,
            machine_name=machine_name,
            hm_id=hm_id,
            is_macro=is_macro,
            save_to_bucket=True,
        )
        if lev_res.get("ok"):
            hm = lev_res.get("hm") or {}
            st = lev_res.get("stats") or {}
            return {
                "ok": True,
                "gcode": lev_res["gcode"],
                "effective_mode": lev_res.get("mode", "leveled"),
                "is_macro": is_macro,
                "regenerated": bool(lev_res.get("regenerated", False)),
                "heightmap_id": hm.get("heightmap_id", ""),
                "stats": st,
            }
        if mode == "leveled":
            return {"ok": False, "status": 400, "needs_scan": True, "error": lev_res.get("error", "Heightmap scan required.")}

    with open(flat_p, "r", encoding="utf-8", errors="replace") as gf:
        flat_txt = gf.read()
    return {"ok": True, "gcode": mod.apply_alignment_to_gcode(flat_txt, al), "effective_mode": "flat", "is_macro": is_macro}


def _get_active_theme_mode() -> str:
    prefs = theme_col.find_one({"_id": "user_theme_prefs"}) or {}
    eff = ThemeService.get_effective_theme(prefs, time.localtime().tm_hour)
    return eff.get("active_mode", "light")


def _get_account_currency_and_service():
    acc = account_col.find_one({"_id": "workshop_account"}) or {}
    raw_qcfg = config_col.find_one({}) or QuotationService.DEFAULT_PRICING
    qcfg = QuotationService.normalize_config(raw_qcfg)
    if "_id" in raw_qcfg:
        qcfg["_id"] = raw_qcfg["_id"]
    currency = (acc.get("default_currency") or qcfg.get("currency", {}).get("code") or "LKR").upper()
    country = acc.get("country") or QuotationService.CURRENCY_RATES_FROM_LKR.get(currency, {}).get("country", "Sri Lanka")
    svc = qcfg.get("default_service_charge") or {"enabled": True, "type": "percentage", "static_scope": "per_board", "value": 15.0}
    return currency, country, svc, qcfg


def _recompute_job_time_for_machine(
    job: Dict[str, Any],
    mprof: Optional[Dict[str, Any]],
    update_db: bool = True,
) -> Dict[str, Any]:
    """Compute machine-kinematics-aware machining durations & cost for a stored job."""
    real_jid = str(job.get("job_id") or job.get("_id") or "")
    gcode_dir = os.path.join(bucket_fs.buckets["gcode_packages"], real_jid, "gcode")
    sheets = job.get("sheets") or []
    ops_flat = [op for sh in sheets for op in (sh.get("operations") or [])]
    est = estimate_job_time(gcode_dir, ops_flat, mprof)

    old_fc = job.get("final_costing") if isinstance(job.get("final_costing"), dict) else {}
    curr_code, _, _, cfg = _get_account_currency_and_service()
    eff_curr = str(old_fc.get("currency") or curr_code or "LKR").upper()
    hr_rate = float(old_fc.get("machine_hourly_rate_lkr") or cfg.get("machine_hourly_rate", 4500.0))
    mat_cost = float(old_fc.get("material_cost_lkr") or (float(cfg.get("raw_a4_material_cost", 1500.0)) * max(1, len(sheets))))
    tc_fee = float(cfg.get("tool_change_fee", 150.0))
    hw_fee = float(cfg.get("hole_wear_fee", 2.0))

    updated_fc = dict(old_fc)
    if est.get("files_count", 0) > 0:
        updated_fc = QuotationService.calculate_final_machining_cost(
            toolpath_length_mm=max(450.0, float(est.get("cut_dist_mm") or 0.0)),
            holes_count=max(12, int(est.get("plunge_count") or 0)),
            tool_changes_count=max(6, int(est.get("tool_changes") or len(ops_flat))),
            material_cost_lkr=mat_cost,
            machine_hourly_rate=hr_rate,
            currency_code=eff_curr,
            tool_change_fee=tc_fee,
            hole_wear_fee=hw_fee,
            override_total_time_min=est.get("total_minutes"),
            motion_time_minutes=est.get("motion_minutes"),
            setup_pause_minutes=round(float(est.get("setup_pause_sec", 0.0)) / 60.0, 1),
            kinematics_summary=est.get("kinematics_summary", ""),
            formatted_time=est.get("formatted", ""),
        )
        per_file_est = est.get("per_file") or {}
        for sh in sheets:
            sh_sec = 0.0
            for op in (sh.get("operations") or []):
                fe = per_file_est.get(os.path.basename(str(op.get("gcode_file") or "")), {})
                if fe:
                    op["est_time_sec"] = fe.get("total_sec", 0.0)
                    op["est_motion_sec"] = fe.get("motion_sec", 0.0)
                    op["est_time_formatted"] = fe.get("formatted", "")
                    sh_sec += float(fe.get("total_sec", 0.0) or 0.0)
            sh["est_time_sec"] = round(sh_sec, 1)

    if update_db and real_jid:
        patch = {
            "final_costing": updated_fc,
            "time_estimate": {k: v for k, v in est.items() if k != "per_file"},
            "sheets": sheets,
        }
        jobs_col.update_one({"_id": job.get("_id", real_jid)}, {"$set": patch})
        unit_count = max(int(job.get("total_units") or 1), 1)
        per_unit_final = round(float(updated_fc.get("final_cost", 0.0)) / unit_count, 2)
        for oid in (job.get("order_ids") or []):
            odoc = orders_col.find_one({"_id": oid})
            if not odoc:
                continue
            qty = max(len(odoc.get("unit_ids") or []), 1)
            orders_col.update_one(
                {"_id": oid},
                {"$set": {
                    "final_costing": {
                        "currency": updated_fc.get("currency", eff_curr),
                        "symbol": updated_fc.get("symbol", "Rs. "),
                        "unit_cost": per_unit_final,
                        "total_cost": round(per_unit_final * qty, 2),
                        "total_time_minutes": updated_fc.get("total_time_minutes", 0),
                        "formatted_time": updated_fc.get("formatted_time", ""),
                    }
                }},
            )

    return {"estimate": est, "final_costing": updated_fc}


def _apply_and_backup_machine_config(
    mcol,
    mid: str,
    existing: Optional[Dict[str, Any]],
    raw_text: str,
    filename: str,
    source: str,
    apply_work_area: bool = True,
    apply_kinematics: bool = True,
    apply_name: bool = False,
    extra_overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    parsed = parse_machine_config_text(raw_text, filename)
    if not parsed.get("success"):
        return None, parsed

    kin = parsed.get("kinematics") or {}
    wa = parsed.get("work_area") or {}
    kin_summary = (
        f"X/Y {kin.get('max_rate_x_mm_min', 2000):.0f}×{kin.get('max_rate_y_mm_min', 2000):.0f} "
        f"Z{kin.get('max_rate_z_mm_min', 600):.0f} mm/min · "
        f"Accel {kin.get('accel_x_mm_s2', 150):.0f}/{kin.get('accel_y_mm_s2', 150):.0f}/{kin.get('accel_z_mm_s2', 50):.0f} mm/s²"
    )
    backup_entry = bucket_fs.save_machine_config_backup(
        mid,
        filename or "config.yaml",
        raw_text,
        meta={
            "format": parsed.get("format", ""),
            "source": source,
            "parsed_summary": kin_summary,
            "kinematics": kin,
            "work_area": wa,
        },
    )
    all_backups = bucket_fs.list_machine_config_backups(mid)

    raw_update: Dict[str, Any] = dict(extra_overrides or {})
    if parsed.get("firmware") and (not existing or source in ("upload", "paste", "live_controller", "restore")):
        raw_update.setdefault("firmware", parsed["firmware"])
    if apply_name and parsed.get("name"):
        raw_update["name"] = parsed["name"]
    elif not existing and parsed.get("name") and not raw_update.get("name"):
        raw_update["name"] = parsed["name"]
    if parsed.get("baudrate"):
        raw_update.setdefault("baudrate", parsed["baudrate"])
    if parsed.get("host"):
        raw_update.setdefault("host", parsed["host"])
    if parsed.get("net_port"):
        raw_update.setdefault("net_port", parsed["net_port"])
    if parsed.get("transport"):
        raw_update.setdefault("transport", parsed["transport"])
    if parsed.get("serial_port"):
        raw_update.setdefault("serial_port", parsed["serial_port"])

    if apply_work_area and wa:
        cur_wa = dict((existing or {}).get("work_area") or {})
        cur_wa.update(wa)
        raw_update["work_area"] = cur_wa
    if apply_work_area and parsed.get("z_probe"):
        cur_zp = dict((existing or {}).get("z_probe") or {})
        cur_zp.update(parsed["z_probe"])
        raw_update["z_probe"] = cur_zp
    if apply_kinematics and kin:
        cur_kin = dict((existing or {}).get("kinematics") or {})
        cur_kin.update(kin)
        raw_update["kinematics"] = cur_kin

    raw_update["config_import_meta"] = {
        "format": parsed.get("format", ""),
        "filename": backup_entry.get("filename", filename),
        "board": parsed.get("board", (existing or {}).get("config_import_meta", {}).get("board", "")),
        "last_imported_at": backup_entry.get("created_at", ""),
        "latest_backup_id": backup_entry.get("backup_id", ""),
        "latest_stored_name": backup_entry.get("stored_name", ""),
        "latest_bucket_url": backup_entry.get("bucket_url", ""),
        "backup_count": len(all_backups),
    }

    norm = MachineService.normalize_profile(raw_update, mid, existing=existing)
    if norm.get("is_default"):
        mcol.update_many({"_id": {"$ne": mid}}, {"$set": {"is_default": False}})
    if existing:
        mcol.update_one({"_id": mid}, {"$set": norm})
    else:
        mcol.insert_one(norm)

    mod = cnc_bridge.get_pipeline_module()
    machines = _get_seeded_machines(sync_pool=True)
    enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=False)
    saved = next((m for m in enriched if m.get("machine_id") == mid), norm)
    return saved, {"backup": backup_entry, "backups": all_backups, "parsed": parsed, "machines": enriched}


def _sync_draft_orders_costing(saved_cfg: Optional[Dict[str, Any]] = None) -> int:
    """Recalculate live estimated costing for all draft orders that already have scanned Gerber files."""
    curr_code, country, svc_charge, cfg = _get_account_currency_and_service()
    if saved_cfg is not None:
        cfg = QuotationService.normalize_config(saved_cfg)
        svc_charge = cfg.get("default_service_charge") or svc_charge
    updated_drafts = 0
    for d_ord in orders_col.find({"status": "draft"}):
        if not (d_ord.get("pcb_files") or {}).get("all_files"):
            continue
        d_pcb = d_ord.get("pcb_info") or {}
        d_phys = d_ord.get("physical_specs") or {}
        d_vis = d_ord.get("visual_specs") or {}
        d_dfm_m = (d_ord.get("dfm") or {}).get("metrics") or {}
        d_specs = {
            "dimensions_mm": d_phys.get("dimensions_mm") or {"width": 50.0, "height": 50.0},
            "quantity": int((d_pcb.get("batch") or {}).get("quantity", 5)),
            "layer_count": d_phys.get("layer_count", 2),
            "material": d_phys.get("material", "FR-4 Standard TG130-140"),
            "fabrication_method": d_pcb.get("fabrication_method", "CNC Milling"),
            "tool_used": d_pcb.get("tool_used", "KiCad"),
            "solder_mask_color": d_vis.get("solder_mask_color", "green"),
            "silkscreen_color": d_vis.get("silkscreen_color", "white"),
            "surface_finish": d_phys.get("surface_finish", "LeadFree_HASL"),
            "copper_weight": d_phys.get("copper_weight", "1oz"),
            "thickness_mm": d_phys.get("thickness_mm", 1.6),
            "min_drill_dia_mm": float(d_dfm_m.get("min_drill_dia_mm") or 0.8),
            "unique_drills_count": len(d_dfm_m.get("drill_diameters") or []),
            "total_holes": int(d_dfm_m.get("total_holes", 0)),
            "total_slots": int(d_dfm_m.get("total_slots", 0)),
            "distinct_designs": int(d_pcb.get("distinct_designs", 1)),
            "gold_fingers": bool(d_phys.get("gold_fingers", False)),
            "castellated_holes": bool(d_phys.get("castellated_holes", False)),
            "without_producer_mark": bool(d_pcb.get("without_producer_mark", False)),
            "custom_extras": list(d_phys.get("custom_extras") or []),
            "currency": curr_code,
            "country": country,
            "service_charge": svc_charge,
        }
        new_cost = QuotationService.calculate_rough_cost(d_specs, cfg)
        orders_col.update_one({"_id": d_ord["_id"]}, {"$set": {"costing": new_cost}})
        updated_drafts += 1
    return updated_drafts


def _extract_trailing_int(val: str) -> int:
    m = re.search(r"(\d+)$", str(val or ""))
    if m:
        num = int(m.group(1))
        if num < 100000:
            return num
    return 0


def _used_pcb_ids(exclude_order_id: Optional[str] = None) -> set:
    used = set()
    for ord_doc in orders_col.find():
        if exclude_order_id and (ord_doc.get("_id") == exclude_order_id or ord_doc.get("order_id") == exclude_order_id):
            continue
        pid = (ord_doc.get("pcb_info") or {}).get("pcb_id", "")
        if pid:
            used.add(str(pid).strip())
    if not exclude_order_id:
        for job_doc in jobs_col.find():
            for sh in job_doc.get("sheets", []):
                for u in sh.get("packed_units", []):
                    pid = str(u.get("pcb_id", "")).strip()
                    if pid:
                        used.add(pid)
    return used


def _used_order_ids() -> set:
    used = set()
    for d in orders_col.find():
        if d.get("_id"):
            used.add(str(d["_id"]))
        if d.get("order_id"):
            used.add(str(d["order_id"]))
    gerb_dir = bucket_fs.buckets.get("gerbers", "")
    if gerb_dir and os.path.isdir(gerb_dir):
        for name in os.listdir(gerb_dir):
            if os.path.isdir(os.path.join(gerb_dir, name)):
                used.add(name)
    return used


def _used_job_ids() -> set:
    used = set()
    for d in jobs_col.find():
        if d.get("_id"):
            used.add(str(d["_id"]))
        if d.get("job_id"):
            used.add(str(d["job_id"]))
    pkg_dir = bucket_fs.buckets.get("gcode_packages", "")
    if pkg_dir and os.path.isdir(pkg_dir):
        for name in os.listdir(pkg_dir):
            if os.path.isdir(os.path.join(pkg_dir, name)):
                used.add(name)
    return used


def _get_counter_doc() -> Dict[str, Any]:
    ccol = doc_db.get_collection("counters")
    return ccol.find_one({"_id": "id_sequences"}) or {"_id": "id_sequences", "pcb": 0, "order": 0, "job": 0}


def _save_counter_val(field: str, seq: int):
    ccol = doc_db.get_collection("counters")
    cur = ccol.find_one({"_id": "id_sequences"})
    if not cur:
        doc = {"_id": "id_sequences", "pcb": 0, "order": 0, "job": 0}
        doc[field] = seq
        ccol.insert_one(doc)
    else:
        ccol.update_one({"_id": "id_sequences"}, {"$set": {field: max(int(cur.get(field, 0)), seq)}})


def _get_next_pcb_id() -> str:
    with _ID_LOCK:
        used = _used_pcb_ids()
        seq = int(_get_counter_doc().get("pcb", 0))
        max_used = max([_extract_trailing_int(x) for x in used], default=0)
        cand = max(seq, max_used) + 1
        while f"PCB-{cand:04d}" in used:
            cand += 1
        return f"PCB-{cand:04d}"


def _allocate_unique_pcb_id(requested: str = "", exclude_order_id: Optional[str] = None) -> str:
    with _ID_LOCK:
        used = _used_pcb_ids(exclude_order_id=exclude_order_id)
        all_used = _used_pcb_ids()
        req = (requested or "").strip()
        if req and req not in used:
            # Also ensure sequential counter advances past any numeric PCB-XXXX
            req_num = _extract_trailing_int(req)
            if req.upper().startswith("PCB-") and req_num > 0:
                _save_counter_val("pcb", req_num)
            return req

        seq = int(_get_counter_doc().get("pcb", 0))
        max_used = max([_extract_trailing_int(x) for x in all_used], default=0)
        cand = max(seq, max_used) + 1
        while f"PCB-{cand:04d}" in all_used:
            cand += 1
        _save_counter_val("pcb", cand)
        return f"PCB-{cand:04d}"


def _allocate_unique_order_id(requested: str = "") -> str:
    with _ID_LOCK:
        used = _used_order_ids()
        req = (requested or "").strip()
        if req and req not in used:
            return req
        seq = int(_get_counter_doc().get("order", 0))
        max_used = max([_extract_trailing_int(x) for x in used], default=0)
        cand = max(seq, max_used) + 1
        while f"ORD-{cand:04d}" in used:
            cand += 1
        _save_counter_val("order", cand)
        return f"ORD-{cand:04d}"


def _allocate_unique_job_id() -> str:
    with _ID_LOCK:
        used = _used_job_ids()
        seq = int(_get_counter_doc().get("job", 0))
        max_used = max([_extract_trailing_int(x) for x in used], default=0)
        cand = max(seq, max_used) + 1
        while f"JOB-{cand:04d}" in used:
            cand += 1
        _save_counter_val("job", cand)
        return f"JOB-{cand:04d}"


def _get_next_job_id() -> str:
    return _allocate_unique_job_id()


def _decode_gerber_num(raw_num: str, int_digits: int, dec_digits: int, zero_mode: str, unit_scale: float) -> float:
    """Decode an RS-274X coordinate number into millimeters."""
    if "." in raw_num:
        return float(raw_num) * unit_scale
    sign = -1.0 if raw_num.startswith("-") else 1.0
    digits = raw_num.lstrip("+-")
    if not digits:
        return 0.0
    if zero_mode == "T":
        total_digits = int_digits + dec_digits
        if len(digits) < total_digits:
            digits = digits.ljust(total_digits, "0")
    return sign * int(digits) * (10.0 ** (-dec_digits)) * unit_scale


def _extract_gerber_bbox_mm(filepath: str) -> Optional[Tuple[float, float, float, float]]:
    """
    Extract exact (min_x, min_y, max_x, max_y) in millimeters from an RS-274X Gerber file.
    Ignores %...% parameter/format headers (%FSLAX..Y..*%) and G04 comments so header digits
    never pollute board coordinates, and supports modal X/Y moves and G02/G03 circular arcs.
    """
    if not filepath or not os.path.isfile(filepath):
        return None
    import math
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        unit_scale = 1.0
        zero_mode = "L"
        coord_abs = True
        int_x, dec_x = 4, 6
        int_y, dec_y = 4, 6
        cur_x, cur_y = 0.0, 0.0
        g_mode = 1
        last_d = 2
        xs: List[float] = []
        ys: List[float] = []

        re_fs = re.compile(r"FS([LT])?([AI])?X(\d)(\d)Y(\d)(\d)")
        re_g = re.compile(r"G0*([0-9]+)")
        re_x = re.compile(r"X([+-]?[0-9]+(?:\.[0-9]+)?)")
        re_y = re.compile(r"Y([+-]?[0-9]+(?:\.[0-9]+)?)")
        re_i = re.compile(r"I([+-]?[0-9]+(?:\.[0-9]+)?)")
        re_j = re.compile(r"J([+-]?[0-9]+(?:\.[0-9]+)?)")
        re_d = re.compile(r"D0*([0-9]+)")

        for ext, norm in re.findall(r"%([^%]*)%|([^%*]+)\*", content):
            if ext:
                for sub in ext.split("*"):
                    sub = sub.strip()
                    if not sub:
                        continue
                    if sub.startswith("FS"):
                        m_fs = re_fs.search(sub)
                        if m_fs:
                            if m_fs.group(1):
                                zero_mode = m_fs.group(1)
                            if m_fs.group(2):
                                coord_abs = (m_fs.group(2) == "A")
                            int_x, dec_x = int(m_fs.group(3)), int(m_fs.group(4))
                            int_y, dec_y = int(m_fs.group(5)), int(m_fs.group(6))
                    elif sub == "MOIN":
                        unit_scale = 25.4
                    elif sub == "MOMM":
                        unit_scale = 1.0
                continue

            cmd = (norm or "").strip()
            if not cmd or cmd.upper().startswith("G04") or cmd == "M02":
                continue

            for gm in re_g.findall(cmd):
                gv = int(gm)
                if gv in (1, 2, 3):
                    g_mode = gv
                elif gv == 70:
                    unit_scale = 25.4
                elif gv == 71:
                    unit_scale = 1.0
                elif gv == 90:
                    coord_abs = True
                elif gv == 91:
                    coord_abs = False

            mx = re_x.search(cmd)
            my = re_y.search(cmd)
            mi = re_i.search(cmd)
            mj = re_j.search(cmd)
            d_codes = [int(dc) for dc in re_d.findall(cmd)]
            d_op = next((dc for dc in reversed(d_codes) if dc in (1, 2, 3)), None)

            if not (mx or my or mi or mj) and d_op is None:
                continue

            if mx:
                dx = _decode_gerber_num(mx.group(1), int_x, dec_x, zero_mode, unit_scale)
                new_x = dx if coord_abs else (cur_x + dx)
            else:
                new_x = cur_x

            if my:
                dy = _decode_gerber_num(my.group(1), int_y, dec_y, zero_mode, unit_scale)
                new_y = dy if coord_abs else (cur_y + dy)
            else:
                new_y = cur_y

            i_val = _decode_gerber_num(mi.group(1), int_x, dec_x, zero_mode, unit_scale) if mi else 0.0
            j_val = _decode_gerber_num(mj.group(1), int_y, dec_y, zero_mode, unit_scale) if mj else 0.0

            eff_d = d_op if d_op is not None else (last_d if last_d in (1, 2) else 1)
            if d_op in (1, 2):
                last_d = d_op

            if eff_d == 1 and (mx or my or mi or mj or d_op == 1):
                xs.extend((cur_x, new_x))
                ys.extend((cur_y, new_y))
                if g_mode in (2, 3) and (i_val != 0.0 or j_val != 0.0):
                    xc = cur_x + i_val
                    yc = cur_y + j_val
                    r = math.hypot(i_val, j_val)
                    if r > 1e-6:
                        a0 = math.atan2(cur_y - yc, cur_x - xc)
                        a1 = math.atan2(new_y - yc, new_x - xc)
                        if math.hypot(new_x - cur_x, new_y - cur_y) < 1e-5:
                            sweep = -2.0 * math.pi if g_mode == 2 else 2.0 * math.pi
                        else:
                            if g_mode == 2 and a1 >= a0:
                                a1 -= 2.0 * math.pi
                            elif g_mode == 3 and a1 <= a0:
                                a1 += 2.0 * math.pi
                            sweep = a1 - a0
                        steps = max(12, int(math.ceil(abs(sweep) / (math.pi / 18.0))))
                        for s in range(1, steps):
                            ang = a0 + sweep * (s / steps)
                            xs.append(xc + r * math.cos(ang))
                            ys.append(yc + r * math.sin(ang))
            elif eff_d == 3:
                xs.append(new_x)
                ys.append(new_y)

            cur_x, cur_y = new_x, new_y

        if xs and ys:
            return (min(xs), min(ys), max(xs), max(ys))
    except Exception:
        pass
    return None


def _parse_outline_dimensions(
    order_dir: str,
    layer_map: Dict[str, Any],
    drills_map: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, float]]:
    """Allocate accurate PCB width & height (mm) automatically from Gerber/Drill files."""
    ol_file = (layer_map.get("outline") or {}).get("file")
    if ol_file:
        ol_path = os.path.join(order_dir, ol_file)
        bb = _extract_gerber_bbox_mm(ol_path)
        if bb:
            w = round(bb[2] - bb[0], 2)
            h = round(bb[3] - bb[1], 2)
            if w > 0.5 and h > 0.5:
                return {"width": w, "height": h}

    # Fallback 1: check KiCad .gbrjob GeneralSpecs.Size when no explicit outline stroke was found
    try:
        for fn in sorted(os.listdir(order_dir)):
            if fn.lower().endswith(".gbrjob"):
                with open(os.path.join(order_dir, fn), "r", encoding="utf-8", errors="ignore") as jf:
                    jdata = json.load(jf)
                sz = (jdata.get("GeneralSpecs") or {}).get("Size") or {}
                jx, jy = float(sz.get("X", 0) or 0), float(sz.get("Y", 0) or 0)
                if jx > 0.5 and jy > 0.5:
                    return {"width": round(jx, 2), "height": round(jy, 2)}
    except Exception:
        pass

    # Fallback 2: union bounding box across copper / mask / silkscreen Gerber layers
    all_xs: List[float] = []
    all_ys: List[float] = []
    for k in ("copper_top", "copper_bottom", "mask_top", "mask_bottom", "silkscreen_top", "silkscreen_bottom"):
        fn = (layer_map.get(k) or {}).get("file")
        if fn:
            bb = _extract_gerber_bbox_mm(os.path.join(order_dir, fn))
            if bb:
                all_xs.extend((bb[0], bb[2]))
                all_ys.extend((bb[1], bb[3]))
    if all_xs and all_ys:
        w = round(max(all_xs) - min(all_xs), 2)
        h = round(max(all_ys) - min(all_ys), 2)
        if w > 0.5 and h > 0.5:
            return {"width": w, "height": h}

    # Fallback 3: PyGerber bounding box across detected layers
    try:
        pb = GerberRasterRenderer._compute_bounds(order_dir, layer_map)
        if pb:
            w = round(float(pb[2] - pb[0]), 2)
            h = round(float(pb[3] - pb[1]), 2)
            if w > 0.5 and h > 0.5:
                return {"width": w, "height": h}
    except Exception:
        pass

    # Fallback 4: Excellon drill holes span
    if drills_map:
        holes = GerberRasterRenderer._parse_excellon_holes(order_dir, drills_map)
        if holes:
            hx = [h[0] for h in holes]
            hy = [h[1] for h in holes]
            w = round(max(hx) - min(hx), 2)
            h = round(max(hy) - min(hy), 2)
            if w > 0.5 and h > 0.5:
                return {"width": w, "height": h}

    return None


def _detect_gerber_layers(files: List[str]) -> Dict[str, Any]:
    layers = {
        "outline": {"file": None, "present": False},
        "copper_top": {"file": None, "present": False},
        "copper_bottom": {"file": None, "present": False},
        "mask_top": {"file": None, "present": False},
        "mask_bottom": {"file": None, "present": False},
        "silkscreen_top": {"file": None, "present": False},
        "silkscreen_bottom": {"file": None, "present": False},
    }
    for fn in files:
        fn_l = fn.lower()
        if any(k in fn_l for k in ("edge_cuts", "boardoutline", ".gko", ".gm1")) and not layers["outline"]["present"]:
            layers["outline"] = {"file": fn, "present": True}
        elif any(k in fn_l for k in ("f_cu", "toplayer", ".gtl")) and not layers["copper_top"]["present"]:
            layers["copper_top"] = {"file": fn, "present": True}
        elif any(k in fn_l for k in ("b_cu", "bottomlayer", ".gbl")) and not layers["copper_bottom"]["present"]:
            layers["copper_bottom"] = {"file": fn, "present": True}
        elif any(k in fn_l for k in ("f_mask", "topsoldermask", ".gts")) and not layers["mask_top"]["present"]:
            layers["mask_top"] = {"file": fn, "present": True}
        elif any(k in fn_l for k in ("b_mask", "bottomsoldermask", ".gbs")) and not layers["mask_bottom"]["present"]:
            layers["mask_bottom"] = {"file": fn, "present": True}
        elif any(k in fn_l for k in ("f_silk", "topsilkscreen", ".gto")) and not layers["silkscreen_top"]["present"]:
            layers["silkscreen_top"] = {"file": fn, "present": True}
        elif any(k in fn_l for k in ("b_silk", "bottomsilkscreen", ".gbo")) and not layers["silkscreen_bottom"]["present"]:
            layers["silkscreen_bottom"] = {"file": fn, "present": True}
    return layers


def _detect_drill_files(files: List[str]) -> Dict[str, Any]:
    drills = {}
    ordered = sorted(
        files,
        key=lambda f: (
            1 if any(k in f.lower() for k in ("via", "slot")) else 0,
            0 if f.lower().endswith((".drl", ".xln", ".exc")) else 1,
            f.lower(),
        ),
    )
    for fn in ordered:
        fn_l = fn.lower()
        if "drl_map" in fn_l or "drill_report" in fn_l:
            continue
        if fn_l.endswith((".drl", ".xln", ".exc")) or ("drill" in fn_l and fn_l.endswith(".txt")):
            is_npth = any(k in fn_l for k in ("npth", "non_plated", "nonplated"))
            base_role = "npth" if is_npth else "pth"
            role = base_role
            idx = 2
            while role in drills:
                role = f"{base_role}_{idx}"
                idx += 1
            drills[role] = {"file": fn, "plated": (base_role == "pth")}
    return drills


def _sync_existing_orders_from_gerbers():
    """Ensure persisted non-cancelled orders carry exact Gerber-allocated dimensions & up-to-date draft costing."""
    gerbers_root = bucket_fs.buckets.get("gerbers", "")
    thumbs_dir = bucket_fs.buckets.get("thumbnails", "")
    curr_code, country, svc_charge, cfg = _get_account_currency_and_service()
    for ord_doc in orders_col.find({}):
        if ord_doc.get("status") == "cancelled":
            continue
        oid = ord_doc.get("_id")
        if not oid or not gerbers_root:
            continue
        order_dir = os.path.join(gerbers_root, oid)
        if not os.path.isdir(order_dir):
            continue
        all_files: List[str] = []
        for root, _, files in os.walk(order_dir):
            for fn in files:
                all_files.append(os.path.relpath(os.path.join(root, fn), order_dir))
        if not all_files:
            continue
        phys = dict(ord_doc.get("physical_specs") or {})
        if phys.get("auto_dims") is False:
            continue
        lmap = _detect_gerber_layers(all_files)
        dmap = _detect_drill_files(all_files)
        pf_cur = dict(ord_doc.get("pcb_files") or {})
        if dmap and pf_cur.get("drills") != dmap:
            pf_cur["drills"] = dmap
            orders_col.update_one({"_id": oid}, {"$set": {"pcb_files": pf_cur}})
        parsed = _parse_outline_dimensions(order_dir, lmap, dmap)
        if not parsed:
            continue
        old_dims = phys.get("dimensions_mm") or {}
        if old_dims == parsed and phys.get("gerber_dimensions_mm") == parsed:
            continue
        phys["dimensions_mm"] = parsed
        phys["gerber_dimensions_mm"] = parsed
        phys["auto_dims"] = True
        upd: Dict[str, Any] = {"physical_specs": phys}

        if ord_doc.get("status") == "draft":
            pcb = ord_doc.get("pcb_info") or {}
            vis = ord_doc.get("visual_specs") or {}
            dfm_m = (ord_doc.get("dfm") or {}).get("metrics") or {}
            upd["costing"] = QuotationService.calculate_rough_cost({
                "dimensions_mm": parsed,
                "quantity": int((pcb.get("batch") or {}).get("quantity", 5)),
                "layer_count": phys.get("layer_count", 2),
                "material": phys.get("material", "FR-4 Standard TG130-140"),
                "fabrication_method": pcb.get("fabrication_method", "CNC Milling"),
                "tool_used": pcb.get("tool_used", "KiCad"),
                "solder_mask_color": vis.get("solder_mask_color", "green"),
                "silkscreen_color": vis.get("silkscreen_color", "white"),
                "surface_finish": phys.get("surface_finish", "LeadFree_HASL"),
                "copper_weight": phys.get("copper_weight", "1oz"),
                "thickness_mm": phys.get("thickness_mm", 1.6),
                "min_drill_dia_mm": float(dfm_m.get("min_drill_dia_mm") or 0.8),
                "unique_drills_count": len(dfm_m.get("drill_diameters") or []),
                "total_holes": int(dfm_m.get("total_holes", 0)),
                "total_slots": int(dfm_m.get("total_slots", 0)),
                "distinct_designs": int(pcb.get("distinct_designs", 1)),
                "gold_fingers": bool(phys.get("gold_fingers", False)),
                "castellated_holes": bool(phys.get("castellated_holes", False)),
                "without_producer_mark": bool(pcb.get("without_producer_mark", False)),
                "custom_extras": list(phys.get("custom_extras") or []),
                "currency": curr_code,
                "country": country,
                "service_charge": svc_charge,
            }, cfg)
        if thumbs_dir:
            brect = GerberRasterRenderer.get_cached_outline_rect_px(thumbs_dir, oid)
            if brect:
                pf = dict(ord_doc.get("pcb_files") or {})
                pf["board_rect_px"] = brect
                upd["pcb_files"] = pf
        orders_col.update_one({"_id": oid}, {"$set": upd})


_sync_existing_orders_from_gerbers()
_sync_draft_orders_costing()


def _detect_gerber_units(order_dir: str, layer_map: Dict[str, Any], drills_map: Dict[str, Any]) -> str:
    """Detect native coordinate units ('mm' or 'inch') from Gerber / Excellon headers."""
    candidates = []
    for k in ("outline", "copper_top", "copper_bottom", "mask_top"):
        fn = (layer_map.get(k) or {}).get("file")
        if fn:
            candidates.append(fn)
    for fn in candidates:
        fp = os.path.join(order_dir, fn)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                head = f.read(4096)
            if "%MOIN" in head:
                return "inch"
            if "%MOMM" in head:
                return "mm"
        except Exception:
            pass
    for _, dv in (drills_map or {}).items():
        fn = dv.get("file") if isinstance(dv, dict) else None
        if fn and os.path.isfile(os.path.join(order_dir, fn)):
            try:
                with open(os.path.join(order_dir, fn), "r", encoding="utf-8", errors="ignore") as f:
                    head = f.read(2048).upper()
                if "METRIC" in head:
                    return "mm"
                if "INCH" in head:
                    return "inch"
            except Exception:
                pass
    return "mm"


def _calc_pct(done: int, total: int) -> int:
    if done <= 0 or total <= 0:
        return 0
    if done >= total:
        return 100
    return max(1, min(99, round((done / total) * 100)))


def _recompute_job_progress_and_sync_orders(job_doc: Dict[str, Any], force_status: Optional[str] = None) -> Dict[str, Any]:
    """Recompute each Sheet's % & status, overall Job % & status, and sync referenced Orders."""
    sheets = job_doc.get("sheets", [])
    total_ops = 0
    done_ops = 0
    sheet_summaries = {}

    for sh in sheets:
        ops = sh.get("operations", [])
        sh_total = len(ops)
        sh_done = sum(1 for o in ops if o.get("completed"))
        total_ops += sh_total
        done_ops += sh_done

        sh_pct = _calc_pct(sh_done, sh_total)
        cur_sh_status = sh.get("status", "waiting_list")
        if force_status in ("testing_inspection", "shipping", "done"):
            sh_status = force_status
            if force_status == "done":
                sh_pct = 100
        elif sh_done == 0:
            sh_status = "waiting_list"
        elif sh_pct == 100:
            sh_status = cur_sh_status if cur_sh_status in ("shipping", "done") else "testing_inspection"
        else:
            sh_status = "in_production"

        board_unit_status = "completed" if sh_status == "done" else sh_status
        sh["progress_percent"] = sh_pct
        sh["status"] = sh_status
        for u in sh.get("packed_units", []):
            u["unit_status"] = board_unit_status
        sheet_summaries[sh["sheet_id"]] = {"status": sh_status, "progress_percent": sh_pct}

    job_pct = _calc_pct(done_ops, total_ops)
    if force_status:
        job_status = force_status
        if force_status == "done":
            job_pct = 100
    else:
        cur_job_status = job_doc.get("status", "waiting_list")
        if done_ops == 0:
            job_status = "waiting_list"
        elif job_pct == 100:
            job_status = cur_job_status if cur_job_status in ("shipping", "done") else "testing_inspection"
        else:
            job_status = "in_production"

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
    job_doc["progress_percent"] = job_pct
    job_doc["status"] = job_status
    job_updates: Dict[str, Any] = {
        "sheets": sheets,
        "progress_percent": job_pct,
        "status": job_status,
    }
    if job_status == "shipping" and not job_doc.get("shipped_at"):
        job_doc["shipped_at"] = now_iso
        job_updates["shipped_at"] = now_iso
    elif job_status == "done" and not job_doc.get("completed_at"):
        job_doc["completed_at"] = now_iso
        job_updates["completed_at"] = now_iso

    jobs_col.update_one(
        {"_id": job_doc["_id"]},
        {"$set": job_updates},
    )

    # Map every unit_id (board) to its current sheet-derived board status
    board_status_by_order: Dict[str, Dict[str, str]] = {}
    for sh in sheets:
        for u in sh.get("packed_units", []):
            oid_u = u.get("order_id")
            uid_u = u.get("unit_id")
            if oid_u and uid_u:
                board_status_by_order.setdefault(oid_u, {})[uid_u] = u.get("unit_status", "waiting_list")

    default_order_board_status = "completed" if job_status == "done" else job_status
    for oid in job_doc.get("order_ids", []):
        existing_ord = orders_col.find_one({"_id": oid}) or {}
        unit_ids = existing_ord.get("unit_ids") or []
        order_board_map = dict(board_status_by_order.get(oid, {}))
        for uid in unit_ids:
            order_board_map.setdefault(uid, default_order_board_status)
        if job_status in ("shipping", "done"):
            # Ensure all boards in shipment / completed job orders match job completion stage
            target_b_status = "completed" if job_status == "done" else "shipping"
            order_board_map = {uid: target_b_status for uid in (order_board_map.keys() or unit_ids)}

        updates: Dict[str, Any] = {
            "job_status": job_status,
            "job_progress": job_pct,
            "sheet_statuses": sheet_summaries,
            "unit_statuses": order_board_map,
        }
        if job_status == "done":
            updates["status"] = "completed"
            if not existing_ord.get("completed_at"):
                updates["completed_at"] = now_iso
        elif job_status == "shipping":
            updates["status"] = "shipping"
            if not existing_ord.get("shipped_at"):
                updates["shipped_at"] = now_iso
        else:
            if existing_ord.get("status") in ("shipping", "completed"):
                updates["status"] = "in_production"
        orders_col.update_one({"_id": oid}, {"$set": updates})

    return job_doc


def _sync_all_jobs_to_orders() -> int:
    """Reconcile all persisted jobs, sheets, boards (packed_units), and linked orders."""
    synced = 0
    for job_doc in jobs_col.find():
        cur_status = job_doc.get("status")
        force = cur_status if cur_status in ("testing_inspection", "shipping", "done") else None
        _recompute_job_progress_and_sync_orders(job_doc, force_status=force)
        synced += 1
    return synced


class WebAppHandler(http.server.BaseHTTPRequestHandler):
    server_version = "KiBlocksPCBFab/3.0"

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path.rstrip("/")
        query = urllib.parse.parse_qs(url.query)

        if path.startswith("/static/"):
            self._serve_static(path[8:])
            return

        if path.startswith("/bucket/thumbnail/"):
            thumb_name = urllib.parse.unquote(path[18:])
            p = bucket_fs.get_file_path("thumbnails", thumb_name)
            if p:
                self._serve_file(p, "image/png")
            else:
                self._send_json(404, {"error": "Thumbnail not found"})
            return

        if path.startswith("/bucket/heightmap/"):
            rel_hm = urllib.parse.unquote(path[18:]).strip("/")
            hm_root = os.path.abspath(bucket_fs.buckets["heightmaps"])
            p = os.path.abspath(os.path.join(hm_root, rel_hm))
            if p.startswith(hm_root) and os.path.isfile(p):
                mime = "application/json; charset=utf-8" if rel_hm.lower().endswith(".json") else "text/plain; charset=utf-8"
                self._serve_file(p, mime)
            else:
                self._send_json(404, {"error": "Heightmap bucket asset not found"})
            return

        if path.startswith("/bucket/machine_config/"):
            rest = urllib.parse.unquote(path[22:]).strip("/")
            parts = rest.split("/", 1)
            if len(parts) == 2:
                mid, stored_fn = parts
                p = bucket_fs.get_machine_config_backup_path(mid, stored_fn)
                if p:
                    if query.get("download", ["0"])[0] in ("1", "true", "yes"):
                        self._serve_download(p, stored_fn)
                    else:
                        self._serve_file(p, "text/plain; charset=utf-8")
                    return
            self._send_json(404, {"error": "Machine config backup not found"})
            return

        if path.startswith("/bucket/job/"):
            rest = urllib.parse.unquote(path[12:])
            parts = rest.split("/", 2)
            if len(parts) == 3 and parts[1] in ("guides", "svg", "gcode", "leveled"):
                job_id, subdir, rel_fn = parts
                p = bucket_fs.get_job_asset_path(job_id, subdir, rel_fn)
                if p:
                    mime = "text/plain; charset=utf-8"
                    if rel_fn.lower().endswith(".html"):
                        if subdir == "guides" and rel_fn.lower() == "index.html":
                            JobPanelizerService.ensure_dispatch_bulk_controls(p, job_id)
                        mime = "text/html; charset=utf-8"
                    elif rel_fn.lower().endswith(".svg"):
                        mime = "image/svg+xml"
                    elif rel_fn.lower().endswith(".json"):
                        mime = "application/json; charset=utf-8"
                    self._serve_file(p, mime)
                    return
            self._send_json(404, {"error": "Job bucket asset not found"})
            return

        if path.startswith("/bucket/download/gerbers/"):
            order_id = urllib.parse.unquote(path[25:])
            zip_p = bucket_fs.bundle_order_gerbers_zip(order_id)
            if zip_p and os.path.isfile(zip_p):
                self._serve_download(zip_p, f"{order_id}_gerbers.zip")
            else:
                self._send_json(404, {"error": "Gerber ZIP not available"})
            return

        if path.startswith("/bucket/download/gcode/"):
            job_id = urllib.parse.unquote(path[23:])
            zip_p = bucket_fs.bundle_job_gcode_zip(job_id)
            if zip_p and os.path.isfile(zip_p):
                self._serve_download(zip_p, f"{job_id}_gcode.zip")
            else:
                self._send_json(404, {"error": "G-code ZIP not available"})
            return

        if path in ("", "/index.html", "/dashboard", "/orders", "/jobs", "/quotation", "/account", "/backup", "/personalization"):
            self._serve_index()
            return

        if path == "/api/orders":
            orders = orders_col.find(sort=[("created_at", -1)])
            self._send_json(200, {"orders": orders})
            return

        if path == "/api/orders/next_pcb_id":
            self._send_json(200, {"pcb_id": _get_next_pcb_id()})
            return

        if path.startswith("/api/orders/"):
            order_id = urllib.parse.unquote(path[12:])
            ord_doc = orders_col.find_one({"_id": order_id})
            if ord_doc:
                self._send_json(200, {"order": ord_doc})
            else:
                self._send_json(404, {"error": "Order not found"})
            return

        if path == "/api/jobs":
            jobs = jobs_col.find(sort=[("created_at", -1)])
            self._send_json(200, {"jobs": jobs})
            return

        if path == "/api/jobs/estimate_time":
            jid = (query.get("job_id", [""])[0]).strip()
            mid = (query.get("machine_id", [""])[0]).strip()
            job = jobs_col.find_one({"_id": jid}) or jobs_col.find_one({"job_id": jid})
            if not job:
                self._send_json(404, {"success": False, "error": f"Job '{jid}' not found."})
                return
            machines = _get_seeded_machines(sync_pool=True)
            eff_mid = mid or job.get("assigned_machine_id") or ""
            mprof = next((m for m in machines if m.get("machine_id") == eff_mid or m.get("_id") == eff_mid), None)
            if not mprof:
                mprof = next((m for m in machines if m.get("is_default")), machines[0] if machines else None)
            res_t = _recompute_job_time_for_machine(job, mprof, update_db=False)
            self._send_json(200, {"success": True, "job_id": jid, **res_t})
            return

        if path.startswith("/api/jobs/"):
            job_id = urllib.parse.unquote(path[10:])
            job = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
            if job:
                self._send_json(200, {"job": job})
            else:
                self._send_json(404, {"error": "Job not found"})
            return

        if path == "/api/quotation_config":
            currency, country, _, cfg = _get_account_currency_and_service()
            price_labels = QuotationService.get_option_price_labels(cfg, currency)
            self._send_json(200, {
                "config": cfg,
                "currencies": QuotationService.CURRENCY_RATES_FROM_LKR,
                "active_currency": currency,
                "active_country": country,
                "price_labels": price_labels,
            })
            return

        if path == "/api/theme":
            prefs = theme_col.find_one({"_id": "user_theme_prefs"}) or {}
            eff_theme = ThemeService.get_effective_theme(prefs, time.localtime().tm_hour)
            self._send_json(200, {"theme": eff_theme, "prefs": prefs, "defaults": ThemeService.DEFAULT_THEMES})
            return

        if path == "/api/account":
            acc = account_col.find_one({"_id": "workshop_account"}) or {}
            acc["active_db_backend"] = doc_db.backend_label
            self._send_json(200, {"account": acc})
            return

        if path == "/api/machines":
            probe = query.get("probe", ["0"])[0] in ("1", "true", "yes")
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=probe)
            self._send_json(200, {
                "machines": enriched,
                "firmwares": FIRMWARE_CATALOG,
                "ports": mod.list_cnc_usb_ports(),
                "default_machine_id": mod.CNC_POOL.default_machine_id,
            })
            return

        if path.startswith("/api/machines/"):
            rest = urllib.parse.unquote(path[14:]).strip("/")
            if rest.endswith("/backups"):
                mid = rest[:-8].strip("/")
                machines = _get_seeded_machines(sync_pool=False)
                m = next((x for x in machines if x.get("machine_id") == mid or x.get("_id") == mid), None)
                if not m:
                    self._send_json(404, {"success": False, "error": "Machine not found"})
                    return
                backups = bucket_fs.list_machine_config_backups(mid)
                self._send_json(200, {
                    "success": True,
                    "machine_id": mid,
                    "kinematics": m.get("kinematics") or {},
                    "config_import_meta": m.get("config_import_meta") or {},
                    "backups": backups,
                })
                return
            mid = rest
            probe = query.get("probe", ["0"])[0] in ("1", "true", "yes")
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=probe)
            m = next((x for x in enriched if x.get("machine_id") == mid or x.get("_id") == mid), None)
            if m:
                self._send_json(200, {"machine": m})
            else:
                self._send_json(404, {"error": "Machine not found"})
            return

        if path == "/api/tooling":
            tools, plans, routines = _get_seeded_tooling()
            machines = _get_seeded_machines(sync_pool=False)
            self._send_json(200, {
                "tools": tools,
                "plans": plans,
                "routines": routines,
                "machines": machines,
                "categories": TOOL_CATEGORIES,
                "roles": TOOL_SLOT_ROLES,
                "stage_catalog": DEFAULT_PROCESS_STAGES,
                "routine_step_types": ROUTINE_STEP_TYPES,
                "default_plan_id": next((p.get("plan_id") for p in plans if p.get("is_default")), plans[0].get("plan_id") if plans else "PLAN-0001"),
            })
            return

        if path == "/api/routines":
            _, _, routines = _get_seeded_tooling()
            mid_filter = (query.get("machine_id", [""])[0]).strip()
            if mid_filter:
                filtered = [
                    r for r in routines
                    if not r.get("machine_ids") or mid_filter in (r.get("machine_ids") or [])
                ]
            else:
                filtered = routines
            self._send_json(200, {"routines": filtered, "step_types": ROUTINE_STEP_TYPES})
            return

        if path == "/api/backup/status":
            total_bytes = 0
            file_count = 0
            for root, _, files in os.walk(STORAGE_DIR):
                for fn in files:
                    file_count += 1
                    try:
                        total_bytes += os.path.getsize(os.path.join(root, fn))
                    except Exception:
                        pass
            jobs = jobs_col.find()
            sheets_count = sum(len(j.get("sheets", [])) for j in jobs)
            machines_count = len(_get_seeded_machines(sync_pool=False))
            machine_backups_count = bucket_fs.count_machine_config_backups()
            tools, plans, routines = _get_seeded_tooling()
            self._send_json(200, {
                "orders_count": orders_col.count_documents(),
                "jobs_count": len(jobs),
                "machines_count": machines_count,
                "machine_backups_count": machine_backups_count,
                "tools_count": len(tools),
                "plans_count": len(plans),
                "routines_count": len(routines),
                "sheets_count": sheets_count,
                "storage_files": file_count,
                "storage_bytes": total_bytes,
                "db_backend": doc_db.backend_label,
                "data_dir": DATA_DIR,
                "buckets_dir": BUCKETS_DIR,
            })
            return

        if path.startswith("/api/backup/collection/"):
            col_name = path[23:]
            if col_name not in ("orders", "jobs", "machines", "tools", "process_plans", "routines", "quotation_config", "themes", "account"):
                self._send_json(404, {"error": "Unknown collection"})
                return
            col = doc_db.get_collection(col_name)
            docs = col.find()
            payload = json.dumps(docs, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{col_name}_export.json"')
            self.send_header("Content-Length", str(len(payload)))
            if self._safe_end_headers():
                self._safe_write(payload)
            return

        if path == "/api/backup/export":
            backup_zip = os.path.join(STORAGE_DIR, f"pcbtogcode_backup_{int(time.time())}.zip")
            with zipfile.ZipFile(backup_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                for sub in ("data", "buckets"):
                    sub_dir = os.path.join(STORAGE_DIR, sub)
                    if os.path.isdir(sub_dir):
                        for root, _, files in os.walk(sub_dir):
                            for fn in files:
                                fp = os.path.join(root, fn)
                                arc = os.path.relpath(fp, STORAGE_DIR)
                                zf.write(fp, arc)
            self._serve_download(backup_zip, os.path.basename(backup_zip))
            try:
                os.remove(backup_zip)
            except Exception:
                pass
            return

        # ── CNC / FluidNC / Peripheral Bridge GET endpoints (for embedded Job View) ──
        if self._handle_cnc_get(path, query):
            return

        self._send_json(404, {"error": "Not Found"})

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path.rstrip("/")

        if self._handle_cnc_post(path):
            return

        state = self._read_json_body()

        if path == "/api/orders/preview_folder":
            raw_folder = (state.get("folder_name") or "").strip() or "."
            src_folder = os.path.abspath(raw_folder if os.path.isabs(raw_folder) else os.path.join(BASE_DIR, raw_folder))
            if not os.path.isdir(src_folder):
                self._send_json(404, {"success": False, "error": f"Folder '{raw_folder}' not found on server."})
                return

            ignored_dirs = {".git", "pcb_env", "storage", "__pycache__", "node_modules", ".agents"}
            subfolders: List[Dict[str, Any]] = []
            rel_files: List[str] = []

            for entry in sorted(os.listdir(src_folder)):
                if entry.startswith(".") or entry in ignored_dirs:
                    continue
                ep = os.path.join(src_folder, entry)
                if os.path.isdir(ep):
                    try:
                        child_names = [f for f in os.listdir(ep) if os.path.isfile(os.path.join(ep, f)) and not f.startswith(".")]
                    except Exception:
                        child_names = []
                    pcb_cnt = sum(1 for f in child_names if os.path.splitext(f.lower())[1] in (".gbr", ".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gbo", ".gko", ".gm1", ".drl", ".xln", ".zip"))
                    subfolders.append({
                        "name": entry,
                        "path": os.path.relpath(ep, BASE_DIR) if ep.startswith(BASE_DIR + os.sep) else ep,
                        "files_count": len(child_names),
                        "pcb_files_count": pcb_cnt,
                    })
                elif os.path.isfile(ep):
                    rel_files.append(entry)

            layer_map = self._detect_layers(rel_files)
            drills_map = self._detect_drills(rel_files)
            preview_payload = self._build_folder_manifest(
                src_folder, rel_files, layer_map, drills_map,
                import_type="folder",
                source_label=raw_folder,
            )
            preview_payload["subfolders"] = subfolders
            preview_payload["resolved_path"] = src_folder
            preview_payload["display_path"] = "." if src_folder == BASE_DIR else (
                "./" + os.path.relpath(src_folder, BASE_DIR) if src_folder.startswith(BASE_DIR + os.sep) else src_folder
            )
            preview_payload["layers"] = layer_map
            preview_payload["drills"] = drills_map
            preview_payload["success"] = True
            self._send_json(200, preview_payload)
            return

        if path == "/api/orders/file_snippet":
            order_id = (state.get("order_id") or "").strip()
            raw_folder = (state.get("folder_name") or "").strip()
            req_file = (state.get("stored_file") or state.get("file") or "").strip()
            if not req_file:
                self._send_json(400, {"success": False, "error": "Missing file path."})
                return
            if order_id:
                base_dir = os.path.abspath(bucket_fs.create_order_folder(order_id))
            elif raw_folder:
                base_dir = os.path.abspath(raw_folder if os.path.isabs(raw_folder) else os.path.join(BASE_DIR, raw_folder))
            else:
                self._send_json(400, {"success": False, "error": "Missing order_id or folder_name."})
                return

            target = os.path.abspath(os.path.join(base_dir, req_file))
            if not (target == base_dir or target.startswith(base_dir + os.sep)) or not os.path.isfile(target):
                # Also try matching by basename inside base_dir
                alt = os.path.abspath(os.path.join(base_dir, os.path.basename(req_file)))
                if alt.startswith(base_dir + os.sep) and os.path.isfile(alt):
                    target = alt
                else:
                    self._send_json(404, {"success": False, "error": "File not found."})
                    return

            size_b = os.path.getsize(target)
            with open(target, "rb") as f:
                raw_bytes = f.read(4096)
            if b"\x00" in raw_bytes[:512]:
                snippet = f"[Binary file: {os.path.basename(target)}, {size_b} bytes]"
                truncated = False
            else:
                text = raw_bytes.decode("utf-8", errors="replace")
                lines = text.splitlines()
                snippet = "\n".join(lines[:60])
                truncated = size_b > 4096 or len(lines) > 60
            self._send_json(200, {
                "success": True,
                "file": os.path.basename(target),
                "size_bytes": size_b,
                "snippet": snippet,
                "truncated": truncated,
            })
            return

        if path == "/api/orders/scan_preview":
            with _ID_LOCK:
                existing_id = (state.get("order_id") or "").strip()
                existing = orders_col.find_one({"_id": existing_id}) if existing_id else None
                order_id = existing["_id"] if existing else _allocate_unique_order_id()

                order_dir = bucket_fs.create_order_folder(order_id)
                for fn in os.listdir(order_dir):
                    fp = os.path.join(order_dir, fn)
                    if os.path.isdir(fp):
                        shutil.rmtree(fp, ignore_errors=True)
                    else:
                        os.remove(fp)

                ok, err_msg, rel_map, source_label = self._ingest_order_files(order_id, order_dir, state)
                if not ok:
                    if not existing:
                        bucket_fs.delete_order_files(order_id)
                    self._send_json(400, {"success": False, "error": err_msg})
                    return

                state["_rel_map"] = rel_map
                state["_source_label"] = source_label
                state["_import_type"] = state.get("import_type", "")
                if existing and existing.get("created_at"):
                    state["_preserved_created_at"] = existing["created_at"]

                req_pcb_id = (state.get("pcb_id") or "").strip() or (
                    (existing.get("pcb_info") or {}).get("pcb_id", "") if existing else ""
                )
                state["pcb_id"] = _allocate_unique_pcb_id(req_pcb_id, exclude_order_id=order_id if existing else None)

                target_status = existing.get("status", "draft") if existing else "draft"
                if target_status == "cancelled":
                    target_status = "draft"

                doc, price_labels = self._build_and_analyze_order(
                    order_id, order_dir, state,
                    status=target_status,
                    render_thumbnail=False,
                )
                if existing:
                    orders_col.update_one({"_id": order_id}, {"$set": doc})
                else:
                    orders_col.insert_one(doc)
                self._send_json(200, {"success": True, "order": doc, "price_labels": price_labels})
                return

        if path == "/api/orders/estimate_cost":
            order_id = (state.get("order_id") or "").strip()
            order_dir = bucket_fs.create_order_folder(order_id) if order_id else ""
            existing = orders_col.find_one({"_id": order_id}) if order_id else None
            has_files = bool(order_dir and os.path.isdir(order_dir) and os.listdir(order_dir))
            if not order_id or (not has_files and not existing):
                self._send_json(400, {"success": False, "error": "Scan Gerber files first to live-preview board look & pricing."})
                return

            if not state.get("pcb_id"):
                state["pcb_id"] = (existing.get("pcb_info") or {}).get("pcb_id") if existing else _get_next_pcb_id()
            if existing and existing.get("created_at"):
                state["_preserved_created_at"] = existing["created_at"]
            if existing and not state.get("_cached_kicad_layers"):
                state["_cached_kicad_layers"] = (existing.get("pcb_files") or {}).get("kicad_layers")
            rerender = bool(state.get("rerender_preview", False))
            doc, price_labels = self._build_and_analyze_order(
                order_id, order_dir, state,
                status=existing.get("status", "draft") if existing else "draft",
                render_thumbnail=False,
                render_kicad=False,
                render_final=rerender,
                cached_order=existing,
            )
            # Persist live spec changes immediately to DB when in draft so nothing is ever lost
            if not existing:
                orders_col.insert_one(doc)
            elif existing.get("status") == "draft":
                orders_col.update_one({"_id": order_id}, {"$set": doc})
            self._send_json(200, {"success": True, "order": doc, "price_labels": price_labels})
            return

        if path in ("/api/orders/save_draft", "/api/orders/create"):
            with _ID_LOCK:
                req_oid = (state.get("order_id") or "").strip()
                existing = orders_col.find_one({"_id": req_oid}) if req_oid else None
                order_id = existing["_id"] if existing else _allocate_unique_order_id(req_oid)
                order_dir = bucket_fs.create_order_folder(order_id)
                allow_empty = bool(state.get("allow_empty_draft", False))
                if not os.listdir(order_dir) and not allow_empty:
                    ok, err_msg, rel_map, source_label = self._ingest_order_files(order_id, order_dir, state)
                    if not ok:
                        bucket_fs.delete_order_files(order_id)
                        self._send_json(400, {"success": False, "error": err_msg})
                        return
                    state["_rel_map"] = rel_map
                    state["_source_label"] = source_label
                    state["_import_type"] = state.get("import_type", "")

                if existing and state.get("auto_save") and existing.get("status", "draft") != "draft":
                    self._send_json(200, {"success": True, "order": existing, "skipped_non_draft": True})
                    return
                req_pid = (state.get("pcb_id") or "").strip() or (
                    (existing.get("pcb_info") or {}).get("pcb_id", "") if existing else ""
                )
                state["pcb_id"] = _allocate_unique_pcb_id(req_pid, exclude_order_id=order_id if existing else None)
                if existing and existing.get("created_at"):
                    state["_preserved_created_at"] = existing["created_at"]
                if existing and not state.get("_cached_kicad_layers"):
                    state["_cached_kicad_layers"] = (existing.get("pcb_files") or {}).get("kicad_layers")

                should_render_final = (not bool(state.get("auto_save"))) and bool(os.listdir(order_dir))
                doc, price_labels = self._build_and_analyze_order(
                    order_id, order_dir, state, status="draft", render_thumbnail=False, render_kicad=False, render_final=should_render_final, cached_order=existing
                )
                if existing:
                    orders_col.update_one({"_id": order_id}, {"$set": doc})
                else:
                    orders_col.insert_one(doc)
                self._send_json(200, {"success": True, "order": doc, "price_labels": price_labels})
                return

        if path == "/api/orders/confirm_verify":
            with _ID_LOCK:
                order_id = (state.get("order_id") or "").strip()
                if not order_id:
                    self._send_json(400, {"success": False, "error": "Missing order_id"})
                    return
                order_dir = bucket_fs.create_order_folder(order_id)
                existing = orders_col.find_one({"_id": order_id})
                if not existing and not os.listdir(order_dir):
                    self._send_json(404, {"success": False, "error": "Scanned Order files not found"})
                    return

                req_pid = (state.get("pcb_id") or "").strip() or (
                    (existing.get("pcb_info") or {}).get("pcb_id", "") if existing else ""
                )
                state["pcb_id"] = _allocate_unique_pcb_id(req_pid, exclude_order_id=order_id if existing else None)
                if existing and existing.get("created_at"):
                    state["_preserved_created_at"] = existing["created_at"]
                if existing and not state.get("_cached_kicad_layers"):
                    state["_cached_kicad_layers"] = (existing.get("pcb_files") or {}).get("kicad_layers")

                doc, price_labels = self._build_and_analyze_order(
                    order_id, order_dir, state,
                    status="design_verified",
                    render_thumbnail=True,
                    render_kicad=False,
                    render_final=True,
                    cached_order=existing,
                )
                if existing:
                    orders_col.update_one({"_id": order_id}, {"$set": doc})
                else:
                    orders_col.insert_one(doc)
                self._send_json(200, {"success": True, "order": doc, "price_labels": price_labels})
                return

        if path == "/api/orders/update_status":
            order_id = state.get("order_id")
            new_status = state.get("status")
            if not order_id or not new_status:
                self._send_json(400, {"error": "Missing order_id or status"})
                return
            ok = orders_col.update_one({"_id": order_id}, {"$set": {"status": new_status}})
            self._send_json(200, {"success": ok, "order_id": order_id, "status": new_status})
            return

        if path == "/api/orders/delete":
            order_id = state.get("order_id")
            if order_id:
                bucket_fs.delete_order_files(order_id)
                orders_col.delete_one({"_id": order_id})
                self._send_json(200, {"success": True, "order_id": order_id})
            else:
                self._send_json(400, {"error": "Missing order_id"})
            return

        if path == "/api/jobs/create":
            order_ids = state.get("order_ids", [])
            if not order_ids:
                self._send_json(400, {"success": False, "error": "Select at least one Design Verified Order."})
                return
            selected_orders = orders_col.find({"_id": {"$in": order_ids}})
            if not selected_orders:
                self._send_json(404, {"success": False, "error": "Selected orders not found."})
                return

            job_id = _get_next_job_id()
            curr_code, _, _, qcfg = _get_account_currency_and_service()
            machine_rate = float(qcfg.get("machine_hourly_rate", 4500.0))

            machines = _get_seeded_machines(sync_pool=True)
            req_machine_id = str(state.get("machine_id") or "").strip()
            if req_machine_id:
                machine_profile = next(
                    (m for m in machines if m.get("machine_id") == req_machine_id or m.get("_id") == req_machine_id),
                    None,
                )
                if not machine_profile:
                    self._send_json(404, {"success": False, "error": f"Machine '{req_machine_id}' not found."})
                    return
            else:
                machine_profile = next((m for m in machines if m.get("is_default")), machines[0] if machines else None)

            tools, plans, _ = _get_seeded_tooling()
            req_plan_id = str(state.get("plan_id") or "").strip()
            if req_plan_id:
                process_plan = next((p for p in plans if p.get("plan_id") == req_plan_id or p.get("_id") == req_plan_id), None)
                if not process_plan:
                    self._send_json(404, {"success": False, "error": f"Process Plan '{req_plan_id}' not found."})
                    return
            else:
                m_plan_id = str((machine_profile or {}).get("process_plan_id") or "").strip()
                process_plan = (
                    next((p for p in plans if p.get("plan_id") == m_plan_id or p.get("_id") == m_plan_id), None)
                    or next((p for p in plans if p.get("is_default")), plans[0] if plans else None)
                )

            resolved_tool_cfg = ToolingService.resolve_machine_tool_config(
                machine_profile,
                tools,
                plan_doc=process_plan,
                base_tool_cfg=_read_base_tool_config(),
                orders_list=selected_orders,
            )

            job_doc, updated_orders = JobPanelizerService.create_job_and_generate(
                job_id, selected_orders, bucket_fs,
                currency_code=curr_code,
                machine_hourly_rate=machine_rate,
                raw_a4_material_cost=float(qcfg.get("raw_a4_material_cost", 1500.0)),
                tool_change_fee=float(qcfg.get("tool_change_fee", 150.0)),
                hole_wear_fee=float(qcfg.get("hole_wear_fee", 2.0)),
                machine_profile=machine_profile,
                tool_config_override=resolved_tool_cfg,
                process_plan=process_plan,
            )
            if state.get("title"):
                job_doc["title"] = str(state["title"]).strip()
            jobs_col.insert_one(job_doc)

            final_cost = job_doc.get("final_costing", {})
            unit_count = max(job_doc.get("total_units", 1), 1)
            per_unit_final = round(final_cost.get("final_cost", 0.0) / unit_count, 2)

            for uo in updated_orders:
                qty = max(len(uo.get("unit_ids", [])), 1)
                uid_list = uo.get("unit_ids", [])
                orders_col.update_one(
                    {"_id": uo["order_id"]},
                    {"$set": {
                        "status": "in_production",
                        "assigned_job_id": job_id,
                        "assigned_sheets": uo.get("assigned_sheets", []),
                        "unit_ids": uid_list,
                        "unit_statuses": {uid: "waiting_list" for uid in uid_list},
                        "job_status": "waiting_list",
                        "job_progress": 0,
                        "final_costing": {
                            "currency": final_cost.get("currency", curr_code),
                            "symbol": final_cost.get("symbol", "Rs. "),
                            "unit_cost": per_unit_final,
                            "total_cost": round(per_unit_final * qty, 2),
                            "total_time_minutes": final_cost.get("total_time_minutes", 0),
                            "formatted_time": final_cost.get("formatted_time", ""),
                        },
                    }},
                )

            self._send_json(200, {"success": True, "job": job_doc})
            return

        if path == "/api/jobs/toggle_op":
            job_id = state.get("job_id")
            gcode_file = state.get("gcode_file")
            gcode_files = state.get("gcode_files") if isinstance(state.get("gcode_files"), list) else None
            sheet_id = state.get("sheet_id")
            op_id = state.get("op_id")
            completed = bool(state.get("completed", True))

            job = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
            if not job:
                self._send_json(404, {"error": "Job not found"})
                return

            target_exact = set()
            target_bases = set()
            if gcode_files is not None:
                for gf in gcode_files:
                    if gf:
                        target_exact.add(str(gf))
                        target_bases.add(os.path.basename(str(gf)))
            elif gcode_file:
                target_exact.add(str(gcode_file))
                target_bases.add(os.path.basename(str(gcode_file)))

            matched = False
            for sh in job.get("sheets", []):
                for op in sh.get("operations", []):
                    op_gf = str(op.get("gcode_file") or "")
                    if (op_gf and op_gf in target_exact) or (
                        sheet_id == sh.get("sheet_id") and op_id and op.get("op_id") == op_id
                    ):
                        op["completed"] = completed
                        matched = True

            if not matched and target_bases:
                for sh in job.get("sheets", []):
                    for op in sh.get("operations", []):
                        if os.path.basename(str(op.get("gcode_file") or "")) in target_bases:
                            op["completed"] = completed

            updated_job = _recompute_job_progress_and_sync_orders(job)
            self._send_json(200, {
                "success": True,
                "job_id": updated_job["job_id"],
                "progress_percent": updated_job["progress_percent"],
                "status": updated_job["status"],
                "sheets": updated_job["sheets"],
            })
            return

        if path == "/api/jobs/update_sheet_status":
            job_id = state.get("job_id")
            sheet_id = state.get("sheet_id")
            new_status = state.get("status")
            job = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
            if not job or not sheet_id or not new_status:
                self._send_json(400, {"error": "Invalid job_id/sheet_id/status"})
                return
            for sh in job.get("sheets", []):
                if sh.get("sheet_id") == sheet_id:
                    sh["status"] = new_status
                    if new_status == "done":
                        sh["progress_percent"] = 100
                        for op in sh.get("operations", []):
                            op["completed"] = True
            updated_job = _recompute_job_progress_and_sync_orders(job)
            self._send_json(200, {"success": True, "job": updated_job})
            return

        if path == "/api/jobs/update_status":
            job_id = state.get("job_id")
            status = state.get("status")
            job = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
            if job and status:
                if status == "done":
                    for sh in job.get("sheets", []):
                        for op in sh.get("operations", []):
                            op["completed"] = True
                updated = _recompute_job_progress_and_sync_orders(job, force_status=status)
                self._send_json(200, {"success": True, "job": updated})
            else:
                self._send_json(404, {"error": "Job not found"})
            return

        if path == "/api/jobs/assign_machine":
            job_id = str(state.get("job_id") or "").strip()
            mid = str(state.get("machine_id") or "").strip()
            job = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
            if not job:
                self._send_json(404, {"success": False, "error": f"Job '{job_id}' not found."})
                return
            machines = _get_seeded_machines(sync_pool=True)
            mprof = next((m for m in machines if m.get("machine_id") == mid or m.get("_id") == mid), None)
            if not mprof:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            patch = {
                "assigned_machine_id": mprof.get("machine_id") or mid,
                "assigned_machine_name": mprof.get("name", mid),
                "assigned_machine_snapshot": {
                    "machine_id": mprof.get("machine_id") or mid,
                    "name": mprof.get("name", ""),
                    "firmware": mprof.get("firmware", "fluidnc"),
                    "transport": mprof.get("transport", "auto"),
                    "host": mprof.get("host", "192.168.8.109"),
                    "net_port": mprof.get("net_port", 80),
                    "serial_port": mprof.get("serial_port", "auto"),
                    "baudrate": mprof.get("baudrate", 115200),
                    "work_area": mprof.get("work_area") or {},
                    "kinematics": mprof.get("kinematics") or {},
                },
            }
            req_plan_id = str(state.get("plan_id") or "").strip()
            if req_plan_id:
                _, plans, _ = _get_seeded_tooling()
                pdoc = next((p for p in plans if p.get("plan_id") == req_plan_id or p.get("_id") == req_plan_id), None)
                if pdoc:
                    patch["assigned_plan_id"] = pdoc.get("plan_id") or pdoc.get("_id")
                    patch["assigned_plan_name"] = pdoc.get("name", "")
            jobs_col.update_one({"_id": job["_id"]}, {"$set": patch})
            merged_job = {**job, **patch}
            recalc = _recompute_job_time_for_machine(merged_job, mprof, update_db=True)
            updated = jobs_col.find_one({"_id": job["_id"]}) or merged_job
            self._send_json(200, {
                "success": True,
                "job": updated,
                "machine": mprof,
                "time_estimate": recalc.get("estimate"),
            })
            return

        if path == "/api/jobs/estimate_time":
            jid = str(state.get("job_id") or "").strip()
            mid = str(state.get("machine_id") or "").strip()
            job = jobs_col.find_one({"_id": jid}) or jobs_col.find_one({"job_id": jid})
            if not job:
                self._send_json(404, {"success": False, "error": f"Job '{jid}' not found."})
                return
            machines = _get_seeded_machines(sync_pool=True)
            eff_mid = mid or job.get("assigned_machine_id") or ""
            mprof = next((m for m in machines if m.get("machine_id") == eff_mid or m.get("_id") == eff_mid), None)
            if not mprof:
                mprof = next((m for m in machines if m.get("is_default")), machines[0] if machines else {})
            if isinstance(state.get("kinematics"), dict):
                mprof = {**mprof, "kinematics": normalize_kinematics(state["kinematics"], fallback=mprof.get("kinematics"))}
            recalc = _recompute_job_time_for_machine(job, mprof, update_db=False)
            self._send_json(200, {"success": True, "job_id": jid, **recalc})
            return

        if path == "/api/jobs/regenerate":
            job_id = str(state.get("job_id") or "").strip()
            job = jobs_col.find_one({"_id": job_id}) or jobs_col.find_one({"job_id": job_id})
            if not job:
                self._send_json(404, {"success": False, "error": f"Job '{job_id}' not found."})
                return
            order_ids = list(job.get("order_ids") or [])
            selected_orders = []
            for oid in order_ids:
                od = orders_col.find_one({"_id": oid}) or orders_col.find_one({"order_id": oid})
                if od:
                    selected_orders.append(od)
            if not selected_orders:
                self._send_json(400, {"success": False, "error": "No source orders found to regenerate this job."})
                return

            machines = _get_seeded_machines(sync_pool=True)
            req_machine_id = str(state.get("machine_id") or job.get("assigned_machine_id") or "").strip()
            machine_profile = next(
                (m for m in machines if m.get("machine_id") == req_machine_id or m.get("_id") == req_machine_id),
                None,
            ) or next((m for m in machines if m.get("is_default")), machines[0] if machines else None)

            tools, plans, _ = _get_seeded_tooling()
            req_plan_id = str(state.get("plan_id") or (machine_profile or {}).get("process_plan_id") or job.get("assigned_plan_id") or "").strip()
            process_plan = (
                next((p for p in plans if p.get("plan_id") == req_plan_id or p.get("_id") == req_plan_id), None)
                or next((p for p in plans if p.get("is_default")), plans[0] if plans else None)
            )
            resolved_tool_cfg = ToolingService.resolve_machine_tool_config(
                machine_profile,
                tools,
                plan_doc=process_plan,
                base_tool_cfg=_read_base_tool_config(),
                orders_list=selected_orders,
            )

            curr_code, _, _, qcfg = _get_account_currency_and_service()
            machine_rate = float(qcfg.get("machine_hourly_rates", {}).get("cnc_milling", 4500.0))
            real_jid = job.get("job_id") or job["_id"]
            new_job_doc, updated_orders = JobPanelizerService.create_job_and_generate(
                real_jid, selected_orders, bucket_fs,
                currency_code=curr_code,
                machine_hourly_rate=machine_rate,
                raw_a4_material_cost=float(qcfg.get("raw_a4_material_cost", 1500.0)),
                tool_change_fee=float(qcfg.get("tool_change_fee", 150.0)),
                hole_wear_fee=float(qcfg.get("hole_wear_fee", 2.0)),
                machine_profile=machine_profile,
                tool_config_override=resolved_tool_cfg,
                process_plan=process_plan,
            )
            if job.get("title"):
                new_job_doc["title"] = job["title"]
            if job.get("created_at"):
                new_job_doc["created_at"] = job["created_at"]
            jobs_col.update_one({"_id": job["_id"]}, {"$set": new_job_doc})

            final_cost = new_job_doc.get("final_costing", {})
            unit_count = max(new_job_doc.get("total_units", 1), 1)
            per_unit_final = round(final_cost.get("final_cost", 0.0) / unit_count, 2)
            for uo in updated_orders:
                qty = max(len(uo.get("unit_ids", [])), 1)
                uid_list = uo.get("unit_ids", [])
                orders_col.update_one(
                    {"_id": uo["order_id"]},
                    {"$set": {
                        "assigned_job_id": real_jid,
                        "assigned_sheets": uo.get("assigned_sheets", []),
                        "unit_ids": uid_list,
                        "unit_statuses": {uid: "waiting_list" for uid in uid_list},
                        "job_status": "waiting_list",
                        "job_progress": 0,
                        "final_costing": {
                            "currency": final_cost.get("currency", curr_code),
                            "symbol": final_cost.get("symbol", "Rs. "),
                            "unit_cost": per_unit_final,
                            "total_cost": round(per_unit_final * qty, 2),
                            "total_time_minutes": final_cost.get("total_time_minutes", 0),
                            "formatted_time": final_cost.get("formatted_time", ""),
                        },
                    }},
                )
            refreshed = jobs_col.find_one({"_id": job["_id"]}) or new_job_doc
            self._send_json(200, {"success": True, "job": refreshed})
            return

        if path == "/api/jobs/delete":
            job_id = state.get("job_id")
            if job_id:
                bucket_fs.delete_job_files(job_id)
                jobs_col.delete_one({"_id": job_id})
                jobs_col.delete_one({"job_id": job_id})
                self._send_json(200, {"success": True, "job_id": job_id})
            else:
                self._send_json(400, {"error": "Missing job_id"})
            return

        if path == "/api/theme/update":
            theme_col.update_one({"_id": "user_theme_prefs"}, {"$set": state})
            prefs = theme_col.find_one({"_id": "user_theme_prefs"}) or state
            eff_theme = ThemeService.get_effective_theme(prefs, time.localtime().tm_hour)
            self._send_json(200, {"success": True, "theme": eff_theme, "prefs": prefs})
            return

        if path == "/api/quotation_config/preview":
            raw_cfg = state.get("config") if isinstance(state.get("config"), dict) else (config_col.find_one({}) or {})
            preview_cfg = QuotationService.normalize_config(raw_cfg)
            curr_code = str(state.get("currency") or preview_cfg.get("currency", {}).get("code") or "LKR").upper()
            sample_specs = dict(state.get("specs") or {})
            sample_specs.setdefault("dimensions_mm", {"width": 80.0, "height": 60.0})
            sample_specs.setdefault("quantity", 5)
            sample_specs.setdefault("layer_count", 2)
            sample_specs["currency"] = curr_code
            sample_specs["service_charge"] = preview_cfg.get("default_service_charge")
            rough = QuotationService.calculate_rough_cost(sample_specs, preview_cfg)
            labels = QuotationService.get_option_price_labels(preview_cfg, curr_code)
            self._send_json(200, {
                "success": True,
                "costing": rough,
                "price_labels": labels,
                "config": preview_cfg,
            })
            return

        if path == "/api/quotation_config/update":
            existing_cfg = config_col.find_one({}) or {}
            if state.get("reset_defaults"):
                norm_cfg = QuotationService.normalize_config(None)
            else:
                merged_in = dict(existing_cfg)
                for k, v in state.items():
                    if k not in ("_id", "created_at", "sync_account_currency", "reset_defaults"):
                        merged_in[k] = v
                norm_cfg = QuotationService.normalize_config(merged_in)

            if state.get("sync_account_currency") and norm_cfg.get("currency", {}).get("code"):
                account_col.update_one(
                    {"_id": "workshop_account"},
                    {"$set": {"default_currency": norm_cfg["currency"]["code"]}},
                )

            if config_col.count_documents() == 0:
                config_col.insert_one(norm_cfg)
            else:
                config_col.update_one({}, {"$set": norm_cfg})

            curr_code, country, svc_charge, saved_cfg = _get_account_currency_and_service()
            price_labels = QuotationService.get_option_price_labels(saved_cfg, curr_code)
            updated_drafts = _sync_draft_orders_costing(saved_cfg)

            self._send_json(200, {
                "success": True,
                "config": saved_cfg,
                "price_labels": price_labels,
                "active_currency": curr_code,
                "active_country": country,
                "updated_drafts": updated_drafts,
            })
            return

        if path == "/api/account/update":
            account_col.update_one({"_id": "workshop_account"}, {"$set": state})
            acc_saved = account_col.find_one({"_id": "workshop_account"}) or {}
            if state.get("default_currency"):
                c_code = str(state["default_currency"]).upper()
                if c_code in QuotationService.CURRENCY_RATES_FROM_LKR:
                    config_col.update_one({}, {"$set": {
                        "currency.code": c_code,
                        "currency.symbol": QuotationService.CURRENCY_RATES_FROM_LKR[c_code]["symbol"],
                    }})
            self._send_json(200, {"success": True, "account": acc_saved})
            return

        if path == "/api/machines/save":
            mcol = _get_machines_col()
            MachineService.ensure_seeded(mcol)
            raw_id = str(state.get("machine_id") or state.get("_id") or "").strip()
            if not raw_id or state.get("create_new"):
                mid = _allocate_unique_machine_id()
                existing = None
            else:
                mid = raw_id
                existing = mcol.find_one({"_id": mid})
            norm = MachineService.normalize_profile(state, mid, existing=existing)
            if norm.get("is_default"):
                mcol.update_many({"_id": {"$ne": mid}}, {"$set": {"is_default": False}})
            elif existing and existing.get("is_default"):
                other_defaults = [d for d in mcol.find() if d.get("_id") != mid and d.get("is_default")]
                if not other_defaults:
                    norm["is_default"] = True
            if existing:
                mcol.update_one({"_id": mid}, {"$set": norm})
            else:
                mcol.insert_one(norm)

            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=False)
            saved = next((m for m in enriched if m.get("machine_id") == mid), norm)
            self._send_json(200, {
                "success": True,
                "machine": saved,
                "machines": enriched,
                "default_machine_id": mod.CNC_POOL.default_machine_id,
            })
            return

        if path == "/api/machines/set_default":
            mid = str(state.get("machine_id") or "").strip()
            mcol = _get_machines_col()
            target_doc = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
            if not target_doc:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            mcol.update_many({}, {"$set": {"is_default": False}})
            mcol.update_one({"_id": target_doc["_id"]}, {"$set": {"is_default": True}})
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=False)
            self._send_json(200, {
                "success": True,
                "default_machine_id": target_doc.get("machine_id", mid),
                "machines": enriched,
            })
            return

        if path == "/api/machines/delete":
            mid = str(state.get("machine_id") or "").strip()
            mcol = _get_machines_col()
            all_docs = mcol.find()
            target_doc = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
            if not target_doc:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            if len(all_docs) <= 1:
                self._send_json(400, {"success": False, "error": "Cannot delete the last remaining CNC machine profile."})
                return
            mcol.delete_one({"_id": target_doc["_id"]})
            bucket_fs.delete_machine_all_backups(mid)
            mod = cnc_bridge.get_pipeline_module()
            mod.CNC_POOL.remove_bridge(mid)
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=False)
            self._send_json(200, {
                "success": True,
                "deleted_machine_id": mid,
                "machines": enriched,
                "default_machine_id": mod.CNC_POOL.default_machine_id,
            })
            return

        if path == "/api/machines/config/parse":
            raw_text = str(state.get("content") or "")
            filename = str(state.get("filename") or "")
            parsed = parse_machine_config_text(raw_text, filename)
            self._send_json(200 if parsed.get("success") else 400, parsed)
            return

        if path == "/api/machines/config/import":
            mcol = _get_machines_col()
            MachineService.ensure_seeded(mcol)
            raw_text = str(state.get("content") or "")
            filename = str(state.get("filename") or "config.yaml").strip() or "config.yaml"
            source = str(state.get("source") or "upload").strip() or "upload"
            apply_wa = bool(state.get("apply_work_area", True))
            apply_kin = bool(state.get("apply_kinematics", True))
            apply_name = bool(state.get("apply_name", False))
            create_new = bool(state.get("create_new", False))
            raw_mid = str(state.get("machine_id") or "").strip()

            if create_new or not raw_mid:
                mid = _allocate_unique_machine_id()
                existing = None
            else:
                mid = raw_mid
                existing = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
                if existing:
                    mid = existing.get("_id") or mid

            extra_ovr = {}
            if state.get("name"):
                extra_ovr["name"] = str(state["name"]).strip()[:80]
            if state.get("host"):
                extra_ovr["host"] = str(state["host"]).strip()
            if state.get("is_default") is not None:
                extra_ovr["is_default"] = bool(state["is_default"])

            saved, info = _apply_and_backup_machine_config(
                mcol, mid, existing, raw_text, filename, source,
                apply_work_area=apply_wa, apply_kinematics=apply_kin,
                apply_name=apply_name, extra_overrides=extra_ovr,
            )
            if not saved:
                self._send_json(400, info)
                return
            self._send_json(200, {"success": True, "machine": saved, **info})
            return

        if path == "/api/machines/config/pull_live":
            mid = str(state.get("machine_id") or "").strip()
            mcol = _get_machines_col()
            machines = _get_seeded_machines(sync_pool=True)
            prof = next((m for m in machines if m.get("machine_id") == mid or m.get("_id") == mid), None)
            if not prof:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            if state.get("host"):
                prof = {**prof, "host": str(state["host"]).strip()}
            mod = cnc_bridge.get_pipeline_module()
            ok, fname, raw_text, msg = MachineService.pull_live_controller_config(prof, mod)
            if not ok:
                self._send_json(502, {"success": False, "error": msg})
                return
            saved, info = _apply_and_backup_machine_config(
                mcol, prof.get("_id") or mid, prof, raw_text, fname, "live_controller",
                apply_work_area=bool(state.get("apply_work_area", True)),
                apply_kinematics=bool(state.get("apply_kinematics", True)),
                apply_name=bool(state.get("apply_name", False)),
            )
            if not saved:
                self._send_json(400, {"success": False, "error": info.get("error", msg), "raw_text": raw_text})
                return
            self._send_json(200, {"success": True, "message": msg, "machine": saved, "raw_text": raw_text, **info})
            return

        if path == "/api/machines/config/backup_snapshot":
            mid = str(state.get("machine_id") or "").strip()
            mcol = _get_machines_col()
            existing = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
            if not existing:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            real_mid = existing.get("machine_id") or existing.get("_id") or mid
            snap_payload = json.dumps(existing, indent=2, ensure_ascii=False)
            kin = normalize_kinematics(existing.get("kinematics"))
            kin_summary = (
                f"X/Y {kin['max_rate_x_mm_min']:.0f}×{kin['max_rate_y_mm_min']:.0f} "
                f"Z{kin['max_rate_z_mm_min']:.0f} mm/min · Accel {kin['accel_x_mm_s2']:.0f} mm/s²"
            )
            backup_entry = bucket_fs.save_machine_config_backup(
                real_mid,
                f"{re.sub(r'[^A-Za-z0-9_-]', '_', existing.get('name', real_mid))}_profile.json",
                snap_payload,
                meta={
                    "format": "json_profile",
                    "source": "manual_snapshot",
                    "parsed_summary": kin_summary,
                    "kinematics": kin,
                    "work_area": existing.get("work_area") or {},
                },
            )
            backups = bucket_fs.list_machine_config_backups(real_mid)
            meta = dict(existing.get("config_import_meta") or {})
            meta.update({
                "latest_backup_id": backup_entry["backup_id"],
                "latest_stored_name": backup_entry["stored_name"],
                "latest_bucket_url": backup_entry["bucket_url"],
                "backup_count": len(backups),
            })
            mcol.update_one({"_id": existing["_id"]}, {"$set": {"config_import_meta": meta}})
            self._send_json(200, {"success": True, "backup": backup_entry, "backups": backups})
            return

        if path == "/api/machines/config/restore":
            mid = str(state.get("machine_id") or "").strip()
            stored_name = str(state.get("stored_name") or "").strip()
            mcol = _get_machines_col()
            existing = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
            if not existing:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            real_mid = existing.get("machine_id") or existing.get("_id") or mid
            raw_text = bucket_fs.read_machine_config_backup(real_mid, stored_name)
            if raw_text is None:
                self._send_json(404, {"success": False, "error": f"Backup '{stored_name}' not found."})
                return
            parsed = parse_machine_config_text(raw_text, stored_name)
            if not parsed.get("success"):
                self._send_json(400, parsed)
                return
            kin = parsed.get("kinematics") or {}
            wa = parsed.get("work_area") or {}
            patch_raw: Dict[str, Any] = {}
            if wa:
                cur_wa = dict(existing.get("work_area") or {})
                cur_wa.update(wa)
                patch_raw["work_area"] = cur_wa
            if kin:
                cur_kin = dict(existing.get("kinematics") or {})
                cur_kin.update(kin)
                patch_raw["kinematics"] = cur_kin
            if parsed.get("firmware"):
                patch_raw["firmware"] = parsed["firmware"]
            if parsed.get("baudrate"):
                patch_raw["baudrate"] = parsed["baudrate"]
            if parsed.get("host"):
                patch_raw["host"] = parsed["host"]
            backups = bucket_fs.list_machine_config_backups(real_mid)
            patch_raw["config_import_meta"] = {
                **(existing.get("config_import_meta") or {}),
                "format": parsed.get("format", ""),
                "filename": stored_name,
                "latest_stored_name": stored_name,
                "latest_bucket_url": f"/bucket/machine_config/{real_mid}/{stored_name}",
                "backup_count": len(backups),
                "last_imported_at": time.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            }
            norm = MachineService.normalize_profile(patch_raw, existing["_id"], existing=existing)
            mcol.update_one({"_id": existing["_id"]}, {"$set": norm})
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=False)
            saved = next((m for m in enriched if m.get("machine_id") == real_mid or m.get("_id") == existing["_id"]), norm)
            self._send_json(200, {"success": True, "machine": saved, "machines": enriched, "backups": backups, "parsed": parsed})
            return

        if path == "/api/machines/config/delete_backup":
            mid = str(state.get("machine_id") or "").strip()
            stored_name = str(state.get("stored_name") or "").strip()
            ok = bucket_fs.delete_machine_config_backup(mid, stored_name)
            if not ok:
                self._send_json(404, {"success": False, "error": f"Backup '{stored_name}' not found."})
                return
            mcol = _get_machines_col()
            existing = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
            backups = bucket_fs.list_machine_config_backups(mid)
            if existing:
                meta = dict(existing.get("config_import_meta") or {})
                meta["backup_count"] = len(backups)
                if meta.get("latest_stored_name") == stored_name:
                    latest = backups[0] if backups else {}
                    meta["latest_backup_id"] = latest.get("backup_id", "")
                    meta["latest_stored_name"] = latest.get("stored_name", "")
                    meta["latest_bucket_url"] = latest.get("bucket_url", "")
                mcol.update_one({"_id": existing["_id"]}, {"$set": {"config_import_meta": meta}})
            self._send_json(200, {"success": True, "backups": backups})
            return

        if path == "/api/machines/connect":
            mid = str(state.get("machine_id") or "").strip()
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            prof = next((m for m in machines if m.get("machine_id") == mid or m.get("_id") == mid), None)
            if mid and not prof:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            br, prof = _resolve_bridge_for_request(mod, machine_id=mid)
            action = str(state.get("action") or "connect")
            p = prof or {}
            ok, msg, snap = br.connect(
                transport=state.get("transport", p.get("transport")),
                ip=state.get("host") or state.get("ip") or p.get("host"),
                serial_port=state.get("serial_port") or state.get("port") or p.get("serial_port"),
                baudrate=int(state["baudrate"]) if state.get("baudrate") is not None else int(p.get("baudrate", 115200)),
                action=action,
                firmware=state.get("firmware", p.get("firmware")),
                net_port=int(state["net_port"]) if state.get("net_port") is not None else int(p.get("net_port", 80)),
            )
            self._send_json(200, {"success": ok, "message": msg, "bridge": snap, "machine_id": br.machine_id})
            return

        if path == "/api/machines/command":
            mid = str(state.get("machine_id") or "").strip()
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            if mid and not any(m.get("machine_id") == mid or m.get("_id") == mid for m in machines):
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            br, prof = _resolve_bridge_for_request(mod, machine_id=mid)
            fw_meta = FIRMWARE_CATALOG.get(br.firmware, FIRMWARE_CATALOG["fluidnc"])
            quick = str(state.get("quick_action") or "").lower().strip()
            cmd = str(state.get("cmd") or "").strip()
            if quick == "ping":
                snap = br.get_status_snapshot(probe_if_idle=True, ip=br.ip)
                self._send_json(200, {"success": bool(snap.get("online")), "message": snap.get("status", "Offline"), "bridge": snap, "machine_id": br.machine_id})
                return
            if quick in ("home", "unlock", "stop"):
                cmd = fw_meta.get(f"{quick}_cmd", "$H")
            elif quick == "zero_xyz":
                cmd = "G92 X0 Y0 Z0" if br.firmware in ("marlin", "klipper") else "G10 L20 P1 X0 Y0 Z0"
            elif quick == "zero_xy":
                cmd = "G92 X0 Y0" if br.firmware in ("marlin", "klipper") else "G10 L20 P1 X0 Y0"
            if not cmd:
                self._send_json(400, {"success": False, "error": "Command required"})
                return
            ok, msg = br.send_command(br.ip, cmd, timeout=float(state.get("timeout", 4.0)))
            snap = br.get_status_snapshot(probe_if_idle=False)
            self._send_json(200, {"success": ok, "message": msg, "bridge": snap, "machine_id": br.machine_id})
            return

        if path == "/api/machines/assign_tools":
            mid = str(state.get("machine_id") or "").strip()
            mcol = _get_machines_col()
            MachineService.ensure_seeded(mcol)
            target_doc = mcol.find_one({"_id": mid}) or mcol.find_one({"machine_id": mid})
            if not target_doc:
                self._send_json(404, {"success": False, "error": f"Machine '{mid}' not found."})
                return
            patch = {}
            if "assigned_tools" in state and isinstance(state["assigned_tools"], dict):
                patch["assigned_tools"] = state["assigned_tools"]
            if "equipped_tool_ids" in state and isinstance(state["equipped_tool_ids"], list):
                patch["equipped_tool_ids"] = state["equipped_tool_ids"]
            if "smart_tool_select" in state:
                patch["smart_tool_select"] = bool(state["smart_tool_select"])
            if state.get("process_plan_id"):
                patch["process_plan_id"] = str(state["process_plan_id"]).strip()
            norm = MachineService.normalize_profile(patch, target_doc.get("machine_id", target_doc["_id"]), existing=target_doc)
            mcol.update_one({"_id": target_doc["_id"]}, {"$set": norm})
            mod = cnc_bridge.get_pipeline_module()
            machines = _get_seeded_machines(sync_pool=True)
            enriched = MachineService.enrich_with_live(machines, mod.CNC_POOL, probe=False)
            updated = next((m for m in enriched if m.get("machine_id") == norm["machine_id"]), norm)
            self._send_json(200, {"success": True, "machine": updated, "machines": enriched})
            return

        if path == "/api/tools/save":
            _get_seeded_tooling()
            tcol = _get_tools_col()
            raw_id = str(state.get("tool_id") or state.get("_id") or "").strip()
            if not raw_id or state.get("create_new"):
                tid = _allocate_unique_entity_id("TOOL", "tool", tcol, "tool_id")
                existing = None
            else:
                tid = raw_id
                existing = tcol.find_one({"_id": tid}) or tcol.find_one({"tool_id": tid})
                if existing and existing.get("tool_id"):
                    tid = str(existing["tool_id"])
            norm = ToolingService.normalize_tool(state, tid, existing=existing)
            if existing:
                norm["_id"] = existing["_id"]
                tcol.update_one({"_id": existing["_id"]}, {"$set": norm})
            else:
                tcol.insert_one(norm)
            tools, plans, routines = _get_seeded_tooling()
            self._send_json(200, {"success": True, "tool": norm, "tools": tools})
            return

        if path == "/api/tools/restore_defaults":
            tcol = _get_tools_col()
            added = ToolingService.restore_default_tools(tcol, base_tool_cfg=_read_base_tool_config())
            tools, _, _ = _get_seeded_tooling()
            self._send_json(200, {"success": True, "added_count": added, "tools": tools})
            return

        if path == "/api/tools/delete":
            tid = str(state.get("tool_id") or "").strip()
            tcol = _get_tools_col()
            target_doc = tcol.find_one({"_id": tid}) or tcol.find_one({"tool_id": tid})
            if not target_doc:
                self._send_json(404, {"success": False, "error": f"Tool '{tid}' not found."})
                return
            all_tools = tcol.find()
            if len(all_tools) <= 1:
                self._send_json(400, {"success": False, "error": "Cannot delete the last remaining tool."})
                return
            tcol.delete_one({"_id": target_doc["_id"]})
            tools, _, _ = _get_seeded_tooling()
            self._send_json(200, {"success": True, "deleted_tool_id": tid, "tools": tools})
            return

        if path == "/api/tools/preview_selection":
            tools, plans, _ = _get_seeded_tooling()
            machines = _get_seeded_machines(sync_pool=False)
            mid = str(state.get("machine_id") or "").strip()
            base_m = (
                next((m for m in machines if m.get("machine_id") == mid or m.get("_id") == mid), None)
                or next((m for m in machines if m.get("is_default")), machines[0] if machines else None)
            )
            mprof = dict(base_m or {})
            if isinstance(state.get("work_area"), dict):
                merged_wa = dict(mprof.get("work_area") or {})
                merged_wa.update(state["work_area"])
                mprof["work_area"] = merged_wa
            if isinstance(state.get("equipped_tool_ids"), list):
                mprof["equipped_tool_ids"] = list(state["equipped_tool_ids"])
            if "smart_tool_select" in state:
                mprof["smart_tool_select"] = bool(state["smart_tool_select"])
            if isinstance(state.get("assigned_tools"), dict):
                merged_at = dict(mprof.get("assigned_tools") or {})
                merged_at.update(state["assigned_tools"])
                mprof["assigned_tools"] = merged_at
            req_pid = str(state.get("plan_id") or mprof.get("process_plan_id") or "").strip()
            pdoc = next((p for p in plans if p.get("plan_id") == req_pid or p.get("_id") == req_pid), None)
            order_ids = state.get("order_ids") if isinstance(state.get("order_ids"), list) else []
            sel_orders = []
            if order_ids:
                all_orders = orders_col.find()
                omap = {o.get("_id"): o for o in all_orders}
                for o in all_orders:
                    if o.get("order_id"):
                        omap[o["order_id"]] = o
                sel_orders = [omap[oid] for oid in order_ids if oid in omap]
            resolved = ToolingService.resolve_machine_tool_config(
                mprof, tools, plan_doc=pdoc, base_tool_cfg=_read_base_tool_config(), orders_list=sel_orders
            )
            self._send_json(200, {
                "success": True,
                "tool_meta": resolved.get("tool_meta", {}),
                "drilling_catalog": resolved.get("drilling_catalog", []),
                "smart_summary": resolved.get("smart_summary", {}),
                "selection_reasons": resolved.get("selection_reasons", {}),
            })
            return

        if path == "/api/tools/apply_workspace":
            mid = str(state.get("machine_id") or "").strip()
            machines = _get_seeded_machines(sync_pool=False)
            mprof = next((m for m in machines if m.get("machine_id") == mid), None) if mid else next((m for m in machines if m.get("is_default")), None)
            tools, plans, _ = _get_seeded_tooling()
            pdoc = next((p for p in plans if p.get("plan_id") == (mprof or {}).get("process_plan_id")), None)
            resolved = ToolingService.resolve_machine_tool_config(mprof, tools, plan_doc=pdoc, base_tool_cfg=_read_base_tool_config())
            # Keep workspace tool_config.json strictly containing cutting sections (not per-job metadata)
            ws_cfg = {k: v for k, v in resolved.items() if k not in ("process_plan", "tool_meta", "drilling_catalog", "selection_reasons", "smart_summary")}
            with open(os.path.join(BASE_DIR, "tool_config.json"), "w", encoding="utf-8") as tf:
                json.dump(ws_cfg, tf, indent=2)
            self._send_json(200, {"success": True, "tool_config": ws_cfg})
            return

        if path == "/api/plans/save":
            _get_seeded_tooling()
            pcol = _get_plans_col()
            raw_id = str(state.get("plan_id") or state.get("_id") or "").strip()
            if not raw_id or state.get("create_new"):
                pid = _allocate_unique_entity_id("PLAN", "plan", pcol, "plan_id")
                existing = None
            else:
                pid = raw_id
                existing = pcol.find_one({"_id": pid})
            norm = ToolingService.normalize_plan(state, pid, existing=existing)
            if norm.get("is_default"):
                pcol.update_many({"_id": {"$ne": pid}}, {"$set": {"is_default": False}})
            elif existing and existing.get("is_default"):
                others = [d for d in pcol.find() if d.get("_id") != pid and d.get("is_default")]
                if not others:
                    norm["is_default"] = True
            if existing:
                pcol.update_one({"_id": pid}, {"$set": norm})
            else:
                pcol.insert_one(norm)
            _, plans, _ = _get_seeded_tooling()
            self._send_json(200, {"success": True, "plan": norm, "plans": plans})
            return

        if path == "/api/plans/delete":
            pid = str(state.get("plan_id") or "").strip()
            pcol = _get_plans_col()
            target_doc = pcol.find_one({"_id": pid}) or pcol.find_one({"plan_id": pid})
            if not target_doc:
                self._send_json(404, {"success": False, "error": f"Plan '{pid}' not found."})
                return
            if len(pcol.find()) <= 1:
                self._send_json(400, {"success": False, "error": "Cannot delete the last remaining Process Plan."})
                return
            pcol.delete_one({"_id": target_doc["_id"]})
            _, plans, _ = _get_seeded_tooling()
            self._send_json(200, {"success": True, "deleted_plan_id": pid, "plans": plans})
            return

        if path == "/api/routines/save":
            _get_seeded_tooling()
            rcol = _get_routines_col()
            raw_id = str(state.get("routine_id") or state.get("_id") or "").strip()
            if not raw_id or state.get("create_new"):
                rid = _allocate_unique_entity_id("RTN", "routine", rcol, "routine_id")
                existing = None
            else:
                rid = raw_id
                existing = rcol.find_one({"_id": rid})
            norm = ToolingService.normalize_routine(state, rid, existing=existing)
            if existing:
                rcol.update_one({"_id": rid}, {"$set": norm})
            else:
                rcol.insert_one(norm)
            _, _, routines = _get_seeded_tooling()
            self._send_json(200, {"success": True, "routine": norm, "routines": routines})
            return

        if path == "/api/routines/delete":
            rid = str(state.get("routine_id") or "").strip()
            rcol = _get_routines_col()
            target_doc = rcol.find_one({"_id": rid}) or rcol.find_one({"routine_id": rid})
            if not target_doc:
                self._send_json(404, {"success": False, "error": f"Routine '{rid}' not found."})
                return
            rcol.delete_one({"_id": target_doc["_id"]})
            _, _, routines = _get_seeded_tooling()
            self._send_json(200, {"success": True, "deleted_routine_id": rid, "routines": routines})
            return

        self._send_json(404, {"error": "Not Found"})

    # ── CNC & Peripheral Bridge Handlers ────────────────────────────────────

    def _handle_cnc_get(self, path: str, query: Dict[str, List[str]]) -> bool:
        try:
            machine_id = (query.get("machine_id", [""])[0] or self.headers.get("X-KiBlocks-Machine-Id", "")).strip()
            raw_ip = (query.get("ip", [""])[0]).strip()
            job_id = (query.get("job_id", [""])[0] or cnc_bridge.extract_job_id_from_headers(self.headers) or "").strip()

            if path == "/api/fluidnc_status":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                self._send_json(200, br.get_status_snapshot(probe_if_idle=True, ip=target_ip))
                return True

            if path == "/api/fluidnc_stream_status":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                self._send_json(200, br.get_stream_snapshot())
                return True

            if path == "/api/cnc_ports":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                self._send_json(200, {
                    "ports": mod.list_cnc_usb_ports(),
                    "bridge": br.get_status_snapshot(probe_if_idle=False),
                    "machines_live": mod.CNC_POOL.all_snapshots(),
                })
                return True

            if path == "/api/fluidnc_events":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                if not self._safe_end_headers():
                    return True
                q = br.subscribe_sse()
                try:
                    init_status = br.get_status_snapshot(probe_if_idle=False)
                    init_stream = br.get_stream_snapshot()
                    if not self._safe_write(f"event: status\ndata: {json.dumps(init_status)}\n\n".encode("utf-8")):
                        return True
                    if not self._safe_write(f"event: stream\ndata: {json.dumps(init_stream)}\n\n".encode("utf-8")):
                        return True
                    self.wfile.flush()
                    while True:
                        try:
                            ev_name, ev_json = q.get(timeout=12.0)
                            pkt = f"event: {ev_name}\ndata: {ev_json}\n\n".encode("utf-8")
                        except queue.Empty:
                            pkt = b": keepalive\n\n"
                        if not self._safe_write(pkt):
                            return True
                        self.wfile.flush()
                except Exception:
                    pass
                finally:
                    br.unsubscribe_sse(q)
                return True

            if path == "/api/printer_ports":
                mod = cnc_bridge.get_pipeline_module()
                cfg = {}
                cfg_p = os.path.join(BASE_DIR, "manufacture_config.json")
                if os.path.exists(cfg_p):
                    with open(cfg_p, "r", encoding="utf-8") as cf:
                        cfg = json.load(cf)
                self._send_json(200, {"ports": mod.list_stm32_usb_ports(), "config": cfg.get("inkjet_printer", {})})
                return True

            if path == "/api/macros":
                mod = cnc_bridge.get_pipeline_module()
                self._send_json(200, mod.load_macros_catalog(os.path.join(BASE_DIR, "macros")))
                return True

            if path == "/api/macros_file":
                fname = os.path.basename((query.get("file", [""])[0]))
                fpath = os.path.join(BASE_DIR, "macros", fname)
                if not fname or not os.path.isfile(fpath):
                    self._send_json(404, {"error": "Macro not found"})
                    return True
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    self._send_json(200, {"file": fname, "content": f.read()})
                return True

            if path == "/api/heightmap":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                cat = mod.load_macros_catalog(os.path.join(BASE_DIR, "macros"))
                req_hm_id = (query.get("heightmap_id", [""])[0]).strip() or None
                hm = _resolve_active_heightmap(mod, bucket_fs, hm_id=req_hm_id, machine_id=br.machine_id, job_id=job_id or None)
                defaults = dict(cat.get("heightmap_defaults", {}))
                wa = br.work_area or {}
                if wa.get("bed_milling_x_mm"):
                    defaults["bed_max_x_mm"] = float(wa["bed_milling_x_mm"])
                if wa.get("bed_milling_y_mm"):
                    defaults["bed_max_y_mm"] = float(wa["bed_milling_y_mm"])
                self._send_json(200, {
                    "heightmap": hm,
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=br.machine_id),
                    "leveled_files": bucket_fs.list_leveled_gcodes(job_id, active_hm=hm, level_params=_active_level_params(mod)) if job_id else {},
                    "scan_state": br.get_heightmap_scan_snapshot(),
                    "defaults": defaults,
                })
                return True

            if path == "/api/heightmaps":
                self._send_json(200, {
                    "success": True,
                    "heightmaps": bucket_fs.list_heightmaps(machine_id=machine_id or None),
                })
                return True

            if path == "/api/heightmap_scan/status":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                self._send_json(200, {"success": True, "scan_state": br.get_heightmap_scan_snapshot()})
                return True

            if path == "/api/gcode/bucket_status":
                mod = cnc_bridge.get_pipeline_module()
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                eff_mid = br.machine_id or (machine_id or None)
                fname = os.path.basename((query.get("filename", [""])[0]).strip())
                flat_p, is_macro = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id or None, prefer_leveled=False)
                active_hm = _resolve_active_heightmap(mod, bucket_fs, machine_id=eff_mid, job_id=job_id or None)
                leveled_map = bucket_fs.list_leveled_gcodes(job_id, active_hm=active_hm, level_params=_active_level_params(mod)) if job_id else {}
                l_meta = leveled_map.get(fname)
                self._send_json(200, {
                    "success": bool(flat_p),
                    "filename": fname,
                    "is_macro": is_macro,
                    "has_flat": bool(flat_p),
                    "has_leveled_in_bucket": bool(l_meta),
                    "leveled_is_stale": bool(l_meta.get("is_stale")) if isinstance(l_meta, dict) else False,
                    "leveled_meta": l_meta,
                    "active_heightmap_id": (active_hm or {}).get("heightmap_id", ""),
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=eff_mid),
                })
                return True

            if path == "/api/board_alignment":
                mod = cnc_bridge.get_pipeline_module()
                self._send_json(200, mod.load_board_alignment())
                return True

            if path == "/api/ui_config":
                mod = cnc_bridge.get_pipeline_module()
                self._send_json(200, mod.load_ui_config())
                return True
        except Exception as exc:
            if _is_client_disconnect(exc):
                self.close_connection = True
                return True
            self._send_json(500, {"error": str(exc)})
            return True
        return False

    def _handle_cnc_post(self, path: str) -> bool:
        cnc_paths = {
            "/api/macros_save", "/api/macros_run", "/api/heightmap_scan", "/api/heightmap_scan/abort",
            "/api/heightmap/select", "/api/heightmap/save", "/api/heightmap/delete",
            "/api/heightmap/probe_test", "/api/gcode/apply_heightmap", "/api/gcode/relevel_all", "/api/gcode/inspect", "/api/gcode/extract_region",
            "/api/fluidnc_cmd", "/api/fluidnc_error_clear", "/api/ui_config", "/api/board_alignment_save", "/api/board_alignment_probe",
            "/api/cnc_connect", "/api/fluidnc_stream_start", "/api/fluidnc_stream_action",
            "/api/fluidnc_stream", "/api/printer_config", "/api/printer_test",
            "/api/printer_print", "/api/send_existing_gcode",
        }
        if path not in cnc_paths:
            return False

        req_data = self._read_json_body()
        job_id = req_data.get("job_id") or cnc_bridge.extract_job_id_from_headers(self.headers)
        machine_id = str(req_data.get("machine_id") or self.headers.get("X-KiBlocks-Machine-Id") or "").strip()
        raw_ip = str(req_data.get("ip") or req_data.get("host") or "").strip()
        try:
            mod = cnc_bridge.get_pipeline_module()

            if path == "/api/macros_save":
                fname = os.path.basename(req_data.get("file", "").strip())
                if not fname:
                    raise ValueError("Filename required")
                if not fname.lower().endswith((".gcode", ".nc", ".ngc", ".tap")):
                    fname += ".gcode"
                macros_dir = os.path.join(BASE_DIR, "macros")
                os.makedirs(macros_dir, exist_ok=True)
                with open(os.path.join(macros_dir, fname), "w", encoding="utf-8") as f:
                    f.write(req_data.get("content", ""))
                self._send_json(200, {"success": True, "file": fname})
                return True

            if path == "/api/macros_run":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                fname = os.path.basename(req_data.get("file", ""))
                fpath = os.path.join(BASE_DIR, "macros", fname)
                if not os.path.isfile(fpath):
                    self._send_json(404, {"success": False, "error": f"Macro {fname} not found"})
                    return True
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    ok, msg = mod.stream_gcode_to_fluidnc(target_ip, f.read(), timeout=45.0, machine_id=br.machine_id)
                self._send_json(200, {"success": ok, "message": msg, "machine_id": br.machine_id})
                return True

            if path == "/api/heightmap_scan":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                scan_kwargs = mod.extract_heightmap_scan_kwargs(req_data)
                ok, data = mod.scan_bed_heightmap(
                    ip=target_ip,
                    machine_id=br.machine_id,
                    job_id=job_id or None,
                    **scan_kwargs,
                )
                re_leveled_count = 0
                if isinstance(data, dict) and data.get("probed_count", 0) >= 1 and "error" not in data:
                    data = bucket_fs.save_heightmap(data, machine_id=br.machine_id, job_id=job_id or None)
                    re_leveled_count = _sync_heightmap_and_relevel_job(
                        mod, bucket_fs, data, machine_id=br.machine_id, machine_name=br.name, job_id=job_id or None
                    )
                self._send_json(200, {
                    "success": ok,
                    **data,
                    "re_leveled_count": re_leveled_count,
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=br.machine_id),
                })
                return True

            if path == "/api/heightmap/probe_test":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                pin_info = mod.probe_bridge_pin_status(target_ip, machine_id=br.machine_id)
                self._send_json(200, {"success": True, **pin_info})
                return True

            if path == "/api/heightmap_scan/abort":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                self._send_json(200, {"success": True, "scan_state": br.abort_heightmap_scan()})
                return True

            if path == "/api/heightmap/select":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                hm_id = str(req_data.get("heightmap_id") or "").strip()
                hm = bucket_fs.get_heightmap(hm_id=hm_id, machine_id=br.machine_id, job_id=job_id or None)
                if not hm:
                    self._send_json(404, {"success": False, "error": f"Heightmap '{hm_id}' not found in bucket."})
                    return True
                hm["activated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
                hm = bucket_fs.save_heightmap(hm, hm_id=hm.get("heightmap_id"), machine_id=br.machine_id, job_id=job_id or None)
                re_leveled_count = _sync_heightmap_and_relevel_job(
                    mod, bucket_fs, hm, machine_id=br.machine_id, machine_name=br.name, job_id=job_id or None
                )
                self._send_json(200, {
                    "success": True,
                    "heightmap": hm,
                    "re_leveled_count": re_leveled_count,
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=br.machine_id),
                })
                return True

            if path == "/api/heightmap/save":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                hm_in = req_data.get("heightmap") if isinstance(req_data.get("heightmap"), dict) else req_data
                if not isinstance(hm_in, dict) or not isinstance(hm_in.get("points"), list):
                    self._send_json(400, {"success": False, "error": "Invalid heightmap payload: 'points' list required."})
                    return True
                hm_in = dict(hm_in)
                hm_in["activated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
                saved = bucket_fs.save_heightmap(hm_in, hm_id=hm_in.get("heightmap_id"), machine_id=br.machine_id, job_id=job_id or None)
                re_leveled_count = _sync_heightmap_and_relevel_job(
                    mod, bucket_fs, saved, machine_id=br.machine_id, machine_name=br.name, job_id=job_id or None
                )
                self._send_json(200, {
                    "success": True,
                    "heightmap": saved,
                    "re_leveled_count": re_leveled_count,
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=br.machine_id),
                })
                return True

            if path == "/api/heightmap/delete":
                hm_id = str(req_data.get("heightmap_id") or "").strip()
                deleted = bucket_fs.delete_heightmap(hm_id)
                self._send_json(200, {
                    "success": deleted,
                    "deleted_heightmap_id": hm_id,
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=machine_id or None),
                })
                return True

            if path == "/api/gcode/relevel_all":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                hm_id = str(req_data.get("heightmap_id") or "").strip() or None
                re_cnt, used_hm = _relevel_jobs_with_active_heightmap(
                    mod, bucket_fs, jobs_col_obj=jobs_col,
                    target_job_id=job_id or None, hm_id=hm_id,
                    machine_id=br.machine_id, machine_name=br.name,
                )
                if not _has_valid_heightmap_points(used_hm):
                    self._send_json(400, {"success": False, "needs_scan": True, "error": "No valid bed heightmap found in bucket."})
                    return True
                leveled_map = bucket_fs.list_leveled_gcodes(job_id, active_hm=used_hm, level_params=_active_level_params(mod)) if job_id else {}
                self._send_json(200, {
                    "success": True,
                    "re_leveled_count": re_cnt,
                    "heightmap_id": (used_hm or {}).get("heightmap_id", ""),
                    "leveled_files": leveled_map,
                })
                return True

            if path == "/api/gcode/apply_heightmap":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                fname = os.path.basename(req_data.get("filename", ""))
                hm_id = str(req_data.get("heightmap_id") or "").strip() or None
                flat_p, is_macro = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id or None, prefer_leveled=False)
                if not flat_p or not os.path.isfile(flat_p):
                    self._send_json(404, {"success": False, "error": f"Flat G-code file '{fname}' not found."})
                    return True
                ui_patch = {}
                if req_data.get("high_spot_boost_mm") is not None:
                    ui_patch["hm_high_spot_boost_mm"] = float(req_data["high_spot_boost_mm"])
                if req_data.get("z_offset_mm") is not None:
                    ui_patch["hm_z_offset_mm"] = float(req_data["z_offset_mm"])
                if ui_patch:
                    mod.save_ui_config(ui_patch)
                lev_res = _ensure_leveled_gcode_for_request(
                    mod,
                    bucket_fs,
                    fname,
                    flat_p,
                    job_id=job_id or None,
                    machine_id=br.machine_id,
                    machine_name=br.name,
                    hm_id=hm_id,
                    is_macro=is_macro,
                    apply_alignment=bool(req_data.get("apply_alignment", True)),
                    segment_len_mm=float(req_data.get("segment_len_mm", 2.0)),
                    save_to_bucket=bool(req_data.get("save_to_bucket", True)),
                    force_regenerate=True,
                    high_spot_boost_mm=ui_patch.get("hm_high_spot_boost_mm"),
                    z_offset_mm=ui_patch.get("hm_z_offset_mm"),
                )
                if not lev_res.get("ok"):
                    self._send_json(400, {
                        "success": False,
                        "needs_scan": bool(lev_res.get("needs_scan")),
                        "error": lev_res.get("error", "No valid bed heightmap found."),
                    })
                    return True
                hm = lev_res.get("hm") or {}
                self._send_json(200, {
                    "success": True,
                    "mode": lev_res.get("mode", "leveled"),
                    "filename": fname,
                    "is_macro": is_macro,
                    "gcode": lev_res["gcode"],
                    "stats": lev_res["stats"],
                    "saved_in_bucket": bool(lev_res.get("meta")),
                    "leveled_bucket_url": lev_res.get("bucket_url", ""),
                    "leveled_meta": lev_res.get("meta") or {},
                    "heightmap": {k: v for k, v in hm.items() if k not in ("points", "z_matrix", "dz_matrix")},
                })
                return True

            if path == "/api/gcode/extract_region":
                br, rm_mdoc = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                fname = os.path.basename(req_data.get("filename", ""))
                inline_src = req_data.get("gcode", "")
                flat_txt = inline_src if (isinstance(inline_src, str) and inline_src.strip()) else ""
                if not flat_txt and fname:
                    flat_p, _ = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id or None, prefer_leveled=False)
                    if not flat_p or not os.path.isfile(flat_p):
                        self._send_json(404, {"success": False, "error": f"Flat G-code file '{fname}' not found."})
                        return True
                    with open(flat_p, "r", encoding="utf-8", errors="replace") as gf:
                        flat_txt = gf.read()
                if not flat_txt:
                    self._send_json(400, {"success": False, "error": "Source filename or G-code text is required."})
                    return True

                reg = mod.extract_region_gcode(
                    flat_txt,
                    x_min=float(req_data.get("x_min", 0.0)),
                    x_max=float(req_data.get("x_max", 50.0)),
                    y_min=float(req_data.get("y_min", 0.0)),
                    y_max=float(req_data.get("y_max", 50.0)),
                    margin=float(req_data.get("margin", 0.5)),
                    mode=str(req_data.get("mode", "clip")),
                    z_offset_mm=float(req_data.get("z_offset_mm", 0.0)),
                    feed_override=(float(req_data["feed_override"]) if req_data.get("feed_override") not in (None, "", 0, "0") else None),
                    passes=int(req_data.get("passes", 1)),
                    skip_m0=bool(req_data.get("skip_m0", False)),
                    source_filename=fname,
                    park_x=float((((rm_mdoc or getattr(br, "profile", None) or {}).get("work_area") or {}).get("bed_travel_x_mm", 275.0))),
                )
                out_gcode = reg["gcode"]
                hm_applied = False
                hm_id_used = ""
                if bool(req_data.get("apply_heightmap", False)) and not reg["stats"]["empty"]:
                    hm = _resolve_active_heightmap(
                        mod,
                        bucket_fs,
                        hm_id=str(req_data.get("heightmap_id") or "").strip() or None,
                        machine_id=br.machine_id,
                        job_id=job_id or None,
                    )
                    if _has_valid_heightmap_points(hm):
                        al = mod.load_board_alignment() if hasattr(mod, "load_board_alignment") else None
                        res_hm = mod.transform_gcode_with_heightmap(out_gcode, hm, alignment_data=al, source_filename=fname)
                        out_gcode = res_hm["gcode"]
                        hm_applied = bool(res_hm.get("applied"))
                        hm_id_used = (res_hm.get("stats") or {}).get("heightmap_id", "")

                self._send_json(200, {
                    "success": True,
                    "filename": fname,
                    "gcode": out_gcode,
                    "flat_gcode": reg["gcode"],
                    "leveled_applied": hm_applied,
                    "heightmap_id": hm_id_used,
                    "stats": reg["stats"],
                })
                return True

            if path == "/api/gcode/inspect":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                fname = os.path.basename(req_data.get("filename", ""))
                mode = str(req_data.get("mode") or "flat").lower().strip()
                hm_id = str(req_data.get("heightmap_id") or "").strip() or None
                flat_p, is_macro = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id or None, prefer_leveled=False)
                if not flat_p or not os.path.isfile(flat_p):
                    self._send_json(404, {"success": False, "error": f"File '{fname}' not found."})
                    return True
                active_hm = _resolve_active_heightmap(mod, bucket_fs, hm_id=hm_id, machine_id=br.machine_id, job_id=job_id or None)
                out_mode = "flat"
                l_meta = None
                regenerated = False
                gcode_txt = ""
                if mode == "leveled":
                    lev_res = _ensure_leveled_gcode_for_request(
                        mod,
                        bucket_fs,
                        fname,
                        flat_p,
                        job_id=job_id or None,
                        machine_id=br.machine_id,
                        machine_name=br.name,
                        hm_id=hm_id,
                        is_macro=is_macro,
                        save_to_bucket=True,
                    )
                    if lev_res.get("ok"):
                        gcode_txt = lev_res["gcode"]
                        out_mode = lev_res.get("mode", "leveled")
                        l_meta = lev_res.get("meta")
                        regenerated = bool(lev_res.get("regenerated", False))
                        active_hm = lev_res.get("hm") or active_hm
                    else:
                        with open(flat_p, "r", encoding="utf-8", errors="replace") as gf:
                            gcode_txt = gf.read()
                else:
                    with open(flat_p, "r", encoding="utf-8", errors="replace") as gf:
                        gcode_txt = gf.read()
                    leveled_map = bucket_fs.list_leveled_gcodes(job_id, active_hm=active_hm, level_params=_active_level_params(mod)) if job_id else {}
                    l_meta = leveled_map.get(fname)
                self._send_json(200, {
                    "success": True,
                    "filename": fname,
                    "mode": out_mode,
                    "is_macro": is_macro,
                    "regenerated": regenerated,
                    "has_leveled_in_bucket": bool(l_meta),
                    "leveled_meta": l_meta,
                    "active_heightmap_id": (active_hm or {}).get("heightmap_id", ""),
                    "saved_heightmaps": bucket_fs.list_heightmaps(machine_id=br.machine_id),
                    "gcode": gcode_txt,
                })
                return True

            if path == "/api/fluidnc_cmd":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                ok, msg = mod.send_fluidnc_plain_cmd(target_ip, req_data.get("cmd", "?").strip(), machine_id=br.machine_id)
                self._send_json(200, {
                    "success": ok,
                    "message": msg,
                    "error": None if ok else msg,
                    "cnc_error": br.get_last_cnc_error(),
                    "bridge": br.get_status_snapshot(probe_if_idle=False),
                    "machine_id": br.machine_id,
                })
                return True

            if path == "/api/fluidnc_error_clear":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                br.clear_cnc_error(broadcast=True)
                self._send_json(200, {
                    "success": True,
                    "bridge": br.get_status_snapshot(probe_if_idle=False),
                    "machine_id": br.machine_id,
                })
                return True

            if path == "/api/ui_config":
                updated_cfg = mod.save_ui_config(req_data)
                re_cnt = 0
                if any(k in req_data for k in ("enable_heightmap_leveling", "hm_high_spot_boost_mm", "hm_z_offset_mm")):
                    br_cfg, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                    re_cnt, _ = _relevel_jobs_with_active_heightmap(
                        mod, bucket_fs, jobs_col_obj=jobs_col,
                        target_job_id=job_id or None,
                        machine_id=br_cfg.machine_id if machine_id else None,
                        machine_name=br_cfg.name if machine_id else "",
                    )
                self._send_json(200, {"success": True, "re_leveled_count": re_cnt, **updated_cfg})
                return True

            if path == "/api/board_alignment_save":
                if req_data.get("reset"):
                    res_obj = mod.compute_4pt_edge_alignment((0.0, 30.0), (0.0, 115.0), (45.0, 0.0), (165.0, 0.0), enabled=False)
                elif "points" in req_data:
                    pts = req_data["points"]
                    res_obj = mod.compute_4pt_edge_alignment(
                        tuple(pts["l1"]), tuple(pts["l2"]), tuple(pts["f1"]), tuple(pts["f2"]),
                        enabled=bool(req_data.get("enabled", True)),
                    )
                else:
                    cur = mod.load_board_alignment()
                    cur["enabled"] = bool(req_data.get("enabled", cur.get("enabled", False)))
                    with open(os.path.join(BASE_DIR, "macros", "board_alignment.json"), "w", encoding="utf-8") as af:
                        json.dump(cur, af, indent=2)
                    res_obj = cur
                br_al, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                re_cnt, _ = _relevel_jobs_with_active_heightmap(
                    mod, bucket_fs, jobs_col_obj=jobs_col,
                    target_job_id=job_id or None,
                    machine_id=br_al.machine_id if machine_id else None,
                    machine_name=br_al.name if machine_id else "",
                )
                self._send_json(200, {"success": True, "re_leveled_count": re_cnt, **res_obj})
                return True

            if path == "/api/board_alignment_probe":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                ok, data = mod.probe_4pt_edge_alignment(ip=target_ip, machine_id=br.machine_id)
                re_cnt = 0
                if ok:
                    re_cnt, _ = _relevel_jobs_with_active_heightmap(
                        mod, bucket_fs, jobs_col_obj=jobs_col,
                        target_job_id=job_id or None,
                        machine_id=br.machine_id, machine_name=br.name,
                    )
                self._send_json(200, {"success": ok, "re_leveled_count": re_cnt, **data})
                return True

            if path == "/api/cnc_connect":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                transport = req_data.get("transport")
                ip = _effective_bridge_ip(br, raw_ip, machine_id) if (raw_ip or machine_id) else None
                serial_port = req_data.get("port") or req_data.get("serial_port")
                baudrate = req_data.get("baudrate")
                net_port = req_data.get("net_port")
                firmware = req_data.get("firmware")
                action = req_data.get("action", "connect")
                if br.machine_id == mod.CNC_POOL.default_machine_id:
                    cfg_patch = {}
                    if transport is not None:
                        cfg_patch["cnc_transport"] = transport
                    if serial_port is not None:
                        cfg_patch["cnc_serial_port"] = serial_port
                    if baudrate is not None:
                        cfg_patch["cnc_baudrate"] = int(baudrate)
                    if cfg_patch:
                        mod.save_ui_config(cfg_patch)
                ok, msg, snap = br.connect(
                    transport=transport, ip=ip, serial_port=serial_port,
                    baudrate=int(baudrate) if baudrate is not None else None,
                    action=action,
                    firmware=firmware,
                    net_port=int(net_port) if net_port is not None else None,
                )
                self._send_json(200, {"success": ok, "message": msg, "bridge": snap, "machine_id": br.machine_id})
                return True

            if path == "/api/fluidnc_stream_start":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                fname = os.path.basename(req_data.get("filename", ""))
                inline_gcode = req_data.get("gcode", "")
                gcode_mode = str(req_data.get("gcode_mode") or "auto").lower().strip()
                hm_id = str(req_data.get("heightmap_id") or "").strip() or None
                routine_id = str(req_data.get("routine_id") or "").strip()
                is_macro = bool(req_data.get("is_macro") or routine_id)
                if routine_id and not inline_gcode:
                    rdoc = _get_routines_col().find_one({"_id": routine_id}) or _get_routines_col().find_one({"routine_id": routine_id})
                    if rdoc:
                        inline_gcode = rdoc.get("gcode", "")
                        if not fname:
                            fname = f"{rdoc.get('name', routine_id)}.gcode"
                disp = _prepare_gcode_for_dispatch(
                    mod,
                    bucket_fs,
                    fname,
                    gcode_mode,
                    job_id=job_id or None,
                    machine_id=br.machine_id,
                    machine_name=br.name,
                    hm_id=hm_id,
                    is_macro=is_macro,
                    inline_gcode=inline_gcode,
                    routine_id=routine_id,
                )
                if not disp.get("ok"):
                    self._send_json(int(disp.get("status", 400)), {
                        "success": False,
                        "needs_scan": bool(disp.get("needs_scan")),
                        "error": disp.get("error", "Unable to resolve G-code."),
                    })
                    return True
                res_obj = mod.start_fluidnc_stream_session(
                    target_ip,
                    disp["gcode"],
                    filename=fname,
                    is_macro=bool(disp.get("is_macro", is_macro)),
                    machine_id=br.machine_id,
                )
                res_obj["gcode_mode"] = disp.get("effective_mode", gcode_mode)
                res_obj["heightmap_id"] = disp.get("heightmap_id", "")
                res_obj["regenerated"] = bool(disp.get("regenerated", False))
                self._send_json(200, res_obj)
                return True

            if path == "/api/fluidnc_stream_action":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                res_obj = mod.fluidnc_stream_action(req_data.get("action", "continue"), ip=target_ip, machine_id=br.machine_id)
                self._send_json(200, res_obj)
                return True

            if path == "/api/fluidnc_stream":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                fname = os.path.basename(req_data.get("filename", ""))
                inline_gcode = req_data.get("gcode", "")
                gcode_mode = str(req_data.get("gcode_mode") or "auto").lower().strip()
                hm_id = str(req_data.get("heightmap_id") or "").strip() or None
                disp = _prepare_gcode_for_dispatch(
                    mod,
                    bucket_fs,
                    fname,
                    gcode_mode,
                    job_id=job_id or None,
                    machine_id=br.machine_id,
                    machine_name=br.name,
                    hm_id=hm_id,
                    is_macro=bool(req_data.get("is_macro")),
                    inline_gcode=inline_gcode,
                )
                if not disp.get("ok"):
                    self._send_json(int(disp.get("status", 400)), {
                        "success": False,
                        "needs_scan": bool(disp.get("needs_scan")),
                        "error": disp.get("error", "Unable to resolve G-code."),
                    })
                    return True
                ok, msg = mod.stream_gcode_to_fluidnc(target_ip, disp["gcode"], machine_id=br.machine_id)
                self._send_json(200, {
                    "success": ok,
                    "message": msg,
                    "gcode_mode": disp.get("effective_mode", gcode_mode),
                    "heightmap_id": disp.get("heightmap_id", ""),
                    "regenerated": bool(disp.get("regenerated", False)),
                    "machine_id": br.machine_id,
                })
                return True

            if path == "/api/printer_config":
                cfg_p = os.path.join(BASE_DIR, "manufacture_config.json")
                cfg = {}
                if os.path.exists(cfg_p):
                    with open(cfg_p, "r", encoding="utf-8") as cf:
                        cfg = json.load(cf)
                p_cfg = cfg.setdefault("inkjet_printer", {})
                for k in ("port", "connection_type"):
                    if k in req_data:
                        p_cfg[k] = str(req_data[k]).strip()
                for k in ("baudrate", "dpi", "uv_led_power_pct"):
                    if k in req_data:
                        p_cfg[k] = int(req_data[k])
                for k in ("x_offset_mm", "y_offset_mm", "pass_speed_mm_s"):
                    if k in req_data:
                        p_cfg[k] = float(req_data[k])
                if "uv_cure_enabled" in req_data:
                    p_cfg["uv_cure_enabled"] = bool(req_data["uv_cure_enabled"])
                with open(cfg_p, "w", encoding="utf-8") as cf:
                    json.dump(cfg, cf, indent=2)
                self._send_json(200, {"success": True, "config": p_cfg})
                return True

            if path == "/api/printer_test":
                port = str(req_data.get("port", "auto"))
                baud = int(req_data.get("baudrate", 115200))
                ok, msg = mod.send_stm32_usb_payload(port, baud, ["INKJET:PING", "M115"])
                self._send_json(200, {"success": ok, "message": msg})
                return True

            if path == "/api/printer_print":
                fname = os.path.basename(req_data.get("filename", ""))
                fpath, _ = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id)
                if not fpath:
                    self._send_json(404, {"success": False, "error": f"Print job {fname} not found"})
                    return True
                with open(fpath, "r", encoding="utf-8") as jf:
                    pjob = json.load(jf)
                cfg = {}
                cfg_p = os.path.join(BASE_DIR, "manufacture_config.json")
                if os.path.exists(cfg_p):
                    with open(cfg_p, "r", encoding="utf-8") as cf:
                        cfg = json.load(cf)
                p_cfg = cfg.get("inkjet_printer", {})
                port = str(req_data.get("port") or p_cfg.get("port", "auto"))
                baud = int(req_data.get("baudrate") or p_cfg.get("baudrate", 115200))
                x_off, y_off = float(p_cfg.get("x_offset_mm", 0.0)), float(p_cfg.get("y_offset_mm", 0.0))
                uv_pwr = int(p_cfg.get("uv_led_power_pct", 85)) if p_cfg.get("uv_cure_enabled", True) else 0
                dpi = int(p_cfg.get("dpi", pjob.get("dpi", 600)))
                lines = [f"INKJET:INIT DPI={dpi} UV={uv_pwr}", f"INKJET:OFFSET X={x_off:.3f} Y={y_off:.3f}"]
                for poly in pjob.get("polylines", []):
                    if poly:
                        x0, y0 = poly[0]
                        lines.extend([f"G0 X{x0 + x_off:.3f} Y{y0 + y_off:.3f}", "JET:1"])
                        lines.extend(f"G1 X{px + x_off:.3f} Y{py + y_off:.3f}" for px, py in poly[1:])
                        lines.append("JET:0")
                lines.append("INKJET:DONE")
                ok, msg = mod.send_stm32_usb_payload(port, baud, lines)
                self._send_json(200, {"success": ok, "message": msg, "commands": len(lines)})
                return True

            if path == "/api/send_existing_gcode":
                br, _ = _resolve_bridge_for_request(mod, machine_id=machine_id, ip=raw_ip, job_id=job_id)
                target_ip = _effective_bridge_ip(br, raw_ip, machine_id)
                fname = os.path.basename(req_data.get("filename", ""))
                target = req_data.get("target", "sd")
                gcode_mode = str(req_data.get("gcode_mode") or "auto").lower().strip()
                hm_id = str(req_data.get("heightmap_id") or "").strip() or None
                inline_gcode = req_data.get("gcode")
                if br.firmware not in ("fluidnc", "klipper"):
                    self._send_json(200, {"success": False, "error": f"File upload not supported on {br.firmware.upper()}; use Run Stream instead."})
                    return True
                disp = _prepare_gcode_for_dispatch(
                    mod,
                    bucket_fs,
                    fname,
                    gcode_mode,
                    job_id=job_id or None,
                    machine_id=br.machine_id,
                    machine_name=br.name,
                    hm_id=hm_id,
                    inline_gcode=inline_gcode,
                )
                if not disp.get("ok"):
                    self._send_json(int(disp.get("status", 400)), {
                        "success": False,
                        "needs_scan": bool(disp.get("needs_scan")),
                        "error": disp.get("error", f"File {fname} not found"),
                    })
                    return True
                gcode_mode = disp.get("effective_mode", gcode_mode)
                content_bytes = disp["gcode"].encode("utf-8")
                snap = br.get_status_snapshot(probe_if_idle=True, ip=target_ip)
                if not snap.get("online"):
                    self._send_json(200, {"success": False, "error": f"Controller offline: {snap.get('status', 'Offline')}"})
                    return True
                ok, msg = br.upload_gcode(fname, content_bytes, target=target)
                run_now = bool(req_data.get("run", False))
                if ok and run_now:
                    if br.firmware == "fluidnc":
                        run_cmd = f"${'SD' if target == 'sd' else 'LocalFS'}/Run=/{fname.lstrip('/')}"
                        run_ok, run_msg = br.send_command(target_ip, run_cmd, timeout=5.0)
                        if not run_ok:
                            run_ok, run_msg = mod.run_gcode_on_fluidnc(target_ip, fname, target=target)
                        ok = ok and run_ok
                        msg = f"{msg} | {run_msg}"
                    elif br.firmware == "klipper":
                        try:
                            st_url = f"http://{br.ip}:{br.net_port or 7125}/printer/print/start?filename={urllib.parse.quote(fname)}"
                            st_req = urllib.request.Request(st_url, data=b"", method="POST")
                            with urllib.request.urlopen(st_req, timeout=5.0) as sr:
                                msg = f"{msg} | Klipper print started ({sr.status})"
                        except Exception as ke:
                            ok = False
                            msg = f"{msg} | Start print error: {ke}"
                self._send_json(200, {
                    "success": ok,
                    "filename": fname,
                    "gcode_mode": gcode_mode,
                    "message": msg,
                    "machine_id": br.machine_id,
                })
                return True

        except Exception as exc:
            if _is_client_disconnect(exc):
                self.close_connection = True
                return True
            self._send_json(500, {"success": False, "error": str(exc)})
            return True
        return True

    # ── Order Ingest, Gerber Rendering & Costing ────────────────────────────

    def _ingest_order_files(self, order_id: str, order_dir: str, state: Dict[str, Any]):
        import_type = state.get("import_type", "folder")
        rel_map: Dict[str, str] = {}
        source_label = ""
        if import_type == "folder":
            raw_folder = (state.get("folder_name") or "").strip()
            if not raw_folder:
                return False, "Please select or enter a Gerber folder path.", rel_map, source_label
            src_folder = os.path.abspath(raw_folder if os.path.isabs(raw_folder) else os.path.join(BASE_DIR, raw_folder))
            if not os.path.isdir(src_folder):
                return False, f"Folder '{raw_folder}' not found on server.", rel_map, source_label
            copied = 0
            for fn in sorted(os.listdir(src_folder)):
                if fn.startswith("."):
                    continue
                fp = os.path.join(src_folder, fn)
                if os.path.isfile(fp):
                    shutil.copy2(fp, os.path.join(order_dir, fn))
                    rel_map[fn] = fn
                    copied += 1
            if copied == 0:
                return False, f"No files found inside '{raw_folder}'.", rel_map, source_label
            source_label = raw_folder
            return True, "", rel_map, source_label

        if import_type == "zip_base64":
            b64 = state.get("zip_base64", "")
            if "," in b64:
                b64 = b64.split(",", 1)[1]
            if not b64:
                return False, "Empty ZIP payload.", rel_map, source_label
            zip_bytes = base64.b64decode(b64)
            ok, msg, extracted = bucket_fs.extract_zip_into_order(order_id, zip_bytes)
            for ef in extracted:
                rel_map[ef] = ef
            source_label = (state.get("zip_name") or "").strip() or "Uploaded ZIP"
            return ok, msg, rel_map, source_label

        if import_type in ("files_base64", "folder_files_base64"):
            files = state.get("files", [])
            if not files:
                return False, "No files selected.", rel_map, source_label
            written = 0
            root_folder = (state.get("folder_label") or "").strip()
            for item in files:
                rel_p = (item.get("relative_path") or item.get("name") or "").replace("\\", "/").lstrip("/")
                fname = os.path.basename(rel_p)
                if not root_folder and "/" in rel_p:
                    root_folder = rel_p.split("/", 1)[0]
                b64 = item.get("content_base64", "")
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                if fname and b64 and not fname.startswith("."):
                    with open(os.path.join(order_dir, fname), "wb") as f:
                        f.write(base64.b64decode(b64))
                    rel_map[fname] = rel_p
                    written += 1
            if written == 0:
                return False, "No readable files in selection.", rel_map, source_label
            source_label = root_folder or ("Uploaded Folder" if import_type == "folder_files_base64" else "Selected Files")
            return True, "", rel_map, source_label

        return False, f"Unsupported import_type: {import_type}", rel_map, source_label

    @staticmethod
    def _classify_file_role(rel_path: str, layer_map: Dict[str, Any], drills_map: Dict[str, Any]):
        role_labels = {
            "outline": ("Edge Cuts / Outline", "gerber"),
            "copper_top": ("Top Copper (F.Cu)", "gerber"),
            "copper_bottom": ("Bottom Copper (B.Cu)", "gerber"),
            "mask_top": ("Top Solder Mask", "gerber"),
            "mask_bottom": ("Bottom Mask", "gerber"),
            "silkscreen_top": ("Top Silkscreen", "gerber"),
            "silkscreen_bottom": ("Bottom Silkscreen", "gerber"),
        }
        for key, (lbl, cat) in role_labels.items():
            if (layer_map.get(key) or {}).get("file") == rel_path:
                return key, lbl, cat
        for dk, dv in drills_map.items():
            if isinstance(dv, dict) and dv.get("file") == rel_path:
                is_npth = dk.startswith("npth") or dv.get("plated") is False
                return f"drill_{dk}", "NPTH Drill" if is_npth else "PTH Drill", "drill"

        fn_l = os.path.basename(rel_path).lower()
        if "paste" in fn_l or fn_l.endswith((".gtp", ".gbp")):
            return "paste", "Solder Paste", "gerber"
        if fn_l.endswith(".gbrjob"):
            return "gbrjob", "Gerber Job Metadata", "meta"
        if fn_l.endswith(".json"):
            return "metadata_json", "Project Metadata JSON", "meta"
        if fn_l.endswith((".gbr", ".ger", ".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gbo", ".gko", ".gm1", ".g1", ".g2")):
            return "extra_gerber", "Gerber File", "gerber"
        if fn_l.endswith((".drl", ".xln", ".exc")):
            return "extra_drill", "Drill File", "drill"
        return "other", "Auxiliary File", "other"

    def _build_folder_manifest(
        self,
        root_dir: str,
        all_files: List[str],
        layer_map: Dict[str, Any],
        drills_map: Dict[str, Any],
        import_type: str = "",
        source_label: str = "",
        rel_path_map: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        rel_map = rel_path_map or {}
        file_details: List[Dict[str, Any]] = []
        total_bytes = 0
        for rel_p in sorted(all_files):
            full_p = os.path.join(root_dir, rel_p)
            size_b = os.path.getsize(full_p) if os.path.isfile(full_p) else 0
            total_bytes += size_b
            role_key, role_label, category = self._classify_file_role(rel_p, layer_map, drills_map)
            disp_path = rel_map.get(rel_p, rel_p).replace("\\", "/")
            subfolder = os.path.dirname(disp_path) or "/"
            file_details.append({
                "path": disp_path,
                "stored_file": rel_p,
                "name": os.path.basename(rel_p),
                "subfolder": subfolder,
                "size_bytes": size_b,
                "role": role_key,
                "role_label": role_label,
                "category": category,
            })

        return {
            "source_summary": {
                "import_type": import_type,
                "source_label": source_label or "Imported Files",
                "total_files": len(file_details),
                "total_bytes": total_bytes,
                "gerber_count": sum(1 for f in file_details if f["category"] == "gerber"),
                "drill_count": sum(1 for f in file_details if f["category"] == "drill"),
            },
            "file_details": file_details,
        }

    def _build_and_analyze_order(
        self,
        order_id: str,
        order_dir: str,
        state: Dict[str, Any],
        status: str = "draft",
        render_thumbnail: bool = False,
        render_kicad: bool = True,
        render_final: bool = True,
        cached_order: Optional[Dict[str, Any]] = None,
    ):
        all_files: List[str] = []
        if os.path.isdir(order_dir):
            for root, _, files in os.walk(order_dir):
                for fn in files:
                    all_files.append(os.path.relpath(os.path.join(root, fn), order_dir))
        sorted_files = sorted(all_files)

        pcb_id = (state.get("pcb_id") or "").strip() or _get_next_pcb_id()
        raw_name = (state.get("project_name") or "").strip()
        if not raw_name or raw_name == "Untitled PCB":
            order_name = pcb_id
        else:
            order_name = os.path.basename(os.path.normpath(raw_name)) if ("/" in raw_name or "\\" in raw_name) else raw_name

        layer_map = self._detect_layers(all_files)
        drills_map = self._detect_drills(all_files)
        fab_method = state.get("fabrication_method", "CNC Milling")

        files_unchanged = bool(
            cached_order
            and all_files
            and ((cached_order.get("pcb_files") or {}).get("all_files") == sorted_files)
        )
        cached_dfm = cached_order.get("dfm") if files_unchanged else None
        if (
            files_unchanged
            and isinstance(cached_dfm, dict)
            and (cached_dfm.get("metrics") or {}).get("fabrication_method") == fab_method
            and cached_dfm.get("status") != "pending"
        ):
            dfm_report = cached_dfm
        elif all_files:
            dfm_report = DFMAnalyzer.analyze_layers(order_dir, layer_map, drills_map, fabrication_method=fab_method)
        else:
            dfm_report = {
                "status": "pending",
                "issues": [],
                "metrics": {"drill_diameters": [], "total_holes": 0, "total_slots": 0, "min_drill_dia_mm": 0.0},
            }

        parsed_dims = _parse_outline_dimensions(order_dir, layer_map, drills_map) if all_files else None
        cached_dims = (cached_order.get("physical_specs") or {}).get("dimensions_mm") if (files_unchanged and cached_order) else None
        dims = parsed_dims or cached_dims or state.get("dimensions_mm") or {"width": 50.0, "height": 50.0}
        auto_dims = True
        if state.get("dimensions_mm") and state.get("auto_dims") is False:
            try:
                mw = round(float(state["dimensions_mm"].get("width") or 0), 2)
                mh = round(float(state["dimensions_mm"].get("height") or 0), 2)
                if mw > 0.5 and mh > 0.5:
                    dims = {"width": mw, "height": mh}
                    auto_dims = False
            except Exception:
                pass
        cached_det_units = (cached_order.get("pcb_info") or {}).get("detected_units") if files_unchanged else None
        detected_units = cached_det_units if (files_unchanged and cached_det_units) else (_detect_gerber_units(order_dir, layer_map, drills_map) if all_files else None)
        chosen_units = (state.get("units") or detected_units or "mm") if state.get("_units_explicit") else (detected_units or state.get("units") or "mm")

        currency, country, svc_charge, quotation_cfg = _get_account_currency_and_service()
        price_labels = QuotationService.get_option_price_labels(quotation_cfg, currency)

        sm_color = state.get("solder_mask_color", "green")
        silk_color = QuotationService.resolve_contrast_silkscreen(
            sm_color, state.get("silkscreen_color", "white"), quotation_cfg
        )
        surface = state.get("surface_finish", "LeadFree_HASL")
        material = state.get("material", "FR-4 Standard TG130-140")

        cat = quotation_cfg.get("option_catalog") or {}
        mask_entry = QuotationService._find_catalog_item(cat.get("solder_mask", []), sm_color)
        silk_entry = QuotationService._find_catalog_item(cat.get("silkscreen", []), silk_color)
        mask_hex = (mask_entry or {}).get("hex")
        silk_hex = (silk_entry or {}).get("hex")

        raw_layers = state.get("layer_count", 2)
        try:
            layer_val: Any = int(raw_layers)
        except Exception:
            m_l = re.search(r"(\d+)", str(raw_layers))
            layer_val = int(m_l.group(1)) if m_l else str(raw_layers)

        raw_thick = state.get("thickness_mm", 1.6)
        try:
            thick_val: Any = float(raw_thick)
        except Exception:
            thick_val = str(raw_thick)

        custom_extras = [str(x) for x in (state.get("custom_extras") or [])]

        specs = {
            "dimensions_mm": dims,
            "quantity": int(state.get("quantity", 5)),
            "layer_count": layer_val,
            "material": material,
            "fabrication_method": fab_method,
            "tool_used": state.get("tool_used", "KiCad"),
            "solder_mask_color": sm_color,
            "silkscreen_color": silk_color,
            "surface_finish": surface,
            "copper_weight": state.get("copper_weight", "1oz"),
            "thickness_mm": thick_val,
            "min_drill_dia_mm": dfm_report["metrics"]["min_drill_dia_mm"],
            "unique_drills_count": len(dfm_report["metrics"]["drill_diameters"]),
            "total_holes": dfm_report["metrics"]["total_holes"],
            "total_slots": dfm_report["metrics"]["total_slots"],
            "distinct_designs": int(state.get("distinct_designs", 1)),
            "gold_fingers": bool(state.get("gold_fingers", False)),
            "castellated_holes": bool(state.get("castellated_holes", False)),
            "without_producer_mark": bool(state.get("without_producer_mark", False)),
            "custom_extras": custom_extras,
            "currency": currency,
            "country": country,
            "service_charge": svc_charge,
        }
        rough_cost = QuotationService.calculate_rough_cost(specs, quotation_cfg) if all_files else None

        active_theme = _get_active_theme_mode()
        ts = int(time.time())
        thumbs_dir = bucket_fs.buckets["thumbnails"]
        sidecar_path = os.path.join(thumbs_dir, f"{order_id}_source.json")
        source_meta: Dict[str, Any] = {}
        if "_rel_map" in state or "_source_label" in state:
            source_meta = {
                "rel_map": state.get("_rel_map") or {},
                "source_label": state.get("_source_label") or "",
                "import_type": state.get("_import_type") or "",
            }
            try:
                with open(sidecar_path, "w", encoding="utf-8") as sf:
                    json.dump(source_meta, sf)
            except Exception:
                pass
        elif os.path.isfile(sidecar_path):
            try:
                with open(sidecar_path, "r", encoding="utf-8") as sf:
                    source_meta = json.load(sf)
            except Exception:
                pass

        folder_manifest = self._build_folder_manifest(
            order_dir,
            all_files,
            layer_map,
            drills_map,
            import_type=source_meta.get("import_type", state.get("import_type", "")),
            source_label=source_meta.get("source_label") or order_name,
            rel_path_map=source_meta.get("rel_map"),
        )

        kicad_layers = state.get("_cached_kicad_layers") or []
        if all_files and (render_kicad or not kicad_layers):
            kicad_layers = GerberRasterRenderer.render_kicad_layers(
                order_dir, layer_map, drills_map, thumbs_dir, prefix=order_id
            )
            for kl in kicad_layers:
                kl["url"] = f"{kl['url']}?t={ts}"

        preview_top_fn = f"{order_id}_preview_top.png"
        preview_bot_fn = f"{order_id}_preview_bottom.png"
        has_bottom = bool((layer_map.get("copper_bottom") or {}).get("present"))

        if all_files and render_final:
            top_out = os.path.join(thumbs_dir, preview_top_fn)
            if not GerberRasterRenderer.compose_side_from_cached_layers(
                thumbs_dir, order_id, top_out, dims_mm=dims, side="top",
                theme_mode=active_theme, mask_color_name=sm_color,
                silkscreen_color=silk_color, surface_finish=surface,
                mask_hex=mask_hex, silk_hex=silk_hex,
            ):
                GerberRasterRenderer.render_side(
                    order_dir, layer_map, top_out,
                    side="top", theme_mode=active_theme, mask_color_name=sm_color,
                    silkscreen_color=silk_color, surface_finish=surface, drills_map=drills_map,
                    mask_hex=mask_hex, silk_hex=silk_hex,
                )
            if has_bottom:
                bot_out = os.path.join(thumbs_dir, preview_bot_fn)
                if not GerberRasterRenderer.compose_side_from_cached_layers(
                    thumbs_dir, order_id, bot_out, dims_mm=dims, side="bottom",
                    theme_mode=active_theme, mask_color_name=sm_color,
                    silkscreen_color=silk_color, surface_finish=surface,
                    mask_hex=mask_hex, silk_hex=silk_hex,
                ):
                    GerberRasterRenderer.render_side(
                        order_dir, layer_map, bot_out,
                        side="bottom", theme_mode=active_theme, mask_color_name=sm_color,
                        silkscreen_color=silk_color, surface_finish=surface, drills_map=drills_map,
                        mask_hex=mask_hex, silk_hex=silk_hex,
                    )

        preview_top_exists = os.path.isfile(os.path.join(thumbs_dir, preview_top_fn))
        preview_bot_exists = has_bottom and os.path.isfile(os.path.join(thumbs_dir, preview_bot_fn))

        thumb_url = state.get("thumbnail_url")
        if all_files and render_thumbnail:
            thumb_fn = f"{order_id}.png"
            thumb_out = os.path.join(thumbs_dir, thumb_fn)
            if preview_top_exists:
                shutil.copy2(os.path.join(thumbs_dir, preview_top_fn), thumb_out)
            elif not GerberRasterRenderer.compose_side_from_cached_layers(
                thumbs_dir, order_id, thumb_out, dims_mm=dims, side="top",
                theme_mode=active_theme, mask_color_name=sm_color,
                silkscreen_color=silk_color, surface_finish=surface,
                mask_hex=mask_hex, silk_hex=silk_hex,
            ):
                GerberRasterRenderer.render_job_thumbnail(
                    order_dir, layer_map, drills_map, thumb_out,
                    theme_mode=active_theme, mask_color_name=sm_color,
                    silkscreen_color=silk_color, surface_finish=surface,
                    mask_hex=mask_hex, silk_hex=silk_hex,
                )
            thumb_url = f"/bucket/thumbnail/{thumb_fn}?t={ts}"

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        created_at = state.get("_preserved_created_at") or now_iso

        order_doc = {
            "_id": order_id,
            "order_id": order_id,
            "project_name": order_name,
            "pcb_info": {
                "pcb_id": pcb_id,
                "project_name": order_name,
                "tool_used": state.get("tool_used", "KiCad"),
                "units": chosen_units,
                "detected_units": detected_units,
                "fabrication_method": fab_method,
                "distinct_designs": specs["distinct_designs"],
                "without_producer_mark": specs["without_producer_mark"],
                "batch": {"quantity": specs["quantity"]},
            },
            "status": status,
            "created_at": created_at,
            "updated_at": now_iso,
            "physical_specs": {
                "dimensions_mm": dims,
                "gerber_dimensions_mm": parsed_dims or dims,
                "auto_dims": auto_dims,
                "layer_count": specs["layer_count"],
                "thickness_mm": specs["thickness_mm"],
                "material": state.get("material", "FR-4 Standard TG130-140"),
                "copper_weight": specs["copper_weight"],
                "surface_finish": specs["surface_finish"],
                "gold_fingers": specs["gold_fingers"],
                "castellated_holes": specs["castellated_holes"],
                "custom_extras": specs["custom_extras"],
                "min_track_space": state.get("min_track_space", "0.8mm / 0.3mm"),
                "min_hole_size": state.get("min_hole_size", "0.8mm"),
            },
            "visual_specs": {
                "solder_mask_color": sm_color,
                "solder_mask_hex": mask_hex,
                "silkscreen_color": silk_color,
                "silkscreen_hex": silk_hex,
                "thumbnail_theme": active_theme,
            },
            "pcb_files": {
                "layers": layer_map,
                "drills": drills_map,
                "all_files": sorted(all_files),
                "kicad_layers": kicad_layers,
                "board_rect_px": GerberRasterRenderer.get_cached_outline_rect_px(thumbs_dir, order_id) if all_files else None,
                "detected_units": detected_units,
                "source_summary": folder_manifest["source_summary"],
                "file_details": folder_manifest["file_details"],
            },
            "dfm": dfm_report,
            "costing": rough_cost,
            "preview_top_url": f"/bucket/thumbnail/{preview_top_fn}?t={ts}" if preview_top_exists else None,
            "preview_bottom_url": f"/bucket/thumbnail/{preview_bot_fn}?t={ts}" if preview_bot_exists else None,
            "thumbnail_url": thumb_url,
        }
        return order_doc, price_labels

    def _detect_layers(self, files: List[str]) -> Dict[str, Any]:
        return _detect_gerber_layers(files)

    def _detect_drills(self, files: List[str]) -> Dict[str, Any]:
        return _detect_drill_files(files)

    def _read_json_body(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 0:
                raw = self.rfile.read(length).decode("utf-8")
                return json.loads(raw)
        except Exception:
            pass
        return {}

    def _safe_end_headers(self) -> bool:
        """Flush HTTP response headers, returning False quietly if client closed socket."""
        try:
            self.end_headers()
            return True
        except Exception as exc:
            if _is_client_disconnect(exc):
                self.close_connection = True
                return False
            raise

    def _safe_write(self, payload: bytes) -> bool:
        """Write bytes to client socket, returning False quietly on client disconnect."""
        try:
            self.wfile.write(payload)
            return True
        except Exception as exc:
            if _is_client_disconnect(exc):
                self.close_connection = True
                return False
            raise

    def finish(self):
        try:
            super().finish()
        except Exception as exc:
            if not _is_client_disconnect(exc):
                raise

    def _send_json(self, status: int, data: Any):
        payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Access-Control-Allow-Origin", "*")
        if self._safe_end_headers():
            self._safe_write(payload)

    def _serve_file(self, file_path: str, content_type: str):
        try:
            with open(file_path, "rb") as f:
                content = f.read()
        except OSError:
            self._send_json(404, {"error": "File not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        if any(ct in content_type for ct in ("javascript", "text/css", "text/html")):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
        if self._safe_end_headers():
            self._safe_write(content)

    def _serve_download(self, file_path: str, filename: str):
        try:
            with open(file_path, "rb") as f:
                content = f.read()
        except OSError:
            self._send_json(404, {"error": "File not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(content)))
        if self._safe_end_headers():
            self._safe_write(content)

    def _serve_static(self, rel_path: str):
        static_dir = os.path.join(os.path.dirname(__file__), "static")
        full_path = os.path.abspath(os.path.join(static_dir, rel_path))
        if not full_path.startswith(static_dir) or not os.path.isfile(full_path):
            self._send_json(404, {"error": "Static file not found"})
            return
        mime = "text/plain"
        if full_path.endswith(".css"):
            mime = "text/css; charset=utf-8"
        elif full_path.endswith(".js"):
            mime = "application/javascript; charset=utf-8"
        elif full_path.endswith(".png"):
            mime = "image/png"
        elif full_path.endswith(".svg"):
            mime = "image/svg+xml"
        self._serve_file(full_path, mime)

    def _serve_index(self):
        tmpl_path = os.path.join(os.path.dirname(__file__), "templates", "index.html")
        if os.path.isfile(tmpl_path):
            self._serve_file(tmpl_path, "text/html; charset=utf-8")
        else:
            self._send_json(500, {"error": "index.html template not found"})


def _is_client_disconnect(exc: BaseException) -> bool:
    """Return True for benign client socket disconnects (BrokenPipe, ConnectionReset, EPIPE)."""
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (
        errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED, errno.ESHUTDOWN
    ):
        return True
    return False


class ThreadedWebAppServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        _, exc, _ = sys.exc_info()
        if exc is not None and _is_client_disconnect(exc):
            return
        super().handle_error(request, client_address)


def start_server(host=HOST, port=PORT):
    _sync_all_jobs_to_orders()
    _get_seeded_machines(sync_pool=True)
    server = ThreadedWebAppServer((host, port), WebAppHandler)
    print("=" * 74)
    print("  KiBlocks PCBFab — Gerber to G-Code CAM & Manufacturing Studio")
    print("=" * 74)
    print(f"  Live Server URL   : http://{host}:{port}/")
    print(f"  Database Backend  : {doc_db.backend_label}")
    print(f"  Buckets Directory : {BUCKETS_DIR}")
    print("  Press Ctrl+C to terminate server.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[SERVER] Web application server stopped.")


if __name__ == "__main__":
    start_server()
