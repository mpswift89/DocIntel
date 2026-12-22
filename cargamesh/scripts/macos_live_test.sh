#!/usr/bin/env bash
# Runs the CRMKit live test against a throwaway CRM server (fresh SQLite, demo data, port 8199), then stops it.
set -euo pipefail
cd "$(dirname "$0")/.."
WORK="$(mktemp -d)"
export CRM_DATABASE_URL="sqlite:///$WORK/crm.db" APP_ENV=local
uv run crm-admin demo >/dev/null
PORT=8199 .venv/bin/crm-api >"$WORK/server.log" 2>&1 &   # the venv entry point, so $! is the server itself
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true; wait $SERVER 2>/dev/null || true; rm -rf "$WORK"' EXIT
for _ in $(seq 1 40); do curl -sf http://127.0.0.1:8199/healthz >/dev/null && break; sleep 0.25; done
PASSWORD="${CRM_DEMO_PASSWORD:-$(python3 -c "import json;print(json.load(open('data/seed/crm_demo.json'))['demo_password'])")}"
cd apps/macos/CRMKit
CRM_LIVE_URL=http://127.0.0.1:8199 CRM_LIVE_EMAIL=admin@ruta-azul.example.com CRM_LIVE_PASSWORD="$PASSWORD" swift test
