"""
Machine Configuration Parser, Normalizer, & Kinematics-Aware Machining Time Estimator.

Supports importing CNC controller configurations across:
  - FluidNC YAML (`config.yaml` / `.yml`)
  - GRBL / grblHAL `$$` settings dumps
  - Klipper `printer.cfg`
  - Marlin `M503` / `Configuration.h`
  - KiBlocks JSON machine profiles

Uses the active machine's axis max rates (mm/min), axis accelerations (mm/s^2),
junction deviation, and setup/M0/tool-change overheads to calculate accurate
per-file and per-job machining durations with trapezoidal/triangular motion planning.
"""
import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

try:
    import yaml  # PyYAML
except ImportError:  # pragma: no cover
    yaml = None


DEFAULT_KINEMATICS: Dict[str, float] = {
    "max_rate_x_mm_min": 2000.0,
    "max_rate_y_mm_min": 2000.0,
    "max_rate_z_mm_min": 600.0,
    "accel_x_mm_s2": 150.0,
    "accel_y_mm_s2": 150.0,
    "accel_z_mm_s2": 50.0,
    "junction_deviation_mm": 0.01,
    "arc_tolerance_mm": 0.002,
    "steps_per_mm_x": 800.0,
    "steps_per_mm_y": 800.0,
    "steps_per_mm_z": 800.0,
    "max_travel_z_mm": 45.0,
    "spindle_spinup_sec": 1.5,
    "tool_change_sec": 30.0,
    "m0_confirm_sec": 15.0,
    "time_calibration_factor": 1.0,
}


def format_duration_hms(seconds: float) -> str:
    """Format duration cleanly for UI badges (e.g. '42s', '6m 18s', '1h 14m')."""
    s = max(0, int(round(float(seconds or 0.0))))
    if s < 60:
        return f"{s}s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m}m {sec:02d}s" if sec else f"{m}m"
    h, rem_m = divmod(m, 60)
    return f"{h}h {rem_m:02d}m" if rem_m else f"{h}h"


def _clamp_float(val: Any, default: float, min_v: float, max_v: float, digits: int = 4) -> float:
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return round(max(min_v, min(max_v, f)), digits)
    except (TypeError, ValueError):
        return default


def normalize_kinematics(raw: Optional[Dict[str, Any]], fallback: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """Normalize machine kinematics bounds cleanly without mutating inputs."""
    src = raw if isinstance(raw, dict) else {}
    fb = fallback if isinstance(fallback, dict) else {}

    def _get(k: str, min_v: float, max_v: float, digits: int = 3) -> float:
        d = _clamp_float(fb.get(k, DEFAULT_KINEMATICS[k]), DEFAULT_KINEMATICS[k], min_v, max_v, digits)
        return _clamp_float(src.get(k, d), d, min_v, max_v, digits)

    return {
        "max_rate_x_mm_min": _get("max_rate_x_mm_min", 30.0, 60000.0, 2),
        "max_rate_y_mm_min": _get("max_rate_y_mm_min", 30.0, 60000.0, 2),
        "max_rate_z_mm_min": _get("max_rate_z_mm_min", 15.0, 20000.0, 2),
        "accel_x_mm_s2": _get("accel_x_mm_s2", 5.0, 20000.0, 2),
        "accel_y_mm_s2": _get("accel_y_mm_s2", 5.0, 20000.0, 2),
        "accel_z_mm_s2": _get("accel_z_mm_s2", 2.0, 10000.0, 2),
        "junction_deviation_mm": _get("junction_deviation_mm", 0.0005, 2.0, 4),
        "arc_tolerance_mm": _get("arc_tolerance_mm", 0.0005, 1.0, 4),
        "steps_per_mm_x": _get("steps_per_mm_x", 1.0, 50000.0, 3),
        "steps_per_mm_y": _get("steps_per_mm_y", 1.0, 50000.0, 3),
        "steps_per_mm_z": _get("steps_per_mm_z", 1.0, 50000.0, 3),
        "max_travel_z_mm": _get("max_travel_z_mm", 5.0, 1000.0, 2),
        "spindle_spinup_sec": _get("spindle_spinup_sec", 0.0, 30.0, 2),
        "tool_change_sec": _get("tool_change_sec", 0.0, 600.0, 1),
        "m0_confirm_sec": _get("m0_confirm_sec", 0.0, 600.0, 1),
        "time_calibration_factor": _get("time_calibration_factor", 0.5, 3.0, 3),
    }


def kinematics_signature(kin: Dict[str, Any]) -> str:
    n = normalize_kinematics(kin)
    keys = (
        "max_rate_x_mm_min", "max_rate_y_mm_min", "max_rate_z_mm_min",
        "accel_x_mm_s2", "accel_y_mm_s2", "accel_z_mm_s2",
        "junction_deviation_mm", "spindle_spinup_sec", "m0_confirm_sec",
        "tool_change_sec", "time_calibration_factor",
    )
    return "|".join(f"{k}={n[k]}" for k in keys)


def _extract_fluidnc_speed_map_rpm(text_or_obj: Any) -> Optional[int]:
    """Parse FluidNC `speed_map: 0=0.000% 10000=100.000%` or dict keys for max RPM."""
    if not text_or_obj:
        return None
    s = str(text_or_obj)
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*=", s)
    if matches:
        rpms = [float(x) for x in matches]
        top = max(rpms)
        if top > 0:
            return int(round(top))
    return None


def _coerce_yaml_scalar(val: str) -> Any:
    s = val.strip()
    if not s:
        return ""
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    try:
        if re.fullmatch(r"-?\d+", s):
            return int(s)
        if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
            return float(s)
    except ValueError:
        pass
    return s


def _load_yaml_fallback(raw_text: str) -> Optional[Dict[str, Any]]:
    """Zero-dependency nested mapping parser for FluidNC config.yaml files."""
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Dict[str, Any]]] = [(-1, root)]
    for raw in raw_text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        # Strip inline `# comment` when preceded by whitespace and not inside quotes
        cleaned = re.sub(r"\s+#.*$", "", raw.rstrip())
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.strip()
        if stripped.startswith("- "):
            continue
        if ":" not in stripped:
            continue
        k, v = stripped.split(":", 1)
        key = k.strip().strip('"').strip("'")
        val_str = v.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if val_str == "":
            child: Dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _coerce_yaml_scalar(val_str)
    return root if root else None


