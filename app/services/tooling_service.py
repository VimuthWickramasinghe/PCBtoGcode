"""
Tooling Library, Machine Tool Assignments, Plan Processors (Milling Sequence Order),
and Custom Dispatch Routines Service.
"""
import copy
import math
import time
from typing import Any, Dict, List, Optional


TOOL_CATEGORIES: Dict[str, Dict[str, str]] = {
    "isolation": {"id": "isolation", "label": "V-Bit / Isolation", "default_role": "isolation"},
    "clearing": {"id": "clearing", "label": "Flat Endmill (Copper Clear)", "default_role": "clearing"},
    "drilling": {"id": "drilling", "label": "Carbide Drill Bit", "default_role": "drilling"},
    "mask_clear": {"id": "mask_clear", "label": "Solder Mask Clear Bit", "default_role": "mask_clear"},
    "slot_milling": {"id": "slot_milling", "label": "Slot Endmill", "default_role": "slot_milling"},
    "cutout": {"id": "cutout", "label": "Contour / Cutout Endmill", "default_role": "cutout"},
    "engraving": {"id": "engraving", "label": "Chamfer / Guide Engraver", "default_role": "isolation"},
}

TOOL_SLOT_ROLES: List[Dict[str, str]] = [
    {"role": "isolation", "label": "Isolation & Trace Engraving", "fallback_tool_id": "TOOL-0001"},
    {"role": "clearing", "label": "Open-Area Copper Bulk Clear", "fallback_tool_id": "TOOL-0002"},
    {"role": "drilling", "label": "Hole & Via Drilling", "fallback_tool_id": "TOOL-0003"},
    {"role": "mask_clear", "label": "Solder Mask Pad Clearing", "fallback_tool_id": "TOOL-0004"},
    {"role": "slot_milling", "label": "Slot & Relief Milling", "fallback_tool_id": "TOOL-0019"},
    {"role": "cutout", "label": "Perimeter & Breakaway Cutout", "fallback_tool_id": "TOOL-0005"},
]

DEFAULT_TOOL_ASSIGNMENTS: Dict[str, str] = {
    item["role"]: item["fallback_tool_id"] for item in TOOL_SLOT_ROLES
}

DEFAULT_STARTER_TOOL_IDS: List[str] = [f"TOOL-{i:04d}" for i in range(1, 33)]

AUTO_TOOL_ASSIGNMENTS: Dict[str, str] = {
    item["role"]: "auto" for item in TOOL_SLOT_ROLES
}

DEFAULT_PROCESS_STAGES: List[Dict[str, Any]] = [
    {"id": "step0", "label": "Alignment & 4-Pt Clamp Pin Holes", "role": "drilling", "enabled": True, "pause_before": False, "description": "Reference datum marks, left alignment guides, and optional 4-pt dowel pins"},
    {"id": "step1", "label": "PTH / NPTH & Edge Drilling", "role": "drilling", "enabled": True, "pause_before": True, "description": "Multi-diameter peck drilling and perimeter relief holes"},
    {"id": "step2", "label": "Via Plating / Rivet Guide", "role": "drilling", "enabled": True, "pause_before": False, "description": "Operator pause/guide G-code before copper isolation"},
    {"id": "step3", "label": "Top Copper Isolation & Bulk Clear", "role": "isolation", "enabled": True, "pause_before": True, "description": "Trace isolation V-bit pass plus flat endmill copper rubout"},
    {"id": "step4", "label": "Bottom Copper Isolation & Bulk Clear", "role": "isolation", "enabled": True, "pause_before": True, "description": "Flipped mirrored-X bottom copper isolation and rubout"},
    {"id": "step5", "label": "Solder Mask Pad Clearing", "role": "mask_clear", "enabled": True, "pause_before": True, "description": "Inside-pad solder mask opening pockets (top & bottom)"},
    {"id": "step6", "label": "Silkscreen Legend (UV Inkjet / Guide)", "role": "isolation", "enabled": True, "pause_before": False, "description": "Exports STM32 UV inkjet polylines and operator reminder"},
    {"id": "step7", "label": "Board Perimeter & Breakaway Cutout", "role": "cutout", "enabled": True, "pause_before": True, "description": "Dual-sided outline cutout, milled slots, and breakaway score"},
]

ROUTINE_STEP_TYPES: List[Dict[str, Any]] = [
    {"type": "retract_safe_z", "label": "Retract to Safe Z (G53)", "params": {"z": 10.0}},
    {"type": "spindle_on", "label": "Start Spindle (M3)", "params": {"rpm": 10000, "dwell_s": 1.5}},
    {"type": "spindle_off", "label": "Stop Spindle (M5)", "params": {}},
    {"type": "move_xy", "label": "Rapid Move XY (G0)", "params": {"x": 20.0, "y": 20.0, "machine_coords": False}},
    {"type": "move_z", "label": "Move Z Height (G1/G0)", "params": {"z": 5.0, "feed": 200.0}},
    {"type": "probe_z", "label": "Probe Z Surface (G38.2)", "params": {"target_z": -5.0, "feed": 60.0}},
    {"type": "zero_work", "label": "Set Work Zero Here", "params": {"axes": "Z", "offset_z": 0.0}},
    {"type": "dwell", "label": "Dwell / Wait (G4)", "params": {"seconds": 1.0}},
    {"type": "pause_m0", "label": "Operator Pause Prompt (M0)", "params": {"message": "Verify clamps and bit clearance, then Resume"}},
    {"type": "park", "label": "Park Tool-Change Position", "params": {"x": 270.0, "y": 0.0}},
    {"type": "raw_gcode", "label": "Custom G-Code Line(s)", "params": {"code": "; Custom command"}},
]


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        return round(max(lo, min(hi, float(val))), 4)
    except (TypeError, ValueError):
        return default


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(float(val))))
    except (TypeError, ValueError):
        return default


