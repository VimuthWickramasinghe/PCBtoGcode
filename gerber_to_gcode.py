#!/usr/bin/env python3
"""
Gerber and Excellon to G-Code Converter for CNC PCB Isolation Routing and Drilling
Built from the ground up without outdated or broken third-party packages.
Optimized for KiCad PCB project structures.

Features:
- Tool Configuration: Automatically loads settings from tool_config.json or config.json.
- Separate G-Code per Drill Bit: For every distinct hole diameter, a dedicated G-code file
  and SVG preview are generated with the diameter in the filename (e.g., _drill_0.800mm.gcode).
- RS-274X, Gerber X2/X3, Aperture Macros (including KiCad RoundRect), G36/G37 polygon regions.
- Excellon drill files (.drl, .txt, .xln) with automatic hole sorting and tool changes.
- Board outline cutout milling (Edge_Cuts) with multi-pass depth levels.
- Board edge engraving on both front and back copper layers.
- SVG previews generated for EVERY single G-code file produced.
- Sub-micron coordinate alignment across all layers (Top, Bottom, Drills, Cutout).
- Lower-left corner of the board outline is zeroed directly to (0.0000, 0.0000).
- Automatic X-mirroring for bottom-side milling and drilling.
- Standard G-code compatible with GRBL, Candle, UGS, FluidNC, LinuxCNC, and Mach3.

Usage:
    # Process an entire project folder into <FolderName>_gcode:
    python gerber_to_gcode.py ./project01

    # Process with custom config file:
    python gerber_to_gcode.py ./project01 --config ./tool_config.json

    # Convert a single Gerber file:
    python gerber_to_gcode.py ./AirCooler-B_Cu.gbr output-B_Cu.gcode

    # Convert a single drill file:
    python gerber_to_gcode.py ./AirCooler-PTH.drl output-PTH.gcode
"""

import sys
import os
import re
import math
import time
import glob
import json
import argparse
import shapely
from shapely.geometry import Point, LineString, MultiLineString, Polygon, MultiPolygon, box
from shapely.ops import unary_union, polygonize
import shapely.affinity


# -----------------------------------------------------------------------------
# Configuration Loader
# -----------------------------------------------------------------------------

