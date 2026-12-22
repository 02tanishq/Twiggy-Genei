#!/bin/sh
# Container entrypoint: migrate, seed (idempotent), then serve.
set -e
alembic upgrade head
python backend/scripts/seed.py
exec uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port "${PORT:-7860}" \
  --proxy-headers --forwarded-allow-ips="*"