def _parse_fluidnc_yaml(raw_text: str) -> Optional[Dict[str, Any]]:
    if re.search(r"^\s*\[(printer|stepper_x|stepper_y|mcu)\]", raw_text, re.MULTILINE | re.IGNORECASE):
        return None
    doc = None
    if yaml is not None:
        try:
            doc = yaml.safe_load(raw_text)
        except Exception:
            doc = None
    if doc is None:
        doc = _load_yaml_fallback(raw_text)
    if not isinstance(doc, dict):
        return None
    # Verify it looks like a FluidNC YAML configuration
    fluid_keys = {"board", "axes", "stepping", "kinematics", "name", "PWM", "spindle", "probe", "start", "wifi", "uart1", "i2so"}
    if not any(k in doc for k in fluid_keys):
        return None

    detected: List[str] = []
    warnings: List[str] = []
    kin: Dict[str, float] = {}
    wa: Dict[str, Any] = {}
    zp: Dict[str, Any] = {}
    extra: Dict[str, Any] = {}

    if doc.get("name"):
        extra["name"] = str(doc["name"]).strip()[:80]
        detected.append(f"name={extra['name']}")
    if doc.get("board"):
        extra["board"] = str(doc["board"]).strip()
        detected.append(f"board={extra['board']}")
    if "arc_tolerance_mm" in doc:
        kin["arc_tolerance_mm"] = float(doc["arc_tolerance_mm"])
        detected.append(f"arc_tolerance_mm={doc['arc_tolerance_mm']}")
    if "junction_deviation_mm" in doc:
        kin["junction_deviation_mm"] = float(doc["junction_deviation_mm"])
        detected.append(f"junction_deviation_mm={doc['junction_deviation_mm']}")

    # Kinematics subsection (e.g. kinematics: Cartesian: ...)
    ksec = doc.get("kinematics")
    if isinstance(ksec, dict):
        for sub_name, sub_val in ksec.items():
            if isinstance(sub_val, dict):
                if "junction_deviation_mm" in sub_val:
                    kin["junction_deviation_mm"] = float(sub_val["junction_deviation_mm"])
                if "arc_tolerance_mm" in sub_val:
                    kin["arc_tolerance_mm"] = float(sub_val["arc_tolerance_mm"])
                detected.append(f"kinematics={sub_name}")

    axes = doc.get("axes")
    if isinstance(axes, dict):
        for ax, travel_key, mill_key, rate_k, acc_k, step_k in (
            ("x", "bed_travel_x_mm", "bed_milling_x_mm", "max_rate_x_mm_min", "accel_x_mm_s2", "steps_per_mm_x"),
            ("y", "bed_travel_y_mm", "bed_milling_y_mm", "max_rate_y_mm_min", "accel_y_mm_s2", "steps_per_mm_y"),
            ("z", "max_travel_z_mm", None, "max_rate_z_mm_min", "accel_z_mm_s2", "steps_per_mm_z"),
        ):
            ax_obj = axes.get(ax)
            if not isinstance(ax_obj, dict):
                continue
            if ax_obj.get("max_rate_mm_per_min") is not None:
                kin[rate_k] = float(ax_obj["max_rate_mm_per_min"])
                detected.append(f"{ax}.max_rate={kin[rate_k]:.0f} mm/min")
            if ax_obj.get("acceleration_mm_per_sec2") is not None:
                kin[acc_k] = float(ax_obj["acceleration_mm_per_sec2"])
                detected.append(f"{ax}.accel={kin[acc_k]:.0f} mm/s²")
            if ax_obj.get("steps_per_mm") is not None:
                kin[step_k] = float(ax_obj["steps_per_mm"])
            if ax_obj.get("max_travel_mm") is not None:
                mt = float(ax_obj["max_travel_mm"])
                if ax == "z":
                    kin["max_travel_z_mm"] = mt
                else:
                    wa[travel_key] = mt
                    margin = 15.0 if ax == "x" else 5.0
                    if mt > margin + 20.0:
                        wa[mill_key] = round(mt - margin, 1)
                detected.append(f"{ax}.max_travel={mt:.1f} mm")
            homing = ax_obj.get("homing")
            if isinstance(homing, dict) and homing.get("mpos_mm") is not None:
                detected.append(f"{ax}.homing.mpos={homing['mpos_mm']}")

    # Spindle configuration sections supported by FluidNC
    for sp_key in ("PWM", "Bescor", "0_to_10v", "Huanyang", "H100", "YL620", "NowForever", "Laser", "spindle"):
        sp_obj = doc.get(sp_key)
        if not isinstance(sp_obj, dict):
            continue
        rpm = None
        if sp_obj.get("max_rpm") is not None:
            rpm = int(float(sp_obj["max_rpm"]))
        elif sp_obj.get("speed_map"):
            rpm = _extract_fluidnc_speed_map_rpm(sp_obj.get("speed_map"))
        if rpm is not None and rpm > 0:
            wa["spindle_max_rpm"] = rpm
            detected.append(f"spindle_max_rpm={rpm}")
        if sp_obj.get("spinup_ms") is not None:
            kin["spindle_spinup_sec"] = round(float(sp_obj["spinup_ms"]) / 1000.0, 2)
            detected.append(f"spinup={kin['spindle_spinup_sec']}s")
        if sp_key == "Laser":
            warnings.append("Laser spindle block detected; verify spindle RPM settings for PCB milling.")
        break

    probe = doc.get("probe")
    if isinstance(probe, dict) and probe.get("pin"):
        zp["enabled"] = True
        detected.append(f"probe.pin={probe['pin']}")

    uart1 = doc.get("uart1") or doc.get("uart0")
    if isinstance(uart1, dict) and uart1.get("baud"):
        try:
            extra["baudrate"] = int(uart1["baud"])
        except (TypeError, ValueError):
            pass

    if not detected:
        warnings.append("YAML loaded cleanly, though no standard FluidNC axes keys were found.")

    return {
        "format": "fluidnc_yaml",
        "firmware": "fluidnc",
        **extra,
        "work_area": wa,
        "z_probe": zp,
        "kinematics": normalize_kinematics(kin),
        "detected_fields": detected,
        "warnings": warnings,
    }