def load_tool_config(config_path=None, input_path=None, default_name="tool_config.json"):
    """
    Search for and load tooling configuration (tool_config.json / config.json).
    Supports nested sections (isolation, drilling, slot_milling, cutout, general)
    and direct flat key-value pairs.
    """
    candidates = []
    if config_path:
        candidates.append(config_path)

    if input_path and os.path.isdir(input_path):
        candidates.extend([
            os.path.join(input_path, default_name),
            os.path.join(input_path, "tool_config.json"),
            os.path.join(input_path, "config.json"),
        ])

    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.extend([
        os.path.join(os.getcwd(), default_name),
        os.path.join(os.getcwd(), "tool_config.json"),
        os.path.join(os.getcwd(), "config.json"),
        os.path.join(script_dir, default_name),
        os.path.join(script_dir, "tool_config.json"),
        os.path.join(script_dir, "config.json"),
    ])

    config_file = None
    for c in candidates:
        if c and os.path.isfile(c) and os.path.getsize(c) > 0:
            config_file = os.path.abspath(c)
            break

    if not config_file:
        return {}, None

    try:
        with open(config_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        print(f"Warning: Could not read config file '{config_file}': {e}", file=sys.stderr)
        return {}, None

    params = {}
    # 1. Isolation section
    iso = raw.get("isolation", {})
    if isinstance(iso, dict):
        if "tool_dia" in iso: params["tool_dia"] = float(iso["tool_dia"])
        if "cut_depth" in iso: params["cut_depth"] = float(iso["cut_depth"])
        if "feed_rate" in iso: params["feed_rate"] = float(iso["feed_rate"])
        if "plunge_rate" in iso: params["plunge_rate"] = float(iso["plunge_rate"])
        if "spindle_speed" in iso: params["spindle_speed"] = int(iso["spindle_speed"])
        if "passes" in iso: params["passes"] = int(iso["passes"])
        if "stepover" in iso: params["stepover"] = float(iso["stepover"])
        if "clear_copper" in iso: params["clear_copper"] = bool(iso["clear_copper"])
        if "clear_tool_dia" in iso: params["clear_tool_dia"] = float(iso["clear_tool_dia"])
        if "clear_stepover" in iso: params["clear_stepover"] = float(iso["clear_stepover"])
        if "clear_feed_rate" in iso: params["clear_feed_rate"] = float(iso["clear_feed_rate"])
        if "safe_z" in iso: params["safe_z"] = float(iso["safe_z"])
        if "engrave_edge" in iso: params["no_engrave_edge"] = not bool(iso["engrave_edge"])

    # 1b. Clearing section (optional overrides beyond isolation.clear_*)
    clr = raw.get("clearing", {})
    if isinstance(clr, dict):
        if "tool_dia" in clr: params["clear_tool_dia"] = float(clr["tool_dia"])
        if "cut_depth" in clr: params["clear_cut_depth"] = float(clr["cut_depth"])
        if "feed_rate" in clr: params["clear_feed_rate"] = float(clr["feed_rate"])
        if "plunge_rate" in clr: params["clear_plunge_rate"] = float(clr["plunge_rate"])
        if "safe_z" in clr: params["clear_safe_z"] = float(clr["safe_z"])
        if "spindle_speed" in clr: params["clear_spindle_speed"] = int(clr["spindle_speed"])
        if "stepover" in clr: params["clear_stepover"] = float(clr["stepover"])

    # 2. Drilling section
    drl = raw.get("drilling", {})
    if isinstance(drl, dict):
        if "drill_depth" in drl: params["drill_depth"] = float(drl["drill_depth"])
        if "drill_feed" in drl: params["drill_feed"] = float(drl["drill_feed"])
        if "plunge_rate" in drl: params["drill_plunge_rate"] = float(drl["plunge_rate"])
        if "peck_step" in drl: params["drill_peck_step"] = float(drl["peck_step"])
        if "tool_change_z" in drl: params["tool_change_z"] = float(drl["tool_change_z"])
        if "spindle_speed" in drl: params["drill_spindle_speed"] = int(drl["spindle_speed"])
        if "safe_z" in drl: params["drill_safe_z"] = float(drl["safe_z"])
        if "safe_z" in drl and "safe_z" not in params: params["safe_z"] = float(drl["safe_z"])

    # 3. Slot milling section
    sm = raw.get("slot_milling", {}) or raw.get("milling", {})
    if isinstance(sm, dict):
        if "tool_dia" in sm: params["slot_milling_tool_dia"] = float(sm["tool_dia"])
        if "cut_depth" in sm: params["slot_milling_depth"] = float(sm["cut_depth"])
        if "feed_rate" in sm: params["slot_milling_feed"] = float(sm["feed_rate"])
        if "plunge_rate" in sm: params["slot_milling_plunge"] = float(sm["plunge_rate"])
        if "safe_z" in sm: params["slot_milling_safe_z"] = float(sm["safe_z"])
        if "spindle_speed" in sm: params["slot_milling_spindle_speed"] = int(sm["spindle_speed"])
        if "passes" in sm: params["slot_milling_passes"] = int(sm["passes"])

    # 4. Cutout section
    cut = raw.get("cutout", {})
    if isinstance(cut, dict):
        if "tool_dia" in cut: params["cutout_tool_dia"] = float(cut["tool_dia"])
        if "cutout_tool_dia" in cut: params["cutout_tool_dia"] = float(cut["cutout_tool_dia"])
        if "cutout_depth" in cut: params["cutout_depth"] = float(cut["cutout_depth"])
        if "cutout_passes" in cut: params["cutout_passes"] = int(cut["cutout_passes"])
        if "cutout_feed" in cut: params["cutout_feed"] = float(cut["cutout_feed"])
        if "plunge_rate" in cut: params["cutout_plunge_rate"] = float(cut["plunge_rate"])
        if "safe_z" in cut: params["cutout_safe_z"] = float(cut["safe_z"])
        if "spindle_speed" in cut: params["cutout_spindle_speed"] = int(cut["spindle_speed"])

    # 4b. Mask clearing section
    msk = raw.get("mask_clear", {})
    if isinstance(msk, dict):
        if "tool_dia" in msk: params["mask_clear_tool_dia"] = float(msk["tool_dia"])
        if "cut_depth" in msk: params["mask_clear_depth"] = float(msk["cut_depth"])
        if "feed_rate" in msk: params["mask_clear_feed"] = float(msk["feed_rate"])
        if "plunge_rate" in msk: params["mask_clear_plunge"] = float(msk["plunge_rate"])
        if "safe_z" in msk: params["mask_clear_safe_z"] = float(msk["safe_z"])
        if "spindle_speed" in msk: params["mask_clear_spindle_speed"] = int(msk["spindle_speed"])

    # 5. General section
    gen = raw.get("general", {})
    if isinstance(gen, dict):
        if "margin" in gen: params["margin"] = float(gen["margin"])

    # 6. Flat overrides (if any top-level keys are provided)
    for k, v in raw.items():
        if k not in ("isolation", "clearing", "drilling", "slot_milling", "milling", "cutout", "mask_clear", "tool_meta", "drilling_catalog", "selection_reasons", "smart_summary", "process_plan", "general") and not isinstance(v, dict):
            params[k] = v

    return params, config_file


# -----------------------------------------------------------------------------
# Geometric Utilities
# -----------------------------------------------------------------------------

def clean_geometry(geom):
    """Ensure geometry is valid and non-empty."""
    if geom is None or geom.is_empty:
        return None
    if not geom.is_valid:
        if hasattr(shapely, "make_valid"):
            try:
                geom = shapely.make_valid(geom)
            except Exception:
                geom = geom.buffer(0)
        else:
            geom = geom.buffer(0)
    return geom if (geom and not geom.is_empty) else None


def build_board_polygon(edge_paths=None, fallback_bounds=None):
    """Reconstruct closed PCB outline polygon(s) from Edge_Cuts centerline paths."""
    if edge_paths:
        lines = [LineString(p) for p in edge_paths if p and len(p) >= 2]
        if lines:
            try:
                polys = [
                    Polygon(p.exterior) for p in polygonize(unary_union(lines))
                    if p.is_valid and p.area > 1.0
                ]
                if polys:
                    merged = clean_geometry(unary_union(polys))
                    if merged and not merged.is_empty:
                        return merged
            except Exception:
                pass
    if fallback_bounds and len(fallback_bounds) == 4:
        minx, miny, maxx, maxy = fallback_bounds
        if maxx > minx and maxy > miny:
            return box(minx, miny, maxx, maxy)
    return None


def eval_macro_expr(expr, params):
    """Safely evaluate arithmetic expressions inside aperture macros."""
    def repl(match):
        idx = int(match.group(1)) - 1
        return str(params[idx]) if 0 <= idx < len(params) else "0.0"

    expr_str = re.sub(r"\$(\d+)", repl, expr.strip())
    if not re.match(r"^[\d\.\+\-\*\/\(\)\s]+$", expr_str):
        return 0.0
    try:
        return float(eval(expr_str, {"__builtins__": None}, {}))
    except Exception:
        return 0.0


def arc_interpolate(xs, ys, xe, ye, i, j, is_cw, max_step=0.08):
    """Interpolate an arc from (xs, ys) to (xe, ye) with center offset (i, j)."""
    xc = xs + i
    yc = ys + j
    r = math.hypot(i, j)
    if r < 1e-6:
        return [(xs, ys), (xe, ye)]

    a_start = math.atan2(ys - yc, xs - xc)
    a_end = math.atan2(ye - yc, xe - xc)

    if abs(xs - xe) < 1e-6 and abs(ys - ye) < 1e-6:
        sweep = -2 * math.pi if is_cw else 2 * math.pi
    else:
        if is_cw:
            if a_end >= a_start:
                a_end -= 2 * math.pi
        else:
            if a_end <= a_start:
                a_end += 2 * math.pi
        sweep = a_end - a_start

    num_steps = max(4, int(math.ceil(abs(sweep) * r / max_step)))
    pts = []
    for step in range(num_steps + 1):
        a = a_start + sweep * (step / num_steps)
        pts.append((xc + r * math.cos(a), yc + r * math.sin(a)))
    return pts


# -----------------------------------------------------------------------------
# Gerber RS-274X Parser
# -----------------------------------------------------------------------------

class GerberParser:
    def __init__(self, filepath):
        self.filepath = filepath
        self.scale_x = 1e6
        self.scale_y = 1e6
        self.unit_scale = 1.0  # mm default
        self.macros = {}
        self.apertures = {}
        self.copper = None
        self.raw_paths = []    # Continuous vector centerline paths
        self.raw_bounds = None

    def _parse_macro_shape(self, macro_body, param_str):
        """Build Shapely shape from RS-274X aperture macro primitives."""
        params = [float(p) for p in param_str.split("X")] if param_str else []
        shapes = []

        for line in macro_body.strip().split("*"):
            line = line.strip()
            if not line or line.startswith("0"):
                continue
            parts = [p.strip() for p in line.split(",")]
            if not parts or not parts[0]:
                continue

            p_code = int(eval_macro_expr(parts[0], params))

            if p_code == 1:  # Circle
                exposure = int(eval_macro_expr(parts[1], params)) if len(parts) > 1 else 1
                dia = eval_macro_expr(parts[2], params)
                cx = eval_macro_expr(parts[3], params)
                cy = eval_macro_expr(parts[4], params)
                c_geom = Point(cx, cy).buffer(dia / 2.0)
                if exposure == 1:
                    shapes.append(c_geom)

            elif p_code in (2, 20):  # Vector Line
                exposure = int(eval_macro_expr(parts[1], params)) if len(parts) > 1 else 1
                w = eval_macro_expr(parts[2], params)
                xs = eval_macro_expr(parts[3], params)
                ys = eval_macro_expr(parts[4], params)
                xe = eval_macro_expr(parts[5], params)
                ye = eval_macro_expr(parts[6], params)
                vl_geom = LineString([(xs, ys), (xe, ye)]).buffer(w / 2.0, cap_style=2)
                if exposure == 1:
                    shapes.append(vl_geom)

            elif p_code == 4:  # Outline
                exposure = int(eval_macro_expr(parts[1], params)) if len(parts) > 1 else 1
                n = int(eval_macro_expr(parts[2], params))
                pts = []
                for i in range(n):
                    if 3 + 2 * i + 1 < len(parts):
                        px = eval_macro_expr(parts[3 + 2 * i], params)
                        py = eval_macro_expr(parts[4 + 2 * i], params)
                        pts.append((px, py))
                if len(pts) >= 3:
                    poly = Polygon(pts)
                    if exposure == 1:
                        shapes.append(poly)

            elif p_code == 21:  # Center line / rectangle
                exposure = int(eval_macro_expr(parts[1], params)) if len(parts) > 1 else 1
                w = eval_macro_expr(parts[2], params)
                h = eval_macro_expr(parts[3], params)
                cx = eval_macro_expr(parts[4], params)
                cy = eval_macro_expr(parts[5], params)
                rect_geom = box(cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
                if exposure == 1:
                    shapes.append(rect_geom)

        return unary_union(shapes) if shapes else None

    def parse(self):
        """Parse RS-274X Gerber file into Shapely geometry union and extract raw paths."""
        with open(self.filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        token_pattern = re.compile(r"%([^%]+)%|([^%*]+)\*")
        tokens = token_pattern.findall(content)

        re_fs = re.compile(r"FSLA(?:[A-Z]*)X(\d)(\d)Y(\d)(\d)")
        re_add = re.compile(r"ADD(\d+)([A-Za-z0-9_]+)(?:,(.*))?")
        re_x = re.compile(r"X([\+\-]?[0-9]+)")
        re_y = re.compile(r"Y([\+\-]?[0-9]+)")
        re_i = re.compile(r"I([\+\-]?[0-9]+)")
        re_j = re.compile(r"J([\+\-]?[0-9]+)")
        re_d = re.compile(r"D([0-9]+)")
        re_g = re.compile(r"G([0-9]+)")

        # 1. Header Pass: Format specification, units, apertures, macros
        for ext, norm in tokens:
            if not ext:
                continue
            for sub in ext.split("*"):
                sub = sub.strip()
                if not sub:
                    continue
                if sub.startswith("FS"):
                    m_fs = re_fs.search(sub)
                    if m_fs:
                        self.scale_x = 10.0 ** int(m_fs.group(2))
                        self.scale_y = 10.0 ** int(m_fs.group(4))
                elif sub == "MOIN":
                    self.unit_scale = 25.4
                elif sub == "MOMM":
                    self.unit_scale = 1.0
                elif sub.startswith("AM"):
                    parts = ext.split("*", 1)
                    macro_name = parts[0][2:].strip()
                    self.macros[macro_name] = parts[1]
                elif sub.startswith("ADD"):
                    m_add = re_add.match(sub)
                    if m_add:
                        d_code = int(m_add.group(1))
                        ap_type = m_add.group(2)
                        ap_params = m_add.group(3) or ""

                        if ap_type == "C":
                            dia = float(ap_params.split("X")[0]) * self.unit_scale
                            self.apertures[d_code] = ("C", dia)
                        elif ap_type == "R":
                            p_parts = ap_params.split("X")
                            w = float(p_parts[0]) * self.unit_scale
                            h = float(p_parts[1]) * self.unit_scale
                            self.apertures[d_code] = ("R", (w, h))
                        elif ap_type == "O":
                            p_parts = ap_params.split("X")
                            w = float(p_parts[0]) * self.unit_scale
                            h = float(p_parts[1]) * self.unit_scale
                            if w >= h:
                                ob_geom = LineString([(-(w - h) / 2.0, 0), ((w - h) / 2.0, 0)]).buffer(h / 2.0)
                            else:
                                ob_geom = LineString([(0, -(h - w) / 2.0), (0, (h - w) / 2.0)]).buffer(w / 2.0)
                            self.apertures[d_code] = ("O", ob_geom)
                        elif ap_type in self.macros:
                            macro_geom = self._parse_macro_shape(self.macros[ap_type], ap_params)
                            if self.unit_scale != 1.0 and macro_geom:
                                macro_geom = shapely.affinity.scale(
                                    macro_geom, xfact=self.unit_scale, yfact=self.unit_scale, origin=(0, 0)
                                )
                            self.apertures[d_code] = ("MACRO", macro_geom)

        # 2. Command Pass: Strokes, flashes, polygon regions, polarity layers
        layers = [{"polarity": "D", "shapes": []}]
        cur_x, cur_y = 0.0, 0.0
        cur_aper = None
        g_mode = 1  # 1: Linear, 2: CW arc, 3: CCW arc
        in_region = False
        cur_contour = []
        cur_stroke_path = []

        all_coords_x = []
        all_coords_y = []

        for ext, norm in tokens:
            if ext:
                for sub in ext.split("*"):
                    sub = sub.strip()
                    if sub == "LPD":
                        if layers[-1]["polarity"] != "D":
                            layers.append({"polarity": "D", "shapes": []})
                    elif sub == "LPC":
                        if layers[-1]["polarity"] != "C":
                            layers.append({"polarity": "C", "shapes": []})
                continue

            cmd = norm.strip()
            if not cmd or cmd.upper().startswith("G04"):
                continue

            g_matches = re_g.findall(cmd)
            for gm in g_matches:
                g_val = int(gm)
                if g_val in (1, 2, 3):
                    g_mode = g_val
                elif g_val == 36:
                    in_region = True
                    cur_contour = [(cur_x, cur_y)]
                elif g_val == 37:
                    in_region = False
                    if len(cur_contour) >= 3:
                        poly = Polygon(cur_contour)
                        poly = clean_geometry(poly)
                        if poly:
                            layers[-1]["shapes"].append(poly)
                    cur_contour = []

            m_aper = re.search(r"D([1-9][0-9]+)\b", cmd)
            if m_aper:
                cur_aper = int(m_aper.group(1))

            mx = re_x.search(cmd)
            my = re_y.search(cmd)
            mi = re_i.search(cmd)
            mj = re_j.search(cmd)
            md = re_d.search(cmd)

            new_x = cur_x
            new_y = cur_y
            if mx:
                new_x = (float(mx.group(1)) / self.scale_x) * self.unit_scale
                all_coords_x.append(new_x)
            if my:
                new_y = (float(my.group(1)) / self.scale_y) * self.unit_scale
                all_coords_y.append(new_y)

            i_val = (float(mi.group(1)) / self.scale_x) * self.unit_scale if mi else 0.0
            j_val = (float(mj.group(1)) / self.scale_y) * self.unit_scale if mj else 0.0

            d_val = int(md.group(1)) if md else (1 if (mx or my) and not m_aper else None)

            if d_val is not None:
                if d_val == 2:  # Move (pen up)
                    if cur_stroke_path and len(cur_stroke_path) >= 2:
                        self.raw_paths.append(cur_stroke_path)
                    cur_stroke_path = [(new_x, new_y)]
                    cur_x, cur_y = new_x, new_y
                    if in_region:
                        if len(cur_contour) >= 3:
                            poly = Polygon(cur_contour)
                            poly = clean_geometry(poly)
                            if poly:
                                layers[-1]["shapes"].append(poly)
                        cur_contour = [(cur_x, cur_y)]

                elif d_val == 1:  # Interpolate (pen down)
                    if not cur_stroke_path:
                        cur_stroke_path = [(cur_x, cur_y)]

                    if in_region:
                        if g_mode in (2, 3):
                            arc_pts = arc_interpolate(cur_x, cur_y, new_x, new_y, i_val, j_val, is_cw=(g_mode == 2))
                            cur_contour.extend(arc_pts[1:])
                            cur_stroke_path.extend(arc_pts[1:])
                        else:
                            cur_contour.append((new_x, new_y))
                            cur_stroke_path.append((new_x, new_y))
                    else:
                        ap = self.apertures.get(cur_aper)
                        if ap:
                            ap_type, ap_val = ap
                            if g_mode in (2, 3):
                                arc_pts = arc_interpolate(cur_x, cur_y, new_x, new_y, i_val, j_val, is_cw=(g_mode == 2))
                                cur_stroke_path.extend(arc_pts[1:])
                                if ap_type == "C":
                                    stroke = LineString(arc_pts).buffer(ap_val / 2.0)
                                    layers[-1]["shapes"].append(stroke)
                            else:
                                cur_stroke_path.append((new_x, new_y))
                                if ap_type == "C":
                                    stroke = LineString([(cur_x, cur_y), (new_x, new_y)]).buffer(ap_val / 2.0)
                                    layers[-1]["shapes"].append(stroke)

                    cur_x, cur_y = new_x, new_y

                elif d_val == 3:  # Flash aperture
                    cur_x, cur_y = new_x, new_y
                    ap = self.apertures.get(cur_aper)
                    if ap:
                        ap_type, ap_val = ap
                        flash_geom = None
                        if ap_type == "C":
                            flash_geom = Point(cur_x, cur_y).buffer(ap_val / 2.0)
                        elif ap_type == "R":
                            w, h = ap_val
                            flash_geom = box(cur_x - w / 2.0, cur_y - h / 2.0, cur_x + w / 2.0, cur_y + h / 2.0)
                        elif ap_type in ("O", "MACRO") and ap_val is not None:
                            flash_geom = shapely.affinity.translate(ap_val, cur_x, cur_y)

                        if flash_geom:
                            layers[-1]["shapes"].append(flash_geom)

        if cur_stroke_path and len(cur_stroke_path) >= 2:
            self.raw_paths.append(cur_stroke_path)

        copper_geom = None
        for layer in layers:
            shapes = layer["shapes"]
            if not shapes:
                continue
            merged = unary_union(shapes)
            merged = clean_geometry(merged)
            if not merged:
                continue

            if layer["polarity"] == "D":
                if copper_geom is None:
                    copper_geom = merged
                else:
                    copper_geom = copper_geom.union(merged)
            elif layer["polarity"] == "C":
                if copper_geom is not None:
                    copper_geom = copper_geom.difference(merged)

            copper_geom = clean_geometry(copper_geom)

        self.copper = copper_geom

        # Record bounds: prefer centerline path + arc coordinates, fallback to copper bounds
        for stroke in self.raw_paths:
            for px, py in stroke:
                all_coords_x.append(px)
                all_coords_y.append(py)
        if all_coords_x and all_coords_y:
            self.raw_bounds = (min(all_coords_x), min(all_coords_y), max(all_coords_x), max(all_coords_y))
        elif self.copper and not self.copper.is_empty:
            self.raw_bounds = self.copper.bounds

        return self.copper


# -----------------------------------------------------------------------------
# Excellon Drill Parser
# -----------------------------------------------------------------------------

class ExcellonParser:
    def __init__(self, filepath):
        self.filepath = filepath
        self.tools = {}        # {tool_id: dia_mm}
        self.holes = []        # [(tool_id, x, y)]
        self.slots = []        # [(tool_id, x1, y1, x2, y2)]
        self.unit_scale = 1.0  # mm default
        self.dec_places = 3    # fallback if implicit decimals encountered
        self.raw_bounds = None

    def parse(self):
        """Parse Excellon drill file."""
        with open(self.filepath, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()

        in_header = True
        zero_mode = "TZ"
        int_places = 3
        raw_tools = {}
        cur_tool = None
        cur_x = 0.0
        cur_y = 0.0
        absolute_mode = True
        is_slot = False
        slot_start = None

        all_x = []
        all_y = []

        def parse_coord(val_str):
            if "." in val_str:
                return float(val_str)
            if zero_mode == "LZ":
                sign = -1.0 if val_str.startswith("-") else 1.0
                digits = val_str.lstrip("+-")
                target_len = int_places + self.dec_places
                if len(digits) < target_len:
                    digits = digits.ljust(target_len, "0")
                return sign * (float(digits) / (10.0 ** self.dec_places))
            return float(val_str) / (10.0 ** self.dec_places)

        def finalize_header_tools():
            for tid, rdia in raw_tools.items():
                self.tools[tid] = rdia * self.unit_scale

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            if line in ("%", "M95"):
                if in_header:
                    finalize_header_tools()
                    in_header = False
                continue

            if in_header:
                if line.startswith(";"):
                    m_ff = re.search(r"FILE_FORMAT=(\d+):(\d+)", line, re.I)
                    if m_ff:
                        int_places = int(m_ff.group(1))
                        self.dec_places = int(m_ff.group(2))
                    continue

                u_line = line.upper()
                if "INCH" in u_line or u_line in ("M72", "G70"):
                    self.unit_scale = 25.4
                    self.dec_places = 4
                    int_places = 2
                elif "METRIC" in u_line or u_line in ("M71", "G71"):
                    self.unit_scale = 1.0

                if re.search(r"\bLZ\b", u_line):
                    zero_mode = "LZ"
                elif re.search(r"\bTZ\b", u_line):
                    zero_mode = "TZ"

                m_fmt = re.search(r"(?:^|,)(\d+)\.(\d+)(?:$|,)", line)
                if m_fmt:
                    int_places = len(m_fmt.group(1))
                    self.dec_places = len(m_fmt.group(2))

                m_t = re.match(r"^T(\d+)[^C\r\n]*C([\d\.]+)", u_line)
                if m_t:
                    t_id = int(m_t.group(1))
                    raw_tools[t_id] = float(m_t.group(2))
                    self.tools[t_id] = float(m_t.group(2)) * self.unit_scale
                    continue

                # Auto-transition out of headerless Excellon files on body opcodes / coords
                if (
                    u_line in ("G90", "G91", "G05", "M15")
                    or re.match(r"^T(\d+)(?:[FS][\d\.]+)*$", u_line)
                    or "X" in u_line
                    or "Y" in u_line
                ):
                    finalize_header_tools()
                    in_header = False
                else:
                    continue

            if line.startswith(";"):
                continue

            u_line = line.upper()
            if u_line == "M71":
                self.unit_scale = 1.0
                continue
            if u_line == "M72":
                self.unit_scale = 25.4
                continue

            # Inline tool definition + selection or tool select with optional F/S modifiers
            m_tdef = re.match(r"^T(\d+)[^C\r\n]*C([\d\.]+)", u_line)
            if m_tdef:
                t_id = int(m_tdef.group(1))
                self.tools[t_id] = float(m_tdef.group(2)) * self.unit_scale
                if t_id > 0:
                    cur_tool = t_id
                continue

            m_sel = re.match(r"^T(\d+)(?:[FSH][\d\.]+)*$", u_line)
            if m_sel:
                t_id = int(m_sel.group(1))
                if t_id > 0:
                    cur_tool = t_id
                continue

            if u_line == "M15":
                is_slot = True
                slot_start = (cur_x, cur_y)
                continue
            if u_line == "M16":
                is_slot = False
                slot_start = None
                continue
            if u_line == "G90":
                absolute_mode = True
                continue
            if u_line == "G91":
                absolute_mode = False
                continue
            if u_line.startswith(("G05", "G90", "G91")) and "X" not in u_line and "Y" not in u_line:
                continue
            if u_line.startswith("M30") or u_line == "M00":
                break

            if "G85" in u_line:
                left, right = u_line.split("G85", 1)
                mx1 = re.search(r"X([\+\-]?[0-9\.]+)", left)
                my1 = re.search(r"Y([\+\-]?[0-9\.]+)", left)
                if absolute_mode:
                    x1 = parse_coord(mx1.group(1)) * self.unit_scale if mx1 else cur_x
                    y1 = parse_coord(my1.group(1)) * self.unit_scale if my1 else cur_y
                else:
                    x1 = cur_x + (parse_coord(mx1.group(1)) * self.unit_scale if mx1 else 0.0)
                    y1 = cur_y + (parse_coord(my1.group(1)) * self.unit_scale if my1 else 0.0)

                mx2 = re.search(r"X([\+\-]?[0-9\.]+)", right)
                my2 = re.search(r"Y([\+\-]?[0-9\.]+)", right)
                if absolute_mode:
                    x2 = parse_coord(mx2.group(1)) * self.unit_scale if mx2 else x1
                    y2 = parse_coord(my2.group(1)) * self.unit_scale if my2 else y1
                else:
                    x2 = x1 + (parse_coord(mx2.group(1)) * self.unit_scale if mx2 else 0.0)
                    y2 = y1 + (parse_coord(my2.group(1)) * self.unit_scale if my2 else 0.0)

                all_x.extend([x1, x2])
                all_y.extend([y1, y2])
                self.slots.append((cur_tool, x1, y1, x2, y2))
                cur_x, cur_y = x2, y2
                continue

            m_inline_t = re.match(r"^T(\d+)", u_line)
            if m_inline_t and ("X" in u_line or "Y" in u_line):
                t_id = int(m_inline_t.group(1))
                if t_id > 0:
                    cur_tool = t_id

            mx = re.search(r"X([\+\-]?[0-9\.]+)", u_line)
            my = re.search(r"Y([\+\-]?[0-9\.]+)", u_line)
            if mx:
                vx = parse_coord(mx.group(1)) * self.unit_scale
                cur_x = vx if absolute_mode else (cur_x + vx)
            if my:
                vy = parse_coord(my.group(1)) * self.unit_scale
                cur_y = vy if absolute_mode else (cur_y + vy)

            if mx or my:
                all_x.append(cur_x)
                all_y.append(cur_y)

                if is_slot and slot_start:
                    self.slots.append((cur_tool, slot_start[0], slot_start[1], cur_x, cur_y))
                    slot_start = (cur_x, cur_y)
                else:
                    if not u_line.startswith("G00"):
                        self.holes.append((cur_tool, cur_x, cur_y))

        if all_x and all_y:
            self.raw_bounds = (min(all_x), min(all_y), max(all_x), max(all_y))

        return {
            "tools": self.tools,
            "holes": self.holes,
            "slots": self.slots,
            "bounds": self.raw_bounds
        }


def is_excellon_txt_file(filepath):
    """Return True if a .txt file begins with an Excellon drill header/tool table."""
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(2048).upper()
        return ("M48" in head or "FMAT" in head) or bool(re.search(r"T0?\d+[^C\r\n]*C[\d\.]+", head))
    except Exception:
        return False


def discover_drill_files(search_dirs, base_dir=None, drills_map=None):
    """Collect all unique Excellon drill file paths from metadata and folder trees."""
    if isinstance(search_dirs, str):
        dirs = [search_dirs]
    else:
        dirs = [d for d in (search_dirs or []) if d]

    ref_dir = base_dir or (dirs[0] if dirs else "")
    found = []
    seen_real = set()

    def _add(fp):
        if not fp or not os.path.isfile(fp):
            return
        fn_l = os.path.basename(fp).lower()
        if "drl_map" in fn_l or "drill_report" in fn_l:
            return
        rp = os.path.realpath(fp)
        if rp not in seen_real:
            seen_real.add(rp)
            found.append(fp)

    if isinstance(drills_map, dict) and ref_dir:
        for _, v in sorted(drills_map.items()):
            if isinstance(v, dict) and v.get("file"):
                _add(os.path.join(ref_dir, v["file"]))
            elif isinstance(v, str) and v:
                _add(os.path.join(ref_dir, v))

    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for fn in sorted(files):
                fn_l = fn.lower()
                if "drl_map" in fn_l or "drill_report" in fn_l:
                    continue
                fp = os.path.join(root, fn)
                if fn_l.endswith((".drl", ".xln", ".exc")):
                    _add(fp)
                elif fn_l.endswith(".txt") and is_excellon_txt_file(fp):
                    _add(fp)
    return found


def parse_drill_features(job_dir, drills_map=None):
    """Parse all Excellon drill files under job_dir into deduped holes, elongated slots, and diameters."""
    drill_files = discover_drill_files(job_dir, base_dir=job_dir, drills_map=drills_map)
    holes = []       # [(x, y, dia)]
    slots = []       # [(x1, y1, x2, y2, dia)]
    unique_dias = set()
    seen_holes = set()
    seen_slots = set()
    all_x = []
    all_y = []

    for df in drill_files:
        try:
            dp = ExcellonParser(df)
            dp.parse()
            for t_dia in dp.tools.values():
                if t_dia and t_dia > 0:
                    unique_dias.add(round(float(t_dia), 3))

            for tid, hx, hy in dp.holes:
                dia = float(dp.tools.get(tid, 0.8) or 0.8)
                unique_dias.add(round(dia, 3))
                hkey = (round(hx, 2), round(hy, 2), round(dia, 3))
                if hkey in seen_holes:
                    continue
                seen_holes.add(hkey)
                holes.append((hx, hy, dia))
                all_x.append(hx)
                all_y.append(hy)

            for tid, sx1, sy1, sx2, sy2 in dp.slots:
                dia = float(dp.tools.get(tid, 0.8) or 0.8)
                unique_dias.add(round(dia, 3))
                length = math.hypot(sx2 - sx1, sy2 - sy1)
                if length <= max(0.05, dia * 0.08):
                    cx, cy = 0.5 * (sx1 + sx2), 0.5 * (sy1 + sy2)
                    hkey = (round(cx, 2), round(cy, 2), round(dia, 3))
                    if hkey not in seen_holes:
                        seen_holes.add(hkey)
                        holes.append((cx, cy, dia))
                        all_x.append(cx)
                        all_y.append(cy)
                else:
                    skey = (round(sx1, 2), round(sy1, 2), round(sx2, 2), round(sy2, 2), round(dia, 3))
                    if skey not in seen_slots:
                        seen_slots.add(skey)
                        slots.append((sx1, sy1, sx2, sy2, dia))
                        all_x.extend((sx1, sx2))
                        all_y.extend((sy1, sy2))
        except Exception:
            pass

    bounds = (min(all_x), min(all_y), max(all_x), max(all_y)) if (all_x and all_y) else None
    return {
        "files": drill_files,
        "holes": holes,
        "slots": slots,
        "diameters": sorted(unique_dias),
        "bounds": bounds,
    }


# -----------------------------------------------------------------------------
# Coordinate Transformer
# -----------------------------------------------------------------------------

def transform_coords(x, y, master_bounds, margin=0.0, mirror_x=False):
    """
    Transform raw Gerber coordinates into CNC workpiece space.
    - If unmirrored (Top Copper, Cutout, Drills): X' = (X - minx) + margin, Y' = (Y - miny) + margin
    - If mirrored (Bottom Copper, Mirrored Drills): X' = (maxx - X) + margin, Y' = (Y - miny) + margin
    This ensures that in both top and bottom views, the PCB lower-left corner is at (0,0).
    """
    minx, miny, maxx, maxy = master_bounds
    if mirror_x:
        tx = (maxx - x) + margin
    else:
        tx = (x - minx) + margin
    ty = (y - miny) + margin
    return tx, ty


def transform_pts_list(pts, master_bounds, margin=0.0, mirror_x=False):
    return [transform_coords(x, y, master_bounds, margin, mirror_x) for x, y in pts]


def transform_shapely_geometry(geom, master_bounds, margin=0.0, mirror_x=False):
    if geom is None or geom.is_empty:
        return geom
    minx, miny, maxx, maxy = master_bounds
    if mirror_x:
        return shapely.affinity.affine_transform(
            geom, [-1.0, 0.0, 0.0, 1.0, maxx + margin, -miny + margin]
        )
    else:
        return shapely.affinity.affine_transform(
            geom, [1.0, 0.0, 0.0, 1.0, -minx + margin, -miny + margin]
        )


# -----------------------------------------------------------------------------
# Isolation Toolpath Generator
# -----------------------------------------------------------------------------

class ToolpathGenerator:
    """Generates copper isolation, full non-copper clearing (hybrid or single-tool), and pocket clearing paths."""

    def __init__(self, copper_geom, master_bounds=None, tool_dia=0.2, passes=1,
                 stepover=0.55, mirror_x=False, zero_origin=True, margin=0.0,
                 edge_engrave_paths=None, clear_copper=True, clear_tool_dia=1.0,
                 clear_stepover=0.55, board_boundary_geom=None, inside_only=False):
        self.copper = copper_geom
        self.master_bounds = master_bounds or copper_geom.bounds
        self.tool_dia = float(tool_dia)
        self.tool_rad = self.tool_dia / 2.0
        self.passes = max(1, int(passes))
        self.stepover = float(stepover)
        self.mirror_x = mirror_x
        self.zero_origin = zero_origin
        self.margin = float(margin)
        self.edge_engrave_paths = edge_engrave_paths or []
        self.clear_copper = bool(clear_copper)
        self.clear_tool_dia = float(clear_tool_dia) if clear_tool_dia is not None else 0.0
        self.clear_stepover = float(clear_stepover) if clear_stepover is not None else 0.55
        self.board_boundary_geom = board_boundary_geom
        self.inside_only = bool(inside_only)
        self.transformed_copper = None
        self.transformed_edge_paths = []
        self.bounds = None

    def _transform_geom(self, geom):
        """Transform a Shapely geometry into normalized output coordinates matching self.bounds."""
        if geom is None or geom.is_empty:
            return None
        minx, miny, maxx, maxy = self.master_bounds
        if self.zero_origin:
            return clean_geometry(transform_shapely_geometry(geom, self.master_bounds, self.margin, self.mirror_x))
        if self.mirror_x:
            geom = shapely.affinity.affine_transform(
                geom, [-1.0, 0.0, 0.0, 1.0, maxx + minx, 0.0]
            )
        return clean_geometry(geom)

    def _extract_rings(self, geom):
        rings = []
        if geom is None or geom.is_empty:
            return rings
        if geom.geom_type == "Polygon":
            rings.append(list(geom.exterior.coords))
            for interior in geom.interiors:
                rings.append(list(interior.coords))
        elif geom.geom_type == "MultiPolygon":
            for poly in geom.geoms:
                rings.append(list(poly.exterior.coords))
                for interior in poly.interiors:
                    rings.append(list(interior.coords))
        elif geom.geom_type == "GeometryCollection":
            for item in geom.geoms:
                rings.extend(self._extract_rings(item))
        return rings

    def _pocket_rings(self, domain, tool_dia, stepover):
        """Fill `domain` (tool-center safe region) with inward concentric offset rings."""
        cur = clean_geometry(domain)
        if cur is None or cur.is_empty:
            return []
        rings = self._extract_rings(cur)
        eff_stepover = max(0.2, min(float(stepover), 0.48))
        step = float(tool_dia) * eff_stepover
        if step <= 1e-6:
            return rings
        b = cur.bounds
        max_span = (max(b[2] - b[0], b[3] - b[1]) + tool_dia) if (b and len(b) == 4) else 500.0
        d = step
        while d <= max_span:
            nxt = clean_geometry(domain.buffer(-d))
            if nxt is None or nxt.is_empty:
                break
            rings.extend(self._extract_rings(nxt))
            d += step
        return rings

    def _prepare_transformed_state(self):
        """Transform copper geometry, bounds, board boundary, and edge paths once."""
        minx, miny, maxx, maxy = self.master_bounds
        geom = self._transform_geom(self.copper)
        if self.zero_origin:
            self.bounds = (self.margin, self.margin, self.margin + (maxx - minx), self.margin + (maxy - miny))
        else:
            self.bounds = geom.bounds if geom else self.master_bounds

        self.transformed_copper = geom
        self.transformed_edge_paths = [
            transform_pts_list(ep, self.master_bounds, self.margin, self.mirror_x)
            for ep in self.edge_engrave_paths
        ]
        board_poly = self._transform_geom(self.board_boundary_geom)
        if (board_poly is None or board_poly.is_empty) and self.bounds and len(self.bounds) == 4:
            bx0, by0, bx1, by1 = self.bounds
            if bx1 > bx0 and by1 > by0:
                board_poly = box(bx0, by0, bx1, by1)
        return geom, board_poly

    def _compute_clearing_rings(self, geom, board_poly, use_bulk=True):
        """Compute raw (bulk_rings, fine_rings) clearing all non-copper or mask pockets."""
        if self.inside_only:
            # Pocket clear strictly inside pad/mask polygons; fall back to smaller inward inset for tiny pads
            safe_domain = clean_geometry(geom.buffer(-self.tool_rad * 0.98))
            fine_rings = self._pocket_rings(safe_domain, self.tool_dia, self.stepover)
            geom_polys = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
            for gp in geom_polys:
                if gp.geom_type != "Polygon" or gp.is_empty or gp.area < 0.01:
                    continue
                if clean_geometry(gp.buffer(-self.tool_rad * 0.98)):
                    continue
                for frac in (0.65, 0.35, 0.15):
                    eroded = clean_geometry(gp.buffer(-self.tool_rad * frac))
                    if eroded and not eroded.is_empty:
                        fine_rings.extend(self._extract_rings(eroded))
                        break
            return [], fine_rings

        has_cu = (geom is not None and not geom.is_empty)
        bulk_rings = []
        bulk_swept = None
        if use_bulk and self.clear_tool_dia > self.tool_dia + 1e-6:
            big_r = self.clear_tool_dia / 2.0
            bulk_base = board_poly.buffer(-big_r * 0.99)
            if has_cu:
                bulk_base = bulk_base.difference(geom.buffer(big_r * 0.99))
            bulk_safe = clean_geometry(bulk_base)
            if bulk_safe and not bulk_safe.is_empty:
                bulk_rings = self._pocket_rings(bulk_safe, self.clear_tool_dia, self.clear_stepover)
                valid_bulk = [r for r in bulk_rings if len(r) >= 2]
                if valid_bulk:
                    bulk_swept = clean_geometry(MultiLineString(valid_bulk).buffer(big_r * 0.99))

        vbit_base = board_poly.buffer(-self.tool_rad * 0.98)
        if has_cu:
            vbit_base = vbit_base.difference(geom.buffer(self.tool_rad * 0.98))
        vbit_safe = clean_geometry(vbit_base)
        if not vbit_safe or vbit_safe.is_empty:
            if not has_cu:
                return bulk_rings, []
            # Extremely narrow board where traces touch edge; fallback to direct trace perimeter isolation
            fine_rings = self._extract_rings(clean_geometry(geom.buffer(self.tool_rad)))
            return bulk_rings, fine_rings

        if bulk_swept and not bulk_swept.is_empty:
            bulk_core = clean_geometry(bulk_swept.buffer(-self.tool_rad * 0.45))
            pocket_zone = clean_geometry(vbit_safe.difference(bulk_core)) if bulk_core else vbit_safe
        else:
            pocket_zone = vbit_safe

        fine_rings = self._pocket_rings(pocket_zone, self.tool_dia, self.stepover)
        return bulk_rings, fine_rings

    def generate(self):
        """Generate single-tool isolation/clearing loops and edge engrave paths."""
        geom, board_poly = self._prepare_transformed_state()
        has_cu = (geom is not None and not geom.is_empty)
        if not has_cu and not (self.clear_copper and not self.inside_only and board_poly is not None and not board_poly.is_empty):
            return [], self.transformed_edge_paths, 0.0

        if self.clear_copper and (board_poly is not None or (self.inside_only and has_cu)):
            _, raw_rings = self._compute_clearing_rings(geom, board_poly, use_bulk=False)
        else:
            raw_rings = []
            if has_cu:
                for pass_idx in range(self.passes):
                    offset = self.tool_rad + pass_idx * (self.tool_dia * self.stepover)
                    iso_geom = clean_geometry(geom.buffer(offset))
                    if iso_geom:
                        raw_rings.extend(self._extract_rings(iso_geom))

        optimized_loops, total_rapid = self._optimize_paths(raw_rings)
        return optimized_loops, self.transformed_edge_paths, total_rapid

    def generate_clearing(self):
        """Generate hybrid bulk-endmill + fine-V-bit copper clearing paths."""
        empty_res = {
            "bulk_loops": [],
            "bulk_rapid": 0.0,
            "fine_loops": [],
            "fine_rapid": 0.0,
            "edge_paths": [],
        }
        geom, board_poly = self._prepare_transformed_state()
        has_cu = (geom is not None and not geom.is_empty)
        if not has_cu and not (self.clear_copper and not self.inside_only and board_poly is not None and not board_poly.is_empty):
            empty_res["edge_paths"] = self.transformed_edge_paths
            return empty_res

        if self.clear_copper and (board_poly is not None or (self.inside_only and has_cu)):
            raw_bulk, raw_fine = self._compute_clearing_rings(geom, board_poly, use_bulk=True)
        else:
            raw_bulk = []
            raw_fine = []
            if has_cu:
                for pass_idx in range(self.passes):
                    offset = self.tool_rad + pass_idx * (self.tool_dia * self.stepover)
                    iso_geom = clean_geometry(geom.buffer(offset))
                    if iso_geom:
                        raw_fine.extend(self._extract_rings(iso_geom))

        bulk_loops, bulk_rapid = self._optimize_paths(raw_bulk)
        fine_loops, fine_rapid = self._optimize_paths(raw_fine)
        return {
            "bulk_loops": bulk_loops,
            "bulk_rapid": bulk_rapid,
            "fine_loops": fine_loops,
            "fine_rapid": fine_rapid,
            "edge_paths": self.transformed_edge_paths,
        }

    def _optimize_paths(self, rings, start_pos=(0.0, 0.0)):
        """Nearest-neighbor ring ordering with bounding-box pruning for large clearing sets."""
        items = []
        for r in rings:
            if len(r) < 3:
                continue
            pts = r[:-1] if r[0] == r[-1] else r
            if len(pts) < 2:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            items.append((pts, min(xs), min(ys), max(xs), max(ys)))

        ordered = []
        cur_x, cur_y = start_pos
        total_rapid = 0.0
        alive = [True] * len(items)
        remaining = len(items)

        while remaining > 0:
            best_idx = -1
            best_dist_sq = float("inf")
            best_v_idx = 0

            for i in range(len(items)):
                if not alive[i]:
                    continue
                pts, rminx, rminy, rmaxx, rmaxy = items[i]
                dx = rminx - cur_x if cur_x < rminx else (cur_x - rmaxx if cur_x > rmaxx else 0.0)
                dy = rminy - cur_y if cur_y < rminy else (cur_y - rmaxy if cur_y > rmaxy else 0.0)
                if dx * dx + dy * dy >= best_dist_sq:
                    continue
                step = max(1, len(pts) // 30)
                for v_idx in range(0, len(pts), step):
                    vx, vy = pts[v_idx]
                    d_sq = (vx - cur_x) ** 2 + (vy - cur_y) ** 2
                    if d_sq < best_dist_sq:
                        best_dist_sq = d_sq
                        best_idx = i
                        best_v_idx = v_idx

            if best_idx < 0:
                break
            pts = items[best_idx][0]
            rot_ring = pts[best_v_idx:] + pts[:best_v_idx] + [pts[best_v_idx]]
            total_rapid += math.sqrt(best_dist_sq)
            ordered.append(rot_ring)
            cur_x, cur_y = rot_ring[-1]
            alive[best_idx] = False
            remaining -= 1

        return ordered, total_rapid


# -----------------------------------------------------------------------------
# G-Code Writers
# -----------------------------------------------------------------------------

class GcodeWriter:
    """Writes standard CNC isolation routing G-code with board edge engraving."""
    def __init__(self, output_path, loops, total_rapid_dist, bounds,
                 tool_dia=0.2, cut_depth=-0.04, safe_z=2.0, travel_z=1.0,
                 feed_rate=120.0, plunge_rate=60.0, spindle_speed=10000,
                 source_filename="", mirrored=False, zeroed=True,
                 edge_engrave_loops=None):
        self.output_path = output_path
        self.loops = loops
        self.total_rapid_dist = total_rapid_dist
        self.bounds = bounds
        self.tool_dia = tool_dia
        self.cut_depth = cut_depth
        self.safe_z = safe_z
        self.feed_rate = feed_rate
        self.plunge_rate = plunge_rate
        self.spindle_speed = spindle_speed
        self.source_filename = source_filename
        self.mirrored = mirrored
        self.zeroed = zeroed
        self.edge_engrave_loops = edge_engrave_loops or []

    def write(self):
        total_cut_dist = sum(
            sum(math.hypot(p2[0] - p1[0], p2[1] - p1[1]) for p1, p2 in zip(loop[:-1], loop[1:]))
            for loop in self.loops
        )
        edge_cut_dist = sum(
            sum(math.hypot(p2[0] - p1[0], p2[1] - p1[1]) for p1, p2 in zip(loop[:-1], loop[1:]))
            for loop in self.edge_engrave_loops
        )
        total_cut_dist += edge_cut_dist

        total_plunges = len(self.loops) + len(self.edge_engrave_loops)
        rapid_rate = 1000.0
        est_time_min = (
            (total_cut_dist / self.feed_rate) +
            (total_plunges * (self.safe_z - self.cut_depth) / self.plunge_rate) +
            (self.total_rapid_dist / rapid_rate) +
            0.1
        )

        minx, miny, maxx, maxy = self.bounds if self.bounds else (0, 0, 0, 0)
        width = maxx - minx
        height = maxy - miny

        lines = [
            "( ========================================================== )",
            "(  Generated by Gerber2GCode - PCB Isolation Router         )",
            f"(  Source File      : {self.source_filename} )",
            f"(  Date             : {time.strftime('%Y-%m-%d %H:%M:%S')} )",
            f"(  Tool Tip Dia     : {self.tool_dia:.3f} mm )",
            f"(  Milling Cut Depth: {self.cut_depth:.4f} mm )",
            f"(  Safe Height (Z)  : {self.safe_z:.2f} mm )",
            f"(  Feed Rate (XY)   : {self.feed_rate:.1f} mm/min )",
            f"(  Plunge Rate (Z)  : {self.plunge_rate:.1f} mm/min )",
            f"(  Spindle Speed    : {self.spindle_speed} RPM )",
            f"(  Mirrored X       : {'YES (Bottom Layer)' if self.mirrored else 'NO (Top Layer)'} )",
            f"(  Zeroed Origin    : {'YES (Workpiece 0,0)' if self.zeroed else 'NO'} )",
            f"(  Edge Engrave     : {'YES (' + str(len(self.edge_engrave_loops)) + ' loops)' if self.edge_engrave_loops else 'NO'} )",
            f"(  Board Dimensions : {width:.2f} mm x {height:.2f} mm )",
            f"(  Est. Machining   : {est_time_min:.1f} min )",
            "( ========================================================== )",
            "",
            "G21          (Units in Millimeters)",
            "G90          (Absolute Coordinates)",
            "G94          (Feed Rate per Minute)",
            "G17          (XY Work Plane Selection)",
            f"G00 Z{self.safe_z:.4f} (Rapid to Safe Z)",
            f"M03 S{self.spindle_speed} (Spindle Start CW)",
            "G04 P2.0     (Dwell 2 seconds for spindle to reach full speed)",
            ""
        ]

        # 1. Isolation Contours
        for idx, loop in enumerate(self.loops, 1):
            if not loop:
                continue
            start_x, start_y = loop[0]
            lines.append(f"( --- Isolation Contour {idx}/{len(self.loops)} --- )")
            lines.append(f"G00 X{start_x:.4f} Y{start_y:.4f}")
            lines.append(f"G01 Z{self.cut_depth:.4f} F{self.plunge_rate:.1f}")

            for pt in loop[1:]:
                lines.append(f"G01 X{pt[0]:.4f} Y{pt[1]:.4f} F{self.feed_rate:.1f}")

            lines.append(f"G00 Z{self.safe_z:.4f}")
            lines.append("")

        # 2. Board Edge Outline Engraving Pass
        if self.edge_engrave_loops:
            lines.extend([
                "( ========================================================== )",
                "(  BOARD EDGE OUTLINE ENGRAVE PASS                           )",
                f"(  Engraving Depth: {self.cut_depth:.4f} mm | Feed: {self.feed_rate:.1f} mm/min )",
                "( ========================================================== )",
                ""
            ])
            for e_idx, e_loop in enumerate(self.edge_engrave_loops, 1):
                if not e_loop:
                    continue
                lines.append(f"( --- Edge Outline Loop {e_idx}/{len(self.edge_engrave_loops)} --- )")
                lines.append(f"G00 X{e_loop[0][0]:.4f} Y{e_loop[0][1]:.4f}")
                lines.append(f"G01 Z{self.cut_depth:.4f} F{self.plunge_rate:.1f}")
                for pt in e_loop[1:]:
                    lines.append(f"G01 X{pt[0]:.4f} Y{pt[1]:.4f} F{self.feed_rate:.1f}")
                lines.append(f"G00 Z{self.safe_z:.4f}")
                lines.append("")

        lines.extend([
            "( --- Milling Completed --- )",
            f"G00 Z{self.safe_z:.4f}",
            "M05          (Spindle Stop)",
            "G00 X0.0000 Y0.0000 (Return to Workpiece Origin)",
            "M02          (End of Program)"
        ])

        with open(self.output_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        return {
            "contours": len(self.loops) + len(self.edge_engrave_loops),
            "cut_dist_mm": total_cut_dist,
            "rapid_dist_mm": self.total_rapid_dist,
            "est_time_min": est_time_min,
            "width_mm": width,
            "height_mm": height
        }


def generate_slot_drill_points(sx1, sy1, sx2, sy2, dia):
    """
    Computes pure vertical plunge drill coordinates along a slot centerline.
    No lateral feed is performed with the drill bit, preventing bit breakage.
    Micro-slots (e.g. EasyEDA rounded/oblong pad artifacts < 0.05 mm) collapse
    to a single centered plunge; longer slots use overlapping peck chain plunges.
    """
    dx = sx2 - sx1
    dy = sy2 - sy1
    length = math.hypot(dx, dy)
    eff_dia = float(dia or 0.8)
    if length <= max(0.05, eff_dia * 0.08):
        return [(0.5 * (sx1 + sx2), 0.5 * (sy1 + sy2))]
    step = max(eff_dia * 0.5, 0.2)
    num_steps = max(1, int(math.ceil(length / step)))
    points = []
    for i in range(num_steps + 1):
        t = i / float(num_steps)
        px = sx1 + t * dx
        py = sy1 + t * dy
        points.append((px, py))
    return points


class DrillGcodeWriter:
    """Writes standard CNC drilling G-code (both single drill bit and multi-tool programs)."""
    def __init__(self, output_path, master_bounds, drill_data=None, tools=None, holes=None, slots=None,
                 drill_depth=-2.0, drill_feed=150.0, safe_z=5.0, tool_change_z=20.0,
                 spindle_speed=10000, mirror_x=False, margin=0.0,
                 source_filename="", single_dia=None):
        self.output_path = output_path
        self.master_bounds = master_bounds
        if drill_data is not None:
            self.tools = dict(drill_data.get("tools", {}))
            self.holes = list(drill_data.get("holes", []))
            self.slots = list(drill_data.get("slots", []))
        else:
            self.tools = dict(tools or {})
            self.holes = list(holes or [])
            self.slots = list(slots or [])
        self.drill_depth = drill_depth
        self.drill_feed = drill_feed
        self.safe_z = safe_z
        self.tool_change_z = tool_change_z
        self.spindle_speed = spindle_speed
        self.mirror_x = mirror_x
        self.margin = margin
        self.source_filename = source_filename
        self.single_dia = single_dia
        self.transformed_by_tool = {}
        self.transformed_holes = []
        self.transformed_slots = []
        self.slot_drill_points = []

    def _sort_holes(self, holes, start_pos=(0.0, 0.0)):
        unvisited = list(holes)
        sorted_holes = []
        cur_x, cur_y = start_pos
        total_rapid = 0.0

        while unvisited:
            best_idx = 0
            best_dist_sq = float("inf")
            for i, (hx, hy) in enumerate(unvisited):
                d_sq = (hx - cur_x) ** 2 + (hy - cur_y) ** 2
                if d_sq < best_dist_sq:
                    best_dist_sq = d_sq
                    best_idx = i
            total_rapid += math.sqrt(best_dist_sq)
            hx, hy = unvisited.pop(best_idx)
            sorted_holes.append((hx, hy))
            cur_x, cur_y = hx, hy

        return sorted_holes, total_rapid

    def write(self):
        minx, miny, maxx, maxy = self.master_bounds
        width = maxx - minx
        height = maxy - miny

        if self.single_dia is not None:
            # Single drill bit mode (NO in-job tool change prompts needed)
            raw_holes = []
            for t_id, raw_x, raw_y in self.holes:
                t_dia = self.tools.get(t_id, self.single_dia)
                if abs(t_dia - self.single_dia) < 1e-4:
                    tx, ty = transform_coords(raw_x, raw_y, self.master_bounds, self.margin, self.mirror_x)
                    raw_holes.append((tx, ty))

            raw_slots = []
            for t_id, x1, y1, x2, y2 in self.slots:
                t_dia = self.tools.get(t_id, self.single_dia)
                if abs(t_dia - self.single_dia) < 1e-4:
                    tx1, ty1 = transform_coords(x1, y1, self.master_bounds, self.margin, self.mirror_x)
                    tx2, ty2 = transform_coords(x2, y2, self.master_bounds, self.margin, self.mirror_x)
                    raw_slots.append((tx1, ty1, tx2, ty2))

            sorted_holes, total_rapid = self._sort_holes(raw_holes, start_pos=(0.0, 0.0))
            self.transformed_holes = sorted_holes
            self.transformed_slots = raw_slots

            total_holes = len(sorted_holes)
            total_slots = len(raw_slots)

            lines = [
                "( ========================================================== )",
                "(  Generated by Gerber2GCode - Single Drill Bit Program      )",
                f"(  Source File      : {self.source_filename} )",
                f"(  Drill Bit Dia    : {self.single_dia:.3f} mm )",
                f"(  Date             : {time.strftime('%Y-%m-%d %H:%M:%S')} )",
                f"(  Total Holes      : {total_holes} )",
                f"(  Total Slots      : {total_slots} )",
                f"(  Drill Depth      : {self.drill_depth:.4f} mm )",
                f"(  Drill Plunge Feed: {self.drill_feed:.1f} mm/min )",
                f"(  Safe Height (Z)  : {self.safe_z:.2f} mm )",
                f"(  Spindle Speed    : {self.spindle_speed} RPM )",
                f"(  Mirrored X       : {'YES (Bottom-Side Drilling)' if self.mirror_x else 'NO (Top-Side Drilling)'} )",
                f"(  Board Dimensions : {width:.2f} mm x {height:.2f} mm )",
                "( ========================================================== )",
                "",
                "G21          (Units in Millimeters)",
                "G90          (Absolute Coordinates)",
                "G94          (Feed Rate per Minute)",
                "G17          (XY Work Plane Selection)",
                f"G00 Z{self.safe_z:.4f} (Rapid to Safe Z)",
                f"M03 S{self.spindle_speed} (Spindle Start CW)",
                "G04 P2.0     (Dwell 2.0s for Spindle Ramp-Up)",
                "",
                f"( --- Drilling {total_holes} holes with Dia {self.single_dia:.3f} mm --- )"
            ]

            cur_pos = (0.0, 0.0)
            for hx, hy in sorted_holes:
                lines.append(f"G00 X{hx:.4f} Y{hy:.4f}")
                lines.append(f"G01 Z{self.drill_depth:.4f} F{self.drill_feed:.1f}")
                lines.append(f"G00 Z{self.safe_z:.4f}")
                cur_pos = (hx, hy)

            slot_pre_drill_pts = []
            if raw_slots:
                lines.append(f"( --- Pre-Drilling Relief Holes for {len(raw_slots)} Slots/Non-Circular Holes --- )")
                lines.append("( NOTE: Pure vertical plunges. Clean slot finish routed with endmill in slot_milling program )")
                for s_idx, (sx1, sy1, sx2, sy2) in enumerate(raw_slots, 1):
                    lines.append(f"( Slot {s_idx} Pre-Drill Plunges )")
                    pts = generate_slot_drill_points(sx1, sy1, sx2, sy2, self.single_dia or 0.8)
                    for px, py in pts:
                        lines.append(f"G00 X{px:.4f} Y{py:.4f}")
                        lines.append(f"G01 Z{self.drill_depth:.4f} F{self.drill_feed:.1f}")
                        lines.append(f"G00 Z{self.safe_z:.4f}")
                        slot_pre_drill_pts.append((px, py))
                        cur_pos = (px, py)
            self.slot_drill_points = slot_pre_drill_pts

            lines.extend([
                "",
                "( --- Drilling Completed --- )",
                f"G00 Z{self.safe_z:.4f}",
                "M05          (Spindle Stop)",
                "G00 X0.0000 Y0.0000 (Return to Workpiece Origin)",
                "M02          (End of Program)"
            ])

            with open(self.output_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            est_time_min = (
                (total_holes * 2.0 * (self.safe_z - self.drill_depth) / self.drill_feed) +
                (total_rapid / 1000.0) +
                0.2
            )

            return {
                "total_holes": total_holes,
                "total_slots": total_slots,
                "rapid_dist_mm": total_rapid,
                "est_time_min": est_time_min
            }

        else:
            # Multi-tool mode with M00 tool change prompts
            self.transformed_by_tool = {}
            for t_id in self.tools:
                self.transformed_by_tool[t_id] = {"holes": [], "slots": []}

            for t_id, raw_x, raw_y in self.holes:
                tx, ty = transform_coords(raw_x, raw_y, self.master_bounds, self.margin, self.mirror_x)
                if t_id not in self.transformed_by_tool:
                    self.transformed_by_tool[t_id] = {"holes": [], "slots": []}
                self.transformed_by_tool[t_id]["holes"].append((tx, ty))

            for t_id, x1, y1, x2, y2 in self.slots:
                tx1, ty1 = transform_coords(x1, y1, self.master_bounds, self.margin, self.mirror_x)
                tx2, ty2 = transform_coords(x2, y2, self.master_bounds, self.margin, self.mirror_x)
                if t_id not in self.transformed_by_tool:
                    self.transformed_by_tool[t_id] = {"holes": [], "slots": []}
                self.transformed_by_tool[t_id]["slots"].append((tx1, ty1, tx2, ty2))

            total_holes = sum(len(d["holes"]) for d in self.transformed_by_tool.values())
            total_slots = sum(len(d["slots"]) for d in self.transformed_by_tool.values())
            total_rapid_dist = 0.0

            lines = [
                "( ========================================================== )",
                "(  Generated by Gerber2GCode - Multi-Tool Drilling Program   )",
                f"(  Source File      : {self.source_filename} )",
                f"(  Date             : {time.strftime('%Y-%m-%d %H:%M:%S')} )",
                f"(  Drill Depth      : {self.drill_depth:.4f} mm )",
                f"(  Drill Plunge Feed: {self.drill_feed:.1f} mm/min )",
                f"(  Safe Height (Z)  : {self.safe_z:.2f} mm )",
                f"(  Tool Change Z    : {self.tool_change_z:.2f} mm )",
                f"(  Spindle Speed    : {self.spindle_speed} RPM )",
                f"(  Mirrored X       : {'YES (Bottom-Side Drilling)' if self.mirror_x else 'NO (Top-Side Drilling)'} )",
                f"(  Board Dimensions : {width:.2f} mm x {height:.2f} mm )",
                f"(  Total Holes      : {total_holes} )",
                f"(  Total Slots      : {total_slots} )",
                "(  Tool Table:                                               )"
            ]

            for t_id in sorted(self.tools.keys()):
                dia = self.tools[t_id]
                h_cnt = len(self.transformed_by_tool.get(t_id, {}).get("holes", []))
                s_cnt = len(self.transformed_by_tool.get(t_id, {}).get("slots", []))
                lines.append(f"(    T{t_id:02d}: Dia {dia:6.3f} mm -> {h_cnt} holes, {s_cnt} slots )")

            lines.extend([
                "( ========================================================== )",
                "",
                "G21          (Units in Millimeters)",
                "G90          (Absolute Coordinates)",
                "G94          (Feed Rate per Minute)",
                "G17          (XY Work Plane Selection)",
                f"G00 Z{self.safe_z:.4f} (Rapid to Safe Z)",
                ""
            ])

            cur_pos = (0.0, 0.0)
            for t_id in sorted(self.tools.keys()):
                tool_data = self.transformed_by_tool.get(t_id, {})
                t_holes = tool_data.get("holes", [])
                t_slots = tool_data.get("slots", [])
                if not t_holes and not t_slots:
                    continue

                dia = self.tools[t_id]
                lines.extend([
                    f"( ------------------------------------------------------------- )",
                    f"(  TOOL CHANGE: T{t_id} - Diameter: {dia:.3f} mm ({len(t_holes)} holes)  )",
                    f"( ------------------------------------------------------------- )",
                    "M05          (Spindle Stop for Tool Change)",
                    f"G00 Z{self.tool_change_z:.4f} (Retract to Tool Change Height)",
                    f"M00 (MSG, Insert Drill Bit T{t_id} Dia {dia:.3f}mm, Zero Z, Resume)",
                    f"M03 S{self.spindle_speed} (Spindle Start CW)",
                    "G04 P2.0     (Dwell 2.0s for Spindle Ramp-Up)",
                    ""
                ])

                sorted_holes, rapid = self._sort_holes(t_holes, start_pos=cur_pos)
                total_rapid_dist += rapid

                for hx, hy in sorted_holes:
                    lines.append(f"G00 X{hx:.4f} Y{hy:.4f}")
                    lines.append(f"G01 Z{self.drill_depth:.4f} F{self.drill_feed:.1f}")
                    lines.append(f"G00 Z{self.safe_z:.4f}")
                    cur_pos = (hx, hy)

                if t_slots:
                    lines.append(f"( --- Pre-Drilling Relief Holes for {len(t_slots)} Slots with Dia {dia:.3f} mm --- )")
                    for s_idx, (sx1, sy1, sx2, sy2) in enumerate(t_slots, 1):
                        lines.append(f"( Slot {s_idx} Pre-Drill Plunges )")
                        pts = generate_slot_drill_points(sx1, sy1, sx2, sy2, dia)
                        for px, py in pts:
                            lines.append(f"G00 X{px:.4f} Y{py:.4f}")
                            lines.append(f"G01 Z{self.drill_depth:.4f} F{self.drill_feed:.1f}")
                            lines.append(f"G00 Z{self.safe_z:.4f}")
                            cur_pos = (px, py)

                lines.append("")

            lines.extend([
                "( --- Drilling Completed --- )",
                f"G00 Z{self.tool_change_z:.4f}",
                "M05          (Spindle Stop)",
                "G00 X0.0000 Y0.0000 (Return to Workpiece Origin)",
                "M02          (End of Program)"
            ])

            with open(self.output_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            est_time_min = (
                (total_holes * 2.0 * (self.safe_z - self.drill_depth) / self.drill_feed) +
                (total_rapid_dist / 1000.0) +
                (len([t for t in self.tools if self.transformed_by_tool.get(t, {}).get("holes")]) * 0.5)
            )

            return {
                "total_holes": total_holes,
                "total_slots": total_slots,
                "rapid_dist_mm": total_rapid_dist,
                "est_time_min": est_time_min
            }


class SlotMillingGcodeWriter:
    """
    Writes G-code for milling non-circular holes (slots) cleanly using an endmill/milling bit.
    Drill bits must only plunge vertically; this writer provides the subsequent milling operation with an
    endmill that can safely handle lateral cutting and multi-pass stepdown along the slot.
    """
    def __init__(self, output_path, master_bounds, slots, slot_dia=None,
                 tool_dia=None, cut_depth=-2.0, feed_rate=200.0, plunge_rate=80.0,
                 passes=2, safe_z=5.0, spindle_speed=10000, mirror_x=False, margin=0.0,
                 source_filename=""):
        self.output_path = output_path
        self.master_bounds = master_bounds
        self.slots = slots
        self.slot_dia = slot_dia
        self.tool_dia = tool_dia if tool_dia is not None else (slot_dia or 1.0)
        self.cut_depth = cut_depth
        self.feed_rate = feed_rate
        self.plunge_rate = plunge_rate
        self.passes = max(1, int(passes))
        self.safe_z = safe_z
        self.spindle_speed = spindle_speed
        self.mirror_x = mirror_x
        self.margin = margin
        self.source_filename = source_filename
        self.transformed_slots = []

    def write(self):
        minx, miny, maxx, maxy = self.master_bounds
        width = maxx - minx
        height = maxy - miny

        raw_slots = []
        for s in self.slots:
            if len(s) == 5:
                if isinstance(s[0], int) and isinstance(s[1], (float, int)):
                    _, x1, y1, x2, y2 = s
                    s_dia = self.slot_dia or 0.8
                else:
                    x1, y1, x2, y2, s_dia = s
            elif len(s) == 4:
                x1, y1, x2, y2 = s
                s_dia = self.slot_dia or 0.8
            else:
                continue
            tx1, ty1 = transform_coords(x1, y1, self.master_bounds, self.margin, self.mirror_x)
            tx2, ty2 = transform_coords(x2, y2, self.master_bounds, self.margin, self.mirror_x)
            raw_slots.append((tx1, ty1, tx2, ty2, s_dia))

        self.transformed_slots = raw_slots
        total_slots = len(raw_slots)

        step_z = abs(self.cut_depth) / float(self.passes)
        depths = [-step_z * p for p in range(1, self.passes + 1)]

        lines = [
            "( ========================================================== )",
            "(  Generated by Gerber2GCode - Clean Slot Milling Program    )",
            f"(  Source File      : {self.source_filename} )",
            f"(  Target Slot Dia  : {self.slot_dia:.3f} mm )" if self.slot_dia else "(  Target Slots     : Multi-size )",
            f"(  Milling Tool Dia : {self.tool_dia:.3f} mm (Endmill) )",
            f"(  Date             : {time.strftime('%Y-%m-%d %H:%M:%S')} )",
            f"(  Total Slots      : {total_slots} )",
            f"(  Milling Depth    : {self.cut_depth:.4f} mm )",
            f"(  Passes (Stepdown): {self.passes} (Step: {step_z:.4f} mm) )",
            f"(  Milling Feed Rate: {self.feed_rate:.1f} mm/min )",
            f"(  Plunge Feed Rate : {self.plunge_rate:.1f} mm/min )",
            f"(  Safe Height (Z)  : {self.safe_z:.2f} mm )",
            f"(  Spindle Speed    : {self.spindle_speed} RPM )",
            f"(  Mirrored X       : {'YES (Bottom-Side Milling)' if self.mirror_x else 'NO (Top-Side Milling)'} )",
            f"(  Board Dimensions : {width:.2f} mm x {height:.2f} mm )",
            "( ========================================================== )",
            "",
            "G21          (Units in Millimeters)",
            "G90          (Absolute Coordinates)",
            "G94          (Feed Rate per Minute)",
            "G17          (XY Work Plane Selection)",
            f"G00 Z{self.safe_z:.4f} (Rapid to Safe Z)",
            f"M03 S{self.spindle_speed} (Spindle Start CW)",
            "G04 P2.0     (Dwell 2.0s for Spindle Ramp-Up)",
            ""
        ]

        total_cut_dist = 0.0
        total_rapid = 0.0
        cur_pos = (0.0, 0.0)

        for s_idx, (sx1, sy1, sx2, sy2, s_dia) in enumerate(raw_slots, 1):
            s_len = math.hypot(sx2 - sx1, sy2 - sy1)
            lines.append(f"( --- Slot {s_idx}/{total_slots}: Length={s_len:.3f}mm, Width={s_dia:.3f}mm --- )")
            total_rapid += math.hypot(sx1 - cur_pos[0], sy1 - cur_pos[1])
            lines.append(f"G00 X{sx1:.4f} Y{sy1:.4f}")

            for p_idx, z in enumerate(depths, 1):
                lines.append(f"G01 Z{z:.4f} F{self.plunge_rate:.1f}  (Pass {p_idx}/{self.passes})")
                lines.append(f"G01 X{sx2:.4f} Y{sy2:.4f} F{self.feed_rate:.1f}")
                lines.append(f"G01 X{sx1:.4f} Y{sy1:.4f} F{self.feed_rate:.1f}  (Clean return pass)")
                total_cut_dist += 2.0 * s_len

            lines.append(f"G00 Z{self.safe_z:.4f}")
            cur_pos = (sx1, sy1)

        lines.extend([
            "",
            "( --- Slot Milling Completed --- )",
            f"G00 Z{self.safe_z:.4f}",
            "M05          (Spindle Stop)",
            "G00 X0.0000 Y0.0000 (Return to Workpiece Origin)",
            "M02          (End of Program)"
        ])

        with open(self.output_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        est_time_min = (total_cut_dist / self.feed_rate) + (total_slots * self.passes * 2.0 * (self.safe_z - self.cut_depth) / self.plunge_rate) + (total_rapid / 1000.0) + 0.2
        return {
            "total_slots": total_slots,
            "cut_dist_mm": total_cut_dist,
            "est_time_min": est_time_min
        }


class CutoutGcodeWriter:
    """Writes multi-pass board cutout contour G-code."""
    def __init__(self, output_path, edge_paths, master_bounds,
                 cutout_depth=-2.0, passes=3, feed_rate=150.0, plunge_rate=60.0,
                 safe_z=2.0, spindle_speed=10000, tool_dia=1.0,
                 mirror_x=False, margin=0.0, source_filename=""):
        self.output_path = output_path
        self.edge_paths = edge_paths
        self.master_bounds = master_bounds
        self.cutout_depth = cutout_depth
        self.passes = max(1, passes)
        self.feed_rate = feed_rate
        self.plunge_rate = plunge_rate
        self.safe_z = safe_z
        self.spindle_speed = spindle_speed
        self.tool_dia = tool_dia
        self.mirror_x = mirror_x
        self.margin = margin
        self.source_filename = source_filename
        self.transformed_paths = []

    def write(self):
        self.transformed_paths = [
            transform_pts_list(ep, self.master_bounds, self.margin, self.mirror_x)
            for ep in self.edge_paths
        ]

        total_cut_dist = 0.0
        depth_step = self.cutout_depth / self.passes

        lines = [
            "( ========================================================== )",
            "(  Generated by Gerber2GCode - Board Cutout Router          )",
            f"(  Source File      : {self.source_filename} )",
            f"(  Date             : {time.strftime('%Y-%m-%d %H:%M:%S')} )",
            f"(  Cutout Depth     : {self.cutout_depth:.4f} mm )",
            f"(  Number of Passes : {self.passes} (Step: {depth_step:.4f} mm) )",
            f"(  Tool Tip Dia     : {self.tool_dia:.3f} mm )",
            f"(  XY Feed Rate     : {self.feed_rate:.1f} mm/min )",
            f"(  Plunge Feed Rate : {self.plunge_rate:.1f} mm/min )",
            f"(  Safe Height (Z)  : {self.safe_z:.2f} mm )",
            f"(  Mirrored X       : {'YES (Mirrored Cutout)' if self.mirror_x else 'NO (Top-Side Cutout)'} )",
            "( ========================================================== )",
            "",
            "G21          (Units in Millimeters)",
            "G90          (Absolute Coordinates)",
            "G94          (Feed Rate per Minute)",
            "G17          (XY Work Plane Selection)",
            f"G00 Z{self.safe_z:.4f} (Rapid to Safe Z)",
            f"M03 S{self.spindle_speed} (Spindle Start CW)",
            "G04 P2.0     (Dwell 2 seconds for spindle ramp-up)",
            ""
        ]

        for p_idx, path in enumerate(self.transformed_paths, 1):
            if len(path) < 2:
                continue
            start_x, start_y = path[0]
            lines.append(f"G00 X{start_x:.4f} Y{start_y:.4f}")

            for pass_no in range(1, self.passes + 1):
                cur_z = depth_step * pass_no
                lines.append(f"( --- Pass {pass_no}/{self.passes} at Z={cur_z:.4f} --- )")
                lines.append(f"G01 Z{cur_z:.4f} F{self.plunge_rate:.1f}")
                for pt in path[1:]:
                    lines.append(f"G01 X{pt[0]:.4f} Y{pt[1]:.4f} F{self.feed_rate:.1f}")
                total_cut_dist += sum(
                    math.hypot(p2[0] - p1[0], p2[1] - p1[1]) for p1, p2 in zip(path[:-1], path[1:])
                )

            lines.append(f"G00 Z{self.safe_z:.4f}")
            lines.append("")

        lines.extend([
            "( --- Cutout Completed --- )",
            f"G00 Z{self.safe_z:.4f}",
            "M05          (Spindle Stop)",
            "G00 X0.0000 Y0.0000 (Return to Workpiece Origin)",
            "M02          (End of Program)"
        ])

        with open(self.output_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        est_time_min = (total_cut_dist / self.feed_rate) + (self.passes * 0.1)
        return {
            "cut_dist_mm": total_cut_dist,
            "est_time_min": est_time_min
        }


# -----------------------------------------------------------------------------
# SVG Preview Generator
# -----------------------------------------------------------------------------

def export_svg_preview(svg_path, master_bounds, margin=0.0, title="",
                       copper_geom=None, milling_loops=None, edge_loops=None,
                       holes=None, slots=None, mirrored=False,
                       clearing_loops=None, clearing_tool_dia=1.0):
    """Generate high-contrast visual SVG diagram for every G-code file."""
    minx, miny, maxx, maxy = master_bounds
    width = maxx - minx
    height = maxy - miny

    vb_pad = max(8.0, margin + 6.0)
    vb_x = -vb_pad
    vb_y = -height - vb_pad
    vb_w = width + 2 * vb_pad
    vb_h = height + 2 * vb_pad

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb_x:.2f} {vb_y:.2f} {vb_w:.2f} {vb_h:.2f}" width="1100" height="{1100 * vb_h / vb_w:.1f}" style="background:#090d16; font-family: monospace;">',
        '  <defs>',
        '    <pattern id="grid" width="10" height="10" patternUnits="userSpaceOnUse">',
        '      <path d="M 10 0 L 0 0 0 10" fill="none" stroke="#172033" stroke-width="0.25"/>',
        '    </pattern>',
        '  </defs>',
        f'  <rect x="{vb_x:.2f}" y="{vb_y:.2f}" width="{vb_w:.2f}" height="{vb_h:.2f}" fill="url(#grid)" />'
    ]

    bx = margin
    by = margin
    svg.append(f'  <rect x="{bx:.2f}" y="{-by - height:.2f}" width="{width:.2f}" height="{height:.2f}" fill="#102a20" stroke="#059669" stroke-width="0.3" rx="0.5" />')

    def poly_to_svg_path(poly):
        paths = []
        ext_d = "M " + " L ".join(f"{x:.3f},{-y:.3f}" for x, y in poly.exterior.coords) + " Z"
        paths.append(ext_d)
        for inter in poly.interiors:
            int_d = "M " + " L ".join(f"{x:.3f},{-y:.3f}" for x, y in inter.coords) + " Z"
            paths.append(int_d)
        return " ".join(paths)

    if copper_geom:
        if copper_geom.geom_type == "Polygon":
            d_str = poly_to_svg_path(copper_geom)
            svg.append(f'  <path d="{d_str}" fill="#d97706" fill-rule="evenodd" opacity="0.88" />')
        elif copper_geom.geom_type == "MultiPolygon":
            for p in copper_geom.geoms:
                d_str = poly_to_svg_path(p)
                svg.append(f'  <path d="{d_str}" fill="#d97706" fill-rule="evenodd" opacity="0.88" />')

    # Bulk Copper Clearing Toolpaths
    if clearing_loops:
        for loop in clearing_loops:
            if len(loop) < 2:
                continue
            d = "M " + " L ".join(f"{x:.3f},{-y:.3f}" for x, y in loop)
            svg.append(f'  <path d="{d}" fill="none" stroke="#c084fc" stroke-width="{clearing_tool_dia:.2f}" stroke-linecap="round" stroke-linejoin="round" opacity="0.28" />')
            svg.append(f'  <path d="{d}" fill="none" stroke="#e879f9" stroke-width="0.22" opacity="0.75" />')

    # Isolation Toolpaths
    if milling_loops:
        for loop in milling_loops:
            if len(loop) < 2:
                continue
            d = "M " + " L ".join(f"{x:.3f},{-y:.3f}" for x, y in loop)
            svg.append(f'  <path d="{d}" fill="none" stroke="#22d3ee" stroke-width="0.25" opacity="0.9" />')
            svg.append(f'  <circle cx="{loop[0][0]:.3f}" cy="{-loop[0][1]:.3f}" r="0.25" fill="#ef4444" />')

    # Board Edge Cut Engraving / Cutout Paths
    if edge_loops:
        for el in edge_loops:
            if len(el) < 2:
                continue
            d = "M " + " L ".join(f"{x:.3f},{-y:.3f}" for x, y in el)
            svg.append(f'  <path d="{d}" fill="none" stroke="#facc15" stroke-width="0.4" stroke-dasharray="2,1" opacity="0.95" />')
            svg.append(f'  <circle cx="{el[0][0]:.3f}" cy="{-el[0][1]:.3f}" r="0.3" fill="#facc15" />')

    # Non-Circular Holes / Slots
    if slots:
        for s in slots:
            if len(s) == 5:
                sx1, sy1, sx2, sy2, s_dia = s
            else:
                sx1, sy1, sx2, sy2 = s[:4]
                s_dia = 0.8
            # Outer slot capsule
            svg.append(f'  <line x1="{sx1:.3f}" y1="{-sy1:.3f}" x2="{sx2:.3f}" y2="{-sy2:.3f}" stroke="#ec4899" stroke-width="{s_dia:.3f}" stroke-linecap="round" opacity="0.85" />')
            # Centerline milling toolpath
            svg.append(f'  <line x1="{sx1:.3f}" y1="{-sy1:.3f}" x2="{sx2:.3f}" y2="{-sy2:.3f}" stroke="#38bdf8" stroke-width="0.25" stroke-linecap="round" />')
            svg.append(f'  <circle cx="{sx1:.3f}" cy="{-sy1:.3f}" r="0.15" fill="#ffffff" />')
            svg.append(f'  <circle cx="{sx2:.3f}" cy="{-sy2:.3f}" r="0.15" fill="#ffffff" />')

    # Drill Holes
    if holes:
        for hx, hy, dia in holes:
            svg.append(f'  <circle cx="{hx:.3f}" cy="{-hy:.3f}" r="{dia/2.0:.3f}" fill="#38bdf8" stroke="#ffffff" stroke-width="0.1" />')
            svg.append(f'  <circle cx="{hx:.3f}" cy="{-hy:.3f}" r="0.12" fill="#090d16" />')

    # Workpiece Origin (0, 0) - placed directly at bottom-left corner
    svg.append('  <circle cx="0" cy="0" r="1.2" fill="none" stroke="#22c55e" stroke-width="0.35" />')
    svg.append('  <line x1="-4" y1="0" x2="4" y2="0" stroke="#22c55e" stroke-width="0.25" />')
    svg.append('  <line x1="0" y1="-4" x2="0" y2="4" stroke="#22c55e" stroke-width="0.25" />')
    svg.append('  <text x="1.5" y="4.5" fill="#22c55e" font-size="2.4" font-weight="bold">(0,0) Origin</text>')

    # Board Dimensions Labels
    svg.append(f'  <text x="{margin:.2f}" y="{-height - margin - 2.5:.2f}" fill="#94a3b8" font-size="2.4">{title} | {width:.1f} x {height:.1f} mm {"(Mirrored)" if mirrored else "(Top View)"}</text>')

    svg.append('</svg>')

    with open(svg_path, "w", encoding="utf-8") as f:
        f.write("\n".join(svg) + "\n")


# -----------------------------------------------------------------------------
# Batch Folder Processor
# -----------------------------------------------------------------------------

def detect_layer_type(filename):
    """Categorize file by name and extension."""
    fn = filename.lower()
    ext = os.path.splitext(fn)[1]

    if ext in (".drl", ".txt", ".xln", ".exc"):
        return "drill"
    if "edge_cuts" in fn or "edge.cuts" in fn or "outline" in fn or "profile" in fn or ext in (".gm1", ".gko"):
        return "edge_cuts"
    if "soldermask" in fn or "mask" in fn or ext in (".gts", ".gbs"):
        return "soldermask"
    if "silkscreen" in fn or "silk" in fn or ext in (".gto", ".gbo"):
        return "silkscreen"
    if "b_cu" in fn or "bottom" in fn or "bot" in fn or "b.cu" in fn or ext == ".gbl":
        return "bottom_copper"
    if "f_cu" in fn or "top" in fn or "f.cu" in fn or ext == ".gtl":
        return "top_copper"
    if ext == ".gbr":
        return "gerber_generic"
    return "other"


def _generate_copper_outputs(
    copper_geom, master_bounds, mirror_x, zero_origin, margin, board_boundary_geom,
    engrave_loops, svg_edge_loops, out_gcode, out_svg, source_filename,
    title, side_label, args
):
    """Run hybrid or single-tool clearing and emit G-code + SVG outputs for one copper layer."""
    clear_copper = not getattr(args, "no_clear_copper", False)
    clear_tool_dia = float(getattr(args, "clear_tool_dia", 1.0))
    clear_stepover = float(getattr(args, "clear_stepover", 0.55))
    clear_feed_rate = float(getattr(args, "clear_feed_rate", 450.0))

    tg = ToolpathGenerator(
        copper_geom=copper_geom,
        master_bounds=master_bounds,
        tool_dia=args.tool_dia,
        passes=args.passes,
        stepover=args.stepover,
        mirror_x=mirror_x,
        zero_origin=zero_origin,
        margin=margin,
        clear_copper=clear_copper,
        clear_tool_dia=clear_tool_dia,
        clear_stepover=clear_stepover,
        board_boundary_geom=board_boundary_geom,
    )
    res = tg.generate_clearing()
    fine_loops = res["fine_loops"]
    bulk_loops = res["bulk_loops"]

    gw = GcodeWriter(
        output_path=out_gcode,
        loops=fine_loops,
        total_rapid_dist=res["fine_rapid"],
        bounds=tg.bounds,
        tool_dia=args.tool_dia,
        cut_depth=args.cut_depth,
        safe_z=args.safe_z,
        feed_rate=args.feed_rate,
        plunge_rate=args.plunge_rate,
        spindle_speed=args.spindle_speed,
        source_filename=source_filename,
        mirrored=mirror_x,
        zeroed=zero_origin,
        edge_engrave_loops=engrave_loops,
    )
    stats = gw.write()

    export_svg_preview(
        svg_path=out_svg,
        master_bounds=tg.master_bounds,
        margin=margin,
        title=title,
        copper_geom=tg.transformed_copper,
        milling_loops=fine_loops,
        edge_loops=svg_edge_loops,
        mirrored=mirror_x,
        clearing_loops=bulk_loops,
        clearing_tool_dia=clear_tool_dia,
    )

    op_prefix = "Clearing + Iso" if clear_copper else "Isolation"
    op_desc = f"{op_prefix} + Edge ({side_label})" if engrave_loops else f"{op_prefix} ({side_label})"
    emitted = [(os.path.basename(out_gcode), op_desc, stats["contours"], stats["cut_dist_mm"], stats["est_time_min"])]

    if bulk_loops:
        stem, ext = os.path.splitext(out_gcode)
        bulk_gcode = f"{stem}_clear_{clear_tool_dia:.1f}mm{ext or '.gcode'}"
        bulk_svg = f"{stem}_clear_{clear_tool_dia:.1f}mm.svg"
        gw_bulk = GcodeWriter(
            output_path=bulk_gcode,
            loops=bulk_loops,
            total_rapid_dist=res["bulk_rapid"],
            bounds=tg.bounds,
            tool_dia=clear_tool_dia,
            cut_depth=args.cut_depth,
            safe_z=args.safe_z,
            feed_rate=clear_feed_rate,
            plunge_rate=args.plunge_rate,
            spindle_speed=args.spindle_speed,
            source_filename=f"{source_filename} (Bulk Clear {clear_tool_dia:.1f}mm)",
            mirrored=mirror_x,
            zeroed=zero_origin,
            edge_engrave_loops=None,
        )
        bstats = gw_bulk.write()
        export_svg_preview(
            svg_path=bulk_svg,
            master_bounds=tg.master_bounds,
            margin=margin,
            title=f"{os.path.basename(stem)} (Bulk Clear {clear_tool_dia:.1f}mm - {side_label})",
            copper_geom=tg.transformed_copper,
            clearing_loops=bulk_loops,
            clearing_tool_dia=clear_tool_dia,
            edge_loops=svg_edge_loops,
            mirrored=mirror_x,
        )
        emitted.append((
            os.path.basename(bulk_gcode),
            f"Bulk Clear {clear_tool_dia:.1f}mm ({side_label})",
            bstats["contours"],
            bstats["cut_dist_mm"],
            bstats["est_time_min"],
        ))
    return emitted


def process_folder(input_folder, output_folder, args):
    """Process an entire PCB project folder and generate individual aligned G-code and SVG files."""
    os.makedirs(output_folder, exist_ok=True)
    # Clean up any existing gcode and svg in the output folder to avoid stale/duplicate files
    for old_f in glob.glob(os.path.join(output_folder, "*.gcode")) + glob.glob(os.path.join(output_folder, "*.svg")):
        try:
            os.remove(old_f)
        except OSError:
            pass

    files = sorted(glob.glob(os.path.join(input_folder, "*")))

    categorized = {
        "bottom_copper": [],
        "top_copper": [],
        "edge_cuts": [],
        "drill": [],
        "soldermask": [],
        "silkscreen": [],
        "gerber_generic": []
    }

    for f in files:
        if os.path.isdir(f):
            continue
        ltype = detect_layer_type(f)
        if ltype in categorized:
            categorized[ltype].append(f)

    print("==========================================================")
    print(" Gerber & Drill to G-Code Project Batch Converter")
    print("==========================================================")
    print(f" Source Project : {input_folder}")
    print(f" Target G-Code  : {output_folder}")
    if getattr(args, "loaded_config_file", None):
        print(f" Tool Config    : {args.loaded_config_file}")
    print(f" Tool Dia (Cut) : {args.tool_dia:.3f} mm")
    print(f" Cut Depth (Cu) : {args.cut_depth:.4f} mm")
    print(f" Drill Depth    : {args.drill_depth:.4f} mm")
    print(f" Cutout Depth   : {args.cutout_depth:.4f} mm")
    print(f" Margin (0,0)   : {args.margin:.2f} mm")
    print(f" Edge Engraving : {not args.no_engrave_edge} (Front & Back copper)")
    print("==========================================================")

    # 1. Determine unified Master Bounding Box and extract Edge_Cuts outline paths
    master_bounds = None
    edge_cuts_file = categorized["edge_cuts"][0] if categorized["edge_cuts"] else None
    edge_cut_raw_paths = []

    if edge_cuts_file:
        print(f"--> Parsing master board outline from '{os.path.basename(edge_cuts_file)}'...")
        p_edge = GerberParser(edge_cuts_file)
        p_edge.parse()
        if p_edge.raw_bounds:
            master_bounds = p_edge.raw_bounds
            edge_cut_raw_paths = p_edge.raw_paths
            print(f"    Master bounds set from Edge_Cuts: X=[{master_bounds[0]:.2f}, {master_bounds[2]:.2f}], Y=[{master_bounds[1]:.2f}, {master_bounds[3]:.2f}]")

    if master_bounds is None:
        print("--> Computing master bounds from all copper and drill layers...")
        all_minx, all_miny, all_maxx, all_maxy = [], [], [], []
        for cf in (categorized["bottom_copper"] + categorized["top_copper"]):
            gp = GerberParser(cf)
            gp.parse()
            if gp.raw_bounds:
                all_minx.append(gp.raw_bounds[0])
                all_miny.append(gp.raw_bounds[1])
                all_maxx.append(gp.raw_bounds[2])
                all_maxy.append(gp.raw_bounds[3])
        for df in categorized["drill"]:
            dp = ExcellonParser(df)
            dp.parse()
            if dp.raw_bounds:
                all_minx.append(dp.raw_bounds[0])
                all_miny.append(dp.raw_bounds[1])
                all_maxx.append(dp.raw_bounds[2])
                all_maxy.append(dp.raw_bounds[3])

        if all_minx:
            master_bounds = (min(all_minx), min(all_miny), max(all_maxx), max(all_maxy))
        else:
            print("Error: Could not determine valid PCB bounding box.", file=sys.stderr)
            sys.exit(1)

    width = master_bounds[2] - master_bounds[0]
    height = master_bounds[3] - master_bounds[1]
    print(f"    Master Dimensions: {width:.2f} mm x {height:.2f} mm")

    if not edge_cut_raw_paths:
        minx, miny, maxx, maxy = master_bounds
        edge_cut_raw_paths = [[(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)]]

    board_poly_raw = build_board_polygon(edge_cut_raw_paths, fallback_bounds=master_bounds)
    top_edge_loops = [transform_pts_list(ep, master_bounds, args.margin, mirror_x=False) for ep in edge_cut_raw_paths]
    bot_edge_loops = [transform_pts_list(ep, master_bounds, args.margin, mirror_x=True) for ep in edge_cut_raw_paths]

    results = []

    # 2. Process Bottom Copper (Back Copper - Mirrored)
    for bf in categorized["bottom_copper"]:
        bname = os.path.splitext(os.path.basename(bf))[0]
        out_gcode = os.path.join(output_folder, f"{bname}.gcode")
        out_svg = os.path.join(output_folder, f"{bname}.svg")
        print(f"\n[Layer] Bottom Copper: {os.path.basename(bf)}")

        copper = GerberParser(bf).parse()
        engrave_loops = bot_edge_loops if not args.no_engrave_edge else []
        results.extend(_generate_copper_outputs(
            copper_geom=copper,
            master_bounds=master_bounds,
            mirror_x=True,
            zero_origin=True,
            margin=args.margin,
            board_boundary_geom=board_poly_raw,
            engrave_loops=engrave_loops,
            svg_edge_loops=bot_edge_loops,
            out_gcode=out_gcode,
            out_svg=out_svg,
            source_filename=os.path.basename(bf),
            title=f"{bname} (Bottom Copper - Mirrored)",
            side_label="Bottom",
            args=args,
        ))

    # 3. Process Top Copper (Front Copper - Unmirrored)
    for tf in categorized["top_copper"]:
        bname = os.path.splitext(os.path.basename(tf))[0]
        out_gcode = os.path.join(output_folder, f"{bname}.gcode")
        out_svg = os.path.join(output_folder, f"{bname}.svg")
        print(f"\n[Layer] Top Copper: {os.path.basename(tf)}")

        copper = GerberParser(tf).parse()
        engrave_loops = top_edge_loops if not args.no_engrave_edge else []
        results.extend(_generate_copper_outputs(
            copper_geom=copper,
            master_bounds=master_bounds,
            mirror_x=False,
            zero_origin=True,
            margin=args.margin,
            board_boundary_geom=board_poly_raw,
            engrave_loops=engrave_loops,
            svg_edge_loops=top_edge_loops,
            out_gcode=out_gcode,
            out_svg=out_svg,
            source_filename=os.path.basename(tf),
            title=f"{bname} (Top Copper)",
            side_label="Top",
            args=args,
        ))

    # 4. Process Drill Files (Unified Deduplicated Programs per Bit Diameter)

    # 4. Process Drill Files (Unified and Cleanly Separated per Bit Diameter)
    if categorized["drill"]:
        print(f"\n[Layer] Processing {len(categorized['drill'])} drill files...")
        merged_tools = {}
        merged_holes = []
        merged_slots = []
        tool_id_map = {}

        for df in categorized["drill"]:
            dp = ExcellonParser(df)
            ddata = dp.parse()
            for old_tid, dia in ddata["tools"].items():
                found_tid = None
                for tid, d in merged_tools.items():
                    if abs(d - dia) < 1e-4:
                        found_tid = tid
                        break
                if found_tid is None:
                    new_tid = max(merged_tools.keys()) + 1 if merged_tools else 1
                    merged_tools[new_tid] = dia
                    found_tid = new_tid
                tool_id_map[(df, old_tid)] = found_tid

            for old_tid, hx, hy in ddata["holes"]:
                new_tid = tool_id_map[(df, old_tid)]
                dia = merged_tools[new_tid]
                is_dup = False
                for eh_tid, eh_x, eh_y in merged_holes:
                    if abs(merged_tools[eh_tid] - dia) < 1e-4 and math.hypot(eh_x - hx, eh_y - hy) < 0.02:
                        is_dup = True
                        break
                if not is_dup:
                    merged_holes.append((new_tid, hx, hy))

            for old_tid, x1, y1, x2, y2 in ddata["slots"]:
                new_tid = tool_id_map[(df, old_tid)]
                dia = merged_tools[new_tid]
                is_dup = False
                for es_tid, es_x1, es_y1, es_x2, es_y2 in merged_slots:
                    if abs(merged_tools[es_tid] - dia) < 1e-4 and math.hypot(es_x1 - x1, es_y1 - y1) < 0.02 and math.hypot(es_x2 - x2, es_y2 - y2) < 0.02:
                        is_dup = True
                        break
                if not is_dup:
                    merged_slots.append((new_tid, x1, y1, x2, y2))

        # Group merged drills by distinct diameter
        dia_groups = {}
        for tid, dia in merged_tools.items():
            can_dia = round(dia, 4)
            if can_dia not in dia_groups:
                dia_groups[can_dia] = {"dia": dia, "tools": {tid: dia}, "holes": [], "slots": []}
            else:
                dia_groups[can_dia]["tools"][tid] = dia

        for tid, hx, hy in merged_holes:
            dia = merged_tools.get(tid)
            if dia is not None:
                can_dia = round(dia, 4)
                if can_dia not in dia_groups:
                    dia_groups[can_dia] = {"dia": dia, "tools": {tid: dia}, "holes": [], "slots": []}
                dia_groups[can_dia]["holes"].append((tid, hx, hy))

        for tid, x1, y1, x2, y2 in merged_slots:
            dia = merged_tools.get(tid)
            if dia is not None:
                can_dia = round(dia, 4)
                if can_dia not in dia_groups:
                    dia_groups[can_dia] = {"dia": dia, "tools": {tid: dia}, "holes": [], "slots": []}
                dia_groups[can_dia]["slots"].append((tid, x1, y1, x2, y2))

        # Derive project prefix
        board_stem = os.path.splitext(os.path.basename(edge_cuts_file))[0] if edge_cuts_file else "PCB"
        prefix = re.sub(r"[-_](edge[-_]?cuts|boardoutlinelayer|outline|cuts)", "", board_stem, flags=re.IGNORECASE)
        if not prefix:
            prefix = "PCB"

        # Generate separate G-code and SVG ONLY if holes/slots of that diameter exist in the project!
        for can_dia in sorted(dia_groups.keys()):
            grp = dia_groups[can_dia]
            dia = grp["dia"]
            holes = grp["holes"]
            slots = grp["slots"]
            if not holes and not slots:
                continue

            for is_mirrored, suffix, edge_l in [(False, "", top_edge_loops), (True, "-mirrored", bot_edge_loops)]:
                drill_name = f"{prefix}_drill_{dia:.3f}mm{suffix}"
                out_drill_gcode = os.path.join(output_folder, f"{drill_name}.gcode")
                out_drill_svg = os.path.join(output_folder, f"{drill_name}.svg")

                dw = DrillGcodeWriter(
                    output_path=out_drill_gcode, master_bounds=master_bounds,
                    tools=grp["tools"], holes=holes, slots=slots,
                    drill_depth=args.drill_depth, drill_feed=args.drill_feed, safe_z=args.safe_z,
                    tool_change_z=args.tool_change_z, spindle_speed=args.spindle_speed,
                    mirror_x=is_mirrored, margin=args.margin,
                    source_filename=f"{prefix} Drill ({dia:.3f}mm)",
                    single_dia=dia
                )
                stats = dw.write()

                d_holes = [(hx, hy, dia) for hx, hy in dw.transformed_holes]
                for px, py in dw.slot_drill_points:
                    d_holes.append((px, py, dia * 0.8))
                d_slots = [(sx1, sy1, sx2, sy2, dia) for sx1, sy1, sx2, sy2 in dw.transformed_slots]

                export_svg_preview(
                    svg_path=out_drill_svg, master_bounds=master_bounds, margin=args.margin,
                    title=f"{prefix} - Drill {dia:.3f}mm {'(Mirrored)' if is_mirrored else '(Top View)'}",
                    edge_loops=edge_l, holes=d_holes, slots=d_slots, mirrored=is_mirrored
                )
                desc = f"Drill Dia {dia:.3f}mm" + (" Mirrored" if is_mirrored else "")
                results.append((f"{drill_name}.gcode", desc, stats["total_holes"], 0.0, stats["est_time_min"]))

            # For holes that are not circles (slots): generate dedicated clean slot milling G-code!
            if slots:
                for is_mirrored, suffix, edge_l in [(False, "", top_edge_loops), (True, "-mirrored", bot_edge_loops)]:
                    mill_name = f"{prefix}_slot_milling_{dia:.3f}mm{suffix}"
                    out_mill_gcode = os.path.join(output_folder, f"{mill_name}.gcode")
                    out_mill_svg = os.path.join(output_folder, f"{mill_name}.svg")

                    smw = SlotMillingGcodeWriter(
                        output_path=out_mill_gcode, master_bounds=master_bounds,
                        slots=slots, slot_dia=dia,
                        tool_dia=getattr(args, "slot_milling_dia", None) or dia,
                        cut_depth=getattr(args, "slot_milling_depth", args.drill_depth),
                        feed_rate=getattr(args, "slot_milling_feed", 200.0),
                        plunge_rate=getattr(args, "slot_milling_plunge", 80.0),
                        passes=getattr(args, "slot_milling_passes", 2),
                        safe_z=args.safe_z,
                        spindle_speed=getattr(args, "slot_milling_speed", args.spindle_speed),
                        mirror_x=is_mirrored, margin=args.margin,
                        source_filename=f"{prefix} Slot Milling ({dia:.3f}mm)"
                    )
                    mill_stats = smw.write()

                    export_svg_preview(
                        svg_path=out_mill_svg, master_bounds=master_bounds, margin=args.margin,
                        title=f"{prefix} - Slot Milling {dia:.3f}mm {'(Mirrored)' if is_mirrored else '(Top View)'}",
                        edge_loops=edge_l, slots=smw.transformed_slots, mirrored=is_mirrored
                    )
                    desc = f"Slot Milling Dia {dia:.3f}mm" + (" Mirrored" if is_mirrored else "")
                    results.append((f"{mill_name}.gcode", desc, 0, mill_stats["cut_dist_mm"], mill_stats["est_time_min"]))

        # Optional: Multi-tool program if explicitly requested via --all-tools
        if getattr(args, "all_tools", False) and len(dia_groups) > 1:
            for is_mirrored, suffix, edge_l in [(False, "", top_edge_loops), (True, "-mirrored", bot_edge_loops)]:
                all_name = f"{prefix}_drill_all_tools{suffix}"
                out_all_gcode = os.path.join(output_folder, f"{all_name}.gcode")
                out_all_svg = os.path.join(output_folder, f"{all_name}.svg")

                dw_all = DrillGcodeWriter(
                    output_path=out_all_gcode, master_bounds=master_bounds,
                    tools=merged_tools, holes=merged_holes, slots=merged_slots,
                    drill_depth=args.drill_depth, drill_feed=args.drill_feed, safe_z=args.safe_z,
                    tool_change_z=args.tool_change_z, spindle_speed=args.spindle_speed,
                    mirror_x=is_mirrored, margin=args.margin, source_filename="Combined PCB Drills"
                )
                stats_all = dw_all.write()

                d_holes, d_slots = [], []
                for tid, h_list in dw_all.transformed_by_tool.items():
                    dia = merged_tools.get(tid, 0.8)
                    for hx, hy in h_list["holes"]:
                        d_holes.append((hx, hy, dia))
                    for sx1, sy1, sx2, sy2 in h_list["slots"]:
                        d_slots.append((sx1, sy1, sx2, sy2, dia))

                export_svg_preview(
                    svg_path=out_all_svg, master_bounds=master_bounds, margin=args.margin,
                    title=f"{prefix} - All Tools {'(Mirrored)' if is_mirrored else '(Top View)'}",
                    edge_loops=edge_l, holes=d_holes, slots=d_slots, mirrored=is_mirrored
                )
                results.append((f"{all_name}.gcode", f"All Tools ({stats_all['total_holes']} holes)", stats_all["total_holes"], 0.0, stats_all["est_time_min"]))

    # 6. Process Edge Cuts (Board Cutout Routing) with Matching SVGs
    if edge_cuts_file:
        bname = os.path.splitext(os.path.basename(edge_cuts_file))[0]
        out_gcode_top = os.path.join(output_folder, f"{bname}.gcode")
        out_svg_top = os.path.join(output_folder, f"{bname}.svg")
        out_gcode_bot = os.path.join(output_folder, f"{bname}-mirrored.gcode")
        out_svg_bot = os.path.join(output_folder, f"{bname}-mirrored.svg")

        print(f"\n[Layer] Board Cutout: {os.path.basename(edge_cuts_file)}")

        # Top-side cutout
        cw_top = CutoutGcodeWriter(
            output_path=out_gcode_top,
            edge_paths=edge_cut_raw_paths,
            master_bounds=master_bounds,
            cutout_depth=args.cutout_depth,
            passes=args.cutout_passes,
            feed_rate=args.cutout_feed,
            plunge_rate=args.plunge_rate,
            safe_z=args.safe_z,
            spindle_speed=args.spindle_speed,
            tool_dia=args.cutout_tool_dia,
            mirror_x=False,
            margin=args.margin,
            source_filename=os.path.basename(edge_cuts_file)
        )
        stats_cut_top = cw_top.write()

        export_svg_preview(
            svg_path=out_svg_top,
            master_bounds=master_bounds,
            margin=args.margin,
            title=f"{bname} (Board Cutout - Top View)",
            edge_loops=top_edge_loops,
            mirrored=False
        )

        # Mirrored cutout
        cw_bot = CutoutGcodeWriter(
            output_path=out_gcode_bot,
            edge_paths=edge_cut_raw_paths,
            master_bounds=master_bounds,
            cutout_depth=args.cutout_depth,
            passes=args.cutout_passes,
            feed_rate=args.cutout_feed,
            plunge_rate=args.plunge_rate,
            safe_z=args.safe_z,
            spindle_speed=args.spindle_speed,
            tool_dia=args.cutout_tool_dia,
            mirror_x=True,
            margin=args.margin,
            source_filename=os.path.basename(edge_cuts_file)
        )
        stats_cut_bot = cw_bot.write()

        export_svg_preview(
            svg_path=out_svg_bot,
            master_bounds=master_bounds,
            margin=args.margin,
            title=f"{bname} (Board Cutout - Mirrored)",
            edge_loops=bot_edge_loops,
            mirrored=True
        )

        results.append((f"{bname}.gcode", f"Board Cutout ({args.cutout_passes} passes)", args.cutout_passes, stats_cut_top["cut_dist_mm"], stats_cut_top["est_time_min"]))
        results.append((f"{bname}-mirrored.gcode", "Board Cutout Mirrored", args.cutout_passes, stats_cut_bot["cut_dist_mm"], stats_cut_bot["est_time_min"]))

    # 7. Summary Report Table
    print("\n==========================================================================================")
    print(f" BATCH PROCESSING COMPLETED -> Output: {output_folder}")
    print("==========================================================================================")
    print(f" {'G-Code File':<38} | {'SVG Preview':<38} | {'Length':<10} | {'Est. Time'}")
    print("------------------------------------------------------------------------------------------")
    total_time = 0.0
    for fname, op, feat, length, t_est in results:
        svg_name = fname.replace(".gcode", ".svg")
        len_str = f"{length:.1f} mm" if length > 0 else "-"
        print(f" {fname:<38} | {svg_name:<38} | {len_str:<10} | {t_est:4.1f} min")
        total_time += t_est
    print("------------------------------------------------------------------------------------------")
    print(f" Total Estimated Machining Time: {total_time:.1f} minutes")
    print(" Every G-code file has an accompanying visual SVG preview.")
    print(" Board edge cut outline is engraved onto both Front & Back copper G-code and SVGs.")
    print(" All files are zero-aligned to the lower-left board corner at (0.0000, 0.0000).")
    print("==========================================================================================\n")


# -----------------------------------------------------------------------------
# Single File Processor
# -----------------------------------------------------------------------------

def process_single_file(input_file, output_file, args):
    """Process a single Gerber or Drill file."""
    ltype = detect_layer_type(input_file)
    print("==========================================================")
    print(" Gerber / Drill to G-Code Converter")
    print("==========================================================")
    print(f" Input File : {input_file} (Detected type: {ltype})")
    print(f" Output File: {output_file}")
    if getattr(args, "loaded_config_file", None):
        print(f" Tool Config: {args.loaded_config_file}")
    print("==========================================================")

    out_svg = args.preview or (os.path.splitext(output_file)[0] + ".svg")

    if ltype == "drill":
        dp = ExcellonParser(input_file)
        ddata = dp.parse()

        # Group by diameter
        dia_groups = {}
        for tid, dia in ddata["tools"].items():
            can_dia = round(dia, 4)
            if can_dia not in dia_groups:
                dia_groups[can_dia] = {"dia": dia, "tools": {tid: dia}, "holes": [], "slots": []}
            else:
                dia_groups[can_dia]["tools"][tid] = dia

        for tid, hx, hy in ddata["holes"]:
            dia = ddata["tools"].get(tid)
            if dia is not None:
                can_dia = round(dia, 4)
                dia_groups[can_dia]["holes"].append((tid, hx, hy))

        for tid, x1, y1, x2, y2 in ddata["slots"]:
            dia = ddata["tools"].get(tid)
            if dia is not None:
                can_dia = round(dia, 4)
                dia_groups[can_dia]["slots"].append((tid, x1, y1, x2, y2))

        base_dir = os.path.dirname(output_file) or "."
        base_name = os.path.splitext(os.path.basename(output_file))[0]

        for can_dia in sorted(dia_groups.keys()):
            grp = dia_groups[can_dia]
            dia = grp["dia"]
            if not grp["holes"] and not grp["slots"]:
                continue
            sub_gcode = os.path.join(base_dir, f"{base_name}_drill_{dia:.3f}mm.gcode") if len(dia_groups) > 1 else output_file
            sub_svg = os.path.join(base_dir, f"{base_name}_drill_{dia:.3f}mm.svg") if len(dia_groups) > 1 else out_svg

            dw = DrillGcodeWriter(
                output_path=sub_gcode, master_bounds=ddata["bounds"],
                tools=grp["tools"], holes=grp["holes"], slots=grp["slots"],
                drill_depth=args.drill_depth, drill_feed=args.drill_feed, safe_z=args.safe_z,
                tool_change_z=args.tool_change_z, spindle_speed=args.spindle_speed,
                mirror_x=bool(args.mirror), margin=args.margin,
                source_filename=os.path.basename(input_file), single_dia=dia
            )
            stats = dw.write()

            export_svg_preview(
                svg_path=sub_svg, master_bounds=ddata["bounds"], margin=args.margin,
                title=f"{os.path.basename(input_file)} - Drill {dia:.3f}mm",
                holes=[(hx, hy, dia) for hx, hy in dw.transformed_holes],
                slots=[(sx1, sy1, sx2, sy2, dia) for sx1, sy1, sx2, sy2 in dw.transformed_slots],
                mirrored=bool(args.mirror)
            )
            print(f"Drill G-code written ({dia:.3f}mm): {stats['total_holes']} holes -> {sub_gcode}")
            print(f"SVG preview written : {sub_svg}")

            if grp["slots"]:
                sub_mill_gcode = os.path.join(base_dir, f"{base_name}_slot_milling_{dia:.3f}mm.gcode")
                sub_mill_svg = os.path.join(base_dir, f"{base_name}_slot_milling_{dia:.3f}mm.svg")
                smw = SlotMillingGcodeWriter(
                    output_path=sub_mill_gcode, master_bounds=ddata["bounds"],
                    slots=grp["slots"], slot_dia=dia,
                    tool_dia=getattr(args, "slot_milling_dia", None) or dia,
                    cut_depth=getattr(args, "slot_milling_depth", args.drill_depth),
                    feed_rate=getattr(args, "slot_milling_feed", 200.0),
                    plunge_rate=getattr(args, "slot_milling_plunge", 80.0),
                    passes=getattr(args, "slot_milling_passes", 2),
                    safe_z=args.safe_z,
                    spindle_speed=getattr(args, "slot_milling_speed", args.spindle_speed),
                    mirror_x=bool(args.mirror), margin=args.margin,
                    source_filename=os.path.basename(input_file)
                )
                mill_stats = smw.write()
                export_svg_preview(
                    svg_path=sub_mill_svg, master_bounds=ddata["bounds"], margin=args.margin,
                    title=f"{os.path.basename(input_file)} - Slot Milling {dia:.3f}mm",
                    slots=smw.transformed_slots, mirrored=bool(args.mirror)
                )
                print(f"Slot Milling G-code written ({dia:.3f}mm): {mill_stats['total_slots']} slots -> {sub_mill_gcode}")
                print(f"SVG preview written : {sub_mill_svg}")

    else:
        is_bottom = (ltype == "bottom_copper")
        mirror = is_bottom if args.mirror is None else args.mirror

        gp = GerberParser(input_file)
        copper = gp.parse()
        if copper is None or copper.is_empty:
            print("Error: No copper geometry found.", file=sys.stderr)
            sys.exit(1)

        emitted = _generate_copper_outputs(
            copper_geom=copper,
            master_bounds=copper.bounds,
            mirror_x=mirror,
            zero_origin=(not args.preserve_origin),
            margin=args.margin,
            board_boundary_geom=None,
            engrave_loops=[],
            svg_edge_loops=None,
            out_gcode=output_file,
            out_svg=out_svg,
            source_filename=os.path.basename(input_file),
            title=os.path.basename(input_file),
            side_label="Bottom" if mirror else "Top",
            args=args,
        )
        for gname, op_desc, contours, cut_dist, t_est in emitted:
            print(f"G-code written ({op_desc}): {gname} -> {contours} contours, {cut_dist:.1f} mm cut length, est. time {t_est:.1f} min.")
        print(f"SVG preview written : {out_svg}")


# -----------------------------------------------------------------------------
# Main CLI Entry Point
# -----------------------------------------------------------------------------

def main():
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("--config", type=str, default=None)
    pre_args, _ = pre_parser.parse_known_args()

    input_candidate = None
    for arg in sys.argv[1:]:
        if not arg.startswith("-") and os.path.exists(arg):
            input_candidate = arg
            break

    cfg_params, cfg_path = load_tool_config(pre_args.config, input_path=input_candidate, default_name="tool_config.json")

    parser = argparse.ArgumentParser(
        description="Ground-up Gerber RS-274X and Excellon Drill to CNC Isolation G-Code Converter"
    )
    parser.add_argument("input", help="Input Gerber/Drill file OR project folder (e.g., ./project01)")
    parser.add_argument("output", nargs="?", default=None,
                        help="Output G-code file or folder (defaults to <FolderName>_gcode for folders)")
    parser.add_argument("--config", type=str, default=cfg_path,
                        help="Path to tool_config.json configuration file")

    # Milling / Isolation Parameters
    parser.add_argument("-t", "--tool-dia", type=float, default=cfg_params.get("tool_dia", 0.2),
                        help="Milling bit tip diameter in mm")
    parser.add_argument("-z", "--cut-depth", type=float, default=cfg_params.get("cut_depth", -0.04),
                        help="Copper isolation cut depth Z in mm")
    parser.add_argument("--safe-z", type=float, default=cfg_params.get("safe_z", 5.0),
                        help="Safe travel height Z in mm")
    parser.add_argument("-f", "--feed-rate", type=float, default=cfg_params.get("feed_rate", 300.0),
                        help="XY milling feed rate in mm/min")
    parser.add_argument("--plunge-rate", type=float, default=cfg_params.get("plunge_rate", 80.0),
                        help="Z plunge feed rate in mm/min")
    parser.add_argument("-s", "--spindle-speed", type=int, default=cfg_params.get("spindle_speed", 10000),
                        help="Spindle speed in RPM")
    parser.add_argument("-p", "--passes", type=int, default=cfg_params.get("passes", 1),
                        help="Number of isolation passes (used with --no-clear-copper)")
    parser.add_argument("--stepover", type=float, default=cfg_params.get("stepover", 0.55),
                        help="Stepover ratio for multi-pass isolation / fine clearing")
    parser.add_argument("--no-clear-copper", action="store_true",
                        default=(not cfg_params.get("clear_copper", True)),
                        help="Only route perimeter isolation loops instead of clearing all unwanted copper")
    parser.add_argument("--clear-tool-dia", type=float, default=cfg_params.get("clear_tool_dia", 1.0),
                        help="Flat endmill diameter in mm for bulk copper clearing (<= tool-dia for single-tool)")
    parser.add_argument("--clear-stepover", type=float, default=cfg_params.get("clear_stepover", 0.55),
                        help="Stepover ratio for bulk endmill copper clearing")
    parser.add_argument("--clear-feed-rate", type=float, default=cfg_params.get("clear_feed_rate", 450.0),
                        help="XY feed rate in mm/min for bulk endmill copper clearing")

    # Board Edge Engraving
    parser.add_argument("--no-engrave-edge", action="store_true", default=cfg_params.get("no_engrave_edge", False),
                        help="Do not engrave board edge outline onto Front and Back copper")

    # Drilling Parameters
    parser.add_argument("--drill-depth", type=float, default=cfg_params.get("drill_depth", -2.0),
                        help="Through-hole drill depth Z in mm")
    parser.add_argument("--drill-feed", type=float, default=cfg_params.get("drill_feed", 150.0),
                        help="Z plunge feed rate for drilling in mm/min")
    parser.add_argument("--tool-change-z", type=float, default=cfg_params.get("tool_change_z", 20.0),
                        help="Z height for manual bit swap pauses")
    parser.add_argument("--all-tools", action="store_true", default=False,
                        help="Also generate multi-tool all_tools G-code program with tool change pauses")

    # Slot Milling Parameters (for non-circular holes / slots)
    parser.add_argument("--slot-milling-dia", type=float, default=cfg_params.get("slot_milling_tool_dia", None),
                        help="Endmill diameter for slot milling (defaults to slot width)")
    parser.add_argument("--slot-milling-depth", type=float, default=cfg_params.get("slot_milling_depth", -2.0),
                        help="Total depth Z for slot milling in mm")
    parser.add_argument("--slot-milling-feed", type=float, default=cfg_params.get("slot_milling_feed", 200.0),
                        help="XY feed rate for slot milling in mm/min")
    parser.add_argument("--slot-milling-plunge", type=float, default=cfg_params.get("slot_milling_plunge", 80.0),
                        help="Z plunge feed rate for slot milling in mm/min")
    parser.add_argument("--slot-milling-passes", type=int, default=cfg_params.get("slot_milling_passes", 2),
                        help="Number of Z depth passes for slot milling")
    parser.add_argument("--slot-milling-speed", type=int, default=cfg_params.get("slot_milling_spindle_speed", 10000),
                        help="Spindle speed for slot milling in RPM")

    # Board Cutout Parameters
    parser.add_argument("--cutout-depth", type=float, default=cfg_params.get("cutout_depth", -1.8),
                        help="Total board cutout depth Z in mm")
    parser.add_argument("--cutout-passes", type=int, default=cfg_params.get("cutout_passes", 3),
                        help="Number of Z depth passes for board cutout")
    parser.add_argument("--cutout-feed", type=float, default=cfg_params.get("cutout_feed", 200.0),
                        help="XY feed rate for board cutout in mm/min")
    parser.add_argument("--cutout-tool-dia", type=float, default=cfg_params.get("cutout_tool_dia", 1.0),
                        help="End mill diameter for board cutout in mm")

    # Coordinate / Alignment Parameters
    parser.add_argument("--mirror", dest="mirror", action="store_true",
                        help="Mirror X coordinates (essential for bottom copper when milled copper-side up)")
    parser.add_argument("--no-mirror", dest="mirror", action="store_false",
                        help="Do not mirror X coordinates")
    parser.set_defaults(mirror=None)
    parser.add_argument("--preserve-origin", action="store_true",
                        help="Preserve raw Gerber coordinates instead of shifting bottom-left to (0,0)")
    parser.add_argument("--margin", type=float, default=cfg_params.get("margin", 0.0),
                        help="Margin in mm from (0,0) when zeroing origin")
    parser.add_argument("--preview", type=str, default=None,
                        help="Optional SVG preview output path (single-file mode)")

    args = parser.parse_args()
    args.loaded_config_file = cfg_path

    input_path = os.path.normpath(args.input)
    if not os.path.exists(input_path):
        print(f"Error: Path '{input_path}' not found.", file=sys.stderr)
        sys.exit(1)

    if os.path.isdir(input_path):
        folder_basename = os.path.basename(input_path.rstrip(os.sep))
        output_folder = args.output if args.output else f"{folder_basename}_gcode"
        process_folder(input_path, output_folder, args)
    else:
        output_file = args.output
        if not output_file:
            base, _ = os.path.splitext(input_path)
            output_file = f"{base}.gcode"
        process_single_file(input_path, output_file, args)


if __name__ == "__main__":
    main()
