"""
Multi-Machine CNC Configuration & Firmware Profile Service.
Stores multiple saved CNC controller configurations (FluidNC, GRBL/grblHAL, Marlin CNC, Klipper)
and synchronizes them with the live MachineBridgePool.
"""
import os
import json
import time
import urllib.request
from typing import Dict, Any, List, Optional, Tuple

from app.config import BASE_DIR
from app.services.machine_kinematics import DEFAULT_KINEMATICS, normalize_kinematics
from app.services.tooling_service import (
    AUTO_TOOL_ASSIGNMENTS,
    DEFAULT_STARTER_TOOL_IDS,
    DEFAULT_TOOL_ASSIGNMENTS,
    TOOL_SLOT_ROLES,
)


FIRMWARE_CATALOG: Dict[str, Dict[str, Any]] = {
    "fluidnc": {
        "id": "fluidnc",
        "label": "FluidNC",
        "transports": ["auto", "ws", "usb", "tcp", "telnet"],
        "default_transport": "auto",
        "default_port": 80,
        "default_baudrate": 115200,
        "supports_sd_upload": True,
        "home_cmd": "$H",
        "unlock_cmd": "$X",
        "stop_cmd": "\x18",
        "description": "ESP32 FluidNC via Wi-Fi WebSocket / HTTP / Telnet / USB Serial",
    },
    "grbl": {
        "id": "grbl",
        "label": "GRBL 1.1 / grblHAL",
        "transports": ["usb", "tcp", "auto"],
        "default_transport": "usb",
        "default_port": 23,
        "default_baudrate": 115200,
        "supports_sd_upload": False,
        "home_cmd": "$H",
        "unlock_cmd": "$X",
        "stop_cmd": "\x18",
        "description": "Standard GRBL / grblHAL controller over USB Serial or raw TCP socket",
    },
    "marlin": {
        "id": "marlin",
        "label": "Marlin CNC",
        "transports": ["usb", "tcp", "auto"],
        "default_transport": "usb",
        "default_port": 23,
        "default_baudrate": 250000,
        "supports_sd_upload": False,
        "home_cmd": "G28",
        "unlock_cmd": "M999",
        "stop_cmd": "M112",
        "description": "Marlin CNC / RAMPS / SKR router over USB Serial or TCP bridge (G28, M114, M410)",
    },
    "klipper": {
        "id": "klipper",
        "label": "Klipper (Moonraker)",
        "transports": ["http"],
        "default_transport": "http",
        "default_port": 7125,
        "default_baudrate": 115200,
        "supports_sd_upload": True,
        "home_cmd": "G28",
        "unlock_cmd": "FIRMWARE_RESTART",
        "stop_cmd": "EMERGENCY_STOP",
        "description": "Klipper motion host over Moonraker HTTP API (file upload & script dispatch)",
    },
}


