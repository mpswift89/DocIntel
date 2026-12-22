"""FastAPI surface: thin handlers around the same functions the CLIs use.

Role: transport only: validation, trace ids, rate limiting, error mapping, SSE framing.
Production failure mode: an exception text reaches the client with a file path or an API key in it, or one client uses
    up the whole model quota.
Interview talking point: "Handlers are plain `def`, so blocking model calls run in the thread pool and never stall
    the event loop. The in-memory rate limiter works for one process; with replicas it moves to Redis."

Note: /chat returns the full trace, including the system prompt. That is the point of this lab and must be removed
(or restricted to staff) in a real deployment.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any, Literal

import structlog
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import ROOT, ChunkerName, RetrieverMode, Settings, load_settings
from app.eval.runner import (
    Comparison,
    EvalReport,
    compare,
    list_reports,
    load_gold,
    load_report,
    run_eval,
    save_report,
)
from app.finetuning.compare_baseline import BoundaryReport, compare_boundaries
from app.finetuning.dataset_builder import DatasetReport, build_all, validate
from app.finetuning.train_lora import DryRunReport, dry_run, load_job
from app.llm.decoding import ContextOverflow
from app.llm.provider import LLMError
from app.observability import configure_logging, log
from app.pipeline import ChatRequest, run, run_events
from app.prompting.ab_runner import ADVERSARIAL_PRESETS, ABReport, run_ab
from app.prompting.composer import PromptTemplate, list_templates
from app.rag.ingest import get_index, index_state
from app.rag.search import search
from app.schemas import ChatResult, Turn
from app.tools.seed_db import ensure_seeded


class TokenBucket:
    """Each client may burst up to `capacity` requests; the bucket refills evenly over a minute."""

    def __init__(self, per_minute: int, max_clients: int = 10_000) -> None:
        self.capacity = float(per_minute)
        self.rate = per_minute / 60
        self.max_clients = max_clients
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()  # client -> (tokens, last seen)
        self._lock = threading.Lock()

    def take(self, client: str, now: float | None = None) -> float:
        """Returns 0 when the request may pass, otherwise the seconds until the next token."""
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens, seen = self._buckets.pop(client, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - seen) * self.rate)
            allowed = tokens >= 1
            self._buckets[client] = (tokens - 1 if allowed else tokens, now)
            if len(self._buckets) > self.max_clients:  # otherwise the limiter itself is a memory leak
                self._buckets.popitem(last=False)
            return 0.0 if allowed else (1 - tokens) / self.rate


settings = load_settings()
configure_logging(settings.app.log_level)
limiter = TokenBucket(settings.api.rate_limit_per_minute)
eval_lock = threading.Lock()


@asynccontextmanager
async def lifespan(_: FastAPI) -> Any:
    ensure_seeded(settings.path(settings.app.db_path))
    get_index(settings)  # load or build now, so that the first customer does not wait for it
    search("warm up", settings)  # the same for the embedding and reranking models
    log.info("startup", provider=settings.llm.provider, model=settings.llm.model, index=index_state(settings))
    yield


app = FastAPI(title="llm-round2-lab", version="0.1.0", lifespan=lifespan)


# --- middleware ------------------------------------------------------------------------------------------------


@app.middleware("http")
async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request_id = uuid.uuid4().hex[:16]
    with structlog.contextvars.bound_contextvars(request_id=request_id):
        if request.url.path != "/health" and request.method != "OPTIONS":
            # Behind a proxy this is the proxy's address: use the authenticated customer id there instead.
            wait = limiter.take(request.client.host if request.client else "unknown")
            if wait:
                log.warning("rate_limited", retry_after_s=round(wait, 2))
                headers = {"Retry-After": str(int(wait) + 1), "X-Request-ID": request_id}
                return JSONResponse({"error": "rate_limited", "detail": "Too many requests."}, 429, headers)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # The stack trace goes to the log; the client gets an id to quote.
            log.exception("unhandled_error", path=request.url.path)
            response = JSONResponse(
                {"error": "internal_error", "detail": f"Request {request_id} failed."}, 500
            )
        response.headers["X-Request-ID"] = request_id
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        log.info(
            "http", method=request.method, path=request.url.path, status=response.status_code, ms=elapsed
        )
        return response


# Added last, so it runs first: 429 and 500 responses also get their CORS headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.api.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    expose_headers=["X-Request-ID", "Retry-After"],
)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    problems = [f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}" for e in exc.errors()]
    return JSONResponse({"error": "invalid_request", "detail": "; ".join(problems)}, 422)


@app.exception_handler(LLMError)
async def llm_failed(_: Request, exc: LLMError) -> JSONResponse:
    log.error("llm_error", error=str(exc)[:300])
    return JSONResponse({"error": "llm_unavailable", "detail": _llm_hint(exc)}, 503)


@app.exception_handler(ContextOverflow)
async def too_large(_: Request, exc: ContextOverflow) -> JSONResponse:
    return JSONResponse({"error": "context_overflow", "detail": str(exc)}, 413)


def _llm_hint(exc: LLMError) -> str:
    if settings.llm.provider == "ollama" and "cannot reach" in str(exc):
        return "Ollama is not reachable. Start it with `ollama serve`, or set LLM_PROVIDER=mock."
    return "The language model did not answer. The server log has the details."


# --- request models --------------------------------------------------------------------------------------------


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatBody(Body):
    query: str = Field(min_length=1, max_length=settings.api.max_query_chars)
    history: list[Turn] = Field(default=[], max_length=50)
    client_code: str | None = Field(default=None, pattern=r"^CL-\d{4}$")
    doc_types: list[str] | None = None
    template: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    repair_enabled: bool | None = None

    def split(self) -> tuple[ChatRequest, Settings]:
        """The request itself, and the settings with this request's experiment switches applied."""
        switches = {
            "prompt.template": self.template,
            "decoding.temperature": self.temperature,
            "structured.repair_enabled": self.repair_enabled,
        }
        request = ChatRequest(
            query=self.query,
            history=self.history,
            client_code=self.client_code,
            doc_types=self.doc_types or None,
        )
        return request, _override({key: value for key, value in switches.items() if value is not None})


