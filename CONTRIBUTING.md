# Contributing to KiBlocks PCBFab

Thank you for helping improve **KiBlocks PCBFab**! Whether you are fixing a Gerber parsing edge case, adding CAM toolpath optimizations, improving CNC controller support, or polishing the Web Studio UI, contributions are warmly welcomed.

---

## Development Setup

### Local Python Environment

```bash
git clone https://github.com/VimuthWickramasinghe/PCBtoGcode.git
cd PCBtoGcode
python3 -m venv pcb_env
source pcb_env/bin/activate
pip install -r requirements.txt
export PYTHONDONTWRITEBYTECODE=1
```

Run the Web Studio:

```bash
./pcb_run.sh webapp
# Opens http://localhost:9750
```

### Docker Environment

```bash
./pcb_run.sh docker-up
./pcb_run.sh docker-logs
```

---

## Project Architecture

- `gerber_to_gcode.py` — Pure Python + Shapely RS-274X / X2 / X3 Gerber and Excellon parser, hybrid non-copper clearing engine (`clear_tool_dia` + `tool_dia`), slot relief pre-drilling + endmill milling, and SVG preview generator.
- `gerber_to_gcode_easyeda.py` — EasyEDA project adapter converter.
- `gcode_paralel_manufacture.py` — Multi-sheet A4 CNC PCB panelizer, clamp fixture avoidance, dual-sided Y-split bed registration, solder mask pocket clearing, breakaway seam tabs, and embedded CAM Studio dashboard.
- `app/` — KiBlocks PCBFab Web Studio backend (`app/main.py`, `app/services/`, `app/database/`) and frontend (`app/templates/index.html`, `app/static/`).
- `fluidnc_sender.py`, `macros/` — FluidNC Wi-Fi / USB serial sender and probing macros.
- `tool_config.json`, `manufacture_config.json`, `pcb_holders.json`, `quotation_config.json` — User-editable hardware & fabrication configs.

---

## Coding Guidelines

1. **Zero Trace Overcut**: Every clearing or isolation toolpath modification must guarantee `copper.buffer(-eps).intersection(swept_paths)` remains near `0`. Test against boards both **with** ground pours (`project01`) and **without** ground pours (`project02`).
2. **Keep Clean State**: Do not commit runtime files under `storage/data/*.json`, `storage/buckets/*`, `pcb_env/`, or `__pycache__/`. Run Python with `-B` (`PYTHONDONTWRITEBYTECODE=1`).
3. **UI Design Tokens**: Keep `app/static/css/tokens.css`, `app/static/css/notion.css`, and `app/services/theme_service.py` synchronized for both Light and Dark modes (`>= 4.5:1` contrast).
4. **Small Focused Commits**: Group related changes cleanly and explain **why** a change was needed in the commit message.

---

## Pre-PR Verification Checklist

Before opening a Pull Request:

```bash
# 1. Verify CLI G-code conversion into a temporary folder
PYTHONDONTWRITEBYTECODE=1 python3 -B gerber_to_gcode.py ./path/to/gerbers /tmp/out_gcode

# 2. Check frontend JS syntax (if Node.js is installed)
node --check app/static/js/*.js

# 3. Validate Docker Compose configuration
docker compose config -q

# 4. Ensure no __pycache__ or private storage data is staged
git status
```

---

## Reporting Bugs

Please open a GitHub Issue using the Bug Report template and include:
- OS, Python or Docker version, and CNC firmware (FluidNC, GRBL, etc.)
- ECAD source (KiCad / EasyEDA version) and a minimal/sanitized Gerber or drill snippet if geometry-related
- Your active `tool_config.json` / `manufacture_config.json`
- Expected vs. actual G-code / SVG / UI behavior
