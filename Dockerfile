# ============================================================
# Stage 1: Build Tailwind CSS (Optimized for Production Cache)
# ============================================================
FROM node:26.12.1-alpine AS tailwind-builder

WORKDIR /app

# Copy configuration and style dependency files first
COPY tailwind.config.js ./
COPY static/css/ ./static/css/
COPY templates/ ./templates/
COPY app/ ./app/
COPY tools/build_asset_bundles.mjs ./tools/

# Install exact Tailwind + esbuild versions and build the production
# stylesheet, then the Phase 5b hashed CSS bundles + asset manifest.
# esbuild's native binary needs libc6-compat on musl (alpine); without it
# the bundle step fails at runtime even though the install succeeds.
RUN apk add --no-cache libc6-compat && \
    npm install --global --ignore-scripts tailwindcss@3.4.17 esbuild@0.28.2 && \
    tailwindcss -i ./static/css/input.css -o ./static/css/output.css --minify && \
    node tools/build_asset_bundles.mjs

# ============================================================
# Stage 2: FastAPI Production Application
# ============================================================
FROM python:3.11.18-slim

# Set production environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/code \
    PIP_NO_CACHE_DIR=1 \
    ENV=production

WORKDIR /code

# Install runtime libraries and temporary build tools, then remove the build-only
# packages in the same layer after installing the locked Python wheels.
COPY requirements.lock .
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        curl \
        libmagic1 \
        libpq-dev \
        libpq5 && \
    python -m pip install --no-cache-dir --only-binary=:all: --require-hashes --requirement requirements.lock && \
    apt-get purge -y --auto-remove build-essential libpq-dev && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* && \
    useradd --create-home --uid 1000 appuser

# Copy application source code
COPY app/ ./app/
COPY migrations/ ./migrations/
COPY static/ ./static/
COPY templates/ ./templates/
COPY alembic.ini ./
COPY entrypoint.sh ./

# Copy minified production CSS + Phase 5b bundles + asset manifest from
# Stage 1 (the context copy above has no output.css or bundles: both are
# build artifacts, excluded from the context by .dockerignore).
COPY --from=tailwind-builder /app/static/css/ /code/static/css/
COPY --from=tailwind-builder /app/static/asset-manifest.json /code/static/asset-manifest.json

# Setup directory structure, permissions, and make entrypoint executable
RUN mkdir -p uploads logs static/css && \
    chmod +x /code/entrypoint.sh && \
    chown -R appuser:appuser /code

# Switch to non-root user for runtime security
USER appuser

# Document exposed ports (PaaS compatible)
EXPOSE 8000

# Container Health Check (evaluating default port 8000 or overridden env)
HEALTHCHECK --interval=30s \
            --timeout=5s \
            --start-period=20s \
            --retries=3 \
    CMD curl -fsS http://localhost:8000/health || exit 1

# Define entrypoint script to execute pre-flight checks and migrations
ENTRYPOINT ["/code/entrypoint.sh"]