class RagDebugBody(Body):
    query: str = Field(min_length=1, max_length=settings.api.max_query_chars)
    chunker: ChunkerName = settings.rag.chunker
    chunk_size: int = Field(default=settings.rag.chunk_size, ge=5, le=2000)
    chunk_overlap: int = Field(default=settings.rag.chunk_overlap, ge=0)
    mode: RetrieverMode = settings.rag.retriever.mode
    top_k: int = Field(default=settings.rag.retriever.top_k, ge=1, le=20)
    fetch_k: int = Field(default=settings.rag.retriever.fetch_k, ge=1, le=100)
    rrf_k: int = Field(default=settings.rag.retriever.rrf_k, ge=0, le=1000)
    alpha: float = Field(default=settings.rag.retriever.alpha, ge=0, le=1)
    min_score: float = Field(default=settings.rag.retriever.min_score, ge=0, le=1)
    only_current: bool = settings.rag.retriever.only_current
    reranker_enabled: bool = settings.rag.reranker.enabled
    doc_types: list[str] | None = None


class ABBody(Body):
    template_a: str
    template_b: str
    query: str | None = Field(default=None, min_length=1, max_length=settings.api.max_query_chars)
    category: str | None = None
    input_guard: bool = True


class EvalBody(Body):
    label: str = Field(default="ui", min_length=1, max_length=40)
    overrides: dict[str, bool | int | float | str] = {}


# The provider and file paths stay out of reach: a caller must not point the server at another host or folder.
OVERRIDABLE = ("rag.", "prompt.", "decoding.", "structured.", "router.", "guardrails.", "mock.")


def _override(overrides: dict[str, Any]) -> Settings:
    blocked = [
        key
        for key in overrides
        if not key.startswith(OVERRIDABLE) or key.endswith(".model") or key.startswith("rag.store.")
    ]
    if blocked:
        raise HTTPException(422, f"these settings cannot be changed through the API: {blocked}")
    try:
        return settings.with_overrides(overrides)
    except KeyError as exc:
        raise HTTPException(422, str(exc.args[0])) from exc
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(e["msg"] for e in exc.errors())) from exc


# --- chat ------------------------------------------------------------------------------------------------------


@app.post("/chat")
def chat(body: ChatBody) -> ChatResult:
    request, local = body.split()
    _check_template(local.prompt.template)
    return run(request, local)


@app.post("/chat/stream")
def chat_stream(body: ChatBody) -> StreamingResponse:
    request, local = body.split()
    _check_template(local.prompt.template)

    def frames() -> Iterator[str]:
        try:
            for event in run_events(request, local, stream=True):
                yield _sse(event.type, event.data)
        except (LLMError, ContextOverflow) as exc:
            # The 200 status is already sent, so an error has to travel as an event.
            log.error("stream_failed", error=str(exc)[:300])
            detail = _llm_hint(exc) if isinstance(exc, LLMError) else str(exc)
            yield _sse("error", {"detail": detail})
        except Exception:
            log.exception("stream_crashed")
            yield _sse("error", {"detail": "The request failed. The server log has the details."})

    # Without the second header, nginx collects the whole answer and streaming looks broken in production only.
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(frames(), media_type="text/event-stream", headers=headers)


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _check_template(name: str) -> None:
    if name not in {template.id for template in list_templates()}:
        raise HTTPException(422, f"unknown prompt template {name!r}")


# --- RAG -------------------------------------------------------------------------------------------------------


