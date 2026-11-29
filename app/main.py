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
from app.services import DFMAnalyzer, GerberRasterRenderer, QuotationService, JobPanelizerService, ThemeService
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
    for fn in files:
        fn_l = fn.lower()
        if fn_l.endswith((".drl", ".xln")) or ("drill" in fn_l and fn_l.endswith(".txt")):
            role = "npth" if "npth" in fn_l else "pth"
            drills[role] = {"file": fn, "plated": (role == "pth")}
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

        if path.startswith("/bucket/job/"):
            rest = urllib.parse.unquote(path[12:])
            parts = rest.split("/", 2)
            if len(parts) == 3 and parts[1] in ("guides", "svg", "gcode"):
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
            self._send_json(200, {
                "orders_count": orders_col.count_documents(),
                "jobs_count": len(jobs),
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
            if col_name not in ("orders", "jobs", "quotation_config", "themes", "account"):
                self._send_json(404, {"error": "Unknown collection"})
                return
            col = doc_db.get_collection(col_name)
            docs = col.find()
            payload = json.dumps(docs, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{col_name}_export.json"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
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

            job_doc, updated_orders = JobPanelizerService.create_job_and_generate(
                job_id, selected_orders, bucket_fs,
                currency_code=curr_code,
                machine_hourly_rate=machine_rate,
                raw_a4_material_cost=float(qcfg.get("raw_a4_material_cost", 1500.0)),
                tool_change_fee=float(qcfg.get("tool_change_fee", 150.0)),
                hole_wear_fee=float(qcfg.get("hole_wear_fee", 2.0)),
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

        self._send_json(404, {"error": "Not Found"})

    # ── CNC & Peripheral Bridge Handlers ────────────────────────────────────

    def _handle_cnc_get(self, path: str, query: Dict[str, List[str]]) -> bool:
        try:
            if path == "/api/fluidnc_status":
                mod = cnc_bridge.get_pipeline_module()
                ip = (query.get("ip", ["192.168.8.109"])[0]).strip() or "192.168.8.109"
                self._send_json(200, mod.CNC_BRIDGE.get_status_snapshot(probe_if_idle=True, ip=ip))
                return True

            if path == "/api/fluidnc_stream_status":
                mod = cnc_bridge.get_pipeline_module()
                self._send_json(200, mod.CNC_BRIDGE.get_stream_snapshot())
                return True

            if path == "/api/cnc_ports":
                mod = cnc_bridge.get_pipeline_module()
                self._send_json(200, {
                    "ports": mod.list_cnc_usb_ports(),
                    "bridge": mod.CNC_BRIDGE.get_status_snapshot(probe_if_idle=False),
                })
                return True

            if path == "/api/fluidnc_events":
                mod = cnc_bridge.get_pipeline_module()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = mod.CNC_BRIDGE.subscribe_sse()
                try:
                    init_status = mod.CNC_BRIDGE.get_status_snapshot(probe_if_idle=False)
                    init_stream = mod.CNC_BRIDGE.get_stream_snapshot()
                    self.wfile.write(f"event: status\ndata: {json.dumps(init_status)}\n\n".encode("utf-8"))
                    self.wfile.write(f"event: stream\ndata: {json.dumps(init_stream)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        try:
                            ev_name, ev_json = q.get(timeout=12.0)
                            pkt = f"event: {ev_name}\ndata: {ev_json}\n\n".encode("utf-8")
                        except queue.Empty:
                            pkt = b": keepalive\n\n"
                        self.wfile.write(pkt)
                        self.wfile.flush()
                except Exception:
                    pass
                finally:
                    mod.CNC_BRIDGE.unsubscribe_sse(q)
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
                cat = mod.load_macros_catalog(os.path.join(BASE_DIR, "macros"))
                self._send_json(200, {"heightmap": mod.load_saved_heightmap(), "defaults": cat.get("heightmap_defaults", {})})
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
            self._send_json(500, {"error": str(exc)})
            return True
        return False

    def _handle_cnc_post(self, path: str) -> bool:
        cnc_paths = {
            "/api/macros_save", "/api/macros_run", "/api/heightmap_scan", "/api/fluidnc_cmd",
            "/api/ui_config", "/api/board_alignment_save", "/api/board_alignment_probe",
            "/api/cnc_connect", "/api/fluidnc_stream_start", "/api/fluidnc_stream_action",
            "/api/fluidnc_stream", "/api/printer_config", "/api/printer_test",
            "/api/printer_print", "/api/send_existing_gcode",
        }
        if path not in cnc_paths:
            return False

        req_data = self._read_json_body()
        job_id = req_data.get("job_id") or cnc_bridge.extract_job_id_from_headers(self.headers)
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
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                fname = os.path.basename(req_data.get("file", ""))
                fpath = os.path.join(BASE_DIR, "macros", fname)
                if not os.path.isfile(fpath):
                    self._send_json(404, {"success": False, "error": f"Macro {fname} not found"})
                    return True
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    ok, msg = mod.stream_gcode_to_fluidnc(ip, f.read(), timeout=45.0)
                self._send_json(200, {"success": ok, "message": msg})
                return True

            if path == "/api/heightmap_scan":
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                ok, data = mod.scan_bed_heightmap(
                    ip=ip,
                    x_min=float(req_data.get("x_min", 25.0)),
                    x_max=float(req_data.get("x_max", 185.0)),
                    y_min=float(req_data.get("y_min", 25.0)),
                    y_max=float(req_data.get("y_max", 130.0)),
                    nx=int(req_data.get("nx", 5)),
                    ny=int(req_data.get("ny", 4)),
                    safe_z=float(req_data.get("safe_z", 5.0)),
                    probe_min_z=float(req_data.get("probe_min_z", -3.0)),
                    feed=float(req_data.get("feed", 60.0)),
                    half=str(req_data.get("half", "front")),
                )
                self._send_json(200, {"success": ok, **data})
                return True

            if path == "/api/fluidnc_cmd":
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                ok, msg = mod.send_fluidnc_plain_cmd(ip, req_data.get("cmd", "?").strip())
                self._send_json(200, {"success": ok, "message": msg})
                return True

            if path == "/api/ui_config":
                self._send_json(200, {"success": True, **mod.save_ui_config(req_data)})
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
                self._send_json(200, {"success": True, **res_obj})
                return True

            if path == "/api/board_alignment_probe":
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                ok, data = mod.probe_4pt_edge_alignment(ip=ip)
                self._send_json(200, {"success": ok, **data})
                return True

            if path == "/api/cnc_connect":
                transport = req_data.get("transport")
                ip = req_data.get("ip")
                serial_port = req_data.get("port") or req_data.get("serial_port")
                baudrate = req_data.get("baudrate")
                action = req_data.get("action", "connect")
                cfg_patch = {}
                if transport is not None:
                    cfg_patch["cnc_transport"] = transport
                if serial_port is not None:
                    cfg_patch["cnc_serial_port"] = serial_port
                if baudrate is not None:
                    cfg_patch["cnc_baudrate"] = int(baudrate)
                if cfg_patch:
                    mod.save_ui_config(cfg_patch)
                ok, msg, snap = mod.CNC_BRIDGE.connect(
                    transport=transport, ip=ip, serial_port=serial_port,
                    baudrate=int(baudrate) if baudrate is not None else None, action=action,
                )
                self._send_json(200, {"success": ok, "message": msg, "bridge": snap})
                return True

            if path == "/api/fluidnc_stream_start":
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                fname = os.path.basename(req_data.get("filename", ""))
                gcode_text = req_data.get("gcode", "")
                is_macro = False
                if not gcode_text and fname:
                    gpath, is_macro = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id)
                    if gpath and os.path.isfile(gpath):
                        with open(gpath, "r", encoding="utf-8", errors="replace") as gf:
                            gcode_text = gf.read()
                skip_warp = is_macro or fname in (
                    "edge_4pt_align.gcode", "z_tool_zero.gcode", "bed_height_scan.gcode",
                    "pcb_z_zero_thickness.gcode", "pcb_z_zero_switch.gcode"
                ) or "_Step0P_" in fname or "_Step0V_" in fname
                if gcode_text and not skip_warp:
                    al = mod.load_board_alignment()
                    gcode_text = mod.apply_alignment_to_gcode(gcode_text, al)
                    ucfg = mod.load_ui_config()
                    if ucfg.get("enable_heightmap_leveling", True):
                        hm = mod.load_saved_heightmap()
                        gcode_text = mod.apply_heightmap_to_gcode(gcode_text, hm, enabled=True)
                res_obj = mod.start_fluidnc_stream_session(ip, gcode_text, filename=fname, is_macro=is_macro)
                self._send_json(200, res_obj)
                return True

            if path == "/api/fluidnc_stream_action":
                res_obj = mod.fluidnc_stream_action(req_data.get("action", "continue"), ip=req_data.get("ip", "192.168.8.109"))
                self._send_json(200, res_obj)
                return True

            if path == "/api/fluidnc_stream":
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                gcode_text = req_data.get("gcode", "")
                if not gcode_text and req_data.get("filename"):
                    gpath, _ = cnc_bridge.resolve_gcode_path(req_data["filename"], bucket_fs, job_id=job_id)
                    if gpath:
                        with open(gpath, "r", encoding="utf-8", errors="replace") as gf:
                            gcode_text = gf.read()
                ok, msg = mod.stream_gcode_to_fluidnc(ip, gcode_text)
                self._send_json(200, {"success": ok, "message": msg})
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
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                fname = os.path.basename(req_data.get("filename", ""))
                target = req_data.get("target", "sd")
                fpath, _ = cnc_bridge.resolve_gcode_path(fname, bucket_fs, job_id=job_id)
                if not fpath:
                    self._send_json(404, {"success": False, "error": f"File {fname} not found"})
                    return True
                online, st = mod.check_fluidnc_online(ip)
                if not online:
                    self._send_json(200, {"success": False, "error": f"Controller offline: {st}"})
                    return True
                with open(fpath, "rb") as gf:
                    ok, msg = mod.upload_gcode_to_fluidnc(ip, fname, gf.read(), target=target)
                self._send_json(200, {"success": ok, "message": msg})
                return True

        except Exception as exc:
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
                return f"drill_{dk}", "NPTH Drill" if dk == "npth" else "PTH Drill", "drill"

        fn_l = os.path.basename(rel_path).lower()
        if "paste" in fn_l or fn_l.endswith((".gtp", ".gbp")):
            return "paste", "Solder Paste", "gerber"
        if fn_l.endswith(".gbrjob"):
            return "gbrjob", "Gerber Job Metadata", "meta"
        if fn_l.endswith(".json"):
            return "metadata_json", "Project Metadata JSON", "meta"
        if fn_l.endswith((".gbr", ".ger", ".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gbo", ".gko", ".gm1", ".g1", ".g2")):
            return "extra_gerber", "Gerber File", "gerber"
        if fn_l.endswith((".drl", ".xln")):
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

    def _send_json(self, status: int, data: Any):
        payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(payload)

    def _serve_file(self, file_path: str, content_type: str):
        try:
            with open(file_path, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            if any(ct in content_type for ct in ("javascript", "text/css", "text/html")):
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(content)
        except Exception:
            self._send_json(404, {"error": "File not found"})

    def _serve_download(self, file_path: str, filename: str):
        try:
            with open(file_path, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except Exception:
            self._send_json(404, {"error": "File not found"})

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


class ThreadedWebAppServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_server(host=HOST, port=PORT):
    _sync_all_jobs_to_orders()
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
