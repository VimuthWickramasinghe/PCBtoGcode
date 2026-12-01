<div align="center">
  <img src="assets/Logo%20mark.svg" alt="KiBlocks PCBFab Logo" width="88" height="88" />
  <h1>KiBlocks PCBFab</h1>
  <p><strong>Open-Source Gerber &amp; Excellon to CNC G-Code Converter, Multi-Sheet Panelizer, and Web Manufacturing Studio</strong></p>

  <p>
    <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-black.svg"></a>
    <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-2383e2.svg">
    <img alt="Docker Ready" src="https://img.shields.io/badge/Docker-Ready-2383e2.svg">
  </p>
</div>

---

**KiBlocks PCBFab** turns raw KiCad and EasyEDA Gerber (`RS-274X`, `X2/X3`, macro apertures, `G36/G37` regions) and Excellon drill files into fabrication-ready CNC G-code, SVG inspection previews, and an end-to-end **Web Manufacturing Studio** for PCB prototyping shops and makers.

---

## Key Capabilities

- **Full Non-Copper Clearing (Hybrid & Single-Tool)**
  - Automatically removes **all** unwanted copper across open areas and board-edge pullback margins (no leftover copper sheets on boards without a ground pour).
  - Hybrid 2-tool strategy (`clear_tool_dia`: `1.0 mm` flat endmill bulk pocket clearing + `tool_dia`: `0.2 mm` V-bit trace isolation, crevice cleanup, and edge clearing) cuts machining time sharply while maintaining `0 mm²` trace overcut.
  - Supports single-tool full rubout (`--clear-tool-dia 0`) or isolation-only mode (`--no-clear-copper`).
- **Dual-Sided A4 Panelization (`gcode_paralel_manufacture.py`)**
  - Packs multiple PCB orders onto shared A4 copper clad sheets (`0° / 90°` auto-rotation), generates step-tagged breakaway tabs (mouse bites, milling slots, V-score), and splits operations cleanly across Front Half and Back Half Y-axis shifts with clamp-holder collision clipping.
- **Inside-Pad Solder Mask Clearing**
  - Pocket-clears inside solder mask pad openings (`0.4 mm` bit) with `M0` Z-touch-off pause rather than cutting outside pad perimeters.
- **Two-Stage Slot & Drill Programs**
  - Separate drill files grouped per bit diameter (`_drill_<dia>mm.gcode` + `-mirrored.gcode`), vertical relief peck pre-drilling along non-circular slots, and multi-pass endmill slot finishing.
- **KiBlocks PCBFab Web Studio (`http://localhost:9750`)**
  - **Orders Board & Table**: Guided Gerber folder/ZIP upload, live KiCad layer previews & final board previews (including automatic contrast silkscreen pairing for Black/White/Yellow masks), auto-detected board width/length, DFM checks, and configurable static/percentage costing.
  - **Multi-Machine & Multi-Firmware Fleet (`Machines`)**: Save multiple CNC router profiles (`storage/data/machines.json`) with per-machine travel/milling bed limits, Y-split thresholds, Z-probe switch coordinates, and simultaneous live connections across **FluidNC** (WS/HTTP/Telnet/USB), **GRBL 1.1 / grblHAL** (USB/TCP), **Marlin CNC** (USB/TCP with `G28`/`M114`/`M410`/`M999`/`M112`), and **Klipper via Moonraker** (HTTP REST API + virtual SD uploads).
  - **Production Jobs & Race-Line**: Select target machine profiles per job so sheet panelization uses that controller's milling bounds, monitor real-time sheet progress synced with the embedded **KiBlocks PCBFab CAM Studio** dispatcher (`Tick All` / `Untick All` / Machine Profile selector), and move completed CNC jobs through `Testing & Inspection` -> **`Shipment Stage Jobs`** -> **`Completed Jobs`** while keeping linked orders and individual board units (`PCB-xxxx-001`) synchronized.
  - **Backups**: Export JSON collections (`orders.json`, `jobs.json`, `machines.json`, `quotation_config.json`, `themes.json`, `account.json`) or full `.zip` backups.

---

## Quick Start & Hosting Options

### Option 1: Docker Compose (Recommended Local Host)

Run **KiBlocks PCBFab** locally in a self-contained container with zero host Python dependency conflicts:

```bash
git clone https://github.com/VimuthWickramasinghe/PCBtoGcode.git
cd PCBtoGcode
docker compose up -d --build
# Or using the helper script:
./pcb_run.sh docker-up
```

Open **`http://localhost:9750`** in your browser.

Useful container commands:

```bash
./pcb_run.sh docker-logs   # Follow container logs
./pcb_run.sh docker-down   # Stop and remove container
```

Persistent state is stored in a Docker named volume (`kiblocks_storage` -> `/app/storage`). To use custom host config files without rebuilding the image, uncomment the config volume mounts in [`docker-compose.yml`](docker-compose.yml).

### Option 2: Direct `docker run`

Build locally or run a distributed container image:

```bash
docker build -t kiblocks-pcbfab:latest .
docker run -d \
  --name kiblocks_pcbfab \
  --restart unless-stopped \
  -p 9750:9750 \
  -v kiblocks_storage:/app/storage \
  kiblocks-pcbfab:latest
```

To expose a USB GRBL/FluidNC serial CNC controller on Linux, add `--device=/dev/ttyUSB0:/dev/ttyUSB0`.

### Option 3: Native Linux / macOS Python Virtual Environment

Requires Python **3.10–3.12** and `libgeos` (usually bundled in `shapely` wheels):

