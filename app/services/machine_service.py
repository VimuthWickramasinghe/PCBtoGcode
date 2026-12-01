"""
Multi-Machine CNC Configuration & Firmware Profile Service.
Stores multiple saved CNC controller configurations (FluidNC, GRBL/grblHAL, Marlin CNC, Klipper)
and synchronizes them with the live MachineBridgePool.
"""
import os
import json
import time
from typing import Dict, Any, List, Optional

from app.config import BASE_DIR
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
            },
            "z_probe": {
                "enabled": bool(zsw.get("enabled", True)),
                "x_mm": float(zsw.get("x_mm", 272.001)),
                "y_mm": float(zsw.get("y_mm", 135.002)),
                "switch_height_mm": float(uic.get("z_switch_above_bed_mm", 7.2)),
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

        bx = _f(wa_in, wa_base, "bed_travel_x_mm", 275.0, 20.0)
        by = _f(wa_in, wa_base, "bed_travel_y_mm", 170.0, 20.0)
        mx = min(bx, _f(wa_in, wa_base, "bed_milling_x_mm", bx - 15.0, 10.0))
        my = min(by, _f(wa_in, wa_base, "bed_milling_y_mm", by - 5.0, 10.0))
        ys = min(by, _f(wa_in, wa_base, "y_split_threshold_mm", my, 10.0))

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
            },
            "z_probe": {
                "enabled": bool(zp_in.get("enabled", zp_base.get("enabled", True))),
                "x_mm": _f(zp_in, zp_base, "x_mm", 272.001, 0.0),
                "y_mm": _f(zp_in, zp_base, "y_mm", 135.002, 0.0),
                "switch_height_mm": _f(zp_in, zp_base, "switch_height_mm", 7.2, 0.0),
            },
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
