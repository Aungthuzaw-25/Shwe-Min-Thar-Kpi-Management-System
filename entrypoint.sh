#!/usr/bin/env bash
set -euo pipefail

# ==========================================
# Dynamic Port & Worker Configuration
# ==========================================
PORT="${PORT:-8000}"
HOST="${HOST:-0.0.0.0}"
WORKERS="${GUNICORN_WORKERS:-2}"
TIMEOUT="${GUNICORN_TIMEOUT:-120}"
LOG_LEVEL="${LOG_LEVEL:-info}"
# Trusted proxy IPs for X-Forwarded-For (uvicorn trusts ONLY these
# peers' XFF headers for the client IP used by rate limits and audit
# logs). Default 127.0.0.1: the local/VPS nginx on the same host.
# NEVER "*" — any client could then forge the first XFF entry and
# defeat per-IP rate limits (and falsify audit IPs). Comma-separated
# list when several proxies sit in front.
# Railway: the platform terminates TLS at its edge routers and
# forwards XFF — set FORWARDED_ALLOW_IPS to the Railway router IP(s)
# for the deployment (see Railway docs); until then uvicorn ignores
# XFF and rate limits/audit see the router as the peer (safe side).
FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-127.0.0.1}"

echo "=================================================="
echo "🚀 Initializing Application Deployment on Railway"
echo "⚙️  Binding to ${HOST}:${PORT} with ${WORKERS} worker(s)"
echo "=================================================="

# ==========================================
# 1. Pre-Flight Database Connectivity Check
# ==========================================
echo "⏳ Step 1: Checking PostgreSQL Connectivity..."

python - << 'EOF'
import os
import sys
import asyncio
from urllib.parse import urlparse
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy import text

db_url = os.getenv("DATABASE_URL")
if not db_url:
    print("❌ ERROR: DATABASE_URL environment variable is not defined.")
    sys.exit(1)

# Ensure the protocol is compliant with asyncpg. For Neon, sslmode is not accepted by
# asyncpg; we need to enable SSL via connect_args instead.
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql+asyncpg://", 1)
elif db_url.startswith("postgresql://") and not db_url.startswith("postgresql+asyncpg://"):
    db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)

# Remove unsupported asyncpg query parameters before connection.
for token in ("?sslmode=require", "&sslmode=require", "?channel_binding=require", "&channel_binding=require"):
    db_url = db_url.replace(token, "")

clean_url = db_url
parsed_url = urlparse(clean_url)
local_hosts = {"localhost", "127.0.0.1", "::1", "postgres-qa"}
connect_args = {}
if clean_url.startswith("postgresql+asyncpg://") and (parsed_url.hostname or "").lower() not in local_hosts:
    connect_args["ssl"] = True

async def verify_connection():
    max_retries = 5
    retry_interval = 2
    for attempt in range(1, max_retries + 1):
        try:
            engine = create_async_engine(clean_url, pool_pre_ping=True, connect_args=connect_args)
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            await engine.dispose()
            print("✅ Database is reachable and accepting connections.")
            return True
        except Exception as e:
            print(f"⚠️  Database connection attempt {attempt}/{max_retries} failed: {e}")
            if attempt < max_retries:
                await asyncio.sleep(retry_interval)
            else:
                print("❌ ERROR: Could not establish database connection within timeout.")
                sys.exit(1)

asyncio.run(verify_connection())
EOF

# ==========================================
# 2. Database Migrations
# ==========================================
echo "🚀 Step 2: Running Database Schema Migrations..."
if [[ "${SKIP_DATABASE_MIGRATIONS:-false}" == "true" ]]; then
    echo "⏭️  Step 2: Database migrations disabled for this startup."
else
    alembic upgrade head
    echo "✅ Migrations completed successfully."
fi

# ==========================================
# 3. Idempotent Initial Data
# ==========================================
# The FULL seed is refused in production (it would create demo
# departments/users/formulas); the what's-new launch entries are
# still seeded there via the prod-safe whats-new-only path, which
# inserts nothing else and is idempotent by title.
if [[ "${SKIP_DATABASE_SEED:-false}" == "true" ]]; then
    echo "⏭️  Step 3: Database seed disabled for this environment."
elif [[ "${ENV:-}" == "production" && "${ALLOW_PROD_SEED:-}" != "true" ]]; then
    echo "⛔ Step 3: Full database seed refused in production (ALLOW_PROD_SEED is not 'true'); seeding what's-new entries only."
    python -m app.database.seed --whats-new-only
    echo "✅ What's-new entries seeded."
else
    echo "🌱 Step 3: Running idempotent database initialization..."
    python -m app.database.seed
    echo "✅ Database initialization completed successfully."
fi

# ==========================================
# 4. Server Startup
# ==========================================
if [[ "${RUN_SCHEDULER:-false}" == "true" ]]; then
    echo "⏰ Starting dedicated scheduler process..."
    exec python -m app.background_jobs.runner
fi

echo "🔥 Step 4: Starting Gunicorn / Uvicorn Server..."
exec gunicorn app.main:app \
    --workers "$WORKERS" \
    --worker-class uvicorn.workers.UvicornWorker \
    --bind "${HOST}:${PORT}" \
    --timeout "$TIMEOUT" \
    --keep-alive 5 \
    --log-level "$LOG_LEVEL" \
    --access-logfile - \
    --error-logfile - \
    --forwarded-allow-ips "$FORWARDED_ALLOW_IPS" \
    --proxy-allow-from "$FORWARDED_ALLOW_IPS"