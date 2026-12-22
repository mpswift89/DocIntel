# --- 1. build the UI ---
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
# npm silently skips an optional native package it could not download, and the build then fails with a confusing error.
RUN npm ci --no-audit --no-fund --fetch-retries=5 --maxsockets=6 && node -e "require('lightningcss')"
COPY frontend/ ./
RUN npm run build

# --- 2. run the API, which also serves the UI ---
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH="/srv/.venv/bin:$PATH"
# Dependencies first: editing code does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev
COPY app ./app
COPY configs ./configs
COPY data/docs ./data/docs
COPY eval_reports ./eval_reports
COPY --from=ui /ui/dist ./frontend/dist
# The index and the demo database are part of the image, so the container starts ready.
RUN python -m app.tools.seed_db && python -m app.rag.ingest \
    && useradd --create-home app && chown -R app data eval_reports
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python -c "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