```bash
python3 -m venv pcb_env
source pcb_env/bin/activate
pip install -r requirements.txt

# Launch the Web Studio (port 9750):
./pcb_run.sh webapp

# Or launch the standalone Configuration Studio (port 8090):
./pcb_run.sh studio
```

---

## CLI Usage (Headless Gerber to G-Code)

### Folder Batch Conversion

```bash
# KiCad / standard Gerber folder (hybrid 1.0mm + 0.2mm clearing enabled via tool_config.json):
python3 -B gerber_to_gcode.py ./my_pcb_gerbers ./out_gcode

# Single-tool full copper clearing (no bit swap):
python3 -B gerber_to_gcode.py ./my_pcb_gerbers ./out_gcode --clear-tool-dia 0

# Perimeter isolation only (skip bulk open-area clearing):
python3 -B gerber_to_gcode.py ./my_pcb_gerbers ./out_gcode --no-clear-copper

# EasyEDA exports:
python3 -B gerber_to_gcode_easyeda.py ./easyeda_gerbers --config tool_config.json
```

### Multi-Sheet A4 Panelization Pipeline

```bash
./pcb_run.sh generate --projects project01 --out-gcode manufacture_gcode --out-svg manufacture_svg
```

### Instant Quotation CLI

```bash
python3 -B instant_quotation.py ./my_pcb_gerbers --qty 5 --mask-color black --json
```

---

## Configuration Reference

| File | Purpose |
| :--- | :--- |
| [`tool_config.json`](tool_config.json) | Spindle speeds, feeds, cut depths, passes, `clear_copper`, `clear_tool_dia` (`1.0 mm`), `clear_stepover` (`0.55`), `clear_feed_rate`, drill & cutout parameters |
| [`manufacture_config.json`](manufacture_config.json) | A4 copper blank dimensions, CNC XY bed limits (`bed_travel_x_mm`, `bed_travel_y_mm`, `y_split_threshold_mm`), tag widths, breakaway tab modes |
| [`pcb_holders.json`](pcb_holders.json) | Bed washer clamp coordinates and fixed Z-probe limit switch coordinates (keep-out clipping) |
| [`quotation_config.json`](quotation_config.json) | Base pricing, currency rate, service charge rate/mode, solder mask & silkscreen option catalog, finish & thickness pricing |
| [`ui_config.json`](ui_config.json) | Z-probe offset defaults, PCB thickness, height-map defaults, and CNC serial/Wi-Fi transport preferences |

Key copper-clearing flags in `tool_config.json` -> `"isolation"`:

```json
"isolation": {
  "tool_dia": 0.2,
  "cut_depth": -0.04,
  "feed_rate": 300.0,
  "plunge_rate": 80.0,
  "spindle_speed": 10000,
  "passes": 1,
  "stepover": 0.55,
  "clear_copper": true,
  "clear_tool_dia": 1.0,
  "clear_stepover": 0.55,
  "clear_feed_rate": 450.0,
  "safe_z": 5.0,
  "engrave_edge": true
}
```

---

## Distributing the Docker Image

To publish **KiBlocks PCBFab** for one-command installation by end users (`docker run` / `docker compose up`):

1. **GitHub Container Registry (GHCR)** — free for public open-source repos and directly integrated with GitHub Actions:
   ```bash
   docker buildx create --use
   docker buildx build \
     --platform linux/amd64,linux/arm64 \
     -t ghcr.io/<github-user>/kiblocks-pcbfab:latest \
     -t ghcr.io/<github-user>/kiblocks-pcbfab:v1.0.0 \
     --push .
   ```
   *(Supporting `linux/arm64` allows Raspberry Pi 4/5 CNC host deployment alongside x86_64 desktops.)*
2. **Docker Hub** — optionally mirror the same multi-arch tags to `docker.io/<user>/kiblocks-pcbfab:latest`.
3. **Automated Releases**: Add a `.github/workflows/docker-publish.yml` workflow triggered on `v*` git tags so every release builds signed `amd64`/`arm64` images automatically.
4. **End-User Compose File**: Distribute a standalone `compose.yaml` pointing to `image: ghcr.io/<github-user>/kiblocks-pcbfab:latest` with `- kiblocks_storage:/app/storage` so users don't even need to clone the repository.

---

## Roadmap & Upcoming Hardware Integration

- **Autolevel Height Map Probing & Automatic G-Code Warpage Compensation** *(in progress)*: Probe copper sheet surface grids (`G38.2`) and bilinearly warp `Z` depths directly inside every milling G-code program for uniform sub-`0.04 mm` isolation depth across warped copper clad boards.
- **Camera Calibration & Fiducial Auto-Alignment** *(planned)*: Downward-looking spindle camera calibration, optical fiducial hole/pad detection for dual-sided PCB flips, and automatic affine (`translate` + `rotate`) G-code correction prior to CNC dispatch.
- **Multi-Arch CI & Automated G-Code Geometry Regression Suite**: GitHub Actions pipeline running Gerber parsing, clearing coverage/zero-overcut assertions, and Docker image builds on every PR.

---

## Contributing & Reporting Issues

- **Contributing**: See [`CONTRIBUTING.md`](CONTRIBUTING.md) for local setup, coding conventions, and PR verification commands.
- **Reporting Bugs / Feature Requests**: Open an issue on [GitHub Issues](https://github.com/VimuthWickramasinghe/PCBtoGcode/issues) using the **Bug Report** or **Feature Request** template. Please do **not** upload proprietary/private `storage/` customer orders—attach only minimal sanitized Gerber/drill snippets and your config JSON.

---

## License

Released under the [MIT License](LICENSE).
