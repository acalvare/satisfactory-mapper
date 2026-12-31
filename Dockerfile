# Multi-stage Dockerfile for Satisfactory Mapper
# Stage 1: Build React + TypeScript + Vite SPA
FROM node:20-slim AS frontend-builder

WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: Non-root Python 3.12 runtime
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    BIND_HOST=0.0.0.0 \
    BIND_PORT=8000 \
    SAVE_DIR=/saves \
    DATA_DIR=/data \
    POLL_INTERVAL_SEC=15

RUN groupadd --gid 1000 mapper \
    && useradd --uid 1000 --gid mapper --shell /usr/sbin/nologin --create-home mapper \
    && mkdir -p /app /data /saves \
    && chown -R mapper:mapper /app /data

WORKDIR /app

COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/app /app/backend/app
COPY schemas /app/schemas
COPY scripts/seed_catalog.py /app/scripts/seed_catalog.py
COPY --from=frontend-builder /src/frontend/dist /app/frontend/dist

RUN pip install --no-cache-dir --no-build-isolation /app/backend || pip install --no-cache-dir /app/backend \
    && chown -R mapper:mapper /app /data

WORKDIR /app/backend
USER mapper

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('BIND_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3)" || exit 1

CMD ["sh", "-c", "exec uvicorn app.main:app --host \"${BIND_HOST:-0.0.0.0}\" --port \"${BIND_PORT:-8000}\""]