def _parse_grbl_settings(raw_text: str) -> Optional[Dict[str, Any]]:
    pairs: Dict[int, float] = {}
    for line in raw_text.splitlines():
        clean = line.strip()
        m = re.match(r"^\$(\d+)\s*=\s*(-?\d+(?:\.\d+)?)", clean)
        if m:
            pairs[int(m.group(1))] = float(m.group(2))
    if not pairs:
        return None

    detected: List[str] = []
    warnings: List[str] = []
    kin: Dict[str, float] = {}
    wa: Dict[str, Any] = {}

    grbl_kin_map = {
        11: ("junction_deviation_mm", "junction_dev"),
        12: ("arc_tolerance_mm", "arc_tol"),
        100: ("steps_per_mm_x", "X steps/mm"),
        101: ("steps_per_mm_y", "Y steps/mm"),
        102: ("steps_per_mm_z", "Z steps/mm"),
        110: ("max_rate_x_mm_min", "X max_rate"),
        111: ("max_rate_y_mm_min", "Y max_rate"),
        112: ("max_rate_z_mm_min", "Z max_rate"),
        120: ("accel_x_mm_s2", "X accel"),
        121: ("accel_y_mm_s2", "Y accel"),
        122: ("accel_z_mm_s2", "Z accel"),
        132: ("max_travel_z_mm", "Z max_travel"),
    }
    for code, (k_name, lbl) in grbl_kin_map.items():
        if code in pairs:
            kin[k_name] = pairs[code]
            detected.append(f"${code} {lbl}={pairs[code]:g}")

    if 130 in pairs:
        wa["bed_travel_x_mm"] = pairs[130]
        if pairs[130] > 35.0:
            wa["bed_milling_x_mm"] = round(pairs[130] - 15.0, 1)
        detected.append(f"$130 X travel={pairs[130]:g} mm")
    if 131 in pairs:
        wa["bed_travel_y_mm"] = pairs[131]
        if pairs[131] > 25.0:
            wa["bed_milling_y_mm"] = round(pairs[131] - 5.0, 1)
        detected.append(f"$131 Y travel={pairs[131]:g} mm")
    if 30 in pairs and pairs[30] > 0:
        wa["spindle_max_rpm"] = int(round(pairs[30]))
        detected.append(f"$30 max_rpm={wa['spindle_max_rpm']}")
    if 32 in pairs and int(pairs[32]) == 1:
        warnings.append("GRBL $32=1 (Laser Mode) is enabled; disable ($32=0) before PCB spindle milling.")

    return {
        "format": "grbl_settings",
        "firmware": "grbl",
        "work_area": wa,
        "z_probe": {},
        "kinematics": normalize_kinematics(kin),
        "detected_fields": detected,
        "warnings": warnings,
    }


def _parse_klipper_cfg(raw_text: str) -> Optional[Dict[str, Any]]:
    section_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    sections: Dict[str, Dict[str, str]] = {}
    cur = ""
    for line in raw_text.splitlines():
        stripped = line.split("#", 1)[0].split(";", 1)[0].strip()
        if not stripped:
            continue
        sm = section_re.match(stripped)
        if sm:
            cur = sm.group(1).strip().lower()
            sections.setdefault(cur, {})
            continue
        if cur and ":" in stripped:
            k, v = stripped.split(":", 1)
            sections[cur][k.strip().lower()] = v.strip()
        elif cur and "=" in stripped:
            k, v = stripped.split("=", 1)
            sections[cur][k.strip().lower()] = v.strip()

    if "printer" not in sections and "stepper_x" not in sections:
        return None

    kin: Dict[str, float] = {}
    wa: Dict[str, Any] = {}
    detected: List[str] = []

    pr = sections.get("printer", {})
    if pr.get("max_velocity"):
        try:
            mv = float(pr["max_velocity"]) * 60.0
            kin["max_rate_x_mm_min"] = mv
            kin["max_rate_y_mm_min"] = mv
            detected.append(f"max_velocity={mv:.0f} mm/min")
        except ValueError:
            pass
    if pr.get("max_accel"):
        try:
            ma = float(pr["max_accel"])
            kin["accel_x_mm_s2"] = ma
            kin["accel_y_mm_s2"] = ma
            detected.append(f"max_accel={ma:.0f} mm/s²")
        except ValueError:
            pass
    if pr.get("max_z_velocity"):
        try:
            kin["max_rate_z_mm_min"] = float(pr["max_z_velocity"]) * 60.0
            detected.append(f"max_z_velocity={kin['max_rate_z_mm_min']:.0f} mm/min")
        except ValueError:
            pass
    if pr.get("max_z_accel"):
        try:
            kin["accel_z_mm_s2"] = float(pr["max_z_accel"])
        except ValueError:
            pass

    for sec, travel_key, mill_key, is_z in (
        ("stepper_x", "bed_travel_x_mm", "bed_milling_x_mm", False),
        ("stepper_y", "bed_travel_y_mm", "bed_milling_y_mm", False),
        ("stepper_z", "max_travel_z_mm", None, True),
    ):
        pm = sections.get(sec, {}).get("position_max")
        if pm is not None:
            try:
                val = float(pm)
                if is_z:
                    kin["max_travel_z_mm"] = val
                else:
                    wa[travel_key] = val
                    margin = 15.0 if "x" in sec else 5.0
                    if val > margin + 20.0:
                        wa[mill_key] = round(val - margin, 1)
                detected.append(f"{sec}.position_max={val:.1f} mm")
            except ValueError:
                pass

    if not detected:
        return None

    return {
        "format": "klipper_cfg",
        "firmware": "klipper",
        "work_area": wa,
        "z_probe": {},
        "kinematics": normalize_kinematics(kin),
        "detected_fields": detected,
        "warnings": [],
    }


