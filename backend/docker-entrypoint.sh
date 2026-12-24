#!/bin/sh
set -e
echo "[finflow] applying database migrations"
alembic upgrade head
if [ "${SEED_ON_START:-false}" = "true" ]; then
  echo "[finflow] loading synthetic dataset (idempotent)"
  python -m app.seed
fi
if [ -n "${FIRST_ADMIN_OBJECT_ID:-}" ]; then
  python -m app.manage_users bootstrap
fi
exec "$@"
