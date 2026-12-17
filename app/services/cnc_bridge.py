"""
Lazy Bridge to gcode_paralel_manufacture.py CNC & Peripheral Controller Functions.
Allows the Web App Job View (embedded gcode_paralel_manufacture UI) to talk directly
to FluidNC (WiFi/USB Serial), STM32 Inkjet Printer, Bed Heightmap, and 4-Pt Edge Alignment,
while resolving G-code assets from storage/buckets/gcode_packages/<job_id>/gcode/.
"""
import os
import sys
import json
import threading
import importlib.util
from typing import Optional

from app.config import BASE_DIR

_LOCK = threading.Lock()
_MOD = None


def get_pipeline_module():
    """Load gcode_paralel_manufacture.py once with bytecode disabled."""
    global _MOD
    if _MOD is not None:
        return _MOD
    with _LOCK:
        if _MOD is None:
            sys.dont_write_bytecode = True
            script_path = os.path.join(BASE_DIR, "gcode_paralel_manufacture.py")
            spec = importlib.util.spec_from_file_location("gcode_paralel_manufacture_bridge", script_path)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            _MOD = mod
    return _MOD


def resolve_gcode_path(
    filename: str,
    bucket_fs,
    job_id: Optional[str] = None,
    prefer_leveled: bool = False,
) -> tuple[Optional[str], bool]:
    """
    Find a G-code/Job file by filename.
    Returns (file_path, is_macro).
    Search order:
      1. macros/<filename> (macros always run without board-alignment warp)
      2. When prefer_leveled=True: storage/buckets/gcode_packages/<job_id>/leveled/<filename>
      3. Explicit job bucket storage/buckets/gcode_packages/<job_id>/gcode/<filename>
      4. Any job bucket storage/buckets/gcode_packages/*/gcode/<filename>
      5. Legacy root manufacture_gcode/<filename>
    """
    fname = os.path.basename((filename or "").strip())
    if not fname:
        return None, False

    macro_p = os.path.join(BASE_DIR, "macros", fname)
    if os.path.isfile(macro_p):
        return macro_p, True

    if prefer_leveled and job_id:
        lp = bucket_fs.get_job_asset_path(job_id, "leveled", fname)
        if lp:
            return lp, False

    if job_id:
        jp = bucket_fs.get_job_asset_path(job_id, "gcode", fname)
        if jp:
            return jp, False

    pkgs_dir = bucket_fs.buckets.get("gcode_packages", "")
    if pkgs_dir and os.path.isdir(pkgs_dir):
        if prefer_leveled:
            for entry in sorted(os.listdir(pkgs_dir)):
                cand_l = os.path.join(pkgs_dir, entry, "leveled", fname)
                if os.path.isfile(cand_l):
                    return cand_l, False
        for entry in sorted(os.listdir(pkgs_dir)):
            cand = os.path.join(pkgs_dir, entry, "gcode", fname)
            if os.path.isfile(cand):
                return cand, False

    legacy_p = os.path.join(BASE_DIR, "manufacture_gcode", fname)
    if os.path.isfile(legacy_p):
        return legacy_p, False
    for root, _, files in os.walk(os.path.join(BASE_DIR, "manufacture_gcode")):
        if fname in files:
            return os.path.join(root, fname), False

    return None, False


def extract_job_id_from_headers(headers) -> Optional[str]:
    """Infer job_id from X-Job-Id header or Referer (/bucket/job/<job_id>/guides/...)."""
    jid = headers.get("X-Job-Id")
    if jid:
        return jid.strip()
    ref = headers.get("Referer", "")
    marker = "/bucket/job/"
    if marker in ref:
        after = ref.split(marker, 1)[1]
        return after.split("/", 1)[0].strip() or None
    return None