def _parse_marlin_m503(raw_text: str) -> Optional[Dict[str, Any]]:
    kin: Dict[str, float] = {}
    wa: Dict[str, Any] = {}
    detected: List[str] = []

    for raw in raw_text.splitlines():
        up = raw.split(";", 1)[0].strip().upper()
        if up.startswith("M203 "):
            for axis, key in (("X", "max_rate_x_mm_min"), ("Y", "max_rate_y_mm_min"), ("Z", "max_rate_z_mm_min")):
                m = re.search(rf"\b{axis}(\d+(?:\.\d+)?)", up)
                if m:
                    kin[key] = float(m.group(1)) * 60.0  # Marlin M203 is mm/s
                    detected.append(f"M203 {axis}={kin[key]:.0f} mm/min")
        elif up.startswith("M201 "):
            for axis, key in (("X", "accel_x_mm_s2"), ("Y", "accel_y_mm_s2"), ("Z", "accel_z_mm_s2")):
                m = re.search(rf"\b{axis}(\d+(?:\.\d+)?)", up)
                if m:
                    kin[key] = float(m.group(1))
                    detected.append(f"M201 {axis}={kin[key]:.0f} mm/s²")
        elif up.startswith("M92 "):
            for axis, key in (("X", "steps_per_mm_x"), ("Y", "steps_per_mm_y"), ("Z", "steps_per_mm_z")):
                m = re.search(rf"\b{axis}(\d+(?:\.\d+)?)", up)
                if m:
                    kin[key] = float(m.group(1))
        elif up.startswith("M205 "):
            mj = re.search(r"\bJ(\d+(?:\.\d+)?)", up)
            if mj:
                kin["junction_deviation_mm"] = float(mj.group(1))
                detected.append(f"M205 J={kin['junction_deviation_mm']}")
        elif "X_BED_SIZE" in raw:
            m = re.search(r"X_BED_SIZE\s+(\d+(?:\.\d+)?)", raw)
            if m:
                wa["bed_travel_x_mm"] = float(m.group(1))
        elif "Y_BED_SIZE" in raw:
            m = re.search(r"Y_BED_SIZE\s+(\d+(?:\.\d+)?)", raw)
            if m:
                wa["bed_travel_y_mm"] = float(m.group(1))

    if not detected and not wa:
        return None

    return {
        "format": "marlin_m503",
        "firmware": "marlin",
        "work_area": wa,
        "z_probe": {},
        "kinematics": normalize_kinematics(kin),
        "detected_fields": detected,
        "warnings": [],
    }


def _parse_json_profile(raw_text: str) -> Optional[Dict[str, Any]]:
    try:
        obj = json.loads(raw_text)
    except Exception:
        return None
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        obj = obj[0]
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("machine"), dict):
        obj = obj["machine"]

    has_machine_keys = any(k in obj for k in ("work_area", "kinematics", "firmware", "z_probe", "machine_id"))
    if not has_machine_keys:
        return None

    kin = normalize_kinematics(obj.get("kinematics") if isinstance(obj.get("kinematics"), dict) else {})
    wa = obj.get("work_area") if isinstance(obj.get("work_area"), dict) else {}
    zp = obj.get("z_probe") if isinstance(obj.get("z_probe"), dict) else {}
    detected = [f"JSON profile: {obj.get('name') or obj.get('machine_id') or 'imported'}"]
    for k in ("max_rate_x_mm_min", "max_rate_y_mm_min", "max_rate_z_mm_min", "accel_x_mm_s2"):
        detected.append(f"{k}={kin[k]:g}")

    return {
        "format": "json_profile",
        "firmware": str(obj.get("firmware") or "fluidnc").lower().strip(),
        "name": str(obj.get("name") or "").strip(),
        "host": obj.get("host"),
        "net_port": obj.get("net_port"),
        "transport": obj.get("transport"),
        "serial_port": obj.get("serial_port"),
        "baudrate": obj.get("baudrate"),
        "work_area": wa,
        "z_probe": zp,
        "kinematics": kin,
        "detected_fields": detected,
        "warnings": [],
    }