class ToolingService:
    """Manages Tool Library, Machine Tool Assignments, Plan Processors, and Dispatch Routines."""

    @staticmethod
    def starter_tools(base_tool_cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        cfg = base_tool_cfg or {}
        iso = cfg.get("isolation", {})
        drl = cfg.get("drilling", {})
        sm = cfg.get("slot_milling", {})
        cut = cfg.get("cutout", {})
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")

        def _t(
            tid: str, name: str, cat: str, dia: float, v_ang: float, depth: float,
            feed: float, plunge: float, rpm: int, passes: int, stepover: float,
            safe_z: float, clear_cu: bool, edge_engrave: bool, peck: float, notes: str,
        ) -> Dict[str, Any]:
            return {
                "_id": tid,
                "tool_id": tid,
                "name": name,
                "category": cat,
                "tool_dia_mm": round(float(dia), 4),
                "v_angle_deg": round(float(v_ang), 2),
                "cut_depth_mm": round(float(depth), 4),
                "feed_rate_mm_min": round(float(feed), 2),
                "plunge_rate_mm_min": round(float(plunge), 2),
                "spindle_rpm": int(rpm),
                "passes": int(passes),
                "stepover": round(float(stepover), 4),
                "safe_z_mm": round(float(safe_z), 3),
                "clear_copper": bool(clear_cu),
                "engrave_edge": bool(edge_engrave),
                "peck_step_mm": round(float(peck), 4),
                "notes": notes,
                "is_default": True,
                "created_at": now_iso,
                "updated_at": now_iso,
            }

        specs = [
            # ── Core Workshop Defaults (derived from workspace tool_config.json) ──
            ("TOOL-0001", "30deg 0.2mm V-Bit (Default Isolation)", "isolation",
             float(iso.get("tool_dia", 0.2)), 30.0, float(iso.get("cut_depth", -0.04)),
             float(iso.get("feed_rate", 300.0)), float(iso.get("plunge_rate", 80.0)),
             int(iso.get("spindle_speed", 10000)), int(iso.get("passes", 1)),
             float(iso.get("stepover", 0.55)), float(iso.get("safe_z", 5.0)),
             bool(iso.get("clear_copper", True)), bool(iso.get("engrave_edge", True)),
             0.4, "Default fine copper trace isolation V-bit"),
            ("TOOL-0002", "1.0mm Flat Endmill (Default Bulk Clear)", "clearing",
             float(iso.get("clear_tool_dia", 1.0)), 0.0, float(iso.get("cut_depth", -0.04)),
             float(iso.get("clear_feed_rate", 450.0)), float(iso.get("plunge_rate", 80.0)),
             int(iso.get("spindle_speed", 10000)), 1,
             float(iso.get("clear_stepover", 0.55)), float(iso.get("safe_z", 5.0)),
             True, True, 0.4, "Open-area copper rubout flat endmill"),
            ("TOOL-0003", "0.8mm Carbide PCB Drill Bit (Default)", "drilling",
             0.8, 0.0, float(drl.get("drill_depth", -1.8)),
             float(drl.get("drill_feed", 150.0)), 80.0,
             int(drl.get("spindle_speed", 10000)), 1, 0.5,
             float(drl.get("safe_z", 5.0)), False, False, 0.4,
             "Default through-hole drilling profile for headers and vias"),
            ("TOOL-0004", "0.4mm Endmill (Default Mask Clear)", "mask_clear",
             0.4, 0.0, -0.06, 300.0, 80.0, 10000, 1, 0.5, 5.0,
             True, False, 0.4, "Default inside-pad UV solder mask pocket clearing bit"),
            ("TOOL-0005", "1.0mm Corn Endmill (Default Cutout)", "cutout",
             float(cut.get("tool_dia", 1.0)), 0.0, float(cut.get("cutout_depth", -1.8)),
             float(cut.get("cutout_feed", 200.0)), float(cut.get("plunge_rate", 80.0)),
             int(cut.get("spindle_speed", 10000)), int(cut.get("cutout_passes", 3)),
             0.5, float(cut.get("safe_z", 5.0)), False, False, 0.4,
             "Default perimeter Edge_Cuts & breakaway cutout corn endmill"),

            # ── Additional V-Bits & Chamfer / Score Bits ──
            ("TOOL-0006", "20deg 0.1mm Ultra-Fine V-Bit", "isolation",
             0.1, 20.0, -0.035, 200.0, 60.0, 12000, 2, 0.50, 5.0, True, True, 0.4,
             "Ultra-fine carbide V-bit for 0.4mm/0.5mm pitch QFN & TSSOP traces"),
            ("TOOL-0007", "30deg 0.1mm Fine V-Bit", "isolation",
             0.1, 30.0, -0.04, 240.0, 70.0, 12000, 1, 0.55, 5.0, True, True, 0.4,
             "High-detail 0.1mm tip V-bit for tight signal traces & SMD pads"),
            ("TOOL-0008", "45deg 0.2mm Durable V-Bit", "isolation",
             0.2, 45.0, -0.05, 340.0, 90.0, 10000, 1, 0.55, 5.0, True, True, 0.4,
             "Rigid 45deg tip resists chipping on coarse copper pours"),
            ("TOOL-0009", "60deg 0.3mm Heavy V-Bit", "isolation",
             0.3, 60.0, -0.06, 380.0, 100.0, 10000, 1, 0.60, 5.0, True, True, 0.4,
             "Fast coarse isolation and deep V-score alignment marks"),
            ("TOOL-0010", "90deg 0.5mm V-Score & Chamfer Bit", "engraving",
             0.5, 90.0, -0.12, 320.0, 80.0, 10000, 1, 0.50, 5.0, False, True, 0.4,
             "Used for panel reference labels, V-scores, and hole chamfering"),

            # ── Flat / Spiral Endmills (Mask Clear & Copper Rubout Sizes) ──
            ("TOOL-0011", "0.3mm Micro Endmill (Fine Mask Clear)", "mask_clear",
             0.3, 0.0, -0.05, 240.0, 70.0, 12000, 1, 0.50, 5.0, True, False, 0.4,
             "Fine 0.3mm endmill for small 0402/QFN solder mask openings"),
            ("TOOL-0012", "0.5mm 2-Flute Flat Endmill", "clearing",
             0.5, 0.0, -0.04, 300.0, 80.0, 10000, 1, 0.55, 5.0, True, True, 0.4,
             "Medium pocket clearing between adjacent IC pin rows"),
            ("TOOL-0013", "0.6mm 2-Flute Flat Endmill", "clearing",
             0.6, 0.0, -0.04, 340.0, 85.0, 10000, 1, 0.55, 5.0, True, True, 0.4,
             "Balanced copper clearing endmill for compact boards"),
            ("TOOL-0014", "0.8mm 2-Flute Flat Endmill", "clearing",
             0.8, 0.0, -0.04, 400.0, 90.0, 10000, 1, 0.55, 5.0, True, True, 0.4,
             "Rigid copper clearing endmill for medium panels"),
            ("TOOL-0015", "1.5mm Flat Endmill (Wide Clear)", "clearing",
             1.5, 0.0, -0.05, 520.0, 100.0, 10000, 1, 0.60, 5.0, True, True, 0.4,
             "High-speed open-area copper rubout endmill"),
            ("TOOL-0016", "2.0mm 2-Flute Flat Endmill (Rapid Clear)", "clearing",
             2.0, 0.0, -0.05, 600.0, 110.0, 10000, 1, 0.60, 5.0, True, True, 0.4,
             "Fast wide-area copper removal on power boards & sheets"),
            ("TOOL-0017", "3.175mm (1/8\") Surfacing Endmill", "clearing",
             3.175, 0.0, -0.10, 800.0, 120.0, 10000, 1, 0.50, 6.0, True, False, 0.5,
             "Heavy 1/8\" spoilboard surfacing & coarse bulk clearing endmill"),

            # ── Slot Milling Endmills (Breakaway Tags & Internal Slots) ──
            ("TOOL-0018", "0.8mm Slot Milling Endmill", "slot_milling",
             0.8, 0.0, -1.8, 160.0, 70.0, 10000, 3, 0.5, 5.0, False, False, 0.4,
             "Narrow internal slot & relief kerf endmill"),
            ("TOOL-0019", "1.0mm 2-Flute Slot Endmill (Default Slot)", "slot_milling",
             float(sm.get("tool_dia", 1.0)), 0.0, float(sm.get("cut_depth", -1.8)),
             float(sm.get("feed_rate", 200.0)), float(sm.get("plunge_rate", 80.0)),
             int(sm.get("spindle_speed", 10000)), int(sm.get("passes", 2)),
             0.5, float(sm.get("safe_z", 5.0)), False, False, 0.4,
             "Default breakaway seam slot & internal cutout slot endmill"),
            ("TOOL-0020", "1.5mm Slot & Tab Endmill", "slot_milling",
             1.5, 0.0, -1.8, 240.0, 90.0, 10000, 2, 0.5, 5.0, False, False, 0.4,
             "Stiff 1.5mm slot endmill for thick FR-4 or fast slotting"),

            # ── Corn / Chipbreaker Endmills for Perimeter Cutout ──
            ("TOOL-0021", "0.8mm Corn Endmill (Fine Cutout)", "cutout",
             0.8, 0.0, -1.8, 160.0, 70.0, 10000, 4, 0.5, 5.0, False, False, 0.4,
             "Small-radius corn endmill for tight internal contours"),
            ("TOOL-0022", "1.2mm Corn Endmill (Cutout)", "cutout",
             1.2, 0.0, -1.8, 220.0, 85.0, 10000, 3, 0.5, 5.0, False, False, 0.4,
             "Rigid 1.2mm diamond-cut FR-4 perimeter cutter"),
            ("TOOL-0023", "1.6mm Corn Endmill (Cutout)", "cutout",
             1.6, 0.0, -1.8, 260.0, 90.0, 10000, 3, 0.5, 5.0, False, False, 0.4,
             "Heavy FR-4 contour cutout endmill"),
            ("TOOL-0024", "2.0mm Corn Endmill (Fast Cutout)", "cutout",
             2.0, 0.0, -1.8, 300.0, 100.0, 10000, 2, 0.5, 5.0, False, False, 0.4,
             "Fast panel perimeter separation on heavy sheets"),

            # ── Carbide PCB Drill Bits (Different Standard Sizes) ──
            ("TOOL-0025", "0.3mm Micro Via Carbide Drill Bit", "drilling",
             0.3, 0.0, -1.8, 100.0, 50.0, 12000, 1, 0.5, 5.0, False, False, 0.25,
             "Micro via carbide drill; slow plunge & short peck prevent snaps"),
            ("TOOL-0026", "0.4mm Via Carbide Drill Bit", "drilling",
             0.4, 0.0, -1.8, 110.0, 60.0, 12000, 1, 0.5, 5.0, False, False, 0.30,
             "Standard fine via drill profile"),
            ("TOOL-0027", "0.6mm Signal / Via Drill Bit", "drilling",
             0.6, 0.0, -1.8, 130.0, 70.0, 10000, 1, 0.5, 5.0, False, False, 0.35,
             "General small through-hole resistor & signal via bit"),
            ("TOOL-0028", "1.0mm Component Pin Drill Bit", "drilling",
             1.0, 0.0, -1.8, 160.0, 90.0, 10000, 1, 0.5, 5.0, False, False, 0.45,
             "Standard 2.54mm pin header & diode lead drill bit"),
            ("TOOL-0029", "1.2mm Header / Power Pin Drill Bit", "drilling",
             1.2, 0.0, -1.8, 170.0, 95.0, 10000, 1, 0.5, 5.0, False, False, 0.50,
             "Barrel jack, screw terminal & thick component lead bit"),
            ("TOOL-0030", "1.5mm Heavy Terminal Drill Bit", "drilling",
             1.5, 0.0, -1.8, 180.0, 100.0, 10000, 1, 0.5, 5.0, False, False, 0.50,
             "High-current connector lug drill bit"),
            ("TOOL-0031", "2.0mm Mounting Hole Drill Bit", "drilling",
             2.0, 0.0, -1.8, 180.0, 100.0, 9000, 1, 0.5, 5.0, False, False, 0.60,
             "M2 mounting hole & PCB fixture alignment drill bit"),
            ("TOOL-0032", "3.0mm M3 Mounting / Pin Drill Bit", "drilling",
             3.0, 0.0, -1.8, 160.0, 90.0, 8000, 1, 0.5, 5.0, False, False, 0.60,
             "M3 standoff & 3.0mm sheet alignment dowel pin bit"),
        ]
        return [_t(*s) for s in specs]

    @staticmethod
    def starter_plans() -> List[Dict[str, Any]]:
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        proto_stages = []
        for s in DEFAULT_PROCESS_STAGES:
            sc = copy.deepcopy(s)
            if sc["id"] in ("step2", "step5", "step6"):
                sc["enabled"] = False
            proto_stages.append(sc)
        # Reorder prototype flow to engrave Top/Bot copper BEFORE Drilling -> Cutout
        proto_map = {s["id"]: s for s in proto_stages}
        proto_order = ["step0", "step3", "step4", "step1", "step7", "step2", "step5", "step6"]
        return [
            {
                "_id": "PLAN-0001",
                "plan_id": "PLAN-0001",
                "name": "Standard Dual-Sided Fabrication Plan",
                "description": "Full production sequence: Alignment -> Drills -> Vias -> Top Cu -> Bot Cu -> Mask -> Silkscreen -> Cutout.",
                "stages": copy.deepcopy(DEFAULT_PROCESS_STAGES),
                "header_gcode": "",
                "footer_gcode": "",
                "insert_m0_between_stages": False,
                "is_default": True,
                "created_at": now_iso,
                "updated_at": now_iso,
            },
            {
                "_id": "PLAN-0002",
                "plan_id": "PLAN-0002",
                "name": "Fast Bare-Copper Prototype (Copper First)",
                "description": "Mills copper traces first while sheet is stiff, then drills holes and cuts perimeter. Skips mask & silkscreen.",
                "stages": [proto_map[k] for k in proto_order],
                "header_gcode": "",
                "footer_gcode": "",
                "insert_m0_between_stages": False,
                "is_default": False,
                "created_at": now_iso,
                "updated_at": now_iso,
            },
        ]

    @staticmethod
    def starter_routines() -> List[Dict[str, Any]]:
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        r1_steps = [
            {"type": "spindle_off", "params": {}},
            {"type": "retract_safe_z", "params": {"z": 10.0}},
            {"type": "move_xy", "params": {"x": 20.0, "y": 20.0, "machine_coords": False}},
            {"type": "move_z", "params": {"z": 2.0, "feed": 250.0}},
            {"type": "pause_m0", "params": {"message": "Verify tool tip sits at X20 Y20 Z2 datum check point"}},
            {"type": "retract_safe_z", "params": {"z": 10.0}},
        ]
        r2_steps = [
            {"type": "retract_safe_z", "params": {"z": 10.0}},
            {"type": "spindle_on", "params": {"rpm": 6000, "dwell_s": 5.0}},
            {"type": "spindle_on", "params": {"rpm": 10000, "dwell_s": 5.0}},
            {"type": "spindle_off", "params": {}},
        ]
        return [
            {
                "_id": "RTN-0001",
                "routine_id": "RTN-0001",
                "name": "Datum Point Check (X20 Y20)",
                "description": "Moves tool to X20 Y20 Z2mm above PCB corner with spindle off for quick datum alignment check.",
                "color": "blue",
                "machine_ids": [],
                "confirm_before_run": True,
                "show_in_dispatch": True,
                "steps": r1_steps,
                "gcode": ToolingService.compile_routine_gcode(r1_steps, "Datum Point Check (X20 Y20)"),
                "created_at": now_iso,
                "updated_at": now_iso,
            },
            {
                "_id": "RTN-0002",
                "routine_id": "RTN-0002",
                "name": "Spindle Warmup Cycle (10s)",
                "description": "Raises spindle to safe Z, ramps 6000 -> 10000 RPM for bearing warmup, then stops.",
                "color": "emerald",
                "machine_ids": [],
                "confirm_before_run": True,
                "show_in_dispatch": True,
                "steps": r2_steps,
                "gcode": ToolingService.compile_routine_gcode(r2_steps, "Spindle Warmup Cycle (10s)"),
                "created_at": now_iso,
                "updated_at": now_iso,
            },
        ]

    @classmethod
    def normalize_tool(cls, raw: Dict[str, Any], tool_id: str, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = dict(existing or {})
        cat = str(raw.get("category") or base.get("category") or "isolation").lower().strip()
        if cat not in TOOL_CATEGORIES:
            cat = "isolation"
        raw_depth = raw.get("cut_depth_mm", base.get("cut_depth_mm", -0.04))
        try:
            depth_f = float(raw_depth)
            if depth_f > 0:
                depth_f = -abs(depth_f)
        except (TypeError, ValueError):
            depth_f = -0.04
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        return {
            "_id": tool_id,
            "tool_id": tool_id,
            "name": str(raw.get("name") or base.get("name") or f"CNC Tool {tool_id}").strip()[:80],
            "category": cat,
            "tool_dia_mm": _clamp_float(raw.get("tool_dia_mm", base.get("tool_dia_mm", 0.2)), 0.2, 0.05, 20.0),
            "v_angle_deg": _clamp_float(raw.get("v_angle_deg", base.get("v_angle_deg", 0.0)), 0.0, 0.0, 120.0),
            "cut_depth_mm": _clamp_float(depth_f, -0.04, -10.0, 0.0),
            "feed_rate_mm_min": _clamp_float(raw.get("feed_rate_mm_min", base.get("feed_rate_mm_min", 300.0)), 300.0, 10.0, 10000.0),
            "plunge_rate_mm_min": _clamp_float(raw.get("plunge_rate_mm_min", base.get("plunge_rate_mm_min", 80.0)), 80.0, 5.0, 5000.0),
            "spindle_rpm": _clamp_int(raw.get("spindle_rpm", base.get("spindle_rpm", 10000)), 10000, 0, 60000),
            "passes": _clamp_int(raw.get("passes", base.get("passes", 1)), 1, 1, 20),
            "stepover": _clamp_float(raw.get("stepover", base.get("stepover", 0.55)), 0.55, 0.05, 0.98),
            "safe_z_mm": _clamp_float(raw.get("safe_z_mm", base.get("safe_z_mm", 5.0)), 5.0, 0.5, 50.0),
            "clear_copper": bool(raw.get("clear_copper", base.get("clear_copper", cat in ("isolation", "clearing", "mask_clear")))),
            "engrave_edge": bool(raw.get("engrave_edge", base.get("engrave_edge", cat == "isolation"))),
            "peck_step_mm": _clamp_float(raw.get("peck_step_mm", base.get("peck_step_mm", 0.4)), 0.4, 0.05, 5.0),
            "notes": str(raw.get("notes") if raw.get("notes") is not None else base.get("notes", "")).strip()[:300],
            "is_default": bool(raw.get("is_default", base.get("is_default", False))),
            "created_at": str(base.get("created_at") or now_iso),
            "updated_at": now_iso,
        }

    @classmethod
    def normalize_plan(cls, raw: Dict[str, Any], plan_id: str, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = dict(existing or {})
        default_by_id = {s["id"]: copy.deepcopy(s) for s in DEFAULT_PROCESS_STAGES}
        in_stages = raw.get("stages") if isinstance(raw.get("stages"), list) else base.get("stages")
        seen_ids = set()
        norm_stages: List[Dict[str, Any]] = []
        valid_roles = {r["role"] for r in TOOL_SLOT_ROLES}

        for st in (in_stages or []):
            if not isinstance(st, dict):
                continue
            sid = str(st.get("id") or "").strip().lower()
            if sid not in default_by_id or sid in seen_ids:
                continue
            seen_ids.add(sid)
            dflt = default_by_id[sid]
            role = str(st.get("role") or dflt["role"]).strip()
            if role not in valid_roles:
                role = dflt["role"]
            norm_stages.append({
                "id": sid,
                "label": str(st.get("label") or dflt["label"]).strip()[:80],
                "role": role,
                "enabled": bool(st.get("enabled", True)),
                "pause_before": bool(st.get("pause_before", dflt.get("pause_before", False))),
                "description": dflt["description"],
            })

        # Ensure every canonical stage exists in the list
        for dflt in DEFAULT_PROCESS_STAGES:
            if dflt["id"] not in seen_ids:
                norm_stages.append(copy.deepcopy(dflt))

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        return {
            "_id": plan_id,
            "plan_id": plan_id,
            "name": str(raw.get("name") or base.get("name") or f"Process Plan {plan_id}").strip()[:80],
            "description": str(raw.get("description") if raw.get("description") is not None else base.get("description", "")).strip()[:300],
            "stages": norm_stages,
            "header_gcode": str(raw.get("header_gcode") if raw.get("header_gcode") is not None else base.get("header_gcode", "")).strip()[:2000],
            "footer_gcode": str(raw.get("footer_gcode") if raw.get("footer_gcode") is not None else base.get("footer_gcode", "")).strip()[:2000],
            "insert_m0_between_stages": bool(raw.get("insert_m0_between_stages", base.get("insert_m0_between_stages", False))),
            "is_default": bool(raw.get("is_default", base.get("is_default", False))),
            "created_at": str(base.get("created_at") or now_iso),
            "updated_at": now_iso,
        }

    @staticmethod
    def compile_routine_gcode(steps: List[Dict[str, Any]], title: str = "Custom Routine") -> str:
        lines: List[str] = [f"; === {title} ===", "G21 ; Millimeters", "G90 ; Absolute mode"]
        for st in (steps or []):
            if not isinstance(st, dict):
                continue
            stype = str(st.get("type") or "").strip().lower()
            p = st.get("params") if isinstance(st.get("params"), dict) else {}
            if stype == "retract_safe_z":
                z = _clamp_float(p.get("z", 10.0), 10.0, 0.0, 100.0)
                lines.append(f"G53 G0 Z{z:.3f} ; Machine safe retract")
            elif stype == "spindle_on":
                rpm = _clamp_int(p.get("rpm", 10000), 10000, 0, 60000)
                dw = _clamp_float(p.get("dwell_s", 1.5), 1.5, 0.0, 60.0)
                lines.append(f"M3 S{rpm}")
                if dw > 0:
                    lines.append(f"G4 P{dw:.2f}")
            elif stype == "spindle_off":
                lines.append("M5")
            elif stype == "move_xy":
                x = _clamp_float(p.get("x", 0.0), 0.0, -500.0, 1000.0)
                y = _clamp_float(p.get("y", 0.0), 0.0, -500.0, 1000.0)
                pref = "G53 " if p.get("machine_coords") else ""
                lines.append(f"{pref}G0 X{x:.3f} Y{y:.3f}")
            elif stype == "move_z":
                z = _clamp_float(p.get("z", 5.0), 5.0, -50.0, 100.0)
                feed = _clamp_float(p.get("feed", 200.0), 200.0, 5.0, 5000.0)
                lines.append(f"G1 Z{z:.3f} F{feed:.1f}")
            elif stype == "probe_z":
                tz = _clamp_float(p.get("target_z", -5.0), -5.0, -50.0, 20.0)
                feed = _clamp_float(p.get("feed", 60.0), 60.0, 5.0, 1000.0)
                lines.append(f"G38.2 Z{tz:.3f} F{feed:.1f}")
            elif stype == "zero_work":
                axes = str(p.get("axes", "Z")).upper()
                off_z = _clamp_float(p.get("offset_z", 0.0), 0.0, -50.0, 50.0)
                if "XYZ" in axes:
                    lines.append(f"G10 L20 P1 X0 Y0 Z{off_z:.3f}")
                elif "XY" in axes:
                    lines.append("G10 L20 P1 X0 Y0")
                else:
                    lines.append(f"G10 L20 P1 Z{off_z:.3f}")
            elif stype == "dwell":
                sec = _clamp_float(p.get("seconds", 1.0), 1.0, 0.1, 120.0)
                lines.append(f"G4 P{sec:.2f}")
            elif stype == "pause_m0":
                msg = str(p.get("message") or "Operator verification pause").replace("(", "").replace(")", "").strip()
                lines.append(f"(MSG, {msg})")
                lines.append("M0")
            elif stype == "park":
                px = _clamp_float(p.get("x", 270.0), 270.0, 0.0, 1000.0)
                py = _clamp_float(p.get("y", 0.0), 0.0, 0.0, 1000.0)
                lines.append("M5")
                lines.append("G53 G0 Z10.000")
                lines.append(f"G53 G0 X{px:.3f} Y{py:.3f}")
            elif stype == "raw_gcode":
                code = str(p.get("code") or "").strip()
                for ln in code.splitlines():
                    clean_ln = ln.strip()
                    if clean_ln:
                        lines.append(clean_ln)
        return "\n".join(lines) + "\n"

    @classmethod
    def normalize_routine(cls, raw: Dict[str, Any], routine_id: str, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = dict(existing or {})
        name = str(raw.get("name") or base.get("name") or f"Routine {routine_id}").strip()[:64]
        steps = raw.get("steps") if isinstance(raw.get("steps"), list) else (base.get("steps") or [])
        norm_steps: List[Dict[str, Any]] = []
        valid_types = {item["type"] for item in ROUTINE_STEP_TYPES}
        for st in steps:
            if not isinstance(st, dict):
                continue
            st_type = str(st.get("type") or "").strip().lower()
            if st_type in valid_types:
                norm_steps.append({
                    "type": st_type,
                    "params": dict(st.get("params") or {}),
                })

        raw_gcode = raw.get("gcode")
        use_raw = bool(raw.get("use_raw_gcode", base.get("use_raw_gcode", False)))
        if use_raw and isinstance(raw_gcode, str) and raw_gcode.strip():
            gcode = raw_gcode.strip() + "\n"
        elif norm_steps:
            gcode = cls.compile_routine_gcode(norm_steps, title=name)
        elif isinstance(raw_gcode, str) and raw_gcode.strip():
            gcode = raw_gcode.strip() + "\n"
            use_raw = True
        else:
            gcode = str(base.get("gcode") or cls.compile_routine_gcode([{"type": "retract_safe_z", "params": {"z": 10.0}}], title=name))

        color = str(raw.get("color") or base.get("color") or "blue").lower().strip()
        if color not in ("blue", "emerald", "amber", "purple", "rose"):
            color = "blue"

        mids_in = raw.get("machine_ids") if isinstance(raw.get("machine_ids"), list) else base.get("machine_ids", [])
        machine_ids = [str(x).strip() for x in (mids_in or []) if str(x).strip()]

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        return {
            "_id": routine_id,
            "routine_id": routine_id,
            "name": name,
            "description": str(raw.get("description") if raw.get("description") is not None else base.get("description", "")).strip()[:240],
            "color": color,
            "machine_ids": machine_ids,
            "confirm_before_run": bool(raw.get("confirm_before_run", base.get("confirm_before_run", True))),
            "show_in_dispatch": bool(raw.get("show_in_dispatch", base.get("show_in_dispatch", True))),
            "use_raw_gcode": use_raw,
            "steps": norm_steps,
            "gcode": gcode,
            "created_at": str(base.get("created_at") or now_iso),
            "updated_at": now_iso,
        }

    @classmethod
    def ensure_seeded(cls, tools_col, plans_col, routines_col, base_tool_cfg: Optional[Dict[str, Any]] = None):
        tools = tools_col.find(sort=[("created_at", 1)])
        if not tools:
            for item in cls.starter_tools(base_tool_cfg=base_tool_cfg):
                tools_col.insert_one(item)
            tools = tools_col.find(sort=[("created_at", 1)])
        else:
            existing_ids = {str(t.get("tool_id") or t.get("_id")) for t in tools}
            if len(existing_ids) <= 5 and not any(f"TOOL-{i:04d}" in existing_ids for i in range(6, 33)):
                added = False
                for item in cls.starter_tools(base_tool_cfg=base_tool_cfg):
                    if item["tool_id"] not in existing_ids:
                        tools_col.insert_one(item)
                        added = True
                if added:
                    tools = tools_col.find(sort=[("created_at", 1)])

        plans = plans_col.find(sort=[("created_at", 1)])
        if not plans:
            for item in cls.starter_plans():
                plans_col.insert_one(item)
            plans = plans_col.find(sort=[("created_at", 1)])
        elif not any(p.get("is_default") for p in plans):
            plans[0]["is_default"] = True
            plans_col.update_one({"_id": plans[0]["_id"]}, {"$set": {"is_default": True}})

        routines = routines_col.find(sort=[("created_at", 1)])
        if not routines:
            for item in cls.starter_routines():
                routines_col.insert_one(item)
            routines = routines_col.find(sort=[("created_at", 1)])

        return tools, plans, routines

    @classmethod
    def restore_default_tools(cls, tools_col, base_tool_cfg: Optional[Dict[str, Any]] = None) -> int:
        existing_ids = {str(t.get("tool_id") or t.get("_id")) for t in tools_col.find()}
        added = 0
        for item in cls.starter_tools(base_tool_cfg=base_tool_cfg):
            if item["tool_id"] not in existing_ids:
                tools_col.insert_one(item)
                added += 1
        return added

    @staticmethod
    def extract_job_tool_hints(orders_list: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Extract geometric and PCB design hints from selected orders to guide smart tool selection."""
        orders = orders_list or []
        hole_dias: List[float] = []
        min_hole: Optional[float] = None
        min_trace: Optional[float] = None
        min_clear: Optional[float] = None
        total_area_mm2 = 0.0
        max_thickness_mm = 0.0
        total_holes = 0

        for o in orders:
            if not isinstance(o, dict):
                continue
            dfm_raw = o.get("dfm") if isinstance(o.get("dfm"), dict) else {}
            dfm = dfm_raw.get("metrics") if isinstance(dfm_raw.get("metrics"), dict) else dfm_raw
            phys = o.get("physical_specs") if isinstance(o.get("physical_specs"), dict) else {}
            specs = o.get("specs") if isinstance(o.get("specs"), dict) else phys
            dims = (phys.get("dimensions_mm") if isinstance(phys.get("dimensions_mm"), dict) else None) or (
                o.get("dimensions_mm") if isinstance(o.get("dimensions_mm"), dict) else {}
            )
            batch = (o.get("pcb_info") or {}).get("batch") if isinstance(o.get("pcb_info"), dict) else {}

            w = float(dims.get("width") or o.get("width_mm") or 0.0)
            h = float(dims.get("height") or o.get("height_mm") or 0.0)
            qty = max(1, int((batch or {}).get("quantity") or o.get("quantity") or 1))
            if w > 0 and h > 0:
                total_area_mm2 += (w * h) * qty

            thick = float(phys.get("thickness_mm") or specs.get("thickness_mm") or o.get("thickness_mm") or 0.0)
            if thick > max_thickness_mm:
                max_thickness_mm = thick

            mh = dfm.get("min_drill_dia_mm") or dfm_raw.get("min_drill_dia_mm") or dfm.get("min_hole_mm")
            if mh is not None:
                try:
                    mh_f = float(mh)
                    if mh_f > 0:
                        min_hole = mh_f if min_hole is None else min(min_hole, mh_f)
                except (TypeError, ValueError):
                    pass

            for src_key in ("drill_diameters", "hole_sizes", "unique_drill_sizes_mm"):
                vals = dfm.get(src_key) or dfm_raw.get(src_key)
                if isinstance(vals, list):
                    for d in vals:
                        try:
                            df = float(d)
                            if df > 0:
                                hole_dias.append(df)
                                min_hole = df if min_hole is None else min(min_hole, df)
                        except (TypeError, ValueError):
                            pass

            mt = dfm.get("min_trace_width_mm") or dfm.get("min_trace_mm")
            if mt is not None:
                try:
                    mt_f = float(mt)
                    if mt_f > 0:
                        min_trace = mt_f if min_trace is None else min(min_trace, mt_f)
                except (TypeError, ValueError):
                    pass

            mc = dfm.get("min_clearance_mm")
            if mc is not None:
                try:
                    mc_f = float(mc)
                    if mc_f > 0:
                        min_clear = mc_f if min_clear is None else min(min_clear, mc_f)
                except (TypeError, ValueError):
                    pass

            hc = dfm.get("total_holes") or dfm.get("drill_hole_count") or dfm.get("hole_count") or 0
            try:
                total_holes += int(hc) * qty
            except (TypeError, ValueError):
                pass

        area_cm2 = round(total_area_mm2 / 100.0, 2) if total_area_mm2 > 0 else 0.0
        hole_density = (total_holes / area_cm2) if area_cm2 > 0 and total_holes > 0 else 0.0
        is_fine_pitch = bool(
            (min_hole is not None and min_hole <= 0.45)
            or (min_trace is not None and min_trace <= 0.25)
            or (min_clear is not None and min_clear <= 0.22)
            or (hole_density >= 0.65)
        )
        return {
            "order_count": len(orders),
            "area_cm2": area_cm2,
            "thickness_mm": max_thickness_mm if max_thickness_mm > 0 else 1.6,
            "min_hole_mm": round(min_hole, 4) if min_hole is not None else None,
            "min_trace_mm": round(min_trace, 4) if min_trace is not None else None,
            "min_clearance_mm": round(min_clear, 4) if min_clear is not None else None,
            "drill_diameters": sorted(set(round(d, 3) for d in hole_dias)),
            "is_fine_pitch": is_fine_pitch,
        }

    @staticmethod
    def _equipped_tools_for_machine(
        machine_profile: Optional[Dict[str, Any]],
        tools_list: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        if not tools_list:
            return []
        eq_raw = (machine_profile or {}).get("equipped_tool_ids")
        if isinstance(eq_raw, list) and len(eq_raw) > 0:
            eq_set = {str(x).strip() for x in eq_raw if str(x).strip()}
            matched = [t for t in tools_list if str(t.get("tool_id") or t.get("_id")) in eq_set]
            if matched:
                return matched
        return list(tools_list)

    @staticmethod
    def _smart_pick_tool_for_role(
        role: str,
        equipped_tools: List[Dict[str, Any]],
        all_tools: List[Dict[str, Any]],
        hints: Dict[str, Any],
        allow_global_fallback: bool = True,
    ) -> tuple:
        """Select the best-suited tool for a CAM role from the machine's ticked tools."""
        pool = [t for t in equipped_tools if t.get("category") == role]
        if not pool and role == "isolation":
            pool = [t for t in equipped_tools if t.get("category") == "engraving"]
        if not pool:
            pool = [
                t for t in equipped_tools
                if TOOL_CATEGORIES.get(str(t.get("category")), {}).get("default_role") == role
            ]
        if not pool:
            if not allow_global_fallback:
                return (None, f"No {role} tool equipped on machine")
            pool = [t for t in all_tools if t.get("category") == role]
        if not pool:
            if not allow_global_fallback:
                return (None, f"No {role} tool equipped on machine")
            return (equipped_tools[0] if equipped_tools else (all_tools[0] if all_tools else None), "Fallback default tool")

        fine = bool(hints.get("is_fine_pitch"))
        area_cm2 = float(hints.get("area_cm2") or 0.0)
        thick_mm = float(hints.get("thickness_mm") or 1.6)
        drill_dias = hints.get("drill_diameters") or []

        if role == "isolation":
            if fine:
                picked = min(pool, key=lambda t: (float(t.get("tool_dia_mm", 0.2)), float(t.get("v_angle_deg", 30.0))))
                reason = f"Fine pitch/via board -> finest ticked V-bit ({picked.get('tool_dia_mm')}mm, {picked.get('v_angle_deg')}deg)"
            else:
                picked = min(pool, key=lambda t: (abs(float(t.get("tool_dia_mm", 0.2)) - 0.2), abs(float(t.get("v_angle_deg", 30.0)) - 30.0)))
                reason = f"Standard PCB traces -> balanced ticked V-bit ({picked.get('tool_dia_mm')}mm, {picked.get('v_angle_deg')}deg)"
            return (picked, reason)

        if role == "clearing":
            non_surfacing = [
                t for t in pool
                if float(t.get("tool_dia_mm", 1.0)) < 2.8 and "surfacing" not in str(t.get("name", "")).lower()
            ]
            cands = non_surfacing or pool
            if fine or (0 < area_cm2 < 25.0):
                target_dia = 0.6
                ctx = "Compact / fine-pitch clearance"
            elif area_cm2 >= 120.0:
                target_dia = 1.6
                ctx = f"Large panel ({area_cm2} cm2) fast rubout"
            else:
                target_dia = 1.0
                ctx = "Standard copper clearing"
            picked = min(cands, key=lambda t: abs(float(t.get("tool_dia_mm", 1.0)) - target_dia))
            return (picked, f"{ctx} -> {picked.get('tool_dia_mm')}mm endmill")

        if role == "drilling":
            if drill_dias:
                sorted_d = sorted(drill_dias)
                median_d = sorted_d[len(sorted_d) // 2]
                picked = min(pool, key=lambda t: abs(float(t.get("tool_dia_mm", 0.8)) - median_d))
            else:
                picked = min(pool, key=lambda t: abs(float(t.get("tool_dia_mm", 0.8)) - 0.8))
            sizes_preview = ", ".join(f"{float(t.get('tool_dia_mm', 0.8)):g}" for t in sorted(pool, key=lambda x: float(x.get("tool_dia_mm", 0.8)))[:6])
            suffix = "..." if len(pool) > 6 else ""
            reason = f"Per-hole auto-match across {len(pool)} ticked drill bit(s) [{sizes_preview}{suffix}mm]"
            return (picked, reason)

        if role == "mask_clear":
            target_dia = 0.3 if fine else 0.4
            picked = min(pool, key=lambda t: abs(float(t.get("tool_dia_mm", 0.4)) - target_dia))
            ctx = "Fine SMD pad mask clear" if fine else "Standard SMD pad mask clear"
            return (picked, f"{ctx} -> {picked.get('tool_dia_mm')}mm")

        if role == "slot_milling":
            if fine or thick_mm <= 1.0:
                target_dia = 0.8
            elif thick_mm >= 2.0 or area_cm2 >= 150.0:
                target_dia = 1.5
            else:
                target_dia = 1.0
            picked = min(pool, key=lambda t: abs(float(t.get("tool_dia_mm", 1.0)) - target_dia))
            return (picked, f"Board thickness {thick_mm}mm -> {picked.get('tool_dia_mm')}mm slot cutter")

        if role == "cutout":
            if 0 < area_cm2 < 25.0:
                target_dia = 0.8
                ctx = "Small contour"
            elif area_cm2 >= 150.0 or thick_mm >= 2.0:
                target_dia = 1.6
                ctx = "Heavy panel cutout"
            else:
                target_dia = 1.0
                ctx = "Standard FR-4 perimeter"
            picked = min(pool, key=lambda t: abs(float(t.get("tool_dia_mm", 1.0)) - target_dia))
            return (picked, f"{ctx} -> {picked.get('tool_dia_mm')}mm corn endmill")

        return (pool[0], f"First ticked {role} bit")

    @staticmethod
    def resolve_machine_tool_config(
        machine_profile: Optional[Dict[str, Any]],
        tools_list: List[Dict[str, Any]],
        plan_doc: Optional[Dict[str, Any]] = None,
        base_tool_cfg: Optional[Dict[str, Any]] = None,
        orders_list: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Compile a machine's ticked & assigned tools + plan into a complete tool_config.json payload."""
        out = copy.deepcopy(base_tool_cfg or {})
        out.pop("capabilities", None)
        out.pop("recommended_breakaway_mode", None)
        by_id = {str(t.get("tool_id") or t.get("_id")): t for t in tools_list}
        equipped_tools = ToolingService._equipped_tools_for_machine(machine_profile, tools_list)
        eq_raw = (machine_profile or {}).get("equipped_tool_ids")
        has_equipped_subset = isinstance(eq_raw, list) and len(eq_raw) > 0 and bool(equipped_tools)
        eq_by_id = {str(t.get("tool_id") or t.get("_id")): t for t in equipped_tools}
        smart_enabled = bool((machine_profile or {}).get("smart_tool_select", True))
        hints = ToolingService.extract_job_tool_hints(orders_list)

        assigns = dict(AUTO_TOOL_ASSIGNMENTS)
        if machine_profile and isinstance(machine_profile.get("assigned_tools"), dict):
            for k, v in machine_profile["assigned_tools"].items():
                if k in DEFAULT_TOOL_ASSIGNMENTS and v:
                    assigns[k] = str(v).strip()

        selection_reasons: Dict[str, str] = {}

        def _pick(role: str) -> Optional[Dict[str, Any]]:
            tid = assigns.get(role, "auto")
            if tid and tid != "auto":
                pinned_pool = eq_by_id if has_equipped_subset else by_id
                if tid in pinned_pool:
                    t = pinned_pool[tid]
                    selection_reasons[role] = f"Pinned on machine: {t.get('name')}"
                    return t
            if smart_enabled or tid == "auto":
                picked, reason = ToolingService._smart_pick_tool_for_role(
                    role, equipped_tools, tools_list, hints, allow_global_fallback=not has_equipped_subset
                )
                if picked:
                    selection_reasons[role] = reason
                return picked
            fallback_id = DEFAULT_TOOL_ASSIGNMENTS.get(role)
            if not has_equipped_subset and fallback_id and fallback_id in by_id:
                selection_reasons[role] = "Default fallback bit"
                return by_id[fallback_id]
            return next((t for t in equipped_tools if t.get("category") == role), None) or (
                None if has_equipped_subset else next((t for t in tools_list if t.get("category") == role), None)
            )

        iso_t = _pick("isolation")
        clr_t = _pick("clearing")
        drl_t = _pick("drilling")
        msk_t = _pick("mask_clear")
        slt_t = _pick("slot_milling")
        cut_t = _pick("cutout")

        native_has = {
            "isolation": iso_t is not None,
            "clearing": clr_t is not None,
            "drilling": drl_t is not None,
            "mask_clear": msk_t is not None,
            "slot_milling": slt_t is not None,
            "cutout": cut_t is not None,
        }
        adapted_from: Dict[str, str] = {}

        # When machine explicitly equips only a subset (e.g. 30deg V-bit + drills only),
        # adapt missing milling/endmill roles strictly to equipped tools (never unequipped tools).
        if has_equipped_subset and iso_t:
            if clr_t is None:
                clr_t = dict(iso_t)
                adapted_from["clearing"] = "isolation"
                selection_reasons["clearing"] = f"No flat endmill equipped -> V-bit non-copper clear ({iso_t.get('name')})"
            if msk_t is None:
                msk_t = dict(iso_t)
                adapted_from["mask_clear"] = "isolation"
                selection_reasons["mask_clear"] = f"No mask endmill equipped -> V-bit pad clear ({iso_t.get('name')})"
            if slt_t is None:
                src_slt = cut_t if native_has["cutout"] and cut_t else iso_t
                src_role_s = "cutout" if (native_has["cutout"] and cut_t) else "isolation"
                slt_t = dict(src_slt)
                adapted_from["slot_milling"] = src_role_s
                selection_reasons["slot_milling"] = f"No slot endmill equipped -> using {src_slt.get('name')}"
            if cut_t is None:
                src_cut = slt_t if native_has["slot_milling"] and slt_t else iso_t
                src_role_c = "slot_milling" if (native_has["slot_milling"] and slt_t) else "isolation"
                cut_t = dict(src_cut)
                adapted_from["cutout"] = src_role_c
                selection_reasons["cutout"] = f"V-bit only breakaway/perimeter cutout ({src_cut.get('name')})"

        wa = (machine_profile or {}).get("work_area") or {}
        max_rpm = int(wa.get("spindle_max_rpm") or 60000)
        max_drill_z = _clamp_float(-abs(float(wa.get("max_drill_depth_mm", -5.0) or -5.0)), -5.0, -10.0, -0.5)
        drill_overcut = _clamp_float(wa.get("drill_overcut_mm", 0.0), 0.0, 0.0, 3.0)
        board_thick = float(hints.get("thickness_mm") or 1.6)
        min_thru_depth = -round(board_thick + 0.25, 3)

        def _thru_depth(tool_doc: Dict[str, Any], role: str = "drilling") -> float:
            d = float(tool_doc.get("cut_depth_mm", -2.0))
            if d > 0:
                d = -abs(d)
            if board_thick > abs(d) - 0.15:
                d = min(d, min_thru_depth)
            if role == "drilling" and drill_overcut > 0.0:
                d = round(d - drill_overcut, 4)
            # Respect machine's configured Max Drill Depth ceiling (never hardcoded at -1.8mm)
            return round(max(d, max_drill_z), 4)

        def _rpm(val: Any) -> int:
            return min(max_rpm, max(0, int(val or 10000))) if max_rpm > 0 else int(val or 10000)

        def _eff_cut_params(t: Dict[str, Any], role: str) -> Dict[str, Any]:
            is_vbit_adapt = (adapted_from.get(role) == "isolation")
            depth_val = _thru_depth(t, role) if role in ("drilling", "slot_milling", "cutout") else float(t.get("cut_depth_mm", -0.04))
            feed_val = float(t.get("feed_rate_mm_min", 300.0))
            plunge_val = float(t.get("plunge_rate_mm_min", 80.0))
            passes_val = int(t.get("passes", 1))
            if role in ("slot_milling", "cutout") and is_vbit_adapt:
                # Step down safely in <=0.35mm passes so a 30deg 0.2mm V-bit doesn't snap in FR-4
                passes_val = max(3, int(math.ceil(abs(depth_val) / 0.35)))
                feed_val = min(feed_val, 220.0)
                plunge_val = min(plunge_val, 70.0)
            return {
                "depth": depth_val,
                "feed": feed_val,
                "plunge": plunge_val,
                "passes": passes_val,
                "is_vbit_adapted": is_vbit_adapt,
            }

        def _meta_entry(t: Optional[Dict[str, Any]], role: Optional[str] = None) -> Optional[Dict[str, Any]]:
            if not t:
                return None
            ep = _eff_cut_params(t, role or "")
            entry = {
                "tool_id": str(t.get("tool_id") or t.get("_id") or ""),
                "name": str(t.get("name") or ""),
                "category": str(t.get("category") or ""),
                "tool_dia_mm": float(t.get("tool_dia_mm", 0.2)),
                "v_angle_deg": float(t.get("v_angle_deg", 0.0)),
                "cut_depth_mm": ep["depth"],
                "feed_rate_mm_min": ep["feed"],
                "plunge_rate_mm_min": ep["plunge"],
                "spindle_rpm": _rpm(t.get("spindle_rpm")),
                "passes": ep["passes"],
                "stepover": float(t.get("stepover", 0.55)),
                "safe_z_mm": float(t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "peck_step_mm": float(t.get("peck_step_mm", 0.4)),
                "clear_copper": bool(t.get("clear_copper", True)),
                "engrave_edge": bool(t.get("engrave_edge", True)),
                "reason": selection_reasons.get(role or "", ""),
            }
            if role and role in adapted_from:
                entry["adapted_from"] = adapted_from[role]
            if ep["is_vbit_adapted"]:
                entry["is_vbit_adapted"] = True
            return entry

        iso_sec = out.setdefault("isolation", {})
        if iso_t:
            iso_sec.update({
                "tool_dia": float(iso_t["tool_dia_mm"]),
                "cut_depth": float(iso_t["cut_depth_mm"]),
                "feed_rate": float(iso_t["feed_rate_mm_min"]),
                "plunge_rate": float(iso_t["plunge_rate_mm_min"]),
                "spindle_speed": _rpm(iso_t["spindle_rpm"]),
                "passes": int(iso_t["passes"]),
                "stepover": float(iso_t["stepover"]),
                "clear_copper": bool(iso_t.get("clear_copper", True)),
                "safe_z": float(iso_t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "engrave_edge": bool(iso_t.get("engrave_edge", True)),
            })
        if clr_t:
            iso_sec.update({
                "clear_tool_dia": float(clr_t["tool_dia_mm"]),
                "clear_stepover": float(clr_t["stepover"]),
                "clear_feed_rate": float(clr_t["feed_rate_mm_min"]),
            })
            out["clearing"] = {
                "tool_dia": float(clr_t["tool_dia_mm"]),
                "cut_depth": float(clr_t["cut_depth_mm"]),
                "feed_rate": float(clr_t["feed_rate_mm_min"]),
                "plunge_rate": float(clr_t["plunge_rate_mm_min"]),
                "safe_z": float(clr_t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "spindle_speed": _rpm(clr_t["spindle_rpm"]),
                "stepover": float(clr_t["stepover"]),
            }
        elif has_equipped_subset:
            out.pop("clearing", None)
            iso_sec["clear_copper"] = False
            iso_sec["clear_tool_dia"] = 0.0

        drl_sec = out.setdefault("drilling", {})
        if drl_t:
            drl_sec.update({
                "drill_depth": _thru_depth(drl_t, "drilling"),
                "drill_feed": float(drl_t["feed_rate_mm_min"]),
                "plunge_rate": float(drl_t["plunge_rate_mm_min"]),
                "peck_step": float(drl_t.get("peck_step_mm", 0.4)),
                "safe_z": float(drl_t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "tool_change_z": max(15.0, float(drl_t.get("safe_z_mm", 5.0)) + 15.0),
                "spindle_speed": _rpm(drl_t["spindle_rpm"]),
                "max_drill_depth_mm": max_drill_z,
                "drill_overcut_mm": drill_overcut,
                "machine_overcut_applied": True,
            })
        elif has_equipped_subset:
            out.pop("drilling", None)

        if slt_t:
            sm_eff = _eff_cut_params(slt_t, "slot_milling")
            out["slot_milling"] = {
                "tool_dia": float(slt_t["tool_dia_mm"]),
                "cut_depth": sm_eff["depth"],
                "feed_rate": sm_eff["feed"],
                "plunge_rate": sm_eff["plunge"],
                "safe_z": float(slt_t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "spindle_speed": _rpm(slt_t["spindle_rpm"]),
                "passes": sm_eff["passes"],
            }
        elif has_equipped_subset:
            out.pop("slot_milling", None)

        if cut_t:
            cut_eff = _eff_cut_params(cut_t, "cutout")
            out["cutout"] = {
                "tool_dia": float(cut_t["tool_dia_mm"]),
                "cutout_depth": cut_eff["depth"],
                "cutout_passes": cut_eff["passes"],
                "cutout_feed": cut_eff["feed"],
                "plunge_rate": cut_eff["plunge"],
                "safe_z": float(cut_t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "spindle_speed": _rpm(cut_t["spindle_rpm"]),
            }
        elif has_equipped_subset:
            out.pop("cutout", None)

        if msk_t:
            out["mask_clear"] = {
                "tool_dia": float(msk_t["tool_dia_mm"]),
                "cut_depth": float(msk_t["cut_depth_mm"]),
                "feed_rate": float(msk_t["feed_rate_mm_min"]),
                "plunge_rate": float(msk_t["plunge_rate_mm_min"]),
                "safe_z": float(msk_t.get("safe_z_mm", wa.get("safe_z_mm", 5.0))),
                "spindle_speed": _rpm(msk_t["spindle_rpm"]),
            }
        elif has_equipped_subset:
            out.pop("mask_clear", None)

        # Build per-diameter drilling catalog from ticked drill bits when drilling is in Smart Auto mode
        drl_pin = assigns.get("drilling", "auto")
        drilling_catalog: List[Dict[str, Any]] = []
        if drl_pin != "auto" and drl_t:
            entry = _meta_entry(drl_t, "drilling")
            if entry:
                entry["pinned"] = True
                drilling_catalog.append(entry)
        else:
            ticked_drills = sorted(
                [t for t in equipped_tools if t.get("category") == "drilling"],
                key=lambda x: float(x.get("tool_dia_mm", 0.8)),
            )
            for dt in ticked_drills:
                entry = _meta_entry(dt, "drilling")
                if entry:
                    entry["pinned"] = False
                    drilling_catalog.append(entry)
            if not drilling_catalog and drl_t:
                entry = _meta_entry(drl_t, "drilling")
                if entry:
                    entry["pinned"] = False
                    drilling_catalog.append(entry)

        tool_meta = {
            k: v for k, v in {
                "isolation": _meta_entry(iso_t, "isolation"),
                "clearing": _meta_entry(clr_t, "clearing"),
                "drilling": _meta_entry(drl_t, "drilling"),
                "mask_clear": _meta_entry(msk_t, "mask_clear"),
                "slot_milling": _meta_entry(slt_t, "slot_milling"),
                "cutout": _meta_entry(cut_t, "cutout"),
            }.items() if v is not None
        }
        if tool_meta:
            out["tool_meta"] = tool_meta
        if drilling_catalog:
            out["drilling_catalog"] = drilling_catalog
        vbit_only_cutout = bool(not native_has["cutout"] and not native_has["slot_milling"] and native_has["isolation"])
        vbit_only_clearing = bool(not native_has["clearing"] and native_has["isolation"])
        out["capabilities"] = {
            "native_roles": native_has,
            "adapted_roles": adapted_from,
            "v_bit_only_cutout": vbit_only_cutout,
            "v_bit_only_clearing": vbit_only_clearing,
        }
        if vbit_only_cutout:
            out["recommended_breakaway_mode"] = "v_bit_only"

        out["selection_reasons"] = selection_reasons
        out["smart_summary"] = {
            "smart_tool_select": smart_enabled,
            "equipped_count": len(equipped_tools),
            "drill_bit_count": len(drilling_catalog),
            "max_drill_depth_mm": max_drill_z,
            "drill_overcut_mm": drill_overcut,
            "v_bit_only_cutout": vbit_only_cutout,
            "v_bit_only_clearing": vbit_only_clearing,
            "adapted_roles": adapted_from,
            "hints": hints,
            "reasons": selection_reasons,
        }

        if plan_doc:
            out["process_plan"] = {
                "plan_id": plan_doc.get("plan_id") or plan_doc.get("_id"),
                "name": plan_doc.get("name", ""),
                "stages": copy.deepcopy(plan_doc.get("stages") or DEFAULT_PROCESS_STAGES),
                "header_gcode": plan_doc.get("header_gcode", ""),
                "footer_gcode": plan_doc.get("footer_gcode", ""),
                "insert_m0_between_stages": bool(plan_doc.get("insert_m0_between_stages", False)),
            }

        return out
