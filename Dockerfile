# Production Dockerfile for KiBlocks PCBFab Studio
FROM python:3.12-slim

LABEL org.opencontainers.image.title="KiBlocks PCBFab" \
      org.opencontainers.image.description="Open-source Gerber & Excellon to CNC G-Code Converter, Multi-Sheet Panelizer, and CAM Studio" \
      org.opencontainers.image.source="https://github.com/VimuthWickramasinghe/PCBtoGcode" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    DEBIAN_FRONTEND=noninteractive \
    PORT=9750 \
    HOST=0.0.0.0

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgeos-dev \
    udev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

RUN mkdir -p /app/storage/data /app/storage/buckets/gerbers /app/storage/buckets/thumbnails /app/storage/buckets/gcode_packages

EXPOSE 9750 8090 8088

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:9750/api/theme || exit 1

CMD ["python3", "-B", "run_webapp.py", "9750"]