def parse_machine_config_text(raw_text: str, filename: str = "") -> Dict[str, Any]:
    """
    Auto-detect and parse FluidNC YAML, GRBL `$$`, Klipper `printer.cfg`,
    Marlin `M503`, or JSON machine profile text.
    """
    text = (raw_text or "").strip()
    if not text:
        return {"success": False, "error": "Configuration text is empty."}

    ext = os.path.splitext(filename or "")[1].lower()
    has_klipper_ini = bool(re.search(r"^\s*\[(printer|stepper_x|stepper_y|mcu)\]", text, re.MULTILINE | re.IGNORECASE))
    parsers = []
    if ext == ".json" or text.startswith("{") or text.startswith("[") and not has_klipper_ini:
        parsers.extend([_parse_json_profile, _parse_fluidnc_yaml, _parse_grbl_settings, _parse_klipper_cfg, _parse_marlin_m503])
    elif ext in (".cfg", ".conf", ".ini") or has_klipper_ini:
        parsers.extend([_parse_klipper_cfg, _parse_fluidnc_yaml, _parse_grbl_settings, _parse_marlin_m503, _parse_json_profile])
    elif ext in (".yaml", ".yml"):
        parsers.extend([_parse_fluidnc_yaml, _parse_grbl_settings, _parse_klipper_cfg, _parse_marlin_m503, _parse_json_profile])
    else:
        parsers.extend([_parse_fluidnc_yaml, _parse_grbl_settings, _parse_klipper_cfg, _parse_marlin_m503, _parse_json_profile])

    for fn in parsers:
        parsed = fn(text)
        if parsed:
            return {"success": True, **parsed}

    return {
        "success": False,
        "error": (
            "Could not recognize controller configuration format. "
            "Supported formats: FluidNC config.yaml, GRBL $$, Klipper printer.cfg, Marlin M503, or JSON profile."
        ),
    }


def _axis_limited_speed_and_accel(
    dx: float,
    dy: float,
    dz: float,
    length: float,
    is_rapid: bool,
    feed_mm_s: float,
    rx_s: float,
    ry_s: float,
    rz_s: float,
    ax: float,
    ay: float,
    az: float,
) -> Tuple[float, float]:
    ux = abs(dx) / length
    uy = abs(dy) / length
    uz = abs(dz) / length

    v_cap = 1e9
    a_eff = 1e9
    if ux > 1e-9:
        v_cap = min(v_cap, rx_s / ux)
        a_eff = min(a_eff, ax / ux)
    if uy > 1e-9:
        v_cap = min(v_cap, ry_s / uy)
        a_eff = min(a_eff, ay / uy)
    if uz > 1e-9:
        v_cap = min(v_cap, rz_s / uz)
        a_eff = min(a_eff, az / uz)

    v_max = v_cap if is_rapid else min(max(0.1, feed_mm_s), v_cap)
    return max(0.05, v_max), max(0.5, a_eff)


def _trapezoidal_segment_time(length: float, v_in: float, v_out: float, v_max: float, a_eff: float) -> float:
    """Exact 1D trapezoidal/triangular move duration given entry/exit speeds, cruise speed, and accel."""
    if length <= 1e-9:
        return 0.0
    v_in = min(v_in, v_max)
    v_out = min(v_out, v_max)
    # Distance threshold to reach v_max
    reach_dist = ((v_max * v_max - v_in * v_in) + (v_max * v_max - v_out * v_out)) / (2.0 * a_eff)
    if length >= reach_dist:
        t_up = (v_max - v_in) / a_eff
        t_dn = (v_max - v_out) / a_eff
        t_cruise = (length - reach_dist) / v_max
        return max(0.0, t_up + t_cruise + t_dn)

    # Triangular profile peaking at v_peak < v_max
    v_peak_sq = max(v_in * v_in, v_out * v_out, a_eff * length + 0.5 * (v_in * v_in + v_out * v_out))
    v_peak = math.sqrt(max(0.0, v_peak_sq))
    return max(0.0, (v_peak - v_in) / a_eff + (v_peak - v_out) / a_eff)


def _arc_length_and_dirs(
    x: float, y: float, z: float,
    nx: float, ny: float, nz: float,
    i_off: float, j_off: float,
    r_val: Optional[float],
    clockwise: bool,
) -> Tuple[float, Tuple[float, float, float], Tuple[float, float, float]]:
    """Compute true 3D helical/planar arc length and entry/exit unit tangent vectors."""
    dx = nx - x
    dy = ny - y
    dz = nz - z
    if r_val is not None and abs(r_val) > 1e-6:
        chord = math.hypot(dx, dy)
        r = abs(r_val)
        if chord > 1e-9 and chord <= 2.0 * r + 1e-6:
            h = math.sqrt(max(0.0, r * r - (chord * 0.5) ** 2))
            mx, my = (x + nx) * 0.5, (y + ny) * 0.5
            ux_c, uy_c = dx / chord, dy / chord
            # Choose center side based on CW/CCW and sign of R
            sign = -1.0 if ((clockwise and r_val > 0) or (not clockwise and r_val < 0)) else 1.0
            cx = mx + sign * (-uy_c) * h
            cy = my + sign * ux_c * h
        else:
            cx, cy = x + i_off, y + j_off
    else:
        cx, cy = x + i_off, y + j_off

    sx, sy = x - cx, y - cy
    ex, ey = nx - cx, ny - cy
    rad = math.hypot(sx, sy)
    if rad < 1e-6:
        L = math.hypot(dx, dy, dz)
        if L <= 1e-9:
            return 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        u = (dx / L, dy / L, dz / L)
        return L, u, u

    ang1 = math.atan2(sy, sx)
    ang2 = math.atan2(ey, ex)
    sweep = (ang1 - ang2) if clockwise else (ang2 - ang1)
    if sweep <= 1e-6:
        if math.hypot(dx, dy) < 1e-4:
            sweep = 2.0 * math.pi
        else:
            sweep = sweep % (2.0 * math.pi)
    xy_arc = rad * sweep
    L = math.hypot(xy_arc, dz)
    if L <= 1e-9:
        return 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)

    # Tangent direction at start & end
    if clockwise:
        t1x, t1y = sy / rad, -sx / rad
        t2x, t2y = ey / rad, -ex / rad
    else:
        t1x, t1y = -sy / rad, sx / rad
        t2x, t2y = -ey / rad, ex / rad
    xy_scale = xy_arc / L
    uz = dz / L
    u_in = (t1x * xy_scale, t1y * xy_scale, uz)
    u_out = (t2x * xy_scale, t2y * xy_scale, uz)
    return L, u_in, u_out


