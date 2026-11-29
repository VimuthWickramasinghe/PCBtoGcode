#!/usr/bin/env bash
# =============================================================================
# KiBlocks PCBFab Runner Script
# Usage:
#   ./pcb_run.sh webapp      - Start KiBlocks PCBFab Web Studio (port 9750)
#   ./pcb_run.sh studio      - Start Standalone Config Studio (port 8090)
#   ./pcb_run.sh generate    - Run on-demand G-code generator CLI
#   ./pcb_run.sh docker-up   - Build & start Docker container on demand
#   ./pcb_run.sh docker-down - Stop Docker container
#   ./pcb_run.sh docker-logs - Tail container logs
# =============================================================================

set -e
export PYTHONDONTWRITEBYTECODE=1

PY_BIN="python3"
if [ -x "./pcb_env/bin/python" ]; then
  PY_BIN="./pcb_env/bin/python"
fi

CMD="${1:-webapp}"

case "$CMD" in
  webapp)
    echo "Starting KiBlocks PCBFab Studio at http://localhost:9750 ..."
    "$PY_BIN" -B run_webapp.py 9750
    ;;
  studio)
    echo "Starting KiBlocks PCBFab Config Studio at http://localhost:8090 ..."
    "$PY_BIN" -B config_studio.py --port 8090
    ;;
  generate)
    shift
    echo "Running on-demand KiBlocks PCBFab Panelizer & Manufacturing Pipeline..."
    "$PY_BIN" -B gcode_paralel_manufacture.py "$@"
    ;;
  docker-up)
    echo "Starting KiBlocks PCBFab Docker container on port 9750..."
    docker compose up -d --build
    echo "Web App available at: http://localhost:9750"
    ;;
  docker-down)
    echo "Stopping KiBlocks PCBFab Docker container..."
    docker compose down
    ;;
  docker-logs)
    docker compose logs -f
    ;;
  *)
    echo "Unknown command: $CMD"
    echo "Available commands: webapp | studio | generate | docker-up | docker-down | docker-logs"
    exit 1
    ;;
esac

