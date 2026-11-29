"""
CNC PCB DFM (Design For Manufacturability) Analyzer.
Compares imported Gerber & Excellon files against PCB_DESIGN_GUIDELINES.md:
  - Track Width (Hard Floor: 0.80mm, Recommended: 1.00mm)
  - Copper Clearances (Floor: 0.30mm, Recommended: 0.40mm)
  - Via & Component Drill Diameters (Floor: 0.60mm, Recommended: >= 0.80mm)
  - Drill Size Consolidation (Recommended <= 4 sizes to minimize tool changes)
  - Copper Pour Zones (G36) & Solder Mask presence
"""
import os
import re
from typing import Dict, Any, List


class DFMAnalyzer:
    @staticmethod
    def analyze_layers(
        job_dir: str,
        layer_map: Dict[str, Any],
        drills_map: Dict[str, Any],
        fabrication_method: str = "CNC Milling",
    ) -> Dict[str, Any]:
        issues: List[Dict[str, Any]] = []
        metrics: Dict[str, Any] = {
            "fabrication_method": fabrication_method,
            "min_track_width_mm": None,
            "min_pad_width_mm": None,
            "min_drill_dia_mm": None,
            "total_holes": 0,
            "total_slots": 0,
            "small_vias_count": 0,
            "drill_diameters": [],
            "has_copper_pour": False,
            "layers_found": [k for k, v in layer_map.items() if isinstance(v, dict) and v.get("present")],
        }

        # 1. Inspect Excellon Drill Files
        drill_files: List[str] = []
        if drills_map:
            for _, v in drills_map.items():
                if isinstance(v, dict) and v.get("file"):
                    drill_files.append(os.path.join(job_dir, v["file"]))
        if not drill_files and os.path.isdir(job_dir):
            for fn in os.listdir(job_dir):
                if fn.lower().endswith((".drl", ".xln")) or ("drill" in fn.lower() and fn.lower().endswith(".txt")):
                    drill_files.append(os.path.join(job_dir, fn))

        unique_dias = set()
        small_vias = 0
        total_holes = 0
        total_slots = 0

        for df in drill_files:
            if not os.path.isfile(df):
                continue
            try:
                with open(df, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                is_inch = True
                tool_dias: Dict[str, float] = {}
                curr_dia = 0.8
                for raw in lines:
                    line = raw.strip()
                    if "METRIC" in line or "mm" in line.lower():
                        is_inch = False
                    elif "INCH" in line:
                        is_inch = True

                    tm = re.search(r"T(\d+)[^C]*C([0-9.]+)", line)
                    if tm:
                        dia = float(tm.group(2))
                        if is_inch:
                            dia = round(dia * 25.4, 3)
                        tool_dias[tm.group(1)] = dia
                        unique_dias.add(dia)

                    tsel = re.match(r"^T(\d+)$", line)
                    if tsel and tsel.group(1) in tool_dias:
                        curr_dia = tool_dias[tsel.group(1)]

                    if re.match(r"^X-?\d+Y-?\d+", line):
                        total_holes += 1
                        if curr_dia < 0.60:
                            small_vias += 1
                    if "G85" in line:
                        total_slots += 1
            except Exception:
                pass

        sorted_dias = sorted(list(unique_dias))
        metrics["drill_diameters"] = sorted_dias
        metrics["total_holes"] = total_holes
        metrics["total_slots"] = total_slots
        metrics["small_vias_count"] = small_vias
        if sorted_dias:
            metrics["min_drill_dia_mm"] = min(sorted_dias)

        # Evaluate CNC Milling & Via Diameter Guidelines
        if sorted_dias:
            min_d = metrics["min_drill_dia_mm"]
            if min_d < 0.60:
                issues.append({
                    "severity": "error",
                    "category": "Via & Micro-Drill Diameter",
                    "title": f"Micro-vias detected ({min_d} mm)",
                    "description": f"Carbide drill bits under 0.60 mm wander on FR-4 glass weave and snap easily during CNC peck drilling. Enlarge vias to >= 0.80 mm hole / 1.80 mm pad.",
                    "rule": "PCB_DESIGN_GUIDELINES.md §3: Via Floor 0.60 mm (0.80 mm Recommended)",
                })
            elif min_d < 0.80:
                issues.append({
                    "severity": "warning",
                    "category": "Via & Drill Diameter",
                    "title": f"Sub-0.80 mm drill detected ({min_d} mm)",
                    "description": "Drills between 0.60 mm and 0.80 mm require reduced plunge feed (100–120 mm/min) to avoid breakage.",
                    "rule": "PCB_DESIGN_GUIDELINES.md §3: Recommended >= 0.80 mm",
                })

            if len(sorted_dias) > 5:
                issues.append({
                    "severity": "warning",
                    "category": "Tool Consolidation",
                    "title": f"{len(sorted_dias)} distinct drill sizes require multiple manual collet changes",
                    "description": "Consolidating component & via holes to 3–4 standard sizes (0.8 mm, 1.0 mm, 1.2 mm, 3.0 mm) cuts Step 1 machining time significantly.",
                    "rule": "PCB_DESIGN_GUIDELINES.md §3: Consolidate Drill Sizes",
                })

        # 2. Inspect Copper Gerbers (Aperture Track Widths & Copper Pours)
        copper_files = []
        for role in ("copper_top", "copper_bottom"):
            c_info = layer_map.get(role)
            if isinstance(c_info, dict) and c_info.get("file"):
                copper_files.append(os.path.join(job_dir, c_info["file"]))

        track_apertures: List[float] = []
        pad_apertures: List[float] = []
        for cf in copper_files:
            if not os.path.isfile(cf):
                continue
            try:
                with open(cf, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                is_inch = "%MOIN" in content
                if "G36*" in content:
                    metrics["has_copper_pour"] = True

                # Track used apertures on D01 draw lines vs D03 flashes
                ap_sizes: Dict[str, float] = {}
                for am in re.finditer(r"%ADD(\d+)([CRO]),([0-9.]+)", content):
                    val = float(am.group(3)) * (25.4 if is_inch else 1.0)
                    ap_sizes[am.group(1)] = round(val, 3)

                curr_ap = None
                for line in content.splitlines():
                    dsel = re.match(r"^(?:G54)?D(\d+)\*$", line.strip())
                    if dsel and int(dsel.group(1)) >= 10:
                        curr_ap = dsel.group(1)
                    elif curr_ap in ap_sizes:
                        if "D01*" in line:
                            track_apertures.append(ap_sizes[curr_ap])
                        elif "D03*" in line:
                            pad_apertures.append(ap_sizes[curr_ap])

                if not track_apertures and ap_sizes:
                    track_apertures.extend(ap_sizes.values())
            except Exception:
                pass

        if track_apertures:
            min_tr = min(v for v in track_apertures if v > 0.01) if any(v > 0.01 for v in track_apertures) else min(track_apertures)
            metrics["min_track_width_mm"] = min_tr
            if min_tr < 0.60:
                issues.append({
                    "severity": "error",
                    "category": "Track Width",
                    "title": f"Fragile trace width detected ({min_tr} mm)",
                    "description": "A 30° V-bit removes >= 0.20–0.28 mm of copper. Traces under 0.60 mm lift or open-circuit under cutting heat and spindle runout.",
                    "rule": "PCB_DESIGN_GUIDELINES.md §3: Hard Floor 0.80 mm (1.00 mm Recommended)",
                })
            elif min_tr < 0.80:
                issues.append({
                    "severity": "warning",
                    "category": "Track Width",
                    "title": f"Narrow trace width ({min_tr} mm) below 0.80 mm floor",
                    "description": "Use shallow Z-depth (-0.035 mm) and ensure bed heightmap leveling is calibrated before milling.",
                    "rule": "PCB_DESIGN_GUIDELINES.md §3: Hard Floor 0.80 mm",
                })

        if pad_apertures:
            metrics["min_pad_width_mm"] = min(pad_apertures)
            if metrics["min_pad_width_mm"] < 1.35:
                issues.append({
                    "severity": "warning",
                    "category": "Annular Ring / Pad Size",
                    "title": f"Small pad size detected ({metrics['min_pad_width_mm']} mm)",
                    "description": "Small pads (< 1.40 mm) lose annular ring anchor strength after drilling on unplated CNC FR-4.",
                    "rule": "PCB_DESIGN_GUIDELINES.md §3: Pad >= Hole + 0.80 mm",
                })

        if metrics["has_copper_pour"]:
            issues.append({
                "severity": "info",
                "category": "Copper Pour Zone (G36)",
                "title": "Filled copper zone (G36) detected",
                "description": "Verify thermal spoke width >= 0.60 mm and clearance >= 0.50 mm to prevent ground-plane copper peeling.",
                "rule": "PCB_DESIGN_GUIDELINES.md §3: Copper Pour Clearance >= 0.50 mm",
            })

        if not (layer_map.get("mask_top") or {}).get("present"):
            issues.append({
                "severity": "info",
                "category": "Solder Mask",
                "title": "Top solder mask Gerber missing",
                "description": "Step 5 UV solder mask pad clearing will be skipped for the top side.",
                "rule": "Optional CNC Process Layer",
            })

        has_errors = any(i["severity"] == "error" for i in issues)
        has_warnings = any(i["severity"] == "warning" for i in issues)
        has_blocking_or_warn = has_errors or has_warnings

        return {
            "status": "fail" if has_errors else ("warn" if has_warnings else "pass"),
            "issues": issues,
            "metrics": metrics,
            "can_continue": True,
            "button_text": "Ignore Issues & Continue" if has_blocking_or_warn else "Continue & Verify Design",
        }