class MachineService:
    """Normalizes, seeds, and annotates persisted multi-machine CNC profiles."""

    @staticmethod
    def _read_json(rel_path: str) -> Dict[str, Any]:
        fp = os.path.join(BASE_DIR, rel_path)
        if os.path.isfile(fp):
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except Exception:
                pass
        return {}

    @classmethod
    def default_machine_from_workspace(cls) -> Dict[str, Any]:
        mfg = cls._read_json("manufacture_config.json")
        uic = cls._read_json("ui_config.json")
        hold = cls._read_json("pcb_holders.json")
        cnc = mfg.get("cnc_limits", {})
        zsw = (mfg.get("guides_and_fixturing", {}).get("z_probe_limit_switch")
               or hold.get("z_probe_limit_switch") or {})
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        return {
            "_id": "MCH-0001",
            "machine_id": "MCH-0001",
            "name": "Primary A4 CNC (FluidNC)",
            "firmware": "fluidnc",
            "transport": str(uic.get("cnc_transport", "auto") or "auto").lower(),
            "host": "192.168.8.109",
            "net_port": 80,
            "serial_port": str(uic.get("cnc_serial_port", "auto") or "auto"),
            "baudrate": int(uic.get("cnc_baudrate", 115200) or 115200),
            "work_area": {
                "bed_travel_x_mm": float(cnc.get("bed_travel_x_mm", 275.0)),
                "bed_travel_y_mm": float(cnc.get("bed_travel_y_mm", 170.0)),
                "bed_milling_x_mm": float(cnc.get("bed_milling_x_mm", 260.0)),
                "bed_milling_y_mm": float(cnc.get("bed_milling_y_mm", 165.0)),
                "y_split_threshold_mm": float(cnc.get("y_split_threshold_mm", 165.0)),
                "safe_z_mm": 5.0,
                "spindle_max_rpm": 10000,
                "max_drill_depth_mm": float(cnc.get("max_drill_depth_mm", -5.0)),
                "drill_overcut_mm": max(0.0, float(cnc.get("drill_overcut_mm", 0.0))),
            },
            "z_probe": {
                "enabled": bool(zsw.get("enabled", True)),
                "x_mm": float(zsw.get("x_mm", 272.001)),
                "y_mm": float(zsw.get("y_mm", 135.002)),
                "switch_height_mm": float(uic.get("z_switch_above_bed_mm", 7.2)),
            },
            "kinematics": dict(DEFAULT_KINEMATICS),
            "config_import_meta": {
                "format": "",
                "filename": "",
                "board": "",
                "last_imported_at": "",
                "latest_backup_id": "",
                "latest_stored_name": "",
                "latest_bucket_url": "",
                "backup_count": 0,
            },
            "equipped_tool_ids": list(DEFAULT_STARTER_TOOL_IDS),
            "smart_tool_select": True,
            "assigned_tools": dict(AUTO_TOOL_ASSIGNMENTS),
            "process_plan_id": "PLAN-0001",
            "notes": "Default workshop FluidNC CNC router profile",
            "is_default": True,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

    @classmethod
    def normalize_profile(cls, raw: Dict[str, Any], machine_id: str, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = dict(existing) if existing else cls.default_machine_from_workspace()
        fw = str(raw.get("firmware") or base.get("firmware") or "fluidnc").lower().strip()
        if fw not in FIRMWARE_CATALOG:
            fw = "fluidnc"
        fw_meta = FIRMWARE_CATALOG[fw]

        allowed_tr = fw_meta["transports"]
        req_tr = str(raw.get("transport") or base.get("transport") or fw_meta["default_transport"]).lower().strip()
        if req_tr not in allowed_tr:
            req_tr = fw_meta["default_transport"]

        raw_port = raw.get("net_port", base.get("net_port", fw_meta["default_port"]))
        try:
            net_port = max(1, min(65535, int(raw_port)))
        except (TypeError, ValueError):
            net_port = int(fw_meta["default_port"])
        if existing and existing.get("firmware") != fw and "net_port" not in raw:
            net_port = int(fw_meta["default_port"])

        raw_baud = raw.get("baudrate", base.get("baudrate", fw_meta["default_baudrate"]))
        try:
            baudrate = max(9600, int(raw_baud))
        except (TypeError, ValueError):
            baudrate = int(fw_meta["default_baudrate"])

        wa_in = raw.get("work_area") if isinstance(raw.get("work_area"), dict) else {}
        wa_base = base.get("work_area") if isinstance(base.get("work_area"), dict) else {}

        def _f(src: Dict[str, Any], fallback_src: Dict[str, Any], k: str, default: float, min_v: float = 0.0) -> float:
            val = src.get(k, fallback_src.get(k, default))
            try:
                return round(max(min_v, float(val)), 3)
            except (TypeError, ValueError):
                return default

        def _neg_depth(src: Dict[str, Any], fallback_src: Dict[str, Any], k: str, default: float, min_lim: float = -10.0, max_lim: float = -0.5) -> float:
            val = src.get(k, fallback_src.get(k, default))
            try:
                f = float(val)
                if f > 0:
                    f = -abs(f)
                return round(max(min_lim, min(max_lim, f)), 3)
            except (TypeError, ValueError):
                return default

        bx = _f(wa_in, wa_base, "bed_travel_x_mm", 275.0, 20.0)
        by = _f(wa_in, wa_base, "bed_travel_y_mm", 170.0, 20.0)
        mx = min(bx, _f(wa_in, wa_base, "bed_milling_x_mm", bx - 15.0, 10.0))
        my = min(by, _f(wa_in, wa_base, "bed_milling_y_mm", by - 5.0, 10.0))
        ys = min(by, _f(wa_in, wa_base, "y_split_threshold_mm", my, 10.0))
        max_drill_z = _neg_depth(wa_in, wa_base, "max_drill_depth_mm", -5.0, -10.0, -0.5)
        drill_overcut = min(3.0, _f(wa_in, wa_base, "drill_overcut_mm", 0.0, 0.0))

        zp_in = raw.get("z_probe") if isinstance(raw.get("z_probe"), dict) else {}
        zp_base = base.get("z_probe") if isinstance(base.get("z_probe"), dict) else {}

        raw_has_equipped = isinstance(raw.get("equipped_tool_ids"), list)
        eq_source = raw.get("equipped_tool_ids") if raw_has_equipped else base.get("equipped_tool_ids")
        if not isinstance(eq_source, list):
            eq_source = list(DEFAULT_STARTER_TOOL_IDS)

        at_in = raw.get("assigned_tools") if isinstance(raw.get("assigned_tools"), dict) else {}
        at_base = base.get("assigned_tools") if isinstance(base.get("assigned_tools"), dict) else {}

        equipped_ids: List[str] = []
        seen_eq = set()
        for tid in eq_source:
            s = str(tid).strip()
            if s and s not in seen_eq:
                seen_eq.add(s)
                equipped_ids.append(s)

        if not raw_has_equipped:
            legacy_extra = at_in.get("extra_tool_ids") or at_base.get("extra_tool_ids") or []
            if isinstance(legacy_extra, list):
                for x in legacy_extra:
                    s = str(x).strip()
                    if s and s not in seen_eq:
                        seen_eq.add(s)
                        equipped_ids.append(s)

        valid_roles = {r["role"] for r in TOOL_SLOT_ROLES}
        norm_tools = dict(AUTO_TOOL_ASSIGNMENTS)
        for role in valid_roles:
            explicit_pin = role in at_in and str(at_in.get(role) or "").strip()
            val = at_in.get(role) if explicit_pin else at_base.get(role, "auto")
            val_s = str(val or "auto").strip() or "auto"
            if val_s != "auto" and val_s not in seen_eq:
                if raw_has_equipped and not explicit_pin:
                    # Stale pinned override for a bit that was intentionally unticked -> Smart Auto
                    val_s = "auto"
                else:
                    seen_eq.add(val_s)
                    equipped_ids.append(val_s)
            norm_tools[role] = val_s

        smart_select = bool(raw["smart_tool_select"]) if "smart_tool_select" in raw else bool(base.get("smart_tool_select", True))
        norm_tools["extra_tool_ids"] = list(equipped_ids)

        plan_id = str(raw.get("process_plan_id") if raw.get("process_plan_id") is not None else base.get("process_plan_id", "PLAN-0001")).strip() or "PLAN-0001"
        kin_in = raw.get("kinematics") if isinstance(raw.get("kinematics"), dict) else {}
        kin_base = base.get("kinematics") if isinstance(base.get("kinematics"), dict) else {}
        norm_kin = normalize_kinematics(kin_in, fallback=kin_base)

        meta_in = raw.get("config_import_meta") if isinstance(raw.get("config_import_meta"), dict) else {}
        meta_base = base.get("config_import_meta") if isinstance(base.get("config_import_meta"), dict) else {}
        merged_meta = {
            "format": str(meta_in.get("format", meta_base.get("format", "")) or ""),
            "filename": str(meta_in.get("filename", meta_base.get("filename", "")) or ""),
            "board": str(meta_in.get("board", meta_base.get("board", "")) or ""),
            "last_imported_at": str(meta_in.get("last_imported_at", meta_base.get("last_imported_at", "")) or ""),
            "latest_backup_id": str(meta_in.get("latest_backup_id", meta_base.get("latest_backup_id", "")) or ""),
            "latest_stored_name": str(meta_in.get("latest_stored_name", meta_base.get("latest_stored_name", "")) or ""),
            "latest_bucket_url": str(meta_in.get("latest_bucket_url", meta_base.get("latest_bucket_url", "")) or ""),
            "backup_count": int(meta_in.get("backup_count", meta_base.get("backup_count", 0)) or 0),
        }

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        return {
            "_id": machine_id,
            "machine_id": machine_id,
            "name": str(raw.get("name") or base.get("name") or f"{fw_meta['label']} ({machine_id})").strip()[:80],
            "firmware": fw,
            "transport": req_tr,
            "host": str(raw.get("host") if raw.get("host") is not None else base.get("host", "192.168.8.109")).strip() or "192.168.8.109",
            "net_port": net_port,
            "serial_port": str(raw.get("serial_port") if raw.get("serial_port") is not None else base.get("serial_port", "auto")).strip() or "auto",
            "baudrate": baudrate,
            "work_area": {
                "bed_travel_x_mm": bx,
                "bed_travel_y_mm": by,
                "bed_milling_x_mm": mx,
                "bed_milling_y_mm": my,
                "y_split_threshold_mm": ys,
                "safe_z_mm": _f(wa_in, wa_base, "safe_z_mm", 5.0, 1.0),
                "spindle_max_rpm": int(wa_in.get("spindle_max_rpm", wa_base.get("spindle_max_rpm", 10000)) or 10000),
                "max_drill_depth_mm": max_drill_z,
                "drill_overcut_mm": drill_overcut,
            },
            "z_probe": {
                "enabled": bool(zp_in.get("enabled", zp_base.get("enabled", True))),
                "x_mm": _f(zp_in, zp_base, "x_mm", 272.001, 0.0),
                "y_mm": _f(zp_in, zp_base, "y_mm", 135.002, 0.0),
                "switch_height_mm": _f(zp_in, zp_base, "switch_height_mm", 7.2, 0.0),
            },
            "kinematics": norm_kin,
            "config_import_meta": merged_meta,
            "equipped_tool_ids": equipped_ids,
            "smart_tool_select": smart_select,
            "assigned_tools": norm_tools,
            "process_plan_id": plan_id,
            "notes": str(raw.get("notes") if raw.get("notes") is not None else base.get("notes", "")).strip()[:400],
            "is_default": bool(raw.get("is_default", base.get("is_default", False))),
            "created_at": str(base.get("created_at") or now_iso),
            "updated_at": now_iso,
        }

    @classmethod
    def ensure_seeded(cls, machines_col) -> List[Dict[str, Any]]:
        docs = machines_col.find(sort=[("created_at", 1)])
        if not docs:
            seed = cls.default_machine_from_workspace()
            machines_col.insert_one(seed)
            return [seed]
        for idx, d in enumerate(docs):
            needs_patch = {}
            at_cur = d.get("assigned_tools") if isinstance(d.get("assigned_tools"), dict) else {}
            if not isinstance(d.get("equipped_tool_ids"), list):
                seeded_eq = list(DEFAULT_STARTER_TOOL_IDS)
                for k, v in at_cur.items():
                    if k != "extra_tool_ids" and isinstance(v, str) and v.strip() and v.strip() != "auto" and v.strip() not in seeded_eq:
                        seeded_eq.append(v.strip())
                needs_patch["equipped_tool_ids"] = seeded_eq
                d["equipped_tool_ids"] = seeded_eq
                # Upgrade untouched legacy 6-tool default profiles to Smart Auto mode
                at_clean = {r["role"]: at_cur.get(r["role"]) for r in TOOL_SLOT_ROLES}
                if not at_cur or at_clean == DEFAULT_TOOL_ASSIGNMENTS:
                    needs_patch["assigned_tools"] = dict(AUTO_TOOL_ASSIGNMENTS)
                    d["assigned_tools"] = dict(AUTO_TOOL_ASSIGNMENTS)
            elif not at_cur:
                needs_patch["assigned_tools"] = dict(AUTO_TOOL_ASSIGNMENTS)
                d["assigned_tools"] = dict(AUTO_TOOL_ASSIGNMENTS)
            if "smart_tool_select" not in d:
                needs_patch["smart_tool_select"] = True
                d["smart_tool_select"] = True
            if not d.get("process_plan_id"):
                needs_patch["process_plan_id"] = "PLAN-0001"
                d["process_plan_id"] = "PLAN-0001"
            wa_cur = dict(d.get("work_area") or {})
            wa_upd = {}
            if "max_drill_depth_mm" not in wa_cur:
                wa_upd["max_drill_depth_mm"] = -5.0
            if "drill_overcut_mm" not in wa_cur:
                wa_upd["drill_overcut_mm"] = 0.0
            if wa_upd:
                wa_cur.update(wa_upd)
                needs_patch["work_area"] = wa_cur
                d["work_area"] = wa_cur
            if not isinstance(d.get("kinematics"), dict):
                k_def = dict(DEFAULT_KINEMATICS)
                needs_patch["kinematics"] = k_def
                d["kinematics"] = k_def
            else:
                k_norm = normalize_kinematics(d.get("kinematics"))
                if k_norm != d.get("kinematics"):
                    needs_patch["kinematics"] = k_norm
                    d["kinematics"] = k_norm
            if not isinstance(d.get("config_import_meta"), dict):
                m_def = {
                    "format": "", "filename": "", "board": "", "last_imported_at": "",
                    "latest_backup_id": "", "latest_stored_name": "", "latest_bucket_url": "", "backup_count": 0,
                }
                needs_patch["config_import_meta"] = m_def
                d["config_import_meta"] = m_def
            if needs_patch:
                machines_col.update_one({"_id": d["_id"]}, {"$set": needs_patch})
        if not any(d.get("is_default") for d in docs):
            docs[0]["is_default"] = True
            machines_col.update_one({"_id": docs[0]["_id"]}, {"$set": {"is_default": True}})
        return docs

    @staticmethod
    def sync_pool(machines: List[Dict[str, Any]], cnc_pool) -> Optional[Dict[str, Any]]:
        default_doc = None
        for m in machines:
            mid = m.get("machine_id") or m.get("_id")
            if mid:
                cnc_pool.get_bridge(mid, profile=m)
                if m.get("is_default") or default_doc is None:
                    default_doc = m
        if default_doc:
            cnc_pool.default_machine_id = default_doc.get("machine_id") or default_doc.get("_id") or "MCH-0001"
        return default_doc

    @classmethod
    def enrich_with_live(cls, machines: List[Dict[str, Any]], cnc_pool, probe: bool = False) -> List[Dict[str, Any]]:
        cls.sync_pool(machines, cnc_pool)
        out: List[Dict[str, Any]] = []
        for m in machines:
            mid = m.get("machine_id") or m.get("_id")
            br = cnc_pool.get_bridge(mid, profile=m)
            snap = br.get_status_snapshot(probe_if_idle=probe)
            fw_meta = FIRMWARE_CATALOG.get(m.get("firmware", "fluidnc"), FIRMWARE_CATALOG["fluidnc"])
            item = dict(m)
            item["firmware_info"] = fw_meta
            item["live"] = snap
            out.append(item)
        return out

    @classmethod
    def pull_live_controller_config(cls, profile: Dict[str, Any], mod) -> Tuple[bool, str, str, str]:
        """
        Fetch raw configuration text directly from a live CNC controller.
        Returns (success, filename, raw_text, message_or_error).
        """
        mid = str(profile.get("machine_id") or profile.get("_id") or "")
        fw = str(profile.get("firmware") or "fluidnc").lower().strip()
        host = str(profile.get("host") or "").strip()
        port = int(profile.get("net_port") or (7125 if fw == "klipper" else 80))

        # 1. HTTP direct pulls for FluidNC (config.yaml) and Klipper (printer.cfg)
        if host and fw == "fluidnc":
            base = f"http://{host}" + (f":{port}" if port not in (80, 0) else "")
            for url, fname in (
                (f"{base}/config.yaml", "config.yaml"),
                (f"{base}/config.yml", "config.yml"),
                (f"{base}/command?plain=%24CD", "fluidnc_cd.yaml"),
            ):
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "KiBlocksPCBFab/3.0"})
                    with urllib.request.urlopen(req, timeout=3.5) as resp:
                        txt = resp.read().decode("utf-8", errors="replace").strip()
                    if txt and ("axes:" in txt or "board:" in txt or "steps_per_mm" in txt):
                        return True, fname, txt, f"Pulled {fname} from {host}"
                except Exception:
                    continue

        if host and fw == "klipper":
            base = f"http://{host}:{port or 7125}"
            try:
                req = urllib.request.Request(f"{base}/server/files/config/printer.cfg", headers={"User-Agent": "KiBlocksPCBFab/3.0"})
                with urllib.request.urlopen(req, timeout=3.5) as resp:
                    txt = resp.read().decode("utf-8", errors="replace").strip()
                if txt and ("[" in txt):
                    return True, "printer.cfg", txt, f"Pulled printer.cfg from Klipper ({host})"
            except Exception:
                pass

        # 2. Fallback via active CNC bridge command ($CD on FluidNC, $$ on GRBL/FluidNC, M503 on Marlin)
        br = mod.CNC_POOL.get_bridge(mid, profile=profile) if mid else None
        if br is not None:
            cmds = ["$CD", "$$"] if fw == "fluidnc" else (["M503"] if fw == "marlin" else ["$$"])
            for cmd in cmds:
                try:
                    ok, reply = br.send_command(host, cmd, timeout=4.0)
                    txt = (reply or "").strip()
                    if ok and txt and (
                        "axes:" in txt or "$110=" in txt or "$100=" in txt or "M203 " in txt or "max_rate" in txt
                    ):
                        fname = "fluidnc_cd.yaml" if cmd == "$CD" else ("marlin_m503.txt" if cmd == "M503" else "grbl_settings.txt")
                        return True, fname, txt, f"Pulled live {cmd} settings via bridge"
                except Exception:
                    continue

        return False, "", "", f"Could not reach {profile.get('name') or mid} to download config. Upload or paste your config file instead."
