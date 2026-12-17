"""
PCB Quotation & Logical Costing Service.
- Config-driven catalog with per-option enable/disable toggles & custom solder mask / silkscreen colors
- Supports Static Per-Board linear pricing (Estimated Order Total = Estimated Per Board x Quantity)
- Flexible Service Charge: Disabled, Percentage (%), or Static Charge (Per Board or Per Order)
- Configurable Automated Gerber/DFM extra-charge rules & Finalized CNC Machining rates
"""
import copy
import re
from typing import Dict, Any, List, Optional, Tuple


DEFAULT_MASK_HEX = {
    "none": "#c4b276",
    "green": "#156c3e",
    "matte_green": "#14532d",
    "black": "#1c1e24",
    "matte_black": "#16171b",
    "red": "#991b1b",
    "blue": "#1e40af",
    "yellow": "#ca8a04",
    "white": "#eceef1",
    "purple": "#581c87",
}

DEFAULT_SILK_HEX = {
    "none": "#94a3b8",
    "white": "#f8fafc",
    "black": "#1f2328",
}

DEFAULT_FINISH_HEX = {
    "Bare_Copper": "#da802a",
    "HASL": "#d4dce4",
    "LeadFree_HASL": "#dfe7ef",
    "ENIG": "#e8ba44",
}


