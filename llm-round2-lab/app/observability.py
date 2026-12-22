"""Trace object + structlog JSON logs that share one trace id.

Role: record what every stage saw and returned, so a bad answer can be blamed on a specific stage.
Production failure mode: only the final answer is logged; nobody can tell a retrieval miss from a hallucination.
Interview talking point: "I debug RAG by stage: right route? right chunk retrieved? chunk in the final prompt?
    Only then do I blame the model."
"""

from __future__ import annotations

import logging
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import structlog
from pydantic import BaseModel, Field


def configure_logging(level: str = "INFO") -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        # stderr keeps logs out of the CLI reports printed on stdout.
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=False,
    )


log = structlog.get_logger()


class Stage(BaseModel):
    name: str
    ms: float = 0.0
    source: str  # backend file that produced this stage; shown as a badge in the UI
    config_key: str = ""
    detail: dict[str, Any] = Field(default_factory=dict)


class Trace(BaseModel):
    trace_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    stages: list[Stage] = Field(default_factory=list)

    @contextmanager
    def stage(self, name: str, source: str, config_key: str = "") -> Iterator[Stage]:
        """Time a block, append it to the trace and emit one JSON log line."""
        stage = Stage(name=name, source=source, config_key=config_key)
        started = time.perf_counter()
        try:
            yield stage
        except Exception as exc:
            stage.detail["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            # A provider may set its own latency (the mock reports a simulated one).
            if not stage.ms:
                stage.ms = round((time.perf_counter() - started) * 1000, 2)
            self.stages.append(stage)
            # Log the shape of the stage, never the prompt or the user's text: logs outlive the request.
            log.info(
                "stage", stage=name, trace_id=self.trace_id, ms=stage.ms, source=source, **_loggable(stage)
            )

    def get(self, name: str) -> Stage | None:
        return next((s for s in self.stages if s.name == name), None)

    @property
    def total_ms(self) -> float:
        return round(sum(s.ms for s in self.stages), 2)


# Text fields that are labels from our own code. Everything else (questions, answers, rows) stays out of the logs.
_LOGGED_LABELS = {
    "mode",
    "kind",
    "note",
    "reason",
    "route",
    "decided_by",
    "provider",
    "model",
    "template",
    "tool",
    "error",
}


def _loggable(stage: Stage) -> dict[str, Any]:
    """Keep numbers, booleans and known labels; report collections by size."""
    fields: dict[str, Any] = {}
    for key, value in stage.detail.items():
        if isinstance(value, bool | int | float) or (key in _LOGGED_LABELS and isinstance(value, str)):
            fields[key] = value
        elif isinstance(value, list | dict):
            fields[f"{key}_count"] = len(value)
    return fields
