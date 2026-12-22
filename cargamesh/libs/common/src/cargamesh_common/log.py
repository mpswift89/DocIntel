from __future__ import annotations

import json
import logging
import sys

from .settings import get_settings


class JsonFormatter(logging.Formatter):
    """Cloud Logging-compatible structured logs (severity/message fields)."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {"severity": record.levelname, "message": record.getMessage(), "logger": record.name}
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def setup_logging(service: str) -> logging.Logger:
    settings = get_settings()
    handler = logging.StreamHandler(sys.stdout)
    if settings.app_env == "gcp":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(f"%(asctime)s {service} %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level)
    for noisy in ("httpx", "httpcore", "mcp", "uvicorn.access", "LiteLLM"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(service)
