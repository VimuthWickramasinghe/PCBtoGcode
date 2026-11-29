#!/usr/bin/env python3
"""
Top-level launcher for KiBlocks PCBFab Studio.
Automatically uses local pcb_env if present (for pygerber/Pillow) when invoked
outside Docker, and prevents __pycache__ clutter.
"""
import os
import sys

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
VENV_PY = os.path.join(BASE_DIR, "pcb_env", "bin", "python")

# Re-exec inside local pcb_env if running locally without pygerber on system Python
if os.path.isfile(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
    try:
        import pygerber  # noqa: F401
    except ImportError:
        os.execv(VENV_PY, [VENV_PY, "-B", __file__] + sys.argv[1:])

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app.main import start_server  # noqa: E402

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else int(os.environ.get("PORT", 9750))
    start_server(port=port)