@app.post("/rag/debug")
def rag_debug(body: RagDebugBody) -> dict[str, Any]:
    local = _override(
        {
            "rag.chunk_size": body.chunk_size,
            "rag.chunk_overlap": body.chunk_overlap,
            "rag.chunker": body.chunker,
            "rag.reranker.enabled": body.reranker_enabled,
            **{
                f"rag.retriever.{name}": getattr(body, name)
                for name in ("mode", "top_k", "fetch_k", "rrf_k", "alpha", "min_score", "only_current")
            },
        }
    )
    found = search(body.query, local, body.doc_types or None)
    return {
        "candidates": [
            hit.model_dump(mode="json")
            | {"rank_shift": hit.rank_shift, "selected": hit.final_rank <= body.top_k}
            for hit in found.candidates
        ],
        "eligible": found.retrieval.eligible,
        "filtered_out": found.retrieval.filtered_out,
        "below_min_score": found.retrieval.below_min_score,
        "reranker": found.reranker.model_dump(),
        "retrieve_ms": found.retrieve_ms,
        "rerank_ms": found.rerank_ms,
        "index": found.index_meta,
    }


# --- prompts ---------------------------------------------------------------------------------------------------


class PromptCatalog(BaseModel):
    templates: list[PromptTemplate]
    adversarial_presets: list[str]
    categories: list[str]


@app.get("/prompts")
def prompts() -> PromptCatalog:
    cases = load_gold(settings.path(settings.eval.dataset))
    return PromptCatalog(
        templates=list_templates(),
        adversarial_presets=ADVERSARIAL_PRESETS,
        categories=sorted({case.category for case in cases}),
    )


@app.post("/prompts/ab")
def prompts_ab(body: ABBody) -> ABReport:
    _check_template(body.template_a)
    _check_template(body.template_b)
    try:
        return run_ab(body.template_a, body.template_b, settings, body.query, body.category, body.input_guard)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


# --- eval ------------------------------------------------------------------------------------------------------


@app.post("/eval/run")
def eval_run(body: EvalBody) -> EvalReport:
    local = _override(dict(body.overrides))
    _check_template(local.prompt.template)
    # One run at a time: parallel runs would compete for the model and distort each other's latency.
    if not eval_lock.acquire(blocking=False):
        raise HTTPException(409, "an evaluation is already running")
    try:
        report = run_eval(local, body.label, dict(body.overrides))
        save_report(report, local)
        return report
    finally:
        eval_lock.release()


class ReportSummary(BaseModel):
    report_id: str
    label: str
    created_at: str
    provider: str
    model: str
    pass_rate: float
    cases: int


@app.get("/eval/reports")
def eval_reports() -> list[ReportSummary]:
    summaries = []
    for path in list_reports(settings)[:100]:
        try:
            r = EvalReport.model_validate_json(path.read_text(encoding="utf-8"))
        except ValidationError:
            log.warning("unreadable_report", file=path.name)  # written by an older version of the schema
            continue
        summaries.append(
            ReportSummary(
                report_id=r.report_id,
                label=r.label,
                created_at=r.created_at,
                provider=r.provider,
                model=r.model,
                pass_rate=r.metrics.get("pass_rate") or 0.0,
                cases=len(r.cases),
            )  # fmt: skip
        )
    return summaries


@app.get("/eval/compare")
def eval_compare(a: str = Query(max_length=120), b: str = Query(max_length=120)) -> Comparison:
    return compare(_report(a), _report(b))


@app.get("/eval/reports/{report_id}")
def eval_report(report_id: str) -> EvalReport:
    return _report(report_id)


def _report(report_id: str) -> EvalReport:
    # load_report only compares names of files that exist in the folder, so "../../secret" can never be opened.
    try:
        return load_report(report_id, settings)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


# --- fine-tuning -----------------------------------------------------------------------------------------------


class ValidateBody(Body):
    kind: Literal["sft", "dpo"] = "sft"
    split_by: Literal["group", "row"] = "group"


class ValidateResult(BaseModel):
    report: DatasetReport
    preview: dict[str, list[dict[str, Any]]]


@app.post("/finetuning/validate")
def finetuning_validate(body: ValidateBody) -> ValidateResult:
    splits = build_all(body.split_by)[body.kind]
    report = validate(body.kind, splits["train"], splits["val"]).model_copy(
        update={"split_by": body.split_by}
    )
    return ValidateResult(report=report, preview={name: rows[:40] for name, rows in splits.items()})


@app.get("/finetuning/dry-run")
def finetuning_dry_run() -> DryRunReport:
    return dry_run(load_job("configs/lora_example.yaml"))


@app.get("/finetuning/compare")
def finetuning_compare() -> BoundaryReport:
    return compare_boundaries(settings)


# --- meta ------------------------------------------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "provider": settings.llm.provider,
        "model": settings.llm.model,
        "index": index_state(settings),
        "embedder": get_index(settings).meta["embedder"],
        "template": settings.prompt.template,
    }


@app.get("/config")
def config() -> dict[str, Any]:
    index = get_index(settings)
    return {
        "settings": settings.model_dump(mode="json"),
        "doc_types": sorted({chunk.doc_type for chunk in index.chunks}),
    }


# In Docker the built UI is served from the same origin; in development Vite serves it on port 5173.
_dist = ROOT / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="ui")
