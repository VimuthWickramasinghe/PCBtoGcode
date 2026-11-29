"""
Notion Theme & Personalization Service.
Provides clean, accessible 3-layer Notion Light & Dark defaults,
time-scheduled theme switching, and customizable overrides.
"""
from typing import Dict, Any


class ThemeService:
    DEFAULT_THEMES = {
        "light": {
            "name": "KiBlocks Clean Light",
            "bg_canvas": "#ffffff",
            "bg_sidebar": "#f7f7f5",
            "bg_surface": "#ffffff",
            "bg_elevated": "#fbfbfa",
            "bg_hover": "#efefed",
            "bg_active": "#e8e8e5",
            "border_hairline": "#e9e9e7",
            "border_strong": "#d3d3cf",
            "text_primary": "#37352f",
            "text_secondary": "#5f5e59",
            "text_muted": "#787774",
            "accent": "#2383e2",
            "accent_hover": "#1a6fc4",
            "accent_soft": "#e8f2fc",
        },
        "dark": {
            "name": "KiBlocks Studio Dark",
            "bg_canvas": "#191919",
            "bg_sidebar": "#202020",
            "bg_surface": "#252525",
            "bg_elevated": "#2c2c2c",
            "bg_hover": "#2f2f2f",
            "bg_active": "#383838",
            "border_hairline": "#323232",
            "border_strong": "#464646",
            "text_primary": "#ebebea",
            "text_secondary": "#b5b5b3",
            "text_muted": "#8c8c89",
            "accent": "#3b95f5",
            "accent_hover": "#5ca8f8",
            "accent_soft": "#1a2f46",
        },
    }

    @staticmethod
    def get_effective_theme(user_prefs: Dict[str, Any], current_hour: int = 12) -> Dict[str, Any]:
        mode = user_prefs.get("theme_mode", "light")
        if mode == "auto_schedule":
            start_hr = int(user_prefs.get("schedule_dark_start", 19))
            end_hr = int(user_prefs.get("schedule_dark_end", 7))
            if start_hr > end_hr:
                is_dark = current_hour >= start_hr or current_hour < end_hr
            else:
                is_dark = start_hr <= current_hour < end_hr
            mode = "dark" if is_dark else "light"

        if mode not in ("light", "dark"):
            mode = "light"

        base = ThemeService.DEFAULT_THEMES[mode].copy()
        custom = user_prefs.get(f"{mode}_overrides", {}) or {}
        for k, v in custom.items():
            if v:
                base[k] = v
        base["active_mode"] = mode
        return base
