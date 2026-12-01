#!/usr/bin/env python3
"""
================================================================================
A4 Copper Board CNC PCB Panelizer & Multi-Step Manufacturing Pipeline
================================================================================
Features:
- Reads PCB project folders & project_metadata.json
- Tightly packs PCB designs (0.0mm gap) to allow single-pass perimeter cutting
- Rotates rectangular PCBs (0° or 90°) to maximize boards per sheet
- Attaches a 5mm breakaway tag bar strictly along the WIDTH side of the PCB design
  with single-stroke engraved Board ID, directional arrow pointing into PCB body,
  and mouse-bite drill perforations (0.8mm drill, 1.5mm pitch) for tool-less hand snap-off
- Prioritizes grouping boards by solder mask color onto dedicated sheets
- Engraves a dedicated Sheet Tag with sheet number and metadata on each A4 sheet
- 2-Step Y-axis milling workflow for 275x170mm CNC bed (Front Half and Back Half)
- Fixture clamp collision avoidance loaded from pcb_holders.json
- Standalone Step-by-Step Circuit Gerber Visualizer (SVGs for Drills, Vias, Top Cu,
  Bottom Cu, Solder Mask, Silkscreen, Snap Cutout, and Composite Stackup)
- Full G-code generation:
  * Step 0: Left alignment guides, millimeter scale, shift datum line, 3mm pin holes, sheet tag
  * Step 1: Multi-diameter top drilling with peck cycle (Front & Back halves)
  * Step 2: Chemical through-hole via plating guide
  * Step 3: Top copper isolation engraving (Front & Back halves)
  * Step 4: Bottom copper isolation engraving (X-mirrored for flipped board)
  * Step 5: Solder mask pad clearing (Top & Bottom, with M0 pause for +35µm Z-height touch-off)
  * Step 6: Silkscreen (# TODO: Future flatbed inkjet printer roadmap)
  * Step 7: Dual-sided snapable cutout (-0.85mm top & bottom, bridge tabs, single-pass shared cut)
- Outputs manufacture_metadata.json detailing all boards and sheets
- Generates interactive HTML dashboard in manufacture_guides/index.html with interactive
  setup checklist saving ticks directly into manufacture_guides/checklist_state.json
- FluidNC direct network upload integration (192.168.8.109)
"""

import os
import re
import sys
import glob
import math
import json
import argparse
import http.server
import socketserver
import urllib.parse
import urllib.request
import zipfile
import shutil
import subprocess
import email
import email.policy
import uuid
import time
import socket
import base64
import hashlib
import struct
import queue
import threading
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as svg_escape
from dataclasses import dataclass
from typing import List, Dict, Tuple, Optional, Any

from shapely.geometry import Polygon, MultiPolygon, Point, box, LineString, MultiLineString
from shapely.affinity import translate, rotate
import shapely.ops as ops


# ---------------------------------------------------------------------------
# Shared Drill Palette & Vector SVG Helpers
# ---------------------------------------------------------------------------

DRILL_COLOR_MAP: Dict[float, str] = {
    0.3: "#22d3ee", 0.4: "#06b6d4", 0.5: "#38bdf8", 0.6: "#60a5fa",
    0.7: "#a78bfa", 0.75: "#c084fc", 0.8: "#d946ef", 0.9: "#fbbf24",
    1.0: "#f59e0b", 1.1: "#fb923c", 1.2: "#f97316", 1.3: "#ef4444",
    1.5: "#f43f5e", 1.8: "#e11d48", 2.0: "#ec4899", 2.5: "#10b981",
    3.0: "#34d399",
}


def get_drill_color(dia: float) -> str:
    """Return consistent high-contrast color hex for a drill diameter."""
    return DRILL_COLOR_MAP.get(round(float(dia), 2), "#38bdf8")


def sort_points_nearest_neighbor(pts: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Order 2D drill points greedily from (0,0) to minimize CNC rapid air travel."""
    if len(pts) <= 2:
        return list(pts)
    remaining = sorted((round(x, 4), round(y, 4)) for (x, y) in pts)
    ordered: List[Tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    while remaining:
        best_i = 0
        best_d2 = float("inf")
        for i, (px, py) in enumerate(remaining):
            d2 = (px - cx) ** 2 + (py - cy) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_i = i
        nxt = remaining.pop(best_i)
        ordered.append(nxt)
        cx, cy = nxt
    return ordered


def _shapely_geom_to_svg_path_d(geom, tr_pt_fn) -> str:
    """Convert any Shapely Polygon/MultiPolygon into a single SVG path string."""
    if geom is None or geom.is_empty:
        return ""
    polys = geom.geoms if hasattr(geom, "geoms") else [geom]
    d_parts: List[str] = []
    for p in polys:
        if hasattr(p, "exterior") and p.exterior is not None:
            ext_coords = [tr_pt_fn(pt[0], pt[1]) for pt in p.exterior.coords]
            if ext_coords:
                d_parts.append(
                    f"M {ext_coords[0][0]:.1f},{ext_coords[0][1]:.1f} "
                    + " ".join(f"L {pt[0]:.1f},{pt[1]:.1f}" for pt in ext_coords[1:])
                    + " Z"
                )
            for interior in p.interiors:
                int_coords = [tr_pt_fn(pt[0], pt[1]) for pt in interior.coords]
                if int_coords:
                    d_parts.append(
                        f"M {int_coords[0][0]:.1f},{int_coords[0][1]:.1f} "
                        + " ".join(f"L {pt[0]:.1f},{pt[1]:.1f}" for pt in int_coords[1:])
                        + " Z"
                    )
    return " ".join(d_parts)


def _polylines_to_svg_path_d(polylines: List[List[Tuple[float, float]]], tr_pt_fn) -> str:
    """Convert many open polylines into a single compact SVG path string."""
    parts: List[str] = []
    for poly in polylines:
        if len(poly) < 2:
            continue
        pts = [tr_pt_fn(p[0], p[1]) for p in poly]
        parts.append(
            f"M {pts[0][0]:.1f},{pts[0][1]:.1f} "
            + " ".join(f"L {q[0]:.1f},{q[1]:.1f}" for q in pts[1:])
        )
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Single-Stroke Hershey Font Vectors for CNC Engraving
# ---------------------------------------------------------------------------

STROKE_FONT = {
    '0': [[(0,0),(1,0),(1,2),(0,2),(0,0),(1,2)]],
    '1': [[(0.5,0),(0.5,2),(0,1.5)]],
    '2': [[(0,2),(1,2),(1,1),(0,1),(0,0),(1,0)]],
    '3': [[(0,2),(1,2),(1,1),(0.2,1)],[(1,1),(1,0),(0,0)]],
    '4': [[(1,0),(1,2)],[(0,2),(0,1),(1,1)]],
    '5': [[(1,2),(0,2),(0,1),(1,1),(1,0),(0,0)]],
    '6': [[(1,2),(0,2),(0,0),(1,0),(1,1),(0,1)]],
    '7': [[(0,2),(1,2),(0.3,0)]],
    '8': [[(0,0),(1,0),(1,2),(0,2),(0,0)],[(0,1),(1,1)]],
    '9': [[(0,0),(1,0),(1,2),(0,2),(0,1),(1,1)]],
    'A': [[(0,0),(0.5,2),(1,0)],[(0.2,0.8),(0.8,0.8)]],
    'B': [[(0,0),(0,2),(0.8,2),(0.8,1),(0,1)],[(0.8,1),(0.8,0),(0,0)]],
    'C': [[(1,2),(0,2),(0,0),(1,0)]],
    'D': [[(0,0),(0,2),(0.7,2),(1,1.3),(1,0.7),(0.7,0),(0,0)]],
    'E': [[(1,2),(0,2),(0,0),(1,0)],[(0,1),(0.7,1)]],
    'F': [[(1,2),(0,2),(0,0)],[(0,1),(0.7,1)]],
    'G': [[(1,2),(0,2),(0,0),(1,0),(1,1),(0.5,1)]],
    'H': [[(0,0),(0,2)],[(1,0),(1,2)],[(0,1),(1,1)]],
    'I': [[(0.5,0),(0.5,2)],[(0.1,2),(0.9,2)],[(0.1,0),(0.9,0)]],
    'J': [[(0,0.5),(0.5,0),(1,0),(1,2)]],
    'K': [[(0,0),(0,2)],[(1,2),(0,1),(1,0)]],
    'L': [[(0,2),(0,0),(1,0)]],
    'M': [[(0,0),(0,2),(0.5,1),(1,2),(1,0)]],
    'N': [[(0,0),(0,2),(1,0),(1,2)]],
    'O': [[(0,0),(1,0),(1,2),(0,2),(0,0)]],
    'P': [[(0,0),(0,2),(1,2),(1,1),(0,1)]],
    'Q': [[(0,0),(1,0),(1,2),(0,2),(0,0)],[(0.5,0.5),(1.1,-0.2)]],
    'R': [[(0,0),(0,2),(1,2),(1,1),(0,1)],[(0.4,1),(1,0)]],
    'S': [[(1,2),(0,2),(0,1),(1,1),(1,0),(0,0)]],
    'T': [[(0.5,0),(0.5,2)],[(0,2),(1,2)]],
    'U': [[(0,2),(0,0),(1,0),(1,2)]],
    'V': [[(0,2),(0.5,0),(1,2)]],
    'W': [[(0,2),(0.25,0),(0.5,1),(0.75,0),(1,2)]],
    'X': [[(0,0),(1,2)],[(0,2),(1,0)]],
    'Y': [[(0,2),(0.5,1),(1,2)],[(0.5,1),(0.5,0)]],
    'Z': [[(0,2),(1,2),(0,0),(1,0)]],
    '-': [[(0.1,1),(0.9,1)]],
    '_': [[(0,0),(1,0)]],
    ':': [[(0.5,1.5),(0.5,1.6)],[(0.5,0.4),(0.5,0.5)]],
    '.': [[(0.4,0),(0.6,0)]],
    '/': [[(0,0),(1,2)]],
    ' ': [],
    '+': [[(0.1,1),(0.9,1)],[(0.5,0.2),(0.5,1.8)]],
    '|': [[(0.5,0),(0.5,2)]],
}

def text_to_polylines(text: str, x: float, y: float, char_h: float = 2.2, char_w: float = 1.4, spacing: float = 0.5) -> List[List[Tuple[float, float]]]:
    """Render string into 2D polyline toolpaths using single-stroke font."""
    strokes = []
    curr_x = x
    scale_x = char_w
    scale_y = char_h / 2.0
    for ch in text.upper():
        char_strokes = STROKE_FONT.get(ch, STROKE_FONT.get('?'))
        if char_strokes:
            for s in char_strokes:
                stroke_pts = [(curr_x + pt[0] * scale_x, y + pt[1] * scale_y) for pt in s]
                strokes.append(stroke_pts)
        curr_x += char_w + spacing
    return strokes


# ---------------------------------------------------------------------------
# Project Metadata & File Scanner
# ---------------------------------------------------------------------------

class ProjectInfo:
    """Encapsulates PCB project specifications, visual specs, and layer paths."""
    def __init__(self, folder_path, metadata):
        self.folder_path = os.path.abspath(folder_path)
        self.metadata = metadata
        
        pcb_info = metadata.get("pcb_info", {})
        self.pcb_id = pcb_info.get("pcb_id", os.path.basename(folder_path))
        self.project_name = pcb_info.get("project_name", self.pcb_id)
        self.revision = pcb_info.get("revision", "v1.0")
        
        batch = pcb_info.get("batch", {})
        self.quantity = int(batch.get("quantity", 1))
        self.unit_id_format = batch.get("unit_id_format", "{pcb_id}-{index:03d}")
        self.unit_ids = batch.get("pcb_unit_ids", [
            self.unit_id_format.format(pcb_id=self.pcb_id, index=i+1) for i in range(self.quantity)
        ])
        
        # Physical specs
        phy = metadata.get("physical_specs", {})
        dims = phy.get("dimensions_mm", {})
        self.width = float(dims.get("width", 50.0))
        self.height = float(dims.get("height", 50.0))
        self.thickness = float(dims.get("thickness", 1.6))
        self.shape = phy.get("shape", "rectangular").lower()
        self.auto_dims = bool(phy.get("auto_dims", True))
        self._prefetched_outline_gp = None

        # Visual specs (Solder mask color priority)
        vis = metadata.get("visual_specs", {})
        sm = vis.get("solder_mask", {})
        self.solder_mask_color = sm.get("top_color", "green").lower()
        self.silkscreen_color = vis.get("silkscreen", {}).get("top_color", "white").lower()
        
        # Layer file paths
        pcb_files = metadata.get("pcb_files", {})
        layers = pcb_files.get("layers", {})
        local_dir = os.path.join(self.folder_path, pcb_files.get("local_dir", "./"))
        
        self.outline_file = self._resolve_layer(local_dir, layers.get("outline", {}).get("file"), [
            "*Edge_Cuts*.gbr", "*BoardOutline*.GKO", "*.gm1", "*.gko"
        ])
        self.copper_top = self._resolve_layer(local_dir, layers.get("copper_top", {}).get("file"), [
            "*F_Cu*.gbr", "*TopLayer*.GTL", "*.gtl"
        ])
        self.copper_bottom = self._resolve_layer(local_dir, layers.get("copper_bottom", {}).get("file"), [
            "*B_Cu*.gbr", "*BottomLayer*.GBL", "*.gbl"
        ])
        self.mask_top = self._resolve_layer(local_dir, layers.get("mask_top", {}).get("file"), [
            "*F_Mask*.gbr", "*TopSolderMask*.GTS", "*.gts"
        ])
        self.mask_bottom = self._resolve_layer(local_dir, layers.get("mask_bottom", {}).get("file"), [
            "*B_Mask*.gbr", "*BottomSolderMask*.GBS", "*.gbs"
        ])
        self.silkscreen_top = self._resolve_layer(local_dir, layers.get("silkscreen_top", {}).get("file"), [
            "*F_Silkscreen*.gbr", "*F_Silk*.gbr", "*TopSilkscreen*.GTO", "*.gto"
        ])
        self.silkscreen_bottom = self._resolve_layer(local_dir, layers.get("silkscreen_bottom", {}).get("file"), [
            "*B_Silkscreen*.gbr", "*B_Silk*.gbr", "*BottomSilkscreen*.GBO", "*.gbo"
        ])
        
        # Drills
        self.drill_files = self._find_drill_files(local_dir, layers)

        # Allocate exact width and length directly from the Gerber outline / copper bounds
        if self.auto_dims:
            self._allocate_dims_from_gerbers()

    def _allocate_dims_from_gerbers(self):
        try:
            import gerber_to_gcode
            if self.outline_file and os.path.exists(self.outline_file):
                gp = gerber_to_gcode.GerberParser(self.outline_file)
                gp.parse()
                self._prefetched_outline_gp = gp
                if gp.raw_bounds:
                    gw = round(float(gp.raw_bounds[2] - gp.raw_bounds[0]), 2)
                    gh = round(float(gp.raw_bounds[3] - gp.raw_bounds[1]), 2)
                    if gw > 0.5 and gh > 0.5:
                        self.width = gw
                        self.height = gh
                        return
            xs, ys = [], []
            for fp in (self.copper_top, self.copper_bottom, self.mask_top, self.silkscreen_top):
                if fp and os.path.exists(fp):
                    gp = gerber_to_gcode.GerberParser(fp)
                    gp.parse()
                    if gp.raw_bounds:
                        xs.extend((float(gp.raw_bounds[0]), float(gp.raw_bounds[2])))
                        ys.extend((float(gp.raw_bounds[1]), float(gp.raw_bounds[3])))
            if xs and ys:
                gw = round(max(xs) - min(xs), 2)
                gh = round(max(ys) - min(ys), 2)
                if gw > 0.5 and gh > 0.5:
                    self.width = gw
                    self.height = gh
        except Exception as e:
            print(f"[WARN] Gerber dimension allocation fallback ({self.pcb_id}): {e}")
        
    def _resolve_layer(self, base_dir, declared_name, patterns):
        if declared_name:
            p = os.path.join(base_dir, declared_name)
            if os.path.exists(p):
                return p
            p = os.path.join(self.folder_path, declared_name)
            if os.path.exists(p):
                return p
        for pat in patterns:
            matches = glob.glob(os.path.join(self.folder_path, pat))
            if matches:
                return matches[0]
        return None

    def _find_drill_files(self, base_dir, layers):
        drls = []
        drills_info = layers.get("drills", {})
        if isinstance(drills_info, dict):
            for k, v in drills_info.items():
                if isinstance(v, dict) and "file" in v:
                    fp = os.path.join(base_dir, v["file"])
                    if os.path.exists(fp) and fp not in drls:
                        drls.append(fp)
        for ext in ["*.drl", "*.DRL", "*.txt", "*.xln"]:
            for match in glob.glob(os.path.join(self.folder_path, ext)):
                if match not in drls:
                    drls.append(match)
        return drls


def scan_projects(root_dir=".", selected_projects: Optional[List[str]] = None):
    """Discover folders containing project_metadata.json.
    
    If selected_projects is provided, only matches whose folder name, folder path,
    or pcb_id / project_name match one of the entries in selected_projects are included.
    """
    projects = []
    search_dirs = [root_dir] + [
        os.path.join(root_dir, d) for d in os.listdir(root_dir)
        if os.path.isdir(os.path.join(root_dir, d)) and not d.startswith(".") and d not in ("pcb_env", "manufacture_gcode", "manufacture_svg", "manufacture_guides")
    ]
    for d in search_dirs:
        meta_path = os.path.join(d, "project_metadata.json")
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                p = ProjectInfo(d, meta)
                if selected_projects:
                    folder_base = os.path.basename(os.path.normpath(d))
                    match = any(
                        s.strip() in (d, folder_base, p.pcb_id, p.project_name)
                        for s in selected_projects if s.strip()
                    )
                    if not match:
                        continue
                projects.append(p)
            except Exception as e:
                print(f"[WARN] Error reading {meta_path}: {e}")
    return projects


# ---------------------------------------------------------------------------
# Fixture Clamping Keep-Out Manager (pcb_holders.json)
# ---------------------------------------------------------------------------

class HolderManager:
    """
    Manages common single-half CNC bed locking washer clamps and the fixed bed Z-zero limit switch danger zone.
    Since locking points belong to the CNC bed (one bed half), each clamp protects both the Front Half
    (y_bed) and the Y-shifted Back Half (y_bed + y_split) on an A4 sheet without drilling the PCB.
    """
    def __init__(self, json_path="pcb_holders.json", y_split: float = 145.0, bed_travel_y: float = 170.0,
                 config: Optional[Dict] = None):
        self.holders: List[Dict[str, Any]] = []
        self.exclusion_polygons = []
        self.bed_exclusion_front = []
        self.bed_exclusion_back = []
        self._sheet_union = None
        self._bed_union_front = None
        self._bed_union_back = None
        self.y_split = float(y_split)
        self.bed_travel_y = float(bed_travel_y)
        self.config = config or {}
        self.z_probe_switch: Dict[str, Any] = {
            "enabled": True,
            "x_mm": 272.001,
            "y_mm": 135.002,
            "width_mm": 7.0,
            "length_mm": 20.0,
            "danger_margin_mm": 6.0,
            "label": "Z-ZERO LIMIT SWITCH (DANGER ZONE)",
        }
        self.load(json_path)

    def _build_holder_poly(self, h: Dict[str, Any], y_offset: float = 0.0):
        x = float(h.get("x", 0.0))
        y = float(h.get("y", 0.0)) + y_offset
        gap = float(h.get("holder_gap", 3.0))
        shape = h.get("shape", "circle").lower()
        if shape == "circle":
            dia = float(h.get("diameter", 10.0))
            rad = (dia / 2.0) + gap
            return Point(x, y).buffer(rad)
        w = float(h.get("width", 10.0))
        l = float(h.get("length", 20.0))
        hw = (w / 2.0) + gap
        hl = (l / 2.0) + gap
        return box(x - hw, y - hl, x + hw, y + hl)

    def load(self, json_path):
        file_z_sw = {}
        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.holders = data.get("holders", [])
                file_z_sw = data.get("z_probe_limit_switch", {}) or {}
                for h in self.holders:
                    # Common bed locking point protects Front Half on bed AND Shifted Back Half (+y_split)
                    sheet_poly_front = self._build_holder_poly(h, y_offset=0.0)
                    self.exclusion_polygons.append(sheet_poly_front)
                    is_common = bool(h.get("common_for_both_halves", True)) or (float(h.get("y", 0.0)) <= self.bed_travel_y)
                    if is_common:
                        self.exclusion_polygons.append(self._build_holder_poly(h, y_offset=self.y_split))
                        self.bed_exclusion_front.append(sheet_poly_front)
                        self.bed_exclusion_back.append(sheet_poly_front)
                    else:
                        hy = float(h.get("y", 0.0))
                        if hy <= self.y_split:
                            self.bed_exclusion_front.append(sheet_poly_front)
                        else:
                            self.bed_exclusion_back.append(self._build_holder_poly(h, y_offset=-self.y_split))
                print(f"[INFO] Loaded {len(self.holders)} common single-half bed washer clamps from {json_path}.")
            except Exception as e:
                print(f"[ERROR] Failed parsing {json_path}: {e}")
        else:
            print(f"[WARN] Holders config {json_path} not found. Operating with zero fixture keepouts.")

        cfg_z_sw = self.config.get("guides_and_fixturing", {}).get("z_probe_limit_switch", {}) or {}
        self.z_probe_switch.update(file_z_sw)
        self.z_probe_switch.update(cfg_z_sw)
        if self.z_probe_switch.get("enabled", True):
            sx = float(self.z_probe_switch.get("x_mm", 272.001))
            sy = float(self.z_probe_switch.get("y_mm", 135.002))
            sw = float(self.z_probe_switch.get("width_mm", 7.0)) / 2.0 + float(self.z_probe_switch.get("danger_margin_mm", 6.0))
            sl = float(self.z_probe_switch.get("length_mm", 20.0)) / 2.0 + float(self.z_probe_switch.get("danger_margin_mm", 6.0))
            sw_front = box(sx - sw, sy - sl, sx + sw, sy + sl)
            self.exclusion_polygons.append(sw_front)
            self.exclusion_polygons.append(box(sx - sw, sy + self.y_split - sl, sx + sw, sy + self.y_split + sl))
            self.bed_exclusion_front.append(sw_front)
            self.bed_exclusion_back.append(sw_front)

        self._sheet_union = ops.unary_union(self.exclusion_polygons) if self.exclusion_polygons else None
        self._bed_union_front = ops.unary_union(self.bed_exclusion_front) if self.bed_exclusion_front else None
        self._bed_union_back = ops.unary_union(self.bed_exclusion_back) if self.bed_exclusion_back else None

    def collides_with(self, geom) -> bool:
        """Check if geometry intersects any physical bed washer clamp or Z-switch danger zone."""
        if self._sheet_union is not None:
            return geom.intersects(self._sheet_union)
        for ex in self.exclusion_polygons:
            if geom.intersects(ex):
                return True
        return False

    def get_bed_union(self, half: str = "front", tool_radius: float = 0.0):
        u = self._bed_union_back if half == "back" else self._bed_union_front
        if u is None:
            return None
        return u.buffer(tool_radius) if tool_radius > 1e-6 else u

    def is_bed_point_blocked(self, x: float, y: float, half: str = "front", tool_radius: float = 0.0) -> bool:
        ex = self.get_bed_union(half=half, tool_radius=tool_radius)
        if ex is None:
            return False
        return Point(x, y).intersects(ex)

    @staticmethod
    def _extract_lines(geom) -> List[List[Tuple[float, float]]]:
        out: List[List[Tuple[float, float]]] = []
        if geom is None or geom.is_empty:
            return out
        gtype = geom.geom_type
        if gtype == "LineString":
            coords = [(float(c[0]), float(c[1])) for c in geom.coords]
            if len(coords) >= 2:
                out.append(coords)
        elif gtype in ("MultiLineString", "GeometryCollection"):
            for g in geom.geoms:
                out.extend(HolderManager._extract_lines(g))
        return out

    def clip_polylines_to_bed(
        self,
        polylines: List[List[Tuple[float, float]]],
        half: str = "front",
        tool_radius: float = 0.0,
    ) -> Tuple[List[List[Tuple[float, float]]], int]:
        """Clip polylines so no cutting/engraving path enters any bed holder keep-out zone."""
        ex = self.get_bed_union(half=half, tool_radius=tool_radius)
        if ex is None:
            return polylines, 0
        clipped: List[List[Tuple[float, float]]] = []
        trimmed_count = 0
        for poly in polylines:
            if not poly or len(poly) < 2:
                continue
            ls = LineString(poly)
            if not ls.intersects(ex):
                clipped.append(poly)
            else:
                trimmed_count += 1
                diff = ls.difference(ex)
                clipped.extend(self._extract_lines(diff))
        return clipped, trimmed_count

    def clip_ops_to_bed(
        self,
        ops_list: List[Tuple[List[Tuple[float, float]], float]],
        half: str = "front",
        tool_radius: float = 0.0,
    ) -> Tuple[List[Tuple[List[Tuple[float, float]], float]], int]:
        """Clip (polyline, z_depth) cutout operations against bed holder keep-out zones."""
        ex = self.get_bed_union(half=half, tool_radius=tool_radius)
        if ex is None:
            return ops_list, 0
        clipped: List[Tuple[List[Tuple[float, float]], float]] = []
        trimmed_count = 0
        for seg, z_d in ops_list:
            if not seg or len(seg) < 2:
                continue
            ls = LineString(seg)
            if not ls.intersects(ex):
                clipped.append((seg, z_d))
            else:
                trimmed_count += 1
                for c_seg in self._extract_lines(ls.difference(ex)):
                    clipped.append((c_seg, z_d))
        return clipped, trimmed_count

    def find_safe_verification_point(
        self,
        target_x: float = 20.0,
        target_y: float = 20.0,
        half: str = "front",
        max_x: float = 200.0,
        max_y: float = 140.0,
    ) -> Tuple[float, float]:
        """Return (target_x, target_y) if clear of holders, otherwise nearest safe bed coordinate."""
        if not self.is_bed_point_blocked(target_x, target_y, half=half, tool_radius=2.0):
            return (target_x, target_y)
        best_pt = (target_x, target_y)
        best_d2 = float("inf")
        y_hi = min(max_y, self.y_split - 5.0)
        for y in range(10, max(15, int(y_hi)), 5):
            for x in range(10, max(15, int(max_x)), 5):
                if not self.is_bed_point_blocked(float(x), float(y), half=half, tool_radius=2.0):
                    d2 = (x - target_x) ** 2 + (y - target_y) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        best_pt = (float(x), float(y))
        return best_pt


# ---------------------------------------------------------------------------
# Gerber & Excellon Layer Geometry Normalizer
# ---------------------------------------------------------------------------

class LayerGeometryCache:
    """Parses and normalizes Gerber and Excellon geometry to (0,0) canonical origin."""
    def __init__(self):
        self.cache = {}
        self.toolpath_cache = {}

    def get_clearing_toolpaths(
        self,
        project: ProjectInfo,
        layer_key: str,
        tool_dia: float = 0.2,
        passes: int = 1,
        stepover: float = 0.55,
        clear_copper: bool = True,
        clear_tool_dia: float = 1.0,
        clear_stepover: float = 0.55,
        inside_only: bool = False,
    ) -> Dict[str, List[List[Tuple[float, float]]]]:
        """Cache hybrid bulk+fine copper clearing or inside-pad pocket polylines per project+layer+params."""
        key = (
            project.pcb_id,
            layer_key,
            round(float(tool_dia), 3),
            int(passes),
            round(float(stepover), 3),
            bool(clear_copper),
            round(float(clear_tool_dia), 3),
            round(float(clear_stepover), 3),
            bool(inside_only),
        )
        if key in self.toolpath_cache:
            return self.toolpath_cache[key]
        import gerber_to_gcode
        u_data = self.get_project_layers(project)
        geom = u_data.get(layer_key)
        result = {"bulk_loops": [], "fine_loops": []}
        if geom is not None:
            try:
                mb = (0.0, 0.0, u_data["width"], u_data["height"])
                gen = gerber_to_gcode.ToolpathGenerator(
                    geom,
                    master_bounds=mb,
                    tool_dia=tool_dia,
                    passes=passes,
                    stepover=stepover,
                    clear_copper=clear_copper,
                    clear_tool_dia=clear_tool_dia,
                    clear_stepover=clear_stepover,
                    board_boundary_geom=u_data.get("board_poly"),
                    inside_only=inside_only,
                )
                res = gen.generate_clearing()
                result = {
                    "bulk_loops": res.get("bulk_loops") or [],
                    "fine_loops": res.get("fine_loops") or [],
                }
            except Exception as e:
                print(f"[WARN] Toolpath generation error ({project.pcb_id} {layer_key}): {e}")
        self.toolpath_cache[key] = result
        return result

    def get_toolpaths(
        self,
        project: ProjectInfo,
        layer_key: str,
        tool_dia: float = 0.2,
        passes: int = 1,
        clear_copper: bool = False,
        inside_only: bool = False,
    ):
        """Return polylines for a layer/tool configuration (backward-compatible helper)."""
        res = self.get_clearing_toolpaths(
            project,
            layer_key,
            tool_dia=tool_dia,
            passes=passes,
            clear_copper=clear_copper,
            clear_tool_dia=0.0,
            inside_only=inside_only,
        )
        return res["fine_loops"]

    def get_project_layers(self, project: ProjectInfo):
        if project.pcb_id in self.cache:
            return self.cache[project.pcb_id]

        import gerber_to_gcode

        data = {
            "origin_offset": (0.0, 0.0),
            "raw_origin_offset": (0.0, 0.0),
            "width": project.width,
            "height": project.height,
            "copper_top": None,
            "copper_bottom": None,
            "mask_top": None,
            "mask_bottom": None,
            "silkscreen_top": None,
            "silkscreen_bottom": None,
            "outline": None,
            "board_poly": None,
            "drills": {},  # {dia_mm: [(x, y), ...]}
        }

        # 1. Parse Outline to find canonical origin (lower-left zeroing)
        ox, oy = 0.0, 0.0
        has_outline_origin = False
        if project.outline_file and os.path.exists(project.outline_file):
            try:
                gp = getattr(project, "_prefetched_outline_gp", None)
                if gp is None:
                    gp = gerber_to_gcode.GerberParser(project.outline_file)
                    gp.parse()
                if gp.raw_bounds:
                    ox, oy = gp.raw_bounds[0], gp.raw_bounds[1]
                    data["width"] = gp.raw_bounds[2] - gp.raw_bounds[0]
                    data["height"] = gp.raw_bounds[3] - gp.raw_bounds[1]
                    has_outline_origin = True
                data["outline"] = gp.copper
                data["board_poly"] = gerber_to_gcode.build_board_polygon(
                    gp.raw_paths, fallback_bounds=gp.raw_bounds
                )
            except Exception as e:
                print(f"[WARN] Outline parse error {project.outline_file}: {e}")

        # 2. Parse Top Copper
        if project.copper_top and os.path.exists(project.copper_top):
            try:
                gp = gerber_to_gcode.GerberParser(project.copper_top)
                gp.parse()
                data["copper_top"] = gp.copper
                if not has_outline_origin and gp.raw_bounds:
                    ox, oy = gp.raw_bounds[0], gp.raw_bounds[1]
                    data["width"] = gp.raw_bounds[2] - gp.raw_bounds[0]
                    data["height"] = gp.raw_bounds[3] - gp.raw_bounds[1]
                    has_outline_origin = True
            except Exception as e:
                print(f"[WARN] Top Copper parse error {project.copper_top}: {e}")

        # 3. Parse Bottom Copper
        if project.copper_bottom and os.path.exists(project.copper_bottom):
            try:
                gp = gerber_to_gcode.GerberParser(project.copper_bottom)
                gp.parse()
                data["copper_bottom"] = gp.copper
            except Exception as e:
                print(f"[WARN] Bottom Copper parse error {project.copper_bottom}: {e}")

        # 4. Parse Solder Masks
        if project.mask_top and os.path.exists(project.mask_top):
            try:
                gp = gerber_to_gcode.GerberParser(project.mask_top)
                gp.parse()
                data["mask_top"] = gp.copper
            except Exception as e:
                print(f"[WARN] Top Mask parse error: {e}")

        if project.mask_bottom and os.path.exists(project.mask_bottom):
            try:
                gp = gerber_to_gcode.GerberParser(project.mask_bottom)
                gp.parse()
                data["mask_bottom"] = gp.copper
            except Exception as e:
                print(f"[WARN] Bottom Mask parse error: {e}")

        # 5. Parse Silkscreens
        if project.silkscreen_top and os.path.exists(project.silkscreen_top):
            try:
                gp = gerber_to_gcode.GerberParser(project.silkscreen_top)
                gp.parse()
                data["silkscreen_top"] = gp.copper
            except Exception as e:
                print(f"[WARN] Top Silkscreen parse error: {e}")

        if project.silkscreen_bottom and os.path.exists(project.silkscreen_bottom):
            try:
                gp = gerber_to_gcode.GerberParser(project.silkscreen_bottom)
                gp.parse()
                data["silkscreen_bottom"] = gp.copper
            except Exception as e:
                print(f"[WARN] Bottom Silkscreen parse error: {e}")

        # 6. Parse Drill Files with Standardized Tool Binning + Coordinate Deduplication
        seen_drills = set()
        for drl_path in project.drill_files:
            try:
                dp = gerber_to_gcode.ExcellonParser(drl_path)
                dp.parse()
                for (tool_id, hx, hy) in dp.holes:
                    raw_dia = dp.tools.get(tool_id, 0.8)
                    norm_x = hx - ox
                    norm_y = hy - oy
                    
                    dia_key = self.standardize_tool_dia(raw_dia)
                    dedup_key = (dia_key, round(norm_x, 3), round(norm_y, 3))
                    if dedup_key in seen_drills:
                        continue
                    seen_drills.add(dedup_key)
                    if dia_key not in data["drills"]:
                        data["drills"][dia_key] = []
                    data["drills"][dia_key].append((norm_x, norm_y))
            except Exception as e:
                print(f"[WARN] Drill parse error {drl_path}: {e}")

        # 7. Normalize all Shapely geometries to canonical (0, 0) origin
        if ox != 0.0 or oy != 0.0:
            for k in ["outline", "board_poly", "copper_top", "copper_bottom", "mask_top", "mask_bottom", "silkscreen_top", "silkscreen_bottom"]:
                if data.get(k) is not None:
                    data[k] = translate(data[k], xoff=-ox, yoff=-oy)

        if data.get("board_poly") is None and data["width"] > 0 and data["height"] > 0:
            data["board_poly"] = box(0.0, 0.0, data["width"], data["height"])

        data["raw_origin_offset"] = (ox, oy)
        data["origin_offset"] = (0.0, 0.0)

        self.cache[project.pcb_id] = data
        return data

    @staticmethod
    def standardize_tool_dia(dia):
        """Map fractional or unusual drill diameters to standard CNC bit sizes."""
        standards = [0.3, 0.4, 0.5, 0.6, 0.7, 0.75, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.8, 2.0, 2.5, 3.0]
        for s in standards:
            if abs(dia - s) <= 0.05:
                return s
        return round(dia, 2)


# ---------------------------------------------------------------------------
# Breakaway / Snapping Mode Configuration & Shared Seam Geometry Helpers
# ---------------------------------------------------------------------------

BREAKAWAY_MODES = {
    "drilling_only": {"drilling": True, "milling": False, "vbit": False, "label": "Drilling Only (Mouse Bites)"},
    "milling_only": {"drilling": False, "milling": True, "vbit": False, "label": "Milling Only (Routing Tabs)"},
    "v_bit_only": {"drilling": False, "milling": False, "vbit": True, "label": "V-Bit Only"},
    "drilling_and_milling": {"drilling": True, "milling": True, "vbit": False, "label": "Both Drilling & Milling"},
    "v_bit_and_milling": {"drilling": False, "milling": True, "vbit": True, "label": "Both V-Bit & Milling"},
}


def normalize_breakaway_mode(raw_mode: Optional[str]) -> str:
    """Normalize breakaway mode strings from JSON config into one of the 5 canonical modes."""
    if not raw_mode:
        return "v_bit_and_milling"
    key = str(raw_mode).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "drilling": "drilling_only",
        "drilling_only": "drilling_only",
        "mouse_bites": "drilling_only",
        "milling": "milling_only",
        "milling_only": "milling_only",
        "routing_tabs": "milling_only",
        "vbit": "v_bit_only",
        "v_bit": "v_bit_only",
        "vbit_only": "v_bit_only",
        "v_bit_only": "v_bit_only",
        "drilling_and_milling": "drilling_and_milling",
        "both_drilling_and_milling": "drilling_and_milling",
        "milling_and_drilling": "drilling_and_milling",
        "v_bit_and_milling": "v_bit_and_milling",
        "vbit_and_milling": "v_bit_and_milling",
        "both_v_bit_and_milling": "v_bit_and_milling",
        "milling_and_v_bit": "v_bit_and_milling",
    }
    if key in aliases:
        return aliases[key]
    if key in BREAKAWAY_MODES:
        return key
    print(f"[WARN] Unknown breakaway_mode '{raw_mode}', falling back to 'v_bit_and_milling'.")
    return "v_bit_and_milling"


@dataclass
class BreakawayConfig:
    """Configurable breakaway/snapping settings parsed from manufacture_config.json."""
    mode: str = "v_bit_and_milling"
    retention_tab_count: int = 2
    retention_tab_width_mm: float = 2.0
    smooth_edge_finishing: bool = True
    smooth_edge_recess_mm: float = 0.15
    mouse_bite_drill_dia_mm: float = 0.8
    mouse_bite_pitch_mm: float = 1.5
    milling_tool_dia_mm: float = 1.0
    milling_cut_depth_per_side_mm: float = -0.85
    v_bit_score_depth_per_side_mm: float = -0.65
    v_bit_tab_depth_per_side_mm: float = -0.55

    @property
    def use_drilling(self) -> bool:
        return BREAKAWAY_MODES[self.mode]["drilling"]

    @property
    def use_milling(self) -> bool:
        return BREAKAWAY_MODES[self.mode]["milling"]

    @property
    def use_vbit(self) -> bool:
        return BREAKAWAY_MODES[self.mode]["vbit"]

    @property
    def label(self) -> str:
        return BREAKAWAY_MODES[self.mode]["label"]

    @classmethod
    def from_config(cls, config: Optional[Dict]) -> "BreakawayConfig":
        tag_cfg = (config or {}).get("pcb_tag_strip", {})
        mode = normalize_breakaway_mode(tag_cfg.get("breakaway_mode", "v_bit_and_milling"))
        return cls(
            mode=mode,
            retention_tab_count=2 if (BREAKAWAY_MODES[mode]["milling"] or BREAKAWAY_MODES[mode]["vbit"]) else 0,
            retention_tab_width_mm=float(tag_cfg.get("retention_tab_width_mm", 2.0)),
            smooth_edge_finishing=bool(tag_cfg.get("smooth_edge_finishing", True)),
            smooth_edge_recess_mm=float(tag_cfg.get("smooth_edge_recess_mm", 0.15)),
            mouse_bite_drill_dia_mm=float(tag_cfg.get("mouse_bite_drill_dia_mm", 0.8)),
            mouse_bite_pitch_mm=float(tag_cfg.get("mouse_bite_pitch_mm", 1.5)),
            milling_tool_dia_mm=float(tag_cfg.get("milling_tool_dia_mm", 1.0)),
            milling_cut_depth_per_side_mm=float(tag_cfg.get("milling_cut_depth_per_side_mm", -0.85)),
            v_bit_score_depth_per_side_mm=float(tag_cfg.get("v_bit_score_depth_per_side_mm", -0.65)),
            v_bit_tab_depth_per_side_mm=float(tag_cfg.get("v_bit_tab_depth_per_side_mm", -0.55)),
        )


def compute_seam_breakaway_geometry(seam_length: float, cfg: BreakawayConfig) -> Dict[str, Any]:
    """
    Compute canonical 1D seam intervals [0, seam_length] and outward normal offsets
    (positive normal offset points into the stepping tag / waste side, away from PCB body)
    so that milling/V-bit edges break smoothly with zero rough PCB-edge protrusions.
    """
    L = max(0.0, float(seam_length))
    tool_rad = cfg.milling_tool_dia_mm / 2.0
    drill_rad = cfg.mouse_bite_drill_dia_mm / 2.0

    retention_tabs: List[Tuple[float, float]] = []
    milling_slots: List[Dict[str, Any]] = []
    vbit_scores: List[Dict[str, Any]] = []
    mouse_bites: List[Tuple[float, float]] = []  # (s_pos, outward_offset_into_tag)

    if cfg.use_milling or cfg.use_vbit:
        # Strictly enforce exactly two ~2.0 mm retention tabs distributed evenly along the tag
        tab_w = min(cfg.retention_tab_width_mm, max(1.0, L * 0.2))
        c1 = L / 3.0
        c2 = 2.0 * L / 3.0
        t1 = (c1 - tab_w / 2.0, c1 + tab_w / 2.0)
        t2 = (c2 - tab_w / 2.0, c2 + tab_w / 2.0)
        retention_tabs = [t1, t2]
        open_slots = [(0.0, t1[0]), (t1[1], t2[0]), (t2[1], L)]

        # Smooth-edge tool-radius offset into tag side keeps routed wall flush with PCB boundary
        mill_offset = tool_rad if cfg.smooth_edge_finishing else 0.0

        if cfg.use_milling:
            for (s0, s1) in open_slots:
                if s1 - s0 > 0.2:
                    milling_slots.append({
                        "start": s0, "end": s1, "offset": mill_offset,
                        "depth": cfg.milling_cut_depth_per_side_mm, "kind": "through_slot"
                    })
            # In milling-only mode, also route a flush partial-depth relief across the 2 tabs
            # so hand snapping fractures cleanly along the exact PCB boundary without burrs
            if cfg.mode == "milling_only" and cfg.smooth_edge_finishing:
                for (t0, t1_e) in retention_tabs:
                    milling_slots.append({
                        "start": t0, "end": t1_e, "offset": mill_offset,
                        "depth": -0.50, "kind": "tab_relief"
                    })

        if cfg.use_vbit:
            if cfg.mode == "v_bit_only":
                for (s0, s1) in open_slots:
                    if s1 - s0 > 0.2:
                        vbit_scores.append({
                            "start": s0, "end": s1, "offset": 0.0,
                            "depth": cfg.milling_cut_depth_per_side_mm, "kind": "v_through"
                        })
                for (t0, t1_e) in retention_tabs:
                    vbit_scores.append({
                        "start": t0, "end": t1_e, "offset": 0.0,
                        "depth": cfg.v_bit_tab_depth_per_side_mm, "kind": "v_tab_score"
                    })
            else:
                # v_bit_and_milling: V-score overlaps each 2mm retention tab cleanly at exact edge
                for (t0, t1_e) in retention_tabs:
                    vbit_scores.append({
                        "start": max(0.0, t0 - 0.5), "end": min(L, t1_e + 0.5),
                        "offset": 0.0, "depth": cfg.v_bit_score_depth_per_side_mm, "kind": "v_tab_score"
                    })

        if cfg.use_drilling:
            # drilling_and_milling: place recessed mouse-bite perforations strictly inside the 2 tabs
            recess_off = max(0.0, drill_rad - cfg.smooth_edge_recess_mm) if cfg.smooth_edge_finishing else 0.0
            for (t0, t1_e) in retention_tabs:
                tc = 0.5 * (t0 + t1_e)
                mouse_bites.append((tc - 0.5, recess_off))
                mouse_bites.append((tc + 0.5, recess_off))
    else:
        # drilling_only: full line of mouse bites along the seam
        pitch = max(0.8, cfg.mouse_bite_pitch_mm)
        bite_count = int(L // pitch)
        for i in range(1, bite_count):
            mouse_bites.append((i * pitch, 0.0))

    return {
        "seam_length": L,
        "retention_tabs": retention_tabs,
        "milling_slots": milling_slots,
        "vbit_scores": vbit_scores,
        "mouse_bites": mouse_bites,
        "mode": cfg.mode,
    }


def build_tag_artwork(tag_x: float, tag_y: float, tag_len: float, tag_w: float,
                      attach_side: str, pcb_id: str, engrave_arrow: bool = True) -> Dict[str, Any]:
    """
    Build simplified stepping tag artwork containing ONLY:
    - The unique PCB / Unit ID (upright, never mirrored backwards)
    - A triangle arrow pointing directly toward the PCB body it references.
    attach_side='bottom' -> horizontal tag below PCB, arrow points +Y.
    attach_side='left'   -> vertical tag left of PCB, arrow points +X.
    attach_side='right'  -> vertical tag right of PCB (after X-mirror), arrow points -X.
    """
    char_h = 2.2
    char_w = 1.4
    spacing = 0.5
    tri_span = 3.4 if engrave_arrow else 0.0
    gap = 2.2 if engrave_arrow else 0.0
    text_len = max(0.0, len(pcb_id) * (char_w + spacing) - spacing)
    group_len = tri_span + gap + text_len

    # Auto-scale text and arrow spacing so they never overflow the tag strip box
    pad = 1.2
    avail_len = max(4.0, tag_len - 2.0 * pad)
    if group_len > avail_len and group_len > 0:
        s = avail_len / group_len
        char_h *= s
        char_w *= s
        spacing *= s
        tri_span *= s
        gap *= s
        text_len = max(0.0, len(pcb_id) * (char_w + spacing) - spacing)
        group_len = tri_span + gap + text_len

    start_offset = max(pad, (tag_len - group_len) / 2.0)

    triangle_poly: List[Tuple[float, float]] = []
    arrow_strokes: List[List[Tuple[float, float]]] = []
    id_text_strokes: List[List[Tuple[float, float]]] = []

    if attach_side == "bottom":
        if engrave_arrow:
            cx = tag_x + start_offset + tri_span / 2.0
            tip = (cx, tag_y + tag_w - 0.8)
            bl = (cx - min(1.6, tri_span * 0.45), tag_y + 1.0)
            br = (cx + min(1.6, tri_span * 0.45), tag_y + 1.0)
            triangle_poly = [tip, bl, br]
            arrow_strokes = [[tip, bl, br, tip]]
        tx = tag_x + start_offset + tri_span + gap
        ty = tag_y + (tag_w - char_h) / 2.0
        id_text_strokes = text_to_polylines(pcb_id, tx, ty, char_h=char_h, char_w=char_w, spacing=spacing)

    elif attach_side == "right":
        if engrave_arrow:
            cy = tag_y + start_offset + tri_span / 2.0
            tip = (tag_x + 0.8, cy)
            bb = (tag_x + tag_w - 1.0, cy - min(1.6, tri_span * 0.45))
            bt = (tag_x + tag_w - 1.0, cy + min(1.6, tri_span * 0.45))
            triangle_poly = [tip, bb, bt]
            arrow_strokes = [[tip, bb, bt, tip]]
        # Rotate upright text 90 deg CCW along +Y: (px, py) -> (x_base - py, ty + px)
        x_base = tag_x + (tag_w + char_h) / 2.0
        ty = tag_y + start_offset + tri_span + gap
        raw_text = text_to_polylines(pcb_id, 0.0, 0.0, char_h=char_h, char_w=char_w, spacing=spacing)
        for stroke in raw_text:
            id_text_strokes.append([(x_base - p[1], ty + p[0]) for p in stroke])

    else:  # attach_side == "left"
        if engrave_arrow:
            cy = tag_y + start_offset + tri_span / 2.0
            tip = (tag_x + tag_w - 0.8, cy)
            bb = (tag_x + 1.0, cy - min(1.6, tri_span * 0.45))
            bt = (tag_x + 1.0, cy + min(1.6, tri_span * 0.45))
            triangle_poly = [tip, bb, bt]
            arrow_strokes = [[tip, bb, bt, tip]]
        # Rotate upright text 90 deg CCW along +Y: (px, py) -> (x_base - py, ty + px)
        x_base = tag_x + (tag_w + char_h) / 2.0
        ty = tag_y + start_offset + tri_span + gap
        raw_text = text_to_polylines(pcb_id, 0.0, 0.0, char_h=char_h, char_w=char_w, spacing=spacing)
        for stroke in raw_text:
            id_text_strokes.append([(x_base - p[1], ty + p[0]) for p in stroke])

    return {
        "triangle_poly": triangle_poly,
        "arrow_strokes": arrow_strokes,
        "id_text_strokes": id_text_strokes,
    }


# ---------------------------------------------------------------------------
# Placed PCB Unit on A4 Panel (Supports 0° and 90° Rotations, Shortest-Edge Tag)
# ---------------------------------------------------------------------------

class PlacedUnit:
    """
    Represents a single PCB unit nested on an A4 sheet.
    The 5mm stepping tag is attached strictly along the SHORTEST edge of the PCB design.
    """
    def __init__(self, project: ProjectInfo, unit_id: str, x: float, y: float,
                 w: float, h: float, rotation_deg=0, tab_w=5.0, sheet_idx=0,
                 engrave_both_sides=False, engrave_arrow=True,
                 breakaway_cfg: Optional[BreakawayConfig] = None):
        self.project = project
        self.unit_id = unit_id
        self.sheet_idx = sheet_idx
        self.x = x  # lower-left X on sheet
        self.y = y  # lower-left Y on sheet
        self.w = w  # bounding box width on sheet
        self.h = h  # bounding box height on sheet
        self.rotation_deg = rotation_deg
        self.tab_w = tab_w
        self.engrave_both_sides = engrave_both_sides
        self.engrave_arrow = engrave_arrow
        self.breakaway_cfg = breakaway_cfg or BreakawayConfig()

        self.pcb_w = project.width
        self.pcb_h = project.height
        self.shortest_edge_is_width = (self.pcb_w <= self.pcb_h)
        self.shortest_edge_len = min(self.pcb_w, self.pcb_h)

        # Bounding box of full unit (PCB + 5mm tag)
        self.full_box = box(x, y, x + w, y + h)

        # Determine whether the stepping tag is on the 'bottom' (horizontal seam) or 'left' (vertical seam)
        if rotation_deg == 0:
            self.attach_side = "bottom" if self.shortest_edge_is_width else "left"
        else:  # rotation_deg == 90
            # Rotating 90 deg swaps horizontal & vertical axes
            self.attach_side = "left" if self.shortest_edge_is_width else "bottom"

        if self.attach_side == "bottom":
            self.pcb_sheet_w = self.pcb_w if rotation_deg == 0 else self.pcb_h
            self.pcb_sheet_h = self.pcb_h if rotation_deg == 0 else self.pcb_w
            self.tab_box = box(x, y, x + self.pcb_sheet_w, y + tab_w)
            self.pcb_box = box(x, y + tab_w, x + self.pcb_sheet_w, y + tab_w + self.pcb_sheet_h)
            self.seam_line = [(x, y + tab_w), (x + self.pcb_sheet_w, y + tab_w)]
            seam_len = self.pcb_sheet_w
        else:
            self.pcb_sheet_w = self.pcb_w if rotation_deg == 0 else self.pcb_h
            self.pcb_sheet_h = self.pcb_h if rotation_deg == 0 else self.pcb_w
            self.tab_box = box(x, y, x + tab_w, y + self.pcb_sheet_h)
            self.pcb_box = box(x + tab_w, y, x + tab_w + self.pcb_sheet_w, y + self.pcb_sheet_h)
            self.seam_line = [(x + tab_w, y), (x + tab_w, y + self.pcb_sheet_h)]
            seam_len = self.pcb_sheet_h

        # Compute breakaway seam geometry (retention tabs, milling slots, V-bit scores, mouse bites)
        self.seam_geom = compute_seam_breakaway_geometry(seam_len, self.breakaway_cfg)
        self.retention_tabs_sheet: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
        self.milling_slot_segs: List[Dict[str, Any]] = []
        self.vbit_score_segs: List[Dict[str, Any]] = []
        self.mouse_bites: List[Tuple[float, float]] = []

        for (t0, t1) in self.seam_geom["retention_tabs"]:
            self.retention_tabs_sheet.append((self._seam_pt(t0, 0.0), self._seam_pt(t1, 0.0)))
        for sl in self.seam_geom["milling_slots"]:
            self.milling_slot_segs.append({
                "pts": [self._seam_pt(sl["start"], sl["offset"]), self._seam_pt(sl["end"], sl["offset"])],
                "depth": sl["depth"],
                "kind": sl["kind"],
            })
        for vs in self.seam_geom["vbit_scores"]:
            self.vbit_score_segs.append({
                "pts": [self._seam_pt(vs["start"], vs["offset"]), self._seam_pt(vs["end"], vs["offset"])],
                "depth": vs["depth"],
                "kind": vs["kind"],
            })
        for (s_pos, n_off) in self.seam_geom["mouse_bites"]:
            self.mouse_bites.append(self._seam_pt(s_pos, n_off))

        # Unique instance PCB ID + Triangle arrow pointing toward board
        self.seam_len = seam_len
        art = build_tag_artwork(
            tag_x=x, tag_y=y, tag_len=seam_len, tag_w=tab_w,
            attach_side=self.attach_side, pcb_id=self.unit_id,
            engrave_arrow=self.engrave_arrow,
        )
        self.triangle_poly = art["triangle_poly"]
        self.arrow_lines = art["arrow_strokes"]
        self.id_text_lines = art["id_text_strokes"]

    def get_mirrored_tag_artwork(self, sheet_w: float) -> Dict[str, Any]:
        """
        Return stepping tag artwork positioned cleanly inside the X-mirrored tag box
        (flipped horizontally along Y-axis) with UPRIGHT readable unique unit_id text.
        """
        tb = self.tab_box.bounds
        mtx0 = sheet_w - tb[2]
        mty0 = tb[1]
        mir_side = "right" if self.attach_side == "left" else "bottom"
        return build_tag_artwork(
            tag_x=mtx0, tag_y=mty0, tag_len=self.seam_len, tag_w=self.tab_w,
            attach_side=mir_side, pcb_id=self.unit_id, engrave_arrow=self.engrave_arrow,
        )

    def _seam_pt(self, s_pos: float, into_tag_offset: float) -> Tuple[float, float]:
        """Map 1D position along the seam and normal offset (into stepping tag) to sheet coords."""
        if self.attach_side == "bottom":
            return (self.x + s_pos, self.y + self.tab_w - into_tag_offset)
        return (self.x + self.tab_w - into_tag_offset, self.y + s_pos)

    def to_sheet_coords(self, px: float, py: float) -> Tuple[float, float]:
        """Maps local normalized PCB coordinates [0, pcb_w] x [0, pcb_h] to A4 sheet coordinates."""
        if self.rotation_deg == 0:
            ox = self.x + (self.tab_w if self.attach_side == "left" else 0.0)
            oy = self.y + (self.tab_w if self.attach_side == "bottom" else 0.0)
            return ox + px, oy + py
        elif self.rotation_deg == 90:
            rot_x = self.pcb_h - py
            rot_y = px
            ox = self.x + (self.tab_w if self.attach_side == "left" else 0.0)
            oy = self.y + (self.tab_w if self.attach_side == "bottom" else 0.0)
            return ox + rot_x, oy + rot_y
        return self.x + px, self.y + py


# ---------------------------------------------------------------------------
# A4 Copper Board Panelizer (Zero-Gap Tight Packing & Solder Mask Color Grouping)
# ---------------------------------------------------------------------------

class A4Panelizer:
    """
    Panelizes multiple PCB projects onto copper sheets (supporting CNC beds smaller than A4):
    - Prioritizes grouping boards by solder mask color.
    - Attaches 5mm stepping tag strictly to the shortest edge of each PCB.
    - Rotates rectangular PCBs (0° or 90°) to maximize boards per sheet.
    - Packs tightly with zero gap between adjacent designs for single-pass perimeter cutting.
    - Enforces clamp keep-outs from pcb_holders.json.
    - Partitions strictly into Front Half before Back Half for Y-axis-only sheet shifting.
    """
    def __init__(self, sheet_w=210.0, sheet_h=297.0, tab_w=5.0, y_split=145.0,
                 holder_mgr: Optional[HolderManager] = None, config: Optional[Dict] = None):
        self.sheet_w = sheet_w
        self.sheet_h = sheet_h
        self.tab_w = tab_w
        self.holder_mgr = holder_mgr
        self.cfg = config or {}
        self.breakaway_cfg = BreakawayConfig.from_config(self.cfg)

        cnc = self.cfg.get("cnc_limits", {})
        self.bed_travel_x = float(cnc.get("bed_travel_x_mm", 275.0))
        self.bed_milling_x = float(cnc.get("bed_milling_x_mm", 260.0))
        self.bed_travel_y = float(cnc.get("bed_travel_y_mm", 170.0))
        self.bed_milling_y = float(cnc.get("bed_milling_y_mm", 165.0))
        self.auto_y_split = bool(cnc.get("auto_y_split", True))
        self.left_margin = float(cnc.get("left_margin_guide_width_mm", 18.0))
        self.right_margin = float(cnc.get("right_margin_mm", 5.0))

        # Clamp y_split safely to machine milling Y travel (0..165mm) for Y-only shifting
        raw_split = float(cnc.get("y_split_threshold_mm", y_split))
        if self.sheet_h > self.bed_milling_y:
            self.max_safe_split = self.bed_milling_y
            self.min_safe_split = max(0.0, self.sheet_h - self.bed_milling_y)
            self.y_split = max(self.min_safe_split, min(raw_split, self.max_safe_split))
        else:
            self.max_safe_split = self.sheet_h
            self.min_safe_split = 0.0
            self.y_split = raw_split

        self.front_min_y = float(cnc.get("front_half_min_y_mm", 8.5))
        self.front_max_y = min(float(cnc.get("front_half_max_y_mm", 160.0)), self.bed_milling_y - 3.0)
        self.back_min_y = max(float(cnc.get("back_half_min_y_mm", 135.0)), self.y_split + 3.0)
        self.back_max_y = min(
            float(cnc.get("back_half_max_y_mm", self.sheet_h - 5.0)),
            self.y_split + self.bed_milling_y - 3.0,
            self.sheet_h - 5.0,
        )

        panel_cfg = self.cfg.get("panelization", {})
        self.zero_gap = bool(panel_cfg.get("zero_gap_tight_packing", True))
        self.board_gap = 0.0 if self.zero_gap else float(panel_cfg.get("board_gap_mm", 0.0))
        self.allow_rot = bool(panel_cfg.get("allow_rotation_to_maximize_space", True))
        self.group_by_color = bool(panel_cfg.get("group_by_solder_mask_color", True))
        self.strict_color = bool(panel_cfg.get("strict_solder_mask_color", False))

        tag_cfg = self.cfg.get("pcb_tag_strip", {})
        self.engrave_both = bool(tag_cfg.get("engrave_text_both_sides", False))
        self.engrave_arrow = bool(tag_cfg.get("engrave_arrow", True))

    def _get_dims_for_rot(self, p: ProjectInfo, rot: int) -> Tuple[float, float]:
        shortest_is_w = (p.width <= p.height)
        if rot == 0:
            return (p.width, p.height + self.tab_w) if shortest_is_w else (p.width + self.tab_w, p.height)
        # rot == 90
        return (p.height + self.tab_w, p.width) if shortest_is_w else (p.height, p.width + self.tab_w)

    def _candidate_rotations(self, p: ProjectInfo) -> List[int]:
        if not (self.allow_rot and p.shape == "rectangular"):
            return [0]
        # Prefer orientation that maximizes horizontal fit & fits comfortably within half-sheet Y span
        return [90, 0]

    def _fits_at(self, x: float, y: float, u_w: float, u_h: float, max_x: float, max_y: float) -> bool:
        if x + u_w > max_x + 1e-6 or y + u_h > max_y + 1e-6:
            return False
        if self.holder_mgr:
            if self.holder_mgr.collides_with(box(x, y, x + u_w, y + u_h)):
                return False
            # Also verify horizontally mirrored X position (when sheet is flipped for Bottom Side milling)
            mir_x0 = self.sheet_w - (x + u_w)
            mir_x1 = self.sheet_w - x
            if self.holder_mgr.collides_with(box(mir_x0, y, mir_x1, y + u_h)):
                return False
        return True

    def _pack_half(self, units_to_pack: List[Dict], start_idx: int, active_color: str,
                   y_min: float, y_max: float, sheet_idx: int) -> Tuple[List[PlacedUnit], int]:
        """2D Bottom-Left-Fill (BLF) packer: minimizes copper waste while enforcing board_gap_mm & clamps."""
        placed: List[PlacedUnit] = []
        idx = start_idx
        max_x = min(self.sheet_w - self.right_margin, self.bed_milling_x)
        gap = self.board_gap

        def _overlaps_placed(x: float, y: float, w: float, h: float) -> bool:
            for u in placed:
                if not (x + w + gap <= u.x + 1e-4 or u.x + u.w + gap <= x + 1e-4 or
                        y + h + gap <= u.y + 1e-4 or u.y + u.h + gap <= y + 1e-4):
                    return True
            return False

        front_span = max(0.0, self.y_split - self.front_min_y)
        back_span = max(0.0, self.back_max_y - self.y_split)

        def _valid_y_split(y: float, h: float, allow_straddle: bool) -> bool:
            if allow_straddle:
                return True
            # Must sit strictly in Front Position (<= y_split) OR strictly in Back Position (>= y_split)
            return (y + h <= self.y_split + 1e-6) or (y >= self.y_split - 1e-6)

        while idx < len(units_to_pack):
            item = units_to_pack[idx]
            p = item["project"]
            if self.strict_color and p.solder_mask_color != active_color:
                break

            cands = self._candidate_rotations(p)
            min_cand_w = min(self._get_dims_for_rot(p, r)[0] for r in cands)
            min_cand_h = min(self._get_dims_for_rot(p, r)[1] for r in cands)
            # Only allow straddling y_split if the individual PCB cannot fit in a single portion
            can_fit_single = any(
                self._get_dims_for_rot(p, r)[1] <= max(front_span, back_span) + 1e-6
                for r in cands
            )
            allow_straddle = not can_fit_single

            # Candidate coordinates: exact edges of placed boards + y_split + clamp-bypass grid
            xs_set = {round(self.left_margin, 3)}
            ys_set = {round(y_min, 3), round(self.y_split, 3)}
            for u in placed:
                xs_set.add(round(u.x + u.w + gap, 3))
                ys_set.add(round(u.y + u.h + gap, 3))
            # Add 4mm coarse fallback points so boards can jump past corner clamps
            gx = self.left_margin
            while gx + min_cand_w <= max_x + 1e-6:
                xs_set.add(round(gx, 3))
                gx += 4.0
            gy = y_min
            while gy + min_cand_h <= y_max + 1e-6:
                ys_set.add(round(gy, 3))
                gy += 4.0

            cand_xs = sorted(x for x in xs_set if self.left_margin - 1e-6 <= x <= max_x - min_cand_w + 1e-6)
            cand_ys = sorted(y for y in ys_set if y_min - 1e-6 <= y <= y_max - min_cand_h + 1e-6)

            best = None  # (score_tuple, x, y, rot, u_w, u_h)
            for cy in cand_ys:
                if best is not None and cy > best[0][0] + 1e-3:
                    break
                for cx in cand_xs:
                    for rot in cands:
                        u_w, u_h = self._get_dims_for_rot(p, rot)
                        if (
                            _valid_y_split(cy, u_h, allow_straddle)
                            and not _overlaps_placed(cx, cy, u_w, u_h)
                            and self._fits_at(cx, cy, u_w, u_h, max_x, y_max)
                        ):
                            score = (round(cy, 3), round(cy + u_h, 3), round(cx, 3))
                            if best is None or score < best[0]:
                                best = (score, cx, cy, rot, u_w, u_h)

            if best is None:
                break

            _, bx, by, rot, u_w, u_h = best
            u = PlacedUnit(
                project=p, unit_id=item["unit_id"],
                x=bx, y=by, w=u_w, h=u_h,
                rotation_deg=rot, tab_w=self.tab_w, sheet_idx=sheet_idx,
                engrave_both_sides=self.engrave_both, engrave_arrow=self.engrave_arrow,
                breakaway_cfg=self.breakaway_cfg,
            )
            placed.append(u)
            idx += 1

        return placed, idx

    def pack_projects(self, projects: List[ProjectInfo], layer_cache: LayerGeometryCache) -> List[List[PlacedUnit]]:
        if self.group_by_color:
            projects_sorted = sorted(projects, key=lambda p: (p.solder_mask_color, -(p.width * p.height)))
        else:
            projects_sorted = sorted(projects, key=lambda p: -(p.width * p.height))

        units_to_pack = []
        for p in projects_sorted:
            for u_id in p.unit_ids:
                units_to_pack.append({"project": p, "unit_id": u_id})

        sheets: List[List[PlacedUnit]] = []
        idx = 0

        while idx < len(units_to_pack):
            sheet_idx = len(sheets)
            active_color = units_to_pack[idx]["project"].solder_mask_color

            # Pack across full sheet [front_min_y, back_max_y]; designs may span across y_split
            # since every G-code step splits polylines & drills cleanly at y = y_split (0..165mm bed travel).
            sheet_units, idx = self._pack_half(
                units_to_pack, idx, active_color, self.front_min_y, self.back_max_y, sheet_idx
            )

            if sheet_units:
                sheets.append(sheet_units)
            else:
                print(f"[ERROR] Could not fit unit {units_to_pack[idx]['unit_id']} on sheet within CNC bed limits.")
                idx += 1

        print(f"[INFO] Panelized {len(units_to_pack)} units across {len(sheets)} sheet(s) "
              f"[Mode: {self.breakaway_cfg.mode}, Shortest-Edge Tag, Y-Split: {self.y_split:.1f}mm].")
        return sheets


# ---------------------------------------------------------------------------
# Left Alignment Guides & Front-Corner Sheet Tag Generator
# ---------------------------------------------------------------------------

def _make_cal_circle_poly(cx: float, cy: float, radius: float = 1.0, segs: int = 20) -> List[Tuple[float, float]]:
    return [
        (round(cx + radius * math.cos(2.0 * math.pi * i / segs), 3),
         round(cy + radius * math.sin(2.0 * math.pi * i / segs), 3))
        for i in range(segs + 1)
    ]


def generate_left_guides(sheet_w=210.0, sheet_h=297.0, margin_w=18.0, y_shift=145.0,
                         enable_dowel_pins: bool = False, mirrored_x: bool = False,
                         holders_mgr: Optional[HolderManager] = None):
    """
    Step 0: Simplified Fast Alignment Arrows (Both Left & Right edges facing OUTSIDE at y_shift)
    + 4-Side Calibration Circles + 2x Left & 2x Right Alignment Drill Points.
    """
    front_lines = []
    front_texts = []
    front_pins = []

    back_lines = []
    back_texts = []
    back_pins = []

    # 1. Alignment Arrows at y = y_shift on BOTH Left & Right edges facing OUTSIDE (-X on left, +X on right).
    # Keep arrowheads clear of rear corner bed clamps so neither G-code nor SVG graphics are clipped.
    arrow_len = 5.5
    lx_tip = 15.5
    if holders_mgr is not None:
        for step in range(25):
            cand = 15.0 + step * 0.5
            pts_check = [(cand, y_shift), (cand + 1.5, y_shift + 1.4), (cand + 1.5, y_shift - 1.4)]
            if all(not holders_mgr.is_bed_point_blocked(cx, cy, half="front", tool_radius=0.25) for cx, cy in pts_check):
                lx_tip = cand
                break
    lx_tail = lx_tip + arrow_len
    front_lines.append([(lx_tail, y_shift), (lx_tip, y_shift)])
    front_lines.append([(lx_tip + 1.5, y_shift + 1.4), (lx_tip, y_shift), (lx_tip + 1.5, y_shift - 1.4)])

    rx_tip = sheet_w - 15.5
    if holders_mgr is not None:
        for step in range(25):
            cand = sheet_w - 15.0 - step * 0.5
            pts_check = [(cand, y_shift), (cand - 1.5, y_shift + 1.4), (cand - 1.5, y_shift - 1.4)]
            if all(not holders_mgr.is_bed_point_blocked(cx, cy, half="front", tool_radius=0.25) for cx, cy in pts_check):
                rx_tip = cand
                break
    rx_tail = rx_tip - arrow_len
    front_lines.append([(rx_tail, y_shift), (rx_tip, y_shift)])
    front_lines.append([(rx_tip - 1.5, y_shift + 1.4), (rx_tip, y_shift), (rx_tip - 1.5, y_shift - 1.4)])

    # 2. 4-Side Calibration Circles (2.0mm dia) at safe clamp-free positions (Front-L, Front-R, Back-L, Back-R)
    front_cal_pts = [(16.0, 28.0), (sheet_w - 16.0, 28.0)]
    for cx, cy in front_cal_pts:
        px = (sheet_w - cx) if mirrored_x else cx
        front_lines.append(_make_cal_circle_poly(px, cy, radius=1.0))

    back_cal_pts = [(16.0, y_shift + 22.0), (sheet_w - 16.0, y_shift + 22.0)]
    for cx, cy in back_cal_pts:
        px = (sheet_w - cx) if mirrored_x else cx
        back_lines.append(_make_cal_circle_poly(px, cy, radius=1.0))

    # 3. 2 Alignment Drill Points on BOTH Left & Right sides (Front & Back)
    front_align_drills = [(15.5, 36.0), (sheet_w - 15.5, 36.0)]
    back_align_drills = [(15.5, y_shift + 30.0), (sheet_w - 15.5, y_shift + 30.0)]
    for cx, cy in front_align_drills:
        px = (sheet_w - cx) if mirrored_x else cx
        front_pins.append((px, cy))
    for cx, cy in back_align_drills:
        px = (sheet_w - cx) if mirrored_x else cx
        back_pins.append((px, cy))

    return {
        "lines": front_lines + back_lines,
        "texts": front_texts + back_texts,
        "pin_holes": front_pins + back_pins,
        "front_lines": front_lines,
        "front_texts": front_texts,
        "front_pin_holes": front_pins,
        "back_lines": back_lines,
        "back_texts": back_texts,
        "back_pin_holes": back_pins,
        "pin_dia": 1.0,
        "enable_dowel_pins": enable_dowel_pins,
    }


def generate_sheet_tag(sheet_num: int, total_sheets: int, units_count: int,
                       solder_mask_color: str = "green",
                       sheet_w: float = 210.0, left_margin: float = 18.0,
                       tag_position: str = "front_right",
                       holders_mgr: Optional[HolderManager] = None,
                       mirrored_x: bool = False,
                       side_label: str = "FRONT"):
    """
    Engraves the dedicated Sheet Tag at the FRONT-SIDE CORNER of the sheet.
    When mirrored_x=True (Backside View), mirrors box location across Y-axis while keeping text UPRIGHT.
    """
    w = 96.0
    h = 6.0
    y = 1.2
    pos = (tag_position or "front_right").lower()

    if "left" in pos:
        x = left_margin + 0.5
    else:
        x = max(left_margin + 0.5, sheet_w - 18.0 - w)

    if holders_mgr:
        step = -5.0 if "right" in pos else 5.0
        for _ in range(15):
            if not holders_mgr.collides_with(box(x, y, x + w, y + h)):
                break
            x += step

    if mirrored_x:
        x = sheet_w - (x + w)

    border = [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]]
    label = f"S{sheet_num:02d}/{total_sheets:02d} | U:{units_count} | {solder_mask_color.upper()} | {side_label}"
    st_ch, st_cw, st_sp = 2.4, 1.35, 0.45
    st_len = max(0.0, len(label) * (st_cw + st_sp) - st_sp)
    max_st_len = max(10.0, w - 18.0)
    if st_len > max_st_len:
        s = max_st_len / st_len
        st_ch *= s
        st_cw *= s
        st_sp *= s
    text_strokes = text_to_polylines(label, x + 2.5, y + (h - st_ch) / 2.0, char_h=st_ch, char_w=st_cw, spacing=st_sp)

    arrow_x = x + w - 12.0
    arrow_y_base = y + 1.2
    arrow_y_tip = y + h - 1.2
    arrow_strokes = [
        [(arrow_x, arrow_y_tip), (arrow_x - 1.6, arrow_y_base), (arrow_x + 1.6, arrow_y_base), (arrow_x, arrow_y_tip)]
    ]
    arrow_label = text_to_polylines("Y+", arrow_x + 2.8, y + 1.8, char_h=2.2, char_w=1.2, spacing=0.4)

    return {
        "x": x, "y": y, "w": w, "h": h, "position": pos,
        "border": border,
        "text": text_strokes + arrow_label,
        "arrow": arrow_strokes,
    }


# ---------------------------------------------------------------------------
# Individual Circuit Gerber SVG Visualizer (Step-by-Step Inspector)
# ---------------------------------------------------------------------------

def _render_seam_cutouts_svg(tr_fn, seam_pt_fn, seam_geom: Dict[str, Any], scale: float,
                             highlight_cutout: bool = False) -> List[str]:
    """
    Shared SVG renderer for step cutouts between the stepping tag and the PCB body:
    - Milled routing slot channels (tag-side offset for smooth PCB edge)
    - Exactly two 2.0 mm retention tabs evenly distributed along the seam
    - V-bit score lines
    - Mouse-bite drill holes
    Used across every step SVG, per-unit SVGs, and full-sheet blueprints.
    """
    elems: List[str] = []
    slot_stroke_w = max(1.6, 1.0 * scale) if highlight_cutout else max(1.2, 0.85 * scale)

    # 1. Milling cutout slots (rounded endmill channels flush on PCB boundary)
    for sl in seam_geom.get("milling_slots", []):
        p0 = tr_fn(*seam_pt_fn(sl["start"], sl["offset"]))
        p1 = tr_fn(*seam_pt_fn(sl["end"], sl["offset"]))
        is_relief = (sl.get("kind") == "tab_relief")
        col = "#f97316" if is_relief else "#ef4444"
        dash = ' stroke-dasharray="3,2"' if is_relief else ""
        op = "0.65" if is_relief else ("0.95" if highlight_cutout else "0.78")
        elems.append(
            f'<line x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" x2="{p1[0]:.1f}" y2="{p1[1]:.1f}" '
            f'stroke="{col}" stroke-width="{slot_stroke_w:.1f}" stroke-linecap="round" opacity="{op}"{dash}/>'
        )
        # Inner dark slot core to visually emphasize material removal
        if not is_relief:
            elems.append(
                f'<line x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" x2="{p1[0]:.1f}" y2="{p1[1]:.1f}" '
                f'stroke="#090d16" stroke-width="{max(0.8, slot_stroke_w * 0.48):.1f}" stroke-linecap="butt"/>'
            )

    # 2. Retention Tabs (~2.0 mm each, evenly distributed)
    for idx_t, (t0, t1) in enumerate(seam_geom.get("retention_tabs", []), 1):
        p0 = tr_fn(*seam_pt_fn(t0, 0.0))
        p1 = tr_fn(*seam_pt_fn(t1, 0.0))
        elems.append(
            f'<line x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" x2="{p1[0]:.1f}" y2="{p1[1]:.1f}" '
            f'stroke="#22c55e" stroke-width="{max(2.2, 0.55 * scale):.1f}" stroke-linecap="butt" opacity="0.95"/>'
        )

    # 3. V-bit Score Lines
    for vs in seam_geom.get("vbit_scores", []):
        p0 = tr_fn(*seam_pt_fn(vs["start"], vs["offset"]))
        p1 = tr_fn(*seam_pt_fn(vs["end"], vs["offset"]))
        is_tab = (vs.get("kind") == "v_tab_score")
        col = "#38bdf8" if is_tab else "#f43f5e"
        elems.append(
            f'<line x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" x2="{p1[0]:.1f}" y2="{p1[1]:.1f}" '
            f'stroke="{col}" stroke-width="{max(1.5, 0.35 * scale):.1f}" stroke-dasharray="5,2"/>'
        )

    # 4. Mouse-bite drill perforations
    for (s_pos, n_off) in seam_geom.get("mouse_bites", []):
        sx, sy = tr_fn(*seam_pt_fn(s_pos, n_off))
        elems.append(
            f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{max(1.0, 0.4 * scale):.1f}" '
            f'fill="#0f172a" stroke="#f59e0b" stroke-width="0.7"/>'
        )

    return elems


def _svg_rect_bounds(x0: float, y0: float, x1: float, y1: float, tr_fn) -> Tuple[float, float, float, float]:
    """Return (svg_x, svg_y, width, height) for an axis-aligned rectangle under any affine/mirror transform."""
    p0 = tr_fn(x0, y0)
    p1 = tr_fn(x1, y1)
    return min(p0[0], p1[0]), min(p0[1], p1[1]), abs(p1[0] - p0[0]), abs(p1[1] - p0[1])


class CircuitSvgBuilder:
    """Generates high-resolution vector SVGs for each manufacturing step of a circuit."""
    def __init__(self, project: ProjectInfo, p_data: Dict, scale: float = 4.5, margin: float = 21.0,
                 tab_w: float = 5.0, breakaway_cfg: Optional[BreakawayConfig] = None,
                 layer_cache: Optional[LayerGeometryCache] = None, iso_cfg: Optional[Dict[str, Any]] = None):
        self.project = project
        self.p_data = p_data
        self.w = float(project.width)
        self.h = float(project.height)
        self.tab_w = float(tab_w)
        self.margin = float(margin)
        self.scale = float(scale)
        self.breakaway_cfg = breakaway_cfg or BreakawayConfig()
        self.layer_cache = layer_cache
        self.iso_cfg = iso_cfg or {}

        # Attach stepping tag strictly along the SHORTEST edge of the PCB
        self.attach_side = "bottom" if self.w <= self.h else "left"
        self.pcb_x_off = self.tab_w if self.attach_side == "left" else 0.0
        self.pcb_y_off = self.tab_w if self.attach_side == "bottom" else 0.0
        self.seam_len = self.w if self.attach_side == "bottom" else self.h
        self.seam_geom = compute_seam_breakaway_geometry(self.seam_len, self.breakaway_cfg)

        self.board_span_x = self.w + self.pcb_x_off
        self.total_w = self.board_span_x + 2 * self.margin
        self.total_h = self.h + self.pcb_y_off + 2 * self.margin

        self.px_w = self.total_w * self.scale
        self.px_h = self.total_h * self.scale

        self.norm_layers = {
            k: p_data.get(k) for k in [
                "outline", "copper_top", "copper_bottom", "mask_top", "mask_bottom", "silkscreen_top", "silkscreen_bottom"
            ]
        }
        self.drills = p_data.get("drills", {})

    def _tr(self, x: float, y: float, mirror_x: bool = False) -> Tuple[float, float]:
        bx = (self.board_span_x - x) if mirror_x else x
        sx = (self.margin + bx) * self.scale
        sy = ((self.total_h - self.margin) - y) * self.scale
        return sx, sy

    def _seam_pt(self, s_pos: float, into_tag_offset: float) -> Tuple[float, float]:
        if self.attach_side == "bottom":
            return (s_pos, self.tab_w - into_tag_offset)
        return (self.tab_w - into_tag_offset, s_pos)

    def _geom_to_path_d(self, geom, mirror_x: bool = False):
        return _shapely_geom_to_svg_path_d(
            geom, lambda px, py: self._tr(px + self.pcb_x_off, py + self.pcb_y_off, mirror_x=mirror_x)
        )

    def _polylines_to_path_d(self, polylines, mirror_x: bool = False):
        return _polylines_to_svg_path_d(
            polylines, lambda px, py: self._tr(px + self.pcb_x_off, py + self.pcb_y_off, mirror_x=mirror_x)
        )

    def draw_background(self):
        return f'<rect width="{self.px_w:.1f}" height="{self.px_h:.1f}" fill="#0a0e17"/>'

    def draw_grid(self):
        lines = []
        for x in range(0, int(self.total_w) + 1, 5):
            sx = x * self.scale
            col = "#1f293d" if (x % 10 == 0) else "#141c2b"
            lines.append(f'<line x1="{sx:.1f}" y1="0" x2="{sx:.1f}" y2="{self.px_h:.1f}" stroke="{col}" stroke-width="0.7"/>')
        for y in range(0, int(self.total_h) + 1, 5):
            sy = y * self.scale
            col = "#1f293d" if (y % 10 == 0) else "#141c2b"
            lines.append(f'<line x1="0" y1="{sy:.1f}" x2="{self.px_w:.1f}" y2="{sy:.1f}" stroke="{col}" stroke-width="0.7"/>')
        return "".join(lines)

    def draw_dimensions(self, mirror_x: bool = False):
        elems = []
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        # PCB Width dimension above PCB
        sx0, sy_top, _, _ = _svg_rect_bounds(
            self.pcb_x_off, self.pcb_y_off + self.h + 4.0,
            self.pcb_x_off + self.w, self.pcb_y_off + self.h + 4.0, tr
        )
        p_w0 = tr(self.pcb_x_off, self.pcb_y_off + self.h + 4.0)
        p_w1 = tr(self.pcb_x_off + self.w, self.pcb_y_off + self.h + 4.0)
        x0, x1 = min(p_w0[0], p_w1[0]), max(p_w0[0], p_w1[0])
        elems.append(f'<line x1="{x0:.1f}" y1="{p_w0[1]:.1f}" x2="{x1:.1f}" y2="{p_w0[1]:.1f}" stroke="#64748b" stroke-width="1.2" marker-start="url(#arr-dim)" marker-end="url(#arr-dim)"/>')
        elems.append(f'<text x="{(x0+x1)/2.0:.1f}" y="{p_w0[1] - 4:.1f}" fill="#94a3b8" font-family="monospace" font-size="11" text-anchor="middle">{self.w:.1f} mm</text>')

        # PCB Height dimension right of SVG frame
        right_edge_x = self.board_span_x + 4.0 if not mirror_x else -4.0
        x_r, y_pcb_b = tr(right_edge_x, self.pcb_y_off)
        _, y_pcb_t = tr(right_edge_x, self.pcb_y_off + self.h)
        elems.append(f'<line x1="{x_r:.1f}" y1="{y_pcb_b:.1f}" x2="{x_r:.1f}" y2="{y_pcb_t:.1f}" stroke="#64748b" stroke-width="1.2"/>')
        elems.append(f'<text x="{x_r + 14:.1f}" y="{(y_pcb_b+y_pcb_t)/2.0:.1f}" fill="#94a3b8" font-family="monospace" font-size="11" text-anchor="middle" transform="rotate(-90 {x_r+14:.1f} {(y_pcb_b+y_pcb_t)/2.0:.1f})">{self.h:.1f} mm</text>')

        # Shortest-edge 5mm tag dimension
        if self.attach_side == "bottom":
            x_tr, y_tb = tr(self.w + 4.0 if not mirror_x else -4.0, 0)
            _, y_tt = tr(self.w + 4.0 if not mirror_x else -4.0, self.tab_w)
            elems.append(f'<line x1="{x_tr:.1f}" y1="{y_tb:.1f}" x2="{x_tr:.1f}" y2="{y_tt:.1f}" stroke="#f59e0b" stroke-width="1.2"/>')
            elems.append(f'<text x="{x_tr + 14:.1f}" y="{(y_tb+y_tt)/2.0 + 3:.1f}" fill="#f59e0b" font-family="monospace" font-size="9" text-anchor="middle" transform="rotate(-90 {x_tr+14:.1f} {(y_tb+y_tt)/2.0 + 3:.1f})">5mm Tab</text>')
        else:
            p_tl = tr(0, -3.5)
            p_tr = tr(self.tab_w, -3.5)
            elems.append(f'<line x1="{p_tl[0]:.1f}" y1="{p_tl[1]:.1f}" x2="{p_tr[0]:.1f}" y2="{p_tr[1]:.1f}" stroke="#f59e0b" stroke-width="1.2"/>')
            elems.append(f'<text x="{(p_tl[0]+p_tr[0])/2.0:.1f}" y="{p_tl[1] + 12:.1f}" fill="#f59e0b" font-family="monospace" font-size="9" text-anchor="middle">5mm</text>')
        return "".join(elems)

    def draw_substrate(self, mirror_x: bool = False):
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        x0, y1, w_px, h_px = _svg_rect_bounds(
            self.pcb_x_off, self.pcb_y_off, self.pcb_x_off + self.w, self.pcb_y_off + self.h, tr
        )
        return (f'<rect x="{x0:.1f}" y="{y1:.1f}" width="{w_px:.1f}" height="{h_px:.1f}" '
                f'fill="#0b2416" stroke="#1b4d2e" stroke-width="1.5" rx="2"/>')

    def draw_snap_tab(self, highlight_cutout: bool = False, mirror_x: bool = False):
        """
        Render the simplified stepping tag (PCB ID + triangle arrow ONLY) attached
        strictly to the shortest edge, PLUS the step cutouts between the tag and PCB
        for every step SVG file. Tag text ALWAYS renders upright left-to-right even when mirrored.
        """
        elems = []
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        if self.attach_side == "bottom":
            x0, y1, tw_px, th_px = _svg_rect_bounds(0.0, 0.0, self.w, self.tab_w, tr)
        else:
            x0, y1, tw_px, th_px = _svg_rect_bounds(0.0, 0.0, self.tab_w, self.h, tr)

        elems.append(
            f'<rect x="{x0:.1f}" y="{y1:.1f}" width="{tw_px:.1f}" height="{th_px:.1f}" '
            f'fill="rgba(217, 119, 6, 0.16)" stroke="#d97706" stroke-width="1.2" stroke-dasharray="4,2"/>'
        )

        # Simplified Stepping Tag Artwork: ONLY PCB ID + Triangle arrow toward board (upright even when mirrored)
        if mirror_x and self.attach_side == "left":
            art = build_tag_artwork(
                tag_x=self.w, tag_y=0.0, tag_len=self.seam_len, tag_w=self.tab_w,
                attach_side="right", pcb_id=self.project.pcb_id, engrave_arrow=True,
            )
            tr_tag = lambda x, y: self._tr(x, y, mirror_x=False)
        elif mirror_x and self.attach_side == "bottom":
            art = build_tag_artwork(
                tag_x=0.0, tag_y=0.0, tag_len=self.seam_len, tag_w=self.tab_w,
                attach_side="bottom", pcb_id=self.project.pcb_id, engrave_arrow=True,
            )
            tr_tag = lambda x, y: self._tr(x, y, mirror_x=False)
        else:
            art = build_tag_artwork(
                tag_x=0.0, tag_y=0.0, tag_len=self.seam_len, tag_w=self.tab_w,
                attach_side=self.attach_side, pcb_id=self.project.pcb_id, engrave_arrow=True,
            )
            tr_tag = tr

        if art["triangle_poly"]:
            tri_pts = " ".join(f"{tr_tag(px, py)[0]:.1f},{tr_tag(px, py)[1]:.1f}" for (px, py) in art["triangle_poly"])
            elems.append(f'<polygon points="{tri_pts}" fill="#f59e0b"/>')
        for stroke in art["id_text_strokes"]:
            pts = " ".join(f"{tr_tag(px, py)[0]:.1f},{tr_tag(px, py)[1]:.1f}" for (px, py) in stroke)
            elems.append(f'<polyline points="{pts}" fill="none" stroke="#fbbf24" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>')

        # Step Cutouts between stepping tag and circuit board (rendered on EVERY step file)
        elems.extend(_render_seam_cutouts_svg(
            tr, self._seam_pt, self.seam_geom, self.scale, highlight_cutout=highlight_cutout
        ))
        return "".join(elems)

    def draw_drills_layer(self, emphasize: bool = False, mirror_x: bool = False):
        elems = []
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        for dia in sorted(self.drills.keys()):
            pts = self.drills[dia]
            col = get_drill_color(dia)
            base_r = (dia / 2.0) * self.scale
            r_px = max(2.4 if emphasize else 1.2, base_r * (1.25 if emphasize else 1.0))
            for (hx, hy) in pts:
                sx, sy = tr(self.pcb_x_off + hx, self.pcb_y_off + hy)
                if emphasize:
                    halo_r = r_px + 2.6
                    ch = r_px + 3.2
                    elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{halo_r:.1f}" fill="{col}" opacity="0.24"/>')
                    elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_px:.1f}" fill="{col}" stroke="#ffffff" stroke-width="0.9" opacity="0.98"/>')
                    elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{max(0.8, r_px * 0.42):.1f}" fill="#090d16"/>')
                    elems.append(f'<line x1="{sx - ch:.1f}" y1="{sy:.1f}" x2="{sx + ch:.1f}" y2="{sy:.1f}" stroke="{col}" stroke-width="0.6" opacity="0.7"/>')
                    elems.append(f'<line x1="{sx:.1f}" y1="{sy - ch:.1f}" x2="{sx:.1f}" y2="{sy + ch:.1f}" stroke="{col}" stroke-width="0.6" opacity="0.7"/>')
                else:
                    elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_px:.1f}" fill="{col}" stroke="#ffffff" stroke-width="0.5" opacity="0.95"/>')
                    elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{max(0.6, r_px * 0.5):.1f}" fill="#0a0e17"/>')
        return "".join(elems)

    def build_step1_drills_svg(self, mirror_x: bool = False):
        mb_count = len(self.seam_geom.get("mouse_bites", []))
        total_holes = sum(len(pts) for pts in self.drills.values())
        body = [
            self.draw_background(),
            self.draw_grid(),
            self.draw_substrate(mirror_x=mirror_x),
        ]
        cu_ref_key = "copper_bottom" if mirror_x else "copper_top"
        silk_ref_key = "silkscreen_bottom" if mirror_x else "silkscreen_top"
        d_cu_ref = self._geom_to_path_d(self.norm_layers.get(cu_ref_key), mirror_x=mirror_x)
        if d_cu_ref:
            body.append(f'<path d="{d_cu_ref}" fill="#ca8a04" fill-rule="evenodd" opacity="0.18"/>')
        d_silk_ref = self._geom_to_path_d(self.norm_layers.get(silk_ref_key), mirror_x=mirror_x)
        if d_silk_ref:
            body.append(f'<path d="{d_silk_ref}" fill="#94a3b8" fill-rule="evenodd" opacity="0.12"/>')

        body.extend([
            self.draw_snap_tab(mirror_x=mirror_x),
            self.draw_dimensions(mirror_x=mirror_x),
            self.draw_drills_layer(emphasize=True, mirror_x=mirror_x),
        ])

        if self.drills:
            cols_per_row = 6
            col_step = (self.px_w - 2 * self.margin * self.scale) / cols_per_row
            col_step = max(col_step, 84.0)
            row_start_x = self.margin * self.scale
            items_sorted = sorted(self.drills.keys())
            total_rows = (len(items_sorted) + cols_per_row - 1) // cols_per_row
            base_ly = self.px_h - 14.0 - (total_rows - 1) * 14.0
            for idx_d, dia in enumerate(items_sorted):
                r_idx = idx_d // cols_per_row
                c_idx = idx_d % cols_per_row
                lx = row_start_x + c_idx * col_step
                ly = base_ly + r_idx * 14.0
                cnt = len(self.drills[dia])
                col = get_drill_color(dia)
                lbl = f"{dia:.2f}mm ({cnt})"
                body.append(f'<circle cx="{lx + 4:.1f}" cy="{ly - 3:.1f}" r="3.5" fill="{col}" stroke="#ffffff" stroke-width="0.6"/>')
                body.append(f'<text x="{lx + 11:.1f}" y="{ly:.1f}" fill="#cbd5e1" font-family="monospace" font-size="9.5">{svg_escape(lbl)}</text>')

        m_tag = " (MIRRORED VIEW)" if mirror_x else ""
        hdr = svg_escape(f"STEP 1: MULTI-DIAMETER TOP CNC DRILLING{m_tag}")
        sub = svg_escape(
            f"Total Holes: {total_holes} ({len(self.drills)} bit sizes) | "
            f"Tag Mouse-Bites: {mb_count} | Mode: {self.breakaway_cfg.label}"
        )
        body.append(f'<text x="{self.margin*self.scale:.1f}" y="20" fill="#38bdf8" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        body.append(f'<text x="{self.margin*self.scale:.1f}" y="36" fill="#94a3b8" font-family="monospace" font-size="11">{sub}</text>')
        return self._wrap_svg(body)

    def build_step2_vias_svg(self, mirror_x: bool = False):
        elems = [
            self.draw_background(), self.draw_grid(), self.draw_substrate(mirror_x=mirror_x),
            self.draw_snap_tab(mirror_x=mirror_x), self.draw_dimensions(mirror_x=mirror_x)
        ]
        via_count = len(self.drills.get(0.3, []))
        for (hx, hy) in self.drills.get(0.3, []):
            sx, sy = self._tr(self.pcb_x_off + hx, self.pcb_y_off + hy, mirror_x=mirror_x)
            elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{1.4 * self.scale:.1f}" fill="rgba(34, 211, 238, 0.25)" stroke="#22d3ee" stroke-width="1.3"/>')
            elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{0.55 * self.scale:.1f}" fill="#22d3ee"/>')
            elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{0.2 * self.scale:.1f}" fill="#090d16"/>')

        hdr = svg_escape("STEP 2: CHEMICAL THROUGH-HOLE VIA METALLIZATION")
        sub = svg_escape(f"Via Count: {via_count} holes (0.30mm dia) | Target Barrel Plating: 25µm Cu")
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="22" fill="#22d3ee" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="38" fill="#94a3b8" font-family="monospace" font-size="11">{sub}</text>')
        return self._wrap_svg(elems)

    def _build_copper_clearing_svg(self, step_num: int, layer_key: str, side_name: str, cu_fill: str, cu_stroke: str, mirror_x: bool):
        """Render Top/Bottom Copper layer together with bulk endmill & fine V-bit clearing toolpaths."""
        elems = [
            self.draw_background(), self.draw_grid(), self.draw_substrate(mirror_x=mirror_x),
            self.draw_snap_tab(mirror_x=mirror_x), self.draw_dimensions(mirror_x=mirror_x)
        ]
        tool_dia = float(self.iso_cfg.get("tool_dia", 0.2))
        clear_copper = bool(self.iso_cfg.get("clear_copper", True))
        clear_tool_dia = float(self.iso_cfg.get("clear_tool_dia", 1.0))
        clear_stepover = float(self.iso_cfg.get("clear_stepover", 0.55))
        stepover = float(self.iso_cfg.get("stepover", 0.55))
        passes = int(self.iso_cfg.get("passes", 1))
        cut_depth = float(self.iso_cfg.get("cut_depth", -0.04))

        if self.layer_cache is not None and self.norm_layers.get(layer_key) is not None:
            clearing = self.layer_cache.get_clearing_toolpaths(
                self.project,
                layer_key,
                tool_dia=tool_dia,
                passes=passes,
                stepover=stepover,
                clear_copper=clear_copper,
                clear_tool_dia=clear_tool_dia,
                clear_stepover=clear_stepover,
                inside_only=False,
            )
            d_bulk = self._polylines_to_path_d(clearing.get("bulk_loops", []), mirror_x=mirror_x)
            if d_bulk:
                bw_px = max(1.2, clear_tool_dia * self.scale)
                elems.append(
                    f'<path d="{d_bulk}" fill="none" stroke="#a855f7" stroke-width="{bw_px:.1f}" '
                    f'stroke-linecap="round" stroke-linejoin="round" opacity="0.28"/>'
                )
            d_fine = self._polylines_to_path_d(clearing.get("fine_loops", []), mirror_x=mirror_x)
            if d_fine:
                fw_px = max(0.8, tool_dia * self.scale * 0.95)
                elems.append(
                    f'<path d="{d_fine}" fill="none" stroke="#22d3ee" stroke-width="{fw_px:.1f}" '
                    f'stroke-linecap="round" stroke-linejoin="round" opacity="0.68"/>'
                )

        d_cu = self._geom_to_path_d(self.norm_layers.get(layer_key), mirror_x=mirror_x)
        if d_cu:
            elems.append(f'<path d="{d_cu}" fill="{cu_fill}" fill-rule="evenodd" opacity="0.92" stroke="{cu_stroke}" stroke-width="0.5"/>')
        elems.append(self.draw_drills_layer(mirror_x=mirror_x))

        if mirror_x:
            m_tag = " · MIRRORED VIEW (Y-AXIS FLIP)" if step_num == 4 else " (MIRRORED VIEW)"
        else:
            m_tag = " · UNMIRRORED TOP-DOWN X-RAY" if step_num == 4 else " (FRONT SIDE)"
        action_lbl = "ISOLATION + FULL COPPER CLEARING" if clear_copper else "ISOLATION ENGRAVING"
        hdr = svg_escape(f"STEP {step_num}: {side_name.upper()} COPPER {action_lbl}{m_tag}")
        if clear_copper and clear_tool_dia > tool_dia:
            tool_txt = f"{tool_dia:.1f}mm V-Bit (Cyan) + {clear_tool_dia:.1f}mm Flat Endmill Bulk Clear (Purple)"
        elif clear_copper:
            tool_txt = f"{tool_dia:.1f}mm V-Bit Full Non-Copper Clear"
        else:
            tool_txt = f"30° / {tool_dia:.1f}mm V-Bit"
        sub = svg_escape(f"Tool: {tool_txt} | Cut Depth: {cut_depth:.2f}mm | {side_name} Copper Layer")
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="22" fill="{cu_fill}" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="38" fill="#94a3b8" font-family="monospace" font-size="11">{sub}</text>')
        return self._wrap_svg(elems)

    def build_step3_top_copper_svg(self, mirror_x: bool = False):
        return self._build_copper_clearing_svg(3, "copper_top", "Top", "#eab308", "#ca8a04", mirror_x=mirror_x)

    def build_step4_bottom_copper_svg(self, mirror_x: bool = True):
        """Render Bottom Copper (mirrored horizontally along Y-axis by default, or unmirrored if mirror_x=False)."""
        return self._build_copper_clearing_svg(4, "copper_bottom", "Bottom", "#f59e0b", "#b45309", mirror_x=mirror_x)

    def build_step5_solder_mask_svg(self, side: str = "front", mirror_x: bool = False):
        """Render Front Side (`mask_top`) or Back Side (`mask_bottom`) Solder Mask openings with optional X-mirror."""
        is_back = (side == "back")
        layer_key = "mask_bottom" if is_back else "mask_top"
        cu_key = "copper_bottom" if is_back else "copper_top"
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        elems = [
            self.draw_background(), self.draw_grid(), self.draw_substrate(mirror_x=mirror_x),
            self.draw_snap_tab(mirror_x=mirror_x), self.draw_dimensions(mirror_x=mirror_x)
        ]
        x0, y1, w_px, h_px = _svg_rect_bounds(
            self.pcb_x_off, self.pcb_y_off, self.pcb_x_off + self.w, self.pcb_y_off + self.h, tr
        )
        elems.append(f'<rect x="{x0:.1f}" y="{y1:.1f}" width="{w_px:.1f}" height="{h_px:.1f}" fill="#14532d" opacity="0.78" rx="2"/>')
        d_cu = self._geom_to_path_d(self.norm_layers.get(cu_key), mirror_x=mirror_x)
        if d_cu:
            elems.append(f'<path d="{d_cu}" fill="#ca8a04" fill-rule="evenodd" opacity="0.20"/>')
        d_mask = self._geom_to_path_d(self.norm_layers.get(layer_key), mirror_x=mirror_x)
        if d_mask:
            elems.append(f'<path d="{d_mask}" fill="#fbbf24" fill-rule="evenodd" stroke="#f59e0b" stroke-width="0.8"/>')
            if self.layer_cache is not None:
                m_paths = self.layer_cache.get_clearing_toolpaths(
                    self.project, layer_key, tool_dia=0.4, passes=1, stepover=0.50,
                    clear_copper=True, clear_tool_dia=0.0, inside_only=True,
                ).get("fine_loops", [])
                d_mp = self._polylines_to_path_d(m_paths, mirror_x=mirror_x)
                if d_mp:
                    mw_px = max(0.8, 0.4 * self.scale * 0.75)
                    elems.append(
                        f'<path d="{d_mp}" fill="none" stroke="#34d399" stroke-width="{mw_px:.1f}" '
                        f'stroke-linecap="round" stroke-linejoin="round" opacity="0.78"/>'
                    )
        else:
            elems.append(
                f'<text x="{x0 + w_px/2:.1f}" y="{y1 + h_px/2:.1f}" fill="#86efac" '
                f'font-family="monospace" font-size="11" text-anchor="middle">NO SOLDER MASK OPENINGS ON {side.upper()} SIDE</text>'
            )
        elems.append(self.draw_drills_layer(mirror_x=mirror_x))
        side_txt = "BACK SIDE" if is_back else "FRONT SIDE"
        m_txt = " · MIRRORED" if mirror_x else " · UNMIRRORED"
        hdr = svg_escape(f"STEP 5: SOLDER MASK PAD CLEARING ({side_txt}{m_txt})")
        sub = svg_escape(f"Layer: {layer_key} | Inside-Pad Pocket Clearing (0.4mm Endmill, Z=-0.06mm) | M0 Pause")
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="22" fill="#22c55e" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="38" fill="#94a3b8" font-family="monospace" font-size="11">{sub}</text>')
        return self._wrap_svg(elems)

    def build_step6_silkscreen_svg(self, side: str = "front", mirror_x: bool = False):
        """Render Front Side (`silkscreen_top`) or Back Side (`silkscreen_bottom`) Silkscreen with optional X-mirror."""
        is_back = (side == "back")
        layer_key = "silkscreen_bottom" if is_back else "silkscreen_top"
        cu_key = "copper_bottom" if is_back else "copper_top"
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        elems = [
            self.draw_background(), self.draw_grid(), self.draw_substrate(mirror_x=mirror_x),
            self.draw_snap_tab(mirror_x=mirror_x), self.draw_dimensions(mirror_x=mirror_x)
        ]
        x0, y1, w_px, h_px = _svg_rect_bounds(
            self.pcb_x_off, self.pcb_y_off, self.pcb_x_off + self.w, self.pcb_y_off + self.h, tr
        )
        d_cu = self._geom_to_path_d(self.norm_layers.get(cu_key), mirror_x=mirror_x)
        if d_cu:
            elems.append(f'<path d="{d_cu}" fill="#ca8a04" fill-rule="evenodd" opacity="0.16"/>')
        d_silk = self._geom_to_path_d(self.norm_layers.get(layer_key), mirror_x=mirror_x)
        if d_silk:
            elems.append(f'<path d="{d_silk}" fill="#ffffff" fill-rule="evenodd" opacity="0.95"/>')
        else:
            elems.append(
                f'<text x="{x0 + w_px/2:.1f}" y="{y1 + h_px/2:.1f}" fill="#94a3b8" '
                f'font-family="monospace" font-size="11" text-anchor="middle">NO {side.upper()} SILKSCREEN FEATURES IN GERBER</text>'
            )
        elems.append(self.draw_drills_layer(mirror_x=mirror_x))
        side_txt = "BACK SIDE" if is_back else "FRONT SIDE"
        m_txt = " · MIRRORED" if mirror_x else " · UNMIRRORED"
        hdr = svg_escape(f"STEP 6: SILKSCREEN LEGEND PRINTING ({side_txt}{m_txt})")
        sub = svg_escape(f"Layer: {layer_key} | Flatbed Inkjet DoD Printhead | UV Curable White Ink")
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="22" fill="#f8fafc" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="38" fill="#94a3b8" font-family="monospace" font-size="11">{sub}</text>')
        return self._wrap_svg(elems)

    def build_step7_snap_cutout_svg(self, mirror_x: bool = False):
        tr = lambda x, y: self._tr(x, y, mirror_x=mirror_x)
        elems = [
            self.draw_background(), self.draw_grid(), self.draw_substrate(mirror_x=mirror_x),
            self.draw_snap_tab(highlight_cutout=True, mirror_x=mirror_x), self.draw_dimensions(mirror_x=mirror_x)
        ]
        bx0, by0 = self.pcb_x_off, self.pcb_y_off
        bx1, by1 = self.pcb_x_off + self.w, self.pcb_y_off + self.h
        mid_x, mid_y = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
        tab_half = 1.5

        def add_cut_seg(ax0, ay0, ax1, ay1):
            p0, p1 = tr(ax0, ay0), tr(ax1, ay1)
            elems.append(f'<line x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" x2="{p1[0]:.1f}" y2="{p1[1]:.1f}" stroke="#ef4444" stroke-width="2.5"/>')

        add_cut_seg(bx0, by1, mid_x - tab_half, by1)
        add_cut_seg(mid_x + tab_half, by1, bx1, by1)
        add_cut_seg(bx1, by0, bx1, mid_y - tab_half)
        add_cut_seg(bx1, mid_y + tab_half, bx1, by1)
        if self.attach_side == "bottom":
            add_cut_seg(bx0, by0, bx0, mid_y - tab_half)
            add_cut_seg(bx0, mid_y + tab_half, bx0, by1)
        else:
            add_cut_seg(bx0, by0, mid_x - tab_half, by0)
            add_cut_seg(mid_x + tab_half, by0, bx1, by0)

        tab_count = len(self.seam_geom.get("retention_tabs", []))
        sub_txt = (
            f"Mode: {self.breakaway_cfg.label} | {tab_count} x {self.breakaway_cfg.retention_tab_width_mm:.1f}mm Retention Tabs | Smooth Edge"
            if tab_count else f"Mode: {self.breakaway_cfg.label} | Mouse-Bite Seam Perforations"
        )
        m_tag = " (MIRRORED VIEW)" if mirror_x else ""
        hdr = svg_escape(f"STEP 7: DUAL-SIDED SNAPABLE CUTOUT & BREAKAWAY{m_tag}")
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="22" fill="#ef4444" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="38" fill="#94a3b8" font-family="monospace" font-size="11">{svg_escape(sub_txt)}</text>')
        return self._wrap_svg(elems)

    def build_composite_stackup_svg(self, mirror_x: bool = False):
        elems = [
            self.draw_background(), self.draw_grid(), self.draw_substrate(mirror_x=mirror_x),
            self.draw_snap_tab(mirror_x=mirror_x), self.draw_dimensions(mirror_x=mirror_x)
        ]
        d_cu_b = self._geom_to_path_d(self.norm_layers.get("copper_bottom"), mirror_x=mirror_x)
        if d_cu_b:
            elems.append(f'<path d="{d_cu_b}" fill="#b45309" fill-rule="evenodd" opacity="0.45"/>')
        d_cu = self._geom_to_path_d(self.norm_layers.get("copper_top"), mirror_x=mirror_x)
        if d_cu:
            elems.append(f'<path d="{d_cu}" fill="#eab308" fill-rule="evenodd" opacity="0.85" stroke="#ca8a04" stroke-width="0.3"/>')
        d_mask = self._geom_to_path_d(self.norm_layers.get("mask_top"), mirror_x=mirror_x)
        if d_mask:
            elems.append(f'<path d="{d_mask}" fill="none" stroke="#22c55e" stroke-width="0.8" opacity="0.7"/>')
        d_silk = self._geom_to_path_d(self.norm_layers.get("silkscreen_top"), mirror_x=mirror_x)
        if d_silk:
            elems.append(f'<path d="{d_silk}" fill="#ffffff" fill-rule="evenodd" opacity="0.95"/>')
        elems.append(self.draw_drills_layer(mirror_x=mirror_x))
        m_tag = " (MIRRORED VIEW)" if mirror_x else ""
        hdr = svg_escape(f"COMPOSITE CIRCUIT STACKUP OVERVIEW{m_tag}")
        sub = svg_escape(f"{self.project.project_name} ({self.project.pcb_id}) | {self.w:.1f} x {self.h:.1f} mm | Breakaway: {self.breakaway_cfg.label}")
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="22" fill="#38bdf8" font-family="monospace" font-weight="bold" font-size="14">{hdr}</text>')
        elems.append(f'<text x="{self.margin*self.scale:.1f}" y="38" fill="#94a3b8" font-family="monospace" font-size="11">{sub}</text>')
        return self._wrap_svg(elems)

    def _wrap_svg(self, elements):
        header = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.px_w:.1f} {self.px_h:.1f}" '
            f'width="{self.px_w:.1f}" height="{self.px_h:.1f}">\n'
            f'<defs>\n'
            f'  <marker id="arr-dim" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">\n'
            f'    <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#64748b"/>\n'
            f'  </marker>\n'
            f'</defs>\n'
        )
        footer = '</svg>\n'
        return header + "\n".join(elements) + "\n" + footer


# ---------------------------------------------------------------------------
# Individual Manufactured Unit SVG Builder
# ---------------------------------------------------------------------------

class UnitSvgBuilder:
    """Renders an individual manufactured PCB unit with explicit Front Side / Back Side and unique unit_id."""
    def __init__(self, unit: PlacedUnit, p_data: Dict, scale: float = 3.6, margin: float = 10.0,
                 side: str = "front", mirror_x: bool = False, y_split: float = 145.0):
        self.unit = unit
        self.p_data = p_data
        self.scale = scale
        self.margin = max(float(margin), 18.0 if unit.w < 95.0 else 12.0)
        self.side = side
        self.mirror_x = mirror_x
        self.y_split = y_split
        self.total_w = unit.w + 2 * self.margin
        self.total_h = unit.h + 2 * self.margin + 12.0  # room for explicit Front/Back Side header
        self.px_w = self.total_w * scale
        self.px_h = self.total_h * scale

    def _tr(self, sheet_x: float, sheet_y: float, mirror_x: Optional[bool] = None) -> Tuple[float, float]:
        use_mirror = self.mirror_x if mirror_x is None else mirror_x
        lx = sheet_x - self.unit.x
        if use_mirror:
            lx = self.unit.w - lx
        ly = sheet_y - self.unit.y
        sx = (self.margin + lx) * self.scale
        sy = ((self.total_h - self.margin) - ly) * self.scale
        return sx, sy

    def build_svg(self) -> str:
        u = self.unit
        is_back = (self.side == "back")
        elems = [
            f'<rect width="{self.px_w:.1f}" height="{self.px_h:.1f}" fill="#0a0e17"/>',
        ]

        pb = u.pcb_box.bounds
        px, py, pw, ph = _svg_rect_bounds(pb[0], pb[1], pb[2], pb[3], self._tr)
        border_col = "#7c3aed" if is_back else "#1b4d2e"
        elems.append(
            f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" '
            f'fill="#0b2416" stroke="{border_col}" stroke-width="1.4" rx="1.5"/>'
        )

        # Render primary side copper vividly + opposite side faintly for layer awareness
        primary_key = "copper_bottom" if is_back else "copper_top"
        secondary_key = "copper_top" if is_back else "copper_bottom"
        cu_sec = self.p_data.get(secondary_key)
        if cu_sec:
            d_s = _shapely_geom_to_svg_path_d(cu_sec, lambda lx, ly: self._tr(*u.to_sheet_coords(lx, ly)))
            if d_s:
                elems.append(f'<path d="{d_s}" fill="#b45309" fill-rule="evenodd" opacity="0.22"/>')

        cu_pri = self.p_data.get(primary_key)
        if cu_pri:
            pri_col = "#f59e0b" if is_back else "#eab308"
            d_p = _shapely_geom_to_svg_path_d(cu_pri, lambda lx, ly: self._tr(*u.to_sheet_coords(lx, ly)))
            if d_p:
                elems.append(f'<path d="{d_p}" fill="{pri_col}" fill-rule="evenodd" opacity="0.92"/>')

        # Drills
        for dia, pts in self.p_data.get("drills", {}).items():
            col = get_drill_color(dia)
            rad = max(1.0, (dia / 2.0) * self.scale)
            for (hx, hy) in pts:
                sx, sy = self._tr(*u.to_sheet_coords(hx, hy))
                elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{rad:.1f}" fill="{col}" stroke="#ffffff" stroke-width="0.4"/>')
                elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{max(0.45, rad * 0.42):.1f}" fill="#0a0e17"/>')

        # Stepping tag on shortest edge (unique unit_id ALWAYS upright left-to-right even when mirrored)
        tb = u.tab_box.bounds
        tx, ty, tw, th = _svg_rect_bounds(tb[0], tb[1], tb[2], tb[3], self._tr)
        elems.append(
            f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="{th:.1f}" '
            f'fill="rgba(217, 119, 6, 0.22)" stroke="#d97706" stroke-width="1.2"/>'
        )
        if self.mirror_x:
            if u.attach_side == "left":
                u_art = build_tag_artwork(
                    tag_x=u.x + u.pcb_sheet_w, tag_y=u.y, tag_len=u.seam_len, tag_w=u.tab_w,
                    attach_side="right", pcb_id=u.unit_id, engrave_arrow=u.engrave_arrow,
                )
            else:
                u_art = build_tag_artwork(
                    tag_x=u.x, tag_y=u.y, tag_len=u.seam_len, tag_w=u.tab_w,
                    attach_side="bottom", pcb_id=u.unit_id, engrave_arrow=u.engrave_arrow,
                )
            tri_poly = u_art["triangle_poly"]
            id_strokes = u_art["id_text_strokes"]
            tr_tag = lambda sx0, sy0: self._tr(sx0, sy0, mirror_x=False)
        else:
            tri_poly = u.triangle_poly
            id_strokes = u.id_text_lines
            tr_tag = self._tr

        if tri_poly:
            tri_pts = " ".join(f"{tr_tag(px0, py0)[0]:.1f},{tr_tag(px0, py0)[1]:.1f}" for (px0, py0) in tri_poly)
            elems.append(f'<polygon points="{tri_pts}" fill="#f59e0b"/>')
        for stroke in id_strokes:
            pts = " ".join(f"{tr_tag(px0, py0)[0]:.1f},{tr_tag(px0, py0)[1]:.1f}" for (px0, py0) in stroke)
            elems.append(f'<polyline points="{pts}" fill="none" stroke="#fbbf24" stroke-width="1.3" stroke-linecap="round"/>')

        # Step cutouts between stepping tag & board
        elems.extend(_render_seam_cutouts_svg(self._tr, u._seam_pt, u.seam_geom, self.scale, highlight_cutout=True))

        # Top Unit Label: Explicit Front Side / Back Side + Unique Instance ID
        side_txt = f"BACK SIDE ({'MIRRORED' if self.mirror_x else 'UNMIRRORED'})" if is_back else "FRONT SIDE"
        half_txt = "Front Bed Half" if (u.y + u.h <= self.y_split + 1e-6) else "Back Bed Half"
        hdr = svg_escape(f"{u.unit_id} · {side_txt}")
        sub = svg_escape(f"S{u.sheet_idx + 1:02d} ({half_txt}) · Rot {u.rotation_deg}° · {u.pcb_w:.1f}x{u.pcb_h:.1f}mm")
        hdr_col = "#c084fc" if is_back else "#fbbf24"
        elems.append(
            f'<text x="{self.margin * self.scale:.1f}" y="16" fill="{hdr_col}" font-family="monospace" font-weight="bold" font-size="10.5">{hdr}</text>'
        )
        elems.append(
            f'<text x="{self.margin * self.scale:.1f}" y="28" fill="#94a3b8" font-family="monospace" font-size="8.4">{sub}</text>'
        )

        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.px_w:.1f} {self.px_h:.1f}" '
            f'width="{self.px_w:.1f}" height="{self.px_h:.1f}">\n' + "\n".join(elems) + "\n</svg>\n"
        )


# ---------------------------------------------------------------------------
# SVG Sheet Blueprint Renderer & Constrained CNC Bed Visualizer
# ---------------------------------------------------------------------------

def _render_unit_on_canvas(unit: PlacedUnit, tr_sheet_fn, scale: float,
                           layer_cache: Optional[LayerGeometryCache] = None,
                           layer_key: str = "copper_top",
                           opacity: float = 1.0,
                           show_badge: bool = False,
                           mirrored_label: bool = False,
                           tr_upright_fn=None,
                           sheet_w: float = 210.0) -> List[str]:
    """Shared helper to draw a placed PCB unit onto an SVG canvas (Top Side or Y-Flipped Back Side with upright text)."""
    elems: List[str] = []
    if opacity < 0.99:
        elems.append(f'<g opacity="{opacity:.2f}">')

    # 1. PCB main body substrate
    pcb_b = unit.pcb_box.bounds
    px, py, pw, ph = _svg_rect_bounds(pcb_b[0], pcb_b[1], pcb_b[2], pcb_b[3], tr_sheet_fn)
    elems.append(
        f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" '
        f'fill="#082012" stroke="#15803d" stroke-width="1.2"/>'
    )

    # 2. Render circuit traces and drill holes
    if layer_cache:
        p_data = layer_cache.get_project_layers(unit.project)
        geom = p_data.get(layer_key)
        if geom is not None:
            fill_col = "#f59e0b" if "bottom" in layer_key else "#eab308"
            d_path = _shapely_geom_to_svg_path_d(geom, lambda lx, ly: tr_sheet_fn(*unit.to_sheet_coords(lx, ly)))
            if d_path:
                elems.append(f'<path d="{d_path}" fill="{fill_col}" fill-rule="evenodd" opacity="0.86"/>')

        for dia, pts in p_data.get("drills", {}).items():
            rad = max(0.5, (dia / 2.0) * scale)
            col = get_drill_color(dia)
            for (hx, hy) in pts:
                sx, sy = tr_sheet_fn(*unit.to_sheet_coords(hx, hy))
                elems.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{rad:.1f}" fill="{col}" stroke="#090d16" stroke-width="0.35"/>')

    # 3. 5mm Stepping Tag along shortest edge
    tab_b = unit.tab_box.bounds
    tx, ty, tw, th = _svg_rect_bounds(tab_b[0], tab_b[1], tab_b[2], tab_b[3], tr_sheet_fn)
    elems.append(
        f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="{th:.1f}" '
        f'fill="rgba(217, 119, 6, 0.28)" stroke="#d97706" stroke-width="1.1"/>'
    )

    # 4. Mode-aware step cutouts (milling slots, 2mm retention tabs, V-score, mouse bites)
    elems.extend(_render_seam_cutouts_svg(
        tr_sheet_fn, unit._seam_pt, unit.seam_geom, scale, highlight_cutout=False
    ))

    # 5 & 6. Triangle Arrow & Unique unit_id strokes (ALWAYS upright via tr_upright_fn when X-mirrored)
    if tr_upright_fn is not None:
        mir_art = unit.get_mirrored_tag_artwork(sheet_w)
        tri_poly = mir_art["triangle_poly"]
        id_lines = mir_art["id_text_strokes"]
        tr_tag = tr_upright_fn
    else:
        tri_poly = unit.triangle_poly
        id_lines = unit.id_text_lines
        tr_tag = tr_sheet_fn

    if tri_poly:
        tri_pts = " ".join(f"{tr_tag(px0, py0)[0]:.1f},{tr_tag(px0, py0)[1]:.1f}" for (px0, py0) in tri_poly)
        elems.append(f'<polygon points="{tri_pts}" fill="#38bdf8"/>')

    for stroke in id_lines:
        pts = " ".join(f"{tr_tag(px0, py0)[0]:.1f},{tr_tag(px0, py0)[1]:.1f}" for (px0, py0) in stroke)
        elems.append(f'<polyline points="{pts}" fill="none" stroke="#fbbf24" stroke-width="1.2"/>')

    # 7. Crisp upright identification overlay pill inside unit corner
    if show_badge and pw > 45 and ph > 24:
        badge_txt = f"{unit.unit_id} (BACK SIDE)" if mirrored_label else unit.unit_id
        bw = min(pw - 8, len(badge_txt) * 5.8 + 10)
        bx_pill = px + 4
        by_pill = py + 4
        col_border = "#a78bfa" if mirrored_label else "#38bdf8"
        col_text = "#e9d5ff" if mirrored_label else "#e0f2fe"
        elems.append(
            f'<rect x="{bx_pill:.1f}" y="{by_pill:.1f}" width="{bw:.1f}" height="15" rx="3" '
            f'fill="rgba(9, 13, 22, 0.84)" stroke="{col_border}" stroke-width="0.8"/>'
        )
        elems.append(
            f'<text x="{bx_pill + 5:.1f}" y="{by_pill + 10.5:.1f}" fill="{col_text}" '
            f'font-family="monospace" font-size="8.5" font-weight="bold">{svg_escape(badge_txt)}</text>'
        )

    if opacity < 0.99:
        elems.append('</g>')
    return elems


class SvgVisualizer:
    """Renders detailed SVG previews for full A4 panel layouts (Front Side & Back Side with upright text)."""
    def __init__(self, width=210.0, height=297.0, scale=3.5, mirrored_x: bool = False):
        self.width = width
        self.height = height
        self.scale = scale
        self.mirrored_x = mirrored_x
        self.elements = []

    def _tr(self, x, y):
        mx = (self.width - x) if self.mirrored_x else x
        sx = mx * self.scale
        sy = (self.height - y) * self.scale
        return sx, sy

    def _tr_direct(self, x, y):
        """Map pre-mirrored coordinates cleanly onto SVG pixel canvas without double-mirroring text."""
        return x * self.scale, (self.height - y) * self.scale

    def draw_board(self):
        w = self.width * self.scale
        h = self.height * self.scale
        stroke_col = "#a78bfa" if self.mirrored_x else "#d29922"
        self.elements.append(
            f'<rect x="0" y="0" width="{w:.1f}" height="{h:.1f}" fill="#0d1117" stroke="{stroke_col}" stroke-width="2"/>'
        )
        for x in range(0, int(self.width), 10):
            sx, _ = self._tr(x, 0)
            col = "#1f293d" if (x % 50 != 0) else "#2d3b55"
            self.elements.append(f'<line x1="{sx:.1f}" y1="0" x2="{sx:.1f}" y2="{h:.1f}" stroke="{col}" stroke-width="0.8"/>')
        for y in range(0, int(self.height), 10):
            _, sy = self._tr(0, y)
            col = "#1f293d" if (y % 50 != 0) else "#2d3b55"
            self.elements.append(f'<line x1="0" y1="{sy:.1f}" x2="{w:.1f}" y2="{sy:.1f}" stroke="{col}" stroke-width="0.8"/>')

    def draw_holders(self, holders, y_split: float = 145.0):
        """
        Render common CNC bed locking washer clamps (saved once for a single bed half, NO holes drilled
        through PCB) along with Y-shifted Back Half reuse positions on the full sheet.
        """
        for h in holders:
            hx = float(h.get("x", 0))
            hy = float(h.get("y", 0))
            gap = float(h.get("holder_gap", 3.0))
            shape = h.get("shape", "circle").lower()
            is_common = bool(h.get("common_for_both_halves", True))

            y_positions = [(hy, False)]
            if is_common and hy <= y_split + 1.0 and (hy + y_split) <= self.height + 2.0:
                y_positions.append((hy + y_split, True))

            for cy_pos, is_shifted in y_positions:
                if shape == "circle":
                    dia = float(h.get("diameter", 10.0))
                    rad = dia / 2.0
                    tot_r = rad + gap
                    sx, sy = self._tr(hx, cy_pos)
                    dash_attr = '4,3' if is_shifted else '3,2'
                    op = '0.55' if is_shifted else '0.92'
                    self.elements.append(
                        f'<g opacity="{op}">'
                        f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{tot_r * self.scale:.1f}" fill="rgba(239, 68, 68, 0.14)" stroke="#ef4444" stroke-width="1.2" stroke-dasharray="{dash_attr}"/>'
                        f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{rad * self.scale:.1f}" fill="rgba(220, 38, 38, 0.42)" stroke="#f87171" stroke-width="1.8"/>'
                        f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{max(2.2, rad * self.scale * 0.38):.1f}" fill="#0d1117" stroke="#fca5a5" stroke-width="1.0"/>'
                        f'</g>'
                    )
                else:
                    w = float(h.get("width", 10.0))
                    l = float(h.get("length", 20.0))
                    rx0, ry0, rsw, rsh = _svg_rect_bounds(hx - w/2.0 - gap, cy_pos - l/2.0 - gap, hx + w/2.0 + gap, cy_pos + l/2.0 + gap, self._tr)
                    self.elements.append(
                        f'<rect x="{rx0:.1f}" y="{ry0:.1f}" width="{rsw:.1f}" height="{rsh:.1f}" fill="rgba(239, 68, 68, 0.16)" stroke="#ef4444" stroke-width="1.2" stroke-dasharray="3,3"/>'
                    )
                    rx1, ry1, rsw1, rsh1 = _svg_rect_bounds(hx - w/2.0, cy_pos - l/2.0, hx + w/2.0, cy_pos + l/2.0, self._tr)
                    self.elements.append(
                        f'<rect x="{rx1:.1f}" y="{ry1:.1f}" width="{rsw1:.1f}" height="{rsh1:.1f}" fill="rgba(220, 38, 38, 0.45)" stroke="#f87171" stroke-width="1.5"/>'
                    )

    def draw_unit(self, unit: PlacedUnit, layer_cache: Optional[LayerGeometryCache] = None):
        layer_key = "copper_bottom" if self.mirrored_x else "copper_top"
        self.elements.extend(
            _render_unit_on_canvas(
                unit, self._tr, self.scale, layer_cache=layer_cache,
                layer_key=layer_key, opacity=1.0, show_badge=True, mirrored_label=self.mirrored_x,
                tr_upright_fn=(self._tr_direct if self.mirrored_x else None),
                sheet_w=self.width,
            )
        )

    def draw_y_split(self, y_split):
        _, sy = self._tr(0, y_split)
        w = self.width * self.scale
        self.elements.append(
            f'<line x1="0" y1="{sy:.1f}" x2="{w:.1f}" y2="{sy:.1f}" stroke="#fb7185" stroke-width="2" stroke-dasharray="6,4"/>'
        )
        lbl = svg_escape(f"Y-SHIFT BOUNDARY ({y_split:.1f}mm)")
        lbl_x = 18.0 if self.mirrored_x else (w - 220.0)
        self.elements.append(
            f'<text x="{lbl_x:.1f}" y="{sy - 8:.1f}" fill="#fb7185" font-family="monospace" font-size="11" font-weight="bold">{lbl}</text>'
        )

    def draw_polylines(self, polylines, color="#38bdf8", width=1.0, upright_mirrored: bool = False):
        tr_fn = self._tr_direct if (upright_mirrored and self.mirrored_x) else self._tr
        d = _polylines_to_svg_path_d(polylines, tr_fn)
        if d:
            self.elements.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round"/>')

    def draw_circles(self, points, color="#fb7185", radius=1.5, upright_mirrored: bool = False):
        tr_fn = self._tr_direct if (upright_mirrored and self.mirrored_x) else self._tr
        r_px = radius * self.scale
        for pt in points:
            sx, sy = tr_fn(pt[0], pt[1])
            self.elements.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_px:.1f}" fill="none" stroke="{color}" stroke-width="1.2"/>')

    def draw_4pt_clamp_pins(self, points, pin_dia: float = 3.0):
        """Render the 4 symmetric Step0P/0V physical clamp/dowel pin holes with upright labels."""
        if not points:
            return
        r_hole = max(1.0, (pin_dia / 2.0) * self.scale)
        r_ring = r_hole + 4.5
        ch = r_ring + 3.5
        labels_front = ["P1", "P2", "P3", "P4"]
        labels_flip = ["P2(F)", "P1(F)", "P4(F)", "P3(F)"]
        for idx, (px, py) in enumerate(points):
            sx, sy = self._tr(px, py)
            lbl = labels_flip[idx] if (self.mirrored_x and idx < 4) else (labels_front[idx] if idx < 4 else f"P{idx+1}")
            self.elements.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_ring:.1f}" fill="rgba(232, 121, 249, 0.14)" stroke="#e879f9" stroke-width="1.2" stroke-dasharray="3,2"/>')
            self.elements.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_hole:.1f}" fill="rgba(20, 184, 166, 0.40)" stroke="#14b8a6" stroke-width="1.5"/>')
            self.elements.append(f'<line x1="{sx - ch:.1f}" y1="{sy:.1f}" x2="{sx + ch:.1f}" y2="{sy:.1f}" stroke="#5eead4" stroke-width="0.8"/>')
            self.elements.append(f'<line x1="{sx:.1f}" y1="{sy - ch:.1f}" x2="{sx:.1f}" y2="{sy + ch:.1f}" stroke="#5eead4" stroke-width="0.8"/>')
            tx_off = -34.0 if sx > (self.width * self.scale * 0.5) else (r_ring + 3.5)
            self.elements.append(
                f'<rect x="{sx + tx_off - 2:.1f}" y="{sy - 8.5:.1f}" width="{len(lbl) * 6.2 + 5:.1f}" height="12" rx="2.5" '
                f'fill="rgba(9, 13, 22, 0.88)" stroke="#14b8a6" stroke-width="0.7"/>'
            )
            self.elements.append(
                f'<text x="{sx + tx_off + 0.5:.1f}" y="{sy + 0.2:.1f}" fill="#99f6e4" font-family="monospace" font-size="8.0" font-weight="bold">{lbl}</text>'
            )

    def draw_edge_cut_drills(self, points, dia: float = 1.0):
        """Render Step1E cutting-edge entry/alignment drill points along PCB perimeters."""
        if not points:
            return
        r_px = max(1.8, (dia / 2.0) * self.scale * 1.4)
        ch = r_px + 2.2
        for (px, py) in points:
            sx, sy = self._tr(px, py)
            self.elements.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_px + 1.8:.1f}" fill="rgba(249, 115, 22, 0.22)" stroke="none"/>')
            self.elements.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="{r_px:.1f}" fill="#f97316" stroke="#fff7ed" stroke-width="0.7"/>')
            self.elements.append(f'<line x1="{sx - ch:.1f}" y1="{sy:.1f}" x2="{sx + ch:.1f}" y2="{sy:.1f}" stroke="#fdba74" stroke-width="0.6"/>')
            self.elements.append(f'<line x1="{sx:.1f}" y1="{sy - ch:.1f}" x2="{sx:.1f}" y2="{sy + ch:.1f}" stroke="#fdba74" stroke-width="0.6"/>')

    def draw_orientation_banner(self, sheet_num: int):
        w = self.width * self.scale
        lbl = (f"SHEET {sheet_num:02d} · BACK SIDE MIRRORED (Y-AXIS FLIP | 4-PT CLAMP PINS + EDGE-CUT DRILLS | BED CLAMPS)"
               if self.mirrored_x else
               f"SHEET {sheet_num:02d} · FRONT SIDE VIEW (TOP COPPER | 4-PT CLAMP PINS + EDGE-CUT DRILLS | BED CLAMPS)")
        bg = "rgba(139, 92, 246, 0.2)" if self.mirrored_x else "rgba(56, 189, 248, 0.14)"
        col = "#ddd6fe" if self.mirrored_x else "#bae6fd"
        self.elements.append(f'<rect x="6" y="6" width="{w - 12:.1f}" height="22" rx="4" fill="{bg}" stroke="{col}" stroke-width="0.6" opacity="0.9"/>')
        self.elements.append(f'<text x="14" y="21" fill="{col}" font-family="monospace" font-size="10.0" font-weight="bold">{svg_escape(lbl)}</text>')

    def render(self):
        w = self.width * self.scale
        h = self.height * self.scale
        pad = 10.0 * self.scale
        bg = f'<rect x="{-pad:.1f}" y="{-pad:.1f}" width="{w + 2 * pad:.1f}" height="{h + 2 * pad:.1f}" fill="#090d16"/>'
        content = "\n".join([bg] + self.elements)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-pad:.1f} {-pad:.1f} {w + 2 * pad:.1f} {h + 2 * pad:.1f}" '
            f'width="{w + 2 * pad:.1f}" height="{h + 2 * pad:.1f}">\n{content}\n</svg>'
        )


class BedSvgBuilder:
    """
    Renders the physical CNC Bed (275 x 170 mm) setup for a single machining operation:
    - Fixed single-half common M4 washer bed clamps (never drilled into PCB)
    - Z-Zero Limit Switch Danger Zone at X=272.001mm, Y=135.002mm
    - Accurate X-mirroring on Back Side with upright readable sheet tags, guides, and unit IDs.
    """
    def __init__(self, bed_w: float = 275.0, bed_h: float = 170.0,
                 sheet_w: float = 210.0, sheet_h: float = 297.0, y_split: float = 145.0,
                 scale: float = 3.2):
        self.bed_w = bed_w
        self.bed_h = bed_h
        self.sheet_w = sheet_w
        self.sheet_h = sheet_h
        self.y_split = y_split
        self.scale = scale
        self.pad_l = 16.0
        self.pad_r = 14.0
        self.pad_b = 14.0
        self.pad_t = 24.0
        self.px_w = (self.bed_w + self.pad_l + self.pad_r) * self.scale
        self.px_h = (self.bed_h + self.pad_t + self.pad_b) * self.scale

    def _tr_bed(self, bx: float, by: float) -> Tuple[float, float]:
        sx = (self.pad_l + bx) * self.scale
        sy = (self.pad_t + self.bed_h - by) * self.scale
        return sx, sy

    def _draw_z_limit_switch_danger_zone(self, z_probe_switch: Optional[Dict]) -> List[str]:
        """Render the fixed Z-Zero Limit Switch at X=272.001mm, Y=135.002mm as an explicit red/amber DANGER ZONE."""
        if not z_probe_switch or not z_probe_switch.get("enabled", True):
            return []
        zx = float(z_probe_switch.get("x_mm", 272.001))
        zy = float(z_probe_switch.get("y_mm", 135.002))
        zw = float(z_probe_switch.get("width_mm", 7.0))
        zl = float(z_probe_switch.get("length_mm", 20.0))
        zm = float(z_probe_switch.get("danger_margin_mm", 6.0))

        elems: List[str] = []
        # Danger keep-out zone polygon around the bed switch
        dx0, dy0, dw, dh = _svg_rect_bounds(zx - zw/2.0 - zm, zy - zl/2.0 - zm, zx + zw/2.0 + zm, zy + zl/2.0 + zm, self._tr_bed)
        elems.append(
            f'<rect x="{dx0:.1f}" y="{dy0:.1f}" width="{dw:.1f}" height="{dh:.1f}" rx="3" '
            f'fill="rgba(239, 68, 68, 0.18)" stroke="#ef4444" stroke-width="1.6" stroke-dasharray="4,2"/>'
        )
        # Switch physical housing
        hx0, hy0, hw, hh = _svg_rect_bounds(zx - zw/2.0, zy - zl/2.0, zx + zw/2.0, zy + zl/2.0, self._tr_bed)
        elems.append(
            f'<rect x="{hx0:.1f}" y="{hy0:.1f}" width="{hw:.1f}" height="{hh:.1f}" rx="1.5" '
            f'fill="#b91c1c" stroke="#fca5a5" stroke-width="1.3"/>'
        )
        # Precision probe target crosshair
        px_z, py_z = self._tr_bed(zx, zy)
        elems.append(f'<circle cx="{px_z:.1f}" cy="{py_z:.1f}" r="5.0" fill="rgba(251, 191, 36, 0.25)" stroke="#fbbf24" stroke-width="1.2"/>')
        elems.append(f'<circle cx="{px_z:.1f}" cy="{py_z:.1f}" r="2.0" fill="#fef08a"/>')
        elems.append(f'<line x1="{px_z - 7:.1f}" y1="{py_z:.1f}" x2="{px_z + 7:.1f}" y2="{py_z:.1f}" stroke="#fbbf24" stroke-width="0.9"/>')
        elems.append(f'<line x1="{px_z:.1f}" y1="{py_z - 7:.1f}" x2="{px_z:.1f}" y2="{py_z + 7:.1f}" stroke="#fbbf24" stroke-width="0.9"/>')

        # Callout badge positioned safely inside bed bounds to the left of the switch
        lx_badge = dx0 - 156.0
        ly_badge = py_z - 15.0
        elems.append(f'<line x1="{dx0:.1f}" y1="{py_z:.1f}" x2="{lx_badge + 150:.1f}" y2="{py_z:.1f}" stroke="#ef4444" stroke-width="1.0" stroke-dasharray="2,2"/>')
        elems.append(
            f'<rect x="{lx_badge:.1f}" y="{ly_badge:.1f}" width="150" height="30" rx="4" '
            f'fill="rgba(127, 29, 29, 0.92)" stroke="#ef4444" stroke-width="1.2"/>'
        )
        elems.append(
            f'<text x="{lx_badge + 7:.1f}" y="{ly_badge + 12:.1f}" fill="#fecaca" font-family="monospace" font-size="8.2" font-weight="bold">DANGER ZONE: Z-ZERO SWITCH</text>'
        )
        elems.append(
            f'<text x="{lx_badge + 7:.1f}" y="{ly_badge + 23:.1f}" fill="#fde047" font-family="monospace" font-size="8.0">X={zx:.3f}  Y={zy:.3f} mm</text>'
        )
        return elems

    def build_operation_svg(
        self,
        sheet_num: int,
        op_seq: int,
        title: str,
        subtitle: str,
        board_side: str,          # "top" | "bottom"
        bed_half: str,            # "front" | "back"
        units: List[PlacedUnit],
        holders: List[Dict],
        guides: Dict,
        sheet_tag: Dict,
        layer_cache: LayerGeometryCache,
        active_polylines_bed: Optional[List[List[Tuple[float, float]]]] = None,
        polyline_color: str = "#fbbf24",
        polyline_width: float = 1.1,
        polyline_dash: str = "",
        active_drill_dia: Optional[float] = None,
        active_drill_pts_bed: Optional[List[Tuple[float, float]]] = None,
        inactive_drill_pts_bed: Optional[List[Tuple[float, float]]] = None,
        pin_holes_bed: Optional[List[Tuple[float, float]]] = None,
        z_probe_switch: Optional[Dict] = None,
        active_drill_color: Optional[str] = None,
        pin_holes_active: bool = True,
        pin_dia_mm: float = 3.0,
    ) -> str:
        mirrored_x = (board_side == "bottom")
        y_off = self.y_split if bed_half == "back" else 0.0

        def sheet_to_bed(sx: float, sy: float) -> Tuple[float, float]:
            bx = (self.sheet_w - sx) if mirrored_x else sx
            by = sy - y_off
            return bx, by

        def tr_sheet(sx: float, sy: float) -> Tuple[float, float]:
            return self._tr_bed(*sheet_to_bed(sx, sy))

        def tr_sheet_upright(sx: float, sy: float) -> Tuple[float, float]:
            """Transform pre-mirrored coordinates onto bed without double-mirroring text."""
            return self._tr_bed(sx, sy - y_off)

        elems: List[str] = [
            f'<rect width="{self.px_w:.1f}" height="{self.px_h:.1f}" fill="#090d16"/>',
        ]

        cx0, cy0, cw, ch = _svg_rect_bounds(-7.0, -6.0, self.bed_w + 8.0, self.bed_h + 6.0, self._tr_bed)
        elems.append(f'<defs><clipPath id="bed-clip"><rect x="{cx0:.1f}" y="{cy0:.1f}" width="{cw:.1f}" height="{ch:.1f}" rx="4"/></clipPath></defs>')

        # 1. CNC Bed grid across [0..bed_w] x [0..bed_h]
        bx0, by0, bw, bh = _svg_rect_bounds(0.0, 0.0, self.bed_w, self.bed_h, self._tr_bed)
        elems.append(f'<rect x="{bx0:.1f}" y="{by0:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="#0d1320" stroke="#334155" stroke-width="1.5"/>')
        for x in range(0, int(self.bed_w) + 1, 10):
            px_x, _ = self._tr_bed(x, 0)
            col = "#243047" if (x % 50 == 0) else "#151d2e"
            elems.append(f'<line x1="{px_x:.1f}" y1="{by0:.1f}" x2="{px_x:.1f}" y2="{by0 + bh:.1f}" stroke="{col}" stroke-width="0.7"/>')
            if x % 50 == 0:
                elems.append(f'<text x="{px_x:.1f}" y="{by0 + bh + 13:.1f}" fill="#64748b" font-family="monospace" font-size="9" text-anchor="middle">{x}</text>')
        for y in range(0, int(self.bed_h) + 1, 10):
            _, py_y = self._tr_bed(0, y)
            col = "#243047" if (y % 50 == 0) else "#151d2e"
            elems.append(f'<line x1="{bx0:.1f}" y1="{py_y:.1f}" x2="{bx0 + bw:.1f}" y2="{py_y:.1f}" stroke="{col}" stroke-width="0.7"/>')
            if y % 50 == 0:
                elems.append(f'<text x="{bx0 - 6:.1f}" y="{py_y + 3:.1f}" fill="#64748b" font-family="monospace" font-size="9" text-anchor="end">{y}</text>')

        elems.append('<g clip-path="url(#bed-clip)">')

        # 2. Full A4 Copper Sheet Envelope at current Y shift (Front Half & Back Half zones)
        f_rx, f_ry, f_rw, f_rh = _svg_rect_bounds(0.0, 0.0, self.sheet_w, self.y_split, tr_sheet)
        b_rx, b_ry, b_rw, b_rh = _svg_rect_bounds(0.0, self.y_split, self.sheet_w, self.sheet_h, tr_sheet)
        elems.append(
            f'<rect x="{f_rx:.1f}" y="{f_ry:.1f}" width="{f_rw:.1f}" height="{f_rh:.1f}" '
            f'fill="rgba(16, 185, 129, 0.05)" stroke="#10b981" stroke-width="1.2" opacity="{"0.95" if bed_half=="front" else "0.28"}"/>'
        )
        elems.append(
            f'<rect x="{b_rx:.1f}" y="{b_ry:.1f}" width="{b_rw:.1f}" height="{b_rh:.1f}" '
            f'fill="rgba(139, 92, 246, 0.05)" stroke="#8b5cf6" stroke-width="1.2" opacity="{"0.95" if bed_half=="back" else "0.28"}"/>'
        )

        # 3. Fixed Single-Half Common Bed Washer Clamps (identical bed coords for both Front Half & Back Half; no PCB drill)
        for h in holders:
            hx, hy = float(h.get("x", 0)), float(h.get("y", 0))
            if hy < -15.0 or hy > self.bed_h + 15.0:
                continue
            gap = float(h.get("holder_gap", 3.0))
            if h.get("shape", "circle").lower() == "circle":
                rad = float(h.get("diameter", 10.0)) / 2.0
                cx, cy = self._tr_bed(hx, hy)
                elems.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{(rad + gap) * self.scale:.1f}" fill="rgba(239,68,68,0.14)" stroke="#ef4444" stroke-width="0.9" stroke-dasharray="3,2"/>')
                elems.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad * self.scale:.1f}" fill="rgba(220,38,38,0.42)" stroke="#f87171" stroke-width="1.6"/>')
                elems.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{max(2.0, rad * self.scale * 0.36):.1f}" fill="#090d16" stroke="#fca5a5" stroke-width="0.9"/>')
            else:
                hw = float(h.get("width", 10.0)) / 2.0
                hl = float(h.get("length", 20.0)) / 2.0
                crx, cry, crw, crh = _svg_rect_bounds(hx - hw, hy - hl, hx + hw, hy + hl, self._tr_bed)
                elems.append(f'<rect x="{crx:.1f}" y="{cry:.1f}" width="{crw:.1f}" height="{crh:.1f}" fill="rgba(220,38,38,0.45)" stroke="#f87171" stroke-width="1.4"/>')

        # 4. Left Margin Guides, Sheet Tag, and Units (upright left-to-right text even when mirrored_x=True)
        layer_key = "copper_bottom" if mirrored_x else "copper_top"
        tr_g = tr_sheet_upright if mirrored_x else tr_sheet
        half_guide_lines = guides.get("back_lines", []) if bed_half == "back" else guides.get("front_lines", [])
        half_guide_texts = guides.get("back_texts", []) if bed_half == "back" else guides.get("front_texts", [])
        g_d = _polylines_to_svg_path_d(half_guide_lines + half_guide_texts, tr_g)
        if g_d:
            elems.append(f'<path d="{g_d}" fill="none" stroke="#38bdf8" stroke-width="0.8" opacity="0.50"/>')

        if bed_half == "front":
            stag_d = _polylines_to_svg_path_d(sheet_tag.get("border", []) + sheet_tag.get("text", []) + sheet_tag.get("arrow", []), tr_g)
            if stag_d:
                elems.append(f'<path d="{stag_d}" fill="none" stroke="#f59e0b" stroke-width="1.0" opacity="0.85"/>')

        for u in units:
            u_is_active = ((u.y + u.h <= self.y_split + 1e-6) and bed_half == "front") or ((u.y >= self.y_split - 1e-6) and bed_half == "back")
            elems.extend(
                _render_unit_on_canvas(
                    u, tr_sheet, self.scale, layer_cache=layer_cache, layer_key=layer_key,
                    opacity=0.85 if u_is_active else 0.18, show_badge=u_is_active, mirrored_label=mirrored_x,
                    tr_upright_fn=(tr_sheet_upright if mirrored_x else None),
                    sheet_w=self.sheet_w,
                )
            )

        # 5. Active CNC Toolpaths for THIS operation (already in Bed coordinates)
        if active_polylines_bed:
            tp_d = _polylines_to_svg_path_d(active_polylines_bed, self._tr_bed)
            if tp_d:
                dash_attr = f' stroke-dasharray="{polyline_dash}"' if polyline_dash else ""
                elems.append(
                    f'<path d="{tp_d}" fill="none" stroke="{polyline_color}" '
                    f'stroke-width="{polyline_width:.2f}" stroke-linecap="round"{dash_attr}/>'
                )

        if inactive_drill_pts_bed:
            for (dx, dy) in inactive_drill_pts_bed:
                px_d, py_d = self._tr_bed(dx, dy)
                elems.append(f'<circle cx="{px_d:.1f}" cy="{py_d:.1f}" r="1.4" fill="#334155" opacity="0.5"/>')

        if active_drill_pts_bed:
            if len(active_drill_pts_bed) >= 2:
                trav_d = _polylines_to_svg_path_d([active_drill_pts_bed], self._tr_bed)
                trav_col = active_drill_color or "#38bdf8"
                elems.append(f'<path d="{trav_d}" fill="none" stroke="{trav_col}" stroke-width="0.7" stroke-dasharray="3,3" opacity="0.45"/>')
            d_col = active_drill_color or get_drill_color(active_drill_dia or 0.8)
            d_rad = max(2.8, ((active_drill_dia or 0.8) / 2.0) * self.scale * 1.4)
            for idx_p, (dx, dy) in enumerate(active_drill_pts_bed):
                px_d, py_d = self._tr_bed(dx, dy)
                ch = d_rad + 2.8
                elems.append(f'<circle cx="{px_d:.1f}" cy="{py_d:.1f}" r="{d_rad + 2.2:.1f}" fill="{d_col}" opacity="0.25"/>')
                elems.append(f'<circle cx="{px_d:.1f}" cy="{py_d:.1f}" r="{d_rad:.1f}" fill="{d_col}" stroke="#ffffff" stroke-width="0.9"/>')
                elems.append(f'<line x1="{px_d - ch:.1f}" y1="{py_d:.1f}" x2="{px_d + ch:.1f}" y2="{py_d:.1f}" stroke="#ffffff" stroke-width="0.6" opacity="0.8"/>')
                elems.append(f'<line x1="{px_d:.1f}" y1="{py_d - ch:.1f}" x2="{px_d:.1f}" y2="{py_d + ch:.1f}" stroke="#ffffff" stroke-width="0.6" opacity="0.8"/>')
                if idx_p == 0:
                    elems.append(f'<circle cx="{px_d:.1f}" cy="{py_d:.1f}" r="{d_rad + 5:.1f}" fill="none" stroke="#22c55e" stroke-width="1.3"/>')

        if pin_holes_bed:
            p_op = "0.96" if pin_holes_active else "0.72"
            r_pin = max(1.6, (pin_dia_mm / 2.0) * self.scale)
            r_outer = r_pin + 3.2
            ch_p = r_outer + 3.0
            p_labels_front = ["P1", "P2", "P3", "P4"]
            p_labels_flip = ["P2(F)", "P1(F)", "P4(F)", "P3(F)"]
            elems.append(f'<g opacity="{p_op}">')
            for idx_h, (px_h, py_h) in enumerate(pin_holes_bed):
                ux, uy = self._tr_bed(px_h, py_h)
                lbl = p_labels_flip[idx_h] if (mirrored_x and idx_h < 4) else (p_labels_front[idx_h] if idx_h < 4 else f"P{idx_h + 1}")
                elems.append(f'<circle cx="{ux:.1f}" cy="{uy:.1f}" r="{r_outer:.1f}" fill="rgba(232, 121, 249, 0.14)" stroke="#e879f9" stroke-width="1.3" stroke-dasharray="{"none" if pin_holes_active else "3,2"}"/>')
                elems.append(f'<circle cx="{ux:.1f}" cy="{uy:.1f}" r="{r_pin:.1f}" fill="rgba(20, 184, 166, 0.38)" stroke="#14b8a6" stroke-width="1.5"/>')
                elems.append(f'<line x1="{ux - ch_p:.1f}" y1="{uy:.1f}" x2="{ux + ch_p:.1f}" y2="{uy:.1f}" stroke="#5eead4" stroke-width="0.8"/>')
                elems.append(f'<line x1="{ux:.1f}" y1="{uy - ch_p:.1f}" x2="{ux:.1f}" y2="{uy + ch_p:.1f}" stroke="#5eead4" stroke-width="0.8"/>')
                tx_off = -30.0 if px_h > (self.sheet_w * 0.5) else (r_outer + 3.0)
                elems.append(
                    f'<rect x="{ux + tx_off - 2:.1f}" y="{uy - 8:.1f}" width="{len(lbl) * 5.8 + 5:.1f}" height="11" rx="2" '
                    f'fill="rgba(9, 13, 22, 0.88)" stroke="#14b8a6" stroke-width="0.7"/>'
                )
                elems.append(f'<text x="{ux + tx_off + 0.5:.1f}" y="{uy + 0.2:.1f}" fill="#99f6e4" font-family="monospace" font-size="7.5" font-weight="bold">{lbl}</text>')
            elems.append('</g>')

        elems.append('</g>')

        # 6. Bed Travel Envelope Box, Origin Crosshair, and Z-Zero Limit Switch Danger Zone
        elems.append(f'<rect x="{bx0:.1f}" y="{by0:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="none" stroke="#38bdf8" stroke-width="1.6" stroke-dasharray="6,3"/>')
        ox_p, oy_p = self._tr_bed(0.0, 0.0)
        elems.append(f'<circle cx="{ox_p:.1f}" cy="{oy_p:.1f}" r="4.5" fill="none" stroke="#22c55e" stroke-width="1.5"/>')
        elems.append(f'<text x="{ox_p + 6:.1f}" y="{oy_p + 13:.1f}" fill="#22c55e" font-family="monospace" font-size="8.5" font-weight="bold">G54 (0,0)</text>')
        elems.extend(self._draw_z_limit_switch_danger_zone(z_probe_switch))

        # Header & Orientation Badges (separated rows prevent horizontal collision)
        hdr_col = "#c084fc" if mirrored_x else "#38bdf8"
        bed_badge = f"BED {self.bed_w:.0f}x{self.bed_h:.0f}mm · {'FRONT HALF' if bed_half=='front' else f'SHIFT Y-{self.y_split:.0f}'}"
        elems.append(f'<text x="{self.pad_l * self.scale:.1f}" y="20" fill="{hdr_col}" font-family="monospace" font-weight="bold" font-size="10.8">{svg_escape(title)}</text>')
        elems.append(f'<text x="{self.px_w - self.pad_r * self.scale:.1f}" y="20" fill="#94a3b8" font-family="monospace" font-size="9.5" text-anchor="end">{svg_escape(bed_badge)}</text>')
        elems.append(f'<text x="{self.pad_l * self.scale:.1f}" y="38" fill="#cbd5e1" font-family="monospace" font-size="9.6">{svg_escape(subtitle)}</text>')

        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.px_w:.1f} {self.px_h:.1f}" '
            f'width="{self.px_w:.1f}" height="{self.px_h:.1f}">\n' + "\n".join(elems) + "\n</svg>\n"
        )


# ---------------------------------------------------------------------------
# G-code Formatter & Dialect Generator
# ---------------------------------------------------------------------------

def _sanitize_gcode_comment_text(text: str) -> str:
    """Replace inner parentheses so RS-274/FluidNC (...) comments never nest."""
    return str(text).replace("(", "[").replace(")", "]")


def _strip_gcode_parens(line: str) -> str:
    """Remove all parenthesized G-code comments, including nested (...) spans."""
    out: List[str] = []
    depth = 0
    for ch in line:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    return " ".join("".join(out).split())


def _extract_gcode_paren_comment(line: str) -> str:
    """Extract the inner text of the first balanced (...) comment on a line."""
    depth = 0
    buf: List[str] = []
    started = False
    for ch in line:
        if ch == "(":
            if depth > 0:
                buf.append(ch)
            depth += 1
            started = True
        elif ch == ")":
            if depth > 1:
                buf.append(ch)
                depth -= 1
            elif depth == 1:
                return "".join(buf).strip()
        elif depth > 0:
            buf.append(ch)
    return "".join(buf).strip() if started else ""


def _flatten_gcode_inline_comments(line: str) -> str:
    """Flatten any nested parentheses inside inline (...) comments for FluidNC."""
    out: List[str] = []
    depth = 0
    for ch in line:
        if ch == "(":
            depth += 1
            out.append("(" if depth == 1 else "[")
        elif ch == ")":
            if depth > 0:
                out.append(")" if depth == 1 else "]")
                depth -= 1
            else:
                out.append("]")
        else:
            out.append(ch)
    return "".join(out)


class GcodeBuilder:
    """Standardizes CNC G-code formatting with FluidNC, GRBL, Marlin & Klipper compatibility."""
    def __init__(self, title, feed=300.0, plunge=100.0, cut_z=-0.04, safe_z=5.0, spindle_rpm=10000,
                 park_x=275.0, park_y=0.0, machine_safe_z=10.0,
                 extra_header: Optional[List[str]] = None,
                 extra_footer: Optional[List[str]] = None):
        self.title = title
        self.feed = feed
        self.plunge = plunge
        self.cut_z = cut_z
        self.safe_z = safe_z
        self.spindle_rpm = spindle_rpm
        self.park_x = float(park_x)
        self.park_y = float(park_y)
        self.machine_safe_z = max(10.0, float(machine_safe_z))
        self.extra_header = [str(x).strip() for x in (extra_header or []) if str(x).strip()]
        self.extra_footer = [str(x).strip() for x in (extra_footer or []) if str(x).strip()]
        self.lines = []

    def header(self, comments=None):
        self.lines.append(f"; === {self.title} ===")
        self.lines.append("; Generated by KiBlocks PCBFab CNC Panelizer")
        if comments:
            for c in comments:
                self.lines.append(f"; {c}")
        self.lines.append("G21 ; Millimeter units")
        self.lines.append("G90 ; Absolute coordinates")
        self.lines.append(f"G53 G0 Z{self.machine_safe_z:.3f} ; Pull Z to machine top safe Z (10mm) before moving")
        for hl in self.extra_header:
            self.lines.append(hl)

    def verify_origin_and_prompt(self, verify_x: float = 20.0, verify_y: float = 20.0,
                                 verify_z: float = 2.0, enabled: bool = True):
        """Move to a known verification coordinate and pause (M0) so the operator can Continue or Abort."""
        if not enabled:
            return
        self.lines.append("; --- Startup Datum Verification & Continue/Abort Prompt ---")
        self.lines.append("M5 ; Ensure spindle is off during verification")
        self.lines.append(f"G53 G0 Z{self.machine_safe_z:.3f} ; Pull Z to machine top safe Z (10mm) before verification move")
        self.lines.append(f"G0 X{verify_x:.3f} Y{verify_y:.3f} ; Move to known verification point")
        self.lines.append(f"G0 Z{verify_z:.3f} ; Lower to verification check height")
        self.lines.append(
            f"(MSG, Confirm spindle is off and tool is at verify point X{verify_x:.3f} Y{verify_y:.3f} Z{verify_z:.3f} - Continue or Abort)"
        )
        self.lines.append(f"M0 (Confirm spindle is off and tool is at verify point X{verify_x:.3f} Y{verify_y:.3f} Z{verify_z:.3f})")
        self.lines.append(f"G53 G0 Z{self.machine_safe_z:.3f} ; Pull Z to machine top safe Z (10mm) before spindle start")

    def spindle_start(self):
        self.lines.append(f"M3 S{self.spindle_rpm} ; Start spindle clockwise")
        self.lines.append("G4 P1.5 ; Dwell 1.5s for spindle to reach speed")

    def engrave_polyline(self, polyline: List[Tuple[float, float]], z_depth: Optional[float] = None):
        if not polyline:
            return
        z = z_depth if z_depth is not None else self.cut_z
        start_x, start_y = polyline[0]
        self.lines.append(f"G0 X{start_x:.3f} Y{start_y:.3f}")
        self.lines.append(f"G1 Z{z:.3f} F{self.plunge:.1f}")
        for pt in polyline[1:]:
            self.lines.append(f"G1 X{pt[0]:.3f} Y{pt[1]:.3f} F{self.feed:.1f}")
        self.lines.append(f"G0 Z{self.safe_z:.3f}")

    def peck_drill(self, x: float, y: float, depth: float = -1.8, step: float = 0.4):
        self.lines.append(f"G0 X{x:.3f} Y{y:.3f}")
        curr_z = 0.0
        while curr_z > depth:
            curr_z = max(depth, curr_z - step)
            self.lines.append(f"G1 Z{curr_z:.3f} F{self.plunge:.1f}")
            self.lines.append(f"G0 Z0.500")
        self.lines.append(f"G0 Z{self.safe_z:.3f}")

    def footer(self):
        self.lines.append(f"G53 G0 Z{self.machine_safe_z:.3f} ; Pull Z to machine top safe Z (10mm) before parking")
        self.lines.append("M5 ; Stop spindle")
        self.lines.append("S0 ; Zero spindle RPM")
        self.lines.append(f"G53 G0 X{self.park_x:.3f} Y{self.park_y:.3f} ; Park at X max, Y0 tool change position")
        for fl in self.extra_footer:
            self.lines.append(fl)
        self.lines.append("M2 ; End program")

    def get_text(self):
        return "\n".join(self.lines) + "\n"


# ---------------------------------------------------------------------------
# Multi-Step Manufacturing Pipeline Coordinator
# ---------------------------------------------------------------------------

def _split_polyline_by_y(poly: List[Tuple[float, float]], y_split: float) -> Tuple[List[List[Tuple[float, float]]], List[List[Tuple[float, float]]]]:
    """
    Split a polyline cleanly across y = y_split so front-half paths stay strictly <= y_split
    and back-half paths (shifted by -y_split) stay strictly >= 0 for Y-axis-only bed shifts.
    """
    if not poly or len(poly) < 2:
        return [], []
    front_segs: List[List[Tuple[float, float]]] = []
    back_segs: List[List[Tuple[float, float]]] = []
    cur_front: List[Tuple[float, float]] = []
    cur_back: List[Tuple[float, float]] = []

    def flush(cur, target):
        if len(cur) >= 2:
            target.append(cur)

    for i in range(len(poly) - 1):
        x0, y0 = poly[i]
        x1, y1 = poly[i + 1]
        in_f0 = (y0 <= y_split + 1e-6)
        in_f1 = (y1 <= y_split + 1e-6)

        if in_f0 and in_f1:
            if not cur_front:
                cur_front.append((x0, y0))
            cur_front.append((x1, y1))
        elif (not in_f0) and (not in_f1):
            if not cur_back:
                cur_back.append((x0, y0 - y_split))
            cur_back.append((x1, y1 - y_split))
        else:
            # Segment crosses y_split: interpolate exact crossing point
            dy = y1 - y0
            t = (y_split - y0) / dy if abs(dy) > 1e-9 else 0.0
            xc = x0 + t * (x1 - x0)
            if in_f0:
                if not cur_front:
                    cur_front.append((x0, y0))
                cur_front.append((xc, y_split))
                flush(cur_front, front_segs)
                cur_front = []
                cur_back = [(xc, 0.0), (x1, y1 - y_split)]
            else:
                if not cur_back:
                    cur_back.append((x0, y0 - y_split))
                cur_back.append((xc, 0.0))
                flush(cur_back, back_segs)
                cur_back = []
                cur_front = [(xc, y_split), (x1, y1)]

    flush(cur_front, front_segs)
    flush(cur_back, back_segs)
    return front_segs, back_segs


def _merge_1d_intervals(intervals: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Merge overlapping/adjacent 1D intervals for single-pass deduplicated perimeter cutting."""
    sorted_iv = sorted((min(a, b), max(a, b)) for (a, b) in intervals if abs(b - a) > 0.1)
    merged: List[Tuple[float, float]] = []
    for a, b in sorted_iv:
        if not merged or a > merged[-1][1] + 0.05:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
    return merged


def _collect_unit_perimeter_axes(
    units: List[PlacedUnit], include_seams: bool = False
) -> Tuple[Dict[float, List[Tuple[float, float]]], Dict[float, List[Tuple[float, float]]]]:
    """Collect deduplicatable horizontal and vertical edge segments across unit PCB & tag boxes."""
    horiz_edges: Dict[float, List[Tuple[float, float]]] = {}
    vert_edges: Dict[float, List[Tuple[float, float]]] = {}

    def add_h(y_val: float, x0: float, x1: float):
        a, b = min(x0, x1), max(x0, x1)
        if b - a > 0.1:
            horiz_edges.setdefault(round(y_val, 3), []).append((a, b))

    def add_v(x_val: float, y0: float, y1: float):
        a, b = min(y0, y1), max(y0, y1)
        if b - a > 0.1:
            vert_edges.setdefault(round(x_val, 3), []).append((a, b))

    for u in units:
        px0, py0, px1, py1 = u.pcb_box.bounds
        tx0, ty0, tx1, ty1 = u.tab_box.bounds
        if u.attach_side == "bottom":
            add_h(py1, px0, px1)
            add_v(px0, py0, py1)
            add_v(px1, py0, py1)
            if include_seams:
                add_h(py0, px0, px1)
            add_h(ty0, tx0, tx1)
            add_v(tx0, ty0, ty1)
            add_v(tx1, ty0, ty1)
        else:
            add_h(py0, px0, px1)
            add_h(py1, px0, px1)
            add_v(px1, py0, py1)
            if include_seams:
                add_v(px0, py0, py1)
            add_v(tx0, ty0, ty1)
            add_h(ty0, tx0, tx1)
            add_h(ty1, tx0, tx1)
    return horiz_edges, vert_edges


def _collect_pcb_cut_lines(units: List[PlacedUnit], layer_cache: Optional[LayerGeometryCache] = None) -> List[List[Tuple[float, float]]]:
    """
    Collect continuous PCB perimeter/seam cut lines (plus any internal outline cutouts)
    in sheet coordinates for shallow isolation/clearing during Copper & Solder Mask passes.
    """
    if not units:
        return []
    horiz_edges, vert_edges = _collect_unit_perimeter_axes(units, include_seams=True)
    segs: List[List[Tuple[float, float]]] = []
    for yk, ivs in sorted(horiz_edges.items()):
        for a, b in _merge_1d_intervals(ivs):
            segs.append([(a, yk), (b, yk)])
    for xk, ivs in sorted(vert_edges.items()):
        for a, b in _merge_1d_intervals(ivs):
            segs.append([(xk, a), (xk, b)])

    if layer_cache is not None:
        for u in units:
            outline = layer_cache.get_project_layers(u.project).get("outline")
            if outline is None or outline.is_empty:
                continue
            geoms = list(outline.geoms) if hasattr(outline, "geoms") else [outline]
            for g in geoms:
                if g.geom_type == "Polygon":
                    for interior in g.interiors:
                        pts = [u.to_sheet_coords(px, py) for (px, py) in interior.coords]
                        if len(pts) >= 2:
                            segs.append(pts)
                elif g.geom_type == "LineString":
                    pts = [u.to_sheet_coords(px, py) for (px, py) in g.coords]
                    if len(pts) >= 2:
                        segs.append(pts)
    return segs


def _deduplicate_and_tab_perimeter_edges(half_units: List[PlacedUnit], y_off: float, bridge_tab_len: float = 3.0) -> List[List[Tuple[float, float]]]:
    """
    Collect all non-seam perimeter edges of unit PCB boxes (plus outer tag outer edges),
    deduplicate shared boundaries between zero-gap adjacent boards for single-pass cutting,
    and insert retention bridge tabs on long outer/shared edges so boards stay anchored.
    """
    if not half_units:
        return []

    horiz_edges, vert_edges = _collect_unit_perimeter_axes(half_units, include_seams=False)
    cut_segs: List[List[Tuple[float, float]]] = []

    for yk, ivs in sorted(horiz_edges.items()):
        ym = yk - y_off
        for (a, b) in _merge_1d_intervals(ivs):
            if (b - a) > bridge_tab_len * 4.0:
                mid = 0.5 * (a + b)
                cut_segs.append([(a, ym), (mid - bridge_tab_len / 2.0, ym)])
                cut_segs.append([(mid + bridge_tab_len / 2.0, ym), (b, ym)])
            else:
                cut_segs.append([(a, ym), (b, ym)])

    for xk, ivs in sorted(vert_edges.items()):
        for (a, b) in _merge_1d_intervals(ivs):
            am, bm = a - y_off, b - y_off
            if (bm - am) > bridge_tab_len * 4.0:
                mid = 0.5 * (am + bm)
                cut_segs.append([(xk, am), (xk, mid - bridge_tab_len / 2.0)])
                cut_segs.append([(xk, mid + bridge_tab_len / 2.0), (xk, bm)])
            else:
                cut_segs.append([(xk, am), (xk, bm)])

    return cut_segs


class ManufacturingPipeline:
    """Executes multi-step G-code, SVG (circuit, unit, sheet & CNC bed views), and metadata generation."""
    def __init__(self, sheets: List[List[PlacedUnit]], layer_cache: LayerGeometryCache,
                 holders_mgr: HolderManager, config: Dict,
                 out_gcode_dir="manufacture_gcode", out_svg_dir="manufacture_svg",
                 out_guides_dir="manufacture_guides", tool_config_path: Optional[str] = None):
        self.sheets = sheets
        self.layer_cache = layer_cache
        self.holders_mgr = holders_mgr
        self.cfg = config
        self.out_gcode_dir = out_gcode_dir
        self.out_svg_dir = out_svg_dir
        self.out_guides_dir = out_guides_dir
        self.breakaway_cfg = BreakawayConfig.from_config(config)

        import gerber_to_gcode
        tool_params, resolved_tool_cfg_p = gerber_to_gcode.load_tool_config(tool_config_path)
        raw_tool_cfg = {}
        if resolved_tool_cfg_p and os.path.isfile(resolved_tool_cfg_p):
            try:
                with open(resolved_tool_cfg_p, "r", encoding="utf-8") as tf:
                    raw_tool_cfg = json.load(tf)
            except Exception:
                raw_tool_cfg = {}

        self.iso_tool_dia = float(tool_params.get("tool_dia", 0.2))
        self.iso_cut_depth = float(tool_params.get("cut_depth", -0.04))
        self.iso_feed_rate = float(tool_params.get("feed_rate", 300.0))
        self.iso_plunge_rate = float(tool_params.get("plunge_rate", 80.0))
        self.iso_spindle_rpm = int(tool_params.get("spindle_speed", 10000))
        self.iso_safe_z = float(tool_params.get("safe_z", 5.0))
        self.iso_passes = int(tool_params.get("passes", 1))
        self.iso_stepover = float(tool_params.get("stepover", 0.55))
        self.clear_copper = bool(tool_params.get("clear_copper", True))
        self.engrave_edge = not bool(tool_params.get("no_engrave_edge", False))
        self.clear_tool_dia = float(tool_params.get("clear_tool_dia", 1.0))
        self.clear_stepover = float(tool_params.get("clear_stepover", 0.55))
        self.clear_feed_rate = float(tool_params.get("clear_feed_rate", 450.0))
        self.clear_cut_depth = float(tool_params.get("clear_cut_depth", self.iso_cut_depth))
        self.clear_plunge_rate = float(tool_params.get("clear_plunge_rate", self.iso_plunge_rate))
        self.clear_safe_z = float(tool_params.get("clear_safe_z", self.iso_safe_z))
        self.clear_spindle_rpm = int(tool_params.get("clear_spindle_speed", self.iso_spindle_rpm))

        self.drill_depth = float(tool_params.get("drill_depth", -1.8))
        self.drill_feed = float(tool_params.get("drill_feed", 150.0))
        self.drill_plunge = float(tool_params.get("drill_plunge_rate", 80.0))
        self.drill_peck = float(tool_params.get("drill_peck_step", 0.4))
        self.drill_spindle_rpm = int(tool_params.get("drill_spindle_speed", 10000))
        self.drill_safe_z = float(tool_params.get("drill_safe_z", tool_params.get("safe_z", 5.0)))

        self.mask_tool_dia = float(tool_params.get("mask_clear_tool_dia", 0.4))
        self.mask_cut_depth = float(tool_params.get("mask_clear_depth", -0.06))
        self.mask_feed_rate = float(tool_params.get("mask_clear_feed", 300.0))
        self.mask_plunge_rate = float(tool_params.get("mask_clear_plunge", 80.0))
        self.mask_safe_z = float(tool_params.get("mask_clear_safe_z", self.iso_safe_z))
        self.mask_spindle_rpm = int(tool_params.get("mask_clear_spindle_speed", 10000))

        self.slot_tool_dia = float(tool_params.get("slot_milling_tool_dia", tool_params.get("cutout_tool_dia", 1.0)))
        self.slot_cut_depth = float(tool_params.get("slot_milling_depth", tool_params.get("cutout_depth", -1.8)))
        self.slot_feed = float(tool_params.get("slot_milling_feed", tool_params.get("cutout_feed", 200.0)))
        self.slot_plunge = float(tool_params.get("slot_milling_plunge", tool_params.get("cutout_plunge_rate", 80.0)))
        self.slot_safe_z = float(tool_params.get("slot_milling_safe_z", tool_params.get("cutout_safe_z", self.iso_safe_z)))
        self.slot_spindle_rpm = int(tool_params.get("slot_milling_spindle_speed", tool_params.get("cutout_spindle_speed", 10000)))
        self.slot_passes = max(1, int(tool_params.get("slot_milling_passes", 2)))

        self.cutout_tool_dia = float(tool_params.get("cutout_tool_dia", 1.0))
        self.cutout_depth = float(tool_params.get("cutout_depth", -1.8))
        self.cutout_feed = float(tool_params.get("cutout_feed", 200.0))
        self.cutout_plunge = float(tool_params.get("cutout_plunge_rate", 80.0))
        self.cutout_safe_z = float(tool_params.get("cutout_safe_z", self.iso_safe_z))
        self.cutout_spindle_rpm = int(tool_params.get("cutout_spindle_speed", 10000))
        self.cutout_passes = max(1, int(tool_params.get("cutout_passes", 3)))

        self.tool_meta = raw_tool_cfg.get("tool_meta") if isinstance(raw_tool_cfg.get("tool_meta"), dict) else {}
        self.drilling_catalog = raw_tool_cfg.get("drilling_catalog") if isinstance(raw_tool_cfg.get("drilling_catalog"), list) else []
        self.selection_reasons = raw_tool_cfg.get("selection_reasons") if isinstance(raw_tool_cfg.get("selection_reasons"), dict) else {}
        iso_m = self.tool_meta.get("isolation") or {}
        clr_m = self.tool_meta.get("clearing") or {}
        drl_m = self.tool_meta.get("drilling") or {}
        msk_m = self.tool_meta.get("mask_clear") or {}
        slt_m = self.tool_meta.get("slot_milling") or {}
        cut_m = self.tool_meta.get("cutout") or {}
        iso_ang = float(iso_m.get("v_angle_deg", 30.0) or 30.0)
        self.iso_tool_label = iso_m.get("name") or f"{int(round(iso_ang))}° / {self.iso_tool_dia:g}mm V-Bit"
        self.clear_tool_label = clr_m.get("name") or f"{self.clear_tool_dia:g}mm Flat Endmill"
        self.drill_tool_label = drl_m.get("name") or "Carbide PCB Drill"
        self.mask_tool_label = msk_m.get("name") or f"{self.mask_tool_dia:g}mm Mask Clear Bit"
        self.slot_tool_label = slt_m.get("name") or f"{self.slot_tool_dia:g}mm Slot Endmill"
        self.cutout_tool_label = cut_m.get("name") or f"{self.cutout_tool_dia:g}mm Corn Endmill"

        self.process_plan = config.get("process_plan") or raw_tool_cfg.get("process_plan") or {}
        self.plan_header_lines = [ln for ln in str(self.process_plan.get("header_gcode", "")).splitlines() if ln.strip()]
        self.plan_footer_lines = [ln for ln in str(self.process_plan.get("footer_gcode", "")).splitlines() if ln.strip()]

        self.iso_cfg = {
            "tool_dia": self.iso_tool_dia,
            "cut_depth": self.iso_cut_depth,
            "passes": self.iso_passes,
            "stepover": self.iso_stepover,
            "clear_copper": self.clear_copper,
            "clear_tool_dia": self.clear_tool_dia,
            "clear_stepover": self.clear_stepover,
        }

        self.sheet_w = float(config.get("copper_sheet", {}).get("sheet_width_mm", 210.0))
        self.sheet_h = float(config.get("copper_sheet", {}).get("sheet_height_mm", 297.0))
        cnc = config.get("cnc_limits", {})
        self.bed_travel_x = float(cnc.get("bed_travel_x_mm", 275.0))
        self.bed_travel_y = float(cnc.get("bed_travel_y_mm", 170.0))
        self.bed_milling_y = float(cnc.get("bed_milling_y_mm", 165.0))
        self.left_margin = float(cnc.get("left_margin_guide_width_mm", 18.0))
        raw_split = float(cnc.get("y_split_threshold_mm", 145.0))
        if self.sheet_h > self.bed_milling_y:
            self.y_split = max(max(0.0, self.sheet_h - self.bed_milling_y), min(raw_split, self.bed_milling_y))
        else:
            self.y_split = raw_split

        self.sheet_tag_pos = config.get("sheet_tag_strip", {}).get("tag_position", "front_right")
        fix_cfg = config.get("guides_and_fixturing", {})
        self.enable_dowel_pin_lock = bool(fix_cfg.get("enable_dowel_pin_lock", False))
        sv_cfg = fix_cfg.get("startup_verification", {}) or {}
        self.verify_enabled = bool(sv_cfg.get("enabled", True))
        self.verify_x = float(sv_cfg.get("verify_x_mm", 20.0))
        self.verify_y = float(sv_cfg.get("verify_y_mm", 20.0))
        self.verify_z = float(sv_cfg.get("verify_z_mm", 2.0))
        self.bed_svg_builder = BedSvgBuilder(
            bed_w=self.bed_travel_x, bed_h=self.bed_travel_y,
            sheet_w=self.sheet_w, sheet_h=self.sheet_h, y_split=self.y_split,
        )

        os.makedirs(self.out_gcode_dir, exist_ok=True)
        os.makedirs(self.out_svg_dir, exist_ok=True)
        os.makedirs(self.out_guides_dir, exist_ok=True)

        self.generated_files: List[str] = []
        self.bed_operations: Dict[int, List[Dict[str, Any]]] = {}
        self.sheet_4pt_pins_by_sheet: Dict[int, List[Tuple[float, float]]] = {}
        self.sheet_edge_drills_by_sheet: Dict[int, Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]] = {}
        self.clamp_pin_dia = float(fix_cfg.get("alignment_pin_hole_dia_mm", 3.0))

    def _match_drill_profile(self, hole_dia: float) -> Dict[str, Any]:
        """Match a Gerber hole diameter against ticked carbide drill bits in drilling_catalog."""
        if self.drilling_catalog:
            best = min(
                self.drilling_catalog,
                key=lambda d: (abs(float(d.get("tool_dia_mm", 0.8)) - float(hole_dia)), float(d.get("tool_dia_mm", 0.8))),
            )
            tid = str(best.get("tool_id") or "")
            tname = str(best.get("name") or f"{float(best.get('tool_dia_mm', hole_dia)):g}mm Carbide Drill")
            return {
                "tool_id": tid,
                "name": tname,
                "tool_dia_mm": float(best.get("tool_dia_mm", hole_dia)),
                "depth": float(best.get("cut_depth_mm", self.drill_depth)),
                "feed": float(best.get("feed_rate_mm_min", self.drill_feed)),
                "plunge": float(best.get("plunge_rate_mm_min", self.drill_plunge)),
                "peck": max(0.1, float(best.get("peck_step_mm", self.drill_peck))),
                "safe_z": float(best.get("safe_z_mm", self.drill_safe_z)),
                "rpm": int(best.get("spindle_rpm", self.drill_spindle_rpm)),
                "pinned": bool(best.get("pinned", False)),
            }
        drl_m = self.tool_meta.get("drilling") or {}
        return {
            "tool_id": str(drl_m.get("tool_id") or ""),
            "name": str(drl_m.get("name") or f"{hole_dia:.2f}mm Carbide Drill"),
            "tool_dia_mm": float(hole_dia),
            "depth": self.drill_depth,
            "feed": self.drill_feed,
            "plunge": self.drill_plunge,
            "peck": self.drill_peck,
            "safe_z": self.drill_safe_z,
            "rpm": self.drill_spindle_rpm,
            "pinned": False,
        }

    def _tool_header_note(self, role: str, matched: Optional[Dict[str, Any]] = None) -> str:
        if matched:
            tid = matched.get("tool_id") or ""
            tname = matched.get("name") or ""
            mode_tag = "Pinned" if matched.get("pinned") else "Smart-Matched"
            suffix = f" ({tid})" if tid else ""
            return f"{mode_tag} Tool [{role}]: {tname}{suffix}"
        meta = self.tool_meta.get(role) or {}
        tid = meta.get("tool_id") or ""
        tname = meta.get("name") or ""
        reason = self.selection_reasons.get(role) or meta.get("reason") or ""
        r_note = f" — {reason}" if reason else ""
        if tid and tname:
            return f"Assigned Tool [{role}]: {tname} ({tid}){r_note}"
        if tname:
            return f"Assigned Tool [{role}]: {tname}{r_note}"
        return f"Tool Profile [{role}]"

    def _apply_startup_verify(self, gb: GcodeBuilder, half: str = "front"):
        if not self.verify_enabled:
            return
        vx, vy = self.holders_mgr.find_safe_verification_point(
            self.verify_x, self.verify_y, half=half,
            max_x=self.sheet_w - 5.0, max_y=self.y_split - 5.0
        )
        gb.verify_origin_and_prompt(verify_x=vx, verify_y=vy, verify_z=self.verify_z, enabled=True)

    def _clean_old_files(self):
        """Clean old generated G-code and SVG files to prevent obsolete files from lingering."""
        for d, exts in [(self.out_gcode_dir, [".gcode", ".txt"]), (self.out_svg_dir, [".svg"])]:
            if os.path.exists(d):
                for fname in os.listdir(d):
                    if any(fname.endswith(ext) for ext in exts):
                        try:
                            os.remove(os.path.join(d, fname))
                        except OSError:
                            pass

    def _validate_all_svgs(self):
        """Ensure every generated SVG parses cleanly as valid XML so browsers never blank out."""
        invalid = []
        for fname in sorted(os.listdir(self.out_svg_dir)):
            if not fname.endswith(".svg"):
                continue
            fpath = os.path.join(self.out_svg_dir, fname)
            try:
                ET.parse(fpath)
            except Exception as exc:
                invalid.append((fname, str(exc)))
        if invalid:
            raise ValueError(f"Generated invalid XML SVG(s): {invalid[:5]}")

    def _record_bed_op(
        self,
        sheet_num: int,
        units: List[PlacedUnit],
        step_code: str,
        step_title: str,
        work_type: str,
        tool_name: str,
        tool_dia_mm: float,
        board_side: str,          # "top" | "bottom"
        bed_half: str,            # "front" | "back"
        gcode_fname: str,
        depth_mm: float,
        feed_mm_min: float,
        spindle_rpm: int,
        shift_action: str,
        stats_label: str,
        started_back_same_tool: bool = False,
        active_polylines_bed: Optional[List[List[Tuple[float, float]]]] = None,
        polyline_color: str = "#fbbf24",
        polyline_width: float = 1.1,
        polyline_dash: str = "",
        active_drill_dia: Optional[float] = None,
        active_drill_pts_bed: Optional[List[Tuple[float, float]]] = None,
        inactive_drill_pts_bed: Optional[List[Tuple[float, float]]] = None,
        pin_holes_bed: Optional[List[Tuple[float, float]]] = None,
    ) -> Dict[str, Any]:
        """Generate a CNC Bed SVG for one physical setup and append its metadata entry."""
        ops_list = self.bed_operations.setdefault(sheet_num, [])
        seq = len(ops_list) + 1
        sm_color = units[0].project.solder_mask_color if units else "green"
        is_mirrored_op = (board_side == "bottom")
        guides = generate_left_guides(
            self.sheet_w, self.sheet_h, margin_w=self.left_margin, y_shift=self.y_split,
            enable_dowel_pins=self.enable_dowel_pin_lock, mirrored_x=is_mirrored_op,
            holders_mgr=self.holders_mgr,
        )
        s_tag = generate_sheet_tag(
            sheet_num, len(self.sheets), len(units), solder_mask_color=sm_color,
            sheet_w=self.sheet_w, left_margin=self.left_margin,
            tag_position=self.sheet_tag_pos, holders_mgr=self.holders_mgr,
            mirrored_x=is_mirrored_op, side_label=("BACK" if is_mirrored_op else "FRONT"),
        )

        # Compute actual coordinate bounds within CNC bed travel
        xs: List[float] = []
        ys: List[float] = []
        for poly in (active_polylines_bed or []):
            for px, py in poly:
                xs.append(px)
                ys.append(py)
        for px, py in (active_drill_pts_bed or []) + (pin_holes_bed or []):
            xs.append(px)
            ys.append(py)
        bounds_x = [round(min(xs), 2), round(max(xs), 2)] if xs else [0.0, 0.0]
        bounds_y = [round(min(ys), 2), round(max(ys), 2)] if ys else [0.0, 0.0]

        side_tag = "BACK SIDE (MIRRORED FLIP Y)" if board_side == "bottom" else "FRONT SIDE (TOP UP)"
        half_tag = "FRONT BED HALF" if bed_half == "front" else f"BACK BED HALF (Y-{self.y_split:.0f}mm)"
        svg_title = f"SHEET {sheet_num:02d} · OP #{seq:02d} · {step_title.upper()} · {side_tag} · {half_tag}"
        svg_sub = f"Tool: {tool_name} | Depth: {depth_mm:.2f}mm | {stats_label} | File: {gcode_fname}"

        raw_slug = f"{step_code}_{board_side}_{bed_half}_{tool_name}".replace("°", "deg")
        safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_slug).strip("_")
        svg_fname = f"Bed_Sheet{sheet_num:02d}_Op{seq:02d}_{safe_slug}.svg"

        effective_pins = pin_holes_bed
        if not effective_pins and bed_half == "front":
            effective_pins = self.sheet_4pt_pins_by_sheet.get(sheet_num, [])
        pins_active = step_code in ("Step0P", "Step0V")
        drill_col_override = "#f97316" if step_code == "Step1E" else None

        svg_content = self.bed_svg_builder.build_operation_svg(
            sheet_num=sheet_num,
            op_seq=seq,
            title=svg_title,
            subtitle=svg_sub,
            board_side=board_side,
            bed_half=bed_half,
            units=units,
            holders=self.holders_mgr.holders,
            guides=guides,
            sheet_tag=s_tag,
            layer_cache=self.layer_cache,
            active_polylines_bed=active_polylines_bed,
            polyline_color=polyline_color,
            polyline_width=polyline_width,
            polyline_dash=polyline_dash,
            active_drill_dia=active_drill_dia,
            active_drill_pts_bed=active_drill_pts_bed,
            inactive_drill_pts_bed=inactive_drill_pts_bed,
            pin_holes_bed=effective_pins,
            z_probe_switch=self.holders_mgr.z_probe_switch,
            active_drill_color=drill_col_override,
            pin_holes_active=pins_active,
            pin_dia_mm=self.clamp_pin_dia,
        )
        with open(os.path.join(self.out_svg_dir, svg_fname), "w", encoding="utf-8") as f:
            f.write(svg_content)

        op_entry = {
            "op_id": f"S{sheet_num:02d}-OP{seq:02d}",
            "sheet_num": sheet_num,
            "seq": seq,
            "step_code": step_code,
            "step_title": step_title,
            "work_type": work_type,
            "tool_name": tool_name,
            "tool_dia_mm": round(float(tool_dia_mm), 3),
            "board_side": board_side,
            "mirrored": (board_side == "bottom"),
            "bed_half": bed_half,
            "y_shift_mm": 0.0 if bed_half == "front" else round(self.y_split, 2),
            "started_back_same_tool": started_back_same_tool,
            "shift_action": shift_action,
            "gcode_file": gcode_fname,
            "svg_file": svg_fname,
            "depth_mm": round(float(depth_mm), 3),
            "feed_mm_min": round(float(feed_mm_min), 1),
            "spindle_rpm": int(spindle_rpm),
            "stats_label": stats_label,
            "bounds_x": bounds_x,
            "bounds_y": bounds_y,
        }
        ops_list.append(op_entry)
        return op_entry

    def run(self):
        self._clean_old_files()
        self.bed_operations = {}

        # 1. Generate Individual Circuit Gerber SVGs (Step-by-Step Inspector)
        self._generate_circuit_gerber_svgs()

        # 2. Generate Individual Manufactured Unit SVGs (Every Unit in the Batch)
        self._generate_unit_svgs()

        # 3. Process each Sheet (Dual-Sided + Constrained Bed Y-axis-only + Serpentine Drill Optimization)
        self.sheet_4pt_pins_by_sheet = {}
        self.sheet_edge_drills_by_sheet = {}
        for s_idx, units in enumerate(self.sheets):
            sheet_num = s_idx + 1
            print(f"\n>>> Generating Manufacturing Package for Sheet {sheet_num}/{len(self.sheets)} ({len(units)} units)...")

            self.sheet_4pt_pins_by_sheet[sheet_num] = self._compute_single_face_4pt_clamp_pins(
                units, pin_dia=self.clamp_pin_dia
            )
            edge_dia = float(self.slot_tool_dia or self.cutout_tool_dia or self.breakaway_cfg.milling_tool_dia_mm)
            self.sheet_edge_drills_by_sheet[sheet_num] = self._collect_pcb_cutting_edge_drill_points(
                units, edge_dia=edge_dia
            )

            self._generate_composite_svg(sheet_num, units)

            plan_stages = self.process_plan.get("stages") if isinstance(self.process_plan, dict) else None
            default_order = ["step0", "step1", "step2", "step3", "step4", "step5", "step6", "step7"]
            stage_runners = {
                "step0": lambda: self._generate_step0_alignment_guides(sheet_num, units),
                "step1": lambda: self._generate_step1_drilling(sheet_num, units),
                "step2": lambda: self._generate_step2_vias_guide(sheet_num),
                "step3": lambda: self._generate_step3_top_isolation(sheet_num, units),
                "step4": lambda: self._generate_step4_bottom_isolation(sheet_num, units),
                "step5": lambda: self._generate_step5_solder_mask(sheet_num, units),
                "step6": lambda: self._generate_step6_silkscreen(sheet_num, units),
                "step7": lambda: self._generate_step7_snapable_cutout(sheet_num, units),
            }
            if isinstance(plan_stages, list) and plan_stages:
                for st in plan_stages:
                    if not isinstance(st, dict) or not st.get("enabled", True):
                        continue
                    runner = stage_runners.get(str(st.get("id", "")).strip().lower())
                    if runner:
                        runner()
            else:
                for sid in default_order:
                    stage_runners[sid]()

        # 4. Validate XML integrity of every generated SVG
        self._validate_all_svgs()

        # 5. Synchronize dynamic step-by-step fabrication checklist (with Limit Switch Z-Zero & tool changes)
        self._sync_fabrication_checklist()

        # 6. Output manufacture_metadata.json
        self._generate_manufacture_metadata_json()

        print(f"\n[SUCCESS] All files generated under '{self.out_gcode_dir}', '{self.out_svg_dir}', and '{self.out_guides_dir}'.")
        return self.generated_files

    def _generate_circuit_gerber_svgs(self):
        """Generates normal & mirrored SVGs across all manufacturing layers (including Front & Back Mask/Silkscreen)."""
        seen = set()
        for sheet in self.sheets:
            for u in sheet:
                p = u.project
                if p.pcb_id in seen:
                    continue
                seen.add(p.pcb_id)
                p_data = self.layer_cache.get_project_layers(p)
                builder = CircuitSvgBuilder(
                    p, p_data, tab_w=u.tab_w, breakaway_cfg=self.breakaway_cfg,
                    layer_cache=self.layer_cache, iso_cfg=self.iso_cfg,
                )

                step_svgs = [
                    (f"Circuit_{p.pcb_id}_Composite_Stackup.svg", builder.build_composite_stackup_svg(mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Composite_Stackup_Mirrored.svg", builder.build_composite_stackup_svg(mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step1_Drills.svg", builder.build_step1_drills_svg(mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step1_Drills_Mirrored.svg", builder.build_step1_drills_svg(mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step3_Top_Copper.svg", builder.build_step3_top_copper_svg(mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step3_Top_Copper_Mirrored.svg", builder.build_step3_top_copper_svg(mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step4_Bottom_Copper.svg", builder.build_step4_bottom_copper_svg(mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step4_Bottom_Copper_Mirrored.svg", builder.build_step4_bottom_copper_svg(mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step5_Solder_Mask_Front.svg", builder.build_step5_solder_mask_svg(side="front", mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step5_Solder_Mask_Front_Mirrored.svg", builder.build_step5_solder_mask_svg(side="front", mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step5_Solder_Mask_Back.svg", builder.build_step5_solder_mask_svg(side="back", mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step5_Solder_Mask_Back_Mirrored.svg", builder.build_step5_solder_mask_svg(side="back", mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step6_Silkscreen_Front.svg", builder.build_step6_silkscreen_svg(side="front", mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step6_Silkscreen_Front_Mirrored.svg", builder.build_step6_silkscreen_svg(side="front", mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step6_Silkscreen_Back.svg", builder.build_step6_silkscreen_svg(side="back", mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step6_Silkscreen_Back_Mirrored.svg", builder.build_step6_silkscreen_svg(side="back", mirror_x=True)),
                    (f"Circuit_{p.pcb_id}_Step7_Cutout_SnapTab.svg", builder.build_step7_snap_cutout_svg(mirror_x=False)),
                    (f"Circuit_{p.pcb_id}_Step7_Cutout_SnapTab_Mirrored.svg", builder.build_step7_snap_cutout_svg(mirror_x=True)),
                ]
                for fname, svg_content in step_svgs:
                    fpath = os.path.join(self.out_svg_dir, fname)
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(svg_content)
                print(f"  [+] Generated {len(step_svgs)} circuit inspection SVGs (Front/Back + Mirror variants) for {p.pcb_id} ({p.project_name})")

    def _generate_unit_svgs(self):
        """Generates Front Side & Back Side (Normal/Mirrored) SVG previews for EVERY unit manufactured in the run."""
        count = 0
        for sheet in self.sheets:
            for u in sheet:
                p_data = self.layer_cache.get_project_layers(u.project)
                variants = [
                    (f"Unit_{u.unit_id}_FrontSide.svg", "front", False),
                    (f"Unit_{u.unit_id}_FrontSide_Mirrored.svg", "front", True),
                    (f"Unit_{u.unit_id}_BackSide.svg", "back", False),
                    (f"Unit_{u.unit_id}_BackSide_Mirrored.svg", "back", True),
                ]
                for fname, side_mode, mir in variants:
                    ub = UnitSvgBuilder(u, p_data, side=side_mode, mirror_x=mir, y_split=self.y_split)
                    fpath = os.path.join(self.out_svg_dir, fname)
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(ub.build_svg())
                    count += 1
        print(f"  [+] Generated {count} individual unit SVGs (Front Side / Back Side & Mirrored) for per-unit inspection.")

    def _generate_composite_svg(self, sheet_num, units):
        sm_color = units[0].project.solder_mask_color if units else "green"

        # Render BOTH Front Side View AND Y-Axis-Flipped Mirrored Backside View (with upright left-to-right text!)
        variants = [
            (False, "FRONT", f"Sheet{sheet_num:02d}_Overview_Panel_Blueprint.svg"),
            (True, "BACK", f"Sheet{sheet_num:02d}_BackSide_Mirrored_Blueprint.svg"),
        ]
        for is_mirrored, side_lbl, fname in variants:
            guides = generate_left_guides(
                self.sheet_w, self.sheet_h, margin_w=self.left_margin, y_shift=self.y_split,
                enable_dowel_pins=self.enable_dowel_pin_lock, mirrored_x=is_mirrored,
                holders_mgr=self.holders_mgr,
            )
            s_tag = generate_sheet_tag(
                sheet_num, len(self.sheets), len(units), solder_mask_color=sm_color,
                sheet_w=self.sheet_w, left_margin=self.left_margin,
                tag_position=self.sheet_tag_pos, holders_mgr=self.holders_mgr,
                mirrored_x=is_mirrored, side_label=side_lbl,
            )
            svg = SvgVisualizer(self.sheet_w, self.sheet_h, mirrored_x=is_mirrored)
            svg.draw_board()
            svg.draw_holders(self.holders_mgr.holders, y_split=self.y_split)
            svg.draw_y_split(self.y_split)
            svg.draw_polylines(guides["lines"], color="#38bdf8", width=1.0, upright_mirrored=is_mirrored)
            svg.draw_polylines(guides["texts"], color="#7dd3fc", width=0.8, upright_mirrored=is_mirrored)
            svg.draw_circles(guides["pin_holes"], color="#fb7185", radius=1.5, upright_mirrored=is_mirrored)
            svg.draw_polylines(s_tag["border"], color="#d97706", width=1.2, upright_mirrored=is_mirrored)
            svg.draw_polylines(s_tag["text"], color="#fbbf24", width=1.0, upright_mirrored=is_mirrored)
            svg.draw_polylines(s_tag["arrow"], color="#38bdf8", width=1.5, upright_mirrored=is_mirrored)
            for u in units:
                svg.draw_unit(u, self.layer_cache)

            # Overlay 4-point single-face clamp holes (Step0P/0V) & PCB cutting-edge drill points (Step1E)
            pins_4pt = self.sheet_4pt_pins_by_sheet.get(sheet_num)
            if pins_4pt is None:
                pins_4pt = self._compute_single_face_4pt_clamp_pins(units, pin_dia=self.clamp_pin_dia)
            svg.draw_4pt_clamp_pins(pins_4pt, pin_dia=self.clamp_pin_dia)

            edge_dia = float(self.slot_tool_dia or self.cutout_tool_dia or self.breakaway_cfg.milling_tool_dia_mm)
            edge_front, edge_back = self.sheet_edge_drills_by_sheet.get(sheet_num) or ([], [])
            all_edge_pts = list(edge_front) + [(px, py + self.y_split) for (px, py) in edge_back]
            svg.draw_edge_cut_drills(all_edge_pts, dia=edge_dia)

            svg.draw_orientation_banner(sheet_num)
            fpath = os.path.join(self.out_svg_dir, fname)
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(svg.render())
            print(f"  [+] Saved sheet blueprint SVG: {fname}")

    def _compute_single_face_4pt_clamp_pins(
        self, units: List[PlacedUnit], pin_dia: float = 3.0
    ) -> List[Tuple[float, float]]:
        """
        Choose 4 mirror-symmetric physical clamp/dowel pin holes inside a single bed face
        (Y in 0..y_split, X symmetric about sheet_w/2) clear of washer clamps & PCB units.
        Default placement puts pin centers 1.0mm inside the left/right outer sheet edges
        (X = 1.0mm and sheet_w - 1.0mm).
        """
        pin_r = pin_dia / 2.0 + 0.5
        y_top_limit = min(self.y_split, self.bed_travel_y)
        cand_xs = [1.0, 14.5, 13.5, 15.5, 12.0, self.sheet_w / 2.0 - 5.0]
        cand_ys = [(40.0, 126.0), (36.0, 130.0), (45.0, 120.0), (32.0, 134.0)]

        def _point_clear(px: float, py: float) -> bool:
            if px < 0.5 or px > self.sheet_w - 0.5:
                return False
            if py - pin_r < 2.0 or py + pin_r > y_top_limit - 2.0:
                return False
            for check_x in (px, self.sheet_w - px):
                if self.holders_mgr.is_bed_point_blocked(check_x, py, half="front", tool_radius=pin_r):
                    return False
                for u in units:
                    ux0, uy0, ux1, uy1 = u.tab_box.bounds
                    px0, py0, px1, py1 = u.pcb_box.bounds
                    bx0 = min(ux0, px0) - pin_r
                    by0 = min(uy0, py0) - pin_r
                    bx1 = max(ux1, px1) + pin_r
                    by1 = max(uy1, py1) + pin_r
                    if bx0 <= check_x <= bx1 and by0 <= py <= by1:
                        return False
            return True

        for y_lo, y_hi in cand_ys:
            if y_hi >= y_top_limit - 4.0:
                continue
            for x_left in cand_xs:
                x_right = round(self.sheet_w - x_left, 3)
                if x_right <= x_left + 10.0:
                    continue
                if _point_clear(x_left, y_lo) and _point_clear(x_left, y_hi):
                    return [(x_left, y_lo), (x_right, y_lo), (x_right, y_hi), (x_left, y_hi)]

        return [(1.0, 40.0), (self.sheet_w - 1.0, 40.0), (self.sheet_w - 1.0, 126.0), (1.0, 126.0)]

    def _generate_4pt_clamp_setup_files(self, sheet_num: int, units: List[PlacedUnit]):
        """
        Generate two dedicated setup G-code files:
          1) Step0P: Drill 4 symmetric physical clamp/dowel holes in a single face.
          2) Step0V: Move to all 4 positions (covering Correct & Flipped orientations) with
                     spindle OFF and prompt M0 at each point to physically pin & clamp the PCB.
        """
        pin_dia = self.clamp_pin_dia
        pts = self.sheet_4pt_pins_by_sheet.get(sheet_num)
        if not pts:
            pts = self._compute_single_face_4pt_clamp_pins(units, pin_dia=pin_dia)
            self.sheet_4pt_pins_by_sheet[sheet_num] = pts
        labels = [
            ("Correct P1 - Front-Left", "Flipped P2 - Mirror Front-Right"),
            ("Correct P2 - Front-Right", "Flipped P1 - Mirror Front-Left"),
            ("Correct P3 - Rear-Right", "Flipped P4 - Mirror Rear-Left"),
            ("Correct P4 - Rear-Left", "Flipped P3 - Mirror Rear-Right"),
        ]

        # 1. Dedicated 4-Point Initial Clamp Hole Drilling File (Step0P)
        pin_drill_depth = min(self.drill_depth, -2.2)
        b_drill = GcodeBuilder(
            f"Sheet {sheet_num} - Step 0P Initial 4-Point Physical Clamp Hole Drill ({pin_dia:.1f}mm)",
            feed=self.drill_feed, plunge=self.drill_plunge, safe_z=self.drill_safe_z,
            spindle_rpm=self.drill_spindle_rpm, park_x=self.bed_travel_x,
            extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
        )
        b_drill.header([
            f"Step 0P: Drill 4 mirror-symmetric {pin_dia:.1f}mm physical clamp/dowel holes in single face",
            self._tool_header_note("drilling"),
            f"Coordinates (X symmetric about {self.sheet_w / 2.0:.1f}mm): " + ", ".join(f"({x:.2f},{y:.2f})" for x, y in pts),
            "Drills into PCB + spoilboard so flipped side (X -> W - X) aligns to the exact same 4 holes.",
        ])
        b_drill.lines.append(f"(MSG, Install {pin_dia:.1f}mm drill bit, verify Z0 & initial edge hold, then Continue)")
        b_drill.lines.append(f"M0 (Install {pin_dia:.1f}mm drill bit & verify initial edge hold)")
        b_drill.spindle_start()
        for idx, (px, py) in enumerate(pts, 1):
            b_drill.lines.append(f"; --- Clamp Hole {idx}/4 ---")
            b_drill.peck_drill(px, py, depth=pin_drill_depth, step=self.drill_peck)
        b_drill.footer()

        fname_drill = f"Sheet{sheet_num:02d}_Step0P_Drill_4Pt_Clamp_Holes.gcode"
        with open(os.path.join(self.out_gcode_dir, fname_drill), "w", encoding="utf-8") as f:
            f.write(b_drill.get_text())
        self.generated_files.append(os.path.join(self.out_gcode_dir, fname_drill))

        cross_polys = []
        for px, py in pts:
            cross_polys.append([(px - 3.5, py), (px + 3.5, py)])
            cross_polys.append([(px, py - 3.5), (px, py + 3.5)])

        self._record_bed_op(
            sheet_num, units, "Step0P", "Step 0P: Drill 4-Pt Clamp Holes",
            "Pin Clamp Drill", f"{pin_dia:.1f}mm Dowel Drill", pin_dia,
            "top", "front", fname_drill, pin_drill_depth, self.drill_feed, self.drill_spindle_rpm,
            "Mount single-face sheet & drill 4 symmetric clamp holes into spoilboard",
            f"4 holes @ {pin_dia:.1f}mm (single-face symmetric)",
            active_polylines_bed=cross_polys, polyline_color="#14b8a6", polyline_width=1.4,
            pin_holes_bed=pts,
        )

        # 2. Dedicated 4-Point Physical Verify & Clamp Confirmation File (Step0V)
        b_verify = GcodeBuilder(
            f"Sheet {sheet_num} - Step 0V Verify & Clamp 4-Point Alignment (Correct & Flipped Side)",
            feed=300.0, plunge=100.0, spindle_rpm=0, park_x=self.bed_travel_x,
        )
        b_verify.header([
            "Step 0V: Visit all 4 physical clamp points (spindle OFF) with 4 M0 confirmations",
            "Works identically on BOTH Correct (Front) side AND Flipped (Bottom) side (X -> W - X).",
        ])
        b_verify.lines.append("M5 ; Ensure spindle remains OFF")
        b_verify.lines.append("S0 ; Zero spindle speed")
        for idx, ((px, py), (corr_lbl, flip_lbl)) in enumerate(zip(pts, labels), 1):
            b_verify.lines.append(f"; --- Clamp Point {idx}/4: {corr_lbl} | {flip_lbl} ---")
            b_verify.lines.append(f"G53 G0 Z{b_verify.machine_safe_z:.3f} ; Pull Z to 10mm safe height before moving")
            b_verify.lines.append(f"G0 X{px:.3f} Y{py:.3f} ; Move to Clamp Point {idx}/4")
            b_verify.lines.append("G0 Z2.000 ; Lower gently for visual/pin alignment check")
            safe_msg = _sanitize_gcode_comment_text(
                f"Point {idx}/4 [{corr_lbl} / {flip_lbl}] @ X{px:.2f} Y{py:.2f}: Align & clamp PCB, then Continue"
            )
            b_verify.lines.append(f"(MSG, {safe_msg})")
            b_verify.lines.append(f"M0 ({safe_msg})")
        b_verify.footer()

        fname_verify = f"Sheet{sheet_num:02d}_Step0V_Verify_Clamp_4Pt_Pins.gcode"
        with open(os.path.join(self.out_gcode_dir, fname_verify), "w", encoding="utf-8") as f:
            f.write(b_verify.get_text())
        self.generated_files.append(os.path.join(self.out_gcode_dir, fname_verify))

        loop_poly = [pts + [pts[0]]] + cross_polys
        self._record_bed_op(
            sheet_num, units, "Step0V", "Step 0V: Verify & Clamp 4-Pt Pins (Correct + Flipped)",
            "Pin Clamp Align", "Alignment Pin / Bit (Spindle OFF)", pin_dia,
            "top", "front", fname_verify, 2.0, 300.0, 0,
            "Insert pins & clamp PCB at all 4 confirmed positions (works Front & Flipped)",
            "4x M0 confirmations (Correct + Flipped side)",
            active_polylines_bed=loop_poly, polyline_color="#e879f9", polyline_width=1.3,
            polyline_dash="5,3", pin_holes_bed=pts,
        )
        print(f"  [+] Step 0P & 0V: {fname_drill}, {fname_verify} (4 symmetric clamp pts: {pts})")

    def _generate_step0_alignment_guides(self, sheet_num, units):
        self._generate_4pt_clamp_setup_files(sheet_num, units)
        guides = generate_left_guides(
            self.sheet_w, self.sheet_h, margin_w=self.left_margin, y_shift=self.y_split,
            enable_dowel_pins=self.enable_dowel_pin_lock, mirrored_x=False,
            holders_mgr=self.holders_mgr,
        )
        sm_color = units[0].project.solder_mask_color if units else "green"
        s_tag = generate_sheet_tag(
            sheet_num, len(self.sheets), len(units), solder_mask_color=sm_color,
            sheet_w=self.sheet_w, left_margin=self.left_margin,
            tag_position=self.sheet_tag_pos, holders_mgr=self.holders_mgr,
            mirrored_x=False, side_label="FRONT",
        )
        pin_tool_suffix = f" + {self.clamp_pin_dia:.1f}mm Dowel Pin" if self.enable_dowel_pin_lock else ""
        pin_tool_note = (
            f"Tool: {self.iso_tool_label} for Sheet Data/Ref Engraving + {self.clamp_pin_dia:.1f}mm drill for optional dowel pin lock"
            if self.enable_dowel_pin_lock
            else f"Tool: {self.iso_tool_label} ONLY (Dowel Pin Lock DISABLED in manufacture_config.json)"
        )

        if self.sheet_h > self.bed_travel_y:
            raw_front_strokes = guides["front_lines"] + guides["front_texts"] + s_tag["border"] + s_tag["text"] + s_tag["arrow"]
            front_strokes, f_trimmed = self.holders_mgr.clip_polylines_to_bed(raw_front_strokes, half="front", tool_radius=self.iso_tool_dia / 2.0)
            front_pins = [pt for pt in guides["front_pin_holes"] if not self.holders_mgr.is_bed_point_blocked(pt[0], pt[1], half="front", tool_radius=1.5)]
            if f_trimmed:
                print(f"  [HOLDER-SAFE] Step 0A: Clipped {f_trimmed} guide stroke(s) away from bed clamps.")
            b0a = GcodeBuilder(
                f"Sheet {sheet_num} - Step 0A Front Sheet Data, Reference Spots & Tag",
                feed=self.iso_feed_rate, plunge=self.iso_plunge_rate, cut_z=self.iso_cut_depth,
                safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, park_x=self.bed_travel_x,
                extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
            )
            b0a.header([
                "Step 0A: FRONT HALF Sheet Data, Margin Guides, Reference Spots & Front-Corner Sheet Tag",
                f"Bed Travel Y: {self.bed_travel_y:.1f}mm (< Sheet {self.sheet_h:.1f}mm) -> All coordinates <= {self.y_split:.1f}mm",
                pin_tool_note,
            ])
            self._apply_startup_verify(b0a, half="front")
            b0a.spindle_start()
            for stroke in front_strokes:
                b0a.engrave_polyline(stroke)
            if self.enable_dowel_pin_lock:
                for (px, py) in front_pins:
                    b0a.peck_drill(px, py, depth=self.drill_depth, step=self.drill_peck)
            b0a.footer()

            fname_0a = f"Sheet{sheet_num:02d}_Step0A_Front_Alignment_Guides.gcode"
            fpath_0a = os.path.join(self.out_gcode_dir, fname_0a)
            with open(fpath_0a, "w", encoding="utf-8") as f:
                f.write(b0a.get_text())
            self.generated_files.append(fpath_0a)

            self._record_bed_op(
                sheet_num, units, "Step0A", "Step 0A: Sheet Data & Ref Marks",
                "Alignment Guides", f"{self.iso_tool_label}{pin_tool_suffix}", self.iso_tool_dia,
                "top", "front", fname_0a, self.iso_cut_depth, self.iso_feed_rate, self.iso_spindle_rpm,
                "Mount A4 sheet Top-Side Up at G54 (0,0) FRONT HALF",
                f"{len(front_strokes)} strokes, {len(front_pins)} pins",
                active_polylines_bed=front_strokes, polyline_color="#38bdf8", polyline_width=1.2,
                pin_holes_bed=front_pins if self.enable_dowel_pin_lock else [],
            )

            raw_back_strokes = [
                [(p[0], p[1] - self.y_split) for p in stroke]
                for stroke in (guides["back_lines"] + guides["back_texts"])
            ]
            back_strokes, b_trimmed = self.holders_mgr.clip_polylines_to_bed(raw_back_strokes, half="back", tool_radius=self.iso_tool_dia / 2.0)
            if b_trimmed:
                print(f"  [HOLDER-SAFE] Step 0B: Clipped {b_trimmed} guide stroke(s) away from bed clamps.")
            raw_back_pins = [(px, py - self.y_split) for (px, py) in guides["back_pin_holes"]] if self.enable_dowel_pin_lock else []
            back_pins_bed = [pt for pt in raw_back_pins if not self.holders_mgr.is_bed_point_blocked(pt[0], pt[1], half="back", tool_radius=1.5)]

            b0b = GcodeBuilder(
                f"Sheet {sheet_num} - Step 0B Back Alignment Guides & Reference Marks",
                feed=self.iso_feed_rate, plunge=self.iso_plunge_rate, cut_z=self.iso_cut_depth,
                safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, park_x=self.bed_travel_x,
                extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
            )
            b0b.header([
                "Step 0B: BACK HALF Margin Guides & Reference Marks",
                f"*** ACTION: Slide sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***",
                pin_tool_note,
            ])
            self._apply_startup_verify(b0b, half="back")
            b0b.spindle_start()
            for stroke in back_strokes:
                b0b.engrave_polyline(stroke)
            for (px, py) in back_pins_bed:
                b0b.peck_drill(px, py, depth=self.drill_depth, step=self.drill_peck)
            b0b.footer()

            fname_0b = f"Sheet{sheet_num:02d}_Step0B_Back_Alignment_Guides.gcode"
            fpath_0b = os.path.join(self.out_gcode_dir, fname_0b)
            with open(fpath_0b, "w", encoding="utf-8") as f:
                f.write(b0b.get_text())
            self.generated_files.append(fpath_0b)

            self._record_bed_op(
                sheet_num, units, "Step0B", "Step 0B: Back Alignment Guides",
                "Alignment Guides", f"{self.iso_tool_label}{pin_tool_suffix}", self.iso_tool_dia,
                "top", "back", fname_0b, self.iso_cut_depth, self.iso_feed_rate, self.iso_spindle_rpm,
                f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF",
                f"{len(back_strokes)} strokes, {len(back_pins_bed)} pins",
                active_polylines_bed=back_strokes, polyline_color="#38bdf8", polyline_width=1.2,
                pin_holes_bed=back_pins_bed,
            )
            print(f"  [+] Step 0A & 0B: {fname_0a}, {fname_0b} (Dowel Pin Lock: {'ENABLED' if self.enable_dowel_pin_lock else 'DISABLED'})")
        else:
            raw_strokes = guides["lines"] + guides["texts"] + s_tag["border"] + s_tag["text"] + s_tag["arrow"]
            all_strokes, trimmed_c = self.holders_mgr.clip_polylines_to_bed(raw_strokes, half="front", tool_radius=self.iso_tool_dia / 2.0)
            all_pins = [pt for pt in guides["pin_holes"] if not self.holders_mgr.is_bed_point_blocked(pt[0], pt[1], half="front", tool_radius=1.5)]
            builder = GcodeBuilder(
                f"Sheet {sheet_num} - Step 0 Sheet Data, Guides & Tag",
                feed=self.iso_feed_rate, plunge=self.iso_plunge_rate, cut_z=self.iso_cut_depth,
                safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, park_x=self.bed_travel_x,
                extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
            )
            builder.header(["Step 0: Margin Guides, Reference Spots & Front-Corner Sheet Tag", pin_tool_note])
            self._apply_startup_verify(builder, half="front")
            builder.spindle_start()
            for stroke in all_strokes:
                builder.engrave_polyline(stroke)
            if self.enable_dowel_pin_lock:
                for (px, py) in all_pins:
                    builder.peck_drill(px, py, depth=self.drill_depth, step=self.drill_peck)
            builder.footer()
            fname = f"Sheet{sheet_num:02d}_Step0_Left_Alignment_Guides.gcode"
            fpath = os.path.join(self.out_gcode_dir, fname)
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(builder.get_text())
            self.generated_files.append(fpath)

            self._record_bed_op(
                sheet_num, units, "Step0", "Step 0: Sheet Data & Guides",
                "Alignment Guides", f"{self.iso_tool_label}{pin_tool_suffix}", self.iso_tool_dia,
                "top", "front", fname, self.iso_cut_depth, self.iso_feed_rate, self.iso_spindle_rpm,
                "Full sheet fits bed travel without Y-shift",
                f"{len(all_strokes)} strokes, {len(guides['pin_holes'])} pins",
                active_polylines_bed=all_strokes, polyline_color="#38bdf8", polyline_width=1.2,
                pin_holes_bed=guides["pin_holes"] if self.enable_dowel_pin_lock else [],
            )
            print(f"  [+] Step 0: {fname} (Dowel Pin Lock: {'ENABLED' if self.enable_dowel_pin_lock else 'DISABLED'})")

    def _generate_step1_drilling(self, sheet_num, units):
        """
        Generate Step 1 multi-diameter drilling G-code and CNC Bed views.
        Scheduling Rule:
        - Start Drilling at FRONT HALF before BACK HALF for the first drill size.
        - For subsequent different drill sizes (same drilling work with same tool type),
          if the sheet is already resting at BACK HALF from the previous drill size,
          START FROM THE BACK HALF (avoiding redundant unclamp/Y-shift back to Front!).
        """
        tool_drills_front: Dict[float, List[Tuple[float, float]]] = {}
        tool_drills_back: Dict[float, List[Tuple[float, float]]] = {}
        mb_dia = self.breakaway_cfg.mouse_bite_drill_dia_mm

        for u in units:
            u_data = self.layer_cache.get_project_layers(u.project)
            for dia, pts in u_data.get("drills", {}).items():
                for (hx, hy) in pts:
                    sx, sy = u.to_sheet_coords(hx, hy)
                    if sy <= self.y_split:
                        tool_drills_front.setdefault(dia, []).append((sx, sy))
                    else:
                        tool_drills_back.setdefault(dia, []).append((sx, sy - self.y_split))

            for (bx, by) in u.mouse_bites:
                if by <= self.y_split:
                    tool_drills_front.setdefault(mb_dia, []).append((bx, by))
                else:
                    tool_drills_back.setdefault(mb_dia, []).append((bx, by - self.y_split))

        # Add 2 alignment drill points on both Left & Right sides (Front & Back)
        align_guides = generate_left_guides(
            self.sheet_w, self.sheet_h, margin_w=self.left_margin, y_shift=self.y_split,
            enable_dowel_pins=self.enable_dowel_pin_lock, mirrored_x=False,
        )
        align_dia = float(align_guides.get("pin_dia", 1.0) or 1.0)
        for (ax, ay) in align_guides.get("front_pin_holes", []):
            tool_drills_front.setdefault(align_dia, []).append((ax, ay))
        for (ax, ay) in align_guides.get("back_pin_holes", []):
            tool_drills_back.setdefault(align_dia, []).append((ax, ay - self.y_split))

        all_tools = sorted(list(set(list(tool_drills_front.keys()) + list(tool_drills_back.keys()))))
        all_front_flat = [pt for d_pts in tool_drills_front.values() for pt in d_pts]
        all_back_flat = [pt for d_pts in tool_drills_back.values() for pt in d_pts]

        current_half = "front"  # First drill diameter always starts Front -> Back
        drill_seq = 0
        back_starts_count = 0

        for idx_tool, dia in enumerate(all_tools):
            f_pts = sort_points_nearest_neighbor(tool_drills_front.get(dia, []))
            b_pts = sort_points_nearest_neighbor(tool_drills_back.get(dia, []))

            # If already clamped on Back Half from previous drill tool & new drill size has Back holes:
            # start from Back Half (same drilling work, different size bit!)
            if idx_tool > 0 and current_half == "back" and b_pts:
                halves_order = ["back", "front"]
                started_from_back_for_tool = True
                back_starts_count += 1
            else:
                halves_order = ["front", "back"]
                started_from_back_for_tool = False

            for h_pos_idx, half in enumerate(halves_order):
                raw_pts = f_pts if half == "front" else b_pts
                pts = [
                    pt for pt in raw_pts
                    if not self.holders_mgr.is_bed_point_blocked(pt[0], pt[1], half=half, tool_radius=dia / 2.0)
                ]
                if len(pts) < len(raw_pts):
                    print(f"  [HOLDER-SAFE] Step 1 ({dia:.2f}mm, {half}): Skipped {len(raw_pts) - len(pts)} drill(s) inside bed clamp keep-out.")
                if not pts:
                    continue

                drill_seq += 1
                is_serpentine_back_first = (h_pos_idx == 0 and started_from_back_for_tool and half == "back")
                half_cap = "Front" if half == "front" else "Back"

                if idx_tool == 0 and h_pos_idx == 0:
                    shift_action = "Set sheet Top-Side Up at FRONT HALF (Y=0 datum)"
                elif half == current_half:
                    shift_action = f"Stay at {half.upper()} HALF & change drill to {dia:.2f}mm (Serpentine: same work, no Y-shift needed!)"
                elif half == "back":
                    shift_action = f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF"
                else:
                    shift_action = f"Slide sheet +{self.y_split:.1f}mm back along Y-axis ONLY -> FRONT HALF"

                dp = self._match_drill_profile(dia)
                b_drl = GcodeBuilder(
                    f"Sheet {sheet_num} - Step 1.{drill_seq:02d} {half_cap} Top Drills {dia:.2f}mm",
                    feed=dp["feed"], plunge=dp["plunge"], safe_z=dp["safe_z"],
                    spindle_rpm=dp["rpm"], park_x=self.bed_travel_x,
                    extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
                )
                b_drl.header([
                    f"Step 1 (Seq #{drill_seq:02d}): {half.upper()} HALF Top Drilling - Hole: {dia:.2f}mm -> Bit: {dp['name']}",
                    self._tool_header_note("drilling", matched=dp),
                    f"Breakaway Mode: {self.breakaway_cfg.label}",
                    f"Y-Shift Action: {shift_action}",
                    f"Hole Count: {len(pts)} | Cycle: Peck drilling ({dp['peck']:.2f}mm step -> {dp['depth']:.2f}mm | F{dp['feed']:.0f}/P{dp['plunge']:.0f} S{dp['rpm']})"
                ])
                self._apply_startup_verify(b_drl, half=half)
                b_drl.spindle_start()
                for (x, y) in pts:
                    b_drl.peck_drill(x, y, depth=dp["depth"], step=dp["peck"])
                b_drl.footer()

                fname = f"Sheet{sheet_num:02d}_Step1_{drill_seq:02d}_{half_cap}_Top_Drills_{dia:.2f}mm.gcode"
                fpath = os.path.join(self.out_gcode_dir, fname)
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(b_drl.get_text())
                self.generated_files.append(fpath)

                bg_pts = all_front_flat if half == "front" else all_back_flat
                self._record_bed_op(
                    sheet_num, units, f"Step1_{drill_seq:02d}",
                    f"Step 1 Drilling ({dia:.2f}mm)",
                    "CNC Drilling", f"{dp['name']}", dp["tool_dia_mm"],
                    "top", half, fname, dp["depth"], dp["feed"], dp["rpm"],
                    shift_action, f"{len(pts)} holes @ {dia:.2f}mm (Bit: {dp['tool_dia_mm']:g}mm)",
                    started_back_same_tool=is_serpentine_back_first,
                    active_drill_dia=dia,
                    active_drill_pts_bed=pts,
                    inactive_drill_pts_bed=bg_pts,
                )
                current_half = half

        print(f"  [+] Step 1: Generated {drill_seq} sequential drill files across {len(all_tools)} diameters "
              f"({back_starts_count} serpentine Back-first tool changes).")
        self._generate_edge_cut_drill_files(sheet_num, units)

    def _collect_pcb_cutting_edge_drill_points(
        self, units: List[PlacedUnit], edge_dia: float = 1.0
    ) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
        """
        Compute 1.0mm plunge/relief/alignment drill points along the open cutting edges
        of every circuit board on the sheet (staying strictly on cutout lines, clear of
        retention tabs, board interiors, and washer clamps).
        """
        perim_segs = _deduplicate_and_tab_perimeter_edges(units, 0.0, bridge_tab_len=3.0)
        slot_segs = [sl["pts"] for u in units for sl in u.milling_slot_segs]
        all_cut_segs = perim_segs + slot_segs

        corner_pts: List[Tuple[float, float]] = []
        for u in units:
            for box in (u.pcb_box, u.tab_box):
                x0, y0, x1, y1 = box.bounds
                corner_pts.extend([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])

        def _is_corner(px: float, py: float) -> bool:
            return any(math.hypot(px - cx, py - cy) < 0.25 for cx, cy in corner_pts)

        def _inside_any_pcb(px: float, py: float) -> bool:
            for u in units:
                bx0, by0, bx1, by1 = u.pcb_box.bounds
                if (bx0 + 0.15) < px < (bx1 - 0.15) and (by0 + 0.15) < py < (by1 - 0.15):
                    return True
            return False

        raw_front: List[Tuple[float, float]] = []
        raw_back: List[Tuple[float, float]] = []
        for seg in all_cut_segs:
            f_segs, b_segs = _split_polyline_by_y(seg, self.y_split)
            for half_name, half_segs, dst in (("front", f_segs, raw_front), ("back", b_segs, raw_back)):
                for s in half_segs:
                    if len(s) < 2:
                        continue
                    x0, y0 = s[0]
                    x1, y1 = s[-1]
                    if half_name == "back":
                        y0_sheet, y1_sheet = y0 + self.y_split, y1 + self.y_split
                    else:
                        y0_sheet, y1_sheet = y0, y1
                    L = math.hypot(x1 - x0, y1 - y0)
                    if L < 2.5:
                        continue
                    ux, uy = (x1 - x0) / L, (y1 - y0) / L
                    t_start = 0.0 if _is_corner(x0, y0_sheet) else min(0.7, 0.2 * L)
                    t_end = L if _is_corner(x1, y1_sheet) else max(t_start + 0.5, L - min(0.7, 0.2 * L))
                    n_div = max(1, int(round((t_end - t_start) / 32.0)))
                    for k in range(n_div + 1):
                        t = t_start + (t_end - t_start) * (k / n_div)
                        px, py = round(x0 + ux * t, 3), round(y0 + uy * t, 3)
                        py_sheet = py + (self.y_split if half_name == "back" else 0.0)
                        if _inside_any_pcb(px, py_sheet):
                            continue
                        dst.append((px, py))

        def _dedup_filter(pts: List[Tuple[float, float]], half_name: str) -> List[Tuple[float, float]]:
            kept: List[Tuple[float, float]] = []
            for px, py in pts:
                if self.holders_mgr.is_bed_point_blocked(px, py, half=half_name, tool_radius=edge_dia / 2.0):
                    continue
                if any(math.hypot(px - kx, py - ky) < 2.0 for kx, ky in kept):
                    continue
                kept.append((px, py))
            return sort_points_nearest_neighbor(kept)

        return _dedup_filter(raw_front, "front"), _dedup_filter(raw_back, "back")

    def _generate_edge_cut_drill_files(self, sheet_num: int, units: List[PlacedUnit]):
        """Generate dedicated G-code file(s) for drilling entry/alignment points on each board's cutting edges."""
        edge_dia = float(self.slot_tool_dia or self.cutout_tool_dia or self.breakaway_cfg.milling_tool_dia_mm)
        cached_edge = self.sheet_edge_drills_by_sheet.get(sheet_num)
        if cached_edge is not None:
            front_pts, back_pts = cached_edge
        else:
            front_pts, back_pts = self._collect_pcb_cutting_edge_drill_points(units, edge_dia=edge_dia)
        for half_name, pts in (("front", front_pts), ("back", back_pts)):
            if not pts:
                continue
            half_cap = "Front" if half_name == "front" else "Back"
            dp = self._match_drill_profile(edge_dia)
            b_edge = GcodeBuilder(
                f"Sheet {sheet_num} - Step 1E {half_cap} PCB Cutting-Edge Drill Points ({edge_dia:.2f}mm)",
                feed=dp["feed"], plunge=dp["plunge"], safe_z=dp["safe_z"],
                spindle_rpm=dp["rpm"], park_x=self.bed_travel_x,
                extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
            )
            shift_txt = (
                "Mount sheet Top-Side Up at FRONT HALF (Y=0 datum)"
                if half_name == "front"
                else f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF"
            )
            b_edge.header([
                f"Step 1E: Drill {len(pts)} cutting-edge points across all {len(units)} circuit boards ({edge_dia:.2f}mm -> Bit: {dp['name']})",
                self._tool_header_note("drilling", matched=dp),
                "Placed on open cutout lines / corners (keeps retention tabs & PCB copper untouched).",
                f"Action: {shift_txt}",
            ])
            self._apply_startup_verify(b_edge, half=half_name)
            b_edge.spindle_start()
            for (x, y) in pts:
                b_edge.peck_drill(x, y, depth=dp["depth"], step=dp["peck"])
            b_edge.footer()

            fname = f"Sheet{sheet_num:02d}_Step1E_{half_cap}_Edge_Cut_Drills_{edge_dia:.2f}mm.gcode"
            fpath = os.path.join(self.out_gcode_dir, fname)
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(b_edge.get_text())
            self.generated_files.append(fpath)

            self._record_bed_op(
                sheet_num, units, "Step1E",
                f"Step 1E: PCB Cutting-Edge Drills ({edge_dia:.2f}mm)",
                "Edge Cut Drills", f"{dp['name']}", dp["tool_dia_mm"],
                "top", half_name, fname, dp["depth"], dp["feed"], dp["rpm"],
                shift_txt, f"{len(pts)} edge points @ {edge_dia:.2f}mm",
                polyline_color="#f97316",
                active_drill_dia=edge_dia,
                active_drill_pts_bed=pts,
            )
            print(f"  [+] Step 1E ({half_name}): Generated {fname} ({len(pts)} cutting-edge drill points across PCBs).")

    def _generate_step2_vias_guide(self, sheet_num):
        content = (
            f"; === Sheet {sheet_num:02d} - Step 2: Chemical Through-Hole Via Metallization ===\n"
            "; This step is performed off-CNC via wet chemical process after Step 1 drilling.\n"
            "; Process sequence:\n"
            ";   1. Ultrasonic clean & acid desmear\n"
            ";   2. Conductive carbon-black / palladium catalyst activation\n"
            ";   3. Micro-etch bare copper surface\n"
            ";   4. Acid copper electroplating bath (CuSO4 + H2SO4 @ 1.5A/dm² for 45 min = 25µm Cu barrel)\n"
            ";   5. DI water rinse and oven dry at 80°C\n"
            "G21 ; Metric units\n"
            "G90 ; Absolute positioning\n"
            "(MSG, Off-CNC Chemical Vias complete. Ready for Step 3 Top Isolation)\n"
            "M0 (Pause: Verify via plating before proceeding to copper isolation)\n"
            "M2 ; End of program\n"
        )
        fname = f"Sheet{sheet_num:02d}_Step2_Chemical_Vias_Guide.gcode"
        fpath = os.path.join(self.out_gcode_dir, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(content)
        self.generated_files.append(fpath)
        print("  [+] Step 2: Via Chemical Process Guide written as G-code.")

    def _route_polylines_by_half(self, polylines: List[List[Tuple[float, float]]],
                                 front_list: List[List[Tuple[float, float]]],
                                 back_list: List[List[Tuple[float, float]]]):
        for poly in polylines:
            f_segs, b_segs = _split_polyline_by_y(poly, self.y_split)
            front_list.extend(f_segs)
            back_list.extend(b_segs)

    def _emit_polyline_job(
        self,
        sheet_num: int,
        units: List[PlacedUnit],
        polylines: List[List[Tuple[float, float]]],
        step_code: str,
        step_title: str,
        work_type: str,
        tool_name: str,
        tool_dia_mm: float,
        board_side: str,
        bed_half: str,
        fname: str,
        gcode_title: str,
        header_lines: List[str],
        shift_action: str,
        cut_z: float = -0.04,
        feed: float = 300.0,
        spindle_rpm: int = 10000,
        polyline_color: str = "#fbbf24",
        polyline_width: float = 1.0,
        polyline_dash: str = "",
        m0_pause: bool = False,
        plunge: Optional[float] = None,
        safe_z: Optional[float] = None,
    ):
        """Write one G-code polyline job and record its corresponding CNC Bed SVG preview."""
        if not polylines:
            return
        safe_polylines, trimmed = self.holders_mgr.clip_polylines_to_bed(
            polylines, half=bed_half, tool_radius=tool_dia_mm / 2.0
        )
        if trimmed:
            print(f"  [HOLDER-SAFE] {step_code} ({bed_half}): Clipped {trimmed} toolpath(s) away from bed clamps.")
        if not safe_polylines:
            return
        gb = GcodeBuilder(
            gcode_title, feed=feed,
            plunge=plunge if plunge is not None else self.iso_plunge_rate,
            cut_z=cut_z,
            safe_z=safe_z if safe_z is not None else self.iso_safe_z,
            spindle_rpm=spindle_rpm,
            park_x=self.bed_travel_x,
            extra_header=self.plan_header_lines,
            extra_footer=self.plan_footer_lines,
        )
        gb.header(header_lines)
        self._apply_startup_verify(gb, half=bed_half)
        if m0_pause:
            gb.lines.append("M0 ; Operator pause for Z-probe verification")
        gb.spindle_start()
        for poly in safe_polylines:
            gb.engrave_polyline(poly)
        gb.footer()
        fpath = os.path.join(self.out_gcode_dir, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(gb.get_text())
        self.generated_files.append(fpath)

        self._record_bed_op(
            sheet_num, units, step_code, step_title, work_type, tool_name, tool_dia_mm,
            board_side, bed_half, fname, cut_z, feed, spindle_rpm, shift_action,
            f"{len(safe_polylines)} toolpaths",
            active_polylines_bed=safe_polylines, polyline_color=polyline_color,
            polyline_width=polyline_width, polyline_dash=polyline_dash,
        )

    def _generate_copper_side_jobs(
        self,
        sheet_num: int,
        units: List[PlacedUnit],
        step_num: int,
        layer_key: str,
        side_cap: str,
        board_side: str,
        mirror_x: bool,
        fine_color: str,
        bulk_color: str,
    ):
        """Generate V-bit isolation/crevice clearing and optional flat-endmill bulk clearing jobs."""
        fine_front: List[List[Tuple[float, float]]] = []
        fine_back: List[List[Tuple[float, float]]] = []
        bulk_front: List[List[Tuple[float, float]]] = []
        bulk_back: List[List[Tuple[float, float]]] = []

        def _transform_poly(u: Optional[PlacedUnit], poly: List[Tuple[float, float]]):
            pts = [u.to_sheet_coords(p[0], p[1]) for p in poly] if u else poly
            return [(self.sheet_w - pt[0], pt[1]) for pt in pts] if mirror_x else pts

        if self.engrave_edge:
            cut_lines = _collect_pcb_cut_lines(units, self.layer_cache)
            self._route_polylines_by_half([_transform_poly(None, seg) for seg in cut_lines], fine_front, fine_back)

        for u in units:
            if (not mirror_x) or u.engrave_both_sides:
                self._route_polylines_by_half(
                    [_transform_poly(None, s) for s in (u.arrow_lines + u.id_text_lines)],
                    fine_front, fine_back,
                )
            clearing = self.layer_cache.get_clearing_toolpaths(
                u.project,
                layer_key,
                tool_dia=self.iso_tool_dia,
                passes=self.iso_passes,
                stepover=self.iso_stepover,
                clear_copper=self.clear_copper,
                clear_tool_dia=self.clear_tool_dia,
                clear_stepover=self.clear_stepover,
                inside_only=False,
            )
            if clearing["fine_loops"]:
                self._route_polylines_by_half(
                    [_transform_poly(u, poly) for poly in clearing["fine_loops"]],
                    fine_front, fine_back,
                )
            if clearing["bulk_loops"]:
                self._route_polylines_by_half(
                    [_transform_poly(u, poly) for poly in clearing["bulk_loops"]],
                    bulk_front, bulk_back,
                )

        flip_note = ["Board Orientation: FLIPPED horizontally along Y-axis"] if mirror_x else []
        front_mount = (
            "FLIP board horizontally along Y-axis (Left <-> Right) -> FRONT HALF"
            if mirror_x else
            "Mount sheet Top-Side Up at G54 (0,0) FRONT HALF"
        )
        back_shift = (
            f"Slide flipped sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF"
            if mirror_x else
            f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF"
        )
        fine_title_suffix = f"{side_cap} Copper {'Iso + Crevice Clear' if self.clear_copper else 'Isolation'}"
        fine_tool_lbl = self.iso_tool_label

        self._emit_polyline_job(
            sheet_num, units, fine_front, f"Step{step_num}A", f"Step {step_num}A: {fine_title_suffix}",
            f"{side_cap} Isolation", fine_tool_lbl, self.iso_tool_dia, board_side, "front",
            f"Sheet{sheet_num:02d}_Step{step_num}A_Front_{side_cap}_Copper_Isolation.gcode",
            f"Sheet {sheet_num} - Step {step_num}A Front {fine_title_suffix}",
            [f"Step {step_num}A: FRONT HALF {fine_title_suffix}", *flip_note, self._tool_header_note("isolation"), f"Tool: {fine_tool_lbl}"],
            front_mount,
            cut_z=self.iso_cut_depth, feed=self.iso_feed_rate, spindle_rpm=self.iso_spindle_rpm,
            plunge=self.iso_plunge_rate, safe_z=self.iso_safe_z,
            polyline_color=fine_color, polyline_width=0.9,
        )
        self._emit_polyline_job(
            sheet_num, units, fine_back, f"Step{step_num}B", f"Step {step_num}B: {fine_title_suffix}",
            f"{side_cap} Isolation", fine_tool_lbl, self.iso_tool_dia, board_side, "back",
            f"Sheet{sheet_num:02d}_Step{step_num}B_Back_{side_cap}_Copper_Isolation.gcode",
            f"Sheet {sheet_num} - Step {step_num}B Back {fine_title_suffix}",
            [f"Step {step_num}B: BACK HALF {fine_title_suffix}", *flip_note, self._tool_header_note("isolation"),
             f"*** ACTION: Slide {'flipped ' if mirror_x else ''}sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
            back_shift,
            cut_z=self.iso_cut_depth, feed=self.iso_feed_rate, spindle_rpm=self.iso_spindle_rpm,
            plunge=self.iso_plunge_rate, safe_z=self.iso_safe_z,
            polyline_color=fine_color, polyline_width=0.9,
        )

        if bulk_front or bulk_back:
            bulk_tool_lbl = self.clear_tool_label
            bulk_w_px = round(max(1.2, self.clear_tool_dia * 2.2), 2)
            bulk_front_act = (
                f"{'Keep FLIPPED board' if mirror_x else 'Keep sheet'} at FRONT HALF, mount {bulk_tool_lbl} & re-zero Z (M0)"
            )
            self._emit_polyline_job(
                sheet_num, units, bulk_front, f"Step{step_num}C", f"Step {step_num}C: {side_cap} Bulk Clear",
                f"{side_cap} Bulk Clear", bulk_tool_lbl, self.clear_tool_dia, board_side, "front",
                f"Sheet{sheet_num:02d}_Step{step_num}C_Front_{side_cap}_Copper_BulkClear.gcode",
                f"Sheet {sheet_num} - Step {step_num}C Front {side_cap} Copper Bulk Clear",
                [f"Step {step_num}C: FRONT HALF {side_cap} Copper Open-Area Clearing", *flip_note,
                 self._tool_header_note("clearing"), f"Tool: {bulk_tool_lbl}", "M0 (PAUSE: Change bit & re-zero Z0 on copper surface)"],
                bulk_front_act,
                cut_z=self.clear_cut_depth, feed=self.clear_feed_rate, spindle_rpm=self.clear_spindle_rpm,
                plunge=self.clear_plunge_rate, safe_z=self.clear_safe_z,
                polyline_color=bulk_color, polyline_width=bulk_w_px, m0_pause=True,
            )
            self._emit_polyline_job(
                sheet_num, units, bulk_back, f"Step{step_num}D", f"Step {step_num}D: {side_cap} Bulk Clear",
                f"{side_cap} Bulk Clear", bulk_tool_lbl, self.clear_tool_dia, board_side, "back",
                f"Sheet{sheet_num:02d}_Step{step_num}D_Back_{side_cap}_Copper_BulkClear.gcode",
                f"Sheet {sheet_num} - Step {step_num}D Back {side_cap} Copper Bulk Clear",
                [f"Step {step_num}D: BACK HALF {side_cap} Copper Open-Area Clearing", *flip_note,
                 self._tool_header_note("clearing"), f"Tool: {bulk_tool_lbl}",
                 f"*** ACTION: Slide {'flipped ' if mirror_x else ''}sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
                back_shift,
                cut_z=self.clear_cut_depth, feed=self.clear_feed_rate, spindle_rpm=self.clear_spindle_rpm,
                plunge=self.clear_plunge_rate, safe_z=self.clear_safe_z,
                polyline_color=bulk_color, polyline_width=bulk_w_px, m0_pause=(not bool(bulk_front)),
            )

    def _generate_step3_top_isolation(self, sheet_num, units):
        self._generate_copper_side_jobs(
            sheet_num, units, step_num=3, layer_key="copper_top",
            side_cap="Top", board_side="top", mirror_x=False,
            fine_color="#fbbf24", bulk_color="#c084fc",
        )
        print("  [+] Step 3: Top isolation & full copper clearing generated.")

    def _generate_step4_bottom_isolation(self, sheet_num, units):
        self._generate_copper_side_jobs(
            sheet_num, units, step_num=4, layer_key="copper_bottom",
            side_cap="Bottom", board_side="bottom", mirror_x=True,
            fine_color="#fb923c", bulk_color="#e879f9",
        )
        print("  [+] Step 4: Bottom isolation & full copper clearing generated.")

    def _generate_step5_solder_mask(self, sheet_num, units):
        front_top_pads: List[List[Tuple[float, float]]] = []
        back_top_pads: List[List[Tuple[float, float]]] = []
        front_bot_pads: List[List[Tuple[float, float]]] = []
        back_bot_pads: List[List[Tuple[float, float]]] = []

        cut_lines = _collect_pcb_cut_lines(units, self.layer_cache)
        mirrored_cut_lines = [[(self.sheet_w - pt[0], pt[1]) for pt in seg] for seg in cut_lines]
        self._route_polylines_by_half(cut_lines, front_top_pads, back_top_pads)
        self._route_polylines_by_half(mirrored_cut_lines, front_bot_pads, back_bot_pads)

        for u in units:
            t_paths = self.layer_cache.get_toolpaths(
                u.project, "mask_top", tool_dia=self.mask_tool_dia, passes=1, clear_copper=True, inside_only=True
            )
            if t_paths:
                shifted = [[u.to_sheet_coords(p[0], p[1]) for p in poly] for poly in t_paths]
                self._route_polylines_by_half(shifted, front_top_pads, back_top_pads)

            b_paths = self.layer_cache.get_toolpaths(
                u.project, "mask_bottom", tool_dia=self.mask_tool_dia, passes=1, clear_copper=True, inside_only=True
            )
            if b_paths:
                shifted = [
                    [(self.sheet_w - pt[0], pt[1]) for pt in [u.to_sheet_coords(p[0], p[1]) for p in poly]]
                    for poly in b_paths
                ]
                self._route_polylines_by_half(shifted, front_bot_pads, back_bot_pads)

        mask_jobs = [
            (front_top_pads, "Step5A", "Step 5A: Top Mask Clear", "top", "front",
             f"Sheet{sheet_num:02d}_Step5A_Front_Top_Mask_Clear.gcode",
             "Mount sheet Top-Side Up at FRONT HALF & re-zero Z on cured mask (M0)",
             ["Step 5A: FRONT HALF Top Solder Mask Pad Clearing", "M0 (PAUSE: Verify Z0 touch-off on cured solder mask film)"]),
            (back_top_pads, "Step5B", "Step 5B: Top Mask Clear", "top", "back",
             f"Sheet{sheet_num:02d}_Step5B_Back_Top_Mask_Clear.gcode",
             f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF (Top Mask)",
             ["Step 5B: BACK HALF Top Solder Mask Pad Clearing",
              f"*** ACTION: Slide sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***",
              "M0 (PAUSE: Verify Z0 touch-off on cured solder mask film)"]),
            (front_bot_pads, "Step5C", "Step 5C: Bottom Mask Clear", "bottom", "front",
             f"Sheet{sheet_num:02d}_Step5C_Front_Bottom_Mask_Clear.gcode",
             "FLIP board horizontally along Y-axis -> FRONT HALF & re-zero Z on bottom mask (M0)",
             ["Step 5C: FRONT HALF Bottom Solder Mask Pad Clearing",
              "Board Orientation: FLIPPED horizontally along Y-axis.",
              "M0 (PAUSE: Verify Z0 touch-off on cured bottom solder mask)"]),
            (back_bot_pads, "Step5D", "Step 5D: Bottom Mask Clear", "bottom", "back",
             f"Sheet{sheet_num:02d}_Step5D_Back_Bottom_Mask_Clear.gcode",
             f"Slide flipped sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF (Bottom Mask)",
             ["Step 5D: BACK HALF Bottom Solder Mask Pad Clearing",
              f"*** ACTION: Slide flipped sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***",
              "M0 (PAUSE: Verify Z0 touch-off on cured bottom solder mask)"]),
        ]
        for pads, scode, stitle, bside, bhalf, fname, sact, hdr in mask_jobs:
            self._emit_polyline_job(
                sheet_num, units, pads, scode, stitle, "Solder Mask Clear",
                self.mask_tool_label, self.mask_tool_dia, bside, bhalf, fname,
                f"Sheet {sheet_num} - {stitle}", [self._tool_header_note("mask_clear"), *hdr], sact,
                cut_z=self.mask_cut_depth, feed=self.mask_feed_rate, spindle_rpm=self.mask_spindle_rpm,
                plunge=self.mask_plunge_rate, safe_z=self.mask_safe_z,
                polyline_color="#34d399", polyline_width=1.0, m0_pause=True,
            )
        print("  [+] Step 5: Solder mask pad clearing generated (Top & Bottom, Front & Back).")

    def _generate_step6_silkscreen(self, sheet_num, units):
        printer_cfg = self.cfg.get("inkjet_printer", {}) or {}
        dpi = int(printer_cfg.get("dpi", 600))
        uv_power = int(printer_cfg.get("uv_led_power_pct", 85))

        def _extract_silk_polys(geom, unit, mirrored_x: bool = False):
            if geom is None or geom.is_empty:
                return []
            polys = []
            geoms = geom.geoms if hasattr(geom, "geoms") else [geom]
            for g in geoms:
                if g.geom_type == "Polygon":
                    pts = [unit.to_sheet_coords(px, py) for (px, py) in g.exterior.coords]
                    if mirrored_x:
                        pts = [(self.sheet_w - p[0], p[1]) for p in pts]
                    polys.append(pts)
                elif g.geom_type == "LineString":
                    pts = [unit.to_sheet_coords(px, py) for (px, py) in g.coords]
                    if mirrored_x:
                        pts = [(self.sheet_w - p[0], p[1]) for p in pts]
                    polys.append(pts)
            return polys

        jobs = [
            ("Step6A", "Step 6A: Top Silkscreen (Front)", "top", "front", "silkscreen_top", False),
            ("Step6B", "Step 6B: Top Silkscreen (Back)", "top", "back", "silkscreen_top", False),
            ("Step6C", "Step 6C: Bottom Silkscreen (Front)", "bottom", "front", "silkscreen_bottom", True),
            ("Step6D", "Step 6D: Bottom Silkscreen (Back)", "bottom", "back", "silkscreen_bottom", True),
        ]
        job_count = 0
        for scode, stitle, bside, bhalf, layer_key, mir_x in jobs:
            half_polys = []
            for u in units:
                u_data = self.layer_cache.get_project_layers(u.project)
                geom = u_data.get(layer_key)
                for poly in _extract_silk_polys(geom, u, mirrored_x=mir_x):
                    f_segs, b_segs = _split_polyline_by_y(poly, self.y_split)
                    half_polys.extend(f_segs if bhalf == "front" else b_segs)
            if not half_polys:
                continue
            job_count += 1
            jname = f"Sheet{sheet_num:02d}_{scode}_{bhalf.capitalize()}_{bside.capitalize()}_Silkscreen_Inkjet.json"
            jpath = os.path.join(self.out_gcode_dir, jname)
            job_payload = {
                "format": "stm32_inkjet_pcb_v1",
                "sheet_num": sheet_num,
                "step_code": scode,
                "side": bside,
                "half": bhalf,
                "mirrored_x": mir_x,
                "dpi": dpi,
                "uv_led_power_pct": uv_power,
                "sheet_width_mm": self.sheet_w,
                "y_split_mm": self.y_split,
                "polylines": [[[round(p[0], 3), round(p[1], 3)] for p in seg] for seg in half_polys],
            }
            with open(jpath, "w", encoding="utf-8") as jf:
                json.dump(job_payload, jf)
            self.generated_files.append(jpath)
            self._record_bed_op(
                sheet_num, units, scode, stitle, "Inkjet Silkscreen",
                f"STM32 UV Inkjet ({dpi} DPI)", 0.05, bside, bhalf, jname,
                0.0, float(printer_cfg.get("pass_speed_mm_s", 40.0)) * 60.0, uv_power,
                f"Load sheet {bside.upper()} side up ({bhalf.upper()} half) on flatbed printer",
                f"{len(half_polys)} silkscreen paths @ {dpi} DPI",
                active_polylines_bed=half_polys, polyline_color="#e2e8f0", polyline_width=0.9,
            )

        content = (
            f"; === Sheet {sheet_num:02d} - Step 6: Silkscreen Inkjet Printing ===\n"
            "; Dispatched to custom STM32 USB CDC UV-Inkjet Printer via Dispatch tab.\n"
            "G21\nG90\n"
            "(MSG, Off-CNC Silkscreen Inkjet complete. Ready for Step 7 Cutouts)\n"
            "M0\nM2\n"
        )
        fname = f"Sheet{sheet_num:02d}_Step6_Silkscreen_TODO.gcode"
        fpath = os.path.join(self.out_gcode_dir, fname)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(content)
        self.generated_files.append(fpath)
        print(f"  [+] Step 6: Generated {job_count} STM32 Inkjet silkscreen job(s) + reference G-code.")

    def _generate_step7_snapable_cutout(self, sheet_num, units):
        """
        Step 7: Dual-Sided Snapable Perimeter & Breakaway Cutouts.
        Splits all perimeter edges, slots, and V-bit scores across y = y_split so
        PCBs shared across Front and Back positions are cut cleanly in both setups.
        """
        depth_per_side = self.breakaway_cfg.milling_cut_depth_per_side_mm
        slot_depth_per_side = depth_per_side
        if self.slot_cut_depth < 0:
            slot_depth_per_side = max(-2.5, min(-0.25, round(self.slot_cut_depth * (0.85 / 1.8), 3)))

        distinct_slot_tool = (
            abs(self.slot_tool_dia - self.cutout_tool_dia) > 1e-4
            or abs(self.slot_feed - self.cutout_feed) > 1e-4
            or self.slot_passes != self.cutout_passes
        )

        front_mill: List[Tuple[List[Tuple[float, float]], float]] = []
        back_mill: List[Tuple[List[Tuple[float, float]], float]] = []
        front_slots: List[Tuple[List[Tuple[float, float]], float]] = []
        back_slots: List[Tuple[List[Tuple[float, float]], float]] = []
        front_vbit: List[Tuple[List[Tuple[float, float]], float]] = []
        back_vbit: List[Tuple[List[Tuple[float, float]], float]] = []

        def _route_seg(seg: List[Tuple[float, float]], z_d: float, f_dst, b_dst):
            f_segs, b_segs = _split_polyline_by_y(seg, self.y_split)
            for fs in f_segs:
                f_dst.append((fs, z_d))
            for bs in b_segs:
                b_dst.append((bs, z_d))

        perim_segs = _deduplicate_and_tab_perimeter_edges(units, 0.0, bridge_tab_len=3.0)
        for seg in perim_segs:
            if self.breakaway_cfg.mode == "v_bit_only":
                _route_seg(seg, depth_per_side, front_vbit, back_vbit)
            else:
                _route_seg(seg, depth_per_side, front_mill, back_mill)

        for u in units:
            for sl in u.milling_slot_segs:
                z_sl = sl["depth"] if sl.get("kind") == "tab_relief" else slot_depth_per_side
                if distinct_slot_tool:
                    _route_seg(sl["pts"], z_sl, front_slots, back_slots)
                else:
                    _route_seg(sl["pts"], z_sl, front_mill, back_mill)
            for vs in u.vbit_score_segs:
                _route_seg(vs["pts"], vs["depth"], front_vbit, back_vbit)

        def mirror_ops(ops_list):
            return [([(self.sheet_w - p[0], p[1]) for p in seg], z_d) for seg, z_d in ops_list]

        def emit_cutout_job(ops_list, scode, stitle, bside, bhalf, tool_name, tool_dia,
                            fname, header_lines, shift_action, feed, pcol, pdash="",
                            plunge=None, safe_z=None, spindle_rpm=None, passes_n=1):
            if not ops_list:
                return
            safe_ops, trimmed = self.holders_mgr.clip_ops_to_bed(
                ops_list, half=bhalf, tool_radius=tool_dia / 2.0
            )
            if trimmed:
                print(f"  [HOLDER-SAFE] {scode} ({bhalf}): Clipped {trimmed} cutout segment(s) away from bed clamps.")
            if not safe_ops:
                return
            eff_plunge = plunge if plunge is not None else self.cutout_plunge
            eff_safe_z = safe_z if safe_z is not None else self.cutout_safe_z
            eff_rpm = spindle_rpm if spindle_rpm is not None else self.cutout_spindle_rpm
            gb = GcodeBuilder(
                f"Sheet {sheet_num} - {stitle}", feed=feed, plunge=eff_plunge,
                cut_z=depth_per_side, safe_z=eff_safe_z, spindle_rpm=eff_rpm,
                park_x=self.bed_travel_x,
                extra_header=self.plan_header_lines, extra_footer=self.plan_footer_lines,
            )
            gb.header(header_lines)
            self._apply_startup_verify(gb, half=bhalf)
            gb.spindle_start()
            step_passes = max(1, int(passes_n))
            for seg, z_d in safe_ops:
                z_tgt = float(z_d)
                if step_passes <= 1:
                    gb.engrave_polyline(seg, z_depth=z_tgt)
                else:
                    for p_idx in range(1, step_passes + 1):
                        z_step = round(z_tgt * (p_idx / step_passes), 4)
                        gb.engrave_polyline(seg, z_depth=z_step)
            gb.footer()
            fpath = os.path.join(self.out_gcode_dir, fname)
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(gb.get_text())
            self.generated_files.append(fpath)

            segs_only = [seg for seg, _ in safe_ops]
            self._record_bed_op(
                sheet_num, units, scode, stitle, "Cutout & Breakaway",
                tool_name, tool_dia, bside, bhalf, fname, depth_per_side, feed, eff_rpm,
                shift_action, f"{len(segs_only)} cut segments ({step_passes} pass{'es' if step_passes > 1 else ''})",
                active_polylines_bed=segs_only, polyline_color=pcol, polyline_width=2.0, polyline_dash=pdash,
            )

        # Dual-sided setup cuts half from Top and half from Bottom -> split total passes across sides
        cut_passes_per_side = max(1, math.ceil(self.cutout_passes / 2.0))
        slot_passes_per_side = max(1, math.ceil(self.slot_passes / 2.0))

        # TOP SIDE (Endmill Cutout Front->Back, optional dedicated Slot Milling, then V-Bit Score Front->Back)
        cut_mill_lbl = self.cutout_tool_label
        emit_cutout_job(
            front_mill, "Step7A", "Step 7A: Top Endmill Cutout", "top", "front",
            cut_mill_lbl, self.cutout_tool_dia, f"Sheet{sheet_num:02d}_Step7A_Front_Top_Snap_Cutout.gcode",
            [f"Step 7A: FRONT HALF Top Milling Cutout ({self.breakaway_cfg.label})",
             self._tool_header_note("cutout"),
             "Smooth-Edge Offset Active | Single-Pass Shared Boundaries | 2x 2.0mm Retention Tabs"],
            f"Mount Top-Side Up at FRONT HALF (Y=0 datum) with {cut_mill_lbl}", self.cutout_feed, "#ef4444",
            plunge=self.cutout_plunge, safe_z=self.cutout_safe_z, spindle_rpm=self.cutout_spindle_rpm,
            passes_n=cut_passes_per_side,
        )
        emit_cutout_job(
            back_mill, "Step7B", "Step 7B: Top Endmill Cutout", "top", "back",
            cut_mill_lbl, self.cutout_tool_dia, f"Sheet{sheet_num:02d}_Step7B_Back_Top_Snap_Cutout.gcode",
            [f"Step 7B: BACK HALF Top Milling Cutout ({self.breakaway_cfg.label})",
             self._tool_header_note("cutout"),
             f"*** ACTION: Shift sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
            f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF", self.cutout_feed, "#ef4444",
            plunge=self.cutout_plunge, safe_z=self.cutout_safe_z, spindle_rpm=self.cutout_spindle_rpm,
            passes_n=cut_passes_per_side,
        )
        if distinct_slot_tool:
            slot_lbl = self.slot_tool_label
            emit_cutout_job(
                front_slots, "Step7S1", "Step 7S1: Top Slot Milling", "top", "front",
                slot_lbl, self.slot_tool_dia, f"Sheet{sheet_num:02d}_Step7S1_Front_Top_Slots.gcode",
                [f"Step 7S1: FRONT HALF Top Slot & Relief Milling", self._tool_header_note("slot_milling")],
                f"Mount {slot_lbl} at FRONT HALF (Y=0 datum)", self.slot_feed, "#f97316",
                plunge=self.slot_plunge, safe_z=self.slot_safe_z, spindle_rpm=self.slot_spindle_rpm,
                passes_n=slot_passes_per_side,
            )
            emit_cutout_job(
                back_slots, "Step7S2", "Step 7S2: Back Slot Milling", "top", "back",
                slot_lbl, self.slot_tool_dia, f"Sheet{sheet_num:02d}_Step7S2_Back_Top_Slots.gcode",
                [f"Step 7S2: BACK HALF Top Slot & Relief Milling", self._tool_header_note("slot_milling"),
                 f"*** ACTION: Shift sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
                f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF", self.slot_feed, "#f97316",
                plunge=self.slot_plunge, safe_z=self.slot_safe_z, spindle_rpm=self.slot_spindle_rpm,
                passes_n=slot_passes_per_side,
            )

        vbit_score_lbl = f"{self.iso_tool_label} (Score)"
        emit_cutout_job(
            front_vbit, "Step7C", "Step 7C: Top V-Bit Breakaway Score", "top", "front",
            vbit_score_lbl, self.iso_tool_dia, f"Sheet{sheet_num:02d}_Step7C_Front_Top_VBit_Score.gcode",
            [f"Step 7C: FRONT HALF Top V-Bit Scoring ({self.breakaway_cfg.label})",
             self._tool_header_note("isolation"),
             f"Tool: {vbit_score_lbl} | Smooth chamfered breakaway along exact PCB-tag seam"],
            f"Mount {self.iso_tool_label} & return to FRONT HALF (Y=0 datum)", self.iso_feed_rate, "#38bdf8", pdash="5,2",
            plunge=self.iso_plunge_rate, safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, passes_n=1,
        )
        emit_cutout_job(
            back_vbit, "Step7D", "Step 7D: Top V-Bit Breakaway Score", "top", "back",
            vbit_score_lbl, self.iso_tool_dia, f"Sheet{sheet_num:02d}_Step7D_Back_Top_VBit_Score.gcode",
            [f"Step 7D: BACK HALF Top V-Bit Scoring ({self.breakaway_cfg.label})",
             self._tool_header_note("isolation"),
             f"*** ACTION: Shift sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
            f"Slide sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF", self.iso_feed_rate, "#38bdf8", pdash="5,2",
            plunge=self.iso_plunge_rate, safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, passes_n=1,
        )

        # FLIP BOARD HORIZONTALLY ALONG Y-AXIS -> BOTTOM SIDE (MIRRORED X)
        emit_cutout_job(
            mirror_ops(front_mill), "Step7E", "Step 7E: Bottom Endmill Cutout (Mirrored)", "bottom", "front",
            cut_mill_lbl, self.cutout_tool_dia, f"Sheet{sheet_num:02d}_Step7E_Front_Bottom_Snap_Cutout.gcode",
            [f"Step 7E: FRONT HALF Bottom Milling Cutout ({self.breakaway_cfg.label})",
             self._tool_header_note("cutout"),
             "Board Orientation: FLIPPED horizontally along Y-axis."],
            f"FLIP board horizontally along Y-axis -> FRONT HALF (Mirrored X) with {cut_mill_lbl}", self.cutout_feed, "#ef4444",
            plunge=self.cutout_plunge, safe_z=self.cutout_safe_z, spindle_rpm=self.cutout_spindle_rpm,
            passes_n=cut_passes_per_side,
        )
        emit_cutout_job(
            mirror_ops(back_mill), "Step7F", "Step 7F: Bottom Endmill Cutout (Mirrored)", "bottom", "back",
            cut_mill_lbl, self.cutout_tool_dia, f"Sheet{sheet_num:02d}_Step7F_Back_Bottom_Snap_Cutout.gcode",
            [f"Step 7F: BACK HALF Bottom Milling Cutout ({self.breakaway_cfg.label})",
             self._tool_header_note("cutout"),
             f"*** ACTION: Shift flipped sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
            f"Slide flipped sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF (Mirrored X)", self.cutout_feed, "#ef4444",
            plunge=self.cutout_plunge, safe_z=self.cutout_safe_z, spindle_rpm=self.cutout_spindle_rpm,
            passes_n=cut_passes_per_side,
        )
        if distinct_slot_tool:
            slot_lbl = self.slot_tool_label
            emit_cutout_job(
                mirror_ops(front_slots), "Step7S3", "Step 7S3: Bottom Slot Milling (Mirrored)", "bottom", "front",
                slot_lbl, self.slot_tool_dia, f"Sheet{sheet_num:02d}_Step7S3_Front_Bottom_Slots.gcode",
                [f"Step 7S3: FRONT HALF Bottom Slot & Relief Milling", self._tool_header_note("slot_milling"),
                 "Board Orientation: FLIPPED horizontally along Y-axis."],
                f"Mount {slot_lbl} at FRONT HALF (Bottom Mirrored X)", self.slot_feed, "#f97316",
                plunge=self.slot_plunge, safe_z=self.slot_safe_z, spindle_rpm=self.slot_spindle_rpm,
                passes_n=slot_passes_per_side,
            )
            emit_cutout_job(
                mirror_ops(back_slots), "Step7S4", "Step 7S4: Bottom Back Slot Milling (Mirrored)", "bottom", "back",
                slot_lbl, self.slot_tool_dia, f"Sheet{sheet_num:02d}_Step7S4_Back_Bottom_Slots.gcode",
                [f"Step 7S4: BACK HALF Bottom Slot & Relief Milling", self._tool_header_note("slot_milling"),
                 f"*** ACTION: Shift flipped sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
                f"Slide flipped sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF (Mirrored X)", self.slot_feed, "#f97316",
                plunge=self.slot_plunge, safe_z=self.slot_safe_z, spindle_rpm=self.slot_spindle_rpm,
                passes_n=slot_passes_per_side,
            )
        emit_cutout_job(
            mirror_ops(front_vbit), "Step7G", "Step 7G: Bottom V-Bit Score (Mirrored)", "bottom", "front",
            vbit_score_lbl, self.iso_tool_dia, f"Sheet{sheet_num:02d}_Step7G_Front_Bottom_VBit_Score.gcode",
            [f"Step 7G: FRONT HALF Bottom V-Bit Scoring ({self.breakaway_cfg.label})",
             self._tool_header_note("isolation"),
             "Board Orientation: FLIPPED horizontally along Y-axis."],
            f"Mount {self.iso_tool_label} at FRONT HALF (Bottom Side Mirrored X)", self.iso_feed_rate, "#38bdf8", pdash="5,2",
            plunge=self.iso_plunge_rate, safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, passes_n=1,
        )
        emit_cutout_job(
            mirror_ops(back_vbit), "Step7H", "Step 7H: Bottom V-Bit Score (Mirrored)", "bottom", "back",
            vbit_score_lbl, self.iso_tool_dia, f"Sheet{sheet_num:02d}_Step7H_Back_Bottom_VBit_Score.gcode",
            [f"Step 7H: BACK HALF Bottom V-Bit Scoring ({self.breakaway_cfg.label})",
             self._tool_header_note("isolation"),
             f"*** ACTION: Shift flipped sheet forward by {self.y_split:.1f} mm along Y-axis ONLY! ***"],
            f"Slide flipped sheet -{self.y_split:.1f}mm along Y-axis ONLY -> BACK HALF (Mirrored X)", self.iso_feed_rate, "#38bdf8", pdash="5,2",
            plunge=self.iso_plunge_rate, safe_z=self.iso_safe_z, spindle_rpm=self.iso_spindle_rpm, passes_n=1,
        )
        print(f"  [+] Step 7: Dual-sided cutout files generated ({self.breakaway_cfg.label}).")

    def _generate_manufacture_metadata_json(self):
        """Generates comprehensive manufacture_metadata.json detailing all boards, sheets, and CNC bed operations."""
        sheets_data = []
        total_units = sum(len(s) for s in self.sheets)

        for s_idx, u_list in enumerate(self.sheets):
            s_num = s_idx + 1
            sm_color = u_list[0].project.solder_mask_color if u_list else "green"
            s_tag = generate_sheet_tag(
                s_num, len(self.sheets), len(u_list), solder_mask_color=sm_color,
                sheet_w=self.sheet_w, left_margin=self.left_margin,
                tag_position=self.sheet_tag_pos, holders_mgr=self.holders_mgr
            )
            sheet_tag_lbl = f"S{s_num:02d}/{len(self.sheets):02d} | U:{len(u_list)} | {sm_color.upper()} | FRONT"

            u_data = []
            for u in u_list:
                p_layers = self.layer_cache.get_project_layers(u.project)
                drl_count = sum(len(pts) for pts in p_layers.get("drills", {}).values())
                half = "front" if (u.y + u.h <= self.y_split + 1e-6) else "back"
                u_data.append({
                    "unit_id": u.unit_id,
                    "project_name": u.project.project_name,
                    "pcb_id": u.project.pcb_id,
                    "orientation_deg": u.rotation_deg,
                    "bounding_box_on_sheet": {
                        "x_min": round(u.x, 2), "y_min": round(u.y, 2),
                        "x_max": round(u.x + u.w, 2), "y_max": round(u.y + u.h, 2)
                    },
                    "pcb_dimensions_mm": {"width": u.pcb_w, "height": u.pcb_h},
                    "tag_strip": {
                        "width_mm": u.tab_w,
                        "attached_edge": "shortest",
                        "attached_side_on_sheet": u.attach_side,
                        "shortest_edge_mm": round(u.shortest_edge_len, 2),
                        "tag_content": "pcb_id_and_triangle_arrow_only",
                        "has_triangle_arrow": u.engrave_arrow,
                        "breakaway_mode": self.breakaway_cfg.mode,
                        "retention_tabs": [
                            {"start_mm": round(t0, 2), "end_mm": round(t1, 2), "width_mm": round(t1 - t0, 2)}
                            for (t0, t1) in u.seam_geom.get("retention_tabs", [])
                        ],
                        "mouse_bites_count": len(u.mouse_bites),
                    },
                    "half": half,
                    "solder_mask_color": u.project.solder_mask_color,
                    "drill_holes_count": drl_count
                })

            sheets_data.append({
                "sheet_number": s_num,
                "sheet_tag": sheet_tag_lbl,
                "sheet_tag_corner": {
                    "position": self.sheet_tag_pos,
                    "x_mm": round(s_tag["x"], 2),
                    "y_mm": round(s_tag["y"], 2),
                    "width_mm": round(s_tag["w"], 2),
                    "height_mm": round(s_tag["h"], 2),
                },
                "solder_mask_color": sm_color,
                "unit_count": len(u_list),
                "units": u_data,
                "cnc_bed_operations": self.bed_operations.get(s_num, []),
            })

        metadata = {
            "$schema_version": "1.3.0",
            "production_summary": {
                "batch_name": "A4_PCB_PANEL_BATCH",
                "total_sheets": len(self.sheets),
                "total_units": total_units,
                "sheet_dimensions_mm": {"width": self.sheet_w, "height": self.sheet_h},
                "cnc_bed_travel_mm": {"x": self.bed_travel_x, "y": self.bed_travel_y},
                "y_split_threshold_mm": self.y_split,
                "y_axis_only_shift": self.sheet_h > self.bed_travel_y,
                "serpentine_same_tool_back_first": True,
                "breakaway_mode": self.breakaway_cfg.mode,
                "breakaway_mode_label": self.breakaway_cfg.label,
                "smooth_edge_finishing": self.breakaway_cfg.smooth_edge_finishing,
                "enable_dowel_pin_lock": self.enable_dowel_pin_lock,
                "bed_common_locking_points_single_half": len(self.holders_mgr.holders),
                "locking_drill_through_pcb": False,
                "z_probe_limit_switch": self.holders_mgr.z_probe_switch,
                "zero_gap_tight_packing": True,
                "single_pass_perimeter_cut": True
            },
            "sheets": sheets_data,
            "generated_files_count": len(self.generated_files)
        }

        meta_path = self.cfg.get("output_paths", {}).get("metadata_json", "manufacture_metadata.json")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2)
        print(f"[INFO] Saved manufacturing metadata to: {meta_path}")

    def _sync_fabrication_checklist(self):
        """
        Synchronize manufacture_guides/checklist_state.json with exact step-by-step operations:
        - Bed cleanliness & Z-Zero Limit Switch Danger Zone (X=272.001, Y=135.002 mm)
        - V-bit sheet data & reference spot engraving
        - Tool changes + Limit Switch Z-zeroing for EVERY drill diameter step-by-step
        - Steps 2..7 with Y-axis flip and tool-change Z-zero prompts.
        Preserves prior checked states for matching item keys.
        """
        chk_path = self.cfg.get("output_paths", {}).get("checklist_json", os.path.join(self.out_guides_dir, "checklist_state.json"))
        old_items: Dict[str, Any] = {}
        if os.path.exists(chk_path):
            try:
                with open(chk_path, "r", encoding="utf-8") as f:
                    old_items = json.load(f).get("items", {})
            except Exception:
                old_items = {}

        drill_counts: Dict[float, int] = {}
        for s in self.sheets:
            for u in s:
                for d, pts in self.layer_cache.get_project_layers(u.project).get("drills", {}).items():
                    drill_counts[float(d)] = drill_counts.get(float(d), 0) + len(pts)
                if u.mouse_bites:
                    mb_d = float(self.breakaway_cfg.mouse_bite_drill_dia_mm)
                    drill_counts[mb_d] = drill_counts.get(mb_d, 0) + len(u.mouse_bites)

        zsw = self.holders_mgr.z_probe_switch
        zx = float(zsw.get("x_mm", 272.001))
        zy = float(zsw.get("y_mm", 135.002))

        items = _default_checklist_items(
            y_split=self.y_split,
            drill_counts=drill_counts,
            z_switch_x=zx,
            z_switch_y=zy,
            enable_dowel_pin_lock=self.enable_dowel_pin_lock,
        )
        for k, entry in items.items():
            if k in old_items and isinstance(old_items[k], dict):
                entry["checked"] = bool(old_items[k].get("checked", False))

        os.makedirs(os.path.dirname(chk_path) or ".", exist_ok=True)
        payload = {
            "batch": "A4_PCB_PANEL_BATCH",
            "z_probe_limit_switch": {"x_mm": zx, "y_mm": zy, "danger_zone": True},
            "enable_dowel_pin_lock": self.enable_dowel_pin_lock,
            "items": items,
        }
        with open(chk_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        print(f"[INFO] Synchronized fabrication checklist ({len(items)} steps) -> {chk_path}")


# ---------------------------------------------------------------------------
# Interactive HTML Dashboard & Setup Checklist Generator
# ---------------------------------------------------------------------------

def _default_checklist_items(
    y_split: float = 145.0,
    drill_counts: Optional[Dict[float, int]] = None,
    z_switch_x: float = 272.001,
    z_switch_y: float = 135.002,
    enable_dowel_pin_lock: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Build step-by-step fabrication checklist items including tool changes & Z-Zero Limit Switch checks."""
    pin_msg = "Optional 3.0mm dowel pin lock ENABLED." if enable_dowel_pin_lock else "Dowel pin lock DISABLED (configure enable_dowel_pin_lock in manufacture_config.json)."
    items: Dict[str, Dict[str, Any]] = {
        "check_bed_clean": {
            "label": "1. Spoilboard Cleanliness & Flatness Check",
            "category": "Prep & Safety", "checked": False,
            "description": "Remove debris and verify A4 spoilboard fixture surface is flat before clamping."
        },
        "check_z_switch_danger_zone": {
            "label": f"2. Verify Bed Z-Zero Limit Switch Danger Zone (X={z_switch_x:.3f}, Y={z_switch_y:.3f} mm)",
            "category": "Danger Zone", "checked": False,
            "description": (
                f"Confirm Z-Zero probe limit switch at X={z_switch_x:.3f}mm, Y={z_switch_y:.3f}mm is wired, "
                f"unobstructed, and NEVER overlapped by copper stock, M4 washer clamps, or rapid moves."
            ),
        },
        "check_stock_washers": {
            "label": "3. Clamp A4 Sheet Using Common Single-Half Bed M4 Washers (No Through-PCB Drill)",
            "category": "Prep & Safety", "checked": False,
            "description": "Clamp copper edges at Front Half using the 4 shared bed M4 washer clamps (common bed coordinates reused for Y-shifted Back Half)."
        },
        "check_vbit_tool_z0": {
            "label": f"4. Install 30° V-Bit & Zero Z-Axis via Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f} mm)",
            "category": "Tool & Z-Zero", "checked": False,
            "description": f"Insert 30° / 0.1mm V-Bit, probe tool length on bed Z-Zero Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm Danger Zone), and run FR4 height map."
        },
        "check_step0p_clamp_drill": {
            "label": "5. Step 0P: Drill 4 Physical Clamp / Dowel Holes in Single Face",
            "category": "Step 0P - Pin Drill", "checked": False,
            "description": "Run Sheet01_Step0P_Drill_4Pt_Clamp_Holes.gcode to drill 4 mirror-symmetric holes through the PCB into the spoilboard."
        },
        "check_step0v_clamp_verify": {
            "label": "6. Step 0V: Verify & Clamp PCB at 4 Pin Locations (Correct & Flipped)",
            "category": "Step 0V - Pin Clamp", "checked": False,
            "description": "Run Sheet01_Step0V_Verify_Clamp_4Pt_Pins.gcode (4x M0 stops, spindle OFF) to verify & clamp the sheet on Correct or Flipped side."
        },
        "check_step0_sheet_data": {
            "label": "7. Engrave Sheet Data, Reference Spots & Front-Corner Tag (Step 0A Front -> 0B Back)",
            "category": "Step 0 - Guides", "checked": False,
            "description": f"Engrave Sheet ID tag, Y{y_split:.0f} SHIFT mark & reference guides on Front Half, slide -{y_split:.1f}mm along Y-axis only, then run 0B Back. {pin_msg}"
        },
    }

    step_num = 8
    if drill_counts:
        sorted_dias = sorted(drill_counts.keys())
        cur_half = "front"
        for idx_d, dia in enumerate(sorted_dias):
            cnt = drill_counts[dia]
            d_slug = f"{dia:.2f}".replace(".", "_")
            if idx_d == 0:
                order_txt = f"Front Half -> Y-{y_split:.1f}mm Shift -> Back Half"
                next_half = "back"
            elif cur_half == "back":
                order_txt = f"Start directly at Back Half (Serpentine) -> Y+{y_split:.1f}mm -> Front Half"
                next_half = "front"
            else:
                order_txt = f"Start at Front Half -> Y-{y_split:.1f}mm -> Back Half"
                next_half = "back"
            cur_half = next_half

            items[f"check_drill_{d_slug}_tool_z0"] = {
                "label": f"{step_num}. Change Bit -> {dia:.2f} mm Carbide Drill & Zero Z on Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f} mm)",
                "category": "Tool & Z-Zero", "checked": False,
                "description": f"Swap collet to {dia:.2f} mm drill bit, jog safely into Limit Switch Danger Zone (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm) and set Z-Zero before starting."
            }
            step_num += 1
            items[f"check_drill_{d_slug}_execute"] = {
                "label": f"{step_num}. Step 1: Drill {cnt} Hole(s) Across Sheet Using {dia:.2f} mm Bit",
                "category": "Step 1 - Drilling", "checked": False,
                "description": f"Execute peck drilling for all {cnt} holes at {dia:.2f} mm ({order_txt})."
            }
            step_num += 1
    else:
        items["check_drill_generic_tool_z0"] = {
            "label": f"{step_num}. Change Carbide Drill Bits & Zero Z via Limit Switch per Diameter",
            "category": "Tool & Z-Zero", "checked": False,
            "description": f"For each drill diameter, swap tool bit and Z-zero at bed Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm) before running Step 1 drilling."
        }
        step_num += 1

    items["check_step1e_edge_drills"] = {
        "label": f"{step_num}. Step 1E: Drill Cutting-Edge Points Around Each Circuit Board (1.00 mm)",
        "category": "Step 1E - Edge Drills", "checked": False,
        "description": "Drill pre-cut relief & alignment holes along every PCB's cutting edges (corners & open slots; retention tabs stay intact)."
    }
    step_num += 1
    items["check_step2_vias"] = {
        "label": f"{step_num}. Step 2: Chemical Through-Hole Via Metallization Bath",
        "category": "Step 2 - Vias", "checked": False,
        "description": "Perform desmear, palladium catalyst activation, micro-etch & 25µm acid Cu barrel electroplating on drilled vias."
    }
    step_num += 1
    items["check_step3_tool_z0"] = {
        "label": f"{step_num}. Change to 30° V-Bit, Z-Zero at Limit Switch & Mill Top Copper (Step 3A/3B)",
        "category": "Step 3 - Top Cu", "checked": False,
        "description": f"Install 30° V-Bit, Z-zero via bed Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm), re-autolevel, then isolate Front Half (3A) & Back Half (3B)."
    }
    step_num += 1
    items["check_step4_flip_y_z0"] = {
        "label": f"{step_num}. Flip Sheet Along Y-Axis, Re-Zero Z via Limit Switch & Mill Mirrored Bottom Copper (4A/4B)",
        "category": "Step 4 - Bottom Cu", "checked": False,
        "description": f"Flip A4 sheet Left<->Right along Y-axis, re-clamp with the same 4 bed washers, probe Z at Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm), then run Step 4A/4B."
    }
    step_num += 1
    items["check_step5_mask_z0"] = {
        "label": f"{step_num}. Step 5: Cure Solder Mask -> Change to 0.4mm Bit & Z-Zero at Limit Switch -> Clear Pads",
        "category": "Step 5 - Mask", "checked": False,
        "description": f"Install 0.4mm pad-clear bit, probe Z on Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm) + M0 touch-off on cured mask, and clear Front & Back pads."
    }
    step_num += 1
    items["check_step6_silk"] = {
        "label": f"{step_num}. Step 6: UV Silkscreen Legend Printing (Front & Back Sides)",
        "category": "Step 6 - Silkscreen", "checked": False,
        "description": "Deposit UV-curable white component legends for Front and Back sides."
    }
    step_num += 1
    items["check_step7_endmill_z0"] = {
        "label": f"{step_num}. Change to 1.0mm Corn Endmill, Z-Zero at Limit Switch & Run Breakaway Cutout (Step 7A..7H)",
        "category": "Step 7 - Cutout", "checked": False,
        "description": f"Install 1.0mm endmill, Z-zero at Limit Switch (X={z_switch_x:.3f}, Y={z_switch_y:.3f}mm), mill Top Side Front->Back, flip along Y-axis, then mill Mirrored Bottom Side."
    }
    return items


def build_html_dashboard_content(sheets, holders_mgr: HolderManager, generated_files,
                                 config: Dict, fluidnc_ip="192.168.8.109",
                                 img_prefix="../manufacture_svg/",
                                 bed_operations: Optional[Dict[int, List[Dict[str, Any]]]] = None,
                                 layer_cache: Optional[LayerGeometryCache] = None):
    """Builds the HTML markup for the modern interactive CNC PCB fabrication dashboard."""
    total_units = sum(len(s) for s in sheets)
    breakaway_cfg = BreakawayConfig.from_config(config)
    enable_dowel_pin_lock = bool(config.get("guides_and_fixturing", {}).get("enable_dowel_pin_lock", False))
    zsw = holders_mgr.z_probe_switch
    z_switch_x = float(zsw.get("x_mm", 272.001))
    z_switch_y = float(zsw.get("y_mm", 135.002))
    sheet_w = float(config.get("copper_sheet", {}).get("sheet_width_mm", 210.0))
    sheet_h = float(config.get("copper_sheet", {}).get("sheet_height_mm", 297.0))
    svg_v = int(time.time())
    cnc = config.get("cnc_limits", {})
    bed_x = float(cnc.get("bed_travel_x_mm", 275.0))
    bed_y = float(cnc.get("bed_travel_y_mm", 170.0))
    raw_split = float(cnc.get("y_split_threshold_mm", 145.0))
    y_split = max(max(0.0, sheet_h - bed_y), min(raw_split, bed_y - 5.0)) if sheet_h > bed_y else raw_split

    machine_prof = (config or {}).get("machine_profile") if isinstance((config or {}).get("machine_profile"), dict) else {}
    eff_mid = str(machine_prof.get("machine_id") or "").strip()
    eff_mname = str(machine_prof.get("name") or "").strip()
    eff_fw = str(machine_prof.get("firmware") or "fluidnc").strip().lower()
    eff_transport = str(machine_prof.get("transport") or "auto").strip().lower()
    eff_ip = str(machine_prof.get("host") or fluidnc_ip or "192.168.8.109").strip() or "192.168.8.109"
    eff_port = int(machine_prof.get("net_port") or (7125 if eff_fw == "klipper" else 80))
    eff_endpoint = f"{eff_ip}:{eff_port}" if (eff_fw == "klipper" or eff_port not in (80, 0)) else eff_ip
    if eff_transport == "usb":
        eff_hdr_label = f"{eff_mname or eff_fw.upper()} · USB"
    elif eff_mname:
        eff_hdr_label = f"{eff_mname} · {eff_endpoint}"
    else:
        eff_hdr_label = eff_endpoint
    hdr_meta_text = f"{eff_mname + ' · ' if eff_mname else ''}{len(sheets)}S · {total_units}U · {bed_x:.0f}×{bed_y:.0f}mm"

    # Unique projects & per-project drill summaries
    projects_dict: Dict[str, ProjectInfo] = {}
    all_units: List[PlacedUnit] = []
    for s in sheets:
        for u in s:
            all_units.append(u)
            if u.project.pcb_id not in projects_dict:
                projects_dict[u.project.pcb_id] = u.project
    unique_projects = list(projects_dict.values())

    project_drill_meta: Dict[str, Dict[str, Any]] = {}
    for p in unique_projects:
        drills_dict = layer_cache.get_project_layers(p).get("drills", {}) if layer_cache else {}
        tools_list = [
            {"dia": float(d), "count": len(pts), "color": get_drill_color(d)}
            for d, pts in sorted(drills_dict.items())
        ]
        project_drill_meta[p.pcb_id] = {
            "total_holes": sum(t["count"] for t in tools_list),
            "via_count": len(drills_dict.get(0.3, [])),
            "tools": tools_list,
        }

    # Build JSON manifest for Section 2 (One-by-One Manufactured Unit View + Sub-Menu)
    unit_records: List[Dict[str, Any]] = []
    for idx_u, u in enumerate(all_units, 1):
        is_front_half = (u.y + u.h <= y_split + 1e-6)
        half_lbl = "Front Bed Half" if is_front_half else "Back Bed Half"
        tabs_count = len(u.seam_geom.get("retention_tabs", []))
        tab_summary = f"{tabs_count} x {u.breakaway_cfg.retention_tab_width_mm:.1f}mm Tabs" if tabs_count else f"{len(u.mouse_bites)} Mouse Bites"
        drl_cnt = project_drill_meta.get(u.project.pcb_id, {}).get("total_holes", 0)
        unit_records.append({
            "index": idx_u,
            "pcb_id": u.project.pcb_id,
            "project_name": u.project.project_name,
            "unit_id": u.unit_id,
            "sheet_num": u.sheet_idx + 1,
            "half": "front" if is_front_half else "back",
            "half_label": half_lbl,
            "rotation_deg": u.rotation_deg,
            "pcb_w": round(u.pcb_w, 1),
            "pcb_h": round(u.pcb_h, 1),
            "x": round(u.x, 1),
            "y": round(u.y, 1),
            "attach_side": u.attach_side.upper(),
            "shortest_edge": round(u.shortest_edge_len, 1),
            "tab_summary": tab_summary,
            "drill_holes": drl_cnt,
            "svg_front": f"Unit_{u.unit_id}_FrontSide.svg",
            "svg_front_mirrored": f"Unit_{u.unit_id}_FrontSide_Mirrored.svg",
            "svg_back": f"Unit_{u.unit_id}_BackSide.svg",
            "svg_back_mirrored": f"Unit_{u.unit_id}_BackSide_Mirrored.svg",
        })

    # Build Sheet-Wise Inspection View tabs & panels (Section 3)
    sheet_tabs_html = []
    sheet_panels_html = []
    for s_idx, u_list in enumerate(sheets):
        s_num = s_idx + 1
        is_first = (s_idx == 0)
        display_style = "block" if is_first else "none"
        sm_color = u_list[0].project.solder_mask_color.upper() if u_list else "GREEN"
        front_cnt = sum(1 for u in u_list if u.y + u.h <= y_split + 1e-6)
        back_cnt = len(u_list) - front_cnt
        s_ops = (bed_operations or {}).get(s_num, [])
        pin_op = next((o for o in s_ops if o.get("step_code") in ("Step0P", "Step0V")), None)
        edge_ops = [o for o in s_ops if o.get("step_code") == "Step1E"]
        pin_pill = (
            f'<span class="text-xs font-mono bg-teal-500/15 text-teal-300 border border-teal-500/35 px-2.5 py-0.5 rounded-md">4-Pt Pins ({pin_op.get("tool_dia_mm", 3.0):.1f}mm)</span>'
            if pin_op else ""
        )
        edge_pill = (
            f'<span class="text-xs font-mono bg-orange-500/15 text-orange-300 border border-orange-500/35 px-2.5 py-0.5 rounded-md">Edge Drills ({len(edge_ops)} file{"s" if len(edge_ops) != 1 else ""})</span>'
            if edge_ops else ""
        )

        sheet_tabs_html.append(
            f'<button type="button" onclick="selectSheet({s_num})" id="tab-btn-{s_num}" aria-selected="{"true" if is_first else "false"}" '
            f'class="sheet-tab-btn px-4 py-2.5 text-xs sm:text-sm font-semibold rounded-xl border transition-all cursor-pointer '
            f'{"bg-blue-600/20 border-blue-500/60 text-blue-300 shadow-sm" if is_first else "bg-[#0d121d] border-slate-800 text-slate-400 hover:text-slate-100 hover:border-slate-700"}">'
            f'Sheet {s_num:02d} &bull; {len(u_list)} Units ({sm_color})</button>'
        )

        units_rows = "".join([
            f'<tr class="border-b border-slate-800/80 hover:bg-slate-800/40 font-mono text-xs transition-colors">'
            f'<td class="py-2.5 px-3 text-amber-400 font-semibold">{svg_escape(u.project.pcb_id)}</td>'
            f'<td class="py-2.5 px-3 text-slate-100 font-semibold">{svg_escape(u.unit_id)}</td>'
            f'<td class="py-2.5 px-3 text-slate-300 font-sans">{svg_escape(u.project.project_name)}</td>'
            f'<td class="py-2.5 px-3 text-slate-400">{u.pcb_w:.1f} &times; {u.pcb_h:.1f} mm</td>'
            f'<td class="py-2.5 px-3 text-sky-400">{u.rotation_deg}&deg; ({u.attach_side.upper()}: {u.shortest_edge_len:.1f}mm)</td>'
            f'<td class="py-2.5 px-3"><span class="px-2 py-0.5 rounded text-[11px] font-semibold {"bg-emerald-500/15 text-emerald-300 border border-emerald-500/30" if u.y + u.h <= y_split + 1e-6 else "bg-violet-500/15 text-violet-300 border border-violet-500/30"}">{"Front Bed Half" if u.y + u.h <= y_split + 1e-6 else "Back Bed Half"}</span></td>'
            f'<td class="py-2.5 px-3 text-slate-400">X {u.x:.1f}, Y {u.y:.1f}</td>'
            f'<td class="py-2.5 px-3"><button type="button" onclick="jumpToUnit(\'{u.unit_id}\')" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-blue-600 text-slate-200 hover:text-white text-[11px] font-sans font-medium transition cursor-pointer">Inspect Unit &rarr;</button></td>'
            f'</tr>' for u in u_list
        ])

        sheet_panels_html.append(f'''
        <div id="sheet-panel-{s_num}" style="display: {display_style};" class="sheet-content">
          <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="font-semibold text-base sm:text-lg text-slate-100">Sheet {s_num:02d} Full Manufacturing Blueprint</h3>
              <span class="text-xs font-mono bg-slate-800/90 text-slate-300 px-2.5 py-0.5 rounded-md border border-slate-700/70">{sheet_w:.0f} &times; {sheet_h:.0f} mm</span>
              <span class="text-xs font-mono bg-emerald-500/10 text-emerald-300 border border-emerald-500/30 px-2.5 py-0.5 rounded-md">{sm_color} MASK</span>
              <span class="text-xs font-mono bg-slate-800/90 text-slate-300 border border-slate-700/70 px-2.5 py-0.5 rounded-md">Front Half: {front_cnt} | Back Half: {back_cnt}</span>
              {pin_pill}{edge_pill}
            </div>
            <div class="inline-flex rounded-lg bg-[#0a0e17] p-1 border border-slate-800" role="group" aria-label="Sheet Side View">
              <button type="button" onclick="setSheetSide({s_num}, 'top')" id="sheet-side-{s_num}-top" aria-pressed="true"
                      class="sheet-side-btn-{s_num} px-3 py-1 text-xs font-semibold rounded-md bg-blue-600 text-white transition cursor-pointer">
                Front Side (Top Copper)
              </button>
              <button type="button" onclick="setSheetSide({s_num}, 'back')" id="sheet-side-{s_num}-back" aria-pressed="false"
                      class="sheet-side-btn-{s_num} px-3 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white transition cursor-pointer">
                Back Side (Mirrored Y-Flip &bull; Upright Text)
              </button>
            </div>
          </div>

          <div class="blueprint-stage p-4 rounded-xl border border-slate-800 flex justify-center items-center overflow-auto min-h-[420px]">
            <img id="sheet-img-{s_num}" src="{img_prefix}Sheet{s_num:02d}_Overview_Panel_Blueprint.svg?v={svg_v}" alt="Sheet {s_num} Manufacturing Blueprint" class="sheet-preview-img max-h-[760px] w-auto object-contain rounded transition-all">
          </div>

          <div class="mt-5 overflow-x-auto rounded-xl border border-slate-800/90 bg-[#0b0f19]">
            <div class="px-4 py-2.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
              <h4 class="text-xs font-semibold text-slate-300 uppercase tracking-wider">Nested Units on Sheet {s_num:02d}</h4>
              <span class="text-[11px] font-mono text-amber-300/90">Y-Shift Line: {y_split:.1f} mm &bull; Common Single-Half Bed Washers + 4-Pt Symmetric Clamp Pins (Step0P/0V)</span>
            </div>
            <table class="w-full text-left border-collapse">
              <thead class="text-slate-400 border-b border-slate-800 bg-[#090d16] text-[11px] uppercase tracking-wider">
                <tr>
                  <th class="py-2.5 px-3">PCB ID</th>
                  <th class="py-2.5 px-3">Unique Unit ID</th>
                  <th class="py-2.5 px-3">Project</th>
                  <th class="py-2.5 px-3">Dimensions</th>
                  <th class="py-2.5 px-3">Rotation &amp; Shortest Tag</th>
                  <th class="py-2.5 px-3">Bed Half</th>
                  <th class="py-2.5 px-3">Origin (X, Y)</th>
                  <th class="py-2.5 px-3">Action</th>
                </tr>
              </thead>
              <tbody>{units_rows}</tbody>
            </table>
          </div>
        </div>
        ''')

    # Load initial checklist state
    chk_path = config.get("output_paths", {}).get("checklist_json", "manufacture_guides/checklist_state.json")
    checklist_data = {}
    if os.path.exists(chk_path):
        try:
            with open(chk_path, "r", encoding="utf-8") as f:
                checklist_data = json.load(f)
        except Exception:
            pass
    chk_items = checklist_data.get("items") or _default_checklist_items(
        y_split=y_split, z_switch_x=z_switch_x, z_switch_y=z_switch_y, enable_dowel_pin_lock=enable_dowel_pin_lock
    )

    chk_categories = ["ALL"]
    for it in chk_items.values():
        cat = it.get("category", "Setup")
        if cat not in chk_categories:
            chk_categories.append(cat)

    chk_rows_html = []
    for item_id, item in chk_items.items():
        checked_attr = "checked" if item.get("checked", False) else ""
        checked_class = "line-through text-slate-500" if item.get("checked", False) else "text-slate-100"
        cat = item.get("category", "Setup")
        if cat.startswith("Step 0P"):
            row_cls = "border-teal-500/40 bg-teal-950/20 hover:border-teal-400/60"
            cat_cls = "bg-teal-500/20 text-teal-300 border-teal-500/40"
        elif cat.startswith("Step 0V"):
            row_cls = "border-fuchsia-500/40 bg-fuchsia-950/20 hover:border-fuchsia-400/60"
            cat_cls = "bg-fuchsia-500/20 text-fuchsia-300 border-fuchsia-500/40"
        elif cat.startswith("Step 1E"):
            row_cls = "border-orange-500/40 bg-orange-950/20 hover:border-orange-400/60"
            cat_cls = "bg-orange-500/20 text-orange-300 border-orange-500/40"
        else:
            row_cls = "border-slate-800 bg-[#0b101b] hover:border-blue-500/40"
            cat_cls = "bg-slate-800/90 text-slate-300 border-slate-700/70"
        chk_rows_html.append(f'''
        <label for="{item_id}" data-chk-cat="{svg_escape(cat)}"
               class="chk-row flex items-start gap-3 p-3.5 rounded-xl border {row_cls} transition-colors cursor-pointer">
          <input type="checkbox" id="{item_id}" {checked_attr} onchange="toggleChecklistItem('{item_id}', this.checked)"
                 class="mt-0.5 w-4 h-4 rounded text-blue-500 bg-slate-900 border-slate-600 focus:ring-2 focus:ring-blue-500 focus:ring-offset-0 cursor-pointer">
          <div class="flex-1 min-w-0">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span id="label-{item_id}" class="text-sm font-medium {checked_class}">{svg_escape(item.get("label", item_id))}</span>
              <span class="text-[10px] font-mono uppercase tracking-wide px-2 py-0.5 rounded border {cat_cls}">{svg_escape(cat)}</span>
            </div>
            <p class="text-xs text-slate-400 mt-1 leading-relaxed">{svg_escape(item.get("description", ""))}</p>
          </div>
        </label>
        ''')

    first_proj_id = unique_projects[0].pcb_id if unique_projects else "PCB-AC-01"
    bed_ops_json = json.dumps(bed_operations or {})
    unit_records_json = json.dumps(unit_records)
    project_drill_json = json.dumps(project_drill_meta)

    html = f"""<!DOCTYPE html>
<html lang="en" class="dark scroll-smooth">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>PCB CAM &amp; Dual-Sided CNC Inspection Studio</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
  <script src="https://cdn.tailwindcss.com"></script>
  <script>
    tailwind.config = {{
      theme: {{
        extend: {{
          fontFamily: {{
            sans: ['IBM Plex Sans', 'Inter', 'system-ui', '-apple-system', 'sans-serif'],
            mono: ['JetBrains Mono', 'Fira Code', 'ui-monospace', 'monospace'],
          }}
        }}
      }}
    }};
  </script>
  <style>
    :root {{
      --bg-canvas: #090b10;
      --bg-surface: #111622;
      --bg-elevated: #171f30;
      --border-subtle: rgba(148, 163, 184, 0.16);
      --text-primary: #f8fafc;
      --text-secondary: #94a3b8;
    }}
    body {{
      background-color: var(--bg-canvas);
      background-image: radial-gradient(circle at 15% 0%, rgba(59, 130, 246, 0.08), transparent 45%),
                        radial-gradient(circle at 85% 10%, rgba(16, 185, 129, 0.06), transparent 40%);
      color: var(--text-primary);
      font-family: 'IBM Plex Sans', system-ui, -apple-system, sans-serif;
      -webkit-font-smoothing: antialiased;
    }}
    .font-mono, code {{
      font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace;
    }}
    .glass-panel {{
      background: rgba(17, 22, 34, 0.92);
      border: 1px solid var(--border-subtle);
      box-shadow: 0 12px 32px -12px rgba(0, 0, 0, 0.65);
    }}
    .blueprint-stage {{
      background-color: #070a11;
      background-image: radial-gradient(rgba(148, 163, 184, 0.12) 1px, transparent 1px);
      background-size: 18px 18px;
    }}
    .svg-container svg, .svg-container img {{
      width: 100%;
      height: auto;
      max-height: 540px;
      border-radius: 0.5rem;
    }}
    .step-btn.active {{
      border-color: rgba(59, 130, 246, 0.85);
      background: linear-gradient(135deg, rgba(59, 130, 246, 0.18), rgba(37, 99, 235, 0.06));
      color: #93c5fd;
      box-shadow: 0 0 0 1px rgba(59, 130, 246, 0.25);
    }}
    .submenu-item.active {{
      border-color: rgba(59, 130, 246, 0.85);
      background: rgba(59, 130, 246, 0.14);
      color: #f8fafc;
    }}
    .nav-tab.active {{
      background: rgba(59, 130, 246, 0.16);
      color: #93c5fd;
      border-color: rgba(59, 130, 246, 0.45);
    }}
    #ui-tooltip {{
      position: fixed;
      z-index: 99999;
      pointer-events: none;
      padding: 4px 9px;
      border-radius: 6px;
      background: #0f172a;
      color: #f1f5f9;
      border: 1px solid rgba(148, 163, 184, 0.35);
      font-size: 11px;
      font-weight: 500;
      white-space: nowrap;
      box-shadow: 0 8px 20px rgba(0, 0, 0, 0.6);
      opacity: 0;
      transition: opacity 0.1s ease;
    }}
    ::-webkit-scrollbar {{ width: 8px; height: 8px; }}
    ::-webkit-scrollbar-track {{ background: #0a0e17; }}
    ::-webkit-scrollbar-thumb {{ background: #293548; border-radius: 999px; }}
    ::-webkit-scrollbar-thumb:hover {{ background: #3b4b66; }}
    @media (prefers-reduced-motion: reduce) {{
      *, *::before, *::after {{ transition: none !important; animation: none !important; scroll-behavior: auto !important; }}
    }}
  </style>
  <script>
    const imgPrefix = '{img_prefix}';
    let currentProject = '{first_proj_id}';
    let currentStep = 'Composite_Stackup';
    let circuitSide = 'front';          // 'front' | 'back' for Mask & Silkscreen
    let circuitMirrorEnabled = false;   // Optional Mirror View Enable / Disable toggle

    const projectDrills = {project_drill_json};
    const allUnitRecords = {unit_records_json};
    const bedOperationsBySheet = {bed_ops_json};
    const bedHoldersList = {json.dumps(holders_mgr.holders)};
    let bedZSwitch = {json.dumps(holders_mgr.z_probe_switch)};
    let cncBedTravelX = {bed_x:.1f};
    let cncBedTravelY = {bed_y:.1f};
    let cncBedMillingX = {float((config or {}).get("cnc_limits", {}).get("bed_milling_x_mm", 260.0)):.1f};
    window.JOB_ASSIGNED_MACHINE_ID = {json.dumps(eff_mid)};
    const INITIAL_MACHINE_PROFILE = {json.dumps(machine_prof)};

    const stepInfo = {{
      'Composite_Stackup': {{
        title: 'Composite Circuit Stackup Overview',
        tool: 'All layers combined ({breakaway_cfg.label})',
        depth: 'N/A', feed: 'N/A', rpm: 'N/A',
        instructions: 'Full inspection of FR4 substrate, top/bottom copper, mask openings, silkscreen legends, multi-size drills, and shortest-edge 5mm stepping tag.'
      }},
      'Step1_Drills': {{
        title: 'Step 1: Multi-Diameter CNC Drilling',
        tool: 'Carbide Drills (Per-diameter toolpath)',
        depth: '-1.80 mm', feed: '150 mm/min', rpm: '10,000 RPM',
        instructions: 'Peck drilling (0.4mm increments). Starts on Front Bed Half; subsequent different drill sizes start directly on Back Bed Half when sheet rests at Back to save Y-shifts.'
      }},
      'Step2_Vias': {{
        title: 'Step 2: Chemical Through-Hole Via Metallization',
        tool: 'Electroless / Electroplating Bath (No CNC Image)',
        depth: '25 µm Cu', feed: 'Chemical', rpm: '45 min',
        instructions: 'Chemical immersion process — no Gerber image needed. Desmear -> Palladium catalyst activation -> Micro-etch -> Acid copper barrel deposition across all 0.30mm via holes.'
      }},
      'Step3_Top_Copper': {{
        title: 'Step 3: Top Copper Isolation Engraving (Front Side)',
        tool: '30° / 0.1–0.2mm V-Bit',
        depth: '-0.04 mm', feed: '300 mm/min', rpm: '10,000 RPM',
        instructions: 'Front-side isolation routing (Front Half before Back Half). Engraves ONLY PCB ID and triangle arrow pointing toward PCB body.'
      }},
      'Step4_Bottom_Copper': {{
        title: 'Step 4: Bottom Copper Isolation Engraving (Back Side)',
        tool: '30° / 0.1–0.2mm V-Bit',
        depth: '-0.04 mm', feed: '300 mm/min', rpm: '10,000 RPM',
        instructions: 'Toggle Mirror View Enable/Disable above. Machined FLIPPED horizontally along the Y-axis with upright readable stepping tags.'
      }},
      'Step5_Solder_Mask_Front': {{
        title: 'Step 5: Top Solder Mask Pad Clearing',
        tool: '0.4mm Endmill / V-Bit',
        depth: '-0.06 mm', feed: '300 mm/min', rpm: '10,000 RPM',
        instructions: 'Top solder mask openings (mask_top). Re-touch Z0 at M0 pause (~35µm cured film).'
      }},
      'Step5_Solder_Mask_Back': {{
        title: 'Step 6: Bottom Solder Mask Pad Clearing',
        tool: '0.4mm Endmill / V-Bit',
        depth: '-0.06 mm', feed: '300 mm/min', rpm: '10,000 RPM',
        instructions: 'Bottom solder mask openings (mask_bottom). Machined flipped along Y-axis; re-touch Z0 at M0 pause.'
      }},
      'Step6_Silkscreen_Front': {{
        title: 'Step 7: Top Silkscreen Component Legend',
        tool: 'Flatbed Inkjet DoD Printhead (# TODO)',
        depth: 'Surface', feed: 'Inkjet', rpm: 'UV 395nm',
        instructions: 'Top silkscreen component legends (silkscreen_top).'
      }},
      'Step6_Silkscreen_Back': {{
        title: 'Step 8: Bottom Silkscreen Component Legend',
        tool: 'Flatbed Inkjet DoD Printhead (# TODO)',
        depth: 'Surface', feed: 'Inkjet', rpm: 'UV 395nm',
        instructions: 'Bottom silkscreen component legends (silkscreen_bottom). Empty view indicates no back silkscreen features in Gerber.'
      }},
      'Step7_Cutout_SnapTab': {{
        title: 'Step 9: Dual-Sided Smooth Breakaway & Step Cutouts',
        tool: '1.0mm Corn Endmill &/or 30° V-Bit',
        depth: '-0.85 mm / side', feed: '200 mm/min', rpm: '10,000 RPM',
        instructions: 'Active mode: {breakaway_cfg.label}. Two evenly distributed ~2.0mm retention tabs along shortest edge with smooth tool-radius compensation.'
      }}
    }};

    function selectCircuitProject(pcbId) {{
      currentProject = pcbId;
      document.querySelectorAll('.proj-btn').forEach(btn => {{
        const active = (btn.id === 'proj-btn-' + pcbId);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? 'proj-btn px-3.5 py-1.5 text-xs font-semibold rounded-lg bg-blue-600 text-white shadow-sm cursor-pointer transition'
          : 'proj-btn px-3.5 py-1.5 text-xs font-semibold rounded-lg bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70 cursor-pointer transition';
      }});
      updateCircuitView();
    }}

    function selectCircuitStep(stepName) {{
      currentStep = stepName;
      circuitMirrorEnabled = (
        stepName === 'Step4_Bottom_Copper' ||
        stepName === 'Step5_Solder_Mask_Back' ||
        stepName === 'Step6_Silkscreen_Back'
      );
      document.querySelectorAll('.step-btn').forEach(btn => {{
        const active = (btn.id === 'step-btn-' + stepName);
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      }});
      updateCircuitView();
    }}

    function setCircuitSide(side) {{
      circuitSide = side;
      updateCircuitView();
    }}

    function toggleCircuitMirror() {{
      circuitMirrorEnabled = !circuitMirrorEnabled;
      updateCircuitView();
    }}

    function updateCircuitView() {{
      const isVias = (currentStep === 'Step2_Vias');

      const mirrorWrap = document.getElementById('circuit-mirror-wrap');
      const mirrorBtn = document.getElementById('circuit-mirror-btn');
      if (mirrorWrap) mirrorWrap.style.display = isVias ? 'none' : 'inline-flex';
      if (mirrorBtn) {{
        mirrorBtn.setAttribute('aria-pressed', circuitMirrorEnabled ? 'true' : 'false');
        mirrorBtn.innerText = circuitMirrorEnabled ? 'Mirror: On' : 'Mirror: Off';
        mirrorBtn.className = circuitMirrorEnabled
          ? 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-violet-600 hover:bg-violet-500 text-white border border-violet-400/60 shadow-sm cursor-pointer transition'
          : 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-slate-800/90 hover:bg-slate-700 text-slate-300 border border-slate-700 cursor-pointer transition';
      }}

      const img = document.getElementById('circuit-svg-img');
      const viasCard = document.getElementById('circuit-vias-spec-card');
      const dMeta = projectDrills[currentProject] || {{ total_holes: 0, via_count: 0, tools: [] }};

      if (isVias) {{
        if (img) img.style.display = 'none';
        if (viasCard) {{
          viasCard.style.display = 'flex';
          const vc = document.getElementById('via-spec-count');
          if (vc) vc.innerText = `${{dMeta.via_count}} Via Holes (0.30 mm)`;
          const vp = document.getElementById('via-spec-project');
          if (vp) vp.innerText = currentProject;
        }}
      }} else {{
        if (viasCard) viasCard.style.display = 'none';
        const base = currentStep;
        const suffix = circuitMirrorEnabled ? '_Mirrored' : '';
        const svgPath = `${{imgPrefix}}Circuit_${{currentProject}}_${{base}}${{suffix}}.svg`;
        if (img) {{
          img.style.display = 'block';
          img.src = svgPath;
        }}
      }}

      const info = stepInfo[currentStep] || {{}};
      document.getElementById('card-step-title').innerText = info.title || currentStep;
      document.getElementById('card-tool').innerText = info.tool || '-';
      document.getElementById('card-depth').innerText = info.depth || '-';
      document.getElementById('card-feed').innerText = info.feed || '-';
      document.getElementById('card-rpm').innerText = info.rpm || '-';
      document.getElementById('card-instructions').innerText = info.instructions || '-';

      const drillPanel = document.getElementById('card-drill-breakdown');
      const drillChips = document.getElementById('card-drill-chips');
      if (drillPanel && drillChips && dMeta) {{
        const showDrills = (currentStep === 'Step1_Drills' || currentStep === 'Composite_Stackup');
        drillPanel.style.display = showDrills ? 'block' : 'none';
        if (showDrills) {{
          document.getElementById('card-drill-total').innerText = `${{dMeta.total_holes}} holes / ${{dMeta.tools.length}} sizes`;
          drillChips.innerHTML = dMeta.tools.map(t => `
            <span class="inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-slate-900 border border-slate-800 text-[11px] font-mono text-slate-200">
              <span class="w-2.5 h-2.5 rounded-full border border-white/60" style="background:${{t.color}}"></span>
              <span>${{t.dia.toFixed(2)}}mm</span>
              <span class="text-slate-400">(&times;${{t.count}})</span>
            </span>
          `).join('');
        }}
      }}
    }}

    // -------------------------------------------------------------------
    // Section 2: Individual Manufactured Unit View (Front Side / Back Side)
    // -------------------------------------------------------------------
    let unitFilterProject = 'ALL';
    let filteredUnits = [...allUnitRecords];
    let selectedUnitId = allUnitRecords.length ? allUnitRecords[0].unit_id : '';
    let unitViewSide = 'front';       // 'front' | 'back'
    let unitMirrorEnabled = false;

    function filterUnitSubmenu(pcbId) {{
      unitFilterProject = pcbId;
      document.querySelectorAll('.unit-filter-btn').forEach(btn => {{
        const active = (btn.id === 'unit-filter-' + pcbId);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? 'unit-filter-btn px-3.5 py-1.5 text-xs font-semibold rounded-lg bg-blue-600 text-white shadow-sm cursor-pointer transition'
          : 'unit-filter-btn px-3.5 py-1.5 text-xs font-semibold rounded-lg bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70 cursor-pointer transition';
      }});
      filteredUnits = (pcbId === 'ALL')
        ? [...allUnitRecords]
        : allUnitRecords.filter(u => u.pcb_id === pcbId);

      if (!filteredUnits.some(u => u.unit_id === selectedUnitId) && filteredUnits.length) {{
        selectedUnitId = filteredUnits[0].unit_id;
      }}
      renderUnitSubmenu();
      renderSelectedUnit();
    }}

    function setUnitSide(side) {{
      unitViewSide = side;
      unitMirrorEnabled = (side === 'back');
      renderSelectedUnit();
    }}

    function toggleUnitMirror() {{
      unitMirrorEnabled = !unitMirrorEnabled;
      renderSelectedUnit();
    }}

    function renderUnitSubmenu() {{
      const listEl = document.getElementById('unit-submenu-list');
      const countEl = document.getElementById('unit-submenu-count');
      if (countEl) countEl.innerText = `${{filteredUnits.length}} unit(s)`;
      if (!listEl) return;

      listEl.innerHTML = filteredUnits.map((u, idx) => {{
        const active = (u.unit_id === selectedUnitId);
        const halfCls = u.half === 'front'
          ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
          : 'bg-violet-500/15 text-violet-300 border-violet-500/30';
        return `
          <button type="button" onclick="selectUnit('${{u.unit_id}}')" aria-current="${{active ? 'true' : 'false'}}"
                  class="submenu-item ${{active ? 'active' : ''}} w-full text-left p-2.5 rounded-xl border border-slate-800/90 bg-[#0b101b] hover:border-slate-600 transition cursor-pointer flex items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="flex items-center gap-1.5">
                <span class="text-[11px] font-mono text-slate-500">#${{idx + 1}}</span>
                <span class="text-xs font-mono font-semibold text-amber-300 truncate">${{u.unit_id}}</span>
              </div>
              <div class="text-[11px] text-slate-400 truncate mt-0.5">${{u.project_name}} &bull; S0${{u.sheet_num}} &bull; ${{u.rotation_deg}}&deg;</div>
            </div>
            <span class="shrink-0 px-1.5 py-0.5 text-[10px] font-mono rounded border ${{halfCls}}">${{u.half_label}}</span>
          </button>
        `;
      }}).join('');
    }}

    function selectUnit(unitId) {{
      selectedUnitId = unitId;
      renderUnitSubmenu();
      renderSelectedUnit();
    }}

    function stepUnit(delta) {{
      if (!filteredUnits.length) return;
      const curIdx = Math.max(0, filteredUnits.findIndex(u => u.unit_id === selectedUnitId));
      const nextIdx = (curIdx + delta + filteredUnits.length) % filteredUnits.length;
      selectedUnitId = filteredUnits[nextIdx].unit_id;
      renderUnitSubmenu();
      renderSelectedUnit();
    }}

    function renderSelectedUnit() {{
      const idx = filteredUnits.findIndex(u => u.unit_id === selectedUnitId);
      const u = idx >= 0 ? filteredUnits[idx] : filteredUnits[0];
      if (!u) return;

      document.querySelectorAll('.unit-side-btn').forEach(btn => {{
        const active = (btn.id === 'unit-side-' + unitViewSide);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? `unit-side-btn px-3 py-1 text-xs font-semibold rounded-md ${{unitViewSide === 'back' ? 'bg-violet-600' : 'bg-blue-600'}} text-white cursor-pointer transition`
          : 'unit-side-btn px-3 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer transition';
      }});

      const uMirBtn = document.getElementById('unit-mirror-btn');
      if (uMirBtn) {{
        uMirBtn.setAttribute('aria-pressed', unitMirrorEnabled ? 'true' : 'false');
        uMirBtn.innerText = unitMirrorEnabled ? 'Mirror: On' : 'Mirror: Off';
        uMirBtn.className = unitMirrorEnabled
          ? 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-violet-600 text-white border border-violet-400/60 cursor-pointer transition'
          : 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-slate-800 text-slate-300 border border-slate-700 hover:text-white cursor-pointer transition';
      }}

      let svgFile = u.svg_front;
      if (unitViewSide === 'front') {{
        svgFile = unitMirrorEnabled ? u.svg_front_mirrored : u.svg_front;
      }} else {{
        svgFile = unitMirrorEnabled ? u.svg_back_mirrored : u.svg_back;
      }}

      document.getElementById('unit-stage-title').innerText = u.unit_id;
      document.getElementById('unit-stage-pcb').innerText = u.pcb_id;
      document.getElementById('unit-stage-project').innerText = u.project_name;
      document.getElementById('unit-stage-pos').innerText = `Unit ${{idx + 1}} of ${{filteredUnits.length}}`;
      document.getElementById('unit-stage-img').src = `${{imgPrefix}}${{svgFile}}`;
      document.getElementById('unit-stage-img').alt = `${{u.unit_id}} (${{unitViewSide}} side) preview`;

      const sidePill = document.getElementById('unit-stage-side');
      if (sidePill) {{
        const sideDesc = unitViewSide === 'back'
          ? `BACK SIDE (${{unitMirrorEnabled ? 'MIRRORED' : 'UNMIRRORED'}})`
          : `FRONT SIDE${{unitMirrorEnabled ? ' (MIRRORED)' : ''}}`;
        sidePill.innerText = sideDesc;
        sidePill.className = unitViewSide === 'back'
          ? 'px-2.5 py-0.5 text-[11px] font-mono font-semibold rounded-md border bg-violet-500/20 text-violet-200 border-violet-500/40'
          : 'px-2.5 py-0.5 text-[11px] font-mono font-semibold rounded-md border bg-sky-500/15 text-sky-200 border-sky-500/40';
      }}

      const halfBadge = document.getElementById('unit-stage-half');
      halfBadge.innerText = u.half_label;
      halfBadge.className = u.half === 'front'
        ? 'px-2.5 py-0.5 text-[11px] font-mono font-semibold rounded-md border bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
        : 'px-2.5 py-0.5 text-[11px] font-mono font-semibold rounded-md border bg-amber-500/15 text-amber-300 border-amber-500/30';

      document.getElementById('unit-spec-size').innerText = `${{u.pcb_w}} × ${{u.pcb_h}} mm`;
      document.getElementById('unit-spec-sheet').innerText = `Sheet 0${{u.sheet_num}} (${{u.half_label}})`;
      document.getElementById('unit-spec-rot').innerText = `${{u.rotation_deg}}°`;
      document.getElementById('unit-spec-origin').innerText = `X ${{u.x}}, Y ${{u.y}} mm`;
      document.getElementById('unit-spec-tag').innerText = `${{u.attach_side}} (${{u.shortest_edge}} mm)`;
      document.getElementById('unit-spec-seam').innerText = u.tab_summary;
      document.getElementById('unit-spec-drills').innerText = `${{u.drill_holes}} holes`;
    }}

    function jumpToUnit(unitId) {{
      if (unitFilterProject !== 'ALL') filterUnitSubmenu('ALL');
      selectUnit(unitId);
      const sec = document.getElementById('section-units');
      if (sec) sec.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    }}

    // -------------------------------------------------------------------
    // Section 3: Sheet-Wise Inspection View (Front / Mirrored Back Toggle)
    // -------------------------------------------------------------------
    function selectSheet(num) {{
      document.querySelectorAll('.sheet-content').forEach(el => el.style.display = 'none');
      document.querySelectorAll('.sheet-tab-btn').forEach(btn => {{
        const active = (btn.id === 'tab-btn-' + num);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
        btn.className = active
          ? 'sheet-tab-btn px-4 py-2.5 text-xs sm:text-sm font-semibold rounded-xl border transition-all cursor-pointer bg-blue-600/20 border-blue-500/60 text-blue-300 shadow-sm'
          : 'sheet-tab-btn px-4 py-2.5 text-xs sm:text-sm font-semibold rounded-xl border transition-all cursor-pointer bg-[#0d121d] border-slate-800 text-slate-400 hover:text-slate-100 hover:border-slate-700';
      }});
      const panel = document.getElementById('sheet-panel-' + num);
      if (panel) panel.style.display = 'block';
    }}

    const svgCacheBust = '?v={svg_v}';

    function setSheetSide(num, side) {{
      const sPad = String(num).padStart(2, '0');
      const img = document.getElementById('sheet-img-' + num);
      if (img) {{
        img.src = (side === 'back'
          ? `${{imgPrefix}}Sheet${{sPad}}_BackSide_Mirrored_Blueprint.svg`
          : `${{imgPrefix}}Sheet${{sPad}}_Overview_Panel_Blueprint.svg`) + svgCacheBust;
      }}
      document.querySelectorAll(`.sheet-side-btn-${{num}}`).forEach(btn => {{
        const active = (btn.id === `sheet-side-${{num}}-${{side}}`);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? `sheet-side-btn-${{num}} px-3 py-1 text-xs font-semibold rounded-md ${{side === 'back' ? 'bg-violet-600' : 'bg-blue-600'}} text-white transition cursor-pointer`
          : `sheet-side-btn-${{num}} px-3 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white transition cursor-pointer`;
      }});
    }}

    function setSheetZoom(mode) {{
      document.querySelectorAll('.sheet-zoom-btn').forEach(btn => {{
        const active = (btn.id === 'sheet-zoom-' + mode);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? 'sheet-zoom-btn px-3 py-1 text-xs font-semibold rounded-md bg-blue-600 text-white cursor-pointer transition'
          : 'sheet-zoom-btn px-3 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer transition';
      }});
      document.querySelectorAll('.sheet-preview-img').forEach(img => {{
        if (mode === 'fit') {{
          img.style.maxHeight = '760px';
          img.style.width = 'auto';
        }} else if (mode === 'full') {{
          img.style.maxHeight = 'none';
          img.style.width = '100%';
        }} else if (mode === 'zoom') {{
          img.style.maxHeight = 'none';
          img.style.width = '145%';
        }}
      }});
    }}

    // -------------------------------------------------------------------
    // Section 4: CNC Bed & Dual-Sided Milling View (Tool-by-Tool)
    // -------------------------------------------------------------------
    let bedSheet = 1;
    let bedSideFilter = 'ALL';    // ALL | top | bottom
    let bedHalfFilter = 'ALL';    // ALL | front | back
    let filteredBedOps = [];
    let selectedBedOpId = '';

    function selectBedSheet(sNum) {{
      bedSheet = sNum;
      document.querySelectorAll('.bed-sheet-btn').forEach(btn => {{
        const active = (btn.id === 'bed-sheet-' + sNum);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? 'bed-sheet-btn px-3 py-1.5 text-xs font-semibold rounded-lg bg-blue-600 text-white cursor-pointer transition'
          : 'bed-sheet-btn px-3 py-1.5 text-xs font-semibold rounded-lg bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70 cursor-pointer transition';
      }});
      refreshBedOps();
    }}

    function setBedSideFilter(side) {{
      bedSideFilter = side;
      document.querySelectorAll('.bed-side-btn').forEach(btn => {{
        const active = (btn.id === 'bed-side-' + side);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        const activeBg = side === 'bottom' ? 'bg-violet-600' : 'bg-blue-600';
        btn.className = active
          ? `bed-side-btn px-3 py-1 text-xs font-semibold rounded-md ${{activeBg}} text-white cursor-pointer transition`
          : 'bed-side-btn px-3 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer transition';
      }});
      refreshBedOps();
    }}

    function setBedHalfFilter(half) {{
      bedHalfFilter = half;
      document.querySelectorAll('.bed-half-btn').forEach(btn => {{
        const active = (btn.id === 'bed-half-' + half);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? 'bed-half-btn px-3 py-1 text-xs font-semibold rounded-md bg-emerald-600 text-white cursor-pointer transition'
          : 'bed-half-btn px-3 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer transition';
      }});
      refreshBedOps();
    }}

    function refreshBedOps() {{
      const rawOps = bedOperationsBySheet[String(bedSheet)] || [];
      filteredBedOps = rawOps.filter(op => {{
        if (bedSideFilter !== 'ALL' && op.board_side !== bedSideFilter) return false;
        if (bedHalfFilter !== 'ALL' && op.bed_half !== bedHalfFilter) return false;
        return true;
      }});
      if (!filteredBedOps.some(op => op.op_id === selectedBedOpId) && filteredBedOps.length) {{
        selectedBedOpId = filteredBedOps[0].op_id;
      }}
      renderBedSubmenu();
      renderSelectedBedOp();
    }}

    function renderBedSubmenu() {{
      const el = document.getElementById('bed-ops-submenu');
      const cntEl = document.getElementById('bed-ops-count');
      if (cntEl) cntEl.innerText = `${{filteredBedOps.length}} tool ops`;
      if (!el) return;
      if (!filteredBedOps.length) {{
        el.innerHTML = '<div class="p-4 text-xs text-slate-400 text-center">No CNC operations match this filter combination.</div>';
        return;
      }}
      el.innerHTML = filteredBedOps.map(op => {{
        const active = (op.op_id === selectedBedOpId);
        const isPinDrill = op.step_code === 'Step0P';
        const isPinVerify = op.step_code === 'Step0V';
        const isEdgeDrill = op.step_code === 'Step1E';
        const specialBadge = isPinDrill
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-teal-500/20 text-teal-300 border border-teal-500/40">Pin Drill</span>'
          : (isPinVerify
            ? '<span class="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-fuchsia-500/20 text-fuchsia-300 border border-fuchsia-500/40">4-Pt Clamp</span>'
            : (isEdgeDrill
              ? '<span class="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-orange-500/20 text-orange-300 border border-orange-500/40">Edge Drills</span>'
              : ''));
        const sideBadge = isPinVerify
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-violet-500/20 text-violet-300 border border-violet-500/40">CORRECT + FLIPPED</span>'
          : (op.mirrored
            ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-violet-500/20 text-violet-300 border border-violet-500/40">BACK SIDE (MIRROR)</span>'
            : '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-sky-500/15 text-sky-300 border border-sky-500/30">FRONT SIDE</span>');
        const halfBadge = op.bed_half === 'front'
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">Front Bed Half</span>'
          : '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-amber-500/15 text-amber-300 border border-amber-500/30">Back Bed Half</span>';
        const serpBadge = op.started_back_same_tool
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-cyan-500/20 text-cyan-300 border border-cyan-500/40">BACK FIRST (SERPENTINE)</span>'
          : '';
        const idleBorder = isPinDrill
          ? 'border-teal-500/40 bg-teal-950/20'
          : (isPinVerify
            ? 'border-fuchsia-500/40 bg-fuchsia-950/20'
            : (isEdgeDrill
              ? 'border-orange-500/40 bg-orange-950/20'
              : 'border-slate-800/90 bg-[#0b101b]'));
        return `
          <button type="button" onclick="selectBedOp('${{op.op_id}}')" aria-current="${{active ? 'true' : 'false'}}"
                  class="submenu-item ${{active ? 'active' : ''}} w-full text-left p-2.5 rounded-xl border ${{idleBorder}} hover:border-slate-600 transition cursor-pointer">
            <div class="flex items-center justify-between gap-2">
              <span class="text-xs font-mono font-semibold text-slate-100">Op #${{String(op.seq).padStart(2, '0')}} &bull; ${{op.tool_name}}</span>
            </div>
            <div class="text-[11px] text-slate-400 mt-0.5 truncate">${{op.step_title}}</div>
            <div class="flex flex-wrap items-center gap-1 mt-1.5">
              ${{specialBadge}} ${{sideBadge}} ${{halfBadge}} ${{serpBadge}}
            </div>
          </button>
        `;
      }}).join('');
    }}

    function selectBedOp(opId) {{
      selectedBedOpId = opId;
      renderBedSubmenu();
      renderSelectedBedOp();
    }}

    function stepBedOp(delta) {{
      if (!filteredBedOps.length) return;
      const curIdx = Math.max(0, filteredBedOps.findIndex(op => op.op_id === selectedBedOpId));
      const nextIdx = (curIdx + delta + filteredBedOps.length) % filteredBedOps.length;
      selectedBedOpId = filteredBedOps[nextIdx].op_id;
      renderBedSubmenu();
      renderSelectedBedOp();
    }}

    function renderSelectedBedOp() {{
      const idx = filteredBedOps.findIndex(op => op.op_id === selectedBedOpId);
      const op = idx >= 0 ? filteredBedOps[idx] : filteredBedOps[0];
      if (!op) return;

      document.getElementById('bed-op-counter').innerText = `Op ${{idx + 1}} of ${{filteredBedOps.length}} (Seq #${{op.seq}})`;
      document.getElementById('bed-op-title').innerText = `${{op.step_title}} — ${{op.tool_name}}`;
      document.getElementById('bed-op-action').innerText = op.shift_action;
      document.getElementById('bed-op-img').src = `${{imgPrefix}}${{op.svg_file}}${{svgCacheBust}}`;
      document.getElementById('bed-op-img').alt = `${{op.step_title}} CNC Bed Setup`;

      const mirrorPill = document.getElementById('bed-mirror-pill');
      if (op.step_code === 'Step0V') {{
        mirrorPill.innerText = 'BOTH SIDES: CORRECT (FRONT) + FLIPPED (BACK)';
        mirrorPill.className = 'px-2.5 py-1 text-[11px] font-mono font-semibold rounded-md bg-fuchsia-500/20 text-fuchsia-200 border border-fuchsia-500/40';
      }} else if (op.mirrored) {{
        mirrorPill.innerText = 'BACK SIDE: MIRRORED HORIZONTALLY ALONG Y-AXIS';
        mirrorPill.className = 'px-2.5 py-1 text-[11px] font-mono font-semibold rounded-md bg-violet-500/20 text-violet-200 border border-violet-500/40';
      }} else {{
        mirrorPill.innerText = 'TOP SIDE: DIRECT ORIENTATION (UNMIRRORED)';
        mirrorPill.className = 'px-2.5 py-1 text-[11px] font-mono font-semibold rounded-md bg-sky-500/15 text-sky-200 border border-sky-500/40';
      }}

      document.getElementById('bed-spec-tool').innerText = op.tool_name;
      document.getElementById('bed-spec-depth').innerText = `${{op.depth_mm.toFixed(2)}} mm (Feed ${{op.feed_mm_min}} / ${{op.spindle_rpm}} RPM)`;
      document.getElementById('bed-spec-yshift').innerText = op.bed_half === 'front' ? 'FRONT HALF (0.0 mm)' : `BACK HALF (-${{op.y_shift_mm.toFixed(1)}} mm Y-Shift)`;
      document.getElementById('bed-spec-bounds').innerText = `X[${{op.bounds_x[0]}}..${{op.bounds_x[1]}}] Y[${{op.bounds_y[0]}}..${{op.bounds_y[1]}}] mm`;
      document.getElementById('bed-spec-gcode').innerText = op.gcode_file;
      document.getElementById('bed-spec-stats').innerText = op.stats_label;
    }}

    // -------------------------------------------------------------------
    // Section 5: Checklist interactive persistence
    // -------------------------------------------------------------------
    let checklistState = {json.dumps(chk_items)};

    function filterChecklistCat(cat) {{
      document.querySelectorAll('.chk-cat-btn').forEach(btn => {{
        const active = (btn.dataset.cat === cat);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.className = active
          ? 'chk-cat-btn px-3 py-1 text-xs font-semibold rounded-lg bg-blue-600 text-white cursor-pointer transition'
          : 'chk-cat-btn px-3 py-1 text-xs font-semibold rounded-lg bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70 cursor-pointer transition';
      }});
      document.querySelectorAll('.chk-row').forEach(row => {{
        row.style.display = (cat === 'ALL' || row.dataset.chkCat === cat) ? 'flex' : 'none';
      }});
    }}

    function toggleChecklistItem(itemId, isChecked) {{
      if (checklistState[itemId]) {{
        checklistState[itemId].checked = isChecked;
      }}
      const lbl = document.getElementById('label-' + itemId);
      if (lbl) {{
        lbl.classList.toggle('line-through', isChecked);
        lbl.classList.toggle('text-slate-500', isChecked);
        lbl.classList.toggle('text-slate-100', !isChecked);
      }}
      updateChecklistProgress();
      saveChecklistToDisk();
    }}

    function resetChecklist() {{
      Object.keys(checklistState).forEach(k => {{
        checklistState[k].checked = false;
        const cb = document.getElementById(k);
        if (cb) cb.checked = false;
        const lbl = document.getElementById('label-' + k);
        if (lbl) {{
          lbl.classList.remove('line-through', 'text-slate-500');
          lbl.classList.add('text-slate-100');
        }}
      }});
      updateChecklistProgress();
      saveChecklistToDisk();
    }}

    function updateChecklistProgress() {{
      const keys = Object.keys(checklistState);
      const total = keys.length || 1;
      const checkedCount = Object.values(checklistState).filter(item => item.checked).length;
      const pct = Math.round((checkedCount / total) * 100);
      document.getElementById('chk-progress-bar').style.width = pct + '%';
      document.getElementById('chk-progress-text').innerText = `${{checkedCount}} / ${{keys.length}} Completed (${{pct}}%)`;
    }}

    async function saveChecklistToDisk() {{
      const payload = {{
        updated_at: new Date().toISOString(),
        checklist_version: "1.0",
        items: checklistState
      }};
      try {{
        localStorage.setItem('pcb_checklist_state', JSON.stringify(payload));
        fetch('/api/save_checklist', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(payload)
        }}).catch(() => {{}});
      }} catch (e) {{}}
    }}

    // -------------------------------------------------------------------
    // Section: Multi-Machine CNC Dispatcher & Wireless / Serial Transfer Station
    // -------------------------------------------------------------------
    let selectedMachineId = {json.dumps(eff_mid)};
    let dispatchMachinesList = [];
    let activeMachineProfile = INITIAL_MACHINE_PROFILE && INITIAL_MACHINE_PROFILE.machine_id ? INITIAL_MACHINE_PROFILE : null;
    let fluidncTargetIp = '{svg_escape(eff_ip)}';

    function machineQuerySuffix(hasExistingQuery = false) {{
      if (!selectedMachineId) return '';
      return `${{hasExistingQuery ? '&' : '?'}}machine_id=${{encodeURIComponent(selectedMachineId)}}`;
    }}

    function getSelectedMachinePayload(extra = {{}}) {{
      const p = {{ ip: fluidncTargetIp, ...extra }};
      if (selectedMachineId) p.machine_id = selectedMachineId;
      if (activeMachineProfile?.net_port) p.net_port = activeMachineProfile.net_port;
      if (activeMachineProfile?.firmware) p.firmware = activeMachineProfile.firmware;
      return p;
    }}

    function updateDispatchTransportOptions(allowedList, selectedMode) {{
      const sel = document.getElementById('cnc-transport-select');
      if (!sel) return;
      const labels = {{
        auto: 'Auto (Network / USB)',
        ws: 'WS Proxy (Wi-Fi)',
        usb: 'USB Serial',
        tcp: 'Raw TCP Socket',
        telnet: 'HTTP / Telnet',
        http: 'HTTP API (Moonraker)'
      }};
      const list = (Array.isArray(allowedList) && allowedList.length) ? allowedList : ['auto', 'ws', 'usb', 'telnet'];
      const target = list.includes(selectedMode) ? selectedMode : list[0];
      sel.innerHTML = list.map(m => `<option value="${{m}}" class="bg-slate-950 text-slate-100" ${{m === target ? 'selected' : ''}}>${{labels[m] || m.toUpperCase()}}</option>`).join('');
    }}

    function syncDispatchToolbarForFirmware(prof) {{
      const fw = prof?.firmware || 'fluidnc';
      const fwm = prof?.firmware_info || {{}};
      const btnHome = document.getElementById('btn-dispatch-home');
      const btnUnlock = document.getElementById('btn-dispatch-unlock');
      const btnZero = document.getElementById('btn-dispatch-zero');
      if (btnHome) btnHome.setAttribute('data-tip', `Home Machine (${{fwm.home_cmd || (fw === 'fluidnc' || fw === 'grbl' ? '$H' : 'G28')}})`);
      if (btnUnlock) btnUnlock.setAttribute('data-tip', `Unlock / Clear Fault (${{fwm.unlock_cmd || (fw === 'marlin' ? 'M999' : (fw === 'klipper' ? 'FIRMWARE_RESTART' : '$X'))}})`);
      if (btnZero) btnZero.setAttribute('data-tip', fw === 'marlin' || fw === 'klipper' ? 'Zero Work XYZ (G92 X0 Y0 Z0)' : 'Zero Work XYZ (G10 L20)');
    }}

    function updateActiveMachineConfigReadout(prof) {{
      if (!prof) return;
      const ip = prof.host || fluidncTargetIp;
      const port = Number(prof.net_port || (prof.firmware === 'klipper' ? 7125 : 80));
      const fwLbl = (prof.firmware || 'fluidnc').toUpperCase();
      const tr = (prof.transport || 'auto').toUpperCase();
      const ep = prof.transport === 'usb'
        ? `USB ${{prof.serial_port || 'auto'}} @ ${{prof.baudrate || 115200}}`
        : `${{ip}}${{(prof.firmware === 'klipper' || (port !== 80 && port > 0)) ? ':' + port : ''}}`;
      const wa = prof.work_area || {{}};
      const zp = prof.z_probe || {{}};

      const hdrMeta = document.getElementById('cam-hdr-machine-meta');
      if (hdrMeta) {{
        hdrMeta.innerText = `${{prof.name}} · {len(sheets)}S · {total_units}U · ${{Math.round(wa.bed_travel_x_mm ?? cncBedTravelX)}}×${{Math.round(wa.bed_travel_y_mm ?? cncBedTravelY)}}mm`;
      }}
      const hdrZ = document.getElementById('cam-hdr-zswitch');
      if (hdrZ) {{
        const zTxt = zp.enabled === false
          ? 'Z-Probe Switch Disabled for this machine'
          : `Z-Switch Keep-Out (${{prof.name}}): X${{Number(zp.x_mm ?? 272.001).toFixed(1)}} Y${{Number(zp.y_mm ?? 135.002).toFixed(1)}}mm`;
        hdrZ.setAttribute('data-tip', zTxt);
      }}
      const hdrLink = document.getElementById('cam-hdr-controller-link');
      const hdrIp = document.getElementById('cam-hdr-ip-label');
      const protoHost = prof.firmware === 'klipper' || (port !== 80 && port > 0) ? `${{ip}}:${{port}}` : ip;
      if (hdrLink) {{
        hdrLink.href = `http://${{protoHost}}`;
        hdrLink.setAttribute('data-tip', `${{prof.name}} (${{fwLbl}}) — Open Controller WebUI`);
      }}
      if (hdrIp) {{
        hdrIp.innerText = prof.transport === 'usb' ? `${{prof.name}} · USB` : `${{prof.name}} · ${{protoHost}}`;
      }}
      const embTitle = document.getElementById('fluidnc-embedded-title');
      if (embTitle) embTitle.innerText = `${{fwLbl}} Controller`;
      const ipWrap = document.getElementById('cnc-ip-wrap');
      if (ipWrap) ipWrap.setAttribute('data-tip', `${{prof.name}} (${{fwLbl}}) Host IP`);

      const strip = document.getElementById('dispatch-machine-config-strip');
      if (strip) {{
        const planTag = prof.process_plan_id ? `Plan ${{prof.process_plan_id}}` : 'Standard Plan';
        const zpStr = zp.enabled === false ? 'Probe Off' : `Z-Probe X${{Number(zp.x_mm ?? 272).toFixed(1)}} Y${{Number(zp.y_mm ?? 135).toFixed(1)}}`;
        strip.innerHTML = `
          <span class="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-amber-200 font-semibold">${{prof.name}} (${{fwLbl}})</span>
          <span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700/80 text-cyan-300">Link: ${{tr}} · ${{ep}}</span>
          <span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700/80 text-slate-300">Bed ${{wa.bed_travel_x_mm ?? 275}}×${{wa.bed_travel_y_mm ?? 170}}mm · Safe Mill ${{wa.bed_milling_x_mm ?? 260}}×${{wa.bed_milling_y_mm ?? 165}}mm · Split Y${{wa.y_split_threshold_mm ?? 165}}mm</span>
          <span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700/80 text-slate-300">Max ${{wa.spindle_max_rpm ?? 10000}} RPM · ${{zpStr}} · ${{planTag}}</span>
        `;
      }}
    }}

    function runDispatchQuickAction(kind) {{
      const fw = activeMachineProfile?.firmware || 'fluidnc';
      const fwm = activeMachineProfile?.firmware_info || {{}};
      if (kind === 'home') return sendFluidNCRealtime(fwm.home_cmd || ((fw === 'marlin' || fw === 'klipper') ? 'G28' : '$H'));
      if (kind === 'unlock') return sendFluidNCRealtime(fwm.unlock_cmd || (fw === 'marlin' ? 'M999' : (fw === 'klipper' ? 'FIRMWARE_RESTART' : '$X')));
      if (kind === 'zero') return sendFluidNCRealtime((fw === 'marlin' || fw === 'klipper') ? 'G92 X0 Y0 Z0' : 'G10 L20 P1 X0 Y0 Z0');
    }}

    async function loadDispatchMachines() {{
      const sel = document.getElementById('cnc-machine-select');
      if (!window.location.protocol.startsWith('http')) return false;
      try {{
        const res = await fetch(`${{getApiBase()}}/api/machines?probe=0`, {{ cache: 'no-store' }});
        if (!res.ok) return false;
        const data = await res.json();
        dispatchMachinesList = data.machines || [];
        if (sel && dispatchMachinesList.length) {{
          const params = new URLSearchParams(window.location.search);
          const urlMid = (params.get('machine_id') || '').trim();
          const jobMid = (window.JOB_ASSIGNED_MACHINE_ID || '').trim();
          const savedMid = localStorage.getItem('kiblocks_dispatch_machine') || '';
          const preferred = urlMid || jobMid || data.default_machine_id || savedMid || dispatchMachinesList[0].machine_id;
          const validMid = dispatchMachinesList.some(m => (m.machine_id || m._id) === preferred)
            ? preferred
            : (dispatchMachinesList[0].machine_id || dispatchMachinesList[0]._id);
          sel.innerHTML = dispatchMachinesList.map(m => {{
            const mid = m.machine_id || m._id;
            const fwLbl = (m.firmware || 'fluidnc').toUpperCase();
            const ep = m.transport === 'usb'
              ? `USB ${{m.serial_port || 'auto'}}`
              : `${{m.host || 'localhost'}}${{(m.firmware === 'klipper' || (m.net_port && Number(m.net_port) !== 80)) ? ':' + m.net_port : ''}}`;
            return `<option value="${{mid}}" class="bg-slate-950 text-slate-100" ${{mid === validMid ? 'selected' : ''}}>${{m.name}} (${{fwLbl}} · ${{ep}})</option>`;
          }}).join('');
          await onDispatchMachineChange(validMid, {{ skipConnect: true, skipParentSync: true }});
          return true;
        }}
      }} catch (e) {{}}
      return false;
    }}

    async function onDispatchMachineChange(mid, opts = {{}}) {{
      selectedMachineId = (mid || '').trim();
      const sel = document.getElementById('cnc-machine-select');
      if (sel && selectedMachineId) sel.value = selectedMachineId;
      try {{ if (selectedMachineId) localStorage.setItem('kiblocks_dispatch_machine', selectedMachineId); }} catch (e) {{}}
      const prof = dispatchMachinesList.find(m => (m.machine_id || m._id) === selectedMachineId) || null;
      activeMachineProfile = prof;
      if (prof) {{
        fluidncTargetIp = prof.host || fluidncTargetIp;
        try {{ localStorage.removeItem('fluidnc_ip'); }} catch (e) {{}}
        const ipInput = document.getElementById('fluidnc-ip-input');
        if (ipInput) ipInput.value = fluidncTargetIp;
        const port = Number(prof.net_port || (prof.firmware === 'klipper' ? 7125 : 80));
        const protoHost = (prof.firmware === 'klipper' || (port !== 80 && port > 0)) ? `${{fluidncTargetIp}}:${{port}}` : fluidncTargetIp;
        const link = document.getElementById('fluidnc-open-link');
        if (link) link.href = `http://${{protoHost}}`;
        const frameLink = document.getElementById('fluidnc-frame-external-link');
        if (frameLink) frameLink.href = `http://${{protoHost}}`;
        const ipLabel = document.getElementById('fluidnc-embedded-ip-label');
        if (ipLabel) ipLabel.innerText = protoHost;

        const wa = prof.work_area || {{}};
        if (wa.bed_travel_x_mm) cncBedTravelX = Number(wa.bed_travel_x_mm);
        if (wa.bed_travel_y_mm) cncBedTravelY = Number(wa.bed_travel_y_mm);
        if (wa.bed_milling_x_mm) cncBedMillingX = Number(wa.bed_milling_x_mm);
        if (prof.z_probe) bedZSwitch = {{ ...bedZSwitch, ...prof.z_probe }};
        updateActiveMachineConfigReadout(prof);

        const fwInfo = prof.firmware_info || {{}};
        updateDispatchTransportOptions(fwInfo.transports, prof.transport || fwInfo.default_transport || 'auto');
        updateBridgeControlVisibility(prof.transport || 'auto');

        const portSel = document.getElementById('cnc-usb-port-select');
        if (portSel && prof.serial_port) {{
          if (!Array.from(portSel.options).some(o => o.value === prof.serial_port)) {{
            const o = document.createElement('option');
            o.value = prof.serial_port;
            o.textContent = prof.serial_port;
            portSel.appendChild(o);
          }}
          portSel.value = prof.serial_port;
        }}
        const baudSel = document.getElementById('cnc-usb-baud-select');
        if (baudSel && prof.baudrate) baudSel.value = String(prof.baudrate);

        syncDispatchToolbarForFirmware(prof);
        if (prof.live) applyFluidNCStatusPayload(prof.live);
        if (typeof drawLiveBedToolCanvas === 'function') drawLiveBedToolCanvas(prof.live || lastLiveToolPos);
        if (typeof drawLiveStreamCanvas === 'function') drawLiveStreamCanvas();
      }}
      scanCNCUsbPorts();
      initBridgeEventStream();
      testFluidNCConnection();
      loadDispatchRoutines();

      if (!opts.skipParentSync && window.CAM_JOB_ID && selectedMachineId) {{
        window.JOB_ASSIGNED_MACHINE_ID = selectedMachineId;
        try {{
          await fetch(`${{getApiBase()}}/api/jobs/assign_machine`, {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ job_id: window.CAM_JOB_ID, machine_id: selectedMachineId }}),
          }});
          if (window.parent && window.parent !== window) {{
            window.parent.postMessage({{ type: 'job_machine_changed', job_id: window.CAM_JOB_ID, machine_id: selectedMachineId }}, '*');
          }}
        }} catch (e) {{}}
      }}
    }}

    window.addEventListener('message', async (ev) => {{
      if (ev.data && ev.data.type === 'select_machine' && ev.data.machine_id) {{
        const targetMid = String(ev.data.machine_id).trim();
        if (targetMid && targetMid !== selectedMachineId) {{
          if (!dispatchMachinesList.some(m => (m.machine_id || m._id) === targetMid)) {{
            await loadDispatchMachines();
          }}
          if (dispatchMachinesList.some(m => (m.machine_id || m._id) === targetMid)) {{
            await onDispatchMachineChange(targetMid, {{ skipConnect: true, skipParentSync: true }});
          }}
        }}
      }}
    }});
    let fluidncDispatcherSheet = '1';
    let fluidncDispatcherCat = 'ALL';
    let fluidncDispatcherSearch = '';
    const fluidncSentFiles = new Set();
    let dispatchDoneSet = new Set();
    try {{
      const savedDone = JSON.parse(localStorage.getItem('pcb_dispatch_done') || '[]');
      if (Array.isArray(savedDone)) dispatchDoneSet = new Set(savedDone);
    }} catch (e) {{}}

    function toggleDispatchDone(gcodeFile, checked) {{
      if (checked) dispatchDoneSet.add(gcodeFile);
      else dispatchDoneSet.delete(gcodeFile);
      try {{ localStorage.setItem('pcb_dispatch_done', JSON.stringify([...dispatchDoneSet])); }} catch (e) {{}}
      renderFluidNCDispatcher();
    }}

    function setAllDispatchDone(checked) {{
      const ops = getFilteredDispatcherOps();
      if (!ops.length) return [];
      const files = ops.map(op => op.gcode_file).filter(Boolean);
      files.forEach(gf => {{
        if (checked) dispatchDoneSet.add(gf);
        else dispatchDoneSet.delete(gf);
      }});
      try {{ localStorage.setItem('pcb_dispatch_done', JSON.stringify([...dispatchDoneSet])); }} catch (e) {{}}
      renderFluidNCDispatcher();
      if (typeof syncLiveDoneButton === 'function') syncLiveDoneButton();
      return files;
    }}

    function initFloatingTooltips() {{
      let tip = document.getElementById('ui-tooltip');
      if (!tip) {{
        tip = document.createElement('div');
        tip.id = 'ui-tooltip';
        document.body.appendChild(tip);
      }}
      let activeTarget = null;
      const show = (el) => {{
        const txt = el.getAttribute('data-tip');
        if (!txt) return;
        activeTarget = el;
        tip.textContent = txt;
        tip.style.opacity = '1';
        const r = el.getBoundingClientRect();
        const tw = tip.offsetWidth || 120;
        const th = tip.offsetHeight || 24;
        let top = r.top - th - 8;
        if (top < 6) top = r.bottom + 8;
        let left = r.left + r.width / 2 - tw / 2;
        left = Math.max(8, Math.min(window.innerWidth - tw - 8, left));
        tip.style.top = `${{top}}px`;
        tip.style.left = `${{left}}px`;
      }};
      const hide = () => {{
        activeTarget = null;
        tip.style.opacity = '0';
      }};
      document.addEventListener('mouseover', (e) => {{
        const el = e.target.closest && e.target.closest('[data-tip]');
        if (el) show(el);
      }});
      document.addEventListener('mouseout', (e) => {{
        if (activeTarget && (!e.relatedTarget || !activeTarget.contains(e.relatedTarget))) hide();
      }});
      document.addEventListener('scroll', hide, true);
    }}

    function getApiBase() {{
      return (window.location.protocol === 'file:') ? 'http://localhost:8088' : '';
    }}

    function updateFluidNCIp(newIp) {{
      const cleanIp = newIp.trim();
      if (!cleanIp) return;
      fluidncTargetIp = cleanIp;
      if (activeMachineProfile) activeMachineProfile.host = cleanIp;
      const port = Number(activeMachineProfile?.net_port || (activeMachineProfile?.firmware === 'klipper' ? 7125 : 80));
      const protoHost = (activeMachineProfile?.firmware === 'klipper' || (port !== 80 && port > 0)) ? `${{fluidncTargetIp}}:${{port}}` : fluidncTargetIp;
      const link = document.getElementById('fluidnc-open-link');
      if (link) link.href = `http://${{protoHost}}`;
      const frameLink = document.getElementById('fluidnc-frame-external-link');
      if (frameLink) frameLink.href = `http://${{protoHost}}`;
      const hdrLink = document.getElementById('cam-hdr-controller-link');
      if (hdrLink) hdrLink.href = `http://${{protoHost}}`;
      const hdrIp = document.getElementById('cam-hdr-ip-label');
      if (hdrIp) hdrIp.innerText = activeMachineProfile?.name ? `${{activeMachineProfile.name}} · ${{protoHost}}` : protoHost;
      const ipLabel = document.getElementById('fluidnc-embedded-ip-label');
      if (ipLabel) ipLabel.innerText = protoHost;
      if (activeMachineProfile) updateActiveMachineConfigReadout(activeMachineProfile);
      const mode = document.getElementById('cnc-transport-select')?.value || 'auto';
      if (mode === 'ws' || mode === 'auto' || mode === 'tcp' || mode === 'http') connectCNCBridge('connect');
      else testFluidNCConnection();
    }}

    let fluidncMachineState = 'Unknown';
    let fluidncMPos = '';
    let fluidncSdMounted = false;
    let activeStreamWs = null;
    let streamAborted = false;
    let bridgeEventSource = null;
    let m0ShownKey = '';
    let m0DismissedKey = '';
    let liveStreamState = {{
      active: false,
      state: 'idle',
      filename: '',
      isMacro: false,
      via: 'none',
      sent: 0,
      total: 0,
      current_cmd: '',
      started_at: 0,
      message: '',
      prompt: '',
      jobFilename: '',
      jobState: 'idle',
      jobSent: 0,
      jobTotal: 0,
      jobCurrentCmd: '',
      loadedFilename: '',
      rawLines: [],
      execToRawLine: [],
      segments: [],
      drills: [],
      bounds: {{ minX: 0, maxX: 200, minY: 0, maxY: 165 }},
      lastCompletedFile: '',
      dismissed: false,
      view: {{
        baseScale: 1,
        scale: 1,
        ox: 0,
        oy: 0,
        dragging: false,
        lastX: 0,
        lastY: 0,
        followTool: false,
        fitKey: '',
        hoverMm: null
      }}
    }};

    function isMacroFilename(fname) {{
      if (!fname) return false;
      return Array.isArray(macrosCatalog) && macrosCatalog.some(m => m.file === fname);
    }}

    function applyFluidNCStatusPayload(data) {{
      if (!data) return;
      lastLiveToolPos = data;
      const badge = document.getElementById('fluidnc-status-badge');
      const dot = document.getElementById('fluidnc-status-dot');
      const text = document.getElementById('fluidnc-status-text');
      const sdIndicator = document.getElementById('fluidnc-sd-indicator');
      const connectBtn = document.getElementById('btn-cnc-connect');
      const macroLbl = document.getElementById('macro-live-pos-lbl');

      if (data.sd_mounted === true) fluidncSdMounted = true;
      else if (data.sd_mounted === false) fluidncSdMounted = false;

      const via = (data.transport_active || 'none').toLowerCase();
      const viaTag = via === 'usb' ? `USB ${{data.usb_port || ''}}`
        : via === 'ws' ? 'WS Proxy'
        : via === 'tcp' ? 'TCP Socket'
        : via === 'http' ? (data.firmware === 'klipper' ? 'Moonraker HTTP' : 'HTTP/Telnet')
        : 'Offline';

      const wposEl = document.getElementById('live-pos-wpos');
      const mposEl = document.getElementById('live-pos-mpos');
      if (wposEl && data.wpos) wposEl.innerText = `X:${{data.wpos[0].toFixed(2)}} Y:${{data.wpos[1].toFixed(2)}} Z:${{data.wpos[2].toFixed(2)}}`;
      if (mposEl && data.mpos) mposEl.innerText = `X:${{data.mpos[0].toFixed(2)}} Y:${{data.mpos[1].toFixed(2)}} Z:${{data.mpos[2].toFixed(2)}}`;
      if (liveStreamState && (liveStreamState.active || !document.getElementById('dispatch-live-stream-panel')?.classList.contains('hidden'))) {{
        if (typeof drawLiveStreamCanvas === 'function') drawLiveStreamCanvas();
      }}

      if (data.online) {{
        fluidncMachineState = data.state || 'Online';
        if (typeof figJogState !== 'undefined' && figJogState.isJogging && !figJogState.contTimer && String(fluidncMachineState).toLowerCase() === 'idle') {{
          figJogState.isJogging = false;
          if (typeof updateFigCenterReadout === 'function') updateFigCenterReadout();
        }}
        const pos = data.wpos || data.mpos;
        if (pos) {{
          fluidncMPos = `X:${{pos[0].toFixed(2)}} Y:${{pos[1].toFixed(2)}} Z:${{pos[2].toFixed(2)}}`;
        }}
        if (dot && text && badge) {{
          dot.className = 'w-2 h-2 rounded-full bg-emerald-400';
          const posTxt = pos ? ` | X:${{pos[0].toFixed(2)}} Y:${{pos[1].toFixed(2)}} Z:${{pos[2].toFixed(2)}}` : '';
          text.innerText = `${{fluidncMachineState}}${{posTxt}}`;
          badge.className = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-emerald-950/40 border border-emerald-500/40 text-[11px] font-mono text-emerald-300';
        }}
        if (sdIndicator) {{
          const col = via === 'usb' ? 'text-cyan-400' : (via === 'ws' ? 'text-emerald-400' : 'text-amber-300');
          sdIndicator.innerHTML = `<span class="${{col}}">${{viaTag}} Ready</span>`;
        }}
        if (connectBtn) {{
          connectBtn.innerText = (via === 'usb' || via === 'ws') ? 'Disconnect' : 'Connect';
          connectBtn.dataset.connected = (via === 'usb' || via === 'ws') ? '1' : '0';
        }}
        if (macroLbl) {{
          macroLbl.innerText = pos ? `${{fluidncMachineState}} | ${{fluidncMPos}}` : fluidncMachineState;
        }}
        if (typeof drawLiveBedToolCanvas === 'function') drawLiveBedToolCanvas(data);
      }} else {{
        fluidncMachineState = 'Offline';
        if (dot && text && badge) {{
          dot.className = 'w-2 h-2 rounded-full bg-red-400';
          const tgt = (data.transport_configured === 'usb') ? (data.usb_port || 'USB') : fluidncTargetIp;
          text.innerText = `Offline (${{tgt}})`;
          badge.className = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-red-950/40 border border-red-500/40 text-[11px] font-mono text-red-300';
        }}
        if (sdIndicator) sdIndicator.innerHTML = `<span class="text-slate-400">${{data.transport_configured ? data.transport_configured.toUpperCase() : 'Disconnected'}}</span>`;
        if (connectBtn) {{
          connectBtn.innerText = 'Connect';
          connectBtn.dataset.connected = '0';
        }}
      }}
    }}

    function appendBridgeConsoleLine(via, line, ts) {{
      const box = document.getElementById('cnc-console-log');
      if (!box || !line) return;
      const row = document.createElement('div');
      const viaCol = via === 'usb' ? 'text-cyan-400' : (via === 'ws' ? 'text-emerald-400' : 'text-slate-400');
      row.className = 'leading-relaxed break-all';
      row.innerHTML = `<span class="text-slate-600 mr-1.5">${{ts || ''}}</span><span class="${{viaCol}} mr-1.5">[${{(via || 'cnc').toUpperCase()}}]</span><span class="text-slate-200"></span>`;
      row.lastChild.textContent = line;
      box.appendChild(row);
      while (box.children.length > 80) box.removeChild(box.firstChild);
      box.scrollTop = box.scrollHeight;
    }}

    function initBridgeEventStream() {{
      if (!window.location.protocol.startsWith('http') || typeof EventSource === 'undefined') return;
      if (bridgeEventSource) {{
        try {{ bridgeEventSource.close(); }} catch (e) {{}}
      }}
      bridgeEventSource = new EventSource(`${{getApiBase()}}/api/fluidnc_events${{machineQuerySuffix(false)}}`);
      bridgeEventSource.addEventListener('status', (evt) => {{
        try {{ applyFluidNCStatusPayload(JSON.parse(evt.data)); }} catch (e) {{}}
      }});
      bridgeEventSource.addEventListener('console', (evt) => {{
        try {{
          const d = JSON.parse(evt.data);
          appendBridgeConsoleLine(d.via, d.line, d.ts);
        }} catch (e) {{}}
      }});
      bridgeEventSource.addEventListener('stream', (evt) => {{
        try {{
          const s = JSON.parse(evt.data);
          updateLiveStreamTracking(s);
          if (s.state === 'waiting_confirm') showM0ConfirmModal(s.prompt, s.filename, s.sent, s.total);
          else if (!s.active) hideM0ConfirmModal();
        }} catch (e) {{}}
      }});
    }}

    async function scanCNCUsbPorts() {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/cnc_ports${{machineQuerySuffix(false)}}`, {{ cache: 'no-store' }});
        if (!res.ok) return;
        const data = await res.json();
        const sel = document.getElementById('cnc-usb-port-select');
        if (sel) {{
          const cur = (uiConfigState && uiConfigState.cnc_serial_port) || sel.value || 'auto';
          let opts = `<option value="auto" ${{cur === 'auto' ? 'selected' : ''}}>Auto CNC USB</option>`;
          (data.ports || []).forEach(p => {{
            const tag = p.is_cnc ? ' [CNC]' : (p.is_stm32 ? ' [STM32]' : '');
            opts += `<option value="${{p.device}}" ${{cur === p.device ? 'selected' : ''}}>${{p.device}} (${{p.label}})${{tag}}</option>`;
          }});
          sel.innerHTML = opts;
        }}
        if (data.bridge) applyFluidNCStatusPayload(data.bridge);
      }} catch (e) {{}}
    }}

    function updateBridgeControlVisibility(mode) {{
      const usbWrap = document.getElementById('cnc-usb-controls');
      const ipWrap = document.getElementById('cnc-ip-wrap');
      const fw = activeMachineProfile?.firmware || 'fluidnc';
      const needsSerial = (mode === 'usb' || mode === 'auto') && fw !== 'klipper';
      const needsIp = (mode !== 'usb');
      if (usbWrap) usbWrap.classList.toggle('hidden', !needsSerial && fw === 'klipper' ? true : (mode !== 'usb' && mode !== 'auto'));
      if (ipWrap) ipWrap.classList.toggle('hidden', !needsIp);
    }}

    async function onTransportModeChange(mode) {{
      updateBridgeControlVisibility(mode);
      if (!selectedMachineId) await saveUIConfigPartial({{ cnc_transport: mode }});
      await connectCNCBridge('connect');
    }}

    async function connectCNCBridge(forceAction) {{
      const btn = document.getElementById('btn-cnc-connect');
      const isConn = btn && btn.dataset.connected === '1';
      const action = forceAction || (isConn ? 'disconnect' : 'connect');
      const transport = document.getElementById('cnc-transport-select')?.value || 'auto';
      const port = document.getElementById('cnc-usb-port-select')?.value || 'auto';
      const baudrate = Number(document.getElementById('cnc-usb-baud-select')?.value || 115200);
      if (btn) {{ btn.disabled = true; btn.classList.add('opacity-50'); }}
      try {{
        const res = await fetch(`${{getApiBase()}}/api/cnc_connect`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{ transport, port, baudrate, action }}))
        }});
        const d = await res.json();
        if (d.bridge) applyFluidNCStatusPayload(d.bridge);
        appendBridgeConsoleLine(transport, d.message || (d.success ? 'Connected' : 'Failed'), '');
        if (!d.success && action === 'connect' && d.message) {{
          const sdIndicator = document.getElementById('fluidnc-sd-indicator');
          if (sdIndicator) sdIndicator.innerHTML = `<span class="text-red-400" data-tip="${{d.message}}">${{d.message.slice(0, 36)}}</span>`;
        }}
      }} catch (e) {{
        appendBridgeConsoleLine('bridge', 'Connect error: ' + e, '');
      }} finally {{
        if (btn) {{ btn.disabled = false; btn.classList.remove('opacity-50'); }}
      }}
    }}

    function toggleCNCConsole() {{
      const p = document.getElementById('cnc-console-panel');
      if (p) p.classList.toggle('hidden');
    }}

    async function sendConsoleMDI(e) {{
      if (e) e.preventDefault();
      const inp = document.getElementById('cnc-mdi-input');
      if (!inp) return;
      const cmd = inp.value.trim();
      if (!cmd) return;
      inp.value = '';
      appendBridgeConsoleLine('tx', `> ${{cmd}}`, '');
      await sendFluidNCRealtime(cmd);
    }}

    async function testFluidNCConnection() {{
      const badge = document.getElementById('fluidnc-status-badge');
      const dot = document.getElementById('fluidnc-status-dot');
      const text = document.getElementById('fluidnc-status-text');
      const sdIndicator = document.getElementById('fluidnc-sd-indicator');
      if (!badge || !dot || !text) return;

      dot.className = 'w-2 h-2 rounded-full bg-amber-400 animate-ping';
      text.innerText = `Checking ${{fluidncTargetIp}}...`;

      // 1. Primary: Query local Python bridge /api/fluidnc_status (USB Serial / WS Proxy / HTTP)
      if (window.location.protocol.startsWith('http')) {{
        try {{
          const ctrl = new AbortController();
          const tid = setTimeout(() => ctrl.abort(), 3500);
          const res = await fetch(`${{getApiBase()}}/api/fluidnc_status?ip=${{encodeURIComponent(fluidncTargetIp)}}${{machineQuerySuffix(true)}}`, {{ signal: ctrl.signal, cache: 'no-store' }});
          clearTimeout(tid);
          if (res.ok) {{
            const data = await res.json();
            applyFluidNCStatusPayload(data);
            return;
          }}
        }} catch (e) {{}}
      }}

      if (activeMachineProfile && activeMachineProfile.firmware !== 'fluidnc') {{
        dot.className = 'w-2 h-2 rounded-full bg-red-400';
        text.innerText = `Offline (${{activeMachineProfile.name}})`;
        badge.className = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-red-950/40 border border-red-500/40 text-[11px] font-mono text-red-300';
        return;
      }}

      // 2. Fallback: Direct HTTP reachability check
      let httpReachable = false;
      try {{
        const ctrl = new AbortController();
        const tid = setTimeout(() => ctrl.abort(), 2000);
        await fetch(`http://${{fluidncTargetIp}}/`, {{ signal: ctrl.signal, mode: 'no-cors' }});
        clearTimeout(tid);
        httpReachable = true;
      }} catch (e) {{}}

      if (httpReachable) {{
        dot.className = 'w-2 h-2 rounded-full bg-emerald-400';
        text.innerText = `Reachable (${{fluidncTargetIp}})`;
        badge.className = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-emerald-950/40 border border-emerald-500/40 text-[11px] font-mono text-emerald-300';
      }} else {{
        dot.className = 'w-2 h-2 rounded-full bg-red-400';
        text.innerText = `Offline (${{fluidncTargetIp}})`;
        badge.className = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-red-950/40 border border-red-500/40 text-[11px] font-mono text-red-300';
      }}
    }}

    async function sendFluidNCRealtime(cmd) {{
      const dot = document.getElementById('fluidnc-status-dot');
      const text = document.getElementById('fluidnc-status-text');
      const jogLbl = document.getElementById('jog-status-lbl');
      const isHoming = cmd.trim().toUpperCase().startsWith('$H') || cmd.trim().toUpperCase().startsWith('G28');
      if (isHoming && dot && text) {{
        dot.className = 'w-2 h-2 rounded-full bg-amber-400 animate-ping';
        text.innerText = 'Homing...';
      }}
      if (jogLbl) jogLbl.innerText = `Sending: ${{cmd}}`;

      const apiUrl = `${{getApiBase()}}/api/fluidnc_cmd`;
      try {{
        const res = await fetch(apiUrl, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{ cmd: cmd }}))
        }});
        const data = await res.json();
        setTimeout(() => testFluidNCConnection(), 350);
        if (jogLbl) jogLbl.innerText = data.success ? `OK: ${{cmd}}` : (`Err: ${{data.message || data.error}}`);
        if (!data.success && !(isHoming && String(data.message || '').toLowerCase().includes('timed out'))) {{
          console.warn('FluidNC command error:', data);
        }}
        return;
      }} catch (e) {{
        // Fallback: direct HTTP command to FluidNC if local Python server isn't reachable
        try {{
          await fetch(`http://${{fluidncTargetIp}}/command?plain=${{encodeURIComponent(cmd)}}`, {{ mode: 'no-cors' }});
          if (jogLbl) jogLbl.innerText = `Direct: ${{cmd}}`;
          setTimeout(() => testFluidNCConnection(), 400);
          return;
        }} catch (e2) {{
          if (jogLbl) jogLbl.innerText = 'Server offline — run --serve';
        }}
      }}
    }}

    let streamPollTimer = null;

    let pendingPreflight = null;

    async function confirmAndStream(filename, buttonEl, isMacro = false) {{
      const modal = document.getElementById('preflight-confirm-modal');
      if (!modal) return _executeStreamStart(filename, buttonEl);
      pendingPreflight = {{ filename, buttonEl }};
      document.getElementById('pf-filename').innerText = filename;
      document.getElementById('pf-prompt').innerText = 'Confirm spindle is OFF, clamps are clear, and tool is safe before streaming to CNC.';
      document.getElementById('pf-meta').innerText = isMacro ? 'Custom Macro (macros/)' : 'Manufacturing G-Code';
      try {{
        const url = isMacro
          ? `${{getApiBase()}}/api/macros_file?file=${{encodeURIComponent(filename)}}`
          : `${{getApiBase()}}/manufacture_gcode/${{filename}}`;
        const res = await fetch(url, {{ cache: 'no-store' }});
        let txt = '';
        if (isMacro) {{
          const d = await res.json();
          txt = d.content || '';
        }} else if (res.ok) {{
          txt = await res.text();
        }}
        if (txt) {{
          const lines = txt.split(/\\r?\\n/).filter(l => l.trim() && !l.trim().startsWith(';'));
          const msgMatch = txt.match(/^\\(\\s*MSG\\s*,\\s*(.+)\\)\\s*$/im) || txt.match(/^M0*1?\\s*\\((.+)\\)\\s*$/im);
          if (msgMatch) document.getElementById('pf-prompt').innerText = msgMatch[1].trim();
          document.getElementById('pf-meta').innerText = `${{isMacro ? 'Macro' : 'G-Code'}} • ${{lines.length}} commands`;
        }}
      }} catch (e) {{}}
      modal.classList.remove('hidden');
    }}

    function cancelPreflight() {{
      pendingPreflight = null;
      document.getElementById('preflight-confirm-modal')?.classList.add('hidden');
    }}

    let dispatchRoutinesList = [];

    function proceedPreflight() {{
      const job = pendingPreflight;
      pendingPreflight = null;
      document.getElementById('preflight-confirm-modal')?.classList.add('hidden');
      if (job) {{
        if (job.customGcode) _executeStreamStart(job.filename, job.buttonEl, job.customGcode, job.routineId, true);
        else _executeStreamStart(job.filename, job.buttonEl);
      }}
    }}

    async function streamGCodeToFluidNC(filename, buttonEl) {{
      return _executeStreamStart(filename, buttonEl);
    }}

    async function _executeStreamStart(filename, buttonEl, customGcode = '', routineId = '', forceMacro = false) {{
      if (buttonEl) {{
        buttonEl.disabled = true;
        buttonEl.classList.add('opacity-50');
      }}
      try {{
        const reqExtra = {{ filename: filename }};
        if (customGcode) reqExtra.gcode = customGcode;
        if (routineId) reqExtra.routine_id = routineId;
        if (forceMacro || routineId) reqExtra.is_macro = true;
        const res = await fetch(`${{getApiBase()}}/api/fluidnc_stream_start`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload(reqExtra))
        }});
        const data = await res.json();
        if (data.success) {{
          m0ShownKey = '';
          m0DismissedKey = '';
          liveStreamState.dismissed = false;
          updateLiveStreamTracking({{
            active: true,
            state: 'running',
            filename: filename,
            is_macro: Boolean(forceMacro || routineId || data.is_macro || isMacroFilename(filename)),
            via: data.via || '',
            sent: 0,
            total: data.total || 0,
            started_at: Date.now() / 1000,
            message: `Streaming ${{filename}}...`
          }});
          startStreamStatusPolling(buttonEl);
        }} else {{
          alert('Stream failed: ' + (data.error || data.message));
          if (buttonEl) {{ buttonEl.disabled = false; buttonEl.classList.remove('opacity-50'); }}
        }}
      }} catch (e) {{
        alert('Stream error: ' + e);
        if (buttonEl) {{ buttonEl.disabled = false; buttonEl.classList.remove('opacity-50'); }}
      }}
    }}

    async function loadDispatchRoutines() {{
      if (!window.location.protocol.startsWith('http')) return;
      try {{
        const qs = selectedMachineId ? `?machine_id=${{encodeURIComponent(selectedMachineId)}}` : '';
        const res = await fetch(`${{getApiBase()}}/api/routines${{qs}}`, {{ cache: 'no-store' }});
        if (!res.ok) {{ dispatchRoutinesList = []; renderDispatchRoutinesBar(); return; }}
        const data = await res.json();
        dispatchRoutinesList = (data.routines || []).filter(r => r.show_in_dispatch !== false);
        renderDispatchRoutinesBar();
      }} catch (e) {{
        dispatchRoutinesList = [];
        renderDispatchRoutinesBar();
      }}
    }}

    function renderDispatchRoutinesBar() {{
      const list = document.getElementById('dispatch-routines-list');
      if (!list) return;
      if (!dispatchRoutinesList.length) {{
        list.innerHTML = '<span class="text-[11px] text-slate-500">No custom routines for this machine yet (click + New Routine or configure in Tooling &amp; Process).</span>';
        return;
      }}
      const toneMap = {{
        blue: 'bg-blue-600/20 hover:bg-blue-600 text-blue-200 border-blue-500/40',
        emerald: 'bg-emerald-600/20 hover:bg-emerald-600 text-emerald-200 border-emerald-500/40',
        amber: 'bg-amber-600/20 hover:bg-amber-600 text-amber-200 border-amber-500/40',
        purple: 'bg-purple-600/20 hover:bg-purple-600 text-purple-200 border-purple-500/40',
        rose: 'bg-rose-600/20 hover:bg-rose-600 text-rose-200 border-rose-500/40',
      }};
      list.innerHTML = dispatchRoutinesList.map(r => {{
        const rid = r.routine_id || r._id;
        const fname = `${{r.name}}.gcode`;
        const isAct = !!(liveStreamState && liveStreamState.active && liveStreamState.filename === fname);
        const cls = isAct
          ? 'px-2.5 py-1 rounded-lg bg-cyan-600/35 text-cyan-100 border border-cyan-400 ring-1 ring-cyan-400/50 text-[11px] font-bold transition cursor-pointer flex items-center gap-1.5 animate-pulse'
          : `px-2.5 py-1 rounded-lg ${{toneMap[r.color] || toneMap.blue}} hover:text-white border text-[11px] font-medium transition cursor-pointer flex items-center gap-1.5`;
        const tip = (r.description || r.name).replace(/"/g, '&quot;');
        return `
        <button type="button" onclick="runCustomRoutineOnCNC('${{rid}}', this)" class="${{cls}}" data-tip="${{tip}}">
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
          <span>${{r.name}}${{isAct ? ' (Live)' : ''}}</span>
        </button>`;
      }}).join('');
    }}

    function runCustomRoutineOnCNC(routineId, btn) {{
      const r = dispatchRoutinesList.find(x => (x.routine_id || x._id) === routineId);
      if (!r) return;
      const fname = `${{r.name}}.gcode`;
      if (liveStreamState.active && !liveStreamState.isMacro) {{
        if (!confirm(`PCB job "${{liveStreamState.jobFilename || liveStreamState.filename}}" is currently streaming. Stop it and run routine "${{r.name}}"?`)) return;
      }}
      if (r.confirm_before_run !== false) {{
        const modal = document.getElementById('preflight-confirm-modal');
        if (modal) {{
          pendingPreflight = {{ filename: fname, buttonEl: btn, customGcode: r.gcode || '', routineId }};
          document.getElementById('pf-filename').innerText = `${{r.name}} (${{routineId}})`;
          const lines = (r.gcode || '').split(/\\r?\\n/).filter(l => l.trim() && !l.trim().startsWith(';'));
          document.getElementById('pf-prompt').innerText = r.description || 'Confirm spindle area is clear before running this custom CNC routine.';
          document.getElementById('pf-meta').innerText = `Custom Routine • ${{lines.length}} commands`;
          modal.classList.remove('hidden');
          return;
        }}
      }}
      _executeStreamStart(fname, btn, r.gcode || '', routineId, true);
    }}

    function openQuickRoutineModal() {{
      const modal = document.getElementById('dispatch-quick-routine-modal');
      if (!modal) return;
      document.getElementById('qr-name').value = '';
      document.getElementById('qr-desc').value = '';
      document.getElementById('qr-gcode').value = ['G21', 'G90', 'G53 G0 Z10.000', 'G0 X20.000 Y20.000', '(MSG, Verify position and resume)', 'M0'].join('\\n');
      document.getElementById('qr-confirm').checked = true;
      const scopeSel = document.getElementById('qr-scope');
      if (scopeSel) {{
        scopeSel.innerHTML = `<option value="">All Machines</option>${{selectedMachineId ? `<option value="${{selectedMachineId}}" selected>Only Current (${{activeMachineProfile?.name || selectedMachineId}})</option>` : ''}}`;
      }}
      modal.classList.remove('hidden');
    }}

    function closeQuickRoutineModal() {{
      document.getElementById('dispatch-quick-routine-modal')?.classList.add('hidden');
    }}

    async function saveQuickRoutine() {{
      const name = (document.getElementById('qr-name')?.value || '').trim();
      const gcode = (document.getElementById('qr-gcode')?.value || '').trim();
      if (!name || !gcode) {{ alert('Routine name and G-code are required.'); return; }}
      const scope = (document.getElementById('qr-scope')?.value || '').trim();
      const payload = {{
        create_new: true,
        name,
        description: (document.getElementById('qr-desc')?.value || '').trim(),
        color: document.getElementById('qr-color')?.value || 'purple',
        confirm_before_run: !!document.getElementById('qr-confirm')?.checked,
        show_in_dispatch: true,
        use_raw_gcode: true,
        machine_ids: scope ? [scope] : [],
        gcode,
      }};
      try {{
        const res = await fetch(`${{getApiBase()}}/api/routines/save`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(payload),
        }});
        const out = await res.json();
        if (!out.success) {{ alert(out.error || 'Failed to save routine.'); return; }}
        closeQuickRoutineModal();
        await loadDispatchRoutines();
      }} catch (e) {{
        alert('Error saving routine: ' + e);
      }}
    }}

    function hideLiveStreamPanel() {{
      liveStreamState.dismissed = true;
      document.getElementById('dispatch-live-stream-panel')?.classList.add('hidden');
    }}

    async function loadLivePreviewFile(filename) {{
      if (!filename || liveStreamState.loadedFilename === filename) return;
      liveStreamState.loadedFilename = filename;
      let txt = '';
      try {{
        txt = await fetchGCodeText(filename);
      }} catch (e) {{
        try {{
          const res = await fetch(`${{getApiBase()}}/api/macros_file?file=${{encodeURIComponent(filename)}}`, {{ cache: 'no-store' }});
          if (res.ok) {{
            const d = await res.json();
            txt = d.content || '';
          }}
        }} catch (e2) {{}}
      }}
      if (!txt) {{
        liveStreamState.rawLines = [];
        liveStreamState.execToRawLine = [];
        liveStreamState.segments = [];
        liveStreamState.drills = [];
        drawLiveStreamCanvas();
        return;
      }}
      const parsed = parseGCodeToolpath(txt);
      const execMap = [];
      parsed.lines.forEach((raw, idx) => {{
        const code = raw.split(';')[0].trim();
        if (!code) return;
        if (code.startsWith('(') && code.endsWith(')')) return;
        execMap.push(idx);
      }});
      liveStreamState.rawLines = parsed.lines;
      liveStreamState.execToRawLine = execMap;
      liveStreamState.segments = parsed.segments;
      liveStreamState.drills = parsed.drills;
      liveStreamState.bounds = parsed.bounds;
      liveStreamState.view.fitKey = '';
      fitLivePreviewCamera('bed', false);
      drawLiveStreamCanvas();
      renderLiveExecutionWindow();
    }}

    function fitLivePreviewCamera(mode = 'bed', redraw = true) {{
      const canvas = document.getElementById('dispatch-live-canvas');
      if (!canvas) return;
      const W = canvas.clientWidth || 640;
      const H = canvas.clientHeight || 300;
      const b = liveStreamState.bounds || {{ minX: 0, maxX: cncBedTravelX, minY: 0, maxY: cncBedTravelY }};
      let minX, maxX, minY, maxY;
      if (mode === 'path' && (liveStreamState.segments?.length || liveStreamState.drills?.length)) {{
        const pMinX = Number.isFinite(b.minX) ? b.minX : 0;
        const pMaxX = Number.isFinite(b.maxX) ? b.maxX : cncBedTravelX;
        const pMinY = Number.isFinite(b.minY) ? b.minY : 0;
        const pMaxY = Number.isFinite(b.maxY) ? b.maxY : cncBedTravelY;
        const mx = Math.max(4, (pMaxX - pMinX) * 0.08);
        const my = Math.max(4, (pMaxY - pMinY) * 0.08);
        minX = pMinX - mx; maxX = pMaxX + mx;
        minY = pMinY - my; maxY = pMaxY + my;
      }} else {{
        minX = Math.min(0, b.minX ?? 0);
        maxX = Math.max(cncBedTravelX, b.maxX ?? cncBedTravelX);
        minY = Math.min(0, b.minY ?? 0);
        maxY = Math.max(cncBedTravelY, b.maxY ?? cncBedTravelY);
      }}
      const pad = 18;
      const spanX = Math.max(10, maxX - minX);
      const spanY = Math.max(10, maxY - minY);
      const bedSpanX = Math.max(20, Math.max(cncBedTravelX, b.maxX ?? cncBedTravelX) - Math.min(0, b.minX ?? 0));
      const bedSpanY = Math.max(20, Math.max(cncBedTravelY, b.maxY ?? cncBedTravelY) - Math.min(0, b.minY ?? 0));
      const baseSc = Math.min((W - 2 * pad) / bedSpanX, (H - 2 * pad) / bedSpanY);
      const sc = Math.min((W - 2 * pad) / spanX, (H - 2 * pad) / spanY);
      const v = liveStreamState.view;
      v.baseScale = Math.max(0.1, baseSc);
      v.scale = Math.max(0.1, sc);
      v.ox = (W - spanX * sc) / 2 - minX * sc;
      v.oy = H - (H - spanY * sc) / 2 + minY * sc;
      v.fitKey = `${{liveStreamState.loadedFilename || ''}}:${{W}}x${{H}}`;
      updateLivePreviewZoomBadge();
      if (redraw) drawLiveStreamCanvas();
    }}

    function updateLivePreviewZoomBadge() {{
      const v = liveStreamState.view;
      const lbl = document.getElementById('live-preview-zoom-lbl');
      if (lbl && v.baseScale > 0) {{
        const mult = v.scale / v.baseScale;
        lbl.textContent = `${{mult >= 10 ? mult.toFixed(0) : mult.toFixed(1)}}x`;
      }}
      const flwBtn = document.getElementById('btn-live-follow');
      if (flwBtn) {{
        flwBtn.className = v.followTool
          ? 'px-2 py-0.5 rounded bg-cyan-500/25 text-cyan-200 border border-cyan-400/60 font-semibold cursor-pointer'
          : 'px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-400 hover:text-slate-100 border border-slate-700 cursor-pointer';
      }}
    }}

    function zoomLivePreview(factor, cx = null, cy = null) {{
      const canvas = document.getElementById('dispatch-live-canvas');
      if (!canvas) return;
      const v = liveStreamState.view;
      if (!v.fitKey) fitLivePreviewCamera('bed', false);
      const W = canvas.clientWidth || canvas.width || 640;
      const H = canvas.clientHeight || canvas.height || 300;
      const anchorX = (cx != null) ? cx : (W / 2);
      const anchorY = (cy != null) ? cy : (H / 2);
      const oldScale = v.scale;
      const minScale = Math.max(0.1, v.baseScale * 0.4);
      const maxScale = Math.max(20, v.baseScale * 60);
      const newScale = Math.max(minScale, Math.min(maxScale, oldScale * factor));
      v.ox = anchorX - (anchorX - v.ox) * (newScale / oldScale);
      v.oy = anchorY - (anchorY - v.oy) * (newScale / oldScale);
      v.scale = newScale;
      updateLivePreviewZoomBadge();
      drawLiveStreamCanvas();
    }}

    function resetLivePreviewZoom() {{
      liveStreamState.view.followTool = false;
      fitLivePreviewCamera('bed', true);
    }}

    function zoomLivePreviewToPath() {{
      fitLivePreviewCamera('path', true);
    }}

    function toggleLivePreviewFollow() {{
      const v = liveStreamState.view;
      v.followTool = !v.followTool;
      if (v.followTool && (v.scale / Math.max(0.1, v.baseScale)) < 2.2) {{
        zoomLivePreview(3.5);
      }} else {{
        updateLivePreviewZoomBadge();
        drawLiveStreamCanvas();
      }}
    }}

    function initLiveStreamCanvasEvents() {{
      const canvas = document.getElementById('dispatch-live-canvas');
      if (!canvas || canvas.dataset.liveBound) return;
      canvas.dataset.liveBound = '1';
      canvas.style.touchAction = 'none';

      canvas.addEventListener('contextmenu', e => e.preventDefault());
      canvas.addEventListener('wheel', (e) => {{
        e.preventDefault();
        const rect = canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const factor = e.deltaY < 0 ? 1.2 : 0.83;
        zoomLivePreview(factor, mx, my);
      }}, {{ passive: false }});

      canvas.addEventListener('dblclick', (e) => {{
        const rect = canvas.getBoundingClientRect();
        zoomLivePreview(2.2, e.clientX - rect.left, e.clientY - rect.top);
      }});

      canvas.addEventListener('pointerdown', (e) => {{
        try {{ canvas.setPointerCapture(e.pointerId); }} catch (_) {{}}
        liveStreamState.view.dragging = true;
        liveStreamState.view.lastX = e.clientX;
        liveStreamState.view.lastY = e.clientY;
        canvas.classList.add('cursor-grabbing');
      }});

      canvas.addEventListener('pointermove', (e) => {{
        const rect = canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const v = liveStreamState.view;
        if (v.scale > 0) {{
          const mmX = (mx - v.ox) / v.scale;
          const mmY = (v.oy - my) / v.scale;
          v.hoverMm = {{ x: mmX, y: mmY }};
          const xyLbl = document.getElementById('live-preview-cursor-mm');
          if (xyLbl) xyLbl.textContent = `X:${{mmX.toFixed(1)}} Y:${{mmY.toFixed(1)}}mm`;
        }}
        if (!v.dragging) return;
        const dx = e.clientX - v.lastX;
        const dy = e.clientY - v.lastY;
        v.lastX = e.clientX;
        v.lastY = e.clientY;
        v.ox += dx;
        v.oy += dy;
        if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {{
          v.followTool = false;
          updateLivePreviewZoomBadge();
        }}
        drawLiveStreamCanvas();
      }});

      const endDrag = () => {{
        liveStreamState.view.dragging = false;
        canvas.classList.remove('cursor-grabbing');
      }};
      canvas.addEventListener('pointerup', endDrag);
      canvas.addEventListener('pointercancel', endDrag);
      canvas.addEventListener('pointerleave', () => {{
        endDrag();
        liveStreamState.view.hoverMm = null;
        const xyLbl = document.getElementById('live-preview-cursor-mm');
        if (xyLbl) xyLbl.textContent = 'Wheel: Zoom · Drag: Pan';
      }});
      window.addEventListener('resize', () => {{
        if (!document.getElementById('dispatch-live-stream-panel')?.classList.contains('hidden')) {{
          const v = liveStreamState.view;
          if (v.baseScale > 0 && Math.abs(v.scale / v.baseScale - 1.0) < 0.05) {{
            fitLivePreviewCamera('bed', true);
          }} else {{
            drawLiveStreamCanvas();
          }}
        }}
      }});
    }}

    function renderLiveExecutionWindow() {{
      const winEl = document.getElementById('live-stream-lines');
      if (!winEl) return;
      const lines = liveStreamState.rawLines;
      if (!lines || !lines.length) {{
        winEl.innerHTML = `<div class="text-slate-500 italic">${{liveStreamState.current_cmd || 'Waiting for toolpath...'}}</div>`;
        return;
      }}
      const trackSent = liveStreamState.jobFilename ? (liveStreamState.jobSent || 1) : (liveStreamState.sent || 1);
      const execIdx = Math.max(0, Math.min(liveStreamState.execToRawLine.length - 1, trackSent - 1));
      const curRawIdx = liveStreamState.execToRawLine[execIdx] ?? 0;
      const start = Math.max(0, curRawIdx - 3);
      const end = Math.min(lines.length, start + 8);
      let rows = '';
      for (let i = start; i < end; i++) {{
        const safeLine = String(lines[i] || '').replace(/</g, '&lt;');
        const cls = (i < curRawIdx)
          ? 'text-emerald-400/75'
          : (i === curRawIdx ? 'bg-cyan-500/20 text-cyan-200 font-bold border-l-2 border-cyan-400 pl-1.5 rounded-r' : 'text-slate-500');
        rows += `<div class="flex gap-2 truncate ${{cls}}"><span class="text-slate-600 w-7 text-right shrink-0">${{i + 1}}</span><span class="truncate">${{safeLine}}</span></div>`;
      }}
      winEl.innerHTML = rows;
    }}

    function drawLiveStreamCanvas() {{
      const canvas = document.getElementById('dispatch-live-canvas');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const W = canvas.width = canvas.clientWidth || 640;
      const H = canvas.height = canvas.clientHeight || 300;
      ctx.fillStyle = '#04060b';
      ctx.fillRect(0, 0, W, H);

      const segs = liveStreamState.segments || [];
      const curFitKey = `${{liveStreamState.loadedFilename || ''}}:${{W}}x${{H}}`;
      const v = liveStreamState.view;
      if (!v.fitKey || (Math.abs(v.scale / Math.max(0.1, v.baseScale) - 1.0) < 0.03 && v.fitKey !== curFitKey)) {{
        fitLivePreviewCamera('bed', false);
      }}

      // Determine current raw line index early so Follow Head can track cleanly
      const sent = liveStreamState.jobFilename ? (liveStreamState.jobSent || 0) : (liveStreamState.sent || 0);
      const execIdx = Math.max(-1, Math.min(liveStreamState.execToRawLine.length - 1, sent - 1));
      const curRawLine = execIdx >= 0 ? (liveStreamState.execToRawLine[execIdx] ?? -1) : -1;
      const pLive = lastLiveToolPos && (lastLiveToolPos.wpos || lastLiveToolPos.mpos);

      let followPt = pLive ? {{ x: pLive[0], y: pLive[1] }} : null;
      if (!followPt && segs.length && curRawLine >= 0) {{
        for (const sg of segs) {{
          if (sg.lineIdx > curRawLine) break;
          followPt = {{ x: sg.x2, y: sg.y2 }};
        }}
      }}
      if (v.followTool && followPt) {{
        v.ox = W / 2 - followPt.x * v.scale;
        v.oy = H / 2 + followPt.y * v.scale;
      }}

      const sc = v.scale;
      const ox = v.ox;
      const oy = v.oy;
      const tx = (x) => ox + x * sc;
      const ty = (y) => oy - y * sc;
      updateLivePreviewZoomBadge();

      // Adaptive fine mm grid when zoomed in >= 2x
      const zoomMult = sc / Math.max(0.1, v.baseScale);
      const gridStep = zoomMult >= 8 ? 2 : (zoomMult >= 3 ? 5 : 20);
      ctx.strokeStyle = 'rgba(30, 41, 59, 0.45)';
      ctx.lineWidth = 0.7;
      for (let gx = 0; gx <= cncBedTravelX; gx += gridStep) {{
        const sxp = tx(gx);
        if (sxp < 0 || sxp > W) continue;
        ctx.beginPath(); ctx.moveTo(sxp, ty(0)); ctx.lineTo(sxp, ty(cncBedTravelY)); ctx.stroke();
      }}
      for (let gy = 0; gy <= cncBedTravelY; gy += gridStep) {{
        const syp = ty(gy);
        if (syp < 0 || syp > H) continue;
        ctx.beginPath(); ctx.moveTo(tx(0), syp); ctx.lineTo(tx(cncBedTravelX), syp); ctx.stroke();
      }}

      // Bed outline & Milling zone
      ctx.strokeStyle = '#334155';
      ctx.lineWidth = 1.2;
      ctx.strokeRect(tx(0), ty(cncBedTravelY), cncBedTravelX * sc, cncBedTravelY * sc);
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = 'rgba(2, 132, 199, 0.5)';
      ctx.strokeRect(tx(0), ty(cncBedTravelY), cncBedMillingX * sc, cncBedTravelY * sc);
      ctx.setLineDash([]);

      // Clamps & Z-Switch keep-outs
      (bedHoldersList || []).forEach(h => {{
        ctx.fillStyle = 'rgba(239, 68, 68, 0.16)';
        ctx.strokeStyle = 'rgba(239, 68, 68, 0.5)';
        if ((h.shape || '').toLowerCase() === 'circle') {{
          const r = ((h.diameter || 12) / 2 + (h.holder_gap || 3)) * sc;
          ctx.beginPath(); ctx.arc(tx(h.x), ty(h.y), r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        }}
      }});
      if (bedZSwitch && bedZSwitch.enabled !== false) {{
        const sx = bedZSwitch.x_mm || 272.001, sy = bedZSwitch.y_mm || 135.002;
        const sw = (bedZSwitch.width_mm || 7) / 2 + (bedZSwitch.danger_margin_mm || 6);
        const sl = (bedZSwitch.length_mm || 20) / 2 + (bedZSwitch.danger_margin_mm || 6);
        ctx.fillStyle = 'rgba(220, 38, 38, 0.25)';
        ctx.fillRect(tx(sx - sw), ty(sy + sl), sw * 2 * sc, sl * 2 * sc);
      }}

      let targetPt = null;
      if (segs.length) {{
        // 1. Future segments (dimmed)
        ctx.lineWidth = 1.0;
        for (const sg of segs) {{
          if (sg.lineIdx <= curRawLine) continue;
          ctx.strokeStyle = sg.rapid ? 'rgba(56, 189, 248, 0.25)' : 'rgba(148, 163, 184, 0.36)';
          ctx.beginPath(); ctx.moveTo(tx(sg.x1), ty(sg.y1)); ctx.lineTo(tx(sg.x2), ty(sg.y2)); ctx.stroke();
        }}

        // 2. Completed segments (bright emerald / cyan for current)
        for (const sg of segs) {{
          if (sg.lineIdx > curRawLine) continue;
          const isCur = (sg.lineIdx === curRawLine);
          ctx.strokeStyle = isCur ? '#22d3ee' : (sg.rapid ? 'rgba(56, 189, 248, 0.55)' : '#10b981');
          ctx.lineWidth = isCur ? 2.5 : (sg.rapid ? 1.0 : 1.7);
          ctx.beginPath(); ctx.moveTo(tx(sg.x1), ty(sg.y1)); ctx.lineTo(tx(sg.x2), ty(sg.y2)); ctx.stroke();
          targetPt = {{ x: sg.x2, y: sg.y2, z: sg.z2 }};
        }}

        // 3. Drills
        for (const dr of (liveStreamState.drills || [])) {{
          ctx.fillStyle = (dr.lineIdx <= curRawLine) ? '#f59e0b' : 'rgba(245, 158, 11, 0.30)';
          ctx.beginPath(); ctx.arc(tx(dr.x), ty(dr.y), dr.lineIdx <= curRawLine ? 2.8 : 1.7, 0, Math.PI * 2); ctx.fill();
        }}
      }}

      // Target command crosshair
      if (targetPt) {{
        const px = tx(targetPt.x), py = ty(targetPt.y);
        ctx.strokeStyle = '#22d3ee';
        ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.arc(px, py, 5, 0, Math.PI * 2); ctx.stroke();
      }}

      // Live reported CNC head position (WPos or MPos)
      if (pLive) {{
        const mx = tx(pLive[0]), my = ty(pLive[1]);
        ctx.fillStyle = '#e879f9';
        ctx.beginPath(); ctx.arc(mx, my, 4.5, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = 'rgba(232, 121, 249, 0.65)';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(mx, my, 10, 0, Math.PI * 2);
        ctx.moveTo(mx - 14, my); ctx.lineTo(mx + 14, my);
        ctx.moveTo(mx, my - 14); ctx.lineTo(mx, my + 14);
        ctx.stroke();
      }}
    }}

    function updateLiveStreamTracking(s) {{
      if (!s) return;
      const prevActive = liveStreamState.active;
      const prevFile = liveStreamState.filename;
      const prevState = liveStreamState.state;
      const prevLastCompleted = liveStreamState.lastCompletedFile;

      const fname = s.filename || liveStreamState.filename || '';
      const isMacro = Boolean(s.is_macro || isMacroFilename(fname));

      liveStreamState.active = !!s.active;
      liveStreamState.state = s.state || 'idle';
      liveStreamState.isMacro = isMacro;
      if (s.filename) liveStreamState.filename = s.filename;
      if (s.via) liveStreamState.via = s.via;
      liveStreamState.sent = Number(s.sent || 0);
      liveStreamState.total = Number(s.total || 0);
      liveStreamState.current_cmd = s.current_cmd || '';
      liveStreamState.started_at = Number(s.started_at || liveStreamState.started_at || 0);
      liveStreamState.message = s.message || '';
      liveStreamState.prompt = s.prompt || '';

      if (!isMacro && fname) {{
        liveStreamState.jobFilename = fname;
        liveStreamState.jobState = liveStreamState.state;
        liveStreamState.jobSent = liveStreamState.sent;
        liveStreamState.jobTotal = liveStreamState.total;
        liveStreamState.jobCurrentCmd = liveStreamState.current_cmd;
        if (!s.active && liveStreamState.state === 'done') {{
          liveStreamState.lastCompletedFile = fname;
        }}
      }}

      if (s.active) liveStreamState.dismissed = false;

      const previewFile = liveStreamState.jobFilename || liveStreamState.filename;
      const panel = document.getElementById('dispatch-live-stream-panel');
      if (panel && !liveStreamState.dismissed && (s.active || (previewFile && liveStreamState.state !== 'idle'))) {{
        panel.classList.remove('hidden');
      }}

      if (previewFile) loadLivePreviewFile(previewFile);

      const dispSent = (!isMacro || !liveStreamState.jobFilename) ? liveStreamState.sent : liveStreamState.jobSent;
      const dispTotal = (!isMacro || !liveStreamState.jobFilename) ? liveStreamState.total : liveStreamState.jobTotal;
      const pct = dispTotal ? Math.min(100, Math.round((dispSent / dispTotal) * 100)) : 0;
      const setTxt = (id, v) => {{ const el = document.getElementById(id); if (el) el.innerText = v; }};
      setTxt('live-stream-filename', previewFile || '-');
      setTxt('live-stream-via', (liveStreamState.via || '-').toUpperCase());
      setTxt('live-stream-counter', `${{dispSent}} / ${{dispTotal}} (${{pct}}%)`);
      setTxt('live-stream-pct', `${{pct}}%`);
      setTxt('live-stream-cmd', liveStreamState.current_cmd || liveStreamState.jobCurrentCmd || '-');
      const statusMsg = (isMacro && liveStreamState.jobFilename)
        ? `Macro [${{fname}} ${{(s.active || liveStreamState.state === 'waiting_confirm') ? `${{liveStreamState.sent}}/${{liveStreamState.total}}` : liveStreamState.state}}] • Job preview preserved`
        : (liveStreamState.message || liveStreamState.state);
      setTxt('live-stream-message', statusMsg);

      if (liveStreamState.started_at > 0) {{
        const sec = Math.max(0, Math.floor((Date.now() / 1000) - liveStreamState.started_at));
        const mm = String(Math.floor(sec / 60)).padStart(2, '0');
        const ss = String(sec % 60).padStart(2, '0');
        setTxt('live-stream-elapsed', `${{mm}}:${{ss}}`);
      }}

      const bar = document.getElementById('live-stream-progress-bar');
      if (bar) bar.style.width = `${{pct}}%`;

      const displayState = (isMacro && liveStreamState.jobFilename && !s.active && liveStreamState.state === 'done')
        ? liveStreamState.jobState
        : liveStreamState.state;
      const badge = document.getElementById('live-stream-badge');
      if (badge) {{
        const map = {{
          running: ['bg-cyan-500/20 text-cyan-300 border-cyan-500/40', `<span class="w-2 h-2 rounded-full bg-cyan-400 animate-ping"></span><span>${{isMacro ? 'MACRO' : 'STREAMING'}}</span>`],
          waiting_confirm: ['bg-amber-500/20 text-amber-300 border-amber-500/40', '<span class="w-2 h-2 rounded-full bg-amber-400 animate-pulse"></span><span>M0 PAUSED</span>'],
          done: ['bg-amber-500/20 text-amber-300 border-amber-400/50', '<span>COMPLETED</span>'],
          aborted: ['bg-rose-500/20 text-rose-300 border-rose-500/40', '<span>STOPPED</span>'],
          error: ['bg-red-500/20 text-red-300 border-red-500/40', '<span>ERROR</span>']
        }};
        const [cls, inner] = map[displayState] || ['bg-slate-800 text-slate-300 border-slate-700', `<span>${{displayState.toUpperCase()}}</span>`];
        badge.className = `inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border font-mono text-[11px] font-bold ${{cls}}`;
        badge.innerHTML = inner;
      }}

      if (panel) {{
        panel.classList.toggle('border-cyan-500/40', !!s.active);
        panel.classList.toggle('border-amber-400/60', !s.active && displayState === 'done');
      }}

      syncLiveDoneButton();

      // Toggle Dispatch Stop Stream button
      const stopBtn = document.getElementById('btn-dispatch-stop-stream');
      if (stopBtn) {{
        stopBtn.disabled = !s.active;
        stopBtn.className = s.active
          ? 'inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-white border border-rose-400/50 font-semibold text-xs transition cursor-pointer animate-pulse shadow-sm shadow-rose-950/50'
          : 'inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800/70 text-slate-500 border border-slate-700/60 font-semibold text-xs transition cursor-not-allowed opacity-50';
      }}
      const liveStopBtn = document.getElementById('btn-live-stop');
      if (liveStopBtn) liveStopBtn.classList.toggle('hidden', !s.active);

      const stText = document.getElementById('fluidnc-status-text');
      if (stText && s.total && s.active) stText.innerText = `${{s.state}} (${{s.sent}}/${{s.total}})`;
      const rowBadge = document.getElementById('active-row-stream-badge');
      if (rowBadge && liveStreamState.active && !isMacro) {{
        rowBadge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-cyan-300"></span>${{liveStreamState.state === 'waiting_confirm' ? 'M0 PAUSED' : 'STREAMING'}} ${{liveStreamState.sent}}/${{liveStreamState.total}}`;
      }}

      drawLiveStreamCanvas();
      renderLiveExecutionWindow();

      if (prevActive !== liveStreamState.active || prevFile !== liveStreamState.filename || prevState !== liveStreamState.state || prevLastCompleted !== liveStreamState.lastCompletedFile) {{
        renderFluidNCDispatcher();
        renderDispatchMacrosBar();
        if (typeof renderDispatchRoutinesBar === 'function') renderDispatchRoutinesBar();
      }}
    }}

    function syncLiveDoneButton() {{
      const doneBtn = document.getElementById('btn-live-mark-done');
      if (!doneBtn) return;
      const targetFile = liveStreamState.lastCompletedFile || (!liveStreamState.isMacro ? liveStreamState.filename : '');
      const show = !!targetFile && !(liveStreamState.active && !liveStreamState.isMacro) && (liveStreamState.jobState === 'done' || liveStreamState.lastCompletedFile === targetFile);
      doneBtn.classList.toggle('hidden', !show);
      if (!show) return;
      const checked = dispatchDoneSet.has(targetFile);
      doneBtn.className = checked
        ? 'px-2.5 py-1 rounded-lg bg-emerald-900/60 hover:bg-emerald-800/70 text-emerald-300 border border-emerald-500/50 font-semibold cursor-pointer inline-flex items-center gap-1'
        : 'px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer inline-flex items-center gap-1 shadow-sm';
      doneBtn.innerHTML = checked
        ? '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg><span>Checked</span>'
        : '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg><span>Check File</span>';
    }}

    function toggleLiveStreamDone() {{
      const targetFile = liveStreamState.lastCompletedFile || liveStreamState.jobFilename || liveStreamState.filename;
      if (!targetFile) return;
      const nextState = !dispatchDoneSet.has(targetFile);
      toggleDispatchDone(targetFile, nextState);
      syncLiveDoneButton();
    }}

    async function stopOngoingStream() {{
      try {{
        appendBridgeConsoleLine('stop', 'Stopping active G-code stream...', '');
        await fetch(`${{getApiBase()}}/api/fluidnc_stream_action`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{ action: 'abort' }}))
        }});
        hideM0ConfirmModal();
        setTimeout(() => testFluidNCConnection(), 300);
      }} catch (e) {{
        alert('Stop stream failed: ' + e);
      }}
    }}

    async function triggerVirtualEStop() {{
      const btn = document.getElementById('btn-virtual-estop');
      if (btn) {{
        btn.classList.add('ring-4', 'ring-red-400');
        setTimeout(() => btn.classList.remove('ring-4', 'ring-red-400'), 700);
      }}
      try {{
        appendBridgeConsoleLine('estop', 'VIRTUAL E-STOP triggered!', '');
        await fetch(`${{getApiBase()}}/api/fluidnc_stream_action`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{ action: 'estop' }}))
        }});
        hideM0ConfirmModal();
        setTimeout(() => testFluidNCConnection(), 300);
      }} catch (e) {{
        alert('E-Stop command failed: ' + e);
      }}
    }}

    function startStreamStatusPolling(buttonEl) {{
      if (streamPollTimer) clearInterval(streamPollTimer);
      streamPollTimer = setInterval(async () => {{
        try {{
          const sRes = await fetch(`${{getApiBase()}}/api/fluidnc_stream_status${{machineQuerySuffix(false)}}`, {{ cache: 'no-store' }});
          const s = await sRes.json();
          updateLiveStreamTracking(s);
          const mSt = document.getElementById('macros-status');
          if (mSt && s.active) mSt.innerText = s.message || s.state;

          if (s.state === 'waiting_confirm') {{
            showM0ConfirmModal(s.prompt, s.filename, s.sent, s.total);
          }} else if (!s.active) {{
            clearInterval(streamPollTimer);
            streamPollTimer = null;
            hideM0ConfirmModal();
            if (buttonEl) {{
              buttonEl.disabled = false;
              buttonEl.classList.remove('opacity-50');
              if (s.state === 'done') {{
                buttonEl.classList.remove('bg-sky-600/20', 'text-sky-300');
                buttonEl.classList.add('bg-emerald-600', 'text-white');
              }}
            }}
            testFluidNCConnection();
            if (s.state === 'error') alert(s.message);
          }} else {{
            hideM0ConfirmModal();
          }}
        }} catch (e) {{}}
      }}, 350);
    }}

    async function showM0ConfirmModal(promptText, fname, sent, total) {{
      const modal = document.getElementById('m0-confirm-modal');
      if (!modal) return;
      const key = `${{fname || ''}}:${{sent || 0}}`;
      if (m0DismissedKey === key) return;
      if (m0ShownKey === key && !modal.classList.contains('hidden')) return;
      m0ShownKey = key;

      document.getElementById('m0-prompt-text').innerText = promptText || 'Operator pause (M0). Verify tool position & clamps before continuing.';
      document.getElementById('m0-file-meta').innerText = `${{fname || 'CNC Job'}} — Line ${{sent || 0}} / ${{total || 0}}`;
      const cachedPos = lastLiveToolPos && (lastLiveToolPos.wpos || lastLiveToolPos.mpos);
      if (cachedPos && document.getElementById('m0-live-pos')) {{
        document.getElementById('m0-live-pos').innerText = `X:${{cachedPos[0].toFixed(3)}}  Y:${{cachedPos[1].toFixed(3)}}  Z:${{cachedPos[2].toFixed(3)}} mm`;
      }}
      modal.classList.remove('hidden');

      try {{
        const stRes = await fetch(`${{getApiBase()}}/api/fluidnc_status?ip=${{encodeURIComponent(fluidncTargetIp)}}${{machineQuerySuffix(true)}}`, {{ cache: 'no-store' }});
        const stData = await stRes.json();
        const pos = stData.wpos || stData.mpos;
        if (pos && m0ShownKey === key && !modal.classList.contains('hidden') && document.getElementById('m0-live-pos')) {{
          document.getElementById('m0-live-pos').innerText = `X:${{pos[0].toFixed(3)}}  Y:${{pos[1].toFixed(3)}}  Z:${{pos[2].toFixed(3)}} mm`;
        }}
      }} catch (e) {{}}
    }}

    function hideM0ConfirmModal() {{
      m0ShownKey = '';
      document.getElementById('m0-confirm-modal')?.classList.add('hidden');
    }}

    async function sendM0Action(action) {{
      if (m0ShownKey) m0DismissedKey = m0ShownKey;
      hideM0ConfirmModal();
      updateLiveStreamTracking({{
        ...liveStreamState,
        active: action !== 'abort',
        state: action === 'abort' ? 'aborted' : 'running',
        prompt: '',
        message: action === 'abort' ? 'Stopping...' : `Resuming ${{liveStreamState.filename || 'G-code'}}...`
      }});
      try {{
        const res = await fetch(`${{getApiBase()}}/api/fluidnc_stream_action`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{ action: action }}))
        }});
        const d = await res.json();
        if (d && d.stream) updateLiveStreamTracking(d.stream);
      }} catch (e) {{
        alert('Action failed: ' + e);
      }}
    }}

    function togglePrinterPanel() {{
      const p = document.getElementById('stm32-printer-panel');
      if (!p) return;
      p.classList.toggle('hidden');
      if (!p.classList.contains('hidden')) loadPrinterSettings();
    }}

    async function loadPrinterSettings() {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/printer_ports`);
        const data = await res.json();
        const sel = document.getElementById('printer-port-select');
        if (sel) {{
          const cur = (data.config && data.config.port) || 'auto';
          let opts = `<option value="auto" ${{cur === 'auto' ? 'selected' : ''}}>Auto-Detect STM32 USB</option>`;
          (data.ports || []).forEach(p => {{
            const tag = p.is_stm32 ? ' [STM32]' : '';
            opts += `<option value="${{p.device}}" ${{cur === p.device ? 'selected' : ''}}>${{p.device}} (${{p.label}})${{tag}}</option>`;
          }});
          sel.innerHTML = opts;
        }}
        if (data.config) {{
          if (document.getElementById('printer-baud-select')) document.getElementById('printer-baud-select').value = String(data.config.baudrate || 115200);
          if (document.getElementById('printer-dpi-select')) document.getElementById('printer-dpi-select').value = String(data.config.dpi || 600);
          if (document.getElementById('printer-uv-input')) document.getElementById('printer-uv-input').value = String(data.config.uv_led_power_pct ?? 85);
          if (document.getElementById('printer-xoff-input')) document.getElementById('printer-xoff-input').value = String(data.config.x_offset_mm ?? 0);
          if (document.getElementById('printer-yoff-input')) document.getElementById('printer-yoff-input').value = String(data.config.y_offset_mm ?? 0);
        }}
      }} catch (e) {{}}
    }}

    async function savePrinterSettings() {{
      const st = document.getElementById('printer-usb-status');
      const payload = {{
        port: document.getElementById('printer-port-select')?.value || 'auto',
        baudrate: Number(document.getElementById('printer-baud-select')?.value || 115200),
        dpi: Number(document.getElementById('printer-dpi-select')?.value || 600),
        uv_led_power_pct: Number(document.getElementById('printer-uv-input')?.value || 85),
        x_offset_mm: Number(document.getElementById('printer-xoff-input')?.value || 0),
        y_offset_mm: Number(document.getElementById('printer-yoff-input')?.value || 0),
      }};
      try {{
        const res = await fetch(`${{getApiBase()}}/api/printer_config`, {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }}, body: JSON.stringify(payload)
        }});
        const d = await res.json();
        if (st) st.innerText = d.success ? 'Saved' : ('Error: ' + (d.error || ''));
      }} catch (e) {{ if (st) st.innerText = 'Save failed'; }}
    }}

    async function testPrinterUSB() {{
      const st = document.getElementById('printer-usb-status');
      if (st) st.innerText = 'Testing USB...';
      try {{
        const res = await fetch(`${{getApiBase()}}/api/printer_test`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{
            port: document.getElementById('printer-port-select')?.value || 'auto',
            baudrate: Number(document.getElementById('printer-baud-select')?.value || 115200),
          }})
        }});
        const d = await res.json();
        if (st) st.innerText = d.message || d.error || (d.success ? 'Connected' : 'Failed');
      }} catch (e) {{ if (st) st.innerText = 'USB test error'; }}
    }}

    async function printSilkscreenViaSTM32(filename, buttonEl) {{
      if (buttonEl) {{ buttonEl.disabled = true; buttonEl.classList.add('opacity-50'); }}
      try {{
        const res = await fetch(`${{getApiBase()}}/api/printer_print`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ filename: filename }})
        }});
        const d = await res.json();
        if (d.success) {{
          if (buttonEl) {{ buttonEl.classList.remove('bg-purple-600'); buttonEl.classList.add('bg-emerald-600'); }}
          alert('Silkscreen sent to STM32 Inkjet: ' + d.message);
        }} else {{
          alert('Printer error: ' + (d.message || d.error));
        }}
      }} catch (e) {{
        alert('Printer request failed: ' + e);
      }} finally {{
        if (buttonEl) {{ buttonEl.disabled = false; buttonEl.classList.remove('opacity-50'); }}
      }}
    }}

    function toggleFluidNCFrame() {{
      const panel = document.getElementById('fluidnc-embedded-panel');
      const iframe = document.getElementById('fluidnc-iframe');
      if (!panel || !iframe) return;

      const isHidden = panel.classList.contains('hidden');
      if (isHidden) {{
        panel.classList.remove('hidden');
        if (iframe.src === 'about:blank' || !iframe.src) {{
          iframe.src = `http://${{fluidncTargetIp}}`;
        }}
      }} else {{
        panel.classList.add('hidden');
      }}
    }}

    function reloadFluidNCFrame() {{
      const iframe = document.getElementById('fluidnc-iframe');
      if (iframe) {{
        iframe.src = `http://${{fluidncTargetIp}}?t=${{Date.now()}}`;
      }}
    }}

    const gcodeDirAbs = {json.dumps(os.path.abspath("manufacture_gcode"))};

    function getFullGCodePath(filename) {{
      const sep = gcodeDirAbs.includes('\\\\') ? '\\\\' : '/';
      return `${{gcodeDirAbs}}${{sep}}${{filename}}`;
    }}

    function copyGCodePath(filename, buttonEl) {{
      const fullPath = getFullGCodePath(filename);
      const showCopied = () => {{
        if (!buttonEl) return;
        const orig = buttonEl.innerHTML;
        buttonEl.innerHTML = '✓ Copied!';
        buttonEl.classList.add('bg-emerald-600', 'text-white', 'border-emerald-500');
        setTimeout(() => {{
          buttonEl.innerHTML = orig;
          buttonEl.classList.remove('bg-emerald-600', 'text-white', 'border-emerald-500');
        }}, 1600);
      }};

      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(fullPath).then(showCopied).catch(() => fallbackCopy(fullPath, showCopied));
      }} else {{
        fallbackCopy(fullPath, showCopied);
      }}
    }}

    function fallbackCopy(text, cb) {{
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try {{
        document.execCommand('copy');
        if (cb) cb();
      }} catch (e) {{
        prompt('Copy file path:', text);
      }}
      document.body.removeChild(ta);
    }}

    function onGCodeDragStart(e, filename) {{
      const host = window.location.host || 'localhost:8088';
      const proto = window.location.protocol.startsWith('http') ? window.location.protocol : 'http:';
      const fullUrl = `${{proto}}//${{host}}/manufacture_gcode/${{filename}}`;

      e.dataTransfer.setData('DownloadURL', `application/octet-stream:${{filename}}:${{fullUrl}}`);
      e.dataTransfer.setData('text/plain', filename);
      e.dataTransfer.setData('text/uri-list', fullUrl);
      e.dataTransfer.effectAllowed = 'copyMove';
    }}

    async function fetchGCodeText(filename) {{
      const candidates = [
        `${{getApiBase()}}/manufacture_gcode/${{filename}}`,
        `../manufacture_gcode/${{filename}}`,
        `./manufacture_gcode/${{filename}}`,
      ];
      for (const url of candidates) {{
        if (!url || url.startsWith('/manufacture_gcode') && window.location.protocol === 'file:') continue;
        try {{
          const res = await fetch(url, {{ cache: 'no-store' }});
          if (res.ok) return await res.text();
        }} catch (e) {{}}
      }}
      throw new Error('Could not fetch G-code via HTTP. Start local server with: python3 gcode_paralel_manufacture.py --serve');
    }}

    async function sendGCodeToFluidNC(filename, buttonEl, runAfterUpload = false) {{
      const ip = fluidncTargetIp;
      const targetSelect = document.getElementById('fluidnc-target-select');
      const target = targetSelect ? targetSelect.value : 'sd';
      const fw = activeMachineProfile?.firmware || 'fluidnc';
      const supportsSd = activeMachineProfile?.firmware_info?.supports_sd_upload ?? true;

      if (!supportsSd) {{
        alert(`${{activeMachineProfile?.name || fw.toUpperCase()}} (${{fw.toUpperCase()}}) streams directly over USB/TCP. Click the "Stream Live" arrow button instead of Upload.`);
        return false;
      }}

      if (fw === 'fluidnc' && target === 'sd' && !fluidncSdMounted) {{
        alert(
          `FluidNC at ${{ip}} reports 'No SD card' mounted in the TF/SD slot.\\n\\n` +
          `To upload and run files on FluidNC:\\n` +
          `1. Insert a FAT32 micro-SD card into the MKS-DLC32 board, OR\\n` +
          `2. Click '📋 Copy Path' and load the file into FluidNC FigUI, OR\\n` +
          `3. Click '👁️ View G-Code' to inspect the toolpath directly in this dashboard.`
        );
        return false;
      }}

      let origText = '';
      if (buttonEl) {{
        origText = buttonEl.innerHTML;
        buttonEl.disabled = true;
        buttonEl.innerHTML = `<svg class="animate-spin w-3 h-3 text-white inline" viewBox="0 0 24 24" fill="none" stroke="currentColor"><circle cx="12" cy="12" r="10" stroke-opacity="0.25"/><path d="M12 2a10 10 0 0 1 10 10" stroke-linecap="round"/></svg> ${{runAfterUpload ? 'Uploading & Starting...' : 'Uploading...'}}`;
      }}

      try {{
        const res = await fetch(`${{getApiBase()}}/api/send_existing_gcode`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{ filename: filename, target: target, run: runAfterUpload }}))
        }});
        const data = await res.json();
        if (data.success) {{
          fluidncSentFiles.add(filename);
          if (buttonEl) {{
            buttonEl.innerHTML = runAfterUpload ? '▶ Running on CNC' : `✓ Uploaded (/${{target}}/)`;
            buttonEl.className = 'px-2.5 py-1 rounded-lg bg-emerald-600 text-white font-medium text-xs flex items-center gap-1 shadow-sm';
            buttonEl.disabled = false;
          }}
          return true;
        }} else {{
          if (buttonEl) {{
            buttonEl.disabled = false;
            buttonEl.innerHTML = `⚠️ Retry`;
            buttonEl.className = 'px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-medium text-xs flex items-center gap-1 shadow-sm';
          }}
          alert(`FluidNC upload failed for ${{filename}}: ${{data.message || data.error}}`);
          return false;
        }}
      }} catch (err) {{
        try {{
          const text = await fetchGCodeText(filename);
          const blob = new Blob([text], {{ type: 'application/octet-stream' }});
          const remoteName = `/${{filename}}`;
          const formData = new FormData();
          formData.append('path', '/');
          formData.append(`${{remoteName}}S`, String(blob.size));
          formData.append('myfile[]', blob, remoteName);
          const endpoint = (target === 'sd') ? `http://${{ip}}/upload` : `http://${{ip}}/files`;
          const direct = await fetch(endpoint, {{ method: 'POST', body: formData }});
          if (direct.ok) {{
            const respTxt = await direct.text();
            if (respTxt.includes('No SD card')) {{
              throw new Error('No SD card mounted on FluidNC');
            }}
            if (runAfterUpload) {{
              const runCmd = (target === 'sd') ? `$SD/Run=${{remoteName}}` : `$LocalFS/Run=${{remoteName}}`;
              await sendFluidNCRealtime(runCmd);
            }}
            fluidncSentFiles.add(filename);
            if (buttonEl) {{
              buttonEl.innerHTML = runAfterUpload ? '▶ Running on CNC' : `✓ Uploaded (/${{target}}/)`;
              buttonEl.className = 'px-2.5 py-1 rounded-lg bg-emerald-600 text-white font-medium text-xs flex items-center gap-1 shadow-sm';
              buttonEl.disabled = false;
            }}
            return true;
          }}
        }} catch (e2) {{}}

        if (buttonEl) {{
          buttonEl.disabled = false;
          buttonEl.innerHTML = origText || '⚠️ Error';
          buttonEl.className = 'px-2.5 py-1 rounded-lg bg-red-600 hover:bg-red-500 text-white font-medium text-xs flex items-center gap-1 shadow-sm';
        }}
        alert(`Cannot upload to FluidNC at ${{ip}}. Ensure the controller is online, a FAT32 micro-SD card is inserted, or run 'python3 gcode_paralel_manufacture.py --serve'.`);
        return false;
      }}
    }}

    // -------------------------------------------------------------------
    // Interactive Built-In G-Code Toolpath Viewer
    // -------------------------------------------------------------------
    const BED_TOTAL_W = 275.0;
    const BED_TOTAL_H = 170.0;
    const BED_MILL_W = 260.0;
    const BED_MILL_H = 170.0;

    let gcodeViewerState = {{
      filename: '',
      rawLines: [],
      segments: [],
      drills: [],
      bounds: {{ minX: 0, maxX: BED_TOTAL_W, minY: 0, maxY: BED_TOTAL_H, minZ: 0, maxZ: 5 }},
      stats: {{ cutDist: 0, rapidDist: 0, drillCount: 0 }},
      viewMode: '2d', // '2d' or '3d'
      view: {{ ox: 40, oy: 40, scale: 2.0 }},
      cam3d: {{ yaw: -0.65, pitch: 0.72, zoom: 2.4, panX: 0, panY: 0, zExag: 4.0 }},
      showRapids: true,
      showDrills: true,
      showBed: true,
      progressIdx: 0,
      simT: 1.0, // fractional interpolation along active segment [0..1]
      speedPct: 100,
      playing: false,
      rafId: null,
      lastFrameTs: 0,
      dragging: false,
      dragMode: 'pan', // 'pan' or 'orbit'
      lastMouse: {{ x: 0, y: 0 }}
    }};

    async function openGCodeViewer(filename) {{
      const modal = document.getElementById('gcode-viewer-modal');
      const titleEl = document.getElementById('gv-filename');
      const pathEl = document.getElementById('gv-filepath');
      const fallbackBanner = document.getElementById('gv-file-fallback');
      if (!modal) return;

      gcodeViewerState.filename = filename;
      if (titleEl) titleEl.innerText = filename;
      if (pathEl) pathEl.innerText = getFullGCodePath(filename);
      stopGCodePlayback();
      modal.classList.remove('hidden');
      document.body.style.overflow = 'hidden';

      try {{
        const text = await fetchGCodeText(filename);
        if (fallbackBanner) fallbackBanner.classList.add('hidden');
        loadGCodeIntoViewer(text, filename);
      }} catch (err) {{
        if (fallbackBanner) fallbackBanner.classList.remove('hidden');
        loadGCodeIntoViewer('; Could not auto-fetch via file:// CORS.\\n; Click "Load Local File" above or run: python3 gcode_paralel_manufacture.py --serve\\n', filename);
      }}
    }}

    function closeGCodeViewer() {{
      stopGCodePlayback();
      const modal = document.getElementById('gcode-viewer-modal');
      if (modal) modal.classList.add('hidden');
      document.body.style.overflow = '';
    }}

    function handleLocalGCodeFileSelect(inputEl) {{
      const file = inputEl.files && inputEl.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (e) => {{
        const fallbackBanner = document.getElementById('gv-file-fallback');
        if (fallbackBanner) fallbackBanner.classList.add('hidden');
        gcodeViewerState.filename = file.name;
        const titleEl = document.getElementById('gv-filename');
        if (titleEl) titleEl.innerText = file.name;
        loadGCodeIntoViewer(e.target.result, file.name);
      }};
      reader.readAsText(file);
    }}

    function parseGCodeToolpath(text) {{
      const lines = text.split(/\\r?\\n/);
      const segments = [];
      const drills = [];
      let x = 0, y = 0, z = 5;
      let motion = 0; // 0=G0, 1=G1, 2=G2, 3=G3
      let feed = 300;
      let absMode = true;
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
      let cutDist = 0, rapidDist = 0;

      for (let i = 0; i < lines.length; i++) {{
        let raw = lines[i].trim().split(';')[0];
        while (/\\([^()]*\\)/.test(raw)) raw = raw.replace(/\\([^()]*\\)/g, '');
        const stripped = raw.trim().toUpperCase();
        if (!stripped) continue;

        if (/\\bG90\\b/.test(stripped)) absMode = true;
        if (/\\bG91\\b/.test(stripped)) absMode = false;
        const gMatch = stripped.match(/\\bG0*([0-3])\\b/);
        if (gMatch) motion = parseInt(gMatch[1], 10);

        const fm = stripped.match(/F(\\d+(?:\\.\\d+)?)/);
        if (fm) feed = Math.max(10, parseFloat(fm[1]));

        const xm = stripped.match(/X(-?\\d+(?:\\.\\d+)?)/);
        const ym = stripped.match(/Y(-?\\d+(?:\\.\\d+)?)/);
        const zm = stripped.match(/Z(-?\\d+(?:\\.\\d+)?)/);

        const nx = xm ? (absMode ? parseFloat(xm[1]) : x + parseFloat(xm[1])) : x;
        const ny = ym ? (absMode ? parseFloat(ym[1]) : y + parseFloat(ym[1])) : y;
        const nz = zm ? (absMode ? parseFloat(zm[1]) : z + parseFloat(zm[1])) : z;

        const movedXY = (nx !== x || ny !== y);
        const movedZ = (nz !== z);

        if (movedXY || movedZ) {{
          const dist3d = Math.hypot(nx - x, ny - y, nz - z);
          const dist2d = Math.hypot(nx - x, ny - y);
          const isRapid = (motion === 0);
          if (isRapid) rapidDist += dist2d;
          else cutDist += dist2d;

          if (!movedXY && nz < z && nz < 0) {{
            drills.push({{ x: nx, y: ny, z: nz, zTop: z, lineIdx: i }});
          }}

          segments.push({{
            x1: x, y1: y, z1: z,
            x2: nx, y2: ny, z2: nz,
            rapid: isRapid || (!movedXY && nz > z),
            motion: motion,
            feed: isRapid ? 1500 : feed,
            len: Math.max(0.05, dist3d),
            lineIdx: i
          }});

          minX = Math.min(minX, x, nx);
          maxX = Math.max(maxX, x, nx);
          minY = Math.min(minY, y, ny);
          maxY = Math.max(maxY, y, ny);
          minZ = Math.min(minZ, z, nz);
          maxZ = Math.max(maxZ, z, nz);
          x = nx; y = ny; z = nz;
        }}
      }}

      if (!isFinite(minX)) {{ minX = 0; maxX = BED_TOTAL_W; minY = 0; maxY = BED_TOTAL_H; }}
      if (!isFinite(minZ)) {{ minZ = 0; maxZ = 5; }}
      return {{
        lines,
        segments,
        drills,
        bounds: {{ minX, maxX, minY, maxY, minZ, maxZ }},
        stats: {{ cutDist, rapidDist, drillCount: drills.length }}
      }};
    }}

    function loadGCodeIntoViewer(text, filename) {{
      const parsed = parseGCodeToolpath(text);
      gcodeViewerState.rawLines = parsed.lines;
      gcodeViewerState.segments = parsed.segments;
      gcodeViewerState.drills = parsed.drills;
      gcodeViewerState.bounds = parsed.bounds;
      gcodeViewerState.stats = parsed.stats;
      gcodeViewerState.progressIdx = parsed.segments.length;
      gcodeViewerState.simT = 1.0;

      const slider = document.getElementById('gv-progress-slider');
      if (slider) {{
        slider.max = Math.max(1, parsed.segments.length);
        slider.value = parsed.segments.length;
      }}

      const statsEl = document.getElementById('gv-stats');
      if (statsEl) {{
        const b = parsed.bounds;
        statsEl.innerHTML =
          `<span class="px-2 py-0.5 rounded bg-slate-800 text-slate-200">Lines: <b>${{parsed.lines.length}}</b></span>` +
          `<span class="px-2 py-0.5 rounded bg-emerald-950/60 text-emerald-300 border border-emerald-500/30">Cut: <b>${{parsed.stats.cutDist.toFixed(1)}} mm</b></span>` +
          `<span class="px-2 py-0.5 rounded bg-sky-950/60 text-sky-300 border border-sky-500/30">Rapid: <b>${{parsed.stats.rapidDist.toFixed(1)}} mm</b></span>` +
          `<span class="px-2 py-0.5 rounded bg-amber-950/60 text-amber-300 border border-amber-500/30">Plunges: <b>${{parsed.stats.drillCount}}</b></span>` +
          `<span class="px-2 py-0.5 rounded bg-indigo-950/60 text-indigo-300 border border-indigo-500/30">Mill Bed: <b>260&times;170</b> / Total: <b>275&times;170</b></span>` +
          `<span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300">X:[${{b.minX.toFixed(1)}}..${{b.maxX.toFixed(1)}}] Y:[${{b.minY.toFixed(1)}}..${{b.maxY.toFixed(1)}}] Z:[${{b.minZ.toFixed(2)}}..${{b.maxZ.toFixed(2)}}]</span>`;
      }}

      const codeBox = document.getElementById('gv-source-code');
      if (codeBox) {{
        const previewLines = parsed.lines.slice(0, 600).map((l, idx) =>
          `<div id="gv-line-${{idx}}" class="flex gap-2 px-2 py-0.5 hover:bg-slate-800/70"><span class="text-slate-600 select-none w-10 text-right">${{idx + 1}}</span><span class="text-slate-200 whitespace-pre">${{l.replace(/</g, '&lt;')}}</span></div>`
        ).join('');
        const extra = parsed.lines.length > 600 ? `<div class="p-2 text-amber-400 italic">... showing first 600 of ${{parsed.lines.length}} lines</div>` : '';
        codeBox.innerHTML = previewLines + extra;
      }}

      setGCodeSpeedPct(gcodeViewerState.speedPct);
      fitGCodeView();
      updateSimTelemetry();
    }}

    function setGCodeViewMode(mode) {{
      gcodeViewerState.viewMode = mode === '3d' ? '3d' : '2d';
      const btn2d = document.getElementById('gv-mode-2d');
      const btn3d = document.getElementById('gv-mode-3d');
      const presetWrap = document.getElementById('gv-3d-presets');
      if (btn2d && btn3d) {{
        btn2d.className = gcodeViewerState.viewMode === '2d'
          ? 'px-2.5 py-1 rounded-l-lg bg-cyan-600 text-white font-semibold text-xs cursor-pointer'
          : 'px-2.5 py-1 rounded-l-lg bg-slate-800 text-slate-300 hover:text-white font-semibold text-xs cursor-pointer';
        btn3d.className = gcodeViewerState.viewMode === '3d'
          ? 'px-2.5 py-1 rounded-r-lg bg-cyan-600 text-white font-semibold text-xs cursor-pointer'
          : 'px-2.5 py-1 rounded-r-lg bg-slate-800 text-slate-300 hover:text-white font-semibold text-xs cursor-pointer';
      }}
      if (presetWrap) {{
        presetWrap.classList.toggle('hidden', gcodeViewerState.viewMode !== '3d');
      }}
      fitGCodeView();
    }}

    function setGCode3DPreset(preset) {{
      const c = gcodeViewerState.cam3d;
      if (preset === 'iso') {{ c.yaw = -0.65; c.pitch = 0.72; }}
      else if (preset === 'front') {{ c.yaw = 0.0; c.pitch = 0.25; }}
      else if (preset === 'side') {{ c.yaw = -Math.PI / 2; c.pitch = 0.3; }}
      c.panX = 0; c.panY = 0;
      renderGCodeCanvas();
    }}

    function setGCodeSpeedPct(pct) {{
      gcodeViewerState.speedPct = pct;
      document.querySelectorAll('.gv-speed-btn').forEach(btn => {{
        const val = parseInt(btn.dataset.pct, 10);
        btn.className = (val === pct)
          ? 'gv-speed-btn px-2 py-0.5 rounded bg-amber-500 text-slate-950 font-bold text-[11px] cursor-pointer shadow-sm'
          : 'gv-speed-btn px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] cursor-pointer';
      }});
    }}

    function fitGCodeView() {{
      const canvas = document.getElementById('gv-canvas');
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      canvas.width = Math.max(400, rect.width || 720);
      canvas.height = Math.max(320, rect.height || 460);

      const b = gcodeViewerState.bounds;
      const minX = Math.min(0, b.minX);
      const maxX = Math.max(BED_TOTAL_W, b.maxX);
      const minY = Math.min(0, b.minY);
      const maxY = Math.max(BED_TOTAL_H, b.maxY);

      if (gcodeViewerState.viewMode === '2d') {{
        const w = Math.max(10, maxX - minX);
        const h = Math.max(10, maxY - minY);
        const pad = 34;
        const scale = Math.min((canvas.width - 2 * pad) / w, (canvas.height - 2 * pad) / h);
        gcodeViewerState.view.scale = scale;
        gcodeViewerState.view.ox = (canvas.width - w * scale) / 2 - minX * scale;
        gcodeViewerState.view.oy = (canvas.height + h * scale) / 2 + minY * scale;
      }} else {{
        gcodeViewerState.cam3d.zoom = Math.min(canvas.width / 360, canvas.height / 260) * 1.15;
        gcodeViewerState.cam3d.panX = 0;
        gcodeViewerState.cam3d.panY = 0;
      }}
      renderGCodeCanvas();
    }}

    function project3D(x, y, z, w, h) {{
      const c = gcodeViewerState.cam3d;
      // Center around bed center (137.5, 85, 0)
      const cx = x - BED_TOTAL_W / 2;
      const cy = y - BED_TOTAL_H / 2;
      const cz = z * c.zExag;

      const cosY = Math.cos(c.yaw), sinY = Math.sin(c.yaw);
      const cosP = Math.cos(c.pitch), sinP = Math.sin(c.pitch);

      // Rotate around Z (yaw) then X (pitch)
      const rx = cx * cosY - cy * sinY;
      const ry = cx * sinY + cy * cosY;
      const rz = cz;

      const py = ry * cosP - rz * sinP;
      const pz = ry * sinP + rz * cosP;

      const fov = 900;
      const dist = fov / Math.max(120, fov - py);
      const sx = w / 2 + c.panX + rx * c.zoom * dist;
      const sy = h / 2 + c.panY - pz * c.zoom * dist;
      return {{ x: sx, y: sy, depth: py }};
    }}

    function getActiveToolPos() {{
      const segs = gcodeViewerState.segments;
      const idx = gcodeViewerState.progressIdx;
      if (!segs.length || idx <= 0) return {{ x: 0, y: 0, z: 5, feed: 0, motion: 0, lineIdx: 0 }};
      const clampedIdx = Math.min(segs.length, idx);
      const seg = segs[clampedIdx - 1];
      const t = Math.max(0, Math.min(1, gcodeViewerState.simT));
      return {{
        x: seg.x1 + (seg.x2 - seg.x1) * t,
        y: seg.y1 + (seg.y2 - seg.y1) * t,
        z: seg.z1 + (seg.z2 - seg.z1) * t,
        feed: seg.feed,
        motion: seg.motion,
        lineIdx: seg.lineIdx
      }};
    }}

    function updateSimTelemetry() {{
      const hud = document.getElementById('gv-sim-hud');
      if (!hud) return;
      const pos = getActiveToolPos();
      const segs = gcodeViewerState.segments;
      const pct = segs.length ? Math.round((gcodeViewerState.progressIdx / segs.length) * 100) : 0;
      hud.innerHTML =
        `<span>X: <b class="text-red-300">${{pos.x.toFixed(2)}}</b></span>` +
        `<span>Y: <b class="text-emerald-300">${{pos.y.toFixed(2)}}</b></span>` +
        `<span>Z: <b class="text-sky-300">${{pos.z.toFixed(2)}}</b></span>` +
        `<span>G${{pos.motion}} F${{pos.feed}}</span>` +
        `<span>Line: <b>${{pos.lineIdx + 1}}</b></span>` +
        `<span class="text-cyan-300 font-bold">${{pct}}%</span>`;
    }}

    function renderGCodeCanvas() {{
      const canvas = document.getElementById('gv-canvas');
      if (!canvas) return;
      if (gcodeViewerState.viewMode === '3d') {{
        renderGCodeCanvas3D(canvas);
      }} else {{
        renderGCodeCanvas2D(canvas);
      }}
      updateSimTelemetry();
    }}

    function renderGCodeCanvas2D(canvas) {{
      const ctx = canvas.getContext('2d');
      const {{ ox, oy, scale }} = gcodeViewerState.view;
      const w = canvas.width, h = canvas.height;

      ctx.fillStyle = '#070a10';
      ctx.fillRect(0, 0, w, h);

      const toX = x => ox + x * scale;
      const toY = y => oy - y * scale;

      // 1. Total Bed (0..275 x 0..170) & Milling Bed (0..260 x 0..170)
      if (gcodeViewerState.showBed) {{
        // Total bed background
        ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
        ctx.fillRect(toX(0), toY(BED_TOTAL_H), BED_TOTAL_W * scale, BED_TOTAL_H * scale);

        // Non-milling probe/reserve strip (X: 260..275, Y: 0..170)
        ctx.fillStyle = 'rgba(245, 158, 11, 0.10)';
        ctx.fillRect(toX(BED_MILL_W), toY(BED_TOTAL_H), (BED_TOTAL_W - BED_MILL_W) * scale, BED_TOTAL_H * scale);

        // Bed Grid (10mm minor, 50mm major) strictly on 0..275 x 0..170
        ctx.lineWidth = 1;
        for (let gx = 0; gx <= BED_TOTAL_W; gx += 10) {{
          ctx.strokeStyle = (gx % 50 === 0) ? 'rgba(56,189,248,0.22)' : 'rgba(148,163,184,0.08)';
          ctx.beginPath(); ctx.moveTo(toX(gx), toY(0)); ctx.lineTo(toX(gx), toY(BED_TOTAL_H)); ctx.stroke();
        }}
        for (let gy = 0; gy <= BED_TOTAL_H; gy += 10) {{
          ctx.strokeStyle = (gy % 50 === 0) ? 'rgba(56,189,248,0.22)' : 'rgba(148,163,184,0.08)';
          ctx.beginPath(); ctx.moveTo(toX(0), toY(gy)); ctx.lineTo(toX(BED_TOTAL_W), toY(gy)); ctx.stroke();
        }}

        // Total Bed Border (0..275 x 0..170)
        ctx.strokeStyle = '#94a3b8';
        ctx.lineWidth = 1.5;
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(toX(0), toY(BED_TOTAL_H), BED_TOTAL_W * scale, BED_TOTAL_H * scale);
        ctx.setLineDash([]);

        // Milling Bed Border (0..260 x 0..170)
        ctx.strokeStyle = '#38bdf8';
        ctx.lineWidth = 2;
        ctx.strokeRect(toX(0), toY(BED_MILL_H), BED_MILL_W * scale, BED_MILL_H * scale);

        // Bed Ruler Labels
        ctx.fillStyle = '#94a3b8';
        ctx.font = '10px monospace';
        [0, 50, 100, 150, 200, 250, 260, 275].forEach(gx => {{
          ctx.fillText(String(gx), toX(gx) - 6, toY(0) + 13);
        }});
        [0, 50, 100, 150, 170].forEach(gy => {{
          ctx.fillText(String(gy), toX(0) - 24, toY(gy) + 3);
        }});

        ctx.fillStyle = '#38bdf8';
        ctx.font = 'bold 11px monospace';
        ctx.fillText('Milling Bed: X 0..260mm, Y 0..170mm', toX(4), toY(BED_TOTAL_H) - 8);
        ctx.fillStyle = '#fbbf24';
        ctx.fillText('Total: 275x170', toX(BED_MILL_W - 20), toY(BED_TOTAL_H) - 8);
      }}

      // Origin (0,0) axes
      ctx.strokeStyle = 'rgba(239,68,68,0.85)';
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(toX(0), toY(0)); ctx.lineTo(toX(18), toY(0)); ctx.stroke();
      ctx.strokeStyle = 'rgba(34,197,94,0.85)';
      ctx.beginPath(); ctx.moveTo(toX(0), toY(0)); ctx.lineTo(toX(0), toY(18)); ctx.stroke();

      const segs = gcodeViewerState.segments;
      const limit = Math.min(segs.length, gcodeViewerState.progressIdx);

      // Draw rapids
      if (gcodeViewerState.showRapids && limit > 0) {{
        ctx.strokeStyle = 'rgba(56,189,248,0.40)';
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        for (let i = 0; i < limit; i++) {{
          const s = segs[i];
          if (!s.rapid) continue;
          const endT = (i === limit - 1) ? gcodeViewerState.simT : 1.0;
          ctx.moveTo(toX(s.x1), toY(s.y1));
          ctx.lineTo(toX(s.x1 + (s.x2 - s.x1) * endT), toY(s.y1 + (s.y2 - s.y1) * endT));
        }}
        ctx.stroke();
        ctx.setLineDash([]);
      }}

      // Draw cuts
      if (limit > 0) {{
        ctx.strokeStyle = '#10b981';
        ctx.lineWidth = Math.max(1.3, Math.min(3.5, scale * 0.25));
        ctx.beginPath();
        for (let i = 0; i < limit; i++) {{
          const s = segs[i];
          if (s.rapid) continue;
          const endT = (i === limit - 1) ? gcodeViewerState.simT : 1.0;
          ctx.moveTo(toX(s.x1), toY(s.y1));
          ctx.lineTo(toX(s.x1 + (s.x2 - s.x1) * endT), toY(s.y1 + (s.y2 - s.y1) * endT));
        }}
        ctx.stroke();
      }}

      // Draw drill plunges
      if (gcodeViewerState.showDrills) {{
        ctx.fillStyle = '#f59e0b';
        const maxLine = limit > 0 ? segs[limit - 1].lineIdx : -1;
        for (const d of gcodeViewerState.drills) {{
          if (d.lineIdx > maxLine) continue;
          ctx.beginPath();
          ctx.arc(toX(d.x), toY(d.y), Math.max(2.2, Math.min(5, scale * 0.4)), 0, Math.PI * 2);
          ctx.fill();
        }}
      }}

      // Active simulated toolhead marker
      if (limit > 0 && limit <= segs.length) {{
        const pos = getActiveToolPos();
        ctx.fillStyle = pos.motion === 0 ? '#38bdf8' : '#22d3ee';
        ctx.beginPath();
        ctx.arc(toX(pos.x), toY(pos.y), 6, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 2;
        ctx.stroke();
      }}
    }}

    function renderGCodeCanvas3D(canvas) {{
      const ctx = canvas.getContext('2d');
      const w = canvas.width, h = canvas.height;
      ctx.fillStyle = '#070a10';
      ctx.fillRect(0, 0, w, h);

      const p = (x, y, z) => project3D(x, y, z, w, h);

      if (gcodeViewerState.showBed) {{
        // Total Bed Floor Polygon (0..275 x 0..170 at Z=0)
        const b0 = p(0, 0, 0), b1 = p(BED_TOTAL_W, 0, 0), b2 = p(BED_TOTAL_W, BED_TOTAL_H, 0), b3 = p(0, BED_TOTAL_H, 0);
        ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
        ctx.beginPath();
        ctx.moveTo(b0.x, b0.y); ctx.lineTo(b1.x, b1.y); ctx.lineTo(b2.x, b2.y); ctx.lineTo(b3.x, b3.y);
        ctx.closePath();
        ctx.fill();

        // Reserve Strip (260..275)
        const r0 = p(BED_MILL_W, 0, 0), r1 = p(BED_TOTAL_W, 0, 0), r2 = p(BED_TOTAL_W, BED_TOTAL_H, 0), r3 = p(BED_MILL_W, BED_TOTAL_H, 0);
        ctx.fillStyle = 'rgba(245, 158, 11, 0.12)';
        ctx.beginPath();
        ctx.moveTo(r0.x, r0.y); ctx.lineTo(r1.x, r1.y); ctx.lineTo(r2.x, r2.y); ctx.lineTo(r3.x, r3.y);
        ctx.closePath();
        ctx.fill();

        // 3D Bed Grid (10mm minor, 50mm major)
        ctx.lineWidth = 1;
        for (let gx = 0; gx <= BED_TOTAL_W; gx += 10) {{
          ctx.strokeStyle = (gx % 50 === 0) ? 'rgba(56,189,248,0.22)' : 'rgba(148,163,184,0.08)';
          const a = p(gx, 0, 0), b = p(gx, BED_TOTAL_H, 0);
          ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
        }}
        for (let gy = 0; gy <= BED_TOTAL_H; gy += 10) {{
          ctx.strokeStyle = (gy % 50 === 0) ? 'rgba(56,189,248,0.22)' : 'rgba(148,163,184,0.08)';
          const a = p(0, gy, 0), b = p(BED_TOTAL_W, gy, 0);
          ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
        }}

        // Total Bed Outline (dashed)
        ctx.strokeStyle = '#94a3b8';
        ctx.lineWidth = 1.5;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(b0.x, b0.y); ctx.lineTo(b1.x, b1.y); ctx.lineTo(b2.x, b2.y); ctx.lineTo(b3.x, b3.y);
        ctx.closePath(); ctx.stroke();
        ctx.setLineDash([]);

        // Milling Bed Outline (solid cyan)
        const m0 = p(0, 0, 0), m1 = p(BED_MILL_W, 0, 0), m2 = p(BED_MILL_W, BED_MILL_H, 0), m3 = p(0, BED_MILL_H, 0);
        ctx.strokeStyle = '#38bdf8';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(m0.x, m0.y); ctx.lineTo(m1.x, m1.y); ctx.lineTo(m2.x, m2.y); ctx.lineTo(m3.x, m3.y);
        ctx.closePath(); ctx.stroke();
      }}

      // 3D Origin Axes (X=red, Y=green, Z=blue)
      const o = p(0, 0, 0), ax = p(25, 0, 0), ay = p(0, 25, 0), az = p(0, 0, 15);
      ctx.lineWidth = 2.2;
      ctx.strokeStyle = '#ef4444'; ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(ax.x, ax.y); ctx.stroke();
      ctx.strokeStyle = '#22c55e'; ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(ay.x, ay.y); ctx.stroke();
      ctx.strokeStyle = '#3b82f6'; ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(az.x, az.y); ctx.stroke();

      const segs = gcodeViewerState.segments;
      const limit = Math.min(segs.length, gcodeViewerState.progressIdx);

      // Draw 3D rapids
      if (gcodeViewerState.showRapids && limit > 0) {{
        ctx.strokeStyle = 'rgba(56,189,248,0.40)';
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        for (let i = 0; i < limit; i++) {{
          const s = segs[i];
          if (!s.rapid) continue;
          const endT = (i === limit - 1) ? gcodeViewerState.simT : 1.0;
          const a = p(s.x1, s.y1, s.z1);
          const b = p(s.x1 + (s.x2 - s.x1) * endT, s.y1 + (s.y2 - s.y1) * endT, s.z1 + (s.z2 - s.z1) * endT);
          ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
        }}
        ctx.stroke();
        ctx.setLineDash([]);
      }}

      // Draw 3D cuts
      if (limit > 0) {{
        ctx.strokeStyle = '#10b981';
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        for (let i = 0; i < limit; i++) {{
          const s = segs[i];
          if (s.rapid) continue;
          const endT = (i === limit - 1) ? gcodeViewerState.simT : 1.0;
          const a = p(s.x1, s.y1, s.z1);
          const b = p(s.x1 + (s.x2 - s.x1) * endT, s.y1 + (s.y2 - s.y1) * endT, s.z1 + (s.z2 - s.z1) * endT);
          ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
        }}
        ctx.stroke();
      }}

      // Draw 3D drill plunge dots
      if (gcodeViewerState.showDrills) {{
        ctx.fillStyle = '#f59e0b';
        const maxLine = limit > 0 ? segs[limit - 1].lineIdx : -1;
        for (const d of gcodeViewerState.drills) {{
          if (d.lineIdx > maxLine) continue;
          const pt = p(d.x, d.y, d.z);
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 3, 0, Math.PI * 2);
          ctx.fill();
        }}
      }}

      // Draw 3D Spindle Cone at active simulated position
      if (limit > 0 && limit <= segs.length) {{
        const pos = getActiveToolPos();
        const tip = p(pos.x, pos.y, pos.z);
        const top = p(pos.x, pos.y, pos.z + 8);
        ctx.strokeStyle = '#22d3ee';
        ctx.lineWidth = 3;
        ctx.beginPath(); ctx.moveTo(tip.x, tip.y); ctx.lineTo(top.x, top.y); ctx.stroke();
        ctx.fillStyle = '#ffffff';
        ctx.beginPath(); ctx.arc(tip.x, tip.y, 4, 0, Math.PI * 2); ctx.fill();
      }}
    }}

    function toggleGCodeRapids(el) {{
      gcodeViewerState.showRapids = !!el.checked;
      renderGCodeCanvas();
    }}

    function toggleGCodeDrills(el) {{
      gcodeViewerState.showDrills = !!el.checked;
      renderGCodeCanvas();
    }}

    function toggleGCodeBed(el) {{
      gcodeViewerState.showBed = !!el.checked;
      renderGCodeCanvas();
    }}

    function scrubGCodeProgress(val) {{
      gcodeViewerState.progressIdx = parseInt(val, 10) || 0;
      gcodeViewerState.simT = 1.0;
      renderGCodeCanvas();
    }}

    function resetGCodeSimulation() {{
      stopGCodePlayback();
      gcodeViewerState.progressIdx = 0;
      gcodeViewerState.simT = 0.0;
      const slider = document.getElementById('gv-progress-slider');
      if (slider) slider.value = 0;
      renderGCodeCanvas();
    }}

    function toggleGCodePlayback() {{
      const btn = document.getElementById('gv-play-btn');
      if (gcodeViewerState.playing) {{
        stopGCodePlayback();
        return;
      }}
      const segs = gcodeViewerState.segments;
      if (!segs.length) return;
      if (gcodeViewerState.progressIdx >= segs.length) {{
        gcodeViewerState.progressIdx = 1;
        gcodeViewerState.simT = 0.0;
      }} else if (gcodeViewerState.progressIdx === 0) {{
        gcodeViewerState.progressIdx = 1;
        gcodeViewerState.simT = 0.0;
      }}

      gcodeViewerState.playing = true;
      gcodeViewerState.lastFrameTs = performance.now();
      if (btn) btn.innerText = '⏸ Pause';

      function stepSim(now) {{
        if (!gcodeViewerState.playing) return;
        const dt = Math.min(0.1, Math.max(0.001, (now - gcodeViewerState.lastFrameTs) / 1000.0));
        gcodeViewerState.lastFrameTs = now;

        const speedMult = gcodeViewerState.speedPct / 100.0;
        let idx = gcodeViewerState.progressIdx;
        let t = gcodeViewerState.simT;
        // Advance distance based on segment feedrate (mm/min -> mm/sec) * speedPct
        let budget = dt * speedMult;

        while (budget > 0 && idx <= segs.length) {{
          const seg = segs[idx - 1];
          const mmPerSec = Math.max(5.0, (seg.feed || 300) / 60.0);
          const segTime = seg.len / mmPerSec;
          const remTime = (1.0 - t) * segTime;
          if (budget >= remTime) {{
            budget -= remTime;
            if (idx < segs.length) {{
              idx++;
              t = 0.0;
            }} else {{
              t = 1.0;
              budget = 0;
              gcodeViewerState.progressIdx = segs.length;
              gcodeViewerState.simT = 1.0;
              renderGCodeCanvas();
              stopGCodePlayback();
              return;
            }}
          }} else {{
            t += budget / segTime;
            budget = 0;
          }}
        }}

        gcodeViewerState.progressIdx = idx;
        gcodeViewerState.simT = t;
        const slider = document.getElementById('gv-progress-slider');
        if (slider) slider.value = idx;
        renderGCodeCanvas();
        gcodeViewerState.rafId = requestAnimationFrame(stepSim);
      }}

      gcodeViewerState.rafId = requestAnimationFrame(stepSim);
    }}

    function stopGCodePlayback() {{
      gcodeViewerState.playing = false;
      if (gcodeViewerState.rafId) {{
        cancelAnimationFrame(gcodeViewerState.rafId);
        gcodeViewerState.rafId = null;
      }}
      const btn = document.getElementById('gv-play-btn');
      if (btn) btn.innerText = '▶ Simulate';
    }}

    function initGCodeCanvasEvents() {{
      const canvas = document.getElementById('gv-canvas');
      if (!canvas || canvas.dataset.bound) return;
      canvas.dataset.bound = '1';

      canvas.addEventListener('contextmenu', e => e.preventDefault());

      canvas.addEventListener('wheel', (e) => {{
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.15 : 0.87;
        if (gcodeViewerState.viewMode === '3d') {{
          gcodeViewerState.cam3d.zoom = Math.max(0.3, Math.min(25, gcodeViewerState.cam3d.zoom * factor));
          renderGCodeCanvas();
          return;
        }}
        const rect = canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const oldScale = gcodeViewerState.view.scale;
        const newScale = Math.max(0.2, Math.min(50, oldScale * factor));
        gcodeViewerState.view.ox = mx - (mx - gcodeViewerState.view.ox) * (newScale / oldScale);
        gcodeViewerState.view.oy = my - (my - gcodeViewerState.view.oy) * (newScale / oldScale);
        gcodeViewerState.view.scale = newScale;
        renderGCodeCanvas();
      }}, {{ passive: false }});

      canvas.addEventListener('mousedown', (e) => {{
        gcodeViewerState.dragging = true;
        gcodeViewerState.dragMode = (gcodeViewerState.viewMode === '3d' && e.button === 0 && !e.shiftKey) ? 'orbit' : 'pan';
        gcodeViewerState.lastMouse = {{ x: e.clientX, y: e.clientY }};
      }});
      window.addEventListener('mousemove', (e) => {{
        if (!gcodeViewerState.dragging) return;
        const dx = e.clientX - gcodeViewerState.lastMouse.x;
        const dy = e.clientY - gcodeViewerState.lastMouse.y;
        gcodeViewerState.lastMouse = {{ x: e.clientX, y: e.clientY }};
        if (gcodeViewerState.viewMode === '3d' && gcodeViewerState.dragMode === 'orbit') {{
          gcodeViewerState.cam3d.yaw += dx * 0.008;
          gcodeViewerState.cam3d.pitch = Math.max(0.05, Math.min(Math.PI / 2 - 0.02, gcodeViewerState.cam3d.pitch + dy * 0.008));
        }} else if (gcodeViewerState.viewMode === '3d') {{
          gcodeViewerState.cam3d.panX += dx;
          gcodeViewerState.cam3d.panY += dy;
        }} else {{
          gcodeViewerState.view.ox += dx;
          gcodeViewerState.view.oy += dy;
        }}
        renderGCodeCanvas();
      }});
      window.addEventListener('mouseup', () => {{ gcodeViewerState.dragging = false; }});
    }}

    async function uploadAllSheetGCodeToFluidNC() {{
      const targetOps = getFilteredDispatcherOps();
      if (!targetOps.length) return;

      const progressWrap = document.getElementById('fluidnc-batch-progress-wrap');
      const progressBar = document.getElementById('fluidnc-batch-progress-bar');
      const progressPct = document.getElementById('fluidnc-batch-pct');
      const statusText = document.getElementById('fluidnc-batch-status-text');
      const batchBtn = document.getElementById('btn-batch-upload');

      progressWrap.classList.remove('hidden');
      batchBtn.disabled = true;
      batchBtn.classList.add('opacity-50');

      let successCount = 0;
      for (let i = 0; i < targetOps.length; i++) {{
        const op = targetOps[i];
        const pct = Math.round(((i + 1) / targetOps.length) * 100);
        progressBar.style.width = pct + '%';
        progressPct.innerText = pct + '%';
        statusText.innerHTML = `<span class="flex items-center gap-2"><svg class="animate-spin w-3.5 h-3.5 text-emerald-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><circle cx="12" cy="12" r="10" stroke-opacity="0.25"/><path d="M12 2a10 10 0 0 1 10 10" stroke-linecap="round"/></svg>Uploading file ${{i + 1}} of ${{targetOps.length}}: <strong class="font-mono text-white">${{op.gcode_file}}</strong></span>`;

        const btn = document.getElementById(`btn-send-${{op.sheet_num}}-${{op.seq}}`);
        const ok = await sendGCodeToFluidNC(op.gcode_file, btn);
        if (ok) successCount++;
      }}

      batchBtn.disabled = false;
      batchBtn.classList.remove('opacity-50');
      statusText.innerHTML = `<span class="text-emerald-400 font-bold flex items-center gap-1.5"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>Batch Upload Complete: Successfully sent ${{successCount}} of ${{targetOps.length}} files to FluidNC SD Card!</span>`;
      renderFluidNCDispatcher();
    }}

    function getFilteredDispatcherOps() {{
      let ops = [];
      if (fluidncDispatcherSheet === 'ALL') {{
        Object.values(bedOperationsBySheet).forEach(list => {{ ops = ops.concat(list); }});
      }} else {{
        ops = bedOperationsBySheet[fluidncDispatcherSheet] || [];
      }}

      return ops.filter(op => {{
        if (fluidncDispatcherCat !== 'ALL') {{
          if (!op.step_code.startsWith(fluidncDispatcherCat)) return false;
        }}
        if (fluidncDispatcherSearch) {{
          const q = fluidncDispatcherSearch.toLowerCase();
          const matchName = op.gcode_file.toLowerCase().includes(q);
          const matchTool = op.tool_name.toLowerCase().includes(q);
          const matchTitle = op.step_title.toLowerCase().includes(q);
          if (!matchName && !matchTool && !matchTitle) return false;
        }}
        return true;
      }});
    }}

    function setFluidNCDispatcherSheet(sheetNum) {{
      fluidncDispatcherSheet = sheetNum;
      document.querySelectorAll('.fnc-sheet-btn').forEach(btn => {{
        const active = (btn.id === `btn-sheet-${{sheetNum}}`);
        btn.className = active
          ? 'fnc-sheet-btn active px-3 py-1.5 rounded-lg font-semibold transition cursor-pointer bg-blue-600 text-white shadow-sm'
          : 'fnc-sheet-btn px-3 py-1.5 rounded-lg font-semibold transition cursor-pointer bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70';
      }});

      const batchLbl = document.getElementById('fluidnc-batch-sheet-lbl');
      if (batchLbl) {{
        const count = (sheetNum === 'ALL')
          ? Object.values(bedOperationsBySheet).reduce((acc, l) => acc + l.length, 0)
          : (bedOperationsBySheet[sheetNum] || []).length;
        batchLbl.innerText = sheetNum === 'ALL' ? `All Sheets (${{count}} files)` : `Sheet ${{sheetNum}} (${{count}} files)`;
      }}

      renderFluidNCDispatcher();
    }}

    function setFluidNCDispatcherCat(cat) {{
      fluidncDispatcherCat = cat;
      document.querySelectorAll('.fnc-cat-btn').forEach(btn => {{
        const active = (btn.innerText.toLowerCase().includes(cat.toLowerCase()) || (cat === 'ALL' && btn.innerText === 'All'));
        btn.className = active
          ? 'fnc-cat-btn px-2 py-1 rounded bg-slate-800 text-blue-300 border border-blue-500/30'
          : 'fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white';
      }});
      renderFluidNCDispatcher();
    }}

    function filterFluidNCSearch(q) {{
      fluidncDispatcherSearch = (q || '').trim();
      renderFluidNCDispatcher();
    }}

    function renderFluidNCDispatcher() {{
      const container = document.getElementById('fluidnc-dispatcher-table');
      if (!container) return;

      const ops = getFilteredDispatcherOps();
      const doneCount = ops.filter(op => dispatchDoneSet.has(op.gcode_file)).length;
      const doneBadge = document.getElementById('dispatch-done-badge');
      if (doneBadge) {{
        doneBadge.innerText = `${{doneCount}} / ${{ops.length}} Done`;
      }}
      const tickAllBtn = document.getElementById('btn-dispatch-tick-all');
      const untickAllBtn = document.getElementById('btn-dispatch-untick-all');
      if (tickAllBtn) {{
        const canTick = ops.length > 0 && doneCount < ops.length;
        tickAllBtn.disabled = !canTick;
        tickAllBtn.classList.toggle('opacity-40', !canTick);
        tickAllBtn.classList.toggle('cursor-not-allowed', !canTick);
        tickAllBtn.classList.toggle('cursor-pointer', canTick);
      }}
      if (untickAllBtn) {{
        const canUntick = ops.length > 0 && doneCount > 0;
        untickAllBtn.disabled = !canUntick;
        untickAllBtn.classList.toggle('opacity-40', !canUntick);
        untickAllBtn.classList.toggle('cursor-not-allowed', !canUntick);
        untickAllBtn.classList.toggle('cursor-pointer', canUntick);
      }}
      if (!ops.length) {{
        container.innerHTML = `<div class="p-8 text-center text-slate-500 text-xs">No matching G-code operations found for current filters.</div>`;
        return;
      }}

      let html = '';
      ops.forEach((op, idx) => {{
        const rowNum = String(idx + 1).padStart(2, '0');
        const isSent = fluidncSentFiles.has(op.gcode_file);
        const isDone = dispatchDoneSet.has(op.gcode_file);
        const isStreamingThis = !!(liveStreamState && liveStreamState.active && liveStreamState.filename === op.gcode_file);
        const isJustFinishedThis = !isStreamingThis && !!(liveStreamState && liveStreamState.lastCompletedFile === op.gcode_file);
        const btnClass = isSent
          ? 'p-1.5 rounded-lg bg-emerald-600 text-white shadow-sm transition cursor-pointer'
          : 'p-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white shadow-sm transition cursor-pointer';
        const btnTip = isSent ? 'Uploaded to /sd/ (click to re-upload)' : 'Upload to FluidNC';

        const isPinDrill = op.step_code === 'Step0P';
        const isPinVerify = op.step_code === 'Step0V';
        const isEdgeDrill = op.step_code === 'Step1E';
        const specialBadge = isPinDrill
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-teal-500/20 text-teal-300 border border-teal-500/40" data-tip="Initial 4-point single-face physical clamp hole drill">Pin Drill</span>'
          : (isPinVerify
            ? '<span class="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-fuchsia-500/20 text-fuchsia-300 border border-fuchsia-500/40" data-tip="4x M0 confirmations to verify & clamp Front + Flipped side">4-Pt Clamp</span>'
            : (isEdgeDrill
              ? '<span class="px-1.5 py-0.5 text-[10px] font-mono font-semibold rounded bg-orange-500/20 text-orange-300 border border-orange-500/40" data-tip="Drills corner & slot cutting-edge points around each PCB">Edge Drills</span>'
              : ''));

        const halfBadge = isPinVerify
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-violet-500/20 text-violet-300 border border-violet-500/35" data-tip="Works on BOTH Correct (Front) and Flipped (Bottom) sides">Correct + Flipped</span>'
          : (op.bed_half === 'front'
            ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/25" data-tip="Front Bed Half (Y 0-{y_split:.0f}mm)">Front</span>'
            : '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-amber-500/15 text-amber-300 border border-amber-500/25" data-tip="Back Bed Half (Y-Shift -{y_split:.0f}mm)">Back</span>');

        const mirrorBadge = op.mirrored
          ? '<span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-violet-500/20 text-violet-300 border border-violet-500/30" data-tip="Horizontally mirrored for Bottom Side">Flip</span>'
          : '';

        const streamingBadge = isStreamingThis
          ? `<span id="active-row-stream-badge" class="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono font-bold rounded bg-cyan-500/25 text-cyan-200 border border-cyan-400/50 animate-pulse"><span class="w-1.5 h-1.5 rounded-full bg-cyan-300"></span>${{liveStreamState.state === 'waiting_confirm' ? 'M0 PAUSED' : 'STREAMING'}} ${{liveStreamState.sent}}/${{liveStreamState.total}}</span>`
          : (isJustFinishedThis
            ? `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono font-bold rounded bg-amber-500/25 text-amber-200 border border-amber-400/60" data-tip="Most recently completed stream">JUST FINISHED</span>`
            : '');

        const idleRowStyle = isPinDrill
          ? 'border-teal-500/40 bg-teal-950/20'
          : (isPinVerify
            ? 'border-fuchsia-500/40 bg-fuchsia-950/20'
            : (isEdgeDrill
              ? 'border-orange-500/40 bg-orange-950/20'
              : 'border-slate-800/90 bg-[#0b101b]/90'));

        const rowStyle = isStreamingThis
          ? 'border-cyan-400 bg-cyan-950/35 ring-2 ring-cyan-500/40 shadow-lg shadow-cyan-950/40'
          : (isJustFinishedThis
            ? 'border-amber-400 bg-amber-950/30 ring-2 ring-amber-500/40 shadow-md shadow-amber-950/30'
            : (isDone ? 'border-emerald-500/30 bg-emerald-950/15 opacity-70' : idleRowStyle));

        const numColor = isStreamingThis
          ? 'text-cyan-300'
          : (isJustFinishedThis ? 'text-amber-300' : (isDone ? 'text-emerald-400/70' : (isPinDrill ? 'text-teal-300' : (isPinVerify ? 'text-fuchsia-300' : (isEdgeDrill ? 'text-orange-300' : 'text-cyan-400')))));

        html += `
          <div class="p-2.5 rounded-xl border ${{rowStyle}} hover:border-slate-700 transition flex items-center justify-between gap-3 text-xs">
            <div class="flex items-center gap-2.5 min-w-0">
              <span class="text-xs font-mono font-bold ${{numColor}} w-6 text-right shrink-0 select-none" data-tip="File #${{idx + 1}} (Op #${{String(op.seq).padStart(2, '0')}})">${{rowNum}}.</span>
              <input type="checkbox" ${{isDone ? 'checked' : ''}}
                     onchange="toggleDispatchDone('${{op.gcode_file}}', this.checked); syncLiveDoneButton();"
                     class="w-4 h-4 rounded accent-emerald-500 bg-slate-900 border-slate-600 cursor-pointer shrink-0"
                     data-tip="Mark step done">
              <div draggable="true"
                   ondragstart="onGCodeDragStart(event, '${{op.gcode_file}}')"
                   class="cursor-grab active:cursor-grabbing p-1.5 rounded-lg bg-slate-800/80 hover:bg-blue-600/20 text-slate-400 hover:text-blue-300 border border-slate-700/70 select-none shrink-0"
                   data-tip="Drag to FluidNC">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><circle cx="9" cy="5" r="1"/><circle cx="9" cy="12" r="1"/><circle cx="9" cy="19" r="1"/><circle cx="15" cy="5" r="1"/><circle cx="15" cy="12" r="1"/><circle cx="15" cy="19" r="1"/></svg>
              </div>

              <div class="min-w-0">
                <div class="flex items-center gap-2 flex-wrap">
                  <button type="button" onclick="openGCodeViewer('${{op.gcode_file}}')"
                          class="font-mono font-semibold ${{isStreamingThis ? 'text-cyan-200' : (isJustFinishedThis ? 'text-amber-200' : (isDone ? 'line-through text-slate-400' : 'text-slate-100'))}} hover:text-cyan-300 transition truncate max-w-xs sm:max-w-md text-left cursor-pointer"
                          data-tip="Inspect toolpath in 2D/3D Viewer">
                    ${{op.gcode_file}}
                  </button>
                  ${{streamingBadge}} ${{specialBadge}}
                  <span class="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800/80 text-slate-400">S${{op.sheet_num}} #${{String(op.seq).padStart(2, '0')}}</span>
                  ${{halfBadge}} ${{mirrorBadge}}
                </div>
                <div class="text-[11px] text-slate-400 mt-0.5 flex items-center gap-2 flex-wrap">
                  <span class="text-slate-300">${{op.step_title}}</span>
                  <span class="text-slate-600">&bull;</span>
                  <span class="text-amber-300/90">${{op.tool_name}}</span>
                  <span class="text-slate-600">&bull;</span>
                  <span class="font-mono text-slate-400">Z${{op.depth_mm.toFixed(2)}} F${{op.feed_mm_min}}</span>
                </div>
              </div>
            </div>

            <div class="flex items-center gap-1.5 shrink-0">
              ${{isStreamingThis ? `
              <button type="button" onclick="stopOngoingStream()"
                      class="px-2 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-semibold shadow-sm transition cursor-pointer inline-flex items-center gap-1 text-[11px]"
                      data-tip="Stop this ongoing stream" aria-label="Stop Stream">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>
                <span>Stop</span>
              </button>
              ` : ''}}
              ${{op.step_code.startsWith('Step6') ? `
              <button type="button" onclick="printSilkscreenViaSTM32('${{op.gcode_file}}', this)"
                      class="p-1.5 rounded-lg bg-purple-600 hover:bg-purple-500 text-white shadow-sm transition cursor-pointer"
                      data-tip="Print Silkscreen via STM32 USB" aria-label="Print Silkscreen">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>
              </button>
              ` : `
              <button type="button" onclick="openGCodeViewer('${{op.gcode_file}}')"
                      class="p-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600 text-cyan-300 hover:text-white border border-cyan-500/30 transition cursor-pointer"
                      data-tip="2D/3D G-Code Viewer" aria-label="View G-Code">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
              </button>
              <button type="button" onclick="copyGCodePath('${{op.gcode_file}}', this)"
                      class="p-1.5 rounded-lg bg-slate-800/90 hover:bg-slate-700 text-slate-300 hover:text-white border border-slate-700/80 transition cursor-pointer"
                      data-tip="Copy File Path" aria-label="Copy Path">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
              </button>
              <button type="button" onclick="streamGCodeToFluidNC('${{op.gcode_file}}', this)"
                      class="p-1.5 rounded-lg bg-sky-600/20 hover:bg-sky-600 text-sky-300 hover:text-white border border-sky-500/30 transition cursor-pointer"
                      data-tip="Stream Live to CNC (Telnet :23)" aria-label="Stream to CNC">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 12h14"/><path d="M12 5l7 7-7 7"/></svg>
              </button>
              <button type="button" id="btn-send-${{op.sheet_num}}-${{op.seq}}"
                      onclick="sendGCodeToFluidNC('${{op.gcode_file}}', this, false)"
                      class="${{btnClass}}"
                      data-tip="${{btnTip}}" aria-label="Upload to FluidNC">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
              </button>
              <button type="button" onclick="sendGCodeToFluidNC('${{op.gcode_file}}', this, true)"
                      class="p-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm transition cursor-pointer"
                      data-tip="Upload & Run ($SD/Run)" aria-label="Upload and Run">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
              </button>
              `}}
              <a href="${{getApiBase()}}/manufacture_gcode/${{op.gcode_file}}" download="${{op.gcode_file}}"
                 class="p-1.5 rounded-lg bg-slate-800/90 hover:bg-slate-700 text-slate-300 hover:text-white border border-slate-700/80 transition"
                 data-tip="Download" aria-label="Download">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
              </a>
            </div>
          </div>
        `;
      }});

      container.innerHTML = html;
    }}

    function initFluidNCDispatcher() {{
      if (activeMachineProfile) {{
        updateActiveMachineConfigReadout(activeMachineProfile);
      }}
      if (!window.location.protocol.startsWith('http')) {{
        scanCNCUsbPorts();
        initBridgeEventStream();
        testFluidNCConnection();
      }}
      renderFluidNCDispatcher();
    }}

    function switchDashboardTab(tabId) {{
      document.querySelectorAll('.dash-section').forEach(sec => {{
        sec.style.display = (sec.id === tabId) ? 'block' : 'none';
      }});
      document.querySelectorAll('.nav-tab').forEach(btn => {{
        const active = (btn.dataset.tab === tabId);
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      }});
    }}

    // -------------------------------------------------------------------
    // Section: Custom Macros (macros/) & Bed Height Map Scanner/Viewer
    // -------------------------------------------------------------------
    let macrosCatalog = [];
    let currentHeightmap = null;
    let hmViewMode = '2d';

    async function loadMacrosAndHeightMap() {{
      try {{
        const mRes = await fetch(`${{getApiBase()}}/api/macros`);
        const mData = await mRes.json();
        macrosCatalog = mData.macros || [];
        renderMacrosList();
        renderDispatchMacrosBar();
      }} catch (e) {{}}
      try {{
        const hRes = await fetch(`${{getApiBase()}}/api/heightmap`);
        const hData = await hRes.json();
        if (hData.defaults) {{
          const d = hData.defaults;
          if (document.getElementById('hm-xmin')) document.getElementById('hm-xmin').value = d.x_min_mm ?? 25;
          if (document.getElementById('hm-xmax')) document.getElementById('hm-xmax').value = d.x_max_mm ?? 185;
          if (document.getElementById('hm-ymin')) document.getElementById('hm-ymin').value = d.y_min_mm ?? 25;
          if (document.getElementById('hm-ymax')) document.getElementById('hm-ymax').value = d.y_max_mm ?? 130;
          if (document.getElementById('hm-nx')) document.getElementById('hm-nx').value = d.nx ?? 5;
          if (document.getElementById('hm-ny')) document.getElementById('hm-ny').value = d.ny ?? 4;
          if (document.getElementById('hm-zmin')) document.getElementById('hm-zmin').value = d.probe_min_z_mm ?? -3.0;
          if (document.getElementById('hm-feed')) document.getElementById('hm-feed').value = d.feed_mm_min ?? 60;
        }}
        if (hData.heightmap) {{
          currentHeightmap = hData.heightmap;
          renderHeightMap();
        }}
      }} catch (e) {{}}
    }}

    function renderMacrosList() {{
      const el = document.getElementById('macros-list');
      if (!el) return;
      if (!macrosCatalog.length) {{
        el.innerHTML = '<div class="text-xs text-slate-500 p-4 text-center">No .gcode files found in macros/</div>';
        return;
      }}
      el.innerHTML = macrosCatalog.map(m => `
        <div class="p-2.5 rounded-xl border border-slate-800/90 bg-[#0b101b] flex items-center justify-between gap-2 text-xs">
          <div class="min-w-0">
            <div class="font-semibold text-slate-100 truncate">${{m.name}}</div>
            <div class="text-[11px] font-mono text-slate-400 truncate">${{m.file}} &middot; ${{m.lines}} lines</div>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <button type="button" onclick="viewMacroInModal('${{m.file}}')" class="p-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600 text-cyan-300 hover:text-white border border-cyan-500/30 cursor-pointer" data-tip="Inspect in 2D/3D Viewer">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
            </button>
            <button type="button" onclick="editMacroFile('${{m.file}}')" class="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 cursor-pointer" data-tip="Edit Macro">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>
            </button>
            <button type="button" onclick="runMacroOnCNC('${{m.file}}', this)" class="p-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white cursor-pointer" data-tip="Run Macro on CNC">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
            </button>
          </div>
        </div>
      `).join('');
    }}

    async function viewMacroInModal(fname) {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/macros_file?file=${{encodeURIComponent(fname)}}`);
        const data = await res.json();
        if (data.content) {{
          const modal = document.getElementById('gcode-viewer-modal');
          if (modal) modal.classList.remove('hidden');
          document.getElementById('gv-filename').innerText = fname;
          document.getElementById('gv-filepath').innerText = 'macros/' + fname;
          document.getElementById('gv-file-fallback')?.classList.add('hidden');
          loadGCodeTextIntoViewer(data.content, fname);
        }}
      }} catch (e) {{ alert('Failed to open macro: ' + e); }}
    }}

    async function editMacroFile(fname) {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/macros_file?file=${{encodeURIComponent(fname)}}`);
        const data = await res.json();
        document.getElementById('macro-edit-name').value = fname;
        document.getElementById('macro-edit-code').value = data.content || '';
        document.getElementById('macro-editor-box').classList.remove('hidden');
      }} catch (e) {{}}
    }}

    function newMacroFile() {{
      document.getElementById('macro-edit-name').value = 'custom_macro.gcode';
      document.getElementById('macro-edit-code').value = '; Custom G-Code Macro\\nG21\\nG90\\nG0 Z5.000\\n';
      document.getElementById('macro-editor-box').classList.remove('hidden');
    }}

    async function saveMacroFile() {{
      const fname = document.getElementById('macro-edit-name').value.trim();
      const content = document.getElementById('macro-edit-code').value;
      if (!fname) return;
      const res = await fetch(`${{getApiBase()}}/api/macros_save`, {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ file: fname, content: content }})
      }});
      const d = await res.json();
      if (d.success) {{
        document.getElementById('macro-editor-box').classList.add('hidden');
        loadMacrosAndHeightMap();
      }} else {{
        alert('Save failed: ' + (d.error || ''));
      }}
    }}

    async function runMacroOnCNC(fname, btn) {{
      if (liveStreamState.active && !liveStreamState.isMacro) {{
        if (!confirm(`PCB job "${{liveStreamState.jobFilename || liveStreamState.filename}}" is currently streaming. Stop it and run macro "${{fname}}"?`)) return;
      }}
      return _executeStreamStart(fname, btn);
    }}

    let jogStepMm = 1.0;
    const figJogState = {{
      mode: localStorage.getItem('figjog.mode') || 'step', // 'step' | 'continuous' | 'compact'
      fine: localStorage.getItem('figjog.fine') === '1',
      keyboard: false,
      xyFeed: Number(localStorage.getItem('figjog.xyFeed') || 1000),
      zFeed: Number(localStorage.getItem('figjog.zFeed') || 200),
      hoverId: null,
      hoverAxis: null,
      hoverStep: null,
      isJogging: false,
      lastMoveType: 'jog',
      jogTimer: null,
      contTimer: null,
      contLastTs: 0,
      contDirs: [],
      pressedKeys: new Set()
    }};

    const FIG_RADII = [22, 40, 56, 74, 94];
    const FIG_RING_OPACITIES = [0.15, 0.25, 0.37, 0.52];
    const FIG_DIRS = [
      {{ axis: 'Y',  sx:  0, sy:  1, dir: 0, label: '+Y', title: '+Y',    dirs: ['Y+'],       color: '#22c55e', diag: false }},
      {{ axis: 'XY', sx:  1, sy:  1, dir: 1, label: '↗',  title: '+X +Y', dirs: ['X+', 'Y+'], color: '#f59e0b', diag: true }},
      {{ axis: 'X',  sx:  1, sy:  0, dir: 2, label: '+X', title: '+X',    dirs: ['X+'],       color: '#ef4444', diag: false }},
      {{ axis: 'XY', sx:  1, sy: -1, dir: 3, label: '↘',  title: '+X −Y', dirs: ['X+', 'Y-'], color: '#f59e0b', diag: true }},
      {{ axis: 'Y',  sx:  0, sy: -1, dir: 4, label: '−Y', title: '−Y',    dirs: ['Y-'],       color: '#22c55e', diag: false }},
      {{ axis: 'XY', sx: -1, sy: -1, dir: 5, label: '↙',  title: '−X −Y', dirs: ['X-', 'Y-'], color: '#f59e0b', diag: true }},
      {{ axis: 'X',  sx: -1, sy:  0, dir: 6, label: '−X', title: '−X',    dirs: ['X-'],       color: '#ef4444', diag: false }},
      {{ axis: 'XY', sx: -1, sy:  1, dir: 7, label: '↖',  title: '−X +Y', dirs: ['X-', 'Y+'], color: '#f59e0b', diag: true }}
    ];

    function figArcPath(innerR, outerR, dir, sectorCount = 8) {{
      const slice = (2 * Math.PI) / sectorCount;
      const s = (dir - 0.5) * slice;
      const e = (dir + 0.5) * slice;
      const ix1 = innerR * Math.sin(s), iy1 = -innerR * Math.cos(s);
      const ix2 = innerR * Math.sin(e), iy2 = -innerR * Math.cos(e);
      const ox1 = outerR * Math.sin(s), oy1 = -outerR * Math.cos(s);
      const ox2 = outerR * Math.sin(e), oy2 = -outerR * Math.cos(e);
      return `M${{ix1.toFixed(2)}},${{iy1.toFixed(2)}} L${{ox1.toFixed(2)}},${{oy1.toFixed(2)}} A${{outerR}},${{outerR}} 0 0,1 ${{ox2.toFixed(2)}},${{oy2.toFixed(2)}} L${{ix2.toFixed(2)}},${{iy2.toFixed(2)}} A${{innerR}},${{innerR}} 0 0,0 ${{ix1.toFixed(2)}},${{iy1.toFixed(2)}} Z`;
    }}

    function figRingSteps() {{
      return figJogState.fine ? [0.01, 1, 10, 100] : [0.1, 1, 10, 100];
    }}

    function figZSteps() {{
      return figJogState.fine ? [10, 1, 0.01] : [10, 1, 0.1];
    }}

    function setFigJogMode(mode) {{
      stopFigContJog(false);
      figJogState.mode = mode;
      localStorage.setItem('figjog.mode', mode);
      if (mode !== 'continuous') figJogState.keyboard = false;
      renderFigUIJogPad();
    }}

    function toggleFigFineJog() {{
      figJogState.fine = !figJogState.fine;
      localStorage.setItem('figjog.fine', figJogState.fine ? '1' : '0');
      renderFigUIJogPad();
    }}

    function toggleFigKeyboardJog() {{
      figJogState.keyboard = !figJogState.keyboard;
      if (!figJogState.keyboard) {{
        figJogState.pressedKeys.clear();
        stopFigContJog(true);
      }}
      renderFigUIJogPad();
    }}

    function setFigJogFeed(which, val) {{
      const n = Math.max(10, Number(val) || (which === 'z' ? 200 : 1000));
      if (which === 'z') {{
        figJogState.zFeed = n;
        localStorage.setItem('figjog.zFeed', String(n));
      }} else {{
        figJogState.xyFeed = n;
        localStorage.setItem('figjog.xyFeed', String(n));
      }}
    }}

    function setJogStep(step) {{
      jogStepMm = step;
      document.querySelectorAll('.jog-step-btn').forEach(b => {{
        const active = (Number(b.dataset.step) === step);
        b.className = active
          ? 'jog-step-btn px-1.5 py-0.5 rounded bg-blue-600 text-white font-mono text-[11px] font-semibold cursor-pointer'
          : 'jog-step-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 font-mono text-[11px] cursor-pointer';
      }});
    }}

    async function sendJogMoves(axesDeltas, feed) {{
      const entries = Object.entries(axesDeltas || {{}})
        .filter(([, d]) => Number.isFinite(Number(d)) && Number(d) !== 0);
      const words = entries.map(([ax, d]) => `${{ax}}${{Number(d).toFixed(3)}}`);
      if (!words.length) return;
      const dist = Math.hypot(...entries.map(([, d]) => Math.abs(Number(d))));
      const estMs = Math.max(450, Math.min(30000, Math.round((dist / Math.max(1, Number(feed) || 200)) * 60000 + 250)));
      if (figJogState.jogTimer) clearTimeout(figJogState.jogTimer);
      figJogState.lastMoveType = 'jog';
      figJogState.isJogging = true;
      updateFigCenterReadout();
      await sendFluidNCRealtime(`$J=G91 G21 ${{words.join(' ')}} F${{Math.round(feed)}}`);
      figJogState.jogTimer = setTimeout(() => {{
        figJogState.jogTimer = null;
        figJogState.isJogging = false;
        updateFigCenterReadout();
        refreshLiveBedTool();
      }}, estMs);
    }}

    async function sendStepJog(axis, delta, feed) {{
      return sendJogMoves({{ [axis]: delta }}, feed);
    }}

    function startFigContJog(dirs, feed) {{
      stopFigContJog(false);
      if (!dirs || !dirs.length) return;
      if (figJogState.jogTimer) {{
        clearTimeout(figJogState.jogTimer);
        figJogState.jogTimer = null;
      }}
      figJogState.lastMoveType = 'jog';
      figJogState.contDirs = dirs;
      figJogState.isJogging = true;
      updateFigCenterReadout();
      const mmPerMs = feed / 60000 / Math.sqrt(dirs.length);
      const sendSeg = (ms) => {{
        const dist = mmPerMs * ms;
        const words = dirs.map(d => `${{d[0]}}${{(d[1] === '+' ? dist : -dist).toFixed(3)}}`).join(' ');
        sendFluidNCRealtime(`$J=G91 G21 F${{Math.round(feed)}} ${{words}}`);
      }};
      figJogState.contLastTs = Date.now();
      sendSeg(260);
      figJogState.contTimer = setInterval(() => {{
        const now = Date.now();
        const elapsed = Math.min(now - figJogState.contLastTs, 260);
        figJogState.contLastTs = now;
        if (elapsed > 0) sendSeg(elapsed);
      }}, 110);
    }}

    function stopFigContJog(sendCancel = true) {{
      const wasActive = !!(figJogState.contTimer || figJogState.isJogging);
      if (figJogState.contTimer) {{
        clearInterval(figJogState.contTimer);
        figJogState.contTimer = null;
      }}
      figJogState.contDirs = [];
      figJogState.isJogging = false;
      if (sendCancel && wasActive) {{
        sendFluidNCRealtime('JOG_CANCEL');
        setTimeout(refreshLiveBedTool, 300);
      }}
      updateFigCenterReadout();
    }}

    function stopMovementNow() {{
      stopFigContJog(false);
      figJogState.pressedKeys.clear();
      if (figJogState.jogTimer) {{
        clearTimeout(figJogState.jogTimer);
        figJogState.jogTimer = null;
      }}
      figJogState.isJogging = false;
      updateFigCenterReadout();
      const st = String(fluidncMachineState || '').toLowerCase();
      let cmd = 'STOP_JOG';
      if (st.startsWith('run')) {{
        cmd = '!';
      }} else if (st.startsWith('jog')) {{
        cmd = 'JOG_CANCEL';
      }} else if (figJogState.lastMoveType === 'move') {{
        cmd = 'STOP_MOVE';
      }}
      sendFluidNCRealtime(cmd);
      setTimeout(refreshLiveBedTool, 250);
    }}

    function cancelFigJogNow() {{
      stopMovementNow();
    }}

    function updateFigCenterReadout() {{
      const g = document.getElementById('fig-center-content');
      const bg = document.getElementById('fig-center-disc');
      if (!g || !bg) return;
      if (figJogState.isJogging) {{
        bg.setAttribute('fill', 'rgba(239,68,68,0.28)');
        bg.setAttribute('stroke', '#ef4444');
        g.innerHTML = `<rect x="-6" y="-6" width="12" height="12" rx="1.5" fill="#ef4444"/><title>Click to Cancel Jog (0x85)</title>`;
        return;
      }}
      bg.setAttribute('fill', '#131a27');
      bg.setAttribute('stroke', '#334155');
      const figAxColor = (ax) => ax === 'X' ? '#ef4444' : (ax === 'Y' ? '#22c55e' : (ax === 'XY' ? '#f59e0b' : '#38bdf8'));
      if (figJogState.hoverStep != null && figJogState.hoverAxis) {{
        const c = figAxColor(figJogState.hoverAxis);
        const dirTag = figJogState.hoverDirLabel ? `${{figJogState.hoverDirLabel}} ` : '';
        g.innerHTML = `<text x="0" y="-2" text-anchor="middle" dominant-baseline="middle" fill="${{c}}" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace">${{dirTag}}${{figJogState.hoverStep}}</text><text x="0" y="11" text-anchor="middle" fill="#94a3b8" font-size="7" font-family="ui-monospace, monospace">${{figJogState.hoverAxis === 'XY' ? 'XY mm' : 'mm'}}</text>`;
      }} else if (figJogState.mode === 'continuous' && (figJogState.hoverAxis || figJogState.pressedKeys.size > 0)) {{
        const ax = figJogState.hoverAxis || (figJogState.pressedKeys.size > 1 ? 'XY' : [...figJogState.pressedKeys][0][0]);
        const c = figAxColor(ax);
        const dirTag = figJogState.hoverDirLabel || (ax === 'XY' ? 'XY' : ax);
        g.innerHTML = `<text x="0" y="-2" text-anchor="middle" dominant-baseline="middle" fill="${{c}}" font-size="8.5" font-weight="700" font-family="ui-monospace, monospace">HOLD</text><text x="0" y="9" text-anchor="middle" fill="${{c}}" font-size="7.5" font-weight="700" font-family="ui-monospace, monospace">${{dirTag}}</text>`;
      }} else {{
        g.innerHTML = `<g opacity="0.5"><line x1="-8" y1="0" x2="8" y2="0" stroke="#94a3b8" stroke-width="1.4" stroke-linecap="round"/><line x1="0" y1="-8" x2="0" y2="8" stroke="#94a3b8" stroke-width="1.4" stroke-linecap="round"/><circle cx="0" cy="0" r="3" fill="none" stroke="#94a3b8" stroke-width="1"/></g>`;
      }}
    }}

    function renderFigUIJogPad() {{
      const isCont = figJogState.mode === 'continuous';
      const isCompact = figJogState.mode === 'compact';
      ['step', 'continuous', 'compact'].forEach(m => {{
        const b = document.getElementById(`fig-mode-${{m}}`);
        if (!b) return;
        const on = figJogState.mode === m;
        b.className = on
          ? 'px-2 py-0.5 text-[11px] font-semibold bg-blue-600/25 text-cyan-300 transition-colors cursor-pointer'
          : 'px-2 py-0.5 text-[11px] font-semibold text-slate-400 hover:text-slate-100 transition-colors cursor-pointer';
      }});

      const roseWrap = document.getElementById('fig-jog-rose-wrap');
      const compactWrap = document.getElementById('fig-jog-compact-wrap');
      if (roseWrap) roseWrap.style.display = isCompact ? 'none' : '';
      if (compactWrap) compactWrap.style.display = isCompact ? '' : 'none';

      const fineBtn = document.getElementById('fig-fine-btn');
      const kbdBtn = document.getElementById('fig-kbd-btn');
      const hintLbl = document.getElementById('fig-jog-mode-hint');
      if (fineBtn) {{
        fineBtn.style.display = isCont ? 'none' : '';
        fineBtn.className = figJogState.fine
          ? 'h-7 px-2 rounded border border-cyan-500/60 bg-cyan-500/20 text-cyan-300 font-mono text-[11px] font-bold cursor-pointer'
          : 'h-7 px-2 rounded border border-slate-700 bg-slate-900/90 text-slate-400 hover:text-slate-100 font-mono text-[11px] font-semibold cursor-pointer';
      }}
      if (kbdBtn) {{
        kbdBtn.style.display = isCont ? '' : 'none';
        kbdBtn.className = figJogState.keyboard
          ? 'h-7 px-2 rounded border border-emerald-500/60 bg-emerald-500/20 text-emerald-300 font-mono text-[11px] font-bold cursor-pointer flex items-center gap-1'
          : 'h-7 px-2 rounded border border-slate-700 bg-slate-900/90 text-slate-400 hover:text-slate-100 font-mono text-[11px] font-semibold cursor-pointer flex items-center gap-1';
      }}
      if (hintLbl) {{
        hintLbl.textContent = isCont
          ? (figJogState.keyboard ? 'Hold octant or Arrows (hold 2 for XY) / +- (Z) · Release cancels' : 'Hold any of 8 XY sectors (incl. diagonals) or Z bar · Release cancels')
          : (figJogState.fine ? '8-Way Step mode (Fine 0.01 mm) · Diagonals move X & Y together' : '8-Way Step mode · Diagonals (↗↘↙↖) move X & Y simultaneously');
      }}

      const xySel = document.getElementById('fig-xy-feed');
      const zSel = document.getElementById('fig-z-feed');
      if (xySel) xySel.value = String(figJogState.xyFeed);
      if (zSel) zSel.value = String(figJogState.zFeed);

      if (isCompact) return;

      // Render FigUI JogRose SVG + Mainsail Corner Homing Ears (viewBox -108 -108 216 216)
      const roseSvg = document.getElementById('fig-jog-rose');
      if (roseSvg) {{
        const steps = figRingSteps();
        const outerR = FIG_RADII[FIG_RADII.length - 1];
        const centerR = FIG_RADII[0];
        const showHome = !!(uiConfigState && uiConfigState.enable_homing_btn !== false);
        // Material Home house path (24x24 viewBox) scaled neatly to 14x14 at ear center
        const homeGlyph = 'M10 20v-6h4v6h5v-8h3L12 3 2 12h3v8z';
        const mainsailEars = [
          {{ id: 'X', cmd: '$HX', tip: 'Home X ($HX)', sx: -1, sy: -1, fill: '#1e293b', hover: '#b91c1c', stroke: '#475569', txt: '#fca5a5', label: 'X' }},
          {{ id: 'Y', cmd: '$HY', tip: 'Home Y ($HY)', sx:  1, sy: -1, fill: '#1e293b', hover: '#15803d', stroke: '#475569', txt: '#86efac', label: 'Y' }},
          {{ id: 'Z', cmd: '$HZ', tip: 'Home Z ($HZ)', sx:  1, sy:  1, fill: '#1e293b', hover: '#0369a1', stroke: '#475569', txt: '#7dd3fc', label: 'Z' }},
          {{ id: 'ALL', cmd: '$H', tip: 'Home All ($H)', sx: -1, sy:  1, fill: '#0c4a6e', hover: '#0284c7', stroke: '#0284c7', txt: '#e0f2fe', label: 'ALL' }}
        ];
        let parts = [];
        if (showHome) {{
          parts.push('<g id="fig-home-ears">');
          mainsailEars.forEach(e => {{
            const x54 = e.sx * 54, x95 = e.sx * 95, x105 = e.sx * 105, x91 = e.sx * 91, x37 = e.sx * 37;
            const y105 = e.sy * 105, y95 = e.sy * 95, y54 = e.sy * 54, y37 = e.sy * 37, y91 = e.sy * 91;
            // Arc direction: from (x91, y37) back to (x37, y91) hugging r=98
            const sweep = (e.sx * e.sy < 0) ? 0 : 1;
            const dEar = `M ${{x54}},${{y105}} L ${{x95}},${{y105}} Q ${{x105}},${{y105}} ${{x105}},${{y95}} L ${{x105}},${{y54}} L ${{x91}},${{y37}} A 98,98 0 0,${{sweep}} ${{x37}},${{y91}} Z`;
            const cx = e.sx * 82, cy = e.sy * 82;
            const labelSize = e.label === 'ALL' ? 8.5 : 10;
            const iconShiftX = e.label === 'ALL' ? cx - 10 : cx - 8;
            const txtShiftX = e.label === 'ALL' ? cx + 8 : cx + 6;
            parts.push(
              `<g class="mainsail-home-ear cursor-pointer" data-home-cmd="${{e.cmd}}" data-home-fill="${{e.fill}}" data-home-hover="${{e.hover}}">` +
              `<title>${{e.tip}}</title>` +
              `<path d="${{dEar}}" fill="${{e.fill}}" stroke="${{e.stroke}}" stroke-width="1.2"/>` +
              `<g transform="translate(${{iconShiftX - 6}}, ${{cy - 7}}) scale(0.54)" pointer-events="none"><path d="${{homeGlyph}}" fill="${{e.txt}}"/></g>` +
              `<text x="${{txtShiftX}}" y="${{cy + 1}}" text-anchor="middle" dominant-baseline="middle" fill="${{e.txt}}" font-size="${{labelSize}}" font-weight="800" font-family="ui-monospace, monospace" pointer-events="none">${{e.label}}</text>` +
              `</g>`
            );
          }});
          parts.push('</g>');
        }}
        parts.push(`<circle cx="0" cy="0" r="${{outerR + 2}}" fill="#0b101b" stroke="#334155" stroke-width="1.5" pointer-events="none"/>`);
        if (isCont) {{
          FIG_DIRS.forEach(d => {{
            const dirsJson = d.dirs.join(',');
            const dPath = figArcPath(centerR, outerR, d.dir, 8);
            const baseOp = d.diag ? '0.22' : '0.30';
            parts.push(`<path data-fig-cont="${{dirsJson}}" data-fig-axis="${{d.axis}}" data-fig-label="${{d.label}}" data-fig-op="${{baseOp}}" d="${{dPath}}" fill="${{d.color}}" fill-opacity="${{baseOp}}" stroke="#0b101b" stroke-width="1.4" class="cursor-pointer transition-opacity"><title>Hold to Jog ${{d.title}}</title></path>`);
          }});
        }} else {{
          for (let ri = steps.length - 1; ri >= 0; ri--) {{
            const stepVal = steps[ri];
            const rIn = FIG_RADII[ri], rOut = FIG_RADII[ri + 1];
            const baseOp = (FIG_RING_OPACITIES[ri] * (1.0)).toFixed(2);
            FIG_DIRS.forEach(d => {{
              const dPath = figArcPath(rIn, rOut, d.dir, 8);
              const dx = d.sx * stepVal, dy = d.sy * stepVal;
              const secOp = d.diag ? (FIG_RING_OPACITIES[ri] * 0.78).toFixed(2) : baseOp;
              parts.push(`<path data-fig-dx="${{dx}}" data-fig-dy="${{dy}}" data-fig-abs="${{stepVal}}" data-fig-axis="${{d.axis}}" data-fig-label="${{d.label}}" data-fig-color="${{d.color}}" data-fig-op="${{secOp}}" d="${{dPath}}" fill="${{d.color}}" fill-opacity="${{secOp}}" stroke="#0b101b" stroke-width="1.3" class="cursor-pointer"><title>Jog ${{d.title}} by ${{stepVal}} mm</title></path>`);
            }});
          }}
          // Step labels along the 22.5 deg & 202.5 deg octant boundary seams (cleanly between labels)
          steps.forEach((step, i) => {{
            const midR = (FIG_RADII[i] + FIG_RADII[i + 1]) / 2;
            const a1 = Math.PI / 8, a2 = (9 * Math.PI) / 8;
            const x1 = midR * Math.sin(a1), y1 = -midR * Math.cos(a1);
            const x2 = midR * Math.sin(a2), y2 = -midR * Math.cos(a2);
            const fs = i === 0 ? 6.8 : 8.5;
            parts.push(`<g pointer-events="none"><text x="${{x1.toFixed(1)}}" y="${{y1.toFixed(1)}}" text-anchor="middle" dominant-baseline="middle" fill="#e2e8f0" stroke="#0b101b" stroke-width="2.4" paint-order="stroke" font-size="${{fs}}" font-weight="700" font-family="ui-monospace, monospace" opacity="0.92">${{step}}</text><text x="${{x2.toFixed(1)}}" y="${{y2.toFixed(1)}}" text-anchor="middle" dominant-baseline="middle" fill="#e2e8f0" stroke="#0b101b" stroke-width="2.4" paint-order="stroke" font-size="${{fs}}" font-weight="700" font-family="ui-monospace, monospace" opacity="0.88">${{step}}</text></g>`);
          }});
        }}
        // Directional edge labels (+Y, ↗, +X, ↘, −Y, ↙, −X, ↖)
        FIG_DIRS.forEach(d => {{
          const a = d.dir * (Math.PI / 4);
          const r = outerR - (FIG_RADII[FIG_RADII.length - 1] - FIG_RADII[FIG_RADII.length - 2]) / 2;
          const fs = d.diag ? 11.5 : 10;
          const fillCol = d.diag ? '#fde68a' : '#ffffff';
          parts.push(`<text x="${{(r * Math.sin(a)).toFixed(1)}}" y="${{(-r * Math.cos(a)).toFixed(1)}}" text-anchor="middle" dominant-baseline="middle" fill="${{fillCol}}" font-size="${{fs}}" font-weight="800" font-family="ui-monospace, monospace" pointer-events="none">${{d.label}}</text>`);
        }});
        // Center Stop/Cancel/Reticle Disc
        parts.push(`<circle id="fig-center-disc" cx="0" cy="0" r="${{centerR}}" fill="#131a27" stroke="#334155" stroke-width="1.5" class="cursor-pointer"><title>Go to Work XY0 (or Cancel Jog when moving)</title></circle><circle cx="0" cy="0" r="${{centerR - 3}}" fill="#0f172a" stroke="#1e293b" stroke-width="0.6" pointer-events="none"/><g id="fig-center-content" pointer-events="none"></g>`);
        roseSvg.innerHTML = parts.join('');
        bindFigRoseEvents(roseSvg);
      }}

      // Render FigUI Z AxisBar SVG (viewBox 0 0 44 220)
      const zSvg = document.getElementById('fig-jog-z-bar');
      if (zSvg) {{
        const zSteps = figZSteps();
        const zoneFills = ['#1e293b', '#263549', '#334863'];
        let zParts = [
          `<rect x="2" y="0" width="40" height="24" rx="3" fill="#38bdf8" fill-opacity="0.18"/>`,
          `<text x="22" y="16" text-anchor="middle" fill="#38bdf8" font-size="12" font-weight="700" font-family="ui-monospace, monospace" pointer-events="none">+Z</text>`
        ];
        if (isCont) {{
          zParts.push(`<rect data-fig-z-cont="Z+" x="2" y="26" width="40" height="82" rx="3" fill="#263549" stroke="#0b101b" stroke-width="1.5" class="cursor-pointer"/>`);
          zParts.push(`<rect x="2" y="110" width="40" height="4" rx="1" fill="#334155"/>`);
          zParts.push(`<rect data-fig-z-cont="Z-" x="2" y="116" width="40" height="82" rx="3" fill="#263549" stroke="#0b101b" stroke-width="1.5" class="cursor-pointer"/>`);
        }} else {{
          zSteps.forEach((step, i) => {{
            const y = 26 + i * 28;
            const fill = zoneFills[zSteps.length - 1 - i];
            zParts.push(`<g data-fig-z-step="${{step}}" data-fig-fill="${{fill}}" class="cursor-pointer"><rect x="2" y="${{y}}" width="40" height="26" rx="2.5" fill="${{fill}}" stroke="#0b101b" stroke-width="1.5"/><text x="22" y="${{y + 16.5}}" text-anchor="middle" fill="#e2e8f0" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace" pointer-events="none">${{step}}</text></g>`);
          }});
          zParts.push(`<rect x="2" y="110" width="40" height="4" rx="1" fill="#334155"/>`);
          [...zSteps].reverse().forEach((step, i) => {{
            const y = 116 + i * 28;
            const fill = zoneFills[i];
            zParts.push(`<g data-fig-z-step="${{-step}}" data-fig-fill="${{fill}}" class="cursor-pointer"><rect x="2" y="${{y}}" width="40" height="26" rx="2.5" fill="${{fill}}" stroke="#0b101b" stroke-width="1.5"/><text x="22" y="${{y + 16.5}}" text-anchor="middle" fill="#e2e8f0" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace" pointer-events="none">${{step}}</text></g>`);
          }});
        }}
        zParts.push(`<rect x="2" y="200" width="40" height="20" rx="3" fill="#38bdf8" fill-opacity="0.18"/>`);
        zParts.push(`<text x="22" y="214" text-anchor="middle" fill="#38bdf8" font-size="12" font-weight="700" font-family="ui-monospace, monospace" pointer-events="none">−Z</text>`);
        zSvg.innerHTML = zParts.join('');
        bindFigZBarEvents(zSvg);
      }}
      updateFigCenterReadout();
    }}

    function bindFigRoseEvents(svg) {{
      svg.querySelectorAll('.mainsail-home-ear').forEach(el => {{
        const path = el.querySelector('path');
        const cmd = el.getAttribute('data-home-cmd');
        const baseFill = el.getAttribute('data-home-fill');
        const hoverFill = el.getAttribute('data-home-hover');
        el.addEventListener('pointerenter', () => {{
          if (path) path.setAttribute('fill', hoverFill);
        }});
        el.addEventListener('pointerleave', () => {{
          if (path) path.setAttribute('fill', baseFill);
        }});
        el.addEventListener('click', () => sendFluidNCRealtime(cmd));
      }});
      const center = svg.querySelector('#fig-center-disc');
      if (center) {{
        center.addEventListener('click', () => {{
          if (figJogState.isJogging) cancelFigJogNow();
          else goToWorkZero('XY');
        }});
      }}
      svg.querySelectorAll('[data-fig-abs]').forEach(el => {{
        const op = el.getAttribute('data-fig-op');
        const ax = el.getAttribute('data-fig-axis');
        const absVal = el.getAttribute('data-fig-abs');
        const dirLbl = el.getAttribute('data-fig-label');
        const dx = Number(el.getAttribute('data-fig-dx') || 0);
        const dy = Number(el.getAttribute('data-fig-dy') || 0);
        el.addEventListener('pointerenter', () => {{
          el.setAttribute('fill-opacity', '0.88');
          figJogState.hoverAxis = ax;
          figJogState.hoverStep = absVal;
          figJogState.hoverDirLabel = dirLbl;
          updateFigCenterReadout();
        }});
        el.addEventListener('pointerleave', () => {{
          el.setAttribute('fill-opacity', op);
          figJogState.hoverAxis = null;
          figJogState.hoverStep = null;
          figJogState.hoverDirLabel = null;
          updateFigCenterReadout();
        }});
        el.addEventListener('click', () => sendJogMoves({{ X: dx, Y: dy }}, figJogState.xyFeed));
      }});
      svg.querySelectorAll('[data-fig-cont]').forEach(el => {{
        const dirs = String(el.getAttribute('data-fig-cont') || '').split(',').filter(Boolean);
        const ax = el.getAttribute('data-fig-axis');
        const dirLbl = el.getAttribute('data-fig-label');
        const baseOp = el.getAttribute('data-fig-op') || '0.28';
        el.addEventListener('pointerenter', () => {{
          el.setAttribute('fill-opacity', '0.85');
          figJogState.hoverAxis = ax;
          figJogState.hoverDirLabel = dirLbl;
          updateFigCenterReadout();
        }});
        el.addEventListener('pointerleave', () => {{
          el.setAttribute('fill-opacity', baseOp);
          figJogState.hoverAxis = null;
          figJogState.hoverDirLabel = null;
          stopFigContJog(true);
        }});
        el.addEventListener('pointerdown', (e) => {{
          try {{ el.setPointerCapture(e.pointerId); }} catch (_) {{}}
          el.setAttribute('fill-opacity', '0.94');
          figJogState.hoverAxis = ax;
          figJogState.hoverDirLabel = dirLbl;
          const vecFeed = Math.round(figJogState.xyFeed * Math.sqrt(Math.max(1, dirs.length)));
          startFigContJog(dirs, vecFeed);
        }});
        el.addEventListener('pointerup', () => {{ el.setAttribute('fill-opacity', baseOp); stopFigContJog(true); }});
        el.addEventListener('pointercancel', () => {{ el.setAttribute('fill-opacity', baseOp); stopFigContJog(true); }});
      }});
    }}

    function bindFigZBarEvents(svg) {{
      svg.querySelectorAll('[data-fig-z-step]').forEach(el => {{
        const rect = el.querySelector('rect');
        const baseFill = el.getAttribute('data-fig-fill');
        const delta = Number(el.getAttribute('data-fig-z-step'));
        el.addEventListener('pointerenter', () => {{
          if (rect) rect.setAttribute('fill', '#0284c7');
          figJogState.hoverAxis = 'Z';
          figJogState.hoverStep = String(Math.abs(delta));
          updateFigCenterReadout();
        }});
        el.addEventListener('pointerleave', () => {{
          if (rect) rect.setAttribute('fill', baseFill);
          figJogState.hoverAxis = null;
          figJogState.hoverStep = null;
          updateFigCenterReadout();
        }});
        el.addEventListener('click', () => sendStepJog('Z', delta, figJogState.zFeed));
      }});
      svg.querySelectorAll('[data-fig-z-cont]').forEach(el => {{
        const dirCode = el.getAttribute('data-fig-z-cont');
        el.addEventListener('pointerenter', () => {{
          el.setAttribute('fill', '#0284c7');
          figJogState.hoverAxis = 'Z';
          updateFigCenterReadout();
        }});
        el.addEventListener('pointerleave', () => {{
          el.setAttribute('fill', '#263549');
          figJogState.hoverAxis = null;
          stopFigContJog(true);
        }});
        el.addEventListener('pointerdown', (e) => {{
          try {{ el.setPointerCapture(e.pointerId); }} catch (_) {{}}
          el.setAttribute('fill', '#0ea5e9');
          figJogState.hoverAxis = 'Z';
          startFigContJog([dirCode], figJogState.zFeed);
        }});
        el.addEventListener('pointerup', () => {{ el.setAttribute('fill', '#263549'); stopFigContJog(true); }});
        el.addEventListener('pointercancel', () => {{ el.setAttribute('fill', '#263549'); stopFigContJog(true); }});
      }});
    }}

    function initFigUIJogPad() {{
      renderFigUIJogPad();
      window.addEventListener('keydown', (e) => {{
        if (figJogState.mode !== 'continuous' || !figJogState.keyboard) return;
        if (e.ctrlKey || e.altKey || e.metaKey) return;
        const tag = (e.target && e.target.tagName) || '';
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
        const sec = document.getElementById('section-macros');
        if (!sec || sec.style.display === 'none') return;
        const map = {{ ArrowRight: 'X+', ArrowLeft: 'X-', ArrowUp: 'Y+', ArrowDown: 'Y-', '+': 'Z+', '=': 'Z+', '-': 'Z-' }};
        const dir = map[e.key];
        if (!dir) return;
        e.preventDefault();
        if (e.repeat || figJogState.pressedKeys.has(dir)) return;
        const opp = dir[0] + (dir[1] === '+' ? '-' : '+');
        figJogState.pressedKeys.delete(opp);
        figJogState.pressedKeys.add(dir);
        const dirs = [...figJogState.pressedKeys];
        const hasXY = dirs.some(d => d[0] === 'X' || d[0] === 'Y');
        const feed = Math.round((hasXY ? figJogState.xyFeed : figJogState.zFeed) * Math.sqrt(dirs.length));
        startFigContJog(dirs, feed);
      }});
      window.addEventListener('keyup', (e) => {{
        if (figJogState.mode !== 'continuous' || !figJogState.keyboard) return;
        const axMap = {{ ArrowRight: 'X', ArrowLeft: 'X', ArrowUp: 'Y', ArrowDown: 'Y', '+': 'Z', '=': 'Z', '-': 'Z' }};
        const ax = axMap[e.key];
        if (!ax) return;
        figJogState.pressedKeys.delete(ax + '+');
        figJogState.pressedKeys.delete(ax + '-');
        const dirs = [...figJogState.pressedKeys];
        if (dirs.length > 0) {{
          const hasXY = dirs.some(d => d[0] === 'X' || d[0] === 'Y');
          const feed = Math.round((hasXY ? figJogState.xyFeed : figJogState.zFeed) * Math.sqrt(dirs.length));
          startFigContJog(dirs, feed);
        }} else {{
          stopFigContJog(true);
        }}
      }});
      window.addEventListener('blur', () => {{
        if (figJogState.pressedKeys.size > 0 || figJogState.contTimer) {{
          figJogState.pressedKeys.clear();
          stopFigContJog(true);
        }}
      }});
    }}

    async function sendJog(axis, dir) {{
      const feed = (axis === 'Z') ? figJogState.zFeed : figJogState.xyFeed;
      return sendJogMoves({{ [axis]: jogStepMm * dir }}, feed);
    }}

    async function sendJogDiag(dx, dy) {{
      return sendJogMoves({{ X: jogStepMm * dx, Y: jogStepMm * dy }}, figJogState.xyFeed);
    }}

    async function goToWorkZero(axes) {{
      const mode = String(axes || '').toUpperCase();
      const markMove = () => {{
        if (figJogState.jogTimer) clearTimeout(figJogState.jogTimer);
        figJogState.lastMoveType = 'move';
        figJogState.isJogging = true;
        updateFigCenterReadout();
      }};
      if (mode === 'Z') {{
        if (!confirm('Move Z to Work Z=0 (G90 G1 Z0 F300)? Ensure tool is clear and Z0 is calibrated.')) return;
        markMove();
        await sendFluidNCRealtime('G90 G1 Z0 F300');
      }} else if (mode === 'XYZ') {{
        if (!confirm('Move to Work X0 Y0 first, then move Z to Work Z=0 (F300)? Ensure path is clear.')) return;
        markMove();
        await sendFluidNCRealtime('G90 G0 X0 Y0');
        await sendFluidNCRealtime('G90 G1 Z0 F300');
      }} else if (mode === 'X') {{
        markMove();
        await sendFluidNCRealtime('G90 G0 X0');
      }} else if (mode === 'Y') {{
        markMove();
        await sendFluidNCRealtime('G90 G0 Y0');
      }} else if (mode === 'XY') {{
        markMove();
        await sendFluidNCRealtime('G90 G0 X0 Y0');
      }}
      figJogState.jogTimer = setTimeout(() => {{
        figJogState.jogTimer = null;
        figJogState.isJogging = false;
        updateFigCenterReadout();
        refreshLiveBedTool();
      }}, 450);
    }}

    let uiConfigState = {{
      touch_probe_enabled: false,
      show_macros_in_dispatch: true,
      enable_homing_btn: true,
      enable_unlock_btn: true,
      enable_zero_work_btn: true,
      enable_pcb_z_offset: true,
      pcb_thickness_mm: 1.6,
      z_switch_above_bed_mm: 5.5
    }};

    async function loadUIConfig() {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/ui_config`, {{ cache: 'no-store' }});
        if (res.ok) {{
          uiConfigState = await res.json();
          applyUIConfig();
        }}
      }} catch (e) {{}}
    }}

    async function saveUIConfigPartial(patch) {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/ui_config`, {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(patch)
        }});
        if (res.ok) {{
          uiConfigState = await res.json();
          applyUIConfig();
          loadMacrosAndHeightMap();
        }}
      }} catch (e) {{}}
    }}

    function applyUIConfig() {{
      const u = uiConfigState;
      const setChk = (id, val) => {{ const el = document.getElementById(id); if (el) el.checked = !!val; }};
      setChk('cfg-touch-probe', u.touch_probe_enabled);
      setChk('cfg-show-macros-dispatch', u.show_macros_in_dispatch);
      setChk('cfg-enable-homing', u.enable_homing_btn);
      setChk('cfg-enable-unlock', u.enable_unlock_btn);
      setChk('cfg-enable-zero', u.enable_zero_work_btn);
      setChk('cfg-enable-hmap', u.enable_heightmap_leveling);
      const tIn = document.getElementById('cfg-pcb-thickness');
      if (tIn) tIn.value = Number(u.pcb_thickness_mm ?? 1.6).toFixed(2);
      const swIn = document.getElementById('cfg-z-switch-offset');
      if (swIn) swIn.value = Number(u.z_switch_above_bed_mm ?? 5.5).toFixed(2);

      // Toggle Homing / Unlock / Zero buttons in Dispatch & Macros
      const toggleVis = (ids, show) => ids.forEach(id => {{
        const el = document.getElementById(id);
        if (el) el.style.display = show ? '' : 'none';
      }});
      toggleVis(['btn-dispatch-home', 'btn-macro-home', 'fig-compact-home-block'], u.enable_homing_btn);
      toggleVis(['btn-dispatch-unlock', 'btn-macro-unlock'], u.enable_unlock_btn);
      toggleVis(['btn-dispatch-zero', 'btn-macro-zero-xy', 'btn-macro-zero-z'], u.enable_zero_work_btn);
      renderFigUIJogPad();

      // Gate Touch-Probe buttons when touch_probe_enabled is false
      ['btn-hm-scan', 'btn-align-probe'].forEach(id => {{
        const b = document.getElementById(id);
        if (!b) return;
        b.disabled = !u.touch_probe_enabled;
        b.classList.toggle('opacity-40', !u.touch_probe_enabled);
        b.classList.toggle('cursor-not-allowed', !u.touch_probe_enabled);
        b.setAttribute('data-tip', u.touch_probe_enabled
          ? 'Run G38.2 Touch Probe'
          : 'Touch Probe disabled in ui_config.json');
      }});

      // Sync CNC Bridge Transport controls
      const trSel = document.getElementById('cnc-transport-select');
      if (trSel && u.cnc_transport) trSel.value = u.cnc_transport;
      const baudSel = document.getElementById('cnc-usb-baud-select');
      if (baudSel && u.cnc_baudrate) baudSel.value = String(u.cnc_baudrate);
      const portSel = document.getElementById('cnc-usb-port-select');
      if (portSel && u.cnc_serial_port) portSel.value = u.cnc_serial_port;
      updateBridgeControlVisibility(u.cnc_transport || 'auto');

      // Show/hide Quick Macros strip in Dispatch
      const dBar = document.getElementById('dispatch-macros-bar');
      if (dBar) dBar.style.display = u.show_macros_in_dispatch ? 'flex' : 'none';
    }}

    function renderDispatchMacrosBar() {{
      const list = document.getElementById('dispatch-macros-list');
      if (!list) return;
      list.innerHTML = (macrosCatalog || []).map(m => {{
        const isAct = !!(liveStreamState && liveStreamState.active && liveStreamState.filename === m.file);
        const isJustDone = !isAct && !!(liveStreamState && liveStreamState.lastCompletedFile === m.file);
        const cls = isAct
          ? 'px-2.5 py-1 rounded-lg bg-cyan-600/30 text-cyan-200 border border-cyan-400 ring-1 ring-cyan-400/50 text-[11px] font-bold transition cursor-pointer flex items-center gap-1.5 animate-pulse'
          : (isJustDone
            ? 'px-2.5 py-1 rounded-lg bg-amber-600/25 text-amber-200 border border-amber-400/70 ring-1 ring-amber-400/40 text-[11px] font-bold transition cursor-pointer flex items-center gap-1.5'
            : 'px-2.5 py-1 rounded-lg bg-slate-800/90 hover:bg-blue-600 text-slate-200 hover:text-white border border-slate-700/80 text-[11px] font-medium transition cursor-pointer flex items-center gap-1.5');
        return `
        <button type="button" onclick="runMacroOnCNC('${{m.file}}', this)"
                class="${{cls}}"
                data-tip="${{m.description || m.file}}">
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
          <span>${{m.name}}${{isAct ? ' (Live)' : (isJustDone ? ' (Finished)' : '')}}</span>
        </button>`;
      }}).join('');
    }}

    async function applyPcbThicknessZero() {{
      const t = Number(document.getElementById('cfg-pcb-thickness')?.value || 1.6);
      const sw = Number(document.getElementById('cfg-z-switch-offset')?.value ?? 5.5);
      await saveUIConfigPartial({{ pcb_thickness_mm: t, z_switch_above_bed_mm: sw }});
      await runMacroOnCNC('pcb_z_zero_thickness.gcode', null);
    }}

    async function applyPcbSwitchZero() {{
      const t = Number(document.getElementById('cfg-pcb-thickness')?.value || 1.6);
      const sw = Number(document.getElementById('cfg-z-switch-offset')?.value ?? 5.5);
      await saveUIConfigPartial({{ pcb_thickness_mm: t, z_switch_above_bed_mm: sw }});
      await runMacroOnCNC('pcb_z_zero_switch.gcode', null);
    }}

    let liveBedTimer = null;
    let lastLiveToolPos = null;

    function startLiveBedPolling() {{
      refreshLiveBedTool();
      if (liveBedTimer) clearInterval(liveBedTimer);
      liveBedTimer = setInterval(() => {{
        const sec = document.getElementById('section-macros');
        if (sec && sec.style.display !== 'none') refreshLiveBedTool();
      }}, 1200);
    }}

    async function refreshLiveBedTool() {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/fluidnc_status?ip=${{encodeURIComponent(fluidncTargetIp)}}${{machineQuerySuffix(true)}}`, {{ cache: 'no-store' }});
        const d = await res.json();
        applyFluidNCStatusPayload(d);
      }} catch (e) {{}}
    }}

    function drawLiveBedToolCanvas(statusObj) {{
      const canvas = document.getElementById('macro-live-bed-canvas');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const W = canvas.width = canvas.clientWidth || 420;
      const H = canvas.height = 220;
      ctx.fillStyle = '#070a10';
      ctx.fillRect(0, 0, W, H);

      const pad = 18;
      const sc = Math.min((W - 2 * pad) / cncBedTravelX, (H - 2 * pad) / cncBedTravelY);
      const ox = (W - cncBedTravelX * sc) / 2;
      const oy = H - (H - cncBedTravelY * sc) / 2;
      const tx = (x) => ox + x * sc;
      const ty = (y) => oy - y * sc;

      // Bed outline (0..275 x 0..170)
      ctx.strokeStyle = '#334155';
      ctx.lineWidth = 1.2;
      ctx.strokeRect(tx(0), ty(cncBedTravelY), cncBedTravelX * sc, cncBedTravelY * sc);

      // Milling zone (0..260)
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = '#0284c7';
      ctx.strokeRect(tx(0), ty(cncBedTravelY), cncBedMillingX * sc, cncBedTravelY * sc);
      ctx.setLineDash([]);

      // Front Half outline (0..{sheet_w:.0f} x 0..{y_split:.0f})
      ctx.fillStyle = 'rgba(16, 185, 129, 0.08)';
      ctx.fillRect(tx(0), ty({y_split:.1f}), {sheet_w:.1f} * sc, {y_split:.1f} * sc);
      ctx.strokeStyle = 'rgba(16, 185, 129, 0.45)';
      ctx.strokeRect(tx(0), ty({y_split:.1f}), {sheet_w:.1f} * sc, {y_split:.1f} * sc);

      // Bed clamps
      (bedHoldersList || []).forEach(h => {{
        ctx.fillStyle = 'rgba(239, 68, 68, 0.25)';
        ctx.strokeStyle = '#ef4444';
        if ((h.shape || '').toLowerCase() === 'circle') {{
          const r = ((h.diameter || 12) / 2 + (h.holder_gap || 3)) * sc;
          ctx.beginPath();
          ctx.arc(tx(h.x), ty(h.y), r, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }} else {{
          const hw = (h.width || 12) / 2 + (h.holder_gap || 3.5);
          const hl = (h.length || 22) / 2 + (h.holder_gap || 3.5);
          ctx.fillRect(tx(h.x - hw), ty(h.y + hl), hw * 2 * sc, hl * 2 * sc);
          ctx.strokeRect(tx(h.x - hw), ty(h.y + hl), hw * 2 * sc, hl * 2 * sc);
        }}
      }});

      // Z-Probe Limit Switch
      if (bedZSwitch && bedZSwitch.enabled !== false) {{
        const sx = bedZSwitch.x_mm || 272.001, sy = bedZSwitch.y_mm || 135.002;
        const sw = (bedZSwitch.width_mm || 7) / 2 + (bedZSwitch.danger_margin_mm || 6);
        const sl = (bedZSwitch.length_mm || 20) / 2 + (bedZSwitch.danger_margin_mm || 6);
        ctx.fillStyle = 'rgba(239, 68, 68, 0.35)';
        ctx.fillRect(tx(sx - sw), ty(sy + sl), sw * 2 * sc, sl * 2 * sc);
      }}

      // Live Tool Crosshair
      const pos = statusObj && (statusObj.wpos || statusObj.mpos);
      if (pos) {{
        const px = tx(pos[0]), py = ty(pos[1]);
        ctx.strokeStyle = 'rgba(34, 211, 238, 0.6)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(px, ty(cncBedTravelY)); ctx.lineTo(px, ty(0));
        ctx.moveTo(tx(0), py); ctx.lineTo(tx(cncBedTravelX), py);
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(px, py, 5, 0, Math.PI * 2);
        ctx.fillStyle = '#22d3ee';
        ctx.fill();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }}
    }}

    async function runHeightMapScan() {{
      const btn = document.getElementById('btn-hm-scan');
      const st = document.getElementById('hm-status');
      if (btn) {{ btn.disabled = true; btn.classList.add('opacity-50'); }}
      if (st) st.innerText = 'Scanning bed height map (G38.2)...';
      const payload = getSelectedMachinePayload({{
        x_min: Number(document.getElementById('hm-xmin').value || 25),
        x_max: Number(document.getElementById('hm-xmax').value || 185),
        y_min: Number(document.getElementById('hm-ymin').value || 25),
        y_max: Number(document.getElementById('hm-ymax').value || 130),
        nx: Number(document.getElementById('hm-nx').value || 5),
        ny: Number(document.getElementById('hm-ny').value || 4),
        probe_min_z: Number(document.getElementById('hm-zmin').value || -3),
        feed: Number(document.getElementById('hm-feed').value || 60),
        safe_z: 5.0,
        half: 'front'
      }});
      try {{
        const res = await fetch(`${{getApiBase()}}/api/heightmap_scan`, {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(payload)
        }});
        const d = await res.json();
        if (d.success) {{
          currentHeightmap = d;
          if (st) st.innerText = `Scanned ${{d.probed_count}} pts | Warpage: ${{d.range_mm}} mm`;
          renderHeightMap();
        }} else {{
          if (st) st.innerText = 'Scan failed: ' + (d.error || 'Unknown error');
        }}
      }} catch (e) {{
        if (st) st.innerText = 'Scan error: ' + e;
      }} finally {{
        if (btn) {{ btn.disabled = false; btn.classList.remove('opacity-50'); }}
      }}
    }}

    function setHeightMapMode(mode) {{
      hmViewMode = mode;
      document.getElementById('hm-mode-2d').className = mode === '2d'
        ? 'px-2.5 py-1 bg-cyan-600 text-white font-semibold text-xs cursor-pointer'
        : 'px-2.5 py-1 bg-slate-800 text-slate-300 text-xs cursor-pointer';
      document.getElementById('hm-mode-3d').className = mode === '3d'
        ? 'px-2.5 py-1 bg-cyan-600 text-white font-semibold text-xs cursor-pointer'
        : 'px-2.5 py-1 bg-slate-800 text-slate-300 text-xs cursor-pointer';
      renderHeightMap();
    }}

    function _hmColor(dz, halfSpan) {{
      const t = halfSpan > 1e-5 ? Math.max(-1, Math.min(1, dz / halfSpan)) : 0;
      if (t < 0) {{
        const u = 1 + t;
        const r = Math.round(30 + u * 20);
        const g = Math.round(120 + u * 110);
        const b = Math.round(240 - u * 80);
        return `rgb(${{r}},${{g}},${{b}})`;
      }} else {{
        const r = Math.round(50 + t * 195);
        const g = Math.round(230 - t * 160);
        const b = Math.round(160 - t * 110);
        return `rgb(${{r}},${{g}},${{b}})`;
      }}
    }}

    function renderHeightMap() {{
      const canvas = document.getElementById('hm-canvas');
      const stats = document.getElementById('hm-stats');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const W = canvas.width = canvas.clientWidth || 640;
      const H = canvas.height = 360;
      ctx.fillStyle = '#070a10';
      ctx.fillRect(0, 0, W, H);

      if (!currentHeightmap || !currentHeightmap.points || !currentHeightmap.points.length) {{
        ctx.fillStyle = '#64748b';
        ctx.font = '12px monospace';
        ctx.textAlign = 'center';
        ctx.fillText('No height map scanned yet. Configure grid and click Scan Bed.', W / 2, H / 2);
        return;
      }}

      const hm = currentHeightmap;
      if (stats) {{
        stats.innerText = `Pts: ${{hm.probed_count}} | Min: ${{hm.min_z.toFixed(3)}}mm | Max: ${{hm.max_z.toFixed(3)}}mm | ΔZ: ${{hm.range_mm.toFixed(3)}}mm (${{hm.scanned_at}})`;
      }}

      const validPts = hm.points.filter(p => p.dz !== null && !p.skipped);
      const maxAbs = Math.max(0.05, ...validPts.map(p => Math.abs(p.dz)));
      const pad = 42;

      if (hmViewMode === '2d') {{
        const uw = W - 2 * pad;
        const uh = H - 2 * pad;
        const cw = uw / Math.max(1, hm.nx);
        const ch = uh / Math.max(1, hm.ny);
        const xs = [...new Set(hm.points.map(p => p.x))].sort((a, b) => a - b);
        const ys = [...new Set(hm.points.map(p => p.y))].sort((a, b) => a - b);

        hm.points.forEach(p => {{
          const ix = xs.indexOf(p.x);
          const iy = ys.indexOf(p.y);
          const rx = pad + ix * cw;
          const ry = H - pad - (iy + 1) * ch;
          ctx.fillStyle = p.skipped ? '#1e293b' : (p.dz === null ? '#3f1d2b' : _hmColor(p.dz, maxAbs));
          ctx.fillRect(rx + 2, ry + 2, Math.max(4, cw - 4), Math.max(4, ch - 4));
          ctx.fillStyle = '#090d16';
          ctx.font = 'bold 10px monospace';
          ctx.textAlign = 'center';
          const lbl = p.skipped ? 'CLAMP' : (p.dz === null ? 'ERR' : (p.dz >= 0 ? '+' : '') + p.dz.toFixed(3));
          if (p.skipped || p.dz === null) ctx.fillStyle = '#94a3b8';
          ctx.fillText(lbl, rx + cw / 2, ry + ch / 2 + 3);
        }});
      }} else {{
        // 3D Isometric Mesh
        const cx = W / 2, cy = H / 2 + 35;
        const scale = Math.min(W, H) * 0.0022;
        const zScale = 80.0 / maxAbs;
        const proj = (x, y, dz) => {{
          const nx0 = (x - (hm.x_min + hm.x_max) / 2) * scale;
          const ny0 = (y - (hm.y_min + hm.y_max) / 2) * scale;
          const sx = cx + (nx0 - ny0) * 120;
          const sy = cy + (nx0 + ny0) * 60 - (dz || 0) * zScale;
          return [sx, sy];
        }};
        hm.points.forEach(p => {{
          const [sx, sy] = proj(p.x, p.y, p.dz || 0);
          ctx.beginPath();
          ctx.arc(sx, sy, 5, 0, Math.PI * 2);
          ctx.fillStyle = p.skipped ? '#475569' : (p.dz === null ? '#ef4444' : _hmColor(p.dz, maxAbs));
          ctx.fill();
          ctx.fillStyle = '#cbd5e1';
          ctx.font = '10px monospace';
          ctx.textAlign = 'center';
          if (p.dz !== null) ctx.fillText((p.dz >= 0 ? '+' : '') + p.dz.toFixed(2), sx, sy - 8);
        }});
      }}
    }}

    let boardAlignState = {{ enabled: false, dx: 0, dy: 0, theta_deg: 0, points: {{ l1: [0,30], l2: [0,115], f1: [45,0], f2: [165,0] }} }};

    async function loadBoardAlignment() {{
      try {{
        const res = await fetch(`${{getApiBase()}}/api/board_alignment`, {{ cache: 'no-store' }});
        const d = await res.json();
        boardAlignState = d;
        renderBoardAlignmentUI();
      }} catch (e) {{}}
    }}

    function renderBoardAlignmentUI() {{
      const a = boardAlignState;
      const chk = document.getElementById('align-enabled-chk');
      if (chk) chk.checked = !!a.enabled;
      if (a.points) {{
        ['l1', 'l2', 'f1', 'f2'].forEach(k => {{
          const el = document.getElementById('align-pt-' + k);
          if (el && a.points[k]) el.innerText = `${{Number(a.points[k][0]).toFixed(2)}}, ${{Number(a.points[k][1]).toFixed(2)}}`;
        }});
      }}
      const sum = document.getElementById('align-summary');
      if (sum) sum.innerText = `ΔX: ${{Number(a.dx || 0).toFixed(3)}}mm | ΔY: ${{Number(a.dy || 0).toFixed(3)}}mm | θ: ${{Number(a.theta_deg || 0).toFixed(3)}}°`;
      const badge = document.getElementById('dispatch-align-badge');
      if (badge) {{
        if (a.enabled) {{
          badge.classList.remove('hidden');
          badge.innerText = `Align: ΔX${{Number(a.dx).toFixed(2)}} ΔY${{Number(a.dy).toFixed(2)}} ${{Number(a.theta_deg).toFixed(2)}}°`;
        }} else {{
          badge.classList.add('hidden');
        }}
      }}
    }}

    async function captureEdgePoint(key) {{
      try {{
        const stRes = await fetch(`${{getApiBase()}}/api/fluidnc_status?ip=${{encodeURIComponent(fluidncTargetIp)}}${{machineQuerySuffix(true)}}`, {{ cache: 'no-store' }});
        const st = await stRes.json();
        const pos = st.wpos || st.mpos;
        if (!pos) {{ alert('CNC Offline - cannot capture position'); return; }}
        boardAlignState.points[key] = [Number(pos[0].toFixed(3)), Number(pos[1].toFixed(3))];
        const res = await fetch(`${{getApiBase()}}/api/board_alignment_save`, {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ points: boardAlignState.points, enabled: true }})
        }});
        boardAlignState = await res.json();
        renderBoardAlignmentUI();
      }} catch (e) {{ alert('Capture failed: ' + e); }}
    }}

    async function toggleBoardAlignment(enabled) {{
      const res = await fetch(`${{getApiBase()}}/api/board_alignment_save`, {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ enabled: enabled }})
      }});
      boardAlignState = await res.json();
      renderBoardAlignmentUI();
    }}

    async function resetBoardAlignment() {{
      const res = await fetch(`${{getApiBase()}}/api/board_alignment_save`, {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ reset: true }})
      }});
      boardAlignState = await res.json();
      renderBoardAlignmentUI();
    }}

    async function probe4PtAlignment() {{
      const btn = document.getElementById('btn-align-probe');
      if (btn) {{ btn.disabled = true; btn.classList.add('opacity-50'); }}
      try {{
        const res = await fetch(`${{getApiBase()}}/api/board_alignment_probe`, {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(getSelectedMachinePayload({{}}))
        }});
        const d = await res.json();
        if (d.success) {{
          boardAlignState = d;
          renderBoardAlignmentUI();
        }} else {{
          alert('Edge probe failed: ' + (d.error || ''));
        }}
      }} catch (e) {{
        alert('Probe error: ' + e);
      }} finally {{
        if (btn) {{ btn.disabled = false; btn.classList.remove('opacity-50'); }}
      }}
    }}

    window.addEventListener('DOMContentLoaded', function() {{
      initFloatingTooltips();
      switchDashboardTab('section-fluidnc-upload');
      updateCircuitView();
      filterUnitSubmenu('ALL');
      selectBedSheet(1);
      updateChecklistProgress();
      initFluidNCDispatcher();
      initGCodeCanvasEvents();
      initLiveStreamCanvasEvents();
      loadUIConfig().then(async () => {{
        const ok = await loadDispatchMachines();
        if (!ok) {{
          scanCNCUsbPorts();
          initBridgeEventStream();
          testFluidNCConnection();
          loadDispatchRoutines();
        }}
      }});
      loadMacrosAndHeightMap();
      loadBoardAlignment();
      initFigUIJogPad();
      startLiveBedPolling();
    }});
  </script>
</head>
<body class="min-h-screen antialiased selection:bg-blue-500/30 selection:text-white">
  <!-- Minimalist Sticky Workspace Header -->
  <header class="sticky top-0 z-30 border-b border-slate-800/80 bg-[#090b10]/95 backdrop-blur-md">
    <div class="max-w-7xl mx-auto px-4 sm:px-6 py-2.5 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-2.5">
        <div class="w-8 h-8 rounded-full bg-black border border-slate-600/80 flex items-center justify-center shadow-sm overflow-hidden" aria-hidden="true">
          <svg width="28" height="28" viewBox="0 0 124 124" fill="none" xmlns="http://www.w3.org/2000/svg">
            <path d="M62 124C96.2417 124 124 96.2417 124 62C124 27.7583 96.2417 0 62 0C27.7583 0 0 27.7583 0 62C0 96.2417 27.7583 124 62 124Z" fill="black"/>
            <path d="M69.6709 24.0399C69.6709 29.5848 65.1759 34.0798 59.631 34.0798C54.0861 34.0798 49.5911 29.5848 49.5911 24.0399C49.5911 18.495 54.0861 14 59.631 14C65.1759 14 69.6709 18.495 69.6709 24.0399Z" fill="white"/>
            <path d="M35.3178 72.0256C43.0677 72.0547 47.565 63.0056 43.9977 56.1121C42.0278 52.3056 40.5675 48.5484 40.5675 45.7749C40.5675 43.0013 42.0278 39.2551 43.9977 35.4634C47.565 28.5967 43.0677 19.5138 35.3178 19.4846C30.1717 19.4653 26 23.6213 26 28.7675V45.7201V62.6726C26 67.8188 30.1717 72.0062 35.3178 72.0256Z" fill="white"/>
            <path d="M61.8121 108.621L55.0372 98.9451C52.231 94.9374 53.205 89.4136 57.2127 86.6074C61.2204 83.8011 66.7443 84.7751 69.5505 88.7829L76.3254 98.4584C79.1316 102.466 78.1576 107.99 74.1499 110.796C70.1422 113.602 64.6184 112.628 61.8121 108.621Z" fill="white"/>
            <path d="M79.3837 97.0543L47.5418 51.5794C44.7356 47.5717 45.7096 42.0479 49.7173 39.2417C53.725 36.4354 59.2488 37.4094 62.0551 41.4172L93.8969 86.892C96.7031 90.8998 95.7292 96.4236 91.7214 99.2298C87.7137 102.036 82.1899 101.062 79.3837 97.0543Z" fill="white"/>
          </svg>
        </div>
        <div>
          <h1 class="text-sm font-bold tracking-tight text-slate-100">KiBlocks PCBFab &middot; CAM Studio</h1>
          <div id="cam-hdr-machine-meta" class="text-[11px] font-mono text-slate-400">{svg_escape(hdr_meta_text)}</div>
        </div>
      </div>

      <!-- Minimalist Tab Switcher -->
      <nav class="flex flex-wrap items-center gap-1 text-xs" role="tablist" aria-label="Workspace Tabs">
        <button type="button" data-tab="section-fluidnc-upload" onclick="switchDashboardTab('section-fluidnc-upload')" role="tab" aria-selected="true"
                class="nav-tab active px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
          <span>Dispatch</span>
        </button>
        <button type="button" data-tab="section-gerber" onclick="switchDashboardTab('section-gerber')" role="tab" aria-selected="false"
                class="nav-tab px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>
          <span>Gerber</span>
        </button>
        <button type="button" data-tab="section-units" onclick="switchDashboardTab('section-units')" role="tab" aria-selected="false"
                class="nav-tab px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/></svg>
          <span>Units</span>
        </button>
        <button type="button" data-tab="section-sheets" onclick="switchDashboardTab('section-sheets')" role="tab" aria-selected="false"
                class="nav-tab px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
          <span>Sheets</span>
        </button>
        <button type="button" data-tab="section-cncbed" onclick="switchDashboardTab('section-cncbed')" role="tab" aria-selected="false"
                class="nav-tab px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M2 10h20"/></svg>
          <span>CNC Bed</span>
        </button>
        <button type="button" data-tab="section-checklist" onclick="switchDashboardTab('section-checklist')" role="tab" aria-selected="false"
                class="nav-tab px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
          <span>Checklist</span>
        </button>
        <button type="button" data-tab="section-macros" onclick="switchDashboardTab('section-macros')" role="tab" aria-selected="false"
                class="nav-tab px-3 py-1.5 rounded-lg border border-transparent text-slate-400 hover:text-slate-100 hover:bg-slate-800/60 transition font-medium flex items-center gap-1.5 cursor-pointer" data-tip="Custom Macros &amp; Bed Height Map">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>
          <span>Macros</span>
        </button>
      </nav>

      <!-- Compact Status & Safety Indicators -->
      <div class="flex items-center gap-2 text-xs">
        <button type="button" id="btn-virtual-estop" onclick="triggerVirtualEStop()"
                class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-red-600 hover:bg-red-500 active:scale-95 text-white font-bold border border-red-400/60 shadow-lg shadow-red-950/60 transition cursor-pointer"
                data-tip="VIRTUAL E-STOP: Immediate Feed Hold (!) + Soft Reset (0x18) + Spindle OFF (M5)" aria-label="Virtual Emergency Stop">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
          <span>E-STOP</span>
        </button>
        <span id="cam-hdr-zswitch" class="p-1.5 rounded-lg bg-red-500/10 border border-red-500/30 text-red-400 cursor-help"
              data-tip="Z-Switch Keep-Out: X{z_switch_x:.1f} Y{z_switch_y:.1f}mm">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
        </span>
        <span class="px-2 py-1 rounded-lg bg-slate-900 border border-slate-800 font-mono text-[11px] text-amber-300"
              data-tip="{len(holders_mgr.holders)} bed clamps &bull; Y-Split {y_split:.0f}mm &bull; {svg_escape(breakaway_cfg.label)}">
          {len(holders_mgr.holders)} Clamps
        </span>
        <a id="cam-hdr-controller-link" href="http://{svg_escape(eff_endpoint)}" target="_blank" rel="noopener noreferrer"
           class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-medium transition"
           data-tip="Open Active CNC Controller WebUI in new tab">
          <span id="cam-hdr-controller-dot" class="w-1.5 h-1.5 rounded-full bg-emerald-300 animate-pulse" aria-hidden="true"></span>
          <span id="cam-hdr-ip-label" class="font-mono text-[11px]">{svg_escape(eff_hdr_label)}</span>
        </a>
      </div>
    </div>
  </header>

  <main class="max-w-7xl mx-auto px-4 sm:px-6 py-5">
    <!-- TAB 1: FLUIDNC DISPATCHER -->
    <section id="section-fluidnc-upload" class="dash-section glass-panel p-4 sm:p-5 rounded-2xl border border-slate-800/90">
      <div class="flex flex-wrap items-center justify-between pb-3 mb-4 border-b border-slate-800/80 gap-3">
        <div class="flex flex-wrap items-center gap-2.5">
          <h2 class="text-base font-semibold text-slate-100">G-Code Dispatch</h2>
          <span id="dispatch-done-badge" class="px-2 py-0.5 rounded-md bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 font-mono text-[11px]" data-tip="Completed steps in current view">0 / 0 Done</span>
          <div class="inline-flex items-center gap-1" role="group" aria-label="Dispatch Bulk Selection">
            <button type="button" id="btn-dispatch-tick-all" onclick="setAllDispatchDone(true)"
                    class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-600/20 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-emerald-500/35 font-mono text-[11px] font-semibold transition cursor-pointer"
                    data-tip="Tick all G-code steps in the current view">
              <span>Tick All</span>
            </button>
            <button type="button" id="btn-dispatch-untick-all" onclick="setAllDispatchDone(false)"
                    class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-800/90 hover:bg-rose-600 text-slate-300 hover:text-white border border-slate-700/80 hover:border-rose-500/40 font-mono text-[11px] font-semibold transition cursor-pointer"
                    data-tip="Untick all G-code steps in the current view">
              <span>Untick All</span>
            </button>
          </div>
          <span id="dispatch-align-badge" class="hidden px-2 py-0.5 rounded-md bg-amber-500/15 text-amber-300 border border-amber-500/30 font-mono text-[11px]" data-tip="Active 4-Point Edge Alignment compensation">Align Off</span>
          <div id="fluidnc-status-badge" class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-900 border border-slate-800 text-[11px] font-mono text-slate-300">
            <span id="fluidnc-status-dot" class="w-2 h-2 rounded-full bg-slate-500"></span>
            <span id="fluidnc-status-text">Checking...</span>
          </div>
          <span id="fluidnc-sd-indicator" class="font-mono text-[11px] text-slate-400" data-tip="FluidNC micro-SD status">SD: --</span>
        </div>

        <!-- Compact Icon Action Bar -->
        <div class="flex flex-wrap items-center gap-1.5">
          <button type="button" id="btn-dispatch-stop-stream" onclick="stopOngoingStream()" disabled
                  class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800/70 text-slate-500 border border-slate-700/60 font-semibold text-xs transition cursor-not-allowed opacity-50"
                  data-tip="Stop ongoing G-code stream immediately (! + Ctrl-X + M5)" aria-label="Stop Stream">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>
            <span>Stop</span>
          </button>
          <button type="button" onclick="testFluidNCConnection()" class="p-2 rounded-lg bg-slate-800/90 hover:bg-slate-700 text-slate-200 border border-slate-700/80 transition cursor-pointer" data-tip="Ping Active CNC Controller" aria-label="Ping CNC Controller">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21.5 2v6h-6M2.5 22v-6h6M2 11.5a10 10 0 0 1 18.8-4.3M22 12.5a10 10 0 0 1-18.8 4.2"/></svg>
          </button>
          <button type="button" id="btn-dispatch-unlock" onclick="runDispatchQuickAction('unlock')" class="p-2 rounded-lg bg-amber-600/20 hover:bg-amber-600 text-amber-300 hover:text-white border border-amber-500/30 transition cursor-pointer" data-tip="Unlock Alarm ($X)" aria-label="Unlock Alarm">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 9.9-1"/></svg>
          </button>
          <button type="button" id="btn-dispatch-home" onclick="runDispatchQuickAction('home')" class="p-2 rounded-lg bg-sky-600/20 hover:bg-sky-600 text-sky-300 hover:text-white border border-sky-500/30 transition cursor-pointer" data-tip="Home Machine ($H)" aria-label="Home Machine">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/></svg>
          </button>
          <button type="button" id="btn-dispatch-zero" onclick="runDispatchQuickAction('zero')" class="p-2 rounded-lg bg-purple-600/20 hover:bg-purple-600 text-purple-300 hover:text-white border border-purple-500/30 transition cursor-pointer" data-tip="Zero Work XYZ (G10 L20)" aria-label="Zero Work">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="22" y1="12" x2="18" y2="12"/><line x1="6" y1="12" x2="2" y2="12"/><line x1="12" y1="6" x2="12" y2="2"/><line x1="12" y1="22" x2="12" y2="18"/></svg>
          </button>
          <button type="button" id="btn-dispatch-change-tool" onclick="runMacroOnCNC('change_tool.gcode', this)" class="p-2 rounded-lg bg-rose-600/20 hover:bg-rose-600 text-rose-300 hover:text-white border border-rose-500/30 transition cursor-pointer" data-tip="Change Tool (M5 + X Max, Z Max, Y Min)" aria-label="Change Tool">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>
          </button>
          <button type="button" onclick="togglePrinterPanel()" class="p-2 rounded-lg bg-purple-600/20 hover:bg-purple-600 text-purple-300 hover:text-white border border-purple-500/30 transition cursor-pointer" data-tip="STM32 Inkjet Printer Settings" aria-label="Inkjet Printer Settings">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>
          </button>
          <button type="button" onclick="toggleCNCConsole()" class="p-2 rounded-lg bg-teal-600/20 hover:bg-teal-600 text-teal-300 hover:text-white border border-teal-500/30 transition cursor-pointer" data-tip="Toggle Live CNC Bridge Console &amp; MDI" aria-label="CNC Bridge Console">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>
          </button>
          <button type="button" onclick="toggleFluidNCFrame()" id="btn-toggle-fluidnc-frame" class="p-2 rounded-lg bg-indigo-600/20 hover:bg-indigo-600 text-indigo-300 hover:text-white border border-indigo-500/30 transition cursor-pointer" data-tip="Toggle Embedded FluidNC UI" aria-label="Embedded View">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="3" width="20" height="14" rx="2" ry="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>
          </button>
          <a id="fluidnc-open-link" href="http://{svg_escape(eff_endpoint)}" target="_blank" rel="noopener noreferrer" class="p-2 rounded-lg bg-blue-600/20 hover:bg-blue-600 text-blue-300 hover:text-white border border-blue-500/30 transition" data-tip="Open CNC Controller in New Tab" aria-label="Open CNC Controller Tab">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
          </a>
        </div>
      </div>

      <!-- Collapsible STM32 USB Inkjet Silkscreen Printer Panel -->
      <div id="stm32-printer-panel" class="hidden mb-4 p-3.5 rounded-xl bg-slate-900/90 border border-purple-500/30 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2 pb-2.5 mb-3 border-b border-slate-800">
          <div class="flex items-center gap-2">
            <span class="w-2 h-2 rounded-full bg-purple-400"></span>
            <span class="font-semibold text-slate-100">STM32 USB Inkjet Silkscreen Printer</span>
            <span id="printer-usb-status" class="font-mono text-[11px] text-slate-400">Ready</span>
          </div>
          <div class="flex items-center gap-1.5">
            <button type="button" onclick="loadPrinterSettings()" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 cursor-pointer" data-tip="Refresh USB Ports">Scan</button>
            <button type="button" onclick="testPrinterUSB()" class="px-2.5 py-1 rounded bg-sky-600/80 hover:bg-sky-500 text-white font-medium cursor-pointer" data-tip="Send Ping to STM32 USB">Test USB</button>
            <button type="button" onclick="savePrinterSettings()" class="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium cursor-pointer">Save</button>
          </div>
        </div>
        <div class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5">
          <div class="col-span-2">
            <label class="block text-[10px] uppercase text-slate-400 mb-1" for="printer-port-select">STM32 USB Port</label>
            <select id="printer-port-select" class="w-full bg-slate-950 border border-slate-700/80 rounded-lg px-2 py-1 text-slate-100 font-mono text-xs"></select>
          </div>
          <div>
            <label class="block text-[10px] uppercase text-slate-400 mb-1" for="printer-baud-select">Baudrate</label>
            <select id="printer-baud-select" class="w-full bg-slate-950 border border-slate-700/80 rounded-lg px-2 py-1 text-slate-100 font-mono text-xs">
              <option value="115200">115200</option>
              <option value="230400">230400</option>
              <option value="57600">57600</option>
            </select>
          </div>
          <div>
            <label class="block text-[10px] uppercase text-slate-400 mb-1" for="printer-dpi-select">DPI</label>
            <select id="printer-dpi-select" class="w-full bg-slate-950 border border-slate-700/80 rounded-lg px-2 py-1 text-slate-100 font-mono text-xs">
              <option value="300">300 DPI</option>
              <option value="600" selected>600 DPI</option>
              <option value="1200">1200 DPI</option>
            </select>
          </div>
          <div>
            <label class="block text-[10px] uppercase text-slate-400 mb-1" for="printer-uv-input">UV LED %</label>
            <input type="number" id="printer-uv-input" min="0" max="100" value="85" class="w-full bg-slate-950 border border-slate-700/80 rounded-lg px-2 py-1 text-slate-100 font-mono text-xs">
          </div>
          <div class="grid grid-cols-2 gap-1.5">
            <div>
              <label class="block text-[10px] uppercase text-slate-400 mb-1" for="printer-xoff-input">X Off</label>
              <input type="number" step="0.1" id="printer-xoff-input" value="0.0" class="w-full bg-slate-950 border border-slate-700/80 rounded-lg px-1.5 py-1 text-slate-100 font-mono text-xs">
            </div>
            <div>
              <label class="block text-[10px] uppercase text-slate-400 mb-1" for="printer-yoff-input">Y Off</label>
              <input type="number" step="0.1" id="printer-yoff-input" value="0.0" class="w-full bg-slate-950 border border-slate-700/80 rounded-lg px-1.5 py-1 text-slate-100 font-mono text-xs">
            </div>
          </div>
        </div>
      </div>

      <!-- Compact Controls Strip -->
      <div class="flex flex-wrap items-center justify-between gap-2.5 mb-2.5 text-xs">
        <div class="flex flex-wrap items-center gap-2">
          <div class="flex items-center gap-1.5 bg-slate-900/90 border border-amber-500/30 rounded-lg px-2 py-1" data-tip="Select CNC Machine Profile for milling (loads IP, firmware, transport, bed dimensions &amp; tools)">
            <span class="text-amber-400/90 font-mono text-[11px]">MACHINE</span>
            <select id="cnc-machine-select" onchange="onDispatchMachineChange(this.value)"
                    class="bg-transparent text-amber-200 font-mono text-xs font-semibold focus:outline-none max-w-[230px] cursor-pointer">
              <option value="{svg_escape(eff_mid)}" class="bg-slate-950 text-slate-100">{svg_escape(eff_mname or 'Default Controller')}</option>
            </select>
            <button type="button" onclick="loadDispatchMachines()" class="text-amber-300/70 hover:text-amber-200 px-1 cursor-pointer" data-tip="Reload saved machines list" aria-label="Reload machines">&#8635;</button>
          </div>
          <div class="flex items-center gap-1.5 bg-slate-900/90 border border-slate-800 rounded-lg px-2 py-1" data-tip="CNC Bridge Mode: Network (WS/TCP/HTTP), USB Serial, or Auto">
            <span class="text-slate-500 font-mono text-[11px]">LINK</span>
            <select id="cnc-transport-select" onchange="onTransportModeChange(this.value)"
                    class="bg-transparent text-cyan-300 font-mono text-xs font-semibold focus:outline-none cursor-pointer">
              <option value="auto" class="bg-slate-950 text-slate-100">Auto (Network / USB)</option>
              <option value="ws" class="bg-slate-950 text-slate-100">WS Proxy (Wi-Fi)</option>
              <option value="usb" class="bg-slate-950 text-slate-100">USB Serial</option>
              <option value="tcp" class="bg-slate-950 text-slate-100">Raw TCP Socket</option>
              <option value="telnet" class="bg-slate-950 text-slate-100">HTTP / Telnet</option>
              <option value="http" class="bg-slate-950 text-slate-100">HTTP API (Moonraker)</option>
            </select>
          </div>
          <div id="cnc-ip-wrap" class="flex items-center gap-1.5 bg-slate-900/90 border border-slate-800 rounded-lg px-2.5 py-1" data-tip="Active Controller Host IP">
            <span class="text-slate-500 font-mono text-[11px]">IP</span>
            <input type="text" id="fluidnc-ip-input" value="{svg_escape(eff_ip)}" onchange="updateFluidNCIp(this.value)"
                   class="w-28 bg-transparent text-slate-100 font-mono text-xs focus:outline-none">
          </div>
          <div id="cnc-usb-controls" class="flex items-center gap-1.5 bg-slate-900/90 border border-cyan-500/30 rounded-lg px-2 py-1">
            <select id="cnc-usb-port-select" onchange="saveUIConfigPartial({{ cnc_serial_port: this.value }})" data-tip="CNC USB Serial Port (/dev/ttyUSB* or /dev/ttyACM*)"
                    class="bg-transparent text-slate-100 font-mono text-xs focus:outline-none max-w-[170px] cursor-pointer">
              <option value="auto" class="bg-slate-950">Auto CNC USB</option>
            </select>
            <select id="cnc-usb-baud-select" onchange="saveUIConfigPartial({{ cnc_baudrate: Number(this.value) }})" data-tip="USB Serial Baudrate"
                    class="bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 text-slate-200 font-mono text-[11px] cursor-pointer">
              <option value="115200" selected>115200</option>
              <option value="230400">230400</option>
              <option value="57600">57600</option>
              <option value="9600">9600</option>
            </select>
            <button type="button" onclick="scanCNCUsbPorts()" class="px-1.5 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[11px] cursor-pointer" data-tip="Rescan USB ports">Scan</button>
            <button type="button" id="btn-cnc-connect" data-connected="0" onclick="connectCNCBridge()" class="px-2 py-0.5 rounded bg-cyan-600 hover:bg-cyan-500 text-white font-semibold text-[11px] cursor-pointer" data-tip="Connect or Disconnect Python CNC Bridge">Connect</button>
          </div>
          <select id="fluidnc-target-select" data-tip="Target Storage" class="bg-slate-900/90 border border-slate-800 rounded-lg px-2.5 py-1.5 text-slate-200 font-mono text-xs focus:outline-none">
            <option value="sd" selected>SD (/upload)</option>
            <option value="flash">Flash (/files)</option>
          </select>
          <div class="relative">
            <input type="text" id="fluidnc-search-input" placeholder="Filter files..." oninput="filterFluidNCSearch(this.value)"
                   class="w-36 bg-slate-900/90 border border-slate-800 rounded-lg px-2.5 py-1.5 text-slate-100 font-mono text-xs focus:outline-none focus:border-blue-500">
          </div>
        </div>

        <button type="button" onclick="uploadAllSheetGCodeToFluidNC()" id="btn-batch-upload"
                class="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-xs flex items-center gap-1.5 shadow-sm transition cursor-pointer"
                data-tip="Upload all visible G-code files in sequence">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="20 6 9 17 4 12"/></svg>
          <span>Batch Upload</span>
          <span id="fluidnc-batch-sheet-lbl" class="font-mono text-[10px] opacity-80"></span>
        </button>
      </div>

      <!-- Active CNC Machine Config Summary Strip (populated dynamically from Machine Configuration) -->
      <div id="dispatch-machine-config-strip" class="mb-3.5 px-2.5 py-2 rounded-xl bg-slate-900/75 border border-slate-800/90 flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-300">
        <span class="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-amber-200 font-semibold">{svg_escape(eff_mname or eff_fw.upper())} ({svg_escape(eff_fw.upper())})</span>
        <span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700/80 text-cyan-300">Endpoint: {svg_escape(eff_endpoint)}</span>
        <span class="px-2 py-0.5 rounded bg-slate-900 border border-slate-700/80 text-slate-300">Bed {bed_x:.0f}×{bed_y:.0f}mm · Z-Switch X{z_switch_x:.1f} Y{z_switch_y:.1f}mm</span>
      </div>

      <!-- Collapsible Live Bridge Console & MDI -->
      <div id="cnc-console-panel" class="hidden mb-4 p-3 rounded-xl bg-slate-950/90 border border-teal-500/30 text-xs space-y-2">
        <div class="flex items-center justify-between border-b border-slate-800 pb-1.5">
          <span class="font-semibold text-teal-300 font-mono text-[11px]">Live CNC Bridge Console (WS Proxy / USB Serial SSE)</span>
          <div class="flex items-center gap-1.5">
            <button type="button" onclick="sendFluidNCRealtime('?')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 font-mono text-[11px] cursor-pointer">?</button>
            <button type="button" onclick="sendFluidNCRealtime('$I')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 font-mono text-[11px] cursor-pointer">$I</button>
            <button type="button" onclick="sendFluidNCRealtime('$$')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 font-mono text-[11px] cursor-pointer">$$</button>
            <button type="button" onclick="document.getElementById('cnc-console-log').innerHTML=''" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-400 text-[11px] cursor-pointer">Clear</button>
          </div>
        </div>
        <div id="cnc-console-log" class="font-mono text-[11px] h-32 overflow-y-auto bg-[#070a10] p-2 rounded-lg border border-slate-800/80 space-y-0.5"></div>
        <form onsubmit="sendConsoleMDI(event)" class="flex gap-2">
          <input type="text" id="cnc-mdi-input" placeholder="Send MDI / Grbl command (e.g. G0 X10 Y10 F600, $H, $X)..."
                 class="flex-1 bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1 font-mono text-xs text-slate-100 focus:outline-none focus:border-teal-500">
          <button type="submit" class="px-3 py-1 rounded-lg bg-teal-600 hover:bg-teal-500 text-white font-semibold cursor-pointer">Send</button>
        </form>
      </div>

      <!-- Batch Transfer Progress Strip -->
      <div id="fluidnc-batch-progress-wrap" class="hidden mb-3 p-2.5 bg-slate-900/90 border border-slate-800 rounded-xl space-y-1.5">
        <div class="flex items-center justify-between text-xs">
          <span id="fluidnc-batch-status-text" class="font-medium text-slate-200 flex items-center gap-2">Uploading...</span>
          <span id="fluidnc-batch-pct" class="font-mono text-emerald-400 font-semibold">0%</span>
        </div>
        <div class="w-full h-1.5 rounded-full bg-slate-950 overflow-hidden">
          <div id="fluidnc-batch-progress-bar" class="h-full bg-emerald-500 transition-all duration-200 rounded-full" style="width: 0%;"></div>
        </div>
      </div>

      <!-- Embedded Controller WebUI (Toggleable) -->
      <div id="fluidnc-embedded-panel" class="hidden mb-4 rounded-xl border border-indigo-500/40 overflow-hidden bg-slate-950">
        <div class="px-3 py-2 bg-slate-900 border-b border-slate-800 flex items-center justify-between text-xs">
          <span class="font-mono text-slate-200"><span id="fluidnc-embedded-title">{svg_escape(eff_fw.upper())} Controller</span> &mdash; <span id="fluidnc-embedded-ip-label">{svg_escape(eff_endpoint)}</span></span>
          <div class="flex items-center gap-1.5">
            <button type="button" onclick="reloadFluidNCFrame()" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[11px] cursor-pointer">Reload</button>
            <a id="fluidnc-frame-external-link" href="http://{svg_escape(eff_endpoint)}" target="_blank" rel="noopener noreferrer" class="px-2 py-1 rounded bg-blue-600/30 text-blue-300 text-[11px]">Tab</a>
            <button type="button" onclick="toggleFluidNCFrame()" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[11px] cursor-pointer">Close</button>
          </div>
        </div>
        <iframe id="fluidnc-iframe" src="about:blank" title="FluidNC WebUI" class="w-full h-[520px] border-0 bg-[#121620]"></iframe>
      </div>

      <!-- Live Stream Preview & Tracking View (auto-opens when streaming starts) -->
      <div id="dispatch-live-stream-panel" class="hidden mb-4 p-3.5 rounded-xl bg-[#070b14] border border-cyan-500/40 shadow-lg shadow-cyan-950/30 space-y-3 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-800/90">
          <div class="flex flex-wrap items-center gap-2 min-w-0">
            <span id="live-stream-badge" class="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 font-mono text-[11px] font-bold">
              <span class="w-2 h-2 rounded-full bg-cyan-400 animate-ping"></span>
              <span>STREAMING</span>
            </span>
            <strong id="live-stream-filename" class="font-mono text-slate-100 truncate max-w-xs sm:max-w-md">-</strong>
            <span id="live-stream-via" class="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 font-mono text-[10px] uppercase">-</span>
            <span id="live-stream-counter" class="font-mono text-cyan-300 font-semibold">0 / 0 (0%)</span>
            <span id="live-stream-elapsed" class="font-mono text-slate-400 text-[11px]">00:00</span>
          </div>
          <div class="flex flex-wrap items-center gap-1.5">
            <button type="button" onclick="sendFluidNCRealtime('!')" class="px-2 py-1 rounded-lg bg-amber-600/25 hover:bg-amber-600 text-amber-300 hover:text-white border border-amber-500/35 font-semibold cursor-pointer" data-tip="Feed Hold (!)">Pause</button>
            <button type="button" onclick="sendFluidNCRealtime('~')" class="px-2 py-1 rounded-lg bg-emerald-600/25 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-emerald-500/35 font-semibold cursor-pointer" data-tip="Cycle Start / Resume (~)">Resume</button>
            <button type="button" id="btn-live-mark-done" onclick="toggleLiveStreamDone()" class="hidden px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer inline-flex items-center gap-1 shadow-sm" data-tip="Check off this finished file in Dispatch">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>
              <span>Check File</span>
            </button>
            <button type="button" id="btn-live-stop" onclick="stopOngoingStream()" class="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-semibold cursor-pointer inline-flex items-center gap-1" data-tip="Stop ongoing G-code stream">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>
              <span>Stop Stream</span>
            </button>
            <button type="button" onclick="triggerVirtualEStop()" class="px-2.5 py-1 rounded-lg bg-red-600 hover:bg-red-500 text-white font-bold border border-red-400/50 cursor-pointer" data-tip="Immediate Emergency Stop (! + Ctrl-X + M5)">E-STOP</button>
            <button type="button" onclick="if (liveStreamState.jobFilename || liveStreamState.filename) openGCodeViewer(liveStreamState.jobFilename || liveStreamState.filename)" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer" data-tip="Open in Full 2D/3D Viewer">3D View</button>
            <button type="button" onclick="hideLiveStreamPanel()" class="px-2 py-1 rounded-lg bg-slate-900 hover:bg-slate-800 text-slate-400 hover:text-white border border-slate-800 cursor-pointer" data-tip="Dismiss Preview">&times;</button>
          </div>
        </div>

        <div class="space-y-1">
          <div class="flex items-center justify-between gap-2 text-[11px] font-mono">
            <span id="live-stream-message" class="text-slate-300 truncate">Ready</span>
            <span id="live-stream-cmd" class="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-cyan-300 truncate max-w-md">-</span>
          </div>
          <div class="w-full h-2 rounded-full bg-slate-900 overflow-hidden border border-slate-800">
            <div id="live-stream-progress-bar" class="h-full bg-gradient-to-r from-cyan-500 to-emerald-400 transition-all duration-200 rounded-full" style="width: 0%;"></div>
          </div>
        </div>

        <div class="grid grid-cols-1 lg:grid-cols-12 gap-3 items-stretch">
          <div class="lg:col-span-8 bg-[#05070d] rounded-xl border border-slate-800/90 p-2 flex flex-col">
            <div class="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono text-slate-400 px-1 pb-1.5">
              <span>Live Toolpath Preview &amp; CNC Tracking</span>
              <div class="flex flex-wrap items-center gap-1.5">
                <div class="inline-flex items-center rounded border border-slate-700 bg-slate-900/90 overflow-hidden">
                  <button type="button" onclick="zoomLivePreview(0.75)" class="px-1.5 py-0.5 hover:bg-slate-800 text-slate-200 cursor-pointer" data-tip="Zoom Out">−</button>
                  <span id="live-preview-zoom-lbl" class="px-1.5 py-0.5 text-cyan-300 border-x border-slate-700 min-w-[38px] text-center">1.0x</span>
                  <button type="button" onclick="zoomLivePreview(1.35)" class="px-1.5 py-0.5 hover:bg-slate-800 text-slate-200 cursor-pointer" data-tip="Zoom In">+</button>
                </div>
                <button type="button" onclick="zoomLivePreviewToPath()" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 cursor-pointer" data-tip="Zoom directly to active G-code bounds">Path</button>
                <button type="button" onclick="resetLivePreviewZoom()" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 cursor-pointer" data-tip="Reset view to full CNC bed">Fit</button>
                <button type="button" id="btn-live-follow" onclick="toggleLivePreviewFollow()" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-400 hover:text-slate-100 border border-slate-700 cursor-pointer" data-tip="Auto-center camera on live CNC head">Follow</button>
                <span class="hidden sm:inline-flex items-center gap-2 ml-1">
                  <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-emerald-400"></span>Done</span>
                  <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-cyan-400"></span>Cur</span>
                  <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-fuchsia-400"></span>Head</span>
                </span>
              </div>
            </div>
            <div class="relative">
              <canvas id="dispatch-live-canvas" class="w-full h-[280px] sm:h-[310px] rounded-lg bg-[#04060b] cursor-grab"></canvas>
              <span id="live-preview-cursor-mm" class="pointer-events-none absolute bottom-1.5 right-2 px-1.5 py-0.5 rounded bg-slate-950/80 border border-slate-800/80 font-mono text-[10px] text-slate-400">Wheel: Zoom · Drag: Pan</span>
            </div>
          </div>

          <div class="lg:col-span-4 flex flex-col gap-2">
            <div class="grid grid-cols-2 gap-2 font-mono text-[11px]">
              <div class="p-2 rounded-lg bg-slate-900/90 border border-slate-800">
                <span class="block text-[9px] uppercase text-slate-400">Work Pos (WPos)</span>
                <strong id="live-pos-wpos" class="text-cyan-300">X:-- Y:-- Z:--</strong>
              </div>
              <div class="p-2 rounded-lg bg-slate-900/90 border border-slate-800">
                <span class="block text-[9px] uppercase text-slate-400">Machine (MPos)</span>
                <strong id="live-pos-mpos" class="text-slate-200">X:-- Y:-- Z:--</strong>
              </div>
            </div>
            <div class="flex-1 p-2 rounded-lg bg-slate-950 border border-slate-800/90 flex flex-col">
              <div class="text-[10px] font-mono uppercase text-slate-400 pb-1 mb-1 border-b border-slate-800/80 flex justify-between">
                <span>Execution Window</span>
                <span id="live-stream-pct" class="text-emerald-400 font-bold">0%</span>
              </div>
              <div id="live-stream-lines" class="font-mono text-[11px] space-y-0.5 overflow-hidden flex-1"></div>
            </div>
          </div>
        </div>
      </div>

      <!-- Sheet & Step Filter Row -->
      <div class="flex flex-wrap items-center justify-between pb-3 mb-3 border-b border-slate-800/80 gap-2 text-xs">
        <div class="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="Sheet Filter">
          {"".join([f'<button type="button" onclick="setFluidNCDispatcherSheet(\'{i+1}\')" id="btn-sheet-{i+1}" class="fnc-sheet-btn {"active bg-blue-600 text-white" if i==0 else "bg-slate-800/90 text-slate-300 border border-slate-700/70"} px-2.5 py-1 rounded-lg font-medium transition cursor-pointer">S{i+1:02d}</button>' for i in range(len(sheets))])}
          <button type="button" onclick="setFluidNCDispatcherSheet('ALL')" id="btn-sheet-ALL" class="fnc-sheet-btn px-2.5 py-1 rounded-lg font-medium transition cursor-pointer bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70">All</button>
        </div>

        <div class="flex flex-wrap items-center gap-1 text-[11px]">
          <button type="button" onclick="setFluidNCDispatcherCat('ALL')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-800 text-blue-300 border border-blue-500/30 cursor-pointer">All</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step0')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Guides</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step1')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Drills</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step3')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Top Cu</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step4')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Bot Cu</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step5')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Mask</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step6')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Silk</button>
          <button type="button" onclick="setFluidNCDispatcherCat('Step7')" class="fnc-cat-btn px-2 py-1 rounded bg-slate-900 text-slate-400 hover:text-white cursor-pointer">Cut</button>
        </div>
      </div>

      <!-- Quick Macros & Custom Routines Bar (toggled by ui_config.json show_macros_in_dispatch) -->
      <div id="dispatch-macros-bar" class="mb-3 p-2.5 rounded-xl bg-slate-900/70 border border-slate-800/80 flex flex-col gap-2 text-xs">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-[11px] font-semibold text-slate-400 uppercase tracking-wider shrink-0 w-16">Macros</span>
          <div id="dispatch-macros-list" class="flex flex-wrap items-center gap-1.5"></div>
        </div>
        <div class="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-slate-800/70">
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-[11px] font-semibold text-cyan-400/90 uppercase tracking-wider shrink-0 w-16">Routines</span>
            <div id="dispatch-routines-list" class="flex flex-wrap items-center gap-1.5"></div>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <button type="button" onclick="loadDispatchRoutines()" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] cursor-pointer" data-tip="Refresh custom routines list">Sync</button>
            <button type="button" onclick="openQuickRoutineModal()" class="px-2 py-0.5 rounded bg-cyan-600/25 hover:bg-cyan-600 text-cyan-200 hover:text-white border border-cyan-500/40 text-[11px] font-semibold cursor-pointer">+ New Routine</button>
          </div>
        </div>
      </div>

      <div id="fluidnc-dispatcher-table" class="space-y-1.5"></div>
    </section>

    <!-- TAB 2: GERBER STEP-BY-STEP -->
    <section id="section-gerber" class="dash-section glass-panel p-4 sm:p-5 rounded-2xl border border-slate-800/90" style="display:none;">
      <div class="flex flex-wrap items-center justify-between pb-3 mb-4 border-b border-slate-800/80 gap-3">
        <h2 class="text-base font-semibold text-slate-100">Gerber Layers</h2>
        <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="Select PCB Project">
          {"".join([f'''
          <button type="button" onclick="selectCircuitProject('{p.pcb_id}')" id="proj-btn-{p.pcb_id}" aria-pressed="{'true' if idx==0 else 'false'}"
                  class="proj-btn px-3 py-1 text-xs font-semibold rounded-lg transition cursor-pointer {'bg-blue-600 text-white' if idx==0 else 'bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70'}">
            {svg_escape(p.project_name)} ({svg_escape(p.pcb_id)})
          </button>
          ''' for idx, p in enumerate(unique_projects)])}
        </div>
      </div>

      <div class="grid grid-cols-2 sm:grid-cols-5 lg:grid-cols-10 gap-1.5 mb-4" role="tablist" aria-label="Gerber Steps">
        <button type="button" onclick="selectCircuitStep('Composite_Stackup')" id="step-btn-Composite_Stackup" aria-pressed="true" class="step-btn active p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">All</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step1_Drills')" id="step-btn-Step1_Drills" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">1. Drills</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step2_Vias')" id="step-btn-Step2_Vias" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">2. Vias</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step3_Top_Copper')" id="step-btn-Step3_Top_Copper" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">3. Top Cu</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step4_Bottom_Copper')" id="step-btn-Step4_Bottom_Copper" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">4. Bot Cu</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step5_Solder_Mask_Front')" id="step-btn-Step5_Solder_Mask_Front" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">5. Top Mask</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step5_Solder_Mask_Back')" id="step-btn-Step5_Solder_Mask_Back" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">6. Bot Mask</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step6_Silkscreen_Front')" id="step-btn-Step6_Silkscreen_Front" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">7. Top Silk</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step6_Silkscreen_Back')" id="step-btn-Step6_Silkscreen_Back" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">8. Bot Silk</span>
        </button>
        <button type="button" onclick="selectCircuitStep('Step7_Cutout_SnapTab')" id="step-btn-Step7_Cutout_SnapTab" aria-pressed="false" class="step-btn p-2 rounded-lg border border-slate-800 bg-[#0b101b] text-center text-xs transition cursor-pointer">
          <span class="block font-semibold">9. Cut</span>
        </button>
      </div>

      <div class="flex flex-wrap items-center justify-end gap-2 mb-4">
        <div id="circuit-mirror-wrap" class="inline-flex items-center gap-2 ml-auto">
          <button type="button" onclick="toggleCircuitMirror()" id="circuit-mirror-btn" aria-pressed="false" class="px-3 py-1.5 text-xs font-semibold rounded-lg bg-slate-800/90 hover:bg-slate-700 text-slate-300 border border-slate-700 cursor-pointer transition">
            Mirror: Off
          </button>
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div class="lg:col-span-8 blueprint-stage p-4 rounded-xl border border-slate-800/90 flex justify-center items-center svg-container min-h-[380px]">
          <img id="circuit-svg-img" src="{img_prefix}Circuit_{first_proj_id}_Composite_Stackup.svg" alt="Circuit Gerber Step Preview" class="max-h-[520px] object-contain">
          <div id="circuit-vias-spec-card" style="display: none;" class="w-full max-w-md bg-[#0b101b] border border-cyan-500/40 rounded-xl p-5 flex-col gap-3 text-left">
            <h3 class="text-sm font-bold text-slate-100">Step 2: Chemical Via Plating</h3>
            <div class="grid grid-cols-2 gap-2 text-xs font-mono">
              <div class="bg-[#0f1625] p-2.5 rounded-lg border border-slate-800"><span class="text-slate-400 block text-[10px]">PROJECT</span><strong id="via-spec-project" class="text-amber-300">-</strong></div>
              <div class="bg-[#0f1625] p-2.5 rounded-lg border border-slate-800"><span class="text-slate-400 block text-[10px]">VIAS</span><strong id="via-spec-count" class="text-cyan-300">-</strong></div>
              <div class="bg-[#0f1625] p-2.5 rounded-lg border border-slate-800"><span class="text-slate-400 block text-[10px]">CU BARREL</span><strong class="text-emerald-300">25 &mu;m</strong></div>
              <div class="bg-[#0f1625] p-2.5 rounded-lg border border-slate-800"><span class="text-slate-400 block text-[10px]">BATH</span><strong class="text-slate-200">1.5 A/dm&sup2; &times; 45m</strong></div>
            </div>
          </div>
        </div>

        <div class="lg:col-span-4 bg-[#0b101b] p-4 rounded-xl border border-slate-800 flex flex-col justify-between gap-4">
          <div>
            <h3 id="card-step-title" class="font-semibold text-sm text-slate-100 mb-3">Composite Stackup</h3>
            <div class="space-y-1.5 mb-4 text-xs font-mono">
              <div class="flex justify-between py-1 border-b border-slate-800/70"><span class="text-slate-400">Tool</span><span id="card-tool" class="text-slate-100 text-right">-</span></div>
              <div class="flex justify-between py-1 border-b border-slate-800/70"><span class="text-slate-400">Depth</span><span id="card-depth" class="text-amber-300">-</span></div>
              <div class="flex justify-between py-1 border-b border-slate-800/70"><span class="text-slate-400">Feed</span><span id="card-feed" class="text-sky-400">-</span></div>
              <div class="flex justify-between py-1 border-b border-slate-800/70"><span class="text-slate-400">RPM</span><span id="card-rpm" class="text-emerald-400">-</span></div>
            </div>

            <div id="card-drill-breakdown" class="mb-4">
              <div class="flex items-center justify-between text-[11px] text-slate-400 mb-1.5">
                <span>Drills</span>
                <span id="card-drill-total" class="font-mono text-sky-400"></span>
              </div>
              <div id="card-drill-chips" class="flex flex-wrap gap-1.5"></div>
            </div>

            <p id="card-instructions" class="text-xs text-slate-300 leading-relaxed bg-[#0f1523] p-2.5 rounded-lg border border-slate-800/80"></p>
          </div>
        </div>
      </div>
    </section>

    <!-- TAB 3: UNITS -->
    <section id="section-units" class="dash-section glass-panel p-4 sm:p-5 rounded-2xl border border-slate-800/90" style="display:none;">
      <div class="flex flex-wrap items-center justify-between pb-3 mb-4 border-b border-slate-800/80 gap-3">
        <div class="flex items-center gap-2">
          <h2 class="text-base font-semibold text-slate-100">Units</h2>
          <span class="text-[11px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/30 px-2 py-0.5 rounded">{total_units}</span>
        </div>

        <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="Unit Batch Filter">
          <button type="button" onclick="filterUnitSubmenu('ALL')" id="unit-filter-ALL" aria-pressed="true" class="unit-filter-btn px-3 py-1 text-xs font-semibold rounded-lg bg-blue-600 text-white cursor-pointer transition">All</button>
          {"".join([f'''
          <button type="button" onclick="filterUnitSubmenu('{p.pcb_id}')" id="unit-filter-{p.pcb_id}" aria-pressed="false" class="unit-filter-btn px-3 py-1 text-xs font-semibold rounded-lg bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70 cursor-pointer transition">
            {svg_escape(p.pcb_id)} ({p.quantity})
          </button>
          ''' for p in unique_projects])}
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        <aside class="lg:col-span-4 bg-[#0b101b] rounded-xl border border-slate-800 p-3 flex flex-col">
          <div class="flex items-center justify-between px-1 pb-2 mb-2 border-b border-slate-800/80">
            <span class="text-xs font-semibold text-slate-300">Instances</span>
            <span id="unit-submenu-count" class="text-[11px] font-mono text-slate-400"></span>
          </div>
          <div id="unit-submenu-list" class="space-y-1.5"></div>
        </aside>

        <div class="lg:col-span-8 lg:sticky lg:top-4 bg-[#0b101b] rounded-xl border border-slate-800 p-4 flex flex-col justify-between">
          <div class="flex flex-wrap items-center justify-between gap-2 pb-3 mb-3 border-b border-slate-800/80">
            <div class="flex flex-wrap items-center gap-2">
              <span id="unit-stage-pcb" class="px-2 py-0.5 text-xs font-mono font-bold rounded bg-amber-500/20 text-amber-300">-</span>
              <h3 id="unit-stage-title" class="text-sm font-bold font-mono text-slate-100">-</h3>
              <span id="unit-stage-project" class="text-xs text-slate-400">-</span>
              <span id="unit-stage-side" class="px-2 py-0.5 text-[11px] font-mono rounded border">-</span>
              <span id="unit-stage-half" class="px-2 py-0.5 text-[11px] font-mono rounded border">-</span>
            </div>
            <div class="flex flex-wrap items-center gap-1.5">
              <div class="inline-flex rounded-lg bg-[#0a0e17] p-1 border border-slate-800">
                <button type="button" onclick="setUnitSide('front')" id="unit-side-front" aria-pressed="true" class="unit-side-btn px-2.5 py-1 text-xs font-semibold rounded-md bg-blue-600 text-white cursor-pointer">Front</button>
                <button type="button" onclick="setUnitSide('back')" id="unit-side-back" aria-pressed="false" class="unit-side-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">Back</button>
              </div>
              <button type="button" onclick="toggleUnitMirror()" id="unit-mirror-btn" aria-pressed="false" class="px-2.5 py-1.5 text-xs font-semibold rounded-lg bg-slate-800 text-slate-300 border border-slate-700 cursor-pointer">Mirror: Off</button>
              <span id="unit-stage-pos" class="text-xs font-mono text-slate-400 px-1">-</span>
              <button type="button" onclick="stepUnit(-1)" class="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer" data-tip="Previous Unit" aria-label="Previous Unit">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="15 18 9 12 15 6"/></svg>
              </button>
              <button type="button" onclick="stepUnit(1)" class="p-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white cursor-pointer" data-tip="Next Unit" aria-label="Next Unit">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
              </button>
            </div>
          </div>

          <div class="blueprint-stage rounded-xl border border-slate-800/90 p-4 flex justify-center items-center min-h-[340px]">
            <img id="unit-stage-img" src="{img_prefix}Unit_{all_units[0].unit_id if all_units else ''}_FrontSide.svg" alt="Single Manufactured Unit Preview" class="max-h-[420px] w-auto object-contain rounded">
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5 mt-4 text-xs">
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Size</span><strong id="unit-spec-size" class="font-mono text-slate-100">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Sheet / Half</span><strong id="unit-spec-sheet" class="font-mono text-slate-100">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Rotation</span><strong id="unit-spec-rot" class="font-mono text-sky-400">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Origin</span><strong id="unit-spec-origin" class="font-mono text-slate-200">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80 col-span-2"><span class="text-slate-400 block text-[10px] uppercase">Tag</span><strong id="unit-spec-tag" class="font-mono text-amber-300">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Tabs</span><strong id="unit-spec-seam" class="font-mono text-emerald-400">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Drills</span><strong id="unit-spec-drills" class="font-mono text-cyan-400">-</strong></div>
          </div>
        </div>
      </div>
    </section>

    <!-- TAB 4: SHEETS -->
    <section id="section-sheets" class="dash-section glass-panel p-4 sm:p-5 rounded-2xl border border-slate-800/90" style="display:none;">
      <div class="flex flex-wrap items-center justify-between pb-3 mb-4 border-b border-slate-800/80 gap-3">
        <div class="flex items-center gap-2">
          <h2 class="text-base font-semibold text-slate-100">A4 Sheets</h2>
          <span class="text-[11px] font-mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 px-2 py-0.5 rounded">{sheet_w:.0f}&times;{sheet_h:.0f}mm</span>
        </div>

        <div class="inline-flex items-center gap-1 rounded-lg bg-[#0a0e17] p-1 border border-slate-800">
          <button type="button" onclick="setSheetZoom('fit')" id="sheet-zoom-fit" aria-pressed="true" class="sheet-zoom-btn px-2.5 py-1 text-xs font-semibold rounded-md bg-blue-600 text-white cursor-pointer">Fit</button>
          <button type="button" onclick="setSheetZoom('full')" id="sheet-zoom-full" aria-pressed="false" class="sheet-zoom-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">100%</button>
          <button type="button" onclick="setSheetZoom('zoom')" id="sheet-zoom-zoom" aria-pressed="false" class="sheet-zoom-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">145%</button>
        </div>
      </div>

      <div class="flex flex-wrap gap-2 mb-4" role="tablist">
        {"".join(sheet_tabs_html)}
      </div>

      {"".join(sheet_panels_html)}

      <div class="mt-4 pt-3 border-t border-slate-800/80 flex flex-wrap gap-4 text-[11px] text-slate-400">
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded bg-emerald-950 border border-emerald-500"></span>PCB</span>
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded bg-amber-500/40 border border-amber-500"></span>5mm Tag</span>
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-red-500/40 border border-red-400"></span>Clamp Keep-Out</span>
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-teal-500/40 border border-fuchsia-400"></span>4-Pt Clamp Pins</span>
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-orange-500 border border-orange-200"></span>Edge-Cut Drills</span>
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded bg-emerald-500/60 border border-emerald-400"></span>Tabs</span>
        <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded bg-sky-500/30 border border-sky-400"></span>Guides</span>
      </div>
    </section>

    <!-- TAB 5: CNC BED -->
    <section id="section-cncbed" class="dash-section glass-panel p-4 sm:p-5 rounded-2xl border border-slate-800/90" style="display:none;">
      <div class="flex flex-wrap items-center justify-between pb-3 mb-4 border-b border-slate-800/80 gap-3">
        <h2 class="text-base font-semibold text-slate-100">CNC Bed Operations</h2>
        <div class="flex items-center gap-1.5">
          {"".join([f'''
          <button type="button" onclick="selectBedSheet({i + 1})" id="bed-sheet-{i + 1}" aria-pressed="{'true' if i==0 else 'false'}"
                  class="bed-sheet-btn px-2.5 py-1 text-xs font-semibold rounded-lg cursor-pointer transition {'bg-blue-600 text-white' if i==0 else 'bg-slate-800/90 text-slate-300'}">
            S{i + 1:02d}
          </button>
          ''' for i in range(len(sheets))])}
        </div>
      </div>

      <div class="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div class="flex flex-wrap items-center gap-2">
          <div class="inline-flex rounded-lg bg-[#0a0e17] p-1 border border-slate-800">
            <button type="button" onclick="setBedSideFilter('ALL')" id="bed-side-ALL" aria-pressed="true" class="bed-side-btn px-2.5 py-1 text-xs font-semibold rounded-md bg-blue-600 text-white cursor-pointer">All</button>
            <button type="button" onclick="setBedSideFilter('top')" id="bed-side-top" aria-pressed="false" class="bed-side-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">Front</button>
            <button type="button" onclick="setBedSideFilter('bottom')" id="bed-side-bottom" aria-pressed="false" class="bed-side-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">Back (Flip)</button>
          </div>
          <div class="inline-flex rounded-lg bg-[#0a0e17] p-1 border border-slate-800">
            <button type="button" onclick="setBedHalfFilter('ALL')" id="bed-half-ALL" aria-pressed="true" class="bed-half-btn px-2.5 py-1 text-xs font-semibold rounded-md bg-emerald-600 text-white cursor-pointer">All Halves</button>
            <button type="button" onclick="setBedHalfFilter('front')" id="bed-half-front" aria-pressed="false" class="bed-half-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">Front Half</button>
            <button type="button" onclick="setBedHalfFilter('back')" id="bed-half-back" aria-pressed="false" class="bed-half-btn px-2.5 py-1 text-xs font-semibold rounded-md text-slate-400 hover:text-white cursor-pointer">Back Half</button>
          </div>
        </div>

        <div class="flex items-center gap-1.5">
          <span id="bed-op-counter" class="text-xs font-mono text-slate-400 px-1">-</span>
          <button type="button" onclick="stepBedOp(-1)" class="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer" data-tip="Previous Op" aria-label="Previous Operation">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="15 18 9 12 15 6"/></svg>
          </button>
          <button type="button" onclick="stepBedOp(1)" class="p-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white cursor-pointer" data-tip="Next Op" aria-label="Next Operation">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
          </button>
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        <aside class="lg:col-span-4 bg-[#0b101b] rounded-xl border border-slate-800 p-3 flex flex-col">
          <div class="flex items-center justify-between px-1 pb-2 mb-2 border-b border-slate-800/80">
            <span class="text-xs font-semibold text-slate-300">Timeline</span>
            <span id="bed-ops-count" class="text-[11px] font-mono text-slate-400"></span>
          </div>
          <div id="bed-ops-submenu" class="space-y-1.5"></div>
        </aside>

        <div class="lg:col-span-8 lg:sticky lg:top-4 bg-[#0b101b] rounded-xl border border-slate-800 p-4 flex flex-col justify-between gap-4">
          <div class="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-800/80">
            <div>
              <h3 id="bed-op-title" class="text-sm font-bold text-slate-100">-</h3>
              <p id="bed-op-action" class="text-xs font-mono text-amber-300 mt-0.5">-</p>
            </div>
            <span id="bed-mirror-pill" class="px-2 py-0.5 text-[11px] font-mono rounded">-</span>
          </div>

          <div class="blueprint-stage rounded-xl border border-slate-800/90 p-3 flex justify-center items-center min-h-[360px]">
            <img id="bed-op-img" src="" alt="CNC Bed Operation Toolpath View" class="max-h-[500px] w-full object-contain rounded">
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Tool</span><strong id="bed-spec-tool" class="font-mono text-slate-100">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Cut</span><strong id="bed-spec-depth" class="font-mono text-amber-300">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Y-Shift</span><strong id="bed-spec-yshift" class="font-mono text-emerald-400">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Bounds</span><strong id="bed-spec-bounds" class="font-mono text-sky-400">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80"><span class="text-slate-400 block text-[10px] uppercase">Load</span><strong id="bed-spec-stats" class="font-mono text-slate-200">-</strong></div>
            <div class="bg-[#0f1523] p-2 rounded-lg border border-slate-800/80 flex items-center justify-between gap-2">
              <div class="overflow-hidden">
                <span class="text-slate-400 block text-[10px] uppercase">File</span>
                <strong id="bed-spec-gcode" class="font-mono text-slate-200 truncate block">-</strong>
              </div>
              <button type="button" onclick="sendExistingGCode(document.getElementById('bed-spec-gcode').innerText)"
                      data-tip="Upload to FluidNC" aria-label="Upload to FluidNC"
                      class="p-1.5 rounded-md bg-blue-600 hover:bg-blue-500 text-white shrink-0 cursor-pointer transition">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- TAB 6: CHECKLIST -->
    <section id="section-checklist" class="dash-section glass-panel p-4 sm:p-5 rounded-2xl border border-slate-800/90" style="display:none;">
      <div class="flex flex-wrap items-center justify-between pb-3 mb-4 border-b border-slate-800/80 gap-3">
        <div class="flex items-center gap-3">
          <h2 class="text-base font-semibold text-slate-100">Setup Checklist</h2>
          <span id="chk-progress-text" class="text-xs text-sky-400 font-mono font-semibold">0 / {len(chk_items)} (0%)</span>
        </div>
        <button type="button" onclick="resetChecklist()" class="px-2.5 py-1 text-xs font-medium rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 cursor-pointer transition" data-tip="Clear all ticks">
          Reset
        </button>
      </div>

      <div class="flex flex-wrap gap-1.5 mb-3" role="group">
        {"".join([f'''
        <button type="button" data-cat="{svg_escape(c)}" onclick="filterChecklistCat('{svg_escape(c)}')" aria-pressed="{'true' if idx==0 else 'false'}"
                class="chk-cat-btn px-2.5 py-1 text-xs font-medium rounded-lg cursor-pointer transition {'bg-blue-600 text-white' if idx==0 else 'bg-slate-800/90 text-slate-300 hover:text-white border border-slate-700/70'}">
          {'All' if c == 'ALL' else svg_escape(c)}
        </button>
        ''' for idx, c in enumerate(chk_categories)])}
      </div>

      <div class="w-full bg-slate-800/90 h-1.5 rounded-full overflow-hidden mb-4">
        <div id="chk-progress-bar" class="bg-gradient-to-r from-blue-500 to-emerald-400 h-full rounded-full transition-all duration-300" style="width: 0%"></div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5">
        {"".join(chk_rows_html)}
      </div>
    </section>

    <!-- TAB 7: CUSTOM MACROS, JOG, UI CONFIG & BED HEIGHT MAP -->
    <section id="section-macros" class="dash-section space-y-4" style="display:none;">
      <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <!-- BOX 1: FluidNC FigUI Jog Pad + Live Tool on Bed -->
        <div class="lg:col-span-4 glass-panel p-4 rounded-2xl border border-slate-800/90 flex flex-col gap-3">
          <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
            <div class="flex items-center gap-2">
              <h2 class="text-sm font-semibold text-slate-100">Navigation &amp; Jog</h2>
              <span class="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800/90 text-cyan-300 border border-slate-700">FigUI</span>
            </div>
            <div class="inline-flex rounded-lg border border-slate-700 overflow-hidden bg-slate-950/80">
              <button type="button" id="fig-mode-step" onclick="setFigJogMode('step')">Step</button>
              <button type="button" id="fig-mode-continuous" onclick="setFigJogMode('continuous')" class="border-l border-slate-700">Continuous</button>
              <button type="button" id="fig-mode-compact" onclick="setFigJogMode('compact')" class="border-l border-slate-700">Compact</button>
            </div>
          </div>

          <!-- FigUI JogRose (Concentric SVG Rings / Continuous Wedges) + Mainsail Corner Homing + Z AxisBar -->
          <div id="fig-jog-rose-wrap" class="relative flex flex-col gap-1.5" oncontextmenu="return false">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5">
                <button type="button" id="fig-fine-btn" onclick="toggleFigFineJog()" class="h-6 px-2 rounded border border-slate-700 text-[11px] font-mono" data-tip="Fine jog: swap 0.1 mm ring/bar for 0.01 mm">0.01 Fine</button>
                <button type="button" id="fig-kbd-btn" onclick="toggleFigKeyboardJog()" style="display:none;" class="h-6 px-2 rounded border border-slate-700 text-[11px] font-mono" data-tip="Enable keyboard jogging (Arrows XY, +/- Z)">Kbd</button>
              </div>
              <span class="text-[10px] font-mono text-slate-400">Mainsail Homing Corners (X / Y / Z / ALL)</span>
            </div>
            <div class="relative flex items-center justify-center gap-2.5 py-0.5">
              <svg id="fig-jog-rose" viewBox="-108 -108 216 216" style="touch-action:none;" class="w-full max-w-[248px] select-none"></svg>
              <svg id="fig-jog-z-bar" viewBox="0 0 44 220" style="touch-action:none;" class="w-[46px] h-[230px] select-none shrink-0"></svg>
            </div>
            <div id="fig-jog-mode-hint" class="text-[10px] text-center font-mono text-slate-400">Step mode · Click concentric ring sector to jog</div>
          </div>

          <!-- Compact Grid Fallback (FigUI Compact + Mainsail 2x2 Homing Block) -->
          <div id="fig-jog-compact-wrap" style="display:none;" class="space-y-2">
            <div class="flex items-center justify-between gap-1">
              <span class="text-[10px] font-mono text-slate-400">Step (mm):</span>
              <div class="flex items-center gap-1">
                <button type="button" onclick="setJogStep(0.1)" data-step="0.1" class="jog-step-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 font-mono text-[11px] cursor-pointer">0.1</button>
                <button type="button" onclick="setJogStep(1)" data-step="1" class="jog-step-btn px-1.5 py-0.5 rounded bg-blue-600 text-white font-mono text-[11px] font-semibold cursor-pointer">1</button>
                <button type="button" onclick="setJogStep(5)" data-step="5" class="jog-step-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 font-mono text-[11px] cursor-pointer">5</button>
                <button type="button" onclick="setJogStep(10)" data-step="10" class="jog-step-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 font-mono text-[11px] cursor-pointer">10</button>
                <button type="button" onclick="setJogStep(50)" data-step="50" class="jog-step-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 font-mono text-[11px] cursor-pointer">50</button>
              </div>
            </div>
            <div class="grid grid-cols-4 gap-1.5 text-xs font-mono">
              <button type="button" onclick="sendJogDiag(-1, 1)" class="p-2 rounded-lg bg-slate-900 hover:bg-blue-600 text-slate-300 hover:text-white border border-slate-800 cursor-pointer" data-tip="Jog X- Y+">&#8598;</button>
              <button type="button" onclick="sendJog('Y', 1)" class="p-2 rounded-lg bg-slate-800 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-slate-700 font-semibold cursor-pointer" data-tip="Jog Y+">Y+</button>
              <button type="button" onclick="sendJogDiag(1, 1)" class="p-2 rounded-lg bg-slate-900 hover:bg-blue-600 text-slate-300 hover:text-white border border-slate-800 cursor-pointer" data-tip="Jog X+ Y+">&#8599;</button>
              <button type="button" onclick="sendJog('Z', 1)" class="p-2 rounded-lg bg-cyan-950/50 hover:bg-cyan-600 text-cyan-300 hover:text-white border border-cyan-500/30 font-semibold cursor-pointer" data-tip="Jog Z+">Z+</button>

              <button type="button" onclick="sendJog('X', -1)" class="p-2 rounded-lg bg-slate-800 hover:bg-red-600 text-red-300 hover:text-white border border-slate-700 font-semibold cursor-pointer" data-tip="Jog X-">X-</button>
              <button type="button" onclick="goToWorkZero('XY')" class="p-2 rounded-lg bg-slate-800 hover:bg-amber-600/30 text-amber-300 border border-slate-700 cursor-pointer" data-tip="Go to Work X0 Y0">XY0</button>
              <button type="button" onclick="sendJog('X', 1)" class="p-2 rounded-lg bg-slate-800 hover:bg-red-600 text-red-300 hover:text-white border border-slate-700 font-semibold cursor-pointer" data-tip="Jog X+">X+</button>
              <button type="button" onclick="stopMovementNow()" class="p-2 rounded-lg bg-red-600/25 hover:bg-red-600 text-red-200 hover:text-white border border-red-500/50 font-semibold cursor-pointer" data-tip="Stop Movement (Jog Cancel 0x85 / Feed Hold ! — Not E-Stop)">Stop</button>

              <button type="button" onclick="sendJogDiag(-1, -1)" class="p-2 rounded-lg bg-slate-900 hover:bg-blue-600 text-slate-300 hover:text-white border border-slate-800 cursor-pointer" data-tip="Jog X- Y-">&#8601;</button>
              <button type="button" onclick="sendJog('Y', -1)" class="p-2 rounded-lg bg-slate-800 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-slate-700 font-semibold cursor-pointer" data-tip="Jog Y-">Y-</button>
              <button type="button" onclick="sendJogDiag(1, -1)" class="p-2 rounded-lg bg-slate-900 hover:bg-blue-600 text-slate-300 hover:text-white border border-slate-800 cursor-pointer" data-tip="Jog X+ Y-">&#8600;</button>
              <button type="button" onclick="sendJog('Z', -1)" class="p-2 rounded-lg bg-cyan-950/50 hover:bg-cyan-600 text-cyan-300 hover:text-white border border-cyan-500/30 font-semibold cursor-pointer" data-tip="Jog Z-">Z-</button>
            </div>
            <!-- Mainsail-style 2x2 Homing Block -->
            <div id="fig-compact-home-block" class="grid grid-cols-2 gap-1 rounded-lg overflow-hidden border border-slate-700 text-[11px] font-mono">
              <button type="button" onclick="sendFluidNCRealtime('$H')" class="py-1.5 px-2 bg-sky-700/80 hover:bg-sky-600 text-white font-semibold flex items-center justify-center gap-1 cursor-pointer" data-tip="Home All ($H)">&#8962; ALL</button>
              <button type="button" onclick="sendFluidNCRealtime('$HZ')" class="py-1.5 px-2 bg-slate-800 hover:bg-sky-700 text-sky-300 hover:text-white font-semibold flex items-center justify-center gap-1 cursor-pointer" data-tip="Home Z ($HZ)">&#8962; Z</button>
              <button type="button" onclick="sendFluidNCRealtime('$HX')" class="py-1.5 px-2 bg-slate-800 hover:bg-red-700 text-red-300 hover:text-white font-semibold flex items-center justify-center gap-1 cursor-pointer" data-tip="Home X ($HX)">&#8962; X</button>
              <button type="button" onclick="sendFluidNCRealtime('$HY')" class="py-1.5 px-2 bg-slate-800 hover:bg-emerald-700 text-emerald-300 hover:text-white font-semibold flex items-center justify-center gap-1 cursor-pointer" data-tip="Home Y ($HY)">&#8962; Y</button>
            </div>
          </div>

          <!-- FigUI Separate XY & Z Feedrates + Dedicated Movement Stop Button (Not E-Stop) -->
          <div class="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono">
            <div class="flex items-center gap-2">
              <label class="flex items-center gap-1.5 text-slate-300">
                <span class="text-slate-400">XY</span>
                <select id="fig-xy-feed" onchange="setFigJogFeed('xy', this.value)" class="bg-slate-950 border border-slate-800 rounded px-1.5 py-1 text-slate-200 font-mono text-[11px]">
                  <option value="50">50</option>
                  <option value="100">100</option>
                  <option value="200">200</option>
                  <option value="500">500</option>
                  <option value="1000" selected>1000</option>
                  <option value="2000">2000</option>
                  <option value="3000">3000</option>
                </select>
              </label>
              <label class="flex items-center gap-1.5 text-slate-300">
                <span class="text-slate-400">Z</span>
                <select id="fig-z-feed" onchange="setFigJogFeed('z', this.value)" class="bg-slate-950 border border-slate-800 rounded px-1.5 py-1 text-slate-200 font-mono text-[11px]">
                  <option value="50">50</option>
                  <option value="100">100</option>
                  <option value="200" selected>200</option>
                  <option value="400">400</option>
                  <option value="800">800</option>
                </select>
              </label>
              <span class="text-[10px] text-slate-500">mm/min</span>
            </div>
            <button type="button" id="btn-jog-stop-move" onclick="stopMovementNow()"
                    class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-red-600/25 hover:bg-red-600 text-red-200 hover:text-white border border-red-500/50 font-semibold text-[11px] transition cursor-pointer shrink-0"
                    data-tip="Stop Movement (Jog Cancel 0x85 / Feed Hold ! — NOT E-Stop)" aria-label="Stop Movement">
              <svg width="10" height="10" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>
              <span>Stop Move</span>
            </button>
          </div>

          <!-- Go to Work Zero Row -->
          <div class="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
            <span class="text-slate-400 mr-0.5">Go 0:</span>
            <button type="button" onclick="goToWorkZero('X')" class="px-2 py-1 rounded bg-amber-500/15 hover:bg-amber-600 text-amber-300 hover:text-white border border-amber-500/30 cursor-pointer" data-tip="Go to Work X0 (G90 G0 X0)">Go X0</button>
            <button type="button" onclick="goToWorkZero('Y')" class="px-2 py-1 rounded bg-amber-500/15 hover:bg-amber-600 text-amber-300 hover:text-white border border-amber-500/30 cursor-pointer" data-tip="Go to Work Y0 (G90 G0 Y0)">Go Y0</button>
            <button type="button" onclick="goToWorkZero('XY')" class="px-2 py-1 rounded bg-amber-500/20 hover:bg-amber-600 text-amber-200 hover:text-white border border-amber-500/40 font-semibold cursor-pointer" data-tip="Go to Work X0 Y0 (G90 G0 X0 Y0)">Go XY0</button>
            <button type="button" onclick="goToWorkZero('Z')" class="px-2 py-1 rounded bg-orange-500/15 hover:bg-orange-600 text-orange-300 hover:text-white border border-orange-500/30 cursor-pointer" data-tip="Move Z to Work Z0 at F300 (confirms first)">Go Z0</button>
            <button type="button" onclick="goToWorkZero('XYZ')" class="px-2 py-1 rounded bg-rose-500/15 hover:bg-rose-600 text-rose-300 hover:text-white border border-rose-500/30 font-semibold cursor-pointer" data-tip="Move to X0 Y0 then Z0 at F300 (confirms first)">Go XYZ0</button>
          </div>

          <!-- Quick Machine & Zero Actions -->
          <div class="flex flex-wrap items-center justify-between gap-1.5 text-[11px] font-mono">
            <div class="flex flex-wrap items-center gap-1">
              <button type="button" id="btn-macro-home" onclick="sendFluidNCRealtime('$H')" class="px-2 py-1 rounded bg-sky-600/20 hover:bg-sky-600 text-sky-300 hover:text-white border border-sky-500/30 cursor-pointer" data-tip="Home ($H)">$H</button>
              <button type="button" id="btn-macro-unlock" onclick="sendFluidNCRealtime('$X')" class="px-2 py-1 rounded bg-amber-600/20 hover:bg-amber-600 text-amber-300 hover:text-white border border-amber-500/30 cursor-pointer" data-tip="Unlock ($X)">$X</button>
              <button type="button" id="btn-macro-zero-xy" onclick="sendFluidNCRealtime('G10 L20 P1 X0 Y0')" class="px-2 py-1 rounded bg-purple-600/20 hover:bg-purple-600 text-purple-300 hover:text-white border border-purple-500/30 cursor-pointer" data-tip="Zero XY">0 XY</button>
              <button type="button" id="btn-macro-zero-z" onclick="sendFluidNCRealtime('G10 L20 P1 Z0')" class="px-2 py-1 rounded bg-purple-600/20 hover:bg-purple-600 text-purple-300 hover:text-white border border-purple-500/30 cursor-pointer" data-tip="Zero Z">0 Z</button>
              <button type="button" onclick="sendFluidNCRealtime('!')" class="px-2 py-1 rounded bg-red-600/20 hover:bg-red-600 text-red-300 hover:text-white border border-red-500/30 cursor-pointer" data-tip="Feed Hold (!)">!</button>
              <button type="button" onclick="sendFluidNCRealtime('~')" class="px-2 py-1 rounded bg-emerald-600/20 hover:bg-emerald-600 text-emerald-300 hover:text-white border border-emerald-500/30 cursor-pointer" data-tip="Resume (~)">~</button>
              <button type="button" onclick="stopMovementNow()" class="px-2 py-1 rounded bg-rose-600/25 hover:bg-rose-600 text-rose-200 hover:text-white border border-rose-500/45 font-semibold cursor-pointer" data-tip="Stop Movement (Jog Cancel 0x85 / Feed Hold ! — NOT E-Stop)">Stop Move</button>
            </div>
          </div>
          <div id="jog-status-lbl" class="text-[11px] font-mono text-slate-400 truncate">Ready</div>

          <div class="p-2.5 rounded-xl bg-[#0b101b] border border-slate-800 space-y-1.5">
            <div class="flex items-center justify-between text-xs">
              <span class="font-semibold text-slate-200">Live Tool on Bed</span>
              <span id="macro-live-pos-lbl" class="font-mono text-[11px] text-cyan-300">--</span>
            </div>
            <canvas id="macro-live-bed-canvas" class="w-full h-[190px] rounded bg-[#070a10] border border-slate-800/80"></canvas>
          </div>
        </div>

        <!-- BOX 2: PCB Thickness Z-Zero & UI Config + BOX 3: Custom Macros -->
        <div class="lg:col-span-4 flex flex-col gap-4">
          <div class="glass-panel p-4 rounded-2xl border border-slate-800/90 space-y-3 text-xs">
            <div class="flex items-center justify-between pb-2 border-b border-slate-800/80">
              <h2 class="text-sm font-semibold text-slate-100">Z-Zero &amp; UI Config</h2>
              <span class="text-[10px] font-mono text-slate-400">ui_config.json</span>
            </div>
            <div class="flex items-center gap-2">
              <div class="flex-1">
                <label class="block text-[10px] text-slate-400 mb-1" for="cfg-z-switch-offset">Switch Above Bed (mm)</label>
                <input type="number" step="0.05" id="cfg-z-switch-offset" value="5.50"
                       onchange="saveUIConfigPartial({{ z_switch_above_bed_mm: Number(this.value) }})"
                       class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 font-mono text-slate-100">
              </div>
              <button type="button" onclick="applyPcbSwitchZero()" class="mt-4 px-3 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-white font-semibold cursor-pointer" data-tip="Probe Z-zero switch with PCB mounted (switch height minus PCB thickness)">
                Probe PCB Z0
              </button>
            </div>
            <div class="flex items-center gap-2">
              <div class="flex-1">
                <label class="block text-[10px] text-slate-400 mb-1" for="cfg-pcb-thickness">PCB Thickness (mm)</label>
                <input type="number" step="0.05" id="cfg-pcb-thickness" value="1.60"
                       onchange="saveUIConfigPartial({{ pcb_thickness_mm: Number(this.value) }})"
                       class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 font-mono text-slate-100">
              </div>
              <button type="button" onclick="applyPcbThicknessZero()" class="mt-4 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-semibold cursor-pointer" data-tip="Raise Z by PCB thickness from Bed Z0 &amp; set PCB Top Z0">
                Set PCB Z0
              </button>
            </div>
            <div class="grid grid-cols-2 gap-2 pt-1 text-[11px]">
              <label class="flex items-center gap-1.5 cursor-pointer text-slate-300" data-tip="Enable G38.2 touch probe actions">
                <input type="checkbox" id="cfg-touch-probe" onchange="saveUIConfigPartial({{ touch_probe_enabled: this.checked }})" class="accent-emerald-500">
                <span>Touch Probe</span>
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer text-slate-300" data-tip="Show quick macros bar in Dispatch">
                <input type="checkbox" id="cfg-show-macros-dispatch" onchange="saveUIConfigPartial({{ show_macros_in_dispatch: this.checked }})" class="accent-blue-500">
                <span>Macros in Dispatch</span>
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer text-slate-300">
                <input type="checkbox" id="cfg-enable-homing" onchange="saveUIConfigPartial({{ enable_homing_btn: this.checked }})" class="accent-sky-500">
                <span>Homing ($H)</span>
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer text-slate-300">
                <input type="checkbox" id="cfg-enable-unlock" onchange="saveUIConfigPartial({{ enable_unlock_btn: this.checked }})" class="accent-amber-500">
                <span>Unlock ($X)</span>
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer text-slate-300">
                <input type="checkbox" id="cfg-enable-zero" onchange="saveUIConfigPartial({{ enable_zero_work_btn: this.checked }})" class="accent-purple-500">
                <span>Zero Controls</span>
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer text-slate-300" data-tip="Apply saved Bed Height Map Z-offset when streaming">
                <input type="checkbox" id="cfg-enable-hmap" onchange="saveUIConfigPartial({{ enable_heightmap_leveling: this.checked }})" class="accent-cyan-500">
                <span>Height Map</span>
              </label>
            </div>
          </div>

          <div class="glass-panel p-4 rounded-2xl border border-slate-800/90 flex-1 flex flex-col gap-2.5">
            <div class="flex items-center justify-between pb-2 border-b border-slate-800/80">
              <h2 class="text-sm font-semibold text-slate-100">Custom Macros</h2>
              <div class="flex items-center gap-1.5">
                <span id="macros-status" class="text-[11px] font-mono text-slate-400"></span>
                <button type="button" onclick="newMacroFile()" class="px-2.5 py-1 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold cursor-pointer">+ New</button>
              </div>
            </div>
            <div id="macros-list" class="space-y-1.5 max-h-[240px] overflow-y-auto pr-1"></div>
            <div id="macro-editor-box" class="hidden p-2.5 rounded-xl bg-[#0b101b] border border-slate-800 space-y-2 text-xs">
              <div class="flex items-center justify-between gap-2">
                <input type="text" id="macro-edit-name" class="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 font-mono text-slate-100">
                <button type="button" onclick="saveMacroFile()" class="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer">Save</button>
              </div>
              <textarea id="macro-edit-code" rows="5" class="w-full bg-slate-950 border border-slate-700 rounded-lg p-2 font-mono text-[11px] text-slate-200"></textarea>
            </div>
          </div>
        </div>

        <!-- BOX 4: 4-Point Edge Alignment + BOX 5: Bed Height Map -->
        <div class="lg:col-span-4 flex flex-col gap-4">
          <div class="glass-panel p-4 rounded-2xl border border-slate-800/90 space-y-2.5 text-xs">
            <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
              <div class="flex items-center gap-2">
                <h2 class="text-sm font-semibold text-slate-100">4-Pt Edge Align</h2>
                <label class="inline-flex items-center gap-1 cursor-pointer text-[11px] text-emerald-300" data-tip="Apply offset &amp; rotation to milled G-code">
                  <input type="checkbox" id="align-enabled-chk" onchange="toggleBoardAlignment(this.checked)" class="accent-emerald-500">
                  <span>Active</span>
                </label>
              </div>
              <div class="flex items-center gap-1.5">
                <button type="button" id="btn-align-probe" onclick="probe4PtAlignment()" class="px-2 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-[11px] cursor-pointer">Auto-Probe</button>
                <button type="button" onclick="resetBoardAlignment()" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">Reset</button>
              </div>
            </div>
            <div class="grid grid-cols-2 gap-1.5 font-mono text-[11px]">
              <button type="button" onclick="captureEdgePoint('l1')" class="p-1.5 rounded bg-slate-900 hover:bg-slate-800 border border-slate-800 flex justify-between cursor-pointer" data-tip="Capture current XY as Left-Front"><span class="text-slate-400">L1</span><span id="align-pt-l1" class="text-slate-200">0.0, 30.0</span></button>
              <button type="button" onclick="captureEdgePoint('l2')" class="p-1.5 rounded bg-slate-900 hover:bg-slate-800 border border-slate-800 flex justify-between cursor-pointer" data-tip="Capture current XY as Left-Back"><span class="text-slate-400">L2</span><span id="align-pt-l2" class="text-slate-200">0.0, 115.0</span></button>
              <button type="button" onclick="captureEdgePoint('f1')" class="p-1.5 rounded bg-slate-900 hover:bg-slate-800 border border-slate-800 flex justify-between cursor-pointer" data-tip="Capture current XY as Front-Left"><span class="text-slate-400">F1</span><span id="align-pt-f1" class="text-slate-200">45.0, 0.0</span></button>
              <button type="button" onclick="captureEdgePoint('f2')" class="p-1.5 rounded bg-slate-900 hover:bg-slate-800 border border-slate-800 flex justify-between cursor-pointer" data-tip="Capture current XY as Front-Right"><span class="text-slate-400">F2</span><span id="align-pt-f2" class="text-slate-200">165.0, 0.0</span></button>
            </div>
            <div id="align-summary" class="font-mono text-[11px] text-amber-300">ΔX: 0.000mm | ΔY: 0.000mm | θ: 0.000°</div>
          </div>

          <div class="glass-panel p-4 rounded-2xl border border-slate-800/90 flex-1 flex flex-col gap-2.5">
            <div class="flex flex-wrap items-center justify-between pb-2 border-b border-slate-800/80 gap-2">
              <div class="flex items-center gap-2">
                <h2 class="text-sm font-semibold text-slate-100">Bed Height Map</h2>
                <div class="inline-flex rounded-lg border border-slate-700 overflow-hidden">
                  <button type="button" id="hm-mode-2d" onclick="setHeightMapMode('2d')" class="px-2 py-0.5 bg-cyan-600 text-white font-semibold text-[11px] cursor-pointer">2D</button>
                  <button type="button" id="hm-mode-3d" onclick="setHeightMapMode('3d')" class="px-2 py-0.5 bg-slate-800 text-slate-300 text-[11px] cursor-pointer">3D</button>
                </div>
              </div>
              <button type="button" id="btn-hm-scan" onclick="runHeightMapScan()" class="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-[11px] font-semibold cursor-pointer">Scan Bed</button>
            </div>
            <div class="grid grid-cols-4 gap-1.5 text-[11px]">
              <div><label class="block text-[9px] text-slate-400">X Min</label><input id="hm-xmin" type="number" value="25" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">X Max</label><input id="hm-xmax" type="number" value="185" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">Y Min</label><input id="hm-ymin" type="number" value="25" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">Y Max</label><input id="hm-ymax" type="number" value="130" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">Nx</label><input id="hm-nx" type="number" value="5" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">Ny</label><input id="hm-ny" type="number" value="4" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">Probe Z</label><input id="hm-zmin" type="number" step="0.5" value="-3" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
              <div><label class="block text-[9px] text-slate-400">Feed</label><input id="hm-feed" type="number" value="60" class="w-full bg-slate-950 border border-slate-800 rounded px-1.5 py-0.5 font-mono text-slate-100"></div>
            </div>
            <canvas id="hm-canvas" class="w-full h-[210px] rounded bg-[#070a10] border border-slate-800/80"></canvas>
            <div id="hm-stats" class="text-[10px] font-mono text-slate-400 flex justify-between"><span id="hm-status">Ready</span></div>
          </div>
        </div>
      </div>
    </section>
  </main>

  <!-- Quick Custom Dispatch Routine Modal -->
  <div id="dispatch-quick-routine-modal" class="hidden fixed inset-0 z-[76] bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
    <div class="bg-[#0d111a] border border-cyan-500/50 rounded-2xl shadow-2xl w-full max-w-lg p-5 space-y-3">
      <div class="flex items-center justify-between border-b border-slate-800 pb-2">
        <h3 class="text-sm font-bold text-slate-100">New Custom Dispatch Routine</h3>
        <button type="button" onclick="closeQuickRoutineModal()" class="text-slate-400 hover:text-white text-xs cursor-pointer">Close</button>
      </div>
      <div class="grid grid-cols-2 gap-2.5 text-xs">
        <div>
          <label class="block text-[10px] uppercase text-slate-400 mb-1" for="qr-name">Routine Name</label>
          <input id="qr-name" type="text" placeholder="e.g. Probe Corner Z0" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-slate-100">
        </div>
        <div>
          <label class="block text-[10px] uppercase text-slate-400 mb-1" for="qr-scope">Target Machine</label>
          <select id="qr-scope" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-slate-100"></select>
        </div>
      </div>
      <div class="grid grid-cols-2 gap-2.5 text-xs items-center">
        <div>
          <label class="block text-[10px] uppercase text-slate-400 mb-1" for="qr-desc">Description</label>
          <input id="qr-desc" type="text" placeholder="Shown on hover in Dispatch" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-slate-100">
        </div>
        <div class="flex items-center justify-between gap-2 pt-4">
          <select id="qr-color" class="bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-slate-100 text-xs">
            <option value="blue">Blue</option>
            <option value="emerald">Green</option>
            <option value="amber">Amber</option>
            <option value="purple" selected>Purple</option>
            <option value="rose">Red</option>
          </select>
          <label class="flex items-center gap-1.5 text-slate-300 cursor-pointer">
            <input type="checkbox" id="qr-confirm" checked>
            <span>Ask before run</span>
          </label>
        </div>
      </div>
      <div>
        <label class="block text-[10px] uppercase text-slate-400 mb-1" for="qr-gcode">G-Code Commands</label>
        <textarea id="qr-gcode" rows="6" class="w-full bg-slate-950 border border-slate-700 rounded-lg p-2.5 font-mono text-xs text-cyan-200 focus:outline-none focus:border-cyan-500"></textarea>
      </div>
      <div class="flex items-center justify-end gap-2 pt-1">
        <button type="button" onclick="closeQuickRoutineModal()" class="px-3.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold cursor-pointer">Cancel</button>
        <button type="button" onclick="saveQuickRoutine()" class="px-3.5 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-semibold cursor-pointer">Save Routine</button>
      </div>
    </div>
  </div>

  <!-- Pre-Flight Confirmation Modal (Asked BEFORE streaming any Macro or G-code) -->
  <div id="preflight-confirm-modal" class="hidden fixed inset-0 z-[75] bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
    <div class="bg-[#0d111a] border border-blue-500/50 rounded-2xl shadow-2xl w-full max-w-md p-5 space-y-4">
      <div class="flex items-center gap-3">
        <span class="p-2 rounded-xl bg-blue-500/15 border border-blue-500/40 text-blue-300">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
        </span>
        <div>
          <h3 class="text-sm font-bold text-slate-100">Confirm Before Streaming</h3>
          <div id="pf-filename" class="text-xs font-mono text-cyan-300">job.gcode</div>
          <div id="pf-meta" class="text-[11px] font-mono text-slate-400">CNC Job</div>
        </div>
      </div>
      <p id="pf-prompt" class="text-xs text-amber-200 bg-amber-950/30 border border-amber-500/30 rounded-xl p-3 leading-relaxed"></p>
      <div class="flex items-center justify-end gap-2 pt-1">
        <button type="button" onclick="cancelPreflight()" class="px-4 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold cursor-pointer">Cancel</button>
        <button type="button" onclick="proceedPreflight()" class="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold cursor-pointer">Proceed &amp; Stream</button>
      </div>
    </div>
  </div>

  <!-- M0 Operator Verification / Continue or Abort Modal -->
  <div id="m0-confirm-modal" class="hidden fixed inset-0 z-[70] bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
    <div class="bg-[#0d111a] border border-amber-500/50 rounded-2xl shadow-2xl w-full max-w-md p-5 space-y-4">
      <div class="flex items-center gap-3">
        <span class="p-2 rounded-xl bg-amber-500/15 border border-amber-500/40 text-amber-300">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
        </span>
        <div>
          <h3 class="text-sm font-bold text-slate-100">Operator Confirmation Required (M0)</h3>
          <div id="m0-file-meta" class="text-[11px] font-mono text-slate-400">CNC Job</div>
        </div>
      </div>
      <p id="m0-prompt-text" class="text-xs text-amber-200 bg-amber-950/30 border border-amber-500/30 rounded-xl p-3 leading-relaxed"></p>
      <div class="flex items-center justify-between text-xs font-mono bg-slate-900/90 border border-slate-800 rounded-lg px-3 py-2">
        <span class="text-slate-400">Tool Position</span>
        <span id="m0-live-pos" class="text-cyan-300">--</span>
      </div>
      <div class="flex items-center justify-end gap-2 pt-1">
        <button type="button" onclick="sendM0Action('abort')" class="px-4 py-2 rounded-lg bg-red-600/80 hover:bg-red-500 text-white text-xs font-semibold cursor-pointer">Abort</button>
        <button type="button" onclick="sendM0Action('continue')" class="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold cursor-pointer">Continue (~)</button>
      </div>
    </div>
  </div>

  <!-- Interactive G-Code Toolpath Viewer Modal -->
  <div id="gcode-viewer-modal" class="hidden fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-3 sm:p-6">
    <div class="bg-[#0d111a] border border-slate-700/80 rounded-2xl shadow-2xl w-full max-w-6xl max-h-[92vh] flex flex-col overflow-hidden">
      <div class="px-4 py-2.5 bg-slate-900/90 border-b border-slate-800 flex flex-wrap items-center justify-between gap-3">
        <div class="min-w-0">
          <h3 id="gv-filename" class="font-mono text-sm font-bold text-slate-100 truncate">file.gcode</h3>
          <div id="gv-filepath" class="text-[11px] font-mono text-slate-400 truncate"></div>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <div class="inline-flex rounded-lg border border-slate-700 overflow-hidden">
            <button type="button" id="gv-mode-2d" onclick="setGCodeViewMode('2d')" class="px-2.5 py-1 bg-cyan-600 text-white font-semibold text-xs cursor-pointer">2D</button>
            <button type="button" id="gv-mode-3d" onclick="setGCodeViewMode('3d')" class="px-2.5 py-1 bg-slate-800 text-slate-300 hover:text-white font-semibold text-xs cursor-pointer">3D</button>
          </div>
          <div id="gv-3d-presets" class="hidden inline-flex items-center gap-1">
            <button type="button" onclick="setGCode3DPreset('iso')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">Iso</button>
            <button type="button" onclick="setGCode3DPreset('front')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">Front</button>
            <button type="button" onclick="setGCode3DPreset('side')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">Side</button>
          </div>
          <button type="button" onclick="copyGCodePath(gcodeViewerState.filename, this)" class="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer" data-tip="Copy Path" aria-label="Copy Path">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
          </button>
          <button type="button" onclick="fitGCodeView()" class="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer" data-tip="Fit Bed" aria-label="Fit Bed">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>
          </button>
          <button type="button" onclick="closeGCodeViewer()" class="p-1.5 rounded-lg bg-red-600/80 hover:bg-red-500 text-white cursor-pointer" data-tip="Close" aria-label="Close Viewer">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        </div>
      </div>

      <div id="gv-file-fallback" class="hidden px-4 py-2 bg-amber-950/60 border-b border-amber-500/40 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-200">
        <span>Run <code class="font-mono">--serve</code> for auto-loading or select file:</span>
        <label class="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-semibold cursor-pointer">
          Load .gcode
          <input type="file" accept=".gcode,.nc,.g,.ngc,.tap,.cnc" class="hidden" onchange="handleLocalGCodeFileSelect(this)">
        </label>
      </div>

      <div class="px-4 py-2 bg-slate-900/60 border-b border-slate-800/80 flex flex-wrap items-center justify-between gap-3 text-xs">
        <div id="gv-stats" class="flex flex-wrap items-center gap-1.5 font-mono text-[11px]"></div>
        <div class="flex flex-wrap items-center gap-2.5 text-slate-300">
          <label class="inline-flex items-center gap-1 cursor-pointer"><input type="checkbox" checked onchange="toggleGCodeBed(this)" class="accent-indigo-400"><span class="text-indigo-300">Bed</span></label>
          <label class="inline-flex items-center gap-1 cursor-pointer"><input type="checkbox" checked onchange="toggleGCodeRapids(this)" class="accent-sky-400"><span class="text-sky-300">Rapids</span></label>
          <label class="inline-flex items-center gap-1 cursor-pointer"><input type="checkbox" checked onchange="toggleGCodeDrills(this)" class="accent-amber-400"><span class="text-amber-300">Plunges</span></label>
          <div class="flex items-center gap-1 border-l border-slate-700 pl-2.5">
            <button type="button" data-pct="25" onclick="setGCodeSpeedPct(25)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">25%</button>
            <button type="button" data-pct="50" onclick="setGCodeSpeedPct(50)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">50%</button>
            <button type="button" data-pct="100" onclick="setGCodeSpeedPct(100)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-amber-500 text-slate-950 font-bold text-[11px] cursor-pointer">100%</button>
            <button type="button" data-pct="200" onclick="setGCodeSpeedPct(200)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">200%</button>
            <button type="button" data-pct="500" onclick="setGCodeSpeedPct(500)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">500%</button>
            <button type="button" data-pct="1000" onclick="setGCodeSpeedPct(1000)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">1000%</button>
            <button type="button" data-pct="2500" onclick="setGCodeSpeedPct(2500)" class="gv-speed-btn px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px] cursor-pointer">2500%</button>
          </div>
          <button type="button" id="gv-play-btn" onclick="toggleGCodePlayback()" class="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer">Simulate</button>
          <button type="button" onclick="resetGCodeSimulation()" class="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer" data-tip="Reset Simulation" aria-label="Reset Simulation">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>
          </button>
        </div>
      </div>

      <div class="flex-1 grid grid-cols-1 lg:grid-cols-3 min-h-[380px] overflow-hidden">
        <div class="lg:col-span-2 relative bg-[#070a10] flex flex-col">
          <div id="gv-sim-hud" class="px-3 py-1 bg-slate-900/90 border-b border-slate-800/80 flex flex-wrap items-center gap-3 font-mono text-[11px] text-slate-300"></div>
          <canvas id="gv-canvas" class="w-full h-full min-h-[350px] cursor-grab active:cursor-grabbing"></canvas>
          <div class="px-4 py-2 bg-slate-900/80 border-t border-slate-800 flex items-center gap-3">
            <input type="range" id="gv-progress-slider" min="0" max="100" value="100" oninput="scrubGCodeProgress(this.value)" class="w-full accent-cyan-400 cursor-pointer">
          </div>
        </div>
        <div id="gv-source-code" class="bg-slate-950 border-t lg:border-t-0 lg:border-l border-slate-800 overflow-y-auto font-mono text-[11px] max-h-[460px] p-1"></div>
      </div>
    </div>
  </div>
</body>
</html>
"""
    return html


def generate_html_dashboard(sheets, holders_mgr: HolderManager, generated_files,
                            config: Dict, fluidnc_ip="192.168.8.109",
                            output_html="manufacture_guides/index.html",
                            bed_operations: Optional[Dict[int, List[Dict[str, Any]]]] = None,
                            layer_cache: Optional[LayerGeometryCache] = None,
                            sync_root_dashboard: bool = True):
    os.makedirs(os.path.dirname(output_html) or ".", exist_ok=True)

    html_guides = build_html_dashboard_content(
        sheets, holders_mgr, generated_files, config, fluidnc_ip,
        img_prefix="../manufacture_svg/", bed_operations=bed_operations, layer_cache=layer_cache
    )
    with open(output_html, "w", encoding="utf-8") as f:
        f.write(html_guides)
    print(f"[SUCCESS] Interactive Fabrication Dashboard written to: {output_html}")

    if sync_root_dashboard:
        html_root = build_html_dashboard_content(
            sheets, holders_mgr, generated_files, config, fluidnc_ip,
            img_prefix="manufacture_svg/", bed_operations=bed_operations, layer_cache=layer_cache
        )
        root_dash = "manufacture_dashboard.html"
        try:
            with open(root_dash, "w", encoding="utf-8") as f:
                f.write(html_root)
            print(f"[SUCCESS] Root dashboard synced to: {root_dash}")
        except Exception as e:
            print(f"[WARN] Failed writing root dashboard: {e}")


# ---------------------------------------------------------------------------
# Lightweight Local Web Server & FluidNC Network Bridge
# ---------------------------------------------------------------------------

_FLUIDNC_WCO_CACHE: Dict[str, Tuple[float, float, float]] = {}


def parse_fluidnc_status_line(text: str, ip: str = "192.168.8.109") -> Dict[str, Any]:
    """Parse <State|MPos:x,y,z|WCO:x,y,z|...> into structured coordinates."""
    info: Dict[str, Any] = {"state": "Unknown", "mpos": None, "wpos": None}
    m = re.search(r"<([^>]+)>", text or "")
    if not m:
        return info
    parts = m.group(1).split("|")
    info["state"] = parts[0] or "Unknown"
    mpos = None
    wpos = None
    wco = _FLUIDNC_WCO_CACHE.get(ip)
    for p in parts[1:]:
        if p.startswith("MPos:"):
            vals = [float(v) for v in p[5:].split(",")[:3]]
            if len(vals) == 3:
                mpos = vals
        elif p.startswith("WPos:"):
            vals = [float(v) for v in p[5:].split(",")[:3]]
            if len(vals) == 3:
                wpos = vals
        elif p.startswith("WCO:"):
            vals = [float(v) for v in p[4:].split(",")[:3]]
            if len(vals) == 3:
                wco = (vals[0], vals[1], vals[2])
                _FLUIDNC_WCO_CACHE[ip] = wco
    if mpos is not None and wpos is None:
        if wco is not None:
            wpos = [round(mpos[0] - wco[0], 3), round(mpos[1] - wco[1], 3), round(mpos[2] - wco[2], 3)]
        else:
            wpos = list(mpos)
    elif wpos is not None and mpos is None and wco is not None:
        mpos = [round(wpos[0] + wco[0], 3), round(wpos[1] + wco[1], 3), round(wpos[2] + wco[2], 3)]
    info["mpos"] = mpos
    info["wpos"] = wpos
    return info


def parse_marlin_status_line(text: str) -> Optional[Dict[str, Any]]:
    """Parse Marlin M114 coordinate line ('X:10.00 Y:20.00 Z:5.00 ...') if present."""
    if not text:
        return None
    mx = re.search(r"\bX:(-?\d+(?:\.\d+)?)", text)
    my = re.search(r"\bY:(-?\d+(?:\.\d+)?)", text)
    mz = re.search(r"\bZ:(-?\d+(?:\.\d+)?)", text)
    if not (mx and my and mz):
        return None
    pos = [round(float(mx.group(1)), 3), round(float(my.group(1)), 3), round(float(mz.group(1)), 3)]
    return {"state": "Idle", "mpos": pos, "wpos": list(pos)}


def _read_sysfs_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except Exception:
        return ""


def list_usb_serial_ports() -> List[Dict[str, Any]]:
    """Discover USB serial ports (/dev/ttyUSB*, /dev/ttyACM*) with USB metadata and role hints."""
    ports: List[Dict[str, Any]] = []
    seen = set()
    try:
        import serial.tools.list_ports
        for p in serial.tools.list_ports.comports():
            seen.add(p.device)
            desc = f"{p.description or ''} {p.manufacturer or ''}".strip()
            vid = p.vid
            pid = p.pid
            up = desc.upper()
            is_stm = ("STM" in up) or (vid == 0x0483) or ("ttyACM" in p.device and "ESP" not in up)
            is_cnc = (vid in (0x1A86, 0x10C4, 0x0403, 0x303A)) or any(
                k in up for k in ("CH340", "CP210", "FTDI", "ESP32", "UART", "FLUIDNC", "USB2.0-SERIAL")
            ) or ("ttyUSB" in p.device)
            ports.append({
                "device": p.device,
                "label": desc or os.path.basename(p.device),
                "is_stm32": bool(is_stm),
                "is_cnc": bool(is_cnc),
                "vid": f"{vid:04x}" if vid is not None else "",
                "pid": f"{pid:04x}" if pid is not None else "",
            })
    except Exception:
        pass

    for pat in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        for dev in sorted(glob.glob(pat)):
            if dev in seen:
                continue
            seen.add(dev)
            tty_name = os.path.basename(dev)
            sys_dev = f"/sys/class/tty/{tty_name}/device"
            usb_dir = os.path.realpath(os.path.join(sys_dev, "..")) if os.path.exists(sys_dev) else ""
            if usb_dir and not os.path.exists(os.path.join(usb_dir, "idVendor")):
                usb_dir = os.path.realpath(os.path.join(usb_dir, ".."))
            vid = _read_sysfs_text(os.path.join(usb_dir, "idVendor")) if usb_dir else ""
            pid = _read_sysfs_text(os.path.join(usb_dir, "idProduct")) if usb_dir else ""
            mfg = _read_sysfs_text(os.path.join(usb_dir, "manufacturer")) if usb_dir else ""
            prod = _read_sysfs_text(os.path.join(usb_dir, "product")) if usb_dir else ""
            label = " ".join(x for x in (mfg, prod) if x).strip() or tty_name
            up = label.upper()
            is_stm = ("STM" in up) or (vid.lower() == "0483") or ("ttyACM" in tty_name and "ESP" not in up and vid.lower() != "303a")
            is_cnc = (vid.lower() in ("1a86", "10c4", "0403", "303a")) or any(
                k in up for k in ("CH340", "CP210", "FTDI", "ESP32", "UART", "FLUIDNC")
            ) or ("ttyUSB" in tty_name)
            ports.append({
                "device": dev,
                "label": label,
                "is_stm32": bool(is_stm),
                "is_cnc": bool(is_cnc),
                "vid": vid.lower(),
                "pid": pid.lower(),
            })
    return ports


def list_stm32_usb_ports() -> List[Dict[str, Any]]:
    """Alias preserved for STM32 inkjet printer UI."""
    return list_usb_serial_ports()


def list_cnc_usb_ports() -> List[Dict[str, Any]]:
    """Return USB serial ports sorted with likely CNC controllers first."""
    ports = list_usb_serial_ports()
    return sorted(ports, key=lambda p: (0 if p.get("is_cnc") else 1, p.get("device", "")))


class _RawSerialPort:
    """Serial transport using pyserial when available, or pure Linux termios fallback."""

    def __init__(self, device: str, baudrate: int = 115200, timeout: float = 0.1):
        self.device = device
        self.baudrate = int(baudrate)
        self.timeout = timeout
        self._ser = None
        self._fd: Optional[int] = None
        self._lock = threading.Lock()
        self._open()

    def _open(self):
        try:
            import serial
            ser = serial.Serial()
            ser.port = self.device
            ser.baudrate = self.baudrate
            ser.timeout = self.timeout
            ser.write_timeout = 2.0
            ser.rtscts = False
            ser.dsrdtr = False
            ser.dtr = False
            ser.rts = False
            ser.open()
            self._ser = ser
            return
        except ImportError:
            pass

        import termios
        baud_map = {
            9600: termios.B9600,
            19200: termios.B19200,
            38400: termios.B38400,
            57600: termios.B57600,
            115200: termios.B115200,
            230400: termios.B230400,
        }
        fd = os.open(self.device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0  # iflag: raw
            attrs[1] = 0  # oflag: raw
            attrs[2] = (termios.CS8 | termios.CREAD | termios.CLOCAL) & ~termios.HUPCL
            attrs[3] = 0  # lflag: non-canonical
            spd = baud_map.get(self.baudrate, termios.B115200)
            attrs[4] = spd
            attrs[5] = spd
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIOFLUSH)
            self._fd = fd
        except Exception:
            os.close(fd)
            raise

    @property
    def is_open(self) -> bool:
        return (self._ser is not None and self._ser.is_open) or (self._fd is not None)

    def write(self, data: bytes):
        with self._lock:
            if self._ser is not None:
                self._ser.write(data)
                self._ser.flush()
            elif self._fd is not None:
                view = memoryview(data)
                total = 0
                while total < len(data):
                    try:
                        n = os.write(self._fd, view[total:])
                        total += n
                    except BlockingIOError:
                        import select
                        select.select([], [self._fd], [], 0.2)

    def read(self, size: int = 1024, timeout: float = 0.15) -> bytes:
        if self._ser is not None:
            return self._ser.read(size)
        if self._fd is not None:
            import select
            rlist, _, _ = select.select([self._fd], [], [], timeout)
            if not rlist:
                return b""
            try:
                return os.read(self._fd, size)
            except BlockingIOError:
                return b""
        return b""

    def close(self):
        with self._lock:
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None
            if self._fd is not None:
                try:
                    os.close(self._fd)
                except Exception:
                    pass
                self._fd = None


_GRBL_REALTIME_CMDS = {"?", "!", "~", "\x18", "\x85"}


class _BaseGrblLink:
    """Shared Grbl/FluidNC/Marlin line parser, status cache, and synchronized command queue."""

    link_name = "base"

    def __init__(self, on_event=None, dialect: str = "grbl"):
        self._on_event = on_event
        self.dialect = (dialect or "grbl").lower()
        self._lock = threading.Lock()
        self._cmd_lock = threading.Lock()
        self._rx_buf = ""
        self._reply_q: queue.Queue = queue.Queue()
        self.connected = False
        self.connecting = False
        self.last_error = ""
        self.last_status_ts = 0.0
        self.status_text = ""
        self.state = "Offline"
        self.mpos: Optional[List[float]] = None
        self.wpos: Optional[List[float]] = None
        self.sd_mounted: Optional[bool] = None
        self._stop_ev = threading.Event()

    def set_dialect(self, dialect: str):
        self.dialect = (dialect or "grbl").lower()

    def _emit(self, event_type: str, payload: Dict[str, Any]):
        if self._on_event:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def _write_raw(self, payload: bytes):
        raise NotImplementedError

    def _feed_text(self, text: str, key_ip: str = "192.168.8.109"):
        if not text:
            return
        with self._lock:
            self._rx_buf += text.replace("\r", "\n")
            lines = self._rx_buf.split("\n")
            self._rx_buf = lines.pop()

        for raw in lines:
            line = raw.strip()
            if not line:
                continue
            if line.startswith("<") and line.endswith(">"):
                parsed = parse_fluidnc_status_line(line, ip=key_ip)
                with self._lock:
                    self.status_text = line
                    self.state = parsed["state"]
                    if parsed["mpos"] is not None:
                        self.mpos = parsed["mpos"]
                    if parsed["wpos"] is not None:
                        self.wpos = parsed["wpos"]
                    self.last_status_ts = time.time()
                self._emit("status_tick", {
                    "via": self.link_name,
                    "status": line,
                    "state": self.state,
                    "mpos": self.mpos,
                    "wpos": self.wpos,
                })
                self._reply_q.put(("status", line))
            elif self.dialect == "marlin" and parse_marlin_status_line(line) is not None:
                parsed_m = parse_marlin_status_line(line)
                with self._lock:
                    self.status_text = line
                    self.state = parsed_m["state"]
                    self.mpos = parsed_m["mpos"]
                    self.wpos = parsed_m["wpos"]
                    self.last_status_ts = time.time()
                self._emit("status_tick", {
                    "via": self.link_name,
                    "status": line,
                    "state": self.state,
                    "mpos": self.mpos,
                    "wpos": self.wpos,
                })
                self._reply_q.put(("status", line))
            else:
                if "No SD" in line or "SD card" in line or "SD init fail" in line:
                    self.sd_mounted = ("No SD" not in line and "fail" not in line)
                self._emit("console", {"via": self.link_name, "line": line, "ts": time.strftime("%H:%M:%S")})
                self._reply_q.put(("line", line))

    def _drain_reply_q(self):
        while True:
            try:
                self._reply_q.get_nowait()
            except queue.Empty:
                break

    def send_realtime(self, rt_cmd: str) -> Tuple[bool, str]:
        if not self.connected:
            return False, f"{self.link_name} not connected"
        try:
            if self.dialect == "marlin":
                if rt_cmd == "?":
                    return self.send_command("M114", timeout=3.0)
                if rt_cmd == "\x18":
                    self._write_raw(b"M112\n")
                    self._reply_q.put(("abort", "Marlin Emergency Stop (M112)"))
                    return True, f"Sent Marlin Emergency Stop (M112) via {self.link_name}"
                if rt_cmd in ("!", "\x85"):
                    self._write_raw(b"M410\n")
                    return True, f"Sent Marlin Quickstop (M410) via {self.link_name}"
                return True, f"Marlin realtime {repr(rt_cmd)} skipped"

            self._write_raw(rt_cmd.encode("latin-1"))
            if rt_cmd == "\x18":
                self._reply_q.put(("abort", "Controller reset (0x18)"))
                return True, f"Sent E-Stop/Reset (0x18) via {self.link_name}"
            if rt_cmd == "\x85":
                return True, f"Sent Jog Cancel (0x85) via {self.link_name}"
            if rt_cmd == "?":
                t0 = time.time()
                while time.time() - t0 < 1.2:
                    try:
                        kind, val = self._reply_q.get(timeout=0.15)
                        if kind == "status":
                            return True, val
                    except queue.Empty:
                        if time.time() - self.last_status_ts < 0.8 and self.status_text:
                            return True, self.status_text
                return (True, self.status_text) if self.status_text else (False, "Status timeout")
            return True, f"Sent realtime {repr(rt_cmd)} via {self.link_name}"
        except Exception as e:
            return False, str(e)

    def send_command(self, cmd: str, timeout: float = 8.0, expect_probe: bool = False) -> Tuple[bool, str]:
        raw_upper = (cmd or "").strip().upper() if cmd != "\x85" else "\x85"
        if cmd == "\x85" or raw_upper == "JOG_CANCEL":
            return self.send_realtime("\x85")
        if raw_upper == "STOP_JOG":
            st = (self.state or "").lower()
            return self.send_realtime("!" if st.startswith("run") else "\x85")
        if raw_upper == "STOP_MOVE":
            st = (self.state or "").lower()
            return self.send_realtime("\x85" if st.startswith("jog") else "!")
        cmd_clean = (cmd or "").strip()
        if not cmd_clean:
            return True, "ok"
        if cmd_clean in _GRBL_REALTIME_CMDS:
            return self.send_realtime(cmd_clean)
        if self.dialect == "marlin":
            if cmd_clean.upper() == "$H":
                cmd_clean = "G28"
            elif cmd_clean.upper() == "$X":
                cmd_clean = "M999"
            elif cmd_clean.upper() in ("G4 P0", "G4P0"):
                cmd_clean = "M400"
        if not self.connected:
            return False, f"{self.link_name} not connected"

        is_long = cmd_clean.upper().startswith(("$H", "G28")) or "G38." in cmd_clean.upper()
        eff_timeout = max(timeout, 45.0 if is_long else 8.0)

        with self._cmd_lock:
            self._drain_reply_q()
            try:
                self._write_raw((cmd_clean + "\n").encode("utf-8"))
            except Exception as e:
                return False, f"{self.link_name} write error: {e}"

            collected: List[str] = []
            t0 = time.time()
            while time.time() - t0 < eff_timeout:
                try:
                    kind, val = self._reply_q.get(timeout=0.15)
                except queue.Empty:
                    if not self.connected:
                        return False, f"{self.link_name} disconnected"
                    continue
                if kind == "abort":
                    return False, val
                if kind == "status":
                    continue
                collected.append(val)
                low_v = val.lower()
                if val.startswith(("error:", "ALARM:", "!!")) or low_v.startswith("error:"):
                    return False, "\n".join(collected)
                if val == "ok" or low_v.startswith("ok "):
                    if expect_probe and not any("[PRB:" in x for x in collected):
                        continue
                    return True, "\n".join(collected)
            return False, f"Timed out waiting for ok on '{cmd_clean}' via {self.link_name}"


class CNCWebSocketBridge(_BaseGrblLink):
    """Option A: Persistent RFC 6455 WebSocket bridge proxy to FluidNC ESP32."""

    link_name = "ws"

    def __init__(self, on_event=None):
        super().__init__(on_event=on_event)
        self.ip = "192.168.8.109"
        self.port = 80
        self.endpoint = "/?independent_session=1"
        self._sock: Optional[socket.socket] = None
        self._tx_lock = threading.Lock()
        self._rx_thread: Optional[threading.Thread] = None
        self._poll_thread: Optional[threading.Thread] = None
        self._extra_bytes = bytearray()

    @staticmethod
    def _encode_client_frame(payload: bytes, opcode: int = 0x1) -> bytes:
        mask = os.urandom(4)
        n = len(payload)
        b0 = 0x80 | (opcode & 0x0F)
        if n < 126:
            header = bytes([b0, 0x80 | n]) + mask
        elif n < 65536:
            header = struct.pack("!BBH", b0, 0x80 | 126, n) + mask
        else:
            header = struct.pack("!BBQ", b0, 0x80 | 127, n) + mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return header + masked

    def _recv_exact(self, n: int) -> Optional[bytes]:
        buf = bytearray()
        if self._extra_bytes:
            take = min(n, len(self._extra_bytes))
            buf.extend(self._extra_bytes[:take])
            del self._extra_bytes[:take]
        while len(buf) < n:
            if not self._sock:
                return None
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _read_ws_frame(self) -> Optional[Tuple[int, bytes]]:
        hdr = self._recv_exact(2)
        if not hdr:
            return None
        b0, b1 = hdr[0], hdr[1]
        fin = (b0 & 0x80) != 0
        opcode = b0 & 0x0F
        masked = (b1 & 0x80) != 0
        length = b1 & 0x7F
        if length == 126:
            ext = self._recv_exact(2)
            if not ext:
                return None
            length = struct.unpack("!H", ext)[0]
        elif length == 127:
            ext = self._recv_exact(8)
            if not ext:
                return None
            length = struct.unpack("!Q", ext)[0]
        mask_key = self._recv_exact(4) if masked else None
        payload = self._recv_exact(length) if length > 0 else b""
        if payload is None:
            return None
        if masked and mask_key:
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

        if not fin and opcode in (0x1, 0x2):
            acc = bytearray(payload)
            while True:
                nxt = self._read_ws_frame()
                if nxt is None:
                    return None
                nop, npay = nxt
                acc.extend(npay)
                if nop == 0x0:
                    # Wait until FIN handled cleanly; simplified for text fragments
                    if len(npay) == 0:
                        break
                    break
            return opcode, bytes(acc)
        return opcode, payload

    def _write_raw(self, payload: bytes):
        with self._tx_lock:
            if not self._sock or not self.connected:
                raise ConnectionError("WebSocket proxy not connected")
            self._sock.sendall(self._encode_client_frame(payload, opcode=0x1))

    def connect(self, ip: str, timeout: float = 2.5) -> Tuple[bool, str]:
        ip = (ip or "192.168.8.109").strip()
        if self.connected and self.ip == ip:
            return True, f"WebSocket proxy already connected to {ip}:{self.port}"
        self.disconnect()
        self.ip = ip
        self.connecting = True
        self._stop_ev.clear()

        candidates = [
            (80, "/?independent_session=1", "arduino"),
            (81, "/", "arduino"),
            (80, "/ws", "arduino"),
            (80, "/", None),
        ]
        last_err = "Connection failed"
        for port, path, proto in candidates:
            sock = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(timeout)
                sock.connect((ip, port))
                key = base64.b64encode(os.urandom(16)).decode("ascii")
                headers = [
                    f"GET {path} HTTP/1.1",
                    f"Host: {ip}:{port}",
                    "Upgrade: websocket",
                    "Connection: Upgrade",
                    f"Sec-WebSocket-Key: {key}",
                    "Sec-WebSocket-Version: 13",
                ]
                if proto:
                    headers.append(f"Sec-WebSocket-Protocol: {proto}")
                req = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8")
                sock.sendall(req)

                raw_hdr = bytearray()
                while b"\r\n\r\n" not in raw_hdr and len(raw_hdr) < 8192:
                    chunk = sock.recv(2048)
                    if not chunk:
                        break
                    raw_hdr.extend(chunk)
                idx = raw_hdr.find(b"\r\n\r\n")
                if idx < 0:
                    raise RuntimeError("Incomplete HTTP upgrade response")
                hdr_txt = raw_hdr[:idx].decode("latin1", errors="replace")
                trailing = raw_hdr[idx + 4:]
                if "101" not in hdr_txt.splitlines()[0]:
                    raise RuntimeError(f"Handshake rejected ({hdr_txt.splitlines()[0]})")

                expected_acc = base64.b64encode(
                    hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                ).decode("ascii")
                m_acc = re.search(r"Sec-WebSocket-Accept:\s*([^\r\n]+)", hdr_txt, re.IGNORECASE)
                if m_acc and m_acc.group(1).strip() != expected_acc:
                    raise RuntimeError("Sec-WebSocket-Accept mismatch")

                sock.settimeout(1.0)
                self._sock = sock
                self.port = port
                self.endpoint = path
                self._extra_bytes = bytearray(trailing)
                self.connected = True
                self.connecting = False
                self.last_error = ""
                self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
                self._rx_thread.start()
                self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
                self._poll_thread.start()
                self._emit("console", {"via": "ws", "line": f"[WS Proxy] Connected ws://{ip}:{port}{path}", "ts": time.strftime("%H:%M:%S")})
                try:
                    self._write_raw(b"?")
                except Exception:
                    pass
                return True, f"Connected WS Proxy ws://{ip}:{port}{path}"
            except Exception as e:
                last_err = str(e)
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass

        self.connecting = False
        self.connected = False
        self.last_error = last_err
        return False, f"WebSocket proxy error ({ip}): {last_err}"

    def _rx_loop(self):
        while not self._stop_ev.is_set() and self._sock:
            try:
                frame = self._read_ws_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:  # Close
                    break
                elif opcode == 0x9:  # Ping -> Pong
                    with self._tx_lock:
                        if self._sock:
                            self._sock.sendall(self._encode_client_frame(payload, opcode=0xA))
                elif opcode in (0x1, 0x2, 0x0):
                    txt = payload.decode("utf-8", errors="replace")
                    if txt.rstrip().endswith(">") and not txt.endswith(("\n", "\r")):
                        txt += "\n"
                    self._feed_text(txt, key_ip=self.ip)
            except socket.timeout:
                continue
            except Exception as e:
                self.last_error = str(e)
                break
        self.connected = False
        self.state = "Offline"
        self._emit("console", {"via": "ws", "line": "[WS Proxy] Disconnected", "ts": time.strftime("%H:%M:%S")})
        self._emit("status_tick", {"via": "ws", "state": "Offline", "online": False})

    def _poll_loop(self):
        while not self._stop_ev.is_set() and self.connected:
            try:
                self._write_raw(b"?")
            except Exception:
                break
            self._stop_ev.wait(0.45)

    def disconnect(self):
        self._stop_ev.set()
        self.connected = False
        with self._tx_lock:
            if self._sock:
                try:
                    self._sock.sendall(self._encode_client_frame(b"", opcode=0x8))
                except Exception:
                    pass
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
        self.state = "Offline"


class CNCSerialBridge(_BaseGrblLink):
    """Option 1: Persistent Python USB Serial bridge to FluidNC / Grbl controller."""

    link_name = "usb"

    def __init__(self, on_event=None):
        super().__init__(on_event=on_event)
        self.port_path = ""
        self.baudrate = 115200
        self._serial: Optional[_RawSerialPort] = None
        self._rx_thread: Optional[threading.Thread] = None
        self._poll_thread: Optional[threading.Thread] = None

    def _write_raw(self, payload: bytes):
        if not self._serial or not self._serial.is_open:
            raise ConnectionError("USB Serial port not open")
        self._serial.write(payload)

    @staticmethod
    def resolve_cnc_port(requested: str = "auto") -> Optional[str]:
        if requested and requested != "auto":
            return requested if os.path.exists(requested) else None
        ports = list_cnc_usb_ports()
        for p in ports:
            if p.get("is_cnc"):
                return p["device"]
        return ports[0]["device"] if ports else None

    def connect(self, port: str = "auto", baudrate: int = 115200) -> Tuple[bool, str]:
        resolved = self.resolve_cnc_port(port)
        if not resolved:
            self.last_error = "No CNC USB serial port found (/dev/ttyUSB* or /dev/ttyACM*)"
            return False, self.last_error

        baud = int(baudrate or 115200)
        if self.connected and self.port_path == resolved and self.baudrate == baud:
            return True, f"USB Serial already connected on {resolved} @ {baud}"

        self.disconnect()
        self.connecting = True
        self._stop_ev.clear()
        try:
            self._serial = _RawSerialPort(resolved, baudrate=baud, timeout=0.12)
            self.port_path = resolved
            self.baudrate = baud
            self.connected = True
            self.connecting = False
            self.last_error = ""
            self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
            self._rx_thread.start()
            self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._poll_thread.start()
            self._emit("console", {"via": "usb", "line": f"[USB Bridge] Opened {resolved} @ {baud}", "ts": time.strftime("%H:%M:%S")})
            time.sleep(0.15)
            try:
                self._write_raw(b"\r\n?")
            except Exception:
                pass
            return True, f"Connected USB Serial {resolved} @ {baud}"
        except Exception as e:
            self.connecting = False
            self.connected = False
            self.last_error = str(e)
            return False, f"USB Serial failed on {resolved}: {e}"

    def _rx_loop(self):
        while not self._stop_ev.is_set() and self._serial and self._serial.is_open:
            try:
                data = self._serial.read(1024, timeout=0.12)
                if data:
                    self._feed_text(data.decode("utf-8", errors="replace"), key_ip="usb")
            except Exception as e:
                self.last_error = str(e)
                break
        self.connected = False
        self.state = "Offline"
        self._emit("console", {"via": "usb", "line": "[USB Bridge] Disconnected", "ts": time.strftime("%H:%M:%S")})
        self._emit("status_tick", {"via": "usb", "state": "Offline", "online": False})

    def _poll_loop(self):
        while not self._stop_ev.is_set() and self.connected:
            try:
                self._write_raw(b"M114\n" if self.dialect == "marlin" else b"?")
            except Exception:
                break
            self._stop_ev.wait(0.45 if self.dialect == "marlin" else 0.30)

    def disconnect(self):
        self._stop_ev.set()
        self.connected = False
        if self._serial:
            self._serial.close()
            self._serial = None
        self.state = "Offline"


class CNCTcpSocketBridge(_BaseGrblLink):
    """Persistent raw TCP socket bridge for grblHAL Ethernet, Telnet CNC, and Marlin TCP bridges."""

    link_name = "tcp"

    def __init__(self, on_event=None, dialect: str = "grbl"):
        super().__init__(on_event=on_event, dialect=dialect)
        self.ip = "192.168.8.109"
        self.port = 23
        self._sock: Optional[socket.socket] = None
        self._tx_lock = threading.Lock()
        self._rx_thread: Optional[threading.Thread] = None
        self._poll_thread: Optional[threading.Thread] = None

    def _write_raw(self, payload: bytes):
        with self._tx_lock:
            if not self._sock or not self.connected:
                raise ConnectionError("TCP socket bridge not connected")
            self._sock.sendall(payload)

    def connect(self, ip: str, port: int = 23, timeout: float = 2.5, dialect: Optional[str] = None) -> Tuple[bool, str]:
        ip = (ip or "192.168.8.109").strip()
        port = int(port or 23)
        if dialect:
            self.set_dialect(dialect)
        if self.connected and self.ip == ip and self.port == port:
            return True, f"TCP bridge already connected to {ip}:{port}"
        self.disconnect()
        self.ip = ip
        self.port = port
        self.connecting = True
        self._stop_ev.clear()
        try:
            sock = socket.create_connection((ip, port), timeout=timeout)
            sock.settimeout(0.35)
            self._sock = sock
            self.connected = True
            self.connecting = False
            self.last_error = ""
            self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
            self._rx_thread.start()
            self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._poll_thread.start()
            self._emit("console", {"via": "tcp", "line": f"[TCP Bridge] Connected to {ip}:{port} ({self.dialect})", "ts": time.strftime("%H:%M:%S")})
            try:
                self._write_raw(b"M115\n" if self.dialect == "marlin" else b"\r\n?")
            except Exception:
                pass
            return True, f"Connected TCP {ip}:{port}"
        except Exception as e:
            self.connecting = False
            self.connected = False
            self.last_error = str(e)
            return False, f"TCP failed on {ip}:{port}: {e}"

    def _rx_loop(self):
        while not self._stop_ev.is_set() and self._sock:
            try:
                data = self._sock.recv(2048)
                if not data:
                    break
                self._feed_text(data.decode("utf-8", errors="replace"), key_ip=f"{self.ip}:{self.port}")
            except socket.timeout:
                continue
            except Exception as e:
                self.last_error = str(e)
                break
        self.connected = False
        self.state = "Offline"
        self._emit("console", {"via": "tcp", "line": "[TCP Bridge] Disconnected", "ts": time.strftime("%H:%M:%S")})
        self._emit("status_tick", {"via": "tcp", "state": "Offline", "online": False})

    def _poll_loop(self):
        while not self._stop_ev.is_set() and self.connected:
            try:
                self._write_raw(b"M114\n" if self.dialect == "marlin" else b"?")
            except Exception:
                break
            self._stop_ev.wait(0.5 if self.dialect == "marlin" else 0.45)

    def disconnect(self):
        self._stop_ev.set()
        self.connected = False
        with self._tx_lock:
            if self._sock:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
        self.state = "Offline"


class KlipperMoonrakerBridge:
    """HTTP bridge for Klipper firmware via Moonraker REST API (default port 7125)."""

    link_name = "http"

    def __init__(self, on_event=None):
        self._on_event = on_event
        self.ip = "127.0.0.1"
        self.port = 7125
        self.connected = False
        self.connecting = False
        self.last_error = ""
        self.status_text = ""
        self.state = "Offline"
        self.mpos: Optional[List[float]] = None
        self.wpos: Optional[List[float]] = None
        self.sd_mounted: Optional[bool] = True
        self._stop_ev = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None

    def _emit(self, event_type: str, payload: Dict[str, Any]):
        if self._on_event:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def _base_url(self) -> str:
        return f"http://{self.ip}:{self.port}"

    def _query_moonraker_status(self, timeout: float = 2.0) -> Tuple[bool, str]:
        url = f"{self._base_url()}/printer/objects/query?toolhead&gcode_move&print_stats"
        req = urllib.request.Request(url, headers={"User-Agent": "KiBlocksPCBFab/3.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
        st_obj = (raw.get("result") or {}).get("status") or {}
        th = st_obj.get("toolhead") or {}
        gm = st_obj.get("gcode_move") or {}
        ps = st_obj.get("print_stats") or {}
        pos = th.get("position") or gm.get("position")
        gpos = gm.get("gcode_position") or pos
        p_state = str(ps.get("state") or "standby").lower()
        state_map = {"printing": "Run", "paused": "Hold", "error": "Alarm", "standby": "Idle", "complete": "Idle"}
        mapped = state_map.get(p_state, "Idle")
        self.state = mapped
        if isinstance(pos, list) and len(pos) >= 3:
            self.mpos = [round(float(pos[0]), 3), round(float(pos[1]), 3), round(float(pos[2]), 3)]
        if isinstance(gpos, list) and len(gpos) >= 3:
            self.wpos = [round(float(gpos[0]), 3), round(float(gpos[1]), 3), round(float(gpos[2]), 3)]
        self.status_text = f"Klipper ({mapped})"
        return True, self.status_text

    def connect(self, ip: str, port: int = 7125, timeout: float = 2.5) -> Tuple[bool, str]:
        self.ip = (ip or "127.0.0.1").strip()
        self.port = int(port or 7125)
        self.disconnect()
        self._stop_ev.clear()
        self.connecting = True
        try:
            ok, msg = self._query_moonraker_status(timeout=timeout)
            self.connected = ok
            self.connecting = False
            self.last_error = ""
            self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._poll_thread.start()
            self._emit("console", {"via": "http", "line": f"[Klipper/Moonraker] Connected to {self.ip}:{self.port}", "ts": time.strftime("%H:%M:%S")})
            return True, f"Connected Klipper/Moonraker {self.ip}:{self.port}"
        except Exception as e:
            self.connecting = False
            self.connected = False
            self.state = "Offline"
            self.last_error = str(e)
            return False, f"Moonraker failed on {self.ip}:{self.port}: {e}"

    def _poll_loop(self):
        while not self._stop_ev.is_set() and self.connected:
            try:
                self._query_moonraker_status(timeout=2.0)
                self._emit("status_tick", {
                    "via": "http",
                    "status": self.status_text,
                    "state": self.state,
                    "mpos": self.mpos,
                    "wpos": self.wpos,
                })
            except Exception as e:
                self.last_error = str(e)
                self.connected = False
                self.state = "Offline"
                break
            self._stop_ev.wait(0.75)

    def disconnect(self):
        self._stop_ev.set()
        self.connected = False
        self.state = "Offline"

    def send_realtime(self, rt_cmd: str) -> Tuple[bool, str]:
        if rt_cmd == "?":
            try:
                return self._query_moonraker_status(timeout=2.0)
            except Exception as e:
                return False, str(e)
        if rt_cmd == "\x18":
            try:
                req = urllib.request.Request(f"{self._base_url()}/printer/emergency_stop", method="POST", data=b"")
                urllib.request.urlopen(req, timeout=3.0).close()
                return True, "Sent Klipper emergency_stop"
            except Exception as e:
                return False, str(e)
        if rt_cmd in ("!", "\x85"):
            return self.send_command("PAUSE")
        if rt_cmd == "~":
            return self.send_command("RESUME")
        return True, f"Ignored realtime {repr(rt_cmd)}"

    def send_command(self, cmd: str, timeout: float = 15.0, expect_probe: bool = False) -> Tuple[bool, str]:
        cmd_clean = (cmd or "").strip()
        if not cmd_clean:
            return True, "ok"
        if cmd_clean == "\x85" or cmd_clean.upper() in ("JOG_CANCEL", "STOP_JOG", "STOP_MOVE"):
            return self.send_realtime("!")
        if cmd_clean in _GRBL_REALTIME_CMDS:
            return self.send_realtime(cmd_clean)
        upper = cmd_clean.upper()
        if upper == "$H":
            cmd_clean = "G28"
        elif upper == "$X":
            cmd_clean = "FIRMWARE_RESTART"
        elif upper in ("G4 P0", "G4P0"):
            cmd_clean = "M400"
        eff_timeout = max(timeout, 45.0 if upper.startswith(("$H", "G28")) or "G38." in upper else 10.0)
        try:
            body = json.dumps({"script": cmd_clean}).encode("utf-8")
            req = urllib.request.Request(
                f"{self._base_url()}/printer/gcode/script",
                method="POST",
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": "KiBlocksPCBFab/3.0"},
            )
            with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                self._emit("console", {"via": "http", "line": f"[Klipper] {cmd_clean}", "ts": time.strftime("%H:%M:%S")})
                return (resp.status == 200), "ok"
        except Exception as e:
            return False, str(e)

    def upload_gcode(self, filename: str, content: bytes, timeout: float = 20.0) -> Tuple[bool, str]:
        boundary = f"----KiBlocksMoonraker{int(time.time() * 1000)}"
        safe_fn = os.path.basename(filename or "job.gcode")
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{safe_fn}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"{self._base_url()}/server/files/upload",
            data=body,
            method="POST",
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return (200 <= resp.status < 300), f"Uploaded {safe_fn} to Klipper ({resp.status})"
        except Exception as e:
            return False, str(e)


def _http_probe_fluidnc(ip: str, timeout: float = 1.6) -> Tuple[bool, str]:
    try:
        url = f"http://{ip}/command?plain=%3F"
        req = urllib.request.Request(url, headers={"User-Agent": "PCBPanelizer/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace").strip()
            return True, text or "Online"
    except Exception:
        try:
            req = urllib.request.Request(f"http://{ip}/", headers={"User-Agent": "PCBPanelizer/2.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return (resp.status == 200), "HTTP 200 OK"
        except Exception as e:
            return False, str(e)


class CNCBridgeManager:
    """Unified multi-firmware controller bridge supporting FluidNC, GRBL/grblHAL, Marlin CNC, and Klipper."""

    def __init__(
        self,
        machine_id: str = "MCH-0001",
        name: str = "Primary CNC Machine",
        firmware: str = "fluidnc",
        transport_mode: str = "auto",
        ip: str = "192.168.8.109",
        net_port: int = 80,
        serial_port: str = "auto",
        baudrate: int = 115200,
        work_area: Optional[Dict[str, Any]] = None,
        z_probe: Optional[Dict[str, Any]] = None,
    ):
        self.machine_id = machine_id or "MCH-0001"
        self.name = name or "Primary CNC Machine"
        self.firmware = (firmware or "fluidnc").lower().strip()
        self.transport_mode = (transport_mode or "auto").lower().strip()
        self.ip = (ip or "192.168.8.109").strip()
        self.net_port = int(net_port or self._default_port_for_fw(self.firmware))
        self.serial_port = serial_port or "auto"
        self.baudrate = int(baudrate or 115200)
        self.work_area: Dict[str, Any] = dict(work_area or {})
        self.z_probe: Dict[str, Any] = dict(z_probe or {})
        dialect = "marlin" if self.firmware == "marlin" else "grbl"
        self.ws_bridge = CNCWebSocketBridge(on_event=self._on_link_event)
        self.usb_bridge = CNCSerialBridge(on_event=self._on_link_event)
        self.usb_bridge.set_dialect(dialect)
        self.tcp_bridge = CNCTcpSocketBridge(on_event=self._on_link_event, dialect=dialect)
        self.klipper_bridge = KlipperMoonrakerBridge(on_event=self._on_link_event)
        self._sse_lock = threading.Lock()
        self._sse_clients: List[queue.Queue] = []
        self._console_tail: List[Dict[str, str]] = []
        self._stream_lock = threading.RLock()
        self._stream_session: Dict[str, Any] = {
            "active": False,
            "machine_id": self.machine_id,
            "state": "idle",  # idle | running | waiting_confirm | done | aborted | error
            "ip": self.ip,
            "via": "none",
            "filename": "",
            "is_macro": False,
            "sent": 0,
            "total": 0,
            "current_cmd": "",
            "started_at": 0.0,
            "prompt": "",
            "message": "",
            "abort": False,
            "event": None,
        }

    @staticmethod
    def _default_port_for_fw(firmware: str) -> int:
        return {"fluidnc": 80, "grbl": 23, "marlin": 23, "klipper": 7125}.get((firmware or "fluidnc").lower(), 80)

    def _capabilities(self) -> Dict[str, Any]:
        fw = self.firmware
        return {
            "sd_upload": fw in ("fluidnc", "klipper"),
            "ws": fw == "fluidnc",
            "usb": fw in ("fluidnc", "grbl", "marlin"),
            "tcp": fw in ("fluidnc", "grbl", "marlin"),
            "http": fw in ("fluidnc", "klipper"),
        }

    def configure(self, profile: Dict[str, Any]):
        """Apply saved machine profile settings without tearing down matching active connections."""
        if not isinstance(profile, dict):
            return
        if profile.get("machine_id") or profile.get("_id"):
            self.machine_id = str(profile.get("machine_id") or profile.get("_id"))
        if profile.get("name"):
            self.name = str(profile["name"])
        if profile.get("firmware"):
            self.firmware = str(profile["firmware"]).lower().strip()
        if profile.get("transport"):
            self.transport_mode = str(profile["transport"]).lower().strip()
        if profile.get("host") is not None or profile.get("ip") is not None:
            cand_ip = str(profile.get("host") if profile.get("host") is not None else profile.get("ip")).strip()
            if cand_ip:
                self.ip = cand_ip
        if profile.get("net_port") is not None:
            self.net_port = int(profile.get("net_port") or self._default_port_for_fw(self.firmware))
        if profile.get("serial_port") is not None:
            self.serial_port = str(profile["serial_port"] or "auto").strip()
        if profile.get("baudrate") is not None:
            self.baudrate = int(profile.get("baudrate") or 115200)
        if isinstance(profile.get("work_area"), dict):
            self.work_area = dict(profile["work_area"])
        if isinstance(profile.get("z_probe"), dict):
            self.z_probe = dict(profile["z_probe"])
        dialect = "marlin" if self.firmware == "marlin" else "grbl"
        self.usb_bridge.set_dialect(dialect)
        self.tcp_bridge.set_dialect(dialect)

    def load_from_ui_config(self):
        ucfg = load_ui_config()
        self.transport_mode = str(ucfg.get("cnc_transport", "auto") or "auto").lower()
        self.serial_port = str(ucfg.get("cnc_serial_port", "auto") or "auto")
        self.baudrate = int(ucfg.get("cnc_baudrate", 115200) or 115200)

    def subscribe_sse(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=64)
        with self._sse_lock:
            self._sse_clients.append(q)
        return q

    def unsubscribe_sse(self, q: queue.Queue):
        with self._sse_lock:
            if q in self._sse_clients:
                self._sse_clients.remove(q)

    def _broadcast(self, event_name: str, payload: Dict[str, Any]):
        msg = (event_name, json.dumps(payload))
        with self._sse_lock:
            dead = []
            for q in self._sse_clients:
                try:
                    if q.full():
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
            for q in dead:
                if q in self._sse_clients:
                    self._sse_clients.remove(q)

    def _on_link_event(self, event_type: str, payload: Dict[str, Any]):
        enriched = {"machine_id": self.machine_id, **payload}
        if event_type == "console":
            self._console_tail.append(enriched)
            if len(self._console_tail) > 60:
                self._console_tail = self._console_tail[-60:]
            self._broadcast("console", enriched)
        elif event_type == "status_tick":
            self._broadcast("status", self.get_status_snapshot(probe_if_idle=False))

    def disconnect(self) -> Tuple[bool, str, Dict[str, Any]]:
        return self.connect(action="disconnect")

    def _disconnect_all_links(self):
        self.usb_bridge.disconnect()
        self.ws_bridge.disconnect()
        self.tcp_bridge.disconnect()
        self.klipper_bridge.disconnect()

    def _resolve_active_link(self):
        fw = self.firmware
        mode = self.transport_mode
        if fw == "klipper":
            return self.klipper_bridge if self.klipper_bridge.connected else None
        if mode == "usb":
            return self.usb_bridge if self.usb_bridge.connected else None
        if mode == "ws" and fw == "fluidnc":
            return self.ws_bridge if self.ws_bridge.connected else None
        if mode in ("tcp", "telnet"):
            return self.tcp_bridge if self.tcp_bridge.connected else None
        if self.usb_bridge.connected:
            return self.usb_bridge
        if fw == "fluidnc" and self.ws_bridge.connected:
            return self.ws_bridge
        if self.tcp_bridge.connected:
            return self.tcp_bridge
        if self.klipper_bridge.connected:
            return self.klipper_bridge
        return None

    def connect(
        self,
        transport: Optional[str] = None,
        ip: Optional[str] = None,
        serial_port: Optional[str] = None,
        baudrate: Optional[int] = None,
        action: str = "connect",
        firmware: Optional[str] = None,
        net_port: Optional[int] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        if firmware is not None and firmware.strip():
            self.firmware = str(firmware).lower().strip()
        if transport is not None:
            self.transport_mode = str(transport).lower().strip() or "auto"
        if ip is not None and ip.strip():
            self.ip = ip.strip()
        if net_port is not None:
            self.net_port = int(net_port or self._default_port_for_fw(self.firmware))
        if serial_port is not None and serial_port.strip():
            self.serial_port = serial_port.strip()
        if baudrate is not None:
            self.baudrate = int(baudrate)

        dialect = "marlin" if self.firmware == "marlin" else "grbl"
        self.usb_bridge.set_dialect(dialect)
        self.tcp_bridge.set_dialect(dialect)

        if action == "disconnect":
            self._disconnect_all_links()
            snap = self.get_status_snapshot(probe_if_idle=False)
            self._broadcast("status", snap)
            return True, f"Disconnected {self.name}", snap

        ok, msg = True, f"Configured mode: {self.transport_mode}"
        fw = self.firmware
        if fw == "klipper":
            self.usb_bridge.disconnect()
            self.ws_bridge.disconnect()
            self.tcp_bridge.disconnect()
            ok, msg = self.klipper_bridge.connect(self.ip, port=self.net_port or 7125)
        elif self.transport_mode == "usb":
            self.ws_bridge.disconnect()
            self.tcp_bridge.disconnect()
            self.klipper_bridge.disconnect()
            resolved_dev = self.usb_bridge.resolve_cnc_port(self.serial_port)
            conflict = CNC_POOL.check_serial_conflict(self.machine_id, resolved_dev) if resolved_dev else None
            if conflict:
                ok, msg = False, conflict
            else:
                ok, msg = self.usb_bridge.connect(self.serial_port, self.baudrate)
        elif self.transport_mode == "tcp":
            self.usb_bridge.disconnect()
            self.ws_bridge.disconnect()
            self.klipper_bridge.disconnect()
            t_port = self.net_port if self.net_port not in (80, 7125) else 23
            ok, msg = self.tcp_bridge.connect(self.ip, port=t_port, dialect=dialect)
        elif self.transport_mode == "ws" and fw == "fluidnc":
            self.usb_bridge.disconnect()
            self.tcp_bridge.disconnect()
            self.klipper_bridge.disconnect()
            ok, msg = self.ws_bridge.connect(self.ip)
        elif self.transport_mode == "telnet" and fw == "fluidnc":
            self._disconnect_all_links()
            ok, msg = _http_probe_fluidnc(self.ip)
        else:
            # auto mode per firmware
            if fw in ("grbl", "marlin"):
                resolved_dev = self.usb_bridge.resolve_cnc_port(self.serial_port)
                if resolved_dev and not CNC_POOL.check_serial_conflict(self.machine_id, resolved_dev):
                    self.tcp_bridge.disconnect()
                    ok, msg = self.usb_bridge.connect(self.serial_port, self.baudrate)
                else:
                    t_port = self.net_port if self.net_port not in (80, 7125) else 23
                    ok, msg = self.tcp_bridge.connect(self.ip, port=t_port, dialect=dialect)
            else:
                if self.serial_port and self.serial_port != "auto" and os.path.exists(self.serial_port):
                    conflict = CNC_POOL.check_serial_conflict(self.machine_id, self.serial_port)
                    if conflict:
                        ok, msg = False, conflict
                    else:
                        ok, msg = self.usb_bridge.connect(self.serial_port, self.baudrate)
                else:
                    ok, msg = self.ws_bridge.connect(self.ip)
                    if not ok and self.usb_bridge.resolve_cnc_port("auto"):
                        resolved_dev = self.usb_bridge.resolve_cnc_port("auto")
                        if resolved_dev and not CNC_POOL.check_serial_conflict(self.machine_id, resolved_dev):
                            ok, msg = self.usb_bridge.connect("auto", self.baudrate)

        snap = self.get_status_snapshot(probe_if_idle=False)
        self._broadcast("status", snap)
        return ok, msg, snap

    def get_status_snapshot(self, probe_if_idle: bool = True, ip: Optional[str] = None) -> Dict[str, Any]:
        if ip and ip.strip():
            self.ip = ip.strip()
        link = self._resolve_active_link()
        base_meta = {
            "machine_id": self.machine_id,
            "machine_name": self.name,
            "firmware": self.firmware,
            "net_port": self.net_port,
            "capabilities": self._capabilities(),
        }
        if link is not None:
            return {
                **base_meta,
                "online": link.connected,
                "status": link.status_text or f"Connected ({link.link_name.upper()})",
                "ip": self.ip,
                "state": link.state,
                "mpos": link.mpos,
                "wpos": link.wpos,
                "transport_configured": self.transport_mode,
                "transport_active": link.link_name,
                "ws_connected": self.ws_bridge.connected,
                "usb_connected": self.usb_bridge.connected,
                "tcp_connected": self.tcp_bridge.connected,
                "klipper_connected": self.klipper_bridge.connected,
                "usb_port": self.usb_bridge.port_path or self.serial_port,
                "baudrate": self.baudrate,
                "sd_mounted": link.sd_mounted,
                "last_error": link.last_error,
                "console_tail": self._console_tail[-12:],
            }

        if probe_if_idle and self.firmware == "fluidnc" and self.transport_mode in ("auto", "ws", "telnet"):
            if self.transport_mode in ("ws", "auto") and not self.ws_bridge.connected:
                self.ws_bridge.connect(self.ip, timeout=1.5)
                if self.ws_bridge.connected:
                    return self.get_status_snapshot(probe_if_idle=False)
            ok, st = _http_probe_fluidnc(self.ip, timeout=1.5)
            parsed = parse_fluidnc_status_line(st, ip=self.ip) if ok else {"state": "Offline", "mpos": None, "wpos": None}
            return {
                **base_meta,
                "online": ok,
                "status": st,
                "ip": self.ip,
                "state": parsed["state"],
                "mpos": parsed["mpos"],
                "wpos": parsed["wpos"],
                "transport_configured": self.transport_mode,
                "transport_active": "http" if ok else "none",
                "ws_connected": False,
                "usb_connected": False,
                "tcp_connected": False,
                "klipper_connected": False,
                "usb_port": self.serial_port,
                "baudrate": self.baudrate,
                "sd_mounted": None,
                "last_error": "" if ok else st,
                "console_tail": self._console_tail[-12:],
            }

        last_err = (
            self.klipper_bridge.last_error if self.firmware == "klipper" else
            self.tcp_bridge.last_error if self.transport_mode == "tcp" else
            self.usb_bridge.last_error if self.transport_mode == "usb" else
            self.ws_bridge.last_error
        )
        return {
            **base_meta,
            "online": False,
            "status": "Offline",
            "ip": self.ip,
            "state": "Offline",
            "mpos": None,
            "wpos": None,
            "transport_configured": self.transport_mode,
            "transport_active": "none",
            "ws_connected": self.ws_bridge.connected,
            "usb_connected": self.usb_bridge.connected,
            "tcp_connected": self.tcp_bridge.connected,
            "klipper_connected": self.klipper_bridge.connected,
            "usb_port": self.usb_bridge.port_path or self.serial_port,
            "baudrate": self.baudrate,
            "sd_mounted": None,
            "last_error": last_err,
            "console_tail": self._console_tail[-12:],
        }

    def send_command(self, ip: str, cmd: str, timeout: float = 5.0, expect_probe: bool = False) -> Tuple[bool, str]:
        if ip and ip.strip():
            self.ip = ip.strip()
        is_raw_jog_cancel = (cmd == "\x85")
        cmd_clean = "\x85" if is_raw_jog_cancel else (cmd or "").strip()
        link = self._resolve_active_link()
        if link is None:
            if self.firmware == "klipper":
                self.klipper_bridge.connect(self.ip, port=self.net_port or 7125, timeout=2.0)
                link = self._resolve_active_link()
            elif self.transport_mode == "usb":
                self.usb_bridge.connect(self.serial_port, self.baudrate)
                link = self._resolve_active_link()
            elif self.transport_mode == "tcp":
                t_port = self.net_port if self.net_port not in (80, 7125) else 23
                self.tcp_bridge.connect(self.ip, port=t_port)
                link = self._resolve_active_link()
            elif self.firmware == "fluidnc" and self.transport_mode in ("ws", "auto"):
                self.ws_bridge.connect(self.ip, timeout=2.0)
                link = self._resolve_active_link()

        if link is not None:
            return link.send_command(cmd_clean, timeout=timeout, expect_probe=expect_probe)

        if self.firmware != "fluidnc" or self.transport_mode in ("usb", "tcp"):
            snap = self.get_status_snapshot(probe_if_idle=False)
            return False, snap.get("last_error") or f"{self.name} ({self.firmware}) not connected"

        upper_cmd = cmd_clean.upper() if not is_raw_jog_cancel else "JOG_CANCEL"
        if upper_cmd in ("JOG_CANCEL", "STOP_JOG"):
            wire_bytes = b"\x85"
            encoded = urllib.parse.quote_from_bytes(wire_bytes)
        elif upper_cmd == "STOP_MOVE":
            wire_bytes = b"!"
            encoded = urllib.parse.quote_from_bytes(wire_bytes)
        else:
            wire_bytes = (cmd_clean + "\n").encode("utf-8")
            encoded = urllib.parse.quote(cmd_clean)

        # HTTP /command?plain=... then Telnet :23 fallback
        is_long = upper_cmd.startswith("$H") or "G38." in upper_cmd
        eff_timeout = max(timeout, 45.0 if is_long else 5.0)
        try:
            url = f"http://{self.ip}/command?plain={encoded}"
            req = urllib.request.Request(url, headers={"User-Agent": "PCBPanelizer/2.0"})
            with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                return True, resp.read().decode("utf-8", errors="replace").strip()
        except Exception:
            try:
                with socket.create_connection((self.ip, 23), timeout=eff_timeout) as s:
                    s.settimeout(eff_timeout)
                    s.sendall(wire_bytes)
                    if wire_bytes in (b"\x85", b"!"):
                        return True, f"Sent {'Jog Cancel (0x85)' if wire_bytes == b'\x85' else 'Feed Hold (!)'} via Telnet"
                    buf = ""
                    t0 = time.time()
                    while time.time() - t0 < eff_timeout:
                        chunk = s.recv(1024).decode("utf-8", errors="replace")
                        if not chunk:
                            break
                        buf += chunk
                        if "ok" in buf or "error:" in buf or "ALARM:" in buf:
                            break
                    if "error:" in buf or "ALARM:" in buf:
                        return False, buf.strip()
                    return True, buf.strip() or "ok"
            except Exception as e:
                return False, str(e)

    def get_stream_snapshot(self) -> Dict[str, Any]:
        with self._stream_lock:
            return {k: v for k, v in self._stream_session.items() if k != "event"}

    def _get_machine_safe_limits(self) -> Tuple[float, float]:
        """Return (bed_travel_x_mm, x_switch_backoff_threshold_mm) from machine profile or manufacture_config.json."""
        bed_x = float((self.work_area or {}).get("bed_travel_x_mm", 275.0))
        sw_x = float((self.z_probe or {}).get("x_mm", 272.001))
        if not self.work_area and os.path.exists("manufacture_config.json"):
            try:
                with open("manufacture_config.json", "r", encoding="utf-8") as cf:
                    cfg = json.load(cf)
                bed_x = float(cfg.get("cnc_limits", {}).get("bed_travel_x_mm", bed_x))
                sw_x = float(cfg.get("guides_and_fixturing", {}).get("z_probe_limit_switch", {}).get("x_mm", sw_x))
            except Exception:
                pass
        threshold_x = min(bed_x - 12.0, sw_x - 5.0)
        return bed_x, threshold_x

    def _safe_start_prefix_lines(self, link: Optional[Any], filename: str = "") -> List[Tuple[str, str]]:
        """
        Ensure Z pulls to machine top safe Z=10mm before motion, and back off X-10mm
        relatively if currently near X-max / limit switch (e.g. X275 tool-change park).
        """
        prefix: List[Tuple[str, str]] = [("G21", ""), ("G90", ""), ("G53 G0 Z10.000", "")]
        if filename == "change_tool.gcode":
            return prefix
        mpos = link.mpos if link is not None else None
        if mpos is None:
            snap = self.get_status_snapshot(probe_if_idle=False)
            mpos = snap.get("mpos")
        _, threshold_x = self._get_machine_safe_limits()
        if isinstance(mpos, (list, tuple)) and len(mpos) >= 1 and float(mpos[0]) >= threshold_x:
            prefix.extend([("G91", ""), ("G0 X-10.000", ""), ("G90", "")])
        return prefix

    def start_stream_session(self, ip: str, gcode_text: str, filename: str = "", is_macro: bool = False) -> Dict[str, Any]:
        if ip and ip.strip():
            self.ip = ip.strip()
        parsed_lines: List[Tuple[str, str]] = []
        pending_msg = ""
        for raw in gcode_text.splitlines():
            code = raw.split(";")[0].strip()
            if not code:
                continue
            m_msg = re.match(r"^\(\s*MSG\s*,\s*(.+)\s*\)$", code, re.IGNORECASE)
            if m_msg:
                pending_msg = m_msg.group(1).strip()
                continue
            base_cmd = _strip_gcode_parens(code).strip().upper()
            if not base_cmd:
                continue
            if base_cmd in ("M0", "M00", "M1", "M01"):
                if not pending_msg:
                    pending_msg = _extract_gcode_paren_comment(code)
                norm_cmd = "M0" if base_cmd in ("M0", "M00") else "M1"
                parsed_lines.append((norm_cmd, pending_msg))
                pending_msg = ""
            else:
                parsed_lines.append((_flatten_gcode_inline_comments(code), ""))

        if not parsed_lines:
            return {"success": False, "error": "No executable G-code lines found"}

        link = self._resolve_active_link()
        if link is None:
            if self.firmware == "klipper":
                self.klipper_bridge.connect(self.ip, port=self.net_port or 7125, timeout=2.0)
                link = self._resolve_active_link()
            elif self.transport_mode == "usb":
                self.usb_bridge.connect(self.serial_port, self.baudrate)
                link = self._resolve_active_link()
            elif self.transport_mode == "tcp":
                t_port = self.net_port if self.net_port not in (80, 7125) else 23
                self.tcp_bridge.connect(self.ip, port=t_port)
                link = self._resolve_active_link()
            elif self.firmware == "fluidnc" and self.transport_mode in ("ws", "auto"):
                self.ws_bridge.connect(self.ip, timeout=2.0)
                link = self._resolve_active_link()

        via = link.link_name if link is not None else "telnet"
        if link is None and (self.firmware != "fluidnc" or self.transport_mode in ("usb", "tcp")):
            snap = self.get_status_snapshot(probe_if_idle=False)
            return {"success": False, "error": snap.get("last_error") or f"{self.name} ({self.firmware}) not connected"}

        safe_prefix = self._safe_start_prefix_lines(link, filename=filename)
        parsed_lines = safe_prefix + parsed_lines

        ev = threading.Event()
        with self._stream_lock:
            if self._stream_session.get("active") and self._stream_session.get("event"):
                self._stream_session["abort"] = True
                self._stream_session["event"].set()
            self._stream_session.update({
                "active": True,
                "state": "running",
                "ip": self.ip,
                "via": via,
                "filename": filename,
                "is_macro": bool(is_macro),
                "sent": 0,
                "total": len(parsed_lines),
                "current_cmd": parsed_lines[0][0] if parsed_lines else "",
                "started_at": time.time(),
                "prompt": "",
                "message": f"Streaming {filename or 'G-code'} via {via.upper()}...",
                "abort": False,
                "event": ev,
            })
        self._broadcast("stream", self.get_stream_snapshot())

        def _worker():
            telnet_sock = None
            try:
                if link is None:
                    telnet_sock = socket.create_connection((self.ip, 23), timeout=15.0)
                    telnet_sock.settimeout(20.0)

                def _send_one(line_cmd: str) -> Tuple[bool, str]:
                    if link is not None:
                        return link.send_command(line_cmd, timeout=120.0)
                    assert telnet_sock is not None
                    telnet_sock.sendall((line_cmd + "\n").encode("utf-8"))
                    buf = ""
                    t0 = time.time()
                    while time.time() - t0 < 120.0:
                        chunk = telnet_sock.recv(1024).decode("utf-8", errors="replace")
                        if not chunk:
                            break
                        buf += chunk
                        if "error:" in buf or "ALARM:" in buf:
                            return False, buf.strip()
                        if "ok" in buf:
                            return True, buf.strip()
                    return False, "Telnet timeout waiting for ok"

                last_bcast_ts = 0.0
                for idx, (cmd, msg_txt) in enumerate(parsed_lines):
                    with self._stream_lock:
                        if self._stream_session["abort"]:
                            break
                        self._stream_session["current_cmd"] = cmd

                    if cmd.upper() in ("M0", "M1"):
                        # Drain FluidNC planner buffer via G4 P0 instead of raw M0,
                        # because FluidNC withholds M0 'ok' until Cycle Start (~).
                        ok_sync, sync_reply = _send_one("G4 P0")
                        if not ok_sync:
                            with self._stream_lock:
                                if not self._stream_session["abort"]:
                                    self._stream_session["state"] = "error"
                                    self._stream_session["message"] = f"Error before line {idx+1} ({cmd}): {sync_reply}"
                                self._stream_session["active"] = False
                            self._broadcast("stream", self.get_stream_snapshot())
                            return

                        with self._stream_lock:
                            self._stream_session["sent"] = idx + 1
                            if self._stream_session["abort"]:
                                break
                        ev.clear()
                        with self._stream_lock:
                            self._stream_session["state"] = "waiting_confirm"
                            self._stream_session["prompt"] = msg_txt or "Operator pause (M0). Verify tool position & clamps to continue."
                            self._stream_session["message"] = "Paused at M0 — awaiting operator confirmation"
                        self._broadcast("stream", self.get_stream_snapshot())
                        ev.wait()
                        with self._stream_lock:
                            if self._stream_session["abort"]:
                                self._stream_session["active"] = False
                                self._broadcast("stream", self.get_stream_snapshot())
                                return
                        with self._stream_lock:
                            self._stream_session["state"] = "running"
                            self._stream_session["prompt"] = ""
                            self._stream_session["message"] = f"Resumed {filename or 'G-code'}..."
                        self._broadcast("stream", self.get_stream_snapshot())
                        continue

                    ok, reply = _send_one(cmd)
                    if not ok:
                        with self._stream_lock:
                            if not self._stream_session["abort"]:
                                self._stream_session["state"] = "error"
                                self._stream_session["message"] = f"Error at line {idx+1} ({cmd}): {reply}"
                            self._stream_session["active"] = False
                        self._broadcast("stream", self.get_stream_snapshot())
                        return

                    with self._stream_lock:
                        self._stream_session["sent"] = idx + 1
                    now_b = time.time()
                    if idx < 5 or (now_b - last_bcast_ts >= 0.12) or (idx + 1) == len(parsed_lines):
                        last_bcast_ts = now_b
                        self._broadcast("stream", self.get_stream_snapshot())

                with self._stream_lock:
                    if not self._stream_session["abort"]:
                        self._stream_session["state"] = "done"
                        self._stream_session["message"] = f"Completed {len(parsed_lines)} commands via {via.upper()}"
                    self._stream_session["active"] = False
                self._broadcast("stream", self.get_stream_snapshot())
            except Exception as e:
                with self._stream_lock:
                    self._stream_session["state"] = "error"
                    self._stream_session["message"] = f"Stream error: {e}"
                    self._stream_session["active"] = False
                self._broadcast("stream", self.get_stream_snapshot())
            finally:
                if telnet_sock:
                    try:
                        telnet_sock.close()
                    except Exception:
                        pass

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        return {"success": True, "total": len(parsed_lines), "via": via, "is_macro": bool(is_macro)}

    def stream_action(self, action: str, ip: str = "192.168.8.109") -> Dict[str, Any]:
        act = (action or "").lower().strip()
        is_stop = act in ("abort", "stop", "estop")
        with self._stream_lock:
            ev = self._stream_session.get("event")
            active = self._stream_session.get("active", False)
            target_ip = self._stream_session.get("ip") or ip
            if active and ev is not None:
                if is_stop:
                    self._stream_session["abort"] = True
                    self._stream_session["state"] = "aborted"
                    self._stream_session["message"] = (
                        "EMERGENCY STOP (E-STOP) triggered!" if act == "estop"
                        else "Stream stopped by operator"
                    )
                    self._stream_session["active"] = False
                else:
                    self._stream_session["abort"] = False
                    self._stream_session["state"] = "running"
                    self._stream_session["prompt"] = ""
                    self._stream_session["message"] = f"Resumed {self._stream_session.get('filename') or 'G-code'}..."
                ev.set()
                snap = self.get_stream_snapshot()
                self._broadcast("stream", snap)
            else:
                snap = self.get_stream_snapshot()

        if is_stop:
            link = self._resolve_active_link()
            if link is not None:
                link.send_realtime("!")
                time.sleep(0.03)
                link.send_realtime("\x18")
                time.sleep(0.12)
                try:
                    link._write_raw(b"M5\nS0\n")
                except Exception:
                    pass
                return {"success": True, "action": act, "message": "E-Stop / Reset (0x18) + Spindle OFF (M5) sent"}
            self.send_command(target_ip, "!")
            ok, msg = self.send_command(target_ip, "\x18")
            self.send_command(target_ip, "M5")
            return {"success": ok, "action": act, "message": msg}

        if active:
            return {"success": True, "action": act, "stream": snap}
        cmd = "~"
        ok, msg = self.send_command(target_ip, cmd)
        return {"success": ok, "action": act, "message": msg, "stream": snap}


    def upload_gcode(self, filename: str, content: bytes, target: str = "sd", timeout: float = 15.0) -> Tuple[bool, str]:
        """Upload G-code file to machine storage if supported by the machine firmware."""
        if self.firmware == "klipper":
            return self.klipper_bridge.upload_gcode(filename, content, timeout=timeout)
        if self.firmware == "fluidnc":
            return upload_gcode_to_fluidnc(self.ip, filename, content, target=target, timeout=timeout)
        return False, f"File upload not supported on {self.firmware.upper()}; use Run Stream instead."


class MachineBridgePool:
    """Thread-safe pool managing simultaneous live connections across multiple saved CNC machines."""

    def __init__(self):
        self._lock = threading.RLock()
        self._bridges: Dict[str, CNCBridgeManager] = {}
        self.default_machine_id = "MCH-0001"

    def get_default_bridge(self) -> CNCBridgeManager:
        return self.get_bridge(self.default_machine_id)

    def get_bridge(self, machine_id: Optional[str] = None, profile: Optional[Dict[str, Any]] = None) -> CNCBridgeManager:
        mid = str(machine_id or (profile or {}).get("machine_id") or (profile or {}).get("_id") or self.default_machine_id)
        with self._lock:
            br = self._bridges.get(mid)
            if br is None:
                br = CNCBridgeManager(machine_id=mid)
                self._bridges[mid] = br
            if profile is not None:
                br.configure(profile)
            return br

    def get_by_ip(self, ip: str) -> Optional[CNCBridgeManager]:
        clean = (ip or "").strip()
        if not clean:
            return None
        with self._lock:
            for br in self._bridges.values():
                if br.ip == clean:
                    return br
        return None

    def check_serial_conflict(self, requesting_machine_id: str, serial_dev: Optional[str]) -> Optional[str]:
        if not serial_dev:
            return None
        with self._lock:
            for mid, br in self._bridges.items():
                if mid != requesting_machine_id and br.usb_bridge.connected and br.usb_bridge.port_path == serial_dev:
                    return f"Serial port {serial_dev} is already connected by {br.name} ({mid})"
        return None

    def remove_bridge(self, machine_id: str):
        with self._lock:
            br = self._bridges.pop(str(machine_id), None)
            if br is not None:
                try:
                    br.disconnect()
                except Exception:
                    pass

    def all_snapshots(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {mid: br.get_status_snapshot(probe_if_idle=False) for mid, br in self._bridges.items()}


CNC_POOL = MachineBridgePool()
CNC_BRIDGE = CNC_POOL.get_default_bridge()


def _pick_bridge(machine_id: Optional[str] = None, ip: Optional[str] = None) -> CNCBridgeManager:
    if machine_id:
        return CNC_POOL.get_bridge(machine_id)
    if ip:
        found = CNC_POOL.get_by_ip(ip)
        if found is not None:
            return found
    return CNC_BRIDGE


def check_fluidnc_online(ip: str, timeout: float = 2.0, machine_id: Optional[str] = None) -> Tuple[bool, str]:
    """Check CNC controller online via active bridge or HTTP probe."""
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    snap = br.get_status_snapshot(probe_if_idle=True, ip=ip)
    return bool(snap["online"]), str(snap.get("status", "Offline"))


def send_fluidnc_plain_cmd(ip: str, cmd: str, timeout: float = 3.0, machine_id: Optional[str] = None) -> Tuple[bool, str]:
    """Send a single G-code/controller command via the target machine bridge."""
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    return br.send_command(ip, cmd, timeout=timeout)


def stream_gcode_to_fluidnc(ip: str, gcode_text: str, timeout: float = 20.0, machine_id: Optional[str] = None) -> Tuple[bool, str]:
    """Stream G-code line-by-line synchronously over the target machine bridge."""
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    lines = []
    for raw in gcode_text.splitlines():
        line = raw.split(";")[0].strip()
        if not line:
            continue
        base = _strip_gcode_parens(line).strip().upper()
        if not base:
            continue
        if base in ("M0", "M00", "M1", "M01"):
            line = "M400" if br.firmware in ("marlin", "klipper") else "G4 P0"
        else:
            line = _flatten_gcode_inline_comments(line)
        lines.append(line)
    if not lines:
        return False, "No executable G-code lines found"
    sent = 0
    for line in lines:
        ok, msg = br.send_command(ip, line, timeout=timeout)
        if not ok:
            return False, f"Controller error at line {sent + 1} ({line}): {msg}"
        sent += 1
    via = br.get_status_snapshot(probe_if_idle=False).get("transport_active", br.transport_mode)
    return True, f"Streamed {sent} G-code command(s) via {str(via).upper()}"


def start_fluidnc_stream_session(ip: str, gcode_text: str, filename: str = "", is_macro: bool = False, machine_id: Optional[str] = None) -> Dict[str, Any]:
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    return br.start_stream_session(ip, gcode_text, filename=filename, is_macro=is_macro)


def fluidnc_stream_action(action: str, ip: str = "192.168.8.109", machine_id: Optional[str] = None) -> Dict[str, Any]:
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    return br.stream_action(action, ip=ip)


def _resolve_stm32_port(requested_port: str) -> Optional[str]:
    if requested_port and requested_port != "auto" and os.path.exists(requested_port):
        return requested_port
    ports = list_stm32_usb_ports()
    for p in ports:
        if p.get("is_stm32"):
            return p["device"]
    return ports[0]["device"] if ports else None


def send_stm32_usb_payload(port: str, baudrate: int, lines: List[str], timeout: float = 2.0) -> Tuple[bool, str]:
    """Send commands to STM32 USB CDC serial port using _RawSerialPort."""
    resolved = _resolve_stm32_port(port)
    if not resolved:
        return False, "No STM32 USB serial device found (/dev/ttyACM* or /dev/ttyUSB*)"
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    ser = None
    try:
        ser = _RawSerialPort(resolved, baudrate=int(baudrate), timeout=timeout)
        ser.write(payload)
        time.sleep(0.15)
        reply = ser.read(1024, timeout=0.3).decode("utf-8", errors="replace").strip()
        return True, f"Sent {len(lines)} cmd(s) to {resolved}" + (f" -> {reply}" if reply else "")
    except Exception as e:
        return False, f"Serial error on {resolved}: {e}"
    finally:
        if ser:
            ser.close()


def _parse_macro_config_yaml(yaml_path: str) -> Dict[str, Any]:
    """Zero-dependency parser for macros/macro_config.yaml."""
    result: Dict[str, Any] = {"macros": [], "heightmap_defaults": {}}
    if not os.path.isfile(yaml_path):
        return result
    section = None
    cur_item: Optional[Dict[str, Any]] = None
    with open(yaml_path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.split("#")[0].rstrip()
            if not line.strip():
                continue
            stripped = line.strip()
            if stripped == "macros:":
                section = "macros"
                cur_item = None
                continue
            if stripped == "heightmap_defaults:":
                section = "heightmap_defaults"
                cur_item = None
                continue
            if section == "macros":
                if stripped.startswith("- "):
                    cur_item = {}
                    result["macros"].append(cur_item)
                    stripped = stripped[2:].strip()
                if cur_item is not None and ":" in stripped:
                    k, v = stripped.split(":", 1)
                    cur_item[k.strip()] = v.strip().strip('"').strip("'")
            elif section == "heightmap_defaults" and ":" in stripped:
                k, v = stripped.split(":", 1)
                val_s = v.strip().strip('"').strip("'")
                try:
                    val: Any = int(val_s) if "." not in val_s else float(val_s)
                except ValueError:
                    val = val_s
                result["heightmap_defaults"][k.strip()] = val
    return result


def load_macros_catalog(macros_dir: str = "macros") -> Dict[str, Any]:
    """Scan macros/ folder for .gcode/.nc files and merge metadata from macro_config.yaml."""
    os.makedirs(macros_dir, exist_ok=True)
    cfg = _parse_macro_config_yaml(os.path.join(macros_dir, "macro_config.yaml"))
    meta_by_file = {m.get("file"): m for m in cfg.get("macros", []) if m.get("file")}
    macros: List[Dict[str, Any]] = []
    for fname in sorted(os.listdir(macros_dir)):
        if not fname.lower().endswith((".gcode", ".nc", ".ngc", ".tap")):
            continue
        fpath = os.path.join(macros_dir, fname)
        meta = meta_by_file.get(fname, {})
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                lines_cnt = sum(1 for ln in f if ln.strip() and not ln.strip().startswith(";"))
        except Exception:
            lines_cnt = 0
        macros.append({
            "id": meta.get("id") or os.path.splitext(fname)[0],
            "name": meta.get("name") or os.path.splitext(fname)[0].replace("_", " ").title(),
            "file": fname,
            "category": meta.get("category", "custom"),
            "color": meta.get("color", "blue"),
            "description": meta.get("description", "Custom G-code macro"),
            "lines": lines_cnt,
        })
    return {
        "macros": macros,
        "heightmap_defaults": cfg.get("heightmap_defaults", {
            "x_min_mm": 25.0, "x_max_mm": 185.0,
            "y_min_mm": 25.0, "y_max_mm": 130.0,
            "nx": 5, "ny": 4,
            "safe_z_mm": 5.0, "probe_min_z_mm": -3.0, "feed_mm_min": 60.0,
        }),
    }


def load_saved_heightmap(hm_path: str = os.path.join("macros", "bed_heightmap.json")) -> Optional[Dict[str, Any]]:
    if os.path.isfile(hm_path):
        try:
            with open(hm_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _prepare_bridge_safe_start(ip: str, machine_id: Optional[str] = None):
    """Pull Z to machine top 10mm first and back off X-10mm if currently near X-max/limit switch."""
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    _bridge_send_or_raise(ip, "G21", machine_id=machine_id)
    _bridge_send_or_raise(ip, "G90", machine_id=machine_id)
    _bridge_send_or_raise(ip, "G53 G0 Z10.000", machine_id=machine_id)
    snap = br.get_status_snapshot(probe_if_idle=True, ip=ip)
    mpos = snap.get("mpos")
    _, threshold_x = br._get_machine_safe_limits()
    if isinstance(mpos, (list, tuple)) and len(mpos) >= 1 and float(mpos[0]) >= threshold_x:
        _bridge_send_or_raise(ip, "G91", machine_id=machine_id)
        _bridge_send_or_raise(ip, "G0 X-10.000", machine_id=machine_id)
        _bridge_send_or_raise(ip, "G90", machine_id=machine_id)


def _park_bridge_tool_change(ip: str, machine_id: Optional[str] = None):
    """Retract to machine top Z=10mm and park at X max, Y0 tool-change position."""
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    bed_x, _ = br._get_machine_safe_limits()
    _bridge_send_or_raise(ip, "G53 G0 Z10.000", machine_id=machine_id)
    _bridge_send_or_raise(ip, f"G53 G0 X{bed_x:.3f} Y0.000", machine_id=machine_id)


def _bridge_send_or_raise(ip: str, cmd: str, expect_probe: bool = False, machine_id: Optional[str] = None) -> str:
    """Execute a controller command through the resolved machine bridge and raise on controller errors."""
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    ok, reply = br.send_command(ip, cmd, timeout=25.0, expect_probe=expect_probe)
    if not ok:
        raise RuntimeError(f"CNC error on '{cmd}': {reply}")
    return reply


def scan_bed_heightmap(
    ip: str,
    x_min: float = 25.0,
    x_max: float = 185.0,
    y_min: float = 25.0,
    y_max: float = 130.0,
    nx: int = 5,
    ny: int = 4,
    safe_z: float = 5.0,
    probe_min_z: float = -3.0,
    feed: float = 60.0,
    half: str = "front",
    hm_path: str = os.path.join("macros", "bed_heightmap.json"),
    machine_id: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Probe a grid of points on the CNC bed via active bridge (USB Serial / WS Proxy / TCP / Klipper), skipping clamp keep-outs."""
    nx = max(2, min(20, int(nx)))
    ny = max(2, min(20, int(ny)))
    cfg = {}
    if os.path.exists("manufacture_config.json"):
        try:
            with open("manufacture_config.json", "r", encoding="utf-8") as cf:
                cfg = json.load(cf)
        except Exception:
            pass
    br = _pick_bridge(machine_id=machine_id, ip=ip)
    y_split = float((br.work_area or {}).get("y_split_threshold_mm") or cfg.get("cnc_limits", {}).get("y_split_threshold_mm", 145.0))
    bed_y = float((br.work_area or {}).get("bed_travel_y_mm") or cfg.get("cnc_limits", {}).get("bed_travel_y_mm", 170.0))
    hmgr = HolderManager("pcb_holders.json", y_split=y_split, bed_travel_y=bed_y, config=cfg)

    xs = [round(x_min + i * (x_max - x_min) / (nx - 1), 3) for i in range(nx)]
    ys = [round(y_min + j * (y_max - y_min) / (ny - 1), 3) for j in range(ny)]

    points: List[Dict[str, Any]] = []
    valid_zs: List[float] = []

    try:
        _prepare_bridge_safe_start(ip, machine_id=machine_id)

        for j, y in enumerate(ys):
            row_xs = xs if (j % 2 == 0) else list(reversed(xs))
            for x in row_xs:
                is_corner_holder = (x <= 22.0 or x >= 186.0) and (y <= 22.0 or y >= 128.0)
                if is_corner_holder or hmgr.is_bed_point_blocked(x, y, half=half, tool_radius=2.5):
                    points.append({"x": x, "y": y, "z": None, "dz": None, "skipped": True})
                    continue
                _bridge_send_or_raise(ip, f"G0 X{x:.3f} Y{y:.3f}", machine_id=machine_id)
                reply = _bridge_send_or_raise(ip, f"G38.2 Z{probe_min_z:.3f} F{feed:.1f}", expect_probe=True, machine_id=machine_id)
                _bridge_send_or_raise(ip, f"G0 Z{safe_z:.3f}", machine_id=machine_id)
                m = re.search(r"\[PRB:([-0-9.]+),([-0-9.]+),([-0-9.]+):(\d)\]", reply)
                if m and m.group(4) == "1":
                    pz = float(m.group(3))
                    valid_zs.append(pz)
                    points.append({"x": x, "y": y, "z": round(pz, 4), "dz": 0.0, "skipped": False})
                else:
                    points.append({"x": x, "y": y, "z": None, "dz": None, "skipped": False, "error": "No trigger"})

        _park_bridge_tool_change(ip, machine_id=machine_id)
    except Exception as e:
        return False, {"error": str(e)}

    z_ref = (sum(valid_zs) / len(valid_zs)) if valid_zs else 0.0
    for pt in points:
        if pt["z"] is not None:
            pt["dz"] = round(pt["z"] - z_ref, 4)

    result = {
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ip": ip,
        "half": half,
        "x_min": x_min, "x_max": x_max,
        "y_min": y_min, "y_max": y_max,
        "nx": nx, "ny": ny,
        "z_ref": round(z_ref, 4),
        "min_z": round(min(valid_zs), 4) if valid_zs else 0.0,
        "max_z": round(max(valid_zs), 4) if valid_zs else 0.0,
        "range_mm": round(max(valid_zs) - min(valid_zs), 4) if len(valid_zs) >= 2 else 0.0,
        "probed_count": len(valid_zs),
        "points": points,
    }
    os.makedirs(os.path.dirname(hm_path), exist_ok=True)
    with open(hm_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    return True, result


def load_ui_config(cfg_path: str = "ui_config.json") -> Dict[str, Any]:
    default_ui = {
        "touch_probe_enabled": False,
        "show_macros_in_dispatch": True,
        "enable_homing_btn": True,
        "enable_unlock_btn": True,
        "enable_zero_work_btn": True,
        "enable_pcb_z_offset": True,
        "enable_heightmap_leveling": True,
        "pcb_thickness_mm": 1.6,
        "z_switch_above_bed_mm": 5.5,
        "cnc_transport": "auto",
        "cnc_serial_port": "auto",
        "cnc_baudrate": 115200,
    }
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            default_ui.update(data)
        except Exception:
            pass
    return default_ui


def _load_z_switch_xy(cfg_path: str = "manufacture_config.json") -> Tuple[float, float]:
    """Read Z-zero limit switch machine XY coordinates from manufacture_config.json."""
    sx, sy = 272.001, 135.002
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                sw = json.load(f).get("z_probe_limit_switch", {})
            sx = float(sw.get("x_mm", sx))
            sy = float(sw.get("y_mm", sy))
        except Exception:
            pass
    return sx, sy


def _render_switch_probe_macro(
    header_comment: str,
    sx: float,
    sy: float,
    prompt_msg: str,
    datum_z_mm: float,
    datum_comment: str,
    done_msg: str,
) -> str:
    """Render a safe G38.2 Z-limit-switch probing macro in machine XY with incremental Z probing."""
    safe_prompt = _sanitize_gcode_comment_text(prompt_msg)
    safe_done = _sanitize_gcode_comment_text(done_msg)
    return (
        f"{header_comment}"
        "G21 ; Millimeters\n"
        "G90 ; Absolute positioning\n"
        "M5 ; Ensure spindle is off before moving to switch\n"
        "S0 ; Ensure spindle RPM is zero\n"
        "G53 G0 Z10.000 ; Retract spindle to machine top safe Z\n"
        f"G53 G0 X{sx:.3f} Y{sy:.3f} ; Move over fixed Z-Zero limit switch\n"
        f"(MSG, {safe_prompt})\n"
        f"M0 ({safe_prompt})\n"
        "G91 ; Incremental probing moves\n"
        "G38.2 Z-25.000 F80.0 ; Probe down until limit switch triggers\n"
        "G0 Z2.000 ; Back off 2mm\n"
        "G38.2 Z-5.000 F25.0 ; Slow precision re-probe\n"
        "G90 ; Restore absolute positioning\n"
        f"G10 L20 P1 Z{datum_z_mm:.3f} ; {datum_comment}\n"
        "G53 G0 Z10.000 ; Retract to safe machine Z\n"
        f"(MSG, {safe_done})\n"
    )


def _sync_z_zero_macros(cur: Dict[str, Any], macros_dir: str = "macros") -> None:
    """Keep Bed Z-zero, PCB-mounted switch Z-zero, and PCB-thickness Z-zero macros synced."""
    t_mm = float(cur.get("pcb_thickness_mm", 1.6))
    sw_mm = float(cur.get("z_switch_above_bed_mm", 5.5))
    pcb_sw_z = sw_mm - t_mm
    sx, sy = _load_z_switch_xy()
    os.makedirs(macros_dir, exist_ok=True)

    bed_macro = _render_switch_probe_macro(
        header_comment=(
            "; === Z-Tool Zero Calibration Macro (Bed Z=0 via Limit Switch) ===\n"
            f"; Fixed Bed Z-Zero Limit Switch at Machine G53 (X={sx:.3f}, Y={sy:.3f})\n"
            f"; Limit switch trigger point is {sw_mm:.3f} mm ABOVE the CNC bed surface\n"
        ),
        sx=sx,
        sy=sy,
        prompt_msg=f"Confirm spindle is off and tool is above bed switch at +{sw_mm:.3f}mm above bed",
        datum_z_mm=sw_mm,
        datum_comment=f"Switch trigger is {sw_mm:.3f}mm above bed -> Bed = G54 Z0.000",
        done_msg=f"Bed Z-Tool Zero complete: switch datum = Z+{sw_mm:.3f}mm, Bed = Z0",
    )
    pcb_switch_macro = _render_switch_probe_macro(
        header_comment=(
            "; === PCB Mounted Z-Zero Calibration Macro (via Limit Switch) ===\n"
            f"; Fixed Bed Z-Zero Limit Switch at Machine G53 (X={sx:.3f}, Y={sy:.3f})\n"
            f"; Limit switch trigger is {sw_mm:.3f}mm above bed; PCB thickness is {t_mm:.3f}mm\n"
            f"; Switch trigger is therefore {pcb_sw_z:+.3f}mm above the mounted PCB top copper surface\n"
        ),
        sx=sx,
        sy=sy,
        prompt_msg=f"Confirm spindle is off and tool is above switch for {t_mm:.3f}mm mounted PCB",
        datum_z_mm=pcb_sw_z,
        datum_comment=f"{sw_mm:.3f}mm switch - {t_mm:.3f}mm PCB -> PCB Top = G54 Z0.000",
        done_msg=f"Mounted PCB Z-Zero complete: switch = Z{pcb_sw_z:+.3f}mm, PCB Top = Z0",
    )
    thickness_macro = (
        "; === PCB Thickness Z-Zero Calibration Macro (from Bed Z=0) ===\n"
        f"; Converts calibrated Bed G54 Z=0 to top copper surface G54 Z=0 for a {t_mm:.3f}mm PCB\n"
        "G21 ; Millimeters\nG90 ; Absolute positioning\nM5 ; Ensure spindle is off\n"
        "S0 ; Ensure spindle RPM is zero\n"
        "G53 G0 Z10.000 ; Retract to machine top safe Z clear of limit switch\n"
        f"(MSG, Confirm Bed Z=0 is already calibrated and spindle is OFF before applying +{t_mm:.3f}mm PCB thickness offset)\n"
        "M0 (Confirm Bed Z=0 calibrated and spindle OFF)\n"
        "G0 X20.000 Y20.000 ; Move clear of limit switch before lowering to PCB thickness Z\n"
        f"G0 Z{t_mm:.3f} ; Move to top surface of {t_mm:.3f}mm copper board\n"
        "G10 L20 P1 Z0.000 ; Set PCB top copper surface as G54 Z=0\n"
        "G53 G0 Z10.000 ; Retract safely to machine top safe Z\n"
        f"(MSG, PCB Top Z=0 calibrated for {t_mm:.3f}mm board)\n"
    )
    for fname, content in (
        ("z_tool_zero.gcode", bed_macro),
        ("pcb_z_zero_switch.gcode", pcb_switch_macro),
        ("pcb_z_zero_thickness.gcode", thickness_macro),
    ):
        with open(os.path.join(macros_dir, fname), "w", encoding="utf-8") as mf:
            mf.write(content)


def save_ui_config(updates: Dict[str, Any], cfg_path: str = "ui_config.json") -> Dict[str, Any]:
    cur = load_ui_config(cfg_path)
    for k in ("touch_probe_enabled", "show_macros_in_dispatch", "enable_homing_btn",
              "enable_unlock_btn", "enable_zero_work_btn", "enable_pcb_z_offset",
              "enable_heightmap_leveling"):
        if k in updates:
            cur[k] = bool(updates[k])
    if "pcb_thickness_mm" in updates:
        cur["pcb_thickness_mm"] = round(float(updates["pcb_thickness_mm"]), 3)
    if "z_switch_above_bed_mm" in updates:
        cur["z_switch_above_bed_mm"] = round(float(updates["z_switch_above_bed_mm"]), 3)
    if "cnc_transport" in updates:
        t = str(updates["cnc_transport"]).lower().strip()
        if t in ("auto", "ws", "usb", "telnet"):
            cur["cnc_transport"] = t
    if "cnc_serial_port" in updates:
        cur["cnc_serial_port"] = str(updates["cnc_serial_port"]).strip() or "auto"
    if "cnc_baudrate" in updates:
        cur["cnc_baudrate"] = int(updates["cnc_baudrate"])
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2)
    _sync_z_zero_macros(cur)
    return cur


def load_board_alignment(align_path: str = os.path.join("macros", "board_alignment.json")) -> Dict[str, Any]:
    default_align = {
        "enabled": False,
        "dx": 0.0,
        "dy": 0.0,
        "theta_deg": 0.0,
        "points": {
            "l1": [0.0, 30.0],
            "l2": [0.0, 115.0],
            "f1": [45.0, 0.0],
            "f2": [165.0, 0.0],
        },
        "calibrated_at": "",
    }
    if os.path.isfile(align_path):
        try:
            with open(align_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            default_align.update(data)
        except Exception:
            pass
    return default_align


def compute_4pt_edge_alignment(
    l1: Tuple[float, float],
    l2: Tuple[float, float],
    f1: Tuple[float, float],
    f2: Tuple[float, float],
    enabled: bool = True,
    align_path: str = os.path.join("macros", "board_alignment.json"),
) -> Dict[str, Any]:
    """Compute rigid 2D translation (dx, dy) and rotation (theta_deg) from 2 left-edge + 2 front-edge points."""
    angles: List[float] = []
    if abs(l2[1] - l1[1]) > 1.0:
        angles.append(math.atan2(-(l2[0] - l1[0]), l2[1] - l1[1]))
    if abs(f2[0] - f1[0]) > 1.0:
        angles.append(math.atan2(f2[1] - f1[1], f2[0] - f1[0]))
    theta_rad = sum(angles) / len(angles) if angles else 0.0

    # Line intersection of L1->L2 and F1->F2 for board origin (dx, dy)
    x1, y1 = l1
    x2, y2 = l2
    x3, y3 = f1
    x4, y4 = f2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) > 1e-6:
        px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
        py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom
    else:
        px = 0.5 * (x1 + x2)
        py = 0.5 * (y3 + y4)

    res = {
        "enabled": bool(enabled),
        "dx": round(px, 4),
        "dy": round(py, 4),
        "theta_deg": round(math.degrees(theta_rad), 4),
        "points": {
            "l1": [round(x1, 3), round(y1, 3)],
            "l2": [round(x2, 3), round(y2, 3)],
            "f1": [round(x3, 3), round(y3, 3)],
            "f2": [round(x4, 3), round(y4, 3)],
        },
        "calibrated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    os.makedirs(os.path.dirname(align_path), exist_ok=True)
    with open(align_path, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    return res


def probe_4pt_edge_alignment(
    ip: str,
    probe_z: float = -0.5,
    feed: float = 60.0,
    safe_z: float = 5.0,
    machine_id: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Probe 4 copper board edge points (2 left-edge + 2 front-edge) via active CNC bridge (G38.2)."""
    try:
        def _probe_pt(start_x: float, start_y: float, target_cmd: str) -> Tuple[float, float]:
            _bridge_send_or_raise(ip, f"G0 Z{safe_z:.3f}", machine_id=machine_id)
            _bridge_send_or_raise(ip, f"G0 X{start_x:.3f} Y{start_y:.3f}", machine_id=machine_id)
            _bridge_send_or_raise(ip, f"G0 Z{probe_z:.3f}", machine_id=machine_id)
            rep = _bridge_send_or_raise(ip, target_cmd, expect_probe=True, machine_id=machine_id)
            _bridge_send_or_raise(ip, f"G0 Z{safe_z:.3f}", machine_id=machine_id)
            m = re.search(r"\[PRB:([-0-9.]+),([-0-9.]+),([-0-9.]+):(\d)\]", rep)
            if not (m and m.group(4) == "1"):
                raise RuntimeError(f"Edge probe did not trigger at ({start_x}, {start_y})")
            return (float(m.group(1)), float(m.group(2)))

        _prepare_bridge_safe_start(ip, machine_id=machine_id)
        l1 = _probe_pt(-5.0, 30.0, f"G38.2 X6.000 F{feed:.1f}")
        l2 = _probe_pt(-5.0, 115.0, f"G38.2 X6.000 F{feed:.1f}")
        f1 = _probe_pt(45.0, -5.0, f"G38.2 Y6.000 F{feed:.1f}")
        f2 = _probe_pt(165.0, -5.0, f"G38.2 Y6.000 F{feed:.1f}")
        _park_bridge_tool_change(ip, machine_id=machine_id)

        res = compute_4pt_edge_alignment(l1, l2, f1, f2, enabled=True)
        return True, res
    except Exception as e:
        return False, {"error": str(e)}


def apply_alignment_to_gcode(gcode_text: str, align_data: Dict[str, Any]) -> str:
    """Apply active 2D rigid board alignment (rotation + translation) to G90 X/Y moves."""
    if not align_data or not align_data.get("enabled"):
        return gcode_text
    dx = float(align_data.get("dx", 0.0))
    dy = float(align_data.get("dy", 0.0))
    theta_deg = float(align_data.get("theta_deg", 0.0))
    if abs(dx) < 1e-4 and abs(dy) < 1e-4 and abs(theta_deg) < 1e-4:
        return gcode_text

    cos_t = math.cos(math.radians(theta_deg))
    sin_t = math.sin(math.radians(theta_deg))
    cur_x, cur_y = 0.0, 0.0
    is_abs = True
    out_lines: List[str] = []

    for raw in gcode_text.splitlines():
        code = raw.split(";")[0].strip()
        up = code.upper()
        if "G91" in up:
            is_abs = False
        elif "G90" in up:
            is_abs = True

        if not is_abs or "G53" in up or code.startswith("(") or not code:
            out_lines.append(raw)
            continue

        mx = re.search(r"X([-0-9.]+)", code, re.IGNORECASE)
        my = re.search(r"Y([-0-9.]+)", code, re.IGNORECASE)
        if not mx and not my:
            out_lines.append(raw)
            continue

        nx = float(mx.group(1)) if mx else cur_x
        ny = float(my.group(1)) if my else cur_y
        cur_x, cur_y = nx, ny

        tx = nx * cos_t - ny * sin_t + dx
        ty = nx * sin_t + ny * cos_t + dy

        new_code = code
        if mx:
            new_code = re.sub(r"X[-0-9.]+", f"X{tx:.3f}", new_code, count=1, flags=re.IGNORECASE)
        else:
            new_code += f" X{tx:.3f}"
        if my:
            new_code = re.sub(r"Y[-0-9.]+", f"Y{ty:.3f}", new_code, count=1, flags=re.IGNORECASE)
        else:
            new_code += f" Y{ty:.3f}"
        out_lines.append(new_code)

    return "\n".join(out_lines) + "\n"


def apply_heightmap_to_gcode(gcode_text: str, hm_data: Optional[Dict[str, Any]], enabled: bool = True) -> str:
    """Apply bilinear Z auto-leveling from saved bed_heightmap.json to G1 cutting moves."""
    if not enabled or not hm_data:
        return gcode_text
    valid_pts = [p for p in hm_data.get("points", []) if p.get("dz") is not None and not p.get("skipped")]
    if len(valid_pts) < 2:
        return gcode_text

    def _interp_dz(qx: float, qy: float) -> float:
        # Inverse-distance weighted interpolation (handles skipped clamp corners cleanly)
        num, den = 0.0, 0.0
        for pt in valid_pts:
            dx = qx - float(pt["x"])
            dy = qy - float(pt["y"])
            d2 = dx * dx + dy * dy
            if d2 < 1e-6:
                return float(pt["dz"])
            w = 1.0 / d2
            num += w * float(pt["dz"])
            den += w
        return num / den if den > 0 else 0.0

    cur_x, cur_y, cur_z = 0.0, 0.0, 5.0
    is_abs = True
    out_lines: List[str] = []

    for raw in gcode_text.splitlines():
        code = raw.split(";")[0].strip()
        up = code.upper()
        if "G91" in up:
            is_abs = False
        elif "G90" in up:
            is_abs = True

        if not is_abs or "G53" in up or code.startswith("(") or not code:
            out_lines.append(raw)
            continue

        mx = re.search(r"X([-0-9.]+)", code, re.IGNORECASE)
        my = re.search(r"Y([-0-9.]+)", code, re.IGNORECASE)
        mz = re.search(r"Z([-0-9.]+)", code, re.IGNORECASE)
        nx = float(mx.group(1)) if mx else cur_x
        ny = float(my.group(1)) if my else cur_y
        nz = float(mz.group(1)) if mz else cur_z

        if up.startswith("G1") and nz < 0.0:
            dz = _interp_dz(nx, ny)
            adj_z = nz + dz
            if mz:
                new_code = re.sub(r"Z[-0-9.]+", f"Z{adj_z:.3f}", code, count=1, flags=re.IGNORECASE)
            else:
                new_code = f"{code} Z{adj_z:.3f}"
            out_lines.append(new_code)
        else:
            out_lines.append(raw)
        cur_x, cur_y, cur_z = nx, ny, nz

    return "\n".join(out_lines) + "\n"


def upload_gcode_to_fluidnc(ip: str, filename: str, content: bytes, target: str = "sd", timeout: float = 15.0) -> Tuple[bool, str]:
    """Upload a G-code or config file to FluidNC via HTTP POST multipart/form-data matching FigUI."""
    endpoint = f"http://{ip}/upload" if target == "sd" else f"http://{ip}/files"
    remote_name = filename.lstrip("/")
    full_remote_path = f"/{remote_name}"
    boundary = "----FluidNC" + uuid.uuid4().hex[:16]
    body = bytearray()

    # 1. path field
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(b'Content-Disposition: form-data; name="path"\r\n\r\n')
    body.extend(b"/\r\n")

    # 2. size field (<full_remote_path>S)
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="{full_remote_path}S"\r\n\r\n'.encode("utf-8"))
    body.extend(f"{len(content)}\r\n".encode("utf-8"))

    # 3. myfile[] payload
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="myfile[]"; filename="{full_remote_path}"\r\n'.encode("utf-8"))
    body.extend(b"Content-Type: application/octet-stream\r\n\r\n")
    body.extend(content)
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        endpoint,
        data=bytes(body),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "PCBPanelizer/2.0"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            msg = resp.read().decode("utf-8", errors="replace")
            if "No SD card" in msg:
                return False, "No SD card mounted in MKS-DLC32 TF slot"
            return True, msg or "Upload successful"
    except Exception as e:
        return False, str(e)


def run_gcode_on_fluidnc(ip: str, filename: str, target: str = "sd", timeout: float = 3.0) -> Tuple[bool, str]:
    """Trigger FluidNC to run an uploaded file on SD or LocalFS via WebSocket."""
    import socket, base64
    remote_name = filename.lstrip("/")
    cmd = f"$SD/Run=/{remote_name}\n" if target == "sd" else f"$LocalFS/Run=/{remote_name}\n"
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((ip, 80))
        key = base64.b64encode(os.urandom(16)).decode("utf-8")
        req = (
            f"GET /?independent_session=1 HTTP/1.1\r\n"
            f"Host: {ip}:80\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Protocol: arduino\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("utf-8"))
        resp = sock.recv(2048).decode("latin1", errors="ignore")
        if "101 Switching Protocols" not in resp:
            sock.close()
            return False, "WebSocket handshake rejected"
        payload = cmd.encode("utf-8")
        mask = os.urandom(4)
        header = bytes([0x81, 0x80 | len(payload)]) + mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        sock.sendall(header + masked)
        time.sleep(0.25)
        try:
            reply = sock.recv(2048).decode("utf-8", errors="ignore")
        except Exception:
            reply = ""
        sock.close()
        if "error:" in reply:
            return False, reply.strip()
        return True, f"Started {cmd.strip()}"
    except Exception as e:
        return False, str(e)


class ChecklistHandler(http.server.SimpleHTTPRequestHandler):
    """
    HTTP request handler serving dashboard guides with CORS,
    JSON checklist persistence, and FluidNC live Drag & Drop upload bridge.
    """
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Range, User-Agent")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/manufacture_guides/index.html")
            self.end_headers()
            return

        if parsed.path == "/api/fluidnc_status":
            query = urllib.parse.parse_qs(parsed.query)
            ip = query.get("ip", ["192.168.8.109"])[0].strip() or "192.168.8.109"
            snap = CNC_BRIDGE.get_status_snapshot(probe_if_idle=True, ip=ip)
            resp = json.dumps(snap).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(resp)
            return

        if parsed.path == "/api/fluidnc_stream_status":
            snap = CNC_BRIDGE.get_stream_snapshot()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(snap).encode("utf-8"))
            return

        if parsed.path == "/api/cnc_ports":
            ports = list_cnc_usb_ports()
            snap = CNC_BRIDGE.get_status_snapshot(probe_if_idle=False)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ports": ports, "bridge": snap}).encode("utf-8"))
            return

        if parsed.path == "/api/fluidnc_events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = CNC_BRIDGE.subscribe_sse()
            try:
                init_status = CNC_BRIDGE.get_status_snapshot(probe_if_idle=False)
                init_stream = CNC_BRIDGE.get_stream_snapshot()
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
                CNC_BRIDGE.unsubscribe_sse(q)
            return

        if parsed.path == "/api/printer_ports":
            ports = list_stm32_usb_ports()
            cfg = {}
            if os.path.exists("manufacture_config.json"):
                try:
                    with open("manufacture_config.json", "r", encoding="utf-8") as cf:
                        cfg = json.load(cf)
                except Exception:
                    pass
            printer_cfg = cfg.get("inkjet_printer", {})
            resp = json.dumps({"ports": ports, "config": printer_cfg}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(resp)
            return

        if parsed.path == "/api/macros":
            cat = load_macros_catalog("macros")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(cat).encode("utf-8"))
            return

        if parsed.path == "/api/macros_file":
            query = urllib.parse.parse_qs(parsed.query)
            fname = os.path.basename(query.get("file", [""])[0])
            fpath = os.path.join("macros", fname)
            if not fname or not os.path.isfile(fpath):
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Macro not found"}).encode("utf-8"))
                return
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"file": fname, "content": content}).encode("utf-8"))
            return

        if parsed.path == "/api/heightmap":
            cat = load_macros_catalog("macros")
            hm = load_saved_heightmap()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"heightmap": hm, "defaults": cat.get("heightmap_defaults", {})}).encode("utf-8"))
            return

        if parsed.path == "/api/board_alignment":
            al = load_board_alignment()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(al).encode("utf-8"))
            return

        if parsed.path == "/api/ui_config":
            ucfg = load_ui_config()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(ucfg).encode("utf-8"))
            return

        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/save_checklist":
            content_length = int(self.headers.get("Content-Length", 0))
            post_data = self.rfile.read(content_length)
            chk_file = "manufacture_guides/checklist_state.json"
            try:
                data = json.loads(post_data.decode("utf-8"))
                with open(chk_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":"saved"}')
                print("[API] Saved updated checklist_state.json from browser.")
                return
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(e).encode("utf-8"))
                return

        if parsed.path == "/api/upload_to_fluidnc":
            try:
                content_type = self.headers.get("Content-Type", "")
                content_length = int(self.headers.get("Content-Length", 0))
                post_data = self.rfile.read(content_length)

                msg = email.message_from_bytes(
                    b"Content-Type: " + content_type.encode("utf-8") + b"\r\n\r\n" + post_data,
                    policy=email.policy.default
                )
                fields = {}
                uploaded_files = []
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    filename = part.get_filename()
                    if filename:
                        payload = part.get_payload(decode=True)
                        uploaded_files.append((filename, payload))
                    else:
                        fields[name] = str(part.get_content()).strip()

                ip = fields.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                target = fields.get("target", "sd").strip() or "sd"
                auto_convert = fields.get("auto_convert", "true").lower() == "true"
                auto_send = fields.get("auto_send", "true").lower() == "true"

                job_id = f"job_{int(time.time())}_{uuid.uuid4().hex[:6]}"
                upload_base = os.path.join("manufacture_gcode", "uploads", job_id)
                raw_dir = os.path.join(upload_base, "raw")
                gcode_dir = os.path.join(upload_base, "gcode")
                os.makedirs(raw_dir, exist_ok=True)
                os.makedirs(gcode_dir, exist_ok=True)

                saved_raw_files = []
                for fname, fbytes in uploaded_files:
                    safe_name = os.path.basename(fname)
                    fpath = os.path.join(raw_dir, safe_name)
                    with open(fpath, "wb") as f:
                        f.write(fbytes)
                    saved_raw_files.append((safe_name, fpath, fbytes))

                # Processing & Conversion
                has_zip = any(fname.lower().endswith(".zip") for fname, _ in uploaded_files)
                gerber_exts = {".gtl", ".gbl", ".gko", ".drl", ".txt", ".gbr", ".ger", ".gm1", ".g1", ".g2"}
                has_gerber = any(os.path.splitext(fname.lower())[1] in gerber_exts for fname, _ in uploaded_files)

                if has_zip:
                    extract_dir = os.path.join(upload_base, "extracted")
                    os.makedirs(extract_dir, exist_ok=True)
                    for fname, fpath, _ in saved_raw_files:
                        if fname.lower().endswith(".zip"):
                            with zipfile.ZipFile(fpath, "r") as zf:
                                zf.extractall(extract_dir)

                    # Find folder containing gerber files
                    target_folder = extract_dir
                    for root, dirs, fnames in os.walk(extract_dir):
                        if any(os.path.splitext(f.lower())[1] in gerber_exts for f in fnames):
                            target_folder = root
                            break

                    if auto_convert:
                        cmd = [sys.executable, "gerber_to_gcode_easyeda.py", target_folder, gcode_dir, "--config", "tool_config.json"]
                        subprocess.run(cmd, check=False, capture_output=True, text=True)

                elif has_gerber and auto_convert:
                    if len(saved_raw_files) == 1:
                        # Single gerber file conversion
                        single_name, single_path, _ = saved_raw_files[0]
                        base_out = os.path.splitext(single_name)[0] + ".gcode"
                        out_path = os.path.join(gcode_dir, base_out)
                        cmd = [sys.executable, "gerber_to_gcode_easyeda.py", single_path, out_path, "--config", "tool_config.json"]
                        subprocess.run(cmd, check=False, capture_output=True, text=True)
                    else:
                        # Multiple gerber files in raw_dir
                        cmd = [sys.executable, "gerber_to_gcode_easyeda.py", raw_dir, gcode_dir, "--config", "tool_config.json"]
                        subprocess.run(cmd, check=False, capture_output=True, text=True)

                # Collect direct .gcode or .nc files
                for fname, fpath, fbytes in saved_raw_files:
                    if fname.lower().endswith((".gcode", ".nc", ".tap", ".ngc")):
                        dest = os.path.join(gcode_dir, fname)
                        if not os.path.exists(dest):
                            shutil.copy2(fpath, dest)

                # Read all output G-code files
                gcode_files = [f for f in os.listdir(gcode_dir) if f.lower().endswith((".gcode", ".nc", ".tap", ".ngc"))]

                # Check FluidNC status
                fluidnc_online, status_msg = check_fluidnc_online(ip)

                results = []
                for gfile in sorted(gcode_files):
                    gpath = os.path.join(gcode_dir, gfile)
                    with open(gpath, "rb") as gf:
                        gbytes = gf.read()

                    upload_ok = False
                    upload_msg = "Saved on server (auto_send disabled)"
                    if auto_send:
                        if fluidnc_online:
                            upload_ok, upload_msg = upload_gcode_to_fluidnc(ip, gfile, gbytes, target=target)
                        else:
                            upload_msg = f"FluidNC offline ({status_msg}). Saved on server."

                    results.append({
                        "filename": gfile,
                        "size": len(gbytes),
                        "uploaded": upload_ok,
                        "message": upload_msg,
                        "download_url": f"/manufacture_gcode/uploads/{job_id}/gcode/{gfile}"
                    })

                resp_obj = {
                    "success": True,
                    "job_id": job_id,
                    "ip": ip,
                    "target": target,
                    "fluidnc_online": fluidnc_online,
                    "status_msg": status_msg,
                    "files": results,
                    "total_gcode_count": len(results),
                    "summary": f"Generated {len(results)} G-code file(s). Uploaded: {sum(1 for r in results if r['uploaded'])}."
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp_obj).encode("utf-8"))
                print(f"[API] Processed upload {job_id}: {len(results)} G-code files, uploaded: {sum(1 for r in results if r['uploaded'])}")
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/macros_save":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                fname = os.path.basename(req_data.get("file", "").strip())
                if not fname:
                    raise ValueError("Filename required")
                if not fname.lower().endswith((".gcode", ".nc", ".ngc", ".tap")):
                    fname += ".gcode"
                os.makedirs("macros", exist_ok=True)
                fpath = os.path.join("macros", fname)
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(req_data.get("content", ""))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "file": fname}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/macros_run":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                fname = os.path.basename(req_data.get("file", ""))
                fpath = os.path.join("macros", fname)
                if not os.path.isfile(fpath):
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "error": f"Macro {fname} not found"}).encode("utf-8"))
                    return
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    gcode_text = f.read()
                ok, msg = stream_gcode_to_fluidnc(ip, gcode_text, timeout=45.0)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/heightmap_scan":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                ok, data = scan_bed_heightmap(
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
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, **data}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/fluidnc_cmd":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                cmd = req_data.get("cmd", "?").strip()
                ok, msg = send_fluidnc_plain_cmd(ip, cmd)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/ui_config":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                ucfg = save_ui_config(req_data)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, **ucfg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/board_alignment_save":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                if req_data.get("reset"):
                    res_obj = compute_4pt_edge_alignment((0.0, 30.0), (0.0, 115.0), (45.0, 0.0), (165.0, 0.0), enabled=False)
                elif "points" in req_data:
                    pts = req_data["points"]
                    res_obj = compute_4pt_edge_alignment(
                        tuple(pts["l1"]), tuple(pts["l2"]), tuple(pts["f1"]), tuple(pts["f2"]),
                        enabled=bool(req_data.get("enabled", True)),
                    )
                else:
                    cur = load_board_alignment()
                    cur["enabled"] = bool(req_data.get("enabled", cur.get("enabled", False)))
                    with open(os.path.join("macros", "board_alignment.json"), "w", encoding="utf-8") as af:
                        json.dump(cur, af, indent=2)
                    res_obj = cur
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, **res_obj}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/board_alignment_probe":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length else {}
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                ok, data = probe_4pt_edge_alignment(ip=ip)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, **data}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/cnc_connect":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length else {}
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
                    save_ui_config(cfg_patch)

                ok, msg, snap = CNC_BRIDGE.connect(
                    transport=transport, ip=ip, serial_port=serial_port,
                    baudrate=int(baudrate) if baudrate is not None else None,
                    action=action,
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg, "bridge": snap}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/fluidnc_stream_start":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                fname = os.path.basename(req_data.get("filename", ""))
                gcode_text = req_data.get("gcode", "")
                is_macro = bool(fname and os.path.isfile(os.path.join("macros", fname)))
                if not gcode_text and fname:
                    for folder in ("manufacture_gcode", "macros"):
                        fpath = os.path.join(folder, fname)
                        if os.path.isfile(fpath):
                            with open(fpath, "r", encoding="utf-8", errors="replace") as gf:
                                gcode_text = gf.read()
                            if folder == "macros":
                                is_macro = True
                            break
                if not is_macro and fname not in ("edge_4pt_align.gcode", "z_tool_zero.gcode", "bed_height_scan.gcode", "pcb_z_zero_thickness.gcode", "pcb_z_zero_switch.gcode") and "_Step0P_" not in fname and "_Step0V_" not in fname:
                    al = load_board_alignment()
                    gcode_text = apply_alignment_to_gcode(gcode_text, al)
                    ucfg = load_ui_config()
                    if ucfg.get("enable_heightmap_leveling", True):
                        hm = load_saved_heightmap()
                        gcode_text = apply_heightmap_to_gcode(gcode_text, hm, enabled=True)
                res_obj = start_fluidnc_stream_session(ip, gcode_text, filename=fname, is_macro=is_macro)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res_obj).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/fluidnc_stream_action":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                res_obj = fluidnc_stream_action(req_data.get("action", "continue"), ip=req_data.get("ip", "192.168.8.109"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(res_obj).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/fluidnc_stream":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                gcode_text = req_data.get("gcode", "")
                if not gcode_text and req_data.get("filename"):
                    fname = os.path.basename(req_data["filename"])
                    fpath = os.path.join("manufacture_gcode", fname)
                    if os.path.isfile(fpath):
                        with open(fpath, "r", encoding="utf-8", errors="replace") as gf:
                            gcode_text = gf.read()
                ok, msg = stream_gcode_to_fluidnc(ip, gcode_text)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/printer_config":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                cfg = {}
                if os.path.exists("manufacture_config.json"):
                    with open("manufacture_config.json", "r", encoding="utf-8") as cf:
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
                with open("manufacture_config.json", "w", encoding="utf-8") as cf:
                    json.dump(cfg, cf, indent=2)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "config": p_cfg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/printer_test":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length else {}
                port = str(req_data.get("port", "auto"))
                baud = int(req_data.get("baudrate", 115200))
                ok, msg = send_stm32_usb_payload(port, baud, ["INKJET:PING", "M115"])
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/printer_print":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                req_data = json.loads(self.rfile.read(content_length).decode("utf-8"))
                fname = os.path.basename(req_data.get("filename", ""))
                fpath = os.path.join("manufacture_gcode", fname)
                if not os.path.isfile(fpath):
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "error": f"Job file {fname} not found"}).encode("utf-8"))
                    return
                with open(fpath, "r", encoding="utf-8") as jf:
                    job = json.load(jf)
                cfg = {}
                if os.path.exists("manufacture_config.json"):
                    with open("manufacture_config.json", "r", encoding="utf-8") as cf:
                        cfg = json.load(cf)
                p_cfg = cfg.get("inkjet_printer", {})
                port = str(req_data.get("port") or p_cfg.get("port", "auto"))
                baud = int(req_data.get("baudrate") or p_cfg.get("baudrate", 115200))
                x_off = float(p_cfg.get("x_offset_mm", 0.0))
                y_off = float(p_cfg.get("y_offset_mm", 0.0))
                uv_pwr = int(p_cfg.get("uv_led_power_pct", 85)) if p_cfg.get("uv_cure_enabled", True) else 0
                dpi = int(p_cfg.get("dpi", job.get("dpi", 600)))
                lines = [
                    f"INKJET:INIT DPI={dpi} UV={uv_pwr}",
                    f"INKJET:OFFSET X={x_off:.3f} Y={y_off:.3f}",
                ]
                for poly in job.get("polylines", []):
                    if not poly:
                        continue
                    x0, y0 = poly[0]
                    lines.append(f"G0 X{x0 + x_off:.3f} Y{y0 + y_off:.3f}")
                    lines.append("JET:1")
                    for px, py in poly[1:]:
                        lines.append(f"G1 X{px + x_off:.3f} Y{py + y_off:.3f}")
                    lines.append("JET:0")
                lines.append("INKJET:DONE")
                ok, msg = send_stm32_usb_payload(port, baud, lines)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg, "commands": len(lines)}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        if parsed.path == "/api/send_existing_gcode":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length)
                req_data = json.loads(body.decode("utf-8"))
                ip = req_data.get("ip", "192.168.8.109").strip() or "192.168.8.109"
                fname = os.path.basename(req_data.get("filename", ""))
                target = req_data.get("target", "sd")

                candidates = [
                    os.path.join("manufacture_gcode", fname),
                    os.path.join(".", fname),
                ]
                for root, _, files in os.walk("manufacture_gcode"):
                    if fname in files:
                        candidates.append(os.path.join(root, fname))
                        break

                target_path = None
                for c in candidates:
                    if os.path.isfile(c):
                        target_path = c
                        break

                if not target_path:
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "error": f"File {fname} not found"}).encode("utf-8"))
                    return

                with open(target_path, "rb") as f:
                    content = f.read()

                ok, msg = upload_gcode_to_fluidnc(ip, fname, content, target=target)
                run_now = bool(req_data.get("run", False))
                if ok and run_now:
                    run_ok, run_msg = run_gcode_on_fluidnc(ip, fname, target=target)
                    ok = ok and run_ok
                    msg = f"{msg} | {run_msg}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "filename": fname, "message": msg}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
                return

        super().do_POST()


def serve_dashboard(port=8088):
    """Run local multi-threaded HTTP server with SSE bridge proxy, USB serial bridge, and checklist persistence."""
    CNC_BRIDGE.load_from_ui_config()

    class _DashboardHTTPServer(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    print(f"\n[SERVER] Serving Manufacturing Dashboard at: http://localhost:{port}/manufacture_guides/")
    print("[SERVER] Active bridges: Option A (Python WS Proxy + SSE /api/fluidnc_events) & Option 1 (Python USB Serial /api/cnc_connect)")
    print(f"[SERVER] POST /api/save_checklist active -> writing to manufacture_guides/checklist_state.json")
    print("Press Ctrl+C to stop server.\n")
    with _DashboardHTTPServer(("", port), ChecklistHandler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            CNC_BRIDGE.disconnect()
            print("\n[SERVER] Server stopped.")


# ---------------------------------------------------------------------------
# Main Execution CLI Entrypoint
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="A4 Copper Board CNC PCB Panelizer & Multi-Step Manufacturing Pipeline")
    parser.add_argument("--config", default="manufacture_config.json", help="Path to manufacture_config.json.")
    parser.add_argument("--projects-dir", default=".", help="Root directory containing PCB project folders.")
    parser.add_argument("--projects", nargs="*", default=None, help="Explicit project folder(s) or PCB ID(s) to manufacture (e.g. --projects project01 project03 or --projects PCB-AC-02).")
    parser.add_argument("--holders", default="pcb_holders.json", help="Path to pcb_holders.json config.")
    parser.add_argument("--tool-config", default="tool_config.json", help="Path to tool_config.json.")
    parser.add_argument("--out-gcode", default="manufacture_gcode", help="Output directory for G-codes.")
    parser.add_argument("--out-svg", default="manufacture_svg", help="Output directory for SVGs.")
    parser.add_argument("--out-guides", default="manufacture_guides", help="Output directory for guides & checklist.")
    parser.add_argument("--fluidnc-ip", default="192.168.8.109", help="FluidNC controller IP address.")
    parser.add_argument("--breakaway-mode", default=None, help="Optional override for pcb_tag_strip.breakaway_mode.")
    parser.add_argument("--send-to-cnc", action="store_true", help="Send generated G-code files to FluidNC over network.")
    parser.add_argument("--serve", action="store_true", help="Run local web server on port 8088 to view dashboard and auto-sync checklist.")
    args = parser.parse_args()

    cfg = {}
    if os.path.exists(args.config):
        try:
            with open(args.config, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            print(f"[CONFIG] Loaded configuration from {args.config}")
        except Exception as e:
            print(f"[WARN] Failed loading {args.config}: {e}")

    if args.breakaway_mode:
        cfg.setdefault("pcb_tag_strip", {})["breakaway_mode"] = args.breakaway_mode

    import gerber_to_gcode
    cli_tool_params, _ = gerber_to_gcode.load_tool_config(args.tool_config)
    if cli_tool_params:
        ts_cfg = cfg.setdefault("pcb_tag_strip", {})
        if "milling_tool_dia_mm" not in ts_cfg or args.tool_config != "tool_config.json":
            eff_mill = cli_tool_params.get("cutout_tool_dia") or cli_tool_params.get("slot_milling_tool_dia")
            if eff_mill:
                ts_cfg["milling_tool_dia_mm"] = float(eff_mill)
        if cli_tool_params.get("cutout_depth") is not None and args.tool_config != "tool_config.json":
            c_dep = float(cli_tool_params["cutout_depth"])
            if c_dep < 0:
                ts_cfg["milling_cut_depth_per_side_mm"] = max(-2.5, min(-0.25, round(c_dep * (0.85 / 1.8), 3)))

    sheet_w = float(cfg.get("copper_sheet", {}).get("sheet_width_mm", 210.0))
    sheet_h = float(cfg.get("copper_sheet", {}).get("sheet_height_mm", 297.0))
    bed_x = float(cfg.get("cnc_limits", {}).get("bed_travel_x_mm", 275.0))
    bed_y = float(cfg.get("cnc_limits", {}).get("bed_travel_y_mm", 170.0))
    y_split = float(cfg.get("cnc_limits", {}).get("y_split_threshold_mm", 145.0))
    tab_w = float(cfg.get("pcb_tag_strip", {}).get("tag_width_mm", 5.0))
    b_cfg = BreakawayConfig.from_config(cfg)

    print("================================================================================")
    print(" A4 Copper Board CNC PCB Panelizer & Multi-Step Manufacturing Pipeline")
    print(f" Bed Travel: {bed_x:.0f}x{bed_y:.0f} mm | Sheet Size: {sheet_w:.1f}x{sheet_h:.1f} mm | Y-Shift: {y_split:.1f} mm")
    print(f" Breakaway Mode: {b_cfg.label} | Shortest-Edge Stepping Tag")
    print("================================================================================\n")

    selected = args.projects
    if selected is None and "selected_projects" in cfg:
        cfg_selected = cfg.get("selected_projects")
        if isinstance(cfg_selected, list) and cfg_selected:
            selected = cfg_selected

    projects = scan_projects(args.projects_dir, selected_projects=selected)
    if not projects:
        print("[ERROR] No PCB projects containing project_metadata.json were discovered.")
        sys.exit(1)
    print(f"[INFO] Discovered {len(projects)} PCB project(s):")
    for p in projects:
        print(f"  - {p.pcb_id} ({p.project_name}) | Dims: {p.width:.1f}x{p.height:.1f}mm | Qty: {p.quantity} | Mask: {p.solder_mask_color}")

    holder_mgr = HolderManager(args.holders, y_split=y_split, bed_travel_y=bed_y, config=cfg)
    layer_cache = LayerGeometryCache()
    panelizer = A4Panelizer(
        sheet_w=sheet_w, sheet_h=sheet_h,
        tab_w=tab_w, y_split=y_split,
        holder_mgr=holder_mgr, config=cfg
    )
    sheets = panelizer.pack_projects(projects, layer_cache)

    pipeline = ManufacturingPipeline(
        sheets=sheets, layer_cache=layer_cache, holders_mgr=holder_mgr,
        config=cfg, out_gcode_dir=args.out_gcode, out_svg_dir=args.out_svg,
        out_guides_dir=args.out_guides, tool_config_path=args.tool_config,
    )
    generated_files = pipeline.run()

    html_out = os.path.join(args.out_guides, "index.html")
    sync_root = (os.path.normpath(args.out_guides) == "manufacture_guides")
    generate_html_dashboard(
        sheets, holder_mgr, generated_files,
        config=cfg, fluidnc_ip=args.fluidnc_ip, output_html=html_out,
        bed_operations=pipeline.bed_operations, layer_cache=layer_cache,
        sync_root_dashboard=sync_root,
    )

    if args.send_to_cnc:
        print(f"\n[NETWORK] Connecting to FluidNC controller at http://{args.fluidnc_ip} ...")
        online, st = check_fluidnc_online(args.fluidnc_ip)
        print(f"[NETWORK] FluidNC status: {online} | {st}")

    print("\n[COMPLETE] Panelization and manufacturing workflow generated successfully.")

    if args.serve:
        serve_dashboard(port=8088)


if __name__ == "__main__":
    main()