_TOKEN_NUM_RE = re.compile(r"([XYZIJRFP])(-?\d+(?:\.\d+)?)")
_GCODE_M_RE = re.compile(r"\bG0*([0-4])\b")
_PAREN_RE = re.compile(r"\([^)]*\)")


def _parse_gcode_moves(gcode_text: str) -> Dict[str, Any]:
    """
    Parse G-code once into machine-independent move geometry records:
      (dx, dy, dz, length, feed_mm_s, is_rapid, is_plunge, u_in, u_out)
    """
    x = 0.0
    y = 0.0
    z = 5.0
    abs_mode = True
    unit_scale = 1.0
    motion = 0
    feed_mm_min = 300.0

    dwell_sec = 0.0
    m0_count = 0
    tool_changes = 0
    cut_dist = 0.0
    rapid_dist = 0.0
    plunge_count = 0
    line_count = 0

    moves: List[Tuple[float, float, float, float, float, bool, bool, Tuple[float, float, float], Tuple[float, float, float]]] = []
    sqrt = math.sqrt
    findall = _TOKEN_NUM_RE.findall

    for raw in (gcode_text or "").splitlines():
        line_count += 1
        s = raw.split(";", 1)[0]
        if "(" in s:
            s = _PAREN_RE.sub("", s)
        s = s.strip().upper()
        if not s:
            continue

        if "M" in s:
            if re.search(r"\bM0*[01]\b", s):
                m0_count += 1
            if re.search(r"\bM0*6\b", s):
                tool_changes += 1

        gm_code = None
        if "G" in s:
            if "G90" in s:
                abs_mode = True
            elif "G91" in s:
                abs_mode = False
            if "G20" in s:
                unit_scale = 25.4
            elif "G21" in s:
                unit_scale = 1.0
            gm = _GCODE_M_RE.search(s)
            if gm:
                gm_code = int(gm.group(1))
                motion = gm_code

        words = {}
        for k, v in findall(s):
            words[k] = float(v)

        if "F" in words:
            feed_mm_min = max(10.0, words["F"] * unit_scale)

        if gm_code == 4:
            if "P" in words:
                p_val = max(0.0, words["P"])
                dwell_sec += (p_val / 1000.0) if p_val > 200.0 else p_val
            elif "S" in words:
                dwell_sec += max(0.0, words["S"])
            motion = 0
            continue

        has_x = "X" in words
        has_y = "Y" in words
        has_z = "Z" in words
        if not (has_x or has_y or has_z or (motion in (2, 3) and ("I" in words or "J" in words))):
            continue

        nx = (words["X"] * unit_scale if abs_mode else x + words["X"] * unit_scale) if has_x else x
        ny = (words["Y"] * unit_scale if abs_mode else y + words["Y"] * unit_scale) if has_y else y
        nz = (words["Z"] * unit_scale if abs_mode else z + words["Z"] * unit_scale) if has_z else z

        dx = nx - x
        dy = ny - y
        dz = nz - z
        if abs(dx) < 1e-8 and abs(dy) < 1e-8 and abs(dz) < 1e-8 and motion not in (2, 3):
            continue

        is_arc = (motion in (2, 3)) and (has_x or has_y or "I" in words or "J" in words)
        if is_arc:
            i_off = words.get("I", 0.0) * unit_scale
            j_off = words.get("J", 0.0) * unit_scale
            r_val = words["R"] * unit_scale if "R" in words else None
            length, u_in, u_out = _arc_length_and_dirs(x, y, z, nx, ny, nz, i_off, j_off, r_val, motion == 2)
        else:
            length = sqrt(dx * dx + dy * dy + dz * dz)
            if length > 1e-9:
                inv_l = 1.0 / length
                u = (dx * inv_l, dy * inv_l, dz * inv_l)
                u_in = u_out = u
            else:
                u_in = u_out = (0.0, 0.0, 0.0)

        if length <= 1e-7:
            x, y, z = nx, ny, nz
            continue

        is_rapid = (motion == 0)
        is_plunge = (abs(dx) < 1e-6 and abs(dy) < 1e-6 and dz < -1e-6 and nz < 0.0)
        if is_plunge:
            plunge_count += 1
        if is_rapid:
            rapid_dist += length
        else:
            cut_dist += length

        moves.append((dx, dy, dz, length, feed_mm_min / 60.0, is_rapid, is_plunge, u_in, u_out))
        x, y, z = nx, ny, nz

    return {
        "moves": moves,
        "dwell_sec": dwell_sec,
        "m0_count": m0_count,
        "tool_changes": tool_changes,
        "cut_dist": cut_dist,
        "rapid_dist": rapid_dist,
        "plunge_count": plunge_count,
        "line_count": line_count,
    }


