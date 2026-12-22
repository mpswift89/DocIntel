# DocIntel service. Build: docker compose build     Run: docker compose up -d
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-spa tesseract-ocr-osd \
 && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 DOCINTEL_HOST=0.0.0.0 DOCINTEL_PORT=8000 DOCINTEL_DATA_DIR=/data
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src src
RUN uv sync --frozen --no-dev \
 && useradd --system --uid 10001 docintel && mkdir /data && chown docintel /data

USER docintel
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ['DOCINTEL_PORT']+'/healthz',timeout=4)"]
CMD ["docintel", "serve"]
