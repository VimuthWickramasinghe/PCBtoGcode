"""
High-Fidelity Gerber Raster Renderer using PyGerber (v2.4+) + Pillow.
Supports two rendering modes:
  1. Final Board Look (Composite Top/Bottom with realistic Solder Mask or Bare Copper,
     Copper traces, HASL/ENIG pads, Silkscreen, Edge Cuts, and Drilled holes).
  2. KiCad Gerber Viewer Mode (Aligned transparent RGBA PNG for EACH individual
     Gerber & Excellon Drill file so users can toggle layers ON/OFF like KiCad GerbView).
"""
import os
import re
from typing import Dict, Any, List, Optional, Tuple
from PIL import Image, ImageDraw

try:
    from pygerber.gerberx3.api.v2 import (
        GerberFile,
        Project,
        FileTypeEnum,
        ColorScheme,
        PixelFormatEnum,
        DEFAULT_ALPHA_COLOR_MAP,
    )
    from pygerber.common.rgba import RGBA
    PYGERBER_AVAILABLE = True
except Exception:
    PYGERBER_AVAILABLE = False


class GerberRasterRenderer:
    MASK_RGB = {
        "none": (196, 178, 118),      # Bare FR-4 tan when solder mask is disabled
        "green": (21, 108, 62),
        "matte_green": (20, 83, 45),
        "black": (28, 30, 36),
        "matte_black": (22, 23, 27),
        "red": (153, 27, 27),
        "blue": (30, 64, 175),
        "yellow": (202, 138, 4),
        "white": (236, 238, 241),
        "purple": (88, 28, 135),
    }

    KICAD_LAYER_COLORS = {
        "copper_top": (225, 29, 72, 255),         # F.Cu Red
        "copper_bottom": (37, 99, 235, 255),      # B.Cu Blue
        "mask_top": (147, 51, 234, 255),          # F.Mask Violet
        "mask_bottom": (13, 148, 136, 255),       # B.Mask Teal
        "silkscreen_top": (245, 158, 11, 255),    # F.Silk Amber
        "silkscreen_bottom": (16, 185, 129, 255), # B.Silk Emerald
        "outline": (234, 179, 8, 255),            # Edge.Cuts Yellow
        "drills": (6, 182, 212, 255),             # Drills Cyan
    }

    LAYER_SIDES = {
        "copper_top": "front",
        "mask_top": "front",
        "silkscreen_top": "front",
        "copper_bottom": "back",
        "mask_bottom": "back",
        "silkscreen_bottom": "back",
        "outline": "both",
        "drills": "both",
    }

    LAYER_LABELS = {
        "copper_top": "Top Copper (F.Cu)",
        "copper_bottom": "Bottom Copper (B.Cu)",
        "mask_top": "Top Mask (F.Mask)",
        "mask_bottom": "Bottom Mask (B.Mask)",
        "silkscreen_top": "Top Silkscreen (F.Silk)",
        "silkscreen_bottom": "Bottom Silkscreen (B.Silk)",
        "outline": "Board Outline (Edge.Cuts)",
    }

    CANVAS_THEME = {
        "light": {"bg": (247, 247, 245, 255), "outline": (55, 53, 47, 255), "hole": (240, 240, 236, 255)},
        "dark": {"bg": (30, 30, 30, 255), "outline": (225, 225, 223, 255), "hole": (20, 20, 20, 255)},
    }

    @staticmethod
    def _parse_excellon_holes(job_dir: str, drills_map: Dict[str, Any]) -> List[Tuple[float, float, float]]:
        holes: List[Tuple[float, float, float]] = []
        if not drills_map:
            return holes
        for _, info in drills_map.items():
            fn = info.get("file") if isinstance(info, dict) else None
            if not fn:
                continue
            fp = os.path.join(job_dir, fn)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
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
                        d = float(tm.group(2)) * (25.4 if is_inch else 1.0)
                        tool_dias[tm.group(1)] = d
                    tsel = re.match(r"^T(\d+)$", line)
                    if tsel and tsel.group(1) in tool_dias:
                        curr_dia = tool_dias[tsel.group(1)]
                    hm = re.match(r"^X(-?[0-9.]+)Y(-?[0-9.]+)", line)
                    if hm:
                        vx = float(hm.group(1))
                        vy = float(hm.group(2))
                        if is_inch:
                            # Handle leading/trailing decimal-omitted inch coords if integer
                            if "." not in hm.group(1) and abs(vx) > 100:
                                vx /= 10000.0
                                vy /= 10000.0
                            vx *= 25.4
                            vy *= 25.4
                        else:
                            if "." not in hm.group(1) and abs(vx) > 500:
                                vx /= 1000.0
                                vy /= 1000.0
                        holes.append((vx, vy, curr_dia))
            except Exception:
                pass
        return holes

    @staticmethod
    def _parse_and_bounds(job_dir: str, layer_map: Dict[str, Any], keys: List[str]) -> Tuple[Dict[str, Any], Tuple[float, float, float, float]]:
        parsed: Dict[str, Any] = {}
        if PYGERBER_AVAILABLE:
            for key in keys:
                fn = (layer_map.get(key) or {}).get("file")
                if fn:
                    fp = os.path.join(job_dir, fn)
                    if os.path.isfile(fp):
                        try:
                            parsed[key] = GerberFile.from_file(fp, FileTypeEnum.OTHER).parse()
                        except Exception:
                            pass
        if parsed:
            infos = [gf.get_info() for gf in parsed.values()]
            bounds = (
                float(min(i.min_x_mm for i in infos)),
                float(min(i.min_y_mm for i in infos)),
                float(max(i.max_x_mm for i in infos)),
                float(max(i.max_y_mm for i in infos)),
            )
            return parsed, bounds
        return parsed, (0.0, 0.0, 50.0, 50.0)

    @staticmethod
    def _compute_bounds(job_dir: str, layer_map: Dict[str, Any]) -> Tuple[float, float, float, float]:
        _, bounds = GerberRasterRenderer._parse_and_bounds(
            job_dir, layer_map, ["outline", "copper_top", "copper_bottom", "mask_top", "silkscreen_top"]
        )
        return bounds

    @staticmethod
    def _render_parsed_pygerber_layer(
        gf,
        bounds: Tuple[float, float, float, float],
        rgba: Tuple[int, int, int, int],
        dpmm: int,
        out_path: str,
        target_size: Tuple[int, int],
    ) -> bool:
        if not PYGERBER_AVAILABLE or gf is None:
            return False
        tmp_raw = out_path + ".raw.png"
        try:
            scheme = ColorScheme(
                background_color=RGBA(r=0, g=0, b=0, a=0),
                clear_color=RGBA(r=0, g=0, b=0, a=0),
                solid_color=RGBA(r=rgba[0], g=rgba[1], b=rgba[2], a=rgba[3]),
                clear_region_color=RGBA(r=0, g=0, b=0, a=0),
                solid_region_color=RGBA(r=rgba[0], g=rgba[1], b=rgba[2], a=rgba[3]),
            )
            info = gf.get_info()
            gf.render_raster(tmp_raw, color_scheme=scheme, dpmm=dpmm, pixel_format=PixelFormatEnum.RGBA)
            if not os.path.isfile(tmp_raw):
                return False

            raw_img = Image.open(tmp_raw).convert("RGBA")
            os.remove(tmp_raw)

            min_x, min_y, max_x, max_y = [float(v) for v in bounds]
            full_w = max(int((max_x - min_x) * dpmm), 1)
            full_h = max(int((max_y - min_y) * dpmm), 1)
            aligned = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
            ox = int((float(info.min_x_mm) - min_x) * dpmm)
            oy = int((max_y - float(info.max_y_mm)) * dpmm)
            aligned.paste(raw_img, (ox, oy), raw_img)

            # Frame cleanly into standardized target_size
            tw, th = target_size
            pad = 24
            scale = min((tw - pad * 2) / full_w, (th - pad * 2) / full_h)
            nw, nh = max(1, int(full_w * scale)), max(1, int(full_h * scale))
            resized = aligned.resize((nw, nh), Image.Resampling.LANCZOS)

            final_img = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
            final_img.paste(resized, ((tw - nw) // 2, (th - nh) // 2), resized)
            final_img.save(out_path, "PNG")
            return True
        except Exception:
            if os.path.isfile(tmp_raw):
                try:
                    os.remove(tmp_raw)
                except Exception:
                    pass
            return False

    @staticmethod
    def _render_single_pygerber_layer(
        file_path: str,
        bounds: Tuple[float, float, float, float],
        rgba: Tuple[int, int, int, int],
        dpmm: int,
        out_path: str,
        target_size: Tuple[int, int],
    ) -> bool:
        if not PYGERBER_AVAILABLE or not os.path.isfile(file_path):
            return False
        try:
            gf = GerberFile.from_file(file_path, FileTypeEnum.OTHER).parse()
        except Exception:
            return False
        return GerberRasterRenderer._render_parsed_pygerber_layer(gf, bounds, rgba, dpmm, out_path, target_size)

    @staticmethod
    def render_kicad_layers(
        job_dir: str,
        layer_map: Dict[str, Any],
        drills_map: Dict[str, Any],
        output_dir: str,
        prefix: str,
        width_px: int = 720,
        height_px: int = 460,
    ) -> List[Dict[str, Any]]:
        """Render each individual Gerber and Drill file once as an aligned transparent layer PNG."""
        os.makedirs(output_dir, exist_ok=True)
        order_keys = [
            "outline", "copper_bottom", "copper_top",
            "mask_bottom", "mask_top", "silkscreen_bottom", "silkscreen_top",
        ]
        parsed_map, bounds = GerberRasterRenderer._parse_and_bounds(job_dir, layer_map, order_keys)
        min_x, min_y, max_x, max_y = bounds
        span_x = max(max_x - min_x, 10.0)
        span_y = max(max_y - min_y, 10.0)
        dpmm = max(4, min(14, int(540 / max(span_x, span_y))))

        layers_out: List[Dict[str, Any]] = []
        for key in order_keys:
            fn = (layer_map.get(key) or {}).get("file")
            gf = parsed_map.get(key)
            if not fn or gf is None:
                continue
            rgba = GerberRasterRenderer.KICAD_LAYER_COLORS.get(key, (200, 200, 200, 220))
            out_fn = f"{prefix}_layer_{key}.png"
            out_p = os.path.join(output_dir, out_fn)
            if GerberRasterRenderer._render_parsed_pygerber_layer(gf, bounds, rgba, dpmm, out_p, (width_px, height_px)):
                layers_out.append({
                    "key": key,
                    "label": GerberRasterRenderer.LAYER_LABELS.get(key, key),
                    "side": GerberRasterRenderer.LAYER_SIDES.get(key, "both"),
                    "file": fn,
                    "color": f"rgb({rgba[0]},{rgba[1]},{rgba[2]})",
                    "url": f"/bucket/thumbnail/{out_fn}",
                })

        # Render Drills overlay aligned to identical bounds
        holes = GerberRasterRenderer._parse_excellon_holes(job_dir, drills_map)
        if holes:
            out_fn = f"{prefix}_layer_drills.png"
            out_p = os.path.join(output_dir, out_fn)
            drill_img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
            draw = ImageDraw.Draw(drill_img)
            pad = 24
            scale = min((width_px - pad * 2) / span_x, (height_px - pad * 2) / span_y)
            ox = (width_px - span_x * scale) / 2.0
            oy = (height_px - span_y * scale) / 2.0
            rgba = GerberRasterRenderer.KICAD_LAYER_COLORS["drills"]
            for hx, hy, hd in holes:
                px = ox + (hx - min_x) * scale
                py = height_px - (oy + (hy - min_y) * scale)
                r = max(1.5, (hd / 2.0) * scale)
                draw.ellipse([px - r, py - r, px + r, py + r], fill=rgba)
            drill_img.save(out_p, "PNG")
            layers_out.append({
                "key": "drills",
                "label": f"Drill Holes ({len(holes)})",
                "side": "both",
                "file": ", ".join((v.get("file") or "") for v in drills_map.values() if isinstance(v, dict)),
                "color": f"rgb({rgba[0]},{rgba[1]},{rgba[2]})",
                "url": f"/bucket/thumbnail/{out_fn}",
            })

        return layers_out

    @staticmethod
    def _parse_hex_rgb(hex_color: Optional[str]) -> Optional[Tuple[int, int, int]]:
        s = (hex_color or "").strip().lstrip("#")
        if len(s) == 6:
            try:
                return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
            except Exception:
                return None
        return None

    @staticmethod
    def _resolve_side_palette(
        theme_mode: str,
        mask_color_name: str,
        silkscreen_color: str,
        surface_finish: str,
        mask_hex: Optional[str] = None,
        silk_hex: Optional[str] = None,
    ) -> Dict[str, Any]:
        canvas_palette = GerberRasterRenderer.CANVAS_THEME.get(theme_mode, GerberRasterRenderer.CANVAS_THEME["light"])
        mask_key = mask_color_name.lower()
        no_mask = (mask_key == "none")
        no_silk = (silkscreen_color.lower() == "none")
        mask_rgb = GerberRasterRenderer._parse_hex_rgb(mask_hex) or GerberRasterRenderer.MASK_RGB.get(mask_key, (21, 108, 62))
        cu_rgba = (218, 128, 42, 245) if no_mask else (
            min(mask_rgb[0] + 35, 255), min(mask_rgb[1] + 45, 255), min(mask_rgb[2] + 25, 255), 140
        )
        is_enig = "enig" in surface_finish.lower()
        pad_rgba = (232, 186, 68, 240) if is_enig else (216, 224, 232, 240)
        custom_silk = GerberRasterRenderer._parse_hex_rgb(silk_hex)
        if custom_silk and silkscreen_color.lower() not in ("white", "black", "none"):
            silk_rgba = custom_silk + (245,)
        else:
            lum = (0.299 * mask_rgb[0] + 0.587 * mask_rgb[1] + 0.114 * mask_rgb[2])
            silk_rgba = (32, 34, 38, 245) if (mask_key == "white" or lum > 185 or silkscreen_color.lower() == "black") else (248, 250, 252, 245)
        return {
            "canvas_palette": canvas_palette,
            "no_mask": no_mask,
            "no_silk": no_silk,
            "mask_rgb": mask_rgb,
            "cu_rgba": cu_rgba,
            "pad_rgba": pad_rgba,
            "silk_rgba": silk_rgba,
        }

    @staticmethod
    def _tint_cached_mask(mask_path: str, rgba: Tuple[int, int, int, int]) -> Optional[Image.Image]:
        if not os.path.isfile(mask_path):
            return None
        mask_img = Image.open(mask_path).convert("RGBA")
        alpha = mask_img.getchannel("A")
        if rgba[3] < 255:
            alpha = alpha.point(lambda a, scale=rgba[3]: (a * scale) // 255)
        tinted = Image.new("RGBA", mask_img.size, (rgba[0], rgba[1], rgba[2], 0))
        tinted.putalpha(alpha)
        return tinted

    @staticmethod
    def compose_side_from_cached_layers(
        thumbs_dir: str,
        prefix: str,
        output_png_path: str,
        dims_mm: Optional[Dict[str, Any]] = None,
        side: str = "top",
        width_px: int = 720,
        height_px: int = 460,
        theme_mode: str = "light",
        mask_color_name: str = "green",
        silkscreen_color: str = "white",
        surface_finish: str = "LeadFree_HASL",
        mask_hex: Optional[str] = None,
        silk_hex: Optional[str] = None,
    ) -> bool:
        """
        Composite Final Board Look directly from already-rendered `{prefix}_layer_*.png` alpha masks
        via fast Pillow channel tinting (~15ms, zero PyGerber parsing/rasterization).
        """
        cu_key = "copper_top" if side == "top" else "copper_bottom"
        mk_key = "mask_top" if side == "top" else "mask_bottom"
        sk_key = "silkscreen_top" if side == "top" else "silkscreen_bottom"
        has_any_layer = any(
            os.path.isfile(os.path.join(thumbs_dir, f"{prefix}_layer_{k}.png"))
            for k in (cu_key, "outline", mk_key, sk_key)
        )
        if not has_any_layer:
            return False

        os.makedirs(os.path.dirname(output_png_path), exist_ok=True)
        pal = GerberRasterRenderer._resolve_side_palette(
            theme_mode, mask_color_name, silkscreen_color, surface_finish, mask_hex, silk_hex
        )
        canvas_palette = pal["canvas_palette"]
        span_x = max(float((dims_mm or {}).get("width") or 50.0), 10.0)
        span_y = max(float((dims_mm or {}).get("height") or 50.0), 10.0)

        canvas = Image.new("RGBA", (width_px, height_px), canvas_palette["bg"])
        outline_rect = GerberRasterRenderer.get_cached_outline_rect_px(thumbs_dir, prefix)
        if outline_rect:
            ox = int(outline_rect["x"])
            oy = int(outline_rect["y"])
            bw = int(outline_rect["w"])
            bh = int(outline_rect["h"])
        else:
            pad = 24
            scale = min((width_px - pad * 2) / span_x, (height_px - pad * 2) / span_y)
            bw = int(span_x * scale)
            bh = int(span_y * scale)
            ox = (width_px - bw) // 2
            oy = (height_px - bh) // 2

        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle(
            [ox - 4, oy - 4, ox + bw + 4, oy + bh + 4],
            radius=6,
            fill=pal["mask_rgb"] + (255,),
            outline=canvas_palette["outline"],
            width=2,
        )

        layers_stack: List[Tuple[str, Tuple[int, int, int, int]]] = [(cu_key, pal["cu_rgba"])]
        if not pal["no_mask"]:
            layers_stack.append((mk_key, pal["pad_rgba"]))
        if not pal["no_silk"]:
            layers_stack.append((sk_key, pal["silk_rgba"]))
        layers_stack.append(("outline", canvas_palette["outline"]))
        layers_stack.append(("drills", canvas_palette["hole"]))

        for key, rgba in layers_stack:
            mask_p = os.path.join(thumbs_dir, f"{prefix}_layer_{key}.png")
            tinted = GerberRasterRenderer._tint_cached_mask(mask_p, rgba)
            if tinted is not None:
                if tinted.size != (width_px, height_px):
                    tinted = tinted.resize((width_px, height_px), Image.Resampling.LANCZOS)
                canvas = Image.alpha_composite(canvas, tinted)

        canvas.convert("RGB").save(output_png_path, "PNG")
        return True

    @staticmethod
    def get_cached_outline_rect_px(thumbs_dir: str, prefix: str) -> Optional[Dict[str, int]]:
        """Return exact board outline bbox {x, y, w, h} inside the cached layer PNG frame."""
        ol_png = os.path.join(thumbs_dir, f"{prefix}_layer_outline.png")
        if not os.path.isfile(ol_png):
            return None
        try:
            with Image.open(ol_png) as img:
                bbox = img.convert("RGBA").getchannel("A").getbbox()
            if bbox and (bbox[2] - bbox[0]) > 4 and (bbox[3] - bbox[1]) > 4:
                return {
                    "x": int(bbox[0]),
                    "y": int(bbox[1]),
                    "w": int(bbox[2] - bbox[0]),
                    "h": int(bbox[3] - bbox[1]),
                }
        except Exception:
            pass
        return None

    @staticmethod
    def render_side(
        job_dir: str,
        layer_map: Dict[str, Any],
        output_png_path: str,
        side: str = "top",
        width_px: int = 720,
        height_px: int = 460,
        theme_mode: str = "light",
        mask_color_name: str = "green",
        silkscreen_color: str = "white",
        surface_finish: str = "LeadFree_HASL",
        drills_map: Optional[Dict[str, Any]] = None,
        mask_hex: Optional[str] = None,
        silk_hex: Optional[str] = None,
    ) -> bool:
        """Render realistic Final Board Look (supports 'none' mask, 'none' silkscreen & custom hex colors)."""
        os.makedirs(os.path.dirname(output_png_path), exist_ok=True)
        pal = GerberRasterRenderer._resolve_side_palette(
            theme_mode, mask_color_name, silkscreen_color, surface_finish, mask_hex, silk_hex
        )
        canvas_palette = pal["canvas_palette"]
        bounds = GerberRasterRenderer._compute_bounds(job_dir, layer_map)
        min_x, min_y, max_x, max_y = bounds
        span_x = max(max_x - min_x, 10.0)
        span_y = max(max_y - min_y, 10.0)
        dpmm = max(4, min(14, int(540 / max(span_x, span_y))))

        canvas = Image.new("RGBA", (width_px, height_px), canvas_palette["bg"])
        pad = 24
        scale = min((width_px - pad * 2) / span_x, (height_px - pad * 2) / span_y)
        bw = int(span_x * scale)
        bh = int(span_y * scale)
        ox = (width_px - bw) // 2
        oy = (height_px - bh) // 2

        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle([ox - 4, oy - 4, ox + bw + 4, oy + bh + 4], radius=6, fill=pal["mask_rgb"] + (255,), outline=canvas_palette["outline"], width=2)

        cu_key = "copper_top" if side == "top" else "copper_bottom"
        mk_key = "mask_top" if side == "top" else "mask_bottom"
        sk_key = "silkscreen_top" if side == "top" else "silkscreen_bottom"

        layers_stack: List[Tuple[str, Tuple[int, int, int, int]]] = [(cu_key, pal["cu_rgba"])]
        if not pal["no_mask"]:
            layers_stack.append((mk_key, pal["pad_rgba"]))
        if not pal["no_silk"]:
            layers_stack.append((sk_key, pal["silk_rgba"]))
        layers_stack.append(("outline", canvas_palette["outline"]))

        for key, rgba in layers_stack:
            fn = (layer_map.get(key) or {}).get("file")
            if not fn:
                continue
            fp = os.path.join(job_dir, fn)
            tmp_layer = output_png_path + f".{key}.png"
            if GerberRasterRenderer._render_single_pygerber_layer(fp, bounds, rgba, dpmm, tmp_layer, (width_px, height_px)):
                l_img = Image.open(tmp_layer).convert("RGBA")
                os.remove(tmp_layer)
                canvas = Image.alpha_composite(canvas, l_img)

        # Overlay drilled holes cleanly
        if drills_map:
            holes = GerberRasterRenderer._parse_excellon_holes(job_dir, drills_map)
            if holes:
                h_draw = ImageDraw.Draw(canvas)
                for hx, hy, hd in holes:
                    px = ox + (hx - min_x) * scale
                    py = height_px - (oy + (hy - min_y) * scale)
                    r = max(1.4, (hd / 2.0) * scale)
                    h_draw.ellipse([px - r, py - r, px + r, py + r], fill=canvas_palette["hole"])

        canvas.convert("RGB").save(output_png_path, "PNG")
        return True

    @staticmethod
    def render_job_thumbnail(
        job_dir: str,
        layer_map: Dict[str, Any],
        drills_map: Dict[str, Any],
        output_png_path: str,
        width_px: int = 720,
        height_px: int = 460,
        theme_mode: str = "light",
        mask_color_name: str = "green",
        silkscreen_color: str = "white",
        surface_finish: str = "LeadFree_HASL",
        mask_hex: Optional[str] = None,
        silk_hex: Optional[str] = None,
    ) -> bool:
        return GerberRasterRenderer.render_side(
            job_dir=job_dir,
            layer_map=layer_map,
            output_png_path=output_png_path,
            side="top",
            width_px=width_px,
            height_px=height_px,
            theme_mode=theme_mode,
            mask_color_name=mask_color_name,
            silkscreen_color=silkscreen_color,
            surface_finish=surface_finish,
            drills_map=drills_map,
            mask_hex=mask_hex,
            silk_hex=silk_hex,
        )