def _evaluate_moves_time(parsed: Dict[str, Any], kinematics: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    kin = normalize_kinematics(kinematics)
    rx_s = kin["max_rate_x_mm_min"] / 60.0
    ry_s = kin["max_rate_y_mm_min"] / 60.0
    rz_s = kin["max_rate_z_mm_min"] / 60.0
    ax = kin["accel_x_mm_s2"]
    ay = kin["accel_y_mm_s2"]
    az = kin["accel_z_mm_s2"]
    jd = kin["junction_deviation_mm"]
    m0_confirm_s = kin["m0_confirm_sec"]
    cal_factor = kin["time_calibration_factor"]

    geom_moves = parsed["moves"]
    dwell_sec = parsed["dwell_sec"]
    m0_count = parsed["m0_count"]
    n = len(geom_moves)

    if n == 0:
        setup_s = round(m0_count * m0_confirm_s + dwell_sec, 2)
        return {
            "motion_sec": round(dwell_sec, 2),
            "cut_sec": 0.0,
            "rapid_sec": 0.0,
            "plunge_sec": 0.0,
            "dwell_sec": round(dwell_sec, 2),
            "setup_pause_sec": setup_s,
            "total_sec": setup_s,
            "nominal_sec": round(dwell_sec, 2),
            "cut_dist_mm": 0.0,
            "rapid_dist_mm": 0.0,
            "plunge_count": 0,
            "m0_count": m0_count,
            "tool_changes": parsed["tool_changes"],
            "line_count": parsed["line_count"],
            "formatted": format_duration_hms(setup_s),
        }

    sqrt = math.sqrt
    planned = []
    for dx, dy, dz, length, feed_s, is_rapid, is_plunge, u_in, u_out in geom_moves:
        inv_l = 1.0 / length
        ux = abs(dx) * inv_l
        uy = abs(dy) * inv_l
        uz = abs(dz) * inv_l
        v_cap = 1e9
        a_eff = 1e9
        if ux > 1e-9:
            t_v = rx_s / ux
            if t_v < v_cap: v_cap = t_v
            t_a = ax / ux
            if t_a < a_eff: a_eff = t_a
        if uy > 1e-9:
            t_v = ry_s / uy
            if t_v < v_cap: v_cap = t_v
            t_a = ay / uy
            if t_a < a_eff: a_eff = t_a
        if uz > 1e-9:
            t_v = rz_s / uz
            if t_v < v_cap: v_cap = t_v
            t_a = az / uz
            if t_a < a_eff: a_eff = t_a
        v_max = v_cap if is_rapid else (feed_s if feed_s < v_cap else v_cap)
        if v_max < 0.05: v_max = 0.05
        if a_eff < 0.5: a_eff = 0.5
        planned.append((length, v_max, a_eff, is_rapid, is_plunge, u_in, u_out))

    junc_v = [0.0] * (n + 1)
    for idx in range(1, n):
        p = planned[idx - 1]
        c = planned[idx]
        if p[3] != c[3]:
            continue
        pu_out = p[6]
        cu_in = c[5]
        dot = pu_out[0] * cu_in[0] + pu_out[1] * cu_in[1] + pu_out[2] * cu_in[2]
        if dot > 1.0: dot = 1.0
        elif dot < -1.0: dot = -1.0
        sin_phi_half = sqrt(max(0.0, (1.0 + dot) * 0.5))
        if sin_phi_half >= 0.999:
            junc_v[idx] = p[1] if p[1] < c[1] else c[1]
        elif sin_phi_half <= 1e-4:
            junc_v[idx] = 0.0
        else:
            a_corner = p[2] if p[2] < c[2] else c[2]
            r_eff = jd * sin_phi_half / (1.0 - sin_phi_half)
            vj = sqrt(max(0.0, a_corner * r_eff))
            pv = p[1] if p[1] < c[1] else c[1]
            junc_v[idx] = vj if vj < pv else pv

    for idx in range(n - 1, -1, -1):
        seg_len, _, seg_a = planned[idx][0], planned[idx][1], planned[idx][2]
        v_end = junc_v[idx + 1]
        max_reach = sqrt(v_end * v_end + 2.0 * seg_a * seg_len)
        if junc_v[idx] > max_reach:
            junc_v[idx] = max_reach

    for idx in range(n):
        seg_len, _, seg_a = planned[idx][0], planned[idx][1], planned[idx][2]
        v_start = junc_v[idx]
        max_reach = sqrt(v_start * v_start + 2.0 * seg_a * seg_len)
        if junc_v[idx + 1] > max_reach:
            junc_v[idx + 1] = max_reach

    cut_sec = 0.0
    rapid_sec = 0.0
    plunge_sec = 0.0
    nominal_sec = dwell_sec

    for idx, (seg_len, v_max, seg_a, is_rapid, is_plunge, _, _) in enumerate(planned):
        dt = _trapezoidal_segment_time(seg_len, junc_v[idx], junc_v[idx + 1], v_max, seg_a)
        nominal_sec += seg_len / v_max
        if is_rapid:
            rapid_sec += dt
        else:
            cut_sec += dt
            if is_plunge:
                plunge_sec += dt

    motion_sec = (cut_sec + rapid_sec + dwell_sec) * cal_factor
    setup_pause_sec = m0_count * m0_confirm_s
    total_sec = motion_sec + setup_pause_sec

    return {
        "motion_sec": round(motion_sec, 1),
        "cut_sec": round(cut_sec * cal_factor, 1),
        "rapid_sec": round(rapid_sec * cal_factor, 1),
        "plunge_sec": round(plunge_sec * cal_factor, 1),
        "dwell_sec": round(dwell_sec, 1),
        "setup_pause_sec": round(setup_pause_sec, 1),
        "total_sec": round(total_sec, 1),
        "nominal_sec": round(nominal_sec, 1),
        "cut_dist_mm": round(parsed["cut_dist"], 1),
        "rapid_dist_mm": round(parsed["rapid_dist"], 1),
        "plunge_count": parsed["plunge_count"],
        "m0_count": m0_count,
        "tool_changes": parsed["tool_changes"],
        "line_count": parsed["line_count"],
        "formatted": format_duration_hms(total_sec),
    }


def estimate_gcode_time(gcode_text: str, kinematics: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Simulate G-code execution using machine kinematics (`max_rate`, `accel`, `junction_deviation_mm`)
    with trapezoidal + 2-pass junction-speed lookahead planning.
    """
    return _evaluate_moves_time(_parse_gcode_moves(gcode_text), kinematics)


_PARSED_GCODE_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
_FILE_TIMING_CACHE: Dict[Tuple[str, int, int, str], Dict[str, Any]] = {}


def estimate_gcode_file_time(filepath: str, kinematics: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Cached G-code timing lookup keyed by (path, mtime_ns, size, kinematics_signature)."""
    norm_k = normalize_kinematics(kinematics)
    sig = kinematics_signature(norm_k)
    try:
        st = os.stat(filepath)
        file_key = (os.path.abspath(filepath), int(st.st_mtime_ns), int(st.st_size))
        cache_key = (*file_key, sig)
        cached = _FILE_TIMING_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)
        parsed = _PARSED_GCODE_CACHE.get(file_key)
        if parsed is None:
            with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read()
            parsed = _parse_gcode_moves(txt)
            if len(_PARSED_GCODE_CACHE) > 256:
                _PARSED_GCODE_CACHE.clear()
            _PARSED_GCODE_CACHE[file_key] = parsed
        res = _evaluate_moves_time(parsed, norm_k)
        if len(_FILE_TIMING_CACHE) > 2048:
            _FILE_TIMING_CACHE.clear()
        _FILE_TIMING_CACHE[cache_key] = res
        return dict(res)
    except OSError:
        return estimate_gcode_time("", norm_k)
    except OSError:
        return estimate_gcode_time("", norm_k)


def estimate_job_time(
    gcode_dir: str,
    operations: List[Dict[str, Any]],
    machine_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Estimate per-operation and total machining duration across a job's G-code files."""
    kin = normalize_kinematics((machine_profile or {}).get("kinematics"))
    per_file: Dict[str, Dict[str, Any]] = {}

    seen_files = set()
    ordered_ops: List[Dict[str, Any]] = list(operations or [])
    if not ordered_ops and os.path.isdir(gcode_dir):
        for fn in sorted(os.listdir(gcode_dir)):
            if fn.lower().endswith((".gcode", ".nc", ".ngc")):
                ordered_ops.append({"gcode_file": fn, "step_code": fn})

    total_motion_sec = 0.0
    total_cut_sec = 0.0
    total_rapid_sec = 0.0
    total_setup_sec = 0.0
    total_nominal_sec = 0.0
    total_cut_dist = 0.0
    total_rapid_dist = 0.0
    total_plunges = 0
    total_m0 = 0
    prev_tool = None
    inferred_tool_changes = 0

    for op in ordered_ops:
        gf = os.path.basename(str(op.get("gcode_file") or "").strip())
        if not gf or gf in seen_files:
            continue
        seen_files.add(gf)
        fp = os.path.join(gcode_dir, gf)
        if not os.path.isfile(fp):
            continue
        est = estimate_gcode_file_time(fp, kin)
        t_name = str(op.get("tool_name") or "")
        extra_tc_sec = 0.0
        if t_name and prev_tool and t_name != prev_tool and est["m0_count"] == 0:
            # Account for tool swap overhead between operations that use different tools without explicit M0
            inferred_tool_changes += 1
            extra_tc_sec = kin["tool_change_sec"]
        if t_name:
            prev_tool = t_name

        op_total = est["total_sec"] + extra_tc_sec
        per_file[gf] = {
            **est,
            "total_sec": round(op_total, 1),
            "formatted": format_duration_hms(op_total),
            "motion_formatted": format_duration_hms(est["motion_sec"]),
        }
        total_motion_sec += est["motion_sec"]
        total_cut_sec += est["cut_sec"]
        total_rapid_sec += est["rapid_sec"]
        total_setup_sec += est["setup_pause_sec"] + extra_tc_sec
        total_nominal_sec += est["nominal_sec"]
        total_cut_dist += est["cut_dist_mm"]
        total_rapid_dist += est["rapid_dist_mm"]
        total_plunges += est["plunge_count"]
        total_m0 += est["m0_count"]

    grand_total_sec = total_motion_sec + total_setup_sec
    return {
        "machine_id": str((machine_profile or {}).get("machine_id") or (machine_profile or {}).get("_id") or ""),
        "machine_name": str((machine_profile or {}).get("name") or "CNC Machine"),
        "kinematics": kin,
        "kinematics_summary": (
            f"X/Y {kin['max_rate_x_mm_min']:.0f}×{kin['max_rate_y_mm_min']:.0f} "
            f"Z{kin['max_rate_z_mm_min']:.0f} mm/min · "
            f"Accel {kin['accel_x_mm_s2']:.0f}/{kin['accel_y_mm_s2']:.0f}/{kin['accel_z_mm_s2']:.0f} mm/s²"
        ),
        "files_count": len(per_file),
        "motion_sec": round(total_motion_sec, 1),
        "cut_sec": round(total_cut_sec, 1),
        "rapid_sec": round(total_rapid_sec, 1),
        "setup_pause_sec": round(total_setup_sec, 1),
        "total_sec": round(grand_total_sec, 1),
        "motion_minutes": round(total_motion_sec / 60.0, 1),
        "total_minutes": round(grand_total_sec / 60.0, 1),
        "nominal_sec": round(total_nominal_sec, 1),
        "cut_dist_mm": round(total_cut_dist, 1),
        "rapid_dist_mm": round(total_rapid_dist, 1),
        "plunge_count": total_plunges,
        "m0_count": total_m0,
        "tool_changes": max(inferred_tool_changes, total_m0),
        "formatted": format_duration_hms(grand_total_sec),
        "motion_formatted": format_duration_hms(total_motion_sec),
        "setup_formatted": format_duration_hms(total_setup_sec),
        "per_file": per_file,
    }