class QuotationService:
    CURRENCY_RATES_FROM_LKR = {
        "LKR": {"symbol": "Rs. ", "factor": 1.0, "country": "Sri Lanka"},
        "USD": {"symbol": "$", "factor": 1.0 / 300.0, "country": "United States"},
        "EUR": {"symbol": "€", "factor": 1.0 / 325.0, "country": "European Union"},
        "GBP": {"symbol": "£", "factor": 1.0 / 380.0, "country": "United Kingdom"},
        "INR": {"symbol": "₹", "factor": 1.0 / 3.6, "country": "India"},
    }

    DEFAULT_OPTION_CATALOG: Dict[str, List[Dict[str, Any]]] = {
        "solder_mask": [
            {"key": "none", "label": "None (Bare Copper)", "hex": "#c4b276", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "green", "label": "Green", "hex": "#156c3e", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "black", "label": "Black", "hex": "#1c1e24", "cost_lkr": 180.0, "enabled": True, "custom": False},
            {"key": "red", "label": "Red", "hex": "#991b1b", "cost_lkr": 120.0, "enabled": True, "custom": False},
            {"key": "blue", "label": "Blue", "hex": "#1e40af", "cost_lkr": 120.0, "enabled": True, "custom": False},
            {"key": "yellow", "label": "Yellow", "hex": "#ca8a04", "cost_lkr": 120.0, "enabled": True, "custom": False},
            {"key": "white", "label": "White", "hex": "#eceef1", "cost_lkr": 180.0, "enabled": True, "custom": False},
            {"key": "purple", "label": "Purple", "hex": "#581c87", "cost_lkr": 220.0, "enabled": True, "custom": False},
            {"key": "matte_black", "label": "Matte Black", "hex": "#16171b", "cost_lkr": 260.0, "enabled": True, "custom": False},
            {"key": "matte_green", "label": "Matte Green", "hex": "#14532d", "cost_lkr": 260.0, "enabled": True, "custom": False},
        ],
        "silkscreen": [
            {"key": "none", "label": "None (No Ink)", "hex": "#94a3b8", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "white", "label": "White", "hex": "#f8fafc", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "black", "label": "Black", "hex": "#1f2328", "cost_lkr": 90.0, "enabled": True, "custom": False},
        ],
        "surface_finish": [
            {"key": "Bare_Copper", "label": "Bare Copper", "hex": "#da802a", "cost_lkr": 0.0, "enabled": True},
            {"key": "HASL", "label": "HASL (Leaded)", "hex": "#d4dce4", "cost_lkr": 80.0, "enabled": True},
            {"key": "LeadFree_HASL", "label": "LeadFree HASL", "hex": "#dfe7ef", "cost_lkr": 160.0, "enabled": True},
            {"key": "ENIG", "label": "ENIG Immersion Gold", "hex": "#e8ba44", "cost_lkr": 950.0, "enabled": True},
        ],
        "thickness": [
            {"key": "0.8", "label": "0.8 mm (31 mil)", "cost_lkr": 150.0, "enabled": True},
            {"key": "1.0", "label": "1.0 mm (39 mil)", "cost_lkr": 90.0, "enabled": True},
            {"key": "1.2", "label": "1.2 mm (47 mil)", "cost_lkr": 50.0, "enabled": True},
            {"key": "1.6", "label": "1.6 mm (63 mil)", "cost_lkr": 0.0, "enabled": True},
            {"key": "2.0", "label": "2.0 mm (79 mil)", "cost_lkr": 250.0, "enabled": True},
        ],
        "copper_weight": [
            {"key": "1oz", "label": "1 oz (35 µm)", "cost_lkr": 0.0, "enabled": True},
            {"key": "2oz", "label": "2 oz (70 µm)", "cost_lkr": 550.0, "enabled": True},
        ],
        "layers": [
            {"key": "1", "label": "1 Layer (Single-Sided)", "multiplier": 0.70, "cost_lkr": 0.0, "enabled": True},
            {"key": "2", "label": "2 Layers (Double-Sided)", "multiplier": 1.00, "cost_lkr": 0.0, "enabled": True},
            {"key": "4", "label": "4 Layers (Multi-Layer)", "multiplier": 2.40, "cost_lkr": 0.0, "enabled": True},
        ],
        "materials": [
            {"key": "FR-4 Standard TG130-140", "label": "FR-4 Standard TG130-140", "cost_lkr": 0.0, "enabled": True},
            {"key": "Aluminum Substrate", "label": "Aluminum Substrate", "cost_lkr": 350.0, "enabled": True},
            {"key": "Rogers High-Freq", "label": "Rogers High-Freq", "cost_lkr": 1200.0, "enabled": True},
        ],
        "extras": [
            {"key": "extra_design", "label": "Extra Design in Gerber (>1)", "cost_lkr": 350.0, "enabled": True},
            {"key": "gold_fingers", "label": "Gold Fingers Beveling", "cost_lkr": 600.0, "enabled": True},
            {"key": "castellated_holes", "label": "Castellated Half-Holes", "cost_lkr": 500.0, "enabled": True},
            {"key": "without_producer_mark", "label": "Remove Order Mark", "cost_lkr": 120.0, "enabled": True},
        ],
        "fabrication_methods": [
            {"key": "CNC Milling", "label": "CNC Milling (A4 Sheet)", "cost_lkr": 0.0, "enabled": True, "custom": False},
        ],
        "ecad_tools": [
            {"key": "KiCad", "label": "KiCad", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "EasyEDA", "label": "EasyEDA", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "Altium Designer", "label": "Altium Designer", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "Eagle", "label": "Eagle", "cost_lkr": 0.0, "enabled": True, "custom": False},
            {"key": "Other", "label": "Other", "cost_lkr": 0.0, "enabled": True, "custom": False},
        ],
    }

    DEFAULT_DFM_RULES: Dict[str, Dict[str, Any]] = {
        "small_vcut": {"label": "Small Sub-15mm V-Cut", "enabled": True, "threshold_mm": 15.0, "cost_lkr": 200.0},
        "complex_slots": {"label": "Milled / Complex Slots", "enabled": True, "cost_lkr": 180.0},
        "high_hole_density": {"label": "High Hole Density", "enabled": True, "threshold_holes": 800, "cost_lkr": 250.0},
        "micro_drill": {"label": "Micro-Drill Hole", "enabled": True, "threshold_mm": 0.30, "cost_lkr": 450.0},
        "extra_tool": {"label": "Extra Drill Tools", "enabled": True, "threshold_tools": 10, "cost_lkr": 30.0},
    }

    DEFAULT_PRICING: Dict[str, Any] = {
        "costing_model": "static_per_unit",
        "currency": {"code": "LKR", "symbol": "Rs. ", "rate_usd": 300.0},
        "base_setup_fee": 250.0,
        "engineering_fee": 100.0,
        "price_per_cm2": 6.0,
        "min_area_cm2": 25.0,
        "layer_multipliers": {"1": 0.70, "2": 1.00, "4": 2.40},
        "mask_surcharges": {
            "none": 0.0,
            "green": 0.0, "red": 120.0, "yellow": 120.0, "blue": 120.0,
            "white": 180.0, "black": 180.0, "purple": 220.0,
            "matte_black": 260.0, "matte_green": 260.0,
        },
        "silkscreen_surcharges": {"none": 0.0, "white": 0.0, "black": 90.0},
        "surface_finish": {"Bare_Copper": 0.0, "HASL": 80.0, "LeadFree_HASL": 160.0, "ENIG": 950.0},
        "copper_weight": {"1oz": 0.0, "2oz": 550.0},
        "thickness_surcharge": {"1.6": 0.0, "0.8": 150.0, "1.0": 90.0, "1.2": 50.0, "2.0": 250.0},
        "material_surcharges": {
            "FR-4 Standard TG130-140": 0.0,
            "Aluminum Substrate": 350.0,
            "Rogers High-Freq": 1200.0,
        },
        "extra_design_fee": 350.0,
        "small_vcut_fee": 200.0,
        "complex_slots_fee": 180.0,
        "high_hole_density_fee": 250.0,
        "micro_drill_surcharge": 450.0,
        "extra_tool_fee": 30.0,
        "gold_fingers_fee": 600.0,
        "castellated_holes_fee": 500.0,
        "remove_mark_fee": 120.0,
        "standard_promo": {"enabled": False, "max_dim": 100.0, "max_qty": 5, "flat_price": 2800.0},
        "default_service_charge": {
            "enabled": True,
            "type": "percentage",
            "static_scope": "per_board",
            "value": 15.0,
        },
        "option_catalog": DEFAULT_OPTION_CATALOG,
        "dfm_rules": DEFAULT_DFM_RULES,
        "machine_hourly_rate": 4500.0,
        "raw_a4_material_cost": 1500.0,
        "tool_change_fee": 150.0,
        "hole_wear_fee": 2.0,
    }

    @staticmethod
    def _clean_hex(val: Any, fallback: str = "#156c3e") -> str:
        s = str(val or "").strip()
        if re.match(r"^#[0-9a-fA-F]{6}$", s):
            return s.lower()
        return fallback

    @staticmethod
    def _hex_luminance(hex_color: str) -> float:
        s = str(hex_color or "").strip().lstrip("#")
        if len(s) != 6:
            return 0.1
        try:
            rgb = [int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        except Exception:
            return 0.1
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    @staticmethod
    def contrast_ratio(hex_a: str, hex_b: str) -> float:
        l1 = QuotationService._hex_luminance(hex_a)
        l2 = QuotationService._hex_luminance(hex_b)
        return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)

    @staticmethod
    def resolve_contrast_silkscreen(
        mask_color: str,
        silk_color: str,
        pricing_config: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Ensure active silkscreen has readable contrast against the chosen solder mask.
        - 'none' silkscreen or 'none'/'yellow' mask allows existing choice.
        - Invisible combos (CR < 1.8, e.g. black silk on black mask, white silk on white mask)
          automatically flip to the highest-contrast enabled silkscreen option.
        """
        m_low = str(mask_color or "green").strip().lower()
        s_low = str(silk_color or "white").strip().lower()
        if s_low == "none" or m_low == "none" or m_low == "yellow" or "yellow" in m_low:
            return silk_color
        cfg = QuotationService.normalize_config(pricing_config)
        cat = cfg.get("option_catalog", {})
        mask_item = QuotationService._find_catalog_item(cat.get("solder_mask", []), mask_color)
        mask_hex = (mask_item or {}).get("hex") or DEFAULT_MASK_HEX.get(m_low, "#156c3e")
        enabled_silks = [s for s in cat.get("silkscreen", []) if s.get("enabled", True)]
        cur_item = QuotationService._find_catalog_item(enabled_silks, silk_color)
        cur_hex = (cur_item or {}).get("hex") or DEFAULT_SILK_HEX.get(s_low, "#f8fafc")

        # Keep explicit legible choices unless critical low-contrast conflict (< 1.8 CR)
        if cur_item and QuotationService.contrast_ratio(mask_hex, cur_hex) >= 1.8:
            return cur_item["key"]

        ink_choices = [s for s in enabled_silks if str(s.get("key", "")).lower() != "none"]
        if not ink_choices:
            return silk_color
        best = max(
            ink_choices,
            key=lambda s: QuotationService.contrast_ratio(mask_hex, s.get("hex") or DEFAULT_SILK_HEX.get(str(s.get("key")).lower(), "#f8fafc")),
        )
        return best["key"]

    @staticmethod
    def _slug_key(val: str, existing: set) -> str:
        base = re.sub(r"[^a-z0-9]+", "_", str(val or "").lower()).strip("_") or "custom"
        cand = base
        idx = 2
        while cand in existing:
            cand = f"{base}_{idx}"
            idx += 1
        return cand

    @staticmethod
    def hex_luminance(hex_color: Optional[str]) -> float:
        clean = str(hex_color or "#156c3e").strip().lstrip("#")
        if len(clean) != 6:
            return 0.1
        try:
            rgb = [int(clean[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        except Exception:
            return 0.1
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    @staticmethod
    def contrast_ratio(hex_a: Optional[str], hex_b: Optional[str]) -> float:
        l1 = QuotationService.hex_luminance(hex_a)
        l2 = QuotationService.hex_luminance(hex_b)
        return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)

    @staticmethod
    def resolve_contrast_silkscreen(
        mask_color: str,
        silk_color: str,
        pricing_config: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Ensure silkscreen ink contrasts against solder mask color when silkscreen is enabled.
        - 'none' (no ink) or 'none' mask (Bare Copper) preserves selection.
        - 'yellow' allows both 'white' and 'black' ('either choices are suitable').
        - Dark/colored masks (black, matte_black, green, red, blue, purple, etc.) auto-switch
          low-contrast black ink to high-contrast light ink ('white'); white/very light masks
          auto-switch low-contrast white ink to dark ink ('black').
        """
        cur_s = str(silk_color or "white").strip()
        if cur_s.lower() == "none":
            return "none"
        m_key = str(mask_color or "green").strip()
        m_low = m_key.lower()
        if m_low == "none" or "yellow" in m_low:
            return cur_s

        cfg = QuotationService.normalize_config(pricing_config)
        cat = cfg.get("option_catalog", {})
        mask_item = QuotationService._find_catalog_item(cat.get("solder_mask", []), m_key)
        silk_opts = [s for s in cat.get("silkscreen", []) if s.get("enabled", True) and s.get("key") != "none"]
        if not silk_opts:
            return cur_s

        mask_label = str((mask_item or {}).get("label") or "").lower()
        if "yellow" in mask_label:
            return cur_s

        mask_hex = (mask_item or {}).get("hex") or DEFAULT_MASK_HEX.get(m_low, "#156c3e")
        cur_item = QuotationService._find_catalog_item(silk_opts, cur_s)
        cur_hex = (cur_item or {}).get("hex") or DEFAULT_SILK_HEX.get(cur_s.lower(), "#f8fafc")
        cur_cr = QuotationService.contrast_ratio(mask_hex, cur_hex)

        # Pick highest-contrast ink when current ink has low contrast (< 2.5)
        if cur_cr < 2.5:
            best = max(
                silk_opts,
                key=lambda s: QuotationService.contrast_ratio(mask_hex, s.get("hex") or DEFAULT_SILK_HEX.get(str(s["key"]).lower(), "#f8fafc")),
            )
            return str(best["key"])
        return cur_s

    @staticmethod
    def _num(val: Any, default: float = 0.0, min_val: float = 0.0) -> float:
        try:
            n = float(val)
            if n != n:
                return default
            return max(min_val, n)
        except Exception:
            return default

    @staticmethod
    def normalize_config(raw_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Return a clean, fully synchronized quotation_config containing both
        `option_catalog` / `dfm_rules` and legacy flat surcharge dicts.
        """
        base = copy.deepcopy(QuotationService.DEFAULT_PRICING)
        if not raw_cfg:
            return base

        merged = copy.deepcopy(base)
        for k, v in raw_cfg.items():
            if k not in ("option_catalog", "dfm_rules", "default_service_charge", "currency"):
                merged[k] = copy.deepcopy(v)

        merged["costing_model"] = "static_per_unit"
        merged["base_setup_fee"] = QuotationService._num(merged.get("base_setup_fee"), 250.0, 0.0)
        merged["engineering_fee"] = QuotationService._num(merged.get("engineering_fee"), 100.0, 0.0)
        merged["price_per_cm2"] = QuotationService._num(merged.get("price_per_cm2"), 6.0, 0.0)
        merged["min_area_cm2"] = QuotationService._num(merged.get("min_area_cm2"), 25.0, 1.0)
        merged["machine_hourly_rate"] = QuotationService._num(merged.get("machine_hourly_rate"), 4500.0, 0.0)
        merged["raw_a4_material_cost"] = QuotationService._num(merged.get("raw_a4_material_cost"), 1500.0, 0.0)
        merged["tool_change_fee"] = QuotationService._num(merged.get("tool_change_fee"), 150.0, 0.0)
        merged["hole_wear_fee"] = QuotationService._num(merged.get("hole_wear_fee"), 2.0, 0.0)

        # Currency block
        raw_curr = raw_cfg.get("currency") if isinstance(raw_cfg.get("currency"), dict) else {}
        curr_code = str(raw_curr.get("code") or base["currency"]["code"]).upper()
        conv = QuotationService.CURRENCY_RATES_FROM_LKR.get(curr_code, QuotationService.CURRENCY_RATES_FROM_LKR["LKR"])
        merged["currency"] = {
            "code": curr_code if curr_code in QuotationService.CURRENCY_RATES_FROM_LKR else "LKR",
            "symbol": raw_curr.get("symbol") or conv["symbol"],
            "rate_usd": QuotationService._num(raw_curr.get("rate_usd"), 300.0, 1.0),
        }

        # Service charge block
        raw_svc = raw_cfg.get("default_service_charge") if isinstance(raw_cfg.get("default_service_charge"), dict) else {}
        svc_type = str(raw_svc.get("type") or "percentage").lower()
        if svc_type == "flat":
            svc_type = "static"
        if svc_type not in ("percentage", "static"):
            svc_type = "percentage"
        static_scope = str(raw_svc.get("static_scope") or "per_board").lower()
        if static_scope not in ("per_board", "per_order"):
            static_scope = "per_board"
        merged["default_service_charge"] = {
            "enabled": bool(raw_svc.get("enabled", True)),
            "type": svc_type,
            "static_scope": static_scope,
            "value": QuotationService._num(raw_svc.get("value"), 15.0 if svc_type == "percentage" else 0.0, 0.0),
        }

        # Option catalog: if provided cleanly, normalize entries; otherwise build from defaults + legacy maps
        has_catalog = isinstance(raw_cfg.get("option_catalog"), dict) and len(raw_cfg.get("option_catalog", {})) > 0
        cat: Dict[str, List[Dict[str, Any]]] = copy.deepcopy(QuotationService.DEFAULT_OPTION_CATALOG)

        if has_catalog:
            in_cat = raw_cfg["option_catalog"]
            for group_name, def_list in QuotationService.DEFAULT_OPTION_CATALOG.items():
                raw_list = in_cat.get(group_name)
                if not isinstance(raw_list, list) or len(raw_list) == 0:
                    continue
                def_by_key = {d["key"]: d for d in def_list}
                cleaned_items: List[Dict[str, Any]] = []
                seen_keys = set()
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    label = str(item.get("label") or item.get("key") or "").strip()
                    if not label:
                        continue
                    raw_key = str(item.get("key") or "").strip()
                    if not raw_key or raw_key in seen_keys:
                        if raw_key and raw_key in def_by_key and raw_key not in seen_keys:
                            key = raw_key
                        else:
                            key = QuotationService._slug_key(raw_key or label, seen_keys)
                    else:
                        key = raw_key
                    seen_keys.add(key)
                    d_ref = def_by_key.get(key, {})
                    entry: Dict[str, Any] = {
                        "key": key,
                        "label": label,
                        "cost_lkr": QuotationService._num(item.get("cost_lkr"), d_ref.get("cost_lkr", 0.0), 0.0),
                        "enabled": bool(item.get("enabled", True)),
                        "custom": bool(item.get("custom", key not in def_by_key)),
                    }
                    if group_name in ("solder_mask", "silkscreen", "surface_finish"):
                        fallback_hex = d_ref.get("hex") or (
                            "#f8fafc" if group_name == "silkscreen" else ("#d4dce4" if group_name == "surface_finish" else "#156c3e")
                        )
                        entry["hex"] = QuotationService._clean_hex(item.get("hex"), fallback_hex)
                    if group_name == "layers":
                        entry["multiplier"] = QuotationService._num(item.get("multiplier"), d_ref.get("multiplier", 1.0), 0.1)
                    cleaned_items.append(entry)

                if cleaned_items:
                    # Keep essential option groups non-empty in active Create Order UI
                    if group_name != "extras" and not any(it["enabled"] for it in cleaned_items):
                        cleaned_items[0]["enabled"] = True
                    cat[group_name] = cleaned_items
        else:
            # Synthesize overrides from legacy flat dicts if caller updated them directly
            legacy_map_pairs = [
                ("solder_mask", raw_cfg.get("mask_surcharges")),
                ("silkscreen", raw_cfg.get("silkscreen_surcharges")),
                ("surface_finish", raw_cfg.get("surface_finish")),
                ("thickness", raw_cfg.get("thickness_surcharge")),
                ("copper_weight", raw_cfg.get("copper_weight")),
                ("materials", raw_cfg.get("material_surcharges")),
            ]
            for gname, lmap in legacy_map_pairs:
                if not isinstance(lmap, dict):
                    continue
                known = {it["key"]: it for it in cat[gname]}
                for lk, lv in lmap.items():
                    if lk in known:
                        known[lk]["cost_lkr"] = QuotationService._num(lv, 0.0, 0.0)
                    elif gname in ("solder_mask", "silkscreen"):
                        cat[gname].append({
                            "key": str(lk),
                            "label": str(lk).replace("_", " ").title(),
                            "hex": DEFAULT_MASK_HEX.get(str(lk), "#475569"),
                            "cost_lkr": QuotationService._num(lv, 0.0, 0.0),
                            "enabled": True,
                            "custom": True,
                        })
            if isinstance(raw_cfg.get("layer_multipliers"), dict):
                known_l = {it["key"]: it for it in cat["layers"]}
                for lk, mv in raw_cfg["layer_multipliers"].items():
                    if lk in known_l:
                        known_l[lk]["multiplier"] = QuotationService._num(mv, 1.0, 0.1)
            extra_key_map = {
                "extra_design": raw_cfg.get("extra_design_fee"),
                "gold_fingers": raw_cfg.get("gold_fingers_fee"),
                "castellated_holes": raw_cfg.get("castellated_holes_fee"),
                "without_producer_mark": raw_cfg.get("remove_mark_fee"),
            }
            for it in cat["extras"]:
                if extra_key_map.get(it["key"]) is not None:
                    it["cost_lkr"] = QuotationService._num(extra_key_map[it["key"]], it["cost_lkr"], 0.0)

        merged["option_catalog"] = cat

        # DFM rules normalization
        dfm_rules = copy.deepcopy(QuotationService.DEFAULT_DFM_RULES)
        raw_dfm = raw_cfg.get("dfm_rules") if isinstance(raw_cfg.get("dfm_rules"), dict) else {}
        if raw_dfm:
            for rk, rdef in dfm_rules.items():
                rin = raw_dfm.get(rk)
                if isinstance(rin, dict):
                    rdef["enabled"] = bool(rin.get("enabled", rdef["enabled"]))
                    rdef["cost_lkr"] = QuotationService._num(rin.get("cost_lkr"), rdef["cost_lkr"], 0.0)
                    if "threshold_mm" in rdef:
                        rdef["threshold_mm"] = QuotationService._num(rin.get("threshold_mm"), rdef["threshold_mm"], 0.05)
                    if "threshold_holes" in rdef:
                        rdef["threshold_holes"] = int(QuotationService._num(rin.get("threshold_holes"), rdef["threshold_holes"], 1))
                    if "threshold_tools" in rdef:
                        rdef["threshold_tools"] = int(QuotationService._num(rin.get("threshold_tools"), rdef["threshold_tools"], 1))
        else:
            legacy_dfm = {
                "small_vcut": raw_cfg.get("small_vcut_fee"),
                "complex_slots": raw_cfg.get("complex_slots_fee"),
                "high_hole_density": raw_cfg.get("high_hole_density_fee"),
                "micro_drill": raw_cfg.get("micro_drill_surcharge"),
                "extra_tool": raw_cfg.get("extra_tool_fee"),
            }
            for rk, val in legacy_dfm.items():
                if val is not None:
                    dfm_rules[rk]["cost_lkr"] = QuotationService._num(val, dfm_rules[rk]["cost_lkr"], 0.0)

        merged["dfm_rules"] = dfm_rules

        # Sync back into flat legacy dictionaries so any consumer reads consistent numbers
        merged["mask_surcharges"] = {it["key"]: it["cost_lkr"] for it in cat["solder_mask"]}
        merged["silkscreen_surcharges"] = {it["key"]: it["cost_lkr"] for it in cat["silkscreen"]}
        merged["surface_finish"] = {it["key"]: it["cost_lkr"] for it in cat["surface_finish"]}
        merged["thickness_surcharge"] = {it["key"]: it["cost_lkr"] for it in cat["thickness"]}
        merged["copper_weight"] = {it["key"]: it["cost_lkr"] for it in cat["copper_weight"]}
        merged["layer_multipliers"] = {it["key"]: it["multiplier"] for it in cat["layers"]}
        merged["material_surcharges"] = {it["key"]: it["cost_lkr"] for it in cat["materials"]}
        merged["fabrication_surcharges"] = {it["key"]: it["cost_lkr"] for it in cat["fabrication_methods"]}
        merged["ecad_tool_surcharges"] = {it["key"]: it["cost_lkr"] for it in cat["ecad_tools"]}

        extras_by_key = {it["key"]: it for it in cat["extras"]}
        merged["extra_design_fee"] = extras_by_key.get("extra_design", {}).get("cost_lkr", 350.0)
        merged["gold_fingers_fee"] = extras_by_key.get("gold_fingers", {}).get("cost_lkr", 600.0)
        merged["castellated_holes_fee"] = extras_by_key.get("castellated_holes", {}).get("cost_lkr", 500.0)
        merged["remove_mark_fee"] = extras_by_key.get("without_producer_mark", {}).get("cost_lkr", 120.0)

        merged["small_vcut_fee"] = dfm_rules["small_vcut"]["cost_lkr"]
        merged["complex_slots_fee"] = dfm_rules["complex_slots"]["cost_lkr"]
        merged["high_hole_density_fee"] = dfm_rules["high_hole_density"]["cost_lkr"]
        merged["micro_drill_surcharge"] = dfm_rules["micro_drill"]["cost_lkr"]
        merged["extra_tool_fee"] = dfm_rules["extra_tool"]["cost_lkr"]
        return merged

    @staticmethod
    def _find_catalog_item(items: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
        k_low = str(key or "").strip().lower()
        for it in items:
            if str(it.get("key", "")).strip().lower() == k_low:
                return it
        return None

    @staticmethod
    def get_option_price_labels(
        pricing_config: Optional[Dict[str, Any]] = None,
        currency_code: str = "LKR",
    ) -> Dict[str, Any]:
        """Return formatted per-board surcharge map and full enabled/disabled catalog metadata."""
        cfg = QuotationService.normalize_config(pricing_config)
        conv = QuotationService.CURRENCY_RATES_FROM_LKR.get(
            currency_code.upper(), QuotationService.CURRENCY_RATES_FROM_LKR["LKR"]
        )
        factor = conv["factor"]
        sym = conv["symbol"]

        def fmt(val_lkr: float) -> str:
            v = round(float(val_lkr) * factor, 2)
            if abs(v) < 0.01:
                return "Free"
            return f"+{sym}{v:,.0f}" if factor == 1.0 else f"+{sym}{v:,.2f}"

        cat_out: Dict[str, List[Dict[str, Any]]] = {}
        for gname, items in cfg["option_catalog"].items():
            g_list = []
            for it in items:
                cp = copy.deepcopy(it)
                cp["formatted_cost"] = fmt(it.get("cost_lkr", 0.0))
                g_list.append(cp)
            cat_out[gname] = g_list

        ex_by_key = {it["key"]: it for it in cat_out.get("extras", [])}
        return {
            "currency": currency_code.upper(),
            "symbol": sym,
            "mask": {it["key"]: it["formatted_cost"] for it in cat_out.get("solder_mask", [])},
            "silk": {it["key"]: it["formatted_cost"] for it in cat_out.get("silkscreen", [])},
            "finish": {it["key"]: it["formatted_cost"] for it in cat_out.get("surface_finish", [])},
            "copper": {it["key"]: it["formatted_cost"] for it in cat_out.get("copper_weight", [])},
            "thickness": {it["key"]: it["formatted_cost"] for it in cat_out.get("thickness", [])},
            "materials": {it["key"]: it["formatted_cost"] for it in cat_out.get("materials", [])},
            "layers": {it["key"]: it["formatted_cost"] for it in cat_out.get("layers", [])},
            "fabrication": {it["key"]: it["formatted_cost"] for it in cat_out.get("fabrication_methods", [])},
            "tools": {it["key"]: it["formatted_cost"] for it in cat_out.get("ecad_tools", [])},
            "extras": {
                "extra_design": ex_by_key.get("extra_design", {}).get("formatted_cost", fmt(350.0)),
                "gold_fingers": ex_by_key.get("gold_fingers", {}).get("formatted_cost", fmt(600.0)),
                "castellated": ex_by_key.get("castellated_holes", {}).get("formatted_cost", fmt(500.0)),
                "remove_mark": ex_by_key.get("without_producer_mark", {}).get("formatted_cost", fmt(120.0)),
            },
            "service_charge": cfg.get("default_service_charge", {}),
            "catalog": cat_out,
        }

    @staticmethod
    def calculate_rough_cost(
        specs: Dict[str, Any],
        pricing_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Compute logical per-board & order total cost:
          - Manufacturing line items scale cleanly per board (Per Board x Quantity)
          - Service Charge supports Disabled, Percentage (%), or Static Charge (Per Board or Per Order)
        """
        cfg = QuotationService.normalize_config(pricing_config)
        cat = cfg["option_catalog"]
        dfm_rules = cfg["dfm_rules"]

        target_curr = str(specs.get("currency") or cfg.get("currency", {}).get("code", "LKR")).upper()
        conv = QuotationService.CURRENCY_RATES_FROM_LKR.get(
            target_curr, QuotationService.CURRENCY_RATES_FROM_LKR["LKR"]
        )
        factor = conv["factor"]
        symbol = conv["symbol"]

        dims = specs.get("dimensions_mm", {"width": 50.0, "height": 50.0})
        w = max(1.0, float(dims.get("width", 50.0)))
        h = max(1.0, float(dims.get("height", 50.0)))
        qty = max(1, int(specs.get("quantity", 5)))
        layers = str(specs.get("layer_count", 2))
        mask_color = str(specs.get("solder_mask_color", "green")).strip()
        silk_color = str(specs.get("silkscreen_color", "white")).strip()
        surface = str(specs.get("surface_finish", "LeadFree_HASL")).strip()
        copper_wt = str(specs.get("copper_weight", "1oz")).strip()
        thickness = str(specs.get("thickness_mm", "1.6")).strip()
        material = str(specs.get("material", "FR-4 Standard TG130-140")).strip()
        min_drill = float(specs.get("min_drill_dia_mm") or 0.8)
        unique_drills = int(specs.get("unique_drills_count", 3))
        holes_per_board = int(specs.get("total_holes", 0))
        total_slots = int(specs.get("total_slots", 0))
        design_count = max(1, int(specs.get("distinct_designs", 1)))
        gold_fingers = bool(specs.get("gold_fingers", False))
        castellated = bool(specs.get("castellated_holes", False))
        remove_mark = bool(specs.get("without_producer_mark", False))

        actual_area_cm2 = round((w * h) / 100.0, 2)
        min_area = float(cfg.get("min_area_cm2", 25.0))
        area_cm2 = max(actual_area_cm2, min_area)

        layer_item = QuotationService._find_catalog_item(cat["layers"], layers)
        mult = float(layer_item.get("multiplier", 1.0)) if layer_item else float(cfg.get("layer_multipliers", {}).get(layers, 1.0))
        layer_addon_lkr = float(layer_item.get("cost_lkr", 0.0)) if (layer_item and layer_item.get("enabled", True)) else 0.0

        breakdown: List[Dict[str, Any]] = []
        base_prep = float(cfg.get("base_setup_fee", 250.0)) + float(cfg.get("engineering_fee", 100.0))
        if base_prep > 0:
            breakdown.append({"item": "CAM Prep & CNC Handling (per board)", "unit_cost_lkr": round(base_prep, 2)})

        area_note = f"{area_cm2:.1f} cm² min" if actual_area_cm2 < min_area else f"{area_cm2:.1f} cm²"
        area_unit_lkr = (area_cm2 * float(cfg.get("price_per_cm2", 6.0)) * mult) + layer_addon_lkr
        breakdown.append({"item": f"Substrate ({area_note}, {layers}L)", "unit_cost_lkr": round(area_unit_lkr, 2)})

        mat_item = QuotationService._find_catalog_item(cat["materials"], material)
        mat_fee = float(mat_item.get("cost_lkr", 0.0)) if (mat_item and mat_item.get("enabled", True)) else float(cfg.get("material_surcharges", {}).get(material, 0.0))
        if mat_fee > 0:
            breakdown.append({"item": f"Base Material ({material})", "unit_cost_lkr": mat_fee})

        mask_item = QuotationService._find_catalog_item(cat["solder_mask"], mask_color)
        mask_label = mask_item.get("label", mask_color) if mask_item else mask_color
        mask_fee = float(mask_item.get("cost_lkr", 0.0)) if (mask_item and mask_item.get("enabled", True)) else float(cfg.get("mask_surcharges", {}).get(mask_color.lower(), 0.0))
        if mask_fee > 0:
            breakdown.append({"item": f"Solder Mask Color ({mask_label})", "unit_cost_lkr": mask_fee})

        silk_item = QuotationService._find_catalog_item(cat["silkscreen"], silk_color)
        silk_label = silk_item.get("label", silk_color) if silk_item else silk_color
        silk_fee = float(silk_item.get("cost_lkr", 0.0)) if (silk_item and silk_item.get("enabled", True)) else float(cfg.get("silkscreen_surcharges", {}).get(silk_color.lower(), 0.0))
        if silk_fee > 0:
            breakdown.append({"item": f"Silkscreen Color ({silk_label})", "unit_cost_lkr": silk_fee})

        fin_item = QuotationService._find_catalog_item(cat["surface_finish"], surface)
        fin_label = fin_item.get("label", surface) if fin_item else surface
        fin_fee = float(fin_item.get("cost_lkr", 0.0)) if (fin_item and fin_item.get("enabled", True)) else float(cfg.get("surface_finish", {}).get(surface, 0.0))
        if fin_fee > 0:
            breakdown.append({"item": f"Surface Finish ({fin_label})", "unit_cost_lkr": fin_fee})

        cu_item = QuotationService._find_catalog_item(cat["copper_weight"], copper_wt)
        cu_fee = float(cu_item.get("cost_lkr", 0.0)) if (cu_item and cu_item.get("enabled", True)) else float(cfg.get("copper_weight", {}).get(copper_wt, 0.0))
        if cu_fee > 0:
            breakdown.append({"item": f"Copper Weight ({copper_wt})", "unit_cost_lkr": cu_fee})

        th_item = QuotationService._find_catalog_item(cat["thickness"], thickness)
        th_fee = float(th_item.get("cost_lkr", 0.0)) if (th_item and th_item.get("enabled", True)) else float(cfg.get("thickness_surcharge", {}).get(thickness, 0.0))
        if th_fee > 0:
            breakdown.append({"item": f"Thickness ({thickness} mm)", "unit_cost_lkr": th_fee})

        fab_method = str(specs.get("fabrication_method", "")).strip()
        if fab_method:
            fab_item = QuotationService._find_catalog_item(cat.get("fabrication_methods", []), fab_method)
            fab_fee = float(fab_item.get("cost_lkr", 0.0)) if (fab_item and fab_item.get("enabled", True)) else 0.0
            if fab_fee > 0:
                breakdown.append({"item": f"Fabrication ({fab_item.get('label', fab_method) if fab_item else fab_method})", "unit_cost_lkr": fab_fee})

        tool_used = str(specs.get("tool_used", "")).strip()
        if tool_used:
            tool_item = QuotationService._find_catalog_item(cat.get("ecad_tools", []), tool_used)
            tool_fee = float(tool_item.get("cost_lkr", 0.0)) if (tool_item and tool_item.get("enabled", True)) else 0.0
            if tool_fee > 0:
                breakdown.append({"item": f"ECAD Tool ({tool_item.get('label', tool_used) if tool_item else tool_used})", "unit_cost_lkr": tool_fee})

        ex_by_key = {it["key"]: it for it in cat["extras"]}
        if design_count > 1 and ex_by_key.get("extra_design", {}).get("enabled", True):
            ed_fee = float(ex_by_key.get("extra_design", {}).get("cost_lkr", cfg.get("extra_design_fee", 350.0)))
            if ed_fee > 0:
                breakdown.append({"item": f"Extra: {design_count} Distinct Designs", "unit_cost_lkr": ed_fee * (design_count - 1)})

        if dfm_rules["small_vcut"].get("enabled", True) and min(w, h) < float(dfm_rules["small_vcut"].get("threshold_mm", 15.0)):
            fee = float(dfm_rules["small_vcut"].get("cost_lkr", 200.0))
            if fee > 0:
                breakdown.append({"item": f"Extra: Small Sub-{dfm_rules['small_vcut'].get('threshold_mm', 15.0):g}mm V-Cut", "unit_cost_lkr": fee})

        if dfm_rules["complex_slots"].get("enabled", True) and total_slots > 0:
            fee = float(dfm_rules["complex_slots"].get("cost_lkr", 180.0))
            if fee > 0:
                breakdown.append({"item": f"Extra: Milled Slots ({total_slots})", "unit_cost_lkr": fee})

        hole_thresh = int(dfm_rules["high_hole_density"].get("threshold_holes", 800))
        if dfm_rules["high_hole_density"].get("enabled", True) and holes_per_board > hole_thresh:
            fee = float(dfm_rules["high_hole_density"].get("cost_lkr", 250.0))
            if fee > 0:
                breakdown.append({"item": f"Extra: High Hole Density ({holes_per_board} > {hole_thresh})", "unit_cost_lkr": fee})

        micro_thresh = float(dfm_rules["micro_drill"].get("threshold_mm", 0.30))
        if dfm_rules["micro_drill"].get("enabled", True) and min_drill < micro_thresh:
            fee = float(dfm_rules["micro_drill"].get("cost_lkr", 450.0))
            if fee > 0:
                breakdown.append({"item": f"Extra: Micro-Drill < {micro_thresh:.2f}mm ({min_drill} mm)", "unit_cost_lkr": fee})

        tool_thresh = int(dfm_rules["extra_tool"].get("threshold_tools", 10))
        if dfm_rules["extra_tool"].get("enabled", True) and unique_drills > tool_thresh:
            fee = float(dfm_rules["extra_tool"].get("cost_lkr", 30.0))
            if fee > 0:
                breakdown.append({"item": f"Extra: {unique_drills} Distinct Drill Tools (>{tool_thresh})", "unit_cost_lkr": (unique_drills - tool_thresh) * fee})

        if gold_fingers and ex_by_key.get("gold_fingers", {}).get("enabled", True):
            fee = float(ex_by_key.get("gold_fingers", {}).get("cost_lkr", cfg.get("gold_fingers_fee", 600.0)))
            if fee > 0:
                breakdown.append({"item": "Extra: Gold Fingers Beveling", "unit_cost_lkr": fee})

        if castellated and ex_by_key.get("castellated_holes", {}).get("enabled", True):
            fee = float(ex_by_key.get("castellated_holes", {}).get("cost_lkr", cfg.get("castellated_holes_fee", 500.0)))
            if fee > 0:
                breakdown.append({"item": "Extra: Castellated Half-Holes", "unit_cost_lkr": fee})

        if remove_mark and ex_by_key.get("without_producer_mark", {}).get("enabled", True):
            fee = float(ex_by_key.get("without_producer_mark", {}).get("cost_lkr", cfg.get("remove_mark_fee", 120.0)))
            if fee > 0:
                breakdown.append({"item": "Remove Producer Mark", "unit_cost_lkr": fee})

        selected_custom_extras = {str(x) for x in (specs.get("custom_extras") or [])}
        builtin_extra_keys = {"extra_design", "gold_fingers", "castellated_holes", "without_producer_mark"}
        for ext_item in cat.get("extras", []):
            ek = str(ext_item.get("key", ""))
            if ek in builtin_extra_keys or not ext_item.get("enabled", True):
                continue
            if ek in selected_custom_extras:
                fee = float(ext_item.get("cost_lkr", 0.0))
                if fee > 0:
                    breakdown.append({"item": f"Extra: {ext_item.get('label', ek)}", "unit_cost_lkr": fee})

        items_curr = []
        for b in breakdown:
            u_curr = round(b["unit_cost_lkr"] * factor, 2)
            items_curr.append({
                "item": b["item"],
                "unit_cost": u_curr,
                "cost": round(u_curr * qty, 2),
            })

        unit_subtotal_curr = round(sum(i["unit_cost"] for i in items_curr), 2)
        subtotal_curr = round(unit_subtotal_curr * qty, 2)

        raw_svc = specs.get("service_charge") if isinstance(specs.get("service_charge"), dict) else cfg["default_service_charge"]
        svc_enabled = bool(raw_svc.get("enabled", True))
        svc_type = str(raw_svc.get("type") or "percentage").lower()
        if svc_type == "flat":
            svc_type = "static"
        static_scope = str(raw_svc.get("static_scope") or "per_board").lower()
        if static_scope not in ("per_board", "per_order"):
            static_scope = "per_board"
        svc_val = max(0.0, float(raw_svc.get("value", 0.0)))

        if not svc_enabled or svc_val == 0.0:
            unit_svc_curr = 0.0
            svc_fee_curr = 0.0
            unit_curr = unit_subtotal_curr
            total_curr = subtotal_curr
            mode_out = "disabled" if not svc_enabled else svc_type
            svc_label = "Service Charge (Disabled)" if not svc_enabled else "Service Charge (Free)"
        elif svc_type == "static":
            if static_scope == "per_order":
                svc_fee_curr = round(svc_val * factor, 2)
                unit_svc_curr = round(svc_fee_curr / qty, 2)
                total_curr = round(subtotal_curr + svc_fee_curr, 2)
                unit_curr = round(total_curr / qty, 2)
                mode_out = "static_per_order"
                svc_label = "Service Charge (Static · Per Order)"
            else:
                unit_svc_curr = round(svc_val * factor, 2)
                svc_fee_curr = round(unit_svc_curr * qty, 2)
                unit_curr = round(unit_subtotal_curr + unit_svc_curr, 2)
                total_curr = round(unit_curr * qty, 2)
                mode_out = "static_per_board"
                svc_label = "Service Charge (Static · Per Board)"
        else:
            unit_svc_curr = round(unit_subtotal_curr * (svc_val / 100.0), 2)
            svc_fee_curr = round(unit_svc_curr * qty, 2)
            unit_curr = round(unit_subtotal_curr + unit_svc_curr, 2)
            total_curr = round(unit_curr * qty, 2)
            mode_out = "percentage"
            svc_val_str = f"{svc_val:g}%"
            svc_label = f"Service Charge ({svc_val_str})"

        return {
            "currency": target_curr,
            "symbol": symbol,
            "country": specs.get("country") or conv["country"],
            "quantity": qty,
            "actual_area_cm2": actual_area_cm2,
            "charged_area_cm2": round(area_cm2, 2),
            "costing_model": "static_per_unit",
            "subtotal": subtotal_curr,
            "unit_subtotal": unit_subtotal_curr,
            "service_charge_enabled": svc_enabled,
            "unit_service_charge": unit_svc_curr,
            "service_charge": svc_fee_curr,
            "service_charge_mode": mode_out,
            "service_charge_scope": static_scope,
            "service_charge_value": svc_val,
            "service_charge_label": svc_label,
            "unit_cost": unit_curr,
            "total_cost": total_curr,
            "breakdown": items_curr,
            "is_rough_estimate": True,
        }

    @staticmethod
    def calculate_final_machining_cost(
        toolpath_length_mm: float,
        holes_count: int,
        tool_changes_count: int,
        material_cost_lkr: float = 1500.0,
        machine_hourly_rate: float = 4500.0,
        currency_code: str = "LKR",
        tool_change_fee: float = 150.0,
        hole_wear_fee: float = 2.0,
        override_total_time_min: Optional[float] = None,
        motion_time_minutes: Optional[float] = None,
        setup_pause_minutes: Optional[float] = None,
        kinematics_summary: str = "",
        formatted_time: str = "",
    ) -> Dict[str, Any]:
        if override_total_time_min is not None and float(override_total_time_min) > 0:
            total_time_min = round(float(override_total_time_min), 1)
        else:
            cutting_time_min = toolpath_length_mm / 300.0
            drilling_time_min = (holes_count * 4.0) / 60.0
            toolchange_time_min = (tool_changes_count * 30.0) / 60.0
            total_time_min = round(cutting_time_min + drilling_time_min + toolchange_time_min, 1)

        machine_cost_lkr = (total_time_min / 60.0) * machine_hourly_rate
        wear_cost_lkr = tool_changes_count * float(tool_change_fee) + holes_count * float(hole_wear_fee)
        total_lkr = material_cost_lkr + machine_cost_lkr + wear_cost_lkr

        conv = QuotationService.CURRENCY_RATES_FROM_LKR.get(
            currency_code.upper(), QuotationService.CURRENCY_RATES_FROM_LKR["LKR"]
        )
        factor = conv["factor"]

        return {
            "currency": currency_code.upper(),
            "symbol": conv["symbol"],
            "total_time_minutes": total_time_min,
            "motion_time_minutes": round(float(motion_time_minutes), 1) if motion_time_minutes is not None else total_time_min,
            "setup_pause_minutes": round(float(setup_pause_minutes), 1) if setup_pause_minutes is not None else 0.0,
            "formatted_time": formatted_time or f"{total_time_min} min",
            "kinematics_summary": kinematics_summary,
            "machine_hourly_rate_lkr": float(machine_hourly_rate),
            "material_cost_lkr": float(material_cost_lkr),
            "tool_wear_cost_lkr": float(wear_cost_lkr),
            "machine_cost": round(machine_cost_lkr * factor, 2),
            "material_cost": round(material_cost_lkr * factor, 2),
            "tool_wear_cost": round(wear_cost_lkr * factor, 2),
            "final_cost": round(total_lkr * factor, 2),
            "is_rough_estimate": False,
        }
