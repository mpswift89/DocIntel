# One image recipe for every Python service in the uv workspace.
#   docker build --build-arg PACKAGE=orchestrator --build-arg APP_CMD=orchestrator .
# Cloud Run sets PORT; every service honours HOST/PORT.
FROM python:3.13-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv

ARG PACKAGE
ARG EXTRAS=""
ARG APP_CMD
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" HOST=0.0.0.0 DATA_DIR=/app/data APP_CMD=${APP_CMD} PYTHONUNBUFFERED=1
WORKDIR /app

# workspace manifests first (layer cache), then sources
COPY pyproject.toml uv.lock .python-version ./
COPY libs libs
COPY services services
COPY mcp-servers mcp-servers
COPY evals evals
RUN test -n "$PACKAGE" && uv sync --frozen --no-dev --package "$PACKAGE" $EXTRAS

COPY data/seed data/seed
RUN useradd --system --uid 10001 app && mkdir -p data/runtime && chown -R app data/runtime
USER app

CMD ["sh", "-c", "exec $APP_CMD"]
