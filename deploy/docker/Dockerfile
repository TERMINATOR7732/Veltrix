# ==============================================================================
# VELTRIX APPLIANCE MULTI-STAGE DOCKERFILE
# Stage 1: Build Frontend Assets (React 18 / Vite / TypeScript)
# Stage 2: Hardened Python 3.12 Production Runtime (FastAPI ASGI Daemon)
# ==============================================================================

# --- Stage 1: Frontend Build ---
FROM node:22-alpine AS frontend-builder
WORKDIR /build

COPY packages/frontend/package*.json ./
RUN npm ci

COPY packages/frontend ./
RUN npm run build

# --- Stage 2: Production Python Daemon ---
FROM python:3.12-slim AS runner

# Install essential runtime tools (curl for healthchecks)
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

# Set up unprivileged user (UID 10001)
RUN groupadd -g 10001 veltrix && \
    useradd -u 10001 -g veltrix -s /bin/false -m veltrix

WORKDIR /app

# Install Python production dependencies
COPY requirements-prod.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements-prod.lock

# Copy packages and code
COPY pyproject.toml README.md ./
COPY packages ./packages

# Copy pre-built frontend bundle from Stage 1 into packages/frontend/dist
COPY --from=frontend-builder /build/dist ./packages/frontend/dist

# Install daemon package in standard non-editable mode
RUN pip install --no-cache-dir --no-deps .

# Prepare writable data directory for SQLite / DuckDB
RUN mkdir -p /data /tmp && \
    chown -R veltrix:veltrix /data /tmp /app

USER 10001:10001

ENV VELTRIX_ENV=production \
    VELTRIX_HOST=0.0.0.0 \
    VELTRIX_PORT=8000 \
    VELTRIX_DATA_DIR=/data \
    VELTRIX_SQLITE_PATH=/data/veltrix.db \
    VELTRIX_LAKEHOUSE_DIR=/data/lakehouse \
    VELTRIX_FRONTEND_DIST_DIR=/app/packages/frontend/dist \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --retries=3 --start-period=5s \
    CMD curl -f http://127.0.0.1:8000/healthz || exit 1

CMD ["uvicorn", "veltrix_daemon.main:app", "--host", "0.0.0.0", "--port", "8000"]
